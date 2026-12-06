"""宣言的ハーネス・オーバーレイ基盤（Harness² Editable Surface）。

常時プロンプト（Always-on）の予算を圧迫せずに、ガードレール・ツール指針・
オンデマンドスキル・宣言的フック・意味検査補助ヒントの 5 要素をデータとして定義し、
静的検証・スキル照合・フック評価・差分抽出を決定的に行うための純粋モジュール。

【契約（Contract）】
1. **同期・純粋関数（Synchronous & Pure）**:
   - 外部 I/O、DB 接続、LLM 呼び出し、非同期処理、任意コード実行を一切含めない。
2. **Fail-Open**:
   - 宣言的フックの評価および `make_declarative_hook_func` が返すフック関数は、
     不正な正規表現やオーバーレイ取得失敗・実行時例外を必ず握りつぶし、`WARNING` ログを
     出力した上で送信処理を継続する。
3. **人格非依存（Persona-Agnostic）**:
   - 特定キャラクター名・口癖・固有表現をハードコードしない。
"""
from __future__ import annotations

from dataclasses import dataclass
import logging
import re
from typing import Any, Callable, Mapping, Sequence

from harness.agent.hooks import (
    POST_PRE_SEND,
    REPLY_PRE_SEND,
    HookContext,
    HookFunc,
    HookVerdict,
)

logger = logging.getLogger(__name__)

# ============================================================================
# スキーマ・上限制約定数
# ============================================================================
SCHEMA_VERSION = 1
MAX_GUARDRAILS_CHARS = 400
MAX_TOOL_GUIDANCE_CHARS = 300
MAX_SKILLS_COUNT = 12
MAX_SKILL_INSTRUCTION_CHARS = 240
MAX_HOOKS_COUNT = 10
MAX_HOOK_PATTERN_CHARS = 120
MAX_INSPECTOR_HINTS_COUNT = 5
MAX_INSPECTOR_HINTS_CHARS = 300

VALID_HOOK_POINTS: frozenset[str] = frozenset({REPLY_PRE_SEND, POST_PRE_SEND})
VALID_HOOK_ACTIONS: frozenset[str] = frozenset({"flag", "rewrite", "block"})

_SKILL_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_\-]{0,47}$")
_FORBIDDEN_INJECTION_RE = re.compile(
    r"(?:ignore\s+previous\s+instructions|system\s*prompt|前の指示を無視|設定を忘れ|\{\{|\{%)",
    re.IGNORECASE,
)
_NESTED_QUANTIFIER_RE = re.compile(r"\([^)]*[+*][^)]*\)[+*{]")


# ============================================================================
# データモデル
# ============================================================================
@dataclass(frozen=True)
class OverlaySkill:
    id: str
    name: str
    triggers: tuple[str, ...]
    scopes: tuple[str, ...]
    instruction: str


@dataclass(frozen=True)
class DeclarativeHookRule:
    id: str
    point: str
    pattern: str
    action: str = "flag"
    replacement: str = ""
    reason: str = ""


@dataclass(frozen=True)
class HarnessOverlay:
    schema_version: int = SCHEMA_VERSION
    guardrails: tuple[str, ...] = ()
    tool_guidance: tuple[str, ...] = ()
    skills: tuple[OverlaySkill, ...] = ()
    declarative_hooks: tuple[DeclarativeHookRule, ...] = ()
    inspector_hints: tuple[str, ...] = ()


@dataclass(frozen=True)
class OverlayValidationResult:
    valid: bool
    errors: tuple[str, ...] = ()
    always_on_chars: int = 0


@dataclass(frozen=True)
class OverlayDiffSummary:
    changed_components: tuple[str, ...]
    added_skills: tuple[str, ...]
    removed_skills: tuple[str, ...]
    modified_skills: tuple[str, ...]
    added_hooks: tuple[str, ...]
    removed_hooks: tuple[str, ...]
    modified_hooks: tuple[str, ...]
    is_empty: bool


# ============================================================================
# 生成・シリアライズ・正規化
# ============================================================================
def empty_overlay() -> HarnessOverlay:
    """空の標準ハーネス・オーバーレイを返す。"""
    return HarnessOverlay()


def _normalize_str(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    return ""


def _normalize_raw_str(value: Any) -> str:
    if isinstance(value, str):
        return value
    return ""


def _normalize_str_tuple(raw: Any) -> tuple[str, ...]:
    if isinstance(raw, (str, bytes, bytearray)) or not isinstance(raw, Sequence):
        return ()
    result: list[str] = []
    for item in raw:
        if isinstance(item, str):
            cleaned = item.strip()
            if cleaned:
                result.append(cleaned)
    return tuple(result)


def _normalize_schema_version(data: Mapping[str, Any]) -> int:
    if "schema_version" not in data:
        return SCHEMA_VERSION
    raw = data.get("schema_version")
    if isinstance(raw, bool) or raw is None:
        return SCHEMA_VERSION
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str):
        stripped = raw.strip()
        if stripped and (stripped.isdigit() or (stripped.startswith("-") and stripped[1:].isdigit())):
            return int(stripped)
    return SCHEMA_VERSION


def overlay_from_dict(data: Any) -> HarnessOverlay:
    """任意の辞書データから安全に正規化した HarnessOverlay を構築する。"""
    if isinstance(data, HarnessOverlay):
        return data
    if not isinstance(data, Mapping):
        return empty_overlay()

    schema_version = _normalize_schema_version(data)
    guardrails = _normalize_str_tuple(data.get("guardrails"))
    tool_guidance = _normalize_str_tuple(data.get("tool_guidance"))
    inspector_hints = _normalize_str_tuple(data.get("inspector_hints"))

    skills_list: list[OverlaySkill] = []
    raw_skills = data.get("skills")
    if not isinstance(raw_skills, (str, bytes, bytearray)) and isinstance(raw_skills, Sequence):
        for entry in raw_skills:
            if isinstance(entry, OverlaySkill):
                skills_list.append(entry)
            elif isinstance(entry, Mapping):
                skills_list.append(
                    OverlaySkill(
                        id=_normalize_str(entry.get("id")),
                        name=_normalize_str(entry.get("name")),
                        triggers=_normalize_str_tuple(entry.get("triggers")),
                        scopes=_normalize_str_tuple(entry.get("scopes")),
                        instruction=_normalize_str(entry.get("instruction")),
                    )
                )

    hooks_list: list[DeclarativeHookRule] = []
    raw_hooks = data.get("declarative_hooks")
    if not isinstance(raw_hooks, (str, bytes, bytearray)) and isinstance(raw_hooks, Sequence):
        for entry in raw_hooks:
            if isinstance(entry, DeclarativeHookRule):
                hooks_list.append(entry)
            elif isinstance(entry, Mapping):
                if "action" not in entry or entry.get("action") is None:
                    action = "flag"
                elif isinstance(entry.get("action"), str):
                    action = entry["action"].strip()
                else:
                    action = "flag"
                hooks_list.append(
                    DeclarativeHookRule(
                        id=_normalize_str(entry.get("id")),
                        point=_normalize_str(entry.get("point")),
                        pattern=_normalize_raw_str(entry.get("pattern")),
                        action=action,
                        replacement=_normalize_raw_str(entry.get("replacement")),
                        reason=_normalize_str(entry.get("reason")),
                    )
                )

    return HarnessOverlay(
        schema_version=schema_version,
        guardrails=guardrails,
        tool_guidance=tool_guidance,
        skills=tuple(skills_list),
        declarative_hooks=tuple(hooks_list),
        inspector_hints=inspector_hints,
    )


def overlay_to_dict(overlay: HarnessOverlay) -> dict[str, Any]:
    """HarnessOverlay を JSON 互換の辞書へ直列化する。"""
    return {
        "schema_version": int(overlay.schema_version),
        "guardrails": list(overlay.guardrails),
        "tool_guidance": list(overlay.tool_guidance),
        "skills": [
            {
                "id": skill.id,
                "name": skill.name,
                "triggers": list(skill.triggers),
                "scopes": list(skill.scopes),
                "instruction": skill.instruction,
            }
            for skill in overlay.skills
        ],
        "declarative_hooks": [
            {
                "id": rule.id,
                "point": rule.point,
                "pattern": rule.pattern,
                "action": rule.action,
                "replacement": rule.replacement,
                "reason": rule.reason,
            }
            for rule in overlay.declarative_hooks
        ],
        "inspector_hints": list(overlay.inspector_hints),
    }


# ============================================================================
# 静的バリデータ
# ============================================================================
def validate_overlay(
    overlay: HarnessOverlay,
    *,
    allow_block_hooks: bool = False,
) -> OverlayValidationResult:
    """オーバーレイの全制約を静的検証し、全エラーを集約して返す。"""
    errors: list[str] = []

    # 1. スキーマバージョン
    if overlay.schema_version != SCHEMA_VERSION:
        errors.append(
            f"schema_version must be {SCHEMA_VERSION}, got {overlay.schema_version}"
        )

    # 2. guardrails 上限
    guardrails_chars = sum(len(item) for item in overlay.guardrails)
    if guardrails_chars > MAX_GUARDRAILS_CHARS:
        errors.append(
            f"guardrails total chars {guardrails_chars} exceeds limit {MAX_GUARDRAILS_CHARS}"
        )

    # 3. tool_guidance 上限
    tool_guidance_chars = sum(len(item) for item in overlay.tool_guidance)
    if tool_guidance_chars > MAX_TOOL_GUIDANCE_CHARS:
        errors.append(
            f"tool_guidance total chars {tool_guidance_chars} exceeds limit {MAX_TOOL_GUIDANCE_CHARS}"
        )

    always_on_chars = guardrails_chars + tool_guidance_chars

    # 4. skills 検証
    if len(overlay.skills) > MAX_SKILLS_COUNT:
        errors.append(
            f"skills count {len(overlay.skills)} exceeds limit {MAX_SKILLS_COUNT}"
        )

    seen_skill_ids: set[str] = set()
    for idx, skill in enumerate(overlay.skills):
        if not _SKILL_ID_RE.match(skill.id):
            errors.append(f"skills[{idx}].id '{skill.id}' does not match allowed pattern")
        if skill.id in seen_skill_ids:
            errors.append(f"skills[{idx}].id '{skill.id}' is duplicated")
        else:
            seen_skill_ids.add(skill.id)

        if not skill.triggers or any(not trigger.strip() for trigger in skill.triggers):
            errors.append(f"skills[{idx}] ('{skill.id}') must have non-empty triggers")

        if not skill.scopes or any(not scope.strip() for scope in skill.scopes):
            errors.append(f"skills[{idx}] ('{skill.id}') must have non-empty scopes")

        if not skill.instruction.strip():
            errors.append(f"skills[{idx}] ('{skill.id}') instruction must not be empty")
        elif len(skill.instruction) > MAX_SKILL_INSTRUCTION_CHARS:
            errors.append(
                f"skills[{idx}] ('{skill.id}') instruction length {len(skill.instruction)} "
                f"exceeds limit {MAX_SKILL_INSTRUCTION_CHARS}"
            )

    # 5. declarative_hooks 検証
    if len(overlay.declarative_hooks) > MAX_HOOKS_COUNT:
        errors.append(
            f"declarative_hooks count {len(overlay.declarative_hooks)} exceeds limit {MAX_HOOKS_COUNT}"
        )

    seen_hook_ids: set[str] = set()
    for idx, rule in enumerate(overlay.declarative_hooks):
        if not rule.id.strip():
            errors.append(f"declarative_hooks[{idx}].id must not be empty")
        elif rule.id in seen_hook_ids:
            errors.append(f"declarative_hooks[{idx}].id '{rule.id}' is duplicated")
        else:
            seen_hook_ids.add(rule.id)

        if rule.point not in VALID_HOOK_POINTS:
            errors.append(
                f"declarative_hooks[{idx}] ('{rule.id}') has invalid point '{rule.point}'"
            )

        if rule.action not in VALID_HOOK_ACTIONS:
            errors.append(
                f"declarative_hooks[{idx}] ('{rule.id}') has invalid action '{rule.action}'"
            )
        elif rule.action == "block" and not allow_block_hooks:
            errors.append(
                f"declarative_hooks[{idx}] ('{rule.id}') uses forbidden action 'block'"
            )

        if not rule.pattern:
            errors.append(f"declarative_hooks[{idx}] ('{rule.id}') pattern must not be empty")
        else:
            if len(rule.pattern) > MAX_HOOK_PATTERN_CHARS:
                errors.append(
                    f"declarative_hooks[{idx}] ('{rule.id}') pattern length {len(rule.pattern)} "
                    f"exceeds limit {MAX_HOOK_PATTERN_CHARS}"
                )
            if _NESTED_QUANTIFIER_RE.search(rule.pattern):
                errors.append(
                    f"declarative_hooks[{idx}] ('{rule.id}') pattern contains unsafe nested quantifier"
                )
            try:
                re.compile(rule.pattern)
            except re.error as exc:
                errors.append(
                    f"declarative_hooks[{idx}] ('{rule.id}') has invalid regex pattern: {exc}"
                )

    # 6. inspector_hints 検証
    if len(overlay.inspector_hints) > MAX_INSPECTOR_HINTS_COUNT:
        errors.append(
            f"inspector_hints count {len(overlay.inspector_hints)} "
            f"exceeds limit {MAX_INSPECTOR_HINTS_COUNT}"
        )
    inspector_hints_chars = sum(len(item) for item in overlay.inspector_hints)
    if inspector_hints_chars > MAX_INSPECTOR_HINTS_CHARS:
        errors.append(
            f"inspector_hints total chars {inspector_hints_chars} "
            f"exceeds limit {MAX_INSPECTOR_HINTS_CHARS}"
        )

    # 7. プロンプトインジェクション・テンプレート構文検査
    for idx, text in enumerate(overlay.guardrails):
        if _FORBIDDEN_INJECTION_RE.search(text):
            errors.append(f"guardrails[{idx}] contains forbidden injection pattern")

    for idx, text in enumerate(overlay.tool_guidance):
        if _FORBIDDEN_INJECTION_RE.search(text):
            errors.append(f"tool_guidance[{idx}] contains forbidden injection pattern")

    for idx, skill in enumerate(overlay.skills):
        if _FORBIDDEN_INJECTION_RE.search(skill.instruction):
            errors.append(
                f"skills[{idx}] ('{skill.id}') instruction contains forbidden injection pattern"
            )
        if _FORBIDDEN_INJECTION_RE.search(skill.name):
            errors.append(
                f"skills[{idx}] ('{skill.id}') name contains forbidden injection pattern"
            )

    for idx, text in enumerate(overlay.inspector_hints):
        if _FORBIDDEN_INJECTION_RE.search(text):
            errors.append(f"inspector_hints[{idx}] contains forbidden injection pattern")

    return OverlayValidationResult(
        valid=len(errors) == 0,
        errors=tuple(errors),
        always_on_chars=always_on_chars,
    )


# ============================================================================
# 純粋スキルマッチャー
# ============================================================================
def match_overlay_skills(
    overlay: HarnessOverlay,
    *,
    scope: str,
    user_text: str,
    context_text: str = "",
    intent_tags: Sequence[str] = (),
    max_items: int = 3,
) -> list[OverlaySkill]:
    """スコープおよびトリガー一致に基づき、該当スキルをヒット数降順→定義順で返す。"""
    if max_items <= 0 or not scope or not overlay.skills:
        return []

    user_lower = (user_text or "").lower()
    context_lower = (context_text or "").lower()
    tag_set = {tag for tag in intent_tags if isinstance(tag, str) and tag}

    scored: list[tuple[int, int, OverlaySkill]] = []
    for idx, skill in enumerate(overlay.skills):
        if scope not in skill.scopes:
            continue

        hits = 0
        seen_triggers: set[str] = set()
        for raw_trigger in skill.triggers:
            trigger = raw_trigger.strip()
            if not trigger or trigger in seen_triggers:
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
            scored.append((hits, idx, skill))

    scored.sort(key=lambda item: (-item[0], item[1]))
    return [skill for _, _, skill in scored[:max_items]]


# ============================================================================
# 宣言的フック評価・アダプタ
# ============================================================================
def _evaluate_declarative_hooks_detailed(
    overlay: HarnessOverlay,
    *,
    point: str,
    text: str,
    allow_block: bool = False,
) -> tuple[str, list[str], list[str], bool, str]:
    current_text = text
    matched_rule_ids: list[str] = []
    flagged_rule_ids: list[str] = []
    blocked = False
    block_reason = ""

    for rule in overlay.declarative_hooks:
        if rule.point != point:
            continue
        if not rule.pattern:
            continue
        if len(rule.pattern) > MAX_HOOK_PATTERN_CHARS or _NESTED_QUANTIFIER_RE.search(rule.pattern):
            logger.warning(
                "Skipping unsafe declarative hook '%s' at point '%s' (fail-open)",
                rule.id,
                point,
            )
            continue

        try:
            compiled = re.compile(rule.pattern)
            if compiled.search(current_text) is None:
                continue
        except Exception as exc:
            logger.warning(
                "Declarative hook '%s' at point '%s' failed regex evaluation (fail-open): %s",
                rule.id,
                point,
                exc,
            )
            continue

        effective_action = rule.action
        if effective_action == "block" and not allow_block:
            effective_action = "flag"

        if effective_action not in VALID_HOOK_ACTIONS:
            logger.warning(
                "Declarative hook '%s' at point '%s' has unknown action '%s' (fail-open)",
                rule.id,
                point,
                rule.action,
            )
            continue

        if effective_action == "flag":
            matched_rule_ids.append(rule.id)
            flagged_rule_ids.append(rule.id)
            continue

        if effective_action == "rewrite":
            try:
                rewritten = compiled.sub(rule.replacement, current_text)
            except Exception as exc:
                logger.warning(
                    "Declarative hook '%s' at point '%s' failed rewrite (fail-open): %s",
                    rule.id,
                    point,
                    exc,
                )
                continue
            current_text = rewritten
            matched_rule_ids.append(rule.id)
            continue

        if effective_action == "block":
            matched_rule_ids.append(rule.id)
            blocked = True
            block_reason = rule.reason or f"blocked by declarative hook '{rule.id}'"
            break

    return current_text, matched_rule_ids, flagged_rule_ids, blocked, block_reason


def evaluate_declarative_hooks(
    overlay: HarnessOverlay,
    *,
    point: str,
    text: str,
    allow_block: bool = False,
) -> tuple[str, list[str], bool, str]:
    """該当接点の宣言的フックを順次適用し、(new_text, matched_rule_ids, blocked, block_reason) を返す。"""
    new_text, matched_ids, _flagged_ids, blocked, block_reason = (
        _evaluate_declarative_hooks_detailed(
            overlay,
            point=point,
            text=text,
            allow_block=allow_block,
        )
    )
    return new_text, matched_ids, blocked, block_reason


def make_declarative_hook_func(
    get_overlay_fn: Callable[[], HarnessOverlay | Mapping[str, Any] | None],
    *,
    allow_block: bool = False,
) -> HookFunc:
    """hooks.register_hook へそのまま登録できる同期・純粋・fail-open の HookFunc を生成する。"""

    def _declarative_hook(context: HookContext) -> HookVerdict:
        try:
            raw_overlay = get_overlay_fn()
        except Exception as exc:
            logger.warning(
                "Overlay provider failed at hook point '%s' (fail-open): %s",
                context.point,
                exc,
            )
            return HookVerdict(action="allow")

        if raw_overlay is None:
            return HookVerdict(action="allow")

        if isinstance(raw_overlay, HarnessOverlay):
            overlay = raw_overlay
        elif isinstance(raw_overlay, Mapping):
            overlay = overlay_from_dict(raw_overlay)
        else:
            logger.warning(
                "Overlay provider returned unsupported type %s at hook point '%s' (fail-open)",
                type(raw_overlay).__name__,
                context.point,
            )
            return HookVerdict(action="allow")

        try:
            new_text, matched_ids, flagged_ids, blocked, block_reason = (
                _evaluate_declarative_hooks_detailed(
                    overlay,
                    point=context.point,
                    text=context.text,
                    allow_block=allow_block,
                )
            )
        except Exception as exc:
            logger.warning(
                "Declarative hook evaluation failed at point '%s' (fail-open): %s",
                context.point,
                exc,
            )
            return HookVerdict(action="allow")

        if flagged_ids:
            flags_bucket = context.metadata.setdefault("overlay_hook_flags", [])
            if isinstance(flags_bucket, list):
                flags_bucket.extend(flagged_ids)

        if blocked:
            return HookVerdict(action="block", reason=block_reason)

        if new_text != context.text:
            return HookVerdict(
                action="rewrite",
                text=new_text,
                reason=",".join(matched_ids),
            )

        return HookVerdict(action="allow")

    return _declarative_hook


# ============================================================================
# 差分サマリー抽出
# ============================================================================
def diff_overlays(
    before: HarnessOverlay,
    after: HarnessOverlay,
) -> OverlayDiffSummary:
    """2 つのオーバーレイ間の差分を決定的に要約する。"""
    changed: list[str] = []
    if before.guardrails != after.guardrails:
        changed.append("guardrails")
    if before.tool_guidance != after.tool_guidance:
        changed.append("tool_guidance")
    if before.skills != after.skills:
        changed.append("skills")
    if before.declarative_hooks != after.declarative_hooks:
        changed.append("declarative_hooks")
    if before.inspector_hints != after.inspector_hints:
        changed.append("inspector_hints")

    before_skills = {skill.id: skill for skill in before.skills}
    after_skills = {skill.id: skill for skill in after.skills}
    before_skill_ids = set(before_skills)
    after_skill_ids = set(after_skills)

    added_skills = tuple(sorted(after_skill_ids - before_skill_ids))
    removed_skills = tuple(sorted(before_skill_ids - after_skill_ids))
    modified_skills = tuple(
        sorted(
            skill_id
            for skill_id in (before_skill_ids & after_skill_ids)
            if before_skills[skill_id] != after_skills[skill_id]
        )
    )

    before_hooks = {rule.id: rule for rule in before.declarative_hooks}
    after_hooks = {rule.id: rule for rule in after.declarative_hooks}
    before_hook_ids = set(before_hooks)
    after_hook_ids = set(after_hooks)

    added_hooks = tuple(sorted(after_hook_ids - before_hook_ids))
    removed_hooks = tuple(sorted(before_hook_ids - after_hook_ids))
    modified_hooks = tuple(
        sorted(
            hook_id
            for hook_id in (before_hook_ids & after_hook_ids)
            if before_hooks[hook_id] != after_hooks[hook_id]
        )
    )

    changed_components = tuple(changed)
    return OverlayDiffSummary(
        changed_components=changed_components,
        added_skills=added_skills,
        removed_skills=removed_skills,
        modified_skills=modified_skills,
        added_hooks=added_hooks,
        removed_hooks=removed_hooks,
        modified_hooks=modified_hooks,
        is_empty=len(changed_components) == 0,
    )


__all__ = [
    "SCHEMA_VERSION",
    "MAX_GUARDRAILS_CHARS",
    "MAX_TOOL_GUIDANCE_CHARS",
    "MAX_SKILLS_COUNT",
    "MAX_SKILL_INSTRUCTION_CHARS",
    "MAX_HOOKS_COUNT",
    "MAX_HOOK_PATTERN_CHARS",
    "MAX_INSPECTOR_HINTS_COUNT",
    "MAX_INSPECTOR_HINTS_CHARS",
    "VALID_HOOK_POINTS",
    "VALID_HOOK_ACTIONS",
    "OverlaySkill",
    "DeclarativeHookRule",
    "HarnessOverlay",
    "OverlayValidationResult",
    "OverlayDiffSummary",
    "empty_overlay",
    "overlay_from_dict",
    "overlay_to_dict",
    "validate_overlay",
    "match_overlay_skills",
    "evaluate_declarative_hooks",
    "make_declarative_hook_func",
    "diff_overlays",
]
