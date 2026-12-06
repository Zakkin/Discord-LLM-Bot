"""§186: ファクトチェック抽出失敗時の決定的フォールバッククエリ整形（純粋関数群）。"""
from __future__ import annotations

from typing import Callable

SHAPING_ENABLED_SETTING: str = "FACTCHECK_FALLBACK_QUERY_SHAPING_ENABLED"

_SPLIT_PARTICLES: frozenset[str] = frozenset({"が", "は", "を", "に", "へ", "と", "も", "の"})
_TRAILING_PARTICLES: frozenset[str] = frozenset(
    {"が", "は", "を", "に", "へ", "と", "も", "の", "か", "ね", "よ"}
)
_PREDICATE_MARKERS: tuple[str, ...] = (
    "ている",
    "ていた",
    "いてる",
    "てる",
    "される",
    "された",
    "させる",
    "られる",
    "られた",
    "れて",
    "れた",
    "れる",
    "する",
    "した",
    "しない",
    "だった",
    "です",
    "ます",
    "ない",
    "たい",
    "てて",
    "てい",
)

cfg_bool: Callable[[str, bool], bool] | None
try:
    from ollama_bot.common.config_helpers import cfg_bool as _cfg_bool_impl
    cfg_bool = _cfg_bool_impl
except Exception:
    cfg_bool = None

def _looks_like_predicate(tail: str) -> bool:
    """助詞以降の文字列が述語らしい形かを決定的に判定する。"""
    if any(marker in tail for marker in _PREDICATE_MARKERS):
        return True
    if tail.endswith(("て", "た")):
        return True
    if tail.endswith("い") and len(tail) >= 3:
        return True
    return False


def shape_fallback_source_text(text: str) -> str:
    """空白のない日本語文を助詞で切り、主部（head）だけを返す決定的整形。

    適用できない場合は入力をそのまま返す。引く方向のみで、語の追加・言い換えはしない。
    """
    if not text or any(ch.isspace() for ch in text):
        return text

    split_idx = -1
    for idx in range(len(text) - 1, -1, -1):
        if text[idx] in _SPLIT_PARTICLES:
            split_idx = idx
            break
    if split_idx < 0:
        return text

    head = text[:split_idx]
    tail = text[split_idx + 1 :]
    if len(head) < 2 or len(tail) < 2:
        return text
    if not _looks_like_predicate(tail):
        return text

    if head[-1] in _TRAILING_PARTICLES:
        head = head[:-1]
        if len(head) < 2:
            return text
    return head


def is_factcheck_fallback_query_shaping_enabled() -> bool:
    """FACTCHECK_FALLBACK_QUERY_SHAPING_ENABLED（既定 True）を読む。取得失敗時は True。"""
    if cfg_bool is None:
        return True
    try:
        return bool(cfg_bool(SHAPING_ENABLED_SETTING, True))
    except Exception:
        return True


__all__ = [
    "SHAPING_ENABLED_SETTING",
    "shape_fallback_source_text",
    "is_factcheck_fallback_query_shaping_enabled",
]
