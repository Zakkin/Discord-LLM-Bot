"""異常返答・途切れ・非日本語・反復・時間帯矛盾などの検証モジュール。"""
from __future__ import annotations

import difflib
import re
import unicodedata
from typing import Iterable

from ..cleaner import (
    _normalize_compare_text,
    strip_markdown_artifacts,
)
from ..patterns import (
    looks_like_multi_turn_output,
    looks_like_prompt_leak,
    looks_like_reasoning_leak,
)

_MISDIRECTED_CONFUSION_RE = re.compile(
    r"(?:なんで|なぜ|どうして)\s*(?:いきなり|急に|突然)"
    r"|(?:何のことだか|なんのことだか|何の話だか|なんの話か).{0,8}(?:分かりません|わかりません|分からない|わからない)"
    r"|(?:いきなり|急に|突然).{0,12}(?:投げて|振って|言われて)(?:くる|こない|も)"
)


def looks_like_misdirected_confusion_reply(reply: str, *, is_reply_to_other_user: bool) -> bool:
    """他ユーザー宛て返信への応答で、自分宛てと誤認した困惑・無知表明をしていれば True。"""
    if not is_reply_to_other_user:
        return False

    return bool(_MISDIRECTED_CONFUSION_RE.search(str(reply or "")))


def looks_like_truncated_reply(text: str) -> bool:
    t = str(text or "").strip()
    if not t:
        return False

    # 1. 括弧が開いたまま閉じられていない（未閉じ括弧）のチェック
    bracket_pairs = [
        ("「", "」"),
        ("『", "』"),
        ("（", "）"),
        ("(", ")"),
        ("【", "】"),
        ("[", "]"),
        ("“", "”"),
    ]
    for open_b, close_b in bracket_pairs:
        if t.count(open_b) > t.count(close_b):
            return True

    # 引用符（"）が奇数個（未閉じ）の場合も途切れと判定
    if t.count('"') % 2 != 0:
        return True

    valid_endings = (
        "。", "！", "？", "…", "ー", "〜", "~", "」", "』", "）", ")", "]",
        "w", "W", "♡", "♪", "★", "☆", "✨", "💢", "💦", "❕", "❓",
        "笑", "爆", "😊", "😂", "🥺", "😭", "😤", "👍",
        "草",
        "やで", "やな", "やろ", "やねん", "せやな", "せやろ",
        "わ", "ぞ", "な", "さ", "よ", "ね", "か",
    )
    if t.endswith(valid_endings):
        return False

    if len(t) > 0:
        last_char = t[-1]
        if "\U0001f000" <= last_char <= "\U0001faff" or "\u2600" <= last_char <= "\u27bf":
            return False

    hanging_suffixes = (
        "は", "が", "を", "に", "へ", "と", "より", "から", "で",
        "や", "の", "けれど", "けど", "し", "たり", "だり",
        "て", "ながら", "つつ", "ば", "たら", "なら",
        "てい", "てお", "てあ", "てみ", "てしま",
        "という", "といった", "正しい", "思って", "だから", "しかし", "ただ", "そして",
        "、", ","
    )
    if t.endswith(hanging_suffixes):
        return True

    if len(t) >= 30:
        return True

    return False


# 日本語（常用・人名・JIS漢字）では使われない簡体字専用文字のパターン
_SIMPLIFIED_CHINESE_CHARS_RE = re.compile(
    r"["
    r"劲儿这们吗对说么过还让给欢买卖车东马鸟鸡鱼门间问闻关开"
    r"电飞风见观视话语读书认识记设议论讲爱亲觉惊叹乐忧恼师"
    r"孙爷奶妈爸业产务动劳办庆应庙废亿两够现边远进运连迟适"
    r"选际阳阴队阶陆陈险实头长"
    r"]"
)

# 日中同形漢字を含んでいても中国語文法・語彙として混入しやすいフレーズ（例: 劲儿, 为什么, 怎么, 觉得, 已经 等）
_CHINESE_PHRASE_LEAK_RE = re.compile(
    r"(?:"
    r"劲儿|一点儿|一会儿|这儿|那儿|哪儿|"
    r"为什么|怎么(?:样|办|回事)?|什么(?:意思|时候)?|"
    r"觉得|已经|虽然|但是|因为|(?<![のたる])所以|如果|或者|而且|"
    r"可以|没有|不是|就是|还是|真是|太好了|"
    r"大家(?:好|都)|非常(?:感謝|感谢|好)|"
    r"[一-龠]{1,4}了吗|[一-龠]{1,4}了吧|[一-龠]{1,4}了呢"
    r")"
)


def contains_chinese_leak(text: str) -> bool:
    """テキスト内に中国語（簡体字専用漢字または中国語固有フレーズ）が混入しているか判定する（英語は許容）。"""
    raw = str(text or "").strip()
    if not raw:
        return False

    # URLやメンションは除外して判定
    cleaned = re.sub(r"https?://\S+|<@!?\d+>|<#\d+>", "", raw)
    if _SIMPLIFIED_CHINESE_CHARS_RE.search(cleaned):
        return True
    if _CHINESE_PHRASE_LEAK_RE.search(cleaned):
        return True
    return False


def looks_like_non_japanese_reply(text: str) -> bool:
    t = str(text or "").strip()
    if not t:
        return False

    scrubbed = re.sub(r"https?://\S+|www\.\S+", "", t)
    scrubbed = re.sub(r"`[^`]*`|```.*?```", "", scrubbed, flags=re.DOTALL)
    scrubbed = re.sub(r"<@!?\d+>|<#[0-9]+>|<:[^:]+:\d+>", "", scrubbed)
    japanese_chars = len(re.findall(r"[\u3040-\u30ff\u3400-\u9fff]", scrubbed))
    ascii_letters = len(re.findall(r"[A-Za-z]", scrubbed))

    # 日本語が一切なく、英字が6文字以上ある場合は確実に非日本語
    if japanese_chars == 0 and ascii_letters >= 6:
        return True

    # 日本語が極端に少なく（1〜2文字）、英字が圧倒的（10文字以上で全体の60%以上）な場合（例: I'll adjust to include "コ）
    total = ascii_letters + japanese_chars
    if total > 0 and ascii_letters >= 10 and ascii_letters / total >= 0.60 and ascii_letters >= japanese_chars * 3:
        return True

    if contains_chinese_leak(scrubbed):
        return True

    return False


def looks_like_unusable_assistant_reply(text: str) -> bool:
    from ..sanitizer import sanitize_generated_reply

    t = strip_markdown_artifacts(sanitize_generated_reply(text))
    compact = re.sub(r"\s+", "", t).strip()
    if not compact:
        return True
    if compact in {"…", "……", "...", "。。。", "。。", "ー", "act"}:
        return True
    # カンマ区切りの英数字トークン列（スタイルタグ漏れ）を検出する。
    # 先頭カンマあり・なし両方に対応し、「スタイル指示らしいキーワード」を含む場合はすべて unusable とする。
    # 例: ", validate_first, no_echo"  "direct, short"  "casual_japanese"
    _STYLE_TAG_MARKERS = (
        "short",
        "minimal",
        "reaction",
        "clarify",
        "answer",
        "validate",
        "direct",
        "tease",
        "no_echo",
        "noecho",
        "casual",
        "japanese",
        "echo",
        "style",
        "action",
    )
    if re.fullmatch(
        r"[,，]*(?:[A-Za-z][A-Za-z0-9_-]*)(?:[,，]+[A-Za-z][A-Za-z0-9_-]*){0,8}[,，]*＊?",
        compact,
    ):
        lowered = compact.lower().replace("-", "_")
        if any(marker in lowered for marker in _STYLE_TAG_MARKERS):
            return True
    if len(compact) <= 24 and re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", compact):
        return True
    # 引用符の残骸や英文の混ざったゴミ（例: ぴゃっ", "〜なんですよ…！", avoids "わね…！" 等）を検出
    if re.search(r'["”」』][\s,，/／]+["“「『]', t) or re.search(r'["”」』][\s,，/／]+(?:avoids?|uses?|and|or|not)\b', t, flags=re.IGNORECASE):
        return True
    if re.search(r'\b(?:avoids?|uses?)\s+["“「『]', t, flags=re.IGNORECASE):
        return True
    return False


def looks_like_mimicked_kaomoji_or_hanging_tail(
    reply: str,
    *,
    user_text: str = "",
) -> bool:
    """サニタイズ後もなお相手固有の顔文字や不自然な語尾エコーが残存しているかを判定する。"""
    r = str(reply or "").strip()
    u = str(user_text or "").strip()
    if not r:
        return False

    if u:
        from ..cleaner import extract_kaomoji_candidates
        user_kaomojis = extract_kaomoji_candidates(u)
        try:
            from lib.config_utils import cfg
            allowed = set(cfg("ALLOWED_KAOMOJI", []) or [])
        except Exception:
            allowed = set()
        for k in user_kaomojis:
            if k not in allowed and k in r:
                return True
    # ぶら下がり語尾（接続助詞＋さあ/さ等）の残存チェック
    if re.search(
        r"(?:なんですけど|んですけど|だけど|ですが|だが|けれど|けれども|のに)[、，\s]*(?:さあ|さ)[!！…\.\?？~〜\s]*$",
        r,
    ):
        return True
    # 単独のぶら下がり「、さあ」「、さ」が文末に残っている場合
    if re.search(r"[、，\s]+(?:さあ|さ)[!！…\.\?？~〜\s]*$", r):
        return True
    return False


def looks_like_false_style_accusation(
    reply: str,
    *,
    user_text: str = "",
) -> bool:
    """サニタイズ後もなお相手が使っていない顔文字や語尾への冤罪指摘が残存しているかを判定する。"""
    r = str(reply or "").strip()
    u = str(user_text or "").strip()
    if not r or not u:
        return False

    from ..cleaner import (
        _FALSE_KAOMOJI_SINGLE_PATTERN,
        _FALSE_QUOTE_TAIL_PATTERN,
        _FALSE_STYLE_COMPOUND_PATTERN,
        _is_preceded_by_third_party_subject,
        _normalize_tail_quote_term,
        _user_has_kaomoji_or_emoji,
    )

    user_has_kaomoji = _user_has_kaomoji_or_emoji(u)
    if not user_has_kaomoji:
        for m in _FALSE_STYLE_COMPOUND_PATTERN.finditer(r):
            if not _is_preceded_by_third_party_subject(r, m.start()):
                return True
        for m in _FALSE_KAOMOJI_SINGLE_PATTERN.finditer(r):
            if not _is_preceded_by_third_party_subject(r, m.start()):
                return True

    for m in _FALSE_QUOTE_TAIL_PATTERN.finditer(r):
        if not _is_preceded_by_third_party_subject(r, m.start()):
            quote_term = _normalize_tail_quote_term(m.group(2))
            if quote_term and quote_term not in u:
                return True

    return False


def looks_like_abnormal_assistant_reply(text: str, *, user_text: str = "") -> bool:
    t = str(text or "").strip()
    if not t:
        return True
    if (
        looks_like_prompt_leak(t)
        or looks_like_reasoning_leak(t)
        or looks_like_multi_turn_output(t)
        or looks_like_non_japanese_reply(t)
        or looks_like_unusable_assistant_reply(t)
        or looks_like_mimicked_kaomoji_or_hanging_tail(t, user_text=user_text)
        or looks_like_false_style_accusation(t, user_text=user_text)
    ):
        return True
    bad_markers = (
        "判定結果を生成できませんでした",
        "ファクトチェック中にエラーが発生しました",
        "Traceback (most recent call last)",
    )
    return any(marker in t for marker in bad_markers)


def _extract_final_clause_core(text: str) -> str:
    """文末の結び・オチ節を抽出し、主語プレフィックスや語尾の丁寧語・助動詞を除去した内容語コアを返す。"""
    raw = str(text or "").strip()
    if not raw:
        return ""
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    last_line = lines[-1] if lines else raw
    clauses = [c.strip() for c in re.split(r"[、。,.!！?？…\n]+", last_line) if c.strip()]
    if not clauses:
        clauses = [last_line.strip()]

    from lib.config_utils import cfg
    first_person = str(cfg("BOT_FIRST_PERSON", "") or "").strip()
    pattern = (
        r"(?:なんですよね|なんですよ|んですよね|んですよ|なんです|ですよね|"
        r"ました|でした|だった|かった|ですよ|ですね|ますよ|ますね|です|ます|"
        r"だよ|だね|なのだ|のだ|のよ|わよ|わね|ぜ|ぞ|さ|ね|よ|な|か)+$"
    )

    def _strip_clause_core(c_text: str) -> str:
        cn = _normalize_compare_text(c_text)
        if first_person:
            cn = re.sub(rf"^(?:{re.escape(first_person)}|私|あたし|自分|ぼく|僕)[はもの]", "", cn)
        else:
            cn = re.sub(r"^(?:私|あたし|自分|ぼく|僕)[はもの]", "", cn)
        return re.sub(pattern, "", cn)

    accum = ""
    for i in range(len(clauses) - 1, -1, -1):
        accum = clauses[i] + accum
        core = _strip_clause_core(accum)
        if len(core) >= 8:
            return core
    return _strip_clause_core(accum)


def looks_like_similar_to_previous_reply(previous_reply: str | None, new_reply: str | None) -> bool:
    """前回返答と今回の返答が過度に重複・金太郎飴構文になっていないかを判定する。"""
    prev_n = _normalize_compare_text(previous_reply or "")
    new_n = _normalize_compare_text(new_reply or "")
    if not prev_n or not new_n:
        return False

    if prev_n == new_n:
        return True
    if len(prev_n) >= 12 and (new_n in prev_n or prev_n in new_n):
        return True

    # 全体類似度が著しく高い（80%以上の一致）
    if len(prev_n) >= 20 and len(new_n) >= 20:
        if difflib.SequenceMatcher(None, prev_n, new_n).ratio() >= 0.80:
            return True

    # 段落単位での前回Bot発言コピー検知（後半段落や一部段落の丸写し）
    new_paragraphs = [p.strip() for p in re.split(r"\n+", str(new_reply or "")) if p.strip()]
    prev_paragraphs = [p.strip() for p in re.split(r"\n+", str(previous_reply or "")) if p.strip()]
    for p in new_paragraphs:
        pn = _normalize_compare_text(p)
        if len(pn) >= 18:
            if pn in prev_n:
                return True
            for pp in prev_paragraphs:
                ppn = _normalize_compare_text(pp)
                if len(ppn) >= 18 and difflib.SequenceMatcher(None, pn, ppn).ratio() >= 0.85:
                    return True

    # 結びの文・オチ節の金太郎飴検知（ある程度長さのある返答同士で比較）
    if len(prev_n) >= 15 and len(new_n) >= 15:
        c1 = _extract_final_clause_core(previous_reply or "")
        c2 = _extract_final_clause_core(new_reply or "")
        if (len(c1) >= 4 and len(c2) >= 4 and c1 == c2) or (len(c1) >= 6 and len(c2) >= 6):
            matcher = difflib.SequenceMatcher(None, c1, c2)
            ratio = matcher.ratio()
            longest = matcher.find_longest_match(0, len(c1), 0, len(c2))
            if ratio >= 0.70 and longest.size >= 4:
                return True

    return False


_looks_too_similar_to_previous_reply = looks_like_similar_to_previous_reply


def _split_sentences_preserve_endings(text: str) -> list[str]:
    """文末記号（。．！？!?）および改行で文を分割し、末尾記号を保持したリストを返す。"""
    raw = str(text or "")
    if not raw.strip():
        return []

    sentences: list[str] = []
    start = 0
    quote_depth = 0
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch in ("「", "『"):
            quote_depth += 1
            i += 1
            continue
        if ch in ("」", "』"):
            if quote_depth > 0:
                quote_depth -= 1
            i += 1
            continue
        if ch == "\n":
            quote_depth = 0
            while i + 1 < n and raw[i + 1] == "\n":
                i += 1
            part = raw[start : i + 1].strip()
            if part:
                sentences.append(part)
            start = i + 1
            i += 1
            continue
        if quote_depth == 0 and ch in ("。", "．", "！", "？", "!", "?"):
            while i + 1 < n and raw[i + 1] in ("。", "．", "！", "？", "!", "?"):
                i += 1
            part = raw[start : i + 1].strip()
            if part:
                sentences.append(part)
            start = i + 1
            i += 1
            continue
        i += 1

    tail = raw[start:].strip()
    if tail:
        sentences.append(tail)
    return sentences


def _normalize_sentence_for_repeat(sentence: str) -> str:
    """文単位の反復比較用に空白・句読点・記号・絵文字を除去して正規化する。"""
    text = unicodedata.normalize("NFKC", str(sentence or ""))
    out: list[str] = []
    for ch in text:
        if ch.isspace() or ch in ("\u200d", "\ufe0e", "\ufe0f"):
            continue
        if unicodedata.category(ch)[0] in ("P", "S", "Z", "C"):
            continue
        out.append(ch.lower())
    return "".join(out)


def find_repeated_reply_sentence(
    recent_texts: Iterable[str] | None,
    candidate: str | None,
    *,
    min_chars: int = 10,
    threshold: float = 0.85,
) -> str | None:
    """直近の Bot 返信群（recent_texts）と文単位で重複・反復している candidate 内の文を返す。

    。！？と改行で文を分割し、空白・句読点・絵文字を除いて正規化した上で、
    正規化後の長さが min_chars 以上の candidate 側の文について、recent_texts 側の
    いずれかの文と difflib.SequenceMatcher の類似度が threshold 以上であれば
    最初に見つかった candidate の原文（末尾記号付き）を返す。無ければ None。
    """
    cand_raw = str(candidate or "").strip()
    if not cand_raw or not recent_texts:
        return None

    recent_list = [recent_texts] if isinstance(recent_texts, str) else list(recent_texts)
    recent_norms: list[str] = []
    for recent in recent_list:
        recent_str = str(recent or "").strip()
        if not recent_str:
            continue
        for r_sent in _split_sentences_preserve_endings(recent_str):
            r_norm = _normalize_sentence_for_repeat(r_sent)
            if r_norm:
                recent_norms.append(r_norm)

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


def looks_like_time_of_day_contradiction(
    reply: str,
    *,
    current_hour: int | None = None,
    user_text: str = "",
) -> bool:
    """
    返答が現在の時間帯（JST時）と著しく矛盾する状況描写や挨拶を含んでいるかを判定する。
    例: 夜・深夜（18時〜翌朝4時）に、ユーザーが朝について言及していないのに「朝から」「おはよう」「今朝」などと決めつける場合。
    """
    if not reply:
        return False

    if current_hour is None:
        from lib.date_utils import now_jst
        current_hour = now_jst().hour

    reply_raw = str(reply).strip()
    user_raw = str(user_text).strip()

    # 夜・深夜（18時〜翌朝4時）の判定
    if current_hour >= 18 or current_hour <= 4:
        morning_user_markers = ("朝", "あさ", "morning", "早朝", "今朝")
        user_mentions_morning = any(m in user_raw for m in morning_user_markers)
        if not user_mentions_morning:
            morning_reply_markers = (
                "朝から", "朝っぱら", "あさから", "おはよう", "今朝は", "朝ご飯", "朝ごはん", "朝飯",
                "朝早く", "朝の光", "朝一番",
            )
            if any(marker in reply_raw for marker in morning_reply_markers):
                return True

    # 朝・日中（6時〜16時）の判定
    elif 6 <= current_hour <= 16:
        evening_user_markers = ("夜", "よる", "晩", "ばん", "night", "今夜", "夕方")
        user_mentions_night = any(m in user_raw for m in evening_user_markers)
        if not user_mentions_night:
            night_reply_markers = (
                "こんばんは", "今夜は", "夜遅く", "おやすみ", "夜分",
            )
            if any(marker in reply_raw for marker in night_reply_markers):
                return True

    return False
