"""プロンプト注入レジストリ基盤モジュール（§230）。

1 ペイロード（system + user）を通してルールブロックの重複注入を抑止する。
ブロックに明示キーがある場合はキー、無い場合は正規化テキストのハッシュで
同一性を判定し、先に注入された側（system 優先）を残して再注入を抑止する。
外部ライブラリ・I/O・LLM 呼び出しには依存しない純粋モジュール。
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import hashlib
import logging
import re

log = logging.getLogger("harness.agent.prompt_manager.injection_registry")

_BLOCK_SEPARATOR_RE = re.compile(r"(\n{2,})")
_HEADER_BRACKET_RE = re.compile(r"^(【[^】\n]+】)")
_INLINE_WS_RE = re.compile(r"[ \t]+")
_DEFAULT_LABEL_MAX_CHARS = 48


@dataclass(frozen=True)
class InjectionEntry:
    """レジストリに記録された（または抑止された）注入ブロックのメタ情報。"""

    key: str | None
    content_hash: str
    label: str
    role: str
    source: str


def normalize_block_text(text: str) -> str:
    """重複判定用にブロック本文の改行・余分な空白を正規化する。"""
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    normalized_lines: list[str] = []
    for line in raw.split("\n"):
        cleaned = _INLINE_WS_RE.sub(" ", line.strip())
        if cleaned:
            normalized_lines.append(cleaned)
    return "\n".join(normalized_lines)


def compute_block_hash(text: str) -> str:
    """正規化済みブロック本文の決定的な SHA-256 短縮ハッシュを返す。"""
    normalized = normalize_block_text(text)
    if not normalized:
        return ""
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def extract_block_label(text: str, key: str | None = None) -> str:
    """ログ表示用のブロック識別ラベル（明示キーまたは先頭見出し）を返す。"""
    clean_key = str(key or "").strip()
    if clean_key:
        return clean_key
    for raw_line in str(text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = _HEADER_BRACKET_RE.match(line)
        if match:
            return match.group(1)
        if len(line) > _DEFAULT_LABEL_MAX_CHARS:
            return line[:_DEFAULT_LABEL_MAX_CHARS] + "..."
        return line
    return "(empty)"


def split_prompt_blocks(text: str) -> list[str]:
    """プロンプト文字列を空行（2連続以上の改行）で非空ブロック列に分割する。"""
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not raw.strip():
        return []
    blocks: list[str] = []
    for chunk in _BLOCK_SEPARATOR_RE.split(raw):
        if not chunk or _BLOCK_SEPARATOR_RE.fullmatch(chunk):
            continue
        if chunk.strip():
            blocks.append(chunk)
    return blocks


class PromptInjectionRegistry:
    """1 ペイロード（system + user）を通して重複ブロック注入を抑止するレジストリ。"""

    def __init__(self) -> None:
        self._by_key: dict[str, InjectionEntry] = {}
        self._by_hash: dict[str, InjectionEntry] = {}
        self._injected: list[InjectionEntry] = []
        self._suppressed: list[InjectionEntry] = []

    @property
    def injected_count(self) -> int:
        return len(self._injected)

    @property
    def suppressed_count(self) -> int:
        return len(self._suppressed)

    @property
    def injected_records(self) -> tuple[InjectionEntry, ...]:
        return tuple(self._injected)

    @property
    def suppressed_records(self) -> tuple[InjectionEntry, ...]:
        return tuple(self._suppressed)

    def _find_existing(
        self,
        *,
        key: str | None = None,
        content_hash: str = "",
    ) -> InjectionEntry | None:
        if key and key in self._by_key:
            return self._by_key[key]
        if content_hash and content_hash in self._by_hash:
            return self._by_hash[content_hash]
        return None

    def has(self, text: str = "", *, key: str | None = None) -> bool:
        """指定キーまたはブロック本文が既に注入済みかを返す。"""
        clean_key = str(key or "").strip() or None
        content_hash = compute_block_hash(text) if text else ""
        return self._find_existing(key=clean_key, content_hash=content_hash) is not None

    def _record_suppression(
        self,
        *,
        text: str,
        key: str | None,
        content_hash: str,
        role: str,
        source: str,
        existing: InjectionEntry,
    ) -> None:
        label = extract_block_label(text, key)
        entry = InjectionEntry(
            key=key,
            content_hash=content_hash,
            label=label,
            role=role,
            source=source,
        )
        self._suppressed.append(entry)
        log.debug(
            "[prompt-injection] suppressed duplicate block: label=%s role=%s source=%s first_role=%s first_source=%s",
            label,
            role,
            source or "unknown",
            existing.role,
            existing.source or "unknown",
        )

    def _record_injection(
        self,
        *,
        text: str,
        key: str | None,
        content_hash: str,
        role: str,
        source: str,
        sub_blocks: Sequence[str] = (),
    ) -> InjectionEntry:
        label = extract_block_label(text, key)
        entry = InjectionEntry(
            key=key,
            content_hash=content_hash,
            label=label,
            role=role,
            source=source,
        )
        if key:
            self._by_key[key] = entry
        if content_hash:
            self._by_hash[content_hash] = entry
        for sub in sub_blocks:
            sub_hash = compute_block_hash(sub)
            if sub_hash and sub_hash not in self._by_hash:
                self._by_hash[sub_hash] = entry
        self._injected.append(entry)
        return entry

    def inject(
        self,
        text: str,
        *,
        role: str = "user",
        key: str | None = None,
        source: str = "",
    ) -> str | None:
        """ブロックをレジストリに登録し、初回のみ本文を返す。重複時は DEBUG ログを出して None を返す。"""
        raw = str(text or "")
        if not raw.strip():
            return None
        role_norm = str(role or "user").strip() or "user"
        source_norm = str(source or "").strip()
        clean_key = str(key or "").strip() or None
        content_hash = compute_block_hash(raw)

        existing = self._find_existing(key=clean_key, content_hash=content_hash)
        if existing is not None:
            self._record_suppression(
                text=raw,
                key=clean_key,
                content_hash=content_hash,
                role=role_norm,
                source=source_norm,
                existing=existing,
            )
            return None

        sub_blocks = split_prompt_blocks(raw)
        if clean_key is None and len(sub_blocks) > 1:
            if any(self._find_existing(content_hash=compute_block_hash(b)) is not None for b in sub_blocks):
                filtered = self.filter_prompt(raw, role=role_norm, source=source_norm)
                return filtered if filtered.strip() else None

        self._record_injection(
            text=raw,
            key=clean_key,
            content_hash=content_hash,
            role=role_norm,
            source=source_norm,
            sub_blocks=sub_blocks if len(sub_blocks) > 1 else (),
        )
        return raw

    def inject_lines(
        self,
        lines: Sequence[str],
        *,
        role: str = "user",
        key: str | None = None,
        source: str = "",
    ) -> list[str]:
        """行リストを 1 ブロックとして注入判定し、初回のみ元の行リストを返す（重複時は空リスト）。"""
        items = [str(line) for line in lines]
        joined = "\n".join(items)
        if not joined.strip():
            return []
        accepted = self.inject(joined, role=role, key=key, source=source)
        if accepted is None:
            return []
        if accepted == joined:
            return items
        return accepted.split("\n")

    def register_prompt(
        self,
        text: str,
        *,
        role: str = "system",
        source: str = "",
    ) -> int:
        """組み立て済みプロンプト文字列に含まれる段落ブロック群をレジストリへ事前登録する。"""
        role_norm = str(role or "system").strip() or "system"
        source_norm = str(source or "").strip()
        added = 0
        for block in split_prompt_blocks(text):
            content_hash = compute_block_hash(block)
            if not content_hash or content_hash in self._by_hash:
                continue
            self._record_injection(
                text=block,
                key=None,
                content_hash=content_hash,
                role=role_norm,
                source=source_norm,
            )
            added += 1
        return added

    def filter_prompt(
        self,
        text: str,
        *,
        role: str = "user",
        source: str = "",
        register_new: bool = True,
    ) -> str:
        """組み立て済みテキストから登録済みブロックのみを抑止し、他を原文のまま返す。"""
        raw = str(text or "")
        if not raw.strip():
            return raw
        role_norm = str(role or "user").strip() or "user"
        source_norm = str(source or "").strip()

        tokens = _BLOCK_SEPARATOR_RE.split(raw)
        out: list[str] = []
        pending_sep = ""
        had_kept_block = False
        suppressed_any = False

        for tok in tokens:
            if not tok:
                continue
            if _BLOCK_SEPARATOR_RE.fullmatch(tok):
                if had_kept_block:
                    pending_sep = tok
                continue
            if not tok.strip():
                continue

            content_hash = compute_block_hash(tok)
            existing = self._find_existing(content_hash=content_hash)
            if existing is not None:
                self._record_suppression(
                    text=tok,
                    key=None,
                    content_hash=content_hash,
                    role=role_norm,
                    source=source_norm,
                    existing=existing,
                )
                suppressed_any = True
                continue

            if register_new:
                self._record_injection(
                    text=tok,
                    key=None,
                    content_hash=content_hash,
                    role=role_norm,
                    source=source_norm,
                )
            if had_kept_block:
                out.append(pending_sep or "\n\n")
            out.append(tok)
            had_kept_block = True
            pending_sep = ""

        if not suppressed_any:
            return raw
        return "".join(out)


def append_registered_block(
    parts: list[str],
    block: str,
    *,
    registry: PromptInjectionRegistry | None = None,
    role: str = "user",
    key: str | None = None,
    source: str = "",
    leading_blank: bool = True,
) -> bool:
    """レジストリ経由で単一ブロックを parts へ追加し、追加されたかを返す。"""
    raw = str(block or "")
    if not raw.strip():
        return False
    accepted: str | None
    if registry is None:
        accepted = raw
    else:
        accepted = registry.inject(raw, role=role, key=key, source=source)
    if accepted is None:
        return False
    if leading_blank:
        parts.append("")
    parts.append(accepted)
    return True


def append_registered_lines(
    parts: list[str],
    lines: Sequence[str],
    *,
    registry: PromptInjectionRegistry | None = None,
    role: str = "user",
    key: str | None = None,
    source: str = "",
    leading_blank: bool = True,
) -> bool:
    """レジストリ経由で行リストを 1 ブロックとして parts へ追加し、追加されたかを返す。"""
    items = [str(line) for line in lines]
    if not any(item.strip() for item in items):
        return False
    accepted_lines: list[str]
    if registry is None:
        accepted_lines = items
    else:
        accepted_lines = registry.inject_lines(items, role=role, key=key, source=source)
    if not accepted_lines:
        return False
    if leading_blank:
        parts.append("")
    parts.extend(accepted_lines)
    return True


def deduplicate_prompt_payload(
    system_prompt: str,
    user_prompt: str,
    *,
    registry: PromptInjectionRegistry | None = None,
    system_source: str = "system",
    user_source: str = "user",
    deduplicate_within_user: bool = False,
) -> tuple[str, str]:
    """1 ペイロード（system + user）について system 側を優先し、user 側の重複ブロックを抑止する。"""
    reg = registry if registry is not None else PromptInjectionRegistry()
    sys_text = str(system_prompt or "")
    usr_text = str(user_prompt or "")
    if sys_text.strip():
        reg.register_prompt(sys_text, role="system", source=system_source)
    if not usr_text.strip():
        return sys_text, usr_text
    filtered_user = reg.filter_prompt(
        usr_text,
        role="user",
        source=user_source,
        register_new=deduplicate_within_user,
    )
    return sys_text, filtered_user


__all__ = [
    "InjectionEntry",
    "PromptInjectionRegistry",
    "normalize_block_text",
    "compute_block_hash",
    "extract_block_label",
    "split_prompt_blocks",
    "append_registered_block",
    "append_registered_lines",
    "deduplicate_prompt_payload",
]
