"""Prateleira de arquivos do painel: guarda so o CAMINHO dos arquivos soltos no painel (nada e copiado nem enviado).

- Solta arquivos/pastas no painel -> entram na prateleira (dados/prateleira.json, gitignored).
- Abrir, mostrar na pasta, copiar (poe o arquivo na area de transferencia: Ctrl+V no Explorer, WhatsApp, e-mail...), tirar.
- Se o arquivo sumiu do disco, aparece riscado e da para tirar da lista.
Teste: python painel_prateleira.py
"""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
ARQ = HERE / "dados" / "prateleira.json"
MAX = 40
CF_HDROP = 15

u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
u32.OpenClipboard.argtypes = [ctypes.c_void_p]
u32.SetClipboardData.restype = ctypes.c_void_p
u32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
k32.GlobalAlloc.restype = ctypes.c_void_p
k32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
k32.GlobalLock.restype = ctypes.c_void_p
k32.GlobalLock.argtypes = [ctypes.c_void_p]
k32.GlobalUnlock.argtypes = [ctypes.c_void_p]


def _copiar_arquivo(caminho: str) -> bool:
    """Coloca o arquivo na area de transferencia como 'arquivo copiado' (CF_HDROP), igual ao Ctrl+C no Explorer."""
    dados = ctypes.create_string_buffer(20)  # DROPFILES: pFiles=20, pt=(0,0), fNC=0, fWide=1
    ctypes.memmove(dados, (20).to_bytes(4, "little") + bytes(12) + (1).to_bytes(4, "little"), 20)
    blob = dados.raw + (caminho + "\0\0").encode("utf-16-le")
    for _ in range(8):
        if u32.OpenClipboard(None):
            break
        threading.Event().wait(0.05)
    else:
        return False
    try:
        u32.EmptyClipboard()
        h = k32.GlobalAlloc(0x42, len(blob))  # GMEM_MOVEABLE | GMEM_ZEROINIT
        if not h:
            return False
        p = k32.GlobalLock(h)
        ctypes.memmove(p, blob, len(blob))
        k32.GlobalUnlock(h)
        return bool(u32.SetClipboardData(CF_HDROP, h))
    finally:
        u32.CloseClipboard()


class Prateleira:
    def __init__(self, arq: Path = ARQ) -> None:
        self.arq, self._lock = arq, threading.Lock()
        self.itens: list[str] = []
        for f in (arq, arq.with_suffix(".bak")):  # arquivo zerado por queda de energia: cai para a copia anterior
            try:
                self.itens = [p for p in json.loads(f.read_text(encoding="utf-8")) if isinstance(p, str)][:MAX]
                break
            except Exception:
                continue

    def _salvar(self) -> None:
        self.arq.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.arq.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(json.dumps(self.itens, ensure_ascii=False, indent=1))
            f.flush()
            os.fsync(f.fileno())
        if self.arq.exists() and self.arq.stat().st_size > 2:
            try:
                self.arq.replace(self.arq.with_suffix(".bak"))
            except OSError:
                pass
        tmp.replace(self.arq)

    def add(self, caminhos: list[str]) -> int:
        n = 0
        with self._lock:
            for c in caminhos or []:
                c = os.path.abspath(str(c))
                if not os.path.exists(c) or c in self.itens:
                    continue
                self.itens.insert(0, c)
                n += 1
            del self.itens[MAX:]
            if n:
                self._salvar()
        return n

    def lista(self) -> list[dict]:
        with self._lock:
            return [{"caminho": c, "nome": os.path.basename(c.rstrip("\\/")) or c, "pasta": os.path.isdir(c),
                     "existe": os.path.exists(c)} for c in self.itens]

    def _tem(self, c: str) -> bool:
        return c in self.itens  # so age em caminhos que estao na prateleira

    def tirar(self, c: str) -> None:
        with self._lock:
            if self._tem(c):
                self.itens.remove(c)
                self._salvar()

    def limpar(self) -> None:
        with self._lock:
            self.itens = []
            self._salvar()

    def abrir(self, c: str, pasta: bool = False) -> bool:
        with self._lock:
            if not self._tem(c) or not os.path.exists(c):
                return False
        if pasta:
            subprocess.Popen(["explorer", "/select,", c])  # noqa: S603,S607
        else:
            os.startfile(c)  # noqa: S606
        return True

    def copiar(self, c: str) -> bool:
        with self._lock:
            if not self._tem(c) or not os.path.exists(c):
                return False
        return _copiar_arquivo(c)


if __name__ == "__main__":
    import tempfile

    d = Path(tempfile.mkdtemp())
    f1 = d / "a.txt"; f1.write_text("x")
    p = Prateleira(d / "p.json")
    assert p.add([str(f1), str(f1), str(d / "nao_existe")]) == 1 and len(p.lista()) == 1
    assert Prateleira(d / "p.json").lista()[0]["nome"] == "a.txt"  # persiste
    assert not p.abrir(str(d / "outro.txt")) and not p.copiar(str(d / "outro.txt"))  # fora da prateleira: recusa
    p.tirar(str(f1)); assert p.lista() == []
    p.add([str(f1)]); f1.unlink(); assert p.lista()[0]["existe"] is False
    print("ok")
