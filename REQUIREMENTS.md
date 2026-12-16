# REQUIREMENTS.md

この文書は、stealthserp の要件を確認する利用者と開発者に向けて、解決する課題と期待する成果を定める。

## 課題

検索エンジンと Web サイトはロボット検出を行う。公式 API を使わずに検索結果やページ本文を取得しようとすると、captcha ページや空の結果で阻まれることがある。

YouTube や X（Twitter）、GitHub、Reddit などのサイトでは、ページを描いても求める情報（字幕、ツイートの本文、コメント、回答など）が取り出せないか、取り出しにくい。こうした情報はサイトごとの API で取得できるが、X のタイムラインやリプライのようにログイン状態を要るものがある。X はパスワードでログインする画面を廃止しており、プログラムから認証情報を渡してログインできない。

ブラウザの自動操作中に、利用者の手動操作が必要になることがある。別のブラウザを開いても、作業中のページや入力内容をそのまま引き継げない。

従来の取得手段は、検索結果の解析を別プロセスのサーバーに任せ、本文の抽出に Python を使い、ブラウザ本体を別に管理するなど外部依存が多く、独立したソフトウェアとして再利用しにくい。

## 目的

利用者が、ロボット検出を受けにくいブラウザ（Camoufox）経由で、検索結果とページ本文をコマンドラインから取得できるようにする。サイトごとの API で得られる情報も、ブラウザで描かずに直接取得できるようにする。利用者が X に手動でログインし、そのログイン状態を使って取得できるようにする。あわせて、コーディングエージェントが Playwright クライアントから同じ Camoufox を操作でき、MCP クライアントから検索と取得を行えるようにする。

## 期待する成果

- 利用者が `stealthserp search "<query>"` で、言語と検索エンジンを指定して検索結果を Markdown または JSON で得られる
- 利用者が `stealthserp fetch <url>` で、一般のページ本文と、サイト別の情報（YouTube・X・GitHub・Reddit・Stack Overflow・Hacker News・Wikipedia・arXiv・フィード）を Markdown または JSON で得られる
- 利用者が `stealthserp login twitter` で X に手動でログインし、ログイン状態を保存できる。保存したログイン状態で `stealthserp fetch` がログインを要る情報を取得できる。ログイン中の画面は `stealthserp display show` / `stealthserp display hide` で共有・非公開にできる
- コーディングエージェントが `stealthserp serve` の ws エンドポイントに playwright-cli で接続し、ブラウザを操作できる
- 自動操作を一時中断し、`stealthserp display show` で `serve` の画面を共有して利用者が手動操作できる。`stealthserp display hide` で共有を終了した後、エージェントは手動操作の結果を保った同じセッションで自動操作を再開できる
- コーディングエージェントが MCP クライアントから、検索結果とページ本文を取得できる

## 制約

- 検索と取得は、検索エンジンや取得対象のサイトの API キーを必須としない。GitHub は、利用者が token を環境変数で渡せば認証付きで使う
- Python で実装し、`uv` で管理されるパッケージとして配布する。Python 3.12 から 3.14 で動き、`uvx stealthserp` で実行できる。Go の runtime や、別に起動しておく server process を必要としない
- Camoufox は公式 launcher（Python パッケージ `camoufox`）を使う。ブラウザ本体は配布物に同梱せず、実行時に公式 launcher が利用者の環境へ導入する
- ブラウザは、それを起動したコマンド・server・MCP サーバーが所有し、それぞれの終了時に閉じる。コマンド間でブラウザを共有しない
- ページ本文の抽出は Python の `trafilatura` を使う
- 検索結果の解析は、openserp（MIT）の実装を移植した内蔵 parser で行う。対象は Google・DuckDuckGo・Bing の 3 engine で、organic の結果（タイトル・URL・スニペット）の取り出しに限る
- openserp は MIT ライセンスであり、移植した部分には元の著作権表示を残す
- サイト別の取得の対象は、動画は YouTube、SNS は X のみとする
- X のログインは利用者がブラウザで手動で行う。CLI は認証情報を受け取らない
- `login twitter` と `serve` の画面共有は Linux 専用とし、VNC 接続はループバックに限定する。共有対象を一意に特定できないときは、画面を公開しない
