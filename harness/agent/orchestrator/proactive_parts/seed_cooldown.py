"""AIエージェント・ハーネス オーケストレーター 自発発言の種クールダウン・話題回避ヘルパー (§212)

proactive.py / proactive_parts/prompts_mixin.py / monologue.py から共有される、
種の使用記録・クールダウン選定・直近話題の短要約生成を担う純粋・状態ヘルパー群。
循環参照防止のため、親の proactive モジュールを import しないこと。
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence, Set as AbstractSet
import contextlib
from dataclasses import dataclass, field
import random
import re
from typing import Any, TypeVar

from lib.text_utils import normalize_compare_text as _normalize_compare_text
from .helpers import _episode_field

T = TypeVar("T")

# =============================================================================
# §212 自発発言の種クールダウン・話題回避定数
# =============================================================================
DEFAULT_PROACTIVE_SEED_COOLDOWN_SEC: float = 21600.0  # 6時間
DEFAULT_PROACTIVE_RECENT_TOPICS_LIMIT: int = 10
PROACTIVE_RECENT_TOPIC_ITEM_MAX_CHARS: int = 40
PROACTIVE_SEED_USAGE_MAX_ENTRIES: int = 500
DUPLICATE_REJECTION_VERDICTS: frozenset[str] = frozenset({"duplicate", "discussed_topic"})

_IMG_THREAD_URL_RE = re.compile(
    r"(?:https?://)?([a-z0-9-]+)\.2chan\.net/[^/\s]+/res/(\d+)\.htm",
    re.IGNORECASE,
)
_IMG_RES_NO_RE = re.compile(r"res/(\d+)\.htm", re.IGNORECASE)
_X_STATUS_URL_RE = re.compile(r"/status/(\d+)", re.IGNORECASE)
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_MENTION_RE = re.compile(r"<[@#]!?\d+>")
_TOPIC_TERM_EXTRACT_RE = re.compile(
    r"[\u4e00-\u9fff]{2,}|[ァ-ヶー]{2,}|[a-zA-Z0-9]{2,}"
)
_QUOTED_PHRASE_RE = re.compile(r"[「『]([^「」『』]{2,24})[」』]")
_TOPIC_SUMMARY_STOPWORDS: frozenset[str] = frozenset({
    "最近", "今日", "昨日", "明日", "今夜", "自分", "話題", "感じ", "本当",
    "みんな", "ちょっと", "みたい", "そういえば", "ところで", "やっぱり",
    "なんか", "一応", "結構", "すごく", "とても", "かなり", "少し",
    "こと", "もの", "とき", "ところ", "わけ", "ほう", "ため",
    "情報源", "参照内容", "本文", "スレ", "投稿", "記事", "話",
    "感想", "面白", "最高", "素敵", "気分", "気持", "一緒", "時間", "予定",
})


@dataclass
class ProactiveSeedSelection:
    """自発発言の1回分の種選択と生成プロンプトを束ねるデータ構造。"""

    source: str
    prompt: str
    seed_ids: list[str] = field(default_factory=list)
    topic_label: str = ""
    details: str = ""
    items: list[dict[str, Any]] = field(default_factory=list)
    block_text: str = ""
    used_cooldown_fallback: bool = False


def normalize_seed_key(text: str, *, max_len: int = 80) -> str:
    """種の比較・識別向けにテキストを正規化する。"""
    normalized = _normalize_compare_text(str(text or ""))
    if not normalized:
        return ""
    return normalized[:max(int(max_len), 1)]


def make_episode_seed_id(ep: Any) -> str:
    """エピソード記憶から一意な種IDを生成する。"""
    ep_id = _episode_field(ep, "id")
    if ep_id is not None and not isinstance(ep_id, bool):
        ep_id_str = str(ep_id).strip()
        if ep_id_str:
            return f"episode:{ep_id_str}"
    summary = str(_episode_field(ep, "summary") or "").strip()
    key = normalize_seed_key(summary)
    return f"episode_text:{key}" if key else ""


def make_topic_hint_seed_id(topic_hint: str) -> str:
    """recent_topic_hint から正規化済みの種IDを生成する。"""
    key = normalize_seed_key(topic_hint)
    return f"topic_hint:{key}" if key else ""


def make_user_interest_seed_id(item: Any) -> str:
    """ユーザー関心事レコードから一意な種IDを生成する。"""
    if isinstance(item, Mapping):
        raw_id = item.get("id")
        if raw_id is not None and not isinstance(raw_id, bool):
            id_str = str(raw_id).strip()
            if id_str:
                return f"user_interest:{id_str}"
        topic = str(item.get("topic") or "").strip()
    else:
        topic = str(item or "").strip()
    key = normalize_seed_key(topic)
    return f"user_interest_topic:{key}" if key else ""


def make_img_thread_seed_id(thread: Any) -> str:
    """ふたばIMGスレッド情報から一意な種IDを生成する。"""
    if isinstance(thread, Mapping):
        url = str(thread.get("url") or "").strip()
        if url:
            m = _IMG_THREAD_URL_RE.search(url)
            if m:
                return f"img_thread:{m.group(1).lower()}:{m.group(2)}"
            m2 = _IMG_RES_NO_RE.search(url)
            if m2:
                return f"img_thread:{m2.group(1)}"
            return f"img_url:{url.lower()[:120]}"
        text = str(thread.get("title") or thread.get("text") or "").strip()
    else:
        text = str(thread or "").strip()
    key = normalize_seed_key(text)
    return f"img_text:{key}" if key else ""


def make_x_post_seed_id(item: Any) -> str:
    """Xタイムライン投稿から一意な種IDを生成する（汎用URLは使わずstatus IDまたは本文正規化）。"""
    if isinstance(item, Mapping):
        url = str(item.get("url") or "").strip()
        if url:
            m = _X_STATUS_URL_RE.search(url)
            if m:
                return f"x_status:{m.group(1)}"
        text = str(item.get("text") or "").strip()
    else:
        text = str(item or "").strip()
    key = normalize_seed_key(text)
    return f"x_text:{key}" if key else ""


def make_monologue_memory_seed_id(item: Any) -> str:
    """モノローグ題材候補の記憶レコードから一意な種IDを生成する。"""
    if isinstance(item, Mapping):
        raw_id = item.get("id")
        if raw_id is not None and not isinstance(raw_id, bool):
            id_str = str(raw_id).strip()
            if id_str:
                return f"monologue_mem:{id_str}"
        content = str(item.get("content") or "").strip()
    else:
        content = str(item or "").strip()
    key = normalize_seed_key(content)
    return f"monologue_mem_text:{key}" if key else ""


def get_proactive_seed_usage(owner: Any) -> dict[str, float]:
    """自発発言の種使用履歴辞書（seed_id -> 最終使用Unix時刻）を遅延初期化して返す。"""
    if owner is None:
        return {}
    usage = getattr(owner, "_proactive_seed_usage", None)
    if not isinstance(usage, dict):
        usage = {}
        with contextlib.suppress(Exception):
            setattr(owner, "_proactive_seed_usage", usage)
    return usage


def record_proactive_seed_usage(
    owner: Any,
    seed_ids: Sequence[str],
    *,
    now: float,
    max_entries: int = PROACTIVE_SEED_USAGE_MAX_ENTRIES,
) -> None:
    """使用した種ID群の最終使用時刻を記録し、上限超過時は古い順に削除する。"""
    if owner is None or not seed_ids:
        return
    usage = get_proactive_seed_usage(owner)
    ts = float(now)
    for raw_sid in seed_ids:
        sid = str(raw_sid or "").strip()
        if sid:
            usage[sid] = ts
    cap = max(int(max_entries or PROACTIVE_SEED_USAGE_MAX_ENTRIES), 10)
    if len(usage) > cap:
        oldest_keys = sorted(usage.keys(), key=lambda k: float(usage.get(k, 0.0)))
        for old_k in oldest_keys[: len(usage) - cap]:
            usage.pop(old_k, None)


def is_seed_in_cooldown(
    usage: Mapping[str, float],
    seed_id: str,
    *,
    now: float,
    cooldown_sec: float,
) -> bool:
    """指定の種IDがクールダウン期間内に使用済みか判定する。"""
    if cooldown_sec <= 0.0 or not seed_id or seed_id not in usage:
        return False
    try:
        last_ts = float(usage[seed_id])
    except (TypeError, ValueError):
        return False
    return (float(now) - last_ts) < float(cooldown_sec)


def seed_overlaps_recent_topics(
    seed_text: str,
    recent_topic_summaries: Sequence[str],
) -> bool:
    """種のテキストが直近の既出話題要約のいずれかと2語以上の実質語で重複するか判定する。"""
    if not seed_text or not recent_topic_summaries:
        return False
    seed_terms = {
        m.lower()
        for m in _TOPIC_TERM_EXTRACT_RE.findall(str(seed_text))
        if m not in _TOPIC_SUMMARY_STOPWORDS and len(m) >= 2
    }
    if len(seed_terms) < 2:
        return False
    for topic in recent_topic_summaries:
        topic_terms = {
            m.lower()
            for m in _TOPIC_TERM_EXTRACT_RE.findall(str(topic or ""))
            if m not in _TOPIC_SUMMARY_STOPWORDS and len(m) >= 2
        }
        if len(seed_terms & topic_terms) >= 2:
            return True
    return False


def select_seeds_with_cooldown(
    candidates: Sequence[tuple[str, T]],
    usage: Mapping[str, float],
    *,
    now: float,
    cooldown_sec: float,
    limit: int = 1,
    exclude_seed_ids: AbstractSet[str] = frozenset(),
    pick_random_fresh: bool = False,
    rng: Any = None,
    recent_topic_summaries: Sequence[str] = (),
    seed_text_fn: Callable[[T], str] | None = None,
) -> tuple[list[tuple[str, T]], bool]:
    """クールダウン外かつ直近話題と非重複の種を優先選定し、全種該当時は最古使用へフォールバックする。

    Returns:
        (selected_pairs, used_cooldown_fallback)
    """
    max_items = max(int(limit or 1), 1)
    eligible: list[tuple[str, T]] = []
    seen_sids: set[str] = set()
    for raw_sid, item in candidates:
        sid = str(raw_sid or "").strip()
        if not sid or sid in exclude_seed_ids or sid in seen_sids:
            continue
        seen_sids.add(sid)
        eligible.append((sid, item))

    if not eligible:
        return [], False

    not_cooled = [
        pair
        for pair in eligible
        if not is_seed_in_cooldown(usage, pair[0], now=now, cooldown_sec=cooldown_sec)
    ]
    if not_cooled:
        if recent_topic_summaries and callable(seed_text_fn):
            fresh = [
                pair for pair in not_cooled
                if not seed_overlaps_recent_topics(seed_text_fn(pair[1]), recent_topic_summaries)
            ]
        else:
            fresh = not_cooled
        pool = fresh if fresh else not_cooled
        used_fb = not bool(fresh)
        if pick_random_fresh and len(pool) > max_items:
            sampler = rng if rng is not None else random
            return list(sampler.sample(pool, max_items)), used_fb
        return pool[:max_items], used_fb

    cooled_sorted = sorted(
        eligible,
        key=lambda pair: float(usage.get(pair[0], 0.0)),
    )
    return cooled_sorted[:1], True


def summarize_utterance_to_topic(
    text: str,
    *,
    max_chars: int = PROACTIVE_RECENT_TOPIC_ITEM_MAX_CHARS,
    is_label: bool = False,
) -> str:
    """発話または題材テキストを短い話題レベル要約（キーワード列または短句）へ圧縮する。"""
    cap = max(int(max_chars or PROACTIVE_RECENT_TOPIC_ITEM_MAX_CHARS), 12)
    cleaned = str(text or "").strip()
    if not cleaned:
        return ""
    cleaned = _URL_RE.sub("", cleaned)
    cleaned = _MENTION_RE.sub("", cleaned)
    cleaned = cleaned.replace("をきっかけに、自発的に話題を振った。", "")
    cleaned = cleaned.replace("から自発的に話題を振った。", "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" \t\r\n-・#*")
    if not cleaned:
        return ""

    if is_label and len(cleaned) <= 16 and not re.search(r"[。！？!?]", cleaned):
        return cleaned

    terms: list[str] = []
    seen_lower: set[str] = set()

    def _add_term(raw: str) -> None:
        t = raw.strip(" \t\r\n「」『』・ー-")
        if not t or len(t) < 2:
            return
        low = t.lower()
        if low in seen_lower or t in _TOPIC_SUMMARY_STOPWORDS or low in _TOPIC_SUMMARY_STOPWORDS:
            return
        if any(low in existing for existing in seen_lower):
            return
        seen_lower.add(low)
        terms.append(t)

    for m in _QUOTED_PHRASE_RE.finditer(cleaned):
        _add_term(m.group(1))
    for m in _TOPIC_TERM_EXTRACT_RE.finditer(cleaned):
        _add_term(m.group(0))

    if terms:
        joined_parts: list[str] = []
        total_len = 0
        for term in terms[:4]:
            sep_len = 1 if joined_parts else 0
            if total_len + sep_len + len(term) > cap:
                break
            joined_parts.append(term)
            total_len += sep_len + len(term)
        if joined_parts:
            return "・".join(joined_parts)
        return terms[0][:cap]

    first_clause = re.split(r"[。！？!?\n]", cleaned, maxsplit=1)[0].strip()
    base = first_clause or cleaned
    return base if len(base) <= cap else f"{base[: cap - 1]}…"


def dedupe_topic_summaries(
    items: Sequence[str],
    *,
    max_items: int = DEFAULT_PROACTIVE_RECENT_TOPICS_LIMIT,
) -> list[str]:
    """話題要約一覧から空要素・正規化重複・高重複話題を除去し、先頭から max_items 件を返す。"""
    cap = max(int(max_items or DEFAULT_PROACTIVE_RECENT_TOPICS_LIMIT), 1)
    result: list[str] = []
    seen_keys: list[str] = []
    seen_term_sets: list[set[str]] = []
    for raw in items:
        summary = str(raw or "").strip()
        if not summary:
            continue
        key = normalize_seed_key(summary, max_len=60)
        if not key:
            continue
        if any(key == prev or (len(key) >= 4 and len(prev) >= 4 and (key in prev or prev in key)) for prev in seen_keys):
            continue
        terms = {m.lower() for m in _TOPIC_TERM_EXTRACT_RE.findall(summary) if m not in _TOPIC_SUMMARY_STOPWORDS}
        if len(terms) >= 2 and any(
            len(terms & prev_t) >= 2 and (len(terms & prev_t) / len(terms | prev_t)) >= 0.65
            for prev_t in seen_term_sets
            if prev_t
        ):
            continue
        seen_keys.append(key)
        seen_term_sets.append(terms)
        result.append(summary)
        if len(result) >= cap:
            break
    return result


def build_proactive_recent_topics_block(
    topic_summaries: Sequence[str],
    *,
    max_items: int = DEFAULT_PROACTIVE_RECENT_TOPICS_LIMIT,
) -> str:
    """直近の自発発言の話題要約一覧を「既に話した話題」プロンプトブロックへ整形する。"""
    deduped = dedupe_topic_summaries(topic_summaries, max_items=max_items)
    if not deduped:
        return ""
    lines = [
        "【既に話した話題（再生成の回避）】",
        "※以下は直近ですでに話した話題です。これらの話題や語句には一切触れず（「〜の話はもうしたから」等の前置きも書かず）、今回指定された別の新しい話題だけを自然に話してください。",
    ]
    for item in deduped:
        lines.append(f"- {item}")
    return "\n".join(lines)


def extract_topics_from_recent_block(recent_topics_block: str) -> list[str]:
    """build_proactive_recent_topics_block の出力から話題要約項目リストを取り出す。"""
    if not recent_topics_block:
        return []
    return [
        ln[2:].strip()
        for ln in str(recent_topics_block).splitlines()
        if ln.startswith("- ") and ln[2:].strip()
    ]
