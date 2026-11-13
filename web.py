"""Consultas na internet que devolvem a RESPOSTA para o Donnie (sem abrir o navegador).

- Cotacoes (dolar, euro, bitcoin...): AwesomeAPI, gratis e sem chave.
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
    money = cotacao(pergunta)
    if money:
        return money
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
