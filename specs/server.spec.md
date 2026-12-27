# `monomi server`

開発者と利用者に向けて、Playwright server の起動、停止と状態管理を定める。本文で指定した方式以外は実装に委ねる。

`server start` は server をバックグラウンドで起動する。`server stop` は稼働中の server を止め、`server restart` は止めてから起動し直す。

コマンドの呼び出しと終了は [CLI の共通規定](cli.spec.md) に従う。Camoucat の導入、ブラウザの起動上限・表示モード・所有と state directory は [常駐ブラウザの仕様](browser.spec.md) に従う。

## 固定する方式

| 項目 | 方式 |
| --- | --- |
| バックグラウンドの server の起動 | Camoucat 本体の導入状況は子プロセスの server だけが確認し、導入が必要なら開始前に親プロセスへ通知する。親プロセスは `camoucat` を import しない |
| 外部の playwright-cli からの接続 | server と Playwright の major / minor が一致するクライアントは、config（`.playwright/cli.config.json`）の `browser.remoteEndpoint` に server が公開する ws エンドポイントを指定して接続できる |

## タイムアウト

| 対象 | 上限 |
| --- | --- |
| `server stop` の、終了を要求してからのプロセスの終了待ち | 10秒 |
| `server stop` の、強制終了してからのプロセスの終了待ち | 2秒 |
| `server start` の、バックグラウンドの server の準備完了待ち（Camoucat 本体が導入済みのとき。ブラウザの起動と状態ファイルの書き込みを含む） | 90秒 |
| server の停止（`server stop`・`server restart`・server の終了シグナル）の、`search`・`fetch`・`crawl` がその server のブラウザを使い終わるまでの待ち | 上限なし。使い終わるまで待つ |

## 共通の規定

- ws エンドポイント: `--port` が無ければポート 9379、あればポート `<port>` で待ち受ける。ws エンドポイントは `ws://127.0.0.1:<port>/camoufox` になる
- 画面共有: server 起動時は非公開。共有中に server が終了したら、その画面の VNC 接続をすべて切断して待受を終了する。再起動後の画面に共有を引き継がない
- 状態ファイル: server は ws エンドポイントの準備ができた時点で、自分のプロセス ID、ブラウザのプロセス ID、Playwright server（Node 子プロセス）のプロセス ID、ws エンドポイント（仮想ディスプレイを使うときは `Xvfb` のプロセス ID も）を、state directory の `serve-<port>.json` へ書く。終了するとき、ブラウザ・Playwright server・`Xvfb` の停止を確認できたら削除する。確認できなかったときは残す
- ログファイル: server 自身と `Xvfb` と Playwright server（Node 子プロセス）の stderr を、state directory の `serve-<port>.log` へ追記する
- 停止: `server stop`、`server restart` の停止、server が終了シグナルを受けたときは、その server のブラウザを使っている `search`・`fetch`・`crawl` が無くなるまで待ってから server の終了を要求する。待ちの間に新たに使い始めた `search`・`fetch`・`crawl` も使い終わるまで待つ。強制終了は、それらがその server のブラウザを使っていないときだけ行う

## バックグラウンドの server

| 条件・状態 | 操作 | 結果 |
| --- | --- | --- |
| ブラウザ（仮想ディスプレイを含む）の起動が上限を超えた、または失敗した、または状態ファイルを書けなかった | 起動 | エラー 1行を stderr へ出力し、終了コード 1 で終了する |
| ポートが既に使われている | 起動 | `Port <port> is already in use. Use --port to choose another port.` を stderr へ出力し、終了コード 1 で終了する |
| SIGINT / SIGTERM / SIGHUP を受け取った | 終了 | 共通の規定の「停止」に従って `search`・`fetch`・`crawl` の利用が終わるのを待ってから、Playwright server とブラウザを閉じ、`Xvfb` を止め、終了コード 0 で終了する |
| ブラウザが異常終了した | 終了 | エラー 1行を stderr へ出力し、終了コード 1 で終了する。ブラウザを起動し直さない |

## `monomi server start`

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

## `monomi server stop`

| 条件・状態 | 操作 | 結果 |
| --- | --- | --- |
| 実行 | 停止 | `--port` のポート（無ければ 9379）の状態ファイルを読み、記録されたプロセスが monomi の server であれば、共通の規定の「停止」に従って `search`・`fetch`・`crawl` の利用が終わるのを待ってから終了を要求する。プロセスの終了を 10秒待ち、終わなければ、共通の規定の「停止」に従って `search`・`fetch`・`crawl` の利用が終わるのをもう一度待ってから server のプロセスを強制終了し、2秒待つ。ブラウザ・Playwright server・`Xvfb` のプロセスが残っていれば止める。それらの終了を確認できたら状態ファイルを削除し、終了コード 0 で終わる。確認できないプロセスがあれば状態ファイルを残し、エラー 1行を stderr へ出力して終了コード 1 で終わる |
| 状態ファイルが無い | 停止 | 何もせず終了コード 0 で終わる |
| 状態ファイルがあるが、読めても内容を解析できない（壊れている）、記録されたプロセスが生存していない、または monomi の server でない | 停止 | 状態ファイルに記録されたブラウザ・Playwright server・`Xvfb` のプロセスが生存していれば、それらを止める。止められたことを確認できたら状態ファイルを削除して終了コード 0 で終わる。確認できないプロセスがあれば状態ファイルを残し、エラー 1行を stderr へ出力して終了コード 1 で終わる。状態ファイルを JSON として解析できないときは、記録されたプロセスは無いものとして扱う |
| プロセスの終了を確認できない | 停止 | 状態ファイルを削除せず、エラー 1行を stderr へ出力し、終了コード 1 で終了する |

## `monomi server restart`

| 条件・状態 | 操作 | 結果 |
| --- | --- | --- |
| 実行 | 停止 → 起動 | `server stop`（`--port` を渡す）を行う。終了コード 0 で終わったら、`server start`（`--port` を渡す）を行う。出力と終了コードは、それぞれの規定に従う |
| `server stop` が終了コード 1 で終わった | 実行 | 起動せず、`server stop` の出力のまま終了コード 1 で終わる |
