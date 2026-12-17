"""Historico da area de transferencia para o painel (so texto).

Privacidade: fica na memoria deste PC; so o que o usuario FIXA vai para dados/copias_fixas.json (gitignored).
Copias que o app de origem marca como sensiveis (gerenciadores de senha usam ExcludeClipboardContentFromMonitorProcessing
e CanIncludeInClipboardHistory=0) nao entram. Texto enorme e imagens tambem nao.
"""
from __future__ import annotations

import ctypes
import json
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
FIXAS = HERE / "dados" / "copias_fixas.json"
MAX_ITENS, MAX_CHARS = 40, 5000
CF_UNICODETEXT = 13

u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
u32.GetClipboardData.restype = ctypes.c_void_p
u32.GetClipboardData.argtypes = [ctypes.c_uint]
u32.SetClipboardData.restype = ctypes.c_void_p
u32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
u32.OpenClipboard.argtypes = [ctypes.c_void_p]
u32.RegisterClipboardFormatW.argtypes = [ctypes.c_wchar_p]
k32.GlobalAlloc.restype = ctypes.c_void_p
k32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
k32.GlobalLock.restype = ctypes.c_void_p
k32.GlobalLock.argtypes = [ctypes.c_void_p]
k32.GlobalUnlock.argtypes = [ctypes.c_void_p]

_EXCL = u32.RegisterClipboardFormatW("ExcludeClipboardContentFromMonitorProcessing")
_NOHIST = u32.RegisterClipboardFormatW("CanIncludeInClipboardHistory")


def _abrir() -> bool:
    for _ in range(8):  # outro programa pode estar segurando a area de transferencia
        if u32.OpenClipboard(None):
            return True
        time.sleep(0.02)
    return False


def ler_texto() -> str | None:
    """Texto da area de transferencia, ou None (sem texto, sensivel, grande demais, ocupada)."""
    if not _abrir():
        return None
    try:
        if u32.IsClipboardFormatAvailable(_EXCL):
            return None
        if u32.IsClipboardFormatAvailable(_NOHIST):
            h = u32.GetClipboardData(_NOHIST)
            p = k32.GlobalLock(h) if h else None
            if p:
                try:
                    if ctypes.c_uint32.from_address(p).value == 0:
                        return None
                finally:
                    k32.GlobalUnlock(h)
        if not u32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return None
        h = u32.GetClipboardData(CF_UNICODETEXT)
        p = k32.GlobalLock(h) if h else None
        if not p:
            return None
        try:
            txt = ctypes.wstring_at(p)
        finally:
            k32.GlobalUnlock(h)
        return txt if txt.strip() and len(txt) <= MAX_CHARS else None
    finally:
        u32.CloseClipboard()


def escrever_texto(txt: str) -> bool:
    data = (txt + "\0").encode("utf-16-le")
    h = k32.GlobalAlloc(0x0002, len(data))  # GMEM_MOVEABLE
    p = k32.GlobalLock(h)
    ctypes.memmove(p, data, len(data))
    k32.GlobalUnlock(h)
    if not _abrir():
        return False
    try:
        u32.EmptyClipboard()
        return bool(u32.SetClipboardData(CF_UNICODETEXT, h))
    finally:
        u32.CloseClipboard()


class Historico:
    def __init__(self, ativo=lambda: True) -> None:
        self.ativo, self._lock, self._n = ativo, threading.Lock(), 0
        self.itens: list[dict] = []
        self._ignorar_seq = -1
        try:
            for t in json.loads(FIXAS.read_text(encoding="utf-8")):
                self._add(t, fixo=True, salvar=False)
        except Exception:
            pass

    def _add(self, txt: str, fixo: bool = False, salvar: bool = True) -> None:
        with self._lock:
            ex = next((i for i in self.itens if i["texto"] == txt), None)
            if ex:
                self.itens.remove(ex)
                ex["t"] = time.time()
                self.itens.insert(0, ex)
            else:
                self._n += 1
                self.itens.insert(0, {"id": self._n, "texto": txt, "fixo": fixo, "t": time.time()})
            livres = [i for i in self.itens if not i["fixo"]]
            for i in livres[MAX_ITENS:]:
                self.itens.remove(i)
        if salvar and fixo:
            self._salvar()

    def _salvar(self) -> None:
        try:
            FIXAS.parent.mkdir(parents=True, exist_ok=True)
            FIXAS.write_text(json.dumps([i["texto"] for i in self.itens if i["fixo"]], ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    def vigiar(self, parar: threading.Event) -> None:
        seq = u32.GetClipboardSequenceNumber()
        while not parar.wait(0.5):
            s = u32.GetClipboardSequenceNumber()
            if s == seq:
                continue
            seq = s
            if s == self._ignorar_seq or not self.ativo():
                continue
            t = ler_texto()
            if t:
                self._add(t)

    def lista(self, q: str = "") -> list[dict]:
        q = (q or "").strip().lower()
        with self._lock:
            its = [i for i in self.itens if not q or q in i["texto"].lower()]
        its.sort(key=lambda i: (not i["fixo"], -i["t"]))
        return [{"id": i["id"], "texto": i["texto"][:300], "fixo": i["fixo"], "hora": time.strftime("%H:%M", time.localtime(i["t"]))} for i in its]

    def _achar(self, id_: int) -> dict | None:
        return next((i for i in self.itens if i["id"] == int(id_)), None)

    def usar(self, id_: int) -> bool:
        i = self._achar(id_)
        if not i:
            return False
        ok = escrever_texto(i["texto"])
        self._ignorar_seq = u32.GetClipboardSequenceNumber()
        return ok

    def fixar(self, id_: int) -> None:
        i = self._achar(id_)
        if i:
            i["fixo"] = not i["fixo"]
            self._salvar()

    def apagar(self, id_: int) -> None:
        with self._lock:
            i = self._achar(id_)
            if i:
                self.itens.remove(i)
        self._salvar()

    def limpar(self) -> None:
        with self._lock:
            self.itens = [i for i in self.itens if i["fixo"]]


if __name__ == "__main__":
    h = Historico()
    h.itens.clear()
    orig = ler_texto()  # preserva o que o usuario tinha copiado
    assert escrever_texto("teste do donnie çã") and ler_texto() == "teste do donnie çã"
    h._add("um"); h._add("dois"); h._add("um")
    assert [i["texto"] for i in h.lista()] == ["um", "dois"], h.lista()
    assert h.usar(h.lista()[1]["id"]) and ler_texto() == "dois"
    assert h.lista("DO")[0]["texto"] == "dois"
    ev = threading.Event()
    th = threading.Thread(target=h.vigiar, args=(ev,), daemon=True); th.start(); time.sleep(0.7)
    escrever_texto("copiado de fora"); time.sleep(1.2); ev.set(); th.join(2)
    assert h.lista()[0]["texto"] == "copiado de fora", h.lista()
    if orig:
        escrever_texto(orig)
    print("ok")
