"""Registro de eventos do Donnie: o que ele ouviu, respondeu, executou, analisou e errou.

Alimenta o Feed do painel (Atividade + Pendencias) e, nas proximas fases, o
"Bom dia, o que aconteceu?". Fica numa tabela propria dentro do memory.db do
OpenJarvis (o mesmo banco do aprendizado), sem criar outro arquivo.

Tipos (kind):
  conversa     voce falou com ele e ele respondeu
  acao         algo que ele executou (fase 4)
  aprendizado  analise do jeito de falar concluida
  sistema      ligou, trocou microfone/modelo, pausou o mic...
  erro         algo falhou (com o motivo)
  modo         entrou/saiu de um modo (fase 2)

Pendencia = item que espera o usuario (revisar, aprovar, responder). Some quando resolvido.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable

KINDS = {
    "conversa": "Conversa",
    "acao": "Ação",
    "aprendizado": "Aprendizado",
    "sistema": "Sistema",
    "erro": "Erro",
    "modo": "Modo",
    "reuniao": "Reunião",
    "aula": "Aula",
    "tarefa": "Tarefa",
    "briefing": "Resumo",
    "mente": "Mente",
}
MAX_EVENTS = 5000  # o resto e podado (os mais antigos saem primeiro)


class EventLog:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._lock = threading.Lock()
        self._listeners: list[Callable[[dict], None]] = []
        with self._db() as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS jarvis_events (
                id INTEGER PRIMARY KEY,
                ts REAL NOT NULL,
                kind TEXT NOT NULL,
                title TEXT NOT NULL,
                detail TEXT DEFAULT '',
                source TEXT DEFAULT 'jarvis',
                pending INTEGER DEFAULT 0,
                resolved_at REAL,
                meta TEXT DEFAULT '{}');
            CREATE INDEX IF NOT EXISTS jarvis_events_ts ON jarvis_events(ts);
            CREATE INDEX IF NOT EXISTS jarvis_events_pending ON jarvis_events(pending, resolved_at);
            """)

    @contextmanager
    def _db(self):
        c = sqlite3.connect(self.db_path, timeout=10)
        c.row_factory = sqlite3.Row
        try:
            yield c
            c.commit()
        finally:
            c.close()

    def on_new(self, fn: Callable[[dict], None]) -> None:
        self._listeners.append(fn)

    def add(self, kind: str, title: str, detail: str = "", source: str = "jarvis",
            pending: bool = False, meta: dict | None = None) -> int:
        title = (title or "").strip()[:300] or KINDS.get(kind, kind)
        with self._lock, self._db() as c:
            cur = c.execute(
                "INSERT INTO jarvis_events(ts, kind, title, detail, source, pending, meta) VALUES (?,?,?,?,?,?,?)",
                (time.time(), kind, title, (detail or "")[:4000], source, int(pending),
                 json.dumps(meta or {}, ensure_ascii=False)))
            eid = cur.lastrowid
            c.execute("DELETE FROM jarvis_events WHERE id IN (SELECT id FROM jarvis_events "
                      "ORDER BY ts DESC LIMIT -1 OFFSET ?) AND (pending=0 OR resolved_at IS NOT NULL)",
                      (MAX_EVENTS,))
        ev = self.get(eid)
        for fn in self._listeners:
            try:
                fn(ev)
            except Exception:
                pass
        return eid

    def get(self, eid: int) -> dict:
        with self._lock, self._db() as c:
            r = c.execute("SELECT * FROM jarvis_events WHERE id=?", (eid,)).fetchone()
        return self._row(r) if r else {}

    @staticmethod
    def _row(r) -> dict:
        d = dict(r)
        d["meta"] = json.loads(d.get("meta") or "{}")
        d["kind_label"] = KINDS.get(d["kind"], d["kind"])
        return d

    def list(self, limit: int = 80, kind: str = "", before: float | None = None) -> list[dict]:
        q = "SELECT * FROM jarvis_events WHERE 1=1"
        args: list = []
        if kind:
            q += " AND kind=?"
            args.append(kind)
        if before:
            q += " AND ts < ?"
            args.append(before)
        q += " ORDER BY ts DESC LIMIT ?"
        args.append(int(limit))
        with self._lock, self._db() as c:
            return [self._row(r) for r in c.execute(q, args).fetchall()]

    def pending(self) -> list[dict]:
        with self._lock, self._db() as c:
            rows = c.execute("SELECT * FROM jarvis_events WHERE pending=1 AND resolved_at IS NULL "
                             "ORDER BY ts DESC").fetchall()
        return [self._row(r) for r in rows]

    def resolve(self, eid: int) -> None:
        with self._lock, self._db() as c:
            c.execute("UPDATE jarvis_events SET resolved_at=? WHERE id=?", (time.time(), eid))

    def resolve_kind(self, kind: str, source: str | None = None) -> None:
        with self._lock, self._db() as c:
            if source:
                c.execute("UPDATE jarvis_events SET resolved_at=? WHERE pending=1 AND resolved_at IS NULL "
                          "AND kind=? AND source=?", (time.time(), kind, source))
            else:
                c.execute("UPDATE jarvis_events SET resolved_at=? WHERE pending=1 AND resolved_at IS NULL "
                          "AND kind=?", (time.time(), kind))

    def since(self, ts: float) -> list[dict]:
        """Usado pelo "Bom dia" (fase 3): tudo desde um horario."""
        with self._lock, self._db() as c:
            return [self._row(r) for r in c.execute(
                "SELECT * FROM jarvis_events WHERE ts >= ? ORDER BY ts", (ts,)).fetchall()]

    def clear(self) -> None:
        with self._lock, self._db() as c:
            c.execute("DELETE FROM jarvis_events")
