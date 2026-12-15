"""
web_research/helpers_parts/excerpt.py

用語正規化・クエリ語分割・文分割・簡易IDF・定型文判定・関連パッセージ抜粋抽出関数群。
循環参照を防ぐため親モジュール helpers.py には依存しません。
"""

from __future__ import annotations

import math
from typing import overload

from lib.text_utils import compact_whitespace as _compact_whitespace
from ollama_bot.common.ollama_helpers import truncate_text

from ..config import (
    _ASCII_TERM_RE,
    _BROWSER_BOILERPLATE_PATTERNS,
    _KANJI_TERM_RE,
    _KATAKANA_TERM_RE,
    _QUERY_TERM_RE,
)


def _normalize_candidate_term(term: str) -> str:
    value = _compact_whitespace(term)
    value = value.strip("「」『』\"'()（）[]【】.,!?！？:：")
    return value


def _query_terms(query: str | list[str]) -> list[str]:
    if isinstance(query, (list, tuple, set)):
        raw_queries = list(query)
    else:
        raw_queries = [str(query or "")]

    terms: list[str] = []
    for q in raw_queries:
        for match in _QUERY_TERM_RE.findall(str(q or "")):
            candidate = _normalize_candidate_term(match)
            if len(candidate) <= 1:
                continue
            lowered = candidate.lower()
            if lowered in {term.lower() for term in terms}:
                continue
            terms.append(candidate)
            if len(terms) >= 12:
                break
        if len(terms) >= 12:
            break
    return terms[:12] if len(raw_queries) > 1 else terms[:8]


def _split_into_sentences(text: str) -> list[str]:
    """テキストを句点（。！？\n）で意味のある文に分割する。"""
    normalized = str(text or "").replace("。", "。\n").replace("！", "！\n").replace("？", "？\n")
    sentences: list[str] = []
    for line in normalized.splitlines():
        s = _compact_whitespace(line)
        if len(s) >= 8:
            sentences.append(s)
    return sentences


def _query_term_weight(term: str) -> int:
    """クエリ単語の種類に応じた重要度スコア（カタカナ固有名詞/型番: 6, 漢字熟語: 4, その他: 1）を返す。"""
    t = term.strip()
    if not t:
        return 0
    # カタカナ固有名詞（3文字以上）
    if _KATAKANA_TERM_RE.fullmatch(t) and len(t) >= 3:
        return 6
    # 英数字型番の一致（英字+数字の組み合わせ、または3文字以上の英数）
    if _ASCII_TERM_RE.fullmatch(t) or (any(c.isalnum() for c in t) and (any(c.isdigit() for c in t) or len(t) >= 3)):
        return 6
    # 漢字熟語（2文字以上）
    if _KANJI_TERM_RE.fullmatch(t) and len(t) >= 2:
        return 4
    # ひらがな・一般語
    return 1


@overload
def _calculate_simple_idf(sentences: list[str], terms: str) -> float: ...


@overload
def _calculate_simple_idf(sentences: list[str], terms: list[str]) -> dict[str, float]: ...


def _calculate_simple_idf(
    sentences: list[str],
    terms: list[str] | str,
) -> dict[str, float] | float:
    """各クエリ単語の簡易IDF（逆文書頻度）重みを計算する。

    ページ内で頻出する一般語・サイト内共通語のスコア歪みを抑制し、
    特定の文にのみ出現する識別性の高いキーワードを重視する。
    """
    if isinstance(terms, str):
        t_low = terms.lower().strip()
        n = len(sentences)
        if n == 0 or not t_low:
            return 1.0
        df = sum(1 for s in sentences if t_low in s.lower())
        return max(math.log((n + 1.0) / (df + 1.0)) + 0.5, 0.2)

    n = len(sentences)
    if n == 0:
        return {t: 1.0 for t in terms}

    lowered_sentences = [s.lower() for s in sentences]
    idf_map: dict[str, float] = {}
    for term in terms:
        t_low = term.lower().strip()
        if not t_low:
            idf_map[term] = 1.0
            continue
        df = sum(1 for s in lowered_sentences if t_low in s)
        idf_map[term] = max(math.log((n + 1.0) / (df + 1.0)) + 0.5, 0.2)

    return idf_map


def _looks_like_boilerplate(chunk: str) -> bool:
    lowered = str(chunk or "").lower()
    if any(pattern in lowered for pattern in _BROWSER_BOILERPLATE_PATTERNS):
        return True
    if lowered.count("|") >= 4:
        return True
    return False


def _select_relevant_excerpt(text: str, query: str | list[str], *, max_chars: int = 1600) -> str:
    """スライディングウィンドウパッセージ抽出（前後文脈の包摂と複合スコアリング）。

    文単体ではなく中心文の前後に1文を含めた3文ウィンドウを評価し、
    指示語（これ、その等）を含む文脈の欠落を防止する。
    簡易IDF重み付け（_calculate_simple_idf）により一般語によるスコア歪みを抑制し、
    最終的なパッセージはインデックス順に結合して抽出する。
    """
    sentences = [s for s in _split_into_sentences(text) if not _looks_like_boilerplate(s)]
    if not sentences:
        return truncate_text(_compact_whitespace(text), max_chars)

    query_terms = _query_terms(query)
    if not query_terms:
        packed: list[str] = []
        cur_len = 0
        for s in sentences:
            if cur_len + len(s) + 1 > max_chars:
                break
            packed.append(s)
            cur_len += len(s) + 1
        return " ".join(packed) if packed else truncate_text(sentences[0], max_chars)

    idf_weights = _calculate_simple_idf(sentences, query_terms)
    assert isinstance(idf_weights, dict)

    n = len(sentences)
    scored_windows: list[tuple[float, int, list[int]]] = []
    for i in range(n):
        start_idx = max(0, i - 1)
        end_idx = min(n, i + 2)
        window_indices = list(range(start_idx, end_idx))
        window_text = " ".join(sentences[k] for k in window_indices)
        lowered_window = window_text.lower()

        score = 0.0
        matched_terms: set[str] = set()
        for term in query_terms:
            t_low = term.lower()
            if t_low in lowered_window:
                matched_terms.add(term)
                term_w = float(_query_term_weight(term))
                idf = idf_weights.get(term, 1.0)
                score += term_w * idf

        matched_count = len(matched_terms)
        if matched_count >= 2:
            score += matched_count * 4.0

        if _looks_like_boilerplate(window_text):
            score -= 20.0

        scored_windows.append((score, -start_idx, window_indices))

    # スコア上位順にソート（同点時は start_idx が小さい先頭文を優先）
    scored_windows.sort(key=lambda item: (item[0], item[1]), reverse=True)

    selected_indices: set[int] = set()
    for score, _, indices in scored_windows:
        if score <= 0.0 and selected_indices:
            continue
        candidate_indices = sorted(selected_indices | set(indices))
        total_len = sum(len(sentences[k]) for k in candidate_indices) + max(0, len(candidate_indices) - 1)
        if total_len <= max_chars:
            selected_indices.update(indices)
        elif not selected_indices:
            for idx in indices:
                cand = sorted(selected_indices | {idx})
                cand_len = sum(len(sentences[k]) for k in cand) + max(0, len(cand) - 1)
                if cand_len <= max_chars:
                    selected_indices.add(idx)
            break

    if not selected_indices:
        for i in range(n):
            cand = sorted(selected_indices | {i})
            cand_len = sum(len(sentences[k]) for k in cand) + max(0, len(cand) - 1)
            if cand_len <= max_chars:
                selected_indices.add(i)
            else:
                break

    sorted_indices = sorted(selected_indices)
    extracted = " ".join(sentences[k] for k in sorted_indices)
    return truncate_text(extracted, max_chars)
