"""Acoes, lembretes, alarme, MCP e permissoes"""

from __future__ import annotations

import base64
import ctypes
import io
import json
import os
import re
import shutil
import sys
import threading
import time
from pathlib import Path

import jarvis_voz as jv
import painel_busca
import painel_clip
import painel_pc as pc
import painel_prateleira
import painel_tarefas

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


class AcoesApi:
    """Acoes, lembretes, alarme, MCP e permissoes"""

    def actions_info(self) -> dict:
        import acoes

        a = self._app.assistant
        perm = {**acoes.DEFAULT_PERM, **(a.settings.get("actions_perm") or {})}
        rems = []
        for r in a.actions.reminders():
            import datetime as _dt

            rems.append({"id": r["id"], "text": r["text"], "when": a.actions._when(_dt.datetime.fromtimestamp(r["due"]))})
        return {
            "enabled": a.settings.get("actions_enabled", True),
            "perm": [{"id": k, "label": acoes.CATEGORY_LABEL[k], "tier": perm.get(k, "perguntar")} for k in acoes.CATEGORY_LABEL],
            "reminders": rems,
            "notes_dir": str(a.actions.notes_dir()),
            "project_roots": "\n".join(a.settings.get("project_roots") or []),
            "project_open": a.settings.get("project_open", "explorer"),
            "delegate_edits": bool(a.settings.get("delegate_edits", False)),
            "projects": len(a.actions.projects()),
        }

    def actions_log(self, n: int = 40) -> list[dict]:
        """As ultimas acoes executadas (acoes.jsonl), a mais recente primeiro."""
        path = self._app.assistant.actions.db_path.parent / "acoes.jsonl"
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-int(n):]
        except OSError:
            return []
        out = []
        for ln in reversed(lines):
            try:
                out.append(json.loads(ln))
            except ValueError:
                continue
        return out

    def set_action_perm(self, cat: str, tier: str) -> None:
        if tier in ("auto", "perguntar", "bloquear"):
            p = dict(self._app.assistant.settings.get("actions_perm") or {})
            p[cat] = tier
            self._app.assistant.update_setting("actions_perm", p)

    def set_notes_dir(self, path: str) -> str:
        p = Path(path.strip().strip('"')) if path.strip() else None
        if p and not p.exists():
            return "Essa pasta não existe."
        self._app.assistant.update_setting("notes_dir", str(p) if p else "")
        return "Salvo."

    def set_project_roots(self, text: str) -> int:
        roots = [r.strip().strip('"') for r in (text or "").splitlines() if r.strip()]
        roots = [r for r in roots if Path(r).exists()]
        self._app.assistant.update_setting("project_roots", roots)
        return len(self._app.assistant.actions.projects())

    def cancel_reminder(self, rid: int) -> None:
        self._app.assistant.actions.cancel(int(rid))

    def stop_alarm(self) -> None:
        self._app.assistant.stop_alarm()

    def snooze_alarm(self, minutes: int = 5) -> None:
        self._app.assistant.snooze_alarm(int(minutes))

    def approve_action(self, eid: int, ok: bool) -> str:
        a = self._app.assistant
        if a._awaiting == int(eid):
            a._awaiting = None
        if ok and a._paused and a._paused.get("eid") == int(eid):
            # fazia parte de um pedido maior: continua em segundo plano e fala o resultado no fim
            threading.Thread(target=lambda: a.say_async(a.resolve_pending(int(eid), True)), daemon=True).start()
            return "Aprovado. Continuando o pedido."
        msg = a.resolve_pending(int(eid), bool(ok))
        if ok:
            a.say_async(msg)
        return msg

    def mcp_info(self) -> list[dict]:
        hub = self._app.assistant.mcp
        on = set(hub.enabled())
        return [{"name": n, "origem": s.get("origem", ""), "command": s.get("command", ""), "on": n in on,
                 "running": bool(hub.servers.get(n) and hub.servers[n].proc and hub.servers[n].proc.poll() is None),
                 "tools": len(hub.servers[n].tools) if n in hub.servers else None}
                for n, s in hub.known().items()]

    def set_mcp(self, name: str, on: bool) -> None:
        a = self._app.assistant
        m = dict(a.settings.get("mcp_enabled") or {})
        m[name] = bool(on)
        a.update_setting("mcp_enabled", m)
        if not on and name in a.mcp.servers:
            a.mcp.servers.pop(name).stop()

    def open_notes(self) -> None:
        import os as _os

        _os.startfile(str(self._app.assistant.actions.notes_dir()))
