"""Discord 返信・自発発言共通の送信前コンテンツガード純関数群（§210）。

一人称の混入・直近他者発言の丸写し（verbatim echo）・簡体字の混入を決定的に検知する。
"""
from __future__ import annotations

import logging
import re
import unicodedata
from typing import Any, Iterable

from ollama_bot.common.config_helpers import cfg

log = logging.getLogger("ollama_bot.ollama_chat_.reply_core")

# 許可一人称グループ（表記ゆれ・かな/漢字の同値グループ）
_FIRST_PERSON_GROUPS: tuple[tuple[str, ...], ...] = (
    ("オイラ", "おいら"),
    ("あたし", "アタシ"),
    ("わし", "ワシ"),
    ("わたくし", "ワタクシ"),
    ("俺", "おれ", "オレ"),
    ("僕", "ぼく", "ボク"),
    ("私", "わたし"),
)

# オイラ系は「オイラー」以外の語幹衝突が極めて少なく助詞脱落（「オイラ眠い」）も拾う
_PARTICLE_OPTIONAL_PRONOUNS: frozenset[str] = frozenset({"オイラ", "おいら"})

_QUOTE_LINE_RE = re.compile(r"(?m)^[ \t\u3000]*[>＞].*$")
_BRACKET_QUOTE_RE = re.compile(r"「[^」]*」|『[^』]*』|“[^”]*”|\"[^\"]*\"")
_SUBJECT_LEFT_BOUNDARY = r"(?:^|(?<=[\s\u3000、，。！？!?…・\n（(]))"
_SUBJECT_RIGHT_PARTICLES = (
    r"(?:"
    r"は|も|が|の|に|を|へ|で|と|から|より|って|だって|なんか|なんて|自身|的に|"
    r"なら|には|にも|では|でも|まで|だけ|こそ|しか|さあ|さぁ|さ(?=[\s\u3000、，])|ね(?=[\s\u3000、，])"
    r"|[\s\u3000、，]"
    r")"
)
_OPTIONAL_PARTICLE_TAIL = r"(?!(?:ー|ら|たち|達|ども|共))[\u3041-\u3096\u30A1-\u30FA\u4E00-\u9FFF]"

# Shift_JIS (JIS X 0208) に含まれない保守的な簡体字専用コードポイント集合
# 日本語と共有・曖昧な字体（国・点・长 等）は含めない
_SIMPLIFIED_CHINESE_ONLY_CHARS: frozenset[str] = frozenset(
    "词么们让这发过时对现还进远运达门问关认识说话语谁"
    "继续觉车头边东买卖给欢马鸟鱼间闻开电飞风见观视读书记设议论讲爱亲惊师业产务动劳连选劲"
    "请谢为经应该样实际显题错误帮须吗"
)

_CONTEXT_TIME_PREFIX_RE = re.compile(r"^(?:\[\d{1,2}:\d{2}(?::\d{2})?\]\s*)+")
_BOT_REACTION_SUFFIX_RE = re.compile(r"\s*\[Botリアクション:[^\]]*\]\s*$")
_SYSTEM_MEMO_PREFIXES: tuple[str, ...] = ("System:", "(内心のメモ", "（内心のメモ")


def _norm_token(text: str) -> str:
    return unicodedata.normalize("NFKC", str(text or "")).strip().lower()


def resolve_allowed_first_persons(
    configured_first_person: str | None = None,
    *,
    include_auto_replaced_watashi: bool = False,
) -> tuple[str, ...]:
    """設定値 BOT_FIRST_PERSON から許可一人称タプルを動的に解決する（ふたば text_guards 準拠）。"""
    raw = (
        str(configured_first_person).strip()
        if configured_first_person is not None
        else str(cfg("BOT_FIRST_PERSON", "") or "").strip()
    )
    allowed: list[str] = []
    if raw and len(raw) <= 16:
        allowed.append(raw)
    if include_auto_replaced_watashi and "私" not in allowed:
        allowed.append("私")
    return tuple(allowed)


def _strip_quoted_segments(text: str) -> str:
    """引用行（> ...）と引用符（「」/『』/""）内を除去した本文を返す。"""
    s = str(text or "")
    if not s:
        return ""
    s = _QUOTE_LINE_RE.sub(" ", s)
    s = _BRACKET_QUOTE_RE.sub(" ", s)
    return s


def _build_disallowed_pronouns(allowed_first_persons: Iterable[str] | None) -> tuple[str, ...]:
    raw_allowed = (
        resolve_allowed_first_persons()
        if allowed_first_persons is None
        else tuple(str(x).strip() for x in allowed_first_persons if str(x or "").strip())
    )
    allowed_norms = {_norm_token(x) for x in raw_allowed if _norm_token(x)}
    disallowed: list[str] = []
    for group in _FIRST_PERSON_GROUPS:
        group_norms = {_norm_token(p) for p in group}
        if allowed_norms & group_norms:
            continue
        # 許可一人称が完全に未設定の場合は中立な「私/わたし」のみ免除し、他キャラ口調一人称は遮断する
        if not allowed_norms and "私" in group:
            continue
        disallowed.extend(group)
    return tuple(disallowed)


def find_foreign_first_person(
    text: str,
    *,
    allowed_first_persons: Iterable[str] | None = None,
) -> str | None:
    """許可された一人称以外の強い一人称が主語位置に現れた場合、該当語を返す。"""
    body = _strip_quoted_segments(text)
    if not body.strip():
        return None
    disallowed = _build_disallowed_pronouns(allowed_first_persons)
    if not disallowed:
        return None
    norm_body = unicodedata.normalize("NFKC", body)
    strict_pronouns = [p for p in disallowed if p not in _PARTICLE_OPTIONAL_PRONOUNS]
    optional_pronouns = [p for p in disallowed if p in _PARTICLE_OPTIONAL_PRONOUNS]

    if strict_pronouns:
        alt = "|".join(re.escape(unicodedata.normalize("NFKC", p)) for p in strict_pronouns)
        m = re.search(rf"{_SUBJECT_LEFT_BOUNDARY}({alt})(?={_SUBJECT_RIGHT_PARTICLES})", norm_body)
        if m:
            return m.group(1)

    if optional_pronouns:
        alt_opt = "|".join(re.escape(unicodedata.normalize("NFKC", p)) for p in optional_pronouns)
        m_opt = re.search(
            rf"{_SUBJECT_LEFT_BOUNDARY}({alt_opt})(?:(?={_SUBJECT_RIGHT_PARTICLES})|(?={_OPTIONAL_PARTICLE_TAIL}))",
            norm_body,
        )
        if m_opt:
            return m_opt.group(1)
    return None


def contains_foreign_first_person(
    text: str,
    *,
    allowed_first_persons: Iterable[str] | None = None,
) -> bool:
    """引用部分を除いた本文に、許可一人称以外の強い一人称が主語位置で含まれるか判定する。"""
    return find_foreign_first_person(text, allowed_first_persons=allowed_first_persons) is not None


def _normalize_for_verbatim_echo(text: str) -> str:
    """空白・句読点・記号・絵文字異体字セレクタを除去して丸写し比較用に正規化する。"""
    norm = unicodedata.normalize("NFKC", str(text or ""))
    out: list[str] = []
    for ch in norm:
        if ch.isspace() or ch in ("\u200d", "\ufe0e", "\ufe0f"):
            continue
        if unicodedata.category(ch)[0] in ("P", "S", "Z", "C"):
            continue
        out.append(ch.lower())
    return "".join(out)


def is_verbatim_echo(
    text: str,
    *,
    recent_human_texts: Iterable[str] | None,
) -> bool:
    """正規化後の候補本文が、直近の他人の発言のいずれかと完全一致する場合に True を返す。"""
    cand_norm = _normalize_for_verbatim_echo(text)
    if not cand_norm or not recent_human_texts:
        return False
    for human_text in recent_human_texts:
        h_norm = _normalize_for_verbatim_echo(human_text)
        if h_norm and cand_norm == h_norm:
            return True
    return False


def find_simplified_chinese_char(text: str) -> str | None:
    """日本語の通常文章には現れない保守的な簡体字専用文字が含まれていれば最初の1文字を返す。"""
    raw = str(text or "")
    if not raw:
        return None
    for ch in raw:
        if ch in _SIMPLIFIED_CHINESE_ONLY_CHARS:
            return ch
    return None


def contains_simplified_chinese(text: str) -> bool:
    """保守的な簡体字専用コードポイント集合の文字を含む場合に True を返す。"""
    return find_simplified_chinese_char(text) is not None


def check_reply_content_guards(
    text: str,
    *,
    allowed_first_persons: Iterable[str] | None = None,
    recent_human_texts: Iterable[str] | None = None,
) -> tuple[str, str] | None:
    """3つの送信前コンテンツガードを順に実行し、該当時は (check_name, detail) を返す。"""
    matched_fp = find_foreign_first_person(text, allowed_first_persons=allowed_first_persons)
    if matched_fp is not None:
        return "foreign_first_person", f"pronoun={matched_fp!r}"
    if is_verbatim_echo(text, recent_human_texts=recent_human_texts):
        return "verbatim_echo", f"echo={str(text or '').strip()[:40]!r}"
    matched_sc = find_simplified_chinese_char(text)
    if matched_sc is not None:
        return "simplified_chinese", f"char={matched_sc!r}"
    return None


def build_content_guard_deliberation_note(flag: str, violation_reason: str = "") -> str:
    """コンテンツガード違反時の再生成用再考注記を返す。"""
    detail = f"（{violation_reason}）" if violation_reason else ""
    if flag == "foreign_first_person":
        return (
            f"\n\n[再考注記: 直前の返信候補に設定と異なる一人称が混入していたため破棄されました{detail}。"
            "設定された一人称とキャラクター口調を厳格に維持して、自然に短く返信してください。]"
        )
    if flag == "verbatim_echo":
        return (
            f"\n\n[再考注記: 直前の返信候補が直近の他人の発言の丸写しになっていたため破棄されました{detail}。"
            "他人の発言をそのまま繰り返さず、あなた自身の反応として短く自然に返信してください。]"
        )
    return (
        f"\n\n[再考注記: 直前の返信候補に簡体字（中国語表記）が混入していたため破棄されました{detail}。"
        "必ず自然な日本語の表記のみで短く返信してください。]"
    )


def collect_recent_human_texts_from_cache(
    owner: Any,
    *,
    channel_id: int | None,
    limit: int = 10,
) -> list[str]:
    """channel_context_cache から Bot 以外の直近人間発言本文を最大 limit 件抽出する（fail-open）。"""
    if owner is None or channel_id is None or limit <= 0:
        return []
    cache = getattr(owner, "channel_context_cache", None)
    if not isinstance(cache, dict) or channel_id not in cache:
        return []
    bot_user = getattr(getattr(owner, "bot", None), "user", None)
    bot_uid = getattr(bot_user, "id", None)
    results: list[str] = []
    for turn in reversed(list(cache.get(channel_id) or [])):
        if not isinstance(turn, dict):
            continue
        role = str(turn.get("role") or "").lower()
        name = str(turn.get("name") or "").strip()
        if (
            role in ("assistant", "system")
            or (bot_uid is not None and turn.get("author_id") == bot_uid)
            or name.lower() in ("assistant", "ai", "bot", "system")
        ):
            continue
        body = str(turn.get("content") or "").strip()
        if not body:
            line = _CONTEXT_TIME_PREFIX_RE.sub("", str(turn.get("line") or "").strip())
            if line.startswith(_SYSTEM_MEMO_PREFIXES):
                continue
            if ":" in line:
                body = line.split(":", 1)[1].strip()
            elif "：" in line:
                body = line.split("：", 1)[1].strip()
            else:
                body = line
        body = _BOT_REACTION_SUFFIX_RE.sub("", body).strip()
        if not body or body.startswith(_SYSTEM_MEMO_PREFIXES):
            continue
        results.append(body)
        if len(results) >= limit:
            break
    return results


class ProactiveContentGuardMixin:
    """Discord 自発発言の候補検証へ共通コンテンツガード（一人称・丸写し・簡体字）を組み込む Mixin（§210）。"""

    async def _sanitize_proactive_reply_with_reason(
        self,
        reply: str,
        *,
        channel_id: int | None = None,
        recent_replies: list[str] | None = None,
    ) -> tuple[str, str]:
        parent_fn = getattr(super(), "_sanitize_proactive_reply_with_reason", None)
        if callable(parent_fn):
            cleaned, reason = await parent_fn(
                reply,
                channel_id=channel_id,
                recent_replies=recent_replies,
            )
        else:
            cleaned = str(reply or "").strip()
            reason = "ok" if cleaned else "empty"

        if not cleaned:
            return "", reason

        allowed_fps = resolve_allowed_first_persons(include_auto_replaced_watashi=False)
        if contains_foreign_first_person(cleaned, allowed_first_persons=allowed_fps):
            matched_fp = find_foreign_first_person(cleaned, allowed_first_persons=allowed_fps)
            log.warning(
                "[PROACTIVE_GUARD] rejected candidate: check=foreign_first_person channel_id=%s detail=%r",
                channel_id,
                matched_fp,
            )
            return "", "foreign_first_person"

        recent_humans = collect_recent_human_texts_from_cache(self, channel_id=channel_id)
        if is_verbatim_echo(cleaned, recent_human_texts=recent_humans):
            log.warning(
                "[PROACTIVE_GUARD] rejected candidate: check=verbatim_echo channel_id=%s detail=%r",
                channel_id,
                cleaned[:40],
            )
            return "", "verbatim_echo"

        if contains_simplified_chinese(cleaned):
            matched_sc = find_simplified_chinese_char(cleaned)
            log.warning(
                "[PROACTIVE_GUARD] rejected candidate: check=simplified_chinese channel_id=%s detail=%r",
                channel_id,
                matched_sc,
            )
            return "", "simplified_chinese"

        return cleaned, reason


__all__ = [
    "ProactiveContentGuardMixin",
    "build_content_guard_deliberation_note",
    "check_reply_content_guards",
    "collect_recent_human_texts_from_cache",
    "contains_foreign_first_person",
    "contains_simplified_chinese",
    "find_foreign_first_person",
    "find_simplified_chinese_char",
    "is_verbatim_echo",
    "resolve_allowed_first_persons",
]
