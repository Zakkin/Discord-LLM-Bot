"""AIエージェント・ハーネス オーケストレーター 自発発話ヘルパー群 (proactive_parts/helpers.py)

proactive.py（および reflection.py の _safe_await）から共有される、
テストの mock.patch 非依存な純粋関数・定数・状態ヘルパーを提供する。
"""
from __future__ import annotations

import contextlib
import inspect
import json
import logging
import re
from typing import Any

from lib.text_utils import normalize_compare_text as _normalize_compare_text

log = logging.getLogger(__name__)

# =============================================================================
# 自発発言エピソード記憶の識別定数・判定 (§83)
# =============================================================================
PROACTIVE_EPISODE_SOURCE_LABEL_MAP: dict[str, str] = {
    "img": "ふたばIMGスレッド",
    "x": "Xタイムライン",
    "user_interest": "ユーザー関心事",
    "memory": "最近の関心題材",
}
PROACTIVE_EPISODE_DEFAULT_LABEL = "自発的な話題"
PROACTIVE_EPISODE_ALL_LABELS: tuple[str, ...] = (
    *PROACTIVE_EPISODE_SOURCE_LABEL_MAP.values(),
    PROACTIVE_EPISODE_DEFAULT_LABEL,
)
PROACTIVE_EPISODE_SUMMARY_SUFFIX_WITH_TOPIC = "をきっかけに、自発的に話題を振った。"
PROACTIVE_EPISODE_SUMMARY_SUFFIX_NO_TOPIC = "から自発的に話題を振った。"
PROACTIVE_EPISODE_SUMMARY_MARKER = "自発的に話題を振った"
PROACTIVE_EPISODE_TAGS: tuple[str, ...] = ("proactive", "spontaneous")
PROACTIVE_EPISODE_WHAT_PREFIXES: tuple[str, ...] = tuple(
    f"情報源: {lbl}" for lbl in PROACTIVE_EPISODE_ALL_LABELS
)
PROACTIVE_EPISODE_FETCH_LIMIT = 15

# =============================================================================
# 第4段階: 自発発言の候補比較選定定数 (§166)
# =============================================================================
PROACTIVE_CANDIDATE_COMPARE_SCOPE = "proactive_discord"
PROACTIVE_CANDIDATE_COMPARE_KIND = "candidate_compare"
PROACTIVE_CANDIDATE_COMPARE_SOURCE_REF = "stage4"
PROACTIVE_CANDIDATE_COMPARE_SUMMARY_MAX_CHARS = 400
PROACTIVE_CANDIDATE_COMPARE_DETAIL_MAX_CHARS = 800
PROACTIVE_CANDIDATE_COMPARE_HEAD_MAX_CHARS = 80


async def _safe_await(val: Any) -> Any:
    """非同期／同期戻り値を安全に待機するヘルパー。"""
    if inspect.isawaitable(val):
        return await val
    return val


def _episode_field(ep: Any, key: str) -> Any:
    return ep.get(key) if isinstance(ep, dict) else getattr(ep, key, None)


def _extract_episode_tag_set(ep: Any) -> set[str]:
    """エピソードの tags / tags_json / key_topics から小文字タグ集合を抽出する。"""
    tag_set: set[str] = set()
    for field_name in ("tags", "tags_json", "key_topics"):
        raw = _episode_field(ep, field_name)
        if not raw:
            continue
        if isinstance(raw, (list, tuple, set)):
            for item in raw:
                t = str(item or "").strip().lower()
                if t:
                    tag_set.add(t)
        elif isinstance(raw, str):
            stripped = raw.strip()
            if stripped.startswith("["):
                try:
                    parsed = json.loads(stripped)
                    if isinstance(parsed, list):
                        for item in parsed:
                            t = str(item or "").strip().lower()
                            if t:
                                tag_set.add(t)
                        continue
                except Exception:
                    pass
            for part in stripped.split(","):
                t = part.strip().lower()
                if t:
                    tag_set.add(t)
    return tag_set


def is_proactive_episode(ep: Any) -> bool:
    """エピソード記憶が自発発言（_store_proactive_episode_memory）由来かを判定する。"""
    if ep is None:
        return False

    tags = _extract_episode_tag_set(ep)
    if any(tag in tags for tag in PROACTIVE_EPISODE_TAGS):
        return True

    summary = str(_episode_field(ep, "summary") or "").strip()
    if summary:
        if (
            PROACTIVE_EPISODE_SUMMARY_SUFFIX_WITH_TOPIC in summary
            or PROACTIVE_EPISODE_SUMMARY_SUFFIX_NO_TOPIC in summary
        ):
            return True
        if summary.startswith(PROACTIVE_EPISODE_ALL_LABELS) and PROACTIVE_EPISODE_SUMMARY_MARKER in summary:
            return True

    what_text = str(_episode_field(ep, "what") or "").strip()
    if what_text:
        first_line = what_text.splitlines()[0].strip()
        if first_line in PROACTIVE_EPISODE_WHAT_PREFIXES:
            return True

    return False


def _extract_semantic_tokens(text: str) -> set[str]:
    """意味を表す概念トークン（個々の漢字、カタカナ語、英数字語）を抽出する。"""
    kanji = set(re.findall(r"[\u4e00-\u9fff]", text))
    katakana = set(re.findall(r"[ァ-ヶー]{2,}", text))
    alnum = set(re.findall(r"[a-zA-Z0-9]{2,}", text.lower()))
    return kanji | katakana | alnum


def _extract_compound_words(text: str) -> set[str]:
    """2文字以上の実質語（漢字熟語、カタカナ語、英数字語）を抽出する。"""
    return set(re.findall(r"[\u4e00-\u9fff]{2,}|[ァ-ヶー]{2,}|[a-zA-Z0-9]{2,}", text.lower()))


def calculate_utterance_similarity(text1: str, text2: str) -> float:
    """2つの発話テキスト間の意味的・語句的類似度（0.0〜1.0）を算出する。

    BAN-94対応: 直近のBot自身の発言と酷似した話題の再発話（鍋物・独白重複等）を検知する。
    """
    t1 = str(text1 or "").strip()
    t2 = str(text2 or "").strip()
    if not t1 or not t2:
        return 0.0

    n1 = _normalize_compare_text(t1)
    n2 = _normalize_compare_text(t2)
    if not n1 or not n2:
        return 0.0
    if n1 == n2:
        return 1.0

    # 包含判定（短い方が8文字以上で丸ごと含まれる）
    if len(n1) >= 8 and len(n2) >= 8:
        if n1 in n2 or n2 in n1:
            return 0.95

    # 文字 bi-gram による Dice係数 & Overlap係数
    bg1 = {n1[i : i + 2] for i in range(len(n1) - 1)} if len(n1) >= 2 else {n1}
    bg2 = {n2[i : i + 2] for i in range(len(n2) - 1)} if len(n2) >= 2 else {n2}
    common_bg = bg1 & bg2
    dice = (2.0 * len(common_bg)) / (len(bg1) + len(bg2)) if (bg1 and bg2) else 0.0
    overlap = len(common_bg) / min(len(bg1), len(bg2)) if (bg1 and bg2) else 0.0

    # 概念トークン（表意文字の漢字、カタカナ語、英数字語）による一致率
    tk1 = _extract_semantic_tokens(t1)
    tk2 = _extract_semantic_tokens(t2)
    common_tk = tk1 & tk2
    tk_overlap = len(common_tk) / min(len(tk1), len(tk2)) if (tk1 and tk2) else 0.0

    # 熟語キーワード（2文字以上の漢字・カタカナ・英数字）
    kw1 = _extract_compound_words(t1)
    kw2 = _extract_compound_words(t2)
    common_kw = kw1 & kw2
    kw_overlap = len(common_kw) / min(len(kw1), len(kw2)) if (kw1 and kw2) else 0.0

    score = dice
    if len(common_bg) >= 6 and overlap > score:
        score = max(score, overlap)
    if len(common_tk) >= 2 and tk_overlap >= 0.5:
        if dice >= 0.15 or tk_overlap >= 0.60:
            score = max(score, tk_overlap)
    if common_kw:
        if kw_overlap >= 0.5 and (dice >= 0.15 or tk_overlap >= 0.5):
            score = max(score, max(kw_overlap, 0.60))
        elif len(common_kw) >= 2:
            score = max(score, max(kw_overlap, 0.65))
    return score


def _max_similarity_against_recent(candidate: str, recent_utterances: list[str]) -> float:
    """候補文と直近のBot自身の発言群との最大類似度（0.0〜1.0）を算出する。"""
    if not recent_utterances:
        return 0.0
    max_sim = 0.0
    for prev in recent_utterances:
        sim = calculate_utterance_similarity(candidate, prev)
        if sim > max_sim:
            max_sim = sim
    return max_sim


def select_best_proactive_candidate(
    passed_candidates: list[tuple[int, str]],
    recent_utterances: list[str],
) -> tuple[int, str]:
    """検証を通過した候補群 (生成index, 本文) から最大類似度が最小の1件を選ぶ（同点は生成順優先）。"""
    best_idx, best_text = passed_candidates[0]
    if len(passed_candidates) == 1:
        return best_idx, best_text
    best_sim = _max_similarity_against_recent(best_text, recent_utterances)
    for idx, text in passed_candidates[1:]:
        sim = _max_similarity_against_recent(text, recent_utterances)
        if sim < best_sim:
            best_sim = sim
            best_idx = idx
            best_text = text
    return best_idx, best_text


def _build_candidate_compare_detail(
    candidates_meta: list[dict[str, str]],
    chosen: int,
) -> str:
    """candidate_compare の detail JSON（最大800字）を常に有効な JSON として構築する。"""
    for head_limit in (PROACTIVE_CANDIDATE_COMPARE_HEAD_MAX_CHARS, 40, 20, 10, 0):
        payload: dict[str, Any] = {
            "scope": PROACTIVE_CANDIDATE_COMPARE_SCOPE,
            "chosen": chosen,
            "candidates": [
                {
                    "head": str(item.get("head") or "")[:head_limit],
                    "verdict": str(item.get("verdict") or "rejected")[:32],
                }
                for item in candidates_meta
            ],
        }
        serialized = json.dumps(payload, ensure_ascii=False)
        if len(serialized) <= PROACTIVE_CANDIDATE_COMPARE_DETAIL_MAX_CHARS:
            return serialized
    return json.dumps(
        {
            "scope": PROACTIVE_CANDIDATE_COMPARE_SCOPE,
            "chosen": chosen,
            "candidates": [],
        },
        ensure_ascii=False,
    )[:PROACTIVE_CANDIDATE_COMPARE_DETAIL_MAX_CHARS]


def get_other_channel_message_counts(target: Any) -> dict[int, int]:
    """サブチャンネルの未返信メッセージカウント辞書を取得する。"""
    if target is None:
        return {}
    counts = getattr(target, "_other_channel_message_counts", None)
    if counts is None or not isinstance(counts, dict):
        counts = {}
        with contextlib.suppress(Exception):
            setattr(target, "_other_channel_message_counts", counts)
    return counts


def record_other_channel_message(target: Any, cid: int | None) -> int:
    """サブチャンネルでのユーザー発言を記録し、現在の未返信メッセージ数を返す。"""
    if target is None or cid is None:
        return 0
    counts = get_other_channel_message_counts(target)
    counts[cid] = counts.get(cid, 0) + 1
    return counts[cid]


def reset_other_channel_message_count(target: Any, cid: int | None) -> None:
    """サブチャンネルでBotが返信エンキュー/送信した際、未返信メッセージ数を0にリセットしてクールダウンを開始する。"""
    if target is None or cid is None:
        return
    counts = get_other_channel_message_counts(target)
    counts[cid] = 0


def is_normal_reply_active(target: Any, cid: int | None) -> bool:
    """指定チャンネルで通常返信がアクティブ（処理中またはキュー内待機中）か確認する。"""
    if target is None or cid is None:
        return False
    active_cids = getattr(target, "_active_normal_reply_cids", None)
    return bool(active_cids is not None and cid in active_cids)


def mark_normal_reply_active(
    target: Any,
    cid: int | None,
    *,
    is_other_channel: bool = False,
) -> bool:
    """通常返信をアクティブとしてマークする。

    既にアクティブな場合は False を返し重複エンキューを抑止する。
    アクティブ化に成功し、is_other_channel=True の場合は未返信メッセージ数を即座にリセットする。
    """
    if target is None or cid is None:
        return True
    active_cids = getattr(target, "_active_normal_reply_cids", None)
    if active_cids is None or not isinstance(active_cids, set):
        active_cids = set()
        with contextlib.suppress(Exception):
            setattr(target, "_active_normal_reply_cids", active_cids)

    if cid in active_cids:
        log.info(
            "TRACE on_message: normal reply already active/queued for channel=%s drop channel=%s",
            cid, cid,
        )
        return False

    active_cids.add(cid)
    if is_other_channel:
        reset_other_channel_message_count(target, cid)
        log.info("TRACE on_message: reset other channel message count on normal reply enqueue cid=%s", cid)
    return True


def mark_normal_reply_inactive(target: Any, cid: int | None) -> None:
    """通常返信のアクティブ状態を解除する。"""
    if target is None or cid is None:
        return
    active_cids = getattr(target, "_active_normal_reply_cids", None)
    if active_cids is not None and isinstance(active_cids, set):
        active_cids.discard(cid)
