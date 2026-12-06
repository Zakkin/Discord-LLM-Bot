"""
[AI Agent Summary]
Harness² 自己改善基盤のオーバーレイ版管理・経験ライブラリ・リプレイケース永続化を担当するストレージ Mixin。
This module handles storage for Harness² evolution: overlay versioning/canary switching,
attributed experience library, and lightweight replay snapshots.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
from typing import Any, Sequence, TYPE_CHECKING

from ..compat import json_dumps, json_loads, utcnow_iso
from .base import _MemoryStoreBase

if TYPE_CHECKING:
    _MemoryMixinBase = _MemoryStoreBase
else:
    _MemoryMixinBase = object

log = logging.getLogger(__name__)

ALLOWED_HARNESS_OVERLAY_STATUSES: frozenset[str] = frozenset({
    "candidate",
    "canary",
    "active",
    "rolled_back",
    "rejected",
    "superseded",
})

ALLOWED_HARNESS_EXPERIENCE_VERDICTS: frozenset[str] = frozenset({
    "helped",
    "hurt",
    "no_effect",
    "confounded",
})

ALLOWED_HARNESS_EXPERIENCE_CONFIDENCES: frozenset[str] = frozenset({
    "high",
    "medium",
    "low",
})

ALLOWED_HARNESS_REPLAY_LABELS: frozenset[str] = frozenset({
    "negative",
    "positive",
})

_REPLAY_TEXT_MAX_CHARS = 500
_REPLAY_CONTEXT_MAX_LINES = 8
_REPLAY_CONTEXT_LINE_MAX_CHARS = 240


def _normalize_persona(persona: str) -> str:
    return str(persona or "").strip() or "default"


def _parse_json_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if not raw:
        return {}
    try:
        parsed = json_loads(str(raw))
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _parse_json_str_list(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(item) for item in raw]
    if not raw:
        return []
    try:
        parsed = json_loads(str(raw))
        return [str(item) for item in parsed] if isinstance(parsed, list) else []
    except Exception:
        return []


def _to_optional_int(value: int | None, *, field_name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be an integer or None")
    return int(value)


def _row_to_overlay_dict(row: Any) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "persona": str(row["persona"]),
        "version": int(row["version"]),
        "status": str(row["status"]),
        "parent_version": int(row["parent_version"]) if row["parent_version"] is not None else None,
        "overlay": _parse_json_dict(row["overlay_json"]),
        "notes": str(row["notes"] or ""),
        "metrics": _parse_json_dict(row["metrics_json"]),
        "created_at": str(row["created_at"]),
        "activated_at": str(row["activated_at"]) if row["activated_at"] is not None else None,
        "updated_at": str(row["updated_at"]),
    }


def _row_to_experience_dict(row: Any) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "persona": str(row["persona"]),
        "domain": str(row["domain"]),
        "overlay_version": int(row["overlay_version"]) if row["overlay_version"] is not None else None,
        "cue": str(row["cue"]),
        "component": str(row["component"]),
        "lesson": str(row["lesson"]),
        "verdict": str(row["verdict"]),
        "evidence": str(row["evidence"]),
        "confidence": str(row["confidence"]),
        "created_at": str(row["created_at"]),
    }


def _row_to_replay_case_dict(row: Any) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "persona": str(row["persona"]),
        "front": str(row["front"]),
        "scope": str(row["scope"]),
        "label": str(row["label"]),
        "source_kind": str(row["source_kind"]),
        "user_text": str(row["user_text"]),
        "context_lines": _parse_json_str_list(row["context_json"]),
        "bot_reply": str(row["bot_reply"] or ""),
        "outcome_detail": _parse_json_dict(row["outcome_detail_json"]),
        "overlay_version": int(row["overlay_version"]) if row["overlay_version"] is not None else None,
        "fired_skill_ids": _parse_json_str_list(row["fired_skill_ids_json"]),
        "created_at": str(row["created_at"]),
    }


class _MemoryHarnessEvolutionMixin(_MemoryMixinBase):
    async def save_harness_overlay(
        self,
        *,
        persona: str,
        overlay_dict: dict[str, Any],
        status: str = "candidate",
        parent_version: int | None = None,
        notes: str = "",
        metrics: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Harness² オーバーレイを persona 内で連番採番して永続化する。"""
        persona_val = _normalize_persona(persona)
        status_val = str(status or "").strip().lower()
        if status_val not in ALLOWED_HARNESS_OVERLAY_STATUSES:
            raise ValueError(f"Invalid harness overlay status: {status!r}")
        if not isinstance(overlay_dict, dict):
            raise ValueError("overlay_dict must be a dict")
        if metrics is not None and not isinstance(metrics, dict):
            raise ValueError("metrics must be a dict or None")

        parent_ver = _to_optional_int(parent_version, field_name="parent_version")
        notes_val = str(notes or "")
        overlay_json = json_dumps(overlay_dict, ensure_ascii=False)
        metrics_json = json_dumps(metrics if metrics is not None else {}, ensure_ascii=False)
        now = utcnow_iso()
        activated_at: str | None = now if status_val in {"active", "canary"} else None

        async with self._cursor(commit=True) as cur:
            if status_val in {"active", "canary"}:
                await cur.execute(
                    """
                    UPDATE harness_overlays
                    SET status = 'superseded', updated_at = ?
                    WHERE persona = ? AND status = ?
                    """,
                    (now, persona_val, status_val),
                )

            await cur.execute(
                """
                SELECT COALESCE(MAX(version), 0) + 1 AS next_version
                FROM harness_overlays
                WHERE persona = ?
                """,
                (persona_val,),
            )
            ver_row = await cur.fetchone()
            version_val = int(ver_row["next_version"]) if ver_row is not None else 1

            await cur.execute(
                """
                INSERT INTO harness_overlays (
                    persona, version, status, parent_version,
                    overlay_json, notes, metrics_json,
                    created_at, activated_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    persona_val,
                    version_val,
                    status_val,
                    parent_ver,
                    overlay_json,
                    notes_val,
                    metrics_json,
                    now,
                    activated_at,
                    now,
                ),
            )
            row_id = int(cur.lastrowid or 0)

        return {
            "id": row_id,
            "persona": persona_val,
            "version": version_val,
            "status": status_val,
            "parent_version": parent_ver,
            "overlay": _parse_json_dict(overlay_json),
            "notes": notes_val,
            "metrics": _parse_json_dict(metrics_json),
            "created_at": now,
            "activated_at": activated_at,
            "updated_at": now,
        }

    async def get_active_harness_overlay(
        self,
        *,
        persona: str,
    ) -> dict[str, Any] | None:
        """有効なオーバーレイを返す（canary 最新を最優先、無ければ active 最新、無ければ None）。"""
        persona_val = _normalize_persona(persona)
        async with self._cursor() as cur:
            await cur.execute(
                """
                SELECT id, persona, version, status, parent_version,
                       overlay_json, notes, metrics_json,
                       created_at, activated_at, updated_at
                FROM harness_overlays
                WHERE persona = ?
                  AND status IN ('canary', 'active')
                ORDER BY CASE WHEN status = 'canary' THEN 0 ELSE 1 END ASC, version DESC
                LIMIT 1
                """,
                (persona_val,),
            )
            row = await cur.fetchone()
            return _row_to_overlay_dict(row) if row is not None else None

    async def get_harness_overlay_by_version(
        self,
        *,
        persona: str,
        version: int,
    ) -> dict[str, Any] | None:
        """persona と version を指定してオーバーレイを取得する。"""
        if isinstance(version, bool):
            raise ValueError("version must be an integer")
        persona_val = _normalize_persona(persona)
        async with self._cursor() as cur:
            await cur.execute(
                """
                SELECT id, persona, version, status, parent_version,
                       overlay_json, notes, metrics_json,
                       created_at, activated_at, updated_at
                FROM harness_overlays
                WHERE persona = ? AND version = ?
                LIMIT 1
                """,
                (persona_val, int(version)),
            )
            row = await cur.fetchone()
            return _row_to_overlay_dict(row) if row is not None else None

    async def list_harness_overlays(
        self,
        *,
        persona: str,
        statuses: Sequence[str] | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """オーバーレイ一覧を version 降順で取得する。"""
        persona_val = _normalize_persona(persona)
        limit_val = max(1, int(limit))
        query = """
            SELECT id, persona, version, status, parent_version,
                   overlay_json, notes, metrics_json,
                   created_at, activated_at, updated_at
            FROM harness_overlays
            WHERE persona = ?
        """
        params: list[Any] = [persona_val]

        if statuses:
            valid_statuses = [str(s).strip().lower() for s in statuses if str(s).strip()]
            if valid_statuses:
                placeholders = ",".join("?" for _ in valid_statuses)
                query += f" AND status IN ({placeholders})"
                params.extend(valid_statuses)

        query += " ORDER BY version DESC LIMIT ?"
        params.append(limit_val)

        async with self._cursor() as cur:
            await cur.execute(query, tuple(params))
            rows = list(await cur.fetchall())
            return [_row_to_overlay_dict(row) for row in rows]

    async def update_harness_overlay_status(
        self,
        *,
        persona: str,
        version: int,
        status: str,
        metrics_patch: dict[str, Any] | None = None,
        notes: str | None = None,
    ) -> bool:
        """オーバーレイのステータスを原子的に更新する（active/canary 昇格時は同種既存行を superseded 化）。"""
        if isinstance(version, bool):
            raise ValueError("version must be an integer")
        persona_val = _normalize_persona(persona)
        version_val = int(version)
        status_val = str(status or "").strip().lower()
        if status_val not in ALLOWED_HARNESS_OVERLAY_STATUSES:
            raise ValueError(f"Invalid harness overlay status: {status!r}")
        if metrics_patch is not None and not isinstance(metrics_patch, dict):
            raise ValueError("metrics_patch must be a dict or None")

        async with self._cursor(commit=True) as cur:
            await cur.execute(
                """
                SELECT id, metrics_json, notes, activated_at
                FROM harness_overlays
                WHERE persona = ? AND version = ?
                LIMIT 1
                """,
                (persona_val, version_val),
            )
            row = await cur.fetchone()
            if row is None:
                return False

            now = utcnow_iso()
            if status_val in {"active", "canary"}:
                await cur.execute(
                    """
                    UPDATE harness_overlays
                    SET status = 'superseded', updated_at = ?
                    WHERE persona = ? AND status = ? AND version <> ?
                    """,
                    (now, persona_val, status_val, version_val),
                )
                activated_at: str | None = now
            else:
                activated_at = str(row["activated_at"]) if row["activated_at"] is not None else None

            if metrics_patch is not None:
                current_metrics = _parse_json_dict(row["metrics_json"])
                merged_metrics = {**current_metrics, **metrics_patch}
                new_metrics_json = json_dumps(merged_metrics, ensure_ascii=False)
            else:
                new_metrics_json = str(row["metrics_json"] or "{}")

            new_notes = str(notes) if notes is not None else str(row["notes"] or "")

            await cur.execute(
                """
                UPDATE harness_overlays
                SET status = ?,
                    metrics_json = ?,
                    notes = ?,
                    activated_at = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    status_val,
                    new_metrics_json,
                    new_notes,
                    activated_at,
                    now,
                    int(row["id"]),
                ),
            )
            return int(cur.rowcount or 0) == 1

    async def add_harness_experience(
        self,
        *,
        persona: str,
        domain: str,
        overlay_version: int | None,
        cue: str,
        component: str,
        lesson: str,
        verdict: str,
        evidence: str,
        confidence: str = "medium",
    ) -> int:
        """帰属分析付き Harness² 経験レコードを追加する。"""
        persona_val = _normalize_persona(persona)
        verdict_val = str(verdict or "").strip().lower()
        if verdict_val not in ALLOWED_HARNESS_EXPERIENCE_VERDICTS:
            raise ValueError(f"Invalid harness experience verdict: {verdict!r}")
        confidence_val = str(confidence or "").strip().lower()
        if confidence_val not in ALLOWED_HARNESS_EXPERIENCE_CONFIDENCES:
            raise ValueError(f"Invalid harness experience confidence: {confidence!r}")

        overlay_ver = _to_optional_int(overlay_version, field_name="overlay_version")
        now = utcnow_iso()

        async with self._cursor(commit=True) as cur:
            await cur.execute(
                """
                INSERT INTO harness_experiences (
                    persona, domain, overlay_version, cue, component,
                    lesson, verdict, evidence, confidence, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    persona_val,
                    str(domain or "").strip(),
                    overlay_ver,
                    str(cue or "").strip(),
                    str(component or "").strip(),
                    str(lesson or "").strip(),
                    verdict_val,
                    str(evidence or "").strip(),
                    confidence_val,
                    now,
                ),
            )
            return int(cur.lastrowid or 0)

    async def list_harness_experiences(
        self,
        *,
        persona: str,
        domain: str | None = None,
        verdicts: Sequence[str] | None = None,
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        """経験レコード一覧を created_at DESC, id DESC 順で取得する。"""
        persona_val = _normalize_persona(persona)
        limit_val = max(1, int(limit))
        query = """
            SELECT id, persona, domain, overlay_version, cue, component,
                   lesson, verdict, evidence, confidence, created_at
            FROM harness_experiences
            WHERE persona = ?
        """
        params: list[Any] = [persona_val]

        if domain is not None and str(domain).strip():
            query += " AND domain = ?"
            params.append(str(domain).strip())

        if verdicts:
            valid_verdicts = [str(v).strip().lower() for v in verdicts if str(v).strip()]
            if valid_verdicts:
                placeholders = ",".join("?" for _ in valid_verdicts)
                query += f" AND verdict IN ({placeholders})"
                params.extend(valid_verdicts)

        query += " ORDER BY created_at DESC, id DESC LIMIT ?"
        params.append(limit_val)

        async with self._cursor() as cur:
            await cur.execute(query, tuple(params))
            rows = list(await cur.fetchall())
            return [_row_to_experience_dict(row) for row in rows]

    async def add_harness_replay_case(
        self,
        *,
        persona: str,
        front: str,
        scope: str,
        label: str,
        source_kind: str,
        user_text: str,
        context_lines: Sequence[str] | None = None,
        bot_reply: str = "",
        outcome_detail: dict[str, Any] | None = None,
        overlay_version: int | None = None,
        fired_skill_ids: Sequence[str] | None = None,
    ) -> int:
        """Probe 用の軽量リプレイケーススナップショットを保存する。"""
        persona_val = _normalize_persona(persona)
        label_val = str(label or "").strip().lower()
        if label_val not in ALLOWED_HARNESS_REPLAY_LABELS:
            raise ValueError(f"Invalid harness replay case label: {label!r}")
        if outcome_detail is not None and not isinstance(outcome_detail, dict):
            raise ValueError("outcome_detail must be a dict or None")

        overlay_ver = _to_optional_int(overlay_version, field_name="overlay_version")
        front_val = str(front or "").strip().lower()
        scope_val = str(scope or "").strip()
        source_kind_val = str(source_kind or "").strip()
        user_text_val = str(user_text or "").strip()[:_REPLAY_TEXT_MAX_CHARS]
        bot_reply_val = str(bot_reply or "").strip()[:_REPLAY_TEXT_MAX_CHARS]

        cleaned_context: list[str] = []
        if context_lines is not None:
            non_empty_lines = [str(line).strip() for line in context_lines if str(line).strip()]
            cleaned_context = [
                line[:_REPLAY_CONTEXT_LINE_MAX_CHARS]
                for line in non_empty_lines[-_REPLAY_CONTEXT_MAX_LINES:]
            ]

        cleaned_skills = [str(s).strip() for s in (fired_skill_ids or []) if str(s).strip()]

        context_json = json_dumps(cleaned_context, ensure_ascii=False)
        outcome_detail_json = json_dumps(
            outcome_detail if outcome_detail is not None else {},
            ensure_ascii=False,
        )
        fired_skill_ids_json = json_dumps(cleaned_skills, ensure_ascii=False)
        now = utcnow_iso()

        async with self._cursor(commit=True) as cur:
            await cur.execute(
                """
                INSERT INTO harness_replay_cases (
                    persona, front, scope, label, source_kind,
                    user_text, context_json, bot_reply, outcome_detail_json,
                    overlay_version, fired_skill_ids_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    persona_val,
                    front_val,
                    scope_val,
                    label_val,
                    source_kind_val,
                    user_text_val,
                    context_json,
                    bot_reply_val,
                    outcome_detail_json,
                    overlay_ver,
                    fired_skill_ids_json,
                    now,
                ),
            )
            return int(cur.lastrowid or 0)

    async def list_harness_replay_cases(
        self,
        *,
        persona: str,
        scope: str | None = None,
        label: str | None = None,
        since: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """リプレイケース一覧を created_at DESC, id DESC 順で取得する。"""
        persona_val = _normalize_persona(persona)
        limit_val = max(1, int(limit))
        query = """
            SELECT id, persona, front, scope, label, source_kind,
                   user_text, context_json, bot_reply, outcome_detail_json,
                   overlay_version, fired_skill_ids_json, created_at
            FROM harness_replay_cases
            WHERE persona = ?
        """
        params: list[Any] = [persona_val]

        if scope is not None and str(scope).strip():
            query += " AND scope = ?"
            params.append(str(scope).strip())

        if label is not None and str(label).strip():
            query += " AND label = ?"
            params.append(str(label).strip().lower())

        if since is not None and str(since).strip():
            query += " AND created_at >= ?"
            params.append(str(since).strip())

        query += " ORDER BY created_at DESC, id DESC LIMIT ?"
        params.append(limit_val)

        async with self._cursor() as cur:
            await cur.execute(query, tuple(params))
            rows = list(await cur.fetchall())
            return [_row_to_replay_case_dict(row) for row in rows]

    async def purge_harness_replay_cases(
        self,
        *,
        persona: str,
        retention_days: int = 30,
    ) -> int:
        """保持日数を超過したリプレイケースを削除し、削除件数を返す。"""
        persona_val = _normalize_persona(persona)
        retention_days_val = max(1, int(retention_days))
        cutoff_dt = datetime.now(timezone.utc) - timedelta(days=retention_days_val)
        cutoff_iso = cutoff_dt.replace(microsecond=0).isoformat()

        async with self._cursor(commit=True) as cur:
            await cur.execute(
                """
                DELETE FROM harness_replay_cases
                WHERE persona = ? AND created_at < ?
                """,
                (persona_val, cutoff_iso),
            )
            return int(cur.rowcount or 0)
