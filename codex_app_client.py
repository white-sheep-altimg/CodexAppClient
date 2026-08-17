"""ログイン済み Codex app-server 用の安全な最小クライアント。

外部 API や API キーは使用せず、既に起動済みの app-server と JSON-RPC
over Unix domain socket で通信する。ファイル操作と command/exec は
workspace_root 配下に限定し、サーバー側にも workspaceWrite を指定する。
"""

from __future__ import annotations

import json
import os
import base64
import hashlib
import socket
import struct
import secrets
from pathlib import Path
from typing import Any, Callable


class AppServerError(RuntimeError):
  """app-server が返した RPC エラーまたはクライアントエラー。"""


EventHandler = Callable[[dict[str, Any]], None]


class SafeWorkspace:
  """作業フォルダ外へのローカルファイルアクセスを拒否する。"""

  def __init__(self, root: str | os.PathLike[str]) -> None:
    self.root = Path(root).expanduser().resolve()
    self.root.mkdir(parents=True, exist_ok=True)

  def resolve(self, relative_path: str | os.PathLike[str]) -> Path:
    candidate = (self.root / relative_path).resolve()
    try:
      candidate.relative_to(self.root)
    except ValueError as exc:
      raise AppServerError("作業フォルダ外のパスは使用できません") from exc
    return candidate

  def read_text(self, relative_path: str | os.PathLike[str]) -> str:
    return self.resolve(relative_path).read_text(encoding="utf-8")

  def write_text(self, relative_path: str | os.PathLike[str], content: str) -> Path:
    path = self.resolve(relative_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


class CodexAppServerClient:
  """app-server の initialize/thread/turn ライフサイクルを扱う。"""

  def __init__(
      self,
      socket_path: str | os.PathLike[str],
      workspace_root: str | os.PathLike[str],
      event_handler: EventHandler | None = None,
      socket_factory: Callable[[], socket.socket] | None = None,
  ) -> None:
    self.socket_path = str(socket_path)
    self.workspace = SafeWorkspace(workspace_root)
    self.event_handler = event_handler
    self.socket_factory = socket_factory
    self._socket: socket.socket | None = None
    self._reader = None
    self._next_id = 1
    self.thread_id: str | None = None
    self.turn_id: str | None = None

  def connect(self) -> dict[str, Any]:
    if not self.socket_path:
      raise AppServerError("Unix ソケットのパスを指定してください")
    self._socket = self.socket_factory() if self.socket_factory else socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    if self.socket_factory is None:
      self._socket.connect(self.socket_path)
    self._websocket_handshake()
    result = self.request(
      "initialize",
      {
        "clientInfo": {
          "name": "codex_python_safe_client",
          "title": "Codex Python Safe Client",
          "version": "0.1.0",
        }
      },
    )
    self.notify("initialized", {})
    return result

  def close(self) -> None:
    if self._socket is not None:
      self._socket.close()
      self._socket = None

  def __enter__(self) -> "CodexAppServerClient":
    self.connect()
    return self

  def __exit__(self, *_: object) -> None:
    self.close()

  def _send(self, message: dict[str, Any]) -> None:
    if self._socket is None:
      raise AppServerError("app-server に接続されていません")
    payload = json.dumps(message, ensure_ascii=False).encode()
    mask = secrets.token_bytes(4)
    masked = bytes(value ^ mask[index % 4] for index, value in enumerate(payload))
    length = len(payload)
    if length < 126:
      header = bytes((0x81, 0x80 | length))
    elif length < 65536:
      header = bytes((0x81, 0x80 | 126)) + struct.pack(">H", length)
    else:
      header = bytes((0x81, 0x80 | 127)) + struct.pack(">Q", length)
    self._socket.sendall(header + mask + masked)

  def _websocket_handshake(self) -> None:
    if self._socket is None:
      raise AppServerError("app-server に接続されていません")
    key = base64.b64encode(secrets.token_bytes(16)).decode()
    request = (
      "GET / HTTP/1.1\r\n"
      "Host: localhost\r\n"
      "Upgrade: websocket\r\n"
      "Connection: Upgrade\r\n"
      f"Sec-WebSocket-Key: {key}\r\n"
      "Sec-WebSocket-Version: 13\r\n\r\n"
    ).encode()
    self._socket.sendall(request)
    response = self._receive_http_headers()
    if not response.startswith(b"HTTP/1.1 101"):
      raise AppServerError("Unix ソケットの WebSocket ハンドシェイクに失敗しました")

  def _receive_http_headers(self) -> bytes:
    if self._socket is None:
      raise AppServerError("app-server に接続されていません")
    data = bytearray()
    while b"\r\n\r\n" not in data:
      chunk = self._socket.recv(1)
      if not chunk:
        raise AppServerError("WebSocket ハンドシェイク中に接続が閉じられました")
      data.extend(chunk)
      if len(data) > 16_384:
        raise AppServerError("WebSocket ヘッダーが大きすぎます")
    return bytes(data)

  def notify(self, method: str, params: dict[str, Any]) -> None:
    self._send({"method": method, "params": params})

  def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
    request_id = self._next_id
    self._next_id += 1
    self._send({"id": request_id, "method": method, "params": params})
    while True:
      message = self._read_message()
      if message.get("id") != request_id:
        self._emit(message)
        continue
      if "error" in message:
        raise AppServerError(str(message["error"]))
      return message.get("result", {})

  def _read_message(self) -> dict[str, Any]:
    if self._socket is None:
      raise AppServerError("app-server に接続されていません")
    while True:
      payload = self._receive_frame()
      if payload is None:
        continue
      try:
        return json.loads(payload.decode("utf-8"))
      except json.JSONDecodeError as exc:
        raise AppServerError("app-server から不正な JSON を受信しました") from exc

  def _receive_frame(self) -> bytes | None:
    if self._socket is None:
      raise AppServerError("app-server に接続されていません")
    first, second = self._receive_exact(2)
    opcode = first & 0x0F
    length = second & 0x7F
    if length == 126:
      length = struct.unpack(">H", self._receive_exact(2))[0]
    elif length == 127:
      length = struct.unpack(">Q", self._receive_exact(8))[0]
    masked = bool(second & 0x80)
    mask = self._receive_exact(4) if masked else b""
    payload = self._receive_exact(length)
    if masked:
      payload = bytes(value ^ mask[index % 4] for index, value in enumerate(payload))
    if opcode == 0x9:
      self._send_control_frame(0xA, payload)
      return None
    if opcode == 0x8:
      raise AppServerError("app-server が WebSocket 接続を閉じました")
    if opcode != 0x1:
      return None
    return payload

  def _receive_exact(self, size: int) -> bytes:
    if self._socket is None:
      raise AppServerError("app-server に接続されていません")
    data = bytearray()
    while len(data) < size:
      chunk = self._socket.recv(size - len(data))
      if not chunk:
        raise AppServerError("app-server が接続を閉じました")
      data.extend(chunk)
    return bytes(data)

  def _send_control_frame(self, opcode: int, payload: bytes) -> None:
    if self._socket is None:
      raise AppServerError("app-server に接続されていません")
    mask = secrets.token_bytes(4)
    masked = bytes(value ^ mask[index % 4] for index, value in enumerate(payload))
    self._socket.sendall(bytes((0x80 | opcode, 0x80 | len(payload))) + mask + masked)

  def _emit(self, message: dict[str, Any]) -> None:
    if self.event_handler is not None:
      self.event_handler(message)

  def start_thread(self, model: str | None = None) -> str:
    params: dict[str, Any] = {
      "cwd": str(self.workspace.root),
      "approvalPolicy": "never",
      "sandbox": "workspace-write",
    }
    if model:
      params["model"] = model
    result = self.request("thread/start", params)
    try:
      self.thread_id = result["thread"]["id"]
    except (KeyError, TypeError) as exc:
      raise AppServerError("thread/start の応答に thread.id がありません") from exc
    return self.thread_id

  def send_prompt(self, prompt: str) -> str:
    if not self.thread_id:
      self.start_thread()
    result = self.request(
      "turn/start",
      {
        "threadId": self.thread_id,
        "input": [{"type": "text", "text": prompt}],
        "cwd": str(self.workspace.root),
        "sandboxPolicy": {"type": "workspaceWrite"},
      },
    )
    self.turn_id = result.get("turn", {}).get("id")
    self._stream_until_complete()
    return self.turn_id or ""

  def search_web(self, query: str) -> str:
    """Codex の組み込み Web 検索を使うよう明示した依頼を送る。"""
    return self.send_prompt(f"Web検索を使って調査してください。検索語: {query}")

  def _stream_until_complete(self) -> None:
    while True:
      message = self._read_message()
      self._emit(message)
      if message.get("method") == "turn/completed":
        return

  def cancel(self) -> None:
    if not self.thread_id or not self.turn_id:
      raise AppServerError("キャンセル可能なターンがありません")
    self.request("turn/interrupt", {"threadId": self.thread_id, "turnId": self.turn_id})

  def execute_command(self, command: list[str], timeout_ms: int = 10_000) -> dict[str, Any]:
    if not command or any("\x00" in part for part in command):
      raise AppServerError("command は空でなく、NUL 文字を含められません")
    return self.request(
      "command/exec",
      {
        "command": command,
        "cwd": str(self.workspace.root),
        "sandboxPolicy": {"type": "workspaceWrite"},
        "timeoutMs": timeout_ms,
      },
    )
