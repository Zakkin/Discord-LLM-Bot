"""事前分析で用いる記憶選択・フィルタリング・入力トリム関数群。"""
from __future__ import annotations

import logging
import re
from typing import Any

from ollama_bot.common import ollama_helpers
from ollama_bot.common.config_helpers import cfg
from ..budget import sanitize_memory_candidates
from .detectors import _EXTERNAL_URL_RE

log = logging.getLogger("harness.agent.prompt_manager.analyzer")

def _should_skip_memory_selection(
    *,
    current_user_text: str,
    last_assistant_text: str,
    memory_lines: list[str],
    channel_summary: str | None,
    preferred_emotion_tags: list[str] | None = None,
) -> bool:
    text = (current_user_text or "").strip()
    if not text:
        return True
    if re.fullmatch(r"（[^（）\n]{1,120}への返信）", text):
        return True
    if not memory_lines and not channel_summary:
        return True

    effective_text = re.sub(r"^（[^（）\n]{1,120}への返信）[\s\n]*", "", text).strip()
    if not effective_text:
        return True

    compact = "".join(effective_text.split())
    short_threshold = int(cfg("OLLAMA_MEMORY_SELECTION_SKIP_MAX_CHARS", 90) or 90)
    if len(compact) > short_threshold:
        return False

    if any(token in effective_text for token in ("?", "？", "http://", "https://")):
        return False
    if "\n" in effective_text:
        return False

    casual_markers = (
        "おはよ", "こんにちは", "こんばんは", "ただいま", "おやすみ",
        "眠い", "ねむ", "疲れ", "つかれ", "しんど", "だる", "暇",
        "ありがとう", "草", "w", "笑", "なんで", "ほんと", "マジ", "まじ",
        "了解", "りょ", "うける", "やば", "かわいい", "可愛い", "かわよ",
        "それな", "たすかる", "助かる", "えらい", "すごい", "すげ", "うけた",
        "昼ごはん", "昼ご飯", "昼飯", "昼食", "ランチ", "朝ごはん", "朝ご飯",
        "朝飯", "晩ごはん", "晩ご飯", "晩飯", "夕飯", "夜ごはん", "夜ご飯",
        "何食べ", "食おう", "食べよう", "食べよ", "腹減", "おなかすいた", "お腹すいた",
        "消せ", "やめろ", "やめて", "ダメ", "だめ", "無理", "むり",
        "なるほど", "たしかに", "確かに", "そうなんだ", "そうなん",
        "うん", "はい", "そうそう", "へえ", "ほーん",
    )
    if any(marker in effective_text for marker in casual_markers):
        return True

    emotion_hook_active = any(str(tag).strip() for tag in (preferred_emotion_tags or []))
    if emotion_hook_active:
        return "http://" in effective_text or "https://" in effective_text

    return False


def _filter_memories_matching_user_text(
    memories: list[str],
    user_text: str,
    context_text: str = "",
) -> list[str]:
    """ユーザー発言（および会話文脈）に明示的に含まれるキーワードと一致する記憶のみを抽出する。"""
    clean_text = _EXTERNAL_URL_RE.sub("", f"{user_text or ''}\n{context_text or ''}".strip())
    tokens = set(
        re.findall(
            r"[A-Za-z0-9_]{2,}|[\u30A0-\u30FFー]{2,}|[\u4E00-\u9FFF]{2,}|[\u4E00-\u9FFF][\u3040-\u309F]{1,4}",
            clean_text,
        )
    )
    stop_tokens = {
        "これ", "それ", "あれ", "どれ", "見て", "みて", "どう", "なに", "何",
        "この", "その", "あの", "どの", "よう", "こと", "もの", "ため",
        "http", "https", "com", "net", "org", "www", "live", "app",
        "覚えて", "おぼえて", "記憶して", "ください",
    }
    meaningful_tokens = {t for t in tokens if t.lower() not in stop_tokens and len(t) >= 2}
    if not meaningful_tokens:
        return []

    matched: list[str] = []
    for mem in memories:
        if any(token in mem for token in meaningful_tokens):
            matched.append(mem)
            continue
        subject = mem.split(":", 1)[0].split("：", 1)[0].strip()
        subject = re.sub(r"^\[[^\]]+\]\s*", "", subject).strip()
        if len(subject) >= 2 and subject in clean_text:
            matched.append(mem)

    return matched


def _post_filter_selected_memories(
    selected_memories: list[str],
    user_text: str,
    last_assistant_text: str = "",
    *,
    mentioned_users: list[dict[str, Any]] | None = None,
) -> list[str]:
    """Middle LLMが選定した記憶から、教示文やメンバー言及時、無関係な全選択ハルシネーション等の記憶を除外する。"""
    if not selected_memories:
        return []

    from harness.agent.tool_registry.web_research.helpers import looks_like_user_teaching_or_definition

    is_teaching = looks_like_user_teaching_or_definition(user_text)
    has_mentioned_users = bool(mentioned_users)

    # 1. 教示文またはサーバーメンバー言及時：
    # ユーザーは特定の人や知識について話しているため、直接キーワードが一致しない過去の外部話題は除外する
    if is_teaching or has_mentioned_users:
        clean_user = _EXTERNAL_URL_RE.sub("", user_text or "").strip()
        matched = _filter_memories_matching_user_text(selected_memories, clean_user, last_assistant_text)
        if not matched:
            log.info(
                "[prompt-manager] Filtered out irrelevant memories during teaching/member mention: %s",
                selected_memories,
            )
        return matched

    # 2. 質問・意見求め（「〜どう思う」「〜とは」「〜って何」等）での全選択ハルシネーション対策：
    # 複数記憶が選ばれているが、ユーザー発言のキーワードがどの記憶にも一切含まれていない場合、
    # 直前の別話題（ワス等）の引きずり汚染を防ぐため安全にフィルタする
    is_inquiry = any(marker in user_text for marker in ("どう思う", "って何", "とは", "知ってる", "誰", "どこ"))
    if is_inquiry and len(selected_memories) >= 2:
        clean_user = _EXTERNAL_URL_RE.sub("", user_text or "").strip()
        matched = _filter_memories_matching_user_text(selected_memories, clean_user, last_assistant_text)
        if not matched:
            # 1つも一致しない場合は、LLMが直前話題の記憶を丸ごと引きずった可能性が高い
            log.info(
                "[prompt-manager] Filtered out ungrounded memory carryover during inquiry: %s",
                selected_memories,
            )
            return []
        selected_memories = matched

    # 3. 質問・意見照会におけるメタ記憶（「意味や文脈は不明」「質問した」等）の除外：
    # 実態記憶（エピソード・出来事）が共存している場合、メタ記憶を除外して実態記憶のみを残す
    from harness.agent.tool_registry.web_research.topic_investigation import is_meta_or_confused_memory
    if is_inquiry or has_mentioned_users:
        substantive = [m for m in selected_memories if not is_meta_or_confused_memory(m)]
        if substantive:
            return sanitize_memory_candidates(substantive, last_assistant_text=last_assistant_text)

    # 通常の雑談では、LLMの意味的な連想（パチンコ ⇔ 賭け話等）を尊重する
    return sanitize_memory_candidates(selected_memories, last_assistant_text=last_assistant_text)


def _sanitize_interleaved_tangent_topic_origin(
    topic_origin: str,
    *,
    current_user_text: str,
    context_lines: list[str] | None,
) -> str:
    """直前1行が別ユーザーの無関係な単発話題（例: 時岡リメイク）であり、最新発言がそれ以前の継続話題（例: NAI/ComfyUI）への言及である場合、
    topic_origin に直前1行の無関係語彙が混入（キメラ化）していたら除去・先行文脈へ補正する。
    """
    origin = str(topic_origin or "").strip()
    if not origin or not context_lines or len(context_lines) < 2:
        return origin

    from ..thread_tracker import _extract_message_topic_keywords, _extract_thread_topic_label

    user_kws = _extract_message_topic_keywords(current_user_text)
    if not user_kws:
        return origin

    last_line = str(context_lines[-1] or "").strip()
    last_body = last_line.split(":", 1)[1].strip() if ":" in last_line else last_line
    last_kws = _extract_message_topic_keywords(last_body)

    # 最新発言と直前1行にキーワード重複があるなら、直前1行の続きなのでそのまま
    if user_kws & last_kws:
        return origin

    # それ以前の履歴行（context_lines[:-1]）で最新発言とキーワード（同義語含む）が一致する行を探す
    matched_earlier_bodies: list[str] = []
    for line in context_lines[:-1]:
        line_str = str(line or "").strip()
        body = line_str.split(":", 1)[1].strip() if ":" in line_str else line_str
        line_kws = _extract_message_topic_keywords(body)
        if user_kws & line_kws:
            matched_earlier_bodies.append(body)

    if not matched_earlier_bodies:
        return origin

    # origin の中に直前1行固有のキーワード（例: 時岡、リメイク、ホラーゲー）が混入しているかチェック
    origin_kws = _extract_message_topic_keywords(origin)
    earlier_all_kws = _extract_message_topic_keywords(" ".join(matched_earlier_bodies))
    tangent_only_kws = last_kws - user_kws - earlier_all_kws
    if tangent_only_kws and (origin_kws & tangent_only_kws):
        reconstructed = _extract_thread_topic_label(matched_earlier_bodies + [current_user_text])
        new_origin = f"{reconstructed}についての話題" if reconstructed and reconstructed != "雑談" else ""
        log.info(
            "[prompt-manager] Sanitized chimera topic_origin polluted by interleaved tangent: %r -> %r",
            origin,
            new_origin,
        )
        return new_origin

    return origin


def _trim_pre_reply_analyzer_inputs(
    *,
    current_user_text: str,
    last_assistant_text: str,
    memory_lines: list[str],
) -> tuple[str, str, list[str]]:
    trimmed_user_text = ollama_helpers.truncate_text(
        current_user_text or "",
        max(int(cfg("OLLAMA_INTENT_ANALYZER_USER_MAX_CHARS", 260) or 260), 80),
    )
    trimmed_last_assistant_text = ollama_helpers.truncate_text(
        last_assistant_text or "",
        max(int(cfg("OLLAMA_INTENT_ANALYZER_LAST_ASSISTANT_MAX_CHARS", 180) or 180), 60),
    )
    sanitized_memories = sanitize_memory_candidates(memory_lines, last_assistant_text=last_assistant_text)
    trimmed_memory_lines = ollama_helpers.truncate_lines(
        sanitized_memories,
        max_lines=max(int(cfg("OLLAMA_INTENT_ANALYZER_MEMORY_MAX_LINES", 4) or 4), 1),
        max_chars_per_line=max(int(cfg("OLLAMA_INTENT_ANALYZER_MEMORY_MAX_CHARS_PER_LINE", 180) or 180), 80),
        max_total_chars=max(int(cfg("OLLAMA_INTENT_ANALYZER_MEMORY_MAX_TOTAL_CHARS", 520) or 520), 160),
    )
    return trimmed_user_text, trimmed_last_assistant_text, trimmed_memory_lines
