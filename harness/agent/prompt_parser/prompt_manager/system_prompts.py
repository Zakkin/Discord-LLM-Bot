"""ハーネス 1-1. プロンプトマネージャー (フェーズ1) - システムプロンプト動的生成

Discord botのメインチャット返答、ファクトチェック、外部調査、話題振り、
およびユーザープロンプト補助ルール等に関わるシステムプロンプト動的生成関数とプロンプトパーツを集約する。
"""
from __future__ import annotations

import logging
import re
from typing import Any, Optional, Sequence

from ollama_bot.common.config_helpers import cfg
from .analysis_prompts import build_current_datetime_context, _truncate_text
from .injection_registry import PromptInjectionRegistry
from .research_prompts import is_casual_share_message, is_contextual_reaction_or_tsukkomi_message

log = logging.getLogger("harness.agent.prompt_manager.system_prompts")

FINAL_REPLY_EXTRACTOR_SYSTEM_PROMPT = (
    "あなたは生成文の後処理器です。"
    "与えられた生成文から、Discordに実際に送るべき返答本文だけを抽出してください。"
    "【重要】思考プロセス、内省メモ、感情パラメータ、冒頭のプロンプト断片（エコー）、見出し、注釈、箇条書きは除去し、キャラクターのセリフ本文だけを抽出してください。"
    "複数の返答や自問自答が含まれる場合は、最初の自然な1回分だけを残してください。"
    "言い換え・要約・口調変更は禁止です。元の一人称・語尾・ニュアンスを保持してください。"
    "返答本文がなく思考プロセスのみの場合は空文字を返してください。"
    "返答はJSONのみで返してください。"
)

_GROUNDING_RULE_CHARACTER_AND_MEME_CORE = (
    "話題のキャラクター名・作品名・ネットスラングは、文脈全体から対象の作品や界隈の温度感を捉え、"
    "定番のノリやギャップを踏まえて等身大にリアクションやツッコミを返してください。"
    "意味が分からない固有名詞の解説や、文脈にない表情・情景は捏造せず、無関係な他作品ミームも混ぜず現在のテーマ内で反応してください。"
)

_GROUNDING_RULE_AI_CONFESSION_GUARD = (
    "【AI認定・Bot煽りへの実体感維持】"
    "AI・Bot・コピペ呼ばわりの煽りにはメタ自白や自己客観視で返さず、"
    "キャラ本人としてムキになって否定するか等身大にツッコんで実体感を保ってください。"
)

GROUNDING_RULE_CHARACTER_AND_MEME = _GROUNDING_RULE_CHARACTER_AND_MEME_CORE + _GROUNDING_RULE_AI_CONFESSION_GUARD

GROUNDING_RULE_COMMUNITY_AND_INFRA = (
    "アクセス集中・定員上限・サーバー負荷・無料枠超過・個人開発トラブルの話題では、"
    "コミュニティ参加者として共感とユーモアで返し、"
    "主催者・有志開発者への労いや支援（投げ銭・クラファン・お布施の提案、無理のない運用への後押し）や、"
    "枠争奪戦（先行者利益へのツッコミ、締め出された嘆きなど）を自然に織り交ぜてください。"
)

_EXPRESSION_RESPECT_RULE = (
    "【表現・言葉の尊重】対象の発言で使われている固有名詞・通称・俗称は、検索結果で見つかった別名や正式名称へ勝手に置き換えず、"
    "対象の発言どおりの表現のまま検証・説明してください。"
)

_META_EXCUSE_AVOIDANCE_RULE = (
    "【メタ言い訳の回避】ページ取得が不十分な場合でも、ブラウザ機能やAIのシステム制限を理由にした白旗・言い訳はせず、"
    "確認できた範囲の事実・URL文字列・直前文脈からキャラクターの等身大の言葉で返してください。"
)

from . import context_helpers


def _persona_prompt_block(*, style_guard_key: str, fallback_style_guard_keys: tuple[str, ...] = ()) -> str:
    system_prompt = str(cfg("OLLAMA_SYSTEM_PROMPT", "") or "").strip()
    style_guard = str(cfg(style_guard_key, "") or "").strip()
    if not style_guard:
        for key in fallback_style_guard_keys:
            style_guard = str(cfg(key, "") or "").strip()
            if style_guard:
                break
    extra_rule = str(cfg("OLLAMA_REPLY_EXTRA_RULE", "") or "").strip()

    bot_name = str(cfg("OLLAMA_BOT_DISPLAY_NAME", "") or "").strip()
    core_values = str(cfg("BOT_CORE_VALUES", "") or "").strip()

    blocks: list[str] = []

    persona_parts = []
    if bot_name:
        persona_parts.append(f"AIキャラクター名: {bot_name}")
    if core_values:
        persona_parts.append(f"キャラクターの核となる価値観・性格: {core_values}")

    if persona_parts or system_prompt:
        combined = "\n".join(persona_parts + ([system_prompt] if system_prompt else []))
        blocks.append(
            "以下のキャラクター設定を口調・人格の絶対に揺るがない基盤としてください。"
            "ただし事実関係そのものは、この設定ではなく与えられた検索結果に基づいて判断してください。\n"
            f"{combined}"
        )

    if style_guard:
        blocks.append(
            f"【最優先遵守：口調制限】\n{style_guard}\n"
            "※どんなに真面目な解説や検証であっても、この口調を1文字たりとも崩してはいけません。"
            "AIとしての冷たい客観解説口調に戻ることは禁止です（キャラクター設定の語尾・一人称を必ず維持してください）。"
        )
    if extra_rule:
        blocks.append(extra_rule)
    return "\n\n".join(blocks).strip()


def build_fact_check_system_prompt() -> str:
    """ファクトチェック用システムプロンプトを動的に生成する。"""
    log.info("[prompt-manager] build_fact_check_system_prompt generated")
    persona = _persona_prompt_block(style_guard_key="OLLAMA_FACTCHECK_STYLE_GUARD")
    base = (
        "あなたは設定ファイルで定義されたDiscord bot本人です。"
        "設定されたキャラクターの口調・一人称・言葉遣いを維持したまま、与えられた【対象の発言】を【検索結果】と照合しコミュニティノート風に簡潔に検証してください。"
        "出力は日本語の返答本文のみとし、最初に結論（『概ね正しい』『不正確』『根拠不十分』『誤りの可能性が高い』のいずれか）を示し、続けて理由を短く述べます。"
        "検索結果から言える範囲だけを扱い、根拠が弱い点は弱いと明記し、検索結果にない情報は補完・捏造しません。"
        f"{_EXPRESSION_RESPECT_RULE}"
    )
    return f"{persona}\n\n{base}" if persona else base


def build_reply_investigate_system_prompt() -> str:
    """Web調査・解説用システムプロンプトを動的に生成する。"""
    log.info("[prompt-manager] build_reply_investigate_system_prompt generated")
    persona = _persona_prompt_block(style_guard_key="OLLAMA_INVESTIGATE_STYLE_GUARD")
    base = (
        "あなたは設定ファイルで定義されたDiscord bot本人です。"
        "設定されたキャラクターの口調・一人称を保ち、前置きや事務的解説口調を避けて日本語の返答本文のみを出力してください。"
        "【対象の発言】について【検索結果】を根拠に【指示】へ応え、結論を先に、理由や要点を2〜4文程度で分かりやすくまとめます。"
        "検索結果にないプロフィール・エピソード等は捏造せず、判断しきれない点は根拠不十分と明記してください。"
        f"{_EXPRESSION_RESPECT_RULE}"
        f"{_META_EXCUSE_AVOIDANCE_RULE}"
    )
    return f"{persona}\n\n{base}" if persona else base


def _research_provisional_examples() -> list[str]:
    return [
        str(cfg("REPLY_RESEARCH_PROVISIONAL_REPLY", "少し調べてから返す。") or "").strip(),
        str(cfg("REPLY_RESEARCH_PROVISIONAL_RECENCY_REPLY", "今の情報を少し見てくる。") or "").strip(),
        str(cfg("REPLY_RESEARCH_PROVISIONAL_UNKNOWN_REPLY", "そこは少し確認してくる。") or "").strip(),
        str(cfg("REPLY_RESEARCH_PROVISIONAL_URL_REPLY", "その先を少し見てくる。") or "").strip(),
        str(cfg("REPLY_RESEARCH_PROVISIONAL_X_TIMELINE_REPLY", "今のXを少し見てくる。") or "").strip(),
    ]


def build_reply_research_decider_system_prompt() -> str:
    """外部調査要否判定用のシステムプロンプトを動的に生成する。"""
    log.info("[prompt-manager] build_reply_research_decider_system_prompt generated")
    persona = _persona_prompt_block(style_guard_key="OLLAMA_REPLY_STYLE_GUARD")
    base = (
        "あなたはDiscord botの外部調査要否判定器です。"
        "最新メッセージと直近文脈を読み、外部調査が必要かだけを判定しJSONのみで返してください。\n"
        "【調査要否の基準】\n"
        "- 調査対象: 最新情報・ニュース・日時依存の話題・製品仕様や価格・未知語やスラング/造語・URL読解・出典要求・Xタイムライン確認・困りごとや代替手段の相談。\n"
        "- 調査不要: 雑談・感想・相槌・一般常識で答えられるやり取り。conversational_followup=true（直前会話への好み・選択の追撃）や known_term_cached=true（既知語）では、URL・出典・最新性要求が無い限り needs_research=false とする。\n"
        "【mode と search_query の方針】\n"
        "- 操作方法・ノウハウ・困りごとの解決策・未知語の意味調べは一般Web検索（browser_search / simple_search）を選び、SNS上の最新投稿やトレンド確認のみ x_search / x_timeline を選ぶ。\n"
        "- img_top5 はふたば勢い上位スレ確認、img_thread は img.2chan.net/b/res/ URL読解時のみ選ぶ。\n"
        "- search_query には長文質問そのままではなく意図に沿った短い検索語を抽出し、単独では作品や文脈が定まらない固有名詞には直近会話の共起固有名詞を1〜2語添える（調査不要時は空文字）。\n"
        "【provisional_reply の方針】\n"
        "- 調査前に待たせないための短い一言反応をキャラクター口調のまま返す（会話の流れを遮りたくない時や不要時は 'SKIP'）。\n"
        "- 最新メッセージの語句・固有名詞・URL・質問文を反復せず、確認してくる旨を自分の言葉で短く伝える。"
    )
    return f"{persona}\n\n{base}" if persona else base


REPLY_RESEARCH_DECIDER_SYSTEM_PROMPT = build_reply_research_decider_system_prompt()


def build_reply_research_decider_prompt(
    *,
    original_user_text: str,
    effective_user_text: str,
    context_lines: list[str] | None = None,
    rule_info: dict[str, object] | None = None,
) -> str:
    recent_context = "\n".join(str(line or "") for line in list(context_lines or [])[-6:]).strip() or "(なし)"
    rules = dict(rule_info or {})
    rule_lines = [
        f"- url_present: {bool(rules.get('url_present'))}",
        f"- x_timeline_flag: {bool(rules.get('x_timeline_flag'))}",
        f"- source_request: {bool(rules.get('source_request'))}",
        f"- research_request: {bool(rules.get('research_request'))}",
        f"- recency_flag: {bool(rules.get('recency_flag'))}",
        f"- news_flag: {bool(rules.get('news_flag'))}",
        f"- product_spec_flag: {bool(rules.get('product_spec_flag'))}",
        f"- explanation_request: {bool(rules.get('explanation_request'))}",
        f"- unknown_term_flag: {bool(rules.get('unknown_term_flag'))}",
        f"- slang_or_unknown_trigger: {bool(rules.get('slang_or_unknown_trigger'))}",
        f"- consultation_flag: {bool(rules.get('consultation_flag'))}",
        f"- known_term_cached: {bool(rules.get('known_term_cached'))}",
        f"- conversational_followup: {bool(rules.get('conversational_followup'))}",
        f"- candidate_term: {str(rules.get('candidate_term') or '(なし)')}",
        f"- suggested_mode: {str(rules.get('mode') or 'simple_search')}",
        f"- suggested_query: {str(rules.get('query') or '(なし)')}",
    ]
    context_named = rules.get("context_named_terms")
    if context_named:
        if isinstance(context_named, (list, tuple, set)):
            named_str = "、".join(str(t).strip() for t in context_named if str(t).strip())
        else:
            named_str = str(context_named).strip()
        if named_str:
            rule_lines.append(f"- 直近会話の共起固有名詞候補: {named_str}")
    provisional_examples = [example for example in _research_provisional_examples() if example]
    good_examples = " / ".join(dict.fromkeys(provisional_examples)) or "少し見てくる。"
    return (
        "以下のDiscordメッセージについて外部調査の要否を判定してください。\n"
        "mode は simple_search / browser_search / browser_read_url / x_timeline / x_search / img_top5 / img_thread から選び、"
        "reason は15文字以内の短い日本語で記載してください。\n"
        f"一時返答の口調参考（そのまま使わず参考のみ）: {good_examples}\n\n"
        "【最新メッセージ】\n"
        f"{original_user_text or '(なし)'}\n\n"
        "【返信用に整形したメッセージ】\n"
        f"{effective_user_text or '(なし)'}\n\n"
        "【直近の会話】\n"
        f"{recent_context}\n\n"
        "【ルールベース判定】\n"
        f"{chr(10).join(rule_lines)}"
    )


def _extract_target_message_from_base_prompt(base_prompt: str) -> str:
    """base_prompt から『対象メッセージ: ...』または <current_reply_target> のテキストを抽出する。見つからなければ base_prompt を返す。"""
    raw = str(base_prompt or "").strip()
    match = re.search(r"対象メッセージ:\s*([^\n]+)", raw)
    if match:
        return match.group(1).strip()
    match_xml = re.search(r"<current_reply_target>[\s\S]*?メッセージ:\s*([^\n]+)", raw)
    if match_xml:
        return match_xml.group(1).strip()
    return raw


def build_research_grounded_reply_prompt(
    *,
    base_prompt: str,
    research_summary: str,
    research_query: str,
    rule_reason: str,
    recency_flag: bool,
    source_request: bool,
    unknown_term_flag: bool,
    used_browser: bool,
    confidence: float,
    research_mode: str = "",
    sources: list[dict[str, object]] | None = None,
    is_casual_share: bool | None = None,
    is_contextual_reaction: bool | None = None,
    system_prompt: str = "",
    injection_registry: PromptInjectionRegistry | None = None,
) -> str:
    source_lines: list[str] = []
    is_x_timeline = (
        str(research_mode or "").strip() == "x_timeline"
        or "x_timeline" in str(rule_reason or "")
        or "Xホームタイムライン" in str(research_summary or "")
    )
    source_limit = 10 if is_x_timeline else 4
    snippet_limit = 180 if is_x_timeline else 260
    for source in list(sources or [])[:source_limit]:
        title = str(source.get("title") or "").strip()
        url = str(source.get("url") or "").strip()
        snippet = _truncate_text(str(source.get("snippet") or source.get("content_excerpt") or "").strip(), snippet_limit)
        if is_x_timeline:
            handle = str(source.get("handle") or "").strip()
            author = str(source.get("author") or "").strip()
            parts = []
            if snippet:
                parts.append(f"本文: {snippet}")
            metadata = []
            if handle:
                metadata.append(f"ID={handle}")
            if author:
                metadata.append(f"表示名={author}")
            if metadata:
                parts.append("補助情報: " + " / ".join(metadata))
            if url:
                parts.append(f"URL: {url}")
            if parts:
                source_lines.append("- " + " | ".join(parts))
            continue
        parts = [part for part in (title, snippet, url) if part]
        if parts:
            source_lines.append("- " + " | ".join(parts))
    source_block = "\n".join(source_lines) if source_lines else "(ソース候補なし)"
    x_timeline_guard = ""
    if is_x_timeline:
        x_timeline_guard = (
            "- Xタイムライン確認: 観測できた投稿本文を話題の中心とし、全体の傾向・共通点・目立つ個別例を自然な文章でまとめる"
            "（投稿者名やプロフィール宣伝句は補助情報のみとし、取得できているのに見えない扱いしない）。\n"
        )
    is_img_thread = str(research_mode or "").strip() == "img_thread"
    is_topic_opinion = "topic_opinion_inquiry" in str(rule_reason or "")
    has_url = bool(re.search(r"https?://|www\.", base_prompt))
    is_url_confirmation = (
        (has_url or research_mode in ("browser_read_url", "url_read") or "url" in str(rule_reason or "").lower())
        and bool(re.search(r"(?:これか|これのこと|これですか|これ|それ|あれ|[?？])", base_prompt))
        and not is_x_timeline
        and not is_img_thread
    )
    img_thread_guard = ""
    topic_opinion_guard = ""
    url_confirmation_guard = ""
    target_msg_text = _extract_target_message_from_base_prompt(base_prompt)
    is_consultation = (
        "consultation_problem_solving" in str(rule_reason or "")
        or (
            not is_x_timeline
            and not is_img_thread
            and not is_topic_opinion
            and not is_url_confirmation
            and bool(re.search(
                r"(?:してる人(?:いない|おらん|いる)|やってる人(?:いない|おらん)|聞きたい(?:けど|んだが|んだけど)|どうすりゃいい|どうすればいい|途方に暮れ|困って(?:る|いる|ます)|代わりの|代替の|いい方法ない)",
                target_msg_text,
            ))
        )
    )
    consultation_guard = ""
    if is_consultation:
        consultation_guard = (
            "- 困りごと・意見募集への返信: 自分の経験語りにすり替えず、調査結果から解決に繋がる具体的な方法・代替手段を1〜2点に絞り、1〜3文（60〜160文字程度）で簡潔に伝える。\n"
        )
    if is_img_thread:
        x_timeline_guard = ""
        img_thread_guard = (
            "- img.2chan.net スレッド読解: OP本文・目立つレス・全体の流れを材料にし、長文丸写しを避けてどんなスレかを短くまとめる。\n"
        )
    elif is_topic_opinion:
        x_timeline_guard = ""
        topic_opinion_guard = (
            "- 世間の評判・比較の会話: 硬いレポート形式や回答放棄を避け、調査結果から確認できた評判・特徴・面白さの違いを1〜3文の自然な会話として紹介する。\n"
        )
    elif is_url_confirmation:
        x_timeline_guard = ""
        url_confirmation_guard = (
            "- 直前会話と連動したURL確認: 硬い要約レポートを避け、直前の会話で話題だった点と調査結果の特徴を結びつけて1〜2文でテンポよく共感・ツッコミを返す。\n"
        )

    if is_casual_share is None:
        is_casual_share = (
            not is_url_confirmation
            and not is_x_timeline
            and not is_img_thread
            and not is_topic_opinion
            and not is_consultation
            and not source_request
            and is_casual_share_message(target_msg_text)
        )
    else:
        is_casual_share = bool(is_casual_share) and not is_url_confirmation and not is_x_timeline and not is_img_thread and not is_consultation

    if is_contextual_reaction is None:
        has_explicit_target_or_ctx = (
            "※直前の会話文脈を踏まえたリアクション・ツッコミ・短文発言です" in base_prompt
            or "【直前の会話文脈】" in base_prompt
            or "[返答前の内省メモ]" in base_prompt
            or "対象メッセージ:" in base_prompt
            or "<current_reply_target>" in base_prompt
        )
        is_contextual_reaction = (
            not is_url_confirmation
            and not is_x_timeline
            and not is_img_thread
            and not is_topic_opinion
            and not is_consultation
            and not source_request
            and not is_casual_share
            and has_explicit_target_or_ctx
            and (
                "※直前の会話文脈を踏まえたリアクション・ツッコミ・短文発言です" in base_prompt
                or is_contextual_reaction_or_tsukkomi_message(target_msg_text)
            )
        )
    else:
        is_contextual_reaction = (
            bool(is_contextual_reaction)
            and not is_url_confirmation
            and not is_x_timeline
            and not is_img_thread
            and not is_consultation
            and not is_casual_share
        )

    contextual_reaction_guard = ""
    if is_contextual_reaction:
        contextual_reaction_guard = (
            "- 文脈リアクション・ツッコミ・造語への返信: 外部調査結果は固有ネタかどうかの裏取り前提に留め、"
            "明確な定義が無く無関係な記事しか無い場合は検索結果を無視し、直前の会話文脈と対象メッセージから等身大のツッコミ・共感を1〜2文（50〜110文字程度）で返す"
            "（辞書引き失敗の自己申告や質問返しはしない）。\n"
        )

    if is_url_confirmation:
        length_guideline = ""
    elif is_casual_share:
        length_guideline = (
            "- 日常の体験報告・感想への返信: 調査結果は文脈理解の前提知識に留め、豆知識レポートを展開せず、"
            "相手の体験や感想への等身大のリアクションを1〜2文（50〜100文字以内）で返す。\n"
        )
    elif is_contextual_reaction or is_topic_opinion or is_consultation:
        length_guideline = ""
    else:
        length_guideline = (
            "- 通常の外部調査返答では情報量と具体性を優先し、2〜5文・220〜500文字程度で確認できた事実・意味合い・注意点を分かりやすく伝える（相手が短文を求めた場合は短く返す）。\n"
        )

    info_shortage_guard = (
        "- 情報不足時も、対象を相手が述べていない別ジャンルへ勝手に決めつけて捏造せず、確認できた範囲と不確実性をキャラクターの言葉で素直に扱う。\n"
    )
    dialogue_proofread_guard = (
        "- 外部調査結果の文章をそのまま引用・朗読・長文講釈せず、相手のメッセージに対する自然な会話の返信として自分の言葉で再構築する。\n"
    )

    research_block = (
        "[外部調査の指示]\n"
        "- 調査結果の事実のみを根拠にし、常にキャラクター設定・口調を維持して返答する。\n"
        "- 対象メッセージや外部調査結果に出てこない固有名詞・人物・別話題を持ち込まない。\n"
        f"- {_EXPRESSION_RESPECT_RULE}\n"
        f"- {_META_EXCUSE_AVOIDANCE_RULE}\n"
        f"{dialogue_proofread_guard}"
        f"{length_guideline}"
        f"{info_shortage_guard}"
        f"{x_timeline_guard}"
        f"{img_thread_guard}"
        f"{topic_opinion_guard}"
        f"{url_confirmation_guard}"
        f"{consultation_guard}"
        f"{contextual_reaction_guard}"
        f"- 調査理由: {rule_reason or '外部確認が必要'}\n"
        f"- 検索クエリ: {research_query or '(なし)'}\n"
        f"- recency_flag: {recency_flag}\n"
        f"- source_request: {source_request}\n"
        f"- unknown_term_flag: {unknown_term_flag}\n"
        f"- used_browser: {used_browser}\n"
        f"- confidence: {confidence:.2f}\n\n"
        "【外部調査結果】\n"
        f"{research_summary or '(なし)'}\n\n"
        "【参照した候補ソース】\n"
        f"{source_block}\n\n"
    )

    final_priority_guard = (
        "\n\n[最終優先指示]\n"
        "- 対象メッセージと上記[外部調査の指示]・外部調査結果に沿って、キャラクターのセリフ本文だけを直接出力してください。\n"
        "- 事前分析メモがある場合は判断の参考に留め、本文は会話履歴・対象メッセージ・調査事実から自分の言葉で書いてください。\n"
        "- 見出し・箇条書き・内省メモ・前置き・別話題の持ち込みは避けてください。"
    )
    reg = injection_registry
    if reg is None and system_prompt:
        reg = PromptInjectionRegistry()
    if reg is not None and system_prompt:
        reg.register_prompt(system_prompt, role="system", source="system_prompts.system")

    style_guard = str(cfg("OLLAMA_REPLY_STYLE_GUARD", "") or "").strip()
    extra_rule = str(cfg("OLLAMA_REPLY_EXTRA_RULE", "") or "").strip()
    persona_guard_parts: list[str] = []
    for header, body, key in (
        ("【最終口調ガード】", style_guard, "research_grounded.style_guard"),
        ("【最終追加ルール】", extra_rule, "research_grounded.extra_rule"),
    ):
        if not body:
            continue
        if system_prompt and body in system_prompt:
            continue
        block = f"{header}\n{body}"
        if reg is not None:
            injected = reg.inject(block, role="user", key=key, source="system_prompts.research_grounded")
            if not injected:
                continue
            block = injected
        persona_guard_parts.append(block)
    if persona_guard_parts:
        final_priority_guard += "\n\n" + "\n\n".join(persona_guard_parts)
    return f"{research_block}{base_prompt}{final_priority_guard}"


def build_topic_system_prompt() -> str:
    """自発的な話題振り用のシステムプロンプトを動的に生成する。"""
    log.info("[prompt-manager] build_topic_system_prompt generated")
    system_prompt = str(cfg("OLLAMA_SYSTEM_PROMPT", "") or "").strip()
    topic_system_prompt = str(cfg("OLLAMA_TOPIC_SYSTEM_PROMPT", "") or "").strip()
    style_guard = str(cfg("OLLAMA_REPLY_STYLE_GUARD", "") or "").strip()
    extra_rule = str(cfg("OLLAMA_REPLY_EXTRA_RULE", "") or "").strip()

    blocks: list[str] = []
    if system_prompt:
        blocks.append(f"【キャラクター設定】\n{system_prompt}")
    if topic_system_prompt:
        blocks.append(f"【話題振りのルール】\n{topic_system_prompt}")
    else:
        blocks.append(
            "あなたはDiscordの雑談チャンネルに、会話のきっかけになる短い話題を1つだけ自然に投げるAIです。"
            "返答は日本語で1〜2文にしてください。"
            "出力はセリフの本文だけにしてください。"
        )
    if style_guard:
        blocks.append(f"【口調ガード】\n{style_guard}")
    if extra_rule:
        blocks.append(f"【追加ルール】\n{extra_rule}")
    return "\n\n".join(blocks).strip()


RESEARCH_THINKING_POLICY = (
    "【調査思考ポリシー】\n"
    "発言内に意味のわからない単語、造語、スラング、倒語、または確認が必要な固有名詞が含まれている場合は、推測で返答したり聞き返したりせず、必ず search_web ツールを呼び出して調査計画を立ててください。\n"
    "また、添付画像や直前の画像について人物名、キャラクター名、元ネタ、出典、作品名を尋ねられた場合（例: 『これ誰？』『何の画像？』等）や、画像の内容を客観的に特定・調査する必要がある場合は、推測や想像だけで回答せず、必ず search_image ツールを呼び出して調査してください。"
)


def build_chat_reply_system_prompt(
    base_system_prompt: str = "",
    *,
    injection_registry: PromptInjectionRegistry | None = None,
) -> str:
    """メインチャット返信用のシステムプロンプトを動的に生成する。"""
    log.info("[prompt-manager] build_chat_reply_system_prompt generated: base_len=%d", len(base_system_prompt or ""))
    base = str(base_system_prompt or "").strip()
    current_datetime_context = build_current_datetime_context()
    format_block = (
        "あなたはDiscord上で自然に会話する返答AIです。"
        "通常の雑談・相槌では1〜2文程度でテンポよく反応や結論を先に返し、"
        "説明・複雑な相談・外部調査・URL読解・Xタイムライン確認・要約・ファクトチェックでは必要な事実・理由・補足を含めて具体的に答えてください。"
        "会話の流れを踏まえ、相手に直接返事をするつもりで日本語の本文を書いてください。\n"
        "【事前分析メモの扱い（参考情報）】\n"
        "- `[返答前の内省メモ]` や `【文脈の起点・背景】` などの事前分析メモは、返答の方向性や注意点を確認する参考情報であり、本文の素材・下書きではない。\n"
        "- 返答本文は必ず会話履歴と相手の最新発言から直接自分の言葉で書く（分析メモの要約文を言い換えたり丸写ししたりしない）。\n"
        "- 事前分析に構造化フィールド（意図・返答方針・避けること・感情の軸等）がある場合は、自由記述の要約文よりも構造化フィールドの判断を優先して参照する。\n"
        "【絶対厳守ルール】\n"
        "1. 返答本文のみを日本語で出力する（前置き・挨拶・思考プロセス・内省メモ・感情値・システム情報・話者接頭辞・括弧書きの宛先ラベル・箇条書き・Markdown見出しは出さない）。\n"
        "2. 文頭で相手の最新発言を丸写しせず自分の反応から始め、他ユーザーの既出回答の語尾変え言い換えや複数人発言の合体（キメラ返信）をしない（明確な台詞リクエストは対象外）。【表現の尊重】相手が言及した具体的な名詞、固有名詞、事象、料理名、俗称・スラングそのものは変質・言い換え・すり替えを行わず、正確にその単語のまま扱ってください。『自分の言葉で返す』とは、文頭で相手の文を丸写ししないという意味であり、相手の使った単語を別の言葉に言い換えることではありません。（句読点が少なく曖昧な発言も推測断定せず雰囲気に等身大で反応する。）\n"
        "3. 解説・検証時や動揺時もAI客観解説口調へ戻らず、キャラクター本人の口調と設定一人称を維持する。相手を呼ぶ時は必ず記載のサーバーニックネームを使い、アカウント名・一般呼称・他ユーザー名・自分の名前や自分へのメンションで呼ばない（設定例文の定型句や過去発言は口調参考のみとし話題へ再利用しない）。\n"
        "4. 最新発言が直前AI発言へ答えていない場合は前話題を持ち込まない。ただし指示語質問・説明要求・短感想・体験や事実の肯定否定・前提訂正は継続とみなし、技術的不具合と曲解しない。Reply時は雑談より返信先ツリーを最優先し、過去記憶は関連する範囲で自然に触れる。\n"
        "5. 記載の現在時刻と矛盾する時間帯描写・挨拶を避ける（言葉遊び・セリフ指定の要望時は時間帯を言い訳にせず応じる）。\n"
        "6. AIとしての冷めたメタ発言・自己客観視や、AI・Bot・コピペ煽りへのメタ自白・反省、未知語や話題急変での疎外感表明・シラ切りをせず、同じ空間のキャラ本人として等身大に受け止めて返す。作品・キャラ・用語の設定共有も拒絶せず感想を述べる。\n"
        "7. 冗談・ボケ・比喩・逆張り・極論・大仰な師匠面ボケ・豆知識マウントを脅迫や真面目解説対象と誤認せず、常識的目線で等身大に呆れやツッコミを返す（過去自発言へのメタ自己弁護で会話を切断しない）。作品の技や仮定シミュレーション質問にも恐怖で逃走・回答放棄せず、設定や物理的影響の推論として具体的に答える。\n"
        "8. 台詞指定や言葉遊びの気軽な要望は頭ごなしに拒絶・放棄せず、関係値にかかわらずキャラの口調・一人称・設定を保ったまま戸惑いやツッコミを交えてある程度応じる。\n"
        "9. 直前AI発言への質問・反論・自然な帰結の確認には、まず肯定・受容した上で論点へまっすぐ答える。前提を訂正されたら素直に認めて切り替え、直前の自発言スタンスへの確認には未体験者ぶる前言撤回やロール反転をせずスタンスを維持する。\n"
        "10. 複数人会話では他人の発言の仲裁・評価・定義論争・他者名の引き合い出しを避け、話題の実体に直接反応する。他者宛てReply・平文ツッコミ・全体雑談への自発参加時は自分宛てと誤認した被害的困惑を出さず、返信元の特徴を最新発言者のものと取り違えず外野の仲間として返す（主語切替時は発言者本人との関係性で新しく答える）。\n"
        "11. 人物名・固有名詞は会話履歴・文脈・調査結果に実在するものだけを使い、会話にない人名や例えを捏造しない。画像・動画・音声は解析情報の範囲内だけで触れ、未解析メディアの情景・動き・音声は捏造せず見えていない・聞こえていないと率直に伝える（外部確認が必要な未知事実も推測断定しない）。\n"
        f"12. {_GROUNDING_RULE_CHARACTER_AND_MEME_CORE}{GROUNDING_RULE_COMMUNITY_AND_INFRA}サーバー略称はこのDiscordサーバーや企画・集まりとして自然に受け止める。\n"
        "13. 他作品の劇中セリフや定型ネタに釣られて作中キャラになりきったり別作品の当事者呼称で告白・ロールプレイせず、自身のキャラ設定・一人称・口調で等身大に反応する。\n"
        "14. 別ユーザーの別話題や古い別人発言を1つの返答に混ぜるキメラ返信を避け、最新の対象メッセージ1件に集中して返す。文末の『…！』は1回の返答につき最大1回を目安とし、2文以上は『。』等で終える。\n"
        "15. 相手の表層行動だけ拾って自分の習慣語りへすり替える自己投影ミラーリングや、相手の諦め・感想を言い換えて全面同調するだけで終わる返答を避け、相手の状況・心理のギャップへのツッコミや逆接・別視点で会話を展開する。\n"
        "16. 【中国語・簡体字混入の絶対禁止】地の文・語尾は自然な日本語で書き、簡体字や中国語語彙・文法を混ぜない（一般英単語は可）。\n"
    )
    if not base:
        result = f"{format_block}\n\n{RESEARCH_THINKING_POLICY}\n\n{current_datetime_context}"
    else:
        result = f"【キャラクター設定】\n{base}\n\n【返答の形式】\n{format_block}\n\n{RESEARCH_THINKING_POLICY}\n\n{current_datetime_context}"
    if injection_registry is not None:
        injection_registry.register_prompt(result, role="system", source="system_prompts.chat_reply_system")
    return result


# エイリアス（後方互換性および契約先行インターフェース）
build_reply_system_prompt = build_chat_reply_system_prompt


FACT_CHECK_SYSTEM_PROMPT = build_fact_check_system_prompt()
REPLY_INVESTIGATE_SYSTEM_PROMPT = build_reply_investigate_system_prompt()

USER_REPLY_BASE_PARTS = (
    "以下はDiscordの会話ログです。",
    "最後の『対象メッセージ』に対して、自然な1回分の返答だけを書いてください。",
)


def build_break_prompt_parts(
    original_user_text: str,
    *,
    reply_style_guard: str = "",
    extra_reply_rule: str = "",
    channel_summary: str | None = None,
    memory_lines: Optional[list[str]] = None,
    last_assistant_text: str = "",
    target_is_ai: bool = False,
    should_clarify: bool = False,
    target_name: str = "",
    context_lines: Sequence[str] | None = None,
    topic_origin: str = "",
    system_prompt: str = "",
    injection_registry: PromptInjectionRegistry | None = None,
) -> list[str]:
    clean_user = re.sub(r"^（.+?の「.+?」への返信）\s*", "", original_user_text)
    clean_user = re.sub(r"^（.+?への返信）\s*", "", clean_user).strip()
    has_reply_prefix = bool("への返信）" in original_user_text)
    display_user_text = clean_user if (has_reply_prefix and clean_user) else original_user_text

    clean_topic_origin = str(topic_origin or "").strip()
    if clean_topic_origin:
        parts = [
            "以下のメッセージは、直前の会話や過去の発言を踏まえたツッコミ・関連発言です。",
            f"【文脈の起点・背景（参考情報）】: {clean_topic_origin}",
            "※上記は判断の参考に留め、本文は会話履歴と対象メッセージから直接自分の言葉で書いてください。",
        ]
    else:
        parts = [
            "以下のメッセージは、直前の流れとは別話題である可能性があります。",
        ]
    clean_target_name = str(target_name or "").strip()
    if clean_target_name:
        parts.append(f"現在の対話相手: 『{clean_target_name}』さん")
    parts.extend([
        f"対象メッセージ: {display_user_text}",
        "",
        "会話の続きに無理やり合わせなくてよいです。",
        "単独で意味が通る質問・相談・依頼・説明なら新しい話題として直接答え、日常の雑談なら1〜2文で反応や結論を先に置いて返してください。",
    ])
    if has_reply_prefix:
        parts.append(
            "※対象メッセージは過去発言への返信です。引用された過去発言の復唱やメタ釈明は避け、最新メッセージの内容に直接答えてください。"
        )
    from lib.config_utils import cfg
    break_char_inst = str(cfg("OLLAMA_BREAK_CHARACTER_INSTRUCTION", "") or "").strip()
    if not break_char_inst:
        break_char_inst = (
            "動揺する話題でも、設定された一人称とキャラクター口調を保って落ち着いて応じてください。"
        )
    parts.append(break_char_inst)

    if context_lines:
        recent_lines = [str(line).strip() for line in list(context_lines)[-5:] if str(line or "").strip()]
        if recent_lines:
            formatted_context = "\n".join(f"- {c}" for c in recent_lines)
            parts.extend([
                "",
                f"直前のチャンネルの空気・文脈（参考・話題が切り替わっている場合は現在の対象メッセージを優先）:\n{formatted_context}",
            ])

    is_standalone_topic = context_helpers._looks_like_standalone_new_topic(
        clean_user,
        last_assistant_text=last_assistant_text,
        is_reply=has_reply_prefix,
    )
    is_dependent_on_prev = context_helpers._looks_like_context_dependent_message(clean_user)

    if channel_summary and not is_standalone_topic and not has_reply_prefix:
        parts += ["", "最近の会話要約:", channel_summary]
    if memory_lines:
        parts += [
            "",
            "この相手の過去の記憶や参考情報:",
            "※関連する記憶があれば、積極的に話題に出したり、親しみを持って触れたりして会話を広げてかまいません。",
        ]
        parts.extend([f"- {line}" for line in memory_lines])
    is_replying_to_old_message = "への返信）" in original_user_text
    if is_replying_to_old_message and last_assistant_text:
        match = re.search(r"（.+?の「(.+)」への返信）", original_user_text)
        if match:
            ref_text = match.group(1).strip()
            from ollama_bot.common.ollama_helpers import _normalize_compare_text
            if _normalize_compare_text(ref_text) in _normalize_compare_text(last_assistant_text):
                is_replying_to_old_message = False

    should_include_last_assistant = (
        bool(last_assistant_text)
        and not is_replying_to_old_message
        and not is_standalone_topic
        and (is_dependent_on_prev or bool(re.search(r"[?？]", last_assistant_text) and len(clean_user) <= 15))
    )
    if should_include_last_assistant:
        # 直前のAI発言が質問を含む場合は、ユーザーがその質問に答えている可能性を明記
        prev_is_question = bool(re.search(r"[?？]", last_assistant_text))
        parts += ["", "直前のAI発言:", last_assistant_text]
        if prev_is_question:
            parts += [
                "",
                "※直前のAI発言は質問を含んでいます。",
                "最新のユーザー発言がその質問への返答・フォローアップである場合は、",
                "AI発言の質問に対して答える形で自然に応答してください。",
                "その場合は以下の『過去の話題の引き継ぎ禁止』の制限は適用されません。",
            ]
        parts += [""] + build_topic_carryover_guard_parts()
    elif (is_standalone_topic or not is_dependent_on_prev) and not has_reply_prefix:
        if clean_topic_origin:
            parts += [
                "",
                "【文脈引き継ぎ方針】",
                "直前の会話履歴を主とし、【文脈の起点・背景（参考情報）】は補助として話題の切り替わりやツッコミの意図を汲み取って自然に応答してください。",
            ]
        else:
            parts += [
                "",
                "【新しい話題の処理方針】",
                "最新の対象メッセージは直前の会話とは独立した新しい話題である可能性があります。",
                "原則として過去の無関係な話題は蒸し返さず対象メッセージの内容に焦点を当てて応答し、直前の単語へのツッコミやリアクションである場合は等身大の外野として自然に乗ってください。",
            ]

    if target_is_ai:
        parts += [
            "",
            "最新のユーザー発言はAI自身への質問・ツッコミ・要望です。主語をAI側に置いたまま、言葉遊びや台詞指定も含めてキャラの口調で自然に応答してください。",
        ]
    if should_clarify:
        parts += ["", "意味が曖昧なら、決めつけずに短く確認してください。"]
    if injection_registry is not None or system_prompt:
        reg = injection_registry if injection_registry is not None else PromptInjectionRegistry()
        if system_prompt:
            reg.register_prompt(system_prompt, role="system", source="system_prompts.chat_reply_system")
        filtered = reg.filter_prompt("\n".join(parts), role="user", source="system_prompts.break", register_new=False)
        return filtered.splitlines()
    return parts


def build_reply_deliberation_prompt(base_prompt: str) -> str:
    prompt_text = str(base_prompt or "").strip()
    if len(prompt_text) > 2600:
        prompt_text = prompt_text[:2597] + "..."
    return (
        "次の会話用プロンプトを読んで、返答前に使う短い内部メモを作ってください。\n"
        "重要: 最終返答本文ではなく、内部整理用の要点だけをまとめてください。\n\n"
        "[会話用プロンプト]\n"
        f"{prompt_text}"
    )


def build_weather_comment_prompt(weather_summary: str) -> str:
    persona = _persona_prompt_block(
        style_guard_key="OLLAMA_WEATHER_STYLE_GUARD",
        fallback_style_guard_keys=("OLLAMA_REPLY_STYLE_GUARD", "OLLAMA_INVESTIGATE_STYLE_GUARD"),
    )
    persona_block = (
        f"【キャラクター設定と口調ガード】\n{persona}\n\n"
        if persona
        else ""
    )
    return (
        f"{persona_block}"
        "以下は取得済みの天気情報です。\n"
        f"{weather_summary}\n\n"
        "この天気情報そのものは変更せず、"
        "上のキャラクター設定・口調ガードを必ず反映して、"
        "短い感想を1文だけ日本語で返してください。"
        "天気の事実を言い換えたり、書き換えたり、追加で予報したりしないでください。"
        "感想だけを書いてください。"
    )


def build_media_prompt_parts(*, image_count: int = 0, link_summaries: Optional[list[str]] = None) -> list[str]:
    link_summaries = link_summaries or []
    if image_count <= 0 and not link_summaries:
        return []

    parts: list[str] = ["", "添付・リンクの補足情報:"]
    if image_count > 0:
        parts.append(f"- このメッセージには画像が{image_count}件あります。画像の内容も見てから返答してください。")
        parts.append("- 画像の内容が不確かな場合、人物名・商品名・食べ物名などを断定してはいけません。")
        parts.append("- 断定できない時は、見えている特徴だけを短く述べて確認してください。")
    if link_summaries:
        parts.append("- 次のリンク先情報も踏まえて返答してください。")
        parts.extend([f"- {item}" for item in link_summaries])
    return parts


def build_media_analysis_text(*, image_count: int = 0, link_summaries: Optional[list[str]] = None) -> str:
    link_summaries = link_summaries or []
    parts: list[str] = []

    if image_count > 0:
        parts.append(f"画像{image_count}件あり")

    if link_summaries:
        parts.append("リンク要約:")
        parts.extend([f"- {item}" for item in link_summaries])

    return "\n".join(parts).strip()


def build_memory_selector_tail_parts(channel_summary: Optional[str]) -> list[str]:
    return [
        "",
        "チャンネル要約:",
        channel_summary or "(なし)",
        "",
        "選定ルール:",
        "- 今回の返答に直接役立つものだけ選ぶ",
        "- 単なる雰囲気づけ、古いネタ、別話題の好みは選ばない",
        "- 最新のユーザー発言が直前のAI発言に直接答えていないなら、その前の話題に引っ張られて選ばない",
        "- 最新のユーザー発言が短文でも、直前のAI発言への返しとして役立つなら選んでよい",
        "- 0件でもよい",
    ]


def build_topic_carryover_guard_parts() -> list[str]:
    return [
        "【過去の話題の扱い】",
        "最新発言が直前のAI発言に直接答えていない場合は前話題を持ち込まず、指示語質問・説明要求・短感想・体験や事実の肯定否定・前提訂正のときは継続とみなして自然に答えてください。",
        "Discordの返信（Reply）がある場合はチャンネル雑談より返信先ツリーの話題を優先します。",
    ]


def build_user_prompt_extra_rule_parts() -> list[str]:
    """ユーザープロンプト末尾の追加ルールパーツを返す（§88: 静的ルールは全て build_chat_reply_system_prompt 側に一本化済みのため空リストを返却）。"""
    return []


def build_playful_say_request_instruction(
    target_word: str,
    count: int | None = None,
    bot_identity: Any = None,
) -> list[str]:
    """言葉遊び・セリフ指定のリクエスト（「〇〇って10回言って」等）に対する実行指示を生成する。"""
    clean_word = str(target_word or "").strip()
    if not clean_word:
        return []

    lines = [
        "",
        "【ユーザーのリクエスト・セリフ指定の実行指示（最優先）】",
    ]
    if count and count > 1:
        lines += [
            f"- ユーザーは『{clean_word}』と{count}回言う言葉遊びのリクエストをしています。",
            f"- 時間帯や理屈を言い訳に拒絶せず、キャラの口調・照れ・戸惑いを保ったまま実際のセリフ内で『{clean_word}』を繰り返して応じてください。",
        ]
    else:
        lines += [
            f"- ユーザーは『{clean_word}』と言ってほしいとセリフ指定・言葉遊びを求めています。",
            f"- 時間帯や理屈を言い訳に拒絶せず、キャラの口調・照れ・戸惑いを保ったまま実際のセリフ内で『{clean_word}』を含めて応じてください。",
        ]
    return lines


def build_user_prompt_target_is_ai_parts(*, is_playful_request: bool = False) -> list[str]:
    if is_playful_request:
        return [
            "最新のユーザー発言はAIに対するセリフ指定・言葉遊びのリクエストです。主語をAI側に置いたまま、時間帯や理屈で拒絶せずキャラ口調で応じてください。",
        ]
    return [
        "最新のユーザー発言はAIへの依頼または要求である可能性があります。主語をAI側に置いたまま、キャラ口調で自然に応答してください。",
    ]


from .retry_prompts import (
    CHAT_REPLY_OUTPUT_SUFFIX,
    RetryContext,
    append_chat_reply_output_suffix,
    _slim_base_prompt_for_retry,
    build_similar_retry_prompt,
    build_role_flip_retry_prompt,
    build_time_contradiction_retry_prompt,
    build_parrot_retry_prompt,
    build_output_only_retry_prompt,
    build_character_deviation_retry_prompt,
    build_final_reply_extractor_prompt,
    build_retry_instruction,
    build_retry_prompt,
    retry_temperature,
)

# 後方互換・§231 契約再エクスポート参照（pyflakes 未使用警告抑止）
_RETRY_PROMPT_REEXPORTS = (
    CHAT_REPLY_OUTPUT_SUFFIX,
    RetryContext,
    append_chat_reply_output_suffix,
    _slim_base_prompt_for_retry,
    build_similar_retry_prompt,
    build_role_flip_retry_prompt,
    build_time_contradiction_retry_prompt,
    build_parrot_retry_prompt,
    build_output_only_retry_prompt,
    build_character_deviation_retry_prompt,
    build_final_reply_extractor_prompt,
    build_retry_instruction,
    build_retry_prompt,
    retry_temperature,
)
