"""サブチャンネル確定返信フラグ（_other_channel_force_next_reply_cids）の寿命管理ヘルパー（§214 / front/discord 節96）。

確定返信フラグの消費は「フラグで通過した返信が実際に送信完了した時点」に限定し、
キュー投入時および通常の送信後カウントリセットからは切り離す。
"""
from __future__ import annotations

import logging
import time
from typing import Any

from ollama_bot.common.config_helpers import cfg_float

log = logging.getLogger("ollama_bot.ollama_chat")

MESSAGE_COUNTS_ATTR = "_other_channel_message_counts"
FORCE_NEXT_REPLY_CIDS_ATTR = "_other_channel_force_next_reply_cids"
FORCE_NEXT_REPLY_INFLIGHT_ATTR = "_other_channel_force_next_reply_inflight"
FORCE_NEXT_REPLY_REASONS_ATTR = "_other_channel_force_next_reply_failure_reasons"
FORCE_NEXT_REPLY_ARMED_AT_ATTR = "_other_channel_force_next_reply_armed_at"
DEFAULT_FORCE_NEXT_REPLY_BG_PAUSE_SEC = 300.0


def _resolve_message_token(message: Any) -> int | None:
    """__slots__ 付きメッセージにも対応した一意な所有トークンを返す。"""
    if message is None:
        return None
    mid = getattr(message, "id", None)
    if isinstance(mid, int) and not isinstance(mid, bool):
        return mid
    return id(message)


def get_other_channel_message_counts(cog: Any) -> dict[int, int]:
    """サブチャンネルの未返信メッセージカウント辞書を取得・初期化する。"""
    if cog is None:
        return {}
    counts = getattr(cog, MESSAGE_COUNTS_ATTR, None)
    if counts is None or not isinstance(counts, dict):
        counts = {}
        try:
            setattr(cog, MESSAGE_COUNTS_ATTR, counts)
        except Exception:
            pass
    return counts


def reset_other_channel_message_count_only(cog: Any, cid: int | None) -> None:
    """未返信メッセージカウントのみを 0 にリセットする（確定返信フラグは破棄しない）。"""
    if cog is None or cid is None:
        return
    counts = get_other_channel_message_counts(cog)
    counts[cid] = 0


def get_force_next_reply_cids(cog: Any) -> set[int]:
    """確定返信フラグのチャンネルID集合を取得・初期化する。"""
    if cog is None:
        return set()
    force_cids = getattr(cog, FORCE_NEXT_REPLY_CIDS_ATTR, None)
    if force_cids is None or not isinstance(force_cids, set):
        force_cids = set()
        try:
            setattr(cog, FORCE_NEXT_REPLY_CIDS_ATTR, force_cids)
        except Exception:
            pass
    return force_cids


def get_force_next_reply_inflight(cog: Any) -> dict[int, int]:
    """確定返信フラグで通過して処理中（キュー待機・生成中）のチャンネル -> メッセージトークン辞書を取得する。"""
    if cog is None:
        return {}
    inflight = getattr(cog, FORCE_NEXT_REPLY_INFLIGHT_ATTR, None)
    if inflight is None or not isinstance(inflight, dict):
        inflight = {}
        try:
            setattr(cog, FORCE_NEXT_REPLY_INFLIGHT_ATTR, inflight)
        except Exception:
            pass
    return inflight


def get_force_next_reply_failure_reasons(cog: Any) -> dict[int, str]:
    """確定返信が送信未達となった際の理由メモ辞書を取得する。"""
    if cog is None:
        return {}
    reasons = getattr(cog, FORCE_NEXT_REPLY_REASONS_ATTR, None)
    if reasons is None or not isinstance(reasons, dict):
        reasons = {}
        try:
            setattr(cog, FORCE_NEXT_REPLY_REASONS_ATTR, reasons)
        except Exception:
            pass
    return reasons


def get_force_next_reply_armed_at(cog: Any) -> dict[int, float]:
    """確定返信フラグがセットされた時刻（epoch秒）の辞書を取得する。"""
    if cog is None:
        return {}
    armed_at = getattr(cog, FORCE_NEXT_REPLY_ARMED_AT_ATTR, None)
    if armed_at is None or not isinstance(armed_at, dict):
        armed_at = {}
        try:
            setattr(cog, FORCE_NEXT_REPLY_ARMED_AT_ATTR, armed_at)
        except Exception:
            pass
    return armed_at


def record_force_next_reply_armed(cog: Any, cid: int | None, *, now: float | None = None) -> None:
    """確定返信フラグのセット時刻を記録する。"""
    if cog is None or cid is None or cid <= 0:
        return
    get_force_next_reply_armed_at(cog)[cid] = time.time() if now is None else float(now)


def should_pause_background_llm_for_force_next_reply(
    cog: Any,
    *,
    now: float | None = None,
    pause_sec: float | None = None,
) -> bool:
    """確定返信が処理中、またはセット直後の猶予時間内であれば背景 LLM 処理を一時停止すべきと返す。"""
    if cog is None:
        return False
    if get_force_next_reply_inflight(cog):
        return True
    cids = get_force_next_reply_cids(cog)
    if not cids:
        return False
    eff_pause = (
        float(pause_sec)
        if pause_sec is not None
        else max(0.0, cfg_float("FORCE_NEXT_REPLY_BG_PAUSE_SEC", DEFAULT_FORCE_NEXT_REPLY_BG_PAUSE_SEC))
    )
    if eff_pause <= 0.0:
        return False
    cur_now = time.time() if now is None else float(now)
    armed_map = get_force_next_reply_armed_at(cog)
    for cid in cids:
        armed_ts = armed_map.get(cid)
        if armed_ts is None or (cur_now - armed_ts) <= eff_pause:
            return True
    return False


def has_force_next_reply_flag(cog: Any, cid: int | None) -> bool:
    """指定チャンネルに確定返信フラグが立っているか返す。"""
    if cog is None or cid is None or cid <= 0:
        return False
    return cid in get_force_next_reply_cids(cog)


def is_force_next_reply_inflight(cog: Any, cid: int | None) -> bool:
    """指定チャンネルで確定返信フラグによる返信が処理中か返す。"""
    if cog is None or cid is None or cid <= 0:
        return False
    return cid in get_force_next_reply_inflight(cog)


def is_force_next_reply_owner(cog: Any, cid: int | None, message: Any) -> bool:
    """指定メッセージが当該チャンネルの確定返信処理中オーナーであるか返す。"""
    if cog is None or cid is None or cid <= 0:
        return False
    token = _resolve_message_token(message)
    if token is None:
        return False
    return get_force_next_reply_inflight(cog).get(cid) == token


def mark_force_next_reply_inflight(cog: Any, cid: int | None, message: Any) -> bool:
    """確定返信フラグで通過したメッセージを処理中として登録する（二重通過防止）。"""
    if cog is None or cid is None or cid <= 0 or message is None:
        return False
    if cid not in get_force_next_reply_cids(cog):
        return False
    inflight = get_force_next_reply_inflight(cog)
    if cid in inflight:
        return False
    token = _resolve_message_token(message)
    if token is None:
        return False
    inflight[cid] = token
    get_force_next_reply_failure_reasons(cog).pop(cid, None)
    log.info(
        "TRACE other_channel_decision: cid=%s force_next_reply inflight started message_id=%s",
        cid,
        getattr(message, "id", None),
    )
    return True


def record_force_next_reply_failure_reason(
    cog: Any,
    cid: int | None,
    message: Any,
    reason: str,
    *,
    overwrite: bool = False,
) -> None:
    """処理中の確定返信が送信未達で終了する理由を記録する（既記録の詳細理由を優先保持）。"""
    if not is_force_next_reply_owner(cog, cid, message) or cid is None:
        return
    clean_reason = str(reason or "").strip()
    if not clean_reason:
        return
    reasons = get_force_next_reply_failure_reasons(cog)
    if overwrite or not reasons.get(cid):
        reasons[cid] = clean_reason


def consume_force_next_reply_on_sent(cog: Any, cid: int | None, message: Any) -> bool:
    """フラグで通過した返信が実際に送信完了した時点で、処理中解除とフラグ破棄を行う唯一の出口。"""
    if not is_force_next_reply_owner(cog, cid, message) or cid is None:
        return False
    get_force_next_reply_inflight(cog).pop(cid, None)
    get_force_next_reply_failure_reasons(cog).pop(cid, None)
    get_force_next_reply_armed_at(cog).pop(cid, None)
    get_force_next_reply_cids(cog).discard(cid)
    log.info("TRACE other_channel_decision: cid=%s force_next_reply reply sent", cid)
    return True


def release_force_next_reply_inflight(
    cog: Any,
    cid: int | None,
    message: Any,
    *,
    reason: str = "",
) -> bool:
    """フラグ通過返信が送信未達で終了した際に処理中のみを解除し、確定返信フラグを残す。"""
    if not is_force_next_reply_owner(cog, cid, message) or cid is None:
        return False
    get_force_next_reply_inflight(cog).pop(cid, None)
    recorded = get_force_next_reply_failure_reasons(cog).pop(cid, "")
    final_reason = (recorded or reason or "not_sent").strip()
    log.info(
        "TRACE other_channel_decision: cid=%s force_next_reply inflight released without send; flag preserved reason=%s message_id=%s",
        cid,
        final_reason,
        getattr(message, "id", None),
    )
    return True


__all__ = [
    "DEFAULT_FORCE_NEXT_REPLY_BG_PAUSE_SEC",
    "FORCE_NEXT_REPLY_ARMED_AT_ATTR",
    "FORCE_NEXT_REPLY_CIDS_ATTR",
    "FORCE_NEXT_REPLY_INFLIGHT_ATTR",
    "FORCE_NEXT_REPLY_REASONS_ATTR",
    "MESSAGE_COUNTS_ATTR",
    "consume_force_next_reply_on_sent",
    "get_force_next_reply_armed_at",
    "get_force_next_reply_cids",
    "get_force_next_reply_failure_reasons",
    "get_force_next_reply_inflight",
    "get_other_channel_message_counts",
    "has_force_next_reply_flag",
    "is_force_next_reply_inflight",
    "is_force_next_reply_owner",
    "mark_force_next_reply_inflight",
    "record_force_next_reply_armed",
    "record_force_next_reply_failure_reason",
    "release_force_next_reply_inflight",
    "reset_other_channel_message_count_only",
    "should_pause_background_llm_for_force_next_reply",
]
