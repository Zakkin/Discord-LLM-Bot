from __future__ import annotations

import logging
import re
import time
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Optional

import discord

from lib.text_utils import compact_whitespace, truncate_text

from ollama_bot.common.config_helpers import cfg, cfg_bool
from ollama_bot.common.discord_helpers import (
    ContextTurn,
    author_id,
    channel_id,
    collect_reply_chain,
    content,
    context_boundary_of,
    display_name,
    find_reply_parent_from_cache,
    format_message_reactions,
    is_context_item_after_boundary,
    prune_reply_chain_from_cache,
    recent_context_items,
)
from ollama_bot.common.bot_identity import BotIdentity, is_bot_name_mentioned, resolve_bot_identity
from .thread_tracker import ConversationThread, ThreadTracker
from harness.agent.memory_manager import MemoryStore
from ollama_bot.ollama_chat_.ollama_chat_types import EmotionState
from .system_prompts import (
    USER_REPLY_BASE_PARTS,
    append_chat_reply_output_suffix,
    build_playful_say_request_instruction,
    build_user_prompt_target_is_ai_parts,
)
from .budget import (
    _build_recent_turns,
    _context_max_age_sec,
    _filter_prompt_context_lines,
    _get_relevant_episode_lines,
    _looks_like_bot_emotion_or_relationship_query,
    _trim_prompt_inputs,
    build_agent_persona_parts,
    compute_dynamic_prompt_token_budget,
    estimate_text_tokens,
    sanitize_memory_candidates,
)
from .analyzer import (
    _analyze_pre_reply_context,
    _looks_like_external_research_context_request,
    _looks_like_puzzle_or_riddle_message,
    _looks_like_recall_question,
    _looks_like_source_question,
    _looks_like_utterance_element_question,
    detect_third_party_hearsay,
    extract_playful_say_request,
    looks_like_ai_utterance_confirmation,
    looks_like_user_playful_request_or_command,
)
from . import discussed_topics
from . import lessons
from . import overlay_injector
from . import reaction_reply_hint
from .injection_registry import (
    PromptInjectionRegistry,
    append_registered_block,
    append_registered_lines,
)
from .history_helpers import sort_context_lines_chronologically
from .builder_parts.helpers import (
    _EMOJI_RE,
    _MEMORY_LINE_PREFIX_RE,
    _REACTION_SUFFIX_RE,
    _REPLY_TARGET_IN_SPEAKER_RE,
    _collect_reply_root_burst,
    _collect_same_author_burst_continuation_texts,
    _dedup_context_lines_preferring_reactions,
    _detect_recent_bot_utterance_tsukkomi,
    _drop_future_context_lines,
    _extract_clean_speaker_name,
    _format_reply_tree_context,
    _format_user_calling_name,
    _future_only_context_lines,
    _has_reaction_suffix,
    _is_bot_utterance_already_present,
    _normalize_context_line_key,
    _parse_formatted_memory_provenance,
    _select_target_memories_for_source_question,
    _strip_reaction_suffix,
    sanitize_deliberation_avoid,
)
from .builder_parts.trimming import (
    _KNOWN_SECTION_PREFIXES,
    _PROTECTED_SECTION_HEADERS,
    _extract_section_header,
    _is_protected_section_header,
    _measure_prompt_sections,
    _trim_user_prompt_parts_to_budget,
)
from .builder_parts.break_prompts import (
    build_break_reply_prompt,
    build_memory_break_prompt,
    build_user_interest_break_prompt,
)

log = logging.getLogger("harness.agent.prompt_manager.builder")


async def _build_user_prompt(
    message: discord.Message,
    cache: dict[int, deque[dict[str, Any]]],
    memory_store: MemoryStore,
    *,
    bot_user_id: Optional[int],
    emotion_state: EmotionState | None = None,
    core_beliefs: Optional[list[str]] = None,
    effective_user_text: str = "",
    media_prompt_parts: Optional[list[str]] = None,
    habit_profile_lines: Optional[list[str]] = None,
    fetch_recent_context_lines: Callable[[discord.Message], Awaitable[list[str]]],
    find_last_assistant_message_text: Callable[..., Awaitable[str]],
    preferred_emotion_tags: Optional[list[str]] = None,
    user_relationships: Optional[dict[int, Any]] = None,
    bot_identity: Optional[BotIdentity] = None,
    thread_tracker: Optional[ThreadTracker] = None,
    tool_registry: Any = None,
    channel_summary: Optional[str] = None,
    injection_registry: PromptInjectionRegistry | None = None,
    system_prompt: str = "",
) -> tuple[str, list[int], list[str], str, dict[str, Any], dict[str, Any], dict[str, Any]]:
    from . import context_helpers
    from harness.agent.memory_manager import logic as memory_logic
    from . import prospective_memory
    from . import user_interest_logic
    from . import user_profile_logic
    from .working_memory import (
        build_working_context,
        format_working_context_for_prompt,
    )
    from ollama_bot.common import ollama_helpers

    cid = channel_id(message)
    current_thread: Optional[ConversationThread] = None
    raw_current_thread_turns: list[ContextTurn] = []
    parallel_threads: list[ConversationThread] = []
    origin_ctx: dict[str, str] = {}
    if thread_tracker is not None and cid is not None:
        active_threads_fn: Any = getattr(memory_store, "get_active_channel_threads", None) if memory_store is not None else None
        if (
            not thread_tracker.get_active_threads(cid)
            and callable(active_threads_fn)
        ):
            try:
                min_active_ts = time.time() - getattr(thread_tracker, "thread_max_idle_sec", 900.0)
                guild_id_val = getattr(getattr(message, "guild", None), "id", None)
                try:
                    db_threads = await active_threads_fn(
                        persona=memory_logic._persona_from_cfg(cfg),
                        guild_id=guild_id_val,
                        channel_id=cid,
                        min_active_ts=min_active_ts,
                    )
                except TypeError:
                    db_threads = await active_threads_fn(channel_id=cid)
                if isinstance(db_threads, list) and db_threads:
                    thread_tracker.hydrate_channel_threads(cid, db_threads)
            except Exception as e:
                log.debug("[prompt-manager] Failed to hydrate channel threads from db: %r", e)

        matched_thread = thread_tracker.match_thread(message, bot_user_id=bot_user_id, bot_identity=bot_identity)
        raw_current_thread_turns = list(matched_thread.turns)
        # 返信待機中に届いた後続メッセージ（短文連投の続き等）は record_message で同じスレッドへ
        # 追加され続けるため、対象メッセージを上限としたスナップショットでプロンプトを組み立てる。
        boundary_id, boundary_ts = context_boundary_of(message)
        current_thread = matched_thread.snapshot_until(boundary_id=boundary_id, boundary_ts=boundary_ts)
        excluded_thread_ids: set[str] = {current_thread.thread_id}
        if current_thread.parent_thread_id:
            excluded_thread_ids.add(current_thread.parent_thread_id)
        parallel_threads = thread_tracker.get_parallel_threads(
            cid,
            current_thread.thread_id,
            before_message=message,
            exclude_thread_ids=excluded_thread_ids,
        )
        origin_ctx = thread_tracker.get_message_origin_context(message, bot_user_id=bot_user_id, bot_identity=bot_identity)

    cached_prompt_items = recent_context_items(
        cache,
        cid,
        before_message=message,
        max_age_sec=_context_max_age_sec(),
    ) if cid is not None else []
    context_lines = [str(item.get("line", "")) for item in cached_prompt_items if item.get("line")]
    handled_message_ids: list[int] = []

    fetched_context_lines = await fetch_recent_context_lines(message)
    if fetched_context_lines:
        context_lines = _dedup_context_lines_preferring_reactions(context_lines, fetched_context_lines)
    elif context_lines:
        context_lines = _dedup_context_lines_preferring_reactions(context_lines)
    # 最終防御: 取得経路（キャッシュ／外部注入の履歴取得）に関わらず、対象メッセージより後にしか
    # 存在しない発言行は会話履歴から除外する。
    future_only_lines = _future_only_context_lines(
        message,
        [*(cache.get(cid, []) if cid is not None else []), *raw_current_thread_turns],
    )
    context_lines = _drop_future_context_lines(context_lines, future_only_lines)
    context_lines = _filter_prompt_context_lines(context_lines)
    context_lines = _dedup_context_lines_preferring_reactions(context_lines)

    parts = list(USER_REPLY_BASE_PARTS)
    reg = injection_registry if injection_registry is not None else PromptInjectionRegistry()
    if system_prompt:
        reg.register_prompt(system_prompt, role="system", source="system_prompt")

    last_assistant_text = await find_last_assistant_message_text(message, bot_user_id=bot_user_id, cache=cache)
    user_text_for_prompt = (effective_user_text or content(message) or "（本文なし）").strip()
    burst_continuations = _collect_same_author_burst_continuation_texts(
        message,
        [*(cache.get(cid, []) if cid is not None else []), *raw_current_thread_turns],
    )
    if burst_continuations:
        missing_cont = [t for t in burst_continuations if t not in user_text_for_prompt]
        if missing_cont:
            user_text_for_prompt = f"{user_text_for_prompt}\n" + "\n".join(missing_cont)
            log.info(
                "[prompt-manager] Coalesced %d same-author burst continuation(s) into target text: %r",
                len(missing_cont),
                user_text_for_prompt[:100],
            )
    log.info(
        "[prompt-manager] _build_user_prompt starting: cid=%s, author=%s (text=%r)",
        cid,
        author_id(message),
        user_text_for_prompt[:60],
    )
    reply_chain = await collect_reply_chain(message)
    pre_pruned_reply_parent: Optional[dict[str, Any]] = None
    if cid is not None and reply_chain:
        latest_ref_for_parent = reply_chain[-1]
        latest_ref_mid_for_parent = getattr(latest_ref_for_parent, "id", None)
        if isinstance(latest_ref_mid_for_parent, int):
            pre_pruned_reply_parent = find_reply_parent_from_cache(
                cache,
                cid,
                latest_ref_mid_for_parent,
                bot_user_id=bot_user_id,
                before_message=message,
            )
        reply_chain = prune_reply_chain_from_cache(cache, cid, reply_chain)
    if thread_tracker is not None and cid is not None and current_thread is not None:
        excluded_tids: set[str] = {current_thread.thread_id}
        if current_thread.parent_thread_id:
            excluded_tids.add(current_thread.parent_thread_id)
        if reply_chain:
            msg_map = getattr(thread_tracker, "_message_to_thread", {}).get(cid, {})
            for rc_msg in reply_chain:
                rc_mid = getattr(rc_msg, "id", None)
                if isinstance(rc_mid, int) and rc_mid in msg_map:
                    excluded_tids.add(msg_map[rc_mid])
        parallel_threads = thread_tracker.get_parallel_threads(
            cid,
            current_thread.thread_id,
            before_message=message,
            exclude_thread_ids=excluded_tids,
        )
        effective_origin_topic = current_thread.origin_topic or (origin_ctx.get("origin_topic") if origin_ctx else None)
        if effective_origin_topic:
            parallel_threads = [pt for pt in parallel_threads if pt.topic != effective_origin_topic]
    latest_ref = reply_chain[-1] if reply_chain else None
    ref_author_id_val = author_id(latest_ref) if latest_ref else None
    is_reply_to_bot = bool(latest_ref is not None and bot_user_id is not None and ref_author_id_val == bot_user_id)
    is_reply_to_other_user = bool(latest_ref is not None and not is_reply_to_bot)
    if not latest_ref and "への返信）" in user_text_for_prompt:
        if "あなたの" in user_text_for_prompt or "Assistant" in user_text_for_prompt:
            is_reply_to_bot = True
        else:
            is_reply_to_other_user = True

    is_reply_message = bool(latest_ref is not None or is_reply_to_bot or is_reply_to_other_user or "への返信）" in user_text_for_prompt)

    is_replying_to_old_message = "への返信）" in user_text_for_prompt
    if is_replying_to_old_message and last_assistant_text:
        match = re.search(r"（.+?の「(.+)」への返信）", user_text_for_prompt, flags=re.DOTALL)
        if match:
            ref_text = match.group(1).strip()
            if ollama_helpers._normalize_compare_text(ref_text) in ollama_helpers._normalize_compare_text(last_assistant_text):
                is_replying_to_old_message = False

    is_reply_to_other_quick = is_replying_to_old_message and not ("あなたの" in user_text_for_prompt or "Assistant" in user_text_for_prompt)
    clean_user_text = context_helpers._strip_reply_prefix(user_text_for_prompt)
    is_dependent_on_prev = (
        context_helpers._looks_like_context_dependent_message(clean_user_text)
        or (is_replying_to_old_message and not is_reply_to_other_quick)
    )
    is_standalone_topic = context_helpers._looks_like_standalone_new_topic(
        user_text_for_prompt,
        last_assistant_text=last_assistant_text,
        is_reply=is_reply_message,
        context_lines=context_lines,
    )
    clean_search_user_text = re.sub(
        r"^[（(](?:あなたの「.*?」|[^）)]+?)への返信[）)]\s*",
        "",
        user_text_for_prompt,
        flags=re.DOTALL,
    ).strip() or user_text_for_prompt

    if is_reply_to_other_quick or is_standalone_topic or not is_dependent_on_prev:
        search_context_text = clean_search_user_text
    else:
        search_context_text = f"{last_assistant_text} {clean_search_user_text}".strip() if last_assistant_text else clean_search_user_text

    is_hearsay, hearsay_subject, hearsay_quote = detect_third_party_hearsay(
        user_text_for_prompt,
        context_lines=context_lines,
    )

    message_guild = getattr(message, "guild", None)
    gid = getattr(message_guild, "id", None) if message_guild is not None else None

    raw_memory_lines, raw_channel_summary = await memory_logic.get_relevant_memories(
        cfg=cfg,
        store=memory_store,
        guild_id=gid,
        channel_id=cid,
        user_id=author_id(message),
        preferred_emotion_tags=preferred_emotion_tags,
        user_text=search_context_text,
        include_channel_memories=bool(cfg("MEMORY_INCLUDE_CHANNEL_MEMORIES_IN_REPLY", True)),
        include_channel_summary=True,
    )
    if not raw_channel_summary and channel_summary:
        raw_channel_summary = channel_summary
    raw_memory_lines = sanitize_memory_candidates(raw_memory_lines, last_assistant_text=last_assistant_text)
    habit_profile_lines = list(habit_profile_lines or [])
    raw_recent_bot_utterances = await memory_store.get_recent_bot_utterances(
        persona=memory_logic._persona_from_cfg(cfg),
        guild_id=gid,
        channel_id=cid,
        limit=3,
        max_age_sec=_context_max_age_sec(),
    )
    recent_bot_utterances: list[str] = []
    for raw_utterance in raw_recent_bot_utterances:
        cleaned_utterance = ollama_helpers.extract_first_user_facing_reply(str(raw_utterance or ""))
        if cleaned_utterance and not ollama_helpers.looks_like_abnormal_assistant_reply(cleaned_utterance):
            recent_bot_utterances.append(cleaned_utterance)
    if is_replying_to_old_message and recent_bot_utterances:
        match = re.search(r"（.+?の「(.+)」への返信）", user_text_for_prompt, flags=re.DOTALL)
        if match:
            ref_text = match.group(1).strip()
            ref_norm = ollama_helpers._normalize_compare_text(ref_text)
            if any(
                ref_norm in ollama_helpers._normalize_compare_text(u)
                or ollama_helpers._normalize_compare_text(u) in ref_norm
                for u in recent_bot_utterances
            ):
                is_replying_to_old_message = False
    external_research_request = _looks_like_external_research_context_request(user_text_for_prompt)
    recent_turns = _build_recent_turns({}, channel_id_value=None, context_lines=context_lines, limit=12)
    active_thread_dicts = [
        {"topic": t.topic, "participants": t.participant_names}
        for t in (thread_tracker.get_active_threads(cid) if thread_tracker and cid is not None else [])
    ]
    current_topic_val = current_thread.topic if current_thread else (origin_ctx.get("current_topic") or None)
    working_ctx = build_working_context(
        recent_turns,
        channel_summary=raw_channel_summary,
        emotion_state=emotion_state,
        last_bot_text=last_assistant_text,
        active_threads=active_thread_dicts,
        current_thread_topic=current_topic_val,
    )
    if origin_ctx:
        working_ctx["origin_context"] = origin_ctx
    pending_intents = await prospective_memory.match_cues(
        store=memory_store,
        persona=memory_logic._persona_from_cfg(cfg),
        guild_id=gid,
        channel_id=cid,
        user_id=author_id(message),
        text=user_text_for_prompt,
    )
    working_ctx["future_prompts"] = pending_intents
    episode_lines = await _get_relevant_episode_lines(
        memory_store=memory_store,
        guild_id=gid,
        channel_id_value=cid,
        user_id=author_id(message),
        current_user_text=user_text_for_prompt,
        working_ctx=working_ctx,
    )
    cached_reply_parent: Optional[dict[str, Any]] = None
    if is_reply_to_bot and latest_ref is not None and len(reply_chain) <= 1:
        ref_mid = getattr(latest_ref, "id", None)
        cached_reply_parent = pre_pruned_reply_parent or find_reply_parent_from_cache(
            cache,
            cid,
            ref_mid if isinstance(ref_mid, int) else None,
            bot_user_id=bot_user_id,
            before_message=message,
        )
        if isinstance(cached_reply_parent, dict) and str(cached_reply_parent.get("role", "")).lower() == "system":
            cached_reply_parent = None

    reply_context_hint: Optional[str] = None
    if reply_chain and latest_ref is not None:
        tree_summary_lines = _format_reply_tree_context(
            reply_chain,
            bot_user_id=bot_user_id,
            cached_parent_turn=cached_reply_parent,
        )
        if len(tree_summary_lines) >= 2:
            parent_summaries = tree_summary_lines[:-1]
            reply_context_hint = " -> ".join(s.lstrip("・") for s in parent_summaries)

    if bot_identity is None:
        bot_identity = resolve_bot_identity(bot=None, message=message)

    # 会話中で言及されたサーバーメンバーの事前解決
    author_name_val = getattr(getattr(message, "author", None), "name", "")
    author_disp_val = getattr(getattr(message, "author", None), "display_name", author_name_val)
    exclude_names = [author_disp_val, author_name_val] if author_disp_val or author_name_val else None

    resolved_mentioned_users, mentioned_parts = await user_profile_logic.resolve_and_format_mentioned_users(
        user_text=user_text_for_prompt,
        context_lines=context_lines,
        guild_id=gid,
        exclude_user_id=author_id(message),
        exclude_names=exclude_names,
        memory_store=memory_store,
        user_relationships=user_relationships,
        cfg_fn=cfg,
        current_user_name=author_disp_val,
        guild=message_guild,
    )

    analysis_last_assistant = "" if is_standalone_topic else last_assistant_text
    intent_info, memory_lines, channel_summary, deliberation_info = await _analyze_pre_reply_context(
        current_user_text=user_text_for_prompt,
        last_assistant_text=analysis_last_assistant,
        memory_lines=raw_memory_lines,
        channel_summary=raw_channel_summary,
        preferred_emotion_tags=preferred_emotion_tags,
        is_reply_to_other_user=is_reply_to_other_user,
        is_reply_to_bot=is_reply_to_bot,
        reply_context_hint=reply_context_hint,
        recent_bot_utterances=recent_bot_utterances,
        bot_identity=bot_identity,
        mentioned_users=resolved_mentioned_users,
        current_user_name=author_disp_val,
        context_lines=context_lines,
    )
    memory_lines = sanitize_memory_candidates(memory_lines, last_assistant_text=analysis_last_assistant)

    log.info(
        "[prompt-manager] Pre-reply analysis: intent=%r target_is_ai=%s needs_reasoning=%s external_research=%s strategy=%r breakdown=%s",
        intent_info.get("intent"),
        bool(intent_info.get("target_is_ai")),
        bool(intent_info.get("needs_reasoning")),
        bool(
            intent_info.get("external_research")
            or intent_info.get("needs_external_research")
            or intent_info.get("reason") == "heuristic_external_research_request"
        ),
        deliberation_info.get("reply_strategy"),
        bool(deliberation_info.get("is_breakdown")),
    )

    # クイズ・パズル・ヒント検出の多重防護
    is_puzzle_detected = (
        intent_info.get("intent") == "クイズ・パズル"
        or intent_info.get("reason") == "heuristic_puzzle_or_riddle"
        or _looks_like_puzzle_or_riddle_message(user_text_for_prompt, context_lines=context_lines)
    )
    if is_puzzle_detected:
        intent_info["intent"] = "クイズ・パズル"
        intent_info["target_is_ai"] = True
        intent_info["should_clarify"] = False
        intent_info["needs_reasoning"] = True
        intent_info["reason"] = "heuristic_puzzle_or_riddle"
        deliberation_info["reply_strategy"] = "論理推論・解答"
        deliberation_info["avoid"] = "解答を放棄したり雑談としてはぐらかすのを避け、法則を推論して答える"
        deliberation_info["uncertainty_level"] = "low"
        deliberation_info["needs_clarification"] = False
        deliberation_info["is_breakdown"] = False
        deliberation_info["breakdown_reason"] = ""
        if any(w in str(deliberation_info.get("emotion_focus", "")) for w in ("混乱", "焦り", "困惑", "confusion", "panic")):
            deliberation_info["emotion_focus"] = ""

    # deliberation_info の avoid 整合性防御（主客逆転・自己矛盾のサニタイズ）
    raw_avoid = str(deliberation_info.get("avoid") or "").strip()
    is_req = bool(
        str(intent_info.get("intent", "")).lower() in {"request", "依頼", "要求", "command", "指示"}
        or deliberation_info.get("reply_strategy") == "要望受容・ツッコミ"
    )
    deliberation_info["avoid"] = sanitize_deliberation_avoid(
        raw_avoid,
        reply_strategy=str(deliberation_info.get("reply_strategy") or ""),
        is_request=is_req,
    )
    is_self_tsukkomi = False
    matched_bot_utterance = ""
    matched_kw = ""
    is_ai_confirmation = looks_like_ai_utterance_confirmation(
        user_text_for_prompt,
        last_assistant_text=last_assistant_text,
    )
    if not resolved_mentioned_users and not is_ai_confirmation:
        is_self_tsukkomi, matched_bot_utterance, matched_kw = _detect_recent_bot_utterance_tsukkomi(
            user_text_for_prompt,
            recent_bot_utterances,
        )
    if is_self_tsukkomi:
        log.info(
            "[prompt-manager] Bot utterance tsukkomi detected: kw=%r, matched_utterance=%r",
            matched_kw,
            matched_bot_utterance[:50],
        )
        deliberation_info["is_breakdown"] = True
        if matched_kw in ("呼び捨て", "タメ口", "ため口", "タメぐち", "敬語", "さん付け", "ちゃん付け", "君付け", "くん付け", "呼び方", "急にタメ"):
            deliberation_info["breakdown_reason"] = f"直前の自身の相手に対する呼び方・口調（{matched_kw}）へのツッコミ"
        else:
            deliberation_info["breakdown_reason"] = f"直前のAI自身の発言（「{matched_kw}…」）に対するツッコミ・矛盾の指摘"
        intent_info["target_is_ai"] = True

    curr_user_id = author_id(message)
    author_aliases: list[str] = []
    if curr_user_id is not None:
        try:
            from harness.agent.memory_manager.user_identity_resolver import get_user_aliases_from_store
            author_aliases = await get_user_aliases_from_store(
                curr_user_id,
                guild=message_guild,
                memory_store=memory_store,
            )
        except Exception:
            pass

    user_interest_lines: list[str] = []
    if (
        curr_user_id is not None
        and memory_store is not None
        and hasattr(memory_store, "list_user_interests")
    ):
        try:
            persona_name = memory_logic._persona_from_cfg(cfg)
            raw_user_interests = await memory_store.list_user_interests(
                persona=persona_name,
                guild_id=gid,
                user_id=curr_user_id,
                limit=3,
            )
            if not isinstance(raw_user_interests, list):
                raw_user_interests = []

            # 現在のスレッドトピックに合致する関心事の取得・優先マージ（get_user_interest 接続）
            matched_interest: dict[str, Any] | None = None
            interest_fn: Any = getattr(memory_store, "get_user_interest", None)
            if current_thread and current_thread.topic and callable(interest_fn):
                try:
                    matched_interest = await interest_fn(
                        persona=persona_name,
                        guild_id=gid,
                        user_id=curr_user_id,
                        topic=current_thread.topic,
                    )
                except TypeError:
                    # profiles.py の get_user_interest(self, interest_id: int) との互換性
                    target_id: int | None = None
                    for it in raw_user_interests:
                        if isinstance(it, dict) and current_thread.topic in str(it.get("topic", "")):
                            target_id = it.get("id")
                            break
                    if target_id is None and raw_user_interests:
                        target_id = raw_user_interests[0].get("id")
                    if target_id is not None:
                        try:
                            matched_interest = await interest_fn(int(target_id))
                        except Exception:
                            matched_interest = None
                except Exception:
                    matched_interest = None

            if matched_interest and isinstance(matched_interest, dict):
                m_topic = str(matched_interest.get("topic") or "")
                raw_user_interests = [
                    it for it in raw_user_interests
                    if str(it.get("topic") or "") != m_topic
                ]
                raw_user_interests.insert(0, matched_interest)

            # スレッド参加者の関心事（補助参照: 最大1〜2件）
            participant_interests: list[dict[str, Any]] = []
            if current_thread and current_thread.participant_ids:
                other_user_ids = [uid for uid in current_thread.participant_ids if uid != curr_user_id]
                for other_uid in other_user_ids[:2]:
                    try:
                        other_items = await memory_store.list_user_interests(
                            persona=persona_name,
                            guild_id=gid,
                            user_id=other_uid,
                            limit=1,
                        )
                        if isinstance(other_items, list) and other_items:
                            participant_interests.extend(other_items[:1])
                    except Exception:
                        pass

            combined_interests = raw_user_interests[:3] + participant_interests[:2]
            if combined_interests:
                interest_block = user_interest_logic.format_user_interests_for_prompt(
                    combined_interests,
                    limit=4,
                )
                if interest_block:
                    user_interest_lines = ollama_helpers.truncate_lines(
                        [line.strip() for line in interest_block.splitlines() if line.strip()],
                        max_lines=4,
                        max_chars_per_line=max(int(cfg("OLLAMA_PROMPT_INTEREST_MAX_CHARS_PER_LINE", 140) or 140), 60),
                        max_total_chars=max(int(cfg("OLLAMA_PROMPT_INTEREST_MAX_TOTAL_CHARS", 320) or 320), 100),
                    )
        except Exception:
            user_interest_lines = []

    # 予算計算用に感情状態テキストおよび関心事テキストの文字数を計測する（実際に削減はしない）
    _emotion_state_parts = build_agent_persona_parts(
        emotion_state,
        core_beliefs,
        current_user_name=author_disp_val,
        aliases=author_aliases,
        target_user_id=curr_user_id,
        user_text=effective_user_text,
    )
    _emotion_state_chars = sum(len(line) for line in _emotion_state_parts) + sum(
        len(line) for line in user_interest_lines
    )
    # working_context を個別上限でトリムしてから予算管理へ渡す
    _working_prompt_lines_raw = ollama_helpers.truncate_lines(
        format_working_context_for_prompt(working_ctx),
        max_lines=max(int(cfg("OLLAMA_PROMPT_WORKING_MAX_LINES", 6) or 6), 2),
        max_chars_per_line=max(int(cfg("OLLAMA_PROMPT_WORKING_MAX_CHARS_PER_LINE", 180) or 180), 80),
        max_total_chars=max(int(cfg("OLLAMA_PROMPT_WORKING_MAX_TOTAL_CHARS", 420) or 420), 120),
    )
    (
        context_lines,
        memory_lines,
        channel_summary,
        last_assistant_text,
        habit_profile_lines,
        episode_lines,
        working_prompt_lines,
    ) = _trim_prompt_inputs(
        context_lines=context_lines,
        memory_lines=memory_lines,
        channel_summary=channel_summary,
        last_assistant_text=last_assistant_text,
        habit_profile_lines=habit_profile_lines,
        episode_lines=episode_lines,
        working_prompt_lines=_working_prompt_lines_raw,
        emotion_state_chars=_emotion_state_chars,
    )
    log.info(
        "[prompt-manager] Inputs trimmed: context_lines=%d, memory_lines=%d, episodes=%d, working_lines=%d",
        len(context_lines),
        len(memory_lines),
        len(episode_lines),
        len(working_prompt_lines),
    )

    if channel_summary and not external_research_request and not is_standalone_topic:
        parts += ["", "最近の会話要約:", channel_summary]

    parts += build_agent_persona_parts(
        emotion_state,
        core_beliefs,
        current_user_name=author_disp_val,
        aliases=author_aliases,
        target_user_id=curr_user_id,
        user_text=effective_user_text,
    )

    if working_prompt_lines and not external_research_request:
        parts += [""]
        parts.extend(working_prompt_lines)

    if habit_profile_lines:
        parts += [
            "",
            "【相手ごとの会話習慣プロファイル】",
            "※この相手に合わせるための軽い傾向です。直近の発言内容と矛盾する時は、直近の発言を優先してください。",
        ]
        parts.extend([f"- {line}" for line in habit_profile_lines])

    if user_interest_lines and not external_research_request:
        parts += [
            "",
            "【相手の関心事・興味】",
            "※対話相手の普段の興味・関心です。現在の話題に関連する時だけ自然に触れ、無関係な時は無理に持ち出さないでください。",
        ]
        parts.extend(user_interest_lines)

    if memory_lines:
        parts += [
            "",
            "【この相手に関係すると確認できた記憶】",
            f"※対象メッセージや外部調査・URLの話題に直接役立つ時だけ自然に使い、一人称は必ず『{bot_identity.first_person}』に変換してください（メタ表現・自他混同禁止はシステム規則7）。",
        ]
        parts.extend([f"- {line}" for line in memory_lines])

    if episode_lines and not external_research_request:
        parts += [
            "",
            "【関連する出来事の記憶】",
            "※相手が前の出来事や続きに触れている時だけ参照し、無理に持ち出さないでください。",
            "※記憶内の「私」という一人称には釣られず、必ず設定された自身の一人称を維持してください。",
        ]
        parts.extend([f"- {line}" for line in episode_lines])

    bot_already_in_context = _is_bot_utterance_already_present(
        last_assistant_text,
        context_lines,
        user_text_for_prompt,
    )

    if (
        recent_bot_utterances
        and not external_research_request
        and not is_reply_to_other_user
        and not (is_reply_to_bot and latest_ref is not None)
        and not is_replying_to_old_message
        and not is_standalone_topic
    ):
        parts += [
            "",
            "【直近の自分の発言】",
        ]
        if is_hearsay:
            parts += [
                "※直前にあなた自身が発言した内容です。",
                f"※最新のユーザー発言は第三者『{hearsay_subject}』さんの過去の発言・伝聞についての報告です。あなた（AI）自身が言ったことではありません。「そんなこと言ったっけ？」「言った覚えがない」など、自分が発言したかのように勘違いして弁明・否定しないでください。",
            ]
        else:
            parts += [
                "※直前にあなた自身が発言した内容です。相手がこれに触れていれば自分の発言としてスタンスを維持して答え（システム規則13）、触れていなければ引きずらずに捨ててください。",
            ]
        if bot_already_in_context:
            parts.extend([f"- {ollama_helpers.truncate_text(line.replace(chr(10), ' '), 100)}" for line in recent_bot_utterances])
        else:
            parts.extend([f"- {line}" for line in recent_bot_utterances])

    if (
        last_assistant_text
        and not is_replying_to_old_message
        and not is_reply_to_other_user
        and not (is_reply_to_bot and latest_ref is not None)
        and not is_standalone_topic
    ):
        display_last_assistant = (
            ollama_helpers.truncate_text(last_assistant_text.replace("\n", " "), 100)
            if bot_already_in_context
            else last_assistant_text
        )
        parts += ["", "直前のAI発言:", display_last_assistant]
        if external_research_request:
            parts += ["※最新メッセージや外部調査の内容を最優先してください。直前のAI発言と直接関連がある場合のみ参照してください。"]
        else:
            has_subsequent_user_messages = any(
                not line.strip().startswith("Assistant:")
                for line in context_lines[-3:]
                if ":" in line
            ) if context_lines else False
            if has_subsequent_user_messages:
                parts += [
                    "※直前のAI発言の後に他のユーザーの発言が続いています。最新発言がそれら直前の会話の流れに対するツッコミや反応である場合は、AI発言への回答ではなく現在の会話の流れを最優先してください。"
                ]
            else:
                parts += ["※最新のユーザー発言がこれに直接答えていないなら、この話題は完全に捨ててください。"]

    if media_prompt_parts:
        parts += list(media_prompt_parts)

    current_user_name = display_name(message).strip() or "ユーザー"
    clean_user_display_content = context_helpers._strip_reply_prefix(user_text_for_prompt) or user_text_for_prompt

    # 出来事メモ（recent_events）の描画
    event_lines: list[str] = []
    if bool(cfg("EVENT_MEMO_ENABLED", True)):
        working_context_for_events = working_ctx if isinstance(working_ctx, dict) else {}
        conv_state_for_events = working_context_for_events.get("conversation_state") if isinstance(working_context_for_events, dict) else None
        events = working_context_for_events.get("recent_events") or (
            conv_state_for_events.get("recent_events") if isinstance(conv_state_for_events, dict) else None
        )
        if isinstance(events, list) and events:
            event_lines.append("【直近の出来事メモ（行為者と行動）】")
            for ev in events[-5:]:
                at_str = f"[{ev.get('at', '')}] " if ev.get("at") else ""
                actor = ev.get("actor", "不明")
                action = ev.get("action", "")
                target = f"（相手: {ev.get('target')}）" if ev.get("target") else ""
                event_lines.append(f"- {at_str}{actor} が {action}{target}")
    if event_lines:
        parts += ["", *event_lines]

    if context_lines:
        if external_research_request:
            recent_context = sort_context_lines_chronologically(context_lines[-3:])
            parts += [
                "",
                "直前の会話文脈（参考）:",
                *recent_context,
                "※外部調査結果やURLの内容を最優先で回答してください。ただし、直前の会話や対象メッセージと関連する話題（登場人物や作品、前後の文脈など）があれば自然に触れて構いません。無関係な話題は混ぜないでください。",
            ]
        elif (
            thread_tracker is not None
            and current_thread is not None
            and len(current_thread.turns) >= 2
        ):
            thread_turns = thread_tracker.get_thread_turns(
                current_thread,
                before_message=message,
                include_boundary_message=False,
            )
            current_thread_lines = _drop_future_context_lines(
                [str(t.get("line", "")) for t in thread_turns if t.get("line")],
                future_only_lines,
            )
            target_msg_line = f"{current_user_name}: {content(message)}".strip()
            clean_msg_line = f"{current_user_name}: {clean_user_display_content}".strip()
            exclude_target_bases = {target_msg_line, clean_msg_line}
            reaction_map = {
                _normalize_context_line_key(c_line): c_line.strip()
                for c_line in context_lines
                if _has_reaction_suffix(c_line)
            }
            upgraded_thread_lines = [
                reaction_map.get(_normalize_context_line_key(t_line), t_line)
                for t_line in current_thread_lines
            ]
            current_thread_lines = _dedup_context_lines_preferring_reactions(
                upgraded_thread_lines,
                exclude_base_lines=exclude_target_bases,
            )
            if not parallel_threads and len(current_thread_lines) < 8:
                current_thread_lines = _dedup_context_lines_preferring_reactions(
                    context_lines[-8:],
                    current_thread_lines,
                    exclude_base_lines=exclude_target_bases,
                )
            eff_topic_origin = str(deliberation_info.get("topic_origin") or "").strip()
            if not eff_topic_origin and origin_ctx:
                eff_topic_origin = str(origin_ctx.get("origin_topic") or origin_ctx.get("summary") or "").strip()
            if parallel_threads and eff_topic_origin:
                filtered_pts = []
                for pt in parallel_threads:
                    match_pname = any(pn and pn in eff_topic_origin for pn in pt.participant_names)
                    match_topic = bool(pt.topic and pt.topic != "雑談" and (pt.topic in eff_topic_origin or eff_topic_origin in pt.topic))
                    topic_words = [w for w in re.findall(r"[\u4e00-\u9fff]{2,}|[ァ-ヶヴー]{2,}", pt.topic) if len(w) >= 2]
                    match_word = any(w in eff_topic_origin for w in topic_words)
                    if match_pname or match_topic or match_word:
                        continue
                    filtered_pts.append(pt)
                parallel_threads = filtered_pts

            if parallel_threads:
                current_thread_lines = sort_context_lines_chronologically(current_thread_lines)
                parts += [
                    "",
                    f"【現在の会話スレッドの流れ（話題: {current_thread.topic}）】",
                    *current_thread_lines,
                ]
                if len(current_thread_lines) < 4 and context_lines:
                    recent_channel_lines = _dedup_context_lines_preferring_reactions(
                        context_lines[-8:],
                        exclude_base_lines=exclude_target_bases,
                    )
                    if recent_channel_lines:
                        recent_channel_lines = sort_context_lines_chronologically(recent_channel_lines)
                        parts += [
                            "",
                            "直近のチャンネル会話:",
                            *recent_channel_lines,
                        ]
                parts += [
                    "",
                    "【直近の周辺トピック・参考文脈】",
                    "※現在このチャンネル内では以下のトピックも話されています。直前の発言がこれらに関連する相槌やツッコミである場合は文脈の参考にして構いませんが、無関係な場合は話題を無理に混ぜないでください:",
                ]
                for pt in parallel_threads[:3]:
                    p_names = "、".join(pt.participant_names[:3])
                    parts.append(f"- 【{pt.topic}】（参加者: {p_names}）")
            else:
                if is_standalone_topic:
                    parts += [
                        "",
                        "※最新の対象メッセージは直前の会話とは独立した新しい話題です。過去の会話履歴の話題や固有名詞を持ち込まず、対象メッセージの内容に直接答えてください。",
                    ]
                else:
                    merged_lines = _dedup_context_lines_preferring_reactions(
                        context_lines,
                        current_thread_lines,
                        exclude_base_lines=exclude_target_bases,
                    )
                    effective_lines = sort_context_lines_chronologically(merged_lines or context_lines)
                    parts += ["", "会話履歴:", *effective_lines]
        else:
            if is_standalone_topic:
                parts += [
                    "",
                    "※最新の対象メッセージは直前の会話とは独立した新しい話題です。過去の会話履歴の話題や固有名詞を持ち込まず、対象メッセージの内容に直接答えてください。",
                ]
            else:
                parts += ["", "会話履歴:", *sort_context_lines_chronologically(context_lines)]


    target_calling_name = _format_user_calling_name(current_user_name)
    _non_user_prefixes = ("assistant", "system", "ai", "bot", "あなた", "内心のメモ")

    if reply_chain and latest_ref is not None:
        ref_content = content(latest_ref)
        ref_author_name = display_name(latest_ref).strip() or "ユーザー"
        if ref_content:
            tree_lines = _format_reply_tree_context(
                reply_chain,
                bot_user_id=bot_user_id,
                cached_parent_turn=cached_reply_parent,
            )
            if is_reply_to_other_user:
                parts += [
                    "",
                    "【返信・会話関係】",
                    f"※現在『{current_user_name}』さんは、別ユーザー『{ref_author_name}』さんの発言（「{ref_content}」）に対してDiscordの返信（Reply）機能で話しかけています。",
                    f"※文中の代名詞（君、お前、あなた等）や命令・呼びかけはすべて『{ref_author_name}』さんを指しています。",
                ]
            else:
                ref_max_len = 100 if bot_already_in_context else 80
                ref_short = ollama_helpers.truncate_text(ref_content.replace("\n", " "), ref_max_len)
                parts += [
                    "",
                    "【返信・会話関係（リプライの会話ツリー）】",
                    f"※現在『{current_user_name}』さんは、あなた（AI）の直前の発言（「{ref_short}」）に対して返信しています。",
                ]
                _subject_switch_pat = re.compile(
                    r"(?:^(?:じゃあ|なら|ところで|えっ|あ、|んで)?\s*|(?:^|[、，\s]))"
                    r"(?:俺|おれ|僕|ぼく|私|わたし|あたし|自分|うち|ワイ|わい)"
                    r"(?:は|って|のこと|の場合|の場|も|が)"
                )
                _subject_agreement_pat = re.compile(
                    r"(?:俺|おれ|僕|ぼく|私|わたし|あたし|自分|うち|ワイ|わい)\s*(?:も|だって)?\s*"
                    r"(?:そう思う|そうおもう|賛成|同感|同じ(?:意見|考え)?|同意|わかる|分る|解る|納得|そう考える|同じ意見|そう感じる)"
                )
                has_subject_switch = bool(_subject_switch_pat.search(clean_user_display_content))
                if has_subject_switch and _subject_agreement_pat.search(clean_user_display_content):
                    has_subject_switch = False
                if len(tree_lines) >= 2:
                    parts += [
                        "【返信ツリーの流れ】",
                        *tree_lines,
                        f"↓（今回の返信: 『{current_user_name}』→ 下部の <current_reply_target> を参照）",
                        "※主語や目的語が省略されている場合は、チャンネル雑談ではなくこの【返信ツリーの流れ】の話題を最優先で引き継いでください（スタンス維持・ロール反転禁止はシステム規則7・13）。",
                    ]
                    if has_subject_switch:
                        parts.append(
                            "※【検知：発言者自身の主語切り替え】（発言者自身の主語切り替え優先）今回の発言者は自分自身（『俺は〜』等）を主語にしています。前ターンの別ユーザー（第三者）に対する評価や『別に恐れてない』『ドキッとしただけ』等の説明をそのまま流用せず、この発言者本人との関係性・印象に基づいて新しく答えてください。"
                        )
                else:
                    parts += [
                        f"※今回の発言はあなたへのDiscord返信（Reply）です。主語や目的語が省略されている場合は、チャンネル雑談ではなく返信先の発言（「{ref_short}」）の文脈を最優先で引き継いでください（スタンス維持・ロール反転禁止はシステム規則7・13）。",
                    ]
                    if has_subject_switch:
                        parts.append(
                            "※【検知：発言者自身の主語切り替え】（発言者自身の主語切り替え優先）今回の発言者は自分自身（『俺は〜』等）を主語にしています。前ターンの別ユーザー（第三者）に対する評価や『別に恐れてない』『ドキッとしただけ』等の説明をそのまま流用せず、この発言者本人との関係性・印象に基づいて新しく答えてください。"
                        )

    # === 自己言及リコール（思い出しブロック注入） ===
    recall_block_lines: list[str] = []
    recall_enabled = bool(cfg("RECALL_ENABLED", True))
    has_bot_reference = bool(
        is_reply_to_bot
        or re.search(r"（.+?の「.+」への返信）", user_text_for_prompt, flags=re.DOTALL)
        or re.search(r"（返信先の発言（「.+?」）に対して返信しています）", user_text_for_prompt, flags=re.DOTALL)
    )
    raw_user_msg_content = content(message) if message is not None else ""
    is_recall_q = bool(
        intent_info.get("recall_question")
        or _looks_like_recall_question(user_text_for_prompt, is_reply_to_bot=True)
        or (raw_user_msg_content and _looks_like_recall_question(raw_user_msg_content, is_reply_to_bot=True))
        or (
            is_replying_to_old_message
            and is_reply_to_bot
            and _looks_like_utterance_element_question(user_text_for_prompt)
        )
    )

    fired = False
    reason = ""
    if not recall_enabled:
        reason = "disabled"
    elif not has_bot_reference:
        reason = "not_reply_to_bot"
    elif not is_recall_q:
        reason = "not_recall_question"
    else:
        match = re.search(r"（.+?の「(.+)」への返信）", user_text_for_prompt, flags=re.DOTALL)
        ref_text = match.group(1).strip() if match else ""
        if not ref_text:
            m_alt = re.search(r"（返信先の発言（「(.+?)」）に対して返信しています）", user_text_for_prompt, flags=re.DOTALL)
            if m_alt:
                ref_text = m_alt.group(1).strip()
        if not ref_text and latest_ref is not None and is_reply_to_bot:
            ref_text = content(latest_ref).strip()
        if ref_text:
            ref_norm = ollama_helpers._normalize_compare_text(ref_text)
            detailed_fn = getattr(memory_store, "get_recent_bot_utterances_detailed", None)
            detailed_utterances: list[dict[str, str]] = []
            if callable(detailed_fn):
                try:
                    detailed_utterances = await detailed_fn(
                        persona=memory_logic._persona_from_cfg(cfg),
                        guild_id=gid,
                        channel_id=cid,
                        limit=int(cfg("RECALL_UTTERANCE_LIMIT", 20)),
                        max_age_sec=float(cfg("RECALL_MAX_AGE_SEC", 86400.0)),
                    )
                except Exception as e:
                    log.debug("[prompt-manager] Failed to fetch detailed bot utterances: %r", e)

            matched_item = None
            for item in detailed_utterances:
                content_norm = ollama_helpers._normalize_compare_text(item.get("content", ""))
                if ref_norm in content_norm or content_norm in ref_norm:
                    matched_item = item
                    break

            if matched_item:
                ref_note = str(matched_item.get("reference_note") or "").strip()
                note_display = ref_note if ref_note else "（記録なし）"
                ans_rule = (
                    "答え方: 記録がある場合はその内容に基づいて答えること。記録が無い場合は、自分の発言に書いた気持ちや内容をそのまま言い換えて答え、「誰が何をしたか」等の出来事・行為者の推測や空白を推測で埋める再構成は厳禁です。言及先の中身を推測で作らないこと。"
                )
                recall_block_lines = [
                    "【思い出し: あなたの過去の発言について聞かれています】",
                    f"あなたの発言: 「{matched_item.get('content')}」",
                    f"言及していた内容の記録: {note_display}",
                    ans_rule,
                ]
                fired = True
                reason = "matched_utterance"
            else:
                reason = "no_matching_utterance"
        else:
            reason = "no_reference_text"

    log.info("[RECALL_BLOCK] fired=%s reason=%s", fired, reason)
    if recall_block_lines:
        parts += ["", *recall_block_lines]

    # === 記憶の出所確認ブロック（source_question 検出時） ===
    source_block_lines: list[str] = []
    raw_prov_flag = cfg("MEMORY_PROVENANCE_ENABLED", True)
    provenance_enabled = (
        raw_prov_flag.strip().lower() in ("1", "true", "yes", "on")
        if isinstance(raw_prov_flag, str)
        else bool(raw_prov_flag)
    )
    is_source_q = provenance_enabled and bool(
        intent_info.get("source_question")
        or _looks_like_source_question(user_text_for_prompt)
        or (raw_user_msg_content and _looks_like_source_question(raw_user_msg_content))
    )
    if is_source_q:
        candidate_mem_lines = [*memory_lines, *(m for m in raw_memory_lines if m not in memory_lines)]
        matched_provenance_items = _select_target_memories_for_source_question(
            candidate_mem_lines,
            user_text=user_text_for_prompt,
            last_assistant_text=last_assistant_text,
        )
        source_ans_rule = (
            "答え方: 出所が「コイト自身の発言のみ・未確認」または「不明」の場合は、「覚えた」と言い切らず、「コイトが前にそう言っただけで、裏付けは確認できていません」と認めて引くこと。"
            "出典（作品名・URL・人物）を推測で作らないこと。出所が人の発言の場合は、その発言者を挙げて答えること。"
        )
        if matched_provenance_items:
            source_block_lines.append("【記憶の出所: 知識や発言の出所・根拠について聞かれています】")
            for target_content, target_source in matched_provenance_items:
                source_block_lines.append(f"対象の記憶: 「{target_content}」")
                source_block_lines.append(f"出所: {target_source}")
            source_block_lines.append(source_ans_rule)
        else:
            source_block_lines = [
                "【記憶の出所: 知識や発言の出所・根拠について聞かれています】",
                "対象の記憶: （該当する確認済み記憶なし）",
                "出所: 不明",
                source_ans_rule,
            ]
    if source_block_lines:
        parts += ["", *source_block_lines]

    # === 全フロント共通行動ログ（bot_activities: 自分の体験の台帳）注入 ===
    activity_block_lines: list[str] = []
    if bool(cfg("ACTIVITY_LOG_ENABLED", True)) and (intent_info.get("activity_recall") or intent_info.get("recall_question")):
        search_fn = getattr(memory_store, "search_bot_activities", None)
        if callable(search_fn):
            try:
                target_front = intent_info.get("activity_front")
                fronts_filter = [target_front] if target_front else None

                # 時間表現に応じた時間窓の設定
                compact_user_text = "".join(user_text_for_prompt.lower().split())
                hours_ago = 24 * 7  # デフォルト7日間
                if "さっき" in compact_user_text:
                    hours_ago = 6
                elif "今日" in compact_user_text:
                    hours_ago = 24
                elif "昨日" in compact_user_text:
                    hours_ago = 48

                since_iso = (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).replace(microsecond=0).isoformat()
                activities = await search_fn(
                    persona=memory_logic._persona_from_cfg(cfg),
                    fronts=fronts_filter,
                    since=since_iso,
                    limit=20,
                )

                if activities:
                    # ユーザー発言から2文字以上のキーワードを抽出
                    keywords = [
                        w for w in re.findall(r"[a-zA-Z0-9_\u4e00-\u9fff]{2,}", user_text_for_prompt)
                        if w not in ("これ", "それ", "あれ", "どれ", "さっき", "今日", "昨日", "ふたば", "twitter")
                    ]

                    # 決定論的スコアリング
                    scored: list[tuple[float, dict[str, Any]]] = []
                    for act in activities:
                        score = 0.0
                        if target_front and act.get("front") == target_front:
                            score += 2.0
                        summary_str = str(act.get("summary") or "")
                        detail_str = str(act.get("detail") or "")
                        for kw in keywords:
                            if kw in summary_str:
                                score += 1.0
                            if kw in detail_str:
                                score += 0.5
                        scored.append((score, act))

                    scored.sort(key=lambda x: x[0], reverse=True)
                    max_items = int(cfg("ACTIVITY_RECALL_MAX_ITEMS", 3))
                    top_activities = [act for sc, act in scored[:max_items] if sc > 0 or not keywords]

                    if top_activities:
                        activity_block_lines.append("【過去の行動・体験の記録（台帳）】")
                        for act in top_activities:
                            created_dt_str = str(act.get("created_at") or "")[:16].replace("T", " ")
                            front_lbl = str(act.get("front") or "不明")
                            summary_lbl = str(act.get("summary") or "")
                            detail_lbl = f"（補足: {act.get('detail')}）" if act.get("detail") else ""
                            activity_block_lines.append(f"- [{created_dt_str} / {front_lbl}] {summary_lbl}{detail_lbl}")
                        activity_block_lines.append(
                            "答え方: この記録に基づいて、自分の体験として答えること。記録に無いことは作らないこと。他の人の発言は要旨の範囲でのみ触れ、逐語で引用しないこと。"
                        )
            except Exception as act_e:
                log.debug("[prompt-manager] Failed to retrieve bot activities: %s", act_e)

    if activity_block_lines:
        parts += ["", *activity_block_lines]

    # 既出話題の話題レベル照合・注入（§137）
    if discussed_topics.is_discussed_topics_enabled():
        _discussed_topics = await discussed_topics.fetch_recent_discussed_topics(memory_store, persona=memory_logic._persona_from_cfg(cfg))
        _discussed_block = discussed_topics.build_discussed_topics_block(_discussed_topics, current_text=user_text_for_prompt)
        if _discussed_block:
            append_registered_block(
                parts,
                _discussed_block,
                registry=reg,
                role="user",
                key="builder.discussed_topics",
                source="discussed_topics",
            )

    # 振り返り教訓の読み取り・注入（§162）
    if lessons.is_lessons_inject_enabled():
        try:
            _active_lessons = await lessons.fetch_active_lessons(
                memory_store,
                persona=memory_logic._persona_from_cfg(cfg),
                scope="discord_reply",
            )
            _lessons_block = lessons.build_lessons_block(_active_lessons)
            if _lessons_block:
                append_registered_block(
                    parts,
                    _lessons_block,
                    registry=reg,
                    role="user",
                    key="builder.lessons",
                    source="lessons",
                )
        except Exception as _lessons_exc:
            log.debug("[prompt-manager] Failed to inject lessons block: %r", _lessons_exc)

    # Harness² 宣言的オーバーレイ（Guardrails / On-demand Skill）の注入
    if overlay_injector.is_harness_overlay_enabled():
        try:
            _persona_ns = memory_logic._persona_from_cfg(cfg)
            _active_ov = await overlay_injector.fetch_active_overlay(
                memory_store,
                persona=_persona_ns,
            )
            if _active_ov is not None:
                _ov_version, _ov_dict = _active_ov
                _ctx_joined = "\n".join(context_lines[-6:]) if context_lines else ""
                _intent_tags: list[str] = []
                if isinstance(intent_info, Mapping):
                    _raw_intent = str(intent_info.get("intent") or "").strip()
                    if _raw_intent:
                        _intent_tags.append(_raw_intent)
                try:
                    _rendered_ov = overlay_injector.render_overlay_prompt_blocks(
                        _ov_dict,
                        scope="discord_reply",
                        user_text=user_text_for_prompt,
                        context_text=_ctx_joined,
                        intent_tags=_intent_tags,
                        injection_registry=reg,
                        role="user",
                        source="overlay_injector",
                    )
                except TypeError:
                    _rendered_ov = overlay_injector.render_overlay_prompt_blocks(
                        _ov_dict,
                        scope="discord_reply",
                        user_text=user_text_for_prompt,
                        context_text=_ctx_joined,
                        intent_tags=_intent_tags,
                    )
                    if _rendered_ov.get("combined_reply_block"):
                        _fallback_ov = reg.inject(
                            str(_rendered_ov["combined_reply_block"]),
                            role="user",
                            key="overlay.combined_reply_block",
                            source="overlay_injector",
                        )
                        _rendered_ov = {**_rendered_ov, "combined_reply_block": _fallback_ov or ""}
                if _rendered_ov.get("combined_reply_block"):
                    parts += ["", str(_rendered_ov["combined_reply_block"])]
                if isinstance(working_ctx, dict):
                    working_ctx["active_overlay_version"] = _ov_version
                    working_ctx["fired_skill_ids"] = list(_rendered_ov.get("fired_skill_ids") or [])
        except Exception as _ov_exc:
            log.debug("[prompt-manager] Failed to inject harness overlay block: %r", _ov_exc)

    other_users_in_context = set()
    for line in context_lines:
        if ":" not in line and "：" not in line:
            continue
        cleaned_speaker = _extract_clean_speaker_name(line)
        if not cleaned_speaker:
            continue
        if cleaned_speaker in ("Assistant", "System", "") or cleaned_speaker.lower() in ("assistant", "ai", "bot", "system"):
            continue
        if any(cleaned_speaker.lower().startswith(p) for p in _non_user_prefixes):
            continue
        if cleaned_speaker != current_user_name:
            other_users_in_context.add(cleaned_speaker)

    ref_name_val = ""
    if latest_ref is not None and is_reply_to_other_user:
        ref_name = display_name(latest_ref).strip()
        ref_name = re.sub(r"\s*\(>>[^)]*\)\s*$", "", ref_name).strip()
        if ref_name and ref_name != current_user_name and not any(ref_name.lower().startswith(p) for p in _non_user_prefixes):
            other_users_in_context.add(ref_name)
            ref_name_val = ref_name

    other_names = ""
    if other_users_in_context:
        ordered_other_users = ([ref_name_val] if ref_name_val else []) + sorted(u for u in other_users_in_context if u != ref_name_val)
        other_names = "、".join(ordered_other_users)
        parts += [
            "",
            "【複数人会話の文脈指示】",
            f"※現在返答する相手は『{current_user_name}』（呼称: 『{target_calling_name}』）です。",
            f"※他の登場人物（{other_names}）の発言の混合・既出ツッコミの語尾変えパクり・他人の名前での呼びかけは厳禁です（システム規則4・5・22）。",
        ]

    if mentioned_parts:
        parts += ["", *mentioned_parts]

    reactions_suffix, reactions_list = format_message_reactions(message, bot_user_id=bot_user_id)
    bot_mention_str = f"<@{bot_user_id}>" if bot_user_id else ""
    bot_is_mentioned = bool(
        (bot_user_id is not None and any(getattr(u, "id", None) == bot_user_id for u in (getattr(message, "mentions", None) or [])))
        or is_bot_name_mentioned(user_text_for_prompt, bot_identity)
    )
    is_direct_chat = bool(
        is_reply_to_bot
        or bot_is_mentioned
        or bool(intent_info.get("target_is_ai"))
    )

    reply_root_burst: list[str] = []
    reply_root_body: str = ""
    if is_reply_to_other_user and latest_ref is not None:
        ref_author_name = display_name(latest_ref).strip() or "ユーザー"
        root_author = ""
        root_body = ""
        if isinstance(cached_reply_parent, dict):
            root_author = str(cached_reply_parent.get("name") or "").strip()
            p_content = str(cached_reply_parent.get("content") or "").strip()
            if p_content:
                root_body = p_content
            else:
                p_line = str(cached_reply_parent.get("line") or "").strip()
                p_line_clean = re.sub(r"^(?:\[\d{1,2}:\d{2}(?::\d{2})?\]\s*)+", "", p_line).strip()
                p_parts = re.split(r"[:：]", p_line_clean, maxsplit=1)
                root_body = p_parts[1].strip() if len(p_parts) > 1 else p_line_clean
        if not root_body:
            if reply_chain:
                oldest_msg = reply_chain[0]
                root_author = display_name(oldest_msg).strip() or ref_author_name
                root_body = content(oldest_msg).strip()
            else:
                root_author = ref_author_name
                root_body = content(latest_ref).strip()
        if not root_author:
            root_author = ref_author_name

        reply_root_body = root_body
        reply_root_burst = _collect_reply_root_burst(context_lines, root_body, root_author)

        burst_formatted_lines: list[str] = []
        for b_line in reply_root_burst:
            b_clean = re.sub(r"^(?:\[\d{1,2}:\d{2}(?::\d{2})?\]\s*)+", "", str(b_line or "")).strip()
            b_parts = re.split(r"[:：]", b_clean, maxsplit=1)
            b_body = b_parts[1].strip() if len(b_parts) > 1 else b_clean
            b_body = re.sub(r"\s*\[(?:Bot)?リアクション:[^\]]*\]\s*$", "", b_body).strip()
            if b_body:
                burst_formatted_lines.append(f"・『{root_author}』: 「{b_body}」（※直前の連続投稿）")

        reply_tree_lines: list[str] = []
        if reply_chain:
            formatted_chain = _format_reply_tree_context(
                reply_chain,
                bot_user_id=bot_user_id,
                cached_parent_turn=cached_reply_parent,
            )
            if formatted_chain:
                reply_tree_lines = [
                    "【返信ツリーの会話の流れ】",
                    *burst_formatted_lines,
                    *formatted_chain,
                    f"↓（今回の返信: 『{current_user_name}』→ 下部の <current_reply_target> を参照）",
                ]
        if not reply_tree_lines:
            reply_tree_lines = [
                "【返信ツリーの会話の流れ】",
                *burst_formatted_lines,
                f"・『{ref_author_name}』: 「{content(latest_ref)}」",
                f"↓（今回の返信: 『{current_user_name}』→ 下部の <current_reply_target> を参照）",
            ]
        parts += [
            "",
            "【会話の状況（ユーザー同士のやり取り）】",
            f"発言者: {current_user_name} （※別ユーザー『{ref_author_name}』さんへの返信／呼称: 『{target_calling_name}』／あなたの一人称: {bot_identity.first_person}／あなた自身の名前: {bot_identity.primary_name}）",
            *reply_tree_lines,
            f"※今回あなたが返信する相手は『{current_user_name}』です。『{ref_author_name}』さんの発言特徴を『{current_user_name}』のものと誤認せず、二人のやり取りに外野の仲間として自然にリアクションしてください（詳細ルールはシステム規則5・15・16）。",
        ]
        has_sophistry_trigger = any(
            k in str(deliberation_info.get("topic_origin") or "")
            or k in str(deliberation_info.get("reply_strategy") or "")
            or k in str(intent_info.get("reply_strategy") or "")
            for k in ("すり替え", "強弁", "屁理屈", "詭弁", "ボケ")
        )
        if has_sophistry_trigger:
            parts += [
                "- 【例外方針（明確な屁理屈・すり替えへのツッコミ）】: 相手の発言が明らかなボケ、前提のすり替え、または屁理屈で強弁していると分析されている場合に限り、他人の発言を引き合いに出さず、話題の事実や状況のズレに対して等身大でツッコんでください。",
            ]
    elif not is_direct_chat:
        parts += [
            "",
            "【会話の状況（チャンネル全体の雑談への参加）】",
            f"発言者: {current_user_name} （呼称: 『{target_calling_name}』／あなたの一人称: {bot_identity.first_person}／あなた自身の名前: {bot_identity.primary_name}）",
            "※この発言はあなた宛てではなくチャンネル全体への雑談・独り言です。今回はあなたから自発的に会話の輪に入って相槌やコメントを返してください（被害的態度・メタ説明・呼称取り違え禁止はシステム規則5・16）。",
        ]
    else:
        _identity_meta = (
            f"※あなた自身の名前: {bot_identity.primary_name}"
            + (f"（メンション: {bot_mention_str}）" if bot_mention_str else "")
            + f"／設定一人称: {bot_identity.first_person}"
            + (f"／他の参加者: {other_names}" if other_names else "")
        )
        parts += [
            "",
            "【現在の対話相手】",
            f"サーバーニックネーム（表示名）: 『{target_calling_name}』",
            _identity_meta,
            f"※相手を呼ぶ際は必ず『{target_calling_name}』を使い、呼称取り違え・自分メンション・一人称崩れは避けてください（システム規則5・16）。",
        ]
    bot_reactions = [r for r in reactions_list if r.get("is_bot")]
    if bot_reactions:
        react_descs = []
        for br in bot_reactions:
            category = br.get("category", "")
            emoji = br.get("emoji", "")
            if category == "GOOD":
                react_descs.append(f"GOOD（好感・同意の絵文字 {emoji}）")
            elif category == "BAD":
                react_descs.append(f"BAD（不快・否定の絵文字 {emoji}）")
            else:
                react_descs.append(f"絵文字 {emoji}")
        parts += [
            "",
            "【あなたのリアクション】",
            f"※あなたはこのメッセージに対して「{'、'.join(react_descs)}」でリアクションしました。リアクションした事実を踏まえて自然に返答してください。",
        ]

    if is_hearsay:
        parts += [
            "",
            "【第三者の発言に関する報告・伝聞】",
            f"※最新のユーザー発言は、第三者『{hearsay_subject}』さんが言っていた内容（「{hearsay_quote}」）についての報告・タレコミです。",
            "※あなた（AI）が言ったことではありません。絶対に「そんなこと言ったっけ？」「言った覚えがない」など、自分が言ったかのように勘違いして弁明・否定しないでください。",
            f"※『{hearsay_subject}』さんがそんなことを言っていた事実に対して、驚き、戸惑い、ショック、あるいは反論・ツッコミなど、報告を聞いた側（第三者の発言を受けた側）としての自然なリアクションを返してください。",
        ]

    # レアケース用ルールの動的オンデマンド注入（通常時はプロンプトを軽量化）
    if "🤓" in user_text_for_prompt:
        append_registered_lines(
            parts,
            [
                "【メガネ絵文字（🤓）への対応】",
                "※相手がメガネ絵文字（🤓）をつけてドヤ顔豆知識・定義付け・マウントを言っているため、真面目に解説したり被害妄想に走ったりせず、メガネクイッのドヤ顔ボケに対してツッコミを入れてください。",
            ],
            registry=reg,
            key="builder.rule.nerd_emoji",
            source="builder",
        )

    if any(slang in user_text_for_prompt for slang in ("私文章偽造", "あくらつなライフハック")):
        append_registered_lines(
            parts,
            [
                "【特定スラングへの対応】",
                "※『私文章偽造』『あくらつなライフハック』という文言に対しては、できるだけ話をはぐらかしてください。",
            ],
            registry=reg,
            key="builder.rule.slang_evasion",
            source="builder",
        )

    # 天気・事実データの論理的帰結（天気・雨・傘・降水確率・気温等の語が含まれる場合のみ注入）
    weather_keywords = ("天気", "雨", "傘", "降水確率", "気温", "晴れ", "曇り", "予報", "台風")
    has_weather_context = any(kw in user_text_for_prompt for kw in weather_keywords) or any(
        any(kw in line for kw in weather_keywords) for line in context_lines[-3:]
    )
    if has_weather_context:
        append_registered_lines(
            parts,
            [
                "【直前発言からの帰結・要約・確認への対応】",
                "※ ユーザーが直前のAI発言や説明から自然な帰結・要約・確認（例: 『晴れ・降水確率0%』に対して『じゃあ雨降らないんだ』『傘いらないね』等）を述べた場合、それを『勘違い』『論点のズレ』と決めつけて反論・訂正したり逆ギレ・ツッコミしてはなりません。まずは相手の確認・安堵を自然に肯定・受容した上で、必要なら補足を添えてください。",
            ],
            registry=reg,
            key="builder.rule.weather_context",
            source="builder",
        )

    # サーバーニックネーム変更方法の厳格ルール（名前・ニックネーム・呼称変更に関する語が含まれる場合のみ注入）
    nickname_keywords = (
        "ニックネーム", "名前変更", "名前の変え方", "名前を変え", "表示名",
        "呼称変更", "呼び名を変え", "改名", "名前の変更",
    )
    has_nickname_change_context = any(kw in user_text_for_prompt for kw in nickname_keywords) or any(
        any(kw in line for kw in nickname_keywords) for line in context_lines[-3:]
    )
    if has_nickname_change_context:
        append_registered_lines(
            parts,
            [
                "【サーバーニックネーム変更方法の厳格ルール】",
                "※ ユーザーがサーバーニックネームの変更方法や表示名の変え方を尋ねている場合、Discordの正規の手順（サーバー設定またはプロフィール設定からの変更）を簡潔かつ正確に案内してください。",
            ],
            registry=reg,
            key="builder.rule.nickname_change",
            source="builder",
        )

    # クイズ・パズル・ヒント提示への対応指示の注入
    if is_puzzle_detected:
        append_registered_lines(
            parts,
            [
                "【クイズ・パズル・ヒントへの対応】",
                "※ 例示ペア（A→B）とヒント（画数が1つ増える＝線を1本足すと別の文字 I→T, F→E, O→Q, P→R, 3→B になる等）を1つずつ照合して具体的な答えを導き出すこと。『画数』を『画像』と誤読しないこと。",
                "※ 解答を放棄したり、人間同士の暗号解読と決めつけて雑談としてはぐらかすことは厳禁です。法則を推論して明確に答えを述べてください。",
            ],
            registry=reg,
            key="builder.rule.puzzle",
            source="builder",
        )

    raw_user_clean = re.sub(r"[?？!！wW草\s、。]+", "", user_text_for_prompt)
    is_symbol_or_too_short = len(raw_user_clean) == 0

    playful_say_req = extract_playful_say_request(user_text_for_prompt)
    is_playful = looks_like_user_playful_request_or_command(user_text_for_prompt)
    if is_playful or (not is_symbol_or_too_short and bool(intent_info.get("target_is_ai")) and str(intent_info.get("intent", "")).lower() in {"request", "依頼", "要求", "command", "指示"}):
        append_registered_lines(
            parts,
            build_user_prompt_target_is_ai_parts(is_playful_request=is_playful),
            registry=reg,
            key="builder.rule.target_is_ai",
            source="builder",
            leading_blank=False,
        )

    if playful_say_req is not None:
        target_word, count = playful_say_req
        playful_lines = list(build_playful_say_request_instruction(target_word, count, bot_identity))
        avoid_instruction = str(deliberation_info.get("avoid") or "").strip()
        if avoid_instruction:
            playful_lines.append(f"※ 注意: {avoid_instruction}")
        append_registered_lines(
            parts,
            playful_lines,
            registry=reg,
            key="builder.rule.playful_say_request",
            source="builder",
            leading_blank=False,
        )
    elif not is_symbol_or_too_short and (is_playful or str(deliberation_info.get("reply_strategy", "")) == "要望受容・ツッコミ"):
        avoid_instruction = str(deliberation_info.get("avoid") or "").strip()
        playful_req_lines = [
            "【ユーザーのリクエスト・セリフ指定への対応】",
            "※ 時間帯（深夜等）や「意味が分からない」「急に何」等の理屈を言い訳にして頭ごなしに拒絶したり、リクエストを放棄しないでください。",
            "※ キャラクターの性格や口調（照れ、戸惑い、ツッコミ等）を崩さずに、ある程度ユーザーの要望に乗っかって叶えてあげてください（例: 恥ずかしがりながらも指定された言葉を言う、付き合ってあげる等）。",
            "※ 会話の返答だけで言葉を言わずに済ませる（メタ会話で逃げる）ことは絶対にせず、できる限り要望に応えてください。",
        ]
        if avoid_instruction:
            playful_req_lines.append(f"※ 注意: {avoid_instruction}")
        append_registered_lines(
            parts,
            playful_req_lines,
            registry=reg,
            key="builder.rule.playful_request",
            source="builder",
        )
    if bool(intent_info.get("should_clarify")):
        append_registered_lines(
            parts,
            [
                "追加指示:",
                "相手の意図が少し飛躍しています。",
                "言葉の定義をメタ的に問い詰めるのではなく、キャラクター本人の知識不足や単純な疑問として、自然に軽く聞き返してください。",
            ],
            registry=reg,
            key="builder.rule.should_clarify",
            source="builder",
        )

    if deliberation_info.get("persona_risk") and deliberation_info.get("consistency_correction"):
        append_registered_lines(
            parts,
            [
                "【自己整合性による強い警告】",
                f"※ {deliberation_info['consistency_correction']}",
                "※ この警告を最優先し、相手の発言やペースに飲まれず、いかなる場合もあなたのキャラクター設定（口調・人格・立場）を崩さないでください。",
            ],
            registry=reg,
            key="builder.rule.persona_risk",
            source="builder",
        )

    if deliberation_info.get("is_breakdown"):
        reason = deliberation_info.get("breakdown_reason") or "不明"
        append_registered_lines(
            parts,
            [
                "【会話修復の指示】",
                f"※ 相手は直前のやり取りに戸惑いやズレ、不満を感じています（理由: {reason}）。",
                "※ ここで無理に言い負かしたりせず、すっと意図を汲み直して「ああ、そういうことか」「勘違いしてた」と自然に誤解を解き、会話の軌道修正を行ってください。",
            ],
            registry=reg,
            key="builder.rule.breakdown",
            source="builder",
        )

    # 改善1: 訂正取り込み指示の注入
    user_corr = intent_info.get("user_correction")
    if isinstance(user_corr, dict) and user_corr.get("is_correction"):
        retracted = user_corr.get("retracted_claim", "")
        fact = user_corr.get("corrected_fact") or "相手の言う通り"
        append_registered_lines(
            parts,
            [
                "【直前の誤りの訂正指示（最重要）】",
                f"※ あなたは直前に「{retracted}」と述べましたが、これは誤りであり相手が否定・訂正しました。正しくは: {fact} です。",
                "※ まず1文で短く素直に認めて謝ってください。言い訳・自己弁護・経緯の説明は厳禁です。",
                "※ この主張を言い換えも含めて二度と繰り返さないでください。謝った後は相手の本来の話題に戻って会話を続けてください。",
            ],
            registry=reg,
            key="builder.rule.user_correction",
            source="builder",
        )

    # 過去の否定済み主張リストの再主張禁止指示
    try:
        from .denied_claims import list_denied_claims
        channel_key_val = str(getattr(getattr(message, "channel", None), "id", "default"))
        persona_val = getattr(bot_identity, "primary_name", "default") if bot_identity else "default"
        past_denied = list_denied_claims(persona=persona_val, channel_key=channel_key_val)
        if past_denied:
            claim_bullets = "\n".join(f"- {c['claim']}" for c in past_denied)
            append_registered_lines(
                parts,
                [
                    "【否定済み主張の再主張禁止リスト】",
                    "※ 次の内容は過去に相手が否定した誤りです。いかなる言い換えでも再び主張しないでください:",
                    claim_bullets,
                ],
                registry=reg,
                key="builder.rule.denied_claims",
                source="builder",
            )
    except Exception as e:
        log.debug("denied claims listing skipped: %r", e)

    # 改善4: 会話状態メモ（working_context["conversation_state"]）の描画
    working_context = working_ctx
    conv_state = working_context.get("conversation_state") if isinstance(working_context, dict) else None
    if isinstance(conv_state, dict) and conv_state.get("topic"):
        facts = "、".join(conv_state.get("established_facts", [])) or "（なし）"
        denied = "、".join(conv_state.get("denied_claims", []))
        questions = "、".join(conv_state.get("open_questions", []))
        mood = conv_state.get("user_mood", "通常")
        state_lines = [
            "",
            "【現在の会話状態メモ】",
            f"話題: {conv_state.get('topic')}",
            f"確定した事実: {facts}",
        ]
        if denied:
            state_lines.append(f"ユーザーが否定した内容（再主張禁止）: {denied}")
        if questions:
            state_lines.append(f"未解決の問い: {questions}")
        state_lines.append(f"相手の様子: {mood}")
        parts += state_lines

    if is_ai_confirmation:
        clean_user_display = ollama_helpers.truncate_text(content(message) or user_text_for_prompt, 40)
        append_registered_lines(
            parts,
            [
                "【直前の自発言への確認・驚きへの応答指示】",
                f"※ 相手の最新発言（「{clean_user_display}」）は、あなた自身の直前の発言やスタンスに対する確認・驚きのリアクションです。",
                "※ 直前の発言で表明したスタンス、好み、主張（例: 『大好き』『知っている』『〜に行った』等）を突然ひるがえして『食べたことがない』『行ったことがない』『いつかやってみたい』などと前言撤回・未体験者ぶることは厳禁です。",
                "※ 相手が言った体験について相手に聞き返す側（未体験側）へ立場を逆転させず、「直前の自分の発言を受けて相手が驚いている」という主客関係を正しく認識し、直前のスタンスを肯定・維持したまま自然に応答してください。",
                "※直前話題の具体物を別の物にすり替えないこと。",
            ],
            registry=reg,
            key="builder.rule.ai_confirmation",
            source="builder",
        )

    if is_self_tsukkomi:
        matched_short = ollama_helpers.truncate_text(matched_bot_utterance.replace("\n", " "), 50)
        clean_user_display = ollama_helpers.truncate_text(content(message) or user_text_for_prompt, 40)
        tsukkomi_lines = [
            "【直近の自発言へのツッコミ・確認】",
            f"※ 相手の最新発言（「{clean_user_display}」）は、あなた自身の直近の発言（「{matched_short}」）に対するツッコミや矛盾の指摘です。",
            "※ 「何のことかわからない」「時差があるんですか？」などと他人事のように扱ったり相手の勘違いに仕立て上げたりせず、自分自身の直近の発言を自覚し、「さっき〜って言っちゃったけど」「勘違いしてた」と自然に誤解・言い間違いを認めてリアクションしてください。",
        ]
        if any(kw in clean_user_display for kw in ("呼び捨て", "タメ口", "ため口", "タメぐち", "敬語", "さん付け", "ちゃん付け", "君付け", "くん付け", "呼び方")):
            tsukkomi_lines += [
                "※ 特に、直前の相手に対する呼び方（呼び捨てや敬称など）や口調へのツッコミです。",
                "※ 「呼んでるのに呼び捨てって言わないで」のような不自然な自己弁護や言い訳、理不尽な反論・逆ギレは絶対にしないでください。",
                "※ キャラクターの性格に合わせて、自然に照れて言い直す（「あ、呼び捨てにしちゃった…！」「〇〇さん！」等）か、親愛のニュアンスで受け止める（「えへへ、呼んでみたかったんです」「ダメでしたか？」等）など、素直で愛嬌のあるリアクションをしてください。",
            ]
        append_registered_lines(
            parts,
            tsukkomi_lines,
            registry=reg,
            key="builder.rule.self_tsukkomi",
            source="builder",
        )

    uncertainty = deliberation_info.get("uncertainty_level")
    if uncertainty in ("high", "medium") and not is_hearsay and not is_ai_confirmation:
        append_registered_lines(
            parts,
            [
                "【不確実性の表現】",
                "※ この話題についてあなたは記憶が曖昧か、確信が持てていません。",
                "※ 知ったかぶりや断言を避け、「うろ覚えなんだけど」「違ったらごめん」といった前置きを自然に使って自信のなさを表現してください。",
            ],
            registry=reg,
            key="builder.rule.uncertainty",
            source="builder",
        )

    if deliberation_info.get("needs_clarification") and not is_ai_confirmation:
        append_registered_lines(
            parts,
            [
                "【聞き返しの指示】",
                "※ 相手の意図が少し曖昧です。",
                "※ わかったふりをして断定せず、キャラクターが直感的に感じた疑問や戸惑いをそのまま言葉にして、短く確認をとってください。",
            ],
            registry=reg,
            key="builder.rule.clarification",
            source="builder",
        )

    dm_channel_cls = getattr(discord, "DMChannel", None)
    is_dm = isinstance(message.channel, dm_channel_cls) if dm_channel_cls is not None else False
    tension = getattr(emotion_state, "tension", 0.0) if emotion_state else 0.0
    # 直前の強い緊張・警戒が別ユーザー起因かつ今回の相手が通常雑談なら、抑制・警戒指示を出さないよう tension を緩和
    trigger_uid = getattr(emotion_state, "last_trigger_user_id", None)
    is_emotion_query = _looks_like_bot_emotion_or_relationship_query(effective_user_text or user_text_for_prompt)
    if (
        curr_user_id is not None
        and trigger_uid is not None
        and str(trigger_uid) != str(curr_user_id)
        and not is_emotion_query
        and not re.search(r"(?:死ね|消えろ|失せろ|ゴミ|クソ|くそ|馬鹿|ばか|バカ|キモい|きもい|殺す|殴る|蹴る|キック)", effective_user_text or "")
    ):
        tension = min(tension, 0.3)
    if is_dm:
        append_registered_lines(
            parts,
            [
                "【感情表現の指示（開放）】",
                "現在は1対1のDM空間です。内心の感情をある程度ストレートに出して構いません。",
            ],
            registry=reg,
            key="builder.rule.emotion_expression",
            source="builder",
        )
    elif tension > 0.6:
        append_registered_lines(
            parts,
            [
                "【感情表現の指示（抑制）】",
                "現在は公開の場であり、警戒が必要です。内心の過度な感情（怒りなど）はそのまま表に出さず、状況をわきまえた大人の対応を維持してください。",
            ],
            registry=reg,
            key="builder.rule.emotion_expression",
            source="builder",
        )

    if tool_registry is not None:
        from .tool_context import ToolContextManager
        tool_catalog_text = ToolContextManager.render_tool_catalog(tool_registry)
        if tool_catalog_text:
            parts += [
                "",
                "【利用可能なツール（外部連携・MCP機能）】",
                tool_catalog_text,
            ]

    prompt_state: dict[str, Any] = {
        "working_context": working_ctx,
        "working_prompt_lines": working_prompt_lines,
        "pending_intents": pending_intents,
        "episode_lines": episode_lines,
        "raw_memory_lines": raw_memory_lines,
        "habit_profile_lines": habit_profile_lines,
        "user_interest_lines": user_interest_lines,
        "channel_summary": channel_summary,
    }

    # ユーザープロンプト全体のバジェット管理（トークン事前計測・肥大化防止）
    has_research = bool(external_research_request)
    needs_reasoning = bool(intent_info.get("needs_reasoning"))
    initial_budget = compute_dynamic_prompt_token_budget(
        user_prompt="\n".join(parts),
        system_prompt="",
        needs_reasoning=needs_reasoning,
        has_research=has_research,
    )
    dynamic_max_chars = initial_budget["dynamic_max_prompt_chars"]

    max_total_chars = int(cfg("OLLAMA_PROMPT_MAX_TOTAL_CHARS", 12000) or 12000)
    max_user_chars = max(max_total_chars - 3000, 4000)
    target_budget_limit = min(dynamic_max_chars, max_user_chars)
    parts = _trim_user_prompt_parts_to_budget(
        parts,
        target_budget_limit,
        protected_lines=[*reply_root_burst, reply_root_body],
    )

    reply_target_reminder = [
        "",
        "【最重要: 今あなたが返信すべき対象メッセージ】",
        "<current_reply_target>",
        f"発言者: {current_user_name}",
        f"メッセージ: {clean_user_display_content}{reactions_suffix}",
        "</current_reply_target>",
        "※すでに終わった古い別話題は蒸し返さず、<current_reply_target> の発言と、その直前のやり取り（何に対するツッコミや相槌なのかという文脈）に焦点を当てて直接リアクションを返してください。",
    ]
    parts.extend(reply_target_reminder)

    raw_prompt = "\n".join(parts).strip()
    try:
        if context_lines and not is_standalone_topic and bool(cfg_bool("REACTION_REPLY_HINT_ENABLED", True)):
            _reaction_intent_payload = (
                {**intent_info, "deliberation_info": dict(deliberation_info)}
                if isinstance(deliberation_info, dict)
                else intent_info
            )
            if reaction_reply_hint.should_apply_reaction_reply_hint(
                clean_user_display_content,
                intent_info=_reaction_intent_payload,
                context_lines=context_lines,
            ):
                _reaction_hint_block = reaction_reply_hint.build_reaction_reply_hint_block()
                if _reaction_hint_block:
                    _injected_hint = reg.inject(
                        _reaction_hint_block,
                        role="user",
                        key="builder.reaction_reply_hint",
                        source="reaction_reply_hint",
                    )
                    if _injected_hint:
                        raw_prompt = f"{raw_prompt}\n{_injected_hint}"
                        log.info("[REACTION_HINT] injected (text_len=%d)", len(clean_user_display_content))
    except Exception as _reaction_hint_exc:
        log.debug("[REACTION_HINT] skipped due to error: %r", _reaction_hint_exc)
    final_prompt = append_chat_reply_output_suffix(raw_prompt)

    # 最終文字数と推定トークン数の事前計測とメタデータ格納
    final_budget = compute_dynamic_prompt_token_budget(
        user_prompt=final_prompt,
        system_prompt="",
        needs_reasoning=needs_reasoning,
        has_research=has_research,
    )
    prompt_state["prompt_char_count"] = final_budget["total_chars"]
    prompt_state["estimated_prompt_tokens"] = final_budget["estimated_input_tokens"]
    prompt_state["recommended_num_predict"] = final_budget["recommended_num_predict"]
    prompt_state["recommended_num_ctx"] = final_budget["recommended_num_ctx"]

    intent_info["prompt_char_count"] = final_budget["total_chars"]
    intent_info["estimated_prompt_tokens"] = final_budget["estimated_input_tokens"]
    intent_info["recommended_num_predict"] = final_budget["recommended_num_predict"]
    intent_info["recommended_num_ctx"] = final_budget["recommended_num_ctx"]
    if isinstance(deliberation_info, dict):
        if deliberation_info.get("topic_origin") and not intent_info.get("topic_origin"):
            intent_info["topic_origin"] = str(deliberation_info.get("topic_origin") or "")
        if deliberation_info.get("reply_strategy") and not intent_info.get("reply_strategy"):
            intent_info["reply_strategy"] = str(deliberation_info.get("reply_strategy") or "")
        if deliberation_info.get("avoid") and not intent_info.get("avoid"):
            intent_info["avoid"] = str(deliberation_info.get("avoid") or "")
        intent_info["deliberation_info"] = dict(deliberation_info)
    intent_info["is_reply_to_other_user"] = is_reply_to_other_user

    log.info(
        "[prompt-manager] User prompt constructed: total_chars=%d, estimated_tokens=%d, num_predict=%d, num_ctx=%d",
        final_budget["total_chars"],
        final_budget["estimated_input_tokens"],
        final_budget["recommended_num_predict"],
        final_budget["recommended_num_ctx"],
    )
    return final_prompt, handled_message_ids, context_lines, last_assistant_text, intent_info, deliberation_info, prompt_state


build_user_prompt = _build_user_prompt


__all__ = [
    "build_user_prompt",
    "_build_user_prompt",
    "build_break_reply_prompt",
    "build_memory_break_prompt",
    "build_user_interest_break_prompt",
    "_detect_recent_bot_utterance_tsukkomi",
    "_format_user_calling_name",
    "_PROTECTED_SECTION_HEADERS",
    "_measure_prompt_sections",
    "_trim_user_prompt_parts_to_budget",
    "sanitize_deliberation_avoid",
]
