#!/usr/bin/env python3
"""ログイン済み Codex app-server を操作する CLI。"""

from __future__ import annotations

import argparse
import json
import sys

from codex_app_client import AppServerError, CodexAppServerClient


def print_event(message: dict[str, object]) -> None:
  method = message.get("method", "response")
  params = message.get("params", {})
  if method == "item/agentMessage/delta":
    delta = params.get("delta", "") if isinstance(params, dict) else ""
    print(str(delta), end="", flush=True)
  else:
    print(f"\n[{method}] {json.dumps(params, ensure_ascii=False)}", flush=True)


def build_parser() -> argparse.ArgumentParser:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("--socket", required=True, help="app-server の Unix ソケットパス")
  parser.add_argument("--workspace", required=True, help="操作を許可する作業フォルダ")
  parser.add_argument("--model", help="thread/start に渡すモデル名")
  parser.add_argument("prompt", nargs="?", help="送信するプロンプト")
  parser.add_argument("--exec", nargs=argparse.REMAINDER, dest="command", help="安全なコマンド実行")
  parser.add_argument("--read", metavar="PATH", help="作業フォルダ内の UTF-8 ファイルを読む")
  parser.add_argument("--write", nargs=2, metavar=("PATH", "TEXT"), help="作業フォルダ内へ UTF-8 テキストを書く")
  parser.add_argument("--search", metavar="QUERY", help="Codex の組み込み Web検索を使う")
  return parser


def main() -> int:
  args = build_parser().parse_args()
  try:
    with CodexAppServerClient(args.socket, args.workspace, print_event) as client:
      if args.command is not None:
        result = client.execute_command(args.command)
        print(json.dumps(result, ensure_ascii=False, indent=2))
      elif args.read:
        print(client.workspace.read_text(args.read), end="")
      elif args.write:
        path = client.workspace.write_text(args.write[0], args.write[1])
        print(f"書き込みました: {path}")
      elif args.search:
        client.start_thread(args.model)
        client.search_web(args.search)
      elif args.prompt:
        client.start_thread(args.model)
        try:
          client.send_prompt(args.prompt)
        except KeyboardInterrupt:
          client.cancel()
          print("\nキャンセルしました", file=sys.stderr)
      else:
        build_parser().error("prompt または --exec を指定してください")
  except (AppServerError, OSError) as exc:
    print(f"エラー: {exc}", file=sys.stderr)
    return 1
  return 0


if __name__ == "__main__":
  raise SystemExit(main())
