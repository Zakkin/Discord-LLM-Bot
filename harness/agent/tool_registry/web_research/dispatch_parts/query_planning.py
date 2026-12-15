"""
web_research/dispatch_parts/query_planning.py

現在日時コンテキスト生成・話者名クエリサニタイザ・観察要約プロンプト構築・既知語キャッシュ記録補助。
循環参照を防ぐため親モジュール dispatch.py には依存しません。
"""

from __future__ import annotations

import logging
import re
from typing import Any

from ollama_bot.common.ollama_helpers import truncate_text
from ..helpers import (
    _compact_whitespace,
    _looks_like_context_term_reference,
    _remember_known_term,
    extract_explicit_research_term,
    extract_named_term_candidates,
)

log = logging.getLogger("ollama_bot.common.web_research")

_QUERY_PROMPT_EXAMPLE_TERMS: tuple[str, ...] = ("かじゅき",)


def build_current_datetime_context() -> str:
    """サーバの現在日時コンテキスト文字列を生成する。"""
    from lib.date_utils import now_jst
    now = now_jst()
    return (
        f"【現在日時コンテキスト】 現在のサーバ時刻は {now.year}年{now.month}月{now.day}日 です。\n"
        f"（※ {now.year}年などの記述は未来の架空日付ではなく現在の有効な日付です）"
    )


def _extract_context_speaker_labels(context: str) -> set[str]:
    """補助文脈から発言者の表示名・ラベルを抽出する。"""
    if not context:
        return set()
    speakers: set[str] = set()
    for line in context.splitlines():
        line = line.strip()
        if not line:
            continue
        has_leading_bracket = bool(re.match(r"^\[[^\]]+\]", line))
        # 行頭の角括弧グループ（時刻 [01:15] や連続する [>>...] 等）をすべて除去
        cleaned = re.sub(r"^(?:\[[^\]]+\]\s*)+", "", line)
        if not cleaned:
            continue
        # 名前の後に返信注記 [>>...] / [独立発言] / (...) / （...） が続く形式と従来形式に対応
        # URLスキーム (http:// 等) や時刻表記 (12:30) への誤爆は除外する
        if has_leading_bracket or re.search(r"\[[^\]]*\]\s*[:：]", cleaned):
            m = re.match(
                r"^([^\[:：\n]{1,48}?)(?:\s*(?:\[[^\]]*\]|[\(（][^\)）]*[\)）]))*\s*(?:(?<!\d)[:：]|[:：](?!\d))(?!//)",
                cleaned,
            )
        else:
            m = re.match(
                r"^([^\s:：()（）\[\]]+)(?:\s*(?:\[[^\]]*\]|[\(（][^\)）]*[\)）]))*\s*(?:(?<!\d)[:：]|[:：](?!\d))(?!//)",
                cleaned,
            )
        if m:
            spk = m.group(1).strip()
            if spk and len(spk) >= 2 and not spk.isdigit():
                speakers.add(spk)
    return speakers


def _sanitize_browser_search_queries(
    queries: list[str],
    user_text: str,
    context: str,
) -> list[str]:
    """生成された検索クエリから、user_text に出現しない話者名・文脈ラベル・プロンプト例示語を除去する。"""
    if not queries:
        return []

    user_text_lower = user_text.lower()
    stop_terms: set[str] = set()

    # 1. context 由来の話者名
    context_speakers = _extract_context_speaker_labels(context)
    for spk in context_speakers:
        if spk.lower() not in user_text_lower:
            stop_terms.add(spk)

    # 2. 定番の役割ラベル
    for default_role in ("assistant", "system", "user", "bot", "speaker"):
        if default_role not in user_text_lower:
            stop_terms.add(default_role)

    # 3. プロンプト例示語（user_text になければ除去）
    for ex in _QUERY_PROMPT_EXAMPLE_TERMS:
        if ex.lower() not in user_text_lower:
            stop_terms.add(ex)

    if not stop_terms:
        return queries

    stop_terms_lower = {st.lower() for st in stop_terms}
    partial_terms = sorted((st for st in stop_terms if len(st) >= 2), key=len, reverse=True)
    partial_patterns: list[re.Pattern[str]] = []
    for st in partial_terms:
        if re.fullmatch(r"[A-Za-z0-9_]+", st):
            partial_patterns.append(
                re.compile(rf"(?<![A-Za-z0-9_]){re.escape(st)}(?![A-Za-z0-9_])", re.IGNORECASE)
            )
        else:
            partial_patterns.append(re.compile(re.escape(st), re.IGNORECASE))

    phrase_patterns: list[re.Pattern[str]] = [
        re.compile(rf"(?<!\S)[^\s]*{re.escape(st)}[^\s]*", re.IGNORECASE)
        for st in partial_terms
        if any(ch.isspace() for ch in st)
    ]

    strip_chars = " \"'「」『』()（）[]【】:："
    edge_punct = strip_chars + ",、。・-_/\\!！?？~〜`’”"
    honorific_re = re.compile(
        r"^(?:"
        r"(?:ニキ|ネキ|アニキ|アネキ|さん|くん|君|ちゃん|氏|様|さま|殿|先輩|後輩|先生|師匠|博士|教授|たん|ちん|っち|はん|"
        r"san|kun|chan|sama|senpai|niki|neki)+"
        r"(?:たち|達|ら|共|ども)?"
        r"(?:[のがをはにへでとやも]|って|とは|から|まで|より|です|ます)?|"
        r"(?:たち|達|って|とは|とか|など|への|での|には|では)|"
        r"'?s"
        r")$",
        re.IGNORECASE,
    )

    def _clean_token(tok: str) -> tuple[str | None, bool]:
        stripped = tok.strip(strip_chars)
        if tok.lower() in stop_terms_lower or (stripped and stripped.lower() in stop_terms_lower):
            return None, True

        remainder = tok
        matched_partial = False
        for pat in partial_patterns:
            new_rem, count = pat.subn("", remainder)
            if count > 0:
                remainder = new_rem
                matched_partial = True

        if not matched_partial:
            return tok, False

        remainder = re.sub(r"\(\)|（）|\[\]|「」|『』", "", remainder)
        cleaned_rem = remainder.strip(edge_punct)
        if not cleaned_rem or len(cleaned_rem) <= 1:
            return None, True
        if honorific_re.fullmatch(cleaned_rem):
            return None, True
        if cleaned_rem.lower() in stop_terms_lower:
            return None, True
        # 残りが通常語になる場合（例: 話者「さくら」に対する「さくらんぼ」）は誤削りを避けて元トークンを保持する
        return tok, False

    sanitized_queries: list[str] = []
    for original_query in queries:
        work_q = original_query
        phrase_changed = False
        for p_pat in phrase_patterns:
            rebuilt: list[str] = []
            last_idx = 0
            for m in p_pat.finditer(work_q):
                rebuilt.append(work_q[last_idx:m.start()])
                kept, changed = _clean_token(m.group(0))
                if changed:
                    phrase_changed = True
                if kept is not None:
                    rebuilt.append(kept)
                last_idx = m.end()
            if last_idx > 0:
                rebuilt.append(work_q[last_idx:])
                work_q = "".join(rebuilt)

        cleaned_tokens: list[str] = []
        token_changed = False
        for tok in work_q.split():
            kept, changed = _clean_token(tok)
            if changed:
                token_changed = True
            if kept is not None:
                cleaned_tokens.append(kept)

        if phrase_changed or token_changed:
            cleaned_query = " ".join(cleaned_tokens).strip()
            if cleaned_query != original_query:
                log.info("[web_research] sanitized query: %r -> %r", original_query, cleaned_query)
        else:
            cleaned_query = original_query.strip()

        if cleaned_query and cleaned_query not in sanitized_queries:
            sanitized_queries.append(cleaned_query)

    return sanitized_queries


def _build_browser_observation_prompt(query: str, context: str, sources: list[dict[str, Any]]) -> str:
    dt_context = build_current_datetime_context()
    source_blocks: list[str] = []
    for idx, source in enumerate(sources, start=1):
        source_blocks.append(
            f"[{idx}] タイトル: {source.get('title') or '(なし)'}\n"
            f"URL: {source.get('url') or '(なし)'}\n"
            f"検索抜粋: {truncate_text(str(source.get('snippet') or ''), 240)}\n"
            f"本文観測: {truncate_text(str(source.get('content_text') or source.get('content_excerpt') or ''), 1800)}"
        )
    return (
        f"{dt_context}\n\n"
        "以下はブラウザで観測したWeb調査メモです。\n"
        "後段の会話モデルが事実に基づいて正確に回答できるよう、単なる1文のあらすじに丸めず、以下の要素を具体名を落とさずに構造的にまとめてください:\n"
        "- ① 時期・作品名・登場枠などの前提事実\n"
        "- ② 行動や事象の理由・経緯・段階的な因果関係（なぜそうなったのか）\n"
        "- ③ 話題となった特有のエピソードや俗称・空耳・ネットスラングの真偽や位置づけ\n"
        "事実の断定は観測できた範囲に限り、情報が不足している場合のみ insufficient=true とし、その理由を insufficiency_reason に60文字以内で簡潔に書いてください（insufficient=false の場合は必ず空文字 \"\" にしてください）。\n\n"
        "【検索クエリ】\n"
        f"{query or '(なし)'}\n\n"
        "【補助文脈】\n"
        f"{truncate_text(_compact_whitespace(context), 500) or '(なし)'}\n\n"
        "【観測メモ】\n"
        f"{chr(10).join(source_blocks) if source_blocks else '(なし)'}"
    )


def _extract_primary_candidate_term(
    user_text: str,
    query: str = "",
    *,
    context: str = "",
    candidate_term: str = "",
    prefer_query: bool = False,
) -> str:
    """調査対象テキストや確定クエリから既知語キャッシュ用の主たる候補語を抽出する。"""
    explicit_candidate = str(candidate_term or "").strip()
    if explicit_candidate:
        return explicit_candidate

    user_str = str(user_text or "").strip()
    query_str = str(query or "").strip()
    ordered_texts = (query_str, user_str) if prefer_query else (user_str, query_str)

    for text in (user_str, query_str):
        if not text:
            continue
        explicit = extract_explicit_research_term(text)
        if explicit:
            return explicit

    for text in ordered_texts:
        if not text:
            continue
        named = extract_named_term_candidates(text)
        if named:
            return named[0]

    ctx_str = str(context or "").strip()
    if ctx_str and user_str and _looks_like_context_term_reference(user_str):
        explicit_ctx = extract_explicit_research_term(ctx_str)
        if explicit_ctx:
            return explicit_ctx
        named_ctx = extract_named_term_candidates(ctx_str)
        if named_ctx:
            return named_ctx[0]

    return ""


def _record_dispatch_known_term(
    user_text: str,
    query: str = "",
    *,
    context: str = "",
    candidate_term: str = "",
    prefer_query: bool = False,
) -> None:
    """調査実行の入口で、結果の成否によらず主たる候補語を既知語キャッシュへ記録する。"""
    term = _extract_primary_candidate_term(
        user_text,
        query,
        context=context,
        candidate_term=candidate_term,
        prefer_query=prefer_query,
    )
    if term:
        _remember_known_term(term)
