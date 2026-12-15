"""
[AI Agent Summary]
カスタムDiscord AI Botキャラクター設定の包括的サンプル・テンプレート。
Comprehensive sample / template configuration for custom Discord AI Bot persona.

================================================================================
【使い方】
1. このファイルをコピーして新しい設定ファイルを作成します。
   例: cp ollama_bot/config_sample.py ollama_bot/config_mybot.py

2. 必須設定項目（TOKEN, GUILD_ID, OLLAMA_CHANNEL_ID など）をご自身の環境に合わせて書き換えます。
   ※ .env ファイルに環境変数を定義している場合は、そちらが優先されます。

3. 起動時に環境変数 OLLAMA_BOT_CONFIG でモジュール名を指定します。
   例: export OLLAMA_BOT_CONFIG=config_mybot
       python3 -m ollama_bot.main
================================================================================
"""
import os
from .config_base import *

# ==============================================================================
# 1. Discord 接続・チャンネル基本設定
# ==============================================================================
# Discord Bot トークン（個別プレフィックスを最優先解決し、意図しない共通上書きやBot混同を防止）
# 例: config_mybot.py の場合は MYBOT_DISCORD_TOKEN または MYBOT_TOKEN
TOKEN = os.environ.get("MYBOT_DISCORD_TOKEN", os.environ.get("MYBOT_TOKEN", os.environ.get("DISCORD_TOKEN", "YOUR_DISCORD_BOT_TOKEN_HERE")))

# 対象 Discord サーバー (Guild) ID（個別プレフィックス優先）
GUILD_ID = int(os.environ.get("MYBOT_DISCORD_GUILD_ID", os.environ.get("MYBOT_GUILD_ID", os.environ.get("DISCORD_GUILD_ID", "123456789012345678"))))

# Botプロフィール欄（Discord自己紹介/About Me）の感情・理由同期
# 複数Bot稼働時やテストサーバー用Botでプロフィール欄を更新したくない場合は False に設定
EMOTION_BIO_ENABLED = os.environ.get("MYBOT_EMOTION_BIO_ENABLED", os.environ.get("EMOTION_BIO_ENABLED", "true")).lower() in ("1", "true", "yes", "on")

# Botプロフィール欄に表示するセクション見出し名（同一Botトークン共有時に【見出し】としてマージ表示）
# 例: "本番" や "テストサーバー"（未指定時はキャラクター名またはコンフィグ名を使用）
EMOTION_BIO_LABEL = os.environ.get("MYBOT_EMOTION_BIO_LABEL", "")

# AI Bot が常駐し、全発言に応答するメインチャンネル ID
OLLAMA_CHANNEL_ID = int(os.environ.get("OLLAMA_CHANNEL_ID", "123456789012345678"))
Ollama_CHANNEL_ID = OLLAMA_CHANNEL_ID  # 後方互換性のエイリアス

# AI Bot がたまに会話に混ざるサブチャンネル ID のリスト（カンマ区切り設定も可）
OTHER_CHANNEL_IDS = [
    int(cid.strip())
    for cid in os.environ.get("OTHER_CHANNEL_IDS", "").split(",")
    if cid.strip() and cid.strip().isdigit()
]

# サブチャンネルでの発言頻度（何発言に1回反応するか。ランダムな最小・最大値）
# ※各キャラクター固有の頻度を設定する場合は直接数値を代入（例: 50 / 100）するか、
#   個別の環境変数を活用してください。
OTHER_CHANNEL_RANDOM_MIN = int(os.environ.get("OTHER_CHANNEL_RANDOM_MIN", "5"))
OTHER_CHANNEL_RANDOM_MAX = int(os.environ.get("OTHER_CHANNEL_RANDOM_MAX", "10"))
# クールダウン（最低不応期メッセージ数）および最大間隔（確定返信メッセージ数）
# ※上限到達で確実に返信させたい場合は、RANDOM_MAX と同じ値を設定してください
OTHER_CHANNEL_COOLDOWN_MESSAGES = int(os.environ.get("OTHER_CHANNEL_COOLDOWN_MESSAGES", "0"))
OTHER_CHANNEL_MAX_INTERVAL_MESSAGES = int(os.environ.get("OTHER_CHANNEL_MAX_INTERVAL_MESSAGES", "-1"))

# メッセージ作成中の入力中インジケータ（typing）表示の有効化
# false（デフォルト）の場合、文章作成中に入力中を出さず、最終文章が完成してから即座に出力（送信）する
DISCORD_TYPING_INDICATOR_ENABLED = os.environ.get("DISCORD_TYPING_INDICATOR_ENABLED", "false").lower() in ("1", "true", "yes", "on")

# チャット返信時の直接返信（message.reply）制御
# Bot宛てメンションまたはBotへの返信時に直接返信（インライン返信）を使うか
DIRECT_REPLY_ON_MENTION = os.environ.get("DIRECT_REPLY_ON_MENTION", "true").lower() in ("1", "true", "yes", "on")
# [非推奨・廃止] 通常会話における直接返信の発生確率（サイコロ抽選は廃止され、決定論的判定に移行しました）
DIRECT_REPLY_RATE = float(os.environ.get("DIRECT_REPLY_RATE", "0.0"))
# 対象メッセージがチャンネル最新メッセージから何通以上離れていたら直接返信にするか（デフォルト: 4）
REPLY_GAP_THRESHOLD = int(os.environ.get("REPLY_GAP_THRESHOLD", os.environ.get("DIRECT_REPLY_GAP_THRESHOLD", "4")))
# [互換用エイリアス]
DIRECT_REPLY_GAP_THRESHOLD = REPLY_GAP_THRESHOLD
# 対象メッセージからの経過時間が何秒以上なら直接返信にするか（デフォルト: 60秒 = 1分、遅延返信時のエアリプ禁止）
REPLY_ELAPSED_SEC_THRESHOLD = float(os.environ.get("REPLY_ELAPSED_SEC_THRESHOLD", "60.0"))
# 直前発言のすぐ真下（human_gap == 0）で直接返信へ切り替える経過時間閾値（デフォルト: 300秒 = 5分）
REPLY_GAP_ZERO_ELAPSED_SEC_THRESHOLD = float(os.environ.get("REPLY_GAP_ZERO_ELAPSED_SEC_THRESHOLD", "300.0"))
# メンション無しの Bot 返信継続かつ直下（human_gap == 0）の短文雑談で通常レスを許容するか
DIRECT_REPLY_IMMEDIATE_PLAIN_ENABLED = os.environ.get("DIRECT_REPLY_IMMEDIATE_PLAIN_ENABLED", "true").lower() in ("1", "true", "yes", "on")
# 上記で通常レスを許容する最大文字数（これを超える長文回答は直接返信を維持）
DIRECT_REPLY_IMMEDIATE_PLAIN_MAX_CHARS = int(os.environ.get("DIRECT_REPLY_IMMEDIATE_PLAIN_MAX_CHARS", "120"))
# 推論遅延によるステール（陳腐化）メッセージのドロップ閾値（秒）
STALE_REPLY_ELAPSED_THRESHOLD = float(os.environ.get("STALE_REPLY_ELAPSED_THRESHOLD", "120.0"))
# 推論遅延によるステール（陳腐化）判定の新規人間メッセージ挟まり件数
STALE_REPLY_GAP_THRESHOLD = int(os.environ.get("STALE_REPLY_GAP_THRESHOLD", "2"))
# 全ての発言を強制的に通常送信（channel.send）にするマスターフラグ
ALWAYS_CHANNEL_SEND = os.environ.get("ALWAYS_CHANNEL_SEND", "false").lower() in ("1", "true", "yes", "on")
# 全ての発言を強制的に直接返信（message.reply）にするマスターフラグ
ALWAYS_DIRECT_REPLY = os.environ.get("ALWAYS_DIRECT_REPLY", "false").lower() in ("1", "true", "yes", "on")



# ==============================================================================
# 2. LLM 推論・モデル設定 (Ollama / llama-server)
# ==============================================================================
# メイン会話モデル名
DEFAULT_MAIN_MODEL = os.environ.get("OLLAMA_MAIN_MODEL", "qwen2.5:7b")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", DEFAULT_MAIN_MODEL)

# 画像認識（Vision）対応モデル名
OLLAMA_VISION_MODEL = os.environ.get("OLLAMA_VISION_MODEL", "qwen3-vl:8b")

# モデル常駐保持時間 (秒。"-1" で常時VRAM常駐、"0" で都度解放、"120" で2分保持)
OLLAMA_MAIN_KEEP_ALIVE = os.environ.get("OLLAMA_MAIN_KEEP_ALIVE", "-1")

# Qwen3.6 などの推論（Reasoning）モデルの思考モード有効/無効
OLLAMA_MAIN_MODEL_THINK = os.environ.get("OLLAMA_MAIN_MODEL_THINK", "false").lower() in ("1", "true", "yes", "on")

# 返答生成時の最大トークン数 (思考モード使用時は長めに設定)
OLLAMA_REPLY_NUM_PREDICT = int(os.environ.get("OLLAMA_REPLY_NUM_PREDICT", "2048" if OLLAMA_MAIN_MODEL_THINK else "512"))


# ==============================================================================
# 3. キャラクター基本人格・口調設定
# ==============================================================================
# Botの表示名・呼称
OLLAMA_BOT_DISPLAY_NAME = os.environ.get("OLLAMA_BOT_DISPLAY_NAME", "AIアシスタント")

# 一人称 (例: "私", "僕", "おれ", "うち" など)
BOT_FIRST_PERSON = os.environ.get("BOT_FIRST_PERSON", "私")

# ユーザーから呼ばれる可能性のあるニックネーム・別名
BOT_ALIASES = tuple(
    v.strip()
    for v in os.environ.get("BOT_ALIASES", "アシスタント,AI,ロボ").split(",")
    if v.strip()
)

# ペルソナ口調マーカー（語尾・口癖。カンマ区切り。未指定時はデフォルトの9語）
# PERSONA_TONE_MARKERS = tuple(
#     v.strip()
#     for v in os.environ.get(
#         "PERSONA_TONE_MARKERS",
#         "んですよ,ですよ,ますよ,ですね,ますね,んです,ちゃい,ちゃう,ぴゃっ",
#     ).split(",")
#     if v.strip()
# )

# コアバリュー・性格・行動原則 (LLMのプロンプトに注入されます)
BOT_CORE_VALUES = os.environ.get(
    "BOT_CORE_VALUES",
    "親切、丁寧、好奇心旺盛、協調性、誠実さ、ユーモアへの理解",
)

# キャラクター逸脱時のリトライ指示文
# (AIが敬語に戻ったり、一人称が崩れた場合に再推論を促すシステムプロンプト)
OLLAMA_CHARACTER_DEVIATION_RETRY_INSTRUCTION = os.environ.get(
    "OLLAMA_CHARACTER_DEVIATION_RETRY_INSTRUCTION",
    "直前の出力は、キャラクター設定から逸脱した表現が含まれていたため却下されました。\n"
    "【厳守事項】\n"
    "1. 設定された一人称と口調を絶対に崩さないでください。\n"
    "2. メタ的な発言やAIであることの過剰な弁解を避け、自然な対話として返答してください。"
)

# 感情が激昂・動揺した場合でも守らせるキャラ崩れ防止ルール
OLLAMA_BREAK_CHARACTER_INSTRUCTION = os.environ.get(
    "OLLAMA_BREAK_CHARACTER_INSTRUCTION",
    "どんなに驚いたり困惑した場合でも、設定された一人称とキャラクター性を維持してください。"
)


# ==============================================================================
# 4. ユーザー関係値・所感 (Relationship & Thought)
# ==============================================================================
# 相手への親愛度・信頼度が低いときの対応制約
RELATIONSHIP_LOW_TRUST_CONSTRAINT = os.environ.get(
    "RELATIONSHIP_LOW_TRUST_CONSTRAINT",
    "- ※警戒度が高い相手であっても、暴言や無意味な罵倒は避け、少し距離を置いた丁寧な対応や軽い皮肉で表現してください。"
)

# ユーザーに対する内心の所感 (thought) を生成する際の指示
RELATIONSHIP_THOUGHT_SYSTEM_INSTRUCTION = os.environ.get(
    "RELATIONSHIP_THOUGHT_SYSTEM_INSTRUCTION",
    f"一人称は『{BOT_FIRST_PERSON}』です。相手との会話のノリや印象を、キャラクターらしい口調で1〜2文の内心メモとして表現してください。"
)

# 所感 (thought) 生成の具体例
RELATIONSHIP_THOUGHT_GOOD_EXAMPLES = (
    '{"thought": "気さくに話しかけてくれて話しやすい人だな。"}',
    '{"thought": "急に不思議な質問をしてきたから、少し様子を見よう。"}',
    '{"thought": "まだあまり会話していないので、どんな人かもう少し知りたいな。"}',
)


# ==============================================================================
# 5. 感情シミュレーション (Emotion Personality Weights)
# ==============================================================================
# キャラクターごとの各感情の生じやすさ・倍率 (標準: 1.00)
EMOTION_PERSONA_WEIGHT_JOY = float(os.environ.get("EMOTION_PERSONA_WEIGHT_JOY", "1.10"))          # 喜び・楽しさ
EMOTION_PERSONA_WEIGHT_ANTICIPATION = float(os.environ.get("EMOTION_PERSONA_WEIGHT_ANTICIPATION", "1.05")) # 期待・好奇心
EMOTION_PERSONA_WEIGHT_ANGER = float(os.environ.get("EMOTION_PERSONA_WEIGHT_ANGER", "0.80"))        # 怒り
EMOTION_PERSONA_WEIGHT_DISGUST = float(os.environ.get("EMOTION_PERSONA_WEIGHT_DISGUST", "0.70"))    # 嫌悪
EMOTION_PERSONA_WEIGHT_SADNESS = float(os.environ.get("EMOTION_PERSONA_WEIGHT_SADNESS", "0.85"))    # 悲しみ
EMOTION_PERSONA_WEIGHT_SURPRISE = float(os.environ.get("EMOTION_PERSONA_WEIGHT_SURPRISE", "1.10"))  # 驚き
EMOTION_PERSONA_WEIGHT_FEAR = float(os.environ.get("EMOTION_PERSONA_WEIGHT_FEAR", "0.80"))          # 不安・恐怖


# ==============================================================================
# 6. 自発発言（プロアクティブ発話）制御
# ==============================================================================
# 会話が途切れた際にBotが自発的に話題を振る機能の有効/無効
AGENT_PROACTIVE_POST_ENABLED = os.environ.get("AGENT_PROACTIVE_POST_ENABLED", "true").lower() in ("1", "true", "yes", "on")

# 人間の最後の発言から自発発言を許可する最小放置時間（秒。デフォルト45分: 2700）
AGENT_PROACTIVE_MIN_IDLE_SEC = float(os.environ.get("AGENT_PROACTIVE_MIN_IDLE_SEC", str(45 * 60)))

# 自発発言を行った後のクールダウン時間（秒。デフォルト3時間: 10800）
AGENT_PROACTIVE_COOLDOWN_SEC = float(os.environ.get("AGENT_PROACTIVE_COOLDOWN_SEC", str(3 * 60 * 60)))

# 自発発言をトリガーする退屈度閾値 (0.0〜1.0。低いと高頻度、高いと控えめ)
AGENT_BOREDOM_TRIGGER = float(os.environ.get("AGENT_BOREDOM_TRIGGER", "0.82"))


# ==============================================================================
# 7. 不明点調査・フォールバック応答
# ==============================================================================
# Web調査等を行っても分からなかった場合のフォールバック応答テンプレート
TOPIC_INVESTIGATION_UNKNOWN_FALLBACK_TEMPLATE = os.environ.get(
    "TOPIC_INVESTIGATION_UNKNOWN_FALLBACK_TEMPLATE",
    "ごめんなさい、{subject}については調べてみてもよく分かりませんでした。どんなものなんですか？"
)

TOPIC_INVESTIGATION_UNKNOWN_FALLBACK = os.environ.get(
    "TOPIC_INVESTIGATION_UNKNOWN_FALLBACK",
    "そのことについては、私にはちょっと分かりませんでした…！ どんなものなのか教えてもらえますか？"
)

# LLMエラー・タイムアウト時のフォールバック文言
OLLAMA_MODEL_TIMEOUT_FALLBACK = os.environ.get(
    "OLLAMA_MODEL_TIMEOUT_FALLBACK",
    "ごめんなさい、ちょっと考えがまとまりませんでした。もう一度話しかけてもらえますか？"
)
OLLAMA_NUM_CTX = int(os.environ.get("OLLAMA_NUM_CTX", "16384"))
REPLY_MODEL_TRANSIENT_RETRY_COUNT = int(os.environ.get("REPLY_MODEL_TRANSIENT_RETRY_COUNT", "2"))
REPLY_MODEL_TRANSIENT_RETRY_DELAY_SEC = float(os.environ.get("REPLY_MODEL_TRANSIENT_RETRY_DELAY_SEC", "1.5"))

OLLAMA_EMPTY_REPLY_FALLBACK = os.environ.get(
    "OLLAMA_EMPTY_REPLY_FALLBACK",
    "うまく返答できませんでした…！ もう一度言ってもらえますか？"
)

OLLAMA_PARROT_FALLBACK = os.environ.get(
    "OLLAMA_PARROT_FALLBACK",
    "ふふ、そのままオウム返しになっちゃいましたね。別の話題にしましょうか。"
)


# ==============================================================================
# 8. 天気予報応答テンプレート
# ==============================================================================
OLLAMA_WEATHER_REPLY_TEMPLATE = os.environ.get(
    "OLLAMA_WEATHER_REPLY_TEMPLATE",
    "{place}の{when}のお天気は{weather}ですね！ 最高気温は{max}℃、最低気温は{min}℃、降水確率は最大{rain}%の予報です。"
)


# ==============================================================================
# 9. 複数Bot並行稼働・記憶DB・状態分離設定
# ==============================================================================
# 複数Botを同一サーバーや同一VPS上で並行稼働させる場合、各コンフィグ名に応じて
# 感情状態・関係値・記憶DB・ペルソナ名前空間が自動的に分離されます。
# 個別に保存ファイル名や名前空間を固定したい場合は以下を明示的に設定してください。
#
# ペルソナ名前空間 (未設定時はコンフィグ名から自動導出: 例 'mybot')
# MEMORY_PERSONA_NAMESPACE = os.environ.get("MEMORY_PERSONA_NAMESPACE", "")
#
# 感情状態JSONファイル (未設定時は 'emotion_state_{config_name}.json' に自動分離)
# EMOTION_STATE_PATH = os.environ.get("EMOTION_STATE_PATH", "emotion_state_mybot.json")
#
# ユーザー関係値JSONファイル (未設定時は 'user_relationships_{config_name}.json' に自動分離)
# USER_RELATIONSHIPS_PATH = os.environ.get("USER_RELATIONSHIPS_PATH", "user_relationships_mybot.json")
#
# 記憶DBパス (未設定時は '/var/lib/ollama-bot/memory_{config_name}.db' に自動分離)
# MEMORY_DB_PATH = os.environ.get("MEMORY_DB_PATH", "/var/lib/ollama-bot/memory_mybot.db")


# ==============================================================================
# 10. ふたば（img2chan）投稿・引用使い分け設定
# ==============================================================================
# ふたば投稿の引用使い分けモード（"adaptive": 場面に応じて引用あり/なし使い分け、"always_quote": 旧強制引用）
HUTABA_QUOTE_MODE = os.environ.get("HUTABA_QUOTE_MODE", "adaptive").strip().lower()
# ふたば adaptive モードで直近末尾からの距離がこの件数未満（例: 最新レス直下）なら通常レス優先とする基準
HUTABA_QUOTE_MIN_GAP = int(os.environ.get("HUTABA_QUOTE_MIN_GAP", "2"))

