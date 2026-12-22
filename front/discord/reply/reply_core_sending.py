"""OllamaChatReplyCoreMixinの返信送信・分割送信・絵文字相槌・直接返信判定を担当するMixin。"""
from __future__ import annotations

import asyncio
import contextlib
import difflib
import importlib
import inspect
import json
import logging
import random
import re
import sys
import time
import unicodedata
from typing import Any, Awaitable, Callable, Iterable, Sequence, TYPE_CHECKING

import discord

from lib.config_utils import cfg_persona_namespace
from ollama_bot.common.ollama_helpers import (
    extract_first_user_facing_reply,
    looks_like_abnormal_assistant_reply,
    sanitize_generated_reply,
)
from ollama_bot.ollama_chat_.ollama_chat_helpers import (
    channel_id,
    display_name,
    recent_context_items,
)
from front.discord.utils import author_id, content, message_created_at_ts
from front.discord.common.bot_identity import resolve_bot_identity
import front.discord.turn_budget as _turn_budget_mod
from front.discord.turn_budget import (
    format_turn_budget_breakdown,
    get_turn_budget_snapshot,
    record_turn_budget_call,
    record_turn_budget_skip,
    turn_budget_call_scope,
    turn_budget_exceeded,
    turn_budget_skips_recorded,
)
from front.discord.reply.candidate_compare import (
    CANDIDATE_COMPARE_SOURCE_REF,
    DEFAULT_CANDIDATE_COMPARE_ENABLED,
    DEFAULT_CANDIDATE_COMPARE_MAX_ELAPSED_SEC,
    DEFAULT_CANDIDATE_COUNT,
    CandidateEval,
    build_candidate_compare_detail,
    run_reply_candidate_compare,
)
from front.discord.reply.reply_denial_guard import (
    DEFAULT_DENIAL_REPLY_GUARD_ENABLED,
    DENIAL_GUARD_TARGET_PATHS,
    apply_denial_reply_guard,
)
from front.discord.reply.reply_content_guards import (
    build_content_guard_deliberation_note,
    collect_recent_human_texts_from_cache,
    contains_foreign_first_person,
    contains_simplified_chinese,
    find_foreign_first_person,
    find_simplified_chinese_char,
    is_verbatim_echo,
    resolve_allowed_first_persons,
)
from front.discord.reply import semantic_guard as _semantic_guard_mod
from front.discord.reply.semantic_guard import (
    SEMANTIC_INSPECTION_SCHEMA,
    assess_reply_risk,
    extract_recent_events_from_runtime,
    extract_semantic_violation_flags,
    inspect_reply_semantics,
    resolve_inspection_model,
)
from front.discord.reply.classifier import decide_reply_mode, is_stale_reply
from front.discord.reply.feedback_mining import record_bot_sent_message
from front.discord.reply.harness_runtime import capture_discord_replay_case, register_discord_overlay_hook
import harness.agent.prompt_parser as _prompt_parser_mod
from harness.agent.prompt_parser import looks_like_character_deviation
from harness.agent.prompt_parser.parser.reply_helpers import _format_reply
from front.discord.reply.reply_core_sending_parts.gate_helpers import (
    NEAR_DUPLICATE_PREVIOUS_RATIO_THRESHOLD,
    _ASSISTANT_ACTION_LINE_RE,
    _ATTACHED_IMAGE_ANALYSIS_RE,
    _BOT_REACTION_SUFFIX_RE,
    _CFG_UNSET_SENTINEL,
    _CONTEXT_TIME_PREFIX_RE,
    _DEFAULT_INSPECTION_LESSONS_CACHE_TTL_SEC,
    _DEFAULT_OVERLONG_MAX_SENTENCES,
    _DEFAULT_OVERLONG_MIN_CHARS,
    _DEFAULT_SEND_GATE_TEXT_FALLBACK,
    _HUMAN_OVERLAP_MIN_CHARS,
    _HUMAN_OVERLAP_THRESHOLD,
    _INSPECTION_LESSONS_CACHE,
    _LESSONS_INSPECTION_SCOPE,
    _LESSONS_MODULE_PATH,
    _RECENT_HUMAN_TEXTS_DEFAULT_LIMIT,
    _SYSTEM_MEMO_PREFIXES,
    _append_trigger_image_caption_line,
    _build_deviation_deliberation_note,
    _build_human_overlap_deliberation_note,
    _build_overlong_essay_deliberation_note,
    _build_semantic_deliberation_note,
    _call_build_lessons_block,
    _call_fetch_active_lessons,
    _check_budget_reply_unsendable,
    _check_overlong_essay_reply,
    _count_reply_sentences,
    _extract_cache_item_body_text,
    _extract_image_descriptions_from_analysis,
    _find_human_sentence_overlap,
    _find_recent_human_message_texts,
    _get_turn_elapsed_sec,
    _invoke_regenerate_fn,
    _is_assistant_or_system_cache_item,
    _is_turn_budget_skips_recorded,
    _log_send_gate,
    _normalize_sentence_for_repeat,
    _reply_shape_observer,
    _resolve_lessons_fns,
    _resolve_trigger_image_caption,
    _select_fallback_from_raw,
    _split_sentences_preserve_endings,
    clear_inspection_lessons_cache,
    find_repeated_reply_sentence,
)
from front.discord.reply.reply_core_sending_parts.sending_mixin import _ReplySendingPartsMixin
from front.discord.reply.reply_core_common import (
    _AIZUCHI_PATTERN,
    _OllamaChatReplyCoreBase,
    _split_reply_text,
    ReplyTargetDeletedError,
    call_ollama_json,
    cfg,
    cfg_bool,
    cfg_float,
    cfg_int,
    log,
)

_pick_character_deviation_fallback: Callable[..., Any] | None = None
try:
    import harness.agent.prompt_parser.parser.reply_guards as _reply_guards_mod
    _cand_picker = getattr(_reply_guards_mod, "_pick_character_deviation_fallback", None)
    if callable(_cand_picker):
        _pick_character_deviation_fallback = _cand_picker
except Exception:
    _pick_character_deviation_fallback = None
if _pick_character_deviation_fallback is None:
    _cand_picker_top = getattr(_prompt_parser_mod, "_pick_character_deviation_fallback", None)
    if callable(_cand_picker_top):
        _pick_character_deviation_fallback = _cand_picker_top

_ORIG_ASSESS_REPLY_RISK = assess_reply_risk
_ORIG_INSPECT_REPLY_SEMANTICS = inspect_reply_semantics
_ORIG_LOOKS_LIKE_CHARACTER_DEVIATION = looks_like_character_deviation
_ORIG_TURN_BUDGET_EXCEEDED = turn_budget_exceeded
_ORIG_RECORD_TURN_BUDGET_SKIP = record_turn_budget_skip
_ORIG_PICK_CHARACTER_DEVIATION_FALLBACK = _pick_character_deviation_fallback
_ORIG_CFG = cfg
_ORIG_CFG_BOOL = cfg_bool
_ORIG_CFG_FLOAT = cfg_float
_ORIG_CFG_INT = cfg_int


def _is_turn_budget_exceeded() -> bool:
    fn = (
        turn_budget_exceeded
        if turn_budget_exceeded is not _ORIG_TURN_BUDGET_EXCEEDED
        else getattr(_turn_budget_mod, "turn_budget_exceeded", turn_budget_exceeded)
    )
    return bool(fn())


def _record_budget_skip(step_name: str) -> None:
    fn = (
        record_turn_budget_skip
        if record_turn_budget_skip is not _ORIG_RECORD_TURN_BUDGET_SKIP
        else getattr(_turn_budget_mod, "record_turn_budget_skip", record_turn_budget_skip)
    )
    fn(step_name)


def _resolve_send_gate_text_fallback(owner: Any = None) -> str:
    """予算超過で原文も送信不能な場合のテキストフォールバック文面を取得する（§87）。

    取得順:
    1. §84 の _pick_character_deviation_fallback が利用可能なら 1 文を取得
    2. 無ければ config の OLLAMA_CHARACTER_DEVIATION_FALLBACK を参照
    3. 未設定時はハードコード既定文を使用（明示的に空の場合は空文字を返す）
    """
    # テスト等でモジュール変数の _pick_character_deviation_fallback が明示パッチされた場合を最優先
    if _pick_character_deviation_fallback is not _ORIG_PICK_CHARACTER_DEVIATION_FALLBACK:
        if callable(_pick_character_deviation_fallback):
            try:
                return str(_pick_character_deviation_fallback() or "").strip()
            except Exception as e:
                log.warning("[SEND_GATE] patched _pick_character_deviation_fallback failed: %r", e)
    else:
        # テスト等で reply_core_sending.cfg のみパッチされた場合はその設定値を尊重
        if cfg is not _ORIG_CFG:
            raw_patched = cfg("OLLAMA_CHARACTER_DEVIATION_FALLBACK", _CFG_UNSET_SENTINEL)
            if raw_patched is not _CFG_UNSET_SENTINEL:
                return _select_fallback_from_raw(raw_patched)

        picker: Callable[..., Any] | None = None
        if owner is not None:
            cand = getattr(owner, "_pick_character_deviation_fallback", None)
            if callable(cand):
                picker = cand
        if picker is None:
            rg_mod = sys.modules.get("harness.agent.prompt_parser.parser.reply_guards")
            cand = getattr(rg_mod, "_pick_character_deviation_fallback", None) if rg_mod is not None else None
            if callable(cand):
                picker = cand
        if picker is None:
            pp_mod = sys.modules.get("harness.agent.prompt_parser")
            cand = getattr(pp_mod, "_pick_character_deviation_fallback", None) if pp_mod is not None else None
            if callable(cand):
                picker = cand
        if picker is None and callable(_pick_character_deviation_fallback):
            picker = _pick_character_deviation_fallback

        if picker is not None:
            try:
                return str(picker() or "").strip()
            except Exception as e:
                log.warning("[SEND_GATE] _pick_character_deviation_fallback failed: %r", e)

    raw_cfg = cfg("OLLAMA_CHARACTER_DEVIATION_FALLBACK", _CFG_UNSET_SENTINEL)
    return _select_fallback_from_raw(raw_cfg)


def _gate_cfg_bool(name: str, default: bool = False) -> bool:
    if cfg_bool is not _ORIG_CFG_BOOL:
        return bool(cfg_bool(name, default))
    if cfg is not _ORIG_CFG:
        val = cfg(name, default)
        if isinstance(val, bool):
            return val
        if isinstance(val, str):
            s = val.strip().lower()
            if s in ("1", "true", "yes", "on"):
                return True
            if s in ("0", "false", "no", "off"):
                return False
        return bool(val)
    return bool(cfg_bool(name, default))


def _gate_cfg_float(name: str, default: float = 0.0) -> float:
    if cfg_float is not _ORIG_CFG_FLOAT:
        try:
            val = cfg_float(name, default)
            return float(default if val is None else val)
        except (TypeError, ValueError):
            return default
    if cfg is not _ORIG_CFG:
        val = cfg(name, default)
        try:
            return float(val if val is not None else default)
        except (TypeError, ValueError):
            return default
    try:
        val = cfg_float(name, default)
        return float(default if val is None else val)
    except (TypeError, ValueError):
        return default


def _gate_cfg_int(name: str, default: int = 0) -> int:
    if cfg_int is not _ORIG_CFG_INT:
        try:
            val = cfg_int(name, default)
            return int(default if val is None else val)
        except (TypeError, ValueError):
            return default
    if cfg is not _ORIG_CFG:
        val = cfg(name, default)
        try:
            return int(default if val is None else val)
        except (TypeError, ValueError):
            return default
    try:
        val = cfg_int(name, default)
        return int(default if val is None else val)
    except (TypeError, ValueError):
        return default


async def _record_gate_incident(
    *,
    owner: Any,
    path: str,
    action: str,
    flags: Sequence[str],
    draft: str,
    user_text: str,
    channel_id: int | str | None,
    guild_id: int | None = None,
    context_lines: Sequence[str] | None = None,
    runtime: Any = None,
) -> None:
    """送信ゲートの事故系結果を横断台帳 bot_activities (kind=gate_incident) へ記録する（§147, fail-open）。"""
    try:
        if not _gate_cfg_bool("GATE_INCIDENT_LOG_ENABLED", True):
            return
        if not _gate_cfg_bool("ACTIVITY_LOG_ENABLED", True):
            return
        summary = str(draft or "").strip()[:400]
        if not summary:
            return
        store = getattr(owner, "memory_store", None) if owner is not None else None
        add_act_fn = getattr(store, "add_bot_activity", None)
        if not callable(add_act_fn):
            return
        flags_list = [str(f) for f in (flags or ())]
        detail_payload = {
            "path": str(path or ""),
            "action": str(action or ""),
            "flags": flags_list,
            "user_text": str(user_text or "")[:100],
        }
        detail = json.dumps(detail_payload, ensure_ascii=False)[:800]
        res = add_act_fn(
            persona=cfg_persona_namespace(custom_cfg=cfg),
            front="discord",
            kind="gate_incident",
            summary=summary,
            detail=detail,
            guild_id=guild_id,
            channel_id=channel_id,
        )
        if inspect.isawaitable(res):
            await res
        log.info(
            "[SEND_GATE] incident recorded: path=%s action=%s flags=%s",
            detail_payload["path"],
            detail_payload["action"],
            ",".join(flags_list),
        )
        await capture_discord_replay_case(
            store=store, label="negative", source_kind="gate_incident",
            user_text=user_text, bot_reply=draft,
            context_lines=context_lines, outcome_detail=detail_payload, runtime=runtime,
        )
    except Exception as e:
        log.debug("failed to record gate incident (%s/%s): %s", path, action, e)


async def _record_gate_pass(
    *,
    owner: Any,
    path: str,
    risk_flags: Sequence[str],
    draft: str,
    user_text: str,
    channel_id: int | str | None,
    guild_id: int | None = None,
    context_lines: Sequence[str] | None = None,
    runtime: Any = None,
) -> None:
    """意味検査が実行され通過した候補を対照群として bot_activities (kind=gate_pass) へ記録する（§150, fail-open）。"""
    try:
        if not _gate_cfg_bool("GATE_PASS_LOG_ENABLED", True):
            return
        if not _gate_cfg_bool("ACTIVITY_LOG_ENABLED", True):
            return
        summary = str(draft or "").strip()[:400]
        if not summary:
            return
        store = getattr(owner, "memory_store", None) if owner is not None else None
        add_act_fn = getattr(store, "add_bot_activity", None)
        if not callable(add_act_fn):
            return
        risk_flags_list = [str(f) for f in (risk_flags or ())]
        detail_payload = {
            "path": str(path or ""),
            "action": "passed",
            "risk_flags": risk_flags_list,
            "user_text": str(user_text or "")[:100],
        }
        detail = json.dumps(detail_payload, ensure_ascii=False)[:800]
        res = add_act_fn(
            persona=cfg_persona_namespace(custom_cfg=cfg),
            front="discord",
            kind="gate_pass",
            summary=summary,
            detail=detail,
            guild_id=guild_id,
            channel_id=channel_id,
        )
        if inspect.isawaitable(res):
            await res
        log.info(
            "[SEND_GATE] inspected pass recorded: path=%s risk_flags=%s",
            detail_payload["path"],
            ",".join(risk_flags_list),
        )
        await capture_discord_replay_case(
            store=store, label="positive", source_kind="gate_pass",
            user_text=user_text, bot_reply=draft,
            context_lines=context_lines, outcome_detail=detail_payload, runtime=runtime,
        )
    except Exception as e:
        log.debug("failed to record gate pass (%s): %s", path, e)


async def _record_candidate_compare(
    *,
    owner: Any,
    scope: str,
    chosen: int,
    candidates: Sequence[CandidateEval],
    summary_text: str,
    channel_id: int | str | None,
    guild_id: int | None = None,
) -> None:
    """候補比較選定の結果を bot_activities (kind=candidate_compare) へ記録する（§165, fail-open）。"""
    try:
        if not _gate_cfg_bool("ACTIVITY_LOG_ENABLED", True):
            return
        summary = str(summary_text or "").strip()[:400]
        if not summary:
            return
        store = getattr(owner, "memory_store", None) if owner is not None else None
        add_act_fn = getattr(store, "add_bot_activity", None)
        if not callable(add_act_fn):
            return
        detail = build_candidate_compare_detail(
            scope=scope,
            chosen=chosen,
            candidates=candidates,
        )
        res = add_act_fn(
            persona=cfg_persona_namespace(custom_cfg=cfg),
            front="discord",
            kind="candidate_compare",
            summary=summary,
            detail=detail,
            guild_id=guild_id,
            channel_id=channel_id,
            source_ref=CANDIDATE_COMPARE_SOURCE_REF,
        )
        if inspect.isawaitable(res):
            await res
        log.info(
            "[CANDIDATE_COMPARE] scope=%s chosen=%d total=%d",
            scope,
            int(chosen),
            len(candidates),
        )
    except Exception as e:
        log.debug("failed to record candidate_compare (%s): %s", scope, e)


async def _get_inspection_lessons_block(owner: Any) -> str:
    """意味検査プロンプト向けの教訓ブロックを TTL キャッシュ付きで取得する（§164, fail-open）。"""
    try:
        if not _gate_cfg_bool("LESSONS_IN_INSPECTION_ENABLED", True):
            return ""
        store = getattr(owner, "memory_store", None) if owner is not None else None
        if store is None:
            return ""
        persona = cfg_persona_namespace(custom_cfg=cfg)
        ttl_sec = max(
            0.0,
            _gate_cfg_float(
                "LESSONS_IN_INSPECTION_CACHE_TTL_SEC",
                _DEFAULT_INSPECTION_LESSONS_CACHE_TTL_SEC,
            ),
        )
        now = time.monotonic()
        cached = _INSPECTION_LESSONS_CACHE.get(persona)
        if cached is not None and (now - cached[0]) < ttl_sec:
            return cached[1]
        fetch_fn, build_fn = _resolve_lessons_fns()
        if fetch_fn is None or build_fn is None:
            return ""
        lessons = await _call_fetch_active_lessons(
            fetch_fn,
            store,
            persona=persona,
            scope=_LESSONS_INSPECTION_SCOPE,
        )
        if not lessons:
            block = ""
        else:
            raw_block = _call_build_lessons_block(build_fn, lessons)
            if inspect.isawaitable(raw_block):
                raw_block = await raw_block
            block = str(raw_block or "").strip()
        _INSPECTION_LESSONS_CACHE[persona] = (now, block)
        return block
    except Exception as e:
        log.debug("[SEND_GATE] inspection lessons fetch skipped (fail-open): %r", e)
        return ""


async def run_semantic_send_gate(
    *,
    path: str,
    reply: str,
    user_text: str = "",
    bot_previous_text: str = "",
    context_lines: Sequence[str] | None = None,
    regenerate_fn: Callable[..., Awaitable[str]] | None = None,
    on_violation: str = "adopt",
    intent_info: dict[str, Any] | None = None,
    denied_claims: list[dict[str, str]] | None = None,
    recent_events: list[dict[str, Any]] | None = None,
    current_speaker: str | None = None,
    bot_name: str | None = None,
    owner: Any = None,
    message: Any = None,
    runtime: Any = None,
    bot_identity: Any = None,
    channel_id: int | str | None = None,
    reaction_fallback_used: bool = False,
    recent_human_texts: Sequence[str] | None = None,
) -> tuple[str, str]:
    """送信層の単一検査ゲート（§79, §81, §87, §104, §116）。

    すべてのモデル生成テキスト送信経路がここを通過し、
    決定的ガード（キャラクター逸脱・他参加者発言重複・長文エッセイ）と意味検査（§79）を実施して
    (最終本文, action) を返す。
    action: "skipped" | "gated_out" | "passed" | "regenerated" |
            "adopted_violation" | "text_fallback" | "reaction_fallback" |
            "error_fail_open"
    """
    if not _gate_cfg_bool("SEMANTIC_GUARD_ENABLED", True) or not str(reply or "").strip():
        _log_send_gate(path=path, inspected=False, needs_check=False, flags=(), action="skipped")
        return reply, "skipped"

    gate_perf_started_at = time.perf_counter()
    inspected_any = False
    needs_check_any = False
    last_flags: list[str] = []
    last_risk_keys: list[str] = []

    resolved_incident_channel_id = (
        channel_id
        if channel_id is not None
        else getattr(getattr(message, "channel", None), "id", None)
        or getattr(runtime, "cid", None)
    )
    resolved_incident_guild_id = (
        getattr(getattr(message, "guild", None), "id", None)
        or getattr(runtime, "guild_id", None)
    )

    ctx_lines_list: list[str] = list(context_lines) if context_lines else []

    async def _record_incident(action_name: str) -> None:
        await _record_gate_incident(
            owner=owner,
            path=path,
            action=action_name,
            flags=last_flags,
            draft=reply,
            user_text=user_text,
            channel_id=resolved_incident_channel_id,
            guild_id=resolved_incident_guild_id,
            context_lines=ctx_lines_list,
            runtime=runtime,
        )

    async def _record_pass() -> None:
        await _record_gate_pass(
            owner=owner,
            path=path,
            risk_flags=last_risk_keys,
            draft=reply,
            user_text=user_text,
            channel_id=resolved_incident_channel_id,
            guild_id=resolved_incident_guild_id,
            context_lines=ctx_lines_list,
            runtime=runtime,
        )

    try:
        resolved_identity = bot_identity
        if resolved_identity is None and (owner is not None or message is not None):
            with contextlib.suppress(Exception):
                resolved_identity = resolve_bot_identity(bot=getattr(owner, "bot", None), message=message)

        resolved_claims: list[dict[str, str]]
        if denied_claims is not None:
            resolved_claims = list(denied_claims)
        elif _gate_cfg_bool("CORRECTION_UPTAKE_ENABLED", True):
            resolved_claims = []
            try:
                from harness.agent.prompt_parser.prompt_manager.denied_claims import list_denied_claims
                p_name = getattr(resolved_identity, "primary_name", "default") if resolved_identity is not None else "default"
                c_key = (
                    channel_id
                    if channel_id is not None
                    else getattr(getattr(message, "channel", None), "id", None)
                    or getattr(runtime, "cid", None)
                    or "default"
                )
                resolved_claims = list_denied_claims(persona=p_name, channel_key=str(c_key))
            except Exception as e:
                log.debug("list_denied_claims skipped in send gate: %r", e)
        else:
            resolved_claims = []

        if current_speaker is not None:
            resolved_speaker = str(current_speaker).strip()
        else:
            resolved_speaker = (
                (display_name(message) if message is not None else "")
                or (getattr(runtime, "author_display_name", "") if runtime is not None else "")
                or (getattr(runtime, "author_name", "") if runtime is not None else "")
                or ""
            ).strip()

        ctx_lines_list = _append_trigger_image_caption_line(
            ctx_lines_list,
            message=message,
            runtime=runtime,
            user_text=user_text,
            speaker=resolved_speaker,
        )

        resolved_bot_name = (
            str(bot_name).strip()
            if bot_name is not None and str(bot_name).strip()
            else str(cfg("BOT_NAME", "コイト") or "コイト").strip()
        )
        resolved_recent_events = (
            recent_events
            if recent_events is not None
            else (extract_recent_events_from_runtime(runtime) if runtime is not None else None)
        )

        eff_assess = (
            assess_reply_risk
            if assess_reply_risk is not _ORIG_ASSESS_REPLY_RISK
            else _semantic_guard_mod.assess_reply_risk
        )
        eff_inspect = (
            inspect_reply_semantics
            if inspect_reply_semantics is not _ORIG_INSPECT_REPLY_SEMANTICS
            else _semantic_guard_mod.inspect_reply_semantics
        )
        eff_deviation_fn = (
            looks_like_character_deviation
            if looks_like_character_deviation is not _ORIG_LOOKS_LIKE_CHARACTER_DEVIATION
            else getattr(_prompt_parser_mod, "looks_like_character_deviation", looks_like_character_deviation)
        )

        def _check_character_deviation(candidate_text: str) -> bool:
            if not callable(eff_deviation_fn):
                return False
            try:
                return bool(eff_deviation_fn(candidate_text, user_text=user_text))
            except Exception as dev_err:
                log.warning(
                    "[SEND_GATE] character deviation check failed (fail-open, path=%s): %r",
                    path,
                    dev_err,
                )
                return False

        resolved_human_texts: list[str]
        if recent_human_texts is not None:
            resolved_human_texts = [
                str(t).strip() for t in recent_human_texts if t and str(t).strip()
            ]
        elif message is not None and _gate_cfg_bool("REPLY_HUMAN_OVERLAP_GUARD_ENABLED", True):
            owner_bot = getattr(owner, "bot", None) if owner is not None else None
            owner_bot_user = getattr(owner_bot, "user", None) if owner_bot is not None else None
            resolved_bot_uid = (
                getattr(runtime, "bot_user_id", None) if runtime is not None else None
            ) or (getattr(owner_bot_user, "id", None) if owner_bot_user is not None else None)
            owner_cache = getattr(owner, "channel_context_cache", None) if owner is not None else None
            try:
                resolved_human_texts = await _find_recent_human_message_texts(
                    message,
                    bot_user_id=resolved_bot_uid,
                    cache=owner_cache if isinstance(owner_cache, dict) else None,
                    limit=_RECENT_HUMAN_TEXTS_DEFAULT_LIMIT,
                )
            except Exception as human_fetch_err:
                log.warning(
                    "[SEND_GATE] recent human message fetch failed (fail-open, path=%s): %r",
                    path,
                    human_fetch_err,
                )
                resolved_human_texts = []
        else:
            resolved_human_texts = []

        def _check_human_sentence_overlap(candidate_text: str) -> str | None:
            if not resolved_human_texts or not _gate_cfg_bool("REPLY_HUMAN_OVERLAP_GUARD_ENABLED", True):
                return None
            try:
                return _find_human_sentence_overlap(candidate_text, resolved_human_texts)
            except Exception as overlap_err:
                log.warning(
                    "[SEND_GATE] human sentence overlap check failed (fail-open, path=%s): %r",
                    path,
                    overlap_err,
                )
                return None

        def _check_overlong_essay(candidate_text: str) -> str | None:
            if not _gate_cfg_bool("REPLY_OVERLONG_GUARD_ENABLED", True):
                return None
            try:
                return _check_overlong_essay_reply(candidate_text)
            except Exception as overlong_err:
                log.warning(
                    "[SEND_GATE] overlong essay check failed (fail-open, path=%s): %r",
                    path,
                    overlong_err,
                )
                return None

        echo_human_texts: list[str] = list(resolved_human_texts)
        if recent_human_texts is None:
            if not echo_human_texts and ctx_lines_list:
                try:
                    echo_human_texts = await _find_recent_human_message_texts(
                        None,
                        context_lines=ctx_lines_list,
                        bot_name=resolved_bot_name,
                        limit=_RECENT_HUMAN_TEXTS_DEFAULT_LIMIT,
                    )
                except Exception:
                    echo_human_texts = []
            if not echo_human_texts and isinstance(resolved_incident_channel_id, int):
                echo_human_texts = collect_recent_human_texts_from_cache(
                    owner,
                    channel_id=resolved_incident_channel_id,
                    limit=_RECENT_HUMAN_TEXTS_DEFAULT_LIMIT,
                )
            if path not in ("prospective", "followup_delivery"):
                target_u = str(user_text or "").strip()
                if target_u and target_u not in echo_human_texts:
                    echo_human_texts.append(target_u)

        def _check_foreign_first_person(candidate_text: str) -> str | None:
            if not _gate_cfg_bool("REPLY_FOREIGN_FIRST_PERSON_GUARD_ENABLED", True):
                return None
            try:
                allowed_fps = resolve_allowed_first_persons(
                    include_auto_replaced_watashi=bool(cfg("CHARACTER_DEVIATION_AUTO_WATASHI_REPLACE", False)),
                )
                if contains_foreign_first_person(candidate_text, allowed_first_persons=allowed_fps):
                    matched = find_foreign_first_person(candidate_text, allowed_first_persons=allowed_fps)
                    log.warning(
                        "[SEND_GATE] content guard rejected: check=foreign_first_person path=%s detail=%r",
                        path,
                        matched,
                    )
                    return f"foreign_first_person: {matched}"
            except Exception as fp_err:
                log.warning("[SEND_GATE] foreign first-person check failed (fail-open, path=%s): %r", path, fp_err)
            return None

        def _check_verbatim_echo(candidate_text: str) -> str | None:
            if not echo_human_texts or not _gate_cfg_bool("REPLY_VERBATIM_ECHO_GUARD_ENABLED", True):
                return None
            try:
                if is_verbatim_echo(candidate_text, recent_human_texts=echo_human_texts):
                    log.warning(
                        "[SEND_GATE] content guard rejected: check=verbatim_echo path=%s detail=%r",
                        path,
                        str(candidate_text or "").strip()[:40],
                    )
                    return f"verbatim_echo: {str(candidate_text or '').strip()[:40]}"
            except Exception as echo_err:
                log.warning("[SEND_GATE] verbatim echo check failed (fail-open, path=%s): %r", path, echo_err)
            return None

        def _check_simplified_chinese(candidate_text: str) -> str | None:
            if not _gate_cfg_bool("REPLY_SIMPLIFIED_CHINESE_GUARD_ENABLED", True):
                return None
            try:
                if contains_simplified_chinese(candidate_text):
                    matched_ch = find_simplified_chinese_char(candidate_text)
                    log.warning(
                        "[SEND_GATE] content guard rejected: check=simplified_chinese path=%s detail=%r",
                        path,
                        matched_ch,
                    )
                    return f"simplified_chinese: {matched_ch}"
            except Exception as sc_err:
                log.warning("[SEND_GATE] simplified chinese check failed (fail-open, path=%s): %r", path, sc_err)
            return None

        async def _inspect_llm_call(prompt_text: str) -> Any:
            model, model_reason = resolve_inspection_model()
            log.info("[INSPECTION_MODEL] model=%s reason=%s", model, model_reason)
            t0_insp = time.monotonic()
            try:
                return await call_ollama_json(
                    prompt_text,
                    system_prompt="あなたは会話の整合性を検証する意味検査AIです。",
                    schema=SEMANTIC_INSPECTION_SCHEMA,
                    model=model,
                    temperature=0.0,
                    think=False,
                    timeout_sec=max(_gate_cfg_float("SEMANTIC_GUARD_TIMEOUT_SEC", 15.0), 1.0),
                )
            finally:
                record_turn_budget_call("semantic_guard", time.monotonic() - t0_insp)

        async def _evaluate_candidate(
            candidate_text: str,
        ) -> tuple[bool, bool, bool, list[str], str, dict[str, bool]]:
            last_risk_keys[:] = []
            if _check_character_deviation(candidate_text):
                return True, False, False, ["character_deviation"], "character_deviation", {}
            overlap_sentence = _check_human_sentence_overlap(candidate_text)
            if overlap_sentence:
                return (
                    True,
                    False,
                    False,
                    ["human_sentence_overlap"],
                    f"human_sentence_overlap: {overlap_sentence}",
                    {},
                )
            overlong_reason = _check_overlong_essay(candidate_text)
            if overlong_reason:
                return (
                    True,
                    False,
                    False,
                    ["overlong_essay"],
                    overlong_reason,
                    {},
                )
            foreign_fp_reason = _check_foreign_first_person(candidate_text)
            if foreign_fp_reason:
                return True, False, False, ["foreign_first_person"], foreign_fp_reason, {}
            verbatim_echo_reason = _check_verbatim_echo(candidate_text)
            if verbatim_echo_reason:
                return True, False, False, ["verbatim_echo"], verbatim_echo_reason, {}
            simplified_cn_reason = _check_simplified_chinese(candidate_text)
            if simplified_cn_reason:
                return True, False, False, ["simplified_chinese"], simplified_cn_reason, {}
            risk = eff_assess(
                reply_text=candidate_text,
                intent_info=intent_info,
                denied_claims=resolved_claims,
                previous_reply_text=bot_previous_text,
                context_lines=ctx_lines_list,
                current_speaker=resolved_speaker,
                bot_name=resolved_bot_name,
                user_text=user_text or None,
            )
            extracted_risks: list[str] = []
            if isinstance(risk, dict):
                raw_reasons = risk.get("reasons")
                if isinstance(raw_reasons, (list, tuple)):
                    for item in raw_reasons:
                        s = str(item or "").strip()
                        if s and s not in extracted_risks:
                            extracted_risks.append(s)
                for k, v in risk.items():
                    if k in ("needs_check", "reasons", "substring_hit"):
                        continue
                    if v is True:
                        ks = str(k).strip()
                        if ks and ks not in extracted_risks:
                            extracted_risks.append(ks)
            last_risk_keys[:] = extracted_risks
            if risk.get("substring_hit"):
                return True, True, False, ["substring_hit"], f"substring_hit: {risk['substring_hit']}", {}
            if not risk.get("needs_check"):
                return False, False, False, [], "", {}
            has_actor_risk = bool(
                risk.get("actor_attribution_risk")
                or ("actor_attribution_risk" in (risk.get("reasons") or []))
            )
            has_addressee_risk = bool(
                "addressee_claim_risk" in (risk.get("reasons") or [])
            )
            has_target_claim_risk = bool(
                risk.get("target_claim_mismatch_risk")
                or ("target_claim_mismatch_risk" in (risk.get("reasons") or []))
            )
            has_literal_gloss_risk = bool(
                risk.get("literal_gloss_risk")
                or ("literal_gloss_risk" in (risk.get("reasons") or []))
            )
            has_image_claim_risk = bool(
                risk.get("ungrounded_image_claim")
                or ("ungrounded_image_claim" in (risk.get("reasons") or []))
            )
            has_self_projection_risk = bool(
                risk.get("self_projection_risk")
                or ("self_projection_risk" in (risk.get("reasons") or []))
            )
            inspect_context_lines = (
                ctx_lines_list
                if (
                    has_actor_risk
                    or has_addressee_risk
                    or has_target_claim_risk
                    or has_literal_gloss_risk
                    or has_image_claim_risk
                    or has_self_projection_risk
                    or (path == "break" and ctx_lines_list)
                )
                else None
            )
            lessons_block = await _get_inspection_lessons_block(owner)
            if lessons_block:
                insp = await eff_inspect(
                    llm_caller_fn=_inspect_llm_call,
                    user_text=user_text,
                    bot_previous_text=bot_previous_text or "",
                    generated_reply=candidate_text,
                    denied_claims=resolved_claims,
                    context_lines=inspect_context_lines,
                    recent_events=resolved_recent_events if has_actor_risk else None,
                    bot_name=resolved_bot_name,
                    lessons_block=lessons_block,
                )
            else:
                insp = await eff_inspect(
                    llm_caller_fn=_inspect_llm_call,
                    user_text=user_text,
                    bot_previous_text=bot_previous_text or "",
                    generated_reply=candidate_text,
                    denied_claims=resolved_claims,
                    context_lines=inspect_context_lines,
                    recent_events=resolved_recent_events if has_actor_risk else None,
                    bot_name=resolved_bot_name,
                )
            flags = extract_semantic_violation_flags(insp)
            violated = (
                (not insp.get("ok", True))
                or bool(insp.get("incoherent"))
                or bool(insp.get("self_contradiction"))
                or bool(flags)
            )
            if violated and not flags:
                flags = ["ok=False"]
            if not violated:
                return False, True, True, [], "", insp
            reason = f"semantic_violation({','.join(flags)}): {insp}"
            return True, True, True, flags, reason, insp

        violated, needs_check, inspected, flags, reason, insp = await _evaluate_candidate(reply)
        first_risk_keys = list(last_risk_keys)
        needs_check_any = needs_check_any or needs_check
        inspected_any = inspected_any or inspected
        if flags:
            last_flags = flags

        if not violated:
            if (
                path in DENIAL_GUARD_TARGET_PATHS
                and _gate_cfg_bool(
                    "DENIAL_REPLY_GUARD_ENABLED",
                    DEFAULT_DENIAL_REPLY_GUARD_ENABLED,
                )
            ):
                async def _invoke_denial_regen(
                    fn: Callable[..., Awaitable[str]],
                    note: str,
                ) -> str:
                    with turn_budget_call_scope("denial_guard_regen"):
                        return await _invoke_regenerate_fn(fn, note)

                denial_reply, denial_outcome = await apply_denial_reply_guard(
                    reply=reply,
                    user_text=user_text,
                    intent_info=intent_info,
                    context_lines=ctx_lines_list,
                    budget_exceeded=_is_turn_budget_exceeded(),
                    record_budget_skip_fn=_record_budget_skip,
                    invoke_regenerate_fn=_invoke_denial_regen,
                    regenerate_fn=regenerate_fn,
                    is_unacceptable_retry_fn=_check_character_deviation,
                )
                if denial_outcome == "regenerated":
                    log.info("[DENIAL_GUARD] outcome=regenerated path=%s", path)
                    last_flags = ["denial_reply"]
                    _log_send_gate(
                        path=path,
                        inspected=inspected_any,
                        needs_check=needs_check_any,
                        flags=last_flags,
                        action="regenerated",
                    )
                    await _record_incident("regenerated")
                    return denial_reply, "regenerated"
                if denial_outcome == "skipped_budget":
                    log.warning("[DENIAL_GUARD] outcome=skipped_budget path=%s", path)
                    _log_send_gate(
                        path=path,
                        inspected=inspected_any,
                        needs_check=needs_check_any,
                        flags=("denial_reply",),
                        action="passed" if needs_check else "gated_out",
                        budget_exceeded=True,
                    )
                    return reply, ("passed" if needs_check else "gated_out")
                if denial_outcome == "kept_original":
                    log.info("[DENIAL_GUARD] outcome=kept_original path=%s", path)
                    _log_send_gate(
                        path=path,
                        inspected=inspected_any,
                        needs_check=needs_check_any,
                        flags=("denial_reply",),
                        action="passed" if needs_check else "gated_out",
                    )
                    return reply, ("passed" if needs_check else "gated_out")
            if not needs_check:
                _log_send_gate(
                    path=path,
                    inspected=False,
                    needs_check=False,
                    flags=(),
                    action="gated_out",
                )
                await _record_incident("gated_out")
                return reply, "gated_out"
            _log_send_gate(
                path=path,
                inspected=True,
                needs_check=True,
                flags=(),
                action="passed",
            )
            selected_reply = reply
            if inspected:
                await _record_pass()
                if (
                    regenerate_fn is not None
                    and _gate_cfg_bool(
                        "REPLY_CANDIDATE_COMPARE_ENABLED",
                        DEFAULT_CANDIDATE_COMPARE_ENABLED,
                    )
                ):
                    target_count = _gate_cfg_int("REPLY_CANDIDATE_COUNT", DEFAULT_CANDIDATE_COUNT)
                    max_elapsed_sec = _gate_cfg_float(
                        "REPLY_CANDIDATE_COMPARE_MAX_ELAPSED_SEC",
                        DEFAULT_CANDIDATE_COMPARE_MAX_ELAPSED_SEC,
                    )
                    if (
                        target_count >= 2
                        and max_elapsed_sec > 0.0
                        and _get_turn_elapsed_sec(gate_perf_started_at) < max_elapsed_sec
                        and not _is_turn_budget_exceeded()
                    ):
                        async def _eval_for_compare(
                            cand_text: str,
                        ) -> tuple[bool, list[str], int]:
                            alt_v, _, _, alt_f, _, _ = await _evaluate_candidate(cand_text)
                            return alt_v, alt_f, len(last_risk_keys)

                        async def _gen_for_compare(alt_note: str) -> str:
                            with turn_budget_call_scope("candidate_compare"):
                                return await _invoke_regenerate_fn(regenerate_fn, alt_note)

                        async def _rec_for_compare(
                            chosen_idx: int,
                            cands: Sequence[CandidateEval],
                            summary_text: str,
                        ) -> None:
                            await _record_candidate_compare(
                                owner=owner,
                                scope="reply",
                                chosen=chosen_idx,
                                candidates=cands,
                                summary_text=summary_text,
                                channel_id=resolved_incident_channel_id,
                                guild_id=resolved_incident_guild_id,
                            )

                        selected_reply = await run_reply_candidate_compare(
                            first_reply=reply,
                            first_risk_count=len(first_risk_keys),
                            user_text=user_text,
                            bot_previous_text=bot_previous_text,
                            path=path,
                            target_count=target_count,
                            is_over_time_fn=lambda: (
                                _get_turn_elapsed_sec(gate_perf_started_at) >= max_elapsed_sec
                                or _is_turn_budget_exceeded()
                            ),
                            generate_fn=_gen_for_compare,
                            evaluate_fn=_eval_for_compare,
                            record_fn=_rec_for_compare,
                            logger=log,
                        )
            return selected_reply, "passed"

        budget_exceeded = _is_turn_budget_exceeded()
        if regenerate_fn is not None:
            if budget_exceeded:
                log.warning(
                    "[SEMANTIC_GUARD] violation detected (path=%s, flags=%s); skipping regeneration due to turn budget exceeded",
                    path,
                    ",".join(last_flags) or "none",
                )
                log.info(
                    "[TURN_BUDGET] skipping send_gate_regen due to exceeded turn budget (path=%s) breakdown=%s",
                    path,
                    format_turn_budget_breakdown(),
                )
                _record_budget_skip("send_gate_regen")
            else:
                log.warning(
                    "[SEMANTIC_GUARD] violation detected (path=%s, flags=%s); retrying generation once...",
                    path,
                    ",".join(last_flags) or "none",
                )
                if "character_deviation" in last_flags:
                    delib_correction = _build_deviation_deliberation_note()
                elif "human_sentence_overlap" in last_flags:
                    delib_correction = _build_human_overlap_deliberation_note(reason)
                elif "overlong_essay" in last_flags:
                    delib_correction = _build_overlong_essay_deliberation_note(reason)
                elif "foreign_first_person" in last_flags:
                    delib_correction = build_content_guard_deliberation_note("foreign_first_person", reason)
                elif "verbatim_echo" in last_flags:
                    delib_correction = build_content_guard_deliberation_note("verbatim_echo", reason)
                elif "simplified_chinese" in last_flags:
                    delib_correction = build_content_guard_deliberation_note("simplified_chinese", reason)
                else:
                    delib_correction = _build_semantic_deliberation_note(
                        violation_reason=reason,
                        insp=insp,
                        recent_events_data=resolved_recent_events,
                    )
                with turn_budget_call_scope("send_gate_regen"):
                    retry_reply = await _invoke_regenerate_fn(regenerate_fn, delib_correction)
                if str(retry_reply or "").strip():
                    (
                        retry_violated,
                        retry_needs_check,
                        retry_inspected,
                        retry_flags,
                        _,
                        _,
                    ) = await _evaluate_candidate(retry_reply)
                    needs_check_any = needs_check_any or retry_needs_check
                    inspected_any = inspected_any or retry_inspected
                    if not retry_violated:
                        _log_send_gate(
                            path=path,
                            inspected=inspected_any,
                            needs_check=needs_check_any,
                            flags=last_flags,
                            action="regenerated",
                        )
                        await _record_incident("regenerated")
                        return retry_reply, "regenerated"
                    if retry_flags:
                        if "character_deviation" in last_flags and "character_deviation" not in retry_flags:
                            last_flags = ["character_deviation", *retry_flags]
                        else:
                            last_flags = retry_flags

        effective_already_reacted = bool(
            reaction_fallback_used
            or (runtime is not None and getattr(runtime, "semantic_guard_reaction_fallback_used", False))
        )
        landing_budget_exceeded = (
            budget_exceeded
            or _is_turn_budget_exceeded()
            or _is_turn_budget_skips_recorded()
        )
        if landing_budget_exceeded:
            unsendable, near_dup, sim_ratio = _check_budget_reply_unsendable(reply, bot_previous_text)
            if not unsendable:
                _log_send_gate(
                    path=path,
                    inspected=inspected_any,
                    needs_check=needs_check_any,
                    flags=last_flags,
                    action="adopted_violation",
                    budget_exceeded=True,
                )
                await _record_incident("adopted_violation")
                return reply, "adopted_violation"

            fallback_text = _resolve_send_gate_text_fallback(owner=owner)
            if fallback_text:
                log.warning(
                    "[SEND_GATE] budget exceeded and reply unsendable (path=%s, flags=%s, near_duplicate_previous=%s, ratio=%.3f); falling back to text",
                    path,
                    ",".join(last_flags) or "none",
                    near_dup,
                    sim_ratio,
                )
                _log_send_gate(
                    path=path,
                    inspected=inspected_any,
                    needs_check=needs_check_any,
                    flags=last_flags,
                    action="text_fallback",
                    budget_exceeded=True,
                    near_duplicate_previous=near_dup,
                )
                await _record_incident("text_fallback")
                return fallback_text, "text_fallback"

            if on_violation == "reaction" and not effective_already_reacted:
                _log_send_gate(
                    path=path,
                    inspected=inspected_any,
                    needs_check=needs_check_any,
                    flags=last_flags,
                    action="reaction_fallback",
                    budget_exceeded=True,
                    near_duplicate_previous=near_dup,
                )
                await _record_incident("reaction_fallback")
                return "", "reaction_fallback"

            _log_send_gate(
                path=path,
                inspected=inspected_any,
                needs_check=needs_check_any,
                flags=last_flags,
                action="adopted_violation",
                budget_exceeded=True,
                near_duplicate_previous=near_dup,
            )
            await _record_incident("adopted_violation")
            return reply, "adopted_violation"

        if on_violation == "reaction" and not effective_already_reacted:
            _log_send_gate(
                path=path,
                inspected=inspected_any,
                needs_check=needs_check_any,
                flags=last_flags,
                action="reaction_fallback",
                budget_exceeded=False,
            )
            await _record_incident("reaction_fallback")
            return "", "reaction_fallback"

        _log_send_gate(
            path=path,
            inspected=inspected_any,
            needs_check=needs_check_any,
            flags=last_flags,
            action="adopted_violation",
            budget_exceeded=False,
        )
        await _record_incident("adopted_violation")
        return reply, "adopted_violation"
    except Exception as e:
        log.warning("[SEMANTIC_GUARD] send gate execution failed (fail-open, path=%s): %r", path, e)
        _log_send_gate(
            path=path,
            inspected=inspected_any,
            needs_check=needs_check_any,
            flags=last_flags,
            action="error_fail_open",
        )
        return reply, "error_fail_open"

try:
    from harness.agent.hooks import REPLY_PRE_SEND, HookContext, register_hook, run_hooks
    _HOOKS_AVAILABLE = True
except Exception:  # pragma: no cover
    _HOOKS_AVAILABLE = False


if _HOOKS_AVAILABLE:
    register_hook(REPLY_PRE_SEND, "reply_shape_observer", _reply_shape_observer, order=100)
    register_discord_overlay_hook()



class ReplySendingMixin(_ReplySendingPartsMixin):
    """返信メッセージの送信、分割送信、直接リプライ/チャンネル投稿の判定、相槌リアクション化を担当するMixin。"""

    def _is_hooks_available(self) -> bool:
        return _HOOKS_AVAILABLE

    def _sending_cfg(self, name: str, default: Any = None) -> Any:
        return cfg(name, default)

    def _sending_cfg_bool(self, name: str, default: bool = False) -> bool:
        return cfg_bool(name, default)

    def _sending_cfg_float(self, name: str, default: float = 0.0) -> float:
        return cfg_float(name, default)

    def _sending_cfg_int(self, name: str, default: int = 0) -> int:
        return cfg_int(name, default)

    def _sending_cfg_persona_namespace(self) -> str:
        return cfg_persona_namespace(custom_cfg=cfg)

    async def _run_semantic_send_gate(
        self,
        *,
        path: str,
        reply: str,
        user_text: str = "",
        bot_previous_text: str = "",
        context_lines: Sequence[str] | None = None,
        regenerate_fn: Callable[..., Awaitable[str]] | None = None,
        on_violation: str = "adopt",
        intent_info: dict[str, Any] | None = None,
        denied_claims: list[dict[str, str]] | None = None,
        recent_events: list[dict[str, Any]] | None = None,
        current_speaker: str | None = None,
        bot_name: str | None = None,
        message: Any = None,
        runtime: Any = None,
        bot_identity: Any = None,
        channel_id: int | str | None = None,
        reaction_fallback_used: bool = False,
        recent_human_texts: Sequence[str] | None = None,
    ) -> tuple[str, str]:
        return await run_semantic_send_gate(
            path=path,
            reply=reply,
            user_text=user_text,
            bot_previous_text=bot_previous_text,
            context_lines=context_lines,
            regenerate_fn=regenerate_fn,
            on_violation=on_violation,
            intent_info=intent_info,
            denied_claims=denied_claims,
            recent_events=recent_events,
            current_speaker=current_speaker,
            bot_name=bot_name,
            owner=self,
            message=message,
            runtime=runtime,
            bot_identity=bot_identity,
            channel_id=channel_id,
            reaction_fallback_used=reaction_fallback_used,
            recent_human_texts=recent_human_texts,
        )


OllamaChatSendingMixin = ReplySendingMixin

