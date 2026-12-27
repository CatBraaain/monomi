# `monomi fetch <url>`

開発者と利用者に向けて、指定 URL の取得経路、試行と出力を定める。本文で指定した方式以外は実装に委ねる。

URL と CLI のオプションまたは MCP の引数に応じて、サイト別の backend か Camoucat 経路で取得する。

コマンドの呼び出しと終了は [CLI の共通規定](cli.spec.md) に、`--format` と MCP の `format` は [出力形式](page-processing.spec.md#fetch-と-crawl-の出力形式) に従う。

## 用語

- backend: `fetch` の取得方法の種別。経路の名前と表示名は「JSON の `backend` の値」に示す
- 段: 1つの backend の中で順に試す取得方法の各段階（例: `stackoverflow` の API・質問フィード）。1つの backend が 1つの取得方法だけのとき、段は 1つである
- 経路: `fetch` で、URL のパターンに対応して試行する backend の列。「経路の選択」で定める
- Camoucat 経路: `camoufox` backend による取得。Camoucat でページを描き、HTML または trafilatura で抽出した本文を返す

## 固定する方式

| 項目 | 方式 |
| --- | --- |
| サイト別の取得 | 「サイト別の取得方法」の表に挙げた API とライブラリを使う。動画は YouTube、SNS は X のみを対象とする |

## 前提と依存

- `fetch` の YouTube は `yt-dlp` を使う。一部の動画では字幕などの解決に外部の JavaScript runtime が必要になる。PATH 上で `yt-dlp` が利用できる Deno（`deno`）、Node.js（`node`）の順に自動選択する。どちらも使えないときは、runtime が必要な動画の取得は失敗する
- `fetch` の GitHub は、次の順で token を探し、最初に取得できた値で API を認証付きで呼ぶ。空文字列と空白だけの値は読み飛ばす。token を取得できないときは REST API を匿名で呼ぶ。Discussion は「サイト別の取得方法」の `github` 行に従う
  1. 環境変数 `GITHUB_TOKEN`
  2. 環境変数 `GH_TOKEN`
  3. GitHub CLI の `gh auth token`（`github.com` のアクティブなアカウント）
- `fetch` の GitLab は、環境変数 `GITLAB_TOKEN`、GitLab CLI（`glab`）の `gitlab.com` 用のログイン情報の順で token を探す。空文字列と空白だけの値は読み飛ばす。最初に取得できた token で REST API と GraphQL API を認証付きで呼ぶ。取得できないときは匿名で呼ぶ

## タイムアウト

| 対象 | 上限 |
| --- | --- |
| `fetch` のサイト別 backend の各 HTTP 要求（Stack Exchange API と質問フィード、YouTube の字幕の取得、fxtwitter、GitHub の REST / GraphQL、GitLab の REST / GraphQL、Forem、Algolia、MediaWiki、arXiv、RSS のフィード） | 15秒 |
| `fetch` の YouTube のメタデータと字幕 URL の取得（`yt-dlp`） | 60秒 |

## 共通の規定

| 条件・状態 | 操作 | 結果 |
| --- | --- | --- |
| `<url>` が `http:` または `https:` の絶対 URL である | 取得 | 「経路の選択」に従って backend を順に試行し、最初に成功した試行の結果を出力する |
| `<url>` が `http:`・`https:` の絶対 URL でない | 実行 | エラー 1行を stderr へ出力し、終了コード 1 で終了する |
| 試行が失敗し、経路に次の backend がある | 取得 | 失敗した試行を `fallbacks` に記録し、次の backend を試行する |
| 経路の最後の backend の試行が失敗した | 実行 | `Fetch failed: <backend>: <失敗理由>; <backend>: <失敗理由>` の形の 1行を stderr へ出力し、終了コード 1 で終わる。失敗理由は backend ごとに最後に失敗した段のものを、試行順に並べる |

## Cookie ファイル

CLI の `--cookies <file>` にはファイルのパスを、MCP の `cookies` には [MCP のツールの入力](mcp.spec.md#ツールの入力) で定めるディレクトリ内のファイル名を指定する。

ファイルの内容から Playwright の storage state JSON と Netscape 形式の `cookies.txt` を自動判別する。JSON では `cookies` 配列だけを使う。ファイルを読み込めない、または形式が不正なときは、ページを取得しない。CLI ではエラー 1行を stderr へ出力して終了コード 1 で終わる。MCP では `cookies` のツールエラーを返す。Cookie の値はエラーやログに出力しない。

入力 URL のホストに適用できる Cookie だけを、このリクエストのブラウザコンテキストに限って使う。再試行時もページを開く前に適用する。ドメイン、サブドメインへの適用範囲、パス、有効期限、Secure などの制約を保ち、リダイレクトやページ内のリソースの取得でも、ファイル中の他サイトの Cookie は送信しない。

## 経路の選択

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

## サイト別の取得方法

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

### GitHub・GitLab の認証ヒント

API を匿名で呼び、次の条件を満たしたときだけ、`http <ステータス>` に匿名の利用枠を使い切ったことと、認証で利用枠を増やす方法を追記する。

| API | 条件 | 認証方法 |
| --- | --- | --- |
| GitHub REST | HTTP 403 または 429 で `X-RateLimit-Remaining` が `0` | `gh auth login` |
| GitLab REST・GraphQL | HTTP 429 で `RateLimit-Name` が `throttle_unauthenticated_api` または `unauthenticated_graphql_traffic_per_ip` に一致し、`RateLimit-Remaining` が `0` | `glab auth login --hostname gitlab.com` |

認証操作を待たずに「経路の選択」に従ってブラウザで取得する。成功時は取得した本文をそのまま返し、CLI はヒントを stderr に 1 回だけ出す。JSON・MCP の `fallbacks[].error` と全経路失敗時のエラーには、ヒントを含む失敗理由を使う。

## `url` の正規化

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
| `camoufox` | [本文の抽出と整形](page-processing.spec.md#本文の抽出と整形) で定めるページの `url` |

## Camoucat 経路

「経路の選択」でほかの backend の後に `camoufox` を試す経路では、直前の backend のすべての段が失敗したときに Camoucat で入力 URL を開く。

ブラウザの接続と切断後の再接続は [常駐ブラウザの利用](browser.spec.md#常駐ブラウザの利用) に従う。ページの読み込み、challenge / captcha の検査と解除待ち、自動スクロール、HTML と Markdown の取得は [ページ処理](page-processing.spec.md) に従う。

| 条件・状態 | 操作 | 結果 |
| --- | --- | --- |
| Akamai の interstitial が上限までに解除されない | 取得 | 新しいコンテキストで 1回だけ再試行する。再試行でも解除されなかったら、理由 `captcha` で失敗とする |
| Akamai 以外の challenge / captcha ページを検出した | 取得 | 新しいコンテキストで 1回だけ再試行する。再試行でも検出したら、理由 `captcha` で失敗とする |
| ページ open が失敗した | 取得 | 新しいコンテキストで 1回だけ再試行する。ブラウザとの接続が切れたときは常駐ブラウザに接続し直して再試行する。再試行も失敗したら、理由 `timeout`（タイムアウトのとき）または `error: <メッセージ>`（それ以外のとき）で失敗とする |
| ページ open 後の HTTP ステータスが 4xx・5xx | 取得 | 再試行せず、理由 `http <ステータス>` で失敗とする |
| 本文の抽出に失敗した | 取得 | 再試行せず、失敗理由を `error: <メッセージ>` とする |

## Markdown の出力

Camoucat 経路では [本文の抽出と整形](page-processing.spec.md#本文の抽出と整形) に従う。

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

## JSON の出力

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

### JSON の `backend` の値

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
