"""
[AI Agent Summary]
長期記憶抽出のテキスト正規化・ノイズ/下ネタ/ハルシネーション/重複/未知語/Bot単独主張フィルタ群。
"""
from __future__ import annotations

import difflib
import re
from typing import Any

from ollama_bot.common.bot_identity import _extract_character_names_from_config

from harness.agent.memory_manager.extractor_parts import EXTRACTOR_LOG as log

_GENERIC_MEMORY_USER_RE = re.compile(r"^『?(?:(?:対象|この|当該)?ユーザー|ユーザ|user)(?:_\d+)?』?$", re.IGNORECASE)

_UNSAFE_SEXUAL_OR_LEWD_RE = re.compile(
    r"(?:"
    r"下ネタ|おっぱい|オッパイ|巨乳|貧乳|爆乳|ちっぱい|乳首|母乳|"
    r"おまなんこ|おまんこ|ちんこ|まんこ|ちんぽ|チンコ|マンコ|チンポ|ペニス|ヴァギナ|"
    r"金玉|睾丸|性器|陰部|陰茎|クリトリス|アナル|肛門|"
    r"勃起|射精|絶頂|潮吹き|中出し|精液|ザーメン|精子|"
    r"オナニー|マスターベーション|自慰|セックス|性行為|性交|獣姦|近親相姦|"
    r"風俗|ソープランド|デリヘル|アダルトビデオ|AV女優|"
    r"セクハラ|性的虐待|性的暴行|淫乱|露出狂|パンチラ|ノーパン|ノーブラ|パイパン|包茎|短小|早漏|インポ|"
    r"(?<![ァ-ヶー])(?:エロい|エロすぎ|エロ画|エロ動|エロ本|エロゲ|エロネタ|エロ話|エロ漫画|エロ同人|エロサイト|ドエロ|エロ(?![イカージョン]))"
    r")",
    re.IGNORECASE,
)

_UNSAFE_BODY_SHAMING_OR_BANTER_RE = re.compile(
    r"(?:"
    r"自分のおっぱい|自分の乳|おっぱい.*吸える|吸えるほど太|"
    r"太って(?:いる|る|て)|太りすぎ|激太り|肥満体型|ビール腹|太鼓腹|二重あご|豚みたい|ブタみたい|"
    r"(?<![ァ-ヶー])(?:ドデブ|デブ(?:だ|すぎ|専|体型|キャラ|って|ってる|っている)|デブ(?![ーリ]))|"
    r"(?<![ァ-ヶー])(?:ハゲ(?:て|てる|ている|頭|散らか|上が|すぎ)|若ハゲ|M字ハゲ|薄毛|ハゲ(?![タカワシイトウ山]))|"
    r"(?<![ァ-ヶー])(?:ドブス|ブス(?:だ|すぎ|女|顔|専)|ブサイク|不細工)(?![ァ-ヶー])|"
    r"ドチビ|チビすぎ|短足すぎ|顔がでかい|顔がデカい|ワキガ|体臭が臭|口臭が臭"
    r")",
    re.IGNORECASE,
)

_MEMORY_HALLUCINATION_STOPWORDS = {
    "ユーザー", "メンバー", "アシスタント", "ボット", "自分", "相手", "発言", "会話",
    "日常", "話題", "設定", "情報", "共有", "予定", "約束", "現在", "以前", "今後",
    "最近", "今日", "昨日", "明日", "こと", "もの", "ため", "わけ", "よう", "そう",
    "好き", "嫌い", "愛用", "持っ", "言っ", "聞い", "知っ", "思っ", "感じ", "反応",
    "質問", "回答", "返答", "相談", "依頼", "確認", "話す", "言う", "食べる", "飲む",
    "言い方", "話し方", "態度", "様子", "言葉", "対応",
}

_COMMON_HIRAGANA_TOPIC_WORDS = {
    "おにぎり", "おむすび", "ごはん", "うどん", "そば", "お菓子", "おやつ", "あんこ",
    "くだもの", "たまご", "さかな", "おにく", "みかん", "りんご", "いちご", "すいか",
    "ぶどう", "トマト", "パン", "ケーキ", "パスタ", "カレー", "ラーメン",
}

_UNKNOWN_MEANING_RE = re.compile(
    r"(意味|由来|読み方|正式な意味)[^。]{0,16}(不明|分からな|わからな|未確認)"
)

_FACT_CLAIM_MARKERS = (
    "使われ", "登場する", "に出てくる", "という作品", "という小説", "短編小説", "長編小説",
    "小説", "映画", "漫画", "アニメ", "ゲーム", "曲", "歌", "由来", "出典", "元ネタ",
    "言った", "言っていた", "語っ", "知られ", "数値", "確率", "倍率", "設定", "公式", "事実",
)


def normalize_memory_text(
    text: str,
    *,
    target_user_name: str | None = None,
    target_user_id: int | str | None = None,
    aliases: list[str] | None = None,
    include_uid_tag: bool = False,
) -> str:
    """記憶理由や記憶テキスト内の主語が曖昧な『ユーザー』等になっている場合に対象サーバーニックネーム/IDに補正し、旧エイリアスを最新名に置換する。"""
    t = str(text or "").strip()
    if not t:
        return ""

    from harness.agent.memory_manager.user_identity_resolver import (
        replace_aliases_with_current_name,
        format_user_internal_tag,
    )

    clean_name = str(target_user_name or "").strip()
    base_name = ""
    if clean_name:
        if clean_name.startswith(("『", "「")) and clean_name.endswith(("』", "」")):
            clean_name = clean_name[1:-1].strip()
        base_name = re.sub(r"[さんくん君ちゃん氏様]+$", "", clean_name).strip() or clean_name
        if not re.match(r"^ユーザー_\d+$", base_name):
            replacement = f"『{base_name}』さん"
        elif target_user_id:
            replacement = f"ユーザー（ID: {target_user_id}）"
        else:
            replacement = ""
    elif target_user_id:
        replacement = f"ユーザー（ID: {target_user_id}）"
    else:
        replacement = ""

    if replacement:
        # 文頭の主語置換: 「ユーザーが」「ユーザーは」「ユーザーの」「ユーザーにとって」「相手が」など
        prefix_pattern = re.compile(
            r"^(?:(?:対象|この|当該)?ユーザー|(?:会話|対話)?相手|彼|彼女)(?:からの|より|にとって|への|との|は|が|の)"
        )
        m = prefix_pattern.match(t)
        if m:
            matched = m.group(0)
            for particle in ("からの", "より", "にとって", "への", "との", "は", "が", "の"):
                if matched.endswith(particle):
                    rest = t[len(matched):].lstrip()
                    t = f"{replacement}{particle}{rest}"
                    break

        # 文中の「ユーザーが」「ユーザーは」「ユーザーの」「ユーザーにとって」「ユーザーとの」「ユーザーへの」等の置換
        # ただし「ユーザーID」などの技術用語は除外
        t = re.sub(
            r"(?<![A-Za-z0-9_])(?:(?:対象|この|当該)?ユーザー|(?:会話|対話)?相手)(?=(?:からの|より|[はがの]|にとって|との|への))",
            replacement,
            t,
        )

    # base_name が有効（かつ ユーザー_\d+ ではない）な場合、テキスト中の 『?ユーザー_\d+』?(?:さん|くん|ちゃん|氏|様)? を replacement に置換
    if base_name and not re.match(r"^ユーザー_\d+$", base_name) and replacement:
        t = re.sub(r"『?ユーザー_\d+』?(?:さん|くん|君|ちゃん|氏|様)?", replacement, t)

    # 過去のエイリアス（旧ニックネーム）を最新サーバーニックネームに置換
    if clean_name and aliases and not re.match(r"^ユーザー_\d+$", base_name):
        t = replace_aliases_with_current_name(t, current_name=clean_name, aliases=aliases)

    # 内部処理用タグ [uid:...] の付与（要求時かつ未付与時）
    if include_uid_tag and target_user_id:
        uid_tag = format_user_internal_tag(target_user_id)
        if uid_tag not in t:
            t = f"{uid_tag} {t}"

    return t


def _normalize_score(value: Any) -> float:
    try:
        score = float(value)
    except Exception:
        return 0.0
    if score < 0.0:
        return 0.0
    if score > 1.0:
        return 1.0
    return score


def _is_self_referential_memory(content: str) -> bool:
    """AI自身（設定されたBot呼称）のキャラクター設定・プロフィール・状態をユーザー記憶として保存・注入しないための判定。"""
    text = str(content or "").strip()
    if not text:
        return False

    try:
        char_names = _extract_character_names_from_config()
        if char_names:
            escaped_names = "|".join(re.escape(n) for n in char_names if len(n) >= 2)
            if escaped_names:
                dynamic_pattern = rf"(?:^|[「『（(\s])(?:{escaped_names})(?:は|が|の|って|という|について|も)"
                if re.search(dynamic_pattern, text, flags=re.IGNORECASE):
                    return True
    except Exception:
        pass

    generic_subject_pattern = r"(?:^|[「『（(\s])(?:AI|ai|Bot|bot|ボット|アシスタント)(?:は|が|の|って|という|について|も)"
    if re.search(generic_subject_pattern, text, flags=re.IGNORECASE):
        return True

    return False


def _looks_like_noise_memory(content: str) -> bool:
    text = str(content or "").strip()
    if not text or len(text) < 8 or text.isdigit():
        return True
    if re.fullmatch(r"<@!?\d+>", text) or re.fullmatch(r"\d{15,25}", text) or _is_self_referential_memory(text):
        return True
    lowered = text.lower()
    blocked_fragments = ("guild_id", "channel_id", "user_id", "persona", "ai_response", "bot返答", "ユーザー発言", "高id:")
    return any(frag in lowered for frag in blocked_fragments)


def _is_assistant_quote_like(content: str, assistant_text: str, user_text: str = "") -> bool:
    c = str(content or "").strip()
    a = str(assistant_text or "").strip()
    if not c or not a:
        return False
    normalized_content = re.sub(r"\s+", " ", c)
    normalized_assistant = re.sub(r"\s+", " ", a)
    normalized_user = re.sub(r"\s+", " ", str(user_text or "").strip())
    if normalized_content == normalized_assistant:
        return True

    if normalized_user:
        if normalized_content in normalized_user:
            return False
        user_tokens = set(re.findall(r'[A-Za-z0-9_]{2,}|[\u3040-\u309F\u30A0-\u30FF\u4E00-\u9FFFー]{2,}', normalized_user))
        content_tokens = set(re.findall(r'[A-Za-z0-9_]{2,}|[\u3040-\u309F\u30A0-\u30FF\u4E00-\u9FFFー]{2,}', normalized_content))
        if user_tokens and (user_tokens & content_tokens):
            return False

    if len(normalized_content) < 24 and normalized_content in normalized_assistant:
        return True
    return bool(
        normalized_assistant in normalized_content
        and len(normalized_content) <= len(normalized_assistant) + 12
    )


def _get_unsafe_or_banter_filter_reason(content: str, memory_type: str = "") -> str | None:
    """下世話な性的表現・身体部位ネタや第三者への体型・外見揶揄、暴言等のフィルタ理由を返す。"""
    text = str(content or "").strip()
    if not text:
        return None
    if _UNSAFE_SEXUAL_OR_LEWD_RE.search(text):
        return "sexual_or_lewd_expression"
    if any(token in text for token in ("死んだ息子", "子作り", "子供できちゃった", "どっちが子供産む")):
        return "inappropriate_family_banter"
    if re.search(r"(?:非難した|腹を立てた|指摘し.*腹を|国語力|国語すら|罵倒|暴言|無能|使えない)", text):
        return "hostile_or_abuse_expression"
    if _UNSAFE_BODY_SHAMING_OR_BANTER_RE.search(text):
        return "body_shaming_or_appearance_banter"
    return None


def _is_single_turn_unsafe_or_low_value(content: str, memory_type: str = "") -> bool:
    return _get_unsafe_or_banter_filter_reason(content, memory_type=memory_type) is not None


def _extract_content_meaningful_tokens(
    text: str,
    target_user_name: str | None = None,
) -> set[str]:
    """記憶文から主語呼称を除去し、実質的な名詞・キーワード（漢字・カタカナ・英数字・クォート語句・特定ひらがな名詞）を抽出する。"""
    s = str(text or "").strip()
    if not s:
        return set()

    # 1. 内部IDタグ [uid:...] の除去
    s = re.sub(r"\[uid:[^\]]+\]", "", s)

    # 2. ユーザー呼称・主語の除去（文頭および文中の『...』さん、「...」さん、...さん等）
    s = re.sub(r"^[^（(「\s]{1,30}[（(]ユーザー[）)][はがのをに、\s]*", "", s)
    s = re.sub(r"^[^\s:：]{1,20}(?:さん|くん|君|ちゃん|氏|様)[はがのをに、\s]*", "", s)
    s = re.sub(r"^ユーザー[はがのをに、\s]*", "", s)

    # ターゲットユーザー名が明示されている場合、その名称を記憶文から除去しストップワードに追加
    name_stopwords: set[str] = set()
    if target_user_name:
        clean_target = str(target_user_name).strip()
        clean_target = re.sub(r"[さんくん君ちゃん氏様]+$", "", clean_target).strip()
        if clean_target.startswith(("『", "「")) and clean_target.endswith(("』", "」")):
            clean_target = clean_target[1:-1].strip()
        if clean_target:
            name_stopwords.add(clean_target)
            s = s.replace(f"『{clean_target}』", "").replace(f"「{clean_target}」", "").replace(clean_target, "")

    # 文中の『...』さん、「...」さんも除去
    s = re.sub(r"[『「][^』」]+[』」](?:さん|くん|君|ちゃん|氏|様)?", "", s)

    # クォート『…』「…」で括られた重要語（例: 『ばか』等）を救出（原文から抽出、ただし名前やストップワードは除外）
    quoted_phrases = set(re.findall(r'[「『]([^」』]+)[」』]', text))
    quoted_tokens = {
        q.strip()
        for q in quoted_phrases
        if 2 <= len(q.strip()) <= 20
        and q.strip() not in _MEMORY_HALLUCINATION_STOPWORDS
        and q.strip() not in name_stopwords
    }

    raw_tokens = set(re.findall(r'[\u4E00-\u9FFF]{2,}|[\u30A0-\u30FFー]{2,}|[A-Za-z0-9_]{3,}', s))
    for hw in _COMMON_HIRAGANA_TOPIC_WORDS:
        if hw in s:
            raw_tokens.add(hw)

    raw_tokens |= quoted_tokens
    return {t for t in raw_tokens if t not in _MEMORY_HALLUCINATION_STOPWORDS and t not in name_stopwords}


def _is_assistant_context_line(line: str) -> bool:
    """文脈ログの1行がAssistant（Bot自身）の発言行であるかを判定する。"""
    raw = str(line or "").strip()
    if not raw:
        return False
    if re.match(r"^(?:assistant|ai|bot)[:：]", raw, flags=re.IGNORECASE):
        return True
    char_names = _extract_character_names_from_config()
    for name in char_names:
        if name and re.match(rf"^{re.escape(name)}[:：]", raw, flags=re.IGNORECASE):
            return True
    return False


def _build_dialogue_source(
    user_text: str = "",
    assistant_text: str = "",
    context_lines: list[str] | None = None,
    *,
    exclude_assistant: bool = False,
) -> str:
    parts: list[str] = [str(user_text or "")]
    if not exclude_assistant and assistant_text:
        parts.append(str(assistant_text))
    if context_lines:
        for line in context_lines:
            raw = str(line or "").strip()
            if not raw:
                continue
            if exclude_assistant and _is_assistant_context_line(raw):
                continue
            parts.append(raw)
    return " ".join(parts)


def _is_swapped_user_preference_memory(
    content: str,
    user_text: str,
    assistant_text: str,
    context_lines: list[str] | None = None,
    *,
    memory_type: str = "",
    is_reply_to_other_user: bool = False,
    target_user_name: str | None = None,
) -> bool:
    """
    ユーザー嗜好（preference / user_preference）のソース検証ガード新設（多重防御）。

    1. memory_type が preference または user_preference の場合、記憶内容（content）の主要トークン
       （名詞・動詞・形容詞）が user_text（および直近の同一ユーザー発言文脈）に最低1つ以上含まれていることを検証する。
    2. 主要トークンが assistant_text（AI自身の返答）にしか存在せず、user_text に存在しない場合は、
       「AI自身の発言・主張をユーザーの好みにすり替えたハルシネーション記憶」として判定し、True（破棄対象）を返す。
    3. 他者宛て返信（Reply）の場合、返信先引用文のみに含まれ本人の発言本文に含まれない話題を
       本人の好みとして誤認保存しようとした場合は True（破棄対象）を返す。
    """
    if memory_type not in ("preference", "user_preference", "food", "location_preference"):
        return False

    # 他者宛て返信文脈における親発言の話題誤認ガード
    if is_reply_to_other_user or ("への返信）" in user_text and not ("あなたの" in user_text or "Assistant" in user_text)):
        m_quote = re.search(r"^[（(].+?の「(.+?)」への返信[）)]", user_text, flags=re.DOTALL)
        if m_quote:
            quote_text = m_quote.group(1).strip()
            user_pure_text = user_text[m_quote.end():].strip()
            quote_tokens = _extract_content_meaningful_tokens(quote_text, target_user_name=target_user_name)
            user_pure_tokens = _extract_content_meaningful_tokens(user_pure_text, target_user_name=target_user_name)
            quote_only_tokens = {t for t in quote_tokens if t not in user_pure_tokens}
            meaningful_content_tokens = _extract_content_meaningful_tokens(content, target_user_name=target_user_name)
            if any(t in quote_only_tokens for t in meaningful_content_tokens) and not any(t in user_pure_tokens for t in meaningful_content_tokens):
                log.warning(
                    "_is_swapped_user_preference_memory: memory %r contains quote-only tokens from replied user in reply context (quote_only=%r)",
                    content,
                    quote_only_tokens,
                )
                return True

    meaningful_tokens = _extract_content_meaningful_tokens(content, target_user_name=target_user_name)
    if not meaningful_tokens:
        return True

    user_source = _build_dialogue_source(
        user_text,
        assistant_text="",
        context_lines=context_lines,
        exclude_assistant=True,
    )
    user_source_tokens = _extract_content_meaningful_tokens(user_source, target_user_name=target_user_name)

    # 1. 記憶の主要トークンがユーザー発言ソース（user_text および直近文脈）に最低1つ以上含まれているか
    if not any(token in user_source for token in meaningful_tokens):
        log.warning(
            "_is_swapped_user_preference_memory: no meaningful token found in user source for memory %r (tokens=%r, user_source=%r)",
            content,
            meaningful_tokens,
            user_source,
        )
        return True

    # 2. 主要トークンが assistant_text（AI自身の返答）にしか存在せず、user_text に存在しないかを検証
    if assistant_text:
        assistant_tokens = _extract_content_meaningful_tokens(assistant_text, target_user_name=target_user_name)
        assistant_only_tokens = {t for t in assistant_tokens if t not in user_source}
        swapped = {t for t in meaningful_tokens if t in assistant_only_tokens}
        if swapped:
            log.warning(
                "_is_swapped_user_preference_memory: assistant-only tokens %r found in user preference memory %r",
                swapped,
                content,
            )
            return True

    return False


def _is_unsupported_hallucinated_memory(
    content: str,
    user_text: str,
    assistant_text: str,
    context_lines: list[str] | None = None,
    *,
    memory_type: str = "",
    target_user_name: str | None = None,
) -> bool:
    """記憶内容の主要キーワードが、会話（ユーザー発言、AI返答、直近文脈）のいずれにも一切含まれない捏造記憶かを判定する（項目87）。

    memory_type が preference または user_preference の場合は、AI自身の主張やセリフからの主客すり替えを防ぐため、
    根拠トークンの照合対象を assistant_text を除外した user_text（および直前同一ユーザー文脈）に限定する。
    """
    meaningful_tokens = _extract_content_meaningful_tokens(content, target_user_name=target_user_name)
    if not meaningful_tokens:
        return True
    exclude_assistant = memory_type in ("preference", "user_preference", "food", "location_preference")
    source = _build_dialogue_source(
        user_text,
        assistant_text,
        context_lines,
        exclude_assistant=exclude_assistant,
    )
    if not source.strip():
        return True
    if not any(token in source for token in meaningful_tokens):
        return True

    # preference / user_preference の場合、AI返答にしか存在しないトークン（AI独自のセリフ・反論・マナー主張等）が
    # ユーザーの嗜好として混入している場合は主客すり替えとして遮断する（多重防御）
    if exclude_assistant and assistant_text:
        assistant_tokens = _extract_content_meaningful_tokens(assistant_text, target_user_name=target_user_name)
        user_source_tokens = _extract_content_meaningful_tokens(source, target_user_name=target_user_name)
        assistant_only_tokens = assistant_tokens - user_source_tokens
        if meaningful_tokens & assistant_only_tokens:
            return True

    return False


def _is_hallucinated_emotion_reason_memory(
    content: str,
    emotion_reason: str | None,
    user_text: str = "",
    assistant_text: str = "",
    context_lines: list[str] | None = None,
) -> bool:
    """記憶内容が、過去の感情理由（emotion_reason）から引き写され、かつ実際の会話に存在しない捏造かを判定する（項目87）。"""
    reason = str(emotion_reason or "").strip()
    if not reason or not content:
        return False
    reason_tokens = _extract_content_meaningful_tokens(reason)
    if not reason_tokens:
        return False
    overlap = reason_tokens & _extract_content_meaningful_tokens(content)
    if not overlap:
        return False
    source = _build_dialogue_source(user_text, assistant_text, context_lines)
    return any(t not in source for t in overlap)


def _is_unconfirmed_factcheck_fabrication(
    content: str,
    assistant_text: str = "",
    context_lines: list[str] | None = None,
    *,
    memory_type: str = "",
) -> bool:
    """未確認・根拠なしとされたファクトチェック話題に関して、AIの推測や架空公式見解をfact保存しようとしていないか判定する。"""
    if memory_type != "fact":
        return False
    source = " ".join([str(assistant_text or ""), *(str(line or "") for line in (context_lines or []))])
    if not any(marker in source for marker in ("根拠が確認でき", "根拠は見当たり", "確認できません", "情報は見当たり", "見当たらない", "確認できなかった")):
        return False
    fabrication_markers = ("公式に", "名称由来", "の由来は", "名前の由来", "子会社で", "子会社であ")
    return any(m in content for m in fabrication_markers)


def _get_bot_actor_names() -> set[str]:
    """行為者チェック時に除外する Bot 自身の呼称（小文字正規化済み）集合を返す。"""
    names = {"ai", "bot", "assistant", "アシスタント", "ボット", "system", "sys"}
    try:
        for char_name in _extract_character_names_from_config():
            clean = str(char_name or "").strip().lower()
            if clean:
                names.add(clean)
                names.add(f"ai{clean}")
    except Exception:
        pass
    return names


def _memory_content_bigrams(text: str) -> set[str]:
    """空白除去した記憶テキストの文字バイグラム集合を返す。"""
    normalized = re.sub(r"\s+", "", str(text or ""))
    if len(normalized) < 2:
        return {normalized} if normalized else set()
    return {normalized[i:i + 2] for i in range(len(normalized) - 1)}


def _is_near_duplicate_memory(content: str, seen_contents: list[str]) -> bool:
    """同一抽出内で既に受理済みの記憶群と近似重複しているか判定する（15文字未満は免除）。"""
    target = re.sub(r"\s+", "", str(content or ""))
    if len(target) < 15:
        return False
    target_bigrams = _memory_content_bigrams(target)
    for seen in seen_contents:
        seen_norm = re.sub(r"\s+", "", str(seen or ""))
        if len(seen_norm) < 15:
            continue
        if target in seen_norm or seen_norm in target:
            return True
        seen_bigrams = _memory_content_bigrams(seen_norm)
        union = target_bigrams | seen_bigrams
        if union and len(target_bigrams & seen_bigrams) / len(union) >= 0.75:
            return True
        if difflib.SequenceMatcher(None, target, seen_norm).ratio() >= 0.80:
            return True
    return False


def _states_unknown_meaning(content: str) -> bool:
    """記憶文自体が対象語の意味・由来・読み方等の不明・未確認を明記しているかを判定する。"""
    return bool(_UNKNOWN_MEANING_RE.search(str(content or "")))


def _is_bot_only_ungrounded_fact_claim(
    content: str,
    *,
    memory_type: str,
    source_kind: str,
    target_user_name: str | None = None,
) -> bool:
    """memory_type が fact（または setting / knowledge 系）で、固有名詞・数値・出典主張を含み、
    かつ source_kind == 'bot_only'（人間の発言に裏付けがない Bot 単独主張）であるかを判定する。
    """
    if source_kind != "bot_only":
        return False
    if memory_type not in ("fact", "setting", "knowledge"):
        return False
    text = str(content or "").strip()
    if not text:
        return False

    has_number = bool(re.search(r"(?<!\d)\d+(?:\.\d+)?(?!\d)", text))
    has_quoted_title = bool(re.search(r"[「『][^」』]{1,40}[」』]", text))
    has_proper_or_katakana = bool(re.search(r"[\u30A0-\u30FFー]{2,}|[A-Za-z]{3,}", text))
    has_claim_marker = any(m in text for m in _FACT_CLAIM_MARKERS)
    meaningful = _extract_content_meaningful_tokens(text, target_user_name=target_user_name)

    return bool(has_number or has_quoted_title or has_claim_marker or has_proper_or_katakana or meaningful)
