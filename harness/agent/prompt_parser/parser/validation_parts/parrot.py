"""オウム返し・自己投影ミラーリング・他者発言パクり検知モジュール。"""
from __future__ import annotations

import difflib
import re
from typing import Optional, Sequence

from ..cleaner import (
    _normalize_compare_text,
    _normalize_topic_echo_text,
    _opening_echo_fragment,
    extract_effective_first_clause,
    strip_leading_interjections,
)
from . import VALIDATION_LOG as log

def _is_validation_ending_clause(clause: str) -> bool:
    c = str(clause or "").strip()
    return bool(
        re.search(
            r"(?:"
            r"[のん]ですね|[のん]ですか|ですね|ですか|だね|だよね|ますね|ましたね|"
            r"てしまった[のん]?|ちゃった[のん]?|[しされ]たんですね|[しされ]たんですか|"
            r"[たて]んです[かね]|てきたんです[かね]|てたんです[かね]|ていたんです[かね]|"
            r"[たて]んですね|てきたんですね|てたんですね|ていたんですね|"
            r"たのですね|たのですか|てきたのですね|てきたのですか|"
            r"[のん]?ですけど|[のん]?なんですけど|[のん]?ですが|[のん]?なんですが|"
            r"[のん]?だけど|[のん]?なんだけど|[のん]?だが|[のん]?なんだが"
            r")",
            c,
        )
    )


def _is_short_noun_reaction_clause(clause: str) -> bool:
    """短い名詞・ボケ・単語提示に対する感嘆・ツッコミ・受容語尾（〜か…！、〜とは…！、〜！、〜…！等）を判定する。"""
    c = str(clause or "").strip()
    return bool(
        re.search(
            r"(?:"
            r"か…！|か！|かぁ|かよ|か…|とは…！|とは！|って…！|ってこと[かね]|ですか…！|ですね…！|"
            r"[!！…]+[0-9A-Za-zぁ-んァ-ヶ一-龥]*|"
            r"(?:か|とは|って)$"
            r")",
            c,
        )
    )


def _is_compliance_or_acceptance_clause(clause: str) -> bool:
    """相手の注意・依頼・約束・ルール指摘に対して、AIが受容・承諾・遵守する返答であるかを判定する。"""
    c = str(clause or "").strip()
    return bool(
        re.search(
            r"(?:"
            r"約束[、を]*[しっか]*り?守[るりっ]|"
            r"[気配]をつけ[るますて]|"
            r"言われた通りに[するし]|"
            r"安心してください|"
            r"使わない[よう]*にする|"
            r"もう[しませ]*[んない]|"
            r"ごめんなさい|すみません|"
            r"了解[ですした]*|承知[いたしま]*[すした]"
            r")",
            c,
        )
    )


def _is_greeting_or_introduction_clause(clause: str) -> bool:
    """相手の挨拶・自己紹介・友好的な声かけ（初めまして、よろしく、仲良く等）を判定する。"""
    c = str(clause or "").strip()
    return bool(
        re.search(
            r"(?:"
            r"初めまして|はじめまして|"
            r"こんにちは|こんばん[はわ]|おはよう[ございま]*[すした]*|"
            r"よろしく[お願ねが]*[い致しま]*[すした]*|"
            r"仲良[くし]*[ましょ]*[うね]*|"
            r"いらっしゃい|ようこそ|"
            r"(?:どうぞ|今後とも)[、\s]*よろしく"
            r")",
            c,
        )
    )


def _match_rhetorical_question_tsukkomi(text: str) -> re.Match[str] | None:
    """文頭（感嘆詞除去後）が反問・ツッコミ形式（『〇〇？！』『〇〇…！？』『〇〇?!』等）であるかを判定しマッチを返す。"""
    raw = str(text or "").strip()
    if not raw:
        return None
    first_line = raw.splitlines()[0] if raw else ""
    line = strip_leading_interjections(first_line) or first_line
    # 冒頭1〜20文字の名詞・語句に続き、疑問符と感嘆符の双方が組み合わさった反問ツッコミ記号（？！、！？、?!、!?等）を検出
    return re.match(
        r"^([^、。,.!！?？…\n]{1,20})(?:…|\.{2,})*(?:[?？]+[!！]+|[!！]+[?？]+)",
        line,
    )


def _is_rhetorical_question_tsukkomi_reply(
    user_text: str,
    assistant_text: str,
    overall_ratio: float,
) -> bool:
    """文頭で相手の言葉を反問・ツッコミ（『〇〇？！』『〇〇…！？』等）して後続で独自の展開を述べる返答であるかを判定する。"""
    raw_text = str(assistant_text or "").strip()
    if len(raw_text) < 15 or overall_ratio >= 0.50:
        return False

    match = _match_rhetorical_question_tsukkomi(raw_text)
    if not match:
        return False

    # 文頭のツッコミ節以降の展開（tail）の長さを検証
    matched_phrase = match.group(0)
    idx = raw_text.find(matched_phrase)
    if idx < 0:
        tail_len = len(raw_text) - len(matched_phrase)
    else:
        tail_len = len(raw_text) - (idx + len(matched_phrase))
    # 全体長20文字以上なら後半12文字以上、全体長15文字以上なら後半8文字以上で保護
    if len(raw_text) >= 20 and tail_len >= 12:
        return True
    if len(raw_text) >= 15 and tail_len >= 8:
        return True
    return False


_CONTRAST_PREMISE_TSUKKOMI_KEYWORDS = (
    "言ってるのに",
    "言ってんのに",
    "書いてるのに",
    "聞いてるのに",
    "言ったのに",
    "聞いたのに",
    "すり替わっ",
    "すりかえ",
    "すり替え",
    "変わっちゃっ",
    "変わって",
    "前提",
    "自分から",
    "なんで",
    "何で",
    "なのに",
    "いくらなんでも",
    "無理やり",
    "無理矢理",
    "理論",
)


def _is_contrast_premise_tsukkomi_reply(
    assistant_text: str,
    overall_ratio: float,
) -> bool:
    """相手や返信元のフレーズを引用・対比して論理ツッコミを入れている正常な返答であるかを判定する。"""
    raw = str(assistant_text or "").strip()
    if len(raw) < 35 or overall_ratio >= 0.55:
        return False

    return any(kw in raw for kw in _CONTRAST_PREMISE_TSUKKOMI_KEYWORDS)


def _looks_like_opening_topic_echo(user_text: str, assistant_text: str) -> bool:
    user = _normalize_topic_echo_text(user_text)
    head = _opening_echo_fragment(assistant_text)
    if len(head) < 2 or len(head) > 16 or not user:
        return False

    # アシスタント返答が十分に長く（20文字以上）、自然な受容・共感文（〜なんですね等）や
    # 承諾・遵守文（約束守るよ、気をつけるね等）で後半に独立した展開がある場合は過剰検知を防止する
    raw_text = str(assistant_text or "").strip()
    first_line = raw_text.splitlines()[0] if raw_text else ""
    effective_line = strip_leading_interjections(first_line) or first_line
    first_sentence = re.split(r"[。!！?？]", effective_line, maxsplit=1)[0].strip()
    first_clause = re.split(r"[、。,.!！?？…]", effective_line, maxsplit=1)[0].strip()
    raw_first_sentence = re.split(r"[。!！?？]", first_line, maxsplit=1)[0].strip()
    raw_first_clause = re.split(r"[、。,.!！?？…]", first_line, maxsplit=1)[0].strip()
    is_validation = (
        _is_validation_ending_clause(first_sentence)
        or _is_validation_ending_clause(first_clause)
        or _is_validation_ending_clause(raw_first_sentence)
        or _is_validation_ending_clause(raw_first_clause)
    )
    is_acceptance = (
        _is_compliance_or_acceptance_clause(first_sentence)
        or _is_compliance_or_acceptance_clause(first_clause)
        or _is_compliance_or_acceptance_clause(raw_first_sentence)
        or _is_compliance_or_acceptance_clause(raw_first_clause)
    )
    is_noun_reaction = (
        len(user) <= 20
        and (
            _is_short_noun_reaction_clause(first_sentence)
            or _is_short_noun_reaction_clause(first_clause)
            or _is_short_noun_reaction_clause(raw_first_sentence)
            or _is_short_noun_reaction_clause(raw_first_clause)
        )
        and (len(raw_text) - len(first_sentence) >= 15)
    )
    is_greeting = (
        _is_greeting_or_introduction_clause(first_sentence)
        or _is_greeting_or_introduction_clause(first_clause)
        or _is_greeting_or_introduction_clause(raw_first_sentence)
        or _is_greeting_or_introduction_clause(raw_first_clause)
    )
    user_has_greeting = _is_greeting_or_introduction_clause(user)
    if (is_validation or is_acceptance or is_noun_reaction or (is_greeting and user_has_greeting)) and len(raw_text) >= 15:
        return False

    u_norm = _normalize_compare_text(user_text)
    a_norm = _normalize_compare_text(raw_text)
    overall_ratio = difflib.SequenceMatcher(None, u_norm, a_norm).ratio() if u_norm and a_norm else 0.0

    # 反問・ツッコミ（『〇〇？！』『〇〇…！？』等）で後半に展開がある場合はオウム返しから除外
    if _is_rhetorical_question_tsukkomi_reply(user_text, assistant_text, overall_ratio):
        return False

    # 前提すり替え・対比ツッコミ（『〇〇さんは「〜」って言ってるのに、なんで自分から〜にすり替わってるんですか』等）の保護
    if _is_contrast_premise_tsukkomi_reply(assistant_text, overall_ratio):
        return False

    # 文頭の名詞提示（例: 「鈴カステラ、〜」「〇〇……！〜」等）であり、
    # 返答全体が十分に長く（20文字以上）、全体の類似度が低い（0.50未満）場合はトピック受容・主題提示として保護
    if len(raw_text) >= 20 and overall_ratio < 0.50:
        raw_head = re.sub(
            r"(?:だよな|だろ|だよ|なのか|なの|だと|だな|って|とは|という|か|ね|な|だ)$",
            "",
            extract_effective_first_clause(assistant_text),
        ).strip()
        match_targets = [t for t in (raw_head, head) if t]
        for m_target in match_targets:
            if re.match(rf"^{re.escape(m_target)}[、,\s…!！?？はってもをがに]", effective_line):
                if not re.match(rf"^{re.escape(m_target)}[?？]+(?![!！])", effective_line):
                    return False

    if head in user:
        return True
    if len(head) < 4:
        return False

    longest = difflib.SequenceMatcher(None, head, user).find_longest_match(0, len(head), 0, len(user))
    return longest.a == 0 and longest.size >= max(4, int(len(head) * 0.50))


_SELF_PROJECTION_SUBJECT_RE = re.compile(
    r"^(?:私|わたし|あたし|僕|ぼく|俺|おれ|自分|うち)も(?:[、,\s])*(?:毎回|いつも|よく|ついつい|つい|やっぱり|同じく|結構|わりと|だいたい|基本)?"
)
_SELF_PROJECTION_HABIT_ENDING_RE = re.compile(
    r"(?:"
    r"(?:派|タイプ|方|クチ|人間|たち|質)(?:なんですよね|なんですよ|んですよね|んですよ|なんです|ですよね|ですよ|ですね|だよ|だね|だわ|です|だ)|"
    r"(?:しちゃう|してしまう|してる|している|ちゃう|ておく|てみる)(?:派|タイプ|方|なんですよね|なんですよ|んですよね|んですよ|んです)"
    r")(?:[…!！?？。♪✨\s])*$"
)
_SELF_PROJECTION_GENERIC_WORDS = {
    "わたし", "あたし", "僕", "ぼく", "俺", "おれ", "自分", "うち", "毎回", "いつも", "ついつい", "やっぱり", "同じく",
    "結構", "わりと", "だいたい", "基本", "安心", "タイプ", "人間", "確認", "普通", "普段",
}
_CONTENT_STEM_RE = re.compile(r"[一-龠々]{2,}|[ァ-ヴー]{2,}|[A-Za-z0-9]{2,}")


def _looks_like_self_projection_mirror_echo(user_text: str, assistant_text: str) -> bool:
    """相手の表層的な行動ワードだけを拾い、『私も毎回〇〇して安心してる派なんですよ…！』のように
    主語を自分にすり替えて同調するだけの1文自己投影ミラーリング（実質オウム返し）を検出する。
    """
    raw_user = str(user_text or "").strip()
    raw_assistant = str(assistant_text or "").strip()
    if not raw_user or not raw_assistant:
        return False

    # 1. 長文や複数文で独自の展開がある場合は除外（短文1文のミラーリングのみ対象）
    if len(raw_assistant) > 55:
        return False

    effective_line = strip_leading_interjections(raw_assistant) or raw_assistant
    sentences = [s.strip() for s in re.split(r"[。!！?？\n]+", effective_line) if s.strip()]
    if len(sentences) > 1:
        return False

    # 2. 相手がAI自身の好み・属性・派閥を質問している場合（例: 「どっち派？」「君はどうしてる？」）は正常な回答なので除外
    if any(q in raw_user for q in ("?", "？", "何派", "どっち派", "どんなタイプ", "君は", "あなたは", "お前は", "どうしてる")):
        return False

    # 3. 文頭が「(一人称)も(毎回/いつも)...」で始まり、文末が「〜派/タイプなんですよ」等の属性・習慣構文であるか
    if not _SELF_PROJECTION_SUBJECT_RE.search(effective_line):
        return False

    if not _SELF_PROJECTION_HABIT_ENDING_RE.search(effective_line):
        return False

    # 4. アシスタント文中の内容語（2文字以上の漢字・カタカナ・英数字）を抽出し、相手の文の表層語の引き写ししか無いか判定
    body_without_subj = _SELF_PROJECTION_SUBJECT_RE.sub("", effective_line)
    assistant_tokens = [
        tok for tok in _CONTENT_STEM_RE.findall(body_without_subj)
        if tok not in _SELF_PROJECTION_GENERIC_WORDS and not re.fullmatch(r"(?:派|タイプ|方|クチ)", tok)
    ]
    if not assistant_tokens:
        return False

    user_lower = raw_user.lower()
    matched_count = 0
    unmatched_tokens: list[str] = []
    for tok in assistant_tokens:
        tok_l = tok.lower()
        # 完全一致、または2文字以上の語幹（例: 「見返」と「見直」の共通漢字や複合語の一部）がユーザー文に含まれるか
        if tok_l in user_lower or (len(tok_l) >= 2 and tok_l[:2] in user_lower):
            matched_count += 1
        elif len(tok_l) == 2 and tok_l[0] in user_lower and any(
            u_tok.startswith(tok_l[0]) for u_tok in _CONTENT_STEM_RE.findall(raw_user)
        ):
            # 「見直」→「見返」のような2文字複合動詞の後半1文字言い換えも表層ミラーリングとしてカウント
            matched_count += 1
        else:
            unmatched_tokens.append(tok)

    # 相手の表層語（例: 「手順書」「見直/見返」）をなぞっており、独自の新しい内容語がほぼ無い（0個）場合は自己投影エコーと判定
    if matched_count >= 1 and len(unmatched_tokens) == 0:
        log.warning(
            "[prompt-manager] _looks_like_self_projection_mirror_echo detected: user=%r assistant=%r",
            raw_user[:40],
            raw_assistant[:40],
        )
        return True

    return False


def looks_like_parrot_reply(user_text: str, assistant_text: str) -> bool:
    u = _normalize_compare_text(user_text)
    a = _normalize_compare_text(assistant_text)

    if not u or not a:
        return False

    if a == u:
        log.warning("[prompt-manager] looks_like_parrot_reply detected: exact match (text=%r)", a[:40])
        return True

    if _looks_like_self_projection_mirror_echo(user_text, assistant_text):
        return True

    # ---------------------------------------------------------
    # Hook Echo（文頭フレーズ反復＋抽象感想・ポエム）の検知
    # 例: 相手「〜プロレスの面が大きかったよね」 -> AI「プロレスの面…！あの頃の熱さって〜」
    # ---------------------------------------------------------
    raw_assistant = str(assistant_text or "").strip()
    # 冒頭の感嘆符・読点までのトークンを取得
    first_token_match = re.split(r"[…!！?？、,。\s]", raw_assistant)
    first_token = first_token_match[0].strip() if first_token_match else ""
    first_token_norm = _normalize_compare_text(first_token)

    # 相手テキストに含まれる3文字以上の名詞・フレーズを文頭で感嘆符反復しているか判定
    if len(first_token_norm) >= 3 and first_token_norm in u:
        if re.match(rf"^{re.escape(first_token)}[…!！]+", raw_assistant):
            # 後半が抽象的な懐古・共感ポエム（具体名詞・新情報なし）の場合にHook Echoと判定
            abstract_poem_re = re.compile(
                r"(?:熱さ|懐かし|恥ずかし|青春|時代|あの頃|確かに|分かります|そうですよね|もんね|ですね)"
            )
            if abstract_poem_re.search(raw_assistant):
                log.warning(
                    "[prompt-manager] looks_like_parrot_reply detected: hook echo + abstract poem (token=%r, text=%r)",
                    first_token,
                    raw_assistant[:40],
                )
                return True

    if len(u) < 5:
        return False

    matcher = difflib.SequenceMatcher(None, u, a)
    overall_ratio = matcher.ratio()
    # 全体丸写し・高類似度（語尾だけ変えたような復唱）は、受容句や承諾句があってもオウム返し判定
    if len(u) >= 15 and overall_ratio >= 0.85:
        log.warning(
            "[prompt-manager] looks_like_parrot_reply detected: high similarity ratio=%.2f (user=%r, assistant=%r)",
            overall_ratio,
            u[:30],
            a[:30],
        )
        return True

    # アシスタント返答が十分に長く（15〜20文字以上）、自然な受容・共感文（〜なんですね等）や
    # 承諾・遵守文（約束守るよ、気をつけるね等）、挨拶・自己紹介（初めまして、よろしく等）で
    # 後半に独立した展開がある場合は過剰検知を防止する
    raw_text = str(assistant_text or "").strip()
    first_line = raw_text.splitlines()[0] if raw_text else ""
    effective_line = strip_leading_interjections(first_line) or first_line
    first_sentence = re.split(r"[。!！?？]", effective_line, maxsplit=1)[0].strip()
    first_clause = re.split(r"[、。,.!！?？…]", effective_line, maxsplit=1)[0].strip()
    raw_first_sentence = re.split(r"[。!！?？]", first_line, maxsplit=1)[0].strip()
    raw_first_clause = re.split(r"[、。,.!！?？…]", first_line, maxsplit=1)[0].strip()
    is_validation = (
        _is_validation_ending_clause(first_sentence)
        or _is_validation_ending_clause(first_clause)
        or _is_validation_ending_clause(raw_first_sentence)
        or _is_validation_ending_clause(raw_first_clause)
    )
    is_acceptance = (
        _is_compliance_or_acceptance_clause(first_sentence)
        or _is_compliance_or_acceptance_clause(first_clause)
        or _is_compliance_or_acceptance_clause(raw_first_sentence)
        or _is_compliance_or_acceptance_clause(raw_first_clause)
    )
    is_noun_reaction = (
        len(u) <= 20
        and (
            _is_short_noun_reaction_clause(first_sentence)
            or _is_short_noun_reaction_clause(first_clause)
            or _is_short_noun_reaction_clause(raw_first_sentence)
            or _is_short_noun_reaction_clause(raw_first_clause)
        )
        and (len(raw_text) - len(first_sentence) >= 15)
    )
    is_greeting = (
        _is_greeting_or_introduction_clause(first_sentence)
        or _is_greeting_or_introduction_clause(first_clause)
        or _is_greeting_or_introduction_clause(raw_first_sentence)
        or _is_greeting_or_introduction_clause(raw_first_clause)
    )
    user_has_greeting = _is_greeting_or_introduction_clause(user_text)
    if (is_validation or is_acceptance or is_noun_reaction or (is_greeting and user_has_greeting)) and len(raw_text) >= 15:
        return False

    # 反問・ツッコミ（『〇〇？！』『〇〇…！？』等）で後半に展開がある場合はオウム返しから除外
    if _is_rhetorical_question_tsukkomi_reply(user_text, assistant_text, overall_ratio):
        return False

    # 前提すり替え・対比ツッコミ（『〇〇さんは「〜」って言ってるのに、なんで自分から〜にすり替わってるんですか』等）の保護
    if _is_contrast_premise_tsukkomi_reply(assistant_text, overall_ratio):
        return False

    # 文頭の名詞提示（例: 「鈴カステラ、〜」「〇〇……！〜」等）であり、
    # 返答全体が十分に長く（20文字以上）、全体の類似度が低い（0.50未満）場合はトピック受容・主題提示として保護
    if len(raw_text) >= 20 and overall_ratio < 0.50:
        raw_head = re.sub(
            r"(?:だよな|だろ|だよ|なのか|なの|だと|だな|って|とは|という|か|ね|な|だ)$",
            "",
            extract_effective_first_clause(assistant_text),
        ).strip()
        head_frag = _opening_echo_fragment(assistant_text)
        match_targets = [t for t in (raw_head, head_frag) if t]
        for m_target in match_targets:
            if re.match(rf"^{re.escape(m_target)}[、,\s…!！?？はってもをがに]", effective_line):
                if not re.match(rf"^{re.escape(m_target)}[?？]+(?![!！])", effective_line):
                    return False

    if _looks_like_opening_topic_echo(user_text, assistant_text):
        return True

    # ユーザー発言が短い単語・名詞（20文字以下）の場合、AI返答が十分に長く（20文字以上）
    # かつ先頭エコーでないなら、文中に話題の単語が含まれていてもオウム返しと判定しない
    if len(u) <= 20 and len(a) >= 20 and not _looks_like_opening_topic_echo(user_text, assistant_text):
        return False

    if u in a:
        if len(a) < int(len(u) * 1.8) or _looks_like_opening_topic_echo(user_text, assistant_text):
            return True

    matcher = difflib.SequenceMatcher(None, u, a)
    longest_match = matcher.find_longest_match(0, len(u), 0, len(a))
    longest_ratio = longest_match.size / len(u)
    if longest_ratio >= 0.50:
        if _is_contrast_premise_tsukkomi_reply(assistant_text, overall_ratio):
            return False

        if _looks_like_opening_topic_echo(user_text, assistant_text) or (longest_match.size / len(a)) >= 0.40:
            return True

    # 助詞・助動詞（2文字）の偶然の一致による誤判定を防ぐため block.size >= 3 で判定
    reused_chars = sum(block.size for block in matcher.get_matching_blocks() if block.size >= 3)
    reused_ratio = reused_chars / len(u)
    if len(u) >= 8 and reused_ratio >= 0.55:
        if _is_contrast_premise_tsukkomi_reply(assistant_text, overall_ratio):
            return False

        if _looks_like_opening_topic_echo(user_text, assistant_text) or (reused_chars / len(a)) >= 0.45:
            return True

    return False


_PEER_PERSONA_TAIL_STRIP_RE = re.compile(
    r"(?:なんですよ|なのですよ|なんですね|なのですね|ですよ|ですね|ますよ|ますね|"
    r"じゃないですか|じゃないですかね|でしょうか|ですかね|ですよね|ますよね|"
    r"だよね|だな|だろな|だろうな|だろ|だろう|じゃん|わな|かな|かも|わ|よ|ね|な|ぞ|ぜ)+$"
)
_PEER_HEDGING_SYNONYM_MAP: tuple[tuple[str, str], ...] = (
    ("下がってる", "落ちてる"),
    ("下がっている", "落ちている"),
    ("無理だろ", "無理な話"),
    ("無理だろう", "無理な話"),
    ("無理だ", "無理な話"),
    ("さすがにもう", "さすがに"),
    ("流石にもう", "さすがに"),
    ("さすがに", "流石に"),
)


def _normalize_peer_core_clause(text: str) -> str:
    """他ユーザー発言とAI返答のコア骨格比較用に、ペルソナ語尾や表記揺れを正規化する。"""
    s = str(text or "").strip()
    if not s:
        return ""
    s = re.sub(r"^(?:いやー?|うーん|まあ|まぁ|えっと|あの|てか|つか|というか|でも|けど|ただ|ほんと|本当)[、,\s]*", "", s)
    for src, dst in _PEER_HEDGING_SYNONYM_MAP:
        s = s.replace(src, dst)
    s = re.sub(r"[…・!！?？。、,.\s「」『』（）()]+", "", s)
    s = _PEER_PERSONA_TAIL_STRIP_RE.sub("", s)
    return _normalize_compare_text(s)


_CONTEXT_LEADING_TIMESTAMP_RE = re.compile(r"^(?:\[\d{1,2}:\d{2}(?::\d{2})?\]\s*)+")
_SPEAKER_RELATION_SUFFIX_RE = re.compile(
    r"\s*(?:\((?:>>[^)]*|独立発言|[^)]*への返信)\)|\[(?:>>[^\]]*|独立発言|[^\]]*への返信)\])\s*$"
)


def _extract_peer_utterance_from_context_line(
    line: str,
    target_user_norm: str = "",
    *,
    bot_aliases: Sequence[str] = (),
) -> tuple[Optional[str], str]:
    """Extract (speaker_name, utterance_text) from a formatted context line.

    Returns (None, "") if the line belongs to the bot/assistant/system or has no body.
    """
    raw = str(line or "").strip()
    if not raw or raw.startswith("※"):
        return None, ""
    # Strip leading timestamp(s) like "[14:05] " before splitting on ":"
    raw = _CONTEXT_LEADING_TIMESTAMP_RE.sub("", raw).strip()
    if not raw:
        return None, ""
    parts = re.split(r"[:：]", raw, maxsplit=1)
    if len(parts) < 2:
        return None, ""
    speaker_part = parts[0].strip()
    body = parts[1].strip()
    if not body:
        return None, ""
    # Strip leading stray timestamp/speaker prefix if body still starts with it, and skip internal memos
    body = _CONTEXT_LEADING_TIMESTAMP_RE.sub("", body).strip()
    if body.startswith("(内心のメモ") or body.startswith("（内心のメモ"):
        return None, ""
    # Strip relation suffixes like "User (>>Assistant)", "Assistant (独立発言)", "User [>>Bot への返信]"
    speaker_clean = speaker_part
    while True:
        next_clean = _SPEAKER_RELATION_SUFFIX_RE.sub("", speaker_clean).strip()
        if next_clean == speaker_clean:
            break
        speaker_clean = next_clean
    speaker_clean = speaker_clean.strip("「」『』\"'[]()")
    if not speaker_clean:
        return None, ""
    speaker_lower = speaker_clean.lower()
    if speaker_lower in ("assistant", "ai", "bot", "system"):
        return None, ""
    for alias in bot_aliases:
        alias_clean = str(alias or "").strip().lower()
        if alias_clean and (speaker_lower == alias_clean or alias_clean in speaker_lower):
            return None, ""
    # Strip trailing reaction annotation like " [リアクション: 👍×1]"
    body = re.sub(r"\s*\[(?:Bot)?リアクション:[^\]]*\]\s*$", "", body).strip()
    body = re.sub(r"\s*（メディア補足:.*?）\s*$", "", body).strip()
    # 返信引用プレフィックス（（〇〇の「...」への返信）等）を除去
    body = re.sub(r"^（[^）]*への返信）\s*", "", body).strip()
    if not body:
        return None, ""
    # 対象メッセージ本文と完全一致する行は対象メッセージ自身の履歴行なので除外
    if target_user_norm and _normalize_compare_text(body) == target_user_norm:
        return None, ""
    return speaker_clean, body


def looks_like_context_peer_plagiarism(
    user_text: str,
    assistant_text: str,
    context_lines: Sequence[str] | None = None,
) -> bool:
    """会話履歴（context_lines）内の他ユーザー発言の語尾変えパクり・複数人発言のキメラ合体を検知する。"""
    if not context_lines or not assistant_text:
        return False

    target_norm = _normalize_compare_text(user_text)
    target_core = _normalize_peer_core_clause(user_text)

    raw_reply = str(assistant_text or "").strip()
    reply_clauses = [
        _normalize_peer_core_clause(c)
        for c in re.split(r"[\n。!！?？…]+", raw_reply)
        if len(_normalize_peer_core_clause(c)) >= 5
    ]
    reply_full_core = _normalize_peer_core_clause(raw_reply)
    if not reply_clauses or not reply_full_core:
        return False

    peer_cores: list[str] = []
    for line in context_lines:
        peer_speaker, body = _extract_peer_utterance_from_context_line(line, target_norm)
        if not body or not peer_speaker:
            continue
        p_core = _normalize_peer_core_clause(body)
        if len(p_core) < 6:
            continue
        # 対象メッセージ（user_text）自体にほぼそのまま含まれる内容は除外
        if target_core and p_core in target_core:
            continue
        if p_core not in peer_cores:
            peer_cores.append(p_core)

    if not peer_cores:
        return False

    matched_peer_indices: set[int] = set()
    for idx, p_core in enumerate(peer_cores):
        for r_clause in reply_clauses:
            matcher = difflib.SequenceMatcher(None, p_core, r_clause)
            match = matcher.find_longest_match(0, len(p_core), 0, len(r_clause))
            longest = match.size
            common_substr = p_core[match.a : match.a + longest]
            # 共通部分が対象メッセージ（user_text）由来の単語だけなら除外
            if target_core and longest > 0 and common_substr in target_core:
                continue
            ratio = matcher.ratio()
            clause_coverage = (longest / len(r_clause)) if r_clause else 0.0
            # 1) 単一発言の語尾変え丸パクり
            # 事実報告（例: 「うどん買い忘れた」）への言及は盗用ではないため、
            # 最長一致だけでは発火させず、類似度と文節占有率の両方を要求する。
            if (longest >= 6 and ratio >= 0.72) or (
                longest >= 8 and ratio >= 0.58 and clause_coverage >= 0.5
            ):
                log.warning(
                    "[prompt-manager] looks_like_context_peer_plagiarism detected single-peer theft: peer=%r reply_clause=%r (longest=%d, ratio=%.2f, coverage=%.2f)",
                    p_core[:40],
                    r_clause[:40],
                    longest,
                    ratio,
                    clause_coverage,
                )
                return True
            # 2) キメラ合体構成要素のカウント（5文字以上の固有フレーズ一致、または類似度0.58以上）
            if longest >= 5 or ratio >= 0.58:
                matched_peer_indices.add(idx)

    # 複数の異なる他ユーザー発言のフレーズを1つの返答にパッチワーク合体させた場合
    if len(matched_peer_indices) >= 2:
        log.warning(
            "[prompt-manager] looks_like_context_peer_plagiarism detected multi-peer chimera: matched_peers=%d reply=%r",
            len(matched_peer_indices),
            raw_reply[:60],
        )
        return True

    return False


def strip_plagiarized_clauses(
    user_text: str,
    reply_text: str,
    context_lines: Sequence[str] | None = None,
) -> str:
    """他者発言パクりと判定される文節だけを除去し、残りの文節を返す。

    除去後に何も残らない場合、または残存文節の組み合わせがなお盗用判定される場合は
    空文字列を返す（呼び出し側がフォールバックを決める）。
    """
    raw = str(reply_text or "").strip()
    if not raw:
        return ""
    parts = [
        p
        for p in re.split(r"(?<=[。！？!?…])(?![。！？!?…」』])\s*|\n+", raw)
        if p and p.strip()
    ]
    if len(parts) <= 1:
        return ""
    kept: list[str] = []
    for part in parts:
        clause = part.strip()
        if looks_like_context_peer_plagiarism(user_text, clause, context_lines):
            log.info(
                "[prompt-manager] strip_plagiarized_clauses dropped clause: %r",
                clause[:60],
            )
            continue
        kept.append(clause)
    salvaged = "".join(kept).strip()
    # 短すぎる残骸（相槌未満）や、結合後に再発火する残骸はサルベージとして採用しない
    if len(_normalize_peer_core_clause(salvaged)) < 5:
        return ""
    if looks_like_context_peer_plagiarism(user_text, salvaged, context_lines):
        return ""
    return salvaged
