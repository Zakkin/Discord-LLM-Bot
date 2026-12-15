"""長期記憶抽出フィルタおよび行為者帰属・出所分類の分割サブモジュール群（extractor_parts）。"""
from __future__ import annotations

import logging

_EXTRACTOR_LOGGER_PARTS = ("harness", "agent", "memory_manager", "extractor")
EXTRACTOR_LOG = logging.getLogger(".".join(_EXTRACTOR_LOGGER_PARTS))
