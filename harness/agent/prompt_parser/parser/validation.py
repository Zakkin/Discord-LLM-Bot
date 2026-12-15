"""生成文の品質・安全性検証（オウム返し、文末途切れ、非日本語、異常返答、使用不能返答等の判定）。"""
from __future__ import annotations

import logging

log = logging.getLogger("harness.agent.prompt_parser.parser.validation")

from .cleaner import (
    _normalize_compare_text,
    _normalize_topic_echo_text,
    _opening_echo_fragment,
    extract_effective_first_clause,
    strip_leading_interjections,
    strip_markdown_artifacts,
)
from .patterns import (
    looks_like_multi_turn_output,
    looks_like_prompt_leak,
    looks_like_reasoning_leak,
)

from harness.agent.prompt_parser.parser.validation_parts.parrot import (
    _CONTRAST_PREMISE_TSUKKOMI_KEYWORDS,
    _CONTENT_STEM_RE,
    _CONTEXT_LEADING_TIMESTAMP_RE,
    _PEER_HEDGING_SYNONYM_MAP,
    _PEER_PERSONA_TAIL_STRIP_RE,
    _SELF_PROJECTION_GENERIC_WORDS,
    _SELF_PROJECTION_HABIT_ENDING_RE,
    _SELF_PROJECTION_SUBJECT_RE,
    _SPEAKER_RELATION_SUFFIX_RE,
    _extract_peer_utterance_from_context_line,
    _is_compliance_or_acceptance_clause,
    _is_contrast_premise_tsukkomi_reply,
    _is_greeting_or_introduction_clause,
    _is_rhetorical_question_tsukkomi_reply,
    _is_short_noun_reaction_clause,
    _is_validation_ending_clause,
    _looks_like_opening_topic_echo,
    _looks_like_self_projection_mirror_echo,
    _match_rhetorical_question_tsukkomi,
    _normalize_peer_core_clause,
    looks_like_context_peer_plagiarism,
    looks_like_parrot_reply,
    strip_plagiarized_clauses,
)
from harness.agent.prompt_parser.parser.validation_parts.abnormal import (
    _CHINESE_PHRASE_LEAK_RE,
    _MISDIRECTED_CONFUSION_RE,
    _SIMPLIFIED_CHINESE_CHARS_RE,
    _extract_final_clause_core,
    _looks_too_similar_to_previous_reply,
    _normalize_sentence_for_repeat,
    _split_sentences_preserve_endings,
    contains_chinese_leak,
    find_repeated_reply_sentence,
    looks_like_abnormal_assistant_reply,
    looks_like_false_style_accusation,
    looks_like_mimicked_kaomoji_or_hanging_tail,
    looks_like_misdirected_confusion_reply,
    looks_like_non_japanese_reply,
    looks_like_similar_to_previous_reply,
    looks_like_time_of_day_contradiction,
    looks_like_truncated_reply,
    looks_like_unusable_assistant_reply,
)
from harness.agent.prompt_parser.parser.validation_parts.character_and_unknown import (
    ABNORMAL_REJECTION_PATTERNS,
    INCOMPREHENSION_REPLY_PATTERNS,
    LANGUAGE_CAPABILITY_PATTERNS,
    UNKNOWN_WORD_INCOMPREHENSION_PATTERNS,
    _DISLIKE_OR_DENIAL_PATTERNS,
    _FAVORITE_OR_EXPERIENCED_PATTERNS,
    _INEXPERIENCED_OR_TASTE_QUERY_PATTERNS,
    _KATAKANA_TOKEN_RE,
    _KNOWN_SUBJECT_PATTERNS,
    _PERSON_CONTEXT_PATTERN,
    _PERSON_FULLNAME_RE,
    _UNKNOWN_DENIAL_PATTERNS,
    _is_quotation_use,
    extract_unknown_incomprehension_word,
    find_ungrounded_person_names,
    looks_like_abnormal_rejection,
    looks_like_character_deviation,
    looks_like_self_contradicting_reply,
    looks_like_unknown_or_incomprehension_reply,
    looks_like_unknown_word_incomprehension,
    should_skip_unknown_reply,
)
from harness.agent.prompt_parser.parser.validation_parts.persona_tone import (
    _BARE_POLITE_ENDING_RE,
    _DEARU_TONE_ENDING_RE,
    _FORBIDDEN_FIRST_PERSONS,
    _FORBIDDEN_FIRST_PERSON_KANA_RE,
    _PERSONA_SENTENCE_ENDINGS,
    _PERSONA_TONE_MARKERS,
    _PERSONA_TONE_REASON_MESSAGES,
    _PLAIN_TONE_ENDING_RE,
    _POLITE_OR_PERSONA_ENDING_RE,
    _STRICT_PERSONA_SENTENCE_ENDINGS,
    _STRONG_PLAIN_ENDING_RE,
    _count_persona_final_sentences,
    _count_strict_persona_sentences,
    find_persona_tone_loss,
    persona_tone_reason_message,
)

