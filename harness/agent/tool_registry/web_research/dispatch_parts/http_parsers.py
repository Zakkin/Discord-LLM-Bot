"""
web_research/dispatch_parts/http_parsers.py

HTTP 直接検索フォールバック向けの HTML パーサ・チャレンジ判定・Bing リダイレクト復元補助。
循環参照を防ぐため親モジュール dispatch.py には依存しません。
"""

from __future__ import annotations

import base64
from html import unescape
from html.parser import HTMLParser
import re
from urllib.parse import parse_qs, urlparse

from ..helpers import _compact_whitespace


def _parse_ddg_lite_html(html_text: str, *, max_results: int) -> list[dict[str, str]]:
    """DuckDuckGo Lite (lite.duckduckgo.com/lite/) のHTML結果をパースする。"""
    import html as html_lib
    from urllib.parse import unquote

    link_pattern = re.compile(
        r"<a\b[^>]*?href=[\"']([^\"']*)[\"'][^>]*?class=[\"']result-link[\"'][^>]*>(.*?)</a>|"
        r"<a\b[^>]*?class=[\"']result-link[\"'][^>]*?href=[\"']([^\"']*)[\"'][^>]*>(.*?)</a>",
        flags=re.DOTALL | re.IGNORECASE,
    )
    snippet_pattern = re.compile(
        r"<td\b[^>]*?class=[\"']result-snippet[\"'][^>]*>(.*?)</td>",
        flags=re.DOTALL | re.IGNORECASE,
    )

    links: list[tuple[str, str]] = []
    for m in link_pattern.finditer(html_text):
        if m.group(1) is not None:
            href, raw_title = m.group(1), m.group(2)
        else:
            href, raw_title = m.group(3), m.group(4)
        links.append((href, raw_title))

    snippets = snippet_pattern.findall(html_text)

    entries: list[dict[str, str]] = []
    seen: set[str] = set()

    for idx, (raw_href, raw_title) in enumerate(links):
        clean_title = html_lib.unescape(re.sub(r"<[^>]+>", "", raw_title)).strip()
        actual_href = raw_href
        m_uddg = re.search(r"uddg=([^&]+)", raw_href)
        if m_uddg:
            actual_href = unquote(m_uddg.group(1))
        elif actual_href.startswith("//"):
            actual_href = "https:" + actual_href

        snippet_text = ""
        if idx < len(snippets):
            snippet_text = html_lib.unescape(re.sub(r"<[^>]+>", "", snippets[idx])).strip()

        if not actual_href or not clean_title or actual_href in seen:
            continue
        seen.add(actual_href)

        entries.append({
            "title": clean_title,
            "body": snippet_text,
            "href": actual_href,
            "source_backend": "http_fallback",
        })
        if len(entries) >= max_results:
            break

    return entries


def _is_ddg_challenge_html(html_text: str) -> bool:
    """DuckDuckGo が返した HTML が Bot 判定チャレンジ画面かどうかを判定する。"""
    text = str(html_text or "")
    if not text:
        return False
    lowered = text.lower()
    explicit_markers = (
        "bots use duckduckgo too",
        "confirm this search was made by a human",
        "anomaly-modal",
        "challenge-form",
        "cc=botnet",
        "anomaly.js",
    )
    if any(marker in lowered for marker in explicit_markers):
        return True
    if re.search(
        r"<form\b[^>]*(?:anomaly|challenge)|(?:id|class|name|action|src)=[\"'][^\"']*anomaly[^\"']*[\"']",
        lowered,
    ):
        return True
    has_result_markers = any(
        marker in lowered
        for marker in (
            "result__a",
            "result-link",
            "result__snippet",
            "result-snippet",
            "web-result",
        )
    )
    return (not has_result_markers) and ("anomaly" in lowered)


def _decode_bing_redirect_url(raw_href: str) -> str:
    """Bing リダイレクト URL (bing.com/ck/a?u=a1<base64>) から実 URL を復元する。"""
    href = unescape(str(raw_href or "").strip())
    if not href:
        return ""
    parsed = urlparse(href)
    hostname = (parsed.hostname or "").lower()
    is_bing_ck = (
        (hostname == "bing.com" or hostname.endswith(".bing.com") or (not hostname and href.startswith("/ck/a")))
        and parsed.path.rstrip("/") == "/ck/a"
    )
    if not is_bing_ck:
        return href
    for raw_u in parse_qs(parsed.query).get("u") or []:
        u_val = str(raw_u or "").strip()
        if not u_val.startswith("a1") or len(u_val) <= 2:
            continue
        payload = u_val[2:].replace("+", "-").replace("/", "_").rstrip("=")
        padded = payload + ("=" * (-len(payload) % 4))
        try:
            decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8").strip()
        except Exception:
            continue
        if decoded.startswith(("http://", "https://")):
            return decoded
    return href


class _BingSearchHTMLParser(HTMLParser):
    """Bing 検索結果 HTML (li.b_algo) からタイトル・URL・スニペットを抽出する。"""

    _VOID_TAGS = frozenset({
        "area", "base", "br", "col", "embed", "hr", "img",
        "input", "link", "meta", "param", "source", "track", "wbr",
    })

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.entries: list[dict[str, str]] = []
        self._in_algo = False
        self._li_depth = self._h2_depth = self._h2_a_depth = 0
        self._caption_depth = self._caption_p_depth = self._ignored_depth = 0
        self._in_h2_a = self._found_link = False
        self._in_caption = self._in_caption_p = self._found_snippet = False
        self._caption_tag = self._current_href = ""
        self._title_parts: list[str] = []
        self._snippet_parts: list[str] = []

    def _finalize_block(self) -> None:
        if not self._in_algo:
            return
        title = _compact_whitespace("".join(self._title_parts))
        href = _decode_bing_redirect_url(self._current_href)
        snippet = _compact_whitespace("".join(self._snippet_parts))
        if title and href:
            self.entries.append({"title": title, "body": snippet, "href": href, "source_backend": "http_fallback"})
        self._in_algo = False
        self._li_depth = self._h2_depth = self._h2_a_depth = 0
        self._caption_depth = self._caption_p_depth = self._ignored_depth = 0
        self._in_h2_a = self._found_link = False
        self._in_caption = self._in_caption_p = self._found_snippet = False
        self._caption_tag = self._current_href = ""
        self._title_parts, self._snippet_parts = [], []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {str(k or "").lower(): str(v or "") for k, v in attrs}
        classes = set(attr_map.get("class", "").split())
        if not self._in_algo:
            if t == "li" and "b_algo" in classes:
                self._in_algo, self._li_depth = True, 1
            return
        if t == "li":
            self._li_depth += 1
        if t in ("script", "style"):
            self._ignored_depth += 1
            return
        if self._ignored_depth > 0:
            return
        if t == "h2":
            self._h2_depth += 1
        elif t == "a" and self._h2_depth > 0 and not self._found_link and not self._in_h2_a:
            self._current_href, self._in_h2_a, self._h2_a_depth = attr_map.get("href", ""), True, 1
        elif self._in_h2_a and t not in self._VOID_TAGS:
            self._h2_a_depth += 1
        if "b_caption" in classes and not self._in_caption:
            self._in_caption, self._caption_tag, self._caption_depth = True, t, 1
        elif self._in_caption and t == self._caption_tag:
            self._caption_depth += 1
        if self._in_caption and t == "p" and not self._found_snippet and not self._in_caption_p:
            self._in_caption_p, self._caption_p_depth = True, 1
        elif self._in_caption_p and t not in self._VOID_TAGS:
            self._caption_p_depth += 1

    def handle_data(self, data: str) -> None:
        if not self._in_algo or self._ignored_depth > 0:
            return
        if self._in_h2_a:
            self._title_parts.append(data)
        elif self._in_caption_p:
            self._snippet_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if not self._in_algo:
            return
        t = tag.lower()
        if t in ("script", "style") and self._ignored_depth > 0:
            self._ignored_depth -= 1
            return
        if self._in_h2_a and t not in self._VOID_TAGS:
            self._h2_a_depth -= 1
            if self._h2_a_depth <= 0:
                self._in_h2_a, self._found_link = False, True
        if t == "h2" and self._h2_depth > 0:
            self._h2_depth -= 1
        if self._in_caption_p and t not in self._VOID_TAGS:
            self._caption_p_depth -= 1
            if self._caption_p_depth <= 0:
                self._in_caption_p = False
                if _compact_whitespace("".join(self._snippet_parts)):
                    self._found_snippet = True
                else:
                    self._snippet_parts = []
        if self._in_caption and t == self._caption_tag:
            self._caption_depth -= 1
            if self._caption_depth <= 0:
                self._in_caption = self._in_caption_p = False
                if _compact_whitespace("".join(self._snippet_parts)):
                    self._found_snippet = True
        if t == "li":
            self._li_depth -= 1
            if self._li_depth <= 0:
                self._finalize_block()

    def close(self) -> None:
        super().close()
        self._finalize_block()


def _parse_bing_html(html_text: str, *, max_results: int) -> list[dict[str, str]]:
    """Bing 検索結果 (bing.com/search) の HTML をパースする。"""
    if not html_text or max_results <= 0:
        return []
    parser = _BingSearchHTMLParser()
    try:
        parser.feed(str(html_text))
        parser.close()
    except Exception:
        pass
    entries: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in parser.entries:
        href = item["href"]
        if not href or not item["title"] or href in seen:
            continue
        seen.add(href)
        entries.append(item)
        if len(entries) >= max_results:
            break
    return entries
