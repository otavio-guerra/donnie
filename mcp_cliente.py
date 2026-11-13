"""Cliente MCP (Model Context Protocol) minimo, via stdio: o Donnie usa ferramentas de outros apps.

Servidores vem de dois lugares:
  - os que voce ja usa no Claude Code (~/.claude.json, "mcpServers"), importados automaticamente;
  - os que voce adicionar nos ajustes do Donnie ("mcp_servers").
Cada servidor so e ligado quando uma ferramenta dele e necessaria e fica rodando enquanto o Donnie
estiver aberto. As ferramentas viram funcoes para o modelo com o nome mcp_<servidor>_<ferramenta>.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import threading
import time
from pathlib import Path

log = logging.getLogger("jarvis_voz.mcp")
PROTOCOL = "2025-06-18"


def _safe(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_]", "_", name)


def discover(settings: dict) -> dict[str, dict]:
    """Servidores conhecidos: Claude Code (usuario) + os do Donnie. So stdio."""
    servers: dict[str, dict] = {}
    cfg = Path(os.path.expanduser("~")) / ".claude.json"
    if cfg.exists():
        try:
            data = json.loads(cfg.read_text(encoding="utf-8"))
            for name, s in (data.get("mcpServers") or {}).items():
                if s.get("command") and s.get("type", "stdio") == "stdio":
                    servers[name] = {"command": s["command"], "args": s.get("args") or [], "env": s.get("env") or {},
                                     "origem": "Claude Code"}
        except Exception:
            log.exception("lendo ~/.claude.json")
    for name, s in (settings.get("mcp_servers") or {}).items():
        if s.get("command"):
            servers[name] = {**s, "origem": "Donnie"}
    return servers


class Server:
    def __init__(self, name: str, spec: dict) -> None:
        self.name = name
        self.spec = spec
        self.proc: subprocess.Popen | None = None
        self.tools: list[dict] = []
        self._id = 0
        self._pending: dict[int, dict] = {}
        self._cv = threading.Condition()
        self._lock = threading.Lock()

    # ------------------------------------------------ transporte
    def start(self) -> None:
        if self.proc and self.proc.poll() is None:
            return
        cmd = self.spec["command"]
        if cmd.lower() in ("npx", "npm", "node") and os.name == "nt":
            cmd = cmd + ".cmd"  # npx no Windows e um .cmd
        env = {**os.environ, **{k: str(v) for k, v in (self.spec.get("env") or {}).items()}}
        self.proc = subprocess.Popen([cmd, *self.spec.get("args", [])], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, env=env, creationflags=0x08000000, bufsize=0)
        threading.Thread(target=self._reader, name=f"mcp-{self.name}", daemon=True).start()
        self.request("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                    "clientInfo": {"name": "jarvis-hud", "version": "1.0"}}, timeout=30)
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.tools = self.request("tools/list", {}, timeout=30).get("tools", [])
        log.info("mcp %s: %d ferramentas", self.name, len(self.tools))

    def _send(self, msg: dict) -> None:
        data = (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8")
        with self._lock:
            self.proc.stdin.write(data)
            self.proc.stdin.flush()

    def _reader(self) -> None:
        for raw in iter(self.proc.stdout.readline, b""):
            try:
                msg = json.loads(raw.decode("utf-8", "ignore"))
            except Exception:
                continue
            if "id" in msg and ("result" in msg or "error" in msg):
                with self._cv:
                    self._pending[msg["id"]] = msg
                    self._cv.notify_all()

    def request(self, method: str, params: dict, timeout: float = 120) -> dict:
        self._id += 1
        rid = self._id
        self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        end = time.time() + timeout
        with self._cv:
            while rid not in self._pending:
                left = end - time.time()
                if left <= 0 or (self.proc and self.proc.poll() is not None):
                    raise TimeoutError(f"{self.name} nao respondeu a {method}")
                self._cv.wait(min(left, 0.5))
            msg = self._pending.pop(rid)
        if "error" in msg:
            raise RuntimeError(msg["error"].get("message", "erro"))
        return msg.get("result") or {}

    def call(self, tool: str, args: dict) -> str:
        res = self.request("tools/call", {"name": tool, "arguments": args or {}}, timeout=180)
        parts = []
        for c in res.get("content") or []:
            if c.get("type") == "text":
                parts.append(c.get("text", ""))
            else:
                parts.append(f"[{c.get('type')}]")
        text = "\n".join(parts).strip() or "ok"
        if res.get("isError"):
            text = "ERRO: " + text
        return text[:3000]

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()


class MCPHub:
    def __init__(self, settings: dict) -> None:
        self.settings = settings
        self.servers: dict[str, Server] = {}
        self.approved: set[str] = set()  # servidores liberados nesta sessao

    def known(self) -> dict[str, dict]:
        return discover(self.settings)

    def enabled(self) -> list[str]:
        on = self.settings.get("mcp_enabled") or {}
        return [n for n in self.known() if on.get(n, True)]  # ligado por padrao: so entra quando citado

    def server(self, name: str) -> Server:
        if name not in self.servers:
            self.servers[name] = Server(name, self.known()[name])
        s = self.servers[name]
        s.start()
        return s

    def relevant(self, text: str) -> list[str]:
        """Servidores citados no pedido (pelo nome ou por apelidos), entre os ligados."""
        low = (text or "").lower()
        aliases = self.settings.get("mcp_aliases") or {}
        out = []
        for n in self.enabled():
            words = [n.lower()] + [a.lower() for a in aliases.get(n, [])]
            if any(w and w in low for w in words) or (self.settings.get("mcp_always") or {}).get(n):
                out.append(n)
        return out

    def tools_for(self, names: list[str]) -> list[dict]:
        out = []
        for n in names:
            try:
                srv = self.server(n)
            except Exception as e:
                log.warning("mcp %s nao iniciou: %s", n, e)
                continue
            for t in srv.tools[:40]:
                schema = t.get("inputSchema") or {"type": "object", "properties": {}}
                out.append({"type": "function", "function": {
                    "name": f"mcp_{_safe(n)}_{_safe(t['name'])}",
                    "description": f"[{n}] " + (t.get("description") or t["name"])[:280],
                    "parameters": schema}})
        return out

    def resolve(self, fn_name: str) -> tuple[str, str] | None:
        if not fn_name.startswith("mcp_"):
            return None
        for n, srv in self.servers.items():
            prefix = f"mcp_{_safe(n)}_"
            if fn_name.startswith(prefix):
                rest = fn_name[len(prefix):]
                for t in srv.tools:
                    if _safe(t["name"]) == rest:
                        return n, t["name"]
        return None

    def stop_all(self) -> None:
        for s in self.servers.values():
            s.stop()
