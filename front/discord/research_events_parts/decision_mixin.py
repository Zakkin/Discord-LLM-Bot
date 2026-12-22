"""返信前リサーチの要否判定・モード正規化・ログイン壁判定を担当するMixin。"""
import logging
import re
import time
from typing import Any

import discord

from ollama_bot.ollama_chat_.ollama_chat_helpers import (
    _cached_other_channel_response_allowed,
    _get_channel_kind,
    looks_like_feedback_text,
)
from front.discord.common.discord_helpers import channel_id
from ollama_bot.common.ollama_helpers import call_ollama_json, truncate_text
from harness.agent.tool_registry.web_research import (
    check_memory_for_topic,
    detect_deepdive_followup,
    detect_reply_research_rules,
)
from ollama_bot.ollama_chat_.ollama_chat_texts import (
    build_reply_research_decider_prompt,
    build_reply_research_decider_system_prompt,
)
from ollama_bot.common.config_helpers import (
    cfg,
    cfg_bool,
    cfg_float,
    cfg_int,
    cfg_persona_namespace,
)
from ollama_bot.ollama_chat_.ollama_chat_types import MessageRuntime
from front.discord.turn_budget import (
    format_turn_budget_breakdown,
    record_turn_budget_call,
    record_turn_budget_skip,
    turn_budget_exceeded,
)
from front.discord.research_events_parts.base import (
    _ResearchPartsBase,
    _extract_first_hutaba_thread_url,
)

log = logging.getLogger("ollama_bot.ollama_chat")

REPLY_RESEARCH_DECISION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "needs_research": {"type": "boolean"},
        "mode": {"type": "string"},
        "recency_flag": {"type": "boolean"},
        "unknown_term_flag": {"type": "boolean"},
        "source_request": {"type": "boolean"},
        "reason": {"type": "string"},
        "search_query": {"type": "string"},
        "provisional_reply": {"type": "string"},
    },
    "required": [
        "needs_research",
        "mode",
        "recency_flag",
        "unknown_term_flag",
        "source_request",
        "reason",
        "search_query",
        "provisional_reply",
    ],
    "additionalProperties": False,
}


class _ResearchDecisionMixin(_ResearchPartsBase):
    def _disabled_research_decision(self) -> dict[str, Any]:
        return {
            "needs_research": False,
            "mode": "simple_search",
            "query": "",
            "reason": "",
            "provisional_reply": "",
            "recency_flag": False,
            "unknown_term_flag": False,
            "source_request": False,
            "url_present": False,
            "x_timeline_flag": False,
            "x_search_flag": False,
            "conversational_followup": False,
            "rule_reasons": [],
        }

    def _research_decision_timeout_sec(self) -> float:
        return max(cfg_float("REPLY_RESEARCH_DECISION_TIMEOUT_SEC", 10.0), 1.0)

    def _normalize_research_mode(self, mode: object, *, fallback: str = "simple_search") -> str:
        normalized = str(mode or "").strip().lower()
        if normalized in {"simple_search", "browser_search", "browser_read_url", "x_timeline", "x_search", "img_top5", "img_thread", "image_search"}:
            return normalized
        return fallback

    def _should_use_research_reply(self, decision: dict[str, Any] | None) -> bool:
        if not isinstance(decision, dict):
            return False
        if bool(decision.get("suppressed_by_llm")):
            return False
        return bool(decision.get("needs_research"))

    def _research_summary_looks_like_login_wall(self, summary: str) -> bool:
        lowered = str(summary or "").lower()
        return any(
            phrase in lowered
            for phrase in (
                "don't miss what's happening",
                "don’t miss what’s happening",
                "people on x are the first to know",
                "something went wrong, but don't fret",
                "something went wrong, but don’t fret",
                "some privacy related extensions may cause issues on x.com",
            )
        )

    async def should_research_for_reply(
        self,
        runtime: MessageRuntime,
        *,
        message: discord.Message | None = None,
        force_response: bool = False,
    ) -> dict[str, Any]:
        if not cfg_bool("REPLY_RESEARCH_ENABLED", True):
            decision = self._disabled_research_decision()
            runtime.reply_research_decision = decision
            return decision

        if getattr(runtime, "is_umigame_reply", False) or getattr(runtime, "is_twenty_doors_reply", False):
            decision = self._disabled_research_decision()
            runtime.reply_research_decision = decision
            return decision

        if (
            message is not None
            and not force_response
            and _get_channel_kind(message) == "other"
            and not _cached_other_channel_response_allowed(message, cog=self)
        ):
            decision = self._disabled_research_decision()
            runtime.reply_research_decision = decision
            return decision

        cid = channel_id(message) if message is not None else getattr(runtime, "cid", None)
        channel_cache = getattr(self, "_channel_research_cache", {})
        last_research_cache = channel_cache.get(cid) if isinstance(channel_cache, dict) and cid is not None else None

        raw_intent = getattr(runtime, "intent", None)
        if not raw_intent and isinstance(getattr(runtime, "working_context", None), dict):
            raw_intent = runtime.working_context.get("intent")
            if not raw_intent:
                wc_info = runtime.working_context.get("intent_info")
                if isinstance(wc_info, dict):
                    raw_intent = wc_info.get("intent")
        if not raw_intent:
            runtime_intent_info = getattr(runtime, "intent_info", None)
            if isinstance(runtime_intent_info, dict):
                raw_intent = runtime_intent_info.get("intent")

        intent_str = str(raw_intent or "").strip()
        is_feedback_or_abusive = (
            looks_like_feedback_text(runtime.original_user_text)
            or intent_str in ("暴言", "苦情", "煽り")
        )

        deepdive_info = detect_deepdive_followup(runtime.original_user_text, last_research_cache)
        if deepdive_info.get("is_deepdive") and not is_feedback_or_abusive:
            deepdive_mode = str(deepdive_info.get("deepdive_mode") or "").strip()
            target_url = str(deepdive_info.get("target_url") or "").strip()
            mode = "img_thread" if deepdive_mode == "img_thread" else "x_timeline"
            if mode == "img_thread":
                # 複数URLが含まれる場合は先頭1件のみを抽出
                first_url = _extract_first_hutaba_thread_url(
                    f"{target_url} {runtime.original_user_text}",
                    helper=self._get_img2chan_helper(),
                )
                if first_url:
                    target_url = first_url
            decision = {
                "needs_research": True,
                "mode": mode,
                "query": target_url or str((last_research_cache or {}).get("query") or ""),
                "reason": truncate_text(str(deepdive_info.get("reason") or "直前調査の深掘り"), 40),
                "provisional_reply": "",
                "recency_flag": mode == "x_timeline",
                "unknown_term_flag": False,
                "source_request": False,
                "url_present": bool(target_url),
                "x_timeline_flag": mode == "x_timeline",
                "rule_reasons": ["deepdive_followup"],
            }
            runtime.reply_research_decision = decision
            return decision

        context_text = self._build_research_context_text(runtime)
        rule_info = detect_reply_research_rules(runtime.original_user_text, context_text)

        # may.2chan.net 判定連携および複数URL指定時の先頭1件限定処理 (BAN-172, BAN-179)
        # detect_reply_research_rules で img_thread が検知された場合、またはテキスト内にふたばスレッドURLがある場合、
        # スレッドURLリストの先頭1件を確実に query に設定し、img_thread モードを確定させる
        hutaba_helper = self._get_img2chan_helper()
        first_thread_url = _extract_first_hutaba_thread_url(
            f"{rule_info.get('query') or ''} {runtime.original_user_text or ''}",
            helper=hutaba_helper,
        )
        is_thread_url = bool(first_thread_url)
        if not is_thread_url and hutaba_helper is not None and hasattr(hutaba_helper, "is_img_thread_url"):
            for word in (runtime.original_user_text or "").split():
                if hutaba_helper.is_img_thread_url(word):
                    first_thread_url = word
                    is_thread_url = True
                    break

        if (
            rule_info.get("mode") == "img_thread"
            or "img_thread" in (rule_info.get("rule_reasons") or [])
            or is_thread_url
        ) and first_thread_url:
            rule_info["mode"] = "img_thread"
            rule_info["needs_research"] = True
            rule_info["query"] = first_thread_url
            rule_info["url_present"] = True
            reasons = list(rule_info.get("rule_reasons") or [])
            if "img_thread" not in reasons:
                reasons.append("img_thread")
                rule_info["rule_reasons"] = reasons

        if is_feedback_or_abusive:
            rule_info["topic_opinion_flag"] = False
            rule_info["consultation_flag"] = False
            rule_info["needs_research"] = False
            rule_info["should_consult_model"] = False
            rule_info["unknown_term_flag"] = False

        # ステップ0: サーバーメンバー（ユーザー名）の最優先照合（User-First Resolution）
        # candidate_termだけでなく、target_subject, named_terms全体、および発言本文から抽出された
        # 固有名詞候補をすべてGuildメンバー名（ニックネーム・ユーザー名）およびDBプロファイルと走査照合する。
        # いずれかの単語が実在メンバーと一致した場合、外部Web調査を即座にブロックする。
        # （BAN-21, BAN-61, BAN-102, BAN-131）
        gid = getattr(getattr(message, "guild", None), "id", None)
        memory_store = getattr(self, "memory_store", None)

        candidate_terms: list[str] = []
        target_subj = str(rule_info.get("target_subject") or "").strip()
        if target_subj and target_subj not in candidate_terms:
            candidate_terms.append(target_subj)
        cand_term = str(rule_info.get("candidate_term") or "").strip()
        if cand_term and cand_term not in candidate_terms:
            candidate_terms.append(cand_term)
        named_terms_list = rule_info.get("named_terms")
        if isinstance(named_terms_list, (list, tuple, set)):
            for nt in named_terms_list:
                nt_s = str(nt or "").strip()
                if nt_s and nt_s not in candidate_terms:
                    candidate_terms.append(nt_s)

        user_raw = str(runtime.original_user_text or "").strip()
        if user_raw:
            try:
                from harness.agent.tool_registry.web_research.helpers import extract_named_term_candidates
                for ext in extract_named_term_candidates(user_raw):
                    ext_s = str(ext or "").strip()
                    if ext_s and ext_s not in candidate_terms:
                        candidate_terms.append(ext_s)
            except Exception as e:
                log.debug("failed to extract named term candidates from user text: %r", e)

        matched_member = None
        matched_term = ""

        if gid is not None and candidate_terms:
            try:
                profiles = []
                if memory_store and hasattr(memory_store, "list_user_profiles_for_guild"):
                    profiles = await memory_store.list_user_profiles_for_guild(guild_id=int(gid), limit=1000)
                from harness.agent.prompt_parser.prompt_manager.user_profile_logic import (
                    find_matching_guild_member,
                    merge_guild_and_db_profiles,
                )
                profiles = merge_guild_and_db_profiles(profiles, getattr(message, "guild", None))
                if profiles:
                    for term in candidate_terms:
                        m = find_matching_guild_member(term, profiles)
                        if m:
                            matched_member = m
                            matched_term = term
                            break
            except Exception as e:
                log.warning("user-first guild member lookup failed: %r", e)

        subject = matched_term or target_subj or cand_term or (candidate_terms[0] if candidate_terms else "")

        # 画像検索リクエスト時はメンバー名一致によるブロックをバイパス
        is_image_search = (
            "image_search_request" in rule_info.get("reasons", [])
            or "image_search_request" in rule_info.get("rule_reasons", [])
            or rule_info.get("mode") == "image_search"
        )

        if matched_member and not is_image_search:
            # サーバーメンバーが存在する場合：通常のWeb検索・外部調査をキャンセル
            rule_info["needs_research"] = False
            rule_info["should_consult_model"] = False
            rule_info["topic_opinion_flag"] = False
            rule_info["consultation_flag"] = False
            rule_info["unknown_term_flag"] = False
            disp_m = str(matched_member.get("current_display_name") or matched_member.get("current_name") or matched_term)
            runtime.matched_subject_member = matched_member
            member_note = f"ユーザー（{disp_m}）はこのDiscordサーバーの参加者・仲間である。"
            if member_note not in runtime.memory_context_lines:
                runtime.memory_context_lines.append(member_note)
            log.info("[USER_FIRST_RESOLUTION] BLOCKED: term='%s' is guild member", matched_term)
            log.info(
                "User-first priority: '%s' resolved to Discord guild member '%s' (uid=%s). Prioritizing user over web search.",
                matched_term,
                disp_m,
                matched_member.get("user_id"),
            )
        elif is_image_search:
            log.info("[USER_FIRST_RESOLUTION] BYPASS for image_search: term='%s' is guild member but request is image_search", matched_term)
        elif bool(rule_info.get("topic_opinion_flag")):
            # サーバーメンバーに該当しない場合のみ、記憶DB（ステップ1）やWeb調査（ステップ2）へ進む
            persona = cfg_persona_namespace(custom_cfg=cfg)
            aspect = str(rule_info.get("target_aspect") or "")
            found_memories = await check_memory_for_topic(
                memory_store,
                persona=persona,
                target_subject=subject,
                target_aspect=aspect,
                guild_id=gid,
            )
            if found_memories:
                rule_info["needs_research"] = False
                rule_info["should_consult_model"] = False
                from front.discord.common.bot_identity import resolve_bot_identity
                from harness.agent.tool_registry.web_research.topic_investigation import is_person_like_memory
                bot_ident = resolve_bot_identity(bot=self.bot, message=message)
                runtime.context_lines.append(f"（{bot_ident.primary_name}の記憶・実感: {' / '.join(found_memories)}）")
                runtime.recalled_topic_memories.extend(found_memories)
                for fm in found_memories:
                    if fm not in runtime.memory_context_lines:
                        runtime.memory_context_lines.append(fm)

                # 対象が記憶の中で人間・サーバーメンバーとして行動している場合、メンバーとしても解決
                if not matched_member and subject and is_person_like_memory(subject, found_memories):
                    matched_member = {
                        "user_id": 0,
                        "current_name": subject,
                        "current_display_name": subject,
                        "aliases": [],
                        "roles": [],
                        "from_memory": True,
                    }
                    runtime.matched_subject_member = matched_member
                    member_note = f"ユーザー（{subject}）はこのDiscordサーバーの参加者・仲間である。"
                    if member_note not in runtime.memory_context_lines:
                        runtime.memory_context_lines.append(member_note)
                    log.info("Topic memory entity resolution: '%s' resolved as guild member/friend from memories.", subject)

                log.info("Topic opinion inquiry: recalled memory for '%s': %r", subject, found_memories)
            else:
                log.info("Topic opinion inquiry: no memory for '%s', proceeding to web research", subject)

        base_decision = {
            "needs_research": bool(rule_info.get("needs_research")),
            "mode": self._normalize_research_mode(rule_info.get("mode"), fallback="simple_search"),
            "query": str(rule_info.get("query") or "").strip(),
            "reason": " / ".join(list(rule_info.get("rule_reasons") or [])[:2]),
            "provisional_reply": "" if bool(rule_info.get("topic_opinion_flag")) else self._default_research_provisional_text(rule_info),
            "recency_flag": bool(rule_info.get("recency_flag")),
            "unknown_term_flag": bool(rule_info.get("unknown_term_flag")),
            "source_request": bool(rule_info.get("source_request")),
            "url_present": bool(rule_info.get("url_present")),
            "x_timeline_flag": bool(rule_info.get("x_timeline_flag")),
            "x_search_flag": bool(rule_info.get("x_search_flag")),
            "conversational_followup": bool(rule_info.get("conversational_followup")),
            "rule_reasons": list(rule_info.get("rule_reasons") or []),
            "topic_opinion_flag": bool(rule_info.get("topic_opinion_flag")),
            "consultation_flag": bool(rule_info.get("consultation_flag")),
            "target_subject": str(rule_info.get("target_subject") or ""),
            "target_aspect": str(rule_info.get("target_aspect") or ""),
            "original_user_text": runtime.original_user_text,
        }

        integrated_decision = None
        runtime_intent = getattr(runtime, "intent_info", None)
        if not runtime_intent and isinstance(getattr(runtime, "working_context", None), dict):
            runtime_intent = runtime.working_context.get("intent_info")
        if isinstance(runtime_intent, dict):
            integrated_decision = runtime_intent.get("research_decision")
            budget = getattr(runtime, "llm_budget", None)
            if isinstance(budget, dict):
                budget["analyzer"] = 1

        model_result: dict[str, Any] = {}
        # 統合判定が存在し、かつ consultation_flag による調査保護を侵さない場合は単独LLM呼び出しをスキップ
        if (
            isinstance(integrated_decision, dict)
            and "should_research" in integrated_decision
            and not bool(rule_info.get("consultation_flag"))
        ):
            log.info("[RESEARCH_PLANNER] Using integrated research_decision from pre-reply analyzer: %s", integrated_decision)
            model_result = {
                "needs_research": bool(integrated_decision.get("should_research")),
                "mode": self._normalize_research_mode(integrated_decision.get("mode"), fallback="simple_search"),
                "query": str(integrated_decision.get("search_query") or integrated_decision.get("query") or "").strip(),
                "search_query": str(integrated_decision.get("search_query") or integrated_decision.get("query") or "").strip(),
                "reason": "integrated_pre_reply_analyzer",
            }
            budget = getattr(runtime, "llm_budget", None)
            if isinstance(budget, dict):
                budget["research_decision"] = 0
        elif bool(rule_info.get("should_consult_model")):
            if turn_budget_exceeded():
                log.info(
                    "[TURN_BUDGET] skipping research decision LLM due to exceeded turn budget; using rules only breakdown=%s",
                    format_turn_budget_breakdown(),
                )
                record_turn_budget_skip("research_decision")
                budget = getattr(runtime, "llm_budget", None)
                if isinstance(budget, dict):
                    budget["research_decision"] = 0
            else:
                # 従来経路（単独LLM呼び出し）
                model_fallback = cfg("OLLAMA_MIDDLE_MODEL", cfg("OLLAMA_UTILITY_MODEL", cfg("OLLAMA_MODEL", "")))
                decision_model = str(cfg("REPLY_RESEARCH_DECISION_MODEL", model_fallback) or "")
                t0_dec = time.monotonic()
                try:
                    if decision_model:
                        runtime.utility_models_used.add(decision_model)
                    model_result = await call_ollama_json(
                        build_reply_research_decider_prompt(
                            original_user_text=runtime.original_user_text,
                            effective_user_text=runtime.effective_user_text,
                            context_lines=runtime.context_lines,
                            rule_info=rule_info,
                        ),
                        system_prompt=build_reply_research_decider_system_prompt(),
                        schema=REPLY_RESEARCH_DECISION_SCHEMA,
                        think=False,
                        model=decision_model,
                        timeout_sec=self._research_decision_timeout_sec(),
                        retries=0,
                        temperature=0.1,
                        num_predict=max(cfg_int("REPLY_RESEARCH_DECISION_NUM_PREDICT", 192), 96),
                    )
                    budget = getattr(runtime, "llm_budget", None)
                    if isinstance(budget, dict):
                        budget["research_decision"] = 1
                except Exception as e:
                    log.warning("reply research decision failed; using rules only: %r", e)
                finally:
                    record_turn_budget_call("research_decision", time.monotonic() - t0_dec)

        user_text = str(runtime.original_user_text or "").strip()
        howto_keywords = (
            "方法", "やり方", "やりかた", "仕方", "しかた", "手順",
            "使い方", "つかいかた", "ダウンロード", "download", "保存",
            "ログイン", "サインイン", "login", "signin",
            "料金", "仕様", "仕組み", "しくみ",
        )
        is_howto_intent = any(kw in user_text.lower() for kw in howto_keywords)

        model_mode = self._normalize_research_mode(
            model_result.get("mode"),
            fallback="",
        )
        model_selected_web = model_mode in {"browser_search", "simple_search"}

        final_mode = self._normalize_research_mode(
            model_result.get("mode"),
            fallback=str(base_decision.get("mode") or "auto"),
        )
        if str(base_decision.get("mode") or "") == "img_thread":
            # img_thread はURL一般処理より優先する。汎用ブラウザ読みだと本文が崩れやすい。
            final_mode = "img_thread"
        elif str(base_decision.get("mode") or "") == "img_top5":
            # img_top5 はルール側で確定したモード。LLMの上書きを禁止する
            final_mode = "img_top5"
        elif base_decision["url_present"]:
            final_mode = "browser_read_url"
        elif model_selected_web:
            # モデルがWeb検索（browser_search等）を選択した場合は、ルールのx_search_flagによる上書きを防ぎモデルの推論を最優先
            final_mode = model_mode
        elif base_decision.get("topic_opinion_flag"):
            # 作品・トピックの評価・比較調査は上位記事の本文を読解して世間の評判を把握する
            final_mode = "browser_search"
        elif base_decision.get("consultation_flag"):
            # 困りごと・意見募集・解決策の模索はWeb解説・解決策検索を選択
            final_mode = model_mode if model_mode and model_mode != "x_search" else "browser_search"
        elif is_howto_intent:
            # How-to（やり方・操作手順・保存等）の質問は、SNSポスト検索ではなくWeb解説検索を選択
            final_mode = model_mode if model_mode and model_mode != "x_search" else "browser_search"
        elif base_decision.get("x_search_flag") or str(base_decision.get("mode") or "") == "x_search":
            final_mode = "x_search"
        elif base_decision["x_timeline_flag"]:
            final_mode = "x_timeline"

        final_query = str(model_result.get("search_query") or model_result.get("query") or base_decision["query"] or "").strip()
        if final_query and not base_decision["url_present"] and final_mode not in {"img_top5", "img_thread", "x_timeline"}:
            # user_text に含まれていない Assistant/User/System ロール名や対話相手の名前が LLM により混入した場合は除去する (BAN-163, BAN-174)
            u_lower = user_text.lower()
            target_disp = str(getattr(runtime, "author_display_name", "") or getattr(runtime, "author_name", "") or "").strip()
            target_raw = str(getattr(runtime, "author_name", "") or "").strip()
            cleaned_tokens: list[str] = []
            for tok in final_query.split():
                tok_low = tok.lower()
                if tok_low in {"assistant", "user", "system", "bot"} and tok_low not in u_lower:
                    continue
                if target_disp and tok == target_disp and target_disp not in user_text:
                    continue
                if target_raw and tok == target_raw and target_raw not in user_text:
                    continue
                cleaned_tokens.append(tok)
            if cleaned_tokens:
                final_query = " ".join(cleaned_tokens)
        if base_decision["url_present"] or base_decision["x_timeline_flag"] or final_mode in {"img_top5", "img_thread"}:
            # URL/タイムライン/IMG は query を固定URLにする
            final_query = str(base_decision["query"] or final_query or "").strip()

        if final_mode == "img_thread" and final_query:
            # 複数URLが含まれている場合は先頭1件のみを抽出
            url_match = re.search(r"https?://(?:img|may)\.2chan\.net/b/res/\d+\.htm", final_query, re.IGNORECASE)
            if url_match:
                final_query = url_match.group(0)
            elif runtime.original_user_text:
                url_match_user = re.search(r"https?://(?:img|may)\.2chan\.net/b/res/\d+\.htm", runtime.original_user_text, re.IGNORECASE)
                if url_match_user:
                    final_query = url_match_user.group(0)

        final_decision = {
            **base_decision,
            "needs_research": bool(base_decision["needs_research"] or model_result.get("needs_research")),
            "mode": final_mode,
            "query": final_query,
            "reason": truncate_text(str(model_result.get("reason") or base_decision["reason"] or "").strip(), 40),
            "provisional_reply": self._choose_research_provisional_text(
                model_result=model_result,
                base_decision=base_decision,
                user_text=runtime.original_user_text,
            ),
            "recency_flag": bool(base_decision["recency_flag"] or model_result.get("recency_flag")),
            "unknown_term_flag": bool(base_decision["unknown_term_flag"] or model_result.get("unknown_term_flag")),
            "source_request": bool(base_decision["source_request"] or model_result.get("source_request")),
            "x_timeline_flag": bool(base_decision["x_timeline_flag"]),
            "x_search_flag": bool(base_decision.get("x_search_flag")),
        }
        if final_decision["provisional_reply"] == "SKIP":
            final_decision["provisional_reply"] = ""
        elif not final_decision["provisional_reply"] and final_decision["needs_research"]:
            final_decision["provisional_reply"] = self._default_research_provisional_text(final_decision)

        runtime.reply_research_decision = final_decision
        return final_decision
