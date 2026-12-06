"""「要約」「わかりやすい解説」および調査文脈解決を担当するMixin。"""
from __future__ import annotations

import logging
import re
from typing import Any

import discord

from front.discord.common.discord_helpers import resolve_reference_message
from front.discord.utils import clean_user_input_text
from lib.text_utils import extract_urls, truncate_text
from harness.agent.tool_registry.mcp.fact_check.service import (
    build_factcheck_target_context,
    extract_target_text_from_message,
)
from harness.agent.tool_registry.web_research.dispatch import research_dispatch
from front.discord.lifecycle.ollama_chat_investigate_parts.base import _InvestigatePartsBase

log = logging.getLogger("ollama_bot.ollama_chat")


class _InvestigateSummarizeMixin(_InvestigatePartsBase):
    async def _resolve_summarize_body_text(
        self,
        target_text: str,
        fact_context: Any,
    ) -> str:
        """要約対象の本文を解決する。URL を含む場合は browser_read_url で本文を取得する。"""
        fallback_text = str(getattr(fact_context, "enriched_text", "") or target_text or "")
        text = str(target_text or "")
        extract_urls_fn = globals().get("extract_urls")
        if callable(extract_urls_fn):
            try:
                has_url = bool(extract_urls_fn(text))
            except Exception:
                has_url = bool(re.search(r"https?://\S+", text, flags=re.IGNORECASE))
        else:
            has_url = bool(re.search(r"https?://\S+", text, flags=re.IGNORECASE))

        if not has_url:
            return fallback_text

        try:
            research_result = await research_dispatch(
                target_text,
                context=target_text,
                mode="browser_read_url",
                max_results=2,
            )
        except Exception as e:
            log.warning("summarize browser_read_url failed: %s", e)
            return fallback_text

        if not isinstance(research_result, dict):
            return fallback_text

        error_text = str(research_result.get("error") or "").strip()
        if error_text:
            return fallback_text

        summary_raw = str(research_result.get("summary") or "").strip()
        if summary_raw == "URLの読み取りに失敗しました。" or self._search_results_error_text(summary_raw):
            summary_raw = ""

        parts: list[str] = []
        seen: set[str] = set()

        def _add_part(raw_value: Any) -> None:
            val = str(raw_value or "").strip()
            if not val or val in seen:
                return
            if any(val in existing for existing in parts):
                return
            seen.add(val)
            parts.append(val)

        if summary_raw:
            _add_part(summary_raw)

        sources = research_result.get("sources")
        if isinstance(sources, list):
            for source in sources:
                if not isinstance(source, dict):
                    continue
                _add_part(source.get("content_text"))
                _add_part(source.get("content_excerpt"))

        combined = "\n\n".join(parts).strip()
        if len(combined) > 6000:
            combined = combined[:6000].strip()

        if combined:
            log.info(
                "summarize resolved body via browser_read_url: chars=%d",
                len(combined),
            )
            return combined

        return fallback_text

    async def summarize_message(
        self,
        interaction: discord.Interaction,
        message: discord.Message,
    ) -> None:
        if await self._maybe_block_special_action_for_interaction(interaction, action_name="要約"):
            return
        await interaction.response.defer(thinking=True)

        target_text = extract_target_text_from_message(message)
        if not target_text:
            await interaction.followup.send("対象のテキストが見つかりません。")
            return
        fact_context = await build_factcheck_target_context(target_text)
        body_text = await self._resolve_summarize_body_text(target_text, fact_context)

        prompt = (
            "以下の文章やURL解決結果を日本語でざっくり要約してください。"
            "重要な論点だけを拾い、推測は書かないでください。\n\n"
            "【対象文章】\n"
            f"{body_text}"
        )

        try:
            reply = await self._call_special_action_model(
                prompt,
                task_guidance="要点だけを短く自然に要約すること",
                subject_text=fact_context.search_query_source_text or target_text,
            )
        except Exception as e:
            log.exception("summarize_message failed: %s", e)
            await interaction.followup.send("要約中にエラーが発生しました。")
            return

        description = truncate_text(reply, 4000) or "要約結果を生成できませんでした。"
        embed = discord.Embed(
            title="📝 要約結果",
            description=description,
            color=discord.Color.blurple(),
        )
        await interaction.followup.send(embed=embed)
        self._inject_context_cache(interaction, "要約", description)
        await self._store_special_action_memory(
            action_key="summarize",
            guild_id=getattr(getattr(interaction, "guild", None), "id", None),
            channel_id=getattr(interaction, "channel_id", None),
            subject_text=fact_context.search_query_source_text or target_text,
            result_text=description,
        )
        self._schedule_investigate_emotion_update(message)

    async def simplify_message(
        self,
        interaction: discord.Interaction,
        message: discord.Message,
    ) -> None:
        if await self._maybe_block_special_action_for_interaction(interaction, action_name="わかりやすい解説"):
            return
        await interaction.response.defer(thinking=True)

        target_text = extract_target_text_from_message(message)
        if not target_text:
            await interaction.followup.send("対象のテキストが見つかりません。")
            return
        fact_context = await build_factcheck_target_context(target_text)

        prompt = (
            "以下の文章や発言について、それが事実かどうか（真偽判定・ファクトチェック・正誤の検証）は一切行わず、"
            "『発言者が何を言っているのか』『どういう意味・理屈なのか』を、誰にでも直感的に理解できるように日本語でわかりやすく噛み砕いて解説してください。\n\n"
            "【解説の重要ルール】\n"
            "・事実関係の正誤や信憑性を検証・判定せず、発言の言わんとしている中身自体の説明に集中すること\n"
            "・難しい専門用語や抽象的な表現は、身近な例えや平易な言葉に言い換えること\n"
            "・『要するにこういうこと』という核心を最初につかみ、仕組みや背景をわかりやすく解きほぐすこと\n\n"
            "【対象文章】\n"
            f"{fact_context.enriched_text or target_text}"
        )

        try:
            reply = await self._call_special_action_model(
                prompt,
                task_guidance="発言の真偽を検証せず、言っている内容や意味を身近な言葉でわかりやすく噛み砕いて解説すること",
                subject_text=fact_context.search_query_source_text or target_text,
            )
        except Exception as e:
            log.exception("simplify_message failed: %s", e)
            await interaction.followup.send("解説中にエラーが発生しました。")
            return

        description = truncate_text(reply, 4000) or "解説結果を生成できませんでした。"
        embed = discord.Embed(
            title="📘 わかりやすい解説",
            description=description,
            color=discord.Color.green(),
        )
        await interaction.followup.send(embed=embed)
        self._inject_context_cache(interaction, "わかりやすい解説", description)
        await self._store_special_action_memory(
            action_key="simplify",
            guild_id=getattr(getattr(interaction, "guild", None), "id", None),
            channel_id=getattr(interaction, "channel_id", None),
            subject_text=fact_context.search_query_source_text or target_text,
            result_text=description,
        )
        self._schedule_investigate_emotion_update(message)

    def _get_investigate_context_lines(self, cid: int | None, limit: int = 5) -> list[str]:
        if cid is None:
            return []
        cache = getattr(self, "channel_context_cache", None)
        if not isinstance(cache, dict) or cid not in cache:
            return []
        cached_q = cache[cid]
        lines: list[str] = []
        for item in list(cached_q)[-limit:]:
            line_str = str(item.get("line") or "").strip()
            if line_str:
                lines.append(line_str)
        return lines

    def _is_self_contained_investigate_target(self, target_text: str) -> bool:
        """対象メッセージ自身が十分に自立した内容を持ち、直前雑談キャッシュを必要としないか判定する。"""
        text = str(target_text or "").strip()
        if not text:
            return False
        if re.search(r"https?://", text):
            return True
        cleaned = clean_user_input_text(text, remove_urls=True)
        substantive = re.sub(
            r"(?:これ|それ|あれ|どれ|この|その|あの|どの|本当|ほんと|マジ|嘘|うそ|デマ|確認|どう|どうなの|教えて|詳しく|調べて|ファクトチェック|って何|とは|何|なに)",
            "",
            cleaned,
        ).strip()
        if len(substantive) >= 8:
            return True
        kanji_katakana = re.findall(r"[\u4e00-\u9fff\u30a0-\u30ffA-Za-z0-9]{2,}", substantive)
        if kanji_katakana and sum(len(w) for w in kanji_katakana) >= 4:
            return True
        return False

    async def _resolve_investigate_context_lines(
        self,
        message: discord.Message,
        target_text: str,
        cid: int | None,
    ) -> list[str]:
        """調査対象メッセージの最適な文脈（返信親メッセージ最優先、自立時は直前雑談遮断）を解決する。"""
        # 1. 返信先（Reply parent）があれば最優先文脈とする
        try:
            ref_msg = await resolve_reference_message(message)
            if ref_msg:
                ref_text = extract_target_text_from_message(ref_msg)
                if ref_text:
                    author_name = getattr(getattr(ref_msg, "author", None), "display_name", "") or "相手"
                    return [f"{author_name}: {ref_text}"]
        except Exception as e:
            log.warning("failed to resolve reference message for investigate: %s", e)

        # 2. 対象テキスト自身が自立している場合は直前雑談キャッシュを渡さない（目的語ハイジャック防止）
        if self._is_self_contained_investigate_target(target_text):
            return []

        # 3. 自立していない短い代名詞文の場合のみ直前雑談キャッシュを参照
        return self._get_investigate_context_lines(cid, limit=5)
