"""リアクション、送信権限、フィードバック、補助ループ、プロファイル同期を担当するイベント Mixin。"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Any, Callable, Coroutine

import discord
from discord.ext import commands

from ollama_bot.common.config_helpers import cfg, cfg_int, cfg_persona_namespace
from harness.agent.prompt_parser.parser import habit_policy
from front.discord.common.bot_identity import resolve_bot_identity
from front.discord.common.discord_helpers import (
    append_context_message,
    author_id,
    channel_id,
    content,
    resolve_reference_message,
)
from harness.agent.prompt_parser.prompt_manager.history_helpers import (
    find_recent_bot_and_user_pair,
    safe_message_content,
)
from ollama_bot.ollama_chat_.ollama_chat_helpers import (
    _infer_feedback_type,
    _looks_like_negative_habit_followup,
    _looks_like_reactionish_followup,
    _user_valence_improved_for_habit,
    looks_like_feedback_text,
)
from front.discord.force_next_reply import release_force_next_reply_inflight
from front.discord.turn_budget import format_turn_budget_breakdown, get_turn_budget_snapshot
from ollama_bot.ollama_chat_.ollama_chat_types import MessageRuntime
try:
    from front.discord.passive_memory_queue import PassiveMemoryQueue
except ImportError:
    PassiveMemoryQueue = None  # type: ignore[assignment,misc]

from front.discord.events_parts.base import (
    NO_SEND_CHANNEL_TTL_SEC,
    _EventsPartsBase,
    _looks_like_tier_game_start_text,
    _normalize_channel_id,
    report_error,
)

log = logging.getLogger("ollama_bot.ollama_chat_.events")


class _EventsReactionsAndProfilesMixin(_EventsPartsBase):
    def _is_reaction_blocked_error(self, exc: Exception) -> bool:
        if not isinstance(exc, discord.Forbidden):
            return False
        code = getattr(exc, "code", None)
        if code == 90001:
            return True
        return "Reaction blocked" in str(exc)

    async def _safe_add_reaction(self, message: discord.Message, emoji: str) -> bool:
        try:
            await message.add_reaction(emoji)
            if hasattr(self, "_record_reaction_activity"):
                await self._record_reaction_activity(message, emoji)
            elif hasattr(self, "memory_store"):
                add_act_fn = getattr(self.memory_store, "add_bot_activity", None)
                if callable(add_act_fn) and bool(cfg("ACTIVITY_LOG_ENABLED", True)):
                    try:
                        from ollama_bot.common.discord_helpers import display_name
                        target_author = display_name(message) or "誰か"
                        target_content = str(getattr(message, "content", "") or "").strip().replace("\n", " ")[:80]
                        summary = f"{target_author}の発言『{target_content}』に{emoji}を付けた"
                        await add_act_fn(
                            persona=cfg_persona_namespace(custom_cfg=cfg),
                            front="discord",
                            kind="reaction",
                            summary=summary[:400],
                            guild_id=getattr(message.guild, "id", None) if hasattr(message, "guild") else None,
                            channel_id=getattr(message.channel, "id", None) if hasattr(message, "channel") else None,
                        )
                    except Exception as e:
                        log.debug("failed to record reaction activity from events: %s", e)
            return True
        except Exception as e:
            if self._is_reaction_blocked_error(e):
                log.info(
                    "reaction blocked; skip add_reaction channel=%s message=%s emoji=%r",
                    channel_id(message), getattr(message, "id", None), emoji
                )
                return False
            log.exception("add reaction failed: %s", e)
            return False

    async def _safe_remove_own_reaction(self, message: discord.Message, emoji: str) -> bool:
        if not self.bot.user:
            return False
        try:
            await message.remove_reaction(emoji, self.bot.user)
            return True
        except Exception as e:
            if self._is_reaction_blocked_error(e):
                log.info(
                    "reaction blocked; skip remove_reaction channel=%s message=%s emoji=%r",
                    channel_id(message), getattr(message, "id", None), emoji
                )
                return False
            log.exception("remove reaction failed: %s", e)
            return False

    def _record_unreplied_message(self, message: discord.Message, *, bot_user_id: int | None) -> None:
        """返信を行わない（ドロップ/無視/レート制限）メッセージをコンテキストキャッシュとスレッドトラッカーに記録する。"""
        cid = channel_id(message)
        a_id = author_id(message)
        if cid is not None and a_id != bot_user_id and not getattr(message.author, "bot", False):
            append_context_message(self.channel_context_cache, message, bot_user_id=bot_user_id)
            if hasattr(self, "thread_tracker") and self.thread_tracker:
                self.thread_tracker.record_message(
                    message,
                    bot_user_id=bot_user_id,
                    bot_identity=resolve_bot_identity(bot=self.bot, message=message),
                )

    def _get_no_send_channels(self) -> dict[int, float]:
        """送信不可チャンネルの一時記録（channel_id -> monotonic 時刻）を返す。"""
        channels = getattr(self, "_no_send_channels", None)
        if not isinstance(channels, dict):
            channels = {}
            setattr(self, "_no_send_channels", channels)
        return channels

    def _mark_channel_no_send(self, cid: int | None) -> None:
        """指定チャンネルを一定時間送信不可として記録する。"""
        key = _normalize_channel_id(cid)
        if key is None:
            return
        self._get_no_send_channels()[key] = time.monotonic()

    def _is_channel_no_send(self, cid: int | None) -> bool:
        """指定チャンネルが送信不可として記録中（TTL 内）なら True を返す。期限切れ時は破棄する。"""
        key = _normalize_channel_id(cid)
        if key is None:
            return False
        channels = getattr(self, "_no_send_channels", None)
        if not isinstance(channels, dict):
            return False
        recorded_at = channels.get(key)
        if recorded_at is None:
            return False
        if (time.monotonic() - recorded_at) >= NO_SEND_CHANNEL_TTL_SEC:
            channels.pop(key, None)
            return False
        return True

    def _can_send_to_channel(self, message: discord.Message, cid: int | None) -> bool:
        """生成開始前に送信先チャンネルの権限を確認する（判定不能・例外時は fail-open）。"""
        if self._is_channel_no_send(cid):
            log.info("[SEND_PERMISSION] skipped: channel=%s reason=recorded_no_send", cid)
            return False
        try:
            channel = getattr(message, "channel", None)
            guild = getattr(message, "guild", None) or getattr(channel, "guild", None)
            me = getattr(guild, "me", None) if guild is not None else None
            perms_fn = getattr(channel, "permissions_for", None) if channel is not None else None
            if me is None or not callable(perms_fn):
                return True
            perms = perms_fn(me)
            if perms is None:
                return True
            raw_view = getattr(perms, "view_channel", None)
            raw_send = getattr(perms, "send_messages", None)
            view_ok = True if raw_view is None else bool(raw_view)
            send_ok = True if raw_send is None else bool(raw_send)
            if not (view_ok and send_ok):
                self._mark_channel_no_send(cid)
                log.warning(
                    "[SEND_PERMISSION] channel=%s lacks send permission (view=%s send=%s); skipping generation",
                    cid,
                    view_ok,
                    send_ok,
                )
                return False
        except Exception as e:
            log.debug("[SEND_PERMISSION] permission precheck failed (fail-open): channel=%s err=%r", cid, e)
        return True

    async def _maybe_capture_feedback(self, message: discord.Message, *, bot_user_id: int | None) -> None:
        if bot_user_id is None or getattr(message.author, "bot", False):
            return
        feedback_text = content(message)
        if not looks_like_feedback_text(feedback_text):
            return

        persona = cfg_persona_namespace(custom_cfg=cfg)
        guild_id = getattr(message.guild, "id", None)
        cid = channel_id(message)
        uid = author_id(message)
        try:
            bot_msg, prev_user_msg = await find_recent_bot_and_user_pair(
                message,
                bot_user_id=bot_user_id,
                limit=12,
            )
        except Exception as e:
            log.exception("feedback history fetch failed: %s", e)
            return

        if bot_msg is None:
            return

        assistant_text = safe_message_content(bot_msg)
        if not assistant_text:
            return

        try:
            feedback_id = await self.memory_store.add_feedback_item(
                persona=persona,
                guild_id=guild_id,
                channel_id=cid,
                user_id=uid,
                original_user_text=safe_message_content(prev_user_msg),
                assistant_text=assistant_text,
                feedback_text=feedback_text,
                corrected_assistant_text=None,
                feedback_type=_infer_feedback_type(feedback_text),
                accepted=False,
            )
            log.info("feedback item saved: id=%s persona=%s channel=%s user=%s", feedback_id, persona, cid, uid)
        except Exception as e:
            log.exception("feedback save failed: %s", e)

    def _log_llm_call_budget(self, runtime: MessageRuntime | None = None) -> None:
        """1ターンの返信処理完了時に、用途別LLM呼び出し回数を1行で出力する。"""
        if runtime is not None and getattr(runtime, "_llm_budget_logged", False):
            return
        if runtime is not None:
            setattr(runtime, "_llm_budget_logged", True)

        budget = getattr(runtime, "llm_budget", None)
        if not isinstance(budget, dict):
            budget = getattr(self, "_current_turn_llm_budget", None)
        if not isinstance(budget, dict):
            budget = {
                "analyzer": 1,
                "research_decision": 0,
                "emotion_score": 0,
                "main": 1,
                "memory": 1,
                "thought": 0,
            }
        log.info(
            "[LLM_CALL_BUDGET] turn calls: analyzer=%d research_decision=%d emotion_score=%d main=%d memory=%d thought=%d",
            int(budget.get("analyzer", 0)),
            int(budget.get("research_decision", 0)),
            int(budget.get("emotion_score", 0)),
            int(budget.get("main", 0)),
            int(budget.get("memory", 0)),
            int(budget.get("thought", 0)),
        )

    def _log_turn_budget(self) -> None:
        elapsed_sec, budget_sec, exceeded, skipped_steps = get_turn_budget_snapshot()
        skipped_str = ",".join(skipped_steps) if skipped_steps else "none"
        breakdown_str = format_turn_budget_breakdown()
        log.info(
            "[TURN_BUDGET] elapsed_sec=%.1f budget_sec=%.1f exceeded=%s skipped=%s breakdown=%s",
            elapsed_sec,
            budget_sec,
            exceeded,
            skipped_str,
            breakdown_str,
        )

    async def _is_tier_game_start_request(self, message: discord.Message) -> bool:
        text = str(content(message) or "")
        if not _looks_like_tier_game_start_text(text):
            return False

        bot_user_id = self.bot.user.id if self.bot.user else None
        if bot_user_id is None:
            return False
        if any(getattr(user, "id", None) == bot_user_id for user in (getattr(message, "mentions", None) or [])):
            return True

        ref_msg = await resolve_reference_message(message)
        if ref_msg and author_id(ref_msg) == bot_user_id:
            return True

        # 専用チャンネル（TIER_GAME_CHANNEL_ID）での発言であればメンションなしでも開始可能
        tier_channel_id = int(cfg("TIER_GAME_CHANNEL_ID", 0) or 0)
        if tier_channel_id > 0 and channel_id(message) == tier_channel_id:
            from front.discord.common.bot_identity import is_target_of_command
            return is_target_of_command(self.bot, message)

        return False

    async def _start_tier_game_from_message(self, message: discord.Message) -> bool:
        get_cog_fn = getattr(self.bot, "get_cog", None)
        if not callable(get_cog_fn):
            return False
        tier_cog = get_cog_fn("TierGameCog")
        if tier_cog is None:
            return False
        get_context_fn = getattr(self.bot, "get_context", None)
        if not callable(get_context_fn):
            return False
        try:
            ctx = await get_context_fn(message)
        except Exception:
            return False
        cmd = getattr(tier_cog, "cmd_tier_game", None)
        if callable(cmd):
            log.info(
                "TRACE on_message: invoking TierGameCog.cmd_tier_game from chat text channel=%s author=%s",
                channel_id(message),
                author_id(message),
            )
            await cmd(ctx)
            return True
        return False

    def _background_task_needs_restart(self, task: asyncio.Task | None) -> bool:
        if task is None:
            return True
        return bool(task.done())

    def _start_background_task_if_needed(
        self,
        attr_name: str,
        coro_factory: Callable[[], Coroutine[Any, Any, None]] | None,
    ) -> None:
        if coro_factory is None or not callable(coro_factory):
            return
        task = getattr(self, attr_name, None)
        if not self._background_task_needs_restart(task):
            return
        if task is not None and task.done():
            with contextlib.suppress(asyncio.CancelledError, Exception):
                exc = task.exception()
                if exc is not None:
                    log.warning("restarting background task attr=%s after failure: %r", attr_name, exc)
        setattr(self, attr_name, asyncio.create_task(coro_factory()))

    async def _research_followup_loop(self) -> None:
        from front.discord.research_followup import run_research_followup_loop
        await run_research_followup_loop(self)

    async def _game_pool_replenish_loop(self) -> None:
        await self.bot.wait_until_ready()
        interval_sec = max(float(cfg("GAME_POOL_REPLENISH_INTERVAL_SEC", 300.0) or 300.0), 60.0)
        target_umigame_count = int(cfg("GAME_POOL_TARGET_UMIGAME_COUNT", 3) or 3)
        target_twenty_doors_count = int(cfg("GAME_POOL_TARGET_TWENTY_DOORS_COUNT", 3) or 3)
        
        while not self.bot.is_closed():
            await asyncio.sleep(interval_sec)
            try:
                if not hasattr(self, "game_pool_manager"):
                    continue
                counts = self.game_pool_manager.get_counts()
                
                # umigame replenish
                if counts["umigame"] < target_umigame_count:
                    if hasattr(self, "_generate_umigame_for_pool"):
                        log.info("replenishing umigame pool...")
                        item = await self._generate_umigame_for_pool()
                        if item:
                            await self.game_pool_manager.push_umigame(item)
                            log.info("umigame pool replenished (count=%d)", counts["umigame"] + 1)
                
                # 20doors replenish
                if counts["twenty_doors"] < target_twenty_doors_count:
                    if hasattr(self, "_generate_twenty_doors_for_pool"):
                        log.info("replenishing twenty_doors pool...")
                        item = await self._generate_twenty_doors_for_pool()
                        if item:
                            await self.game_pool_manager.push_twenty_doors(item)
                            log.info("twenty_doors pool replenished (count=%d)", counts["twenty_doors"] + 1)
                            
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("game pool replenish loop failed: %r", e)

    async def _habit_decay_loop(self) -> None:
        await self.bot.wait_until_ready()
        interval_sec = max(float(cfg("HABIT_DECAY_INTERVAL_SEC", 86400.0) or 86400.0), 3600.0)
        while not self.bot.is_closed():
            await asyncio.sleep(interval_sec)
            try:
                await habit_policy.decay_old_habits(
                    self.memory_store,
                    persona=cfg_persona_namespace(custom_cfg=cfg),
                )
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("habit decay loop failed: %r", e)

    async def _maybe_finalize_pending_habit_turn(
        self,
        runtime: MessageRuntime,
        *,
        incoming_emotion_scores: dict[str, float] | None,
    ) -> None:
        key = (getattr(runtime, "cid", None), getattr(runtime, "user_id", None))
        pending = self._pending_habit_turns.pop(key, None)
        if not pending:
            return

        used_at_raw = pending.get("used_at", time.time())
        used_at_val = float(used_at_raw) if isinstance(used_at_raw, (int, float)) else time.time()
        elapsed_sec = max(time.time() - used_at_val, 0.0)
        pending_scores = pending.get("emotion_scores") if isinstance(pending, dict) else None
        pending_scores_dict = pending_scores if isinstance(pending_scores, dict) else None
        user_text = str(getattr(runtime, "original_user_text", "") or "")
        reward = habit_policy.compute_turn_reward(
            user_replied_quickly=elapsed_sec <= 120.0,
            conversation_continued=bool(user_text.strip()),
            no_negative_follow=not _looks_like_negative_habit_followup(user_text),
            user_valence_improved=_user_valence_improved_for_habit(
                pending_scores_dict,
                incoming_emotion_scores,
            ),
            got_reaction=_looks_like_reactionish_followup(user_text),
        )
        await habit_policy.update_habit(
            self.memory_store,
            persona=str(pending.get("persona") or cfg_persona_namespace(custom_cfg=cfg)),
            context_key=str(pending.get("context_key", "") or ""),
            action_style=str(pending.get("action_style", "") or ""),
            reward=reward,
        )

    async def _reply_queue_worker(self) -> None:
        """優先度付きキューから返答タスクを優先度順・到着順に取り出して処理するワーカーループ。"""
        log.info("reply queue worker started")
        while True:
            try:
                priority, _seq, message, force_response = await self._reply_queue.get()
                cid = channel_id(message)
                log.info(
                    "TRACE queue worker: dequeue (priority=%d remaining=%d) channel=%s author=%s",
                    priority, self._reply_queue.qsize(), cid, author_id(message),
                )
                try:
                    await self._process_queued_message(message, force_response=force_response)
                finally:
                    release_force_next_reply_inflight(self, cid, message, reason="worker_exit_without_send")
                    if not force_response and cid is not None:
                        active_cids = getattr(self, "_active_normal_reply_cids", None)
                        if active_cids is not None:
                            active_cids.discard(cid)
                    self._reply_queue.task_done()
                    # 通常キュー上限未満になったらブロック解除
                    if self._queue_blocked and self._reply_queue.qsize() < cfg_int("REPLY_QUEUE_MAX_SIZE", 3):
                        self._queue_blocked = False
                        log.info("reply queue drained below limit: unblocking new tasks")
            except asyncio.CancelledError:
                log.info("reply queue worker cancelled")
                break
            except Exception as e:
                log.exception("reply queue worker unexpected error: %s", e)
                report_error("events._reply_queue_worker", e)

    def _passive_memory_queue(self) -> Any:
        q = getattr(self, "_passive_memory_pending_queue", None)
        if q is None and PassiveMemoryQueue is not None:
            q = PassiveMemoryQueue(max_size=cfg_int("MEMORY_PASSIVE_QUEUE_MAX", 50))
            setattr(self, "_passive_memory_pending_queue", q)
        return q

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        first_ready = not self.topic_started
        if first_ready:
            self.topic_started = True
            await self._load_emotion_state()
            await self._load_user_relationships()
            if self.emotion_state.last_human_message_ts > 0:
                self._last_managed_human_message_ts = float(self.emotion_state.last_human_message_ts)
            else:
                self._last_managed_human_message_ts = time.time()
            try:
                await self._bootstrap_emotion_base_name()
                await self._sync_emotion_presence(force=True)
            except Exception as e:
                log.warning("initial emotion presence sync failed: %r", e)
            asyncio.create_task(self._sync_all_guild_members())
        self._ensure_background_tasks_started()

    async def _record_message_author_profile(self, message: discord.Message) -> None:
        """メッセージ発言者の最新プロファイル（表示名・ロール等）をDBに記録する。"""
        if message.guild is None or not hasattr(self, "memory_store"):
            return
        author = message.author
        if not isinstance(author, (discord.Member, discord.User)):
            return

        roles: list[str] = []
        if isinstance(author, discord.Member):
            roles = [r.name for r in author.roles if r.name != "@everyone"]

        avatar_url = str(author.display_avatar.url) if hasattr(author, "display_avatar") and author.display_avatar else None
        joined_at = author.joined_at.isoformat() if hasattr(author, "joined_at") and author.joined_at else None
        created_at = author.created_at.isoformat() if hasattr(author, "created_at") and author.created_at else None

        await self.memory_store.upsert_user_profile(
            guild_id=message.guild.id,
            user_id=author.id,
            current_name=author.name,
            current_display_name=author.display_name,
            roles=roles,
            avatar_url=avatar_url,
            joined_at=joined_at,
            created_at=created_at,
        )

    async def _sync_all_guild_members(self) -> None:
        """起動時に全ギルドのメンバー情報を走査してプロファイルを初期同期する（バックグラウンド非同期タスク）。"""
        await self.bot.wait_until_ready()
        await asyncio.sleep(2.0)
        try:
            for guild in self.bot.guilds:
                try:
                    if hasattr(guild, "chunk"):
                        await guild.chunk()
                except Exception as e:
                    log.debug("guild.chunk failed for %s: %r", getattr(guild, "id", None), e)
                for member in guild.members:
                    if getattr(member, "bot", False):
                        continue
                    try:
                        roles = [r.name for r in member.roles if r.name != "@everyone"]
                        avatar_url = str(member.display_avatar.url) if member.display_avatar else None
                        joined_at = member.joined_at.isoformat() if member.joined_at else None
                        created_at = member.created_at.isoformat() if member.created_at else None
                        await self.memory_store.upsert_user_profile(
                            guild_id=guild.id,
                            user_id=member.id,
                            current_name=member.name,
                            current_display_name=member.display_name,
                            roles=roles,
                            avatar_url=avatar_url,
                            joined_at=joined_at,
                            created_at=created_at,
                        )
                    except Exception as e:
                        log.debug("failed to sync member %s in guild %s: %r", member.id, guild.id, e)
            log.info("finished background guild members profile sync")
        except Exception as e:
            log.warning("guild members profile sync task failed: %r", e)

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        """メンバーのニックネームやロール変更を検知してエイリアス・プロファイルを自動更新する。"""
        if getattr(after, "bot", False) or not hasattr(self, "memory_store"):
            return
        try:
            old_disp = before.display_name
            new_disp = after.display_name
            old_nick = before.nick
            new_nick = after.nick

            new_alias = None
            if old_disp != new_disp:
                new_alias = old_disp
            elif old_nick and old_nick != new_nick:
                new_alias = old_nick

            roles = [r.name for r in after.roles if r.name != "@everyone"]
            avatar_url = str(after.display_avatar.url) if after.display_avatar else None
            joined_at = after.joined_at.isoformat() if after.joined_at else None
            created_at = after.created_at.isoformat() if after.created_at else None

            await self.memory_store.upsert_user_profile(
                guild_id=after.guild.id,
                user_id=after.id,
                current_name=after.name,
                current_display_name=after.display_name,
                new_alias=new_alias,
                roles=roles,
                avatar_url=avatar_url,
                joined_at=joined_at,
                created_at=created_at,
            )
            log.info(
                "user profile updated on_member_update: guild=%s user=%s name=%s display=%s new_alias=%s",
                after.guild.id, after.id, after.name, after.display_name, new_alias,
            )
        except Exception as e:
            log.warning("on_member_update profile update failed: %r", e)

    @commands.Cog.listener()
    async def on_user_update(self, before: discord.User, after: discord.User) -> None:
        """ユーザーのグローバル名やアカウント名変更を検知して更新する。"""
        if getattr(after, "bot", False) or not hasattr(self, "memory_store"):
            return
        try:
            old_name = before.name
            new_name = after.name
            old_global = getattr(before, "global_name", None) or old_name
            new_global = getattr(after, "global_name", None) or new_name

            new_alias = old_global if old_global != new_global else (old_name if old_name != new_name else None)

            avatar_url = str(after.display_avatar.url) if after.display_avatar else None
            created_at = after.created_at.isoformat() if after.created_at else None

            for guild in self.bot.guilds:
                if guild.get_member(after.id) is not None:
                    member = guild.get_member(after.id)
                    roles = [r.name for r in member.roles if r.name != "@everyone"] if member else []
                    disp = member.display_name if member else new_global
                    await self.memory_store.upsert_user_profile(
                        guild_id=guild.id,
                        user_id=after.id,
                        current_name=after.name,
                        current_display_name=disp,
                        new_alias=new_alias,
                        roles=roles,
                        avatar_url=avatar_url,
                        created_at=created_at,
                    )
            log.info("user profile updated on_user_update: user=%s name=%s new_alias=%s", after.id, after.name, new_alias)
        except Exception as e:
            log.warning("on_user_update profile update failed: %r", e)
