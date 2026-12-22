"""
[AI Agent Summary]
長期記憶の抽出、ハルシネーション遮断ガード（項目87）、メモリ検証およびDB保存を担当するモジュール。
This module handles long-term memory extraction, hallucination blocking guards, memory validation, and storage.
"""
from __future__ import annotations

import logging
import re
import time
from typing import Any

from .compat import get_ollama_helpers, json_loads
from .store import MemoryStore
from .types import MemoryRecord
from ollama_bot.common.emotion_helpers import (
    EMOTION_KEYS,
    EMOTION_LABEL_TO_JA,
    build_memory_emotion_tags,
    format_emotion_tags_ja,
)
from ollama_bot.common import ollama_helpers
from harness.agent.memory_manager.extractor_parts.filters import (
    _COMMON_HIRAGANA_TOPIC_WORDS,
    _FACT_CLAIM_MARKERS,
    _GENERIC_MEMORY_USER_RE,
    _MEMORY_HALLUCINATION_STOPWORDS,
    _UNKNOWN_MEANING_RE,
    _UNSAFE_BODY_SHAMING_OR_BANTER_RE,
    _UNSAFE_SEXUAL_OR_LEWD_RE,
    _build_dialogue_source,
    _extract_character_names_from_config,
    _extract_content_meaningful_tokens,
    _get_bot_actor_names,
    _get_unsafe_or_banter_filter_reason,
    _is_assistant_context_line,
    _is_assistant_quote_like,
    _is_bot_only_ungrounded_fact_claim,
    _is_hallucinated_emotion_reason_memory,
    _is_near_duplicate_memory,
    _is_self_referential_memory,
    _is_single_turn_unsafe_or_low_value,
    _is_swapped_user_preference_memory,
    _is_unconfirmed_factcheck_fabrication,
    _is_unsupported_hallucinated_memory,
    _looks_like_noise_memory,
    _memory_content_bigrams,
    _normalize_score,
    _states_unknown_meaning,
    normalize_memory_text,
)
from harness.agent.memory_manager.extractor_parts.actor_and_provenance import (
    _ACTOR_ACTION_PREDICATE_RE,
    _NON_ACTOR_PREDICATE_RE,
    _REPLY_PREFIX_GENERIC_RE,
    _REPLY_PREFIX_QUOTE_RE,
    _SPEAKER_SUFFIX_TAG_RE,
    _SYSTEM_CONTEXT_LINE_RE,
    _TIMESTAMP_PREFIX_RE,
    _build_speaker_subject_regex,
    _classify_memory_provenance,
    _clean_reply_prefix,
    _clean_speaker_label_for_provenance,
    _extract_actor_check_tokens,
    _extract_human_speaker_utterances,
    _extract_provenance_tokens,
    _extract_unquoted_and_quote_spans,
    _find_human_speaker_and_quote,
    _is_actor_attributed_in_sentence,
    _is_ungrounded_actor_attributed_memory,
    _split_sentences_preserving_quotes,
    _token_in_actor_source,
)
from harness.agent.memory_manager.extractor_parts.idempotency import (
    _build_extraction_utterance_key,
    _check_extraction_marker,
    _exact_memory_dedupe_key,
    _has_exact_existing_memory,
    _normalize_extraction_response,
    _record_extraction_marker,
    _safe_marker_log_key,
)

log = logging.getLogger("harness.agent.memory_manager.extractor")
logger = log

_ALLOWED_ASSOCIATED_EMOTIONS = {*(str(key) for key in EMOTION_KEYS), "neutral", "none"}
_ASSOCIATED_EMOTION_ALIASES = {
    **{str(label): key for key, label in EMOTION_LABEL_TO_JA.items()},
    "なし": "none",
    "無し": "none",
    "無": "none",
    "普通": "neutral",
    "平常": "neutral",
}

MEMORY_EXTRACTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "should_store": {"type": "boolean"},
        "memories": {
            "type": "array",
            "maxItems": 4,
            "items": {
                "type": "object",
                "properties": {
                    "memory_type": {"type": "string"},
                    "content": {"type": "string"},
                    "associated_emotion": {"type": "string"},
                    "score": {"type": "number"},
                },
                "required": ["memory_type", "content", "associated_emotion", "score"],
                "additionalProperties": False,
            },
        },
        "training_candidate": {
            "type": "object",
            "properties": {
                "should_keep": {"type": "boolean"},
                "reason": {
                    "type": "string",
                    "description": "保存・学習候補とする理由。主語は曖昧な『ユーザー』ではなく必ず対象のサーバーニックネーム（『〇〇』さん）を用いること",
                },
            },
            "required": ["reason"],
            "additionalProperties": False,
        },
    },
    "required": ["memories"],
    "additionalProperties": False,
}

ALLOWED_MEMORY_TYPES = {
    "user_preference", "preference", "fact", "constraint", "setting", "theme",
    "conversation_theme", "communication_style", "behavioral_principle",
    "location_preference", "recipe", "food",
}

BLOCKED_MEMORY_TYPES = {
    "user", "ai", "ai_response", "user_request", "persona", "personality",
    "guild_id", "channel_id", "user_id", "character", "character_name",
    "dialogue", "conversation", "context",
}


def _is_fallback_reply(cfg: Any, text: str) -> bool:
    t = str(text or "").strip()
    if not t:
        return False
    keys = (
        "OLLAMA_MODEL_TIMEOUT_FALLBACK", "OLLAMA_REASONING_LEAK_FALLBACK",
        "OLLAMA_EMPTY_REPLY_FALLBACK", "OLLAMA_PARROT_FALLBACK",
        "OLLAMA_WEATHER_PLACE_REQUIRED_FALLBACK", "OLLAMA_UNKNOWN_FACT_FALLBACK",
        "OLLAMA_UNCLEAR_INTENT_FALLBACK", "OLLAMA_ROLE_FLIP_FALLBACK",
    )
    return any(t == str(cfg(k, "") or "").strip() for k in keys)


def _is_ignorable_call_error(e: Exception) -> bool:
    name = type(e).__name__
    return any(err in name for err in ("Timeout", "Client", "ServerDisconnected", "OSError", "OllamaJSON", "JSONDecode"))


def _normalize_associated_emotion(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    lowered = text.lower()
    if lowered in _ALLOWED_ASSOCIATED_EMOTIONS:
        return lowered
    return str(_ASSOCIATED_EMOTION_ALIASES.get(text, "") or "").strip().lower()


def _merge_memory_emotion_tags(turn_tags: list[str], associated_emotion: str) -> list[str]:
    merged: list[str] = []
    norm = _normalize_associated_emotion(associated_emotion)
    if norm and norm not in {"neutral", "none"}:
        merged.append(norm)
    for tag in turn_tags:
        t = _normalize_associated_emotion(tag) or str(tag).strip().lower()
        if t and t not in {"neutral", "none"} and t not in merged:
            merged.append(t)
    return merged


def _join_context_lines(
    context_lines: list[str],
    limit: int = 12,
    *,
    max_chars_per_line: int = 200,
    max_total_chars: int = 1200,
) -> str:
    if not context_lines:
        return ""
    helpers = get_ollama_helpers()
    trimmed = helpers.truncate_lines(
        context_lines,
        max_lines=limit,
        max_chars_per_line=max_chars_per_line,
        max_total_chars=max_total_chars,
    )
    return "\n".join(trimmed)


def _persona_from_cfg(cfg: Any) -> str:
    from lib.config_utils import cfg_persona_namespace
    return cfg_persona_namespace(custom_cfg=cfg)


def _resolve_extract_model(cfg: Any) -> str:
    """記憶抽出に使用するモデルを決定する。
    MEMORY_EXTRACT_MODEL 未設定（または空）の場合は、重量級 OLLAMA_MODEL ではなく
    MIDDLE_LLM_MODEL / OLLAMA_MIDDLE_MODEL / SUB_LLM_MODEL 等の軽量・中量モデルを優先フォールバックとする。
    """
    for key in (
        "MEMORY_EXTRACT_MODEL",
        "MIDDLE_LLM_MODEL",
        "OLLAMA_MIDDLE_MODEL",
        "SUB_LLM_MODEL",
        "OLLAMA_SUB_MODEL",
        "OLLAMA_CLASSIFIER_MODEL",
        "OLLAMA_MODEL",
    ):
        val = str(cfg(key, "") or "").strip()
        if val:
            return val
    return ""


async def extract_and_store_memory(
    *,
    cfg: Any,
    store: MemoryStore,
    guild_id: int | None,
    channel_id: int | None,
    user_id: int | None,
    user_text: str,
    assistant_text: str,
    context_lines: list[str],
    emotion_scores: dict[str, float] | None = None,
    emotion_reason: str | None = None,
    user_name: str | None = None,
    user_display_name: str | None = None,
    is_reply_to_other_user: bool = False,
    source_message_id: int | str | None = None,
) -> dict[str, Any] | None:
    if not cfg("MEMORY_ENABLED", True):
        return None

    if not is_reply_to_other_user:
        if "への返信）" in user_text and not ("あなたの" in user_text or "Assistant" in user_text):
            is_reply_to_other_user = True

    helpers = get_ollama_helpers()
    if bool(str(assistant_text or "").strip()) and (
        helpers.looks_like_abnormal_assistant_reply(assistant_text)
        or _is_fallback_reply(cfg, assistant_text)
    ):
        return None

    extract_model = _resolve_extract_model(cfg)
    persona, model = _persona_from_cfg(cfg), extract_model
    utterance_key = _build_extraction_utterance_key(
        guild_id=guild_id,
        channel_id=channel_id,
        user_id=user_id,
        user_text=user_text,
        source_message_id=source_message_id,
    )
    if utterance_key and await _check_extraction_marker(
        store,
        persona=persona,
        utterance_key=utterance_key,
    ):
        log.info(
            "extract_and_store_memory: skipped already-extracted utterance key=%s",
            _safe_marker_log_key(utterance_key),
        )
        return None
    timeout_sec, retries, temperature = float(cfg("MEMORY_EXTRACT_TIMEOUT_SEC", 60.0)), int(cfg("MEMORY_EXTRACT_RETRIES", 2)), float(cfg("MEMORY_EXTRACT_TEMPERATURE", 0.1))
    repeat_penalty = float(cfg("MEMORY_EXTRACT_REPEAT_PENALTY", 1.15) or 1.15)

    context_text = _join_context_lines(
        context_lines,
        limit=int(cfg("MEMORY_EXTRACT_CONTEXT_LINES", cfg("MEMORY_LONG_CONTEXT_LINES", 24)) or 24),
        max_chars_per_line=int(cfg("MEMORY_EXTRACT_CONTEXT_MAX_CHARS_PER_LINE", cfg("MEMORY_LONG_CONTEXT_MAX_CHARS_PER_LINE", 260)) or 260),
        max_total_chars=int(cfg("MEMORY_EXTRACT_CONTEXT_MAX_TOTAL_CHARS", cfg("MEMORY_LONG_CONTEXT_MAX_TOTAL_CHARS", 5000)) or 5000),
    )
    emotion_tags = build_memory_emotion_tags(emotion_scores, max_tags=2, min_score=0.34)
    emotion_text = format_emotion_tags_ja(emotion_tags) or "(なし)"

    char_names = _extract_character_names_from_config()
    primary_char = char_names[0] if char_names else str(cfg("BOT_FIRST_PERSON", "") or "Bot")

    raw_target_name = str(user_display_name or "").strip()
    if not raw_target_name or _GENERIC_MEMORY_USER_RE.match(raw_target_name):
        resolved_name = ""
        if user_id is not None and store is not None and hasattr(store, "get_user_profile"):
            try:
                profile = await store.get_user_profile(guild_id=guild_id or 0, user_id=user_id)
                if profile and profile.get("current_display_name"):
                    disp = str(profile["current_display_name"]).strip()
                    if disp and not _GENERIC_MEMORY_USER_RE.match(disp):
                        resolved_name = disp
            except Exception as e:
                log.debug("store.get_user_profile failed for %s: %r", user_id, e)
        if not resolved_name and user_id is not None:
            try:
                from .user_identity_resolver import resolve_user_display_name
                disp = await resolve_user_display_name(
                    user_id,
                    memory_store=store,
                    default_name=str(user_name or "").strip() or None,
                )
                if disp and not _GENERIC_MEMORY_USER_RE.match(disp):
                    resolved_name = disp
            except Exception as e:
                log.debug("resolve_user_display_name failed for %s: %r", user_id, e)
        if resolved_name:
            raw_target_name = resolved_name
            user_display_name = resolved_name
        elif not raw_target_name:
            raw_target_name = str(user_name or "").strip()

    target_user_label = (
        raw_target_name
        or (f"ユーザー_{user_id}" if user_id is not None else "ユーザー")
    )
    user_id_suffix = f"（ユーザーID: {user_id}）" if user_id is not None else ""

    system_prompt = (
        "あなたは会話から長期記憶候補を抽出する補助AIです。"
        "保存対象は、ユーザーの好みや明示された制約だけでなく、今日話した日常的な話題、気になったこと、盛り上がった何気ない会話の内容も含みます。"
        "『今後また話題に出せそうなこと』であれば積極的に抽出してください。"
        "AI返答に外部調査やURL読解で得た事実・結論・注意点が含まれる場合は、今後も役立つ要点として保存候補にしてください。"
        "ただし保存するのは返答文の丸写しではなく、事実や前提を短く要約した内容だけです。"
        f"【対象ユーザーの明確な呼称ルール】"
        f"今回対話した対象ユーザーは『{target_user_label}』さん{user_id_suffix}です。"
        f"記憶の理由（training_candidate の reason）や記憶内容（memories の content）を記述する際は、主語を曖昧な『ユーザー』『相手』『このユーザー』とせず、必ず対象のサーバーニックネーム（例: 『{target_user_label}』さんが〜、または『{target_user_label}』さんの〜）やユーザーIDを用いて具体的に記述してください。"
        "【抽出件数と重複の厳禁ルール】"
        "1. 抽出する記憶は重要度の高い要点のみ、最大3件まで（通常は1〜2件程度）としてください。無理に多数出力する必要はありません。"
        "2. 同一または類似する内容を重複して出力することは絶対に禁止です。同じ話題・要点は1つの記憶にまとめてください。"
        "【主客・文脈判定の重要ルール】"
        "1. クイズ、当てっこ、連想ゲーム、仮定の話、単なる推測や一問一答の回答を、ユーザー自身の恒久的な好みや属性（food, user_preference等）として誤認して保存してはいけません。"
        "（例: AIの「私の好きなスイーツを当ててみて」に対してユーザーが「チョコミント」と答えた場合、それはクイズの回答であってユーザーの好物ではないため誤認保存しない）"
        f"2. AI自身（{primary_char}、アシスタント、Bot）のキャラクター設定・プロフィール・発言（例: 『{primary_char}は〜である』『AIは〜』等）を、ユーザーの記憶として抽出・保存してはいけません。"
        "3. ユーザーが教えてくれた知識、作品、登場人物・キャラクター、用語、ネットミーム、設定（例: 『ワス先輩』『〇〇という技・効能』等）や、ユーザーが使ったスラング・造語・業界用語（例: 『ゴイスー』＝すごい等）とその意味、それを受け止めて会話した事実は、AI自身のプロフィールではないため、有益な知識・事実（fact または setting）として積極的に保存してください。"
        "4. 【behavioral_principle の厳禁事項】behavioral_principleはユーザーが持つ行動パターンや要望の傾向（例: 『ユーザーは詳しい説明より手短な回答を好む』）に限定されます。"
        "『ユーザーの発言が短い場合は焦りや戸惑いを示す反応を返す』『発言が〇〇の場合AIは〜する』など、AIの返答ポリシー・行動ルール・対応方針をbehavioral_principleとして保存してはなりません。"
        "behavioral_principleはあくまで『このユーザーと対話する際に意識すべきユーザー側の傾向・要望』であり、AIの内部処理や返し方のルールではありません。"
        "5. 【事実の捏造（ハルシネーション）の厳禁】保存する内容は、必ず『ユーザー発言』または『直近文脈における同一ユーザーの発言』、あるいは『AI返答でAIがユーザーに説明した客観的事実』に明記されている内容に限定してください。"
        "ユーザーが発言していないこと、約束していないこと、共有していない情報、および感情や文脈から勝手に想像・補完した架空のエピソード（例: ユーザーが言っていないのに『ユーザーと約束を交わした』『ユーザーが〜を共有した』等）を絶対に捏造して保存してはなりません。"
        "ファクトチェック結果や真偽不明の話題（『根拠は確認できない』『見当たらない』等）に対して、AI自身が推測・口走った背景解説や架空の公式見解（例: 『〇〇の由来は〜公式に…』等）を客観的事実（fact）として捏造保存することは絶対に禁止です。"
        "直近文脈に登場する別ユーザーの発言や行動を、対象ユーザー（最新の発言者）が言ったこと・行ったこととして混同・誤認して保存してはなりません。"
        f"6. 【対話相手本人と会話中の第三者・固有名詞の厳格分離】対話相手（『{target_user_label}』さん）自身が語った趣味・嗜好・推し・主張・感想を、会話の話題に出てきた第三者（他のサーバーメンバーやキャラクター、スレ名等）のものとして主語をすり替えて保存してはなりません。"
        f"また、話題に出た第三者についての噂や話題を、対話相手本人の属性（user_preference等）として誤認して保存してはなりません。誰の好み・主張であるかを厳密に区別してください。"
        f"7. 【AI自身のセリフ・主張からの主客すり替えの厳禁】AI返答でAI自身が主張した意見・好き嫌い・感情・拒絶・マナー（例: 『嫌いですよ』『〜するのが普通』『怖いですから言わないでください』等）を、ユーザー（『{target_user_label}』さん）の好み（preference）や主張として主語をすり替えて抽出・保存することは絶対に禁止です。"
        "ユーザーの嗜好（preference / user_preference）は、必ず【ユーザー発言】においてユーザー自身が表明した内容のみを根拠としてください。"
        "8. 【他者宛て返信（Reply）における主客分離の厳格ルール】"
        "最新の発言が他ユーザーへの返信である場合、返信先のメッセージで議論されていた話題（キャラクター、作品、設定など）は、最新の発言者本人の恒久的な趣味・嗜好（preference / user_preference）ではありません。"
        "単に会話の流れで触れただけの一時的な話題として扱い、対象ユーザー自身のプロフィールとして誤認保存することを固く禁じます。"
        "9. 【AI自身のツッコミ・主観的評価の「事実（fact）化」の厳禁】"
        "AI（アシスタント）側の発言・ツッコミ・主観的評価（例: 『〜と強弁している』『〜という独自解釈をしている』『〜を押し通している』等）を、ユーザーの事実（fact）として抽出・保存することは絶対に禁止します。"
        "ユーザーが明示的に語った自身の属性・経験・好意的な主張のみを抽出し、一時的な雑談の推測や文脈依存の短い相槌・ゲーム実況中の状況説明（例: 『〜が出たくらいじゃないか』等）は長期記憶（fact）として保存しないでください（抽出対象外とすること）。"
        "10. 【行為帰属の厳格ルール】「〜を持ちかけた」「〜を提案した」「〜と言い出した」などの行為は、実際にそれを発言した本人（ユーザーまたはAI）のものとしてのみ保存し、話題の発端がAIの発言である場合にその行為をユーザーの行為として主客逆転して保存してはなりません。"
        "保存してはいけないもの: 数字ID、チャンネル情報、人格名、ロール名、意味のない相槌単体、罵倒、下ネタ、botの口調そのもの、AI自身の属性、AIの返答スタイル・返答ポリシー・行動ルール。"
        "memory_type は許可された種類のみを使ってください。"
        "memories の各要素には associated_emotion を必ず入れてください。"
        "値は joy, anticipation, anger, disgust, sadness, surprise, fear, neutral, none のいずれかです。"
        "会話全体ではなく、その記憶単体にもっとも結びつく感情を選び、特にないなら none にしてください。"
        "score は 0.0 から 1.0 の範囲にしてください。些細な日常会話でも 0.5 以上のスコアをつけてかまいません。"
        "出力は必ずJSONのみで返してください。"
    )

    reply_warning_prompt = (
        f"\n[他者宛て返信（Reply）における主客分離の厳格注意]\n"
        f"※最新の発言は他ユーザーへの返信です。返信先のメッセージで議論されていた話題（キャラクター、作品、設定等）は、最新の発言者（『{target_user_label}』さん）本人の恒久的な趣味・嗜好（preference / user_preference）ではありません。\n"
        f"単に会話の流れで触れただけの一時的な話題として扱い、対象ユーザー自身のプロフィールとして誤認保存することを固く禁じます。\n"
    ) if is_reply_to_other_user else ""

    prompt = (
        f"[対象ユーザー情報]\n"
        f"サーバーニックネーム: 『{target_user_label}』さん{user_id_suffix}\n"
        f"※理由（reason）や記憶（content）の記述には、曖昧な『ユーザー』ではなくこのサーバーニックネーム（『{target_user_label}』さん）を主語に用いてください。\n\n"
        f"[長期記憶として残してよい種類]\n"
        f"{', '.join(sorted(ALLOWED_MEMORY_TYPES))}\n\n"
        f"[保存してはいけない種類]\n"
        f"{', '.join(sorted(BLOCKED_MEMORY_TYPES))}\n\n"
        f"[その時の感情]\n{emotion_text}\n\n"
        f"[associated_emotion のルール]\n"
        f"- 各 memory ごとに、その記憶が結びつく感情を 1 つだけ入れる\n"
        f"- 値は joy / anticipation / anger / disgust / sadness / surprise / fear / neutral / none のどれか\n"
        f"- 迷ったら、その記憶を思い出した時に一番再燃しやすい感情を選ぶ\n\n"
        f"[直近文脈]\n{context_text or '(なし)'}\n\n"
        f"{reply_warning_prompt}"
        f"[ユーザー発言]\n{helpers.truncate_text(user_text, 500)}\n\n"
        f"[AI返答]\n{helpers.truncate_text(assistant_text, 900) or '(なし・未返信)'}\n\n"
        f"[AI返答から保存してよい内容]\n"
        f"- 外部調査・URL読解・Xタイムライン確認で得た事実、結論、注意点\n"
        f"- ユーザーが後で参照しそうな説明済みの話題や共通前提\n"
        f"- ファクトチェック等で『根拠が確認できない』とされた話題について、架空の補足説明や未確認の由来・企業情報などを客観的事実（fact）として保存しないこと\n"
        f"- 返答の言い回しやキャラクター口調そのものは保存しない\n\n"
        f"[主客判定・抽出件数の注意]\n"
        f"- 抽出件数は最大3件まで（1〜3件程度）。無理に多数出す必要はありません。\n"
        f"- 同一または類似する内容を重複して出力することは厳禁です。同じ要点は1つの記憶にまとめてください。\n"
        f"- クイズ・当てっこの回答や単なる推測を、ユーザー自身の嗜好・好物と誤認して保存しないでください。\n"
        f"- AI自身（{primary_char}、Bot）の設定・プロフィール・年齢・職業をユーザーの記憶として保存しないでください。\n"
        f"- ユーザーが教えてくれた知識、登場人物、用語、設定（『ワス先輩』『〇〇の効果』等）はAI自身の属性ではないため、fact や setting として積極的に保存してください。\n"
        f"- 対話相手本人の好み・主張（推し、好きな作品等）と、会話の話題に出てきた第三者（他メンバーやキャラクター、スレ名等）を混同し、主語をすり替えて保存しないでください。\n"
        f"- 【AI自身のセリフ・主張からの主客すり替えの厳禁】AI返答でAI自身が主張した意見・好き嫌い・感情・拒絶・マナー（例: 『嫌いですよ』『〜するのが普通』『怖いですから言わないでください』等）を、ユーザー（『{target_user_label}』さん）の好み（preference）や主張として主語をすり替えて抽出・保存することは絶対に禁止です。\n"
        f"- ユーザーの嗜好（preference / user_preference）は、必ず【ユーザー発言】においてユーザー自身が表明した内容のみを根拠としてください。\n"
        f"- 【他者宛て返信（Reply）における主客分離の厳格ルール】最新の発言が他ユーザーへの返信である場合、返信先のメッセージで議論されていた話題（キャラクター、作品、設定など）は、最新の発言者本人の恒久的な趣味・嗜好（preference / user_preference）ではありません。単に会話の流れで触れただけの一時的な話題として扱い、対象ユーザー自身のプロフィールとして誤認保存することを固く禁じます。\n"
        f"- 【AI自身のツッコミ・主観的評価の「事実（fact）化」の厳禁】AI（アシスタント）側の発言・ツッコミ・主観的評価（例: 『〜と強弁している』『〜という独自解釈をしている』『〜を押し通している』等）を、ユーザーの事実（fact）として抽出・保存することは絶対に禁止します。ユーザーが明示的に語った自身の属性・経験・好意的な主張のみを抽出し、一時的な雑談の推測や文脈依存の短い相槌・ゲーム実況中の状況説明（例: 『〜が出たくらいじゃないか』等）は長期記憶（fact）として保存しないでください（抽出対象外とすること）。\n"
        f"- ユーザーが実際に行っていない約束や同意、共有していない事実を、感情や想像から捏造して保存しないでください。\n"
    )

    prompt += (
        f"- 【第三者の体型・外見揶揄および性的・下ネタ発言の保存厳禁】第三者の体型・外見の揶揄や下品な悪ノリ・下ネタ（『おっぱい』『太っている』等）を客観的事実（fact）や学習候補（training_candidate）として保存することは絶対に禁止です。\n"
    )

    t0_extract = time.perf_counter()
    log.info("extract_and_store_memory: start model=%s elapsed=%.2fs", model, 0.0)

    try:
        if bool(cfg("OLLAMA_LOG_PROMPTS", False)):
            log.info(
                "extract_and_store_memory: model=%s timeout_sec=%s retries=%s prompt=%r",
                model,
                timeout_sec,
                retries,
                helpers.truncate_text(prompt, int(cfg("OLLAMA_LOG_PROMPT_MAX_CHARS", 4000))),
            )
        result = await helpers.call_ollama_json(
            prompt,
            system_prompt=system_prompt,
            think=False,
            schema=MEMORY_EXTRACTION_SCHEMA,
            model=model,
            temperature=temperature,
            repeat_penalty=repeat_penalty,
            timeout_sec=timeout_sec,
            retries=retries,
        )
    except Exception as e:
        is_ignorable_err = _is_ignorable_call_error(e)
        if bool(cfg("OLLAMA_LOG_PROMPTS", False)):
            log_fn = log.warning if is_ignorable_err else log.exception
            log_fn("extract_and_store_memory: call_ollama_json failed model=%s err=%r prompt=%r", model, e, helpers.truncate_text(prompt, int(cfg("OLLAMA_LOG_PROMPT_MAX_CHARS", 4000))))
        else:
            if is_ignorable_err:
                log.warning("extract_and_store_memory: call_ollama_json failed: %r", e)
            else:
                log.exception("extract_and_store_memory: call_ollama_json failed")
        log.info("extract_and_store_memory: completed model=%s elapsed=%.2fs", model, time.perf_counter() - t0_extract)
        return None

    if not isinstance(result, dict):
        log.info("extract_and_store_memory: completed model=%s elapsed=%.2fs", model, time.perf_counter() - t0_extract)
        return None

    _normalize_extraction_response(result)

    if "should_store" not in result or result.get("should_store") is None:
        result["should_store"] = False
        log.info("[memory] schema gate defaulted: key=%s default=False", "should_store")

    tc = result.get("training_candidate")
    if not isinstance(tc, dict):
        result["training_candidate"] = {"should_keep": False, "reason": ""}
        tc = result["training_candidate"]
        log.info("[memory] schema gate defaulted: key=%s default=False", "training_candidate")
    elif "should_keep" not in tc or tc.get("should_keep") is None:
        tc["should_keep"] = False
        log.info("[memory] schema gate defaulted: key=%s default=False", "training_candidate.should_keep")

    if isinstance(tc, dict) and "reason" in tc:
        tc["reason"] = normalize_memory_text(
            str(tc.get("reason") or ""),
            target_user_name=target_user_label,
            target_user_id=user_id,
        )

    user_unsafe_reason = _get_unsafe_or_banter_filter_reason(user_text, memory_type="fact")
    has_unsafe_or_banter = False
    has_hallucinated_memory = False
    stored_count = 0
    save_errors = 0
    if bool(result.get("should_store", False)):
        seen_extracted_contents: set[str] = set()
        seen_exact_keys: set[tuple[str, str]] = set()
        seen_extracted_texts: list[str] = []
        for item in result.get("memories", []) or []:
            try:
                if not isinstance(item, dict):
                    continue
                memory_type = str(item.get("memory_type", "")).strip()
                content = str(item.get("content", "")).strip()
                if content:
                    content = normalize_memory_text(
                        content,
                        target_user_name=target_user_label,
                        target_user_id=user_id,
                    )
                    item["content"] = content
                associated_emotion = _normalize_associated_emotion(item.get("associated_emotion"))
                score = _normalize_score(item.get("score", 0.0))
                if not content or not memory_type:
                    continue
                exact_key = _exact_memory_dedupe_key(memory_type, content)
                if exact_key in seen_exact_keys or content in seen_extracted_contents:
                    log.info(
                        "extract_and_store_memory: skipped exact-duplicate memory in same run type=%s",
                        memory_type,
                    )
                    continue
                if _is_near_duplicate_memory(content, seen_extracted_texts):
                    log.warning("extract_and_store_memory: skipped near-duplicate memory content=%r", content)
                    continue
                if memory_type in BLOCKED_MEMORY_TYPES:
                    continue
                if memory_type not in ALLOWED_MEMORY_TYPES:
                    continue
                if _looks_like_noise_memory(content):
                    continue
                if _is_assistant_quote_like(content, assistant_text, user_text=user_text):
                    continue
                unsafe_reason = _get_unsafe_or_banter_filter_reason(content, memory_type=memory_type)
                if memory_type == "fact" and not unsafe_reason and user_unsafe_reason:
                    unsafe_reason = user_unsafe_reason
                if unsafe_reason or _is_single_turn_unsafe_or_low_value(content, memory_type=memory_type):
                    has_unsafe_or_banter = True
                    logger.info("Skipped memory/training candidate due to unsafe/banter filter: reason=%s", unsafe_reason or "unsafe_or_low_value")
                    continue
                if _is_swapped_user_preference_memory(
                    content,
                    user_text=user_text,
                    assistant_text=assistant_text,
                    context_lines=context_lines,
                    memory_type=memory_type,
                    is_reply_to_other_user=is_reply_to_other_user,
                    target_user_name=target_user_label,
                ):
                    has_hallucinated_memory = True
                    log.warning("extract_and_store_memory: skipped swapped user preference memory content=%r", content)
                    continue
                if _is_hallucinated_emotion_reason_memory(
                    content,
                    emotion_reason,
                    user_text=user_text,
                    assistant_text=assistant_text,
                    context_lines=context_lines,
                ):
                    has_hallucinated_memory = True
                    log.warning("extract_and_store_memory: skipped emotion_reason hallucinated memory content=%r", content)
                    continue
                if _is_unsupported_hallucinated_memory(
                    content,
                    user_text=user_text,
                    assistant_text=assistant_text,
                    context_lines=context_lines,
                    memory_type=memory_type,
                    target_user_name=target_user_label,
                ):
                    has_hallucinated_memory = True
                    log.warning("extract_and_store_memory: skipped unsupported hallucinated memory content=%r", content)
                    continue
                if _is_unconfirmed_factcheck_fabrication(
                    content,
                    assistant_text=assistant_text,
                    context_lines=context_lines,
                    memory_type=memory_type,
                ):
                    has_hallucinated_memory = True
                    log.warning("extract_and_store_memory: skipped unconfirmed factcheck fabrication memory content=%r", content)
                    continue
                if _is_ungrounded_actor_attributed_memory(
                    content,
                    user_text=user_text,
                    assistant_text=assistant_text,
                    context_lines=context_lines,
                    target_user_name=target_user_label,
                ):
                    has_hallucinated_memory = True
                    log.warning("extract_and_store_memory: skipped ungrounded actor-attributed memory content=%r", content)
                    continue
                if memory_type in ("fact", "setting") and _states_unknown_meaning(content):
                    log.warning("extract_and_store_memory: skipped unknown-meaning memory content=%r", content)
                    continue

                raw_prov_enabled = cfg("MEMORY_PROVENANCE_ENABLED", True)
                provenance_enabled = (
                    raw_prov_enabled.strip().lower() in ("1", "true", "yes", "on")
                    if isinstance(raw_prov_enabled, str)
                    else bool(raw_prov_enabled)
                )
                quote_max_chars = int(cfg("MEMORY_PROVENANCE_QUOTE_MAX_CHARS", 120) or 120)

                source_kind: str | None = None
                source_speaker: str | None = None
                source_quote: str | None = None
                if provenance_enabled:
                    source_kind, source_speaker, source_quote = _classify_memory_provenance(
                        content,
                        user_text=user_text,
                        assistant_text=assistant_text,
                        context_lines=context_lines,
                        target_user_name=target_user_label,
                        quote_max_chars=quote_max_chars,
                    )
                    if _is_bot_only_ungrounded_fact_claim(
                        content,
                        memory_type=memory_type,
                        source_kind=source_kind,
                        target_user_name=target_user_label,
                    ):
                        has_hallucinated_memory = True
                        log.warning(
                            "extract_and_store_memory: skipped bot_only ungrounded fact memory content=%r",
                            content,
                        )
                        continue

                if await _has_exact_existing_memory(
                    store,
                    persona=persona,
                    guild_id=guild_id,
                    user_id=user_id,
                    memory_type=memory_type,
                    content=content,
                ):
                    log.info(
                        "extract_and_store_memory: skipped exact-duplicate existing memory type=%s",
                        memory_type,
                    )
                    seen_exact_keys.add(exact_key)
                    continue

                embed_model = str(cfg("OLLAMA_EMBED_MODEL", ""))
                mem_embedding = None
                if embed_model:
                    mem_embedding = await helpers.call_ollama_embeddings(content, model=embed_model)

                add_kwargs: dict[str, Any] = {
                    "persona": persona,
                    "guild_id": guild_id,
                    "channel_id": channel_id,
                    "user_id": user_id,
                    "memory_type": memory_type,
                    "content": content,
                    "score": score,
                    "emotion_tags": _merge_memory_emotion_tags(emotion_tags, associated_emotion),
                    "embedding": mem_embedding,
                }
                if provenance_enabled and source_kind is not None:
                    add_kwargs["source_kind"] = source_kind
                    add_kwargs["source_speaker"] = source_speaker
                    add_kwargs["source_quote"] = source_quote

                try:
                    await store.add_memory(**add_kwargs)
                except TypeError:
                    # モックstore等が新引数未対応の場合の後方互換フォールバック
                    for k in ("source_kind", "source_speaker", "source_quote"):
                        add_kwargs.pop(k, None)
                    await store.add_memory(**add_kwargs)
                stored_count += 1
                seen_exact_keys.add(exact_key)
                seen_extracted_contents.add(content)
                seen_extracted_texts.append(content)
            except Exception:
                save_errors += 1
                log.exception("extract_and_store_memory: add_memory failed item=%r", item)

    tc_cand = result.get("training_candidate")
    tc_unsafe_reason = None
    if isinstance(tc_cand, dict):
        tc_reason_str = str(tc_cand.get("reason") or "")
        tc_unsafe_reason = _get_unsafe_or_banter_filter_reason(tc_reason_str, memory_type="fact")

    if has_unsafe_or_banter or user_unsafe_reason or tc_unsafe_reason:
        result["has_unsafe_or_banter"] = True
        if isinstance(tc_cand, dict):
            if bool(tc_cand.get("should_keep")):
                tc_cand["should_keep"] = False
                logger.info(
                    "Skipped memory/training candidate due to unsafe/banter filter: reason=%s",
                    user_unsafe_reason or tc_unsafe_reason or "unsafe_memory_extracted",
                )

    if has_hallucinated_memory:
        result["has_hallucinated_memory"] = True
        tc_cand = result.get("training_candidate")
        if isinstance(tc_cand, dict):
            tc_cand["should_keep"] = False

    if utterance_key and save_errors == 0:
        await _record_extraction_marker(
            store,
            persona=persona,
            utterance_key=utterance_key,
            guild_id=guild_id,
            channel_id=channel_id,
            user_id=user_id,
            stored_count=stored_count,
        )

    log.info(
        "extract_and_store_memory: completed model=%s elapsed=%.2fs",
        model,
        time.perf_counter() - t0_extract,
    )
    return result


_PASSIVE_CANDIDATE_PATTERNS = re.compile(
    r'(?:'
    r'食べ(?:たい|よう|た|てる|ます|る|行(?:く|こう|った))|'
    r'飲(?:みたい|もう|んだ|んでる)|'
    r'飯|ごはん|昼飯|夕飯|朝飯|ステーキ|ラーメン|寿司|お刺身|そば|蕎麦|うどん|カレー|パン|パスタ|肉|魚|ピザ|スイーツ|お菓子|デザート|晩酌|酒|'
    r'今日(?:は|も)|明日(?:は|も)|今から|これから|後で|あとで|'
    r'買っ(?:た|てきた|ちゃった|たよ)|買おう|'
    r'行く(?:か|予定|つもり|ぞ)?|行っ(?:てくる|てきた|た)|出かけ(?:る|てくる)|帰っ(?:た|てきた|てる)|'
    r'見(?:た|てくる|てる)|観(?:た|てくる|てる)|遊(?:んだ|んでる)|'
    r'始め(?:た|る)|終わっ(?:た|たよ)|作っ(?:た|てる)|やっ(?:た|てる)|'
    r'して(?:る|きた|おく|みよう)|しようかな|することにした|決めた|'
    r'好(?:き|物)|嫌い|苦手|欲しい|ハマっ(?:てる|た)|推し|気になっ(?:てる|た)|予定|計画'
    r')'
)


def _is_passive_memory_candidate(text: str) -> bool:
    clean = re.sub(r'<@!?\d+>', '', str(text or "")).strip()
    clean = re.sub(r'https?://\S+', '', clean).strip()
    clean = re.sub(r'<a?:\w+:\d+>', '', clean).strip()
    meaningful = re.sub(r'[\s\[\]【】、。！？!?,.〜～…「」『』"\'“”\(\)（）\-_/\\#@:;~wW草笑]+', '', clean)
    if len(meaningful) < 6:
        return False
    if re.fullmatch(r'[wW草笑kK\s\.\!\?！？〜～]+', clean):
        return False
    return bool(_PASSIVE_CANDIDATE_PATTERNS.search(clean))


async def maybe_extract_passive_channel_memory(
    *,
    cfg: Any,
    store: Any,
    guild_id: int | None,
    channel_id: int | None,
    user_id: int | None,
    user_text: str,
    context_lines: list[str],
    user_name: str | None = None,
    user_display_name: str | None = None,
    source_message_id: int | str | None = None,
) -> bool:
    """未返信メッセージ群から軽量ルールに合致する発言（食事・行動宣言・好み等）を受動的に長期記憶へ抽出・保存する。"""
    if not cfg("MEMORY_ENABLED", True):
        return False

    if not _is_passive_memory_candidate(user_text):
        return False

    try:
        extract_kwargs: dict[str, Any] = {
            "cfg": cfg,
            "store": store,
            "guild_id": guild_id,
            "channel_id": channel_id,
            "user_id": user_id,
            "user_text": user_text,
            "assistant_text": "",
            "context_lines": context_lines,
            "user_name": user_name,
            "user_display_name": user_display_name,
        }
        if source_message_id is not None:
            extract_kwargs["source_message_id"] = source_message_id
        result = await extract_and_store_memory(**extract_kwargs)
        if isinstance(result, dict) and result.get("should_store"):
            memories = result.get("memories") or []
            return bool(memories)
        return False
    except Exception as e:
        if _is_ignorable_call_error(e):
            log.warning("maybe_extract_passive_channel_memory: failed: %r", e)
        else:
            log.exception("maybe_extract_passive_channel_memory: failed")
        return False


