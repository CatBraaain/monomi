# REQUIREMENTS.md

この文書は、stealthserp の要件を確認する利用者と開発者に向けて、解決する課題と期待する成果を定める。

## 課題

検索エンジンと Web サイトはロボット検出を行う。公式 API を使わずに検索結果やページ本文を取得しようとすると、captcha ページや空の結果で阻まれることがある。従来の取得手段は、検索結果の解析を別プロセスのサーバーに任せ、本文の抽出に Python を使い、ブラウザ本体を別に管理するなど外部依存が多く、独立したソフトウェアとして再利用しにくい。

## 目的

利用者が、ロボット検出を受けにくいブラウザ（Camoufox）経由で、検索結果とページ本文をコマンドラインから取得できるようにする。あわせて、コーディングエージェントが Playwright クライアントから同じ Camoufox を操作できるようにする。

## 期待する成果

- 利用者が `stealthserp search "<query>"` で検索結果を Markdown または JSON で得られる
- 利用者が `stealthserp fetch <url>` でページ本文を Markdown で得られる
- コーディングエージェントが `stealthserp serve` の ws エンドポイントに playwright-cli で接続し、ブラウザを操作できる

## 制約

- 検索と取得は、検索エンジンやサイトの API キーを必要としない
- TypeScript で実装し、npm パッケージとして配布する。Node.js だけで動き、Python・Go・別サーバーを必要としない
- Camoufox は公式 launcher（npm `camoufox`）を使う。ブラウザ本体は配布物に同梱せず、実行時に公式 launcher が利用者の環境へ導入する
- ページ本文の抽出は npm `trafilatura` を使う
- 検索結果の解析は、openserp（MIT）の実装を移植した内蔵 parser で行う。対象は Google・DuckDuckGo・Bing の 3 engine で、organic の結果（タイトル・URL・スニペット）の取り出しに限る
- openserp は MIT ライセンスであり、移植した部分には元の著作権表示を残す
