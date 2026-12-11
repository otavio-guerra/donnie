"""Rotinas: algo que o Donnie FAZ sozinho num horario, todo dia ou em certos dias.

"todo dia as 8h me fala o tempo e o dolar"  -> pedido "me fala o tempo e o dolar", 08:00, todo_dia
"toda segunda as 9h me lembra de pagar o aluguel" -> pedido "me lembra de pagar o aluguel", 09:00, segunda

Na hora, o pedido roda pelo cerebro normal (com as ferramentas), como se o usuario tivesse falado.
Se o pedido for so "me lembra de X", ele so avisa X. So biblioteca padrao.
"""

from __future__ import annotations

import datetime as dt
import re
import unicodedata

DIAS = ["segunda", "terca", "quarta", "quinta", "sexta", "sabado", "domingo"]
DIA_FALADO = ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"]
GRUPOS = {"todo_dia": set(range(7)), "dias_uteis": {0, 1, 2, 3, 4}, "fim_de_semana": {5, 6}, "uma_vez": set(range(7))}
GRUPO_FALADO = {"todo_dia": "todo dia", "dias_uteis": "de segunda a sexta", "fim_de_semana": "no fim de semana",
                "uma_vez": "uma vez"}
_DIA = r"(segunda|terca|quarta|quinta|sexta|sabado|domingo)s?(-feiras?| feiras?)?"
# "todo dia", "toda segunda", "todas as sextas", "dias uteis", "de segunda a sexta", "fim de semana"
RECUR_RE = re.compile(r"\b(todo dia|todos os dias|todo santo dia|diariamente|toda (manha|tarde|noite|semana)|"
                      r"todas as (manhas|tardes|noites)|tod[ao]s? (as |os )?" + _DIA + r"(( e | ou |, ?)" + _DIA + r")*|"
                      r"(nos |em )?dias uteis|de segunda a sexta|(de )?segunda a sexta|(nos |no |todo )?(fim|fins) de semana)\b")
NUM = {"uma": 1, "um": 1, "duas": 2, "dois": 2, "tres": 3, "quatro": 4, "cinco": 5, "seis": 6, "sete": 7, "oito": 8,
       "nove": 9, "dez": 10, "onze": 11, "doze": 12, "treze": 13, "quatorze": 14, "catorze": 14, "quinze": 15,
       "dezesseis": 16, "dezessete": 17, "dezoito": 18, "dezenove": 19, "vinte": 20, "vinte e uma": 21,
       "vinte e um": 21, "vinte e duas": 22, "vinte e dois": 22, "vinte e tres": 23}
MIN = {"meia": 30, "quinze": 15, "trinta": 30, "quarenta e cinco": 45, "dez": 10, "vinte": 20, "cinco": 5,
       "quarenta": 40, "cinquenta": 50}
_NUMW = "|".join(sorted(NUM, key=len, reverse=True))
_MINW = "|".join(sorted(MIN, key=len, reverse=True))
_PERIODO = r"(\s+(da|de) (manha|tarde|noite|madrugada))?(\s+em ponto)?"
_PREFIXO = r"((a partir )?(d?as|a|ao|pelas|umas|por volta das)\s+)?"
TIME_RE = re.compile(
    r"\b" + _PREFIXO + r"(?P<h>\d{1,2})\s*(?:(?::|h)\s*(?P<m>\d{2})|\s*(?:h|hs|horas?)\b(?:\s*e\s*(?P<m2>\d{1,2})"
    r"(?:\s*min\w*)?)?)(?P<p>" + _PERIODO + r")|"
    r"\b(d?as|a|ao|pelas|umas)\s+(?P<h3>\d{1,2})\b(?P<p3>" + _PERIODO + r")|"
    r"\b" + _PREFIXO + r"(?P<hw>" + _NUMW + r")(\s+horas?)?(\s+e\s+(?P<mw>" + _MINW + r"))?(?P<pw>" + _PERIODO + r")"
    r"(?=\W|$)|"
    r"\b" + _PREFIXO + r"(?P<esp>meio dia|meio-dia|meia noite|meia-noite)(\s+e\s+(?P<me>" + _MINW + r"))?")
# horario so por periodo: "toda manha" sem hora nao chuta (pergunta); "de manha" sozinho tambem nao
LEMBRA_RE = re.compile(r"^\s*(me\s+)?(lembr\w*|avis\w*)(\s+(me|eu))?(\s+(de|do|da|que|pra|para))?\s+")
_CORTE = re.compile(r"^[\s,.;:!-]*((e|que|entao|ai|tipo|por favor|donnie|ei|oi)\b[\s,]*)*|[\s,.;:!-]*((e|por favor)\s*)?"
                    r"[\s,.;:!?-]*$")


def fold(s: str) -> str:
    """Minusculas sem acento, com o MESMO tamanho do texto (os trechos achados valem no texto original)."""
    out = []
    for c in s or "":
        f = "".join(x for x in unicodedata.normalize("NFKD", c.lower()) if not unicodedata.combining(x))
        out.append((f or " ")[0])
    return "".join(out)


def hora(texto: str) -> str | None:
    """'8h', '8:30', 'as 8 da noite', 'oito e meia', 'meio dia' -> 'HH:MM' (24h)."""
    t = fold(texto)
    if re.fullmatch(r"\s*\d{1,2}\s*", t):
        t = "as " + t
    m = TIME_RE.search(t)
    if not m:
        return None
    g = m.groupdict()
    if g.get("esp"):
        hh, mm, per = (12 if "dia" in g["esp"] else 0), MIN.get(g.get("me") or "", 0), ""
    elif g.get("h") is not None:
        hh, mm, per = int(g["h"]), int(g.get("m") or g.get("m2") or 0), g.get("p") or ""
    elif g.get("h3") is not None:
        hh, mm, per = int(g["h3"]), 0, g.get("p3") or ""
    else:
        hh, mm, per = NUM[g["hw"]], MIN.get(g.get("mw") or "", 0), g.get("pw") or ""
    if ("tarde" in per or "noite" in per) and hh < 12:
        hh += 12
    if "noite" in per and hh == 24:
        hh = 0
    if hh > 23 or mm > 59:
        return None
    return f"{hh:02d}:{mm:02d}"


def dias(texto: str) -> str | None:
    """'todo dia' -> 'todo_dia'; 'toda segunda e quarta' -> 'segunda,quarta'; nada claro -> None."""
    t = fold(texto).replace("_", " ").replace("-", " ")
    if re.search(r"\buma vez\b|\bso (amanha|hoje)\b", t):
        return "uma_vez"
    if re.search(r"\b(dias uteis|segunda a sexta|durante a semana|dia de semana|dias de semana)\b", t):
        return "dias_uteis"
    if re.search(r"\b((fim|fins) de semana|sabado e domingo|domingo e sabado)\b", t):
        return "fim_de_semana"
    achados = [d for d in DIAS if re.search(rf"\b{d}s?\b", t)]
    if achados:  # lista que e um grupo ('segunda,terca,...,sexta' do modelo grande) vira o nome do grupo
        return next((g for g, ds in GRUPOS.items() if ds == {DIAS.index(d) for d in achados}), ",".join(achados))
    if re.search(r"\b(todo dia|todos os dias|todo santo dia|diariamente|toda (manha|tarde|noite)|todas as "
                 r"(manhas|tardes|noites)|todo)\b", t) or t.strip() in ("todo dia", "todos", "diario", "sempre"):
        return "todo_dia"
    return None


def dias_set(codigo: str) -> set[int]:
    if codigo in GRUPOS:
        return GRUPOS[codigo]
    return {DIAS.index(d) for d in (codigo or "").split(",") if d in DIAS}


def dias_falado(codigo: str) -> str:
    if codigo in GRUPO_FALADO:
        return GRUPO_FALADO[codigo]
    nomes = [DIA_FALADO[DIAS.index(d)] for d in codigo.split(",") if d in DIAS]
    if len(nomes) == 1:
        return ("todo " if nomes[0] in ("sábado", "domingo") else "toda ") + nomes[0]
    return "às " + ", ".join(n + "s" for n in nomes[:-1]) + " e " + nomes[-1] + "s"


def limpar(pedido: str) -> str:
    """Tira a repeticao e o horario do pedido: sobra o que fazer ('me fala o tempo e o dolar')."""
    t = fold(pedido)
    cortes = [m.span() for rx in (RECUR_RE, TIME_RE) for m in rx.finditer(t)]
    keep = [c for i, c in enumerate(pedido) if not any(a <= i < b for a, b in cortes)]
    s = re.sub(r"\s+", " ", "".join(keep)).strip()
    s = re.sub(r"\s+([,.;:!?])", r"\1", s)
    for _ in range(3):
        n = fold(s)
        a = _CORTE.match(n)
        start = a.end() if a else 0
        b = re.search(r"[\s,.;:!?-]*((\b(e|por favor|donnie))[\s,.;:!?-]*)*$", n[start:])
        end = start + (b.start() if b else len(n) - start)
        s = s[start:end].strip()
    return s


def do_texto(texto: str) -> dict | None:
    """Fala do usuario com repeticao + horario ('todo dia as 8h ...') -> argumentos de criar_rotina."""
    t = fold(texto)
    if not RECUR_RE.search(t) or not TIME_RE.search(t):
        return None
    args = {"pedido": limpar(texto), "horario": hora(texto)}
    d = dias(RECUR_RE.search(t).group(0)) or dias(texto)
    if d:
        args["dias"] = d
    return {k: v for k, v in args.items() if v}


def lembrete(pedido: str) -> str | None:
    """'me lembra de tomar remedio' -> 'tomar remedio' (rotina que so avisa); outro pedido -> None."""
    m = LEMBRA_RE.match(fold(pedido))
    return pedido[m.end():].strip(" .!") if m else None


def falado(pedido: str) -> str:
    """Como a rotina aparece quando ele lista: 'me lembra de pagar o aluguel' -> 'lembrar de pagar o aluguel'."""
    note = lembrete(pedido)
    return f"lembrar de {note}" if note else pedido


def proxima(hh: int, mm: int, codigo: str, depois: dt.datetime) -> dt.datetime | None:
    """Proxima vez (depois de `depois`) em que a rotina roda."""
    ok = dias_set(codigo)
    for i in range(8):
        dia = depois.date() + dt.timedelta(days=i)
        quando = dt.datetime.combine(dia, dt.time(hh, mm))
        if quando > depois and dia.weekday() in ok:
            return quando
    return None
