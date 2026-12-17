"""Busca do painel: programas, jogos (atalhos), pastas, documentos e fotos. So le NOMES; nada sai do PC.

Fontes: (1) Menu Iniciar, (2) indice do Windows Search (Documentos, Imagens, Area de Trabalho, OneDrive...),
(3) varredura propria de nomes nos outros discos (o Windows nao indexa E:, etc.). Abrir = os.startfile, o mesmo
que dar dois cliques; so abre caminhos que esta busca devolveu (nao vira 'abrir qualquer coisa').
Icone do programa / miniatura da foto: sob demanda, via .NET (System.Drawing, ja carregado pelo pywebview).
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
import threading
import time
import unicodedata
from ctypes import wintypes
from pathlib import Path

_PASTAS_APPS = [
    Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "Microsoft/Windows/Start Menu/Programs",
    Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs",
]
_RECENTES = Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Recent"
_IGNORA_APPS = ("uninstall", "desinstalar", "readme", "leia-me", "license", "help", "ajuda")
_EXT_FOTO = {".jpg", ".jpeg", ".png", ".bmp", ".gif", ".tif", ".tiff"}
_EXT_PROG = {".lnk", ".url", ".exe"}
# varredura propria (discos nao indexados): so tipos que a pessoa procura, sem pastas de maquina
_EXT_SCAN = _EXT_FOTO | _EXT_PROG | {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".md", ".csv", ".json",
                                    ".html", ".webp", ".mp4", ".mkv", ".mp3", ".zip", ".psd", ".ai", ".svg", ".odt", ".rtf"}
_PULA = {"node_modules", ".git", ".venv", "venv", "__pycache__", "target", "target-novo", "site-packages", "$recycle.bin",
         "system volume information", "cargo", "rustup", "dist", "build", "windows", "program files", "program files (x86)"}
_LIXO_SQL = ("node_modules", ".git", "AppData", "site-packages", ".venv", "$Recycle.Bin", "Start Menu", "__pycache__")

_lock = threading.Lock()
_apps_cache: dict = {"t": 0.0, "apps": []}
_scan: list[tuple[str, str, str, str]] = []  # (nome dobrado, nome, caminho, tipo)
_ultimos: list[dict] = []                 # ultima lista devolvida (para registrar o uso com nome e tipo)
_vistos: set[str] = set()                    # caminhos devolvidos: so esses podem ser abertos
_icones: dict[str, str | None] = {}
_USO = Path(__file__).resolve().parent.parent / "dados" / "busca_uso.json"  # o que voce abre pela busca (so caminhos e contagem)
_uso: dict[str, dict] = {}
_JUNK_RE = re.compile(r"^(ms-|\{)|[=&?]|^desktop$|\.tmp$|^~\$", re.I)  # protocolos do Windows, temporarios, lixo de sistema


def _fold(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s.lower()) if unicodedata.category(c) != "Mn")


def _tipo(caminho: str, pasta: bool = False) -> str:
    if pasta:
        return "pasta"
    e = os.path.splitext(caminho)[1].lower()
    return "app" if e in _EXT_PROG else "foto" if e in _EXT_FOTO else "arquivo"


# ------------------------------------------------------------------ fontes
def _apps() -> list[dict]:
    with _lock:
        if time.time() - _apps_cache["t"] < 300 and _apps_cache["apps"]:
            return _apps_cache["apps"]
    achados: dict[str, dict] = {}
    for raiz in _PASTAS_APPS:
        for p in raiz.rglob("*.lnk") if raiz.is_dir() else []:
            if any(x in p.stem.lower() for x in _IGNORA_APPS):
                continue
            achados.setdefault(_fold(p.stem), {"nome": p.stem, "caminho": str(p), "tipo": "app"})
    apps = sorted(achados.values(), key=lambda a: a["nome"].lower())
    with _lock:
        _apps_cache.update(t=time.time(), apps=apps)
    return apps


def _carrega_uso() -> None:
    if not _uso:
        try:
            _uso.update(json.loads(_USO.read_text(encoding="utf-8")))
        except Exception:
            pass


def _registra_uso(caminho: str) -> None:
    _carrega_uso()
    k = os.path.normcase(os.path.abspath(caminho))
    with _lock:
        meta = next((i for i in _ultimos if i["caminho"] == caminho), None) or {}
        u = _uso.setdefault(k, {"n": 0})
        u.update(n=u["n"] + 1, t=time.time(), caminho=caminho, nome=meta.get("nome") or u.get("nome") or os.path.basename(caminho),
                 tipo=meta.get("tipo") or u.get("tipo") or _tipo(caminho))
        try:
            _USO.parent.mkdir(parents=True, exist_ok=True)
            _USO.write_text(json.dumps(_uso, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass


def _sugeridos(limite: int = 5, palavras: list[str] | None = None) -> list[dict]:
    """Os que voce mais abre pela busca (e ainda existem), mais usados e mais recentes primeiro."""
    _carrega_uso()
    with _lock:
        itens = list(_uso.values())
    itens.sort(key=lambda u: (-u["n"], -u["t"]))
    out = []
    for u in itens:
        if palavras and _pontos(u["nome"] if u["tipo"] != "app" else os.path.splitext(u["nome"])[0], palavras) is None:
            continue
        if os.path.exists(u["caminho"]):
            out.append({"nome": u["nome"], "caminho": u["caminho"], "tipo": u["tipo"], "sug": True})
        if len(out) >= limite:
            break
    return out


def _recentes() -> list[dict]:
    """Recentes do Windows, sem os que sao lixo (protocolos ms-*, temporarios) nem duplicados."""
    try:
        itens = sorted(_RECENTES.glob("*.lnk"), key=lambda p: p.stat().st_mtime, reverse=True)[:150]
    except OSError:
        return []
    out, vistos = [], set()
    for p in itens:
        if _JUNK_RE.search(p.stem) or p.stem.lower() in vistos:
            continue
        vistos.add(p.stem.lower())
        out.append({"nome": p.stem, "caminho": str(p), "tipo": "recente"})
    return out


def _indice(palavras: list[str], limite: int = 60) -> list[dict]:
    """Indice do Windows Search via OleDb (.NET). Sem indice/erro: lista vazia (a busca segue com o resto)."""
    try:
        import clr  # type: ignore  # noqa: F401  (pythonnet, ja usado pelo pywebview)
        clr.AddReference("System.Data")
        from System.Data.OleDb import OleDbCommand, OleDbConnection  # type: ignore
    except Exception:
        return []
    like = " AND ".join(f"System.FileName LIKE '%{p}%'" for p in palavras)
    lixo = " AND ".join(f"System.ItemUrl NOT LIKE '%/{x}/%'" for x in _LIXO_SQL)
    sql = (f"SELECT TOP {limite} System.ItemUrl, System.ItemType FROM SystemIndex WHERE {like} AND {lixo} "
           f"ORDER BY System.DateModified DESC")
    out = []
    try:
        con = OleDbConnection("Provider=Search.CollatorDSO;Extended Properties='Application=Windows'")
        con.Open()
        try:
            r = OleDbCommand(sql, con).ExecuteReader()
            while r.Read():
                url = str(r[0] or "")
                if not url.lower().startswith("file:"):
                    continue
                caminho = url[5:].replace("/", "\\")
                if caminho.startswith("\\\\"):
                    pass
                out.append({"nome": os.path.basename(caminho.rstrip("\\")), "caminho": caminho,
                            "tipo": _tipo(caminho, str(r[1]) == "Directory")})
        finally:
            con.Close()
    except Exception:
        return out
    return out


def varrer_discos() -> None:
    """Indexa NOMES nos discos que o Windows nao indexa (D:, E:...). Roda em segundo plano, 1x a cada 30 min."""
    while True:
        novo: list[tuple[str, str, str, str]] = []
        for letra in "DEFGH":
            raiz = f"{letra}:\\"
            if not os.path.isdir(raiz):
                continue
            pilha = [raiz]
            while pilha:
                d = pilha.pop()
                try:
                    with os.scandir(d) as it:
                        for e in it:
                            try:
                                if e.is_dir(follow_symlinks=False):
                                    if e.name.lower() in _PULA or e.name.startswith("."):
                                        continue
                                    pilha.append(e.path)
                                    novo.append((_fold(e.name), e.name, e.path, "pasta"))
                                elif os.path.splitext(e.name)[1].lower() in _EXT_SCAN:
                                    novo.append((_fold(e.name), e.name, e.path, _tipo(e.path)))
                            except OSError:
                                pass
                except OSError:
                    pass
                time.sleep(0)  # cede a vez: a varredura nunca disputa CPU com a voz
        with _lock:
            _scan[:] = novo
        time.sleep(1800)


# ------------------------------------------------------------------ busca
def _pontos(nome: str, palavras: list[str]) -> int | None:
    n = _fold(nome)
    if not all(p in n for p in palavras):
        return None
    p0 = palavras[0]
    return 0 if n.startswith(p0) else 1 if any(w.startswith(p0) for w in re.split(r"[\s._\-]+", n)) else 2


def buscar(q: str, limite: int = 12) -> list[dict]:
    texto = _fold((q or "").strip())
    palavras = [p for p in re.sub(r"[%_\[\]'\"]", " ", texto).split() if p]
    if not palavras:
        sug = _sugeridos()
        ja = {os.path.normcase(i["caminho"]) for i in sug}
        r = sug + [i for i in _recentes() if os.path.normcase(i["caminho"]) not in ja][:limite - len(sug)]
    else:
        cand: list[tuple[int, int, dict]] = []
        vistos: set[str] = set()
        def junta(item: dict, prioridade: int) -> None:
            k = os.path.normcase(item["caminho"])
            pt = _pontos(item["nome"] if item["tipo"] != "app" else os.path.splitext(item["nome"])[0], palavras)
            if pt is None or k in vistos:
                return
            vistos.add(k)
            cand.append((pt, prioridade, item))
        for it in _apps():
            junta(it, 0)
        for it in _indice(palavras):
            junta(it, 0 if it["tipo"] == "app" else 2 if it["tipo"] == "pasta" else 1)
        with _lock:
            snap = list(_scan)
        for fn, nome, caminho, tipo in snap:
            if all(p in fn for p in palavras):
                junta({"nome": nome, "caminho": caminho, "tipo": tipo}, 0 if tipo == "app" else 2 if tipo == "pasta" else 1)
                if len(cand) > 400:
                    break
        cand.sort(key=lambda x: (x[0], x[1]))  # estavel: dentro do empate mantem a ordem (mais recente primeiro)
        sug = _sugeridos(3, palavras)  # o que voce ja abriu por aqui e bate com a busca vem primeiro
        ja = {os.path.normcase(i["caminho"]) for i in sug}
        r = sug + [c[2] for c in cand if os.path.normcase(c[2]["caminho"]) not in ja][:limite - len(sug)]
    with _lock:
        _ultimos[:] = r
        for i in r:
            _vistos.add(os.path.normcase(os.path.abspath(i["caminho"])))
        if len(_vistos) > 5000:
            _vistos.clear()
    return r


# ------------------------------------------------------------------ busca por CONTEUDO
_RAIZES_CONTEUDO = [r"E:\Segundo Cerebro"]  # fora do indice do Windows (que so cobre as pastas do usuario no C:); varridas na hora
_EXT_TEXTO = {".md", ".txt", ".py", ".json", ".csv", ".html", ".js", ".ts", ".rs", ".toml", ".yml", ".yaml", ".log", ".ini"}


def _trecho(texto: str, pos: int, n: int = 90) -> str:
    a = max(0, pos - n // 3)
    return ("…" if a else "") + re.sub(r"\s+", " ", texto[a:a + n]).strip()


def _conteudo_indice(palavras: list[str], limite: int = 30) -> list[dict]:
    try:
        import clr  # type: ignore  # noqa: F401
        clr.AddReference("System.Data")
        from System.Data.OleDb import OleDbCommand, OleDbConnection  # type: ignore
    except Exception:
        return []
    cont = " AND ".join(f'"{p}"' for p in palavras)
    lixo = " AND ".join(f"System.ItemUrl NOT LIKE '%/{x}/%'" for x in _LIXO_SQL)
    sql = (f"SELECT TOP {limite} System.ItemUrl, System.ItemType, System.Search.AutoSummary FROM SystemIndex "
           f"WHERE CONTAINS(System.Search.Contents, '{cont}') AND {lixo} ORDER BY System.DateModified DESC")
    out: list[dict] = []
    try:
        con = OleDbConnection("Provider=Search.CollatorDSO;Extended Properties='Application=Windows'")
        con.Open()
        try:
            r = OleDbCommand(sql, con).ExecuteReader()
            while r.Read():
                url = str(r[0] or "")
                if not url.lower().startswith("file:"):
                    continue
                caminho = url[5:].replace("/", "\\")
                out.append({"nome": os.path.basename(caminho.rstrip("\\")), "caminho": caminho, "tipo": _tipo(caminho),
                            "trecho": re.sub(r"\s+", " ", str(r[2] or "")).strip()[:90]})
        finally:
            con.Close()
    except Exception:
        pass
    return out


def buscar_conteudo(q: str, limite: int = 30, segundos: float = 4.0) -> list[dict]:
    """Palavras DENTRO dos arquivos: indice do Windows (pastas do usuario) + varredura na hora das pastas fora dele."""
    import time

    palavras = [p for p in re.sub(r"[%_\[\]'\"*()]", " ", _fold((q or "").strip())).split() if len(p) >= 2]
    if not palavras:
        return []
    r = _conteudo_indice(palavras)
    vistos = {os.path.normcase(i["caminho"]) for i in r}
    fim = time.time() + segundos
    for raiz in _RAIZES_CONTEUDO:
        for d, dirs, arqs in os.walk(raiz):
            dirs[:] = [x for x in dirs if x.lower() not in {s.lower() for s in _LIXO_SQL} and not x.startswith(".")]
            for a in arqs:
                if len(r) >= limite or time.time() > fim:
                    break
                if os.path.splitext(a)[1].lower() not in _EXT_TEXTO:
                    continue
                c = os.path.join(d, a)
                try:
                    if os.path.getsize(c) > 1_000_000 or os.path.normcase(c) in vistos:
                        continue
                    with open(c, encoding="utf-8", errors="ignore") as f:
                        txt = f.read()
                except OSError:
                    continue
                f_ = _fold(txt)
                if all(p in f_ for p in palavras):
                    r.append({"nome": a, "caminho": c, "tipo": _tipo(c), "trecho": _trecho(txt, max(0, f_.find(palavras[0])))})
    with _lock:
        _ultimos[:] = r
        for i in r:
            _vistos.add(os.path.normcase(os.path.abspath(i["caminho"])))
    return r


def abrir(caminho: str, pasta: bool = False) -> bool:
    p = os.path.normcase(os.path.abspath(caminho))
    with _lock:
        if p not in _vistos:
            return False
    if not pasta:
        _registra_uso(caminho)
    if pasta:
        subprocess.Popen(["explorer", "/select,", os.path.abspath(caminho)])  # noqa: S603,S607
    else:
        os.startfile(caminho)  # noqa: S606
    return True


# ------------------------------------------------------------------ icones e miniaturas
class _FI(ctypes.Structure):
    _fields_ = [("hIcon", wintypes.HANDLE), ("iIcon", ctypes.c_int), ("attr", wintypes.DWORD),
                ("nome", wintypes.WCHAR * 260), ("tipo", wintypes.WCHAR * 80)]


def _hicon_48(caminho: str):
    """Icone do Windows em 48 px (lista de imagens 'extra grande'); se falhar, o de 32 px."""
    sh = ctypes.windll.shell32
    sh.SHGetFileInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(_FI), wintypes.UINT, wintypes.UINT]
    sh.SHGetFileInfoW.restype = ctypes.c_void_p
    fi = _FI()
    try:
        if sh.SHGetFileInfoW(caminho, 0, ctypes.byref(fi), ctypes.sizeof(fi), 0x4000):  # SHGFI_SYSICONINDEX
            import uuid
            iid = (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID("46EB5926-582E-4017-9FDF-E8998DAA0950").bytes_le)
            lista = ctypes.c_void_p()
            sh.SHGetImageList.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
            if sh.SHGetImageList(2, ctypes.byref(iid), ctypes.byref(lista)) == 0 and lista.value:  # SHIL_EXTRALARGE
                gi = ctypes.windll.comctl32.ImageList_GetIcon
                gi.argtypes, gi.restype = [ctypes.c_void_p, ctypes.c_int, wintypes.UINT], wintypes.HANDLE
                h = gi(lista, fi.iIcon, 0)
                if h:
                    return h
    except Exception:
        pass
    fi = _FI()
    return fi.hIcon if sh.SHGetFileInfoW(caminho, 0, ctypes.byref(fi), ctypes.sizeof(fi), 0x100) else None  # SHGFI_ICON


def icone(caminho: str, tam: int = 36, confiavel: bool = False) -> str | None:
    """Data URI PNG: miniatura se for foto, senao o icone do Windows (programa, pasta, tipo de arquivo)."""
    p = os.path.normcase(os.path.abspath(caminho))
    with _lock:
        if p not in _vistos and not confiavel:  # confiavel: quem chama ja validou o caminho (prateleira)
            return None
        if p in _icones:
            return _icones[p]
    try:
        import clr  # type: ignore  # noqa: F401
        clr.AddReference("System.Drawing")
        from System import Convert, IntPtr  # type: ignore
        from System.Drawing import Bitmap, Icon, Graphics  # type: ignore
        from System.Drawing.Imaging import ImageFormat  # type: ignore
        from System.IO import MemoryStream  # type: ignore
        bmp = None
        if os.path.splitext(caminho)[1].lower() in _EXT_FOTO and os.path.getsize(caminho) < 40 * 2**20:
            from System.Drawing import Image  # type: ignore
            img = Image.FromFile(caminho)
            try:
                esc = min(tam / img.Width, tam / img.Height, 1.0)
                bmp = Bitmap(max(1, int(img.Width * esc)), max(1, int(img.Height * esc)))
                g = Graphics.FromImage(bmp)
                g.DrawImage(img, 0, 0, bmp.Width, bmp.Height)
                g.Dispose()
            finally:
                img.Dispose()
        if bmp is None:
            hicon = _hicon_48(caminho)
            if not hicon:
                raise OSError("sem icone")
            try:
                bmp = Icon.FromHandle(IntPtr(int(hicon))).ToBitmap()
            finally:
                ctypes.windll.user32.DestroyIcon(wintypes.HANDLE(hicon))
        ms = MemoryStream()
        bmp.Save(ms, ImageFormat.Png)
        bmp.Dispose()
        uri = "data:image/png;base64," + str(Convert.ToBase64String(ms.ToArray()))
    except Exception:
        uri = None
    with _lock:
        if len(_icones) > 400:
            _icones.clear()
        _icones[p] = uri
    return uri


if __name__ == "__main__":
    t0 = time.time()
    a = _apps()
    assert len(a) > 5, a
    r = buscar(a[0]["nome"][:3])
    assert r and r[0]["tipo"] == "app", r
    assert buscar("zzzqqq") == []
    assert not abrir(r"C:\Windows\System32\cmd.exe")
    r = buscar("path")
    print("path ->", [(i["nome"], i["tipo"]) for i in r][:6])
    ic = icone(r[0]["caminho"]) if r else None
    print("icone", bool(ic), (ic or "")[:30])
    # varredura rapida de um disco: roda 1 vez (sem o loop de 30 min)
    import itertools
    th = threading.Thread(target=varrer_discos, daemon=True); th.start(); th.join(30)
    print("scan", len(_scan), "itens;", round(time.time() - t0, 1), "s")
    print("segundo cerebro ->", [(i["nome"], i["tipo"]) for i in buscar("segundo")][:4])
    fotos = [i for i in buscar("png") + buscar("jpg") if i["tipo"] == "foto"]
    if fotos:
        print("miniatura", bool(icone(fotos[0]["caminho"])), fotos[0]["nome"])
    print("ok")
