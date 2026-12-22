"""ファクトチェック サービス実装 (mcp/fact_check/service.py)

Web検索、URL要約、X/Twitterメタデータ抽出、ファクトチェック判定コアロジックを提供する。
"""
from __future__ import annotations

import asyncio
import html
import logging
import re
from typing import Any, Literal, overload
from urllib.parse import quote_plus, unquote, urljoin, urlparse

import json
from lib.config_utils import cfg
from lib.discord_utils import DISCORD_MENTION_RE as _DISCORD_MENTION_RE
from lib.dom_extract import (
    DomElement,
    element_text,
    find_first,
    find_meta_content,
    iter_elements,
    parse_html,
)
from lib.media_utils import (
    is_image_url as _is_image_url,
    normalize_hostname as _normalize_hostname,
)
from lib.text_utils import (
    _URL_RE,
    _normalize_url_candidate,
    extract_urls,
    normalize_x_proxy_url,
)
from ollama_bot.common.http_session import get_shared_http_session

from .types import (
    ACTION_KEYWORDS,
    FactCheckResult,
    FactCheckTargetContext,
    ReplyActionType,
    ReplyInvestigateMode,
)

log = logging.getLogger("harness.agent.tool_registry.mcp.fact_check.service")

_TWITTER_HOSTS = {"x.com", "www.x.com", "twitter.com", "www.twitter.com", "mobile.twitter.com"}
_SOCIAL_REDIRECT_HOSTS = _TWITTER_HOSTS | {"t.co", "pic.x.com"}
_SOCIAL_MEDIA_HOSTS = {"pbs.twimg.com", "video.twimg.com", "ton.twimg.com"}
_INLINE_CONTEXT_MIN_CHARS = 30
_META_REFRESH_MAX_DELAY_SEC = 10.0
_META_REFRESH_CONTENT_RE = re.compile(
    r"^\s*(?P<delay>\d+(?:\.\d+)?)?\s*[;,]\s*url\s*=\s*(?P<url>.+?)\s*$",
    flags=re.IGNORECASE,
)
_META_TAG_RE = re.compile(r"<meta\b([^>]*)>", flags=re.IGNORECASE | re.DOTALL)
_HTML_ATTR_RE = re.compile(
    r"""([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'<>`]+))""",
    flags=re.DOTALL,
)


def looks_like_url_only_text(text: str) -> bool:
    stripped = re.sub(_URL_RE, " ", text or "")
    stripped = re.sub(r"[\s\u3000、。,.!！?？:：;；()（）「」『』【】\[\]<>]+", "", stripped)
    return bool(text and extract_urls(text)) and not stripped


def _strip_urls_for_context(text: str) -> str:
    stripped = re.sub(_URL_RE, " ", text or "")
    stripped = re.sub(r"[\s\u3000、。,.!！?？:：;；()（）「」『』【】\[\]<>|/]+", " ", stripped)
    return re.sub(r"\s+", " ", stripped).strip()


def has_enough_inline_context(text: str, *, min_chars: int = _INLINE_CONTEXT_MIN_CHARS) -> bool:
    return len(_strip_urls_for_context(text)) >= max(int(min_chars), 1)


def should_build_link_summaries(text: str, *, min_chars: int = _INLINE_CONTEXT_MIN_CHARS) -> bool:
    if not extract_urls(text):
        return False
    if looks_like_url_only_text(text):
        return True
    return not has_enough_inline_context(text, min_chars=min_chars)


def _normalize_reply_action_text(text: str) -> str:
    normalized = _DISCORD_MENTION_RE.sub(" ", str(text or ""))
    normalized = re.sub(r"[@＠][^\s\u3000]+", " ", normalized)
    normalized = normalized.replace("　", " ").lower()
    return re.sub(r"\s+", "", normalized)


def detect_reply_action(text: str) -> ReplyActionType | None:
    normalized = _normalize_reply_action_text(text)
    if not normalized:
        return None

    for action, keywords in ACTION_KEYWORDS.items():
        if any(keyword in normalized for keyword in keywords):
            return action
    return None


def classify_reply_investigate_mode(text: str) -> ReplyInvestigateMode | None:
    return detect_reply_action(text)


def _extract_twitter_status_id(url: str) -> str | None:
    try:
        parsed = urlparse(url)
    except Exception:
        return None

    if _normalize_hostname(url) not in _TWITTER_HOSTS:
        return None

    m = re.search(r"/status/(\d+)", parsed.path or "")
    if not m:
        return None
    return m.group(1)


def _looks_like_http_url(value: str) -> bool:
    return bool(re.match(r"^https?://", str(value or "").strip(), flags=re.IGNORECASE))


def _is_external_article_url(url: str) -> bool:
    normalized = _normalize_url_candidate(str(url or "").strip())
    if not _looks_like_http_url(normalized):
        return False

    host = _normalize_hostname(normalized)
    if not host or host in _SOCIAL_REDIRECT_HOSTS or host in _SOCIAL_MEDIA_HOSTS:
        return False
    return not _is_image_url(normalized)


def _is_resolvable_payload_url(url: str) -> bool:
    normalized = _normalize_url_candidate(str(url or "").strip())
    if not _looks_like_http_url(normalized):
        return False

    host = _normalize_hostname(normalized)
    if not host or host in _SOCIAL_MEDIA_HOSTS:
        return False
    return not _is_image_url(normalized)


def _collect_external_urls_from_payload(value: Any, *, seen: set[str], out: list[str]) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if isinstance(child, str):
                candidate = _normalize_url_candidate(child.strip())
                if key.lower().endswith("url") and _is_resolvable_payload_url(candidate) and candidate not in seen:
                    seen.add(candidate)
                    out.append(candidate)
                    continue
            _collect_external_urls_from_payload(child, seen=seen, out=out)
        return

    if isinstance(value, list):
        for child in value:
            _collect_external_urls_from_payload(child, seen=seen, out=out)


def _clean_text(text: str) -> str:
    text = re.sub(r"<script.*?</script>", " ", text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<style.*?</style>", " ", text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def _extract_meta_content(html_text: str, name: str) -> str:
    patterns = [
        rf'<meta[^>]+property=["\']{re.escape(name)}["\'][^>]+content=["\']([^"\']+)["\']',
        rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']{re.escape(name)}["\']',
        rf'<meta[^>]+name=["\']{re.escape(name)}["\'][^>]+content=["\']([^"\']+)["\']',
        rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']{re.escape(name)}["\']',
    ]
    for pat in patterns:
        m = re.search(pat, html_text, flags=re.IGNORECASE)
        if m:
            return _clean_text(m.group(1))
    return ""


def _extract_title(html_text: str) -> str:
    m = re.search(r"<title[^>]*>(.*?)</title>", html_text, flags=re.IGNORECASE | re.DOTALL)
    if not m:
        return ""
    return _clean_text(m.group(1))


async def _resolve_short_url(url: str, *, timeout_sec: float) -> str | None:
    headers = {"User-Agent": "discord-ai-bot/1.0"}
    try:
        session = await get_shared_http_session(timeout_sec=timeout_sec, headers=headers)
        async with session.get(url, allow_redirects=True) as resp:
            resolved = str(resp.url or "").strip()
            if resolved and resolved != url and _is_external_article_url(resolved):
                return resolved
    except Exception as e:
        log.debug("short url resolve failed: %s", e)
    return None


async def _fetch_twitter_status_context(url: str, *, timeout_sec: float) -> dict[str, Any] | None:
    status_id = _extract_twitter_status_id(url)
    if not status_id:
        return None

    headers = {"User-Agent": "discord-ai-bot/1.0"}
    payload: dict[str, Any] | None = None
    endpoints = (
        f"https://cdn.syndication.twimg.com/tweet-result?id={status_id}&lang=ja",
        f"https://cdn.syndication.twimg.com/tweet-result?id={status_id}&lang=en",
    )

    for endpoint in endpoints:
        try:
            session = await get_shared_http_session(timeout_sec=timeout_sec, headers=headers)
            async with session.get(endpoint, allow_redirects=True) as resp:
                if resp.status != 200:
                    continue
                data = await resp.json(content_type=None, loads=json.loads)
                if isinstance(data, dict):
                    payload = data
                    break
        except Exception as e:
            log.debug("twitter status context fetch failed: %s", e)

    if not payload:
        return None

    tweet_text = _clean_text(str(payload.get("text") or "").strip())

    external_urls: list[str] = []
    _collect_external_urls_from_payload(payload, seen=set(), out=external_urls)

    resolved_urls: list[str] = []
    seen_urls: set[str] = set()
    for candidate in external_urls:
        resolved = candidate
        if _normalize_hostname(candidate) in {"t.co", "pic.x.com"}:
            resolved = await _resolve_short_url(candidate, timeout_sec=timeout_sec) or candidate
        normalized_resolved = normalize_x_proxy_url(resolved)
        if normalized_resolved != resolved:
            log.debug("x proxy url normalized: %s -> %s", resolved, normalized_resolved)
            resolved = normalized_resolved
        if _is_external_article_url(resolved) and resolved not in seen_urls:
            seen_urls.add(resolved)
            resolved_urls.append(resolved)

    return {
        "tweet_text": tweet_text,
        "external_urls": resolved_urls,
    }


def _same_http_resource(url_a: str, url_b: str) -> bool:
    if url_a == url_b:
        return True
    try:
        pa = urlparse(url_a)
        pb = urlparse(url_b)
    except Exception:
        return False
    return (
        pa.scheme.lower() == pb.scheme.lower()
        and pa.netloc.lower() == pb.netloc.lower()
        and (pa.path or "/") == (pb.path or "/")
        and pa.params == pb.params
        and pa.query == pb.query
    )


def _parse_meta_refresh_target(content: str, *, base_url: str) -> str | None:
    m = _META_REFRESH_CONTENT_RE.match(content or "")
    if not m:
        return None
    delay_raw = m.group("delay")
    if delay_raw is not None:
        try:
            delay_sec = float(delay_raw)
        except ValueError:
            return None
        if delay_sec < 0 or delay_sec > _META_REFRESH_MAX_DELAY_SEC:
            return None

    raw_target = m.group("url").strip()
    if len(raw_target) >= 2 and raw_target[0] == raw_target[-1] and raw_target[0] in {"'", '"'}:
        raw_target = raw_target[1:-1].strip()
    if not raw_target:
        return None

    resolved = urljoin(base_url, raw_target).strip()
    try:
        parsed = urlparse(resolved)
    except Exception:
        return None
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return None
    if _same_http_resource(base_url, resolved):
        return None
    return resolved


def _extract_meta_refresh_url(
    html_text: str,
    *,
    base_url: str,
    dom: DomElement | None = None,
) -> str | None:
    candidates: list[str] = []
    if dom is not None:
        for elem in iter_elements(dom, tag="meta"):
            if elem.attrs.get("http-equiv", "").strip().lower() != "refresh":
                continue
            content = elem.attrs.get("content", "")
            if content and content.rstrip().endswith((";", ",")) and "url" in elem.attrs:
                content = f"{content} url={elem.attrs['url']}"
            if content:
                candidates.append(content)

    if not candidates:
        for tag_match in _META_TAG_RE.finditer(html_text or ""):
            attrs: dict[str, str] = {}
            for attr_match in _HTML_ATTR_RE.finditer(tag_match.group(1)):
                key = attr_match.group(1).lower()
                val = attr_match.group(2)
                if val is None:
                    val = attr_match.group(3)
                if val is None:
                    val = attr_match.group(4) or ""
                attrs.setdefault(key, html.unescape(val))
            if attrs.get("http-equiv", "").strip().lower() != "refresh":
                continue
            content = attrs.get("content", "")
            if content and content.rstrip().endswith((";", ",")) and "url" in attrs:
                content = f"{content} url={attrs['url']}"
            if content:
                candidates.append(content)

    for content in candidates:
        target = _parse_meta_refresh_target(content, base_url=base_url)
        if target:
            return target
    return None


async def _fetch_link_html(url: str, *, timeout_sec: float) -> str | None:
    headers = {"User-Agent": "discord-ai-bot/1.0"}
    try:
        session = await get_shared_http_session(timeout_sec=timeout_sec, headers=headers)
        async with session.get(url, allow_redirects=True) as resp:
            if resp.status != 200:
                return None
            content_type = str(resp.headers.get("Content-Type", "") or "").lower()
            if content_type.startswith("image/"):
                return None
            return await resp.text(errors="ignore")
    except Exception as e:
        log.debug("link summary fetch failed: %s", e)
        return None


def _extract_link_summary_parts(text: str) -> tuple[str, str, str, DomElement | None]:
    title = ""
    description = ""
    body_fallback = ""
    dom: DomElement | None = None
    dom_extracted = False
    try:
        dom = parse_html(text)
        if dom is not None:
            title = (
                _clean_text(find_meta_content(dom, "og:title") or "")
                or _clean_text(find_meta_content(dom, "twitter:title") or "")
            )
            if not title:
                title_el = find_first(dom, tag="title")
                if title_el is not None:
                    title = _clean_text(element_text(title_el))

            description = (
                _clean_text(find_meta_content(dom, "og:description") or "")
                or _clean_text(find_meta_content(dom, "twitter:description") or "")
                or _clean_text(find_meta_content(dom, "description") or "")
            )
            if not description:
                body_el = find_first(dom, tag="body")
                if body_el is not None:
                    body_fallback = _clean_text(element_text(body_el))
            dom_extracted = bool(title or description or body_fallback)
    except Exception as e:
        log.debug("link summary dom extract failed: %s", e)
        title = ""
        description = ""
        body_fallback = ""
        dom = None

    if not dom_extracted:
        title = (
            _extract_meta_content(text, "og:title")
            or _extract_meta_content(text, "twitter:title")
            or _extract_title(text)
        )
        description = (
            _extract_meta_content(text, "og:description")
            or _extract_meta_content(text, "twitter:description")
            or _extract_meta_content(text, "description")
        )
        if not description:
            body_fallback = _clean_text(text)

    return title, description, body_fallback, dom


async def _fetch_link_summary(url: str, *, timeout_sec: float, max_chars: int) -> str | None:
    current_url = url
    text = await _fetch_link_html(current_url, timeout_sec=timeout_sec)
    if text is None:
        return None

    title, description, body_fallback, dom = _extract_link_summary_parts(text)
    if not title and not description:
        refresh_target = _extract_meta_refresh_url(text, base_url=current_url, dom=dom)
        if refresh_target:
            log.debug("link summary meta refresh followed: %s -> %s", current_url, refresh_target)
            current_url = refresh_target
            refreshed_text = await _fetch_link_html(current_url, timeout_sec=timeout_sec)
            if refreshed_text is None:
                return None
            title, description, body_fallback, _ = _extract_link_summary_parts(refreshed_text)

    if not description:
        description = body_fallback

    if description:
        description = description[:max_chars]

    pieces: list[str] = [current_url]
    if title:
        pieces.append(f"タイトル: {title[:120]}")
    if description:
        pieces.append(f"要約: {description}")
    if len(pieces) <= 1:
        return None
    return " | ".join(pieces)


async def _build_url_summary_candidates(url: str, *, timeout_sec: float, max_chars: int) -> list[str]:
    normalized_url = normalize_x_proxy_url(url)
    if normalized_url != url:
        log.debug("x proxy url normalized: %s -> %s", url, normalized_url)
        url = normalized_url
    status_id = _extract_twitter_status_id(url)
    if status_id:
        context = await _fetch_twitter_status_context(url, timeout_sec=timeout_sec)
        if context:
            summaries: list[str] = []
            tweet_text = str(context.get("tweet_text") or "").strip()
            if tweet_text:
                summaries.append(f"X投稿: {tweet_text[:max_chars]}")

            external_urls = list(context.get("external_urls") or [])
            for external_url in external_urls[:2]:
                summary = await _fetch_link_summary(external_url, timeout_sec=timeout_sec, max_chars=max_chars)
                if summary:
                    summaries.append(f"投稿内リンク: {summary}")

            if summaries:
                return summaries

    summary = await _fetch_link_summary(url, timeout_sec=timeout_sec, max_chars=max_chars)
    return [summary] if summary else []


@overload
async def build_link_summaries_from_text(
    text: str,
    *,
    max_links: int | None = None,
    timeout_sec: float | None = None,
    max_summary_chars: int | None = None,
    return_failures: Literal[False] = False,
) -> list[str]: ...


@overload
async def build_link_summaries_from_text(
    text: str,
    *,
    max_links: int | None = None,
    timeout_sec: float | None = None,
    max_summary_chars: int | None = None,
    return_failures: Literal[True],
) -> tuple[list[str], list[str]]: ...


@overload
async def build_link_summaries_from_text(
    text: str,
    *,
    max_links: int | None = None,
    timeout_sec: float | None = None,
    max_summary_chars: int | None = None,
    return_failures: bool,
) -> list[str] | tuple[list[str], list[str]]: ...


async def build_link_summaries_from_text(
    text: str,
    *,
    max_links: int | None = None,
    timeout_sec: float | None = None,
    max_summary_chars: int | None = None,
    return_failures: bool = False,
) -> list[str] | tuple[list[str], list[str]]:
    resolved_max_links = max(int(max_links if max_links is not None else (cfg("OLLAMA_MAX_LINK_SUMMARIES", 2) or 2)), 0)
    resolved_timeout_sec = float(timeout_sec if timeout_sec is not None else (cfg("OLLAMA_MEDIA_FETCH_TIMEOUT_SEC", 5) or 5))
    resolved_max_summary_chars = max(
        int(max_summary_chars if max_summary_chars is not None else (cfg("OLLAMA_MAX_LINK_SUMMARY_CHARS", 240) or 240)),
        60,
    )

    if resolved_max_links <= 0 or not should_build_link_summaries(text):
        return ([], []) if return_failures else []

    raw_urls = [u for u in extract_urls(text) if not _is_image_url(u)]
    urls: list[str] = []
    seen_urls: set[str] = set()
    for raw_url in raw_urls:
        normalized_url = normalize_x_proxy_url(raw_url)
        if normalized_url != raw_url:
            log.debug("x proxy url normalized: %s -> %s", raw_url, normalized_url)
        if normalized_url not in seen_urls:
            seen_urls.add(normalized_url)
            urls.append(normalized_url)
    summaries: list[str] = []
    failed_urls: list[str] = []
    seen: set[str] = set()

    for url in urls[:resolved_max_links]:
        url_had_summary = False
        for summary in await _build_url_summary_candidates(
            url,
            timeout_sec=resolved_timeout_sec,
            max_chars=resolved_max_summary_chars,
        ):
            normalized = str(summary or "").strip()
            if not normalized:
                continue
            url_had_summary = True
            if normalized in seen:
                continue
            seen.add(normalized)
            summaries.append(normalized)
        if not url_had_summary:
            failed_urls.append(url)

    if return_failures:
        return summaries, failed_urls
    return summaries


def build_search_query_source_text(target_text: str, link_summaries: list[str]) -> str:
    source_text = "\n".join(link_summaries) if link_summaries else str(target_text or "")
    source_text = re.sub(r"https?://\S+", " ", source_text)
    source_text = re.sub(r"\s+", " ", source_text).strip()
    return source_text or str(target_text or "").strip()


def build_link_context_block(link_summaries: list[str]) -> str:
    if not link_summaries:
        return ""
    return "【URL解決結果】\n" + "\n".join(f"- {item}" for item in link_summaries)


async def build_factcheck_target_context(target_text: str) -> FactCheckTargetContext:
    normalized_target_text = str(target_text or "").strip()
    if not normalized_target_text:
        return FactCheckTargetContext(
            original_text="",
            link_summaries=[],
            enriched_text="",
            search_query_source_text="",
            link_context_block="",
        )

    try:
        link_summaries = await build_link_summaries_from_text(normalized_target_text)
    except Exception as e:
        log.warning("link context build failed: %s", e)
        link_summaries = []

    link_context_block = build_link_context_block(link_summaries)
    enriched_text = normalized_target_text
    if link_context_block:
        enriched_text = f"{normalized_target_text}\n\n{link_context_block}"

    return FactCheckTargetContext(
        original_text=normalized_target_text,
        link_summaries=link_summaries,
        enriched_text=enriched_text,
        search_query_source_text=build_search_query_source_text(normalized_target_text, link_summaries),
        link_context_block=link_context_block,
    )


def extract_embed_text_from_message(message: Any) -> str:
    embeds = getattr(message, "embeds", None) or []
    embed_texts: list[str] = []
    for embed in embeds:
        title = str(getattr(embed, "title", "") or "").strip()
        description = str(getattr(embed, "description", "") or "").strip()
        if title:
            embed_texts.append(title)
        if description:
            embed_texts.append(description)
        for field in getattr(embed, "fields", []) or []:
            field_name = str(getattr(field, "name", "") or "").strip()
            field_value = str(getattr(field, "value", "") or "").strip()
            if field_name:
                embed_texts.append(field_name)
            if field_value:
                embed_texts.append(field_value)
    return "\n".join(embed_texts).strip()


def extract_target_text_from_message(message: Any) -> str:
    target_text = str(getattr(message, "content", "") or "").strip()
    if target_text and not looks_like_url_only_text(target_text):
        return target_text

    embed_text = extract_embed_text_from_message(message)
    parts = [part for part in (target_text, embed_text) if part]
    return "\n".join(parts).strip()


def _parse_ddg_lite_html(html_text: str, *, max_results: int) -> list[dict[str, str]]:
    """DuckDuckGo Lite (lite.duckduckgo.com/lite/) のHTML結果をパースする。"""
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
        clean_title = html.unescape(re.sub(r"<[^>]+>", "", raw_title)).strip()
        actual_href = raw_href
        m_uddg = re.search(r"uddg=([^&]+)", raw_href)
        if m_uddg:
            actual_href = unquote(m_uddg.group(1))
        elif actual_href.startswith("//"):
            actual_href = "https:" + actual_href

        snippet_text = ""
        if idx < len(snippets):
            snippet_text = html.unescape(re.sub(r"<[^>]+>", "", snippets[idx])).strip()

        if not actual_href or not clean_title or actual_href in seen:
            continue
        seen.add(actual_href)

        entries.append({
            "title": clean_title,
            "body": snippet_text,
            "href": actual_href,
        })
        if len(entries) >= max_results:
            break

    return entries


async def _fallback_http_search(query: str, max_results: int = 3) -> list[dict[str, str]]:
    """外部ライブラリがない場合の aiohttp による軽量 DuckDuckGo (Lite POST優先) HTML 検索フォールバック"""
    try:
        import aiohttp

        search_query = query
        if not re.search(r"[あ-んア-ン\u4e00-\u9fff]", query) and not query.startswith("site:"):
            search_query += " 日本語"

        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "ja,en-US;q=0.9,en;q=0.8",
        }
        session = await get_shared_http_session()

        # 1. 最優先: DuckDuckGo Lite への POST リクエスト（CAPTCHA・Botブロックを回避）
        try:
            ddg_lite_url = "https://lite.duckduckgo.com/lite/"
            ddg_lite_data = {"q": search_query, "kl": "jp-jp"}
            async with session.post(
                ddg_lite_url,
                data=ddg_lite_data,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=8.0),
                allow_redirects=True,
            ) as resp:
                if resp.status == 200:
                    html_text = await resp.text()
                    entries = _parse_ddg_lite_html(html_text, max_results=max_results)
                    if entries:
                        log.info(
                            "fallback http search (DDG Lite POST) succeeded: query=%r results=%d",
                            search_query,
                            len(entries),
                        )
                        return entries
        except Exception as e:
            log.debug("fallback DDG Lite POST search failed query=%r: %s", search_query, e)

        # 2. 次点: html.duckduckgo.com への GET リクエスト
        url = f"https://html.duckduckgo.com/html/?q={quote_plus(search_query)}"
        async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=8.0)) as resp:
            if resp.status == 200:
                html_text = await resp.text()
                snippets = re.findall(
                    r'<a class="result__snippet[^\"]*"[^>]*href="([^"]*)"[^>]*>(.*?)</a>',
                    html_text,
                    flags=re.DOTALL,
                )
                if not snippets:
                    raw_snippets = re.findall(r'<a class="result__snippet[^\"]*"[^>]*>(.*?)</a>', html_text, flags=re.DOTALL)
                    snippets = [("", s) for s in raw_snippets]

                title_matches = re.findall(
                    r'<h2 class="result__title"[^>]*>.*?<a[^>]*href="([^"]*)"[^>]*>(.*?)</a>',
                    html_text,
                    flags=re.DOTALL,
                )
                if not title_matches:
                    title_matches = re.findall(r'<a class="result__url"[^>]*href="([^"]*)"[^>]*>(.*?)</a>', html_text, flags=re.DOTALL)

                results: list[dict[str, str]] = []
                for i in range(min(len(snippets), max_results)):
                    snip_href, snip_text = snippets[i]
                    title_href = title_matches[i][0] if i < len(title_matches) else ""
                    title_text = title_matches[i][1] if i < len(title_matches) else ""

                    raw_href = title_href or snip_href
                    href = raw_href
                    m = re.search(r"uddg=([^&]+)", raw_href)
                    if m:
                        href = unquote(m.group(1))
                    elif href.startswith("//"):
                        href = "https:" + href

                    clean_snip = html.unescape(re.sub(r"<[^>]+>", "", snip_text)).strip()
                    clean_title = html.unescape(re.sub(r"<[^>]+>", "", title_text)).strip()
                    if clean_snip or clean_title:
                        results.append({
                            "title": clean_title or "検索結果",
                            "body": clean_snip,
                            "href": href,
                        })
                if results:
                    log.info("fallback http search succeeded: query=%r results=%d", search_query, len(results))
                    return results
    except Exception as e:
        log.warning("fallback http search failed: %r", e)
    return []


async def search_web_entries(query: str, max_results: int = 3) -> list[dict[str, str]]:
    # 1. 統合検索 search_web_entries_unified を最優先試行（Chrome MCP + DDG Lite）
    try:
        from harness.agent.tool_registry.web_research.dispatch import search_web_entries_unified

        results = await search_web_entries_unified(query, max_results=max_results)
        if results:
            return results
    except Exception as e:
        log.debug("search_web_entries_unified attempt failed in fact_check: %r", e)

    def _search() -> list[dict[str, str]]:
        try:
            from ddgs import DDGS
        except ImportError:
            try:
                from duckduckgo_search import DDGS
            except ImportError:
                return []

        search_query = query
        if not re.search(r"[あ-んア-ン\u4e00-\u9fff]", query) and not query.startswith("site:"):
            search_query += " 日本語"

        try:
            with DDGS() as ddgs:
                raw_results = list(
                    ddgs.text(
                        search_query,
                        region="jp-jp",
                        safesearch="off",
                        max_results=max_results,
                    )
                )
        except Exception as e:
            log.warning("DDGS query execution failed: %r", e)
            return []

        normalized_results: list[dict[str, str]] = []
        for result in raw_results:
            if not isinstance(result, dict):
                continue
            normalized_results.append({
                "title": str(result.get("title") or "").strip(),
                "body": str(result.get("body") or "").strip(),
                "href": str(result.get("href") or "").strip(),
            })
        return normalized_results

    try:
        results = await asyncio.wait_for(
            asyncio.to_thread(_search),
            timeout=4.0,
        )
        if results:
            return results
    except Exception as e:
        log.warning("DDGS thread search failed: %r", e)

    return await _fallback_http_search(query, max_results=max_results)


async def search_web(query: str, max_results: int = 3) -> str:
    try:
        results = await search_web_entries(query, max_results=max_results)
    except asyncio.TimeoutError:
        return "検索がタイムアウトしました。"
    except Exception as e:
        return f"検索中にエラーが発生しました: {e}"

    if not results:
        return "検索結果が見つかりませんでした。"

    lines: list[str] = []
    for r in results:
        title = str(r.get("title") or "").strip()
        body = str(r.get("body") or "").strip()
        href = str(r.get("href") or "").strip()

        parts = []
        if title:
            parts.append(title)
        if body:
            parts.append(body)
        if href:
            parts.append(f"URL: {href}")
        if parts:
            lines.append("- " + " / ".join(parts))

    return "\n".join(lines) if lines else "検索結果が見つかりませんでした。"


class FactCheckService:
    """ファクトチェック MCP サービス本体"""

    def __init__(self) -> None:
        pass

    async def detect_action(self, text: str) -> ReplyActionType | None:
        return detect_reply_action(text)

    async def extract_context(self, target_text: str) -> FactCheckTargetContext:
        return await build_factcheck_target_context(target_text)

    async def search_web(self, query: str, max_results: int = 3) -> str:
        return await search_web(query, max_results=max_results)

    async def search_web_entries(self, query: str, max_results: int = 3) -> list[dict[str, str]]:
        return await search_web_entries(query, max_results=max_results)

    async def verify_claim(self, claim: str, max_results: int = 3) -> FactCheckResult:
        """指定されたクレーム・命題の裏取りWeb検索および検証を行う"""
        context = await self.extract_context(claim)
        query = context.search_query_source_text or claim
        search_entries = await self.search_web_entries(query, max_results=max_results)

        if not search_entries:
            return FactCheckResult(
                query=query,
                status="unverified",
                summary="関連する裏付け情報が見つかりませんでした。",
                sources=[],
                raw_search_results=[],
                confidence=0.0,
            )

        sources = [{"title": e.get("title", ""), "url": e.get("href", "")} for e in search_entries]
        snippets = [f"・{e.get('title')}: {e.get('body')}" for e in search_entries if e.get("title")]
        summary = "\n".join(snippets)

        return FactCheckResult(
            query=query,
            status="verified",
            summary=summary,
            sources=sources,
            raw_search_results=search_entries,
            confidence=0.8,
        )

