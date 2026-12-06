"""Harness² Discord ランタイム接続（リプレイケース収集・宣言的フック登録）。

送信ゲートやユーザーフィードバックからの軽量リプレイケース保存と、
`REPLY_PRE_SEND` へのアクティブオーバーレイ宣言的フック登録を fail-open で提供する。
外部モジュール（`harness.agent.overlay` / `overlay_injector` / `memory_store` 新メソッド）は
すべて optional import + `getattr` 参照とし、未導入環境でも安全に no-op で完結する。
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import inspect
import logging
import os
from typing import Any

from lib.config_utils import cfg_persona_namespace
from ollama_bot.common.config_helpers import cfg, cfg_bool

log = logging.getLogger("front.discord.reply.harness_runtime")

DEFAULT_HARNESS_REPLAY_CAPTURE_ENABLED = True
DEFAULT_ACTIVITY_LOG_ENABLED = True
DISCORD_REPLAY_FRONT = "discord"
DISCORD_REPLAY_SCOPE = "discord_reply"
OVERLAY_DECLARATIVE_HOOK_NAME = "overlay_declarative_hooks"
OVERLAY_DECLARATIVE_HOOK_ORDER = 120

_VALID_REPLAY_LABELS: frozenset[str] = frozenset({"negative", "positive"})
_ORIG_CFG = cfg
_ORIG_CFG_BOOL = cfg_bool
_CFG_UNSET = object()


def _runtime_cfg_bool(name: str, default: bool = False) -> bool:
    """bool 設定値を fail-open で取得する（テストでの cfg / cfg_bool パッチ対応）。"""
    try:
        if cfg_bool is not _ORIG_CFG_BOOL:
            return bool(cfg_bool(name, default))
        raw: Any = cfg(name, _CFG_UNSET)
        if raw is _CFG_UNSET:
            env_val = os.environ.get(name)
            if env_val is not None:
                raw = env_val
            else:
                return default
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, str):
            lowered = raw.strip().lower()
            if lowered in {"1", "true", "yes", "on"}:
                return True
            if lowered in {"0", "false", "no", "off"}:
                return False
        return bool(raw)
    except Exception:
        return default


def _resolve_persona(persona: str | None = None) -> str:
    if persona is not None and str(persona).strip():
        return str(persona).strip()
    try:
        resolved = cfg_persona_namespace(custom_cfg=cfg)
        if resolved and str(resolved).strip():
            return str(resolved).strip()
    except Exception:
        pass
    return "default"


def _coerce_optional_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _get_cached_overlay_snapshot(persona: str) -> tuple[int, dict[str, Any]] | None:
    """overlay_injector からキャッシュ済みオーバーレイを同期取得する（DB I/O なし・fail-open）。"""
    try:
        from harness.agent.prompt_parser.prompt_manager import overlay_injector

        getter = getattr(overlay_injector, "get_cached_overlay_snapshot", None)
        if not callable(getter):
            return None
        snapshot = getter(persona)
        if (
            isinstance(snapshot, tuple)
            and len(snapshot) >= 2
            and not isinstance(snapshot[0], bool)
            and isinstance(snapshot[0], int)
            and isinstance(snapshot[1], Mapping)
        ):
            return (snapshot[0], dict(snapshot[1]))
    except Exception as exc:
        log.debug("[HARNESS_RUNTIME] failed to read cached overlay snapshot: %r", exc)
    return None


def _extract_runtime_overlay_meta(
    runtime: Any,
    persona: str,
) -> tuple[int | None, list[str]]:
    """runtime.working_context から overlay_version / fired_skill_ids を抽出し、不足時はキャッシュ補完する。"""
    overlay_version: int | None = None
    fired_skill_ids: list[str] = []

    working_ctx = getattr(runtime, "working_context", None) if runtime is not None else None
    if isinstance(working_ctx, Mapping):
        overlay_version = _coerce_optional_int(working_ctx.get("active_overlay_version"))
        raw_skills = working_ctx.get("fired_skill_ids")
        if (
            isinstance(raw_skills, Sequence)
            and not isinstance(raw_skills, (str, bytes, bytearray))
        ):
            fired_skill_ids = [str(s).strip() for s in raw_skills if str(s).strip()]

    if overlay_version is None:
        snapshot = _get_cached_overlay_snapshot(persona)
        if snapshot is not None:
            overlay_version = snapshot[0]

    return overlay_version, fired_skill_ids


async def capture_discord_replay_case(
    *,
    store: Any,
    label: str,
    source_kind: str,
    user_text: str,
    bot_reply: str,
    context_lines: Sequence[str] | None = None,
    outcome_detail: dict[str, Any] | None = None,
    runtime: Any = None,
    persona: str | None = None,
) -> bool:
    """Discord 返信の軽量リプレイケースを memory_store へ保存する（fail-open）。"""
    try:
        if not _runtime_cfg_bool(
            "HARNESS_REPLAY_CAPTURE_ENABLED",
            DEFAULT_HARNESS_REPLAY_CAPTURE_ENABLED,
        ):
            return False
        if not _runtime_cfg_bool("ACTIVITY_LOG_ENABLED", DEFAULT_ACTIVITY_LOG_ENABLED):
            return False

        add_fn = getattr(store, "add_harness_replay_case", None) if store is not None else None
        if not callable(add_fn):
            return False

        label_val = str(label or "").strip().lower()
        if label_val not in _VALID_REPLAY_LABELS:
            return False

        resolved_persona = _resolve_persona(persona)
        overlay_version, fired_skill_ids = _extract_runtime_overlay_meta(
            runtime,
            resolved_persona,
        )

        cleaned_context: list[str] | None = (
            [str(line) for line in context_lines] if context_lines is not None else None
        )
        cleaned_detail: dict[str, Any] | None = (
            dict(outcome_detail) if isinstance(outcome_detail, Mapping) else None
        )

        res = add_fn(
            persona=resolved_persona,
            front=DISCORD_REPLAY_FRONT,
            scope=DISCORD_REPLAY_SCOPE,
            label=label_val,
            source_kind=str(source_kind or "").strip() or "unknown",
            user_text=str(user_text or ""),
            context_lines=cleaned_context,
            bot_reply=str(bot_reply or ""),
            outcome_detail=cleaned_detail,
            overlay_version=overlay_version,
            fired_skill_ids=fired_skill_ids,
        )
        if inspect.isawaitable(res):
            await res
        return True
    except Exception as exc:
        log.debug(
            "[HARNESS_RUNTIME] capture_discord_replay_case failed (fail-open, source=%s): %r",
            source_kind,
            exc,
        )
        return False


def _get_cached_overlay_dict_for_hook() -> dict[str, Any] | None:
    """REPLY_PRE_SEND 宣言的フック専用の同期キャッシュ参照関数（DB I/O 禁止）。"""
    snapshot = _get_cached_overlay_snapshot(_resolve_persona())
    if snapshot is None:
        return None
    return snapshot[1]


def register_discord_overlay_hook() -> bool:
    """アクティブオーバーレイの宣言的フックを REPLY_PRE_SEND へ登録する（fail-open）。"""
    try:
        from harness.agent.hooks import REPLY_PRE_SEND, register_hook
        from harness.agent.overlay import make_declarative_hook_func
    except Exception as exc:
        log.debug(
            "[HARNESS_RUNTIME] declarative overlay hook unavailable (skipped): %r",
            exc,
        )
        return False

    try:
        hook_fn = make_declarative_hook_func(
            _get_cached_overlay_dict_for_hook,
            allow_block=False,
        )
        register_hook(
            REPLY_PRE_SEND,
            OVERLAY_DECLARATIVE_HOOK_NAME,
            hook_fn,
            order=OVERLAY_DECLARATIVE_HOOK_ORDER,
        )
        return True
    except Exception as exc:
        log.debug(
            "[HARNESS_RUNTIME] failed to register declarative overlay hook (fail-open): %r",
            exc,
        )
        return False


__all__ = [
    "DEFAULT_HARNESS_REPLAY_CAPTURE_ENABLED",
    "DISCORD_REPLAY_FRONT",
    "DISCORD_REPLAY_SCOPE",
    "OVERLAY_DECLARATIVE_HOOK_NAME",
    "OVERLAY_DECLARATIVE_HOOK_ORDER",
    "capture_discord_replay_case",
    "register_discord_overlay_hook",
]
