# ブラウザ操作スキル `monomi-browse`

開発者と利用者に向けて、CLI 版と MCP 版のスキルの内容、配布方法、検証条件を定める。本文で指定した方式以外は実装に委ねる。

[内蔵 CLI](browse.spec.md) と同じバージョンの Playwright に同梱された `playwright-cli` スキルから、CLI 版と MCP 版をあらかじめ生成して管理する。

開発時の検証は、次の条件をすべて満たした場合にだけ成功する。

- monomi の依存指定で Playwright を単一のバージョンに固定している。
- スキルの生成に使う Playwright のバージョンが、依存指定で固定したバージョンと一致する。
- 管理している CLI 版と MCP 版のファイル構成と内容が、それぞれの再生成結果と一致する。

どの取得元でも、ブラウザを起動せずに、生成済みの `SKILL.md` と `references/` の参照資料をそのまま取得できる。スキル名は `monomi-browse` とし、本文から参照資料をたどれるように相対パスを保つ。

- CLI 版は skills CLI で monomi のリポジトリを指定して取得できる。
- MCP 版は公式の [Skills over MCP 拡張](mcp.spec.md#skills-over-mcp)（`io.modelcontextprotocol/skills`）で取得できる。

## 操作例の変換

本文と参照資料の `playwright-cli` の操作例を、コマンドの種類によらず次の形式で提供する。引数の順序と値を保つ。コマンド名ではない `.playwright-cli/` などのパスは変更しない。

| 版 | 形式 | `playwright-cli fill e5 "search query"` の変換例 |
| --- | --- | --- |
| CLI | コマンド名を `monomi browse` に置き換える。シェルによる出力の加工や保存はそのまま使える | `monomi browse fill e5 "search query"` |
| MCP | `browse` ツール名と、その入力を JSON で示す。空白や改行を含む引用符付きの引数も、引用符を解釈した後の値を 1 要素とする | `browse` に `{"args":["fill","e5","search query"]}` を渡す |

MCP では、パイプやリダイレクトなどシェルが処理する部分は `args` に含めず、呼び出し側が `stdout` をどう扱うかを示す。引用符内の `|` や `>` は引数の一部として保つ。

両方のスキルで、`open` が常駐ブラウザに接続することと、同じページで操作を続けるには同じセッション名を使うことを説明する。別のブラウザを起動する前提の `open` の例と、外部の `playwright-cli` の導入手順は載せない。
