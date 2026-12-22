"""Discordイベントの入口、メッセージキュー、反応、背景タスク起動を担当するMixin。"""
from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
from pathlib import Path
import random
import re
import time
from typing import Any, Callable, Coroutine, TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from lib.text_utils import compact_exception_message as _compact_exception_message
try:
    from lib.error_report import report_error
except ImportError:
    def report_error(site: str, exc: BaseException) -> None: pass


from ollama_bot.common.config_helpers import cfg, cfg_bool, cfg_float, cfg_int, cfg_int_set, cfg_managed_channel_ids, cfg_persona_namespace, cfg_primary_channel_id
from harness.agent.prompt_parser.parser import habit_policy
from front.discord.common.bot_identity import resolve_bot_identity
from front.discord.common.discord_helpers import append_context_message
from front.discord.common.message_media import message_has_image
from ollama_bot.common.emotion_helpers import emotion_scoring_enabled
from harness.agent.prompt_parser.prompt_manager.history_helpers import (
    find_recent_bot_and_user_pair,
    safe_message_content,
)
from harness.agent.tool_registry.singing_helpers import extract_song_title, is_singing_stop_command
from ollama_bot.ollama_chat_.ollama_chat_helpers import _cached_other_channel_response_allowed, _get_channel_kind, _infer_feedback_type, _is_force_response_trigger, _is_rate_limited, _looks_like_negative_habit_followup, _looks_like_reactionish_followup, _record_other_channel_message, _should_ignore, _user_valence_improved_for_habit, looks_like_feedback_text
from front.discord.background_llm_control import (
    preempt_background_llm_tasks,
    run_preemptible_background_llm_task,
)
from front.discord.force_next_reply import (
    has_force_next_reply_flag,
    is_force_next_reply_inflight,
    mark_force_next_reply_inflight,
    record_force_next_reply_failure_reason,
    release_force_next_reply_inflight,
    reset_other_channel_message_count_only,
    should_pause_background_llm_for_force_next_reply,
)
from harness.agent.prompt_parser.parser.reply_helpers import (
    _format_reply,
)
from harness.agent.prompt_parser.prompt_manager.context_helpers import (
    _find_last_assistant_message_text,
    _check_context_flow,
)
from ollama_bot.common.ollama_helpers import extract_first_user_facing_reply, sanitize_generated_reply, truncate_text, looks_like_abnormal_assistant_reply, looks_like_parrot_reply, release_ollama_model
from front.discord.common.discord_helpers import author_id, channel_id, content, resolve_reference_message
from front.discord.utils import clean_user_input_text
from front.discord.turn_budget import (
    clear_turn_budget,
    get_turn_budget_snapshot,
    record_turn_budget_call,
    resolve_turn_budget_sec,
    start_turn_budget,
)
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
try:
    import harness.agent.memory_manager.logic as _memory_logic
    mark_prospective_triggered = getattr(_memory_logic, "mark_prospective_triggered", None)
    list_due_prospective_memories = getattr(_memory_logic, "list_due_prospective_memories", None)
except ImportError:
    mark_prospective_triggered = None
    list_due_prospective_memories = None
try:
    from lib.date_utils import is_in_quiet_window
except ImportError:
    def is_in_quiet_window(now: Any, start_hhmm: str, end_hhmm: str) -> bool:  # type: ignore[misc]
        if not start_hhmm or not end_hhmm or start_hhmm == end_hhmm:
            return False
        try:
            sh, sm = (int(x) for x in start_hhmm.strip().split(":", 1))
            eh, em = (int(x) for x in end_hhmm.strip().split(":", 1))
            start_m = sh * 60 + sm
            end_m = eh * 60 + em
            from datetime import timezone, timedelta
            jst = timezone(timedelta(hours=9))
            target_dt = now.astimezone(jst) if getattr(now, "tzinfo", None) else now.replace(tzinfo=jst)
            cur_m = target_dt.hour * 60 + target_dt.minute
            if start_m < end_m:
                return start_m <= cur_m < end_m
            else:
                return cur_m >= start_m or cur_m < end_m
        except Exception:
            return False
from harness.agent.prompt_parser.prompt_manager.user_interest_logic import update_user_interests
from ollama_bot.common.json_compat import dumps as json_dumps
from ollama_bot.ollama_chat_.ollama_chat_types import EmotionState, MessageRuntime, UserRelationship
from front.discord.reply.reply_core_sending import run_semantic_send_gate
from front.discord.reply.feedback_mining import (
    maybe_record_reply_feedback,
    record_bot_sent_message,
)
from front.discord.research_events import _ResearchEventMixin
from ollama_bot.ollama_chat_.events.img2chan import _Img2chanEventMixin
from front.discord.events_parts.base import (
    NO_SEND_CHANNEL_TTL_SEC,
    TIER_GAME_START_INTENT_PATTERNS,
    TIER_GAME_START_PATTERNS,
    _PASSIVE_MEMORY_CUE_PATTERNS,
    _looks_like_passive_memory_cue,
    _looks_like_tier_game_start_text,
    _normalize_channel_id,
)
from front.discord.events_parts.reactions_and_profiles_mixin import _EventsReactionsAndProfilesMixin
from front.discord.events_parts.passive_and_emotion_mixin import _EventsPassiveAndEmotionMixin
from front.discord.events_parts.prospective_mixin import _EventsProspectiveMixin
try:
    from front.discord.passive_memory_queue import (
        PassiveMemoryJob,
        PassiveMemoryQueue,
        passive_memory_drain_loop,
    )
except ImportError:
    PassiveMemoryJob = None  # type: ignore[assignment,misc]
    PassiveMemoryQueue = None  # type: ignore[assignment,misc]
    passive_memory_drain_loop = None  # type: ignore[assignment]

log = logging.getLogger("ollama_bot.ollama_chat_.events")

_PUBLIC_REPLY_MODULE = "front.discord.reply.reply"


def _public_attr(name: str, default: Any = None) -> Any:
    return get_public_attr(_PUBLIC_REPLY_MODULE, name, default)

if TYPE_CHECKING:
    from ollama_bot.ollama_chat_.ollama_chat_types import OllamaChatProtocol
    _OllamaChatEventsBase = OllamaChatProtocol
else:
    _OllamaChatEventsBase = object


REPLY_PRIORITY_FORCE = 1   # メンション / 返信（最優先）

REPLY_PRIORITY_NORMAL = 5  # 通常チャンネル発話


class OllamaChatEventMixin(
    _EventsReactionsAndProfilesMixin,
    _EventsPassiveAndEmotionMixin,
    _EventsProspectiveMixin,
    _ResearchEventMixin,
    _Img2chanEventMixin,
    _OllamaChatEventsBase,
):
    def _ensure_background_tasks_started(self) -> None:
        if cfg_bool("EMOTION_HOURLY_DECAY_ENABLED", True):
            self._start_background_task_if_needed("_emotion_decay_task", self._emotion_decay_loop)
        if cfg_bool("HABIT_LEARNING_ENABLED", True):
            self._start_background_task_if_needed("_habit_decay_task", self._habit_decay_loop)
        if cfg_bool("OLLAMA_TOPIC_LOOP_ENABLED", False):
            self._start_background_task_if_needed("topic_task", self._topic_loop)
        if cfg_bool("AGENT_TICK_ENABLED", True):
            self._start_background_task_if_needed("agent_task", self._agent_tick_loop)
        if cfg_bool("REFLECTION_ENABLED", True):
            self._start_background_task_if_needed("_reflection_task", self._reflection_loop)
        if cfg_bool("RELATIONSHIP_THOUGHT_LOOP_ENABLED", True):
            self._start_background_task_if_needed("_relationship_thought_task", self._relationship_thought_loop)
        if cfg_bool("HUTABA_PROACTIVE_POST_ENABLED", True):
            self._start_background_task_if_needed(
                "_img2chan_proactive_post_task",
                getattr(self, "_img2chan_proactive_post_loop", None),
            )
        self._start_background_task_if_needed("_game_pool_replenish_task", self._game_pool_replenish_loop)
        self._start_background_task_if_needed("_queue_worker_task", self._reply_queue_worker)
        if cfg_bool("PROSPECTIVE_FOLLOWUP_ENABLED", True):
            self._start_background_task_if_needed(
                "_prospective_followup_task",
                self._prospective_followup_loop,
            )
        if cfg_bool("RESEARCH_FOLLOWUP_ENABLED", True):
            self._start_background_task_if_needed("_research_followup_task", self._research_followup_loop)
        if cfg_bool("MEMORY_PASSIVE_EXTRACTION_ENABLED", True) and cfg_bool("MEMORY_PASSIVE_IDLE_GATE_ENABLED", True):
            self._start_background_task_if_needed("_passive_memory_drain_task", self._passive_memory_drain_loop)

    def _is_quiet_hours(self, now: Any = None) -> bool:
        """指定時刻（省略時は現在JST時刻）が静かな時間帯（BOT_QUIET_HOURS_ENABLED）に含まれるかを判定する。"""
        if not cfg_bool("BOT_QUIET_HOURS_ENABLED", False):
            return False
        start = str(cfg("BOT_QUIET_HOURS_START", "01:00") or "01:00").strip()
        end = str(cfg("BOT_QUIET_HOURS_END", "07:00") or "07:00").strip()
        from datetime import datetime, timezone, timedelta
        jst = timezone(timedelta(hours=9))
        target_now = now or datetime.now(jst)
        return is_in_quiet_window(target_now, start, end)

    def _get_quiet_hours_delay(self) -> float:
        """静かな時間帯のメンション・直接リプライ用応答遅延時間（秒）を算出する。"""
        min_delay = max(0.0, float(cfg("BOT_QUIET_HOURS_MIN_DELAY_SEC", 2.0) or 2.0))
        max_delay = max(min_delay, float(cfg("BOT_QUIET_HOURS_MAX_DELAY_SEC", 5.0) or 5.0))
        if max_delay <= min_delay:
            return min_delay
        return random.uniform(min_delay, max_delay)

    def _reply_num_predict(
        self,
        intent_info: dict[str, Any] | None = None,
        *,
        prompt_text: str = "",
        system_prompt: str = "",
        think: bool = False,
    ) -> int | None:
        """返信生成の num_predict を決定する。静かな時間帯（quiet hours）は通常の半分に抑制する。"""
        base_fn = getattr(super(), "_reply_num_predict", None)
        if callable(base_fn):
            base_val = base_fn(
                intent_info=intent_info,
                prompt_text=prompt_text,
                system_prompt=system_prompt,
                think=think,
            )
        else:
            base_val = int(cfg("OLLAMA_REPLY_NUM_PREDICT", 256) or 256)

        if base_val is None:
            base_val = 256

        if self._is_quiet_hours():
            ratio = cfg_float("BOT_QUIET_HOURS_NUM_PREDICT_RATIO", 0.5)
            min_tokens = cfg_int("BOT_QUIET_HOURS_MIN_NUM_PREDICT", 64)
            reduced_val = max(min_tokens, int(base_val * ratio))
            quiet_max = cfg_int("BOT_QUIET_HOURS_MAX_NUM_PREDICT", 0)
            if quiet_max > 0:
                reduced_val = min(reduced_val, quiet_max)
            log.info("quiet hours num_predict reduced: %s -> %s (ratio=%.2f)", base_val, reduced_val, ratio)
            return reduced_val

        return base_val

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        try:
            # 1. 他BotおよびBot自身（bot=True）の発言は最上流で早期スキップ（自己ループ・他Botクロストーク防止）
            if getattr(message.author, "bot", False):
                own_bot_uid = self.bot.user.id if getattr(self, "bot", None) and self.bot.user else None
                if own_bot_uid is not None and author_id(message) == own_bot_uid:
                    record_bot_sent_message(
                        channel_id(message),
                        message,
                        kind="reply" if getattr(message, "reference", None) is not None else "post",
                        overwrite_same_id=False,
                        text=content(message),
                    )
                log.debug(
                    "TRACE on_message: ignoring bot message cid=%s author=%s",
                    channel_id(message),
                    author_id(message),
                )
                return

            # 他Bot宛てのメッセージ（他Botへのメンション、他Botへの返信、他Bot名での呼びかけ）は最上流で完全遮断
            # （ログ汚染・混在防止、感情値・感情理由・Presenceの誤更新防止、不要返信の遮断）
            bot_user_id = self.bot.user.id if self.bot.user else None
            from front.discord.common.bot_identity import is_message_addressed_to_other_bot
            if is_message_addressed_to_other_bot(message, bot_user_id=bot_user_id, bot=self.bot):
                log.debug(
                    "TRACE on_message: message is addressed to another bot, skipping cid=%s author=%s",
                    channel_id(message),
                    author_id(message),
                )
                return

            a_id = author_id(message)
            ignored_user_ids = cfg_int_set("IGNORE_USER_IDS")
            if a_id in ignored_user_ids:
                log.debug("TRACE on_message: ignore user drop channel=%s author=%s", channel_id(message), a_id)
                return

            try:
                from harness.agent.prompt_parser.prompt_manager.conversation_activity import mark_channel_activity

                _activity_cid = channel_id(message)
                if _activity_cid is not None:
                    mark_channel_activity(_activity_cid)
            except Exception:
                log.debug("conversation activity mark failed (human message)", exc_info=True)

            # 管理者テキストコマンド (!bot start / !bot stop / !bot status) の判定
            msg_text = content(message).strip()
            is_admin_cmd = bool(msg_text.startswith("!bot"))
            if is_admin_cmd:
                if hasattr(self, "_handle_admin_text_command"):
                    handled = await self._handle_admin_text_command(message)
                    if handled:
                        return

            # プレフィックスコマンド判定：有効なテキストコマンドならAI返信キューへの投入を抑止
            if msg_text.startswith("!") or msg_text.startswith("！"):
                get_context_fn = getattr(self.bot, "get_context", None)
                if callable(get_context_fn):
                    with contextlib.suppress(Exception):
                        ctx = await get_context_fn(message)
                        if getattr(ctx, "valid", False):
                            log.info("TRACE on_message: message is a valid command (%s), skipping AI chat pipeline", getattr(ctx, "command", None))
                            return

            # Bot停止中（スタンバイ中）ガード: AIチャット返信・自発発言等を完全にスキップ
            if not getattr(self, "is_active", True):
                log.debug("TRACE on_message: bot is inactive (stopped). skipping message cid=%s author=%s", channel_id(message), a_id)
                return

            cid = channel_id(message)
            bot_user_id = self.bot.user.id if self.bot.user else None
            kind = _get_channel_kind(message)

            # 歌唱中チャンネル、またはゲーム中チャンネル（うみがめ・20doors）であるかの判定
            channel_umigame_active = (cid in self.umigame_states) if (cid is not None and hasattr(self, "umigame_states")) else False
            channel_twenty_doors_busy = (
                self._is_twenty_doors_busy_channel(cid)
                if (cid is not None and hasattr(self, "_is_twenty_doors_busy_channel"))
                else False
            )
            is_singing_active = bool(
                cid is not None
                and hasattr(self, "is_singing_active_in_channel")
                and self.is_singing_active_in_channel(cid)
            )

            # 2. 担当チャンネル外（kind == "none"）かつ 進行中ゲーム等でもないメッセージは最上流で早期スキップ
            # （他Botや他チャンネルで行われている会話・返信のログ混信および不要なAPI通信を完全に遮断）
            if kind == "none" and not channel_umigame_active and not channel_twenty_doors_busy and not is_singing_active:
                log.debug("TRACE on_message: non-target channel message skipped cid=%s author=%s", cid, a_id)
                return

            force_response = await _is_force_response_trigger(message, bot_user_id)

            # このBotが関与するチャンネル・メッセージのみINFOログを出力
            log.info(
                "TRACE on_message: entered guild=%s channel=%s author=%s kind=%s content=%r",
                getattr(message.guild, "id", None), cid, a_id, kind, content(message)
            )

            # 発言者のプロファイルを最新情報で更新・追跡
            if message.guild is not None:
                try:
                    await self._record_message_author_profile(message)
                except Exception as e:
                    log.debug("record message author profile skipped: %r", e)

            # 歌唱中チャンネルでの中断判定：停止指示があれば即座にキャンセル
            if is_singing_active and is_singing_stop_command(content(message)):
                log.info("TRACE on_message: singing stop command received channel=%s author=%s", cid, a_id)
                stopped = await self._stop_singing_from_message(message)
                if stopped:
                    return

            # 画像が含まれるメッセージはカウントやレートリミットの対象外とする
            has_image = message_has_image(message)

            # サブチャンネル（other）における通常メッセージ数の記録（クールダウン・間隔制御用）
            if kind == "other" and a_id != bot_user_id and cid is not None and not has_image:
                current_other_count = _record_other_channel_message(self, cid)
                log.info("TRACE on_message: other channel message recorded cid=%s count=%d", cid, current_other_count)
            try:
                await self._maybe_capture_feedback(message, bot_user_id=bot_user_id)
            except Exception as e:
                log.exception("feedback capture failed: %s", e)

            try:
                await self._maybe_schedule_img2chan_thread_post(message)
            except Exception as e:
                log.warning("img2chan auto post schedule skipped channel=%s author=%s err=%r", channel_id(message), a_id, e)

            rate_limited = False
            if kind != "none" and a_id != bot_user_id and not has_image:
                rate_limited = _is_rate_limited(self.channel_rate_limit_hits, message)
            if rate_limited:
                self._record_unreplied_message(message, bot_user_id=bot_user_id)
                log.info("TRACE on_message: rate limit drop channel=%s author=%s content=%r", channel_id(message), a_id, content(message))
                return

            # 静かな時間帯（生活リズム）における通常発言（非メンション）の抑制（BAN-139）
            if not force_response and self._is_quiet_hours():
                self._record_unreplied_message(message, bot_user_id=bot_user_id)
                log.info("message skipped: reason=quiet_hours (non-mention ignored during sleep window)")
                return

            # 苛立ちクールダウン発動中の通常発言（非メンション）の抑制 (改善3)
            try:
                from front.discord.common.frustration import is_in_cooldown
                g_id = getattr(message.guild, "id", 0) or 0
                if not force_response and is_in_cooldown(guild_id=g_id, channel_id=cid or 0, user_id=a_id or 0):
                    self._record_unreplied_message(message, bot_user_id=bot_user_id)
                    log.info("TRACE message skipped: reason=frustration_cooldown cid=%s author=%s", cid, a_id)
                    return
            except Exception as e:
                log.debug("frustration cooldown check skipped: %r", e)

            flag_armed = bool(kind == "other" and not force_response and has_force_next_reply_flag(self, cid))
            flag_inflight = bool(kind == "other" and not force_response and is_force_next_reply_inflight(self, cid))
            if flag_inflight:
                ignored, ch_kind = True, kind
                log.info(
                    "TRACE other_channel_decision: cid=%s force_next_reply already in-flight (suppressed duplicate pass message_id=%s)",
                    cid,
                    getattr(message, "id", None),
                )
            else:
                ignored, ch_kind = _should_ignore(message, bot_user_id, force_response=force_response, cog=self)
            passed_by_force_next_reply = bool(flag_armed and not flag_inflight and not ignored)
            log.info(
                "TRACE on_message: after _should_ignore channel=%s author=%s ignored=%s kind=%s",
                channel_id(message), a_id, ignored, ch_kind
            )
            if ignored:
                if kind != "none" and a_id != bot_user_id and not getattr(message.author, "bot", False):
                    self._record_unreplied_message(message, bot_user_id=bot_user_id)
                    self._maybe_trigger_passive_channel_maintenance(message)
                    if cid is not None:
                        self._maybe_schedule_passive_memory_update(message, cid)
                return

            self._mark_human_activity(message)

            try:
                await maybe_record_reply_feedback(self, message, bot_user_id=bot_user_id)
            except Exception as e:
                log.warning("[FEEDBACK] reply feedback hook failed: %r", e)

            # 歌唱開始リクエスト判定（メンション等の強制返答トリガー時）
            if force_response and hasattr(self, "_handle_sing_request"):
                song_title = extract_song_title(content(message))
                if song_title:
                    log.info("TRACE on_message: singing start request channel=%s author=%s song=%r", cid, a_id, song_title)
                    handled = await self._handle_sing_request(message, song_title)
                    if handled:
                        return

            # ゲーム起動リクエスト：キューを経由せず即時処理
            if await self._is_twenty_doors_start_request(message):
                handled = await self._start_20doors_from_message(message)
                if handled:
                    return

            if await self._is_tier_game_start_request(message):
                handled = await self._start_tier_game_from_message(message)
                if handled:
                    return

            # ゲーム中チャンネル（うみがめ・20doors）：キューを通さず即時処理
            if channel_umigame_active or channel_twenty_doors_busy:
                await self._process_queued_message(message, force_response=force_response)
                return

            # --- 優先度付きキュー管理 ---
            high_priority_reply = bool(force_response or passed_by_force_next_reply)
            priority = REPLY_PRIORITY_FORCE if high_priority_reply else REPLY_PRIORITY_NORMAL
            max_queue_size = cfg_int("REPLY_QUEUE_MAX_SIZE", 3)
            # メンション・返信・/bot_next_reply は優先度が高いため、通常制限より多くのキューイングを許容する
            max_force_queue_size = max(max_queue_size * 3, 10)

            current_qsize = self._reply_queue.qsize()
            if high_priority_reply:
                if current_qsize >= max_force_queue_size:
                    self._record_unreplied_message(message, bot_user_id=bot_user_id)
                    log.info(
                        "TRACE on_message: priority queue full for force reply (size=%d/%d) drop channel=%s author=%s",
                        current_qsize, max_force_queue_size, channel_id(message), a_id,
                    )
                    return
            else:
                if self._queue_blocked or current_qsize >= max_queue_size:
                    self._queue_blocked = True
                    self._record_unreplied_message(message, bot_user_id=bot_user_id)
                    log.info(
                        "TRACE on_message: queue full/blocked (size=%d/%d) drop normal reply channel=%s author=%s",
                        current_qsize, max_queue_size, channel_id(message), a_id,
                    )
                    return
                # サブチャンネル自発返信の同一チャンネル重複防止
                # 既にキュー内待機中または処理中の自発返信がある場合はスキップ
                if kind == "other" and cid is not None:
                    active_cids = getattr(self, "_active_normal_reply_cids", None)
                    if active_cids is not None and cid in active_cids:
                        self._record_unreplied_message(message, bot_user_id=bot_user_id)
                        log.info(
                            "TRACE on_message: normal reply already active/queued for channel=%s drop channel=%s author=%s",
                            cid, cid, a_id,
                        )
                        return

            log.info(
                "TRACE on_message: enqueue (priority=%d size=%d) channel=%s author=%s",
                priority, current_qsize + 1, channel_id(message), a_id,
            )

            if preempt_background_llm_tasks(self, reason=f"user_message:channel={channel_id(message)}") > 0:
                log.info("TRACE on_message: preempting background LLM task for user message channel=%s", channel_id(message))

            marked_force_inflight = False
            if not force_response and cid is not None:
                active_cids = getattr(self, "_active_normal_reply_cids", None)
                if active_cids is not None:
                    active_cids.add(cid)
                if kind == "other":
                    reset_other_channel_message_count_only(self, cid)
                    log.info("TRACE on_message: reset other channel message count on normal reply enqueue cid=%s", cid)
                    if passed_by_force_next_reply:
                        marked_force_inflight = mark_force_next_reply_inflight(self, cid, message)

            self._reply_queue_seq = getattr(self, "_reply_queue_seq", 0) + 1
            try:
                await self._reply_queue.put((priority, self._reply_queue_seq, message, force_response))
            except BaseException as put_err:
                if marked_force_inflight:
                    release_force_next_reply_inflight(
                        self,
                        cid,
                        message,
                        reason=f"enqueue_error:{type(put_err).__name__}",
                    )
                raise
            refresh_fn = getattr(self, "_refresh_user_reply_done_event", None)
            if callable(refresh_fn):
                refresh_fn()
            else:
                reply_evt = getattr(self, "_user_reply_done_event", None)
                if reply_evt is not None:
                    reply_evt.clear()

        except Exception as e:
            log.exception("ollama chat failed: %s", e)
            if not getattr(message.author, "bot", False):
                with contextlib.suppress(Exception):
                    await message.reply("AI応答でエラーが発生しました。\n", mention_author=False)

    async def _process_queued_message(
        self,
        message: discord.Message,
        *,
        force_response: bool = False,
    ) -> None:
        """返答タスクの重処理部分。キューワーカーまたはゲームチャンネルの即時処理から呼び出される。"""
        self._active_user_reply_turn_count = getattr(self, "_active_user_reply_turn_count", 0) + 1
        reply_evt = getattr(self, "_user_reply_done_event", None)
        if reply_evt is not None:
            reply_evt.clear()
        turn_budget_started = False
        turn_budget_logged = False
        cid = channel_id(message)
        try:
            a_id = author_id(message)
            bot_user_id = self.bot.user.id if self.bot.user else None
            from front.discord.common.bot_identity import is_message_addressed_to_other_bot
            if is_message_addressed_to_other_bot(message, bot_user_id=bot_user_id, bot=self.bot):
                log.debug("TRACE _process_queued_message: message is addressed to another bot, skipping cid=%s author=%s", cid, a_id)
                record_force_next_reply_failure_reason(self, cid, message, "addressed_to_other_bot")
                return

            if not force_response and getattr(self, "_is_stale_reply", None) and self._is_stale_reply(message, is_direct=False):
                log.info(
                    "TRACE _process_queued_message: queued message is stale before processing, skipping cid=%s author=%s message_id=%s",
                    cid, a_id, getattr(message, "id", None),
                )
                record_force_next_reply_failure_reason(self, cid, message, "stale_before_processing")
                return

            if not self._can_send_to_channel(message, cid):
                record_force_next_reply_failure_reason(self, cid, message, "cannot_send_to_channel")
                return

            start_turn_budget(resolve_turn_budget_sec())
            turn_budget_started = True

            channel_umigame_active = cid in self.umigame_states
            try:
                runtime: MessageRuntime | None = await self._get_or_build_runtime(message)
                if runtime is None:
                    record_force_next_reply_failure_reason(self, cid, message, "runtime_none")
                    return
                turn_budget = {
                    "analyzer": 1,
                    "research_decision": 0,
                    "emotion_score": 0,
                    "main": 1,
                    "memory": 1,
                    "thought": 0,
                }
                setattr(runtime, "llm_budget", turn_budget)
                setattr(self, "_current_turn_llm_budget", turn_budget)
                try:
                    await self.should_research_for_reply(runtime, message=message, force_response=force_response)
                except Exception as e:
                    log.warning(
                        "TRACE on_message: reply research decision skipped channel=%s author=%s err=%r",
                        cid, a_id, e,
                    )
                if self._should_ignore_non_twenty_doors_message(runtime):
                    log.info(
                        "TRACE on_message: active 20doors unrelated message ignored channel=%s author=%s",
                        cid, a_id,
                    )
                    record_force_next_reply_failure_reason(self, cid, message, "active_20doors_unrelated")
                    return
                if getattr(runtime, "is_twenty_doors_reply", False):
                    log.info("TRACE on_message: active 20doors message channel=%s author=%s", cid, a_id)
                    handled = await self._handle_active_20doors_message(message, runtime)
                    log.info("TRACE on_message: active 20doors handled=%s channel=%s author=%s", handled, cid, a_id)
                    if handled:
                        record_force_next_reply_failure_reason(self, cid, message, "active_20doors_handled")
                        return
                if channel_umigame_active and not getattr(runtime, "is_umigame_reply", False):
                    log.info(
                        "TRACE on_message: active umigame unrelated message ignored channel=%s author=%s",
                        cid, a_id,
                    )
                    record_force_next_reply_failure_reason(self, cid, message, "active_umigame_unrelated")
                    return
                if getattr(runtime, "is_umigame_reply", False):
                    log.info("TRACE on_message: active umigame message channel=%s author=%s", cid, a_id)
                    handled = await self._handle_active_umigame_message(message, runtime)
                    log.info("TRACE on_message: active umigame handled=%s channel=%s author=%s", handled, cid, a_id)
                    record_force_next_reply_failure_reason(self, cid, message, "active_umigame_handled")
                    return

                incoming_scores: dict[str, float] | None = None
                incoming_appraisal: str | None = None
                incoming_reaction: str = "NONE"
                emotion_update_scores: dict[str, float] | None = None
                emotion_update_appraisal: str | None = None
                if emotion_scoring_enabled():
                    if cfg_bool("EMOTION_PREREPLY_LLM_ENABLED", False):
                        try:
                            model_getter = getattr(self, "_emotion_scorer_model_for_release", None)
                            if callable(model_getter):
                                model_name = str(model_getter() or "").strip()
                                if model_name:
                                    runtime.utility_models_used.add(model_name)
                            _t0_emotion_pre = time.monotonic()
                            try:
                                incoming_scores, incoming_appraisal, incoming_reaction = await asyncio.wait_for(
                                    self._score_emotion_with_appraisal(runtime),
                                    timeout=self._emotion_prereply_timeout_sec(),
                                )
                            finally:
                                record_turn_budget_call("emotion_prereply", time.monotonic() - _t0_emotion_pre)
                            emotion_update_scores = incoming_scores
                            emotion_update_appraisal = incoming_appraisal
                        except asyncio.TimeoutError:
                            log.warning("TRACE on_message: pre-reply emotion scoring timed out channel=%s author=%s", cid, a_id)
                        except Exception as e:
                            log.warning("TRACE on_message: pre-reply emotion scoring failed channel=%s author=%s err=%r", cid, a_id, e)
                    if incoming_scores is None:
                        fallback_emotion = getattr(self, "_heuristic_emotion_with_appraisal_for_text", None)
                        if callable(fallback_emotion):
                            text = runtime.effective_user_text or runtime.original_user_text or ""
                            incoming_scores, incoming_appraisal, incoming_reaction = fallback_emotion(text)
                            
                            # We intentionally DO NOT set emotion_update_scores = incoming_scores here.
                            # Setting it would cause synchronous _update_emotion_state to run and set emotion_already_updated=True,
                            # which skips the background LLM emotion scoring (and thus prevents emoji reactions from being generated).
                            # By leaving emotion_update_scores as None, we allow the background task to perform the full LLM evaluation.

                emotion_already_updated = False
                if emotion_update_scores is not None:
                    try:
                        await self._update_emotion_state(
                            runtime,
                            incoming_scores=emotion_update_scores,
                            incoming_appraisal=emotion_update_appraisal,
                        )
                        emotion_already_updated = True
                    except Exception as e:
                        log.warning("sync emotion update failed: %r", e)
                try:
                    await self._maybe_finalize_pending_habit_turn(
                        runtime,
                        incoming_emotion_scores=incoming_scores,
                    )
                except Exception as e:
                    log.warning("habit reward update skipped: %r", e)

                log.info("TRACE on_message: before _maybe_add_scored_reaction channel=%s author=%s", cid, a_id)
                try:
                    await asyncio.wait_for(
                        self._maybe_add_scored_reaction(message, incoming_reaction),
                        timeout=cfg_float("EMOTION_REACTION_TIMEOUT_SEC", 5.0),
                    )
                except asyncio.TimeoutError:
                    log.warning(
                        "TRACE on_message: _maybe_add_scored_reaction timed out channel=%s author=%s",
                        cid, a_id,
                    )
                except Exception as e:
                    log.warning(
                        "TRACE on_message: _maybe_add_scored_reaction skipped channel=%s author=%s err=%r",
                        cid, a_id, e,
                    )
                log.info("TRACE on_message: after _maybe_add_scored_reaction channel=%s author=%s", cid, a_id)

                # 静かな時間帯（生活リズム）におけるメンション・直接リプライの人間らしい応答遅延
                if force_response and self._is_quiet_hours():
                    delay = self._get_quiet_hours_delay()
                    log.info("quiet hours delay applied: delay=%.2fs channel=%s author=%s", delay, cid, a_id)
                    await asyncio.sleep(delay)

                log.info("TRACE on_message: before _send_contextual_reaction channel=%s author=%s force_response=%s", cid, a_id, force_response)
                await self._send_contextual_reaction(
                    message,
                    runtime=runtime,
                    incoming_emotion_scores=incoming_scores,
                    force_response=force_response,
                )
                log.info("TRACE on_message: after _send_contextual_reaction channel=%s author=%s", cid, a_id)

                if not emotion_already_updated:
                    self._schedule_emotion_update(
                        message,
                        runtime=runtime,
                        incoming_scores=emotion_update_scores if emotion_update_scores is not None else incoming_scores,
                        incoming_appraisal=emotion_update_appraisal,
                        incoming_reaction=incoming_reaction,
                    )
                self._log_llm_call_budget(runtime)
                self._log_turn_budget()
                turn_budget_logged = True
            except asyncio.CancelledError:
                record_force_next_reply_failure_reason(self, cid, message, "cancelled")
                raise
            except Exception as e:
                log.exception("_process_queued_message failed channel=%s author=%s: %s", cid, a_id, e)
                report_error("events._process_queued_message", e)
                record_force_next_reply_failure_reason(self, cid, message, f"exception:{type(e).__name__}")
                if isinstance(e, discord.Forbidden) and getattr(e, "code", None) == 50013:
                    self._mark_channel_no_send(cid)
                    log.warning("[SEND_PERMISSION] recorded no-send channel=%s (50013)", cid)
                if not getattr(message.author, "bot", False):
                    with contextlib.suppress(Exception):
                        await message.reply("AI応答でエラーが発生しました。\n", mention_author=False)
        finally:
            release_force_next_reply_inflight(self, cid, message, reason="not_sent")
            if turn_budget_started and not turn_budget_logged:
                with contextlib.suppress(Exception):
                    self._log_turn_budget()
            clear_turn_budget()
            self._active_user_reply_turn_count = max(
                0, getattr(self, "_active_user_reply_turn_count", 1) - 1
            )
            refresh_fn = getattr(self, "_refresh_user_reply_done_event", None)
            if callable(refresh_fn):
                refresh_fn()
            elif reply_evt is not None and getattr(self, "_active_user_reply_count", 0) == 0 and self._active_user_reply_turn_count == 0:
                reply_evt.set()

    async def _passive_memory_drain_loop(self) -> None:
        if passive_memory_drain_loop is None or PassiveMemoryQueue is None:
            return
        def _last_ts() -> float:
            try:
                from harness.agent.prompt_parser.prompt_manager.conversation_activity import last_activity_ts
                return float(last_activity_ts())
            except Exception:
                return 0.0
        def _is_busy() -> bool:
            fn = getattr(self, "_is_user_reply_busy", None)
            if callable(fn) and fn():
                return True
            return should_pause_background_llm_for_force_next_reply(self)
        def _settings() -> dict[str, Any]:
            return {"enabled": cfg_bool("MEMORY_PASSIVE_IDLE_GATE_ENABLED", True), "idle_sec": cfg_float("MEMORY_PASSIVE_IDLE_SEC", 120.0), "max_wait_sec": cfg_float("MEMORY_PASSIVE_MAX_WAIT_SEC", 1800.0), "interval_sec": cfg_float("MEMORY_PASSIVE_DRAIN_INTERVAL_SEC", 20.0)}
        async def _run_job(job: Any) -> None:
            completed = await run_preemptible_background_llm_task(
                self,
                self._run_passive_memory_update(
                    job.message,
                    job.cid,
                    user_text=job.user_text,
                    should_update_summary=job.should_update_summary,
                ),
                label=f"passive_memory:{job.cid}",
            )
            if not completed:
                q = self._passive_memory_queue()
                if q is not None:
                    q.enqueue(job)
                    log.info(
                        "[PASSIVE_MEMORY] preempted and requeued: channel=%s pending=%d",
                        job.cid,
                        len(q),
                    )
        await passive_memory_drain_loop(self._passive_memory_queue(), run_job=_run_job, is_reply_busy=_is_busy, last_activity_ts_fn=_last_ts, settings_fn=_settings, log=log)
