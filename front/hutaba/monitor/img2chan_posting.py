"""img.2chan.netへの投稿生成、投稿実行、スレ監視ループを担当するMixin。
DiscordメッセージからimgスレURLを拾い、遅延投稿・返信追跡・結果報告までを行います。
"""
from __future__ import annotations

import asyncio
from collections import Counter
import contextlib
import difflib
import inspect
import random
import re
import time
import unicodedata
from typing import Any, Iterable, Sequence

import discord

from ollama_bot.common.discord_helpers import author_id, channel_id, content
from harness.agent.memory_manager.logic import get_relevant_memories, get_user_habit_profile_lines
from ollama_bot.common.ollama_helpers import extract_first_user_facing_reply, looks_like_abnormal_assistant_reply, looks_like_parrot_reply, sanitize_generated_reply, truncate_text
from ollama_bot.ollama_chat_.ollama_chat_helpers import _get_channel_kind
from front.hutaba.monitor.img2chan_context import _get_img2chan_helper, cfg, cfg_bool, cfg_float, cfg_int, log
from front.hutaba.utils import _IMG_THREAD_URL_PATTERN, normalize_img_thread_url
from lib.config_utils import cfg_persona_namespace as _cfg_persona_namespace
from lib.text_utils import compact_exception_message as _compact_exception_message

try:
    from front.hutaba.client.img2chan import _normalize_img_post_no  # type: ignore[attr-defined]
except Exception:
    def _normalize_img_post_no(value: object) -> str:
        text = str(value or "").strip()
        if not text:
            return ""
        match = re.search(r"No\.(\d+)", text, flags=re.IGNORECASE)
        if match:
            return match.group(1)
        match = re.search(r"(?<!\d)(\d{6,})(?!\d)", text)
        return match.group(1) if match else ""

try:
    from harness.agent.prompt_parser.prompt_manager.budget import sanitize_memory_candidates
except Exception:
    def sanitize_memory_candidates(memory_lines: list[str], last_assistant_text: str = "") -> list[str]:
        return [str(line).strip() for line in memory_lines if str(line).strip()]

try:
    from harness.agent.prompt_parser.parser.validation import (
        find_persona_tone_loss,
        persona_tone_reason_message,
    )
except ImportError:
    # harness 側の実装が無い環境でも単体動作するフォールバック（口調検査は無効化）
    def find_persona_tone_loss(
        body: str,
        *,
        first_person: str = "",
        exempt_max_chars: int = 20,
        markers: Iterable[str] | None = None,
    ) -> str | None:
        return None

    def persona_tone_reason_message(code: str | None) -> str:
        return str(code or "")

try:
    from harness.agent.tool_registry.web_research.helpers import extract_named_term_candidates
except Exception:
    extract_named_term_candidates = None  # type: ignore[assignment]

try:
    from harness.agent.memory_manager.logic import (
        SlangEntry,
        filter_query_terms_by_slang,
        format_slang_guidance_for_prompt,
        lookup_slang_in_text,
    )
except (ImportError, AttributeError):
    # 他モジュール未完了時・単体テスト用のセーフフォールバック
    _LOCAL_PREFIX_SLANG = {"すみフラ", "うろフラ", "フラ"}
    SlangEntry = dict[str, Any]  # type: ignore[misc,assignment]

    def lookup_slang_in_text(text: str) -> list[dict[str, Any]]:  # type: ignore[misc]
        matched = []
        for term in _LOCAL_PREFIX_SLANG:
            if term in text:
                matched.append({
                    "term": term,
                    "meaning": "質問・相談の前置き略語",
                    "guidance": "キャラクター名や作品名ではなく、質問・相談の前置き略語です。",
                    "strip_from_query": True,
                })
        return matched

    def filter_query_terms_by_slang(terms: list[str]) -> list[str]:
        return [t for t in terms if t.strip() not in _LOCAL_PREFIX_SLANG and not any(p in t for p in ("すみフラ", "うろフラ"))]

    def format_slang_guidance_for_prompt(entries: list[dict[str, Any]]) -> list[str]:  # type: ignore[misc]
        return [f"- 『{e['term']}』: {e.get('guidance', e.get('meaning', ''))}" for e in entries if 'term' in e]

try:
    from harness.agent.hooks import POST_PRE_SEND, HookContext, run_hooks
    _HOOKS_AVAILABLE = True
except Exception:  # pragma: no cover - フック基盤が無い環境では無効化
    _HOOKS_AVAILABLE = False

try:
    import harness.agent.prompt_parser.prompt_manager.discussed_topics as _discussed_topics
    discussed_topics: Any = _discussed_topics
except Exception:
    discussed_topics = None

lessons: Any
try:
    import harness.agent.prompt_parser.prompt_manager.lessons as _lessons
    lessons = _lessons
except Exception:
    lessons = None

find_ungrounded_image_claims: Any
try:
    from harness.agent.prompt_parser.parser.image_claims import (
        find_ungrounded_image_claims as _find_ungrounded_image_claims,
    )
    find_ungrounded_image_claims = _find_ungrounded_image_claims
except Exception:
    find_ungrounded_image_claims = None

_build_video_caution_note: Any
_collect_self_names: Any
_is_self_name_guard_enabled: Any
_is_video_caution_enabled: Any
_strip_self_name_vocative: Any
try:
    from front.hutaba.monitor.img2chan_reply_guards import (
        build_video_caution_note as _build_video_caution_note_impl,
        collect_self_names as _collect_self_names_impl,
        is_self_name_guard_enabled as _is_self_name_guard_enabled_impl,
        is_video_caution_enabled as _is_video_caution_enabled_impl,
        strip_self_name_vocative as _strip_self_name_vocative_impl,
    )
    _build_video_caution_note = _build_video_caution_note_impl
    _collect_self_names = _collect_self_names_impl
    _is_self_name_guard_enabled = _is_self_name_guard_enabled_impl
    _is_video_caution_enabled = _is_video_caution_enabled_impl
    _strip_self_name_vocative = _strip_self_name_vocative_impl
except Exception:
    _build_video_caution_note = None
    _collect_self_names = None
    _is_self_name_guard_enabled = None
    _is_video_caution_enabled = None
    _strip_self_name_vocative = None

from front.hutaba.monitor.img2chan_candidate_compare import (
    append_hutaba_candidate,
    build_hutaba_compare_context,
    record_hutaba_candidate_compare,
    resolve_hutaba_candidate_count,
    select_best_hutaba_candidate,
)

_is_quoted_image_priority_enabled: Any
_order_context_image_candidates: Any
try:
    from front.hutaba.monitor.img2chan_image_priority import (
        is_quoted_image_priority_enabled as _is_quoted_image_priority_enabled_impl,
        order_context_image_candidates as _order_context_image_candidates_impl,
    )
    _is_quoted_image_priority_enabled = _is_quoted_image_priority_enabled_impl
    _order_context_image_candidates = _order_context_image_candidates_impl
except Exception:
    _is_quoted_image_priority_enabled = None
    _order_context_image_candidates = None

from front.hutaba.monitor.img2chan_posting_parts.grounding import (
    _BORROWED_PREMISE_PATTERNS,
    _COMMON_KATAKANA_NON_PERSON_WORDS,
    _CONDITIONAL_REASONING_RE,
    _KATAKANA_TOKEN_RE,
    _PERSON_CONTEXT_PATTERN,
    _PERSON_FULLNAME_RE,
    _SAFETY_QUESTION_RE,
    _UNCONDITIONAL_REASSURANCE_RE,
    _classify_hutaba_reply_for_research,
    _find_hutaba_consultation_target_reply,
    _persona_tone_example_clause,
    _resolve_persona_tone_markers,
    find_borrowed_premise,
    find_collapsed_terms,
    find_unconditional_reassurance,
    find_ungrounded_person_names,
    strip_premise_grounding_sentences,
    strip_ungrounded_person_sentences,
)
from front.hutaba.monitor.img2chan_posting_parts.terms_and_media import (
    _ALPHANUM_TERM_RE,
    _BRACKETED_TERM_RE,
    _HUTABA_ATTACHED_IMAGE_RE,
    _HUTABA_CONSULTATION_RE,
    _HUTABA_CONSULTATION_TERM_STOPWORDS,
    _HUTABA_CONTEXT_RECENT_REPLY_LIMIT,
    _HUTABA_FILENAME_TOKEN_RE,
    _HUTABA_IMAGE_QUESTION_RE,
    _HUTABA_INTERROGATIVE_RE,
    _HUTABA_LINE_POST_NO_RE,
    _HUTABA_QUESTION_RE,
    _HUTABA_RHETORICAL_OPINION_RE,
    _HUTABA_RHETORICAL_TAG_RE,
    _HUTABA_SHORT_POST_NO_RE,
    _HUTABA_STOPWORDS,
    _HUTABA_TERM_SYNONYM_GROUPS,
    _HUTABA_TERM_SYNONYM_MAP,
    _HUTABA_TOPIC_STOPWORDS,
    _HUTABA_VIDEO_MEDIA_RE,
    _KATAKANA_TERM_RE,
    _collect_hutaba_prompt_context_replies,
    _drop_phrase_component_tokens,
    _extract_hutaba_attached_image_urls,
    _extract_hutaba_named_terms,
    _extract_hutaba_non_quote_body,
    _extract_hutaba_post_no_key,
    _has_hutaba_unsupported_media,
    _is_hutaba_context_image_caption_enabled,
    _resolve_hutaba_caption_fn,
    _strip_hutaba_quote_lines,
)
from front.hutaba.monitor.img2chan_posting_parts.context_mixin import _Img2chanContextMixin
from front.hutaba.monitor.img2chan_posting_parts.execution_mixin import _Img2chanExecutionMixin
from front.hutaba.monitor.img2chan_posting_parts.policy_mixin import _Img2chanPolicyMixin
from front.hutaba.monitor.img2chan_posting_parts.patrol_mixin import _Img2chanPatrolMixin
from front.hutaba.monitor.img2chan_posting_parts.text_guards import (
    ParrotReason,
    _CHIMERA_GENERIC_TERMS,
    _CHIMERA_TERM_RE,
    _HUTABA_ANGER_OR_DENIAL_PATTERNS,
    _HUTABA_HONORIFIC_NAME_PATTERN,
    _HUTABA_META_COMMENTARY_RE,
    _HUTABA_META_SEARCH_REPORT_RE,
    _IMG2CHAN_SENTENCE_SPLIT_RE,
    _OPENING_HOOK_ECHO_ANCHOR_PREFIX_RE,
    _OPENING_HOOK_ECHO_LEADING_DELIM_RE,
    _OPENING_HOOK_ECHO_SPLIT_RE,
    _REQUEST_THREAD_PATTERN,
    _SELF_PROJECTION_SYMPATHY_RE,
    _SIBLING_PERSONA_SUFFIX_RE,
    _SIBLING_SYNONYM_PAIRS,
    _SOLUTION_HINT_MARKER_RE,
    _STREAM_TITLE_KEYWORD_PATTERN,
    _STREAM_URL_PATTERN,
    _build_hutaba_post_emotion_reason,
    _clean_hutaba_thought_tags,
    _collect_sibling_reply_texts,
    _extract_chimera_content_terms,
    _extract_hutaba_comment_snippet,
    _extract_hutaba_post_no_str,
    _extract_hutaba_thread_topic_snippet,
    _extract_opening_hook_echo_body,
    _img2chan_comment_overlaps_siblings,
    _img2chan_matched_all_own,
    _img2chan_opening_hook_echo,
    _img2chan_order_violation_action,
    _img2chan_output_order_violated,
    _img2chan_sentence_count,
    _img2chan_should_skip_salvaged,
    _is_hutaba_thread_expiring_soon,
    _is_img2chan_request_thread,
    _is_img2chan_stream_or_live_thread,
    _is_reply_to_hutaba_target,
    _looks_like_hutaba_anger_or_denial,
    _normalize_for_sibling_plagiarism_check,
    _normalize_img2chan_sentence,
    _normalize_opening_hook_echo_text,
    _parse_hutaba_post_no_int,
    _post_shape_observer,
    _safe_hutaba_reply_int,
    _sanitize_hutaba_reply_text,
    _split_img2chan_sentences,
    REACTION_DENIAL_PATTERNS,
    find_chimera_sentences,
    find_reaction_denial_reason,
    is_reaction_denial_reply,
)
from front.hutaba.monitor.img2chan_posting_parts.reaction_reply_guard import (
    REACTION_DENIAL_RETRY_VARIANT,
    apply_hutaba_reaction_reply_hint,
    check_hutaba_reaction_denial_guard,
    log_hutaba_denial_guard_regenerated,
)


if _HOOKS_AVAILABLE:
    from harness.agent.hooks import register_hook
    register_hook(POST_PRE_SEND, "post_shape_observer", _post_shape_observer, order=100)


from typing import TYPE_CHECKING


if TYPE_CHECKING:
    from ollama_bot.ollama_chat_.ollama_chat_types import OllamaChatProtocol
    _Img2chanPostingBase = OllamaChatProtocol
else:
    _Img2chanPostingBase = object


class _Img2chanPostingMixin(
    _Img2chanContextMixin,
    _Img2chanExecutionMixin,
    _Img2chanPolicyMixin,
    _Img2chanPatrolMixin,
    _Img2chanPostingBase,
):
    async def _generate_hutaba_reply(
        self,
        message: discord.Message | None,
        url: str,
        *,
        thread: dict[str, Any],
        thread_state: dict[str, Any],
        target_reply: dict[str, Any] | None = None,
        quoted_own_posts: list[dict[str, Any]] | None = None,
        requester_text: str = "",
    ) -> tuple[str, list[str], list[int]]:
        """Discord返信生成機構を活用したふたば（img）向けレス文の生成。
        スレ本文・レス履歴を会話ターンへマッピングし、思考タグ除去・相手呼称排除を行って自然な短文レスを生成。
        """
        helper = _get_img2chan_helper()
        max_chars = max(cfg_int("IMG2CHAN_POST_MAX_CHARS", 120), 20)
        character_guidance = self._img2chan_character_guidance()

        # スレッド全投稿リスト（OP + 最序盤レス + 取得レス）を確保
        posts = list(thread.get("posts") or [])
        if not posts:
            op_post_no = str(thread.get("op_post_no") or "").strip()
            op_text = str(thread.get("op_text") or "").strip()
            op_caption = str(thread.get("op_image_caption") or "").strip()
            if op_caption:
                op_text = f"{op_text}\n[スレ画内容: {op_caption}]" if op_text else f"[スレ画内容: {op_caption}]"
            if op_post_no or op_text:
                posts.append({
                    "post_no": op_post_no,
                    "number": 0,
                    "text": op_text,
                    "is_op": True,
                })
            seen_keys: set[tuple[str, int]] = set()
            replies_source = list(thread.get("all_replies") or [*list(thread.get("early_replies") or []), *list(thread.get("replies") or [])])
            for reply in replies_source:
                if isinstance(reply, dict):
                    p_no = str(reply.get("post_no") or "").strip()
                    r_no = int(reply.get("number") or 0)
                    key = (p_no, r_no)
                    if (p_no or r_no > 0) and key in seen_keys:
                        continue
                    seen_keys.add(key)
                    posts.append({
                        "post_no": p_no,
                        "number": r_no,
                        "text": str(reply.get("text") or "").strip(),
                        "soudane": int(reply.get("soudane") or 0),
                        "is_op": False,
                    })

        # スレ全体からの固有名詞・共有語彙の抽出および定型カタカナ用語頻度表の構築
        thread_terms: set[str] = set()
        frequent_terms_counter: Counter[str] = Counter()
        _katakana_compound_re = re.compile(r"[\u30A1-\u30FA\u30FC]{4,}")

        replies_source_list = list(thread.get("all_replies") or [*list(thread.get("early_replies") or []), *list(thread.get("replies") or [])])
        all_posts_source = list(posts or []) + list(replies_source_list)
        for p in all_posts_source:
            if isinstance(p, dict):
                p_text = str(p.get("text") or p.get("comment") or "")
                if p_text:
                    for term in _extract_hutaba_named_terms(p_text):
                        thread_terms.add(term)
                    for km in _katakana_compound_re.finditer(p_text):
                        frequent_terms_counter[km.group(0)] += 1

        frequent_terms: dict[str, int] = {
            term: count for term, count in frequent_terms_counter.items() if count >= 5
        }

        # スレッドタイトルやOP本文の固有名詞も確実にカバー
        thread_title_raw = str(thread.get("title") or "").strip()
        if thread_title_raw:
            for term in _extract_hutaba_named_terms(thread_title_raw):
                thread_terms.add(term)

        # ペルソナ表示名・自称・別名の登録（誤検出防止）
        persona_names: set[str] = set()
        bot_name = str(cfg("BOT_NAME", "コイト") or "コイト").strip()
        if bot_name:
            thread_terms.add(bot_name)
            persona_names.add(bot_name)
        persona_names.update({"私", "あたし", "僕", "俺", "自分", "うち", "コイト"})

        # 板スラング辞典の見出し語を追加
        if lookup_slang_in_text is not None:
            # スラング辞書の見出し語を許可集合へマージ
            try:
                from front.hutaba.client.img2channet import _SLANG_DICTIONARY  # type: ignore[attr-defined]
                thread_terms.update(_SLANG_DICTIONARY.keys())
            except Exception:
                pass

        early_lines = self._extract_early_thread_context_lines(posts)

        # 記憶（memory.db）およびチャンネル要約の取得
        memory_lines: list[str] = []
        channel_summary: str = ""
        memory_store = getattr(self, "memory_store", None)

        # 直前の自分の投稿本文を取得（エコー汚染防止用）
        last_own_post_text = ""
        if quoted_own_posts:
            last_own_post_text = str(quoted_own_posts[0].get("text") or "").strip()
        if not last_own_post_text and isinstance(thread_state.get("own_post_texts"), dict):
            own_texts = list(thread_state["own_post_texts"].values())
            if own_texts:
                last_own_post_text = str(own_texts[-1] or "").strip()

        # スレッドIDの抽出（channel_id として使用）
        thread_id_str = str(thread.get("op_post_no") or "").strip()
        if not thread_id_str:
            m = _IMG_THREAD_URL_PATTERN.search(url)
            if m:
                thread_id_str = m.group(1)
        channel_id_val = int(thread_id_str) if thread_id_str.isdigit() else None

        # クエリテキストの生成（対象レス本文、または直近3レスとスレタイ）
        thread_title = str(thread.get("title") or thread.get("op_text") or "").strip()[:80]
        if target_reply and str(target_reply.get("text") or "").strip():
            target_body = str(target_reply.get("text") or "").strip()
            query_text = f"{thread_title} {target_body}".strip()
        else:
            recent_texts = [
                str(p.get("text") or "").strip()
                for p in posts[-3:]
                if str(p.get("text") or "").strip()
            ]
            recent_combined = " ".join(recent_texts)
            query_text = f"{thread_title} {recent_combined}".strip()

        if memory_store is not None and callable(get_relevant_memories):
            try:
                raw_memories, summary_res = await get_relevant_memories(
                    cfg=cfg,
                    store=memory_store,
                    guild_id=None,
                    channel_id=channel_id_val,
                    user_id=None,
                    user_text=query_text,
                )
                if summary_res:
                    channel_summary = str(summary_res).strip()

                # スレッド単体の記憶が0件の場合はふたば全体・過去学習から再検索（最大3件）
                if not raw_memories and channel_id_val is not None:
                    raw_global, _ = await get_relevant_memories(
                        cfg=cfg,
                        store=memory_store,
                        guild_id=None,
                        channel_id=None,
                        user_id=None,
                        user_text=query_text,
                    )
                    raw_memories = list(raw_global or [])[:3]

                memory_lines = sanitize_memory_candidates(list(raw_memories or []), last_assistant_text=last_own_post_text)
            except Exception as me:
                log.warning("[hutaba] memory retrieval exception url=%s: %r", url, me)
                memory_lines = []

        topic_research_note = await self._resolve_hutaba_thread_topic_context(
            thread,
            thread_state,
            target_reply=target_reply,
            posts=posts,
        )
        if topic_research_note:
            channel_summary = f"{channel_summary}\n\n{topic_research_note}".strip()

        # 対象レス本文からスラングを検出し、プロンプト注記を構築
        slang_guidance_lines: list[str] = []
        if target_reply and str(target_reply.get("text") or "").strip():
            matched_slangs = lookup_slang_in_text(str(target_reply.get("text") or ""))
            slang_guidance_lines = format_slang_guidance_for_prompt(matched_slangs)
        if slang_guidance_lines:
            slang_note = "【スレッド用語・スラング注意メモ】\n" + "\n".join(slang_guidance_lines)
            channel_summary = f"{channel_summary}\n\n{slang_note}".strip()

        target_context_lines: list[str] = []
        if target_reply is not None:
            target_context_lines = self._extract_hutaba_target_context_lines(
                thread, target_reply, posts
            )

        # 対象レスにあぷ小等の添付画像が存在する場合、Visionモデルで内容を認識してプロンプトへ注入
        attached_image_notes: list[str] = []
        attached_image_captions: list[str] = []
        if target_reply and str(target_reply.get("text") or "").strip():
            img_urls = _extract_hutaba_attached_image_urls(str(target_reply.get("text") or ""))
            caption_fn = _resolve_hutaba_caption_fn(helper) if img_urls else None
            if img_urls and callable(caption_fn):
                for img_url in img_urls[:2]:  # 最大2枚まで
                    try:
                        cap = await caption_fn(img_url)
                        if cap:
                            attached_image_captions.append(str(cap).strip())
                            attached_image_notes.append(f"- 添付画像 ({img_url.split('/')[-1]}): {cap}")
                    except Exception as e:
                        log.debug("[hutaba] 添付画像キャプション取得失敗 url=%s err=%r", img_url, e)

        attached_image_description = "\n".join(c for c in attached_image_captions if c).strip()
        if attached_image_notes:
            img_section = "【対象レスの添付画像（あぷ小）の解釈メモ】\n" + "\n".join(attached_image_notes)
            channel_summary = f"{channel_summary}\n\n{img_section}".strip()

        # 対象レスに動画が添付されている場合、視聴できない旨の注意を注入する
        if (
            target_reply
            and _has_hutaba_unsupported_media(str(target_reply.get("text") or ""))
            and _build_video_caution_note is not None
            and _is_video_caution_enabled is not None
            and _is_video_caution_enabled()
        ):
            channel_summary = f"{channel_summary}\n\n{_build_video_caution_note()}".strip()
            log.info(
                "[hutaba] video caution note injected: post_no=%s",
                _extract_hutaba_post_no_key(target_reply),
            )

        # 周辺レス（対象レス・OP以外）の添付画像を最新1件・1枚に限りキャプションして文脈解釈メモとして注入する
        if not attached_image_notes and _is_hutaba_context_image_caption_enabled():
            try:
                context_replies = _collect_hutaba_prompt_context_replies(
                    thread=thread,
                    posts=posts,
                    target_reply=target_reply,
                    early_lines=early_lines,
                    target_context_lines=target_context_lines,
                    helper=helper,
                )
                ordered_replies = context_replies
                quoted_keys: list[str] = []
                if (
                    _order_context_image_candidates is not None
                    and _is_quoted_image_priority_enabled is not None
                    and _is_quoted_image_priority_enabled()
                    and target_reply is not None
                ):
                    find_quoted_fn = getattr(helper, "find_img_thread_quoted_posts", None)
                    if callable(find_quoted_fn):
                        try:
                            quoted_posts = find_quoted_fn(thread, target_reply, max_targets=4) or []
                        except Exception:
                            quoted_posts = []
                        for qp in quoted_posts:
                            qk = _extract_hutaba_post_no_key(qp)
                            if qk:
                                quoted_keys.append(qk)
                    if quoted_keys:
                        ordered_replies = _order_context_image_candidates(
                            context_replies,
                            quoted_keys,
                            key_fn=_extract_hutaba_post_no_key,
                        )
                context_image_note = ""
                for cand in ordered_replies:
                    cand_img_urls = _extract_hutaba_attached_image_urls(str(cand.get("text") or ""))
                    if not cand_img_urls:
                        continue
                    cand_post_no = _extract_hutaba_post_no_key(cand)
                    if not cand_post_no:
                        continue
                    first_img_url = cand_img_urls[0]
                    filename = first_img_url.split("/")[-1]
                    caption_cache = None
                    if isinstance(thread_state, dict):
                        raw_cache = thread_state.get("res_image_captions")
                        if not isinstance(raw_cache, dict):
                            raw_cache = {}
                            thread_state["res_image_captions"] = raw_cache
                        caption_cache = raw_cache
                    cap_text = ""
                    if caption_cache is not None and cand_post_no in caption_cache:
                        cap_text = str(caption_cache.get(cand_post_no) or "").strip()
                    else:
                        cand_caption_fn = _resolve_hutaba_caption_fn(helper)
                        if callable(cand_caption_fn):
                            try:
                                raw_cap = await cand_caption_fn(first_img_url)
                                cap_text = str(raw_cap or "").strip()
                            except Exception as e:
                                log.debug(
                                    "[hutaba] 周辺レス添付画像キャプション取得失敗 post_no=%s url=%s err=%r",
                                    cand_post_no,
                                    first_img_url,
                                    e,
                                )
                            if cap_text and caption_cache is not None:
                                caption_cache[cand_post_no] = cap_text
                    if cap_text:
                        context_image_note = f"- No.{cand_post_no} の添付画像 ({filename}): {cap_text}"
                        log.info(
                            "[hutaba] 周辺レス画像キャプション選定 post_no=%s reason=%s",
                            cand_post_no,
                            "quoted" if cand_post_no in quoted_keys else "latest",
                        )
                    # 1回の生成につき対象は最も新しい画像つき周辺レス1件（画像1枚）のみ
                    break

                if context_image_note:
                    sibling_img_section = (
                        "【周辺レスの添付画像（あぷ小）の解釈メモ】\n"
                        + context_image_note
                    )
                    base_summary = str(channel_summary or "").strip()
                    channel_summary = (
                        f"{base_summary}\n\n{sibling_img_section}".strip()
                        if base_summary
                        else sibling_img_section
                    )
            except Exception as e:
                log.debug("[hutaba] 周辺レス添付画像処理失敗 err=%r", e)

        macro_topic_summary = self._extract_img2chan_macro_topic_summary(thread, posts)

        # 匿名ユーザー（としあき）対応: 固定author_id、個人習慣プロファイルや好感度はバイパス
        prompt = ""
        if target_reply is not None and helper is not None and hasattr(helper, "build_img_thread_followup_post_prompt"):
            func = getattr(helper, "build_img_thread_followup_post_prompt")
            try:
                prompt = func(
                    thread,
                    target_reply,
                    quoted_own_posts=list(quoted_own_posts or []),
                    bot_display_name=str(cfg("OLLAMA_BOT_DISPLAY_NAME", "") or ""),
                    max_chars=max_chars,
                    character_guidance=character_guidance,
                    social_guidance="",
                    memory_lines=memory_lines,
                    habit_profile_lines=[],
                    channel_summary=channel_summary,
                    early_context_lines=early_lines,
                    macro_topic_summary=macro_topic_summary,
                    target_context_lines=target_context_lines,
                )
            except TypeError:
                try:
                    prompt = func(
                        thread,
                        target_reply,
                        quoted_own_posts=list(quoted_own_posts or []),
                        bot_display_name=str(cfg("OLLAMA_BOT_DISPLAY_NAME", "") or ""),
                        max_chars=max_chars,
                        character_guidance=character_guidance,
                        social_guidance="",
                        memory_lines=memory_lines,
                        habit_profile_lines=[],
                        channel_summary=channel_summary,
                        early_context_lines=early_lines,
                        macro_topic_summary=macro_topic_summary,
                    )
                except TypeError:
                    fallback_parts = list(early_lines)
                    if target_context_lines:
                        fallback_parts.append("【対象レスの周辺文脈（直前の会話・他人のツッコミ）】\n" + "\n".join(target_context_lines))
                    if macro_topic_summary:
                        fallback_parts.append(macro_topic_summary)
                    if channel_summary:
                        fallback_parts.append(channel_summary)
                    fallback_summary = "\n".join(fallback_parts).strip()
                    prompt = func(
                        thread,
                        target_reply,
                        quoted_own_posts=list(quoted_own_posts or []),
                        bot_display_name=str(cfg("OLLAMA_BOT_DISPLAY_NAME", "") or ""),
                        max_chars=max_chars,
                        character_guidance=character_guidance,
                        social_guidance="",
                        memory_lines=memory_lines,
                        habit_profile_lines=[],
                        channel_summary=fallback_summary,
                    )
            if not quoted_own_posts and prompt:
                prompt = prompt.replace(
                    "あなたが前に書いたレスに対して、新しく本文引用つきのレスが来ました。",
                    "スレッド内で盛り上がっている以下の注目レスに対して、引用（>）をつけて会話に参加します。",
                )
                prompt = prompt.replace(
                    "あなたが前に書いたレス:\n(今回引用された自分のレスは特定できていない)\n\n",
                    "",
                )
                prompt = prompt.replace(
                    "新しく来た返信レス:\n",
                    "返信対象の注目レス:\n",
                )
        elif helper is not None and hasattr(helper, "build_img_thread_post_prompt"):
            func = getattr(helper, "build_img_thread_post_prompt")
            try:
                prompt = func(
                    thread,
                    requester_text=requester_text or (content(message) if message is not None else ""),
                    bot_display_name=str(cfg("OLLAMA_BOT_DISPLAY_NAME", "") or ""),
                    max_chars=max_chars,
                    character_guidance=character_guidance,
                    social_guidance="",
                    memory_lines=memory_lines,
                    habit_profile_lines=[],
                    channel_summary=channel_summary,
                    early_context_lines=early_lines,
                    macro_topic_summary=macro_topic_summary,
                )
            except TypeError:
                fallback_parts = list(early_lines)
                if macro_topic_summary:
                    fallback_parts.append(macro_topic_summary)
                if channel_summary:
                    fallback_parts.append(channel_summary)
                fallback_summary = "\n".join(fallback_parts).strip()
                prompt = func(
                    thread,
                    requester_text=requester_text or (content(message) if message is not None else ""),
                    bot_display_name=str(cfg("OLLAMA_BOT_DISPLAY_NAME", "") or ""),
                    max_chars=max_chars,
                    character_guidance=character_guidance,
                    social_guidance="",
                    memory_lines=memory_lines,
                    habit_profile_lines=[],
                    channel_summary=fallback_summary,
                )

        # プロンプト内の指示テキスト強化（周辺レス内在化・他人事メタ実況厳禁、キメラ疑問文禁止＆当事者アドバイス化、スレ外固有名詞捏造厳禁、前提借用・用語崩れ・安心断定厳禁、思考ステップの対象特定・立場確認）
        meta_commentary_guidance = (
            "【周辺レス・ツッコミの内在化義務と他人事メタ実況の厳禁】\n"
            "- 『〇〇ってツッコミが来てますけど』のように他人の発言をメタ実況することや、既出ツッコミの語尾変えパクり・キメラ合体は絶対厳禁です。\n"
            "- ただし、スレの定着用語（例: クリーンインストール）をそのままの形で使うことは禁止ではない。禁止なのは、他人のツッコミの内容・結論・数字を語尾だけ変えて繰り返すことと、複数のツッコミを繋ぎ合わせることである。\n\n"
            "【キメラ疑問文の禁止＆相談への当事者アドバイス化】\n"
            "- 他人の発言を適当に繋ぎ合わせたキメラ疑問文は禁止です。既出と被らない独自の視点でズバッと返してください。\n\n"
            "【スレッド外の固有名詞・人名の捏造厳禁】\n"
            "- スレッド内の本文やレスに登場しない人物名・選手名（「〜の二番煎じ」等）を勝手に捏造・引用することは厳禁です。スレッドに出てきた名前だけを使うか、名前を出さずに描写・内容だけで反応してください。\n\n"
            "【前提借用・用語崩れ・安心断定の厳禁】\n"
            "- 相手が言っていない経歴・期間（例:「4年やってる」）を前提にしないこと。引用したレスに書かれていることだけを前提にすること。\n"
            "- 用語はスレッドで使われている通りの形で書くこと（「クリーンインストール」を「クリーンイン」のように途中で切らないこと）。ただし、スレの定着用語（例: クリーンインストール）をそのままの形で使うことは禁止ではない。禁止なのは、他人のツッコミの内容・結論・数字を語尾だけ変えて繰り返すことと、複数のツッコミを繋ぎ合わせることである。\n"
            "- 安全性が未確定の話題では「安心ですよ」と無条件に断定せず、条件付き（「〜なら」「〜を確認して」）で書くか、分からないことは分からないと書くこと。\n\n"
            "【思考ステップでの対象特定と立場確認（Step A / Step B）】\n"
            "- Step A（文脈把握）: 対象レス本人の主張を1つ特定すること。引用チェーンの中にある他人の発言は、対象本人の主張と混同しないこと。あわせて、周辺文脈のツッコミから、スレの支配的な立場が対象の主張に賛成か反対かを確認すること。\n"
            "- Step B（カウンター方針）: 反論・ツッコミは対象レス本人の主張に向けること。引用チェーン内だけに現れる語句（表示される引用にも残らないもの）を、対象が言ったこととして扱わないこと。スレの支配的な立場が既に退けた主張を蒸し返す場合は、周辺文脈にない新しい切り口を思考メモに明記できた場合に限ること。"
        )

        if slang_guidance_lines:
            slang_note = "【スレッド用語・スラング注意メモ】\n" + "\n".join(slang_guidance_lines)
            if slang_note not in prompt:
                prompt = f"{prompt}\n\n{slang_note}".strip()

        if meta_commentary_guidance not in prompt:
            prompt = f"{prompt}\n\n{meta_commentary_guidance}".strip()

        if memory_store is not None and cfg_bool("DISCUSSED_TOPICS_ENABLED", True) and globals().get("discussed_topics") is not None:
            try:
                _dt_topics = await discussed_topics.fetch_recent_discussed_topics(memory_store, persona=_cfg_persona_namespace(custom_cfg=cfg))
                _dt_block = str(discussed_topics.build_discussed_topics_block(_dt_topics, current_text=" ".join(filter(None, [str(thread.get("title") or ""), str(thread.get("op_text") or ""), str((target_reply or {}).get("text") or ""), *(str(p.get("text") or "") for p in posts[-5:] if isinstance(p, dict))]))) or "").strip()
                prompt = f"{prompt}\n\n{_dt_block}".strip() if _dt_block else prompt
            except Exception as _dt_exc:
                log.debug("[hutaba] 既出話題ブロック取得失敗(fail-open): %r", _dt_exc)

        _lessons_mod = globals().get("lessons")
        if memory_store is not None and cfg_bool("HUTABA_LESSONS_INJECT_ENABLED", True) and _lessons_mod is not None:
            try:
                _ls_raw = _lessons_mod.fetch_active_lessons(memory_store, persona=_cfg_persona_namespace(custom_cfg=cfg), scope="hutaba_post")
                _ls_items = (await _ls_raw) if inspect.isawaitable(_ls_raw) else _ls_raw
                _ls_block = str(_lessons_mod.build_lessons_block(_ls_items) or "").strip() if _ls_items else ""
                prompt = f"{prompt}\n\n{_ls_block}".strip() if _ls_block else prompt
            except Exception as _ls_exc:
                log.debug("[hutaba] 教訓ブロック取得失敗(fail-open): %r", _ls_exc)

        prompt, reaction_hint_applicable = apply_hutaba_reaction_reply_hint(
            prompt,
            target_reply=target_reply,
            thread=thread,
            posts=posts,
            target_context_lines=target_context_lines,
            url=url,
            cfg_bool_fn=cfg_bool,
        )

        # Discord用の長大システムプロンプト（self._reply_system_prompt()）ではなく、
        # ふたば用のスリム化された人格・口調ガイダンスを base_system_prompt として渡すことでプロンプト肥大化を抑制
        base_system_prompt = character_guidance
        system_prompt = (
            getattr(helper, "build_img_thread_post_system_prompt")(base_system_prompt)
            if helper is not None and hasattr(helper, "build_img_thread_post_system_prompt")
            else f"{base_system_prompt}\nあなたはふたば☆ちゃんねる（img）のとしあき達と短文で雑談するAIです。相手呼称（さん付け等）は禁止です。"
        )
        if meta_commentary_guidance not in system_prompt:
            system_prompt = f"{system_prompt}\n\n{meta_commentary_guidance}".strip()

        generation_models = self._img2chan_post_generation_models()
        if not generation_models:
            generation_models = [str(cfg("OLLAMA_MODEL", "") or "").strip()]
        generation_timeout_sec = max(cfg_float("IMG2CHAN_POST_GENERATION_TIMEOUT_SEC", 45.0), 10.0)

        base_quote_posts: list[str] = []
        base_quote_replies: list[int] = []
        if target_reply is not None:
            tp_no = str(target_reply.get("post_no") or "").strip()
            tr_no = int(target_reply.get("number") or 0)
            if tp_no:
                base_quote_posts = [tp_no]
            elif tr_no > 0:
                base_quote_replies = [tr_no]

        quote_post_numbers: list[str] = list(base_quote_posts)
        quote_reply_numbers: list[int] = list(base_quote_replies)

        comment = ""
        last_candidate_comment = ""
        last_ungrounded_names: list[str] = []
        last_premise_violations: list[str] = []
        effective_target_reply: dict[str, Any] | None = target_reply
        last_generation_error: Exception | None = None
        image_claim_retried = False
        reaction_denial_retried = False
        reaction_denial_retry_consumed = False
        compare_enabled = cfg_bool("HUTABA_CANDIDATE_COMPARE_ENABLED", True)
        candidate_target_count = (
            resolve_hutaba_candidate_count(cfg_int("HUTABA_CANDIDATE_COUNT", 3))
            if compare_enabled
            else 1
        )
        compare_candidates: list[dict[str, Any]] = []
        last_image_claim_csv = ""
        last_discussed_topic_match: dict[str, Any] | None = None
        retry_prompt = (
            self._build_img2chan_followup_retry_prompt(prompt, target_reply=target_reply)
            if target_reply is not None
            else ""
        )

        call_reply_pipeline = getattr(self, "_call_reply_model_or_fallback", None)

        for generation_model in generation_models:
            if not generation_model:
                continue
            prompt_variants = [("base", prompt)]
            if retry_prompt and not compare_enabled:
                prompt_variants.append(("anti_parrot", retry_prompt))

            fallback_quote_posts: list[str] = []
            fallback_quote_replies: list[int] = []

            variant_idx = 0
            while variant_idx < len(prompt_variants):
                if reaction_denial_retry_consumed:
                    break
                if compare_enabled and len(compare_candidates) >= candidate_target_count:
                    break
                prompt_variant, prompt_text = prompt_variants[variant_idx]
                variant_idx += 1
                if prompt_variant == REACTION_DENIAL_RETRY_VARIANT:
                    reaction_denial_retry_consumed = True
                await self._yield_to_user_replies()
                candidate_text = ""
                parsed_thought = ""
                quote_post_numbers = list(base_quote_posts)
                quote_reply_numbers = list(base_quote_replies)

                try:
                    if callable(call_reply_pipeline):
                        try:
                            pipeline_res = await call_reply_pipeline(
                                prompt=prompt_text,
                                system_prompt=system_prompt,
                                model=generation_model,
                                timeout_sec=generation_timeout_sec,
                            )
                            if isinstance(pipeline_res, dict):
                                candidate_text = str(pipeline_res.get("comment") or pipeline_res.get("reply") or "")
                                parsed_thought = str(pipeline_res.get("thought") or "").strip()
                                if not quote_post_numbers:
                                    quote_post_numbers = [str(x).strip() for x in list(pipeline_res.get("quote_post_numbers") or []) if str(x).strip()]
                                    quote_reply_numbers = [int(x) for x in list(pipeline_res.get("quote_reply_numbers") or []) if isinstance(x, (int, str)) and str(x).isdigit() and int(x) > 0]
                            elif isinstance(pipeline_res, tuple):
                                candidate_text = str(pipeline_res[0] or "")
                                stripped_res = candidate_text.strip()
                                if stripped_res.startswith("{") and stripped_res.endswith("}"):
                                    with contextlib.suppress(Exception):
                                        import json
                                        parsed_json = json.loads(stripped_res)
                                        if isinstance(parsed_json, dict):
                                            candidate_text = str(parsed_json.get("comment") or parsed_json.get("reply") or candidate_text)
                                            parsed_thought = str(parsed_json.get("thought") or "").strip()
                                            if not quote_post_numbers:
                                                quote_post_numbers = [str(x).strip() for x in list(parsed_json.get("quote_post_numbers") or []) if str(x).strip()]
                                                quote_reply_numbers = [int(x) for x in list(parsed_json.get("quote_reply_numbers") or []) if isinstance(x, (int, str)) and str(x).isdigit() and int(x) > 0]
                            elif isinstance(pipeline_res, str):
                                candidate_text = pipeline_res
                                stripped_res = candidate_text.strip()
                                if stripped_res.startswith("{") and stripped_res.endswith("}"):
                                    with contextlib.suppress(Exception):
                                        import json
                                        parsed_json = json.loads(stripped_res)
                                        if isinstance(parsed_json, dict):
                                            candidate_text = str(parsed_json.get("comment") or parsed_json.get("reply") or candidate_text)
                                            parsed_thought = str(parsed_json.get("thought") or "").strip()
                                            if not quote_post_numbers:
                                                quote_post_numbers = [str(x).strip() for x in list(parsed_json.get("quote_post_numbers") or []) if str(x).strip()]
                                                quote_reply_numbers = [int(x) for x in list(parsed_json.get("quote_reply_numbers") or []) if isinstance(x, (int, str)) and str(x).isdigit() and int(x) > 0]
                        except Exception as pe:
                            log.debug("[hutaba] _call_reply_model_or_fallback フォールバック: %r", pe)
                            candidate_text = ""

                    if not candidate_text:
                        think_option = cfg_bool("IMG2CHAN_POST_THINK", cfg_bool("OLLAMA_MAIN_MODEL_THINK", False))
                        candidate_dict = await self._call_img2chan_ollama_json(
                            prompt_text,
                            purpose="post_generation",
                            model=generation_model,
                            system_prompt=system_prompt,
                            schema=getattr(helper, "IMG_THREAD_POST_COMMENT_SCHEMA", {"type": "object"}) if helper is not None else {"type": "object"},
                            think=think_option,
                            retries=self._img2chan_post_generation_retries(),
                            temperature=cfg_float("IMG2CHAN_POST_TEMPERATURE", 0.45),
                            top_p=cfg_float("IMG2CHAN_POST_TOP_P", 0.8),
                            repeat_penalty=cfg_float("IMG2CHAN_POST_REPEAT_PENALTY", 1.05),
                            num_predict=max(cfg_int("IMG2CHAN_POST_NUM_PREDICT", 384), 384),
                            timeout_sec=generation_timeout_sec,
                            salvage_comment_on_truncation=True,
                        )
                        candidate_text = str((candidate_dict or {}).get("comment") or "")
                        parsed_thought = str((candidate_dict or {}).get("thought") or "").strip()
                        if not quote_post_numbers and candidate_dict:
                            quote_post_numbers = [str(x).strip() for x in list(candidate_dict.get("quote_post_numbers") or []) if str(x).strip()]
                            quote_reply_numbers = [int(x) for x in list(candidate_dict.get("quote_reply_numbers") or []) if isinstance(x, (int, str)) and str(x).isdigit() and int(x) > 0]
                        if _img2chan_should_skip_salvaged(
                            bool(isinstance(candidate_dict, dict) and candidate_dict.get("_salvaged")),
                            enabled=cfg_bool("IMG2CHAN_POST_SALVAGED_SKIP_ENABLED", True),
                        ):
                            last_generation_error = RuntimeError(
                                "切断サルベージ本文のため自発投稿を見送りました。"
                                if target_reply is None
                                else "切断サルベージ本文のため返信タスクを見送りました。"
                            )
                            log.info(
                                "[hutaba] 切断サルベージ本文を見送り: url=%s target_reply=%s",
                                url,
                                target_reply is not None,
                            )
                            if compare_enabled:
                                append_hutaba_candidate(
                                    compare_candidates,
                                    comment=candidate_text,
                                    verdict="salvaged",
                                    model=generation_model,
                                    prompt_variants=prompt_variants,
                                    variant_idx=variant_idx,
                                    target_count=candidate_target_count,
                                    next_variant=("base", prompt),
                                )
                            continue
                        if _img2chan_output_order_violated(candidate_dict):
                            _order_action = _img2chan_order_violation_action(
                                candidate_dict,
                                adopt_enabled=cfg_bool("IMG2CHAN_ORDER_VIOLATION_ADOPT_ENABLED", True),
                            )
                            if _order_action == "skip":
                                last_generation_error = RuntimeError(
                                    "生成順序違反（comment が thought より先）のため候補を見送りました。"
                                )
                                log.info(
                                    "[hutaba] 生成順序違反のため候補を見送り: url=%s keys=%s",
                                    url,
                                    [str(k) for k in candidate_dict.keys()] if isinstance(candidate_dict, dict) else None,
                                )
                                if compare_enabled:
                                    append_hutaba_candidate(
                                        compare_candidates,
                                        comment=candidate_text,
                                        verdict="order_violation",
                                        model=generation_model,
                                        prompt_variants=prompt_variants,
                                        variant_idx=variant_idx,
                                        target_count=candidate_target_count,
                                        next_variant=("base", prompt),
                                    )
                                continue
                            log.warning(
                                "[hutaba] 生成順序違反だが thought を含むため候補を採用: url=%s keys=%s",
                                url,
                                [str(k) for k in candidate_dict.keys()] if isinstance(candidate_dict, dict) else None,
                            )
                            # ここで continue せず、後段のチェックへそのまま進む

                    if not quote_post_numbers and not quote_reply_numbers:
                        if fallback_quote_posts:
                            quote_post_numbers = list(fallback_quote_posts)
                        if fallback_quote_replies:
                            quote_reply_numbers = list(fallback_quote_replies)
                except Exception as e:
                    last_generation_error = e
                    log.warning(
                        "[hutaba] 投稿文生成失敗: model=%s url=%s prompt_variant=%s err=%r",
                        generation_model,
                        url,
                        prompt_variant,
                        e,
                    )
                    if compare_enabled:
                        append_hutaba_candidate(
                            compare_candidates,
                            comment="",
                            verdict="generation_error",
                            model=generation_model,
                            prompt_variants=prompt_variants,
                            variant_idx=variant_idx,
                            target_count=candidate_target_count,
                            next_variant=("base", prompt),
                        )
                        if len(generation_models) > 1 and generation_model != generation_models[-1]:
                            break
                    continue

                if parsed_thought:
                    log.info("[hutaba] Thought parsed: %s", parsed_thought)

                cleaned_comment = self._sanitize_hutaba_reply_text(candidate_text, max_chars=max_chars)
                if not cleaned_comment or looks_like_abnormal_assistant_reply(cleaned_comment):
                    last_ungrounded_names = []
                    last_premise_violations = []
                    last_generation_error = RuntimeError("投稿本文を作れませんでした。")
                    log.warning(
                        "[hutaba] 生成本文が不適切/空のため棄却: model=%s url=%s comment=%r",
                        generation_model,
                        url,
                        cleaned_comment,
                    )
                    if compare_enabled:
                        append_hutaba_candidate(
                            compare_candidates,
                            comment=cleaned_comment or candidate_text,
                            verdict="empty_or_abnormal",
                            model=generation_model,
                            prompt_variants=prompt_variants,
                            variant_idx=variant_idx,
                            target_count=candidate_target_count,
                            next_variant=("base", prompt),
                        )
                    continue

                # 本文（comment）への思考メモ漏れをガード
                if parsed_thought and cleaned_comment == self._sanitize_hutaba_reply_text(parsed_thought, max_chars=max_chars):
                    last_ungrounded_names = []
                    last_premise_violations = []
                    last_generation_error = RuntimeError("思考メモが本文として出力されたため棄却しました。")
                    log.warning(
                        "[hutaba] 思考メモが本文に漏洩したため棄却: model=%s url=%s thought=%r",
                        generation_model,
                        url,
                        parsed_thought,
                    )
                    if prompt_variant == "base" and len(prompt_variants) == 1:
                        leak_retry_prompt = f"{prompt}\n\n※【最重要】思考メモ（thought）が本文（comment）に重複出力されています。thoughtと思考を切り離し、commentにはとしあき達に向けた純粋なレス本文のみを出力してください。"
                        prompt_variants.append(("anti_leak", leak_retry_prompt))
                    if compare_enabled:
                        append_hutaba_candidate(
                            compare_candidates,
                            comment=cleaned_comment,
                            verdict="thought_leak",
                            model=generation_model,
                            prompt_variants=prompt_variants,
                            variant_idx=variant_idx,
                            target_count=candidate_target_count,
                            next_variant=("base", prompt),
                        )
                    continue

                # 画像内テキスト引用の未接地チェック（§154: 共有関数 §152 を使用）
                if (
                    attached_image_description
                    and callable(find_ungrounded_image_claims)
                    and cfg_bool("HUTABA_IMAGE_CLAIM_CHECK_ENABLED", True)
                ):
                    _ungrounded_image_claims: list[str] = []
                    try:
                        _ungrounded_image_claims = list(
                            find_ungrounded_image_claims(cleaned_comment, attached_image_description) or []
                        )
                    except Exception as _img_claim_exc:
                        log.warning(
                            "[hutaba] 画像引用チェックで例外発生のためスキップ(fail-open): url=%s err=%r",
                            url,
                            _img_claim_exc,
                        )
                        _ungrounded_image_claims = []
                    if _ungrounded_image_claims:
                        _claims_csv = ",".join(str(c) for c in _ungrounded_image_claims)
                        if compare_enabled:
                            last_image_claim_csv = _claims_csv
                            last_ungrounded_names = []
                            last_premise_violations = []
                            last_generation_error = RuntimeError(
                                f"画像内テキスト引用が説明文に見当たりませんでした: {_claims_csv}"
                            )
                            _img_claim_retry_prompt = (
                                f"{prompt}\n\n"
                                "※注意: 画像の説明にない文字を『書いてある』と引用しないこと。"
                            )
                            append_hutaba_candidate(
                                compare_candidates,
                                comment=cleaned_comment,
                                verdict="image_claim",
                                model=generation_model,
                                prompt_variants=prompt_variants,
                                variant_idx=variant_idx,
                                target_count=candidate_target_count,
                                next_variant=("anti_image_claim", _img_claim_retry_prompt),
                            )
                            continue
                        if not image_claim_retried:
                            image_claim_retried = True
                            last_ungrounded_names = []
                            last_premise_violations = []
                            last_generation_error = RuntimeError(
                                f"画像内テキスト引用が説明文に見当たりませんでした: {_claims_csv}"
                            )
                            _img_claim_retry_prompt = (
                                f"{prompt_text}\n\n"
                                "※注意: 画像の説明にない文字を『書いてある』と引用しないこと。"
                            )
                            if len(prompt_variants) == 1:
                                prompt_variants.append(("anti_image_claim", _img_claim_retry_prompt))
                            elif len(prompt_variants) == 2 and prompt_variants[1][0] == "anti_parrot":
                                prompt_variants[1] = ("anti_image_claim", _img_claim_retry_prompt)
                            else:
                                prompt_variants.append(("anti_image_claim", _img_claim_retry_prompt))
                            continue
                        log.info(
                            "[hutaba] 画像引用チェックで投稿を見送り: claims=%s",
                            _claims_csv,
                        )
                        return "", [], []

                # 引用先バリデーション: target_reply が明示されている場合は相手のレス番号を確実に固定
                # （新着レスが「被返信数0件」として親レスや最多被返信レスへ誤補正される事故を遮断）
                if target_reply is not None:
                    tp = _normalize_img_post_no(target_reply.get("post_no")) or str(target_reply.get("post_no") or "").strip()
                    quote_post_numbers = [tp] if tp else []
                    quote_reply_numbers = []
                else:
                    # target_reply が None の自発書き込み時のみ、孤立防止の被返信バリデーションを実施
                    helper = _get_img2chan_helper()
                    counter_fn = getattr(helper, "calculate_img_thread_reply_counts", None)
                    raw_counts = counter_fn(thread) if callable(counter_fn) else {}
                    reply_counts = raw_counts if isinstance(raw_counts, dict) else {}

                    def _get_reply_count(k: Any) -> int:
                        norm = _normalize_img_post_no(k)
                        return max(
                            int(reply_counts.get(str(k), 0) or 0),
                            int(reply_counts.get(norm, 0) or 0),
                            int(reply_counts.get(f"No.{norm}", 0) or 0),
                        )

                    valid_quote_posts: list[str] = []
                    find_quoted_fn = getattr(helper, "find_img_thread_quoted_posts", None)
                    find_post_fn = getattr(helper, "_find_img_thread_post", None)

                    for p in quote_post_numbers:
                        p_norm = _normalize_img_post_no(p)
                        target_p = p_norm or str(p).strip()
                        if _get_reply_count(p) > 0:
                            if target_p and target_p not in valid_quote_posts:
                                valid_quote_posts.append(target_p)
                        else:
                            # 親レスの探索
                            target_post = find_post_fn(thread, post_no=p_norm) if callable(find_post_fn) else None
                            if target_post and callable(find_quoted_fn):
                                quoted_parents = list(find_quoted_fn(thread, target_post, max_targets=1) or [])
                                if quoted_parents:
                                    parent_no = _normalize_img_post_no(quoted_parents[0].get("post_no"))
                                    if parent_no and _get_reply_count(parent_no) > 0:
                                        log.info("[hutaba] 未返信レス %s を親レス %s （被返信あり）に補正", p, parent_no)
                                        if parent_no not in valid_quote_posts:
                                            valid_quote_posts.append(parent_no)

                    for r in quote_reply_numbers:
                        target_post = find_post_fn(thread, reply_no=r) if callable(find_post_fn) else None
                        r_p_no = _normalize_img_post_no(target_post.get("post_no")) if target_post else ""
                        if _get_reply_count(str(r)) > 0 or (r_p_no and _get_reply_count(r_p_no) > 0):
                            target_val = r_p_no or str(r)
                            if target_val and target_val not in valid_quote_posts:
                                valid_quote_posts.append(target_val)
                        else:
                            if target_post and callable(find_quoted_fn):
                                quoted_parents = list(find_quoted_fn(thread, target_post, max_targets=1) or [])
                                if quoted_parents:
                                    parent_no = _normalize_img_post_no(quoted_parents[0].get("post_no"))
                                    if parent_no and _get_reply_count(parent_no) > 0:
                                        log.info("[hutaba] 未返信レス >>%d を親レス %s （被返信あり）に補正", r, parent_no)
                                        if parent_no not in valid_quote_posts:
                                            valid_quote_posts.append(parent_no)

                    replies_list = list(thread.get("replies") or [])
                    total_replies = int(thread.get("total_reply_count") or len(replies_list))
                    is_active_thread = total_replies >= 10 or len(replies_list) >= 10

                    # 進行中スレッド（10レス以上）では孤立レスや空配列であっても絶対に剥奪しない
                    if is_active_thread and not valid_quote_posts:
                        best_hot_no = ""
                        best_cnt = 0
                        for cand in reversed(replies_list):
                            c_no = _normalize_img_post_no(cand.get("post_no"))
                            cnt = _get_reply_count(c_no)
                            if cnt > best_cnt:
                                best_cnt = cnt
                                best_hot_no = c_no
                        if best_hot_no:
                            log.info("[hutaba] 孤立レス/空配列を検知。最多被返信レス %s (返信:%d件) へ強制合流", best_hot_no, best_cnt)
                            valid_quote_posts = [best_hot_no]

                    # 確定
                    if valid_quote_posts:
                        quote_post_numbers = [valid_quote_posts[0]]
                        quote_reply_numbers = []
                    else:
                        quote_post_numbers = []
                        quote_reply_numbers = []

                effective_target_reply = target_reply or self._resolve_img2chan_quoted_target_reply(
                    thread,
                    quote_post_numbers=quote_post_numbers,
                    quote_reply_numbers=quote_reply_numbers,
                )

                _denial_action = check_hutaba_reaction_denial_guard(
                    cleaned_comment,
                    reaction_hint_applicable=reaction_hint_applicable,
                    already_retried=reaction_denial_retried,
                    prompt=prompt,
                    target_reply=effective_target_reply,
                    retry_prompt_builder=self._build_img2chan_followup_retry_prompt,
                    prompt_variants=prompt_variants,
                    variant_idx=variant_idx,
                    compare_enabled=compare_enabled,
                    compare_candidates=compare_candidates,
                    generation_model=generation_model,
                    url=url,
                    thread=thread,
                    cfg_bool_fn=cfg_bool,
                )
                if _denial_action == "retry":
                    reaction_denial_retried = True
                    continue
                if _denial_action == "drop":
                    return "", [], []
                if _denial_action == "skip_candidate":
                    continue

                parrot_reason = self._img2chan_comment_parrot_reason(
                    helper,
                    cleaned_comment,
                    target_reply=effective_target_reply,
                    quoted_own_posts=quoted_own_posts,
                    thread=thread,
                )
                if parrot_reason:
                    last_generation_error = RuntimeError("相手の文面をなぞる候補しか作れませんでした。")
                    matched_nos = getattr(parrot_reason, "matched_sibling_post_nos", [])
                    lcs_len = getattr(parrot_reason, "longest_common_subsequence_len", 0)
                    own_echo = _img2chan_matched_all_own(
                        matched_nos,
                        (thread_state or {}).get("own_post_nos"),
                    )
                    log.warning(
                        "[hutaba] オウム返し候補のため棄却: model=%s url=%s reason=%s matched=%s lcs_len=%s own_echo=%s comment=%r",
                        generation_model,
                        url,
                        str(parrot_reason),
                        matched_nos,
                        lcs_len,
                        own_echo,
                        cleaned_comment,
                    )
                    if target_reply is None and prompt_variant == "base" and len(prompt_variants) == 1:
                        if quote_post_numbers:
                            fallback_quote_posts = list(quote_post_numbers)
                        if quote_reply_numbers:
                            fallback_quote_replies = list(quote_reply_numbers)
                        retry_prompt_text = self._build_img2chan_followup_retry_prompt(
                            prompt, target_reply=effective_target_reply
                        )
                        prompt_variants.append(("anti_parrot", retry_prompt_text))
                    elif compare_enabled and retry_prompt and prompt_variant == "base" and len(prompt_variants) == 1:
                        prompt_variants.append(("anti_parrot", retry_prompt))
                    if compare_enabled:
                        last_ungrounded_names = []
                        last_premise_violations = []
                        append_hutaba_candidate(
                            compare_candidates,
                            comment=cleaned_comment,
                            verdict="parrot",
                            model=generation_model,
                            prompt_variants=prompt_variants,
                            variant_idx=variant_idx,
                            target_count=candidate_target_count,
                            next_variant=("base", prompt),
                        )
                    continue

                hook_echo_target_text = (
                    str(effective_target_reply.get("text") or effective_target_reply.get("body") or "")
                    if isinstance(effective_target_reply, dict)
                    else ""
                )
                if hook_echo_target_text and _img2chan_opening_hook_echo(
                    cleaned_comment, hook_echo_target_text
                ):
                    last_generation_error = RuntimeError("文頭で対象レスの言葉をなぞる候補しか作れませんでした。")
                    log.warning(
                        "[hutaba] 文頭オウム返し候補のため棄却: model=%s url=%s prompt_variant=%s comment=%r",
                        generation_model,
                        url,
                        prompt_variant,
                        cleaned_comment,
                    )
                    if prompt_variant == "base" and not any(v == "anti_hook_echo" for v, _ in prompt_variants):
                        if target_reply is None:
                            if quote_post_numbers:
                                fallback_quote_posts = list(quote_post_numbers)
                            if quote_reply_numbers:
                                fallback_quote_replies = list(quote_reply_numbers)
                        hook_echo_excerpt = truncate_text(
                            re.sub(r"\s+", " ", hook_echo_target_text.strip()),
                            120,
                        )
                        hook_echo_retry_lines = [
                            str(prompt or "").strip(),
                            "",
                            "追加ルール（文頭オウム返し禁止）:",
                            "- 直前の候補は文頭で対象レスの言葉をそのまま繰り返していたため破棄しました。",
                            "- 文頭で対象レスの単語やフレーズを繰り返す書き出し（例: 『〇〇ってのが〜』『〇〇は〜』）は禁止です。",
                            "- 対象レスの言葉をなぞらず、まずは自分の感情・反応（驚き・共感・ツッコミ・違和感など）から書き始めてください。",
                            "- 出力は引き続きJSONだけにし、comment には新しく書く本文だけを入れてください。",
                        ]
                        if hook_echo_excerpt:
                            hook_echo_retry_lines.append(
                                f"- 文頭で繰り返してはいけない対象レス: {hook_echo_excerpt}"
                            )
                        hook_echo_retry_prompt = "\n".join(hook_echo_retry_lines).strip()
                        if len(prompt_variants) == 1:
                            prompt_variants.append(("anti_hook_echo", hook_echo_retry_prompt))
                        elif len(prompt_variants) == 2 and prompt_variants[1][0] == "anti_parrot":
                            prompt_variants[1] = ("anti_hook_echo", hook_echo_retry_prompt)
                    if compare_enabled:
                        last_ungrounded_names = []
                        last_premise_violations = []
                        append_hutaba_candidate(
                            compare_candidates,
                            comment=cleaned_comment,
                            verdict="hook_echo",
                            model=generation_model,
                            prompt_variants=prompt_variants,
                            variant_idx=variant_idx,
                            target_count=candidate_target_count,
                            next_variant=("base", prompt),
                        )
                    continue

                # 固有名詞グラウンディング検査（スレ外人名・架空助っ人名の遮断）
                grounding_enabled = bool(cfg("HUTABA_NAME_GROUNDING_ENABLED", cfg("IMG2CHAN_NAME_GROUNDING_ENABLED", True)))
                if grounding_enabled:
                    ungrounded_names = find_ungrounded_person_names(
                        cleaned_comment,
                        thread_terms,
                        persona_names=persona_names,
                    )
                    if ungrounded_names:
                        last_candidate_comment = cleaned_comment
                        last_ungrounded_names = list(ungrounded_names)
                        last_generation_error = RuntimeError(f"スレッド外の固有名詞・人名が含まれていました: {ungrounded_names}")
                        log.warning(
                            "[hutaba] スレ外固有名詞の疑いで棄却: model=%s url=%s names=%s comment=%r",
                            generation_model,
                            url,
                            ungrounded_names,
                            cleaned_comment,
                        )
                        if prompt_variant == "base" and len(prompt_variants) == 1:
                            joined_names = "』『".join(ungrounded_names)
                            retry_prompt_text = (
                                f"{prompt}\n\n※直前の候補には、スレッドに存在しない人物名『{joined_names}』が含まれていました。"
                                "その名前はスレッドの文脈に無く、実在が確認できません。スレッド内に出てきた名前だけを使うか、"
                                "名前を出さずに内容（描写）だけで反応してください。「〜の二番煎じ」のような言い回しで新しい人名を作らないでください。"
                            )
                            prompt_variants.append(("anti_name_hallucination", retry_prompt_text))
                        if compare_enabled:
                            append_hutaba_candidate(
                                compare_candidates,
                                comment=cleaned_comment,
                                verdict="ungrounded_name",
                                model=generation_model,
                                prompt_variants=prompt_variants,
                                variant_idx=variant_idx,
                                target_count=candidate_target_count,
                                next_variant=("base", prompt),
                            )
                        continue

                # 前提借用・用語崩れ・安心断定グラウンディング検査（507型事故防止）
                premise_grounding_enabled = bool(
                    cfg("HUTABA_PREMISE_GROUNDING_ENABLED", cfg("IMG2CHAN_PREMISE_GROUNDING_ENABLED", True))
                )
                if premise_grounding_enabled:
                    quoted_text_for_check = str(effective_target_reply.get("text") or "") if effective_target_reply else ""

                    # (1) 前提借用チェック
                    borrowed = find_borrowed_premise(cleaned_comment, quoted_text_for_check)
                    if borrowed:
                        last_candidate_comment = cleaned_comment
                        last_premise_violations = list(borrowed)
                        last_generation_error = RuntimeError(f"相手の発言に無い前提が含まれていました: {borrowed}")
                        log.warning(
                            "[hutaba] 前提借用の疑いで棄却: model=%s url=%s borrowed=%s comment=%r",
                            generation_model,
                            url,
                            borrowed,
                            cleaned_comment,
                        )
                        if prompt_variant == "base" and len(prompt_variants) == 1:
                            detail = "』『".join(borrowed)
                            retry_prompt_text = (
                                f"{prompt}\n\n※直前の候補には、返信相手の発言に無い前提『{detail}』が含まれていました。"
                                "相手が言っていない経歴・属性を前提にしないでください。引用したレスに書かれていることだけを前提にしてください。"
                            )
                            prompt_variants.append(("anti_borrowed_premise", retry_prompt_text))
                        if compare_enabled:
                            append_hutaba_candidate(
                                compare_candidates,
                                comment=cleaned_comment,
                                verdict="borrowed_premise",
                                model=generation_model,
                                prompt_variants=prompt_variants,
                                variant_idx=variant_idx,
                                target_count=candidate_target_count,
                                next_variant=("base", prompt),
                            )
                        continue

                    # (2) 用語崩れチェック
                    collapsed = find_collapsed_terms(cleaned_comment, frequent_terms)
                    if collapsed:
                        last_candidate_comment = cleaned_comment
                        last_premise_violations = list(collapsed)
                        last_generation_error = RuntimeError(f"スレッド定型用語の崩れが含まれていました: {collapsed}")
                        log.warning(
                            "[hutaba] 用語崩れの疑いで棄却: model=%s url=%s collapsed=%s comment=%r",
                            generation_model,
                            url,
                            collapsed,
                            cleaned_comment,
                        )
                        if prompt_variant == "base" and len(prompt_variants) == 1:
                            detail = "』『".join(collapsed)
                            retry_prompt_text = (
                                f"{prompt}\n\n※直前の候補には、スレッドの定型用語を途中で切った形『{detail}』が含まれていました。"
                                "用語はスレッドで使われている通りの形で書いてください。"
                            )
                            prompt_variants.append(("anti_collapsed_terms", retry_prompt_text))
                        if compare_enabled:
                            append_hutaba_candidate(
                                compare_candidates,
                                comment=cleaned_comment,
                                verdict="collapsed_terms",
                                model=generation_model,
                                prompt_variants=prompt_variants,
                                variant_idx=variant_idx,
                                target_count=candidate_target_count,
                                next_variant=("base", prompt),
                            )
                        continue

                    # (3) 安心断定チェック
                    reassurances = find_unconditional_reassurance(cleaned_comment, quoted_text_for_check)
                    if reassurances:
                        last_candidate_comment = cleaned_comment
                        last_premise_violations = list(reassurances)
                        last_generation_error = RuntimeError(f"安全性が未確定の話題への無条件の安心断定が含まれていました: {reassurances}")
                        log.warning(
                            "[hutaba] 無条件安心断定の疑いで棄却: model=%s url=%s reassurances=%s comment=%r",
                            generation_model,
                            url,
                            reassurances,
                            cleaned_comment,
                        )
                        if prompt_variant == "base" and len(prompt_variants) == 1:
                            retry_prompt_text = (
                                f"{prompt}\n\n※直前の候補には、安全性が未確定の話題への無条件の安心断定が含まれていました。"
                                "断定せず、条件付き（「〜なら」「〜を確認して」）で書くか、分からないことは分からないと書いてください。"
                            )
                            prompt_variants.append(("anti_unconditional_reassurance", retry_prompt_text))
                        if compare_enabled:
                            append_hutaba_candidate(
                                compare_candidates,
                                comment=cleaned_comment,
                                verdict="reassurance",
                                model=generation_model,
                                prompt_variants=prompt_variants,
                                variant_idx=variant_idx,
                                target_count=candidate_target_count,
                                next_variant=("base", prompt),
                            )
                        continue

                # 文数上限ガード（§115: 4文以上のエッセイ化を棄却）
                if cfg_bool("IMG2CHAN_POST_SENTENCE_GUARD_ENABLED", True):
                    sentence_count = _img2chan_sentence_count(cleaned_comment)
                    if sentence_count >= 4:
                        last_ungrounded_names = []
                        last_premise_violations = []
                        last_generation_error = RuntimeError(
                            f"文数が上限（3文）を超過したため棄却しました: {sentence_count}文"
                        )
                        log.warning(
                            "[hutaba] 文数超過のため棄却: model=%s url=%s sentences=%d comment=%r",
                            generation_model,
                            url,
                            sentence_count,
                            cleaned_comment,
                        )
                        if prompt_variant == "base" and not any(
                            v == "anti_sentence_limit" for v, _ in prompt_variants
                        ):
                            if target_reply is None:
                                if quote_post_numbers:
                                    fallback_quote_posts = list(quote_post_numbers)
                                if quote_reply_numbers:
                                    fallback_quote_replies = list(quote_reply_numbers)
                            sentence_retry_prompt = (
                                f"{prompt}\n\n"
                                "※直前の候補は文数が多すぎて論評・エッセイのようになっていました。"
                                "1〜2文で短く簡潔に返し、総括や解説にしないでください。"
                            )
                            if len(prompt_variants) == 1:
                                prompt_variants.append(("anti_sentence_limit", sentence_retry_prompt))
                            elif len(prompt_variants) == 2 and prompt_variants[1][0] == "anti_parrot":
                                prompt_variants[1] = ("anti_sentence_limit", sentence_retry_prompt)
                        if compare_enabled:
                            append_hutaba_candidate(
                                compare_candidates,
                                comment=cleaned_comment,
                                verdict="sentence_limit",
                                model=generation_model,
                                prompt_variants=prompt_variants,
                                variant_idx=variant_idx,
                                target_count=candidate_target_count,
                                next_variant=("base", prompt),
                            )
                        continue

                # 既出ツッコミとの文単位重複ガード（§115）
                if cfg_bool("IMG2CHAN_POST_SIBLING_OVERLAP_GUARD_ENABLED", True):
                    sibling_reply_texts = _collect_sibling_reply_texts(thread, effective_target_reply)
                    if sibling_reply_texts and _img2chan_comment_overlaps_siblings(
                        cleaned_comment, sibling_reply_texts
                    ):
                        last_ungrounded_names = []
                        last_premise_violations = []
                        last_generation_error = RuntimeError(
                            "対象レスへの既出ツッコミと文単位で重複したため棄却しました。"
                        )
                        log.warning(
                            "[hutaba] 既出ツッコミとの重複のため棄却: model=%s url=%s comment=%r",
                            generation_model,
                            url,
                            cleaned_comment,
                        )
                        if prompt_variant == "base" and not any(
                            v == "anti_sibling_overlap" for v, _ in prompt_variants
                        ):
                            if target_reply is None:
                                if quote_post_numbers:
                                    fallback_quote_posts = list(quote_post_numbers)
                                if quote_reply_numbers:
                                    fallback_quote_replies = list(quote_reply_numbers)
                            sibling_retry_prompt = (
                                f"{prompt}\n\n"
                                "※直前の候補は対象レスへの既出の返信（他人のツッコミ）と重なっていました。"
                                "既に他の住人が言ったツッコミ・結論と別の切り口で返してください。"
                            )
                            if len(prompt_variants) == 1:
                                prompt_variants.append(("anti_sibling_overlap", sibling_retry_prompt))
                            elif len(prompt_variants) == 2 and prompt_variants[1][0] == "anti_parrot":
                                prompt_variants[1] = ("anti_sibling_overlap", sibling_retry_prompt)
                        if compare_enabled:
                            append_hutaba_candidate(
                                compare_candidates,
                                comment=cleaned_comment,
                                verdict="sibling_overlap",
                                model=generation_model,
                                prompt_variants=prompt_variants,
                                variant_idx=variant_idx,
                                target_count=candidate_target_count,
                                next_variant=("base", prompt),
                            )
                        continue

                # (4) ペルソナ口調喪失グラウンディング検査（匿名掲示板常体化防止）
                persona_tone_enabled = bool(
                    cfg("HUTABA_PERSONA_TONE_CHECK_ENABLED", cfg("IMG2CHAN_PERSONA_TONE_CHECK_ENABLED", True))
                )
                if persona_tone_enabled:
                    first_person_for_tone = str(cfg("BOT_FIRST_PERSON", "") or "").strip()
                    tone_exempt_chars = int(
                        cfg("HUTABA_PERSONA_TONE_EXEMPT_MAX_CHARS", cfg("IMG2CHAN_PERSONA_TONE_EXEMPT_MAX_CHARS", 20))
                    )
                    tone_markers = _resolve_persona_tone_markers(cfg("PERSONA_TONE_MARKERS", None))
                    tone_code = find_persona_tone_loss(
                        cleaned_comment,
                        first_person=first_person_for_tone,
                        exempt_max_chars=tone_exempt_chars,
                        markers=tone_markers,
                    )
                    tone_reason = persona_tone_reason_message(tone_code) if tone_code else None
                    if tone_reason:
                        last_candidate_comment = cleaned_comment
                        last_generation_error = RuntimeError(f"ペルソナの口調が失われた候補しか作れませんでした: {tone_reason}")
                        log.warning(
                            "[hutaba] ペルソナ口調の喪失で棄却: model=%s url=%s reason=%s comment=%r",
                            generation_model,
                            url,
                            tone_reason,
                            cleaned_comment,
                        )
                        if prompt_variant == "base" and len(prompt_variants) == 1:
                            prompt_variants.append((
                                "persona_tone",
                                (
                                    f"{prompt}\n\n※直前の候補はキャラクターの口調（語尾）が失われ、"
                                    "匿名掲示板の常体（〜だな、〜だろな等）になっていました。今回は大喜利・"
                                    f"定型句の場面ではありません。設定された一人称と語尾{_persona_tone_example_clause(tone_markers)}を"
                                    "使って、同じ内容をキャラクターらしく書き直してください。"
                                ),
                            ))
                        if compare_enabled:
                            last_ungrounded_names = []
                            last_premise_violations = []
                            append_hutaba_candidate(
                                compare_candidates,
                                comment=cleaned_comment,
                                verdict="persona_tone",
                                model=generation_model,
                                prompt_variants=prompt_variants,
                                variant_idx=variant_idx,
                                target_count=candidate_target_count,
                                next_variant=("base", prompt),
                            )
                        continue

                # 既出話題チェック（§139: 候補比較時は候補単位で照合して棄却）
                if (
                    compare_enabled
                    and message is None
                    and target_reply is None
                    and not (thread_state or {}).get("user_requested")
                    and not ((thread_state or {}).get("own_post_nos") or set())
                    and memory_store is not None
                    and cfg_bool("DISCUSSED_TOPICS_ENABLED", True)
                    and globals().get("discussed_topics") is not None
                ):
                    _cand_dt_match: Any = None
                    try:
                        _cand_dt_raw = discussed_topics.find_discussed_topic_match(
                            memory_store,
                            persona=_cfg_persona_namespace(custom_cfg=cfg),
                            candidate_text=cleaned_comment,
                        )
                        _cand_dt_match = (await _cand_dt_raw) if inspect.isawaitable(_cand_dt_raw) else _cand_dt_raw
                    except Exception as _cand_dt_exc:
                        log.debug("[hutaba] 候補比較時の既出話題照合失敗(fail-open): %r", _cand_dt_exc)
                    if isinstance(_cand_dt_match, dict) and _cand_dt_match:
                        last_discussed_topic_match = _cand_dt_match
                        last_ungrounded_names = []
                        last_premise_violations = []
                        last_generation_error = RuntimeError("既出話題と一致したため候補を棄却しました。")
                        append_hutaba_candidate(
                            compare_candidates,
                            comment=cleaned_comment,
                            verdict="discussed_topic",
                            model=generation_model,
                            prompt_variants=prompt_variants,
                            variant_idx=variant_idx,
                            target_count=candidate_target_count,
                            next_variant=("base", prompt),
                        )
                        continue

                if compare_enabled:
                    append_hutaba_candidate(
                        compare_candidates,
                        comment=cleaned_comment,
                        verdict="ok",
                        quote_post_numbers=quote_post_numbers,
                        quote_reply_numbers=quote_reply_numbers,
                        model=generation_model,
                        prompt_variants=prompt_variants,
                        variant_idx=variant_idx,
                        target_count=candidate_target_count,
                        next_variant=("base", prompt),
                    )
                    continue

                comment = cleaned_comment
                break

            if reaction_denial_retry_consumed:
                break
            if compare_enabled and len(compare_candidates) >= candidate_target_count:
                break
            if comment:
                break

        if compare_enabled and compare_candidates:
            _compare_chosen = -1
            _compare_selected: Any = None
            try:
                _compare_ctx = build_hutaba_compare_context(
                    thread,
                    effective_target_reply or target_reply,
                    posts,
                )
                _compare_chosen, _compare_selected = select_best_hutaba_candidate(
                    compare_candidates,
                    context_text=_compare_ctx,
                    discussed_topics_mod=globals().get("discussed_topics"),
                )
            except Exception as _cmp_exc:
                log.warning(
                    "[hutaba] 候補比較の選定に失敗したため先頭通過候補を採用します（fail-open）: url=%s err=%r",
                    url,
                    _cmp_exc,
                )
                for _idx, _cand in enumerate(compare_candidates):
                    if _cand.get("verdict") == "ok":
                        _compare_chosen, _compare_selected = _idx, _cand
                        break
            if _compare_chosen >= 0 and isinstance(_compare_selected, dict):
                comment = str(_compare_selected.get("comment") or "")
                quote_post_numbers = list(_compare_selected.get("quote_post_numbers") or [])
                quote_reply_numbers = list(_compare_selected.get("quote_reply_numbers") or [])
                generation_model = str(_compare_selected.get("model") or generation_model)
            try:
                await record_hutaba_candidate_compare(
                    memory_store,
                    candidates=compare_candidates,
                    chosen=_compare_chosen,
                    url=url,
                    persona=_cfg_persona_namespace(custom_cfg=cfg),
                )
            except Exception as _rec_exc:
                log.warning(
                    "[hutaba] 候補比較の記録呼び出しに失敗しました（fail-open）: url=%s err=%r",
                    url,
                    _rec_exc,
                )
            if not comment and last_image_claim_csv and not last_ungrounded_names and not last_premise_violations:
                log.info(
                    "[hutaba] 画像引用チェックで投稿を見送り: claims=%s",
                    last_image_claim_csv,
                )
                return "", [], []
            if (
                not comment
                and isinstance(last_discussed_topic_match, dict)
                and last_discussed_topic_match
                and not last_ungrounded_names
                and not last_premise_violations
            ):
                log.info(
                    "[hutaba] 既出話題のため自発投稿を見送り: url=%s candidate=%r matched_summary=%r matched_at=%s",
                    url,
                    str(compare_candidates[0].get("comment") or ""),
                    last_discussed_topic_match.get("summary", ""),
                    last_discussed_topic_match.get("created_at") or last_discussed_topic_match.get("timestamp", ""),
                )
                return "", [], []

        # 文除去フォールバック（候補が全て棄却され、最後の理由が未グラウンディング名詞の場合）
        if not comment and bool(cfg("HUTABA_NAME_GROUNDING_STRIP_FALLBACK", True)):
            if last_candidate_comment and last_ungrounded_names:
                stripped = strip_ungrounded_person_sentences(last_candidate_comment, last_ungrounded_names)
                if stripped and not find_ungrounded_person_names(stripped, thread_terms, persona_names=persona_names):
                    log.info("[hutaba] 捏造名を含む文を除去して投稿文を採用: original=%r stripped=%r", last_candidate_comment, stripped)
                    comment = stripped

        # 文除去フォールバック（前提・用語・安心断定チェックによる棄却時の救済）
        if not comment and bool(cfg("HUTABA_PREMISE_GROUNDING_STRIP_FALLBACK", cfg("IMG2CHAN_PREMISE_GROUNDING_STRIP_FALLBACK", True))):
            if last_candidate_comment and last_premise_violations and not last_ungrounded_names:
                stripped = strip_premise_grounding_sentences(last_candidate_comment, last_premise_violations)
                non_quote = _extract_hutaba_non_quote_body(stripped)
                quoted_text_for_check = str(effective_target_reply.get("text") or "") if effective_target_reply else ""
                if (
                    non_quote
                    and not find_borrowed_premise(stripped, quoted_text_for_check)
                    and not find_collapsed_terms(stripped, frequent_terms)
                    and not find_unconditional_reassurance(stripped, quoted_text_for_check)
                    and not find_ungrounded_person_names(stripped, thread_terms, persona_names=persona_names)
                ):
                    log.info("[hutaba] 前提違反・用語崩れ等の文を除去して投稿文を採用: original=%r stripped=%r", last_candidate_comment, stripped)
                    comment = stripped

        if not comment:
            raise last_generation_error or RuntimeError("投稿文生成に失敗しました。")

        # 語彙重複による強制補完を廃止: モデルが quote_post_numbers を空にした場合は
        # 無理に直近レスへ引用誤爆させず、スレッド全体への独立発言として扱う

        if reaction_denial_retried:
            log_hutaba_denial_guard_regenerated(url=url, thread=thread)

        log.info(
            "[hutaba] レス文生成完了: url=%s model=%s comment=%r quote_posts=%s",
            url,
            generation_model,
            comment,
            quote_post_numbers,
        )

        return comment, quote_post_numbers, quote_reply_numbers


Img2ChanPostingMixin = _Img2chanPostingMixin

