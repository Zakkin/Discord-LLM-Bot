"""振り返り教訓の共有読み取り・ブロック構築基盤（§162）。

§158 が全フロント共通行動台帳（bot_activities, kind="lesson"）へ保存した教訓を
対象 scope ごとに読み取り、Discord 返信プロンプト（§162）・ふたば投稿プロンプト（§163）・
Discord 意味検査（§164）へ共有インターフェースで提供する。
LLM 呼び出しは行わず、すべての取得・構築は fail-open で動作する。
"""
from __future__ import annotations

import inspect
import json
import logging
import re
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

from lib.date_utils import parse_iso_datetime
from ollama_bot.common.config_helpers import cfg, cfg_bool

log = logging.getLogger("harness.agent.prompt_manager.lessons")

LESSON_KIND = "lesson"
LESSON_STATUS_ACTIVE = "active"
LESSON_STATUS_RETIRED = "retired"
VALID_SCOPES: frozenset[str] = frozenset({"discord_reply", "hutaba_post"})
VALID_POLARITIES: frozenset[str] = frozenset({"avoid", "prefer"})

DEFAULT_LESSONS_INJECT_ENABLED = True
DEFAULT_LESSONS_INJECTION_RECORD_ENABLED = True
DEFAULT_LESSONS_INJECT_MAX_ITEMS = 5
DEFAULT_LESSONS_MAX_AGE_DAYS = 30
DEFAULT_LESSON_LIFECYCLE_MAX_AGE_DAYS = 90
DEFAULT_LESSONS_BLOCK_MAX_CHARS = 600

LESSONS_BLOCK_HEADER = "【最近の振り返りからの教訓】"
PREFIX_AVOID = "・避ける: "
PREFIX_PREFER = "・心がける: "

# ガード・config 側が確定仕様を持つ保護対象トピック（§232）
DEFAULT_TONE_MARKER_KEYWORDS: tuple[str, ...] = (
    "なんですよ",
    "んですよ",
    "ですよ",
    "ますよ",
    "ですね",
    "ますね",
    "んです",
    "ちゃい",
    "ちゃう",
    "ぴゃっ",
    "…！",
)

PROTECTED_LESSON_TOPICS: dict[str, tuple[str, ...]] = {
    "sentence_ending": (
        "語尾",
        "文末",
        "文末表現",
        "語尾表現",
        *DEFAULT_TONE_MARKER_KEYWORDS,
    ),
    "first_person": (
        "一人称",
        "自称",
    ),
    "tone": (
        "口調",
        "話し方",
        "しゃべり方",
        "喋り方",
        "語り口",
        "キャラ口調",
        "ペルソナ口調",
        "敬語",
        "丁寧語",
        "タメ口",
        "ため口",
        "常体",
        "である調",
    ),
}

# ペルソナの話し方仕様ではなく態度・内容の過誤を指す複合語（誤除外防止）
NON_PERSONA_TONE_COMPOUNDS: tuple[str, ...] = (
    "断定口調",
    "決めつけ口調",
    "説教口調",
    "講釈口調",
    "命令口調",
    "攻撃的な口調",
    "強い口調",
    "高圧的な口調",
    "上から目線の口調",
)

_CONFLICT_DIRECTIVE_RE = re.compile(
    r"(?:"
    r"避け(?:る|て|よう|た方|ること|るべき)?"
    r"|使わな(?:い|く)|使うな|用いな(?:い|く)|使用しな(?:い|く)"
    r"|控え(?:る|て|め)|抑え(?:る|て)|減ら(?:す|し|せ)"
    r"|やめ(?:る|て)|禁止|厳禁|不要"
    r"|出さな(?:い|く)|入れな(?:い|く)|付けな(?:い|く)|つけな(?:い|く)"
    r"|外(?:す|し|せ)|崩(?:す|し|せ)|変え(?:る|て)|切り替え(?:る|て)"
    r"|書かな(?:い|く)|言わな(?:い|く)|名乗らな(?:い|く)"
    r"|連発しな(?:い|く)|多用しな(?:い|く)|強調しな(?:い|く)"
    r"|なく(?:す|し|せ)|せず|しない(?:こと|ように|で)?"
    r")"
)

_STYLE_OVERRIDE_RE = re.compile(
    r"(?:"
    r"(?:常体|タメ口|ため口|である調)(?:で|に|へ)"
    r"|(?:敬語|丁寧語)(?:を|は)?(?:やめ|使わず|外し|避け)"
    r"|(?:一人称|自称)を[^\n。]{1,20}(?:に(?:する|して|統一|変更)|変え)"
    r"|(?:語尾|文末|口調)を(?:抑え|変え|外し|やめ|控え|なく)"
    r")"
)


def is_lessons_inject_enabled() -> bool:
    """教訓ブロック注入の全体有効フラグ（LESSONS_INJECT_ENABLED）を返す。"""
    try:
        return bool(cfg_bool("LESSONS_INJECT_ENABLED", DEFAULT_LESSONS_INJECT_ENABLED))
    except Exception:
        return DEFAULT_LESSONS_INJECT_ENABLED


def is_lessons_injection_record_enabled() -> bool:
    """教訓注入記録とライフサイクル年齢延長の有効フラグ（LESSONS_INJECTION_RECORD_ENABLED）を返す。"""
    try:
        return bool(cfg_bool("LESSONS_INJECTION_RECORD_ENABLED", DEFAULT_LESSONS_INJECTION_RECORD_ENABLED))
    except Exception:
        return DEFAULT_LESSONS_INJECTION_RECORD_ENABLED


def _configured_tone_markers() -> tuple[str, ...]:
    """config の PERSONA_TONE_MARKERS から 2 文字以上の語尾マーカーを fail-open で取得する。"""
    try:
        raw = cfg("PERSONA_TONE_MARKERS", ())
        if isinstance(raw, str):
            items = [part.strip() for part in raw.split(",")]
        elif isinstance(raw, Sequence):
            items = [str(part or "").strip() for part in raw]
        else:
            return ()
        return tuple(item for item in items if len(item) >= 2)
    except Exception:
        return ()


def is_tone_guard_active(*, scope: str | None = None) -> bool:
    """対象経路でペルソナ口調ガードが有効かどうかを返す（§232, fail-open）。"""
    try:
        target_scope = str(scope or "").strip().lower()
        if target_scope == "hutaba_post":
            return bool(
                cfg_bool(
                    "IMG2CHAN_PERSONA_TONE_CHECK_ENABLED",
                    cfg_bool("HUTABA_PERSONA_TONE_CHECK_ENABLED", True),
                )
            )
        if target_scope == "discord_reply":
            return bool(cfg_bool("DISCORD_PERSONA_TONE_CHECK_ENABLED", True))
        return bool(
            cfg_bool("DISCORD_PERSONA_TONE_CHECK_ENABLED", True)
            or cfg_bool("IMG2CHAN_PERSONA_TONE_CHECK_ENABLED", True)
            or str(cfg("OLLAMA_REPLY_STYLE_GUARD", "") or "").strip()
        )
    except Exception:
        return True


def detect_lesson_protected_topics(text: str) -> tuple[str, ...]:
    """教訓テキストが保護対象トピック（語尾・一人称・口調）に触れているか判定し、該当トピック名を返す。"""
    cleaned = _normalize_lesson_text(text)
    if not cleaned:
        return ()
    masked = cleaned
    for compound in NON_PERSONA_TONE_COMPOUNDS:
        if compound in masked:
            masked = masked.replace(compound, "")
    matched: list[str] = []
    extra_markers = _configured_tone_markers()
    for topic, keywords in PROTECTED_LESSON_TOPICS.items():
        candidates = (*keywords, *extra_markers) if topic == "sentence_ending" else keywords
        if any(kw and kw in masked for kw in candidates):
            matched.append(topic)
    return tuple(matched)


def lesson_conflicts_with_tone_guard(text: str, *, polarity: str = "avoid") -> bool:
    """教訓が確定仕様（口調・語尾・一人称ガード）と競合するかを決定的に判定する（§232）。

    保護対象トピックへの言及があり、かつ以下のいずれかを満たす場合のみ競合とみなす:
    1. 教訓本文に禁止・回避・抑制・変更の指示語、またはスタイル上書き表現が含まれる
    2. polarity が 'avoid'（プロンプト上で「・避ける: ...」として注入される）
    """
    cleaned = _normalize_lesson_text(text)
    if not cleaned:
        return False
    if not detect_lesson_protected_topics(cleaned):
        return False
    if _CONFLICT_DIRECTIVE_RE.search(cleaned) or _STYLE_OVERRIDE_RE.search(cleaned):
        return True
    return str(polarity or "").strip().lower() == "avoid"


def _resolve_max_items(max_items: int | None) -> int:
    raw = cfg("LESSONS_INJECT_MAX_ITEMS", DEFAULT_LESSONS_INJECT_MAX_ITEMS) if max_items is None else max_items
    try:
        return int(raw)
    except (TypeError, ValueError):
        return DEFAULT_LESSONS_INJECT_MAX_ITEMS


def _resolve_max_age_days(max_age_days: int | None) -> int:
    raw = cfg("LESSONS_MAX_AGE_DAYS", DEFAULT_LESSONS_MAX_AGE_DAYS) if max_age_days is None else max_age_days
    try:
        return max(int(raw), 0)
    except (TypeError, ValueError):
        return DEFAULT_LESSONS_MAX_AGE_DAYS


def _resolve_lifecycle_max_age_days(lifecycle_max_age_days: int | None = None) -> int:
    raw = (
        cfg("LESSON_LIFECYCLE_MAX_AGE_DAYS", DEFAULT_LESSON_LIFECYCLE_MAX_AGE_DAYS)
        if lifecycle_max_age_days is None
        else lifecycle_max_age_days
    )
    try:
        return max(int(raw), 0)
    except (TypeError, ValueError):
        return DEFAULT_LESSON_LIFECYCLE_MAX_AGE_DAYS


def _resolve_max_chars(max_chars: int | None) -> int:
    raw = cfg("LESSONS_BLOCK_MAX_CHARS", DEFAULT_LESSONS_BLOCK_MAX_CHARS) if max_chars is None else max_chars
    try:
        return int(raw)
    except (TypeError, ValueError):
        return DEFAULT_LESSONS_BLOCK_MAX_CHARS


def _resolve_now(now: datetime | str | None) -> datetime:
    if isinstance(now, datetime):
        return now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now
    if isinstance(now, str):
        parsed = parse_iso_datetime(now)
        if parsed is not None:
            return parsed
    return datetime.now(timezone.utc)


def _parse_detail_json(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, Mapping):
        return dict(raw)
    if not isinstance(raw, str):
        return None
    stripped = raw.strip()
    if not stripped:
        return None
    try:
        parsed = json.loads(stripped)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _normalize_lesson_text(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    return " ".join(raw.split())


def _extract_lesson_id(row: Mapping[str, Any]) -> str:
    raw_id = row.get("id")
    if raw_id is None or isinstance(raw_id, bool):
        return ""
    return str(raw_id).strip()


def _is_lesson_within_age(
    created_dt: datetime,
    detail: Mapping[str, Any],
    *,
    now: datetime,
    max_age_days: int,
    lifecycle_enabled: bool,
    lifecycle_max_age_days: int,
) -> bool:
    base_expiry = created_dt + timedelta(days=max_age_days)
    if not lifecycle_enabled:
        return base_expiry >= now
    effective_expiry = base_expiry
    last_outcome_dt = parse_iso_datetime(detail.get("last_outcome_at"))
    if last_outcome_dt is not None:
        outcome_expiry = last_outcome_dt + timedelta(days=max_age_days)
        if outcome_expiry > effective_expiry:
            effective_expiry = outcome_expiry
    lifecycle_cap = created_dt + timedelta(days=lifecycle_max_age_days)
    if effective_expiry > lifecycle_cap:
        effective_expiry = lifecycle_cap
    return effective_expiry >= now


async def fetch_active_lessons(
    memory_store: Any,
    *,
    persona: str,
    scope: str,
    max_items: int | None = None,
    max_age_days: int | None = None,
    now: datetime | str | None = None,
) -> list[dict[str, Any]]:
    """全フロント共通行動台帳から対象 scope の有効な教訓を新しい順に取得する（fail-open）。"""
    if not is_lessons_inject_enabled() or memory_store is None:
        return []
    search_fn = getattr(memory_store, "search_bot_activities", None)
    if not callable(search_fn):
        return []
    try:
        resolved_max_items = _resolve_max_items(max_items)
        target_scope = str(scope or "").strip()
        if resolved_max_items <= 0 or not target_scope:
            return []
        resolved_max_age_days = _resolve_max_age_days(max_age_days)
        lifecycle_enabled = is_lessons_injection_record_enabled()
        resolved_lifecycle_max_age_days = _resolve_lifecycle_max_age_days()
        search_window_days = resolved_lifecycle_max_age_days if lifecycle_enabled else resolved_max_age_days
        resolved_now = _resolve_now(now)
        search_cutoff = resolved_now - timedelta(days=search_window_days)
        since_iso = search_cutoff.replace(microsecond=0).isoformat()
        persona_str = str(persona or "").strip() or "default"
        fetch_limit = max(resolved_max_items * 5, 50)

        raw_rows = search_fn(
            persona=persona_str,
            kinds=[LESSON_KIND],
            since=since_iso,
            limit=fetch_limit,
        )
        if inspect.isawaitable(raw_rows):
            raw_rows = await raw_rows
        if not isinstance(raw_rows, (list, tuple)):
            return []

        candidates: list[tuple[float, int, dict[str, Any]]] = []
        for idx, row in enumerate(raw_rows):
            if not isinstance(row, Mapping):
                continue
            row_kind = str(row.get("kind") or "").strip().lower()
            if row_kind and row_kind != LESSON_KIND:
                continue
            row_persona = str(row.get("persona") or "").strip()
            if row_persona and row_persona != persona_str:
                continue
            detail = _parse_detail_json(row.get("detail"))
            if detail is None or str(detail.get("scope") or "").strip() != target_scope:
                continue
            status = str(detail.get("status") or LESSON_STATUS_ACTIVE).strip().lower() or LESSON_STATUS_ACTIVE
            if status == LESSON_STATUS_RETIRED:
                continue
            polarity = str(detail.get("polarity") or "").strip().lower()
            if polarity not in VALID_POLARITIES:
                continue
            text = _normalize_lesson_text(row.get("summary"))
            if not text:
                continue
            created_at_raw = str(row.get("created_at") or "").strip()
            dt = parse_iso_datetime(created_at_raw)
            if dt is None or not _is_lesson_within_age(
                dt,
                detail,
                now=resolved_now,
                max_age_days=resolved_max_age_days,
                lifecycle_enabled=lifecycle_enabled,
                lifecycle_max_age_days=resolved_lifecycle_max_age_days,
            ):
                continue
            lesson_id = _extract_lesson_id(row)
            candidates.append(
                (
                    -dt.timestamp(),
                    idx,
                    {"id": lesson_id, "text": text, "polarity": polarity, "created_at": created_at_raw},
                )
            )

        candidates.sort(key=lambda item: (item[0], item[1]))
        return [item[2] for item in candidates[:resolved_max_items]]
    except Exception as exc:
        log.debug("[lessons] Failed to fetch active lessons: %r", exc)
        return []


def build_lessons_block(
    lessons: Sequence[Mapping[str, Any]] | None,
    *,
    max_chars: int | None = None,
    header: str = LESSONS_BLOCK_HEADER,
    tone_guard_enabled: bool | None = None,
    scope: str | None = None,
) -> str:
    """教訓リストからプロンプト注入用ブロックを決定的に組み立てる純関数（fail-open）。"""
    try:
        if not lessons:
            return ""
        resolved_max_chars = _resolve_max_chars(max_chars)
        if resolved_max_chars <= 0:
            return ""
        guard_active = (
            is_tone_guard_active(scope=scope)
            if tone_guard_enabled is None
            else bool(tone_guard_enabled)
        )

        avoid_items: list[tuple[int, float, int, str]] = []
        prefer_items: list[tuple[int, float, int, str]] = []
        excluded_count = 0
        excluded_topics: set[str] = set()
        for idx, item in enumerate(lessons):
            if not isinstance(item, Mapping):
                continue
            polarity = str(item.get("polarity") or "").strip().lower()
            if polarity not in VALID_POLARITIES:
                continue
            text = _normalize_lesson_text(item.get("text"))
            if not text:
                continue
            if guard_active and lesson_conflicts_with_tone_guard(text, polarity=polarity):
                excluded_count += 1
                excluded_topics.update(detect_lesson_protected_topics(text))
                continue
            dt = parse_iso_datetime(item.get("created_at"))
            sort_key = (0, -dt.timestamp(), idx) if dt is not None else (1, 0.0, idx)
            if polarity == "avoid":
                avoid_items.append((*sort_key, f"{PREFIX_AVOID}{text}"))
            else:
                prefer_items.append((*sort_key, f"{PREFIX_PREFER}{text}"))

        if excluded_count > 0:
            log.debug(
                "[lessons] Filtered %d lesson(s) conflicting with tone guard (topics=%s)",
                excluded_count,
                ",".join(sorted(excluded_topics)),
            )

        avoid_items.sort(key=lambda x: (x[0], x[1], x[2]))
        prefer_items.sort(key=lambda x: (x[0], x[1], x[2]))
        ordered_lines = [x[3] for x in avoid_items] + [x[3] for x in prefer_items]
        if not ordered_lines:
            return ""

        clean_header = str(header or "").strip()
        selected_lines: list[str] = []
        current_len = len(clean_header) if clean_header else 0
        for line in ordered_lines:
            added = (1 + len(line)) if (selected_lines or clean_header) else len(line)
            if current_len + added <= resolved_max_chars:
                selected_lines.append(line)
                current_len += added

        if not selected_lines:
            return ""
        if clean_header:
            return "\n".join([clean_header, *selected_lines])
        return "\n".join(selected_lines)
    except Exception as exc:
        log.debug("[lessons] Failed to build lessons block: %r", exc)
        return ""
