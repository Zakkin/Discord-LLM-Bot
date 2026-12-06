"""返信前リサーチの要否判定、検索実行、調査結果へのフィードバック記録を担当するMixin。"""
import asyncio
import contextlib
import inspect
import logging
import re
import time
import unicodedata
from typing import Any, Awaitable, Callable, Optional

import discord

try:
    from lib.error_report import report_error
except ImportError:
    def report_error(site: str, exc: BaseException) -> None: pass

from ollama_bot.ollama_chat_.ollama_chat_helpers import _cached_other_channel_response_allowed, _get_channel_kind, _infer_feedback_type, _is_force_response_trigger, _reply_model_timeout_fallback, looks_like_feedback_text
from harness.agent.prompt_parser.prompt_manager.context_helpers import (
    _check_context_flow,
    _find_last_assistant_message_text,
)
from front.discord.common.bot_identity import resolve_bot_identity
from front.discord.common.discord_helpers import author_id, channel_id, content, display_name
from front.discord.utils import strip_discord_mentions
from lib.text_utils import extract_urls
from harness.agent.prompt_parser.prompt_manager.history_helpers import safe_message_content, find_recent_bot_and_user_pair
from ollama_bot.common.ollama_helpers import extract_first_user_facing_reply, sanitize_generated_reply, truncate_text, looks_like_abnormal_assistant_reply, looks_like_parrot_reply, _normalize_compare_text, call_ollama_json, release_ollama_model, should_skip_unknown_reply, looks_like_unknown_or_incomprehension_reply, sanitize_unknown_denial_for_known_subject
from harness.agent.tool_registry.umigame_helpers import (
    _build_umigame_clear_append_message,
    _looks_like_umigame_clear,
)
from harness.agent.tool_registry.web_research import (
    build_img_thread_direct_reply,
    build_unknown_topic_fallback_reply,
    check_memory_for_topic,
    clean_img_thread_fragment,
    detect_deepdive_followup,
    detect_reply_research_rules,
    is_plausible_topic_subject,
    research_dispatch,
)
from ollama_bot.ollama_chat_.ollama_chat_texts import build_reply_research_decider_prompt, build_reply_research_decider_system_prompt, build_research_grounded_reply_prompt
from ollama_bot.common.config_helpers import cfg, cfg_bool, cfg_int, cfg_float, cfg_primary_channel_id, cfg_persona_namespace
from ollama_bot.ollama_chat_.ollama_chat_types import MessageRuntime, ReplyModelTimeoutError
from front.discord.turn_budget import record_turn_budget_skip, turn_budget_exceeded
from front.discord.research_events_parts.retry_prompts import (
    _CONSULTATION_SELF_PROJECTION_RE,
    _CONSULTATION_SOLUTION_MARKER_RE,
    _META_SEARCH_ACTION_RE,
    _META_SEARCH_FAILURE_OR_NOISE_RE,
    _RESEARCH_DUMP_QUESTION_PATTERN,
    _RESEARCH_DUMP_REACTION_PATTERN,
    _TOPIC_OPINION_EVASION_APOLOGY_PATTERN,
    _TOPIC_OPINION_EVASION_LACK_PATTERN,
    _build_consultation_solution_retry_prompt,
    _build_contextual_reaction_retry_prompt,
    _build_research_conversation_retry_prompt,
    _build_topic_opinion_retry_prompt,
    _extract_speaker_from_context_line,
    _is_abnormal_or_abusive_topic,
    _looks_like_consultation_evasion_or_lecture,
    _looks_like_meta_search_failure_report,
    _looks_like_raw_research_dump,
    _looks_like_topic_opinion_evasion_reply,
    should_send_timeout_fallback,
)
from front.discord.research_events_parts.base import (
    _extract_first_hutaba_thread_url,
    _get_img2chan_helper,
)
from front.discord.research_events_parts.decision_mixin import (
    REPLY_RESEARCH_DECISION_SCHEMA,
    _ResearchDecisionMixin,
)
from front.discord.research_events_parts.generation_mixin import _ResearchGenerationMixin
from front.discord.research_events_parts.resolution_mixin import _ResearchResolutionMixin
from front.discord.research_events_parts.sending_mixin import _ResearchSendingMixin

log = logging.getLogger("ollama_bot.ollama_chat")

from typing import TYPE_CHECKING

from front.discord.utils import strip_discord_mentions
from lib.text_utils import extract_urls
from front.discord.common.bot_identity import resolve_bot_identity
from harness.agent.prompt_parser.prompt_manager.research_prompts import (
    append_research_citations as _append_research_citations_fn,
    build_research_context_text,
    build_research_reply_base_prompt,
    build_research_break_base_prompt_text,
)

if TYPE_CHECKING:
    from ollama_bot.ollama_chat_.ollama_chat_types import OllamaChatProtocol
    _ResearchEventBase = OllamaChatProtocol
else:
    _ResearchEventBase = object


class _ResearchEventMixin(
    _ResearchDecisionMixin,
    _ResearchGenerationMixin,
    _ResearchResolutionMixin,
    _ResearchSendingMixin,
    _ResearchEventBase,
):
    def _get_img2chan_helper(self) -> Any:
        return _get_img2chan_helper()

    def _clean_img_thread_fragment(self, text: object, *, max_chars: int = 80) -> str:
        return clean_img_thread_fragment(text, max_chars=max_chars)

    def _build_img_thread_direct_reply(self, research_result: dict[str, Any] | None) -> str:
        return build_img_thread_direct_reply(research_result)




