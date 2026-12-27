# `monomi setup`

開発者と利用者に向けて、Camoucat 本体と Linux の共有ライブラリの導入条件と結果を定める。本文で指定した方式以外は実装に委ねる。

コマンドの呼び出しと終了は [CLI の共通規定](cli.spec.md) に従う。

Camoucat 本体を導入し、Linux では Camoucat の起動に必要な共有ライブラリを導入する。共有ライブラリの導入は Debian / Ubuntu 系 Linux で行え、root または sudo を必要とする。それ以外の Linux で不足があるときは、導入に失敗したものとして扱う。導入には `Xvfb` と font も含まれ、導入後の Linux は [ブラウザの表示モード](browser.spec.md#ブラウザの表示モード) の `Xvfb` がある行に従う。

## 固定する方式

| 項目 | 方式 |
| --- | --- |
| Linux の共有ライブラリ | 不足の検出には、Camoucat 本体の導入先の `camoucat-bin` と `libxul.so` を `ldd` に渡し、`not found` になる共有ライブラリを不足とする。導入には Python パッケージ `playwright==1.62.0` の `install-deps firefox`（同パッケージが Firefox のために導入する package の一覧）を使う。package 名の対応表は持たない |

## タイムアウト

| 対象 | 上限 |
| --- | --- |
| `setup` の Camoucat 本体の導入と共有ライブラリの導入 | 上限なし。完了まで待つ |

## 導入と出力

| 条件・状態 | 操作 | 結果 |
| --- | --- | --- |
| `CAMOUFOX_EXECUTABLE_PATH` があり、その path がファイルである | 確認 | その path を Camoucat 本体の path として使い、公式 launcher による導入は行わない |
| `CAMOUFOX_EXECUTABLE_PATH` があり、その path がファイルでない | 実行 | エラー 1行を stderr へ出力し、終了コード 1 で終了する |
| `CAMOUFOX_EXECUTABLE_PATH` が無い | 導入 | [Camoucat 本体の導入](browser.spec.md#前提と依存) の直列化に従って公式 launcher が Camoucat 本体を確認し、無ければダウンロード・検証・展開する。進捗は stderr へ出力する。導入に失敗したらエラー 1行を stderr へ出力し、終了コード 1 で終了する |
| macOS・Windows | 出力 | `Camoucat is ready at <path>` を 1行 stdout へ出力し、終了コード 0 で終了する |
| Linux で、Camoucat 本体の共有ライブラリがすべて解決できる | 出力 | `Camoucat is ready at <path>` を 1行 stdout へ出力し、終了コード 0 で終了する |
| Linux で、共有ライブラリの不足を判定できない | 実行 | 理由を記したエラー 1行を stderr へ出力し、終了コード 1 で終了する |
| Debian / Ubuntu 系 Linux で、解決できない共有ライブラリがある | 導入 | Playwright の `install-deps firefox` を実行し、その出力を stderr へ出す。sudo の prompt はそのまま出す。成功したら `Camoucat is ready at <path>` を 1行 stdout へ出力し、終了コード 0 で終了する |
| 共有ライブラリの導入に失敗した | 実行 | 不足している共有ライブラリ名を記したエラー 1行を stderr へ出力し、終了コード 1 で終了する |

`<path>` は Camoucat 本体の実行ファイルの path とする。
