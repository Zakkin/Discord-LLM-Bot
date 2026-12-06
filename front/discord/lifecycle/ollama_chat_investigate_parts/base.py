"""ollama_chat_investigate 分割パーツ共通の基底クラスおよびオプショナル補助バインディング。"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable

_factcheck_salvage_enabled: Callable[[], bool] | None
_salvage_checkability: Callable[[Any], dict[str, Any] | None] | None
_salvage_checkability_from_error: Callable[[BaseException], dict[str, Any] | None] | None
_salvage_search_query_from_error: Callable[[BaseException], str] | None
try:
    from front.discord.lifecycle.factcheck_json_salvage import (
        is_salvage_enabled as _imported_factcheck_salvage_enabled,
        salvage_checkability as _imported_salvage_checkability,
        salvage_checkability_from_error as _imported_salvage_checkability_from_error,
        salvage_search_query_from_error as _imported_salvage_search_query_from_error,
    )
    _factcheck_salvage_enabled = _imported_factcheck_salvage_enabled
    _salvage_checkability = _imported_salvage_checkability
    _salvage_checkability_from_error = _imported_salvage_checkability_from_error
    _salvage_search_query_from_error = _imported_salvage_search_query_from_error
except Exception:  # サルベージ不能時は従来動作（fail-open）
    _factcheck_salvage_enabled = None
    _salvage_checkability = None
    _salvage_checkability_from_error = None
    _salvage_search_query_from_error = None

_is_research_fallback_enabled: Callable[[], bool] | None
_is_research_timeout_error: Callable[[Any], bool] | None
try:
    from front.discord.lifecycle.research_fallback import (
        is_research_fallback_enabled as _imported_is_research_fallback_enabled,
        is_research_timeout_error as _imported_is_research_timeout_error,
    )
    _is_research_fallback_enabled = _imported_is_research_fallback_enabled
    _is_research_timeout_error = _imported_is_research_timeout_error
except Exception:  # タイムアウト再試行未利用時は従来動作（fail-open）
    _is_research_fallback_enabled = None
    _is_research_timeout_error = None

if TYPE_CHECKING:
    import discord
    from ollama_bot.ollama_chat_.ollama_chat_types import OllamaChatProtocol

    class _InvestigatePartsBase(OllamaChatProtocol):
        """分割された各調査 Mixin 間で参照し合うメソッドの静的型宣言。"""

        async def _resolve_investigate_context_lines(
            self,
            message: discord.Message,
            target_text: str,
            cid: int | None,
        ) -> list[str]: ...
        def _search_results_error_text(self, search_results: str) -> str | None: ...
        def _requester_label_from_user_like(self, user_obj: object) -> str: ...
        def _is_umigame_active_in_channel(self, channel_id_value: int | None) -> bool: ...
        def _schedule_investigate_emotion_update(self, message: discord.Message) -> None: ...
        def _fallback_extract_keywords(
            self,
            target_text: str,
            *,
            context_lines: list[str] | None = None,
            user_instruction: str = "",
        ) -> str: ...
        async def _classify_fact_check_checkability(
            self,
            target_text: str,
            fact_context: Any,
            *,
            context_lines: list[str] | None = None,
        ) -> dict[str, Any] | None: ...
        async def _dispatch_what_is_this_research(
            self,
            search_query: str,
            target_text: str,
        ) -> dict[str, Any]: ...
else:
    _InvestigatePartsBase = object
