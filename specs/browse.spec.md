# `monomi browse`

開発者と利用者に向けて、内蔵 Playwright CLI への引数の受け渡し、セッションと出力を定める。本文で指定した方式以外は実装に委ねる。

内蔵 CLI と接続先は [常駐ブラウザの仕様](browser.spec.md) に従う。

`open` のブラウザ接続先を除き、`browse` より後の引数とオプションは順序と値を保って内蔵 CLI に渡す。セッションの選択（`-s=<session>` や省略時の既定セッション）を含め、その解釈は内蔵 CLI に従う。内蔵 CLI の stdout、stderr、終了コードをそのまま返す。

| 条件・操作 | 結果 |
| --- | --- |
| `--help`、`--version` などブラウザを必要としない操作 | server の起動やブラウザの導入・接続をせずに実行する |
| `open [url]` でセッションを開く | [`server start` の規定](server.spec.md#monomi-server-start) で稼働中の server を使い、未起動なら起動する。常駐ブラウザに自動接続し、利用者の設定に別の接続先があっても常駐ブラウザの ws エンドポイントを優先する。URL があればそのページを開く |
| server の自動起動に失敗した | エラー 1行を stderr へ出力し、終了コード 1 で終わる |
| 開いたセッションで `snapshot` や `click <target>` を実行する | コマンドをまたいで同じセッションのページを操作する |
| `close` を実行する | 選択したセッションだけを閉じる。他のセッションや実行中の検索・取得は継続する |

server の自動起動や稼働確認で `server start` が返す ws エンドポイントと `Log:` の行は出力しない。`monomi browse` は `search`・`fetch`・`crawl` の枠を使わない。
