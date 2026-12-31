# 常駐ブラウザ

monomi の開発者と利用者に向けて、Camoucat の導入、起動、共有、接続と challenge / captcha の検出条件を定める。本文で指定した方式以外は実装に委ねる。

## 固定する方式

| 項目 | 方式 |
| --- | --- |
| ブラウザ | Camoucat 本体の導入と位置の解決には Python 版の公式 launcher `camoucat==0.5.12`（`camoucore` 0.8.3、ブラウザ 159.0-beta.48）を使う。環境変数 `CAMOUFOX_EXECUTABLE_PATH` があればそれを最優先する。ブラウザは Playwright で直接起動し、公式 launcher による fingerprint の生成と適用は行わない |
| Linux の仮想ディスプレイ | monomi が `Xvfb` を明示ディスプレイ番号で起動し、ブラウザはそのディスプレイへ headed で起動する。`Xvfb` の `-displayfd` によるディスプレイ番号の自動採番は、`/tmp/.X11-unix` が読み取り専用の環境（WSLg 等）で失敗するため使わない |
| Playwright | `server`、`search`、`fetch`、`crawl`、`monomi browse` は Python パッケージ `playwright==1.62.0` を共用する。`server` は同梱の Node.js と `playwright-core` で Playwright server を起動する。`monomi browse` は同じパッケージの内蔵 CLI（`playwright cli`）を使う。いずれも Node.js、npm、外部の `playwright-cli` の別途導入を必要としない |
| 常駐ブラウザへの接続 | `search`、`fetch`、`crawl`、`monomi browse` は既定ポートの server が公開する ws エンドポイントに接続する |

## 前提と依存

- Camoucat 本体は配布物に同梱しない。本体が無いときは、`setup` の実行時、または server が最初にブラウザを起動するときに、公式 launcher がダウンロード・検証・展開する
- 同じ導入先を使う複数の `monomi` プロセスは、Camoucat 本体の確認、必要な場合の導入、導入後の再確認を一連の処理として 1 プロセスずつ行う。後続のプロセスはこの処理が終わるのを待ってから導入状況を確認し、導入済みなら再ダウンロードしない
- Linux では、Camoucat の起動に GTK3・Pango・NSS・dbus・ALSA と X 系（`libXcomposite`・`libXdamage`・`libXrandr`）の共有ライブラリが要る。共有ライブラリの導入は、利用者が `monomi setup` を実行したときに限る

## 用語

- 試行: `search` では 1つの engine について、`fetch` では 1つの backend について、結果を得るまでの一連の処理。Camoucat を使う試行は、新しいブラウザコンテキストでページを開き、解析と、Google の `search` では結果 URL の解決までを行う
- challenge / captcha ページ: 「challenge / captcha の検出」の条件に一致するページ
- Akamai の interstitial: 「challenge / captcha の検出」の Akamai の条件に一致するページ
- ws エンドポイント: Playwright server の接続先 URL
- 常駐ブラウザ: 既定のポート（9379）で待ち受ける server が起動して所有する Camoucat
- 枠: 常駐ブラウザを同時に使える `search`・`fetch`・`crawl` の件数。全エージェント合わせて4つ
- state directory: 全 OS 共通で、`XDG_STATE_HOME` が絶対パスならその直下の `monomi`、それ以外は `~/.local/state/monomi`。`~` はユーザーのホームディレクトリを表す

## ブラウザの表示モード

| 条件 | 表示モード |
| --- | --- |
| Linux で `Xvfb` がある | 仮想ディスプレイ。monomi が `Xvfb` を空きのディスプレイ番号で起動し、そのディスプレイへ headed でブラウザを起動する。同時に複数起動してもディスプレイ番号が衝突しない番号を選ぶ |
| Linux で `Xvfb` が無い | headless |
| macOS・Windows | headless |

いずれのモードでも実画面にブラウザのウィンドウを表示しない。

## ブラウザの所有

各 server は起動時に専用のブラウザを立ち上げ、所有する。`search`、`fetch`、`crawl`、`monomi browse` は常駐ブラウザを使い回し、利用終了後も server と常駐ブラウザは動き続ける。

server の終了時には、成否にかかわらずブラウザと `Xvfb` を閉じる。閉じたことを確認できなかったときは、その旨を stderr の警告として出力する。stdout と終了コードは変えない。

## 常駐ブラウザの利用

`search` と `crawl` は処理の開始時に、`fetch` は最初に Camoucat 経路を試行するときに、次の手順で常駐ブラウザを使う。Camoucat を使わない backend の試行は、この手順を行わず、枠も使わない。

1. `search`・`fetch`・`crawl` の1件ごとに枠を1つ取る。4つすべてが使われていれば、空きを待つ
2. [`server start` の規定](server.spec.md#monomi-server-start) で server の稼働を確認し、稼働していなければ起動する。記録された ws エンドポイントへ接続する。この間は、進捗や警告は stderr へ出力し、ws エンドポイントと `Log:` の行は出力しない
3. `search`・`fetch` は試行ごと、`crawl` はコマンドまたはツール呼び出しごとに新しいブラウザコンテキストを使い、完了・失敗・中止時に閉じる
4. `search`・`fetch`・`crawl` の終了時（成功・失敗・中止のいずれも）に、接続を閉じて枠を放す。server は動き続ける

| 条件・状態 | 結果 |
| --- | --- |
| 最初に常駐ブラウザを使う試行の前に、手順2で server の起動が `server start` の規定で失敗した、または ws エンドポイントへの接続が「タイムアウト」の上限に達した・失敗した | CLI はエラー 1行を stderr へ出力し、終了コード 1 で終わる。MCP はツールエラーで理由を返す。Linux で共有ライブラリの不足によりブラウザを起動できないときは、ツールエラーに `monomi setup` を実行する案内を添える |

`search` と `fetch` の切断後の再試行では、手順2をもう一度行う。server の起動または再接続に失敗したら、その再試行の失敗とし、追加の再試行は行わない。失敗理由はタイムアウトなら `timeout`、それ以外なら `error: <メッセージ>` とする。

## タイムアウト

| 対象 | 上限 |
| --- | --- |
| ブラウザ（仮想ディスプレイを含む）の起動（Camoucat 本体の導入を除く） | 60秒 |
| `search`・`fetch`・`crawl` の常駐ブラウザへの接続 | 60秒 |
| 検索ページ・取得対象ページ・`crawl` の訪問ページの open（`DOMContentLoaded` まで） | 30秒。`crawl` の `robots.txt` の取得と `Crawl-delay`・`--interval` の待機を除く |
| `fetch` と `crawl` のスクロール中にページ側が別文書へ自動遷移したときの `DOMContentLoaded` 待ち | ページごとに、初回と再試行でそれぞれ最初の別文書への遷移開始から通算 15秒。途中の文書が `DOMContentLoaded` に達しても、後続の遷移には同じ期限を適用する |
| CLI の `search`・`fetch`・`crawl` の枠の空き待ち | 待機自体に上限はない。`crawl` では[巡回全体の上限](crawl.spec.md#タイムアウト)に達したら待機を打ち切る |

## challenge / captcha の検出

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
