"""
[AI Agent Summary]
ハーネス 1-3. メモリマネージャー (Memory Manager) パッケージのエントリポイント。
Entry point for Harness 1-3 Memory Manager, exporting MemoryStore, logic, and reflection utilities.
"""
from __future__ import annotations

from .extractor import (
    ALLOWED_MEMORY_TYPES,
    BLOCKED_MEMORY_TYPES,
    MEMORY_EXTRACTION_SCHEMA,
    extract_and_store_memory,
    maybe_extract_passive_channel_memory,
    normalize_memory_text,
)
from .reflection import (
    DEEP_REFLECTION_SYSTEM_PROMPT,
    DEFAULT_REFLECTION_SYSTEM_PROMPT,
    build_deep_reflection_prompt,
    build_reflection_memory_lines,
    build_reflection_prompt,
    choose_aggregated_belief_text,
    extract_reflection_belief_subject,
    format_existing_beliefs_for_prompt,
    is_reflection_belief_valid,
    is_same_reflection_subject,
    merge_reflection_rows,
    normalize_reflection_belief,
    normalize_reflection_concept,
)
from .retriever import get_relevant_memories
from .store import MemoryStore
from .summarizer import (
    HABIT_PROFILE_SCHEMA,
    SUMMARY_SCHEMA,
    format_user_habit_profile_lines,
    get_user_habit_profile,
    get_user_habit_profile_lines,
    maybe_store_training_candidate,
    maybe_update_channel_summary,
    update_user_habit_profile,
)
from .user_identity_resolver import (
    extract_user_id_from_tag,
    format_user_internal_tag,
    get_user_aliases_from_store,
    render_user_facing_text,
    replace_aliases_with_current_name,
    resolve_user_display_name,
    strip_user_internal_tags,
)
from .types import (
    ChannelSummaryRecord,
    FuturePromptRecord,
    MemoryEpisode,
    MemoryRecord,
    MemoryStoreProtocol,
    ReflectionBelief,
    UserHabitProfile,
    UserInterest,
)

from .post_reply_handler import (
    build_episode_what_text,
    episode_importance_score,
    episode_source_label,
    handle_post_reply_memory_and_summary,
    maybe_store_episode_memory,
    summarize_bot_action_for_episode,
    trim_memory_context_lines,
)
from .slang import (
    DEFAULT_BBS_SLANG_DICT,
    SlangEntry,
    filter_query_terms_by_slang,
    format_slang_guidance_for_prompt,
    load_slangs_from_db,
    lookup_slang_in_text,
    seed_default_slangs,
    upsert_slang,
)

__all__ = [
    # Store
    "MemoryStore",
    "MemoryStoreProtocol",
    # User Identity Resolver
    "extract_user_id_from_tag",
    "format_user_internal_tag",
    "strip_user_internal_tags",
    "replace_aliases_with_current_name",
    "render_user_facing_text",
    "resolve_user_display_name",
    "get_user_aliases_from_store",
    # Types
    "MemoryRecord",
    "MemoryEpisode",
    "UserHabitProfile",
    "UserInterest",
    "ReflectionBelief",
    "FuturePromptRecord",
    "ChannelSummaryRecord",
    # Logic & Pipeline
    "get_relevant_memories",
    "extract_and_store_memory",
    "maybe_extract_passive_channel_memory",
    "update_user_habit_profile",
    "get_user_habit_profile",
    "format_user_habit_profile_lines",
    "get_user_habit_profile_lines",
    "maybe_store_training_candidate",
    "maybe_update_channel_summary",
    "normalize_memory_text",
    "normalize_reflection_belief",
    "handle_post_reply_memory_and_summary",
    "maybe_store_episode_memory",
    "episode_importance_score",
    "episode_source_label",
    "summarize_bot_action_for_episode",
    "build_episode_what_text",
    "trim_memory_context_lines",
    # Reflection
    "DEFAULT_REFLECTION_SYSTEM_PROMPT",
    "DEEP_REFLECTION_SYSTEM_PROMPT",
    "build_reflection_prompt",
    "build_deep_reflection_prompt",
    "build_reflection_memory_lines",
    "choose_aggregated_belief_text",
    "extract_reflection_belief_subject",
    "format_existing_beliefs_for_prompt",
    "is_reflection_belief_valid",
    "is_same_reflection_subject",
    "merge_reflection_rows",
    "normalize_reflection_concept",
    # Schemas & Types
    "MEMORY_EXTRACTION_SCHEMA",
    "SUMMARY_SCHEMA",
    "HABIT_PROFILE_SCHEMA",
    "ALLOWED_MEMORY_TYPES",
    "BLOCKED_MEMORY_TYPES",
    # BBS Slang Manager
    "DEFAULT_BBS_SLANG_DICT",
    "SlangEntry",
    "seed_default_slangs",
    "upsert_slang",
    "load_slangs_from_db",
    "lookup_slang_in_text",
    "filter_query_terms_by_slang",
    "format_slang_guidance_for_prompt",
]
