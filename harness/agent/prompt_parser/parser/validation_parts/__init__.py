"""生成文の品質・安全性検証の分割サブモジュール群（validation_parts）。"""
from __future__ import annotations

import logging

_VALIDATION_LOGGER_PARTS = ("harness", "agent", "prompt_parser", "parser", "validation")
VALIDATION_LOG = logging.getLogger(".".join(_VALIDATION_LOGGER_PARTS))
