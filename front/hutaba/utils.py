"""
img.2chan.net (ふたば☆ちゃんねる) 関連の共通ユーティリティ。
"""
from __future__ import annotations

import contextlib
import re
from typing import Any

__all__ = [
    "_HUTABA_THREAD_URL_PATTERN",
    "_IMG_THREAD_URL_PATTERN",
    "_IMG_THREAD_URL_RE",
    "normalize_img_thread_url",
    "normalize_hutaba_board_server",
    "extract_hutaba_board_server",
    "default_browser_headers",
    "find_img_thread_quoted_posts",
]

_HUTABA_THREAD_URL_PATTERN = re.compile(
    r"(?:https?://)?(?P<server>img|may)\.2chan\.net/b/res/(?P<thread_no>\d+)\.htm", re.IGNORECASE
)
_IMG_THREAD_URL_PATTERN = _HUTABA_THREAD_URL_PATTERN
_IMG_THREAD_URL_RE = _HUTABA_THREAD_URL_PATTERN


def normalize_img_thread_url(url: str | None) -> str:
    """スレッドURLから正規化された https://{img|may}.2chan.net/b/res/{thread_no}.htm を返す。"""
    match = _HUTABA_THREAD_URL_PATTERN.search(str(url or "").strip())
    if not match:
        return ""
    server = match.group("server").lower()
    thread_no = match.group("thread_no")
    return f"https://{server}.2chan.net/b/res/{thread_no}.htm"


def normalize_hutaba_board_server(server: object = "img") -> str:
    """ふたばのサーバー指定（'img' または 'may'）を正規化する。"""
    raw = str(server or "").strip().lower()
    if raw in ("may", "may.2chan.net") or "may.2chan.net" in raw:
        return "may"
    return "img"


def extract_hutaba_board_server(url: object) -> str:
    """スレッドURL等からサーバー名（'img' または 'may'）を抽出する。"""
    raw = str(url or "").strip().lower()
    match = _IMG_THREAD_URL_RE.search(raw)
    if match:
        return str(match.group("server") or "img").lower()
    if "may.2chan.net" in raw or raw == "may":
        return "may"
    return "img"


def default_browser_headers(*, referer: str = "https://img.2chan.net/b/futaba.htm") -> dict[str, str]:
    """ブラウザを模倣した共通HTTPヘッダーを返す。"""
    return {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Referer": referer,
    }


def _normalize_img_post_no(value: object) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    match = re.search(r"No\.(\d+)", text, flags=re.IGNORECASE)
    if match:
        return match.group(1)
    match = re.search(r"(?<!\d)(\d{6,})(?!\d)", text)
    return match.group(1) if match else ""


def _normalize_img_reply_no(value: object) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value if value > 0 else 0
    text = str(value or "").strip()
    if not text:
        return 0
    match = re.search(r">>\s*(\d+)", text)
    if not match:
        match = re.search(r"(?<!\d)(\d{1,4})(?!\d)", text)
    if not match:
        return 0
    with contextlib.suppress(Exception):
        reply_no = int(match.group(1))
        if reply_no > 0:
            return reply_no
    return 0


def _find_img_thread_post(
    thread: dict[str, Any],
    *,
    post_no: str = "",
    reply_no: int = 0,
) -> dict[str, Any] | None:
    normalized_post_no = _normalize_img_post_no(post_no)
    op_post_no = _normalize_img_post_no(thread.get("op_post_no"))
    if normalized_post_no and op_post_no and normalized_post_no == op_post_no:
        return {
            "post_no": op_post_no,
            "number": 0,
            "text": str(thread.get("op_text") or "").strip(),
            "is_op": True,
        }

    for reply in list(thread.get("replies") or []):
        if normalized_post_no and _normalize_img_post_no(reply.get("post_no")) == normalized_post_no:
            return {
                "post_no": normalized_post_no,
                "number": int(reply.get("number") or 0),
                "text": str(reply.get("text") or "").strip(),
                "is_op": False,
            }
        if reply_no and int(reply.get("number") or 0) == reply_no:
            return {
                "post_no": _normalize_img_post_no(reply.get("post_no")),
                "number": reply_no,
                "text": str(reply.get("text") or "").strip(),
                "is_op": False,
            }
    return None


def _extract_img_quote_lines(text: object) -> list[str]:
    return [item[1] for item in _extract_img_quote_line_items(text)]


def _format_img_thread_post_header(post: dict[str, Any]) -> str:
    header = "OP" if bool(post.get("is_op")) else "(番号不明)"
    number = int(post.get("number") or 0)
    if number > 0:
        header = f">>{number}"
    post_no = _normalize_img_post_no(post.get("post_no"))
    if post_no:
        header += f" No.{post_no}"
    return header


def _iter_img_thread_posts(thread: dict[str, Any]) -> list[dict[str, Any]]:
    posts: list[dict[str, Any]] = []
    op_post_no = _normalize_img_post_no(thread.get("op_post_no"))
    op_text = str(thread.get("op_text") or "").strip()
    if op_post_no or op_text:
        posts.append({
            "post_no": op_post_no,
            "number": 0,
            "text": op_text,
            "is_op": True,
        })
    for reply in list(thread.get("replies") or []):
        posts.append({
            "post_no": _normalize_img_post_no(reply.get("post_no")),
            "number": int(reply.get("number") or 0),
            "text": str(reply.get("text") or "").strip(),
            "is_op": False,
        })
    return posts


def _normalize_img_compare_line(text: object) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip()).strip()


def _extract_img_quote_line_items(text: object) -> list[tuple[int, str]]:
    items: list[tuple[int, str]] = []
    for raw_line in str(text or "").replace("\r\n", "\n").replace("\r", "\n").splitlines():
        line = re.sub(r"^[＞>]+", lambda m: ">" * len(m.group(0)), str(raw_line or "").strip())
        if not line.startswith(">"):
            continue
        match = re.match(r"^(>+)", line)
        depth = len(match.group(1)) if match else 1
        normalized = _normalize_img_compare_line(line.lstrip(">").strip())
        if normalized:
            items.append((depth, normalized))
    return items


def _extract_img_post_body_lines(text: object) -> list[str]:
    raw_lines = [
        re.sub(r"^[＞>]+", lambda m: ">" * len(m.group(0)), str(raw_line or "").strip())
        for raw_line in str(text or "").replace("\r\n", "\n").replace("\r", "\n").splitlines()
    ]
    normalized_body = [_normalize_img_compare_line(line) for line in raw_lines if line and not line.startswith(">")]
    normalized_body = [line for line in normalized_body if line]
    if normalized_body:
        return normalized_body
    return [line for line in (_normalize_img_compare_line(line) for line in raw_lines if line) if line]


def _dedupe_img_lines(lines: list[str]) -> list[str]:
    deduped: list[str] = []
    seen: set[str] = set()
    for line in list(lines or []):
        normalized = _normalize_img_compare_line(line)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        deduped.append(normalized)
    return deduped


def _find_img_thread_post_cutoff_index(posts: list[dict[str, Any]], reply: dict[str, Any]) -> int:
    target_post_no = _normalize_img_post_no(reply.get("post_no"))
    target_number = int(reply.get("number") or 0)
    for index, post in enumerate(posts):
        post_post_no = _normalize_img_post_no(post.get("post_no"))
        post_number = int(post.get("number") or 0)
        if target_post_no and post_post_no and post_post_no == target_post_no:
            return index
        if target_number > 0 and post_number == target_number:
            return index
    return len(posts)


def find_img_thread_quoted_posts(
    thread: dict[str, Any],
    reply: dict[str, Any],
    *,
    max_targets: int = 2,
) -> list[dict[str, Any]]:
    """レス本文の > 行から、直接引用している元レス候補を新しい順に返す。"""
    if max_targets <= 0:
        return []

    quote_line_items = _extract_img_quote_line_items(reply.get("text") or "")
    if not quote_line_items:
        return []
    quote_depths: dict[str, int] = {}
    for depth, line in quote_line_items:
        normalized = _normalize_img_compare_line(line)
        if not normalized:
            continue
        previous_depth = quote_depths.get(normalized)
        if previous_depth is None or depth < previous_depth:
            quote_depths[normalized] = depth
    quote_lines = set(quote_depths.keys())

    posts = _iter_img_thread_posts(thread)
    cutoff_index = _find_img_thread_post_cutoff_index(posts, reply)
    candidates: list[dict[str, Any]] = []
    for index, post in enumerate(posts[:cutoff_index]):
        body_lines = _dedupe_img_lines(_extract_img_post_body_lines(post.get("text") or ""))
        matched_lines: list[str] = []
        matched_depths: list[int] = []
        for line in body_lines:
            if len(line) < 2:
                continue
            if line in quote_depths:
                matched_lines.append(line)
                matched_depths.append(int(quote_depths[line]))
                continue
            partial_depths = [
                depth
                for q_line, depth in quote_depths.items()
                if len(q_line) >= 4 and (q_line in line or (len(line) >= 4 and line in q_line))
            ]
            if partial_depths:
                matched_lines.append(line)
                matched_depths.append(min(partial_depths))
        if not matched_lines:
            continue
        matched_chars = sum(len(line) for line in matched_lines)
        match_ratio = matched_chars / max(sum(len(line) for line in body_lines), 1)
        nearest_quote_depth = min(matched_depths) if matched_depths else 99
        candidates.append({
            "post_no": _normalize_img_post_no(post.get("post_no")),
            "number": int(post.get("number") or 0),
            "text": str(post.get("text") or "").strip(),
            "is_op": bool(post.get("is_op")),
            "matched_lines": matched_lines,
            "match_ratio": match_ratio,
            "match_chars": matched_chars,
            "nearest_quote_depth": nearest_quote_depth,
            "_sort_index": index,
        })

    candidates.sort(
        key=lambda item: (
            int(item.get("nearest_quote_depth") or 99),
            -int(item.get("_sort_index") or 0),
            -len(list(item.get("matched_lines") or [])),
            -int(item.get("match_chars") or 0),
            float(item.get("match_ratio") or 0.0),
        ),
    )

    results: list[dict[str, Any]] = []
    seen_post_numbers: set[str] = set()
    for candidate in candidates:
        post_no = _normalize_img_post_no(candidate.get("post_no"))
        if post_no and post_no in seen_post_numbers:
            continue
        if post_no:
            seen_post_numbers.add(post_no)
        candidate.pop("_sort_index", None)
        results.append(candidate)
        if len(results) >= max_targets:
            break
    return results
