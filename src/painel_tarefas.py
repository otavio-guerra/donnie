"""Tarefas e bloco de notas do painel. Tudo em dados/tarefas.json (gitignored), sem nuvem.

Tarefa em linguagem normal: "pagar aluguel sexta as 18h" -> texto "pagar aluguel", prazo sexta 18:00.
Entende: hoje, amanha, dia da semana, dd/mm, "dia N", e hora (15h, 15:30, 15h30).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import threading
import unicodedata
from pathlib import Path

ARQ = Path(__file__).resolve().parent.parent / "dados" / "tarefas.json"
SEMANA = ["segunda", "terca", "quarta", "quinta", "sexta", "sabado", "domingo"]
HORA_RE = re.compile(r"\b(?:as\s+|às\s+)?(\d{1,2})\s*(?:h|:)\s*(\d{2})?\s*(?:min)?\b|\b(?:as|às)\s+(\d{1,2})\b")
DATA_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})\b")
DIA_RE = re.compile(r"\bdia\s+(\d{1,2})\b")


def _fold(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s.lower()) if unicodedata.category(c) != "Mn")


def entender(texto: str, hoje: dt.date | None = None) -> dict:
    """-> {"texto", "dia": 'AAAA-MM-DD'|None, "hora": 'HH:MM'|None}. Nao inventa prazo: sem data clara, dia=None."""
    hoje = hoje or dt.date.today()
    t = _fold(texto)
    cortes: list[tuple[int, int]] = []
    dia = hora = None

    m = HORA_RE.search(t)
    if m:
        h, mi = int(m.group(1) or m.group(3)), int(m.group(2) or 0)
        if h < 24 and mi < 60:
            hora, cortes = f"{h:02d}:{mi:02d}", cortes + [m.span()]
    for rx, fn in ((DATA_RE, lambda g: (int(g[1]), int(g[0]))), (DIA_RE, lambda g: (None, int(g[0])))):
        m = rx.search(t)
        if m and dia is None:
            mes, d = fn(m.groups())
            try:
                if mes is None:  # "dia 15": proximo dia 15
                    ano, mes = hoje.year, hoje.month
                    cand = dt.date(ano, mes, d) if d <= 28 or d <= _ult(ano, mes) else None
                    if cand is None or cand < hoje:
                        ano, mes = (ano + (mes == 12), mes % 12 + 1)
                        cand = dt.date(ano, mes, d)
                else:
                    cand = dt.date(hoje.year, mes, d)
                    if cand < hoje:
                        cand = dt.date(hoje.year + 1, mes, d)
                dia, cortes = cand, cortes + [m.span()]
            except ValueError:
                pass
    if dia is None:
        for palavra, dias in (("hoje", 0), ("amanha", 1), ("depois de amanha", 2)):
            m = re.search(rf"\b{palavra}\b", t)
            if m:
                dia, cortes = hoje + dt.timedelta(days=dias), cortes + [m.span()]
                break
    if dia is None:
        for i, nome in enumerate(SEMANA):
            m = re.search(rf"\b{nome}(?:-feira)?\b", t)
            if m:
                dia, cortes = hoje + dt.timedelta(days=(i - hoje.weekday()) % 7 or 7), cortes + [m.span()]
                break
    if dia is None and hora:  # so hora: hoje, ou amanha se ja passou
        agora = dt.datetime.now()
        dia = hoje if hoje != agora.date() or hora > agora.strftime("%H:%M") else hoje + dt.timedelta(days=1)

    # _fold preserva o comprimento (so tira acentos combinantes de caracteres ja decompostos 1:1 na maioria dos casos)
    out = texto if len(t) == len(texto) else None
    if out is None:
        return {"texto": texto.strip(), "dia": dia.isoformat() if dia else None, "hora": hora}
    keep = [c for i, c in enumerate(out) if not any(a <= i < b for a, b in cortes)]
    limpo = re.sub(r"\s+", " ", "".join(keep)).strip(" ,.;:-")
    limpo = re.sub(r"\s+(para|pra|em|no|na|as|às|dia|de)$", "", limpo, flags=re.I)
    return {"texto": limpo or texto.strip(), "dia": dia.isoformat() if dia else None, "hora": hora}


def _ult(ano: int, mes: int) -> int:
    return ((dt.date(ano + (mes == 12), mes % 12 + 1, 1)) - dt.timedelta(days=1)).day


_unica: "Tarefas | None" = None


def compartilhada() -> "Tarefas":
    """Uma unica instancia por processo (painel e comandos de voz): duas gravariam uma por cima da outra."""
    global _unica
    if _unica is None:
        _unica = Tarefas()
    return _unica


class Tarefas:
    def __init__(self, arq: Path = ARQ) -> None:
        self.arq, self._lock = arq, threading.Lock()
        self.d = {"tarefas": [], "nota": "", "n": 0}
        for f in (arq, arq.with_suffix(".bak")):  # arquivo zerado por queda de energia/BSOD: cai para a copia anterior
            try:
                self.d.update(json.loads(f.read_text(encoding="utf-8")))
                break
            except Exception:
                continue

    def _salvar(self) -> None:
        try:
            self.arq.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.arq.with_suffix(".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(json.dumps(self.d, ensure_ascii=False, indent=1))
                f.flush()
                os.fsync(f.fileno())  # forca ir ao disco: sem isso uma queda logo depois deixa o arquivo cheio de zeros
            if self.arq.exists() and self.arq.stat().st_size > 2:
                try:
                    self.arq.replace(self.arq.with_suffix(".bak"))
                except OSError:
                    pass
            tmp.replace(self.arq)
        except Exception:
            pass

    def lista(self) -> list[dict]:
        with self._lock:
            ts = [dict(t) for t in self.d["tarefas"]]
        hoje = dt.date.today().isoformat()
        for t in ts:
            t["atrasada"] = bool(not t["feita"] and t.get("dia") and t["dia"] < hoje)
        ts.sort(key=lambda t: (t["feita"], t.get("dia") or "9999", t.get("hora") or "99", t["id"]))
        return ts

    def add(self, texto: str) -> dict | None:
        texto = (texto or "").strip()[:300]
        if not texto:
            return None
        e = entender(texto)
        with self._lock:
            self.d["n"] += 1
            t = {"id": self.d["n"], "texto": e["texto"], "dia": e["dia"], "hora": e["hora"], "feita": False}
            self.d["tarefas"].append(t)
            self._salvar()
        return t

    def _achar(self, id_: int) -> dict | None:
        return next((t for t in self.d["tarefas"] if t["id"] == int(id_)), None)

    def vencidas(self, agora: dt.datetime | None = None, tolerancia_min: int = 360) -> list[dict]:
        """Tarefas com prazo que chegou e ainda nao foram avisadas (sem hora: 09:00 do dia). Marca como avisadas.
        As que ja venceram ha mais de `tolerancia_min` (PC desligado, Donnie fechado) so sao marcadas, sem avisar."""
        agora = agora or dt.datetime.now()
        out = []
        with self._lock:
            for t in self.d["tarefas"]:
                if t["feita"] or t.get("avisada") or not t.get("dia"):
                    continue
                hh, mm = map(int, (t.get("hora") or "09:00").split(":"))
                prazo = dt.datetime.combine(dt.date.fromisoformat(t["dia"]), dt.time(hh, mm))
                if prazo <= agora:
                    t["avisada"] = True
                    if (agora - prazo).total_seconds() <= tolerancia_min * 60:
                        out.append(dict(t))
            if out or any(t.get("avisada") for t in self.d["tarefas"]):
                self._salvar()
        return out

    def buscar(self, texto: str) -> list[dict]:
        """Tarefas ABERTAS que tem todas as palavras ditas (sem acento nem maiuscula)."""
        ps = [p for p in _fold(texto).split() if p not in ("a", "o", "de", "da", "do", "pra", "para")]
        if not ps:
            return []
        with self._lock:
            return [dict(t) for t in self.d["tarefas"] if not t["feita"] and all(p in _fold(t["texto"]) for p in ps)]

    def alternar(self, id_: int) -> None:
        with self._lock:
            t = self._achar(id_)
            if t:
                t["feita"] = not t["feita"]
                self._salvar()

    def apagar(self, id_: int) -> None:
        with self._lock:
            t = self._achar(id_)
            if t:
                self.d["tarefas"].remove(t)
                self._salvar()

    def limpar_feitas(self) -> None:
        with self._lock:
            self.d["tarefas"] = [t for t in self.d["tarefas"] if not t["feita"]]
            self._salvar()

    def nota(self, texto: str | None = None) -> str:
        if texto is not None:
            with self._lock:
                self.d["nota"] = texto[:20000]
                self._salvar()
        return self.d["nota"]


if __name__ == "__main__":
    import tempfile as _tf
    _t = Tarefas(Path(_tf.mkdtemp()) / "v.json")
    a = _t.add("cedo hoje 08:00"); b = _t.add("antiga 20/12 10:00"); _t.add("sem prazo")
    _t.d["tarefas"][0].update(dia="2026-12-16", hora="10:00"); _t.d["tarefas"][1].update(dia="2026-12-01", hora="10:00")
    v = _t.vencidas(dt.datetime(2026, 12, 16, 10, 5))
    assert [x["id"] for x in v] == [a["id"]] and _t.vencidas(dt.datetime(2026, 12, 16, 10, 6)) == [], v  # antiga: marcada sem avisar; nao repete
    seg = dt.date(2026, 12, 14)  # segunda-feira
    e = entender("pagar aluguel sexta as 18h", seg)
    assert (e["texto"], e["dia"], e["hora"]) == ("pagar aluguel", "2026-12-18", "18:00"), e
    e = entender("Ligar para o dentista amanhã", seg)
    assert (e["texto"], e["dia"], e["hora"]) == ("Ligar para o dentista", "2026-12-15", None), e
    e = entender("reunião 20/12 às 15:30", seg)
    assert (e["dia"], e["hora"], e["texto"]) == ("2026-12-20", "15:30", "reunião"), e
    e = entender("comprar pão", seg)
    assert (e["texto"], e["dia"], e["hora"]) == ("comprar pão", None, None), e
    e = entender("revisar contrato dia 10", seg)
    assert (e["dia"], e["texto"]) == ("2027-01-10", "revisar contrato"), e
    e = entender("pagar conta segunda", seg)
    assert e["dia"] == "2026-12-21", e  # segunda que vem, nao hoje
    import tempfile
    p = Path(tempfile.mkdtemp()) / "t.json"
    t = Tarefas(p)
    a = t.add("teste hoje"); t.add("outra"); t.alternar(a["id"]); t.nota("oi")
    t2 = Tarefas(p)
    assert [x["feita"] for x in t2.lista()] == [False, True] and t2.nota() == "oi"
    t2.limpar_feitas(); assert len(t2.lista()) == 1
    print("ok")
