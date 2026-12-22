# 🌸 Front Hutaba サブプロジェクト開発ガイドライン (AGENTS.md)

本ディレクトリ（`front/hutaba/`）は、**ふたば☆ちゃんねる（`*.2chan.net`）のスレッド取得・Shift_JIS/HTML解析・レス投稿I/O・スレ監視・そうだねフィードバック学習**を担当する独立サブプロジェクトです。
プロンプト生成責務を持たず、掲示板I/Oおよびフロント固有サニタイズに専念する「純粋なフロント・I/O層」として動作します。

---

## 🎯 担当範囲と責務
1. **クライアント・スクレイピング・投稿基盤（`client/`）**:
   - `img2chan.py`, `img2channet.py`, `img2channet_parts/` による Shift_JIS HTML 解析、カタログ上位取得（`fetch_img_top5_threads` の `server="img" | "may"` 両対応）、消滅予定時刻解析（`parse_hutaba_thread_expiration` による `HH:MM頃消えます` / 古いスレ警告の抽出）、投稿文整形・サニタイズ（`sanitize_img_post_text` 等）、引用解決、Chrome MCP / HTTP フォームによるレス送信。
   - **プロンプト生成基盤のハーネス委譲:** プロンプト構築ロジック（`build_img_thread_post_prompt`, `build_img_thread_followup_post_prompt`, `build_img_thread_post_system_prompt`、書き込み後感情プロンプト `build_hutaba_post_emotion_prompt` 等）の正本は `harness/agent/prompt_parser/prompt_manager/board_prompts.py` に完全委譲・集約されており、`client/img2channet_parts/20_post_text.py` では薄いシムとして再エクスポートのみを提供。
2. **自律投稿・スレ監視・そうだね学習（`monitor/`）**:
   - `img2chan*.py` による定期/自律レス投稿、気分（感情状態 `mood`, `dominant_emotion`, `curiosity`, `excitement`, `fatigue` 等）に基づく `img` / `may` 巡回サーバー選定（`_select_hutaba_patrol_board`）と自発スレ巡回・選定（`_img2chan_proactive_post_loop`、候補枯渇時の他方サーバー自動フォールバック）、10分以内消滅スレ自動除外（`_is_hutaba_thread_expiring_soon`）、スレッド完走ケアと荒らし早期撤退（Vandalism Detection）、書き込み後のLLM動的感情・理由作文（`_generate_hutaba_post_emotion_via_llm`）、そうだね数推移の記録と学習、感情連動（Discord Presence/Bio同期）、追撃・相槌スケジューリング。
3. **スレッド要約・調査ツール提供（`thread_reader.py`, `tools.py`, `utils.py`, `adapter.py`）**:
   - `img_top5_dispatch`, `img_thread_dispatch`、直接返信テンプレート生成、URL 正規化、`HutabaAdapter`。

---

## 🏛️ コア機能・アーキテクチャ仕様

### 1. 自発スレッド巡回・選定機能 ＆ 気分によるimg/may選定 ＆ 10分以内消滅スレ・配信実況・リクエスト除外フィルター
- `HUTABA_PROACTIVE_POST_ENABLED`（既定 True）に基づき、`_img2chan_proactive_post_loop` がバックグラウンドでカタログ（`fetch_img_top5_threads`）を定期巡回。
- **気分（感情状態）に基づく巡回先選定 (`_select_hutaba_patrol_board`):**
  - 現在の感情状態（`mood`, `dominant_emotion`, `curiosity`, `excitement`, `fatigue`, `loneliness` 等）および同一サーバー連続巡回補正（飽き防止）に基づき、`may.2chan.net`（賑やか・刺激・雑多志向）と `img.2chan.net`（落ち着いたゆるい空気志向）の確率を動的計算して巡回先を決定。
  - 選定されたサーバーで有効な候補スレッドが0件だった場合、自動的にもう一方のサーバーへフォールバック巡回を実施。
- **フィルタリング条件:**
  - 直近書込除外（TTL 3600秒）、荒らしブラックリスト除外。
  - **終盤スレッド除外 (`HUTABA_MAX_PROACTIVE_THREAD_RES_COUNT`、既定 650件):** 新規参入時のスレッドレス数が 650件 を超えているスレッドは、書き込み直後に落ちるリスクや文脈固定化を防ぐため自発新規選定から自動除外（既存監視中スレの完走ケア上限 850 とは分離）。
  - **10分以内消滅スレ除外 (`_is_hutaba_thread_expiring_soon`, `HUTABA_MIN_THREAD_REMAINING_SEC=600`):**
    - `parse_hutaba_thread_expiration` により `HH:MM頃消えます` や `このスレは古いので、もうすぐ消えます。` の警告文を解析。
    - 残り時間が10分（既定600秒）以内のスレッドは、書き込み直後に落ちる無駄を防止するため自発選定および自発書き込み直前から自動除外。
  - **配信・実況スレ除外（`HUTABA_EXCLUDE_STREAM_THREADS`、既定 True）:**
    - リアルタイム映像・音声の視聴前提スレは文脈追随が不可能でハルシネーション・キャラ崩れの原因となるため自発選定から自動除外（`_is_img2chan_stream_or_live_thread`）。
    - URL検知: YouTube（`watch?v=`, `live/`, `shorts/`, `youtu.be/`）、Twitch、ニコニコ生放送、ツイキャス、SHOWROOM、OPENREC、および jump.php による外部リンク。
    - キーワード検知: タイトルや本文冒頭80文字の生配信、実況、歌枠、耐久配信、飲酒配信、同時視聴、歌枠リレー、建てるぜ、次スレ、避難所、本スレ等。
  - **リクエスト・お題募集スレ除外（`_is_img2chan_request_thread`、`HUTABA_EXCLUDE_REQUEST_THREADS=True`）:**
    - AIイラスト生成、お絵描きリクエスト、コラネタ募集等のスレッドは特定の制作・作業目的であり雑談に馴染まないため自発選定および自発書き込み直前から自動除外。
    - キーワード・構文検知: 【〜リクエスト〜】、AI/イラスト/お絵描き/手描き/絵/コラ ＋ リクエスト/リク、リクエスト/リク ＋ スレ/受付/募集/会場/所/部屋、リクエスト/リク ＋ どうぞ/ある/あれば/ください/待ってます/お願いします、お題/ネタ ＋ 募集/リクエスト等。
- ペルソナ・興味に基づいて最適なスレッドを1件選定し、初回レスを投稿してセッションを開始。

### 2. スレッド完走ケアと荒らし・不毛スレ早期撤退機構
- **完走ケア:** スレがdat落ち・消滅（`_img2chan_thread_dropped`）するまで監視セッションを維持。スレが落ちた時点で `status = "completed"` として正常終了。
- **自発的相槌・追撃 ＆ 被返信レス限定選定アルゴリズム（誰の返信もついてないレスへの返信完全防止）:**
  - 引用返信がない場合でも、一定クールダウン経過かつ会話進行時に自然な相槌・追撃レスを検討。
  - **被返信レス限定選定 (`_maybe_schedule_img2chan_autonomous_chitchat`, `calculate_img_thread_reply_counts`):**
    - 単に直近の独り言レスに飛びつくのを防ぐため、スレッド内の全レスから引用（`>`）およびアンカー（`>>`）による被返信数を集計（`calculate_img_thread_reply_counts`）。
    - 他者から既に返信をもらっているレス（被返信数 > 0）のみをターゲット候補として抽出し、最もホットなレスを選定（`_select_img2chan_chitchat_target`、同数の場合は新着優先）。
    - **誰の返信もついていないレスしかない場合は相槌タスクを確実にスキップ（見送り）**し、誰の返信もついてないレスへの返信を完全に遮断。
  - **フォールバック引用推定での誰の返信もついてないレスの完全除外 (`_infer_fallback_quote_post_no`):**
    - 語彙重複があっても誰からも返信されていないレス（`reply_counts <= 0`）は即座に対象外として除外し、単独書き込み（返信なしタイプ）を確実に維持。
- **荒らし検知（Vandalism Detection）による早期撤退:**
  - 攻撃的表現・差別表現の急増（30%以上）、同一文連投スクリプト、意味不明な記号爆撃を検知した場合は直ちに `status = "aborted"` をセットし、返信タスクをキャンセルして撤退。
  - 当該URLをブラックリストへ登録し、不毛な書き込みを防止。

### 3. Discordユーザー返信最優先（Yield）＆ 返信キュー・前処理待機完全連携 ＆ 中断・途中再開機構（Stateful Resumption）
- **包括的ビジー判定と完全譲歩待機 (`_is_discord_user_reply_busy`, `_wait_for_discord_user_replies_idle`):**
  - 単なる `_active_user_reply_count > 0` だけでなく、ターン待機中（`_active_user_reply_turn_count > 0`）、返信キュー待機中（`_reply_queue.qsize() > 0`）、および Discord 側のビジー判定メソッド（`_is_user_reply_busy()`）を包括的にチェック。
  - キュー待機中やWeb検索・前処理中も含め、Discord側が完全にアイドルになるまで待機・譲歩し、スレッド選定・スレ画Vision推論・レス生成によるDiscord返信遅延を完全根絶。
  - 起動直後の初期遅延（`HUTABA_PROACTIVE_POST_INITIAL_DELAY_SEC`）の既定値も 120.0秒 に引き上げ。
- 自発選定前、スレッドフェッチ前、返信生成前、投稿待機中に必ず `await self._yield_to_user_replies()`（内部で `_wait_for_discord_user_replies_idle` 実行）を呼び出し、Discord側のユーザー応答速度を最優先（Preemption）。
- 中断時には `thread_state` にチェックポイント（対象レス番号・アクション）を退避し、Discord返信完了後に最新差分を取得してスムーズに途中再開。

### 4. Discord返信生成機構の流用 ＆ 匿名ユーザー（としあき）対応 ＆ 中国語・簡体字サニタイズ
- スレッド履歴をターン構造へマッピング（OP=初回発言、既存レス=会話履歴、引用元=最新発言）し、Discordの返信パイプライン（`_call_reply_model_or_fallback`）を流用。
- 匿名性保護: `author_id="toshiaki"` 固定。特定個人名（「○○さん」等）の捏造をサニタイズ（`_sanitize_hutaba_reply_text`）で完全排除。思考タグ（`<think>...</think>`）を除去。エピソード記憶として保存。
- **中国語・簡体字混入サニタイズ (`_sanitize_img_post_chinese_leak`, `sanitize_img_post_text`, `sanitize_img_post_submission_text`):**
  - `劲儿`（直前が和文なら`っぷり`、単独なら`気合い`）、`为什么`（`どうして`）、`已经`（`すでに`）、`一点儿`（`少し`）等の語彙置換、および `劲`→`気`、`试`→`試`、`这`→`この`、`们`→`たち`、`欢`→`歓` 等の簡体字マッピングを実施し、不自然な中国語漏洩を水際で自然な日本語に変換・サニタイズ。英単語（`ComfyUIのLoRA` 等）や保護URLはそのまま維持。

### 5. 感情値変動とDiscord概要欄（Presence/Bio）連動 ＆ LLM動的感情理由作文
- スレ書き込み時および「そうだね」獲得時に感情値を更新。
- **スレッド書き込み成功時のLLM動的感情理由作文 (`_generate_hutaba_post_emotion_via_llm`):**
  - 固定文字列（「ふたば（img）でとしあきと雑談した」）や定型テンプレ文による更新を完全廃止。
  - スレッドの話題、返信先のとしあきの発言、自分が実際に書き込んだレス本文に基づき、LLM（`HUTABA_POST_EMOTION_SCHEMA`）自身が内的感情（dominant_emotion、scores）とその感情になった具体的な理由（`reason`、句点終わり1文）を動的に作文・反映。
  - LLM呼び出し失敗・タイムアウト・未接続等で LLM 評価（`dict`）が得られない場合は、スコアへの加算・減衰や `dominant_emotion`・`reason` の上書きを一切行わず前回状態を保持する（§215 / 項目71）。
  - 前回の感情の残り火による主要感情（dominant）の食い違い（BAN-144）を防止するため、既存スコアに自然減衰（`decay_factor = 0.75`）を適用した上で感情スコアをマージ・正規化。
- 感情更新後に `_sync_emotion_presence(force=True)` を実行し、DiscordのPresence/Bioへ即座に反映。

### 6. ログ接頭辞 `[hutaba]` の統一 ＆ 投稿発言内容のログ記録 ＆ 全フロント共通行動ログ連携
- ロガー名を `logging.getLogger("front.hutaba")` に統一。
- ふたば関連の全ログ出力先頭に `[hutaba] ` 接頭辞を付与。
- **投稿発言内容の記録:** レス生成完了時（`レス文生成完了`）、書き込み実行開始時（`スレッド書き込み開始`）、成功時（`スレッド書き込み成功`）、失敗時（`スレッド書き込み失敗`）、およびスレッド反映確認時（`スレッド書き込み反映確認`）において、発言内容（`comment`）および対象URL・投稿番号を確実にログ（`INFO`/`WARN`）へ記録。
- **全フロント共通行動ログへの記録:** スレッド書き込み成功時（`success=True`）、`ACTIVITY_LOG_ENABLED`（既定 `True`）に基づき `memory_store.add_bot_activity` を呼び出し、`front="futaba", kind="post", summary=comment[:400], source_ref="{board}/{thread_id}"`（レス先がある場合は `detail="レス先: ..."`（最大80字））として行動台帳に記録。投稿失敗時は記録しない。

### 7. 自己連投・自己返信・自作自演の完全防止ガード
- **スレッド末尾の自己連投防止ガード (`_maybe_schedule_img2chan_autonomous_chitchat`):**
  - スレッドの最新レス（末尾）が自分自身（`own_post_nos` または `own_post_texts`）である場合は絶対に追撃・相槌を行わない（他人のレス待ち）。
  - 直近の自己投稿以降に他人の新着レスが1件も届いていない場合も即座にリターンし、一人連投・自作自演を遮断。
  - `HUTABA_AUTONOMOUS_CHITCHAT_ENABLED`（既定 `False`）による制御。
- **自己返信多重防御 (`_run_img2chan_followup_reply_task`):**
  - ターゲットレスの投稿番号（`post_no`）または本文（`text`）が自身の投稿履歴（`own_post_nos`, `own_post_texts`）に含まれる場合、タスク開始時に検知して即座に破棄。
- **引用返信候補からの自己レス完全除外 (`_discover_img2chan_quote_reply_candidates`):**
  - 投稿番号の一致判定に加え、本文（`reply_text`）が過去の自己投稿本文（`own_post_texts.values()`）と一致する場合も候補から除外。

### 8. プロンプト生成基盤のハーネス委譲と純粋なフロント・I/O層の維持
- 設計原則（principles.md 項目1.17）に基づき、プロンプト生成ロジック（`build_img_thread_post_prompt`, `build_img_thread_followup_post_prompt`, `build_img_thread_post_system_prompt` 等）の正本は `harness/agent/prompt_parser/prompt_manager/board_prompts.py` に完全集約。
- `front/hutaba/` はプロンプト構築ロジックを直接抱え込まず、薄いシム（再エクスポート）として後方互換性のみを担保。
- 本サブプロジェクトは、スレッド取得・Shift_JIS/HTML解析・レス投稿I/O・スレッド監視、およびフロント固有のサニタイズ（`sanitize_img_post_text` 等）に専念する「純粋なフロント・I/O層」としてのアーキテクチャ境界を厳格に維持。

### 9. ふたば返信生成への長期記憶（`memory.db`）接続 ＆ 長大スレッド序盤・中盤文脈保持
- **長期記憶・チャンネル要約接続:**
  - `_generate_hutaba_reply` において、`self.memory_store` を参照し `get_relevant_memories` を実行して `memory.db` から関連記憶およびチャンネル要約を動的取得。
  - スレッド単体（`channel_id=thread_no`）でヒットしない場合は `channel_id=None`（全体フォールバック）で過去の雑談・そうだね学習エピソードから最大3件の記憶を補完。
  - `sanitize_memory_candidates`（直前自己発言 `last_own_post_text` 考慮）を通してエコー汚染・会話ログ混入を防止。
- **長大スレッド序盤〜中盤文脈保持 (`_extract_early_thread_context_lines`):**
  - スレッド進行時（`len(posts) > 8`）に、直近8レス（`posts[-8:]`）で捨てられていた序盤〜中盤（`posts[:-8]`）から重要な文脈（OP前提、引用、疑問、主張・宣言、そうだね獲得レス、等間隔サンプリング）を最大6行抽出し、`early_context_lines` としてプロンプトへ注入。
  - プロンプト生成関数の新旧互換性のため、`TypeError` 発生時は `channel_summary` 先頭へ安全に結合する多重防御を配備。

### 10. 初回投稿時の引用先レス解決 ＆ オウム返し・自己投影ミラーリング検査と再試行
- **引用先レスの解決 (`_resolve_img2chan_quoted_target_reply`):**
  - 初回投稿時（`target_reply is None`）であっても、LLMが返した `quote_post_numbers` / `quote_reply_numbers`（JSON応答パース）、または直近レスとの語彙重複から自動補完された `inferred_post_no`（`_infer_fallback_quote_post_no`）に基づき、スレッド内の該当レス（辞書）を `effective_target_reply` として逆引き解決。
  - レス側の語彙がコメント内に含まれる部分一致判定（双方向サブストリング照合）により、複合名詞（「手順書」等）の自動補完漏れを防止。
- **オウム返し・自己投影ミラーリング検査の徹底 (`_img2chan_comment_parrot_reason`):**
  - `effective_target_reply` を対象として、`looks_like_img_reply_parrot` およびハーネス側の `looks_like_parrot_reply`（`_looks_like_self_projection_mirror_echo`）によるオウム返し検査を先行実行。
  - 相手の一部の行動や単語だけを拾って「私も毎回〜派なんですよ」「自分も〜するタイプです」と主語を自分にすり替えるだけの1文同調（自己投影ミラーリング・実質オウム返し）を確実に検知・棄却。
- **初回投稿の動的リトライループ (`anti_parrot`):**
  - 棄却時、初回投稿であっても `effective_target_reply` を元に `_build_img2chan_followup_retry_prompt`（相手の行動背景へのツッコミを促すプロンプト）を動的生成し、引用番号を引き継ぎつつ `anti_parrot` バリアントで再生成を実行。

### 11. スレッド内の相談・質問レス分類 ＆ 解決策Web検索最優先 ＆ 自己投影共感ミラーリング検知
- **相談・質問レスの事前抽出・分類 (`_classify_hutaba_reply_for_research`, `_find_hutaba_consultation_target_reply`):**
  - 初回レス生成時（`target_reply is None`）でも直近25件から相談・困りごと・意見募集レス（`is_consultation=True`）を末尾（新しい順）から自動抽出。
  - 画像ファイル名（`fu7481248.jpg`, `fu7481248`）や一般語ノイズ（`無限`, `時間`, `自分`, `途方`, `常駐` 等）を `_HUTABA_FILENAME_TOKEN_RE` / `_HUTABA_CONSULTATION_TERM_STOPWORDS` で除外し、高精度なトピック名詞を抽出。
- **解決策Web検索の最優先ディスパッチ (`_resolve_hutaba_thread_topic_context`):**
  - 相談・意見募集レスが検出された場合、OPのファイル名や雑多な単語ではなく、相談トピック＋代替・対策・方法クエリで `research_dispatch` を最優先実行。
  - 相手の困りごとに対する実用的な解決策ヒント（`>>483 解決ヒント調査`）をプロンプトへ注入し、長文丸写しや自己投影語りを抑止して実践的なアドバイスを生成。
- **自己投影共感ミラーリングの厳格検知 (`_img2chan_comment_parrot_reason`):**
  - 相談・困りごとレスに対して「私も〜探してて困ったことあるんですよ」「自分も〜で悩んだことある」と主語を自分に置き換えて同調するだけで具体的な解決策（`クロール`, `スクレイピング`, `チェック`, `確認`, `探すと`, `探ったら`, `残って`, `放置`, `ツール`, `スクリプト`, `拡張機能`, `通知`, `差分`, `巡回`, `代替`, `しか無い` 等）を含まない空虚な返信を `self_projection_sympathy_mirror`（BAN-168/BAN-171）として検知・棄却し、`anti_parrot` バリアントで再試行。
- **特定ペルソナ依存の排除と判定・正規化の汎用化 (`_SELF_PROJECTION_SYMPATHY_RE`, `_matches_self_projection_sympathy`, `_SIBLING_PERSONA_SUFFIX_RE`, `_normalize_for_sibling_plagiarism_check`):**
  - 掲示板監視共通ロジックに直書きされていた特定キャラ名や感嘆詞（「コイト」「ぴゃっ」等）を完全排除し、普遍的な日本語一人称（`私`, `わたし`, `あたし`, `僕`, `ぼく`, `俺`, `おれ`, `自分`, `うち`）および一般的語尾・フィラーによる正規化・検知へ汎用化。プロンプト追加指示や調査注記の例文も普遍的一人称へ統一。
  - 静的正規表現（`_SELF_PROJECTION_SYMPATHY_RE` / `_SIBLING_PERSONA_SUFFIX_RE`）への特定キャラ名直書きを避けつつ、実行時には `img2chan_posting_parts/text_guards.py` の `_resolve_dynamic_first_persons` 経由で `BOT_FIRST_PERSON` を動的に解決し、`_matches_self_projection_sympathy`（自己投影共感ミラーリング判定）および `_normalize_for_sibling_plagiarism_check`（兄弟レス盗用正規化）へ自動反映する。

### 12. 事前Web調査メモのノイズ棄却注記 ＆ メタ検索失敗レポート（辞書引き報告）の検知・再生成リトライ
- **事前調査メモのノイズ棄却注記付与 (`_resolve_hutaba_thread_topic_context`):**
  - スレッド主題・略称やとしあきの比喩・造語に対して事前調査を行った際、共起語由来の無関係な別作品・一般ニュースのノイズにLLMが引きずられるのを防ぐため、プロンプト注入テキストに「無関係な検索ノイズは無視すること」「検索報告は行わないこと」の注記（`_research_memo_note`）を付与。
  - キャッシュ（`thread_state["topic_research_summary"]`）には純粋な要約テキストを保持しつつ、相談・質問レス（`- 相談・意見募集レス` / `- 質問レス`）以外の主題事前調査メモ返却時にのみ注記を添える。
- **メタ検索失敗レポート（辞書引き報告）の検知・棄却 (`_img2chan_comment_parrot_reason`):**
  - 「調べてみたけど定義が確認できなかった」「〜のニュースばかり並んできちゃって」「特定の作品のネタですか？」といった、Web検索失敗や辞書解説をとしあきに報告してしまうレスを `_HUTABA_META_SEARCH_REPORT_RE` で検知。
  - `"meta_search_failure_report"` として棄却し、Bot素性の露呈や不自然なメタ会話を遮断。
- **リトライプロンプトの強化 (`_build_img2chan_followup_retry_prompt`):**
  - 棄却後の `anti_parrot` バリアント生成時、事前調査メモのノイズを無視し、検索失敗レポートを厳禁として前後のレスの流れに対する等身大のツッコミ・共感を生成するよう指示を強化。

### 13. 中盤レス全件保持（`all_replies`） ＆ マクロ話題抽出サマリー（`_extract_img2chan_macro_topic_summary`） ＆ Thoughtスキーマ導入 ＆ 空引用補完廃止
- **中盤レス全件保持 (`parse_img_thread_html`):**
  - 長大スレッドにおいて `cutoff` による中盤レスのドロップを防止するため、`result["all_replies"]` に全件レスリストを常時保持。スレッド全体の話題遷移・文脈を失わずに追跡。
- **マクロ話題抽出サマリー (`_extract_img2chan_macro_topic_summary`):**
  - 序盤（1/3）と中盤〜終盤（2/3）の頻出語を比較分析し、「スレッド初期の主題」と「中盤〜現在の盛り上がりトピック」を2層で要約抽出。
  - 話題転換（ラプチリオン等）が発生したスレッドでも現在の支配的トピックに即したレス生成を支援。
  - `build_img_thread_post_prompt` / `build_img_thread_followup_post_prompt` へ渡す際は `TypeError` ガードを配備し後方互換性を保証。
- **Thoughtスキーマ導入 ＆ 本文漏洩ガード:**
  - `IMG_THREAD_POST_COMMENT_SCHEMA` に `"thought"` フィールド（返信意図・境界整理用の思考メモ）を追加。
  - モデルが思考メモを本文（`comment`）に重複出力（漏洩）した場合は確実に棄却し、`anti_leak` プロンプトで再試行。
- **空引用時の強制引用補完廃止:**
  - モデルが `quote_post_numbers: []` を返した場合、わずかな語彙重複から無理に直近レスへ誤爆引用する `_infer_fallback_quote_post_no` の強制自動代入を廃止。
  - スレッド全体に対する独立した感想・発言として安全に投稿。

### 14. 誰の返信もついてないレスへの引用剥奪ガード ＆ 返信なしタイプのレス生成維持（初期スレッド用）
- **水際サニタイズ (`_generate_hutaba_reply`):**
  - 10レス未満の初期スレッドにおいて、モデルが自発的に `quote_post_numbers` や `quote_reply_numbers` を指定してきた場合でも、対象レスがスレッド内で誰からも返信されていない（`reply_counts <= 0`）レスであれば、引用指定を解除（空配列化）。
  - 初期スレにおいて「返信しないタイプのレス（本文のみの独立発言）」として安全に投稿させ、誰の返信もついていないレスに絡みに行く事故を水際で防止。

### 15. 被返信判定のキー正規化 ＆ 会話ツリー解決による親レス自動補正（Conversation Tree Resolution）
- **キー全形式登録と正規化照合 (`calculate_img_thread_reply_counts`, `_generate_hutaba_reply`):**
  - `calculate_img_thread_reply_counts` において、`norm_no`（数字のみ）、`No.{norm_no}`（プレフィックス付き）、レス番号 `number`、および元の文字列キーの全形式をカウント辞書のキーとして登録し、モデルの出力形式揺れ（`"No.1484064607"` や `"1484064607"`）による被返信判定ミス・引用剥奪を根絶。
- **会話ツリー親レス自動補正 (Conversation Tree Resolution):**
  - モデルが末尾や未返信レス（誰からも返信されていないレス）を指定した場合でも、そのレスが引用している親レス（被返信ありの話題の起点）を探索（`find_img_thread_quoted_posts`）。
  - 親レスが存在し被返信数 > 0 であれば親レスの投稿番号へ自動補正して引用を維持し、会話の流れを断ち切らずに安全に会話ツリーへ合流。

### 16. 被返信レス事前確定 ＆ 引用剥奪の完全廃止と最多被返信レス強制合流（7重防御）

> [!IMPORTANT]
> **【ふたば引用ルールの決定版仕様表】（セクション14, 15, 16, 25, 71の統合仕様）**:
> ふたばスレッドへの投稿における引用（`quote_post_numbers`）は、以下の3ケースに厳格に分岐します。エージェントは過去の過渡的記述に惑わされず、この仕様表に従ってください：
>
> | ケース | 条件 | 確定動作 | 根拠セクション |
> | :--- | :--- | :--- | :--- |
> | **ケースA: 個別返信** | `target_reply is not None` | **引用先不変性の死守:** 被引用数チェック・親レス探索・最多被返信合流を**一切実行せず**、指定された `target_reply.post_no` を100%固定して引用返信。新着ツッコミへの返信が親レスに乗っ取られるのを完全防止。 | セクション25 |
> | **ケースB: 進行中スレッド自発投稿** | `target_reply is None` かつ 10レス以上 | **適応的使い分け（`HUTABA_QUOTE_MODE="adaptive"` 既定）:** 通常雑談では最多被返信レスの事前固定をスキップし、LLM が空配列 `[]` を選んだ場合や親なし孤立レス指定時・最新末尾直下（`tail_gap == 0`, `HUTABA_QUOTE_MIN_GAP > 0`、質問/相談・指示語始まり除く）は引用を外して普通レス化。2レス以上前の被返信レスや親レス補正先・相談/質問レスは引用を維持。旧来の強制合流へ戻す場合は `HUTABA_QUOTE_MODE="always_quote"` キルスイッチを使用。 | セクション15, 16, 71 |
> | **ケースC: 初期スレッド自発投稿** | `target_reply is None` かつ 10レス未満 | **単独レス許容:** 誰からも返信されていないレスへの無理な引用は剥奪し、空配列 `[]` の本文のみ単独レス（独立発言）として投稿。 | セクション14 |

- **事前返信先確定ガード (`_execute_img2chan_thread_post`):**
  - 進行中スレッド（10レス以上）で `target_reply` が None の場合、LLM呼び出し前にスレ内の最多被返信レスを特定し、`effective_target_reply` として確定して `_generate_hutaba_reply` に渡す。
  - プロンプト生成および返信パイプラインが最初から最多被返信レスをターゲットとして認識し、文脈に沿った引用返信を成立させる。
- **事後引用剥奪コードの完全撤廃と最多被返信レスへの強制合流 (`_generate_hutaba_reply`):**
  - 進行中スレッド（10レス以上）において「孤立レスのため引用指定を解除」という剥奪処理（空配列化）を完全廃止。
  - LLMが孤立レスを指定した場合や空配列 `quote_post_numbers: []` を返した場合であっても、スレ内最多被返信レス（最も返信が集まっているホットなレス）へ自動で強制合流させ、確実に1件の引用（`quote_post_numbers`）を成立させる。
  - 10レス未満の初期スレッドのみ、引用なし（空配列）の単独投稿を許容。
- **初回注目レス引用時のプロンプト文脈正規化 (`_generate_hutaba_reply`):**
  - 初回巡回（`quoted_own_posts` が空）において、進行中スレッドの最多被返信レスや注目レスを `target_reply`（`effective_target_reply`）として会話に参加する場合、「あなたが前に書いたレス:\n(今回引用された自分のレスは特定できていない)」という虚偽の文脈が生成プロンプトに残るのを防止。
  - プロンプト文脈を「スレッド内で盛り上がっている以下の注目レスに対して、引用（>）をつけて会話に参加します。」および「返信対象の注目レス:\n」へ自動置換・正規化し、虚偽の過去レス文脈を完全排除して自然な会話参入を実現。

### 17. 対象レス周辺文脈（子レス・直前会話・過去ローカルミーム）の抽出 ＆ プロンプト注入 (`_extract_hutaba_target_context_lines`)
- **課題と背景:**
  - 進行中スレッドで過去の最多被返信レスが選定された際、直近10件しかプロンプトに載らないと対象レスが孤立し、前後関係や被返信レス（ツッコミ）が脱落して直近の無関係なレスと合成されたポエム（BAN-169）が発生するリスクを根絶。
- **3層文脈抽出アルゴリズム (`_extract_hutaba_target_context_lines`):**
  1. **対象レスへの返信（直系子レス / 他人のツッコミ）:**
     - 番号引用（`>386`, `>>386`, `>>No.1446302523`）は全引用行で判定しつつ、本文引用（`target_first_line in q`）は1重引用（`>` で始まり `>>` で始まらない行）のみで厳密に判定。2重引用を含む孫レス（例: `>>319...\n>もう2割くらい下がってる\nがっつり下がって欲しいが無理だろな`）が直接の子レスとして誤抽出されるのを防止。
     - ラベルを `[対象レスへの他人のツッコミ(重複・言い換え合体厳禁)]` として明示。
     - `calculate_img_thread_reply_counts` において `find_img_thread_quoted_posts` の `max_targets=1` に限定し、孫引用による世代遡り水増し加算を排除。
  2. **対象レスの直前レス（親文脈）:**
     - 対象レスが直近10件に含まれない場合、その直前の会話レス（`target_idx - 1`）を `[直前の会話]` として抽出し、発言のきっかけ・文脈を維持。
  3. **過去言及レス（ローカルミーム）:**
     - 対象レス内の重要語（`_extract_hutaba_named_terms`）を抽出し、直近10件を除外した過去ログからそうだね獲得または引用付きの関連レスを `[スレッド内関連レス]` として抽出。
- **プロンプト注入契約と後方互換性:**
  - `build_img_thread_followup_post_prompt` に `target_context_lines` を渡す。ハーネス側が未更新の場合も `TypeError` フォールバックにより安全に稼働。
- **`IMG_THREAD_POST_COMMENT_SCHEMA` の思考メモ強化:**
  - `thought` フィールドの description を更新し、Step B・Step C において他人の既存ツッコミや直近レスの回答・数字の語尾変えパクりおよびキメラ合体を厳禁とし、既出ツッコミを「使用禁止の切り口」として除外した別視点・理由の提示を義務付け。

### 18. 修辞的疑問の検索誤爆防止 ＆ Thoughtスキーマ大喜利戦略拡張 ＆ スレ内風刺・反復ミーム抽出
- **修辞的疑問・大喜利フリ除外ガード (`_classify_hutaba_reply_for_research`):**
  - 「〇〇はどう思う？」「〇〇の気持ち」「〇〇はどうすんだろ」等の第三者・著名人への修辞的疑問や大喜利・皮肉のフリを `_HUTABA_RHETORICAL_OPINION_RE` で検出し、解決策Web検索対象から除外（`is_consultation=False`）。
  - 「これどう思う？」「このPC構成どう思う？」「みんなはどう思う？」「としあきはどう思う？」等の通常相談・質問は否定後読みと助詞境界によって的確に維持しつつ、公的機関等の的外れなマジレス検索誤爆を防止。
- **Thoughtスキーマの大喜利・代弁戦略拡張 (`IMG_THREAD_POST_COMMENT_SCHEMA`):**
  - `thought` 定義を【思考ステップ】として体系化：
    1. 意図分類（純粋な相談・質問 / 皮肉・大喜利・修辞的疑問 / 通常の雑談・ツッコミ）
    2. 戦略決定（皮肉・大喜利・第三者への問いかけ時はメタ逃げマジレスを厳禁とし、[方針A] その人物になりきった尊大・無責任な本音代弁、または [方針B] スレ内の流行ミームや定型句での冷たい突き放しを整理）
    3. スタイル（大喜利ボケ投下時はペルソナ語尾よりも切れ味・オチを優先）
- **マクロ話題要約での風刺構図・反復ミーム抽出強化 (`_extract_img2chan_macro_topic_summary`):**
  - 抽象的な一般名詞のみならず、スレッド全域で反復言及される固有名詞・カタカナ語（いじり対象やキャラクター名、エンティティ）および複数レスで出現・引用される短文フレーズ（定型ツッコミ・スレ特有のノリ・ミーム）を汎用的な出現頻度・パターン解析によって抽出。
  - 特定ワードのハードコードを排した汎用ロジックにより、スレ内の風刺構図や流行フレーズをマクロ要約注記としてプロンプトへ注入し、スレッド特有の空気に即したレス生成を実現。

### 19. 先行会話スライス抽出・Thoughtスキーマ改修（クリティカル思考強制）・文脈保護・Hook Echo防御・略称同義語展開と直前無関係レス混入防止
- **課題と背景 (BAN-169, BAN-179):**
  - ふたばスレッド等において、対象レスの直前の先行レス（文脈・議論の実態）が脱落し、相手の美化された意見や単語を文頭で反復（Hook Echo）して「プロレスの面…！あの頃の熱さって〜」と浅いオウム返し＋全肯定ポエムに直行してしまう事故を根絶。
  - さらに、数レス前の話題（例: `NAI` や `LoRA`）を引き継いで別表記・略称（例: `novelai` や `Lola`）で書かれたレスに返信する際、過去のスレ内関連レスが抽出されず、直前に挟まった無関係な単発レスが先行レスとして混入する課題を解決。
- **直前会話スライス抽出の拡張と無関係別話題レスの混入防止 (`_extract_hutaba_target_context_lines`):**
  - 直前1レスのみの抽出から、対象レス直前の先行1〜3レス（`slice_start = max(0, target_idx - 3)`）を会話スライスとして抽出するよう拡張。ラベル `[直前の会話・先行レス]` を付与し、先行する議論の流れ・幻滅・ツッコミの文脈を確実にプロンプトへ注入。
  - **直前先行レスの無条件保持と2件以上前の無関係別話題レス除外:** 直前1件の先行レス（`target_idx - 1`）は直前の直系文脈である可能性が最も高いため、共通重要語がなくても無関係別話題判定から除外して絶対に保持する。対象レスに引用（`>`）がなく固有の重要語を持つ場合、2件以上遡るレス（`target_idx - 2` 以降）に挟まった「別の固有名詞を持ち、かつ対象レスの重要語を含まない」無関係な単発レス（例: AIの話題に挟まった時岡リメイク等）をスキップ・除外。
- **略称・表記揺れ同義語展開とスレッド内関連レス抽出 (`_extract_hutaba_named_terms`, `_extract_hutaba_target_context_lines`):**
  - `_HUTABA_TERM_SYNONYM_GROUPS` / `_HUTABA_TERM_SYNONYM_MAP` により、AIモデル・技術用語等の略称・表記揺れ同義語（`NAI` ⇔ `novelai`, `LoRA` ⇔ `Lola`, `ComfyUI` ⇔ `Comfy`, `SD` ⇔ `StableDiffusion`, `PixAI` ⇔ `ピクスAI` 等）を自動展開して検索キーワードに追加。
  - セクション3（`[スレッド内関連レス]`）において、`target_idx` より前の全レスを新しい順（逆順）に走査し、展開された重要語・同義語にマッチする先行言及レスを（引用やそうだね数に依存せず）確実に最大2件まで抽出して注入。
- **フォールバック時も含めた文脈破棄防止 (`_generate_hutaba_reply`):**
  - ハーネス側が `target_context_lines` を受け付けず `TypeError` が発生した場合でも、`fallback_parts` 内に `【対象レスの周辺文脈（直前の会話・他人のツッコミ）】` として `target_context_lines` をマージし、文脈情報を絶対に破棄しない安全設計を徹底。
- **Thoughtスキーマのクリティカル思考誘導改修 (`IMG_THREAD_POST_COMMENT_SCHEMA`):**
  - `thought` の description を3段階推論（Step A / Step B / Step C）へと改修：
    - **Step A（暗黙の文脈・先行話題の特定）:** 対象レスが反応している直前の話題・先行レス（何についての議論・幻滅・ツッコミか）を特定。
    - **Step B（主張の検証とクリティカルな別視点・カウンターの検討）:** 相手の主張を鵜呑みにせず、「本当にそうか？（美化されていないか？裏の実態・狂人・泥沼はどうだったか？）」と疑い、安易な同調ポエムを避けて「実態のシニカルな補足」「裏の真実の提示」「鋭いツッコミ」のカウンター方針を決定。
    - **Step C（表現のサニタイズ）:** 冒頭での相手単語の反復（「〇〇…！」等）や抽象ポエム（「あの頃の熱さ〜」等）を完全排除し、生々しい空気感や実態に踏み込んだ短い一言を設計。
- **文頭フレーズ反復（Hook Echo）＋抽象ポエム検知・棄却 (`_img2chan_comment_parrot_reason`):**
  - 相手レス内の単語を文頭トークンとして反復（`^{first_token}[…!！]+`）しつつ、具体性のない抽象ポエム表現（「熱さ」「懐かし」「青春」「時代」「あの頃」「確かに」「分かります」等）を含むレスを `hook_echo_abstract_poem` として検知・棄却し、再試行ループへと誘導。

### 20. スラング辞書連携による検索クエリサニタイズ ＆ 用語注意メモ注入 ＆ 周辺レス内在化（メタ実況・キメラ疑問文の禁止）
- **スラング辞書による検索クエリトークンの除外 (`_classify_hutaba_reply_for_research`):**
  - 「すみフラ」「うろフラ」「フラ」（質問・相談の前置き略語）等のネットスラングが、質問・相談レスのトピック名詞抽出において誤ってWeb検索クエリに混入するのを防止するため、`filter_query_terms_by_slang` を適用してトークンから除外。無関係なノイズ検索（フラダンス等）を根本遮断。
- **スレッド用語・スラング注意メモのプロンプト注入 (`_generate_hutaba_reply`):**
  - 対象レス本文からスラング（`lookup_slang_in_text`）を検出し、プロンプトのコンテキスト（`【スレッド用語・スラング注意メモ】`）として注入。LLMが前置きスラング（「すみフラ」等）をキャラ名や作品名と誤認して頓珍漢な返答を生成するのを防止。
- **周辺レス・ツッコミの内在化義務と他人事メタ実況・キメラ疑問文の厳禁 (`_generate_hutaba_reply`, `_img2chan_comment_parrot_reason`):**
  - 周囲のツッコミや判定結果を「〜ってツッコミが来てますけど」と他人事としてメタ実況・報告したり、周囲の単語を適当に繋ぎ合わせたキメラ疑問文（「〜なんですかね？」）を生成することをプロンプト指示およびリトライ指示で厳禁。
  - レス生成時、周囲のツッコミをスレッドの実情・前提知識として内在化し、自分自身のスタンス・結論ファースト（難易度やアプローチ等）でズバッとアドバイスするよう指示。
  - 出力文にメタ実況表現が含まれていた場合、`_img2chan_comment_parrot_reason` で `meta_commentary_report` として即座に棄却・再試行。
- **既存レス（子レス・周辺レス）の語尾変えパクり・キメラ合体検知 (`_img2chan_comment_parrot_reason`: `sibling_reply_plagiarism`):**
  - スレッド内の他人の既存レス（子レスや周辺レス）の本文をペルソナ口調に言い換えただけの単一パクり（共通正規化コア7文字以上、または5文字以上かつ2-gram重複率0.65以上）や、複数の他人のレスからフレーズを拾って繋ぎ合わせたキメラ合体（2件以上の既存レスと共通コア5文字以上または重複率0.55以上）を水際で検知・棄却。
  - **話題語誤検知防止と固有2-gram照合:** `_normalize_for_sibling_plagiarism_check` での文字クラス誤用によるひらがな無差別削除を是正し、一人称・定型語尾・記号の境界付き正規化へ刷新。2-gram重複率計算では対象レス・OPの共通話題語（「モザイク」等のトピック語）の2-gramを除外した固有表現同士で比較し、スレッド全体の話題語を含む正当なリアクションの誤棄却を根絶。8文字未満の極短レス断片は2-gram重複率比較から除外して偶然一致を防止。
  - プロンプト指示（`meta_commentary_guidance`）およびリトライ指示（`_build_img2chan_followup_retry_prompt`）において、他人が既に書いたツッコミや回答を「使用禁止の切り口」として除外し、まだ他人が言っていない独自の別視点・理由・リアクションを提示することを徹底。
  - **兄弟レス盗用棄却時の観測メタデータ記録 (`ParrotReason`):** 兄弟レス盗用判定時に、過剰検出か正当棄却かを事後検証できるよう、一致した兄弟レス番号リスト（`matched_sibling_post_nos`）および最長共通部分文字列の長さ（`longest_common_subsequence_len`）を保持する `ParrotReason(str)` を返却。棄却ログを `[hutaba] オウム返し候補のため棄却: model=%s url=%s reason=%s matched=%s lcs_len=%s comment=%r` へ拡張し、単一レス一致・キメラ合体の一致情報を詳細に記録。既存の文字列比較や真偽値判定との後方互換性を100%維持。
  - **定着用語境界文（言い換え禁止の拡大解釈抑止）:** スキーマ（`IMG_THREAD_POST_COMMENT_SCHEMA` Step B）、常設プロンプト（`meta_commentary_guidance`）、リトライ指示（`_build_img2chan_followup_retry_prompt`）に「ただし、スレの定着用語（例: クリーンインストール）をそのままの形で使うことは禁止ではない。禁止なのは、他人のツッコミの内容・結論・数字を語尾だけ変えて繰り返すことと、複数のツッコミを繋ぎ合わせることである。」の境界文を明記。既出ツッコミの言い換え禁止を用語そのものの使用禁止と誤解して生じる用語崩れ（「クリーンイン」等）を防止。
- **非アンカー引用行（>本文）の先行サニタイズ除去 (`_sanitize_hutaba_reply_text`):**
  - LLMがcommentフィールド内に `>対象レス本文` のような非アンカー本文引用行を出力した場合、`extract_first_user_facing_reply` が先頭の `>` だけを剥がして本文に混入させるのを防ぐため、通常の本文行が存在する場合は非アンカー引用行を先行除去。アンカー引用（`>>数字`）は先頭に確実に保持。
- **自発巡回初回投稿失敗時のゾンビ監視セッション防止 (`_run_img2chan_thread_post_after_delay`):**
  - 自発巡回において初回レス投稿が失敗または見送られた場合（`not posted`）、監視セッション（`_monitor_img2chan_thread_session`）を開始せずに即座にタスクを終了し、未投稿スレッドが無駄に監視され続けるリソース浪費を遮断。投稿失敗時も警告ログを確実に記録。
- **自発スレッド選定での短文高レス定時スレ除外 ＆ 直近被返信レス優先ターゲット固定 (`_select_proactive_thread_candidate`, `_execute_img2chan_thread_post`):**
  - カタログ選定時、タイトル・OPが8文字以下かつレス数200件以上の定時・実況スレッド（「むっ！」等）を通常候補から除外し、文脈が掴める日常雑談スレを優先。
  - 進行中スレの事前返信先選定において、直近20件以内の被返信レスを優先し、30レス以上前の古い1回被引用レスへの誤固定を防止（全体フォールバックは被引用数2件以上の盛り上がりレスに限定）。
- **検索ストップワード拡充とクエリ部分語重複排除 (`_HUTABA_TOPIC_STOPWORDS`, `_resolve_hutaba_thread_topic_context`):**
  - 一般語・作品一般概念（「キャラ」「アニメ」「原作」「性的」「エロ」「モザイク」「ファン」等）をストップワードに追加し、Web検索クエリ構築時に採用済み長語の部分文字列（例:「ファンタジア」に対する「ファン」）を重複排除。

### 21. スレ画（OP画像）のURL抽出・Qwen3-VL-8Bキャプション抽出およびVRAM即時解放規約・LRUキャッシュ機構 (項目170, 180準拠)
- **課題と背景:**
  - ふたば（`img.2chan.net`）は画像掲示板であり、スレ画（OP画像）がスレッド全体の前提・文脈となる。従来は本文のみを取得していたため、「（本文なし）」スレッドやコラ画像スレでAIが文脈を理解できず、的外れな要約やレス投稿を行う課題が存在した。
  - さらに、同一スレッドに対する初回取得時・書き込み反映確認時・監視ループ初回ポーリング時の短時間の間に、同一スレ画に対してVisionモデル（`media-model-01` / `qwen3-vl:8b`）の推論が3回連続で実行される重複処理課題を解決。
- **スレ画URL抽出 (`parse_img_thread_html`):**
  - OP画像リンク（`<a href="/b/src/....jpg"><img src="/b/thumb/....jpg"></a>`）からフル解像度URL（`op_image_url`）およびサムネイルURL（`op_thumb_url`）を高精度に正規表現抽出。
- **Visionモデルによるキャプション化とVRAM即時解放 (`caption_hutaba_thread_image`, 項目170, 180準拠):**
  - サムネイル画像をダウンロード（上限5MB）し、`Qwen3-VL-8B`（`OLLAMA_VISION_MODEL`）を用いて画像内の被写体・情景・文字起こしテキスト（客観的キャプション）を非同期生成。
  - **タイムアウト拡張とKVキャッシュ最適化:**
    - Cold Startによるモデルロード時間および画像推論時間に耐えるため、フォールバックタイムアウトを従来の15秒から `60.0` 秒（`OLLAMA_VISION_DESCRIBE_TIMEOUT_SEC`、既定 `60.0` 秒）へと拡張。
    - Vision推論のKVキャッシュ最適化として、`call_ollama` に `num_ctx=num_ctx`（`OLLAMA_VISION_NUM_CTX`、既定 `4096`）を明示的に渡し、過大なコンテキスト確保によるVRAM圧迫やコンテキスト不足による推論失敗を防止。
  - 推論完了後（成功・失敗・例外問わず `finally:` 内）で必ず `release_ollama_model(target_model, timeout_sec=5.0)` を呼び出し、VRAMを0MBに即時解放（項目170, 180）。
- **画像URL単位のキャプションLRUキャッシュ ＆ 重複推論抑止 (`caption_hutaba_thread_image`, `fetch_img_thread`):**
  - `_THREAD_IMAGE_CAPTION_CACHE`（最大128件）により、同一画像URLに対するダウンロードおよびVision推論を透過的にスキップ（LRU順序維持）。
  - `fetch_img_thread(url, max_replies=30, timeout_sec=15.0, cached_caption=None)` にオプショナル引数 `cached_caption` を導入。指定時はVision推論を一切走らせずキャプションを即時設定＆キャッシュ同期。
  - スレッド監視ループ（`_monitor_img2chan_thread_session`）、投稿前フェッチ、および投稿後反映確認（`_execute_img2chan_thread_post`）において、`thread_state` 内の `op_image_caption` を再利用し、重複推論を完全に遮断。
- **要約・レス生成へのコンテキスト連携 (`thread_reader.py`, `img2chan_posting.py`):**
  - スレッド直接返信生成（`build_img_thread_direct_reply`）およびスレッド要約（`format_img_thread_summary`）において、OPテキストに `(スレ画: {op_caption})` を付与。
  - レス文生成（`_execute_img2chan_thread_post` / `_generate_hutaba_reply`）において、OP投稿のテキストへ `[スレ画内容: {op_caption}]` を注入し、画像内容を踏まえた高精度なレス・ツッコミを生成。

### 22. スレ画・画像特定レスに対する自律画像検索 (search_image) 連携 (項目181準拠)
- **課題と背景:**
  - 「これ誰？」「このキャラ誰？」「何のキャラ？」「元ネタ何？」といった画像特定質問レスが投稿された際、指示語中心で名詞トークンが抽出できず事前Web調査がスキップされ、スレ画のキャラクター・人物を特定できずに的外れな返答をしてしまう課題を解消。
- **画像特定質問の検知 (`_HUTABA_IMAGE_QUESTION_RE`, `_classify_hutaba_reply_for_research`):**
  - `_HUTABA_IMAGE_QUESTION_RE` および特定要求語判定により、「これ誰？」「何のキャラ？」「元ネタ何？」「画像検索」等の画像特定質問を `category="image_question"`, `is_image_question=True` として高精度に分類。
  - 「この子って通るんですか？」等の通常の疑問文を誤検知しないよう特定要求語（「誰」「何これ」「何のキャラ」「元ネタ」等）を検証。
- **スレ画特定画像検索の実行 (`_resolve_hutaba_thread_topic_context`):**
  - 対象レスが `is_image_question` またはOPが画像質問であり、かつスレ画URL（`op_image_url` または `op_thumb_url`）が存在する場合、`harness.agent.tool_registry.adapters.image_search.ImageSearchToolAdapter.search_image_unified` を非同期呼び出し（タイムアウト12.0秒）。
  - 未配備・インポート失敗時はスレ画キャプション・スレタイを用いたWeb検索ディスパッチへ多重防御フォールバック。
  - 検索結果を `スレ画特定調査メモ`（客観的情報、検索メタ報告禁止注記付き）としてプロンプトに注入。
- **スレッド要約・直接返信への特定結果反映 (`thread_reader.py`):**
  - `build_img_thread_direct_reply` において、`thread` 内に `op_image_search_summary` が存在する場合、スレ画キャプションに `(特定: {op_image_search_summary})` を付与して要約精度を強化。

### 23. may.2chan.net サポート ＆ 画像投稿（HTTPマルチパート upfile） (項目184準拠)
- **may.2chan.net の完全サポート:**
  - `_HUTABA_THREAD_URL_PATTERN`（`img` / `may`）により、`may.2chan.net/b/res/*.htm` を自動抽出・正規化（`normalize_img_thread_url`）。
  - `_get_hutaba_cache_token_url(server)` により、各サーバーに応じたキャッシュトークン（`https://may.2chan.net/bin/cachemt7.php`）を安全に取得。
  - レス投稿時の `Origin` ヘッダー（`https://may.2chan.net`）および Referer をサーバーに合わせて動的生成。
- **画像投稿サポート（`submit_img_thread_reply`）:**
  - 引数 `image_path: str | Path | None = None`、`image_bytes: bytes | None = None`、`image_filename: str | None = None` をサポート。
  - 画像指定時は Chrome MCP がファイル選択非対応のため、即座に直接 HTTP 投稿（`_submit_img_thread_reply_via_http`）へ安全にフォールバック。
  - `aiohttp.FormData` のマルチパート形式（Shift_JIS対応）を用いて `upfile` フィールドに画像バイナリを添付して送信。

### 24. ユーザー指定スレッド重点巡回（Focus Patrol） ＆ 複数URL先頭限定 ＆ 自発巡回プリエンプション (項目184準拠)
- **複数URL時の先頭限定採用:**
  - Discord メッセージ内に複数のスレッドURLが含まれている場合、先頭の1件のみを確実に監視対象として採用し、残りはログ出力の上で安全にスキップ。
- **自発巡回スレッドの中断と最優先切り替え（Preemption）:**
  - ユーザー指定スレッドを検知した際、既存のアクティブタスクが自発巡回（`user_requested=False`）である場合は即座にタスクをキャンセル（`tasks[active_url].cancel()`）し、ユーザー指定スレッドへ即時切り替えて実行。
- **重点巡回モード（Focus Patrol）によるポーリング・相槌短縮:**
  - `thread_state["user_requested"] = True`, `thread_state["focus_mode"] = True` を設定。
  - 初回投稿遅延を短縮（`IMG2CHAN_USER_REQUESTED_POST_DELAY_SEC`、既定 `5.0` 秒）。
  - 監視ポーリング間隔を短縮（`IMG2CHAN_USER_REQUESTED_POLL_SEC`、既定 `15.0` 秒）。
  - 自発的相槌クールダウンを短縮（`IMG2CHAN_USER_REQUESTED_AUTONOMOUS_FOLLOWUP_COOLDOWN_SEC`、既定 `120.0` 秒）。
  - ユーザー指定スレッド稼働中は自発選定ループ（`_img2chan_proactive_post_loop`）を待機させ、ユーザー指定スレッドの対話を最優先。

### 25. あぷ小動画レス除外 ＆ 静止画自動キャプション認識 ＆ target_reply引用先不変性ガード (項目179, 184準拠)
- **課題と背景:**
  - あぷ小の動画ファイル（`fu\d+\.mp4`, `webm` 等）を含むレスに対し、中身が見えていないにもかかわらず周囲のテキストから知ったかぶりをしたハルシネーション返信をしてしまい、「AI糸。雑なコピペレスは止めな」と見破られる課題が発生。
  - さらに、上記ツッコミを入れた新着レス（被返信数0件）に対してBotが返信した際、孤立防止ロジックが無差別に発動して親レス（Bot自身の前レス）へ勝手に補正され、返信先がすり替わって二重引用されてしまうバグ（BAN-169）を根絶。
- **動画メディア（mp4, webm等）を含むレスの反応スキップガード (`_has_hutaba_unsupported_media`):**
  - `_HUTABA_VIDEO_MEDIA_RE` により、レス本文中の動画ファイル（`fu\d+\.(mp4|webm|avi|mov|mkv|flv)` や直接URL）を検知。
  - 自発相槌選定（`_select_img2chan_chitchat_target`）、自発追撃スケジュール（`_maybe_schedule_img2chan_autonomous_chitchat`）、事前返信先確定ガード（`_execute_img2chan_thread_post`）、および引用返信候補抽出（`_discover_img2chan_quote_reply_candidates`）の全経路で動画レスを候補から確実に除外。
- **あぷ小・あぷ静止画像の自動キャプション化とプロンプト注入 (`_extract_hutaba_attached_image_urls`, `_generate_hutaba_reply`):**
  - 対象レス本文からあぷ小（`fu\d+\.(jpg|png|webp)`）およびあぷ（`f\d+\.(jpg|png|webp)`）の画像URLを正規表現抽出。
  - `caption_hutaba_thread_image` を非同期呼び出し（最大2枚まで）して画像内容を認識し、プロンプトのコンテキスト（`【対象レスの添付画像（あぷ小）の解釈メモ】`）として注入。画像内容を踏まえた自然な返信を生成。
- **`target_reply` 指定時の引用先不変性ガード（新着レスの親補正防止）:**
  - `_generate_hutaba_reply` 内で、`target_reply is not None` の個別返信時は被返信数バリデーション（親レス探索・補正、最多被返信合流）を一切実行せず、`target_reply` のレス番号を100%固定。新着ツッコミレスが親レスにすり替わる事故を根本遮断。
- **相手の発言本文（非引用行）優先引用による二重引用防止 (`compose_img_thread_reply_comment`):**
  - 対象レスに前レス引用（`>...`）が含まれている場合、`_extract_img_post_body_lines` により相手自身の発言行（非引用行）を優先して引用し、前レスまで巻き込んだ不要な多重引用（`>>...`）を防止。

### 26. ふたばレス生成における思考先行・検索クエリ改善・直前文脈保護 (BAN-169, BAN-171準拠)
- **課題と背景:**
  - ふたばスレッドへの返信生成時、Web検索が「デカパイ 面白 無理 所他 故郷」という無関係なR18ノイズを取得し、ターゲットレスの直前文脈が過剰判定で破棄され、さらに JSON Schema の `thought` が空文字 `""` でスキップされてトートロジー返信が出力される課題を根本解決。
- **`IMG_THREAD_POST_COMMENT_SCHEMA` への `minLength` 制約追加:**
  - `"thought"` プロパティに `"minLength": 10`、`"comment"` プロパティに `"minLength": 1` を追加し、思考メモを空文字 `""` でバイパスして即座に本文を出力する推論のショートカットをスキーマレベルで遮断。3段階思考（文脈特定・主張検証カウンター・表現サニタイズ）を強制。
- **`think` オプションの設定尊重 (`_generate_hutaba_reply`):**
  - `monitor/img2chan_posting.py` 内の `think=False` ハードコードを解消し、`cfg_bool("IMG2CHAN_POST_THINK", cfg_bool("OLLAMA_MAIN_MODEL_THINK", False))` により環境変数・設定値を反映。
- **検索ノイズ防止用ストップワード拡充 (`_HUTABA_TOPIC_STOPWORDS`):**
  - 一般語（無理、面白、面白い、所他、刺客、警戒、結局、今更、困る 等）およびR18ノイズ語（デカパイ、巨乳、美乳、爆乳、おっぱい 等）を `_HUTABA_TOPIC_STOPWORDS` に追加し、頻出語抽出や事前Web調査クエリへの混入を遮断。
- **スレッド主題・作品ドメイン優先の検索クエリ生成 (`_resolve_hutaba_thread_topic_context`):**
  - 単なるスレ全体頻出語の寄せ集めを廃止し、スレッドのマクロ主題（`macro_topic_summary`）、OPテキスト/タイトル、スレ画キャプションから抽出した「作品・主題ドメイン語」を最優先でクエリ先頭（最大2語）に配置。
  - 次に対象レスの固有語、最後にスレ全体頻出語（最大4語まで）で補完する優先順位付きクエリ生成により、スレ主題から乖離した的外れな検索ノイズを防止。
- **直前会話スライスの直前1件無条件保持 (`_extract_hutaba_target_context_lines`):**
  - `target_idx - 1`（直前の1レス）は、共通語がなくても直前の直系文脈として無関係別話題判定から除外して絶対に保持。2件以上遡る場合のみ話題乖離判定を適用。

### 27. スレッド監視における苛立ち・否定検知と自律返信クールダウン連携 (BAN-139準拠)
- **課題と背景:**
  - ふたば（img/may）フロントにおいて、としあきから「違う」「そうじゃない」「いい加減にしろ」と否定やツッコミを受けている状況にもかかわらず、Botが空気の読めない自律レスを連投してスレを荒らしてしまう課題（BAN-139）を防止。
- **否定・苛立ちレス判定 (`_looks_like_hutaba_anger_or_denial`):**
  - `_HUTABA_ANGER_OR_DENIAL_PATTERNS` により、否定表現（ちがう、違う、そうじゃない、言ってない、言っとらん）、苛立ち・怒り表現（いい加減にしろ、ふざけんな、黙れ、うぜえ、ウザい、消えろ）、呆れツッコミ（なんなん、何言ってんだ、会話にならん、会話になってない）、および感嘆符連続（`[！!]{3,}`）を検知。
- **追従返信タスクでの見送り判定 (`_run_img2chan_followup_reply_task`):**
  - 直近5件のレス（`target_replies` または `thread_state["target_replies"]`）を検査し、苛立ち・否定表現が2件以上（`denial_hits >= 2`）検知された場合、返信タスクを直ちに中断・スキップ（`[HUTABA_FRUSTRATION]` ログ記録）。
  - 同一スレッドセッションにおける返信を1サイクル見送り、自律返信クールダウンとして連携。

### 28. スレッド外固有名詞・架空人名遮断と文除去フォールバック (BAN-168, BAN-171準拠)
- **課題と背景:**
  - 虹裏スレッドにおいて、スレッド内に存在しない架空の人物名や助っ人外国人名（例: 「アダム・リゲイの二番煎じ」等）をLLMが勝手に捏造して語ってしまい、不自然な知ったかぶり・ハルシネーションが発生する課題を根本解決。
- **スレッド全体語彙集合（thread_terms）の構築:**
  - スレッド内の全レス（OP、取得レス、全件保持レス `all_replies`）およびスレッドタイトルから `_extract_hutaba_named_terms` を用いて共有語彙集合を事前抽出。
  - ペルソナ表示名（`BOT_NAME`、`コイト` 等）や自称一人称（私、あたし、僕、俺、自分、うち）、板スラング辞書の見出し語を登録し、誤検知を遮断。
- **スレッド外固有名詞・人名検査 (`find_ungrounded_person_names`):**
  - オウム返しチェック直後、採用直前に決定論的な文字列処理で検査（追加LLM呼び出しなし）。
  - パターンA（フルネーム・中黒名）: `_PERSON_FULLNAME_RE`（`[ァ-ヶー]{2,}・[ァ-ヶー]{2,}`）にマッチし、スレッド語彙や構成パーツ（`parts`）に含まれない中黒連結名を検出。
  - パターンB（人物文脈共起カタカナ語）: `_PERSON_CONTEXT_PATTERN`（の二番煎じ、みたいな、級の、選手、投手、打者、監督、コーチ）と同一文内で共起するスレッド語彙外のカタカナ語を検出。日常・ネット俗語や野球一般用語（`_COMMON_KATAKANA_NON_PERSON_WORDS`）を除外リストで保護。
- **再試行バリアント（`anti_name_hallucination`）と文除去フォールバック (`strip_ungrounded_person_sentences`):**
  - 違反名検出時、初回生成であれば該当名を名指しした再生成指示（`anti_name_hallucination` バリアント）を追加して再試行。
  - すべての候補が棄却された場合でも、`HUTABA_NAME_GROUNDING_STRIP_FALLBACK`（既定 `True`）により捏造名を含む文のみを除去し、残りの正常な文を抽出して安全に投稿文として採用。
- **プロンプト常設指示の強化:**
  - 全バリアント共通のガイダンス（`meta_commentary_guidance`）に【スレッド外の固有名詞・人名の捏造厳禁】を常設追加。スレッドにない名前の捏造・引用を禁止し、内容・描写のみでの反応を強制。

### 29. スレ画特定調査（search_image 連携）の候補取り込み強化とタイムアウト整合
- **課題と背景:**
  - 住民からの「これ誰？」「元ネタ何？」という画像特定質問に対し、従来の画像検索ではタイムアウト（12秒）したり、無関係なファイル名検索の結果が混ざる課題が存在した。
  - ハーネス側の SauceNAO / trace.moe 連携による構造化データ（`candidates`）の提供に合わせ、高精度な特定情報を取り込んでスレ画特定調査メモを劇的に強化。
- **構造化候補データ（`candidates`）の解釈と優先選択ロジック:**
  - `ImageSearchToolAdapter.search_image_unified` の戻り値から `candidates`（`title`, `creator`, `similarity`, `verdict` 等）を解析。
  - ①ビジョン判定 `verdict == "match"` または類似度85%以上（`similarity >= 85.0`）の強い一致候補を最優先で探索。
  - ②該当がなければ先頭候補を参照し、作品・キャラ名『{title}』、作者情報（`（作者: {creator}）`）、一致度（`[一致度: {sim:.0f}%]`）を構造化して `スレ画特定調査メモ` に反映。
- **後方互換性とフォールバック:**
  - `candidates` が存在しない旧ハーネス応答（`text` のみ）やモックでもフォールバックして動作を継続。特定不能時（`success: False` または「特定できませんでした」）は不正確なテキストの誤注入を遮断。
- **タイムアウト設定の最適化:**
  - 並行取得時間を考慮し、`IMAGE_SEARCH_API_TIMEOUT_SEC`（既定 `15.0` 秒）によりタイムアウトを最適化。

### 30. ふたば投稿前「前提グラウンディング・用語崩れ・安心断定」3段チェックおよび文除去フォールバック（507型事故対策） (BAN-13, BAN-18, BAN-105, BAN-159準拠)
- **課題と背景:**
  - 2026-11-11のNIKKEマルウェア騒動スレにおいて、相手が言っていない経歴前提（「4年やってる」）の勝手な借用、スレ頻出語（「クリーンインストール」）の途密切断崩れ（「クリーンイン」）、および安全性未確定話題への無条件の「安心ですよ…！」断定が重なったNo.507事故投稿が発生した。
  - これを防止するため、固有名詞グラウンディング直後に決定論的な3段検査（追加LLM呼び出しなし）を導入。
- **3段チェック機構:**
  1. **前提借用チェック (`find_borrowed_premise`):**
     - 引用元レスに含まれていない相手の経歴・期間前提（「(\d+)年やってる」「長年」「ずっとやってる」等）を検出。スレ全体の他レスに書かれていても引用元レスになければ違反とする。
  2. **用語崩れチェック (`find_collapsed_terms`):**
     - スレッド全域の全レスからカタカナ複合語頻度表（`frequent_terms`、5回以上出現）を構築。定型用語の真の接頭辞でありながらスレ内出現ゼロの崩壊語（「クリーンイン（→ クリーンインストール）」等）を検出。
  3. **安心断定チェック (`find_unconditional_reassurance`):**
     - 安全性の問いかけ（「大丈夫？」「安全？」等）に対し、条件付け表現（「〜なら」「〜を確認して」「〜の場合は」等）を伴わない無条件の安心断定（「安心ですよ」「大丈夫ですよ」等）を検出。
- **再試行バリアントと文除去フォールバック (`strip_premise_grounding_sentences`):**
  - 初回違反時はそれぞれの違反内容に応じた再生成プロンプト（`anti_borrowed_premise`, `anti_collapsed_terms`, `anti_unconditional_reassurance`）を動的追加して再試行。
  - すべて棄却された場合でも、`HUTABA_PREMISE_GROUNDING_STRIP_FALLBACK`（既定 `True`）により違反文のみを除去し、健全な文が残れば安全に投稿文として採用。
- **サルベージオプトイン:**
  - `_call_img2chan_ollama_json` 呼び出しに `salvage_comment_on_truncation=True` を渡し、JSON思考欄（thought）切断時でも良質な初稿コメントを破棄せず救出。
- **プロンプト常設指示の強化:**
  - `meta_commentary_guidance` に【前提借用・用語崩れ・安心断定の厳禁】を常設追加。

### 31. ふたば投稿前「ペルソナ口調喪失グラウンディング」チェック（v2・匿名掲示板常体化・一人称崩れ防止）
- **課題と背景:**
  - 大相撲スレや映画感想スレ等において、直近レスの文体に引きずられてペルソナ語尾や一人称が抜け落ち、掲示板常体（「〜だからな…」「〜だろな…」「〜バレバレやん…」等）・である調・体言止め羅列・一人称すり替わり（「私」「俺」等）・混在型へ崩れる現象を防止。
  - プロンプトの思考メモで語尾が計画されていても、出力時に掲示板常体へ同調して口調が崩れるのを決定論的文字列処理で水際棄却する。
- **判定ロジック (`find_persona_tone_loss` v2):**
  - 引用行除去・`HUTABA_PERSONA_TONE_EXEMPT_MAX_CHARS`（既定 20文字）以下免除を維持した上で、以下の条件を適用：
    - **条件A'（一人称すり替わり）:** `BOT_FIRST_PERSON`（`first_person`）が指定されており、鉤括弧（`「」`/`『』`）を除いた本文に `first_person` が無く禁止一人称（`私`/`俺`/`僕`/`自分`/`あたし`/`わたし`）が含まれる場合は、マーカー有無や条件Bを待たずに即時違反。
    - **条件A（ペルソナマーカー有無）:** ペルソナマーカー（`PERSONA_TONE_MARKERS` 設定値、未指定または空時は既定の `_PERSONA_TONE_MARKERS`: `んですよ`, `ですよ`, `ますよ`, `ですね`, `ますね`, `んです`, `ちゃい`, `ちゃう`, `ぴゃっ` 等の9語）および `first_person` のいずれかが本文中に存在するかを確認。
    - **条件B4（混在型）:** マーカーが存在する場合でも、強い常体文末（`_STRONG_PLAIN_ENDING_RE`: `だからな`/`だろな`/`やん`/`じゃね`/`だぜ`）が2つ以上混在していれば違反。
    - **条件B1（掲示板・方言・素常体文末）:** マーカー皆無時に `_PLAIN_TONE_ENDING_RE`（従来の `だからな`, `だろな`, `だよな`, `だなぁ`, `だなあ`, `だな`, `じゃね`, `だぜ` に加え `だろ`, `だよ`, `やん`, `やろ`, `やで`, `じゃん`, `っしょ`, `だべ`, `せやな`, `せや`, `わけない`, `わけだ`）が文末に1つ以上存在すれば違反。
    - **条件B2（である調）:** マーカー皆無時に `_DEARU_TONE_ENDING_RE`（`である`, `であった`, `に過ぎない`, `と言える`, `ということだ`）が文末に1つ以上存在すれば違反。
    - **条件B3（説明口調・全常体・断片羅列）:** マーカー皆無かつ本文に `…` と `！`/`!` が1つも無い場合、3文以上がすべて無個性な説明文末（`です`/`ます`/`でした`/`ました`/`ません`/`ませんでした`/`だ`＋`。`）であるか、2文以上すべてが丁寧形・ペルソナ形文末で終わっていなければ違反。
  - **実効マーカー正規化と引数インターフェース (`_resolve_persona_tone_markers` / `markers`):**
    - `find_persona_tone_loss` は `markers: Iterable[str] | None = None` 引数を受け取り、呼び出し側から config 設定値（`PERSONA_TONE_MARKERS`）を正規化（文字列のカンマ分割またはコレクション要素抽出）して渡すことで柔軟に語尾マーカーを動的連動。`markers` が `None` または空の場合は既定の9語へ安全にフォールバック。
- **再試行と棄却:**
  - 違反検知時は `persona_tone` バリアントを追加し、ペルソナ語尾を用いた再出力を要求。
  - 口調喪失は文除去で救済できないため部分削除フォールバックは行わず、健全な候補が得られない場合は安全に棄却。

### 32. スレ画特定におけるビジョン検証（Vision Verify）配線と best_match 選択防御
- **課題と背景:**
  - ふたばのスレ画特定（`_resolve_hutaba_thread_topic_context`）において、画像検索アダプタ `search_image_unified` の呼び出し時に `vision_describe` / `vision_verify` を渡しておらず、ビジョン検証が常時オフで類似度のみの仮判定で特定が進む課題を解決。
  - 成功時の `best_match` 選択でタイトル空の候補が誤って採用されるリスクを防止。
- **動的インポートと二重フォールバック:**
  - `front.discord.common.message_media` から `describe_image_for_identification` と `verify_image_candidates` を動的インポート。取得失敗時はログ（`WARN`）を出力し従来動作（引数なし）へ安全にフォールバック。
  - 取得できた場合は `search_image_unified(op_img_url, query=..., vision_describe=..., vision_verify=...)` として呼び出し、`TypeError` 発生時は即座に引数なし呼び出しへ再試行フォールバック（Discord側コマンドと同等の二重防御）。
- **タイトルあり候補の優先選択（best_match 防御）:**
  - `verdict == "match"` または類似度85以上の高スコア候補であっても、`cand.get("title")` が空文字のものは最優先ループで採用せずスキップし、タイトルが明記された候補を優先選択。
  - タイトル空の match 候補しかない場合は先頭候補参照に落ち、タイトルが無ければ特定情報なし（テキストフォールバック）として安全に処理。

### 33. 周辺レスの添付画像（文脈画像）の最新1件キャプション注入 ＆ スレ内キャッシュ（`res_image_captions`）
- **目的:** 対象レス自体は画像を持たず直前の画像つきレスへの感想を述べている場合等において、画像内容を文脈から補完して対象誤読を防止する。
- **制御とコスト制約（`_generate_hutaba_reply`）:**
  - 有効フラグ `IMG2CHAN_CONTEXT_IMAGE_CAPTION_ENABLED`（既定 `True`）が無効（`False`）の場合は周辺レス画像の解決を完全スキップ。
  - 対象レス側の添付画像キャプション（`attached_image_notes`）が1件以上生成された場合も、VRAM モデル載せ替えを抑止するため周辺レス側をスキップ。
  - 今回のプロンプトに含まれる周辺文脈・直近レス（`target_reply` と OP を除外）を新しい順に走査し、最初に `_extract_hutaba_attached_image_urls` でURLを抽出できたレス1件・先頭画像1枚のみを対象とする（1回の生成で追加ビジョン呼び出しは最大1回）。
- **キャッシュとプロンプト注入:**
  - `thread_state["res_image_captions"]` に `post_no -> caption` でキャッシュし、同一スレッド内の再生成ではキャッシュを再利用（`_img2chan_thread_state` で `{}` 初期化）。
  - 取得成功時は `【周辺レスの添付画像（あぷ小）の解釈メモ】` として `- No.{post_no} の添付画像 ({ファイル名}): {キャプション}` を `channel_summary` へ注入し、失敗時は握りつぶして通常生成を続行する。

### 34. 切断サルベージ本文の自発投稿見送り ＆ 固有語出所によるキメラ検出
- **切断サルベージ本文の自発投稿見送り（`_generate_hutaba_reply`）:**
  - `_call_img2chan_ollama_json` が切断サルベージ本文（`_salvaged: True`）を返した場合、自発投稿・自発相槌（`target_reply is None`）ではキルスイッチ `IMG2CHAN_POST_SALVAGED_SKIP_ENABLED`（既定 `True`）に基づき生成を棄却（`continue`）し、他の有効候補がなければ投稿自体を見送る。
  - 明示的な返信タスク（`target_reply is not None`）では従来通りサルベージ本文を使用するが、`log.warning` で `_salvaged` 採用を記録する。
- **固有語出所によるキメラ検出（セクション8: `find_chimera_sentences`）:**
  - 兄弟レス盗用チェック（セクション7）の文字単位最長共通部分文字列では、語を置換した言い換え（「ガブリエルの尻押してくれるのもイイ」→「ガブの尻押す系は本当にイイですね」等）を捕捉できないため、セクション8として `find_chimera_sentences` を追加。
  - 引用返信時（`plain_post=False` または `target_text` あり）は、対象レス・OPに含まれない固有語（2文字以上のカタカナ連続・漢字連続、汎用語・ストップワード除外）を単一の兄弟レス（引用行 `>...` 除去後の本文）から2語以上借りて構成された文を `ParrotReason("sibling_entity_chimera", ...)` として棄却し、既存の `anti_parrot` リトライ経路へ乗せる。対象レスまたはOPの固有語を1語でも含む文は「対象に錨打ちされている」として対象外とする。
  - 引用なし普通レス時（`plain_post=True` かつ `target_text` が空、`policy_mixin.py` で `target_reply is None` の場合に適用）は、スレッド直近レス1件の話題語への自然な反応を誤棄却せず、**異なる2件以上の兄弟レスから互いに重複しない固有語群（各2語以上）を寄せ集めた複数レス合成キメラ**のみを `sibling_entity_chimera`（該当全レス番号を `matched_sibling_post_nos` へ格納）として棄却する（単一レスの丸パクリはセクション7A `sibling_reply_plagiarism` が引き続き遮断する）。

### 35. そうだね学習の保存ログと断片テンプレート保存ガード
- **保存成功ログ（`_analyze_and_store_img2chan_soudane_insight`）:**
  - `add_memory` 成功直後に `[hutaba] そうだね分析結果を保存`（`url` / `post_no` / `type` / `score` / `pattern` / `future`）、`add_reflection` 成功直後に `[hutaba] そうだね内省を保存`（`url` / `post_no` / `score` / `belief`）を必ず `INFO` ログ出力し、無音保存を禁止する。
  - 意味の反転・誤読等の内容妥当性は決定的検査の対象外とし、この保存ログから発見して削除する運用で担保する。
- **断片・テンプレート保存ガード（`_img2chan_learning_text_is_fragment` / `_img2chan_learning_output_is_usable`）:**
  - 「`〜`」「`～`」が2回以上含まれる一般化テンプレート文、括弧（`「」` / `『』` / `（）` / `()`）が不均衡な文、文頭が閉じ括弧・読点・記号等の断片から始まる文は学習メモリとして保存しない（`avoid_hint` は空可の既存仕様を維持し対象外）。

### 36. 文脈画像キャプションのコンテキスト超過エスカレーション
- **コンテキスト超過時のみ `num_ctx` を段階的エスカレーション（`caption_hutaba_thread_image` / `_caption_num_ctx_candidates`）:**
  - `caption_hutaba_thread_image` は、既定 `num_ctx`（`OLLAMA_VISION_NUM_CTX`、既定4096）で `OllamaContextSizeExceededError` になった場合に限り、`8192 → 16384` の順に `num_ctx` を引き上げて再試行する（初回候補は `retries=1`、エスカレーション再試行時は `retries=0` として同一 HTTP 400 の二重送信を回避し、`[hutaba] Vision captioning retry with larger num_ctx` を `INFO` 出力）。
  - 超過以外の例外や通常成功時には `num_ctx` を引き上げず、従来通り1回で終了する。
- **フォールバック・VRAM 解放・キャッシュ規律の維持:**
  - エスカレーション後も全候補で失敗した場合は空文字 `""` を返し、キャプション無しで続行する（従来のフォールバック維持）。
  - `release_ollama_model` による VRAM 即時解放はループ全体を包む `finally:` で試行回数にかかわらず1回だけ行い、成功したキャプションのみを LRU キャッシュへ保存する。

### 37. そうだね学習の再分析抑止
- **保存済みレスの再分析禁止（`soudane_outcome_by_post_no`）:**
  - `_analyze_and_store_img2chan_soudane_insight` は保存成否に応じて `"stored"` / `"rejected"` / `"failed"` を返し、`_maybe_learn_from_img2chan_thread_feedback` は `thread_state["soudane_outcome_by_post_no"]` に結果を記録する。
  - 保存済み（`outcome == "stored"`）のレスは同一スレッド状態の中でそうだね数がどれだけ伸びても再分析しない（`DEBUG` ログ `[hutaba] そうだね分析スキップ（保存済み）` を出力）。同一レスから複数の型が保存されることと、保存後の判定反転を防ぐためである。
- **累計分析回数の上限（`soudane_analysis_count_by_post_no` / `_IMG2CHAN_SOUDANE_MAX_ANALYSES_PER_POST = 2`）:**
  - 1レスあたりの分析は累計2回までとし、棄却（`"rejected"`）・失敗（`"failed"`）も回数に数える。
  - 2回未満の未保存レスについての再分析間隔は、従来通り `IMG2CHAN_SOUDANE_ANALYSIS_REANALYZE_DELTA`（既定 `2`）および `analyzed_soudane_by_post_no` が決める。

### 38. 断片ガードの引用内除外と整形の括弧対処理
- **引用内除外（`_strip_quoted_spans` / `_img2chan_learning_text_is_fragment`）:**
  - 断片検査のうち「`〜`」「`～`」カウントと括弧対応検査は、引用（`「…」` / `『…』` / `“…”`）の中身を取り除いた文字列に対して行う。引用された語形中の「`〜`」はプレースホルダではないためである。
  - 空文字判定および文頭断片判定は従来通り元の文字列に対して行う。
- **整形時の括弧対処理（`_clean_img2chan_learning_text`）:**
  - `_clean_img2chan_learning_text` の両端 `strip` から「`「`」「`」`」を外し、文全体が `「…` と `」` で包まれている場合にのみ対で外すことで、片端だけが除去されて不均衡になる誤爆を防ぐ。

### 39. 切断サルベージ本文は返信タスクでも採用しない
- **方針変更（§29の拡張）:** `_salvaged=True` の候補（thought が途中で切れた出力から comment のみをサルベージしたテキスト）は、自発投稿（`target_reply is None`）だけでなく返信タスク（`target_reply is not None`）でも採用を見送り、他モデルや次の生成試行へ回す（`_img2chan_should_skip_salvaged`）。
- **ログ仕様:** 見送り時は `INFO` で `"[hutaba] 切断サルベージ本文を見送り: url=%s target_reply=%s"` を記録し、従来の `WARNING`（`"切断サルベージ本文を返信タスクで採用"`）は廃止する。キルスイッチ `IMG2CHAN_POST_SALVAGED_SKIP_ENABLED=false` で従来通り自発・返信とも採用に戻せる。
- **自己投稿一致の記録（`_img2chan_matched_all_own`）:** `オウム返し候補のため棄却` の `WARNING` ログに `own_echo=%s` を追加し、一致した投稿番号（`matched_sibling_post_nos`）がすべて Bot 自身の投稿（`thread_state["own_post_nos"]`）かどうかをログから判別できるようにする（棄却判定自体は変更しない）。

### 40. 生成順序の契約
- 投稿生成の JSON は `thought` → `quote_post_numbers` → `comment` の順が契約。`comment` 先行の候補は `_img2chan_output_order_violated` で棄却し、フォールバック採用しない。

### 41. 事前調査の分類
- 文末の共感確認タグ（`わかるか？`／`だよね？` 等）＋疑問語なしのレスは感想として扱い、事前調査の対象にしない。

### 42. 短文タイトル専門スレ判定
- タイトル核 `<= 8` 文字 かつ レス数 `>= 100` は選定候補から外す。プロンプト指針の数字と一致させること。

### 43. 口調チェックは harness 正本へ委譲
- `find_persona_tone_loss` の実実装は `harness/agent/prompt_parser/parser/validation.py` のみ（`persona_tone_reason_message` で理由コードを表示用日本語文へ変換）。本ファイル（`front/hutaba/monitor/img2chan_posting.py`）にローカル実装・正規表現の複製を再び作らないこと。判定仕様の変更は正本側で行う。

### 44. ビジョン処理は共通部品へ委譲
- スレ画キャプションの推論と画像検索のビジョン検証は `ollama_bot/common/vision_caption.py` を使う。本フロント内にビジョン呼び出し（`call_ollama` の `images` 付き呼び出し）を独自実装しないこと。ふたば固有なのはダウンロード時の referer とプロンプト文面、モデル既定値（`qwen3-vl:8b`）のフォールバックのみ。

### 45. 生成順序違反の緩和（thought を含む候補の採用）
- 生成順序違反（`comment` が `thought` より先）は、`thought` が実質的に含まれている（`strip` 後 10 文字以上）候補については自動棄却せず、`WARNING` ログ（`"[hutaba] 生成順序違反だが thought を含むため候補を採用: url=%s keys=%s"`）を出して採用する（節 40 / §35 の緩和、`_img2chan_order_violation_action`）。`thought` が無い・空・短すぎる候補は従来通り `INFO` ログ（`"[hutaba] 生成順序違反のため候補を見送り: url=%s keys=%s"`）を出して見送る。
- キルスイッチ `IMG2CHAN_ORDER_VIOLATION_ADOPT_ENABLED`（`cfg_bool` 既定 `True`）で緩和を無効化できる（`False` の場合は `thought` の長さに関わらず見送り）。
- 切断サルベージ見送り（節 39 / §34: `_img2chan_should_skip_salvaged`）は順序緩和より前に実行される優先順位を維持し、`_salvaged=True` の候補が順序緩和で復活することはない。
- **設計判断（安全性の担保）:** 順序そのものが安全機構なのではなく、候補に `thought` が含まれていれば推論を経た本文とみなし、後段の決定的チェック群（オウム返し・キメラ・口調・固有名詞・前提借用・文脈画像等、いずれも `comment` を対象としキー順序に依存しない）が安全を担保する。`comment` の後に生成された `thought` が事後的な正当化になっている可能性は残るが、現行コードに `thought` の内容そのものに依存する安全機構は無く、順序違反による自発投稿の機会全損を防ぐ割り切りとして採用する（モデルへの `thought` 先行指示および `_img2chan_output_order_violated` 自体の判定条件は継続する）。

### 46. 投稿直前フック接点の配線と投稿形状観測（`post_pre_send` / `post_shape_observer`）
- 投稿直前にフック接点（§52 の `post_pre_send`）を通す。既存チェックの後にのみ割り込み、フック基盤が import できない環境では従来通り投稿する。組み込みの `post_shape_observer` は観測専用（行数 3 超または 220 文字超で WARNING）であり、遮断はしない（§53）。

### 47. サブエージェントのパイロット配線（そうだね分析: `soudane_analysis`）
- そうだね分析の LLM 呼び出しは §55 のサブエージェント基盤（`run_subagent`、`name="soudane_analysis"`）経由とする。失敗は §32 の `outcome=failed` と同じ扱い。基盤が import できない場合は従来経路へフォールバックする（§56）。

### 48. 投稿後感情の LLM 生成（`_generate_hutaba_post_emotion_via_llm`）

- 投稿後感情の reason とスコアは LLM 生成が正であり、LLM 失敗・未取得時は定型文や `joy` 加算で上書きせず前回状態を保持する（§65 / §215 で改訂）。
- 可用性の判定は `_call_img2chan_ollama_json` が callable かで行う。存在しない属性（`ollama_client` 等）やインスタンス `__dict__` の有無を前提にしたガードを再び入れない。
- `_call_img2chan_ollama_json` の呼び出しは全箇所で「prompt 位置引数＋purpose キーワード」の形式に統一する。
- LLM 生成の失敗は WARNING、不採用は INFO で理由を残す（DEBUG に埋めない）。

## §49 口調再試行の注記はペルソナ連動にする（§70）
- ペルソナ口調検査の再試行プロンプト（"persona_tone" バリアント）に、特定ペルソナの語尾を固定で書いてはならない。語尾の例は解決済みマーカー（PERSONA_TONE_MARKERS）の先頭から組み立て（`_persona_tone_example_clause`）、マーカーが無い場合は例示自体を出さないこと。

### 50. フレーズ構成トークンの単独混入除去（`_drop_phrase_component_tokens` / §109）
- `_extract_hutaba_named_terms` は同義語展開後の `deduped` 返却直前に `_drop_phrase_component_tokens(deduped)` を通す。
- 候補リスト内に空白を含む語（フレーズ）が存在する場合、そのフレーズを空白で分割した構成トークン（大小文字無視）と完全一致する単独トークン語のみを除去し、フレーズ自体・無関係な単独語・日本語の語は除去せず元の順序を保持する。
- 共有層（`extract_named_term_candidates`）がフレーズを返さない場合は無害な no-op として動作し、後段パス（`_ALPHANUM_TERM_RE` 等）による構成トークンの単独再混入を防止する。

### 51. 文頭オウム返し（Hook Echo）の専用検査（`_img2chan_opening_hook_echo` / §114）
- 純粋関数ヘルパー `_img2chan_opening_hook_echo(comment: str, target_text: str) -> bool` を `front/hutaba/monitor/img2chan_posting.py` に配置し、全体類似度ベースの既存 `_img2chan_comment_parrot_reason` とは別に併存させる（既存関数は変更しない）。
- 引用行・アンカー接頭辞を除いた本文・対象レス本文を NFKC＋小文字化し、空白・句読点・記号を除去して正規化する。本文冒頭（最初の読点・句点・感嘆符・疑問符・改行まで、最大15文字）に対象レス本文の正規化文字列に含まれる連続4文字以上の部分文字列が現れた場合のみ `True` を返す（文中・文末での引用は対象外）。
- `_generate_hutaba_reply` の検査列では `_img2chan_comment_parrot_reason` による棄却処理の直後に組み込み、`True` の候補は `log.warning`（`"[hutaba] 文頭オウム返し候補のため棄却"` と本文）を記録して棄却する。
- 棄却時は文頭で対象レスの言葉を繰り返さず自分の感情・反応から書き始める旨を明記した再生成プロンプト変種（`"anti_hook_echo"`）で再試行し、候補が尽きた場合は従来どおり例外送出で投稿を見送る。

### 52. ふたば投稿の決定的ガード（文数上限＋既出ツッコミとの文単位重複 / §115）
- `front/hutaba/monitor/img2chan_posting.py` に純粋関数 `_img2chan_sentence_count(text: str) -> int`、`_collect_sibling_reply_texts(thread, target_reply) -> list[str]`、`_img2chan_comment_overlaps_siblings(comment, sibling_texts) -> bool` を備え、`_generate_hutaba_reply` の検査列（オウム返し・§114 文頭エコー検査の後、ペルソナ口調検査の前）で適用する（`validation.py` は変更せず本ファイル内で完結させる）。
- **文数上限ガード（`IMG2CHAN_POST_SENTENCE_GUARD_ENABLED`、既定 `True`）:** 引用行を除いた本文を句読点・感嘆符・疑問符・省略記号・改行で文分割し（記号のみの断片は数えない）、文数が **4以上** の候補はエッセイ化とみなして `log.warning("[hutaba] 文数超過のため棄却", ...)` を記録して棄却し、「1〜2文で短く、総括や解説にしない」旨の再生成プロンプト変種（`"anti_sentence_limit"`）で再試行する。
- **既出ツッコミとの文単位重複ガード（`IMG2CHAN_POST_SIBLING_OVERLAP_GUARD_ENABLED`、既定 `True`）:** 対象レスへの既存返信（子レス、引用行除去・最大5件）と候補本文を文単位に分割・正規化し、正規化後8文字以上の候補文が子レスの文と (a) `difflib.SequenceMatcher` 類似度 `0.70` 以上、または (b) 共通部分文字列 `10` 文字以上のいずれかを満たす場合は `log.warning("[hutaba] 既出ツッコミとの重複のため棄却", ...)` を記録して棄却し、「既に他の住人が言ったツッコミ・結論と別の切り口で返す」旨の再生成プロンプト変種（`"anti_sibling_overlap"`）で再試行する。
- 再試行しても候補が尽きた場合は、従来の棄却時動作と同じく例外送出により投稿を見送る。

### 53. HTTP 直接投稿フォームフィールドの Shift_JIS サニタイズ（`_to_shift_jis_safe_text` / §132）
- HTTP 直接投稿（`_submit_img_thread_reply_via_http`）のフォームフィールドは、Shift_JIS でエンコードできない文字（`❤`、絵文字等）を含むと aiohttp の `FormData` 生成時に `TypeError` となり送信自体が行われないため、`_FormData` 生成前に全フィールドへ `_to_shift_jis_safe_text` を適用し、エンコード不可文字を除去すること。除去が発生した場合はフィールド名つきでログに残すこと。適用は HTTP 経路のフィールドのみとし、MCP 経路と生成・表示系のテキストには適用しないこと。

### 54. 話題レベル照合の共有基盤配線（`discussed_topics` / §139）
- ふたば側の自発投稿（`_execute_img2chan_thread_post` の送信直前分岐）および返信プロンプト構築（`_generate_hutaba_reply`）でも、§137 の共有モジュール `harness/agent/prompt_parser/prompt_manager/discussed_topics.py` を使うこと。
- 全フロント共通行動台帳（`bot_activities`）をペルソナ単位（`cfg_persona_namespace(custom_cfg=cfg)`）で参照するため、ふたば内の既出話題だけでなく Discord 側で既に話した話題も自動的に照合対象となる。
- 自発投稿で `find_discussed_topic_match` が一致した場合は候補文・一致した台帳エントリの `summary`・時刻をログに残して投稿を見送り（エラーにしない）、返信プロンプト構築では `fetch_recent_discussed_topics` と `build_discussed_topics_block` で話題が重なる場合のみブロックを注入する（重なりが無い場合はプロンプトを変更しない）。
- 全体有効フラグ `DISCUSSED_TOPICS_ENABLED`（既定 `True`）に従い、無効時・`memory_store` 未設定時・例外時はすべて fail-open で従来通り投稿・返信を行うこと。LLM 呼び出しは追加しない。
- **巨大ファイル規則:** `front/hutaba/monitor/img2chan_posting.py` へ話題照合ロジック本体や新規関数・メソッド・クラスを直接書かず、`discussed_topics.py` の import と呼び出しのみに留めること。記録側（`add_bot_activity`）や既存の決定的ガード・Shift_JIS サニタイズは変更しない。

### 55. 会話継続中のそうだね分析見送り（`SOUDANE_DEFER_WHILE_CONVERSATION_ACTIVE_ENABLED` / §142）
- そうだね分析は会話継続中（§133 の会話活動レジストリ判定）にはその回のポーリングを見送り、候補を消費しない。判定の失敗時は実行する（fail-open）。無効化は `SOUDANE_DEFER_WHILE_CONVERSATION_ACTIVE_ENABLED` で行う。

### 56. 投稿文の引用整合性（括弧対除去・感嘆最終行保護・対象主張特定 / §145）
- 投稿文の括弧除去は全体を包む1対だけに限る（`_strip_wrapping_quote_pair`）。「…！」重複抑止では感嘆のみの最終行を潰さない。投稿生成の思考では対象レス本人の主張とスレの支配的立場を特定してから返す。

### 57. 自分の投稿の成果記録（`HUTABA_OWN_POST_OUTCOME_ENABLED` / §146）
- 第1段階（証拠収集）として、自分の投稿の成果（そうだね数・返信数）を観測のたびに変化があった場合のみ `bot_activities`（`kind=post_outcome`）へ記録する。初回観測は0でも記録する。記録は §142 の延期より前に行い、生成・投稿の挙動は変えない。無効化は `HUTABA_OWN_POST_OUTCOME_ENABLED`。

### 58. 自分の投稿の成果記録の成功ログ（§148）
- §146 の成果記録は成功時に INFO ログ `[hutaba] 自分の投稿の成果を記録: ...` を出す（本番確認用マーカー）。無効化は項目57と同じ。

### 59. 画像内テキスト引用の未接地チェック（`HUTABA_IMAGE_CLAIM_CHECK_ENABLED` / §154）
- 画像付き対象レスへの投稿では、送信前に共有チェック（§152）で画像内テキスト引用の未接地を検査し、再生成でも残れば投稿を見送る（`HUTABA_IMAGE_CLAIM_CHECK_ENABLED` 既定 `True`）。発端は 2026-11-25 の Discord 側「駐車禁止」捏造。

### 60. 自分の投稿への引用レスの反応記録（`HUTABA_POST_FEEDBACK_ENABLED` / §157）
- 自分の投稿への引用レスの反応を決定的マーカーで拾い `kind="post_feedback"` で記録する（第1.5段階）。モデル呼び出しは追加せず、§142 の延期の影響も受けない。無効化は `HUTABA_POST_FEEDBACK_ENABLED`（既定 `True`）。

### 61. 投稿生成プロンプトへの教訓注入（`HUTABA_LESSONS_INJECT_ENABLED` / §163）
- 第3段階として、台帳の教訓（`scope="hutaba_post"`）を投稿生成プロンプトへブロック注入する（返信投稿・自発投稿の共通組み立て箇所 `_generate_hutaba_reply` で実施）。読み取りとブロック整形は `prompt_parser` の共有モジュール `lessons.py` に従い、教訓がなければプロンプトは不変、共有モジュール不可用・取得失敗時も fail-open で従来通り進む。無効化は `HUTABA_LESSONS_INJECT_ENABLED`（既定 `True`）。

### 62. 投稿の候補比較選定（`HUTABA_CANDIDATE_COMPARE_ENABLED` / §167）
- 第4段階として、投稿候補を複数生成し、既存検証を通した候補からスレッド文脈との関連度で最良を選ぶ。無効化は `HUTABA_CANDIDATE_COMPARE_ENABLED`（既定 `True`）。

### 63. 周辺レス画像キャプションの引用先優先（`HUTABA_QUOTED_IMAGE_PRIORITY_ENABLED` / §171）
- 周辺レス画像キャプション（対象レスに画像が無い場合・最新1件のみ）の選定では、対象レスの引用先（`find_img_thread_quoted_posts` で解決）を新しい順より優先する（`monitor/img2chan_image_priority.py` の候補並べ替え）。候補集合は広げない。`HUTABA_QUOTED_IMAGE_PRIORITY_ENABLED=false` で従来順序に戻る。

### 64. 自己名への呼びかけ除去と動画添付への注意注入（§172）
- **自己名呼びかけ除去 (`monitor/img2chan_reply_guards.py`):** `_sanitize_hutaba_reply_text` で Bot 自身の名前への呼びかけ（非引用行の行頭 `{name}[、，！!]` および文末記号 `[。！？]` 直後の `{name}[、，]`）を決定的に除去する（除去後に非引用本文が空になる場合は fail-open）。無効化は `HUTABA_SELF_NAME_VOCATIVE_GUARD_ENABLED`（既定 `True`）、除去時ログマーカーは `[hutaba] self-name vocative stripped`。
- **動画添付への注意注入 (`_generate_hutaba_reply`):** 対象レス（`target_reply`）に `_has_hutaba_unsupported_media` で動画ファイルが検知された場合、動画は再生・視聴できず対象レス本文への感想に留めるよう固定注意文を `channel_summary` へ注入する（静止画有無とは独立）。無効化は `HUTABA_VIDEO_CAUTION_ENABLED`（既定 `True`）、注入時ログマーカーは `[hutaba] video caution note injected`。

### 65. img2chan_posting の img2chan_posting_parts への段階分割（§178）
- 項目65: img2chan_posting の分割は、img2chan_posting_parts の Mixin 群を _Img2chanPostingMixin の基底へ段階的に配線し、本体側の重複定義を除去して完遂する。公開名と利用側（img2chan.py / img2chan_state.py）は無変更に保つ。モジュールレベル関数は、定義を parts 側へ寄せ、名前は img2chan_posting からの再エクスポートで維持する。deps.py の Protocol 宣言は編集しない。

### 66. 引用レス探索の一群を front.hutaba.utils へ集約（§187）
- 項目66: 引用レス探索の一群（find_img_thread_quoted_posts とその私的ヘルパー7関数）は front.hutaba.utils が正である。parts（img2channet_parts）や board 側（board_prompts）に複製を作らないこと。修正は utils 側で行う。

### 67. 短文の感想への返信ヒント注入と投稿前否認ガード（§193）
- **短文感想ヒント注入 (`img2chan_posting_parts/reaction_reply_guard.py` / `img2chan_posting.py`):** 対象が省略された短い感想・相槌への返しは、対象を直前の場面から補って共感で返すこと。判定と注入文の正は §191（`prompt_parser` 規則96 の `harness/agent/prompt_parser/prompt_manager/reaction_reply_hint.py`: `should_apply_reaction_reply_hint` / `build_reaction_reply_hint_block`）であり Discord と共有する（ふたば側で判定や文面を再実装しない）。共通ゲートは `REACTION_REPLY_HINT_ENABLED`（既定 `True`）、発火ログは `[REACTION_HINT]`（`surface=hutaba`・板/スレ識別子・`text_len` のみ、全文は残さない）。例外時は fail-open。
- **投稿前否認ガード (`img2chan_posting_parts/text_guards.py`, `img2chan_posting_parts/reaction_reply_guard.py`):** 対象レスが §191 判定に該当し、生成された返信が理解否認・説明要求パターンに一致した場合は、既存の `_build_img2chan_followup_retry_prompt`（`policy_mixin.py`）に §191 の注記を添えた再試行プロンプトで**最大1回**だけ再生成する（再生成結果にも既存検査を通常適用）。再生成後も否認が残る場合は、ふたばの返信は相手が返信を待つ性質のものではなく否認文を投稿するより返信が1件欠ける方が害が小さいという判断に基づき投稿せず破棄する（スレ監視は通常継続）。ゲートは `HUTABA_DENIAL_GUARD_ENABLED`（既定 `True`）、ログは `[HUTABA_DENIAL_GUARD]`（`outcome=regenerated` / `outcome=dropped` を区別、対象外時は出さない）。検出・再生成準備の例外時は fail-open。
- **否認パターン相互参照:** 否認パターン集合（`REACTION_DENIAL_PATTERNS` / `find_reaction_denial_reason` / `is_reaction_denial_reply`）は、段階0-d の判断（§192 未実施および `front.discord` 直接 import 禁止・依存引き込み回避）により `img2chan_posting_parts/text_guards.py` と `front/discord` 節89（§192）の双方に置く同一パターン集合の複製である。片方を変更したら必ず他方も見直すこと。回帰テスト: `front/hutaba/tests/test_hutaba_reaction_reply.py`。

### 68. 画像スレッド補助の正本統一と posting/deps 重複フォールバック整理（§195）
- **画像スレッド補助の正本統一 (`front/hutaba/utils.py`, `client/img2channet_parts/20_post_text.py`):** `front.hutaba.utils` は標準ライブラリのみの完全葉モジュールを維持し、`_normalize_img_post_no` に加えて画像スレッド補助4関数（`_normalize_img_reply_no`, `_find_img_thread_post`, `_extract_img_quote_lines`, `_format_img_thread_post_header`）の正本とする（§196 `prompt_parser` との共有契約）。`client/img2channet_parts/20_post_text.py` のローカル重複定義を除去して `front.hutaba.utils` からの再エクスポートへ置換し、`img2chan.py` / `img2channet.py` の公開名を維持する。
- **`posting` / `deps` 二重フォールバック削減 (`monitor/img2chan_posting_parts/deps.py`, `monitor/img2chan_posting.py`):** `deps.py` と `img2chan_posting.py` の `_normalize_img_post_no` 重複 `try/except` 定義を除去して `front.hutaba.utils` から直接 import する。さらに `img2chan_posting.py` のテスト非 patch 重複 `try/except`（`sanitize_memory_candidates`, `find_persona_tone_loss` / `persona_tone_reason_message`, スラング関数群 `SlangEntry` / `filter_query_terms_by_slang` / `format_slang_guidance_for_prompt` / `lookup_slang_in_text`）を除去し、`img2chan_posting_parts/deps.py` からの再エクスポートに統一する（テストの `mock.patch` 対象である `extract_named_term_candidates` と `img2chan_reply_guards` 束縛、およびその他 patch 対象属性は維持する）。

### 69. 口調マーカー正規化の lib 統一と自己名呼びかけ未使用関数の整理（§200）
- **口調マーカー正規化の `lib.text_utils` 統一 (`monitor/img2chan_posting_parts/grounding.py`):** ローカル定義していた `_resolve_persona_tone_markers` を削除し、共通基盤 `lib.text_utils.resolve_persona_tone_markers`（§197）を `_resolve_persona_tone_markers` として再エクスポートする（`monitor/img2chan_posting.py` の再エクスポートおよびテストの import 互換性を維持）。
- **自己名呼びかけ未使用関数の除去 (`monitor/img2chan_reply_guards.py`):** 呼び出し元の無い `find_self_name_vocative` を除去し、現役5関数（`collect_self_names` / `strip_self_name_vocative` / `is_self_name_guard_enabled` / `is_video_caution_enabled` / `build_video_caution_note`）のみを維持する（`tests/test_img2chan_reply_guards.py` の `strip_self_name_vocative` 等すべての現役検証は維持）。

### 70. 動的 `BOT_FIRST_PERSON` 自己投影・正規化対応および投稿前メタ疎外感逃避ガード（Ban #171 / #185）
- **動的 `BOT_FIRST_PERSON` 対応 (`img2chan_posting_parts/text_guards.py`, `img2chan_posting_parts/policy_mixin.py`):** `_SELF_PROJECTION_SYMPATHY_RE` や `_SIBLING_PERSONA_SUFFIX_RE` の静的正規表現定義を変更せず、`_resolve_dynamic_first_persons` で設定値 `BOT_FIRST_PERSON`（最大16文字）を実行時解決する。`_matches_self_projection_sympathy`（`_img2chan_comment_parrot_reason` 経由）により設定一人称を用いた自己投影共感ミラーリングを検知・棄却し、`_normalize_for_sibling_plagiarism_check` でも設定一人称を動的に除去する。
- **投稿前メタ疎外感逃避ガード (`_has_hutaba_meta_alienation`, `_img2chan_comment_parrot_reason`, `_build_img2chan_followup_retry_prompt`):** 非引用本文に「置いてけぼり」「置いていかれる」「蚊帳の外」「仲間外れ」「ハブられ」「話/会話/話題についていけない」等のメタ疎外感逃避表現が含まれる場合、`meta_alienation_escape` として投稿前に検知・棄却し、メタ疎外感逃避・主語取り違え禁止ルールを添えた `anti_parrot` リトライへ回す。誤検知防止のため、対象レス（`target_reply`）または OP（`title` / `op_text`）自体に該当語が含まれる場合（話題語一致）および引用行のみに含まれる場合は免除する。`monitor/img2chan_posting.py`（100KB 上限近傍）は変更せず、`img2chan_posting_parts/` 側で完結させる。

### 71. 「引用あり (`>`) vs 引用なし（普通レス）」の適応的使い分け（`HUTABA_QUOTE_MODE="adaptive"` / Ban #179 改訂）
- **背景と設計方針:** 実際のふたば進行中スレッドでは住人のレスは引用なし普通レス（約6割）と引用ありレス（約4割）が自然に混在するが、従来の10レス以上強制引用は 100% 引用付きレスしか出せず不自然な無関係引用合流を招いていた。Ban #179 の中核（①明示的個別返信 `target_reply is not None` の引用先不変性 100% 死守、②誰からも返信されていない孤立レスへの勝手な引用禁止）を維持したまま、進行中スレ自発投稿における適応的使い分けを導入する。
- **純粋判定モジュール (`monitor/img2chan_posting_parts/quote_mode.py`):** 100KB 巨大ファイル規則に従い、`img2chan_posting.py` へ新規関数を追加せず `quote_mode.py` に以下を集約する。
  - `resolve_hutaba_quote_mode()` / `resolve_hutaba_quote_min_gap()`: 環境変数または設定から `HUTABA_QUOTE_MODE`（既定 `"adaptive"`、キルスイッチ `"always_quote"` / `"legacy"` / `"strict"`）と `HUTABA_QUOTE_MIN_GAP`（既定 `2`、下限 `0`）を解決。
  - `should_preassign_hot_target(...)` / `is_preassignable_consultation_post(...)`: `execution_mixin.py` で進行中スレ自発参加時の事前ターゲット固定を制御。`adaptive` では真の相談・質問レス（`?`/`？`・`_HUTABA_CONSULTATION_RE`、またはスレ画/添付画像あり＋明示画像特定語。画像なし雑談内の「誰だコイツ」等の慣用表現は除外）のみ事前固定し、通常雑談では事前固定をスキップして LLM の文脈判断へ委ねる（`[hutaba] [QUOTE_MODE]` INFO ログ出力）。`always_quote` 指定時は従来通り最多被返信レスを事前固定する。
  - `resolve_thread_post_no(...)` / `collect_valid_spontaneous_quote_posts(...)`: LLM が 10桁 `post_no` に加えて短桁レス連番（`"12"`, `"No.12"`, `">>12"` 等）を出力した場合もスレッド内の実 `post_no` へ正規化し、被返信ありレスまたは親レス（被返信あり）のみを抽出する。
  - `decide_hutaba_spontaneous_quotes(...)`: `target_reply is None` の自発投稿時に最終 `quote_post_numbers`・理由・`tail_gap` を決定し、`[hutaba] [QUOTE_MODE] mode=%s quoted=%s reason=%s gap=%s url=%s` を INFO ログ出力する。
    1. `adaptive` で LLM が空配列 `[]` を返した場合はそのまま普通レス（`adaptive_llm_plain_post`）。
    2. `adaptive` で親なし孤立レスを指定した場合は無関係な最多被返信レスへ強制合流せず普通レス化（`adaptive_isolated_to_plain`）。親レス（被返信あり）へ補正できた場合は親引用を維持。
    3. `adaptive` で引用先が最新末尾直下（`tail_gap == 0` かつ `HUTABA_QUOTE_MIN_GAP > 0`）であり、対象レスが質問・相談（URL 内 `?` および引用行を除く）でも生成本文が指示語（「これ」「それ」「あれ」「その」等）始まりでもない場合は引用を省略して普通レス化（`adaptive_tail_immediate_plain`）。2レス以上前や質問・指示語依存時は引用維持（`adaptive_quoted_reply`）。
    4. `always_quote` キルスイッチ時は従来の最多被返信レス強制合流（`always_quote_forced_merge`）へ戻る。
- **普通レス化時のキメラ検査連携（§34 連携）:** `adaptive` モードで普通レス化（`adaptive_llm_plain_post` / `adaptive_isolated_to_plain` / `adaptive_tail_immediate_plain`）され `effective_target_reply is None` となった場合、`_img2chan_comment_parrot_reason` セクション8は `find_chimera_sentences(..., plain_post=True)` を呼び出す。これにより単一兄弟レスの話題語に対する自然な普通レス反応を誤棄却せず、異なる2件以上の兄弟レスから非重複固有語（各2語以上）を寄せ集めた複数レス合成キメラのみを `sibling_entity_chimera` として棄却する（単一レス丸パクリはセクション7Aが引き続き遮断）。
- **回帰テスト:** `front/hutaba/tests/test_hutaba_quote_mode.py` および `front/hutaba/tests/test_hutaba_module.py`（`adaptive` / `always_quote` 両対応）。

### 72. そうだね分析の `confidence` 欠落耐性（§208 / 項目70）
- **背景と設計方針（項目70 / §208）:** `middle-llm` がそうだね分析 JSON で `confidence` を省略した際、`IMG2CHAN_SOUDANE_ANALYSIS_SCHEMA` の `required` 検証で全件失敗（`OllamaJSONInvalidError: missing required keys: confidence`）となっていた問題を解消する（検証器・ゲートウェイ側は変更せず、スキーマと消費側で受ける）。
- **スキーマ整合 (`monitor/img2chan_learning.py`):** `IMG2CHAN_SOUDANE_ANALYSIS_SCHEMA` の `required` から `confidence` を外し、`properties["confidence"] = {"type": "number"}` と他5キーの `required` は維持する（subagent 経路・直接呼び出し経路の双方に適用）。
- **欠落・非数値時の既定値適用とログ (`_analyze_and_store_img2chan_soudane_insight`):** 結果に数値化可能かつ有限な `confidence`（`bool` 除く）がある場合は 0.0〜1.0 にクランプして従来どおり使用し、欠落または数値化不可の場合は新規 config キー `IMG2CHAN_SOUDANE_ANALYSIS_MISSING_CONFIDENCE`（コード側既定値 `0.5`、0.0〜1.0 クランプ、`config_*.py` は変更しない）を適用して INFO ログ `[hutaba] そうだね分析 confidence 欠落のため既定値を適用: url=%s post_no=%s default=%.2f` を1回出力する。`should_store`・最低信頼度・可用性チェック・DB 記録形式は不変。
- **プロンプト保険 (`_build_img2chan_soudane_analysis_prompt`):** `[出力ルール]` に `confidence`（0.0〜1.0 の自己評価）を1行追加する。
- **テスト:** モック単体テストおよび `LIVE_LLM_TEST=1` 分離の実 LLM 疎通テストを `front/hutaba/tests/test_soudane_missing_confidence.py` に配置（`front/hutaba/pytest.ini` へ `live_llm` マーカーを宣言）。

### 73. ふたば書き込み後感情のフォールバック `joy` 加算と既定値の廃止（§215 / 項目71）
- **背景と設計方針（項目71 / §215）:** 書き込み後感情評価（`_generate_hutaba_post_emotion_via_llm`）が失敗・未実施だった際に、`execution_mixin.py` のフォールバックが `joy += 0.30` / `anticipation(or fun) += 0.20` を無条件加算しつつ定型テンプレート文（`_build_hutaba_post_emotion_reason`）で上書きしていたため、減衰（×0.75）との均衡により感情が実質 `joy` に固定されていた問題を解消する。LLM 評価成功時のスコア合成（既存×0.75 減衰、LLM×0.5 加算、dominant 決定、0.25 未満は `neutral`）および感情状態の保存形式・保存先・`config_*.py` は不変。
- **段階1（フォールバックで感情を動かさない / `monitor/img2chan_posting_parts/execution_mixin.py`）:** LLM 評価が `dict` を返さない（`None`・例外等）場合は、スコアの加算および減衰（×0.75）、`dominant_emotion` 再計算、`reason` 上書き、保存・Presence 同期を行わず前回状態をそのまま保持し、INFO ログ `[hutaba] 書き込み後感情のLLM評価が得られなかったため感情状態を保持: url=%s` を記録する。
- **段階2（`emotion_state` 非保有経路の `joy` 既定廃止）:** 変更量の既定 `{"joy": 0.3, "fun": 0.2}` と `dominant_emotion="joy"` 固定の理由文生成を廃止し、LLM 評価が `dict` かつ非空 `scores` を含む場合のみ `_update_emotion_state` を呼ぶ（無い場合は呼ばずに保持 INFO ログを記録）。理由文は LLM が返した `reason` のみを使用し、無い場合は理由文を渡さない。
- **段階3（LLM 経路・補助関数の `joy` 既定是正 / `execution_mixin.py`, `text_guards.py`）:** `_generate_hutaba_post_emotion_via_llm` および `_execute_img2chan_thread_post` の `dominant_emotion` 欠落・不正値時の既定を `"joy"` から `"neutral"` へ変更し、dominant へのフロア（`0.35`）は LLM が非 `neutral` の有効な `dominant_emotion` を実際に返した場合にのみ適用する。`_build_hutaba_post_emotion_reason` の引数 `dominant_emotion` 既定値および空値フォールバックも `"neutral"` へ変更（テンプレート文自体は削除しない）。
- **テスト:** モック単体テストおよび `LIVE_LLM_TEST=1` 分離の実 LLM 疎通テストを `front/hutaba/tests/test_hutaba_post_emotion_llm.py` に整備。

### 74. ふたばスレパースの DOM 化（§226 / 項目72）
- 項目72 ふたばスレパースの DOM 化（§226）: parse_img_thread_html は lib/dom_extract.py の DOM 探索を本線とし、正規表現実装は DOM 版が空転した場合のフォールバックとしてのみ残す（WARNING ログ付き）。パース仕様を変える場合は等価性フィクスチャを先に更新すること。
- **対象・回帰テスト:** `front/hutaba/client/img2channet_parts/10_thread_fetch.py`（`_parse_img_thread_html_dom` 本線 / `_parse_img_thread_html_regex` フォールバック）および `front/hutaba/tests/test_thread_parse_dom.py`。

### 75. そうだね分析のサーキットブレーカ（§238 / 項目74）
- 項目74 そうだね分析のサーキットブレーカ（§238）: そうだね分析がタイムアウトで連続失敗したら、サーキットブレーカで一定時間分析自体を止める。タイムアウトした投稿は同一セッションで再分析しない。混雑時に分析キューで90秒ずつ消費し続ける形に戻さないこと。
- **設定キー・挙動 (`front/hutaba/monitor/img2chan_learning.py`):** `IMG2CHAN_SOUDANE_CIRCUIT_BREAKER_FAILURES`（int、既定 `3`）回の連続タイムアウト／接続系エラーで開放（INFO ログ `[hutaba] soudane circuit open`）、`IMG2CHAN_SOUDANE_CIRCUIT_BREAKER_PAUSE_SEC`（float、既定 `600`）秒経過後に再開（INFO ログ `[hutaba] soudane circuit closed`）。成功で連続失敗カウンタをリセットし、スキーマ不整合等の非タイムアウト失敗はカウントしない。タイムアウト投稿および開放中の候補投稿は `thread_state["soudane_circuit_attempted_post_nos"]` に記録し同一監視セッション内での再分析を防止する。
- **テスト:** `front/hutaba/tests/test_soudane_circuit_breaker.py`（呼び出し制御のみのため実 LLM テスト不要）。

---

## 🚫 境界条件と禁止事項（最重要）
1. **【スコープ外ファイル編集の厳禁】**:
   - **自身が担当する `front/hutaba/` 配下のファイルのみを編集すること。**
   - 他プラットフォーム（`front/discord/`, `front/x/`）や `front/` 直下、`harness/agent/*`, `ollama_bot/` のファイルを直接編集してはならない。
2. **【他プラットフォーム直接 import の禁止】**:
   - `front.discord` や `front.x` を直接 import しないこと。
3. **【プロンプト生成ロジック直書きの禁止（原則項目1.17）】**:
   - プロンプト生成・構築ロジックを本サブプロジェクト内に直書き・二重管理しないこと。必ず `harness.agent.prompt_parser.prompt_manager.board_prompts` へ委譲すること。
4. **Mixin継承フォールバックガードの徹底**:
   - Discord Cogに継承されて動作するため、`self` 経由のメソッド呼び出し（`_yield_to_user_replies`、`_call_reply_model_or_fallback`、`_update_emotion_state`、`_sync_emotion_presence` 等）は必ず `hasattr` / `callable` によるフォールバックガードを徹底すること。
5. **Shift_JIS デコード・HTML サニタイズと多重防御**:
   - `*.2chan.net` との HTTP / MCP 通信では Shift_JIS (`cp932`, `errors="replace"`) デコード、タイムアウト捕捉、および投稿文字列サニタイズ（禁止表現・外部招待URL遮断）を徹底すること。
6. **【公開・デプロイスクリプトとの同期義務（項目166）】**:
   - ディレクトリ構造変更や新規共通モジュール追加時は、`customize_for_github.py` の `allowed_items`、`mypy.ini`、`pytest.ini`、`discord-ai-bot.code-workspace` の同期漏れがないか確認すること。
7. **【`front/hutaba/__init__.py` の PEP 562 遅延インポート維持（循環インポート防止）】**:
   - `front/hutaba/__init__.py` は、`board_prompts.py` 等から純粋ユーティリティ `front.hutaba.utils` を import した際の循環インポートを防止するため、PEP 562（`__getattr__` / `__dir__` および `TYPE_CHECKING`）による遅延エクスポートを維持すること。トップレベルで `front.hutaba.client.img2chan` 等を eager import してはならない。

---

## 🛠️ 検証手順
```bash
./front/hutaba/check.sh
# またはルートから:
PYTHONPATH=mock_libs:. pytest --import-mode=importlib front/hutaba/tests tests/test_img2channet.py
PYTHONPATH=mock_libs:. mypy --config-file mypy.ini front/hutaba
```

## 巨大ファイルへの新規コード追加禁止
- 100KB を超える .py ファイルへ、新しい関数・メソッド・クラスを追加しないこと。
- 新規コードは、同ディレクトリの兄弟モジュール（新規ファイル）、または既存の分割パッケージ（例: front/hutaba/client/img2channet_parts/）へ新設し、巨大ファイル側の変更は import と呼び出し箇所の最小限に留めること。
- 既存コードの小規模な修正（バグ修正・文言やパラメータの変更など）はこの限りではない。
- ファイルを新規作成した場合は、customize_for_github.py による公開エクスポートの対象に含まれているかを必ず確認すること（対象外だと公開側から静かに消える）。

## 🧪 実 LLM（Live LLM）疎通テストの必須化
- **モック単体テスト＋実 LLM テストの 2 層検証:** 従来のモック単体テスト（`PYTHONPATH=mock_libs:. pytest ...`）に加えて、レス文生成・投稿前ガード（口調/自己名/否認/未接地）・候補比較・投稿後感情生成等 LLM 応答に依存する変更を行った場合は、**実際の稼働 LLM エンドポイント（Ollama / `llama-server` / `llama_gateway`）へ実際に問い合わせる疎通テスト**を実施すること。
- **実行方法（`mock_libs` 外し＋実環境設定）:** `mock_libs/aiohttp` は実 HTTP 通信を `NotImplementedError` で遮断するため、実 LLM テスト時は `PYTHONPATH` から `mock_libs` を外して実環境の `aiohttp` を使用し、`.env` または環境変数（`OLLAMA_BASE_URL`, `OLLAMA_MODEL`, `OLLAMA_MIDDLE_MODEL`, `OLLAMA_USE_OPENAI_API` 等。`config_test` のダミーモデル名は使わない）で実稼働モデルへ接続すること。
- **既存モックテストとの分離:** 実 LLM へ接続する pytest テストを追加する場合は、既存のモック単体テストやオフライン環境を壊さないよう、環境変数ゲート（`LIVE_LLM_TEST=1`）または `@pytest.mark.live_llm` で分離すること（例: `PYTHONPATH=. LIVE_LLM_TEST=1 pytest -v -m live_llm ...`）。
- **外部投稿・本番データ保護の厳守:** 実通信の対象は LLM 推論エンドポイントのみとし、**ふたば（`*.2chan.net`）・Discord・X への実投稿や本番 DB・本番設定ファイル（`config_*.py`）の書き換えは絶対に行わないこと**（スレッド入力はフィクスチャ、投稿実行はモック、DB 検証時は一時 SQLite または `:memory:` を使用）。
- **接続不可時の誠実な報告:** 実 LLM サーバが停止中・到達不可・タイムアウト等で問い合わせできなかった場合は、モックテストの結果だけで完了とみなさず、実 LLM 疎通テストが未実施／失敗した事実と接続先・エラー内容を必ず明示報告すること。

