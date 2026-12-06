"""短文の感想への理解否認応答の生成後ガード（§192, front/discord 節89）。

入力が「短文の感想」に該当するかの判定および再生成指示文の正は
§191（harness.agent.prompt_parser.prompt_manager.reaction_reply_hint）に委譲し、
本モジュールは返信文側の理解否認・説明要求パターン検出と1回限りの再生成ガードを提供する。
"""
from __future__ import annotations

import re
from typing import Any, Awaitable, Callable, Sequence

from harness.agent.prompt_parser.prompt_manager import (
    reaction_reply_hint as _reaction_reply_hint,
)

DEFAULT_DENIAL_REPLY_GUARD_ENABLED: bool = True
DENIAL_GUARD_TARGET_PATHS: frozenset[str] = frozenset({"normal", "reply"})

# 段階0-c の棚卸しに基づく返信文側の理解否認・説明要求パターン集合
# （特定の入力単語への決め打ちは含めない）
_DENIAL_REPLY_PATTERNS: tuple[re.Pattern[str], ...] = (
    # 1. 伝達否認（「伝わってこない」「伝わらない」「伝わりません」等）
    re.compile(
        r"伝わ(?:って(?:こ|来)(?:ない|ん)|って(?:き|来)ません|ら(?:ない|なく|ん)|りません)"
    ),
    # 2. 短文・一言を理由にした理解否認（「その一言で言われても…」「それだけじゃ分から…」等）
    re.compile(
        r"(?:その一言|一言だけ|それだけ|急にそう|突然そう)(?:で|を|じゃ|では)?(?:言われても|出されても|じゃ|では)"
        r"[^\n。！？?!]{0,16}(?:伝わって(?:こ|来|き)|伝わら|伝わりません|分か(?:ら|りません)|わか(?:ら|りません)|ピンとこ|つかめ|掴め|察せ|理解でき)"
    ),
    # 3. 話題・対象そのものの無知・理解否認（sanitizer.py / validation.py の棚卸し系統）
    re.compile(
        r"(?:何のこと|なんのこと|何の話|なんの話|誰のこと|だれのこと|意図が)"
        r"[^\n。！？?!]{0,12}(?:分かりません|わかりません|分からない|わからない|わからん|分からん|つかめない|掴めない|理解できない|理解できません)"
    ),
    # 4. 対象の説明要求（「何に○○んですか」「何が○○んですか」「何の○○んですか」等、任意語）
    re.compile(
        r"何(?:に(?:対して|ついて)?|が|の)"
        r"[^\n。！？?!、，,]{1,20}"
        r"(?:(?:ん|の|なん|なの)(?:ですか|でしょうか|すか)|(?:なの|んだ|のか|の)[？?])"
    ),
    # 5. 短縮形の対象説明要求（「何に？」「何が？」「何のことですか」「何の話ですか」等）
    re.compile(
        r"(?:^|[\s、，。！？!?\n])(?:え[っ]?[、，\s]*)?何(?:に|が)(?:…|\.{2,})*[？?]"
    ),
    re.compile(
        r"何(?:のこと|の話|の事|の件)(?:ですか|でしょうか|なんですか|なのですか|なの[？?]|だ[？?]|って[？?])"
    ),
    # 6. 意味・趣旨の説明要求および理解否認（「どういう意味ですか」「どういうことですか」等）
    re.compile(
        r"どういう(?:意味|こと|事|話)"
        r"(?:ですか|でしょうか|なんですか|なのですか|なの[？?]|だ[？?]|なんだ[？?]|すか|[？?]"
        r"|(?:なの)?か[^\n。！？?!]{0,8}(?:分かりません|わかりません|分からない|わからない))"
    ),
    re.compile(
        r"何を(?:言っ|おっしゃっ|指し)(?:て(?:いる|る)|たい)"
        r"(?:(?:ん|の)(?:ですか|でしょうか|か[？?]?|[？?])"
        r"|のか[^\n。！？?!]{0,8}(?:分かりません|わかりません|分からない|わからない))"
    ),
)

def contains_denial_reply_pattern(reply_text: str | None) -> bool:
    """返信文が理解否認・説明要求の表現を含むかを判定する純関数（§192）。

    ユーザー入力文やゲート設定は参照せず、返信候補文のみを決定的に検査する。
    """
    text = str(reply_text or "").strip()
    if not text:
        return False
    return any(pattern.search(text) is not None for pattern in _DENIAL_REPLY_PATTERNS)


def is_short_reaction_input(
    user_text: str | None,
    *,
    intent_info: dict[str, Any] | None = None,
    context_lines: Sequence[str] | None = None,
) -> bool:
    """§191 の判定関数に委譲し、入力が「短文の感想」に該当するかを返す（fail-open）。"""
    raw = str(user_text or "").strip()
    if not raw:
        return False
    ctx = list(context_lines) if context_lines else None
    try:
        return bool(
            _reaction_reply_hint.should_apply_reaction_reply_hint(
                raw,
                intent_info=intent_info,
                context_lines=ctx,
            )
        )
    except Exception:
        return False


def build_denial_reply_deliberation_note() -> str:
    """短文の感想への理解否認応答を検知した際の再生成用再考注記を組み立てる（§192）。

    再生成指示文の本体は §191（reaction_reply_hint.build_reaction_reply_hint_block）を参照する。
    """
    hint_block = str(_reaction_reply_hint.build_reaction_reply_hint_block() or "").strip()
    return (
        "\n\n[再考注記: 直前の返信候補は、短文の感想に対して理解否認や説明要求で返していたため破棄されました。\n"
        f"{hint_block}]"
    )


async def apply_denial_reply_guard(
    *,
    reply: str,
    user_text: str,
    intent_info: dict[str, Any] | None = None,
    context_lines: Sequence[str] | None = None,
    budget_exceeded: bool = False,
    record_budget_skip_fn: Callable[[str], None] | None = None,
    invoke_regenerate_fn: Callable[
        [Callable[..., Awaitable[str]], str], Awaitable[str]
    ] | None = None,
    regenerate_fn: Callable[..., Awaitable[str]] | None = None,
    is_unacceptable_retry_fn: Callable[[str], bool] | None = None,
) -> tuple[str, str]:
    """短文の感想への理解否認応答を1回だけ再生成する生成後ガード（§192）。

    戻り値:
        (採用テキスト, outcome)
        outcome は "not_applicable" | "skipped_budget" | "regenerated" | "kept_original"
    """
    if not is_short_reaction_input(
        user_text,
        intent_info=intent_info,
        context_lines=context_lines,
    ):
        return reply, "not_applicable"
    if not contains_denial_reply_pattern(reply):
        return reply, "not_applicable"
    if budget_exceeded:
        if record_budget_skip_fn is not None:
            record_budget_skip_fn("denial_guard_regen")
        return reply, "skipped_budget"
    if regenerate_fn is None or invoke_regenerate_fn is None:
        return reply, "kept_original"
    delib_note = build_denial_reply_deliberation_note()
    try:
        retry_reply = await invoke_regenerate_fn(regenerate_fn, delib_note)
    except Exception:
        return reply, "kept_original"
    retry_clean = str(retry_reply or "").strip()
    if not retry_clean or contains_denial_reply_pattern(retry_clean):
        return reply, "kept_original"
    if is_unacceptable_retry_fn is not None:
        try:
            if is_unacceptable_retry_fn(retry_clean):
                return reply, "kept_original"
        except Exception:
            pass
    return retry_reply, "regenerated"


__all__ = [
    "DEFAULT_DENIAL_REPLY_GUARD_ENABLED",
    "DENIAL_GUARD_TARGET_PATHS",
    "contains_denial_reply_pattern",
    "is_short_reaction_input",
    "build_denial_reply_deliberation_note",
    "apply_denial_reply_guard",
]
