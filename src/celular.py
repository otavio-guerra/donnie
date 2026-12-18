"""Falar com o Donnie pelo celular (mesmo Wi-Fi): uma paginazinha de conversa servida pelo proprio Donnie.

Seguranca (desligado por padrao):
- so liga se voce ligar nos Ajustes; o endereco carrega um token secreto (o QR). Sem token, nada responde;
- so aceita conexoes de enderecos de rede local (192.168.x, 10.x, 172.16-31.x); escuta so no IP do Wi-Fi do PC;
- no maximo 30 pedidos por minuto e 1000 caracteres por pedido;
- o pedido passa pelo mesmo cerebro, permissoes e travas do app (acoes de risco ainda pedem "sim");
- e HTTP simples: quem estiver na mesma rede consegue ler o trafego. Use em Wi-Fi de casa, nao em rede publica.
"""

from __future__ import annotations

import base64
import hmac
import io
import ipaddress
import json
import logging
import secrets
import socket
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

log = logging.getLogger("jarvis_voz.celular")
PORT = 8787
MAX_CHARS = 1000
MAX_PER_MIN = 30

PAGE = """<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><title>Donnie</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#000;color:#f2f2f2;font:17px/1.4 -apple-system,system-ui,sans-serif;display:flex;flex-direction:column;height:100dvh}
header{padding:14px 18px;font-weight:600;border-bottom:1px solid #ffffff18}
#log{flex:1;overflow-y:auto;padding:14px;display:flex;flex-direction:column;gap:10px}
.b{max-width:85%;padding:10px 14px;border-radius:18px;white-space:pre-wrap;word-wrap:break-word}
.eu{align-self:flex-end;background:#e8e4da;color:#111}.ele{align-self:flex-start;background:#1c1c1e}
form{display:flex;gap:8px;padding:10px 12px calc(10px + env(safe-area-inset-bottom));border-top:1px solid #ffffff18}
input{flex:1;font:inherit;padding:12px 14px;border-radius:22px;border:1px solid #ffffff30;background:#111;color:#fff;min-width:0}
button{font:inherit;font-weight:600;padding:0 18px;border:0;border-radius:22px;background:#e8e4da;color:#111}button:disabled{opacity:.5}
</style></head><body><header>Donnie</header><div id="log"></div>
<form id="f"><input id="t" autocomplete="off" placeholder="Fale ou escreva (use o microfone do teclado)" maxlength="1000"><button id="s">Enviar</button></form>
<script>
const T=new URLSearchParams(location.search).get("t")||"",L=document.getElementById("log"),I=document.getElementById("t"),S=document.getElementById("s");
const add=(c,x)=>{const d=document.createElement("div");d.className="b "+c;d.textContent=x;L.append(d);L.scrollTop=L.scrollHeight;return d};
add("ele","Oi! Pode falar comigo por aqui.");
document.getElementById("f").onsubmit=async e=>{e.preventDefault();const x=I.value.trim();if(!x)return;I.value="";add("eu",x);S.disabled=true;
const w=add("ele","...");try{const r=await fetch("/falar",{method:"POST",headers:{"X-Token":T,"Content-Type":"application/json"},body:JSON.stringify({texto:x})});
const j=await r.json();w.textContent=r.ok?(j.resposta||"(sem resposta)"):(j.erro||"Algo deu errado.")}catch(err){w.textContent="Nao consegui falar com o PC. Ele esta ligado e na mesma rede?"}
S.disabled=false;I.focus()};
</script></body></html>"""


def lan_ip() -> str | None:
    """O IP do PC na rede local (o da saida para a internet), ou None se nao ha rede."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # nao envia nada: so descobre qual placa sairia
        ip = s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()
    return ip if ipaddress.ip_address(ip).is_private and not ip.startswith("127.") else None


def new_token() -> str:
    return secrets.token_urlsafe(24)


def qr_data_url(text: str) -> str:
    import qrcode

    img = qrcode.make(text, box_size=6, border=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


class Servidor:
    def __init__(self, ask, get_token) -> None:
        """ask(texto) -> resposta; get_token() -> token atual (lido a cada pedido: trocar o token vale na hora)."""
        self.ask, self.get_token = ask, get_token
        self._srv: ThreadingHTTPServer | None = None
        self._hits: deque[float] = deque()
        self.ip: str | None = None

    @property
    def running(self) -> bool:
        return self._srv is not None

    def url(self) -> str | None:
        return f"http://{self.ip}:{PORT}/?t={self.get_token()}" if self.running and self.ip else None

    def start(self) -> bool:
        if self._srv:
            return True
        self.ip = lan_ip()
        if not self.ip:
            log.warning("celular: sem rede local; nao liguei")
            return False
        me = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a) -> None:  # nada de linha por pedido no console
                pass

            def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8") -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def _json(self, code: int, obj: dict) -> None:
                self._send(code, json.dumps(obj, ensure_ascii=False).encode())

            def _allowed(self, token: str) -> bool:
                try:
                    ok_ip = ipaddress.ip_address(self.client_address[0]).is_private
                except ValueError:
                    ok_ip = False
                real = me.get_token() or ""
                return bool(ok_ip and real and hmac.compare_digest(token.encode(), real.encode()))

            def do_GET(self) -> None:
                q = parse_qs(urlparse(self.path).query)
                if urlparse(self.path).path != "/" or not self._allowed((q.get("t") or [""])[0]):
                    return self._send(404, b"", "text/plain")
                self._send(200, PAGE.encode(), "text/html; charset=utf-8")

            def do_POST(self) -> None:
                if urlparse(self.path).path != "/falar" or not self._allowed(self.headers.get("X-Token", "")):
                    return self._send(404, b"", "text/plain")
                now = time.monotonic()
                while me._hits and now - me._hits[0] > 60:
                    me._hits.popleft()
                if len(me._hits) >= MAX_PER_MIN:
                    return self._json(429, {"erro": "Calma: muitos pedidos seguidos. Tente de novo em um minuto."})
                me._hits.append(now)
                try:
                    n = min(int(self.headers.get("Content-Length") or 0), 4096)
                    texto = str(json.loads(self.rfile.read(n) or b"{}").get("texto") or "").strip()[:MAX_CHARS]
                except (ValueError, OSError):
                    return self._json(400, {"erro": "Pedido invalido."})
                if not texto:
                    return self._json(400, {"erro": "Escreva alguma coisa."})
                log.info("celular: pedido de %s", self.client_address[0])
                try:
                    self._json(200, {"resposta": me.ask(texto)})
                except Exception:
                    log.exception("celular")
                    self._json(500, {"erro": "O Donnie travou nesse pedido."})

        try:
            self._srv = ThreadingHTTPServer((self.ip, PORT), H)
        except OSError as e:
            log.warning("celular: porta %s indisponivel (%s)", PORT, e)
            self._srv = None
            return False
        threading.Thread(target=self._srv.serve_forever, name="celular", daemon=True).start()
        log.info("celular: ligado em %s:%s", self.ip, PORT)
        return True

    def stop(self) -> None:
        if self._srv:
            self._srv.shutdown()
            self._srv.server_close()
            self._srv = None
            log.info("celular: desligado")
