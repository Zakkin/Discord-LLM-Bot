# 🤖 Tool Registry サブプロジェクト開発ガイドライン (AGENTS.md)

本ディレクトリ（`harness/agent/tool_registry/`）は、AIエージェントの**フェーズ3（Action/ツール選択と実行）**を担当するサブプロジェクトです。

---

## 🎯 担当範囲と責務
1. **ツールレジストリと実行基盤**:
   - `ToolRegistry`, `ToolExecutor`, `ToolDefinition`, `ToolParameter` によるスキーマ管理と実行制御。
   - `ToolCategory`（`WEB`, `MCP`, `WEATHER`, `SYSTEM`, `CUSTOM`）によるツールの明確な分類とライフサイクル管理。
2. **MCPおよび外部ツール連携**:
   - Chrome Browser MCP, 天気（Weather）API（ふたば `*.2chan.net` 操作本体は `front/hutaba/`、X `x.com` 操作本体は `front/x/` に分離し、`front.registry` 経由で連携）。
   - 外部Web調査（Search / Extract）および事実検証（Fact Check）。
   - バッチリサーチアダプター（`adapters/web_run.py` によるコマンド束ね型検索・開く・行番号付きページ表示・ページ内検索＋`web_research/page_registry.py` によるメモリ内ページ保持）。
   - 逆画像検索アダプター（`adapters/image_search.py` による専用逆検索API（SauceNAO / trace.moe）並行呼び出し＋自前ビジョン検証・正直な結果生成・コンテキスト画像URL自動抽出）。
3. **ゲーム・特殊アクションアダプター**:
   - 特殊アクションアダプター（`adapters/special_action.py` による要約・解説・これ何・ファクトチェック処理）。
   - ゲームツール基盤（20doors / うみがめ、お題生成、`GamePoolManager`）。
4. **歌唱・音楽アシスタント基盤 (`singing_helpers.py`)**:
   - 歌唱リクエスト判定、楽曲名抽出、テンポ（BPM）解析、リズム・フレーズ待機時間動的計算。
   - 歌詞スクレイピング（歌ネット、うたてん、Wiki、ブログ等）および歌詞サニタイズ（思考タグ・ダミー行・目次メタキーワード・HTML残骸記号の除去）。

---

## 🚫 境界条件と禁止事項（最重要）
1. **【スコープ外ファイル編集の厳禁】**:
   - **自身が担当する `harness/agent/tool_registry/` 配下のファイルのみを編集すること。**
   - 他サブプロジェクト（`prompt_parser/`, `observation/`, `memory_manager/`, `orchestrator/`, `ollama_bot/`）のファイルを直接変更してはならない。
   - インターフェースや外部型の変更が必要な場合は、自己判断で書き換えず、ルートエージェント（トリアージ・アーキテクト）へエスカレーションすること。
2. **外部通信の包括的例外処理と多重防御**:
   - 外部APIやMCPサーバーとの通信において、接続タイムアウト、切断（ServerDisconnectedError）、不正JSONなどの例外を確実に捕捉し、上位プロセスをクラッシュさせてはならない。
3. **目的語ハイジャック遮断とクエリ検証**:
   - Web調査や特殊アクションにおいて、直前の無関係な雑談から勝手に単語を取り込んで目的外の検索クエリを生成（目的語ハイジャック）してはならない。
4. **ツール実行結果の型安全性**:
   - ツール実行結果（`ToolResult`）は、フェーズ4（Observation）が安全に解釈できるよう、一貫したフォーマット（`output`, `error`, `success`）を維持すること。
5. **Webスクレイピングにおける目次（TOC）誤検知防止とサニタイズ徹底（多重防御）**:
   - Wikiやブログ等のHTMLスクレイピングにおいて、単語境界（`\b`）等による曖昧な見出し探索を行ってはならない（目次アンカー `<a href="#歌詞">` や `<span class="toctext">` に誤マッチし目次項目を本文と誤認する原因となる）。
   - HTMLパース前に目次コンテナ（`id` または `class` に `toc` や `table-of-contents` を含む `div`, `nav`, `section`, `ul`, `ol`）をネスト構造を考慮して丸ごと除去し、正規の見出しタグ `<h([1-6])>` のみを走査して同等以上の見出しまでの歌詞セクションを安全に切り出すこと。
   - ダミー行判定（`is_dummy_lyrics_line`）およびサニタイズ（`sanitize_lyrics_lines`）において、先頭残骸記号（`">`, `>`, `"`, `'` 等）のトリミングと目次メタキーワード（概要、目次、歌詞、動画、関連項目等）の除外による多重防御を徹底すること。
6. **日常カタカナ語・文字パズル・なぞなぞ・ヒント文・一般疑問詞/副詞表現・PC日常語による未知語Webリサーチ誤発火の防止（多重防御）**:
   - 会話やクイズで日常的に使われる一般カタカナ語（「ヒント」「クイズ」「パズル」「ルール」「スタート」等）および一般語・一般疑問詞・副詞表現（「画数」「文字」「数字」「記号」「暗号」「法則」「一体」「一体何」「一体全体」「何事」「何故」「何時」等）は、必ずストップワード（`_COMMON_KATAKANA_STOPWORDS` / `_GENERIC_TERM_STOPWORDS`）に登録し、未知語・スラング候補（`candidate_term`）への誤判定を遮断すること。
   - 日常的なPC・ITハードウェア・デバイス用語（「パソコン」「ノートパソコン」「マック」「スマホ」「タブレット」「モニター」「ディスプレイ」「キーボード」「マウス」「ハードディスク」「ストレージ」「メモリ」「プロセッサ」「ルーター」「プリンター」等）および時事・一般語（「最新」「最近」「現在」等）は、必ずストップワード（`_COMMON_KATAKANA_STOPWORDS` / `_GENERIC_TERM_STOPWORDS`）に登録し、「パソコン困りごと」「最新のスマホ」等の日常会話が未知語・スラング候補（`candidate_term` / `slang_or_unknown_trigger`）としてWeb調査を誤発火させる事態を未然に遮断すること（項目128, 145）。
   - 文字パズル、なぞなぞ、暗号の出題やヒント提示発言（例: 「ヒント、一つ画数が増える」「法則は〜」「一 → 二、日 → 白、木 → ○」）は、`looks_like_puzzle_or_riddle` により検出し、URLや明示的な検索指示（「調べて」「検索して」）がない限り、Webリサーチ要否判定（`slang_or_unknown_trigger` / `needs_research` / `should_consult_model`）を一括して抑制すること。
7. **ファクトチェック・事実検証におけるブラウザ調査（browser_search）優先化、検索ノイズドメイン除外、およびクエリリファイン（多重防御）**:
   - `detect_reply_research_rules` / `resolve_research_mode` において、`mode="fact_check"` や真偽検証の文脈（「本当？」「デマ？」「公式設定」「エピローグ」「裏取り」等）を検出した場合、Chrome MCP利用可能環境（`WEB_RESEARCH_BROWSER_ENABLED=True`）ではデフォルトの `simple_search` ではなく `browser_search` を自動解決・返却すること。
   - `research_dispatch` 内で、事実確認モード時は検索結果の上位候補ページ（1〜2件）を実際に `_read_url_with_browser` で開き、本文（作品解説・Wiki・エピローグ記述等）を読み込んで `summary` に含めること。
   - 一般掲示板・知恵袋・成人向け漫画/アップローダー系サイト等のノイズドメイン（`girlschannel.net`, `detail.chiebukuro.yahoo.co.jp`, `z-z.jp` 等）は、事実確認用ソースとしての品質スコア（`_browser_source_quality`）を大幅に減点し、`_prioritize_candidate_sources` により高信頼百科事典（Wikipedia, ピクシブ百科事典等）や公式サイト、大手ニュースサイトを優先してブラウザで開くこと。
   - 初回の複合キーワードで検索結果が得られない場合、クエリ内の固有名詞（例: `チョカグ`）単体や `チョカグ とは` で再検索するフォールバック（2nd pass）を適用すること。
8. **Claim Decomposition（要素分解Fan-out）、スラング保持、サブカルWiki高評価、および要約・抜粋保全（多重防御）**:
   - `_BROWSER_QUERY_SYSTEM_PROMPT` および `_generate_browser_search_plan` において、複合質問に対して「①基本設定・時期・前提」「②理由・経緯・因果関係」「③特有の俗称・スラング・評判」の観点に分解した2〜3個のクエリ展開（Query Fan-out）を行うこと。
   - ネットミーム、空耳、俗称、カギ括弧等の特有表記（例: 「かじゅき」等）は言い換えたり削除したりせず、必ず少なくとも1つのクエリに原文のまま保持すること（`extract_quoted_terms` による多重防御）。
   - サブカルチャーや作品・ネットミーム解説の検索精度向上のため、`w.atwiki.jp` を高信頼ドメイン（`_TRUSTED_FACT_DOMAINS`）に登録し、RRFランキングおよび品質評価で適切に加点すること。
   - 要約トークン枠（`WEB_RESEARCH_SUMMARY_NUM_PREDICT`）のデフォルト値を `768` へ拡大し、要約プロンプト（`_summarize_browser_observations`）を構造化事実メモ（時期・前提、理由・因果関係、俗称・スラング真偽）を保持する指示に強化すること。
   - ファクトチェック時（`is_fact_check=True`）および複数クエリ展開（Fan-out）調査時において、上位ソースの重要生抜粋（`content_excerpt`）を文字数予算の範囲内で要約テキストの後ろに補足として確実に結合・保全すること。
   - 伝聞調（「〜とのことらしい」「〜との事らしいけど」「〜らしいけど」等）の表現を `looks_like_fact_check_or_verification` により幅広く検知し、外部インターフェース（`research_dispatch`, `resolve_research_mode`, `detect_reply_research_rules`, `WebSearchToolAdapter.execute_search`）で明示的な `is_fact_check: bool | None = None` を受け取れるよう後方互換性を維持したまま拡張すること。
9. **Web検索基盤の統合（Chrome MCP優先化・DDG Lite POSTフォールバック）および歌唱曲名保護・Web装飾ノイズ除去・歌詞抽出強化（多重防御）**:
   - 外部モジュール向け統合検索 `search_web_entries_unified` を配備し、Chrome MCP（`_search_web_entries_with_mcp`）最優先試行 -> HTTP直接検索フォールバックの多重防御チェーンを構成すること。
   - HTTP検索フォールバック（`_search_web_entries_http`, `_fallback_http_search`）において、Botブロック（CAPTCHA）を回避するため DuckDuckGo Lite (`https://lite.duckduckgo.com/lite/`) へのPOSTリクエスト（`{"q": query, "kl": "jp-jp"}`）を最優先試行し、取得不可時のみ既存の GET `html.duckduckgo.com` や Google を試行すること。
   - 歌唱機能（`singing_helpers.py`）において、曲名抽出（`extract_song_title`）時に引用符で囲まれている場合（`title_quoted`）は末尾の `(?:の歌|の曲)$` 削除を一切行わず完全な曲名として保護すること。非引用符の場合でも、抽出タイトルが7文字以下（「ドラえもんのうた」等）または「〇〇の歌」自体が曲名本体である場合（「魔を祓う尊師の歌」等）は末尾誤切断を防ぎ保護すること。
   - 曲名一致判定（`is_matching_song_title`）において、Webタイトル装飾ノイズ（`【歌詞】`, `[歌詞]`, `歌詞付き`, `歌詞まとめ`, `公式PV`, `MV`, `FULL`, `off vocal` 等）を事前除去してから正規化・ひらがな照合を行い、サブストリング包含関係の多重チェックを配備すること。
   - 汎用HTMLからの歌詞抽出（`extract_lyrics_from_generic_html`）において、目次（TOC）コンテナブロック事前除去を徹底した上で、歌詞専用コンテナ（`div.lyrics`, `div.kashi` 等）の優先判定および全角空白インデント行や短行の歌詞本文判定を柔軟化すること（項目142遵守）。
10. **URL入力・投稿時の直接閲覧（`browser_read_url`）ルーティング保証およびDNS検証（SSRF対策）の堅牢化（多重防御）**:
   - `WebSearchToolAdapter` およびリサーチディスパッチにおいて、クエリ内にURLが含まれる場合は検索エンジン検索（`browser_search`）に流さず、必ずURL直接読解（`browser_read_url`）へルーティングすること。URL付随コメントがある場合でも安易に `browser_search` へ降格させてはならない。
   - SSRF検証（`_is_safe_public_browser_url_resolved`）において、一時的なDNS名前解決エラー（`gaierror`）によってパブリックURLを危険URLと誤認・遮断してはならず、ポート指定名前解決（HTTP: 80 / HTTPS: 443）、IPv4フォールバック（`AF_INET`）、およびブラウザ側解決への委譲フォールバックによる多重防御を死守すること。
11. **対話相手名（User-First Resolution）の誤Web検索防止ガードおよび検索実行・フォールバック時の構造化観測ログ（多重防御）**:
   - `WebSearchToolAdapter.execute` / `execute_search` において、`context` または引数から対話相手名（`target_name`, `other_names`）を取得し、クエリが相手の名前を含み、かつ雑談の相槌語・親密度語句（「好きだよね」「脈アリ」「仲良し」「ランキング」等）と組み合わされた誤爆検索である場合は、外部検索を実行せずに「『{target_name}』は現在の対話相手（Discordユーザー）の名前であり、外部Web検索の対象ではありません。目の前の相手との会話文脈に基づいて応答してください。」という案内テキストを即座に返し、誤検索および会話文脈の破壊を根本遮断すること（`principles.md` 1.14、`ban_list.md` #92, #114遵守）。
   - URLを含むクエリはURL直接読解として保護し、相手名ガードを誤発火させないこと。
   - 検索実行時およびフォールバック発生時において、`[web-search] Executed query=%r mode=%s fallback_used=%s result_chars=%d` の構造化ログを明示的に出力し、観測性・テレメトリを保証すること。
   - `WebSearchToolAdapter.execute` を `execute_search` のエイリアスとして配備し、後方互換性とインターフェース一貫性を維持すること。
12. **Web調査クエリ生成での話者名・例示語汚染防止、ブラウザ観察要約への現在日時注入と `num_predict` 下限保証、およびPDF直リンク巡回抑止（項目163, 174）**:
   - `_BROWSER_QUERY_SYSTEM_PROMPT` および `_generate_browser_search_plan` において、具体的なスラング例示語（例: `「かじゅき」`）をプロンプト内に記載してモデルに丸写しさせたり、`補助文脈` に含まれる Discord 会話の話者名（`雑菌`, `Assistant` 等）を検索クエリに混入させないこと。生成後のクエリに対しても、`user_text` に含まれない `context` 由来の話者名やプロンプト例示語を機械的に除去するサニタイズを行うこと。
   - `_strip_context_speaker_and_meta_labels` により、会話履歴行からの `[HH:MM] 話者名 [>>返信先]:` プレフィックス、`Assistant` ラベル、および川柳BOT等の `詠み手:` メタ行を事前に除去し、共起語や検索クエリへの話者名・ロールラベル混入を根本遮断すること（BAN-163, BAN-174）。
   - `_build_browser_observation_prompt` および `_BROWSER_SUMMARY_SYSTEM_PROMPT` に現在のサーバ日時コンテキスト（`現在のサーバ時刻は 2026年...`）を注入し、モデルが 2026 年を架空の未来日付と誤認して長大な `insufficiency_reason` を生成し `summary` 途中で JSON 切断（`OllamaJSONTruncatedError`）を起こす事態を防止すること。
   - `_BROWSER_SUMMARY_SCHEMA` / プロンプトで `insufficiency_reason` を 60 文字以内（`insufficient=false` 時は空文字 `""`）に制限し、`_summarize_browser_observations` における `num_predict` の下限を最低 `512`（デフォルト `768`）に保証すること。
   - ブラウザ巡回候補 URL の選定（`_prioritize_candidate_sources` / `_browser_source_quality`）において、Chrome MCP で本文テキスト抽出が困難な PDF 直リンク（`.pdf` や `/_pdf`）を減点・除外し、空テキストによる無駄な 3 回リトライを防止すること。
13. **MCPブラウザ遷移ログにおけるターゲットURL出力仕様およびWeb本文抜粋のUIノイズクレンジング（BAN-139）**:
   - `MCPChromeHTTPClient.call_tool` において、引数に `url` または `query` が含まれる場合は `MCP call_tool started: name=%s target_url=%s`（および完了時 `MCP call_tool finished: name=%s target_url=%s`）として安全にログ出力し、MCPブラウザナビゲーションや検索時の遷移先・追跡性を担保すること。
   - Webページ取得時（特にX等の動的サイト）において、`_cleanup_browser_text` / `_extract_browser_page` による本文抜粋処理時に、ページ内のUIノイズ（インプレッション数・エンゲージメント表示、UIアクションボタン文言、アクセシビリティツリー残骸等）を汎用的にストリップし、後続LLMでのハルシネーションを確実に遮断すること（BAN-139遵守）。
14. **数値＋単位の複合名詞保護、シミュレーション・人体影響検証疑問文のWeb調査検知、および調査思考ポリシー補強（項目92, 102）**:
   - `extract_named_term_candidates` において、「10万ボルト」「50mA」「100km/h」「5000兆円」のように数値や漢字桁・接頭辞が結合した名詞句を単一単位（「ボルト」等）に分解せず、複合語として最優先で抽出すること。単一の一般的な計量単位（ボルト、アンペア、ワット等）はストップワードに登録し、未知語候補への誤爆を防止すること（項目92）。
   - 「〜食らったらどうなる」「〜したらどうなる」「〜の影響」「致死量」「人体への影響」などのシミュレーション・客観的影響検証疑問文を `looks_like_simulation_or_impact_verification` により検出し、`fact_check_flag`, `research_request`, `needs_research` を正しくトリガーして `browser_search` で客観的知見を調査すること。また、トピック評価（`topic_opinion_inquiry`）による評判クエリへの横取り・誤検知を遮断すること（項目102）。
   - ツールカタログ（`ToolCatalogFormatter`）およびWeb検索ツール定義において、【調査思考ポリシー】として未知語・スラングだけでなく「数値や設定に基づく影響・被害・結果のシミュレーション・検証（例: 〜したらどうなる？ 人体への影響は？ 等）」についても推測で済ませず `search_web` を呼び出して客観的知見を調査するようガイドラインを明記すること。
15. **複合動詞によるファクトチェック誤爆防止、Bot名・人称代名詞・日常語のストップワード保護、およびルールマッチング観測ログ（項目128, 145）**:
   - `_FACT_CHECK_QUESTION_RE` において、「合ってる」の前が「付き」「話し」「居合」「持ち」「巡り」「重なり」「噛み」「食い」「助け」「譲り」「見合」「似合」等の複合動詞である場合は負の戻り読み（`(?<!付き)(?<!つき)...` 等）により除外し、「付き合ってるのかい？」「話し合ってるのか？」等の日常対話が `fact_check` を誤発火させる事態を確実に防止すること。
   - `_GENERIC_TERM_STOPWORDS` にBot一般呼称（「アシスタント」「AI」「ボット」「bot」）、人称代名詞・呼称（「貴様」「お前」「手前」「貴方」「自分」「相手」「味方」「敵」）、一般名詞・日常語（「恋人」「彼氏」「彼女」「今恋人」「友達」「今」「記憶」「出来」）を網羅的に登録し、未知語・スラング候補（`candidate_term` / `slang_or_unknown_trigger`）への誤爆を遮断すること。自身の名前・愛称・一人称（`BOT_ALIASES` / `BOT_FIRST_PERSON` / `OLLAMA_BOT_DISPLAY_NAME`）は `get_generic_term_stopwords()` により動的に合流させ、固定ハードコードによる他キャラ運用時の誤動作を防止すること（項目128, 145, 174）。
   - `_PREFERENCE_OR_OPINION_MARKERS` に日常の交際・人間関係表現（「付き合っ」「付きあい」「付き合い」「恋人」「彼氏」「彼女」「仲良し」「仲が」）を追加し、対人関係雑談が会話文脈（`conversational_followup`）として正しく保護されること。
   - `detect_reply_research_rules` において、`log.info("[research-rules] Rule matching details: reasons=%r, candidate_term=%r, named_terms=%r, matched_fc_pattern=%r", ...)` の構造化観測ログを出力し、判定理由と一致パターンの追跡性を保証すること。
16. **日常行動・近況独白文の未知語トリガー抑止ガードおよび強調・誇張カタカナ接頭辞ストップワード追加（多重防御、項目128, 145）**:
   - `web_research/config.py` 内の `_COMMON_KATAKANA_STOPWORDS` に日常の誇張・ゲーム的表現・強調接頭辞（「ノーマル」「レア」「スーパーレア」「ウルトラ」「ウルトラレア」「ハイパー」「メガ」「マスター」「アルティメット」「エクストラ」「プレミアム」「シークレット」）を追加し、未知語・スラング候補（`slang_or_unknown_candidate`）への過剰検知を未然に遮断すること。
   - `looks_like_daily_action_or_monologue` により、「〜で焼く」「〜食べる」「〜買ってきた」「〜に行く」等の日常行動文や独白（質問表現 `?`, `？`, `何`, `なに`, `とは`, `教えて`, `知ってる` 等を含まない平文）を検出し、URLや明示的検索要求がない限り `has_slang_or_unknown_candidate` / `slang_or_unknown_trigger` / `needs_research` / `should_consult_model` を一括抑制する多重防御を配備すること。
17. **会話文脈の共起固有名詞（Context Co-occurrence）を活用したWeb調査クエリ構築、キャラ台詞パロディ構文（`〇〇「...」`）検知、およびWeb調査確実発火昇格（多重防御、項目23, 136, 174）**:
   - `_CHARACTER_DIALOGUE_QUOTE_RE` および `_has_character_dialogue_meme` により、`キャラ名「台詞」` のなりきり・パロディ構文を検出し、スピーカー名や鉤括弧内の固有名詞（特にカタカナ語や未知語）を抽出すること。
   - `detect_reply_research_rules` において、`_strip_context_speaker_and_meta_labels` を通した本文からのみ共起固有名詞抽出（`context_named_terms`）を行い、話者名プレフィックス、返信先注記、`Assistant` / `User` / `Bot` 等のロールラベル、`詠み手:` 行を除去した上で、最新発言の固有名詞と重複しない上位3語を保持すること。
   - `_GENERIC_TERM_STOPWORDS` に「何年」「何年か」「何年前」「何年か前」「何ヶ月」「何日」「何回」「何個」「何人」「交換」「配布」「保存」「詠み手」「Assistant」「User」「System」「Bot」を登録し、一般疑問語・システムラベルの未知語抽出を遮断すること。
   - 疑問符や明示的時事キーワードを伴わない過去の個人未消化行動報告（例: 「何年か前の〜まだ交換してないよ」等）では、「まだ」単体による `recency_flag` 誤発火を確実に抑止すること。
   - キャラ台詞ネタまたは未知のカタカナ固有名詞が2語以上かつ文脈に固有名詞が存在する場合、`needs_research = True`、`mode_res = "simple_search"` に昇格させ、`_build_context_enriched_query` により最新発言の固有名詞（最大3語）と文脈共起語（最大2語）を結合した検索クエリ（例: `'エニック シックスオー シュエン ナユタ'`）を構築して、作品・文脈の取り違えや知ったかぶり・ハルシネーションを根本遮断すること。
   - 戻り値辞書に `context_named_terms` および `has_character_dialogue_quote` を提供し、上流モジュールとの連携性を担保すること。日常雑談では過剰発火しない安全設計を維持すること。
18. **困りごと・意見募集（相談・解決策模索）の判定と解決策検索クエリ生成（BAN-168遵守）**:
   - `detect_consultation_or_problem_solving_inquiry` により、「〜してる人いない？」「どうすりゃいいんだ」「〜で困ってる」「代わりになる方法ない？」等の困りごと・意見募集（Consultation / Problem-Solving）を検出すること。
   - 体調や感情の単なる独白（「眠くてどうしよう」「疲れて途方に暮れてる」等）は具体名詞・相談マーカーの不在により誤判定を遮断すること。
   - 抽出された主要技術名詞・固有名詞に「代替」「対策」「方法」などの接尾語を適切に付与した解決策検索クエリ（例: `RSS フィード ソフト 自作 代替 方法`）を構築すること。
   - `looks_like_daily_action_or_monologue` の質問マーカーに相談・困りごとキーワードを登録し日常独白としての誤抑制を防止した上で、`detect_reply_research_rules` の `consultation_flag` / `hard_trigger` によりWeb調査を確実に発火させ、表面的な共感（自己投影ミラーリング）に終わらない具体的解決策を提示すること。
19. **Chrome MCP スクリーンショット取得および Vision モデル（Qwen3-VL-8B）画面解析と即時 VRAM 解放規約（BAN-170, BAN-15）**:
   - `chrome_screenshot` ツールにおいて、`url` または既存 `tabId` を受け取り Playwright による高画質 JPEG スクリーンショット（Base64）を取得すること。
   - `describe=True` 指定時は、`OLLAMA_VISION_MODEL`（既定: `qwen3-vl:8b`）に対して `call_ollama(think=False)` で客観的画面説明・文字起こしを実行すること。
   - 推論終了後は `finally` 節で必ず `release_ollama_model(target_model, timeout_sec=5.0)` を呼び出し、VRAM を即時解放すること（BAN-170）。
   - `describe=False` の場合は Vision モデルのロード・呼び出しおよび解放処理をスキップし、Playwright スクリーンショットのみを実行する高速軽量動作を維持すること。
20. **画像検索（search_image）ツール連携と画像コンテキスト検知・リサーチディスパッチ統合（多重防御、BAN-145, BAN-170）**:
   - `search_image` ツールにおいて、画像URL（`image_url`）を受け取り専用逆画像検索API（SauceNAO / trace.moe）並行呼び出しおよび自前ビジョン検証による高精度特定を実施すること。
   - `image_url` が省略された場合でも、直前の会話や添付ファイル（Discord CDN URL、画像拡張子URL、context 内の `attachments` 等）から `extract_image_url_from_context` により自動解決すること。画像URLが特定できずキーワードがある場合はWeb検索へ安全にフォールバックすること。
   - `detect_reply_research_rules` において、「これ誰？」「このキャラ誰？」「誰これ」「この人誰？」「何の画像？」「画像検索」「元ネタ」「出典教えて」等の質問を検知し、文脈内に添付画像、画像解析内容、`[画像]`、または画像URLが存在する場合に `image_search_flag = True`, `needs_research = True`, `mode = "image_search"` を自動解決すること。画像コンテキストがない日常雑談では誤発火させないこと。
   - `resolve_research_mode` において `mode="image_search"` が指定された場合、およびルール判定で `image_search` が解決された場合に、画像URLが含まれていても `browser_read_url` に誤降格させず確実に `"image_search"` を維持・返却すること。
   - `research_dispatch` において `image_search` モードハンドラー `_image_search_dispatch` を配備し、`ImageSearchToolAdapter.search_image_unified` を実行して統一リサーチ結果形式（`used_web=True`, `mode="image_search"`, ソース情報・正規化候補リスト）で返却すること。対象画像URLが特定できない場合は `error="no_image_url"` で安全に早期リターンすること。
   - `register_builtin_tools` において `enable_image_search: bool = True` をオプショナル引数として配備し、既存コードを壊さない後方互換設計を死守すること。
21. **逆画像検索におけるGoogle Lensスクレイピング廃止と専用API・自前ビジョン検証への移行（項目114, 139, 1717）**:
   - Google Lens の Chrome MCP スクレイピング（`chrome_navigate`, `_format_lens_result`, `_is_lens_error_or_wall`）および画像URLファイル名によるWeb検索フォールバック（`_clean_fallback_query`）を全廃し、Bot対策やログイン壁・ハルシネーションを根本排除すること。
   - 構造化JSONを返す SauceNAO（イラスト・二次元画像）および trace.moe（アニメ映像シーン）を並行呼び出しし、共通正規化スキーマ（title, creator, source_url, similarity, thumbnail_url, extra, verdict, confidence, reason, verified）に統一すること。
   - trace.moe API呼び出し時には `anilistInfo=1` パラメータを付与し、APIレスポンスの `anilist` が辞書（`title.native` 等）および整数（AniList ID）のいずれであっても安全にタイトルと出典URL（`https://anilist.co/anime/{id}`）を取り込むこと。
   - 候補判定においてタイトルが空文字列の場合は高類似度であっても `match` にせず `partial`（上限）とし、理由を「タイトル不明のため候補扱い」とすること。
   - `vision_verify` が提供され検証が有効な環境では、検証対象外（上位 N 件の外側）や検証結果未書き込みの候補に残っている `match` 判定をすべて `partial`（理由「検証対象外のため候補扱い」）に格下げし、未検証候補が特定結果になる経路を完全に遮断すること。各候補の検証成否は `verified: bool` で追跡すること。
   - `_build_result_text` において、`verified` が `False` の特定結果には判定理由の末尾に「（ビジョン未検証）」を付与し、検証設定が有効なのに `vision_verify` が未提供の場合は配線漏れ警告ログ（`vision_verify not provided by caller; verification skipped`）を出力すること。
   - 候補が全滅または特定不能な場合は「特定できませんでした」と正直に明記し、`vision_describe` からの手がかりを添え、断定的なハルシネーションを遮断すること。手動確認用リンクとして Lens URL を維持すること。
   - `adapters/image_search.py` および `web_research/dispatch.py` の画像検索処理フロー全体に `[IMAGE_SEARCH]` および `[IMAGE_SEARCH_DISPATCH]` の構造化観測ログを配置し、可観測性を徹底すること。
22. **文脈URL参照判定におけるSystem内部メモURL除外および日常質問誤検知防止（多重防御、BAN-28, BAN-55, BAN-136）**:
   - `_looks_like_context_url_reference` において、「どんな内容だった？」「何の内容？」「どういう内容？」「どんな中身？」「どんな話？」などの一般的な会話質問が、指示代名詞（「その」「これ」「あの」等）や明示的なURL/記事言及（「URL」「リンク」「記事」「ページ」「スレ」等）を伴わない限り文脈URL参照と判定されないようガードを配備すること。また、「内容」「中身」「本文」単体＋疑問符の場合も指示語がなければURL参照から除外すること。
   - `detect_reply_research_rules` において、`context` からURLを抽出する際、`System:` や `(内心のメモ:` を含む行を確実に除外した `clean_context_text` から `context_urls` を抽出すること。内部システムメモ内のURLがユーザーの言及対象として誤認され、消滅URLへのアクセスによる404エラーや目的外のWeb調査（`img_thread` 等）が誤発火する事態を根本遮断すること。
23. **動的ブラウザ対象サイト判定への may.2chan.net 追加およびふたばスレッド先頭URL抽出の保証（多重防御）**:
   - `web_research/config.py` の `_is_dynamic_browser_site` において、動的ブラウザアクセス対象ホスト（`default_hosts`）に `x.com`, `twitter.com`, `img.2chan.net` に加え `may.2chan.net` を登録し、ふたば各板スレッドへの動的ブラウザアクセスを保証すること。
   - `web_research/helpers.py` の `detect_reply_research_rules` における `img_thread_flag` 分岐において、`img_helper._extract_img_thread_urls_full` が未実装のフォールバック時であっても `img.2chan.net` と `may.2chan.net` の両ドメインを対象にスレッドURLを走査・先頭抽出して `query` に設定すること。
24. **未知語候補の重複カウント防止、日常口語カタカナ語除外、および文脈固有名詞からの話者名除外規約（多重防御、項目128, 145, BAN-163）**:
   - `detect_reply_research_rules` において、未知語候補は重複を除いてから数えること（`candidate_term` と `named_terms` の二重計上禁止）。`raw_term_candidates` および `meaningful_unknown_katakana` を `list(dict.fromkeys(...))` により重複排除し、`Character_Dialogue_Or_Context_Entity_Research` の発動条件として「異なる未知カタカナ語が2種類以上」であることを徹底すること。
   - `_COMMON_KATAKANA_STOPWORDS` に日常会話の口語・感情カタカナ表記（「ナイショ」「ヒミツ」「ホント」「ウソ」「ダメ」「ムリ」「イヤ」「スゴイ」「カワイイ」「キレイ」「ヤバイ」「マジ」「ヨロシク」「オネガイ」「ゴメン」「アリガトウ」）を登録し、未知語・スラング候補（`candidate_term` / `slang_or_unknown_trigger`）への誤爆を遮断すること。
   - 文脈固有名詞（`context_named_terms`）の抽出において、コンテキスト内の話者プレフィックス（`[HH:MM] 話者名:` 等）および本文中の呼びかけ（`〇〇さん` 等）から話者・相手呼称を集めて確実に除外し、対話相手名が文脈共起語やWeb検索クエリに混入する事態を防止すること。
25. **未知語ストップワード・愛称保護のConfig駆動・動的合算化（多重防御、項目174, BAN-128, BAN-145）**:
   - `web_research/config.py` の `_GENERIC_TERM_STOPWORDS` から特定キャラクター固有語（「コイト」「コイトフクマル」「福丸小糸」「小糸ちゃん」「小糸」「シャンクス」）のハードコードを削除し、汎用ストップワード（「アシスタント」「AI」「ボット」「bot」等）および一般語・人称代名詞のみを保持すること。
   - `web_research/helpers.py` に `get_generic_term_stopwords() -> set[str]` を配備し、`lib.config_utils.cfg` から現在稼働中のBot表示名（`OLLAMA_BOT_DISPLAY_NAME`）、一人称（`BOT_FIRST_PERSON`）、別名・愛称（`BOT_ALIASES`）を動的に合算して返すこと。
   - `web_research/helpers.py` 内の全ストップワード照合箇所（再検索主要語抽出、既知語キャッシュ登録、特殊未知語判定、好み質問抽出、カギ括弧抽出、固有名詞候補抽出、キャラ台詞パロディ検知、返信前リサーチルール判定）で `get_generic_term_stopwords()` を使用し、反復ループ外での事前合算取得を徹底すること。
26. **web.run 型バッチリサーチツールの仕様、ページレジストリ契約、および多重防御（BAN-1763）**:
   - `web_run`（`adapters/web_run.py`）は OpenAI Codex の `web.run` を参考に、1回のツール呼び出しに複数コマンド（`search_query`, `open`, `find`）を束ね、参照ID（検索結果 `s0`, ページ `p0` 等）および行番号付きでページ本文を返し、`response_length`（`short`/`medium`/`long`）で出力量を制御する。既存の `search_web`（`adapters/web_search.py`）は互換性維持のため一切変更しないこと。
   - `search_query` は最大4件までとし、超過分は切り捨ててログに残すこと。対話相手名誤検索ガード（User-First Resolution）を `search_web` と同様に適用し、対話相手名への誤爆検索を未然に遮断すること。
   - `open` は参照IDが `sN`（検索結果）なら URL または検索キャッシュ本文、`pN`（ページ）なら保持済み本文、URL 直指定なら `browser_read_url` ディスパッチで取得してページ登録すること。`lineno` 指定時は該当行を中心に前後を切り出して返すこと。
   - `find` は対象ページが未取得なら先に取得してから、`page_registry.find_in_page` による決定論的検索（NFKC正規化＋大文字小文字無視、最大20件）で該当行を返すこと。
   - 1コマンドの失敗（ディスパッチ例外・取得不可等）で全体を落とさず、該当コマンド欄にエラーとして明示し他のコマンド結果を返すこと。
   - ページレジストリ（`web_research/page_registry.py`）はプロセス内メモリのみに保持し（永続化なし、常駐タスクなし）、アクセス時に30分経過した期限切れスコープを自動掃除すること。スコープあたりページ20件・検索結果40件の上限（FIFO）および1ページ最大60,000字の切り詰めを徹底すること。
27. **調査ルールの未知語候補からの指示代名詞除外規約（多重防御）**:
   - 未知語候補の除外対象に指示代名詞を明示的に含める。カタカナ表記は `_COMMON_KATAKANA_STOPWORDS`、ひらがな表記はカナ折り畳み判定（`_is_demonstrative_term`）で、それぞれ決定的に除外する（「ドイツ」は国名と同形のためカタカナ表記では除外対象にせず、ひらがな表記の「どいつ」のみ折り畳み判定で除外する）。
   - 既知語キャッシュ（`_remember_known_terms_from_text` 等）への登録で代替しない。
28. **画像検索の候補重複排除・検証対象絞り込み・画像ダウンロード健全性確認（§49）**:
   - 画像検索（`search_image_unified`）の候補は、検証・表示の前に作品単位で重複排除する（`trace.moe` は `anilist_id`、無ければ正規化タイトル）。ビジョン検証の対象はステップ 3 で `partial` 以上とされた候補に限る。全て基準未満なら検証を省略し同定フォールバックへ進むこと（§49）。
   - 画像ダウンロードはマジックバイトで画像らしさを確認し、非画像は「取得失敗」として扱うこと。
29. **画像検索の切り分けログと衛生規約（§59）**:
   - 画像検索は切り分け可能性を必須とする。SauceNAO のスキップは WARNING、経路ごとの候補件数と段階集計は INFO、実行の最後には outcome と reason を含む結果サマリ行を必ず 1 行出す。ログに API キー・画像データ・署名つき URL の全文を含めてはならない（§59）。
30. **画像検索の同定フォールバック契約（`vision_describe` への base64 引き渡し）（§60）**:
   - `search_image_unified` の `vision_describe` は base64 の画像データを受け取る契約である。アダプタはステップ 5 で自前の取得処理により対象画像を base64 化してから渡し、取得失敗時は記述を呼ばない。URL を画像データの代わりに渡してはならない（§60）。
31. **検索クエリの話者名サニタイザ規約（§72）**:
   - 検索クエリの話者名サニタイザは、文脈行の実形式（`[HH:MM]` プレフィックスと `[>>…]` 返信注記）から話者名を抽出できなければならず、除去はトークン完全一致ではなく部分一致（敬称サフィックス付きの形を含む）で行うこと。生成モデルの誤りは前提とし、決定的フィルタで止める（§72）。
32. **検索クエリ話者名サニタイザの部分除去適用条件（§75）**:
   - `_sanitize_browser_search_queries` の `_clean_token` における部分一致除去は、除去後の残りが破棄規則（空、1文字以下、敬称・サフィックスのみ、停止語そのもの）に該当する場合にのみ採用し、残りが通常語になる場合は部分除去を行わず元のトークンをそのまま保持して話題語を巻き込まないこと（§75）。判定は残りが破棄規則に当たるかのみで行い、単語辞書や形態素解析は導入しない。
33. **ノイズドメイン追加（`support.google.com`）および本文・スニペット無しソースの除外規約（§92）**:
   - `web_research/config.py` の `_NOISE_DOMAINS` に `support.google.com` を追加し、Google サポート／フィードバックページをノイズドメインとして扱うこと（既存の `is_noise_domain` 判定ロジック自体は変更しない）。
   - `web_research/dispatch.py` の最終ソース組み立て箇所において、本文テキスト（`content_text` / `content_excerpt` / `content` / `body`）もスニペット（`snippet` / `description`）も持たないソース（タイトルと URL のみ）は調査結果として返さず除外し、`[web_research] dropped content-less source: url=%s` の INFO ログを残すこと。
   - 除外およびノイズ判定の結果、有効なソースが0件になった場合は、新しい返却形を作らず既存の「結果不十分」時と同じ返却形（`used_web=False`, `used_browser=False`, `summary=_NO_RESULTS_TEXT`, `sources=[]`, `confidence=0.0`）を返すこと。
34. **調査実行時点での既知語記録および短漢字一般名詞の未知語トリガー抑制規約（§95）**:
   - 調査を実行した語は結果の成否（空・ゴミ・読み取り失敗を含む）によらず、ディスパッチの調査実行入口（`research_dispatch` / `_orchestrate_browser_search` / `_simple_search_dispatch`）で `candidate_term`（無ければ確定クエリから抽出した主たる候補語）を即座に既知語キャッシュ（`_known_term_cache`）へ記録し、TTL内の短時間再発火を防止すること。
   - `detect_reply_research_rules` の未知語・スラング候補フィルタにおいて、全て漢字のみで3文字以下の一般名詞形状（「日本」「反応」「駄馬」「意味」等）は `slang_or_unknown_candidate`（`slang_or_unknown_trigger`）では発動させず、抑制時は INFO ログ `[research-rules] suppressed slang candidate: term=%r reason=common_kanji_shape` を出力すること。この抑制は `slang_or_unknown_trigger` のみに適用し、`unknown_term_flag`（明示的な「〜って何」質問）や他のルール理由（`recency`, `fact_check`, `topic_opinion` 等）、4文字以上の漢字語・カタカナ語・混合表記には影響させないこと。
35. **定義質問の文脈における短い混合表記語の抽出規約（§96）**:
   - `extract_explicit_research_term` において、既存の引用パターンおよび単一文字種パターン（ASCII・ひらがな・カタカナ・漢字）の後に評価するフォールバックとして、定義質問マーカー（`って何` / `ってなに` / `とは` / `とは何` / `とはなに` / `って誰` / `ってだれ` / `の意味`）の直前にある混合表記の連続（ひらがな・カタカナ・漢字・英字の2〜20文字、例: 「サ終」「エモい」「推し活」）も明示語として抽出すること。
   - 既存パターンで抽出できる場合は従来の結果を優先し、汎用ストップワード（`get_generic_term_stopwords()`）、好み質問の除外（`_PREFERENCE_PREFIX_RE` および「推し活」等の複合名詞を壊さない好み語除外）、科学表記・パズル除外のガードを同様に適用すること。通常文の候補抽出（`extract_named_term_candidates` や `config.py` の各 `_TERM_RE`）は緩和せず、§95 の過剰発動抑制を維持すること。
36. **結合漢字候補の一般名詞形状抑制規約（§99）**:
   - `detect_reply_research_rules` の未知語・スラング候補フィルタにおいて、全て漢字のみで長さ4〜6文字の候補のうち、末尾2〜3文字（かつ先頭部分が漢字1〜3文字）がユーザー発言中で助詞・話題マーカー（`って` / `は` / `が` / `を` / `の` / `に`）の直前に現れている場合（「今後日本」等、抽出の都合で漢字の連なりが結合した候補）は、一般名詞形状として `slang_or_unknown_candidate`（`slang_or_unknown_trigger`）から抑制すること。
   - 抑制時は INFO ログ `[research-rules] suppressed slang candidate: term=%r reason=merged_kanji_shape` を出力し、`extract_named_term_candidates` や `config.py` の各 `_TERM_RE`、§95 の短漢字形状抑制（`reason=common_kanji_shape`）、`unknown_term_flag`、および他ルール理由（`recency` 等）には影響させないこと。
37. **内蔵 Chrome MCP プロキシの接続契約と運用方針（§101）**:
   - Chrome MCP プロキシはリポジトリ内蔵（`chrome_mcp_server.py` → `mcp/chrome/server.py`、Playwright によるヘッドレス Chromium 自前起動、ポート `12306` 固定、拡張機能・ネイティブホスト・GUI 不要）で運用する。`server.py` 冒頭の `fastapi` / `uvicorn` / `playwright` 一括 import が欠けるとダミークラスで劣化起動し全リクエスト 500 になるため、3 パッケージとブラウザ実体の版一致・サービス再起動を徹底すること。
   - 接続契約（`WEB_RESEARCH_MCP_URL` 既定 `http://127.0.0.1:12306/mcp`、提供ツールと Bot 側除外設定、`/tmp/discord-ai-bot-chrome-mcp-session`、停止時挙動、ログイン非保持制限）、`POST initialize` 確認手順、障害復旧および systemd 運用手順は [`docs/chrome_mcp.md`](../../../docs/chrome_mcp.md) と [`deploy/chrome-mcp-proxy.service`](../../../deploy/chrome-mcp-proxy.service) に従うこと。
38. **「ことは」境界誤認防止・帰結確認質問抑制・クエリ文脈生文字列禁止規約（§105）**:
   - 定義マーカー「とは」「とは何」「とはなに」は、「…ことは」の文節境界を跨いで一致させないこと（直前文字が「こ」である一致を棄却して次の候補を探し、平仮名のみで「ってこ」で終わる断片を二重防御で除外する）。また `explanation_request` 判定でも「ことは」内部の「とは」を誤一致させないこと。
   - 帰結確認質問（「ってことは」「ということは」「って事は」＋疑問形＋文脈中の `named_terms` 再利用＋ハードトリガーなし）は `_looks_like_derivation_confirmation_question` で検出し、`conversational_followup` と同格に扱って調査トリガー・モデル相談を抑制する（`derivation_confirmation=True`・`[research-rules] suppressed derivation confirmation question` ログ）。
   - `_choose_query` はユーザー文から URL を除去した候補が空のとき文脈の生文字列を返さず、元テキストの URL または空文字を返すこと。`generate_refined_queries` も平仮名のみで「ってこ」を含む `core_noun` 時は空リストを返すこと。
39. **ASCII複合固有名詞のフレーズ抽出と占有スパンによる分解遮断規約（§107）**:
   - `web_research/helpers.py` において、`extract_named_term_candidates` の前にモジュールレベル正規表現 `_ASCII_PHRASE_RE`（先頭 `[A-Z][A-Za-z0-9]*`、後続1〜5個の `[A-Z][A-Za-z0-9]*` または小文字接続詞 `of|the|and`、末尾は大文字始まりトークン）を定義すること（`config.py` の `_ASCII_TERM_RE` や `generate_refined_queries` / `extract_core_noun_for_query_refinement` 本体は変更しない）。
   - `extract_named_term_candidates` では「1. 数値＋単位」パスの直後、「単一 ASCII／カタカナ／漢字語」パスの前に `_ASCII_PHRASE_RE` パスを配置し、`_normalize_candidate_term` 適用後に「空白分割で2トークン以上」「長さ3以上のトークンを1つ以上含む（`A B` 等の短語除外）」「`get_generic_term_stopwords()` に含まれない」候補のみを採用すること。
   - 採用したフレーズのスパンを `occupied_spans` へ登録し、後続の単一トークンパスによる分解抽出（`Grand`／`Theft`／`Auto` 等の個別追加）を遮断すること。これによりフレーズが単一トークンより前に並び、リファイン時の核名詞抽出でも複合固有名詞が先頭で選択される。
40. **Web検索エントリ取得の空結果フォールバック・多エンジン構成・チャレンジ画面エラー化規約（§112）**:
   - `_simple_search_dispatch`（`web_research/dispatch.py`）において、Chrome MCP 検索が例外を投げた場合だけでなく例外なく空リスト（0件）を返した場合も HTTP 直接検索フォールバック（`_search_web_entries_http`）へ進むこと（クエリリファイン時も同様）。全段（MCP・HTTP・リファイン後）で結果が空のまま終わる場合は `log.warning` で `"[web_research] all search tiers returned no entries"` とクエリを記録すること。
   - `_search_web_entries_http` は `DuckDuckGo Lite POST → DuckDuckGo HTML GET → Bing GET (https://www.bing.com/search?q={encoded}&setlang=ja) → Google GET` の多エンジン順で試行すること。Bing 結果は `_parse_bing_html` により `li.b_algo` 単位で `h2 a`（`bing.com/ck/a` の `u=a1<base64>` リダイレクトはデコードして実 URL 化）と `b_caption p` を抽出し、DuckDuckGo 応答が Bot 判定チャレンジ画面（`anomaly` フォームや `"bots use DuckDuckGo too"` 等）の場合は `log.warning` を記録して結果なしとして次エンジンへ進むこと。
   - `mcp/chrome/server.py` の `_search_with_browser` は `page.goto` 後に `await page.content()` を `_is_search_challenge_page(html)` で検査し、チャレンジ画面（`anomaly`、`"confirm this search was made by a human"` 等）の場合は空結果ではなく `RuntimeError("search engine challenge page")` を送出して上位層の HTTP フォールバックへ逃がすこと。
41. **Web調査の補助LLM（計画役・要約役）モデル解決の classifier 系統一規約（§140）**:
   - `web_research/dispatch.py` の補助 LLM（検索クエリ計画役・ブラウザ観察要約役）のモデル解決は `_resolve_utility_model()`（`OLLAMA_CLASSIFIER_MODEL` → `OLLAMA_UTILITY_MODEL` → `OLLAMA_MODEL` の順）を経由し、`OLLAMA_UTILITY_MODEL` を直接引かないこと。`OLLAMA_UTILITY_MODEL` の既定値に退役モデル名が残っていても 404 にならないための措置である。
42. **会話継続中のWeb調査（計画・要約）メインモデル寄せ規約（§159）**:
   - 調査のクエリ計画・ページ要約は、会話継続中は §133 のレジストリを見てメインで実行する（入替回避）。無効化は `WEB_RESEARCH_MAIN_WHEN_ACTIVE_ENABLED`（既定 True）。タイムアウト値は本規則の対象外。
43. **調査要約の劣化伝達（`summary_degraded`）規約（§160）**:
   - 調査結果 dict は `summary_degraded` を必ず含み、要約の fallback 代替時は `True` になる。`degraded` の要約に `confidence` の下限（`0.78`）は付けない。受け手はこのフラグで証拠の質を判断すること。
44. **web_research/helpers.py の helpers_parts への段階分割と未使用関数整理（§201）**:
   - `web_research/helpers.py` の純粋補助処理を `web_research/helpers_parts/` 配下の3モジュール（`url_and_domain.py`: 日時・URL除去・キーワード判定・HTMLクリーンアップ・URL/IP安全性・DNS解決・ノイズ/信頼ドメイン判定・ログイン壁フォールバック判定、`excerpt.py`: 用語正規化・クエリ語分割・文分割・語重み・簡易IDF・定型文判定・関連パッセージ抜粋抽出、`query_and_terms.py`: シミュレーション/ファクトチェック/画像検索/指示代名詞/数式/パズル/日常独白/挨拶/教示判定・既知語キャッシュ（`_known_term_cache`）・深掘り追従判定・文脈話者ラベル除去・クエリ構築・ルールトリガー集約/候補フィルタ補助群）へ段階分割し、`helpers.py` から全公開名・私的補助名（`_known_term_cache` 同一オブジェクト共有を含む）を再エクスポートして利用側および既存テストとの後方互換性を維持すること。また全リポジトリ0参照の `_split_text_chunks` は除去済みとする。
   - 循環参照を防止するため、`helpers_parts/*` から `web_research.helpers` をインポートしてはならない。
   - 既存テストの `mock.patch` 境界を保護するため、以下の4属性の呼出元は必ず `helpers.py` 本体に残留させること：
     1. `_is_safe_public_browser_url_resolved`（`_resolve_browser_host_addresses` patch 対応）
     2. `get_generic_term_stopwords` およびそれを呼ぶ語抽出・既知語登録系（`extract_named_term_candidates`, `extract_explicit_research_term`, `extract_quoted_terms`, `_remember_known_term`, `_remember_known_terms_from_text`, `_looks_like_specialized_unknown_term`, `_has_character_dialogue_meme`, `_looks_like_conversational_preference_followup`, `_looks_like_context_url_reference`）
     3. `extract_core_noun_for_query_refinement`, `generate_refined_queries`
     4. `detect_reply_research_rules`, `resolve_research_mode`, `classify_research_need`（`cfg_bool` patch 対応）
     （また `detect_deepdive_followup` は `_xcom`・`_img_helper`・`_DEEPDIVE_CACHE_TTL_SEC` を `helpers.py` 側のモジュールグローバルから引き渡す薄いラッパ経由で `query_and_terms.detect_deepdive_followup` へ委譲すること）。
   - 実稼働 LLM エンドポイントへの疎通確認用テストとして `tests/test_live_llm_tool_registry.py`（`@pytest.mark.live_llm` / `LIVE_LLM_TEST=1` ゲート付き、`mock_libs` 除外確認＋`_generate_browser_search_plan` / `_summarize_browser_observations` 実応答検証）を配備し、通常モックテスト時は自動スキップされる分離を維持すること。
45. **web_research/dispatch.py の dispatch_parts への段階分割と未使用関数整理（§203）**:
   - `web_research/dispatch.py` の純粋補助処理を `web_research/dispatch_parts/` 配下の3モジュール（`http_parsers.py`: DDG Lite / チャレンジ判定 / Bing HTML パーサ群、`source_ranking.py`: PDF判定 / ソース品質評価 / コンテンツ有無フィルタ / RRFランキング群、`query_planning.py`: 現在日時コンテキスト / 話者名クエリサニタイザ / 観察要約プロンプト構築 / 既知語キャッシュ記録群）へ段階分割し、`dispatch.py` から全移動シンボルおよび `_BingSearchHTMLParser` を再エクスポートして利用側との後方互換性を維持すること。
   - 循環参照を防止するため、`dispatch_parts/*` から `web_research.dispatch` をインポートしてはならない。また `mock.patch` 境界保護のため、`_search_web_entries_http`・`_generate_browser_search_plan`・`_summarize_browser_observations`・`_resolve_*_model`・`_read_url_with_browser`・`_orchestrate_browser_search`・各 `*_dispatch`・`research_dispatch` は `dispatch.py` 本体に残留させること。
   - 話者名サニタイザを AST 抽出するサブプロジェクト内単体テスト（`tests/test_query_speaker_sanitizer.py`, `tests/test_query_sanitizer_overtrim.py`）の参照先は `web_research/dispatch_parts/query_planning.py` に追随させ、`web_research/client.py` の完全未使用 `_browser_tool_rejection_reason` および `web_research/config.py` の完全未使用 `_x_search_url_template` は除去済みとする。
46. X プロキシドメインの正規化（§218〜§220）: vxtwitter.com 等の X 埋め込みプロキシは lib/text_utils.py の normalize_x_proxy_url で x.com へ読み替えてから処理する。新規の読み取り経路で URL を扱う場合はこの正規化を通すこと。プロキシ側ドメインを _TWITTER_HOSTS 等の認識セットへ直接追加しないこと（正規化に一元化する）。
47. リンク要約の DOM 抽出（§222）: fact_check のリンク要約は lib/dom_extract.py でメタ＋本文冒頭を取る。正規表現抽出は DOM が空を返した場合のフォールバックとしてのみ残す。
48. 歌詞パーサの DOM 化（§223）: singing_helpers の歌詞抽出は lib/dom_extract.py の DOM 探索を本線とし、正規表現実装はフォールバックとしてのみ残す。新しい歌詞サイト対応は候補セレクタの追加で対応し、正規表現パターンを増やさない。
49. ウェザーニュース抽出の DOM 化（§225）: weathernews_client の HTML 抽出は lib/dom_extract.py を使う。気象庁は公式 JSON API のため対象外。
50. Web 検索の MCP 統一（§227）: 検索は Chrome MCP を本線とし、HTTP 直接検索フォールバックは WEB_RESEARCH_HTTP_SEARCH_FALLBACK_ENABLED（既定 False）を有効化した場合のみ使う。フォールバックのコードは保険として残し、削除しない。
51. リンク取得のスタブ回復（§228）: _fetch_link_summary はメタが取れない場合に meta refresh を1回だけ追随する。build_link_summaries_from_text の失敗 URL が必要な呼び出し側は return_failures=True を使う。
52. X ステータス URL の読み取り（§244）: Web 調査のブラウザ読みで X のステータス URL は syndication 取得へ振り替え、失敗時のみブラウザへ戻す。未ログインのブラウザで x.com を直接開く経路を主経路にしない。

---

## 🛠️ コーディング規約と検証手順
- **型安全性**: Python 3.11+ 型アノテーションを完全に付与し、`mypy` エラー0件を死守すること。
- **検証コマンド**:
  ```bash
  # 本サブプロジェクトの単体テスト
  PYTHONPATH=mock_libs:. pytest tests/test_harness_tool_registry.py tests/test_harness_mcp.py tests/test_singing.py harness/agent/tool_registry/tests/test_singing_and_web_research.py harness/agent/tool_registry/tests/test_web_research_katakana_and_puzzle.py harness/agent/tool_registry/tests/test_image_search_adapter.py harness/agent/tool_registry/tests/test_image_search_dispatch.py harness/agent/tool_registry/tests/test_special_action_and_helpers.py harness/agent/tool_registry/tests/test_web_research_fact_check.py harness/agent/tool_registry/tests/test_web_search_partner_guard.py harness/agent/tool_registry/tests/test_browser_navigate_log_and_cleansing.py harness/agent/tool_registry/tests/test_web_research_simulation_and_number_unit.py harness/agent/tool_registry/tests/test_web_research_context_cooccurrence.py harness/agent/tool_registry/tests/test_chrome_mcp_screenshot.py harness/agent/tool_registry/tests/test_reply_research_rules.py harness/agent/tool_registry/tests/test_web_research.py harness/agent/tool_registry/tests/test_research_rule_dedup.py
  # 型検査
  PYTHONPATH=mock_libs:. mypy --config-file mypy.ini harness/agent/tool_registry
  ```

## 巨大ファイルへの新規コード追加禁止
- 100KB を超える .py ファイルへ、新しい関数・メソッド・クラスを追加しないこと。
- 新規コードは、同ディレクトリの兄弟モジュール（新規ファイル）、または既存の分割パッケージ（例: front/hutaba/client/img2channet_parts/）へ新設し、巨大ファイル側の変更は import と呼び出し箇所の最小限に留めること。
- 既存コードの小規模な修正（バグ修正・文言やパラメータの変更など）はこの限りではない。
- ファイルを新規作成した場合は、customize_for_github.py による公開エクスポートの対象に含まれているかを必ず確認すること（対象外だと公開側から静かに消える）。

## 🧪 実 LLM（Live LLM）疎通テストの必須化
- **モック単体テスト＋実 LLM テストの 2 層検証:** 従来のモック単体テスト（`PYTHONPATH=mock_libs:. pytest ...`）に加えて、Web 調査のクエリ計画・ページ要約・ツール呼び出しスキーマ・ゲーム補助等 LLM 応答に依存する変更を行った場合は、**実際の稼働 LLM エンドポイント（Ollama / `llama-server` / `llama_gateway`）へ実際に問い合わせる疎通テスト**を実施すること。
- **実行方法（`mock_libs` 外し＋実環境設定）:** `mock_libs/aiohttp` は実 HTTP 通信を `NotImplementedError` で遮断するため、実 LLM テスト時は `PYTHONPATH` から `mock_libs` を外して実環境の `aiohttp` を使用し、`.env` または環境変数（`OLLAMA_BASE_URL`, `OLLAMA_MODEL`, `OLLAMA_MIDDLE_MODEL`, `OLLAMA_CLASSIFIER_MODEL`, `OLLAMA_USE_OPENAI_API` 等。`config_test` のダミーモデル名は使わない）で実稼働モデルへ接続すること。
- **既存モックテストとの分離:** 実 LLM へ接続する pytest テストを追加する場合は、既存のモック単体テストやオフライン環境を壊さないよう、環境変数ゲート（`LIVE_LLM_TEST=1`）または `@pytest.mark.live_llm` で分離すること（例: `PYTHONPATH=. LIVE_LLM_TEST=1 pytest -v -m live_llm ...`）。
- **外部投稿・本番データ保護の厳守:** 実通信の対象は LLM 推論エンドポイント（および必要に応じた読み取り専用検証）に限定し、**Discord・ふたば・X への実投稿や本番 DB・本番設定ファイル（`config_*.py`）の書き換えは絶対に行わないこと**。
- **接続不可時の誠実な報告:** 実 LLM サーバが停止中・到達不可・タイムアウト等で問い合わせできなかった場合は、モックテストの結果だけで完了とみなさず、実 LLM 疎通テストが未実施／失敗した事実と接続先・エラー内容を必ず明示報告すること。

