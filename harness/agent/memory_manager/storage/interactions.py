"""
[AI Agent Summary]
Bot発話ログ、チャンネル要約、エピソード記憶、想起（Prospective memory）を担当するモジュール。
This module handles bot utterances, channel summaries, episodic memories, and prospective memory management.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Sequence, TYPE_CHECKING

from ..compat import json_dumps, json_loads, utcnow_iso
from .base import _MemoryStoreBase
from lib.db_utils import fetch_all_dicts, fetch_one_dict

if TYPE_CHECKING:
    _MemoryMixinBase = _MemoryStoreBase
else:
    _MemoryMixinBase = object

log = logging.getLogger(__name__)

_EXCLUDED_EPISODE_TAGS = {
    "joy", "anticipation", "anger", "disgust", "sadness", "surprise", "fear",
    "neutral", "none", "curiosity", "trust", "episode", "discord", "x",
    "x_timeline", "img", "img_top5", "img_thread", "browser_read_url",
    "browser_search", "simple_search", "web",
}


def _extract_summary_topic_labels(summary_text: str, existing_topic_labels: Any = None) -> list[str]:
    if existing_topic_labels:
        if isinstance(existing_topic_labels, list):
            return [str(x).strip() for x in existing_topic_labels if str(x).strip()]
        try:
            parsed = json_loads(str(existing_topic_labels))
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except Exception:
            pass
    clean_summary = str(summary_text or "").strip()
    if not clean_summary:
        return []
    import re
    katakana = re.findall(r"[ァ-ヶヴー]{2,}", clean_summary)
    kanji = re.findall(r"[\u4e00-\u9fff]{2,}", clean_summary)
    candidates: list[str] = []
    seen: set[str] = set()
    for w in katakana + kanji:
        w_clean = w.strip()
        if w_clean and w_clean not in seen and len(w_clean) <= 20:
            seen.add(w_clean)
            candidates.append(w_clean)
            if len(candidates) >= 5:
                break
    return candidates


def _extract_episode_key_topics(tags_raw: Any, existing_key_topics: Any = None) -> list[str]:
    if existing_key_topics:
        if isinstance(existing_key_topics, list):
            return [str(x).strip() for x in existing_key_topics if str(x).strip()]
        try:
            parsed = json_loads(str(existing_key_topics))
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except Exception:
            pass
    if not tags_raw:
        return []
    tags: list[str] = []
    if isinstance(tags_raw, list):
        tags = [str(x).strip() for x in tags_raw if str(x).strip()]
    else:
        try:
            parsed_tags = json_loads(str(tags_raw))
            if isinstance(parsed_tags, list):
                tags = [str(x).strip() for x in parsed_tags if str(x).strip()]
        except Exception:
            pass
    key_topics = [
        t for t in tags
        if t.lower() not in _EXCLUDED_EPISODE_TAGS and not t.startswith("emotion_")
    ]
    return key_topics


class _MemoryInteractionsMixin(_MemoryMixinBase):
    async def add_bot_utterance(
        self,
        *,
        persona: str,
        guild_id: int | None,
        channel_id: int | None,
        content: str,
        reference_note: str | None = None,
    ) -> int:
        persona = str(persona or "").strip() or "default"
        content = str(content or "").strip()
        if not content:
            raise ValueError("empty bot utterance")
        content = content[:2000]

        clean_ref_note: str | None = None
        if reference_note is not None:
            stripped_note = str(reference_note).strip()
            clean_ref_note = stripped_note[:800] if stripped_note else None

        async with self._cursor(commit=True) as cur:
            await cur.execute("""
                INSERT INTO bot_utterances (
                    persona, guild_id, channel_id, content, created_at, reference_note
                ) VALUES (?, ?, ?, ?, ?, ?)
            """, (
                persona,
                guild_id,
                channel_id,
                content,
                utcnow_iso(),
                clean_ref_note,
            ))
            return int(cur.lastrowid or 0)

    async def add_bot_activity(
        self,
        *,
        persona: str,
        front: str,
        kind: str,
        summary: str,
        detail: str | None = None,
        guild_id: int | None = None,
        channel_id: int | None = None,
        source_ref: str | None = None,
    ) -> int:
        persona = str(persona or "").strip() or "default"
        front = str(front or "").strip().lower()
        kind = str(kind or "").strip().lower()
        summary = str(summary or "").strip()
        if not summary:
            raise ValueError("empty bot activity summary")
        summary = summary[:400]

        clean_detail: str | None = None
        if detail is not None:
            stripped_detail = str(detail).strip()
            clean_detail = stripped_detail[:800] if stripped_detail else None

        clean_ref: str | None = str(source_ref).strip()[:200] if source_ref else None

        async with self._cursor(commit=True) as cur:
            await cur.execute("""
                INSERT INTO bot_activities (
                    persona, front, kind, summary, detail, guild_id, channel_id, source_ref, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                persona,
                front,
                kind,
                summary,
                clean_detail,
                guild_id,
                channel_id,
                clean_ref,
                utcnow_iso(),
            ))
            return int(cur.lastrowid or 0)

    async def search_bot_activities(
        self,
        *,
        persona: str,
        fronts: Sequence[str] | None = None,
        kinds: Sequence[str] | None = None,
        since: str | None = None,
        until: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        persona_str = str(persona or "").strip() or "default"
        query = """
            SELECT id, persona, front, kind, summary, detail, guild_id, channel_id, source_ref, created_at
            FROM bot_activities
            WHERE persona = ?
        """
        params: list[Any] = [persona_str]

        if fronts:
            valid_fronts = [str(f).strip().lower() for f in fronts if str(f).strip()]
            if valid_fronts:
                placeholders = ",".join("?" for _ in valid_fronts)
                query += f" AND front IN ({placeholders})"
                params.extend(valid_fronts)

        if kinds:
            valid_kinds = [str(k).strip().lower() for k in kinds if str(k).strip()]
            if valid_kinds:
                placeholders = ",".join("?" for _ in valid_kinds)
                query += f" AND kind IN ({placeholders})"
                params.extend(valid_kinds)

        if since:
            query += " AND created_at >= ?"
            params.append(str(since))

        if until:
            query += " AND created_at <= ?"
            params.append(str(until))

        query += " ORDER BY created_at DESC LIMIT ?"
        params.append(max(1, int(limit)))

        async with self._cursor() as cur:
            await cur.execute(query, tuple(params))
            rows = list(await cur.fetchall())
            return [
                {
                    "id": int(row["id"]),
                    "persona": str(row["persona"]),
                    "front": str(row["front"]),
                    "kind": str(row["kind"]),
                    "summary": str(row["summary"]),
                    "detail": str(row["detail"]) if row["detail"] is not None else None,
                    "guild_id": row["guild_id"],
                    "channel_id": row["channel_id"],
                    "source_ref": str(row["source_ref"]) if row["source_ref"] is not None else None,
                    "created_at": str(row["created_at"]),
                }
                for row in rows
            ]

    async def purge_bot_activities(
        self,
        *,
        persona: str,
        retention_days: int = 180,
    ) -> int:
        persona_str = str(persona or "").strip() or "default"
        retention_days = max(1, int(retention_days))
        cutoff_dt = datetime.now(timezone.utc) - timedelta(days=retention_days)
        cutoff_iso = cutoff_dt.replace(microsecond=0).isoformat()

        async with self._cursor(commit=True) as cur:
            await cur.execute("""
                DELETE FROM bot_activities
                WHERE persona = ? AND created_at < ?
            """, (persona_str, cutoff_iso))
            return int(cur.rowcount or 0)

    async def update_bot_activity_detail(self, activity_id: int, detail_patch: dict[str, Any]) -> bool:
        """bot_activities.detail（JSON dict）をトップレベルで部分更新する。

        上限値800は add_bot_activity と同じ値だが、add_bot_activity の800字切り捨てとは異なり、
        切り捨てると JSON が途中で切れて解釈不能になるため、800字を超える場合は書き込まずに False を返す。
        """
        if isinstance(activity_id, bool):
            return False
        try:
            row_id = int(activity_id)
        except (TypeError, ValueError):
            return False
        if row_id <= 0:
            return False
        if not isinstance(detail_patch, dict):
            return False

        async with self._cursor(commit=True) as cur:
            await cur.execute(
                "SELECT detail FROM bot_activities WHERE id = ?",
                (row_id,),
            )
            row = await cur.fetchone()
            if row is None:
                return False

            raw_detail = row["detail"]
            if raw_detail is None:
                current: dict[str, Any] = {}
            else:
                try:
                    parsed = json_loads(str(raw_detail))
                except Exception:
                    return False
                if not isinstance(parsed, dict):
                    return False
                current = parsed

            merged = {**current, **detail_patch}
            try:
                serialized = json_dumps(merged)
            except (TypeError, ValueError):
                return False

            # 上限値800は add_bot_activity と同じ値。
            # add_bot_activity の800字切り捨てとは扱いが異なり、切り捨てると JSON が
            # 途中で切れて解釈不能になるため、800字超過時は書き込まずに False を返す。
            if len(serialized) > 800:
                return False

            await cur.execute(
                "UPDATE bot_activities SET detail = ? WHERE id = ?",
                (serialized, row_id),
            )
            return int(cur.rowcount or 0) == 1

    async def get_recent_bot_utterances_detailed(
        self,
        *,
        persona: str,
        guild_id: int | None,
        channel_id: int | None,
        limit: int = 20,
        max_age_sec: float | None = None,
    ) -> list[dict[str, str]]:
        """直近のBot発言とその言及根拠メモを新しい順（降順）で取得する。"""
        persona_str = str(persona or "").strip() or "default"
        query = """
            SELECT content, COALESCE(reference_note, '') AS reference_note
            FROM bot_utterances
            WHERE persona = ?
              AND COALESCE(guild_id, -1) = COALESCE(?, -1)
              AND COALESCE(channel_id, -1) = COALESCE(?, -1)
        """
        params: list[Any] = [persona_str, guild_id, channel_id]
        if max_age_sec is not None and max_age_sec > 0:
            since_dt = datetime.now(timezone.utc) - timedelta(seconds=float(max_age_sec))
            since_iso = since_dt.replace(microsecond=0).isoformat()
            query += " AND created_at >= ?"
            params.append(since_iso)
        query += " ORDER BY created_at DESC LIMIT ?"
        params.append(int(limit))

        async with self._cursor() as cur:
            await cur.execute(query, tuple(params))
            rows = list(await cur.fetchall())
            return [
                {
                    "content": str(row["content"]),
                    "reference_note": str(row["reference_note"]),
                }
                for row in rows
            ]

    async def get_recent_bot_utterances(
        self,
        *,
        persona: str,
        guild_id: int | None,
        channel_id: int | None,
        limit: int = 3,
        max_age_sec: float | None = None,
    ) -> list[str]:
        persona_str = str(persona or "").strip() or "default"
        query = """
            SELECT content
            FROM bot_utterances
            WHERE persona = ?
              AND COALESCE(guild_id, -1) = COALESCE(?, -1)
              AND COALESCE(channel_id, -1) = COALESCE(?, -1)
        """
        params: list[Any] = [persona_str, guild_id, channel_id]
        if max_age_sec is not None and max_age_sec > 0:
            since_dt = datetime.now(timezone.utc) - timedelta(seconds=float(max_age_sec))
            since_iso = since_dt.replace(microsecond=0).isoformat()
            query += " AND created_at >= ?"
            params.append(since_iso)
        query += " ORDER BY created_at DESC LIMIT ?"
        params.append(int(limit))

        async with self._cursor() as cur:
            await cur.execute(query, tuple(params))
            rows = list(await cur.fetchall())
            return [str(row["content"]) for row in reversed(rows)]

    async def set_channel_summary(
        self,
        *,
        persona: str,
        guild_id: int | None,
        channel_id: int,
        summary: str,
        source_count: int,
        topic_labels: list[str] | str | None = None,
    ) -> None:
        now = utcnow_iso()
        persona = str(persona or "").strip() or "default"
        summary = str(summary or "").strip()
        if not summary:
            raise ValueError("empty channel summary")
        source_count = max(0, int(source_count))

        async with self._cursor(commit=True) as cur:
            await cur.execute("""
                SELECT id
                FROM channel_summaries
                WHERE persona = ?
                  AND COALESCE(guild_id, -1) = COALESCE(?, -1)
                  AND channel_id = ?
                LIMIT 1
            """, (persona, guild_id, channel_id))
            row = await cur.fetchone()

            if row:
                await cur.execute("""
                    UPDATE channel_summaries
                    SET summary = ?, source_count = ?, updated_at = ?
                    WHERE id = ?
                """, (summary, source_count, now, row["id"]))
            else:
                await cur.execute("""
                    INSERT INTO channel_summaries (
                        persona, guild_id, channel_id, summary, source_count, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                """, (persona, guild_id, channel_id, summary, source_count, now))

    async def get_channel_summary(
        self,
        *,
        persona: str,
        guild_id: int | None,
        channel_id: int,
    ) -> dict[str, Any] | None:
        async with self._cursor() as cur:
            await cur.execute("""
                SELECT *
                FROM channel_summaries
                WHERE persona = ?
                  AND COALESCE(guild_id, -1) = COALESCE(?, -1)
                  AND channel_id = ?
                LIMIT 1
            """, (persona, guild_id, channel_id))
            row = await fetch_one_dict(cur)
            if row is not None:
                topic_labels = _extract_summary_topic_labels(str(row.get("summary") or ""), row.get("topic_labels"))
                row["topic_labels"] = topic_labels
            return row

    async def list_channel_summaries(
        self,
        *,
        persona: str,
        guild_id: int | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        persona_str = str(persona or "").strip() or "default"
        params: list[Any] = [persona_str]
        where = ["persona = ?"]
        if guild_id is not None:
            where.append("COALESCE(guild_id, -1) = COALESCE(?, -1)")
            params.append(guild_id)
        params.append(max(int(limit), 1))
        async with self._cursor() as cur:
            await cur.execute(
                f"""
                SELECT *
                FROM channel_summaries
                WHERE {' AND '.join(where)}
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                tuple(params),
            )
            rows = await fetch_all_dicts(cur)
            results: list[dict[str, Any]] = []
            for r in rows:
                d = dict(r)
                topic_labels = _extract_summary_topic_labels(str(d.get("summary") or ""), d.get("topic_labels"))
                d["topic_labels"] = topic_labels
                results.append(d)
            return results

    async def get_conversation_state(
        self,
        *,
        persona: str,
        guild_id: int | None,
        channel_id: int,
    ) -> dict[str, Any] | None:
        persona_str = str(persona or "").strip() or "default"
        async with self._cursor() as cur:
            await cur.execute(
                """
                SELECT state_json, turn_count, updated_at
                FROM conversation_states
                WHERE persona = ?
                  AND COALESCE(guild_id, -1) = COALESCE(?, -1)
                  AND channel_id = ?
                LIMIT 1
                """,
                (persona_str, guild_id, channel_id),
            )
            row = await cur.fetchone()
            if not row:
                return None
            try:
                state = json.loads(row["state_json"])
                if isinstance(state, dict):
                    state["_turn_count"] = row["turn_count"]
                    state["_updated_at"] = row["updated_at"]
                    return state
            except Exception as e:
                log.warning("Failed to parse conversation state json: %r", e)
            return None

    async def set_conversation_state(
        self,
        *,
        persona: str,
        guild_id: int | None,
        channel_id: int,
        state: dict[str, Any],
        turn_count: int,
    ) -> None:
        persona_str = str(persona or "").strip() or "default"
        now = utcnow_iso()
        # メタキーの除外とJSON化
        clean_state = {k: v for k, v in state.items() if not k.startswith("_")}
        state_json = json.dumps(clean_state, ensure_ascii=False)
        async with self._cursor(commit=True) as cur:
            if guild_id is None:
                await cur.execute(
                    """
                    SELECT 1 FROM conversation_states
                    WHERE persona = ? AND guild_id IS NULL AND channel_id = ?
                    LIMIT 1
                    """,
                    (persona_str, channel_id),
                )
                row = await cur.fetchone()
                if row:
                    await cur.execute(
                        """
                        UPDATE conversation_states
                        SET state_json = ?, turn_count = ?, updated_at = ?
                        WHERE persona = ? AND guild_id IS NULL AND channel_id = ?
                        """,
                        (state_json, int(turn_count), now, persona_str, channel_id),
                    )
                    return
            await cur.execute(
                """
                INSERT INTO conversation_states (
                    persona, guild_id, channel_id, state_json, turn_count, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(persona, guild_id, channel_id) DO UPDATE SET
                    state_json = excluded.state_json,
                    turn_count = excluded.turn_count,
                    updated_at = excluded.updated_at
                """,
                (persona_str, guild_id, channel_id, state_json, int(turn_count), now),
            )

    async def save_channel_thread(
        self,
        *,
        persona: str,
        guild_id: int | None,
        channel_id: int,
        thread_key: str,
        topic: str,
        participants: list[str],
        turns: list[dict[str, Any]],
        last_active_ts: float,
    ) -> None:
        await self._ensure_initialized()
        now = utcnow_iso()
        participants_str = json_dumps(participants)
        turns_json = json_dumps(turns)

        async with self._cursor(commit=True) as cur:
            await cur.execute("""
                SELECT id
                FROM channel_threads
                WHERE persona = ?
                  AND COALESCE(guild_id, -1) = COALESCE(?, -1)
                  AND channel_id = ?
                  AND thread_key = ?
                LIMIT 1
            """, (persona, guild_id, channel_id, thread_key))
            row = await cur.fetchone()

            if row:
                await cur.execute("""
                    UPDATE channel_threads
                    SET topic = ?, participants = ?, turns_json = ?, last_active_ts = ?, updated_at = ?
                    WHERE id = ?
                """, (topic, participants_str, turns_json, last_active_ts, now, row["id"]))
            else:
                await cur.execute("""
                    INSERT INTO channel_threads (
                        persona, guild_id, channel_id, thread_key, topic, participants, turns_json, last_active_ts, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (persona, guild_id, channel_id, thread_key, topic, participants_str, turns_json, last_active_ts, now, now))

    async def get_active_channel_threads(
        self,
        *,
        persona: str,
        guild_id: int | None,
        channel_id: int,
        min_active_ts: float,
    ) -> list[dict[str, Any]]:
        await self._ensure_initialized()
        async with self._cursor() as cur:
            await cur.execute("""
                SELECT *
                FROM channel_threads
                WHERE persona = ?
                  AND COALESCE(guild_id, -1) = COALESCE(?, -1)
                  AND channel_id = ?
                  AND last_active_ts >= ?
                ORDER BY last_active_ts DESC
            """, (persona, guild_id, channel_id, min_active_ts))
            rows = await fetch_all_dicts(cur)
            results = []
            for r in rows:
                d = dict(r)
                try:
                    d["participants"] = json_loads(str(d.get("participants") or "[]"))
                except Exception:
                    d["participants"] = []
                try:
                    d["turns"] = json_loads(str(d.get("turns_json") or "[]"))
                except Exception:
                    d["turns"] = []
                results.append(d)
            return results

    async def add_episode(
        self,
        *,
        persona: str,
        guild_id: int | None,
        channel_id: int | None,
        user_id: int | None,
        summary: str,
        what: str | None = None,
        bot_action: str | None = None,
        user_reaction: str | None = None,
        emotion_before: dict[str, Any] | None = None,
        emotion_after: dict[str, Any] | None = None,
        importance: float = 0.5,
        tags: list[str] | None = None,
        key_topics: list[str] | None = None,
        created_at: str | None = None,
        promoted_at: str | None = None,
    ) -> int:
        await self._ensure_initialized()

        persona = str(persona or "").strip() or "default"
        summary = str(summary or "").strip()
        if not summary:
            raise ValueError("empty episode summary")

        normalized_tags = [str(tag).strip() for tag in (tags or []) if str(tag).strip()]
        if key_topics:
            for kt in key_topics:
                kt_clean = str(kt).strip()
                if kt_clean and kt_clean not in normalized_tags:
                    normalized_tags.append(kt_clean)
        normalized_importance = max(0.0, min(1.0, float(importance)))
        created = str(created_at or utcnow_iso()).strip() or utcnow_iso()

        async with self._cursor(commit=True) as cur:
            await cur.execute(
                """
                INSERT INTO memory_episodes (
                    persona, guild_id, channel_id, user_id,
                    summary, what, bot_action, user_reaction,
                    emotion_before_json, emotion_after_json,
                    importance, tags_json, created_at, promoted_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    persona,
                    guild_id,
                    channel_id,
                    user_id,
                    summary[:280],
                    str(what or "").strip()[:600] or None,
                    str(bot_action or "").strip()[:600] or None,
                    str(user_reaction or "").strip()[:600] or None,
                    json_dumps(emotion_before, ensure_ascii=False) if emotion_before else None,
                    json_dumps(emotion_after, ensure_ascii=False) if emotion_after else None,
                    normalized_importance,
                    json_dumps(normalized_tags, ensure_ascii=False) if normalized_tags else None,
                    created,
                    str(promoted_at or "").strip() or None,
                ),
            )
            return int(cur.lastrowid or 0)

    async def list_recent_episodes(
        self,
        *,
        persona: str,
        guild_id: int | None,
        channel_id: int | None = None,
        user_id: int | None = None,
        limit: int = 5,
        min_importance: float = 0.0,
        promoted_only: bool | None = None,
    ) -> list[dict[str, Any]]:
        params: list[Any] = [str(persona or "").strip() or "default", guild_id, float(min_importance)]
        where = [
            "persona = ?",
            "COALESCE(guild_id, -1) = COALESCE(?, -1)",
            "importance >= ?",
        ]
        if channel_id is not None:
            where.append("(COALESCE(channel_id, -1) = COALESCE(?, -1) OR channel_id IS NULL)")
            params.append(channel_id)
        if user_id is not None:
            where.append("(COALESCE(user_id, -1) = COALESCE(?, -1) OR user_id IS NULL)")
            params.append(user_id)
        if promoted_only is True:
            where.append("promoted_at IS NOT NULL")
        elif promoted_only is False:
            where.append("promoted_at IS NULL")
        params.append(max(int(limit), 1))

        async with self._cursor() as cur:
            await cur.execute(
                f"""
                SELECT *
                FROM memory_episodes
                WHERE {' AND '.join(where)}
                ORDER BY importance DESC, created_at DESC
                LIMIT ?
                """,
                tuple(params),
            )
            rows = await fetch_all_dicts(cur)
            results: list[dict[str, Any]] = []
            for r in rows:
                d = dict(r)
                key_topics = _extract_episode_key_topics(d.get("tags_json") or d.get("tags"), d.get("key_topics"))
                d["key_topics"] = key_topics
                results.append(d)
            return results

    async def list_episodes(
        self,
        *,
        persona: str,
        guild_id: int | None,
        channel_id: int | None = None,
        user_id: int | None = None,
        limit: int = 5,
        min_importance: float = 0.0,
        promoted_only: bool | None = None,
    ) -> list[dict[str, Any]]:
        return await self.list_recent_episodes(
            persona=persona,
            guild_id=guild_id,
            channel_id=channel_id,
            user_id=user_id,
            limit=limit,
            min_importance=min_importance,
            promoted_only=promoted_only,
        )

    async def add_prospective_memory(
        self,
        *,
        persona: str,
        guild_id: int | None,
        channel_id: int | None,
        target_user_id: int | None,
        kind: str = "event_based",
        cue_keywords: list[str] | None = None,
        cue_topic_tag: str | None = None,
        intent: str,
        priority: float = 0.5,
        due_at: str | None = None,
        expires_at: str | None = None,
        status: str = "pending",
    ) -> int:
        persona = str(persona or "").strip() or "default"
        intent = str(intent or "").strip()
        if not intent:
            raise ValueError("empty prospective intent")

        normalized_keywords = [str(v).strip() for v in (cue_keywords or []) if str(v).strip()]
        normalized_kind = str(kind or "event_based").strip() or "event_based"
        normalized_status = str(status or "pending").strip() or "pending"
        normalized_due_at = str(due_at or "").strip() or None
        normalized_expires_at = str(expires_at or "").strip() or None

        async with self._cursor(commit=True) as cur:
            await cur.execute(
                """
                INSERT INTO memory_prospective (
                    persona, guild_id, channel_id, target_user_id,
                    kind, cue_keywords_json, cue_topic_tag, intent,
                    priority, due_at, expires_at, status, created_at, triggered_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                """,
                (
                    persona,
                    guild_id,
                    channel_id,
                    target_user_id,
                    normalized_kind[:32],
                    json_dumps(normalized_keywords, ensure_ascii=False) if normalized_keywords else None,
                    str(cue_topic_tag or "").strip()[:80] or None,
                    intent[:400],
                    max(0.0, min(1.0, float(priority))),
                    normalized_due_at,
                    normalized_expires_at,
                    normalized_status[:24],
                    utcnow_iso(),
                ),
            )
            return int(cur.lastrowid or 0)

    async def list_due_prospective_memories(
        self,
        *,
        persona: str,
        now_iso: str,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """期日が到来した未処理の prospective memory を取得する。"""
        persona_str = str(persona or "").strip() or "default"
        now_str = str(now_iso or "").strip()
        limit_val = max(1, int(limit))

        async with self._cursor() as cur:
            await cur.execute(
                """
                SELECT id, persona, guild_id, channel_id, target_user_id, kind,
                       cue_keywords_json, cue_topic_tag, intent, priority, due_at, expires_at, created_at
                FROM memory_prospective
                WHERE persona = ? AND status = 'pending' AND due_at IS NOT NULL AND due_at <= ?
                ORDER BY priority DESC, due_at ASC
                LIMIT ?
                """,
                (persona_str, now_str, limit_val),
            )
            return await fetch_all_dicts(cur)

    async def list_pending_prospective_memories(
        self,
        *,
        persona: str,
        guild_id: int | None,
        channel_id: int | None,
        target_user_id: int | None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        async with self._cursor() as cur:
            await cur.execute(
                """
                SELECT *
                FROM memory_prospective
                WHERE persona = ?
                  AND COALESCE(guild_id, -1) = COALESCE(?, -1)
                  AND status = 'pending'
                  AND (
                        COALESCE(channel_id, -1) = COALESCE(?, -1)
                        OR channel_id IS NULL
                  )
                  AND (
                        COALESCE(target_user_id, -1) = COALESCE(?, -1)
                        OR target_user_id IS NULL
                  )
                ORDER BY priority DESC, created_at DESC
                LIMIT ?
                """,
                (
                    str(persona or "").strip() or "default",
                    guild_id,
                    channel_id,
                    target_user_id,
                    max(int(limit), 1),
                ),
            )
            return await fetch_all_dicts(cur)

    async def mark_prospective_triggered(self, record_id: int) -> None:
        async with self._cursor(commit=True) as cur:
            await cur.execute(
                """
                UPDATE memory_prospective
                SET status = 'done', triggered_at = ?
                WHERE id = ?
                """,
                (utcnow_iso(), int(record_id)),
            )

    async def expire_prospective_memories(self, *, persona: str) -> int:
        now = utcnow_iso()
        async with self._cursor(commit=True) as cur:
            await cur.execute(
                """
                UPDATE memory_prospective
                SET status = 'expired'
                WHERE persona = ?
                  AND status = 'pending'
                  AND expires_at IS NOT NULL
                  AND expires_at <> ''
                  AND expires_at < ?
                """,
                (str(persona or "").strip() or "default", now),
            )
            return int(cur.rowcount or 0)

    async def add_research_followup(
        self,
        *,
        persona: str,
        guild_id: str | int | None = None,
        channel_id: str | int,
        target_user_id: str | int,
        request_text: str,
        query: str,
        explicit: bool | int = False,
        now_iso: str | None = None,
    ) -> int:
        persona_val = str(persona or "").strip() or "default"
        req_val = str(request_text or "").strip()
        if not req_val:
            raise ValueError("empty research_followup request_text")
        query_val = str(query or "").strip()
        if not query_val:
            raise ValueError("empty research_followup query")

        guild_val = str(guild_id).strip() if guild_id is not None and str(guild_id).strip() else None
        channel_val = str(channel_id if channel_id is not None else "").strip()
        user_val = str(target_user_id if target_user_id is not None else "").strip()
        explicit_val = 1 if bool(explicit) else 0
        created_val = str(now_iso or "").strip() or utcnow_iso()

        async with self._cursor(commit=True) as cur:
            await cur.execute(
                """
                INSERT INTO research_followups (
                    persona, guild_id, channel_id, target_user_id,
                    request_text, query, explicit, status,
                    findings, sources_json, attempts, mention,
                    created_at, deliver_after, researched_at, delivered_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', NULL, NULL, 0, NULL, ?, NULL, NULL, NULL)
                """,
                (
                    persona_val,
                    guild_val,
                    channel_val,
                    user_val,
                    req_val,
                    query_val,
                    explicit_val,
                    created_val,
                ),
            )
            return int(cur.lastrowid or 0)

    async def list_pending_research_followups(
        self,
        *,
        persona: str,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        persona_val = str(persona or "").strip() or "default"
        limit_val = max(1, int(limit))
        async with self._cursor() as cur:
            await cur.execute(
                """
                SELECT *
                FROM research_followups
                WHERE persona = ?
                  AND status = 'pending'
                ORDER BY created_at ASC, id ASC
                LIMIT ?
                """,
                (persona_val, limit_val),
            )
            return await fetch_all_dicts(cur)

    async def list_user_active_research_followups(
        self,
        *,
        persona: str,
        target_user_id: str | int,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        persona_val = str(persona or "").strip() or "default"
        user_val = str(target_user_id if target_user_id is not None else "").strip()
        limit_val = max(1, int(limit))
        async with self._cursor() as cur:
            await cur.execute(
                """
                SELECT *
                FROM research_followups
                WHERE persona = ?
                  AND target_user_id = ?
                  AND status IN ('pending', 'researched')
                ORDER BY created_at DESC, id DESC
                LIMIT ?
                """,
                (persona_val, user_val, limit_val),
            )
            return await fetch_all_dicts(cur)

    async def mark_research_followup_researched(
        self,
        record_id: int,
        *,
        findings: str,
        sources_json: str | list[Any] | None,
        deliver_after: str,
        now_iso: str | None = None,
    ) -> None:
        if sources_json is None:
            sources_val: str | None = None
        elif isinstance(sources_json, str):
            sources_val = sources_json
        else:
            sources_val = json_dumps(sources_json, ensure_ascii=False)

        researched_val = str(now_iso or "").strip() or utcnow_iso()
        deliver_after_val = str(deliver_after or "").strip() or None

        async with self._cursor(commit=True) as cur:
            await cur.execute(
                """
                UPDATE research_followups
                SET status = 'researched',
                    findings = ?,
                    sources_json = ?,
                    deliver_after = ?,
                    researched_at = ?
                WHERE id = ?
                """,
                (
                    str(findings or ""),
                    sources_val,
                    deliver_after_val,
                    researched_val,
                    int(record_id),
                ),
            )

    async def list_deliverable_research_followups(
        self,
        *,
        persona: str,
        now_iso: str,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        persona_val = str(persona or "").strip() or "default"
        now_val = str(now_iso or "").strip()
        limit_val = max(1, int(limit))
        async with self._cursor() as cur:
            await cur.execute(
                """
                SELECT *
                FROM research_followups
                WHERE persona = ?
                  AND status = 'researched'
                  AND deliver_after IS NOT NULL
                  AND deliver_after <> ''
                  AND deliver_after <= ?
                ORDER BY deliver_after ASC, id ASC
                LIMIT ?
                """,
                (persona_val, now_val, limit_val),
            )
            return await fetch_all_dicts(cur)

    async def mark_research_followup_delivered(
        self,
        record_id: int,
        *,
        mention: bool,
        now_iso: str | None = None,
    ) -> None:
        mention_val = 1 if bool(mention) else 0
        delivered_val = str(now_iso or "").strip() or utcnow_iso()
        async with self._cursor(commit=True) as cur:
            await cur.execute(
                """
                UPDATE research_followups
                SET status = 'delivered',
                    mention = ?,
                    delivered_at = ?
                WHERE id = ?
                """,
                (mention_val, delivered_val, int(record_id)),
            )

    async def increment_research_followup_attempts(self, record_id: int) -> int:
        rec_id = int(record_id)
        async with self._cursor(commit=True) as cur:
            await cur.execute(
                """
                UPDATE research_followups
                SET attempts = COALESCE(attempts, 0) + 1
                WHERE id = ?
                """,
                (rec_id,),
            )
            await cur.execute(
                "SELECT attempts FROM research_followups WHERE id = ?",
                (rec_id,),
            )
            row = await fetch_one_dict(cur)
            return int(row["attempts"]) if row and row.get("attempts") is not None else 0

    async def mark_research_followup_failed(self, record_id: int) -> None:
        async with self._cursor(commit=True) as cur:
            await cur.execute(
                """
                UPDATE research_followups
                SET status = 'failed'
                WHERE id = ?
                """,
                (int(record_id),),
            )

    async def expire_research_followups(
        self,
        *,
        persona: str,
        cutoff_iso: str,
    ) -> int:
        persona_val = str(persona or "").strip() or "default"
        cutoff_val = str(cutoff_iso or "").strip()
        async with self._cursor(commit=True) as cur:
            await cur.execute(
                """
                UPDATE research_followups
                SET status = 'expired'
                WHERE persona = ?
                  AND status IN ('pending', 'researched')
                  AND created_at < ?
                """,
                (persona_val, cutoff_val),
            )
            return int(cur.rowcount or 0)

    async def record_user_relationship_log(
        self,
        *,
        persona: str,
        guild_id: int | None,
        channel_id: int | None,
        user_id: int,
        user_name: str | None = None,
        user_text: str,
        bot_appraisal: str | None = None,
        dominant_emotion: str | None = None,
        emotion_scores: dict[str, float] | None = None,
        affinity: float = 0.0,
        trust: float = 0.0,
        affection: float = 0.0,
        hatred: float = 0.0,
        max_logs_per_user: int = 50,
    ) -> int:
        """ユーザーとの対話内容とBotの心情評価・関係値をログに記録する。"""
        persona_val = str(persona or "default").strip()
        user_text_val = str(user_text or "").strip()[:1000]
        if not user_text_val:
            return 0
        appraisal_val = str(bot_appraisal or "").strip()[:500] if bot_appraisal else None
        dominant_val = str(dominant_emotion or "").strip() or None
        scores_json = json_dumps(emotion_scores) if emotion_scores else None
        now_iso = utcnow_iso()

        async with self._cursor(commit=True) as cur:
            await cur.execute(
                """
                INSERT INTO user_relationship_logs (
                    persona, guild_id, channel_id, user_id, user_name,
                    user_text, bot_appraisal, dominant_emotion, emotion_scores_json,
                    affinity, trust, affection, hatred, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    persona_val,
                    guild_id,
                    channel_id,
                    int(user_id),
                    str(user_name or "").strip() or None,
                    user_text_val,
                    appraisal_val,
                    dominant_val,
                    scores_json,
                    float(affinity),
                    float(trust),
                    float(affection),
                    float(hatred),
                    now_iso,
                ),
            )
            inserted_id = int(cur.lastrowid or 0)

        if max_logs_per_user > 0:
            try:
                await self.trim_old_user_relationship_logs(
                    persona=persona_val,
                    user_id=int(user_id),
                    keep_count=max_logs_per_user,
                )
            except Exception as e:
                log.debug("trim_old_user_relationship_logs error: %r", e)

        return inserted_id

    async def get_recent_user_relationship_logs(
        self,
        *,
        persona: str,
        user_id: int,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """指定ユーザーの直近の対話ログとBot心情評価を取得する（新しい順）。"""
        persona_val = str(persona or "default").strip()
        query = """
            SELECT id, persona, guild_id, channel_id, user_id, user_name,
                   user_text, bot_appraisal, dominant_emotion, emotion_scores_json,
                   affinity, trust, affection, hatred, created_at
            FROM user_relationship_logs
            WHERE persona = ? AND user_id = ?
            ORDER BY created_at DESC, id DESC
            LIMIT ?
        """
        async with self._cursor() as cur:
            await cur.execute(query, (persona_val, int(user_id), max(1, int(limit))))
            rows = await fetch_all_dicts(cur)
            return rows

    async def trim_old_user_relationship_logs(
        self,
        *,
        persona: str,
        user_id: int,
        keep_count: int = 50,
    ) -> int:
        """ユーザーごとの古いログを削除し、指定件数以内に保つ。"""
        if keep_count <= 0:
            return 0
        persona_val = str(persona or "default").strip()
        async with self._cursor(commit=True) as cur:
            await cur.execute(
                """
                DELETE FROM user_relationship_logs
                WHERE persona = ? AND user_id = ?
                  AND id NOT IN (
                      SELECT id FROM user_relationship_logs
                      WHERE persona = ? AND user_id = ?
                      ORDER BY created_at DESC, id DESC
                      LIMIT ?
                  )
                """,
                (persona_val, int(user_id), persona_val, int(user_id), int(keep_count)),
            )
            return int(cur.rowcount or 0)
