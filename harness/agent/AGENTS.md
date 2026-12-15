# 🪝 Harness Agent Core サブプロジェクト開発ガイドライン (AGENTS.md)

本ディレクトリ（`harness/agent/` 直下）は、AIエージェント・ハーネスの共通基盤（フック機構 `hooks.py`、宣言的ハーネス・オーバーレイ基盤 `overlay.py`、トップレベルファサード `__init__.py`、およびテストハーネス `test_harness/`）を担当するサブプロジェクトです。

---

## 🎯 担当範囲と責務
1. **共通フック機構基盤（`harness/agent/hooks.py`）**:
   - 各フロント（Discord / ふたば等）の送信直前や記憶保存直前などの決まった接点（`REPLY_PRE_SEND`, `POST_PRE_SEND`, `MEMORY_PRE_STORE`）に検査・書き換え・遮断ロジックを登録・実行する共通レジストリとランナー（`register_hook`, `clear_hooks`, `run_hooks`）。
   - データ構造（`HookContext`, `HookVerdict`, `HookOutcome`）およびフック関数型（`HookFunc`）。
   - **4大契約**:
     1. **同期・純粋関数（Synchronous & Pure）**: フック関数は同期の純粋関数に限定（LLM呼び出し・ネットワーク/DB I/O・非同期処理は対象外）。
     2. **Fail-Open**: フックの例外は必ず握りつぶし、`WARNING` ログを出して `allow` として続行する（`applied` には `"名前(error)"` を記録）。
     3. **キルスイッチ**: 設定 `HOOKS_ENABLED`（`ollama_bot.common.config_helpers.cfg_bool`、既定 `True`）が `False` の場合は何も実行せず即座に `allow` を返す（import失敗時は `True` 扱い）。
     4. **実行順序と連鎖**: `order` 昇順（同順は登録順）で実行し、`rewrite` は `context.text` を差し替えて後続へ引き継ぎ、`block` は即座に後続を停止して `blocked=True` と理由を返す。
2. **宣言的ハーネス・オーバーレイ基盤（`harness/agent/overlay.py`）**:
   - Harness² 編集可能サーフェス（`schema_version = 1`）の純粋データ型契約（`OverlaySkill`, `DeclarativeHookRule`, `HarnessOverlay`, `OverlayValidationResult`, `OverlayDiffSummary`）および正規化・往復シリアライズ（`empty_overlay`, `overlay_from_dict`, `overlay_to_dict`）。
   - 静的バリデータ（`validate_overlay`）: 5 コンポーネント（`guardrails`, `tool_guidance`, `skills`, `declarative_hooks`, `inspector_hints`）の件数・文字数上限、未トリガースキル禁止、プロンプトインジェクション／テンプレート構文遮断、ReDoS 疑いネスト量指定子・不正正規表現遮断、および既定での `block` アクション禁止（`allow_block_hooks=False`）を全件集約検査する。
   - 純粋スキルマッチャー（`match_overlay_skills`）、宣言的フック評価・`hooks.py` 連携アダプタ（`evaluate_declarative_hooks`, `make_declarative_hook_func`）、決定的差分サマリー抽出（`diff_overlays`）。
   - **境界・契約**: `hooks.py` の契約（同期・純粋関数・Fail-Open）に厳格準拠し、`hooks.py` 本体を変更せず import 連携する。任意コード実行（`eval`/`exec` 等）・外部 I/O・LLM 推論・特定ペルソナ（キャラクター名・口癖）のハードコードを全面禁止とする。
3. **ハーネス共通エクスポート（`harness/agent/__init__.py`）**:
   - 各サブシステム（`prompt_parser`, `orchestrator`, `memory_manager`, `tool_registry`, `observation`, `test_harness`）の統合公開インターフェース。
4. **テストハーネス（`harness/agent/test_harness/`）**:
   - サンドボックス実行・トレーシング・機械的アサーション・評価レポート基盤。

---

## 🚫 境界条件と禁止事項（最重要）
1. **【スコープ外ファイル編集の厳禁】**:
   - **本サブプロジェクト単体での作業時は、`harness/agent/` 直下のファイル（`hooks.py`, `overlay.py`, `__init__.py`, `tests/`, `test_harness/`）のみを編集すること。**
   - 配下の独立サブプロジェクト（`prompt_parser/`, `tool_registry/`, `observation/`, `memory_manager/`, `orchestrator/`）や外部パッケージ（`front/`, `ollama_bot/`, `tier_game/`）のファイルを直接編集してはならない。
2. **【フック関数・オーバーレイの純粋性・Fail-Open・ペルソナ非依存死守】**:
   - `hooks.py` および `overlay.py` に非同期処理・外部 I/O・LLM 推論・任意コード実行・特定キャラクター名のハードコードを持ち込まないこと。
   - フック実行中およびオーバーレイ取得・評価中のいかなる例外によっても呼び出し元の送信・保存フローを停止させないこと（常に fail-open）。
3. **【公開・デプロイスクリプトとの同期義務（項目166）】**:
   - 新規モジュールを追加した際は、[`customize_for_github.py`](file:///Users/Shadow/Documents/05%20%E9%96%8B%E7%99%BA/discord-ai-bot/customize_for_github.py) の `allowed_items`（エクスポート許可リスト）に登録されていることを確認すること。

---

## 🛠️ 検証手順
```bash
# サブプロジェクト単体テスト
PYTHONPATH=.pkg:../..:../../mock_libs:. pytest tests/test_hooks.py tests/test_overlay.py -q
# リポジトリルートからの検証
PYTHONPATH=mock_libs:. pytest harness/agent/tests/test_overlay.py harness/agent/tests/test_hooks.py -q
PYTHONPATH=mock_libs:. mypy --config-file mypy.ini harness/agent/overlay.py harness/agent/hooks.py
```

## 🧪 実 LLM（Live LLM）疎通テストの必須化
- **モック単体テスト＋実 LLM テストの 2 層検証:** 従来のモック単体テスト（`PYTHONPATH=mock_libs:. pytest ...`）に加えて、`subagents.py` 等 LLM 呼び出しやオーバーレイ/フック連動の推論経路に関わる変更を行った場合は、**実際の稼働 LLM エンドポイント（Ollama / `llama-server` / `llama_gateway`）へ実際に問い合わせる疎通テスト**を実施すること。
- **実行方法（`mock_libs` 外し＋実環境設定）:** `mock_libs/aiohttp` は実 HTTP 通信を `NotImplementedError` で遮断するため、実 LLM テスト時は `PYTHONPATH` から `mock_libs` を外して実環境の `aiohttp` を使用し、`.env` または環境変数（`OLLAMA_BASE_URL`, `OLLAMA_MODEL`, `OLLAMA_MIDDLE_MODEL`, `OLLAMA_USE_OPENAI_API` 等。`config_test` のダミーモデル名は使わない）で実稼働モデルへ接続すること。
- **既存モックテストとの分離:** 実 LLM へ接続する pytest テストを追加する場合は、既存のモック単体テストやオフライン環境を壊さないよう、環境変数ゲート（`LIVE_LLM_TEST=1`）または `@pytest.mark.live_llm` で分離すること（例: `PYTHONPATH=. LIVE_LLM_TEST=1 pytest -v -m live_llm ...`）。
- **外部投稿・本番データ保護の厳守:** 実通信の対象は LLM 推論エンドポイントのみとし、**Discord・ふたば（`*.2chan.net`）・X への実投稿や本番 DB・本番設定ファイル（`config_*.py`）の書き換えは絶対に行わないこと**（DB 検証時は一時 SQLite または `:memory:` を使用）。
- **接続不可時の誠実な報告:** 実 LLM サーバが停止中・到達不可・タイムアウト等で問い合わせできなかった場合は、モックテストの結果だけで完了とみなさず、実 LLM 疎通テストが未実施／失敗した事実と接続先・エラー内容を必ず明示報告すること。
