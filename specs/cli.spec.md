# monomi CLI 仕様

monomi を実装・レビューする開発者と、monomi を使うコーディングエージェントに向けて、コマンドの呼び出し方と共通の振る舞いを定める。各仕様は、条件ごとに外部から観測できる結果と、本文で指定した実現方法を定める。それ以外の実現方法は実装に委ねる。

`monomi`（短縮 alias `sweb`）または `uvx monomi` で実行する。

usage:

```
usage: monomi search "<query>" [--lang <code>] [--json]
       monomi fetch <url> [--format <format>] [--no-adapters] [--cookies <file>]
       monomi crawl <url> [--format <format>] [--output-dir <dir>] [--depth <n>] [--external-depth <n>] [--internal-host-regex <pattern>] [--include-url-regex <pattern>] [--exclude-url-regex <pattern>] [--limit <n>] [--respect-robots] [--concurrency <n>] [--interval <sec>]
       monomi display show
       monomi display hide
       monomi server start [--port <port>]
       monomi server stop [--port <port>]
       monomi server restart [--port <port>]
       monomi browse [<args>...]
       monomi skill <dir>
       monomi mcp
       monomi setup
```

## 用途別の仕様

- [search](search.spec.md)：ロボット検出を受けにくいブラウザ（Camoucat）で複数の検索エンジンを使う。
- [fetch](fetch.spec.md)：指定した URL のページ本文やサイト別の情報を取得する。
- [crawl](crawl.spec.md)：起点からリンクをたどり、リンク先 URL を収集する。訪問ページの内容も取得・保存できる。
- [display](display.spec.md)：ブラウザの画面共有を開始・終了する。
- [server](server.spec.md)：常駐ブラウザを公開する Playwright server を起動・停止・再起動する。
- [browse](browse.spec.md)：常駐ブラウザを Playwright で操作する。
- [skill](skill.spec.md)：ブラウザ操作スキルを取得する。
- [mcp](mcp.spec.md)：MCP クライアントから検索・取得・巡回・ブラウザ操作を行い、スキルを取得する。
- [setup](setup.spec.md)：Camoucat 本体と Linux の共有ライブラリを導入する。

ブラウザを使う処理には [常駐ブラウザの仕様](browser.spec.md) を、`fetch` と `crawl` には [ページ処理](page-processing.spec.md) を適用する。

`search`・`fetch`・`crawl` の共通規定は、CLI のコマンドと MCP のツール呼び出しの両方に適用する。

## 固定する方式

| 項目 | 方式 |
| --- | --- |
| 実装と配布 | Python で実装し、`uv` と `pyproject.toml` で管理されるパッケージとして配布する。`requires-python = ">=3.12,<3.15"` とし、`uvx monomi` で実行できる。wheel と sdist の両方に `LICENSE` を同梱する |
| CLI の起動 | サブコマンド固有の処理は引数の解析後に必要なものだけを import する。monomi 自身のヘルプの表示には読み込まない |
| 依存の制約 | 検索エンジンや取得対象のサイトの API キー、Go の runtime、利用者による server の事前起動を必要としない |

## 出力先と終了コード

この節は [`monomi browse`](browse.spec.md) 以外のコマンドに適用する。`browse` の引数・出力・終了コードは同コマンドの仕様に従う。下表はプロセス単位の成功・失敗を定める。`mcp` のツール呼び出し単位の成功・失敗は [MCP の仕様](mcp.spec.md) に従う。

| 条件 | 結果 |
| --- | --- |
| 成功 | 結果（Markdown、JSON、ws エンドポイント、VNC の接続先）だけを stdout へ出力し、終了コード 0 で終わる。各サブコマンドの表に stdout への出力が無いときは、stdout には何も出さない |
| 失敗 | エラーの内容を 1行の stderr へ出力し、stdout には何も出さず、終了コード 1 で終わる |
| 進捗や警告（Camoucat 本体のダウンロード、ブラウザの起動ログなど） | stderr へ出力する。stdout には出さない |
| 引数が `--help` だけ | 冒頭の usage を stdout へ出力し、終了コード 0 で終わる |
| 引数がない、未知のサブコマンドを渡した、未知のフラグを渡した、必須引数が不足しているか `<query>` が空文字列である、サブコマンドに余分な位置引数を渡した、値を要求するフラグの値が無い、`--port` の値が 1〜65535 の整数でない、`display` の action が `show` か `hide` の 1つでない、`server` の action が `start`、`stop`、`restart` のいずれか 1つでない | 該当する usage を stderr へ出力し、終了コード 1 で終了する。引数がないときと未知のサブコマンドのときは usage 全体を、それ以外の条件では該当する usage 行（`server` では `server` の 3行、`display` では `display` の 2行）を出力する。usage の 1行目は `usage: ` で始め、2行目以降は 7つの空白で始める |
| `search`・`fetch`・`crawl`・`mcp`・`setup` の実行中に SIGINT / SIGTERM / SIGHUP を受け取った | 処理を中止する。CLI と MCP の `search`・`fetch`・`crawl` は自分が使ったブラウザコンテキストと常駐ブラウザへの接続を閉じて枠を放す。MCP の `browse` は [MCP のブラウザの運用](mcp.spec.md#ブラウザの運用) の中止時の規定に従う。終了コードは SIGINT なら 130、SIGHUP なら 129、SIGTERM なら 143 とする |

stdout と stderr は UTF-8 で出力する。OS の locale の設定によらない。

値を要求するフラグの直後の引数は `--` 始まりかどうかを検査せず、そのまま値として使う。
