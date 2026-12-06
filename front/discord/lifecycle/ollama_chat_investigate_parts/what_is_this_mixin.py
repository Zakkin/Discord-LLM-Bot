"""「これ何？」コンテキストメニュー・検索語抽出・ディスパッチを担当するMixin。"""
from __future__ import annotations

import logging
import re
from typing import Any, Callable

import discord

from lib.config_utils import cfg
from lib.text_utils import extract_urls, truncate_text
from ollama_bot.common.ollama.structured import call_ollama_json
from harness.agent.tool_registry.adapters.special_action import (
    is_special_action_query_hijacked as _is_special_action_query_hijacked,
    sanitize_special_action_query_hallucinations as _sanitize_special_action_query_hallucinations,
)
from harness.agent.tool_registry.mcp.fact_check.service import (
    build_factcheck_target_context,
    extract_target_text_from_message,
)
from harness.agent.tool_registry.web_research.dispatch import research_dispatch
from front.discord.lifecycle.ollama_chat_investigate_parts.base import (
    _InvestigatePartsBase,
    _is_research_fallback_enabled,
    _is_research_timeout_error,
    _salvage_search_query_from_error,
)
from front.discord.lifecycle.ollama_chat_investigate_parts.query_text import (
    _normalize_search_query_slang,
    _restore_target_proper_nouns,
)

_build_what_is_this_candidates: Callable[[str, str], list[str]] | None
_extract_lookup_term: Callable[[str, str], str] | None
_is_definitional_hit: Callable[[Any, str], bool] | None
_is_what_is_this_candidates_enabled: Callable[[], bool] | None
_contains_speculation: Callable[[str], bool] | None
_build_honest_miss_text: Callable[[str], str] | None
_is_what_is_this_speculation_guard_enabled: Callable[[], bool] | None
try:
    from front.discord.lifecycle.what_is_this_research import (
        build_honest_miss_text as _imported_build_honest_miss_text,
        build_query_candidates as _imported_build_what_is_this_candidates,
        contains_speculation as _imported_contains_speculation,
        extract_lookup_term as _imported_extract_lookup_term,
        is_definitional_hit as _imported_is_definitional_hit,
        is_query_candidates_enabled as _imported_is_what_is_this_candidates_enabled,
        is_speculation_guard_enabled as _imported_is_what_is_this_speculation_guard_enabled,
    )
    _build_what_is_this_candidates = _imported_build_what_is_this_candidates
    _extract_lookup_term = _imported_extract_lookup_term
    _is_definitional_hit = _imported_is_definitional_hit
    _is_what_is_this_candidates_enabled = _imported_is_what_is_this_candidates_enabled
    _contains_speculation = _imported_contains_speculation
    _build_honest_miss_text = _imported_build_honest_miss_text
    _is_what_is_this_speculation_guard_enabled = _imported_is_what_is_this_speculation_guard_enabled
except Exception:  # 候補化・推測ガード未利用時は従来動作（fail-open）
    _build_what_is_this_candidates = None
    _extract_lookup_term = None
    _is_definitional_hit = None
    _is_what_is_this_candidates_enabled = None
    _contains_speculation = None
    _build_honest_miss_text = None
    _is_what_is_this_speculation_guard_enabled = None

_shape_fallback_source_text: Callable[[str], str] | None
_is_factcheck_fallback_query_shaping_enabled: Callable[[], bool] | None
try:
    from front.discord.lifecycle.factcheck_query_fallback import (
        is_factcheck_fallback_query_shaping_enabled as _imported_is_factcheck_fallback_query_shaping_enabled,
        shape_fallback_source_text as _imported_shape_fallback_source_text,
    )
    _shape_fallback_source_text = _imported_shape_fallback_source_text
    _is_factcheck_fallback_query_shaping_enabled = _imported_is_factcheck_fallback_query_shaping_enabled
except Exception:  # フォールバック整形未利用時は従来動作（fail-open）
    _shape_fallback_source_text = None
    _is_factcheck_fallback_query_shaping_enabled = None

log = logging.getLogger("ollama_bot.ollama_chat")


class _InvestigateWhatIsThisMixin(_InvestigatePartsBase):
    async def what_is_this_message(
        self,
        interaction: discord.Interaction,
        message: discord.Message,
    ) -> None:
        if await self._maybe_block_special_action_for_interaction(interaction, action_name="Web検索"):
            return
        owner_label = self._requester_label_from_interaction(interaction)
        acquired = await self._try_begin_factcheck(
            owner_label=owner_label,
            request_kind="これ何？(Web検索)",
        )
        if not acquired:
            busy_text = self._build_factcheck_busy_text()
            if interaction.response.is_done():
                await interaction.followup.send(busy_text, ephemeral=True)
            else:
                await interaction.response.send_message(busy_text, ephemeral=True)
            return

        response_sent = False
        try:
            await interaction.response.defer(thinking=True)

            target_text = extract_target_text_from_message(message)
            if not target_text:
                await interaction.followup.send("対象のテキストが見つかりません。")
                response_sent = True
                return
            fact_context = await build_factcheck_target_context(target_text)
            cid = getattr(interaction, "channel_id", None)
            context_lines = await self._resolve_investigate_context_lines(message, target_text, cid)
            search_query, topic_label = await self._extract_what_is_this_query(
                target_text,
                fact_context,
                context_lines=context_lines,
            )

            research_result = await self._dispatch_what_is_this_research(
                search_query,
                target_text,
            )
            search_results = str(research_result.get("summary") or "")
            search_error = self._research_results_error_text(research_result)
            if (
                _is_research_timeout_error is not None
                and _is_research_fallback_enabled is not None
                and _is_research_fallback_enabled()
                and _is_research_timeout_error(research_result)
            ):
                log.info(
                    "[RESEARCH_FALLBACK] primary research timed out; retried with simple_search: path=%s",
                    "what_is_this",
                )
                try:
                    research_result = await research_dispatch(
                        search_query,
                        context=target_text,
                        mode="simple_search",
                        max_results=4,
                    )
                except Exception:
                    pass
                search_results = str(research_result.get("summary") or "")
                search_error = self._research_results_error_text(research_result)
            if search_error:
                await interaction.followup.send(search_error)
                response_sent = True
                return
            target_block = self._build_target_block(target_text, fact_context, header="【対象文章】")
            prompt = (
                "ユーザーは次の内容について『これは何か』を知りたがっています。"
                "検索結果をもとに、日本語で短くわかりやすく説明してください。"
                "断定できない点はその旨も書いてください。\n\n"
                f"{target_block}"
                "【検索クエリ】\n"
                f"{search_query}\n\n"
                "【検索結果】\n"
                f"{search_results}"
            )
            no_hit = bool(isinstance(research_result, dict) and research_result.get("what_is_this_no_hit"))
            if no_hit:
                prompt += (
                    "\n\n検索では対象の意味を確認できませんでした。"
                    "意味の推測（『たぶん〜』『〜じゃないかな』等）は書かず、確認できなかった旨を明示してください。"
                )

            try:
                reply = await self._call_special_action_model(
                    prompt,
                    task_guidance="検索結果を踏まえて『これは何か』を短く自然に説明すること",
                    subject_text=topic_label or search_query or target_text,
                )
            except Exception as e:
                log.exception("what_is_this model call failed: %s", e)
                if not response_sent:
                    await interaction.followup.send("結果の生成中にエラーが発生しました。")
                    response_sent = True
                return

            if (
                no_hit
                and _is_what_is_this_speculation_guard_enabled is not None
                and _contains_speculation is not None
                and _build_honest_miss_text is not None
                and _is_what_is_this_speculation_guard_enabled()
                and _contains_speculation(reply)
            ):
                reply = _build_honest_miss_text(topic_label)
                log.info("[WHAT_IS_THIS] speculation replaced with honest miss: topic=%s", topic_label)

            description = truncate_text(reply, 4000) or "結果を生成できませんでした。"
            embed = discord.Embed(
                title=f"🔎 『{truncate_text(topic_label, 80)}』を調べました",
                description=description,
                color=discord.Color.teal(),
            )
            await interaction.followup.send(embed=embed)
            response_sent = True

            try:
                self._inject_context_cache(interaction, f"{topic_label}の調査", description)
            except Exception as e:
                log.warning("what_is_this inject context cache failed: %s", e)

            try:
                await self._store_special_action_memory(
                    action_key="what_is_this",
                    guild_id=getattr(getattr(interaction, "guild", None), "id", None),
                    channel_id=getattr(interaction, "channel_id", None),
                    subject_text=topic_label or search_query or target_text,
                    result_text=description,
                )
            except Exception as e:
                log.warning("what_is_this store memory failed: %s", e)

            try:
                self._schedule_investigate_emotion_update(message)
            except Exception as e:
                log.warning("what_is_this schedule emotion update failed: %s", e)
        except Exception as e:
            log.exception("what_is_this_message failed: %s", e)
            if not response_sent:
                await interaction.followup.send("Web検索中にエラーが発生しました。")
                response_sent = True
        finally:
            await self._end_factcheck()

    async def _extract_what_is_this_query(
        self,
        target_text: str,
        fact_context,
        *,
        context_lines: list[str] | None = None,
        user_instruction: str = "",
    ) -> tuple[str, str]:
        keyword_schema = {
            "type": "object",
            "properties": {
                "search_query": {
                    "type": "string",
                    "description": "検索に使う短い語句",
                },
                "topic_label": {
                    "type": "string",
                    "description": "回答見出しに使う短い名称",
                },
            },
            "required": ["search_query", "topic_label"],
            "additionalProperties": False,
        }
        context_blocks = []
        if context_lines:
            recent_context = "\n".join(context_lines[-5:])
            context_blocks.append(f"【直前の会話文脈】\n{recent_context}")
        if user_instruction:
            context_blocks.append(f"【ユーザーの指示・質問】\n{user_instruction}")

        extra_context = "\n\n".join(context_blocks)
        if extra_context:
            extra_context = f"{extra_context}\n\n"

        try:
            extraction_result = await call_ollama_json(
                (
                    "以下の文章やユーザーの質問について『これは何か』を調べたいです。\n"
                    "検索ノイズを減らせる短い検索語と、表示用の短い名称をJSONで返してください。\n"
                    "【最重要ルール】\n"
                    "・【固有名詞・表記の厳格維持】対象文章に含まれる固有名詞（カタカナ語、略称、造語、作品名、人名等）は、勝手に変形・誤字化・連想変換せず、対象文章に書かれている通りの表記を厳格に維持して出力してください。\n"
                    "・【口語・スラング・罵倒語の客観化】対象文章中の口語・俗語・感情語・罵倒表現は、客観的・中立的な一般的な単語に正規化するか除外してください（ただし、次項の『検索対象そのものである語』は除く）。\n"
                    "・【検索対象そのものである語の保持】対象文章が短いフレーズで、その中の特徴的な語（造語・スラング・罵倒語を含む）自体が調べたい対象である場合は、その語を原文の表記のまま検索語に含めること。客観化は検索対象ではない周辺の表現にのみ適用すること。\n"
                    "・検索語は必ず【対象文章】の内容・固有名詞を最優先にしてください。無関係な直前文脈の単語で話題をすり替えること（目的語ハイジャック）は禁止です。\n"
                    "・【対象文章】に書かれていない無関係な単語や勝手な連想を混入させることは絶対に禁止です。\n"
                    "・ユーザーの質問に対象語（例: 『TRPGって何？』の『TRPG』）が含まれている場合は、その対象語を最優先で検索語にしてください。\n"
                    "・直前の会話文脈は、対象文章が代名詞等で対象不明な場合にのみ補完として参照してください。\n"
                    "・検索語は1個または2個までの重要語に絞ってください。\n\n"
                    f"{extra_context}"
                    f"対象文章: {fact_context.enriched_text or target_text}"
                ),
                system_prompt=(
                    "あなたは検索語抽出アシスタントです。"
                    "説明文は返さず、必ずJSONのみを返してください。"
                ),
                schema=keyword_schema,
                model=str(cfg("OLLAMA_CLASSIFIER_MODEL", "classifier-local") or "classifier-local"),
                temperature=float(cfg("OLLAMA_FACT_CHECK_KEYWORD_TEMPERATURE", 0.0) or 0.0),
                think=False,
                timeout_sec=float(cfg("OLLAMA_FACT_CHECK_TIMEOUT_SEC", 45) or 45),
                retries=int(cfg("OLLAMA_FACT_CHECK_RETRIES", 1) or 1),
            )
            search_query = str(extraction_result.get("search_query") or "").strip()
            topic_label = str(extraction_result.get("topic_label") or "").strip()
        except Exception as e:
            log.warning("what_is_this keyword extraction failed: %s", e)
            search_query = ""
            topic_label = ""
            if _salvage_search_query_from_error is not None:
                salvaged_query = _salvage_search_query_from_error(e)
                if salvaged_query:
                    log.info("[FACTCHECK_SALVAGE] what_is_this search query salvaged: %r", salvaged_query)
                    search_query = salvaged_query

        source_text = fact_context.search_query_source_text or target_text
        if search_query:
            search_query = _normalize_search_query_slang(search_query)
            search_query = _restore_target_proper_nouns(search_query, source_text)
            sanitized_query = _sanitize_special_action_query_hallucinations(
                search_query,
                source_text,
                context_lines=context_lines,
                user_instruction=user_instruction,
            )
            if sanitized_query != search_query:
                log.info(
                    "what_is_this search query sanitized: raw=%r -> sanitized=%r",
                    search_query,
                    sanitized_query,
                )
                search_query = sanitized_query

        if search_query and _is_special_action_query_hijacked(
            search_query,
            source_text,
            user_instruction=user_instruction,
        ):
            log.warning(
                "what_is_this search query hijacked by context! extracted=%r target=%r; falling back to target keywords",
                search_query,
                truncate_text(target_text, 80),
            )
            search_query = ""
            topic_label = ""

        if not search_query:
            fallback_source = source_text
            if (
                _shape_fallback_source_text is not None
                and _is_factcheck_fallback_query_shaping_enabled is not None
                and _is_factcheck_fallback_query_shaping_enabled()
            ):
                shaped_source = _shape_fallback_source_text(source_text)
                if shaped_source != source_text:
                    log.info(
                        "[FACTCHECK_FALLBACK] shaped fallback source: path=what_is_this raw=%r shaped=%r",
                        source_text, shaped_source,
                    )
                    fallback_source = shaped_source
            search_query = self._fallback_extract_keywords(
                fallback_source,
                context_lines=context_lines if not _is_special_action_query_hijacked(
                    "dummy", source_text, user_instruction=user_instruction
                ) else None,
                user_instruction=user_instruction,
            )
            search_query = _normalize_search_query_slang(search_query)
            search_query = _restore_target_proper_nouns(search_query, source_text)
        if not topic_label:
            topic_label = search_query
        return search_query, topic_label

    async def _dispatch_what_is_this_research(
        self,
        search_query: str,
        target_text: str,
    ) -> dict[str, Any]:
        """「これ何？」経路の調査ディスパッチ。対象に URL が含まれる場合は browser_read_url を優先する。"""
        text = str(target_text or "")
        extract_urls_fn = globals().get("extract_urls")
        if callable(extract_urls_fn):
            try:
                has_url = bool(extract_urls_fn(text))
            except Exception:
                has_url = bool(re.search(r"https?://\S+", text, flags=re.IGNORECASE))
        else:
            has_url = bool(re.search(r"https?://\S+", text, flags=re.IGNORECASE))

        if has_url:
            log.info(
                "what_is_this target contains URL; prioritizing browser_read_url: query=%r",
                search_query,
            )
            browser_result = await research_dispatch(
                search_query,
                context=target_text,
                mode="browser_read_url",
                max_results=4,
            )
            if isinstance(browser_result, dict):
                summary_text = str(browser_result.get("summary") or "").strip()
                error_text = str(browser_result.get("error") or "").strip()
                if (
                    summary_text
                    and not error_text
                    and summary_text != "URLの読み取りに失敗しました。"
                    and not self._research_results_error_text(browser_result)
                ):
                    return browser_result
            log.info(
                "what_is_this browser_read_url failed or empty; falling back to auto: query=%r",
                search_query,
            )

        if (
            _build_what_is_this_candidates is not None
            and _extract_lookup_term is not None
            and _is_definitional_hit is not None
            and _is_what_is_this_candidates_enabled is not None
            and _is_what_is_this_candidates_enabled()
            and len(text) <= 80
        ):
            candidates = _build_what_is_this_candidates(search_query, search_query)
            if candidates:
                term = _extract_lookup_term(search_query, search_query)
                first_result: dict[str, Any] | None = None
                first_non_error_result: dict[str, Any] | None = None
                for candidate in candidates:
                    result = await research_dispatch(
                        candidate,
                        context=target_text,
                        mode="auto",
                        max_results=4,
                    )
                    hit = _is_definitional_hit(result, term)
                    log.info("[WHAT_IS_THIS] candidate query=%r hit=%s", candidate, hit)
                    if hit:
                        return result
                    if isinstance(result, dict):
                        if first_result is None:
                            first_result = result
                        if first_non_error_result is None and not str(result.get("error") or "").strip():
                            first_non_error_result = result
                    elif first_result is None:
                        first_result = {"summary": str(result or "")}
                chosen = first_non_error_result if first_non_error_result is not None else first_result
                if chosen is not None:
                    merged = dict(chosen)
                    merged["what_is_this_no_hit"] = True
                    return merged

        return await research_dispatch(
            search_query,
            context=target_text,
            mode="auto",
            max_results=4,
        )
