"""返信前リサーチの調査ディスパッチ・深掘り解決・結果キャッシュ・失敗応答生成を担当するMixin。"""
import inspect
import logging
from typing import Any

import discord

from front.discord.common.discord_helpers import channel_id
from ollama_bot.common.ollama_helpers import _normalize_compare_text, truncate_text
from harness.agent.tool_registry.web_research import (
    build_unknown_topic_fallback_reply,
    detect_deepdive_followup,
    research_dispatch,
)
from ollama_bot.common.config_helpers import cfg, cfg_persona_namespace
from ollama_bot.ollama_chat_.ollama_chat_types import MessageRuntime
from front.discord.research_events_parts.base import (
    _ResearchPartsBase,
    _extract_first_hutaba_thread_url,
    report_error,
)
from front.discord.research_events_parts.retry_prompts import _is_abnormal_or_abusive_topic

log = logging.getLogger("ollama_bot.ollama_chat")


class _ResearchResolutionMixin(_ResearchPartsBase):
    def _is_research_result_insufficient(self, research_result: dict[str, Any] | None) -> bool:
        if not isinstance(research_result, dict):
            return True
        if str(research_result.get("error") or "").strip():
            return True
        summary = str(research_result.get("summary") or "").strip()
        if not summary or summary in {"検索結果が見つかりませんでした。", "URLの読み取りに失敗しました。"}:
            return True
        if self._research_summary_looks_like_login_wall(summary):
            return True
        if not list(research_result.get("sources") or []) and summary.startswith("検索がタイムアウトしました。"):
            return True
        return False

    def _build_research_failure_reply(
        self,
        decision: dict[str, Any] | None,
        research_result: dict[str, Any] | None,
    ) -> str:
        payload = dict(decision or {})
        if bool(payload.get("topic_opinion_flag")):
            topic = str(payload.get("target_subject") or payload.get("query") or "").strip()
            user_text = str(payload.get("original_user_text") or "").strip()
            if not _is_abnormal_or_abusive_topic(topic, user_text):
                persona = cfg_persona_namespace(custom_cfg=cfg)
                return build_unknown_topic_fallback_reply(
                    user_text,
                    target_subject=topic,
                    persona=persona,
                )

        result = dict(research_result or {})
        reason = str(result.get("error") or "").strip()
        summary = str(result.get("summary") or "").strip()
        if not reason and (
            summary in {"検索結果が見つかりませんでした。", "URLの読み取りに失敗しました。"}
            or "タイムアウト" in summary
        ):
            reason = summary
        if not reason:
            reason = "十分な情報が取れなかった"

        action = "確認"
        if bool(payload.get("url_present")):
            action = "URL先まで確認"
        elif bool(payload.get("x_search_flag")) or payload.get("mode") == "x_search":
            action = "X（Twitter）の投稿を確認"
        elif bool(payload.get("x_timeline_flag")):
            action = "Xのタイムラインを確認"
        elif bool(payload.get("recency_flag")):
            action = "今の情報を確認"
        elif bool(payload.get("unknown_term_flag")):
            action = "その語を確認"

        reason_for_reply = reason.rstrip("。.!！？")
        template = str(
            cfg(
                "REPLY_RESEARCH_FAILURE_TEMPLATE",
                "{action}したが、十分な情報が取れなかった。理由は {reason}。",
            )
            or "{action}したが、十分な情報が取れなかった。理由は {reason}。"
        )
        try:
            reply = template.format(action=action, reason=reason_for_reply)
        except Exception:
            reply = f"{action}したが、十分な情報が取れなかった。理由は {reason_for_reply}。"
        return truncate_text(reply, 150)

    def _is_configured_failure_reply(self, reply: str) -> bool:
        normalized = _normalize_compare_text(reply)
        if not normalized:
            return True
        fallback_values = (
            cfg("OLLAMA_EMPTY_REPLY_FALLBACK", "今のはうまく返せなかった。もう一回言ってくれ。"),
            cfg("OLLAMA_REASONING_LEAK_FALLBACK", "今のはうまく言葉になっていません。"),
        )
        return any(normalized == _normalize_compare_text(str(value or "")) for value in fallback_values)

    def _store_channel_research_cache(self, cid: int | None, result: dict[str, Any]) -> None:
        if cid is None or not result:
            return
        mode = str(result.get("mode") or "").strip()
        if mode not in {"img_top5", "x_timeline"}:
            return

        if not isinstance(getattr(self, "_channel_research_cache", None), dict):
            self._channel_research_cache = {}
            
        import time as _time
        self._channel_research_cache[cid] = {
            "mode": mode,
            "summary": str(result.get("summary") or ""),
            "sources": list(result.get("sources") or []),
            "threads": list(result.get("threads") or []),
            "query": str(result.get("query") or ""),
            "timestamp": _time.monotonic(),
            "channel_id": cid,
        }

    async def _resolve_research_with_deepdive(
        self,
        message: discord.Message,
        runtime: MessageRuntime,
        research_decision: dict[str, Any],
        research_context: str,
    ) -> tuple[dict[str, Any], bool]:
        cid = channel_id(message)
        cache = self._channel_research_cache.get(cid) if cid is not None else None
        
        deepdive_info = detect_deepdive_followup(runtime.original_user_text, cache)
        
        if deepdive_info.get("is_deepdive"):
            deepdive_mode = deepdive_info.get("deepdive_mode")
            if deepdive_mode == "img_thread":
                target_url = deepdive_info.get("target_url")
                if target_url:
                    first_url = _extract_first_hutaba_thread_url(str(target_url), helper=self._get_img2chan_helper())
                    if first_url:
                        target_url = first_url
                if not target_url:
                    target_url = "https://img.2chan.net/b/futaba.php?mode=cat&sort=6"
                try:
                    result = await research_dispatch(target_url, context=research_context, mode="img_thread")
                    return result, True
                except Exception as e:
                    return {"error": str(e)}, True
            elif deepdive_mode == "x_deepdive" and cache:
                fake_result = {
                    "mode": "x_timeline",
                    "summary": cache.get("summary", ""),
                    "sources": cache.get("sources", []),
                    "used_web": True,
                    "used_browser": False,
                }
                return fake_result, True
        
        # 通常の調査フロー
        norm_mode = self._normalize_research_mode(research_decision.get("mode"))
        if norm_mode == "img_thread":
            query_url = str(research_decision.get("query") or "").strip()
            first_url = _extract_first_hutaba_thread_url(
                f"{query_url} {runtime.original_user_text}",
                helper=self._get_img2chan_helper(),
            )
            research_input = first_url or query_url or runtime.original_user_text
        elif norm_mode in {"browser_read_url", "x_timeline"}:
            research_input = runtime.original_user_text
        elif norm_mode != "img_top5":
            research_input = str(research_decision.get("query") or runtime.effective_user_text or runtime.original_user_text)
        else:
            research_input = str(research_decision.get("query") or "https://img.2chan.net/b/futaba.php?mode=cat&sort=6")
        if self._normalize_research_mode(research_decision.get("mode")) == "image_search":
            from front.discord.common.message_media import extract_first_image_url, resolve_message_with_media
            target_msg = await resolve_message_with_media(message)
            img_url = extract_first_image_url(target_msg)
            if img_url:
                research_input = img_url
            log.info(
                "[IMAGE_SEARCH_EVENT] Resolved image research for message_id=%s: target_msg_id=%s, img_url='%s'",
                getattr(message, "id", None), getattr(target_msg, "id", None), img_url or ""
            )
        if norm_mode not in {"img_thread", "browser_read_url", "x_timeline", "img_top5", "image_search"}:
            orig_text = str(getattr(runtime, "original_user_text", "") or "")
            eff_text = str(getattr(runtime, "effective_user_text", "") or "")
            norm_input = " ".join(str(research_input or "").split())
            norm_orig = " ".join(orig_text.split())
            norm_eff = " ".join(eff_text.split())
            raw_decision_query = str(research_decision.get("query") or "").strip()
            is_raw_query = (
                (not norm_input)
                or (bool(norm_orig) and norm_input == norm_orig)
                or (not raw_decision_query and bool(norm_eff) and norm_input == norm_eff)
            )
            query_source = "raw" if is_raw_query else "decision"

            if query_source == "raw":
                runtime_intent = getattr(runtime, "intent_info", None)
                if not runtime_intent and isinstance(getattr(runtime, "working_context", None), dict):
                    runtime_intent = runtime.working_context.get("intent_info")
                integrated_rd = runtime_intent.get("research_decision") if isinstance(runtime_intent, dict) else None
                if isinstance(integrated_rd, dict):
                    analyzer_query = str(
                        integrated_rd.get("search_query") or integrated_rd.get("query") or ""
                    ).strip()
                    if analyzer_query and " ".join(analyzer_query.split()) != norm_orig:
                        research_input = analyzer_query
                        query_source = "analyzer"

            if query_source == "raw":
                raw_reasons = research_decision.get("rule_reasons")
                if isinstance(raw_reasons, str):
                    reason_items = [raw_reasons] if raw_reasons else []
                elif isinstance(raw_reasons, (list, tuple, set)):
                    reason_items = [str(r) for r in raw_reasons]
                else:
                    reason_items = []
                extract_fn = getattr(self, "_extract_fact_check_search_query", None)
                if "fact_check" in reason_items and callable(extract_fn):
                    try:
                        target_fc_text = orig_text or str(research_input or "").strip()
                        try:
                            from harness.agent.tool_registry.mcp.fact_check import build_factcheck_target_context
                            fact_ctx: Any = await build_factcheck_target_context(target_fc_text)
                        except Exception:
                            from types import SimpleNamespace
                            fact_ctx = SimpleNamespace(
                                original_text=target_fc_text,
                                link_summaries=[],
                                enriched_text=target_fc_text,
                                search_query_source_text=target_fc_text,
                                link_context_block="",
                            )
                        extracted_res = extract_fn(
                            target_fc_text,
                            fact_ctx,
                            context_lines=list(getattr(runtime, "context_lines", None) or []),
                        )
                        if inspect.isawaitable(extracted_res):
                            extracted_res = await extracted_res
                        extracted_q = str(extracted_res or "").strip()
                        if extracted_q:
                            research_input = extracted_q
                            query_source = "extraction"
                    except Exception as fc_err:
                        log.warning("[RESEARCH_QUERY] fact-check query extraction failed; keeping raw query: %r", fc_err)

            if query_source in {"analyzer", "extraction"} and research_input:
                research_decision["query"] = research_input
                rt_dec = getattr(runtime, "reply_research_decision", None)
                if isinstance(rt_dec, dict):
                    rt_dec["query"] = research_input

            log.info("[RESEARCH_QUERY] source=%s query=%r", query_source, research_input)
        try:
            dispatch_mode = self._normalize_research_mode(research_decision.get("mode"), fallback="simple_search")
            result = await research_dispatch(
                research_input,
                context=research_context,
                mode=dispatch_mode,  # type: ignore[arg-type]
                max_results=4,
            )
            if dispatch_mode == "browser_search" and isinstance(result, dict):
                err_text = str(result.get("error") or "")
                sum_text = str(result.get("summary") or "")
                has_sources = bool(result.get("sources"))
                is_timeout_res = (
                    "タイムアウト" in err_text
                    or "timed out" in err_text.lower()
                    or (
                        not has_sources
                        and ("タイムアウト" in sum_text or "timed out" in sum_text.lower())
                    )
                )
                if is_timeout_res:
                    log.info(
                        "[RESEARCH_FALLBACK] browser_search timeout; retrying with simple_search query=%r",
                        research_input,
                    )
                    try:
                        retry_result = await research_dispatch(
                            research_input,
                            context=research_context,
                            mode="simple_search",
                            max_results=4,
                        )
                        if isinstance(retry_result, dict):
                            retry_sources = list(retry_result.get("sources") or [])
                            retry_summary = str(retry_result.get("summary") or "").strip()
                            retry_error = str(retry_result.get("error") or "").strip()
                            retry_is_timeout = (
                                "タイムアウト" in retry_error
                                or "timed out" in retry_error.lower()
                                or (
                                    not retry_sources
                                    and ("タイムアウト" in retry_summary or "timed out" in retry_summary.lower())
                                )
                            )
                            if (retry_sources or (retry_summary and not retry_error)) and not retry_is_timeout:
                                result = retry_result
                    except Exception as retry_err:
                        log.warning(
                            "[RESEARCH_FALLBACK] simple_search retry failed; keeping original result: %r",
                            retry_err,
                        )
            return result, False
        except Exception as e:
            log.warning("reply research dispatch failed: %r", e)
            report_error("research_events._resolve_research_with_deepdive", e)
            return {
                "used_web": False,
                "used_browser": False,
                "summary": "",
                "sources": [],
                "confidence": 0.0,
                "mode": self._normalize_research_mode(research_decision.get("mode"), fallback="simple_search"),
                "query": str(research_decision.get("query") or research_input or "").strip(),
                "error": f"調査中にエラーが発生した: {e}",
            }, False
