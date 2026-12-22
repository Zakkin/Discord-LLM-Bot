"""ハーネス 1-1. プロンプトマネージャー (フェーズ1) - リトライ用プロンプト生成

リトライ時のプロンプト生成および思考抑止サフィックス付与を担当するモジュール。
50KB Rule遵守のため責務分離された独立モジュール。
"""
from __future__ import annotations

from dataclasses import dataclass
import logging
import re
from typing import Sequence

from .budget import is_assistant_echo_memory_line, is_chat_log_or_system_line

log = logging.getLogger("harness.agent.prompt_manager.retry_prompts")

CHAT_REPLY_OUTPUT_SUFFIX = (
    "思考プロセスや思考タグ（think）、前置き、解説は出力せず、"
    "あなたのキャラクター（Assistant）としての自然な日本語の返答本文だけを1〜2文で直接出力してください。"
)

RETRY_TEMPERATURE_STEP: float = 0.25
RETRY_TEMPERATURE_MAX: float = 0.9

# ガード理由識別子 -> リトライ指示用の人間可読な短文対応表（§231）
RETRY_GUARD_REASON_DESCRIPTIONS: dict[str, str] = {
    # ふたば・共通オウム返し／盗用／キメラ系
    "sibling_reply_plagiarism": "他のレスと表現・内容が重なっている",
    "sibling_entity_chimera": "複数の別レスの話題や固有名詞を混ぜている",
    "target_reply": "対象レスの文面をなぞっている",
    "quoted_own_post": "自分の過去レスを繰り返している",
    "hook_echo_abstract_poem": "冒頭で相手の言葉を反復した抽象的な感想になっている",
    "self_projection_sympathy_mirror": "自分の経験語りにすり替えて終わっている",
    "meta_search_failure_report": "検索結果や調査失敗の報告になっている",
    "meta_commentary_report": "周囲のレスを他人事として実況している",
    "meta_alienation_escape": "話についていけない等の疎外感アピールになっている",
    # ふたば・グラウンディング／反応否認系
    "borrowed_premise": "対象レスに書かれていない前提を借りている",
    "collapsed_term": "スレッド内の用語が途中で崩れている",
    "unconditional_reassurance": "根拠なく無条件に安全と断定している",
    "ungrounded_person_name": "文脈に存在しない人名・固有名詞を含んでいる",
    "ungrounded_image_claim": "画像キャプションに無い内容を断定している",
    "reaction_denial": "短文の感想に対して理解否認や説明要求になっている",
    # Discord・共通返信ガード系
    "parrot": "相手の発言のオウム返しになっている",
    "similar_reply": "直前の自分の発言と似すぎている",
    "repeated_sentence": "直近の発言と同じ文を繰り返している",
    "character_deviation": "キャラクターの口調や態度から逸脱している",
    "role_flip": "依頼や呼びかけの主客が反転している",
    "time_contradiction": "現在時刻と矛盾する時間帯描写になっている",
    "abnormal_rejection": "相手のボケに対して過剰な拒絶や非難になっている",
    "self_contradiction": "直前の自分の発言と矛盾している",
    "victim_blame": "他者同士の会話に対して被害者的な反応になっている",
    "misdirected_confusion": "他者宛ての発言を自分宛てと誤認して困惑している",
    "unknown_word_incomprehension": "文脈の言葉を聞き返して会話が止まっている",
    "output_format_leak": "思考や制御文が本文に混ざっている",
    "self_projection_risk": "裏付けのない自己体験として語っている",
    # ペルソナ口調検査（find_persona_tone_loss）
    "first_person_mismatch": "キャラクターの一人称が崩れている",
    "plain_endings_without_persona_marker": "キャラクター口調が失われ常体になっている",
    "dearu_tone": "キャラクター口調が失われ「である」調になっている",
    "bare_explainer_tone": "無個性な説明口調になっている",
    "all_plain_sentences": "文末がすべて常体になっている",
    "strong_plain_despite_marker": "強い常体文末が混ざっている",
    "no_persona_sentence_endings": "キャラクター口調の文末が含まれていない",
    "persona_dilution": "大半の文でキャラクター口調が薄れている",
}


def append_chat_reply_output_suffix(prompt: str) -> str:
    """プロンプト末尾に思考抑止指示を確実に付与する。"""
    normalized = str(prompt or "").strip()
    if not normalized:
        return CHAT_REPLY_OUTPUT_SUFFIX
    if CHAT_REPLY_OUTPUT_SUFFIX in normalized:
        return normalized
    return f"{normalized}\n\n{CHAT_REPLY_OUTPUT_SUFFIX}"


def _clean_memory_section_for_retry(prompt: str, last_ai_text: str = "") -> str:
    """リトライ時に推論モデルがコピペするのを防ぐため、記憶セクション内の会話ログ行や直前発言引き写し行を除去する。"""
    pattern = re.compile(
        r"(\n*この相手の過去の記憶や参考情報:[\s\S]*?)(?=\n\n(?:【|対象メッセージ|以下のメッセージ|会話履歴|直前のAI発言|\Z)|\Z)"
    )
    match = pattern.search(prompt)
    if not match:
        return prompt

    section_full = match.group(1)
    lines = section_full.splitlines()
    cleaned_lines: list[str] = []
    has_valid_memory_items = False

    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        # セクションヘッダーおよび注意文は保持
        if stripped.startswith("この相手の過去の記憶や参考情報:") or stripped.startswith("※"):
            cleaned_lines.append(line)
            continue

        item_text = stripped[1:].strip() if stripped.startswith("-") else stripped
        # 1. 会話ログ形式（Assistant:, System:, User:, Bot: 等）の除外
        if is_chat_log_or_system_line(item_text):
            continue

        # 2. 直前AI発言との一致または類似行の除外
        if is_assistant_echo_memory_line(item_text, last_assistant_text=last_ai_text):
            continue

        cleaned_lines.append(line)
        if stripped.startswith("-"):
            has_valid_memory_items = True

    # 有効な記憶行が1つも残らなかった場合、セクション全体を除去
    if not has_valid_memory_items:
        prefix = prompt[:match.start()].rstrip()
        suffix = prompt[match.end():].lstrip()
        if prefix and suffix:
            return f"{prefix}\n\n{suffix}"
        return prefix or suffix

    new_section = "\n".join(cleaned_lines)
    return prompt[:match.start()] + "\n\n" + new_section.strip() + prompt[match.end():]


def _slim_base_prompt_for_retry(base_prompt: str) -> str:
    """リトライ時に推論モデルの思考迷走・トークン浪費を防ぐため、内省メモ・関係性パラメータ・会話習慣・重複ルールを除去して徹底スリム化する。"""
    normalized_base = (base_prompt or "").strip()
    if not normalized_base:
        return ""

    def _slim_deliberation_memo(match: re.Match[str]) -> str:
        block = match.group(0)
        lines = block.splitlines()
        kept_lines: list[str] = []
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("[返答前の内省メモ]") or stripped.startswith("[/返答前の内省メモ]"):
                kept_lines.append(stripped)
            elif any(
                stripped.startswith(prefix)
                for prefix in (
                    "- 返答方針",
                    "- 避けること",
                    "- 返答方針:",
                    "- 避けること:",
                    "- 返答方針：",
                    "- 避けること：",
                    "- 相手の意図:",
                    "- 相手の意図：",
                    "- 返答の方針:",
                    "- 返答の方針：",
                    "- 話題の起点・背景:",
                    "- 話題の起点・背景：",
                    "直前のAI発言:",
                    "※あなた自身の直前の発言:",
                )
            ):
                kept_lines.append(line)
        if len(kept_lines) > 2:
            return "\n\n" + "\n".join(kept_lines)
        return ""

    def _slim_reply_relation_section(match: re.Match[str]) -> str:
        block = match.group(0)
        lines = block.splitlines()
        kept_lines: list[str] = []
        for line in lines:
            stripped = line.strip()
            if stripped.startswith(("直前のAI発言:", "※あなた自身の直前の発言:", "・『Assistant』:", "・Assistant:")):
                kept_lines.append(line)
        if kept_lines:
            return "\n\n" + "\n".join(kept_lines)
        return ""

    normalized_base = re.sub(r"\n*\[返答前の内省メモ\][\s\S]*?\[/返答前の内省メモ\]", _slim_deliberation_memo, normalized_base).strip()
    normalized_base = re.sub(r"\n*\[熟考メモ\][\s\S]*?\[/熟考メモ\]", "", normalized_base).strip()
    stop_pat = r"(?=\n\n(?:【|\[|対象メッセージ|以下のメッセージ|会話履歴|\Z)|\Z)"
    normalized_base = re.sub(r"\n*\[今回の返答スタイル\][\s\S]*?" + stop_pat, "", normalized_base).strip()
    normalized_base = re.sub(r"\n*\[現在の感情状態と相手との関係性\][\s\S]*?" + stop_pat, "", normalized_base).strip()
    normalized_base = re.sub(r"\n*【この相手との関係性】[\s\S]*?(?=\n\n|\Z)", "", normalized_base).strip()
    normalized_base = re.sub(r"\n*【現在のあなたの内的状態】[\s\S]*?(?=\n\n|\Z)", "", normalized_base).strip()
    normalized_base = re.sub(r"\n*【今回の返答方針】[\s\S]*?(?=\n\n|\Z)", "", normalized_base).strip()
    normalized_base = re.sub(r"\n*【あなた自身の価値観・信念・会話文化】[\s\S]*?(?=\n\n|\Z)", "", normalized_base).strip()
    normalized_base = re.sub(r"\n*相手ごとの会話習慣プロファイル:[\s\S]*?(?=\n\n|\Z)", "", normalized_base).strip()
    normalized_base = re.sub(r"\n*追加ルール:[\s\S]*?" + stop_pat, "", normalized_base).strip()
    normalized_base = re.sub(r"\n*【過去の話題の引き継ぎ禁止】[\s\S]*?" + stop_pat, "", normalized_base).strip()
    normalized_base = re.sub(r"\n*【不確実性の表現】[\s\S]*?" + stop_pat, "", normalized_base).strip()
    normalized_base = re.sub(r"\n*【会話中で言及されたサーバーメンバー】[\s\S]*?" + stop_pat, "", normalized_base).strip()
    normalized_base = re.sub(r"\n*【返信・会話関係[^】]*】[\s\S]*?" + stop_pat, _slim_reply_relation_section, normalized_base).strip()
    normalized_base = re.sub(r"\n*【複数人会話の文脈指示】[\s\S]*?" + stop_pat, "", normalized_base).strip()
    # 【会話の状況（ユーザー同士のやり取り）】および【会話の状況（チャンネル全体の雑談への参加）】はブロック全体を消去せず、メタ注意文のみを除去する
    normalized_base = re.sub(r"\n*※注意:[^\n]+メタ説明や客観解説は絶対に口に出さないでください[^\n]*", "", normalized_base).strip()
    normalized_base = re.sub(r"\n*※指示:[^\n]+チャンネルの雑談に参加する外野[^\n]*", "", normalized_base).strip()
    normalized_base = re.sub(r"\n*※禁止:[^\n]*(?:被害妄想|困惑の態度|メタ説明も禁止)[^\n]*", "", normalized_base).strip()
    normalized_base = re.sub(r"\n*※自分に向けられた発言ではないため[^\n]*(?:困惑|被害的)[^\n]*", "", normalized_base).strip()
    normalized_base = re.sub(r"\n*※相手の発言に対して『急に何言ってるの』[^\n]*", "", normalized_base).strip()
    normalized_base = re.sub(r"\n*【禁止事項: [^】]+】[\s\S]*?" + stop_pat, "", normalized_base).strip()
    normalized_base = re.sub(r"\n*【冗談・ボケへの対応】[\s\S]*?" + stop_pat, "", normalized_base).strip()
    normalized_base = re.sub(r"\n*【ユーザーのリクエスト・セリフ指定[^】]*】[\s\S]*?" + stop_pat, "", normalized_base).strip()
    normalized_base = re.sub(r"\n*最新のユーザー発言はAIに対するセリフ指定や言葉遊び・行動のリクエストです。[\s\S]*?(?=\n\n|主語はAI側に置いたまま、自然に答えてください。)", "", normalized_base).strip()
    normalized_base = re.sub(r"\n*最新のユーザー発言はAIへの依頼または要求である可能性があります。[\s\S]*?(?=\n\n|主語はAI側に置いたまま、自然に答えてください。)", "", normalized_base).strip()
    normalized_base = re.sub(r"\n*主語はAI側に置いたまま、自然に答えてください。\n*", "", normalized_base).strip()
    normalized_base = re.sub(r"\n*【返答の長さとテンポ】[\s\S]*?" + stop_pat, "", normalized_base).strip()
    normalized_base = re.sub(r"\n*【時間帯の整合性】[\s\S]*?" + stop_pat, "", normalized_base).strip()
    # 直前のAI発言テキストの抽出（記憶セクション内の類似・引き写し照合用）
    last_ai_match = re.search(r"直前のAI発言:\s*([^\n]+(?:\n[^\n]+)*?)(?=\n\n|\Z)", normalized_base)
    last_ai_text = last_ai_match.group(1).strip() if last_ai_match else ""

    # この相手の過去の記憶や参考情報: ブロック内に紛れ込んだ Assistant: 行や直前発言の引き写し行を確実に除去（多重防御）
    normalized_base = _clean_memory_section_for_retry(normalized_base, last_ai_text=last_ai_text)

    # 直前のAI発言へのメタ注意を除去（「直前のAI発言:」本文自体はリトライ時の文脈把握のため保持）
    normalized_base = re.sub(r"\n*※直前のAI発言は質問を含んでいます[\s\S]*?" + stop_pat, "", normalized_base).strip()
    if CHAT_REPLY_OUTPUT_SUFFIX in normalized_base:
        normalized_base = normalized_base.replace(f"\n\n{CHAT_REPLY_OUTPUT_SUFFIX}", "").replace(CHAT_REPLY_OUTPUT_SUFFIX, "").strip()
    # 多重防御: normalized_base から対象メッセージが脱落していた場合、元の base_prompt から復元する
    if "対象メッセージ" not in normalized_base:
        target_match = re.search(r"【対象メッセージ】[\s\S]*?(?=\n\n|\Z)", base_prompt)
        if target_match:
            normalized_base = f"{normalized_base}\n\n{target_match.group(0).strip()}".strip()
        else:
            target_match2 = re.search(r"対象メッセージ:[^\n]+", base_prompt)
            if target_match2:
                normalized_base = f"{normalized_base}\n\n{target_match2.group(0).strip()}".strip()
    log.debug("[prompt-manager] _slim_base_prompt_for_retry: len %d -> %d", len(base_prompt or ""), len(normalized_base))
    return normalized_base


def build_similar_retry_prompt(
    base_prompt: str,
    rejected_reply: str = "",
    last_assistant_text: str = "",
) -> str:
    """直前発言類似・重複検知時のリトライプロンプトを生成する。"""
    log.info("[prompt-manager] build_similar_retry_prompt generated")
    normalized_base = _slim_base_prompt_for_retry(base_prompt)

    clean_rejected = (rejected_reply or "").strip()
    clean_last_ai = (last_assistant_text or "").strip()

    forbidden_parts: list[str] = []
    if clean_rejected:
        forbidden_parts.append(f"直前の出力文『{clean_rejected}』")
    if clean_last_ai:
        forbidden_parts.append(f"直前のAI発言『{clean_last_ai}』")

    if forbidden_parts:
        forbidden_desc = "および".join(forbidden_parts)
        rule_body = (
            "【厳禁事項: 直前発言・重複表現の完全禁止】\n"
            f"{forbidden_desc}と同じセリフ、同じ単語の組み合わせ、同じオチは絶対に使わないでください。\n"
            "これらの表現は完全に破棄し、全く別の切り口（相手のボケに対するツッコミ、驚き、呆れ、怯えなど）と新しい言葉遣いで1〜2文の返答をゼロから生成してください。"
        )
    else:
        rule_body = (
            "【厳禁事項: 直前発言・重複表現の完全禁止】\n"
            "直前に出力した返答と同じ文面、同じオチ、同じ言い回しを繰り返すことは厳禁です。\n"
            "以前の発言や定型句を引き写さず、最新のユーザー発言（対象メッセージ）に対して新しい視点や感想、自然なリアクションで返答してください。\n"
            "短くてもよいので、最新の相手の言葉に対するあなた自身の直接的なコメントを1〜2文で書いてください。"
        )

    prompt = (
        normalized_base
        + "\n\n再生成ルール:\n"
        + rule_body
    )
    return append_chat_reply_output_suffix(prompt)


def build_role_flip_retry_prompt(base_prompt: str) -> str:
    """主客反転・相手への命令返答検知時のリトライプロンプトを生成する。"""
    log.info("[prompt-manager] build_role_flip_retry_prompt generated")
    normalized_base = _slim_base_prompt_for_retry(base_prompt)
    prompt = (
        normalized_base
        + "\n\n重要修正:\n"
        + "今回の最新発言は、ユーザーがAIに向けた依頼または要求です。\n"
        + "AI自身がやるか断るかの返答に修正してください。\n"
        + "『お前がやれ』『お前が踊れ』のように、ユーザーへ主語を反転させてはいけません。"
    )
    return append_chat_reply_output_suffix(prompt)


def build_time_contradiction_retry_prompt(base_prompt: str) -> str:
    """時間帯矛盾（夜に朝挨拶など）検知時のリトライプロンプトを生成する。"""
    log.info("[prompt-manager] build_time_contradiction_retry_prompt generated")
    normalized_base = _slim_base_prompt_for_retry(base_prompt)
    prompt = (
        normalized_base
        + "\n\n重要修正:\n"
        + "直前の出力は、現在のサーバ時刻（夜/昼など）と矛盾する時間帯の状況描写や挨拶（例: 夜なのに『朝から』『おはよう』等）が含まれていたため却下されました。\n"
        + "現在時刻と矛盾する時間帯を勝手に捏造せず、現在の時刻・時間帯（システムプロンプト記載）に完全に合わせたセリフを出力してください。"
    )
    return append_chat_reply_output_suffix(prompt)


def build_parrot_retry_instruction(original_user_text: str = "") -> str:
    """オウム返し検知時のリトライ指示文（追加ルール）を生成する。"""
    return (
        "直前の返答はオウム返し寄りでした。内容は保ちつつ、ゼロから表現を言い直してください。\n"
        + "【禁止事項: オウム返し】\n"
        + "ユーザーの発言したフレーズを文頭でそのまま丸写し・復唱（オウム返し）することはやめてください。\n"
        + "ただし、相手の文全体の丸写しや単なる復唱は避けつつ、返信元と相手の発言にある前提のズレ（『〜と言っているのに〜にすり替わっている』等）や主張のツッコミどころには具体的な言葉を使って踏み込み、自分の視点でツッコミを返してください。\n"
        + "相手の言葉を文頭で反復せず、直前の会話や実態を踏まえた具体的な別視点・ツッコミから直接切り出してください。\n"
        + "※話題の対象となっている名詞（固有名詞、食べ物、作品名など）まで無理に別の言葉に言い換える必要はありません。\n"
        + "『急にそんな話振らないでください』『想像しきれない』といった被害者ムーブや中身のない定型文への逃避は【絶対禁止】です。\n"
        + "また、相手の文中の行動や単語を拾って『私も毎回〜派なんですよ』『自分も〜するタイプです』のように主語を自分にすり替えて同調するだけの自己投影ミラーリングもオウム返しの一種として【絶対禁止】です。\n"
        + "自分の習慣語りにすり替えず、相手がなぜその行動をとっているのか（背景・心理・状況のおかしみやギャップ）に対して直接ツッコミやリアクションを返してください。\n"
        + "また、相手の諦めや結論を言い換えて『その通りですよ』と同調するだけの会話デッドエンドも禁止です。逆接（けど・でも）や別の視点を交えて会話を展開してください。\n"
        + "会話履歴にいる他のユーザーが既に言った回答・ツッコミ・フレーズを語尾だけ変えて繰り返したり、複数人の発言を繋ぎ合わせる（パッチワーク合体）のも絶対禁止です。\n"
        + "直前のAI発言を繰り返すのも禁止です。"
    )


def build_parrot_retry_prompt(base_prompt: str, original_user_text: str) -> str:
    """オウム返し検知時のリトライプロンプトを生成する。"""
    log.info("[prompt-manager] build_parrot_retry_prompt generated")
    normalized_base = _slim_base_prompt_for_retry(base_prompt)
    if not normalized_base:
        normalized_base = f"対象メッセージ: {original_user_text}"

    instruction = build_parrot_retry_instruction(original_user_text)
    prompt = (
        normalized_base
        + "\n\n追加ルール:\n"
        + instruction
    )
    return append_chat_reply_output_suffix(prompt)


def build_output_only_retry_prompt(base_prompt: str) -> str:
    """思考漏れ・制御行漏れ検知時のリトライプロンプトを生成する。"""
    log.info("[prompt-manager] build_output_only_retry_prompt generated")
    normalized_base = _slim_base_prompt_for_retry(base_prompt)
    normalized_base = re.sub(r"\n*\[返答前の内省メモ\][\s\S]*?\[/返答前の内省メモ\]", "", normalized_base).strip()
    prompt = (
        normalized_base
        + "\n\n最重要:\n"
        + "ここから先は、返答本文だけを1〜2文で出力してください。"
        + "返答は必ず自然な日本語で書いてください。中国語（簡体字や『劲儿』『这』『吗』等の中国語語彙）を混ぜたり、英語の説明文に切り替えてはいけません（文中の自然な英単語・略称は可）。"
        + "指示文、説明、見出し、会話ログ、対象メッセージ、追加ルール、箇条書き、引用、注記は一切出力してはいけません。"
        + "出力の先頭を『以下は』『対象メッセージ』『追加ルール』『会話履歴』『直前のAI発言』で始めてはいけません。"
        + "自分の返答本文だけを書いて、その時点で終了してください。"
    )
    return append_chat_reply_output_suffix(prompt)


def build_character_deviation_retry_prompt(base_prompt: str) -> str:
    """キャラクターの口調崩壊・暴言が検知された際のリトライプロンプトを生成する。"""
    from lib.config_utils import cfg
    log.info("[prompt-manager] build_character_deviation_retry_prompt generated")
    instruction = str(cfg("OLLAMA_CHARACTER_DEVIATION_RETRY_INSTRUCTION", "") or "").strip()
    if not instruction:
        instruction = (
            "直前の出力は、キャラクター設定から逸脱した表現や攻撃的な語尾が含まれていたため却下されました。\n"
            "【厳守事項】\n"
            "1. 相手を直接罵倒したり過激な暴言を使ってはいけません。\n"
            "2. あなたの設定された名前・一人称・口調を厳格に維持してください。\n"
            "3. キャラクター設定に応じた適切な態度と語尾で自然に返答してください。"
        )
    normalized_base = _slim_base_prompt_for_retry(base_prompt)
    prompt = (
        normalized_base
        + "\n\n最重要修正（キャラクター口調・人格の厳守）:\n"
        + instruction
    )
    return append_chat_reply_output_suffix(prompt)


def build_final_reply_extractor_prompt(raw_text: str) -> str:
    """LLM出力からセリフ本文を最終抽出するプロンプトを生成する。"""
    log.info("[prompt-manager] build_final_reply_extractor_prompt generated: len=%d", len(raw_text or ""))
    return (
        "次の生成文から、Discordに実際に送るべき返答本文だけを取り出してください。\n"
        "生成文そのものを評価したり説明したりしてはいけません。\n"
        "制御文、思考、注釈、見出し、会話ログ、話者ラベル、複数ターンの続きは除去してください。\n"
        "返答候補が複数ある場合は、ユーザーへの最初の自然な1回分だけ残してください。\n"
        "返答本文が見つからない場合は空文字にしてください。\n\n"
        f"生成文:\n{raw_text}"
    )


def build_abnormal_rejection_retry_prompt(base_prompt: str) -> str:
    """荒唐無稽なボケに対する非常識扱い・ヒステリックな対話拒絶が検知された際のリトライプロンプトを生成する。"""
    log.info("[prompt-manager] build_abnormal_rejection_retry_prompt generated")
    normalized_base = _slim_base_prompt_for_retry(base_prompt)
    prompt = (
        normalized_base
        + "\n\n最重要修正（ボケへの非常識扱い・対話拒絶の厳禁）:\n"
        + "直前の出力は、相手のボケ（空中で食べる等）に対して相手を『非常識』と見下して非難したり、『言わないでください、怖いですから』とヒステリックに対話を拒絶・逃走していたため却下されました。\n"
        + "【厳守事項】\n"
        + "1. 相手を『非常識』扱いして攻撃・非難したり、ヒステリックに対話を拒絶・逃走してはいけません。\n"
        + "2. 相手の突拍子もないボケには、常識的な観点から等身大でツッコミ（例: 『落としちゃいますよ！』『危ないですから座って食べてください！』等）を入れてください。\n"
        + "3. あなたの設定されたキャラクターの自然な一人称と口調で、1〜2文でツッコミを返してください。"
    )
    return append_chat_reply_output_suffix(prompt)


def build_self_contradiction_retry_prompt(base_prompt: str, last_assistant_text: str = "") -> str:
    """自己矛盾・前言撤回検知時のリトライプロンプトを生成する。"""
    log.info("[prompt-manager] build_self_contradiction_retry_prompt generated")
    normalized_base = _slim_base_prompt_for_retry(base_prompt)
    stance_note = ""
    if last_assistant_text:
        stance_note = f"『{last_assistant_text.strip()}』"
    else:
        stance_note = "『過去の自分の発言』"
    prompt = (
        normalized_base
        + "\n\n最重要修正（一貫したスタンスの維持・自己矛盾の厳禁）:\n"
        + "直前の出力は、直前の自分自身の立場や発言と矛盾する前言撤回（直前で『好き』『食べた』『知っている』と言っていたのに『食べてみたい』『美味しいの？』『嫌いですよ』と未体験・不知・嫌悪を装うなど）が含まれていたため却下されました。\n"
        + f"直前の自分の立場{stance_note}と矛盾せず、一貫したスタンスで答えてください。\n"
        + "未体験や不知を装わず、嫌悪や否定への前言撤回も避け、共感や体験を踏まえた自然な返答を1〜2文で直接出力してください。"
    )
    return append_chat_reply_output_suffix(prompt)


def build_unsolicited_victim_blame_retry_prompt(base_prompt: str) -> str:
    """非AI宛て会話での他責・被害者ムーブ検知時のリトライプロンプトを生成する。"""
    log.info("[prompt-manager] build_unsolicited_victim_blame_retry_prompt generated")
    normalized_base = _slim_base_prompt_for_retry(base_prompt)
    prompt = (
        normalized_base
        + "\n\n重要修正（他責・拒絶の禁止）:\n"
        + "相手はあなたに話を振ったのではなく人間同士で会話しています。\n"
        + "『急にそんな話振らないで』と他人のせいにしたり『物騒な話』と定型文で拒絶することは絶対にやめてください。\n"
        + "返信元の発言（前提条件）と最新の発言（主張）の間の論理のズレや前提のすり替わりに対して、外野から具体的にツッコミを入れてください。"
    )
    return append_chat_reply_output_suffix(prompt)


def build_misdirected_confusion_retry_prompt(base_prompt: str) -> str:
    """他ユーザー宛て返信への誤困惑・無知表明検知時のリトライプロンプトを生成する。"""
    log.info("[prompt-manager] build_misdirected_confusion_retry_prompt generated")
    normalized_base = _slim_base_prompt_for_retry(base_prompt)
    prompt = (
        normalized_base
        + "\n\n重要修正（他者宛て発言への誤困惑の禁止）:\n"
        + "※この発言はあなた宛てではありません。意味が取れない部分は断定せず、二人のやり取りに外野として軽く相槌・ツッコミを返してください。"
    )
    return append_chat_reply_output_suffix(prompt)


def build_anti_name_hallucination_retry_prompt(
    base_prompt: str,
    names: Sequence[str],
) -> str:
    """未グラウンディング人名が検出された際のリトライ追記プロンプトを構築する。"""
    joined = "』『".join(names)
    note = (
        f"\n\n※直前の返信候補には、文脈に存在しない人物名『{joined}』が含まれていました。"
        "その名前は文脈に無く、実在が確認できません。文脈内に出てきた名前だけを使うか、"
        "名前を出さずに内容（描写）だけで反応してください。「〜の二番煎じ」のような言い回しで新しい人名を作らないでください。"
    )
    return f"{base_prompt}{note}"


def _normalize_retry_items(raw: Sequence[int | str] | int | str | None) -> tuple[str, ...]:
    """フレーズ・レス番号列を空文字除去かつ順序保持で重複排除した文字列タプルへ正規化する。"""
    if raw is None:
        return ()
    items: list[int | str]
    if isinstance(raw, (str, int)):
        items = [raw]
    else:
        items = list(raw)
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in items:
        text = str(item).strip()
        if text and text not in seen:
            seen.add(text)
            cleaned.append(text)
    return tuple(cleaned)


@dataclass(frozen=True)
class RetryContext:
    """リトライ時の失敗実物と条件変更に必要な文脈（§231）。

    呼び出し側（§236 Discord / §237 ふたば）は棄却された候補文・理由識別子・
    一致したフレーズ・一致した相手レス番号（・必要なら対象レス番号）を本構造体へ詰めて
    `build_retry_instruction` または `build_retry_prompt` へ渡す。
    新契約では対象レスの全文をリトライ指示末尾に置かず、番号のみで参照する。
    """

    attempt: int = 1
    rejected_candidate: str = ""
    guard_reason: str = ""
    matched_phrases: Sequence[str] = ()
    matched_post_numbers: Sequence[int | str] = ()
    target_post_number: int | str | None = None

    def __post_init__(self) -> None:
        try:
            attempt_val = int(self.attempt)
        except (TypeError, ValueError):
            attempt_val = 1
        object.__setattr__(self, "attempt", max(attempt_val, 1))
        object.__setattr__(self, "rejected_candidate", str(self.rejected_candidate or "").strip())
        object.__setattr__(self, "guard_reason", str(self.guard_reason or "").strip())
        object.__setattr__(self, "matched_phrases", _normalize_retry_items(self.matched_phrases))
        object.__setattr__(self, "matched_post_numbers", _normalize_retry_items(self.matched_post_numbers))
        raw_target = "" if self.target_post_number is None else str(self.target_post_number).strip()
        object.__setattr__(self, "target_post_number", raw_target or None)


def describe_retry_guard_reason(guard_reason: str) -> str:
    """ガード理由識別子をリトライ指示向けの短い人間可読文へ変換する。"""
    code = str(guard_reason or "").strip()
    if not code:
        return "そのまま使えない表現が含まれている"
    return RETRY_GUARD_REASON_DESCRIPTIONS.get(code, f"条件「{code}」に引っかかっている")


def _format_post_number_ref(post_no: str) -> str:
    text = str(post_no or "").strip()
    if not text:
        return ""
    if text.isdigit():
        return f"No.{text}"
    return text


def retry_temperature(base: float, attempt: int) -> float:
    """リトライ回数に応じた生成 temperature を返す段階表ヘルパー（§231）。

    呼び出し側契約（§236 Discord / §237 ふたば）:
    - 呼び出し側は通常生成の基準 temperature を `base` に、1 始まりのリトライ回数を
      `attempt` に渡して本関数で算出した値を LLM 呼び出しの `temperature` に使用する。
    - `base`（負値は 0.0 にクランプ）を起点に、`attempt` ごとに +0.25 ずつ単調増加し、
      上限 0.9（`RETRY_TEMPERATURE_MAX`）で頭打ちにする。
    - `attempt <= 0` は初回生成扱いとして `min(max(base, 0.0), 0.9)` を返す。
    """
    safe_base = max(0.0, float(base))
    steps = max(int(attempt), 0)
    value = min(safe_base + RETRY_TEMPERATURE_STEP * steps, RETRY_TEMPERATURE_MAX)
    return round(value, 4)


def build_retry_instruction(ctx: RetryContext) -> str:
    """失敗の実物（候補文・一致フレーズ）と条件変更のみを伝える短いリトライ指示文を返す（§231）。

    禁止事項の列挙は追加せず（本体プロンプト側の既存ルールを前提とする）、
    対象レスの全文も末尾へ配置しない（番号参照のみ）。
    """
    reason_text = describe_retry_guard_reason(ctx.guard_reason)
    lines: list[str] = [
        f"再生成（{ctx.attempt}回目）: 前回の候補は使えません（理由: {reason_text}）。",
    ]
    if ctx.target_post_number:
        lines.append(f"対象レス番号: {_format_post_number_ref(str(ctx.target_post_number))}")
    if ctx.matched_post_numbers:
        refs = ", ".join(_format_post_number_ref(str(no)) for no in ctx.matched_post_numbers)
        lines.append(f"一致した他レス番号: {refs}")
    if ctx.rejected_candidate:
        lines.append(f"使えない前回候補: 「{ctx.rejected_candidate}」")
    if ctx.matched_phrases:
        phrases = " / ".join(f"「{phrase}」" for phrase in ctx.matched_phrases)
        lines.append(f"避けるフレーズ: {phrases}")
    if ctx.attempt >= 2:
        lines.append(
            "条件変更: 前回の候補とは別の切り口で新しく書いてください。"
            "別の対象レスを選ぶか、引用なしで書くことも選べます。"
        )
    else:
        lines.append("条件変更: 前回の候補とは別の切り口で新しく書いてください。")
    return "\n".join(lines)


def build_retry_prompt(
    base_prompt: str,
    ctx: RetryContext,
    *,
    slim_base: bool = False,
    append_output_suffix: bool = False,
) -> str:
    """本体プロンプトに新契約の短いリトライ指示（`build_retry_instruction`）を結合して返す（§231）。"""
    log.info(
        "[prompt-manager] build_retry_prompt generated: attempt=%d reason=%s",
        ctx.attempt,
        ctx.guard_reason or "unknown",
    )
    base = _slim_base_prompt_for_retry(base_prompt) if slim_base else str(base_prompt or "").strip()
    instruction = build_retry_instruction(ctx)
    prompt = f"{base}\n\n{instruction}" if base else instruction
    if append_output_suffix:
        return append_chat_reply_output_suffix(prompt)
    return prompt





