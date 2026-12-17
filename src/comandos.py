"""Comandos exatos: frases curtas e sem duvida viram acao direto, sem passar pela IA (resposta em <1 s).

So entra o que nao tem como interpretar errado; qualquer coisa a mais na frase ("aumenta um pouco o volume do
Spotify") vai para a IA como antes. match() devolve (ferramenta, argumentos), ("", resposta pronta) ou None.
"""
from __future__ import annotations

import datetime as dt
import re

import random
import contas
import poe2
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
COPIA = re.compile(r"(copia|copiar|me (da|passa|manda)) (o |a )?(?:meu |minha )([a-z ]{2,30}?)")
SENHA = re.compile(r"(gera|gerar|cria|criar|faz|me da) (uma )?senha( forte| nova| segura)?(?: (?:de|com) (\d{1,2}) (?:caracteres|letras|digitos))?")
MOEDA = re.compile(r"(joga|jogar|tira|tirar|lanca|faz)? ?(uma )?(moeda|cara ou coroa)")
HABITO = re.compile(r"(liga|ativa|desliga|para|cancela|tira)? ?(o )?(lembrete|aviso) (de|da|pra) (?:beber )?(?:agua|pausa)"
                    r"(?: a cada (\d{1,3}) minutos)?")
POMO = re.compile(r"(?:(para|parar|encerra|cancela|desliga) (o )?pomodoro|(comeca|inicia|liga|poe|bora|vamos|faz) "
                  r"(um |o )?pomodoro|pomodoro)")
TIMER_CANCELA = re.compile(r"(cancela|para|desliga|tira) (o )?(timer|temporizador|cronometro)")
FALTA = re.compile(r"quanto (tempo )?falta (no|pro|para o|do) (timer|temporizador|pomodoro|lembrete)")
CANCELA = re.compile(r"(cancela|cancelar|desfaz|nao) (o |a )?(desligamento|desligar|reinicio|reiniciar|"
                     r"desliga mais|desligar mais)( do pc| o pc)?")
BLOQUEIO = re.compile(r"(bloqueia|trava) (o pc|a tela|o computador)")
PC = re.compile(r"(como ((ta|esta|anda) )?(o |meu |o meu )?(pc|computador)|(o |meu )?(pc|computador) ((ta|esta) )?(lento|pesado|travando)"
                r"|quanto de (ram|memoria) (tem livre|livre|esta livre|sobrou)|como ta a memoria)")


TAREFA = re.compile(r"(anota|anote|adiciona|adicione|cria|crie|nova|novo|registra|registre|marca|marque) (uma |a |um |o )?tarefa( de| pra| para)? (.{3,})")


LIMPAR_TAREFAS = re.compile(r"(limpa|limpe|limpar|apaga|apague|remove|remova|tira|tire) (as |todas as |essas |estas )?tarefas( feitas| concluidas| prontas| finalizadas)?")
CONCLUIR_TAREFA = re.compile(r"(conclui|conclua|finaliza|finalize|termina|termine|risca|risque|terminei|concluí|conclui a|fiz) (a |o )?tarefa (de |pra |para )?(.{2,})")
APAGAR_TAREFA = re.compile(r"(apaga|apague|remove|remova|exclui|exclua|deleta|delete|tira|tire|cancela|cancele) (a |o )?tarefa (de |pra |para )?(.{2,})")


FEITA = r"(feita|feito|concluida|concluido|pronta|pronto|finalizada|resolvida)"
MARCAR_FEITA = re.compile(rf"(marca|marque|da|de|coloca|coloque) (a |o )?tarefa (de |pra |para )?(.{{2,}}?) (?:como )?{FEITA}")
MARCAR_FEITA2 = re.compile(rf"(marca|marque|coloca|coloque) como {FEITA} (a |o )?tarefa (de |pra |para )?(.{{2,}})")


def _gerir_tarefa(t: str):
    """Concluir, apagar ou limpar tarefas. Aceita uma palavra sobrando no comeco (o nome do Donnie as vezes chega como "Done")."""
    for s in (t, t.split(" ", 1)[1] if " " in t else ""):
        if LIMPAR_TAREFAS.fullmatch(s):
            return "gerir_tarefa", {"acao": "limpar"}
        if m := MARCAR_FEITA.fullmatch(s):
            return "gerir_tarefa", {"acao": "concluir", "texto": m.group(4)}
        if m := MARCAR_FEITA2.fullmatch(s):
            return "gerir_tarefa", {"acao": "concluir", "texto": m.group(5)}
        if m := CONCLUIR_TAREFA.fullmatch(s):
            return "gerir_tarefa", {"acao": "concluir", "texto": m.group(4)}
        if m := APAGAR_TAREFA.fullmatch(s):
            return "gerir_tarefa", {"acao": "apagar", "texto": m.group(4)}
    return None


def _tarefa(text: str, t: str) -> str:
    """Texto da tarefa na grafia original (acentos e maiusculas), achando as mesmas palavras no fim da frase falada."""
    k = len(t.split())
    raw = text.split()
    if len(raw) >= k and normalize(" ".join(raw[-k:])) == t:
        t = " ".join(raw[-k:])
    return t[:1].upper() + t[1:]


def clean(text: str, wake: re.Pattern | None = None) -> str:
    t = FILLER.sub(" ", strip_wake(text, wake) if wake else normalize(text))
    return re.sub(r"\s+", " ", t).strip()


def match(text: str, wake: re.Pattern | None = None, now: dt.datetime | None = None):
    """wake: o regex do nome (Assistant.wake_re), para tirar o 'Donnie' da frase."""
    t = clean(text.replace("%", " por cento "), wake)  # o normalize apagaria o %
    if r := _gerir_tarefa(t):  # antes do "anota tarefa": "marca a tarefa X como feita" nao e criar
        return r
    if m := TAREFA.fullmatch(t):  # frase longa e livre: so vale se comecar assim ("anota tarefa pagar aluguel sexta as 18h")
        return "criar_tarefa", {"texto": _tarefa(text, m.group(4))}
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
    if m := COPIA.fullmatch(t):
        return "copiar_texto", {"nome": m.group(4)}
    if m := SENHA.fullmatch(t):
        return "gerar_senha", {"tamanho": int(m.group(4)) if m.group(4) else 16}
    if MOEDA.fullmatch(t):
        return "", random.choice(["Deu cara.", "Deu coroa."])
    if m := HABITO.fullmatch(t):
        tipo = "agua" if "agua" in m.group(0) else "pausa"
        off = bool(re.match(r"(desliga|para|cancela|tira)", t))
        return "habito", {"tipo": tipo, "minutos": 0 if off else int(m.group(5) or (60 if tipo == "agua" else 50))}
    if m := POMO.fullmatch(t):
        return "pomodoro", ({"acao": "parar"} if m.group(1) else {"acao": "iniciar"})
    if TIMER_CANCELA.fullmatch(t):
        return "cancelar_lembrete", {"texto": "Timer"}
    if FALTA.fullmatch(t):
        return "listar_lembretes", {}
    if CANCELA.fullmatch(t):
        return "energia", {"acao": "cancelar"}
    if BLOQUEIO.fullmatch(t):
        return "energia", {"acao": "bloquear"}
    if PC.fullmatch(t):
        return "", estado_pc()
    if r := contas.responder(t, now.date()):
        return "", r
    if r := poe2.responder(t):
        return "", r
    return None


def estado_pc() -> str:
    """RAM, CPU, discos e o programa que mais pesa, em uma fala curta (sem IA)."""
    import psutil

    mem = psutil.virtual_memory()
    cpu = psutil.cpu_percent(interval=0.5)
    partes = [f"Memória: {mem.available / 2**30:.1f} GB livres de {mem.total / 2**30:.0f}".replace(".", ","),
              f"processador em {cpu:.0f}%"]
    for d in ("C:\\", "E:\\"):
        try:
            livre = psutil.disk_usage(d).free / 2**30
            partes.append(f"disco {d[0]} com {livre:.0f} GB livres" + (" (quase cheio!)" if livre < 5 else ""))
        except OSError:
            pass
    bat = psutil.sensors_battery()
    if bat:
        partes.append(f"bateria em {bat.percent:.0f}%" + (" carregando" if bat.power_plugged else ""))
    soma: dict[str, int] = {}
    for pr in psutil.process_iter(["name", "memory_info"]):
        try:
            nome = (pr.info["name"] or "").removesuffix(".exe")
            soma[nome] = soma.get(nome, 0) + pr.info["memory_info"].rss
        except (psutil.Error, AttributeError, TypeError):
            pass
    nome, rss = max(soma.items(), key=lambda kv: kv[1], default=("", 0))
    frase = ", ".join(partes) + "."
    if nome:
        frase += f" Quem mais usa memória agora é o {nome}, com {rss / 2**30:.1f} GB.".replace(f"{rss / 2**30:.1f}", f"{rss / 2**30:.1f}".replace(".", ","))
    if mem.percent >= 85:
        frase += " A memória está quase cheia: fechar o que não está usando deve ajudar."
    return frase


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
    for f in ("como está meu PC?", "Donnie, o computador tá lento", "quanto de RAM tem livre"):
        r = match(f, wake, now)
        assert r and r[0] == "" and "Memória" in r[1], (f, r)
    for f in ("Donnie, quantos dias faltam pro carnaval?", "quanto é 25 vezes 4", "15% de 200", "quando cai a Páscoa?"):
        print(f, "->", match(f, wake, now))
    print(match("como tá o PC", wake, now)[1])
    ia = ["Aumenta mais um pouco", "pausa o vídeo do YouTube e abre o Spotify", "que horas é o jogo do Galo",
          "me lembra de tomar água daqui a 10 minutos", "desliga o PC", "abaixa o volume do Discord",
          "toca Legião Urbana", "qual a data do carnaval"]
    for frase, esperado in ok.items():
        assert match(frase, wake, now) == esperado, (frase, match(frase, wake, now))
    for frase in ia:
        assert match(frase, wake, now) is None, (frase, match(frase, wake, now))
    print(f"ok: {len(ok)} comandos exatos, {len(ia)} frases que continuam com a IA")
