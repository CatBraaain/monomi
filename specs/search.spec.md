# `monomi search "<query>"`

開発者と利用者に向けて、検索エンジンごとの試行、検索結果の統合と出力を定める。本文で指定した方式以外は実装に委ねる。

コマンドの呼び出しと終了は [CLI の共通規定](cli.spec.md) に従う。検索には [常駐ブラウザの利用](browser.spec.md#常駐ブラウザの利用) と [challenge / captcha の検出](browser.spec.md#challenge--captcha-の検出) を適用する。

## 用語

- engine: 検索エンジン。優先順は `google`（Google）、`startpage`（Startpage）、`duckduckgo`（DuckDuckGo）、`bing`（Bing）、`brave`（Brave）とする
- parser: 検索ページの HTML から結果を取り出す処理

## 固定する方式

| 項目 | 方式 |
| --- | --- |
| SERP parser | 全 engine で独自実装の内蔵 parser を使う |

## タイムアウト

| 対象 | 上限 |
| --- | --- |
| 検索結果または challenge / captcha の出現待ち | 各試行で 10秒（250ms 間隔で検査） |
| `search` の Google の opaque なリンクの解決 | リンクごとに 15秒 |

## 入力と結果

| 条件・状態 | 操作 | 結果 |
| --- | --- | --- |
| `<query>` がある | 検索実行 | 全 engine を並列に試行する。各 engine の成否が確定した時点で、1件以上の結果を返した engine があれば、そのすべての結果を「検索結果の統合」に従ってまとめて出力する |
| `--lang <code>` がある | 検索実行 | `<code>` を小文字へ正規化し、「`--lang` の対応表」に従って各 engine の検索 URL に言語指定を反映する |
| `--json` がある | 出力 | 単一の JSON を stdout へ出力する |
| `--json` が無い | 出力 | Markdown を stdout へ出力する |
| 全 engine が失敗した | 出力 | `Search failed: <engine>: <失敗理由>; <engine>: <失敗理由>; ...` の形で全 engine の最後の失敗理由を優先順に並べ、1行を stderr へ出力して終了コード 1 で終わる |

## engine ごとの試行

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

## 検索ページと結果の取り出し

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

## 検索結果の統合

1. 全 engine の結果を `url` の文字列が一致するものごとにまとめる。各 URL を返した engine のうち、優先順が最も高いものを代表とする。`title`・`snippet`・`display_url`・`type` は代表の結果をそのまま使い、欠けた値を他の engine から補わない。
2. URL ごとに、その URL を返した各 engine 内の順位の逆数を合計し、返した engine 数を掛けてスコアとする。例えば 2つの engine で 2位と 4位なら `(1/2 + 1/4) × 2 = 1.5` となる。
3. スコアの高い順に並べる。同点なら代表の engine 内の順位が小さい方を先にし、それも同じなら代表の優先順に従う。試行の完了順は使わない。
4. 上位 10件を出力し、出力順に `rank` を 1 から振る。

## `--lang` の対応表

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

## `--json` の出力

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

## Markdown の出力

1行目の括弧内に JSON の `engines` と同じ一覧を `, ` 区切りで置く。空行を 1つ挟み、結果ごとに次の 2行のブロックを置く。

```text
# <query> (google, startpage, duckduckgo)

1. [<title>](<url>)
   <snippet>
```

`snippet` が無い結果は 2行目を出力しない。`title` が無い結果は `title` の代わりに `<url>` をリンクの文字に使う。`title` と `snippet` の中の改行は空白に置き換え、`` ` ``、`*`、`_`、`[`、`]` を `\` で escape する。URL に `(`、`)`、空白のいずれかを含むときは、URL を `<` と `>` で囲む。
