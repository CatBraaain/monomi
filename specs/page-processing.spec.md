# ページ処理

monomi の開発者と利用者に向けて、`fetch` と `crawl` の出力形式、および Camoucat で描画したページの待機・スクロール・本文抽出を定める。本文で指定した方式以外は実装に委ねる。

## `fetch` と `crawl` の出力形式

成功時は CLI の stdout に単一の JSON オブジェクトを出力する。CLI の `--format` と MCP の `format` は、結果に含める内容を次の値で指定する。

| 値 | 結果 |
| --- | --- |
| `markdown`（既定） | Markdown。`md` も同じ意味とする |
| `html` | JavaScript 実行後の DOM を HTML にしたもの。HTTP 応答の原文ではない |
| `links`（`crawl` のみ） | 発見したリンクの情報のみ |

CLI で形式が不正な場合はブラウザを起動せず、理由を stderr に 1行出力して終了コード 1 で終わる。

## ページの遷移

`fetch` の Camoucat 経路と `crawl` は、JavaScript や meta refresh などによる同じタブ内の自動遷移を許可する。ポップアップはブラウザの既定設定に従う。ポップアップが開いても、取得・巡回の対象は元のタブだけとする。Service Worker はブラウザの既定設定に従う。

## ページの読み込みと待機

ページの open には [ブラウザのタイムアウト](browser.spec.md#タイムアウト) を適用する。検査は [challenge / captcha の検出](browser.spec.md#challenge--captcha-の検出) に従う。

ページを開き（`DOMContentLoaded` まで）、`load` を最大 5秒待ち、`networkidle` を最大 5秒待つ。待っている間 250ms ごとに challenge / captcha を検査し、Akamai の interstitial 以外を検出したら待ちを打ち切る。

`fetch` の Camoucat 経路と `crawl` は、Akamai の interstitial を検出した時点に応じて、次のように解除を待つ。

- `load` または `networkidle` の待機中に検出した場合は、両方の待機が終わってから解除を待つ。
- スクロール終了時の最終検査、または `crawl` のリンク収集時に検出した場合は、その時点から解除を待つ。

解除待ちでは最大 10秒間、250ms ごとに検査する。解除されたら、同じページで `load` と `networkidle` を待ち直す。同じ試行で再び検出したときも、最初の解除待ちの開始から数えた同じ上限内で待つ。解除待ちの上限は初回と再試行にそれぞれ適用する。

## 自動スクロール

待機が終わり、challenge / captcha がなければ、ページを 1画面分ずつスクロールする。

各回の待機時間はスクロール直後から数え、待機中に文書の高さの変化を検出するたびに、その時点から数え直す。

- 500ms の時点で `networkidle` に到達していれば待機を終える。500ms を過ぎてから到達した場合はその時点で終える。
- `networkidle` に到達しなくても 2秒で待機を終える。
- 高さが変わり続けても巡回が進むように、各回のスクロールから通算 5秒で待機を打ち切る。この上限は最後の変化から 500ms 未満でも適用する。

スクロール中にページ側が別文書への自動遷移を始めたら、各回の待機とは別に、最新の遷移先の `DOMContentLoaded` を待ってから処理を続ける。[タイムアウト](browser.spec.md#タイムアウト) の上限までに `DOMContentLoaded` に達しなければ、ページの open のタイムアウトと同じ扱いで失敗・再試行を判定する。

ページ末尾に到達し、各回の待機後に確認した文書の高さが 2回連続で前回と同じなら終了する。初回はスクロール前の高さと比較する。無限に伸びるページでも最大 20回のスクロールで終了する。

`fetch` の Camoucat 経路と `crawl` は、出力形式にかかわらず、スクロール終了時の HTML で challenge / captcha の最終検査を行う。`crawl` の `links` 形式でも検査する。該当する文書の内容は結果に含めない。

## 本文の抽出と整形

`fetch` の Camoucat 経路と `crawl` でページの内容を取得するときは、スクロール終了時の最終 URL をページの `url` とし、その時点の HTML を使う。

`html` では HTML をそのまま返す。`markdown` では Python の `trafilatura` に HTML 文字列を渡して本文の Markdown を得る。本文の抽出で例外が発生したときは、そのページの取得を失敗とする。

Markdown は、1行目に `# <title>`、3行目に `- URL: <url>` を置き、空行を 1つ挟んで trafilatura が返した本文を置く。`<title>` は trafilatura が返す metadata の title とする。`title` が無いときは `# <title>` 行とその次の空行を出力せず、1行目を `- URL: <url>` にする。trafilatura が返した本文の 1行目が `# <title>` であるときは、その行とその次の空行を本文から除く。

```text
# <title>

- URL: <url>

<body>
```

trafilatura が本文を返さないときも、見出しを除いたあとに本文が無くなったときも、取得は成功とする。Markdown にはタイトル（取得できた場合）と `- URL: <url>` の行だけを残す。
