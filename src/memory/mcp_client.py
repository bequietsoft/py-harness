""" Синхронный MCP-клиент: поднимает mcp_server.py подпроцессом, ходит JSON-RPC по stdio. """
import json
import os
import subprocess
import sys
import collections
import threading

from cfg import cfg
from tools.base import register_tool


class McpBridge:
    def __init__(self, script: str, root: str, out: str | None = None):
        script = os.path.abspath(script)
        root = os.path.abspath(root)
        if out:
            out = os.path.abspath(out)
        cmd = [sys.executable, script, "--root", root]
        if out:
            cmd += ["--out", out]

        env = os.environ.copy()
        env["FASTMCP_SHOW_SERVER_BANNER"] = "false"
        env["FASTMCP_LOG_LEVEL"] = "ERROR"

        self.p = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,                      # было: stderr наследовался
            text=True, encoding="utf-8", bufsize=1,
            cwd=os.path.dirname(script),
            env=env)                                     # тихий FastMCP
        self._errbuf: collections.deque[str] = collections.deque(maxlen=30)
        threading.Thread(target=self._drain_stderr, daemon=True).start()

        self._id = 0
        self.tools: dict[str, dict] = {}
        self._handshake()

    # главный поток:  Popen → start(поток) → _handshake → _rpc-запросы ...
    # поток-дренчер:                     └─→ for line in self.p.stderr: буфер ←── ждет строк
    def _drain_stderr(self) -> None:
        """Собирает stderr сервера в кольцевой буфер: показываем только при падении."""
        try:
            for line in self.p.stderr:
                self._errbuf.append(line.rstrip())
        except (ValueError, OSError):
            pass                     # stderr закрылся при terminate — штатно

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
                # graceful shutdown
                self.p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.p.kill()
        # показ буфера, если сервер умер нештатно
        if self.p.returncode not in (None, 0) and self._errbuf:
            import ui
            ui.err("mcp server stderr:")
            for ln in self._errbuf:
                ui.err(ln)


def _script_path() -> str:
    """cfg.memory_script задаётся от src/ ('memory/mcp_server.py' → src/memory/...),
    как было в ph.py: dirname(ph.py) + script."""
    script = cfg.memory_script
    if not os.path.isabs(script):
        src_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        # __file__ = .../src/memory/mcp_client.py → dirname → src/memory → dirname → src/
        script = os.path.join(src_dir, script)
    return script


def _make_runner(bridge, name: str):
    """Раннер MCP-тула: kwargs от петли собираются в словарь для bridge.call."""
    return lambda **args: bridge.call(name, args)


def connect() -> None:
    """Поднимает bridge и регистрирует тула в реестре. Единственная дверь
    плагина — ph.py зовёт только её."""
    from cfg import cfg          # локальный импорт: cfg доступен после инициализации
    if not cfg.memory_tools:
        return
    script = _script_path()
    bridge = McpBridge(script, cfg.memory_vault, cfg.memory_out)
    for name, spec in bridge.tools.items():
        register_tool(
            name,
            spec.get("description", ""),
            spec.get("inputSchema", {"type": "object", "properties": {}}),
            _make_runner(bridge, name),
            vault=True,
        )