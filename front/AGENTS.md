# 🌉 Front Bridge サブプロジェクト開発ガイドライン (AGENTS.md)

本ディレクトリ（`front/` 直下）は、各外部プラットフォーム（`front/discord/`, `front/hutaba/`, `front/x/`）と AI エージェント本体（`harness/agent/`）を橋渡しする**中間表現（IR）・ブリッジ層**サブプロジェクトです。

---

## 🎯 担当範囲と責務
1. **中間表現（`front/ir.py`）**:
   - `Location` / `FrontEvent`（プラットフォーム入力・チャンネル情報の正規化、年齢制限 `is_nsfw` フラグ対応）、`AgentTask`（`AgentOrchestrator` へ渡す中間コード、コンテキストへの `is_nsfw` 伝搬）、`AgentOutcome`（推論結果）、`FrontAction`（プラットフォーム出力アクション）の型定義と JSON シリアライズ。
2. **プラットフォームアダプター規約（`front/adapter.py`）**:
   - 各プラットフォームが実装する `PlatformAdapter` Protocol の定義。
3. **エージェントブリッジ（`front/bridge.py`）**:
   - `AgentTask` を受け取り、`AgentOrchestrator.run(...)` 互換ランナーへ受け渡して `AgentOutcome` / `FrontAction` へ変換する `AgentBridge`。
4. **レジストリ（`front/registry.py`）**:
   - プラットフォームアダプターおよび `tool_registry` 向けドメインヘルパー（`x`, `hutaba`）の登録・遅延ロード。

### 📜 全フロント共通行動ログ（自分の体験の台帳: `bot_activities`）
- **目的:** 各フロント（Discord, ふたば, X）での発言・リアクション・タイムライン観察を単一の台帳に記録し、どの場所で聞かれても自己体験として一貫して回答可能にする。
- **書き込み規則:**
  - Discord: 通常返信 (`reply`)、相槌/スコアリアクション (`reaction`)
  - ふたば: スレッド書き込み成功時 (`post`)
  - X: 自発投稿向けのタイムライン観察 (`observed`)、オーケストレータ発話 (`reply`/`post`)
- **境界制約:**
  - 他者の発言内容は最大80文字（`ACTIVITY_TARGET_TEXT_MAX_CHARS`）で要旨としてのみ記録し、逐語引用を禁止する。
  - 保持期間は180日とし、定期ループで安全にパージする。
  - `ACTIVITY_LOG_ENABLED=false` で記録・検索を完全停止する。

---

## 🚫 境界条件と禁止事項（最重要）
1. **【スコープ外ファイル編集の厳禁】**:
   - **自身が担当する `front/` 直下のファイル（`ir.py`, `adapter.py`, `bridge.py`, `registry.py`, `tests/`）のみを編集すること。**
   - 個別プラットフォーム（`front/discord/`, `front/hutaba/`, `front/x/`）や `harness/agent/*`, `ollama_bot/` のファイルを直接編集してはならない。
2. **【`front/` を直接 `PYTHONPATH` / `sys.path` に入れることの厳禁】**:
   - `front/discord` ディレクトリが存在するため、`front/` 自体を `PYTHONPATH` に追加すると外部ライブラリ `discord.py`（`import discord`）が隠蔽され起動不能になる。`PYTHONPATH` は常にリポジトリルート（`.` および `mock_libs`）とすること。
3. **プラットフォーム非依存の維持**:
   - `front/ir.py`, `front/adapter.py`, `front/bridge.py` から `discord` や特定プラットフォーム固有モジュールを直接 import しないこと。
4. **【公開・デプロイスクリプトとの同期義務（項目166）】**:
   - リポジトリ直下に新規パッケージやサブプロジェクト（`front/` 配下含む）を追加・再編した際は、必ず [`customize_for_github.py`](file:///Users/Shadow/Documents/05%20%E9%96%8B%E7%99%BA/discord-ai-bot/customize_for_github.py) の `allowed_items`（エクスポート許可リスト）に登録されていることを確認すること（未登録だとGitHub公開や本番サーバへの同期で `ModuleNotFoundError` が発生する）。

---

## 🛠️ 検証手順
```bash
PYTHONPATH=mock_libs:. pytest --import-mode=importlib front/tests
PYTHONPATH=mock_libs:. mypy --config-file mypy.ini front
```

## 🧪 実 LLM（Live LLM）疎通テストの必須化
- **モック単体テスト＋実 LLM テストの 2 層検証:** 従来のモック単体テスト（`PYTHONPATH=mock_libs:. pytest ...`）に加えて、LLM 呼び出しやブリッジ経由の推論連携・応答処理に関わる変更を行った場合は、**実際の稼働 LLM エンドポイント（Ollama / `llama-server` / `llama_gateway`）へ実際に問い合わせる疎通テスト**を実施すること。
- **実行方法（`mock_libs` 外し＋実環境設定）:** `mock_libs/aiohttp` は実 HTTP 通信を `NotImplementedError` で遮断するため、実 LLM テスト時は `PYTHONPATH` から `mock_libs` を外して実環境の `aiohttp` を使用し、`.env` または環境変数（`OLLAMA_BASE_URL`, `OLLAMA_MODEL`, `OLLAMA_MIDDLE_MODEL`, `OLLAMA_USE_OPENAI_API` 等。`config_test` のダミーモデル名は使わない）で実稼働モデルへ接続すること。
- **既存モックテストとの分離:** 実 LLM へ接続する pytest テストを追加する場合は、既存のモック単体テストやオフライン環境を壊さないよう、環境変数ゲート（`LIVE_LLM_TEST=1`）または `@pytest.mark.live_llm` で分離すること（例: `PYTHONPATH=. LIVE_LLM_TEST=1 pytest -v -m live_llm ...`）。
- **外部投稿・本番データ保護の厳守:** 実通信の対象は LLM 推論エンドポイントのみとし、**Discord・ふたば（`*.2chan.net`）・X への実投稿や本番 DB・本番設定ファイル（`config_*.py`）の書き換えは絶対に行わないこと**（DB 検証時は一時 SQLite または `:memory:` を使用）。
- **接続不可時の誠実な報告:** 実 LLM サーバが停止中・到達不可・タイムアウト等で問い合わせできなかった場合は、モックテストの結果だけで完了とみなさず、実 LLM 疎通テストが未実施／失敗した事実と接続先・エラー内容を必ず明示報告すること。
