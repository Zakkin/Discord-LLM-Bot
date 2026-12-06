from __future__ import annotations

import difflib
import logging
import re
from typing import Any

from ollama_bot.common.config_helpers import cfg, cfg_bool
from ollama_bot.common.emotion_helpers import format_emotion_tags_ja
from ollama_bot.common import ollama_helpers
from ollama_bot.common.bot_identity import BotIdentity, is_bot_name_mentioned, resolve_bot_identity
from .analysis_prompts import (
    PRE_REPLY_ANALYZER_SYSTEM_PROMPT,
    build_pre_reply_analyzer_system_prompt,
)
from lib.text_utils import normalize_compare_text as _normalize_compare_text
from .budget import (
    _clean_analyzer_keyword,
    _clean_analyzer_note,
    _clean_selected_memory_indices,
    sanitize_memory_candidates,
)
from .conversation_activity import select_analyzer_model
from .analyzer_parts.detectors import (
    _ACTIVITY_FRONT_MARKERS,
    _ACTIVITY_QUESTION_MARKERS,
    _CHARACTER_QUOTE_RE,
    _EXTERNAL_URL_RE,
    _HEARSAY_EXTRACT_RE,
    _IMAGE_INQUIRY_KEYWORDS,
    _KANJI_NUM_MAP,
    _NON_THIRD_PARTY_SUBJECTS,
    _PROVIDER_LIVELIHOOD_JOKE_RE,
    _RECALL_QUESTION_MARKERS,
    _REPLY_ANNOTATION_RE,
    _SOPHISTRY_RULE_RE,
    _SOPHISTRY_RULE_RE_2,
    _SOURCE_QUESTION_MARKERS,
    _STATIC_NON_THIRD_PARTY_SUBJECTS,
    _UTTERANCE_ELEMENT_WORDS,
    _detect_activity_recall,
    _extract_bot_reply_quote,
    _get_non_third_party_subjects,
    _looks_like_external_research_context_request,
    _looks_like_image_inquiry,
    _looks_like_puzzle_or_riddle_message,
    _looks_like_recall_question,
    _looks_like_source_question,
    _looks_like_utterance_element_question,
    _looks_like_x_timeline_research_request,
    _parse_playful_count,
    _strip_reply_annotations,
    detect_third_party_hearsay,
    extract_playful_say_request,
    is_reply_to_bot_message,
    looks_like_ai_utterance_confirmation,
    looks_like_character_quote_or_parody,
    looks_like_provider_livelihood_joke,
    looks_like_sophistry_or_false_rule,
    looks_like_user_deduction_or_confirmation,
    looks_like_user_playful_request_or_command,
    looks_like_user_reply_request,
)
from .analyzer_parts.intent import (
    _infer_user_intent_without_llm,
    _should_skip_intent_analysis,
)
from .analyzer_parts.memory_selection import (
    _filter_memories_matching_user_text,
    _post_filter_selected_memories,
    _sanitize_interleaved_tangent_topic_origin,
    _should_skip_memory_selection,
    _trim_pre_reply_analyzer_inputs,
)
from .analyzer_parts.mcp_routing import (
    _classifier_model_name,
    classify_mcp_routing,
)

log = logging.getLogger("harness.agent.prompt_manager.analyzer")

_PRE_REPLY_ANALYZER_SCHEMA = {
    "type": "object",
    "properties": {
        "intent": {"type": "string", "maxLength": 20},
        "target_is_ai": {"type": "boolean"},
        "should_clarify": {"type": "boolean"},
        "selected_indices": {"type": "array", "items": {"type": "integer"}, "maxItems": 3},
        "emotion_focus": {"type": "string", "maxLength": 24},
        "reply_strategy": {"type": "string", "maxLength": 20},
        "avoid": {"type": "string", "maxLength": 100},
        "persona_risk": {"type": "boolean"},
        "consistency_correction": {"type": "string", "maxLength": 100},
        "is_breakdown": {"type": "boolean"},
        "breakdown_reason": {"type": "string", "maxLength": 60},
        "uncertainty_level": {"type": "string", "enum": ["low", "medium", "high"]},
        "needs_clarification": {"type": "boolean"},
        "topic_origin": {"type": "string", "maxLength": 60},
        "research_decision": {
            "type": ["object", "null"],
            "properties": {
                "should_research": {"type": "boolean"},
                "mode": {"type": "string", "enum": ["none", "simple_search", "browser_search", "image_search", "img_thread"]},
                "search_query": {"type": "string", "maxLength": 100},
            },
            "required": ["should_research", "mode", "search_query"],
            "additionalProperties": False,
        },
        "user_correction": {
            "type": ["object", "null"],
            "properties": {
                "is_correction": {"type": "boolean"},
                "retracted_claim": {"type": "string", "maxLength": 80},
                "corrected_fact": {"type": "string", "maxLength": 80},
            },
            "required": ["is_correction", "retracted_claim", "corrected_fact"],
            "additionalProperties": False,
        },
    },
    "required": [
        "intent", "target_is_ai", "should_clarify", "selected_indices", "emotion_focus",
        "reply_strategy", "avoid", "persona_risk", "consistency_correction",
        "is_breakdown", "breakdown_reason", "uncertainty_level", "needs_clarification",
        "topic_origin",
    ],
    "additionalProperties": False,
}


async def _analyze_pre_reply_context(
    *,
    current_user_text: str,
    last_assistant_text: str,
    memory_lines: list[str],
    channel_summary: str | None,
    preferred_emotion_tags: list[str] | None = None,
    is_reply_to_other_user: bool = False,
    is_reply_to_bot: bool = False,
    reply_context_hint: str | None = None,
    recent_bot_utterances: list[str] | None = None,
    bot_identity: BotIdentity | None = None,
    mentioned_users: list[dict[str, Any]] | None = None,
    current_user_name: str = "",
    context_lines: list[str] | None = None,
) -> tuple[dict[str, Any], list[str], str | None, dict[str, Any]]:
    # 候補メモリの事前サニタイズ（多重防御: 会話ログ行や直前AI発言の混入を遮断）
    memory_lines = sanitize_memory_candidates(memory_lines, last_assistant_text=last_assistant_text)
    if bot_identity is None:
        bot_identity = resolve_bot_identity()

    reply_to_other_target = ""
    reply_to_other_match = re.search(
        r"[（(]([^\s（）()「」\n]{1,40}?)(?:の「.+?」)?への返信[）)]",
        current_user_text or "",
        flags=re.DOTALL,
    )
    if reply_to_other_match:
        matched_target_user = reply_to_other_match.group(1).strip()
        matched_target_clean = re.sub(r"^(?:相手|ユーザー)\((.*?)\)$", r"\1", matched_target_user).strip()
        bot_aliases = _get_non_third_party_subjects()
        if (
            matched_target_clean.lower() not in ("あなた", "assistant")
            and matched_target_clean.lower() not in bot_aliases
            and not is_bot_name_mentioned(matched_target_clean, bot_identity)
        ):
            is_reply_to_other_user = True
            reply_to_other_target = matched_target_clean or matched_target_user

    detected_reply_to_bot = is_reply_to_bot_message(
        current_user_text,
        is_reply_to_bot=is_reply_to_bot,
        bot_identity=bot_identity,
    )
    if detected_reply_to_bot:
        is_reply_to_other_user = False
        reply_to_other_target = ""

    is_user_reply_request = looks_like_user_reply_request(current_user_text)
    is_user_playful_request = looks_like_user_playful_request_or_command(current_user_text)
    is_reply_request_to_bot = bool(
        detected_reply_to_bot and (
            is_user_reply_request
            or is_user_playful_request
        )
    )

    effective_ctx = list(context_lines or [])
    if last_assistant_text and last_assistant_text not in effective_ctx:
        effective_ctx.append(last_assistant_text)
    if reply_context_hint and reply_context_hint not in effective_ctx:
        effective_ctx.append(reply_context_hint)

    is_puzzle_or_riddle = not is_reply_to_other_user and _looks_like_puzzle_or_riddle_message(
        current_user_text, context_lines=effective_ctx
    )
    is_sophistry_rule = looks_like_sophistry_or_false_rule(current_user_text)
    is_provider_livelihood = looks_like_provider_livelihood_joke(current_user_text)
    is_character_quote = looks_like_character_quote_or_parody(current_user_text)

    log.info(
        "[prompt-manager] Pre-reply context analysis started: text_len=%d, memory_candidates=%d, is_reply_to_other_user=%s (target=%s), is_reply_to_bot=%s, is_reply_request=%s, is_puzzle=%s, is_sophistry=%s, is_provider_livelihood=%s, is_character_quote=%s",
        len(current_user_text),
        len(memory_lines),
        is_reply_to_other_user,
        reply_to_other_target,
        detected_reply_to_bot,
        is_reply_request_to_bot,
        is_puzzle_or_riddle,
        is_sophistry_rule,
        is_provider_livelihood,
        is_character_quote,
    )

    intent_info = _infer_user_intent_without_llm(
        current_user_text=current_user_text,
        last_assistant_text=last_assistant_text,
        is_reply_to_other_user=is_reply_to_other_user,
        is_reply_to_bot=detected_reply_to_bot,
        bot_identity=bot_identity,
        context_lines=effective_ctx,
    )
    intent_info["research_decision"] = None
    intent_info["user_correction"] = None
    selected_lines: list[str] = []
    if is_puzzle_or_riddle:
        initial_strategy = "論理推論・解答"
        initial_avoid = "解答を放棄したり雑談としてはぐらかすのを避け、法則を推論して答える"
    elif is_sophistry_rule:
        initial_strategy = "等身大ツッコミ" if not is_reply_to_other_user else "外野ツッコミ"
        initial_avoid = "屁理屈や嘘ルールを真に受けて受け入れるのを避ける"
    elif is_reply_to_other_user and any(k in current_user_text for k in ("は？", "は?", "え？", "え?", "草", "なんで", "何で", "どういう")):
        initial_strategy = "外野ツッコミ"
        initial_avoid = "他人の名前・ツッコミの引用や第三者的な仲裁を避け、話題の事実に向き合う"
    elif is_reply_request_to_bot:
        initial_strategy = "要望受容・ツッコミ"
        initial_avoid = "要望を受け止め、キャラクターらしくリアクションする"
    elif is_reply_to_other_user:
        initial_strategy = "見守り"
        initial_avoid = "他人の名前・ツッコミの引用や第三者的な仲裁を避け、話題の事実に向き合う"
    elif is_character_quote:
        initial_strategy = "等身大ツッコミ" if not is_reply_to_other_user else "外野ツッコミ"
        initial_avoid = "文面にない表情・情景（「ドヤ顔で」等）の知ったかぶり捏造や冒頭のオウム返しを避ける"
    else:
        initial_strategy = "direct_response"
        initial_avoid = ""

    deliberation_info: dict[str, Any] = {
        "emotion_focus": "",
        "reply_strategy": initial_strategy,
        "avoid": initial_avoid,
        "persona_risk": False,
        "consistency_correction": "",
        "is_breakdown": False,
        "breakdown_reason": "",
        "uncertainty_level": "low",
        "needs_clarification": False,
        "topic_origin": "",
    }

    is_ai_confirmation = bool(
        looks_like_ai_utterance_confirmation(current_user_text, last_assistant_text=last_assistant_text)
        or intent_info.get("reason") == "heuristic_ai_utterance_confirmation"
    )
    if is_ai_confirmation:
        intent_info["target_is_ai"] = True
        deliberation_info["reply_strategy"] = "肯定・スタンス維持"
        deliberation_info["avoid"] = "前言撤回や未体験者ぶる態度を避ける"

    is_user_deduction = bool(
        looks_like_user_deduction_or_confirmation(current_user_text, last_assistant_text=last_assistant_text)
        or intent_info.get("reason") == "heuristic_user_deduction_or_confirmation"
    )
    if is_user_deduction:
        if intent_info.get("intent") in ("", "statement", "unclear", "monologue"):
            intent_info["intent"] = "確認"
        deliberation_info["reply_strategy"] = "受容・肯定"
        deliberation_info["avoid"] = "不自然な反論や被害妄想を避け、まず肯定する"
        deliberation_info["is_breakdown"] = False
        deliberation_info["breakdown_reason"] = ""

    if is_reply_request_to_bot:
        intent_info["target_is_ai"] = True
        intent_info["intent"] = "依頼"
        deliberation_info["reply_strategy"] = "要望受容・ツッコミ"
        deliberation_info["avoid"] = "要望を受け止め、キャラクターらしくリアクションする"
        deliberation_info["needs_clarification"] = False
        deliberation_info["uncertainty_level"] = "low"

    if is_provider_livelihood:
        intent_info["intent"] = "ツッコミ" if not is_reply_to_other_user else "ボケ"
        deliberation_info["reply_strategy"] = "等身大ツッコミ" if not is_reply_to_other_user else "外野ツッコミ"
        deliberation_info["avoid"] = "消費者側の生活費困窮や貧困と誤読して同情するのを避ける"
        deliberation_info["is_breakdown"] = False
        deliberation_info["breakdown_reason"] = ""

    context_text = "\n".join(effective_ctx)
    external_research_request = _looks_like_external_research_context_request(current_user_text, context=context_text)
    if _looks_like_image_inquiry(current_user_text, context_text):
        external_research_request = True
        intent_info = {
            **intent_info,
            "intent": "質問",
            "target_is_ai": True,
            "external_research": True,
            "needs_external_research": True,
            "should_clarify": False,
            "reason": "heuristic_image_inquiry_research",
        }
    elif external_research_request:
        intent_info = {
            **intent_info,
            "intent": "request",
            "target_is_ai": True,
            "external_research": True,
            "needs_external_research": True,
            "should_clarify": False,
            "reason": "heuristic_external_research_request",
        }

    recall_enabled = bool(cfg("RECALL_ENABLED", True))
    recall_detected = recall_enabled and (
        _looks_like_recall_question(
            current_user_text, is_reply_to_bot=bool(is_reply_to_bot or detected_reply_to_bot)
        )
        or (
            detected_reply_to_bot
            and "への返信）" in current_user_text
            and _looks_like_utterance_element_question(current_user_text)
        )
    )

    skip_intent = _should_skip_intent_analysis(
        current_user_text=current_user_text,
        last_assistant_text=last_assistant_text,
        context_lines=effective_ctx,
    )
    skip_memory = _should_skip_memory_selection(
        current_user_text=current_user_text,
        last_assistant_text=last_assistant_text,
        memory_lines=memory_lines,
        channel_summary=channel_summary,
        preferred_emotion_tags=preferred_emotion_tags,
    )

    if recall_detected:
        skip_intent = False
        skip_memory = False
        intent_info["recall_question"] = True
        log.info("[prompt-manager] Recall question detected; un-skipping intent analysis")

    act_detected, act_front = _detect_activity_recall(current_user_text)
    if act_detected and bool(cfg("ACTIVITY_LOG_ENABLED", True)):
        skip_intent = False
        skip_memory = False
        intent_info["activity_recall"] = True
        if act_front:
            intent_info["activity_front"] = act_front
        log.info("[prompt-manager] Activity recall detected (front=%s); un-skipping intent/memory", act_front)

    raw_prov_flag = cfg("MEMORY_PROVENANCE_ENABLED", True)
    provenance_enabled = (
        raw_prov_flag.strip().lower() in ("1", "true", "yes", "on")
        if isinstance(raw_prov_flag, str)
        else bool(raw_prov_flag)
    )
    source_question_detected = provenance_enabled and _looks_like_source_question(current_user_text)
    if source_question_detected:
        skip_intent = False
        skip_memory = False
        intent_info["source_question"] = True
        log.info("[prompt-manager] Source question detected; un-skipping intent/memory analysis")

    if external_research_request and not recall_detected and not act_detected and not source_question_detected:
        skip_intent = True
        skip_memory = True

    trimmed_user_text, trimmed_last_assistant_text, analyzer_memory_lines = _trim_pre_reply_analyzer_inputs(
        current_user_text=current_user_text,
        last_assistant_text=last_assistant_text,
        memory_lines=[] if (skip_memory and not external_research_request) else memory_lines,
    )

    if skip_intent and skip_memory:
        text_for_check = (current_user_text or "").strip()
        is_casual = False
        casual_markers = (
            "おはよ", "こんにちは", "こんばんは", "ただいま", "おやすみ", "ありがとう", "草", "w", "笑",
            "なんで", "ほんと", "マジ", "まじ", "了解", "りょ", "うける", "やば", "かわいい", "可愛い", "かわよ",
            "それな", "たすかる", "助かる", "えらい", "すごい", "すげ", "うけた", "なるほど", "たしかに",
            "確かに", "そうなんだ", "そうなん", "うん", "はい", "そうそう", "へえ", "ほーん",
        )
        if not any(token in text_for_check for token in ("?", "？", "http://", "https://")):
            if len(text_for_check) <= 15 and any(m in text_for_check for m in casual_markers):
                is_casual = True
            elif len(text_for_check) <= 5:
                is_casual = True

        log.info(
            "[prompt-manager] Pre-reply analysis skipped LLM call: skip_intent=%s, skip_memory=%s, is_casual=%s, external_research=%s",
            skip_intent,
            skip_memory,
            is_casual,
            external_research_request,
        )

        if external_research_request:
            intent_info["research_decision"] = None
        else:
            intent_info["research_decision"] = {
                "should_research": False,
                "mode": "none",
                "search_query": "",
            }
        intent_info["user_correction"] = None

        if is_casual:
            selected_lines = []
        elif external_research_request:
            selected_lines = _filter_memories_matching_user_text(analyzer_memory_lines, text_for_check)[:3]
        else:
            selected_lines = analyzer_memory_lines[:3]
        selected_lines = sanitize_memory_candidates(selected_lines, last_assistant_text=last_assistant_text)

        return intent_info, selected_lines, None if external_research_request else channel_summary, deliberation_info

    emotion_hook_text = format_emotion_tags_ja(preferred_emotion_tags)
    indexed_memories = [{"index": i, "text": m} for i, m in enumerate(analyzer_memory_lines)]

    is_replying_to_old_message = "への返信）" in current_user_text
    reply_ref_text = _extract_bot_reply_quote(current_user_text) if is_replying_to_old_message else ""
    if is_replying_to_old_message and trimmed_last_assistant_text and reply_ref_text:
        if _normalize_compare_text(reply_ref_text) in _normalize_compare_text(trimmed_last_assistant_text):
            is_replying_to_old_message = False

    if (
        is_replying_to_old_message
        and detected_reply_to_bot
        and reply_ref_text
        and bool(cfg("ANALYZER_OLD_BOT_REPLY_QUOTE_ENABLED", True))
    ):
        prompt_parts = [
            f"返信先のAI発言（あなた自身の過去の発言）: {reply_ref_text}",
            "最新の発言は上記の返信先のAI発言への返信です。topic_origin や前提は、返信先のAI発言に実際に書かれている内容だけに基づいて判定してください。返信先の発言に含まれていない内容（詠まれていない詩、含まれていない季語、言及されていない対象など）が存在する前提で分析してはいけません。",
        ]
    else:
        prompt_parts = [
            f"直前のAI発言: {trimmed_last_assistant_text if not is_replying_to_old_message else '(古いメッセージへの返信のため省略)'}",
        ]
    if is_reply_to_other_user:
        target_info = f"『{reply_to_other_target}』さん" if reply_to_other_target else "別ユーザー"
        prompt_parts.append(
            f"【人間同士の会話（他者宛て返信）】最新の発言は、別ユーザー{target_info}への返信です。AI宛てではありません。"
            "返信先の発言はAIのものではなく人間の発言です。第三者・外野の視点（外野ツッコミ・見守り・仲裁等）で分析してください。"
        )
    elif detected_reply_to_bot:
        prompt_parts.append(
            "【あなた（AI）への直接返信】最新の発言は、あなた（AI）の直前の発言に対するDiscordの直接リプライ（返信）です。"
            "人間同士の会話や第三者宛ての発言ではありません。あなた自身に対する質問・リアクション・依頼として分析してください（target_is_ai: true）。外野ツッコミや人間同士のやり取りと誤認しないでください。"
        )
    if recent_bot_utterances and not is_reply_to_other_user and (not is_replying_to_old_message or detected_reply_to_bot):
        cleaned_history = [
            ollama_helpers.truncate_text(u.replace("\n", " "), 100)
            for u in recent_bot_utterances[:3]
            if u and u.strip()
        ]
        if cleaned_history:
            prompt_parts.append("直近のAI発言履歴:\n" + "\n".join(f"- {h}" for h in cleaned_history))
    if reply_context_hint:
        prompt_parts.append(f"返信の前提文脈: {reply_context_hint}")
    raw_recent_ctx = list(context_lines) if context_lines else [
        c for c in effective_ctx if c != reply_context_hint and c != last_assistant_text
    ]
    if raw_recent_ctx:
        cleaned_ctx_lines = [
            ollama_helpers.truncate_text(str(c).replace("\n", " ").strip(), 140)
            for c in raw_recent_ctx[-8:]
            if c and str(c).strip()
        ]
        if cleaned_ctx_lines:
            prompt_parts.append("直近のチャンネル会話:\n" + "\n".join(f"- {c}" for c in cleaned_ctx_lines))
    if mentioned_users:
        disp_names = [
            str(u.get("current_display_name") or u.get("current_name") or "").strip()
            for u in mentioned_users
            if str(u.get("current_display_name") or u.get("current_name") or "").strip()
        ]
        if disp_names:
            prompt_parts.append(
                f"言及されたサーバーメンバー: 『{'』、『'.join(disp_names)}』さん（※話題の対象であり、現在の対話相手ではありません）"
            )
    if is_reply_to_other_user and reply_to_other_target:
        user_display = (
            f"最新のユーザー発言（対話相手: 『{current_user_name.strip()}』さん、返信先: 『{reply_to_other_target}』さん）: {trimmed_user_text}"
            if current_user_name and current_user_name.strip()
            else f"最新のユーザー発言（返信先: 『{reply_to_other_target}』さん）: {trimmed_user_text}"
        )
    elif detected_reply_to_bot:
        user_display = (
            f"最新のユーザー発言（あなた（AI）への直接返信 / 発言者: 『{current_user_name.strip()}』さん）: {trimmed_user_text}"
            if current_user_name and current_user_name.strip()
            else f"最新のユーザー発言（あなた（AI）への直接返信）: {trimmed_user_text}"
        )
    else:
        user_display = (
            f"最新のユーザー発言（対話相手: 『{current_user_name.strip()}』さん）: {trimmed_user_text}"
            if current_user_name and current_user_name.strip()
            else f"最新のユーザー発言: {trimmed_user_text}"
        )
    prompt_parts.extend([
        user_display,
        f"現在の感情フック: {emotion_hook_text or '(なし)'}",
        "候補メモリ一覧:"
    ])

    core_values_str = str(cfg("BOT_CORE_VALUES", "") or "").strip()
    if core_values_str:
        prompt_parts.insert(0, f"キャラクターの核となる価値観・性格: {core_values_str}")

    prompt_parts.extend([f"[{m['index']}] {m['text']}" for m in indexed_memories] if indexed_memories else ["(候補なし)"])

    try:
        _default_model = str(cfg("OLLAMA_MIDDLE_MODEL", _classifier_model_name()) or _classifier_model_name())
        model_name, _route_reason = select_analyzer_model(
            default_model=_default_model,
            main_model=str(cfg("OLLAMA_MODEL", "") or ""),
            enabled=cfg_bool("ANALYZER_MAIN_WHEN_ACTIVE_ENABLED", True),
            window_sec=float(cfg("CONVERSATION_ACTIVE_WINDOW_SEC", 300) or 300),
        )
        if _route_reason == "conversation_active":
            log.info(
                "[prompt-manager] analyzer model routed to main: reason=conversation_active model=%s",
                model_name,
            )
        system_prompt = build_pre_reply_analyzer_system_prompt(bot_identity)
        log.info(
            "[prompt-manager] Invoking pre-reply analyzer LLM (model=%s, prompt_parts=%d)",
            model_name,
            len(prompt_parts),
        )
        result = await ollama_helpers.call_ollama_json(
            "\n".join(prompt_parts),
            system_prompt=system_prompt,
            schema=_PRE_REPLY_ANALYZER_SCHEMA,
            think=False,
            model=model_name,
            retries=max(int(cfg("OLLAMA_INTENT_ANALYZER_RETRIES", 1) or 1), 0),
            temperature=0.0,
            num_predict=max(int(cfg("OLLAMA_INTENT_ANALYZER_NUM_PREDICT", 640) or 640), 384),
            num_ctx=max(int(cfg("OLLAMA_MIDDLE_NUM_CTX", 8192) or 8192), 8192),
        )
        log.info(
            "[prompt-manager] Pre-reply analyzer LLM returned: raw_intent=%s, target_is_ai=%s, should_clarify=%s",
            result.get("intent"),
            result.get("target_is_ai"),
            result.get("should_clarify"),
        )

        rd = result.get("research_decision")
        if isinstance(rd, dict) and "should_research" in rd:
            # BAN-115 / BAN-141 多重防御ガード:
            # consultation_flag または意見募集の文脈でモデルが False を返しても、既存の保護を妨げない
            raw_mode = str(rd.get("mode") or "none")
            valid_modes = {"none", "simple_search", "browser_search", "image_search", "img_thread"}
            norm_mode = raw_mode if raw_mode in valid_modes else ("none" if not bool(rd.get("should_research")) else "simple_search")
            intent_info["research_decision"] = {
                "should_research": bool(rd.get("should_research")),
                "mode": norm_mode,
                "search_query": str(rd.get("search_query") or "").strip()[:100],
            }
        else:
            intent_info["research_decision"] = None

        uc = result.get("user_correction")
        if isinstance(uc, dict) and bool(uc.get("is_correction")):
            retracted = str(uc.get("retracted_claim") or "").strip()[:80]
            corrected = str(uc.get("corrected_fact") or "").strip()[:80]
            if retracted:
                intent_info["user_correction"] = {
                    "is_correction": True,
                    "retracted_claim": retracted,
                    "corrected_fact": corrected,
                }
                # レジストリへ即時登録
                try:
                    from .denied_claims import register_denied_claim
                    register_denied_claim(
                        persona=getattr(bot_identity, "primary_name", "default") if bot_identity else "default",
                        channel_key=str(getattr(context_lines, "channel_id", "default")),
                        claim=retracted,
                        corrected_fact=corrected,
                    )
                except Exception as e:
                    log.debug("register_denied_claim skipped: %r", e)
            else:
                intent_info["user_correction"] = None
        else:
            intent_info["user_correction"] = None

        allow_model_intent_override = (not skip_intent) or intent_info.get("reason") == "heuristic_default"
        if allow_model_intent_override:
            raw_intent = _clean_analyzer_keyword(result.get("intent"), fallback="", max_chars=20)
            if raw_intent.lower() in ("fact_check", "factcheck", "fact-check", "research") and not any(
                kw in current_user_text.lower() for kw in ["本当", "ほんと", "ウソ", "うそ", "嘘", "デマ", "マジ", "まじ", "事実", "ファクトチェック", "調べて", "調査", "確認して", "検証"]
            ):
                raw_intent = "質問" if any(q in current_user_text for q in ["？", "?", "何", "どう", "は"]) else "雑談"
            if raw_intent:
                intent_info["intent"] = raw_intent
            model_target_is_ai = bool(result.get("target_is_ai"))
            bot_mentioned = is_bot_name_mentioned(current_user_text, bot_identity) or bool(re.search(r"<@!?\d+>", current_user_text))
            is_playful_request = looks_like_user_playful_request_or_command(current_user_text)
            if is_puzzle_or_riddle or intent_info.get("reason") == "heuristic_puzzle_or_riddle":
                intent_info["target_is_ai"] = True
                intent_info["intent"] = "クイズ・パズル"
                intent_info["should_clarify"] = False
                intent_info["needs_reasoning"] = True
                intent_info["reason"] = "heuristic_puzzle_or_riddle"
            # 発言内にBot自身の名前・愛称が含まれており、第三者伝聞（チクリ）でない場合は target_is_ai を True に保護
            elif (bot_mentioned or is_playful_request or is_reply_request_to_bot) and intent_info.get("reason") != "heuristic_third_party_hearsay":
                intent_info["target_is_ai"] = True
            elif is_reply_to_other_user and not detected_reply_to_bot:
                # ユーザー同士の返信（is_reply_to_other_user）の場合、Botへの明示的メンションがない限り target_is_ai は False を死守
                intent_info["target_is_ai"] = False
            elif (
                not is_reply_to_other_user
                and intent_info.get("reason") != "heuristic_third_party_hearsay"
                and is_user_reply_request
            ):
                # 他ユーザーへの返信でなく伝聞でもない明示的な応答・意見要求（「どう思う」「教えて」「説明して」等）は target_is_ai を True に保護
                intent_info["target_is_ai"] = True
                if not intent_info.get("intent") or intent_info.get("intent") in ("雑談", "statement", "unclear", "monologue"):
                    intent_info["intent"] = "質問" if any(q in current_user_text for q in ("？", "?", "どう", "何", "なに")) else "依頼"
            elif intent_info.get("reason") in ("heuristic_address_or_manner_tsukkomi", "heuristic_ai_utterance_confirmation") or is_ai_confirmation:
                # 直前のAI呼び方・口調ツッコミや自発言への確認・リアクションの場合、target_is_ai を True に保護
                intent_info["target_is_ai"] = True
            elif detected_reply_to_bot and intent_info.get("reason") != "heuristic_third_party_hearsay":
                # Botへの直接リプライ時: 疑問文・質問・依頼、または通常返信なら target_is_ai を True に保護
                # (モデルが人間同士の会話と誤認して target_is_ai: False を出力するのを防ぐ)
                intent_info["target_is_ai"] = True
            else:
                intent_info["target_is_ai"] = model_target_is_ai

            if is_puzzle_or_riddle or intent_info.get("reason") == "heuristic_puzzle_or_riddle":
                intent_info["target_is_ai"] = True
                intent_info["intent"] = "クイズ・パズル"
                intent_info["should_clarify"] = False
                intent_info["needs_reasoning"] = True
            elif is_playful_request or is_reply_request_to_bot:
                intent_info["target_is_ai"] = True
                intent_info["intent"] = "依頼"
            intent_info["should_clarify"] = False if is_puzzle_or_riddle else bool(result.get("should_clarify"))

        if skip_memory:
            selected_lines = []
        else:
            selected_indices = _clean_selected_memory_indices(
                result.get("selected_indices"),
                memory_count=len(analyzer_memory_lines),
            )
            filtered_lines: list[str] = []
            user_text_lower = current_user_text.lower()
            fact_check_request = any(
                kw in user_text_lower
                for kw in ["本当", "ほんと", "ウソ", "うそ", "嘘", "デマ", "マジ", "まじ", "事実", "ファクトチェック", "調べて", "調査", "確認して", "検証"]
            )
            for idx in selected_indices:
                line = analyzer_memory_lines[idx]
                is_special_fact_memory = "以前ファクトチェックした話題" in line or "以前Web調査した話題" in line
                if is_special_fact_memory and not fact_check_request:
                    log.info("[prompt-manager] Filtered out irrelevant fact_check/research memory: %s", line[:60])
                    continue
                filtered_lines.append(line)

            # 実態記憶の優先昇格：
            # Middle-LLMがメモリを選択したが、選ばれたものがすべてメタ記憶（意味不明・質問した等）で、
            # かつ候補メモリ内にユーザー発言に関連する実態記憶（出来事・感情）が存在する場合のみ差し替える
            from harness.agent.tool_registry.web_research.topic_investigation import is_meta_or_confused_memory
            if filtered_lines and all(is_meta_or_confused_memory(m) for m in filtered_lines):
                substantive_candidates = [
                    line for line in analyzer_memory_lines
                    if not is_meta_or_confused_memory(line)
                    and "以前ファクトチェックした話題" not in line
                    and "以前Web調査した話題" not in line
                ]
                if substantive_candidates:
                    user_substantive = _filter_memories_matching_user_text(
                        substantive_candidates, current_user_text, last_assistant_text
                    )
                    if user_substantive:
                        filtered_lines = user_substantive[:3]
                        log.info(
                            "[prompt-manager] Promoted substantive episodic memories over meta memories: %s",
                            filtered_lines,
                        )

            selected_lines = _post_filter_selected_memories(
                filtered_lines[:3],
                current_user_text,
                last_assistant_text,
                mentioned_users=mentioned_users,
            )

        if external_research_request:
            matched = _filter_memories_matching_user_text(selected_lines or analyzer_memory_lines, current_user_text)
            selected_lines = matched[:3]
            channel_summary = None

        deliberation_info["emotion_focus"] = _clean_analyzer_keyword(result.get("emotion_focus"), fallback="", max_chars=24)
        deliberation_info["reply_strategy"] = _clean_analyzer_keyword(
            result.get("reply_strategy"),
            fallback="direct_response",
            max_chars=20,
        )
        if is_sophistry_rule:
            cur_strategy = str(deliberation_info.get("reply_strategy") or "").strip()
            if any(w in cur_strategy for w in ("受容", "肯定", "direct_response", "感謝", "納得", "同調")) or not cur_strategy:
                deliberation_info["reply_strategy"] = "等身大ツッコミ" if not is_reply_to_other_user else "外野ツッコミ"
            deliberation_info["needs_clarification"] = False
            deliberation_info["uncertainty_level"] = "low"
            if deliberation_info.get("emotion_focus") in ("confusion", "困惑"):
                deliberation_info["emotion_focus"] = ""
        elif looks_like_user_playful_request_or_command(current_user_text):
            if any(w in deliberation_info["reply_strategy"] for w in ("困惑", "皮肉", "突き放す", "拒絶", "無視", "スルー")):
                deliberation_info["reply_strategy"] = "要望受容・ツッコミ"
            deliberation_info["needs_clarification"] = False
            deliberation_info["uncertainty_level"] = "low"
            if deliberation_info["emotion_focus"] in ("confusion", "困惑"):
                deliberation_info["emotion_focus"] = ""
        elif not is_reply_to_other_user and is_user_reply_request and intent_info.get("reason") != "heuristic_third_party_hearsay":
            if deliberation_info.get("reply_strategy") in ("外野ツッコミ", "外野", "仲裁", "見守り"):
                deliberation_info["reply_strategy"] = "direct_response"
        elif detected_reply_to_bot:
            if deliberation_info.get("reply_strategy") in ("外野ツッコミ", "外野", "仲裁", "見守り"):
                deliberation_info["reply_strategy"] = "direct_response"
            cur_intent = str(intent_info.get("intent") or "").strip()
            if (
                deliberation_info.get("reply_strategy") == "等身大ツッコミ"
                and (
                    cur_intent in ("質問", "理由説明", "相談")
                    or any(q in str(current_user_text or "") for q in ("なんで", "なぜ", "どうして", "なにそれ", "何それ", "どういうこと", "とは", "って何", "ってなん"))
                )
            ):
                deliberation_info["reply_strategy"] = "共感"
        elif is_reply_to_other_user:
            cur_strategy = str(deliberation_info.get("reply_strategy") or "").strip()
            if cur_strategy in ("受容", "direct_response", ""):
                compact_user = re.sub(r"^[（(][^）)]*?への返信[）)]\s*", "", current_user_text, flags=re.DOTALL).strip()
                if any(k in compact_user for k in ("は？", "は?", "え？", "え?", "草", "なんで", "何で", "どういう")):
                    deliberation_info["reply_strategy"] = "外野ツッコミ"
                else:
                    deliberation_info["reply_strategy"] = "見守り"

        raw_avoid = str(result.get("avoid") or "").strip()
        if is_sophistry_rule:
            if any(w in raw_avoid for w in ("受容", "受け入れる", "信じる", "感謝", "お礼", "肯定")) or not raw_avoid:
                deliberation_info["avoid"] = "屁理屈や嘘ルールを真に受けて受け入れるのを避ける"
            else:
                deliberation_info["avoid"] = _clean_analyzer_note(raw_avoid, max_chars=100, field="avoid") or "屁理屈や嘘ルールを真に受けて受け入れるのを避ける"
        elif looks_like_user_playful_request_or_command(current_user_text) or is_reply_request_to_bot:
            if any(w in raw_avoid for w in ("指示", "命令", "拒絶", "断る", "無視", "過去の話題", "人間同士", "無理にAI宛て", "無理に自分宛て", "自分宛てと受け取る", "自分宛てと誤認")):
                deliberation_info["avoid"] = "頭ごなしな拒絶を避け、キャラクターらしく要望に乗っかる" if looks_like_user_playful_request_or_command(current_user_text) else "要望を受け止め、キャラクターらしくリアクションする"
            else:
                default_safe_avoid = "頭ごなしな拒絶を避け、キャラクターらしく要望に乗っかる" if looks_like_user_playful_request_or_command(current_user_text) else "要望を受け止め、キャラクターらしくリアクションする"
                deliberation_info["avoid"] = _clean_analyzer_note(raw_avoid, max_chars=100, field="avoid") or default_safe_avoid
        elif detected_reply_to_bot and any(w in raw_avoid for w in ("人間同士", "自分宛てと誤認", "私宛てと誤認", "AI宛てと誤認", "無理に自分宛て", "無理にAI宛て")):
            deliberation_info["avoid"] = ""
        elif is_reply_to_other_user and any(w in raw_avoid for w in ("文脈を破壊", "解釈せず", "無理にAI宛て", "無理に自分宛て", "破壊")):
            deliberation_info["avoid"] = "他人の名前・ツッコミの引用や第三者的な仲裁を避け、話題の事実に向き合う"
        elif is_reply_to_other_user and any(w in raw_avoid for w in ("直前の話題", "前の話題", "話題に戻", "戻り続け", "直前の会話に戻", "過去の話題に戻", "話題（")):
            deliberation_info["avoid"] = "他人の名前・ツッコミの引用や第三者的な仲裁を避け、話題の事実に向き合う"
        elif is_reply_to_other_user and any(w in raw_avoid for w in ("AI宛て", "私宛て", "自分宛て", "当事者", "仲裁", "解説")):
            deliberation_info["avoid"] = "他人の名前・ツッコミの引用や第三者的な仲裁を避け、話題の事実に向き合う"
        elif any(w in raw_avoid for w in ("呼び捨て", "タメ口", "ため口", "敬語")):
            deliberation_info["avoid"] = "言い訳や自己弁護を避け、素直にリアクションする"
        elif any(w in raw_avoid for w in ("事実を説明", "事実を答える", "質問に答える", "命令に従って事実", "説明を避ける", "答えるのを避ける")):
            deliberation_info["avoid"] = "過度な長文や機械的な説明を避ける"
        else:
            deliberation_info["avoid"] = _clean_analyzer_note(raw_avoid, max_chars=100, field="avoid")
        raw_persona_risk = bool(result.get("persona_risk"))
        consistency_correction = _clean_analyzer_note(result.get("consistency_correction"), max_chars=100, field="consistency_correction")

        if not raw_persona_risk:
            consistency_correction = ""

        _persona_forbidden_keywords = [
            "について", "話す", "伝える", "事実", "情報", "教える", "答える", "ユーザー", "相手", "ai", "bot", "呼ん", "呼ばれ", "認識",
            "場合", "なら", "設定", "質問", "返答", "メッセージ", "言っ", "いう", "こと", "する", "ため", "バグ", "報告", "表示", "アプデ", "アップデート", "ファクトチェック", "調査", "結論", "話題", "テーマ", "フシギ族",
        ]
        lowered_cc = consistency_correction.lower()
        if consistency_correction and (
            len(consistency_correction) > 30
            or any(kw in lowered_cc for kw in _persona_forbidden_keywords)
        ):
            consistency_correction = ""

        deliberation_info["persona_risk"] = raw_persona_risk and bool(consistency_correction)
        deliberation_info["consistency_correction"] = consistency_correction if deliberation_info["persona_risk"] else ""
        raw_bd_reason = _clean_analyzer_note(result.get("breakdown_reason"), max_chars=60, field="breakdown_reason")
        _bd_noop = {"なし", "なし。", "none", "n/a", "-", ""}
        breakdown_reason = "" if raw_bd_reason.lower().strip("。") in _bd_noop else raw_bd_reason
        deliberation_info["is_breakdown"] = bool(result.get("is_breakdown")) and bool(breakdown_reason)
        deliberation_info["breakdown_reason"] = (
            breakdown_reason if deliberation_info["is_breakdown"] else ""
        )
        _unc_map = {"低": "low", "中": "medium", "高": "high", "低い": "low", "中程度": "medium", "高い": "high"}
        raw_unc = str(result.get("uncertainty_level") or "low").strip()
        deliberation_info["uncertainty_level"] = _unc_map.get(raw_unc, raw_unc if raw_unc in ("low", "medium", "high") else "low")
        model_needs_clarification = bool(result.get("needs_clarification"))
        deliberation_info["needs_clarification"] = (
            model_needs_clarification if allow_model_intent_override else bool(intent_info.get("should_clarify"))
        )
        deliberation_info["topic_origin"] = _sanitize_interleaved_tangent_topic_origin(
            _clean_analyzer_note(result.get("topic_origin"), max_chars=60, field="topic_origin"),
            current_user_text=current_user_text,
            context_lines=raw_recent_ctx,
        )
        if mentioned_users and (deliberation_info["needs_clarification"] or deliberation_info["uncertainty_level"] == "high"):
            # サーバーメンバーについての質問・言及がある場合、未知語としての聞き返し要求・不確実性を抑制
            deliberation_info["needs_clarification"] = False
            intent_info["should_clarify"] = False
            if deliberation_info["uncertainty_level"] == "high":
                deliberation_info["uncertainty_level"] = "low"


        # 候補メモリの内容が intent, consistency_correction, breakdown_reason に引き写されている場合の汚染サニタイズ
        memory_snippets = [
            re.sub(r"\[\d+\]\s*(\[[^\]]+\]\s*)*", "", m).strip().lower()
            for m in analyzer_memory_lines
            if m and m.strip()
        ]
        if memory_snippets:
            def _is_polluted(target_text: str) -> bool:
                t = (target_text or "").strip().lower()
                if not t:
                    return False
                for snip in memory_snippets:
                    if len(snip) < 4:
                        continue
                    if t in snip or snip in t:
                        return True
                    if difflib.SequenceMatcher(None, t, snip).ratio() >= 0.60:
                        return True
                    match = difflib.SequenceMatcher(None, t, snip).find_longest_match(0, len(t), 0, len(snip))
                    if match.size >= max(4, int(len(t) * 0.5)):
                        return True
                return False

            if _is_polluted(intent_info.get("intent", "")):
                intent_info["intent"] = "質問" if any(q in current_user_text for q in ["？", "?", "何", "どう", "は"]) else "雑談"
            if _is_polluted(deliberation_info.get("breakdown_reason", "")):
                deliberation_info["breakdown_reason"] = ""
                deliberation_info["is_breakdown"] = False
            if _is_polluted(deliberation_info.get("consistency_correction", "")):
                deliberation_info["consistency_correction"] = ""
                deliberation_info["persona_risk"] = False
            if _is_polluted(deliberation_info.get("reply_strategy", "")):
                deliberation_info["reply_strategy"] = "direct_response"
            if _is_polluted(deliberation_info.get("topic_origin", "")):
                deliberation_info["topic_origin"] = ""

    except Exception as e:
        log.warning("[prompt-manager] pre reply analyzer failed; falling back to heuristic: %r", e)

    clean_current_user_text = re.sub(r"^[（(][^）)]*?への返信[）)]\s*", "", current_user_text, flags=re.DOTALL).strip()
    clean_current_user_text = re.sub(r"<@!?\d+>", "", clean_current_user_text).strip()

    is_explicit_gratitude_or_greeting = (
        intent_info.get("intent") in ("挨拶", "greeting")
        or any(w in clean_current_user_text for w in ("ありがとう", "ありがと", "感謝", "サンクス", "thanks", "お礼", "助かった", "助かりました"))
    )
    has_playful_say_cmd = extract_playful_say_request(clean_current_user_text) is not None

    # LLMが明確な意図（「ボケ」「煽り」「からかい」「ツッコミ」等）を返している場合、
    # ルールによる user_reply_request / 依頼 への強制上書きを禁止する
    current_intent = str(intent_info.get("intent") or "").strip()
    is_model_specific_intent = current_intent in ("ボケ", "煽り", "からかい", "ツッコミ")

    if is_model_specific_intent and not has_playful_say_cmd:
        should_override_to_request = False
        log.info(
            "[prompt-manager] Skip overriding intent to '依頼' because LLM identified specific intent: %r (text=%r)",
            current_intent,
            clean_current_user_text[:50],
        )
    else:
        should_override_to_request = (
            (is_reply_request_to_bot or looks_like_user_playful_request_or_command(current_user_text))
            and not (is_explicit_gratitude_or_greeting and not has_playful_say_cmd)
        )

    if should_override_to_request:
        log.info(
            "[prompt-manager] Overriding intent to '依頼': previous_intent=%r, is_reply_request_to_bot=%s, has_playful_say_cmd=%s, text=%r",
            intent_info.get("intent"),
            is_reply_request_to_bot,
            has_playful_say_cmd,
            clean_current_user_text[:50],
        )
        intent_info["target_is_ai"] = True
        intent_info["intent"] = "依頼"
        if any(w in str(deliberation_info.get("reply_strategy", "")) for w in ("困惑", "皮肉", "突き放す", "拒絶", "無視", "スルー", "外野", "見守り", "仲裁", "direct_response", "")):
            deliberation_info["reply_strategy"] = "要望受容・ツッコミ"
        deliberation_info["needs_clarification"] = False
        deliberation_info["uncertainty_level"] = "low"
        if deliberation_info.get("emotion_focus") in ("confusion", "困惑"):
            deliberation_info["emotion_focus"] = ""
        raw_avoid = str(deliberation_info.get("avoid") or "").strip()
        default_safe_avoid = "頭ごなしな拒絶を避け、キャラクターらしく要望に乗っかる" if looks_like_user_playful_request_or_command(current_user_text) else "要望を受け止め、キャラクターらしくリアクションする"
        if any(w in raw_avoid for w in ("人間同士", "無理にAI宛て", "無理に自分宛て", "自分宛てと受け取る", "自分宛てと誤認", "指示", "命令", "拒絶", "断る", "無視", "過去の話題")):
            deliberation_info["avoid"] = default_safe_avoid
        elif not raw_avoid:
            deliberation_info["avoid"] = default_safe_avoid
    elif detected_reply_to_bot and is_explicit_gratitude_or_greeting:
        intent_info["target_is_ai"] = True
        if not intent_info.get("intent") or intent_info.get("intent") == "statement":
            intent_info["intent"] = "挨拶"

    if intent_info.get("reason") == "heuristic_third_party_hearsay":
        intent_info["target_is_ai"] = False
        deliberation_info["is_breakdown"] = False
        deliberation_info["breakdown_reason"] = ""
        deliberation_info["uncertainty_level"] = "low"
    elif is_ai_confirmation:
        intent_info["target_is_ai"] = True
        if intent_info.get("intent") in ("", "雑談", "statement", "unclear", "greeting", "monologue"):
            intent_info["intent"] = "確認"
        deliberation_info["reply_strategy"] = "肯定・スタンス維持"
        current_avoid = str(deliberation_info.get("avoid") or "").strip()
        if not current_avoid or "未体験" not in current_avoid:
            deliberation_info["avoid"] = "前言撤回や未体験者ぶる態度を避ける"
    elif is_user_deduction:
        if intent_info.get("intent") in ("", "statement", "unclear", "greeting", "monologue"):
            intent_info["intent"] = "確認"
        deliberation_info["is_breakdown"] = False
        deliberation_info["breakdown_reason"] = ""
        deliberation_info["reply_strategy"] = "受容・肯定"
        current_avoid = str(deliberation_info.get("avoid") or "").strip()
        if not current_avoid or any(kw in current_avoid for kw in ("勘違い", "否定", "反論", "訂正", "自己弁護")):
            deliberation_info["avoid"] = "不自然な反論や被害妄想を避け、まず肯定する"
        deliberation_info["uncertainty_level"] = "low"
        deliberation_info["needs_clarification"] = False

    if is_reply_to_other_user and not detected_reply_to_bot and not (is_bot_name_mentioned(current_user_text, bot_identity) or bool(re.search(r"<@!?\d+>", current_user_text))):
        intent_info["target_is_ai"] = False
        deliberation_info["is_breakdown"] = False
        deliberation_info["breakdown_reason"] = ""
        deliberation_info["persona_risk"] = False
        deliberation_info["consistency_correction"] = ""
        if str(deliberation_info.get("reply_strategy") or "").strip() in ("受容", "direct_response", ""):
            compact_user = re.sub(r"^[（(][^）)]*?への返信[）)]\s*", "", current_user_text, flags=re.DOTALL).strip()
            if any(k in compact_user for k in ("は？", "は?", "え？", "え?", "草", "なんで", "何で", "どういう")):
                deliberation_info["reply_strategy"] = "外野ツッコミ"
            else:
                deliberation_info["reply_strategy"] = "見守り"
        cur_avoid = str(deliberation_info.get("avoid") or "").strip()
        if any(w in cur_avoid for w in ("直前の話題", "前の話題", "話題に戻", "戻り続け", "直前の会話に戻", "過去の話題に戻", "話題（")):
            deliberation_info["avoid"] = "人間同士の文脈を無視したり無理に介入するのを避ける"
        elif any(w in cur_avoid for w in ("AI宛て", "私宛て", "自分宛て")):
            deliberation_info["avoid"] = "人間同士の会話を自分宛てと誤認するのを避ける"

    # AI宛て発言またはBot宛て依頼の場合、人間同士扱い等の誤ったavoidを完全にサニタイズ
    if intent_info.get("target_is_ai") or is_reply_request_to_bot or detected_reply_to_bot:
        cur_avoid = str(deliberation_info.get("avoid") or "").strip()
        if any(w in cur_avoid for w in ("人間同士", "無理にAI宛て", "無理に自分宛て", "自分宛てと受け取る", "自分宛てと誤認")):
            deliberation_info["avoid"] = "要望を受け止め、キャラクターらしくリアクションする"

    # クイズ・パズル・ヒント提示の場合、target_is_ai=True, needs_reasoning=True を死守し、不適切な戦略・avoid・感情フォーカスを多重サニタイズ
    if (
        is_puzzle_or_riddle
        or intent_info.get("reason") == "heuristic_puzzle_or_riddle"
        or intent_info.get("intent") == "クイズ・パズル"
    ):
        intent_info["intent"] = "クイズ・パズル"
        intent_info["target_is_ai"] = True
        intent_info["should_clarify"] = False
        intent_info["needs_reasoning"] = True
        intent_info["reason"] = "heuristic_puzzle_or_riddle"
        deliberation_info["reply_strategy"] = "論理推論・解答"
        deliberation_info["needs_clarification"] = False
        deliberation_info["uncertainty_level"] = "low"
        deliberation_info["is_breakdown"] = False
        deliberation_info["breakdown_reason"] = ""
        deliberation_info["avoid"] = "解答を放棄したり雑談としてはぐらかすのを避け、法則を推論して答える"
        if any(w in str(deliberation_info.get("emotion_focus", "")) for w in ("混乱", "焦り", "困惑", "confusion", "panic")):
            deliberation_info["emotion_focus"] = ""

    # 屁理屈ボケ・嘘ルールの場合、受容・肯定を遮断し『等身大ツッコミ』（他者宛てなら『外野ツッコミ』）とavoidを死守
    if is_sophistry_rule or intent_info.get("reason") == "heuristic_sophistry_teasing_rule":
        intent_info["intent"] = "ツッコミ"
        if not is_reply_to_other_user:
            intent_info["target_is_ai"] = True
        cur_strategy = str(deliberation_info.get("reply_strategy") or "").strip()
        if any(w in cur_strategy for w in ("受容", "肯定", "direct_response", "感謝", "納得", "同調")) or not cur_strategy:
            deliberation_info["reply_strategy"] = "等身大ツッコミ" if not is_reply_to_other_user else "外野ツッコミ"
        cur_avoid = str(deliberation_info.get("avoid") or "").strip()
        if not cur_avoid or any(w in cur_avoid for w in ("受容", "受け入れる", "信じる", "感謝", "お礼", "肯定")):
            deliberation_info["avoid"] = "屁理屈や嘘ルールを真に受けて受け入れるのを避ける"
        deliberation_info["needs_clarification"] = False
        deliberation_info["uncertainty_level"] = "low"
        deliberation_info["is_breakdown"] = False
        deliberation_info["breakdown_reason"] = ""
        if deliberation_info.get("emotion_focus") in ("confusion", "困惑"):
            deliberation_info["emotion_focus"] = ""

    # 提供者・業者側の生計ボケの場合、受容・同調を遮断し『等身大ツッコミ』（他者宛てなら『外野ツッコミ』）とavoidを死守
    if is_provider_livelihood or intent_info.get("reason") == "heuristic_provider_livelihood_joke":
        if intent_info.get("intent") in ("", "statement", "unclear", "monologue", "雑談", "質問"):
            intent_info["intent"] = "ツッコミ"
        cur_strategy = str(deliberation_info.get("reply_strategy") or "").strip()
        if any(w in cur_strategy for w in ("受容", "肯定", "共感", "同調", "direct_response")) or not cur_strategy:
            deliberation_info["reply_strategy"] = "等身大ツッコミ" if not is_reply_to_other_user else "外野ツッコミ"
        cur_avoid = str(deliberation_info.get("avoid") or "").strip()
        if not cur_avoid or any(w in cur_avoid for w in ("生活費", "困窮", "貧困", "受容", "同調", "真に受け")):
            deliberation_info["avoid"] = "消費者側の生活費困窮や貧困と誤読して同情するのを避ける"
        deliberation_info["needs_clarification"] = False
        deliberation_info["uncertainty_level"] = "low"
        deliberation_info["is_breakdown"] = False
        deliberation_info["breakdown_reason"] = ""

    # キャラ台詞ネタ・パロディ（〇〇「...」形式）の場合、知ったかぶり情景捏造や冒頭オウム返しを避けるavoidを死守・補強
    if is_character_quote:
        avoid_bluff = "文面にない表情・情景（「ドヤ顔で」等）の知ったかぶり捏造や冒頭のオウム返しを避ける"
        cur_avoid = str(deliberation_info.get("avoid") or "").strip()
        if not cur_avoid:
            deliberation_info["avoid"] = avoid_bluff
        elif "ドヤ顔" not in cur_avoid and "知ったかぶり" not in cur_avoid:
            combined = f"{cur_avoid}。{avoid_bluff}"
            deliberation_info["avoid"] = _clean_analyzer_note(combined, max_chars=100, field="avoid") or avoid_bluff

    selected_lines = sanitize_memory_candidates(selected_lines, last_assistant_text=last_assistant_text)
    return intent_info, selected_lines, channel_summary, deliberation_info

