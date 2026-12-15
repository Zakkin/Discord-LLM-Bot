"""AIエージェント・ハーネス オーケストレーター 自発発話補助Mixin (proactive_parts/prompts_mixin.py)

AgentProactiveMixin から切り出した、テストの mock.patch 非依存なメソッド群を提供する。
循環参照防止のため、親の proactive モジュールを import しないこと。
"""
from __future__ import annotations

import contextlib
import logging
from collections import deque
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

    def _build_proactive_x_timeline_prompt(
        self,
        timeline_block: str,
        *,
        channel_context_block: str = "",
    ) -> str:
        parts = [
            "Xのタイムラインで見かけた投稿をきっかけにして、Discordの雑談チャンネルに自然な短い話題を1つ投げて。",
            "投稿本文の丸写しや箇条書きは避け、日常の会話として自然に触れること。",
            "",
            "[Xタイムライン直近投稿]",
            timeline_block,
            "",
            "※最重要ルール:",
            "あなた自身がこのBot本人です。自分自身やこのAIシステムのことを『AIちゃん』『AI』『bot』などと第三者目線で語ってはいけません。",
            "必ず一人称で、相手に直接話しかける自然なセリフだけを出力してください。",
        ]
        if channel_context_block:
            parts.extend(["", channel_context_block])
        return "\n".join(parts)

    def _build_proactive_img_prompt(
        self,
        catalog_block: str,
        *,
        channel_context_block: str = "",
    ) -> str:
        parts = [
            "ふたば☆ちゃんねるのIMG掲示板で見かけた面白いスレッドを材料にして、Discordの雑談チャンネルに自然な短い話題を1つ投げて。",
            "スレッドの丸写しや箇条書きは避け、日常の会話として自然に触れること。",
            "",
            "[IMG 勢い上位スレッド]",
            catalog_block,
            "",
            "※最重要ルール:",
            "あなた自身がこのBot本人です。自分自身やこのAIシステムのことを『AIちゃん』『AI』『bot』などと第三者目線で語ってはいけません。",
            "必ず一人称で、相手に直接話しかける自然なセリフだけを出力してください。",
        ]
        if channel_context_block:
            parts.extend(["", channel_context_block])
        return "\n".join(parts)

    def _build_proactive_user_interest_prompt(
        self,
        interest_block: str,
        *,
        channel_context_block: str = "",
    ) -> str:
        parts = [
            "サーバーのメンバーが以前興味を持っていた話題をきっかけにして、Discordの雑談チャンネルに自然な短い話題を1つ投げて。",
            "分析結果の読み上げや箇条書きは避け、日常の会話として自然に触れること。",
            "",
            "[サーバーメンバーの関心事]",
            interest_block,
            "",
            "※最重要ルール:",
            "あなた自身がこのBot本人です。自分自身やこのAIシステムのことを『AIちゃん』『AI』『bot』などと第三者目線で語ってはいけません。",
            "必ず一人称で、相手に直接話しかける自然なセリフだけを出力してください。",
        ]
        if channel_context_block:
            parts.extend(["", channel_context_block])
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

    async def _collect_proactive_candidates(
        self,
        prompt: str,
        *,
        system_prompt: str,
        source: str,
        candidate_count: int,
        channel_id: int | None = None,
        recent_replies: list[str] | None = None,
    ) -> tuple[list[dict[str, str]], list[tuple[int, str]]]:
        """最大 candidate_count 本の自発発言下書きを生成し、既存検証を通した候補を集める。"""
        prompt_with_suffix = append_chat_reply_output_suffix(prompt)
        retry_prompt = build_output_only_retry_prompt(prompt)
        candidates_meta: list[dict[str, str]] = []
        passed: list[tuple[int, str]] = []

        for idx in range(candidate_count):
            use_retry_prompt = idx > 0 and not passed
            call_prompt = retry_prompt if use_retry_prompt else prompt_with_suffix
            call_num_predict = (
                self._proactive_retry_num_predict()
                if use_retry_prompt
                else self._proactive_num_predict()
            )
            stage = "retry" if use_retry_prompt else "initial"
            try:
                raw_reply = await self._call_model(
                    call_prompt,
                    system_prompt=system_prompt,
                    num_predict=call_num_predict,
                    timeout_sec=self._proactive_timeout_sec(),
                )
            except Exception as e:
                log.warning(
                    "proactive candidate generation failed (fail-open) source=%s idx=%d err=%r",
                    source,
                    idx,
                    e,
                )
                continue

            cleaned, verdict = await self._validate_proactive_candidate(
                raw_reply,
                channel_id=channel_id,
                recent_replies=recent_replies,
            )
            display_text = cleaned if cleaned else str(raw_reply or "").strip()
            cand_idx = len(candidates_meta)
            candidates_meta.append({
                "head": display_text[:PROACTIVE_CANDIDATE_COMPARE_HEAD_MAX_CHARS],
                "verdict": verdict,
                "display_text": display_text,
            })
            if cleaned:
                passed.append((cand_idx, cleaned))
            else:
                log.warning(
                    "proactive reply unusable source=%s stage=%s idx=%d verdict=%s raw=%r",
                    source,
                    stage,
                    idx,
                    verdict,
                    truncate_text(str(raw_reply or ""), 240),
                )

        return candidates_meta, passed

    async def _generate_single_proactive_reply(
        self,
        prompt: str,
        *,
        system_prompt: str,
        source: str,
        channel_id: int | None = None,
        recent_replies: list[str] | None = None,
    ) -> str:
        prompt_with_suffix = append_chat_reply_output_suffix(prompt)
        raw_reply = await self._call_model(
            prompt_with_suffix,
            system_prompt=system_prompt,
            num_predict=self._proactive_num_predict(),
            timeout_sec=self._proactive_timeout_sec(),
        )
        cleaned = await self._sanitize_proactive_reply(raw_reply, channel_id=channel_id, recent_replies=recent_replies)
        if cleaned:
            return cleaned

        log.warning(
            "proactive reply unusable source=%s stage=initial raw=%r",
            source,
            truncate_text(str(raw_reply or ""), 240),
        )

        retry_prompt = build_output_only_retry_prompt(prompt)
        retried = await self._call_model(
            retry_prompt,
            system_prompt=system_prompt,
            num_predict=self._proactive_retry_num_predict(),
            timeout_sec=self._proactive_timeout_sec(),
        )
        cleaned = await self._sanitize_proactive_reply(retried, channel_id=channel_id, recent_replies=recent_replies)
        if cleaned:
            return cleaned

        log.warning(
            "proactive reply unusable source=%s stage=retry raw=%r",
            source,
            truncate_text(str(retried or ""), 240),
        )
        return ""
