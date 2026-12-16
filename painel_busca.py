"""Busca rapida do painel: programas do Menu Iniciar e arquivos recentes. So le nomes; nada sai do PC.

Abrir = os.startfile no atalho que o proprio Windows listou (o mesmo que clicar nele no Menu Iniciar / Recentes).
"""
from __future__ import annotations

import os
import threading
import time
import unicodedata
from pathlib import Path

_PASTAS_APPS = [
    Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "Microsoft/Windows/Start Menu/Programs",
    Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs",
]
_RECENTES = Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Recent"
_IGNORA = ("uninstall", "desinstalar", "readme", "leia-me", "license", "help", "ajuda")

_lock = threading.Lock()
_cache: dict = {"t": 0.0, "apps": []}


def _fold(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s.lower()) if unicodedata.category(c) != "Mn")


def _apps() -> list[dict]:
    with _lock:
        if time.time() - _cache["t"] < 300 and _cache["apps"]:
            return _cache["apps"]
    achados: dict[str, dict] = {}
    for raiz in _PASTAS_APPS:
        for p in raiz.rglob("*.lnk") if raiz.is_dir() else []:
            nome = p.stem
            if any(x in nome.lower() for x in _IGNORA):
                continue
            achados.setdefault(_fold(nome), {"nome": nome, "caminho": str(p), "tipo": "app"})
    apps = sorted(achados.values(), key=lambda a: a["nome"].lower())
    with _lock:
        _cache.update(t=time.time(), apps=apps)
    return apps


def _recentes() -> list[dict]:
    try:
        itens = sorted((p for p in _RECENTES.glob("*.lnk")), key=lambda p: p.stat().st_mtime, reverse=True)[:80]
    except OSError:
        return []
    return [{"nome": p.stem, "caminho": str(p), "tipo": "recente"} for p in itens]


def buscar(q: str, limite: int = 8) -> list[dict]:
    """Programas primeiro (comeco do nome vale mais), depois recentes. Sem texto: os recentes."""
    q = _fold((q or "").strip())
    if not q:
        return _recentes()[:limite]
    def pontos(nome: str) -> int | None:
        n = _fold(nome)
        if n.startswith(q):
            return 0
        if any(w.startswith(q) for w in n.split()):
            return 1
        return 2 if q in n else None
    out = []
    for lista in (_apps(), _recentes()):
        achados = [(pontos(i["nome"]), i) for i in lista]
        out += [i for pt, i in sorted((x for x in achados if x[0] is not None), key=lambda x: (x[0], len(x[1]["nome"])))]
    return out[:limite]


def abrir(caminho: str) -> bool:
    """So abre atalhos que a propria busca listou (evita virar 'abrir qualquer coisa')."""
    p = os.path.normcase(os.path.abspath(caminho))
    validos = {os.path.normcase(os.path.abspath(i["caminho"])) for i in _apps() + _recentes()}
    if p not in validos:
        return False
    os.startfile(caminho)  # noqa: S606
    return True


if __name__ == "__main__":
    t0 = time.time(); a = _apps(); dt = time.time() - t0
    assert len(a) > 5, a
    r = buscar(a[0]["nome"][:3])
    assert r and r[0]["tipo"] == "app", r
    assert buscar("zzzqqq") == []
    assert not abrir(r"C:\Windows\System32\cmd.exe")  # fora da lista: recusa
    print("ok", len(a), "apps,", len(_recentes()), "recentes,", round(dt, 2), "s;", [i["nome"] for i in buscar("note")][:3])
