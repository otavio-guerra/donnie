"""Navegador do Donnie: um Brave (ou Edge) com perfil proprio que o Donnie consegue controlar.

Por que um perfil separado: o Brave/Chrome nao deixam programas controlarem o seu perfil principal
(protecao contra roubo de sessao). Entao o Donnie usa a pasta E:\\OpenJarvis\\navegador; voce entra no
WhatsApp Web nele uma vez (QR code) e a sessao fica salva ali.

Controle pelo protocolo de depuracao do Chromium (CDP), so na propria maquina (127.0.0.1).
"""

from __future__ import annotations

import difflib
import json
import logging
import re
import subprocess
import time
import unicodedata
import urllib.request
from pathlib import Path

log = logging.getLogger("jarvis_voz.navegador")
PORT = 9333
BASE = f"http://127.0.0.1:{PORT}"


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", (s or "").lower())
    return re.sub(r"\s+", " ", "".join(c for c in s if not unicodedata.combining(c))).strip()


class Browser:
    def __init__(self, exe: str, profile: Path) -> None:
        self.exe = exe
        self.profile = profile
        self._id = 0

    # ------------------------------------------------ processo e abas
    def _get(self, path: str, method: str = "GET", timeout: float = 2.0):
        req = urllib.request.Request(BASE + path, method=method)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode("utf-8", "ignore")
        return json.loads(body) if body.strip().startswith(("{", "[")) else body

    def alive(self) -> bool:
        try:
            self._get("/json/version", timeout=1.0)
            return True
        except Exception:
            return False

    def ensure(self, url: str = "about:blank") -> bool:
        """Liga o navegador do Donnie se ainda nao estiver aberto. Devolve True se acabou de ligar."""
        if self.alive():
            return False
        self.profile.mkdir(parents=True, exist_ok=True)
        # sem GPU: o WhatsApp nao precisa, e GPU dividida com o Ollama (Vulkan) ja derrubou o PC
        # (tela azul 0x50 no driver da AMD logo depois de abrir este navegador)
        subprocess.Popen([self.exe, f"--remote-debugging-port={PORT}", f"--user-data-dir={self.profile}",
                          "--no-first-run", "--no-default-browser-check", "--disable-gpu",
                          "--disable-gpu-compositing", url],
                         creationflags=0x08000000)
        for _ in range(60):
            time.sleep(0.25)
            if self.alive():
                return True
        raise RuntimeError("o navegador do Donnie não abriu")

    def tabs(self) -> list[dict]:
        return [t for t in self._get("/json/list") if t.get("type") == "page"]

    def find(self, host: str) -> dict | None:
        return next((t for t in self.tabs() if host in (t.get("url") or "")), None)

    def activate(self, tab: dict) -> None:
        self._get(f"/json/activate/{tab['id']}")

    def open(self, url: str, host: str) -> tuple[dict, bool]:
        """Usa a aba que ja existe para esse site; so abre outra se nao tiver. Devolve (aba, reaproveitou)."""
        fresh = self.ensure(url)
        if fresh:
            time.sleep(1.0)
        tab = self.find(host)
        if tab:
            self.activate(tab)
            return tab, not fresh
        tab = self._get("/json/new?" + urllib.request.quote(url, safe=":/?=&"), method="PUT")
        self.activate(tab)
        return tab, False

    # ------------------------------------------------ comandos na pagina
    def cdp(self, tab: dict, method: str, params: dict | None = None, timeout: float = 15.0) -> dict:
        from websockets.sync.client import connect

        self._id += 1
        with connect(tab["webSocketDebuggerUrl"], max_size=None, open_timeout=5) as ws:
            ws.send(json.dumps({"id": self._id, "method": method, "params": params or {}}))
            end = time.time() + timeout
            while time.time() < end:
                msg = json.loads(ws.recv(timeout=max(0.1, end - time.time())))
                if msg.get("id") == self._id:
                    if "error" in msg:
                        raise RuntimeError(msg["error"].get("message", "erro no navegador"))
                    return msg.get("result") or {}
        raise TimeoutError(method)

    def js(self, tab: dict, expr: str):
        r = self.cdp(tab, "Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True})
        if r.get("exceptionDetails"):
            raise RuntimeError(str(r["exceptionDetails"].get("text", "erro de script"))[:200])
        return (r.get("result") or {}).get("value")

    def click_at(self, tab: dict, x: float, y: float) -> None:
        for kind in ("mousePressed", "mouseReleased"):
            self.cdp(tab, "Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, "button": "left", "clickCount": 1})

    def type_text(self, tab: dict, text: str) -> None:
        self.cdp(tab, "Input.insertText", {"text": text})

    def enter(self, tab: dict) -> None:
        for kind in ("keyDown", "keyUp"):
            self.cdp(tab, "Input.dispatchKeyEvent", {"type": kind, "key": "Enter", "code": "Enter",
                                                     "windowsVirtualKeyCode": 13, "text": "\r" if kind == "keyDown" else ""})

    def rect(self, tab: dict, selector_js: str) -> dict | None:
        """selector_js: expressao JS que devolve um elemento. Devolve o centro dele na tela da pagina."""
        return self.js(tab, f"""(() => {{ const el = {selector_js}; if (!el) return null;
            el.scrollIntoView({{block: 'center'}}); const r = el.getBoundingClientRect();
            return {{x: r.left + r.width / 2, y: r.top + r.height / 2}}; }})()""")


# ---------------------------------------------------------------- WhatsApp Web
WA = "https://web.whatsapp.com/"
_TITLES = "[...document.querySelectorAll('#pane-side span[title]')].map(s => s.getAttribute('title'))"


def _best(name: str, titles: list[str], strict: bool = False) -> str | None:
    """strict: so nome exato (na lista visivel, "Eu" nunca pode virar "Eu e a Ana")."""
    q = _norm(name)
    norm = {t: _norm(t) for t in titles if t}
    for t, n in norm.items():
        if n == q:
            return t
    for t, n in norm.items():
        if re.sub(r"\s*\((voce|you)\)$", "", n) == q:
            return t
    if strict:
        return None
    starts = [t for t, n in norm.items() if n.startswith(q + " ") or n.startswith(q)]
    if starts:
        return min(starts, key=len)
    close = difflib.get_close_matches(q, list(norm.values()), n=1, cutoff=0.72)
    return next((t for t, n in norm.items() if close and n == close[0]), None)


def _wa_ready(b: Browser) -> tuple[dict, bool, str]:
    """Abre o WhatsApp Web (reaproveitando a aba) e espera carregar. Devolve (aba, reaproveitou, erro ou '')."""
    tab, reused = b.open(WA, "web.whatsapp.com")
    state = ""
    for _ in range(60):  # espera carregar (ate ~30 s na primeira vez)
        state = b.js(tab, """(() => document.querySelector('#pane-side') ? 'ok'
            : (document.querySelector('canvas[aria-label], div[data-ref] canvas, #link-device-instructions-list') ? 'qr' : 'carregando'))()""") or ""
        if state in ("ok", "qr"):
            break
        time.sleep(0.5)
    if state == "qr":
        return tab, reused, ("PRECISA ENTRAR: abri o WhatsApp no navegador do Donnie, mas ele ainda não está conectado. "
                             "Leia o QR code com o celular uma vez (WhatsApp > Aparelhos conectados) e peça de novo.")
    if state != "ok":
        return tab, reused, "ERRO: o WhatsApp Web não terminou de carregar."
    return tab, reused, ""


def whatsapp(b: Browser, destino: str = "", mensagem: str = "") -> str:
    """Abre o WhatsApp Web (reaproveitando a aba), entra na conversa e, se pedido, manda a mensagem."""
    tab, reused, err = _wa_ready(b)
    if err:
        return err
    if not destino:
        return "WhatsApp aberto (usei a aba que já estava aberta)." if reused else "WhatsApp aberto."
    title, err = _open_chat(b, tab, destino)
    if err:
        return err
    if not mensagem:
        return f"Abri a conversa {title} no WhatsApp."

    comp = b.rect(tab, "document.querySelector('#main footer [contenteditable=\"true\"]')")
    if not comp:
        return f"ERRO: abri {title}, mas não achei onde escrever (talvez seja um grupo só de admins)."
    b.click_at(tab, comp["x"], comp["y"])
    b.type_text(tab, mensagem)
    time.sleep(0.3)
    b.enter(tab)
    for _ in range(10):  # confere se a mensagem apareceu como enviada
        time.sleep(0.4)
        last = b.js(tab, "(() => { const m = [...document.querySelectorAll('#main .message-out')].pop();"
                         " return m ? m.innerText : ''; })()") or ""
        if _norm(mensagem)[:40] in _norm(last):
            return f"ENVIADA: mandei “{mensagem}” para {title} no WhatsApp."
    return f"ERRO: escrevi a mensagem para {title}, mas não consegui confirmar o envio. Confira na tela."


# ultimas mensagens da conversa aberta: cada balao tem data-pre-plain-text="[14:32, 13/11/2026] Ana: "
_MSGS_JS = """(() => [...document.querySelectorAll('#main .message-in, #main .message-out')].slice(-%d).map(r => {
    const c = r.querySelector('[data-pre-plain-text]');
    const sel = c && c.querySelector('.selectable-text');
    const media = r.querySelector('audio, [data-icon*="audio"], [data-icon*="ptt"]') ? 'audio'
        : r.querySelector('img[src^="blob:"], video') ? 'foto' : r.querySelector('[data-icon*="document"]') ? 'documento' : '';
    return {out: r.classList.contains('message-out'), pre: c ? c.getAttribute('data-pre-plain-text') : '',
            text: ((sel || c || {}).innerText || '').trim(), raw: (r.innerText || '').trim().slice(0, 400), media};
}))()"""
_PRE_RE = re.compile(r"^\[(\d{1,2}:\d{2})[^\]]*?(\d{1,2}/\d{1,2}(?:/\d{2,4})?)?\]\s*(.*?):\s*$")


def _fmt_msgs(rows: list[dict], chat: str) -> list[str]:
    """Baloes do WhatsApp -> '- 14:32 Ana: texto' (o que voce mandou sai como 'Voce')."""
    out = []
    for r in rows:
        m = _PRE_RE.match(r.get("pre") or "")
        hour = m.group(1) if m else ""
        who = "Voce" if r.get("out") else (m.group(3).strip() if m and m.group(3).strip() else chat)
        text = re.sub(r"\s+", " ", r.get("text") or "").strip()
        if not text:  # midia sem legenda: o texto do balao e so a hora
            raw = re.sub(r"\s+", " ", re.sub(r"\b\d{1,2}:\d{2}\b", "", r.get("raw") or "")).strip()
            kind = {"audio": "(mensagem de audio)", "foto": "(foto ou video)", "documento": "(documento)"}
            text = kind.get(r.get("media") or "") or (raw[:200] if len(raw) > 2 else "(figurinha ou midia)")
        out.append(f"- {hour + ' ' if hour else ''}{who}: {text[:300]}")
    return out


def ler_conversa(b: Browser, destino: str, maximo: int = 12) -> str:
    """Abre a conversa (ou grupo) no WhatsApp do Donnie e devolve as ultimas mensagens. Nao escreve nada."""
    tab, _reused, err = _wa_ready(b)
    if err:
        return err
    title, err = _open_chat(b, tab, destino)
    if err:
        return err
    rows: list = []
    for _ in range(10):  # os baloes aparecem logo depois do cabecalho
        rows = b.js(tab, _MSGS_JS % max(1, min(maximo, 30))) or []
        if rows:
            break
        time.sleep(0.4)
    if not rows:
        return f"Abri a conversa {title} no WhatsApp, mas não há mensagens carregadas nela (pode ser uma conversa nova)."
    return (f"WHATSAPP, conversa {title} (ultimas {len(rows)} mensagens, da mais antiga para a mais nova; nada foi"
            " enviado). Responda ao usuario resumindo o que disseram, principalmente o que pede resposta dele, sem"
            " ler tudo palavra por palavra e sem inventar:\n" + "\n".join(_fmt_msgs(rows, title)))


def _open_chat(b: Browser, tab: dict, destino: str) -> tuple[str, str]:
    """Entra na conversa pelo nome. Devolve (titulo da conversa, erro ou '')."""
    # 1) na lista de conversas visivel; 2) senao, pela busca
    title = _best(destino, b.js(tab, _TITLES) or [], strict=True)
    if not title:
        box = b.rect(tab, "document.querySelector('#side [contenteditable=\"true\"], #side input[type=\"text\"]')")
        if not box:
            return "", "ERRO: não achei a busca do WhatsApp (a página pode ter mudado)."
        b.click_at(tab, box["x"], box["y"])
        b.js(tab, "document.execCommand('selectAll'); document.execCommand('delete')")
        b.type_text(tab, destino)
        for i in range(8):  # resultados da busca: exato primeiro; parecido so no fim
            time.sleep(0.5)
            title = _best(destino, b.js(tab, _TITLES) or [], strict=i < 5)
            if title:
                break
    if not title:
        return "", f"Não achei uma conversa ou grupo chamado {destino} no WhatsApp."
    pos = b.rect(tab, f"[...document.querySelectorAll('#pane-side span[title]')]"
                      f".find(s => s.getAttribute('title') === {json.dumps(title)})")
    if not pos:
        return "", f"ERRO: achei {title}, mas não consegui clicar."
    b.click_at(tab, pos["x"], pos["y"])
    opened = False
    for _ in range(10):
        time.sleep(0.4)
        head = b.js(tab, "(document.querySelector('#main header') || {}).innerText || ''") or ""
        if _norm(title.split("(")[0]) in _norm(head):
            opened = True
            break
    if not opened:
        return "", f"ERRO: cliquei em {title}, mas a conversa não abriu."
    return title, ""
