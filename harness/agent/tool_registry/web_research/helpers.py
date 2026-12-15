"""
web_research/helpers.py

このファイルはウェブリサーチ機能で使用されるユーティリティ関数群を提供します。
主な責務:
- URL安全性チェック（パブリックIPかどうか、ログインウォールかどうか）
- テキストのクリーンアップ（HTMLタグ除去・空白正規化）
- 既知用語キャッシュ管理（調べた用語を一定時間キャッシュし再調査を抑制）
- リサーチ要否判定ロジック（detect_reply_research_rules / detect_deepdive_followup）
- 調査クエリ・用語候補の抽出

純粋補助関数群は web_research/helpers_parts/（url_and_domain, excerpt, query_and_terms）へ
段階分割されており、本モジュールから全公開名・私的補助名を再エクスポートして後方互換性を維持します（§201）。
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any
from urllib.parse import urlparse

from front.hutaba.tools import (
    _MissingImgHelpers,
    _load_chrome_mcp_img_helpers,
)
from front.x.loader import (
    _MissingXComHelpers,
    _load_chrome_mcp_xcom_helpers,
)
from harness.agent.tool_registry.mcp.fact_check import (
    looks_like_url_only_text,
    should_build_link_summaries,
)
from lib.text_utils import compact_whitespace as _compact_whitespace
from lib.text_utils import extract_urls
from ollama_bot.common.config_helpers import cfg_bool

from .config import (
    _ASCII_TERM_RE,
    _COMMON_KATAKANA_STOPWORDS,
    _CONTEXT_URL_ACTION_KEYWORDS,
    _CONTEXT_URL_STRONG_ACTION_KEYWORDS,
    _CONTEXT_URL_TARGET_KEYWORDS,
    _CONVERSATIONAL_FOLLOWUP_MARKERS,
    _DEEPDIVE_CACHE_TTL_SEC,
    _EXPLANATION_KEYWORDS,
    _GENERIC_TERM_STOPWORDS,
    _KANJI_TERM_RE,
    _KATAKANA_TERM_RE,
    _NEWS_KEYWORDS,
    _NUMBER_UNIT_TERM_RE,
    _PREFERENCE_OR_OPINION_MARKERS,
    _PRODUCT_SPEC_KEYWORDS,
    _RECENCY_KEYWORDS,
    _RESEARCH_REQUEST_KEYWORDS,
    _SOURCE_REQUEST_KEYWORDS,
    _YEAR_OR_DATE_RE,
    ResearchDispatchMode,
    _web_research_recency_prefer_x_search,
)
from .helpers_parts.excerpt import (
    _calculate_simple_idf,
    _looks_like_boilerplate,
    _normalize_candidate_term,
    _query_term_weight,
    _query_terms,
    _select_relevant_excerpt,
    _split_into_sentences,
)
from .helpers_parts.query_and_terms import (
    _CONTEXT_LINE_SPEAKER_PREFIX_RE,
    _CONTEXT_REPLY_BRACKET_RE,
    _DAILY_ACTION_VERB_RE,
    _DEMONSTRATIVE_TERMS_HIRAGANA,
    _DISCORD_CDN_RE,
    _IMAGE_URL_EXT_RE,
    _KATAKANA_TO_HIRAGANA,
    _MATH_CALCULATION_PATTERN,
    _MATH_EXPLANATION_PATTERN,
    _PUZZLE_ARROW_PATTERN,
    _PUZZLE_BLANK_PATTERN,
    _PUZZLE_HINT_PATTERN,
    _QUESTION_PATTERNS,
    _SCIENTIFIC_NOTATION_PATTERN,
    _SENRYU_YOMITE_LINE_RE,
    _build_context_enriched_query,
    _build_rule_reasons,
    _choose_query,
    _clear_known_term_cache,
    _collect_rule_trigger_flags as _collect_rule_trigger_flags_impl,
    _extract_ordinal_index,
    _filter_context_named_terms,
    _filter_meaningful_unknown_candidates,
    _is_demonstrative_term,
    _is_explicit_fresh_research_request,
    _is_greeting_or_pure_chitchat,
    _is_known_term_cached,
    _known_term_cache,
    _known_term_cache_key,
    _looks_like_context_term_reference,
    _prune_known_term_cache,
    _strip_context_speaker_and_meta_labels,
    detect_deepdive_followup as _detect_deepdive_followup_impl,
    get_matched_fact_check_pattern,
    has_image_context,
    looks_like_daily_action_or_monologue,
    looks_like_fact_check_or_verification,
    looks_like_image_search_request,
    looks_like_puzzle_or_riddle,
    looks_like_scientific_notation_or_math,
    looks_like_simulation_or_impact_verification,
    looks_like_user_teaching_or_definition,
)
from .helpers_parts.url_and_domain import (
    _HTML_COMMENT_RE,
    _NOISE_BLOCK_TAGS_RE,
    _SCRIPT_STYLE_RE,
    _cleanup_browser_text,
    _contains_any_keyword,
    _is_login_wall_or_error_page_fallback,
    _is_noise_domain,
    _is_safe_public_browser_url,
    _is_safe_public_ip_address,
    _is_trusted_fact_domain,
    _resolve_browser_host_addresses,
    _strip_urls,
    _utc_now_iso,
    is_noise_domain,
    is_trusted_fact_domain,
)
from .topic_investigation import (
    detect_consultation_or_problem_solving_inquiry,
    detect_topic_opinion_inquiry,
)

log = logging.getLogger("ollama_bot.common.web_research")


def get_generic_term_stopwords() -> set[str]:
    """基本ストップワードに、現在稼働中Botの表示名・一人称・別名（BOT_ALIASES等）を動的に合算して返す。"""
    stopwords = set(_GENERIC_TERM_STOPWORDS)
    try:
        from lib.config_utils import cfg
        fp = str(cfg("BOT_FIRST_PERSON", "") or "").strip()
        if fp:
            stopwords.add(fp)
        bd = str(cfg("OLLAMA_BOT_DISPLAY_NAME", "") or "").strip()
        if bd:
            stopwords.add(bd)
        aliases = cfg("BOT_ALIASES", ())
        if isinstance(aliases, (list, tuple, set)):
            for a in aliases:
                al = str(a).strip()
                if al:
                    stopwords.add(al)
    except Exception:
        pass
    return stopwords


# 実行時に動的にインポートされるヘルパーモジュール
_xcom: Any = None
_img_helper: Any = None


def _init_helpers(xcom: Any, img_helper: Any) -> None:
    global _xcom, _img_helper
    _xcom = xcom
    _img_helper = img_helper


def _ensure_helpers() -> None:
    global _xcom, _img_helper
    if _xcom is None:
        _xcom = _load_chrome_mcp_xcom_helpers()
    if _img_helper is None:
        _img_helper = _load_chrome_mcp_img_helpers()


# ---------------------------------------------------------------------------
# URL safety (DNS resolution — stays here for mock.patch boundary)
# ---------------------------------------------------------------------------


async def _is_safe_public_browser_url_resolved(url: str) -> bool:
    if not _is_safe_public_browser_url(url):
        return False

    parsed = urlparse(str(url or "").strip())
    hostname = str(parsed.hostname or "").strip().lower()
    if not hostname:
        return False
    if _is_safe_public_ip_address(hostname):
        return True
    if hostname == "localhost" or hostname.endswith(".local"):
        return False

    port = parsed.port
    if port is None:
        port = 443 if parsed.scheme.lower() == "https" else 80

    try:
        resolved_addresses = await _resolve_browser_host_addresses(hostname, port=port)
    except Exception as e:
        # すでに _is_safe_public_browser_url(url) でスキーム（HTTP/HTTPS）、非localhost、非.local、
        # 非プライベートIPリテラル（127.0.0.1, 192.168.x.x, 10.x.x.x, 169.254.x.x 等）を通過している正規ドメイン形式の場合、
        # 一時的なDNS解決エラー（gaierror等）が発生しても即座に危険URLとして遮断せず、
        # 警告ログを記録した上で安全にブラウザ（Chrome MCP）側の名前解決・閲覧へ委ねるフォールバックを設ける。
        log.warning(
            "browser URL host resolution failed host=%s port=%s err=%r (allowing browser MCP to resolve)",
            hostname,
            port,
            e,
        )
        return True

    if not resolved_addresses:
        log.warning(
            "browser URL host resolution returned empty host=%s port=%s (allowing browser MCP to resolve)",
            hostname,
            port,
        )
        return True

    return all(_is_safe_public_ip_address(address) for address in resolved_addresses)


# ---------------------------------------------------------------------------
# Query refinement helpers (stay here for mock.patch boundary)
# ---------------------------------------------------------------------------


def extract_core_noun_for_query_refinement(query: str, text: str = "") -> str:
    """複合キーワードから再検索用の固有名詞・主要キーワードを抽出する。"""
    explicit = extract_explicit_research_term(query) or extract_explicit_research_term(text)
    if explicit:
        return explicit
    named_terms = extract_named_term_candidates(query) or extract_named_term_candidates(text)
    exclude = set(get_generic_term_stopwords()) | set(_COMMON_KATAKANA_STOPWORDS) | {
        "公式", "設定", "公式設定", "エピローグ", "小説", "小説版", "本当", "事実", "デマ", "ガセ",
        "真偽", "検証", "裏取り", "キャラクター", "作品", "作者", "登場人物", "主人公",
        "キャラ", "新キャラ", "情報", "ニュース", "最新",
    }
    for term in named_terms:
        if term not in exclude and len(term) >= 2:
            return term
    terms = _query_terms(query)
    for term in terms:
        if term not in exclude and len(term) >= 2:
            return term
    return named_terms[0] if named_terms else (terms[0] if terms else "")


def generate_refined_queries(query: str, user_text: str = "", context: str = "") -> list[str]:
    """検索結果不十分時に試行するリファインクエリリスト（2nd pass用）を生成する。"""
    clean_query = str(query or "").strip()
    core_noun = extract_core_noun_for_query_refinement(clean_query, f"{user_text} {context}")
    if not core_noun:
        return []
    if re.fullmatch(r"[ぁ-ゖー]+", core_noun) and "ってこ" in core_noun:
        return []

    candidates: list[str] = [f"{core_noun} とは", core_noun]
    refined: list[str] = []
    for cand in candidates:
        if cand != clean_query and cand not in refined:
            refined.append(cand)
    return refined


# ---------------------------------------------------------------------------
# Known-term recording & Specialized term detection (stay here for stopwords patch)
# ---------------------------------------------------------------------------


def _remember_known_term(term: str) -> None:
    key = _known_term_cache_key(term)
    if not key or key in {item.lower() for item in get_generic_term_stopwords()} or len(key) <= 1:
        return
    now = time.monotonic()
    _known_term_cache.pop(key, None)
    _known_term_cache[key] = now
    _prune_known_term_cache(now=now)


def _remember_known_terms_from_text(text: str) -> None:
    explicit = extract_explicit_research_term(text)
    if explicit:
        _remember_known_term(explicit)
    for term in extract_named_term_candidates(text):
        _remember_known_term(term)


def _looks_like_specialized_unknown_term(term: str) -> bool:
    value = _normalize_candidate_term(term)
    if not value:
        return False
    if value in _COMMON_KATAKANA_STOPWORDS or value in get_generic_term_stopwords():
        return False
    if any(char.isdigit() for char in value):
        return True
    if any(char in "+._/-" for char in value):
        return True

    script_count = 0
    for pattern in (r"[A-Za-z]", r"[ぁ-ゖ]", r"[ァ-ヶー]", r"[一-龥]"):
        if re.search(pattern, value):
            script_count += 1
    if script_count >= 2:
        return True

    uppercase_count = sum(1 for char in value if char.isupper())
    if uppercase_count >= 2:
        return True

    if re.fullmatch(r"[ァ-ヶー]{6,}", value):
        return True
    return False


_PREFERENCE_PREFIX_RE = re.compile(
    r"(?:好き(?:な)?|推し(?:の)?|お気に入り(?:の)?|おすすめ(?:の)?|オススメ(?:の)?|好み(?:の)?|一番(?:好き(?:な)?)?)\s*$",
    re.IGNORECASE,
)


def extract_explicit_research_term(text: str) -> str:
    normalized = _compact_whitespace(_strip_urls(text))
    if not normalized:
        return ""

    # 科学的指数表記・数式・数学的表記が含まれている場合は途中の英字（例: 12e23 の e23）を抽出しない
    if looks_like_scientific_notation_or_math(normalized):
        return ""

    # パズル・なぞなぞ・ヒント文が含まれている場合は除外
    if looks_like_puzzle_or_riddle(normalized):
        return ""

    markers = r"(って何|ってなに|とはなに|とは何|とは|って誰|ってだれ|の意味)"
    patterns = (
        rf"[「『\"]([^「」『\"]{{1,40}})[」』\"]\s*{markers}",
        rf"(?<![A-Za-z0-9_])([A-Za-z][A-Za-z0-9+._/-]{{1,40}}|[ぁ-ゖー]{{2,40}}|[ァ-ヶー]{{2,40}}|[一-龥]{{2,20}})\s*{markers}",
        # フォールバック: 定義質問マーカー直前の短い混合表記（サ終・エモい・推し活等）
        rf"(?<![A-Za-z0-9_])(?![のを])([ぁ-ゖァ-ヶー一-龥A-Za-z]{{2,20}})\s*{markers}",
    )
    mixed_pref_split_re = re.compile(
        r"^(.*?)(一番(?:好きな?|お気に入り(?:の)?|おすすめ(?:の)?|オススメ(?:の)?|好み(?:の)?|推し(?:の)?)|好きな|推しの|お気に入りの|おすすめの|オススメの|好みの)(.+)$",
        re.IGNORECASE,
    )
    mixed_leading_prefix_re = re.compile(
        r"^(?:って|とは|ところで|ちなみに|そもそも|というか|ていうか|てか|なんか|えっと|あのさ"
        r"|これって|それって|あれって|どれって"
        r"|[こそあど]れ[はがをにも]"
        r"|[こそあど](?:ういう|んな|の)"
        r"|何の|なんの|今の|さっきの"
        r"|(?:あなた|お前|私|僕|俺|君|誰|だれ|みんな)の"
        r"|.*?[一-龥ァ-ヶー]{2,}の)(?=.{2,}$)"
    )
    mixed_short_generic_re = re.compile(
        r"^(?:[こそあど]の|今の|何の|なんの|(?:昨日|今日|明日|最近|現在|あなた|お前|私|僕|俺|君|誰|だれ)の).$|^(?:今の|何の|なんの)$"
    )
    preference_candidate_re = re.compile(
        r"^(?:好き(?:な|$)|推し(?:の|$)|お気に入り(?:の|$)|おすすめ(?:の|$)|オススメ(?:の|$)|好み(?:の|$)|一番(?:好き|推し|お気に入り|おすすめ|オススメ|好み)$)"
    )

    _toha_boundary_markers = ("とは", "とは何", "とはなに")
    generic_stopwords = get_generic_term_stopwords()
    blocked_preference_ends: set[int] = set()

    for idx, pattern in enumerate(patterns):
        for match in re.finditer(pattern, normalized, flags=re.IGNORECASE):
            if idx == 2 and match.end() in blocked_preference_ends:
                continue
            marker = match.group(2)
            marker_start = match.start(2)
            # 「…ことは」の文節境界を跨いだ「とは」「とは何」「とはなに」一致を棄却して次の候補へ進む
            if (
                marker in _toha_boundary_markers
                and marker_start >= 1
                and normalized[marker_start - 1] == "こ"
            ):
                continue
            # 直前に「好き」「推し」などの好み修飾句がある場合は用語定義質問ではなく好み質問
            prefix = normalized[: match.start()].rstrip()
            if _PREFERENCE_PREFIX_RE.search(prefix):
                blocked_preference_ends.add(match.end())
                continue
            candidate = _normalize_candidate_term(match.group(1))
            if idx == 2 and candidate:
                pref_split = mixed_pref_split_re.match(candidate)
                if pref_split:
                    inner_prefix = f"{prefix}{pref_split.group(1)}{pref_split.group(2)}".rstrip()
                    if _PREFERENCE_PREFIX_RE.search(inner_prefix):
                        continue
                while True:
                    stripped = mixed_leading_prefix_re.sub("", candidate, count=1)
                    if stripped == candidate or len(stripped) < 2:
                        break
                    candidate = _normalize_candidate_term(stripped)
                if mixed_short_generic_re.fullmatch(candidate):
                    continue
            # 境界ガードをすり抜けた平仮名のみの「〜ってこ」断片を二重防御で除外
            if candidate and re.fullmatch(r"[ぁ-ゖー]+", candidate) and candidate.endswith("ってこ"):
                continue
            if (
                candidate
                and candidate not in generic_stopwords
                and not preference_candidate_re.match(candidate)
            ):
                return candidate
    return ""


_QUOTED_TERM_RE = re.compile(r"[「『\"“]([^「」『\"”\n]{1,30})[」』\"”]")


def extract_quoted_terms(text: str) -> list[str]:
    """テキストからカギ括弧や引用符で囲まれた語（俗称・スラング・ミーム候補）を抽出する。"""
    normalized = _compact_whitespace(_strip_urls(text))
    if not normalized:
        return []
    terms: list[str] = []
    generic_stopwords = get_generic_term_stopwords()
    for m in _QUOTED_TERM_RE.finditer(normalized):
        candidate = _normalize_candidate_term(m.group(1).strip())
        if candidate and len(candidate) >= 2 and candidate not in generic_stopwords:
            if candidate not in terms:
                terms.append(candidate)
    return terms


_ASCII_PHRASE_RE = re.compile(
    r"(?<![A-Za-z0-9_])[A-Z][A-Za-z0-9]*(?:\s+(?:[A-Z][A-Za-z0-9]*|of|the|and)){0,4}\s+[A-Z][A-Za-z0-9]*(?![A-Za-z0-9_])"
)


def extract_named_term_candidates(text: str) -> list[str]:
    normalized = _compact_whitespace(_strip_urls(text))
    if not normalized:
        return []

    candidates: list[str] = []
    occupied_spans: list[tuple[int, int]] = []
    generic_stopwords = get_generic_term_stopwords()
    generic_stopwords_lower = {s.lower() for s in generic_stopwords}

    # 1. 最優先: 数値＋単位・複合固有名詞（例: 「10万ボルト」「50mA」等）の抽出
    for m in _NUMBER_UNIT_TERM_RE.finditer(normalized):
        candidate = _normalize_candidate_term(m.group(0))
        if not candidate or len(candidate) <= 1:
            continue
        candidates.append(candidate)
        occupied_spans.append((m.start(), m.end()))

    # 2. ASCII複合固有名詞フレーズ（_ASCII_PHRASE_RE）の抽出（単一トークンへの分解抽出を遮断）
    for m in _ASCII_PHRASE_RE.finditer(normalized):
        m_start, m_end = m.start(), m.end()
        if any(m_start < occ_end and m_end > occ_start for occ_start, occ_end in occupied_spans):
            continue

        candidate = _normalize_candidate_term(m.group(0))
        tokens = candidate.split()
        if (
            len(tokens) < 2
            or not any(len(token) >= 3 for token in tokens)
            or candidate in generic_stopwords
            or candidate.lower() in generic_stopwords_lower
        ):
            continue
        candidates.append(candidate)
        occupied_spans.append((m_start, m_end))

    # 3. 単一ASCII語、カタカナ語、漢字語の抽出（複合語・フレーズに包含される部分文字列の分解抽出を遮断）
    for regex in (_ASCII_TERM_RE, _KATAKANA_TERM_RE, _KANJI_TERM_RE):
        for m in regex.finditer(normalized):
            m_start, m_end = m.start(), m.end()
            # 既存の複合語（数値＋単位等）のスパンと重複している場合は分解とみなしてスキップ
            if any(m_start < occ_end and m_end > occ_start for occ_start, occ_end in occupied_spans):
                continue

            candidate = _normalize_candidate_term(m.group(0))
            if (
                not candidate
                or candidate in generic_stopwords
                or candidate in _COMMON_KATAKANA_STOPWORDS
                or len(candidate) <= 1
            ):
                continue
            candidates.append(candidate)
            occupied_spans.append((m_start, m_end))

    seen: set[str] = set()
    deduped: list[str] = []
    for candidate in candidates:
        key = candidate.lower()
        if key in seen:
            continue
        seen.add(key)
        deduped.append(candidate)
    return deduped[:6]


# ---------------------------------------------------------------------------
# Context URL reference & Deep-dive wrapper
# ---------------------------------------------------------------------------


def _looks_like_conversational_preference_followup(user_text: str, context: str = "") -> bool:
    """Return True for elliptical preference/opinion follow-ups that should stay in chat."""
    normalized = _compact_whitespace(_strip_urls(user_text))
    if not normalized:
        return False

    if _contains_any_keyword(normalized, _RESEARCH_REQUEST_KEYWORDS + _SOURCE_REQUEST_KEYWORDS):
        return False
    if _contains_any_keyword(normalized, _NEWS_KEYWORDS + _PRODUCT_SPEC_KEYWORDS):
        return False
    if _contains_any_keyword(normalized, _RECENCY_KEYWORDS):
        return False
    if extract_urls(user_text):
        return False

    if extract_explicit_research_term(normalized):
        return False

    has_question = any(marker in normalized for marker in ("?", "？", "誰", "だれ", "何", "なに", "どれ", "どっち"))
    if not has_question:
        return False

    if _contains_any_keyword(normalized, _PREFERENCE_OR_OPINION_MARKERS):
        return True

    if re.search(r"(そう|みたい|らしい|かも)(?:だね|だよ|だな|ですか|ですね|笑|w|W|。|！|\?|？|$)", normalized):
        return True

    if _contains_any_keyword(normalized, _CONVERSATIONAL_FOLLOWUP_MARKERS):
        return bool(context.strip()) or len(normalized) <= 40

    return False


def _looks_like_context_url_reference(text: str, is_conversational: bool = False) -> bool:
    """Return True when the latest utterance is clearly asking about a URL in context."""
    normalized = _compact_whitespace(text)
    if not normalized:
        return False
    lowered = normalized.lower()

    # 「どんな内容だった？」「何の内容？」「どんな中身？」等の一般的な雑談質問は、
    # 指示代名詞（その、あの、この、それ）や明示的対象（URL、リンク、記事、スレ）を伴わない限りURL参照としない
    casual_content_question_markers = ("どんな内容", "何の内容", "どういう内容", "どんな中身", "何の中身", "どういう中身", "どんな話", "何の話")
    if any(marker in lowered for marker in casual_content_question_markers):
        explicit_url_markers = ("url", "リンク", "記事", "ページ", "サイト", "貼って", "貼られ", "そのスレ", "このスレ", "あのスレ")
        if not any(marker in lowered for marker in explicit_url_markers):
            return False

    has_target = _contains_any_keyword(lowered, _CONTEXT_URL_TARGET_KEYWORDS)
    has_action = _contains_any_keyword(lowered, _CONTEXT_URL_ACTION_KEYWORDS)
    has_strong_action = _contains_any_keyword(lowered, _CONTEXT_URL_STRONG_ACTION_KEYWORDS)
    has_question = any(marker in normalized for marker in ("?", "？", "とは", "って何", "ってなに"))

    # 「内容」「中身」「本文」単体 + 疑問符だけの場合は、指示語（それ、その、これ、この等）がなければ除外
    if has_target and not (has_action or has_strong_action):
        weak_targets = ("内容", "中身", "本文")
        if any(wt in lowered for wt in weak_targets):
            has_pointer = any(pt in lowered for pt in ("これ", "それ", "あれ", "この", "その", "あの", "url", "リンク", "記事", "ページ", "スレ"))
            if not has_pointer:
                return False

    base_match = bool(has_target and (has_action or has_strong_action or has_question))
    if base_match:
        return True

    # ユーザー発言が独立した調査要求や固有名詞・質問を含む自立文である場合は、
    # 指示代名詞や明示的な対象（has_target）がない限り文脈URLの参照とみなさない。
    action_keywords = set(_CONTEXT_URL_ACTION_KEYWORDS) | set(_CONTEXT_URL_STRONG_ACTION_KEYWORDS)
    topic_candidates = [
        t for t in extract_named_term_candidates(normalized)
        if t not in action_keywords
    ]
    has_explicit_topic = (
        len(normalized) > 20
        or bool(extract_explicit_research_term(normalized))
        or bool(topic_candidates)
    )
    if has_strong_action and not is_conversational and not has_explicit_topic:
        return True

    return False


def detect_deepdive_followup(
    user_text: str,
    last_research_cache: dict | None,
    *,
    xcom: Any = None,
    img_helper: Any = None,
) -> dict[str, Any]:
    """直前の調査結果に対する深掘りフォローアップかどうかを判定する。"""
    return _detect_deepdive_followup_impl(
        user_text,
        last_research_cache,
        xcom=_xcom if xcom is None else xcom,
        img_helper=_img_helper if img_helper is None else img_helper,
        ttl_sec=_DEEPDIVE_CACHE_TTL_SEC,
    )


# ---------------------------------------------------------------------------
# Research rule detection
# ---------------------------------------------------------------------------

_CHARACTER_DIALOGUE_QUOTE_RE = re.compile(
    r"([ァ-ヶー一-龥A-Za-z0-9_]{2,16})\s*[「『]([^」』]{2,120})[」』]"
)


def _has_character_dialogue_meme(text: str) -> tuple[bool, list[str]]:
    """発言内に キャラ名「台詞」のパターンが含まれ、かつスピーカー名または鉤括弧内に

    固有名詞候補（特にカタカナ語や未知語）が含まれているかを判定する。
    """
    normalized = _compact_whitespace(_strip_urls(text))
    if not normalized:
        return False, []

    found_terms: list[str] = []
    has_meme = False
    generic_stopwords_lower = {s.lower() for s in get_generic_term_stopwords()}

    for m in _CHARACTER_DIALOGUE_QUOTE_RE.finditer(normalized):
        raw_speaker = m.group(1).strip()
        speaker = _normalize_candidate_term(raw_speaker)
        quote = m.group(2).strip()

        # スピーカー名の検証
        speaker_valid = (
            len(speaker) >= 2
            and speaker.lower() not in generic_stopwords_lower
            and speaker not in _COMMON_KATAKANA_STOPWORDS
        )
        if speaker_valid and speaker not in found_terms:
            found_terms.append(speaker)

        # 鉤括弧内の台詞から固有名詞候補を抽出
        quote_terms = extract_named_term_candidates(quote)
        for qt in quote_terms:
            qt_norm = _normalize_candidate_term(qt)
            if (
                len(qt_norm) >= 2
                and qt_norm.lower() not in generic_stopwords_lower
                and qt_norm not in _COMMON_KATAKANA_STOPWORDS
                and qt_norm not in found_terms
            ):
                found_terms.append(qt_norm)

        # スピーカー名または台詞内の候補語にカタカナ語、英数語、または未知語が含まれているか確認
        has_specialized_or_katakana = any(
            bool(_KATAKANA_TERM_RE.search(t))
            or _looks_like_specialized_unknown_term(t)
            or bool(_ASCII_TERM_RE.search(t))
            for t in found_terms
        )
        if found_terms and has_specialized_or_katakana:
            has_meme = True

    return has_meme, found_terms


_DERIVATION_CONFIRMATION_MARKERS = ("ってことは", "ということは", "って事は")


def _collect_rule_trigger_flags(
    normalized_user_text: str,
    normalized_context: str,
    *,
    xcom: Any,
    img_helper: Any,
    conversational_followup: bool,
    mode: str = "auto",
    is_fact_check: bool | None = None,
) -> dict[str, Any]:
    """返信前調査ルールで使用するURL・時事・専門仕様・真偽検証等のトリガー群を集約判定する。"""
    return _collect_rule_trigger_flags_impl(
        normalized_user_text,
        normalized_context,
        xcom=xcom,
        img_helper=img_helper,
        conversational_followup=conversational_followup,
        mode=mode,
        is_fact_check=is_fact_check,
        context_url_ref_fn=_looks_like_context_url_reference,
    )


def _looks_like_derivation_confirmation_question(
    user_text: str,
    context: str = "",
    *,
    named_terms: list[str] | None = None,
    has_hard_trigger: bool | None = None,
) -> bool:
    """直前話題の語を再利用した帰結確認質問（「〜ってことは…ってこと？」等）かを判定する。"""
    from lib.discord_utils import strip_discord_mentions

    clean_user = strip_discord_mentions(user_text)
    normalized_user = str(clean_user if clean_user else (user_text or "")).strip()
    normalized_ctx = str(context or "").strip()
    if not normalized_user or not normalized_ctx:
        return False
    if not any(marker in normalized_user for marker in _DERIVATION_CONFIRMATION_MARKERS):
        return False
    if not ("？" in normalized_user or "?" in normalized_user or normalized_user.rstrip().endswith(("ってこと", "ということ", "って事"))):
        return False
    user_named_terms = list(named_terms) if named_terms is not None else extract_named_term_candidates(normalized_user)
    if not user_named_terms:
        return False
    clean_ctx_lines = [
        line for line in normalized_ctx.splitlines()
        if not (line.strip().startswith(("System:", "system:")) or "内心のメモ:" in line)
    ]
    ctx_lower = "\n".join(clean_ctx_lines).lower()
    if not any(term and term.lower() in ctx_lower for term in user_named_terms):
        return False
    if has_hard_trigger is None:
        _ensure_helpers()
        conv_followup = _looks_like_conversational_preference_followup(normalized_user, normalized_ctx)
        flags = _collect_rule_trigger_flags(
            normalized_user, normalized_ctx,
            xcom=_xcom, img_helper=_img_helper, conversational_followup=conv_followup,
        )
        return not bool(flags["derivation_hard_trigger"])
    return not bool(has_hard_trigger)


def detect_reply_research_rules(
    user_text: str,
    context: str = "",
    *,
    xcom: Any = None,
    img_helper: Any = None,
    mode: str = "auto",
    is_fact_check: bool | None = None,
) -> dict[str, Any]:
    if xcom is None or img_helper is None:
        _ensure_helpers()
    if xcom is None:
        xcom = _xcom
    if img_helper is None:
        img_helper = _img_helper
    from lib.discord_utils import strip_discord_mentions
    clean_user = strip_discord_mentions(user_text)
    normalized_user_text = str(clean_user if clean_user else (user_text or "")).strip()
    normalized_context = str(context or "").strip()
    combined = "\n".join(part for part in (normalized_user_text, normalized_context) if part).strip()
    plain_text = _compact_whitespace(_strip_urls(combined))
    explicit_term = extract_explicit_research_term(normalized_user_text)
    named_terms = extract_named_term_candidates(normalized_user_text)
    if (
        not explicit_term
        and not named_terms
        and normalized_context
        and _looks_like_context_term_reference(normalized_user_text)
    ):
        explicit_term = extract_explicit_research_term(normalized_context)
        named_terms = extract_named_term_candidates(normalized_context)
    candidate_term = explicit_term or (named_terms[0] if named_terms else "")

    context_named_terms: list[str] = []
    if normalized_context:
        context_bodies_only = _strip_context_speaker_and_meta_labels(normalized_context)
        raw_context_terms = extract_named_term_candidates(context_bodies_only)
        context_named_terms = _filter_context_named_terms(
            normalized_context,
            raw_context_terms,
            named_terms,
        )

    conversational_followup = _looks_like_conversational_preference_followup(
        normalized_user_text,
        normalized_context,
    )

    _flags = _collect_rule_trigger_flags(
        normalized_user_text,
        normalized_context,
        xcom=xcom,
        img_helper=img_helper,
        conversational_followup=conversational_followup,
        mode=mode,
        is_fact_check=is_fact_check,
    )
    clean_combined: str = _flags["clean_combined"]
    context_url_reference: bool = _flags["context_url_reference"]
    urls: list[str] = _flags["urls"]
    url_present: bool = _flags["url_present"]
    x_timeline_flag: bool = _flags["x_timeline_flag"]
    x_search_flag: bool = _flags["x_search_flag"]
    img_top5_flag: bool = _flags["img_top5_flag"]
    img_thread_flag: bool = _flags["img_thread_flag"]
    source_request: bool = _flags["source_request"]
    simulation_impact_flag: bool = _flags["simulation_impact_flag"]
    image_search_flag: bool = _flags["image_search_flag"]
    research_request: bool = _flags["research_request"]
    recency_flag: bool = _flags["recency_flag"]
    news_flag: bool = _flags["news_flag"]
    product_spec_flag: bool = _flags["product_spec_flag"]

    topic_inquiry: dict[str, Any] = _flags["topic_inquiry"]
    topic_opinion_flag: bool = _flags["topic_opinion_flag"]
    consultation_inquiry: dict[str, Any] = _flags["consultation_inquiry"]
    consultation_flag: bool = _flags["consultation_flag"]
    matched_fc_pattern: str = _flags["matched_fc_pattern"]
    fact_check_flag: bool = _flags["fact_check_flag"]

    derivation_confirmation = _looks_like_derivation_confirmation_question(
        normalized_user_text,
        normalized_context,
        named_terms=named_terms,
        has_hard_trigger=bool(_flags["derivation_hard_trigger"]),
    )
    if derivation_confirmation:
        log.info(
            "[research-rules] suppressed derivation confirmation question: named_terms=%r",
            named_terms,
        )

    teaching_statement = looks_like_user_teaching_or_definition(normalized_user_text)
    _non_toha_exp_kws = tuple(kw for kw in _EXPLANATION_KEYWORDS if not kw.startswith("とは"))
    _toha_exp_kws = tuple(kw for kw in _EXPLANATION_KEYWORDS if kw.startswith("とは"))
    _toha_scan_text = normalized_user_text.replace("ことは", " ")
    _has_explanation_kw = (
        _contains_any_keyword(normalized_user_text, _non_toha_exp_kws)
        or _contains_any_keyword(_toha_scan_text, _toha_exp_kws)
    )
    explanation_request = False if teaching_statement else (_has_explanation_kw or bool(explicit_term))

    known_term_cached = bool(candidate_term) and _is_known_term_cached(candidate_term)
    is_term_definition_request = (
        bool(explicit_term)
        or any(marker in normalized_user_text for marker in ("って何", "ってなに", "何それ", "なにそれ", "何者", "誰", "だれ", "の意味"))
        or any(marker in _toha_scan_text for marker in ("とは何", "とはなに"))
        or (explanation_request and bool(candidate_term) and len(normalized_user_text) <= len(candidate_term) + 6)
    )
    unknown_term_flag = (
        bool(candidate_term)
        and is_term_definition_request
        and not conversational_followup
        and not derivation_confirmation
        and not known_term_cached
        and _looks_like_specialized_unknown_term(candidate_term)
    )
    question_like = (
        any(marker in normalized_user_text for marker in ("?", "？", "って", "教えて", "知ってる"))
        or ("とは" in _toha_scan_text)
    )

    mode_res: ResearchDispatchMode = "simple_search"
    if image_search_flag:
        mode_res = "image_search"
    elif img_thread_flag:
        mode_res = "img_thread"
    elif img_top5_flag:
        mode_res = "img_top5"
    elif x_timeline_flag:
        mode_res = "x_timeline"
    elif url_present:
        mode_res = "browser_read_url"
    elif x_search_flag:
        mode_res = "x_search"
    elif fact_check_flag or simulation_impact_flag:
        mode_res = "browser_search" if cfg_bool("WEB_RESEARCH_BROWSER_ENABLED", True) else "simple_search"
    elif source_request or (research_request and (recency_flag or product_spec_flag or news_flag)):
        mode_res = "x_search" if (recency_flag and _web_research_recency_prefer_x_search()) else "browser_search"
    elif topic_opinion_flag or consultation_flag:
        mode_res = "browser_search" if cfg_bool("WEB_RESEARCH_BROWSER_ENABLED", True) else "simple_search"

    # カタカナ語・未知語候補（スラング・倒語・造語含む）の存在チェック
    math_or_scientific = looks_like_scientific_notation_or_math(normalized_user_text)
    puzzle_or_riddle = looks_like_puzzle_or_riddle(normalized_user_text)
    daily_action_monologue = looks_like_daily_action_or_monologue(normalized_user_text)
    explicit_search_or_url = bool(
        url_present
        or research_request
        or source_request
        or img_thread_flag
        or img_top5_flag
        or x_timeline_flag
        or x_search_flag
    )
    puzzle_or_riddle_suppressed = bool(puzzle_or_riddle and not explicit_search_or_url)
    daily_action_suppressed = bool(daily_action_monologue and not explicit_search_or_url)

    raw_term_candidates = list(dict.fromkeys(([candidate_term] if candidate_term else []) + named_terms))
    generic_stopwords_lower = {s.lower() for s in get_generic_term_stopwords()}
    meaningful_unknown_candidates = _filter_meaningful_unknown_candidates(
        raw_term_candidates,
        normalized_user_text,
        generic_stopwords_lower,
    )

    has_slang_or_unknown_candidate = (
        bool(meaningful_unknown_candidates)
        and not _is_greeting_or_pure_chitchat(normalized_user_text)
        and not daily_action_suppressed
    )

    slang_or_unknown_trigger = bool(
        has_slang_or_unknown_candidate
        and not teaching_statement
        and not math_or_scientific
        and not puzzle_or_riddle_suppressed
        and not daily_action_suppressed
        and not conversational_followup
        and not derivation_confirmation
        and not known_term_cached
    )

    # キャラ台詞・引用ネタおよび文脈共起固有名詞トリガーの検出
    has_dialogue_meme, dialogue_terms = _has_character_dialogue_meme(normalized_user_text)
    meaningful_unknown_katakana = list(dict.fromkeys(
        t for t in meaningful_unknown_candidates if _KATAKANA_TERM_RE.search(t)
    ))

    character_or_context_entity_trigger = bool(
        (
            has_dialogue_meme
            or (len(meaningful_unknown_katakana) >= 2 and bool(context_named_terms))
        )
        and not _is_greeting_or_pure_chitchat(normalized_user_text)
        and not teaching_statement
        and not math_or_scientific
        and not puzzle_or_riddle_suppressed
        and not daily_action_suppressed
        and not derivation_confirmation
    )

    if character_or_context_entity_trigger:
        slang_or_unknown_trigger = True

    rule_reasons = _build_rule_reasons(
        image_search_flag=image_search_flag,
        img_thread_flag=img_thread_flag,
        img_top5_flag=img_top5_flag,
        x_timeline_flag=x_timeline_flag,
        x_search_flag=x_search_flag,
        url_present=url_present,
        source_request=source_request,
        research_request=research_request,
        recency_flag=recency_flag,
        news_flag=news_flag,
        product_spec_flag=product_spec_flag,
        unknown_term_flag=unknown_term_flag,
        topic_opinion_flag=topic_opinion_flag,
        consultation_flag=consultation_flag,
        fact_check_flag=fact_check_flag,
        simulation_impact_flag=simulation_impact_flag,
        slang_or_unknown_trigger=slang_or_unknown_trigger,
        character_or_context_entity_trigger=character_or_context_entity_trigger,
    )

    soft_score = sum(
        1
        for flag in (
            recency_flag,
            news_flag,
            product_spec_flag,
            simulation_impact_flag,
            explanation_request and bool(candidate_term) and not conversational_followup and not derivation_confirmation,
        )
        if flag
    )
    hard_trigger = (
        image_search_flag
        or img_thread_flag
        or img_top5_flag
        or x_timeline_flag
        or x_search_flag
        or url_present
        or source_request
        or research_request
        or topic_opinion_flag
        or consultation_flag
        or fact_check_flag
        or simulation_impact_flag
    )
    needs_research = (
        hard_trigger
        or character_or_context_entity_trigger
        or (not conversational_followup and not derivation_confirmation and (unknown_term_flag or soft_score >= 2))
    )
    if teaching_statement and not (image_search_flag or url_present or img_thread_flag or img_top5_flag or x_timeline_flag or x_search_flag or fact_check_flag or simulation_impact_flag):
        needs_research = False

    if math_or_scientific and not (image_search_flag or url_present or img_thread_flag or img_top5_flag or x_timeline_flag or x_search_flag or fact_check_flag or simulation_impact_flag):
        needs_research = False

    if puzzle_or_riddle_suppressed:
        needs_research = False

    if daily_action_suppressed:
        needs_research = False

    should_consult_model = bool(
        not needs_research
        and not teaching_statement
        and not math_or_scientific
        and not puzzle_or_riddle_suppressed
        and not daily_action_suppressed
        and not derivation_confirmation
        and (
            unknown_term_flag
            or slang_or_unknown_trigger
            or (
                explanation_request
                and bool(candidate_term)
                and not conversational_followup
                and not known_term_cached
                and question_like
            )
            or (
                (news_flag or product_spec_flag)
                and (recency_flag or research_request or source_request)
            )
        )
    )

    enriched_query = ""
    if (
        character_or_context_entity_trigger
        or (
            (has_dialogue_meme or (1 <= len(named_terms) <= 3 and bool(meaningful_unknown_candidates)))
            and bool(context_named_terms)
        )
    ):
        enriched_query = _build_context_enriched_query(
            normalized_user_text,
            normalized_context,
            named_terms=named_terms,
            context_named_terms=context_named_terms,
            has_dialogue_meme=has_dialogue_meme,
            dialogue_terms=dialogue_terms,
        )

    is_howto_question = any(marker in normalized_user_text for marker in ("方法", "やり方", "やりかた", "仕方", "しかた", "使い方", "つかいかた", "ダウンロード", "保存"))
    if image_search_flag:
        from ..adapters.image_search import extract_image_url_from_context

        ctx_img_url = extract_image_url_from_context(
            {"user_text": normalized_user_text, "context_text": normalized_context}
        )
        query = ctx_img_url or _choose_query(normalized_user_text, normalized_context)
    elif img_thread_flag:
        full_urls = (
            getattr(img_helper, "_extract_img_thread_urls_full", lambda t: [])(clean_combined)
            if hasattr(img_helper, "_extract_img_thread_urls_full")
            else [u for u in urls if ("img.2chan.net" in u or "may.2chan.net" in u)]
        )
        query = full_urls[0] if full_urls else (urls[0] if urls else "")
    elif img_top5_flag:
        query = "https://img.2chan.net/b/futaba.php?mode=cat&sort=6"
    elif x_timeline_flag:
        query = str(getattr(xcom, "X_TIMELINE_HOME_URL", "https://x.com/home") or "https://x.com/home")
    elif url_present:
        query = urls[0] if urls else ""
    elif x_search_flag or mode_res == "x_search":
        query = _choose_query(normalized_user_text, normalized_context)
    elif topic_opinion_flag and topic_inquiry.get("search_query"):
        query = str(topic_inquiry.get("search_query") or "").strip()
    elif consultation_flag and consultation_inquiry.get("search_query"):
        query = str(consultation_inquiry.get("search_query") or "").strip()
    elif enriched_query and (character_or_context_entity_trigger or slang_or_unknown_trigger):
        query = enriched_query
    elif recency_flag or news_flag or product_spec_flag or research_request or is_howto_question or fact_check_flag:
        query = _choose_query(normalized_user_text, normalized_context)
    elif explicit_term and (unknown_term_flag or len(normalized_user_text) <= len(explicit_term) + 10):
        query = explicit_term
    else:
        query = _choose_query(normalized_user_text, normalized_context)

    log.info(
        "[research-rules] Rule matching details: reasons=%r, candidate_term=%r, named_terms=%r, context_named_terms=%r, has_dialogue_meme=%s, matched_fc_pattern=%r, daily_action_monologue=%s",
        rule_reasons,
        candidate_term,
        named_terms,
        context_named_terms,
        has_dialogue_meme,
        matched_fc_pattern,
        daily_action_monologue,
    )

    return {
        "needs_research": bool(needs_research),
        "mode": mode_res,
        "query": query,
        "image_search_flag": bool(image_search_flag),
        "candidate_term": candidate_term,
        "named_terms": named_terms,
        "context_named_terms": context_named_terms,
        "has_character_dialogue_quote": bool(has_dialogue_meme),
        "topic_opinion_flag": topic_opinion_flag,
        "consultation_flag": consultation_flag,
        "consultation_inquiry": consultation_inquiry,
        "fact_check_flag": bool(fact_check_flag),
        "matched_fc_pattern": matched_fc_pattern,
        "simulation_impact_flag": bool(simulation_impact_flag),
        "target_subject": str(topic_inquiry.get("target_subject") or ""),
        "target_aspect": str(topic_inquiry.get("target_aspect") or ""),
        "topic_inquiry": topic_inquiry,
        "img_thread_flag": img_thread_flag,
        "x_timeline_flag": x_timeline_flag,
        "x_search_flag": x_search_flag,
        "url_present": url_present,
        "context_url_reference": context_url_reference,
        "source_request": source_request,
        "research_request": research_request,
        "recency_flag": recency_flag,
        "news_flag": news_flag,
        "product_spec_flag": product_spec_flag,
        "explanation_request": explanation_request,
        "unknown_term_flag": unknown_term_flag,
        "slang_or_unknown_trigger": slang_or_unknown_trigger,
        "puzzle_or_riddle": puzzle_or_riddle,
        "daily_action_monologue": daily_action_monologue,
        "conversational_followup": conversational_followup,
        "derivation_confirmation": bool(derivation_confirmation),
        "known_term_cached": known_term_cached,
        "question_like": question_like,
        "rule_reasons": rule_reasons,
        "soft_score": soft_score,
        "hard_trigger": hard_trigger,
        "should_consult_model": should_consult_model,
        "stripped_text": plain_text,
    }


def resolve_research_mode(
    text: str,
    context: str = "",
    mode: str = "auto",
    *,
    is_fact_check: bool | None = None,
) -> ResearchDispatchMode:
    """テキストからリサーチモードを解決する。"""
    requested = str(mode or "auto").strip().lower()
    if requested in {"simple_search", "browser_search", "browser_read_url", "x_timeline", "x_search", "img_top5", "img_thread", "image_search"}:
        return requested  # type: ignore[return-value]
    if is_fact_check is True or requested in {"fact_check", "factcheck", "deep", "deep_research"}:
        if cfg_bool("WEB_RESEARCH_BROWSER_ENABLED", True):
            return "browser_search"
        return "simple_search"

    rules = detect_reply_research_rules(text, context=context, mode=requested, is_fact_check=is_fact_check)
    resolved_mode = str(rules.get("mode") or "auto")

    # 入力テキスト自体にURLが含まれている場合、コメントが付随していても browser_read_url を維持し安易に browser_search へ降格させない
    if bool(extract_urls(text)) and resolved_mode not in {"x_timeline", "x_search", "img_thread", "img_top5", "image_search"}:
        return "browser_read_url"

    if resolved_mode == "browser_read_url":
        # テキスト自体にURLがない（文脈参照）かつ「URL単体」でない場合は browser_search へ
        if not looks_like_url_only_text(text):
            return "browser_search"
        return "browser_read_url"

    return resolved_mode  # type: ignore[return-value]


def classify_research_need(
    user_text: str,
    context: str = "",
    *,
    xcom: Any = None,
    img_helper: Any = None,
) -> dict[str, Any]:
    """detect_reply_research_rules のエイリアス。リサーチ要否およびモードを判定する。"""
    return detect_reply_research_rules(user_text, context=context, xcom=xcom, img_helper=img_helper)
