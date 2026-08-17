# Codex app-server Python クライアント

ログイン済みの `codex app-server` に、APIキーなしで接続する Python 3.12+ の最小クライアントです。外部 API へ直接接続せず、認証は起動済み app-server に任せます。

## 起動

別ターミナルで app-server を起動します。既存のログイン済み Codex 環境を使う場合は、デフォルト Unix ソケットで起動します。

```bash
codex app-server --listen unix://
```

`codex app-server daemon start` を使う場合も、実際の Unix ソケットパスを `--socket` に指定してください。

Unix ソケットのパスは環境ごとに異なります。確認例：

```bash
lsof -U -a -c codex
find "$TMPDIR" "$HOME/.codex" -type s -print 2>/dev/null
```

Unix ソケットは単純な JSONL ではなく、WebSocket over Unix socket で通信します。本クライアントは標準ライブラリで WebSocket ハンドシェイクとフレーム処理を行います。

## 使い方

```bash
python codex_client.py \
  --socket /Users/<name>/.codex/app-server-control/app-server-control.sock \
  --workspace ./safe-work \
  "この作業フォルダの構成を説明してください"
```

Web検索を使う依頼はプロンプトに明示します。検索自体は Codex の組み込み機能が実行します。

```bash
python codex_client.py --socket /Users/<name>/.codex/app-server-control/app-server-control.sock --workspace ./safe-work \
  "公式ドキュメントをWeb検索し、出典付きで比較してください"
python codex_client.py --socket /Users/<name>/.codex/app-server-control/app-server-control.sock --workspace ./safe-work \
  --search "Python 3.12 の新機能"
```

コマンド実行とファイル操作は作業フォルダに限定されます。

```bash
python codex_client.py --socket /Users/<name>/.codex/app-server-control/app-server-control.sock --workspace ./safe-work \
  --exec python -c 'print("hello")'
python codex_client.py --socket /Users/<name>/.codex/app-server-control/app-server-control.sock --workspace ./safe-work \
  --write notes.txt "確認済み"
python codex_client.py --socket /Users/<name>/.codex/app-server-control/app-server-control.sock --workspace ./safe-work \
  --read notes.txt
```

プロンプト実行中に `Ctrl-C` を押すと `turn/interrupt` を送信します。

## 安全性

- APIキー、OpenAI SDK、直接の OpenAI API 通信は使用しません。
- `thread/start.sandbox` に `workspace-write`、`turn/start.sandboxPolicy.type` に `workspaceWrite` を指定します（app-server の API ごとに表記が異なります）。
- `../secret.txt` のような作業フォルダ外のパスはクライアント側でも拒否します。
- サンドボックス外で動作する `thread/shellCommand` と `process/spawn` は公開していません。
- app-server 側の設定や管理ポリシーが優先されます。未知の構成では未確認です。

## MCP

MCP サーバーは app-server 側の設定に従って起動します。不要な MCP は設定から無効化すると、起動時間と進捗通知を減らせます。

起動に時間がかかる MCP には、例えば次のようにタイムアウトを設定できます。

```toml
[mcp_servers.serena]
startup_timeout_sec = 60
```

設定反映後、`mcpServer/startupStatus/updated` の `status` が `ready` になれば起動成功です。`failed` の場合は `error` と `failureReason` を確認してください。

## テスト

依存パッケージなしで実行できます。

```bash
python -m unittest -v
python -m py_compile codex_app_client.py codex_client.py test_codex_app_client.py
```
