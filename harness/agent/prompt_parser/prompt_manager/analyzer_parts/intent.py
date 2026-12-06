"""事前分析で用いるルールベース意図推定・スキップ判定関数群。"""
from __future__ import annotations

import re
from typing import Any

from ollama_bot.common.bot_identity import BotIdentity, is_bot_name_mentioned
from ollama_bot.common.config_helpers import cfg
from .detectors import (
    _looks_like_puzzle_or_riddle_message,
    detect_third_party_hearsay,
    is_reply_to_bot_message,
    looks_like_ai_utterance_confirmation,
    looks_like_provider_livelihood_joke,
    looks_like_sophistry_or_false_rule,
    looks_like_user_deduction_or_confirmation,
    looks_like_user_playful_request_or_command,
    looks_like_user_reply_request,
)

def _should_skip_intent_analysis(
    *,
    current_user_text: str,
    last_assistant_text: str,
    context_lines: list[str] | None = None,
) -> bool:
    text = (current_user_text or "").strip()
    if not text:
        return True

    if (
        looks_like_user_playful_request_or_command(text)
        or looks_like_user_reply_request(text)
        or _looks_like_puzzle_or_riddle_message(text, context_lines=context_lines)
        or looks_like_sophistry_or_false_rule(text)
    ):
        return False

    compact = "".join(text.split())
    short_threshold = int(cfg("OLLAMA_INTENT_SKIP_MAX_CHARS", 120) or 120)
    if len(compact) > short_threshold:
        return False

    if "\n" in text:
        return False
    if any(ch in text for ch in ("?", "？")):
        return False

    easy_markers = (
        "おはよ", "こんにちは", "こんばんは", "ただいま", "おやすみ",
        "眠い", "ねむ", "疲れ", "つかれ", "しんど", "だる", "暇",
        "ありがとう", "草", "w", "笑", "なんで", "ほんと", "マジ", "まじ",
        "了解", "りょ", "うける", "やば", "かわいい", "可愛い", "かわよ",
        "それな", "たすかる", "助かる", "えらい", "すごい", "すげ", "うけた",
        "して", "やって", "見て", "教えて", "どう", "何これ", "これ", "それ",
    )
    if any(marker in text for marker in easy_markers):
        return True

    if last_assistant_text and len(compact) <= 40:
        return True

    return False


def _infer_user_intent_without_llm(
    *,
    current_user_text: str,
    last_assistant_text: str,
    is_reply_to_other_user: bool = False,
    is_reply_to_bot: bool = False,
    bot_identity: BotIdentity | None = None,
    context_lines: list[str] | None = None,
) -> dict[str, Any]:
    text = str(current_user_text or "").strip()
    if not text:
        return {
            "intent": "",
            "target_is_ai": False,
            "should_clarify": True,
            "reason": "heuristic_empty",
        }

    compact = re.sub(r"\s+", "", text)
    lowered = compact.lower()

    # AI宛て返信の早期判定
    is_reply_to_bot_detected = is_reply_to_bot_message(
        text,
        is_reply_to_bot=is_reply_to_bot,
        bot_identity=bot_identity,
    )
    if is_reply_to_bot_detected:
        is_reply_to_other_user = False

    effective_ctx = list(context_lines or [])
    if last_assistant_text and last_assistant_text not in effective_ctx:
        effective_ctx.append(last_assistant_text)
    if not is_reply_to_other_user and _looks_like_puzzle_or_riddle_message(text, context_lines=effective_ctx):
        return {
            "intent": "クイズ・パズル",
            "target_is_ai": True,
            "should_clarify": False,
            "needs_reasoning": True,
            "reason": "heuristic_puzzle_or_riddle",
        }

    if looks_like_sophistry_or_false_rule(text):
        return {
            "intent": "ツッコミ",
            "target_is_ai": not is_reply_to_other_user,
            "should_clarify": False,
            "reason": "heuristic_sophistry_teasing_rule",
        }

    if looks_like_provider_livelihood_joke(text):
        return {
            "intent": "ボケ" if is_reply_to_other_user else "ツッコミ",
            "target_is_ai": not is_reply_to_other_user,
            "should_clarify": False,
            "reason": "heuristic_provider_livelihood_joke",
        }

    is_playful_request = looks_like_user_playful_request_or_command(text)
    is_reply_request = looks_like_user_reply_request(text)

    if is_reply_to_bot_detected and (is_playful_request or is_reply_request):
        return {
            "intent": "依頼",
            "target_is_ai": True,
            "should_clarify": False,
            "reason": "heuristic_reply_to_bot_request",
        }

    if re.search(r"(おはよ|こんにちは|こんばんは|ただいま|おやすみ)", text):
        return {
            "intent": "greeting",
            "target_is_ai": False,
            "should_clarify": False,
            "reason": "heuristic_greeting",
        }

    if re.search(r"(眠い|ねむ|疲れ|つかれ|しんど|だる|暇|うれし|嬉し|かなしい|悲し|寂し|さみし|腹減|おなかすいた)", text):
        return {
            "intent": "monologue",
            "target_is_ai": False,
            "should_clarify": False,
            "reason": "heuristic_monologue",
        }

    direct_request = is_playful_request or is_reply_request or bool(re.search(
        r"(言って(?!た|いた|こと|んだ|んです)|言ってみて|言うて|呼んで(?!た|いた)|歌って(?!た|いた)|唱えて(?!た|いた)|叫んで(?!た|いた)|真似して(?!た|いた)|演じて(?!た|いた)|やって(?!た|いた)|やってみて|してみて|してくれ|してよ|しておくれ|してちょうだい|して\?|して？|して$|して。|して！|して!|教えて|教えろ|見せて|見せてくれ|答えて|話して|要約して|調べて|解説して|どうする|どう思う|できる\?|できる？|できるか|くれる\?|くれる？|ほしい|頼む|お願い)",
        text,
    ))
    looks_like_question = bool(re.search(r"[?？]|\bwhat\b|\bwhy\b|\bhow\b", lowered))

    is_hearsay, hearsay_subject, hearsay_content = detect_third_party_hearsay(text)
    if is_hearsay and not direct_request:
        return {
            "intent": "状況報告",
            "target_is_ai": False,
            "should_clarify": False,
            "reason": "heuristic_third_party_hearsay",
            "hearsay_subject": hearsay_subject,
            "hearsay_content": hearsay_content,
        }

    bot_name_in_text = is_bot_name_mentioned(text, bot_identity) or bool(re.search(r"<@!?\d+>", text))

    if is_reply_to_other_user:
        explicit_bot_mention = bot_name_in_text or bool(re.search(
            r"(bot|ボット|ai)",
            lowered,
        ))
        if explicit_bot_mention and direct_request:
            return {
                "intent": "request",
                "target_is_ai": True,
                "should_clarify": False,
                "reason": "heuristic_explicit_bot_request_in_reply",
            }
        if explicit_bot_mention and looks_like_question:
            return {
                "intent": "question",
                "target_is_ai": True,
                "should_clarify": False,
                "reason": "heuristic_explicit_bot_question_in_reply",
            }
        return {
            "intent": "statement",
            "target_is_ai": False,
            "should_clarify": False,
            "reason": "heuristic_reply_to_other_user",
        }

    ai_status_mention = bool(re.search(
        r"(怒ってる|おこってる|怒った|怒り|ブチギレ|泣いてる|泣いた|笑ってる|笑った|機嫌|ツンデレ|デレた|照れてる|ビビってる|怖がってる|bot|ボット|AI|お前|君|あんた|あなた)",
        text,
    )) or bot_name_in_text

    address_or_manner_tsukkomi = bool(
        last_assistant_text
        and re.search(
            r"(呼び捨て|タメ口|ため口|タメぐち|敬語|さん付け|ちゃん付け|君付け|くん付け|呼び方|急にタメ|誰それ)",
            compact,
        )
    )

    if address_or_manner_tsukkomi:
        return {
            "intent": "ツッコミ",
            "target_is_ai": True,
            "should_clarify": False,
            "reason": "heuristic_address_or_manner_tsukkomi",
        }

    if looks_like_ai_utterance_confirmation(text, last_assistant_text=last_assistant_text):
        return {
            "intent": "確認",
            "target_is_ai": True,
            "should_clarify": False,
            "reason": "heuristic_ai_utterance_confirmation",
        }

    if looks_like_user_deduction_or_confirmation(text, last_assistant_text=last_assistant_text):
        return {
            "intent": "確認",
            "target_is_ai": False,
            "should_clarify": False,
            "reason": "heuristic_user_deduction_or_confirmation",
        }

    if direct_request or looks_like_question or ai_status_mention:
        return {
            "intent": "request" if direct_request else ("question" if looks_like_question else "statement"),
            "target_is_ai": True,
            "should_clarify": False,
            "reason": "heuristic_direct_question_or_mention",
        }

    if len(compact) <= 4 and re.fullmatch(r"(これ|それ|あれ|どれ|え|ん|は\?|は？|それで)", compact):
        return {
            "intent": "unclear",
            "target_is_ai": bool(last_assistant_text),
            "should_clarify": True,
            "reason": "heuristic_too_short",
        }

    return {
        "intent": "statement",
        "target_is_ai": False,
        "should_clarify": False,
        "reason": "heuristic_default",
    }
