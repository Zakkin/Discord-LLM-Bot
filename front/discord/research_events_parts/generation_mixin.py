"""返信前リサーチの文脈・プロンプト構築・暫定返信・リサーチ根拠返信生成を担当するMixin。"""
import contextlib
import logging
from typing import Any

import discord

from front.discord.common.bot_identity import resolve_bot_identity
from front.discord.common.discord_helpers import author_id, display_name
from front.discord.utils import strip_discord_mentions
from lib.text_utils import extract_urls
from ollama_bot.common.ollama_helpers import (
    looks_like_abnormal_assistant_reply,
    looks_like_parrot_reply,
    sanitize_generated_reply,
    truncate_text,
)
from ollama_bot.ollama_chat_.ollama_chat_texts import build_research_grounded_reply_prompt
from ollama_bot.common.config_helpers import cfg, cfg_bool, cfg_int
from ollama_bot.ollama_chat_.ollama_chat_types import MessageRuntime
from front.discord.turn_budget import (
    format_turn_budget_breakdown,
    record_turn_budget_skip,
    turn_budget_call_scope,
    turn_budget_exceeded,
)
from harness.agent.prompt_parser.prompt_manager.research_prompts import (
    append_research_citations as _append_research_citations_fn,
    build_research_context_text,
    build_research_reply_base_prompt,
    build_research_break_base_prompt_text,
)
from front.discord.research_events_parts.base import _ResearchPartsBase
from front.discord.research_events_parts.retry_prompts import (
    _build_consultation_solution_retry_prompt,
    _build_contextual_reaction_retry_prompt,
    _build_research_conversation_retry_prompt,
    _build_topic_opinion_retry_prompt,
    _looks_like_consultation_evasion_or_lecture,
    _looks_like_meta_search_failure_report,
    _looks_like_raw_research_dump,
    _looks_like_topic_opinion_evasion_reply,
)

log = logging.getLogger("ollama_bot.ollama_chat")


class _ResearchGenerationMixin(_ResearchPartsBase):
    def _build_research_context_text(self, runtime: MessageRuntime) -> str:
        clean_lines = [
            line for line in (runtime.context_lines or [])
            if not (line.startswith("System:") or "内心のメモ:" in line or line.startswith("system:"))
        ]
        return build_research_context_text(
            context_lines=clean_lines,
            effective_user_text=runtime.effective_user_text or "",
            original_user_text=runtime.original_user_text or "",
        )

    def _build_research_reply_base_prompt(
        self,
        runtime: MessageRuntime,
        *,
        message: discord.Message | None = None,
        last_assistant_text: str = "",
        intent_info: dict[str, Any] | None = None,
        topic_break: bool = False,
    ) -> str:
        raw_user_text = (
            runtime.effective_user_text
            or runtime.original_user_text
            or runtime.media.analysis_text
            or "（本文なし）"
        ).strip()
        user_text_for_prompt = strip_discord_mentions(raw_user_text).strip() or raw_user_text

        bot_ident = resolve_bot_identity(bot=getattr(self, "bot", None), message=message)
        primary_name = bot_ident.primary_name
        bot_user_id = runtime.bot_user_id or (getattr(getattr(self, "bot", None), "user", None) and getattr(self.bot.user, "id", None))
        target_name = (
            runtime.author_display_name
            or (display_name(message) if message is not None else "")
            or runtime.author_name
            or "ユーザー"
        )

        eff_intent_info = dict(intent_info or {})
        if isinstance(getattr(runtime, "working_context", None), dict):
            wc_topic = str(runtime.working_context.get("current_thread_topic") or "").strip()
            if wc_topic and wc_topic not in ("雑談", "general", "不明") and not eff_intent_info.get("topic_origin"):
                eff_intent_info["topic_origin"] = wc_topic

        ctx_lines = list(runtime.context_lines) if getattr(runtime, "context_lines", None) else None
        try:
            return build_research_reply_base_prompt(
                user_text_for_prompt=user_text_for_prompt,
                target_name=target_name,
                bot_primary_name=primary_name,
                bot_user_id=bot_user_id,
                topic_break=topic_break,
                last_assistant_text=last_assistant_text,
                intent_info=eff_intent_info,
                media_prompt_parts=list(runtime.media.prompt_parts) if runtime.media.prompt_parts else None,
                context_lines=ctx_lines,
            )
        except TypeError:
            return build_research_reply_base_prompt(
                user_text_for_prompt=user_text_for_prompt,
                target_name=target_name,
                bot_primary_name=primary_name,
                bot_user_id=bot_user_id,
                topic_break=topic_break,
                last_assistant_text=last_assistant_text,
                intent_info=eff_intent_info,
                media_prompt_parts=list(runtime.media.prompt_parts) if runtime.media.prompt_parts else None,
            )

    async def _build_research_break_base_prompt(
        self,
        message: discord.Message,
        runtime: MessageRuntime,
        *,
        incoming_emotion_scores: dict[str, float] | None = None,
    ) -> tuple[str, str, dict[str, Any]]:
        raw_user_text = (
            runtime.effective_user_text
            or runtime.original_user_text
            or runtime.media.analysis_text
            or "（本文なし）"
        ).strip()
        user_text_for_prompt = strip_discord_mentions(raw_user_text).strip() or raw_user_text

        bot_ident = resolve_bot_identity(bot=getattr(self, "bot", None), message=message)
        primary_name = bot_ident.primary_name
        bot_user_id = runtime.bot_user_id or (getattr(getattr(self, "bot", None), "user", None) and getattr(self.bot.user, "id", None))
        target_name = (
            runtime.author_display_name
            or (display_name(message) if message is not None else "")
            or runtime.author_name
            or "ユーザー"
        )

        prompt = build_research_break_base_prompt_text(
            user_text_for_prompt=user_text_for_prompt,
            target_name=target_name,
            bot_primary_name=primary_name,
            bot_user_id=bot_user_id,
        )

        core_beliefs: list[str] = []
        get_core_beliefs = getattr(self, "_get_core_beliefs_for_prompt", None)
        if callable(get_core_beliefs):
            with contextlib.suppress(Exception):
                core_beliefs = await get_core_beliefs(message)
        if core_beliefs:
            from harness.agent.prompt_parser.prompt_manager.budget import format_core_beliefs_for_prompt
            target_uid = author_id(message)
            target_aliases: list[str] = []
            if target_uid is not None:
                try:
                    from harness.agent.memory_manager.user_identity_resolver import get_user_aliases_from_store
                    target_aliases = await get_user_aliases_from_store(
                        target_uid,
                        guild=getattr(message, "guild", None),
                        memory_store=getattr(self, "memory_store", None),
                    )
                except Exception:
                    pass
            belief_lines = format_core_beliefs_for_prompt(
                core_beliefs,
                current_user_name=target_name,
                aliases=target_aliases,
                target_user_id=target_uid,
            )
            if belief_lines:
                prompt = "\n".join([prompt, *belief_lines])

        social_guidance = ""
        get_social_guidance = getattr(self, "_get_current_reply_social_guidance", None)
        if callable(get_social_guidance):
            with contextlib.suppress(Exception):
                social_guidance = await get_social_guidance(runtime, incoming_emotion_scores)
        prepend_social_guidance = getattr(self, "_prepend_social_guidance_to_prompt", None)
        if social_guidance and callable(prepend_social_guidance):
            prompt = prepend_social_guidance(prompt, social_guidance)

        intent_info = {
            "intent": "request",
            "target_is_ai": False,
            "should_clarify": False,
            "spontaneous_source": "",
        }
        return prompt, "", intent_info

    def _append_research_citations(self, reply: str, research_result: dict[str, Any] | None) -> str:
        return _append_research_citations_fn(reply, research_result)

    def _default_research_provisional_text(self, decision: dict[str, Any] | None = None) -> str:
        if not cfg_bool("REPLY_RESEARCH_PROVISIONAL_ENABLED", False):
            return ""
        payload = dict(decision or {})
        if bool(payload.get("url_present")):
            return str(
                cfg("REPLY_RESEARCH_PROVISIONAL_URL_REPLY", "その先を少し見てくる。") or "その先を少し見てくる。"
            ).strip()
        if bool(payload.get("x_timeline_flag")):
            return str(
                cfg("REPLY_RESEARCH_PROVISIONAL_X_TIMELINE_REPLY", "今のXを少し見てくる。")
                or "今のXを少し見てくる。"
            ).strip()
        if bool(payload.get("recency_flag")):
            return str(
                cfg("REPLY_RESEARCH_PROVISIONAL_RECENCY_REPLY", "今の情報を少し見てくる。")
                or "今の情報を少し見てくる。"
            ).strip()
        if bool(payload.get("unknown_term_flag")):
            return str(
                cfg("REPLY_RESEARCH_PROVISIONAL_UNKNOWN_REPLY", "そこは少し確認してくる。")
                or "そこは少し確認してくる。"
            ).strip()
        return str(cfg("REPLY_RESEARCH_PROVISIONAL_REPLY", "少し調べてから返す。") or "少し調べてから返す。").strip()

    def _finalize_research_provisional_text(
        self,
        text: object,
        *,
        user_text: str,
        decision: dict[str, Any] | None = None,
    ) -> str:
        raw_text = str(text or "").strip()
        if raw_text.upper() == "SKIP":
            return "SKIP"

        cleaned = truncate_text(raw_text, max(cfg_int("REPLY_PROVISIONAL_MAX_CHARS", 40), 10))
        if not cleaned:
            return self._default_research_provisional_text(decision)
        if looks_like_abnormal_assistant_reply(cleaned):
            return self._default_research_provisional_text(decision)
        if looks_like_parrot_reply(user_text, cleaned):
            return self._default_research_provisional_text(decision)
        return cleaned

    def _choose_research_provisional_text(
        self,
        *,
        model_result: dict[str, Any],
        base_decision: dict[str, Any],
        user_text: str,
    ) -> str:
        if not cfg_bool("REPLY_RESEARCH_PROVISIONAL_ENABLED", False):
            return ""
        model_text = str(model_result.get("provisional_reply") or "").strip()
        if model_text.upper() == "SKIP":
            candidate = "SKIP"
        elif cfg_bool("REPLY_RESEARCH_USE_MODEL_PROVISIONAL", False) and model_text:
            candidate = model_text
        else:
            candidate = str(base_decision.get("provisional_reply") or "")
        return self._finalize_research_provisional_text(
            candidate,
            user_text=user_text,
            decision=base_decision,
        )

    def _research_reply_num_predict(self) -> int | None:
        base = cfg_int("OLLAMA_REPLY_NUM_PREDICT", 128)
        reply_num_predict = getattr(self, "_reply_num_predict", None)
        if callable(reply_num_predict):
            with contextlib.suppress(Exception):
                resolved = reply_num_predict()
                if resolved is not None:
                    base = int(resolved)
        configured = cfg_int("REPLY_RESEARCH_NUM_PREDICT", 384)
        value = max(base, configured)
        return value if value > 0 else None

    async def _generate_research_backed_reply(
        self,
        message: discord.Message,
        runtime: MessageRuntime,
        *,
        base_prompt: str,
        last_assistant_text: str,
        intent_info: dict[str, Any],
        research_decision: dict[str, Any],
        research_result: dict[str, Any],
        delib_correction: str = "",
    ) -> str:
        if self._is_research_result_insufficient(research_result):
            # ユーザーが自然な会話・質問をしている場合（URL単体貼り付けや「URL確認して」等の明示的URL調査命令でない場合）、
            # 機械的な「404で取れなかった」定型文を即時返信せず、手元の会話コンテキストで通常推論を試みる
            user_text_val = str(runtime.original_user_text or "").strip()
            explicit_url_command = any(kw in user_text_val.lower() for kw in ("url", "リンク", "このサイト", "そのサイト", "記事見て", "ページ見て"))
            if not explicit_url_command and not bool(extract_urls(user_text_val)):
                log.info("research result insufficient but user text is conversational (%r); falling back to LLM context reply", user_text_val)
                try:
                    # 空の調査結果として扱い、通常のプロンプト生成でキャラクターとしての返答を生成
                    research_result["summary"] = ""
                    research_result["error"] = ""
                    # 以下の通常の prompt 構築・LLM呼び出しフローをそのまま続行
                except Exception as e:
                    log.warning("conversational fallback after research failure failed: %r", e)
                    return self._build_research_failure_reply(research_decision, research_result)
            else:
                return self._build_research_failure_reply(research_decision, research_result)

        research_mode = self._normalize_research_mode(
            research_result.get("mode") or research_decision.get("mode"),
            fallback="simple_search",
        )

        research_base_prompt = self._build_research_reply_base_prompt(
            runtime,
            message=message,
            last_assistant_text=last_assistant_text,
            intent_info=intent_info,
            topic_break="直前の流れとは別話題" in str(base_prompt or ""),
        )
        prompt = build_research_grounded_reply_prompt(
            base_prompt=research_base_prompt or base_prompt,
            research_summary=str(research_result.get("summary") or ""),
            research_query=str(research_result.get("query") or research_decision.get("query") or ""),
            research_mode=research_mode,
            rule_reason=str(research_decision.get("reason") or ""),
            recency_flag=bool(research_decision.get("recency_flag")),
            source_request=bool(research_decision.get("source_request")),
            unknown_term_flag=bool(research_decision.get("unknown_term_flag")),
            used_browser=bool(research_result.get("used_browser")),
            confidence=float(research_result.get("confidence") or 0.0),
            sources=list(research_result.get("sources") or []),
        )
        if delib_correction:
            prompt = f"{prompt}{delib_correction}"
        try:
            call_fn = getattr(self, "_call_reply_model_or_fallback", None)
            if callable(call_fn):
                reply = await call_fn(
                    message,
                    prompt,
                    system_prompt=self._reply_system_prompt(),
                    images=runtime.media.images,
                    num_predict=self._research_reply_num_predict(),
                )
            else:
                reply = await self._call_with_typing(
                    message,
                    prompt,
                    system_prompt=self._reply_system_prompt(),
                    images=runtime.media.images,
                    num_predict=self._research_reply_num_predict(),
                )
        except Exception:
            if research_mode == "img_thread":
                return self._build_img_thread_direct_reply(research_result)
            raise
        if turn_budget_exceeded():
            log.info(
                "[TURN_BUDGET] skipping retry_guards in research reply due to exceeded turn budget breakdown=%s",
                format_turn_budget_breakdown(),
            )
            record_turn_budget_skip("retry_guards")
        else:
            with turn_budget_call_scope("retry_guards"):
                reply = await self._apply_retry_guards(
                    message,
                    prompt=prompt,
                    reply=reply,
                    last_assistant_text=last_assistant_text,
                    intent_info=intent_info,
                    runtime=runtime,
                )
        bot_user_id = runtime.bot_user_id or (getattr(getattr(self, "bot", None), "user", None) and getattr(self.bot.user, "id", None))
        replacement_name = (
            runtime.author_display_name
            or (display_name(message) if message is not None else "")
            or runtime.author_name
        ).strip()
        raw_author_name = getattr(getattr(message, "author", None), "name", "").strip()
        other_names_set = {raw_author_name} if raw_author_name and raw_author_name != replacement_name else None
        user_text_val = str(runtime.original_user_text or "").strip()
        cleaned = sanitize_generated_reply(
            reply,
            bot_user_id=bot_user_id,
            replacement_name=replacement_name,
            target_name=replacement_name,
            other_names=other_names_set,
            user_text=user_text_val,
        )

        is_topic_opinion = bool(research_decision.get("topic_opinion_flag")) or "topic_opinion_inquiry" in str(
            research_decision.get("reason") or ""
        )
        if is_topic_opinion and _looks_like_topic_opinion_evasion_reply(cleaned):
            log.warning("topic opinion inquiry evasion reply detected: %r; retrying with explicit guidance", cleaned[:60])
            if turn_budget_exceeded():
                log.info(
                    "[TURN_BUDGET] skipping topic_opinion_retry due to exceeded turn budget breakdown=%s",
                    format_turn_budget_breakdown(),
                )
                record_turn_budget_skip("topic_opinion_retry")
            else:
                retry_prompt = _build_topic_opinion_retry_prompt(prompt)
                try:
                    with turn_budget_call_scope("topic_opinion_retry"):
                        retried = await self._call_with_typing(
                            message,
                            retry_prompt,
                            think=False,
                            system_prompt=self._reply_system_prompt(),
                            images=runtime.media.images,
                            num_predict=self._research_reply_num_predict(),
                        )
                    if retried:
                        retried_cleaned = sanitize_generated_reply(
                            retried,
                            bot_user_id=bot_user_id,
                            replacement_name=replacement_name,
                            user_text=user_text_val,
                        )
                        if retried_cleaned and not _looks_like_topic_opinion_evasion_reply(retried_cleaned):
                            cleaned = retried_cleaned
                        elif retried_cleaned:
                            cleaned = retried_cleaned
                except Exception as e:
                    log.warning("topic opinion evasion retry failed: %r", e)

        research_summary_str = str(research_result.get("summary") or "").strip()
        is_consultation = bool(research_decision.get("consultation_flag")) or (
            "consultation_problem_solving" in str(research_decision.get("reason") or "")
        )
        if is_consultation and _looks_like_consultation_evasion_or_lecture(cleaned, research_summary_str, user_text_val):
            log.warning(
                "consultation evasion or long lecture reply detected: %r; retrying with concise solution guidance",
                cleaned[:60],
            )
            if turn_budget_exceeded():
                log.info(
                    "[TURN_BUDGET] skipping consultation_retry due to exceeded turn budget breakdown=%s",
                    format_turn_budget_breakdown(),
                )
                record_turn_budget_skip("consultation_retry")
            else:
                retry_prompt = _build_consultation_solution_retry_prompt(prompt, user_text=user_text_val)
                try:
                    with turn_budget_call_scope("consultation_retry"):
                        retried = await self._call_with_typing(
                            message,
                            retry_prompt,
                            think=False,
                            system_prompt=self._reply_system_prompt(),
                            images=runtime.media.images,
                            num_predict=self._research_reply_num_predict(),
                        )
                    if retried:
                        retried_cleaned = sanitize_generated_reply(
                            retried,
                            bot_user_id=bot_user_id,
                            replacement_name=replacement_name,
                            user_text=user_text_val,
                        )
                        if retried_cleaned and not _looks_like_consultation_evasion_or_lecture(
                            retried_cleaned, research_summary_str, user_text_val
                        ):
                            cleaned = retried_cleaned
                        elif retried_cleaned:
                            cleaned = retried_cleaned
                except Exception as e:
                    log.warning("consultation solution retry failed: %r", e)
        if research_summary_str and _looks_like_raw_research_dump(cleaned, research_summary_str, user_text_val):
            log.warning(
                "raw research dump or one-sided lecture reply detected: %r; retrying with conversation guidance",
                cleaned[:60],
            )
            if turn_budget_exceeded():
                log.info(
                    "[TURN_BUDGET] skipping research_dump_retry due to exceeded turn budget breakdown=%s",
                    format_turn_budget_breakdown(),
                )
                record_turn_budget_skip("research_dump_retry")
            else:
                retry_prompt = _build_research_conversation_retry_prompt(prompt, user_text=user_text_val)
                try:
                    with turn_budget_call_scope("research_dump_retry"):
                        retried = await self._call_with_typing(
                            message,
                            retry_prompt,
                            think=False,
                            system_prompt=self._reply_system_prompt(),
                            images=runtime.media.images,
                            num_predict=self._research_reply_num_predict(),
                        )
                    if retried:
                        retried_cleaned = sanitize_generated_reply(
                            retried,
                            bot_user_id=bot_user_id,
                            replacement_name=replacement_name,
                            user_text=user_text_val,
                        )
                        if retried_cleaned and not _looks_like_raw_research_dump(
                            retried_cleaned, research_summary_str, user_text_val
                        ):
                            cleaned = retried_cleaned
                        elif retried_cleaned:
                            cleaned = retried_cleaned
                except Exception as e:
                    log.warning("raw research dump retry failed: %r", e)

        meta_failure_detected = _looks_like_meta_search_failure_report(cleaned, user_text_val)
        if meta_failure_detected:
            log.warning(
                "meta search failure report detected for non-question reaction: %r; retrying with contextual reaction guidance",
                cleaned[:60],
            )
            if turn_budget_exceeded():
                log.info(
                    "[TURN_BUDGET] skipping meta_reaction_retry due to exceeded turn budget breakdown=%s",
                    format_turn_budget_breakdown(),
                )
                record_turn_budget_skip("meta_reaction_retry")
            else:
                retry_prompt = _build_contextual_reaction_retry_prompt(
                    prompt,
                    user_text=user_text_val,
                    context_lines=runtime.context_lines,
                    intent_info=intent_info,
                )
                try:
                    with turn_budget_call_scope("meta_reaction_retry"):
                        retried = await self._call_with_typing(
                            message,
                            retry_prompt,
                            think=False,
                            system_prompt=self._reply_system_prompt(),
                            images=runtime.media.images,
                            num_predict=self._research_reply_num_predict(),
                        )
                    if retried:
                        retried_cleaned = sanitize_generated_reply(
                            retried,
                            bot_user_id=bot_user_id,
                            replacement_name=replacement_name,
                            target_name=replacement_name,
                            other_names=other_names_set,
                            user_text=user_text_val,
                        )
                        if retried_cleaned and not _looks_like_meta_search_failure_report(
                            retried_cleaned, user_text_val
                        ):
                            cleaned = retried_cleaned
                        elif retried_cleaned:
                            cleaned = retried_cleaned
                except Exception as e:
                    log.warning("contextual reaction retry failed: %r", e)

        if (
            research_mode == "img_thread"
            and (not cleaned or self._is_configured_failure_reply(cleaned) or looks_like_abnormal_assistant_reply(cleaned))
        ):
            return self._build_img_thread_direct_reply(research_result)
        if cleaned:
            if meta_failure_detected:
                return cleaned
            return self._append_research_citations(cleaned, research_result)
        return self._build_research_failure_reply(research_decision, research_result)
