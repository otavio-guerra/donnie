"""Falar com o Donnie pelo celular (mesmo Wi-Fi): uma paginazinha de conversa servida pelo proprio Donnie.

Seguranca (desligado por padrao):
- so liga se voce ligar nos Ajustes; o endereco carrega um token secreto (o QR). Sem token, nada responde;
- so aceita conexoes de enderecos de rede local (192.168.x, 10.x, 172.16-31.x); escuta so no IP do Wi-Fi do PC;
- no maximo 30 pedidos por minuto e 1000 caracteres por pedido;
- o pedido passa pelo mesmo cerebro, permissoes e travas do app (acoes de risco ainda pedem "sim");
- a conexao e HTTPS com um certificado criado pelo proprio Donnie (so assim o iPhone e o Android liberam o
  microfone). O celular avisa uma vez que o certificado nao e de uma empresa: e esperado; a conversa fica
  criptografada. Use em Wi-Fi de casa, nao em rede publica.
- voz: o celular grava, manda o audio para o PC e o PC transcreve (Parakeet, local). Nada vai para a nuvem
  nesse passo e o audio so existe em memoria.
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
import ssl
import threading
import time
import datetime as dt
from collections import deque
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

log = logging.getLogger("jarvis_voz.celular")
PORT = 8787
MAX_CHARS = 1000
MAX_PER_MIN = 30
MAX_AUDIO_S = 30
SR = 16000
MAX_AUDIO_BYTES = MAX_AUDIO_S * SR * 2 + 4096

PAGE = """<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><title>Donnie</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#000;color:#f2f2f2;font:17px/1.4 -apple-system,system-ui,sans-serif;display:flex;flex-direction:column;height:100dvh}
header{padding:14px 18px;font-weight:600;border-bottom:1px solid #ffffff18}
#aviso{display:none;margin:10px 14px 0;padding:10px 14px;border-radius:14px;background:#2a2218;color:#f0d9a8;font-size:14.5px}
#log{flex:1;overflow-y:auto;padding:14px;display:flex;flex-direction:column;gap:10px}
.b{max-width:85%;padding:10px 14px;border-radius:18px;white-space:pre-wrap;word-wrap:break-word}
.eu{align-self:flex-end;background:#e8e4da;color:#111}.ele{align-self:flex-start;background:#1c1c1e}
form{display:flex;gap:8px;padding:10px 12px calc(10px + env(safe-area-inset-bottom));border-top:1px solid #ffffff18;align-items:center}
input{flex:1;font:inherit;padding:12px 14px;border-radius:22px;border:1px solid #ffffff30;background:#111;color:#fff;min-width:0}
button{font:inherit;font-weight:600;height:44px;padding:0 18px;border:0;border-radius:22px;background:#e8e4da;color:#111}button:disabled{opacity:.5}
#mic{width:44px;padding:0;display:grid;place-items:center;background:#1c1c1e;color:#f2f2f2;border:1px solid #ffffff30}
#mic.on{background:#e8e4da;color:#111;animation:p 1.1s ease-in-out infinite}
@keyframes p{50%{transform:scale(1.08)}}@media(prefers-reduced-motion:reduce){#mic.on{animation:none}}
</style></head><body><header>Donnie</header><div id="aviso" role="status"></div><div id="log" aria-live="polite"></div>
<form id="f"><button type="button" id="mic" aria-label="Falar com o Donnie" title="Falar">
<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg></button>
<input id="t" autocomplete="off" placeholder="Escreva ou toque no microfone" maxlength="1000"><button id="s">Enviar</button></form>
<script>
const T=new URLSearchParams(location.search).get("t")||"",L=document.getElementById("log"),I=document.getElementById("t"),S=document.getElementById("s"),M=document.getElementById("mic"),A=document.getElementById("aviso");
const add=(c,x)=>{const d=document.createElement("div");d.className="b "+c;d.textContent=x;L.append(d);L.scrollTop=L.scrollHeight;return d};
const aviso=x=>{A.textContent=x;A.style.display=x?"block":"none"};
const ios=/iPad|iPhone|iPod/.test(navigator.userAgent)||(navigator.platform==="MacIntel"&&navigator.maxTouchPoints>1);
const COMO=ios?"No iPhone: Ajustes > Safari > Microfone > Perguntar (ou Permitir). Depois volte aqui e toque no microfone de novo."
  :"No Android: toque no cadeado ao lado do endereco > Permissoes > Microfone > Permitir, e recarregue a pagina.";
add("ele","Oi! Pode falar comigo por aqui.");
const Ctx=window.AudioContext||window.webkitAudioContext;
const podeGravar=window.isSecureContext&&navigator.mediaDevices&&navigator.mediaDevices.getUserMedia&&Ctx;
if(!podeGravar){M.disabled=true;aviso(window.isSecureContext?"Este navegador nao deixa usar o microfone. Escreva por aqui.":"O microfone precisa de conexao segura (https). Abra o link do QR de novo e aceite o aviso do certificado.")}
else if(navigator.permissions&&navigator.permissions.query){navigator.permissions.query({name:"microphone"}).then(p=>{const f=()=>aviso(p.state==="denied"?"O microfone esta bloqueado para este site. "+COMO:"");f();p.onchange=f}).catch(()=>{})}
async function enviar(url,corpo,tipo,eu){const w=add("ele","...");S.disabled=true;
try{const r=await fetch(url,{method:"POST",headers:{"X-Token":T,"Content-Type":tipo},body:corpo});const j=await r.json();
if(!r.ok){w.textContent=j.erro||"Algo deu errado."}else{if(j.texto&&eu)eu.textContent=j.texto;w.textContent=j.resposta||"(sem resposta)"}}
catch(e){w.textContent="Nao consegui falar com o PC. Ele esta ligado e na mesma rede?"}S.disabled=false}
document.getElementById("f").onsubmit=e=>{e.preventDefault();const x=I.value.trim();if(!x)return;I.value="";add("eu",x);enviar("/falar",JSON.stringify({texto:x}),"application/json")};
let gr=null;
function baixa(buf,de){const r=de/16000,n=Math.floor(buf.length/r),o=new Int16Array(n);
for(let i=0;i<n;i++){const a=Math.floor(i*r),b=Math.min(buf.length,Math.floor((i+1)*r));let s=0;for(let j=a;j<b;j++)s+=buf[j];const v=Math.max(-1,Math.min(1,s/Math.max(1,b-a)));o[i]=v<0?v*32768:v*32767}return o}
async function comeca(){
let stream;try{stream=await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:true,noiseSuppression:true}})}
catch(e){const n=e&&e.name;aviso(n==="NotAllowedError"||n==="SecurityError"?"Sem permissao para o microfone. "+COMO:n==="NotFoundError"?"Nenhum microfone encontrado neste aparelho.":n==="NotReadableError"?"Outro app esta usando o microfone. Feche-o e tente de novo.":"Nao consegui abrir o microfone ("+(n||"erro")+").");return}
aviso("");const ctx=new Ctx();if(ctx.state==="suspended")await ctx.resume();
const src=ctx.createMediaStreamSource(stream),proc=ctx.createScriptProcessor(4096,1,1),mudo=ctx.createGain();mudo.gain.value=0;const partes=[];
proc.onaudioprocess=ev=>partes.push(new Float32Array(ev.inputBuffer.getChannelData(0)));
src.connect(proc);proc.connect(mudo);mudo.connect(ctx.destination);
const t0=Date.now(),lim=setTimeout(()=>termina(),30000);
gr={termina};M.classList.add("on");M.setAttribute("aria-label","Parar e enviar");
function termina(){if(!gr)return;clearTimeout(lim);gr=null;M.classList.remove("on");M.setAttribute("aria-label","Falar com o Donnie");
proc.disconnect();src.disconnect();stream.getTracks().forEach(t=>t.stop());const de=ctx.sampleRate;ctx.close();
const n=partes.reduce((a,p)=>a+p.length,0),tudo=new Float32Array(n);let k=0;for(const p of partes){tudo.set(p,k);k+=p.length}
if(Date.now()-t0<500||n<de*0.4){aviso("Foi curto demais. Toque no microfone, fale e toque de novo.");return}
const pcm=baixa(tudo,de);const eu=add("eu","(voz)");enviar("/voz",pcm.buffer,"application/octet-stream",eu)}}
M.onclick=()=>{if(gr)gr.termina();else comeca()};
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


def ensure_cert(folder: Path, ip: str) -> tuple[Path, Path]:
    """Certificado proprio (valido para o IP do PC na rede). Refaz se o IP mudou ou se vence em menos de 30 dias."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    folder.mkdir(parents=True, exist_ok=True)
    cert_f, key_f = folder / "cert.pem", folder / "key.pem"
    now = dt.datetime.now(dt.timezone.utc)
    if cert_f.exists() and key_f.exists():
        try:
            c = x509.load_pem_x509_certificate(cert_f.read_bytes())
            ips = c.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.IPAddress)
            if ipaddress.ip_address(ip) in ips and c.not_valid_after_utc - now > dt.timedelta(days=30):
                return cert_f, key_f
        except Exception:
            pass
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Donnie (celular)")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(days=1))
            .not_valid_after(now + dt.timedelta(days=365))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(ip)), x509.DNSName("localhost")]), False)
            .sign(key, hashes.SHA256()))
    key_f.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    cert_f.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return cert_f, key_f


def qr_data_url(text: str) -> str:
    import qrcode

    img = qrcode.make(text, box_size=6, border=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


class Servidor:
    def __init__(self, ask, get_token, transcribe=None, cert_dir: Path | None = None) -> None:
        """ask(texto) -> resposta; get_token() -> token atual (lido a cada pedido: trocar o token vale na hora);
        transcribe(audio float32 16 kHz) -> texto (None desliga a voz)."""
        self.ask, self.get_token, self.transcribe = ask, get_token, transcribe
        self.cert_dir = cert_dir or Path(".")
        self._srv: ThreadingHTTPServer | None = None
        self._hits: deque[float] = deque()
        self.ip: str | None = None

    @property
    def running(self) -> bool:
        return self._srv is not None

    def url(self) -> str | None:
        return f"https://{self.ip}:{PORT}/?t={self.get_token()}" if self.running and self.ip else None

    def start(self) -> bool:
        if self._srv:
            return True
        self.ip = lan_ip()
        if not self.ip:
            log.warning("celular: sem rede local; nao liguei")
            return False
        me = self
        cert_f, key_f = ensure_cert(self.cert_dir, self.ip)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(str(cert_f), str(key_f))

        class TLS(ThreadingHTTPServer):
            daemon_threads = True
            allow_reuse_address = False  # no Windows isso deixaria outro programa dividir a porta

            def process_request_thread(self, request, client_address) -> None:
                try:  # o aperto de mao TLS roda na thread do pedido: um celular lento nao trava os outros
                    request.settimeout(10)
                    request = ctx.wrap_socket(request, server_side=True)
                except (ssl.SSLError, OSError):  # celular que desistiu do aviso do certificado
                    self.shutdown_request(request)
                    return
                super().process_request_thread(request, client_address)

        class H(BaseHTTPRequestHandler):
            timeout = 60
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

            def _limite(self) -> bool:
                now = time.monotonic()
                while me._hits and now - me._hits[0] > 60:
                    me._hits.popleft()
                if len(me._hits) >= MAX_PER_MIN:
                    self._json(429, {"erro": "Calma: muitos pedidos seguidos. Tente de novo em um minuto."})
                    return True
                me._hits.append(now)
                return False

            def _voz(self) -> None:
                import numpy as np

                if me.transcribe is None:
                    return self._json(501, {"erro": "A voz pelo celular nao esta ligada neste Donnie."})
                n = int(self.headers.get("Content-Length") or 0)
                if n < SR // 2 or n > MAX_AUDIO_BYTES or n % 2:
                    return self._json(400, {"erro": f"Audio invalido (de meio segundo a {MAX_AUDIO_S} s)."})
                audio = np.frombuffer(self.rfile.read(n), dtype="<i2").astype(np.float32) / 32768.0
                log.info("celular: audio de %.1f s de %s", len(audio) / SR, self.client_address[0])
                try:
                    texto = (me.transcribe(audio) or "").strip()[:MAX_CHARS]
                    if not texto:
                        return self._json(422, {"erro": "Nao entendi. Fale mais perto do microfone e tente de novo."})
                    self._json(200, {"texto": texto, "resposta": me.ask(texto)})
                except Exception:
                    log.exception("celular (voz)")
                    self._json(500, {"erro": "O Donnie travou nesse pedido."})

            def do_POST(self) -> None:
                path = urlparse(self.path).path
                if path not in ("/falar", "/voz") or not self._allowed(self.headers.get("X-Token", "")):
                    return self._send(404, b"", "text/plain")
                if self._limite():
                    return
                if path == "/voz":
                    return self._voz()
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
            self._srv = TLS((self.ip, PORT), H)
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
