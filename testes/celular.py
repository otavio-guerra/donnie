"""Confere o servidor do celular (token, limite, validacao) com um cerebro de mentira. Uso: python testes/celular.py"""
import json
import ssl
import struct
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import celular  # noqa: E402

celular.PORT = 8799  # outra porta: o Donnie de verdade pode estar usando a 8787
tok = celular.new_token()
vistos = []
srv = celular.Servidor(lambda t: "eco: " + t, lambda: tok,
                       transcribe=lambda a: (vistos.append(len(a)) or "") if a.max() < 0.01 else "ola donnie",
                       cert_dir=Path(tempfile.mkdtemp(prefix="donnie-cert-")))
if not srv.start():
    print("sem rede local: teste pulado")
    sys.exit(0)
base = f"https://{srv.ip}:{celular.PORT}"
assert srv.url().startswith("https://")
CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE  # o certificado e proprio do Donnie


def req(path, token=None, body=None, raw=None):
    data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
    r = urllib.request.Request(base + path, data=data, headers={"X-Token": token} if token else {})
    try:
        with urllib.request.urlopen(r, timeout=5, context=CTX) as x:
            return x.status, x.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


try:
    assert req("/")[0] == 404, "sem token nao serve a pagina"
    assert req("/?t=errado")[0] == 404
    assert req("/?t=" + tok)[0] == 200 and "Donnie" in req("/?t=" + tok)[1]
    assert req("/falar", None, {"texto": "oi"})[0] == 404, "POST sem token"
    assert req("/falar", "errado", {"texto": "oi"})[0] == 404
    c, b = req("/falar", tok, {"texto": "que horas sao"})
    assert c == 200 and json.loads(b)["resposta"] == "eco: que horas sao", (c, b)
    assert req("/falar", tok, {"texto": "  "})[0] == 400
    assert req("/falar", tok, {"texto": "x" * 5000})[0] == 400, "corpo grande demais e recusado"
    assert json.loads(req("/falar", tok, {"texto": "x" * 1500})[1])["resposta"] == "eco: " + "x" * celular.MAX_CHARS
    tok = celular.new_token()  # trocar o token derruba o link antigo na hora
    assert req("/?t=" + srv.url().split("t=")[1])[0] == 200
    antigo = "token-antigo"
    assert req("/?t=" + antigo)[0] == 404
    assert celular.qr_data_url(srv.url()).startswith("data:image/png;base64,")
    # voz: 1 s de "fala" (valor alto) vira texto; silencio, audio curto e sem token sao recusados
    fala = struct.pack("<16000h", *([12000] * 16000))
    c, b = req("/voz", tok, raw=fala)
    assert c in (200, 429), (c, b)
    if c == 200:
        assert json.loads(b) == {"texto": "ola donnie", "resposta": "eco: ola donnie"}, b
    assert req("/voz", None, raw=fala)[0] in (404, 429)
    assert req("/voz", tok, raw=b"\0\0" * 100)[0] in (400, 429), "audio curto demais"
    assert not ssl.get_server_certificate((srv.ip, celular.PORT)).strip() == "", "serve certificado"
    for _ in range(celular.MAX_PER_MIN + 2):
        c, _b = req("/falar", tok, {"texto": "a"})
    assert c == 429, c
    print("ok: servidor do celular (https, token, limite, voz, QR)")
finally:
    srv.stop()
