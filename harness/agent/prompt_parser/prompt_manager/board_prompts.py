"""掲示板（ふたば☆ちゃんねる img 等）向けプロンプト生成基盤モジュール.

掲示板スレッドへの投稿・返信プロンプト、システムプロンプトの正本定義を提供します。
"""
from __future__ import annotations

import contextlib
import logging
import re
import unicodedata
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from front.hutaba.utils import (
        _extract_img_post_body_lines,
        _extract_img_quote_line_items,
        _extract_img_quote_lines,
        _find_img_thread_post,
        _find_img_thread_post_cutoff_index,
        _format_img_thread_post_header,
        _iter_img_thread_posts,
        _normalize_img_post_no,
        _normalize_img_reply_no,
        find_img_thread_quoted_posts,
    )

from .banned_phrases import extract_banned_phrases, format_banned_phrases_block
from .injection_registry import PromptInjectionRegistry

log = logging.getLogger("prompt_manager.board_prompts")

_IMG_THREAD_POST_CONTEXT_LIMIT = 10


def truncate_text(text: str, limit: int = 80) -> str:
    """テキストを単一行に正規化し、指定文字数以下に切り詰める。"""
    cleaned = re.sub(r"\s+", " ", str(text or "").strip()).strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[:limit] + "..."


def _resolve_hutaba_board_server(
    thread: dict[str, Any] | None = None,
    *,
    url: str = "",
    board: str = "",
) -> str:
    """スレッド辞書やURL・board指定から 'img' または 'may' を判定する。"""
    t = thread if isinstance(thread, dict) else {}
    raw_board = str(board or t.get("board") or "").strip().lower()
    raw_url = str(url or t.get("url") or "").strip().lower()
    if raw_board == "may" or "may.2chan.net" in raw_board or "may.2chan.net" in raw_url:
        return "may"
    return "img"


def _resolve_hutaba_board_domain(
    thread: dict[str, Any] | None = None,
    *,
    url: str = "",
    board: str = "",
) -> str:
    """スレッド辞書やURLから 'img.2chan.net' または 'may.2chan.net' を返す。"""
    srv = _resolve_hutaba_board_server(thread, url=url, board=board)
    return f"{srv}.2chan.net"


try:
    from .thread_tracker import _expand_topic_synonyms
except Exception:
    try:
        from harness.agent.prompt_parser.prompt_manager.thread_tracker import _expand_topic_synonyms
    except Exception:
        _FALLBACK_SYNONYM_GROUPS: tuple[frozenset[str], ...] = (
            frozenset({"nai", "novelai", "ノベルai"}),
            frozenset({"lora", "lola", "ローラ"}),
            frozenset({"comfy", "comfyui"}),
            frozenset({"sd", "stablediffusion", "stable_diffusion"}),
            frozenset({"pixai", "ピクスai"}),
        )

        def _expand_topic_synonyms(keywords: set[str]) -> set[str]:
            expanded = set(keywords)
            for group in _FALLBACK_SYNONYM_GROUPS:
                if expanded & group:
                    expanded |= group
            return expanded


_IMG_TOPIC_TOKEN_RE = re.compile(
    r"[A-Za-z][A-Za-z0-9_-]{1,19}|[ァ-ヴー]{2,16}|[一-龠々]{2,8}"
)
_IMG_TOPIC_STOPWORDS = {
    "これ", "それ", "あれ", "ここ", "そこ", "ほんと", "本当", "みたい", "感じ",
    "としあき", "スレッド", "レス", "そうだね", "思う", "思っ", "てる", "いる",
    "ある", "ない", "する", "した", "して", "から", "けど", "ので", "のに",
    "なんか", "ちょっと", "もう", "完全", "部分", "的確", "強化", "微妙",
}


def _extract_img_post_topic_tokens(text: Any) -> set[str]:
    """レス本文（非引用行優先）から比較用トピック語集合（同義語展開済み）を抽出する。"""
    body_lines = _extract_img_post_body_lines(text)
    raw = "\n".join(body_lines) if body_lines else str(text or "")
    normalized = unicodedata.normalize("NFKC", raw).lower()
    tokens = {
        tok for tok in _IMG_TOPIC_TOKEN_RE.findall(normalized)
        if len(tok) >= 2 and tok not in _IMG_TOPIC_STOPWORDS
    }
    return _expand_topic_synonyms(tokens)


def build_img_thread_reply_context_chain(
    thread: dict[str, Any],
    reply: dict[str, Any],
    *,
    max_depth: int = 3,
) -> list[dict[str, Any]]:
    """対象レスがたどってきた引用元の流れを、近い順に返す。"""
    chain: list[dict[str, Any]] = []
    current = dict(reply or {})
    seen: set[tuple[str, int]] = set()
    initial_key = (
        _normalize_img_post_no(current.get("post_no")),
        int(current.get("number") or 0),
    )
    if initial_key[0] or initial_key[1] > 0:
        seen.add(initial_key)

    for _ in range(max(max_depth, 0)):
        quoted_posts = find_img_thread_quoted_posts(thread, current, max_targets=2)
        if not quoted_posts:
            # 本文引用（>）がない場合、直近8レスからトピック語（略称・同義語含む）が一致する先行レスを探索
            if not chain:
                posts = _iter_img_thread_posts(thread)
                cutoff = _find_img_thread_post_cutoff_index(posts, current)
                if cutoff > 0:
                    current_tokens = _extract_img_post_topic_tokens(current.get("text"))
                    matched_prev: dict[str, Any] | None = None
                    if current_tokens:
                        search_start = max(0, cutoff - 8)
                        for idx in range(cutoff - 1, search_start - 1, -1):
                            cand = posts[idx]
                            if bool(cand.get("is_op")):
                                continue
                            cand_tokens = _extract_img_post_topic_tokens(cand.get("text"))
                            if current_tokens & cand_tokens:
                                matched_prev = dict(cand)
                                matched_prev["_is_implicit_context"] = True
                                break
                    if matched_prev is not None:
                        chain.append(matched_prev)
                    else:
                        prev_candidate = posts[cutoff - 1]
                        if not bool(prev_candidate.get("is_op")):
                            # 共通トークンがなくても直前の発言として暗黙文脈に保持（(抽出できず) による文脈死を防止）
                            implicit_prev = dict(prev_candidate)
                            implicit_prev["_is_implicit_context"] = True
                            chain.append(implicit_prev)
            break
        next_post = dict(quoted_posts[0])
        next_key = (
            _normalize_img_post_no(next_post.get("post_no")),
            int(next_post.get("number") or 0),
        )
        if next_key in seen:
            break
        seen.add(next_key)
        chain.append(next_post)
        current = next_post

    return chain


def calculate_img_thread_reply_counts(thread: dict[str, Any]) -> dict[str, int]:
    """スレッド内の全レスを走査し、他レスから引用（>）またはアンカー（>>）された各レスの被返信数を集計する。"""
    reply_counts: dict[str, int] = {}
    if not isinstance(thread, dict):
        return reply_counts

    posts = _iter_img_thread_posts(thread)
    if not posts:
        return reply_counts

    # レス番号マッピングの作成
    number_to_post_no: dict[str, str] = {}
    for p in posts:
        p_no = _normalize_img_post_no(p.get("post_no"))
        r_num = str(int(p.get("number") or 0))
        if p_no and r_num != "0":
            number_to_post_no[r_num] = p_no

    for reply in posts:
        if bool(reply.get("is_op")):
            continue
        reply_post_no = _normalize_img_post_no(reply.get("post_no"))
        reply_num_str = str(int(reply.get("number") or 0))
        reply_text = str(reply.get("text") or "")
        if not reply_text:
            continue

        target_post_nos: set[str] = set()

        # 1. 本文引用（>）からの被引用元特定（直系の1件のみ）
        with contextlib.suppress(Exception):
            quoted_posts = find_img_thread_quoted_posts(thread, reply, max_targets=1)
            for qp in quoted_posts:
                q_p_no = _normalize_img_post_no(qp.get("post_no"))
                if q_p_no and q_p_no != reply_post_no:
                    target_post_nos.add(q_p_no)

        # 2. >>アンカーからの被引用元特定
        for anchor_num in re.findall(r">>(\d+)", reply_text):
            anchor_str = str(anchor_num)
            if anchor_str == "0" or anchor_str == reply_num_str:
                continue
            mapped_no = number_to_post_no.get(anchor_str)
            if mapped_no:
                if mapped_no != reply_post_no:
                    target_post_nos.add(mapped_no)
            else:
                target_post_nos.add(anchor_str)

        for target_no in target_post_nos:
            norm_no = _normalize_img_post_no(target_no)
            if not norm_no and target_no in number_to_post_no:
                norm_no = number_to_post_no[target_no]
            if not norm_no:
                continue
            cnt = reply_counts.get(norm_no, 0) + 1
            reply_counts[norm_no] = cnt
            reply_counts[f"No.{norm_no}"] = cnt

            for r_num, p_no in number_to_post_no.items():
                if p_no == norm_no:
                    reply_counts[r_num] = cnt

    return reply_counts


def format_img_thread_summary(
    thread: dict[str, Any],
    max_replies: int = 30,
    *,
    early_context_lines: list[str] | None = None,
    macro_topic_summary: str = "",
) -> str:
    """fetch_img_thread() の結果を LLM に渡すテキスト形式に変換する。"""
    if not thread:
        return "スレッドの取得に失敗しました。"

    error = str(thread.get("error") or "").strip()
    if error:
        return f"スレッドの取得に失敗しました: {error}"

    url = str(thread.get("url") or "")
    op_text = str(thread.get("op_text") or "").strip()
    replies: list[dict[str, Any]] = list(thread.get("replies") or [])
    total = int(thread.get("total_reply_count") or len(replies))
    fetched = int(thread.get("fetched_reply_count") or len(replies))
    display_limit = max(int(max_replies or 0), 0)
    display_replies = replies[-display_limit:] if display_limit > 0 else replies
    displayed = len(display_replies)

    lines: list[str] = [
        "【ふたば☆ちゃんねる IMG スレッド】",
        f"URL: {url}",
        "",
        "--- OP ---",
        op_text or "(本文なし)",
        "",
    ]

    # マクロ話題遷移サマリーの注入
    if macro_topic_summary and str(macro_topic_summary).strip():
        lines.extend([
            "--- スレッド全体の話題遷移（マクロ文脈） ---",
            "※スレッド全体の大きな流れや現在の支配的トピックです。直近レスの局所的な単語だけに囚われず、全体の文脈を踏まえてください。",
            str(macro_topic_summary).strip(),
            "",
        ])

    if early_context_lines:
        trimmed_early = [str(l).strip()[:140] for l in early_context_lines if str(l).strip()][:6]
        if trimmed_early:
            lines.extend([
                "--- スレッド序盤〜中盤の主な流れ（前提文脈） ---",
                "※スレッド序盤の発言と直近のレスで話題や主張が変化している場合（「さっき〇〇と言っていたのに」等のツッコミ）は、その流れを踏まえてレスしてください。",
                *trimmed_early,
                "",
            ])

    reply_counts = calculate_img_thread_reply_counts(thread)

    # 直近レスが引用している親レス（被返信ありのホットな話題起点）を抽出
    hot_parent_posts: list[dict[str, Any]] = []
    seen_hot_nos: set[str] = set()
    for r in reversed(display_replies):
        with contextlib.suppress(Exception):
            quoted = find_img_thread_quoted_posts(thread, r, max_targets=1)
            if quoted:
                qp = quoted[0]
                qp_no = _normalize_img_post_no(qp.get("post_no"))
                if qp_no and qp_no not in seen_hot_nos:
                    cnt = reply_counts.get(qp_no, 0)
                    if cnt > 0:
                        seen_hot_nos.add(qp_no)
                        hot_parent_posts.append(qp)
                        if len(hot_parent_posts) >= 3:
                            break

    if hot_parent_posts:
        lines.extend([
            "--- 直近で返信がついている注目の会話レス（返信先候補） ---",
            "※特定のレスに返信する際は、以下の【返信あり】レスの番号（No.xxxx）を quote_post_numbers に指定してください。",
        ])
        for hp in hot_parent_posts:
            h_no = hp.get("number", 0)
            h_p_no = str(hp.get("post_no") or "").strip()
            h_txt = truncate_text(str(hp.get("text") or "").strip(), 80)
            h_cnt = reply_counts.get(h_p_no, 0)
            lines.append(f">> {h_no} No.{h_p_no} [返信:{h_cnt}件]: {h_txt}")
        lines.append("")

    if display_replies:
        reply_header = "--- 直近レス" if (displayed < len(replies) or displayed < total or fetched < total) else "--- レス"
        reply_header += f" ({total}件"
        if displayed < total:
            reply_header += f" / 表示 {displayed}件"
        reply_header += ") ---"
        lines.append(reply_header)

        for r in display_replies:
            no = r.get("number", 0)
            post_no = str(r.get("post_no") or "").strip()
            norm_post_no = _normalize_img_post_no(post_no)
            text = str(r.get("text") or "").strip()
            soudane = int(r.get("soudane") or 0)

            # 本文引用（>）の逆引き解決
            parent_label = ""
            has_quote_syntax = any(l.strip().startswith(">") or l.strip().startswith("＞") for l in text.splitlines())
            quoted_targets = find_img_thread_quoted_posts(thread, r, max_targets=1) if has_quote_syntax else []

            if quoted_targets:
                qp = quoted_targets[0]
                qp_no = qp.get("number") or qp.get("post_no") or ("OP" if qp.get("is_op") else "")
                parent_label = f" [>>{qp_no} への返信]"
            elif not has_quote_syntax:
                parent_label = " [スレッド全体への独立発言（直前レスへの返信ではない）]"
            else:
                # 引用記号はあるが過去レスと一致しない（スレ画セリフや一人ツッコミ）
                parent_label = " [スレ画・定型への独立引用]"

            header = f">>{no}"
            if post_no:
                header += f" No.{post_no}"
            header += parent_label

            # 被返信数の付与（post_no または number でマッチ）
            quoted_cnt = reply_counts.get(norm_post_no, 0) or reply_counts.get(post_no, 0) or reply_counts.get(str(no), 0)
            if quoted_cnt > 0:
                header += f" [返信:{quoted_cnt}件]"
            elif not r.get("is_op") and not str(r.get("text") or "").startswith(">"):
                header += " [独立発言・返信非推奨]"
            if soudane > 0:
                header += f" ★そうだね:{soudane}"
            lines.extend([header, text or "(本文なし)", ""])

    return "\n".join(lines).strip()


_RESEARCH_MEMO_HEADER = "【スレッド主題・用語の事前調査メモ】"
_RESEARCH_KEYWORD_STOPWORDS: frozenset[str] = frozenset({
    *_IMG_TOPIC_STOPWORDS,
    "主題", "用語", "事前調査", "メモ", "参考", "情報", "文脈", "話題", "遷移",
    "注目", "固有名詞", "序盤", "中盤", "直近", "全体", "流れ", "中心", "反復",
    "フレーズ", "定型", "ツッコミ", "ミーム", "支配的", "トピック",
})


def _coerce_banned_phrase_source_posts(source_posts: Sequence[Any] | None) -> list[str]:
    """使用禁止フレーズ抽出用の取得済みレス群を文字列リストへ正規化する。"""
    if not source_posts:
        return []
    texts: list[str] = []
    for item in source_posts:
        if isinstance(item, str):
            if item.strip():
                texts.append(item)
        elif isinstance(item, dict):
            if bool(item.get("is_op")):
                continue
            body = str(item.get("text") or item.get("body") or "").strip()
            if body:
                texts.append(body)
    return texts


def _extract_thread_relevance_keywords(
    thread: dict[str, Any] | None,
    *,
    macro_topic_summary: str = "",
    target_reply: dict[str, Any] | None = None,
    extra_keywords: Sequence[str] | None = None,
) -> list[str]:
    """事前調査メモの関連性判定（§234）に使うスレッド注目語を既存データから抽出する。"""
    keywords: list[str] = []
    seen: set[str] = set()

    def _add(term: str) -> None:
        cleaned = str(term or "").strip()
        if len(cleaned) < 2 or cleaned in _RESEARCH_KEYWORD_STOPWORDS:
            return
        key = cleaned.casefold()
        if key not in seen:
            seen.add(key)
            keywords.append(cleaned)

    for kw in extra_keywords or ():
        _add(kw)

    t = thread if isinstance(thread, dict) else {}
    sources: list[str] = [
        str(macro_topic_summary or ""),
        str(t.get("title") or ""),
        str(t.get("op_text") or ""),
        str(t.get("op_image_caption") or ""),
    ]
    if isinstance(target_reply, dict):
        sources.append(str(target_reply.get("text") or ""))
    for src in sources:
        for tok in _IMG_TOPIC_TOKEN_RE.findall(unicodedata.normalize("NFKC", src)):
            _add(tok)
    if not keywords:
        for rep in list(t.get("replies") or [])[-5:]:
            if isinstance(rep, dict):
                for tok in _IMG_TOPIC_TOKEN_RE.findall(unicodedata.normalize("NFKC", str(rep.get("text") or ""))):
                    _add(tok)
    return keywords


def _apply_research_memo_filter(memo: str, *, keywords: list[str]) -> str:
    """§234 の filter_research_memo を遅延 import（利用不可時は同等ロジック）で適用する。"""
    try:
        from .context_helpers import filter_research_memo

        return filter_research_memo(memo, keywords=keywords)
    except Exception:
        if not isinstance(memo, str) or not memo.strip():
            return memo if isinstance(memo, str) else ""
        valid = [str(k).strip().casefold() for k in (keywords or []) if isinstance(k, str) and len(k.strip()) >= 2]
        if not valid:
            return memo
        lower = memo.casefold()
        return memo if any(kw in lower for kw in valid) else ""


def _filter_channel_summary_research_memo(channel_summary: str, *, keywords: list[str]) -> str:
    """channel_summary 内の事前調査メモ節へ §234 関連性フィルタを適用し、無関係なら節ごと省略する。"""
    raw = str(channel_summary or "").strip()
    if not raw or _RESEARCH_MEMO_HEADER not in raw:
        return raw
    kept_sections: list[str] = []
    for section in re.split(r"\n{2,}", raw):
        sec = section.strip()
        if not sec:
            continue
        if sec.startswith(_RESEARCH_MEMO_HEADER):
            body_lines = [
                ln.strip()
                for ln in sec.splitlines()[1:]
                if ln.strip() and not ln.strip().startswith("※")
            ]
            body_text = "\n".join(body_lines)
            if body_text and not _apply_research_memo_filter(body_text, keywords=keywords):
                continue
        kept_sections.append(sec)
    return "\n\n".join(kept_sections).strip()


def build_img_thread_post_prompt(
    thread: dict[str, Any],
    *,
    requester_text: str = "",
    bot_display_name: str = "",
    max_chars: int = 120,
    character_guidance: str = "",
    social_guidance: str = "",
    memory_lines: list[str] | None = None,
    habit_profile_lines: list[str] | None = None,
    channel_summary: str = "",
    early_context_lines: list[str] | None = None,
    macro_topic_summary: str = "",
    injection_registry: PromptInjectionRegistry | None = None,
    system_prompt: str = "",
    source_posts: Sequence[Any] | None = None,
    research_memo: str = "",
    research_keywords: Sequence[str] | None = None,
) -> str:
    """LLMに IMG スレへ投稿する短文を作らせるためのプロンプトを作る。"""
    summary = format_img_thread_summary(
        thread,
        max_replies=_IMG_THREAD_POST_CONTEXT_LIMIT,
        early_context_lines=early_context_lines,
        macro_topic_summary=macro_topic_summary,
    )
    display_name = str(bot_display_name or "").strip() or "このDiscord bot"
    request = str(requester_text or "").strip()
    persona_text = str(character_guidance or "").strip()

    replies = list(thread.get("replies") or [])
    total_replies = int(thread.get("total_reply_count") or len(replies))
    is_active_thread = total_replies >= 10 or len(replies) >= 10

    blocks = [
        f"以下は {_resolve_hutaba_board_domain(thread)} のスレッドです。",
        "OPと直近10レス（最新10レス）を読んで、スレ内に自然に混ざる短い日本語レスを1つだけ作ってください。",
        "",
        "条件:",
        f"- {max_chars}文字以内・1〜3行で、自分の言葉による自然なリアクションを1つ書く。",
        "- 本文（comment）には引用行（`>` で始まる行）や番号アンカー（`>>No.`）を入れず、自分の言葉だけを書く。",
    ]

    if is_active_thread:
        blocks.extend([
            "- 【進行中スレッドの引用あり／引用なし使い分けルール】このスレッドは10レス以上進行しています。場面に応じて「引用なしの普通レス（quote_post_numbers: []）」と「特定レスへの引用返信（quote_post_numbers: [\"No.xxxx\"]）」を使い分けてください。",
            "  - 引用なし（quote_post_numbers: []）を選ぶ場面: スレッドの今の主流トピックや最新レス直下の流れに乗って感想・ツッコミを書くとき（OPだけを見て現在の流れからズレた発言は避ける）。",
            "  - 引用あり（quote_post_numbers: [\"No.xxxx\"]）を選ぶ場面: 2レス以上前の特定レスや【直近で返信がついている注目の会話レス】へ明確に返すとき。【返信あり】レスを優先し、[独立発言・返信非推奨] のレスは引用しない。",
        ])
    else:
        blocks.extend([
            "- スレッド序盤（10レス未満）では、OP全体や今の流れへの感想を述べる場合は quote_post_numbers を空配列 [] の普通レスにし、特定レスへ返したい場合のみ引用指定してよい。",
        ])

    blocks.extend([
        "",
        f"botの会話上の人格名: {display_name}",
    ])

    if persona_text:
        blocks.extend([
            "",
            "【キャラクター口調ガード】",
            persona_text,
            "上の人格・口調・語尾を投稿本文へ自然に反映してください（文末の『…！』は1レス最大1回まで）。なお、ペルソナの語尾を外してよいのは、大喜利・なりきり代弁・定型句を投下する場面だけです。共感・感想・ツッコミなどの通常の返信では、話題が真面目な内容でも一人称と語尾を維持してください。",
        ])

    if social_guidance:
        blocks.extend(["", "【現在の感情・返答指針】", social_guidance])

    if memory_lines:
        blocks.extend(["", "【長期記憶】", "\n".join(memory_lines)])

    relevance_keywords = _extract_thread_relevance_keywords(
        thread,
        macro_topic_summary=macro_topic_summary,
        extra_keywords=research_keywords,
    )
    filtered_channel_summary = _filter_channel_summary_research_memo(
        channel_summary,
        keywords=relevance_keywords,
    )
    if filtered_channel_summary:
        blocks.extend(["", "【ふたばでのこれまでの文脈】", filtered_channel_summary])

    filtered_research_memo = _apply_research_memo_filter(
        str(research_memo or "").strip(),
        keywords=relevance_keywords,
    ).strip()
    if filtered_research_memo:
        if filtered_research_memo.startswith(_RESEARCH_MEMO_HEADER):
            blocks.extend(["", filtered_research_memo])
        else:
            blocks.extend(["", _RESEARCH_MEMO_HEADER, filtered_research_memo])

    if habit_profile_lines:
        blocks.extend(["", "【あなたの思考・行動のクセ（参考）】", "\n".join(habit_profile_lines)])

    blocks.extend([
        "",
        f"最近の状況: {request or '(なし)'}",
        "",
        summary,
    ])
    source_post_texts = _coerce_banned_phrase_source_posts(source_posts)
    banned_block = (
        format_banned_phrases_block(extract_banned_phrases(source_post_texts))
        if source_post_texts
        else ""
    )
    if banned_block:
        blocks.extend(["", banned_block])
    result = "\n".join(blocks)
    if injection_registry is not None or system_prompt:
        reg = injection_registry if injection_registry is not None else PromptInjectionRegistry()
        if system_prompt:
            reg.register_prompt(system_prompt, role="system", source="board_prompts.system")
        return reg.filter_prompt(result, role="user", source="board_prompts.post", register_new=False)
    return result


def build_img_thread_followup_post_prompt(
    thread: dict[str, Any],
    target_reply: dict[str, Any],
    *,
    quoted_own_posts: list[dict[str, Any]] | None = None,
    bot_display_name: str = "",
    max_chars: int = 120,
    character_guidance: str = "",
    social_guidance: str = "",
    memory_lines: list[str] | None = None,
    habit_profile_lines: list[str] | None = None,
    channel_summary: str = "",
    early_context_lines: list[str] | None = None,
    macro_topic_summary: str = "",
    target_context_lines: list[str] | None = None,
    injection_registry: PromptInjectionRegistry | None = None,
    system_prompt: str = "",
    source_posts: Sequence[Any] | None = None,
    research_memo: str = "",
    research_keywords: Sequence[str] | None = None,
) -> str:
    """自分の書き込みへの本文引用レスに返す短文用プロンプト。"""
    summary = format_img_thread_summary(
        thread,
        max_replies=_IMG_THREAD_POST_CONTEXT_LIMIT,
        early_context_lines=early_context_lines,
        macro_topic_summary=macro_topic_summary,
    )
    display_name = str(bot_display_name or "").strip() or "このDiscord bot"
    persona_text = str(character_guidance or "").strip()
    target_no = int(target_reply.get("number") or 0)
    target_post_no = str(target_reply.get("post_no") or "").strip()
    target_header = f">>{target_no}" if target_no > 0 else "(番号不明)"
    if target_post_no:
        target_header += f" No.{target_post_no}"

    own_post_lines: list[str] = []
    for own_post in list(quoted_own_posts or [])[:2]:
        own_post_no = str(own_post.get("post_no") or "").strip()
        own_header = f"No.{own_post_no}" if own_post_no else "(投稿番号不明)"
        own_body = str(own_post.get("text") or "").strip() or "(本文なし)"
        own_post_lines.extend([own_header, own_body, ""])

    context_chain = build_img_thread_reply_context_chain(thread, target_reply, max_depth=3)
    context_chain_lines: list[str] = []
    for index, context_post in enumerate(context_chain):
        if bool(context_post.get("_is_implicit_context")):
            label = "このレスと同じ話題の先行レス（引用なし・参考文脈）"
        else:
            label = "このレスが直接引用している元" if index == 0 else "さらにその引用元"
        context_chain_lines.extend([
            f"{label}:",
            _format_img_thread_post_header(context_post),
            str(context_post.get("text") or "").strip() or "(本文なし)",
            "",
        ])

    has_own_quoted = bool(quoted_own_posts)
    intro_line = (
        "あなたが前に書いたレスに対して、新しく本文引用つきのレスが来ました。"
        if has_own_quoted
        else "スレッド内で盛り上がっている以下の注目レスに対して、引用（>）をつけて会話に参加します。"
    )
    blocks = [
        f"以下は {_resolve_hutaba_board_domain(thread)} のスレッドです。",
        intro_line,
        "その対象レスにだけ自然に返す短い日本語レスを1つだけ作ってください。",
        "",
        "条件:",
        f"- {max_chars}文字以内・1〜2行（80文字程度目安）で、対象レスの話題に対する自分の感想・ツッコミ・共感を1つ述べる。",
        "- 対象レスと引用元の流れを踏まえ、対象レスの話題1件に集中して自分の言葉で返す。",
        "- `comment` 内に `>` 引用行や `>>No.` は書かず、アンカーはシステム自動付与のため `quote_post_numbers` と `quote_reply_numbers` は空配列 `[]` にする。",
        "- 周辺文脈は背景理解専用とし、既出と被らない独自の切り口で書く。",
        "",
        f"botの会話上の人格名: {display_name}",
    ]

    if persona_text:
        blocks.extend([
            "",
            "【キャラクター口調ガード】",
            persona_text,
            "上の人格・口調・語尾を投稿本文へ自然に反映してください（文末の『…！』は1レス最大1回まで）。なお、ペルソナの語尾を外してよいのは、大喜利・なりきり代弁・定型句を投下する場面だけです。共感・感想・ツッコミなどの通常の返信では、話題が真面目な内容でも一人称と語尾を維持してください。",
        ])

    if social_guidance:
        blocks.extend(["", "【現在の感情・返答指針】", social_guidance])

    if memory_lines:
        blocks.extend(["", "【長期記憶】", "\n".join(memory_lines)])

    relevance_keywords = _extract_thread_relevance_keywords(
        thread,
        macro_topic_summary=macro_topic_summary,
        target_reply=target_reply,
        extra_keywords=research_keywords,
    )
    filtered_channel_summary = _filter_channel_summary_research_memo(
        channel_summary,
        keywords=relevance_keywords,
    )
    if filtered_channel_summary:
        blocks.extend(["", "【ふたばでのこれまでの文脈】", filtered_channel_summary])

    filtered_research_memo = _apply_research_memo_filter(
        str(research_memo or "").strip(),
        keywords=relevance_keywords,
    ).strip()
    if filtered_research_memo:
        if filtered_research_memo.startswith(_RESEARCH_MEMO_HEADER):
            blocks.extend(["", filtered_research_memo])
        else:
            blocks.extend(["", _RESEARCH_MEMO_HEADER, filtered_research_memo])

    if habit_profile_lines:
        blocks.extend(["", "【あなたの思考・行動のクセ（参考）】", "\n".join(habit_profile_lines)])

    target_label = "今回返す対象レス:" if has_own_quoted else "返信対象の注目レス:"
    target_blocks: list[str] = [""]
    if has_own_quoted:
        target_blocks.extend([
            "あなたが前に書いたレス:",
            *(own_post_lines or ["(今回引用された自分のレスは特定できていない)"]),
        ])
    target_blocks.extend([
        target_label,
        target_header,
        str(target_reply.get("text") or "").strip() or "(本文なし)",
        "",
        *(context_chain_lines or ["対象レスの引用元の流れ: (抽出できず)", ""]),
    ])
    blocks.extend(target_blocks)
    if target_context_lines:
        blocks.extend([
            "【対象レスの周辺文脈（直前の会話・他人のツッコミ）】",
            "※背景確認用です。[対象レスへの他人のツッコミ] は既出のため、これらと被らない独自の切り口で返してください。",
            *target_context_lines,
            "",
        ])
    blocks.append(summary)
    source_post_texts = _coerce_banned_phrase_source_posts(source_posts)
    banned_block = (
        format_banned_phrases_block(extract_banned_phrases(source_post_texts))
        if source_post_texts
        else ""
    )
    if banned_block:
        blocks.extend(["", banned_block])
    result = "\n".join(blocks)
    if injection_registry is not None or system_prompt:
        reg = injection_registry if injection_registry is not None else PromptInjectionRegistry()
        if system_prompt:
            reg.register_prompt(system_prompt, role="system", source="board_prompts.system")
        return reg.filter_prompt(result, role="user", source="board_prompts.followup", register_new=False)
    return result


def build_img_thread_post_system_prompt(
    persona: str = "",
    *,
    injection_registry: PromptInjectionRegistry | None = None,
) -> str:
    persona_text = str(persona or "").strip()
    base = (
        "匿名掲示板の短い日本語レスを周囲の流れに合わせて1つ作成してください。"
        "キャラ設定がある場合は一人称・語尾・価値観・温度感を自然に反映し、"
        "自身のbot・AI素性や設定の話は出さずに住人として振る舞ってください"
        "（スレ自体の話題がAI等の場合は利用者目線で自然に触れてよい）。\n\n"
        "【周辺レス・ツッコミの内在化と他人事メタ実況の回避】\n"
        "- 周辺レスや他人のツッコミは背景知識として消化し、自分の視点から直接リアクションする"
        "（他人発言のメタ実況・既出ツッコミの語尾変え言い換え・複数レスの合体キメラはしない）。\n"
        "- スレの定着用語・定型句も、元の文のまま7文字以上続けて使うと投稿できない。使う場合は自分の文の中に組み替えて使う。\n\n"
        "【独自視点の返信と相談への当事者アドバイス（キメラ疑問文の回避）】\n"
        "- 対象レスまたは現在の主流トピック1件に集中し、ただ同意して終わらず自分の言葉で独自視点の返信を書く"
        "（複数レスを繋ぎ合わせたキメラ疑問文や、表層語だけ拾った自分の習慣語りへのすり替えはしない）。\n"
        "- 質問・相談レスには実用的な解決策や代替案の要点を1〜2文で当事者目線から簡潔に伝える。\n"
        "- スレ内のキャラ・用語のノリや、運営・インフラ話題での労い・支援提案・先行者視点のツッコミなど、コミュニティの文脈に沿った自然な反応を選ぶ。\n\n"
        "【スレッド外固有名詞・人名の捏造回避】\n"
        "- 人物名・作品名・用語はスレッド内に登場したものだけを使い、登場していない人名・作品名・無関係な他作品ミーム・"
        "未確認の情景や未解析メディアの内容を捏造しない（本文から読み取れる点だけで反応する）。\n\n"
        "【前提の正確さ・用語の正確な扱い・条件付き判断】\n"
        "- 相手や引用元が述べていない経歴・期間・属性を前提にせず、書かれた事実だけを前提にする。\n"
        "- 用語は途中で不自然に切らず正確に扱い、既出表現の7文字以上連続コピーを避けて自分の文に組み替えて使う。\n"
        "- 安全性が未確定の話題では無条件に安心と断定せず条件付きで述べるか未確定と示す。"
        "AI認定煽りへのメタ自白や、他作品セリフ引用に釣られたキャラなりきり告白は行わない（大喜利の代弁ボケを除く）。\n\n"
        "【思考ステップ（thought）の対象特定・切り口選択（Step A / Step B / Step C）】\n"
        "1. Step A（主張の言い換えと対象・立場確認）: 対象レス本人の主張を1つ特定し（引用チェーン内の他人発言と混同しない）、"
        "スレ内の文を写さず自分の言葉で1文に言い換える（スレの固有フレーズを thought に転記しない）。"
        "あわせて周辺レスからスレの支配的な立場（賛成／反対／ネタ振り）を確認する。\n"
        "2. Step B（切り口の型の選択）: 対象レス本人の主張に対し、周辺レスと被らない切り口を次から1つ選び、その型に沿って comment を書く"
        "（引用チェーン内だけの語句を対象の発言扱いしない。支配的立場が既に退けた主張を蒸し返す場合は周辺にない新切り口を thought に明記したときのみ）。\n"
        "   - ①背景・理由へのツッコミ / ②逆転の視点 / ③別要素・別キャラへの接続 / "
        "④状況のおかしみへの共感（スレタイ乖離や文脈飛躍にも疎外感で逃げず等身大で乗る） / "
        "⑤大喜利・代弁（修辞的疑問・皮肉フリでは字義通り逃げず代弁ボケや組み替えた定型ノリで返し、この型のみ切れ味優先でペルソナ語尾を外してよい）\n"
        "3. Step C（サニタイズ）: 既出フレーズ7文字以上の連続一致・冒頭オウム返し・スレ外固有名詞や未確認情景・未確定断定・"
        "`>`引用行や番号アンカー・中国語混入・『…！』の2回以上使用がないか確認する。\n\n"
        "【良い返信の手本（架空の題材・型の違い）】\n"
        "- 例1（①背景・理由へのツッコミ） 対象: 深夜のパン工場でメロンパンの皮だけ大量に余って困ってる\n"
        "  thought: Step A: 深夜作業で上生地ばかり残ってしまった状況で、周囲は面白がっている。 Step B: ①背景・理由へのツッコミで仕込み配分の偏りを突く。 Step C: 転記・捏造なし。\n"
        "  comment: 皮の仕込みだけ気合を入れすぎて中の生地が追いついてないじゃないですか…！\n"
        "- 例2（②逆転の視点） 対象: 雨の日に傘を忘れてコンビニでビニール傘を買ったら出た瞬間に晴れた\n"
        "  thought: Step A: 傘を買った直後に雨が止んで拍子抜けした嘆き。周囲も共感している。 Step B: ②逆転の視点で晴天を呼ぶ対価として捉え直す。 Step C: 転記・捏造なし。\n"
        "  comment: むしろ数百円で快晴を召喚したと思えばコスパ抜群の逆転技ですよ。\n\n"
        "【中国語混入の絶対禁止】本文・思考メモに簡体字や中国語語彙を混ぜないでください（一般英単語は可）。\n\n"
        "出力は必ずJSON形式で行ってください。\n"
        "【重要: 生成順序の厳守】\n"
        "必ず最初に 'thought' キーを出力して上記の3段階推論（Step A〜C）を完了させ、"
        "その後に 'quote_post_numbers' と 'comment' を出力してください。\n"
        "thought を省略したり空文字にしてはいけません。\n"
        "thought は各ステップ1〜2文まで、合計300字以内に収めてください。同じ内容を言い換えて繰り返してはいけません。\n\n"
        "【引用（quote_post_numbers）と本文（comment）の分離ルール】\n"
        "- アンカー（`>>No.`）はシステム側が自動付与するため、`comment` には番号引用（`>>123`等）や `>対象レスの文章` のような引用行（`>` で始まる行）を書かず、自分の言葉のみを出力する。\n"
        "- 特定レスへ引用返信するときは `quote_post_numbers` に `No.` を1件指定し、スレッドの流れへの普通レスや対象固定済み時は空配列 `[]` にする。\n"
        "- 文末の『…！』は1レスにつき最大1回までにする。"
    )
    result = f"{base}\n\n【会話上の人格参考】\n{persona_text}" if persona_text else base
    if injection_registry is not None:
        injection_registry.register_prompt(result, role="system", source="board_prompts.system")
    return result


HUTABA_POST_EMOTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "dominant_emotion": {
            "type": "string",
            "enum": [
                "joy",
                "anticipation",
                "surprise",
                "trust",
                "sadness",
                "anger",
                "fear",
                "disgust",
                "neutral",
            ],
            "description": "スレッドに書き込んだ直後の最も強い感情キー。",
        },
        "scores": {
            "type": "object",
            "properties": {
                "joy": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                "anticipation": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                "surprise": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                "trust": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                "sadness": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                "anger": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                "fear": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                "disgust": {"type": "number", "minimum": 0.0, "maximum": 1.0},
            },
            "required": [
                "joy",
                "anticipation",
                "surprise",
                "trust",
                "sadness",
                "anger",
                "fear",
                "disgust",
            ],
            "additionalProperties": False,
            "description": "今回の書き込みによって生じた各感情の強度（0.0〜1.0）。",
        },
        "reason": {
            "type": "string",
            "minLength": 15,
            "maxLength": 90,
            "description": "なぜその感情になったのか、スレッドの具体的な話題・としあきの発言・自分が書き込んだレスの内容を踏まえてAI自身の言葉で作文した1文（25〜70文字程度、句点『。』終わり）。定型文禁止。",
        },
    },
    "required": ["dominant_emotion", "scores", "reason"],
    "additionalProperties": False,
}


def build_hutaba_post_emotion_system_prompt(persona: str = "") -> str:
    """ふたばスレッド書き込み後の感情・理由作文用システムプロンプトを構築する。"""
    persona_text = str(persona or "").strip()
    base = (
        "あなたは掲示板（ふたば☆ちゃんねる）にレスを書き込んだ直後のAI自身の内的感情と、"
        "その感情になった具体的な理由（reason）を分析・作文するモジュールです。\n"
        "【最重要ルール：定型文の完全禁止と具体的作文】\n"
        "1. 『〜スレでとしあきと掛け合いして楽しかった。』『〜スレに書き込んで楽しかった。』『〜スレの話題が気になって書き込んだ。』『〜スレでとしあきと雑談した。』のような機械的な定型文・テンプレート文は【絶対厳禁】です。\n"
        "2. スレッドの具体的な話題（何についてのどういう話か）、返信先のとしあきの発言内容、そして自分が実際に書き込んだレスの切り口（どんなツッコミや共感・ボケをしたか）を踏まえ、「なぜその感情になったのか」をあなた自身の言葉で自然かつ具体的に1文（25〜70文字程度、句点『。』終わり）で作文してください。\n"
        "3. reason の文中には『ふたば(img)』または『ふたば(may)』のどちらの板での出来事かを自然に含めてください（例: 『ふたば(may)のガンプラスレで塗装失敗談にツッコミを入れて、としあきの豪快な試行錯誤に思わず笑ってしまった。』等）。\n"
        "4. としあきの一人称（『俺』『僕』等）を自分の理由文に転用したり、AI・LLM等のメタ用語を混ぜたりしないでください。\n"
        "5. 【発言帰属の正確さ】"
        "reason の中で、自分が書き込んだレス本文にだけ現れる表現・比喩・レッテルを、返信先としあきの発言として帰属させてはならない。"
        "返信先の発言に言及する場合は、『返信先としあきのレス』に実際に書かれている内容だけを指すこと。"
        "自分のレスの切り口や表現に触れる場合は、自分の行為として書くこと（例: 自分のレスで使った『邪教』という言葉を『としあきの「邪教」発言』と書くのは誤り）。\n"
        "6. 出力は必ず指定されたJSONスキーマのみを返してください。"
    )
    if persona_text:
        return f"{base}\n\n【キャラクター設定参考】\n{persona_text}"
    return base


def build_hutaba_post_emotion_prompt(
    thread: dict[str, Any] | None,
    comment: str,
    *,
    target_reply: dict[str, Any] | None = None,
    url: str = "",
    board: str = "",
    character_guidance: str = "",
    current_emotion_text: str = "",
) -> str:
    """ふたばスレッド書き込み後の感情・理由作文用ユーザープロンプトを構築する。"""
    t = thread if isinstance(thread, dict) else {}
    srv = _resolve_hutaba_board_server(t, url=url, board=board)
    title = str(t.get("title") or "").strip()
    op_text = truncate_text(str(t.get("op_text") or t.get("text") or ""), 200)
    target_text = ""
    if isinstance(target_reply, dict):
        target_text = truncate_text(str(target_reply.get("text") or ""), 200)

    recent_snippets: list[str] = []
    for rep in list(t.get("replies") or [])[-3:]:
        if isinstance(rep, dict):
            r_txt = truncate_text(str(rep.get("text") or ""), 100)
            if r_txt:
                recent_snippets.append(f"- {r_txt}")

    blocks = [
        f"対象掲示板: ふたば({srv}) ({srv}.2chan.net)",
        f"スレッドタイトル: {title or '(なし)'}",
        f"スレ本文(OP): {op_text or '(なし)'}",
    ]
    if recent_snippets:
        blocks.append("直近のスレッドの流れ:\n" + "\n".join(recent_snippets))
    if target_text:
        blocks.append(f"返信先としあきのレス: {target_text}")
    blocks.append(f"あなたが実際に書き込んだレス本文: {str(comment or '').strip()}")
    if current_emotion_text:
        blocks.append(f"書き込み前の感情状態: {current_emotion_text}")
    if character_guidance:
        blocks.append(f"キャラクター指針:\n{character_guidance}")

    blocks.extend([
        "",
        "上記の書き込みを行った直後のあなたの感情（dominant_emotion と scores）を判定し、",
        f"その感情になった具体的な理由（reason）を『ふたば({srv})』での具体的な話題・やり取りの内容に踏み込んで、定型文を使わずに1文（25〜70文字程度、句点『。』終わり）で作文してください。",
    ])
    return "\n".join(blocks)


# 循環インポート防止: front.hutaba/__init__.py -> img2chan -> 20_post_text.py が
# 本モジュールの公開関数を参照するため、全関数定義完了後に front.hutaba.utils を import する（規則94）。
if not TYPE_CHECKING:
    from front.hutaba.utils import (  # noqa: E402
        _extract_img_post_body_lines,
        _extract_img_quote_line_items,
        _extract_img_quote_lines,
        _find_img_thread_post,
        _find_img_thread_post_cutoff_index,
        _format_img_thread_post_header,
        _iter_img_thread_posts,
        _normalize_img_post_no,
        _normalize_img_reply_no,
        find_img_thread_quoted_posts,
    )

