"""Coisas do PC para o painel: volume (Core Audio), apps abertos (com fechar) e tempo de tela.

Sem dependencias novas: Core Audio por ctypes, psutil que o Donnie ja usa. O tempo de tela guarda so o NOME do
programa e segundos por dia em dados/tempo_de_tela.json (nunca o titulo da janela, que pode ter coisa privada).
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import datetime as dt
import json
import os
import threading
import time
import uuid
from pathlib import Path

import psutil

HERE = Path(__file__).resolve().parent.parent
TELA_FILE = HERE / "dados" / "tempo_de_tela.json"
u32, ole32 = ctypes.windll.user32, ctypes.windll.ole32


# ------------------------------------------------------------------ volume (Core Audio)
class _GUID(ctypes.Structure):
    _fields_ = [("a", ctypes.c_uint32), ("b", ctypes.c_uint16), ("c", ctypes.c_uint16), ("d", ctypes.c_ubyte * 8)]


def _guid(s: str) -> _GUID:
    return _GUID.from_buffer_copy(uuid.UUID(s).bytes_le)


_CLSID_ENUM = _guid("BCDE0395-E52F-467C-8E3D-C4579291692E")
_IID_ENUM = _guid("A95664D2-9614-4F35-A746-DE8DB63617E6")
_IID_EPV = _guid("5CDF2C82-841E-4546-9722-0CF74078229A")


def _vt(p, idx: int, *argtypes):
    """Metodo `idx` da vtable do objeto COM `p` (ponteiro). Devolve uma funcao que ja leva o `this`."""
    ptr = ctypes.c_void_p(p if isinstance(p, int) else p.value)
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)(vtbl[idx])
    return lambda *a: fn(ptr, *a)


def _release(p) -> None:
    if p and getattr(p, "value", p):
        _vt(p, 2)()


def _with_volume(fn):
    """Abre o controle de volume do dispositivo de saida padrao, roda `fn(epv)` e fecha (COM e por thread)."""
    ole32.CoInitializeEx(None, 0)
    enum, dev, epv = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    try:
        if ole32.CoCreateInstance(ctypes.byref(_CLSID_ENUM), None, 1, ctypes.byref(_IID_ENUM), ctypes.byref(enum)) != 0:
            return None
        if _vt(enum, 4, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(0, 1, ctypes.byref(dev)) != 0:
            return None
        if _vt(dev, 3, ctypes.POINTER(_GUID), ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(
                ctypes.byref(_IID_EPV), 23, None, ctypes.byref(epv)) != 0:
            return None
        return fn(epv)
    finally:
        for p in (epv, dev, enum):
            _release(p)


def _em_todas_as_saidas(fn) -> list:
    """Roda `fn(epv)` em TODAS as saidas de audio ativas (o som pode sair por outra que nao a padrao do Windows)."""
    ole32.CoInitializeEx(None, 0)
    enum, col = ctypes.c_void_p(), ctypes.c_void_p()
    out = []
    try:
        if ole32.CoCreateInstance(ctypes.byref(_CLSID_ENUM), None, 1, ctypes.byref(_IID_ENUM), ctypes.byref(enum)) != 0:
            return out
        if _vt(enum, 3, ctypes.c_int, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p))(0, 1, ctypes.byref(col)) != 0:
            return out
        n = ctypes.c_uint32()
        _vt(col, 3, ctypes.POINTER(ctypes.c_uint32))(ctypes.byref(n))
        for i in range(n.value):
            dev, epv = ctypes.c_void_p(), ctypes.c_void_p()
            try:
                if _vt(col, 4, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p))(i, ctypes.byref(dev)) != 0:
                    continue
                if _vt(dev, 3, ctypes.POINTER(_GUID), ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(
                        ctypes.byref(_IID_EPV), 23, None, ctypes.byref(epv)) == 0:
                    out.append(fn(epv))
            finally:
                _release(epv)
                _release(dev)
    finally:
        _release(col)
        _release(enum)
    return out


def volume_get() -> dict | None:
    """{"level": 0..1, "muted": bool} ou None se nao ha saida de audio."""
    def run(epv):
        lv, mu = ctypes.c_float(), ctypes.c_int()
        _vt(epv, 9, ctypes.POINTER(ctypes.c_float))(ctypes.byref(lv))
        _vt(epv, 15, ctypes.POINTER(ctypes.c_int))(ctypes.byref(mu))
        return {"level": round(lv.value, 3), "muted": bool(mu.value)}
    return _with_volume(run)


def volume_set(level: float) -> dict | None:
    level = max(0.0, min(1.0, float(level)))
    _em_todas_as_saidas(lambda epv: _vt(epv, 7, ctypes.c_float, ctypes.c_void_p)(level, None))  # todas as saidas ativas, como o mudo
    return volume_get()


def volume_mute(on: bool) -> dict | None:
    """Silencia/liga TODAS as saidas ativas (Realtek, HDMI, virtuais...), nao so a padrao."""
    _em_todas_as_saidas(lambda epv: _vt(epv, 14, ctypes.c_int, ctypes.c_void_p)(1 if on else 0, None))
    return volume_get()


# ------------------------------------------------------------------ Wi-Fi (so leitura)
_wifi_cache: tuple[float, dict | None] = (0.0, None)


def wifi() -> dict | None:
    """{"nome", "sinal"} da rede Wi-Fi conectada (netsh, cache de 10 s) ou None (cabo ou sem Wi-Fi)."""
    global _wifi_cache
    if time.time() - _wifi_cache[0] < 10:
        return _wifi_cache[1]
    import re
    import subprocess
    out = None
    try:
        t = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True, text=True, timeout=4,
                           creationflags=0x08000000).stdout
        ssid = re.search(r"^\s*SSID\s*:\s*(.+)$", t, re.M)
        sig = re.search(r"^\s*(?:Sinal|Signal)\s*:\s*(\d+)%", t, re.M)
        if ssid:
            out = {"nome": ssid.group(1).strip(), "sinal": int(sig.group(1)) if sig else None}
    except Exception:
        pass
    _wifi_cache = (time.time(), out)
    return out


# ------------------------------------------------------------------ apps abertos
# Nao sao "apps" para o usuario (ou o Donnie nao pode fechar): ficam fora da lista.
_OCULTOS = {"explorer.exe", "dwm.exe", "textinputhost.exe", "applicationframehost.exe", "searchhost.exe",
            "startmenuexperiencehost.exe", "shellexperiencehost.exe", "lockapp.exe", "systemsettings.exe",
            "python.exe", "pythonw.exe", "donnie-ilha.exe", "msedgewebview2.exe"}
_procs: dict[int, psutil.Process] = {}


def _janelas_por_pid() -> dict[int, list[int]]:
    """Janelas de verdade (visiveis, com titulo, sem dono, nao-ferramenta, nao 'cloaked') agrupadas por pid."""
    out: dict[int, list[int]] = {}
    cb_t = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def cb(h, _):
        if not u32.IsWindowVisible(h) or u32.GetWindowTextLengthW(h) == 0 or u32.GetWindow(h, 4):  # GW_OWNER
            return True
        if u32.GetWindowLongW(h, -20) & 0x80:  # WS_EX_TOOLWINDOW
            return True
        cloaked = ctypes.c_int()
        ctypes.windll.dwmapi.DwmGetWindowAttribute(h, 14, ctypes.byref(cloaked), 4)
        if cloaked.value:
            return True
        pid = wt.DWORD()
        u32.GetWindowThreadProcessId(h, ctypes.byref(pid))
        out.setdefault(pid.value, []).append(h)
        return True

    u32.EnumWindows(cb_t(cb), 0)
    return out


def _nome_bonito(exe: str) -> str:
    n = exe[:-4] if exe.lower().endswith(".exe") else exe
    return n if any(c.isupper() for c in n) else n.capitalize()


def apps_abertos(limite: int = 12) -> list[dict]:
    """[{pid, nome, mem_mb, cpu}] dos programas com janela, do que mais usa memoria para o que menos usa."""
    me = os.getpid()
    out = []
    for pid in _janelas_por_pid():
        if pid == me:
            continue
        try:
            p = _procs.get(pid) or _procs.setdefault(pid, psutil.Process(pid))
            exe = p.name()
            if exe.lower() in _OCULTOS:
                continue
            out.append({"pid": pid, "nome": _nome_bonito(exe), "mem_mb": round(p.memory_info().rss / 2**20),
                        "cpu": round(p.cpu_percent(None), 1)})
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    for pid in set(_procs) - set(_janelas_por_pid()):
        _procs.pop(pid, None)
    return sorted(out, key=lambda a: -a["mem_mb"])[:limite]


def fechar_app(pid: int, forcar: bool = False) -> bool:
    """Fecha o app com educacao (WM_CLOSE, ele pode perguntar se salva). `forcar` encerra o processo.
    So mexe em pid que esta na lista de apps abertos: nada de sistema nem do proprio Donnie."""
    janelas = _janelas_por_pid().get(int(pid))
    if not janelas or int(pid) == os.getpid():
        return False
    try:
        p = psutil.Process(int(pid))
        if p.name().lower() in _OCULTOS:
            return False
        if forcar:
            p.terminate()
        else:
            for h in janelas:
                u32.PostMessageW(h, 0x0010, 0, 0)  # WM_CLOSE
        return True
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return False


def pc_stats() -> dict:
    vm = psutil.virtual_memory()
    return {"cpu": round(psutil.cpu_percent(None)), "ram": round(vm.percent), "ram_gb": round(vm.used / 2**30, 1)}


# ------------------------------------------------------------------ tempo de tela
_lock = threading.Lock()
_dias: dict[str, dict[str, int]] = {}


def _carrega() -> None:
    try:
        _dias.update(json.loads(TELA_FILE.read_text(encoding="utf-8")))
    except Exception:
        pass


def _salva() -> None:
    hoje = dt.date.today()
    with _lock:
        for d in [d for d in _dias if (hoje - dt.date.fromisoformat(d)).days > 30]:
            del _dias[d]
        try:
            TELA_FILE.parent.mkdir(parents=True, exist_ok=True)
            TELA_FILE.write_text(json.dumps(_dias, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass


def _ocioso_s() -> float:
    class LII(ctypes.Structure):
        _fields_ = [("cb", wt.UINT), ("t", wt.DWORD)]
    li = LII(ctypes.sizeof(LII), 0)
    u32.GetLastInputInfo(ctypes.byref(li))
    return (ctypes.windll.kernel32.GetTickCount() - li.t) / 1000.0


def _app_em_foco() -> str | None:
    h = u32.GetForegroundWindow()
    pid = wt.DWORD()
    u32.GetWindowThreadProcessId(h, ctypes.byref(pid))
    if not pid.value or pid.value == os.getpid():
        return None
    try:
        exe = psutil.Process(pid.value).name()
    except Exception:
        return None
    return None if exe.lower() in _OCULTOS else exe


def contar_tela(parar: threading.Event, passo: float = 2.0) -> None:
    """Thread: a cada `passo` s soma o tempo ao app em foco (parado ha mais de 2 min nao conta)."""
    _carrega()
    ult = time.time()
    while not parar.wait(passo):
        try:
            if _ocioso_s() < 120:
                app = _app_em_foco()
                if app:
                    with _lock:
                        dia = _dias.setdefault(dt.date.today().isoformat(), {})
                        dia[app] = dia.get(app, 0) + int(round(passo))
            if time.time() - ult > 30:
                _salva()
                ult = time.time()
        except Exception:
            pass
    _salva()


def tempo_de_tela() -> dict:
    """Hoje por app (top 8) e o total dos ultimos 7 dias."""
    hoje = dt.date.today()
    with _lock:
        h = dict(_dias.get(hoje.isoformat(), {}))
        dias = [{"d": (hoje - dt.timedelta(days=i)).isoformat(),
                 "s": sum(_dias.get((hoje - dt.timedelta(days=i)).isoformat(), {}).values())} for i in range(6, -1, -1)]
    apps = sorted(h.items(), key=lambda kv: -kv[1])
    return {"hoje": [{"app": _nome_bonito(a), "s": s} for a, s in apps[:8]], "total": sum(h.values()), "dias": dias}


if __name__ == "__main__":
    v = volume_get()
    print("volume:", v)
    assert v is None or (0 <= v["level"] <= 1)
    if v:  # volta para o mesmo valor: prova que o set funciona sem mexer no que voce ouve
        assert abs(volume_set(v["level"])["level"] - v["level"]) < 0.02
    print("apps:", [(a["nome"], a["mem_mb"]) for a in apps_abertos(5)])
    assert not fechar_app(os.getpid()), "nunca fecha o proprio Donnie"
    assert not fechar_app(4), "nem processo de sistema"
    print("stats:", pc_stats())
    ev = threading.Event()
    t = threading.Thread(target=contar_tela, args=(ev, 0.2), daemon=True)
    t.start(); time.sleep(1.0); ev.set(); t.join(2)
    print("tempo de tela:", tempo_de_tela())
    print("ok")
