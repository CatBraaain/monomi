# ブラウザ操作スキル `monomi-browse`

開発者と利用者に向けて、CLI と MCP で配布するスキルの内容と配置を定める。本文で指定した方式以外は実装に委ねる。

CLI と MCP のどちらでも、ブラウザを起動せずに `SKILL.md` と `references/` の参照資料を取得できる。スキル名は `monomi-browse` とし、本文から参照資料をたどれるように相対パスを保つ。

[内蔵 CLI](browse.spec.md) と同じ Playwright パッケージに同梱された `playwright-cli` スキルを配布時に変換する。MCP では公式の [Skills over MCP 拡張](mcp.spec.md#skills-over-mcp)（`io.modelcontextprotocol/skills`）を使う。

## 操作例の変換

本文と参照資料の `playwright-cli` の操作例を、コマンドの種類によらず次の形式で提供する。引数の順序と値を保つ。コマンド名ではない `.playwright-cli/` などのパスは変更しない。

| 取得元 | 形式 | `playwright-cli fill e5 "search query"` の変換例 |
| --- | --- | --- |
| CLI | コマンド名を `monomi browse` に置き換える。シェルによる出力の加工や保存はそのまま使える | `monomi browse fill e5 "search query"` |
| MCP | `browse` ツール名と、その入力を JSON で示す。空白や改行を含む引用符付きの引数も、引用符を解釈した後の値を 1 要素とする | `browse` に `{"args":["fill","e5","search query"]}` を渡す |

MCP では、パイプやリダイレクトなどシェルが処理する部分は `args` に含めず、呼び出し側が `stdout` をどう扱うかを示す。引用符内の `|` や `>` は引数の一部として保つ。

両方のスキルで、`open` が常駐ブラウザに接続することと、同じページで操作を続けるには同じセッション名を使うことを説明する。別のブラウザを起動する前提の `open` の例と、外部の `playwright-cli` の導入手順は載せない。

## `monomi skill <dir>`

`<dir>` はスキルの配置先となる親ディレクトリ。存在しなければ作成する。

| 条件 | 結果 |
| --- | --- |
| 生成成功 | `<dir>/monomi-browse/` に CLI 版の一式を UTF-8 で出力する。stdout には何も出さない |
| `<dir>/monomi-browse` がすでに存在する | 既存のファイルやディレクトリを変更せずに失敗する |
| 原本の読み取り、変換、出力に失敗する | 対象と原因を示し、[CLI の出力先と終了コード](cli.spec.md#出力先と終了コード) の失敗時の扱いに従う |
