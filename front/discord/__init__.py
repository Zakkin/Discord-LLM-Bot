"""front.discord: Discord 入出力・イベント・返信・コマンド操作サブプロジェクト。

注意: `front/` ディレクトリ自体を `PYTHONPATH` / `sys.path` に入れないでください
（`front/discord` が `discord.py` パッケージを隠してしまいます）。
常にリポジトリルートを `PYTHONPATH` に設定してください。
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from front.discord.adapter import DiscordAdapter

__all__ = ["DiscordAdapter"]


def __getattr__(name: str) -> Any:
    if name == "DiscordAdapter":
        from front.discord.adapter import DiscordAdapter

        return DiscordAdapter
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
