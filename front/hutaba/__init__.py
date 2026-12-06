"""front.hutaba: *.2chan.net（ふたば☆ちゃんねる）操作サブプロジェクト。

- `front.hutaba.client`:        スレッド取得・HTML解析・投稿文整形・MCP/HTTP送信・カタログ取得
- `front.hutaba.monitor`:       自律投稿スケジュール・スレ監視・そうだねフィードバック学習
- `front.hutaba.thread_reader`: スレッド調査結果の整形・直接返信生成
- `front.hutaba.tools`:         カタログ上位/スレッド取得ディスパッチ・ヘルパーローダー
- `front.hutaba.utils`:         URL正規化・ブラウザヘッダー生成
- `front.hutaba.adapter`:       `HutabaAdapter`（`PlatformAdapter` 実装）
"""
from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from front.hutaba.adapter import HutabaAdapter
    from front.hutaba.client import img2chan as img2chan
    from front.hutaba.client import img2channet as img2channet
    from front.hutaba.client.img2chan import (
        caption_hutaba_thread_image,
        fetch_img_thread,
        fetch_img_top5_threads,
        format_img_thread_summary,
        format_img_top5_summary,
        is_img_thread_url,
        is_img_top_request,
        submit_img_thread_reply,
    )
    from front.hutaba.thread_reader import (
        build_img_thread_direct_reply,
        clean_img_thread_fragment,
    )
    from front.hutaba.utils import (
        _HUTABA_THREAD_URL_PATTERN,
        _IMG_THREAD_URL_PATTERN,
        default_browser_headers,
        extract_hutaba_board_server,
        normalize_hutaba_board_server,
        normalize_img_thread_url,
    )

_LAZY_EXPORTS: dict[str, tuple[str, str | None]] = {
    "HutabaAdapter": ("front.hutaba.adapter", "HutabaAdapter"),
    "img2chan": ("front.hutaba.client.img2chan", None),
    "img2channet": ("front.hutaba.client.img2channet", None),
    "caption_hutaba_thread_image": ("front.hutaba.client.img2chan", "caption_hutaba_thread_image"),
    "fetch_img_thread": ("front.hutaba.client.img2chan", "fetch_img_thread"),
    "fetch_img_top5_threads": ("front.hutaba.client.img2chan", "fetch_img_top5_threads"),
    "format_img_thread_summary": ("front.hutaba.client.img2chan", "format_img_thread_summary"),
    "format_img_top5_summary": ("front.hutaba.client.img2chan", "format_img_top5_summary"),
    "is_img_thread_url": ("front.hutaba.client.img2chan", "is_img_thread_url"),
    "is_img_top_request": ("front.hutaba.client.img2chan", "is_img_top_request"),
    "submit_img_thread_reply": ("front.hutaba.client.img2chan", "submit_img_thread_reply"),
    "build_img_thread_direct_reply": ("front.hutaba.thread_reader", "build_img_thread_direct_reply"),
    "clean_img_thread_fragment": ("front.hutaba.thread_reader", "clean_img_thread_fragment"),
    "_HUTABA_THREAD_URL_PATTERN": ("front.hutaba.utils", "_HUTABA_THREAD_URL_PATTERN"),
    "_IMG_THREAD_URL_PATTERN": ("front.hutaba.utils", "_IMG_THREAD_URL_PATTERN"),
    "default_browser_headers": ("front.hutaba.utils", "default_browser_headers"),
    "extract_hutaba_board_server": ("front.hutaba.utils", "extract_hutaba_board_server"),
    "normalize_hutaba_board_server": ("front.hutaba.utils", "normalize_hutaba_board_server"),
    "normalize_img_thread_url": ("front.hutaba.utils", "normalize_img_thread_url"),
}

__all__ = [
    "HutabaAdapter",
    "_HUTABA_THREAD_URL_PATTERN",
    "_IMG_THREAD_URL_PATTERN",
    "build_img_thread_direct_reply",
    "caption_hutaba_thread_image",
    "clean_img_thread_fragment",
    "default_browser_headers",
    "extract_hutaba_board_server",
    "fetch_img_thread",
    "fetch_img_top5_threads",
    "format_img_thread_summary",
    "format_img_top5_summary",
    "img2chan",
    "img2channet",
    "is_img_thread_url",
    "is_img_top_request",
    "normalize_hutaba_board_server",
    "normalize_img_thread_url",
    "submit_img_thread_reply",
]


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    module = importlib.import_module(module_name)
    value = module if attr_name is None else getattr(module, attr_name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
