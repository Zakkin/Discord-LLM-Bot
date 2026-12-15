"""orchestrator の背景活動ジョブ（output_evaluation / lesson_extraction）共通ヘルパー。"""
from __future__ import annotations

import inspect
from typing import Any, Callable

from lib.config_utils import cfg as _default_cfg


def resolve_middle_model(cfg_fn: Callable[..., Any] = _default_cfg) -> str:
    """middle 系モデルを config の OLLAMA_MIDDLE_MODEL 経由で解決する（§140 準拠）。"""
    try:
        return str(cfg_fn("OLLAMA_MIDDLE_MODEL", "") or "").strip()
    except Exception:
        return ""


async def search_bot_activities_safe(memory_store: Any, **kwargs: Any) -> list[dict[str, Any]]:
    """memory_store.search_bot_activities を同期/非同期透過かつ安全に呼び出す。"""
    search_fn = getattr(memory_store, "search_bot_activities", None)
    if not callable(search_fn):
        return []
    rows = search_fn(**kwargs)
    if inspect.isawaitable(rows):
        rows = await rows
    if not isinstance(rows, (list, tuple)):
        return []
    return [dict(r) for r in rows if isinstance(r, dict)]
