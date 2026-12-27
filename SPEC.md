# monomi CLI spec

コマンド `monomi` の仕様。サブコマンド `search` / `fetch` / `crawl` / `display` / `server` / `browse` / `skill` / `mcp` / `setup` を持ち、人間とコーディングエージェントが、ロボット検出を受けにくいブラウザ（Camoucat）経由の Web 検索、ページ本文とサイト別の情報の取得、訪問ページの取得・保存とリンク先 URL の収集、常駐ブラウザの Playwright server の公開と操作、Playwright で操作中のブラウザの画面共有、CLI と MCP でのブラウザ操作スキルの配布、MCP クライアントからの検索・取得・リンク先 URL の収集・ブラウザ操作、Camoucat 本体と Linux の共有ライブラリの導入をコマンドラインから行うための CLI。Python パッケージとして配布し、`monomi`（短縮 alias `sweb`）または `uvx monomi` で実行する。読者は、monomi を実装・レビューする開発者と、monomi を使うコーディングエージェントである。

この仕様書は観測できる振る舞いと、本文で指定した実現方法を定める。それ以外の実現方法は実装に委ねる。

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

## 記載粒度

この仕様書は、対象の条件ごとに外部から観測できる結果を一意に定める。実現方法は実装に委ねる。「固定する方式」に挙げた方式は合意済みの制約であり、実装もそれに従う。

## 固定する方式

| 項目 | 方式 |
| --- | --- |
| 実装と配布 | Python で実装し、`uv` と `pyproject.toml` で管理されるパッケージとして配布する。`requires-python = ">=3.12,<3.15"` とし、`uvx monomi` で実行できる。wheel と sdist の両方に `LICENSE` を同梱する |
| CLI の起動 | サブコマンド固有の処理は引数の解析後に必要なものだけを import する。monomi 自身のヘルプの表示には読み込まない |
| バックグラウンドの server の起動 | Camoucat 本体の導入状況は子プロセスの server だけが確認し、導入が必要なら開始前に親プロセスへ通知する。親プロセスは `camoucat` を import しない |
| 依存の制約 | 検索エンジンや取得対象のサイトの API キー、Go の runtime、利用者による server の事前起動を必要としない |
| ブラウザ | Camoucat 本体の導入と位置の解決には Python 版の公式 launcher `camoucat==0.5.12`（`camoucore` 0.8.3、ブラウザ 159.0-beta.48）を使う。環境変数 `CAMOUFOX_EXECUTABLE_PATH` があればそれを最優先する。ブラウザは Playwright で直接起動し、公式 launcher による fingerprint の生成と適用は行わない |
| Linux の共有ライブラリ | 不足の検出には、Camoucat 本体の導入先の `camoucat-bin` と `libxul.so` を `ldd` に渡し、`not found` になる共有ライブラリを不足とする。導入には Python パッケージ `playwright==1.62.0` の `install-deps firefox`（同パッケージが Firefox のために導入する package の一覧）を使う。package 名の対応表は持たない |
| Linux の仮想ディスプレイ | monomi が `Xvfb` を明示ディスプレイ番号で起動し、ブラウザはそのディスプレイへ headed で起動する。`Xvfb` の `-displayfd` によるディスプレイ番号の自動採番は、`/tmp/.X11-unix` が読み取り専用の環境（WSLg 等）で失敗するため使わない |
| Playwright | `server`、`search`、`fetch`、`crawl`、`monomi browse` は Python パッケージ `playwright==1.62.0` を共用する。`server` は同梱の Node.js と `playwright-core` で Playwright server を起動する。`monomi browse` は同じパッケージの内蔵 CLI（`playwright cli`）を使う。いずれも Node.js、npm、外部の `playwright-cli` の別途導入を必要としない |
| ブラウザ操作スキル | `browse` と同じ Playwright パッケージに同梱された `playwright-cli` スキルを配布時に変換する。MCP では公式の Skills over MCP 拡張（`io.modelcontextprotocol/skills`）を使う |
| 本文抽出 | Python の `trafilatura` に HTML 文字列を渡し、Markdown を得る |
| SERP parser | 全 engine で独自実装の内蔵 parser を使う |
| サイト別の取得 | 「サイト別の取得方法」の表に挙げた API とライブラリを使う。動画は YouTube、SNS は X のみを対象とする |
| 画面共有 | Linux で `Xvfb` と `x11vnc` を使う。`x11vnc` は localhost の 5900 番ポートだけで待ち受ける |
| MCP | 公式の Python MCP SDK（パッケージ `mcp`）を使う。transport はローカルの stdio とする。検索・取得・巡回は CLI の `search` / `fetch` / `crawl` と同じ処理を共有する |
| 外部の playwright-cli からの接続 | server と Playwright の major / minor が一致するクライアントは、config（`.playwright/cli.config.json`）の `browser.remoteEndpoint` に server が公開する ws エンドポイントを指定して接続できる |
| 常駐ブラウザへの接続 | `search`、`fetch`、`crawl`、`monomi browse` は既定ポートの server が公開する ws エンドポイントに接続する |

## 前提と依存

- Camoucat 本体は配布物に同梱しない。本体が無いときは、`setup` の実行時、または server が最初にブラウザを起動するときに、公式 launcher がダウンロード・検証・展開する
- 同じ導入先を使う複数の `monomi` プロセスは、Camoucat 本体の確認、必要な場合の導入、導入後の再確認を一連の処理として 1 プロセスずつ行う。後続のプロセスはこの処理が終わるのを待ってから導入状況を確認し、導入済みなら再ダウンロードしない
- Linux では、Camoucat の起動に GTK3・Pango・NSS・dbus・ALSA と X 系（`libXcomposite`・`libXdamage`・`libXrandr`）の共有ライブラリが要る。共有ライブラリの導入は、利用者が `monomi setup` を実行したときに限る
- `display` は Linux 専用で、PATH に `x11vnc` が要る。VNC クライアントは利用者が用意する
- `fetch` の YouTube は `yt-dlp` を使う。一部の動画では字幕などの解決に外部の JavaScript runtime が必要になる。PATH 上で `yt-dlp` が利用できる Deno（`deno`）、Node.js（`node`）の順に自動選択する。どちらも使えないときは、runtime が必要な動画の取得は失敗する
- `fetch` の GitHub は、次の順で token を探し、最初に取得できた値で API を認証付きで呼ぶ。空文字列と空白だけの値は読み飛ばす。token を取得できないときは REST API を匿名で呼ぶ。Discussion は「サイト別の取得方法」の `github` 行に従う
  1. 環境変数 `GITHUB_TOKEN`
  2. 環境変数 `GH_TOKEN`
  3. GitHub CLI の `gh auth token`（`github.com` のアクティブなアカウント）
- `fetch` の GitLab は、環境変数 `GITLAB_TOKEN`、GitLab CLI（`glab`）の `gitlab.com` 用のログイン情報の順で token を探す。空文字列と空白だけの値は読み飛ばす。最初に取得できた token で REST API と GraphQL API を認証付きで呼ぶ。取得できないときは匿名で呼ぶ
- `mcp` は、MCP クライアントが `monomi mcp` を stdio のサーバーコマンド（`command` が `monomi`、`args` が `["mcp"]`）として起動することを前提とする。クライアント側のツール呼び出しの待機上限は、呼び出すツールに適用されるサーバー側の呼び出し全体の上限（「タイムアウト」の `mcp` の行。`crawl` では `timeout` で指定した秒数）より長くする

## 用語

`search`・`fetch`・`crawl` の共通規定は、CLI のコマンドと MCP のツール呼び出しの両方に適用する。

- engine: 検索エンジン。優先順は `google`（Google）、`startpage`（Startpage）、`duckduckgo`（DuckDuckGo）、`bing`（Bing）、`brave`（Brave）とする
- parser: 検索ページの HTML から結果を取り出す処理
- backend: `fetch` の取得方法の種別。経路の名前と表示名は「JSON の `backend` の値」に示す
- 段: 1つの backend の中で順に試す取得方法の各段階（例: `stackoverflow` の API・質問フィード）。1つの backend が 1つの取得方法だけのとき、段は 1つである
- 経路: `fetch` で、URL のパターンに対応して試行する backend の列。「経路の選択」で定める
- Camoucat 経路: `camoufox` backend による取得。Camoucat でページを描き、HTML または trafilatura で抽出した本文を返す
- 試行: `search` では 1つの engine について、`fetch` では 1つの backend について、結果を得るまでの一連の処理。Camoucat を使う試行は、新しいブラウザコンテキストでページを開き、解析と、Google の `search` では結果 URL の解決までを行う
- challenge / captcha ページ: 「challenge / captcha の検出」の条件に一致するページ
- Akamai の interstitial: 「challenge / captcha の検出」の Akamai の条件に一致するページ
- ws エンドポイント: Playwright server の接続先 URL
- 常駐ブラウザ: 既定のポート（9379）で待ち受ける server が起動して所有する Camoucat
- 枠: 常駐ブラウザを同時に使える `search`・`fetch`・`crawl` の件数。全エージェント合わせて4つ
- VNC の接続先: Linux で server の画面を共有する `x11vnc` の接続先。`127.0.0.1:5900`
- state directory: 全 OS 共通で、`XDG_STATE_HOME` が絶対パスならその直下の `monomi`、それ以外は `~/.local/state/monomi`。`~` はユーザーのホームディレクトリを表す
- ページ要求: `crawl` が起点と訪問候補の文書をブラウザで明示的に open するときの要求。HTTP リダイレクトはブラウザが同じ open でたどるため、その各移動先はページ要求に含めない。`robots.txt` の取得、ページの描画に伴う画像・スクリプトなどのリソース要求、ページ側が自動的に行う通信は含まない

## 共通の振る舞い

### ブラウザの表示モード

| 条件 | 表示モード |
| --- | --- |
| Linux で `Xvfb` がある | 仮想ディスプレイ。monomi が `Xvfb` を空きのディスプレイ番号で起動し、そのディスプレイへ headed でブラウザを起動する。同時に複数起動してもディスプレイ番号が衝突しない番号を選ぶ |
| Linux で `Xvfb` が無い | headless |
| macOS・Windows | headless |

いずれのモードでも実画面にブラウザのウィンドウを表示しない。

### ブラウザの所有

各 server は起動時に専用のブラウザを立ち上げ、所有する。`search`、`fetch`、`crawl`、`monomi browse` は常駐ブラウザを使い回し、利用終了後も server と常駐ブラウザは動き続ける。

server の終了時には、成否にかかわらずブラウザと `Xvfb` を閉じる。閉じたことを確認できなかったときは、その旨を stderr の警告として出力する。stdout と終了コードは変えない。

### 常駐ブラウザの利用

`search` と `crawl` は処理の開始時に、`fetch` は最初に Camoucat 経路を試行するときに、次の手順で常駐ブラウザを使う。Camoucat を使わない backend の試行は、この手順を行わず、枠も使わない。

1. `search`・`fetch`・`crawl` の1件ごとに枠を1つ取る。4つすべてが使われていれば、空くまで待つ
2. `server start` の規定で server の稼働を確認し、稼働していなければ起動する。記録された ws エンドポイントへ接続する。この間は、進捗や警告は stderr へ出力し、ws エンドポイントと `Log:` の行は出力しない
3. `search`・`fetch` は試行ごと、`crawl` はコマンドまたはツール呼び出しごとに新しいブラウザコンテキストを使い、完了・失敗・中止時に閉じる
4. `search`・`fetch`・`crawl` の終了時（成功・失敗・中止のいずれも）に、接続を閉じて枠を放す。server は動き続ける

| 条件・状態 | 結果 |
| --- | --- |
| 最初に常駐ブラウザを使う試行の前に、手順2で server の起動が `server start` の規定で失敗した、または ws エンドポイントへの接続が「タイムアウト」の上限に達した・失敗した | CLI はエラー 1行を stderr へ出力し、終了コード 1 で終わる。MCP はツールエラーで理由を返す。Linux で共有ライブラリの不足によりブラウザを起動できないときは、ツールエラーに `monomi setup` を実行する案内を添える |

`search` と `fetch` の切断後の再試行では、手順2をもう一度行う。server の起動または再接続に失敗したら、その再試行の失敗とし、追加の再試行は行わない。失敗理由はタイムアウトなら `timeout`、それ以外なら `error: <メッセージ>` とする。

`fetch` の Camoucat 経路と `crawl` は、JavaScript や meta refresh などによる同じタブ内の自動遷移を許可する。ポップアップはブラウザの既定設定に従う。ポップアップが開いても、取得・巡回の対象は元のタブだけとする。Service Worker は `fetch` の Camoucat 経路ではブラウザの既定設定に従い、`crawl` ではブロックする。

### タイムアウト

| 対象 | 上限 |
| --- | --- |
| ブラウザ（仮想ディスプレイを含む）の起動（Camoucat 本体の導入を除く） | 60秒 |
| `search`・`fetch`・`crawl` の常駐ブラウザへの接続 | 60秒 |
| 検索ページ・取得対象ページ・`crawl` の訪問ページの open（`DOMContentLoaded` まで） | 30秒。`crawl` の `robots.txt` の取得と `Crawl-delay`・`--interval` の待機を除く |
| `crawl` の `robots.txt` の取得 | リダイレクトを含めて 30秒 |
| 検索結果または challenge / captcha の出現待ち | 各試行で 10秒（250ms 間隔で検査） |
| `search` の Google の opaque なリンクの解決 | リンクごとに 15秒 |
| `fetch` と `crawl` の `load` 待ちと `networkidle` 待ち | 各 5秒 |
| `fetch` と `crawl` の Akamai の interstitial の解除待ち | 初回と再試行でそれぞれ 10秒（250ms 間隔で検査） |
| `fetch` のサイト別 backend の各 HTTP 要求（Stack Exchange API と質問フィード、YouTube の字幕の取得、fxtwitter、GitHub の REST / GraphQL、GitLab の REST / GraphQL、Forem、Algolia、MediaWiki、arXiv、RSS のフィード） | 15秒 |
| `fetch` の YouTube のメタデータと字幕 URL の取得（`yt-dlp`） | 60秒 |
| Linux の `display show` による `x11vnc` の起動完了待ち | 10秒 |
| `server stop` の、終了を要求してからのプロセスの終了待ち | 10秒 |
| `server stop` の、強制終了してからのプロセスの終了待ち | 2秒 |
| `server start` の、バックグラウンドの server の準備完了待ち（Camoucat 本体が導入済みのとき。ブラウザの起動と状態ファイルの書き込みを含む） | 90秒 |
| CLI の `search`・`fetch`・`crawl` の枠の空き待ち | 上限なし。空くまで待つ |
| server の停止（`server stop`・`server restart`・server の終了シグナル）の、`search`・`fetch`・`crawl` がその server のブラウザを使い終わるまでの待ち | 上限なし。使い終わるまで待つ |
| `mcp` の `crawl` 以外のツール呼び出し全体（枠の空き待ち、Camoucat 本体の導入、ブラウザの起動、フォールバック、再試行を含む） | 300秒 |
| `mcp` の `crawl` のツール呼び出し全体（枠の空き待ち、Camoucat 本体の導入、ブラウザの起動、巡回を含む） | `timeout` で指定した秒数。省略時は 3,600秒。上限なし |
| `setup` の Camoucat 本体の導入と共有ライブラリの導入 | 上限なし。完了まで待つ |

### challenge / captcha の検出

ページが次の条件のいずれかに一致するとき、そのページを challenge / captcha ページとする。HTML との照合と URL の path との照合は大文字小文字を区別しない。「HTML のテキスト」は script 要素と style 要素を除いたページの文字列を指す。`search` は対象 engine の条件と Cloudflare の条件を適用し、`fetch` の Camoucat 経路と `crawl` は Cloudflare・Google・Akamai の HTML 条件を適用する。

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
- Akamai: HTML が `id="sec-if-cpt-container"` を含み、`Powered and protected by` と `akamai.com/privacy` のいずれかを含む。`fetch` の Camoucat 経路と `crawl` では、解除を待ってから取得を続ける

### 出力先と終了コード

この節は `monomi browse` 以外のコマンドに適用する。`monomi browse` の引数・出力・終了コードは同名の節に従う。下表はプロセス単位の成功・失敗を定める。`mcp` のツール呼び出し単位の成功・失敗は「`monomi mcp`」節に従う。

| 条件 | 結果 |
| --- | --- |
| 成功 | 結果（Markdown、JSON、ws エンドポイント、VNC の接続先）だけを stdout へ出力し、終了コード 0 で終わる。各サブコマンドの表に stdout への出力が無いときは、stdout には何も出さない |
| 失敗 | エラーの内容を 1行の stderr へ出力し、stdout には何も出さず、終了コード 1 で終わる |
| 進捗や警告（Camoucat 本体のダウンロード、ブラウザの起動ログなど） | stderr へ出力する。stdout には出さない |
| 引数が `--help` だけ | 冒頭の usage を stdout へ出力し、終了コード 0 で終わる |
| 引数がない、未知のサブコマンドを渡した、未知のフラグを渡した、必須引数が不足しているか `<query>` が空文字列である、サブコマンドに余分な位置引数を渡した、値を要求するフラグの値が無い、`--port` の値が 1〜65535 の整数でない、`display` の action が `show` か `hide` の 1つでない、`server` の action が `start`、`stop`、`restart` のいずれか 1つでない | 該当する usage を stderr へ出力し、終了コード 1 で終了する。引数がないときと未知のサブコマンドのときは usage 全体を、それ以外の条件では該当する usage 行（`server` では `server` の 3行、`display` では `display` の 2行）を出力する。usage の 1行目は `usage: ` で始め、2行目以降は 7つの空白で始める |
| `search`・`fetch`・`crawl`・`mcp`・`setup` の実行中に SIGINT / SIGTERM / SIGHUP を受け取った | 処理を中止する。CLI と MCP の `search`・`fetch`・`crawl` は自分が使ったブラウザコンテキストと常駐ブラウザへの接続を閉じて枠を放す。MCP の `browse` は「`monomi mcp`」節の中止時の規定に従う。終了コードは SIGINT なら 130、SIGHUP なら 129、SIGTERM なら 143 とする |

stdout と stderr は UTF-8 で出力する。OS の locale の設定によらない。

値を要求するフラグの直後の引数は `--` 始まりかどうかを検査せず、そのまま値として使う。

## `monomi search "<query>"`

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

## `fetch` と `crawl` の出力形式

成功時は CLI の stdout に単一の JSON オブジェクトを出力する。CLI の `--format` と MCP の `format` は、結果に含める内容を次の値で指定する。

| 値 | 結果 |
| --- | --- |
| `markdown`（既定） | Markdown。`md` も同じ意味とする |
| `html` | JavaScript 実行後の DOM を HTML にしたもの。HTTP 応答の原文ではない |
| `links`（`crawl` のみ） | 発見したリンクの情報のみ |

CLI で形式が不正な場合はブラウザを起動せず、理由を stderr に 1行出力して終了コード 1 で終わる。

## `monomi crawl <url>`

起点 URL から巡回し、訪問したページのリンクを収集する。各ページは JavaScript が有効な常駐ブラウザで開き、描画後のリンクを抽出する。

### 入力と範囲

| 引数 | 規定 |
| --- | --- |
| `<url>` | 起点の `http:` または `https:` の絶対 URL |
| `--depth <n>` | 内部ページの訪問深さの上限。1 以上の整数で、既定は 2 |
| `--external-depth <n>` | 外部ページの訪問深さの上限。1 以上の整数。省略時は外部ページを訪問しない |
| `--internal-host-regex <pattern>` | 内部ホストを判定する Python の正規表現。省略時は起点のホストから先頭の `www.` を除いて正規表現の特殊文字をエスケープし、`^(www\.)?<ホスト>$` を生成する。例えば `www.example.com` と `example.com` の既定値は `^(www\.)?example\.com$` |
| `--include-url-regex <pattern>` | 訪問先を一致する URL に限る Python の正規表現。省略時は限定しない |
| `--exclude-url-regex <pattern>` | 一致する URL を訪問先から除く Python の正規表現。省略時は除外しない |
| `--limit <n>` | 起点を含む最大訪問ページ数。1 以上の整数で、既定は 100 |
| `--respect-robots` | `robots.txt` に従って収集と訪問を制限する。省略時は規則を取得せず、制限を加えない |
| `--concurrency <n>` | 同時に訪問するページ数の上限。1〜4 の整数で、既定は 1 |
| `--interval <sec>` | 同じ巡回・同じオリジンでのページ要求の間に空ける最小秒数。0 以上の数値（小数可）で、既定は 0 |
| `--format <format>` | 「`fetch` と `crawl` の出力形式」に従う |
| `--output-dir <dir>` | 各ページを指定ディレクトリに保存する。空文字列と `links` との併用は入力エラー |

`--internal-host-regex` は小文字に正規化された URL のホスト名だけに検索として照合する。ポート、パス、クエリ、フラグメントは照合しない。一致したホストを内部、不一致を外部とする。指定した正規表現は既定値を置き換える。起点は正規表現に一致しない場合も訪問対象とする。

`--include-url-regex` と `--exclude-url-regex` は訪問先の URL フィルターで、内部・外部を問わず、ブラウザが解決した絶対 URL 全体（クエリとフラグメントを含む）に検索として照合する。両方に一致した場合は指定順にかかわらず除外する。起点そのものには URL フィルターを適用しない。

URL、正規表現、数値または保存指定が不正な場合は、ブラウザを起動せず、理由を stderr に 1行出力し、終了コード 1 で終わる。

### `robots.txt` による制限

`--respect-robots` があるときは、以下の収集・訪問の範囲に入る起点とリンク先について、収集やページへの要求を行う前に許可を確認する。深さ、`--limit`、URL フィルターにより収集だけを行う URL も確認する。外部のリンク先は `--external-depth` の指定にかかわらず収集するため、外部のオリジンの `robots.txt` も確認し、許可された URL だけを収集する。

1回の巡回では、各オリジン（スキーム・ホスト・ポートの組）の `/robots.txt` を最初の確認時に取得する。規則の取得では HTTP リダイレクトを 5回までたどり、取得結果を元のオリジンに適用する。

| `robots.txt` の取得結果 | 判定 |
| --- | --- |
| HTTP 2xx | `User-agent` が `monomi` に一致するグループを合わせ、一致しなければ `*` のグループを使う。グループの選択と `Allow`・`Disallow` の照合は [RFC 9309 §2.2](https://www.rfc-editor.org/rfc/rfc9309#section-2.2) に従う。フラグメントを除くパスとクエリに最長一致する規則を使い、同長なら `Allow` を優先する。該当する規則がなければ許可する |
| HTTP 4xx、取得のタイムアウト、接続エラー | 許可する |
| HTTP 5xx、移動先をたどれない HTTP 3xx | そのオリジンの巡回を見送る |

起点とリンク先のうち、禁止された URL と巡回を見送るオリジンの URL は、訪問せず、訪問数にも収集結果にも含めない。この制限による除外だけでは訪問の失敗としない。起点を除外した場合は空の結果で正常終了する。

HTTP リダイレクトの各移動先には `robots.txt` による制限を適用しない。すべての移動先が深さ、URL フィルター、訪問済みの判定を通過した場合は、着地したページを通常の訪問ページとして扱う。そこで発見したリンク先は、他のページと同じく収集前に許可を確認する。

適用するグループに `Crawl-delay` があれば、同じ巡回・同じオリジンでのページ要求の開始から次の開始まで、指定秒数以上空ける。有効な値は 0 以上の秒数（小数可）で、複数あれば最大値を使う。

### 収集と訪問

1. 起点を内部深さ 0、外部深さ 0 として訪問する。以降の訪問候補は、リンクの段数が少ないものから幅優先で処理する。同じ段数では発見順に処理する。
2. 訪問ページから見つけた各リンクについて、そのページの深さを引き継ぎ、リンク先が内部なら内部深さを、外部なら外部深さを 1 増やす。内部と外部の上限はそれぞれ対応する深さだけに適用する。外部から内部へ戻った場合も、それまでの両方の深さを引き継ぐ。例えば起点から内部、外部、外部とたどった先の深さは内部 1・外部 2 となる。
3. 内部・外部のリンク先を URL フィルターの判定にかかわらず収集し、`links` に残す。収集した URL のうち、対応する深さが上限以内で URL フィルターを通るものだけを訪問候補にする。訪問深さが上限のページでもリンクは抽出し、上限を超えるリンク先も収集する。
4. 候補を訪問する直前に訪問済みか確認する。各 URL の訪問は失敗した場合も含めて高々 1回とし、最初に訪問可能になった経路の深さを使う。訪問数が `--limit` に達したら新たな訪問を始めず、進行中の訪問を再試行も含めて完了して、巡回結果を出力する。

リンクの収集対象はページの DOM にある `href` を持つ `a` 要素のリンク先で、ブラウザのベース URL に対して解決した `http:`・`https:` の絶対 URL とする。起点もブラウザの URL 解決により絶対 URL とする。ブラウザが解決した URL をそのまま使い、フラグメントを保持する。リンク先として発見した異なるフラグメントの URL は別の URL として扱い、SPA のハッシュルートも訪問できる。訪問済みかどうかは URL の文字列が一致するかで判定する。

各ページは `fetch` の「Camoucat 経路」と同じ条件で `DOMContentLoaded` まで開き、`load` と `networkidle` を待ちながら challenge / captcha を検査する。その後、ページを 1画面分ずつスクロールする。最初のスクロール前と各回の待機後にリンクを収集する。

リンクの収集時とページの内容の取得時にも challenge / captcha を検査する。該当する文書のリンクや内容は結果に含めず、それまでに通常の文書から収集したリンクは再試行や訪問の失敗にかかわらず残す。Akamai の interstitial は `fetch` の「Camoucat 経路」と同じ条件で解除を待ち、解除後は同じページで `load` と `networkidle` の待機からやり直す。

各回の待機時間はスクロール直後から数え、待機中に文書の高さの変化を検出するたびに、その時点から数え直す。

- 500ms の時点で `networkidle` に到達していれば待機を終える。500ms を過ぎてから到達した場合はその時点で終える。
- `networkidle` に到達しなくても 2秒で待機を終える。
- 高さが変わり続けても巡回が進むように、各回のスクロールから通算 5秒で待機を打ち切る。この上限は最後の変化から 500ms 未満でも適用する。

ページ末尾に到達し、各回の待機後に確認した文書の高さが 2回連続で前回と同じなら終了する。初回はスクロール前の高さと比較する。無限に伸びるページでも最大 20回のスクロールで終了する。

### 並列訪問と要求間隔

`--concurrency <n>` が 1 のときは、訪問候補を「収集と訪問」の順序で 1件ずつ訪問する。2 以上のときは、起点の訪問が終わったあと、次の規定で訪問を並列に行う。

1. 訪問中のページがなくなったら、未訪問の候補を「収集と訪問」の順序に並べ、先頭から最大 `<n>` 件を同時に訪問する。並べた候補が `--limit` までの残り数より多ければ、残り数だけ訪問する
2. 同時に訪問したページがすべて終わるまで、次の訪問を始めない。訪問中に発見したリンクのうち「収集と訪問」の条件を満たすものを、すべての訪問が終わった時点で訪問候補に加える
3. `pages` の訪問順と、`--output-dir` 指定時の各ページの保存先は、訪問を始める時点で確定する
4. 同じオリジンへのページ要求も、`--interval` の待機だけを挟んで同時に行う

`links` には「出力」の規定どおり各ページの組を掲載する。同時に訪問したページでは、リンクの発見順と、同じ段数の訪問候補の順序は訪問の完了順に従い、実行ごとに変わり得る。同じリンク先を複数のページが見つけたときは、先に終わった訪問で発見した組を先に並べ、その訪問の深さを訪問候補の深さに使う。

`--interval <sec>` では、同じ巡回・同じオリジンでのページ要求の開始から次の開始まで、`<sec>` 秒以上空ける。`--concurrency` が 1 のときも適用する。`--respect-robots` で `Crawl-delay` が適用されるオリジンでは、`Crawl-delay` と `--interval` の大きい方を使う。

### リダイレクト・自動遷移と失敗

訪問ページの文書はブラウザ自身の要求で取得する。ブラウザは HTTP リダイレクトをたどるたびに、その移動先へ 1回要求を送る。起点からの移動も含め、open の完了後に各移動先を順に判定する。このため、途中の移動先が判定で除かれる場合も、それ以降の移動先への要求はすでに送られている。

各移動先について、内部・外部の判定、深さの確認、URL フィルターの照合を行う。起点以外の訪問では、その訪問候補を発見したページの深さを基準に、移動先の種類に対応する深さを 1 増やす。起点のリダイレクトでは内部深さ 0、外部深さ 0 を基準とし、内部への移動は内部深さ 0、外部への移動は外部深さ 1 とする。深さ、`--external-depth` の省略、または URL フィルターによって訪問範囲外になる移動先があれば、そのページの内容を読まずにその訪問を失敗とする。リダイレクト先が訪問済みならそのページの内容を読まず、その訪問を終える。判定を通過したリダイレクト元と移動先の URL はいずれも訪問済みとして記録する。HTTP リダイレクトを含む移動は、最終文書までを訪問数の 1件として数える。

ページ側の自動遷移で別文書に移る場合は、遷移先が訪問範囲外でも遷移を許可する。ただし、訪問範囲外の遷移先で見つけたリンクは訪問候補に加えない。自動遷移を理由に移動先 URL を収集したり、訪問候補にしたりしない。移動先を DOM のリンクとして発見した場合は「収集と訪問」に従う。

初期描画中を含め、フラグメント変更など同一文書内の自動的な変化は訪問中のページの描画の一部とする。その時点で描画されたリンクは、その訪問の深さで収集する。変化自体を理由に URL を収集せず、新規訪問としても数えない。ページの描画に伴う画像・スクリプトなどのリソース要求は、リンク先の訪問とは区別する。

次の条件を上から順に判定する。

| 条件 | 訪問の扱い |
| --- | --- |
| HTTP 4xx・5xx、またはブラウザとの接続断 | 再試行せず失敗とする |
| ページの open 失敗、Akamai の interstitial が上限までに解除されない、またはそれ以外の challenge / captcha を検出 | 初回は再試行する。再試行でもいずれかに該当すれば失敗とする |

再試行は 1訪問につき最大 1回とし、同じブラウザコンテキストの新しいページで元の訪問 URL を開く。再試行のページ要求にも「並列訪問と要求間隔」を適用する。再試行では、同じ訪問の初回に通過したリダイレクト先に再び移動できる。他の訪問で訪問済みとなった URL は引き続き重複として扱う。

起点の訪問が失敗した場合は、URL と理由を stderr にエラーとして 1行出力し、終了コード 1 で終わる。結果は出力しない。それ以外のページの失敗は URL と理由を stderr に警告として出し、残る候補の処理を続ける。巡回結果を出力して終了コード 0 で終わる。

### 出力

ページの内容は訪問順に、スクロール終了時の URL と HTML から取得する。再訪問やサイト別 backend の呼び出しは行わない。訪問に失敗したページと、リンクを発見しただけのページはページの結果に含めない。`markdown` は `fetch` の Camoucat 経路と同じ抽出・整形を使う。本文が空のときはタイトル（取得できた場合）と URL を残す。抽出例外は訪問の失敗として扱う。

どの形式でも、収集した DOM のリンクを配列 `links` で返す。`links` 形式以外では、訪問順のページの配列 `pages` も返す。各配列は該当する項目がなければ空配列とする。`pages` の各項目は次の文字列フィールドを持つオブジェクトとする。

| 指定 | `pages` の各項目 |
| --- | --- |
| `markdown` | `url` と `body`（Markdown） |
| `html` | `url` と `body`（HTML） |
| `--output-dir` 指定時 | `url` と `path`（保存先） |

保存先ディレクトリがなければ作成する。各ページの `body` だけを UTF-8 で別々のファイルに保存する。拡張子は Markdown なら `.md`、HTML なら `.html` とする。既存ファイルは上書きしない。保存に失敗したら巡回を中止し、保存先と理由を stderr に 1行出力して終了コード 1 で終わる。保存済みのファイルは残す。

`--format links` の出力例:

```json
{
  "links": [
    {
      "url": "https://example.com/001.pdf",
      "text": "2026年度 料金表",
      "found_on": "https://example.com/"
    }
  ]
}
```

`links` の各項目には、描画後のリンクを収集した時点で次の 3つの文字列を記録する。情報を得るための再訪問は行わない。

| 項目 | 値 |
| --- | --- |
| `url` | リンク先の絶対 URL。HTTP リダイレクトがあってもリンクが指す URL を使う |
| `text` | `a` 要素の表示テキスト。前後の空白を除き、連続する空白や改行は半角空白 1文字にまとめる。表示テキストがなければ空文字列 |
| `found_on` | リンクを掲載する訪問ページの絶対 URL。HTTP リダイレクト後は最終文書の URL を使い、同一文書内の自動的な変化では訪問時の URL を保つ |

`links` は 3項目の組ごとに最初の発見順で 1件ずつ返す。同じリンク先でも表示名か掲載元が異なれば別の項目とする。起点や HTTP リダイレクト先など、DOM のリンクとして発見していない URL は `links` に含めない。

## `monomi fetch <url>`

URL と CLI のオプションまたは MCP の引数に応じて、サイト別の backend か Camoucat 経路で取得する。

### 共通の規定

| 条件・状態 | 操作 | 結果 |
| --- | --- | --- |
| `<url>` が `http:` または `https:` の絶対 URL である | 取得 | 「経路の選択」に従って backend を順に試行し、最初に成功した試行の結果を出力する |
| `<url>` が `http:`・`https:` の絶対 URL でない | 実行 | エラー 1行を stderr へ出力し、終了コード 1 で終了する |
| 試行が失敗し、経路に次の backend がある | 取得 | 失敗した試行を `fallbacks` に記録し、次の backend を試行する |
| 経路の最後の backend の試行が失敗した | 実行 | `Fetch failed: <backend>: <失敗理由>; <backend>: <失敗理由>` の形の 1行を stderr へ出力し、終了コード 1 で終わる。失敗理由は backend ごとに最後に失敗した段のものを、試行順に並べる |

### Cookie ファイル

CLI の `--cookies <file>` にはファイルのパスを、MCP の `cookies` には「ツールの入力」で定めるディレクトリ内のファイル名を指定する。

ファイルの内容から Playwright の storage state JSON と Netscape 形式の `cookies.txt` を自動判別する。JSON では `cookies` 配列だけを使う。ファイルを読み込めない、または形式が不正なときは、ページを取得しない。CLI ではエラー 1行を stderr へ出力して終了コード 1 で終わる。MCP では `cookies` のツールエラーを返す。Cookie の値はエラーやログに出力しない。

入力 URL のホストに適用できる Cookie だけを、このリクエストのブラウザコンテキストに限って使う。再試行時もページを開く前に適用する。ドメイン、サブドメインへの適用範囲、パス、有効期限、Secure などの制約を保ち、リダイレクトやページ内のリソースの取得でも、ファイル中の他サイトの Cookie は送信しない。

### 経路の選択

次のいずれかに当てはまるときは、入力 URL をそのまま Camoucat 経路だけで取得する。`rss` を含むサイト別の backend は、取得に失敗した場合も試行しない。

- 出力形式が `html` である
- CLI で `--no-adapters` または `--cookies <file>` を指定した
- MCP で `noAdapters` が `true`、または `cookies` を指定した

それ以外の場合は、URL のパターンを上から順に照合し、最初に一致した経路を使う。path は完全一致と明記したものを除き前方一致で、segment の境界で判定する（`/watch` は `/watch?v=<videoId>` に一致し、`/watchlater` には一致しない）。`<postId>`・`<questionId>`・`<arxivId>`・`<title>` のあとの path は無視する。`<postId>` は英数字、`<questionId>` は数字、`<tweetId>` は数字、`<videoId>` は英数字と `_`・`-`、`<arxivId>` は末尾に `v<n>` を含んでよい。GitHub の `<n>` は 1 以上の整数を表す数字で、先頭の `0` を除いた値を使う。X の検索の `q` と Hacker News の `id` は、値が空の parameter もあるものとして扱い、Hacker News の `id` の値は数字に限らない。例外として、X のユーザーページの `/<user>` は path が 1 segment のときだけ、GitHub の `/<owner>/<repo>` は path が 2 segment のときだけ一致する。

| URL のパターン | 経路 |
| --- | --- |
| Stack Overflow の質問。host が `stackoverflow.com` または `www.stackoverflow.com` で、path が `/questions/<questionId>` | `stackoverflow` → `camoufox` |
| Stack Exchange の他の全サイトの質問。host が Stack Exchange API のサイト一覧にある本サイトまたは Meta サイトのホスト名で、path が `/questions/<questionId>` | `stackexchange` → `camoufox` |
| YouTube の動画。host が `youtube.com`・`www.youtube.com`・`m.youtube.com`・`music.youtube.com` で path が `/watch` に `v=<videoId>` の parameter を伴うもの、または `/shorts/<videoId>`。あるいは host が `youtu.be` で path が `/<videoId>` | `youtube` |
| X のツイート。host が `x.com`・`twitter.com`（`www.`・`mobile.` の接頭辞を含む。以下同じ）で、path が `/<user>/status/<tweetId>`（`statuses` も同じ） | `fxtwitter` |
| X の検索。path が `/search` で `q` の parameter がある | `camoufox` |
| X のユーザーページ。path が `/<user>` で、`<user>` が X の機能ページの名前でない | `camoufox` |
| GitHub のリポジトリ。host が `github.com` または `www.github.com` で、path が `/<owner>/<repo>` | `github` → `camoufox` |
| GitHub の Issue・PR・Discussion。同じ host で、path が `/<owner>/<repo>/` のあとに `issues`・`pull`・`discussions` のいずれかと `/<n>` が続く | `github` → `camoufox` |
| GitLab のリポジトリ。host が `gitlab.com` で、path がプロジェクトのルート `/<namespace>/<project>` に完全一致。`<namespace>` はサブグループを含んでよい。`/-/` 以降はプロジェクトのルートに含めない | `gitlab` → `camoufox` |
| GitLab のプロジェクトの Issue・マージリクエスト（MR）。同じ host で、path が上記ルートに、Issue は `/-/issues/<iid>` または `/-/work_items/<iid>`、MR は `/-/merge_requests/<iid>` を続けたものに完全一致。`<iid>` はプロジェクト内の番号（正の整数） | `gitlab` → `camoufox` |
| DEV Community の記事。host が `dev.to` で、path が `/<author>/<slug>` に完全一致。`<author>` は記事を公開したユーザーまたは組織のアカウント名 | `devto` → `camoufox` |
| Hacker News の item。host が `news.ycombinator.com` で、path が `/item` で `id` の parameter がある | `hackernews` → `camoufox` |
| Wikipedia の記事。host が `<lang>.wikipedia.org` で、path が `/wiki/<title>` | `wikipedia` → `camoufox` |
| arXiv の abs。host が `arxiv.org` で、path が `/abs/<arxivId>` | `arxiv` |
| 上記以外 | `rss` → `camoufox` |

GitLab の Atom フィードや DEV Community の `/feed/<user>` など、両サイトのフィード URL は「上記以外」に該当する。

`rss` の HTTP 要求が失敗したときは、HTTP 要求の失敗理由を記録して `camoufox` へ進む。HTTP 要求が成功しても、応答を RSS / Atom / RDF のいずれとしても解析できない、またはエントリが 0件のときは、`fallbacks` に `{"backend":"RSS","error":"response is not a feed (no RSS/Atom entries)"}` を記録して `camoufox` へ進む。この解析失敗は、全経路が失敗したときの `Fetch failed:` の行には含めない。

X の機能ページの名前は、`home`、`explore`、`notifications`、`messages`、`settings`、`search`、`i`、`compose`、`intent`、`hashtag`、`about`、`privacy`、`tos`、`login`、`signup`、`logout` とする。

### サイト別の取得方法

Camoucat を使わない backend の取得方法を定める。各 HTTP 要求の上限は「タイムアウト」に従う。失敗理由は Camoucat 経路と同じ規則（`timeout` / `http <ステータス>` / `error: <メッセージ>`）に従う。例外として、`github` または `gitlab` の匿名 API の利用枠を使い切ったときは下記のヒントを付ける。`github` の Discussion の token が無いときは下表の固定理由を、`rss` の応答をフィードとして解析できないとき（エントリが 0件のときを含む）は「経路の選択」の固定理由を使う。複数の段を持つ backend（`stackoverflow`・`stackexchange`）では、同じ backend の後の段で成功した場合も、次の backend で成功した場合も、失敗した段ごとに `{backend, error}` を `fallbacks` に試行順で含める。成功した backend と同じ `backend` 名が `fallbacks` に現れてよい。`Fetch failed:` の行と MCP のツールエラーの `<理由>` には、backend ごとに最後に失敗した段の理由を使う。

| backend | 取得方法 |
| --- | --- |
| `stackoverflow`、`stackexchange` | Stack Exchange API で入力 URL のサイトの質問と回答、各投稿の投票スコア（`score`）、各回答がベストアンサー（`accepted`）かどうかを取得する。回答は投票順・1ページ 100件・最大 500件。API が `backoff` を返したときは指定された秒数だけ待つ。API が失敗したときは同じサイトの質問フィード（正規化した URL と同じ host の `/feeds/question/<questionId>`）で質問と回答を取得する |
| `youtube` | `yt-dlp` でメタデータと字幕 URL を取得する。字幕は手動字幕を優先し、無ければ自動字幕にする。言語は `ja` → `en` の順で、利用可能なものを使う。字幕の VTT を plain text に変換する。字幕を取得できないときは失敗にせず、字幕なしで出力する |
| `fxtwitter` | FxTwitter API v2（`api.fxtwitter.com/2/conversation/<tweetId>`）からログインなしで公開投稿の本文・統計・メディア・投票・引用ツイートとリプライを取得する |
| `github` | REST API でリポジトリのメタデータと README、Issue・PR の本文とコメントを取得する。Issue・PR の通常コメントと PR のレビューコメントは、それぞれ API が返す順に先頭 500件まで取得する。Discussion は GraphQL で本文とコメントを取得し、token が必須である。token が無いときは `GitHub discussions require a GITHUB_TOKEN (or GH_TOKEN)` を理由に失敗する |
| `gitlab` | GitLab REST API でリポジトリのメタデータと README、Issue・MR の本文を取得する。README が存在しない場合はメタデータだけで成功とする。Issue・MR のコメント（返信を含む）は GitLab GraphQL API で取得する。公開プロジェクトに加え、認証したアカウントが閲覧できる非公開プロジェクトも対象とする |
| `devto` | Forem API で記事本文とコメント（返信を含む）を取得する |
| `hackernews` | Algolia API（`hn.algolia.com/api/v1/items/<itemId>`）でタイトル・ポイント・コメントツリーを取得する |
| `wikipedia` | MediaWiki action API で plain text の本文を取得する |
| `arxiv` | arXiv API でタイトル・著者・カテゴリ・abstract を取得する |
| `rss` | 入力 URL をそのまま取得し、RSS / Atom / RDF のいずれかとして解析する。エントリは最大 20件。いずれとしても解析できない、またはエントリが 0件のときは結果を返さず、次の backend へ進む（`fallbacks` の扱いは「経路の選択」の `rss` の規定による） |

#### GitHub・GitLab の認証ヒント

API を匿名で呼び、次の条件を満たしたときだけ、`http <ステータス>` に匿名の利用枠を使い切ったことと、認証で利用枠を増やす方法を追記する。

| API | 条件 | 認証方法 |
| --- | --- | --- |
| GitHub REST | HTTP 403 または 429 で `X-RateLimit-Remaining` が `0` | `gh auth login` |
| GitLab REST・GraphQL | HTTP 429 で `RateLimit-Name` が `throttle_unauthenticated_api` または `unauthenticated_graphql_traffic_per_ip` に一致し、`RateLimit-Remaining` が `0` | `glab auth login --hostname gitlab.com` |

認証操作を待たずに「経路の選択」に従ってブラウザで取得する。成功時は取得した本文をそのまま返し、CLI はヒントを stderr に 1 回だけ出す。JSON・MCP の `fallbacks[].error` と全経路失敗時のエラーには、ヒントを含む失敗理由を使う。

### `url` の正規化

Markdown の `- URL:`・`- Permalink:` と JSON の `url` には、経路ごとに次の値を使う。

| 経路 | 値 |
| --- | --- |
| `stackoverflow`、`stackexchange` | `https://<host>/questions/<questionId>`（`www.stackoverflow.com` は `stackoverflow.com` とする） |
| `youtube` | `https://www.youtube.com/watch?v=<videoId>` |
| `fxtwitter` | `https://x.com/<user>/status/<tweetId>` |
| `github` | リポジトリは `https://github.com/<owner>/<repo>`。Issue・PR・Discussion は `https://github.com/<owner>/<repo>/` のあとに `issues`・`pull`・`discussions` のいずれかと `/<n>`（先頭の `0` を除いた値）を続けた URL |
| `gitlab`、`devto` | API が返すプロジェクト・Issue・MR・記事の Web ページの URL |
| `hackernews` | `https://news.ycombinator.com/item?id=<itemId>` |
| `wikipedia` | `https://<lang>.wikipedia.org/wiki/<title>` |
| `arxiv` | `https://arxiv.org/abs/<arxivId>`（末尾の `v<n>` は除く） |
| `rss` | 入力 URL |
| `camoufox` | スクロール終了時の最終 URL |

### Camoucat 経路

「経路の選択」でほかの backend の後に `camoufox` を試す経路では、直前の backend のすべての段が失敗したときに Camoucat で入力 URL を開く。

| 条件・状態 | 操作 | 結果 |
| --- | --- | --- |
| 実行 | 取得 | ページを開き（`DOMContentLoaded` まで）、`load` を最大 5秒待ち、`networkidle` を最大 5秒待つ。待っている間 250ms ごとに challenge / captcha を検査し、Akamai の interstitial 以外を検出したら待ちを打ち切る。 |
| 待っている間に Akamai の interstitial を検出した | 取得 | `load` と `networkidle` の待ちが終わったあと、ページが Akamai の interstitial でなくなるまで最大 10秒間、250ms ごとに検査する。解除されたら、そのページで `load` と `networkidle` を待ち直す。待ち直している間に再び Akamai の interstitial を検出したときも、解除待ちの開始から数えた同じ上限内で待つ |
| 待機が終わり、challenge / captcha がない | 取得 | `crawl` の「収集と訪問」と同じスクロール幅・待機条件・終了条件で自動スクロールする。`html` ならスクロール終了時の HTML をそのまま返す。`markdown` ならその HTML を trafilatura に渡し、本文の Markdown を出力する |
| Akamai の interstitial が上限までに解除されない | 取得 | 新しいコンテキストで 1回だけ再試行する。再試行でも解除されなかったら、理由 `captcha` で失敗とする |
| Akamai 以外の challenge / captcha ページを検出した | 取得 | 新しいコンテキストで 1回だけ再試行する。再試行でも検出したら、理由 `captcha` で失敗とする |
| ページ open が失敗した | 取得 | 新しいコンテキストで 1回だけ再試行する。ブラウザとの接続が切れたときは常駐ブラウザに接続し直して再試行する。再試行も失敗したら、理由 `timeout`（タイムアウトのとき）または `error: <メッセージ>`（それ以外のとき）で失敗とする |
| ページ open 後の HTTP ステータスが 4xx・5xx | 取得 | 再試行せず、理由 `http <ステータス>` で失敗とする |
| trafilatura が本文を返さない | 取得 | 成功とし、Markdown にタイトル（取得できた場合）と URL だけを残す |
| 本文の抽出で例外が送出された | 取得 | 再試行せず、理由 `error: <メッセージ>` で失敗とする |

### Markdown の出力

サイト別の backend と `rss` は、`- URL:` または `- Permalink:` の行（どちらを出すかは以下のとおり）に「`url` の正規化」の値を置き、次の構造をとる。値を取得できたフィールドだけを出力し、取れなかったフィールドの行は出力しない。`<title>` が取れないときは `# <title>` の行と `### <番号>. <title>` の行を、`<author>` が取れないときは `- Author:` の行と `### <番号>. <author>` の行を出力しない。Stack Exchange（Stack Overflow を含む）の回答は、`accepted` または `score` があるときは `### <番号>. (<括弧内の項目>)` を出力する。

- Stack Exchange（Stack Overflow を含む）
  - ヘッダー行は `# <title>`、`- Author:`、`- Permalink:`。API で取得できたときは `- Score:`、`- Answers: <n> retrieved / <total> total`、`- Tags:` を加える
  - `## Question` に質問本文、`## Answers (<n> retrieved)` に回答を置く。回答は `### <番号>. <author>` で、accept 済みの回答は `accepted`、score のある回答は `score <n>` を括弧内にカンマ区切りで添える。フィードだけで取得したときは、score・accepted・投票順が取れない旨の注記を入れる
- YouTube
  - ヘッダー行は `# <title>`、`- Channel:`、`- URL:`、`- Published:`（upload_date が取れたとき）、`- Duration:`、`- Views:`（取れたとき）
  - `## Description` に説明、`## Transcript` に字幕の plain text を置く。字幕が無いときは `## Transcript` の下に `No subtitles available` を置く
- ツイート（`fxtwitter`）
  - ヘッダー行は `# <author name> (@<screen_name>)`、`- Posted:`（ISO 8601。取れたとき）、`- URL:`、`- Stats:`（likes・retweets・replies のうち取れたものを `, ` で連結）
  - `## Tweet` に本文を置く。メディアがあるときは本文の後に `- Media: <url>` を 1行ずつ、投票があるときは `## Poll` に選択肢と票数、引用ツイートがあるときは `## Quoted tweet` に著者と本文を置く
  - `## Replies (<n> retrieved)` に取得したリプライの件数を示し、リプライごとに `### <番号>. <author> (@<screen_name>)` と本文を置く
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

### JSON の出力

```json
{
  "url": "<url>",
  "backend": "<成功した backend>",
  "title": "<title>",
  "body": "<Markdown または HTML>",
  "tookMs": <成功した試行の所要時間（ミリ秒）>,
  "fallbacks": [
    { "backend": "<backend>", "error": "<失敗理由>" }
  ]
}
```

`url` は「`url` の正規化」の値、`html` では `body` に描画後の HTML を入れ、`title` を省略する。`markdown` では `body` は「Markdown の出力」の Markdown とし、`title` は `body` から抽出する。最初の `# <text>` 見出し、なければ最初の `## <数字>. <text>` / `### <数字>. <text>` 見出しのテキスト（前後の空白を除く）を使い、該当する見出しが無ければ `title` を省略する。`fallbacks` は、成功した試行より前に失敗した試行ごとに（同じ backend の再試行を含む）試行順に並べる。複数の段を持つ backend では「サイト別の取得方法」に従い、試行単位ではなく失敗した段ごとに記録する。失敗した先行試行も失敗した段も無いときは `fallbacks` を省略する。

#### JSON の `backend` の値

`backend` と `fallbacks[].backend` には次の表示名を使う。`Fetch failed:` の行には経路の名前を使う。

| 経路の名前 | 表示名 |
| --- | --- |
| `stackoverflow` | `StackOverflow` |
| `stackexchange` | `StackExchange` |
| `youtube` | `YouTube` |
| `fxtwitter` | `Twitter` |
| `github` | `GitHub` |
| `gitlab` | `GitLab` |
| `devto` | `DEV Community` |
| `hackernews` | `HackerNews` |
| `wikipedia` | `Wikipedia` |
| `arxiv` | `arXiv` |
| `rss` | `RSS` |
| `camoufox` | `camoufox+trafilatura` |

## `monomi display show` / `monomi display hide`

`display` は Linux で既存の仮想ディスプレイを VNC で共有する。server のブラウザの自動操作は Playwright クライアント側で一時中断する。利用者は共有中のブラウザを手動操作できる。`show` / `hide` はブラウザを再起動せず、ページと Playwright の接続を維持する。共有終了後は手動操作の結果を保った同じセッションで自動操作を再開できる。

`show` の候補は、同じ state directory の状態ファイルで確認できる、仮想ディスプレイを使って稼働中の各 server の画面。ポートや起動順で優先しない。終了済みのプロセスと headless のブラウザは候補に含めない。

`hide` の対象は、同じ state directory の server に属し、ポート 5900 で待ち受けていると確認できた `x11vnc`。他に未共有の画面があっても、その待受だけを操作する。

`display` は、記録したプロセスを PID だけでなく、所有者・実行ファイル・起動時刻で識別する。PID が別のプロセスに再利用されていれば、元のプロセスは終了したものとして扱い、別のプロセスは操作しない。

server の画面では、その server が現在使っている `Xvfb` と、その画面の共有のために `show` で起動した `x11vnc` の両方の同一性を確認する。ディスプレイ番号の一致だけでは対象とみなさない。`x11vnc` の出力は対象の `serve-<port>.log` に追記し、`display` の stdout・stderr には流さない。

| 条件・状態 | 操作 | 結果 |
| --- | --- | --- |
| Linux 以外である、または PATH に `x11vnc` が無い | `show` / `hide` | 理由を示して失敗する |
| 候補が無い、複数ある、または状態ファイルの破損などで対象を一意に確認できない | `show` | 共有状態を変えず、理由を示して失敗する |
| 候補が 1つで、対象の `x11vnc` が稼働中 | `show` | 「画面共有の待受確認」後に接続受付を開く。既に受付中の場合も含め、VNC の接続先を 1行 stdout へ出力する |
| 候補が 1つで、対象の `x11vnc` は未起動、ポート 5900 は空き | `show` | その画面で `x11vnc` を接続拒否の状態で起動する。「画面共有の待受確認」後に接続受付を開き、VNC の接続先を 1行 stdout へ出力する |
| 共有対象の `x11vnc` を確認できず、新規起動の条件も満たさない | `show` | 他の画面やプロセスを操作せず、理由を示して失敗する |
| 対象の待受を一意に確認できない（待受が無い場合を含む） | `hide` | `x11vnc` を起動せず、他の画面やプロセスを操作せずに失敗する |
| server の `x11vnc` が稼働中 | `hide` | 新しい接続を拒否し、接続中のクライアントをすべて切断する。`x11vnc` を止め、ポート 5900 を解放する |
| `x11vnc` が上限内に起動しない、起動に失敗した、または接続受付の開閉に失敗した | `show` / `hide` | 理由を示して失敗する。`show` で起動した `x11vnc` はその `show` が失敗したら止める |

### 画面共有の待受確認

`display show` は、接続受付を開く前に、`127.0.0.1:5900` で待ち受けていることを確認する。IPv4・IPv6 の 5900 番ポートの待受先がすべてループバックで、待受プロセスがすべて対象の `x11vnc` であることも確認する。確認できなければ接続受付を開かず、エラー 1行を stderr へ出力し、終了コード 1 で終了する。

## `monomi server`

`server start` は server をバックグラウンドで起動する。`server stop` は稼働中の server を止め、`server restart` は止めてから起動し直す。

### 共通の規定

- ws エンドポイント: `--port` が無ければポート 9379、あればポート `<port>` で待ち受ける。ws エンドポイントは `ws://127.0.0.1:<port>/camoufox` になる
- 画面共有: server 起動時は非公開。共有中に server が終了したら、その画面の VNC 接続をすべて切断して待受を終了する。再起動後の画面に共有を引き継がない
- 状態ファイル: server は ws エンドポイントの準備ができた時点で、自分のプロセス ID、ブラウザのプロセス ID、Playwright server（Node 子プロセス）のプロセス ID、ws エンドポイント（仮想ディスプレイを使うときは `Xvfb` のプロセス ID も）を、state directory の `serve-<port>.json` へ書く。終了するとき、ブラウザ・Playwright server・`Xvfb` の停止を確認できたら削除する。確認できなかったときは残す
- ログファイル: server 自身と `Xvfb` と Playwright server（Node 子プロセス）の stderr を、state directory の `serve-<port>.log` へ追記する
- 停止: `server stop`、`server restart` の停止、server が終了シグナルを受けたときは、その server のブラウザを使っている `search`・`fetch`・`crawl` が無くなるまで待ってから server の終了を要求する。待ちの間に新たに使い始めた `search`・`fetch`・`crawl` も使い終わるまで待つ。強制終了は、それらがその server のブラウザを使っていないときだけ行う

### バックグラウンドの server

| 条件・状態 | 操作 | 結果 |
| --- | --- | --- |
| ブラウザ（仮想ディスプレイを含む）の起動が上限を超えた、または失敗した、または状態ファイルを書けなかった | 起動 | エラー 1行を stderr へ出力し、終了コード 1 で終了する |
| ポートが既に使われている | 起動 | `Port <port> is already in use. Use --port to choose another port.` を stderr へ出力し、終了コード 1 で終了する |
| SIGINT / SIGTERM / SIGHUP を受け取った | 終了 | 共通の規定の「停止」に従って `search`・`fetch`・`crawl` の利用が終わるのを待ってから、Playwright server とブラウザを閉じ、`Xvfb` を止め、終了コード 0 で終了する |
| ブラウザが異常終了した | 終了 | エラー 1行を stderr へ出力し、終了コード 1 で終了する。ブラウザを起動し直さない |

### `monomi server start`

同じ state directory とポートを使う `server start` が重なった場合、後続は先行の起動処理が終わってから状態ファイルを確認し、下表に従う。先行が起動した server が稼働中なら、その ws エンドポイントを返す。異なるポートの起動は互いに待たない。

| 条件・状態 | 操作 | 結果 |
| --- | --- | --- |
| 新たに server を起動する必要がある | 起動 | 指定したポート（省略時は 9379）で server をバックグラウンドで起動する |
| Camoucat 本体が導入済みである | 起動 | 状態ファイルができるか、バックグラウンドの server が終了するか、「タイムアウト」の上限に達するまで待つ。状態ファイルができたら ws エンドポイントを 1行 stdout へ出力し、`Log: <ログファイルの path>` を stderr へ出力し、終了コード 0 で終わる |
| Camoucat 本体が未導入である | 起動 | `Log: <ログファイルの path>` と、導入に数分を要することを stderr へ出す。上限を設けずに、状態ファイルができるかバックグラウンドの server が終了するまで待つ。状態ファイルができたら ws エンドポイントを 1行 stdout へ出力し、終了コード 0 で終わる |
| 状態ファイルがあり、記録されたプロセスが monomi の server として生存している | 起動 | 新たに起動せず、記録された ws エンドポイントを 1行 stdout へ出力し、`Log: <ログファイルの path>` を stderr へ出力し、終了コード 0 で終わる |
| 状態ファイルがあるが、読めても内容を解析できない（壊れている）、記録されたプロセスが生存していない、または monomi の server でない | 起動 | 状態ファイルに記録されたブラウザ・Playwright server・`Xvfb` のプロセスが生存していれば、それらを止める。止められたことを確認できたら状態ファイルを削除して新たに起動する。確認できないプロセスがあれば状態ファイルを残し、エラー 1行を stderr へ出力して終了コード 1 で終了する。状態ファイルを JSON として解析できないときは、記録されたプロセスは無いものとして扱う |
| バックグラウンドの server が起動に失敗して終了した | 起動 | その server が stderr に出したエラー 1行を stderr へ出力し、終了コード 1 で終了する。server がエラーを出さずに終了したときは `Background server exited before it was ready.` を、server を起動できないときはそのエラーの内容を、1行の stderr へ出力し、終了コード 1 で終了する |
| Camoucat 本体が導入済みで、待ちが「タイムアウト」の上限に達した | 起動 | バックグラウンドの server を止め、エラー 1行を stderr へ出力し、終了コード 1 で終了する |
| 待っている間に SIGINT / SIGTERM / SIGHUP を受け取った | 起動 | 自分が起動したバックグラウンドの server があれば止める。先行の `server start` が起動した server は止めない。終了コード 130（SIGINT）、129（SIGHUP）、143（SIGTERM）で終わる |

バックグラウンドの server は、`start` の終了後も動き続ける。

### `monomi server stop`

| 条件・状態 | 操作 | 結果 |
| --- | --- | --- |
| 実行 | 停止 | `--port` のポート（無ければ 9379）の状態ファイルを読み、記録されたプロセスが monomi の server であれば、共通の規定の「停止」に従って `search`・`fetch`・`crawl` の利用が終わるのを待ってから終了を要求する。プロセスの終了を 10秒待ち、終わなければ、共通の規定の「停止」に従って `search`・`fetch`・`crawl` の利用が終わるのをもう一度待ってから server のプロセスを強制終了し、2秒待つ。ブラウザ・Playwright server・`Xvfb` のプロセスが残っていれば止める。それらの終了を確認できたら状態ファイルを削除し、終了コード 0 で終わる。確認できないプロセスがあれば状態ファイルを残し、エラー 1行を stderr へ出力して終了コード 1 で終わる |
| 状態ファイルが無い | 停止 | 何もせず終了コード 0 で終わる |
| 状態ファイルがあるが、読めても内容を解析できない（壊れている）、記録されたプロセスが生存していない、または monomi の server でない | 停止 | 状態ファイルに記録されたブラウザ・Playwright server・`Xvfb` のプロセスが生存していれば、それらを止める。止められたことを確認できたら状態ファイルを削除して終了コード 0 で終わる。確認できないプロセスがあれば状態ファイルを残し、エラー 1行を stderr へ出力して終了コード 1 で終わる。状態ファイルを JSON として解析できないときは、記録されたプロセスは無いものとして扱う |
| プロセスの終了を確認できない | 停止 | 状態ファイルを削除せず、エラー 1行を stderr へ出力し、終了コード 1 で終了する |

### `monomi server restart`

| 条件・状態 | 操作 | 結果 |
| --- | --- | --- |
| 実行 | 停止 → 起動 | `server stop`（`--port` を渡す）を行う。終了コード 0 で終わったら、`server start`（`--port` を渡す）を行う。出力と終了コードは、それぞれの規定に従う |
| `server stop` が終了コード 1 で終わった | 実行 | 起動せず、`server stop` の出力のまま終了コード 1 で終わる |

## `monomi browse`

`open` のブラウザ接続先を除き、`browse` より後の引数とオプションは順序と値を保って内蔵 CLI に渡す。セッションの選択（`-s=<session>` や省略時の既定セッション）を含め、その解釈は内蔵 CLI に従う。内蔵 CLI の stdout、stderr、終了コードをそのまま返す。

| 条件・操作 | 結果 |
| --- | --- |
| `--help`、`--version` などブラウザを必要としない操作 | server の起動やブラウザの導入・接続をせずに実行する |
| `open [url]` でセッションを開く | `server start` の規定で稼働中の server を使い、未起動なら起動する。常駐ブラウザに自動接続し、利用者の設定に別の接続先があっても常駐ブラウザの ws エンドポイントを優先する。URL があればそのページを開く |
| server の自動起動に失敗した | エラー 1行を stderr へ出力し、終了コード 1 で終わる |
| 開いたセッションで `snapshot` や `click <target>` を実行する | コマンドをまたいで同じセッションのページを操作する |
| `close` を実行する | 選択したセッションだけを閉じる。他のセッションや実行中の検索・取得は継続する |

server の自動起動や稼働確認で `server start` が返す ws エンドポイントと `Log:` の行は出力しない。`monomi browse` は `search`・`fetch`・`crawl` の枠を使わない。

## ブラウザ操作スキル `monomi-browse`

CLI と MCP のどちらでも、ブラウザを起動せずに `SKILL.md` と `references/` の参照資料を取得できる。スキル名は `monomi-browse` とし、本文から参照資料をたどれるように相対パスを保つ。

### 操作例の変換

本文と参照資料の `playwright-cli` の操作例を、コマンドの種類によらず次の形式で提供する。引数の順序と値を保つ。コマンド名ではない `.playwright-cli/` などのパスは変更しない。

| 取得元 | 形式 | `playwright-cli fill e5 "search query"` の変換例 |
| --- | --- | --- |
| CLI | コマンド名を `monomi browse` に置き換える。シェルによる出力の加工や保存はそのまま使える | `monomi browse fill e5 "search query"` |
| MCP | `browse` ツール名と、その入力を JSON で示す。空白や改行を含む引用符付きの引数も、引用符を解釈した後の値を 1 要素とする | `browse` に `{"args":["fill","e5","search query"]}` を渡す |

MCP では、パイプやリダイレクトなどシェルが処理する部分は `args` に含めず、呼び出し側が `stdout` をどう扱うかを示す。引用符内の `|` や `>` は引数の一部として保つ。

両方のスキルで、`open` が常駐ブラウザに接続することと、同じページで操作を続けるには同じセッション名を使うことを説明する。別のブラウザを起動する前提の `open` の例と、外部の `playwright-cli` の導入手順は載せない。

### `monomi skill <dir>`

`<dir>` はスキルの配置先となる親ディレクトリ。存在しなければ作成する。

| 条件 | 結果 |
| --- | --- |
| 生成成功 | `<dir>/monomi-browse/` に CLI 版の一式を UTF-8 で出力する。stdout には何も出さない |
| `<dir>/monomi-browse` がすでに存在する | 既存のファイルやディレクトリを変更せずに失敗する |
| 原本の読み取り、変換、出力に失敗する | 対象と原因を示し、「出力先と終了コード」の失敗時の扱いに従う |

## `monomi mcp`

MCP クライアントから `search`、`fetch`、`crawl`、`browse` を使い、ブラウザ操作スキルを取得するための MCP サーバーを、stdio transport で foreground で動かす。`browse` はコード実行、ホストのファイル操作、インストール、他のセッションの終了も可能なため、CLI と同じ権限を委ねられるクライアントだけに接続する。

### セッション

- クライアントが `monomi mcp` を子プロセスとして起動し、UTF-8 の改行区切り JSON-RPC メッセージを stdin / stdout で交換する。stdout は MCP メッセージ専用とし、診断・Camoucat 本体のダウンロードログ・ブラウザの起動ログは stderr へ出す
- サーバー識別名は `monomi` とし、`tools/list` で `search`、`fetch`、`crawl`、`browse` を返す。`browse` の説明には CLI と同じ権限が必要なことを含める。`initialize` と `tools/list` には、ブラウザの起動やダウンロードを待たずに応答する
- stdin の EOF を受けたら、受付を終え、枠の空き待ちと処理中の呼び出しをすべて中止し、終了コード 0 で終了する。SIGINT / SIGTERM / SIGHUP を受けたときは同じく中止し、「出力先と終了コード」の終了コードで終了する
- ツール呼び出し単位のエラーで MCP セッションは閉じない

### Skills over MCP

`server/discover` で `resources` と `io.modelcontextprotocol/skills` 拡張を宣言する。スキルの取得にはツール呼び出しを使わない。

| リクエスト | 結果 |
| --- | --- |
| `skills/list` | `monomi-browse` の名前、説明、`SKILL.md` の URI、参照資料を含むファイル情報を返す |
| `skills/get` に `SKILL.md` の URI を指定 | 一覧と同じスキル情報を返す |
| `resources/read` にスキル内のファイルの URI を指定 | 「操作例の変換」に従った MCP 版の該当ファイルを返す |
| `skills/get` または `resources/read` に未知の URI を指定 | MCP エラーを返す。ホスト上の任意のファイルは読み出せない |

### ブラウザの運用

同じ MCP セッション内でもツール呼び出しを並行して処理する。`search`・`fetch`・`crawl` がブラウザを使うときは「常駐ブラウザの利用」に従う。`search` では切断で失敗した engine だけを「engine ごとの試行」に従って再試行する。

`browse` は MCP サーバーの作業ディレクトリで `monomi browse` と同じ動作をする。`args` の各要素をシェルを介さずに引数として渡す。全コマンドとオプションを利用でき、セッション名とタブの扱いは内蔵 CLI に従う。MCP の stdin は CLI に渡さない。

| 条件・操作 | 結果 |
| --- | --- |
| `open` で開いたセッションを別の呼び出しで指定する | 検索・取得・巡回の枠を使わず、同じページで操作を続けられる。呼び出しの間に「`monomi display show` / `monomi display hide`」の手動操作もできる |
| セッションが失われた状態で操作する | CLI の結果を返す。MCP は再接続や操作の再試行をしない |
| 呼び出しを中止する、または MCP が終了する | 実行中の該当 CLI コマンドを停止する。MCP はセッションを自動で閉じず、常駐ブラウザも停止しない |

### ツールの入力

| ツール | `inputSchema` | ツール実行前の検証 |
| --- | --- | --- |
| `search` | `query`（必須、文字列）、`lang`（任意、文字列） | `query` が空白だけではない |
| `fetch` | `url`（必須、文字列）、`format`（任意、文字列）、`noAdapters`（任意、真偽値、既定は `false`）、`cookies`（任意、文字列） | 前後の空白を除いた `url` が `http:` または `https:` の絶対 URL。`cookies` を指定した場合は、下記のファイル名・読み取り範囲と「Cookie ファイル」の形式を満たす |
| `crawl` | `url`（必須、文字列）、`format`（任意、文字列）、`outputDir`（任意、文字列）、`depth`（任意、整数）、`externalDepth`（任意、整数）、`internalHostRegex`（任意、文字列）、`includeUrlRegex`（任意、文字列）、`excludeUrlRegex`（任意、文字列）、`limit`（任意、整数）、`respectRobots`（任意、真偽値）、`concurrency`（任意、整数）、`interval`（任意、数値）、`timeout`（任意、整数） | 前後の空白を除いた `url` が `http:` または `https:` の絶対 URL。`depth`・`externalDepth`・`limit`・`timeout` は 1 以上の整数。`concurrency` は 1〜4 の整数。`interval` は 0 以上の数値。`internalHostRegex`・`includeUrlRegex`・`excludeUrlRegex` は Python の正規表現として解釈できる |
| `browse` | `args`（必須、文字列の配列。空配列も可） | 各要素に NUL 文字を含まない。コマンドとオプションの検証は CLI が行う |

`inputSchema` はいずれも `type: "object"` で、表に無いプロパティは受け付けない。`lang` は CLI の `--lang` と同じ意味とする。`format` は同じコマンドの `--format` と同じ値と既定値を使う。`crawl` の `depth`・`externalDepth`・`internalHostRegex`・`includeUrlRegex`・`excludeUrlRegex`・`limit`・`concurrency`・`interval` は、CLI の `--depth`・`--external-depth`・`--internal-host-regex`・`--include-url-regex`・`--exclude-url-regex`・`--limit`・`--concurrency`・`--interval` と同じ意味と既定値とする。`respectRobots` は `true` のときだけ CLI の `--respect-robots` に相当し、既定は `false` とする。`timeout` は「タイムアウト」の `mcp` の `crawl` の行の上限を秒数で指定する。

`cookies` には、MCP サーバーの環境変数 `MONOMI_COOKIES_DIR` が指すディレクトリ直下のファイル名だけを指定できる。環境変数が未設定または空文字列なら、state directory 直下の `cookies` ディレクトリを使う。指定したディレクトリやファイルが存在しない場合、別の場所は探さない。`cookies` を省略した呼び出しでは、Cookie ファイルを読み込まない。

空の名前、`.`、`..`、絶対パス、ディレクトリを含むパスは受け付けない。シンボリックリンクなどを介してディレクトリ外のファイルを読み取らない。指定範囲内の通常ファイルと確認できない場合は、ブラウザを起動せず `cookies` のツールエラーを返す。

`crawl` の `outputDir` は CLI の `--output-dir` に対応し、state directory の `crawl` 直下のディレクトリ名だけを受け付ける。空文字列、`.`、`..`、絶対パス、階層を含む名前、`links` との併用は入力エラーとする。シンボリックリンクなどを介して専用ディレクトリ外へ書き込まない。

### ツールの出力

`search` ツールの検索、`fetch` ツールの取得、`crawl` ツールの巡回は、CLI の `search` / `fetch` / `crawl` と同じ規定（全 engine の並列試行と統合、challenge / captcha の再試行、経路の選択、`robots.txt` による制限、収集と訪問、並列訪問と要求間隔、リダイレクト・自動遷移と失敗、タイムアウト、出力の形式）に従う。この3ツールは CLI の stdout / stderr や終了コードをツールの応答へ流用しない。

| ツール | `structuredContent` と `outputSchema` | `content` |
| --- | --- | --- |
| `search` | CLI の `--json` と同じオブジェクト。`query`・`engines`・`tookMs`・`results` は必須、`errors` は任意とする。`outputSchema` は各結果の必須フィールドを含めてこの形を定義する | CLI の `--json` が無いときと同じ Markdown の `type: "text"` のブロック 1個 |
| `fetch` | CLI の `fetch` と同じオブジェクト。`url`・`backend`・`body`・`tookMs` は必須とし、`title` と `fallbacks` は任意とする。`outputSchema` はこの形を定義する | `structuredContent` と同じオブジェクトを JSON で表した `type: "text"` のブロック 1個 |
| `crawl` | CLI の `crawl` と同じオブジェクトに、時間切れで終わったときだけ `timedOut: true` を加える。`links` と各リンクの 3項目は必須とし、`format` が `links` 以外では `pages` も必須とする。`outputSchema` はこの形を定義する | `structuredContent` と同じオブジェクトを JSON で表した `type: "text"` のブロック 1個 |
| `browse` | CLI の `stdout`・`stderr`（文字列）と `exitCode`（整数）を必須とする | stdout をテキストブロック 1個で返す。stderr が空でなければ続けて別のテキストブロックで返す |

`browse` は CLI の終了コード 0 を成功とする。CLI が出力内で操作の失敗を報告した場合も、その内容をそのまま返す。スナップショットや画像の出力先は CLI に従う。

### エラーとタイムアウト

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

呼び出し全体の上限は、有効な呼び出しを受け付けた時点から結果を確定するまでを測り、枠の空きを待つ時間、Camoucat 本体の初回の導入、ブラウザの起動、検索の並列試行と統合、検索と取得の再試行、巡回を含む。`crawl` 以外のツールの上限は 300 秒で、各段階の上限（「タイムアウト」の表）が先に達したときは CLI の規定に従って再試行できる。呼び出し全体の上限では再試行しない。

## `monomi setup`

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
