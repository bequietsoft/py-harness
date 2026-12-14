"""Синхронный MCP-клиент: поднимает mcp_server.py подпроцессом, ходит JSON-RPC по stdio."""
import json
import os
import subprocess
import sys


class McpBridge:
    def __init__(self, script: str, root: str, out: str | None = None):
        script = os.path.abspath(script)
        root = os.path.abspath(root)              # <-- фикс
        if out:
            out = os.path.abspath(out)            # для write_note та же история
        cmd = [sys.executable, script, "--root", root]
        if out:
            cmd += ["--out", out]
        self.p = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            text=True, encoding="utf-8", bufsize=1,
            cwd=os.path.dirname(script))
        self._id = 0
        self.tools: dict[str, dict] = {}
        self._handshake()

    def _rpc(self, method: str, params: dict | None = None) -> dict:
        self._id += 1
        req = {"jsonrpc": "2.0", "id": self._id, "method": method}
        if params is not None:
            req["params"] = params
        self.p.stdin.write(json.dumps(req, ensure_ascii=False) + "\n")
        self.p.stdin.flush()
        while True:
            line = self.p.stdout.readline()
            if not line:
                raise RuntimeError("MCP server died")
            msg = json.loads(line)
            if msg.get("id") == self._id:
                if "error" in msg:
                    raise RuntimeError(f"MCP error: {msg['error']}")
                return msg.get("result", {})

    def _handshake(self) -> None:
        self._rpc("initialize", {
            "protocolVersion": "2024-11-05", "capabilities": {},
            "clientInfo": {"name": "py-harness", "version": "0.1"}})
        self.p.stdin.write(
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        self.p.stdin.flush()
        for t in self._rpc("tools/list").get("tools", []):
            self.tools[t["name"]] = t

    def call(self, name: str, args: dict) -> str:
        res = self._rpc("tools/call", {"name": name, "arguments": args})
        text = "\n".join(c.get("text", "") for c in res.get("content", []))
        return text or "(empty result)"

    def close(self) -> None:
        if self.p.poll() is None:
            self.p.terminate()
            try:
                self.p.wait(timeout=3) # Грейсфул-шатдаун
            except subprocess.TimeoutExpired:
                self.p.kill()
