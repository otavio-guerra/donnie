"""Arquivos do usuario: acha pelo nome, tipo e data (Downloads, Documentos, Area de Trabalho, Imagens,
Videos, Musicas e os abertos recentemente no Windows) e abre se ele pedir.

So biblioteca padrao. Nada sai do PC. Nunca abre programas ou instaladores sozinho.

    entender("abre aquele pdf que eu baixei hoje")  -> {"tipo": "pdf", "quando": "hoje", "busca": ""}
    buscar(busca="boleto", tipo="pdf", quando="semana") -> [{"nome", "caminho", "pasta", "data"}, ...]
"""

from __future__ import annotations

import datetime as dt
import difflib
import os
import re
import unicodedata
from pathlib import Path

HOME = Path(os.path.expanduser("~"))

TIPOS = {
    "pdf": {".pdf"},
    "imagem": {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".heic", ".svg", ".tif", ".tiff"},
    "video": {".mp4", ".mkv", ".avi", ".mov", ".webm", ".wmv", ".m4v"},
    "audio": {".mp3", ".wav", ".m4a", ".flac", ".ogg", ".opus", ".aac", ".wma"},
    "planilha": {".xlsx", ".xls", ".xlsm", ".csv", ".ods"},
    "documento": {".docx", ".doc", ".odt", ".rtf", ".txt", ".md", ".pdf"},
    "apresentacao": {".pptx", ".ppt", ".odp", ".key"},
    "compactado": {".zip", ".rar", ".7z", ".tar", ".gz", ".tgz"},
    "instalador": {".exe", ".msi", ".msix", ".appx"},
}
# palavra que o usuario fala -> tipo
TIPO_PALAVRAS = [
    (r"pdfs?|boletos?|comprovantes?|faturas?", "pdf"),
    (r"planilhas?|excel|csv", "planilha"),
    (r"apresentac\w*|slides?|powerpoint", "apresentacao"),
    (r"fotos?|imagens?|imagem|prints?|capturas? de tela|screenshots?|figuras?", "imagem"),
    (r"videos?|filmes?|gravac\w*", "video"),
    (r"audios?|musicas?|mp3|podcasts?", "audio"),
    (r"zips?|rar|compactad\w*", "compactado"),
    (r"instalador\w*|executave\w*|setup", "instalador"),
    (r"documentos?|docs?|word|textos?", "documento"),
]
# o que nunca abre sozinho (programa, script, atalho de programa)
PERIGOSOS = {".exe", ".msi", ".msix", ".appx", ".bat", ".cmd", ".ps1", ".vbs", ".vbe", ".js", ".jse", ".wsf",
             ".wsh", ".scr", ".com", ".reg", ".hta", ".pif", ".cpl", ".jar", ".url"}
IGNORAR_EXT = {".crdownload", ".part", ".tmp", ".partial", ".download", ".ini", ".lnk", ".db", ".lock"}
IGNORAR_DIR = {"node_modules", ".git", "__pycache__", "appdata", "$recycle.bin", ".venv", "venv", "site-packages",
               "steamapps", "my games", "cache", ".cache"}
# pastas conhecidas do Windows (User Shell Folders) -> rotulo falado
PASTAS = [("{374DE290-123F-4565-9164-39C4925E467B}", "Downloads", "Downloads"),
          ("Desktop", "Área de Trabalho", "Desktop"), ("Personal", "Documentos", "Documents"),
          ("My Pictures", "Imagens", "Pictures"), ("My Video", "Vídeos", "Videos"), ("My Music", "Músicas", "Music")]
PASTA_PALAVRAS = {"downloads": "Downloads", "download": "Downloads", "baixados": "Downloads",
                  "area de trabalho": "Área de Trabalho", "desktop": "Área de Trabalho",
                  "documentos": "Documentos", "meus documentos": "Documentos", "imagens": "Imagens",
                  "fotos": "Imagens", "videos": "Vídeos", "musicas": "Músicas"}
VAZIAS = set("""a o as os um uma uns umas de do da dos das no na nos nas em pra pro para por com que eu me meu minha
meus minhas aquele aquela aqueles aquelas esse essa esses essas este esta isso aquilo ai la ali aqui ele ela abre
abra abrir abri abrindo acha ache achar procura procure procurar encontra encontre encontrar busca buscar mostra mostre
qual quais onde ta esta fica ficou arquivo arquivos baixei baixado baixada baixados baixou salvei salvo salva recebi
recebido mandaram mandou ultimo ultima ultimos ultimas recente recentes novo nova hoje ontem semana mes passada passado
dessa desta nessa nesta agora pouco tempo faz ha por favor donnie pc computador pasta tipo coisa la""".split())
QUANDO_RE = [(r"\bhoje\b|\bagora( ha)? pouco\b|\bagorinha\b", "hoje"), (r"\banteontem\b", "anteontem"),
             (r"\bontem\b", "ontem"), (r"\bsemana\b|\bultimos dias\b", "semana"), (r"\bmes\b", "mes")]


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", (text or "").lower())
    return "".join(c for c in text if not unicodedata.combining(c)).strip()


def _shell_folder(key: str) -> Path | None:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
            p = Path(os.path.expandvars(winreg.QueryValueEx(k, key)[0]))
            return p if p.is_dir() else None
    except Exception:
        return None


def pastas() -> list[tuple[str, Path]]:
    """Pastas onde o usuario guarda coisas, sem repetir (OneDrive incluso quando ele redireciona)."""
    out, seen = [], set()
    for key, label, fallback in PASTAS:
        for p in (_shell_folder(key), HOME / fallback, HOME / "OneDrive" / fallback):
            if p and p.is_dir() and str(p).lower() not in seen:
                seen.add(str(p).lower())
                out.append((label, p))
    return out


def entender(frase: str) -> dict:
    """Tipo, data e palavras do nome tiradas de uma frase falada."""
    n = _norm(frase)
    tipo = next((t for rx, t in TIPO_PALAVRAS if re.search(rf"\b({rx})\b", n)), "")
    m = re.search(r"\.([a-z0-9]{2,4})\b", n)  # "relatorio.docx"
    if m and not tipo:
        tipo = next((t for t, exts in TIPOS.items() if "." + m.group(1) in exts), "")
    quando = next((q for rx, q in QUANDO_RE if re.search(rx, n)), "")
    # "fotos"/"documentos" sozinhos sao tipo; so viram pasta com a palavra "pasta" (ou downloads/desktop)
    pasta = next((v for k, v in PASTA_PALAVRAS.items()
                  if re.search(rf"\bpasta (de |dos? |das? |minha |meus |minhas )?{k}\b", n)
                  or (k in ("downloads", "download", "area de trabalho", "desktop") and re.search(rf"\b{k}\b", n))), "")
    if not pasta and re.search(r"\bbaix(ei|ou|ado|ada|ados|adas|amos)\b", n):
        pasta = "Downloads"  # "que eu baixei": o navegador salva em Downloads
    tipo_rx = "|".join(rx for rx, _ in TIPO_PALAVRAS)
    words = [w for w in re.findall(r"[a-z0-9]+", re.sub(rf"\b({tipo_rx})\b", " ", n))
             if w not in VAZIAS and len(w) > 1 and not (pasta and w in _norm(pasta).split() + ["downloads", "pasta"])]
    if m:
        words = [w for w in words if w != m.group(1)]
    # "boleto", "comprovante": dizem o tipo, mas se estiverem no nome o arquivo sobe na lista
    extras = [w.rstrip("s") for w in re.findall(r"\b(boletos?|comprovantes?|faturas?|curriculos?|prints?)\b", n)]
    return {"tipo": tipo, "quando": quando, "pasta": pasta, "palavras": words, "extras": extras}


def _janela(quando: str, hoje: dt.date) -> tuple[dt.datetime, dt.datetime] | None:
    q = _norm(quando)
    start = dt.datetime.combine(hoje, dt.time())
    if not q or q in ("qualquer", "sempre"):
        return None
    if "anteontem" in q:
        return start - dt.timedelta(days=2), start - dt.timedelta(days=1)
    if "ontem" in q:
        return start - dt.timedelta(days=1), start
    if "hoje" in q or "agora" in q:
        return start, start + dt.timedelta(days=1)
    if "semana" in q or "dias" in q:
        return start - dt.timedelta(days=7), start + dt.timedelta(days=1)
    if "mes" in q:
        return start - dt.timedelta(days=31), start + dt.timedelta(days=1)
    return None


def _walk(root: Path, depth: int, budget: list[int]):
    try:
        with os.scandir(root) as it:
            for e in it:
                if budget[0] <= 0:
                    return
                budget[0] -= 1
                name = e.name
                if name.startswith(".") or name.startswith("~$"):
                    continue
                try:
                    if e.is_dir(follow_symlinks=False):
                        if depth > 0 and name.lower() not in IGNORAR_DIR:
                            yield from _walk(Path(e.path), depth - 1, budget)
                    elif e.is_file(follow_symlinks=False):
                        yield e
                except OSError:
                    continue
    except OSError:
        return


def _recentes() -> list[tuple[str, str, float]]:
    """Atalhos de 'Recentes' do Windows: (nome do arquivo, caminho do atalho, quando foi aberto)."""
    rec = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Recent"
    out = []
    try:
        for e in os.scandir(rec):
            if e.name.lower().endswith(".lnk") and "." in e.name[:-4]:  # "boleto.pdf.lnk" (sem pastas)
                out.append((e.name[:-4], e.path, e.stat().st_mtime))
    except OSError:
        pass
    return out


def _score(words: list[str], nome: str) -> float:
    if not words:
        return 1.0
    n = _norm(nome)
    toks = re.findall(r"[a-z0-9]+", n)
    hit = 0.0
    for w in words:
        if w in n:
            hit += 1
        elif difflib.get_close_matches(w, toks, n=1, cutoff=0.8):
            hit += 0.8
    return hit / len(words)


def buscar(busca: str = "", tipo: str = "", quando: str = "", limite: int = 6,
           hoje: dt.date | None = None, raizes: list[tuple[str, Path]] | None = None,
           recentes: bool = True, _todas: bool = False) -> list[dict]:
    """Arquivos que combinam, os melhores e mais recentes primeiro."""
    e = entender(busca)
    tipo = _norm(tipo) if _norm(tipo) in TIPOS else e["tipo"]
    janela = _janela(quando, hoje or dt.date.today()) or _janela(e["quando"], hoje or dt.date.today())
    exts = TIPOS.get(tipo)
    roots = raizes if raizes is not None else pastas()
    all_roots = roots
    if e["pasta"] and not _todas:
        roots = [r for r in roots if r[0] == e["pasta"]] or roots
    found: dict[str, dict] = {}

    def add(nome: str, caminho: str, pasta: str, quando_ts: float) -> None:
        ext = os.path.splitext(nome)[1].lower()
        if ext in IGNORAR_EXT or (exts and ext not in exts) or not ext:
            return
        if janela and not (janela[0].timestamp() <= quando_ts < janela[1].timestamp()):
            return
        s = _score(e["palavras"], nome)
        if s < 0.5:
            return
        s += 0.5 * sum(x in _norm(nome) for x in e["extras"])
        key = nome.lower()
        old = found.get(key)
        if old is None:
            found[key] = {"nome": nome, "caminho": caminho, "pasta": pasta, "ts": quando_ts, "nota": s}
        elif old["pasta"] == "Recentes" and pasta != "Recentes":  # o arquivo de verdade vale mais que o atalho
            found[key] = {"nome": nome, "caminho": caminho, "pasta": pasta, "ts": max(quando_ts, old["ts"]), "nota": s}
        elif pasta == "Recentes" or quando_ts <= old["ts"]:
            old["ts"] = max(old["ts"], quando_ts) if pasta == "Recentes" else old["ts"]
        else:  # mesmo nome em duas pastas: fica o mais novo
            found[key] = {"nome": nome, "caminho": caminho, "pasta": pasta, "ts": quando_ts, "nota": s}

    budget = [40000]
    for label, root in roots:
        for ent in _walk(root, 3, budget):
            try:
                st = ent.stat()
            except OSError:
                continue
            # no Windows st_ctime e a criacao: o arquivo baixado hoje pode ter data de modificacao antiga
            add(ent.name, ent.path, label, max(st.st_mtime, st.st_ctime))
    if recentes and raizes is None and not (e["pasta"] and not _todas):  # "baixei": so o que esta nas pastas
        for nome, lnk, ts in _recentes():
            add(nome, lnk, "Recentes", ts)
    if not found and len(roots) < len(all_roots):
        # "o pdf que baixei" pode ter ido para a Area de Trabalho: procura nas outras pastas tambem
        return buscar(busca, tipo, quando, limite, hoje, raizes, recentes, _todas=True)
    out = sorted(found.values(), key=lambda f: (-round(f["nota"], 1), -f["ts"]))[:limite]
    for f in out:
        f["data"] = dt.datetime.fromtimestamp(f["ts"])
    return out


def quando_falado(d: dt.datetime, hoje: dt.date | None = None) -> str:
    hoje = hoje or dt.date.today()
    dias = (hoje - d.date()).days
    hora = d.strftime("%H:%M")
    if dias == 0:
        return f"hoje {hora}"
    if dias == 1:
        return f"ontem {hora}"
    if 1 < dias < 7:
        return f"há {dias} dias"
    return d.strftime("%d/%m/%Y")


def perigoso(nome: str) -> bool:
    return os.path.splitext(nome)[1].lower() in PERIGOSOS
