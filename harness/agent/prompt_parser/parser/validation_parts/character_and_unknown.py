"""キャラ逸脱・異常拒絶・理解不能・自己矛盾・未接地人名検知モジュール。"""
from __future__ import annotations

import re

from . import VALIDATION_LOG as log
from .parrot import _is_short_noun_reaction_clause

def _is_quotation_use(reply: str, start: int, end: int, user_text: str) -> bool:
    """マッチした禁止語（reply[start:end]）が引用括弧内またはユーザー発言の逐語引用かを判定する。"""
    if not reply or start < 0 or end > len(reply) or start >= end:
        return False

    # 1. 返信文中の引用括弧（「……」または『……』）の内側にある場合
    for quote_pattern in (r"「[^」]*」", r"『[^』]*』"):
        for q_match in re.finditer(quote_pattern, reply):
            if q_match.start() < start and end < q_match.end():
                return True

    # 2. ユーザー発言の連続部分文字列（4文字以上、4文字以上の語では語単体一致を避けるため len+1 以上）
    #    であってマッチ箇所を含むものを、そのまま含んでいる場合
    u = str(user_text or "")
    if not u:
        return False

    word = reply[start:end]
    min_quote_len = max(4, len(word) + 1)
    search_pos = 0
    while True:
        u_idx = u.find(word, search_pos)
        if u_idx == -1:
            break
        left = 0
        while (
            start - left - 1 >= 0
            and u_idx - left - 1 >= 0
            and reply[start - left - 1] == u[u_idx - left - 1]
        ):
            left += 1
        right = 0
        while (
            end + right < len(reply)
            and u_idx + len(word) + right < len(u)
            and reply[end + right] == u[u_idx + len(word) + right]
        ):
            right += 1
        if left + len(word) + right >= min_quote_len:
            return True
        search_pos = u_idx + 1

    return False


def looks_like_character_deviation(
    reply: str,
    *,
    user_text: str = "",
) -> bool:
    """
    返答がキャラクター設定から著しく逸脱し、
    相手に対する暴言・罵倒、乱暴な二人称（あんた、お前等）、または攻撃的・威嚇的な口調になっていないかを判定する。
    """
    r = str(reply or "").strip()
    if not r:
        return False

    u = str(user_text or "").strip()

    # 1. 禁止された乱暴な二人称（引用括弧内・逐語引用でない場合）
    pronoun_pattern = (
        r"(あんた|お前|おまえ|貴様|てめえ|(?:^|(?<=[\s、。！？!?.…「」『』\n]))手前)"
        r"(?:[はがのもにへよりからでってのみらこな]|[、。！？!?.…\s\n]|$)"
    )
    for match in re.finditer(pronoun_pattern, r):
        if not _is_quotation_use(r, match.start(1), match.end(1), u):
            word = match.group(1)
            log.warning("[prompt-manager] looks_like_character_deviation detected: forbidden pronoun %r in %r", word, r[:50])
            return True

    # 2. 禁止された直接の罵倒語・攻撃的命令語
    abusive_pattern = (
        r"(?:"
        r"黙れ|"
        r"黙ってろ|"
        r"すっこんでろ|"
        r"消えろ|"
        r"死ね|"
        r"くたばれ|"
        r"うぜえ|"
        r"キモいんだよ|"
        r"アホンダラ"
        r")"
    )
    for match_abuse in re.finditer(abusive_pattern, r):
        if not _is_quotation_use(r, match_abuse.start(), match_abuse.end(), u):
            word = match_abuse.group(0)
            log.warning("[prompt-manager] looks_like_character_deviation detected: abusive word %r in %r", word, r[:50])
            return True

    # 3. 相手に対する威嚇・攻撃的語尾（〜てろよ、〜しろよ、〜じゃねえよ等）
    aggressive_tail_pattern = r"(?:てろよ|しろよ|するなよ|すんなよ|じゃねえよ|だろよ)[!！…\.\?？~〜\s]*$"
    if re.search(aggressive_tail_pattern, r):
        from lib.config_utils import cfg
        polite_pattern = str(cfg("CHARACTER_DEVIATION_POLITE_PATTERNS", "") or "").strip()
        if not polite_pattern:
            polite_pattern = r"(?:です|ます|でした|ました)"
        has_polite_or_fear = bool(re.search(polite_pattern, r))
        if not has_polite_or_fear:
            log.warning("[prompt-manager] looks_like_character_deviation detected: aggressive tail in %r", r[:50])
            return True

    # 4. 相手に対する異常者扱い・ヒステリックな対話拒絶（非常識、怖いですから言わないで等）
    if looks_like_abnormal_rejection(r):
        log.warning("[prompt-manager] looks_like_character_deviation detected: abnormal rejection in %r", r[:50])
        return True

    return False


ABNORMAL_REJECTION_PATTERNS: tuple[str, ...] = (
    # 1. 非常識扱い・非難
    r"非常識(?:なこと|な人|扱い|ですよ|です|ですね|言わないで|言わんで)",
    r"常識(?:が|は)?(?:ない|なさすぎ|ないんですか|ないんですかね)",
    # 2. 怖いですから(もう)?(言わないで|やめて|話しかけないで)
    r"怖い(?:ですから|だから|ですし)[、，\s]*(?:もう)?(?:言わないで|言わんで|やめて|話しかけないで|やめてください|言わないでください)",
    # 3. 言わないでください、怖いですから / やめてください、怖いですから
    r"(?:言わないで|言わんで|やめて)(?:ください|よ)?[、，\s]*(?:もう)?怖い(?:ですから|だから|ですし)",
    # 4. 頭おかしい / 異常ですよ / 気は確か
    r"頭(?:が|は)?(?:おかしい|変|狂って)",
    r"異常(?:ですよ|です|ですね|扱い)",
    r"気(?:は|でも)?(?:確か|狂った)",
    # 5. 相手の自然な確認・発言に対する理不尽な意味勘違い難癖・逆ギレ
    r"(?:言っ|話して)る意味(?:を)?勘違いして(?:ない|ません|る)",
    r"(?:勘違い|誤解)(?:してないですか|してませんか|しないでください)",
)


def looks_like_abnormal_rejection(reply: str) -> bool:
    """
    返答が相手のボケや発言に対して『非常識』と見下して非難したり、
    『怖いですから言わないでください』とヒステリックに対話を拒絶・逃走しているかを判定する。
    """
    r = str(reply or "").strip()
    if not r:
        return False

    return any(bool(re.search(pat, r)) for pat in ABNORMAL_REJECTION_PATTERNS)


LANGUAGE_CAPABILITY_PATTERNS: tuple[str, ...] = (
    # 日本語しか〜（わからない/話せない/使えない/対応していない 等）
    r"(?:日本語|にほんご)(?:しか|だけ|のみ)(?:わから|分から|話せ|喋れ|しゃべれ|理解でき|使え|対応して|無理|ダメ|だめ)",
    # 英語/外国語/他言語 は〜（わからない/話せない/読めない 等）
    r"(?:英語|えいご|外国語|他言語|日本語以外|他の言葉)(?:は|が|なんて|など|とか)?(?:わから|分から|話せ|読め|理解でき|喋れ|しゃべれ|使え|対応でき)",
    # 日本語で話して / 日本語ならわかる
    r"(?:日本語|にほんご)(?:で|なら|表記で)(?:話して|言って|書いて|頼む|お願い|お話し|わかる|分かる)",
)

INCOMPREHENSION_REPLY_PATTERNS: tuple[str, ...] = (
    # 1. 意味・意図がつかめない・わからない・取れない
    r"(?:意味|意図)(?:が|は|も)?(?:ちょっと|よく|さっぱり|全然|まったく|あまり|イマイチ|いまいち)?(?:わから|分から|つかめ|掴め|取れ|とれ|取りづら|とりづら|取れない|理解でき|見え|測りかね)",
    # 2. 何のこと・何を言っているのか・何がどう わからない
    r"何(?:のこと|を言っ|を話して|がどう|のことだか)(?:のか|んだか|のかさっぱり|のかよく)?(?:.*)?(?:わから|分から|理解でき)",
    # 3. 〜と言われても / 聞かれても / 〜られても わからない・意味がつかめない・知らない
    r"(?:言われても|聞かれても|言われましても|話されても|[ら|れ]れても)(?:.*)?(?:わから|分から|理解でき|つかめ|掴め|知ら)",
    # 4. 突然のことで / いきなり〜で わからない・意味がつかめない
    r"(?:突然|いきなり|急)(?:のことで|なことで|のことすぎて)?(?:.*)?(?:意味(?:が|は)?(?:つかめ|掴め|わから|分から)|(?:さっぱり|よく|ちょっと)?(?:わから|分から))",
    # 5. 〜について / 〜のことは (よく/さっぱり/全然) わからない
    r"(?:について|に関しては|のことは|の件は|は)(?:.*)?(?:よく|さっぱり|全然|まったく|サッパリ|ちっとも)(?:わから|分から|知ら|理解でき)",
    # 6. 一人称/キャラ名 には (ちょっと/よく/さっぱり) (意味が/意図が)? わからない/つかめない
    r"(?:(?:私|わたし|僕|ぼく|俺|おれ|自分|うち)|[ぁ-んァ-ヶ一-龠A-Za-z0-9_]{1,10})には(?:.*)?(?:よく|さっぱり|全然|まったく|ちょっと)?(?:意味が|意図が)?(?:わから|分から|つかめ|掴め)",
    # 7. さっぱりわからない / 全然わからない / よくわからない (文末・言い切り)
    r"(?:さっぱり|全然|まったく|サッパリ|ちっとも)(?:わから|分から|知ら|理解でき)(?:ない|ねェ|ん|ないんですよ|ないんだ|ないです|ません|ぬ)",
    # 8. わけがわからない
    r"(?:わけ|訳|ワケ)が(?:わから|分から)",
    # 9. 理解できない / 理解が追いつかない
    r"(?:さっぱり|全然|まったく|ちょっと)?理解(?:が追いつ|でき|いたしかね)",
    # 10. 単語・発言に対する聞き返し・困惑・逆質問（何ですか・何ですよ等）
    r"[「『][^「」『』\n]{1,40}[」』]って何(?:ですよ|ですか|なんだ|なの|だよ|かしら|ね)",
    r"何(?:を言っ|のこと言っ|のこと話して)(?:て|た)?(?:る|のですか|んですか)",
    r"何を言い出すんですか",
    r"[「『][^「」『』\n]{1,40}[」』]って(?:どういう意味|何のこと)",
)

UNKNOWN_WORD_INCOMPREHENSION_PATTERNS: tuple[str, ...] = (
    # 『〇〇』って何ですか / 『〇〇』って何ですよ / 「〇〇」ってどういう意味 など
    r"[「『]([^「」『』\n]{1,30})[」』]って(?:何|なに|どういう意味|何のこと|何なんだ|誰)",
    r"[「『]([^「」『』\n]{1,30})[」』]って何(?:ですよ|ですか|なんだ|なの|かしら|だよ|ね)",
    r"[「『]([^「」『』\n]{1,30})[」』](?:とは|って誰|ってなに)",
)


def looks_like_unknown_word_incomprehension(reply: str) -> bool:
    """生成された返信が、ユーザーの単語に対して『何ですか』『どういう意味ですか』等と聞き返して不知・困惑を表明しているかを判定する。"""
    r = str(reply or "").strip()
    if not r:
        return False

    return any(bool(re.search(pat, r)) for pat in UNKNOWN_WORD_INCOMPREHENSION_PATTERNS)


def extract_unknown_incomprehension_word(reply: str) -> str:
    """不知・困惑を表明している返答から、対象となっている単語（カギ括弧内等）を抽出する。"""
    r = str(reply or "").strip()
    if not r:
        return ""
    for pat in UNKNOWN_WORD_INCOMPREHENSION_PATTERNS:
        m = re.search(pat, r)
        if m and m.group(1):
            w = m.group(1).strip()
            if w:
                return w
    return ""


def looks_like_unknown_or_incomprehension_reply(
    reply: str,
    *,
    user_text: str = "",
) -> bool:
    """
    返答がユーザーの発言に対して理解不能・意味不明・「わからない」と困惑しているかを判定する。
    ただし言語能力に関する言及（「日本語しかわからない」等）や親切な案内、共感の二重否定は除外する。
    """
    r = str(reply or "").strip()
    if not r:
        return False

    from lib.config_utils import cfg

    # 1. 言語対応・能力の言及（日本語しかわからない等）はスキップ対象外
    if any(re.search(pat, r) for pat in LANGUAGE_CAPABILITY_PATTERNS):
        return False

    # 2. 親切な質問案内（「わからないことがあったら聞いてね」等）はスキップ対象外
    if re.search(r"(?:わから|分から)ない(?:こと|点|ところ|部分)(?:が|は)?(?:あれ|あっ|たら)", r):
        return False

    # 3. 二重否定による共感（「わからなくもない」等）はスキップ対象外
    if re.search(r"わからなく[もは]ない|わからない[でわけ][もは]ない", r):
        return False

    # 4. コンフィグによるカスタム除外パターン
    custom_exclude = str(cfg("SKIP_UNKNOWN_REPLY_EXCLUDE_PATTERNS", "") or "").strip()
    if custom_exclude and re.search(custom_exclude, r):
        return False

    # 5. コンフィグによるカスタム追加パターン
    custom_extra = str(cfg("SKIP_UNKNOWN_REPLY_EXTRA_PATTERNS", "") or "").strip()
    if custom_extra and re.search(custom_extra, r):
        return True

    # 6. 基本の理解不能・不知パターン照合
    return any(bool(re.search(pat, r)) for pat in INCOMPREHENSION_REPLY_PATTERNS)


def should_skip_unknown_reply(
    reply: str,
    *,
    user_text: str = "",
    is_primary_channel: bool = False,
    is_direct: bool = False,
    force_response: bool = False,
) -> bool:
    """
    設定 SKIP_UNKNOWN_REPLY_ENABLED が有効で、返答が理解不能・「わからない」系である場合に
    返信をスキップすべきかを判定する。
    ただし、OLLAMA_CHANNEL_ID で指定されたチャンネル（is_primary_channel=True）や、
    メンションなどで直接話しかけられた場合（is_direct=True または force_response=True）は
    例外としてスキップせず返信する。
    """
    from lib.config_utils import cfg_bool
    if not cfg_bool("SKIP_UNKNOWN_REPLY_ENABLED", True):
        return False

    if is_primary_channel or is_direct or force_response:
        return False

    return looks_like_unknown_or_incomprehension_reply(reply, user_text=user_text)


# 既知・好意・体験済みの表現パターン
_FAVORITE_OR_EXPERIENCED_PATTERNS: tuple[str, ...] = (
    r"(?:大好[き物]|好[き物]|愛用|大ファン|お気に入り)",
    r"(?:食べたこと(?:が|は)?ある|よく食べ[るます]|食べ[たてまし]|美味しかった|おいしかった)",
    r"(?:行ったこと(?:が|は)?ある|よく行[くきます]|行っ[たてまし]|訪問し[たて])",
)

_KNOWN_SUBJECT_PATTERNS: tuple[str, ...] = (
    r"(?:知って[るいます]|知ってた|当然知って|もちろん知って|有名[だです])",
)

# 前言撤回・未体験・不知の表現パターン
_INEXPERIENCED_OR_TASTE_QUERY_PATTERNS: tuple[str, ...] = (
    r"(?:本当に|ほんとに)?(?:美味しい|おいしい)(?:の|んですか|んですかね|のか|のですか|のかしら|のか…|の…)[！？!?…\.\s]*",
    r"(?:いつか|今度|そのうち|一度は)?(?:食べてみたい|行ってみてえ|行ってみたい|試してみたい|味わってみたい)",
    r"(?:食べたこと(?:が|は)?ない|行ったこと(?:が|は)?ない|行っ[たて]ことない|食べ[たて]ことない)",
    r"(?:どんな味|どんな感じ|どんなお店)(?:なんですか|なの|なのか|ですか)",
)

_UNKNOWN_DENIAL_PATTERNS: tuple[str, ...] = (
    r"(?:全然|さっぱり|まったく|よく)?(?:知らない|知らなくて|聞いたことない|知らなかった)",
)

# 否定・嫌悪の表現パターン
_DISLIKE_OR_DENIAL_PATTERNS: tuple[str, ...] = (
    r"(?:大嫌い|嫌い(?:ですよ|です|だ|なんですよ|なんだ)|好きじゃない|好きではありません|苦手なんですよ|苦手です|受け付けない)",
)


def looks_like_self_contradicting_reply(
    reply: str,
    *,
    last_assistant_text: str = "",
    user_text: str = "",
) -> bool:
    """直前の自己発言（スタンス）と今回の返答が明白に矛盾・前言撤回しているかを判定する。

    例: 直前で『大好き』『食べた』『知っている』と答えていた対象に対して、
    今回の返答で『本当に美味しいんですか…！いつか食べてみたい』『食べたことない』『知らない』や
    『嫌いですよ…！』と未体験・不知・嫌悪を装って前言撤回している場合を検知する。
    """
    r = str(reply or "").strip()
    last_a = str(last_assistant_text or "").strip()
    u = str(user_text or "").strip()
    if not r or not last_a:
        return False

    # 1. ユーザーからの訂正・指摘に対する素直な訂正や受容は除外（過剰検知防止）
    if u and re.search(r"(?:違う|ちがう|じゃない|違く|勘違い|誤解|嘘|うそ)", u):
        if re.search(r"(?:すみません|ごめんなさい|勘違い|間違え|失礼|そうだったんですね|知らなかった|ぴゃ|わわ)", r):
            return False

    # 2. 短い単語ツッコミや感嘆（15文字以下）で、前言撤回の述語（嫌い、未体験、不知）を含まないものは除外
    has_dislike_reply = any(re.search(pat, r) for pat in _DISLIKE_OR_DENIAL_PATTERNS)
    has_inexp_reply = any(re.search(pat, r) for pat in _INEXPERIENCED_OR_TASTE_QUERY_PATTERNS)
    has_unknown_reply = any(re.search(pat, r) for pat in _UNKNOWN_DENIAL_PATTERNS)

    if not (has_dislike_reply or has_inexp_reply or has_unknown_reply):
        if len(r) <= 15 and _is_short_noun_reaction_clause(r):
            return False

    # 3. 直前発言が好意・体験済みスタンスを持っているか
    has_favorite_or_exp = any(re.search(pat, last_a) for pat in _FAVORITE_OR_EXPERIENCED_PATTERNS)

    if has_favorite_or_exp and has_inexp_reply:
        log.warning(
            "[prompt-manager] looks_like_self_contradicting_reply detected: favorite/exp contradicted (last=%r, reply=%r)",
            last_a[:40],
            r[:40],
        )
        return True

    # 4. 直前発言が既知スタンスを持っているか
    has_known = any(re.search(pat, last_a) for pat in _KNOWN_SUBJECT_PATTERNS)

    if has_known and has_unknown_reply:
        log.warning(
            "[prompt-manager] looks_like_self_contradicting_reply detected: known stance contradicted (last=%r, reply=%r)",
            last_a[:40],
            r[:40],
        )
        return True

    # 5. 直前発言が好意・体験スタンスを持っているのに対し、今回返答が嫌い・否定の前言撤回をしているか
    if has_favorite_or_exp and has_dislike_reply:
        log.warning(
            "[prompt-manager] looks_like_self_contradicting_reply detected: favorite stance contradicted with dislike (last=%r, reply=%r)",
            last_a[:40],
            r[:40],
        )
        return True

    return False


_PERSON_FULLNAME_RE = re.compile(r"[ァ-ヶー]{2,}・[ァ-ヶー]{2,}")
_KATAKANA_TOKEN_RE = re.compile(r"[ァ-ヶー]{2,}")
_PERSON_CONTEXT_PATTERN = re.compile(r"(?:の二番煎じ|みたいな|級の|選手|投手|打者|監督|コーチ)")


def find_ungrounded_person_names(
    comment: str,
    allowed_terms: set[str],
    *,
    stopwords: set[str] | None = None,
    persona_names: set[str] | None = None,
) -> list[str]:
    """生成文から、コンテキスト（allowed_terms）にグラウンディングされていない人名・固有名詞を検出する。
    - パターンA（フルネーム）: カタカナの中黒連結名（例: アダム・リゲイ）。連結全体が allowed_terms に無く、
      かつ構成要素の両方とも allowed_terms に無い場合は違反。
    - パターンB（単独名＋人物文脈）: カタカナ語で、同一文内に人物文脈パターン（の二番煎じ、選手、監督等）と共起し、
      allowed_terms、stopwords、persona_names のいずれにも含まれない場合は違反。
    """
    raw = str(comment or "").strip()
    if not raw:
        return []

    # 引用行を除外した本文を対象とする
    non_quote_lines = [line.strip() for line in raw.splitlines() if line.strip() and not line.strip().startswith(">")]
    body = "\n".join(non_quote_lines)
    if not body:
        return []

    stop_words = stopwords or set()
    p_names = persona_names or set()
    allowed_norm = {t.lower().replace("・", "") for t in allowed_terms}
    allowed_raw = set(allowed_terms)

    violations: list[str] = []
    seen: set[str] = set()

    # パターンA: カタカナ・フルネーム（中黒区切り）
    for m in _PERSON_FULLNAME_RE.finditer(body):
        full_name = m.group(0).strip()
        if full_name in allowed_raw or full_name.lower() in allowed_norm:
            continue
        parts = full_name.split("・")
        # 構成要素の両方がコンテキストにあれば許容（例: 「マギー」と「ジェリー」が共にあればマギー・ジェリーは許容）
        if all(p in allowed_raw or p.lower() in allowed_norm for p in parts):
            continue
        if full_name not in seen:
            seen.add(full_name)
            violations.append(full_name)

    # パターンB: 文ごとの人物文脈共起チェック
    sentences = re.split(r"(?<=[。！？!?\n])", body)
    for s in sentences:
        s_clean = s.strip()
        if not s_clean or not _PERSON_CONTEXT_PATTERN.search(s_clean):
            continue
        for km in _KATAKANA_TOKEN_RE.finditer(s_clean):
            token = km.group(0).strip()
            if len(token) < 2:
                continue
            if (
                token in allowed_raw
                or token.lower() in allowed_norm
                or token in stop_words
                or token in p_names
            ):
                continue
            # フルネームの部分文字列として既に違反登録されていれば重複追加しない
            if any(token in v for v in violations):
                continue
            if token not in seen:
                seen.add(token)
                violations.append(token)

    return violations
