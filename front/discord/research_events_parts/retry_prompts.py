"""返信前リサーチの判定補助・再生成プロンプト生成を担当するモジュールレベル純粋関数群。"""
import re
import unicodedata
from typing import Any

from ollama_bot.ollama_chat_.ollama_chat_helpers import looks_like_feedback_text
from harness.agent.tool_registry.web_research import is_plausible_topic_subject

def should_send_timeout_fallback(
    *,
    is_primary_channel: bool = False,
    is_direct: bool = False,
    force_response: bool = False,
) -> bool:
    try:
        import ollama_bot.ollama_chat_.ollama_chat_helpers as helpers
        return helpers.should_send_timeout_fallback(
            is_primary_channel=is_primary_channel,
            is_direct=is_direct,
            force_response=force_response,
        )
    except Exception:
        pass
    return bool(is_primary_channel or is_direct or force_response)


_TOPIC_OPINION_EVASION_LACK_PATTERN = re.compile(
    r"(?:詳しく|しら|知ら|分から|わから|やったこと)(?:な|無)くて|"
    r"(?:詳しく|しら|知ら|分から|わから|やったこと)(?:な|無)い(?:から|ので|んだ|んです|んす|からさ)?|"
    r"全然(?:詳しく|知ら|分から|わから)|"
    r"さっぱり(?:詳しく|知ら|分から|わから)",
    re.IGNORECASE,
)
_TOPIC_OPINION_EVASION_APOLOGY_PATTERN = re.compile(
    r"(?:ごめん|すみません|すいません|申し訳|許して|"
    r"教えられ|答えられ)(?:ない|へん|ません)?|"
    r"わからない|わかんない|知らな(?:い|ん)|お役に立て",
    re.IGNORECASE,
)


def _extract_speaker_from_context_line(line: str) -> str:
    line_no_ts = re.sub(r"^\[\d{1,2}:\d{2}(?::\d{2})?\]\s*", "", line.strip())
    if ":" in line_no_ts:
        speaker_part = line_no_ts.split(":", 1)[0].strip()
        return re.sub(r"\s*(?:\([^)]*\)|\[[^\]]*\])\s*$", "", speaker_part).strip()
    return ""


def _looks_like_topic_opinion_evasion_reply(reply_text: str) -> bool:
    text = str(reply_text or "").strip()
    if not text:
        return False
    if not _TOPIC_OPINION_EVASION_LACK_PATTERN.search(text):
        return False
    return bool(_TOPIC_OPINION_EVASION_APOLOGY_PATTERN.search(text))


def _is_abnormal_or_abusive_topic(topic: str, user_text: str = "") -> bool:
    t = str(topic or "").strip()
    u = str(user_text or "").strip()
    if not t:
        return True
    if not is_plausible_topic_subject(t):
        return True
    if looks_like_feedback_text(t) or looks_like_feedback_text(u):
        return True
    if re.search(r"[!！?？#@$%^&*()_+=\[\]{}|\\:;\"'<>,./~`¥-]{2,}", t):
        return True
    return False


def _build_topic_opinion_retry_prompt(base_prompt: str) -> str:
    return (
        f"{base_prompt}\n\n"
        "[回答の再生成指示（不知・謝罪逃げの禁止）]\n"
        "直前の回答は『詳しくないからごめんなさい』『わからない』と不知を理由に回答を放棄・謝罪してしまっていました。\n"
        "あなた自身に体験や詳しい知識がなくても全く問題ありません。\n"
        "外部調査結果にある世間の評判やそれぞれの特徴・面白さ（演出の楽しさ、予想やレースの迫力、ゲーム性の違いなど）を踏まえて、"
        "『ネットの評判だと〜らしいよ』『それぞれ〜なところが人気みたい』と客観的な評判を紹介する形で、相手の質問に必ず答えてください。\n"
        "謝罪や『詳しくないからわからない』という回答放棄は絶対に禁止です。\n"
        "設定されたキャラクターの口調を維持しつつ、セリフ本文のみを出力してください。"
    )


_RESEARCH_DUMP_QUESTION_PATTERN = re.compile(
    r"[?？]|"
    r"(?:何|なに|どう|どれ|どこ|いつ|誰|だれ|どのくらい|いくら|何故|なぜ|なんで|どうして)|"
    r"(?:教え(?:て|てください|てほしい|てくれ)|知っ(?:てる|てます|てたら)|kwsk)|"
    r"(?:(?:ですか|ますか|のか|かい|のかな|んだっけ|でしょうか)[\s。!！]*$)",
    re.IGNORECASE,
)

_RESEARCH_DUMP_REACTION_PATTERN = re.compile(
    r"(?:"
    # 感想・共感・所感
    r"美味し(?:かった|い|そう)|おいし(?:かった|い|そう)|"
    r"(?:よかっ|良かっ)(?:た|ですね|たね|たり)|"
    r"(?:すご|凄)(?:い|かった|そう)|"
    r"(?:楽し|たのし)(?:かった|い|そう)|"
    r"(?:いい|良|よ)い(?:ね|な|ですね|ですよ)|"
    r"(?:うらやまし|羨まし)|"
    # 体験・行動の受容・相槌（〜したんだ、〜したんですね、〜したんですか等）
    r"(?:飲|食|買|行|見|聞|読|遊|使|試|作|乗|持)(?:んだ|べた|った|った|た|いた|んだ|んだ|った|した|った|った)(?:ん|の|んです|んだ|のか|ですか|ね|な|よ)?|"
    r"(?:した|だった|られた)(?:ん|の|んです|んだ|のか|ですか|ね|な|よ)(?:か|ね|！|!|？|\?|$)|"
    r"(?:たん|たんす|たの|たんで|だったん|でした)(?:ね|か|よ|さ)|"
    r"(?:ですね|ますね|でしたね|ましたね)|"
    # 相槌から始まる文
    r"(?:^|[\n。！？!?])\s*(?:へえ|へー|おお|わあ|わー|えっ|そうなん|そうなんだ|なるほど)"
    r")",
    re.IGNORECASE,
)


def _looks_like_raw_research_dump(
    reply_text: str,
    research_summary: str,
    user_text: str = "",
) -> bool:
    """外部調査サマリーの文章をそのまま丸写し・一方的講釈し、対話相手へのリアクションを欠いているか判定する。"""
    reply = str(reply_text or "").strip()
    summary = str(research_summary or "").strip()
    if not reply or not summary:
        return False

    # 1. ユーザー発言が質問（? 等）である場合は、知識・回答提供が期待されるため除外
    u_text = str(user_text or "").strip()
    if u_text and _RESEARCH_DUMP_QUESTION_PATTERN.search(u_text):
        return False

    # 2. 返答に相手へのリアクション（共感・受容・体験への言及）があるか確認
    if _RESEARCH_DUMP_REACTION_PATTERN.search(reply):
        return False

    # 3. 調査サマリーからの丸写し（20文字以上の連続一致、あるいは複数の文の一致）をチェック
    def _norm(t: str) -> str:
        return re.sub(r"[\s\u3000\t\r\n]+", "", unicodedata.normalize("NFKC", t))

    norm_reply = _norm(reply)
    if not norm_reply:
        return False

    sentences = [s.strip() for s in re.split(r"[。\n\r！？!?]+", summary) if s.strip()]
    has_long_phrase_match = False
    match_count = 0

    for sent in sentences:
        core = _norm(sent)
        if not core:
            continue
        # 日本語の実質文字（漢字・ひらがな・カタカナ）を含むかチェック
        if not re.search(r"[\u3040-\u309F\u30A0-\u30FF\u4E00-\u9FFF]", core):
            continue

        matched_this_sent = False
        if len(core) >= 20:
            for i in range(len(core) - 19):
                sub = core[i : i + 20]
                if sub in norm_reply:
                    has_long_phrase_match = True
                    matched_this_sent = True
                    break
        elif len(core) >= 12:
            if core in norm_reply:
                matched_this_sent = True

        if matched_this_sent:
            match_count += 1

    return bool(has_long_phrase_match or match_count >= 2)


def _build_research_conversation_retry_prompt(base_prompt: str, user_text: str = "") -> str:
    return (
        f"{base_prompt}\n\n"
        "[回答の再生成指示（調査結果の丸写し・一方的講釈の禁止と対話校正）]\n"
        "直前の回答はインターネットで調べた解説文や要約をそのまま一方的に読み上げてしまっており、相手のメッセージ（体験や感想）に対する会話・返信として成立していませんでした。\n"
        "相手の発言内容（飲んだこと、食べたこと、感想など）に対するリアクションや共感から会話を始めてください。\n"
        "調べた知識（リニューアルや新機能など）は相手の話題に関連する要点を1点だけ自然に触れる程度にし、歴史や製法・企業戦略などの過剰な講釈は絶対に省いてください。\n"
        "1〜3文程度の自然なチャットの会話（返信）として文章を校正し直して出力してください。\n"
        "設定されたキャラクターの口調を維持しつつ、セリフ本文のみを出力してください。"
    )


_META_SEARCH_ACTION_RE = re.compile(
    r"(?:調べてみた|検索してみた|確認してみた|探してみた|ググってみた|"
    r"調べてみたんですが|調べてみたんですけど|検索してみたんですが|検索してみたんですけど)",
    re.IGNORECASE,
)

_META_SEARCH_FAILURE_OR_NOISE_RE = re.compile(
    r"(?:定義までは確認でき|意味までは確認でき|詳細までは確認でき|確認できなかった|"
    r"ニュースばかりが並|記事ばかりが並|パーティーとか[^\n。！？!?]{0,20}ばかり|"
    r"特定の作品のネタか|別の固有名詞のことですか|何のことか確認でき|"
    r"どういう意味か確認でき|情報が見つからな|検索しても出てこ)",
    re.IGNORECASE,
)


def _looks_like_meta_search_failure_report(
    reply_text: str,
    user_text: str = "",
) -> bool:
    """非質問の短文発言・リアクションに対して『調べてみたけど定義が確認できなかった』『別ニュースばかり並んだ』等のメタ検索失敗レポートを返しているか判定する。"""
    reply = str(reply_text or "").strip()
    if not reply:
        return False

    u_text = str(user_text or "").strip()
    if u_text and _RESEARCH_DUMP_QUESTION_PATTERN.search(u_text):
        return False
    if u_text and re.search(r"(?:とは|って何|ってなに|について|意味|調べ|検索)", u_text):
        return False

    if _META_SEARCH_FAILURE_OR_NOISE_RE.search(reply):
        return True
    if _META_SEARCH_ACTION_RE.search(reply) and re.search(
        r"(?:分からな|わからな|見つからな|確認できな|追いつかな|出てこな)",
        reply,
    ):
        return True
    return False


def _build_contextual_reaction_retry_prompt(
    base_prompt: str,
    *,
    user_text: str = "",
    context_lines: list[str] | None = None,
    intent_info: dict[str, Any] | None = None,
) -> str:
    payload = dict(intent_info or {})
    raw_delib = payload.get("deliberation_info")
    delib: dict[str, Any] = raw_delib if isinstance(raw_delib, dict) else {}
    topic_origin = str(payload.get("topic_origin") or delib.get("topic_origin") or "").strip()
    avoid = str(payload.get("avoid") or delib.get("avoid") or "").strip()

    ctx_block = ""
    if context_lines:
        recent = [str(line).strip() for line in context_lines[-6:] if str(line).strip()]
        if recent and "【直前の会話文脈】" not in base_prompt:
            ctx_block = "\n【直前の会話文脈】\n" + "\n".join(recent) + "\n"

    origin_hint = f"\n- 直前の話題の背景: {topic_origin}" if topic_origin else ""
    avoid_hint = f"\n- 注意点: {avoid}" if avoid else ""

    return (
        f"{base_prompt}{ctx_block}\n\n"
        "[回答の再生成指示（辞書引き失敗レポート・検索ノイズ言及の禁止と文脈リアクションへの校正）]\n"
        f"直前の回答は、相手の発言（『{user_text}』）を文字通りの未知の専門用語だと勘違いし、"
        "『調べてみたんですけど定義が確認できなかった』『無関係なニュースばかり出てきた』『特定の作品のネタですか？』という不自然な検索結果レポートになってしまっていました。\n"
        "相手は言葉の定義を質問しているのではなく、直前の会話の流れに対して一言でツッコミ・比喩・リアクション（例: 直前の『絵柄泥棒』やLoRA相談の流れを『泥棒会議』と呼ぶ等）をしています。"
        f"{origin_hint}{avoid_hint}\n"
        "検索結果に出てきた無関係な固有名詞（チョッパーや別アニメのニュース等）や『調べてみたけど分からなかった』という報告は【完全に破棄】し、"
        "直前の会話の流れと相手のツッコミ（ネーミング）に対する等身大のリアクション・ツッコミ返しとして、1〜2文（50〜110文字程度）の自然な返信に書き直してください。\n"
        "設定されたキャラクターの口調を維持しつつ、セリフ本文のみを出力してください。"
    )


_CONSULTATION_SELF_PROJECTION_RE = re.compile(
    r"(?:私|わたし|あたし|僕|ぼく|俺|おれ|自分|うち)も[^\n。！？!?]{1,35}?"
    r"(?:困ったこと(?:が)?ある|探してて困った|悩んだこと(?:が)?ある|途方に暮れた|"
    r"分からなくて困った|わからなくて困った|経験(?:が)?あるんですよ|同じこと思った)",
    re.IGNORECASE,
)

_CONSULTATION_SOLUTION_MARKER_RE = re.compile(
    r"(?:クロール|スクレイピング|チェック|確認|探すと|探ったら|残って|放置|ツール|スクリプト|"
    r"ソフト|アプリ|拡張機能|通知|差分|巡回|代替|方法|やり方|設定|使うと|すれば|してみて|"
    r"おすすめ|候補|しか無い|しかない|手もあります|やり方もあります)",
    re.IGNORECASE,
)


def _looks_like_consultation_evasion_or_lecture(
    reply_text: str,
    research_summary: str,
    user_text: str = "",
) -> bool:
    """困りごと・意見募集への返信が『私も困ったことがある』等の自己投影逃げ、または長文解説・検索結果丸写しになっていないか判定する。"""
    reply = str(reply_text or "").strip()
    if not reply:
        return False

    # 1. 自己投影ミラーリング（「私も〜困ったことあるんですよ」等）で、具体的な解決策の提案がない場合
    proj_re = _CONSULTATION_SELF_PROJECTION_RE
    try:
        from lib.config_utils import cfg
        fp = str(cfg("BOT_FIRST_PERSON", "") or cfg("OLLAMA_BOT_DISPLAY_NAME", "") or "").strip()
        if fp:
            escaped_fp = re.escape(fp)
            proj_re = re.compile(
                rf"(?:{escaped_fp}|私|わたし|あたし|僕|ぼく|俺|おれ|自分|うち)も[^\n。！？!?]{{1,35}}?"
                r"(?:困ったこと(?:が)?ある|探してて困った|悩んだこと(?:が)?ある|途方に暮れた|"
                r"分からなくて困った|わからなくて困った|経験(?:が)?あるんですよ|同じこと思った)",
                re.IGNORECASE,
            )
    except Exception:
        pass

    if proj_re.search(reply):
        sentences = [s.strip() for s in re.split(r"[。\n\r！？!?]+", reply) if s.strip()]
        non_sympathy = " ".join(s for s in sentences if not proj_re.search(s))
        if not _CONSULTATION_SOLUTION_MARKER_RE.search(non_sympathy):
            return True

    # 2. 長文解説化（240文字超）または調査サマリーの25文字以上の丸写し
    if len(reply) > 240:
        return True

    summary = str(research_summary or "").strip()
    if summary:
        def _norm(t: str) -> str:
            return re.sub(r"[\s\u3000\t\r\n]+", "", unicodedata.normalize("NFKC", t))

        norm_reply = _norm(reply)
        for sent in [s.strip() for s in re.split(r"[。\n\r！？!?]+", summary) if s.strip()]:
            core = _norm(sent)
            if len(core) >= 25:
                for i in range(len(core) - 24):
                    if core[i : i + 25] in norm_reply:
                        return True

    return False


def _build_consultation_solution_retry_prompt(base_prompt: str, user_text: str = "") -> str:
    return (
        f"{base_prompt}\n\n"
        "[回答の再生成指示（困りごと・意見募集に対する簡潔な解決策の提示）]\n"
        "直前の回答は『自分も困ったことがある』という表面的な共感だけで解決策が抜けていたか、あるいは検索結果の丸写し・長文解説になっていました。\n"
        "相手は困っていて意見や解決につながる方法・代替手段を求めています。\n"
        "外部調査結果から、相手の困りごとの解決に繋がる具体的な方法・代替案・コツ（例: 昔のフィードが残っていないか探す、定時クロールで更新チェックする等）を1〜2点だけ選び、"
        "検索結果のコピペや長文解説にはせず、キャラクターの自然な口調で1〜3文（60〜160文字程度）で簡潔に教えてあげてください。\n"
        "セリフ本文のみを出力してください。"
    )

