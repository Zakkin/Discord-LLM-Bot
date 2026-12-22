"""ReplySendingMixin から分離した送信・分割送信・直接返信判定メソッド群（§198）。"""
from __future__ import annotations

import asyncio
import contextlib
import random
import re
from typing import Any, Awaitable, Callable, Sequence, TYPE_CHECKING

import discord

from lib.config_utils import cfg_persona_namespace
from ollama_bot.common.ollama_helpers import (
    extract_first_user_facing_reply,
    looks_like_abnormal_assistant_reply,
    sanitize_generated_reply,
)
from ollama_bot.ollama_chat_.ollama_chat_helpers import (
    channel_id,
    display_name,
    recent_context_items,
)
from front.discord.force_next_reply import (
    consume_force_next_reply_on_sent,
    is_force_next_reply_owner,
    record_force_next_reply_failure_reason,
)
from front.discord.reply.classifier import decide_reply_mode, is_stale_reply
from front.discord.reply.feedback_mining import record_bot_sent_message
from harness.agent.prompt_parser.parser.reply_helpers import _format_reply
from front.discord.reply.reply_core_common import (
    _AIZUCHI_PATTERN,
    _OllamaChatReplyCoreBase,
    _split_reply_text,
    ReplyTargetDeletedError,
    cfg,
    cfg_bool,
    cfg_float,
    cfg_int,
    log,
)

try:
    from harness.agent.hooks import REPLY_PRE_SEND, HookContext, run_hooks
    _HOOKS_AVAILABLE = True
except Exception:  # pragma: no cover
    _HOOKS_AVAILABLE = False


class _ReplySendingPartsMixin(_OllamaChatReplyCoreBase):
    """ReplySendingMixin の送信・分割送信・直接リプライ判定・相槌リアクション化メソッド群。"""

    if TYPE_CHECKING:
        async def _run_semantic_send_gate(
            self,
            *,
            path: str,
            reply: str,
            user_text: str = "",
            bot_previous_text: str = "",
            context_lines: Sequence[str] | None = None,
            regenerate_fn: Callable[..., Awaitable[str]] | None = None,
            on_violation: str = "adopt",
            intent_info: dict[str, Any] | None = None,
            denied_claims: list[dict[str, str]] | None = None,
            recent_events: list[dict[str, Any]] | None = None,
            current_speaker: str | None = None,
            bot_name: str | None = None,
            message: Any = None,
            runtime: Any = None,
            bot_identity: Any = None,
            channel_id: int | str | None = None,
            reaction_fallback_used: bool = False,
            recent_human_texts: Sequence[str] | None = None,
        ) -> tuple[str, str]: ...

    def _is_hooks_available(self) -> bool:
        return _HOOKS_AVAILABLE

    def _sending_cfg(self, name: str, default: Any = None) -> Any:
        return cfg(name, default)

    def _sending_cfg_bool(self, name: str, default: bool = False) -> bool:
        return cfg_bool(name, default)

    def _sending_cfg_float(self, name: str, default: float = 0.0) -> float:
        return cfg_float(name, default)

    def _sending_cfg_int(self, name: str, default: int = 0) -> int:
        return cfg_int(name, default)

    def _sending_cfg_persona_namespace(self) -> str:
        return cfg_persona_namespace(custom_cfg=self._sending_cfg)

    async def _store_bot_utterance(
        self,
        message: discord.Message,
        raw_reply: str,
        *,
        reference_note: str | None = None,
    ) -> None:
        try:
            cleaned_reply = extract_first_user_facing_reply(raw_reply)
            if cleaned_reply and not looks_like_abnormal_assistant_reply(cleaned_reply):
                guild_obj = getattr(message, "guild", None)
                channel_obj = getattr(message, "channel", None)
                add_fn = getattr(self.memory_store, "add_bot_utterance", None)
                if callable(add_fn):
                    try:
                        await add_fn(
                            persona=self._sending_cfg_persona_namespace(),
                            guild_id=getattr(guild_obj, "id", None),
                            channel_id=getattr(channel_obj, "id", None),
                            content=cleaned_reply,
                            reference_note=reference_note,
                        )
                    except TypeError:
                        await add_fn(
                            persona=self._sending_cfg_persona_namespace(),
                            guild_id=getattr(guild_obj, "id", None),
                            channel_id=getattr(channel_obj, "id", None),
                            content=cleaned_reply,
                        )
                store = getattr(self, "memory_store", None)
                add_act_fn = getattr(store, "add_bot_activity", None)
                if callable(add_act_fn) and bool(self._sending_cfg("ACTIVITY_LOG_ENABLED", True)):
                    try:
                        await add_act_fn(
                            persona=self._sending_cfg_persona_namespace(),
                            front="discord",
                            kind="reply",
                            summary=cleaned_reply[:400],
                            detail=reference_note[:80] if reference_note else None,
                            guild_id=getattr(guild_obj, "id", None),
                            channel_id=getattr(channel_obj, "id", None),
                        )
                    except Exception as act_e:
                        log.debug("failed to store bot activity (reply): %s", act_e)
        except Exception as e:
            log.exception("bot utterance save failed: %s", e)

    async def _record_reaction_activity(self, message: discord.Message, emoji: str) -> None:
        if not bool(self._sending_cfg("ACTIVITY_LOG_ENABLED", True)):
            return
        store = getattr(self, "memory_store", None)
        add_act_fn = getattr(store, "add_bot_activity", None)
        if not callable(add_act_fn):
            return
        try:
            target_author = (display_name(message) if message is not None else "").strip() or "誰か"
            target_content = str(getattr(message, "content", "") or "").strip().replace("\n", " ")[:80]
            summary = f"{target_author}の発言『{target_content}』に{emoji}を付けた"
            guild_obj = getattr(message, "guild", None)
            channel_obj = getattr(message, "channel", None)
            await add_act_fn(
                persona=self._sending_cfg_persona_namespace(),
                front="discord",
                kind="reaction",
                summary=summary[:400],
                guild_id=getattr(guild_obj, "id", None),
                channel_id=getattr(channel_obj, "id", None),
            )
        except Exception as e:
            log.debug("failed to record reaction activity: %s", e)

    def _should_use_direct_reply(
        self,
        message: discord.Message,
        *,
        is_direct: bool = False,
        reply: str = "",
    ) -> bool:
        if self._sending_cfg_bool("ALWAYS_CHANNEL_SEND", False):
            return False
        if self._sending_cfg_bool("ALWAYS_DIRECT_REPLY", False):
            return True
        if is_direct and not self._sending_cfg_bool("DIRECT_REPLY_ON_MENTION", True):
            return False

        # 後方互換・強制返信フラグ: DIRECT_REPLY_RATE >= 1.0 の場合は即座に True
        rate = self._sending_cfg_float("DIRECT_REPLY_RATE", 0.0)
        if rate >= 1.0:
            return True

        cid = channel_id(message) if message is not None else None
        cache = getattr(self, "channel_context_cache", None)
        queue = cache.get(cid) if cache and cid is not None else None
        tracker = getattr(self, "thread_tracker", None)
        bot_user_id = self.bot.user.id if getattr(getattr(self, "bot", None), "user", None) else None
        return decide_reply_mode(
            target_message=message,
            reply_text=reply,
            is_direct=is_direct,
            context_queue=queue,
            thread_tracker=tracker,
            bot_user_id=bot_user_id,
        )

    def _is_stale_reply(
        self,
        message: discord.Message | None,
        *,
        is_direct: bool = False,
    ) -> bool:
        if message is None:
            return False
        cid = channel_id(message)
        if not is_direct and is_force_next_reply_owner(self, cid, message):
            elapsed_sec = self._calculate_message_elapsed_sec(message)
            gap = self._calculate_channel_gap(message)
            eff_elapsed = cfg_float("STALE_REPLY_ELAPSED_THRESHOLD", 120.0)
            eff_gap = cfg_int("STALE_REPLY_GAP_THRESHOLD", 2)
            if elapsed_sec > eff_elapsed and gap >= eff_gap:
                log.info(
                    "TRACE other_channel_decision: cid=%s force_next_reply bypassing stale drop elapsed_sec=%.1f gap=%d message_id=%s",
                    cid,
                    elapsed_sec,
                    gap,
                    getattr(message, "id", None),
                )
            return False
        queue = self._get_channel_context_queue(message)
        bot_user_id = self.bot.user.id if getattr(getattr(self, "bot", None), "user", None) else None
        return is_stale_reply(
            message,
            is_direct=is_direct,
            context_queue=queue,
            bot_user_id=bot_user_id,
        )

    async def _reply_to_message(
        self,
        target_message: discord.Message,
        reply: str,
        *,
        mention_author: bool = False,
        is_direct: bool = False,
        drop_if_target_deleted: bool = False,
    ) -> discord.Message:
        try:
            from harness.agent.prompt_parser.prompt_manager.conversation_activity import mark_channel_activity

            mark_channel_activity(int(getattr(target_message.channel, "id", 0) or 0))
        except Exception:
            log.debug("conversation activity mark failed (bot reply)", exc_info=True)
        raw_reply = str(reply or "").strip()
        payload = _format_reply(reply)
        if self._should_use_direct_reply(target_message, reply=raw_reply, is_direct=is_direct):
            try:
                sent = await target_message.reply(payload, mention_author=mention_author)
            except discord.NotFound:
                if drop_if_target_deleted:
                    log.info(
                        "reply target deleted; dropping non-direct reply (message_id=%s)",
                        getattr(target_message, "id", None),
                    )
                    raise ReplyTargetDeletedError(str(getattr(target_message, "id", "")))
                log.info("reply target disappeared; falling back to channel send (message_id=%s)", getattr(target_message, "id", None))
                sent = await target_message.channel.send(payload)
            except discord.Forbidden as e:
                # 160002: Cannot reply without permission to read message history
                # 50013: Missing Permissions (general send/reply permission)
                err_code = getattr(e, "code", None)
                if err_code in (160002, 50013):
                    log.warning(
                        "reply forbidden (code=%s); falling back to channel send (message_id=%s channel=%s)",
                        err_code,
                        getattr(target_message, "id", None),
                        getattr(getattr(target_message, "channel", None), "id", None),
                    )
                    sent = await target_message.channel.send(payload)
                else:
                    raise
            except discord.HTTPException as e:
                if getattr(e, "code", None) == 50035 and "Unknown message" in str(e):
                    if drop_if_target_deleted:
                        log.info(
                            "reply target deleted; dropping non-direct reply (message_id=%s)",
                            getattr(target_message, "id", None),
                        )
                        raise ReplyTargetDeletedError(str(getattr(target_message, "id", "")))
                    log.info(
                        "reply target unknown; falling back to channel send (message_id=%s, code=%s)",
                        getattr(target_message, "id", None),
                        getattr(e, "code", None),
                    )
                    sent = await target_message.channel.send(payload)
                else:
                    raise
        else:
            sent = await target_message.channel.send(payload)
        record_bot_sent_message(
            getattr(getattr(target_message, "channel", None), "id", None),
            sent,
            kind="reply",
            overwrite_same_id=True,
            text=payload,
        )
        return sent

    def _resolve_send_other_names(
        self,
        message: discord.Message | None,
        target_name: str,
    ) -> set[str]:
        """送信直前にサニタイズ対象とする他者名（直近会話話者、返信元作成者、メンション対象等）を収集する。"""
        other_names: set[str] = set()
        clean_target = (target_name or "").strip()
        if message is None:
            return other_names

        cid = getattr(getattr(message, "channel", None), "id", None)
        # 1. チャンネル直近キャッシュから取得
        if cid:
            cached_items = recent_context_items(
                self.channel_context_cache,
                cid,
                before_message=message,
                max_age_sec=3600,
            )
            for item in cached_items:
                line = str(item.get("line") or "")
                line_no_ts = re.sub(r"^\[\d{1,2}:\d{2}(?::\d{2})?\]\s*", "", line.strip())
                if ":" in line_no_ts:
                    speaker_part = line_no_ts.split(":", 1)[0].strip()
                    speaker = re.sub(r"\s*(?:\([^)]*\)|\[[^\]]*\])\s*$", "", speaker_part).strip()
                    if speaker and speaker != clean_target:
                        other_names.add(speaker)

        # 2. 返信元の親メッセージ（reference）の作成者名を無条件で追加
        ref = getattr(message, "reference", None)
        if ref:
            ref_msg = getattr(ref, "resolved", None) or getattr(ref, "cached_message", None)
            if ref_msg is not None:
                ref_author = display_name(ref_msg).strip()
                if ref_author and ref_author != clean_target:
                    other_names.add(ref_author)
                ref_raw_author = getattr(getattr(ref_msg, "author", None), "name", "")
                if ref_raw_author and ref_raw_author != clean_target:
                    other_names.add(ref_raw_author)
            mid = getattr(ref, "message_id", None)
            if mid and cid:
                q = self.channel_context_cache.get(cid)
                if q:
                    for itm in q:
                        if itm.get("id") == mid:
                            line = str(itm.get("line") or "")
                            line_no_ts = re.sub(r"^\[\d{1,2}:\d{2}(?::\d{2})?\]\s*", "", line.strip())
                            if ":" in line_no_ts:
                                speaker_part = line_no_ts.split(":", 1)[0].strip()
                                spk = re.sub(r"\s*(?:\([^)]*\)|\[[^\]]*\])\s*$", "", speaker_part).strip()
                                if spk and spk != clean_target:
                                    other_names.add(spk)

        # 3. メンションされているユーザーの名前を追加
        for m in getattr(message, "mentions", []) or []:
            m_name = display_name(m).strip()
            if m_name and m_name != clean_target:
                other_names.add(m_name)
            raw_name = getattr(m, "name", "")
            if raw_name and raw_name != clean_target:
                other_names.add(raw_name)

        # 4. スレッド作成者等の追跡
        ch = getattr(message, "channel", None)
        if ch is not None:
            thread_owner = getattr(ch, "owner", None)
            if thread_owner is not None:
                to_name = display_name(thread_owner).strip()
                if to_name and to_name != clean_target:
                    other_names.add(to_name)

        # 5. 発言者本人の生アカウント名（サーバーニックネームと乖離している場合の多重防御）
        author = getattr(message, "author", None)
        if author is not None:
            raw_author = getattr(author, "name", "")
            if raw_author and raw_author != clean_target:
                other_names.add(raw_author)

        return other_names

    def _resolve_aizuchi_emoji(self, text: str) -> str:
        """相槌テキストに応じた絵文字を決定する。"""
        if any(m in text for m in ("わはは", "あはは", "草", "笑")):
            return "😆"
        if any(m in text for m in ("すごい", "すごーい", "いいね")):
            return "✨"
        if any(m in text for m in ("了解", "おっけー", "オッケー", "はい")):
            return "🙆"
        if any(m in text for m in ("おつかれ", "お疲れ", "感謝", "ありがとう")):
            return "🙏"
        return "👍"

    async def _send_reply(
        self,
        message: discord.Message,
        reply: str,
        *,
        is_direct: bool = False,
        reference_note: str | None = None,
        runtime: Any = None,
        path: str | None = None,
        user_text: str | None = None,
        bot_previous_text: str | None = None,
        context_lines: Sequence[str] | None = None,
        regenerate_fn: Callable[..., Awaitable[str]] | None = None,
        on_violation: str = "adopt",
        intent_info: dict[str, Any] | None = None,
        bot_identity: Any = None,
        recent_human_texts: Sequence[str] | None = None,
    ) -> discord.Message | None:
        try:
            from harness.agent.prompt_parser.prompt_manager.conversation_activity import mark_channel_activity

            mark_channel_activity(int(getattr(message.channel, "id", 0) or 0))
        except Exception:
            log.debug("conversation activity mark failed (bot reply)", exc_info=True)
        if self._is_stale_reply(message, is_direct=is_direct):
            elapsed_sec = self._calculate_message_elapsed_sec(message)
            gap = self._calculate_channel_gap(message)
            log.info(
                "TRACE stale reply dropped: channel=%s message_id=%s author=%s elapsed_sec=%.1f gap=%d (conversation already moved forward)",
                getattr(message, "channel", None),
                getattr(message, "id", None),
                getattr(message, "author", None),
                elapsed_sec,
                gap,
            )
            record_force_next_reply_failure_reason(self, channel_id(message), message, "stale_reply")
            return None

        bot_uid = self.bot.user.id if getattr(getattr(self, "bot", None), "user", None) else None
        target_name = (display_name(message) if message is not None else "").strip()
        other_names = self._resolve_send_other_names(message, target_name)
        raw_reply = sanitize_generated_reply(
            str(reply or "").strip(),
            bot_user_id=bot_uid,
            replacement_name=target_name,
            target_name=target_name,
            other_names=other_names,
            user_text=str(getattr(message, "content", "") or ""),
        )

        should_run_gate = (
            path is not None
            or user_text is not None
            or bot_previous_text is not None
            or context_lines is not None
            or regenerate_fn is not None
            or recent_human_texts is not None
        )
        if should_run_gate:
            eff_user_text = (
                user_text
                if user_text is not None
                else (
                    (
                        getattr(runtime, "effective_user_text", None)
                        or getattr(runtime, "original_user_text", None)
                        or str(getattr(message, "content", "") or "")
                    )
                    if runtime is not None
                    else str(getattr(message, "content", "") or "")
                )
            )
            eff_context_lines = (
                list(context_lines)
                if context_lines is not None
                else list(getattr(runtime, "context_lines", None) or [])
            )
            gated_reply, gate_action = await self._run_semantic_send_gate(
                path=path or "reply",
                reply=raw_reply,
                user_text=str(eff_user_text or ""),
                bot_previous_text=bot_previous_text or "",
                context_lines=eff_context_lines,
                regenerate_fn=regenerate_fn,
                on_violation=on_violation,
                intent_info=intent_info,
                current_speaker=target_name,
                message=message,
                runtime=runtime,
                bot_identity=bot_identity,
                recent_human_texts=recent_human_texts,
            )
            if gate_action == "reaction_fallback":
                fallback_emoji = "🙏"
                safe_add = getattr(self, "_safe_add_reaction", None)
                if callable(safe_add):
                    await safe_add(message, fallback_emoji)
                elif hasattr(message, "add_reaction"):
                    with contextlib.suppress(Exception):
                        await message.add_reaction(fallback_emoji)
                await self._record_reaction_activity(message, fallback_emoji)
                if runtime is not None:
                    with contextlib.suppress(Exception):
                        setattr(runtime, "semantic_guard_reaction_fallback_used", True)
                log.info(
                    "TRACE reply fell back to reaction by send gate: channel=%s message_id=%s emoji=%s",
                    getattr(message, "channel", None),
                    getattr(message, "id", None),
                    fallback_emoji,
                )
                record_force_next_reply_failure_reason(self, channel_id(message), message, "send_gate_reaction_fallback")
                return None
            if gate_action == "regenerated":
                raw_reply = sanitize_generated_reply(
                    str(gated_reply or "").strip(),
                    bot_user_id=bot_uid,
                    replacement_name=target_name,
                    target_name=target_name,
                    other_names=other_names,
                    user_text=str(getattr(message, "content", "") or ""),
                )
            else:
                raw_reply = gated_reply

        # ステップ3: 相槌のリアクション化
        # 返信文が12文字以内の相槌パターンであり、かつ random.random() < REPLY_REACTION_ONLY_RATE の場合、
        # 文章送信を行わず _safe_add_reaction で感情に応じた絵文字を付与して終了する（メンション返信時は除外）
        is_aizuchi = (
            not is_direct
            and len(raw_reply) <= 12
            and bool(_AIZUCHI_PATTERN.match(raw_reply))
        )
        if is_aizuchi:
            reaction_only_rate = self._sending_cfg_float("REPLY_REACTION_ONLY_RATE", 0.0)
            if reaction_only_rate > 0.0 and random.random() < reaction_only_rate:
                emoji = self._resolve_aizuchi_emoji(raw_reply)
                safe_add = getattr(self, "_safe_add_reaction", None)
                if callable(safe_add):
                    await safe_add(message, emoji)
                elif hasattr(message, "add_reaction"):
                    with contextlib.suppress(Exception):
                        await message.add_reaction(emoji)
                await self._record_reaction_activity(message, emoji)
                log.info(
                    "TRACE reply converted to reaction: channel=%s message_id=%s reply=%r emoji=%s",
                    getattr(message, "channel", None),
                    getattr(message, "id", None),
                    raw_reply,
                    emoji,
                )
                record_force_next_reply_failure_reason(self, channel_id(message), message, "aizuchi_reaction_only")
                return None

        if self._is_hooks_available():
            _hook_outcome = run_hooks(
                REPLY_PRE_SEND,
                HookContext(
                    point=REPLY_PRE_SEND,
                    front="discord",
                    text=raw_reply,
                    metadata={
                        "channel_id": getattr(getattr(message, "channel", None), "id", None),
                        "user_id": getattr(getattr(message, "author", None), "id", None),
                    },
                ),
            )
            if _hook_outcome.blocked:
                log.warning("[discord] フックにより返信送信を見送り: reason=%s", _hook_outcome.reason)
                record_force_next_reply_failure_reason(self, channel_id(message), message, "hook_blocked")
                return None
            raw_reply = _hook_outcome.text

        # ステップ2: タイピング表示付き分割送信の実装
        split_enabled = self._sending_cfg_bool("REPLY_SPLIT_ENABLED", False)
        max_chunks = self._sending_cfg_int("REPLY_SPLIT_MAX_CHUNKS", 3)
        chunks = _split_reply_text(raw_reply, max_chunks=max_chunks) if split_enabled else [raw_reply]

        if not chunks:
            chunks = [raw_reply]

        # 1. 先頭チャンク: 既存ロジック（直接リプライ要否に従う）で送信
        first_chunk = chunks[0]
        try:
            sent = await self._reply_to_message(
                message,
                first_chunk,
                mention_author=False,
                is_direct=is_direct,
                drop_if_target_deleted=not is_direct,
            )
        except ReplyTargetDeletedError:
            record_force_next_reply_failure_reason(self, channel_id(message), message, "target_deleted")
            return None

        log.info(
            "TRACE sent reply: channel=%s target_author=%s sent_id=%s content=%r",
            getattr(message, "channel", None),
            getattr(message, "author", None),
            getattr(sent, "id", None),
            first_chunk,
        )

        # 2. 2つ目以降のチャンク: タイピング表示付き送信
        if len(chunks) > 1:
            channel = getattr(message, "channel", None)
            sec_per_char = self._sending_cfg_float("REPLY_TYPING_SEC_PER_CHAR", 0.05)
            remaining_chunks = list(chunks[1:])

            for idx, chunk in enumerate(remaining_chunks, start=2):
                typing_delay = max(0.8, min(3.0, len(chunk) * sec_per_char))
                try:
                    if channel is not None and hasattr(channel, "typing"):
                        async with channel.typing():
                            await asyncio.sleep(typing_delay)
                    else:
                        await asyncio.sleep(typing_delay)

                    if channel is not None and hasattr(channel, "send"):
                        chunk_sent = await channel.send(chunk)
                        record_bot_sent_message(
                            getattr(channel, "id", None),
                            chunk_sent,
                            kind="reply",
                            overwrite_same_id=True,
                            text=chunk,
                        )
                        log.info(
                            "TRACE sent reply chunk: channel=%s chunk_idx=%d/%d content=%r",
                            channel,
                            idx,
                            len(chunks),
                            chunk,
                        )
                except Exception as e:
                    log.warning("failed to send chunk %d/%d; attempting fallback combine send: %r", idx, len(chunks), e)
                    # 3. 送信例外時は残りのチャンクを1つにまとめて即時送信するフォールバック
                    current_remaining = [chunk] + remaining_chunks[idx - 1 :]
                    combined = " ".join(current_remaining)
                    if channel is not None and hasattr(channel, "send"):
                        try:
                            fallback_sent = await channel.send(combined)
                            record_bot_sent_message(
                                getattr(channel, "id", None),
                                fallback_sent,
                                kind="reply",
                                overwrite_same_id=True,
                                text=combined,
                            )
                            log.info("TRACE sent fallback combined chunk: channel=%s content=%r", channel, combined)
                        except Exception as fb_err:
                            log.error("failed to send combined fallback chunks: %r", fb_err)
                    break

        effective_note = reference_note
        if effective_note is None and runtime is not None:
            effective_note = getattr(runtime, "utterance_reference_note", None) or None

        try:
            await self._store_bot_utterance(message, raw_reply, reference_note=effective_note)
        except TypeError:
            await self._store_bot_utterance(message, raw_reply)

        if sent is not None and path != "timeout_fallback":
            consume_force_next_reply_on_sent(self, channel_id(message), message)

        if sent is not None and hasattr(self, "_append_sent_message"):
            self._append_sent_message(sent, full_text=raw_reply)

        if runtime is not None and sent is not None:
            with contextlib.suppress(Exception):
                setattr(runtime, "assistant_text", raw_reply)

        return sent

    async def _send_provisional_reply(
        self,
        message: discord.Message,
        reply: str,
        *,
        is_direct: bool = False,
    ) -> discord.Message:
        return await self._reply_to_message(message, reply, mention_author=False, is_direct=is_direct)

    async def _send_followup_reply(
        self,
        parent_message: discord.Message,
        reply: str,
        *,
        is_direct: bool = True,
        runtime: Any = None,
        path: str | None = None,
        user_text: str | None = None,
        bot_previous_text: str | None = None,
        context_lines: Sequence[str] | None = None,
        intent_info: dict[str, Any] | None = None,
        bot_identity: Any = None,
    ) -> discord.Message:
        bot_uid = self.bot.user.id if getattr(getattr(self, "bot", None), "user", None) else None
        target_name = (display_name(parent_message) if parent_message is not None else "").strip()
        other_names = self._resolve_send_other_names(parent_message, target_name)
        raw_reply = sanitize_generated_reply(
            str(reply or "").strip(),
            bot_user_id=bot_uid,
            replacement_name=target_name,
            target_name=target_name,
            other_names=other_names,
            user_text=str(getattr(parent_message, "content", "") or ""),
        )
        should_run_gate = (
            path is not None
            or user_text is not None
            or bot_previous_text is not None
            or context_lines is not None
        )
        if should_run_gate:
            eff_user_text = (
                user_text
                if user_text is not None
                else (
                    (
                        getattr(runtime, "effective_user_text", None)
                        or getattr(runtime, "original_user_text", None)
                        or ""
                    )
                    if runtime is not None
                    else ""
                )
            )
            eff_context_lines = (
                list(context_lines)
                if context_lines is not None
                else list(getattr(runtime, "context_lines", None) or [])
            )
            eff_speaker = (
                (
                    getattr(runtime, "author_display_name", None)
                    or getattr(runtime, "author_name", None)
                    or target_name
                )
                if runtime is not None
                else target_name
            )
            raw_reply, _ = await self._run_semantic_send_gate(
                path=path or "followup",
                reply=raw_reply,
                user_text=str(eff_user_text or ""),
                bot_previous_text=bot_previous_text or "",
                context_lines=eff_context_lines,
                regenerate_fn=None,
                on_violation="adopt",
                intent_info=intent_info,
                current_speaker=str(eff_speaker or "").strip(),
                message=parent_message,
                runtime=runtime,
                bot_identity=bot_identity,
            )
        sent = await self._reply_to_message(parent_message, raw_reply, mention_author=False, is_direct=is_direct)
        log.info(
            "TRACE sent reply: channel=%s target_author=%s sent_id=%s content=%r",
            getattr(parent_message, "channel", None),
            getattr(parent_message, "author", None),
            getattr(sent, "id", None),
            raw_reply,
        )
        await self._store_bot_utterance(parent_message, raw_reply)
        if runtime is not None and sent is not None:
            with contextlib.suppress(Exception):
                setattr(runtime, "assistant_text", raw_reply)
        return sent


__all__ = ["_ReplySendingPartsMixin"]
