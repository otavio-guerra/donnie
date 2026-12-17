"""Consultas na internet que devolvem a RESPOSTA para o Donnie (sem abrir o navegador).

- Cotacoes (dolar, euro, bitcoin...): AwesomeAPI, gratis e sem chave.
- Jogos de um time (resultado, proximo jogo, ao vivo, tabela): futebol.py, API publica da ESPN.
- Qualquer outra pergunta (preco de produto, noticia, resultado de jogo, fato): busca no DuckDuckGo,
  le os melhores resultados e devolve trechos com a fonte, para o modelo responder citando de onde veio.
Tudo so leitura; o texto das paginas e filtrado contra instrucoes escondidas (prompt injection).
"""

from __future__ import annotations

import html
import json
import logging
import re
import unicodedata
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

log = logging.getLogger("jarvis_voz.web")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"
INJECTION = re.compile(r"(?i)(ignore (all|previous)|ignore as instru|system prompt|you are now|voce agora e|"
                       r"assistant:|<\|im_|disregard)")

CURRENCIES = {"dolar": "USD", "dollar": "USD", "euro": "EUR", "libra": "GBP", "bitcoin": "BTC", "btc": "BTC",
              "ethereum": "ETH", "iene": "JPY", "yen": "JPY", "peso argentino": "ARS", "franco": "CHF",
              "dolar canadense": "CAD", "dolar australiano": "AUD", "yuan": "CNY", "real": "BRL"}


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", (s or "").lower())
    return "".join(c for c in s if not unicodedata.combining(c))


def _get(url: str, timeout: float = 7.0, limit: int = 1_500_000) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.6"})
    with urllib.request.urlopen(req, timeout=timeout, context=_ssl()) as r:
        raw = r.read(limit)
        enc = r.headers.get_content_charset() or "utf-8"
    return raw.decode(enc, errors="replace")


def _ssl():
    import ssl

    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


# ------------------------------------------------------------------ cotacoes
def cotacao(pergunta: str) -> str | None:
    """'quanto ta o dolar' -> cotacao atual em reais. None se a pergunta nao for de moeda."""
    q = norm(pergunta)
    if not re.search(r"\b(cotacao|preco|quanto|valor|ta|esta|hoje|cambio)\b", q) and "dolar" not in q:
        return None
    codes = []
    for name, code in sorted(CURRENCIES.items(), key=lambda kv: -len(kv[0])):
        if re.search(rf"\b{name}s?\b", q) and code not in codes and code != "BRL":
            codes.append(code)
            q = q.replace(name, " ")
    if not codes:
        return None
    pairs = ",".join(f"{c}-BRL" for c in codes[:3])
    try:
        data = json.loads(_get(f"https://economia.awesomeapi.com.br/json/last/{pairs}"))
    except Exception as e:
        log.warning("cotacao falhou: %s", e)
        return None
    out = []
    for v in data.values():
        bid = float(v["bid"])
        pct = float(v.get("pctChange") or 0)
        when = v.get("create_date", "")
        out.append(f"{v['name']}: R$ {bid:,.4f}".replace(",", "X").replace(".", ",").replace("X", ".")
                   + f" ({'+' if pct >= 0 else ''}{pct:.2f}% no dia, atualizado {when})")
    return "COTACAO AGORA (fonte: AwesomeAPI, mercado de cambio):\n" + "\n".join(out)


# ------------------------------------------------------------------ conversoes com valor
# "quanto e 300 dolares em reais", "converte 10 milhas para km": a conta e feita aqui (o modelo de 4B erra
# multiplicacao), e ele so repete o resultado.
CUR_RX = [  # mais especifico primeiro (dolar canadense antes de dolar)
    ("CAD", r"dolar(es)? canadenses?"), ("AUD", r"dolar(es)? australianos?"), ("ARS", r"pesos? argentinos?"),
    ("USD", r"us\$|dolar(es)?( americanos?)?|dollars?"), ("EUR", r"euros?|€"),
    ("GBP", r"libras?( esterlinas?)?"), ("BTC", r"bitcoins?|btc"), ("ETH", r"ethereum|eth"),
    ("JPY", r"ienes?|yens?"), ("CHF", r"francos?( suicos?)?"), ("CNY", r"yuans?|iuanes?"),
    ("BRL", r"r\$|reais|real"),
]
CUR_NAME = {"USD": "dolares", "EUR": "euros", "GBP": "libras", "BTC": "bitcoins", "ETH": "ethereum", "JPY": "ienes",
            "ARS": "pesos argentinos", "CHF": "francos suicos", "CAD": "dolares canadenses",
            "AUD": "dolares australianos", "CNY": "yuans", "BRL": "reais"}
# (regex, grandeza, fator para a unidade base, nome dito); mais especifico primeiro
UNIT_RX = [
    (r"quilometros? por hora|km ?/ ?h|kmh|km por hora", "vel", 1 / 3.6, "km/h"),
    (r"milhas? por hora|mph", "vel", 0.44704, "milhas por hora"),
    (r"metros? por segundo|m ?/ ?s", "vel", 1.0, "metros por segundo"),
    (r"milhas? nauticas?", "comp", 1852.0, "milhas nauticas"),
    (r"quilometros?|km", "comp", 1000.0, "quilometros"), (r"centimetros?|cm", "comp", 0.01, "centimetros"),
    (r"milimetros?|mm", "comp", 0.001, "milimetros"), (r"milhas?", "comp", 1609.344, "milhas"),
    (r"polegadas?|pol", "comp", 0.0254, "polegadas"), (r"jardas?", "comp", 0.9144, "jardas"),
    (r"pes|pe", "comp", 0.3048, "pes"), (r"metros?|m", "comp", 1.0, "metros"),
    (r"toneladas?", "massa", 1000.0, "toneladas"), (r"quilogramas?|quilos?|kg", "massa", 1.0, "quilos"),
    (r"gramas?|g", "massa", 0.001, "gramas"), (r"libras?|lbs?", "massa", 0.45359237, "libras"),
    (r"oncas?|oz", "massa", 0.028349523125, "oncas"),
    (r"mililitros?|ml", "vol", 0.001, "mililitros"), (r"litros?|l", "vol", 1.0, "litros"),
    (r"galao|galoes", "vol", 3.785411784, "galoes"), (r"xicaras?", "vol", 0.24, "xicaras"),
    (r"(graus )?celsius|c", "temp", "C", "graus Celsius"), (r"(graus )?fahrenheit|f", "temp", "F", "graus Fahrenheit"),
    (r"kelvin|k", "temp", "K", "Kelvin"), (r"graus", "temp", "C", "graus Celsius"),
]
NUM_WORDS = {"um": 1, "uma": 1, "dois": 2, "duas": 2, "tres": 3, "quatro": 4, "cinco": 5, "seis": 6, "sete": 7,
             "oito": 8, "nove": 9, "dez": 10, "quinze": 15, "vinte": 20, "trinta": 30, "quarenta": 40,
             "cinquenta": 50, "meio": 0.5, "meia": 0.5, "cem": 100, "duzentos": 200, "trezentos": 300, "quinhentos": 500, "mil": 1000}
_AMOUNT = re.compile(r"(?<![\w.,])(\d+(?:[.,]\d+)*|" + "|".join(NUM_WORDS) + r")(?:\s+(mil|milhoes|milhao))?\b")
_SYM = {"r$": "BRL", "us$": "USD", "€": "EUR"}


def _num(s: str) -> float:
    if s in NUM_WORDS:
        return float(NUM_WORDS[s])
    if "," in s and "." in s:  # 1.500,50
        s = s.replace(".", "").replace(",", ".")
    elif "," in s:  # 2,5 (ou 1,500 em ingles)
        s = s.replace(",", "") if re.fullmatch(r"\d{1,3}(,\d{3})+", s) else s.replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(\.\d{3})+", s):  # 1.500
        s = s.replace(".", "")
    return float(s)


def _br(x: float, dec: int = 2) -> str:
    """Numero no jeito brasileiro; com dec > 2 tira os zeros sobrando (10,0000 -> 10)."""
    s = f"{x:,.{dec}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return s.rstrip("0").rstrip(",") if dec > 2 else s


def _match_at(table, s: str, rx_index: int):
    """Unidade/moeda logo no comeco de s: (item, tamanho do trecho) ou None."""
    for item in table:
        m = re.match(rf"(?:{item[rx_index]})(?!\w)", s)
        if m:
            return item, m.end()
    return None


def _temp(v: float, src: str, dst: str) -> float:
    c = v if src == "C" else (v - 32) * 5 / 9 if src == "F" else v - 273.15
    return c if dst == "C" else c * 9 / 5 + 32 if dst == "F" else c + 273.15


def conversao(pergunta: str) -> str | None:
    """'300 dolares em reais' / '10 milhas em km' -> resultado ja calculado. None se nao for conversao."""
    q = re.sub(r"(r\$|us\$|€)\s*(?=\d)", r"\1 ", re.sub(r"\s+", " ", norm(pergunta)))
    for m in _AMOUNT.finditer(q):
        value = _num(m.group(1)) * {"mil": 1e3, "milhao": 1e6, "milhoes": 1e6}.get(m.group(2) or "", 1)
        after, before = q[m.end():].lstrip(), q[:m.start()].rstrip()
        sym = re.search(r"(r\$|us\$|€)$", before)
        # ---- unidade: a de origem logo apos o numero e a de destino depois de em/para, da mesma grandeza
        u = None if sym else _match_at(UNIT_RX, after, 0)
        if u:
            dst_m = re.search(r"\b(?:em|para|pra|pro)\s+(.*)", after[u[1]:])
            d = _match_at(UNIT_RX, dst_m.group(1), 0) if dst_m else None
            if d and d[0][1] == u[0][1] and d[0][2] != u[0][2]:
                (_, dim, f1, n1), (_, _, f2, n2) = u[0], d[0]
                res = _temp(value, f1, f2) if dim == "temp" else value * f1 / f2
                return (f"CONVERSAO (conta feita agora, exata): {_br(value, 4)} {n1} = {_br(res, 3 if abs(res) >= 1 else 5)}"
                        f" {n2}. Diga esse resultado ao usuario.")
        # ---- moeda: simbolo antes do numero ou nome logo depois
        rest, src = after, _SYM[sym.group(1)] if sym else None
        if not src:
            c = _match_at(CUR_RX, after, 1)
            if not c:
                continue
            src, rest = c[0][0], after[c[1]:]
        ctx = (before[:-len(sym.group(1))] if sym else before) + " | " + rest  # a outra moeda citada na frase
        dst = next((code for code, rx in CUR_RX if code != src and re.search(rf"(?<![\w$])(?:{rx})(?![\w$])", ctx)), None)
        dst = dst or ("BRL" if src != "BRL" else None)
        if not dst:
            return None
        codes = [c for c in (src, dst) if c != "BRL"]
        try:
            data = json.loads(_get("https://economia.awesomeapi.com.br/json/last/" + ",".join(f"{c}-BRL" for c in codes)))
            bid = {v["code"]: float(v["bid"]) for v in data.values()}
            bid["BRL"] = 1.0
            when = next(iter(data.values())).get("create_date", "")
            rate = bid[src] / bid[dst]
        except Exception as e:
            log.warning("conversao falhou: %s", e)
            return f"ERRO: nao consegui pegar a cotacao agora ({type(e).__name__}). Diga isso ao usuario."
        res = value * rate
        out = "R$ " + _br(res) if dst == "BRL" else f"{_br(res, 2 if res >= 1 else 8)} {CUR_NAME[dst]}"
        ref = (f"1 {src} = R$ {_br(bid[src], 4)}" if dst == "BRL" else f"1 {dst} = R$ {_br(bid[dst], 4)}"
               if src == "BRL" else f"1 {src} = {_br(rate, 4)} {dst}")
        return (f"CONVERSAO AGORA (conta feita, fonte AwesomeAPI, atualizado {when}): {_br(value, 4)} {CUR_NAME[src]}"
                f" = {out}. Cotacao usada: {ref}. Diga o valor convertido ao usuario.")
    return None


# ------------------------------------------------------------------ busca geral
def _ddg(query: str, n: int = 6) -> list[dict]:
    page = _get("https://html.duckduckgo.com/html/?" + urllib.parse.urlencode({"q": query, "kl": "br-pt"}))
    results = []
    for m in re.finditer(r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>(.*?)(?=<a[^>]+class="result__a"|$)',
                         page, re.S):
        href, title, rest = m.groups()
        url = urllib.parse.parse_qs(urllib.parse.urlparse(html.unescape(href)).query).get("uddg", [href])[0]
        if "duckduckgo.com/y.js" in url or "ad_domain" in url:
            continue  # anuncio
        sn = re.search(r'class="result__snippet"[^>]*>(.*?)</a>', rest, re.S)
        clean = lambda s: html.unescape(re.sub(r"<[^>]+>", "", s or "")).strip()  # noqa: E731
        results.append({"title": clean(title), "url": url, "snippet": clean(sn.group(1) if sn else "")})
        if len(results) >= n:
            break
    return results


def _page_text(url: str) -> str:
    raw = _get(url, timeout=6, limit=900_000)
    raw = re.sub(r"(?is)<(script|style|noscript|svg|head|nav|footer|form)[^>]*>.*?</\1>", " ", raw)
    raw = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h\d|tr|section|article)>", "\n", raw)
    text = html.unescape(re.sub(r"<[^>]+>", " ", raw))
    lines = [re.sub(r"\s+", " ", l).strip() for l in text.split("\n")]
    return "\n".join(l for l in lines if len(l) > 2 and not INJECTION.search(l))


def _relevant(text: str, query: str, limit: int = 1100) -> str:
    """Linhas da pagina que falam do que foi perguntado (ou tem precos/numeros), na ordem da pagina."""
    terms = [t for t in re.findall(r"\w{3,}", norm(query)) if t not in
             ("qual", "quanto", "como", "para", "preco", "hoje", "atual", "atualmente", "esta", "sobre", "faz", "uma")]
    keep, total, near = [], 0, 0
    for l in text.split("\n"):
        nl = norm(l)
        hit = sum(t in nl for t in terms)
        near = 4 if hit else max(near - 1, 0)  # preco costuma vir logo abaixo do nome do produto
        if hit >= max(1, min(2, len(terms) // 2)) or (near and re.search(r"R\$\s?\d", l)):
            s = l[:240]
            keep.append(s)
            total += len(s)
            if total > limit:
                break
    return "\n".join(keep)


def buscar(pergunta: str) -> str:
    """Pesquisa e devolve trechos com fontes para o modelo responder."""
    import futebol

    try:  # jogo de time: dados prontos da ESPN (antes da moeda: "o Real Madrid ganhou?" nao e cotacao do real)
        jogo = futebol.responder(pergunta)
    except Exception as e:
        log.warning("futebol falhou: %s", e)
        jogo = None
    if jogo and futebol.SEM_PROXIMO not in jogo:
        return jogo
    money = None if jogo else (conversao(pergunta) or cotacao(pergunta))
    if money:
        return money
    found = _buscar_paginas(pergunta)
    return (jogo + "\n\nNA INTERNET (para o proximo jogo):\n" + found)[:4500] if jogo else found


def _buscar_paginas(pergunta: str) -> str:
    try:
        results = _ddg(pergunta)
    except Exception as e:
        log.warning("busca falhou: %s", e)
        return f"ERRO: a busca na internet falhou ({type(e).__name__}). Diga isso ao usuario."
    if not results:
        return "NADA: a busca nao trouxe resultados. Diga isso ao usuario e sugira outra forma de perguntar."

    def read(r):
        try:
            return _relevant(_page_text(r["url"]), pergunta)
        except Exception:
            return ""

    # le ate 8 resultados em paralelo (varias lojas bloqueiam robos) e fica com os 4 mais uteis;
    # pergunta de preco prefere paginas que mostram R$
    price = bool(re.search(r"\b(preco|precos|custa|valor|barat\w*|promocao|comprar)\b", norm(pergunta)))
    results = results[:8]
    with ThreadPoolExecutor(6) as ex:
        bodies = list(ex.map(read, results))

    def score(i: int) -> float:
        b = bodies[i] + " " + results[i]["snippet"]
        return len(bodies[i]) + (600 * len(re.findall(r"R\$\s?\d", b)) if price else 0) - 40 * i

    best = sorted(sorted(range(len(results)), key=score, reverse=True)[:4])
    parts = []
    for n, i in enumerate(best, 1):
        r = results[i]
        host = urllib.parse.urlparse(r["url"]).netloc.replace("www.", "")
        parts.append(f"[{n}] {r['title']} ({host})\n{r['snippet']}" + (f"\n{bodies[i]}" if bodies[i] else ""))
    return ("RESULTADOS DA INTERNET (agora). Responda a pergunta do usuario com estes dados, em poucas frases, "
            "dizendo a fonte (o site). Se os dados nao responderem, diga que nao achou:\n\n" + "\n\n".join(parts))[:4500]
