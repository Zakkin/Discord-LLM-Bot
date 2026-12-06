"""検索クエリ正規化・固有名詞復元・ファクトチェック可否判定の純粋関数群。"""
from __future__ import annotations

import re
from typing import Any

def _normalize_search_query_slang(query: str) -> str:
    """検索クエリ中の口語・俗語・感情語・罵倒表現を客観的な中立語に正規化または除去する。"""
    if not query:
        return ""
    replacements = [
        (r"双子のガキ", "双子の子供"),
        (r"ガキ(?:ども|達|たち)?", "子供"),
        (r"クソ(?:野郎|ゲー|映画)?", ""),
        (r"\bやつら\b|奴ら", "人々"),
        (r"\bやつ\b|奴", "人"),
    ]
    res = query
    for pat, repl in replacements:
        res = re.sub(pat, repl, res)
    return " ".join(res.split())


def _restore_target_proper_nouns(query: str, target_text: str) -> str:
    """対象文章に含まれるカタカナ固有名詞がクエリ内でわずかに誤字化（タイポ）されている場合に100%厳格に復元する。"""
    if not query or not target_text:
        return query
    target_katakana = set(re.findall(r"[\u30a1-\u30fa\u30fc]{3,}", target_text))
    if not target_katakana:
        return query

    query_tokens = query.split()
    restored_tokens: list[str] = []
    for token in query_tokens:
        token_replaced = token
        katakana_parts = re.findall(r"[\u30a1-\u30fa\u30fc]{3,}", token)
        for kpart in katakana_parts:
            if kpart in target_katakana:
                continue
            for orig in target_katakana:
                if len(kpart) == len(orig) and len(orig) >= 3:
                    diff = sum(1 for c1, c2 in zip(kpart, orig) if c1 != c2)
                    if diff == 1:
                        token_replaced = token_replaced.replace(kpart, orig)
                        break
        restored_tokens.append(token_replaced)
    return " ".join(restored_tokens)


def _preserve_factcheck_vital_terms(query: str, target_text: str) -> str:
    """対象文章に含まれる前提時期（第1期等）やカギ括弧・固有スラング（『かじゅき』等）がクエリから欠落している場合に補完・保持する。"""
    if not target_text:
        return query or ""
    res = query or ""
    tokens = res.split()

    # 1. カギ括弧・引用符で囲まれた語（固有呼称・空耳・ネットミーム等）の保持
    quoted_matches = re.findall(r"[「『\"“]([^「」『\"”\n]{1,30})[」』\"”]", target_text)
    for q_term in quoted_matches:
        q_term_clean = q_term.strip(" 「」『』\"“”'’")
        if q_term_clean and len(q_term_clean) >= 2:
            if not any(q_term_clean.lower() in t.lower() for t in tokens):
                tokens.append(q_term_clean)

    # 2. 前提時期・期数（第1期、第2期、シーズン1、劇場版、無印等）の保持
    period_matches = re.findall(
        r"(?:第?[0-9１-９一二三四五六七八九十]+期|(?:シーズン|Season|season)\s*[0-9１-９]+|第[0-9１-９一二三四五六七八九十]+部|劇場版|無印)",
        target_text,
    )
    for p_term in period_matches:
        p_term_clean = p_term.strip()
        if p_term_clean:
            if not any(p_term_clean in t or t in p_term_clean for t in tokens):
                tokens.append(p_term_clean)

    return " ".join(tokens)


def _fact_check_should_proceed(classification: dict[str, Any] | None) -> bool:
    """検証可能性の分類結果から、ファクトチェックを続行するか決める。

    分類が無い（失敗・無効）場合は続行する（fail-open）。
    checkable が True の場合のみならず、キーが欠けた辞書も続行扱いとする。
    """
    if not isinstance(classification, dict):
        return True
    if "checkable" not in classification:
        return True
    return bool(classification.get("checkable"))

