"""§193: ふたば返信への短文感想ヒント注入（§191 配線）および投稿前否認ガード。

巨大ファイル規則（100KB 上限）に従い、判定・注入・投稿前否認ガードの実処理を
img2chan_posting.py 本体から分離して提供する。
"""
from __future__ import annotations

import contextlib
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from front.hutaba.monitor.img2chan_context import cfg_bool, log
from front.hutaba.monitor.img2chan_posting_parts.text_guards import (
    find_reaction_denial_reason,
)
from front.hutaba.utils import _IMG_THREAD_URL_PATTERN

reaction_reply_hint: Any
try:
    from harness.agent.prompt_parser.prompt_manager import (
        reaction_reply_hint as _reaction_reply_hint,
    )
    reaction_reply_hint = _reaction_reply_hint
except Exception:
    reaction_reply_hint = None

REACTION_DENIAL_RETRY_VARIANT = "anti_reaction_denial"


def _extract_hutaba_reaction_target_text(target_reply: Mapping[str, Any] | None) -> str:
    """対象レスから引用行（> / ＞）を除いた本文を取り出す。"""
    if not isinstance(target_reply, Mapping):
        return ""
    raw = str(target_reply.get("text") or target_reply.get("body") or "")
    lines = [
        line.strip()
        for line in raw.splitlines()
        if line.strip() and not line.strip().startswith((">", "＞"))
    ]
    return "\n".join(lines).strip()


def _build_hutaba_scene_context_lines(
    thread: Mapping[str, Any] | None,
    posts: Sequence[Mapping[str, Any]] | None,
    target_context_lines: Sequence[str] | None,
    *,
    target_reply: Mapping[str, Any] | None = None,
) -> list[str]:
    """§191 判定へ渡す直前スレッド文脈行を組み立てる（対象レス本体は除く）。"""
    lines: list[str] = []
    if target_context_lines:
        for line in target_context_lines:
            clean = str(line or "").strip()
            if clean:
                lines.append(clean)
    if isinstance(thread, Mapping):
        for key in ("title", "op_text"):
            val = str(thread.get(key) or "").strip()
            if val and val not in lines:
                lines.append(val)
    target_post_no = (
        str(target_reply.get("post_no") or "").strip()
        if isinstance(target_reply, Mapping)
        else ""
    )
    if posts:
        for post in list(posts)[-6:]:
            if not isinstance(post, Mapping):
                continue
            p_no = str(post.get("post_no") or "").strip()
            if target_post_no and p_no == target_post_no:
                continue
            txt = str(post.get("text") or post.get("body") or "").strip()
            if txt and txt not in lines:
                lines.append(txt)
    return lines[:10]


def _extract_hutaba_log_identifiers(
    url: str = "",
    thread: Mapping[str, Any] | None = None,
) -> tuple[str, str]:
    """ログ出力用の板名（img/may）とスレッド番号を抽出する。"""
    raw_url = str(url or (thread.get("url") if isinstance(thread, Mapping) else "") or "")
    board = "may" if "may.2chan.net" in raw_url.lower() else "img"
    thread_no = ""
    if isinstance(thread, Mapping):
        thread_no = str(thread.get("thread_no") or thread.get("op_post_no") or "").strip()
        raw_board = str(thread.get("board") or "").strip().lower()
        if raw_board in ("img", "may"):
            board = raw_board
    if not thread_no and raw_url:
        match = _IMG_THREAD_URL_PATTERN.search(raw_url)
        if match:
            grp_server = str(match.groupdict().get("server") or "").strip().lower()
            if grp_server in ("img", "may"):
                board = grp_server
            thread_no = str(match.groupdict().get("thread_no") or match.group(1) or "").strip()
    return board, (thread_no or "-")


def apply_hutaba_reaction_reply_hint(
    prompt: str,
    *,
    target_reply: Mapping[str, Any] | None,
    thread: Mapping[str, Any] | None = None,
    posts: Sequence[Mapping[str, Any]] | None = None,
    target_context_lines: Sequence[str] | None = None,
    url: str = "",
    cfg_bool_fn: Callable[[str, bool], bool] | None = None,
) -> tuple[str, bool]:
    """段階1: 対象レスが §191 の短文感想に該当すればヒントブロックを注入する（fail-open）。

    戻り値は ``(updated_prompt, is_reaction_target)``。
    ``REACTION_REPLY_HINT_ENABLED`` が False の場合でも ``HUTABA_DENIAL_GUARD_ENABLED`` が
    有効なら判定結果（第2要素）のみ段階2へ引き継ぎ、プロンプト自体は変更しない。
    """
    if reaction_reply_hint is None:
        return prompt, False
    target_text = _extract_hutaba_reaction_target_text(target_reply)
    if not target_text:
        return prompt, False
    read_bool = cfg_bool_fn or cfg_bool
    try:
        hint_enabled = bool(read_bool("REACTION_REPLY_HINT_ENABLED", True))
        denial_guard_enabled = bool(read_bool("HUTABA_DENIAL_GUARD_ENABLED", True))
        if not hint_enabled and not denial_guard_enabled:
            return prompt, False
        scene_lines = _build_hutaba_scene_context_lines(
            thread,
            posts,
            target_context_lines,
            target_reply=target_reply,
        )
        is_reaction_target = bool(
            reaction_reply_hint.should_apply_reaction_reply_hint(
                target_text,
                context_lines=scene_lines or None,
            )
        )
        if not is_reaction_target:
            return prompt, False
        if not hint_enabled:
            return prompt, True
        hint_block = str(reaction_reply_hint.build_reaction_reply_hint_block() or "").strip()
        if not hint_block:
            return prompt, True
        updated_prompt = f"{prompt}\n\n{hint_block}" if prompt else hint_block
        board, thread_no = _extract_hutaba_log_identifiers(url, thread)
        log.info(
            "[REACTION_HINT] injected (surface=hutaba board=%s thread_no=%s text_len=%d)",
            board,
            thread_no,
            len(target_text),
        )
        return updated_prompt, True
    except Exception as exc:
        log.debug("[REACTION_HINT] skipped due to error (surface=hutaba): %r", exc)
        return prompt, False


def build_hutaba_denial_retry_prompt(
    retry_prompt_builder: Callable[..., str],
    base_prompt: str,
    *,
    target_reply: Mapping[str, Any] | None = None,
) -> str:
    """既存の _build_img2chan_followup_retry_prompt に §191 注入文を添えた再試行プロンプトを構築する。"""
    retry_base = str(
        retry_prompt_builder(base_prompt, target_reply=target_reply) or ""
    ).strip()
    hint_block = ""
    if reaction_reply_hint is not None:
        with contextlib.suppress(Exception):
            hint_block = str(reaction_reply_hint.build_reaction_reply_hint_block() or "").strip()
    note_lines = [
        "追加ルール（理解否認・説明要求の禁止）:",
        "- 直前の候補は『何に？』『伝わらない』等の理解否認や対象の説明要求になっていたため破棄しました。",
    ]
    if hint_block:
        note_lines.append(hint_block)
    note = "\n".join(note_lines).strip()
    return f"{retry_base}\n\n{note}".strip() if retry_base else note


def check_hutaba_reaction_denial_guard(
    cleaned_comment: str,
    *,
    reaction_hint_applicable: bool,
    already_retried: bool,
    prompt: str,
    target_reply: Mapping[str, Any] | None,
    retry_prompt_builder: Callable[..., str],
    prompt_variants: list[tuple[str, str]],
    variant_idx: int,
    compare_enabled: bool = False,
    compare_candidates: list[dict[str, Any]] | None = None,
    generation_model: str = "",
    url: str = "",
    thread: Mapping[str, Any] | None = None,
    cfg_bool_fn: Callable[[str, bool], bool] | None = None,
) -> str:
    """段階2: 投稿前の理解否認・説明要求ガード（最大1回再生成、残存時は破棄、例外時は fail-open）。

    戻り値は ``"pass"`` / ``"retry"`` / ``"drop"`` / ``"skip_candidate"``。
    """
    if not reaction_hint_applicable:
        return "pass"
    read_bool = cfg_bool_fn or cfg_bool
    try:
        if not bool(read_bool("HUTABA_DENIAL_GUARD_ENABLED", True)):
            return "pass"
        reason = find_reaction_denial_reason(cleaned_comment)
        if not reason:
            return "pass"
        board, thread_no = _extract_hutaba_log_identifiers(url, thread)
        has_ok_candidate = bool(
            compare_enabled
            and compare_candidates
            and any(c.get("verdict") == "ok" for c in compare_candidates)
        )
        if has_ok_candidate and compare_candidates is not None:
            compare_candidates.append(
                {
                    "comment": str(cleaned_comment or ""),
                    "verdict": "reaction_denial",
                    "quote_post_numbers": [],
                    "quote_reply_numbers": [],
                    "model": str(generation_model or ""),
                }
            )
            return "skip_candidate"
        if not already_retried:
            denial_retry_prompt = build_hutaba_denial_retry_prompt(
                retry_prompt_builder,
                prompt,
                target_reply=target_reply,
            )
            del prompt_variants[variant_idx:]
            prompt_variants.append((REACTION_DENIAL_RETRY_VARIANT, denial_retry_prompt))
            if compare_enabled and compare_candidates is not None:
                compare_candidates.append(
                    {
                        "comment": str(cleaned_comment or ""),
                        "verdict": "reaction_denial",
                        "quote_post_numbers": [],
                        "quote_reply_numbers": [],
                        "model": str(generation_model or ""),
                    }
                )
            log.debug(
                "[hutaba] reaction denial detected; retrying once: reason=%s board=%s thread_no=%s",
                reason,
                board,
                thread_no,
            )
            return "retry"
        # ふたばの返信は相手が返信を待つ性質のものではなく、否認文を投稿するより返信が1件欠ける方が害が小さいため破棄する。
        log.info(
            "[HUTABA_DENIAL_GUARD] outcome=dropped reason=%s board=%s thread_no=%s",
            reason,
            board,
            thread_no,
        )
        return "drop"
    except Exception as exc:
        log.warning(
            "[hutaba] reaction denial guard skipped due to error (fail-open): url=%s err=%r",
            url,
            exc,
        )
        return "pass"


def log_hutaba_denial_guard_regenerated(
    *,
    url: str = "",
    thread: Mapping[str, Any] | None = None,
) -> None:
    """再生成により否認応答が解消され、投稿へ進む際の観測ログを記録する。"""
    board, thread_no = _extract_hutaba_log_identifiers(url, thread)
    log.info(
        "[HUTABA_DENIAL_GUARD] outcome=regenerated board=%s thread_no=%s",
        board,
        thread_no,
    )


__all__ = [
    "REACTION_DENIAL_RETRY_VARIANT",
    "apply_hutaba_reaction_reply_hint",
    "build_hutaba_denial_retry_prompt",
    "check_hutaba_reaction_denial_guard",
    "log_hutaba_denial_guard_regenerated",
]
