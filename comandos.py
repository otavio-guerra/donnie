"""Comandos exatos: frases curtas e sem duvida viram acao direto, sem passar pela IA (resposta em <1 s).

So entra o que nao tem como interpretar errado; qualquer coisa a mais na frase ("aumenta um pouco o volume do
Spotify") vai para a IA como antes. match() devolve (ferramenta, argumentos), ("", resposta pronta) ou None.
"""
from __future__ import annotations

import datetime as dt
import re

from nucleo import normalize, strip_wake

FILLER = re.compile(r"\b(por favor|pfv|pf|ai|ae|ok|beleza|ta|tá)\b")
DIAS = ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"]
MESES = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro",
         "novembro", "dezembro"]

MIDIA = [
    (r"(pausa|pause|para a musica|pausa a musica|despausa|continua a musica|volta a tocar|play|da play)", "tocar_pausar"),
    (r"(proxima|pula|passa)( musica| faixa| essa)?|proxima musica", "proxima"),
    (r"(musica|faixa) anterior|volta (a|uma) musica|volta uma", "anterior"),
    (r"(aumenta|sobe|aumentar)( o)? (volume|som)|mais alto", "aumentar_volume"),
    (r"(abaixa|diminui|baixa|abaixar|diminuir)( o)? (volume|som)|mais baixo", "diminuir_volume"),
    (r"(muta|mudo|silencia|tira o som|desmuta|volta o som)", "mudo"),
]
VOLUME = re.compile(r"(coloca |poe |deixa )?(o )?volume (em|no|pra|para|a)? ?(\d{1,3})( por cento|%)?")
TIMER = re.compile(r"(poe|coloca|cria|marca|faz|liga|inicia)? ?(um )?(timer|temporizador|cronometro) (de|pra|para|com) "
                   r"(\d{1,3}) (minutos?|min|horas?)")
HORA = re.compile(r"(que horas (sao|e)|me (diz|fala) as horas|horas)")
DATA = re.compile(r"(que dia (e )?hoje|hoje e que dia|qual (e )?a data( de hoje)?|que dia e hoje)")
BLOQUEIO = re.compile(r"(bloqueia|trava) (o pc|a tela|o computador)")


def clean(text: str, wake: re.Pattern | None = None) -> str:
    t = FILLER.sub(" ", strip_wake(text, wake) if wake else normalize(text))
    return re.sub(r"\s+", " ", t).strip()


def match(text: str, wake: re.Pattern | None = None, now: dt.datetime | None = None):
    """wake: o regex do nome (Assistant.wake_re), para tirar o 'Donnie' da frase."""
    t = clean(text, wake)
    if not t or len(t.split()) > 7:
        return None
    now = now or dt.datetime.now()
    if HORA.fullmatch(t):
        return "", f"São {now:%H:%M}."
    if DATA.fullmatch(t):
        return "", f"Hoje é {DIAS[now.weekday()]}, {now.day} de {MESES[now.month - 1]}."
    if m := VOLUME.fullmatch(t):
        return "midia", {"acao": "volume", "nivel": min(int(m.group(4)), 100)}
    for rx, acao in MIDIA:
        if re.fullmatch(rx, t):
            return "midia", {"acao": acao}
    if m := TIMER.fullmatch(t):
        n = int(m.group(5)) * (60 if m.group(6).startswith("hora") else 1)
        return "criar_lembrete", {"texto": "Timer", "em_minutos": n}
    if BLOQUEIO.fullmatch(t):
        return "energia", {"acao": "bloquear"}
    return None


if __name__ == "__main__":  # autoteste: python comandos.py
    now = dt.datetime(2026, 12, 11, 14, 5)
    wake = re.compile(r"\bdonnie\b")
    ok = {
        "Donnie, que horas são?": ("", "São 14:05."),
        "que dia é hoje": ("", "Hoje é sexta, 11 de dezembro."),
        "Aumenta o volume": ("midia", {"acao": "aumentar_volume"}),
        "abaixa o som por favor": ("midia", {"acao": "diminuir_volume"}),
        "Pausa.": ("midia", {"acao": "tocar_pausar"}),
        "próxima música": ("midia", {"acao": "proxima"}),
        "volume em 30%": ("midia", {"acao": "volume", "nivel": 30}),
        "coloca o volume no 80": ("midia", {"acao": "volume", "nivel": 80}),
        "Donnie põe um timer de 10 minutos": ("criar_lembrete", {"texto": "Timer", "em_minutos": 10}),
        "timer de 2 horas": ("criar_lembrete", {"texto": "Timer", "em_minutos": 120}),
        "bloqueia o PC": ("energia", {"acao": "bloquear"}),
    }
    ia = ["Aumenta mais um pouco", "pausa o vídeo do YouTube e abre o Spotify", "que horas é o jogo do Galo",
          "me lembra de tomar água daqui a 10 minutos", "desliga o PC", "abaixa o volume do Discord",
          "toca Legião Urbana", "qual a data do carnaval"]
    for frase, esperado in ok.items():
        assert match(frase, wake, now) == esperado, (frase, match(frase, wake, now))
    for frase in ia:
        assert match(frase, wake, now) is None, (frase, match(frase, wake, now))
    print(f"ok: {len(ok)} comandos exatos, {len(ia)} frases que continuam com a IA")
