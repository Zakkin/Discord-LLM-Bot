"""Harness² カナリア評価・自動ロールバック・帰属分析・教訓自動退場 (orchestrator/harness_canary.py).

LLM を一切呼ばない決定的なクローズドループ評価器:
1. evaluate_active_canary_once: canary 版の失敗率と 7 日ベースラインを比較し自動ロールバック／昇格＋帰属記録。
2. retire_harmful_lessons_once: 90 日超過または作成後に負例率が顕著悪化した lesson を retired 化。
3. maybe_run_harness_canary_check: _reflection_loop 用の fail-open 入口。
"""
from __future__ import annotations

import inspect
import json
import logging
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

from lib.config_utils import cfg, cfg_float, cfg_int, cfg_persona_namespace
from .harness_evolution import (
    _clear_overlay_cache,
    _diff_overlay_dicts,
    _empty_overlay_dict,
    is_harness_evolution_enabled,
)

log = logging.getLogger("harness.agent.orchestrator.harness_canary")

_NEG_SIGNALS: frozenset[str] = frozenset({"negative", "correction", "incomprehension"})
_POS_SIGNAL = "positive"
_EPS = 1e-9
_SCAN_LIMIT = 1000
_BASELINE_DAYS = 7
_TIME_PROMOTE_MIN_SAMPLES = 5
_LESSON_REG_WINDOW_DAYS = 30


def canary_min_samples() -> int:
    return max(cfg_int("HARNESS_CANARY_MIN_SAMPLES", 20), 1)


def canary_rollback_min_samples() -> int:
    return max(cfg_int("HARNESS_CANARY_ROLLBACK_MIN_SAMPLES", 10), 1)


def canary_max_regression_rate() -> float:
    return max(cfg_float("HARNESS_CANARY_MAX_REGRESSION_RATE", 0.10), 0.0)


def canary_max_hours() -> float:
    return max(cfg_float("HARNESS_CANARY_MAX_HOURS", 48.0), 1.0)


def lesson_lifecycle_max_age_days() -> int:
    return max(cfg_int("LESSON_LIFECYCLE_MAX_AGE_DAYS", 90), 1)


async def _call_store(memory_store: Any, method: str, *args: Any, **kwargs: Any) -> Any:
    fn = getattr(memory_store, method, None)
    if not callable(fn):
        return None
    res = fn(*args, **kwargs)
    return await res if inspect.isawaitable(res) else res


def _parse_iso_dt(value: Any) -> datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    if raw.endswith(("Z", "z")):
        raw = f"{raw[:-1]}+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return (dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt).astimezone(timezone.utc)


def _parse_json_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            p = json.loads(raw)
            return dict(p) if isinstance(p, Mapping) else {}
        except (TypeError, ValueError):
            return {}
    return {}


def _nonneg_int(raw: Any) -> int | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if raw >= 0 else None
    if isinstance(raw, str) and raw.strip().isdigit():
        return int(raw.strip())
    return None


def _classify_outcome(row: Mapping[str, Any]) -> str | None:
    kind = str(row.get("kind") or "").strip().lower()
    if kind == "gate_incident":
        return "neg"
    if kind == "gate_pass":
        return "pos"
    if kind in {"reply_feedback", "post_feedback"}:
        sigs_raw = _parse_json_dict(row.get("detail")).get("signals")
        if not isinstance(sigs_raw, Sequence) or isinstance(sigs_raw, (str, bytes)):
            return None
        sigs = {str(s or "").strip().lower() for s in sigs_raw if str(s or "").strip()}
        if sigs & _NEG_SIGNALS:
            return "neg"
        return "pos" if _POS_SIGNAL in sigs else None
    if kind == "post_outcome":
        det = _parse_json_dict(row.get("detail"))
        soudane, replies = _nonneg_int(det.get("soudane")), _nonneg_int(det.get("reply_count"))
        if soudane is None or replies is None:
            return None
        if soudane >= 3 or replies >= 2:
            return "pos"
        return "neg" if (soudane == 0 and replies == 0) else None
    return None


def _count_window(
    rows: Sequence[Mapping[str, Any]], *, persona: str, start_ts: float, end_ts: float,
    front: str | None = None, include_end: bool = True,
) -> tuple[int, int]:
    neg = pos = 0
    for r in rows:
        rp = str(r.get("persona") or "").strip()
        if rp and rp != persona:
            continue
        if front:
            rf = str(r.get("front") or "").strip().lower()
            if rf and rf != front:
                continue
        dt = _parse_iso_dt(r.get("created_at"))
        if dt is None:
            continue
        ts = dt.timestamp()
        if ts < start_ts or (ts > end_ts if include_end else ts >= end_ts):
            continue
        side = _classify_outcome(r)
        if side == "neg":
            neg += 1
        elif side == "pos":
            pos += 1
    return neg, pos


def _attribute(
    *, outcome: str, changed: Sequence[str], improved: bool, high_conf: bool,
) -> tuple[str, str, str]:
    comps = [str(c).strip() for c in changed if str(c).strip()]
    comp_str = ",".join(comps) if comps else "unknown"
    if outcome == "rolled_back":
        return ("hurt", comps[0], "high" if high_conf else "medium") if len(comps) == 1 else ("confounded", comp_str, "low")
    if improved:
        if len(comps) == 1:
            return "helped", comps[0], ("high" if high_conf else "medium")
        return ("confounded", comp_str, "low") if len(comps) >= 2 else ("no_effect", "none", "low")
    return "no_effect", comp_str, "medium"


async def evaluate_active_canary_once(
    memory_store: Any,
    *,
    persona: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """status == 'canary' のオーバーレイを評価し自動ロールバック／昇格する（fail-open）。"""
    try:
        if not is_harness_evolution_enabled():
            return {"status": "skipped_disabled"}
        if memory_store is None or not callable(getattr(memory_store, "get_active_harness_overlay", None)):
            return {"status": "skipped_unsupported_store"}

        target_persona = str(persona or "").strip() or cfg_persona_namespace(custom_cfg=cfg)
        active = await _call_store(memory_store, "get_active_harness_overlay", persona=target_persona)
        if not isinstance(active, Mapping) or str(active.get("status") or "").strip().lower() != "canary":
            return {"status": "no_canary"}

        raw_ver = active.get("version")
        if raw_ver is None or isinstance(raw_ver, bool):
            return {"status": "invalid_canary"}
        c_ver = int(raw_ver)
        raw_par = active.get("parent_version")
        p_ver = int(raw_par) if (raw_par is not None and not isinstance(raw_par, bool)) else None

        current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        act_dt = _parse_iso_dt(active.get("activated_at")) or _parse_iso_dt(active.get("created_at"))
        if act_dt is None:
            return {"status": "invalid_activated_at", "version": c_ver}

        elapsed_h = max((current - act_dt).total_seconds() / 3600.0, 0.0)
        base_start = act_dt - timedelta(days=_BASELINE_DAYS)
        raw_rows = await _call_store(
            memory_store, "search_bot_activities", persona=target_persona,
            kinds=["gate_incident", "gate_pass", "reply_feedback"],
            since=base_start.replace(microsecond=0).isoformat(), limit=_SCAN_LIMIT,
        )
        rows = [dict(r) for r in raw_rows if isinstance(r, Mapping)] if isinstance(raw_rows, (list, tuple)) else []

        c_neg, c_pos = _count_window(rows, persona=target_persona, start_ts=act_dt.timestamp(), end_ts=current.timestamp(), include_end=True)
        b_neg, b_pos = _count_window(rows, persona=target_persona, start_ts=base_start.timestamp(), end_ts=act_dt.timestamp(), include_end=False)
        c_tot, b_tot = c_neg + c_pos, b_neg + b_pos
        c_rate = (c_neg / c_tot) if c_tot > 0 else 0.0
        b_rate = (b_neg / b_tot) if b_tot > 0 else 0.0
        delta = c_rate - b_rate

        rb_min, max_reg, pr_min, max_h = canary_rollback_min_samples(), canary_max_regression_rate(), canary_min_samples(), canary_max_hours()
        do_rollback = c_tot >= rb_min and (delta + _EPS) >= max_reg
        do_promote = (not do_rollback) and (
            (c_tot >= pr_min and (delta + _EPS) < max_reg)
            or (elapsed_h >= max_h and c_tot >= _TIME_PROMOTE_MIN_SAMPLES and c_rate <= (b_rate + _EPS))
        )
        if not do_rollback and not do_promote:
            return {"status": "observing", "version": c_ver, "samples": c_tot, "elapsed_hours": elapsed_h, "canary_fail_rate": c_rate, "base_fail_rate": b_rate}

        parent_ov = _empty_overlay_dict()
        if p_ver is not None:
            p_row = await _call_store(memory_store, "get_harness_overlay_by_version", persona=target_persona, version=p_ver)
            if isinstance(p_row, Mapping) and isinstance(p_row.get("overlay"), Mapping):
                parent_ov = dict(p_row["overlay"])
        canary_ov = dict(active["overlay"]) if isinstance(active.get("overlay"), Mapping) else _empty_overlay_dict()
        changed = tuple(_diff_overlay_dicts(parent_ov, canary_ov).get("changed_components") or ())
        metrics = {
            "canary_samples": c_tot, "canary_fail_rate": round(c_rate, 4),
            "base_samples": b_tot, "base_fail_rate": round(b_rate, 4),
            "fail_rate_delta": round(delta, 4), "elapsed_hours": round(elapsed_h, 2),
        }

        outcome = "rolled_back" if do_rollback else "promoted"
        new_status = "rolled_back" if do_rollback else "active"
        await _call_store(memory_store, "update_harness_overlay_status", persona=target_persona, version=c_ver, status=new_status, metrics_patch=metrics)
        if do_rollback and p_ver is not None:
            await _call_store(memory_store, "update_harness_overlay_status", persona=target_persona, version=p_ver, status="active")
        _clear_overlay_cache(target_persona)

        improved = (not do_rollback) and (c_rate < (b_rate - _EPS))
        verdict, comp, conf = _attribute(
            outcome=outcome, changed=changed, improved=improved,
            high_conf=(c_tot >= (rb_min if do_rollback else pr_min)),
        )
        evidence = f"v{c_ver} {outcome}: fail_rate {b_rate:.3f}->{c_rate:.3f} (delta={delta:+.3f}, n={c_tot}, base_n={b_tot})"
        lesson = f"v{c_ver} の {comp} 変更結果: {outcome} ({b_rate:.1%}→{c_rate:.1%})"
        await _call_store(
            memory_store, "add_harness_experience", persona=target_persona, domain="global",
            overlay_version=c_ver, cue=f"canary_eval:v{c_ver}", component=comp,
            lesson=lesson, verdict=verdict, evidence=evidence, confidence=conf,
        )
        if do_rollback:
            log.warning("[HARNESS_CANARY] rolled back version=%s -> parent=%s (fail=%.3f base=%.3f n=%d verdict=%s)", c_ver, p_ver, c_rate, b_rate, c_tot, verdict)
        else:
            log.info("[HARNESS_CANARY] promoted version=%s -> active (fail=%.3f base=%.3f n=%d verdict=%s)", c_ver, c_rate, b_rate, c_tot, verdict)
        return {
            "status": outcome, "version": c_ver, "parent_version": p_ver, "verdict": verdict,
            "changed_components": changed, "canary_fail_rate": c_rate, "base_fail_rate": b_rate, "samples": c_tot,
        }
    except Exception as exc:
        log.warning("[HARNESS_CANARY] evaluate_active_canary_once failed (fail-open): %r", exc)
        return {"status": "error", "error": repr(exc)}


def _scope_to_front(scope: str, fallback: str) -> str:
    sc = scope.strip().lower()
    return "discord" if sc == "discord_reply" else ("hutaba" if sc == "hutaba_post" else fallback.strip().lower())


async def retire_harmful_lessons_once(
    memory_store: Any,
    *,
    persona: str | None = None,
    now: datetime | None = None,
) -> int:
    """90日超過または作成後に負例率が顕著悪化した lesson を status='retired' へ退場させる（LLM不使用）。"""
    retired = 0
    try:
        if not is_harness_evolution_enabled() or memory_store is None:
            return 0
        if not callable(getattr(memory_store, "search_bot_activities", None)) or not callable(getattr(memory_store, "update_bot_activity_detail", None)):
            return 0

        target_persona = str(persona or "").strip() or cfg_persona_namespace(custom_cfg=cfg)
        current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        max_age = lesson_lifecycle_max_age_days()
        min_after = max(cfg_int("LESSON_RETIRE_MIN_AFTER_SAMPLES", 10), 1)
        min_before = max(cfg_int("LESSON_RETIRE_MIN_BEFORE_SAMPLES", 5), 1)
        max_reg = max(cfg_float("LESSON_RETIRE_MAX_REGRESSION_RATE", 0.15), 0.0)

        raw_lessons = await _call_store(memory_store, "search_bot_activities", persona=target_persona, kinds=["lesson"], limit=500)
        lessons = [dict(r) for r in raw_lessons if isinstance(r, Mapping)] if isinstance(raw_lessons, (list, tuple)) else []
        if not lessons:
            return 0

        out_since = (current - timedelta(days=_LESSON_REG_WINDOW_DAYS + _BASELINE_DAYS)).replace(microsecond=0).isoformat()
        raw_out = await _call_store(
            memory_store, "search_bot_activities", persona=target_persona,
            kinds=["gate_incident", "gate_pass", "reply_feedback", "post_outcome", "post_feedback"],
            since=out_since, limit=_SCAN_LIMIT,
        )
        outcomes = [dict(r) for r in raw_out if isinstance(r, Mapping)] if isinstance(raw_out, (list, tuple)) else []

        for row in lessons:
            if str(row.get("kind") or "").strip().lower() != "lesson":
                continue
            rp = str(row.get("persona") or "").strip()
            if rp and rp != target_persona:
                continue
            lid = _nonneg_int(row.get("id"))
            if lid is None or lid <= 0:
                continue
            det = _parse_json_dict(row.get("detail"))
            if str(det.get("status") or "").strip().lower() == "retired":
                continue
            c_dt = _parse_iso_dt(row.get("created_at"))
            if c_dt is None:
                continue
            age_d = (current - c_dt).total_seconds() / 86400.0
            reason = ""
            if age_d > float(max_age):
                reason = f"max_age_exceeded:{int(age_d)}d"
            elif 0.0 <= age_d <= float(_LESSON_REG_WINDOW_DAYS) and outcomes:
                front = _scope_to_front(str(det.get("scope") or ""), str(row.get("front") or ""))
                b_neg, b_pos = _count_window(outcomes, persona=target_persona, front=front or None, start_ts=(c_dt - timedelta(days=_BASELINE_DAYS)).timestamp(), end_ts=c_dt.timestamp(), include_end=False)
                a_neg, a_pos = _count_window(outcomes, persona=target_persona, front=front or None, start_ts=c_dt.timestamp(), end_ts=current.timestamp(), include_end=True)
                if (a_neg + a_pos) >= min_after and (b_neg + b_pos) >= min_before:
                    b_r, a_r = b_neg / (b_neg + b_pos), a_neg / (a_neg + a_pos)
                    if (a_r - b_r) + _EPS >= max_reg:
                        reason = f"regression:{b_r:.2f}->{a_r:.2f}"
            if not reason:
                continue
            if await _call_store(memory_store, "update_bot_activity_detail", lid, {"status": "retired", "retired_reason": reason}):
                retired += 1
                log.info("[HARNESS_CANARY] retired lesson id=%d persona=%s reason=%s", lid, target_persona, reason)
        return retired
    except Exception as exc:
        log.warning("[HARNESS_CANARY] retire_harmful_lessons_once failed (fail-open): %r", exc)
        return retired


async def maybe_run_harness_canary_check(owner: Any, *, now: datetime | None = None) -> dict[str, Any]:
    """定期ループ用の決定的チェック入口（LLM不使用・fail-open）。"""
    try:
        if not is_harness_evolution_enabled():
            return {"status": "skipped_disabled"}
        store = getattr(owner, "memory_store", None)
        if store is None:
            return {"status": "skipped_no_store"}
        canary_res = await evaluate_active_canary_once(store, now=now)
        retired = await retire_harmful_lessons_once(store, now=now)
        return {"status": "ok", "canary": canary_res, "retired_lessons": retired}
    except Exception as exc:
        log.warning("[HARNESS_CANARY] scheduler failed (fail-open): %r", exc)
        return {"status": "error", "error": repr(exc)}


__all__ = [
    "canary_min_samples", "canary_rollback_min_samples", "canary_max_regression_rate",
    "canary_max_hours", "lesson_lifecycle_max_age_days",
    "evaluate_active_canary_once", "retire_harmful_lessons_once", "maybe_run_harness_canary_check",
]
