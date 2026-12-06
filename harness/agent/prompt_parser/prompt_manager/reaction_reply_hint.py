"""短文の感想・相槌に対する返信ヒント判定・注入ブロック構築モジュール（§191）。

対象が省略された短い感想・相槌（例: 「悲しいだろ」「かわいそう」）を
「情報不足の主張」として理解否認や説明要求で返さないよう、構造ベースの
決定的判定とユーザープロンプト注入用ブロックを提供する純関数群。
I/O・グローバル状態・LLM 呼び出しを持たない。
"""
from __future__ import annotations

import re
from typing import Any

from .research_prompts import is_contextual_reaction_or_tsukkomi_message

REACTION_REPLY_HINT_BLOCK: str = (
    "この発言は直前の場面への感想・相槌です。\n"
    "対象は直前の場面の一番目立つ要素として補い、短く共感・同意で返してください。\n"
    "『何に？』『伝わらない』といった理解否認や、対象の説明要求は禁止です。\n"
    "推測が外れても笑いで済む言い方にしてください。\n"
    "良い例: 直前まで皆で眺めていた光景への「かわいそう」という一言には、"
    "その光景を対象として補って「ですよね…、あれはかわいそうです…」のように返す。"
)

_REPLY_PREFIX_RE = re.compile(
    r"^(?:（[^（）\n]{1,120}への返信）|（返信先の発言（「[^」\n]{1,200}」）に対して返信しています）)[\s\n]*"
)

# 指示語（これ・それ・あれ・この・その・あの・ここ・そこ等）
# 単独語・接続語直後を拾い、「こころ」「ここち」「そこなう」「このみ」「あれる」等の非指示語を除外する。
_DEMONSTRATIVE_CORE = (
    r"(?:こいつ|そいつ|あいつ|こちら|そちら|あちら|こっち|そっち|あっち|あそこ"
    r"|ここ(?!(?:ろ|ち|のつ))"
    r"|そこ(?!(?:な[いうえおっ]|ね[るたて]))"
    r"|この(?!(?:み|む|ま[しいれ]|ん[だで]))"
    r"|あれ(?!(?:る|た$|て[るい]))"
    r"|これ|それ|その|あの)"
)
_DEMONSTRATIVE_RE = re.compile(
    rf"(?:(?<![ぁ-んァ-ヶヴー\u4e00-\u9fffA-Za-z0-9])"
    rf"|(?:いや|でも|けど|やっぱ|やっぱり|まあ|まぁ|たしかに|ほんと|まじで?))"
    rf"{_DEMONSTRATIVE_CORE}"
)

# 名詞相当の語（漢字・2文字以上のカタカナ/英数字 + 任意敬称）に続く対象導入の助詞「は」「が」「を」
# 動詞接尾辞（「強がる」「上がる」等）の「が(る|っ|り)」は除外する。
_TARGET_PARTICLE_RE = re.compile(
    r"(?:[\u4e00-\u9fff]+|[ァ-ヶヴー]{2,}|[A-Za-z0-9]{2,})"
    r"(?:さん|くん|ちゃん|様|氏|先生|先輩)?"
    r"(?:[はを]|が(?![るっり]))"
)

# 鍵括弧での引用（「...」/『...』）
_QUOTE_RE = re.compile(r"[「『][^」』\n]{1,}[」』]")

# 敬称付きの対象名（「たくさん」は除外）
_HONORIFIC_RE = re.compile(
    r"[\u4e00-\u9fffァ-ヶヴーぁ-んA-Za-z0-9]{1,16}"
    r"(?:(?<!たく)さん|くん|ちゃん|様|氏|先生|先輩)"
)

# 中黒連結のカタカナ固有名詞
_NAKAGURO_KATAKANA_RE = re.compile(r"[ァ-ヶヴー]{2,}・[ァ-ヶヴー]{2,}")

# メンション（Discord 形式 / @ハンドル）
_MENTION_RE = re.compile(r"(?:<@!?\d+>|@[A-Za-z0-9_]{2,})")

def _strip_reply_annotation(text: str) -> str:
    """先頭の返信注釈プレフィックスを取り除いた本文を返す。"""
    raw = str(text or "").strip()
    if not raw:
        return ""
    stripped = _REPLY_PREFIX_RE.sub("", raw).strip()
    return stripped or raw


def has_explicit_target(text: str) -> bool:
    """感想・相槌の対象が発言内に明示されているかを構造のみで決定的に判定する。

    次のいずれかに該当すれば対象が明示されている（True）とみなす:
    1. 指示語（これ・それ・あれ・この・その・あの・ここ・そこ等）を含む
    2. 対象を導入する助詞の型（名詞相当の語に続く「は」「が」「を」）を含む
    3. 鍵括弧での引用、敬称付き名称、中黒連結カタカナ固有名詞、メンションを含む
    """
    body = _strip_reply_annotation(text)
    if not body:
        return False
    if _DEMONSTRATIVE_RE.search(body):
        return True
    if _TARGET_PARTICLE_RE.search(body):
        return True
    if _QUOTE_RE.search(body):
        return True
    if _HONORIFIC_RE.search(body):
        return True
    if _NAKAGURO_KATAKANA_RE.search(body):
        return True
    if _MENTION_RE.search(body):
        return True
    return False


def should_apply_reaction_reply_hint(
    text: str,
    *,
    intent_info: dict[str, Any] | None = None,
    context_lines: list[str] | None = None,
) -> bool:
    """対象省略の短文感想・相槌に対し、返信ヒントを注入すべきかを決定的に判定する。"""
    if not is_contextual_reaction_or_tsukkomi_message(
        text,
        intent_info=intent_info,
        context_lines=context_lines,
    ):
        return False
    return not has_explicit_target(text)


def build_reaction_reply_hint_block() -> str:
    """短文の感想・相槌に対する返信ヒント注入ブロックを返す。"""
    return REACTION_REPLY_HINT_BLOCK


__all__ = [
    "REACTION_REPLY_HINT_BLOCK",
    "has_explicit_target",
    "should_apply_reaction_reply_hint",
    "build_reaction_reply_hint_block",
]
