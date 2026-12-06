"""research_events 分割パーツ共通の基底クラス・フォールバック・ふたばURL補助関数。"""
from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

try:
    from lib.error_report import report_error
except ImportError:
    def report_error(site: str, exc: BaseException) -> None: pass

if TYPE_CHECKING:
    import discord
    from ollama_bot.ollama_chat_.ollama_chat_types import MessageRuntime, OllamaChatProtocol

    class _ResearchPartsBase(OllamaChatProtocol):
        """分割された各リサーチ Mixin 間で参照し合うメソッドの静的型宣言。"""

        def _get_img2chan_helper(self) -> Any: ...
        def _build_research_context_text(self, runtime: MessageRuntime) -> str: ...
        async def _build_research_break_base_prompt(
            self,
            message: discord.Message,
            runtime: MessageRuntime,
            *,
            incoming_emotion_scores: dict[str, float] | None = None,
        ) -> tuple[str, str, dict[str, Any]]: ...
        def _default_research_provisional_text(self, decision: dict[str, Any] | None = None) -> str: ...
        def _choose_research_provisional_text(
            self,
            *,
            model_result: dict[str, Any],
            base_decision: dict[str, Any],
            user_text: str,
        ) -> str: ...
        def _normalize_research_mode(self, mode: object, *, fallback: str = "simple_search") -> str: ...
        def _should_use_research_reply(self, decision: dict[str, Any] | None) -> bool: ...
        def _research_summary_looks_like_login_wall(self, summary: str) -> bool: ...
        def _is_research_result_insufficient(self, research_result: dict[str, Any] | None) -> bool: ...
        def _build_research_failure_reply(
            self,
            decision: dict[str, Any] | None,
            research_result: dict[str, Any] | None,
        ) -> str: ...
        def _is_configured_failure_reply(self, reply: str) -> bool: ...
        def _build_img_thread_direct_reply(self, research_result: dict[str, Any] | None) -> str: ...
        async def _generate_research_backed_reply(
            self,
            message: discord.Message,
            runtime: MessageRuntime,
            *,
            base_prompt: str,
            last_assistant_text: str,
            intent_info: dict[str, Any],
            research_decision: dict[str, Any],
            research_result: dict[str, Any],
            delib_correction: str = "",
        ) -> str: ...
        def _store_channel_research_cache(self, cid: int | None, result: dict[str, Any]) -> None: ...
        async def _resolve_research_with_deepdive(
            self,
            message: discord.Message,
            runtime: MessageRuntime,
            research_decision: dict[str, Any],
            research_context: str,
        ) -> tuple[dict[str, Any], bool]: ...
else:
    _ResearchPartsBase = object


def _get_img2chan_helper() -> Any:
    """ふたば/img2chan用ドメインヘルパーを取得する。"""
    try:
        from front.registry import load_domain_helper
        return load_domain_helper("hutaba")
    except Exception:
        try:
            import front.hutaba.client.img2chan as _helper_hutaba
            return _helper_hutaba
        except Exception:
            try:
                import harness.agent.tool_registry.mcp.chrome.img2chan as _helper_chrome
                return _helper_chrome
            except Exception:
                return None


def _extract_first_hutaba_thread_url(text: str, *, helper: Any = None) -> str:
    """テキストから先頭のふたばスレッドURL（img/may）を1件のみ抽出する。"""
    if not text:
        return ""
    if helper is None:
        helper = _get_img2chan_helper()
    if helper is not None and hasattr(helper, "_extract_img_thread_urls_full"):
        try:
            urls = helper._extract_img_thread_urls_full(text)
            if urls and isinstance(urls, (list, tuple)):
                for u in urls:
                    u_str = str(u).strip()
                    if u_str:
                        return u_str
        except Exception:
            pass
    m = re.search(r"https?://(?:img|may)\.2chan\.net/b/res/\d+\.htm", text, re.IGNORECASE)
    return m.group(0) if m else ""

