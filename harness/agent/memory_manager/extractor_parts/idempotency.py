"""
[AI Agent Summary]
長期記憶抽出の冪等化マーカー・保存時完全一致重複チェック・入れ子 memories 正規化ヘルパー（§211）。
"""
from __future__ import annotations

import hashlib
import inspect
import re
from typing import Any

from harness.agent.memory_manager.extractor_parts import EXTRACTOR_LOG as log

_MAX_MEMORY_TYPE_LEN = 64
_MAX_MEMORY_CONTENT_LEN = 300

def _build_extraction_utterance_key(
    *,
    guild_id: int | None,
    channel_id: int | None,
    user_id: int | None,
    user_text: str,
    source_message_id: int | str | None = None,
) -> str:
    """発言を一意に識別する抽出冪等化キーを生成する（§211）。

    source_message_id が渡された場合はチャンネル＋メッセージIDベースのキーを使い、
    未指定の場合は既存入力（guild_id, channel_id, user_id, 正規化済み user_text）の
    SHA-256 ハッシュキーを生成する。
    """
    guild_part = "-" if guild_id is None else str(guild_id)
    channel_part = "-" if channel_id is None else str(channel_id)
    if source_message_id is not None:
        msg_part = str(source_message_id).strip()
        if msg_part:
            return f"msg:{guild_part}:{channel_part}:{msg_part}"

    norm_text = re.sub(r"\s+", " ", str(user_text or "").strip())
    if not norm_text:
        return ""
    user_part = "-" if user_id is None else str(user_id)
    raw = f"{guild_part}\x00{channel_part}\x00{user_part}\x00{norm_text}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return f"txt:{digest}"


def _safe_marker_log_key(utterance_key: str) -> str:
    """ログ出力用に生ID露出を避けた短縮識別子を返す。"""
    key = str(utterance_key or "").strip()
    if not key:
        return ""
    if key.startswith("txt:"):
        return key[:20]
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    return f"msg_hash:{digest}"


async def _check_extraction_marker(
    store: Any,
    *,
    persona: str,
    utterance_key: str,
) -> bool:
    """発言キーの抽出済みマーカーが永続ストアに存在するかを安全に確認する（fail-open）。"""
    if store is None or not utterance_key:
        return False
    check_fn = getattr(store, "has_memory_extraction_marker", None)
    if not callable(check_fn):
        return False
    try:
        res = check_fn(persona=persona, utterance_key=utterance_key)
        if inspect.isawaitable(res):
            res = await res
        return res is True
    except Exception as exc:
        log.warning("extract_and_store_memory: marker check failed (fail-open): %r", exc)
        return False


async def _record_extraction_marker(
    store: Any,
    *,
    persona: str,
    utterance_key: str,
    guild_id: int | None,
    channel_id: int | None,
    user_id: int | None,
    stored_count: int,
) -> None:
    """正常完了した発言キーの抽出済みマーカーを永続ストアへ記録する（fail-open）。"""
    if store is None or not utterance_key:
        return
    mark_fn = getattr(store, "mark_memory_extraction_done", None)
    if not callable(mark_fn):
        return
    try:
        res = mark_fn(
            persona=persona,
            utterance_key=utterance_key,
            guild_id=guild_id,
            channel_id=channel_id,
            user_id=user_id,
            stored_count=stored_count,
        )
        if inspect.isawaitable(res):
            await res
    except Exception as exc:
        log.warning("extract_and_store_memory: marker record failed (fail-open): %r", exc)


def _exact_memory_dedupe_key(memory_type: str, content: str) -> tuple[str, str]:
    """保存時の完全一致重複判定キー (memory_type, content) を生成する（DB 保存長に揃える）。"""
    return (
        str(memory_type or "").strip()[:_MAX_MEMORY_TYPE_LEN],
        str(content or "").strip()[:_MAX_MEMORY_CONTENT_LEN],
    )


async def _has_exact_existing_memory(
    store: Any,
    *,
    persona: str,
    guild_id: int | None,
    user_id: int | None,
    memory_type: str,
    content: str,
) -> bool:
    """同一ユーザー・同一 memory_type・完全一致 content の既存記憶が DB にあるか確認する（fail-open）。"""
    if store is None:
        return False
    check_fn = getattr(store, "has_exact_memory", None)
    if not callable(check_fn):
        return False
    try:
        res = check_fn(
            persona=persona,
            guild_id=guild_id,
            user_id=user_id,
            memory_type=memory_type,
            content=content,
        )
        if inspect.isawaitable(res):
            res = await res
        return res is True
    except Exception as exc:
        log.warning("extract_and_store_memory: exact-memory check failed (fail-open): %r", exc)
        return False


def _normalize_extraction_response(result: dict[str, Any]) -> dict[str, Any]:
    """抽出応答のトップレベル memories が欠落または空の場合に限り、
    training_candidate.memories をトップレベル候補として採用する正規化を行う（§211）。

    トップレベルに非空の memories がある場合はトップレベルを優先し、入れ子側は無視する。
    """
    top_memories = result.get("memories")
    if isinstance(top_memories, list) and len(top_memories) > 0:
        return result

    tc = result.get("training_candidate")
    if not isinstance(tc, dict):
        return result

    nested_memories = tc.get("memories")
    if isinstance(nested_memories, list) and len(nested_memories) > 0:
        result["memories"] = list(nested_memories)
        log.info(
            "extract_and_store_memory: normalized nested training_candidate.memories count=%d",
            len(nested_memories),
        )
    return result
