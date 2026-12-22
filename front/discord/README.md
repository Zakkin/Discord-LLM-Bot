# Front Discord (`front/discord/`)

Discord を操作するスクリプト群（Bot 本体・Cog・イベント処理・返信生成・コマンド UI）を格納するサブプロジェクトです。

## 構成
- `main.py` / `cog.py`: Discord Bot エントリポイントと `OllamaChatCog`
- `adapter.py`: `DiscordAdapter`（`discord.Message` ⇄ `FrontEvent` / `AgentTask`）
- `events.py` / `events_parts/` / `research_events.py`: イベント受信・優先度キュー・静穏時間・調査連携・バックグラウンドタスク起動管理（感情減衰・習慣学習・定期内省・ふたば自発巡回 `_img2chan_proactive_post_task` 等）。`events_parts/` には共通基底・純粋関数（`base.py`）、リアクション・権限・補助ループ・プロファイル同期（`reactions_and_profiles_mixin.py`）、受動記憶・感情更新（`passive_and_emotion_mixin.py`）、Prospective フォローアップループ（`prospective_mixin.py`）を段階分割配置
- `reply/`: 返信分類・通常返信・割り込み返信生成・ユーザー返信最優先譲歩（`_yield_to_user_replies`）・Harness² ランタイム接続（`harness_runtime.py`）。`reply_core.py` の口調マーカー正規化は `lib.text_utils.resolve_persona_tone_markers` へ統一（`_resolve_persona_tone_markers` 再エクスポート）、`reply_core_episode.py` のエピソード補助3メソッドは `harness.agent.memory_manager.post_reply_handler` へ委譲（§199 / 節92）
  - `reply/reply_core_sending_parts/`: `reply_core_sending.py` から段階分割した送信ゲート補助関数群（`gate_helpers.py`）および送信系 Mixin メソッド群（`sending_mixin.py`、§198 / 節91）
- `admin.py` / `harness_admin.py`: Bot稼働制御（`/bot`, `/bot_next_reply`, `!bot`）、Harness² 管理コマンド（`!bot harness`）、スラング辞書管理（`/slang`）
- `commands/`: 歌唱・20の扉・ウミガメのスープ・画像検索
- `lifecycle/`: モデル呼び出し・調査ライフサイクル
- `common/` / `utils.py`: Discord メッセージ・メディア・Bot 識別ヘルパー

## コマンド一覧
- **`/bot` (`start` / `stop` / `status`)**: Botの応答機能の起動・停止・ステータス確認（管理者専用操作あり）
- **`/bot_next_reply`**: 返信カウントを上限に引き上げ、次回レスへ確定即時返信（管理者専用）
- **`/slang` (`action:learn|show|list`, `term:<単語>`)**:
  - `learn`: 未知のスラングをWeb検索＆LLM構造化解析し、`memory.db` に自動判定・登録（管理者専用）
  - `show`: 登録済みスラングのカテゴリ、検索除外設定、固有名詞判定、意味、Botガイダンス注記をEmbed表示
  - `list`: 登録済みスラング辞書の一覧と総件数をEmbed表示
- **`/image_search` / アプリメニュー「画像検索」**:
  - 指定された添付画像、画像URL、またはチャンネル直近履歴（過去10件）/右クリック対象メッセージから画像URLを検出し、画像検索（Google Lens等）で調査した結果をEmbedで表示。
  - 検索結果Embedのフッターは特定キャラ名直書きではなく、設定（`OLLAMA_BOT_DISPLAY_NAME` / `BOT_FIRST_PERSON`）を動的に反映（例: `{名前}画像調査システム`、未設定時は `"画像調査システム"`）。
- **`!bot harness status|diff|approve|rollback|experiences`**:
  - `status`（既定）: 現行 `active` / `canary` / 最新 `candidate` オーバーレイ版・コンポーネント数・直近経験件数を表示
  - `diff [version]`: 指定版（省略時は最新 `candidate` → `canary`）と `active` の差分を表示（`diff_overlays` 利用、未導入時はキー別件数比較へフォールバック）
  - `approve [version] [--force]`: 管理者専用。`candidate` 版を `canary`（`--force` で `active`）へ昇格しオーバーレイキャッシュをクリア
  - `rollback`: 管理者専用。現行 `canary` / `active` を `rolled_back` にして親版へ復元（親なしは初期ベースへ復帰）＋キャッシュクリア
  - `experiences`: 直近 5 件の Harness² 経験（`verdict`, `domain`, `component`, `cue`, `lesson`）を表示
- **歌唱・ゲーム**: `/sing`（歌唱）, `/twenty_doors`（20の扉）, `/umigame`（ウミガメのスープ）

## 自律タスク・優先度連携
- `events.py` の `_ensure_background_tasks_started` により、`HUTABA_PROACTIVE_POST_ENABLED` に基づきふたば自発巡回タスク（`_img2chan_proactive_post_task`）が安全に起動管理されます。
- バックグラウンドタスク（ふたば自発巡回、前ターンの長期記憶抽出 `extract_and_store_memory`、関係性一言所感生成等）は、Discord ユーザー返信が推論中（`_active_user_reply_count > 0`）だけでなく、前処理（Web調査・文脈判定・事前分析）中（`_active_user_reply_turn_count > 0`）やキュー待機中（`not _reply_queue.empty()`）を含むビジー状態（`_is_user_reply_busy()`）の間、`_yield_to_user_replies` により安全に待機・譲歩し、Discord 返信を最優先するリソース競合制御を行います。
- `_yield_to_user_replies` 内では、完了イベント（`_user_reply_done_event`）がセット済みのままカウントが残る状況でもビジーループによるイベントループ占有（Discord Gateway Heartbeat 遮断）が発生しないよう、`event.is_set()` ガードと必須の協調スリープ（`await asyncio.sleep(0.2)`）を保証しています。また、キュー投入時、`_process_queued_message` の開始・終了、および各推論呼び出し（`_call_with_typing`, `_call_chat_with_typing`, `_discord_llm_chat`）において `_refresh_user_reply_done_event()` を呼び出し、未完了ターンやキュー待機メッセージがある場合に完了イベントを誤ってセットしないライフサイクルを統一しています。
- 会話履歴（`context_lines`）からの話者名抽出時に `[HH:MM]` や `[HH:MM:SS]` の先頭タイムスタンプを除去してから分割することで、話者名が `[22` などに誤分割される不具合を防止しています。
- Web調査判定（`reply_research_decider`）でモデルが返した検索クエリから、ユーザー発言本文に含まれていないロール名（`Assistant`, `User`, `System`, `Bot` 等）や対話相手の名前を自動除去し、検索クエリの汚染を防止しています（BAN-163, BAN-174）。

## 複数人雑談・Recency Bias 防止機構
- **親子関係・独立発言の構造化ラベル付け (`format_discord_context_line_with_relation` / `format_context_lines_with_relation_labels`)**:
  - `context_lines` の各行に `[>>ユーザー名 への返信]` または `[独立発言]` を明示し、複数人雑談での会話ツリーの混同を防止。
- **直前メッセージ境界ガード (`build_different_author_boundary_note` / `_apply_different_author_boundary_note`)**:
  - 返信対象の直前に無関係な別ユーザーの発言が挟まった場合、直前発言の語彙を引きずるRecency Biasを防ぐための境界注記をプロンプトへ注入。先行会話履歴（`prior_context_items`）がある場合は「直前の話題が今回の話題に繋がる」等のキメラ合成（無理な関連付け）を厳禁とし、直前発言より前の文脈の続きとして応答するよう指示。
- **System内心メモの除外とキャッシュ適正化 (`discord_helpers.py`)**:
  - 自発発言直後にキャッシュされる `role="system"`（`System: (内心のメモ: ...)`）は人間の発言ではないため、`build_different_author_boundary_note` および `_apply_different_author_boundary_note` において別ユーザーとして誤認されないようガードし、直前の実際の発話（人間またはBot）を参照。
  - `find_reply_parent_from_cache` においても親候補から `System` 内心メモを除外し、存在しない `target_message_id` が指定された場合は安全に `None` を返却。
  - `recent_context_items` では期限切れの `system` メモを `min_keep` で保持せず、有効期間内のSystemメモも最新の1件のみに限定して、数時間前の長大な内心メモによるプロンプト圧迫を防止。
- **話題切り出し短文の同一話者バースト連投集約 (`looks_like_incomplete_topic_opener` / `collect_same_author_burst_texts`)**:
  - 『〇〇さあ』『〇〇ってさ』『〇〇なんだけど』のような未完結な話題切り出し短文で返信トリガーが発火した際、直後に同一話者が連投したキャッシュ内の後続メッセージ（2行目・3行目等）を自動待機・回収して改行結合し、先走り返信や文脈切断を防止。
- **メタ無知表明サニタイズ (`looks_like_meta_ignorance_reply` / `sanitize_meta_ignorance_reply`)**:
  - 「置いてけぼりになっちゃいます」「急に言われても分からない」等のメタな無知・疎外感表明を検知し、等身大の共感・相槌へ自動置換。

## 返信生成パイプラインの安全・品質ガード一覧 (`reply_core.py`)
`_generate_normal_reply` では、LLMの生成テキスト送信前に以下の4段階バリデーションを順次適用します：
1. **意味検査（Semantic Guard）**: 危険・不適切・メタ発言・事実矛盾・行為者不一致および自己投影・疎外感の主語取り違え（`self_projection_risk` は汎用一人称に加え `BOT_FIRST_PERSON` / `bot_name` を動的解決し、`置いていかれ` 等の疎外感・孤立表現を含め会話履歴 `context_lines` 付きで `inspect_reply_semantics` へ回付し、`subject_swap` / `self_projection` / `incoherent` 検知時は専用再考注記で再生成）の遮断と再考リトライ（失敗時は絵文字フォールバック）
2. **固有名詞グラウンディング検査 (`find_ungrounded_person_names`)**: 会話文脈に存在しない架空人名・捏造比喩の検知・再考リトライ・文除去サニタイズ
3. **ペルソナ口調検査 (`find_persona_tone_loss`)**:
   - 語尾や一人称の喪失、掲示板常体、無個性な説明口調を検知。
   - 違反時は再考注記を付与して1回だけ再生成（`_call_reply_model_or_fallback`）。
   - 再生成でも回復しなかった場合は会話の停止を避けるため原文を採用し、警告ログ（`[PERSONA_TONE] 再生成でも口調が回復しなかったため原文を採用`）を記録。
   - 例外発生時も返信処理を継続（try/except）。
   - 設定: `DISCORD_PERSONA_TONE_CHECK_ENABLED`（既定: True）、`DISCORD_PERSONA_TONE_EXEMPT_MAX_CHARS`（既定: 20）、`BOT_FIRST_PERSON`、`PERSONA_TONE_MARKERS`（カンマ区切り文字列またはシーケンスでペルソナ語尾マーカーを指定。未指定時は既定マーカー。正規化は `lib.text_utils.resolve_persona_tone_markers` へ統一し `reply_core._resolve_persona_tone_markers` として再エクスポート）。
4. **短文化謝罪サニタイズ (`_sanitize_frustrated_apology`)**: ユーザーの苛立ち・訂正時における過剰謝罪や泥沼化の防止

## 返信生成パイプラインと VRAM 最適化（GPU / CPU オフロード制御）
- **メインモデル実行直前のユーティリティモデル自動解放 (`_call_reply_model_or_fallback`)**:
  - 事前分析（`middle-llm`）やWeb調査判定完了後、メインモデル呼び出し直前に `release_ollama_model` により `middle-llm` をアンロード。
  - Tesla T4 などの VRAM 16GB GPU環境において、複数モデルの同時滞留による VRAM 競合やメインモデルの CPU オフロード（70%）低速固定化を防止し、メインモデルが利用できる VRAM 空間（最大GPUオフロード）を確実に確保します。
- **タイムアウト例外の安全な処理とモデル解放 (`research_events.py`)**:
  - `ReplyModelTimeoutError` 発生時、例外ハンドラ内で確実に `_release_middle_model_if_needed()` を実行してからフォールバック返信を送信し、正常系の処理フローを阻害しない安全なライフサイクル制御を行います。
- **2段階Visionキャプション・パイプライン (`describe_images_with_vision_model` / `build_message_media_context`)**:
  - 画像添付時に返信生成モデル全体をVisionモデルに差し替えるのではなく、前処理として `describe_images_with_vision_model` により画像の説明・文字起こしのみを抽出し、直後に `release_ollama_model` でVisionモデルをGPU VRAMからアンロード。
  - キャプション抽出成功時はメインモデル（テキストLLM）に `images=[]` で画像解析テキスト（`analysis_text`）を渡すことで、メインモデルのペルソナや口調を維持したまま画像内容に即した返答を実現し、GPU VRAMの競合（CPUオフロード低速化）も防止します。
  - タイムアウト初期値はCold Start（モデルロード＋画像エンコード＋推論）に耐えられるよう `60.0` 秒（`OLLAMA_VISION_DESCRIBE_TIMEOUT_SEC`）に拡張され、KVキャッシュの確保負荷を最適化するためコンテキストサイズは `4096`（`OLLAMA_VISION_NUM_CTX`）に設定されています。
  - 万が一画像が残存した場合でも、`_call_model` で `VISION_PIPELINE_MODE == "caption_then_main"` かつ非Visionモデルなら画像を切り離してメインモデルを呼び出す多重防御を備えています。
- **直近文脈画像のオンデマンドキャプション注入 (`enrich_context_turns_with_image_captions` / `message_media.py`)**:
  - メモリ内限定（上限200件FIFO、再起動でクリア）のキャプションキャッシュ（`_image_caption_cache`）を保持。
  - トリガーメッセージ以外の直近ターンから `has_image=True` の最新ターンを1件特定し、キャッシュヒット時は行末に ` [画像内容: {200字切り詰め}]` を追加。
  - キャッシュミス時は `DISCORD_CONTEXT_IMAGE_CAPTION_ENABLED`（デフォルトTrue）有効時に限り、実メッセージから最初の画像1枚のみを `describe_images_with_vision_model` でキャプションし、キャッシュ保存＋行へ付与。
  - **1回の返信生成につき追加のビジョン呼び出しは最大1枚**: トリガー側に画像がある生成では文脈側のオンデマンドビジョン呼び出しをスキップし、GPU VRAMの載せ替え競合を完全に遮断。失敗時はすべて安全に握りつぶして通常の返信フローを継続。

## 返信先画像の自動解決と画像特定機能（User-First Resolution 連携）
- **リプライ先（reference）画像の自動フェッチ (`resolve_message_with_media`)**:
  - 画像付きメッセージに対して「これ誰？」「元ネタ教えて」等のテキスト単体リプライが送られた場合、返信元（`message.reference`）から画像を自動解決（キャッシュまたは `channel.fetch_message` による非同期取得）。Vision キャプション生成および外部画像検索への画像伝搬を可能にします。
- **User-First Resolution における画像検索バイパス保護**:
  - 画像検索リクエスト（`mode == "image_search"` または `image_search_request`）の場合、サーバーメンバー名（例: 『雑菌』さん）への単語一致があっても外部調査キャンセル（`BLOCKED`）をバイパスし、正常に画像検索（Google Lens等）を実行します。
- **画像検索・調査の構造化ロギング (`image_search.py`, `research_events.py`)**:
  - コマンド受付（`[IMAGE_SEARCH_CMD]`）、コンテキストメニュー呼び出し（`[IMAGE_SEARCH_MENU]`）、検索実行・結果（`[IMAGE_SEARCH_EXEC]`）、および返信リサーチ時解決（`[IMAGE_SEARCH_EVENT]`）の各フェーズで構造化ログを出力し、コンソールおよび `bot.log` での追跡性と結果表示の堅牢性を担保。
- **画像検索の刷新とビジョン関数配線 (`image_search.py`, `message_media.py`)**:
  - `ImageSearchToolAdapter.search_image_unified` にビジョン関数（`vision_describe`: `describe_image_for_identification` / `vision_verify`: `verify_image_candidates`）を配線。
  - レスポンス内の `candidates`（上位3件）を Embed の「候補・出典」フィールドに反映（一致マーク: `match`=✅, `partial`=❓、リンク・一致度表示）。
  - 推論完了後には `finally` で `release_ollama_model` により即座に GPU VRAM をアンロード（BAN-170準拠）。
- **言葉からの画像検索と客観採点機能 (`/image_find`, `image_find.py`)**:
  - 自然言語（「青髪ツインテールの少女」等）から画像を検索し、AIの目で選んで表示する新スラッシュコマンド `/image_find`。
  - 中位モデル（`middle-llm`）により Danbooru 英語タグを自動抽出し、`IMAGE_FIND_ALLOW_EXPLICIT=False` 時は `-rating:explicit` を強制付加して安全に検索。
  - 候補画像を非同期ダウンロード後、`score_image_candidates`（`OLLAMA_VISION_MODEL`）で希望クエリとの一致度を一括客観採点。
  - 基準点（`IMAGE_FIND_MIN_SCORE`、既定60点）以上の候補を最大5件、点数降順で Embed 表示。合格0件時は最高点1件を「一番近い候補（未確認）」として正直に報告。
- **相談・自己投影ミラーリング検知の動的Config化 (`research_events.py`)**:
  - 困りごとや意見募集に対する自己投影逃げ（「私も〜で困ったことあるんですよ」等）の検知において、特定キャラ名のハードコードを廃止。
  - 標準一人称（私、僕、俺、自分、うち等）に加えて `BOT_FIRST_PERSON` や `OLLAMA_BOT_DISPLAY_NAME` を動的に反映し、マルチペルソナ環境でも確実に自己投影逃げを検知・再生成リトライを実行。

## Web調査失敗時の会話フォールバックとコンテキストサニタイズ (`research_events.py`)
- **会話型質問へのLLMフォールバック制御**:
  - Web調査が HTTP 404 やタイムアウト等で失敗（不足）した場合でも、ユーザーが会話型の質問（「どんな内容だった？」等）をしている場合は、機械的な「404で取れなかった」定型文で会話を打ち切らず、手元の会話コンテキストを踏まえた通常LLM推論（キャラクターらしい自然な返答）へ安全にフォールバックします。
  - 明示的なURL調査命令（「URL」「リンク」「このサイト」「そのサイト」等）やURL単体投稿の場合は、引き続き失敗定型文を返します。
- **調査用コンテキストのサニタイズ (`_build_research_context_text`)**:
  - 調査用コンテキスト構築時に `System:` や `内心のメモ:` を含む行を除外し、内部情報や不要なURLの漏洩・誤検知を遮断します。

## ふたばスレッド調査連携（may.2chan.net 対応・複数URL先頭優先）(`research_events.py`)
- **`may.2chan.net` スレッドURL判定連携**:
  - `img.2chan.net` に加え、`may.2chan.net` のスレッドURL（`https://may.2chan.net/b/res/*.htm`）が入力された場合でも、調査判定で汎用ブラウザ読み（`browser_read_url`）への誤流出を防ぎ、確実に `img_thread` モードとして解決・整形返信します。
- **複数URL指定時の先頭1件限定処理**:
  - ユーザー入力やコンテキストに複数のスレッドURLや汎用URLが混在している場合、先頭の1件のみを抽出・正規化して調査クエリ（`query` / `target_url`）に設定し、意図しない後続URLの調査や混乱を防止します。
- **多重防御とモック完結設計**:
  - `_get_img2chan_helper` によるドメインヘルパー呼び出しと正規表現抽出のフォールバック機構を備え、他サブプロジェクトの作業状況に依存せず単体完結で安全に機能します。

## 返信送信モードと削除済みメッセージ破棄 (`reply_core.py`, `classifier.py`, `sending_mixin.py`)
- **直接リプライ vs 通常レス（エアリプ）の自然な使い分け (`classifier.py`, `sending_mixin.py` / §95)**:
  - 人間同士の Discord 会話作法に合わせ、`human_gap`（対象発言より後の人間発言件数。Bot 発言・`System:` 内心メモは除外）に応じて決定論的に使い分けます。判定理由は `[REPLY_MODE] direct=... reason=... gap=... elapsed=... is_direct=...` の `INFO` ログとして記録されます。
  - **`human_gap == 0`（直前発言のすぐ直下）**: 通常会話（`is_direct=False`）は疑問文・ツッコミ・推論遅延を含め通常レスを優先し、経過時間が `REPLY_GAP_ZERO_ELAPSED_SEC_THRESHOLD`（既定 `300.0` 秒）以上になった場合のみ直接リプライへ切り替えます。`is_direct=True` 時も、`DIRECT_REPLY_IMMEDIATE_PLAIN_ENABLED`（既定 `True`）有効かつメンション無しの Bot 返信継続（`reference` あり・`mentions` なし）かつ `DIRECT_REPLY_IMMEDIATE_PLAIN_MAX_CHARS`（既定 `120` 文字）以下の短文雑談は通常レスを許容します（明示メンション・長文回答・`gap >= 1` は直接リプライを維持）。
  - **`human_gap >= 1`（間に人間発言が 1 件以上挟まり）**: 経過時間 60 秒以上（`REPLY_ELAPSED_SEC_THRESHOLD`）・`REPLY_GAP_THRESHOLD`（既定 `4` 件）以上・`is_direct=True`・別ユーザー割り込み時は直接リプライを強制します。同一ユーザー連投のみの場合はトピック割り込み・指示代名詞キーワード不足・1対1対話スタンス（非質問感嘆「〜じゃないですか」「〜じゃないんですか」「〜くないですか」「！？」「？！」は除外）で細分化判定します。
  - **新規設定キー（未定義時は既定値を使用）**:
    - `REPLY_GAP_ZERO_ELAPSED_SEC_THRESHOLD`（`float`, 既定 `300.0`）: `human_gap == 0` 時に直接リプライへ切り替える経過秒数閾値
    - `DIRECT_REPLY_IMMEDIATE_PLAIN_ENABLED`（`bool`, 既定 `True`）: メンション無しの Bot 返信継続かつ `human_gap == 0` の短文雑談で通常レスを許容
    - `DIRECT_REPLY_IMMEDIATE_PLAIN_MAX_CHARS`（`int`, 既定 `120`）: 上記で通常レスを許容する最大文字数（超過する長文回答は直接リプライ維持）
- **ステール（陳腐化）返信判定の時系列後続カウント (`classifier.py`)**:
  - `_calculate_gap` / `_calculate_human_gap` はキャッシュ内インデックス差に加え、メッセージ ID およびタイムスタンプ（`created_at_ts`）による時系列後続カウント（`max` 採用、`collections.deque` スライス禁止維持）を併用します。キュー未登録または処理中盤でキャッシュ末尾へ遅延追記されたメッセージでも、120秒超かつ後続の人間メッセージ2件以上の自発返信を確実にドロップ（`is_stale_reply`）します。
- **削除済みメッセージへの返信破棄 (`_reply_to_message` / `_send_reply`)**:
  - 返信対象メッセージがユーザーにより削除済み（`discord.NotFound` または 50035 `Unknown message`）の場合、メンションでない返信（`is_direct=False`）はチャンネル通常投稿へ切り替えず安全に破棄（`ReplyTargetDeletedError` 送出・`_send_reply` は `return None`）します。本人が取り消した発言について公の場で言及するプライバシー侵害や会話の破綻を防止します。
  - メンション返信（`is_direct=True`）の場合は、ユーザーがBot宛てに明確に呼びかけた応答性を確保するため、従来どおりチャンネル通常投稿へ切り替えます。

## 調査判定の統合利用と感情・所感採点の間引き (`research_events.py`, `events.py`, `reply_core.py`)
- **調査判定の二重呼び出し解消**:
  - 事前分析（Pre-reply Analyzer）で生成された統合判定（`intent_info["research_decision"]`）が存在する場合、単独の `REPLY_RESEARCH_DECISION_MODEL` 呼び出しをバイパスして統合判定を採用し、推論遅延を削減。
  - `consultation_flag=True`（困りごと・意見募集）の場合は調査保護を優先し、統合判定による調査抑制を回避。未設定時は従来経路へ安全にフォールバック。
- **感情LLM採点の間引き制御とキュー滞留時の繰り越し（§216 / 計画書節97）**:
  - `EMOTION_LLM_SCORE_INTERVAL`（デフォルト3）および `EMOTION_LLM_SCORE_SKIP_PEAK`（デフォルト0.20）により、一定間隔かつピーク感情変化が閾値以上の場合のみ Phase 2 LLM アプレイザルを実行。それ以外は即時ヒューリスティック感情更新（Phase 1）のみで済ませ、不要なLLM推論を抑制。
  - 採点の番（`llm_scoring=True`）が返信キュー滞留（`_reply_queue.qsize() > 0`）でスキップされた場合は、チャンネル×発言者単位で `_emotion_score_carryover` に繰り越しを保持し（`TRACE emotion: scoring deferred by queue; carryover set ...`）、次以降のピーク閾値以上の発言でカウンタ条件を待たずに LLM 採点を予定する（`TRACE emotion: carryover scoring scheduled ...`）。実採点実行時に解除され、滞留が続いて同一キーで `EMOTION_LLM_SCORE_CARRYOVER_MAX_MESSAGES`（既定 `6`）発言を過ぎた場合は破棄する（`TRACE emotion: carryover discarded after max messages ...`）。
- **所感生成の間引き制御**:
  - 返信後の関係性一言所感生成（`_update_user_thought_async`）において、`BG_THOUGHT_UPDATE_INTERVAL`（デフォルト2）によるゲートを配備し、バックグラウンドLLM呼び出し量を半減。
- **ターン内LLM呼び出し量の可視化ログ (`[LLM_CALL_BUDGET]`)**:
  - 1ターンの返信処理完了時に、用途別LLM呼び出し回数を1行で出力（例: `[LLM_CALL_BUDGET] turn calls: analyzer=1 research_decision=0 emotion_score=0 main=1 memory=1 thought=0`）。

## 単一プロセス起動ロックのOS互換化 (`main.py`)
- **Unix / Windows 両対応の排他ロック**:
  - `tempfile.gettempdir()` によりOS標準の一時ディレクトリを取得し、`/tmp` 直書きによるWindows環境での起動不能を解消。
  - Unix環境では `fcntl.flock`、Windows環境では `msvcrt.locking` を用いて二重起動を確実に検知・遮断（終了コード1）。
  - 両モジュールが利用できない環境でも警告ログを出力しつつ正常起動を維持する安全なフォールバック機構を配備。

## 固有名詞グラウンディング検査と再考リトライ (`reply_core.py`)
- **会話履歴グラウンディング集合によるハルシネーション遮断**:
  - ユーザー発言、会話履歴、およびBot名から英数字・カタカナ・漢字トークンを走査して許可語彙集合（`allowed_context_terms`）を構築。
  - 会話文脈に存在しない外国人名（例: `アダム・リゲイ`）や、比喩構文（「〜の二番煎じ」「〜選手」「〜監督」等）と共起する架空人名の捏造ハルシネーションを返信生成パイプライン内で自動検知（`find_ungrounded_person_names`）。
- **再考注記付きリトライと文除去サニタイズ (`strip_ungrounded_person_sentences`)**:
  - 違反検知時は、会話文脈にない人物名を除去して描写のみで返信するよう命じる再考注記をプロンプト末尾に付加し、自動リトライを実行。
  - リトライ後も違反が残る場合は、`DISCORD_NAME_GROUNDING_STRIP_FALLBACK=True` により違反文のみを除去（`strip_ungrounded_person_sentences`）して残りの文章を安全に採用。
- **並行開発を担保する多重フォールバック**:
  - `harness.agent.prompt_parser` の実装が未完了な環境でも、ローカルフォールバック関数により単体でテスト・型検査および運用が100%完走できる設計。

## 自発発話と発話保存パイプラインにおける言及根拠メモ連携 (`reply_core_break.py`, `reply_core_sending.py`)
- **自己言及リコール向け言及根拠メモの保存連携**:
  - 自発投稿（Xタイムライン巡回等）の生成時、取得したタイムライン内容（`timeline_items`）の上位3件から出所メモ（作者名・冒頭文）を構築し、`runtime.utterance_reference_note` に保持。
  - メッセージ送信パイプライン（`_send_reply` ➜ `_store_bot_utterance`）を通じて `memory_store.add_bot_utterance` に `reference_note` を安全に引き渡し、後からの「さっき言ってたやつ何？」等の自己言及リコール質問に正確に応答できるように連携。
  - 呼び出し先が旧シグネチャの場合でも `TypeError` を安全に捕捉してフォールバックし、後方互換性と他サブプロジェクトとの並行開発性を担保。

## 行動ログ連携仕様と活動台帳記録 (`reply_core_sending.py`, `events.py`, `reply_core.py`, `reply_core_break.py`)
- **活動台帳への行動記録 (`add_bot_activity`)**:
  - `ACTIVITY_LOG_ENABLED`（既定: True）により制御され、Botが行ったDiscord上での活動（発言・リアクション）および外部観察（Xタイムライン）を横断台帳に記録。
  - **発言 (`kind="reply"`)**: 通常返信・自発投稿送信後、`summary`（最大400文字）および言及根拠メモ `detail`（最大80文字）を `front="discord"` として記録。
  - **相槌リアクション・感情リアクション・フォールバック絵文字 (`kind="reaction"`)**: 絵文字付与時に対象ユーザー名と発言内容（最大80文字に切り詰め）を `summary`（例: `{target_author}の発言『{target_content}』に{emoji}を付けた`）として記録。
  - **外部観察 (`front="x"`, `kind="observed"`)**: 自発投稿生成時に参照したXタイムライン投稿群（上位3件）をパイプ結合して記録。
  - **安全設計と例外非遮断**:
    - `memory_store` に `add_bot_activity` が存在しない場合や例外発生時は安全に握りつぶして debug ログ出力にとどめ、通常の返信送信やリアクション処理本体を絶対に阻害しない多重防御を徹底。

## 行為者取り違え防止・意味ガード拡張および出来事メモ連携 (`semantic_guard.py`, `reply_core_episode.py`, `reply_core_sending.py`, `reply_core.py`)
- **送信完了自発言の全文キャッシュ記録保証 (`reply_core_sending.py`, `reply_core_runtime.py`)**:
  - タイピング表示付き分割送信（`_split_reply_text`）が行われた場合でも、先頭チャンクの断片ではなく `raw_reply` の全文を `_append_sent_message(sent, full_text=raw_reply)` によりキャッシュ（`channel_context_cache`）に1アイテムとして記録。後続の文脈参照での順序混線や文脈分断を防止。
- **会話状態メモへの出来事メモ追加 (`reply_core_episode.py`)**:
  - `EVENT_MEMO_ENABLED=True` 有効時、4ターンに1度（`CONVERSATION_STATE_UPDATE_INTERVAL=4`）の更新タイミングに相乗りし、会話履歴から `recent_events`（最大5件、新しい順）を抽出して `conversation_states` テーブルに永続化。
  - スキーマ: `{"actor": "発言者名", "action": "したこと（短文）", "target": "相手または物", "at": "HH:MM"}`
  - 厳密化プロンプトにより、会話履歴に明記された行為者名のみを表記通りに記録し、未登場の第三者の捏造を防止。Bot自身の行為も actor を Bot名として記録可能。
  - 返信開始時にDBから事前ロードされ、`builder.py` を経由して【直近の出来事メモ（行為者と行動）】がプロンプトへ注入。
- **行為者照合（意味ガード拡張）による取り違え遮断 (`semantic_guard.py`, `reply_core.py`)**:
  - `ACTOR_CHECK_ENABLED=True` 有効時、`assess_reply_risk` により返信文中に会話履歴の第三者（`current_speaker` と `bot_name` を除く参加者）が含まれ、かつ過去の行為への帰属表現（`r"(?:に(?:奪わ|取ら|言わ|教え|もら|され)|が(?:持って|言っ|やっ|奪っ)た)"` 等）が含まれる場合、`actor_attribution_risk` として決定的トリガーを発火。
  - `inspect_reply_semantics` において直近10行の会話履歴と出来事メモを提示し、中位モデルで `actor_mismatch`（行為者の取り違え）を判定。
  - 違反検知時は出来事メモを引用した再考注記（「行為者は出来事メモの通りにすること。確信が持てない場合は行為者の名を出さずに出来事だけに触れること」）を付与して1回再生成。再生成後も解消しない場合は相槌リアクション（`fallback_emoji`）へ安全にフォールバック。
  - 通常ターン（トリガー不発火時）は会話履歴や出来事メモを検査器に渡さず、LLM呼び出し回数とレイテンシを最小化。

## 送信ゲートの決定的ガード拡張（他参加者発言重複・長文エッセイ防止 / §116）(`reply_core_sending.py`)
- **他参加者の直近発言収集 (`_find_recent_human_message_texts`)**:
  - 対象チャンネルの文脈キャッシュ（未取得時は `channel.history`）から、Bot 自身の発言および System 内部メモを除外した他参加者の発言本文を最大10件収集。
- **他参加者の発言との文単位重複ガード (`human_sentence_overlap`)**:
  - `REPLY_HUMAN_OVERLAP_GUARD_ENABLED`（既定 `True`）有効時、`run_semantic_send_gate` 内で `find_repeated_reply_sentence` を用いて候補本文と他参加者の直近発言を文単位で照合。語尾だけを変えた繰り返し等を検知した場合は `human_sentence_overlap` を理由に再生成を実行。
- **長文エッセイガード (`overlong_essay`)**:
  - `REPLY_OVERLONG_GUARD_ENABLED`（既定 `True`）有効時、候補本文が `REPLY_OVERLONG_GUARD_MAX_SENTENCES`（既定 `8`）文以上かつ `REPLY_OVERLONG_GUARD_MIN_CHARS`（既定 `500`）文字以上の場合を長文エッセイとみなして `overlong_essay` を理由に再生成を実行。再生成でも解消しない場合・予算超過時は既存の §87／§104 着地ラダーに従う。
- **短文の感想への理解否認応答ガード (`reply_denial_guard.py`, §192 / 節89)**:
  - `DENIAL_REPLY_GUARD_ENABLED`（既定 `True`）有効時、通常返信経路（`normal` / `reply`）で §191（`reaction_reply_hint.should_apply_reaction_reply_hint`）が短文の感想と判定した入力に対し、`contains_denial_reply_pattern` が理解否認・説明要求表現を検出した場合、§191 のヒントを含む再考注記を付けて1回だけ再生成する。再生成後も否認が残る場合やターン予算超過時は元の文をそのまま送る（fail-open、ログマーカー `[DENIAL_GUARD]`）。

## Harness² ランタイム接続（リプレイ収集・宣言的フック / 節90）(`reply/harness_runtime.py`, `harness_admin.py`)
- **リプレイケース収集 (`capture_discord_replay_case`)**:
  - `HARNESS_REPLAY_CAPTURE_ENABLED`（既定 `True`）および `ACTIVITY_LOG_ENABLED`（既定 `True`）有効時、送信ゲートの事故（`gate_incident` → `negative`）・意味検査通過（`gate_pass` → `positive`）および `record_reply_feedback`（`target_text` 非空かつ負信号 → `negative`、`positive` のみ → `positive`）の結果を `memory_store.add_harness_replay_case` へ fail-open で保存（`runtime.working_context` または `overlay_injector` キャッシュから `overlay_version` / `fired_skill_ids` を付与）。
- **宣言的フック接続 (`register_discord_overlay_hook`)**:
  - `REPLY_PRE_SEND` へ `overlay_declarative_hooks`（`order=120`、`allow_block=False`、同期キャッシュ参照のみ・DB I/O なし）を fail-open で登録。
- **管理コマンド (`harness_admin.py`, `admin.py`)**:
  - `!bot harness` テキストコマンドから `status` / `diff` / `approve` / `rollback` / `experiences` を実行可能（変更系操作は `is_bot_admin_user` による管理者限定）。

## テスト・実 LLM 疎通テスト (`tests/test_live_llm_discord.py`)
- **モック単体テスト・型検査（リポジトリルートから実行）**:
  ```bash
  PYTHONPATH=mock_libs:. pytest --import-mode=importlib front/discord/tests ollama_bot/tests/test_reply_classifier.py
  PYTHONPATH=mock_libs:. mypy --config-file mypy.ini front/discord
  ```
- **実 LLM 疎通テスト (`front/discord/tests/test_live_llm_discord.py`)**:
  - `@pytest.mark.live_llm` と環境変数 `LIVE_LLM_TEST=1` で通常モックテストから分離されており、`LIVE_LLM_TEST=1` 未指定時は自動スキップされます。
  - `mock_libs` を外して実環境の `aiohttp` を読み込み（冒頭で `"mock_libs" not in aiohttp.__file__` を検証）、Discord オブジェクトは `SimpleNamespace`/`AsyncMock`・DB 不使用（Discord 実送信・本番 DB 変更なし）のまま、実稼働 LLM（`OLLAMA_BASE_URL` / `OLLAMA_MODEL` / `OLLAMA_MIDDLE_MODEL` 等）に対して以下 3 点を検証します：
    1. `ollama_bot.common.ollama_helpers.call_ollama` による短文通常返信生成と `sanitize_generated_reply` 通過
    2. `front.discord.reply.reply_core_sending.run_semantic_send_gate`（実 LLM の `inspect_reply_semantics` 呼び出し含む）が例外なく `(text, action)` を返すこと
    3. `test_live_llm_reply_mode_natural_switching` による実 LLM 応答の直接リプライ vs 通常レス使い分け（`gap == 0` 通常レス、別ユーザー割り込み時直接リプライ、メンション無しリプライ継続の短文通常レス）
  - 実行コマンド（リポジトリルートから実行）:
    ```bash
    PYTHONPATH=. LIVE_LLM_TEST=1 pytest -v --noconftest -o pythonpath=. -m live_llm front/discord/tests/test_live_llm_discord.py
    ```

