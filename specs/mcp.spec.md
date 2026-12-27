# `monomi mcp`

開発者と利用者に向けて、MCP セッション、スキルの配布、ツールの入出力と中止条件を定める。本文で指定した方式以外は実装に委ねる。

MCP クライアントから `search`、`fetch`、`crawl`、`browse` を使い、ブラウザ操作スキルを取得するための MCP サーバーを、stdio transport で foreground で動かす。`browse` はコード実行、ホストのファイル操作、インストール、他のセッションの終了も可能なため、CLI と同じ権限を委ねられるクライアントだけに接続する。

## 固定する方式

| 項目 | 方式 |
| --- | --- |
| MCP | 公式の Python MCP SDK（パッケージ `mcp`）を使う。transport はローカルの stdio とする。検索・取得・巡回は CLI の `search` / `fetch` / `crawl` と同じ処理を共有する |

## 前提と依存

- `mcp` は、MCP クライアントが `monomi mcp` を stdio のサーバーコマンド（`command` が `monomi`、`args` が `["mcp"]`）として起動することを前提とする。クライアント側のツール呼び出しの待機上限は、呼び出すツールに適用されるサーバー側の呼び出し全体の上限（「タイムアウト」の `mcp` の行。`crawl` では `timeout` で指定した秒数）より長くする

state directory は [常駐ブラウザの用語](browser.spec.md#用語) に従う。

## タイムアウト

| 対象 | 上限 |
| --- | --- |
| `mcp` の `crawl` 以外のツール呼び出し全体（枠の空き待ち、Camoucat 本体の導入、ブラウザの起動、フォールバック、再試行を含む） | 300秒 |
| `mcp` の `crawl` のツール呼び出し全体（枠の空き待ち、Camoucat 本体の導入、ブラウザの起動、巡回を含む） | `timeout` で指定した秒数。省略時は 3,600秒。上限なし |

## セッション

- クライアントが `monomi mcp` を子プロセスとして起動し、UTF-8 の改行区切り JSON-RPC メッセージを stdin / stdout で交換する。stdout は MCP メッセージ専用とし、診断・Camoucat 本体のダウンロードログ・ブラウザの起動ログは stderr へ出す
- サーバー識別名は `monomi` とし、`tools/list` で `search`、`fetch`、`crawl`、`browse` を返す。`browse` の説明には CLI と同じ権限が必要なことを含める。`initialize` と `tools/list` には、ブラウザの起動やダウンロードを待たずに応答する
- stdin の EOF を受けたら、受付を終え、枠の空き待ちと処理中の呼び出しをすべて中止し、終了コード 0 で終了する。SIGINT / SIGTERM / SIGHUP を受けたときは同じく中止し、[CLI の出力先と終了コード](cli.spec.md#出力先と終了コード) の終了コードで終了する
- ツール呼び出し単位のエラーで MCP セッションは閉じない

## Skills over MCP

`server/discover` で `resources` と `io.modelcontextprotocol/skills` 拡張を宣言する。スキルの取得にはツール呼び出しを使わない。

| リクエスト | 結果 |
| --- | --- |
| `skills/list` | `monomi-browse` の名前、説明、`SKILL.md` の URI、参照資料を含むファイル情報を返す |
| `skills/get` に `SKILL.md` の URI を指定 | 一覧と同じスキル情報を返す |
| `resources/read` にスキル内のファイルの URI を指定 | [操作例の変換](skill.spec.md#操作例の変換) に従った MCP 版の該当ファイルを返す |
| `skills/get` または `resources/read` に未知の URI を指定 | MCP エラーを返す。ホスト上の任意のファイルは読み出せない |

## ブラウザの運用

同じ MCP セッション内でもツール呼び出しを並行して処理する。`search`・`fetch`・`crawl` がブラウザを使うときは [常駐ブラウザの利用](browser.spec.md#常駐ブラウザの利用) に従う。`search` では切断で失敗した engine だけを [engine ごとの試行](search.spec.md#engine-ごとの試行) に従って再試行する。

`browse` は MCP サーバーの作業ディレクトリで [`monomi browse`](browse.spec.md) と同じ動作をする。`args` の各要素をシェルを介さずに引数として渡す。全コマンドとオプションを利用でき、セッション名とタブの扱いは内蔵 CLI に従う。MCP の stdin は CLI に渡さない。

| 条件・操作 | 結果 |
| --- | --- |
| `open` で開いたセッションを別の呼び出しで指定する | 検索・取得・巡回の枠を使わず、同じページで操作を続けられる。呼び出しの間に [画面共有](display.spec.md) の手動操作もできる |
| セッションが失われた状態で操作する | CLI の結果を返す。MCP は再接続や操作の再試行をしない |
| 呼び出しを中止する、または MCP が終了する | 実行中の該当 CLI コマンドを停止する。MCP はセッションを自動で閉じず、常駐ブラウザも停止しない |

## ツールの入力

| ツール | `inputSchema` | ツール実行前の検証 |
| --- | --- | --- |
| `search` | `query`（必須、文字列）、`lang`（任意、文字列） | `query` が空白だけではない |
| `fetch` | `url`（必須、文字列）、`format`（任意、文字列）、`noAdapters`（任意、真偽値、既定は `false`）、`cookies`（任意、文字列） | 前後の空白を除いた `url` が `http:` または `https:` の絶対 URL。`cookies` を指定した場合は、下記のファイル名・読み取り範囲と [Cookie ファイル](fetch.spec.md#cookie-ファイル) の形式を満たす |
| `crawl` | `url`（必須、文字列）、`format`（任意、文字列）、`outputDir`（任意、文字列）、`depth`（任意、整数）、`externalDepth`（任意、整数）、`internalHostRegex`（任意、文字列）、`includeUrlRegex`（任意、文字列）、`excludeUrlRegex`（任意、文字列）、`limit`（任意、整数）、`respectRobots`（任意、真偽値）、`concurrency`（任意、整数）、`interval`（任意、数値）、`timeout`（任意、整数） | 前後の空白を除いた `url` が `http:` または `https:` の絶対 URL。`depth`・`externalDepth`・`limit`・`timeout` は 1 以上の整数。`concurrency` は 1〜4 の整数。`interval` は 0 以上の数値。`internalHostRegex`・`includeUrlRegex`・`excludeUrlRegex` は Python の正規表現として解釈できる |
| `browse` | `args`（必須、文字列の配列。空配列も可） | 各要素に NUL 文字を含まない。コマンドとオプションの検証は CLI が行う |

`inputSchema` はいずれも `type: "object"` で、表に無いプロパティは受け付けない。`lang` は CLI の [`--lang`](search.spec.md#--lang-の対応表) と同じ意味とする。`format` は同じコマンドの [`--format`](page-processing.spec.md#fetch-と-crawl-の出力形式) と同じ値と既定値を使う。`crawl` の `depth`・`externalDepth`・`internalHostRegex`・`includeUrlRegex`・`excludeUrlRegex`・`limit`・`concurrency`・`interval` は、[CLI の入力と範囲](crawl.spec.md#入力と範囲) の `--depth`・`--external-depth`・`--internal-host-regex`・`--include-url-regex`・`--exclude-url-regex`・`--limit`・`--concurrency`・`--interval` と同じ意味と既定値とする。`respectRobots` は `true` のときだけ CLI の `--respect-robots` に相当し、既定は `false` とする。`timeout` は「タイムアウト」の `mcp` の `crawl` の行の上限を秒数で指定する。

`cookies` には、MCP サーバーの環境変数 `MONOMI_COOKIES_DIR` が指すディレクトリ直下のファイル名だけを指定できる。環境変数が未設定または空文字列なら、state directory 直下の `cookies` ディレクトリを使う。指定したディレクトリやファイルが存在しない場合、別の場所は探さない。`cookies` を省略した呼び出しでは、Cookie ファイルを読み込まない。

空の名前、`.`、`..`、絶対パス、ディレクトリを含むパスは受け付けない。シンボリックリンクなどを介してディレクトリ外のファイルを読み取らない。指定範囲内の通常ファイルと確認できない場合は、ブラウザを起動せず `cookies` のツールエラーを返す。

`crawl` の `outputDir` は CLI の `--output-dir` に対応し、state directory の `crawl` 直下のディレクトリ名だけを受け付ける。空文字列、`.`、`..`、絶対パス、階層を含む名前、`links` との併用は入力エラーとする。シンボリックリンクなどを介して専用ディレクトリ外へ書き込まない。

## ツールの出力

`search` ツールの検索、`fetch` ツールの取得、`crawl` ツールの巡回は、CLI の [`search`](search.spec.md) / [`fetch`](fetch.spec.md) / [`crawl`](crawl.spec.md) と同じ規定（全 engine の並列試行と統合、challenge / captcha の再試行、経路の選択、`robots.txt` による制限、収集と訪問、並列訪問と要求間隔、リダイレクト・自動遷移と失敗、タイムアウト、出力の形式）に従う。この3ツールは CLI の stdout / stderr や終了コードをツールの応答へ流用しない。

| ツール | `structuredContent` と `outputSchema` | `content` |
| --- | --- | --- |
| `search` | CLI の `--json` と同じオブジェクト。`query`・`engines`・`tookMs`・`results` は必須、`errors` は任意とする。`outputSchema` は各結果の必須フィールドを含めてこの形を定義する | CLI の `--json` が無いときと同じ Markdown の `type: "text"` のブロック 1個 |
| `fetch` | CLI の `fetch` と同じオブジェクト。`url`・`backend`・`body`・`tookMs` は必須とし、`title` と `fallbacks` は任意とする。`outputSchema` はこの形を定義する | `structuredContent` と同じオブジェクトを JSON で表した `type: "text"` のブロック 1個 |
| `crawl` | CLI の `crawl` と同じオブジェクトに、時間切れで終わったときだけ `timedOut: true` を加える。`links` と各リンクの 3項目は必須とし、`format` が `links` 以外では `pages` も必須とする。`outputSchema` はこの形を定義する | `structuredContent` と同じオブジェクトを JSON で表した `type: "text"` のブロック 1個 |
| `browse` | CLI の `stdout`・`stderr`（文字列）と `exitCode`（整数）を必須とする | stdout をテキストブロック 1個で返す。stderr が空でなければ続けて別のテキストブロックで返す |

`browse` は CLI の終了コード 0 を成功とする。CLI が出力内で操作の失敗を報告した場合も、その内容をそのまま返す。スナップショットや画像の出力先は CLI に従う。

## エラーとタイムアウト

| 条件・状態 | 結果 |
| --- | --- |
| 未知のツール、または `tools/call` のメッセージ自体が不正 | JSON-RPC のエラーで返す。ブラウザは起動しない |
| 既知のツールに不正な引数を渡した | ツールエラーで、修正すべき引数を返す。ブラウザは起動しない |
| `browse` の CLI を起動できない | ツールエラーで起動失敗の理由を返す |
| `browse` の CLI の終了コードが 0 以外 | ツールエラーのテキストに終了コードと stdout・stderr の内容を区別して返す |
| `search` の全 engine が失敗した | ツールエラーで、CLI の `Search failed:` の行と同じ内容を返す |
| `fetch` が失敗した | ツールエラーで、CLI の `Fetch failed:` の行と同じ内容を返す |
| `search` の再試行に必要な常駐ブラウザへの再接続に失敗した | 該当する engine だけの失敗として扱う。理由はタイムアウトなら `timeout`、それ以外なら `error: <メッセージ>` とする。成功済みの結果は維持する |
| `crawl` 以外のツールで、サーバー側の呼び出し全体の上限（300 秒）に達した | ツールエラーで、呼び出し全体の `timeout` を返す。新しい試行は開始せず、処理を中止する。`search`・`fetch` は呼び出しが使っているブラウザコンテキストを閉じる |
| `crawl` の保存に失敗した | ツールエラーで保存先と理由を返す。保存済みのファイルは残す |
| `crawl` の起点の訪問が失敗した | ツールエラーで、CLI が起点の失敗で stderr に出すエラーと同じ内容を返す。結果は返さない |
| `crawl` の `timeout` の上限に達した | `robots.txt` の取得中や `Crawl-delay`・`interval` の待機中も、ツールエラーにせず `timedOut: true` を付けて途中結果を返す。`links` にはその時点までに収集したリンクを含める。`respectRobots` が `true` なら許可の確認が済んだリンクに限る。`format` が `links` 以外では、取得または保存を終えたページを `pages` に含める。呼び出しが使っているブラウザコンテキストを閉じる |
| 枠の空き待ち、または処理中の呼び出しへの `notifications/cancelled` を受けた | 該当する呼び出しを中止する。`search`・`fetch`・`crawl` はその呼び出しが使っているブラウザコンテキストを閉じる。応答を送る前に中断を受けた呼び出しには結果を返さない。ほかの呼び出しや MCP セッションは閉じない |

ツールエラーは、`isError: true` と理由を記載した `content` のテキストブロック 1個で返し、`structuredContent` は付けない。

呼び出し全体の上限は、有効な呼び出しを受け付けた時点から結果を確定するまでを測り、枠の空きを待つ時間、Camoucat 本体の初回の導入、ブラウザの起動、検索の並列試行と統合、検索と取得の再試行、巡回を含む。`crawl` 以外のツールの上限は 300 秒で、各コマンドの仕様で定めた段階ごとの上限に先に達したときは CLI の規定に従って再試行できる。呼び出し全体の上限では再試行しない。
