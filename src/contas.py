"""Contas e datas sem IA: "quantos dias pro carnaval", "quando cai a pascoa", "quanto e 25 vezes 4", "15% de 200".

Recebe o texto ja normalizado (sem acento, minusculo) do comandos.py. Devolve a frase pronta ou None (vai para a IA).
"""
from __future__ import annotations

import datetime as dt
import re

DIAS = ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"]
MESES = ["janeiro", "fevereiro", "marco", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro",
         "novembro", "dezembro"]
MESES_FALA = [m.replace("marco", "março") for m in MESES]
FIXOS = {"ano novo": (1, 1), "tiradentes": (4, 21), "dia do trabalho": (5, 1), "dia do trabalhador": (5, 1),
         "independencia": (9, 7), "sete de setembro": (9, 7), "nossa senhora aparecida": (10, 12),
         "dia das criancas": (10, 12), "finados": (11, 2), "proclamacao da republica": (11, 15),
         "consciencia negra": (11, 20), "natal": (12, 25), "vespera de natal": (12, 24), "reveillon": (12, 31),
         "dia dos namorados": (6, 12)}
MOVEIS = {"carnaval": -47, "quarta de cinzas": -46, "sexta feira santa": -2, "sexta santa": -2, "pascoa": 0,
          "corpus christi": 60}


def pascoa(ano: int) -> dt.date:
    """Domingo de Pascoa (algoritmo de Meeus/Jones/Butcher, calendario gregoriano)."""
    a, b, c = ano % 19, ano // 100, ano % 100
    d, e = divmod(b, 4)
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7  # noqa: E741
    m = (a + 11 * h + 22 * l) // 451
    mes, dia = divmod(h + l - 7 * m + 114, 31)
    return dt.date(ano, mes, dia + 1)


def _feriado(nome: str, ano: int) -> dt.date | None:
    if nome in FIXOS:
        return dt.date(ano, *FIXOS[nome])
    if nome in MOVEIS:
        return pascoa(ano) + dt.timedelta(days=MOVEIS[nome])
    return None


def data(alvo: str, hoje: dt.date) -> tuple[dt.date, str] | None:
    """'carnaval', '25 de dezembro', '25/12', '10/3/2027' -> (proxima data a partir de hoje, nome falado)."""
    alvo = re.sub(r"^(o|a|os|as|dia|do|da) ", "", alvo.strip()).strip()
    nome = alvo.removeprefix("dia ").strip()
    if (nome in FIXOS or nome in MOVEIS) or (nome := alvo) in FIXOS:
        d = _feriado(nome, hoje.year)
        if d < hoje:
            d = _feriado(nome, hoje.year + 1)
        return d, alvo
    m = re.fullmatch(r"(\d{1,2})(?:/| de )(\d{1,2}|" + "|".join(MESES) + r")(?:(?:/| de )(\d{2,4}))?", alvo)
    if not m:
        return None
    dia = int(m.group(1))
    mes = int(m.group(2)) if m.group(2).isdigit() else MESES.index(m.group(2)) + 1
    ano = int(m.group(3)) if m.group(3) else hoje.year
    ano += 2000 if ano < 100 else 0
    try:
        d = dt.date(ano, mes, dia)
        if not m.group(3) and d < hoje:
            d = d.replace(year=ano + 1)
    except ValueError:
        return None
    return d, f"{dia} de {MESES_FALA[mes - 1]}"


ACENTO = {"pascoa": "Páscoa", "independencia": "Independência", "dia das criancas": "Dia das Crianças",
          "proclamacao da republica": "Proclamação da República", "consciencia negra": "Consciência Negra",
          "natal": "Natal", "vespera de natal": "véspera de Natal", "tiradentes": "Tiradentes", "reveillon": "Réveillon",
          "corpus christi": "Corpus Christi", "nossa senhora aparecida": "Nossa Senhora Aparecida"}


def _art(nome: str) -> str:
    """'o carnaval', 'a Páscoa', 'o Natal' (nome com artigo, para a frase)."""
    fem = nome in ("pascoa", "quarta de cinzas", "sexta feira santa", "sexta santa", "independencia",
                   "proclamacao da republica", "consciencia negra", "vespera de natal")
    return ("a " if fem else "o ") + ACENTO.get(nome, nome)


def falar_data(d: dt.date, hoje: dt.date) -> str:
    ano = "" if d.year == hoje.year else f" de {d.year}"
    return f"{DIAS[d.weekday()]}, {d.day} de {MESES_FALA[d.month - 1]}{ano}"


QUANTOS = re.compile(r"(quantos dias|quanto tempo) (falta|faltam)? ?(pro|pra|para o|para a|para|ate o|ate a|ate) (.+)")
QUANDO = re.compile(r"(quando|que dia) (e|cai|vai ser|sera) (o|a) (.+?)( esse ano| este ano| ano que vem)?")
NUM = r"(-?\d+(?:[.,]\d+)?)"
OPS = {"mais": "+", "+": "+", "menos": "-", "-": "-", "vezes": "*", "x": "*", "*": "*", "multiplicado por": "*",
       "dividido por": "/", "/": "/", "sobre": "/"}
CONTA = re.compile(rf"(quanto e|quanto da|calcula) {NUM} ?(mais|menos|vezes|x|multiplicado por|dividido por|sobre|[-+*/]) ?{NUM}")
PORCENTO = re.compile(rf"(quanto e )?{NUM} ?(%|por cento) de {NUM}")


def _num(s: str) -> float:
    return float(s.replace(",", "."))


def _fmt(x: float) -> str:
    if abs(x - round(x)) < 1e-9:
        return f"{round(x):,}".replace(",", ".")
    return f"{x:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".").rstrip("0").rstrip(",")


def responder(t: str, hoje: dt.date) -> str | None:
    if m := QUANTOS.fullmatch(t):
        achou = data(m.group(4), hoje)
        if not achou:
            return None
        d, nome = achou
        n = (d - hoje).days
        if n == 0:
            return "É hoje!"
        alvo = _art(nome) if nome in FIXOS or nome in MOVEIS else nome
        return f"Faltam {n} dia{'s' if n != 1 else ''} para {alvo}: {falar_data(d, hoje)}."
    if m := QUANDO.fullmatch(t):
        nome = m.group(4)
        if nome not in FIXOS and nome not in MOVEIS:
            return None
        ano = hoje.year + (1 if m.group(5) == " ano que vem" else 0)
        d = _feriado(nome, ano)
        if not m.group(5) and d < hoje:
            d = _feriado(nome, ano + 1)
        frase = _art(nome)
        return f"{frase[:1].upper() + frase[1:]} cai {falar_data(d, hoje)}."
    if m := CONTA.fullmatch(t):
        a, op, b = _num(m.group(2)), OPS[m.group(3)], _num(m.group(4))
        if op == "/" and b == 0:
            return "Não dá para dividir por zero."
        r = {"+": a + b, "-": a - b, "*": a * b, "/": a / b if b else 0}[op]
        return f"Dá {_fmt(r)}."
    if m := PORCENTO.fullmatch(t):
        return f"{_fmt(_num(m.group(2)))}% de {_fmt(_num(m.group(4)))} é {_fmt(_num(m.group(2)) * _num(m.group(4)) / 100)}."
    return None


if __name__ == "__main__":  # autoteste: python contas.py
    hoje = dt.date(2026, 12, 11)
    assert pascoa(2027) == dt.date(2027, 3, 28) and pascoa(2026) == dt.date(2026, 4, 5)
    casos = {
        "quantos dias faltam pro carnaval": "Faltam 60 dias para o carnaval: terça, 9 de fevereiro de 2027.",
        "quantos dias pro natal": "Faltam 14 dias para o Natal: sexta, 25 de dezembro.",
        "quantos dias faltam para 25 de dezembro": "Faltam 14 dias para 25 de dezembro: sexta, 25 de dezembro.",
        "quanto tempo falta pra 10/03": "Faltam 89 dias para 10 de março: quarta, 10 de março de 2027.",
        "quando cai a pascoa": "A Páscoa cai domingo, 28 de março de 2027.",
        "quando e o carnaval ano que vem": "O carnaval cai terça, 9 de fevereiro de 2027.",
        "quanto e 25 vezes 4": "Dá 100.",
        "quanto e 10 dividido por 4": "Dá 2,5.",
        "quanto e 1500 mais 320": "Dá 1.820.",
        "15% de 200": "15% de 200 é 30.",
        "quanto e 7 por cento de 1250": "7% de 1.250 é 87,5.",
    }
    for frase, esperado in casos.items():
        got = responder(frase, hoje)
        assert got == esperado, (frase, got)
    for frase in ["quantos dias pro jogo do galo", "quando e a reuniao", "quanto e o dolar"]:
        assert responder(frase, hoje) is None, frase
    print(f"ok: {len(casos)} contas e datas")
