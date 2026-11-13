"""Conexoes do Donnie: contas de e-mail (varios provedores) e outras coisas para sincronizar.

E-mail e sempre SO LEITURA (nada e marcado como lido, nada e enviado). Senhas e tokens ficam
criptografados com a sua conta do Windows (DPAPI): so este usuario, neste PC, consegue abrir.

Provedores:
  gmail     IMAP + senha de app (precisa da verificacao em duas etapas ligada)
  outlook   Outlook.com / Hotmail / Live / Microsoft 365: a Microsoft desligou a senha comum no IMAP,
            entao e por login OAuth (codigo de dispositivo) com um "app" seu, gratis, no portal da Azure
  proton    Proton Mail Bridge (programa da Proton que cria um IMAP local; planos pagos)
  yahoo     IMAP + senha de app
  icloud    IMAP + senha de app da Apple
  imap      qualquer outro servidor IMAP
"""

from __future__ import annotations

import imaplib
import json
import logging
import os
import time
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

log = logging.getLogger("jarvis_voz.conexoes")
HOME = Path(os.path.expanduser("~"))

PROVIDERS = {
    "gmail": {"name": "Gmail", "host": "imap.gmail.com", "port": 993, "security": "ssl", "auth": "senha",
              "color": "#EA4335",
              "help": "Use uma senha de app (16 letras), não a sua senha do Google. Ela só existe com a verificação em "
                      "duas etapas ligada.",
              "link": "https://myaccount.google.com/apppasswords"},
    "outlook": {"name": "Outlook / Hotmail", "host": "outlook.office365.com", "port": 993, "security": "ssl",
                "auth": "oauth", "color": "#0A64D6",
                "help": "A Microsoft não aceita mais senha comum no IMAP. Crie um app grátis no portal da Azure "
                        "(Registros de aplicativo → Novo → contas pessoais e corporativas → em Autenticação, ligue "
                        "'Permitir fluxos de cliente público'; em Permissões, adicione IMAP.AccessAsUser.All do "
                        "Office 365 Exchange Online) e cole aqui o ID do aplicativo (cliente).",
                "link": "https://portal.azure.com/#view/Microsoft_AAD_RegisteredApps/ApplicationsListBlade"},
    "proton": {"name": "Proton Mail", "host": "127.0.0.1", "port": 1143, "security": "starttls", "auth": "senha",
               "color": "#6D4AFF",
               "help": "Precisa do Proton Mail Bridge aberto (planos pagos). Use o usuário e a senha que o Bridge "
                       "mostra em 'Configurar cliente de e-mail', não a senha da sua conta.",
               "link": "https://proton.me/mail/bridge"},
    "yahoo": {"name": "Yahoo", "host": "imap.mail.yahoo.com", "port": 993, "security": "ssl", "auth": "senha",
              "color": "#6001D2", "help": "Gere uma senha de app em Segurança da conta.",
              "link": "https://login.yahoo.com/account/security"},
    "icloud": {"name": "iCloud", "host": "imap.mail.me.com", "port": 993, "security": "ssl", "auth": "senha",
               "color": "#3693F3", "help": "Gere uma senha específica de app no site do Apple ID.",
               "link": "https://account.apple.com/account/manage"},
    "imap": {"name": "Outro (IMAP)", "host": "", "port": 993, "security": "ssl", "auth": "senha", "color": "#8C85FF",
             "help": "Servidor IMAP do seu provedor (veja na ajuda dele). Prefira senha de app quando existir.",
             "link": ""},
}

MS_TENANT = "common"
MS_SCOPE = "https://outlook.office.com/IMAP.AccessAsUser.All offline_access"


def _bd():
    import bomdia  # criptografia DPAPI mora la

    return bomdia


# ---------------------------------------------------------------- contas
def accounts(settings: dict) -> list[dict]:
    accs = list(settings.get("email_accounts") or [])
    legacy = settings.get("imap") or {}
    if legacy.get("host") and not any(a.get("legacy") for a in accs):  # conta antiga (painel) continua valendo
        prov = next((k for k, p in PROVIDERS.items() if p["host"] == legacy["host"]), "imap")
        accs.append({"id": "legacy", "legacy": True, "provider": prov, "user": legacy.get("user", ""),
                     "host": legacy["host"], "port": int(legacy.get("port") or 993), "security": "ssl",
                     "auth": "senha", "secret": legacy.get("secret", "")})
    return accs


def public(acc: dict) -> dict:
    """O que o app pode ver (nunca a senha)."""
    p = PROVIDERS.get(acc.get("provider"), PROVIDERS["imap"])
    return {"id": acc["id"], "provider": acc.get("provider"), "name": p["name"], "color": p["color"],
            "user": acc.get("user", ""), "host": acc.get("host", ""), "auth": acc.get("auth", "senha"),
            "ready": bool(acc.get("secret") or (acc.get("oauth") or {}).get("refresh")),
            "last_ok": acc.get("last_ok"), "last_error": acc.get("last_error", "")}


def make_account(provider: str, user: str, password: str = "", host: str = "", port: int = 0,
                 security: str = "", client_id: str = "") -> dict:
    p = PROVIDERS.get(provider, PROVIDERS["imap"])
    acc = {"id": uuid.uuid4().hex[:10], "provider": provider, "user": user.strip(),
           "host": (host or p["host"]).strip(), "port": int(port or p["port"]),
           "security": security or p["security"], "auth": p["auth"]}
    if password:
        acc["secret"] = _bd().protect(password)
    if client_id:
        acc["oauth"] = {"client_id": client_id.strip()}
    return acc


# ---------------------------------------------------------------- Microsoft (OAuth por codigo de dispositivo)
def _post(url: str, data: dict) -> dict:
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return json.load(e)
        except Exception:
            return {"error": f"HTTP {e.code}"}


def ms_device_start(client_id: str) -> dict:
    """Pede um codigo: voce abre microsoft.com/devicelogin, digita o codigo e entra na sua conta."""
    return _post(f"https://login.microsoftonline.com/{MS_TENANT}/oauth2/v2.0/devicecode",
                 {"client_id": client_id, "scope": MS_SCOPE})


def ms_device_poll(client_id: str, device_code: str) -> dict:
    return _post(f"https://login.microsoftonline.com/{MS_TENANT}/oauth2/v2.0/token",
                 {"grant_type": "urn:ietf:params:oauth:grant-type:device_code", "client_id": client_id,
                  "device_code": device_code})


def _ms_access_token(acc: dict) -> str:
    o = acc.get("oauth") or {}
    if o.get("access") and o.get("exp", 0) > time.time() + 60:
        return _bd().unprotect(o["access"])
    r = _post(f"https://login.microsoftonline.com/{MS_TENANT}/oauth2/v2.0/token",
              {"grant_type": "refresh_token", "client_id": o["client_id"], "scope": MS_SCOPE,
               "refresh_token": _bd().unprotect(o["refresh"])})
    if "access_token" not in r:
        raise RuntimeError(r.get("error_description") or r.get("error") or "login da Microsoft expirou")
    o["access"] = _bd().protect(r["access_token"])
    o["exp"] = time.time() + int(r.get("expires_in", 3600))
    if r.get("refresh_token"):
        o["refresh"] = _bd().protect(r["refresh_token"])
    acc["oauth"] = o
    return r["access_token"]


def store_ms_tokens(acc: dict, tok: dict) -> None:
    o = acc.setdefault("oauth", {})
    o["refresh"] = _bd().protect(tok["refresh_token"])
    o["access"] = _bd().protect(tok["access_token"])
    o["exp"] = time.time() + int(tok.get("expires_in", 3600))


# ---------------------------------------------------------------- IMAP
def connect(acc: dict) -> imaplib.IMAP4:
    host, port = acc["host"], int(acc.get("port") or 993)
    if acc.get("security") == "starttls":
        box = imaplib.IMAP4(host, port, timeout=25)
        box.starttls()
    else:
        box = imaplib.IMAP4_SSL(host, port, timeout=25)
    if acc.get("auth") == "oauth":
        token = _ms_access_token(acc)
        box.authenticate("XOAUTH2", lambda _: f"user={acc['user']}\x01auth=Bearer {token}\x01\x01".encode())
    else:
        box.login(acc["user"], _bd().unprotect(acc["secret"]))
    return box


def test(acc: dict) -> dict:
    try:
        box = connect(acc)
        box.select("INBOX", readonly=True)
        box.logout()
        acc["last_ok"], acc["last_error"] = time.time(), ""
        return {"ok": True, "msg": "Conectado. Só leitura: nada é marcado como lido."}
    except Exception as e:
        acc["last_error"] = f"{type(e).__name__}: {e}"[:200]
        hint = {"oauth": "Refaça o login da Microsoft.", "senha": "Confira o usuário e a senha de app."}.get(
            acc.get("auth"), "")
        return {"ok": False, "msg": f"Não conectou ({type(e).__name__}). {hint}".strip()}


# ---------------------------------------------------------------- outras coisas para sincronizar
def cloud_folders() -> list[tuple[str, Path]]:
    """Pastas sincronizadas que existem neste PC (OneDrive, Google Drive, Dropbox, iCloud)."""
    found = []
    for name, path in (("OneDrive", os.environ.get("OneDrive") or HOME / "OneDrive"),
                       ("OneDrive (trabalho)", os.environ.get("OneDriveCommercial") or ""),
                       ("Google Drive", "G:\\Meu Drive"), ("Google Drive", "G:\\My Drive"),
                       ("Dropbox", HOME / "Dropbox"), ("iCloud Drive", HOME / "iCloudDrive")):
        p = Path(path) if path else None
        if p and p.exists() and not any(f[1] == p for f in found):
            found.append((name, p))
    return found


def changed_files(root: Path, since: float, limit: int = 20000) -> list[Path]:
    """Arquivos alterados desde 'since' (varredura limitada; pula pastas de sistema e ocultas)."""
    out, seen = [], 0
    stack = [root]
    while stack and seen < limit:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    seen += 1
                    if e.name.startswith((".", "~$")) or e.name in ("node_modules", "AppData", "$RECYCLE.BIN"):
                        continue
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(Path(e.path))
                        elif e.stat(follow_symlinks=False).st_mtime >= since:
                            out.append(Path(e.path))
                    except OSError:
                        continue
        except OSError:
            continue
    return out
