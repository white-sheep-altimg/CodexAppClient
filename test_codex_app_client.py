from __future__ import annotations

import json
import socket
import struct
import threading
import unittest
from pathlib import Path

from codex_app_client import AppServerError, CodexAppServerClient, SafeWorkspace


class MockServer:
  def __init__(self) -> None:
    self.client_socket, self.server_socket = socket.socketpair()
    self.thread = threading.Thread(target=self.run, daemon=True)
    self.messages: list[dict] = []

  def __enter__(self) -> "MockServer":
    self.thread.start()
    return self

  def __exit__(self, *_: object) -> None:
    self.client_socket.close()
    self.thread.join(timeout=1)
    self.server_socket.close()

  def run(self) -> None:
    connection = self.server_socket
    with connection:
      request = bytearray()
      while b"\r\n\r\n" not in request:
        request.extend(connection.recv(1))
      connection.sendall(b"HTTP/1.1 101 Switching Protocols\r\n\r\n")
      while True:
        payload = self.receive_frame(connection)
        if payload is None:
          break
        message = json.loads(payload.decode())
        self.messages.append(message)
        method = message.get("method")
        if method == "initialize":
          self.send(connection, {"id": message["id"], "result": {"platformOs": "test"}})
        elif method == "thread/start":
          self.send(connection, {"id": message["id"], "result": {"thread": {"id": "thr_test"}}})
        elif method == "turn/start":
          self.send(connection, {"id": message["id"], "result": {"turn": {"id": "turn_test"}}})
          self.send(connection, {"method": "item/agentMessage/delta", "params": {"delta": "完了"}})
          self.send(connection, {"method": "turn/completed", "params": {"status": "completed"}})
        elif method == "command/exec":
          self.send(connection, {"id": message["id"], "result": {"exitCode": 0, "stdout": "ok", "stderr": ""}})
        elif method == "turn/interrupt":
          self.send(connection, {"id": message["id"], "result": {}})

  @staticmethod
  def send(connection: socket.socket, message: dict) -> None:
    payload = json.dumps(message).encode()
    if len(payload) < 126:
      connection.sendall(bytes((0x81, len(payload))) + payload)
    else:
      connection.sendall(bytes((0x81, 126)) + struct.pack(">H", len(payload)) + payload)

  @staticmethod
  def receive_frame(connection: socket.socket) -> bytes | None:
    try:
      header = connection.recv(2)
    except OSError:
      return None
    if not header:
      return None
    first, second = header
    length = second & 0x7F
    if length == 126:
      length = struct.unpack(">H", connection.recv(2))[0]
    mask = connection.recv(4) if second & 0x80 else b""
    payload = bytearray()
    while len(payload) < length:
      payload.extend(connection.recv(length - len(payload)))
    if mask:
      return bytes(value ^ mask[index % 4] for index, value in enumerate(payload))
    return bytes(payload)


class ClientTests(unittest.TestCase):
  def test_workspace_rejects_escape(self) -> None:
    root = Path(self.id().replace(".", "_"))
    root.mkdir(exist_ok=True)
    try:
      workspace = SafeWorkspace(root / "work")
      with self.assertRaises(AppServerError):
        workspace.resolve("../secret.txt")
    finally:
      for path in sorted(root.rglob("*"), reverse=True):
        if path.is_dir():
          path.rmdir()
        else:
          path.unlink()
      root.rmdir()


  def test_client_lifecycle_and_command(self) -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as temporary:
      tmp_path = Path(temporary)
      events: list[dict] = []
      with MockServer() as server:
        with CodexAppServerClient(
            "unused", tmp_path / "work", events.append,
            socket_factory=lambda: server.client_socket,
        ) as client:
          self.assertEqual(client.start_thread(), "thr_test")
          self.assertEqual(client.send_prompt("テスト"), "turn_test")
          self.assertEqual(client.execute_command(["printf", "ok"])["stdout"], "ok")
          client.cancel()

      methods = [message.get("method") for message in server.messages]
      self.assertEqual(methods[:5], ["initialize", "initialized", "thread/start", "turn/start", "command/exec"])
      self.assertIn("turn/interrupt", methods)
      turn_start = server.messages[3]
      self.assertEqual(turn_start["params"]["sandboxPolicy"], {"type": "workspaceWrite"})
      self.assertEqual(str((tmp_path / "work").resolve()), turn_start["params"]["cwd"])
      self.assertTrue(any(event.get("method") == "turn/completed" for event in events))


  def test_command_rejects_empty_command(self) -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as temporary:
      client = CodexAppServerClient("unused", Path(temporary) / "work")
      with self.assertRaises(AppServerError):
        client.execute_command([])

  def test_workspace_read_write(self) -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as temporary:
      workspace = SafeWorkspace(Path(temporary) / "work")
      workspace.write_text("nested/result.txt", "日本語")
      self.assertEqual(workspace.read_text("nested/result.txt"), "日本語")


if __name__ == "__main__":
  unittest.main()
