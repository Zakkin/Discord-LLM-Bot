# 🧠 Memory Manager (`harness.agent.memory_manager` / `harness/agent/memory-manager`)

AIエージェント・ハーネスアーキテクチャにおける **「1-3. メモリマネージャー (記憶・学習・プロファイル・内省基盤)」** を担当する統合パッケージです。

---

## 📖 概要 (Overview)

本パッケージは、Discord AI Bot における **データベース基盤（SQLite / sqlite-vec / FTS5）** と、エージェントの短期・長期記憶（RAG）、会話エピソード、習慣プロファイル、ユーザー関心事、定期内省（Reflection）を一元管理します。

### 階層ツリー構造における位置づけ

```text
AIエージェント・ハーネス（全体システム）
  1. 実行基盤（エージェント本体）
    1-1. プロンプトマネージャー(フェーズ1)＆パーサー(フェーズ2)  [harness/agent/prompt_parser]
    1-2. オーケストレーター（フロー制御 フェーズ1/2/3/4/5を制御）  [harness/agent/orchestrator]
    1-3. メモリマネージャー(フェーズ1/4/5に関係)               [★本パッケージ: harness/agent/memory_manager]
       ├── DBストレージ基盤（SQLite / sqlite-vec / FTS5）
       ├── 長期記憶・ベクトル検索（RAG / Hybrid Search）
       ├── インタラクション・会話履歴・短期バッファ管理
       ├── ユーザープロファイル・習慣・関心事管理
       ├── 記憶抽出・ハルシネーション遮断ガード
       └── 定期内省（Reflection）プロンプト構築 & 信念バリデーション
    1-4. ツールレジストリ(フェーズ1/3に関係)                      [harness/agent/tool_registry]
    1-5. 結果の観察と評価(フェーズ4)                              [harness/agent/observation]
  2. テストハーネス（評価・安全性基盤）                           [harness/agent/test_harness]
```

---

## 📁 ディレクトリ構成 (Package Structure)

すべてのソースファイルは原則 **50KB 未満**（項目100）を維持し、責務ごとに分割されています。

```text
harness/agent/
├── memory_manager/                # [実体パッケージ] 1-3. メモリマネージャー
│   ├── __init__.py                # 公開APIエクスポート（MemoryStore, extract_and_store_memory等）
│   ├── README.md                  # 本ドキュメント
│   ├── types.py                   # 記憶データ型・辞書構造・プロトコル定義
│   ├── compat.py                  # 内部互換ユーティリティ（JSON, ISO時刻）
│   │
│   ├── storage/                   # DB・物理ストレージ層（SQLite / sqlite-vec / FTS5）
│   │   ├── __init__.py            # Storageレイヤー公開
│   │   ├── base.py                # コネクションリース、DDL、マイグレーション、sqlite-vecロード
│   │   ├── core_store.py          # 長期記憶CRUD、ベクトル類似度検索、全文検索
│   │   ├── harness_evolution.py   # Harness² オーバーレイ版管理・経験ライブラリ・リプレイケース永続化
│   │   ├── interactions.py        # 会話ログ、発言履歴、短期バッファ
│   │   ├── profiles.py            # ユーザー・習慣・関心事・信念・エピソード・未来プロンプト
│   │   └── learning.py            # 学習データ・会話ペア・フィードバック
│   │
│   ├── store.py                   # 全Storage Mixinを統合した MemoryStore ファサード
│   │
│   ├── extractor.py               # 記憶抽出本体（extract_and_store_memory / 受動抽出）& extractor_parts 再エクスポート
│   ├── extractor_parts/           # 記憶抽出フィルタ・行為者帰属・出所分類の分割サブモジュール群（§204）
│   │   ├── __init__.py            # 共有ロガー（EXTRACTOR_LOG）定義
│   │   ├── filters.py             # テキスト正規化・ノイズ/下ネタ/ハルシネーション/重複/未知語/Bot単独主張フィルタ（19関数）
│   │   └── actor_and_provenance.py # 行為者帰属裏付け検査（§78）・記憶出所（provenance）分類（13関数）
│   ├── retriever.py               # 記憶想起（retrieve_memories_for_prompt）& トピック隔離
│   ├── summarizer.py              # 習慣プロファイル・ユーザー関心事・チャンネル要約更新
│   ├── reflection.py              # 内省プロンプト生成 & 信念バリデーション
│   └── slang.py                   # BBSスラング辞書定義・SQLite永続化・自動Seed・照合・クエリサニタイズ
│
└── memory-manager -> memory_manager  # [シンボリックリンク] 指定パスへの完全互換エイリアス
```

---

## 🛡️ 多重防御と品質基準 (Quality & Safety Protocols)

本パッケージは `AGENTS.md` の設計原則および禁止事項（Ban List）を厳格に順守しています：

1. **長期記憶抽出における事実捏造・感情理由混入の完全遮断（項目87）**:
   - `_is_unsupported_hallucinated_memory`: 会話（ユーザー発言、AI返答、直近文脈）に根拠のないキーワードを含む架空の事実・約束を保存前に自動破棄。
   - `_is_hallucinated_emotion_reason_memory`: 過去の感情理由（`emotion_reason`）からの引き写し記憶を遮断。
2. **自立話題・質問におけるトピック隔離（項目85）**:
   - 自立した話題（`is_standalone_topic`）において直前AI発言の記憶クエリへの強制合成を遮断。
3. **定期内省における第三者呼称誤認防止（項目93）**:
   - `is_reflection_belief_valid` により、会話ログに登場した第三者名を相手の好む呼び名として学習することを防止。
4. **sqlite-vec と FTS5 の完全同期（項目106）**:
   - `add_memory` / `delete_memory` 時に基本テーブル `memories` と検索用仮想テーブル `vec_memories`, `fts_memories` の3重更新・削除を徹底。
5. **50KBルールの厳守（項目100）**:
   - 全てのソースファイルが 30KB 以下に収まるよう責務分割。
6. **返信プロンプトでのチャンネル要約取得のデフォルト有効化と文脈行数保護**:
   - `retriever.py` におけるチャンネル要約取得をデフォルト有効（`True`）とし、`post_reply_handler.py` における要約判定用文脈切り詰めを長文脈用（30行）に維持して要約未発動バグを防止。
7. **トピックラベルおよびキー・トピック永続化の接続**:
   - `ChannelSummaryRecord.topic_labels` および `MemoryEpisode.key_topics` の型定義と実データの整合性を保ち、会話トピックの追跡性を維持。
8. **記憶抽出モデルの軽量/中量優先化とGPU占有防止**:
   - `extractor.py` のモデル優先順位を `MEMORY_EXTRACT_MODEL` -> `OLLAMA_MIDDLE_MODEL` -> `OLLAMA_MODEL` とし、既定で軽量・中量モデルを使用。
9. **『ユーザー_<ID>』プレースホルダーの徹底排除と実名ニックネーム解決**:
   - `user_profiles` テーブルおよび `resolve_user_display_name` から実名表示名を解決し、本文中のプレースホルダーも `『{base_name}』さん` に置換（未参照の旧検索ヘルパー `find_users_by_name_or_alias` / `get_user_aliases_for_user` は `user_identity_resolver` への一本化に伴い安全に廃止・削除済み）。
10. **内省におけるチャンネル全体信念の抽象主語正規化**:
    - 特定個人に帰属できない内省信念の抽象主語（`ユーザーは/が` 等）を `"このチャンネルでは"` に正規化。
11. **BBSスラング・接頭辞誤認防止とSQLite永続化・検索クエリサニタイズ（項目47, 50）**:
    - `slang.py` のマスター辞書（20選以上）に基づき、「すみフラ」「うろフラ」等の掲示板接頭辞スラングを `filter_query_terms_by_slang` で検索クエリから除去し、「フラダンス」等の無関係な概念への誤検索や固有名詞誤読（知ったかぶり捏造）を防止。プロンプトへは `format_slang_guidance_for_prompt` により適切な注意書きを注入。
    - **SQLite DB (memory.db) 永続化と自動Seed基盤**:
      - `bbs_slangs` テーブルによる永続化、`seed_default_slangs` による安全な自動シード（`INSERT OR IGNORE`）、`upsert_slang` によるスラング動的追加・更新、`load_slangs_from_db` によるDB-キャッシュ同期を提供。
      - `MemoryStore` のインスタンスメソッドおよび `logic.py` ファサードから透過的に操作可能。
12. **深層反省プロンプトの一人称ルール記述の汎用化**:
    - `reflection.py`（`DEEP_REFLECTION_SYSTEM_PROMPT` および `build_deep_reflection_prompt`）における特定キャラクター名の直書きを排除し、設定された任意の一人称（例: 私は〜、自分は〜等）に準拠した汎用的な主語ルールを提供。
13. **prospective memory 期日管理とユーザーデータ物理削除・概要取得（プライバシー保護と自己修復）**:
    - `memory_prospective.due_at` による時間発火想起の保存・期日到来レコード取得（`list_due_prospective_memories`）。
    - ユーザーデータの完全物理削除 API（`delete_user_data`）: `memories`（および `vec_memories`, `fts_memories` の連動削除: BAN-183）、`memory_episodes`, `memory_prospective`, `user_habit_profiles`, `user_interests`, `reflections`, `user_relationship_logs`, `feedback_items`, `training_candidates` を1トランザクションで安全に物理削除。
    - ユーザー記憶開示 API（`get_user_memory_overview`）: ユーザーのプロファイル要約、直近の記憶一覧（id, text, created_at）、総件数を取得。
14. **会話状態メモ（短期・作業用）の永続化とチャンネル要約（長期用）の責務分離（BAN-143）**:
    - `conversation_states` テーブル新設により、ターンごとの作業前提（`topic`, `established_facts`, `denied_claims`, `open_questions`, `user_mood`）を保持し、長い会話での誤前提引きずられ破綻を防止。
    - `interactions.py`（`get_conversation_state`, `set_conversation_state`）により、非同期・安全な読み書きとメタキー処理を提供。チャンネル要約（`channel_summaries`）との責務分離を徹底。
15. **自己言及リコール向け発話根拠メモ保存・詳細取得APIの拡張（BAN-166, BAN-170）**:
    - `bot_utterances` テーブルのスキーマに `reference_note TEXT` カラム（発話の根拠となった外部情報メモ、最大800文字）をマイグレーション追加し、過去の自発投稿や外部コンテンツ言及の根拠を安全に永続化。
    - `add_bot_utterance` に `reference_note: str | None = None` を追加（後方互換性を完全維持）。
    - 新規詳細取得API `get_recent_bot_utterances_detailed` を提供し、最新順（降順）で発言内容と根拠メモのペア（`list[dict[str, str]]`）を取得可能に。
16. **全フロント横断活動台帳（bot_activities）の永続化・検索・パージ基盤**:
    - `bot_activities` テーブルにより、Discord / ふたば / X 等の全フロントにおけるBotの体験・行動（発言・投稿・リアクション・閲覧等）を横断記録（`add_bot_activity`）。
    - 各フロント（`fronts`）や行動種別（`kinds`）、期間指定（`since`, `until`）での横断検索（`search_bot_activities`）を提供し、他フロントでの体験や自発行動を自然に想起可能に。
    - 保持期間（`retention_days`、デフォルト180日）に応じた定期パージ（`purge_bot_activities`）をトランザクション内で実行。
17. **記憶の出所（provenance）記録・帰属表示・Bot単独主張の事実昇格防止・要約限定詞保持**:
    - `memories` テーブルに `source_kind`, `source_speaker`, `source_quote` カラムをマイグレーション（`_ensure_column`）追加し、記憶の出所（`human`, `bot_only`, `mixed`, `unknown`）を永続化。
    - `_classify_memory_provenance` による決定的な出所分類と、`_is_bot_only_ungrounded_fact_claim` による Bot 単独主張（固有名詞・数値・出典主張等）の `fact` 記憶化を遮断。Bot自身の創作・未確認発言が次回以降「確かな事実」として固定化される問題を防止。
    - `retriever.py` の `_format_memory_line` により、プロンプト注入時に記憶の出所帰属句（`出所: {source_speaker}さんの発言` / `出所: コイト自身の発言のみ・未確認` / `出所: 不明`）を付与。
    - `summarizer.py` のチャンネル要約プロンプトにおいて、「冗談だった」「後で否定された」「誰かの推測だった」という限定詞の保持と、別々の発言断片（数値と作品名など）の勝手な結合を禁止。
18. **Harness² 進化基盤ストレージ（`storage/harness_evolution.py`）**:
    - 以下の 3 テーブルを `storage/base.py` の DDL に追加し、`_MemoryHarnessEvolutionMixin` 経由で `MemoryStore` に統合：
      - `harness_overlays`: persona ごとのオーバーレイ版管理（連番 `version`、`candidate`/`canary`/`active`/`rolled_back`/`rejected`/`superseded` の原子的切替、`canary` 優先取得、メトリクスのトップレベルパッチ更新）。
      - `harness_experiences`: 帰属分析付き経験ライブラリ（`helped`/`hurt`/`no_effect`/`confounded`、`high`/`medium`/`low`、`domain`/`verdicts` フィルタ検索）。
      - `harness_replay_cases`: Probe 用の軽量リプレイ入力スナップショット（`negative`/`positive`、`user_text`/`bot_reply` 最大 500 字・`context_lines` 末尾 8 行各 240 字の切り詰め保護、保持日数超過パージ）。
19. **記憶抽出モジュールの `extractor_parts/` 段階分割（§204）**:
    - `extractor.py` の巨大化を抑止するため、正規化・ハルシネーション/ノイズ/下ネタ/近似重複/未知語/Bot単独主張フィルタ（19関数）を `extractor_parts/filters.py` に、行為者帰属裏付け検査（§78）と記憶出所（provenance）分類（13関数）を `extractor_parts/actor_and_provenance.py` に分割。
    - 依存方向は `filters.py` ← `actor_and_provenance.py` ← `extractor.py` の一方向に限定し、`extractor.py` は全42関数および定数を再エクスポートして既存利用側との完全な後方互換性を維持。
20. **記憶抽出の冪等化・保存時完全一致重複排除・入れ子 `memories` 正規化（§211）**:
    - `storage/base.py` に `memory_extraction_markers` テーブルを追加し、`storage/core_store.py`（`has_memory_extraction_marker`, `mark_memory_extraction_done`, `has_exact_memory`）と `extractor_parts/idempotency.py` により、同一発言の重複抽出実行を入口で抑止（正常完了時のみ記録しタイムアウト時は再試行可能）。
    - 同一ユーザー・同一 `memory_type`・完全一致 `content` の既存記憶および同一抽出ラン内の完全一致重複の保存をスキップ（既存の近似重複判定の範囲は維持）。
    - トップレベル `memories` が欠落または空の場合に限り `training_candidate.memories` を候補として採用し、発動時は INFO ログを記録（両方ある場合はトップレベル優先）。
