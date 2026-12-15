"""ペルソナ口調喪失・一人称すり替わり・文単位希釈ガード検証モジュール。"""
from __future__ import annotations

import re
from typing import Iterable, Sequence

# ペルソナの痕跡とみなす語尾・マーカー（部分文字列）
_PERSONA_TONE_MARKERS = (
    "んですよ", "ですよ", "ますよ", "ですね", "ますね", "んです",
    "ちゃい", "ちゃう", "ぴゃっ",
)

# 禁止一人称（ペルソナ一人称以外のすり替わり判定用）
_FORBIDDEN_FIRST_PERSONS = ("私", "俺", "僕", "自分", "あたし", "わたし")

# 読み仮名の禁止一人称（「お礼」「おれい」等の誤検出を避けるためおれ/オレ直後の「い/イ」および一般カタカナ語を除外）
_FORBIDDEN_FIRST_PERSON_KANA_RE = re.compile(
    r"(?:"
    r"おれ(?![いイ])"
    r"|(?<!カフェ)オレ(?![いイ]|ンジ|ゴン|オ)"
    r"|ぼく"
    r"|ボク(?!シング|サー)"
    r"|わし"
    r"|(?<!イ)ワシ(?!ントン)"
    r"|あたい"
    r")"
)

# 匿名掲示板・カジュアル常体とみなす文末（文末または末尾記号の直前に現れた場合のみ）
# パターン1（標準常体）+ パターン2（方言・カジュアル常体）+ パターン8（推量・断定の素常体）
_PLAIN_TONE_ENDING_RE = re.compile(
    r"(?:だからな|だろな|だよな|だなぁ|だなあ|だな|だろ|だよ"
    r"|じゃね|じゃん|だぜ|だべ|やん|やろ|やで|っしょ|せやな|せや|わけない|わけだ)"
    r"(?=[…‥。]+(?![」』、])|[…‥。]*(?:$|\s))",
    re.MULTILINE,
)

# である調・論文口調とみなす文末（パターン3）
_DEARU_TONE_ENDING_RE = re.compile(
    r"(?:である|であった|に過ぎない|と言える|ということだ)(?=[…‥。．]+(?![」』、])|[…‥。．]*(?:$|\s))",
    re.MULTILINE,
)

# 強い常体文末（混在型パターン7の検出用）
_STRONG_PLAIN_ENDING_RE = re.compile(
    r"(?:だからな|だろな|だよな|やん|じゃね|だぜ)(?=[…‥。]+(?![」』、])|[…‥。]*(?:$|\s))",
    re.MULTILINE,
)

# 無個性な説明文末
_BARE_POLITE_ENDING_RE = re.compile(r"(?:です|ます|でした|ました|ません|ませんでした|だ)[。．]\s*$")

# 丁寧形・ペルソナ形の文末（全常体・断片羅列パターン5判定用）
_POLITE_OR_PERSONA_ENDING_RE = re.compile(
    r"(?:です|ます|でした|ました|ません|ませんでした|ですよ|ますよ|ですね|ますね|んですよ|んです|でしょうか|ですか)[。．\s]*$"
)

# 文末（末尾の句読点・感嘆符・省略記号を除いた形）としてペルソナ・丁寧形とみなす語尾（§48 希釈ガード用）
_PERSONA_SENTENCE_ENDINGS = (
    "んですよ", "んです", "ですよ", "ますよ", "ですね", "ますね",
    "でしょうか", "ですか", "でした", "ました", "ませんでした", "ません",
    "です", "ます", "ちゃう",
    # 方言・カジュアル文末（§68）。B5 は「ペルソナ形の文末がゼロか」だけを見る希釈ガードであり、
    # どのペルソナかは条件A（マーカー）と条件B1が判定する。標準常体の語尾はここへ入れない。
    "やで", "やな", "やろ", "やねん", "やん", "せやな", "せやろ", "せや",
    "や", "わ", "ぞ", "な", "じゃん", "っしょ",
)

def _count_persona_final_sentences(text: str) -> tuple[int, int]:
    """(文の総数, ペルソナ・丁寧形の文末で終わる文の数) を返す。

    文の分割は条件B3と同じ区切り（句読点・感嘆符・疑問符・省略記号・改行）を使う。
    各文は末尾の記号類を取り除いてから文末語尾を照合する（「んですよ…！」も数える）。
    末尾記号の連続（「…！」等）で生じる記号のみの断片は文数に含めない。
    """
    sentences = [s.strip() for s in re.split(r"(?<=[。．！？!?…\n])", text) if s.strip()]
    sentence_total = 0
    persona_final = 0
    for sentence in sentences:
        core = re.sub(r"[…‥。．！!？?\s]+$", "", sentence)
        if not core:
            continue
        sentence_total += 1
        if any(core.endswith(ending) for ending in _PERSONA_SENTENCE_ENDINGS):
            persona_final += 1
    return sentence_total, persona_final


# 厳密なペルソナ・丁寧形文末（§113 条件B5b 希釈率判定用）
# 単独文字の文末（な／や／わ／ぞ）や「せや」「やん」だけでは数えず、多文字の丁寧・ペルソナ文末のみを対象とする。
_STRICT_PERSONA_SENTENCE_ENDINGS = (
    "んですよ", "んです", "ですよ", "ますよ", "ですね", "ますね",
    "でしょうか", "ですか", "でした", "ました", "ませんでした", "ません",
    "です", "ます", "ちゃう",
    "やで", "やな", "やろ", "やねん", "せやな", "せやろ",
)


def _count_strict_persona_sentences(
    text: str,
    effective_markers: Sequence[str],
) -> tuple[int, int]:
    """(文の総数, 厳密なペルソナ文末または実効マーカーを含む文の数) を返す（§113 条件B5b 用）。

    文の分割と末尾記号除去は _count_persona_final_sentences と同一とする。
    各文が _STRICT_PERSONA_SENTENCE_ENDINGS のいずれかで終わるか、
    または文中に effective_markers のいずれかを含む場合に厳密カウントへ含める。
    """
    sentences = [s.strip() for s in re.split(r"(?<=[。．！？!?…\n])", text) if s.strip()]
    sentence_total = 0
    strict_count = 0
    for sentence in sentences:
        core = re.sub(r"[…‥。．！!？?\s]+$", "", sentence)
        if not core:
            continue
        sentence_total += 1
        if any(core.endswith(ending) for ending in _STRICT_PERSONA_SENTENCE_ENDINGS) or any(
            marker in sentence for marker in effective_markers
        ):
            strict_count += 1
    return sentence_total, strict_count


def find_persona_tone_loss(
    body: str,
    *,
    first_person: str = "",
    exempt_max_chars: int = 20,
    markers: Iterable[str] | None = None,
) -> str | None:
    """ペルソナ口調の喪失を検出する。違反があれば理由文字列、なければ None。

    判定仕様 v2 (§48 構造修正反映):
    - 引用行（> で始まる行）・コードブロック・URL は判定材料から除く。
    - 免除: 20文字以下は短文として免除。
    - 実効マーカー: markers が None または空の場合は既定定数 _PERSONA_TONE_MARKERS へフォールバック。
    - 条件A'（一人称すり替わり、パターン6）: first_person が本文に無く、禁止一人称（私/俺/僕/自分/あたし/わたし、
      および読み仮名 おれ/オレ/ぼく/ボク/わし/ワシ/あたい）が本文（鉤括弧「」『』外）にある場合は
      "first_person_mismatch"（マーカー有無やB判定を待たずに即時違反）。
    - 条件B5（文単位の希釈ガード、§48）: 条件A'の次に評価する。3文以上あり、かつペルソナ・丁寧形文末
      （_PERSONA_SENTENCE_ENDINGS）で終わる文が0件の場合は、マーカーの有無にかかわらず
      "no_persona_sentence_endings" とする。
    - 条件B5b（厳密カウントによる希釈率判定、§113）: 条件B5の直後に評価する。多文字の丁寧・ペルソナ文末
      （_STRICT_PERSONA_SENTENCE_ENDINGS、単独文字 な/や/わ/ぞ や せや/やん 単独は除外）で終わる文、
      または文中に effective_markers のいずれかを含む文を厳密カウントし、3文以上かつ厳密カウントが
      文総数の半分未満であれば "persona_dilution" とする。
    - 条件A（ペルソナマーカー確認）: マーカーは文末形（effective_markers）のみで判定する
      （§48 で一人称の部分文字列による近道を廃止。名前を主語に含むだけではマーカー扱いしない）。
      マーカーが存在する場合でも、条件B4（混在型、パターン7）: 強い常体文末（だからな/だろな/だよな/やん/じゃね/だぜ）
      が2つ以上あれば "strong_plain_despite_marker"、1つ以下なら None（通過）。
    - マーカーが無い場合:
      - 条件B1（常体文末、パターン1・2・8）: "plain_endings_without_persona_marker"
      - 条件B2'（である調、パターン3）: "dearu_tone"
      - 条件B2（説明口調、パターン4）: 3文以上すべてが「です/ます/だ＋。」で終わる場合は "bare_explainer_tone"
      - 条件B3（全常体・断片羅列、パターン5）: 文が2つ以上あり、すべての文が丁寧形・ペルソナ形文末でなく
        かつ本文に … と ！ が1つも無い場合は "all_plain_sentences"
    """
    raw = str(body or "").strip()
    if not raw:
        return None

    # 1. コードブロック除去 (```...```)
    cleaned = re.sub(r"```[\s\S]*?```", "", raw)
    # 2. インラインコード除去 (`...`)
    cleaned = re.sub(r"`[^`\n]+`", "", cleaned)
    # 3. URL除去
    cleaned = re.sub(r"https?://\S+", "", cleaned)
    # 4. 引用行除去 (> で始まる行)
    non_quote_lines = [line.strip() for line in cleaned.splitlines() if line.strip() and not line.strip().startswith(">")]
    target_text = "\n".join(non_quote_lines).strip()

    # 免除: 判定対象が空、または免除字数以下
    if not target_text or len(target_text) <= exempt_max_chars:
        return None

    # 実効マーカーの決定: None または空の場合は既定定数へフォールバック
    effective_markers: tuple[str, ...]
    if markers is None:
        effective_markers = _PERSONA_TONE_MARKERS
    else:
        normalized_markers = tuple(m.strip() for m in markers if m and m.strip())
        effective_markers = normalized_markers if normalized_markers else _PERSONA_TONE_MARKERS

    # 条件A': 一人称すり替わり（パターン6）
    # first_person が指定されており、鉤括弧外の本文に first_person が無く、禁止一人称が含まれる場合は即違反
    if first_person and first_person.strip():
        fp = first_person.strip()
        text_without_brackets = re.sub(r"「[\s\S]*?」|『[\s\S]*?』", "", target_text)
        if fp not in text_without_brackets and (
            any(p in text_without_brackets for p in _FORBIDDEN_FIRST_PERSONS)
            or bool(_FORBIDDEN_FIRST_PERSON_KANA_RE.search(text_without_brackets))
        ):
            return "first_person_mismatch"

    # 条件B5: 文単位の希釈ガード（§48）
    # 3文以上あり、ペルソナ・丁寧形の文末で終わる文が1つも無い場合は、
    # マーカーの有無にかかわらず口調喪失とする。
    _sentence_total, _persona_final_count = _count_persona_final_sentences(target_text)
    if _sentence_total >= 3 and _persona_final_count == 0:
        return "no_persona_sentence_endings"

    # 条件B5b: 厳密カウントによる希釈率判定（§113）
    # 単独文字文末（な／や／わ／ぞ）や「せや」「やん」だけでは数えず、
    # 多文字の丁寧・ペルソナ文末または実効マーカーを含む文が半分未満なら口調喪失とする。
    if _sentence_total >= 3:
        _strict_total, _strict_count = _count_strict_persona_sentences(target_text, effective_markers)
        if _strict_total >= 3 and _strict_count * 2 < _strict_total:
            return "persona_dilution"

    # 一人称の名前が主語として含まれるだけではマーカー扱いしない（§48）。
    # ペルソナ口調の判定は文末形マーカーでのみ行う。
    has_marker = any(m in target_text for m in effective_markers)

    if has_marker:
        # 条件B4: 混在型（パターン7）
        # マーカーがあっても強い常体文末（だからな／だろな／だよな／やん／じゃね／だぜ）が2つ以上あれば違反
        strong_plain_matches = _STRONG_PLAIN_ENDING_RE.findall(target_text)
        if len(strong_plain_matches) >= 2:
            return "strong_plain_despite_marker"
        return None

    # 条件B1: 掲示板・カジュアル常体文末の検出（パターン1・2・8）
    if _PLAIN_TONE_ENDING_RE.search(target_text):
        return "plain_endings_without_persona_marker"

    # 条件B2': である調の検出（パターン3）
    if _DEARU_TONE_ENDING_RE.search(target_text):
        return "dearu_tone"

    # 条件B2 / B3: ペルソナ特有の感嘆符や間（… や ！）が存在しない場合の構造検査
    if "…" not in target_text and "！" not in target_text and "!" not in target_text:
        # 。、！、？、… または改行で文を分割（区切り記号を各文末尾に保持する肯定後読み）
        sentences = [s.strip() for s in re.split(r"(?<=[。．！？!?…\n])", target_text) if s.strip()]

        # 条件B2: 3文以上の無個性説明口調（パターン4）
        if len(sentences) >= 3 and all(_BARE_POLITE_ENDING_RE.search(s) for s in sentences):
            return "bare_explainer_tone"

        # 条件B3: 全常体・断片羅列（パターン5）
        # 文が2つ以上あり、すべての文が丁寧形・ペルソナ形の文末で終わっていない
        if len(sentences) >= 2 and all(not _POLITE_OR_PERSONA_ENDING_RE.search(s) for s in sentences):
            return "all_plain_sentences"

    return None


# 理由コード -> 表示用日本語文（ふたば等、理由文をログへ出すフロント向け）
_PERSONA_TONE_REASON_MESSAGES: dict[str, str] = {
    "first_person_mismatch": "一人称の不一致（ペルソナ一人称ではなく、禁止一人称が使用されています）",
    "plain_endings_without_persona_marker": "ペルソナ語尾・一人称が皆無で、常体文末が含まれています",
    "dearu_tone": "ペルソナ語尾・一人称が皆無で、である調が含まれています",
    "bare_explainer_tone": "ペルソナ語尾・一人称や間・感嘆が皆無で、無個性な説明口調（です・ます・だ止め）が連続しています",
    "all_plain_sentences": "ペルソナ語尾・一人称や間・感嘆が皆無で、全常体・断片羅列になっています",
    "strong_plain_despite_marker": "ペルソナマーカーが含まれていますが、強い常体文末が複数混在しています",
    "no_persona_sentence_endings": "文末がすべて常体で、ペルソナ口調の文末が1つもありません",
    "persona_dilution": "大半の文が常体の論評口調で、ペルソナ口調の文末が半分未満しかありません",
}


def persona_tone_reason_message(code: str | None) -> str:
    """find_persona_tone_loss の理由コードを表示用日本語文へ変換する。

    未知のコードはそのまま返し、None / 空文字は空文字を返す。
    """
    if not code:
        return ""
    return _PERSONA_TONE_REASON_MESSAGES.get(str(code), str(code))
