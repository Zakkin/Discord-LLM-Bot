"""事前分析で用いる検出系ユーティリティ関数・定数群。"""
from __future__ import annotations

import logging
import re

from ollama_bot.common.bot_identity import BotIdentity, is_bot_name_mentioned
from ollama_bot.common.config_helpers import cfg

log = logging.getLogger("harness.agent.prompt_manager.analyzer")

_EXTERNAL_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)

def _looks_like_x_timeline_research_request(text: str) -> bool:
    raw = str(text or "").strip()
    if not raw:
        return False
    compacted = re.sub(r"\s+", "", raw).lower()
    has_x_reference = bool(
        re.search(r"(?<![a-z0-9])(?:x|twitter)(?![a-z0-9])", raw, flags=re.IGNORECASE)
        or "ｘ" in compacted
        or "ツイッター" in compacted
        or "旧twitter" in compacted
        or "旧ツイッター" in compacted
    )
    has_timeline_reference = bool(
        re.search(r"(?<![a-z0-9])(?:tl|timeline|feed)(?![a-z0-9])", raw, flags=re.IGNORECASE)
        or "タイムライン" in compacted
        or "ホームtl" in compacted
        or "ホームフィード" in compacted
        or "フィード" in compacted
    )
    home_reference = "ホーム" in compacted and "ホームページ" not in compacted
    live_or_action = any(
        marker in compacted
        for marker in (
            "今",
            "いま",
            "現在",
            "最新",
            "直近",
            "流れて",
            "流れてる",
            "流れている",
            "どうなって",
            "見て",
            "みて",
            "拾って",
            "取得",
            "確認",
            "教えて",
            "教えろ",
        )
    )
    explanation_only = any(
        marker in compacted
        for marker in ("タイムラインとは", "tlとは", "timelineとは", "タイムラインの意味", "tlの意味")
    ) and not live_or_action
    direct_timeline_request = has_timeline_reference and live_or_action
    x_flow_request = has_x_reference and any(
        marker in compacted for marker in ("流れて", "流れてる", "流れている", "何が", "なにが", "どうなって")
    )
    return bool(
        not explanation_only
        and (
            (has_x_reference and (has_timeline_reference or home_reference))
            or direct_timeline_request
            or x_flow_request
        )
    )


_IMAGE_INQUIRY_KEYWORDS = (
    "これ誰", "これだれ", "誰これ", "だれこれ", "この人誰", "このキャラ誰", "何のキャラ", "何の画像",
    "元ネタ", "元ねた", "何のシーン", "出典", "画像検索", "誰なん", "だれなん", "特定して",
)


def _looks_like_image_inquiry(text: str, context: str = "") -> bool:
    """テキストおよび文脈から、画像の内容・人物・キャラクターの特定を求める質問かを判定する。"""
    raw_text = str(text or "").strip()
    raw_ctx = str(context or "").strip()
    combined = f"{raw_ctx}\n{raw_text}"

    # 質問テキスト自体にキーワードがあるか
    has_inquiry = any(k in raw_text for k in _IMAGE_INQUIRY_KEYWORDS)
    if not has_inquiry:
        return False

    # 文脈またはテキストに画像が存在する痕跡（添付画像、画像解析内容、画像URL等）があるか
    has_image_context = any(
        m in combined
        for m in ("添付画像", "画像解析内容", "[画像]", "cdn.discordapp.com", ".png", ".jpg", ".jpeg", ".webp")
    )
    return has_image_context


_REPLY_ANNOTATION_RE = re.compile(
    r"（返信先の発言（「.*?」）に対して返信しています）|^[（(][^）)]*?への返信[）)]\s*",
    re.DOTALL,
)


def _strip_reply_annotations(text: str) -> str:
    """返信先注釈（「（返信先の発言（「...」）に対して返信しています）」等）を除去する。"""
    return _REPLY_ANNOTATION_RE.sub("", str(text or "")).strip()


def _extract_bot_reply_quote(text: str) -> str:
    """返信注釈（（〇〇の「...」への返信））から返信先の引用文を取り出す。無ければ空文字。"""
    match = re.search(r"（.+?の「(.+)」への返信）", str(text or ""), flags=re.DOTALL)
    return match.group(1).strip() if match else ""


def _looks_like_external_research_context_request(text: str, context: str = "") -> bool:
    clean_text = _strip_reply_annotations(text)
    clean_ctx = _strip_reply_annotations(context)
    return bool(
        _EXTERNAL_URL_RE.search(clean_text)
        or _looks_like_x_timeline_research_request(clean_text)
        or _looks_like_image_inquiry(clean_text, clean_ctx)
    )


_RECALL_QUESTION_MARKERS = (
    "何があった", "なにがあった", "何の話", "なにの話", "どうしたの",
    "それ何", "あれ何", "どういうこと", "思い出して", "覚えてる", "覚えている",
    "さっきの", "なんで泣", "何で泣",
)


def _looks_like_recall_question(text: str, *, is_reply_to_bot: bool) -> bool:
    """Bot自身の過去発言に対する思い出し・理由質問であるかを判定する。"""
    if not is_reply_to_bot:
        return False
    compact = "".join(_strip_reply_annotations(text).split())
    return any(m in compact for m in _RECALL_QUESTION_MARKERS)


_UTTERANCE_ELEMENT_WORDS = (
    "どれ", "何", "なに", "どこ", "いつ", "誰", "だれ",
    "なぜ", "なんで", "どうして", "どんな", "どの",
)


def _looks_like_utterance_element_question(text: str) -> bool:
    """返信先の自発言の『要素』を問う疑問文（例: 『季語はどれですか？』）かを判定する。

    要素指示語を含み、かつ疑問形（？ / ? または か・なの等の疑問文末）である場合のみ True。
    『今日はどれも暑いね』のような平叙文は対象にしない。
    """
    compact = "".join(_strip_reply_annotations(text).split())
    if not compact:
        return False
    if not any(w in compact for w in _UTTERANCE_ELEMENT_WORDS):
        return False
    if "？" in compact or "?" in compact:
        return True
    return bool(re.search(r"(ですか|ますか|なの|かな|か)$", compact))


_SOURCE_QUESTION_MARKERS = (
    "何で知ってる", "なんで知ってる", "なぜ知ってる", "どうして知ってる",
    "何でしってる", "なんでしってる", "どこで知った", "どこで覚えた",
    "誰から聞いた", "誰に聞いた", "誰が言った", "だれが言った",
    "誰が言ってた", "だれが言ってた", "出所は", "出処は", "ソースは",
    "元ネタは", "根拠は", "出典は", "どこ情報", "何の情報", "なんの情報",
)


def _looks_like_source_question(text: str) -> bool:
    """Botへの返信・質問で、知識や記憶の出所・根拠を問うているかを決定的に判定する。"""
    clean = _strip_reply_annotations(text)
    if not clean:
        return False
    compact = "".join(clean.split())
    return any(m in compact for m in _SOURCE_QUESTION_MARKERS)


_ACTIVITY_FRONT_MARKERS = {
    "futaba": ("ふたば", "双葉", "掲示板", "あのスレ"),
    "x": ("xで", "ツイッターで", "twitterで", "ツイート", "ポストした"),
    "discord": ("スタンプ", "リアクション", "押した", "つけた"),
}

_ACTIVITY_QUESTION_MARKERS = (
    "何て言", "なんて言", "何て書", "なんて書", "何てポスト", "見た", "見てた", "押してた", "つけてた", "どうだった"
)


def _detect_activity_recall(text: str) -> tuple[bool, str | None]:
    """過去の自分の行動への言及・場所マーカーを含む質問であるかを判定する。"""
    raw = str(text or "").strip()
    if not raw:
        return False, None
    compact = "".join(raw.lower().split())

    detected_front: str | None = None
    for front_name, markers in _ACTIVITY_FRONT_MARKERS.items():
        if any(m in compact for m in markers):
            detected_front = front_name
            break

    if detected_front is not None:
        if any(qm in compact for qm in _ACTIVITY_QUESTION_MARKERS) or "?" in compact or "？" in compact:
            return True, detected_front

    return False, None


_STATIC_NON_THIRD_PARTY_SUBJECTS = {
    # AI自身・二人称（Bot宛て言及）
    "bot", "ai", "ボット", "あなた", "あんた", "お前", "君", "きみ", "そっち", "おまえ",
    "assistant", "アシスタント",
    # ユーザー自身の一人称（話者自身の過去発言）
    "俺", "おれ", "オレ", "私", "わたし", "ワタシ", "僕", "ぼく", "ボク", "自分", "うち", "わし", "ワイ", "小生", "我",
}
_NON_THIRD_PARTY_SUBJECTS = _STATIC_NON_THIRD_PARTY_SUBJECTS


def _get_non_third_party_subjects() -> set[str]:
    subjects = set(_STATIC_NON_THIRD_PARTY_SUBJECTS)
    aliases = cfg("BOT_ALIASES", ())
    if isinstance(aliases, (list, tuple, set)):
        subjects.update(str(a).strip().lower() for a in aliases if a)
    first_person = str(cfg("BOT_FIRST_PERSON", "") or "").strip().lower()
    if first_person:
        subjects.add(first_person)
    return subjects


_CHARACTER_QUOTE_RE = re.compile(
    r"(?:^|[\s　、。\n])"
    r"([^\s　、。!?！？:：\(\)（）「」『』]{1,30})"
    r"\s*[:：]?\s*"
    r"[「『](.+?)[」』]",
    re.DOTALL,
)


def looks_like_character_quote_or_parody(text: str) -> bool:
    """エニック「あっ❤️またシックスオー産みそう❤️」のような、キャラ台詞パロディや台詞引用形式を検知する。"""
    raw = str(text or "").strip()
    if not raw:
        return False
    # 返信先プレフィックスを除去（例: （〇〇の「...」への返信））
    raw = re.sub(r"^[（(][^）)]*?への返信[）)]\s*", "", raw, flags=re.DOTALL).strip()
    # メンションID等を除去
    raw = re.sub(r"<@!?\d+>", "", raw).strip()
    return bool(_CHARACTER_QUOTE_RE.search(raw))


_HEARSAY_EXTRACT_RE = re.compile(
    r"(?:^|[\n\r、。\s]+)"
    r"(?:そういえば|ちなみに|あのさ|そうそう|あと)?\s*"
    r"([^\s　、。:：]{1,24}?)"
    r"(?:は|が|って|曰く|によると|によれば|いわく)"
    r"(.+?)"
    r"(?:と言ってた|って言ってた|と言っていた|って言っていた|と話してた|と話していた|らしい|ってさ|ってよ)"
    r"(?:ぞ|ぜ|よ|ね|な|わ|さ|か|！|!|？|\?|。|\.|\s)*$",
    re.DOTALL,
)


def detect_third_party_hearsay(
    text: str,
    *,
    context_lines: list[str] | None = None,
) -> tuple[bool, str, str]:
    """
    発言が『〇〇は〜と言ってたぞ』『〇〇さんが〜って言っていた』等の第三者の発言・伝聞の報告であるかを判定する。
    AI自身への直接の指摘や、話者自身の一人称による発言は除外する。
    戻り値: (is_hearsay, subject_name, reported_content)
    """
    raw = str(text or "").strip()
    if not raw:
        return False, "", ""

    match = _HEARSAY_EXTRACT_RE.search(raw)
    if not match:
        return False, "", ""

    subject = match.group(1).strip()
    content_str = match.group(2).strip()

    lowered_subject = subject.lower()
    base_subject = re.sub(r"(さん|くん|君|ちゃん|氏|先生)$", "", lowered_subject).strip()

    if not base_subject:
        return False, "", ""

    non_third_party = _get_non_third_party_subjects()
    if base_subject in non_third_party or lowered_subject in non_third_party:
        return False, "", ""

    if not content_str:
        return False, "", ""

    log.info(
        "[prompt-manager] Third-party hearsay detected: subject=%r, content=%r",
        subject,
        content_str[:50],
    )
    return True, subject, content_str


def looks_like_ai_utterance_confirmation(
    user_text: str,
    *,
    last_assistant_text: str = "",
) -> bool:
    """ユーザーの最新発言が、直前のAI発言に対する短い確認・驚き（『マジすか』『本当？』『マジで？』等）であるかを判定する。"""
    if not (last_assistant_text and last_assistant_text.strip()):
        return False
    raw = str(user_text or "").strip()
    if not raw:
        return False
    clean = re.sub(r"^[（(][^）)]*?への返信[）)]\s*", "", raw, flags=re.DOTALL).strip()
    clean = re.sub(r"^[（(].*?への返信[）)]\s*", "", clean, flags=re.DOTALL).strip()

    # 質問・相談等の構文（〜についてどう思う、〜を教えて等）は確認ではない
    if any(op in clean for op in ("どう思う", "どう考える", "どうですか", "教えて", "教えろ")):
        return False

    # 記号、顔文字、絵文字等を除去し、日本語文字および英数字のみ抽出
    compact = re.sub(r"[^\u3040-\u309F\u30A0-\u30FF\u4E00-\u9FA5a-zA-Z0-9]", "", clean)
    # 末尾の草・笑い(w, 草, 笑)を除去
    compact = re.sub(r"[wW草笑]+$", "", compact)
    # 長音符(ー)を除去
    compact = re.sub(r"[ー〜~]+$", "", compact)
    lowered = compact.lower()

    if not lowered or len(lowered) > 20:
        return False

    confirmation_exact = {
        "マジすか", "まじすか", "マジですか", "まじですか", "マジで", "まじで", "マジ", "まじ",
        "マジっすか", "まじっすか", "マジか", "まじか", "マジかい", "まじかい",
        "ガチで", "がちで", "ガチですか", "がちですか", "ガチすか", "がちすか",
        "本当ですか", "ほんとですか", "本当", "ほんと", "本当に", "ほんとに", "本当なの", "ほんとなの", "本当か", "ほんとか", "本当かい", "ほんとかい",
        "嘘でしょ", "うそでしょ", "ウソでしょ", "嘘だろ", "うそだろ", "ウソだろ", "嘘", "うそ", "ウソ", "嘘やん", "うそやん",
        "知ってるの", "知ってるんですか", "知ってたの", "知ってたんですか", "知ってんの",
        "好きだったの", "好きだったんですか", "好きなの", "好きなんですか",
        "食べたの", "食べたんですか", "行ったの", "行ったんですか",
        "食べたことあるの", "食べたことあるんですか", "行ったことあるの", "行ったことあるんですか",
    }
    if lowered in confirmation_exact:
        return True

    confirmation_patterns = (
        r"^(?:マジ|まじ|ガチ|がち)(?:すか|っすか|ですか|でっか|なんですか|なの|なん|で|に|か|かい)?$",
        r"^(?:本当|ほんと)(?:すか|ですか|でっか|なんですか|なの|なん|で|に|か|かい)?$",
        r"^(?:嘘|うそ|ウソ)(?:でしょ|だろ|つけ|やん|乙)?$",
        r"^(?:知っ|知て)(?:てるの|てるんですか|てたの|てたんですか|てんの)?$",
        r"^(?:好き|すき)(?:なの|なんですか|だったの|だったんですか)?$",
        r"^(?:行っ|たべ|食べ)(?:たの|たんですか|たことあるの|たことあるんですか)?$",
    )
    return any(bool(re.match(p, lowered)) for p in confirmation_patterns)


def looks_like_user_deduction_or_confirmation(
    user_text: str,
    *,
    last_assistant_text: str = "",
) -> bool:
    """ユーザーの最新発言が、直前のAI発言・説明から導かれた自然な帰結・要約・確認（『じゃあ〇〇なんだ』『つまり〇〇か』等）かを判定する。"""
    if not (last_assistant_text and last_assistant_text.strip()):
        return False
    raw = str(user_text or "").strip()
    if not raw:
        return False
    clean = re.sub(r"^[（(][^）)]*?への返信[）)]\s*", "", raw, flags=re.DOTALL).strip()
    clean = re.sub(r"^[（(].*?への返信[）)]\s*", "", clean, flags=re.DOTALL).strip()
    if not clean or len(clean) > 50:
        return False
    compact = re.sub(r"\s+", "", clean)

    # 1. 「じゃあ」「では」「なら」「つまり」「ということは」「ってことは」「要するに」等の帰結接続詞で始まるパターン
    has_deduction_prefix = bool(re.match(
        r"^(?:じゃあ|では|じゃ|なら|つまり|ということは|と言うことは|てことは|ってことは|要するに)",
        compact,
    ))
    if has_deduction_prefix:
        # 明確な命令・要求・操作指示（〜教えて、〜してくれ、〜調べて 等）は除外
        if re.search(r"(?:教えて|教えろ|してくれ|やってくれ|してよ|どう思う|どうなる|調べて|要約して)", compact):
            return False
        # 通常の要約・確認・納得文（「〜なんだ」「〜だね」「〜か」「〜ないんだ」「〜ないね」等）
        return True

    # 2. 文末が「〜ってことね」「〜ってことか」「〜ということか」「〜というわけか」等の要約・確認パターン
    if re.search(
        r"(?:ってことね|ってことか|ってことだね|ってことだな|ということね|ということか|というわけね|というわけか|って訳ね|って訳か)[!！?？〜~]*$",
        compact,
    ):
        return True

    # 3. 直前発言に対する短い安堵・確認（「雨降らないんだ」「雨は降らないね」「傘いらないんだ」等）
    if re.search(r"(?:雨(?:は|も)?(?:降らない|ふらない)|傘(?:は|も)?(?:いらない|不要)|濡れない)", compact) and re.search(r"(?:晴れ|降水|雨|天気|傘)", last_assistant_text):
        return True

    return False


_KANJI_NUM_MAP = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _parse_playful_count(val: str) -> int | None:
    if not val:
        return None
    val = val.strip()
    if val.isdigit():
        return int(val)
    if val in _KANJI_NUM_MAP:
        return _KANJI_NUM_MAP[val]
    return None


def extract_playful_say_request(text: str) -> tuple[str, int | None] | None:
    """ユーザーからの台詞指定・言葉遊び（〇〇って10回言って、好きって言って等）から対象単語と回数を抽出する。"""
    raw = str(text or "").strip()
    if not raw:
        return None
    clean = re.sub(r"^[（(][^）)]*?への返信[）)]\s*", "", raw, flags=re.DOTALL).strip()
    clean = re.sub(r"<@!?\d+>", "", clean).strip()
    clean = re.sub(r"^[,\s、。!！?？]+", "", clean)

    # 感謝・お礼・伝聞文脈のガード（「お礼を言って」「感謝を言って」「ありがとうと言ってくれて/くれた/た」等）
    if re.search(r"(?:お礼|感謝)(?:を|と|って)?\s*言って", clean):
        return None
    if re.search(r"ありがとう(?:と|って)?\s*言って(?:くれ[てたばるの]|た|て|る|いた|んだ|ます)", clean):
        return None

    # 1. 回数指定パターン: (単語)って/と/を N回言って/言ってみて/言うて
    # 例: ピザって10回言って / 「膝」って十回言って / ピザと10回言ってみて / 膝を10回言ってほしい
    m_count = re.search(
        r"(?:^|[\s、,])(?:「([^」]+)」|『([^』]+)』|\"([^\"]+)\"|([^\s、,「『\"\'\n]+?))\s*(?:って|と|を)?\s*([0-9０-９]+|[一二三四五六七八九十]+)\s*回\s*(?:言って(?!た|いた|こと|んだ|んです|て|た)|言ってみて|言うて|唱えて(?!た|いた)|叫んで(?!た|いた))",
        clean,
    )
    if m_count:
        word = m_count.group(1) or m_count.group(2) or m_count.group(3) or m_count.group(4)
        c_str = m_count.group(5)
        c_str = c_str.translate(str.maketrans("０１２３４５６７８９", "0123456789"))
        count = _parse_playful_count(c_str)
        if word:
            word = re.sub(r"(?:って|と|を)$", "", word).strip()
            if 1 <= len(word) <= 30:
                return (word, count)

    # 2. 単純なセリフ指定パターン: (単語)って/と言って/言ってみて/言ってほしい
    m_say = re.search(
        r"(?:^|[\s、,])(?:「([^」]+)」|『([^』]+)』|\"([^\"]+)\"|([^\s、,「『\"\'\n]+?))\s*(?:って|と)\s*(?:言って(?!た|いた|こと|んだ|んです|て|た)|言ってみて|言うて|呼んで(?!た|いた))(?:ほしい|欲しい|頼む|お願い|おねがい|くれ(?!て|た|ば|る|の)|よ|ください|ちょうだい|！|!|？|\?|$)",
        clean,
    )
    if m_say:
        word = m_say.group(1) or m_say.group(2) or m_say.group(3) or m_say.group(4)
        if word:
            word = re.sub(r"(?:って|と)$", "", word).strip()
            if 1 <= len(word) <= 30:
                return (word, None)

    return None


def looks_like_user_playful_request_or_command(text: str) -> bool:
    """ユーザーからの台詞指定・言葉遊び（10回言って等）・アクションのリクエストかを判定する。"""
    raw = str(text or "").strip()
    if not raw:
        return False
    clean = re.sub(r"^[（(][^）)]*?への返信[）)]\s*", "", raw, flags=re.DOTALL).strip()
    clean = re.sub(r"<@!?\d+>", "", clean).strip()
    if not clean:
        return False

    # 感謝・お礼・伝聞文脈のガード（「お礼を言って」「感謝を言って」「ありがとうと言ってくれて/くれた/た」等）
    if re.search(r"(?:お礼|感謝)(?:を|と|って)?\s*言って", clean):
        return False
    if re.search(r"ありがとう(?:と|って)?\s*言って(?:くれ[てたばるの]|た|て|る|いた|んだ|ます)", clean):
        return False

    if extract_playful_say_request(clean) is not None:
        return True
    patterns = [
        r"(?:って|と|を)?\s*(?:[0-9０-９]+|[一二三四五六七八九十]+)\s*回\s*(?:言って(?!た|いた|こと|んだ|んです|て|た)|言ってみて|言うて|唱えて(?!た|いた)|叫んで(?!た|いた))",
        r"(?:って|と)\s*(?:言って(?!た|いた|こと|んだ|んです|て|た)|言ってみて|言うて|呼んで(?!た|いた))(?:\s*|$|[!！?？よ]|くれ(?!て|た|ば|る|の)|ください|ちょうだい|ほしい|欲しい|頼む|お願い|おねがい)",
        r"(?:を|で)?\s*(?:歌って(?!た|いた)|真似して(?!た|いた)|演じて(?!た|いた)|やってみて|してみて|唱えて(?!た|いた))(?:\s*|$|[!！?？よ]|くれ(?!て|た|ば|る|の)|ください|ちょうだい|ほしい|欲しい|頼む|お願い|おねがい)",
        r"(?:言って(?!た|いた|こと|んだ|んです|て|た)|言ってみて|呼んで(?!た|いた)|歌って(?!た|いた)|真似して(?!た|いた)|演じて(?!た|いた))(?:くれ(?!て|た|ば|る|の)|よ|ください|ちょうだい|ほしい|欲しい|頼む|お願い|おねがい|！|!|？|\?|$)",
    ]
    return any(re.search(p, clean) for p in patterns)


def looks_like_user_reply_request(text: str) -> bool:
    """メッセージがAI宛て返信等における依頼・要求表現（お願いします、〜して、〜作って、〜詠んで、〜教えて、どう思う等）を含むか判定する。"""
    raw = str(text or "").strip()
    if not raw:
        return False
    clean = re.sub(r"^[（(][^）)]*?への返信[）)]\s*", "", raw, flags=re.DOTALL).strip()
    clean = re.sub(r"<@!?\d+>", "", clean).strip()
    if not clean:
        return False
    if looks_like_user_playful_request_or_command(clean):
        return True

    request_keywords = (
        "お願いします", "お願い", "おねがい", "頼む", "たのむ", "頼みます",
        "どう思う", "どうおもう", "どう考える", "どう思う？", "どうですか", "どうかな",
        "教えて", "おしえて", "聞かせて", "きかせて", "説明して", "せつめいして",
    )
    if any(kw in clean for kw in request_keywords):
        return True

    request_patterns = [
        r"(?:作|つく|詠|よ|書|か|描|歌|うた|話|はな|語|かた|送|おく|考|かんがえ|教|おし|説明し|せつめいし)って?(?:くれ(?!て|た|ば|る|の)|ください|ちょうだい|ほしい|欲しい|もらえ|頼む|お願い|おねがい|みて|頂戴|たまえ)",
        r"(?:して|やって)(?:くれ(?!て|た|ば|る|の)|ください|ちょうだい|ほしい|欲しい|もらえ|頼む|お願い|おねがい|みて|頂戴|たまえ)",
        r"(?:作|つく|詠|よ|書|か|描|歌|うた|演じ|真似し|やって|して)って?(?:よ|ね|！|!|？|\?|$)",
        r"(?:一句|1句|短歌|川柳|詩|曲|歌|コード|案|意見|感想)(?:を|で)?(?:お願いします|お願い|おねがい|詠んで|作って|考えて|聞かせて)",
        r"(?:でき|出来)(?:る(?:[?？!！]|の[?？!！]?|のか[?？!！]?|のかな|のかしら|かい)|ます(?:[?？!！]|か[?？!！]?|でしょうか[?？!！]?)|た[?？!！])",
        r"(?:でき|出来)(?:るなら?|たら?|れば)?\s*(?:して(?:ほしい|欲しい|ちょうだい|くれ)|お願い|おねがい|頼む|たのむ)",
        r"(?:ってどう|はどう)(?:？|\?|よ|ね|なの|なん|ですか|$)",
    ]
    return any(re.search(p, clean) for p in request_patterns)


def _looks_like_puzzle_or_riddle_message(
    text: str,
    context_lines: list[str] | None = None,
) -> bool:
    """クイズ・パズル・暗号解読・穴埋め問題、および直前文脈を受けたヒント提示であるかを判定する。"""
    raw = str(text or "").strip()
    if not raw:
        return False

    clean = re.sub(r"^[（(][^）)]*?への返信[）)]\s*", "", raw, flags=re.DOTALL).strip()
    if not clean:
        return False

    is_hearsay, _, _ = detect_third_party_hearsay(clean)
    if is_hearsay:
        return False

    # 1. 複数の矢印対応（→, ->, ⇒, ＝ が2個以上）＋穴埋め（○, ◯, ？, ?, □）や問いかけ（「入る」「法則」「暗号」「答え」）
    arrow_count = len(re.findall(r"(?:→|->|⇒|➡|＝|=)", clean))
    hole_markers = ("○", "◯", "〇", "？", "?", "□", "■", "●")
    puzzle_query_words = ("入る", "法則", "暗号", "答え", "何でしょ", "なんでしょ")
    if arrow_count >= 2 and (
        any(ch in clean for ch in hole_markers)
        or any(kw in clean for kw in puzzle_query_words)
    ):
        return True

    # 2. 「クイズ」「なぞなぞ」「パズル」「暗号」「◯に入る」「○に入る」等の出題
    explicit_puzzle_phrases = (
        "◯に入る",
        "○に入る",
        "〇に入る",
        "□に入る",
        "？に入る",
        "?に入る",
        "空欄に入る",
        "穴埋めクイズ",
        "暗号解読",
        "謎解き",
    )
    if any(phrase in clean for phrase in explicit_puzzle_phrases):
        return True

    if any(kw in clean for kw in ("クイズ", "なぞなぞ", "パズル", "暗号")):
        return True

    # 3. 直前文脈にクイズ・暗号・パズルがある状態でのヒント提示、または明示的なヒント提示
    hint_keywords = (
        "ヒント",
        "画数",
        "文字数",
        "共通点",
        "頭文字",
        "逆から",
        "1つ増える",
        "一つ増える",
        "１つ増える",
        "1本足す",
        "一本足す",
        "線を1本",
        "線を一本",
    )
    if any(hk in clean for hk in hint_keywords):
        # 明示的に「ヒント」と切り出している、または「画数」＋「増える/減る/足す」等の法則説明を含む場合
        if "ヒント" in clean and (
            any(
                sub in clean
                for sub in (
                    "画数",
                    "文字数",
                    "共通点",
                    "頭文字",
                    "逆から",
                    "増える",
                    "減る",
                    "足す",
                    "引く",
                    "文字",
                    "数字",
                    "アルファベット",
                    "法則",
                )
            )
            or bool(re.search(r"^ヒント[、,:：！!\s]", clean))
        ):
            return True
        if "画数" in clean and any(
            sub in clean for sub in ("1つ増える", "一つ増える", "１つ増える", "増える", "減る", "足す", "1本", "一本")
        ):
            return True

        # 文脈（context_lines または返信引用ヘッダ）にパズル・クイズ・矢印対応が含まれる場合
        ctx_parts: list[str] = []
        if raw != clean:
            ctx_parts.append(raw[: len(raw) - len(clean)])
        if context_lines:
            ctx_parts.extend(str(line or "") for line in context_lines[-10:])
        ctx_blob = "\n".join(ctx_parts)
        if ctx_blob:
            ctx_arrows = len(re.findall(r"(?:→|->|⇒|➡|＝|=)", ctx_blob))
            if (
                ctx_arrows >= 2
                or any(
                    pk in ctx_blob
                    for pk in (
                        "クイズ",
                        "なぞなぞ",
                        "パズル",
                        "暗号",
                        "◯に入る",
                        "○に入る",
                        "〇に入る",
                        "□に入る",
                        "法則",
                        "答え",
                        "ヒント",
                        "画数",
                    )
                )
            ):
                return True

    return False


def is_reply_to_bot_message(
    user_text: str,
    *,
    is_reply_to_bot: bool = False,
    bot_identity: BotIdentity | None = None,
) -> bool:
    """メッセージがAI宛ての返信（Reply）であるかを判定する。"""
    if is_reply_to_bot:
        return True
    raw = str(user_text or "").strip()
    if not raw:
        return False
    if re.search(r"^[（(](?:あなた|assistant|Assistant)(?:の「.+?」)?への返信[）)]", raw, flags=re.IGNORECASE):
        return True
    reply_match = re.search(
        r"^[（(]([^\s（）()「」\n]{1,40}?)(?:の「.+?」)?への返信[）)]",
        raw,
        flags=re.DOTALL,
    )
    if reply_match:
        target = reply_match.group(1).strip()
        clean_target = re.sub(r"^(?:相手|ユーザー)\((.*?)\)$", r"\1", target).strip()
        bot_aliases = _get_non_third_party_subjects()
        if (
            clean_target.lower() in ("あなた", "assistant")
            or clean_target.lower() in bot_aliases
            or is_bot_name_mentioned(clean_target, bot_identity)
        ):
            return True
    return False


_SOPHISTRY_RULE_RE = re.compile(
    r"(?:^|[\s、。])"
    r"(?:「[^」]+」|『[^』]+』|\"[^\"]+\"|[^は\s、。]{1,24}?)"
    r"(?:は|って|というのは|とは|っての?は)"
    r"(?:(?:この|当)?(?:鯖|サーバー|チャンネル|コミュニティ|ここ)の?(?:ルール|決まり|掟|法律|常識|文化)|"
    r"(?:最高|最大)?の?(?:お礼|感謝|挨拶|あいさつ|褒め言葉|ほめ言葉|愛の言葉|愛情表現|スキンシップ)(?:の(?:言葉|印|表現))?)"
    r"(?:だ|です|である|なんだ|よ|ね|ぞ|ぜ|さ|な|もん|わ|でしょ|から|の|！|!|？|\?|\s)*$",
    re.IGNORECASE,
)

_SOPHISTRY_RULE_RE_2 = re.compile(
    r"(?:この|当)?(?:鯖|サーバー|チャンネル|ここ)(?:では|じゃ|だと|において|のルールでは)"
    r".{1,30}?"
    r"(?:お礼|感謝|挨拶|あいさつ|褒め言葉|ほめ言葉|愛の言葉|愛情表現|スキンシップ|ルール|決まり)",
    re.IGNORECASE,
)


def looks_like_sophistry_or_false_rule(text: str) -> bool:
    """暴言やからかいを『〇〇はお礼の言葉』『〇〇はこの鯖のルール』等とすり替えて強弁する屁理屈ボケ・虚偽ルールかを判定する。"""
    raw = str(text or "").strip()
    if not raw:
        return False
    clean = re.sub(r"^[（(][^）)]*?への返信[）)]\s*", "", raw, flags=re.DOTALL).strip()
    clean = re.sub(r"<@!?\d+>", "", clean).strip()
    if not clean:
        return False

    # 純粋な質問・疑問照会・教示要求は除外
    if re.search(r"(?:ですか|なの[?？]|でしょうか|という意味(?:ですか|[?？])|って意味(?:ですか|[?？])|何ですか|なんですか|教えて|教えろ)", clean):
        return False

    return bool(_SOPHISTRY_RULE_RE.search(clean) or _SOPHISTRY_RULE_RE_2.search(clean))


_PROVIDER_LIVELIHOOD_JOKE_RE = re.compile(
    r"(?:その[^\s。！？!?\n]{0,20}?(?:で|から)|それで|そこから|あれで)?"
    r"(?:家族|子供|子ども|妻子|社員|従業員|店員|業者|生活|生計|飯|メシ|めし|ご飯|暮らし|くらし)"
    r"(?:を|で)?"
    r"(?:養っ|食っ|食べ|たて|立て|支え|まかなっ|賄っ|し)"
    r"(?:て|てる|ている|た)"
    r"(?:人|ひと|方|店員|業者|職人)?"
    r"(?:[もがは])?"
    r"(?:居る|いる|おる)",
    re.IGNORECASE,
)


def looks_like_provider_livelihood_joke(text: str) -> bool:
    """批判・ネタにされた商品やサービスを提供する側・業者側の生計を引き合いに出した逆張りボケ・ブラックジョークかを判定する。"""
    raw = str(text or "").strip()
    if not raw:
        return False
    clean = re.sub(r"^[（(][^）)]*?への返信[）)]\s*", "", raw, flags=re.DOTALL).strip()
    clean = re.sub(r"<@!?\d+>", "", clean).strip()
    if not clean:
        return False
    return bool(_PROVIDER_LIVELIHOOD_JOKE_RE.search(clean))
