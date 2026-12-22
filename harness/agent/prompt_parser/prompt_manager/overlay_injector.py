"""Harness² 宣言的オーバーレイの TTL キャッシュ取得・プロンプト注入ブロック生成モジュール。

アクティブなハーネスオーバーレイ（guardrails / tool_guidance / skills / inspector_hints）を
メモリストアから TTL キャッシュ付きで取得し、現在ターンの発言・文脈・意図に応じて
On-demand Skill を選択・整形する。

すべての取得・整形は fail-open で動作し、LLM 呼び出しを行わない。
`harness.agent.overlay` が未配置・import 不可な環境でも内蔵フォールバックマッチャーで完結する。
"""
from __future__ import annotations

import inspect
import json
import logging
import time
from collections.abc import Mapping, Sequence
from typing import Any

from ollama_bot.common.config_helpers import cfg_bool, cfg_int
from .injection_registry import PromptInjectionRegistry

log = logging.getLogger("harness.agent.prompt_manager.overlay_injector")

DEFAULT_HARNESS_OVERLAY_ENABLED = True
DEFAULT_HARNESS_OVERLAY_CACHE_TTL_SEC = 60
DEFAULT_HARNESS_OVERLAY_MAX_PROMPT_CHARS = 700
DEFAULT_OVERLAY_MAX_SKILLS = 3

GUARDRAILS_BLOCK_HEADER = "【ハーネス補助方針】"
SKILLS_BLOCK_HEADER = "【状況別スキル】"
TOOL_GUIDANCE_BLOCK_HEADER = "【調査・ツール運用方針】"

# persona -> (fetched_ts, version, overlay_dict)
_OVERLAY_CACHE: dict[str, tuple[float, int, dict[str, Any]]] = {}


def is_harness_overlay_enabled() -> bool:
    """Harness² オーバーレイ注入の全体有効フラグ（HARNESS_OVERLAY_ENABLED）を返す。"""
    try:
        return bool(cfg_bool("HARNESS_OVERLAY_ENABLED", DEFAULT_HARNESS_OVERLAY_ENABLED))
    except Exception:
        return DEFAULT_HARNESS_OVERLAY_ENABLED


def _resolve_cache_ttl_sec() -> int:
    try:
        return max(int(cfg_int("HARNESS_OVERLAY_CACHE_TTL_SEC", DEFAULT_HARNESS_OVERLAY_CACHE_TTL_SEC)), 0)
    except Exception:
        return DEFAULT_HARNESS_OVERLAY_CACHE_TTL_SEC


def _resolve_max_prompt_chars(max_chars: int | None) -> int:
    if max_chars is not None:
        try:
            return int(max_chars)
        except (TypeError, ValueError):
            return DEFAULT_HARNESS_OVERLAY_MAX_PROMPT_CHARS
    try:
        return int(cfg_int("HARNESS_OVERLAY_MAX_PROMPT_CHARS", DEFAULT_HARNESS_OVERLAY_MAX_PROMPT_CHARS))
    except Exception:
        return DEFAULT_HARNESS_OVERLAY_MAX_PROMPT_CHARS


def _normalize_persona_key(persona: str) -> str:
    return str(persona or "").strip() or "default"


def _normalize_line_text(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    return " ".join(raw.split())


def _extract_clean_str_list(raw: Any) -> list[str]:
    if isinstance(raw, (str, bytes, bytearray)) or not isinstance(raw, Sequence):
        return []
    items: list[str] = []
    for entry in raw:
        cleaned = _normalize_line_text(entry)
        if cleaned:
            items.append(cleaned)
    return items


def _coerce_overlay_mapping(raw_overlay: Any) -> dict[str, Any] | None:
    if isinstance(raw_overlay, Mapping):
        return dict(raw_overlay)
    if isinstance(raw_overlay, str):
        stripped = raw_overlay.strip()
        if not stripped:
            return None
        try:
            parsed = json.loads(stripped)
        except (TypeError, ValueError):
            return None
        return dict(parsed) if isinstance(parsed, Mapping) else None
    try:
        from harness.agent.overlay import HarnessOverlay, overlay_to_dict

        if isinstance(raw_overlay, HarnessOverlay):
            return overlay_to_dict(raw_overlay)
    except Exception:
        pass
    return None


def clear_overlay_cache(persona: str | None = None) -> None:
    """モジュールレベルのオーバーレイ TTL キャッシュをクリアする。"""
    if persona is None:
        _OVERLAY_CACHE.clear()
        return
    _OVERLAY_CACHE.pop(_normalize_persona_key(persona), None)


def get_cached_overlay_snapshot(persona: str) -> tuple[int, dict[str, Any]] | None:
    """キャッシュ済みの現在オーバーレイを同期・低コストで参照する（fail-open）。"""
    if not is_harness_overlay_enabled():
        return None
    try:
        entry = _OVERLAY_CACHE.get(_normalize_persona_key(persona))
        if entry is None:
            return None
        _fetched_ts, version, overlay_dict = entry
        return (version, dict(overlay_dict))
    except Exception as exc:
        log.debug("[overlay-injector] Failed to read cached overlay snapshot: %r", exc)
        return None


async def fetch_active_overlay(
    memory_store: Any,
    *,
    persona: str,
    now_ts: float | None = None,
) -> tuple[int, dict[str, Any]] | None:
    """アクティブなハーネスオーバーレイを TTL キャッシュ付きで取得する（fail-open）。"""
    if not is_harness_overlay_enabled() or memory_store is None:
        return None
    try:
        fetch_fn = getattr(memory_store, "get_active_harness_overlay", None)
        if not callable(fetch_fn):
            return None

        persona_key = _normalize_persona_key(persona)
        current_ts = float(time.time() if now_ts is None else now_ts)
        ttl_sec = _resolve_cache_ttl_sec()

        cached = _OVERLAY_CACHE.get(persona_key)
        if cached is not None and ttl_sec > 0:
            fetched_ts, cached_version, cached_overlay = cached
            if 0.0 <= (current_ts - fetched_ts) < float(ttl_sec):
                return (cached_version, dict(cached_overlay))

        raw = fetch_fn(persona=persona_key)
        if inspect.isawaitable(raw):
            raw = await raw

        if raw is None:
            _OVERLAY_CACHE.pop(persona_key, None)
            return None
        if not isinstance(raw, Mapping):
            return None

        raw_version = raw.get("version")
        if isinstance(raw_version, bool) or raw_version is None:
            return None
        try:
            version = int(raw_version)
        except (TypeError, ValueError):
            return None

        overlay_dict = _coerce_overlay_mapping(raw.get("overlay"))
        if overlay_dict is None:
            return None

        _OVERLAY_CACHE[persona_key] = (current_ts, version, dict(overlay_dict))
        return (version, dict(overlay_dict))
    except Exception as exc:
        log.debug("[overlay-injector] Failed to fetch active harness overlay: %r", exc)
        return None


def _empty_rendered_blocks() -> dict[str, Any]:
    return {
        "guardrails_block": "",
        "skills_block": "",
        "tool_guidance_block": "",
        "inspector_hints_block": "",
        "combined_reply_block": "",
        "fired_skill_ids": [],
    }


def _match_skills_fallback(
    overlay_dict: Mapping[str, Any],
    *,
    scope: str,
    user_text: str,
    context_text: str = "",
    intent_tags: Sequence[str] = (),
    max_items: int = DEFAULT_OVERLAY_MAX_SKILLS,
) -> list[dict[str, str]]:
    """harness.agent.overlay 未導入時の内蔵フォールバック・スキルマッチャー。"""
    raw_skills = overlay_dict.get("skills")
    if (
        max_items <= 0
        or not scope
        or isinstance(raw_skills, (str, bytes, bytearray))
        or not isinstance(raw_skills, Sequence)
    ):
        return []

    user_lower = str(user_text or "").lower()
    context_lower = str(context_text or "").lower()
    tag_set = {tag for tag in intent_tags if isinstance(tag, str) and tag}

    scored: list[tuple[int, int, dict[str, str]]] = []
    for idx, entry in enumerate(raw_skills):
        if not isinstance(entry, Mapping):
            continue
        scopes = _extract_clean_str_list(entry.get("scopes"))
        if scope not in scopes:
            continue
        instruction = _normalize_line_text(entry.get("instruction"))
        if not instruction:
            continue
        triggers = _extract_clean_str_list(entry.get("triggers"))
        if not triggers:
            continue

        hits = 0
        seen_triggers: set[str] = set()
        for trigger in triggers:
            if trigger in seen_triggers:
                continue
            seen_triggers.add(trigger)
            trigger_lower = trigger.lower()
            if (
                trigger_lower in user_lower
                or trigger_lower in context_lower
                or trigger in tag_set
            ):
                hits += 1

        if hits > 0:
            skill_id = _normalize_line_text(entry.get("id"))
            skill_name = _normalize_line_text(entry.get("name")) or skill_id or "スキル"
            scored.append(
                (
                    hits,
                    idx,
                    {
                        "id": skill_id,
                        "name": skill_name,
                        "instruction": instruction,
                    },
                )
            )

    scored.sort(key=lambda item: (-item[0], item[1]))
    return [item[2] for item in scored[:max_items]]


def _select_matching_skills(
    overlay_dict: Mapping[str, Any],
    *,
    scope: str,
    user_text: str,
    context_text: str = "",
    intent_tags: Sequence[str] = (),
    max_items: int = DEFAULT_OVERLAY_MAX_SKILLS,
) -> list[dict[str, str]]:
    """harness.agent.overlay.match_overlay_skills を優先使用し、失敗時は内蔵マッチャーへフォールバックする。"""
    try:
        from harness.agent.overlay import match_overlay_skills, overlay_from_dict
    except Exception:
        return _match_skills_fallback(
            overlay_dict,
            scope=scope,
            user_text=user_text,
            context_text=context_text,
            intent_tags=intent_tags,
            max_items=max_items,
        )

    try:
        overlay_obj = overlay_from_dict(overlay_dict)
        matched = match_overlay_skills(
            overlay_obj,
            scope=scope,
            user_text=user_text,
            context_text=context_text,
            intent_tags=intent_tags,
            max_items=max_items,
        )
        selected: list[dict[str, str]] = []
        for skill in matched:
            instruction = _normalize_line_text(getattr(skill, "instruction", ""))
            if not instruction:
                continue
            skill_id = _normalize_line_text(getattr(skill, "id", ""))
            skill_name = _normalize_line_text(getattr(skill, "name", "")) or skill_id or "スキル"
            selected.append(
                {
                    "id": skill_id,
                    "name": skill_name,
                    "instruction": instruction,
                }
            )
        return selected
    except Exception as exc:
        log.debug("[overlay-injector] harness.agent.overlay matcher failed, using fallback: %r", exc)
        return _match_skills_fallback(
            overlay_dict,
            scope=scope,
            user_text=user_text,
            context_text=context_text,
            intent_tags=intent_tags,
            max_items=max_items,
        )


def render_overlay_prompt_blocks(
    overlay_dict: Mapping[str, Any] | None,
    *,
    scope: str,
    user_text: str,
    context_text: str = "",
    intent_tags: Sequence[str] = (),
    max_chars: int | None = None,
    injection_registry: PromptInjectionRegistry | None = None,
    role: str = "user",
    source: str = "overlay_injector",
    register_keys: Sequence[str] = ("guardrails", "skills"),
) -> dict[str, Any]:
    """オーバーレイ辞書から各プロンプト注入ブロックと発火スキル ID 一覧を決定的に組み立てる（fail-open）。"""
    try:
        coerced = _coerce_overlay_mapping(overlay_dict)
        if not coerced:
            return _empty_rendered_blocks()

        target_scope = str(scope or "").strip()
        resolved_max_chars = _resolve_max_prompt_chars(max_chars)

        guardrails_items = _extract_clean_str_list(coerced.get("guardrails"))
        tool_guidance_items = _extract_clean_str_list(coerced.get("tool_guidance"))
        inspector_hints_items = _extract_clean_str_list(coerced.get("inspector_hints"))

        tool_guidance_block = (
            "\n".join([TOOL_GUIDANCE_BLOCK_HEADER, *(f"・{item}" for item in tool_guidance_items)])
            if tool_guidance_items
            else ""
        )
        inspector_hints_block = (
            "\n".join(f"・{item}" for item in inspector_hints_items)
            if inspector_hints_items
            else ""
        )

        if resolved_max_chars <= 0:
            return {
                "guardrails_block": "",
                "skills_block": "",
                "tool_guidance_block": tool_guidance_block,
                "inspector_hints_block": inspector_hints_block,
                "combined_reply_block": "",
                "fired_skill_ids": [],
            }

        # 1. guardrails ブロックを行単位で予算内へ収める（途中切断しない）
        selected_guardrail_lines: list[str] = []
        for item in guardrails_items:
            line = f"・{item}"
            candidate = "\n".join([GUARDRAILS_BLOCK_HEADER, *selected_guardrail_lines, line])
            if len(candidate) <= resolved_max_chars:
                selected_guardrail_lines.append(line)

        guardrails_block = (
            "\n".join([GUARDRAILS_BLOCK_HEADER, *selected_guardrail_lines])
            if selected_guardrail_lines
            else ""
        )

        # 2. On-demand Skills をマッチし、残り予算へスキル行単位で追加する（超過時は丸ごとドロップ）
        matched_skills = _select_matching_skills(
            coerced,
            scope=target_scope,
            user_text=user_text,
            context_text=context_text,
            intent_tags=intent_tags,
            max_items=DEFAULT_OVERLAY_MAX_SKILLS,
        )

        selected_skill_lines: list[str] = []
        fired_skill_ids: list[str] = []
        prefix = f"{guardrails_block}\n\n" if guardrails_block else ""
        for skill in matched_skills:
            skill_line = f"・[{skill['name']}] {skill['instruction']}"
            candidate_skills_block = "\n".join([SKILLS_BLOCK_HEADER, *selected_skill_lines, skill_line])
            candidate_combined = f"{prefix}{candidate_skills_block}"
            if len(candidate_combined) <= resolved_max_chars:
                selected_skill_lines.append(skill_line)
                if skill["id"]:
                    fired_skill_ids.append(skill["id"])

        skills_block = (
            "\n".join([SKILLS_BLOCK_HEADER, *selected_skill_lines])
            if selected_skill_lines
            else ""
        )

        if injection_registry is not None:
            active_keys = set(register_keys or ())
            if "guardrails" in active_keys and guardrails_block:
                if (
                    injection_registry.inject(
                        guardrails_block,
                        role=role,
                        key="overlay.guardrails",
                        source=f"{source}.guardrails",
                    )
                    is None
                ):
                    guardrails_block = ""
            if "skills" in active_keys and skills_block:
                if (
                    injection_registry.inject(
                        skills_block,
                        role=role,
                        key="overlay.skills",
                        source=f"{source}.skills",
                    )
                    is None
                ):
                    skills_block = ""
                    fired_skill_ids = []
            if "tool_guidance" in active_keys and tool_guidance_block:
                if (
                    injection_registry.inject(
                        tool_guidance_block,
                        role=role,
                        key="overlay.tool_guidance",
                        source=f"{source}.tool_guidance",
                    )
                    is None
                ):
                    tool_guidance_block = ""
            if "inspector_hints" in active_keys and inspector_hints_block:
                if (
                    injection_registry.inject(
                        inspector_hints_block,
                        role=role,
                        key="overlay.inspector_hints",
                        source=f"{source}.inspector_hints",
                    )
                    is None
                ):
                    inspector_hints_block = ""

        if guardrails_block and skills_block:
            combined_reply_block = f"{guardrails_block}\n\n{skills_block}"
        else:
            combined_reply_block = guardrails_block or skills_block

        return {
            "guardrails_block": guardrails_block,
            "skills_block": skills_block,
            "tool_guidance_block": tool_guidance_block,
            "inspector_hints_block": inspector_hints_block,
            "combined_reply_block": combined_reply_block,
            "fired_skill_ids": fired_skill_ids,
        }
    except Exception as exc:
        log.debug("[overlay-injector] Failed to render overlay prompt blocks: %r", exc)
        return _empty_rendered_blocks()


__all__ = [
    "DEFAULT_HARNESS_OVERLAY_ENABLED",
    "DEFAULT_HARNESS_OVERLAY_CACHE_TTL_SEC",
    "DEFAULT_HARNESS_OVERLAY_MAX_PROMPT_CHARS",
    "DEFAULT_OVERLAY_MAX_SKILLS",
    "GUARDRAILS_BLOCK_HEADER",
    "SKILLS_BLOCK_HEADER",
    "TOOL_GUIDANCE_BLOCK_HEADER",
    "is_harness_overlay_enabled",
    "clear_overlay_cache",
    "get_cached_overlay_snapshot",
    "fetch_active_overlay",
    "render_overlay_prompt_blocks",
]
