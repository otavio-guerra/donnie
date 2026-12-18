"""Memoria, mente, vault e propostas"""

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


class MemoriaApi:
    """Memoria, mente, vault e propostas"""

    def insights(self) -> list[dict]:
        return self._app.assistant.learner.insights()

    def categories(self) -> dict:
        from voz_aprendizado import CATEGORIES

        return CATEGORIES

    def update_insight(self, iid: int, text: str, category: str | None = None) -> bool:
        return self._app.assistant.learner.update_insight(int(iid), text, category)

    def add_insight(self, category: str, text: str) -> bool:
        return self._app.assistant.learner.add_insight(category, text)

    def delete_insight(self, iid: int) -> bool:
        return self._app.assistant.learner.delete_insight(int(iid))

    def clear_learning(self) -> None:
        self._app.assistant.learner.clear_all()
        self._app.assistant.events.resolve_kind("aprendizado", "revisao")
        self._app.assistant.events.add("sistema", "Aprendizado apagado", "Tudo o que eu tinha aprendido foi removido.")

    def reviewed_memory(self) -> None:
        """Abriu a Memoria: a pendencia de revisao some."""
        self._app.assistant.events.resolve_kind("aprendizado", "revisao")

    def consolidate_now(self) -> None:
        self._app.assistant.learner.consolidate_now()

    def vocab(self) -> list[str]:
        return list(self._app.assistant.settings.get("vocab") or [])

    def set_vocab(self, words: list[str]) -> None:
        clean: list[str] = []
        for w in words or []:
            w = str(w).strip()
            if w and w.lower() not in {c.lower() for c in clean}:
                clean.append(w[:40])
        self._app.assistant.update_setting("vocab", clean[:200])

    def clear_working_memory(self) -> None:
        self._app.assistant.brain.clear()

    def vault_graph(self) -> dict:
        import cofre

        return cofre.graph(self._app.assistant.settings.get("vault", ""))

    def vault_note(self, rel: str) -> dict:
        import cofre

        return cofre.note(str(rel), self._app.assistant.settings.get("vault", ""))

    def vault_search(self, query: str) -> list:
        import cofre

        return cofre.search(str(query)[:80], self._app.assistant.settings.get("vault", ""))

    def vault_open(self, rel: str) -> bool:
        import cofre

        return cofre.open_in_obsidian(str(rel), self._app.assistant.settings.get("vault", ""))

    def vault_set(self, path: str) -> bool:
        if Path(str(path)).is_dir():
            self._app.assistant.update_setting("vault", str(path))
            return True
        return False

    def working_memory(self) -> dict:
        b = self._app.assistant.brain
        return {"turns": len(b.turns), "task": bool(b.task)}

    def mind_info(self) -> dict:
        a = self._app.assistant
        m = a.mind
        pick = lambda kind, n, status=None: [
            {"id": i["id"], "ts": i["ts"], "text": i["text"], "status": i["status"], "source": i["source"],
             "meta": i["meta"]} for i in m.items(kind, limit=n, status=status)]
        return {
            "enabled": a.settings.get("mind_enabled", True), "initiative": a.settings.get("mind_initiative", True),
            "busy": m.busy, "last_reflection": float(m.state("ultima_reflexao", "0") or 0),
            "last_research": float(m.state("ultima_pesquisa", "0") or 0), "counts": m.counts(),
            "who": m.who_am_i(), "who_versions": len(m.items("eu", limit=100)),
            "reflections": pick("reflexao", 30), "changes": pick("mudanca", 20),
            "questions": pick("pergunta", 40, ""), "answered": pick("pergunta", 20, "respondida"),
            "discoveries": pick("descoberta", 30), "facts": pick("fato", 200), "proposals": pick("proposta", 30),
        }

    def mind_docs(self) -> dict:
        m = self._app.assistant.mind
        return {"constitution": m.constitution(), "foundations": m.foundations()}

    def mind_think_now(self) -> str:
        a = self._app.assistant
        if a.mode != "normal":
            return "Agora não: ele não pensa sozinho em modo " + a.mode + "."
        a.mind.think_now()
        return "Ele vai refletir e pesquisar agora (leva uns 30 segundos)."

    def mind_delete(self, iid: int) -> None:
        item = self._app.assistant.mind.get(int(iid))
        if item and item["kind"] in ("fato", "pergunta", "descoberta", "reflexao", "conversa", "mudanca"):
            self._app.assistant.mind.delete(int(iid))

    def mind_add_question(self, text: str) -> None:
        text = (text or "").strip()
        if text:
            self._app.assistant.mind.add("pergunta", text[:300], source="usuario")

    def proposal(self, iid: int, action: str) -> str:
        ev = self._app.assistant.evolution
        try:
            return {"aprovar": ev.approve, "recusar": ev.reject, "aplicar": ev.apply, "desfazer": ev.undo,
                    "descartar": ev.reject}[action](int(iid))
        except KeyError:
            return "Ação desconhecida."
        except Exception as e:
            return f"Não deu certo: {e}"

    def proposal_diff(self, iid: int) -> str:
        return self._app.assistant.evolution.diff(int(iid))

    def agent_changes(self) -> list[dict]:
        return self._app.assistant.reviews.list()

    def agent_change(self, cid: int, action: str) -> str:
        rv = self._app.assistant.reviews
        try:
            return {"aplicar": rv.apply, "descartar": rv.discard, "desfazer": rv.undo}[action](int(cid))
        except KeyError:
            return "Ação desconhecida."
        except Exception as e:
            return f"Não deu certo: {e}"

    def agent_change_diff(self, cid: int) -> str:
        return self._app.assistant.reviews.diff(int(cid))
