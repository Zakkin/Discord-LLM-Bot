"""img.2chan.netのそうだね反応を学習メモへ変換するMixin。
LLM呼び出しの直列化と、高評価レスから安全に記憶へ保存する処理を担当します。
"""
from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
import inspect
import json
import math
import re
import time
from typing import TYPE_CHECKING, Any

try:
    from ollama_bot.common.discord_helpers import channel_id
except ImportError:  # pragma: no cover - discord.py 未導入環境での import スモーク用フォールバック
    def channel_id(message: Any) -> int | None:
        return getattr(getattr(message, "channel", None), "id", None)

from ollama_bot.common.ollama_helpers import truncate_text
from front.hutaba.monitor.img2chan_context import _get_img2chan_helper, call_ollama_json, cfg, cfg_bool, cfg_float, cfg_int, log
from lib.config_utils import cfg_persona_namespace

try:
    from harness.agent.subagents import SubagentTask, run_subagent
    _SUBAGENTS_AVAILABLE = True
except Exception:  # pragma: no cover
    _SUBAGENTS_AVAILABLE = False

IMG2CHAN_SOUDANE_ANALYSIS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "should_store": {"type": "boolean"},
        "memory_type": {"type": "string"},
        "pattern_summary": {"type": "string"},
        "future_hint": {"type": "string"},
        "avoid_hint": {"type": "string"},
        "confidence": {"type": "number"},
    },
    "required": [
        "should_store",
        "memory_type",
        "pattern_summary",
        "future_hint",
        "avoid_hint",
    ],
    "additionalProperties": False,
}

_IMG2CHAN_LEARNING_SOURCE_BLOCK_PATTERNS = re.compile(
    r"(?:ガイジ|障害者|乳首|パンティ|ちんこ|まんこ|精液|死ね|殺す|知能が虫以下|ゴミ荒らし|くっさ|ざっこ|ゲボ)",
    flags=re.IGNORECASE,
)
# 荒らしスレッド検知（撤退）専用パターン（日常的な下ネタは除外）
_IMG2CHAN_VANDALISM_BLOCK_PATTERNS = re.compile(
    r"(?:ガイジ|障害者|死ね|殺す|知能が虫以下|ゴミ荒らし|くっさ|ざっこ|ゲボ|スクリプト荒らし)",
    flags=re.IGNORECASE,
)
_IMG2CHAN_LEARNING_GENERIC_OUTPUT_PATTERNS = re.compile(
    r"(?:安心する|共感|親近感|理解を示す|距離を縮め|円滑に進め|受け入れ|寄り添|信頼を築|立場を肯定|体験.*肯定|行動.*肯定|論破|反論|矛盾を指摘|前提が正しくない|多数派の論理|正当化)",
    flags=re.IGNORECASE,
)
_IMG2CHAN_LEARNING_PLACEHOLDER_PATTERNS = re.compile(r"^(?:\.{3,}|…{2,}|なし|特になし|不明)$")
_IMG2CHAN_SOUDANE_MAX_ANALYSES_PER_POST = 2


class _SoudaneAnalysisOutcome(str):
    """そうだね分析結果の識別文字列（'stored' のみ真と評価される str サブクラス）。"""

    def __bool__(self) -> bool:
        return self == "stored"


_SOUDANE_OUTCOME_STORED: str = _SoudaneAnalysisOutcome("stored")
_SOUDANE_OUTCOME_REJECTED: str = _SoudaneAnalysisOutcome("rejected")
_SOUDANE_OUTCOME_FAILED: str = _SoudaneAnalysisOutcome("failed")
_SOUDANE_OUTCOME_SKIPPED: str = _SoudaneAnalysisOutcome("skipped")
_SOUDANE_CIRCUIT_BREAKER_DEFAULT_FAILURES = 3
_SOUDANE_CIRCUIT_BREAKER_DEFAULT_PAUSE_SEC = 600.0
_SOUDANE_NON_CONNECTION_ERROR_NAMES: frozenset[str] = frozenset({
    "OllamaJSONInvalidError", "OllamaJSONTruncatedError", "JSONDecodeError",
    "ValidationError", "ValueError", "TypeError", "KeyError", "NotImplementedError",
})
_SOUDANE_TIMEOUT_OR_CONN_ERROR_NAMES: frozenset[str] = frozenset({
    "TimeoutError", "ServerTimeoutError", "SocketTimeoutError",
    "ReadTimeout", "ConnectTimeout", "ReadTimeoutError", "ConnectTimeoutError",
    "PoolTimeout", "WriteTimeout", "ConnectionError", "ConnectionRefusedError",
    "ConnectionResetError", "ConnectionAbortedError", "BrokenPipeError",
    "ClientConnectionError", "ClientConnectorError", "ClientConnectorDNSError",
    "ClientConnectorSSLError", "ClientConnectorCertificateError",
    "ClientProxyConnectionError", "ClientOSError", "ServerDisconnectedError",
    "ServerConnectionError", "ConnectError", "RemoteProtocolError", "NetworkError",
})
_SOUDANE_TIMEOUT_OR_CONN_ERROR_RE = re.compile(
    r"(?:"
    r"\b(?:timeout|timed\s*out|timeouterror|servertimeouterror|sockettimeouterror|readtimeout|connecttimeout)\b"
    r"|\b(?:connectionerror|connectionrefusederror|connectionreseterror|connectionabortederror|brokenpipeerror)\b"
    r"|\b(?:clientconnectionerror|clientconnectorerror|clientconnectordnserror|clientconnectorsslerror|clientproxyconnectionerror|clientoserror|serverdisconnectederror|serverconnectionerror)\b"
    r"|\b(?:connection\s+(?:refused|reset|aborted|closed|timed\s*out)|cannot\s+connect\s+to\s+host|server\s+disconnected)\b"
    r")",
    flags=re.IGNORECASE,
)


@dataclass
class _SoudaneCircuitBreakerState:
    consecutive_failures: int = 0
    open_until: float | None = None


def _soudane_monotonic() -> float:
    return time.monotonic()


def _is_soudane_timeout_or_connection_error(
    exc: BaseException | None = None,
    *,
    error_text: str | None = None,
) -> bool:
    """そうだね分析の失敗がタイムアウトまたは接続系エラーかを判定する。"""
    if error_text is not None:
        text = str(error_text or "").strip()
        if text:
            head = text.split(":", 1)[0].strip()
            if head in _SOUDANE_NON_CONNECTION_ERROR_NAMES:
                return False
            if head in _SOUDANE_TIMEOUT_OR_CONN_ERROR_NAMES:
                return True
            if _SOUDANE_TIMEOUT_OR_CONN_ERROR_RE.search(text):
                return True

    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        cls_name = type(cur).__name__
        if cls_name in _SOUDANE_NON_CONNECTION_ERROR_NAMES:
            return False
        if isinstance(cur, (asyncio.TimeoutError, TimeoutError, ConnectionError)):
            return True
        if any(base.__name__ in _SOUDANE_TIMEOUT_OR_CONN_ERROR_NAMES for base in type(cur).__mro__):
            return True
        cur = cur.__cause__
    return False


_QUOTED_SPAN_RE = re.compile(r"「[^「」]*」|『[^『』]*』|“[^“”]*”")


def _strip_quoted_spans(text: str) -> str:
    """引用（「…」等）の中身を検査対象から外す。引用された語形の中の『〜』や括弧は断片の証拠にしない。"""
    return _QUOTED_SPAN_RE.sub("", str(text or ""))


def _img2chan_learning_text_is_fragment(text: str) -> bool:
    """学習メモリとして保存すべきでない断片・テンプレート文かどうかを決定的に判定する。"""
    value = str(text or "").strip()
    if not value:
        return True
    unquoted = _strip_quoted_spans(value)
    # 「〜」プレースホルダが2回以上ある一般化テンプレートは、具体的な型として使えない
    if unquoted.count("〜") + unquoted.count("～") >= 2:
        return True
    # 括弧の不均衡（_clean による片端除去やモデル出力の断片で生じる）
    for open_ch, close_ch in (("「", "」"), ("『", "』"), ("（", "）"), ("(", ")")):
        if unquoted.count(open_ch) != unquoted.count(close_ch):
            return True
    # 文頭が断片（閉じ括弧・読点・助詞等から始まる）
    if value[0] in "」』）)、。，．・…ー〜～":
        return True
    return False


_OWN_POST_OUTCOME_PARSED_QUOTE_KEYS: tuple[str, ...] = (
    "quoted_post_nos",
    "quote_post_numbers",
    "quoted_post_no",
    "quote_targets",
    "reply_to_post_no",
    "reply_to",
    "quoted_nos",
)
_OWN_POST_OUTCOME_PARSED_REPLY_NUM_KEYS: tuple[str, ...] = (
    "quoted_reply_numbers",
    "quote_reply_numbers",
)
_OWN_POST_OUTCOME_NO_ANCHOR_RE = re.compile(
    r"(?:^|[\s>＞])No\.?\s*(\d+)(?!\d)",
    flags=re.IGNORECASE,
)
_OWN_POST_OUTCOME_DOUBLE_ANCHOR_RE = re.compile(
    r"(?:>>|＞＞)\s*(\d+)(?![\d円個回人年月日時分秒%％倍万億兆])",
)


def _normalize_outcome_post_no(value: object) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    match = re.fullmatch(r"(?:No\.?\s*)?(\d+)", text, flags=re.IGNORECASE)
    return match.group(1) if match else text


def _safe_outcome_int(value: object) -> int:
    try:
        return int(str(value or "0").strip() or 0)
    except (TypeError, ValueError):
        return 0


def _extract_outcome_parsed_quote_targets(
    reply: dict[str, Any],
) -> tuple[bool, set[str], set[int]]:
    """パース済みレス辞書に引用先メタデータがあれば (True, post_no集合, number集合) を返す。"""
    has_parsed = False
    post_nos: set[str] = set()
    reply_nums: set[int] = set()

    for key in _OWN_POST_OUTCOME_PARSED_QUOTE_KEYS:
        if key not in reply:
            continue
        raw_val = reply.get(key)
        if raw_val is None or raw_val == "":
            continue
        has_parsed = True
        items = list(raw_val) if isinstance(raw_val, (list, tuple, set)) else [raw_val]
        for item in items:
            if isinstance(item, dict):
                p_no = _normalize_outcome_post_no(item.get("post_no"))
                if p_no:
                    post_nos.add(p_no)
                r_num = _safe_outcome_int(item.get("number"))
                if r_num > 0:
                    reply_nums.add(r_num)
            else:
                p_no = _normalize_outcome_post_no(item)
                if p_no:
                    post_nos.add(p_no)

    for key in _OWN_POST_OUTCOME_PARSED_REPLY_NUM_KEYS:
        if key not in reply:
            continue
        raw_val = reply.get(key)
        if raw_val is None or raw_val == "":
            continue
        has_parsed = True
        items = list(raw_val) if isinstance(raw_val, (list, tuple, set)) else [raw_val]
        for item in items:
            r_num = _safe_outcome_int(item)
            if r_num > 0:
                reply_nums.add(r_num)

    return has_parsed, post_nos, reply_nums


def _extract_outcome_non_quote_lines(text: object) -> list[str]:
    lines: list[str] = []
    for raw_line in str(text or "").replace("\r\n", "\n").replace("\r", "\n").splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith(">") or stripped.startswith("＞"):
            continue
        normalized = re.sub(r"\s+", " ", stripped).strip()
        if len(normalized) >= 2:
            lines.append(normalized)
    return lines


def _extract_outcome_quote_lines(text: object) -> tuple[list[str], list[str]]:
    """本文から (全引用行, 1重直接引用行) の正規化リストを返す。"""
    all_quotes: list[str] = []
    direct_quotes: list[str] = []
    for raw_line in str(text or "").replace("\r\n", "\n").replace("\r", "\n").splitlines():
        stripped = raw_line.strip()
        if not stripped or (not stripped.startswith(">") and not stripped.startswith("＞")):
            continue
        normalized_prefix = re.sub(
            r"^[>＞]+",
            lambda m: ">" * len(m.group(0)),
            stripped,
        )
        body = re.sub(r"\s+", " ", normalized_prefix.lstrip(">").strip()).strip()
        if not body:
            continue
        all_quotes.append(body)
        if not normalized_prefix.startswith(">>"):
            direct_quotes.append(body)
    return all_quotes, direct_quotes


def _collect_fetched_thread_replies(thread: dict[str, Any]) -> list[dict[str, Any]]:
    raw_all = thread.get("all_replies")
    raw_replies = thread.get("replies")
    all_list = [r for r in raw_all if isinstance(r, dict)] if isinstance(raw_all, list) else []
    rep_list = [r for r in raw_replies if isinstance(r, dict)] if isinstance(raw_replies, list) else []
    if not all_list:
        return rep_list
    seen_post_nos = {
        _normalize_outcome_post_no(r.get("post_no"))
        for r in all_list
        if _normalize_outcome_post_no(r.get("post_no"))
    }
    merged = list(all_list)
    for rep in rep_list:
        p_no = _normalize_outcome_post_no(rep.get("post_no"))
        if p_no and p_no in seen_post_nos:
            continue
        if p_no:
            seen_post_nos.add(p_no)
        merged.append(rep)
    return merged


def _collect_img2chan_replies_to_own_post(
    thread: dict[str, Any],
    own_reply: dict[str, Any],
    own_post_nos: set[Any],
) -> list[dict[str, Any]]:
    """取得済みスレッドデータの範囲で、自分の投稿を引用している他者レス一覧を返す。"""
    if not isinstance(thread, dict) or not isinstance(own_reply, dict):
        return []
    own_post_no = _normalize_outcome_post_no(own_reply.get("post_no"))
    if not own_post_no:
        return []
    own_number = _safe_outcome_int(own_reply.get("number"))
    normalized_own_nos = {
        norm
        for item in own_post_nos
        if (norm := _normalize_outcome_post_no(item))
    }
    normalized_own_nos.add(own_post_no)

    replies = _collect_fetched_thread_replies(thread)
    if not replies:
        return []

    own_body_lines = set(_extract_outcome_non_quote_lines(own_reply.get("text")))
    own_index = -1
    for idx, item in enumerate(replies):
        if item is own_reply or _normalize_outcome_post_no(item.get("post_no")) == own_post_no:
            own_index = idx
            break

    matched_replies: list[dict[str, Any]] = []
    shadowed_lines: set[str] = set()
    for idx, other in enumerate(replies):
        if own_index >= 0 and idx <= own_index:
            continue
        other_post_no = _normalize_outcome_post_no(other.get("post_no"))
        other_number = _safe_outcome_int(other.get("number"))
        if other_post_no and other_post_no in normalized_own_nos:
            if own_body_lines:
                shadowed_lines.update(
                    own_body_lines.intersection(_extract_outcome_non_quote_lines(other.get("text")))
                )
            continue
        if own_number > 0 and other_number > 0 and other_number <= own_number:
            continue

        matched = False
        has_parsed, parsed_post_nos, parsed_reply_nums = _extract_outcome_parsed_quote_targets(other)
        if has_parsed:
            if own_post_no in parsed_post_nos or (own_number > 0 and own_number in parsed_reply_nums):
                matched = True
        else:
            other_text = str(other.get("text") or "").strip()
            if other_text:
                if own_post_no in _OWN_POST_OUTCOME_NO_ANCHOR_RE.findall(other_text):
                    matched = True
                if not matched:
                    double_anchors = _OWN_POST_OUTCOME_DOUBLE_ANCHOR_RE.findall(other_text)
                    if own_post_no in double_anchors or (
                        own_number > 0 and str(own_number) in double_anchors
                    ):
                        matched = True
                if not matched:
                    all_quotes, direct_quotes = _extract_outcome_quote_lines(other_text)
                    if any(
                        _normalize_outcome_post_no(q) == own_post_no
                        or (own_number > 0 and q == str(own_number))
                        for q in all_quotes
                    ):
                        matched = True
                    elif own_body_lines and direct_quotes:
                        active_own_lines = own_body_lines - shadowed_lines
                        if active_own_lines and any(q in active_own_lines for q in direct_quotes):
                            matched = True

        if matched:
            matched_replies.append(other)
        if own_body_lines:
            shadowed_lines.update(
                own_body_lines.intersection(_extract_outcome_non_quote_lines(other.get("text")))
            )

    return matched_replies


def _count_img2chan_replies_to_own_post(
    thread: dict[str, Any],
    own_reply: dict[str, Any],
    own_post_nos: set[Any],
) -> int:
    """取得済みスレッドデータの範囲で、自分の投稿を引用している他者レス件数を数える。"""
    return len(_collect_img2chan_replies_to_own_post(thread, own_reply, own_post_nos))


_POST_FEEDBACK_SIGNAL_MARKERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("correction", ("違う", "間違", "そうじゃ", "じゃなくて", "書いてない", "言ってない")),
    ("incomprehension", ("意味不明", "何言って", "意味がわか", "何が言いたい", "支離滅裂")),
    ("laughter", ("草", "ｗｗ")),
    ("positive", ("その通り", "わかる", "同意", "いいね")),
    ("negative", ("つまら", "うざ", "黙れ", "しつこ")),
)


def _extract_post_feedback_body(text: object) -> str:
    """引用レス本文から引用行（> / ＞ 開始行）を除いた返答本文だけを抽出する。"""
    lines: list[str] = []
    for raw_line in str(text or "").replace("\r\n", "\n").replace("\r", "\n").splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith(">") or stripped.startswith("＞"):
            continue
        lines.append(stripped)
    return "\n".join(lines).strip()


def _detect_post_feedback_signals(text: object) -> list[str]:
    """引用レスの返答本文から反応信号を決定的（部分文字列一致）に検出する。"""
    body = _extract_post_feedback_body(text)
    if not body:
        return []
    signals: list[str] = []
    for signal_name, markers in _POST_FEEDBACK_SIGNAL_MARKERS:
        if any(marker in body for marker in markers):
            signals.append(signal_name)
    return signals


if TYPE_CHECKING:
    import discord
    from ollama_bot.ollama_chat_.ollama_chat_types import OllamaChatProtocol
    _Img2chanLearningBase = OllamaChatProtocol
else:
    _Img2chanLearningBase = object


class _Img2chanLearningMixin(_Img2chanLearningBase):
    def _img2chan_soudane_learning_enabled(self) -> bool:
        return cfg_bool("IMG2CHAN_SOUDANE_LEARNING_ENABLED", True)

    def _soudane_defer_while_conversation_active_enabled(self) -> bool:
        return cfg_bool("SOUDANE_DEFER_WHILE_CONVERSATION_ACTIVE_ENABLED", True)

    def _hutaba_own_post_outcome_enabled(self) -> bool:
        return cfg_bool("HUTABA_OWN_POST_OUTCOME_ENABLED", True)

    def _hutaba_post_feedback_enabled(self) -> bool:
        return cfg_bool("HUTABA_POST_FEEDBACK_ENABLED", True)

    def _should_defer_soudane_analysis_for_active_conversation(self) -> bool:
        if not self._soudane_defer_while_conversation_active_enabled():
            return False
        try:
            from harness.agent.prompt_parser.prompt_manager.conversation_activity import (
                is_conversation_active,
            )

            window_sec = cfg_float("CONVERSATION_ACTIVE_WINDOW_SEC", 300.0)
            return bool(is_conversation_active(window_sec=window_sec))
        except Exception as e:
            log.warning(
                "[hutaba] そうだね分析の会話継続判定に失敗したため続行（fail-open）: err=%r",
                e,
            )
            return False

    def _img2chan_soudane_learning_min_soudane(self) -> int:
        return max(cfg_int("IMG2CHAN_SOUDANE_ANALYSIS_MIN_SOUDANE", 1), 1)

    def _img2chan_soudane_learning_max_posts_per_poll(self) -> int:
        return max(cfg_int("IMG2CHAN_SOUDANE_ANALYSIS_MAX_POSTS_PER_POLL", 2), 1)

    def _img2chan_soudane_learning_reanalyze_delta(self) -> int:
        return max(cfg_int("IMG2CHAN_SOUDANE_ANALYSIS_REANALYZE_DELTA", 2), 1)

    def _img2chan_soudane_analysis_timeout_sec(self) -> float:
        return max(cfg_float("IMG2CHAN_SOUDANE_ANALYSIS_TIMEOUT_SEC", 45.0), 10.0)

    def _img2chan_soudane_analysis_retries(self) -> int:
        return max(cfg_int("IMG2CHAN_SOUDANE_ANALYSIS_RETRIES", 1), 0)

    def _img2chan_soudane_analysis_min_confidence(self) -> float:
        return max(0.0, min(cfg_float("IMG2CHAN_SOUDANE_ANALYSIS_MIN_CONFIDENCE", 0.45), 1.0))

    def _img2chan_soudane_circuit_breaker_failures(self) -> int:
        return max(
            cfg_int(
                "IMG2CHAN_SOUDANE_CIRCUIT_BREAKER_FAILURES",
                _SOUDANE_CIRCUIT_BREAKER_DEFAULT_FAILURES,
            ),
            1,
        )

    def _img2chan_soudane_circuit_breaker_pause_sec(self) -> float:
        raw = cfg_float(
            "IMG2CHAN_SOUDANE_CIRCUIT_BREAKER_PAUSE_SEC",
            _SOUDANE_CIRCUIT_BREAKER_DEFAULT_PAUSE_SEC,
        )
        try:
            val = float(raw)
        except (TypeError, ValueError):
            val = _SOUDANE_CIRCUIT_BREAKER_DEFAULT_PAUSE_SEC
        if not math.isfinite(val):
            val = _SOUDANE_CIRCUIT_BREAKER_DEFAULT_PAUSE_SEC
        return max(val, 0.0)

    def _get_soudane_circuit_breaker(self) -> _SoudaneCircuitBreakerState:
        state = getattr(self, "_soudane_circuit_breaker", None)
        if not isinstance(state, _SoudaneCircuitBreakerState):
            state = _SoudaneCircuitBreakerState()
            self._soudane_circuit_breaker = state
        return state

    def _get_soudane_attempted_post_nos(self, thread_state: dict[str, Any]) -> set[str]:
        raw = thread_state.get("soudane_circuit_attempted_post_nos")
        attempted: set[str] = raw if isinstance(raw, set) else set()
        thread_state["soudane_circuit_attempted_post_nos"] = attempted
        return attempted

    def _mark_soudane_post_attempted(self, thread_state: dict[str, Any], post_no: str) -> None:
        normalized = str(post_no or "").strip()
        if not normalized or not isinstance(thread_state, dict):
            return
        self._get_soudane_attempted_post_nos(thread_state).add(normalized)

    def _check_soudane_circuit_open(self) -> bool:
        state = self._get_soudane_circuit_breaker()
        if state.open_until is None:
            return False
        if _soudane_monotonic() < state.open_until:
            return True
        state.open_until = None
        log.info(
            "[hutaba] soudane circuit closed: previous_failures=%d",
            state.consecutive_failures,
        )
        return False

    def _record_soudane_circuit_success(self) -> None:
        state = self._get_soudane_circuit_breaker()
        state.consecutive_failures = 0

    def _record_soudane_circuit_failure(self, *, url: str = "", post_no: str = "") -> bool:
        state = self._get_soudane_circuit_breaker()
        state.consecutive_failures += 1
        threshold = self._img2chan_soudane_circuit_breaker_failures()
        pause_sec = self._img2chan_soudane_circuit_breaker_pause_sec()
        if state.open_until is None and state.consecutive_failures >= threshold and pause_sec > 0.0:
            state.open_until = _soudane_monotonic() + pause_sec
            log.info(
                "[hutaba] soudane circuit open: failures=%d threshold=%d pause_sec=%.1f url=%s post_no=%s",
                state.consecutive_failures,
                threshold,
                pause_sec,
                url,
                post_no,
            )
            return True
        return False

    def _img2chan_llm_limit(self) -> int:
        return max(cfg_int("IMG2CHAN_LLM_MAX_CONCURRENT", 1), 1)

    def _get_img2chan_llm_semaphore(self) -> asyncio.Semaphore:
        limit = self._img2chan_llm_limit()
        semaphore = getattr(self, "_img2chan_llm_semaphore", None)
        current_limit = getattr(self, "_img2chan_llm_semaphore_limit", None)
        if not isinstance(semaphore, asyncio.Semaphore) or current_limit != limit:
            semaphore = asyncio.Semaphore(limit)
            self._img2chan_llm_semaphore = semaphore
            self._img2chan_llm_semaphore_limit = limit
        return semaphore

    def _img2chan_llm_queue_snapshot(self) -> tuple[int, int]:
        semaphore = self._get_img2chan_llm_semaphore()
        limit = self._img2chan_llm_limit()
        available = max(int(getattr(semaphore, "_value", limit) or 0), 0)
        active = max(limit - available, 0)
        waiters = getattr(semaphore, "_waiters", None)
        waiting = len(waiters) if waiters is not None else 0
        return active, waiting

    async def _call_img2chan_ollama_json(
        self,
        prompt: str,
        *,
        purpose: str,
        model: str,
        **kwargs,
    ) -> dict[str, Any]:
        semaphore = self._get_img2chan_llm_semaphore()
        active_before, waiting_before = self._img2chan_llm_queue_snapshot()
        if active_before > 0 or waiting_before > 0:
            log.info(
                "[hutaba] LLM実行キュー待機: purpose=%s model=%s active=%d waiting=%d",
                purpose,
                model,
                active_before,
                waiting_before,
            )
        async with semaphore:
            active_now, waiting_now = self._img2chan_llm_queue_snapshot()
            log.info(
                "[hutaba] LLM実行開始: purpose=%s model=%s active=%d waiting=%d",
                purpose,
                model,
                active_now,
                waiting_now,
            )
            return await call_ollama_json(
                prompt,
                model=model,
                **kwargs,
            )

    def _img2chan_own_post_feedback_milestones(self) -> tuple[int, ...]:
        raw = str(cfg("IMG2CHAN_OWN_POST_FEEDBACK_MILESTONES", "1,3,5,10") or "1,3,5,10")
        values: list[int] = []
        for token in raw.split(","):
            with contextlib.suppress(Exception):
                milestone = int(str(token or "").strip())
                if milestone > 0:
                    values.append(milestone)
        if not values:
            return (1, 3, 5, 10)
        return tuple(sorted(set(values)))

    def _clean_img2chan_learning_text(self, text: object, *, max_chars: int = 140) -> str:
        value = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
        value = re.sub(r"https?://\S+", "", value)
        value = re.sub(r"\s+", " ", value).strip(" 　-・>\"'")
        if len(value) >= 2 and value.startswith("「") and value.endswith("」"):
            value = value[1:-1].strip(" 　-・>\"'")
        if not value:
            return ""
        return truncate_text(value, max(max_chars, 20)).strip(" 　-・>\"'")

    def _img2chan_feedback_importance(
        self,
        *,
        soudane: int,
        confidence: float = 0.6,
        own_post: bool = False,
    ) -> float:
        count = max(int(soudane or 0), 0)
        conf = max(0.0, min(float(confidence or 0.0), 1.0))
        score = 0.50 + min(count, 8) * 0.05 + max(conf - 0.5, 0.0) * 0.20
        if own_post:
            score += 0.05
        return max(0.0, min(score, 0.95))

    def _format_img2chan_learning_header(self, post: dict[str, Any]) -> str:
        reply_no = int(post.get("number") or 0)
        post_no = str(post.get("post_no") or "").strip()
        parts: list[str] = []
        if reply_no > 0:
            parts.append(f">>{reply_no}")
        if post_no:
            parts.append(f"No.{post_no}")
        return " ".join(parts) or "(番号不明)"

    def _get_img2chan_learning_context_chain(
        self,
        thread: dict[str, Any],
        reply: dict[str, Any],
        *,
        max_depth: int = 2,
    ) -> list[dict[str, Any]]:
        helper = _get_img2chan_helper()
        build_context_chain = getattr(helper, "build_img_thread_reply_context_chain", None) if helper is not None else None
        if not callable(build_context_chain):
            return []
        with contextlib.suppress(Exception):
            return [dict(item) for item in list(build_context_chain(thread, reply, max_depth=max_depth) or []) if isinstance(item, dict)]
        return []

    def _img2chan_learning_source_is_safe(
        self,
        reply: dict[str, Any],
        *,
        context_chain: list[dict[str, Any]] | None = None,
    ) -> bool:
        texts = [str(reply.get("text") or "").strip()]
        for context_post in list(context_chain or [])[:2]:
            texts.append(str(context_post.get("text") or "").strip())
        combined = "\n".join(text for text in texts if text)
        if not combined:
            return False
        return not bool(_IMG2CHAN_LEARNING_SOURCE_BLOCK_PATTERNS.search(combined))

    def _img2chan_learning_output_is_usable(
        self,
        *,
        pattern_summary: str,
        future_hint: str,
        avoid_hint: str,
    ) -> bool:
        main_parts = [part for part in (pattern_summary, future_hint) if part]
        if not main_parts:
            return False
        if all(_IMG2CHAN_LEARNING_PLACEHOLDER_PATTERNS.fullmatch(part) for part in main_parts):
            return False
        joined = " / ".join(part for part in (pattern_summary, future_hint, avoid_hint) if part)
        if _IMG2CHAN_LEARNING_GENERIC_OUTPUT_PATTERNS.search(joined):
            return False
        if _img2chan_learning_text_is_fragment(pattern_summary) or _img2chan_learning_text_is_fragment(future_hint):
            return False
        return True

    def _build_img2chan_soudane_analysis_prompt(
        self,
        *,
        url: str,
        thread: dict[str, Any],
        reply: dict[str, Any],
        own_post: bool,
        soudane: int,
        context_chain: list[dict[str, Any]] | None = None,
    ) -> str:
        op_text = self._clean_img_thread_fragment(thread.get("op_text"), max_chars=160) or "(本文なし)"
        reply_text = truncate_text(str(reply.get("text") or "").strip() or "(本文なし)", 280)
        context_lines: list[str] = []
        for index, context_post in enumerate(list(context_chain or [])):
            label = "直前の引用元" if index == 0 else "さらに前の引用元"
            context_lines.extend([
                f"{label}: {self._format_img2chan_learning_header(context_post)}",
                truncate_text(str(context_post.get('text') or '').strip() or "(本文なし)", 220),
            ])

        if not context_lines:
            context_lines.append("引用元の流れ: (抽出できず)")

        target_kind = "自分のレス" if own_post else "他ユーザーのレス"
        return "\n".join([
            "以下は img.2chan.net のスレ観測ログです。",
            "高評価レスから、今後の返しに活かせる短い学習メモだけを抽出してください。",
            "下品さ、危険さ、露悪さ、人格攻撃を強める方向は学習対象にしないでください。",
            "一回限りの固有ネタではなく、今後も転用できる返し方だけを残してください。",
            "『安心する』『共感を示す』『会話を円滑に進める』のような接客的な一般論には逃げないでください。",
            "『論破』『反論』『矛盾を指摘』『前提を正す』のような攻撃的・理屈っぽい議論の型として抽出しないでください。ふたばの日常のボケやツッコミ、お約束としての返し方を抽出してください。",
            "匿名掲示板のレスとして見えている言い回しや切り返しの型だけを抽出してください。",
            "",
            f"[URL]\n{url}",
            f"[OP]\n{op_text}",
            f"[対象種別]\n{target_kind}",
            f"[そうだね]\n{soudane}",
            f"[対象レス]\n{self._format_img2chan_learning_header(reply)}\n{reply_text}",
            "",
            "[引用の流れ]",
            *context_lines,
            "",
            "[出力ルール]",
            "- should_store は、今後の返答改善に本当に使える時だけ true。",
            "- memory_type は communication_style / behavioral_principle / conversation_theme のいずれか。",
            "- pattern_summary は、何が受けたかを一文で一般化する。",
            "- future_hint は、次にどう応用するかを一文で書く。",
            "- avoid_hint は、似た場面で避けたい外し方があれば短く書く。なければ空文字。",
            "- confidence は、抽出の確信度を 0.0〜1.0 の数値で自己評価する。",
            "- 固有名詞やその場限りの文脈に寄りすぎない。",
        ])

    async def _store_img2chan_own_soudane_episode(
        self,
        message: discord.Message | None,
        *,
        url: str,
        thread: dict[str, Any],
        thread_state: dict[str, Any],
        reply: dict[str, Any],
        previous_soudane: int,
        current_soudane: int,
    ) -> None:
        if current_soudane <= previous_soudane or current_soudane <= 0:
            return

        post_no = str(reply.get("post_no") or "").strip()
        log.info("[hutaba] そうだね獲得検知: post_no=%s soudane=%d", post_no, current_soudane)

        # 感情値変動およびDiscord概要欄（Presence/Bio）連動
        update_emotion = getattr(self, "_update_emotion_state", None)
        reason = f"ふたばのレスにそうだね（+{current_soudane}）をもらった"
        changes = {
            "joy": min(0.05 * current_soudane, 0.3),
            "fun": min(0.05 * current_soudane, 0.3),
            "pride": min(0.03 * current_soudane, 0.2),
        }
        called_update = False
        if callable(update_emotion):
            try:
                await update_emotion(
                    changes=changes,
                    reason=reason,
                )
                called_update = True
            except TypeError:
                # OllamaChatEmotionScoringMixin._update_emotion_state は MessageRuntime を受け取るため changes 引数は無効
                pass
            except Exception as e:
                log.warning("[hutaba] そうだね感情値更新失敗: err=%r", e)
                called_update = True

        if not called_update:
            emotion_state = getattr(self, "emotion_state", None)
            if emotion_state is not None:
                try:
                    scores = getattr(emotion_state, "scores", None)
                    if isinstance(scores, dict):
                        for k, v in changes.items():
                            if k in scores:
                                scores[k] = min(1.0, max(0.0, float(scores.get(k, 0.0) or 0.0) + float(v)))
                    if hasattr(emotion_state, "reason"):
                        emotion_state.reason = reason
                    pick_dominant = getattr(self, "_pick_dominant_emotion", None)
                    if callable(pick_dominant) and isinstance(scores, dict):
                        emotion_state.dominant_emotion = pick_dominant(scores)
                    save_emotion = getattr(self, "_save_emotion_state", None)
                    if callable(save_emotion):
                        save_emotion()
                except Exception as e:
                    log.warning("[hutaba] そうだね感情状態直接更新失敗: err=%r", e)

        sync_presence = getattr(self, "_sync_emotion_presence", None)
        if callable(sync_presence):
            try:
                await sync_presence(force=True)
                dominant = str(getattr(getattr(self, "emotion_state", None), "dominant_emotion", "neutral") or "neutral")
                log.info("[hutaba] 感情更新をDiscord概要欄に同期: dominant=%s reason=%s", dominant, reason)
            except Exception as e:
                log.warning("[hutaba] Discord概要欄同期失敗: err=%r", e)

        raw_milestones = thread_state.get("own_post_feedback_milestones")
        milestone_state: dict[Any, Any] = raw_milestones if isinstance(raw_milestones, dict) else {}
        thread_state["own_post_feedback_milestones"] = milestone_state

        if not post_no:
            return

        last_recorded = int(milestone_state.get(post_no, 0) or 0)
        crossed = [
            milestone
            for milestone in self._img2chan_own_post_feedback_milestones()
            if milestone > last_recorded and current_soudane >= milestone
        ]
        if not crossed:
            return
        milestone_state[post_no] = max(crossed)

        add_episode = getattr(self.memory_store, "add_episode", None)
        if not callable(add_episode):
            return

        persona = cfg_persona_namespace(custom_cfg=cfg)
        guild_id = getattr(getattr(message, "guild", None), "id", None) if message is not None else None
        op_text = self._clean_img_thread_fragment(thread.get("op_text"), max_chars=120) or "(本文なし)"
        reply_text = self._clean_img2chan_learning_text(reply.get("text"), max_chars=180) or "(本文なし)"
        previous_text = max(previous_soudane, 0)
        current_text = max(current_soudane, 0)
        importance = self._img2chan_feedback_importance(
            soudane=current_soudane,
            confidence=0.7,
            own_post=True,
        )

        try:
            await add_episode(
                persona=persona,
                guild_id=guild_id,
                channel_id=None,
                user_id=None,
                summary=f"imgで自分のレスがそうだね{current_text}まで伸びた。",
                what=f"OP: {op_text} / URL: {url}",
                bot_action=reply_text,
                user_reaction=f"そうだね {previous_text} -> {current_text}",
                importance=importance,
                tags=["img", "soudane", "positive_feedback", "own_post"],
            )
        except Exception as e:
            log.exception("[hutaba] 自身のそうだねエピソード保存失敗 url=%s post_no=%s err=%r", url, post_no, e)

    async def _record_img2chan_own_post_outcome(
        self,
        *,
        url: str,
        thread: dict[str, Any],
        thread_state: dict[str, Any],
        reply: dict[str, Any],
        current_soudane: int,
        own_post_nos: set[Any],
        quoting_replies: list[dict[str, Any]] | None = None,
    ) -> None:
        post_no = str(reply.get("post_no") or "").strip() if isinstance(reply, dict) else ""
        try:
            if not self._hutaba_own_post_outcome_enabled():
                return
            memory_store = getattr(self, "memory_store", None)
            add_act_fn: Any = (
                getattr(memory_store, "add_bot_activity", None)
                if memory_store is not None
                else None
            )
            if not callable(add_act_fn) or not post_no:
                return

            soudane_val = max(int(current_soudane or 0), 0)
            reply_count = (
                len(quoting_replies)
                if quoting_replies is not None
                else _count_img2chan_replies_to_own_post(
                    thread,
                    reply,
                    own_post_nos,
                )
            )
            raw_signatures = thread_state.get("own_post_outcome_signatures")
            signatures: dict[str, str] = (
                raw_signatures if isinstance(raw_signatures, dict) else {}
            )
            thread_state["own_post_outcome_signatures"] = signatures

            signature = f"{soudane_val}:{reply_count}"
            if signatures.get(post_no) == signature:
                return

            clean_url = str(url or "").strip()
            summary = (
                self._clean_img2chan_learning_text(reply.get("text"), max_chars=400)
                or "(本文なし)"
            )[:400]
            detail_payload: dict[str, Any] = {
                "url": clean_url,
                "post_no": post_no,
                "soudane": soudane_val,
                "reply_count": reply_count,
            }
            detail = json.dumps(detail_payload, ensure_ascii=False)
            if len(detail) > 800:
                detail_payload["url"] = clean_url[:400]
                detail = json.dumps(detail_payload, ensure_ascii=False)[:800]

            persona = cfg_persona_namespace(custom_cfg=cfg)
            result = add_act_fn(
                persona=persona,
                front="hutaba",
                kind="post_outcome",
                summary=summary,
                detail=detail,
                guild_id=None,
                channel_id=None,
                source_ref=clean_url[:200],
            )
            if inspect.isawaitable(result):
                await result
            signatures[post_no] = signature
            log.info(
                "[hutaba] 自分の投稿の成果を記録: post_no=%s soudane=%d reply_count=%d",
                post_no,
                soudane_val,
                reply_count,
            )
        except Exception as e:
            log.warning(
                "[hutaba] 自分の投稿成果の記録に失敗しました（fail-open）: url=%s post_no=%s err=%r",
                url,
                post_no,
                e,
            )

    async def _record_img2chan_own_post_feedback(
        self,
        *,
        url: str,
        thread: dict[str, Any],
        thread_state: dict[str, Any],
        reply: dict[str, Any],
        own_post_nos: set[Any],
        quoting_replies: list[dict[str, Any]] | None = None,
    ) -> None:
        post_no = str(reply.get("post_no") or "").strip() if isinstance(reply, dict) else ""
        try:
            if not self._hutaba_post_feedback_enabled():
                return
            memory_store = getattr(self, "memory_store", None)
            add_act_fn: Any = (
                getattr(memory_store, "add_bot_activity", None)
                if memory_store is not None
                else None
            )
            if not callable(add_act_fn) or not post_no:
                return

            replies_to_own = (
                list(quoting_replies)
                if quoting_replies is not None
                else _collect_img2chan_replies_to_own_post(thread, reply, own_post_nos)
            )
            raw_keys = thread_state.get("own_post_feedback_keys")
            recorded_keys: set[Any] = raw_keys if isinstance(raw_keys, set) else set()
            thread_state["own_post_feedback_keys"] = recorded_keys

            clean_url = str(url or "").strip()
            persona = cfg_persona_namespace(custom_cfg=cfg)
            for quoting_reply in replies_to_own:
                if not isinstance(quoting_reply, dict):
                    continue
                reply_no = _normalize_outcome_post_no(quoting_reply.get("post_no"))
                if not reply_no:
                    reply_num = _safe_outcome_int(quoting_reply.get("number"))
                    reply_no = str(reply_num) if reply_num > 0 else ""
                if not reply_no:
                    continue
                dedupe_key = (post_no, reply_no)
                if dedupe_key in recorded_keys:
                    continue

                raw_text = quoting_reply.get("text")
                feedback_body = _extract_post_feedback_body(raw_text)
                signals = _detect_post_feedback_signals(raw_text)
                if not signals:
                    continue

                summary = (
                    self._clean_img2chan_learning_text(feedback_body or raw_text, max_chars=400)
                    or "(本文なし)"
                )[:400]
                detail_payload: dict[str, Any] = {
                    "url": clean_url,
                    "post_no": post_no,
                    "reply_no": reply_no,
                    "signals": signals,
                }
                detail = json.dumps(detail_payload, ensure_ascii=False)
                if len(detail) > 800:
                    detail_payload["url"] = clean_url[:400]
                    detail = json.dumps(detail_payload, ensure_ascii=False)[:800]

                try:
                    result = add_act_fn(
                        persona=persona,
                        front="hutaba",
                        kind="post_feedback",
                        summary=summary,
                        detail=detail,
                        guild_id=None,
                        channel_id=None,
                        source_ref=clean_url[:200],
                    )
                    if inspect.isawaitable(result):
                        await result
                    recorded_keys.add(dedupe_key)
                    log.info(
                        "[hutaba] 投稿への反応を記録: post_no=%s reply_no=%s signals=%s",
                        post_no,
                        reply_no,
                        ",".join(signals),
                    )
                except Exception as e:
                    log.warning(
                        "[hutaba] 投稿への反応記録に失敗しました（fail-open）: url=%s post_no=%s reply_no=%s err=%r",
                        url,
                        post_no,
                        reply_no,
                        e,
                    )
        except Exception as e:
            log.warning(
                "[hutaba] 投稿への反応記録に失敗しました（fail-open）: url=%s post_no=%s err=%r",
                url,
                post_no,
                e,
            )

    async def _analyze_and_store_img2chan_soudane_insight(
        self,
        message: discord.Message | None,
        *,
        url: str,
        thread: dict[str, Any],
        thread_state: dict[str, object],
        reply: dict[str, Any],
        own_post: bool,
        soudane: int,
    ) -> str:
        post_no = str(reply.get("post_no") or "").strip()
        if self._check_soudane_circuit_open():
            self._mark_soudane_post_attempted(thread_state, post_no)
            return _SOUDANE_OUTCOME_SKIPPED

        model = str(
            cfg(
                "IMG2CHAN_SOUDANE_ANALYSIS_MODEL",
                cfg("OLLAMA_MIDDLE_MODEL", cfg("OLLAMA_CLASSIFIER_MODEL", cfg("OLLAMA_MODEL", ""))),
            )
            or ""
        ).strip()
        if not model:
            return _SOUDANE_OUTCOME_REJECTED

        context_chain = self._get_img2chan_learning_context_chain(thread, reply, max_depth=2)
        if not self._img2chan_learning_source_is_safe(reply, context_chain=context_chain):
            log.info(
                "[hutaba] そうだね分析スキップ（不安全な入力）: url=%s post_no=%s",
                url,
                str(reply.get("post_no") or "").strip(),
            )
            return _SOUDANE_OUTCOME_REJECTED

        prompt = self._build_img2chan_soudane_analysis_prompt(
            url=url,
            thread=thread,
            reply=reply,
            own_post=own_post,
            soudane=soudane,
            context_chain=context_chain,
        )
        system_prompt = (
            "あなたは匿名掲示板の高評価レス分析を行う補助AIです。"
            "今後の会話改善に効く短い一般化だけをJSONで返してください。"
            "危険・露悪・攻撃的な方向へ学習させてはいけません。"
        )

        is_timeout_or_conn_error = False
        try:
            if _SUBAGENTS_AVAILABLE:
                _sub_result = await run_subagent(
                    SubagentTask(
                        name="soudane_analysis",
                        system_prompt=system_prompt,
                        user_prompt=prompt,
                        model=model,
                        schema=IMG2CHAN_SOUDANE_ANALYSIS_SCHEMA,
                        timeout_sec=self._img2chan_soudane_analysis_timeout_sec(),
                        temperature=0.2,
                    )
                )
                if not _sub_result.ok:
                    sub_error = str(_sub_result.error or "subagent soudane_analysis failed")
                    is_timeout_or_conn_error = _is_soudane_timeout_or_connection_error(
                        error_text=sub_error
                    )
                    raise RuntimeError(sub_error)
                result = _sub_result.data
            else:
                result = await self._call_img2chan_ollama_json(
                    prompt,
                    purpose="soudane_analysis",
                    model=model,
                    system_prompt=system_prompt,
                    schema=IMG2CHAN_SOUDANE_ANALYSIS_SCHEMA,
                    think=False,
                    temperature=0.2,
                    timeout_sec=self._img2chan_soudane_analysis_timeout_sec(),
                    retries=self._img2chan_soudane_analysis_retries(),
                    num_predict=256,
                )
        except Exception as e:
            if not is_timeout_or_conn_error:
                is_timeout_or_conn_error = _is_soudane_timeout_or_connection_error(exc=e)
            if is_timeout_or_conn_error:
                self._mark_soudane_post_attempted(thread_state, post_no)
                self._record_soudane_circuit_failure(url=url, post_no=post_no)
            log.warning(
                "[hutaba] そうだね分析失敗: url=%s post_no=%s err=%r",
                url,
                post_no,
                e,
            )
            return _SOUDANE_OUTCOME_FAILED

        if isinstance(result, dict):
            self._record_soudane_circuit_success()

        if not isinstance(result, dict) or not bool(result.get("should_store")):
            return _SOUDANE_OUTCOME_REJECTED

        parsed_confidence: float | None = None
        if "confidence" in result:
            raw_confidence = result.get("confidence")
            if raw_confidence is not None and not isinstance(raw_confidence, bool):
                try:
                    candidate_confidence = float(raw_confidence)
                except (TypeError, ValueError):
                    pass
                else:
                    if math.isfinite(candidate_confidence):
                        parsed_confidence = candidate_confidence

        if parsed_confidence is None:
            raw_default = cfg_float("IMG2CHAN_SOUDANE_ANALYSIS_MISSING_CONFIDENCE", 0.5)
            try:
                default_confidence = float(raw_default)
            except (TypeError, ValueError):
                default_confidence = 0.5
            if not math.isfinite(default_confidence):
                default_confidence = 0.5
            confidence = max(0.0, min(default_confidence, 1.0))
            log.info(
                "[hutaba] そうだね分析 confidence 欠落のため既定値を適用: url=%s post_no=%s default=%.2f",
                url,
                str(reply.get("post_no") or "").strip(),
                confidence,
            )
        else:
            confidence = max(0.0, min(parsed_confidence, 1.0))

        if confidence < self._img2chan_soudane_analysis_min_confidence():
            return _SOUDANE_OUTCOME_REJECTED

        memory_type = str(result.get("memory_type") or "").strip()
        if memory_type not in {"communication_style", "behavioral_principle", "conversation_theme"}:
            memory_type = "behavioral_principle"

        pattern_summary = self._clean_img2chan_learning_text(result.get("pattern_summary"), max_chars=180)
        future_hint = self._clean_img2chan_learning_text(result.get("future_hint"), max_chars=180)
        avoid_hint = self._clean_img2chan_learning_text(result.get("avoid_hint"), max_chars=120)
        if not self._img2chan_learning_output_is_usable(
            pattern_summary=pattern_summary,
            future_hint=future_hint,
            avoid_hint=avoid_hint,
        ):
            main_parts = [part for part in (pattern_summary, future_hint) if part]
            is_generic_or_empty = (
                not main_parts
                or all(_IMG2CHAN_LEARNING_PLACEHOLDER_PATTERNS.fullmatch(part) for part in main_parts)
                or bool(
                    _IMG2CHAN_LEARNING_GENERIC_OUTPUT_PATTERNS.search(
                        " / ".join(part for part in (pattern_summary, future_hint, avoid_hint) if part)
                    )
                )
            )
            reject_msg = (
                "[hutaba] そうだね分析結果棄却（汎用的または空）: url=%s post_no=%s pattern=%r future=%r"
                if is_generic_or_empty
                else "[hutaba] そうだね分析結果棄却（断片または不均衡）: url=%s post_no=%s pattern=%r future=%r"
            )
            log.info(
                reject_msg,
                url,
                str(reply.get("post_no") or "").strip(),
                pattern_summary,
                future_hint,
            )
            return _SOUDANE_OUTCOME_REJECTED

        persona = cfg_persona_namespace(custom_cfg=cfg)
        guild_id = getattr(getattr(message, "guild", None), "id", None) if message is not None else None
        origin_channel_id = thread_state.get("origin_channel_id")
        channel_scope = int(origin_channel_id) if isinstance(origin_channel_id, int) else (channel_id(message) if message is not None else None)
        importance = self._img2chan_feedback_importance(
            soudane=soudane,
            confidence=confidence,
            own_post=own_post,
        )

        stored = False
        store_failed = False

        add_memory = getattr(self.memory_store, "add_memory", None)
        if callable(add_memory):
            prefix = "imgで自分のレスが受けた型" if own_post else "imgで受けやすい返し方"
            content_parts = [f"{prefix}: {pattern_summary or future_hint}"]
            if future_hint:
                content_parts.append(f"次に活かすなら {future_hint}")
            if avoid_hint:
                content_parts.append(f"外しやすいのは {avoid_hint}")
            try:
                await add_memory(
                    persona=persona,
                    guild_id=guild_id,
                    channel_id=channel_scope,
                    user_id=None,
                    memory_type=memory_type,
                    content=" / ".join(part for part in content_parts if part),
                    score=importance,
                )
                stored = True
                log.info(
                    "[hutaba] そうだね分析結果を保存: url=%s post_no=%s type=%s score=%.2f pattern=%r future=%r",
                    url,
                    str(reply.get("post_no") or "").strip(),
                    memory_type,
                    importance,
                    pattern_summary,
                    future_hint,
                )
            except Exception as e:
                store_failed = True
                log.exception(
                    "[hutaba] そうだね記憶保存失敗 url=%s post_no=%s err=%r",
                    url,
                    str(reply.get("post_no") or "").strip(),
                    e,
                )

        add_reflection = getattr(self.memory_store, "add_reflection", None)
        if callable(add_reflection):
            belief_seed = future_hint or pattern_summary
            belief = self._clean_img2chan_learning_text(
                f"imgでは、{belief_seed}" if belief_seed and not str(belief_seed).startswith("img") else belief_seed,
                max_chars=220,
            )
            if belief:
                try:
                    await add_reflection(
                        persona=persona,
                        guild_id=guild_id,
                        channel_id=None,
                        subject_kind="agent",
                        subject_key="core",
                        concept="img高評価パターン",
                        belief=belief,
                        importance_score=importance,
                        evidence_count=max(int(soudane), 1),
                        source_window_start=None,
                        source_window_end=None,
                    )
                    stored = True
                    log.info(
                        "[hutaba] そうだね内省を保存: url=%s post_no=%s score=%.2f belief=%r",
                        url,
                        str(reply.get("post_no") or "").strip(),
                        importance,
                        belief,
                    )
                except Exception as e:
                    store_failed = True
                    log.exception(
                        "[hutaba] そうだね内省保存失敗 url=%s post_no=%s err=%r",
                        url,
                        str(reply.get("post_no") or "").strip(),
                        e,
                    )

        if stored:
            return _SOUDANE_OUTCOME_STORED
        if store_failed:
            return _SOUDANE_OUTCOME_FAILED
        return _SOUDANE_OUTCOME_REJECTED

    async def _maybe_learn_from_img2chan_thread_feedback(
        self,
        message: discord.Message | None,
        url: str,
        thread_state: dict[str, Any],
        thread: dict[str, Any],
    ) -> None:
        if not self._img2chan_soudane_learning_enabled():
            return
        if not hasattr(self, "memory_store") or not self.memory_store:
            return

        raw_tracked = thread_state.get("soudane_by_post_no")
        tracked: dict[Any, Any] = raw_tracked if isinstance(raw_tracked, dict) else {}
        thread_state["soudane_by_post_no"] = tracked
        raw_analyzed = thread_state.get("analyzed_soudane_by_post_no")
        analyzed: dict[Any, Any] = raw_analyzed if isinstance(raw_analyzed, dict) else {}
        thread_state["analyzed_soudane_by_post_no"] = analyzed
        raw_outcomes = thread_state.get("soudane_outcome_by_post_no")
        outcomes: dict[Any, Any] = raw_outcomes if isinstance(raw_outcomes, dict) else {}
        thread_state["soudane_outcome_by_post_no"] = outcomes
        raw_counts = thread_state.get("soudane_analysis_count_by_post_no")
        analysis_counts: dict[Any, Any] = raw_counts if isinstance(raw_counts, dict) else {}
        thread_state["soudane_analysis_count_by_post_no"] = analysis_counts
        attempted_post_nos = self._get_soudane_attempted_post_nos(thread_state)
        raw_own_nos = thread_state.get("own_post_nos")
        own_post_nos: set[Any] = raw_own_nos if isinstance(raw_own_nos, set) else set()
        thread_state["own_post_nos"] = own_post_nos

        candidates: list[dict[str, Any]] = []
        min_soudane = self._img2chan_soudane_learning_min_soudane()
        reanalyze_delta = self._img2chan_soudane_learning_reanalyze_delta()

        for reply in list(thread.get("replies") or []):
            if not isinstance(reply, dict):
                continue
            post_no = str(reply.get("post_no") or "").strip()
            if not post_no:
                continue
            current_soudane = max(int(reply.get("soudane") or 0), 0)
            previous_soudane = max(int(tracked.get(post_no, 0) or 0), 0)
            tracked[post_no] = current_soudane

            is_own_post = post_no in own_post_nos
            if is_own_post:
                await self._store_img2chan_own_soudane_episode(
                    message,
                    url=url,
                    thread=thread,
                    thread_state=thread_state,
                    reply=reply,
                    previous_soudane=previous_soudane,
                    current_soudane=current_soudane,
                )
                quoting_replies: list[dict[str, Any]] | None = None
                if (
                    self._hutaba_own_post_outcome_enabled()
                    or self._hutaba_post_feedback_enabled()
                ):
                    with contextlib.suppress(Exception):
                        quoting_replies = _collect_img2chan_replies_to_own_post(
                            thread,
                            reply,
                            own_post_nos,
                        )
                await self._record_img2chan_own_post_outcome(
                    url=url,
                    thread=thread,
                    thread_state=thread_state,
                    reply=reply,
                    current_soudane=current_soudane,
                    own_post_nos=own_post_nos,
                    quoting_replies=quoting_replies,
                )
                await self._record_img2chan_own_post_feedback(
                    url=url,
                    thread=thread,
                    thread_state=thread_state,
                    reply=reply,
                    own_post_nos=own_post_nos,
                    quoting_replies=quoting_replies,
                )

            if current_soudane < min_soudane:
                continue
            if post_no in attempted_post_nos:
                log.debug(
                    "[hutaba] そうだね分析スキップ（試行済み）: url=%s post_no=%s",
                    url,
                    post_no,
                )
                continue
            last_outcome = str(outcomes.get(post_no) or "").strip()
            if last_outcome == "stored":
                log.debug(
                    "[hutaba] そうだね分析スキップ（保存済み）: url=%s post_no=%s",
                    url,
                    post_no,
                )
                continue
            analysis_count = max(int(analysis_counts.get(post_no, 0) or 0), 0)
            if analysis_count >= _IMG2CHAN_SOUDANE_MAX_ANALYSES_PER_POST:
                continue
            last_analyzed = max(int(analyzed.get(post_no, 0) or 0), 0)
            if last_analyzed > 0 and current_soudane < last_analyzed + reanalyze_delta:
                continue
            candidates.append({
                "reply": dict(reply),
                "own_post": is_own_post,
                "soudane": current_soudane,
            })

        circuit_open = self._check_soudane_circuit_open()
        if not candidates:
            return

        if circuit_open:
            for skipped_candidate in candidates:
                skipped_reply = skipped_candidate.get("reply") or {}
                self._mark_soudane_post_attempted(
                    thread_state,
                    str(skipped_reply.get("post_no") or "").strip(),
                )
            log.debug(
                "[hutaba] そうだね分析スキップ（サーキットブレーカ開放中）: url=%s skipped=%d",
                url,
                len(candidates),
            )
            return

        if self._should_defer_soudane_analysis_for_active_conversation():
            log.info(
                "[hutaba] そうだね分析を延期（会話継続中）: url=%s candidates=%d",
                url,
                len(candidates),
            )
            return

        candidates.sort(
            key=lambda item: (
                0 if bool(item.get("own_post")) else 1,
                -int(item.get("soudane") or 0),
                -int((item.get("reply") or {}).get("number") or 0),
            )
        )

        selected_candidates = candidates[:self._img2chan_soudane_learning_max_posts_per_poll()]
        for idx, candidate in enumerate(selected_candidates):
            if self._check_soudane_circuit_open():
                for skipped_candidate in candidates[idx:]:
                    skipped_reply = skipped_candidate.get("reply") or {}
                    self._mark_soudane_post_attempted(
                        thread_state,
                        str(skipped_reply.get("post_no") or "").strip(),
                    )
                break
            reply = dict(candidate.get("reply") or {})
            post_no = str(reply.get("post_no") or "").strip()
            if not post_no:
                continue
            soudane = max(int(candidate.get("soudane") or 0), 0)
            outcome = "failed"
            try:
                raw_outcome = await self._analyze_and_store_img2chan_soudane_insight(
                    message,
                    url=url,
                    thread=thread,
                    thread_state=thread_state,
                    reply=reply,
                    own_post=bool(candidate.get("own_post")),
                    soudane=soudane,
                )
                if isinstance(raw_outcome, str) and raw_outcome in ("stored", "rejected", "failed", "skipped"):
                    outcome = str(raw_outcome)
                elif raw_outcome is True:
                    outcome = "stored"
                else:
                    outcome = "rejected"
            except Exception as e:
                outcome = "failed"
                if _is_soudane_timeout_or_connection_error(exc=e):
                    self._mark_soudane_post_attempted(thread_state, post_no)
                    self._record_soudane_circuit_failure(url=url, post_no=post_no)
                log.warning(
                    "[hutaba] そうだね分析実行失敗: url=%s post_no=%s err=%r",
                    url,
                    post_no,
                    e,
                )
            finally:
                if outcome != "skipped":
                    analyzed[post_no] = soudane
                    outcomes[post_no] = outcome
                    analysis_counts[post_no] = max(int(analysis_counts.get(post_no, 0) or 0), 0) + 1
            if self._check_soudane_circuit_open():
                for skipped_candidate in candidates[idx + 1:]:
                    skipped_reply = skipped_candidate.get("reply") or {}
                    self._mark_soudane_post_attempted(
                        thread_state,
                        str(skipped_reply.get("post_no") or "").strip(),
                    )
                break

