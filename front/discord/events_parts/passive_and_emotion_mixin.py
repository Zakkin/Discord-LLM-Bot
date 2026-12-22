"""受動チャンネルメンテナンス、受動長期記憶抽出、感情更新を担当するイベント Mixin。"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Any

import discord

from ollama_bot.common.config_helpers import (
    cfg,
    cfg_bool,
    cfg_float,
    cfg_int,
    cfg_persona_namespace,
)
from ollama_bot.common.emotion_helpers import emotion_scoring_enabled
from harness.agent.prompt_parser.prompt_manager.context_helpers import (
    _find_last_assistant_message_text,
)
from front.discord.background_llm_control import (
    register_cancellable_background_task,
    unregister_cancellable_background_task,
)
from front.discord.common.discord_helpers import author_id, channel_id, content
from front.discord.force_next_reply import should_pause_background_llm_for_force_next_reply
from front.discord.utils import clean_user_input_text
from lib.dispatch_utils import get_public_attr
from harness.agent.memory_manager.summarizer import maybe_update_channel_summary
try:
    from harness.agent.memory_manager.logic import (
        extract_and_store_memory,
        maybe_extract_passive_channel_memory,
    )
except ImportError:
    try:
        from harness.agent.memory_manager.extractor import (
            extract_and_store_memory,
            maybe_extract_passive_channel_memory,
        )
    except ImportError:
        extract_and_store_memory = None  # type: ignore[assignment]
        maybe_extract_passive_channel_memory = None  # type: ignore[assignment]
from harness.agent.prompt_parser.prompt_manager.user_interest_logic import update_user_interests
from ollama_bot.ollama_chat_.ollama_chat_types import MessageRuntime
try:
    from front.discord.passive_memory_queue import (
        PassiveMemoryJob,
        PassiveMemoryQueue,
    )
except ImportError:
    PassiveMemoryJob = None  # type: ignore[assignment,misc]
    PassiveMemoryQueue = None  # type: ignore[assignment,misc]

from front.discord.events_parts.base import (
    _EventsPartsBase,
    _looks_like_passive_memory_cue,
    report_error,
)

log = logging.getLogger("ollama_bot.ollama_chat_.events")

_PUBLIC_REPLY_MODULE = "front.discord.reply.reply"
_DEFAULT_EMOTION_LLM_SCORE_CARRYOVER_MAX_MESSAGES = 6


def _public_attr(name: str, default: Any = None) -> Any:
    return get_public_attr(_PUBLIC_REPLY_MODULE, name, default)


class _EventsPassiveAndEmotionMixin(_EventsPartsBase):
    def _emotion_prereply_timeout_sec(self) -> float:
        return max(cfg_float("EMOTION_PREREPLY_TIMEOUT_SEC", 2.0), 0.5)

    def _emotion_presence_sync_timeout_sec(self) -> float:
        return max(cfg_float("EMOTION_PRESENCE_SYNC_TIMEOUT_SEC", 15.0), 5.0)

    def _emotion_update_timeout_sec(self, *, needs_scoring: bool) -> float:
        configured = cfg_float("EMOTION_UPDATE_TIMEOUT_SEC", 0.0)
        if configured > 0.0:
            return configured
        configured_reason = cfg_float("EMOTION_REASON_TIMEOUT_SEC", 15.0)
        reason_timeout = min(configured_reason, 15.0) if configured_reason > 0 else 15.0
        if needs_scoring:
            configured_score = cfg_float("EMOTION_SCORE_TIMEOUT_SEC", 25.0)
            score_timeout = min(configured_score, 25.0) if configured_score > 0 else 25.0
            return score_timeout + reason_timeout + 5.0
        return reason_timeout + 5.0

    def _maybe_trigger_passive_channel_maintenance(self, message: discord.Message) -> None:
        """非返信ターンにおいて、メッセージ蓄積が一定数に達した場合にバックグラウンドで要約・関心事・スレッドを更新する。"""
        cid = channel_id(message)
        if cid is None or getattr(message.author, "bot", False):
            return

        trigger = cfg_int("MEMORY_SUMMARY_TRIGGER_MESSAGES", 20)
        if trigger <= 0:
            return

        counts = getattr(self, "_passive_channel_message_counts", None)
        if counts is None or not isinstance(counts, dict):
            counts = {}
            setattr(self, "_passive_channel_message_counts", counts)

        count = counts.get(cid, 0) + 1
        counts[cid] = count

        if count % trigger == 0:
            if should_pause_background_llm_for_force_next_reply(self):
                log.info(
                    "skipping passive channel maintenance while force_next_reply is active channel=%s (unreplied_count=%d)",
                    cid, count,
                )
                return
            log.info(
                "triggering passive channel maintenance for channel=%s (unreplied_count=%d trigger=%d)",
                cid, count, trigger,
            )
            bg_task = asyncio.create_task(self._run_passive_channel_maintenance(message))
            register_cancellable_background_task(self, bg_task)

            def _on_done(t: asyncio.Task[Any]) -> None:
                unregister_cancellable_background_task(self, t)
                with contextlib.suppress(asyncio.CancelledError):
                    exc = t.exception()
                    if exc:
                        log.warning("passive channel maintenance failed: %r", exc)
                        report_error("events.passive_channel_maintenance", exc)

            bg_task.add_done_callback(_on_done)

    async def _run_passive_channel_maintenance(self, message: discord.Message) -> None:
        cid = channel_id(message)
        if cid is None:
            return
        store = getattr(self, "memory_store", None)
        if store is None:
            return

        yield_fn = getattr(self, "_yield_to_user_replies", None)
        if callable(yield_fn):
            await yield_fn()
        if should_pause_background_llm_for_force_next_reply(self):
            log.info("deferring passive channel maintenance due to active force_next_reply channel=%s", cid)
            return

        bg_lock = getattr(self, "_bg_llm_lock", None)
        if bg_lock is None:
            bg_lock = asyncio.Lock()
            setattr(self, "_bg_llm_lock", bg_lock)

        async with bg_lock:
            if callable(yield_fn):
                await yield_fn()
            if should_pause_background_llm_for_force_next_reply(self):
                log.info("deferring passive channel maintenance inside lock due to active force_next_reply channel=%s", cid)
                return

            # 1. チャンネル文脈の取得
            cache = getattr(self, "channel_context_cache", None)
            context_lines: list[str] = []
            if cache and cid in cache:
                raw_items = list(cache[cid])
                context_lines = [
                    str(item.get("line") if isinstance(item, dict) else item).strip()
                    for item in raw_items
                    if str(item.get("line") if isinstance(item, dict) else item).strip()
                ]

            # 2. チャンネル要約の更新
            try:
                update_summary_fn = _public_attr("maybe_update_channel_summary", maybe_update_channel_summary)
                await update_summary_fn(
                    cfg=cfg,
                    store=store,
                    guild_id=getattr(message.guild, "id", None),
                    channel_id=cid,
                    context_lines=context_lines,
                )
            except Exception as e:
                log.warning("passive channel summary update failed: %s", e)

            # 3. ユーザー関心事の更新
            if callable(yield_fn):
                await yield_fn()
            if should_pause_background_llm_for_force_next_reply(self):
                log.info("skipping passive user interests update due to active force_next_reply channel=%s", cid)
                return
            uid = author_id(message)
            user_text = clean_user_input_text(content(message))
            if uid is not None and user_text:
                try:
                    update_interests_fn = _public_attr("update_user_interests", update_user_interests)
                    await update_interests_fn(
                        cfg=cfg,
                        store=store,
                        guild_id=getattr(message.guild, "id", None),
                        channel_id=cid,
                        user_id=uid,
                        user_text=user_text,
                        context_lines=context_lines[-8:] if context_lines else None,
                    )
                except Exception as e:
                    log.warning("passive user interests update failed: %s", e)

        # 4. アクティブスレッドのDB保存
        tracker = getattr(self, "thread_tracker", None)
        save_thread = getattr(store, "save_channel_thread", None)
        if tracker and callable(save_thread):
            try:
                persona_ns = cfg_persona_namespace(custom_cfg=cfg)
                get_active_threads_fn = getattr(tracker, "get_active_threads", None)
                active_threads = get_active_threads_fn(cid) if callable(get_active_threads_fn) else []
                for th in active_threads:
                    await save_thread(
                        persona=persona_ns,
                        guild_id=getattr(message.guild, "id", None),
                        channel_id=cid,
                        thread_key=getattr(th, "thread_id", str(th)),
                        topic=getattr(th, "topic", ""),
                        participants=getattr(th, "participant_names", []),
                        turns=list(getattr(th, "turns", [])),
                        last_active_ts=getattr(th, "last_active_ts", None),
                    )
            except Exception as e:
                log.warning("passive channel threads persistence failed: %s", e)

    def _maybe_schedule_passive_memory_update(self, message: discord.Message, cid: int) -> None:
        """返信見送り時（ignored=True等）に、未返信発言からの受動的長期記憶抽出・要約更新タスクをスケジュールする。"""
        if not cfg_bool("MEMORY_PASSIVE_EXTRACTION_ENABLED", True):
            return
        if getattr(self, "memory_store", None) is None:
            return
        if cid is None or getattr(message.author, "bot", False):
            return

        user_text = clean_user_input_text(content(message))
        if not user_text:
            return

        counts = getattr(self, "_passive_channel_message_counts", None)
        if counts is None or not isinstance(counts, dict):
            counts = {}
            setattr(self, "_passive_channel_message_counts", counts)

        count = counts.get(cid, 0)
        interval = cfg_int("MEMORY_PASSIVE_SUMMARY_INTERVAL", 15)
        is_interval_hit = bool(interval > 0 and count > 0 and count % interval == 0)
        is_cue = _looks_like_passive_memory_cue(user_text)

        if not (is_interval_hit or is_cue):
            return

        log.info(
            "scheduling passive memory update for channel=%s (count=%d interval_hit=%s cue_hit=%s)",
            cid, count, is_interval_hit, is_cue,
        )
        if (
            cfg_bool("MEMORY_PASSIVE_IDLE_GATE_ENABLED", True)
            and PassiveMemoryQueue is not None
            and PassiveMemoryJob is not None
        ):
            job = PassiveMemoryJob(
                cid=cid,
                author_id=int(author_id(message) or 0),
                message=message,
                user_text=user_text,
                should_update_summary=is_interval_hit,
                enqueued_ts=time.time(),
            )
            pending, coalesced, _ = self._passive_memory_queue().enqueue(job)
            log.info(
                "[PASSIVE_MEMORY] queued: channel=%s pending=%d coalesced=%s",
                cid, pending, coalesced,
            )
            return
        bg_task = asyncio.create_task(
            self._run_passive_memory_update(
                message,
                cid,
                user_text=user_text,
                should_update_summary=is_interval_hit,
            )
        )
        register_cancellable_background_task(self, bg_task)

        def _on_done(t: asyncio.Task[Any]) -> None:
            unregister_cancellable_background_task(self, t)
            with contextlib.suppress(asyncio.CancelledError):
                exc = t.exception()
                if exc:
                    log.warning("passive memory update failed: %r", exc)
                    report_error("events._run_passive_memory_update", exc)

        bg_task.add_done_callback(_on_done)

    async def _run_passive_memory_update(
        self,
        message: discord.Message,
        cid: int,
        *,
        user_text: str,
        should_update_summary: bool = False,
    ) -> None:
        store = getattr(self, "memory_store", None)
        if store is None:
            return

        # ユーザー返信最優先譲歩（Yield）
        yield_fn = getattr(self, "_yield_to_user_replies", None)
        if callable(yield_fn):
            await yield_fn()

        bg_lock = getattr(self, "_bg_llm_lock", None)
        if bg_lock is None:
            bg_lock = asyncio.Lock()
            setattr(self, "_bg_llm_lock", bg_lock)

        async with bg_lock:
            if callable(yield_fn):
                await yield_fn()

            cache = getattr(self, "channel_context_cache", None)
            context_lines: list[str] = []
            if cache and cid in cache:
                raw_items = list(cache[cid])
                context_lines = [
                    str(item.get("line") if isinstance(item, dict) else item).strip()
                    for item in raw_items
                    if str(item.get("line") if isinstance(item, dict) else item).strip()
                ]

            uid = author_id(message)
            user_disp = str(getattr(message.author, "display_name", "") or getattr(message.author, "name", "") or "")
            user_name = getattr(message.author, "name", "")
            guild_id = getattr(message.guild, "id", None)

            # 1. 受動的長期記憶抽出
            try:
                extract_fn = _public_attr("maybe_extract_passive_channel_memory", maybe_extract_passive_channel_memory)
                if callable(extract_fn):
                    await extract_fn(
                        cfg=cfg,
                        store=store,
                        guild_id=guild_id,
                        channel_id=cid,
                        user_id=uid,
                        user_text=user_text,
                        context_lines=context_lines[-10:] if context_lines else [],
                        user_name=user_name,
                        user_display_name=user_disp,
                    )
                else:
                    extract_store_fn = _public_attr("extract_and_store_memory", extract_and_store_memory)
                    if callable(extract_store_fn):
                        await extract_store_fn(
                            cfg=cfg,
                            store=store,
                            guild_id=guild_id,
                            channel_id=cid,
                            user_id=uid,
                            user_text=user_text,
                            assistant_text="",
                            context_lines=context_lines[-10:] if context_lines else [],
                            user_name=user_name,
                            user_display_name=user_disp,
                        )
            except Exception as e:
                log.warning("passive memory extraction failed: %r", e)
                report_error("events._run_passive_memory_update", e)

            # 2. チャンネル要約の更新
            if should_update_summary and callable(yield_fn):
                await yield_fn()
            if should_update_summary:
                try:
                    update_summary_fn = _public_attr("maybe_update_channel_summary", maybe_update_channel_summary)
                    if callable(update_summary_fn):
                        await update_summary_fn(
                            cfg=cfg,
                            store=store,
                            guild_id=guild_id,
                            channel_id=cid,
                            context_lines=context_lines,
                        )
                except Exception as e:
                    log.warning("passive channel summary update failed: %r", e)
                    report_error("events._run_passive_memory_update", e)

    def _get_emotion_score_carryover(self) -> dict[tuple[int | None, int | None], int]:
        carryover = getattr(self, "_emotion_score_carryover", None)
        if carryover is None or not isinstance(carryover, dict):
            carryover = {}
            self._emotion_score_carryover = carryover
        return carryover

    def _schedule_emotion_update(
        self,
        message: discord.Message,
        *,
        runtime: MessageRuntime | None = None,
        incoming_scores: dict[str, float] | None = None,
        incoming_appraisal: str | None = None,
        incoming_reaction: str | None = None,
    ) -> None:
        try:
            cid = channel_id(message)
            uid = author_id(message)
            counters = getattr(self, "_emotion_score_counters", None)
            if counters is None:
                counters = {}
                self._emotion_score_counters = counters

            interval = max(cfg_int("EMOTION_LLM_SCORE_INTERVAL", 3), 1)
            skip_peak = cfg_float("EMOTION_LLM_SCORE_SKIP_PEAK", 0.20)
            key = (cid, uid)
            count = counters.get(key, 0) + 1
            counters[key] = count

            carryover = self._get_emotion_score_carryover()
            carryover_active = False
            if key in carryover:
                max_carryover = max(
                    cfg_int(
                        "EMOTION_LLM_SCORE_CARRYOVER_MAX_MESSAGES",
                        _DEFAULT_EMOTION_LLM_SCORE_CARRYOVER_MAX_MESSAGES,
                    ),
                    0,
                )
                elapsed_messages = int(carryover.get(key, 0)) + 1
                if elapsed_messages > max_carryover:
                    carryover.pop(key, None)
                    log.info(
                        "TRACE emotion: carryover discarded after max messages channel=%s author=%s (elapsed=%d max=%d)",
                        cid, uid, elapsed_messages, max_carryover,
                    )
                else:
                    carryover[key] = elapsed_messages
                    carryover_active = True

            # incoming_scores が未指定の場合は runtime / message からヒューリスティック評価
            eval_scores = incoming_scores
            if eval_scores is None:
                text = ""
                if runtime is not None:
                    text = str(getattr(runtime, "effective_user_text", "") or getattr(runtime, "original_user_text", "") or "")
                if not text and message is not None:
                    text = str(content(message) or "")
                if text:
                    heuristic_fn = getattr(self, "_heuristic_emotion_with_appraisal_for_text", None)
                    if callable(heuristic_fn):
                        try:
                            eval_scores, _, _ = heuristic_fn(text)
                        except Exception:
                            pass

            peak_val = max(eval_scores.values()) if eval_scores else 0.0
            interval_due = count % interval == 0
            should_llm_score = (interval_due or carryover_active) and (peak_val >= skip_peak)
            if carryover_active and should_llm_score:
                log.info(
                    "TRACE emotion: carryover scoring scheduled channel=%s author=%s",
                    cid, uid,
                )

            budget = getattr(runtime, "llm_budget", None)
            if not isinstance(budget, dict):
                budget = getattr(self, "_current_turn_llm_budget", None)
            if isinstance(budget, dict):
                budget["emotion_score"] = 1 if should_llm_score else 0

            # LLM採点を行わない場合は、ヒューリスティック感情スコアをそのまま渡してPhase 1/同期反映
            # LLM採点を行う場合は、Phase 2 LLMアプレイザルが起動するよう incoming_scores を None にする
            target_scores = incoming_scores if not should_llm_score else None

            task = asyncio.create_task(
                self._run_emotion_update_for_message(
                    message,
                    runtime=runtime,
                    incoming_scores=target_scores,
                    incoming_appraisal=incoming_appraisal,
                    incoming_reaction=incoming_reaction,
                    llm_scoring=should_llm_score,
                )
            )
            log.info(
                "TRACE emotion: task scheduled channel=%s author=%s llm_scoring=%s (count=%d interval=%d peak=%.2f)",
                channel_id(message), author_id(message), should_llm_score, count, interval, peak_val,
            )

            def _done_callback(t: asyncio.Task[Any]) -> None:
                with contextlib.suppress(asyncio.CancelledError):
                    exc = t.exception()
                    if exc is not None:
                        log.exception("TRACE emotion: task failed channel=%s author=%s err=%r", channel_id(message), author_id(message), exc)
                        report_error("events.emotion_task_callback", exc)

            task.add_done_callback(_done_callback)
        except Exception as e:
            log.exception("TRACE emotion: task schedule failed channel=%s author=%s err=%r", channel_id(message), author_id(message), e)
            report_error("events.emotion_schedule", e)

    async def _run_emotion_update_for_message(
        self,
        message: discord.Message,
        *,
        runtime: MessageRuntime | None = None,
        incoming_scores: dict[str, float] | None = None,
        incoming_appraisal: str | None = None,
        incoming_reaction: str | None = None,
        llm_scoring: bool = True,
    ) -> None:
        if not emotion_scoring_enabled():
            return

        bot_user_id = getattr(getattr(self.bot, "user", None), "id", None)
        from front.discord.common.bot_identity import is_message_addressed_to_other_bot
        if is_message_addressed_to_other_bot(message, bot_user_id=bot_user_id, bot=self.bot):
            log.debug("TRACE emotion: skipping update because message is addressed to another bot cid=%s", channel_id(message))
            return

        try:
            log.info("TRACE emotion: start channel=%s author=%s", channel_id(message), author_id(message))
            runtime_for_emotion = runtime or await asyncio.wait_for(self._get_or_build_runtime(message), timeout=20.0)
            log.info("TRACE emotion: runtime built channel=%s author=%s", channel_id(message), author_id(message))

            # 直前のアシスタント返答テキストを runtime_for_emotion に補完（Bot自身の怯え・驚き反応をヒューリスティックに反映するため）
            bot_user_id = getattr(getattr(self.bot, "user", None), "id", None)
            cache = getattr(self, "channel_context_cache", {})
            if not getattr(runtime_for_emotion, "assistant_text", "") and message is not None:
                try:
                    last_asst = await _find_last_assistant_message_text(
                        message,
                        bot_user_id=bot_user_id,
                        cache=cache,
                    )
                    if last_asst:
                        setattr(runtime_for_emotion, "assistant_text", last_asst)
                except Exception:
                    pass

            # Phase 1: 返信確定直後の即時ヒューリスティック感情更新（ゼロ遅延での感情遷移保証）
            if incoming_scores is None:
                try:
                    await self._apply_heuristic_emotion_immediate(runtime_for_emotion)
                except Exception as e:
                    log.warning("TRACE emotion: immediate heuristic update failed: %r", e)

            cid = channel_id(message)
            uid = author_id(message)
            key = (cid, uid)

            # 返信キュー待機チェック: 後続メッセージがある場合は重いLLM感情採点をスキップ
            reply_queue = getattr(self, "_reply_queue", None)
            queue_size = reply_queue.qsize() if reply_queue is not None else 0
            if queue_size > 0 and incoming_scores is None:
                if llm_scoring:
                    carryover = self._get_emotion_score_carryover()
                    if key not in carryover:
                        carryover[key] = 0
                    log.info(
                        "TRACE emotion: scoring deferred by queue; carryover set channel=%s author=%s",
                        cid, uid,
                    )
                log.info(
                    "TRACE emotion: skipping background LLM scoring due to pending reply queue (qsize=%d); heuristic applied channel=%s author=%s",
                    queue_size, cid, uid,
                )
                return

            if not llm_scoring:
                log.info(
                    "TRACE emotion: skipping background LLM scoring due to interval/peak gate; heuristic applied channel=%s author=%s",
                    cid, uid,
                )
                return

            bg_lock = getattr(self, "_bg_llm_lock", None)
            if bg_lock is None:
                bg_lock = asyncio.Lock()
                setattr(self, "_bg_llm_lock", bg_lock)

            state_timeout = self._emotion_update_timeout_sec(needs_scoring=incoming_scores is None)
            try:
                async with bg_lock:
                    if incoming_scores is None:
                        self._get_emotion_score_carryover().pop(key, None)
                    reaction_result = await asyncio.wait_for(
                        self._update_emotion_state(
                            runtime_for_emotion,
                            incoming_scores=incoming_scores,
                            incoming_appraisal=incoming_appraisal,
                            incoming_reaction=incoming_reaction,
                        ),
                        timeout=state_timeout,
                    )
            except (asyncio.TimeoutError, asyncio.CancelledError):
                log.warning(
                    "emotion state update timed out or cancelled: channel=%s author=%s needs_scoring=%s timeout=%.1f (heuristic retained dominant=%s)",
                    channel_id(message),
                    author_id(message),
                    incoming_scores is None,
                    state_timeout,
                    self.emotion_state.dominant_emotion,
                )
                return
            
            if reaction_result == "NONE" or reaction_result is None:
                log.info(
                    "TRACE emotion: state update skipped (reason=cancelled_or_none) channel=%s author=%s",
                    channel_id(message),
                    author_id(message),
                )
                return

            if reaction_result in ("GOOD", "BAD"):
                try:
                    await asyncio.wait_for(
                        self._maybe_add_scored_reaction(message, reaction_result),
                        timeout=cfg_float("EMOTION_REACTION_TIMEOUT_SEC", 5.0),
                    )
                except asyncio.TimeoutError:
                    log.warning("async reaction add timed out: channel=%s", channel_id(message))
                except Exception as e:
                    log.warning("async reaction add failed: %r", e)

            log.info("TRACE emotion: state updated channel=%s author=%s dominant=%s", channel_id(message), author_id(message), self.emotion_state.dominant_emotion)
            presence_timeout = self._emotion_presence_sync_timeout_sec()
            try:
                await asyncio.wait_for(self._sync_emotion_presence(), timeout=presence_timeout)
            except asyncio.TimeoutError:
                log.warning(
                    "emotion presence sync timed out: channel=%s author=%s timeout=%.1f",
                    channel_id(message),
                    author_id(message),
                    presence_timeout,
                )
                return
            log.info("TRACE emotion: presence synced channel=%s author=%s", channel_id(message), author_id(message))
        except Exception as e:
            log.exception("emotion update failed: %s", e)
            report_error("events._run_emotion_update_for_message", e)
