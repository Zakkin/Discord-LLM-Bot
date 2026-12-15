"""
web_research/helpers_parts/url_and_domain.py

URL・ドメイン判定、HTML/ブラウザ本文クリーンアップ、日時・キーワード補助関数群。
循環参照を防ぐため親モジュール helpers.py には依存しません。
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import re
import socket
from datetime import datetime, timezone
from urllib.parse import urlparse

from lib.text_utils import compact_whitespace as _compact_whitespace

from ..config import (
    _DEFAULT_ALLOWED_URL_SCHEMES,
    _FALLBACK_XCOM_LOGIN_WALL_MAX_CONTENT_LEN,
    _FALLBACK_XCOM_LOGIN_WALL_PHRASES,
    _FALLBACK_XCOM_STRONG_LOGIN_WALL_PHRASES,
    _NOISE_DOMAINS,
    _NOISE_DOMAIN_KEYWORD_PATTERNS,
    _TRUSTED_FACT_DOMAINS,
)

log = logging.getLogger("ollama_bot.common.web_research")

# ---------------------------------------------------------------------------
# Date/time
# ---------------------------------------------------------------------------


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


# ---------------------------------------------------------------------------
# Text utilities
# ---------------------------------------------------------------------------


def _strip_urls(text: str) -> str:
    return re.sub(r"https?://\S+", " ", str(text or ""))


def _contains_any_keyword(text: str, keywords: tuple[str, ...]) -> bool:
    lowered = str(text or "").lower()
    return any(keyword.lower() in lowered for keyword in keywords)


_NOISE_BLOCK_TAGS_RE = re.compile(
    r"<(nav|footer|header|aside|noscript|svg|form|menu|dialog|template)\b[^>]*>.*?</\1>",
    flags=re.IGNORECASE | re.DOTALL,
)
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", flags=re.DOTALL)
_SCRIPT_STYLE_RE = re.compile(
    r"<(?:script|style)\b[^>]*>.*?</(?:script|style)>",
    flags=re.IGNORECASE | re.DOTALL,
)


def _cleanup_browser_text(text: str) -> str:
    value = str(text or "")
    value = _HTML_COMMENT_RE.sub(" ", value)
    value = _SCRIPT_STYLE_RE.sub(" ", value)
    for _ in range(2):
        new_val = _NOISE_BLOCK_TAGS_RE.sub(" ", value)
        if new_val == value:
            break
        value = new_val
    value = re.sub(r"<[^>]+>", " ", value)
    return _compact_whitespace(value)


# ---------------------------------------------------------------------------
# URL safety
# ---------------------------------------------------------------------------


def _is_safe_public_browser_url(url: str) -> bool:
    try:
        parsed = urlparse(str(url or "").strip())
    except Exception:
        return False

    if parsed.scheme.lower() not in _DEFAULT_ALLOWED_URL_SCHEMES:
        return False

    hostname = str(parsed.hostname or "").strip().lower()
    if not hostname or hostname == "localhost" or hostname.endswith(".local"):
        return False

    with contextlib.suppress(ValueError):
        address = ipaddress.ip_address(hostname)
        if (
            address.is_private
            or address.is_loopback
            or address.is_link_local
            or address.is_multicast
            or address.is_reserved
            or address.is_unspecified
        ):
            return False

    return True


def _is_safe_public_ip_address(value: str) -> bool:
    try:
        address = ipaddress.ip_address(str(value or "").strip())
    except ValueError:
        return False
    return not (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    )


async def _resolve_browser_host_addresses(
    hostname: str,
    port: int | None = None,
) -> list[str]:
    normalized = str(hostname or "").strip()
    if not normalized:
        return []
    loop = asyncio.get_running_loop()
    resolved_port = port if port is not None else 80
    try:
        results = await loop.getaddrinfo(
            normalized,
            resolved_port,
            family=socket.AF_UNSPEC,
            type=socket.SOCK_STREAM,
        )
    except socket.gaierror as gai_err:
        log.debug(
            "getaddrinfo AF_UNSPEC failed for host=%s port=%s, retrying with AF_INET: %r",
            normalized,
            resolved_port,
            gai_err,
        )
        try:
            results = await loop.getaddrinfo(
                normalized,
                resolved_port,
                family=socket.AF_INET,
                type=socket.SOCK_STREAM,
            )
        except Exception as retry_err:
            log.warning(
                "getaddrinfo AF_INET retry also failed for host=%s port=%s: %r",
                normalized,
                resolved_port,
                retry_err,
            )
            raise retry_err from gai_err
    except Exception as e:
        log.warning(
            "getaddrinfo unexpected failure for host=%s port=%s: %r",
            normalized,
            resolved_port,
            e,
        )
        raise

    addresses: list[str] = []
    for item in results:
        sockaddr = item[4] if len(item) >= 5 else None
        if not isinstance(sockaddr, tuple) or not sockaddr:
            continue
        address = str(sockaddr[0] or "").strip()
        if address and address not in addresses:
            addresses.append(address)
    return addresses


# ---------------------------------------------------------------------------
# Domain reliability & Noise filtering
# ---------------------------------------------------------------------------


def is_noise_domain(url: str) -> bool:
    """一般掲示板・知恵袋・成人向け漫画/アップローダー等のノイズドメインか判定する。"""
    if not url:
        return False
    try:
        parsed = urlparse(str(url or "").strip())
        hostname = (parsed.hostname or "").lower()
    except Exception:
        hostname = str(url or "").lower()
    if not hostname:
        return False
    for noise in _NOISE_DOMAINS:
        if hostname == noise or hostname.endswith("." + noise):
            return True
    for kw in _NOISE_DOMAIN_KEYWORD_PATTERNS:
        if kw in hostname:
            return True
    return False


def is_trusted_fact_domain(url: str) -> bool:
    """信頼できる百科事典・辞書・公的機関・大手ニュースサイトのドメインか判定する。"""
    if not url:
        return False
    try:
        parsed = urlparse(str(url or "").strip())
        hostname = (parsed.hostname or "").lower()
    except Exception:
        hostname = str(url or "").lower()
    if not hostname:
        return False
    if hostname.endswith(".go.jp") or hostname.endswith(".ac.jp") or hostname.endswith(".ed.jp"):
        return True
    for trusted in _TRUSTED_FACT_DOMAINS:
        if hostname == trusted or hostname.endswith("." + trusted):
            return True
    return False


_is_noise_domain = is_noise_domain
_is_trusted_fact_domain = is_trusted_fact_domain


# ---------------------------------------------------------------------------
# Login wall detection
# ---------------------------------------------------------------------------


def _is_login_wall_or_error_page_fallback(content_text: str) -> bool:
    stripped = str(content_text or "").strip()
    if not stripped:
        return True
    lowered = stripped.lower()
    if any(phrase in lowered for phrase in _FALLBACK_XCOM_STRONG_LOGIN_WALL_PHRASES):
        return True
    if len(stripped) <= _FALLBACK_XCOM_LOGIN_WALL_MAX_CONTENT_LEN:
        return any(phrase in lowered for phrase in _FALLBACK_XCOM_LOGIN_WALL_PHRASES)
    return False
