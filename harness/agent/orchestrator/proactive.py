"""AIエージェント・ハーネス オーケストレーター 自発的発話制御モジュール (orchestrator/proactive.py)

自発的な話題提供（Xタイムライン、ふたばIMG掲示板、ユーザー関心事、記憶）、プロンプト構築、送信処理を担当するMixin。
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import re
import time
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Literal, TYPE_CHECKING

import discord

from lib.config_utils import (
    cfg,
    cfg_bool,
    cfg_float,
    cfg_int,
    cfg_persona_namespace,
    cfg_primary_channel_id,
    model_supports_thinking,
)
from lib.date_utils import is_in_quiet_window, now_jst
from lib.text_utils import normalize_compare_text as _normalize_compare_text
from ollama_bot.common.discord_helpers import append_context_message
from ollama_bot.common.ollama_helpers import (
    extract_first_user_facing_reply,
    looks_like_abnormal_assistant_reply,
    sanitize_generated_reply,
    truncate_text,
)
from harness.agent.prompt_parser.parser.reply_helpers import _format_reply
from harness.agent.prompt_parser.prompt_manager.discussed_topics import (
    find_discussed_topic_match,
)
from harness.agent.prompt_parser.prompt_manager.retry_prompts import (
    append_chat_reply_output_suffix,
    build_output_only_retry_prompt,
)
from harness.agent.prompt_parser.prompt_manager.system_prompts import (
    build_topic_system_prompt,
)
from harness.agent.prompt_parser.prompt_manager.user_interest_logic import format_user_interests_for_prompt
from harness.agent.tool_registry.web_research.dispatch import research_dispatch
from harness.agent.orchestrator._activity_helpers import search_bot_activities_safe
from harness.agent.orchestrator.proactive_parts.helpers import (
    PROACTIVE_CANDIDATE_COMPARE_DETAIL_MAX_CHARS,
    PROACTIVE_CANDIDATE_COMPARE_HEAD_MAX_CHARS,
    PROACTIVE_CANDIDATE_COMPARE_KIND,
    PROACTIVE_CANDIDATE_COMPARE_SCOPE,
    PROACTIVE_CANDIDATE_COMPARE_SOURCE_REF,
    PROACTIVE_CANDIDATE_COMPARE_SUMMARY_MAX_CHARS,
    PROACTIVE_EPISODE_ALL_LABELS,
    PROACTIVE_EPISODE_DEFAULT_LABEL,
    PROACTIVE_EPISODE_FETCH_LIMIT,
    PROACTIVE_EPISODE_SOURCE_LABEL_MAP,
    PROACTIVE_EPISODE_SUMMARY_MARKER,
    PROACTIVE_EPISODE_SUMMARY_SUFFIX_NO_TOPIC,
    PROACTIVE_EPISODE_SUMMARY_SUFFIX_WITH_TOPIC,
    PROACTIVE_EPISODE_TAGS,
    PROACTIVE_EPISODE_WHAT_PREFIXES,
    _build_candidate_compare_detail,
    _episode_field,
    _extract_compound_words,
    _extract_episode_tag_set,
    _extract_semantic_tokens,
    _max_similarity_against_recent,
    _safe_await,
    calculate_utterance_similarity,
    get_other_channel_message_counts,
    is_normal_reply_active,
    is_proactive_episode,
    mark_normal_reply_active,
    mark_normal_reply_inactive,
    record_other_channel_message,
    reset_other_channel_message_count,
    select_best_proactive_candidate,
)
from harness.agent.orchestrator.proactive_parts.prompts_mixin import _ProactivePartsMixin
from harness.agent.orchestrator.proactive_parts.seed_cooldown import (
    DEFAULT_PROACTIVE_RECENT_TOPICS_LIMIT,
    DEFAULT_PROACTIVE_SEED_COOLDOWN_SEC,
    DUPLICATE_REJECTION_VERDICTS,
    PROACTIVE_RECENT_TOPIC_ITEM_MAX_CHARS,
    PROACTIVE_SEED_USAGE_MAX_ENTRIES,
    ProactiveSeedSelection,
    build_proactive_recent_topics_block,
    dedupe_topic_summaries,
    extract_topics_from_recent_block,
    get_proactive_seed_usage,
    is_seed_in_cooldown,
    make_episode_seed_id,
    make_img_thread_seed_id,
    make_monologue_memory_seed_id,
    make_topic_hint_seed_id,
    make_user_interest_seed_id,
    make_x_post_seed_id,
    normalize_seed_key,
    record_proactive_seed_usage,
    seed_overlaps_recent_topics,
    select_seeds_with_cooldown,
    summarize_utterance_to_topic,
)

log = logging.getLogger("harness.agent.orchestrator.proactive")

SpontaneousSource = Literal["memory", "x", "img", "user_interest"]

# =============================================================================
# 自発発言の失敗バックオフ定数・計算 (§83)
# =============================================================================
DEFAULT_PROACTIVE_FAILURE_BACKOFF_BASE_SEC = 30 * 60.0
DEFAULT_PROACTIVE_FAILURE_BACKOFF_MAX_SEC = 6 * 3600.0
DEFAULT_PROACTIVE_CANDIDATE_COUNT = 3


def _safe_cfg_float(name: str, default: float) -> float:
    val = cfg_float(name, default)
    if val is None:
        return default
    try:
        return max(float(val), 0.0)
    except (TypeError, ValueError):
        return default


def calculate_proactive_failure_backoff_sec(
    failures: int,
    *,
    base_sec: float | None = None,
    max_sec: float | None = None,
) -> float:
    """連続失敗回数に応じた自発発言の試行バックオフ時間（秒）を算出する。"""
    if failures <= 0:
        return 0.0
    resolved_base = (
        max(float(base_sec), 0.0)
        if base_sec is not None
        else _safe_cfg_float("AGENT_PROACTIVE_FAILURE_BACKOFF_BASE_SEC", DEFAULT_PROACTIVE_FAILURE_BACKOFF_BASE_SEC)
    )
    resolved_max = (
        max(float(max_sec), 0.0)
        if max_sec is not None
        else _safe_cfg_float("AGENT_PROACTIVE_FAILURE_BACKOFF_MAX_SEC", DEFAULT_PROACTIVE_FAILURE_BACKOFF_MAX_SEC)
    )
    if resolved_base == 0.0 or resolved_max == 0.0:
        return 0.0
    exponent = min(failures - 1, 30)
    return min(resolved_base * (2 ** exponent), resolved_max)


def _build_topic_prompt() -> str:
    base = cfg("OLLAMA_TOPIC_USER_PROMPT", "雑談チャンネルに投げる、自然で短い話題を1つ作ってください。")
    guard = (
        "\n\n※最重要ルール:\n"
        "あなた自身がこのBot本人です。自分自身やこのAIシステムのことを"
        "『AIちゃん』『AI』『bot』などと第三者目線で語ってはいけません。\n"
        "必ず一人称で、相手に直接話しかける自然なセリフだけを出力してください。"
    )
    return f"{base}{guard}"


def choose_spontaneous_source() -> SpontaneousSource:
    x_ratio = max(0.0, min(cfg_float("SPONTANEOUS_X_RATIO", 0.35), 1.0))
    user_interest_ratio = max(0.0, min(cfg_float("SPONTANEOUS_USER_INTEREST_RATIO", 0.25), 1.0))
    img_ratio = max(0.0, min(cfg_float("SPONTANEOUS_IMG_RATIO", 0.15), 1.0))
    val = random.random()
    if val < img_ratio:
        return "img"
    elif val < (img_ratio + x_ratio):
        return "x"
    elif val < (img_ratio + x_ratio + user_interest_ratio):
        return "user_interest"
    else:
        return "memory"


from front.x.proactive_feed import (
    _get_research_dispatch,
    fetch_recent_x_timeline_items,
    format_x_timeline_items_for_prompt,
    rotate_x_timeline_items_for_spontaneous,
)


# =============================================================================
# サブチャンネル自発返信確率（サイコロ方式）および重複エンキュー抑止
# =============================================================================

def roll_spontaneous_dice(
    min_name: str = "OTHER_CHANNEL_RANDOM_MIN",
    max_name: str = "OTHER_CHANNEL_RANDOM_MAX",
    dmin: int = 5,
    dmax: int = 10,
) -> bool:
    """1通ごとに独立確率抽選（サイコロ方式）を行う。

    [lo, hi] の範囲から一様ランダムに整数 N を選び、1/N の確率でヒットを判定する。
    判定理由の可観測性を確保するため詳細な TRACE ログを出力する。
    """
    lo = cfg_int(min_name, dmin)
    hi = cfg_int(max_name, dmax)
    lo = max(lo, 1)
    hi = max(hi, lo)
    n = random.randint(lo, hi)
    hit = (random.randint(1, n) == 1)
    log.info(
        "TRACE random_dice_roll: min_name=%s (%d) max_name=%s (%d) chosen_n=%d hit=%s",
        min_name, lo, max_name, hi, n, hit,
    )
    return hit


def should_respond_in_other_channel(
    cid: int | None = None,
    target: Any | None = None,
    message_count: int | None = None,
) -> bool:
    """サブチャンネルでBotが自発返信を行うべきかを判定する。

    クールダウン抑止、最大間隔強制返信、独立確率サイコロ抽選を統括する。
    """
    if cfg_bool("OTHER_CHANNEL_ALWAYS_RESPOND", False):
        return True

    if not cfg_bool("OTHER_CHANNEL_COOLDOWN_ENABLED", True) or (target is None and message_count is None) or cid is None:
        return roll_spontaneous_dice("OTHER_CHANNEL_RANDOM_MIN", "OTHER_CHANNEL_RANDOM_MAX", 5, 10)

    cooldown = max(0, cfg_int("OTHER_CHANNEL_COOLDOWN_MESSAGES", 0))
    max_interval = cfg_int("OTHER_CHANNEL_MAX_INTERVAL_MESSAGES", -1)

    if message_count is not None:
        current = message_count
    else:
        counts = get_other_channel_message_counts(target)
        current = counts.get(cid, 0)

    # 1. クールダウン中: 返信を抑止
    if cooldown > 0 and current < cooldown:
        log.info(
            "TRACE other_channel_decision: cid=%s cooldown active count=%d < cooldown=%d (suppressed)",
            cid, current, cooldown,
        )
        return False

    # 2. 最大間隔到達: 確定で返信
    if max_interval > 0 and current >= max_interval:
        log.info(
            "TRACE other_channel_decision: cid=%s max interval reached count=%d >= max=%d (forced response)",
            cid, current, max_interval,
        )
        return True

    # 3. 通常時（サイコロ抽選）
    res = roll_spontaneous_dice("OTHER_CHANNEL_RANDOM_MIN", "OTHER_CHANNEL_RANDOM_MAX", 5, 10)
    log.info(
        "TRACE other_channel_decision: cid=%s dice roll count=%d cooldown=%d max=%d result=%s",
        cid, current, cooldown, max_interval, res,
    )
    return res


class AgentProactiveMixin(_ProactivePartsMixin):
    """自発的発言制御Mixin"""

    _proactive_consecutive_failures: int = 0
    _proactive_last_attempt_ts: float = 0.0
    _last_proactive_sanitize_reason: str = ""

    async def _record_proactive_attempt_failure(self) -> int:
        async with self._emotion_lock:
            failures, _ = self._get_proactive_failure_state()
            new_failures = failures + 1
            self._proactive_consecutive_failures = new_failures
            self._proactive_last_attempt_ts = time.time()
            return new_failures

    async def _reset_proactive_failure_backoff(self, *, update_attempt_ts: bool = False) -> None:
        async with self._emotion_lock:
            self._proactive_consecutive_failures = 0
            if update_attempt_ts:
                self._proactive_last_attempt_ts = time.time()

    def should_respond_in_other_channel(self, cid: int | None = None, message_count: int | None = None) -> bool:
        """サブチャンネル自発返信の判定を行う。"""
        return should_respond_in_other_channel(cid=cid, target=self, message_count=message_count)

    async def _build_proactive_channel_context_block(
        self,
        channel_id: int,
        guild_id: int | None,
    ) -> str:
        """自発発言向けに対象チャンネルの直近会話、進行中スレッド、チャンネル要約を取得してフォーマットする。"""
        recent_lines: list[str] = []
        try:
            cache = getattr(self, "channel_context_cache", None)
            if cache and isinstance(cache, dict) and channel_id in cache:
                raw_turns = list(cache[channel_id])
                valid_turns = [
                    t for t in raw_turns
                    if isinstance(t, dict) and t.get("role") != "system" and str(t.get("line") or t.get("content") or "").strip()
                ]
                for t in valid_turns[-6:]:
                    line_str = str(t.get("line") or "").strip()
                    if not line_str:
                        default_name = "Bot" if str(t.get("role") or "").lower() == "assistant" else "User"
                        name = str(t.get("name") or default_name).strip()
                        content = str(t.get("content") or "").strip()
                        line_str = f"{name}: {content}"
                    if line_str:
                        recent_lines.append(line_str)
        except Exception as e:
            log.warning("failed to get channel context lines channel_id=%s: %r", channel_id, e)

        active_thread_topics: list[str] = []
        try:
            tracker = getattr(self, "thread_tracker", None)
            if tracker:
                get_active_fn = getattr(tracker, "get_active_threads", None)
                if callable(get_active_fn):
                    threads = get_active_fn(channel_id)
                    for t in threads:
                        topic = str(getattr(t, "topic", "") or "").strip()
                        if topic and topic not in active_thread_topics:
                            active_thread_topics.append(topic)

            if not active_thread_topics and hasattr(self, "memory_store") and self.memory_store:
                store_active_fn = getattr(self.memory_store, "get_active_channel_threads", None)
                if callable(store_active_fn):
                    min_active_ts = time.time() - 1800.0
                    try:
                        res = store_active_fn(
                            persona=cfg_persona_namespace(custom_cfg=cfg),
                            guild_id=guild_id,
                            channel_id=channel_id,
                            min_active_ts=min_active_ts,
                        )
                        db_threads = await _safe_await(res)
                    except TypeError:
                        try:
                            res = store_active_fn(channel_id=channel_id)
                            db_threads = await _safe_await(res)
                        except Exception:
                            db_threads = []
                    if isinstance(db_threads, list):
                        for dt in db_threads:
                            topic = str(dt.get("topic") if isinstance(dt, dict) else getattr(dt, "topic", "") or "").strip()
                            if topic and topic not in active_thread_topics:
                                active_thread_topics.append(topic)
        except Exception as e:
            log.warning("failed to get active thread topics channel_id=%s: %r", channel_id, e)

        channel_summary = ""
        try:
            if hasattr(self, "memory_store") and self.memory_store:
                get_sum_fn = getattr(self.memory_store, "get_channel_summary", None)
                if callable(get_sum_fn):
                    try:
                        res = get_sum_fn(
                            persona=cfg_persona_namespace(custom_cfg=cfg),
                            guild_id=guild_id,
                            channel_id=channel_id,
                        )
                        s_rec = await _safe_await(res)
                    except TypeError:
                        try:
                            res = get_sum_fn(
                                persona=cfg_persona_namespace(custom_cfg=cfg),
                                channel_id=channel_id,
                            )
                            s_rec = await _safe_await(res)
                        except Exception:
                            s_rec = None
                    if s_rec:
                        if isinstance(s_rec, dict):
                            channel_summary = str(s_rec.get("summary") or "").strip()
                        else:
                            channel_summary = str(getattr(s_rec, "summary", "") or "").strip()
        except Exception as e:
            log.warning("failed to get channel summary channel_id=%s: %r", channel_id, e)

        parts: list[str] = []
        if channel_summary:
            parts.append(f"- チャンネルの話題要約: {channel_summary[:300]}")
        if active_thread_topics:
            topics_str = "、".join(active_thread_topics[:3])
            parts.append(f"- 進行中の話題: {topics_str}")
        if recent_lines:
            parts.append("- 直近の会話ログ:")
            for line in recent_lines:
                parts.append(f"  {line}")

        if not parts:
            return ""

        header = "【最近のチャンネル内の会話・流れ（参考）】"
        rule = "※この見出しや以下の会話ログ、分析テキストを直接オウム返し・引用・言及しないでください。チャンネルの空気感や話題の前提知識としてのみ参考にしてください。"
        return "\n".join([header, rule] + parts)

    def _proactive_seed_cooldown_sec(self) -> float:
        """自発発言の種クールダウン秒数（PROACTIVE_SEED_COOLDOWN_SEC、既定21600=6時間）を返す。"""
        return _safe_cfg_float("PROACTIVE_SEED_COOLDOWN_SEC", DEFAULT_PROACTIVE_SEED_COOLDOWN_SEC)

    def _record_proactive_seeds_used(
        self,
        seed_ids: Sequence[str],
        *,
        now: float | None = None,
    ) -> None:
        """自発発言に使用した種ID群の使用時刻を記録する（§212 段階1）。"""
        ts = time.time() if now is None else float(now)
        record_proactive_seed_usage(self, seed_ids, now=ts)

    async def _build_proactive_recent_topics_block(
        self,
        channel_id: int | None = None,
        *,
        limit: int | None = None,
    ) -> str:
        """直近の自発発言（既定過去10件）の話題要約一覧を生成プロンプト向けに構築する（§212 段階2）。"""
        max_items = (
            max(int(limit), 1)
            if limit is not None
            else max(cfg_int("PROACTIVE_RECENT_TOPICS_LIMIT", DEFAULT_PROACTIVE_RECENT_TOPICS_LIMIT), 1)
        )
        raw_topics: list[str] = []

        # 1. 明示記録された自発発言トピック（新しい順）
        recent_topics = getattr(self, "_recent_proactive_topics", None)
        if isinstance(recent_topics, (list, deque)):
            for item in reversed(list(recent_topics)):
                summary = summarize_utterance_to_topic(str(item or ""), is_label=True)
                if summary:
                    raw_topics.append(summary)

        # 2. 直近の自発発言キャッシュ（新しい順、話題レベル要約へ圧縮）
        recent_proactive = getattr(self, "_recent_proactive_replies", None)
        if isinstance(recent_proactive, (list, deque)):
            for reply_text in reversed(list(recent_proactive)):
                summary = summarize_utterance_to_topic(str(reply_text or ""))
                if summary:
                    raw_topics.append(summary)

        # 3. 行動台帳（bot_activities: post / reply）から直近履歴を補完（再起動耐性・fail-open）
        store = getattr(self, "memory_store", None)
        if store is not None and len(raw_topics) < max_items * 2:
            try:
                rows = await search_bot_activities_safe(
                    store,
                    persona=cfg_persona_namespace(custom_cfg=cfg),
                    kinds=["post", "reply"],
                    limit=max(max_items * 2, 20),
                )
                for row in rows:
                    summary = summarize_utterance_to_topic(str(row.get("summary") or ""))
                    if summary:
                        raw_topics.append(summary)
            except Exception as e:
                log.debug("failed to fetch bot_activities for recent proactive topics (fail-open): %r", e)

        # 4. チャンネルキャッシュ内のBot発言で不足分を補完
        if len(raw_topics) < max_items:
            try:
                for utt in self._get_recent_assistant_utterances(channel_id=channel_id, limit=max_items):
                    summary = summarize_utterance_to_topic(utt)
                    if summary:
                        raw_topics.append(summary)
            except Exception as e:
                log.debug("failed to extract assistant utterances for recent topics (fail-open): %r", e)

        return build_proactive_recent_topics_block(raw_topics, max_items=max_items)

    async def _fetch_proactive_memory_seeds(
        self,
        channel_id: int | None = None,
        guild_id: int | None = None,
    ) -> list[tuple[str, tuple[str, str]]]:
        """memory ソース用の種候補（recent_topic_hint と会話由来エピソード）を収集する。"""
        seeds: list[tuple[str, tuple[str, str]]] = []

        topic_hint = ""
        if hasattr(self, "_emotion_lock") and hasattr(self, "emotion_state"):
            async with self._emotion_lock:
                topic_hint = str(self.emotion_state.recent_topic_hint or "").strip()
        topic_hint = re.sub(r"\s+", " ", topic_hint).strip(" -・\t")
        if topic_hint:
            hint_sid = make_topic_hint_seed_id(topic_hint)
            if hint_sid:
                seeds.append((hint_sid, ("topic_hint", topic_hint)))

        if channel_id is not None and hasattr(self, "memory_store") and self.memory_store:
            list_ep_fn = (
                getattr(self.memory_store, "list_episodes", None)
                or getattr(self.memory_store, "list_recent_episodes", None)
            )
            if callable(list_ep_fn):
                try:
                    res = list_ep_fn(
                        persona=cfg_persona_namespace(custom_cfg=cfg),
                        guild_id=guild_id,
                        channel_id=channel_id,
                        limit=PROACTIVE_EPISODE_FETCH_LIMIT,
                    )
                    episodes = await _safe_await(res)
                    if isinstance(episodes, list):
                        seen_summaries: set[str] = set()
                        for ep in episodes:
                            if is_proactive_episode(ep):
                                continue
                            sum_text = str(_episode_field(ep, "summary") or "").strip()
                            if not sum_text or sum_text in seen_summaries:
                                continue
                            seen_summaries.add(sum_text)
                            ep_sid = make_episode_seed_id(ep)
                            if ep_sid:
                                seeds.append((ep_sid, ("episode", sum_text)))
                except Exception as e:
                    log.warning("failed to fetch episodes for proactive prompt: %r", e)

        return seeds

    async def _build_proactive_memory_selection(
        self,
        *,
        channel_id: int | None = None,
        guild_id: int | None = None,
        channel_context_block: str = "",
        recent_topics_block: str | None = None,
        exclude_seed_ids: set[str] | frozenset[str] = frozenset(),
        max_seeds: int = 1,
        force_chat_mode: bool = False,
        cached_seeds: list[tuple[str, tuple[str, str]]] | None = None,
    ) -> ProactiveSeedSelection | None:
        """memory ソースの種をクールダウン付きで選定し、生成プロンプトを組み立てる（§212）。"""
        if not channel_context_block and channel_id is not None:
            channel_context_block = await self._build_proactive_channel_context_block(channel_id, guild_id)
        if recent_topics_block is None:
            recent_topics_block = await self._build_proactive_recent_topics_block(channel_id=channel_id)

        if not force_chat_mode and not exclude_seed_ids:
            action_type = random.choices(["chat", "topic"], weights=[0.7, 0.3])[0]
            if action_type == "topic":
                parts = [_build_topic_prompt()]
                if recent_topics_block:
                    parts.append(recent_topics_block)
                if channel_context_block:
                    parts.append(channel_context_block)
                return ProactiveSeedSelection(
                    source="memory",
                    prompt="\n\n".join(parts),
                    seed_ids=[],
                )

        seed_pool = (
            cached_seeds
            if cached_seeds is not None
            else await self._fetch_proactive_memory_seeds(channel_id=channel_id, guild_id=guild_id)
        )

        materials: list[str] = []
        chosen_seed_ids: list[str] = []
        topic_label = ""
        details = ""
        used_fallback = False

        if seed_pool:
            selected, used_fallback = select_seeds_with_cooldown(
                seed_pool,
                get_proactive_seed_usage(self),
                now=time.time(),
                cooldown_sec=self._proactive_seed_cooldown_sec(),
                limit=max_seeds,
                exclude_seed_ids=exclude_seed_ids,
                recent_topic_summaries=extract_topics_from_recent_block(recent_topics_block),
                seed_text_fn=lambda item: item[1],
            )
            if not selected:
                return None
            topic_hints = [text for _, (kind, text) in selected if kind == "topic_hint"]
            episode_texts = [text for _, (kind, text) in selected if kind == "episode"]
            if topic_hints:
                materials.append(f"最近気になっている題材: {topic_hints[0]}")
            if episode_texts:
                materials.append(f"過去のエピソード・思い出: {' / '.join(episode_texts)}")
            chosen_seed_ids = [sid for sid, _ in selected]
            topic_label = selected[0][1][1][:60]
            details = " / ".join(text for _, (_, text) in selected)
        elif exclude_seed_ids:
            return None

        return self._format_proactive_memory_selection(
            materials=materials,
            chosen_seed_ids=chosen_seed_ids,
            topic_label=topic_label,
            details=details,
            used_fallback=used_fallback,
            recent_topics_block=recent_topics_block,
            channel_context_block=channel_context_block,
        )

    def _format_proactive_memory_selection(
        self,
        *,
        materials: list[str],
        chosen_seed_ids: list[str],
        topic_label: str,
        details: str,
        used_fallback: bool,
        recent_topics_block: str,
        channel_context_block: str,
    ) -> ProactiveSeedSelection:
        prompt = "Discordの雑談チャンネルに、会話のきっかけになる自然で短い新しい話題を1つ投げて。"
        prompt += (
            "\n\n※最重要ルール:\n"
            "あなた自身がこのBot本人です。自分自身やこのAIシステムのことを"
            "『AIちゃん』『AI』『bot』などと第三者目線で語ってはいけません。\n"
            "必ず一人称で、相手に直接話しかける自然なセリフだけを出力してください。"
        )
        if channel_context_block:
            prompt += f"\n\n{channel_context_block}"
        if recent_topics_block:
            prompt += f"\n\n{recent_topics_block}"
        if materials:
            prompt += (
                "\n\n[内部素材（このラベルや原文の丸写しは出力禁止）]"
                "\n" + "\n".join(f"- {m}" for m in materials)
                + "\n※直前の会話ログへの返事や既出話題への言及はせず、必ず上の[内部素材]の話題だけを軸に自然なセリフ本文を出してください。"
            )
        return ProactiveSeedSelection(
            source="memory",
            prompt=prompt,
            seed_ids=chosen_seed_ids,
            topic_label=topic_label,
            details=details,
            used_cooldown_fallback=used_fallback,
        )

    async def _build_proactive_memory_prompt(
        self,
        channel_id: int | None = None,
        guild_id: int | None = None,
        channel_context_block: str = "",
        recent_topics_block: str | None = None,
    ) -> str:
        selection = await self._build_proactive_memory_selection(
            channel_id=channel_id,
            guild_id=guild_id,
            channel_context_block=channel_context_block,
            recent_topics_block=recent_topics_block,
            max_seeds=2,
        )
        return selection.prompt if selection is not None else ""

    def _proactive_num_predict(self) -> int | None:
        configured = cfg_int("AGENT_PROACTIVE_NUM_PREDICT", 0)
        if configured > 0:
            return configured

        if model_supports_thinking():
            return 2048

        base = cfg_int("OLLAMA_REPLY_NUM_PREDICT", 128)
        return max(base, 2048) if base > 0 else 2048

    def _proactive_retry_num_predict(self) -> int | None:
        configured = cfg_int("AGENT_PROACTIVE_RETRY_NUM_PREDICT", 0)
        if configured > 0:
            return configured

        if model_supports_thinking():
            return 3072

        base = self._proactive_num_predict() or 0
        return max(base * 2, 3072) if base > 0 else 3072

    def _proactive_timeout_sec(self) -> float:
        return max(cfg_float("AGENT_PROACTIVE_TIMEOUT_SEC", 120.0), 10.0)

    def _record_proactive_reply(self, reply: str) -> None:
        """送信した自発発話を内部キャッシュに記録する。"""
        cleaned = str(reply or "").strip()
        if not cleaned:
            return
        cache = getattr(self, "_recent_proactive_replies", None)
        if not isinstance(cache, deque):
            cache = deque(maxlen=max(cfg_int("RECENT_PROACTIVE_CACHE_SIZE", 10), 5))
            with contextlib.suppress(Exception):
                setattr(self, "_recent_proactive_replies", cache)
        cache.append(cleaned)

    def _is_proactive_reply_duplicate(
        self,
        reply: str,
        *,
        channel_id: int | None = None,
        recent_replies: list[str] | None = None,
        threshold: float | None = None,
    ) -> bool:
        """生成された自発発話が直近のBot発言と意味的・語句的に酷似しているか判定する。"""
        cleaned = str(reply or "").strip()
        if not cleaned:
            return False

        sim_threshold = (
            threshold
            if threshold is not None
            else cfg_float("AGENT_PROACTIVE_DUPLICATE_SIMILARITY_THRESHOLD", 0.55)
        )
        candidates = (
            list(recent_replies)
            if recent_replies is not None
            else self._get_recent_assistant_utterances(channel_id=channel_id)
        )
        for prev in candidates:
            sim = calculate_utterance_similarity(cleaned, prev)
            if sim >= sim_threshold:
                log.warning(
                    "proactive reply rejected due to duplication with recent assistant utterance (similarity=%.2f >= %.2f): reply=%r vs prev=%r",
                    sim,
                    sim_threshold,
                    cleaned,
                    prev,
                )
                return True
        return False

    async def _is_proactive_reply_discussed_topic(self, reply: str) -> bool:
        """生成された自発発話が台帳（全フロント・直近24時間）の既出話題と重複しているか照合する（fail-open）。"""
        try:
            if not cfg_bool("DISCUSSED_TOPICS_ENABLED", True):
                return False
            memory_store = getattr(self, "memory_store", None)
            if memory_store is None:
                return False
            persona = cfg_persona_namespace(custom_cfg=cfg)
            matched = await _safe_await(
                find_discussed_topic_match(
                    memory_store,
                    persona=persona,
                    candidate_text=reply,
                )
            )
        except Exception as e:
            log.warning("proactive discussed topic check failed (fail-open): %r", e)
            return False

        if isinstance(matched, dict) and matched:
            log.warning(
                "proactive reply rejected due to discussed topic duplication (created_at=%s, front=%s, kind=%s): reply=%r vs summary=%r",
                str(matched.get("created_at") or ""),
                str(matched.get("front") or ""),
                str(matched.get("kind") or ""),
                reply,
                str(matched.get("summary") or ""),
            )
            return True
        return False

    def _choose_proactive_candidate(
        self,
        passed: list[tuple[int, str]],
        *,
        channel_id: int | None = None,
        recent_replies: list[str] | None = None,
    ) -> tuple[int, str]:
        """通過候補から最良の1件を選ぶ（1件ならそのまま、2件以上なら最大類似度最小、失敗時は先頭）。"""
        if len(passed) == 1:
            return passed[0]
        try:
            recent_utterances = (
                list(recent_replies)
                if recent_replies is not None
                else self._get_recent_assistant_utterances(channel_id=channel_id)
            )
            return select_best_proactive_candidate(passed, recent_utterances)
        except Exception as e:
            log.warning("proactive candidate compare selection failed (fail-open): %r", e)
            return passed[0]

    async def _record_proactive_candidate_compare(
        self,
        *,
        candidates_meta: list[dict[str, str]],
        chosen: int,
        summary_text: str,
        guild_id: int | None = None,
        channel_id: int | None = None,
    ) -> None:
        """第4段階: 候補比較選定の結果を行動台帳（kind='candidate_compare'）へ記録する（fail-open）。"""
        try:
            store = getattr(self, "memory_store", None)
            add_fn = getattr(store, "add_bot_activity", None)
            if not callable(add_fn):
                return
            clean_summary = (
                str(summary_text or "").strip() or "(empty)"
            )[:PROACTIVE_CANDIDATE_COMPARE_SUMMARY_MAX_CHARS]
            detail_json = _build_candidate_compare_detail(candidates_meta, chosen)
            persona = cfg_persona_namespace(custom_cfg=cfg)
            call_res = add_fn(
                persona=persona,
                front="discord",
                kind=PROACTIVE_CANDIDATE_COMPARE_KIND,
                summary=clean_summary,
                detail=detail_json,
                guild_id=guild_id,
                channel_id=channel_id,
                source_ref=PROACTIVE_CANDIDATE_COMPARE_SOURCE_REF,
            )
            await _safe_await(call_res)
            log.info(
                "[CANDIDATE_COMPARE] scope=%s chosen=%d total=%d",
                PROACTIVE_CANDIDATE_COMPARE_SCOPE,
                chosen,
                len(candidates_meta),
            )
        except Exception as e:
            log.warning("proactive candidate_compare record failed (fail-open): %r", e)

    async def _generate_proactive_reply(
        self,
        prompt: str,
        *,
        system_prompt: str,
        source: str,
        channel_id: int | None = None,
        recent_replies: list[str] | None = None,
        guild_id: int | None = None,
        initial_seed_ids: Sequence[str] | None = None,
        on_seed_used: Callable[[Sequence[str]], None] | None = None,
        next_seed_prompt_fn: Callable[[set[str]], Awaitable[ProactiveSeedSelection | None]] | None = None,
        initial_selection: ProactiveSeedSelection | None = None,
    ) -> str:
        with contextlib.suppress(Exception):
            setattr(self, "_last_proactive_winning_selection", initial_selection)
        try:
            compare_enabled = bool(cfg_bool("PROACTIVE_CANDIDATE_COMPARE_ENABLED", True))
            candidate_count = max(
                int(cfg_int("PROACTIVE_CANDIDATE_COUNT", DEFAULT_PROACTIVE_CANDIDATE_COUNT)),
                1,
            )
        except Exception as e:
            log.warning("proactive candidate compare config read failed (fail-open): %r", e)
            compare_enabled = False
            candidate_count = 1

        if not compare_enabled or candidate_count <= 1:
            return await self._generate_single_proactive_reply(
                prompt,
                system_prompt=system_prompt,
                source=source,
                channel_id=channel_id,
                recent_replies=recent_replies,
                initial_seed_ids=initial_seed_ids,
                on_seed_used=on_seed_used,
                next_seed_prompt_fn=next_seed_prompt_fn,
                initial_selection=initial_selection,
            )

        candidate_selections: dict[int, ProactiveSeedSelection] = {}
        candidates_meta, passed = await self._collect_proactive_candidates(
            prompt,
            system_prompt=system_prompt,
            source=source,
            candidate_count=candidate_count,
            channel_id=channel_id,
            recent_replies=recent_replies,
            initial_seed_ids=initial_seed_ids,
            on_seed_used=on_seed_used,
            next_seed_prompt_fn=next_seed_prompt_fn,
            initial_selection=initial_selection,
            candidate_selections=candidate_selections,
        )
        if not candidates_meta:
            return ""
        if len(candidates_meta) == 1:
            if passed:
                chosen_sel = candidate_selections.get(passed[0][0], initial_selection)
                with contextlib.suppress(Exception):
                    setattr(self, "_last_proactive_winning_selection", chosen_sel)
                return passed[0][1]
            return ""

        if not passed:
            await self._record_proactive_candidate_compare(
                candidates_meta=candidates_meta,
                chosen=-1,
                summary_text=candidates_meta[0]["display_text"],
                guild_id=guild_id,
                channel_id=channel_id,
            )
            return ""

        chosen_idx, chosen_text = self._choose_proactive_candidate(
            passed, channel_id=channel_id, recent_replies=recent_replies
        )
        chosen_sel = candidate_selections.get(chosen_idx, initial_selection)
        with contextlib.suppress(Exception):
            setattr(self, "_last_proactive_winning_selection", chosen_sel)
        await self._record_proactive_candidate_compare(
            candidates_meta=candidates_meta, chosen=chosen_idx,
            summary_text=chosen_text, guild_id=guild_id, channel_id=channel_id,
        )
        return chosen_text

    async def _store_proactive_bot_utterance(self, channel: discord.abc.Messageable, raw_reply: str) -> None:
        try:
            cleaned_reply = extract_first_user_facing_reply(str(raw_reply or ""))
            if not cleaned_reply or looks_like_abnormal_assistant_reply(cleaned_reply):
                return
            store_method = getattr(self.memory_store, "add_bot_utterance", None)
            if not callable(store_method):
                return
            guild_obj = getattr(channel, "guild", None)
            await store_method(
                persona=cfg_persona_namespace(custom_cfg=cfg),
                guild_id=getattr(guild_obj, "id", None),
                channel_id=getattr(channel, "id", None),
                content=cleaned_reply,
            )
        except Exception as e:
            log.exception("proactive bot utterance save failed: %s", e)

    async def _store_proactive_episode_memory(
        self,
        channel: discord.abc.Messageable,
        reply: str,
        *,
        source: str,
        topic_summary: str = "",
        details: str = "",
    ) -> None:
        try:
            store = getattr(self, "memory_store", None)
            add_episode = getattr(store, "add_episode", None)
            if not callable(add_episode) or not cfg_bool("MEMORY_EPISODE_ENABLED", True):
                return

            guild_obj = getattr(channel, "guild", None)
            guild_id_val = getattr(guild_obj, "id", None)
            cid = getattr(channel, "id", None)
            persona = cfg_persona_namespace(custom_cfg=cfg)

            label = PROACTIVE_EPISODE_SOURCE_LABEL_MAP.get(source, PROACTIVE_EPISODE_DEFAULT_LABEL)
            summary = (
                f"{label}（{topic_summary[:80]}）{PROACTIVE_EPISODE_SUMMARY_SUFFIX_WITH_TOPIC}"
                if topic_summary
                else f"{label}{PROACTIVE_EPISODE_SUMMARY_SUFFIX_NO_TOPIC}"
            )
            what_text = f"情報源: {label}\n参照内容: {details[:400]}" if details else f"情報源: {label}"

            call_res = add_episode(
                persona=persona,
                guild_id=guild_id_val,
                channel_id=cid,
                user_id=None,
                summary=summary[:280],
                what=what_text[:600],
                bot_action=reply[:600],
                importance=float(cfg("MEMORY_EPISODE_BASE_IMPORTANCE", 0.50) or 0.50),
                tags=[PROACTIVE_EPISODE_TAGS[0], source, PROACTIVE_EPISODE_TAGS[1]],
            )
            await _safe_await(call_res)
            log.info("proactive episode memory stored: source=%s summary=%r", source, summary)
        except Exception as e:
            log.warning("failed to store proactive episode memory: %r", e)

    def _select_proactive_x_seed(
        self,
        items: Sequence[dict[str, Any]],
        *,
        channel_context_block: str,
        recent_topics_block: str,
        exclude_seed_ids: set[str] | frozenset[str] = frozenset(),
    ) -> ProactiveSeedSelection | None:
        """Xタイムライン候補からクールダウン外の1件を選びプロンプトを構築する（§212）。"""
        pairs = [(make_x_post_seed_id(item), dict(item)) for item in items if isinstance(item, dict)]
        selected, used_fallback = select_seeds_with_cooldown(
            pairs,
            get_proactive_seed_usage(self),
            now=time.time(),
            cooldown_sec=self._proactive_seed_cooldown_sec(),
            limit=1,
            exclude_seed_ids=exclude_seed_ids,
            recent_topic_summaries=extract_topics_from_recent_block(recent_topics_block),
            seed_text_fn=lambda item: str(item.get("text") or ""),
        )
        if not selected:
            return None
        chosen_sid, chosen_item = selected[0]
        block = format_x_timeline_items_for_prompt([chosen_item], limit=1)
        if not block:
            return None
        prompt = self._build_proactive_x_timeline_prompt(
            block,
            channel_context_block=channel_context_block,
            recent_topics_block=recent_topics_block,
        )
        topic_label = summarize_utterance_to_topic(str(chosen_item.get("text") or ""))
        return ProactiveSeedSelection(
            source="x",
            prompt=prompt,
            seed_ids=[chosen_sid],
            topic_label=topic_label,
            details=block,
            items=[chosen_item],
            block_text=block,
            used_cooldown_fallback=used_fallback,
        )

    def _select_proactive_img_seed(
        self,
        threads: Sequence[dict[str, Any]],
        *,
        format_func: Callable[[list[dict[str, Any]]], str] | None,
        channel_context_block: str,
        recent_topics_block: str,
        exclude_seed_ids: set[str] | frozenset[str] = frozenset(),
    ) -> ProactiveSeedSelection | None:
        """IMG勢いスレッド候補からクールダウン外の1スレを選びプロンプトを構築する（§212）。"""
        pairs = [(make_img_thread_seed_id(t), dict(t)) for t in threads if isinstance(t, dict)]
        selected, used_fallback = select_seeds_with_cooldown(
            pairs,
            get_proactive_seed_usage(self),
            now=time.time(),
            cooldown_sec=self._proactive_seed_cooldown_sec(),
            limit=1,
            exclude_seed_ids=exclude_seed_ids,
            recent_topic_summaries=extract_topics_from_recent_block(recent_topics_block),
            seed_text_fn=lambda item: f"{item.get('title') or ''} {item.get('text') or ''}",
        )
        if not selected:
            return None
        chosen_sid, chosen_thread = selected[0]
        if callable(format_func):
            block = format_func([chosen_thread])
        else:
            block = f"- {chosen_thread.get('text', '')}"
        if not block:
            return None
        prompt = self._build_proactive_img_prompt(
            block,
            channel_context_block=channel_context_block,
            recent_topics_block=recent_topics_block,
        )
        raw_title = str(chosen_thread.get("title") or chosen_thread.get("text") or "").strip()
        topic_label = summarize_utterance_to_topic(raw_title)
        return ProactiveSeedSelection(
            source="img",
            prompt=prompt,
            seed_ids=[chosen_sid],
            topic_label=topic_label,
            details=block,
            items=[chosen_thread],
            block_text=block,
            used_cooldown_fallback=used_fallback,
        )

    async def _select_proactive_user_interest_seed(
        self,
        interests: Sequence[dict[str, Any]],
        *,
        channel_context_block: str,
        recent_topics_block: str,
        exclude_seed_ids: set[str] | frozenset[str] = frozenset(),
    ) -> ProactiveSeedSelection | None:
        """ユーザー関心事候補からクールダウン外の1件を選びプロンプトを構築する（§212）。"""
        pairs = [(make_user_interest_seed_id(it), dict(it)) for it in interests if isinstance(it, dict)]
        selected, used_fallback = select_seeds_with_cooldown(
            pairs,
            get_proactive_seed_usage(self),
            now=time.time(),
            cooldown_sec=self._proactive_seed_cooldown_sec(),
            limit=1,
            exclude_seed_ids=exclude_seed_ids,
            pick_random_fresh=True,
            recent_topic_summaries=extract_topics_from_recent_block(recent_topics_block),
            seed_text_fn=lambda item: f"{item.get('topic') or ''} {item.get('detail') or ''}",
        )
        if not selected:
            return None
        chosen_sid, chosen_interest = selected[0]
        interest_block = format_user_interests_for_prompt([chosen_interest])
        if not interest_block:
            return None
        prompt = self._build_proactive_user_interest_prompt(
            interest_block,
            channel_context_block=channel_context_block,
            recent_topics_block=recent_topics_block,
        )
        if chosen_interest.get("id"):
            with contextlib.suppress(Exception):
                await _safe_await(self.memory_store.touch_user_interest(int(chosen_interest["id"])))
        return ProactiveSeedSelection(
            source="user_interest",
            prompt=prompt,
            seed_ids=[chosen_sid],
            topic_label=str(chosen_interest.get("topic") or "ユーザー関心事").strip()[:60],
            details=interest_block,
            items=[chosen_interest],
            block_text=interest_block,
            used_cooldown_fallback=used_fallback,
        )

    async def _prepare_proactive_non_memory_provider(
        self,
        source: str,
        *,
        channel_id: int,
        guild_id: int | None,
        channel_context_block: str,
        recent_topics_block: str,
    ) -> tuple[ProactiveSeedSelection, Callable[[set[str]], Awaitable[ProactiveSeedSelection | None]]] | None:
        """x / img / user_interest の初期種選択と重複リトライ時の種差し替え関数を構築する（§212）。"""
        if source == "x":
            log.info("proactive action: attempting to fetch X timeline")
            timeline_limit = max(cfg_int("SPONTANEOUS_X_TIMELINE_POSTS", 10), 1)
            raw_items = await fetch_recent_x_timeline_items(limit=timeline_limit)
            rotated = rotate_x_timeline_items_for_spontaneous(self, raw_items, limit=timeline_limit)
            initial = self._select_proactive_x_seed(
                rotated, channel_context_block=channel_context_block, recent_topics_block=recent_topics_block
            )
            if initial is None:
                raise RuntimeError("empty x timeline")
            async def _next_x(tried: set[str]) -> ProactiveSeedSelection | None:
                return self._select_proactive_x_seed(
                    rotated, channel_context_block=channel_context_block,
                    recent_topics_block=recent_topics_block, exclude_seed_ids=tried,
                )
            log.info("proactive action: successfully built X timeline prompt")
            return initial, _next_x

        if source == "img":
            log.info("proactive action: attempting to fetch IMG catalog")
            from harness.agent.tool_registry.web_research import _img_helper
            fetch_func = getattr(_img_helper, "fetch_img_top5_threads", None)
            if not callable(fetch_func):
                raise RuntimeError("img helper fetch_img_top5_threads not found")
            raw_threads = await fetch_func(limit=5)
            if not raw_threads:
                raise RuntimeError("empty img catalog")
            format_func = getattr(_img_helper, "format_img_top5_summary", None)
            initial = self._select_proactive_img_seed(
                raw_threads, format_func=format_func,
                channel_context_block=channel_context_block, recent_topics_block=recent_topics_block,
            )
            if initial is None:
                raise RuntimeError("empty img catalog")
            async def _next_img(tried: set[str]) -> ProactiveSeedSelection | None:
                return self._select_proactive_img_seed(
                    raw_threads, format_func=format_func,
                    channel_context_block=channel_context_block,
                    recent_topics_block=recent_topics_block, exclude_seed_ids=tried,
                )
            log.info("proactive action: successfully built IMG prompt")
            return initial, _next_img

        if source == "user_interest":
            log.info("proactive action: attempting to fetch user interests")
            persona = cfg_persona_namespace(custom_cfg=cfg)
            fetch_limit = max(cfg_int("PROACTIVE_USER_INTEREST_FETCH_LIMIT", 15), 5)
            interests = await self.memory_store.list_user_interests(
                persona=persona,
                guild_id=guild_id,
                channel_id=channel_id,
                limit=fetch_limit,
                min_interest_level=cfg_float("USER_INTERESTS_MIN_SCORE", 0.3),
            )
            if not interests:
                raise RuntimeError("no user interests found")
            initial = await self._select_proactive_user_interest_seed(
                interests, channel_context_block=channel_context_block, recent_topics_block=recent_topics_block
            )
            if initial is None:
                raise RuntimeError("empty user interests block")
            async def _next_ui(tried: set[str]) -> ProactiveSeedSelection | None:
                return await self._select_proactive_user_interest_seed(
                    interests, channel_context_block=channel_context_block,
                    recent_topics_block=recent_topics_block, exclude_seed_ids=tried,
                )
            log.info("proactive action: successfully built user interest prompt")
            return initial, _next_ui

        return None

    async def _prepare_proactive_memory_provider(
        self,
        *,
        channel_id: int,
        guild_id: int | None,
        channel_context_block: str,
        recent_topics_block: str,
    ) -> tuple[ProactiveSeedSelection, Callable[[set[str]], Awaitable[ProactiveSeedSelection | None]]]:
        """memory ソースの初期種選択と重複リトライ時の種差し替え関数を構築する（§212）。"""
        log.info("proactive action: using memory source")
        cached_seeds = await self._fetch_proactive_memory_seeds(channel_id=channel_id, guild_id=guild_id)
        initial = await self._build_proactive_memory_selection(
            channel_id=channel_id,
            guild_id=guild_id,
            channel_context_block=channel_context_block,
            recent_topics_block=recent_topics_block,
            max_seeds=1,
            cached_seeds=cached_seeds,
        )
        if initial is None:
            initial = ProactiveSeedSelection(source="memory", prompt="", seed_ids=[])

        async def _next_memory(tried: set[str]) -> ProactiveSeedSelection | None:
            return await self._build_proactive_memory_selection(
                channel_id=channel_id,
                guild_id=guild_id,
                channel_context_block=channel_context_block,
                recent_topics_block=recent_topics_block,
                exclude_seed_ids=tried,
                max_seeds=1,
                force_chat_mode=True,
                cached_seeds=cached_seeds,
            )

        return initial, _next_memory

    async def _proactive_action(self) -> None:
        if not getattr(self, "is_active", True):
            log.info("proactive action skipped: reason=not_active")
            return
        if not cfg_bool("AGENT_PROACTIVE_POST_ENABLED", True):
            log.info("proactive action skipped: reason=proactive_post_disabled")
            return
        from lib.date_utils import is_in_quiet_window, now_jst
        if cfg_bool("BOT_QUIET_HOURS_ENABLED", False):
            if is_in_quiet_window(
                now_jst(),
                str(cfg("BOT_QUIET_HOURS_START", "01:00")),
                str(cfg("BOT_QUIET_HOURS_END", "07:00")),
            ):
                log.info("proactive action skipped: reason=quiet_hours (bot is sleeping)")
                return
        channel_id_value = cfg_primary_channel_id(0)
        if channel_id_value <= 0:
            log.info("proactive action skipped: reason=no_primary_channel channel_id=%s", channel_id_value)
            return

        async with self._emotion_lock:
            last_human_ts = float(self.emotion_state.last_human_message_ts or 0.0)
            last_post_ts = float(self.emotion_state.last_proactive_post_ts or 0.0)
            failures, last_attempt_ts = self._get_proactive_failure_state()
            if failures > 0 and last_attempt_ts > 0.0 and last_human_ts > last_attempt_ts:
                log.info(
                    "[PROACTIVE_BACKOFF] reset by human activity: prev_failures=%d last_human_ts=%.1f last_attempt_ts=%.1f",
                    failures,
                    last_human_ts,
                    last_attempt_ts,
                )
                self._proactive_consecutive_failures = 0
                failures = 0

        now = time.time()
        if last_human_ts > 0:
            idle_sec = max(now - float(self._last_managed_human_message_ts or 0.0), 0.0)
            min_idle_sec = cfg_float("AGENT_PROACTIVE_MIN_IDLE_SEC", 45 * 60.0)
            if idle_sec < min_idle_sec:
                log.info(
                    "proactive action skipped: reason=min_idle_not_met idle_sec=%.1f min_idle_sec=%.1f",
                    idle_sec,
                    min_idle_sec,
                )
                return

        cooldown_sec = cfg_float("AGENT_PROACTIVE_COOLDOWN_SEC", 3 * 3600.0)
        elapsed_post = now - last_post_ts
        if elapsed_post < cooldown_sec:
            log.info(
                "proactive action skipped: reason=cooldown elapsed_sec=%.1f cooldown_sec=%.1f",
                elapsed_post,
                cooldown_sec,
            )
            return

        channel = await self._resolve_proactive_channel(channel_id_value)
        if channel is None:
            log.info("proactive action skipped: reason=channel_not_resolved channel_id=%s", channel_id_value)
            return

        if failures > 0 and last_attempt_ts > 0.0:
            backoff_sec = calculate_proactive_failure_backoff_sec(failures)
            elapsed_attempt = max(now - last_attempt_ts, 0.0)
            if elapsed_attempt < backoff_sec:
                remaining_sec = max(backoff_sec - elapsed_attempt, 0.0)
                log.info(
                    "[PROACTIVE_BACKOFF] skipped: failures=%d remaining_sec=%.0f",
                    failures,
                    remaining_sec,
                )
                return

        send_succeeded = False
        try:
            guild_obj = getattr(channel, "guild", None)
            guild_id_val = getattr(guild_obj, "id", None)
            channel_context_block = await self._build_proactive_channel_context_block(
                channel_id=channel.id,
                guild_id=guild_id_val,
            )
            recent_topics_block = await self._build_proactive_recent_topics_block(
                channel_id=channel.id,
            )

            proactive_system_prompt = build_topic_system_prompt()
            typing_enabled = bool(
                cfg_bool("DISCORD_TYPING_INDICATOR_ENABLED", False)
                or cfg_bool("TYPING_INDICATOR_ENABLED", False)
            )
            typing_cm = channel.typing() if typing_enabled else contextlib.nullcontext()
            active_selection: ProactiveSeedSelection | None = None
            async with typing_cm:
                source = choose_spontaneous_source()
                log.info("proactive action starting: chosen source=%s", source)
                next_seed_fn: Callable[[set[str]], Awaitable[ProactiveSeedSelection | None]] | None = None

                if source in ("x", "img", "user_interest"):
                    try:
                        prepared = await self._prepare_proactive_non_memory_provider(
                            source,
                            channel_id=channel.id,
                            guild_id=guild_id_val,
                            channel_context_block=channel_context_block,
                            recent_topics_block=recent_topics_block,
                        )
                        if prepared is None:
                            raise RuntimeError(f"unsupported source: {source}")
                        active_selection, next_seed_fn = prepared
                    except Exception as e:
                        log.warning("%s proactive prompt failed, fallback to memory: %r", source, e)
                        source = "memory"

                if source == "memory":
                    active_selection, next_seed_fn = await self._prepare_proactive_memory_provider(
                        channel_id=channel.id,
                        guild_id=guild_id_val,
                        channel_context_block=channel_context_block,
                        recent_topics_block=recent_topics_block,
                    )

                assert active_selection is not None
                with contextlib.suppress(Exception):
                    setattr(self, "_last_proactive_winning_selection", None)
                reply = await self._generate_proactive_reply(
                    active_selection.prompt,
                    system_prompt=proactive_system_prompt,
                    source=source,
                    channel_id=channel.id,
                    guild_id=guild_id_val,
                    initial_seed_ids=active_selection.seed_ids,
                    on_seed_used=self._record_proactive_seeds_used,
                    next_seed_prompt_fn=next_seed_fn,
                    initial_selection=active_selection,
                )
                if not reply and source != "memory":
                    log.warning("proactive reply source=%s was unusable; retrying with memory prompt", source)
                    source = "memory"
                    active_selection, next_seed_fn = await self._prepare_proactive_memory_provider(
                        channel_id=channel.id,
                        guild_id=guild_id_val,
                        channel_context_block=channel_context_block,
                        recent_topics_block=recent_topics_block,
                    )
                    with contextlib.suppress(Exception):
                        setattr(self, "_last_proactive_winning_selection", None)
                    reply = await self._generate_proactive_reply(
                        active_selection.prompt,
                        system_prompt=proactive_system_prompt,
                        source=source,
                        channel_id=channel.id,
                        guild_id=guild_id_val,
                        initial_seed_ids=active_selection.seed_ids,
                        on_seed_used=self._record_proactive_seeds_used,
                        next_seed_prompt_fn=next_seed_fn,
                        initial_selection=active_selection,
                    )
                if not reply:
                    log.warning("proactive action skipped: no usable reply source=%s", source)
                    await self._record_proactive_attempt_failure()
                    return
            sent = await channel.send(_format_reply(reply))
            send_succeeded = True
            await self._reset_proactive_failure_backoff(update_attempt_ts=True)
            self._record_proactive_reply(reply)
            winning_sel = getattr(self, "_last_proactive_winning_selection", None) or active_selection
            if isinstance(winning_sel, ProactiveSeedSelection) and winning_sel.seed_ids:
                self._record_proactive_seeds_used(winning_sel.seed_ids)
            timeline_block = winning_sel.block_text if isinstance(winning_sel, ProactiveSeedSelection) and source in ("img", "x") else ""
            timeline_items = list(winning_sel.items) if isinstance(winning_sel, ProactiveSeedSelection) and source in ("img", "x") else []
            interest_block = winning_sel.block_text if isinstance(winning_sel, ProactiveSeedSelection) and source == "user_interest" else ""
            await self._store_proactive_bot_utterance(channel, reply)
            bot_uid = self.bot.user.id if self.bot.user else None
            if hasattr(self, "channel_context_cache") and self.channel_context_cache is not None:
                if channel.id not in self.channel_context_cache and isinstance(self.channel_context_cache, dict):
                    self.channel_context_cache[channel.id] = deque(maxlen=max(cfg_int("DISCORD_CHANNEL_CONTEXT_LIMIT", 50), 10))
                append_context_message(self.channel_context_cache, sent, bot_user_id=bot_uid)
            if hasattr(self, "thread_tracker") and self.thread_tracker:
                try:
                    self.thread_tracker.record_message(sent, bot_user_id=bot_uid)
                except Exception as e:
                    log.warning("failed to record proactive message to thread_tracker: %r", e)

            # エピソード記憶の永続化および直近話題キャッシュへの記録（§212）
            topic_summary_val = ""
            details_val = ""
            if source in ("img", "x") and timeline_block:
                details_val = str(timeline_block or "")
                first_line = details_val.splitlines()[0] if details_val else ""
                topic_summary_val = (
                    (winning_sel.topic_label if isinstance(winning_sel, ProactiveSeedSelection) else "")
                    or first_line.lstrip("- 【1位】URL: ").strip()[:60]
                )
            elif source == "user_interest" and interest_block:
                details_val = str(interest_block or "")
                topic_summary_val = (
                    (winning_sel.topic_label if isinstance(winning_sel, ProactiveSeedSelection) else "")
                    or "ユーザー関心事"
                )
            elif source == "memory":
                topic_val_local = (
                    winning_sel.topic_label if isinstance(winning_sel, ProactiveSeedSelection) else ""
                )
                if not topic_val_local and hasattr(self, "emotion_state") and hasattr(self, "_emotion_lock"):
                    async with self._emotion_lock:
                        topic_val_local = str(getattr(self.emotion_state, "recent_topic_hint", "") or "").strip()
                if topic_val_local:
                    topic_summary_val = topic_val_local
                    details_val = (
                        (winning_sel.details if isinstance(winning_sel, ProactiveSeedSelection) else "")
                        or topic_val_local
                    )

            self._record_proactive_topic(
                topic_summary_val or reply,
                is_label=bool(topic_summary_val and topic_summary_val != "ユーザー関心事"),
            )

            await self._store_proactive_episode_memory(
                channel,
                reply,
                source=source,
                topic_summary=topic_summary_val,
                details=details_val,
            )

            try:
                if hasattr(self, "_store_channel_research_cache"):
                    if source == "img" and "timeline_items" in locals() and timeline_items:
                        self._store_channel_research_cache(channel.id, {
                            "mode": "img_top5",
                            "summary": str(timeline_block or ""),
                            "threads": list(timeline_items),
                            "sources": [str(t.get("url") or "") for t in timeline_items if t.get("url")],
                            "query": "https://img.2chan.net/b/futaba.php?mode=cat&sort=6",
                        })
                    elif source == "x" and "timeline_items" in locals() and timeline_items:
                        self._store_channel_research_cache(channel.id, {
                            "mode": "x_timeline",
                            "summary": str(timeline_block or ""),
                            "sources": [str(p.get("url") or "") for p in timeline_items if p.get("url")],
                            "query": "https://x.com/home",
                        })

                pseudo_hint = ""
                if source == "x" and timeline_block:
                    pseudo_hint = f"(内心のメモ: 直前に自分が振った話題の背景はXタイムラインから拾った: {timeline_block[:800]})"
                elif source == "img" and timeline_block:
                    pseudo_hint = f"(内心のメモ: 直前に自分が振った話題の背景はふたばの勢い上位スレッドから拾った: {timeline_block[:800]})"
                elif source == "user_interest" and interest_block:
                    pseudo_hint = f"(内心のメモ: 直前に自分が振った話題の背景はユーザーの関心事から拾った: {interest_block[:800]})"
                elif source == "memory":
                    mem_topic = topic_summary_val
                    if not mem_topic:
                        async with self._emotion_lock:
                            mem_topic = str(self.emotion_state.recent_topic_hint or "").strip()
                    if mem_topic:
                        pseudo_hint = f"(内心のメモ: 直前に自分が振った話題の背景は最近気になっていた題材から拾った: {mem_topic})"

                if pseudo_hint and channel.id in self.channel_context_cache:
                    turn: dict[str, Any] = {
                        "id": -random.randint(1000000, 9999999),
                        "author_id": None,
                        "role": "system",
                        "name": "System",
                        "content": pseudo_hint,
                        "line": f"System: {pseudo_hint}",
                        "created_at_ts": time.time(),
                    }
                    self.channel_context_cache[channel.id].append(turn)
            except Exception as e:
                log.warning("failed to inject proactive pseudo hint or research cache: %r", e)
            async with self._emotion_lock:
                self.emotion_state.boredom = max(0.0, float(self.emotion_state.boredom or 0.0) - 0.70)
                self.emotion_state.loneliness = max(0.0, float(self.emotion_state.loneliness or 0.0) - 0.55)
                self.emotion_state.last_proactive_post_ts = time.time()
                self.emotion_state.mood, self.emotion_state.mood_reason = self._derive_mood_from_state()
            self._save_emotion_state()
        except Exception as e:
            log.exception("agent proactive action failed: %s", e)
            if not send_succeeded:
                await self._record_proactive_attempt_failure()


_AgentProactiveMixin = AgentProactiveMixin
