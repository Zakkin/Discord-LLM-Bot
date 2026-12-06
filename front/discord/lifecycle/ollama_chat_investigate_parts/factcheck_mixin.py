"""ファクトチェックの排他ロック・検証可能性分類・検索語抽出・実行フローを担当するMixin。"""
from __future__ import annotations

import logging
import re
import time
from typing import Any, Callable, cast

import discord

from front.discord.utils import clean_user_input_text
from front.discord.lifecycle.factcheck_verdict_guard import guard_degraded_verdict
from lib.config_utils import cfg, cfg_bool
from lib.text_utils import truncate_text
from ollama_bot.common.ollama.structured import call_ollama_json
from harness.agent.tool_registry.adapters.special_action import (
    is_special_action_query_hijacked as _is_special_action_query_hijacked,
    sanitize_special_action_query_hallucinations as _sanitize_special_action_query_hallucinations,
)
from harness.agent.tool_registry.mcp.fact_check.service import (
    build_factcheck_target_context,
    extract_target_text_from_message,
)
from harness.agent.tool_registry.web_research.dispatch import (
    ResearchDispatchMode,
    research_dispatch,
)
from front.discord.lifecycle.ollama_chat_investigate_parts.base import (
    _InvestigatePartsBase,
    _factcheck_salvage_enabled,
    _is_research_fallback_enabled,
    _is_research_timeout_error,
    _salvage_checkability,
    _salvage_checkability_from_error,
    _salvage_search_query_from_error,
)
from front.discord.lifecycle.ollama_chat_investigate_parts.query_text import (
    _fact_check_should_proceed,
    _normalize_search_query_slang,
    _preserve_factcheck_vital_terms,
    _restore_target_proper_nouns,
)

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


class _InvestigateFactcheckMixin(_InvestigatePartsBase):
    async def _try_begin_factcheck(self, *, owner_label: str, request_kind: str) -> bool:
        async with self._factcheck_state_lock:
            if self._factcheck_in_progress:
                return False
            self._factcheck_in_progress = True
            self._factcheck_owner_label = owner_label.strip()
            self._factcheck_owner_started_at = time.time()
            self._factcheck_request_kind = request_kind.strip()
            return True

    async def _end_factcheck(self) -> None:
        async with self._factcheck_state_lock:
            self._factcheck_in_progress = False
            self._factcheck_owner_label = ""
            self._factcheck_owner_started_at = 0.0
            self._factcheck_request_kind = ""

    def _build_factcheck_busy_text(self) -> str:
        owner = self._factcheck_owner_label or "他のユーザー"
        kind = self._factcheck_request_kind or "ファクトチェック"
        started_at = self._factcheck_owner_started_at

        elapsed_text = ""
        if started_at > 0:
            elapsed = max(int(time.time() - started_at), 0)
            if elapsed < 60:
                elapsed_text = f"（開始から{elapsed}秒経過）"
            else:
                minutes = elapsed // 60
                seconds = elapsed % 60
                elapsed_text = f"（開始から{minutes}分{seconds}秒経過）"

        return f"今は {owner} の {kind} を処理中です。結果の出力が終わるまで使えません。{elapsed_text}".strip()

    async def fact_check_message(
        self,
        interaction: discord.Interaction,
        message: discord.Message,
    ) -> None:
        """Discord ContextMenuから呼ばれるエントリーポイント（引数は厳密に2つ）"""
        await self._execute_fact_check(interaction, message)

    async def _execute_fact_check(
        self,
        interaction: discord.Interaction,
        message: discord.Message,
        *,
        research_mode: str | None = None,
    ) -> None:
        """ファクトチェックの内部実行ロジック。"""
        if await self._maybe_block_special_action_for_interaction(interaction, action_name="ファクトチェック"):
            return
        owner_label = self._requester_label_from_interaction(interaction)
        acquired = await self._try_begin_factcheck(
            owner_label=owner_label,
            request_kind="ファクトチェック",
        )
        if not acquired:
            busy_text = self._build_factcheck_busy_text()
            if interaction.response.is_done():
                await interaction.followup.send(busy_text, ephemeral=True)
            else:
                await interaction.response.send_message(busy_text, ephemeral=True)
            return

        try:
            await interaction.response.defer(thinking=True)

            target_text = extract_target_text_from_message(message)
            if not target_text:
                await interaction.followup.send("テキストが含まれていません。")
                return
            fact_context = await build_factcheck_target_context(target_text)

            cid = getattr(interaction, "channel_id", None)
            context_lines = await self._resolve_investigate_context_lines(message, target_text, cid)
            if cfg_bool("FACT_CHECK_CHECKABILITY_GATE_ENABLED", True):
                classification = await self._classify_fact_check_checkability(
                    target_text,
                    fact_context,
                    context_lines=context_lines,
                )
                if not _fact_check_should_proceed(classification):
                    log.info(
                        "fact-check skipped (not checkable): claim_type=%s",
                        (classification or {}).get("claim_type"),
                    )
                    embed = discord.Embed(
                        title="📝 コミュニティノート（AI判定）",
                        description=(
                            "この発言は、発言者ご自身の体験・感想・好みについてのお話のようで、"
                            "Web検索で真偽を確かめられる事実の主張は含まれていませんでした。"
                            "そのため、今回はファクトチェックを行いませんでした。"
                        ),
                        color=discord.Color.dark_theme(),
                    )
                    await interaction.followup.send(embed=embed)
                    return
            query = await self._extract_fact_check_search_query(
                target_text,
                fact_context,
                context_lines=context_lines,
            )
            factcheck_mode = research_mode or str(
                cfg("OLLAMA_FACTCHECK_RESEARCH_MODE", "browser_search") or "browser_search"
            ).strip()
            research_result = await research_dispatch(
                query or target_text,
                context=target_text,
                mode=cast(ResearchDispatchMode, factcheck_mode),
                max_results=3,
                is_fact_check=True,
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
                    "fact_check",
                )
                try:
                    research_result = await research_dispatch(
                        query or target_text,
                        context=target_text,
                        mode="simple_search",
                        max_results=3,
                        is_fact_check=True,
                    )
                except Exception:
                    pass
                search_results = str(research_result.get("summary") or "")
                search_error = self._research_results_error_text(research_result)
            if search_error:
                await interaction.followup.send(search_error)
                return
            target_block = self._build_target_block(target_text, fact_context, header="【対象の発言】")
            prompt = (
                "以下の発言を検索結果と照らし合わせてファクトチェックする。"
                "返答では結論を先に置き、根拠は検索結果から言える範囲だけに絞る。\n"
                "検索結果に対象の事実が直接載っていない場合は、断定せず『検索した範囲では確認できなかった』『根拠が見当たらない』旨を落ち着いて説明する。\n"
                "【多面的検証（前提の分解検証）】\n"
                "・発言のメインの主張や感想だけでなく、文中に含まれる前提条件（作品の期数・時期・登場人物の関係性）、行動の動機や経緯（単なるボケなのか別の理由があるのか）、派生エピソード（空耳や話題の有無）を要素ごとに分解し、検索結果と照らし合わせて事実誤認や正しい経緯を具体的に指摘すること。\n"
                "・前提の期数や登場人物・行動の理由に誤りがある場合は、結論だけでなくその前提の間違いや本来の経緯・エピソードを順序立てて自然に説明してください。\n"
                "【絶対厳守: 比喩・ネットミーム・スラングの字義通り解釈の禁止】\n"
                "・対象文章に含まれる比喩、ネットミーム、スラング、皮肉、逆説的表現（例: 『リアル嘘つきノーランド』＝作中で嘘つきと呼ばれながら実は真実を語っていた人物になぞらえた称賛表現など）を、文字通りの意味（単なる嘘つき等）として字義通りに受け取って真偽判定しないこと。\n"
                "・比喩やミームが含まれる場合は、その比喩が意味している実質的な主張（例: 『引退後に考察が実際に的中したか』）を検証すること。\n"
                "【絶対厳守: 検索結果外の解説・捏造の禁止】\n"
                "・検索結果に直接記載されていない事実（サービスや組織の運営元・親会社・子会社、名称の由来・語源、関係者の情報など）について、自身の記憶や推測で勝手に補足・解説・断定することは固く禁じます。\n"
                "・検索結果に根拠がない場合は、『検索した範囲では、〜という情報は確認できませんでした』『〜に関する根拠は見当たりませんでした』とだけ落ち着いて説明し、それ以上の背景知識を語らないでください。\n"
                "【絶対厳守: 検索結果タイトルや正式名称による用語置換・ハイジャックの禁止】\n"
                "・検索結果スニペットのタイトルや見出し（例: pixiv百科事典の正式名称等）に引きずられて、ユーザーが使った言葉（俗称・あだ名・比喩表現など）を勝手に別の正式名称やすり替えられた名詞（例: 『リアル嘘つきノーランド』を『モンブラン・ノーランド』等）に置き換えて言及することを固く禁じます。必ず対象の発言で主張されている通りの表現・言葉を用いて真偽を説明すること。\n"
                "・検索結果で見つかったWebサイト名（例: 『pixiv百科事典の〜』等）を不自然に主語に据えたり、検索結果の個別記事名に対象をすり替えて論評しないこと。\n"
                "【絶対厳守: ノイズ検索結果の引用抑止と人物誤認防止ガード】\n"
                "・検索結果に対象の話題に関する十分な情報・公式記録が見当たらない場合は、無関係な掲示板の雑談や無関係な漫画記事等のタイトルを引用・列挙しないでください。『検索した範囲では、対象の話題（キャラクターや設定等）に関する十分な事実や公式記録は確認できませんでした』と落ち着いて伝えてください。\n"
                "・対象の発言で使われている固有名詞を、勝手に実在の人物（『〜さん』）と決めつけたり、無関係な相談記事の内容に引きずられて誤認しないこと。\n"
                "【絶対厳守: 資料の沈黙を未確認や誤りの根拠にしないこと】\n"
                "・資料に書かれていないことを、主張の一部が誤りであるかのように列挙・対比しないこと。主張を部分に分けて「ここは正しいが、ここは確認できない」と書く場合、その資料が主張の核心（主張が実際に述べている関係・数値・仕組み）に触れているかを確認し、触れていない資料の沈黙を未確認の根拠にしないこと。資料が核心に触れていない場合は、部分判定をせず「裏付けが取れなかった」とだけ述べること。\n"
                "キャラクターの怯えや恐怖（『怖い』『別の話をしませんか』など）で判定を放棄・拒絶せず、真偽の判定・確認結果として回答すること。\n\n"
                f"{target_block}"
                "【検索結果】\n"
                f"{search_results}"
            )
            try:
                result = await self._call_special_action_model(
                    prompt,
                    task_guidance="真偽判定の結論を出し、前提の間違いや本来の理由・経緯を自然に説明すること",
                    style_guard_key="OLLAMA_FACTCHECK_STYLE_GUARD",
                    subject_text=fact_context.search_query_source_text or target_text,
                )
            except Exception as e:
                log.exception("fact check failed: %s", e)
                await interaction.followup.send("ファクトチェック中にエラーが発生しました。")
                return

            description = truncate_text(result, 4000) or "判定結果を生成できませんでした。"
            try:
                degraded = bool(
                    isinstance(research_result, dict)
                    and research_result.get("summary_degraded")
                )
                guard_enabled = bool(
                    cfg_bool("FACTCHECK_DEGRADED_VERDICT_GUARD_ENABLED", True)
                )
                guarded_description, replaced = guard_degraded_verdict(
                    description,
                    degraded=degraded,
                    enabled=guard_enabled,
                )
                if replaced:
                    description = guarded_description
                    log.info("[FACTCHECK_GUARD] verdict replaced: reason=summary_degraded")
            except Exception as e:
                log.warning("factcheck degraded verdict guard failed (fail-open): %r", e)

            embed = discord.Embed(
                title="📝 コミュニティノート（AI判定）",
                description=description,
                color=discord.Color.dark_theme(),
            )
            await interaction.followup.send(embed=embed)
            self._inject_context_cache(interaction, "ファクトチェック", description)
            await self._store_special_action_memory(
                action_key="fact_check",
                guild_id=getattr(getattr(interaction, "guild", None), "id", None),
                channel_id=getattr(interaction, "channel_id", None),
                subject_text=query or fact_context.search_query_source_text or target_text,
                result_text=description,
            )
            self._schedule_investigate_emotion_update(message)
        finally:
            await self._end_factcheck()

    async def _handle_fact_check_interaction(
        self,
        interaction: discord.Interaction,
        message: discord.Message,
    ) -> None:
        """ファクトチェックのinteractionハンドラ（fact_check_messageへの委譲）。"""
        await self.fact_check_message(interaction, message)

    def _fallback_extract_keywords(
        self,
        target_text: str,
        *,
        context_lines: list[str] | None = None,
        user_instruction: str = "",
    ) -> str:
        def _clean(t: str) -> str:
            cleaned = clean_user_input_text(t, remove_urls=True)
            cleaned = re.sub(r"[!！?？^○^~〜()（）「」『』【】\[\]<>]+", " ", cleaned)
            stop_phrases = (
                "教えてあげる", "教えてほしい", "教えて", "教えろ", "について",
                "んですよね", "なんですよね", "つまりそう言う事", "そういうこと",
                "どういうこと", "どういう意味", "本当ですか", "本当か", "嘘ですか",
                "デマですか", "検証して", "調べて", "ファクトチェック", "って何なのか",
                "って何", "ってなに", "とは何", "とはなに", "とは",
            )
            for sp in stop_phrases:
                cleaned = cleaned.replace(sp, " ")
            return re.sub(r"\s+", " ", cleaned).strip()

        inst_clean = _clean(user_instruction) if user_instruction else ""
        target_clean = _clean(target_text)

        skip_words = {"いいえ", "はい", "そう", "うん", "ううん", "ない", "ある", "これ", "それ", "あれ", "どれ"}
        context_terms: list[str] = []
        if context_lines:
            for line in reversed(context_lines[-4:]):
                cleaned_line = _clean(line)
                if ":" in cleaned_line:
                    cleaned_line = cleaned_line.split(":", 1)[-1].strip()
                words = [w for w in re.split(r"[\s、。,.]+", cleaned_line) if len(w) >= 2 and w not in skip_words]
                for w in words:
                    if w not in target_clean and w not in inst_clean and w not in context_terms:
                        context_terms.append(w)
                    if len(context_terms) >= 2:
                        break
                if len(context_terms) >= 2:
                    break

        parts: list[str] = []
        if inst_clean:
            parts.append(inst_clean)
        if target_clean and target_clean != inst_clean:
            parts.append(target_clean)
        if context_terms:
            parts.extend(reversed(context_terms))

        combined = " ".join(parts).strip()
        combined = _normalize_search_query_slang(combined)
        return truncate_text(combined, 120) or truncate_text(user_instruction or target_text, 60)

    async def _classify_fact_check_checkability(
        self,
        target_text: str,
        fact_context,
        *,
        context_lines: list[str] | None = None,
    ) -> dict[str, Any] | None:
        """対象文が「Web検索で検証可能な事実主張」を含むか分類する。

        失敗・タイムアウト・不正な応答の場合は None を返し、呼び出し側は
        従来通りチェックを続行する（fail-open）。
        """
        checkability_schema = {
            "type": "object",
            "properties": {
                "checkable": {
                    "type": "boolean",
                    "description": "Web検索で真偽を検証できる外部世界の事実主張が含まれていれば true",
                },
                "claim_type": {
                    "type": "string",
                    "description": "fact / hearsay / opinion / personal_experience / question / other のいずれか",
                },
                "reason": {
                    "type": "string",
                    "description": "判定理由を短く",
                },
            },
            "required": ["checkable", "claim_type"],
            "additionalProperties": False,
        }
        context_block = ""
        if context_lines:
            context_block = "\n" + "\n".join(context_lines[-5:]) + "\n\n"
        prompt = (
            "次の発言が、Web検索で真偽を検証できる「外部世界の事実主張」を含んでいるか判定してください。\n"
            "\n"
            "・実在の人物・組織・作品・出来事・数値・日付など、発言者以外の事柄についての事実の主張や伝聞（「〜らしい」「〜だって」等の噂話を含む）が含まれている。\n"
            "・発言の中に検証できる事実主張が1つでもあれば true（体験談と混ざっていても true）。\n"
            "\n"
            "・発言者自身の行動・体験・感想・好み・体調・予定だけが語られていて、外部世界の事実主張が無い。\n"
            "・単なる感想、相槌、質問、ジョークで、検証すべき事実の主張が無い。\n"
            "claim_type は、fact（事実主張）/ hearsay（伝聞・噂）/ opinion（意見・感想）/ personal_experience（自身の体験）/ question（質問）/ other（その他）から最も近いものを選んでください。\n\n"
            f"{context_block}"
            f"対象の発言: {fact_context.enriched_text or target_text}"
        )
        try:
            result = await call_ollama_json(
                prompt,
                system_prompt=(
                    "あなたはファクトチェックの対象選別を行う分類器です。"
                    "指定されたJSON形式でのみ回答してください。"
                ),
                schema=checkability_schema,
                model=str(cfg("OLLAMA_CLASSIFIER_MODEL", "classifier-local") or "classifier-local"),
                temperature=0.0,
                think=False,
                timeout_sec=float(cfg("FACT_CHECK_CHECKABILITY_TIMEOUT_SEC", 30) or 30),
                retries=0,
            )
        except Exception as e:
            log.warning("fact-check checkability classification failed (proceeding): %r", e)
            if _salvage_checkability_from_error is not None:
                salvaged = _salvage_checkability_from_error(e)
                if salvaged is not None:
                    log.info("[FACTCHECK_SALVAGE] checkability salvaged: %r", salvaged)
                    return salvaged
            return None
        if not isinstance(result, dict) or "checkable" not in result:
            if (
                isinstance(result, dict)
                and _salvage_checkability is not None
                and _factcheck_salvage_enabled is not None
                and _factcheck_salvage_enabled()
            ):
                salvaged_res = _salvage_checkability(result)
                if salvaged_res is not None:
                    log.info("[FACTCHECK_SALVAGE] checkability salvaged from result: %r", salvaged_res)
                    return salvaged_res
            log.warning("fact-check checkability classification returned invalid result (proceeding): %r", result)
            return None
        log.info(
            "fact-check checkability: checkable=%s claim_type=%s reason=%s",
            result.get("checkable"),
            result.get("claim_type"),
            str(result.get("reason") or "")[:120],
        )
        return result

    async def _extract_fact_check_search_query(
        self,
        target_text: str,
        fact_context,
        *,
        context_lines: list[str] | None = None,
        user_instruction: str = "",
    ) -> str:
        keyword_schema = {
            "type": "object",
            "properties": {
                "search_query": {
                    "type": "string",
                    "description": "ウェブ検索用のスペース区切りのキーワード",
                }
            },
            "required": ["search_query"],
            "additionalProperties": False,
        }
        context_blocks: list[str] = []
        if context_lines:
            recent_context = "\n".join(context_lines[-5:])
            context_blocks.append(f"【直前の会話文脈】\n{recent_context}")
        if user_instruction:
            context_blocks.append(f"【ユーザーの指示・着眼点】\n{user_instruction}")

        extra_context = "\n\n".join(context_blocks)
        if extra_context:
            extra_context = f"{extra_context}\n\n"

        keyword_prompt = (
            "以下の文章から、真偽を確かめるためのウェブ検索キーワードを抽出してください。\n"
            "【最重要ルール】\n"
            "・【固有名詞・表記の厳格維持】対象文章に含まれる固有名詞（カタカナ語、略称、造語、作品名、人名等）は、勝手に変形・誤字化・連想変換せず、対象文章に書かれている通りの表記（例: 『チョカグ』）を100%厳格に維持して出力してください。\n"
            "・【口語・スラング・罵倒語の客観化】対象文章中の無関係な口語・俗語・感情語・罵倒表現（例: 『ガキ』『やつ』『クソ』等）は検索エンジンでノイズを誘発するため、客観的・中立的な一般的な単語（例: 『子供』『双子』）に正規化するか除外してください。ただし、検証対象となっている固有の呼称、ネットミーム、空耳、カギ括弧付きのフレーズ（例: 『かじゅき』）、および前提となっている時期・期数（例: 『第1期』）は絶対に削ぎ落とさずクエリに残すこと。\n"
            "・検索キーワードは必ず【対象の文章】の内容・固有名詞・主要キーワード（事件・サービス名・主題など）を主軸にしてください。\n"
            "・【前提条件・時期・複数論点の維持】下流の検索システムで多角的な検証（Query Fan-out）を行うため、単一の短い単語列に無理やり潰しすぎず、前提となる時期・期数（例: 『第1期』）、行動の動機・理由、特有の呼称や空耳・ネットミーム（例: 『かじゅき』）など、検証に必要な観点・重要語を漏れなく含めてください（2〜4語に無理に絞る必要はありません）。\n"
            "・【対象の文章】に書かれていない無関係な単語・固有名詞・勝手な連想（関連しそうな別ゲーム・別サービス・思いつきなど）を混入させることは絶対に禁止です。必ず対象文章に実際に存在する語句や、主張の核となる語句（サービス名・語源・主題など）のみを抽出してください。\n"
            "・比喩やネットミーム表現（例: 『リアル嘘つきノーランド』など）が含まれる場合、文字通りの意味にとらわれず、検証すべき実質的な主張・主題（対象人物・事件・的中・引退など）のキーワードを抽出してください。\n"
            "・直前の会話文脈にある無関係な単語（他人の雑談の主語や固有名詞など）を混入させて対象文章の話題をすり替えること（目的語ハイジャック）は厳禁です。\n"
            "・直前の会話文脈は、【対象の文章】が『これ』『それ』などの代名詞だけで対象が完全に不明な場合にのみ補完として参照してください。対象の文章自体に名詞や具体的な内容がある場合は、直前の会話文脈を無視してください。\n\n"
            f"{extra_context}"
            f"対象の文章: {fact_context.enriched_text or target_text}"
        )

        try:
            extraction_result = await call_ollama_json(
                keyword_prompt,
                system_prompt=(
                    "あなたは優秀な検索アシスタントです。"
                    "事実確認に最適な検索キーワードのみをJSONで返します。"
                ),
                schema=keyword_schema,
                model=str(cfg("OLLAMA_CLASSIFIER_MODEL", "classifier-local") or "classifier-local"),
                temperature=float(cfg("OLLAMA_FACT_CHECK_KEYWORD_TEMPERATURE", 0.0) or 0.0),
                think=False,
                timeout_sec=float(cfg("OLLAMA_FACT_CHECK_TIMEOUT_SEC", 45) or 45),
                retries=int(cfg("OLLAMA_FACT_CHECK_RETRIES", 1) or 1),
            )
            search_query = str(extraction_result.get("search_query") or "").strip()
        except Exception as e:
            log.error("fact-check keyword extraction failed: %r", e)
            search_query = ""
            if _salvage_search_query_from_error is not None:
                salvaged_query = _salvage_search_query_from_error(e)
                if salvaged_query:
                    log.info("[FACTCHECK_SALVAGE] search query salvaged: %r", salvaged_query)
                    search_query = salvaged_query

        source_text = fact_context.search_query_source_text or target_text
        if search_query:
            search_query = _normalize_search_query_slang(search_query)
            search_query = _restore_target_proper_nouns(search_query, source_text)
            search_query = _preserve_factcheck_vital_terms(search_query, source_text)
            sanitized_query = _sanitize_special_action_query_hallucinations(
                search_query,
                source_text,
                context_lines=context_lines,
                user_instruction=user_instruction,
            )
            if sanitized_query != search_query:
                log.info(
                    "fact-check search query sanitized: raw=%r -> sanitized=%r",
                    search_query,
                    sanitized_query,
                )
                search_query = sanitized_query
            search_query = _preserve_factcheck_vital_terms(search_query, source_text)

        if search_query and _is_special_action_query_hijacked(
            search_query,
            source_text,
            user_instruction=user_instruction,
        ):
            log.warning(
                "fact-check search query hijacked by context! extracted=%r target=%r; falling back to target keywords",
                search_query,
                truncate_text(target_text, 80),
            )
            search_query = ""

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
                        "[FACTCHECK_FALLBACK] shaped fallback source: path=fact_check raw=%r shaped=%r",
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
            search_query = _preserve_factcheck_vital_terms(search_query, source_text)
        return search_query
