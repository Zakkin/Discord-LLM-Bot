"""
web_research/helpers_parts/query_and_terms.py

ファクトチェック/画像検索/数式/パズル/日常独白/教示判定、既知語キャッシュ、
深掘り追従判定、文脈話者ラベル除去、検索クエリ構築の補助関数群。
循環参照を防ぐため親モジュール helpers.py には依存しません。
"""

from __future__ import annotations

import logging
import re
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

from lib.text_utils import compact_whitespace as _compact_whitespace
from lib.text_utils import extract_urls

from ..config import (
    _COMMON_KATAKANA_STOPWORDS,
    _DEEPDIVE_CACHE_TTL_SEC,
    _EXPLANATION_KEYWORDS,
    _FACT_CHECK_HEARSAY_RE,
    _FACT_CHECK_KEYWORDS,
    _FACT_CHECK_QUESTION_RE,
    _IMAGE_SEARCH_TRIGGER_KEYWORDS,
    _IMG_DEEPDIVE_FOLLOWUP_KEYWORDS,
    _NEWS_KEYWORDS,
    _ORDINAL_TO_INDEX,
    _PRODUCT_SPEC_KEYWORDS,
    _RECENCY_KEYWORDS,
    _RESEARCH_REQUEST_KEYWORDS,
    _SIMULATION_IMPACT_KEYWORDS,
    _SIMULATION_IMPACT_QUESTION_RE,
    _SOURCE_REQUEST_KEYWORDS,
    _X_DEEPDIVE_FOLLOWUP_KEYWORDS,
    _YEAR_OR_DATE_RE,
    _known_term_cache_max_size,
    _known_term_cache_ttl_sec,
)
from ..topic_investigation import (
    detect_consultation_or_problem_solving_inquiry,
    detect_topic_opinion_inquiry,
)
from .excerpt import _normalize_candidate_term
from .url_and_domain import _contains_any_keyword, _strip_urls

log = logging.getLogger("ollama_bot.common.web_research")

# ---------------------------------------------------------------------------
# Module-level state for term cache (shared with helpers.py)
# ---------------------------------------------------------------------------

_known_term_cache: OrderedDict[str, float] = OrderedDict()

# ---------------------------------------------------------------------------
# Fact-check, Simulation & Image-search helpers
# ---------------------------------------------------------------------------


def looks_like_simulation_or_impact_verification(text: str, context: str = "") -> bool:
    """〜したらどうなる、人体への影響、致死量などのシミュレーション・客観的検証疑問文であるかを判定する。"""
    combined = f"{text}\n{context}".strip()
    if not combined:
        return False
    if any(kw in combined for kw in _SIMULATION_IMPACT_KEYWORDS):
        return True
    if bool(_SIMULATION_IMPACT_QUESTION_RE.search(combined)):
        return True
    return False


def get_matched_fact_check_pattern(text: str, context: str = "") -> str:
    """発言や文脈がファクトチェック・真偽検証等に合致した際の一致パターン文字列を返却する。"""
    combined = f"{text}\n{context}".strip()
    if not combined:
        return ""
    for kw in _FACT_CHECK_KEYWORDS:
        if kw in combined:
            return f"keyword:{kw}"
    m_fc = _FACT_CHECK_QUESTION_RE.search(combined)
    if m_fc:
        return f"question_re:{m_fc.group(0)}"
    m_hs = _FACT_CHECK_HEARSAY_RE.search(combined)
    if m_hs:
        return f"hearsay_re:{m_hs.group(0)}"
    if looks_like_simulation_or_impact_verification(text, context):
        return "simulation_impact"
    return ""


def looks_like_fact_check_or_verification(text: str, context: str = "") -> bool:
    """発言や文脈がファクトチェック・真偽検証・公式設定確認・伝聞確認・シミュレーション影響検証の依頼であるかを判定する。"""
    return bool(get_matched_fact_check_pattern(text, context))


_IMAGE_URL_EXT_RE = re.compile(r"\.(?:png|jpe?g|webp|gif|bmp)(?:\?.*)?$", re.IGNORECASE)
_DISCORD_CDN_RE = re.compile(
    r"https?://(?:cdn|media)\.discordapp\.(?:com|net)/attachments/[^\s<>\"']+",
    re.IGNORECASE,
)


def looks_like_image_search_request(user_text: str) -> bool:
    """発言が添付画像や画像に関する人物・キャラクター・元ネタ・出典の特定要求であるかを判定する。"""
    if not user_text:
        return False
    if any(kw in user_text for kw in _IMAGE_SEARCH_TRIGGER_KEYWORDS):
        return True
    clean = re.sub(r"[\s\?？!！、。・「」『』]+", "", user_text)
    if any(kw in clean for kw in _IMAGE_SEARCH_TRIGGER_KEYWORDS):
        return True
    if re.search(r"(?:これ|このキャラ|この人|この娘|何のキャラ|何の画像)[はが]?(?:誰|だれ|何|なに)", clean):
        return True
    if re.search(r"(?:誰|だれ)[なん]?だ[よ]?(?:これ|この)", clean):
        return True
    return False


def has_image_context(user_text: str, context: str = "") -> bool:
    """発言や文脈内に添付画像、画像解析内容、画像URLが存在するかを判定する。"""
    combined = f"{user_text}\n{context}".strip()
    if not combined:
        return False
    if any(marker in combined for marker in ("添付画像", "画像解析内容", "[画像]", "画像URL", "画像ファイル", "attachment")):
        return True
    if _DISCORD_CDN_RE.search(combined):
        return True
    for u in extract_urls(combined):
        if _IMAGE_URL_EXT_RE.search(u):
            return True
    return False


# ---------------------------------------------------------------------------
# Demonstrative & Known-term cache utilities
# ---------------------------------------------------------------------------

_KATAKANA_TO_HIRAGANA = str.maketrans(
    "ァアィイゥウェエォオカガキギクグケゲコゴサザシジスズセゼソゾタダチヂッツヅテデトドナニヌネノハバパヒビピフブプヘベペホボポマミムメモャヤュユョヨラリルレロヮワヰヱヲンヴヵヶ",
    "ぁあぃいぅうぇえぉおかがきぎくぐけげこごさざしじすずせぜそぞただちぢっつづてでとどなにぬねのはばぱひびぴふぶぷへべぺほぼぽまみむめもゃやゅゆょよらりるれろゎわゐゑをんゔゕゖ",
)

_DEMONSTRATIVE_TERMS_HIRAGANA = frozenset({
    "こいつ", "そいつ", "あいつ", "どいつ",
    "こやつ", "そやつ", "あやつ",
    "これ", "それ", "あれ", "どれ",
    "ここ", "そこ", "あそこ",
    "こっち", "そっち", "あっち", "どっち",
    "この", "その", "あの", "どの",
    "あなた",
})


def _is_demonstrative_term(term: str) -> bool:
    """候補語が指示代名詞（または人称代名詞「あなた」）であるかをカナ折り畳みで判定する。"""
    raw = str(term or "").strip()
    if not raw or raw == "ドイツ":
        return False
    folded = raw.translate(_KATAKANA_TO_HIRAGANA)
    return folded in _DEMONSTRATIVE_TERMS_HIRAGANA


def _known_term_cache_key(term: str) -> str:
    return _normalize_candidate_term(term).lower()


def _prune_known_term_cache(*, now: float | None = None) -> None:
    now_value = float(now if now is not None else time.monotonic())
    ttl_sec = _known_term_cache_ttl_sec()
    expired_before = now_value - ttl_sec

    stale_keys = [key for key, seen_at in _known_term_cache.items() if float(seen_at or 0.0) < expired_before]
    for key in stale_keys:
        _known_term_cache.pop(key, None)

    max_size = _known_term_cache_max_size()
    while len(_known_term_cache) > max_size:
        _known_term_cache.popitem(last=False)


def _clear_known_term_cache() -> None:
    _known_term_cache.clear()


def _is_known_term_cached(term: str) -> bool:
    key = _known_term_cache_key(term)
    if not key:
        return False
    _prune_known_term_cache()
    return key in _known_term_cache


# ---------------------------------------------------------------------------
# Utterance classification guards (math / puzzle / daily monologue / greeting)
# ---------------------------------------------------------------------------

_SCIENTIFIC_NOTATION_PATTERN = re.compile(
    r"(?<![A-Za-z0-9_])[-+]?(?:\d+(?:\.\d+)?|\.\d+)[eE][+-]?\d+(?![A-Za-z0-9_])"
)
_MATH_CALCULATION_PATTERN = re.compile(
    r"(?<![A-Za-z0-9_])\d+\s*[\+\-\*\/×÷^]\s*\d+"
)
_MATH_EXPLANATION_PATTERN = re.compile(
    r"(?:10の(?:累乗|べき乗|乗)|指数(?:表記)?|科学(?:的)?表記|累乗を表す|記号[「『\"']?[eE][」』\"']?の意味)",
    re.IGNORECASE,
)


def looks_like_scientific_notation_or_math(text: str) -> bool:
    """発言が科学的指数表記（例: 12e23, 1e10 等）や単純計算式、数学的表記の意味質問であるかを判定する。
    これらは外部Web調査ではなくLLM自身の推論・数学知識で答えるべき対象である。
    """
    normalized = str(text or "").strip()
    if not normalized:
        return False
    if _SCIENTIFIC_NOTATION_PATTERN.search(normalized):
        return True
    if _MATH_CALCULATION_PATTERN.search(normalized):
        return True
    if _MATH_EXPLANATION_PATTERN.search(normalized):
        return True
    return False


_PUZZLE_ARROW_PATTERN = re.compile(r"(?:→|->|=>|⇒)")
_PUZZLE_BLANK_PATTERN = re.compile(r"[○◯□？\?]")
_PUZZLE_HINT_PATTERN = re.compile(
    r"(?:^|[\s、,。])ヒント(?:[、,.:：\s]|は|として|だと)|"
    r"(?:[0-9０-９一二三四五六七八九十]+(?:つ|個)?\s*)?画数(?:が|を|に|は|の|で|増|減)|"
    r"(?:文字数|母音|子音|アナグラム|なぞなぞ|謎解き|並び替え|穴埋め|法則)(?:は|が|に|の|で|を|：|:)",
    re.IGNORECASE,
)


def looks_like_puzzle_or_riddle(text: str) -> bool:
    """発言が文字パズル、なぞなぞ、暗号の出題やヒント提示であるかを判定する。
    これらは外部Web調査ではなくLLM自身の推論・言語知識で答えるべき対象である。
    """
    normalized = str(text or "").strip()
    if not normalized:
        return False

    if _PUZZLE_HINT_PATTERN.search(normalized):
        return True

    arrow_matches = _PUZZLE_ARROW_PATTERN.findall(normalized)
    has_blank = bool(_PUZZLE_BLANK_PATTERN.search(normalized))

    if len(arrow_matches) >= 2 and has_blank:
        return True
    if len(arrow_matches) >= 1 and re.search(r"(?:→|->|=>|⇒)\s*[○◯□？\?]", normalized):
        return True

    return False


_DAILY_ACTION_VERB_RE = re.compile(
    r"(?:"
    # 調理・食事・飲食
    r"(?:焼く|焼いた|焼いてる|焼きます|焼こう|食べる|食べた|食べてる|食べます|食べよう|食う|食った|食ってる|食おう|飲む|飲んだ|飲んでる|飲みます|飲もう|作る|作った|作ってる|作ります|作ろう|炒める|炒めた|炒めてる|炒めよう|煮る|煮た|煮てる|煮よう|茹でる|茹でた|茹でてる|茹でよう|揚げる|揚げた|揚げてる|揚げよう|炊く|炊いた|炊いてる|温める|温めた|温めてる|自炊|料理する|調理する)"
    r"|"
    # 購買・入手
    r"(?:買っ(?:てきた|た|てくる|てみた)|買います|買いに行く|買おう|ポチっ(?:た|てる)|届い(?:た|てる)|仕入れ(?:た|てきた)|注文し(?:た|てる))"
    r"|"
    # 移動・外出・生活・作業
    r"(?:に?行く|行っ(?:た|てきた|てくる)|行きます|行こう|帰る|帰っ(?:た|てきた)|帰宅し(?:た|てる)|出かけ(?:る|た|てる)|散歩し(?:る|た|てる)|寝る|寝た|起きた|昼寝し(?:る|た|てる)|作業し(?:る|た|てる)|掃除し(?:る|た|てる)|洗濯し(?:る|た|てる)|片付け(?:る|た|てる)|遊(?:ぶ|んだ|んでる)|プレイし(?:る|た|てる))"
    r")",
    re.IGNORECASE,
)


def looks_like_daily_action_or_monologue(text: str) -> bool:
    """発言が日常行動報告、調理・食事、購買、近況独白などの平文であるかを判定する。

    疑問符（? / ？）や質問表現（「って何」「とは」「教えて」「知ってる」等）を含まず、
    「〜で焼く」「〜食べる」「〜買ってきた」「〜に行く」などの日常行動・独白である場合、
    未知カタカナ語が含まれていてもスラング/未知語Webリサーチ誤爆を抑制する。
    """
    normalized = str(text or "").strip()
    if not normalized:
        return False

    # 1. URLが含まれる場合はWebリサーチ対象として保護
    if extract_urls(normalized):
        return False

    # 2. 疑問符が含まれる場合は質問文とみなす
    if any(q in normalized for q in ("?", "？")):
        return False

    # 3. 調査・検索・出典要求キーワードが含まれる場合はリサーチ対象
    if _contains_any_keyword(normalized, _RESEARCH_REQUEST_KEYWORDS + _SOURCE_REQUEST_KEYWORDS):
        return False

    # 4. 疑問詞・質問表現・説明要求マーカーが含まれる場合は除外
    question_markers = (
        "って何", "ってなに", "とは何", "とはなに", "何それ", "なにそれ", "何者",
        "の意味", "どういうこと", "どういう意味", "どう思う", "どうですか", "どうなの", "どうなん",
        "教えて", "教えろ", "説明して", "説明しろ", "知ってる", "知ってますか", "知ってる？",
        "何", "なに", "誰", "だれ", "どう", "どこ", "いつ", "なぜ", "なんで",
        "kwsk", "方法", "やり方", "やりかた", "仕方", "しかた",
        "聞きたい", "困って", "途方に暮れ", "どうすりゃ", "どうすれば",
        "してる人いない", "やってる人いない", "いい方法", "代替", "対策",
    )
    if any(marker in normalized for marker in question_markers):
        return False

    # 5. 「とは」「というのは」などの定義質問文の除外
    if "とは" in normalized or "というのは" in normalized:
        return False

    # 6. ファクトチェック・シミュレーション疑問・画像特定要求の除外
    if looks_like_fact_check_or_verification(normalized):
        return False
    if looks_like_simulation_or_impact_verification(normalized):
        return False
    if looks_like_image_search_request(normalized):
        return False

    # 7. 日常行動・調理・食事・購買・生活独白パターンの検出
    if _DAILY_ACTION_VERB_RE.search(normalized):
        return True

    return False


def _is_greeting_or_pure_chitchat(text: str) -> bool:
    """発言が一般的な挨拶・相槌・笑い表現などの定型句だけで構成されているかを判定する。"""
    cleaned = _compact_whitespace(re.sub(r"[!！?？〜～wW。、.\s\-_/]+", "", text)).lower()
    if not cleaned:
        return True
    greetings = {
        # 挨拶
        "こんにちは", "こんにちわ", "こんばんは", "こんばんわ", "おはよう", "おやすみ",
        "お疲れ様", "お疲れ様です", "お疲れ", "おつかれ", "おつかれさま", "よろしく",
        "よろしくお願いします", "よろしくね", "ありがとう", "ありがとうございます",
        "サンキュー", "どうも", "バイバイ", "またね", "じゃあね",
        # 相槌・返事・日常リアクション
        "なるほど", "そうなんだ", "確かに", "たしかに", "それな", "わかる", "わかります",
        "うん", "はい", "いいえ", "ううん", "了解", "了解です", "りょ", "オッケー", "おっけー",
        "オーケー", "ok", "草", "笑", "ワロタ", "草生える", "すげえ", "すごい", "やばい",
        # 動作確認・テスト
        "テスト", "てすと", "チェック",
    }
    return cleaned in greetings


# ---------------------------------------------------------------------------
# Context term reference & Deep-dive followup detection
# ---------------------------------------------------------------------------


def _looks_like_context_term_reference(text: str) -> bool:
    """Return True when the latest utterance clearly asks about a term in context."""
    normalized = _compact_whitespace(_strip_urls(text))
    if not normalized:
        return False
    has_target = _contains_any_keyword(normalized, ("これ", "それ", "あれ", "この", "その", "さっき", "今の"))
    has_explanation = _contains_any_keyword(normalized, _EXPLANATION_KEYWORDS) or any(
        marker in normalized for marker in ("?", "？")
    )
    return bool(has_target and has_explanation)


def _extract_ordinal_index(text: str) -> int | None:
    """テキストから序数インデックスを抽出する。見つからなければ None。"""
    for token, idx in _ORDINAL_TO_INDEX.items():
        if token in text:
            return idx
    return None


def _is_explicit_fresh_research_request(text: str, cached_mode: str, xcom: Any, img_helper: Any) -> bool:
    """直前キャッシュの深掘りではなく、新規取得として扱うべき明示要求を判定する。"""
    normalized = str(text or "").strip()
    if not normalized:
        return False

    if cached_mode == "x_timeline":
        try:
            return bool(xcom.is_x_timeline_request(normalized))
        except Exception:
            return False

    if cached_mode == "img_top5":
        try:
            if hasattr(img_helper, "is_img_top_request") and img_helper.is_img_top_request(normalized):
                return True
            if hasattr(img_helper, "is_img_thread_url") and img_helper.is_img_thread_url(normalized):
                return True
        except Exception:
            return False

    return False


def detect_deepdive_followup(
    user_text: str,
    last_research_cache: dict | None,
    *,
    xcom: Any = None,
    img_helper: Any = None,
    ttl_sec: float | None = None,
) -> dict[str, Any]:
    """直前の調査結果に対する深掘りフォローアップかどうかを判定する。

    Args:
        user_text: ユーザーの最新メッセージ
        last_research_cache: _channel_research_cache[cid] の値
        xcom: X.com ヘルパーモジュール
        img_helper: img2channet ヘルパーモジュール
        ttl_sec: キャッシュ有効期限秒数（未指定時は _DEEPDIVE_CACHE_TTL_SEC）

    Returns:
        {
            "is_deepdive": bool,
            "deepdive_mode": str,    # "img_thread" / "x_deepdive" / ""
            "target_url": str,       # img_thread の場合のURL（空文字の場合あり）
            "reason": str,
        }
    """
    _no_deepdive: dict[str, Any] = {
        "is_deepdive": False,
        "deepdive_mode": "",
        "target_url": "",
        "reason": "",
    }

    if not last_research_cache or not isinstance(last_research_cache, dict):
        return _no_deepdive

    effective_ttl = _DEEPDIVE_CACHE_TTL_SEC if ttl_sec is None else ttl_sec
    cached_at = float(last_research_cache.get("timestamp", 0.0) or 0.0)
    if cached_at > 0 and (time.monotonic() - cached_at) > effective_ttl:
        return _no_deepdive

    cached_mode = str(last_research_cache.get("mode") or "").strip()
    normalized = str(user_text or "").strip()
    if _is_explicit_fresh_research_request(normalized, cached_mode, xcom, img_helper):
        return _no_deepdive

    if cached_mode == "img_top5":
        if not _contains_any_keyword(normalized, _IMG_DEEPDIVE_FOLLOWUP_KEYWORDS):
            return _no_deepdive

        threads: list[dict] = list(last_research_cache.get("threads") or [])
        target_url = ""
        ordinal_idx = _extract_ordinal_index(normalized)
        if threads:
            if ordinal_idx is not None and ordinal_idx < len(threads):
                target_url = str(threads[ordinal_idx].get("url") or "").strip()
            else:
                best = max(threads, key=lambda t: int(t.get("res_count") or 0), default=None)
                if best:
                    target_url = str(best.get("url") or "").strip()

        return {
            "is_deepdive": True,
            "deepdive_mode": "img_thread",
            "target_url": target_url,
            "reason": "img_top5へのフォローアップ",
        }

    if cached_mode == "x_timeline":
        if not _contains_any_keyword(normalized, _X_DEEPDIVE_FOLLOWUP_KEYWORDS):
            return _no_deepdive

        return {
            "is_deepdive": True,
            "deepdive_mode": "x_deepdive",
            "target_url": "",
            "reason": "x_timelineへのフォローアップ",
        }

    return _no_deepdive


# ---------------------------------------------------------------------------
# Query construction & Teaching/Context sanitization helpers
# ---------------------------------------------------------------------------


def _choose_query(user_text: str, context: str) -> str:
    from lib.discord_utils import strip_discord_mentions
    clean_user = strip_discord_mentions(user_text)
    user_candidate = _compact_whitespace(_strip_urls(clean_user))
    if user_candidate:
        return user_candidate

    urls = extract_urls(clean_user or user_text)
    if urls:
        return urls[0]
    return ""


def _build_context_enriched_query(
    user_text: str,
    context: str,
    named_terms: list[str],
    context_named_terms: list[str],
    *,
    has_dialogue_meme: bool = False,
    dialogue_terms: list[str] | None = None,
) -> str:
    """最新発言の固有名詞と直近文脈の共起固有名詞（Context Co-occurrence）を

    結合した検索クエリを生成する。
    """
    base_terms: list[str] = []
    seen_lower: set[str] = set()

    for t in (dialogue_terms or []) + named_terms:
        if not t:
            continue
        key = t.lower()
        if key not in seen_lower:
            seen_lower.add(key)
            base_terms.append(t)

    if not base_terms:
        return _choose_query(user_text, context)

    ctx_terms_to_add: list[str] = []
    for ct in context_named_terms:
        if not ct:
            continue
        key = ct.lower()
        if key not in seen_lower:
            seen_lower.add(key)
            ctx_terms_to_add.append(ct)
            if len(ctx_terms_to_add) >= 2:
                break

    terms_to_join = base_terms[:3] + ctx_terms_to_add
    if terms_to_join:
        return " ".join(terms_to_join)

    return _choose_query(user_text, context)


def looks_like_user_teaching_or_definition(text: str) -> bool:
    """ユーザーがAIに知識・設定・定義を教えている文かどうかを判定する。

    例:
    - 「ワスとは、2026年8月28日に〜キャラクターの名称です。〜の姿がワスです」
    - 「玉ちゃんはホモです。覚えてください。」
    - 「〇〇は〜のことだよ」
    """
    normalized = str(text or "").strip()
    if not normalized:
        return False

    # 疑問表現・調査要求表現が含まれている場合は除外
    has_question_or_query = any(
        marker in normalized
        for marker in (
            "?", "？", "何", "なに", "誰", "だれ", "どう", "どこ", "いつ", "なぜ", "なんで",
            "教えて", "教えろ", "説明して", "説明しろ", "調べて", "調べろ", "検索して", "検索しろ",
            "知ってる", "知ってる？", "kwsk", "どういうこと", "何者", "ソース", "出典",
        )
    )
    if has_question_or_query:
        return False

    # 記憶・教示・定義構文の検出
    if any(mem_req in normalized for mem_req in ("覚えて", "記憶して", "おぼえて")):
        return True

    definition_endings = (
        "です", "である", "のこと", "のことです", "の事", "の事です",
        "の名称", "の名称です", "の名前", "の名前です", "の姿", "の姿です",
        "キャラクター", "キャラクターです", "キャラです", "キャラ",
        "だよ", "だね", "なんだ", "だ。", "です。", "である。", "こと。", "名称。"
    )
    if "とは" in normalized and any(normalized.endswith(ending) for ending in definition_endings):
        return True

    if any(marker in normalized for marker in ("の名称", "の名前", "の姿が", "のことです", "のことだよ")) and any(
        normalized.endswith(ending) for ending in definition_endings
    ):
        return True

    return False


_CONTEXT_LINE_SPEAKER_PREFIX_RE = re.compile(
    r"^(?:\[\d{1,2}:\d{2}(?::\d{2})?\]\s*)?"
    r"[^:：\n]{1,48}?"
    r"(?:\s*(?:\[(?:独立発言|>>[^\]]+)\]|（>>[^）]+）|\(>>[^)]+\)))?"
    r"\s*[:：]\s*"
)
_CONTEXT_REPLY_BRACKET_RE = re.compile(
    r"\[>>[^\]]+\]|（(?:あなたの「[^」]*」|[^）]+?)への返信）|\((?:>>[^)]+|[^)]+?への返信)\)"
)
_SENRYU_YOMITE_LINE_RE = re.compile(r"^\s*詠み手\s*[:：].*$", re.MULTILINE)


def _strip_context_speaker_and_meta_labels(context_text: str) -> str:
    """会話履歴テキストから『[HH:MM] 話者名 [>>返信先 への返信]:』のプレフィックスや『詠み手:』行を除去し、本文のみを返す。"""
    if not context_text:
        return ""
    cleaned_lines: list[str] = []
    for raw_line in str(context_text).splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith(("System:", "system:")) or "内心のメモ:" in line:
            continue
        if _SENRYU_YOMITE_LINE_RE.match(line):
            continue
        # 先頭の [HH:MM] 話者名 [>>...]: を除去
        body = _CONTEXT_LINE_SPEAKER_PREFIX_RE.sub("", line)
        # 文中に残った [>>... への返信] 等のブラケットも除去
        body = _CONTEXT_REPLY_BRACKET_RE.sub(" ", body).strip()
        if body:
            cleaned_lines.append(body)
    return "\n".join(cleaned_lines)


_QUESTION_PATTERNS: re.Pattern[str] = re.compile(
    r"[?？]|(?:って(?:何|なに)|(?<!こ)とは(?:何|なに)?|教えて|知ってる|ですか|ますか|でしょうか)"
)


def _collect_rule_trigger_flags(
    normalized_user_text: str,
    normalized_context: str,
    *,
    xcom: Any,
    img_helper: Any,
    conversational_followup: bool,
    mode: str = "auto",
    is_fact_check: bool | None = None,
    context_url_ref_fn: Callable[[str, bool], bool] | None = None,
) -> dict[str, Any]:
    """返信前調査ルールで使用するURL・時事・専門仕様・真偽検証等のトリガー群を集約判定する。"""
    user_urls = extract_urls(normalized_user_text)
    # 内部システムメモ（System: や 内心のメモ:）に記載されたURLはユーザーが指示したものではないため除外
    clean_context_lines = [
        line for line in normalized_context.splitlines()
        if not (line.strip().startswith("System:") or "内心のメモ:" in line or line.strip().startswith("system:"))
    ]
    clean_context_text = "\n".join(clean_context_lines)
    clean_combined = "\n".join(part for part in (normalized_user_text, clean_context_text) if part).strip()
    context_urls = extract_urls(clean_context_text)

    context_url_reference = (
        bool(context_urls)
        and not user_urls
        and bool(context_url_ref_fn(normalized_user_text, conversational_followup) if context_url_ref_fn else False)
    )
    urls = user_urls or (context_urls if context_url_reference else [])
    url_present = bool(urls)
    x_timeline_flag = bool(xcom is not None and xcom.is_x_timeline_request(normalized_user_text))
    x_search_flag = bool(xcom is not None and hasattr(xcom, "is_x_search_request") and xcom.is_x_search_request(normalized_user_text))
    img_top5_flag = bool(img_helper is not None and img_helper.is_img_top_request(normalized_user_text))
    user_img_thread = bool(img_helper is not None and hasattr(img_helper, "is_img_thread_url") and img_helper.is_img_thread_url(normalized_user_text))
    context_img_thread = bool(context_url_reference and img_helper is not None and hasattr(img_helper, "is_img_thread_url") and img_helper.is_img_thread_url(clean_combined))
    img_thread_flag = user_img_thread or context_img_thread
    source_request = _contains_any_keyword(normalized_user_text, _SOURCE_REQUEST_KEYWORDS)
    simulation_impact_flag = looks_like_simulation_or_impact_verification(normalized_user_text, normalized_context)
    image_search_req = looks_like_image_search_request(normalized_user_text)
    image_context_present = has_image_context(normalized_user_text, normalized_context)
    image_search_flag = bool(image_search_req and image_context_present)
    research_request = (
        source_request
        or _contains_any_keyword(normalized_user_text, _RESEARCH_REQUEST_KEYWORDS)
        or simulation_impact_flag
        or image_search_flag
    )
    recency_flag = (
        x_timeline_flag
        or x_search_flag
        or _contains_any_keyword(normalized_user_text, _RECENCY_KEYWORDS)
        or bool(_YEAR_OR_DATE_RE.search(normalized_user_text))
    )
    # 「まだ〜してないよ」等の疑問符を含まない個人の過去・未消化報告で、他の時事語（最新・今日・現在・ニュース等）がない場合は recency_flag を立てない
    if recency_flag and "まだ" in normalized_user_text:
        other_recency_kws = tuple(kw for kw in _RECENCY_KEYWORDS if kw not in ("まだ", "配布"))
        has_other_recency = any(kw in normalized_user_text for kw in other_recency_kws)
        has_question = "?" in normalized_user_text or "？" in normalized_user_text or bool(_QUESTION_PATTERNS.search(normalized_user_text))
        if not has_other_recency and not has_question:
            recency_flag = False
    news_flag = _contains_any_keyword(normalized_user_text, _NEWS_KEYWORDS)
    product_spec_flag = _contains_any_keyword(normalized_user_text, _PRODUCT_SPEC_KEYWORDS)
    topic_inquiry = detect_topic_opinion_inquiry(normalized_user_text)
    topic_opinion_flag = bool(topic_inquiry.get("is_opinion_inquiry"))
    consultation_inquiry = detect_consultation_or_problem_solving_inquiry(normalized_user_text, normalized_context)
    consultation_flag = bool(consultation_inquiry.get("is_consultation_inquiry"))
    if is_fact_check is True:
        matched_fc_pattern = "explicit_is_fact_check"
    elif is_fact_check is False:
        matched_fc_pattern = ""
    elif str(mode or "").strip().lower() in {"fact_check", "factcheck", "deep", "deep_research"}:
        matched_fc_pattern = f"mode:{mode}"
    else:
        matched_fc_pattern = get_matched_fact_check_pattern(normalized_user_text, normalized_context)
    fact_check_flag = bool(matched_fc_pattern)
    derivation_hard_trigger = bool(
        url_present or source_request or research_request or recency_flag
        or news_flag or product_spec_flag or fact_check_flag
        or img_thread_flag or img_top5_flag or x_timeline_flag
        or x_search_flag or image_search_flag
        or topic_opinion_flag or consultation_flag or simulation_impact_flag
    )
    return {
        "clean_context_text": clean_context_text, "clean_combined": clean_combined,
        "context_url_reference": context_url_reference, "urls": urls, "url_present": url_present,
        "x_timeline_flag": x_timeline_flag, "x_search_flag": x_search_flag,
        "img_top5_flag": img_top5_flag, "img_thread_flag": img_thread_flag,
        "source_request": source_request, "simulation_impact_flag": simulation_impact_flag,
        "image_search_flag": image_search_flag, "research_request": research_request,
        "recency_flag": recency_flag, "news_flag": news_flag, "product_spec_flag": product_spec_flag,
        "topic_inquiry": topic_inquiry, "topic_opinion_flag": topic_opinion_flag,
        "consultation_inquiry": consultation_inquiry, "consultation_flag": consultation_flag,
        "matched_fc_pattern": matched_fc_pattern, "fact_check_flag": fact_check_flag,
        "derivation_hard_trigger": derivation_hard_trigger,
    }


def _filter_context_named_terms(
    normalized_context: str,
    raw_context_terms: list[str],
    named_terms: list[str],
) -> list[str]:
    """会話文脈から抽出した固有名詞候補のうち、話者名・ロール名・最新発言との重複を除外して上位3語を返す。"""
    speaker_re = re.compile(
        r"^(?:\[\d{1,2}:\d{2}(?::\d{2})?\]\s*)?([^\[\(:：\n]+?)\s*(?:\[[^\]]*\]|\([^)]*\))?\s*[:：]",
        re.M,
    )
    context_speakers = {m.group(1).strip() for m in speaker_re.finditer(normalized_context) if m.group(1).strip()}
    # 本文中の相手呼びかけ（例: 「マーモンさん」等）からも話者・相手呼称を抽出して除外
    honorific_re = re.compile(r"([A-Za-z0-9ァ-ヶー一-龥]{2,})(?:さん|くん|君|ちゃん|様|氏)")
    for m in honorific_re.finditer(normalized_context):
        h_name = m.group(1).strip()
        if h_name:
            context_speakers.add(h_name)

    user_terms_lower = {ut.lower() for ut in named_terms}
    role_stop = {"assistant", "user", "system", "bot"}
    context_named_terms: list[str] = []
    for ct in raw_context_terms:
        ct_clean = ct.strip()
        if (
            not ct_clean
            or ct_clean.lower() in role_stop
            or any(ct_clean == sp or sp.startswith(ct_clean) or ct_clean in sp for sp in context_speakers)
        ):
            continue
        if ct_clean.lower() not in user_terms_lower and ct_clean not in context_named_terms:
            context_named_terms.append(ct_clean)
    return context_named_terms[:3]


def _filter_meaningful_unknown_candidates(
    raw_term_candidates: list[str],
    normalized_user_text: str,
    generic_stopwords_lower: set[str],
) -> list[str]:
    """未知語・スラング候補からストップワード・指示代名詞・既知語・一般漢字形状を除外する。"""
    meaningful_unknown_candidates: list[str] = []
    for t in raw_term_candidates:
        if not t:
            continue
        t_norm = _normalize_candidate_term(t)
        if (
            len(t_norm) >= 2
            and t_norm.lower() not in generic_stopwords_lower
            and t_norm not in _COMMON_KATAKANA_STOPWORDS
            and not _is_demonstrative_term(t_norm)
            and not _is_known_term_cached(t_norm)
        ):
            if len(t_norm) <= 3 and re.fullmatch(r"[\u4E00-\u9FFF]{1,3}", t_norm):
                log.info(
                    "[research-rules] suppressed slang candidate: term=%r reason=common_kanji_shape",
                    t_norm,
                )
                continue
            if 4 <= len(t_norm) <= 6 and re.fullmatch(r"[\u4E00-\u9FFF]{4,6}", t_norm):
                is_merged_kanji = False
                for tail_len in (2, 3):
                    prefix_len = len(t_norm) - tail_len
                    if 1 <= prefix_len <= 3:
                        tail = t_norm[-tail_len:]
                        if any(
                            f"{tail}{marker}" in normalized_user_text
                            for marker in ("って", "は", "が", "を", "の", "に")
                        ):
                            is_merged_kanji = True
                            break
                if is_merged_kanji:
                    log.info(
                        "[research-rules] suppressed slang candidate: term=%r reason=merged_kanji_shape",
                        t_norm,
                    )
                    continue
            meaningful_unknown_candidates.append(t_norm)
    return meaningful_unknown_candidates


def _build_rule_reasons(
    *,
    image_search_flag: bool,
    img_thread_flag: bool,
    img_top5_flag: bool,
    x_timeline_flag: bool,
    x_search_flag: bool,
    url_present: bool,
    source_request: bool,
    research_request: bool,
    recency_flag: bool,
    news_flag: bool,
    product_spec_flag: bool,
    unknown_term_flag: bool,
    topic_opinion_flag: bool,
    consultation_flag: bool,
    fact_check_flag: bool,
    simulation_impact_flag: bool,
    slang_or_unknown_trigger: bool,
    character_or_context_entity_trigger: bool,
) -> list[str]:
    """発火した各種フラグから一貫した順序で rule_reasons リストを組み立てる。"""
    flag_pairs = (
        (image_search_flag, "image_search_request"),
        (img_thread_flag, "img_thread"),
        (img_top5_flag, "img_top5"),
        (x_timeline_flag, "x_timeline"),
        (x_search_flag, "x_search"),
        (url_present, "url_present"),
        (source_request, "source_request"),
        (research_request, "explicit_research_request"),
        (recency_flag, "recency"),
        (news_flag, "news"),
        (product_spec_flag, "product_spec"),
        (unknown_term_flag, "unknown_term"),
        (topic_opinion_flag, "topic_opinion_inquiry"),
        (consultation_flag, "consultation_problem_solving"),
        (fact_check_flag, "fact_check"),
        (simulation_impact_flag, "simulation_impact_verification"),
        (slang_or_unknown_trigger, "slang_or_unknown_candidate"),
        (character_or_context_entity_trigger, "Character_Dialogue_Or_Context_Entity_Research"),
    )
    return [label for enabled, label in flag_pairs if enabled]
