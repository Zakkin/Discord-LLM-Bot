"""送信ゲート補助関数群（mock.patch 非依存ヘルパー・教訓キャッシュ・観測フック、§198）。"""
from __future__ import annotations

import difflib
import importlib
import inspect
import random
import re
import time
import unicodedata
from typing import Any, Awaitable, Callable, Iterable, Sequence

from lib.config_utils import cfg_int as _lib_cfg_int
from ollama_bot.ollama_chat_.ollama_chat_helpers import (
    channel_id,
    recent_context_items,
)
import front.discord.turn_budget as _turn_budget_mod
from front.discord.turn_budget import (
    get_turn_budget_snapshot,
    turn_budget_skips_recorded,
)
from front.discord.reply.reply_core_common import cfg, log

_ORIG_TURN_BUDGET_SKIPS_RECORDED = turn_budget_skips_recorded
_ORIG_GET_TURN_BUDGET_SNAPSHOT = get_turn_budget_snapshot

NEAR_DUPLICATE_PREVIOUS_RATIO_THRESHOLD = 0.9
_DEFAULT_SEND_GATE_TEXT_FALLBACK = "今のはうまく返せなかった。もう一回言ってくれ。"
_CFG_UNSET_SENTINEL = object()
_HUMAN_OVERLAP_MIN_CHARS = 8
_HUMAN_OVERLAP_THRESHOLD = 0.70
_RECENT_HUMAN_TEXTS_DEFAULT_LIMIT = 10
_DEFAULT_OVERLONG_MAX_SENTENCES = 8
_DEFAULT_OVERLONG_MIN_CHARS = 500
_SYSTEM_MEMO_PREFIXES: tuple[str, ...] = ("System:", "(内心のメモ", "（内心のメモ")
_CONTEXT_TIME_PREFIX_RE = re.compile(r"^(?:\[\d{1,2}:\d{2}(?::\d{2})?\]\s*)+")
_BOT_REACTION_SUFFIX_RE = re.compile(r"\s*\[Botリアクション:[^\]]*\]\s*$")
_ASSISTANT_ACTION_LINE_RE = re.compile(
    r"^(?:\[\d{1,2}:\d{2}(?::\d{2})?\]\s*)?Assistant:\s*（『"
)
_ATTACHED_IMAGE_ANALYSIS_RE = re.compile(
    r"添付画像\d+の解析内容:\s*\n(.*?)(?=\n\n(?:添付(?:画像|音声|動画)\d+の(?:解析内容|文字起こし):|リンク要約:)|\Z)",
    re.DOTALL,
)

_LESSONS_MODULE_PATH = "harness.agent.prompt_parser.prompt_manager.lessons"
_LESSONS_INSPECTION_SCOPE = "discord_reply"
_DEFAULT_INSPECTION_LESSONS_CACHE_TTL_SEC = 600.0
_INSPECTION_LESSONS_CACHE: dict[str, tuple[float, str]] = {}

try:
    from harness.agent.prompt_parser.parser.validation import (
        _normalize_sentence_for_repeat,
        _split_sentences_preserve_endings,
        find_repeated_reply_sentence,
    )
except ImportError:
    def _split_sentences_preserve_endings(text: str) -> list[str]:
        raw = str(text or "")
        if not raw.strip():
            return []
        sentences: list[str] = []
        start, quote_depth, i, n = 0, 0, 0, len(raw)
        while i < n:
            ch = raw[i]
            if ch in ("「", "『"):
                quote_depth += 1
            elif ch in ("」", "』"):
                quote_depth = max(0, quote_depth - 1)
            elif ch == "\n":
                quote_depth = 0
                while i + 1 < n and raw[i + 1] == "\n":
                    i += 1
                part = raw[start : i + 1].strip()
                if part:
                    sentences.append(part)
                start = i + 1
            elif quote_depth == 0 and ch in ("。", "．", "！", "？", "!", "?"):
                while i + 1 < n and raw[i + 1] in ("。", "．", "！", "？", "!", "?"):
                    i += 1
                part = raw[start : i + 1].strip()
                if part:
                    sentences.append(part)
                start = i + 1
            i += 1
        tail = raw[start:].strip()
        if tail:
            sentences.append(tail)
        return sentences

    def _normalize_sentence_for_repeat(sentence: str) -> str:
        text = unicodedata.normalize("NFKC", str(sentence or ""))
        return "".join(
            ch.lower()
            for ch in text
            if not ch.isspace()
            and ch not in ("\u200d", "\ufe0e", "\ufe0f")
            and unicodedata.category(ch)[0] not in ("P", "S", "Z", "C")
        )

    def find_repeated_reply_sentence(
        recent_texts: Iterable[str] | None,
        candidate: str | None,
        *,
        min_chars: int = 10,
        threshold: float = 0.85,
    ) -> str | None:
        cand_raw = str(candidate or "").strip()
        if not cand_raw or not recent_texts:
            return None
        recent_list = [recent_texts] if isinstance(recent_texts, str) else list(recent_texts)
        recent_norms = [
            norm
            for r in recent_list
            if str(r or "").strip()
            for s in _split_sentences_preserve_endings(str(r).strip())
            if (norm := _normalize_sentence_for_repeat(s))
        ]
        if not recent_norms:
            return None
        for c_sent in _split_sentences_preserve_endings(cand_raw):
            c_norm = _normalize_sentence_for_repeat(c_sent)
            if len(c_norm) < min_chars:
                continue
            for r_norm in recent_norms:
                if difflib.SequenceMatcher(None, r_norm, c_norm).ratio() >= threshold:
                    return c_sent
        return None


def _extract_image_descriptions_from_analysis(text: str | None) -> list[str]:
    """build_message_media_context が生成した添付画像解析テキストから説明文を抽出する。"""
    raw = str(text or "")
    if "添付画像" not in raw or "の解析内容:" not in raw:
        return []
    return [
        m.group(1).strip()
        for m in _ATTACHED_IMAGE_ANALYSIS_RE.finditer(raw)
        if m.group(1) and m.group(1).strip()
    ]


def _resolve_trigger_image_caption(
    *,
    message: Any = None,
    runtime: Any = None,
    user_text: str = "",
) -> str:
    """トリガー発言の画像キャプションを runtime / メモリキャッシュ / user_text から解決する（§153）。"""
    media = getattr(runtime, "media", None) if runtime is not None else None
    analysis_text = getattr(media, "analysis_text", None) if media is not None else None
    descs = _extract_image_descriptions_from_analysis(analysis_text)
    if descs:
        return " / ".join(descs)

    for cand_msg in (getattr(runtime, "message", None) if runtime is not None else None, message):
        mid = getattr(cand_msg, "id", None) if cand_msg is not None else None
        if isinstance(mid, int):
            try:
                from front.discord.common.message_media import get_cached_image_caption
                cached = get_cached_image_caption(mid)
                if cached and str(cached).strip():
                    return str(cached).strip()
            except Exception:
                pass

    user_descs = _extract_image_descriptions_from_analysis(user_text)
    if user_descs:
        return " / ".join(user_descs)
    return ""


def _append_trigger_image_caption_line(
    ctx_lines: list[str],
    *,
    message: Any = None,
    runtime: Any = None,
    user_text: str = "",
    speaker: str = "",
) -> list[str]:
    """トリガー発言に画像キャプションがあり文脈行に未収録なら、[画像内容: ...] 行を末尾へ補完する（§153）。"""
    caption = _resolve_trigger_image_caption(message=message, runtime=runtime, user_text=user_text)
    if not caption:
        return ctx_lines
    clean_caption = re.sub(r"\s+", " ", caption).replace("]", "］").strip()
    if not clean_caption:
        return ctx_lines
    joined_existing = "\n".join(str(line or "") for line in ctx_lines)
    if clean_caption in joined_existing:
        return ctx_lines
    orig_text = str(getattr(runtime, "original_user_text", "") or "").strip() if runtime is not None else ""
    if not orig_text and user_text:
        orig_text = str(user_text).split("\n\nメディア補足:", 1)[0].strip()
        if orig_text.startswith("添付画像") and "の解析内容:" in orig_text:
            orig_text = ""
    orig_single = re.sub(r"\s+", " ", orig_text).strip()[:120]
    spk = str(speaker or "").strip()
    if spk:
        body = f"{orig_single} [画像内容: {clean_caption}]" if orig_single else f"[画像] [画像内容: {clean_caption}]"
        line = f"{spk}: {body}"
    else:
        line = f"System: [画像内容: {clean_caption}]"
    return [*ctx_lines, line]


def _is_turn_budget_skips_recorded() -> bool:
    fn = (
        turn_budget_skips_recorded
        if turn_budget_skips_recorded is not _ORIG_TURN_BUDGET_SKIPS_RECORDED
        else getattr(_turn_budget_mod, "turn_budget_skips_recorded", turn_budget_skips_recorded)
    )
    return bool(fn())


def _get_turn_elapsed_sec(gate_perf_started_at: float | None = None) -> float:
    """ターン予算モジュールから現在ターンの経過秒数を取得する（取得不可時はゲート開始時刻から代用）。"""
    fn = (
        get_turn_budget_snapshot
        if get_turn_budget_snapshot is not _ORIG_GET_TURN_BUDGET_SNAPSHOT
        else getattr(_turn_budget_mod, "get_turn_budget_snapshot", get_turn_budget_snapshot)
    )
    try:
        snapshot = fn()
        if isinstance(snapshot, tuple) and len(snapshot) >= 1:
            elapsed = float(snapshot[0])
            if elapsed > 0.0:
                return elapsed
            started_var = getattr(_turn_budget_mod, "_TURN_BUDGET_STARTED_AT", None)
            if started_var is None or started_var.get() is None:
                if gate_perf_started_at is not None:
                    return max(0.0, time.perf_counter() - gate_perf_started_at)
            return max(0.0, elapsed)
    except Exception:
        pass
    if gate_perf_started_at is not None:
        return max(0.0, time.perf_counter() - gate_perf_started_at)
    return 0.0


def _check_budget_reply_unsendable(
    reply_text: str,
    previous_reply_text: str,
) -> tuple[bool, bool, float]:
    """予算超過時の違反候補が送信不能（空・直前送信文とほぼ同一）かを判定する（§87）。

    Returns:
        (unsendable, near_duplicate_previous, similarity_ratio)
    """
    cand = str(reply_text or "").strip()
    if not cand:
        return True, False, 0.0
    prev = str(previous_reply_text or "").strip()
    if not prev:
        return False, False, 0.0
    ratio = difflib.SequenceMatcher(None, cand, prev).ratio()
    if ratio >= NEAR_DUPLICATE_PREVIOUS_RATIO_THRESHOLD:
        return True, True, ratio
    return False, False, ratio


def _select_fallback_from_raw(raw: Any) -> str:
    if raw is _CFG_UNSET_SENTINEL:
        return str(_DEFAULT_SEND_GATE_TEXT_FALLBACK or "").strip()
    if isinstance(raw, (list, tuple)):
        candidates = [str(item).strip() for item in raw if str(item or "").strip()]
        return random.choice(candidates) if candidates else ""
    return str(raw or "").strip()


def _extract_cache_item_body_text(item: dict[str, Any]) -> str:
    """文脈キャッシュ項目から発言本文のみを抽出する（§116）。"""
    raw_content = item.get("content")
    if isinstance(raw_content, str) and raw_content.strip():
        return raw_content.strip()
    raw_line = str(item.get("line") or "").strip()
    if not raw_line:
        return ""
    body_lines = [
        ln for ln in raw_line.splitlines()
        if ln.strip() and not _ASSISTANT_ACTION_LINE_RE.match(ln.strip())
    ]
    if not body_lines:
        return ""
    first = _CONTEXT_TIME_PREFIX_RE.sub("", body_lines[0].strip())
    if ": " in first:
        first = first.split(": ", 1)[1].strip()
    elif ":" in first:
        first = first.split(":", 1)[1].strip()
    first = _BOT_REACTION_SUFFIX_RE.sub("", first).strip()
    if len(body_lines) > 1:
        rest = [
            _BOT_REACTION_SUFFIX_RE.sub("", ln.strip()).strip()
            for ln in body_lines[1:]
        ]
        rest = [r for r in rest if r]
        if rest:
            return "\n".join([first, *rest]).strip()
    return first


def _is_assistant_or_system_cache_item(
    item: dict[str, Any],
    *,
    bot_user_id: int | None,
) -> bool:
    """キャッシュ項目が Bot 自身の発言または System 内部メモであれば True を返す（§116）。"""
    if bot_user_id is not None and item.get("author_id") == bot_user_id:
        return True
    role = str(item.get("role") or "").strip().lower()
    if role in ("assistant", "system"):
        return True
    name = str(item.get("name") or "").strip().lower()
    if name in ("assistant", "system"):
        return True
    raw_line = str(item.get("line") or "").strip()
    line_no_ts = _CONTEXT_TIME_PREFIX_RE.sub("", raw_line)
    return line_no_ts.startswith(_SYSTEM_MEMO_PREFIXES) or line_no_ts.startswith("Assistant:")


async def _find_recent_human_message_texts(
    message: Any = None,
    *,
    bot_user_id: int | None = None,
    cache: dict[int, Any] | None = None,
    context_lines: Sequence[str] | None = None,
    bot_name: str | None = None,
    limit: int = _RECENT_HUMAN_TEXTS_DEFAULT_LIMIT,
    max_age_sec: float | None = None,
) -> list[str]:
    """手元の文脈キャッシュ／既取得文脈行から Bot 自身以外の直近発言本文を最大 limit 件（既定10件）収集する（§116）。

    追加の Discord API 呼び出し（channel.history）は発行せず、データが手元に無い場合は空リストを返す（fail-open）。
    """
    if limit <= 0:
        return []

    results: list[str] = []
    try:
        eff_max_age = (
            max(float(max_age_sec), 0.0)
            if max_age_sec is not None
            else max(float(cfg("CONTEXT_MAX_AGE_SEC", 900.0) or 900.0), 0.0)
        )
        cid = channel_id(message) if message is not None else None
        if cid is not None and isinstance(cache, dict):
            items = recent_context_items(
                cache,
                cid,
                before_message=message,
                max_age_sec=eff_max_age,
            )
            for item in reversed(items):
                if not isinstance(item, dict):
                    continue
                if _is_assistant_or_system_cache_item(item, bot_user_id=bot_user_id):
                    continue
                text = _extract_cache_item_body_text(item)
                if not text:
                    continue
                results.append(text)
                if len(results) >= limit:
                    return results

        if results or not context_lines:
            return results

        bot_names_lower = {"assistant", "system"}
        if bot_name and str(bot_name).strip():
            bot_names_lower.add(str(bot_name).strip().lower())
        for raw_line in reversed(list(context_lines)):
            line_str = str(raw_line or "").strip()
            if not line_str:
                continue
            first_line = _CONTEXT_TIME_PREFIX_RE.sub("", line_str.splitlines()[0].strip())
            if first_line.startswith(_SYSTEM_MEMO_PREFIXES) or ":" not in first_line:
                continue
            spk_part, body_part = first_line.split(":", 1)
            spk_clean = re.sub(r"\s*(?:\([^)]*\)|\[[^\]]*\])\s*$", "", spk_part).strip()
            if not spk_clean or spk_clean.lower() in bot_names_lower:
                continue
            body_clean = _BOT_REACTION_SUFFIX_RE.sub("", body_part).strip()
            if body_clean:
                results.append(body_clean)
                if len(results) >= limit:
                    break
    except Exception as e:
        log.debug("recent human message collection skipped (fail-open): %r", e)
        return []

    return results


def _build_semantic_deliberation_note(
    *,
    violation_reason: str,
    insp: dict[str, bool],
    recent_events_data: list[dict[str, Any]] | None,
) -> str:
    """意味検査違反時の再生成用再考注記を組み立てる。"""
    if insp.get("actor_mismatch"):
        ev_quote = ""
        if recent_events_data:
            ev_lines = [
                f"- {ev.get('actor', '不明')} が {ev.get('action', '')}"
                for ev in recent_events_data[-3:]
            ]
            ev_quote = "\n【出来事メモ】:\n" + "\n".join(ev_lines)
        return (
            f"\n\n[再考注記: 直前の返信候補は行為者の取り違え（{violation_reason}）が検知されたため破棄されました。"
            f"{ev_quote}\n"
            "行為者は出来事メモの通りにすること。確信が持てない場合は行為者の名を出さずに出来事だけに触れること。短く簡潔に返信してください。]"
        )
    if insp.get("subject_swap") or insp.get("self_projection") or insp.get("incoherent"):
        return (
            f"\n\n[再考注記: 直前の返信候補は主語・立場の取り違え、自己投影、または文脈不整合（{violation_reason}）が検知されたため破棄されました。"
            "他者の状況や疎外感を自分のこととして混同せず、対象発言と因果関係の繋がらない文を付け足さないでください。"
            "最新の対象メッセージの内容のみに対して、自然で簡潔な1〜2文で返信してください。]"
        )
    return (
        f"\n\n[再考注記: 直前の返信候補はユーザーの指摘や前提と矛盾（{violation_reason}）していたため破棄されました。"
        "ユーザーの発言を受け止め、否定された前提を繰り返さず、短く簡潔に返信してください。]"
    )


def _build_deviation_deliberation_note() -> str:
    """キャラクター逸脱検知時の再生成用再考注記を組み立てる（§81）。"""
    return (
        "\n\n[再考注記: 直前の返信候補はキャラクター設定から逸脱した表現"
        "（乱暴な二人称「お前」「あんた」等・暴言・攻撃的な語尾・不自然な対話拒絶）が含まれていたため破棄されました。"
        "相手を乱暴な二人称や暴言で呼ばず、設定された一人称・口調・キャラクター性を厳格に維持して、"
        "同じ会話の流れで自然に短く返信してください。]"
    )


def _find_human_sentence_overlap(
    candidate: str | None,
    human_texts: Sequence[str] | None,
) -> str | None:
    """他参加者の直近発言と文単位で重複する候補文を返す（§116）。無ければ None。"""
    if not candidate or not human_texts:
        return None
    return find_repeated_reply_sentence(
        human_texts,
        candidate,
        min_chars=_HUMAN_OVERLAP_MIN_CHARS,
        threshold=_HUMAN_OVERLAP_THRESHOLD,
    )


def _count_reply_sentences(text: str | None) -> int:
    """§103 と同じ文分割区切りで候補本文の実質文数を返す（§116）。"""
    stripped = str(text or "").strip()
    if not stripped:
        return 0
    return sum(
        1
        for sent in _split_sentences_preserve_endings(stripped)
        if _normalize_sentence_for_repeat(sent)
    )


def _check_overlong_essay_reply(
    candidate: str | None,
    *,
    max_sentences: int | None = None,
    min_chars: int | None = None,
) -> str | None:
    """候補本文が長文エッセイ（既定8文以上かつ500文字以上）なら理由文字列を返す（§116）。"""
    stripped = str(candidate or "").strip()
    if not stripped:
        return None
    eff_max_sentences = (
        max(1, int(max_sentences))
        if max_sentences is not None
        else max(1, _lib_cfg_int("REPLY_OVERLONG_GUARD_MAX_SENTENCES", _DEFAULT_OVERLONG_MAX_SENTENCES))
    )
    eff_min_chars = (
        max(1, int(min_chars))
        if min_chars is not None
        else max(1, _lib_cfg_int("REPLY_OVERLONG_GUARD_MIN_CHARS", _DEFAULT_OVERLONG_MIN_CHARS))
    )
    char_count = len(stripped)
    if char_count < eff_min_chars:
        return None
    sent_count = _count_reply_sentences(stripped)
    if sent_count >= eff_max_sentences:
        return f"overlong_essay(sentences={sent_count},chars={char_count})"
    return None


def _build_human_overlap_deliberation_note(violation_reason: str = "") -> str:
    """他参加者の発言との文単位重複検知時の再生成用再考注記を組み立てる（§116）。"""
    detail = f"（{violation_reason}）" if violation_reason else ""
    return (
        f"\n\n[再考注記: 直前の返信候補は、チャンネル内の他の参加者が既に言った内容と"
        f"文単位で重複していたため破棄されました{detail}。"
        "他の参加者の発言を言い換えて繰り返すのではなく、別の切り口や新しい反応で短く自然に返信してください。]"
    )


def _build_overlong_essay_deliberation_note(violation_reason: str = "") -> str:
    """長文エッセイ検知時の再生成用再考注記を組み立てる（§116）。"""
    detail = f"（{violation_reason}）" if violation_reason else ""
    return (
        f"\n\n[再考注記: 直前の返信候補は文数・文字数が長すぎる総括エッセイになっていたため破棄されました{detail}。"
        "要点を絞って2〜4文程度の自然な会話調で簡潔に返信してください。]"
    )


async def _invoke_regenerate_fn(
    regenerate_fn: Callable[..., Awaitable[str]],
    delib_correction: str,
) -> str:
    try:
        sig = inspect.signature(regenerate_fn)
        params = list(sig.parameters.values())
        accepts_positional = any(
            p.kind in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.VAR_POSITIONAL,
            )
            for p in params
        )
        accepts_kw_delib = any(
            p.kind == inspect.Parameter.KEYWORD_ONLY and p.name == "delib_correction"
            for p in params
        )
    except (ValueError, TypeError):
        accepts_positional = True
        accepts_kw_delib = False

    raw_res: Any
    if accepts_positional:
        raw_res = regenerate_fn(delib_correction)
    elif accepts_kw_delib:
        raw_res = regenerate_fn(delib_correction=delib_correction)
    else:
        raw_res = regenerate_fn()
    if inspect.isawaitable(raw_res):
        raw_res = await raw_res
    return str(raw_res or "")


def _log_send_gate(
    *,
    path: str,
    inspected: bool,
    needs_check: bool,
    flags: Sequence[str],
    action: str,
    budget_exceeded: bool = False,
    near_duplicate_previous: bool = False,
) -> None:
    flags_str = ",".join(flags) if flags else "none"
    if budget_exceeded:
        if near_duplicate_previous:
            log.warning(
                "[SEND_GATE] path=%s inspected=%s needs_check=%s flags=%s action=%s budget_exceeded=True near_duplicate_previous=True",
                path,
                inspected,
                needs_check,
                flags_str,
                action,
            )
        else:
            log.warning(
                "[SEND_GATE] path=%s inspected=%s needs_check=%s flags=%s action=%s budget_exceeded=True",
                path,
                inspected,
                needs_check,
                flags_str,
                action,
            )
    elif action in ("adopted_violation", "text_fallback", "error_fail_open"):
        log.warning(
            "[SEND_GATE] path=%s inspected=%s needs_check=%s flags=%s action=%s",
            path,
            inspected,
            needs_check,
            flags_str,
            action,
        )
    else:
        log.info(
            "[SEND_GATE] path=%s inspected=%s needs_check=%s flags=%s action=%s",
            path,
            inspected,
            needs_check,
            flags_str,
            action,
        )


def _reply_shape_observer(context: Any) -> None:
    """返信の形（行数・文字数）の逸脱を観測する（遮断しない）。"""
    text = str(context.text or "")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(lines) > 5 or len(text) > 400:
        log.warning(
            "[discord-hooks] reply_shape_observer: lines=%d chars=%d (soft contract: <=5 lines, <=400 chars)",
            len(lines), len(text),
        )
    return None


def clear_inspection_lessons_cache() -> None:
    """意味検査向け教訓 TTL キャッシュをクリアする（§164）。"""
    _INSPECTION_LESSONS_CACHE.clear()


def _resolve_lessons_fns() -> tuple[Callable[..., Any] | None, Callable[..., Any] | None]:
    """共有モジュール（§162: lessons.py）の関数を解決する（不可用時は fail-open で None）。"""
    try:
        mod = importlib.import_module(_LESSONS_MODULE_PATH)
    except Exception:
        return None, None
    fetch_fn = getattr(mod, "fetch_active_lessons", None)
    build_fn = getattr(mod, "build_lessons_block", None)
    if not callable(fetch_fn) or not callable(build_fn):
        return None, None
    return fetch_fn, build_fn


async def _call_fetch_active_lessons(
    fetch_fn: Callable[..., Any],
    store: Any,
    *,
    persona: str,
    scope: str,
) -> Any:
    """fetch_active_lessons を位置/キーワード・sync/async の差を吸収して呼び出す。"""
    call_kwargs: dict[str, Any] = {"persona": persona, "scope": scope}
    pass_store_positional = True
    try:
        params = inspect.signature(fetch_fn).parameters
        if "store" in params and params["store"].kind == inspect.Parameter.KEYWORD_ONLY:
            call_kwargs["store"] = store
            pass_store_positional = False
        elif "memory_store" in params and params["memory_store"].kind == inspect.Parameter.KEYWORD_ONLY:
            call_kwargs["memory_store"] = store
            pass_store_positional = False
    except (ValueError, TypeError):
        pass
    res = fetch_fn(store, **call_kwargs) if pass_store_positional else fetch_fn(**call_kwargs)
    if inspect.isawaitable(res):
        res = await res
    return res


def _call_build_lessons_block(build_fn: Callable[..., Any], lessons: Any) -> Any:
    """build_lessons_block を位置/キーワードの差を吸収して呼び出す。"""
    try:
        params = inspect.signature(build_fn).parameters
        if "lessons" in params and params["lessons"].kind == inspect.Parameter.KEYWORD_ONLY:
            return build_fn(lessons=lessons)
    except (ValueError, TypeError):
        pass
    return build_fn(lessons)


__all__ = [
    "NEAR_DUPLICATE_PREVIOUS_RATIO_THRESHOLD",
    "_DEFAULT_SEND_GATE_TEXT_FALLBACK",
    "_CFG_UNSET_SENTINEL",
    "_HUMAN_OVERLAP_MIN_CHARS",
    "_HUMAN_OVERLAP_THRESHOLD",
    "_RECENT_HUMAN_TEXTS_DEFAULT_LIMIT",
    "_DEFAULT_OVERLONG_MAX_SENTENCES",
    "_DEFAULT_OVERLONG_MIN_CHARS",
    "_SYSTEM_MEMO_PREFIXES",
    "_CONTEXT_TIME_PREFIX_RE",
    "_BOT_REACTION_SUFFIX_RE",
    "_ASSISTANT_ACTION_LINE_RE",
    "_ATTACHED_IMAGE_ANALYSIS_RE",
    "_LESSONS_MODULE_PATH",
    "_LESSONS_INSPECTION_SCOPE",
    "_DEFAULT_INSPECTION_LESSONS_CACHE_TTL_SEC",
    "_INSPECTION_LESSONS_CACHE",
    "_normalize_sentence_for_repeat",
    "_split_sentences_preserve_endings",
    "find_repeated_reply_sentence",
    "_extract_image_descriptions_from_analysis",
    "_resolve_trigger_image_caption",
    "_append_trigger_image_caption_line",
    "_is_turn_budget_skips_recorded",
    "_get_turn_elapsed_sec",
    "_check_budget_reply_unsendable",
    "_select_fallback_from_raw",
    "_extract_cache_item_body_text",
    "_is_assistant_or_system_cache_item",
    "_find_recent_human_message_texts",
    "_build_semantic_deliberation_note",
    "_build_deviation_deliberation_note",
    "_find_human_sentence_overlap",
    "_count_reply_sentences",
    "_check_overlong_essay_reply",
    "_build_human_overlap_deliberation_note",
    "_build_overlong_essay_deliberation_note",
    "_invoke_regenerate_fn",
    "_log_send_gate",
    "_reply_shape_observer",
    "clear_inspection_lessons_cache",
    "_resolve_lessons_fns",
    "_call_fetch_active_lessons",
    "_call_build_lessons_block",
]
