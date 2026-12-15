"""ふたば投稿における「引用あり (`>`) vs 引用なし（普通レス）」の適応的使い分け判定。"""
from __future__ import annotations

import os
import re
from typing import Any, Callable, Sequence

from front.hutaba.monitor.img2chan_posting_parts.deps import (
    _normalize_img_post_no,
    cfg,
    cfg_int,
    log,
)
from front.hutaba.monitor.img2chan_posting_parts.terms_and_media import (
    _HUTABA_CONSULTATION_RE,
    _extract_hutaba_attached_image_urls,
)
from front.hutaba.utils import _normalize_img_reply_no

_DEMONSTRATIVE_HEAD_RE = re.compile(
    r"^(?:これ|それ|あれ|どれ|こっち|そっち|あっち|その|この|あの)"
)
_EXPLICIT_IMAGE_IDENTIFY_RE = re.compile(
    r"(?:これ誰|誰これ|何のキャラ|何の作品|元ネタ|元ねた|出典|画像検索)",
    re.IGNORECASE,
)


def resolve_hutaba_quote_mode() -> str:
    """HUTABA_QUOTE_MODE を解決する（'adaptive' | 'always_quote'、既定 'adaptive'）。"""
    env_val = os.environ.get("HUTABA_QUOTE_MODE")
    if env_val is not None and env_val.strip():
        raw = env_val.strip().lower()
    else:
        raw = str(cfg("HUTABA_QUOTE_MODE", "adaptive") or "adaptive").strip().lower()
    if raw in ("always_quote", "legacy", "strict"):
        return "always_quote"
    return "adaptive"


def resolve_hutaba_quote_min_gap() -> int:
    """HUTABA_QUOTE_MIN_GAP を解決する（既定 2、下限 0）。"""
    env_val = os.environ.get("HUTABA_QUOTE_MIN_GAP")
    if env_val is not None and env_val.strip():
        try:
            return max(0, int(env_val.strip()))
        except ValueError:
            pass
    return max(0, cfg_int("HUTABA_QUOTE_MIN_GAP", 2))


def should_preassign_hot_target(
    *,
    is_active_thread: bool,
    has_consultation_target: bool = False,
    quote_mode: str | None = None,
) -> bool:
    """自発投稿（target_reply is None）で事前ターゲット強制固定を行うべきか判定する。

    - always_quote: 進行中スレッド（10レス以上）なら常に True（旧仕様）
    - adaptive: 相談・質問レスへの回答（has_consultation_target=True）時のみ True。
      通常雑談では事前固定せず LLM の文脈判断（普通レス [] vs 引用返信 [No.]）へ委ねる。
    """
    if not is_active_thread:
        return False
    mode = quote_mode or resolve_hutaba_quote_mode()
    if mode == "always_quote":
        return True
    return bool(has_consultation_target)


def _extract_non_quote_clean_body(post: dict[str, Any] | None) -> str:
    if not isinstance(post, dict):
        return ""
    raw = str(post.get("text") or post.get("body") or "").strip()
    if not raw:
        return ""
    clean = re.sub(r"https?://\S+", " ", raw).strip()
    if not clean:
        return ""
    lines = [ln.strip() for ln in clean.splitlines() if ln.strip()]
    body_lines = [ln for ln in lines if not ln.startswith((">", "＞"))]
    return "\n".join(body_lines) if body_lines else clean


def _is_consultation_or_question_post(post: dict[str, Any] | None) -> bool:
    eval_text = _extract_non_quote_clean_body(post)
    if not eval_text:
        return False
    if "?" in eval_text or "？" in eval_text:
        return True
    return bool(_HUTABA_CONSULTATION_RE.search(eval_text))


def is_preassignable_consultation_post(
    thread: dict[str, Any] | None,
    post: dict[str, Any] | None,
) -> bool:
    """adaptive モードで事前ターゲット固定に値する真の相談・質問レスか判定する。

    画像のない雑談レス内の慣用表現（「誰だコイツ」等）による誤固定を防止する。
    """
    if not isinstance(post, dict):
        return False
    if _is_consultation_or_question_post(post):
        return True
    # 疑問符・相談構文が無い画像特定要求は、スレ画または添付画像が存在し明示語を含む場合のみ許可
    thread_dict = thread if isinstance(thread, dict) else {}
    has_image = bool(
        str(thread_dict.get("op_image_url") or "").strip()
        or str(thread_dict.get("op_thumb_url") or "").strip()
        or _extract_hutaba_attached_image_urls(str(post.get("text") or post.get("body") or ""))
    )
    if not has_image:
        return False
    eval_text = _extract_non_quote_clean_body(post)
    return bool(_EXPLICIT_IMAGE_IDENTIFY_RE.search(eval_text))


def resolve_thread_post_no(
    thread: dict[str, Any],
    raw_ref: Any,
    find_post_fn: Callable[..., dict[str, Any] | None] | None = None,
) -> str:
    """LLM が出力した引用指定（'1452306257', 'No.1452306257', '12', 'No.12', '>>12' 等）を実 post_no へ正規化する。"""
    raw = str(raw_ref or "").strip()
    if not raw:
        return ""
    replies_list = [r for r in list(thread.get("replies") or []) if isinstance(r, dict)]
    op_post_no = _normalize_img_post_no(thread.get("op_post_no") or thread.get("thread_no"))

    # 1. まず post_no として直接一致するか確認（6桁以上、またはテスト用の短い合成 post_no）
    norm_no = _normalize_img_post_no(raw)
    direct_candidates = [c for c in (norm_no, raw) if c]
    for cand in direct_candidates:
        if op_post_no and cand == op_post_no:
            return op_post_no
        for rep in replies_list:
            rep_no = _normalize_img_post_no(rep.get("post_no")) or str(rep.get("post_no") or "").strip()
            if rep_no and rep_no == cand:
                return rep_no

    # 2. 一致しない場合、短いレス連番（例: '12', 'No.12', '>>12'）として reply_no -> post_no 解決を試みる
    reply_no = _normalize_img_reply_no(raw)
    if reply_no <= 0 and norm_no and norm_no.isdigit() and len(norm_no) <= 4:
        reply_no = int(norm_no)
    if reply_no > 0:
        if callable(find_post_fn):
            matched_post = find_post_fn(thread, reply_no=reply_no)
            if isinstance(matched_post, dict):
                resolved = _normalize_img_post_no(matched_post.get("post_no")) or str(
                    matched_post.get("post_no") or ""
                ).strip()
                if resolved:
                    return resolved
        for rep in replies_list:
            try:
                num = int(rep.get("number") or 0)
            except (TypeError, ValueError):
                num = 0
            if num == reply_no:
                resolved = _normalize_img_post_no(rep.get("post_no")) or str(rep.get("post_no") or "").strip()
                if resolved:
                    return resolved

    return norm_no or raw


def compute_post_tail_gap(
    replies: Sequence[dict[str, Any]],
    target_post_no: str,
) -> int | None:
    """target_post_no がスレッド末尾から何レス前に位置するか（0=最新末尾）を返す。"""
    raw = str(target_post_no or "").strip()
    if not raw or not replies:
        return None
    norm_target = _normalize_img_post_no(raw)
    for rev_idx, rep in enumerate(reversed(replies)):
        if not isinstance(rep, dict):
            continue
        p_no = _normalize_img_post_no(rep.get("post_no")) or str(rep.get("post_no") or "").strip()
        if p_no and (p_no == norm_target or p_no == raw):
            return rev_idx

    # 短桁レス連番フォールバック
    reply_no = _normalize_img_reply_no(raw)
    if reply_no <= 0 and norm_target and norm_target.isdigit() and len(norm_target) <= 4:
        reply_no = int(norm_target)
    if reply_no > 0:
        for rev_idx, rep in enumerate(reversed(replies)):
            if not isinstance(rep, dict):
                continue
            try:
                num = int(rep.get("number") or 0)
            except (TypeError, ValueError):
                num = 0
            if num == reply_no:
                return rev_idx
    return None


def collect_valid_spontaneous_quote_posts(
    *,
    thread: dict[str, Any],
    quote_post_numbers: Sequence[str],
    quote_reply_numbers: Sequence[int],
    get_reply_count: Callable[[Any], int],
    find_post_fn: Callable[..., dict[str, Any] | None] | None = None,
    find_quoted_fn: Callable[..., Any] | None = None,
) -> list[str]:
    """自発投稿時の LLM 指定引用番号を正規化し、被返信ありレスまたは親レス（被返信あり）のみを抽出する。"""
    valid_quote_posts: list[str] = []

    for p in quote_post_numbers:
        resolved_p = resolve_thread_post_no(thread, p, find_post_fn=find_post_fn)
        p_norm = _normalize_img_post_no(resolved_p)
        target_p = p_norm or resolved_p
        if not target_p:
            continue
        if get_reply_count(target_p) > 0 or get_reply_count(p) > 0:
            if target_p not in valid_quote_posts:
                valid_quote_posts.append(target_p)
        else:
            target_post = find_post_fn(thread, post_no=p_norm) if (callable(find_post_fn) and p_norm) else None
            if target_post is None and callable(find_post_fn):
                r_no = _normalize_img_reply_no(p)
                if r_no > 0:
                    target_post = find_post_fn(thread, reply_no=r_no)
            if target_post and callable(find_quoted_fn):
                quoted_parents = list(find_quoted_fn(thread, target_post, max_targets=1) or [])
                if quoted_parents:
                    parent_no = _normalize_img_post_no(quoted_parents[0].get("post_no"))
                    if parent_no and get_reply_count(parent_no) > 0:
                        log.info("[hutaba] 未返信レス %s を親レス %s （被返信あり）に補正", p, parent_no)
                        if parent_no not in valid_quote_posts:
                            valid_quote_posts.append(parent_no)

    for r in quote_reply_numbers:
        target_post = find_post_fn(thread, reply_no=r) if callable(find_post_fn) else None
        r_p_no = _normalize_img_post_no(target_post.get("post_no")) if target_post else ""
        if get_reply_count(str(r)) > 0 or (r_p_no and get_reply_count(r_p_no) > 0):
            target_val = r_p_no or str(r)
            if target_val and target_val not in valid_quote_posts:
                valid_quote_posts.append(target_val)
        else:
            if target_post and callable(find_quoted_fn):
                quoted_parents = list(find_quoted_fn(thread, target_post, max_targets=1) or [])
                if quoted_parents:
                    parent_no = _normalize_img_post_no(quoted_parents[0].get("post_no"))
                    if parent_no and get_reply_count(parent_no) > 0:
                        log.info("[hutaba] 未返信レス >>%d を親レス %s （被返信あり）に補正", r, parent_no)
                        if parent_no not in valid_quote_posts:
                            valid_quote_posts.append(parent_no)

    return valid_quote_posts


def decide_hutaba_spontaneous_quotes(
    *,
    thread: dict[str, Any],
    comment: str,
    raw_quote_posts: Sequence[str],
    raw_quote_replies: Sequence[int],
    valid_quote_posts: Sequence[str],
    get_reply_count: Callable[[Any], int],
    find_post_fn: Callable[..., dict[str, Any] | None] | None = None,
    quote_mode: str | None = None,
) -> tuple[list[str], str, int | None]:
    """target_reply is None の自発投稿時に、最終 quote_post_numbers・理由・tail_gap を決定する。"""
    mode = quote_mode or resolve_hutaba_quote_mode()
    replies_list = [r for r in list(thread.get("replies") or []) if isinstance(r, dict)]
    total_replies = int(thread.get("total_reply_count") or len(replies_list))
    is_active_thread = total_replies >= 10 or len(replies_list) >= 10

    raw_posts_clean = [str(p).strip() for p in (raw_quote_posts or []) if str(p or "").strip()]
    raw_replies_clean = [r for r in (raw_quote_replies or []) if r is not None and str(r).strip()]
    llm_requested_quote = bool(raw_posts_clean or raw_replies_clean)

    valid_list: list[str] = []
    for p in (valid_quote_posts or []):
        resolved_p = resolve_thread_post_no(thread, p, find_post_fn=find_post_fn)
        if resolved_p and resolved_p not in valid_list:
            valid_list.append(resolved_p)

    # 旧モード（キルスイッチ）: 10レス以上で空/孤立なら最多被返信レスへ強制合流
    if mode == "always_quote":
        if is_active_thread and not valid_list:
            best_hot_no = ""
            best_cnt = 0
            for cand in reversed(replies_list):
                c_no = _normalize_img_post_no(cand.get("post_no"))
                cnt = int(get_reply_count(c_no) or 0)
                if cnt > best_cnt:
                    best_cnt = cnt
                    best_hot_no = c_no
            if best_hot_no:
                return [best_hot_no], "always_quote_forced_merge", compute_post_tail_gap(replies_list, best_hot_no)
        if valid_list:
            chosen = valid_list[0]
            return [chosen], "always_quote_valid", compute_post_tail_gap(replies_list, chosen)
        return [], "always_quote_plain", None

    # adaptive モード（既定）
    # 1. LLM が意図的に引用なし（[]）を選んだ場合は、進行中スレでもそのまま普通レスを採用
    if not llm_requested_quote:
        return [], "adaptive_llm_plain_post", None

    # 2. LLM が孤立レス（被返信0件）を指定し、親レス補正もできなかった場合は無関係レスへ強制合流せず普通レス化
    if not valid_list:
        return [], "adaptive_isolated_to_plain", None

    chosen = valid_list[0]
    tail_gap = compute_post_tail_gap(replies_list, chosen)
    min_gap = resolve_hutaba_quote_min_gap()

    # 3. 引用先がスレッド最新末尾直下（tail_gap == 0、かつ min_gap > 0）で、
    #    相談/質問への回答でも指示語依存でもない場合は引用を省略して普通レスにする
    if tail_gap is not None and tail_gap == 0 and min_gap > 0:
        target_post = find_post_fn(thread, post_no=chosen) if callable(find_post_fn) else None
        if target_post is None and replies_list:
            norm_chosen = _normalize_img_post_no(chosen)
            for rep in reversed(replies_list):
                rep_no = _normalize_img_post_no(rep.get("post_no")) or str(rep.get("post_no") or "").strip()
                if rep_no and (rep_no == norm_chosen or rep_no == chosen):
                    target_post = rep
                    break
        clean_comment = str(comment or "").strip()
        if (
            not _is_consultation_or_question_post(target_post)
            and not _DEMONSTRATIVE_HEAD_RE.search(clean_comment)
        ):
            return [], "adaptive_tail_immediate_plain", tail_gap

    return [chosen], "adaptive_quoted_reply", tail_gap
