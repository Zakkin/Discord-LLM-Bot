"""`!bot harness` 管理者コマンド実装（status / diff / approve / rollback / experiences）。"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import inspect
import logging
from typing import Any

import discord

from front.discord.common.discord_helpers import author_id
from lib.config_utils import cfg_persona_namespace
from ollama_bot.common.config_helpers import cfg

log = logging.getLogger("front.discord.harness_admin")

_MAX_REPLY_CHARS = 1900
_DIFF_KEYS = ("guardrails", "tool_guidance", "skills", "declarative_hooks", "inspector_hints")


def _resolve_persona() -> str:
    try:
        val = cfg_persona_namespace(custom_cfg=cfg)
        if val and str(val).strip():
            return str(val).strip()
    except Exception:
        pass
    return "default"


def _is_admin(owner: Any, message: Any) -> bool:
    u_id = author_id(message)
    fn = getattr(owner, "is_bot_admin_user", None)
    if callable(fn):
        return bool(fn(u_id))
    from front.discord.admin import is_bot_admin_user

    return bool(is_bot_admin_user(u_id))


async def _call_store(store: Any, name: str, **kwargs: Any) -> tuple[bool, Any]:
    fn = getattr(store, name, None) if store is not None else None
    if not callable(fn):
        return False, None
    res = fn(**kwargs)
    return True, (await res if inspect.isawaitable(res) else res)


def _clear_overlay_cache_safe() -> None:
    try:
        from harness.agent.prompt_parser.prompt_manager import overlay_injector

        fn = getattr(overlay_injector, "clear_overlay_cache", None)
        if callable(fn):
            fn()
    except Exception as exc:
        log.debug("[HARNESS_ADMIN] cache clear skipped: %r", exc)


def _parse_version(raw: str) -> int | None:
    tok = str(raw or "").strip()
    if tok.lower().startswith("v") and len(tok) > 1:
        tok = tok[1:]
    return int(tok) if tok.isdigit() else None


def _as_rows(raw: Any) -> list[Mapping[str, Any]]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes, bytearray)):
        return []
    return [r for r in raw if isinstance(r, Mapping)]


def _first_status(rows: Sequence[Mapping[str, Any]], status: str) -> Mapping[str, Any] | None:
    return next((r for r in rows if str(r.get("status") or "").strip().lower() == status), None)


def _ov_dict(row: Mapping[str, Any] | None) -> Mapping[str, Any]:
    ov = row.get("overlay") if isinstance(row, Mapping) else None
    return ov if isinstance(ov, Mapping) else {}


def _cnt(ov: Mapping[str, Any], key: str) -> int:
    v = ov.get(key)
    return len(v) if isinstance(v, Sequence) and not isinstance(v, (str, bytes, bytearray)) else 0


def _fmt_row(row: Mapping[str, Any] | None, empty: str = "なし") -> str:
    if not isinstance(row, Mapping):
        return empty
    ov = _ov_dict(row)
    return f"`v{row.get('version')}` (guardrails={_cnt(ov, 'guardrails')}, skills={_cnt(ov, 'skills')}, hooks={_cnt(ov, 'declarative_hooks')})"


def _clamp(t: str) -> str:
    return t if len(t) <= _MAX_REPLY_CHARS else t[: _MAX_REPLY_CHARS - 3].rstrip() + "..."


def _trunc(text: Any, limit: int) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[: max(1, limit - 1)] + "…"


async def _fetch_by_version(store: Any, raw: str, *, persona: str, tag: str) -> tuple[Mapping[str, Any] | None, str | None]:
    ver = _parse_version(raw)
    if ver is None:
        return None, f"❌ {tag} バージョン不正: `{raw}`"
    ok, row = await _call_store(store, "get_harness_overlay_by_version", persona=persona, version=ver)
    if not ok:
        return None, f"⚠️ {tag} ストレージ未対応。"
    return (row, None) if isinstance(row, Mapping) else (None, f"⚠️ {tag} `v{ver}` が見つかりません。")


async def _handle_status(store: Any, *, persona: str, tag: str) -> str:
    has_list, raw = await _call_store(store, "list_harness_overlays", persona=persona, limit=20)
    rows = _as_rows(raw) if has_list else []
    active_row = _first_status(rows, "active")
    canary_row = _first_status(rows, "canary")
    cand_row = _first_status(rows, "candidate")

    has_active = False
    if active_row is None and canary_row is None:
        has_active, act = await _call_store(store, "get_active_harness_overlay", persona=persona)
        if has_active and isinstance(act, Mapping):
            st = str(act.get("status") or "").strip().lower()
            canary_row, active_row = (act if st == "canary" else canary_row), (act if st == "active" else active_row)
    if not has_list and not has_active:
        return f"⚠️ {tag} ストレージ未対応。"
    has_exp, exp_raw = await _call_store(store, "list_harness_experiences", persona=persona, limit=50)
    exp_line = "取得不可"
    if has_exp:
        exps = _as_rows(exp_raw)
        counts: dict[str, int] = {}
        for item in exps:
            v = str(item.get("verdict") or "unknown").strip().lower()
            counts[v] = counts.get(v, 0) + 1
        detail = f" ({', '.join(f'{k}={v}' for k, v in sorted(counts.items()))})" if counts else ""
        exp_line = f"{len(exps)}件{detail}"
    return _clamp(
        f"🔧 **{tag} Harness ステータス** (`persona={persona}`)\n"
        f"- **active**: {_fmt_row(active_row, 'なし（初期ベース）')}\n"
        f"- **canary**: {_fmt_row(canary_row)}\n"
        f"- **最新 candidate**: {_fmt_row(cand_row)}\n"
        f"- **直近経験**: {exp_line}"
    )


def _format_diff(before_d: Mapping[str, Any], after_d: Mapping[str, Any]) -> list[str]:
    try:
        from harness.agent.overlay import diff_overlays, empty_overlay, overlay_from_dict

        b_ov = overlay_from_dict(before_d) if before_d else empty_overlay()
        a_ov = overlay_from_dict(after_d) if after_d else empty_overlay()
        diff = diff_overlays(b_ov, a_ov)
        if diff.is_empty:
            return ["- 差分なし"]
        out = [f"- **変更**: {', '.join(diff.changed_components)}"]
        for key in _DIFF_KEYS:
            bc, ac = _cnt(before_d, key), _cnt(after_d, key)
            if key in diff.changed_components or bc != ac:
                out.append(f"- `{key}`: {bc} → {ac}")
        for label, added, removed, mod in (
            ("skills", diff.added_skills, diff.removed_skills, diff.modified_skills),
            ("hooks", diff.added_hooks, diff.removed_hooks, diff.modified_hooks),
        ):
            parts = [f"{p}{', '.join(v)}" for p, v in (("+", added), ("-", removed), ("~", mod)) if v]
            if parts:
                out.append(f"- **{label}**: {' / '.join(parts)}")
        return out
    except Exception:
        out = [
            f"- `{k}`: {_cnt(before_d, k)} → {_cnt(after_d, k)}"
            for k in _DIFF_KEYS
            if _cnt(before_d, k) != _cnt(after_d, k) or before_d.get(k) != after_d.get(k)
        ]
        return ["- *(フォールバック比較: キー別件数)*", *out] if out else ["- 差分なし"]


async def _handle_diff(store: Any, rest: Sequence[str], *, persona: str, tag: str) -> str:
    if rest:
        target, err = await _fetch_by_version(store, rest[0], persona=persona, tag=tag)
        if err or target is None:
            return err or f"⚠️ {tag} 対象版が取得できません。"
    else:
        ok, raw = await _call_store(
            store, "list_harness_overlays", persona=persona, statuses=("candidate", "canary"), limit=20
        )
        if not ok:
            return f"⚠️ {tag} ストレージ未対応。"
        rows = _as_rows(raw)
        target = _first_status(rows, "candidate") or _first_status(rows, "canary")
        if target is None:
            return f"ℹ️ {tag} 比較対象の `candidate` / `canary` 版がありません。"

    active_row: Mapping[str, Any] | None = None
    ok_act, act_raw = await _call_store(store, "list_harness_overlays", persona=persona, statuses=("active",), limit=5)
    if ok_act:
        active_row = _first_status(_as_rows(act_raw), "active")
    if active_row is None:
        ok_ga, ga = await _call_store(store, "get_active_harness_overlay", persona=persona)
        if ok_ga and isinstance(ga, Mapping) and str(ga.get("status") or "").lower() == "active":
            active_row = ga

    base_lbl = f"`v{active_row['version']}` (active)" if active_row else "初期ベース"
    tgt_lbl = f"`v{target.get('version')}` ({target.get('status', '?')})"
    return _clamp("\n".join([f"🔍 **{tag} Harness 差分** ({base_lbl} → {tgt_lbl})", *_format_diff(_ov_dict(active_row), _ov_dict(target))]))


async def _handle_approve(store: Any, rest: Sequence[str], *, persona: str, tag: str) -> str:
    force, ver_tok = False, None
    for tok in rest:
        low = tok.lower()
        if low == "--force":
            force = True
        elif low.startswith("-"):
            return f"❌ {tag} 未対応オプション: `{tok}`"
        elif ver_tok is None:
            ver_tok = tok

    target_status = "active" if force else "canary"
    if ver_tok is not None:
        target, err = await _fetch_by_version(store, ver_tok, persona=persona, tag=tag)
        if err or target is None:
            return err or f"⚠️ {tag} 対象版が取得できません。"
    else:
        ok, raw = await _call_store(store, "list_harness_overlays", persona=persona, statuses=("candidate",), limit=10)
        if not ok:
            return f"⚠️ {tag} ストレージ未対応。"
        target = _first_status(_as_rows(raw), "candidate")
        if target is None:
            return f"ℹ️ {tag} 承認待ちの `candidate` 版がありません。"

    cur_ver = int(target["version"])
    cur_st = str(target.get("status") or "").strip().lower()
    if cur_st == target_status:
        return f"ℹ️ {tag} `v{cur_ver}` は既に `{target_status}` です。"
    if cur_st != "candidate" and not (force and cur_st == "canary"):
        return f"⚠️ {tag} `v{cur_ver}` は `{cur_st}` のため承認できません。"

    ok_upd, updated = await _call_store(
        store, "update_harness_overlay_status", persona=persona, version=cur_ver, status=target_status
    )
    if not ok_upd:
        return f"⚠️ {tag} ストレージ未対応。"
    if not updated:
        return f"❌ {tag} `v{cur_ver}` 更新失敗。"
    _clear_overlay_cache_safe()
    return f"✅ {tag} `v{cur_ver}` を `{cur_st}` → `{target_status}` へ昇格しました。"


async def _handle_rollback(store: Any, *, persona: str, tag: str) -> str:
    cur: Mapping[str, Any] | None = None
    ok_ga, act = await _call_store(store, "get_active_harness_overlay", persona=persona)
    if ok_ga and isinstance(act, Mapping):
        cur = act
    elif not ok_ga:
        ok_ls, raw = await _call_store(store, "list_harness_overlays", persona=persona, statuses=("canary", "active"), limit=10)
        if not ok_ls:
            return f"⚠️ {tag} ストレージ未対応。"
        rows = _as_rows(raw)
        cur = _first_status(rows, "canary") or _first_status(rows, "active")

    if cur is None:
        return f"ℹ️ {tag} ロールバック対象なし（初期ベース）。"

    cur_ver, cur_st = int(cur["version"]), str(cur.get("status") or "").strip().lower()
    raw_p = cur.get("parent_version")
    parent_ver = int(raw_p) if raw_p is not None and not isinstance(raw_p, bool) else None
    ok_upd, rb_ok = await _call_store(store, "update_harness_overlay_status", persona=persona, version=cur_ver, status="rolled_back")
    if not ok_upd:
        return f"⚠️ {tag} ストレージ未対応。"
    if not rb_ok:
        return f"❌ {tag} `v{cur_ver}` ロールバック失敗。"
    if parent_ver is not None:
        _, restored = await _call_store(store, "update_harness_overlay_status", persona=persona, version=parent_ver, status="active")
        _clear_overlay_cache_safe()
        return (
            f"⏪ {tag} `v{cur_ver}` ({cur_st}) → `rolled_back`、親版 `v{parent_ver}` → `active` 復元。"
            if restored
            else f"⏪ {tag} `v{cur_ver}` ({cur_st}) → `rolled_back`（親版 `v{parent_ver}` 未検出）。"
        )
    _clear_overlay_cache_safe()
    return f"⏪ {tag} `v{cur_ver}` ({cur_st}) → `rolled_back`（初期ベースへ復帰）。"


async def _handle_experiences(store: Any, *, persona: str, tag: str) -> str:
    ok, raw = await _call_store(store, "list_harness_experiences", persona=persona, limit=5)
    if not ok:
        return f"⚠️ {tag} ストレージ未対応。"
    items = _as_rows(raw)
    if not items:
        return f"ℹ️ {tag} Harness 経験はまだありません。"
    lines = [f"📚 **{tag} 直近 Harness 経験（最大5件）**"]
    for i, item in enumerate(items[:5], start=1):
        lines.append(
            f"{i}. `[{item.get('verdict', '?')}]` ({item.get('domain', '?')} / {item.get('component', '?')})\n"
            f"   cue: {_trunc(item.get('cue', ''), 60)} | lesson: {_trunc(item.get('lesson', ''), 100)}"
        )
    return _clamp("\n".join(lines))


async def handle_harness_admin_command(
    owner: Any,
    message: discord.Message,
    args: Sequence[str],
    *,
    prefix_tag: str,
) -> str:
    """`!bot harness` サブコマンド本体を実行し、返信テキストを返す。"""
    try:
        arg_list = [str(a).strip() for a in (args or ()) if str(a).strip()]
        action = arg_list[0].lower() if arg_list else "status"
        rest = arg_list[1:]
        if action not in {"status", "diff", "approve", "rollback", "experiences"}:
            return f"ℹ️ {prefix_tag} `!bot harness` 使用法: `status` / `diff [ver]` / `experiences` / `approve [ver] [--force]` / `rollback`"
        if action in {"approve", "rollback"} and not _is_admin(owner, message):
            log.warning("Unauthorized !bot harness %s from author_id=%s", action, author_id(message))
            return f"❌ {prefix_tag} このコマンドを実行する権限がありません。（管理者専用）"
        store = getattr(owner, "memory_store", None) if owner is not None else None
        if store is None:
            return f"⚠️ {prefix_tag} Harness ストレージ（memory_store）が利用できません。"
        persona = _resolve_persona()
        if action == "status":
            return await _handle_status(store, persona=persona, tag=prefix_tag)
        if action == "diff":
            return await _handle_diff(store, rest, persona=persona, tag=prefix_tag)
        if action == "approve":
            return await _handle_approve(store, rest, persona=persona, tag=prefix_tag)
        if action == "rollback":
            return await _handle_rollback(store, persona=persona, tag=prefix_tag)
        return await _handle_experiences(store, persona=persona, tag=prefix_tag)
    except Exception as exc:
        log.warning("[HARNESS_ADMIN] command failed (fail-open): %r", exc)
        return f"❌ {prefix_tag} Harness コマンド実行エラー: {exc}"


__all__ = ["handle_harness_admin_command"]
