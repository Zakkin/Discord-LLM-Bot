# 💬 Front Discord サブプロジェクト開発ガイドライン (AGENTS.md)

本ディレクトリ（`front/discord/`）は、**Discord API 入出力・イベント受信・返信生成フロー・スラッシュコマンド/コンテキストメニュー・ライフサイクル制御**を担当する独立サブプロジェクトです。

---

## 🎯 担当範囲と責務
1. **Bot 起動・エントリポイント（`main.py`, `cog.py`）**:
   - Discord Bot プロセス起動、多重起動ロック、`OllamaChatCog` 構成。
2. **イベント・返信フロー（`events.py`, `research_events.py`, `reply/`）**:
   - `on_message` / リアクション受信、返信要否判定（`reply/classifier.py`）、`DiscordAdapter` と `AgentBridge` を介した `AgentOrchestrator` 呼び出し（`reply/reply_core.py`）、返信後記憶抽出・Prospective Memory 未来予定抽出、定期フォローアップ発言ループ（`_prospective_followup_loop`）。
   - **返信コア (`reply/`) 構造**:
     - `reply_core_common.py`: 共通定数、プロキシ関数、例外定義、ユーティリティ
     - `reply_core_prompts.py`: システムプロンプト、思考適応、行動スタイル、境界注記 (`ReplyPromptMixin`)
     - `reply_core_runtime.py`: MessageRuntime構築、時刻/天気即時応答、履歴管理 (`ReplyRuntimeMixin`)
     - `reply_core_sending.py`: Discord送信作法、相槌絵文字、直接返信判定 (`ReplySendingMixin`)
     - `reply_core_episode.py`: エピソード記憶、長期記憶、Prospective Memory、要約更新 (`ReplyEpisodeMixin`)
     - `reply_core_model_call.py`: モデル呼び出し、再試行・リカバリ、排他・直列化制御 (`ReplyModelCallMixin`)
     - `reply_core_break.py`: 自発発話・ブレイク返信生成 (`ReplyBreakMixin`)
     - `reply_core.py`: 上記6機能Mixinを多重継承した合成クラス `OllamaChatReplyCoreMixin`（本体は司令塔 `_generate_normal_reply` のみ保持）。送信前バリデーション順序（①意味検査 ➜ ②固有名詞グラウンディング ➜ ③ペルソナ口調検査 ➜ ④短文化謝罪）を統括。
3. **コマンド・ゲーム UI・管理機能（`admin.py`, `commands/`, `lifecycle/`）**:
   - 管理コマンド（`/bot`, `/bot_start`, `/bot_stop`, `/bot_status`, `/bot_next_reply`, `/slang`）、画像検索・同定（`/image_search`）、言葉からの画像検索・採点（`/image_find`）、歌唱（`sing.py`）、20の扉（`twenty_doors.py`）、ウミガメのスープ（`umigame.py`）、モデル呼び出し・事前調査ライフサイクル。
4. **Discord 共通ヘルパー（`common/`, `utils.py`, `adapter.py`）**:
   - メッセージ属性抽出、コンテキストキャッシュ、Bot 呼称判定、添付メディア抽出、`DiscordAdapter`。

---

## 🚫 境界条件と禁止事項（最重要）
1. **【スコープ外ファイル編集の厳禁】**:
   - **自身が担当する `front/discord/` 配下のファイルのみを編集すること。**
   - 他プラットフォーム（`front/hutaba/`, `front/x/`）や `front/` 直下、`harness/agent/*`, `ollama_bot/` のファイルを直接編集してはならない。
2. **【他プラットフォーム直接 import の禁止】**:
   - `front.hutaba` や `front.x` を直接 import しないこと（連携が必要な場合は `front` ブリッジ層または互換インターフェースを経由すること）。
3. **【`front/` を `PYTHONPATH` に入れることの厳禁】**:
   - `front/discord` が `discord.py`（`import discord`）と同名になるため、`PYTHONPATH` には必ずリポジトリルート（`.` と `mock_libs`）のみを指定すること。
4. **【公開・デプロイスクリプトとの同期義務（項目166）】**:
   - ディレクトリ構造変更や新規共通モジュール追加時は、`customize_for_github.py` の `allowed_items`、`mypy.ini`、`pytest.ini`、`discord-ai-bot.code-workspace` の同期漏れがないか確認すること。
5. **【プロンプトトークン数削減の設計基準（BAN-137）】**:
   - システムプロンプト（`_reply_system_prompt`）にキャラクター設定・口調ガード（`OLLAMA_REPLY_STYLE_GUARD`）・追加ルール（`OLLAMA_REPLY_EXTRA_RULE`）が集約されているため、ユーザープロンプト末尾（`【最終口調ガード】` / `【最終追加ルール】`）や話題転換（BREAK）プロンプト内で同一のルール指示を二重・三重に重複注入してはならない。
   - `_clean_duplicate_prompt_instructions` により、モデル送信直前にシステムプロンプトと重複するガード記述を確実に除去し、不要なトークン消費（1万トークン超）と長大コンテキストによる推論遅延（70秒超）、Discordメッセージ参照無効化（`code=50035`）を防止すること。
6. **【返信後バックグラウンドタスクの実行順序規約と直列化制御（BAN-143）】**:
   - 返信送信完了後の重いLLMタスク（長期記憶抽出 `extract_and_store_memory`、関係性一言所感生成 `_update_user_thought_async`、チャンネル要約更新）は、ローカルLLMへの同時リクエスト競合による深刻な遅延を防ぐため、必ず直列化して実行すること。
   - **初期遅延（Initial Delay）**: 返信直後は `MEMORY_EXTRACTION_INITIAL_DELAY_SEC`（デフォルト3.0秒）の待機を挟み、軽量な感情更新等の完了を優先させる。
   - **ユーザー返信最優先譲歩（Yield）とビジーループ・Heartbeat遮断防止**: バックグラウンドタスク実行前には必ず `_yield_to_user_replies` を呼び出し、後続のユーザー返信推論中（`_active_user_reply_count > 0`）のみならず、前処理（Web調査・文脈判定・事前分析）中（`_active_user_reply_turn_count > 0`）や返信キュー待機中（`_reply_queue.qsize() > 0`）を含むビジー状態（`_is_user_reply_busy()`）の間は即座に待機・譲歩する。タイムアウトを迎過しても強行実行せず、安全に待機を延長するか、返信完了イベント（`_user_reply_done_event`）の通知を待機してメインLLM/Visionモデル推論中の並行リクエスト競合を完全に遮断すること。その際、`_user_reply_done_event` がセット済みのままカウントが残る競合状態で `while` ループがノーディレイのビジーループに陥りイベントループを占有（Discord Gateway Heartbeat 遮断）しないよう、`event is not None and not event.is_set()` の場合のみ `event.wait()` で待機し、set 済みまたは None の場合は必ず `await asyncio.sleep(0.2)` を経由して他タスクへ確実に制御を譲ること。また、`_process_queued_message` の開始・終了、キュー投入時、および各推論呼び出しにおいて `_refresh_user_reply_done_event()` により `_user_reply_done_event` のライフサイクルを統一すること。
   - **相互排他・直列化制御**: `_ensure_background_llm_serialization` により、所感生成実行中は記憶抽出タスクを待機させ、記憶抽出実行中は所感生成タスクを待機させ、ローカルLLMの同時呼び出しを抑止すること。
7. **【事前分析直前のVRAM早期アンロード防止とモデル解放ライフサイクル（BAN-137）】**:
   - `_check_context_flow` の直後でユーティリティモデルを一律解放する際、直後の事前分析（Pre-reply Analyzer）で使用される `OLLAMA_MIDDLE_MODEL` は解放対象から除外すること。
   - 早期解放によって直後に同一の Middle-LLM が再ロードされ、無駄な待機時間（約12秒）が発生するVRAMスラッシングを防止する。
   - `OLLAMA_MIDDLE_MODEL` の解放は、事前分析が完了した直後（`OLLAMA_RELEASE_MIDDLE_MODEL_AFTER_ANALYSIS`）またはターン全体の終了時（`finally`）に確実に実施すること。
8. **【User-First Resolution における調査対象すり替え防止と全名詞走査要件（BAN-21, BAN-61, BAN-102, BAN-131）】**:
   - サーバーメンバー照合（User-First Resolution）によりWeb検索・外部調査をキャンセルする際、単一単語（`candidate_term`）のみの照合ではすり抜けが発生するため、`target_subject`、`candidate_term`、`named_terms` 全体および発言本文から抽出された固有名詞候補をすべて走査して Guild メンバー名（ニックネーム・ユーザー名）および DB プロファイルと照合すること。
   - いずれかの候補単語が実在メンバーと一致した場合、外部Web調査を即座にブロックし、`[USER_FIRST_RESOLUTION] BLOCKED: term='<term>' is guild member` とログ出力してサーバーメンバーを最優先すること。
   - ただし、調査対象がメンバーに一致しなかった場合、メッセージ全文から無関係な単語をメンバー解決して調査対象をすり替えたり、Web検索を不当にキャンセルしてはならない（例: 「10万ボルト 50mAをピカチュウから食らったら人間はどうなるの？」で「人間」をメンバー解決してボルトのWeb検索をキャンセルするなど）。
9. **【Pre-reply Analyzer LLM判定尊重とルール誤爆調停規則（BAN-115）】**:
   - Pre-reply Analyzer LLM が明確に `external_research=False`（調査不要）と判定した場合は、ルール側の単語一致フラグがあっても外部Web検索を実行せず、`reply_research_planner` を介して安全に通常の返答生成フローへフォールバックすること。
   - LLMの「調査不要」判断によるWeb検索の抑止理由（`[RESEARCH_PLANNER] Pre-reply Analyzer LLM decided external_research=False; suppressing rule-based research trigger: ...`）をログ出力すること。
10. **【外部調査返信におけるサマリー丸写し・一方的講釈の禁止と対話校正リトライ（BAN-168）】**:
   - 外部調査を伴う返信において、LLMが調査サマリー（`research_summary`）の文章を引き写して一方的な解説レポートを出力し、ユーザー発言へのリアクション（体験や感想への共感・受容）が欠如したまま送信されることを禁止する。
   - `_looks_like_raw_research_dump` により、サマリーからの20文字以上の連続一致または複数文一致を検出し、ユーザー発言が質問ではない日常報告・雑談である場合にリアクション語を欠く一方的講釈を確実に検知する。
   - 検知時は `_build_research_conversation_retry_prompt` により相手の発言へのリアクションや共感から始める自然な会話文への校正を命じるリトライを行い、過剰な講釈を省いた1〜3文の会話調返答を出力すること。
11. **【ふたば自発巡回タスク起動管理とユーザー返信優先度連携（BAN-143関連）】**:
   - `front/hutaba` に追加される自発スレッド巡回・投稿ループ（`_img2chan_proactive_post_loop`）は、`events.py` の `_ensure_background_tasks_started` において `HUTABA_PROACTIVE_POST_ENABLED` フラグに基づき安全に起動登録（`_start_background_task_if_needed`）すること。
   - 対象メソッドが未定義または無効な場合は安全に no-op とし、例外や不要なタスク生成を防止すること。
   - ふたば側の処理が Discord ユーザー返信を最優先できるよう、`_is_user_reply_busy()`（`_active_user_reply_count`, `_active_user_reply_turn_count`, `_reply_queue` 監視）や `_yield_to_user_replies`（および `_user_reply_done_event`）との連携により、ユーザー返信のキュー待機・前処理（Web調査・事前分析）・生成中は確実に待機・譲歩する直列化・優先度制御を破綻なく動作させること。
12. **【事前分析（`topic_origin`）による誤BREAK補正・内省メモ注入と並行スレッド誤警告防止（BAN-90, BAN-136）】**:
   - `_check_context_flow` がタイムアウト等で誤って `BREAK` と判定した場合でも、事前分析（`_analyze_pre_reply_context`）で `topic_origin`（話題の起点・背景）が特定された際は、`_format_reply_deliberation_note` の `[返答前の内省メモ]` に `topic_origin` を確実に注入すること。
   - `_generate_break_reply_from_memory` において、`topic_origin` に含まれるユーザー名やトピックと重複するスレッドを `active_threads_data` から除外し、直前の会話の続きやツッコミである発言を「別スレッド（混同禁止）」として不当に警告・文脈切断しないこと。
   - `build_break_prompt_parts` に `topic_origin` を渡し、プロンプト内の「別話題である可能性があります」を「直前の会話を踏まえた発言・ツッコミ」へと安全に補正すること。
13. **【返信見送り時（`ignored=True`）の受動的長期記憶抽出および要約更新（BAN-143関連）】**:
   - クールダウンや確率制御により返信を見送った通常メッセージ（`ignored=True`）であっても、発言に明確な予定・食事・行動宣言（「〜食べようかな」「今日は〜」等）が含まれる場合、または一定間隔（`MEMORY_PASSIVE_SUMMARY_INTERVAL = 15`）に達した際は、`_maybe_schedule_passive_memory_update` によりバックグラウンドで受動的長期記憶抽出（`maybe_extract_passive_channel_memory`）およびチャンネル要約更新（`maybe_update_channel_summary`）を実行すること。なお、`MEMORY_PASSIVE_IDLE_GATE_ENABLED`（既定 `True`）が有効な場合は即時実行せず保留キュー（`front/discord/passive_memory_queue.py`）へ積み、ドレインループが会話の切れ目で順次実行する（詳細: §79）。
   - バックグラウンドタスクは `_yield_to_user_replies` と `_bg_llm_lock` によりユーザー返信を最優先に譲歩し、同時LLM呼び出し競合を完全に遮断すること。
14. **【困りごと・意見募集のWeb調査連携と自己投影逃げ・長文丸写しリトライ（BAN-141, BAN-168）】**:
   - ユーザーが困りごとや意見募集、解決策の模索をしている場合（`consultation_flag` / `consultation_problem_solving`）、Web調査による解決ヒント取得が必要なため、Pre-reply Analyzer LLM による調査抑制（`should_suppress_research_by_llm_intent`）から保護し、`final_mode` を `browser_search` にルーティングすること。
   - 相談・困りごと返信（`consultation_flag`）において、「私も〜で困ったことあるんですよ」「僕も〜」といった表面的な共感のみで具体的な解決策が欠落している自己投影逃げ（`_CONSULTATION_SELF_PROJECTION_RE` および動的Config `BOT_FIRST_PERSON` / `OLLAMA_BOT_DISPLAY_NAME` かつ解決マーカーなし）、または240文字超の長文解説・検索サマリー25文字以上の丸写しを `_looks_like_consultation_evasion_or_lecture` で検知すること（特定キャラ名への固定依存を排除し、標準一人称および動的設定に対応）。
   - 検知時は `_build_consultation_solution_retry_prompt` により、調査結果から具体的な解決策・代替案・ヒントを1〜2点だけ選び、1〜3文（60〜160文字程度）の簡潔な会話調でアドバイスする再生成リトライを実行すること。
15. **【複数人雑談における非連続メッセージ分離とRecency Bias防止（BAN-168, BAN-177）】**:
   - 複数人が同時に会話しているチャンネルにおいて、直前の無関係な別ユーザーの発言語彙を引きずるRecency Bias（直前語彙の誤結合）および「置いてけぼり」等のメタ逃げ応答を防止すること。
   - `format_discord_context_line_with_relation` および `format_context_lines_with_relation_labels` により、会話履歴の各行に返信先参照（`reference`）に応じた構造化ラベル（`[>>ユーザー名 への返信]` / `[独立発言]`）を付与し、モデルが返信親子関係と独立した発言を明示的に識別できるようにすること。
   - `build_different_author_boundary_note` / `_apply_different_author_boundary_note` により、返信対象メッセージ直前の発言者が異なり、かつ引用・返信関係がない場合、プロンプトに境界ガード（`※直前にある別ユーザーの発言（〇〇の発言）は別件の話題です。返信対象である {target_author} の発言内容にのみ集中し、直前発言の語彙を混入させないでください。`）を確実に注入すること。さらに、直前メッセージより前の会話履歴（`prior_context_items`）が存在する場合、「〇〇の話題が△△に繋がる」等と直前の別話題と対象メッセージを無理やり関連付けたり合体（キメラ合成）させることを厳禁とし、直前発言より前の会話文脈および対象者の発言の続きとして反応させるガード指示を付加すること。
   - **System内心メモの別ユーザー誤認防止・リプライ親探索除外・ステールメモ残留防止**:
     - `channel_context_cache` 内に保存される `role="system"`（`System: (内心のメモ: ...)`）は人間の発言ではないため、`build_different_author_boundary_note`（別ユーザー境界注記判定）および `_apply_different_author_boundary_note` の履歴走査において別ユーザーとして誤判定してはならず、直前の実際の発話（人間ユーザーまたはBot）を参照すること。
     - `find_reply_parent_from_cache`（リプライ親探索）においても `role="system"` や `(内心のメモ` は探索対象から確実に除外し、また存在しない `target_message_id` が指定された際にキャッシュ末尾の無関係な発言やSystemメモを親として誤返却しないよう安全に `None` を返すこと。
     - `recent_context_items` では、`min_keep` による古い履歴救済時に期限切れの `role="system"` 内心メモを保持対象から除外し、有効期間内のSystemメモについても最新の1件のみに限定することで、長大な内心メモの多重残留によるプロンプト長圧迫を防止すること。
   - `looks_like_incomplete_topic_opener` および `collect_same_author_burst_texts` により、『〇〇さあ』『〇〇ってさ』『〇〇なんだけど』等の未完結な話題切り出し短文で返信トリガーが発火した際、直後に同一話者が連投したキャッシュ内の後続メッセージ（2行目・3行目等）を自動待機・回収（`original_user_text` / `effective_user_text` へ改行結合）し、話題切り出し短文単体への誤った先走り返信や未来メッセージとしての切り捨てを防止すること。
   - `looks_like_meta_ignorance_reply` および `sanitize_meta_ignorance_reply` により、「置いてけぼりになっちゃいます」「急に〇〇と言われても分からない」等のメタな無知・疎外感表明を検知し、等身大の共感・相槌へと安全に書き換えること。
16. **【メインモデル実行直前の middle-llm 自動アンロードと VRAM 最適化規約（BAN-170）】**:
   - `_call_reply_model_or_fallback` の開始直後（推論リトライ試行ループに入る前）に、`OLLAMA_MIDDLE_MODEL` で設定されたユーティリティモデル（`middle-llm` 等）を `release_ollama_model` で確実にアンロードすること。
   - 直前の事前分析（Pre-reply Analyzer）やWeb調査判定で GPU にロードされた `middle-llm` を解放してからメインモデル（27B等）を呼び出すことで、VRAM 競合によるメインモデルの CPU オフロード（70%等）低速固定化を防止し、メインモデルの利用可能 VRAM を最大化（最大GPUオフロード）すること。
   - `research_events.py` におけるモデル呼び出しタイムアウト（`ReplyModelTimeoutError`）発生時は、`except` ブロック内で `_release_middle_model_if_needed()` を実行してから `_send_timeout_fallback_reply` を送信して安全に return すること。タイムアウト処理構文が正常系フローへ漏出・多重解放するインデント事故を絶対に起こさないこと。
17. **【スラング自動調査・DB登録コマンド `/slang` の仕様と運用規約（項目47, 50, 560）】**:
   - スラッシュコマンド `/slang`（メソッド名: `slash_slang`）は、ネット掲示板・コミュニティ特有のスラングをWeb検索（`research_dispatch`）および LLM（`call_ollama_json` / `middle-llm`）で自動調査・構造化解析し、`memory.db`（`load_slangs_from_db` / `upsert_slang`）へ永続化する。
   - **アクション仕様**:
     - `learn`: 単語のWeb調査とLLM解析を行い、DBへ登録・更新（管理者専用 `is_bot_admin_user`）。処理開始および完了ログ（`[slang_admin] Starting slang research ...` / `[slang_admin] Successfully learned slang ...`）と登録結果Embedを出力。
     - `show`: 登録済みスラングの詳細情報（カテゴリ、検索クエリ除外、固有名詞判定、意味、Bot向けガイダンス注記）をEmbedで表示。未登録時は登録方法を案内。
     - `list`: 登録済みスラングの総件数および単語一覧プレビュー（25件超は省略表示）をEmbedで表示。
   - **検索ノイズ・固有名詞誤読防止（項目47, 50）**:
     - 質問の前置き略語（`prefix_slang`: すみフラ、うろフラ等）やリアクション定型句（`reaction_meme`: なそ等）は `strip_from_query=True` として検索語から除外しノイズを防止する。
     - 単なる俗語・前置きで作品名やキャラ名等の固有名詞でない場合は `is_proper_noun=False` とし、Bot向けガイダンス（`guidance`）によりキャラクター名と誤認させない注意書きをプロンプト注記へ反映する。
   - **メソッド命名規約（項目560）**:
     - `@app_commands.command(name="slang")` に対し、メソッド名は `slash_slang` を厳格に適用すること。
18. **【2段階Visionキャプション・パイプラインおよびGPU VRAM即時解放規約（BAN-15, BAN-170, BAN-180）】**:
   - Discord に画像が添付された際、返信生成モデル全体をVisionモデルに差し替えてしまうとメインモデルのペルソナ・口調が失われ、GPU VRAMにVisionモデルが残留してメインモデルと競合（CPUオフロード低速化）する。
   - `build_message_media_context` 内の前処理として `describe_images_with_vision_model`（`qwen3-vl:8b`等）を呼び出し、客観的キャプション・文字起こしのみを抽出した上で、処理完了時（成否・例外問わず `finally`）に直ちに `release_ollama_model(vision_model, timeout_sec=5.0)` でアンロードすること。
   - Visionキャプション時のタイムアウト初期値はCold Start（モデル初回ロード＋画像エンコード＋推論）に耐えられるよう `60.0` 秒（`OLLAMA_VISION_DESCRIBE_TIMEOUT_SEC`）とし、15秒等の短時間でのタイムアウトによる「中身が見えない」誤返信を防止すること。
   - KVキャッシュの確保負荷とVRAM消費を最適化するため、コンテキストサイズは `4096`（`OLLAMA_VISION_NUM_CTX`）を指定して `call_ollama` に渡すこと。
   - キャプション抽出成功時は `MediaBundle.images` を空リストとしてメインモデル（テキストLLM）に渡し、`analysis_text`（`添付画像{idx}の解析内容:\n{desc}`）経由で画像内容を伝搬させることで、メインモデル本来のペルソナと口調で返信を生成すること。
   - `_call_model` においても `VISION_PIPELINE_MODE == "caption_then_main"` かつメインモデルが非Visionの場合は画像を切り離してメインモデルを呼び出し、モデル差し替えによるペルソナ喪失とVRAM競合を多重防御すること。
   - 音声・動画も画像と同様に前処理キャプション方式（`message_media_av.py`）に従い、メインモデルの介入前に客観的テキスト化して `analysis_text`（`添付音声{idx}の文字起こし:\n{text}` / `添付動画{idx}の解析内容:\n{caption}`）に注入すること。メディア処理の失敗やサイズ超過時にもメイン返信ループを中断させてはならず、例外を安全に捕捉してログ出力に留めること。
19. **【画像検索コマンド `/image_search` およびコンテキストメニュー「画像検索」の仕様と運用規約（BAN-161, BAN-162）】**:
   - スラッシュコマンド `/image_search`（メソッド名: `slash_image_search`）およびメッセージ右クリック・アプリメニュー「画像検索」（メソッド名: `context_image_search`）は、指定された画像添付、画像URL、またはチャンネル履歴（過去10件）/対象メッセージから画像URLを検出し、画像検索（Google Lens等）を実行して結果をEmbedで送信する。
   - **タイムアウト防止とメソッド名規約（BAN-161, BAN-162）**:
     - 検索実行前に必ず `await interaction.response.defer(thinking=True)` を呼び出し、Discord API の3秒制限タイムアウトを防止すること。
     - コマンドメソッド名は規約に基づき `slash_image_search` および `context_image_search` を厳格に適用すること。
   - **画像コンテキスト自動補完（Orchestrator連携）**:
     - 通常の会話返信時、`DiscordAdapter.build_reply_task` および `reply_core.py` において、受信メッセージおよび返信先（`latest_ref`）の画像URLを検出し `extra_context["image_url"]` に保持・伝搬させることで、エージェント推論時に自動補完連携を可能とすること。
   - **コンテキストメニュー登録規約（BAN-161, TypeError防止）**:
     - Discord.py ではクラスメソッドに `@app_commands.context_menu` デコレータを直接付与すると `TypeError: context menus cannot be defined inside a class` が発生し起動時クラッシュするため、デコレータは付与せず通常の非同期メソッド（`context_image_search`）として定義すること。
     - コンテキストメニューとしての登録は `OllamaChatCog.__init__` 内で `app_commands.ContextMenu(name="画像検索", callback=self.context_image_search)` としてインスタンス化（`self._image_search_menu`）し、`OllamaChatLifecycleBaseMixin._context_menus()` に含めてライフサイクル管理（登録・アンロード）を行うこと。
   - **構造化ロギングと観測性（BAN-161, BAN-162, 項目114）**:
     - コマンド受付、対象画像URL解決、実行開始・成否・フォールバック、Embed送信に至る全フェーズで構造化ログ（`[IMAGE_SEARCH_CMD]`, `[IMAGE_SEARCH_MENU]`, `[IMAGE_SEARCH_EXEC]`, `[IMAGE_SEARCH_EVENT]`）を出力し、コンソールおよび `bot.log` での調査追跡性を担保すること。
   - **動的Embedフッター表示（特定キャラ名直書き防止）**:
     - 検索結果Embedのフッターテキストは、`OLLAMA_BOT_DISPLAY_NAME` または `BOT_FIRST_PERSON` を反映し（例: `{名前}画像調査システム`）、未設定時はデフォルトの `"画像調査システム"` を設定すること。特定キャラ名のハードコードを禁止し、マルチペルソナ環境に対応すること。

20. **【返信先（リプライ）画像の自動解決および User-First Resolution 画像検索保護規約（BAN-21, BAN-161関連）】**:
    - 画像レスに対して「これ誰？」「元ネタなに？」と返信（リプライ）された際、受信メッセージ単体ではなく返信先（`message.reference`）のメッセージから画像を自動解決すること（`resolve_message_with_media`）。
    - `reference.resolved` がキャッシュされている場合はそれを優先し、未キャッシュの場合は `channel.fetch_message(ref.message_id)` により非同期フェッチして画像を取得する。
    - サーバーメンバー照合（User-First Resolution）において、返信先ユーザー名（例: 『雑菌』さん）等に反応して画像検索リクエストが誤爆ブロック（`BLOCKED`）されることを防止するため、`is_image_search`（`rule_info["mode"] == "image_search"` または `"image_search_request" in rule_info["rule_reasons"]`）の場合はメンバー名一致による外部調査キャンセルをバイパスし、画像調査を継続すること。
    - `_resolve_research_with_deepdive` において、`mode == "image_search"` の場合は `resolve_message_with_media` で解決した返信先の画像URLを `research_input` に設定して `research_dispatch` に引き渡すこと。また `_normalize_research_mode` の許容リストに `"image_search"` を含め、誤って `simple_search` にフォールバックさせないこと。

21. **【Web調査失敗時における会話型質問へのLLMフォールバック制御および調査コンテキストサニタイズ（BAN-136, BAN-158, BAN-175）】**:
    - Web調査（URL読み取りや検索等）が HTTP 404 やタイムアウト等で失敗（`_is_research_result_insufficient`）した場合でも、直前会話やコンテキスト内に情報が存在し、かつユーザーが会話型の質問（「どんな内容だった？」「どういうこと？」等）をしている場合は、機械的な固定文（「URL先まで確認したけど、十分な情報は取れなかったんですよ…！ 理由はHTTP 404。」等）で即終了させず、手元の会話コンテキストを踏まえた通常LLM推論（キャラクターらしい自然な返答）へ安全にフォールバックすること。
    - ただし、URL単体貼り付けや明示的なURL確認命令（「URL」「リンク」「このサイト」「そのサイト」「記事見て」「ページ見て」）の場合は、引き続き `_build_research_failure_reply` による失敗定型文を返信すること。
    - `_build_research_context_text` で調査用コンテキストテキストを構築する際、System内部メモ行（`System: (内心のメモ: ...)` や `System:`、`system:`）を除外して余計なURLの漏洩・誤検知を遮断すること。

22. **【may.2chan.net リサーチ判定連携および複数URL指定時の先頭1件限定規約（項目172, 179, 184）】**:
    - ふたば掲示板スレッド（`img.2chan.net` および `may.2chan.net`）のURLが入力された際、調査判定で `browser_read_url` への誤流出によるレイアウト崩れを防ぎ、確実に `img_thread` モードとして解決すること。
    - メッセージ内に複数のスレッドURLや汎用URLが混在して入力された場合、意図しない後続URLの採用や混乱を防止するため、スレッドURLリストの先頭1件のみを確実に `query` / `target_url` に正規化・固定して採用すること。
    - 他モジュールの実装完了を待たずに単体完結できるよう、`_get_img2chan_helper` 経由のドメインヘルパー連携および正規表現（`r"https?://(?:img|may)\.2chan\.net/b/res/\d+\.htm"`）による多重フォールバックガードを担保すること。

23. **【ファクトチェック・外部調査における比喩・ミーム解釈ガード、クエリ表記維持・スラング客観化、およびノイズ引用・人物誤認防止（項目75, 118, 148, 149, 150）】**:
    - **比喩・ネットミーム・スラングの字義通り解釈の厳禁**: 対象文章が比喩表現やネットスラング、誇張表現、ジョークである場合（例: 「天にも昇る心地」等）、言葉通りの物理的・客観的事実として真偽判定を行ってはならない。文脈分析（`_analyze_fact_check_context`）において比喩・ミーム性を検出し、等身大のキャラクター解釈で受け止めること。
    - **固有名詞表記維持と口語スラング客観化**: 検索クエリ抽出において、作品名・キャラ名・固有名詞の表記を勝手に一般的な単語へ書き換えてはならない。また、口語の感情語（「ヤバい」「クソ」等）は客観的検索語へ正規化（`_normalize_search_query_slang`）すること。
    - **ノイズ記事タイトルの引用抑止と人物誤認防止**: 検索結果のスニペットに含まれる無関係な広告・ノイズ記事タイトルを無批判に回答本文に列挙したり、無機質な名詞・作品名を実在人物（「〇〇さん」）と誤認して回答してはならない。

24. **【ContextMenu コールバックの引数シグネチャ制約（TypeError防止）および送信後エラー誤爆防止（response_sentガード）（項目151, 153）】**:
    - `app_commands.ContextMenu` のコールバックは、必ず `(self, interaction: discord.Interaction, message: discord.Message)` の2引数シグネチャ（self除く）を厳守すること（追加引数を定義すると Discord.py のディスパッチで `TypeError` が発生する）。
    - 特殊アクションやコマンドにおいて、ユーザーへのメッセージ送信が完了（`response_sent = True`）した後に、副次処理（メモリ保存・感情更新・ログ出力等）で例外が発生した場合に、外側の `except` で「エラーが発生しました」とエラーメッセージを二重送信・誤爆してはならない。送信完了フラグを管理し、副次例外はログ出力のみで安全に分離すること。

25. **【歌唱機能（Singing Workflow）における Chrome MCP 統合検索・クエリ優先順位と多重防御歌詞抽出（項目142, 168）】**:
    - `sing.py` における歌詞検索では、Chrome MCP ブラウザ検索（優先）と HTTP 直接検索（フォールバック）を自動切り替えること。
    - 検索クエリは「完全一致曲名 歌詞」「アーティスト名 曲名 歌詞」「読点・記号置換」など多角的に生成（`_generate_singing_search_queries`）し、検索ノイズ（目次アンカー等）を排除した多重防御抽出を行うこと。

26. **【ステール（陳腐化）メッセージ送信抑止ガードと遅延返信の直接返信強制（項目73, 116 / §95更新）】**:
    - 外部調査（Chrome MCP）やLLM推論遅延に伴い、返信が生成されるまでにチャンネル上で会話が進行した場合のステールガードを徹底すること。自発返信で120秒超かつ新規人間メッセージ2件以上の場合はメッセージを破棄して話題の割り込み・遅延投稿を防止すること。
    - 間に人間発言が挟まった遅延返信（`human_gap >= 1`）では60秒以上（`REPLY_ELAPSED_SEC_THRESHOLD`）、直下応答（`human_gap == 0`）では300秒以上（`REPLY_GAP_ZERO_ELAPSED_SEC_THRESHOLD`）経過した場合に、エアリプを禁止し元の発言への明示的な In-reply-to（直接返信 `message.reply`）を強制して対話の流れを保護すること（詳細: §95）。

27. **【`[HH:MM]` タイムスタンプ話者分割および検索クエリサニタイズ（BAN-163, BAN-174）】**:
    - 会話履歴（`context_lines`）から話者名を抽出する際、`[22:00] 話者名: 本文` のような先頭タイムスタンプ `^\[\d{1,2}:\d{2}(?::\d{2})?\]\s*` を除去してからコロン分割し、話者名が `[22` などに誤分割される不具合を防止すること。
    - Web調査判定（`reply_research_decider`）でモデルが返した `search_query` から、ユーザー発言本文に含まれていないロール名（`Assistant`, `User`, `System`, `Bot` 等）や対話相手の名前を自動除去し、不要な語彙が混入した検索が実行されることを防止すること。

28. **【削除済み返信対象メッセージの返信破棄規約（NotFound / 50035 Unknown message 対策）】**:
    - ユーザーが投稿直後にメッセージを削除した場合、`_reply_to_message` における直接返信呼び出し時に `discord.NotFound` または `discord.HTTPException`（`code=50035` かつ `Unknown message`）が発生する。
    - メンション（`is_direct=True`）以外の通常の自発・会話返信（`is_direct=False` / `drop_if_target_deleted=True`）においては、チャンネル通常投稿へ切り替えずに `ReplyTargetDeletedError` を送出して返信を破棄（`_send_reply` は `return None`）し、取り消された発言への不適切な言及や会話破綻を防止すること。
    - メンション返信（`is_direct=True`）時のみ、既存どおりチャンネル投稿へフォールバックしてユーザーへの応答性を維持すること。

29. **【Prospective Memory（未来予定・自発発話・リマインド）登録および定期発火背景ループの仕様と運用規約（BAN-143, BAN-154）】**:
    - **会話からの未来イベント・自発意図の自動抽出・登録（`_maybe_extract_and_store_prospective_memory`）**:
      - 返信完了後の背景タスク枠内において、中間モデル（`call_ollama_json` / `OLLAMA_MIDDLE_MODEL`）を用いてユーザー自身の予定・未来イベント・約束・リマインド希望を構造化抽出（`has_future_event`, `event_text`, `when_text`, `due_date`, `cue_keywords`, `action_type`, `intent`, `trigger_timing`, `kind`, `confidence`）する。
      - 登録条件: `has_future_event is True` かつ `confidence >= 0.7` かつ `due_date` が未来日付（本日以降）。
      - 期日設定（動的算出）:
        - `same_day_morning`（当日朝の応援・気遣い）: イベント当日 08:30 JST（期限: 当日18:00）。
        - `same_day_evening`（当日夜の労い）: イベント当日 20:00 JST（期限: 翌日正午）。
        - `next_day_morning`（事後確認・感想尋ね・デフォルト）: イベント翌日 09:00 JST（期限: 3日後）。
      - 意図（`intent`）と種別（`kind`）の汎用化: LLMが抽出した具体的な発話意図を優先採用し、未指定時は `action_type` に応じた自然な文面を生成。種別も `time_based` / `event_based` に対応。
      - 重複・上限ガード（BAN-154）: 同一ユーザーの pending レコード（`list_pending_prospective_memories`）を取得し、`cue_keywords` の重複、または件数が `cfg_int("FOLLOWUP_MAX_PER_USER", 5)` 以上の場合は登録を見送り `log.info` で理由を記録（サイレントドロップ厳禁）。
      - 直列化と譲歩制御（BAN-143）: 実行前には `_yield_to_user_replies` を呼び出し、`_is_memory_extraction_active = True` で所感生成等の同時LLM呼び出し競合を遮断すること。
    - **定期発火背景ループ（`_prospective_followup_loop`）**:
      - `_ensure_background_tasks_started` において `_prospective_followup_task`（周期15分、`PROSPECTIVE_FOLLOWUP_INTERVAL_SEC`）として登録・監視する。
      - 発火時、`_is_user_reply_busy()` を確認し、ビジー状態の場合は次回へ譲歩する。
      - `list_due_prospective_memories` により期日到来レコードを取得し、チャンネルごとに1件、人格システムプロンプト（`_reply_system_prompt()`）を用いて自発発話（事後確認のみならず、応援・労い・リマインド等を含む目的・意図に即した自然な声掛け）を生成する（intentそのものを復唱させない指示を厳格に付与）。
      - 送信成功後に `mark_prospective_triggered(record_id)` を実行。送信失敗時は最大3回まで再試行すること。

30. **【静かな時間帯（生活リズム）における返信抑制・遅延仕様（BAN-139）】**:
    - **通常発言（非メンション）の抑制**:
      - `BOT_QUIET_HOURS_ENABLED` かつ `is_in_quiet_window(now, start, end)` が真の場合、深夜早朝の通常発言に対して返信キュー投入を見送り、返信タスクの起動を遮断する。
      - サイレントドロップを防止するため、見送り時は必ず `log.info("message skipped: reason=quiet_hours (non-mention ignored during sleep window)")` を出力し、`_record_unreplied_message` に記録すること。
    - **メンション・直接リプライの人間らしい応答調整**:
      - 静かな時間帯であってもメンションや強制返信（`force_response=True`）は応答を維持するが、以下の生活リズム保護調整を適用する：
        1. **トークン数（`num_predict`）の半減**: `_reply_num_predict` において通常の半分（`max(64, base_val // 2)`）に抑制し、深夜帯らしい簡潔な返信とする。
        2. **人間らしい応答遅延（sleep）**: メッセージ生成・送信前に `await asyncio.sleep(random.uniform(2.0, 5.0))`（`BOT_QUIET_HOURS_MIN_DELAY_SEC` / `BOT_QUIET_HOURS_MAX_DELAY_SEC`）の待機を挟み、即座の返信による不自然さを排除する。

31. **【返信送信作法（タイピング表示・文単位分割送信・相槌リアクション化）のガード順序と仕様（BAN-168）】**:
    - **送信前ガードの順序厳守（BAN-168）**:
      - 陳腐化判定（stale detection）、60秒超過時の直接リプライ強制、削除済みメッセージ破棄（`ReplyTargetDeletedError`）等のすべての送信前ガードを通過した後に、送信本体の拡張処理を実行すること。
    - **純粋関数 `_split_reply_text` による文単位分割**:
      - 返信文を文末記号（`。`, `！`, `？`, `\n`）を基準に最大 `REPLY_SPLIT_MAX_CHUNKS`（デフォルト3）個に分割する。
      - コードブロック（```` ``` ````）内および URL は途中で絶対に分割せず保護する。
      - 分割数が上限を超える場合は、末尾チャンクに余りを結合する。
    - **タイピング表示付き分割送信（`REPLY_SPLIT_ENABLED`）**:
      - 先頭チャンク: 既存ロジック（直接リプライ要否に従う）で送信。
      - 2つ目以降のチャンク: `async with channel.typing():` の中で `len(chunk) * REPLY_TYPING_SEC_PER_CHAR` 秒（0.8〜3.0秒にクランプ）待機後に通常送信。
      - 送信例外発生時は、残りの未送信チャンクを1つにまとめて即時送信する安全なフォールバックを設けること。
    - **相槌のリアクション化（`REPLY_REACTION_ONLY_RATE`）**:
      - 返信文が12文字以内の相槌パターン（「うん」「そうだね」「なるほど」等）に合致し、かつ `random.random() < REPLY_REACTION_ONLY_RATE`（デフォルト0.0）の場合、文章送信を行わず `_safe_add_reaction` で感情に応じた適切な絵文字（👍, 👀, 😊, 😮, 😢 等）を付与して終了する。
      - メンションや強制返信（`is_direct=True`）時はリアクション化から除外し、確実にテキストメッセージとして返信すること。

32. **【調査判定の統合利用と感情・所感採点の間引き仕様（BAN-115, BAN-141, BAN-143, BAN-168）】**:
    - **調査判定の統合バイパス**: Pre-reply Analyzer による統合判定（`intent_info["research_decision"]`）が存在し、かつ困りごと・意見募集の調査保護フラグ（`consultation_flag`）が立っていない場合、`REPLY_RESEARCH_DECISION_MODEL` の単独呼び出しを行わず統合判定を採用して二重推論を解消する。`intent_info["research_decision"]` が未設定または `None` の場合は従来経路へフォールバックする。
    - **感情LLM採点の間引き**: `EMOTION_LLM_SCORE_INTERVAL`（デフォルト3）および `EMOTION_LLM_SCORE_SKIP_PEAK`（デフォルト0.20）により、一定間隔かつピーク感情変化が閾値以上の場合のみ Phase 2 LLM 採点を実行し、それ以外は Phase 1 ヒューリスティック採点のみで済ませる。
    - **所感生成の間引き**: `_ensure_background_llm_serialization` 内の `_serialized_update_thought` において、`BG_THOUGHT_UPDATE_INTERVAL`（デフォルト2）によるゲートを配備し、所感生成の実行間隔を制御する。
    - **呼び出し量の可視化ログ**: 1ターンの返信処理完了時に `[LLM_CALL_BUDGET] turn calls: analyzer=X research_decision=Y emotion_score=Z main=A memory=B thought=C` を出力する。

33. **【単一プロセス起動ロックのOS互換化仕様（Windows / Unix）】**:
    - **ロック取得関数（`_acquire_single_instance_lock`）**:
      - 一時ディレクトリ取得には `tempfile.gettempdir()` を使用し、`/tmp` への直書きを禁止。
      - Unix環境では `fcntl.flock`（`LOCK_EX | LOCK_NB`）、Windows環境では `msvcrt.locking`（`LK_NBLCK`）を使用して排他制御を実施。
      - いずれも利用不可能な環境では警告ログを出力し、例外終了させずに `fd` を返して続行する安全なフォールバック機構を備えること。
    - **二重起動抑止ライフサイクル**:
      - `main.py` のエントリポイントにおいて、起動ロック取得失敗時（二重起動検知時）は標準エラー出力にエラーメッセージを出力し、ステータスコード `sys.exit(1)` で安全に終了すること。

34. **【背景タスク例外の集計レポーター組み込みと管理者DM通知仕様】**:
    - **共通例外レポーター（`lib.error_report`）連携**:
      - `events.py`（受動的長期記憶抽出・感情更新・キューワーカー・タスク完了コールバック）、`research_events.py`（リサーチディスパッチ・プロビジョナル返信・バックグラウンド要約タスク）、`reply_core.py`（所感生成・エピソード保存・長期記憶抽出・チャンネル要約・内省タスク）等の背景タスクにおける `except` 節および done callback に `report_error(site, exc)` を組み込み、サイレントな例外握りつぶしを防止する。
      - 既存の例外制御フロー（握りつぶし、リトライ、フォールバック）は変更せず、既存のログ出力直後に `report_error` を呼び出す。
      - `lib.error_report` 未導入環境や単体テスト環境を考慮し、安全な `try-import`（`except ImportError: def report_error(site: str, exc: BaseException) -> None: pass`）を適用する。
    - **管理者DM通知ハンドラ（`front/discord/cog.py`）**:
      - `OllamaChatCog.__init__` の末尾において、`get_error_reporter().set_notifier(_discord_error_notifier)` により通知コールバックを登録する。
      - 集計閾値（`ERROR_REPORT_NOTIFY_THRESHOLD`）到達時に、管理者ユーザーID（`self.admin_user_ids` または `BOT_ADMIN_USER_IDS` / `ADMIN_USER_IDS`）へ `⚠️ **[Discord AI Bot 障害検知]**` メッセージを非同期タスク（`asyncio.create_task`）経由でDM送信する。

35. **【送信前意味検査・苛立ちクールダウン・文脈圧縮・訂正学習記録の統合仕様（BAN-139, BAN-143）】**:
    - **送信前意味検査（`front/discord/reply/semantic_guard.py`）**:
      - `assess_reply_risk` により、今ターンの訂正有無（`turn_has_user_correction`）、否定済みレジストリ（`denied_claims`）の存在および部分文字列即時一致（8文字以上）、直前Bot返信との類似度（`similarity >= 0.35`）を検出し、危険信号を判定。
      - リスク検知時は中位モデル（`inspect_reply_semantics`）により、①否定済み主張の言い換え再主張（`reasserts_denied`）、②主語・立場の取り違え（`subject_swap`）、③直近ユーザー発言との矛盾（`contradicts_latest_user`）をJSONで厳密検証。
      - 違反時は再考注記（`[再考注記: ...]`）を付与して1回だけ再生成。再生成後も違反の場合は安全にリアクションフォールバック（絵文字リアクション付加、本文空送信）へ切り替える。
    - **苛立ち検出とクールダウン制御（`front/discord/common/frustration.py`）**:
      - 怒りマーカー（💢、感嘆符3連以上、語気荒い表現等）を計数し、10分以内のユーザーシグナル履歴（訂正回数、breakdown連続回数、怒りスコア）を追跡。
      - 訂正回数2回以上、怒りスコア4以上、または2回連続breakdown検知時にクールダウン（デフォルト600秒）を開始。
      - クールダウン発動中は、`events.py` において非メンション通常発言を自動抑制（`reason=frustration_cooldown`）し、ユーザーの苛立ち・泥沼化を未然に防止（メンション時は返信維持）。
    - **短文化謝罪（泥沼化防止）**:
      - 訂正または怒りマーカー検知時に、Bot返信が80文字超の長文謝罪・的外れな解説になっている場合、簡潔な短文謝罪（60文字以内）へ整形し、泥沼化・不毛な謝罪ループを遮断。
    - **文脈注釈と要約圧縮（`front/discord/reply/context_compact.py`）**:
      - 会話履歴読み込み時に `annotate_context_lines` を介して否定済み発言に注記（`（※この内容はユーザーが否定済みです）`）を付与。
      - 履歴行数が閾値（`CONTEXT_COMPACT_TRIGGER_LINES`=40）を超過した場合、古い履歴を要約マーカー（`（これより前のやり取りは要約に圧縮されています）`）に畳み、最新 `CONTEXT_COMPACT_KEEP_RECENT`（12行）のみを保持して長大な生ログによる前提汚染を防止。
    - **訂正学習フィードバックと状態更新（`_record_correction_feedback_if_needed`）**:
      - ユーザー訂正発生時、`memory_store.add_feedback_item(..., feedback_type="user_correction")` を呼び出して学習データとして蓄積。
      - `memory_store.get_conversation_state` / `set_conversation_state` により、同一claimについて1時間以内の重複登録を抑止。
      - 同一claimが3回以上繰り返された場合は `[CORRECTION_REPEAT]` 警告ログを出力し、否定済みレジストリ（`register_denied_claim`）にも自動登録。
      - なお、会話状態メモの定期抽出（`_maybe_update_conversation_state`）における `recent_events` は保存前に履歴行と決定的に照合（`verify_recent_events`）し、時刻が一致する履歴行の話者を正として裏付けのない出来事を遮断する（詳細: 項目40）。

36. **【固有名詞グラウンディング検査と再考リトライ・文除去サニタイズ仕様】**:
    - **会話履歴・コンテキストの語彙抽出と許可集合構築**:
      - 返信生成パイプライン（`_generate_normal_reply`）において、ユーザー発言（`runtime.original_user_text`, `runtime.effective_user_text`）、会話履歴（`runtime.history`, `runtime.context_lines`）、およびBot名から英数字・カタカナ・漢字トークン（`[ァ-ヶーa-zA-Z0-9_\u4e00-\u9fff]{2,}`）を走査し、`allowed_context_terms`（許可語彙集合）を構築。
    - **未グラウンディング人名・捏造比喩の検知（`find_ungrounded_person_names`）**:
      - `DISCORD_NAME_GROUNDING_ENABLED`（デフォルトTrue）のもと、モデル返信内の人名・固有名詞を検査。
      - 会話履歴に存在しない中黒連結フルネーム（例: `アダム・リゲイ`）や、比喩・人物文脈（「〜の二番煎じ」「〜選手」「〜監督」等）と共起する架空人名のハルシネーションを確実に検出。
    - **再考注記付きリトライと文除去サニタイズ（`strip_ungrounded_person_sentences`）**:
      - 違反検知時は、`[再考注記: 直前の返信候補には会話の文脈に存在しない人物名『...』が含まれていました。会話履歴に登場した単語だけを使うか、人名を出さずに描写だけで返信してください。「〜の二番煎じ」のような言い回しで新しい人名を作らないでください。]` をプロンプト末尾に付加して再生成リトライを実行。
      - 再生成後も未グラウンディング名が残存し、かつ `DISCORD_NAME_GROUNDING_STRIP_FALLBACK`（デフォルトTrue）が有効な場合、違反名を含む文のみを除去し、残りの安全な文章を採用。
    - **多重防御とモック・単体完結設計**:
      - `harness.agent.prompt_parser.parser.validation` および `cleaner` からのインポートを試み、harness側の実装が未完了な環境でも、ローカルフォールバック関数により単体でテスト・型検査および実行を100%完走できる設計を維持。

37. **【画像同定・検証・採点ビジョン関数および `/image_search` 刷新・`/image_find` 新設仕様（BAN-161, BAN-162, BAN-170）】**:
    - **ビジョン関数のライフサイクル（BAN-170厳守）**:
      - `describe_image_for_identification`: 同定専用プロンプトで被写体・画風・文字を構造化抽出。
      - `verify_image_candidates`: 対象画像と候補画像を2枚見比べ、同一対象かを固定JSON（`verdict`, `confidence`, `reason`）で判定。
      - `score_image_candidates`: ユーザーの希望クエリと候補画像の一致度を固定JSON（`match_score`, `reason`）で採点。
      - いずれの関数も、1回の呼び出しの中で全画像の推論を完了させ、成功・失敗・例外問わず `finally` で `release_ollama_model(target_model, timeout_sec=5.0)` を確実に呼び出して即座にアンロードすること。
    - **`/image_search` 刷新**:
      - `ImageSearchToolAdapter.search_image_unified` に `vision_describe`（`describe_image_for_identification`）と `vision_verify`（`verify_image_candidates`）をキーワード引数として配線。
      - レスポンスの `candidates`（上位3件）を Embed の「候補・出典」フィールドに追加表示（一致マーク: `match`=✅, `partial`=❓）。
    - **`/image_find` 新設**:
      - 言葉（自然言語）から画像を検索し、AIの目で選んで表示するスラッシュコマンド（`OllamaChatImageFindMixin`）。
      - `interaction.response.defer(thinking=True)` の即時呼び出し（BAN-161, BAN-162）。
      - 中位モデル（`middle-llm`）による Danbooru 英語タグ・補助キーワードの抽出。
      - `IMAGE_FIND_ALLOW_EXPLICIT` が偽の場合は `-rating:explicit` をタグに強制付加して Danbooru API を非同期検索。
      - 候補画像を `_download_bytes` で取得し Base64 化後、`score_image_candidates` で一括採点。
      - `match_score >= IMAGE_FIND_MIN_SCORE`（既定60）の合格候補を最大 `IMAGE_FIND_MAX_RESULTS`（既定5）件、点数降順で Embed 送信。合格0件時は最高点1件を「一番近い候補（未確認）」として正直に報告。

38. **【自己言及リコールにおける外部コンテンツ言及メモ保持規則】**:
    - 自発投稿（Xタイムライン等）の生成時、参照したコンテンツの要約（作者名・冒頭文）を `runtime.utterance_reference_note` に確実にセットすること。
    - メッセージ送信パイプライン（`_send_reply` ➜ `_store_bot_utterance`）を通じて `memory_store.add_bot_utterance` に言及メモを安全に引き渡し、後からの思い出し質問に正確に応答できるようにすること。

39. **【Discord発言・リアクション・X観察の台帳記録仕様（`add_bot_activity` 連携）】**:
    - **発言記録（`_store_bot_utterance`）**:
      - 通常返信・自発投稿送信後、`memory_store.add_bot_activity` を呼び出し、`front="discord"`, `kind="reply"`, `summary=cleaned_reply[:400]`, `detail=reference_note[:80]`（存在時）として記録。
    - **相槌リアクション記録（`_record_reaction_activity`）**:
      - 12文字以内の相槌リアクション変換時、対象ユーザー名と発言内容（最大80文字）をフォーマットしたサマリー（`{target_author}の発言『{target_content}』に{emoji}を付けた`）を `kind="reaction"` として記録。
    - **スコアリアクション・フォールバック絵文字記録（`events.py`, `reply_core.py`）**:
      - `events.py` の `_safe_add_reaction` 成功時および `reply_core.py` のセマンティックガードによる絵文字フォールバック（`fallback_emoji`）付与時にも同様に `kind="reaction"` で活動ログを記録。
    - **自発投稿向けX観察記録（`reply_core_break.py`）**:
      - 自発投稿生成時に閲覧・参照したXタイムライン投稿群（最大3件、各80文字）を `front="x"`, `kind="observed"` として記録。
    - **安全設計と例外非遮断**:
      - `ACTIVITY_LOG_ENABLED`（既定: True）により制御し、`memory_store` に該当メソッドが存在しない場合やAPI失敗時（例外発生時）は安全に握りつぶしてログ（debug）出力にとどめ、通常の返信送信やリアクション付与本体を絶対に阻害しない。

40. **【自発言キャッシュ記録統一・出来事メモ保存・行為者照合（意味ガード拡張）仕様】**:
    - **送信完了キャッシュの全文記録保証（`reply_core_sending.py`, `reply_core_runtime.py`）**:
      - 分割送信（`_split_reply_text`）が行われた場合でも、`channel_context_cache` には先頭チャンクのみではなく返信全文（`raw_reply`）が `_append_sent_message(sent, full_text=raw_reply)` により1アイテムとして確実に記録され、`content` および `line` に全文が反映される。
      - ゲートウェイ経由の二重記録は `events.py` の `if getattr(message.author, "bot", False): return` で防止されている。
    - **会話状態メモ（`conversation_states`）への出来事メモ追加（`reply_core_episode.py`）**:
      - `EVENT_MEMO_ENABLED`（既定: True）有効時、4ターンに1度（`CONVERSATION_STATE_UPDATE_INTERVAL`=4）の更新タイミングに相乗りし、`_maybe_update_conversation_state` により会話履歴から `recent_events`（最大5件、新しい順）を抽出して `conversation_states` テーブルに永続化する。
      - スキーマ: `{"actor": "発言者名", "action": "したこと（短文）", "target": "相手または物", "at": "HH:MM"}`
      - 抽出規則: 会話履歴に明記された行為のみを、発言者名を履歴の表記のまま写して記録。履歴にない行為者の捏造を厳禁とし、Bot自身の行為も actor を Bot名として記録可能。
      - **保存前の決定的照合（`verify_recent_events` / `CONVERSATION_STATE_EVENT_VERIFY_ENABLED` 既定: True）**: `_maybe_update_conversation_state` は抽出結果の `recent_events` を保存前に履歴行と決定的に照合する（`verify_recent_events`）。行為者（`actor`）は時刻が一致する履歴行の話者を正とし（Bot別名の同一視を含み、引用一致時のみ話者へ訂正）、`target` の人物名誤認も宛先／本文出現で裏付け・補正し、裏付けのない出来事は保存しない（検証例外時は安全に `recent_events=[]` へフォールバック）。
      - プロンプト構築時（`reply_core.py`）、DBから事前取得して `runtime.working_context["recent_events"]` に渡すことで、`builder.py` 経由で【直近の出来事メモ（行為者と行動）】がプロンプトへ確実に注入される。
    - **行為者照合と意味ガード拡張（`semantic_guard.py`, `reply_core.py`）**:
      - `ACTOR_CHECK_ENABLED`（既定: True）のもと、`assess_reply_risk` において返信文中に会話履歴の第三者（`current_speaker` と `bot_name` を除く参加者）が含まれ、かつ過去行為への帰属表現（`_ACTOR_ATTRIBUTION_RE`）が含まれる場合、`actor_attribution_risk` として `needs_check = True` を判定。
      - 中位モデル検査（`inspect_reply_semantics`）において、会話履歴（直近10行）と出来事メモ（`recent_events`）を提示し、`actor_mismatch`（言及した行為者が記録と食い違っているか）を検査。
      - 違反検知時は、出来事メモを引用した再考注記（`[再考注記: ... 行為者は出来事メモの通りにすること。確信が持てない場合は行為者の名を出さずに出来事だけに触れること。]`）を付与して1回再生成。再生成後も解消しない場合は相槌リアクション（`fallback_emoji = "🙏"`）へ安全にフォールバック。

41. **【送信前ペルソナ口調検査と再考注記リトライ・原文採用フォールバック仕様】**:
    - **送信前バリデーション順序の維持**:
      - `_generate_normal_reply` における送信前検査は、①意味検査（セマンティックガード）、②固有名詞グラウンディング、③ペルソナ口調検査、④短文化謝罪の4段階順序を厳格に維持する。
    - **口調検査（`find_persona_tone_loss`）**:
      - `DISCORD_PERSONA_TONE_CHECK_ENABLED`（デフォルトTrue）のもと、生成された返信文（`reply_content`）について、一人称（`BOT_FIRST_PERSON`）、免除文字数（`DISCORD_PERSONA_TONE_EXEMPT_MAX_CHARS`、デフォルト20文字）、および設定から取得したペルソナ語尾マーカー（`PERSONA_TONE_MARKERS` を `_resolve_persona_tone_markers` で正規化したタプル）を渡して語尾・一人称の喪失、掲示板常体、無個性な説明口調を検査する。
      - `PERSONA_TONE_MARKERS` がカンマ区切り文字列（例: `"んですよ, ですよ"`）またはリスト/タプルの場合は空白を除去して正規化し、未設定または空の場合は `None` として渡すことで、既定の組み込みマーカーへ安全にフォールバックさせる。
    - **再考注記リトライ**:
      - 違反検知時は、`[再考注記: 直前の返信候補はキャラクターの口調（語尾）が失われていました。掲示板の常体や無個性な説明口調ではなく、設定された一人称と語尾（例: 〜なんですよ…！）を使って、同じ内容をキャラクターらしく書き直してください。]` をプロンプト末尾に付加し、1回だけ再生成（`_call_reply_model_or_fallback`）を実行する。再生成後の検査にも `markers=tone_markers` を渡す。
    - **原文採用・警告ログフォールバック**:
      - 再生成後も口調が回復しなかった場合、口調は安全や事実性の問題ではないため会話を停止させず、「原文を採用し警告ログ（`[PERSONA_TONE] 再生成でも口調が回復しなかったため原文を採用: reply=...`）を残す」。
    - **例外非遮断と並行開発スタブ保護**:
      - 口調検査ブロック全体を `try...except Exception` で囲み、例外発生時もログ（warning）を残して返信フローを停止させない。
      - `harness.agent.prompt_parser.parser.validation` の実装が未完了でも単体動作するよう、ローカルのフォールバックスタブ関数（`def find_persona_tone_loss(..., markers: Iterable[str] | None = None) -> str | None: return None`）を備え、他サブプロジェクトの作業状況に依存せず単体でテスト・型検査および実行を完走できる設計を維持する。

42. **【直近の文脈画像へのオンデマンドキャプション注入仕様】**:
    - **プロセス内FIFOキャプションキャッシュ（`front/discord/common/message_media.py`）**:
      - プロセス内メモリのみ（永続化せず、再起動で消滅）、上限200件のFIFO管理（`_image_caption_cache`, `get_cached_image_caption`, `store_image_caption`）。
      - `build_message_media_context` で画像キャプション（`image_descriptions`）が得られた際、解決済みメッセージIDをキーに自動保存。
    - **文脈ターンへのオンデマンドキャプション注入（`front/discord/reply/reply_core_runtime.py`）**:
      - `_build_runtime` における文脈ターン（`merged_items`）確定後、`enrich_context_turns_with_image_captions` を呼び出し。
      - 対象（トリガー）メッセージ以外のターンから、`has_image=True` の最も新しいターンを1件特定。
      - キャッシュヒット時はターンの行末に ` [画像内容: {キャプション200字切り詰め}]` を即座に注入。
      - キャッシュミス時は `DISCORD_CONTEXT_IMAGE_CAPTION_ENABLED`（デフォルトTrue）が有効な場合に限り、`channel.fetch_message(id)` で実メッセージを取得し、最初の画像1枚のみを `describe_images_with_vision_model` でキャプションしてキャッシュ保存＋行末付与。
      - **1回の返信生成につきビジョン呼び出しは最大1枚**: トリガーメッセージ側に画像が存在する生成（`trigger_has_image=True`）では、文脈側のオンデマンドビジョン呼び出しをスキップし、GPU VRAMの載せ替え競合を防止。
      - 失敗（メッセージ取得不可・キャプション空・例外）はすべて安全に握りつぶしてログ（debug）にとどめ、通常の返信生成を阻害しない。

43. **【返信分割 `_split_reply_text` の括弧対応・助詞連結保護・短チャンク結合仕様】**:
    - **純粋関数の維持と設定キー追加禁止**:
      - `front/discord/reply/reply_core_common.py` の `_split_reply_text(text: str, max_chunks: int = 3) -> list[str]` は `cfg` を参照しない純粋関数として維持し、呼び出し側（`reply_core_sending.py`）や設定キーの追加を行わない。
    - **括弧深度追跡による内側切断防止（`_collect_split_indices`）**:
      - 対応括弧ペア 5 種（`「」` `『』` `（）` `【】` `〔〕`）について開き括弧で深度 +1、閉じ括弧で深度 -1（負値は 0 にクランプ）を追跡し、深度 1 以上の位置にある文末記号（`。！？!?\n`）では分割しない。
      - コードブロック（```` ```...``` ```` / `` `...` ``）および URL の保護判定（`is_protected`）は括弧追跡より先に適用し、保護区間内の文字や記号を誤カウントしない。
    - **閉じ括弧直後の文末＋後続接続助詞の不分離**:
      - 文末記号連続の直後に閉じ括弧（`」』）】〕`）が続く場合は同じチャンク側へ取り込む。
      - 取り込み後の後続文字列（先頭空白除去後）が `「って」` `「とは」` `「、」` `「，」` のいずれかで始まる場合は文が続いているとみなし、その分割位置を採用しない（括弧対応・フォールバック双方に適用）。
    - **括弧不整合時の従来フォールバック**:
      - テキスト末尾時点で括弧深度が 0 でない（閉じ括弧漏れ等）場合は、括弧対応スキャン結果を破棄し、`bracket_aware=False` で再スキャンして従来通り分割する。
    - **異常に短いチャンクの結合（`_merge_short_chunks`）**:
      - 分割結果が 2 チャンク以上ある場合に限り、`max_chunks` 超過の末尾結合前に 8 文字未満のチャンクを隣接チャンク（通常は次のチャンク先頭、末尾チャンクのみ直前チャンク末尾）へ安定するまで結合する。

44. **【画像検索結果 Embed『候補・出典』欄の表示足切り仕様（§51）】**:
    - 画像検索結果の Embed「候補・出典」欄には、`verdict` が `match` / `partial` の候補だけを表示する（最大 3 件、`_select_display_candidates`）。
    - 検証で否定された候補（`no`）や未検証の候補（`verdict` キー無しを含む）は、一致度が高く見えても並べない（§51）。表示対象が 0 件の場合は「候補・出典」フィールド自体を追加しない。

45. **【Discord 返信送信直前のフック配線と `reply_shape_observer` 観測仕様（§54）】**:
    - 返信送信直前（分割送信の前）にフック接点（§52 の `reply_pre_send`）を通す。フック基盤が import できない環境では従来通り送信する。組み込みの `reply_shape_observer` は観測専用（5 行超または 400 文字超で WARNING）であり、遮断はしない（§54）。

46. **【後日調査フォローアップ（Discord 専用配線: 登録・裏調査・メンション使い分け配達）仕様（§62）】**:
    - 後日調査フォローアップは Discord 専用機能である（§61 保存層＋§62 本配線）。登録は返信の後処理で行い、調査は背景ループが既存検索で行い、配達は最低 3 時間あける。メンションの判断は決定的関数 `decide_mention` で行い、LLM に委ねない。静かな時間帯（23:00〜07:59）はメンション配達をしない。ふたば・X には配線しない。

## §47 口調再生成の注記はペルソナ連動にする（§69）
- ペルソナ口調検査の再考注記（`_build_persona_tone_retry_note`）に、特定ペルソナの語尾を固定で書いてはならない。語尾の例は解決済みマーカー（PERSONA_TONE_MARKERS）の先頭から組み立て、マーカーが無い場合は例示自体を出さないこと。

## §48 意味検査は break 返信にも適用する（§74）
- 意味検査（semantic_guard）の適用範囲は通常経路だけに閉じないこと。break 経路の返信も送信前に同じ検査を通し、違反時は再生成1回、それでも違反すれば原文採用＋WARNING とする（fail-open）。
- 検査項目には、日本語として意味が通らない文を検出する incoherent を含める。方言・スラング・口調の誇張は incoherent ではない。

## §49 意味検査は全送信経路で assess 門番付きで適用し自己矛盾を含める（§76）
- 意味検査（`semantic_guard`）は通常経路・break 経路・調査抑制フォールバック経路を含む全ての送信経路で、必ず `assess_reply_risk` の門番（`substring_hit` は即違反、`needs_check=False` は LLM 検査スキップ、`needs_check=True` のみ `inspect_reply_semantics` を呼ぶ二段構え）付きで適用すること。
- 抑制フォールバック経路（`_generate_suppressed_fallback_reply`）の検査フローは `reply_core` の通常経路フロー（`run_reply_semantic_guard`: assess → inspect → 再生成1回 → リアクションフォールバック）を再利用し、ロジックを複製しないこと。
- リアクションフォールバック（`🙏`）は同一ターンで最大1回までとする。既に発動済みのターンで抑制フォールバック生成が再生成後も違反した場合は、二重にリアクションを付けず最初の候補（原文）を採用して送信する。検査失敗・タイムアウト時は fail-open（原文送信）とする。
- 意味検査の項目には、自己矛盾（Bot 自身の直前発言の主張との矛盾）を検出する `self_contradiction` を含む（相手発言との矛盾は `contradicts_latest_user` の担当とし区別する）。また、`incoherent` の判定基準には存在しない言い回し・造語（例: 「今一線」）、文頭の欠落、分野内で不成立な数値/用語の組み合わせ（例: 競馬で「300m逃げ切る」）の具体例を含め、口調・方言・スラング・キャラ付けの誇張は `false` とする。LLM 出力のパース失敗時は `self_contradiction` を含む全項目 `False`・`ok=True` の fail-open とする。

## §50 Bot 自身のリアクションは独立した文脈行でも表す（§77）
- Bot 自身のリアクションは、他人の発言行の末尾注記（`[Botリアクション: ...]`）に加えて、Assistant の行動として独立した文脈行でも表すこと（`front/discord/common/discord_helpers.py` の `to_context_turn` および `update_context_message_reaction` の2か所）。
- 形式: `[HH:MM] Assistant: （『{発言者表示名}』の発言に {絵文字} のリアクションを付けた）`（時刻は元の発言行と同一、複数絵文字は空白区切り、元の発言に時刻が無い場合は時刻プレフィックス無し）。
- 既存の末尾注記 `[Botリアクション: ...]`（`budget.py` が予算トリミング等で参照）・文脈行の既存書式・行動台帳記録（`_record_reaction_activity`）は保持し、相手（人間）のリアクションやリアクション無しの発言には行動行を追加しないこと。

## §51 意味検査は送信層のゲートに一本化する（§79）
- **意味検査は送信層の単一ゲートでのみ実施し、生成経路側に個別実装しない**:
  - `front/discord/reply/reply_core_sending.py` に非同期送信ゲート（`run_semantic_send_gate` / `ReplySendingMixin._run_semantic_send_gate`）を配置し、`_send_reply` および `_send_followup_reply` の `sanitize_generated_reply` 直後・`REPLY_PRE_SEND` フック直前で実行する。
  - `reply_core.py` や `research_events.py` 等の生成経路側で `assess_reply_risk` / `inspect_reply_semantics` を直接呼び出してはならない（口調検査・固有名詞グラウンディング・短文化謝罪・`_apply_retry_guards` 等の他ガードのみ生成側に残す）。
  - ゲートは `assess_reply_risk` を全経路共通の門番（`substring_hit` 即違反、`needs_check=False` で `action="gated_out"`、`needs_check=True` のみ `inspect_reply_semantics` 実行）とし、違反時は `regenerate_fn` があれば1回再生成・再検査する。再違反時・再生成なし時は `on_violation`（`"adopt"` は原文採用、`"reaction"` は `🙏` リアクションフォールバック）、検査例外・タイムアウト時は fail-open（原文送信）とする。
  - ゲートを通過した送信ごとに `[SEND_GATE] path=%s inspected=%s needs_check=%s flags=%s action=%s` を記録する（`adopted_violation` / `error_fail_open` は `WARNING`、それ以外は `INFO`）。
- **新しい送信経路を作る場合はゲート経由を必須とする**:
  - モデル生成テキストを送信する新経路を追加する場合は、`_send_reply` / `_send_followup_reply` に `path`・文脈（`user_text`, `bot_previous_text`, `context_lines`）・必要に応じて `regenerate_fn` と `on_violation` を渡すか、`channel.send` 等で直接送信する経路（`_prospective_followup_loop` の `"prospective"`、後日調査フォローアップ配達の `"followup_delivery"` 等）でも送信直前に必ず `run_semantic_send_gate` を呼び出すこと（仮返信 `_send_provisional_reply`・固定文コマンド応答は対象外）。

## §52 送信権限のないチャンネルでは生成前に処理を打ち切る（§80）
- **生成開始前の送信権限チェック（`front/discord/events.py`）**:
  - `_process_queued_message` の冒頭、既存の宛先チェック（`is_message_addressed_to_other_bot`）・鮮度チェック（`_is_stale_reply`）を通過した直後・`_get_or_build_runtime` より前に `_can_send_to_channel` で送信可否を確認する。
  - 事前に送信不可として記録されているチャンネル（`_is_channel_no_send(cid)` が真）は、INFO ログ `[SEND_PERMISSION] skipped: channel=%s reason=recorded_no_send` を出力して即座に `return` し、返信生成（LLM 呼び出し）を開始しない。
  - 記録が無い場合、対象チャンネルについて `channel.permissions_for(guild.me)` を用いて `view_channel` と `send_messages` の両方があるか確認する（スレッドの場合も親チャンネル権限を含む `discord.Thread.permissions_for` の結果を用いる）。いずれかが欠けている場合は `_mark_channel_no_send(cid)` で記録し、WARNING ログ `[SEND_PERMISSION] channel=%s lacks send permission (view=%s send=%s); skipping generation` を出して `return` する。
  - DM 等で `guild` / `guild.me` / `permissions_for` が存在しない場合、または権限取得中に例外が発生した場合は握りつぶして従来どおり処理を続行する（fail-open）。権限のある通常チャンネルの処理フロー・順序・ログは変更しない。
- **no-send チャンネルの一時記録と 50013 検知**:
  - Bot インスタンス（`OllamaChatEventMixin`）上の非永続 `dict[int, float]`（`channel_id -> time.monotonic()`）に記録し、保持期間 `NO_SEND_CHANNEL_TTL_SEC = 6 * 3600`（6時間）を経過した記録は `_is_channel_no_send` 参照時に破棄する。
  - `_process_queued_message` の例外ハンドラで `discord.Forbidden` かつ `code == 50013` を検知した場合、既存の `log.exception`・`report_error`・エラー返信の挙動を維持したまま `_mark_channel_no_send(cid)` を呼び、WARNING ログ `[SEND_PERMISSION] recorded no-send channel=%s (50013)` を出力する。
- **対象外**: `reply_core_sending.py` の送信・フォールバック処理、リアクション付与権限、ふたば側は変更対象外。

## §53 キャラクター逸脱チェックを送信ゲートに組み込む（§81）
- **決定的キャラクター逸脱チェックを送信層の最終関門として追加する**:
  - `front/discord/reply/reply_core_sending.py` の `run_semantic_send_gate` 内、候補評価（`_evaluate_candidate`）における `assess_reply_risk` の前段で `harness.agent.prompt_parser.looks_like_character_deviation(candidate_text, user_text=user_text)` を実行する。
  - 判定基準（禁止代名詞リスト・一人称の扱い・ユーザー発言引用の除外等）は既存のまま変更しない。また、`reply_core.py` や `_apply_retry_guards`、`research_events.py` 側の既存逸脱チェック・リトライは早期リトライとして温存する（撤去しない）。
- **違反時の再生成・ポリシー・fail-open・ログ**:
  - 違反でなければ従来どおり `assess_reply_risk` 以降の意味検査フローへ進む。
  - 違反時、`regenerate_fn` が渡されていればキャラクター逸脱を理由とした再考注記（`_build_deviation_deliberation_note`）付きで 1 回のみ再生成し、再生成結果にもう一度だけ逸脱チェックおよび §79 の意味検査フローを実行する。通過時は `flags=character_deviation` かつ `action=regenerated` で採用する。
  - 再生成できない（`regenerate_fn=None`）、または再生成結果も違反する場合は経路ポリシーに従う（`on_violation="reaction"` は `🙏` リアクションフォールバック、`on_violation="adopt"` は原文を採用し `[SEND_GATE] path=%s ... flags=character_deviation action=adopted_violation` を `WARNING` 出力）。
  - `looks_like_character_deviation` 自体が例外を送出した場合は `WARNING` ログを残した上で違反なしとみなし、従来の意味検査フローへ進む（fail-open）。

## §54 ローテーション済みログ（archive）の保持上限を効かせる（§82）
- `front/discord/main.py` の `_make_rotating_file_handler` は `TimedRotatingFileHandler`（`when="midnight"`, `interval=1`, `backupCount=30`）で日次ローテーションを行い、カスタム `_rotator` でローテート済みファイルを gzip 圧縮して `logs/archive/` へ移動する。
- Python 標準の `backupCount` は元ディレクトリ（`logs/`）のみを対象とするため、`_rotator` が gzip 圧縮と元ファイル削除を完了した直後（同じ `try/except` ブロック内）に `_prune_log_archive(archive_dir, log_filename, handler.backupCount)` を呼び出し、`archive/` 側の `.gz` が無制限に蓄積しないよう保持上限を効かせる。
- `_prune_log_archive` は `archive_dir` 内の `<log_filename>.<日付>.gz`（当該ログファイル名＋`.` を接頭辞とする `.gz`）のみを対象とし、ファイル名（`YYYY-MM-DD` の辞書順＝日付順）の新しい順に `keep` 個（正とする `backupCount=30`）を残して古いものを削除する。別ログ接頭辞の `.gz` や `.gz` 以外のファイルには触れない。
- 削除失敗を含むクリーンアップ中の例外は外へ出さず握りつぶし、ローテーション自体や Bot の起動を失敗させない。`bot` ログと `llm` ログの双方が `_make_rotating_file_handler` を共用するため、両方に同一の上限が適用される。

## §55 返信ターンの時間予算と任意段打ち切り（§85）
- **目的:** 補助 LLM 呼び出しとタイムアウトの積み重ねで返信1ターンが数分停滞し「入力中のまま返信が来ない」状態になることを防ぐため、チャンネルキュー内の1ターンに合計経過時間の上限（時間予算）を設ける。
- **予算管理モジュール (`front/discord/turn_budget.py`):**
  - `contextvars.ContextVar`（`TURN_BUDGET`）で現在のターンの期限（`time.monotonic()` 絶対時刻）と打ち切り段名リスト（`record_turn_budget_skip` / `get_turn_budget_snapshot`）を管理する。
  - 設定値は `REPLY_TURN_BUDGET_SEC`（`cfg_float`、既定 `120.0` 秒、`<= 0` で無効）。
  - `start_turn_budget(budget_sec)` でターン開始、`turn_budget_remaining()` は無効時 `None`、`turn_budget_exceeded()` は無効時または開始前なら常に `False` を返す。
  - 新設ファイル `front/discord/turn_budget.py` は [`customize_for_github.py`](file:///Users/Shadow/Documents/05%20%E9%96%8B%E7%99%BA/discord-ai-bot/customize_for_github.py) の `allowed_items` に登録する。
- **ターンライフサイクル (`events.py`):**
  - `_process_queued_message` で送信権限チェック（§80 `_can_send_to_channel`）を通過した直後に `start_turn_budget(resolve_turn_budget_sec())` を開始し、ターン終了時（`[LLM_CALL_BUDGET]` 付近、早期 return / 例外発生時含む `finally`）に `INFO` で `[TURN_BUDGET] elapsed_sec=%.1f budget_sec=%.1f exceeded=%s skipped=%s` を記録した上で `clear_turn_budget()` を呼ぶ。
  - 返信後・見送り時の重い記憶抽出・チャンネル要約更新（`_run_passive_memory_update`, `_bg_summary_task`, `_schedule_emotion_update`）は `asyncio.create_task` でバックグラウンド実行（例外ログ付き）とし、抽出と要約更新の合間でも `_yield_to_user_replies` により後続ユーザー返信を優先する。
- **任意段の打ち切りと保持義務 (`reply/reply_core.py`, `research_events.py`, `reply/reply_core_sending.py`):**
  - **主生成は打ち切らない:** 返信本文の主生成そのものは予算超過時も必ず実行する。
  - **任意段のスキップ:** `turn_budget_exceeded()` が `True` の場合、`analyzer`（事前分析、`reply_core.py` のプロキシおよび `prompt_manager.builder` ラッパー経由。共有モジュール本体は無編集）、`research_decision`（`should_research_for_reply` の LLM 判定 ➜ ルール判断へフォールバック）、`reply_core.py` の固有名詞/ペルソナ口調リトライ、`research_events.py` の `_apply_retry_guards` および話題意見・相談・丸写し・メタ失敗再生成リトライを実行せず、既存フォールバック／現在候補で確定し、`skipped` に記録する。
  - **§79 送信ゲート:** `run_semantic_send_gate` は予算超過時も決定的逸脱チェック（§81）と意味検査を必ず実行する。スキップするのは違反時の `regenerate_fn` 呼び出しのみとし、経路ポリシー（`on_violation`）どおり原文を採用して `[SEND_GATE]` に `budget_exceeded=True` を併記した `WARNING` を出力する（予算超過時の落下先制御の詳細は §57 / §87 を参照）。

## §56 意味検査の自己投影・前提すり替え追加と検査トリガー拡張（§86 / §97）
- **意味検査項目の追加 (`front/discord/reply/semantic_guard.py`):**
  - 意味検査項目（`SEMANTIC_INSPECTION_SCHEMA`・`_SEMANTIC_VIOLATION_KEYS`・`inspect_reply_semantics` のプロンプト・結果判定・`ok` 再計算・fail-open 既定 dict）に、自己投影（`self_projection`: 裏付けなくユーザー直前発言の体験・知識・状態・属性を Bot 自身のものとして主張）および前提すり替え（`premise_flip`: 質問に答えず根拠なく反対の前提をユーザーに帰属、および質問が問うていない事柄へのすり替え〔例: 生存を問われて「見えています」と視覚の状態で答える〕）を含める。
  - `incoherent` の定義に「話題と無関係な例えや別ジャンルの名詞の差し込み（例: ダイスの話題への『ガチャ爆死』）」を具体例として追加する（既存の具体例・方言/スラング除外注記およびパース失敗/例外時の全項目 `False`・`ok=True` fail-open は維持）。
- **検査トリガーの拡張 (`assess_reply_risk`):**
  - 任意引数 `user_text: str | None = None` を追加する（`None` の場合は `context_lines` から `current_speaker` の最新発言本文を抽出。既存呼び出し側は変更せず動作）。
  - 既存の4トリガーに加え、検査起動専用の決定的トリガーとして以下4つを追加する（トリガー単独での違反確定・送信阻止は行わず、`inspect_reply_semantics` の結果と `ok` に委ねる）:
    1. **`self_projection_risk`（トリガー5）**: `_has_self_projection_risk(reply_text, bot_name=bot_name)` により、汎用一人称に加えて `cfg("BOT_FIRST_PERSON", "")` および `bot_name` を動的解決（ペルソナ名ハードコード禁止）した `{一人称}も`・`{一人称}(だけ|ばかり|ばっかり)...(置いて|残さ|忘れ|除外|仲間|知ら|分から|ついていけ)` および疎外感語彙（`置いていかれ` / `置いてけぼり` / `蚊帳の外` / `仲間外れ` / `ハブられ` 等）を検知する。発火時は `run_semantic_send_gate`（`reply_core_sending.py`）が `context_lines` を `inspect_reply_semantics`（`subject_swap` で他者の疎外感・状況のすり替えも明示検査）へ引き渡し、`subject_swap` / `self_projection` / `incoherent` 違反時は `gate_helpers.py` の `_build_semantic_deliberation_note` が専用再考注記を付与して再生成する。
    2. **`non_answer_risk`（トリガー6）**: 対象ユーザー発言が質問形（`？`/`?` を含む、末尾が `のか`/`の？`/`ですか`/`ますか`/`かな`、文中の `ですか`/`ますか`、または倒置疑問 `のか`）であり、抽出関数 `extract_non_answer_tokens` が抽出したトピックトークン（カタカナ2文字以上・漢字2文字以上の名詞的トークンを優先抽出し、それらが0件の場合のみ漢字1文字＋平仮名1文字語幹形〔例: `生き`〕および停止語定数 `_HIRAGANA_STOPWORDS`〔`です`, `ます`, `なのか`, `ました`, `だった` 等〕を除く平仮名3文字以上の連続〔例: `かじゅき`〕へフォールバック）が `reply_text` に1つも含まれない（トークンが空の場合は不発動）。
    3. **`unprompted_perception_claim`（トリガー7）**: `reply_text` が知覚主張パターン（`見えて`/`見えます`/`見えない`/`見えません`/`聞こえて`/`聞こえます`/`聞こえない`/`聞こえません` 等）に一致し、かつ対象ユーザー発言に知覚語（`見`/`聞`/`音`/`目`/`耳`/`声`）が1つも含まれない。
    4. **`previous_statement_claim`（トリガー8）**: `reply_text` が引用発言動詞形（`「...」`/`『...』`＋`言った`/`言ってた`/`言いました` 等）または過去指示＋発言/送信動詞形（`さっき`/`今さっき`/`前`/`先ほど` 等＋`言った`/`貼った`/`送った`/`見せた` 等）を含む。

## §57 送信ゲートで予算超過時に絵文字だけで終わらせない（§87）
- **予算超過時の違反アクション決定（`front/discord/reply/reply_core_sending.py`）:**
  - `run_semantic_send_gate` において、違反が残っており、かつターン時間予算超過（`turn_budget_exceeded() == True`）により再生成をスキップした（`budget_exceeded=True`）場合は、`reaction_fallback`（`🙏` 絵文字のみ）でターンを終了させず、以下の順でテキスト送信への落下先を決定する。
    1. **原文が送信可能なら原文採用（`action="adopted_violation"`）:** `[SEND_GATE]` に `budget_exceeded=True` 付きで `WARNING` を出力して原文を送信する。
    2. **原文が送信不能ならテキストフォールバック（`action="text_fallback"`）:** 「空または空白のみ」あるいは「Bot 自身の直前送信文（`bot_previous_text`）と `difflib.SequenceMatcher` 類似度 `0.9` 以上（ほぼ同一／丸写し）」の場合、原文を再送せずテキストフォールバック文を送信する。文面取得順は ① §84 の `_pick_character_deviation_fallback`（`harness.agent.prompt_parser.parser.reply_guards`）➜ ② 既存単一キー `OLLAMA_CHARACTER_DEVIATION_FALLBACK`（新規 config キー追加不可）➜ ③ 既定文（`"今のはうまく返せなかった。もう一回言ってくれ。"`）。
    3. **最後の砦（`action="reaction_fallback"`）:** 上記で取得したテキストフォールバック文面も空である場合に限り、`on_violation == "reaction"` かつ未リアクションであれば従来の `reaction_fallback` を使用する。
- **ログ・適用範囲・不変原則:**
  - テキストフォールバック時は直前送信文とのほぼ同一判定の有無（`near_duplicate_previous=True`）を `WARNING` および `[SEND_GATE]` ログに併記して可視化する。
  - `normal` / `research` / `break` / `suppressed_fallback` / `followup` / `prospective` / `followup_delivery` を含む `run_semantic_send_gate` 経由の全送信経路に適用し、予算超過判定は既存の `front/discord/turn_budget.py`（`turn_budget_exceeded`）のみを参照して新設しない。
  - 予算内フロー（再生成試行および再生成後の既存 `on_violation` ポリシー）、`turn_budget.py`（`REPLY_TURN_BUDGET_SEC=120.0` 等）、`semantic_guard.py` の検査項目・判定基準は変更しない。

## §59 送信ゲートの着地判定にターンの予算スキップ記録を反映する（§104）
- **着地判定における予算超過とスキップ記録の統合（`front/discord/reply/reply_core_sending.py`, `front/discord/turn_budget.py`）:**
  - `run_semantic_send_gate` の着地判定では、現在のターン時間予算超過（`_is_turn_budget_exceeded()`）だけでなく、このターンに記録された予算スキップ（`turn_budget_skips_recorded()` による `record_turn_budget_skip` の記録有無）も予算超過として扱い、§87 のラダー（`adopted_violation` ➜ `text_fallback` ➜ 最終砦の `reaction_fallback`）を適用して `[SEND_GATE]` に `budget_exceeded=True` を記録する。
  - スキップ記録が無くかつ予算内であるターンの `reaction_fallback` 着地、§87 ラダーの順序と条件、§79 の検査内容、呼び出し側の `on_violation` ポリシー、および `turn_budget.py` の既存記録方法・ターン境界リセット（`start_turn_budget` / `clear_turn_budget`）は変更しない。

## §60 調査調停はアナライザの `research_decision.should_research=False` も抑制シグナルとして扱う（§106）
- **`research_decision` 抑制配線（`front/discord/reply/reply_research_planner.py`）:**
  - `should_suppress_research_by_llm_intent` は、既存の `external_research` / `needs_external_research` が `False` の経路に続けて、`intent_info.get("research_decision")` が `dict` かつ `should_research is False` の場合も抑制シグナルとして扱う（抑制時は戻り値の `reason` 文字列に `research_decision.should_research=False` を含める）。
  - 既存の URL 免除（`url_present` / `img_thread` / `browser_read_url`）および `consultation` 免除（`consultation_flag` / `consultation_problem_solving`）に加え、`research_decision.should_research=False` 経路ではハードトリガーの調査（`rule_reasons` に `source_request` / `explicit_research_request` / `fact_check` / `simulation_impact_verification` / `x_timeline` / `x_search` / `img_top5` / `image_search_request` / `img_thread` のいずれかを含む、または `decision` の `source_request` / `x_timeline_flag` / `x_search_flag` が真、または `mode` が `x_timeline` / `x_search` / `img_top5` / `image_search` / `img_thread` / `browser_read_url`）は抑制しない。抑制対象は `slang_or_unknown_candidate` / `unknown_term` / `recency` / `news` / `product_spec` / `topic_opinion_inquiry` 等のソフト理由のみで構成される調査とする。
  - 既存の `external_research=False` 経路の挙動、`reconcile_research_decision` の戻り値契約、`analyzer.py` および `research_events.py` の呼び出し順序・引数は変更しない。

## §61 「これ何？(Web検索)」で対象に URL が含まれる場合は `browser_read_url` を優先する（§110）
- **対象経路と共通ヘルパー（`front/discord/lifecycle/ollama_chat_investigate.py`）:**
  - `OllamaChatInvestigateMixin` に `_dispatch_what_is_this_research(self, search_query: str, target_text: str) -> dict[str, Any]` を配備し、コンテキストメニュー経路（`what_is_this_message`）および返信調査経路（`_handle_reply_investigate` の `resolved_mode == "what_is_this"` 分岐）の双方から呼び出す。
  - `what_is_this` 経路では `_extract_what_is_this_query` で抽出した短いキーワードを `user_text` に渡すため、`mode="auto"` 固定のままだと URL が `context` 側のみに残って `resolve_research_mode` で `browser_search` へ降格する。
- **URL 判定とフォールバック規則:**
  - `target_text` 内の URL 有無を既存 import の `extract_urls` 優先（利用不可時は正規表現 `https?://\S+`）で判定する。
  - URL が含まれる場合は `log.info`（`what_is_this` および `browser_read_url` を含む）を記録した上でまず `research_dispatch(search_query, context=target_text, mode="browser_read_url", max_results=4)` を呼び、`summary` が非空かつ `error` 無し（かつエラー定型文でない）場合はその結果を返す。読み取り失敗または空の場合のみ従来動作（`mode="auto"`, `max_results=4`）へフォールバックする。
  - URL が含まれない場合は従来通り `mode="auto"`, `max_results=4` を 1 回だけ呼び出す。
- **対象外:** `resolve_research_mode`（`tool_registry/helpers.py`）、`_extract_what_is_this_query` 自体、およびファクトチェック経路（`OLLAMA_FACTCHECK_RESEARCH_MODE`）は変更しない。

## §62 「長文を要約」で対象に URL が含まれる場合は `browser_read_url` で本文を取得する（§111）
- **本文解決ヘルパーと要約経路配線（`front/discord/lifecycle/ollama_chat_investigate.py`）:**
  - `OllamaChatInvestigateMixin` に `_resolve_summarize_body_text(self, target_text: str, fact_context: Any) -> str` を配備し、`summarize_message` の要約プロンプト用対象文章に用いる。
  - `target_text` に URL が含まれない場合は、`research_dispatch` を呼ばず従来の `fact_context.enriched_text or target_text` をそのまま返す。
  - `target_text` に URL が含まれる場合は、`research_dispatch(target_text, context=target_text, mode="browser_read_url", max_results=2)` を呼び出し、結果の `summary` と `sources` 各要素の `content_text`／`content_excerpt` を重複除去して結合し、最大 6000 文字に切り詰めて返す。取得成功時は `log.info` で `summarize`、`browser_read_url`、本文文字数を記録する。
  - 読み取りが失敗（`error`・失敗定型文・例外）または本文が空の場合は、従来の `fact_context.enriched_text or target_text` にフォールバックする。
- **対象外:** `simplify_message`（「わかりやすい解説」）、ファクトチェック経路、要約プロンプト文面、埋め込みおよび後段のメモリ保存処理は変更しない。

## §63 Discord 返信への決定的ガード展開（他参加者の発言との文単位重複＋長文エッセイガード）（§116）
- **他参加者の直近発言収集（`front/discord/reply/reply_core_sending.py`）:**
  - `_find_recent_human_message_texts(message, *, bot_user_id=None, cache=None, context_lines=None, bot_name=None, limit=10, max_age_sec=None)` により、手元の文脈キャッシュ／既取得文脈データから Bot 自身（`author_id == bot_user_id`・`role=="assistant"`・`name=="Assistant"`）および System 内部メモを除外した他参加者の直近発言本文を最大 10 件まで収集する。追加の Discord API 履歴取得は発行せず、手元にデータが無い場合は即座に空リストを返してスキップ（fail-open）する。
- **他参加者の発言との文単位重複ガード（`human_sentence_overlap`）:**
  - `run_semantic_send_gate` の候補評価（`_evaluate_candidate`、通常返信経路・BREAK 経路を含む全送信経路）において、`cfg_bool("REPLY_HUMAN_OVERLAP_GUARD_ENABLED", True)` 有効時に `find_repeated_reply_sentence`（§103、`min_chars=8`, `threshold=0.70`）で候補本文の各文と他参加者の直近発言群を突き合わせる（`validation.py` は変更しない）。
  - 重複を検知した場合は理由文字列に `human_sentence_overlap` を含めて再生成理由とし、再考注記付きで 1 回再生成する。
- **長文エッセイガード（`overlong_essay`）:**
  - 同じ候補評価箇所において、`cfg_bool("REPLY_OVERLONG_GUARD_ENABLED", True)` 有効時に §103 と同じ文分割区切り（`_split_sentences_preserve_endings`、記号のみの断片は除外）で文数を数え、文数が `REPLY_OVERLONG_GUARD_MAX_SENTENCES`（既定 `8`）以上 **かつ** 文字数が `REPLY_OVERLONG_GUARD_MIN_CHARS`（既定 `500`）以上の場合を「長文エッセイ」とみなして理由文字列に `overlong_essay` を含め、再考注記付きで 1 回再生成する（7 文以下または 500 文字未満は対象外）。
- **着地・fail-open・対象外:**
  - 再生成でも解消しない場合およびターン時間予算超過時の着地は既存の §87／§104 ラダーにそのまま従い変更しない。検査・履歴取得中の例外は `WARNING` ログを出して fail-open とする。
  - §103 の Bot 自身返信反復検出、`validation.py`、プロンプト本文、セマンティックガード（§97）の検査項目は変更しない。

## §64 `/sing` 歌詞抽出スキーマの `required` 緩和（`found=false` のみの応答を正常系として受理する）（§130）
- **スキーマ制約（`front/discord/commands/sing.py`）:**
  - `/sing` の歌詞抽出スキーマ `LYRICS_EXTRACTION_SCHEMA` は `"required": ["found"]` のみを必須とし、「見つからない」回答（`{"found": false}` のみの JSON）を正常系として受理すること。
  - `title` / `lyrics` を `required` に戻さないこと（`properties` の定義と `"additionalProperties": False`、およびシステムプロンプトの捏造禁止指示は維持する）。
  - 受け側 `_fetch_lyrics_with_search_and_llm` は `resp.get("found")` / `resp.get("lyrics")` で参照し、`found=false` の場合は例外を出さず後段フォールバックへ進む設計とする。

## §65 会話活動の記録（§134）
- **記録箇所:** 人間の発言は `front/discord/events.py` の `on_message` において、Bot自身・他Bot宛て・無視ユーザーの早期 return を通過した後に `mark_channel_activity(channel_id(message))` を呼ぶこと。Bot の返信は `front/discord/reply/reply_core_sending.py` の `_reply_to_message` と `_send_reply` の本体先頭で、対象チャンネルの ID を記録すること。
- **fail-open:** 記録呼び出しは必ず `try/except` で包み、例外時は debug ログに留めて発言処理・送信処理を続行すること。記録のために既存の早期 return や送信条件を変更してはならない。
- **用途:** 記録先は §133（prompt_parser 規則86）の活動レジストリであり、会話継続中の返信前分析を main モデルへ寄せる判定に使われる。front/discord 側で判定ロジックを持たないこと。

## §66 ファクトチェックの検証可能性ゲート（§135）
- **分類段（`front/discord/lifecycle/ollama_chat_investigate.py`）:**
  - `_execute_fact_check` は、キーワード抽出と検索の前に `_classify_fact_check_checkability` で対象文を分類し、「Web検索で検証可能な外部世界の事実主張」が含まれない発言（発言者自身の体験・感想・好み・体調・予定のみ、検証すべき主張のない質問やジョーク）には検索を行わず、固定文の辞退ノートを返して終了すること。伝聞・噂話（〜らしい等）は検証対象として扱うこと。
  - 分類は `FACT_CHECK_CHECKABILITY_GATE_ENABLED`（既定 True）で制御し、分類の失敗・タイムアウト・不正応答時は必ずチェックを続行すること（fail-open）。分類モデルと制限時間は `OLLAMA_CLASSIFIER_MODEL` 系統と `FACT_CHECK_CHECKABILITY_TIMEOUT_SEC`（既定 30）を使うこと。
  - 辞退時は特殊アクション記憶の保存と文脈キャッシュ注入を行わないこと。辞退文は固定文とし、LLM で生成しないこと。
- **対象外:** 要約・わかりやすい解説・これ何？の各経路、およびキーワード抽出・検索・ノート生成プロンプト自体は変更しない。

## §67 意味検査への「宛先への自己挿入」対策の追加（§136）
- **検査項目（`front/discord/reply/semantic_guard.py`）:**
  - 意味検査スキーマ（`SEMANTIC_INSPECTION_SCHEMA`）・違反キー一覧（`_SEMANTIC_VIOLATION_KEYS`）・検査プロンプト（9項目目）・結果パース・`ok` 判定・fail-open フォールバックに、宛先への自己挿入（`addressee_self_insertion`）を含めること（既存8項目の定義・判定・処分および fail-open 原則は変更しない）。
  - `inspect_reply_semantics` は任意引数 `bot_name: str | None = None` を受け取り、指定時はプロンプト冒頭に Bot 本人の表示名（履歴上は `Assistant`）を明示する。
- **門番トリガー（`assess_reply_risk`）:**
  - `cfg_bool("ADDRESSEE_CHECK_ENABLED", True)` が有効かつ返信文が受け取り framing パターン（`_ADDRESSEE_CLAIM_RE`）に一致した場合に `needs_check=True` とし、`reasons` に `"addressee_claim_risk"` を追加して検査を発火させること。
  - トリガーは検査起動専用であり単独で違反確定しない。Bot 自身が相手へ感謝する文（`〜てくれてありがとう` 等）では発火させないこと。
- **送信ゲート連携（`front/discord/reply/reply_core_sending.py`）:**
  - `run_semantic_send_gate` の `inspect_reply_semantics` 呼び出しで `bot_name=resolved_bot_name` を渡し、`risk["reasons"]` に `"addressee_claim_risk"` が含まれる場合（`has_addressee_risk`）は会話履歴（`context_lines`）も検査へ渡すこと（`recent_events` の条件や既存の再生成・着地フローは変更しない）。

## §68 調査クエリ確定ガード・タイムアウト時 `simple_search` 再試行・フォローアップ実効クエリ保存（§141）
- **実行直前のクエリ確定ガード（`front/discord/research_events.py`）:**
  - `_resolve_research_with_deepdive` の通常調査フロー（URL 系モード `img_thread`・`browser_read_url`・`x_timeline`・`img_top5` および `image_search` を除く検索系モード）では、調査の実効クエリに生のユーザー発言文をそのまま使わない。決定済みクエリ（空白正規化後に生文と不一致）➜ アナライザ統合判定（`runtime.intent_info` または `runtime.working_context["intent_info"]` の `research_decision.search_query` / `query`）➜ `rule_reasons` に `fact_check` を含む場合の `_extract_fact_check_search_query` 抽出（例外時は fail-open で生文続行）の順に確定し、供給源を `[RESEARCH_QUERY] source=decision|analyzer|extraction|raw query=%r` の INFO ログに残す。確定した実効クエリは `research_decision["query"]`（および `runtime.reply_research_decision["query"]`）にも反映する。
  - `_send_contextual_reaction` で事前分析から得た `intent_info` は `resolved_runtime.intent_info` / `resolved_runtime.working_context["intent_info"]` にも保持し、直後の `_resolve_research_with_deepdive` から参照可能にする。
- **`browser_search` タイムアウト時の `simple_search` 再試行（`front/discord/research_events.py`）:**
  - `research_dispatch` の結果がタイムアウトを示す場合（`error` または sources 無し `summary` に「タイムアウト」または `timed out` を含む）に限り、実行モードが `browser_search` であれば同じ実効クエリで `mode="simple_search"` として 1 回だけ再試行し、`[RESEARCH_FALLBACK] browser_search timeout; retrying with simple_search query=%r` を INFO ログに残す。再試行結果に有効な `sources` または `summary` があれば採用し、無ければ元の結果を返す。タイムアウト以外の失敗（404 等）や他モードでは再試行せず、ループは禁止する。
- **フォローアップへの実効クエリ保存（`front/discord/research_followup.py`）:**
  - `schedule_research_followup_from_turn` は `runtime.reply_research_decision["query"]` が非空であれば実効クエリ（`effective_query`）として `register_research_followup_if_needed` へ渡し、フォローアップの保存クエリとして使用する（`user_text` 自体は明示判定や `request_text` 用に変更せず維持し、実効クエリが無い場合は従来動作へ fail-open する）。

## §69 意味検査の返信の論点ずれ（`target_claim_mismatch`）追加（§144）
- **論点ずれ検査カテゴリ（`front/discord/reply/semantic_guard.py`）:**
  - セマンティックガード（`SEMANTIC_INSPECTION_SCHEMA`・`_SEMANTIC_VIOLATION_KEYS`・`inspect_reply_semantics`）に論点ずれ検査（`target_claim_mismatch`）を持つ。返信先本人の主張ではなく引用元・第三者の主張へ反論・回答し、最新の発言者自身の主張には実質的に触れていない返信を違反とする（最新発言者の主張への直接応答や、最新発言中の語句引用、引用元に触れつつ最新発言者の主張への応答が主である場合は非違反）。例外・パース失敗時は従来通り全項目 `False`・`ok=True` の fail-open とする。
- **決定的トリガーと設定無効化（`assess_reply_risk`）:**
  - 決定的トリガー（`target_claim_mismatch_risk`: 返信文に2文字以上の引用符付き語句 `「...」`/`『...』` が含まれ、それが最新ユーザー発言には含まれず文脈行または引用元の過去発言に含まれ、かつ反論・不同意マーカー `_TARGET_CLAIM_DISAGREEMENT_MARKERS` を含む場合）で必要時のみ LLM 検査を呼ぶ（トリガー不発火の返信では追加の LLM 呼び出しを行わない）。無効化は `TARGET_CLAIM_CHECK_ENABLED`（既定 `True`。`False` 時はトリガー・検査ともに行わない）。
- **送信ゲート連携（`front/discord/reply/reply_core_sending.py`）:**
  - `run_semantic_send_gate` は `assess_reply_risk` へ `user_text=user_text or None` を渡し、`target_claim_mismatch_risk` が発火した場合（`has_target_claim_risk`）にも会話履歴（`context_lines`）を `inspect_reply_semantics` へ渡す。違反時は既存の再生成・棄却フローへ乗せ、新規の送信経路は作らない。

## §70 送信ゲート事故の構造化記録（§147 第1段階）
- **目的と範囲（`front/discord/reply/reply_core_sending.py`）:**
  - 第1段階（証拠収集）として、送信ゲート（`run_semantic_send_gate`）が事故系 action（`gated_out` / `regenerated` / `adopted_violation` / `text_fallback` / `reaction_fallback`）で終わった場合に、元の候補（`summary`: 最大400字）・違反フラグ・対象発言（`detail`: JSON文字列、最大800字、`{"path", "action", "flags", "user_text"(先頭100字)}`）を `_record_gate_incident` 経由で `bot_activities`（`front="discord"`, `kind="gate_incident"`）へ記録する。
  - `passed` / `skipped` / `error_fail_open` は記録しない。`regenerated` の場合に記録する `summary` は再生成後ではなく違反を起こした元の候補とする。
  - ゲートの判定ロジック・戻り値・既存ログの挙動は一切変えず、記録処理の例外はすべて握り debug ログ1行に留める（fail-open）。
  - 無効化は `GATE_INCIDENT_LOG_ENABLED`（既定 `True`）。既存の `ACTIVITY_LOG_ENABLED` と両方が有効な場合のみ記録する。

## §71 送信ゲート事故記録の成功ログ（§149 追補）
- §147 の事故記録（`_record_gate_incident`）は成功時に INFO ログ `[SEND_GATE] incident recorded: path=%s action=%s flags=%s` を出す（本番確認用マーカー）。記録対象外・設定無効・記録失敗時は出力せず、無効化は節70と同じ（`GATE_INCIDENT_LOG_ENABLED` / `ACTIVITY_LOG_ENABLED`）。

## §72 意味検査通過ターンの対照記録（§150 追補）
- 意味検査が実際に実行されて初回候補が通過したターン（`action="passed"` かつ `inspected=True`）を対照群として、`_record_gate_pass` 経由で `bot_activities`（`front="discord"`, `kind="gate_pass"`, `summary`: 候補本文最大400字, `detail`: JSON最大800字 `{"path", "action": "passed", "risk_flags", "user_text"(先頭100字)}`）へ記録する（§147 の事故記録との対。再生成後通過や検査未実行の通過は対象外）。
- 記録成功時は INFO ログ `[SEND_GATE] inspected pass recorded: path=%s risk_flags=%s` を出す（本番確認用マーカー）。例外は握って debug ログ1行の fail-open とし、無効化は `GATE_PASS_LOG_ENABLED`（既定 `True`）と `ACTIVITY_LOG_ENABLED` の両方が有効な場合のみ記録する。

## §73 字義通りの誤読に対する2層意味検査ガード（§151）
- 字義通りの誤読（スラング・造語・接尾辞の専門用語への誤読と講釈、およびカジュアルな発言・軽い推測への検証式留保）を、決定的トリガー `literal_gloss_risk`（`LITERAL_GLOSS_CHECK_ENABLED` 既定 `True`）と意味検査カテゴリ `overliteral_reading` の2層で検査対象にする（§136・§144 と同方式）。発端は 2026-11-25 の「ぬいぐるみチック」誤読。
- **第1層（`front/discord/reply/semantic_guard.py` の `assess_reply_risk`）:** `LITERAL_GLOSS_CHECK_ENABLED` が有効な場合に、語釈・否定定義パターン（`_LITERAL_GLOSS_NEGATION_RE` / `_LITERAL_GLOSS_DEFINITION_RE`）または検証式留保フレーズ（`_VERIFICATION_HEDGE_PHRASES`）に一致すると `needs_check=True` とし `reasons` に `literal_gloss_risk` を追加する（疑い立て専用であり単独で違反確定しない）。
- **第2層（`SEMANTIC_INSPECTION_SCHEMA`・`_SEMANTIC_VIOLATION_KEYS`・`inspect_reply_semantics`）:** 検査項目11番として `overliteral_reading` を追加し、`ok` 判定および fail-open 既定値（`False`）に組み込む。
- **送信ゲート連携（`front/discord/reply/reply_core_sending.py`）:** `_evaluate_candidate` で `literal_gloss_risk` が立った場合（`reasons` への含有または同名キー `True`）にも `context_lines` を `inspect_reply_semantics` へ渡し、違反時は既存の再生成・§147 事故記録フローへそのまま乗せる。

## §74 画像内テキスト引用の未接地に対する2層意味検査ガード（§153）
- 画像内テキスト引用の未接地を、共有チェック（§152: `harness/agent/prompt_parser/parser/image_claims.py`）による決定的トリガー `ungrounded_image_claim`（`IMAGE_CLAIM_CHECK_ENABLED` 既定 `True`）と意味検査カテゴリ `ungrounded_image_text` の2層で検査対象にする（§136・§144・§151 と同方式）。発端は 2026-11-25 の「駐車禁止」捏造（画像に存在しない文字を「『駐車禁止』って…！」と引用した Vision 幻覚）。
- **キャプション要約性の前提:** 画像内容キャプション（`[画像内容: ...]`）は要約であり、説明に含まれないことは即座に捏造と断定する根拠ではなく、あくまで意味検査へ回付するための疑い立て材料（第1層トリガー）として扱うこと。
- **第1層（`front/discord/reply/semantic_guard.py` の `assess_reply_risk`）:** `IMAGE_CLAIM_CHECK_ENABLED` が有効かつ `context_lines` が与えられている場合に、`extract_bracketed_image_captions(context_lines)` で `[画像内容: ...]` キャプションを収集（空なら検査しない）し、`find_ungrounded_image_claims(reply_text, captions)` が1件以上返せば `needs_check=True` かつ `reasons` に `ungrounded_image_claim` を追加する（抽出・照合ロジックはフロント側へ複製せず、共有モジュール未着時・例外時は fail-open とする）。
- **第2層（`SEMANTIC_INSPECTION_SCHEMA`・`_SEMANTIC_VIOLATION_KEYS`・`inspect_reply_semantics`）:** 検査項目12番として `ungrounded_image_text` を追加し、`ok` 判定および fail-open 既定値（`False`）に組み込む。
- **送信ゲート連携とトリガー発言キャプション補完（`front/discord/reply/reply_core_sending.py`）:** `run_semantic_send_gate` では、トリガー発言（画像付き最新発言）の解析キャプション（`runtime.media.analysis_text` / 画像キャプションキャッシュ / `user_text`）が `context_lines` に未収録の場合に `[画像内容: ...]` 行を末尾へ補完し、初回ターンでも照合可能にする。`_evaluate_candidate` で `ungrounded_image_claim` が立った場合（`reasons` への含有または同名キー `True`）に `context_lines` を `inspect_reply_semantics` へ渡し、違反時は既存の再生成・§147 事故記録フローへそのまま乗せる。

## §75 Bot 発言に対する人間の反応記録（`reply_feedback`, §155 第1.5段階）
- **目的と記録形式（`front/discord/reply/feedback_mining.py`）:** Bot の発言への人間の反応（訂正・理解不能の指摘・好反応・不快拒否）を、`memory_store.add_bot_activity` へ `front="discord"`, `kind="reply_feedback"`, `summary`: 反応文（最大400字）, `detail`: JSON（最大800字, `{"target_ref", "target_kind", "signals", "reactor", "window_sec"}`）, `source_ref`: チャンネル ID 文字列で台帳へ記録する（第1.5段階。生成・送信の挙動は変えない）。
- **対象特定と発火条件（`front/discord/events.py` の `on_message`）:** 無視判定（`_should_ignore` 等）を通過した人間の発言（Bot 自身・他 Bot の発言は除外）について、①返信参照（`resolve_reference_message`）で Bot 自身の発言と確定した場合は信号の有無にかかわらず記録（弱いマーカー『じゃなくて』『何の話』も有効化）、②参照がなく同一チャンネルの直近 Bot 発言から `REPLY_FEEDBACK_WINDOW_SEC`（既定 `600` 秒）以内で訂正（`correction`）・理解不能（`incomprehension`）マーカーを含む場合に記録する。参照先が Bot でない返信は記録しない。
- **送信時キャッシュ・ログ・無効化:** Bot の直近発言（`channel_id -> (message_id, sent_at, kind)`）はオンメモリ辞書で保持し、返信送信（`front/discord/reply/reply_core_sending.py` の `_reply_to_message` / `_send_reply` 分割チャンク）および自発投稿（`front/discord/events.py` の `_prospective_followup_loop` / `on_message` の自 Bot エコー）で更新する。記録成功時は INFO ログ `[FEEDBACK] reply feedback recorded: target=%s signals=%s` を出し、例外は握って warning ログ1行の fail-open とする。無効化は `REPLY_FEEDBACK_ENABLED`（既定 `True`）および既存の `ACTIVITY_LOG_ENABLED`（両方が有効な場合のみ記録）。

## §76 要約劣化時のファクトチェック判定ガード（§161）
- **目的と差し替え規則（`front/discord/lifecycle/factcheck_verdict_guard.py`, `front/discord/lifecycle/ollama_chat_investigate.py`）:** 調査要約が劣化している（`research_result.get("summary_degraded")` が `True`）場合、ファクトチェック判定文に「書かれていない」系の材料（`確認できませんでした` / `確認できなかった` / `確認できません` / `触れられていない` / `触れられていません` / `記載されていません` / `記載がありません` / `言及されていません` / `見当たりません` / `見当たらない` / `根拠が見当たら`）が含まれていたら、固定文（`調査結果の要約が完了できなかったため、この発言については裏付けが取れませんでした。判定は保留とします。`）に決定的に差し替え、INFO ログ `[FACTCHECK_GUARD] verdict replaced: reason=summary_degraded` を出力する（例外時は元の判定文をそのまま使う fail-open）。
- **無効化設定とプロンプト追記:** 無効化は `FACTCHECK_DEGRADED_VERDICT_GUARD_ENABLED`（既定 `True`）。あわせて `_execute_fact_check` の判定プロンプトにも、資料の沈黙を未確認や誤りの根拠にしない絶対厳守ブロック（常時適用）を追加した。

## §77 意味検査プロンプトへの教訓注入（§164 第3段階）
- **目的と注入規則（`front/discord/reply/semantic_guard.py`, `front/discord/reply/reply_core_sending.py`）:** 第3段階として、台帳（`bot_activities` / `kind="lesson"`）の教訓（`scope="discord_reply"`）を共有モジュール（§162: `harness.agent.prompt_parser.prompt_manager.lessons` の `fetch_active_lessons` / `build_lessons_block`）経由で読み取り、意味検査（`inspect_reply_semantics`）の検査プロンプト末尾へ補助材料として注入する。既存のカテゴリ定義・例示 JSON・`ok` の計算は不変で、教訓がなければ検査は従来と完全に同一になる。
- **キャッシュ・fail-open・無効化:** `run_semantic_send_gate` の意味検査実行経路（`eff_inspect` 呼び出し）でのみ取得し、モジュールレベルの TTL キャッシュ（既定 `600` 秒、persona 単位：`cfg_persona_namespace` 解決、store は `owner.memory_store`）で再利用する。共有モジュール未実施・import 失敗・取得例外時は空ブロックとして従来通り動作する（fail-open）。無効化は `LESSONS_IN_INSPECTION_ENABLED`（既定 `True`）。

## §78 返信候補の比較選定（`candidate_compare`, §165 第4段階）
- **目的と選定規則（`front/discord/reply/reply_core_sending.py`, `front/discord/reply/candidate_compare.py`）:** 第4段階として、送信ゲート（`run_semantic_send_gate`）で意味検査を実際に受けて初回候補が通過した場合に限り、既存の再生成経路へ別案要求注記（`[別案リクエスト: ...]`、違反修正ではなく別案を求める形）を渡して合計 `REPLY_CANDIDATE_COUNT`（既定 `2`）件まで追加候補を生成・評価し、硬い棄却（意味検査違反・空・崩壊文の除外）のうえで決定的な物差し（① `risk_flags` 数が少ない方、②直前の Bot 返信との類似度が低い方、③生成順が早い方）で最良の1件を選んで送信する実験的仕組み。
- **発火条件・記録・fail-open・無効化:** ターン予算（`front/discord/turn_budget.py` の `get_turn_budget_snapshot`、取得不可時はゲート開始時刻から代用）の経過時間が `REPLY_CANDIDATE_COMPARE_MAX_ELAPSED_SEC`（既定 `45` 秒）未満のターンに限り実行する。比較を行った場合は `memory_store.add_bot_activity` へ `front="discord"`, `kind="candidate_compare"`, `summary`: 選定文（最大400字）, `detail`: JSON（最大800字, `{"scope": "reply", "chosen", "candidates": [{"head", "verdict", "risk"}]}`）, `source_ref="stage4"` で記録し、成功時に INFO ログ `[CANDIDATE_COMPARE] scope=reply chosen=%d total=%d` を出力する。追加生成・追加評価・台帳記録の例外はすべて fail-open として既存候補の送信を妨げない。無効化は `REPLY_CANDIDATE_COMPARE_ENABLED`（既定 `True`）。

## §79 受動メモリ抽出のアイドルゲート化（保留キュー＋会話の切れ目での実行, §168）
- **目的と構成（`front/discord/passive_memory_queue.py`, `front/discord/events.py`）:** 単一モデル常駐環境（§133）で会話中に受動メモリ抽出が即時開始されて後続のユーザー返信が数分待たされる遅延を防止するため、ゲート有効時（`MEMORY_PASSIVE_IDLE_GATE_ENABLED`, 既定 `True`）は `_maybe_schedule_passive_memory_update` が即座に `asyncio.create_task` せず保留キュー（`PassiveMemoryQueue`, 上限 `MEMORY_PASSIVE_QUEUE_MAX` 既定 `50`）へ積む。同一 `(cid, author_id)` の再投入は最新メッセージ・本文で置き換え、`should_update_summary` は論理和、初回 `enqueued_ts` を維持して滞留時計をリセットしない（上限超過時は最古を破棄し WARNING `[PASSIVE_MEMORY] queue overflow: dropped oldest channel=%s`）。
- **ドレイン判定と実行ループ:** 背景タスク `_passive_memory_drain_task`（`_passive_memory_drain_loop`、周期 `MEMORY_PASSIVE_DRAIN_INTERVAL_SEC` 既定 `20` 秒）が `decide_drain` の純粋判定に従い、返信ビジー（`_is_user_reply_busy()`）でなく、かつ最後の会話活動（`conversation_activity.last_activity_ts`、取得不可時は `0.0` の fail-open）から `MEMORY_PASSIVE_IDLE_SEC`（既定 `120` 秒）経過した切れ目、または最古ジョブの滞留が `MEMORY_PASSIVE_MAX_WAIT_SEC`（既定 `1800` 秒）を超過した場合に限り、最古ジョブを1件ずつ `_run_passive_memory_update` で実行する（返信ビジーは滞留上限超過でも突破しない）。`run_job` の例外は捕捉して WARNING ログを出しジョブは消費済みとして次へ進める。`_run_passive_memory_update` 内の `_yield_to_user_replies` と `_bg_llm_lock` は第二の防御として維持する。
- **ログ・無効化フォールバック:** 積載時は INFO `[PASSIVE_MEMORY] queued: channel=%s pending=%d coalesced=%s`、実行時は INFO `[PASSIVE_MEMORY] drained: channel=%s waited_sec=%.0f reason=%s pending=%d`、失敗時は WARNING `[PASSIVE_MEMORY] drain failed: channel=%s error=%r` を出力する。`MEMORY_PASSIVE_IDLE_GATE_ENABLED=False` またはモジュール import 失敗時はキュー・ドレインループを一切使わず従来の即時 `asyncio.create_task` 実行へ完全フォールバックする。

## §80 ファクトチェック系 JSON 呼び出しの形状崩れサルベージ（§169）
- ファクトチェック系 JSON 呼び出し（検証可能性分類 `_classify_fact_check_checkability`・キーワード抽出 `_extract_fact_check_search_query`・これ何？抽出 `_extract_what_is_this_query`）は、スキーマ検証で落ちた応答でも中身が正しい形状崩れ（別名キー・配列応答・コードフェンス残渣など）を `front/discord/lifecycle/factcheck_json_salvage.py` で決定的に救出してから既存フォールバックへ進む。救出成功時は INFO ログ `[FACTCHECK_SALVAGE] ...` を出力し、救出クエリも通常抽出と同じ正規化・固有名詞復元・重要語保持・ハイジャック検査を通す。`FACTCHECK_JSON_SALVAGE_ENABLED=false` で無効化（従来動作）。

## §81 意味検査モデルの会話中 main ピン留め（§170）
- 意味検査のモデルは `front/discord/reply/semantic_guard.py` の `resolve_inspection_model` で解決し、会話活動レジストリ（`conversation_activity.is_conversation_active`）がアクティブな間は main（生成直後の常駐モデル）にピン留めしてモデル入替待ちタイムアウトによる fail-open 素通りを避ける（呼び出し側 `reply_core_sending.py` の `_inspect_llm_call` で INFO ログ `[INSPECTION_MODEL] model=%s reason=%s` を出力）。会話中でない場合およびレジストリ未導入・例外時は従来どおり middle を返す。`SEMANTIC_GUARD_MAIN_WHEN_ACTIVE_ENABLED=false` で無効化、判定窓は `SEMANTIC_GUARD_MAIN_ACTIVE_WINDOW_SEC`（既定180秒）。

## §82 「これ何？」検索のクエリ候補化と推測ガード（§173）
- **抽出ルールの限定（`_extract_what_is_this_query`）:** 口語・スラング・罵倒語の客観化ルールに「検索対象そのものである語は除く」限定を加え、短いフレーズ中の造語・スラング・罵倒語自体が調査対象の場合は原文表記のまま検索語へ残し、客観化は周辺の表現にのみ適用する。
- **クエリ候補化と定義ヒット選択（`front/discord/lifecycle/what_is_this_research.py`, `_dispatch_what_is_this_research`）:** URL 優先分岐（`browser_read_url`）は現行維持したうえで、対象が短文（`len(target_text) <= 80`）かつ有効時に `extract_lookup_term` / `build_query_candidates` で最大3候補（元の `search_query`、`{中心語} 意味`、`{中心語} とは`）を生成し、`mode="auto"` で順にディスパッチして `is_definitional_hit`（非エラー・非 `summary_degraded`・非空 `summary` かつ中心語が空または `summary`/`sources[].title` に含む）が真になった最初の結果を即返す（候補ごとに INFO `[WHAT_IS_THIS] candidate query=%r hit=%s`）。全候補未ヒット時はエラーでない結果を優先して `"what_is_this_no_hit": True` を付与して返す（返信経由 `_handle_reply_investigate` にも候補化が効く）。
- **推測ガード（`what_is_this_message` のみ）:** `what_is_this_no_hit` が真ならプロンプト末尾へ推測禁止指示を追加し、モデル応答に推測マーカー（`たぶん` / `おそらく` / `じゃないかな` / `ではないかな` / `なんじゃない` / `と思われ`）が含まれる場合は `contains_speculation` / `build_honest_miss_text` で固定文「『{topic_label}』について調べましたが、意味や出典を確認できませんでした。」へ差し替え（INFO `[WHAT_IS_THIS] speculation replaced with honest miss: topic=%s`）、embed と `_store_special_action_memory` にそのまま反映する。
- **設定キー（2件）:** `WHAT_IS_THIS_QUERY_CANDIDATES_ENABLED`（既定 `True`）、`WHAT_IS_THIS_SPECULATION_GUARD_ENABLED`（既定 `True`）。取得失敗時はいずれも `True`、モジュール import 失敗時は従来動作へ fail-open する。

## §83 フィードバック記録の近接否定トリガー拡張と対象文の保存（§174）
- **近接否定トリガーの拡張（`front/discord/reply/feedback_mining.py`）:** 近接経路の判定を純粋関数 `is_proximity_trigger(signals, text)` に切り出し、従来条件（`correction` / `incomprehension`）に加えて、`REPLY_FEEDBACK_NEGATIVE_PROXIMITY_ENABLED`（既定 `True`）が有効かつ `signals` に `negative` を含み本文に返信言及語（`_REPLY_REFERENCE_WORDS`: `返し` / `返信` / `回答` / `答え` / `発言` / `反応`）のいずれかを含む場合も記録対象とする（返信言及語を伴わない否定のみの発言は引き続き記録しない）。`detect_feedback_signals` と明示返信経路は不変。
- **対象文（`target_text`）の保存:** `_LAST_BOT_MESSAGES` および `get_last_bot_message` を `(message_id, sent_at_ts, target_kind, text)` の4要素（`text` は最大300字）へ拡張し、`record_bot_sent_message` の全呼び出し箇所（`reply_core_sending.py`, `events.py`）から送信済みテキストを渡す。`record_reply_feedback` は任意引数 `target_text` を受け取り、空でない場合のみ `detail` JSON に `"target_text"`（最大280字、JSON 全体が `FEEDBACK_DETAIL_MAX_CHARS=800` を超える場合は他キーを欠落させずに `target_text` のみ追加短縮）を追加する（明示返信経路では返信先 Bot 発言の本文、近接経路ではキャッシュ済み `text` を渡す）。
- **設定キー:** `REPLY_FEEDBACK_NEGATIVE_PROXIMITY_ENABLED`（既定 `True`）。既存の `REPLY_FEEDBACK_ENABLED` / `ACTIVITY_LOG_ENABLED` / `REPLY_FEEDBACK_WINDOW_SEC` は従来どおり維持する。

## §84 調査タイムアウト時の simple_search フォールバック（§175）
- **目的と判定（`front/discord/lifecycle/research_fallback.py`）:** コンテキストメニューのファクトチェック（`_execute_fact_check`）および「これ何？」（`what_is_this_message`）において、一次調査が `WEB_RESEARCH_DISPATCH_TIMEOUT_SEC` 超過によるタイムアウト `error`（`dict` の `error` 文字列に「タイムアウト」を含む）を返した場合に限り、`is_research_timeout_error` / `is_research_fallback_enabled` の判定のもと、LLM を使わない `mode="simple_search"` で最大1回だけ再試行する（タイムアウト以外の `error` や再試行の例外・再失敗時は従来の `if search_error:` 経路へそのままフォールバック）。
- **配線とログ・設定キー（`front/discord/lifecycle/ollama_chat_investigate.py`）:** 再試行時は INFO `[RESEARCH_FALLBACK] primary research timed out; retried with simple_search: path=%s`（`fact_check` / `what_is_this`）を出力し、ファクトチェック側は `query or target_text`・`max_results=3`・`is_fact_check=True`（ビジーロック保持のまま）、「これ何？」側は `search_query`・`max_results=4` で再ディスパッチして得た `summary` を既存プロンプトへそのまま渡す。設定キーは `RESEARCH_SIMPLE_SEARCH_FALLBACK_ENABLED`（既定 `True`、取得失敗時は `True`、import 失敗時は従来動作へ fail-open）。

## §85 research_events.py の research_events_parts への段階分割（§179）
- **段階分割（`front/discord/research_events_parts/`, `_ResearchEventMixin`）:** 巨大ファイル `research_events.py`（124,211バイト / 2,501行）の定義は、`research_events_parts/` パッケージ（`retry_prompts` / `decision_mixin` / `generation_mixin` / `resolution_mixin` / `sending_mixin` と共有基底 `base`）へ段階的に配置換えする。モジュールレベル関数は `research_events.py` から再エクスポートし、Mixin グループは `_ResearchEventMixin` の基底リストへ加えて合成する（メソッドが本体と基底の両方にある間は本体優先＝MRO で挙動不変）。parts 側から `research_events` を import する循環は禁止し、各 parts モジュールは必要な名前を原典モジュールから直接 import する。公開名（`_ResearchEventMixin` と `should_send_timeout_fallback` 等のモジュールレベル関数）と利用側 `events.py` は無変更に保ち、互換シム `ollama_bot/ollama_chat_/events/research.py` の star import が従来どおり解決される状態を維持する。

## §87 events.py の events_parts への段階分割（§182）
- **段階分割と各パーツの責務（`front/discord/events_parts/`, `OllamaChatEventMixin`）:** 巨大ファイル `events.py`（旧 101,420 バイト / 2,040 行 → 約 39KB、100KB 規則解消）の定義を以下の 4 パーツへ分割し、`OllamaChatEventMixin` の基底合成およびモジュールレベル再エクスポートで公開契約（全43メソッド・定数・純粋関数）を維持する。
  - `base.py`: 共有基底 `_EventsPartsBase`（`TYPE_CHECKING` で `OllamaChatProtocol` 継承＋パーツ間参照メソッド宣言、実行時は `object`）、`report_error` フォールバック、定数（`NO_SEND_CHANNEL_TTL_SEC`, `_PASSIVE_MEMORY_CUE_PATTERNS`, `TIER_GAME_START_PATTERNS`, `TIER_GAME_START_INTENT_PATTERNS`）、純粋補助関数（`_normalize_channel_id`, `_looks_like_passive_memory_cue`, `_looks_like_tier_game_start_text`）。
  - `reactions_and_profiles_mixin.py`（`_EventsReactionsAndProfilesMixin`）: リアクション・送信権限チェック・フィードバック記録・予算ログ・ティアゲーム起動・補助ループ/キュー・ライフサイクル/プロファイル同期（`on_ready`, `on_member_update`, `on_user_update` 等 26 メソッド）。
  - `passive_and_emotion_mixin.py`（`_EventsPassiveAndEmotionMixin`）: 感情タイムアウト計算・受動チャンネルメンテ・受動長期記憶更新・感情更新スケジューリング/実行（9 メソッド）。
  - `prospective_mixin.py`（`_EventsProspectiveMixin`）: Prospective Memory に基づく定期フォローアップ自発発話ループ（`_prospective_followup_loop`）。
- **循環 import 禁止とロガー統一:** `front/discord/events_parts/*` から `front.discord.events` を import してはならない。各パーツは必要な依存を原典モジュールから直接 import し、ロガーは `ollama_bot.ollama_chat_.events` を共通使用する。
- **`on_message` 等の本体残留ルール:** サブプロジェクト外テストおよび `front/discord/tests/` が `front.discord.events.<attr>`（および旧互換シム経由）を `mock.patch` している `on_message`, `_process_queued_message`, `_ensure_background_tasks_started`, `_passive_memory_drain_loop`, `_is_quiet_hours`, `_get_quiet_hours_delay`, `_reply_num_predict`, `_public_attr` は `events.py` 本体に残留させる。
- **互換シム・利用側の無変更維持:** 利用側（`front/discord/cog.py`）および互換シム（`ollama_bot/ollama_chat_/ollama_chat_events.py`）は変更せず、`front.discord.events.OllamaChatEventMixin` と同一オブジェクトのまま透過的に参照できる状態を維持する。

## §88 ファクトチェック抽出失敗時の決定的フォールバック整形（§186）
キーワード抽出（LLM）が例外で失敗し決定的フォールバック `_fallback_extract_keywords` へ落ちる場合、フォールバックへ渡す対象文には `front/discord/lifecycle/factcheck_query_fallback.py` の `shape_fallback_source_text` による整形を通す。空白のない日本語文が1トークンで来た場合に限り、最後の助詞で切って主部（head）だけを残す。整形は引く方向のみで、語の追加・言い換え・推測は一切しない。適用時は `[FACTCHECK_FALLBACK]` ログ（raw と shaped）を出す。ゲートは `FACTCHECK_FALLBACK_QUERY_SHAPING_ENABLED`（既定 True）。対象はファクトチェック（`_extract_fact_check_search_query`）と「これ何？」（`_extract_what_is_this_query`）のフォールバック分岐のみで、LLM 抽出の経路と §169 のサルベージ順序（サルベージ→フォールバック）は変更しない。

## §89 短文の感想への理解否認応答の生成後ガード（§192）
- **目的と動作（`front/discord/reply/reply_denial_guard.py`, `front/discord/reply/reply_core_sending.py`）:** 短文の感想への理解否認・説明要求応答は、生成後ガード（`contains_denial_reply_pattern` / `apply_denial_reply_guard`）で検出し、再考注記（`build_denial_reply_deliberation_note`）を付けて既存ヘルパー（`_invoke_regenerate_fn`）で1回だけ再生成する。再生成後も否認が残る場合・空応答・逸脱時およびターン予算超過時は再試行せず元の文をそのまま送る（fail-open、ループ禁止）。
- **§191 との責務分担:** 入力が「短文の感想」に該当するかの判定（`should_apply_reaction_reply_hint`）と再生成時に用いる指示文（`REACTION_REPLY_HINT_BLOCK`）の正は §191（`prompt_parser` 規則96）であり、本節はその保険である。検出純関数 `contains_denial_reply_pattern` は返信文のみを検査し、特定の入力単語への決め打ちやゲート参照を行わない。
- **ゲート・対象経路・ログ:** ゲートは `DENIAL_REPLY_GUARD_ENABLED`（既定 `True`、`reply_core_sending.py` 側で参照）。対象は通常返信経路（`normal` / `reply`）に限定し、調査系・BREAK・フォローアップ・ファクトチェック等の経路は対象外。ログマーカーは `[DENIAL_GUARD]`（`regenerated` / `kept_original` / `skipped_budget` を区別）。回帰テスト: `front/discord/tests/test_denial_reply_guard.py`。
- 相互参照（§193 先行記録）: ふたば側（`front/hutaba/AGENTS.md` 項目67・`front/hutaba/monitor/img2chan_posting_parts/text_guards.py` の `REACTION_DENIAL_PATTERNS`）に同等の否認パターン集合の複製があるため、片方を変更した場合は他方も必ず見直すこと。

## §90 Harness² リプレイ収集・宣言的フック接続（`reply/harness_runtime.py`）および `!bot harness` 管理コマンド（`harness_admin.py`）
- **巨大ファイル回避原則（`reply_core_sending.py`）:** `front/discord/reply/reply_core_sending.py` は約 100KB の巨大ファイルであるため、Harness² 関連の新規ヘルパー関数・フック登録処理は直接追加せず兄弟モジュール `front/discord/reply/harness_runtime.py` へ切り出し、`reply_core_sending.py` 側は最小限の import と呼び出し配線（`_record_gate_incident` / `_record_gate_pass` / `REPLY_PRE_SEND` 登録箇所）のみに留めること。
- **リプレイ収集・宣言的フック（`front/discord/reply/harness_runtime.py`）:**
  - `capture_discord_replay_case` は `HARNESS_REPLAY_CAPTURE_ENABLED`（既定 `True`）かつ `ACTIVITY_LOG_ENABLED`（既定 `True`）有効時に限り、`memory_store.add_harness_replay_case`（未定義時は no-op）へ `front="discord"`, `scope="discord_reply"` の軽量リプレイケースを保存する（fail-open）。`runtime.working_context` の `active_overlay_version` / `fired_skill_ids` を抽出し、版番号が未設定の場合は `overlay_injector.get_cached_overlay_snapshot(persona)` で補完する。
  - 配線箇所: `reply_core_sending.py` の `_record_gate_incident`（`label="negative"`, `source_kind="gate_incident"`）および `_record_gate_pass`（`label="positive"`, `source_kind="gate_pass"`）にオプショナル引数 `context_lines` / `runtime` を追加して最小配線し、`feedback_mining.py` の `record_reply_feedback` 成功直後に `target_text` 非空かつ負信号（`negative`/`correction`/`incomprehension`）ありなら `"negative"`、`positive` のみなら `"positive"` として保存する。
  - `register_discord_overlay_hook` は `harness.agent.hooks.register_hook` と `harness.agent.overlay.make_declarative_hook_func` が利用可能な場合に限り、`REPLY_PRE_SEND` へ `name="overlay_declarative_hooks"`, `order=120`（`reply_shape_observer` の直後）で登録する。オーバーレイ参照は `overlay_injector.get_cached_overlay_snapshot` の同期キャッシュ参照専用（DB I/O 禁止）とし、`allow_block=False` で誤爆ブロックを禁止する。
- **`!bot harness` 管理者コマンド（`front/discord/harness_admin.py`, `front/discord/admin.py`）:**
  - スラッシュコマンドや Context Menu 枠を増やさず、`admin.py` の既存 `!bot` テキストコマンド体系（`valid_subcommands` へ `"harness"` 追加・薄い委譲のみ）に統合する。他 Bot 宛コマンドは `_is_target_of_admin_command` で除外し、`known_targets` を引数から除去して `handle_harness_admin_command` へ渡す。
  - 対応サブアクション: `status`（既定: `active` / `canary` / 最新 `candidate` 版・コンポーネント数・直近経験件数）、`diff [version]`（省略時は最新 `candidate` → `canary` の順で現行 `active` との差分を `diff_overlays` またはキー別件数フォールバックで表示）、`approve [version] [--force]`（**管理者専用 `is_bot_admin_user`**: `candidate` を `canary` または `--force` 時 `active` へ昇格し `clear_overlay_cache()`）、`rollback`（**管理者専用**: 現行 `canary` / `active` を `rolled_back` にし `parent_version` を `active` へ復元・親なしは初期ベース復帰＋ `clear_overlay_cache()`）、`experiences`（直近 5 件の `harness_experiences` を表示）。回帰テスト: `front/discord/tests/test_harness_runtime.py`, `front/discord/tests/test_harness_admin.py`。

## §91 reply_core_sending.py の reply_core_sending_parts への段階分割（§198）
- **段階分割（`front/discord/reply/reply_core_sending_parts/`）:** 巨大ファイル `front/discord/reply/reply_core_sending.py`（分割前 100,477 B / 2,432 行）を 100KB 規則解消のため `reply_core_sending_parts/{__init__, gate_helpers, sending_mixin}.py` へ段階分割した（分割後 約 49 KB）。
  - **`gate_helpers.py`:** `mock.patch` 非依存の送信ゲート補助関数（画像キャプション補完、予算補助、直近他参加者発言収集・文単位重複・長文エッセイ判定、再考注記生成、ログ出力、観測フック `_reply_shape_observer`、教訓キャッシュ `_INSPECTION_LESSONS_CACHE` と `clear_inspection_lessons_cache` 等）および関連定数・フォールバック文分割器を移設し、`reply_core_sending.py` から全名を再エクスポートする（`_INSPECTION_LESSONS_CACHE` および `_CFG_UNSET_SENTINEL` は本体と同一オブジェクトを共有、`_check_overlong_essay_reply` は `lib.config_utils.cfg_int` を原典参照）。
  - **`sending_mixin.py`:** `ReplySendingMixin` の送信系 10 メソッド（`_store_bot_utterance`, `_record_reaction_activity`, `_should_use_direct_reply`, `_is_stale_reply`, `_reply_to_message`, `_resolve_send_other_names`, `_resolve_aizuchi_emoji`, `_send_reply`, `_send_provisional_reply`, `_send_followup_reply`）を `_ReplySendingPartsMixin` として分離し、`reply_core_sending.py` で `class ReplySendingMixin(_ReplySendingPartsMixin):` として合成する（`_run_semantic_send_gate` および `_is_hooks_available` / `_sending_cfg*` の薄いフック参照のみ本体に残留し、`reply_core_sending._HOOKS_AVAILABLE` や `reply_core_sending.cfg*` のモンキーパッチ互換性を維持）。
- **`mock.patch` 境界・循環禁止・公開対象:**
  - テストが `front.discord.reply.reply_core_sending.<attr>` を patch する 10 属性（`assess_reply_risk`, `inspect_reply_semantics`, `call_ollama_json`, `looks_like_character_deviation`, `cfg_bool`, `cfg_float`, `cfg_persona_namespace`, `_pick_character_deviation_fallback`, `turn_budget_exceeded`, `record_turn_budget_skip` 等）を参照する 11 関数（`_is_turn_budget_exceeded`, `_record_budget_skip`, `_resolve_send_gate_text_fallback`, `_gate_cfg_bool`, `_gate_cfg_float`, `_gate_cfg_int`, `_record_gate_incident`, `_record_gate_pass`, `_record_candidate_compare`, `_get_inspection_lessons_block`, `run_semantic_send_gate`）は必ず `reply_core_sending.py` 本体に残留させること。
  - `reply_core_sending_parts/*` から `reply_core_sending` を import する循環は禁止する。`customize_for_github.py` は `"front"` が `allowed_items` 登録済みのため自動公開対象。

## §92 口調マーカーの lib 集約・エピソード補助委譲・未使用ヘルパー整理（§199）
- **口調マーカー正規化の `lib.text_utils` 集約 (`front/discord/reply/reply_core.py`):** ローカル定義していた `_resolve_persona_tone_markers` を削除し、共通実装 `lib.text_utils.resolve_persona_tone_markers`（§197）を `_resolve_persona_tone_markers` として再エクスポートする（`test_persona_tone_config_link.py` 等の import 互換性を維持。`find_persona_tone_loss` の `ImportError` フォールバックは対象外として残留）。
- **エピソード補助3メソッドの `post_reply_handler` 委譲 (`front/discord/reply/reply_core_episode.py`):** `ReplyEpisodeMixin` の `_episode_importance_score`・`_episode_source_label`・`_summarize_bot_action_for_episode` の重複本体を削除し、`harness.agent.memory_manager.post_reply_handler` の3関数（`episode_importance_score`, `episode_source_label`, `summarize_bot_action_for_episode`）への薄い委譲に統一する（`test_reply_core_split.py` の `hasattr` 契約および3引数シグネチャ・挙動は不変）。
- **完全未使用2関数の除去 (`front/discord/lifecycle/ollama_chat_model_call.py`, `front/discord/main.py`):** リポジトリ全体で参照のなかった `_get_user_reply_done_event`（`ollama_chat_model_call.py`）および `_command_sync_scope`（`main.py`）を削除した（`_call_chat_with_typing` はテスト参照があるため対象外として維持）。

## §93 ステール判定の時系列後続カウント保証および疎外感・主語取り違え自己投影ゲート強化
- **ステール返信判定の時系列（ID / 時刻）後続カウント保証 (`front/discord/reply/classifier.py`):**
  - キュー投入時点で `channel_context_cache` 未登録だったメッセージや、処理中盤で `append_context_message` によりキャッシュ末尾へ遅延追記されたメッセージでも `is_stale_reply` がすり抜けないよう、`_extract_queue_item_id_and_ts` / `_is_queue_item_after_target` を追加し、`_calculate_gap` および `_calculate_human_gap` で従来のインデックス基準（`index_gap`）と時系列基準（`chronological_gap`: 正の整数 ID `item_id > target_id`、ID 比較不能時は `created_at_ts` 比較 `item_ts > target_ts`）の最大値（`max(index_gap, chronological_gap)`）を返す。
  - `collections.deque` に対するスライス添字アクセス禁止（Ban #162）を維持し、整数インデックスおよびイテレーションのみで走査する。公開シグネチャ・戻り値型（`ollama_bot/ollama_chat_/reply_classifier.py` 経由の再エクスポート含む）は不変とする。
- **疎外感・主語取り違え自己投影の動的ペルソナ検知と文脈照合 (`semantic_guard.py`, `reply_core_sending.py`, `reply_core_sending_parts/gate_helpers.py`):**
  - 特定キャラクター名のハードコードを排し（原則 1.10）、`_resolve_self_projection_subjects` / `_has_self_projection_risk` で汎用一人称＋`cfg("BOT_FIRST_PERSON", "")`＋`bot_name` を動的解決し、`{一人称}も`・`{一人称}だけ〜` の孤立表現・疎外感表現（`置いていかれ` / `蚊帳の外` 等）で `self_projection_risk` を発火させる。
  - `reply_core_sending.py` の `inspect_context_lines` 構築条件へ `has_self_projection_risk` を含めて会話履歴を `inspect_reply_semantics` へ渡し、`subject_swap` 検査プロンプトで他者の疎外感・状況のすり替えを明示判定する。`subject_swap` / `self_projection` / `incoherent` 検知時は `gate_helpers.py` の `_build_semantic_deliberation_note` が専用再考注記を返す。回帰テスト: `front/discord/tests/test_stale_reply_gap_chronological.py`, `front/discord/tests/test_semantic_guard_projection.py`。

## §94 既存型エラー・旧 patch パス修復と実 LLM 疎通テスト整備（§207）
- **`mypy` 型エラー・unused ignore 解消（挙動不変）:**
  - `front/discord/events.py`（L281-287）で `mark_channel_activity` 呼び出し前に `channel_id(message)` の `None` ガードを追加し、`int | None` 型の引数不整合を解消。
  - `front/discord/research_followup.py`（L42, 58, 61, 64, 70）の `except ImportError:` フォールバック関数定義へ `# type: ignore[misc]` を付与し、実行時挙動を変えずに型エラーを解消。
  - `front/discord/tests/test_research_followup.py`・`test_persona_tone_retry_note.py` の不要な `# type: ignore[attr-defined]` を除去し、`test_hooks_discord_wiring.py` の `_reply_shape_observer` / `AsyncMock` 型不整合を整理して `mypy --config-file mypy.ini front/discord` を 0 エラー化。
- **旧 `research_events` patch パス追随とハング解消:**
  - §179 の `research_events_parts` 分割以前の旧 patch パスを実体モジュールへ追随（`test_error_report_integration.py` → `resolution_mixin`、`test_llm_call_reduction.py` → `decision_mixin`、`test_send_gate.py` → `sending_mixin`）。
  - `test_prospective_followup.py` の `_prospective_followup_loop` 系 3 テストへ `patch("asyncio.sleep", new_callable=AsyncMock)` を追加し、最小間隔クランプ（60 秒）によるテスト長時間待機を解消。
- **実 LLM 疎通テストの整備（`front/discord/tests/test_live_llm_discord.py`）:**
  - `@pytest.mark.live_llm` と `LIVE_LLM_TEST=1` ゲートで通常モック単体テストと分離し、`front/discord/pytest.ini` へ `live_llm` マーカーを宣言、`front/discord/__init__.py` の `DiscordAdapter` 再エクスポートを PEP 562 `__getattr__` 遅延公開化して `--noconftest` 収集時の未導入 `discord` 先行 import を防止（公開 API・`__all__` 不変）。
  - テスト冒頭で `assert "mock_libs" not in (getattr(aiohttp, "__file__", "") or "")` を検証し、Discord オブジェクトは `SimpleNamespace`/`AsyncMock`・DB 不使用のまま、実稼働 LLM に対して（1）`call_ollama` 短文返信生成と `sanitize_generated_reply` 通過、（2）`run_semantic_send_gate`（実 LLM の `inspect_reply_semantics` 呼び出し含む）の `(text, action)` 返却、（3）`test_live_llm_reply_mode_natural_switching` による直接リプライ vs 通常レスの自然な使い分けを検証する。

## §95 Discord「直接リプライ vs 通常レス」の自然な使い分け刷新（`classifier.py`, `sending_mixin.py`）
- **人間会話準拠の `decide_reply_mode` 優先順位 (`front/discord/reply/classifier.py`):**
  1. **マスターフラグ優先:** `ALWAYS_CHANNEL_SEND`（`False`） / `ALWAYS_DIRECT_REPLY`（`True`） / `DIRECT_REPLY_RATE >= 1.0`（`True`）。
  2. **`human_gap == 0`（対象発言のすぐ直下・間に他の人間発言なし）の通常レス優先:**
     - 経過時間が `REPLY_GAP_ZERO_ELAPSED_SEC_THRESHOLD`（既定 `300.0` 秒 = 5分）以上なら直接リプライ（`True`）。ローカル LLM の推論遅延（30〜90秒程度）のみで直下発言がリプライ強制される現象を解消する。
     - 通常会話（`is_direct=False`）は疑問文・ツッコミ・感嘆表現を含め通常レス（`False`）を優先する。
     - 直接トリガー（`is_direct=True`）は `DIRECT_REPLY_ON_MENTION=False` 時 `False`、マスコット怯え極短文時 `False`。さらに `DIRECT_REPLY_IMMEDIATE_PLAIN_ENABLED`（既定 `True`）かつメンション無しの Bot 返信継続（`reference` あり・`mentions` なし）かつ `DIRECT_REPLY_IMMEDIATE_PLAIN_MAX_CHARS`（既定 `120` 文字）以下の短文雑談は通常レス（`False`）を許容する。明示メンション・長文回答・初回呼びかけは直接リプライ（`True`）を維持する。
  3. **`human_gap >= 1`（間に他の人間発言が1件以上挟まっている）:**
     - 経過時間が `REPLY_ELAPSED_SEC_THRESHOLD`（既定 `60.0` 秒）以上、`gap >= REPLY_GAP_THRESHOLD`（既定 `4` 件）、または `is_direct=True` なら直接リプライ（`True`）。
     - 後続の人間発言に別ユーザーが含まれる場合（割り込み・並行会話）は宛先明確化のため直接リプライ（`True`）。
     - 同一ユーザー連投のみが後続している場合は、トピック割り込み（`_is_topic_interrupted`）・指示代名詞始まりキーワード不足（`_starts_with_demonstrative_and_lacks_context`）・1対1対話スタンス（`_is_conversational_dialogue`）のいずれかなら `True`、それ以外は `gap <= 1` や独り言/共感語尾で通常レス（`False`）とする。
- **非質問感嘆・驚きツッコミの誤発火抑止 (`_QUESTION_PATTERNS`):**
  - 「〜じゃないですか」「〜ではないですか」「〜じゃないんですか」「〜くないですか」「〜なんですか！」および驚き感嘆のインターロバン（`！？` / `!?` / `？！` / `?!`）を疑問形パターンから除外し、同一ユーザー連投時等の不要なリプライ強制を抑止する。
- **Bot 発言・`System:` 内心メモの非カウントと `bot_user_id` 伝搬（Ban #162 遵守）:**
  - `_is_system_turn`・`_is_human_turn`・`_collect_human_items_after_target` により、`role="assistant"` / `bot_user_id` 一致の Bot 発言および `role="system"` / `System:` / `(内心のメモ` 等の内部メモ行を `human_gap` および `_is_topic_interrupted` の対象から除外する（`collections.deque` スライス禁止維持）。
  - `_is_topic_interrupted` は `context_queue[-1]` 固定ではなく後続人間メッセージ末尾 `after_humans[-1]` を参照し、双方キーワードが空のときはキーワード判定で誤爆せず `thread_tracker` または別ユーザー割り込み判定へ委ねる。
  - `decide_reply_mode` にオプショナル引数 `bot_user_id: int | None = None` を追加（既存呼び出し 100% 互換）し、`front/discord/reply/reply_core_sending_parts/sending_mixin.py` の `_should_use_direct_reply` から `self.bot.user.id` を伝搬する。
- **観測性 (`[REPLY_MODE]` INFO ログ) とテスト:**
  - `decide_reply_mode` のすべての判定分岐で `[REPLY_MODE] direct=... reason=... gap=... elapsed=... is_direct=...` を `INFO` レベルで出力する。
  - 回帰テスト: `front/discord/tests/test_reply_mode_natural_switching.py`、実 LLM テスト: `front/discord/tests/test_live_llm_discord.py::test_live_llm_reply_mode_natural_switching`。

## §96 `/bot_next_reply` 確定返信フラグの寿命管理とコマンド応答の正直化（§214）
- **フラグ消費の送信完了時限定と処理中状態管理 (`front/discord/force_next_reply.py`, `cog.py`, `events.py`, `events_parts/reactions_and_profiles_mixin.py`):**
  - 確定返信フラグ（`_other_channel_force_next_reply_cids`）の破棄は、`front/discord/force_next_reply.py` の `consume_force_next_reply_on_sent`（フラグ通過メッセージが実際に送信完了した時点：`reply_core_sending_parts/sending_mixin.py`・`research_events_parts/sending_mixin.py`・`reply_core_runtime.py`）の 1 箇所のみに限定する。
  - キュー投入時（`events.py`）では `reset_other_channel_message_count_only` により未返信カウントのみを 0 にリセットし、フラグは破棄せず `mark_force_next_reply_inflight` でチャンネルごとの処理中オーナー（`_other_channel_force_next_reply_inflight[cid] = message_token`）を登録する。処理中の後続非メンション発言は `_should_ignore` を通さず二重通過を抑止する。
  - 送信未達（例外・タイムアウト `model_timeout` / `research_model_timeout`・意味検査落ち `send_gate_reaction_fallback`・陳腐化ドロップ `stale_reply` / `stale_before_processing`・フック遮断 `hook_blocked`・削除済み対象 `target_deleted`・不明応答スキップ `skipped_unknown_reply`・キャンセル `cancelled` 等）で終了した場合は、`release_force_next_reply_inflight` が処理中状態のみを解除してフラグを残し、理由を判別できる INFO ログ（`TRACE other_channel_decision: cid=%s force_next_reply inflight released without send; flag preserved reason=%s message_id=%s`）を出力する。
- **送信時リセットからのフラグ破棄分離 (`front/discord/reply/reply_core_runtime.py`):**
  - `_append_sent_message` の送信後リセットは `reset_other_channel_message_count_only` へ切り替え、自発発言やメンション返信を含む通常送信でカウントは従来どおりリセットしつつ、確定返信フラグは一切破棄しない（なお `harness/agent/orchestrator/proactive_parts/helpers.py` の `reset_other_channel_message_count` は元々カウントのみリセットでフラグ未接触。`ollama_bot/ollama_chat_/ollama_chat_helpers.py` の旧 `_reset_other_channel_message_count` は境界規則上未変更だが `front/discord/` からの呼び出しは全廃）。
- **コマンド応答の正直化と観測性 (`front/discord/admin.py`, `front/discord/force_next_reply.py`):**
  - `/bot_next_reply`・`/bot action:next_reply`・`!bot next` 実行時に `_get_admin_channel_kind` で対象チャンネル種別を判定し、`"other"` 以外（`"primary"` / `"none"`）ではフラグを立てずに「このチャンネルは即時返信の対象外です」の旨を応答する（`"other"` のみ従来どおりの応答・フラグ設定）。
  - フラグ通過返信の送信完了時に INFO ログ `TRACE other_channel_decision: cid=%s force_next_reply reply sent` を 1 回出力する。
- **遅延・背景タスク競合による不発対策 (`background_llm_control.py`, `force_next_reply.py`, `admin.py`, `events.py`, `events_parts/passive_and_emotion_mixin.py`, `reply/reply_core_sending_parts/sending_mixin.py`, `reply/reply_core_runtime.py`):**
  - **ステール落ち回避と高優先キュー:** フラグ処理中オーナー（`is_force_next_reply_owner`）の返信は `ReplySendingMixin._is_stale_reply` で陳腐化ドロップを回避（該当時は `TRACE other_channel_decision: cid=%s force_next_reply bypassing stale drop ...` を INFO 出力し、遅延時は `decide_reply_mode` により直接リプライで送信）し、`events.py` のキュー投入も `REPLY_PRIORITY_FORCE`（通常キュー満杯・ブロック時も優先投入）で扱う（通常返信のステール条件・他チャンネル判定条件は不変）。
  - **背景 LLM タスクのプリエンプションと一時停止:** `front/discord/background_llm_control.py` を新設し、`_maybe_trigger_passive_channel_maintenance` / `_run_passive_channel_maintenance`（`_yield_to_user_replies` と `_bg_llm_lock` 直列化を追加）および `_passive_memory_drain_loop`（`run_preemptible_background_llm_task` 経由で実行し、中断時はループを落とさずジョブを再キュー）をプリエンプション対象に登録する。`/bot_next_reply`（`set_reply_count_to_max`）・`/bot stop`・ユーザー返信キュー投入時に `preempt_background_llm_tasks` で進行中の背景 LLM タスクを即時中断し、さらにフラグ有効中の猶予期間（`FORCE_NEXT_REPLY_BG_PAUSE_SEC`、既定 `300.0` 秒、送信完了で即時解除）は受動メンテナンス・受動記憶抽出ドレインを一時停止する。
  - **文脈画像キャプションの時間上限:** `enrich_context_turns_with_image_captions` のオンデマンド Vision 呼び出しに `DISCORD_CONTEXT_IMAGE_CAPTION_TIMEOUT_SEC`（既定 `35.0` 秒）および `turn_budget_exceeded()` スキップを追加し、返信前処理での長時間ブロックを防ぐ。
  - 回帰テスト: `front/discord/tests/test_force_next_reply_lifecycle.py`・`test_context_image_caption.py`、実 LLM テスト: `front/discord/tests/test_live_llm_discord.py::test_live_llm_force_next_reply_end_to_end`（新設 `background_llm_control.py`・`force_next_reply.py` はいずれも `customize_for_github.py` の `"front"` 公開対象に自動包含）。

## §97 Discord 返信の送信前ガード強化（一人称混入・丸写し・簡体字混入, §210 / 計画書節95）
- **共通純関数モジュール (`front/discord/reply/reply_content_guards.py`):**
  - `contains_foreign_first_person(text, *, allowed_first_persons)`: 引用符（`「」`/`『』`/`""`）および引用行（`> ...`）を除外した本文に対し、`BOT_FIRST_PERSON` から動的解決した許可一人称以外の強い一人称（`オイラ`・`あたし`・`わし`・`俺`・`僕`・`わたくし`・`私` 等）が文頭・読点後などの主語位置に現れた場合のみ `True` を返す（`僕ら`・`俺たち`・`私立`・`オレンジ`・`ボクシング`・`オイラー` 等は誤検知しない）。
  - `is_verbatim_echo(text, *, recent_human_texts)`: 空白・句読点・記号を除去して正規化した候補本文が、直近の他者発言のいずれかと完全一致した場合に `True` を返す（§116 の文単位重複ガードは `min_chars=8` のため「うるさいよ。」等の短文丸写しを拾えない点を補完）。
  - `contains_simplified_chinese(text)`: Shift_JIS（JIS X 0208）に含まれない保守的な簡体字専用コードポイント集合（`词・么・们・让・这・发・过・时・对・现・还・进・远・运・达・门・问・关・认・识・说・话・语・谁` 等）を含む場合に `True` を返す（日本語共有・曖昧字の `国・点・长` 等は対象外）。
- **両経路への組み込みと既存流儀の維持 (`reply_core_sending.py`, `cog.py`):**
  - **通常返信経路（`run_semantic_send_gate`）:** 既存の決定ガード群の直後に `foreign_first_person` / `verbatim_echo` / `simplified_chinese` チェックを追加（個別ゲート `REPLY_FOREIGN_FIRST_PERSON_GUARD_ENABLED` / `REPLY_VERBATIM_ECHO_GUARD_ENABLED` / `REPLY_SIMPLIFIED_CHINESE_GUARD_ENABLED`、いずれも既定 `True`。`CHARACTER_DEVIATION_AUTO_WATASHI_REPLACE` 有効時は既存の `私` 自動置換と競合させない）。違反時は `[SEND_GATE] content guard rejected: check=...` を WARNING 記録し、既存の単回再生成・`on_violation` 流儀に従う。
  - **自発発言経路（`ProactiveContentGuardMixin` → `front/discord/cog.py` の `OllamaChatCog`）:** `OllamaChatCog` の MRO で `OllamaChatAgentMixin` の直前に `ProactiveContentGuardMixin` を配置し、`_sanitize_proactive_reply_with_reason` で親検証通過後に同一の 3 チェックを実行する（`channel_context_cache` から直近人間発言を抽出）。違反時は `[PROACTIVE_GUARD] rejected candidate: check=...` を WARNING 記録し `("", check_name)` を返して既存の候補比較・リトライ・スキップ流儀に従う（境界規則上 `harness/agent/orchestrator/proactive_parts/prompts_mixin.py` 本体は未編集）。
  - 回帰テスト: `front/discord/tests/test_reply_content_guards.py`、実 LLM テスト: `front/discord/tests/test_live_llm_discord.py::test_live_llm_content_guards_and_regeneration`（`reply_content_guards.py` は `customize_for_github.py` の `"front"` 公開対象に自動包含）。

## §98 Discord 感情スコアリングの繰り越し（キュー滞留時の採点機会保持, §216 / 計画書節97）
- **背景と目的 (`front/discord/cog.py`, `front/discord/events_parts/base.py`, `front/discord/events_parts/passive_and_emotion_mixin.py`):**
  - 同一チャンネル×発言者キー `(cid, uid)` の LLM 感情採点（`EMOTION_LLM_SCORE_INTERVAL` 既定3回に1回・`EMOTION_LLM_SCORE_SKIP_PEAK` 既定 `0.20` 以上）で、採点の番が返信キュー滞留（`_reply_queue.qsize() > 0`）と重なってスキップされた際に採点機会が消失する欠陥を修正する。間引き条件・即時ヒューリスティック反映・複合感情の計算と保存および `config_*.py` は不変とする。
- **繰り越し状態の保持・設定・発動・解除・上限破棄:**
  - `OllamaChatCog.__init__`（`cog.py`）に非永続の辞書属性 `_emotion_score_carryover: dict[tuple[int | None, int | None], int]` を新設し（`_EventsPartsBase` にも型宣言、`passive_and_emotion_mixin.py` 側では `_get_emotion_score_carryover` で遅延初期化）、チャンネル×発言者単位で経過発言数を保持する。
  - `_run_emotion_update_for_message` で `llm_scoring=True`（かつ `incoming_scores is None`）のタスクが `queue_size > 0` によりスキップされた場合のみ、キーを繰り越し中に設定（既に繰り越し中なら経過回数をリセットせず維持）し、INFO ログ `TRACE emotion: scoring deferred by queue; carryover set channel=%s author=%s` を記録する（`llm_scoring=False` のタスクでは設定しない）。
  - `_schedule_emotion_update` では、繰り越し中のキーについてカウンタの回数条件（`count % interval == 0`）を待たずに LLM 採点を予定し（`peak_val >= skip_peak` のピーク条件は従来どおり適用）、発動時は INFO ログ `TRACE emotion: carryover scoring scheduled channel=%s author=%s` を記録する。
  - 実際に `_update_emotion_state`（`incoming_scores is None`）が実行される時点で繰り越しを解除する。再びキュー滞留で飛んだ場合は維持し、同一キーで `EMOTION_LLM_SCORE_CARRYOVER_MAX_MESSAGES`（コード側既定値 `6`）回分の発言を過ぎても採点できなかった場合は繰り越しを破棄して INFO ログ `TRACE emotion: carryover discarded after max messages channel=%s author=%s (elapsed=%d max=%d)` を記録する。
  - 回帰テスト: `front/discord/tests/test_llm_call_reduction.py`、実 LLM テスト: `front/discord/tests/test_live_llm_discord.py::test_live_llm_emotion_scoring_carryover_and_composite_update`。

## §99 歌唱のブラウザ格上げ（§224 / 計画書節98）
- 節98 歌唱のブラウザ格上げ（§224）: 歌詞が直接取得＋DOM パーサで取れない場合に限り、`research_dispatch` の `browser_read_url` で1リクエスト最大1回まで MCP（Chrome）へ格上げする。MuseScore のテンポもページ本文を MCP で読んで抽出する。ブラウザは直列化された共有資源のため、歌唱フローから無制限に呼ばないこと。
- 実装: `front/discord/commands/sing.py`（`_fetch_page_text_via_browser`・`_BrowserEscalationBudget`・`_try_browser_lyrics_escalation`・`_extract_musescore_song_url`）、回帰テスト: `front/discord/tests/test_sing_browser_escalation.py`。

## §100 リンク要約のブラウザ格上げ（§229 / 計画書節99）
- 節99 リンク要約のブラウザ格上げ（§229）: 軽量取得で要約が取れなかった URL は、1メッセージ最大1件・X ドメインを除き、research_dispatch の browser_read_url へ格上げする（OLLAMA_LINK_SUMMARY_BROWSER_ESCALATION、既定 True）。ブラウザは直列化された共有資源のため、対象を広げないこと。
- 実装: `front/discord/common/message_media.py`（`_escalate_failed_link_summary`・`build_message_media_context` の `return_failures=True` 連携・`OLLAMA_LINK_SUMMARY_BROWSER_TIMEOUT_SEC` 既定 `15.0` 秒）、回帰テスト: `front/discord/tests/test_link_escalation.py`。

## §101 意味ガードの検査失敗（§239 / 計画書節100）
- 節100 意味ガードの検査失敗（§239）: 意味ガードの検査がタイムアウトしたら1回だけ再試行する。再試行も失敗した場合は fail-open を維持するが、inspection unavailable (fail-open) の専用マーカーで必ず数えられる形にする。無言で検査が無効化される状態に戻さないこと。
- 実装: `front/discord/reply/semantic_guard.py`（`SEMANTIC_GUARD_INSPECTION_RETRY` 既定 `True`・`_is_inspection_timeout_error`・`_call_inspection_llm_with_retry`・`get_semantic_inspection_stats` / `reset_semantic_inspection_stats`・`[SEMANTIC_GUARD] inspection unavailable (fail-open)` WARNING ログ）、回帰テスト: `front/discord/tests/test_semantic_guard_retry.py`。

## §102 返信経路の think 指定と予算内訳（§243 / 計画書節101）
- 節101 返信経路の think 指定と予算内訳（§243）: 分析・分類系の呼び出しは think=False を明示する（未指定はモデル既定の最重思考になりうる）。ターン予算の超過ログには呼び出し種別の内訳を残し、長時間化の原因を後から追える形を保つ。
- 実装: `front/discord/turn_budget.py`（`record_turn_budget_call`・`get_turn_budget_call_breakdown`・`format_turn_budget_breakdown`・`turn_budget_call_scope`）、`front/discord/events_parts/reactions_and_profiles_mixin.py`（`[TURN_BUDGET] ... breakdown=%s`）、`front/discord/reply/{reply_core.py,reply_core_model_call.py,reply_core_runtime.py,reply_core_sending.py}`・`front/discord/lifecycle/ollama_chat_model_call.py`・`front/discord/research_events_parts/{decision_mixin.py,generation_mixin.py,sending_mixin.py}`・`front/discord/events.py`・`front/discord/admin.py`・`front/discord/events_parts/prospective_mixin.py`・`front/discord/research_followup.py`、回帰テスト: `front/discord/tests/test_turn_budget_breakdown.py`。

---

## 🛠️ 検証手順
```bash
PYTHONPATH=mock_libs:. pytest --import-mode=importlib front/discord/tests ollama_bot/tests/test_reply_classifier.py
PYTHONPATH=mock_libs:. mypy --config-file mypy.ini front/discord
```

## 巨大ファイルへの新規コード追加禁止
- 100KB を超える .py ファイルへ、新しい関数・メソッド・クラスを追加しないこと。
- 新規コードは、同ディレクトリの兄弟モジュール（新規ファイル）、または既存の分割パッケージ（例: front/hutaba/client/img2channet_parts/）へ新設し、巨大ファイル側の変更は import と呼び出し箇所の最小限に留めること。
- 既存コードの小規模な修正（バグ修正・文言やパラメータの変更など）はこの限りではない。
- ファイルを新規作成した場合は、customize_for_github.py による公開エクスポートの対象に含まれているかを必ず確認すること（対象外だと公開側から静かに消える）。

## 🧪 実 LLM（Live LLM）疎通テストの必須化
- **モック単体テスト＋実 LLM テストの 2 層検証:** 従来のモック単体テスト（`PYTHONPATH=mock_libs:. pytest ...`）に加えて、返信生成・送信ゲート・調査/ファクトチェック・分類器・ゲーム・フィードバック等 LLM 応答に依存する変更を行った場合は、**実際の稼働 LLM エンドポイント（Ollama / `llama-server` / `llama_gateway`）へ実際に問い合わせる疎通テスト**を実施すること。
- **実行方法（`mock_libs` 外し＋実環境設定）:** `mock_libs/aiohttp` は実 HTTP 通信を `NotImplementedError` で遮断するため、実 LLM テスト時は `PYTHONPATH` から `mock_libs` を外して実環境の `aiohttp` を使用し、`.env` または環境変数（`OLLAMA_BASE_URL`, `OLLAMA_MODEL`, `OLLAMA_MIDDLE_MODEL`, `OLLAMA_CLASSIFIER_MODEL`, `OLLAMA_USE_OPENAI_API` 等。`config_test` のダミーモデル名は使わない）で実稼働モデルへ接続すること。
- **既存モックテストとの分離:** 実 LLM へ接続する pytest テストを追加する場合は、既存のモック単体テストやオフライン環境を壊さないよう、環境変数ゲート（`LIVE_LLM_TEST=1`）または `@pytest.mark.live_llm` で分離すること（例: `PYTHONPATH=. LIVE_LLM_TEST=1 pytest -v -m live_llm ...`）。
- **外部投稿・本番データ保護の厳守:** 実通信の対象は LLM 推論エンドポイントのみとし、**Discord・ふたば（`*.2chan.net`）・X への実投稿や本番 DB・本番設定ファイル（`config_*.py`）の書き換えは絶対に行わないこと**（Discord オブジェクトはモック、DB 検証時は一時 SQLite または `:memory:` を使用）。
- **接続不可時の誠実な報告:** 実 LLM サーバが停止中・到達不可・タイムアウト等で問い合わせできなかった場合は、モックテストの結果だけで完了とみなさず、実 LLM 疎通テストが未実施／失敗した事実と接続先・エラー内容を必ず明示報告すること。

