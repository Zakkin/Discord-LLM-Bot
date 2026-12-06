"""事前分析で用いる MCP ルーティング分類関数群。"""
from __future__ import annotations

import logging
import re
from typing import Any

from ollama_bot.common import ollama_helpers
from ollama_bot.common.config_helpers import cfg
from ..analysis_prompts import (
    MCP_ROUTER_SYSTEM_PROMPT,
    MCP_ROUTING_DECISION_SCHEMA,
    build_mcp_routing_prompt,
)
from .detectors import _EXTERNAL_URL_RE

log = logging.getLogger("harness.agent.prompt_manager.analyzer")

def _classifier_model_name() -> str:
    return cfg("OLLAMA_CLASSIFIER_MODEL", cfg("OLLAMA_UTILITY_MODEL", cfg("OLLAMA_MODEL", "")))


async def classify_mcp_routing(
    user_text: str,
    context_lines: list[str] | None = None,
    rule_hints: dict[str, Any] | None = None,
    model: str | None = None,
    timeout_sec: float = 4.0,
) -> dict[str, Any]:
    """小型分類モデル（middle-llm: Qwen3.5-9B, temperature=0, num_predict 256）を用いて、
    外部MCPツール（天気・Chrome・Web検索・ふたば・X等）の呼び出し要否と種別を高速分類する。
    """
    decision_model = model or _classifier_model_name()
    raw_text = str(user_text or "").strip()
    hints = dict(rule_hints or {})

    # 事前ヒューリスティック抽出
    url_match = _EXTERNAL_URL_RE.search(raw_text)
    has_url = bool(url_match)
    weather_keywords = ("天気", "気温", "雨", "傘", "台風", "予報", "降水確率", "晴れ", "曇り")
    has_weather_term = any(k in raw_text for k in weather_keywords)

    if "url_present" not in hints:
        hints["url_present"] = has_url
    if "weather_term_present" not in hints:
        hints["weather_term_present"] = has_weather_term

    # 明らかな空文字・短文挨拶・相槌の超高速バイパス（LLM呼び出し不要）
    compact = re.sub(r"\s+", "", raw_text)
    if not compact or compact in ("はい", "いいえ", "うん", "ううん", "草", "なるほど", "そっか", "わかった", "おはよう", "おやすみ", "こんにちは"):
        return {
            "needs_mcp": False,
            "mcp_category": "none",
            "tool_name": "",
            "query": "",
            "reason": "短文挨拶・相槌バイパス",
        }

    # middle-llm に問い合わせ
    try:
        prompt = build_mcp_routing_prompt(
            user_text=raw_text,
            context_lines=context_lines,
            rule_hints=hints,
        )
        result = await ollama_helpers.call_ollama_json(
            prompt,
            system_prompt=MCP_ROUTER_SYSTEM_PROMPT,
            schema=MCP_ROUTING_DECISION_SCHEMA,
            think=False,
            model=decision_model,
            timeout_sec=timeout_sec,
            retries=0,
            temperature=0.0,
            num_predict=256,
        )
        if isinstance(result, dict) and "needs_mcp" in result:
            needs_mcp = bool(result.get("needs_mcp"))
            category = str(result.get("mcp_category") or "none").strip()
            tool_name = str(result.get("tool_name") or "").strip()
            query = str(result.get("query") or "").strip()
            reason = str(result.get("reason") or "").strip()[:30]

            # 多重防御: 天気共感（「今日暑いね」など）の誤爆を事後ガード
            if category == "weather" and not any(k in raw_text for k in ("何", "どう", "教え", "？", "?", "度", "確率", "降る", "傘", "予報")):
                if any(k in raw_text for k in ("暑い", "寒い", "涼しい", "じめじめ", "いい天気", "青空")):
                    log.info("[prompt-manager] classify_mcp_routing: sanitized weather empathy to none for text=%r", raw_text)
                    return {
                        "needs_mcp": False,
                        "mcp_category": "none",
                        "tool_name": "",
                        "query": "",
                        "reason": "天候共感・感想のため不要",
                    }

            return {
                "needs_mcp": needs_mcp,
                "mcp_category": category if needs_mcp else "none",
                "tool_name": tool_name if needs_mcp else "",
                "query": query if needs_mcp else "",
                "reason": reason,
            }
    except Exception as e:
        log.warning("[prompt-manager] classify_mcp_routing call_ollama_json failed: %r; using fallback rules", e)

    # フォールバック（ルールベース判定）
    if has_url and url_match:
        return {
            "needs_mcp": True,
            "mcp_category": "chrome_browser",
            "tool_name": "chrome_read_url",
            "query": url_match.group(0),
            "reason": "URL検出フォールバック",
        }
    if has_weather_term and any(q in raw_text for q in ("何", "どう", "教え", "？", "?", "度", "降る", "傘", "予報")):
        return {
            "needs_mcp": True,
            "mcp_category": "weather",
            "tool_name": "jma_get_weather",
            "query": raw_text,
            "reason": "天気照会フォールバック",
        }

    return {
        "needs_mcp": False,
        "mcp_category": "none",
        "tool_name": "",
        "query": "",
        "reason": "通常対話フォールバック",
    }
