"""
web_research/dispatch_parts/source_ranking.py

検索候補ソースの品質評価・優先順位付け・コンテンツ有無フィルタ・RRF マージ。
循環参照を防ぐため親モジュール dispatch.py には依存しません。
"""

from __future__ import annotations

import logging
import re
from typing import Any

from ..helpers import (
    _is_noise_domain,
    _is_trusted_fact_domain,
    _query_terms,
)

log = logging.getLogger("ollama_bot.common.web_research")

_SOURCE_CONTENT_FIELDS: tuple[str, ...] = (
    "content_text",
    "content_excerpt",
    "content",
    "body",
    "snippet",
    "description",
)


def _is_pdf_url(url: str) -> bool:
    """URLがPDF直リンク（.pdfまたは/_pdf）であるかを判定する。"""
    if not url:
        return False
    u = url.strip().lower()
    return bool(re.search(r"(\.pdf(?:[?#].*)?$|/_pdf(?:/|[?#]|$))", u))


def _browser_source_quality(
    source: dict[str, Any],
    query: str | list[str] = "",
    *,
    is_fact_check: bool = False,
) -> int:
    score = 0
    excerpt = str(source.get("content_excerpt") or "").strip()
    content_text = str(source.get("content_text") or "").strip()
    title = str(source.get("title") or "").strip()
    url = str(source.get("url") or source.get("href") or "").strip()

    # Chrome MCPでテキスト抽出不能なPDF直リンクは大幅減点して巡回を抑止
    if _is_pdf_url(url):
        return -50

    score += min(len(excerpt) // 120, 4)
    score += min(len(content_text) // 400, 4)
    lowered = f"{title} {excerpt}".lower()
    for term in _query_terms(query):
        if term.lower() in lowered:
            score += 2

    # ノイズドメインと信頼できる百科事典/公的ドメインの評価
    if _is_trusted_fact_domain(url):
        score += 8
    elif _is_noise_domain(url):
        score -= 15 if is_fact_check else 10

    return score


def _prioritize_candidate_sources(
    candidate_sources: list[dict[str, Any]],
    query: str | list[str] = "",
    *,
    is_fact_check: bool = False,
) -> list[dict[str, Any]]:
    """検索候補ソースを信頼性・関連性に基づいて並び替える。
    信頼できる百科事典や公式サイトがある場合、一般掲示板・知恵袋・成人漫画サイト等の
    ノイズドメインや、テキスト抽出が困難なPDF直リンクの優先度を大幅に下げる。
    """
    if not candidate_sources:
        return []

    # PDF直リンク以外の候補が存在する場合は、PDF直リンクをブラウザ巡回対象から除外（無駄な3回リトライを防止）
    non_pdf = [s for s in candidate_sources if not _is_pdf_url(str(s.get("url") or s.get("href") or ""))]
    targets = non_pdf if non_pdf else candidate_sources

    def _source_priority(s: dict[str, Any]) -> tuple[int, int]:
        url = str(s.get("url") or s.get("href") or "").strip()
        title = str(s.get("title") or "").strip()
        snippet = str(s.get("snippet") or s.get("body") or "").strip()

        tier = 1
        if _is_pdf_url(url):
            tier = -1
        elif _is_trusted_fact_domain(url):
            tier = 3
        elif _is_noise_domain(url):
            tier = 0

        term_matches = 0
        lowered = f"{title} {snippet}".lower()
        for term in _query_terms(query):
            if term.lower() in lowered:
                term_matches += 1

        return (tier, term_matches)

    return sorted(targets, key=_source_priority, reverse=True)


def _has_source_content(source: dict[str, Any]) -> bool:
    """本文テキスト（content/body相当）またはスニペット（snippet/description相当）を保持しているか判定する。"""
    if not isinstance(source, dict):
        return False
    for field in _SOURCE_CONTENT_FIELDS:
        if str(source.get(field) or "").strip():
            return True
    return False


def _filter_final_sources(
    sources: list[dict[str, Any]],
    *,
    reject_noise_only: bool = True,
) -> list[dict[str, Any]]:
    """最終ソース一覧から本文・スニペット無しソースを除外し、全件ノイズのみの場合も空にする。"""
    if not sources:
        return []

    kept: list[dict[str, Any]] = []
    dropped_urls: list[str] = []
    for source in sources:
        if not isinstance(source, dict):
            continue
        if not _has_source_content(source):
            url = str(source.get("url") or source.get("href") or "").strip()
            dropped_urls.append(url)
            continue
        kept.append(source)

    if dropped_urls:
        total_dropped = len(dropped_urls)
        for idx, url in enumerate(dropped_urls, start=1):
            log.info(
                "[web_research] dropped content-less source: url=%s (%d/%d)",
                url,
                idx,
                total_dropped,
            )

    if reject_noise_only and kept and all(
        _is_noise_domain(str(s.get("url") or s.get("href") or "")) for s in kept
    ):
        log.info(
            "[web_research] all remaining sources are noise domains; treating as empty (count=%d)",
            len(kept),
        )
        return []

    return kept


def _rank_and_merge_serp_sources(
    query_sources_map: list[list[dict[str, Any]]] | list[dict[str, Any]],
    queries: list[str] | str,
    *,
    is_fact_check: bool = False,
    rrf_k: int = 60,
) -> list[dict[str, Any]]:
    """複数クエリSERPの交差適合ボーナス・RRF（Reciprocal Rank Fusion）ランキング。

    各クエリの順位に応じたRRFスコア（1 / (k + rank)）を合算し、
    複数クエリで出現したソースに交差適合ボーナス（出現クエリ数 - 1）を加算する。
    さらにドメイン信頼性（百科事典・公的機関）やノイズドメイン判定を加味して最終順位を決定する。
    """
    if not query_sources_map:
        return []

    resolved_queries = [queries] if isinstance(queries, str) else list(queries)

    normalized_serp_lists: list[list[dict[str, Any]]] = []
    first_item = query_sources_map[0]
    if isinstance(first_item, list):
        for item in query_sources_map:
            if isinstance(item, list):
                normalized_serp_lists.append([s for s in item if isinstance(s, dict)])
    elif isinstance(first_item, dict):
        if "sources" in first_item:
            for item in query_sources_map:
                if isinstance(item, dict) and isinstance(item.get("sources"), list):
                    normalized_serp_lists.append([s for s in item["sources"] if isinstance(s, dict)])
        else:
            normalized_serp_lists.append([s for s in query_sources_map if isinstance(s, dict)])

    if not normalized_serp_lists:
        return []

    def _get_identity(s: dict[str, Any]) -> str:
        url = str(s.get("url") or s.get("href") or "").strip()
        if url:
            return url.lower()
        title = str(s.get("title") or "").strip()
        return title.lower()

    sources_by_key: dict[str, dict[str, Any]] = {}
    query_appearance_count: dict[str, int] = {}
    rrf_scores: dict[str, float] = {}

    for query_idx, sources in enumerate(normalized_serp_lists):
        seen_in_query: set[str] = set()
        for rank, source in enumerate(sources, start=1):
            key = _get_identity(source)
            if not key:
                continue

            if key not in seen_in_query:
                seen_in_query.add(key)
                query_appearance_count[key] = query_appearance_count.get(key, 0) + 1
                rrf_scores[key] = rrf_scores.get(key, 0.0) + (1.0 / (rrf_k + rank))

            if key not in sources_by_key:
                sources_by_key[key] = dict(source)
            else:
                curr = sources_by_key[key]
                for f in ("snippet", "content_excerpt", "content_text"):
                    if not curr.get(f) and source.get(f):
                        curr[f] = source.get(f)

    scored_items: list[tuple[float, dict[str, Any]]] = []
    for key, source in sources_by_key.items():
        base_rrf = rrf_scores.get(key, 0.0)
        appearances = query_appearance_count.get(key, 1)

        # 交差適合ボーナス (2つ以上のクエリでヒットした場合に大きく加算)
        intersection_bonus = (appearances - 1) * 0.05

        url = str(source.get("url") or source.get("href") or "").strip()
        domain_modifier = 0.0
        if _is_pdf_url(url):
            domain_modifier -= 0.1
        elif _is_trusted_fact_domain(url):
            domain_modifier += 0.02
        elif _is_noise_domain(url):
            domain_modifier -= 0.05 if is_fact_check else 0.03

        term_bonus = 0.0
        title_snippet = f"{source.get('title', '')} {source.get('snippet', '')}".lower()
        for q in resolved_queries:
            for term in _query_terms(q):
                if term.lower() in title_snippet:
                    term_bonus += 0.002

        final_score = base_rrf + intersection_bonus + domain_modifier + term_bonus
        source["rrf_score"] = final_score
        source["query_appearances"] = appearances
        scored_items.append((final_score, source))

    scored_items.sort(key=lambda item: item[0], reverse=True)
    return [item[1] for item in scored_items]
