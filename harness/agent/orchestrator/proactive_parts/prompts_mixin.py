"""AIエージェント・ハーネス オーケストレーター 自発発話補助Mixin (proactive_parts/prompts_mixin.py)

AgentProactiveMixin から切り出した、テストの mock.patch 非依存なメソッド群を提供する。
循環参照防止のため、親の proactive モジュールを import しないこと。
"""
from __future__ import annotations

import contextlib
import logging
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, TYPE_CHECKING

import discord

from ollama_bot.common.ollama_helpers import (
    extract_first_user_facing_reply,
    looks_like_abnormal_assistant_reply,
    sanitize_generated_reply,
    truncate_text,
)
from harness.agent.prompt_parser.prompt_manager.retry_prompts import (
    append_chat_reply_output_suffix,
    build_output_only_retry_prompt,
)
from .helpers import (
    PROACTIVE_CANDIDATE_COMPARE_HEAD_MAX_CHARS,
    is_normal_reply_active,
    mark_normal_reply_active,
    mark_normal_reply_inactive,
    record_other_channel_message,
    reset_other_channel_message_count,
)
from .seed_cooldown import (
    DUPLICATE_REJECTION_VERDICTS,
    ProactiveSeedSelection,
    summarize_utterance_to_topic,
)

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from ollama_bot.ollama_chat_.ollama_chat_types import OllamaChatProtocol

    class _ProactivePartsBase(OllamaChatProtocol):
        def _proactive_num_predict(self) -> int | None: ...
        def _proactive_retry_num_predict(self) -> int | None: ...
        def _proactive_timeout_sec(self) -> float: ...
        def _is_proactive_reply_duplicate(
            self,
            reply: str,
            *,
            channel_id: int | None = None,
            recent_replies: list[str] | None = None,
            threshold: float | None = None,
        ) -> bool: ...
        async def _is_proactive_reply_discussed_topic(self, reply: str) -> bool: ...
else:
    _ProactivePartsBase = object


class _ProactivePartsMixin(_ProactivePartsBase):
    """自発的発言制御のうち mock.patch 非依存メソッド群を担う補助Mixin。"""

    def _get_proactive_failure_state(self) -> tuple[int, float]:
        raw_failures = getattr(self, "_proactive_consecutive_failures", 0)
        failures = (
            raw_failures
            if isinstance(raw_failures, int) and not isinstance(raw_failures, bool)
            else 0
        )
        raw_last_ts = getattr(self, "_proactive_last_attempt_ts", 0.0)
        last_ts = (
            float(raw_last_ts)
            if isinstance(raw_last_ts, (int, float)) and not isinstance(raw_last_ts, bool)
            else 0.0
        )
        return max(failures, 0), max(last_ts, 0.0)

    @property
    def active_normal_reply_cids(self) -> set[int]:
        """アクティブな通常返信のチャンネルID集合を取得する。"""
        active = getattr(self, "_active_normal_reply_cids", None)
        if active is None or not isinstance(active, set):
            active = set()
            with contextlib.suppress(Exception):
                setattr(self, "_active_normal_reply_cids", active)
        return active

    def is_normal_reply_active(self, cid: int | None) -> bool:
        """指定チャンネルで通常返信がアクティブか判定する。"""
        return is_normal_reply_active(self, cid)

    def mark_normal_reply_active(self, cid: int | None, *, is_other_channel: bool = False) -> bool:
        """指定チャンネルの通常返信をアクティブとしてマークする（重複時はFalse）。"""
        return mark_normal_reply_active(self, cid, is_other_channel=is_other_channel)

    def mark_normal_reply_inactive(self, cid: int | None) -> None:
        """指定チャンネルの通常返信アクティブ状態を解除する。"""
        mark_normal_reply_inactive(self, cid)

    def record_other_channel_message(self, cid: int | None) -> int:
        """サブチャンネルでのメッセージを受信記録する。"""
        return record_other_channel_message(self, cid)

    def reset_other_channel_message_count(self, cid: int | None) -> None:
        """サブチャンネルの未返信メッセージ数をリセットする。"""
        reset_other_channel_message_count(self, cid)

    def _record_proactive_topic(self, topic: str, *, is_label: bool = False) -> None:
        """送信済み自発発言の短い話題要約を内部キャッシュへ記録する（§212）。"""
        summary = summarize_utterance_to_topic(str(topic or ""), is_label=is_label)
        if not summary:
            return
        cache = getattr(self, "_recent_proactive_topics", None)
        if not isinstance(cache, deque):
            cache = deque(maxlen=20)
            with contextlib.suppress(Exception):
                setattr(self, "_recent_proactive_topics", cache)
        cache.append(summary)

    def _build_proactive_x_timeline_prompt(
        self,
        timeline_block: str,
        *,
        channel_context_block: str = "",
        recent_topics_block: str = "",
    ) -> str:
        parts = [
            "Xのタイムラインで見かけた投稿をきっかけにして、Discordの雑談チャンネルに自然な短い新しい話題を1つ投げて。",
            "投稿本文の丸写しや箇条書きは避け、日常の会話として自然に触れること。",
            "",
            "※最重要ルール:",
            "あなた自身がこのBot本人です。自分自身やこのAIシステムのことを『AIちゃん』『AI』『bot』などと第三者目線で語ってはいけません。",
            "必ず一人称で、相手に直接話しかける自然なセリフだけを出力してください。",
        ]
        if channel_context_block:
            parts.extend(["", channel_context_block])
        if recent_topics_block:
            parts.extend(["", recent_topics_block])
        parts.extend([
            "",
            "[Xタイムライン直近投稿]",
            timeline_block,
            "※直前の会話ログへの返事や既出話題への言及はせず、必ず上の[Xタイムライン直近投稿]の話題だけを自然に切り出してください。",
        ])
        return "\n".join(parts)

    def _build_proactive_img_prompt(
        self,
        catalog_block: str,
        *,
        channel_context_block: str = "",
        recent_topics_block: str = "",
    ) -> str:
        parts = [
            "ふたば☆ちゃんねるのIMG掲示板で見かけた面白いスレッドを材料にして、Discordの雑談チャンネルに自然な短い新しい話題を1つ投げて。",
            "スレッドの丸写しや箇条書きは避け、日常の会話として自然に触れること。",
            "",
            "※最重要ルール:",
            "あなた自身がこのBot本人です。自分自身やこのAIシステムのことを『AIちゃん』『AI』『bot』などと第三者目線で語ってはいけません。",
            "必ず一人称で、相手に直接話しかける自然なセリフだけを出力してください。",
        ]
        if channel_context_block:
            parts.extend(["", channel_context_block])
        if recent_topics_block:
            parts.extend(["", recent_topics_block])
        parts.extend([
            "",
            "[IMG 勢い上位スレッド]",
            catalog_block,
            "※直前の会話ログへの返事や既出話題への言及はせず、必ず上の[IMG 勢い上位スレッド]の話題だけを自然に切り出してください。",
        ])
        return "\n".join(parts)

    def _build_proactive_user_interest_prompt(
        self,
        interest_block: str,
        *,
        channel_context_block: str = "",
        recent_topics_block: str = "",
    ) -> str:
        parts = [
            "サーバーのメンバーが以前興味を持っていた話題をきっかけにして、Discordの雑談チャンネルに自然な短い新しい話題を1つ投げて。",
            "分析結果の読み上げや箇条書きは避け、日常の会話として自然に触れること。",
            "",
            "※最重要ルール:",
            "あなた自身がこのBot本人です。自分自身やこのAIシステムのことを『AIちゃん』『AI』『bot』などと第三者目線で語ってはいけません。",
            "必ず一人称で、相手に直接話しかける自然なセリフだけを出力してください。",
        ]
        if channel_context_block:
            parts.extend(["", channel_context_block])
        if recent_topics_block:
            parts.extend(["", recent_topics_block])
        parts.extend([
            "",
            "[サーバーメンバーの関心事]",
            interest_block,
            "※直前の会話ログへの返事や既出話題への言及はせず、必ず上の[サーバーメンバーの関心事]の話題だけを自然に切り出してください。",
        ])
        return "\n".join(parts)

    async def _resolve_proactive_channel(
        self,
        channel_id_value: int,
    ) -> discord.TextChannel | discord.Thread | None:
        channel = self.bot.get_channel(channel_id_value)
        if isinstance(channel, (discord.TextChannel, discord.Thread)):
            return channel

        fetch_channel = getattr(self.bot, "fetch_channel", None)
        if callable(fetch_channel):
            try:
                fetched = await fetch_channel(channel_id_value)
            except Exception as e:
                log.warning("proactive channel fetch failed channel_id=%s err=%r", channel_id_value, e)
            else:
                if isinstance(fetched, (discord.TextChannel, discord.Thread)):
                    return fetched
                log.warning(
                    "proactive channel fetch returned unsupported type channel_id=%s type=%s",
                    channel_id_value,
                    type(fetched).__name__,
                )
                return None

        if channel is None:
            log.warning("proactive channel is not cached channel_id=%s", channel_id_value)
        else:
            log.warning(
                "proactive channel has unsupported cached type channel_id=%s type=%s",
                channel_id_value,
                type(channel).__name__,
            )
        return None

    def _get_recent_assistant_utterances(
        self,
        channel_id: int | None = None,
        limit: int = 5,
    ) -> list[str]:
        """直近のBot自身の発言リスト（自発発話キャッシュおよびチャンネルコンテキスト）を取得する。"""
        utterances: list[str] = []
        max_limit = max(int(limit or 5), 1)

        # 1. 内部の自発発話キャッシュから取得
        recent_proactive = getattr(self, "_recent_proactive_replies", None)
        if isinstance(recent_proactive, (list, deque)):
            for r in reversed(list(recent_proactive)):
                text = str(r or "").strip()
                if text and text not in utterances:
                    utterances.append(text)
                if len(utterances) >= max_limit:
                    return utterances

        # 2. channel_context_cache からBot発言を抽出
        cache = getattr(self, "channel_context_cache", None)
        if isinstance(cache, dict):
            bot_user = getattr(getattr(self, "bot", None), "user", None)
            bot_uid_val = getattr(bot_user, "id", None)
            cids: list[int] = []
            if channel_id is not None and channel_id in cache:
                cids.append(channel_id)
            else:
                cids.extend(list(cache.keys()))

            for cid in cids:
                turns = list(cache.get(cid) or [])
                for turn in reversed(turns):
                    if not isinstance(turn, dict):
                        continue
                    role = str(turn.get("role") or "").lower()
                    author_id = turn.get("author_id")
                    name = str(turn.get("name") or "").lower()

                    is_bot = (
                        role == "assistant"
                        or (bot_uid_val is not None and author_id == bot_uid_val)
                        or (name in ("assistant", "ai", "bot") and role != "user")
                    )
                    if is_bot:
                        content = str(turn.get("content") or "").strip()
                        if not content:
                            line = str(turn.get("line") or "").strip()
                            if ":" in line:
                                content = line.split(":", 1)[1].strip()
                            elif "：" in line:
                                content = line.split("：", 1)[1].strip()
                            else:
                                content = line
                        if content and content not in utterances:
                            utterances.append(content)
                        if len(utterances) >= max_limit:
                            return utterances
        return utterances

    async def _sanitize_proactive_reply_with_reason(
        self,
        reply: str,
        *,
        channel_id: int | None = None,
        recent_replies: list[str] | None = None,
    ) -> tuple[str, str]:
        raw_text = str(reply or "")
        cleaned = extract_first_user_facing_reply(raw_text)
        if not cleaned or looks_like_abnormal_assistant_reply(cleaned):
            cleaned = sanitize_generated_reply(raw_text).strip()
            if looks_like_abnormal_assistant_reply(cleaned):
                return "", "abnormal"
        if not cleaned:
            return "", "empty"

        # BAN-94: 直近のBot自身の発言と酷似している場合はリジェクト
        if self._is_proactive_reply_duplicate(cleaned, channel_id=channel_id, recent_replies=recent_replies):
            return "", "duplicate"

        # §138: 台帳ベース（全フロント・直近24時間）の既出話題と重複している場合はリジェクト
        if await self._is_proactive_reply_discussed_topic(cleaned):
            return "", "discussed_topic"

        return cleaned, "ok"

    async def _sanitize_proactive_reply(
        self,
        reply: str,
        *,
        channel_id: int | None = None,
        recent_replies: list[str] | None = None,
    ) -> str:
        cleaned, reason = await self._sanitize_proactive_reply_with_reason(
            reply,
            channel_id=channel_id,
            recent_replies=recent_replies,
        )
        with contextlib.suppress(Exception):
            setattr(self, "_last_proactive_sanitize_reason", reason)
        return cleaned

    async def _validate_proactive_candidate(
        self,
        raw_reply: str,
        *,
        channel_id: int | None = None,
        recent_replies: list[str] | None = None,
    ) -> tuple[str, str]:
        """候補下書きを既存の _sanitize_proactive_reply に通し、(通過本文, verdict) を返す（fail-open）。"""
        with contextlib.suppress(Exception):
            setattr(self, "_last_proactive_sanitize_reason", "")
        try:
            cleaned = await self._sanitize_proactive_reply(
                raw_reply,
                channel_id=channel_id,
                recent_replies=recent_replies,
            )
        except Exception as e:
            log.warning("proactive candidate validation failed (fail-open): %r", e)
            return "", "sanitize_error"
        if cleaned:
            return cleaned, "ok"
        reason = str(getattr(self, "_last_proactive_sanitize_reason", "") or "").strip()
        if not reason:
            reason = "empty" if not str(raw_reply or "").strip() else "rejected"
        return "", reason

    async def _try_swap_seed_after_duplicate(
        self,
        *,
        source: str,
        verdict: str,
        current_seed_ids: list[str],
        tried_seed_ids: set[str],
        on_seed_used: Callable[[Sequence[str]], None] | None,
        next_seed_prompt_fn: Callable[[set[str]], Awaitable[ProactiveSeedSelection | None]] | None,
    ) -> tuple[bool, ProactiveSeedSelection | None]:
        """重複棄却時に種の使用記録を更新し、差し替え用の別の種を要求する（§212 段階3）。"""
        if verdict not in DUPLICATE_REJECTION_VERDICTS:
            return False, None
        if not current_seed_ids or not callable(next_seed_prompt_fn):
            return False, None
        if callable(on_seed_used):
            on_seed_used(current_seed_ids)
        tried_seed_ids.update(current_seed_ids)
        try:
            replacement = await next_seed_prompt_fn(set(tried_seed_ids))
        except Exception as e:
            log.warning("proactive seed swap failed (fail-open) source=%s err=%r", source, e)
            return True, None
        if replacement is None or not str(replacement.prompt or "").strip():
            log.info(
                "[PROACTIVE_SEED] no replacement seed available after duplicate rejection; skipping retry source=%s tried=%d",
                source,
                len(tried_seed_ids),
            )
            return True, None
        return True, replacement

    async def _collect_proactive_candidates(
        self,
        prompt: str,
        *,
        system_prompt: str,
        source: str,
        candidate_count: int,
        channel_id: int | None = None,
        recent_replies: list[str] | None = None,
        initial_seed_ids: Sequence[str] | None = None,
        on_seed_used: Callable[[Sequence[str]], None] | None = None,
        next_seed_prompt_fn: Callable[[set[str]], Awaitable[ProactiveSeedSelection | None]] | None = None,
        initial_selection: ProactiveSeedSelection | None = None,
        candidate_selections: dict[int, ProactiveSeedSelection] | None = None,
    ) -> tuple[list[dict[str, str]], list[tuple[int, str]]]:
        """最大 candidate_count 本の自発発言下書きを生成し、既存検証を通した候補を集める。"""
        current_prompt = prompt
        prompt_with_suffix = append_chat_reply_output_suffix(current_prompt)
        retry_prompt = build_output_only_retry_prompt(current_prompt)
        current_seed_ids = [str(s).strip() for s in (initial_seed_ids or []) if str(s or "").strip()]
        current_selection = initial_selection
        tried_seed_ids: set[str] = set()
        swapped_seed = False
        candidates_meta: list[dict[str, str]] = []
        passed: list[tuple[int, str]] = []

        for idx in range(candidate_count):
            if current_seed_ids:
                if callable(on_seed_used):
                    on_seed_used(current_seed_ids)
                tried_seed_ids.update(current_seed_ids)
            use_retry_prompt = idx > 0 and not passed and not swapped_seed
            call_prompt = retry_prompt if use_retry_prompt else prompt_with_suffix
            call_num_predict = (
                self._proactive_retry_num_predict() if use_retry_prompt else self._proactive_num_predict()
            )
            stage = "seed_swap" if swapped_seed else ("retry" if use_retry_prompt else "initial")
            swapped_seed = False
            try:
                raw_reply = await self._call_model(
                    call_prompt,
                    system_prompt=system_prompt,
                    num_predict=call_num_predict,
                    timeout_sec=self._proactive_timeout_sec(),
                )
            except Exception as e:
                log.warning("proactive candidate generation failed (fail-open) source=%s idx=%d err=%r", source, idx, e)
                continue

            cleaned, verdict = await self._validate_proactive_candidate(
                raw_reply, channel_id=channel_id, recent_replies=recent_replies
            )
            display_text = cleaned if cleaned else str(raw_reply or "").strip()
            cand_idx = len(candidates_meta)
            candidates_meta.append({
                "head": display_text[:PROACTIVE_CANDIDATE_COMPARE_HEAD_MAX_CHARS],
                "verdict": verdict,
                "display_text": display_text,
            })
            if candidate_selections is not None and current_selection is not None:
                candidate_selections[cand_idx] = current_selection
            if cleaned:
                passed.append((cand_idx, cleaned))
                continue

            log.warning(
                "proactive reply unusable source=%s stage=%s idx=%d verdict=%s raw=%r",
                source, stage, idx, verdict, truncate_text(str(raw_reply or ""), 240),
            )
            if idx + 1 < candidate_count:
                handled, replacement = await self._try_swap_seed_after_duplicate(
                    source=source, verdict=verdict, current_seed_ids=current_seed_ids,
                    tried_seed_ids=tried_seed_ids, on_seed_used=on_seed_used,
                    next_seed_prompt_fn=next_seed_prompt_fn,
                )
                if handled:
                    if replacement is None:
                        break
                    current_selection = replacement
                    current_prompt = replacement.prompt
                    current_seed_ids = [str(s).strip() for s in replacement.seed_ids if str(s or "").strip()]
                    prompt_with_suffix = append_chat_reply_output_suffix(current_prompt)
                    retry_prompt = build_output_only_retry_prompt(current_prompt)
                    swapped_seed = True

        return candidates_meta, passed

    async def _generate_single_proactive_reply(
        self,
        prompt: str,
        *,
        system_prompt: str,
        source: str,
        channel_id: int | None = None,
        recent_replies: list[str] | None = None,
        initial_seed_ids: Sequence[str] | None = None,
        on_seed_used: Callable[[Sequence[str]], None] | None = None,
        next_seed_prompt_fn: Callable[[set[str]], Awaitable[ProactiveSeedSelection | None]] | None = None,
        initial_selection: ProactiveSeedSelection | None = None,
    ) -> str:
        current_seed_ids = [str(s).strip() for s in (initial_seed_ids or []) if str(s or "").strip()]
        tried_seed_ids: set[str] = set()
        if current_seed_ids:
            if callable(on_seed_used):
                on_seed_used(current_seed_ids)
            tried_seed_ids.update(current_seed_ids)

        prompt_with_suffix = append_chat_reply_output_suffix(prompt)
        raw_reply = await self._call_model(
            prompt_with_suffix,
            system_prompt=system_prompt,
            num_predict=self._proactive_num_predict(),
            timeout_sec=self._proactive_timeout_sec(),
        )
        cleaned, verdict = await self._validate_proactive_candidate(
            raw_reply, channel_id=channel_id, recent_replies=recent_replies
        )
        if cleaned:
            with contextlib.suppress(Exception):
                setattr(self, "_last_proactive_winning_selection", initial_selection)
            return cleaned

        log.warning(
            "proactive reply unusable source=%s stage=initial verdict=%s raw=%r",
            source, verdict, truncate_text(str(raw_reply or ""), 240),
        )

        handled, replacement = await self._try_swap_seed_after_duplicate(
            source=source, verdict=verdict, current_seed_ids=current_seed_ids,
            tried_seed_ids=tried_seed_ids, on_seed_used=on_seed_used,
            next_seed_prompt_fn=next_seed_prompt_fn,
        )
        if handled:
            if replacement is None:
                return ""
            rep_seed_ids = [str(s).strip() for s in replacement.seed_ids if str(s or "").strip()]
            if rep_seed_ids and callable(on_seed_used):
                on_seed_used(rep_seed_ids)
            retry_prompt = append_chat_reply_output_suffix(replacement.prompt)
            retry_num_predict = self._proactive_num_predict()
            retry_stage = "seed_swap"
            retry_selection: ProactiveSeedSelection | None = replacement
        else:
            retry_prompt = build_output_only_retry_prompt(prompt)
            retry_num_predict = self._proactive_retry_num_predict()
            retry_stage = "retry"
            retry_selection = initial_selection

        retried = await self._call_model(
            retry_prompt,
            system_prompt=system_prompt,
            num_predict=retry_num_predict,
            timeout_sec=self._proactive_timeout_sec(),
        )
        cleaned, retry_verdict = await self._validate_proactive_candidate(
            retried, channel_id=channel_id, recent_replies=recent_replies
        )
        if cleaned:
            with contextlib.suppress(Exception):
                setattr(self, "_last_proactive_winning_selection", retry_selection)
            return cleaned

        log.warning(
            "proactive reply unusable source=%s stage=%s verdict=%s raw=%r",
            source, retry_stage, retry_verdict, truncate_text(str(retried or ""), 240),
        )
        return ""
