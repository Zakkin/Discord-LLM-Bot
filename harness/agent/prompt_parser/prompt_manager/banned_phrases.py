"""使用禁止フレーズ（既出言い回し）の決定的抽出・整形モジュール（§233・部品D）。

スレッドの過去レス群から特徴フレーズを LLM 不使用で機械抽出し、
プロンプトへ「避けるべき既出フレーズの実物一覧」として渡す共通部品を提供する。
外部ライブラリ・I/O・グローバル状態を持たない純粋モジュール。
"""
from __future__ import annotations

import re

BANNED_PHRASES_BLOCK_HEADER = "【既出フレーズ（使用禁止）】"

_URL_RE = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
_ANCHOR_RE = re.compile(r"(?:>>|＞＞)\s*(?:No\.?\s*)?\d+|\bNo\.\s*\d+", re.IGNORECASE)
_INLINE_WS_RE = re.compile(r"[ \t\u3000]+")
_SEGMENT_SPLIT_RE = re.compile(r"[。、，,．.!！?？…‥\n「」『』（）()\[\]【】《》〈〉\"'`]+")
_CONTENT_CHAR_RE = re.compile(r"[\u4E00-\u9FFF々ァ-ヶヴーA-Za-z]")
_MEANINGFUL_CHAR_RE = re.compile(r"[\u3041-\u3096\u4E00-\u9FFF々ァ-ヶヴーA-Za-z0-9]")
_DIGITS_AND_SYMBOLS_ONLY_RE = re.compile(r"^[\d\s\W_]+$")
_HIRAGANA_FUNCTION_WORDS_RE = re.compile(
    r"(?:ということ|というわけ|かもしれない|かもしれな|なんですかね|っていう|という"
    r"|じゃない|ではない|だった|でした|ました|ません|ですよ|ですね|ますよ|ますね"
    r"|んです|ですか|ますか|だろう|でしょう|らしい|みたい|っぽい|ばかり|ぐらい|くらい"
    r"|だけど|けれど|なので|だから|しかし|そして|やっぱり|やっぱ|なるほど|たしかに"
    r"|ちょっと|ほんと|なんか|なんて|これ|それ|あれ|どれ|こと|もの|ところ|わけ|ため"
    r"|ので|から|けど|のに|でも|ただ|また|とか|など|まあ|まぁ|そう|ああ|ええ|うん|いや"
    r"|かな|よね|だね|だよ|だわ|なんだ|なん|する|した|して|いる|いた|いて|ある|あった"
    r"|なる|なった|れる|られる|せる|させる|てる|てた|てい|ちゃう|ちゃっ|ない|なかった"
    r"|だけ|しか|ほど|まで|より|には|では|とは|への|にも|ってば|って"
    r"|[はがをにでへとものやかのわねよぞさー\s\W_])+"
)


def _preprocess_post_text(post: str) -> str:
    """レス本文から引用行（> 行）・アンカー（>>No. 等）・URL を除去する。"""
    raw = str(post or "").replace("\r\n", "\n").replace("\r", "\n")
    kept_lines: list[str] = []
    for line in raw.split("\n"):
        stripped = line.lstrip()
        if not stripped or stripped.startswith((">", "＞")):
            continue
        cleaned = _URL_RE.sub(" ", stripped)
        cleaned = _ANCHOR_RE.sub(" ", cleaned)
        cleaned = _INLINE_WS_RE.sub(" ", cleaned).strip()
        if cleaned:
            kept_lines.append(cleaned)
    return "\n".join(kept_lines)


def _is_generic_phrase(phrase: str, *, min_len: int) -> bool:
    """助詞・助動詞のみ、記号のみ、数字のみ等の一般的すぎる句であれば True を返す。"""
    text = str(phrase or "").strip()
    if len(text) < min_len:
        return True
    if _DIGITS_AND_SYMBOLS_ONLY_RE.fullmatch(text):
        return True
    meaningful_count = len(_MEANINGFUL_CHAR_RE.findall(text))
    if meaningful_count < max(2, (min_len + 1) // 2):
        return True
    if _CONTENT_CHAR_RE.search(text):
        return False
    remainder = _HIRAGANA_FUNCTION_WORDS_RE.sub("", text).strip()
    return len(remainder) < 2


def _extract_candidates_from_post(
    cleaned_post: str,
    *,
    min_len: int,
    max_len: int,
) -> set[str]:
    """前処理済み 1 レスから各区切り先頭の min_len〜max_len 文字の候補集合を返す。"""
    candidates: set[str] = set()
    for raw_seg in _SEGMENT_SPLIT_RE.split(cleaned_post):
        seg = _INLINE_WS_RE.sub(" ", raw_seg).strip()
        if len(seg) < min_len:
            continue
        upper = min(len(seg), max_len)
        for length in range(min_len, upper + 1):
            cand = seg[:length].strip()
            if len(cand) < min_len:
                continue
            if not _is_generic_phrase(cand, min_len=min_len):
                candidates.add(cand)
    return candidates


def extract_banned_phrases(
    posts: list[str],
    *,
    max_phrases: int = 20,
    min_len: int = 7,
    max_len: int = 14,
) -> list[str]:
    """レス文字列群から使用禁止とすべき特徴フレーズを決定的に抽出する（例外非送出）。"""
    try:
        if not posts:
            return []
        limit = int(max_phrases)
        if limit <= 0:
            return []
        resolved_min = max(int(min_len), 1)
        resolved_max = max(int(max_len), resolved_min)

        counts: dict[str, int] = {}
        latest_index: dict[str, int] = {}
        for idx, raw_post in enumerate(posts):
            if not isinstance(raw_post, str) or not raw_post.strip():
                continue
            cleaned = _preprocess_post_text(raw_post)
            if not cleaned:
                continue
            for cand in _extract_candidates_from_post(
                cleaned,
                min_len=resolved_min,
                max_len=resolved_max,
            ):
                counts[cand] = counts.get(cand, 0) + 1
                latest_index[cand] = idx

        if not counts:
            return []

        repeated = [cand for cand, cnt in counts.items() if cnt >= 2]
        repeated.sort(key=lambda c: (-counts[c], -len(c), -latest_index[c], c))

        singles = [cand for cand, cnt in counts.items() if cnt == 1]
        singles.sort(key=lambda c: (-latest_index[c], -len(c), c))

        selected: list[str] = []
        for cand in (*repeated, *singles):
            if len(selected) >= limit:
                break
            if any(cand in existing or existing in cand for existing in selected):
                continue
            selected.append(cand)
        return selected
    except Exception:
        return []


def format_banned_phrases_block(phrases: list[str]) -> str:
    """使用禁止フレーズ一覧をプロンプト注入用ブロック（見出し＋箇条書き）へ整形する。"""
    try:
        if not phrases:
            return ""
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in phrases:
            if not isinstance(raw, str):
                continue
            item = _INLINE_WS_RE.sub(" ", raw.strip())
            if item and item not in seen:
                seen.add(item)
                cleaned.append(item)
        if not cleaned:
            return ""
        lines = [BANNED_PHRASES_BLOCK_HEADER, *(f"- {item}" for item in cleaned)]
        return "\n".join(lines)
    except Exception:
        return ""


__all__ = [
    "BANNED_PHRASES_BLOCK_HEADER",
    "extract_banned_phrases",
    "format_banned_phrases_block",
]
