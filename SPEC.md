# stealthweb CLI spec

コマンド `stealthweb` の仕様。サブコマンド `search` / `fetch` / `login` / `display` / `serve` / `browse` / `mcp` / `setup` を持ち、人間とコーディングエージェントが、ロボット検出を受けにくいブラウザ（Camoucat）経由の Web 検索、ページ本文とサイト別の情報の取得、X への手動ログイン、常駐ブラウザの Playwright server の公開と操作、ログイン中や Playwright で操作中のブラウザの画面共有、MCP クライアントからの検索と取得、Camoucat 本体と Linux の共有ライブラリの導入をコマンドラインから行うための CLI。Python パッケージとして配布し、`stealthweb`（短縮 alias `sweb`）または `uvx stealthweb` で実行する。読者は、stealthweb を実装・レビューする開発者と、stealthweb を使うコーディングエージェントである。

usage:

```
usage: stealthweb search "<query>" [--lang <code>] [--json]
       stealthweb fetch <url> [--json]
       stealthweb login twitter
       stealthweb display show
       stealthweb display hide
       stealthweb serve [--port <port>]
       stealthweb serve start [--port <port>]
       stealthweb serve stop [--port <port>]
       stealthweb serve restart [--port <port>]
       stealthweb browse [<args>...]
       stealthweb mcp
       stealthweb setup
```

## 記載粒度

この仕様書は、対象の条件ごとに外部から観測できる結果を一意に定める。実現方法は実装に委ねる。「固定する方式」に挙げた方式は合意済みの制約であり、実装もそれに従う。

## 固定する方式

| 項目 | 方式 |
| --- | --- |
| 実装と配布 | Python で実装し、`uv` と `pyproject.toml` で管理されるパッケージとして配布する。`requires-python = ">=3.12,<3.15"` とし、`uvx stealthweb` で実行できる。wheel と sdist の両方に `LICENSE` を同梱する |
| CLI の起動 | サブコマンド固有の処理は引数の解析後に必要なものだけを import する。stealthweb 自身のヘルプの表示には読み込まない |
| バックグラウンドの server の起動 | Camoucat 本体の導入状況は子プロセスの server だけが確認し、導入が必要なら開始前に親プロセスへ通知する。親プロセスは `camoucat` を import しない |
| 依存の制約 | 検索エンジンや取得対象のサイトの API キー、Go の runtime、利用者による server の事前起動を必要としない |
| ブラウザ | Camoucat 本体の導入と位置の解決には Python 版の公式 launcher `camoucat==0.5.12`（`camoucore` 0.8.3、ブラウザ 159.0-beta.48）を使う。環境変数 `CAMOUFOX_EXECUTABLE_PATH` があればそれを最優先する。ブラウザは Playwright で直接起動し、公式 launcher による fingerprint の生成と適用は行わない |
| Linux の共有ライブラリ | 不足の検出には、Camoucat 本体の導入先の `camoucat-bin` と `libxul.so` を `ldd` に渡し、`not found` になる共有ライブラリを不足とする。導入には Python パッケージ `playwright==1.62.0` の `install-deps firefox`（同パッケージが Firefox のために導入する package の一覧）を使う。package 名の対応表は持たない |
| Linux の仮想ディスプレイ | stealthweb が `Xvfb` を明示ディスプレイ番号で起動し、ブラウザはそのディスプレイへ headed で起動する。`Xvfb` の `-displayfd` によるディスプレイ番号の自動採番は、`/tmp/.X11-unix` が読み取り専用の環境（WSLg 等）で失敗するため使わない |
| Playwright | `serve`、`search`、`fetch`、`stealthweb browse` は Python パッケージ `playwright==1.62.0` を共用する。`serve` は同梱の Node.js と `playwright-core` で Playwright server を起動する。`stealthweb browse` は同じパッケージの内蔵 CLI（`playwright cli`）を使う。いずれも Node.js、npm、外部の `playwright-cli` の別途導入を必要としない |
| 本文抽出 | Python の `trafilatura` に HTML 文字列を渡し、Markdown を得る |
| SERP parser | 全 engine で独自実装の内蔵 parser を使う |
| サイト別の取得 | 「サイト別の取得方法」の表に挙げた API とライブラリを使う。動画は YouTube、SNS は X のみを対象とする |
| 画面共有 | Linux で `Xvfb` と `x11vnc` を使う。`x11vnc` は localhost の 5900 番ポートだけで待ち受ける |
| MCP | 公式の Python MCP SDK（パッケージ `mcp`）を使う。transport はローカルの stdio とする。検索と取得は CLI の `search` / `fetch` と同じ処理を共有する |
| 外部の playwright-cli からの接続 | server と Playwright の major / minor が一致するクライアントは、config（`.playwright/cli.config.json`）の `browser.remoteEndpoint` に `serve` が公開する ws エンドポイントを指定して接続できる |
| 常駐ブラウザへの接続 | `search`、`fetch`、`stealthweb browse` は既定ポートの `serve` が公開する ws エンドポイントに接続する |

## 前提と依存

- Camoucat 本体は配布物に同梱しない。本体が無いときは、`setup` の実行時、または server か `login twitter` が最初にブラウザを起動するときに、公式 launcher がダウンロード・検証・展開する
- 同じ導入先を使う複数の `stealthweb` プロセスは、Camoucat 本体の確認、必要な場合の導入、導入後の再確認を一連の処理として 1 プロセスずつ行う。後続のプロセスはこの処理が終わるのを待ってから導入状況を確認し、導入済みなら再ダウンロードしない
- Linux では、Camoucat の起動に GTK3・Pango・NSS・dbus・ALSA と X 系（`libXcomposite`・`libXdamage`・`libXrandr`）の共有ライブラリが要る。共有ライブラリの導入は、利用者が `stealthweb setup` を実行したときに限る
- `display` は Linux 専用で、PATH に `x11vnc` が要る。Linux の `login twitter` は PATH に `Xvfb` と `x11vnc` を要る。macOS・Windows の `login twitter` はこれらを要しない。VNC クライアントは利用者が用意する
- `fetch` の YouTube は `yt-dlp` を使う。一部の動画では字幕などの解決に外部の JavaScript runtime が必要になる。PATH 上で `yt-dlp` が利用できる Deno（`deno`）、Node.js（`node`）の順に自動選択する。どちらも使えないときは、runtime が必要な動画の取得は失敗する
- `fetch` の GitHub は、`GITHUB_TOKEN` または `GH_TOKEN` 環境変数があれば認証付きで API を呼ぶ。Discussion は token が必須で、無いときは `github` の試行は失敗する
- `login twitter` と `fetch` の `twifork` は X のアカウントを要る。`twifork` は `login twitter` が保存した Cookie を要る
- `twifork[impersonate]` と `yt-dlp[curl-cffi]` は `curl-cffi` のバージョンが衝突するため、同時に有効化した環境では動作を保証しない
- `mcp` は、MCP クライアントが `stealthweb mcp` を stdio のサーバーコマンド（`command` が `stealthweb`、`args` が `["mcp"]`）として起動することを前提とする。クライアント側のツール呼び出しの待機上限は、サーバー側の 300 秒より長くする

## 用語

`search` と `fetch` の共通規定は、CLI のコマンドと MCP のツール呼び出しの両方に適用する。

- engine: 検索エンジン。優先順は `google`（Google）、`startpage`（Startpage）、`duckduckgo`（DuckDuckGo）、`bing`（Bing）、`brave`（Brave）とする
- parser: 検索ページの HTML から結果を取り出す処理
- backend: `fetch` の取得方法の種別。経路の名前と表示名は「JSON の `backend` の値」に示す
- 段: 1つの backend の中で順に試す取得方法の各段階（例: `reddit` の RSS・embed・oEmbed）。1つの backend が 1つの取得方法だけのとき、段は 1つである
- 経路: `fetch` で、URL のパターンに対応して試行する backend の列。「経路の選択」で定める
- Camoucat 経路: `camoufox` backend による取得。Camoucat でページを描き、trafilatura で本文を取り出す
- 試行: `search` では 1つの engine について、`fetch` では 1つの backend について、結果を得るまでの一連の処理。Camoucat を使う試行は、新しいブラウザコンテキストでページを開き、解析と、Google の `search` では結果 URL の解決までを行う
- challenge / captcha ページ: 「challenge / captcha の検出」の条件に一致するページ
- ws エンドポイント: `serve` が公開する Playwright server の接続先 URL
- 常駐ブラウザ: 既定のポート（9379）で待ち受ける `serve` の server が起動して所有する Camoucat
- 枠: 常駐ブラウザを同時に使える `search` と `fetch` の件数。全エージェント合わせて4つ
- VNC の接続先: Linux で `login twitter` または `serve` の画面を共有する `x11vnc` の接続先。`127.0.0.1:5900`
- state directory: OS 既定の state directory（Linux では `$XDG_STATE_HOME`、無ければ `~/.local/state`）配下の `stealthweb`。Linux 以外の置き場所は実装に委ねる
- cache directory: OS 既定の cache directory（Linux では `$XDG_CACHE_HOME`、無ければ `~/.cache`）配下の `stealthweb`。Windows では `%LOCALAPPDATA%\stealthweb\Cache`

## 共通の振る舞い

### ブラウザの表示モード

| 条件 | 表示モード | `login twitter` |
| --- | --- | --- |
| Linux で `Xvfb` がある | 仮想ディスプレイ。stealthweb が `Xvfb` を空きのディスプレイ番号で起動し、そのディスプレイへ headed でブラウザを起動する。同時に複数起動してもディスプレイ番号が衝突しない番号を選ぶ | 同じ。専用の `Xvfb` と `x11vnc` を起動する |
| Linux で `Xvfb` が無い | headless | 起動できない（「`stealthweb login twitter`」の表） |
| macOS・Windows | headless | 実画面へ headed |

`login twitter` 以外では、いずれのモードでも実画面にブラウザのウィンドウを表示しない。

### ブラウザの所有

server と `login twitter` はそれぞれ専用のブラウザを所有する。`search`、`fetch`、`stealthweb browse` は常駐ブラウザを使い回し、利用終了後も server と常駐ブラウザは動き続ける。

| ブラウザを使う主体 | 起動するタイミング | 閉じるタイミング |
| --- | --- | --- |
| `serve` / `serve start` / `serve restart` の server | server の起動時 | server の終了時 |
| `login twitter` | コマンドの開始時（Linux では `Xvfb` と `x11vnc` も一緒に） | コマンドの終了時（Linux では `Xvfb` と `x11vnc` も一緒に） |

`login twitter` では、ブラウザ（仮想ディスプレイを含む）の起動が上限を超えた、または失敗したときは、エラー 1行を stderr へ出力して終了コード 1 で終わる。Linux で共有ライブラリの不足によりブラウザを起動できないときは、そのエラーの行に `stealthweb setup` を実行する案内を添える。`login twitter` と server の終了時には、成否にかかわらずブラウザと `Xvfb` を閉じる。閉じたことを確認できなかったときは、その旨を stderr の警告として出力する。stdout と終了コードは変えない。

### 常駐ブラウザの利用

`search` は処理の開始時に、`fetch` は最初に Camoucat 経路を試行するときに、次の手順で常駐ブラウザを使う。Camoucat を使わない backend の試行は、この手順を行わず、枠も使わない。

1. `search`・`fetch` の1件ごとに枠を1つ取る。4つすべてが使われていれば、空くまで待つ
2. `serve start` の規定で server の稼働を確認し、稼働していなければ起動する。記録された ws エンドポイントへ接続する。この間は、進捗や警告は stderr へ出力し、ws エンドポイントと `Log:` の行は出力しない
3. 試行ごとに新しいブラウザコンテキストを使い、試行の完了・失敗・中止時に閉じる
4. `search`・`fetch` の終了時（成功・失敗・中止のいずれも）に、接続を閉じて枠を放す。server は動き続ける

| 条件・状態 | 結果 |
| --- | --- |
| 最初に常駐ブラウザを使う試行の前に、手順2で server の起動が `serve start` の規定で失敗した、または ws エンドポイントへの接続が「タイムアウト」の上限に達した・失敗した | CLI はエラー 1行を stderr へ出力し、終了コード 1 で終わる。MCP はツールエラーで理由を返す。Linux で共有ライブラリの不足によりブラウザを起動できないときは、ツールエラーに `stealthweb setup` を実行する案内を添える |

切断後の再試行では、手順2をもう一度行う。server の起動または再接続に失敗したら、その再試行の失敗とし、追加の再試行は行わない。失敗理由はタイムアウトなら `timeout`、それ以外なら `error: <メッセージ>` とする。

### タイムアウト

| 対象 | 上限 |
| --- | --- |
| ブラウザ（仮想ディスプレイを含む）の起動（Camoucat 本体の導入を除く） | 60秒 |
| `search`・`fetch` の常駐ブラウザへの接続 | 60秒 |
| 検索ページ・取得対象ページの open（`DOMContentLoaded` まで） | 30秒 |
| 検索結果または challenge / captcha の出現待ち | 各試行で 10秒（250ms 間隔で検査） |
| `search` の Google の opaque なリンクの解決 | リンクごとに 15秒 |
| `fetch` の `load` 待ちと `networkidle` 待ち | 各 5秒 |
| `fetch` のサイト別 backend の各 HTTP 要求（Reddit の RSS・embed・oEmbed、Stack Exchange API と質問フィード、YouTube の字幕の取得、fxtwitter、GitHub の REST / GraphQL、GitLab の REST / GraphQL、Forem、Algolia、MediaWiki、arXiv、RSS のフィード） | 15秒 |
| `fetch` の YouTube のメタデータと字幕 URL の取得（`yt-dlp`） | 60秒 |
| `fetch` の X の Cookie 認証による取得（`twifork`） | 120秒 |
| Linux の `login twitter` または `display show` による `x11vnc` の起動完了待ち | 10秒 |
| `login twitter` のログイン待ち（`auth_token` の出現待ち） | 10分（5秒間隔で検査） |
| `serve stop` の、終了を要求してからのプロセスの終了待ち | 10秒 |
| `serve stop` の、強制終了してからのプロセスの終了待ち | 2秒 |
| `serve start` の、バックグラウンドの server の準備完了待ち（Camoucat 本体が導入済みのとき。ブラウザの起動と状態ファイルの書き込みを含む） | 90秒 |
| CLI の `search`・`fetch` の枠の空き待ち | 上限なし。空くまで待つ |
| server の停止（`serve stop`・`serve restart`・foreground の `serve` の終了シグナル）の、`search`・`fetch` がその server のブラウザを使い終わるまでの待ち | 上限なし。使い終わるまで待つ |
| `mcp` のツール呼び出し全体（枠の空き待ち、Camoucat 本体の導入、ブラウザの起動、フォールバック、再試行を含む） | 300秒 |
| `setup` の Camoucat 本体の導入と共有ライブラリの導入 | 上限なし。完了まで待つ |

### challenge / captcha の検出

ページが次の条件のいずれかに一致するとき、そのページを challenge / captcha ページとする。HTML との照合と URL の path との照合は大文字小文字を区別しない。「HTML のテキスト」は script 要素と style 要素を除いたページの文字列を指す。`search` は対象 engine の条件と Cloudflare の条件を適用し、`fetch` の Camoucat 経路は Cloudflare の HTML 条件と Google の HTML 条件を適用する。

- Cloudflare: HTML が次のいずれかを含む
  - `id="challenge-running"`、`id="challenge-form"`、`id="challenge-stage"`、`id="challenge-error-text"` のいずれか
  - `<title>Just a moment...</title>`
- Google: URL の path が `/sorry/` で始まる。または次のいずれかの要素がある
  - `form#captcha-form`
  - `form[action*="/sorry/"]`
  - `body[onload*="captcha"]`
- DuckDuckGo: 次のいずれかの要素がある。または URL の path に `anomaly`、`captcha`、`challenge` のいずれかを含む。または HTML のテキストに `bots use duckduckgo` を含む
  - `form[action*="anomaly"]`
  - `input[name="challenge"]`
  - `div[id*="anomaly"]`
  - `div[class*="captcha"]`
- Bing: `div.captcha` または `div.captcha_header` の要素がある。または URL の path に `turing` または `captcha` を含む
- Startpage: URL の path が `/sp/captcha` で始まる。自動で進む Proof of Work の間は結果の出現を待つ
- Brave: URL の path が `/captcha` で始まるか、HTML のテキストに `Verifying you're not a bot` と `Switch to traditional CAPTCHA` の両方を含む

### 出力先と終了コード

この節は `stealthweb browse` 以外のコマンドに適用する。`stealthweb browse` の引数・出力・終了コードは同名の節に従う。下表はプロセス単位の成功・失敗を定める。`mcp` のツール呼び出し単位の成功・失敗は「`stealthweb mcp`」節に従う。

| 条件 | 結果 |
| --- | --- |
| 成功 | 結果（Markdown、JSON、ws エンドポイント、VNC の接続先、保存完了のメッセージ）だけを stdout へ出力し、終了コード 0 で終わる。各サブコマンドの表に stdout への出力が無いときは、stdout には何も出さない |
| 失敗 | エラーの内容を 1行の stderr へ出力し、stdout には何も出さず、終了コード 1 で終わる |
| 進捗や警告（Camoucat 本体のダウンロード、ブラウザの起動ログ、`login twitter` のログイン待ちの案内など） | stderr へ出力する。stdout には出さない |
| 引数が `--help` だけ | 冒頭の usage を stdout へ出力し、終了コード 0 で終わる |
| 引数がない、未知のサブコマンドを渡した、未知のフラグを渡した、必須引数が不足しているか `<query>` が空文字列である、サブコマンドに余分な位置引数を渡した、値を要求するフラグの値が無い、`--port` の値が 1〜65535 の整数でない、`login` の引数が `twitter` 1つでない、`display` の action が `show` か `hide` の 1つでない、`serve` の action が未知である | 該当する usage を stderr へ出力し、終了コード 1 で終了する。引数がないときと未知のサブコマンドのときは usage 全体を、それ以外の条件では該当する usage 行（`serve` では `serve` の 4行、`display` では `display` の 2行）を出力する。usage の 1行目は `usage: ` で始め、2行目以降は 7つの空白で始める |
| `search`・`fetch`・`login twitter`・`mcp`・`setup` の実行中に SIGINT / SIGTERM / SIGHUP を受け取った | 処理を完了せず、`search`・`fetch`・`mcp` は自分が使ったブラウザコンテキストと常駐ブラウザへの接続を閉じて枠を放ち、`login twitter` はブラウザと `Xvfb`（Linux では `x11vnc` も）を閉じて終了する（終了コードは SIGINT なら 130、SIGHUP なら 129、SIGTERM なら 143） |

stdout と stderr は UTF-8 で出力する。OS の locale の設定によらない。

値を要求するフラグの直後の引数は `--` 始まりかどうかを検査せず、そのまま値として使う。

## `stealthweb search "<query>"`

| 条件・状態 | 操作 | 結果 |
| --- | --- | --- |
| `<query>` がある | 検索実行 | 全 engine を並列に試行する。各 engine の成否が確定した時点で、1件以上の結果を返した engine があれば、そのすべての結果を「検索結果の統合」に従ってまとめて出力する |
| `--lang <code>` がある | 検索実行 | `<code>` を小文字へ正規化し、「`--lang` の対応表」に従って各 engine の検索 URL に言語指定を反映する |
| `--json` がある | 出力 | 単一の JSON を stdout へ出力する |
| `--json` が無い | 出力 | Markdown を stdout へ出力する |
| 全 engine が失敗した | 出力 | `Search failed: <engine>: <失敗理由>; <engine>: <失敗理由>; ...` の形で全 engine の最後の失敗理由を優先順に並べ、1行を stderr へ出力して終了コード 1 で終わる |

### engine ごとの試行

再試行は失敗した engine ごとに新しいブラウザコンテキストで最大 1回とし、他の engine の試行や結果に影響させない。再試行も失敗したときは、理由を問わずその時点で失敗を確定する。

| 条件 | 失敗理由 | 初回の失敗後の処理 |
| --- | --- | --- |
| challenge / captcha ページを検出した | `captcha` | 再試行する |
| ブラウザとの接続が切れて試行が失敗した | `error: <メッセージ>` | 常駐ブラウザへ再接続して再試行する |
| 切断以外でページの open に失敗した | タイムアウトなら `timeout`、それ以外なら `error: <メッセージ>` | 再試行する |
| 結果が 0件だった | `no results` | 失敗を確定する |
| 検索 URL の組立または parser で例外が発生した | `error: <メッセージ>` | 失敗を確定する |

1. 検索 URL を開き（`DOMContentLoaded` まで）、結果行またはそのタイトルの要素か、challenge / captcha ページが出るまで待つ。
2. 出現待ちが終わったら、上限に達した場合も含めて challenge / captcha の判定を先に行う。一致すれば parser に渡さず、そうでなければその時点の HTML から結果を取り出す。
3. Google では、リンク解決と重複排除の前に候補を検索結果の先頭 10件に絞る。この候補のうち opaque なリンクをコンテキストを閉じる前に解決する。除外した分を 11件目以降から補充しない。リンクごとの HTTP 要求の失敗は未解決として扱う。それ以外の例外で解決が中断したときは stderr に警告を出し、その時点までに得た結果で続行する。
4. 未解決のリンクを除き、engine 内で重複を除いた結果が 1件以上あれば成功とする。

### 検索ページと結果の取り出し

検索 URL の locale の parameter は「`--lang` の対応表」に従う。結果の取り出しは、次の規定による。

| 項目 | 規定 |
| --- | --- |
| 結果行 | 全 engine で、organic の結果の行をページ上の順序で採用する。Google では video の結果の行を含め、その `snippet` は行内の説明文にする |
| Google で organic の結果の行が無いとき | link 付きの title を持つ広告以外の行を採用する |
| Startpage の検索と結果行 | `https://www.startpage.com/sp/search?query=<query>` のウェブ検索結果から、タイトルのリンク先とタイトル、スニペットを取り出す。天気などの即答欄や匿名ビューへのリンクは含めない |
| Brave の検索と結果行 | `https://search.brave.com/search?q=<query>` のウェブ検索結果から、タイトルのリンク先とタイトル、スニペットを取り出す。動画などをまとめた別枠は含めない |
| Startpage・Brave の URL | 移動先の HTTP / HTTPS の絶対 URL を使う。Brave の `/go/v1#...` など、移動先が確定できない中継リンクは結果から除く |
| 広告 | 結果に含めない |
| engine 内の順位 | ページ上の順に、同じ `url` の最初の 1件だけを残し、上位 10件に 1 から連番を振る。Google は opaque なリンクの解決後に判定する |
| Google の URL | Google の host、または相対の `/url`・`/goto` へのリンクなら、`url`・`q`・`adurl` の parameter の値のうち、最初に `http:` または `https:` の絶対 URL になるものを取り出す。相対参照なら検索ページの URL を基準に絶対 URL へ補完する。`url`・`q`・`adurl` のいずれにも絶対 URL が無い `/url`・`/goto` へのリンクを opaque なリンクと呼ぶ。opaque なリンクは検索に使ったブラウザコンテキストで並列に、各 URL に 1回だけ GET を送り、リダイレクトを追わない。HTTP 3xx の応答で `Location` header に `http:` または `https:` の絶対 URL がある場合だけ、その URL を採用する。それ以外は未解決とする |
| Bing の URL | `ck/a` へのリダイレクトなら、`u` パラメータの先頭 `a1` を除いた部分を base64（URL-safe・padding なし）でデコードした URL にする |
| DuckDuckGo の URL | `duckduckgo.com/l/?uddg=<url>` のリダイレクトなら、URL デコードした `<url>` にする |
| `snippet` | 結果行の説明文 |
| `type` | Google の video の結果の行は `video`、それ以外は `organic` |
| `display_url` の確定時点 | HTML の解析時に確定する。Google では絶対 URL に補完する前の `href` を使う。リダイレクトでない相対参照で最初の `cite` が無いか空のときは、`display_url` を省略する。Google の opaque なリンクを解決して `url` を置き換えたあとも、重複を除いて `rank` を振り直したあとも、採用した行の `display_url` を維持する。解析時に省略した欄はそのまま省略する |
| `display_url` 用の URL | 全 engine で、Google のドメイン（`google.<suffix>`、`www.google.<suffix>`）への平文リダイレクト（`/url`・`/goto`・`/aclk`・`/pagead/aclk`）なら、`url`・`q`・`adurl` の順で、最初に移動先として使える HTTP / HTTPS の絶対 URL を選ぶ。この処理は出力する `url` を変えない |
| `display_url` の形式 | 移動先の HTTP / HTTPS の絶対 URL があるときは、その URL から作る。ホスト名を小文字にし、先頭の `www.` を除く。デコードしたパスの空でない各部分を `›` でつなぎ、ホスト名に続ける（例: `example.com › docs › index`）。パスを含む表示が UTF-8 で 60バイトを超えるときは、59バイト以内の最後の文字境界で切り、`…` を付ける |
| 移動先の URL が使えないときの `display_url` | `cite` のある通常の相対参照、検索エンジンのリダイレクト、Bing の動画プレーヤーなどでは、結果行の最初の `cite`（Google・Bing）からドメインを取り、取れなければ Google の最初のサイト名の要素から求める。どちらも先頭の要素が空でも後続の同種の要素は使わない。ドメインが無ければ省略する。`cite` に `›` があれば、ドメインと後続の空でない項目を `›` でつなぐ。区切りが無ければ `cite` の URL を上記と同じ形式にし、URL が無ければドメインだけを使う |

### 検索結果の統合

1. 全 engine の結果を `url` の文字列が一致するものごとにまとめる。各 URL を返した engine のうち、優先順が最も高いものを代表とする。`title`・`snippet`・`display_url`・`type` は代表の結果をそのまま使い、欠けた値を他の engine から補わない。
2. URL ごとに、その URL を返した各 engine 内の順位の逆数を合計し、返した engine 数を掛けてスコアとする。例えば 2つの engine で 2位と 4位なら `(1/2 + 1/4) × 2 = 1.5` となる。
3. スコアの高い順に並べる。同点なら代表の engine 内の順位が小さい方を先にし、それも同じなら代表の優先順に従う。試行の完了順は使わない。
4. 上位 10件を出力し、出力順に `rank` を 1 から振る。

### `--lang` の対応表

Google は `hl` に常に `<code>` を設定する。Google の `gl`、Startpage の `language`、Bing の `mkt`、DuckDuckGo の `kl` は各対応表にある lang のみ設定する。Brave は Startpage の表の `lang` 欄にある言語コードのときだけ、検索 URL の `q` を `<query> lang:<code>` とする。出力の検索語は元の `<query>` のままとする。

| lang | Google の `gl` | lang | Google の `gl` |
| --- | --- | --- | --- |
| en | us | zh | cn |
| pt | br | ja | jp |
| ko | kr |  |  |

| lang | Startpage の `language` | lang | Startpage の `language` | lang | Startpage の `language` | lang | Startpage の `language` |
| --- | --- | --- | --- | --- | --- | --- | --- |
| en | english | de | deutsch | fr | francais | es | espanol |
| it | italiano | nl | nederlands | pt | portugues | ru | russian |
| pl | polski | cs | czech | sk | slovak | hu | hungarian |
| ro | romanian | da | dansk | sv | svenska | no | norsk |
| fi | suomi | tr | turkce | el | greek | he | hebrew |
| ar | arabic | zh | jiantizhongwen | ja | nihongo | ko | hangul |

| lang | Bing の `mkt` | lang | Bing の `mkt` | lang | Bing の `mkt` | lang | Bing の `mkt` |
| --- | --- | --- | --- | --- | --- | --- | --- |
| en | en-US | de | de-DE | ru | ru-RU | fr | fr-FR |
| es | es-ES | it | it-IT | pt | pt-BR | zh | zh-CN |
| ja | ja-JP | ko | ko-KR | nl | nl-NL | pl | pl-PL |
| tr | tr-TR | ar | ar-SA |  |  |  |  |

| lang | DuckDuckGo の `kl` | lang | DuckDuckGo の `kl` | lang | DuckDuckGo の `kl` | lang | DuckDuckGo の `kl` |
| --- | --- | --- | --- | --- | --- | --- | --- |
| en | us-en | de | de-de | fr | fr-fr | es | es-es |
| it | it-it | nl | nl-nl | pt | pt-pt | ru | ru-ru |
| pl | pl-pl | cs | cz-cs | sk | sk-sk | hu | hu-hu |
| ro | ro-ro | da | dk-da | sv | se-sv | no | no-no |
| fi | fi-fi | tr | tr-tr | el | gr-el | he | il-he |
| ar | xa-ar | zh | cn-zh | ja | jp-ja | ko | kr-ko |

### `--json` の出力

```json
{
  "query": "<query>",
  "engines": ["<成功した engine>"],
  "tookMs": <並列試行の開始から結果の統合完了までの経過時間（ミリ秒）>,
  "results": [
    { "rank": 1, "title": "<title>", "url": "<url>", "display_url": "<display_url>", "type": "organic", "snippet": "<snippet>", "engines": ["<この URL を返した engine>"] }
  ],
  "errors": [
    { "engine": "<engine>", "reason": "<失敗理由>" }
  ]
}
```

- `engines` は統合後の上位 10件に残ったかどうかにかかわらず、成功した全 engine を優先順に並べる。
- `results[].engines` はその URL を返した全 engine を優先順に並べる。`rank`・`url`・`engines` は各結果に必ず含め、その他のフィールドは値が無ければ省略する。
- `errors` は最終的に失敗した engine ごとに最後の失敗理由を 1件ずつ優先順に並べる。再試行で成功した engine は含めない。全 engine が成功したときは `errors` を省略する。

### Markdown の出力

1行目の括弧内に JSON の `engines` と同じ一覧を `, ` 区切りで置く。空行を 1つ挟み、結果ごとに次の 2行のブロックを置く。

```text
# <query> (google, startpage, duckduckgo)

1. [<title>](<url>)
   <snippet>
```

`snippet` が無い結果は 2行目を出力しない。`title` が無い結果は `title` の代わりに `<url>` をリンクの文字に使う。`title` と `snippet` の中の改行は空白に置き換え、`` ` ``、`*`、`_`、`[`、`]` を `\` で escape する。URL に `(`、`)`、空白のいずれかを含むときは、URL を `<` と `>` で囲む。

## `stealthweb fetch <url>`

`<url>` のパターンごとに、サイト別の backend か Camoucat 経路で取得する。

### 共通の規定

| 条件・状態 | 操作 | 結果 |
| --- | --- | --- |
| `<url>` が `http:` または `https:` の絶対 URL である | 取得 | 「経路の選択」に従って backend を順に試行し、最初に成功した試行の結果を出力する |
| `<url>` が `http:`・`https:` の絶対 URL でない | 実行 | エラー 1行を stderr へ出力し、終了コード 1 で終了する |
| `--json` がある | 出力 | 単一の JSON を stdout へ出力する |
| `--json` が無い | 出力 | Markdown を stdout へ出力する |
| 試行が失敗し、経路に次の backend がある | 取得 | 失敗した試行を `fallbacks` に記録し、次の backend を試行する |
| 経路の最後の backend の試行が失敗した | 実行 | `Fetch failed: <backend>: <失敗理由>; <backend>: <失敗理由>` の形の 1行を stderr へ出力し、終了コード 1 で終わる。失敗理由は backend ごとに最後に失敗した段のものを、試行順に並べる |

### 経路の選択

URL のパターンは上から順に照合し、最初に一致した経路を使う。path は完全一致と明記したものを除き前方一致で、segment の境界で判定する（`/watch` は `/watch?v=<videoId>` に一致し、`/watchlater` には一致しない）。`<postId>`・`<questionId>`・`<arxivId>`・`<title>` のあとの path は無視する。`<postId>` は英数字、`<questionId>` は数字、`<tweetId>` は数字、`<videoId>` は英数字と `_`・`-`、`<arxivId>` は末尾に `v<n>` を含んでよい。GitHub の `<n>` は 1 以上の整数を表す数字で、先頭の `0` を除いた値を使う。X の検索の `q` と Hacker News の `id` は、値が空の parameter もあるものとして扱い、Hacker News の `id` の値は数字に限らない。例外として、X のユーザーページの `/<user>` は path が 1 segment のときだけ、GitHub の `/<owner>/<repo>` は path が 2 segment のときだけ一致する。

| URL のパターン | 経路 |
| --- | --- |
| Reddit の投稿。host が `reddit.com` または `*.reddit.com` で、path が `/r/<sub>/comments/<postId>` | `reddit` |
| Stack Overflow の質問。host が `stackoverflow.com` または `www.stackoverflow.com` で、path が `/questions/<questionId>` | `stackoverflow` → `camoufox` |
| Stack Exchange の他の全サイトの質問。host が Stack Exchange API のサイト一覧にある本サイトまたは Meta サイトのホスト名で、path が `/questions/<questionId>` | `stackexchange` → `camoufox` |
| YouTube の動画。host が `youtube.com`・`www.youtube.com`・`m.youtube.com`・`music.youtube.com` で path が `/watch` に `v=<videoId>` の parameter を伴うもの、または `/shorts/<videoId>`。あるいは host が `youtu.be` で path が `/<videoId>` | `youtube` |
| X のツイート。host が `x.com`・`twitter.com`（`www.`・`mobile.` の接頭辞を含む。以下同じ）で、path が `/<user>/status/<tweetId>`（`statuses` も同じ） | `login twitter` の Cookie ファイルの存在を確認できたときは `twifork` → `fxtwitter`、それ以外は `fxtwitter` → `twifork` |
| X の検索。path が `/search` で `q` の parameter がある | `twifork` |
| X のユーザーページ。path が `/<user>` で、`<user>` が X の機能ページの名前でない | `twifork` |
| GitHub のリポジトリ。host が `github.com` または `www.github.com` で、path が `/<owner>/<repo>` | `github` → `camoufox` |
| GitHub の Issue・PR・Discussion。同じ host で、path が `/<owner>/<repo>/` のあとに `issues`・`pull`・`discussions` のいずれかと `/<n>` が続く | `github` → `camoufox` |
| GitLab の公開リポジトリ。host が `gitlab.com` で、path が公開プロジェクトのルート `/<namespace>/<project>` に完全一致。`<namespace>` はサブグループを含んでよい。`/-/` 以降はプロジェクトのルートに含めない | `gitlab` → `camoufox` |
| GitLab の公開プロジェクトの Issue・マージリクエスト（MR）。同じ host で、path が上記ルートに、Issue は `/-/issues/<iid>` または `/-/work_items/<iid>`、MR は `/-/merge_requests/<iid>` を続けたものに完全一致。`<iid>` はプロジェクト内の番号（正の整数） | `gitlab` → `camoufox` |
| DEV Community の記事。host が `dev.to` で、path が `/<author>/<slug>` に完全一致。`<author>` は記事を公開したユーザーまたは組織のアカウント名 | `devto` → `camoufox` |
| Hacker News の item。host が `news.ycombinator.com` で、path が `/item` で `id` の parameter がある | `hackernews` |
| Wikipedia の記事。host が `<lang>.wikipedia.org` で、path が `/wiki/<title>` | `wikipedia` |
| arXiv の abs。host が `arxiv.org` で、path が `/abs/<arxivId>` | `arxiv` |
| 上記以外 | `rss` → `camoufox` |

GitLab の Atom フィードや DEV Community の `/feed/<user>` など、両サイトのフィード URL は「上記以外」に該当する。

`rss` の HTTP 要求が失敗したときは、HTTP 要求の失敗理由を記録して `camoufox` へ進む。HTTP 要求が成功しても、応答を RSS / Atom / RDF のいずれとしても解析できない、またはエントリが 0件のときは、`fallbacks` に `{"backend":"RSS","error":"response is not a feed (no RSS/Atom entries)"}` を記録して `camoufox` へ進む。この解析失敗は、全経路が失敗したときの `Fetch failed:` の行には含めない。

X の機能ページの名前は、`home`、`explore`、`notifications`、`messages`、`settings`、`search`、`i`、`compose`、`intent`、`hashtag`、`about`、`privacy`、`tos`、`login`、`signup`、`logout` とする。

### サイト別の取得方法

Camoucat を使わない backend の取得方法を定める。各 HTTP 要求の上限は「タイムアウト」に従う。失敗理由は Camoucat 経路と同じ規則（`timeout` / `http <ステータス>` / `error: <メッセージ>`）に従う。例外として、`twifork` の Cookie が無いときと `github` の Discussion の token が無いときは下表の固定理由を、`rss` の応答をフィードとして解析できないとき（エントリが 0件のときを含む）は「経路の選択」の固定理由を使う。複数の段を持つ backend（`reddit`・`stackoverflow`・`stackexchange`）では、同じ backend の後の段で成功した場合も、次の backend で成功した場合も、失敗した段ごとに `{backend, error}` を `fallbacks` に試行順で含める。成功した backend と同じ `backend` 名が `fallbacks` に現れてよい。例えば Reddit で RSS が HTTP 403 で失敗し embed で成功したとき、`fallbacks` は `[{backend: "Reddit", error: "http 403"}]` になる。`Fetch failed:` の行と MCP のツールエラーの `<理由>` には、backend ごとに最後に失敗した段の理由を使う。

| backend | 取得方法 |
| --- | --- |
| `reddit` | RSS（正規化した URL の末尾に `.rss` を付けた URL。コメントは最大 500件）→ embed（`embed.reddit.com` で正規化した URL と同じ path）→ oEmbed（`www.reddit.com/oembed`）の順で取得する。前の段が失敗したときだけ次の段を試す |
| `stackoverflow`、`stackexchange` | Stack Exchange API で入力 URL のサイトの質問と回答、各投稿の投票スコア（`score`）、各回答がベストアンサー（`accepted`）かどうかを取得する。回答は投票順・1ページ 100件・最大 500件。API が `backoff` を返したときは指定された秒数だけ待つ。API が失敗したときは同じサイトの質問フィード（正規化した URL と同じ host の `/feeds/question/<questionId>`）で質問と回答を取得する |
| `youtube` | `yt-dlp` でメタデータと字幕 URL を取得する。字幕は手動字幕を優先し、無ければ自動字幕にする。言語は `ja` → `en` の順で、利用可能なものを使う。字幕の VTT を plain text に変換する。字幕を取得できないときは失敗にせず、字幕なしで出力する |
| `fxtwitter` | `api.fxtwitter.com/status/<tweetId>` で本文・統計・メディア・引用ツイートを取得する |
| `twifork` | `login twitter` が保存した Cookie で認証する。ツイートでは本文とリプライ、ユーザーページではツイート一覧、検索では検索結果を取得する。Cookie が無いときは `No Twitter cookies found. Run: stealthweb login twitter` を理由に失敗する |
| `github` | REST API でリポジトリのメタデータと README、Issue・PR の本文とコメントを取得する。Issue・PR の通常コメントと PR のレビューコメントは、それぞれ API が返す順に先頭 500件まで取得する。Discussion は GraphQL で本文とコメントを取得し、token が必須である。token が無いときは `GitHub discussions require a GITHUB_TOKEN (or GH_TOKEN)` を理由に失敗する |
| `gitlab` | GitLab REST API でリポジトリのメタデータと README、Issue・MR の本文を取得する。README が存在しない場合はメタデータだけで成功とする。Issue・MR のコメント（返信を含む）は GitLab GraphQL API で取得する。いずれも API キーは不要とする |
| `devto` | Forem API で記事本文とコメント（返信を含む）を取得する |
| `hackernews` | Algolia API（`hn.algolia.com/api/v1/items/<itemId>`）でタイトル・ポイント・コメントツリーを取得する |
| `wikipedia` | MediaWiki action API で plain text の本文を取得する |
| `arxiv` | arXiv API でタイトル・著者・カテゴリ・abstract を取得する |
| `rss` | 入力 URL をそのまま取得し、RSS / Atom / RDF のいずれかとして解析する。エントリは最大 20件。いずれとしても解析できない、またはエントリが 0件のときは結果を返さず、次の backend へ進む（`fallbacks` の扱いは「経路の選択」の `rss` の規定による） |

### `url` の正規化

Markdown の `- URL:`・`- Permalink:` と `--json` の `url` には、経路ごとに次の値を使う。

| 経路 | 値 |
| --- | --- |
| `reddit` | `https://www.reddit.com/r/<sub>/comments/<postId>/`（slug があれば `<slug>/` を続ける） |
| `stackoverflow`、`stackexchange` | `https://<host>/questions/<questionId>`（`www.stackoverflow.com` は `stackoverflow.com` とする） |
| `youtube` | `https://www.youtube.com/watch?v=<videoId>` |
| `fxtwitter`、ツイートの `twifork` | `https://x.com/<user>/status/<tweetId>` |
| ユーザーページ・検索の `twifork` | 入力 URL |
| `github` | リポジトリは `https://github.com/<owner>/<repo>`。Issue・PR・Discussion は `https://github.com/<owner>/<repo>/` のあとに `issues`・`pull`・`discussions` のいずれかと `/<n>`（先頭の `0` を除いた値）を続けた URL |
| `gitlab`、`devto` | API が返すプロジェクト・Issue・MR・記事の Web ページの URL |
| `hackernews` | `https://news.ycombinator.com/item?id=<itemId>` |
| `wikipedia` | `https://<lang>.wikipedia.org/wiki/<title>` |
| `arxiv` | `https://arxiv.org/abs/<arxivId>`（末尾の `v<n>` は除く） |
| `rss` | 入力 URL |
| `camoufox` | リダイレクト後の最終 URL |

### Camoucat 経路

「経路の選択」で `camoufox` を含む経路では、直前の backend のすべての段が失敗したときに Camoucat で入力 URL を開く。

| 条件・状態 | 操作 | 結果 |
| --- | --- | --- |
| 実行 | 取得 | ページを開き（`DOMContentLoaded` まで）、`load` を最大 5秒待ち、`networkidle` を最大 5秒待つ。待っている間 250ms ごとに challenge / captcha を検査し、検出したら待ちを打ち切る。取得した HTML を trafilatura に渡し、本文の Markdown を出力する |
| challenge / captcha ページを検出した | 取得 | 新しいコンテキストで 1回だけ再試行する。再試行でも検出したら、理由 `captcha` で失敗とする |
| ページ open が失敗した | 取得 | 新しいコンテキストで 1回だけ再試行する。ブラウザとの接続が切れたときは常駐ブラウザに接続し直して再試行する。再試行も失敗したら、理由 `timeout`（タイムアウトのとき）または `error: <メッセージ>`（それ以外のとき）で失敗とする |
| ページ open 後の HTTP ステータスが 4xx・5xx | 取得 | 再試行せず、理由 `http <ステータス>` で失敗とする |
| trafilatura が本文を返さない | 取得 | 再試行せず、理由 `no content` で失敗とする |
| 本文の抽出で例外が送出された | 取得 | 再試行せず、理由 `error: <メッセージ>` で失敗とする |

### Markdown の出力

サイト別の backend と `rss` は、`- URL:` または `- Permalink:` の行（どちらを出すかは以下のとおり）に「`url` の正規化」の値を置き、次の構造をとる。値を取得できたフィールドだけを出力し、取れなかったフィールドの行は出力しない。`<title>` が取れないときは `# <title>` の行と `### <番号>. <title>` の行を、`<author>` が取れないときは `- Author:` の行と `### <番号>. <author>` の行を出力しない。Stack Exchange（Stack Overflow を含む）の回答は、`accepted` または `score` があるときは `### <番号>. (<括弧内の項目>)` を出力する。

- Reddit
  - ヘッダー行は `# <title>`、`- Author:`、`- Permalink:`、`- Updated:`（feed の更新日時を取得できたとき）、`- Comments:`（常に出力。feed を取得できたときは `<n> fetched`、feed に表示コメント数があるときは `<n> fetched / <m> displayed`、取得できなかったときは `unavailable`。embed から表示コメント数が取れるときは `unavailable (Reddit displays <m>)`）
  - `## Post` に投稿本文、`## Comments (<n> retrieved)`（feed を取得できたとき）にコメントを置く。コメントは `### <番号>. <author>` で、コメントのスコアと返信階層は RSS に無い旨の注記を入れる
- Stack Exchange（Stack Overflow を含む）
  - ヘッダー行は `# <title>`、`- Author:`、`- Permalink:`。API で取得できたときは `- Score:`、`- Answers: <n> retrieved / <total> total`、`- Tags:` を加える
  - `## Question` に質問本文、`## Answers (<n> retrieved)` に回答を置く。回答は `### <番号>. <author>` で、accept 済みの回答は `accepted`、score のある回答は `score <n>` を括弧内にカンマ区切りで添える。フィードだけで取得したときは、score・accepted・投票順が取れない旨の注記を入れる
- YouTube
  - ヘッダー行は `# <title>`、`- Channel:`、`- URL:`、`- Published:`（upload_date が取れたとき）、`- Duration:`、`- Views:`（取れたとき）
  - `## Description` に説明、`## Transcript` に字幕の plain text を置く。字幕が無いときは `## Transcript` の下に `No subtitles available` を置く
- ツイート（`fxtwitter`、ツイートの `twifork`）
  - ヘッダー行は `# <author name> (@<screen_name>)`、`- Posted:`（ISO 8601。取れたとき）、`- URL:`、`- Stats:`（likes・retweets・replies のうち取れたものを `, ` で連結）
  - `## Tweet` に本文を置く。メディアがあるときは本文の後に `- Media: <url>` を 1行ずつ、投票があるときは `## Poll` に選択肢と票数、引用ツイートがあるときは `## Quoted tweet` に著者と本文を置く
  - `twifork` のときは、`## Replies (<n> retrieved)` と `### <番号>. <author> (@<screen_name>)` のリプライを続ける
- X のユーザーページ・検索（`twifork`）
  - ヘッダー行は `# <header>`（ユーザーページは `<name> (@<screen_name>)`、検索は `Twitter search: <query>`）、`- URL:`。Cookie から取得した情報があれば補足する
  - `## Tweets (<n> retrieved)` に、`### <番号>. <author> (@<screen_name>)` と本文を置く。メディア URL があるときは `- Media: <url>` を置く
- GitHub のリポジトリ
  - ヘッダー行は `# <owner>/<repo>`、`- Author:`（owner の login）、`- URL:`、`- Description:`（あれば）、`- Stars: <n>`、`- Language:`（あれば）
  - `## README` に README の原文を置く。README が無いときは `No README found` を置く
- GitHub の Issue・PR・Discussion
  - ヘッダー行は `# <title>`、`- Author:`、`- URL:`、`- State:`（PR は `open` / `closed` / `merged`）、`- Labels:`（あれば）
  - `## Body` に本文、`## Comments (<n> retrieved)` にコメントを置く。コメントは `### <番号>. <author>` で、issue comments を先に、PR はその後に review comments を置く。Discussion も同じ構造を使う
- GitLab のリポジトリ
  - ヘッダー行は `# <namespace>/<project>`、`- URL:`、`- Description:`（あれば）
  - `## README` に README の原文を置く。README が無いときは `No README found` を置く
- GitLab の Issue・MR、DEV Community の記事
  - ヘッダー行は `# <title>`、`- Author:`、`- URL:`
  - Issue・MR は `## Body`、記事は `## Article` に本文を置く。`## Comments (<n> retrieved)` に、コメントごとに `### <番号>. <author>` と本文を置く
- Hacker News
  - ヘッダー行は `# <title>`、`- Author:`、`- URL:`、`- Link:`（item がリンクを持つとき）、`- Points: <n>`、`- Comments: <n>`
  - item に投稿本文があるときは `## Post` に投稿本文を置く
  - `## Comments (<n> retrieved)` に、`### <番号>. <author>` と本文を置く。返信は `> ` を前置して 1段ごとにインデントする
- Wikipedia
  - ヘッダー行は `# <title>`、`- URL:`、`- Summary:`（`extract` の最初の空でない 1 行）
  - `## Article` に plain text の本文を置く
- arXiv
  - ヘッダー行は `# <title>`、`- Authors:`、`- URL:`、`- Published:`、`- Updated:`、`- Categories:`、`- Comments:`（あれば）
  - `## Abstract` に abstract を置く
- RSS
  - ヘッダー行は `# <feed title>`、`- URL:`、`- Entries: <n> retrieved`
  - `## Entries (<n> retrieved)` に、エントリごとに `### <番号>. <title>`、`- Author:`（あれば）、`- Published:`（あれば）、`- Link:`、本文（summary / content）を置く

Camoucat 経路の出力は、1行目に `# <title>`、3行目に `- URL: <url>` を置き、空行を 1つ挟んで trafilatura が返した本文を置く。`<title>` は trafilatura が返す metadata の title とする。`title` が無いときは `# <title>` 行とその次の空行を出力せず、1行目を `- URL: <url>` にする。trafilatura が返した本文の 1行目が `# <title>` であるときは、その行とその次の空行を本文から除く。除いたあとに本文が無くなったときは、`- URL: <url>` の行で終わる。

```text
# <title>

- URL: <url>

<body>
```

### `--json` の出力

```json
{
  "url": "<url>",
  "backend": "<成功した backend>",
  "title": "<title>",
  "body": "<本文の Markdown>",
  "tookMs": <成功した試行の所要時間（ミリ秒）>,
  "fallbacks": [
    { "backend": "<backend>", "error": "<失敗理由>" }
  ]
}
```

`url` は「`url` の正規化」の値、`body` は「Markdown の出力」の Markdown とする。`title` は `body` から抽出する。最初の `# <text>` 見出し、なければ最初の `## <数字>. <text>` / `### <数字>. <text>` 見出しのテキスト（前後の空白を除く）を使い、該当する見出しが無ければ `title` を省略する。`fallbacks` は、成功した試行より前に失敗した試行ごとに（同じ backend の再試行を含む）試行順に並べる。複数の段を持つ backend では「サイト別の取得方法」に従い、試行単位ではなく失敗した段ごとに記録する。失敗した先行試行も失敗した段も無いときは `fallbacks` を省略する。

#### JSON の `backend` の値

`backend` と `fallbacks[].backend` には次の表示名を使う。`Fetch failed:` の行には経路の名前を使う。

| 経路の名前 | 表示名 |
| --- | --- |
| `reddit` | `Reddit` |
| `stackoverflow` | `StackOverflow` |
| `stackexchange` | `StackExchange` |
| `youtube` | `YouTube` |
| `fxtwitter` | `Twitter` |
| `twifork` | `Twitter` |
| `github` | `GitHub` |
| `gitlab` | `GitLab` |
| `devto` | `DEV Community` |
| `hackernews` | `HackerNews` |
| `wikipedia` | `Wikipedia` |
| `arxiv` | `arXiv` |
| `rss` | `RSS` |
| `camoufox` | `camoufox+trafilatura` |

## `stealthweb login twitter`

Camoucat で X のログイン画面を開き、利用者がブラウザで手動でログインしたら、その Cookie を保存する。保存した Cookie は `fetch` の `twifork` が使う。CLI は認証情報を受け取らない。Linux・macOS・Windows で動く。

### OS ごとの準備と終了

| OS | 準備 | 終了時（成否にかかわらず） |
| --- | --- | --- |
| Linux | 空きのディスプレイ番号で `Xvfb` を起動する。そのディスプレイで `x11vnc` を接続拒否の状態で起動する。下記の待受確認に成功したら接続受付を開く。ブラウザをそのディスプレイへ headed で起動する。準備ができた時点で状態ファイルを書く | ブラウザ、`x11vnc`、`Xvfb` を止める。止まったことを確認できたら状態ファイルを削除する。確認できなかったときは状態ファイルを残す |
| macOS・Windows | ブラウザを実画面へ headed で起動する。`Xvfb`・`x11vnc`・状態ファイル・ログファイルは使わず、二重起動も防がない | ブラウザを閉じる |

### 状態ファイルとログファイル

Linux の `login twitter` は、`Xvfb`・`x11vnc`・ブラウザの準備ができた時点で、自分のプロセス ID、`x11vnc` と `Xvfb` のプロセス ID、ディスプレイ番号を、state directory の `login-twitter.json` へ書く。`display show` / `display hide` は、ログイン画面の `x11vnc` をこのファイルで特定する。

Linux の `login twitter` が起動した `Xvfb` と `x11vnc` の出力は、state directory の `login-twitter.log` へ追記する。`login twitter` 自身の stderr はログファイルに書かず、そのまま出力する。

Linux の `login twitter` と `display` は、記録したプロセスを PID だけでなく、所有者・実行ファイル・起動時刻で識別する。PID が別のプロセスに再利用されていれば、元のプロセスは終了したものとして扱い、別のプロセスは操作しない。

### 画面共有の待受確認

`login twitter` と `display show` は、接続受付を開く前に、`127.0.0.1:5900` で待ち受けていることを確認する。IPv4・IPv6 の 5900 番ポートの待受先がすべてループバックで、待受プロセスがすべて対象の `x11vnc` であることも確認する。確認できなければ接続受付を開かず、エラー 1行を stderr へ出力し、終了コード 1 で終了する。

### 振る舞い

| 条件・状態 | 操作 | 結果 |
| --- | --- | --- |
| 実行 | 起動 | OS ごとの準備を行い、`https://x.com/login` を開く |
| Linux で PATH に `Xvfb` または `x11vnc` が無い | 実行 | 未対応である旨をエラー 1行として stderr へ出力し、終了コード 1 で終了する |
| Linux で同じ state directory を使う `login twitter` が準備中、または状態ファイルに記録された `login twitter` が生存している | 実行 | `login twitter is already running.` を stderr へ出力し、終了コード 1 で終了する |
| Linux で記録された `login twitter` の同一性を判定できない | 起動 | 状態ファイルを残し、エラー 1行を stderr へ出力して終了コード 1 で終了する |
| Linux で状態ファイルがあるが、記録された `login twitter` のプロセスが生存していない | 起動 | 記録された `x11vnc` と `Xvfb` のプロセスが生存していれば止める。止められたことを確認できたら状態ファイルを削除して続行する。確認できないプロセスがあれば状態ファイルを残し、エラー 1行を stderr へ出力して終了コード 1 で終了する |
| Linux でポート 5900 が既に使われている | 起動 | `VNC port 5900 is already in use.` を stderr へ出力し、終了コード 1 で終了する |
| Linux で `x11vnc` が上限内に起動しない、または起動に失敗した | 起動 | エラー 1行を stderr へ出力し、終了コード 1 で終了する |
| 準備後 | 待ち合わせ | ログイン待ちである旨を stderr へ出力する。Linux ではあわせて、VNC クライアントで VNC の接続先へ接続できる旨と、`stealthweb display show` / `stealthweb display hide` で共有を開閉できる旨を出力する。x.com または twitter.com のいずれかのドメインの Cookie に `auth_token` が現れるまで検査する |
| `auth_token` を確認した | 保存 | x.com と twitter.com の Cookie を `{<name>: <value>}` の JSON にして、cache directory の `twitter-cookies.json` へ保存する（既にあれば上書きする。同名の Cookie があるときは、x.com の値が空でなければ（`auth_token` は空白のみでなければ）x.com の値を使う）。`Logged in. Cookies saved to <path>` を 1行 stdout へ出力し、終了コード 0 で終了する |
| ログイン待ちが上限の 10分に達した | 実行 | エラー 1行を stderr へ出力し、終了コード 1 で終了する |
| 実行中に SIGINT / SIGTERM / SIGHUP を受け取った | 終了 | 処理を完了せず、OS ごとの表の「終了時」に従ってプロセスを止め、終了コード 130（SIGINT）、129（SIGHUP）、143（SIGTERM）で終わる |

## `stealthweb display show` / `stealthweb display hide`

`display` は Linux で既存の仮想ディスプレイを VNC で共有する。`serve` の自動操作は Playwright クライアント側で一時中断する。利用者は共有中のブラウザを手動操作できる。`show` / `hide` はブラウザを再起動せず、ページと Playwright の接続を維持する。共有終了後は手動操作の結果を保った同じセッションで自動操作を再開できる。

`show` の候補は、同じ state directory の状態ファイルで確認できる、稼働中の `login twitter` と仮想ディスプレイを使う各 `serve` の画面。ポートや起動順で優先しない。終了済みのプロセスと headless のブラウザは候補に含めない。

`hide` の対象は、同じ state directory の `login twitter` または `serve` に属し、ポート 5900 で待ち受けていると確認できた `x11vnc`。他に未共有の画面があっても、その待受だけを操作する。

`serve` の画面では、その server が現在使っている `Xvfb` と、その画面の共有のために `show` で起動した `x11vnc` の両方の同一性を確認する。ディスプレイ番号の一致だけでは対象とみなさない。`x11vnc` の出力は対象の `serve-<port>.log` に追記し、`display` の stdout・stderr には流さない。

| 条件・状態 | 操作 | 結果 |
| --- | --- | --- |
| Linux 以外である、または PATH に `x11vnc` が無い | `show` / `hide` | 理由を示して失敗する |
| 候補が無い、複数ある、または状態ファイルの破損などで対象を一意に確認できない | `show` | 共有状態を変えず、理由を示して失敗する |
| 候補が 1つで、対象の `x11vnc` が稼働中 | `show` | 「画面共有の待受確認」後に接続受付を開く。既に受付中の場合も含め、VNC の接続先を 1行 stdout へ出力する |
| 唯一の候補が `serve` で、対象の `x11vnc` は未起動、ポート 5900 は空き | `show` | その画面で `x11vnc` を接続拒否の状態で起動する。「画面共有の待受確認」後に接続受付を開き、VNC の接続先を 1行 stdout へ出力する |
| 共有対象の `x11vnc` を確認できず、新規起動の条件も満たさない | `show` | 他の画面やプロセスを操作せず、理由を示して失敗する |
| 対象の待受を一意に確認できない（待受が無い場合を含む） | `hide` | `x11vnc` を起動せず、他の画面やプロセスを操作せずに失敗する |
| `login twitter` の `x11vnc` が稼働中 | `hide` | 新しい接続を拒否し、接続中のクライアントをすべて切断する。`x11vnc` は止めない |
| `serve` の `x11vnc` が稼働中 | `hide` | 新しい接続を拒否し、接続中のクライアントをすべて切断する。`x11vnc` を止め、ログイン画面の共有に使えるようポート 5900 を解放する |
| `x11vnc` が上限内に起動しない、起動に失敗した、または接続受付の開閉に失敗した | `show` / `hide` | 理由を示して失敗する。`show` で起動した `x11vnc` はその `show` が失敗したら止める |

## `stealthweb serve`

`serve` は foreground で server を動かし、`serve start` は server をバックグラウンドで起動し、`serve stop` は起動済みの server を止め、`serve restart` は止めてから起動し直す。4つは同じ server を扱う。

### 共通の規定

- ws エンドポイント: `--port` が無ければポート 9379、あればポート `<port>` で待ち受ける。ws エンドポイントは `ws://127.0.0.1:<port>/camoufox` になる
- 画面共有: server 起動時は非公開。共有中に server が終了したら、その画面の VNC 接続をすべて切断して待受を終了する。再起動後の画面に共有を引き継がない
- 状態ファイル: server は ws エンドポイントの準備ができた時点で、自分のプロセス ID、ブラウザのプロセス ID、Playwright server（Node 子プロセス）のプロセス ID、ws エンドポイント（仮想ディスプレイを使うときは `Xvfb` のプロセス ID も）を、state directory の `serve-<port>.json` へ書く。終了するとき、ブラウザ・Playwright server・`Xvfb` の停止を確認できたら削除する。確認できなかったときは残す
- ログファイル: `serve start` が起動した server では、server 自身と `Xvfb` と Playwright server（Node 子プロセス）の stderr を、state directory の `serve-<port>.log` へ追記する。foreground の `serve` では、これらをログファイルに書かず、stderr へそのまま出力する
- 停止: `serve stop`、`serve restart` の停止、foreground の `serve` が終了シグナルを受けたときは、その server のブラウザを使っている `search` と `fetch` が無くなるまで待ってから server の終了を要求する。待ちの間に新たに使い始めた `search` や `fetch` も使い終わるまで待つ。強制終了は、`search` や `fetch` がその server のブラウザを使っていないときだけ行う

### `stealthweb serve`

| 条件・状態 | 操作 | 結果 |
| --- | --- | --- |
| 実行 | 起動 | Playwright server を起動する。準備ができたら ws エンドポイントを 1行 stdout へ出力し、終了シグナルを受けるまで待ち続ける |
| ブラウザ（仮想ディスプレイを含む）の起動が上限を超えた、または失敗した、または状態ファイルを書けなかった | 起動 | エラー 1行を stderr へ出力し、終了コード 1 で終了する |
| ポートが既に使われている | 起動 | `Port <port> is already in use. Use --port to choose another port.` を stderr へ出力し、終了コード 1 で終了する |
| SIGINT / SIGTERM / SIGHUP を受け取った | 終了 | 共通の規定の「停止」に従って `search` と `fetch` の利用が終わるのを待ってから、Playwright server とブラウザを閉じ、`Xvfb` を止め、終了コード 0 で終了する |
| ブラウザが異常終了した | 終了 | エラー 1行を stderr へ出力し、終了コード 1 で終了する。ブラウザを起動し直さない |

### `stealthweb serve start`

同じ state directory とポートを使う `serve start` が重なった場合、後続は先行の起動処理が終わってから状態ファイルを確認し、下表に従う。先行が起動した server が稼働中なら、その ws エンドポイントを返す。異なるポートの起動は互いに待たない。

| 条件・状態 | 操作 | 結果 |
| --- | --- | --- |
| 新たに server を起動する必要がある | 起動 | `stealthweb serve`（`--port` をそのまま渡す）をバックグラウンドで起動する |
| Camoucat 本体が導入済みである | 起動 | 状態ファイルができるか、バックグラウンドの server が終了するか、「タイムアウト」の上限に達するまで待つ。状態ファイルができたら ws エンドポイントを 1行 stdout へ出力し、`Log: <ログファイルの path>` を stderr へ出力し、終了コード 0 で終わる |
| Camoucat 本体が未導入である | 起動 | `Log: <ログファイルの path>` と、導入に数分を要することを stderr へ出す。上限を設けずに、状態ファイルができるかバックグラウンドの server が終了するまで待つ。状態ファイルができたら ws エンドポイントを 1行 stdout へ出力し、終了コード 0 で終わる |
| 状態ファイルがあり、記録されたプロセスが stealthweb の `serve` として生存している | 起動 | 新たに起動せず、記録された ws エンドポイントを 1行 stdout へ出力し、`Log: <ログファイルの path>` を stderr へ出力し、終了コード 0 で終わる |
| 状態ファイルがあるが、読めても内容を解析できない（壊れている）、記録されたプロセスが生存していない、または stealthweb の `serve` でない | 起動 | 状態ファイルに記録されたブラウザ・Playwright server・`Xvfb` のプロセスが生存していれば、それらを止める。止められたことを確認できたら状態ファイルを削除して新たに起動する。確認できないプロセスがあれば状態ファイルを残し、エラー 1行を stderr へ出力して終了コード 1 で終了する。状態ファイルを JSON として解析できないときは、記録されたプロセスは無いものとして扱う |
| バックグラウンドの server が起動に失敗して終了した | 起動 | その server が stderr に出したエラー 1行を stderr へ出力し、終了コード 1 で終了する。server がエラーを出さずに終了したときは `Background server exited before it was ready.` を、server を起動できないときはそのエラーの内容を、1行の stderr へ出力し、終了コード 1 で終了する |
| Camoucat 本体が導入済みで、待ちが「タイムアウト」の上限に達した | 起動 | バックグラウンドの server を止め、エラー 1行を stderr へ出力し、終了コード 1 で終了する |
| 待っている間に SIGINT / SIGTERM / SIGHUP を受け取った | 起動 | 自分が起動したバックグラウンドの server があれば止める。先行の `serve start` が起動した server は止めない。終了コード 130（SIGINT）、129（SIGHUP）、143（SIGTERM）で終わる |

バックグラウンドの server は、`start` の終了後も動き続ける。

### `stealthweb serve stop`

| 条件・状態 | 操作 | 結果 |
| --- | --- | --- |
| 実行 | 停止 | `--port` のポート（無ければ 9379）の状態ファイルを読み、記録されたプロセスが stealthweb の `serve` であれば、共通の規定の「停止」に従って `search` と `fetch` の利用が終わるのを待ってから終了を要求する。プロセスの終了を 10秒待ち、終わなければ、共通の規定の「停止」に従って `search` と `fetch` の利用が終わるのをもう一度待ってから `serve` のプロセスを強制終了し、2秒待つ。ブラウザ・Playwright server・`Xvfb` のプロセスが残っていれば止める。それらの終了を確認できたら状態ファイルを削除し、終了コード 0 で終わる。確認できないプロセスがあれば状態ファイルを残し、エラー 1行を stderr へ出力して終了コード 1 で終わる |
| 状態ファイルが無い | 停止 | 何もせず終了コード 0 で終わる |
| 状態ファイルがあるが、読めても内容を解析できない（壊れている）、記録されたプロセスが生存していない、または stealthweb の `serve` でない | 停止 | 状態ファイルに記録されたブラウザ・Playwright server・`Xvfb` のプロセスが生存していれば、それらを止める。止められたことを確認できたら状態ファイルを削除して終了コード 0 で終わる。確認できないプロセスがあれば状態ファイルを残し、エラー 1行を stderr へ出力して終了コード 1 で終わる。状態ファイルを JSON として解析できないときは、記録されたプロセスは無いものとして扱う |
| プロセスの終了を確認できない | 停止 | 状態ファイルを削除せず、エラー 1行を stderr へ出力し、終了コード 1 で終了する |

### `stealthweb serve restart`

| 条件・状態 | 操作 | 結果 |
| --- | --- | --- |
| 実行 | 停止 → 起動 | `serve stop`（`--port` を渡す）を行う。終了コード 0 で終わったら、`serve start`（`--port` を渡す）を行う。出力と終了コードは、それぞれの規定に従う |
| `serve stop` が終了コード 1 で終わった | 実行 | 起動せず、`serve stop` の出力のまま終了コード 1 で終わる |

## `stealthweb browse`

`open` のブラウザ接続先を除き、`browse` より後の引数とオプションは順序と値を保って内蔵 CLI に渡す。セッションの選択（`-s=<session>` や省略時の既定セッション）を含め、その解釈は内蔵 CLI に従う。内蔵 CLI の stdout、stderr、終了コードをそのまま返す。

| 条件・操作 | 結果 |
| --- | --- |
| `--help`、`--version` などブラウザを必要としない操作 | server の起動やブラウザの導入・接続をせずに実行する |
| `open [url]` でセッションを開く | `serve start` の規定で稼働中の server を使い、未起動なら起動する。常駐ブラウザに自動接続し、利用者の設定に別の接続先があっても常駐ブラウザの ws エンドポイントを優先する。URL があればそのページを開く |
| server の自動起動に失敗した | エラー 1行を stderr へ出力し、終了コード 1 で終わる |
| 開いたセッションで `snapshot` や `click <target>` を実行する | コマンドをまたいで同じセッションのページを操作する |
| `close` を実行する | 選択したセッションだけを閉じる。他のセッションや実行中の検索・取得は継続する |

server の自動起動や稼働確認で `serve start` が返す ws エンドポイントと `Log:` の行は出力しない。`stealthweb browse` は `search` と `fetch` の枠を使わない。

## `stealthweb mcp`

MCP クライアントから `search` と `fetch` を使うための MCP サーバーを、stdio transport で foreground で動かす。

### セッション

- クライアントが `stealthweb mcp` を子プロセスとして起動し、UTF-8 の改行区切り JSON-RPC メッセージを stdin / stdout で交換する。stdout は MCP メッセージ専用とし、診断・Camoucat 本体のダウンロードログ・ブラウザの起動ログは stderr へ出す
- サーバー識別名は `stealthweb` とし、`tools/list` で `search` と `fetch` を返す。`initialize` と `tools/list` には、ブラウザの起動やダウンロードを待たずに応答する
- stdin の EOF を受けたら、受付を終え、枠の空き待ちと処理中の呼び出しをすべて中止し、終了コード 0 で終了する。SIGINT / SIGTERM / SIGHUP を受けたときは同じく中止し、「出力先と終了コード」の終了コードで終了する
- ツール呼び出し単位のエラーで MCP セッションは閉じない

### ブラウザの運用

同じ MCP セッション内でもツール呼び出しを並行して処理する。ブラウザが必要な呼び出しは「常駐ブラウザの利用」に従う。`search` では切断で失敗した engine だけを「engine ごとの試行」に従って再試行する。

### ツールの入力

| ツール | `inputSchema` | 枠を取る前に行う検証 |
| --- | --- | --- |
| `search` | `query`（必須、文字列）、`lang`（任意、文字列） | `query` が空白だけではない |
| `fetch` | `url`（必須、文字列） | 前後の空白を除いた `url` が `http:` または `https:` の絶対 URL |

`inputSchema` はいずれも `type: "object"` で、表に無いプロパティは受け付けない。`lang` は CLI の `--lang` と同じ意味とする。

### ツールの出力

`search` ツールの検索と `fetch` ツールの取得は、CLI の `search` / `fetch` と同じ規定（全 engine の並列試行と統合、challenge / captcha の再試行、経路の選択、タイムアウト、出力の形式）に従う。CLI の stdout / stderr や終了コードをツールの応答へ流用しない。

| ツール | `structuredContent` と `outputSchema` | `content` |
| --- | --- | --- |
| `search` | CLI の `--json` と同じオブジェクト。`query`・`engines`・`tookMs`・`results` は必須、`errors` は任意とする。`outputSchema` は各結果の必須フィールドを含めてこの形を定義する | CLI の `--json` が無いときと同じ Markdown の `type: "text"` のブロック 1個 |
| `fetch` | CLI の `fetch --json` と同じオブジェクト。`url`・`backend`・`body`・`tookMs` は必須とし、`title` と `fallbacks` は任意とする。`outputSchema` はこの形を定義する | CLI の `--json` が無いときと同じ Markdown の `type: "text"` のブロック 1個 |

### エラーとタイムアウト

| 条件・状態 | 結果 |
| --- | --- |
| 未知のツール、または `tools/call` のメッセージ自体が不正 | JSON-RPC のエラーで返す。ブラウザは起動しない |
| 既知のツールに不正な引数を渡した | ツールエラーで、修正すべき引数を返す。ブラウザは起動しない |
| `search` の全 engine が失敗した | ツールエラーで、CLI の `Search failed:` の行と同じ内容を返す |
| `fetch` が失敗した | ツールエラーで、CLI の `Fetch failed:` の行と同じ内容を返す |
| `search` の再試行に必要な常駐ブラウザへの再接続に失敗した | 該当する engine だけの失敗として扱う。理由はタイムアウトなら `timeout`、それ以外なら `error: <メッセージ>` とする。成功済みの結果は維持する |
| サーバー側の呼び出し全体の上限（300 秒）に達した | ツールエラーで、呼び出し全体の `timeout` を返す。新しい試行は開始せず、処理を中止して、呼び出しが使っているブラウザコンテキストを閉じる |
| 枠の空き待ち、または処理中の呼び出しへの `notifications/cancelled` を受けた | 該当する呼び出しを中止する。その呼び出しがブラウザコンテキストを使っていれば、そのコンテキストを閉じる。応答を送る前に中断を受けた呼び出しには結果を返さない。ほかの呼び出しや MCP セッションは閉じない |

ツールエラーは、`isError: true` と理由を記載した `content` のテキストブロック 1個で返し、`structuredContent` は付けない。

300 秒は、有効な呼び出しを受け付けた時点から結果を確定するまでの上限で、枠の空きを待つ時間、Camoucat 本体の初回の導入、ブラウザの起動、検索の並列試行と統合、検索と取得の再試行を含む。各段階の上限（「タイムアウト」の表）が先に達したときは、CLI の規定に従って再試行できる。呼び出し全体の上限では再試行しない。

## `stealthweb setup`

Camoucat 本体を導入し、Linux では Camoucat の起動に必要な共有ライブラリを導入する。共有ライブラリの導入は Debian / Ubuntu 系 Linux で行え、root または sudo を必要とする。それ以外の Linux で不足があるときは、導入に失敗したものとして扱う。導入には `Xvfb` と font も含まれ、導入後の Linux は「ブラウザの表示モード」の `Xvfb` がある行に従う。

| 条件・状態 | 操作 | 結果 |
| --- | --- | --- |
| `CAMOUFOX_EXECUTABLE_PATH` があり、その path がファイルである | 確認 | その path を Camoucat 本体の path として使い、公式 launcher による導入は行わない |
| `CAMOUFOX_EXECUTABLE_PATH` があり、その path がファイルでない | 実行 | エラー 1行を stderr へ出力し、終了コード 1 で終了する |
| `CAMOUFOX_EXECUTABLE_PATH` が無い | 導入 | 「前提と依存」の直列化に従って公式 launcher が Camoucat 本体を確認し、無ければダウンロード・検証・展開する。進捗は stderr へ出力する。導入に失敗したらエラー 1行を stderr へ出力し、終了コード 1 で終了する |
| macOS・Windows | 出力 | `Camoucat is ready at <path>` を 1行 stdout へ出力し、終了コード 0 で終了する |
| Linux で、Camoucat 本体の共有ライブラリがすべて解決できる | 出力 | `Camoucat is ready at <path>` を 1行 stdout へ出力し、終了コード 0 で終了する |
| Linux で、共有ライブラリの不足を判定できない | 実行 | 理由を記したエラー 1行を stderr へ出力し、終了コード 1 で終了する |
| Debian / Ubuntu 系 Linux で、解決できない共有ライブラリがある | 導入 | Playwright の `install-deps firefox` を実行し、その出力を stderr へ出す。sudo の prompt はそのまま出す。成功したら `Camoucat is ready at <path>` を 1行 stdout へ出力し、終了コード 0 で終了する |
| 共有ライブラリの導入に失敗した | 実行 | 不足している共有ライブラリ名を記したエラー 1行を stderr へ出力し、終了コード 1 で終了する |

`<path>` は Camoucat 本体の実行ファイルの path とする。
