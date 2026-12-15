"""
web_research/dispatch_parts/__init__.py

web_research/dispatch.py から段階的に切り出した純粋補助モジュール群。
循環参照を防ぐため、本パッケージ配下から親モジュール dispatch.py はインポートしません。
"""

from __future__ import annotations

from .http_parsers import (
    _BingSearchHTMLParser,
    _decode_bing_redirect_url,
    _is_ddg_challenge_html,
    _parse_bing_html,
    _parse_ddg_lite_html,
)

from .source_ranking import (
    _SOURCE_CONTENT_FIELDS,
    _browser_source_quality,
    _filter_final_sources,
    _has_source_content,
    _is_pdf_url,
    _prioritize_candidate_sources,
    _rank_and_merge_serp_sources,
)

from .query_planning import (
    _QUERY_PROMPT_EXAMPLE_TERMS,
    _build_browser_observation_prompt,
    _extract_context_speaker_labels,
    _extract_primary_candidate_term,
    _record_dispatch_known_term,
    _sanitize_browser_search_queries,
    build_current_datetime_context,
)

__all__ = [
    "_BingSearchHTMLParser",
    "_QUERY_PROMPT_EXAMPLE_TERMS",
    "_SOURCE_CONTENT_FIELDS",
    "_browser_source_quality",
    "_build_browser_observation_prompt",
    "_decode_bing_redirect_url",
    "_extract_context_speaker_labels",
    "_extract_primary_candidate_term",
    "_filter_final_sources",
    "_has_source_content",
    "_is_ddg_challenge_html",
    "_is_pdf_url",
    "_parse_bing_html",
    "_parse_ddg_lite_html",
    "_prioritize_candidate_sources",
    "_rank_and_merge_serp_sources",
    "_record_dispatch_known_term",
    "_sanitize_browser_search_queries",
    "build_current_datetime_context",
]
