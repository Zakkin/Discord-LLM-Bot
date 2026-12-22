"""返信前リサーチを含む文脈リアクション返信・タイムアウト代替返信・出力整形を担当するMixin。"""
import asyncio
import contextlib
import inspect
import logging
import time
from typing import Any, Awaitable, Callable

import discord

from ollama_bot.ollama_chat_.ollama_chat_helpers import (
    _get_channel_kind,
    _is_force_response_trigger,
    _reply_model_timeout_fallback,
)
from harness.agent.prompt_parser.prompt_manager.context_helpers import (
    _check_context_flow,
    _find_last_assistant_message_text,
)
from front.discord.common.discord_helpers import channel_id, content, display_name
from ollama_bot.common.ollama_helpers import (
    looks_like_unknown_or_incomprehension_reply,
    release_ollama_model,
    sanitize_generated_reply,
    sanitize_unknown_denial_for_known_subject,
    should_skip_unknown_reply,
)
from harness.agent.tool_registry.umigame_helpers import (
    _build_umigame_clear_append_message,
    _looks_like_umigame_clear,
)
from ollama_bot.common.config_helpers import cfg, cfg_bool, cfg_float, cfg_primary_channel_id
from ollama_bot.ollama_chat_.ollama_chat_types import MessageRuntime, ReplyModelTimeoutError
from front.discord.force_next_reply import (
    consume_force_next_reply_on_sent,
    record_force_next_reply_failure_reason,
    release_force_next_reply_inflight,
)
from front.discord.turn_budget import (
    format_turn_budget_breakdown,
    record_turn_budget_call,
    record_turn_budget_skip,
    turn_budget_call_scope,
    turn_budget_exceeded,
)
from front.discord.research_events_parts.base import _ResearchPartsBase, report_error
from front.discord.research_events_parts.retry_prompts import (
    _extract_speaker_from_context_line,
    should_send_timeout_fallback,
)

log = logging.getLogger("ollama_bot.ollama_chat")


class _ResearchSendingMixin(_ResearchPartsBase):
    async def _send_timeout_fallback_reply(
        self,
        message: discord.Message,
        resolved_runtime: MessageRuntime,
        *,
        bot_user_id: int | None = None,
        provisional_message: discord.Message | None = None,
        is_direct: bool = False,
    ) -> discord.Message | None:
        fallback_text = _reply_model_timeout_fallback()
        _eff_target = (
            resolved_runtime.author_display_name
            or (display_name(message) if message is not None else "")
            or resolved_runtime.author_name
            or "ユーザー"
        ).strip()
        _raw_author_name = getattr(getattr(message, "author", None), "name", "").strip()
        _eff_other_names = {
            spk
            for line in (resolved_runtime.context_lines or [])
            if (spk := _extract_speaker_from_context_line(line)) and spk != _eff_target
        }
        if _raw_author_name and _raw_author_name != _eff_target:
            _eff_other_names.add(_raw_author_name)
        reply = sanitize_generated_reply(
            fallback_text,
            bot_user_id=bot_user_id,
            replacement_name=_eff_target,
            target_name=_eff_target,
            other_names=_eff_other_names,
        )
        gate_user_text = (
            resolved_runtime.effective_user_text
            or resolved_runtime.original_user_text
            or (content(message) if message is not None else "")
        )
        gate_context_lines = list(resolved_runtime.context_lines or [])
        sent: discord.Message | None = None
        if provisional_message is not None:
            try:
                sent = await self._send_followup_reply(
                    provisional_message,
                    reply,
                    runtime=resolved_runtime,
                    path="timeout_fallback",
                    user_text=gate_user_text,
                    bot_previous_text="",
                    context_lines=gate_context_lines,
                )
            except Exception as e:
                log.warning("followup timeout fallback reply failed; falling back to single final reply: %r", e)
                with contextlib.suppress(Exception):
                    await provisional_message.delete()
                sent = await self._send_reply(
                    message,
                    reply,
                    is_direct=is_direct,
                    runtime=resolved_runtime,
                    path="timeout_fallback",
                    user_text=gate_user_text,
                    bot_previous_text="",
                    context_lines=gate_context_lines,
                    on_violation="adopt",
                )
        else:
            sent = await self._send_reply(
                message,
                reply,
                is_direct=is_direct,
                runtime=resolved_runtime,
                path="timeout_fallback",
                user_text=gate_user_text,
                bot_previous_text="",
                context_lines=gate_context_lines,
                on_violation="adopt",
            )
        if sent is not None:
            self._append_sent_message(sent)
        return sent

    def _sanitize_contextual_reply(
        self,
        message: discord.Message,
        runtime: MessageRuntime,
        reply: str,
        *,
        bot_user_id: int | None,
    ) -> str:
        eff_target = (
            runtime.author_display_name
            or (display_name(message) if message is not None else "")
            or runtime.author_name
            or "ユーザー"
        ).strip()
        raw_author_name = getattr(getattr(message, "author", None), "name", "").strip()
        eff_other_names = {
            spk
            for line in (runtime.context_lines or [])
            if (spk := _extract_speaker_from_context_line(line)) and spk != eff_target
        }
        if raw_author_name and raw_author_name != eff_target:
            eff_other_names.add(raw_author_name)
        return sanitize_generated_reply(
            reply,
            bot_user_id=bot_user_id,
            replacement_name=eff_target,
            target_name=eff_target,
            other_names=eff_other_names,
        )

    async def _send_contextual_reaction(
        self,
        message: discord.Message,
        runtime: MessageRuntime | None = None,
        incoming_emotion_scores: dict[str, float] | None = None,
        *,
        force_response: bool = False,
    ) -> None:
        resolved_runtime = runtime or await self._get_or_build_runtime(message)
        if resolved_runtime is None:
            release_force_next_reply_inflight(self, channel_id(message), message, reason="runtime_none")
            return

        cid = channel_id(message)
        primary_cid = cfg_primary_channel_id(0)
        is_primary = primary_cid > 0 and (cid == primary_cid or _get_channel_kind(message) == "primary")

        bot_user_id = resolved_runtime.bot_user_id or (getattr(getattr(self, "bot", None), "user", None) and getattr(self.bot.user, "id", None))
        is_direct = bool(force_response)
        if not is_direct and bot_user_id is not None:
            with contextlib.suppress(Exception):
                is_direct = await _is_force_response_trigger(message, bot_user_id)

        umigame_running = cid is not None and cid in self.umigame_states

        if getattr(resolved_runtime, "is_twenty_doors_reply", False):
            handled = await self._handle_active_20doors_message(message, resolved_runtime)
            if handled:
                release_force_next_reply_inflight(self, cid, message, reason="active_20doors_handled")
                return

        if umigame_running:
            if not getattr(resolved_runtime, "is_umigame_reply", False):
                release_force_next_reply_inflight(self, cid, message, reason="active_umigame_unrelated")
                return
            handled = await self._handle_active_umigame_message(message, resolved_runtime)
            if handled:
                release_force_next_reply_inflight(self, cid, message, reason="active_umigame_handled")
                return
        else:
            if await self._handle_time(message, resolved_runtime, is_direct=is_direct):
                release_force_next_reply_inflight(self, cid, message, reason="time_reply_not_sent")
                return
            if await self._handle_weather(message, resolved_runtime, is_direct=is_direct):
                release_force_next_reply_inflight(self, cid, message, reason="weather_reply_not_sent")
                return

        pre_last_assistant_text = await _find_last_assistant_message_text(
            message,
            bot_user_id=resolved_runtime.bot_user_id,
            cache=self.channel_context_cache,
        )
        research_decision = dict(getattr(resolved_runtime, "reply_research_decision", {}) or {})
        needs_research = self._should_use_research_reply(research_decision)
        t0_flow = time.monotonic()
        try:
            flow = await _check_context_flow(
                message,
                resolved_runtime.context_lines,
                latest_user_text=resolved_runtime.effective_user_text,
                last_assistant_text=pre_last_assistant_text,
            )
        finally:
            record_turn_budget_call("context_flow", time.monotonic() - t0_flow)

        # このターンで実際に触った utility tier だけを解放し、main tier のVRAMを空ける。
        # ただし直後の事前分析（Pre-reply Analyzer）で使用される OLLAMA_MIDDLE_MODEL は
        # 早期アンロードによる直後の再ロード待機（約12秒）を防止するため、ここでの解放対象から除外する。
        middle_model = str(cfg("OLLAMA_MIDDLE_MODEL", "") or "").strip()
        should_release_configured = cfg_bool("OLLAMA_RELEASE_CONFIGURED_UTILITY_MODELS_BEFORE_REPLY", False)
        _models_to_release = {
            str(m).strip()
            for m in getattr(resolved_runtime, "utility_models_used", set())
            if str(m).strip() and (not middle_model or str(m).strip() != middle_model)
        }
        if should_release_configured:
            _classifier_model = str(cfg("OLLAMA_CLASSIFIER_MODEL", "") or "").strip()
            if _classifier_model and _classifier_model != middle_model:
                _models_to_release.add(_classifier_model)
        for _m in _models_to_release:
            await release_ollama_model(
                _m,
                timeout_sec=max(cfg_float("OLLAMA_UTILITY_RELEASE_TIMEOUT_SEC", 2.0), 0.2),
            )
        del _models_to_release

        middle_model_released = False

        async def _release_middle_model_if_needed() -> None:
            nonlocal middle_model_released
            if middle_model_released:
                return
            middle_model_released = True
            if middle_model and (
                should_release_configured
                or middle_model in getattr(resolved_runtime, "utility_models_used", set())
            ):
                await release_ollama_model(
                    middle_model,
                    timeout_sec=max(cfg_float("OLLAMA_UTILITY_RELEASE_TIMEOUT_SEC", 2.0), 0.2),
                )

        try:
            try:
                if flow == "BREAK":
                    log.info("Topic break detected: sending off-topic/unclear message to LLM.")
                    if needs_research:
                        prompt, last_assistant_text, intent_info = await self._build_research_break_base_prompt(
                            message,
                            resolved_runtime,
                            incoming_emotion_scores=incoming_emotion_scores,
                        )
                        last_assistant_text = pre_last_assistant_text or last_assistant_text
                        reply = ""
                    else:
                        prompt, reply, last_assistant_text, intent_info = await self._generate_break_reply(
                            message,
                            resolved_runtime,
                            incoming_emotion_scores=incoming_emotion_scores,
                            skip_model=False,
                            allow_unclear_intent_fallback=True,
                        )
                    if pre_last_assistant_text and not last_assistant_text:
                        last_assistant_text = pre_last_assistant_text
                    handled_message_ids: list[int] = []
                    context_lines = resolved_runtime.context_lines
                    spontaneous_source = str(intent_info.get("spontaneous_source") or "").strip()
                else:
                    prompt, reply, last_assistant_text, intent_info, handled_message_ids, context_lines = await self._generate_normal_reply(
                        message,
                        resolved_runtime,
                        incoming_emotion_scores=incoming_emotion_scores,
                        skip_model=needs_research,
                        allow_unclear_intent_fallback=not needs_research,
                    )
                    spontaneous_source = ""
            except ReplyModelTimeoutError as e:
                record_force_next_reply_failure_reason(self, cid, message, "model_timeout")
                if not should_send_timeout_fallback(
                    is_primary_channel=is_primary,
                    is_direct=is_direct,
                ):
                    log.warning(
                        "Reply skipped because model call timed out after retries channel=%s message=%s: %r",
                        cid,
                        getattr(message, "id", None),
                        e,
                    )
                    return
                log.warning(
                    "Model call timed out after retries; sending timeout fallback reply channel=%s message=%s is_primary=%s is_direct=%s: %r",
                    cid,
                    getattr(message, "id", None),
                    is_primary,
                    is_direct,
                    e,
                )
                self._append_current_user_message(resolved_runtime, message)
                await _release_middle_model_if_needed()
                await self._send_timeout_fallback_reply(
                    message,
                    resolved_runtime,
                    bot_user_id=bot_user_id,
                    is_direct=is_direct,
                )
                return

            self._append_current_user_message(resolved_runtime, message)

            if isinstance(intent_info, dict) and intent_info:
                existing_rt_intent = getattr(resolved_runtime, "intent_info", None)
                if not (
                    isinstance(existing_rt_intent, dict)
                    and existing_rt_intent.get("research_decision")
                    and not intent_info.get("research_decision")
                ):
                    if isinstance(getattr(resolved_runtime, "working_context", None), dict):
                        resolved_runtime.working_context["intent_info"] = intent_info
                    with contextlib.suppress(Exception):
                        setattr(resolved_runtime, "intent_info", intent_info)

            # Pre-reply Analyzer LLM の判定を尊重した調停（BAN-115）
            from front.discord.reply.reply_research_planner import reconcile_research_decision
            research_decision, needs_research = reconcile_research_decision(
                research_decision, intent_info
            )
            resolved_runtime.reply_research_decision = research_decision

            used_suppressed_fallback = False
            if isinstance(intent_info, dict) and intent_info.get("semantic_guard_reaction_fallback_used"):
                with contextlib.suppress(Exception):
                    setattr(resolved_runtime, "semantic_guard_reaction_fallback_used", True)

            async def _generate_suppressed_fallback_reply(prompt_suffix: str = "") -> str:
                user_raw_text = resolved_runtime.effective_user_text or resolved_runtime.original_user_text or content(message)
                should_think_fn = getattr(self, "_should_enable_adaptive_thinking", None)
                adaptive_think = should_think_fn(intent_info, user_text=user_raw_text) if callable(should_think_fn) else False
                think_override = True if adaptive_think else None
                is_think = bool(adaptive_think or cfg_bool("OLLAMA_MAIN_MODEL_THINK", False))

                reply_system = self._reply_system_prompt()
                clean_fn = getattr(self, "_clean_duplicate_prompt_instructions", None)
                effective_prompt = f"{prompt}{prompt_suffix}" if prompt_suffix else prompt
                cleaned_prompt = clean_fn(effective_prompt, reply_system) if callable(clean_fn) else effective_prompt
                num_predict_fn = getattr(self, "_reply_num_predict", None)
                num_predict_val = (
                    num_predict_fn(
                        intent_info=intent_info,
                        prompt_text=cleaned_prompt,
                        system_prompt=reply_system,
                        think=is_think,
                    )
                    if callable(num_predict_fn)
                    else 256
                )
                call_fn = getattr(self, "_call_reply_model_or_fallback", None)
                if callable(call_fn):
                    return await call_fn(
                        message,
                        cleaned_prompt,
                        system_prompt=reply_system,
                        images=resolved_runtime.media.images,
                        num_predict=num_predict_val,
                        think_override=think_override,
                    )
                return await self._call_with_typing(
                    message,
                    cleaned_prompt,
                    images=resolved_runtime.media.images,
                    system_prompt=reply_system,
                    num_predict=num_predict_val,
                    think=is_think,
                )

            if not needs_research and not reply:
                log.info("[RESEARCH_PLANNER] Falling back to standard reply generation after research suppression")
                used_suppressed_fallback = True
                reply = await _generate_suppressed_fallback_reply()

            provisional_message: discord.Message | None = None
            research_result: dict[str, Any] | None = None
            if needs_research:
                provisional_text = (
                    str(research_decision.get("provisional_reply", "")).strip()
                    if cfg_bool("REPLY_RESEARCH_PROVISIONAL_ENABLED", False)
                    else ""
                )
                if provisional_text:
                    try:
                        provisional_message = await self._send_provisional_reply(message, provisional_text, is_direct=is_direct)
                    except Exception as e:
                        log.warning("provisional reply failed; falling back to single final reply: %r", e)
                        report_error("research_events.provisional_reply_fallback", e)

                research_context = self._build_research_context_text(resolved_runtime)
                t0_res = time.monotonic()
                try:
                    research_result, _ = await self._resolve_research_with_deepdive(
                        message, resolved_runtime, research_decision, research_context
                    )
                finally:
                    record_turn_budget_call("research_dispatch", time.monotonic() - t0_res)
                if cid is not None:
                    self._store_channel_research_cache(cid, research_result)

                try:
                    reply = await self._generate_research_backed_reply(
                        message,
                        resolved_runtime,
                        base_prompt=prompt,
                        last_assistant_text=last_assistant_text,
                        intent_info=intent_info,
                        research_decision=research_decision,
                        research_result=research_result,
                    )
                except ReplyModelTimeoutError as e:
                    record_force_next_reply_failure_reason(self, cid, message, "research_model_timeout")
                    if not should_send_timeout_fallback(
                        is_primary_channel=is_primary,
                        is_direct=is_direct,
                    ):
                        log.warning(
                            "Research reply skipped because model call timed out after retries channel=%s message=%s: %r",
                            cid,
                            getattr(message, "id", None),
                            e,
                        )
                        if provisional_message is not None:
                            with contextlib.suppress(Exception):
                                await provisional_message.delete()
                        return
                    log.warning(
                        "Research model call timed out after retries; sending timeout fallback reply channel=%s message=%s is_primary=%s is_direct=%s: %r",
                        cid,
                        getattr(message, "id", None),
                        is_primary,
                        is_direct,
                        e,
                    )
                    await self._send_timeout_fallback_reply(
                        message,
                        resolved_runtime,
                        bot_user_id=bot_user_id,
                        provisional_message=provisional_message,
                        is_direct=is_direct,
                    )
                    return
            else:
                apply_retry_fn = getattr(self, "_apply_retry_guards", None)
                if callable(apply_retry_fn):
                    if turn_budget_exceeded():
                        log.info(
                            "[TURN_BUDGET] skipping retry_guards in contextual reaction due to exceeded turn budget breakdown=%s",
                            format_turn_budget_breakdown(),
                        )
                        record_turn_budget_skip("retry_guards")
                    else:
                        with turn_budget_call_scope("retry_guards"):
                            reply = await apply_retry_fn(
                                message,
                                prompt=prompt,
                                reply=reply,
                                last_assistant_text=last_assistant_text,
                                intent_info=intent_info,
                                runtime=resolved_runtime,
                            )

            reply = self._sanitize_contextual_reply(
                message,
                resolved_runtime,
                reply,
                bot_user_id=bot_user_id,
            )

            if should_skip_unknown_reply(
                reply,
                user_text=resolved_runtime.original_user_text,
                is_primary_channel=is_primary,
                is_direct=is_direct,
            ):
                log.info(
                    "%s skipped because assistant expressed unknown/incomprehension: %r (message_id=%s)",
                    "Research reply" if needs_research else "Reply",
                    reply,
                    getattr(message, "id", None),
                )
                record_force_next_reply_failure_reason(self, cid, message, "skipped_unknown_reply")
                if provisional_message is not None:
                    with contextlib.suppress(Exception):
                        await provisional_message.delete()
                return
            elif looks_like_unknown_or_incomprehension_reply(reply, user_text=resolved_runtime.original_user_text):
                if resolved_runtime.matched_subject_member or resolved_runtime.recalled_topic_memories:
                    cleaned_r = sanitize_unknown_denial_for_known_subject(reply)
                    if cleaned_r != reply:
                        reply = cleaned_r
                        log.info(
                            "Sanitized unknown denial in %s for known topic/member: %r",
                            "research reply" if needs_research else "reply",
                            reply,
                        )
                log.info(
                    "%s retained despite unknown expression due to primary/direct exception (is_primary=%s, is_direct=%s): %r (message_id=%s)",
                    "Research reply" if needs_research else "Reply",
                    is_primary,
                    is_direct,
                    reply,
                    getattr(message, "id", None),
                )

            if umigame_running and _looks_like_umigame_clear(reply) and cid is not None:
                puzzle = self.umigame_states.pop(cid, None)
                if puzzle:
                    reply = f"{reply}{_build_umigame_clear_append_message(str(puzzle.get('answer', '') or ''))}"

            gate_user_text = (
                resolved_runtime.effective_user_text
                or resolved_runtime.original_user_text
                or content(message)
            )
            gate_context_lines = list(context_lines or resolved_runtime.context_lines or [])
            gate_bot_previous_text = last_assistant_text or ""

            async def _call_research_gen_for_gate(delib_note: str = "") -> str:
                gen_fn = self._generate_research_backed_reply
                try:
                    sig = inspect.signature(gen_fn)
                    accepts_delib = "delib_correction" in sig.parameters or any(
                        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                    )
                except (ValueError, TypeError):
                    accepts_delib = False
                if accepts_delib and delib_note:
                    return await gen_fn(
                        message,
                        resolved_runtime,
                        base_prompt=prompt,
                        last_assistant_text=last_assistant_text,
                        intent_info=intent_info,
                        research_decision=research_decision,
                        research_result=research_result or {},
                        delib_correction=delib_note,
                    )
                return await gen_fn(
                    message,
                    resolved_runtime,
                    base_prompt=f"{prompt}{delib_note}" if delib_note else prompt,
                    last_assistant_text=last_assistant_text,
                    intent_info=intent_info,
                    research_decision=research_decision,
                    research_result=research_result or {},
                )

            def _post_sanitize_retry(raw_retry: str) -> str:
                if not str(raw_retry or "").strip():
                    return ""
                sanitized_retry = self._sanitize_contextual_reply(
                    message,
                    resolved_runtime,
                    raw_retry,
                    bot_user_id=bot_user_id,
                )
                if looks_like_unknown_or_incomprehension_reply(
                    sanitized_retry,
                    user_text=resolved_runtime.original_user_text,
                ) and (resolved_runtime.matched_subject_member or resolved_runtime.recalled_topic_memories):
                    sanitized_retry = sanitize_unknown_denial_for_known_subject(sanitized_retry)
                return sanitized_retry

            gate_path: str
            gate_regenerate_fn: Callable[..., Awaitable[str]] | None
            gate_on_violation: str

            if used_suppressed_fallback:
                gate_path = "suppressed_fallback"
                gate_on_violation = "reaction"

                async def _regenerate_suppressed_reply(delib_correction: str = "") -> str:
                    raw_retry = await _generate_suppressed_fallback_reply(prompt_suffix=delib_correction)
                    if not str(raw_retry or "").strip():
                        return ""
                    apply_retry_inner = getattr(self, "_apply_retry_guards", None)
                    if callable(apply_retry_inner):
                        if turn_budget_exceeded():
                            record_turn_budget_skip("retry_guards")
                        else:
                            retry_prompt_full = f"{prompt}{delib_correction}" if delib_correction else prompt
                            raw_retry = await apply_retry_inner(
                                message,
                                prompt=retry_prompt_full,
                                reply=raw_retry,
                                last_assistant_text=last_assistant_text,
                                intent_info=intent_info,
                                runtime=resolved_runtime,
                            )
                    return _post_sanitize_retry(raw_retry)

                gate_regenerate_fn = _regenerate_suppressed_reply
            elif flow == "BREAK":
                gate_path = "break"
                gate_on_violation = "adopt"

                async def _regenerate_break_reply(delib_correction: str = "") -> str:
                    if needs_research:
                        raw_retry = await _call_research_gen_for_gate(delib_correction)
                    else:
                        _, raw_retry, _, _ = await self._generate_break_reply(
                            message,
                            resolved_runtime,
                            incoming_emotion_scores=incoming_emotion_scores,
                            skip_model=False,
                            allow_unclear_intent_fallback=True,
                        )
                        apply_retry_inner = getattr(self, "_apply_retry_guards", None)
                        if callable(apply_retry_inner):
                            if turn_budget_exceeded():
                                record_turn_budget_skip("retry_guards")
                            else:
                                raw_retry = await apply_retry_inner(
                                    message,
                                    prompt=prompt,
                                    reply=raw_retry,
                                    last_assistant_text=last_assistant_text,
                                    intent_info=intent_info,
                                    runtime=resolved_runtime,
                                )
                    return _post_sanitize_retry(raw_retry)

                gate_regenerate_fn = _regenerate_break_reply
            elif needs_research:
                gate_path = "research"
                gate_on_violation = "adopt"

                async def _regenerate_research_reply(delib_correction: str = "") -> str:
                    raw_retry = await _call_research_gen_for_gate(delib_correction)
                    return _post_sanitize_retry(raw_retry)

                gate_regenerate_fn = _regenerate_research_reply
            else:
                gate_path = "normal"
                gate_on_violation = "reaction"
                build_normal_regen = getattr(self, "_build_normal_semantic_regenerate_fn", None)
                raw_normal_regen = (
                    build_normal_regen(
                        message,
                        resolved_runtime,
                        prompt=prompt,
                        intent_info=intent_info,
                    )
                    if callable(build_normal_regen)
                    else None
                )

                async def _regenerate_normal_reply(delib_correction: str = "") -> str:
                    if callable(raw_normal_regen):
                        raw_retry = await raw_normal_regen(delib_correction)
                    else:
                        raw_retry = await _generate_suppressed_fallback_reply(prompt_suffix=delib_correction)
                    if not str(raw_retry or "").strip():
                        return ""
                    apply_retry_inner = getattr(self, "_apply_retry_guards", None)
                    if callable(apply_retry_inner):
                        if turn_budget_exceeded():
                            record_turn_budget_skip("retry_guards")
                        else:
                            retry_prompt_full = f"{prompt}{delib_correction}" if delib_correction else prompt
                            raw_retry = await apply_retry_inner(
                                message,
                                prompt=retry_prompt_full,
                                reply=raw_retry,
                                last_assistant_text=last_assistant_text,
                                intent_info=intent_info,
                                runtime=resolved_runtime,
                            )
                    return _post_sanitize_retry(raw_retry)

                gate_regenerate_fn = _regenerate_normal_reply

            if provisional_message is not None:
                try:
                    sent = await self._send_followup_reply(
                        provisional_message,
                        reply,
                        runtime=resolved_runtime,
                        path=gate_path,
                        user_text=gate_user_text,
                        bot_previous_text=gate_bot_previous_text,
                        context_lines=gate_context_lines,
                        intent_info=intent_info,
                    )
                except Exception as e:
                    log.warning("followup reply failed; falling back to single final reply: %r", e)
                    report_error("research_events.followup_reply_fallback", e)
                    sent = await self._send_reply(
                        message,
                        reply,
                        is_direct=is_direct,
                        runtime=resolved_runtime,
                        path=gate_path,
                        user_text=gate_user_text,
                        bot_previous_text=gate_bot_previous_text,
                        context_lines=gate_context_lines,
                        regenerate_fn=gate_regenerate_fn,
                        on_violation=gate_on_violation,
                        intent_info=intent_info,
                    )
            else:
                sent = await self._send_reply(
                    message,
                    reply,
                    is_direct=is_direct,
                    runtime=resolved_runtime,
                    path=gate_path,
                    user_text=gate_user_text,
                    bot_previous_text=gate_bot_previous_text,
                    context_lines=gate_context_lines,
                    regenerate_fn=gate_regenerate_fn,
                    on_violation=gate_on_violation,
                    intent_info=intent_info,
                )
            if sent is None:
                if getattr(resolved_runtime, "semantic_guard_reaction_fallback_used", False):
                    log.info(
                        "%s fell back to reaction via send gate channel=%s message_id=%s",
                        "research reply" if needs_research else "reply",
                        cid,
                        getattr(message, "id", None),
                    )
                    record_force_next_reply_failure_reason(self, cid, message, "send_gate_reaction_fallback")
                else:
                    log.info(
                        "%s was dropped as stale channel=%s message_id=%s",
                        "research reply" if needs_research else "reply",
                        cid,
                        getattr(message, "id", None),
                    )
                    record_force_next_reply_failure_reason(self, cid, message, "send_dropped")
                if provisional_message is not None:
                    with contextlib.suppress(Exception):
                        await provisional_message.delete()
                return
            consume_force_next_reply_on_sent(self, cid, message)
            self._append_sent_message(sent)
            raw_runtime_asst = getattr(resolved_runtime, "assistant_text", "")
            sent_content = getattr(sent, "content", None)
            final_sent_reply = (
                raw_runtime_asst.strip()
                if isinstance(raw_runtime_asst, str) and raw_runtime_asst.strip()
                else (
                    sent_content.strip()
                    if isinstance(sent_content, str) and sent_content.strip()
                    else reply
                )
            )
            resolved_runtime.assistant_text = final_sent_reply

            bg_research_result: dict[str, Any] | None = research_result
            if not needs_research:
                salvaged_res: dict[str, Any] | None = getattr(resolved_runtime, "salvaged_research_result", None)
                if not salvaged_res and isinstance(intent_info, dict):
                    salvaged_res = intent_info.get("salvaged_research_result")
                bg_research_result = salvaged_res

            async def _bg_summary_task() -> None:
                delay_sec = max(cfg_float("MEMORY_EXTRACTION_INITIAL_DELAY_SEC", 3.0), 0.1)
                await asyncio.sleep(delay_sec)
                bg_lock = getattr(self, "_bg_llm_lock", None)
                if bg_lock is not None:
                    async with bg_lock:
                        await self._store_and_update_summary(
                            message,
                            sent,
                            runtime=resolved_runtime,
                            context_lines=context_lines,
                            assistant_text=final_sent_reply,
                            incoming_emotion_scores=incoming_emotion_scores,
                            spontaneous_source=spontaneous_source,
                            research_result=bg_research_result,
                            episode_context=intent_info,
                        )
                else:
                    await self._store_and_update_summary(
                        message,
                        sent,
                        runtime=resolved_runtime,
                        context_lines=context_lines,
                        assistant_text=final_sent_reply,
                        incoming_emotion_scores=incoming_emotion_scores,
                        spontaneous_source=spontaneous_source,
                        research_result=bg_research_result,
                        episode_context=intent_info,
                    )

            _bg_task = asyncio.create_task(_bg_summary_task())
            _bg_error_site = (
                "research_events._bg_summary_task_research"
                if needs_research
                else "research_events._bg_summary_task_regular"
            )

            def _on_summary_done(t: asyncio.Task[Any]) -> None:
                if t.cancelled():
                    return
                exc = t.exception()
                if exc:
                    log.warning("_store_and_update_summary failed in background: %r", exc)
                    report_error(_bg_error_site, exc)

            _bg_task.add_done_callback(_on_summary_done)
        except asyncio.CancelledError:
            record_force_next_reply_failure_reason(self, cid, message, "cancelled")
            raise
        except Exception as exc:
            record_force_next_reply_failure_reason(self, cid, message, f"exception:{type(exc).__name__}")
            raise
        finally:
            release_force_next_reply_inflight(self, cid, message, reason="not_sent")
            await _release_middle_model_if_needed()
