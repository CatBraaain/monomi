# stealthserp CLI spec

コマンド `stealthserp` の仕様。サブコマンド `search` / `fetch` / `serve` を持ち、人間とコーディングエージェントが、ロボット検出を受けにくいブラウザ（Camoufox）経由の Web 検索、ページ本文の取得、そのブラウザの Playwright server の公開をコマンドラインから行うための CLI。npm パッケージとして配布し、`stealthserp` または `npx stealthserp` で実行する。

usage:

```
usage: stealthserp search "<query>" [--engine <name>] [--json]
       stealthserp fetch <url>
       stealthserp serve [--port <port>] [--playwright-core <path>]
       stealthserp serve start [--port <port>] [--playwright-core <path>]
       stealthserp serve stop [--port <port>]
```

## 記載粒度

この仕様書は、対象の条件ごとに外部から観測できる結果を一意に定める。実現方法は実装に委ねる。「固定する方式」に挙げた方式は合意済みの制約であり、実装もそれに従う。

## 固定する方式

| 項目 | 方式 |
| --- | --- |
| 実装と配布 | TypeScript で実装し、npm パッケージとして配布する。Node.js 22.15 以上で動く |
| 依存の制約 | 検索エンジンや取得対象のサイトの API キー、Python・Go の runtime、別に起動する server process を必要としない |
| ブラウザ | Camoufox。fingerprint の生成とブラウザ本体の導入は公式 launcher（npm `camoufox`）の API を使う。`search` と `fetch` は、公式 launcher が要求する `playwright-core`（1.63 未満）を stealthserp の依存として持ち、それでブラウザを起動する。ブラウザ本体の位置は、cache directory に `camoufox-bin` があればそれ（symlink ならその解決先）を公式 launcher へ渡し、無ければ公式 launcher が解決する。環境変数 `CAMOUFOX_EXECUTABLE_PATH` があればそれを最優先する |
| Linux の仮想ディスプレイ | stealthserp が `Xvfb` を明示ディスプレイ番号で起動し、ブラウザはそのディスプレイへ headed で起動する。公式 launcher の `headless: "virtual"` は、`/tmp/.X11-unix` が読み取り専用の環境（WSLg 等）で `Xvfb -displayfd` が失敗するため使わない |
| `serve` の server 起動 | 接続元の playwright-cli が使う `playwright-core` で Playwright server を起動する。公式 launcher の `launchServer()` が起動する server は `playwright-core` 1.63 未満で動き、バージョンが異なるクライアントの ws 接続を拒否する（1.62 の server に 1.64 のクライアントが接続すると 428 で拒否される）ため使わない |
| 本文抽出 | npm `trafilatura` の `extract()` に HTML 文字列を渡し、Markdown を得る |
| SERP parser | openserp は `karust/openserp` の commit `0f9eefd2691b47e5e77a8251aa8256b36ce869b2` とする。その Google・DuckDuckGo・Bing の parser を、cheerio を使って TypeScript に移植する。移植したソースファイルには openserp の著作権表示を残す |
| playwright-cli への接続 | `serve` が公開する ws エンドポイントを、playwright-cli は config（`.playwright/cli.config.json`）の `browser.remoteEndpoint` に指定して接続する |

## 前提と依存

- Camoufox 本体は、公式 launcher が OS 既定の cache directory（Linux では `~/.cache/camoufox`）へ置く。ブラウザ本体が無いときは、`search` / `fetch` / `serve` の初回起動時に公式 launcher がダウンロードする（約 1.2 GB）。この導入には、公式 launcher による download・検証・展開を含む
- Linux では、Camoufox の起動に GTK3・Pango・NSS・dbus・ALSA と X 系（`libXcomposite`・`libXdamage`・`libXrandr`）の共有ライブラリが要る

## 用語

- engine: 検索ページの種類。`google`（Google）、`duck`（DuckDuckGo）、`bing`（Bing）の 3 つ
- 試行: `search` では 1つの engine について、`fetch` では対象ページについて、新しいブラウザコンテキストでページを開き、解析までを行う一連の処理
- challenge / captcha ページ: 「challenge / captcha の検出」の条件に一致するページ
- ws エンドポイント: `serve` が公開する Playwright server の接続先 URL

## 共通の振る舞い

### ブラウザの表示モード

| 条件 | 表示モード |
| --- | --- |
| Linux で `Xvfb` がある | 仮想ディスプレイ。stealthserp が `Xvfb` を空きのディスプレイ番号で起動し、そのディスプレイへ headed でブラウザを起動する。同時に複数起動してもディスプレイ番号が衝突しない番号を選ぶ |
| Linux で `Xvfb` が無い | headless |
| macOS・Windows | headless |

いずれのモードでも、画面にブラウザのウィンドウを表示しない。`search` と `fetch` はコマンドごとに 1つブラウザを起動し、試行ごとに新しいブラウザコンテキストを使う。コマンドの終了時に、成否にかかわらずブラウザと `Xvfb` を閉じる。閉じたことを確認できなかったときは、その旨を stderr の警告として出力する。stdout と終了コードは変えない。

### タイムアウト

| 対象 | 上限 |
| --- | --- |
| ブラウザの起動（Camoufox 本体の導入を除く） | 60秒 |
| 検索ページ・取得対象ページの open（`DOMContentLoaded` まで） | 30秒 |
| 検索結果または challenge / captcha の出現待ち | 5秒（250ms 間隔で検査） |
| `fetch` の `load` 待ちと `networkidle` 待ち | 各 5秒 |
| `serve stop` の、終了を要求してからのプロセスの終了待ち | 10秒 |
| `serve stop` の、強制終了してからのプロセスの終了待ち | 2秒 |

### challenge / captcha の検出

ページが次の条件のいずれかに一致するとき、そのページを challenge / captcha ページとする。HTML との照合は大文字小文字を区別しない。「HTML のテキスト」は script 要素と style 要素を除いたページの文字列を指す。`search` は対象 engine の条件と Cloudflare の条件を適用し、`fetch` は Cloudflare の HTML 条件と Google の HTML 条件を適用する。

- Cloudflare: HTML が次のいずれかを含む
  - `id="challenge-running"`、`id="challenge-form"`、`id="challenge-stage"`、`id="challenge-error-text"` のいずれか
  - `<title>Just a moment...</title>`
- Google: URL の path が `/sorry/` で始まる。または HTML が次のいずれかを含む
  - `form#captcha-form` の要素
  - `<form action="` で始まり `/sorry/` を含む form 要素
  - `<body onload="` の属性値に `captcha` を含む body 要素
  - `httpservice/retry/enablejs`（HTML に `tF2Cxc` または `data-hveid=` があるときは除く）
- DuckDuckGo: 次のいずれかの要素がある。または URL の path に `anomaly`、`captcha`、`challenge` のいずれかを含む。または HTML のテキストに `bots use duckduckgo` を含む
  - `form[action*="anomaly"]`
  - `input[name="challenge"]`
  - `div[id*="anomaly"]`
  - `div[class*="captcha"]`
- Bing: `div.captcha` または `div.captcha_header` の要素がある。または URL の path に `turing` または `captcha` を含む

### 出力先と終了コード

| 条件 | 結果 |
| --- | --- |
| 成功 | 結果（Markdown、JSON、ws エンドポイント）だけを stdout へ出力し、終了コード 0 で終わる |
| 失敗 | エラーの内容を 1行の stderr へ出力し、stdout には何も出さず、終了コード 1 で終わる |
| 進捗や警告（Camoufox 本体のダウンロード、ブラウザの起動ログなど） | stderr へ出力する。stdout には出さない |
| 引数が `--help` だけ | 冒頭の usage を stdout へ出力し、終了コード 0 で終わる |
| 引数がない、未知のサブコマンドを渡した、未知のフラグを渡した、必須引数が不足しているか `<query>` が空文字列である、位置引数が 2つ以上ある、`--engine` の値が `google`・`duck`・`bing` のいずれでもない、`--port` の値が 1〜65535 の整数でない、`serve` の action が未知である、`serve stop` に `--playwright-core` を渡した | 該当する usage を stderr へ出力し、終了コード 1 で終了する。引数がないときと未知のサブコマンドのときは usage 全体を、それ以外の条件では該当する usage 行（`serve` では `serve` の 3行）を出力する |
| `search` と `fetch` の実行中に SIGINT / SIGTERM / SIGHUP を受け取った | 処理を完了せず、ブラウザと `Xvfb` を閉じて終了する（終了コードは SIGINT なら 130、SIGHUP なら 129、SIGTERM なら 143） |

## `stealthserp search "<query>"`

| 条件・状態 | 操作 | 結果 |
| --- | --- | --- |
| `<query>` がある | 検索実行 | engine を google → duck → bing の順で試行し、最初に成功した試行の結果上位 10件を出力する |
| `--engine <name>` がある | 検索実行 | `<name>` の engine だけを試行する |
| `--json` がある | 出力 | 単一の JSON を stdout へ出力する |
| `--json` が無い | 出力 | Markdown を stdout へ出力する |
| ブラウザ（仮想ディスプレイを含む）の起動が上限を超えた、または失敗した | 実行 | エラー 1行を stderr へ出力し、終了コード 1 で終わる |
| 試行が challenge / captcha ページを検出した | 検索実行 | 同じ engine を新しいコンテキストで 1回だけ再試行する。再試行でも検出したら、その engine の失敗理由を `captcha` として次の engine へ進む |
| 試行のページ open が失敗した | 検索実行 | 同じ engine を新しいコンテキストで 1回だけ再試行する。ブラウザとの接続が切れたときはブラウザを起動し直して再試行する。再試行も失敗したら、失敗理由を `timeout`（タイムアウトのとき）または `error: <メッセージ>`（それ以外のとき）として次の engine へ進む |
| 試行の結果が 0件 | 検索実行 | 再試行せず、失敗理由を `no results` として次の engine へ進む |
| 試行で parser が例外を投げた | 検索実行 | 再試行せず、失敗理由を `error: <メッセージ>` として次の engine へ進む |
| 検索 URL の組立に失敗した（例: Bing の日付 operator の値が不正） | 検索実行 | 再試行せず、失敗理由を `error: <メッセージ>` として次の engine へ進む。`fallbacks` には失敗した試行として含める |
| 試行する engine が無くなった | 実行 | `Search failed: <engine>: <失敗理由>; <engine>: <失敗理由>` の形の 1行を stderr へ出力し、終了コード 1 で終わる。失敗理由は engine ごとに最後の試行のものを、試行順に並べる |

1回の試行は、検索 URL を開き（`DOMContentLoaded` まで）、結果のコンテナ要素（openserp の各 engine の parser が結果として採用する要素）または challenge / captcha ページが出るまで待つ。待ちが終わった時点で challenge / captcha の判定を先に行い、一致すれば parser に渡さずに challenge / captcha として扱う。一致しなければ、その時点の HTML を parser に渡す。

### 検索ページと結果の取り出し

検索 URL の組立と結果の取り出しは、openserp の Google・DuckDuckGo・Bing の実装に従う。openserp の実装に対して、次の点をこの仕様で定める。

| 項目 | 規定 |
| --- | --- |
| 移植する範囲 | organic の結果の parser と検索 URL の組立。openserp の features（answer box・AI summary など）の parser は移植しない |
| 広告 | 結果に含めない |
| 出力する件数 | 上位 10件 |
| `rank` | 出力順に 1 から振る |
| 重複 | URL が同じ結果は、最初の 1件だけを出力する |
| Google の URL | Google の host、または相対の `/url`・`/goto` へのリンクなら、`url`・`q`・`adurl` の parameter の値のうち、最初に `http:` または `https:` の絶対 URL になるものを取り出す。相対参照なら検索ページの URL を基準に絶対 URL へ補完する |
| Bing の URL | `ck/a` へのリダイレクトなら、`u` パラメータの先頭 `a1` を除いた部分を base64（URL-safe・padding なし）でデコードした URL にする |
| DuckDuckGo の URL | `duckduckgo.com/l/?uddg=<url>` のリダイレクトなら、URL デコードした `<url>` にする |
| 結果のフィールド | `rank`、`title`、`url`、`snippet`。`snippet` は openserp の `description` に当たる |

### `--json` の出力

```json
{
  "query": "<query>",
  "engine": "<成功した engine>",
  "tookMs": <成功した試行の所要時間（ミリ秒）>,
  "results": [
    { "rank": 1, "title": "<title>", "url": "<url>", "snippet": "<snippet>" }
  ],
  "fallbacks": [
    { "engine": "<engine>", "reason": "<失敗理由>" }
  ]
}
```

`results` の各要素で、欠けたフィールドは省略する。`fallbacks` は、成功した試行より前に失敗した試行ごとに（同じ engine の再試行を含む）試行順に並べる。失敗した試行が無いときは空配列にする。

### Markdown の出力

1行目に `# <query> (<engine>)` を置き、空行を 1つ挟み、結果ごとに次の 2行のブロックを置く。

```text
# <query> (<engine>)

1. [<title>](<url>)
   <snippet>
```

`snippet` が無い結果は 2行目を出力しない。`title` が無い結果は `title` の代わりに `<url>` をリンクの文字に使う。`title` と `snippet` の中の改行は空白に置き換え、`` ` ``、`*`、`_`、`[`、`]` を `\` で escape する。URL に `(`、`)`、空白のいずれかを含むときは、URL を `<` と `>` で囲む。

## `stealthserp fetch <url>`

| 条件・状態 | 操作 | 結果 |
| --- | --- | --- |
| `<url>` が `http:` または `https:` の絶対 URL である | 取得 | ページを開き（`DOMContentLoaded` まで）、`load` を最大 5秒待ち、`networkidle` を最大 5秒待つ。待っている間 250ms ごとに challenge / captcha を検査し、検出したら待ちを打ち切る。取得した HTML を trafilatura に渡し、本文の Markdown を stdout へ出力する。リダイレクトは追従し、出力の `<url>` にはリダイレクト後の最終的な URL を使う |
| ブラウザ（仮想ディスプレイを含む）の起動が上限を超えた、または失敗した | 実行 | エラー 1行を stderr へ出力し、終了コード 1 で終わる |
| `<url>` が `http:`・`https:` の絶対 URL でない | 実行 | エラー 1行を stderr へ出力し、終了コード 1 で終わる |
| challenge / captcha ページを検出した | 取得 | 新しいコンテキストで 1回だけ再試行する。再試行でも検出したら、理由 `captcha` で失敗とする |
| ページ open が失敗した | 取得 | 新しいコンテキストで 1回だけ再試行する。ブラウザとの接続が切れたときはブラウザを起動し直して再試行する。再試行も失敗したら、理由 `timeout`（タイムアウトのとき）または `error: <メッセージ>`（それ以外のとき）で失敗とする |
| ページ open 後の HTTP ステータスが 4xx・5xx | 取得 | 再試行せず、理由 `http <ステータス>` で失敗とする |
| trafilatura が本文を返さない | 取得 | 再試行せず、理由 `no content` で失敗とする |
| 失敗 | 実行 | `Fetch failed: <理由>` を 1行 stderr へ出力し、終了コード 1 で終わる |

### 出力

1行目に `# <title>`、3行目に `- URL: <url>` を置き、空行を 1つ挟んで trafilatura が返した本文を置く。`<title>` は trafilatura が返す metadata の title とする。`title` が無いときは `# <title>` 行とその次の空行を出力せず、1行目を `- URL: <url>` にする。

```text
# <title>

- URL: <url>

<body>
```

## `stealthserp serve`

`serve` は foreground で server を動かし、`serve start` は server をバックグラウンドで起動し、`serve stop` は起動済みの server を止める。3つは同じ server を扱う。

### 共通の規定

- ws エンドポイント: `--port` が無ければポート 9379、あればポート `<port>` で待ち受ける。ws エンドポイントは `ws://127.0.0.1:<port>/camoufox` になる
- `playwright-core`: PATH 上の `playwright-cli` の実体から、同じインストール先の `playwright-core` を探す。`--playwright-core <path>` があれば `<path>`（`playwright-core` の package root ディレクトリ）を優先する
- fingerprint: 起動したブラウザに 1つ適用し、接続してきたクライアント間で共有する
- 状態ファイル: server は ws エンドポイントの準備ができた時点で、自分のプロセス ID と ws エンドポイント（仮想ディスプレイを使うときは `Xvfb` のプロセス ID も）を、OS 既定の state directory（Linux では `$XDG_STATE_HOME`、無ければ `~/.local/state` 配下の `stealthserp`。Linux 以外の置き場所は実装に委ねる）の `serve-<port>.json` へ書く。終了するとき、ブラウザと `Xvfb` の停止を確認できたら削除する。確認できなかったときは残す
- ログファイル: `serve start` が起動した server の stderr は、同じ directory の `serve-<port>.log` へ追記する。foreground の `serve` はログファイルに書かず、stderr をそのまま出力する

### `stealthserp serve`

| 条件・状態 | 操作 | 結果 |
| --- | --- | --- |
| 実行 | 起動 | Playwright server を起動する。準備ができたら ws エンドポイントを 1行 stdout へ出力し、終了シグナルを受けるまで待ち続ける |
| ブラウザ（仮想ディスプレイを含む）の起動が上限を超えた、または失敗した、または状態ファイルを書けなかった | 起動 | エラー 1行を stderr へ出力し、終了コード 1 で終了する |
| `playwright-core` を特定できない（`--playwright-core` で指定した `playwright-core` を読み込めない場合を含む） | 起動 | `playwright-core not found. Install playwright-cli or pass --playwright-core <path>.` を stderr へ出力し、終了コード 1 で終了する |
| ポートが既に使われている | 起動 | `Port <port> is already in use. Use --port to choose another port.` を stderr へ出力し、終了コード 1 で終了する |
| SIGINT / SIGTERM / SIGHUP を受け取った | 終了 | Playwright server とブラウザを閉じ、`Xvfb` を止め、終了コード 0 で終了する |
| ブラウザが異常終了した | 終了 | エラー 1行を stderr へ出力し、終了コード 1 で終了する。ブラウザを起動し直さない |

### `stealthserp serve start`

| 条件・状態 | 操作 | 結果 |
| --- | --- | --- |
| 実行 | 起動 | `stealthserp serve`（`--port` と `--playwright-core` をそのまま渡す）をバックグラウンドで起動し、状態ファイルができるか、バックグラウンドの server が終了するまで待つ。状態ファイルができたら ws エンドポイントを 1行 stdout へ出力し、`Log: <ログファイルの path>` を stderr へ出力し、終了コード 0 で終わる。バックグラウンドの server は `start` の終了後も動き続ける |
| 状態ファイルがあり、記録されたプロセスが stealthserp の `serve` として生存している | 起動 | 新たに起動せず、記録された ws エンドポイントを 1行 stdout へ出力し、`Log: <ログファイルの path>` を stderr へ出力し、終了コード 0 で終わる |
| 状態ファイルがあるが、読めても内容を解析できない（壊れている）、記録されたプロセスが生存していない、または stealthserp の `serve` でない | 起動 | 状態ファイルに記録されたブラウザと `Xvfb` のプロセスが生存していれば、それらを止める。止められたことを確認できたら状態ファイルを削除して新たに起動する。確認できないプロセスがあれば状態ファイルを残し、エラー 1行を stderr へ出力して終了コード 1 で終わる |
| バックグラウンドの server が起動に失敗して終了した | 起動 | その server が stderr に出したエラー 1行を stderr へ出力し、終了コード 1 で終わる。server がエラーを出さずに終了したときは `Background server exited before it was ready.` を、server を起動できないときはそのエラーの内容を、1行の stderr へ出力し、終了コード 1 で終わる |
| 待っている間に SIGINT / SIGTERM / SIGHUP を受け取った | 起動 | バックグラウンドの server を止め、終了コード 130（SIGINT）、129（SIGHUP）、143（SIGTERM）で終わる |

### `stealthserp serve stop`

| 条件・状態 | 操作 | 結果 |
| --- | --- | --- |
| 実行 | 停止 | `--port` のポート（無ければ 9379）の状態ファイルを読み、記録されたプロセスが stealthserp の `serve` であれば終了を要求する。プロセスの終了を 10秒待ち、終わなければ `serve` のプロセスを強制終了してから 2秒待つ。強制終了したときはブラウザも止める。`Xvfb` のプロセスが残っていれば止める。ブラウザと `Xvfb` の終了を確認できたら状態ファイルを削除し、終了コード 0 で終わる。確認できないプロセスがあれば状態ファイルを残し、エラー 1行を stderr へ出力して終了コード 1 で終わる |
| 状態ファイルが無い | 停止 | 何もせず終了コード 0 で終わる |
| 状態ファイルがあるが、読めても内容を解析できない（壊れている）、記録されたプロセスが生存していない、または stealthserp の `serve` でない | 停止 | 状態ファイルに記録されたブラウザと `Xvfb` のプロセスが生存していれば、それらを止める。止められたことを確認できたら状態ファイルを削除して終了コード 0 で終わる。確認できないプロセスがあれば状態ファイルを残し、エラー 1行を stderr へ出力して終了コード 1 で終わる |
| プロセスの終了を確認できない | 停止 | 状態ファイルを削除せず、エラー 1行を stderr へ出力し、終了コード 1 で終わる |
