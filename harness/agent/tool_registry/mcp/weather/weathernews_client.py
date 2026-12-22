"""ウェザーニュース (Weathernews: https://weathernews.jp) データ取得クライアント

公式サイト: https://weathernews.jp
最新の気象トピックス、天気概況ニュース速報、地域気象解説を取得する。
"""
from __future__ import annotations

import asyncio
from lib.dom_extract import (
    DomElement,
    element_text,
    find_all,
    parse_html,
)
import logging
import re
from typing import Any
from urllib.parse import urljoin

import aiohttp

from .types import WNITopicItem

log = logging.getLogger("harness.agent.tool_registry.mcp.weather.wni")

WNI_BASE_URL = "https://weathernews.jp"
WNI_TOPICS_URL = "https://weathernews.jp/s/topics/"

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


def _extract_anchor_title(anchor: DomElement) -> str:
    """<a> 要素からトピック見出しテキストを抽出する（子要素間も空白区切りで整形）。"""
    parts: list[str] = []
    for child in anchor.children:
        if isinstance(child, str):
            chunk = " ".join(line.strip() for line in child.splitlines() if line.strip())
        else:
            chunk = " ".join(
                line.strip()
                for line in element_text(child, br_as_newline=True).splitlines()
                if line.strip()
            )
        if chunk:
            parts.append(chunk)
    return " ".join(parts).strip()


def _extract_topics_from_html_dom(
    html: str,
    base_url: str = WNI_BASE_URL,
) -> list[WNITopicItem]:
    """lib.dom_extract による DOM 探索でトピックス一覧を抽出する。"""
    dom = parse_html(html)
    if dom is None:
        return []

    topics: list[WNITopicItem] = []
    for anchor in find_all(dom, tag="a"):
        href = anchor.attrs.get("href", "").strip()
        if not href or ("/s/topics/" not in href and "/topics/" not in href):
            continue
        full_url = urljoin(base_url, href)
        title = _extract_anchor_title(anchor)
        if not title or len(title) < 6:
            continue
        if any(t.url == full_url or t.title == title for t in topics):
            continue
        topics.append(
            WNITopicItem(
                title=title,
                summary="",
                published_at="",
                url=full_url,
            )
        )
    return topics


class WeathernewsClient:
    """ウェザーニュース (Weathernews) 連携クライアント"""

    def __init__(self, timeout_sec: float = 12.0) -> None:
        self.timeout_sec = timeout_sec

    async def _fetch_html(self, url: str) -> str | None:
        """指定URLのHTMLを安全に取得する"""
        timeout = aiohttp.ClientTimeout(total=self.timeout_sec)
        headers = {
            "User-Agent": DEFAULT_USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "ja,en-US;q=0.9,en;q=0.8",
        }
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(url, headers=headers) as resp:
                    if resp.status != 200:
                        log.warning("[tool_registry] WNI fetch failed url=%s status=%d", url, resp.status)
                        return None
                    return await resp.text()
        except Exception as e:
            log.warning("[tool_registry] WNI fetch error url=%s: %s", url, e)
            return None

    async def get_latest_topics(self, limit: int = 5) -> list[WNITopicItem]:
        """最新の気象トピックス・ニュース速報一覧を取得する"""
        log.info("[tool_registry] Fetching Weathernews topics limit=%d", limit)
        html = await self._fetch_html(WNI_TOPICS_URL)
        if not html:
            # トップページからフォールバック取得
            html = await self._fetch_html(WNI_BASE_URL)

        topics: list[WNITopicItem] = []
        if html:
            try:
                dom_extracted = _extract_topics_from_html_dom(html, WNI_BASE_URL)
                topics = dom_extracted
            except Exception as e:
                log.warning("[tool_registry] WNI HTML parse error: %s", e)

        # 正規表現による追加補完（もしDOM抽出で取れなかった場合）
        if not topics and html:
            pattern = re.compile(r'<a[^>]+href=["\'](/s/topics/\d+/[^"\']*)["\'][^>]*>(.*?)</a>', re.DOTALL)
            for match in pattern.finditer(html):
                path, raw_text = match.groups()
                clean_title = re.sub(r"<[^>]+>", "", raw_text).strip()
                if clean_title and len(clean_title) >= 6:
                    full_url = urljoin(WNI_BASE_URL, path)
                    if not any(t.url == full_url for t in topics):
                        topics.append(WNITopicItem(title=clean_title, url=full_url))

        # 取得できた記事を整形
        results = topics[: max(1, limit)]

        # 取得できなかった場合の安全なフォールバック
        if not results:
            results = [
                WNITopicItem(
                    title="全国の気象トピックス速報 (Weathernews)",
                    summary="最新の雨雲の動きや台風・低気圧情報についてはウェザーニュース公式をご参照ください。",
                    url=WNI_TOPICS_URL,
                )
            ]

        return results

    async def get_area_weather_summary(self, area: str) -> str:
        """ウェザーニュースに基づく指定地域の気象解説テキストを取得する"""
        log.info("[tool_registry] Fetching Weathernews area summary for %s", area)
        # トピックス記事から該当地域に関連するトピックを検索
        topics = await self.get_latest_topics(limit=10)
        matched = [t for t in topics if area in t.title or (t.summary and area in t.summary)]

        lines = [
            f"【ウェザーニュース (https://weathernews.jp) 気象解説】",
            f"対象地域: {area}",
        ]

        if matched:
            lines.append("■ 関連する気象トピックス:")
            for m in matched[:3]:
                lines.append(f"- {m.title} ({m.url})")
        else:
            lines.append("■ 全国の主要トピックス:")
            for t in topics[:3]:
                lines.append(f"- {t.title} ({t.url})")

        return "\n".join(lines)
