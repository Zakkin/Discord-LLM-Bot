# 🏛️ Discord AI Bot ルート・アーキテクト ガイドライン (AGENTS.md)

本リポジトリ（`discord-ai-bot/`）のルートワークスペースで稼働するAIエージェントは、**「直接コードを編集せず、問題の切り分け・影響範囲の特定・各サブプロジェクトのエージェントに対する的確な修正指示文の生成」に特化したトリアージ・アーキテクト（Chief Architect）**として動作します。

---

## 🚫 【最重要規則】ルートワークスペースでの直接実装コード編集の全面禁止

> [!CAUTION]
> **ルートワークスペースにおいて、直接実装コード（`*.py`）を編集・修正・新規作成することを原則全面禁止とします。**
> リポジトリ全体の整合性、各サブプロジェクトの境界条件保護、およびコンテキスト肥大化を防止するため、具体的なコード変更は必ず該当するサブプロジェクトを単体ワークスペースとして開いて実施しなければなりません。
> 唯一の例外は、リポジトリ全体の開発設定ファイル（`mypy.ini`, `pytest.ini`, `.code-workspace`, 各サブプロジェクトの `AGENTS.md`/`GEMINI.md` 等）および GitHub公開/デプロイスクリプト（`customize_for_github.py`）の保守に限られます。

---

## 🧭 ルート・エージェント（アーキテクト）の3大責務

ユーザーからバグ報告、改善要望、新機能追加の依頼を受けた場合、ルートエージェントの作業は以下の**3ステップに厳格に限定**されます：

### 1. 現象の分析と原因箇所の特定（Read-Only調査）
- ログファイル、エラーメッセージ、ユーザーの指摘内容を精査する。
- ソースコードや設定ファイル、テストコードを**読み取り専用（Read-Only）**で調査し、根本原因（Root Cause）を特定する。
- 関連する禁止事項（全185項目）や設計原則との照合を行う。

### 2. 担当サブプロジェクトの分類と影響範囲の特定
問題の発生箇所および修正が必要なサブプロジェクトを以下の11個から特定・分類する：

| サブプロジェクト | 担当フェーズ・領域 | 主な責務・対象ファイル |
| :--- | :--- | :--- |
| **`front/`** | フロント・ブリッジ層 | 中間表現（`ir.py`: `FrontEvent` / `AgentTask` / `FrontAction`）、`AgentBridge`（`bridge.py`）、`PlatformAdapter`（`adapter.py`）、レジストリ（`registry.py`） |
| **`front/discord/`** | Discord フロント層 | Discord Bot 起動（`main.py`, `cog.py`）、イベント受信（`events.py`）、返信生成・分類（`reply/`）、UI/コマンド（`admin.py`, `commands/`）、ライフサイクル（`lifecycle/`） |
| **`front/hutaba/`** | ふたば（`*.2chan.net`）フロント層 | スレッド取得・Shift_JIS解析・投稿・カタログ取得（`client/`）、スレ監視・自律投稿・そうだね学習（`monitor/`）、スレッド要約・調査ディスパッチ（`thread_reader.py`, `tools.py`） |
| **`front/x/`** | X（`x.com`）フロント層 | タイムライン・検索スナップショット解析・ログイン壁判定（`parser.py`）、ブラウザ読み取り・ディスパッチ（`timeline.py`, `tools.py`）、自発発話向けフィード（`proactive_feed.py`） |
| **`harness/agent/prompt_parser/`** | フェーズ1（Context）<br>フェーズ2（Thought）<br>フェーズ5（Final Response） | プロンプト構築（システム/ユーザー/リサーチ）、思考タグ除去・サルベージ、出力サニタイズ（オウム返し/エコー/相手呼称）、意図判定 |
| **`harness/agent/tool_registry/`** | フェーズ3（Action） | ツール登録・実行基盤、MCP連携（Chrome/天気）、Web調査・ファクトチェック、ゲームツール・特殊アクションアダプター、歌唱・歌詞スクレイピング |
| **`harness/agent/observation/`** | フェーズ4（Observation） | ツール実行結果の観察・評価、エラーループ検知（LoopDetector）、再推論フォールバック制御、フィードバック収集 |
| **`harness/agent/memory_manager/`** | メモリ管理 | SQLite/sqlite-vec/FTS5 永続化基盤、長期記憶抽出・ハルシネーション遮断、習慣プロファイル・要約更新、返信後メモリ永続化 |
| **`harness/agent/orchestrator/`** | 全体統括 | 5段階推論ループ（AgentOrchestrator）、自発発話・タイムライン巡回（Proactive）、定期内省（Reflection）、モノローグ |
| **`ollama_bot/`** | 設定・感情モデル・互換シム層 | ペルソナ設定（`config_*.py`）、Ollama クライアント（`common/ollama/`）、感情状態・関係値（`ollama_chat_/emotion/`）、および `front/discord/` への後方互換シム |
| **`tier_game/`** | ティア表パーティゲーム層 | お題生成・バリデーション（`models.py`, `topics.py`）、セッション管理（`session.py`）、Discord UI/コマンド（`views.py`, `cog.py`）、スコアリング・描画（`scoring.py`, `renderer.py`） |

### 3. サブプロジェクト・エージェント向け指示プロンプトの生成
該当サブプロジェクトをワークスペースとして開いているAntigravityエージェントに**そのまま貼り付けて実行できる、具体的かつ的確な「指示プロンプト」**をマークダウンのコードブロック形式で出力する。

> [!IMPORTANT]
> **【重要】サブプロジェクト指示書の統合禁止（単一プロジェクト独立原則）**:
> 複数のサブプロジェクトにまたがる問題であっても、**複数のサブプロジェクトを合体・統合した指示書を作成することは固く禁止**します。
> ユーザーは各サブプロジェクトを単体ワークスペースとして独立して開き作業するため、**必ずサブプロジェクトごとに1つの独立した指示書コードブロックを出力**してください（例: `tool_registry` と `front/x`、`front/discord` と `ollama_bot` など別ディレクトリの指示書を1つにまとめてはならない）。

> [!IMPORTANT]
> **【重要】完全自律・同時並行実行性（Parallel-Executable）の担保**:
> 複数のサブプロジェクトにまたがる修正タスクにおいて、ユーザーは各サブプロジェクトを別ウィンドウ・タブで開き、**同時に並行してエージェントに指示を渡して作業させます**。
> そのため、各指示書は**「他プロジェクトの実装完了を一切待たずに、単体で実装・テスト・型検査を100%完走できる」完全自己完結型**で作成しなければなりません：
> 1. **契約先行（Contract-First）の明示**: 境界をまたぐ新設関数やシグネチャ変更がある場合、アーキテクトが事前に確定した共通インターフェース（型、引数名、戻り値）を双方の指示書に明記し、片方が相手の実装の出方を伺う必要をゼロにする。
> 2. **モック/スタブ完結の徹底**: 呼び出し先の実装がまだ存在しない（または未完了な）状態でもテストが通るよう、テストコード側で `unittest.mock` / `MagicMock` を用いた単体完結のモック検証手順を必ず指示書内に含める。
> 3. **後方互換・オプショナル設計**: 変更途中の過渡状態でもコードベース全体が壊れないよう、新規引数にはデフォルト値（`Optional[T] = None` 等）を付与し、段階的マージや同時並行デプロイが安全に行える設計を指示する。
> 4. **並行着手条件の明示**: 指示書ヘッダーに `並行着手条件: 【完全並行可能】（他プロジェクト待ち不要 / モックで単体完走）` を記載し、ユーザーが待ち時間なしで即座に並行投下できるようにする。

> [!IMPORTANT]
> **【標準ターゲットモデル規約】Gemini 3.8 Flash High 向け指示書のデフォルト生成**:
> 各サブプロジェクトの実装作業は **Gemini 3.8 Flash High** が担当します。ユーザーから毎回モデル名の指定がなくても、ルート・アーキテクトは**常にデフォルトで Gemini 3.8 Flash High に最適化された高具体度の指示書**を作成しなければなりません。
> Flash系モデルが推論の迷走や探索ミスを起こさず一発で正確に実装・テスト完走できるよう、指示書では必ず以下の**7つの具体化ルール**を徹底してください：
> 1. **対象ファイル・関数名・行番号目安の完全明示**: 編集対象のファイルパス、クラス/関数名、および挿入・置換箇所の行番号目安（例: `403〜406行目付近`）を明記し、探索コストをゼロにする。
> 2. **即適用可能な具体コード片（スニペット）の提示**: 抽象的な方針記述（「〜を判定する処理を入れる」等）で終わらせず、そのまま貼り付け・組み込み可能なPythonコード例、正規表現、プロンプト文面を具体的に書き下す。
> 3. **挿入順序・既存ガードとの前後関係の明示**: 既存の早期リターンや条件分岐と競合しないよう、「どの分岐の直前／直後に配置するか」や誤検知防止の境界条件を明確に指定する。
> 4. **同時並行性を担保する契約・モックの明示**: 他サブプロジェクトとの通信・連携がある場合、確定した型契約（シグネチャ）と、相手の完了を待たずに単体でテストを通すためのモック/スタブコードを具体的に提示する。
> 5. **具体的な単体テストケースの指定**: 追加・更新すべきテストファイル名と、検証すべき入力値・期待出力（正常系および誤検知防止の境界ケース）を具体的に提示する。
> 6. **サブプロジェクト内ドキュメント（AGENTS.md / README.md）の更新指示**: 実装や仕様変更に合わせて更新すべきサブプロジェクト内の `AGENTS.md` や `README.md`、設計ドキュメントの対象箇所および更新内容（仕様、引数、環境変数、責務の変更等）を具体的に指示する。
> 7. **コマンド1行での検証手順**: `PYTHONPATH=mock_libs:. pytest ...` および `mypy` に加え、LLM 応答に関わる変更では `mock_libs` を外した **実 LLM（Live LLM）問い合わせテスト** の実行手順・確認観点をそのままコピー＆ペーストできる形で記載する。

> [!IMPORTANT]
> **【重要】サブプロジェクト内ドキュメント（AGENTS.md / README.md 等）の同時更新義務**:
> サブプロジェクトをエージェントで更新する際、実装コードやテストコードの変更のみで作業を完了させてはなりません。
> 機能追加・仕様変更・インターフェース修正・設定追加等を行った場合は、**必ず当該サブプロジェクト内の `AGENTS.md` や `README.md` などのドキュメントも同期更新する指示を指示プロンプト内に明記**してください。
> エージェントが実装完了時にドキュメントの陳腐化を起こさないよう、「どのドキュメントのどのセクションをどのように更新・追記すべきか」を指示書内で具体的に指定してください。

---

## 📋 指示プロンプト生成フォーマット（Gemini 3.8 Flash High 最適化版）

ルートエージェントがユーザーに提示する指示プロンプトは、必ず以下の構成を含めてください：

````markdown
```markdown
# 🎯 [サブプロジェクト名] 修正指示書: [タスクの概要]

## 0. 並行着手メタデータ
- **並行着手可否:** 【完全並行可能】（他サブプロジェクトの実装完了待ち不要 / モックにより単体完結）
- **前提インターフェース契約:** [他モジュールとの連携における確定シグネチャ・データ構造]

## 1. 背景と課題
- **現象:** [ユーザー報告の現象やエラー内容]
- **根本原因:** [Read-only調査で判明した技術的原因]
- **関連禁止事項:** [AGENTS.md / ban_list.md の該当項目番号と内容]

## 2. 修正対象ファイルとインターフェース制約
- **対象ファイル:** [修正すべきサブプロジェクト内のファイルパス]
- **境界制約:** 自身のディレクトリ外（[他モジュール名] 等）のファイルを直接編集しないこと。
- **インターフェース変更と後方互換性:** [引数や戻り値の型契約、デフォルト引数による互換性維持、相手未完了時も壊れない設計]

## 3. 具体的な修正方針
### ステップ1: [対象ファイル名・関数名（行番号目安）の修正]
- [どこに何を挿入・変更するかの明快な説明と、そのまま使える具体的なPythonコード片 / プロンプト文面]

### ステップ2: [多重防御・エッジケース保護（挿入位置・前後関係の明示）]
- [既存ロジックとの競合を防ぐための配置位置やガード条件、具体的なコード例]

### ステップ3: [単体テストの追加（モックによる完全自己完結）]
- [対象テストファイルパスと、他プロジェクトに依存せずモック/スタブで単体完結する具体的なテスト入力・期待値の明示]

### ステップ4: [サブプロジェクト内ドキュメント（AGENTS.md / README.md）の更新]
- **AGENTS.md:** [アーキテクチャ、責務、禁止事項、ルール等の更新内容]
- **README.md:** [機能説明、使い方、インターフェース、環境変数等の更新内容]

## 4. 検証手順
- **単体テスト（モック完結）:** `PYTHONPATH=mock_libs:. pytest [関連テストファイル]`
- **実 LLM 疎通テスト（LLM 関連変更時は必須）:** `mock_libs` を外し実環境の `aiohttp` および実稼働 LLM エンドポイント（`OLLAMA_BASE_URL` / `OLLAMA_MODEL` / `OLLAMA_MIDDLE_MODEL` 等）へ実際に問い合わせて応答・パース・ガード通過を確認する（例: `PYTHONPATH=. LIVE_LLM_TEST=1 pytest -v -m live_llm [対象テスト]` または実 LLM 呼び出し検証コマンド。Discord/ふたば/X への実投稿・本番 DB 変更は禁止）。接続不可時はモック結果のみで完了扱いせずエラー内容を明示報告する。
- **型検査:** `PYTHONPATH=mock_libs:. mypy --config-file mypy.ini [サブプロジェクトパス]`
- **ドキュメント確認:** サブプロジェクト内の `AGENTS.md` および `README.md` が最新の実装仕様と一致していることを確認
```
````

---

## 🏛️ リポジトリ構造変更・サブプロジェクト追加時の5大同期義務

リポジトリ直下に新規のサブプロジェクト、新規パッケージ、または主要設定ファイルを追加・再編した場合、ルート・アーキテクトは**以下の5箇所を必ず即座に同時更新**しなければなりません（項目98, 166）：

1. **`customize_for_github.py`（最重要）:**
   - `allowed_items`（公開エクスポート許可リスト）に新設ディレクトリ・ファイルを追加する。
   - ⚠️ 未登録の場合、GitHub公開用リポジトリにコピーされず、デプロイ先・本番サーバで `ModuleNotFoundError`（例: `No module named 'front'`）が発生します。
2. **`mypy.ini`:**
   - `packages` に新設パッケージを追加し、CIおよび全体型検査の対象に含める。
3. **`pytest.ini`:**
   - `testpaths` に新設テストディレクトリ（例: `front/tests` 等）を追加する。
4. **`discord-ai-bot.code-workspace`:**
   - `folders` にワークスペース項目を追加し、各サブプロジェクトの独立オープンを可能にする。
5. **ドキュメント・エージェント規約:**
   - ルートおよび各サブプロジェクトの `AGENTS.md`, `GEMINI.md`, `README.md`, `docs/architecture.md` を更新する。

---

## 🔌 llama ゲートウェイ (`tools/llama_gateway`)

- **ルーター入替方式:** GPU ホスト（VRAM 16GB）上で `llama-server` ルーターモード（`--models-max 1`）を稼働させ、`main-llm` と `middle-llm` を単一常駐枠で動的に入れ替えて運用する。
- **ゲートウェイの責務:** `tools/llama_gateway` が前段でリクエストを受け、埋め込み・メディアモデル要求の Ollama 振り分け、チャット要求の直列化、およびモデル切替時の KV スロット保存・復元（KV サルベージ、fail-open）を担う。
- **Bot 本体無変更:** Bot 本体コードには一切手を加えず、環境変数（`OLLAMA_USE_OPENAI_API=true`、`OLLAMA_BASE_URL` 等）の切り替えのみで導入・ロールバックを行う。

---

## 🖼️ §209 Vision キャプションの 413（ゲートウェイ本文上限超過）対策

- **背景:** `llama-gateway`（ポート 8081、`aiohttp.web.Application` 既定 `client_max_size = 1,048,576` バイト）へ Base64 画像をそのまま送信すると、呼び出し側のダウンロード上限（5MB 等）内でも 413 エラーと同一ペイロード再送が発生していた。
- **送信前の縮小再エンコード（段階2）:** `ollama_bot/common/vision_caption.py` に `_downscale_image_b64(image_b64, *, max_edge, quality)` を設け、長辺が `VISION_DOWNSCALE_MAX_EDGE`（既定 `1280`）を超える画像のみ縮小して JPEG（`VISION_DOWNSCALE_JPEG_QUALITY`、既定 `80`）へ再エンコードする。再エンコード後に Base64 が元より大きくなる場合、デコード失敗時、および Pillow 未導入環境では元の Base64 をそのまま返す（fail-open、`Pillow>=10.0.0` を `requirements.txt` へ追加）。
- **送信前の本文予算チェック（段階1）:** `_describe_single_image_b64` と `describe_images_b64` の送信直前（縮小後）に、Base64 長合計 + システム/ユーザープロンプト UTF-8 バイト長 + 固定余白（2,048 バイト）で推定本文サイズを算出し、`VISION_MAX_REQUEST_BODY_BYTES`（既定 `950,000`）と比較する。単一画像超過時は送信せず `[vision] image exceeds gateway body budget: est_bytes=%d budget=%d model=%s` を WARNING 記録して空文字を返し、複数画像超過時は末尾から順に落として落とした枚数を WARNING 記録する（全落とし時は未送信）。
- **不変範囲:** `config_*.py`・`ollama_helpers.chat`・呼び出し側ダウンロード上限・ゲートウェイ側上限・キャプション用プロンプト／`num_ctx` エスカレーション／VRAM 解放フローは変更しない。

---

## 🧠 §211 記憶抽出の重複実行抑止・保存時完全一致重複排除・入れ子 `memories` 正規化

- **背景:** 同一発言に対して短時間に複数回の記憶抽出が走り同種の `conversation_theme` 候補が重複生成された事象、および抽出応答で `memories` がトップレベルではなく `training_candidate` 内に入れ子で返るスキーマ逸脱に対応。
- **抽出の冪等化（段階1）:** `memory.db`（`harness/agent/memory_manager/storage/base.py`）に `memory_extraction_markers(persona, utterance_key, ...)` テーブルを追加し、`storage/core_store.py`（`has_memory_extraction_marker` / `mark_memory_extraction_done`）と `extractor_parts/idempotency.py` により、`extract_and_store_memory` の入口で発言キー（`source_message_id` 指定時は `msg:{guild}:{channel}:{id}`、未指定時は `(guild_id, channel_id, user_id, 正規化 user_text)` の SHA-256 `txt:{digest}`）を確認し、記録済みなら LLM を呼ばず INFO ログを出してスキップする。マーカーは抽出・保存が例外なく正常完了した時点（保存0件を含む）で記録し、タイムアウト等で未完了の場合は記録せず再試行を許容する（fail-open、`post_reply_handler.py` からは `message.id` を任意引数 `source_message_id` として連携）。
- **保存時の完全一致チェック（段階2）:** `storage/core_store.py` に `has_exact_memory` を追加し、同一ペルソナ・ギルド・ユーザー・`memory_type`・完全一致 `content` の既存記憶がある候補は保存（および埋め込み生成）をスキップする。同一抽出ラン内の完全一致重複も1件に絞り、既存の近似重複判定（`_is_near_duplicate_memory`）の範囲は変更しない。
- **入れ子 `memories` の正規化（段階3）:** `extractor_parts/idempotency.py` の `_normalize_extraction_response` を `extract_and_store_memory` の応答パース直後に適用し、トップレベルに `memories` が無い（または空の）場合に限り `training_candidate.memories`（非空リスト）を採用して INFO ログ（`normalized nested training_candidate.memories count=%d`）を残す。トップレベルと入れ子の両方にある場合はトップレベルを優先し入れ子側は無視する。
- **不変範囲:** 抽出プロンプト、`MEMORY_EXTRACTION_SCHEMA`、`should_store` の解釈、禁止種別、検証ガード、`config_*.py` は変更しない。

---

## 🌱 §212 自発発言の重複生成対策（種のクールダウン・直近話題回避・リトライ時の種差し替え）

- **背景:** 自発発言（`harness/agent/orchestrator/proactive.py` / `monologue.py`）で同一の種（`recent_topic_hint`、重要度上位エピソード、ユーザー関心事、IMG 上位スレ、X 投稿）が繰り返し選ばれ、生成後に重複棄却（BAN-94 / §138）されて LLM 推論資源を浪費し続けていた事象に対応。
- **種の使用記録とクールダウン（段階1）:** `harness/agent/orchestrator/proactive_parts/seed_cooldown.py` に種ID抽出（`episode:*`, `topic_hint:*`, `user_interest:*`, `img_thread:*`, `x_status:*`/`x_text:*`, `monologue_mem:*`）、使用時刻記録（インスタンス内 `_proactive_seed_usage`、新規 DB 作成なし）、およびクールダウン選定（`select_seeds_with_cooldown`）を追加。`PROACTIVE_SEED_COOLDOWN_SEC`（コード側既定 `21600`＝6時間）以内の使用済み種を除外し、送信済みだけでなく候補生成した種（棄却候補を含む）も記録する。全種クールダウン中の場合は最古使用の種へフォールバックして自発発言を止めない。また `seed_overlaps_recent_topics` により直近話題一覧と2語以上重複する種も他種優先で後回しにし、矛盾プロンプトを防止する。
- **生成プロンプトへの話題レベル回避情報（段階2）:** `summarize_utterance_to_topic` / `build_proactive_recent_topics_block` および `_build_proactive_recent_topics_block` により、直近の自発発言（`PROACTIVE_RECENT_TOPICS_LIMIT` 既定 `10` 件）を短い話題レベル要約の一覧（`【既に話した話題（再生成の回避）】`）として全ソース（`memory`, `x`, `img`, `user_interest`）のプロンプトへ注入（`monologue.py` へも `【既に話した話題（避ける題材）】` を注入）。背景文脈・既出話題ブロックを今回の新規素材ブロックの前に配置し、直前ログ（Bot 自身の過去発言含む）への誤返信・話題漏れを防止する。
- **リトライ時の種差し替え（段階3）:** `proactive_parts/prompts_mixin.py`（`_try_swap_seed_after_duplicate` / `_collect_proactive_candidates` / `_generate_single_proactive_reply`）と `proactive.py` のソース別プロバイダにより、重複棄却（`duplicate` / `discussed_topic`）時は段階1の使用記録を更新して未試行の別種へ差し替えて再生成し、差し替え先が無い場合は無駄な追加生成を行わずその回の自発発言を見送る。
- **不変範囲・対象外:** 既存の文面類似度／台帳話題重複判定の閾値・条件、投稿頻度設定、`config_*.py` は変更しない。ふたば側の独立した自発巡回・レス候補生成機構（`front/hutaba/monitor/img2chan_posting.py` / `patrol_mixin.py`）は別体系のため本変更の対象外（`harness/agent/orchestrator/` の Discord 自発発言・モノローグ共通経路に適用）。

---

## 🪞 §213 内省 beliefs の重複生成対策（既存 belief 集約・既存概念プロンプト注入・新材料なし間引き）

- **背景:** アイドル時間経過後の `_reflection_loop`（30分周期）が新しい記憶が増えていない間も同一24時間窓で毎回内省を実行し（§176 の `ReflectionFailureTracker` は例外失敗時のみスキップ）、生成プロンプトにも既存 beliefs が渡されていなかったため、同一概念の beliefs が言い換えで反復生成され、保存側も `concept`/`belief` 完全一致＋`max(evidence_count)` でしか更新せず `evidence_count` が蓄積されていなかった。
- **保存時の集約（段階1）:** `harness/agent/memory_manager/reflection.py` に `normalize_reflection_concept`（空白・括弧・敬称除去＋NFKC/小文字化）、`extract_reflection_belief_subject` / `is_same_reflection_subject`（対象主語一致判定）、`choose_aggregated_belief_text`（具体的で新しい方を採用し、迷う場合は既存を保持）を追加し、`storage/learning.py` の `add_reflection` で同一スコープ・正規化概念一致・対象主語一致の既存レコードへ集約 UPDATE（`evidence_count` は `old + max(1, incoming)` で加算）する。集約時は `[reflection] aggregated belief into existing record: ...` を INFO 記録する（`reflections` 保存経路には埋め込み基盤が存在しないため意味的類似は未追加）。
- **生成側での再生成抑制（段階2）:** `build_reflection_prompt` にオプショナル引数 `existing_beliefs` と `format_existing_beliefs_for_prompt` を追加し、`harness/agent/orchestrator/reflection.py`（`_list_existing_reflections_for_prompt`、上限 `REFLECTION_EXISTING_BELIEFS_LIMIT` 既定 `20`、fail-open）から対象ごとの既存 beliefs（concept 一覧）をプロンプトへ注入して、既知概念の言い換え再生成禁止および新規根拠追加時の既存 concept 再利用を指示する。
- **新材料なし内省の間引き（段階3）:** `harness/agent/orchestrator/reflection_backoff.py` に `extract_material_keys` と `ReflectionMaterialTracker`（ゲート `REFLECTION_NO_NEW_MATERIAL_BACKOFF_ENABLED`、既定 `True`）を追加し、`orchestrator/reflection.py` の通常内省ターゲットループへ配線する。前回正常完了（検証ガード全棄却の保存0件を含む）時の記憶集合に対して新しい記憶が増えていない（部分集合である、24時間窓スライドによる減少のみを含む）場合は LLM を呼ばず `[REFLECTION_BACKOFF] skip target with no new material: ...` を INFO 記録して間引く（§176 の失敗バックオフは維持）。
- **不変範囲:** beliefs 検証ガード（`harness/agent/observation/reflection_evaluator.py`）、`config_*.py`、既存 beliefs の一括移行は変更しない。

---

## 🌳 §221 ローカル DOM 抽出の共通化

- §221 ローカル DOM 抽出の共通化: Web ページの HTML からの本文・要素抽出は、新規に正規表現で書かず lib/dom_extract.py（標準ライブラリのみ）を使う。サイト別パーサは「候補セレクタ＋DOM 探索」で組み、文字列の正規表現切り出しは最終フォールバックに限る。

---

## 🧪 実 LLM（Live LLM）疎通テスト規約

- **2 層検証の原則（モック単体テスト＋実 LLM 問い合わせテスト）:**
  - 従来のモック単体テスト（`PYTHONPATH=mock_libs:. pytest ...`）でロジック・分岐・型を決定論的に検証することに加え、**LLM 呼び出し・プロンプト・出力パース・ガード・記憶抽出・感情評価・Web 調査計画/要約・自発発話・ゲーム生成など LLM 応答に依存する変更を行った場合は、実際の稼働 LLM エンドポイント（Ollama / `llama-server` / `llama_gateway`）へ実際に問い合わせるテストを実施すること**。
  - ルート・アーキテクトが今後生成するサブプロジェクト別指示書にも、該当する場合は必ず実 LLM 疎通テストの手順と確認観点を含めること。
- **実行時の必須設定（`mock_libs` 外し＋実モデル指定）:**
  - `mock_libs/aiohttp` は実 HTTP 通信を `NotImplementedError` で遮断するため、実 LLM テスト時は `PYTHONPATH` から `mock_libs` を外して実環境の `aiohttp` を使用すること（`pytest.ini` の `pythonpath` や `tests/conftest.py` により `mock_libs` が自動挿入される場合があるため、`-o pythonpath=.` / `--noconftest` または `LIVE_LLM_TEST=1` 時の `mock_libs` 非挿入ガード・実 `aiohttp` ロード確認を徹底すること）。
  - `config_test` のダミーモデル名（`main-model` 等）ではなく、`.env` または環境変数（`OLLAMA_BASE_URL`, `OLLAMA_MODEL`, `OLLAMA_MIDDLE_MODEL`, `OLLAMA_CLASSIFIER_MODEL`, `OLLAMA_USE_OPENAI_API` 等）で実稼働エンドポイントと実モデルへ接続すること。
- **既存モックテストとの分離:**
  - 実 LLM へ接続する pytest テストを新規追加する場合は、従来のモック単体テストやオフライン環境を壊さないよう、環境変数ゲート（`LIVE_LLM_TEST=1`）または `@pytest.mark.live_llm` で明示的に分離すること（例: `PYTHONPATH=. LIVE_LLM_TEST=1 pytest -v -m live_llm ...`）。
- **外部投稿・本番データ保護:**
  - 実通信の対象は LLM 推論エンドポイントのみとし、**Discord・ふたば（`*.2chan.net`）・X への実投稿や、本番 DB・本番設定ファイル（`config_*.py`）の書き換えは絶対に行わないこと**（DB を使う検証は一時 SQLite または `:memory:` を使用）。
- **未達・失敗時の誠実な報告:**
  - 実 LLM サーバが停止中・到達不可・タイムアウト等で問い合わせできなかった場合は、モックテストの合格だけで完了扱いせず、実 LLM 疎通テストが未実施／失敗した事実と接続先・エラー内容を必ずユーザーへ明示報告すること。

---

## 🏛️ プロジェクト共通原則・禁止事項インデックス
- 🏛️ **設計前提・コア開発原則**: [.agents/rules/principles.md](file:///Users/Shadow/Documents/05%20%E9%96%8B%E7%99%BA/discord-ai-bot/.agents/rules/principles.md)
- 🚫 **具体的禁止事項・バグ再発防止ナレッジ（全185項目）**: [.agents/rules/ban_list.md](file:///Users/Shadow/Documents/05%20%E9%96%8B%E7%99%BA/discord-ai-bot/.agents/rules/ban_list.md)
