"""Notificacoes recentes do Windows (as da central de notificacoes), so leitura, so biblioteca padrao.

Le o banco do proprio Windows (%LOCALAPPDATA%\\Microsoft\\Windows\\Notifications\\wpndatabase.db, aberto em
modo somente leitura) e devolve as mais recentes com hora, app, titulo e texto. Nada e apagado, marcado ou
enviado. Notificacoes ja dispensadas pelo usuario somem do banco (o Windows apaga), entao nao aparecem.
"""
from __future__ import annotations

import os
import re
import shutil
import sqlite3
import tempfile
import unicodedata
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
EPOCH = datetime(1601, 1, 1, tzinfo=timezone.utc)  # FILETIME: centenas de nanossegundos desde 1601

# nome falado de cada app, pelo pedaco do AppUserModelID (o banco nao guarda o nome bonito)
APPS = [
    ("whatsapp", "WhatsApp"), ("telegram", "Telegram"), ("discord", "Discord"), ("teams", "Teams"),
    ("outlook", "Outlook"), ("microsoft.windowscommunicationsapps", "Email do Windows"), ("instagram", "Instagram"),
    ("messenger", "Messenger"), ("slack", "Slack"), ("signal", "Signal"), ("spotify", "Spotify"), ("steam", "Steam"),
    ("brave", "Brave"), ("chrome", "Chrome"), ("msedge", "Edge"), ("microsoftedge", "Edge"), ("firefox", "Firefox"),
    ("opera", "Opera"), ("claude", "Claude"), ("openbot", "OpenBot"), ("phonelink", "Vincular ao Celular"),
    ("yourphone", "Vincular ao Celular"), ("securitycenter", "Segurança do Windows"), ("defender", "Segurança do Windows"),
    ("screensketch", "Ferramenta de Captura"), ("snippingtool", "Ferramenta de Captura"), ("skydrive", "OneDrive"),
    ("onedrive", "OneDrive"), ("widgets", "Widgets"), ("lowdisk", "Windows (pouco espaço em disco)"),
    ("windowsupdate", "Windows Update"), ("windows.systemtoast", "Windows"), ("powershell", "PowerShell"),
]
# como o usuario chama o app na fala -> pedaco que tem que aparecer no app, no titulo ou no site de origem
SAID_APPS = {"whatsapp": "whatsapp", "whats": "whatsapp", "zap": "whatsapp", "telegram": "telegram",
             "discord": "discord", "teams": "teams", "outlook": "outlook", "gmail": "gmail", "email": "mail",
             "e-mail": "mail", "instagram": "instagram", "insta": "instagram", "messenger": "messenger",
             "slack": "slack", "spotify": "spotify", "steam": "steam", "brave": "brave", "chrome": "chrome",
             "edge": "edge", "claude": "claude", "openbot": "openbot", "onedrive": "onedrive", "defender": "seguranca",
             "antivirus": "seguranca", "seguranca": "seguranca", "celular": "celular", "youtube": "youtube"}


def fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s or "").lower())
    return "".join(ch for ch in s if not unicodedata.combining(ch))


def db_path() -> Path:
    return Path(os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Windows\Notifications\wpndatabase.db"))


def _connect(path: Path):
    """Abre o banco so para leitura; se o Windows estiver segurando o arquivo, le uma copia (no E:, apagada
    em seguida). Devolve (conexao, pasta_temporaria_ou_None)."""
    try:
        c = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)
        c.execute("select 1 from Notification limit 1").fetchall()
        return c, None
    except sqlite3.Error:
        tmp = tempfile.mkdtemp(prefix="notif_", dir=HERE)
        for suf in ("", "-wal", "-shm"):
            src = Path(str(path) + suf)
            if src.exists():
                shutil.copy2(src, Path(tmp) / (path.name + suf))
        return sqlite3.connect(Path(tmp, path.name).as_uri() + "?mode=ro", uri=True, timeout=2), tmp


def when(ft: int) -> datetime:
    return (EPOCH + timedelta(microseconds=int(ft) // 10)).astimezone()


def app_name(aumid: str) -> str:
    low = fold(aumid)
    for key, nome in APPS:
        if key in low:
            return nome
    try:  # apps de desktop registram o nome em HKCU\Software\Classes\AppUserModelId\<id>
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\AppUserModelId\{aumid}") as k:
            nome = str(winreg.QueryValueEx(k, "DisplayName")[0]).strip()
            if nome and not nome.startswith("@"):
                return nome
    except OSError:
        pass
    base = aumid.split("!")[0]
    base = re.sub(r"_[a-z0-9]{10,}$", "", base)  # Publicador.NomeDoApp_hash
    base = base.replace("\\", "/").rsplit("/", 1)[-1]
    base = re.sub(r"\.exe$", "", base, flags=re.I).split(".")[-1] or aumid
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", base)


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def parse(payload) -> dict:
    """Titulo, texto e site de origem de um toast (XML do Windows)."""
    xml = payload.decode("utf-8", "replace") if isinstance(payload, (bytes, bytearray)) else str(payload or "")
    header, texts, origem = "", [], ""
    try:
        root = ET.fromstring(xml)
        h = root.find(".//header")
        header = _clean(h.get("title", "")) if h is not None else ""
        for t in root.iter("text"):
            val = _clean("".join(t.itertext()))
            if not val:
                continue
            if t.get("placement") == "attribution":
                origem = val
            else:
                texts.append(val)
    except ET.ParseError:
        texts = [_clean(re.sub(r"<[^>]+>", "", m)) for m in re.findall(r"<text[^>]*>(.*?)</text>", xml, re.S)]
        texts = [t for t in texts if t]
    titulo = texts[0] if texts else header
    corpo = " ".join(texts[1:]) if texts else ""
    if header and header != titulo and not corpo:
        titulo, corpo = header, titulo
    return {"titulo": titulo, "texto": corpo, "origem": origem, "grupo": header}


def app_dito(text: str) -> str:
    """O app que o usuario citou ('tem notificacao do WhatsApp?' -> 'whatsapp'); '' = todas."""
    words = re.findall(r"[\w-]+", fold(text))
    for w in words:
        if w in SAID_APPS:
            return SAID_APPS[w]
    return ""


def recentes(app: str = "", maximo: int = 10, path: Path | None = None, agora: datetime | None = None) -> list[dict]:
    """As notificacoes da central, da mais nova para a mais antiga (sem as do proprio Donnie)."""
    path = path or db_path()
    if not path.exists():
        raise FileNotFoundError(str(path))
    agora = agora or datetime.now().astimezone()
    now_ft = int((agora.astimezone(timezone.utc) - EPOCH).total_seconds() * 10_000_000)
    conn, tmp = _connect(path)
    try:
        rows = conn.execute(
            "select n.Payload, n.ArrivalTime, n.ExpiryTime, h.PrimaryId from Notification n"
            " left join NotificationHandler h on h.RecordId = n.HandlerId"
            " where n.Type = 'toast' order by n.ArrivalTime desc limit 300").fetchall()
    finally:
        conn.close()
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
    want = fold(app).strip()
    want = SAID_APPS.get(want, want)
    out, seen = [], set()
    for payload, arrival, expiry, aumid in rows:
        if expiry and int(expiry) and int(expiry) < now_ft:
            continue  # vencida: ja saiu da central
        p = parse(payload)
        nome = app_name(aumid or "")
        if "donnie" in fold(p["titulo"] + " " + p["grupo"]) and nome in ("PowerShell", "Windows"):
            continue  # lembretes e avisos do proprio Donnie (ele ja falou)
        if not (p["titulo"] or p["texto"]):
            continue
        if want and want not in fold(" ".join((nome, p["titulo"], p["origem"], p["grupo"], aumid or ""))):
            continue
        key = (nome, p["titulo"], p["texto"])
        if key in seen:
            continue
        seen.add(key)
        out.append({"app": nome, "hora": when(arrival) if arrival else None, **p})
        if len(out) >= maximo:
            break
    return out


def _dia(dt: datetime, agora: datetime) -> str:
    d = (agora.date() - dt.date()).days
    hm = dt.strftime("%H:%M")
    if d == 0:
        return f"hoje {hm}"
    if d == 1:
        return f"ontem {hm}"
    return dt.strftime("%d/%m ") + hm


def ler(app: str = "", maximo: int = 10, path: Path | None = None, agora: datetime | None = None) -> str:
    """Texto pronto para o modelo resumir."""
    agora = agora or datetime.now().astimezone()
    if fold(app).strip() in ("windows", "do windows", "pc", "computador", "sistema", "tudo", "todas", "todos"):
        app = ""  # "notificacoes do Windows" = todas
    try:
        itens = recentes(app, maximo, path, agora)
    except FileNotFoundError:
        return "ERRO: nao achei o banco de notificacoes do Windows neste PC. Diga isso ao usuario."
    except (sqlite3.Error, OSError) as e:
        return f"ERRO: nao consegui ler as notificacoes do Windows ({type(e).__name__}). Diga isso ao usuario."
    alvo = f" do {app.strip()}" if app.strip() else ""
    if not itens:
        return (f"Nenhuma notificacao{alvo} na central de notificacoes do Windows agora (as que ele ja dispensou"
                " somem). Diga isso ao usuario.")
    contagem: dict[str, int] = {}
    for n in itens:
        contagem[n["app"]] = contagem.get(n["app"], 0) + 1
    resumo = ", ".join(f"{v} do {k}" for k, v in sorted(contagem.items(), key=lambda kv: -kv[1]))
    linhas = []
    for n in itens:
        quando = _dia(n["hora"], agora) if n["hora"] else ""
        de = n["app"] + (f" ({n['origem']})" if n["origem"] and fold(n["origem"]) not in fold(n["app"]) else "")
        txt = n["titulo"] + (f": {n['texto']}" if n["texto"] else "")
        linhas.append(f"- {quando}, {de}: {txt[:220]}")
    return (f"NOTIFICACOES RECENTES{alvo.upper()} DO WINDOWS ({len(itens)}: {resumo}), da mais nova para a mais"
            " antiga. Resuma para o usuario em poucas frases o que parece importante (quem mandou, sobre o que),"
            " sem ler tudo nem as horas de cada uma:\n" + "\n".join(linhas))


if __name__ == "__main__":
    import sys

    print(ler(" ".join(sys.argv[1:])))
