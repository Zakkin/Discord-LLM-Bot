# Harness Agent Core (`harness/agent/`)

AIエージェント・ハーネスのトップレベルパッケージ、共通フック機構（`hooks.py`）、および宣言的ハーネス・オーバーレイ基盤（`overlay.py`）を提供するサブプロジェクトです。

## 構成
- `hooks.py`: 全フロント共通の送信前・保存前フック機構（接点・判定・レジストリ・ランナー）
- `overlay.py`: Harness² 宣言的ハーネス・オーバーレイ基盤（型契約・静的バリデータ・スキルマッチャー・宣言的フックアダプタ・差分抽出）
- `__init__.py`: ハーネス各サブパッケージのファサードエクスポート
- `tests/`: `harness/agent/` 直下モジュールの単体テスト（`test_hooks.py`, `test_overlay.py` 等）
- `test_harness/`: サンドボックス・テレメトリ・評価ハーネス基盤
- 配下サブプロジェクト（個別ワークスペース管理）:
  - `prompt_parser/`: フェーズ1（Context）・フェーズ2（Thought）・フェーズ5（Final Response）
  - `tool_registry/`: フェーズ3（Action / ツール・MCP・Web調査）
  - `observation/`: フェーズ4（Observation / 評価・ループ検知）
  - `memory_manager/`: メモリ管理（SQLite / RAG / 要約 / 習慣）
  - `orchestrator/`: 全体統括（5段階推論ループ / 自発発話 / 定期内省 / モノローグ）

## フック機構（`hooks.py`）の仕様
- **接点（ポイント）**:
  - `REPLY_PRE_SEND = "reply_pre_send"`: Discord 返信の送信直前
  - `POST_PRE_SEND = "post_pre_send"`: ふたば投稿の書き込み直前
  - `MEMORY_PRE_STORE = "memory_pre_store"`: 記憶の保存直前
- **主要API**:
  - `register_hook(point, name, func, *, order=100)`: フック関数の登録
  - `run_hooks(point, context) -> HookOutcome`: `order` 昇順（同順は登録順）でのフック連鎖実行
  - `clear_hooks(point=None)`: テスト用フック初期化
- **契約**:
  - 同期・純粋関数のみを対象とし、例外時は WARNING ログを出して `allow` として続行（fail-open、`applied` に `"名前(error)"` を記録）。
  - `HOOKS_ENABLED`（`cfg_bool("HOOKS_ENABLED", True)`）によるキルスイッチ対応。

## 宣言的ハーネス・オーバーレイ（`overlay.py`）の仕様
- **スキーマバージョン**: `SCHEMA_VERSION = 1`
- **5 コンポーネントと上限制約**:
  - `guardrails`: 常時適用する短文ルール（合計 `400` 字以内 / `MAX_GUARDRAILS_CHARS`）
  - `tool_guidance`: 常時適用する調査・検索指針（合計 `300` 字以内 / `MAX_TOOL_GUIDANCE_CHARS`）
  - `skills`: オンデマンド適用スキル（最大 `12` 件 / `MAX_SKILLS_COUNT`、各 `instruction` は `240` 字以内 / `MAX_SKILL_INSTRUCTION_CHARS`、`triggers`・`scopes` 必須）
  - `declarative_hooks`: 宣言的正規表現フック（最大 `10` 件 / `MAX_HOOKS_COUNT`、各 `pattern` は `120` 字以内 / `MAX_HOOK_PATTERN_CHARS`、対象接点は `reply_pre_send` / `post_pre_send`、アクションは `flag` / `rewrite` / `block`）
  - `inspector_hints`: 意味検査補助観点（最大 `5` 件 / `MAX_INSPECTOR_HINTS_COUNT`、合計 `300` 字以内 / `MAX_INSPECTOR_HINTS_CHARS`）
- **静的バリデーション規則（`validate_overlay`）**:
  - スキーマバージョン一致、各上限超過、ID 重複およびスキル ID 形式（`^[a-z0-9][a-z0-9_\-]{0,47}$`）を全件検査。
  - 未トリガースキル（`triggers` 空）を禁止。
  - 全テキスト項目（`guardrails`, `tool_guidance`, `skills[*].instruction` / `name`, `inspector_hints`）に対するプロンプトインジェクション語句・テンプレート構文（`{{`, `{%` 等）を遮断。
  - 宣言的フックの ReDoS 疑いネスト量指定子（`\([^)]*[+*][^)]*\)[+*{]`）および不正正規表現を遮断。
  - `action="block"` は既定で禁止（`allow_block_hooks=True` 指定時のみ許可）、評価時も `allow_block=False` では安全のため `flag` へ自動ダウングレード。
- **主要API**:
  - `empty_overlay()`, `overlay_from_dict(data)`, `overlay_to_dict(overlay)`
  - `validate_overlay(overlay, *, allow_block_hooks=False) -> OverlayValidationResult`
  - `match_overlay_skills(overlay, *, scope, user_text, context_text="", intent_tags=(), max_items=3) -> list[OverlaySkill]`
  - `evaluate_declarative_hooks(overlay, *, point, text, allow_block=False) -> tuple[str, list[str], bool, str]`
  - `make_declarative_hook_func(get_overlay_fn, *, allow_block=False) -> HookFunc`
  - `diff_overlays(before, after) -> OverlayDiffSummary`
