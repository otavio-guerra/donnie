"""Nucleo do Donnie: ajustes, constantes, travas do agente (dicas de ferramenta, argumentos forcados) e utilitarios.

Saiu do jarvis_voz.py sem mudar o codigo; o jarvis_voz reexporta tudo daqui."""

from __future__ import annotations


import json
import os
import queue
import logging
import re
import socket
import sys
import threading
import time
import unicodedata
import urllib.request
from collections import deque
from pathlib import Path
from typing import Callable

import numpy as np
import sounddevice as sd

import alarme
import futebol
import listas
import notificacoes
import rotinas

HERE = Path(__file__).resolve().parent.parent
LOG_FILE = HERE / "jarvis_voz.log"
STOP_FILE = HERE / "PARAR"
SETTINGS_FILE = HERE / "ajustes.json"

logging.basicConfig(
    filename=str(LOG_FILE),
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    encoding="utf-8",
)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("jarvis_voz")

# ---------------------------------------------------------------- constantes
SAMPLE_RATE = 16000
BLOCK = 512  # ~32 ms
SILENCE_END_S = 0.75  # (modo antigo, por volume) pausa que encerra a sua fala
# "abri", "mensagem enviada"...: so pode dizer isso se uma ferramenta rodou de verdade
CLAIM_RE = re.compile(r"\b(abri|abrindo|fechei|fechando|enviei|enviada|enviado|mandei|criei|criado|criada|anotei|"
                      r"agendei|agendado|pesquisei|coloquei|adicionei|removi|tirei|limpei|liguei|desliguei|cancelei|salvei|apaguei|deletei|"
                      r"mudei|alterei|alterado|alterada|iniciei|tocando|pausei|lembrete criado|bloquei\w*|"
                      r"minimizei|maximizei|pausada|pausado|fechado|fechada|aberto|aberta|ajustado|ajustei|"
                      r"aumentei|diminui|aumentado|diminuido|pedi|lembrete (agendado|marcado)|chamando a ferramenta|vou chamar|"
                      r"vou (te )?(ler|abrir|fechar|pausar|bloquear|ver|checar|conferir|verificar|consultar|buscar|olhar|mandar|enviar|pesquisar|"
                      r"lembrar|avisar|agendar|anotar|criar|marcar|pedir|passar|aumentar|diminuir|tocar|colocar))\b")
# cada tipo de afirmacao exige a ferramenta certa: "abri o Spotify" so vale se 'abrir' rodou nesta vez
CLAIM_TOOL = [
    (re.compile(r"\b(abri|abert[oa]|abrindo)\b"), ("abrir", "whatsapp", "janela", "ler_whatsapp", "ler_email", "ler_tela", "arquivos")),
    (re.compile(r"\b(fechei|fechad[oa]|fechando)\b"), ("fechar_app", "janela")),
    (re.compile(r"\b(lembrete (criado|agendado|marcado)|vou te lembrar|vou te avisar)\b"), ("criar_lembrete", "criar_rotina")),
    (re.compile(r"\b(anotei|anotad[oa])\b"), ("anotar", "lista")),
    (re.compile(r"\b(adicionei|removi|limpei|(coloquei|tirei|botei) (\w+ ){0,6}(na|da) lista)\b"), ("lista",)),
    (re.compile(r"\b(volume (foi )?(aumentado|diminuido|no maximo)|aumentei|diminui o volume|pausei|tocando)\b"),
     ("midia",)),
    (re.compile(r"\b(tela (foi )?bloqueada|bloqueei)\b"), ("energia",)),
    (re.compile(r"\b(pesquisei)\b"), ("pesquisar",)),
]
# estado que o usuario contou e o modelo so repetiu ("tem um Brave aberto ai" -> "o Brave ta aberto")
ECHO_STATE_RE = re.compile(r"abert[oa]s?|fechad[oa]s?|pausad[oa]s?|ligad[oa]s?|desligad[oa]s?")
# moedas e unidades que o buscar_web converte com valor (web.conversao)
CONV_UNITS = (r"(reais|real|dolar(es)?|euros?|libras?|ienes?|bitcoins?|pesos?|francos?|yuans?|km/h|km|quilometros?|"
              r"milhas?|metros?|centimetros?|polegadas?|jardas?|pes|kg|quilos?|gramas?|toneladas?|litros?|ml|"
              r"mililitros?|galao|galoes|mph|graus|celsius|fahrenheit|kelvin)")
class _RoutineRx:
    """Repeticao + horario na mesma fala ('todo dia as 8h ...'): e uma rotina, nao um pedido para agora."""

    @staticmethod
    def search(text: str):
        return rotinas.do_texto(text)


ROUTINE_RX = _RoutineRx()


class _FootballRx:
    """Jogo de um time conhecido ('o Galo joga hoje?', 'quanto foi o jogo do Cruzeiro'): buscar_web tem os dados."""

    @staticmethod
    def search(text: str):
        return futebol.do_texto(text)


FOOTBALL_RX = _FootballRx()


class _ListRx:
    """Fala sobre uma lista ('poe arroz na lista', 'o que tem na lista de compras?', 'tira o cafe da lista')."""

    @staticmethod
    def search(text: str):
        return listas.do_texto(text)


LIST_RX = _ListRx()
# notificacoes do Windows: "o que chegou de notificacao?", "tem notificacao do zap?" (o substantivo; "me notifica
# quando..." e lembrete)
NOTIF_RX = re.compile(r"\bnotificac(ao|oes)\b")


def notif_window(text: str) -> str:
    """O ler_tela da central de notificacoes: 'notificacoes' ou 'notificacoes do <app que o usuario disse>'."""
    app = notificacoes.app_dito(text)
    return f"notificações do {app}" if app else "notificações"


class _WaReadRx:
    """Ler UMA conversa com alguem dito ('le a conversa da Ana', 'o que o Marquinho me mandou?'): ler_whatsapp
    com conversa. Recebe o texto normalizado (sem maiusculas): o nome exato sai depois do texto original."""
    NOT_NAME = {"conversa", "conversas", "mensagem", "mensagens", "grupo", "hoje", "ontem", "semana", "manha", "tarde",
                "noite", "dia", "whatsapp", "whats", "zap", "voce", "ele", "ela", "pc", "brave", "chrome", "email"}

    @classmethod
    def search(cls, n: str):
        if not WA_READ_RE.search(n) or not WA_READ_CTX_RE.search(n) or WA_SEND_NOW_RE.search(n):
            return None
        for m in re.finditer(r"(?=\b(?:d[oa]|com(?: [oa])?|(?:que|se) [oa]|grupo(?: d[aoe]s?)?)\s+(?:minha |meu )?(\w{3,}))", n):
            if m.group(1) not in cls.NOT_NAME:
                return m
        return None


WA_READ_RX = _WaReadRx()
# e-mail depois do normalize ("e-mail" vira "e mail") e os verbos de leitura
MAIL_WORDS = r"(e ?mails?|gmail|outlook|caixa de entrada|inbox)"
MAIL_READ = (r"(ve|ver|veja|checa\w*|cheque|confer\w*|olha\w*|ler|le|leia|tem|tenho|chegou|chegaram|novos?|"
             r"importantes?|nao lidos?|recebi|quem (me )?mandou|resum\w*)")
# alarme/despertador (criar; cancelar e listar ficam com os lembretes)
ALARM_RX = re.compile(r"^(?!.*\b(cancel\w*|desativ\w*|desliga\w*|tira\w*|apaga\w*|remov\w*|quais|lista\w*|"
                      r"tem algum)\b).*\b(alarmes?|despertador\w*|me acord\w*|me desperta\w*)\b")


def alarm_text(text: str) -> str:
    """Tira o 'um/uma' de 'poe um alarme' (o leitor de horario achava que era 1 hora)."""
    return re.sub(r"(?i)\b(um|uma|o|a)\s+(alarme|despertador)", r"\2", text)


# pedido que claramente e de uma ferramenta: se ela nao foi usada, ele confere antes de responder
TOOL_HINTS = [
    ("criar_alarme", ALARM_RX),  # antes da rotina: "todo dia util as 6h me acorda" e alarme que se repete
    ("criar_rotina", ROUTINE_RX),  # antes de todas: "todo dia as 8h me fala o dolar" nao e buscar o dolar agora
    ("consultar_notas", re.compile(r"\b(minhas notas|meu segundo cerebro|segundo cerebro|obsidian|o que (eu )?(anotei|escrevi) sobre)\b")),
    ("ler_copiado", re.compile(r"\b(copiei|copiado|copiou|ctrl c|area de transferencia)\b")),
    # antes do WhatsApp: "tem notificacao do zap?" e a central de notificacoes do Windows (ler_tela("notificacoes"),
    # sem ferramenta nova: cada ferramenta a mais no prompt muda o comportamento do modelo de 4B no resto)
    ("ler_tela", NOTIF_RX),
    ("tempo", re.compile(r"\b(chov\w*|chuva|clima|temperatura|previsao do tempo|frio|calor|"
                         r"tempo (em|no|na|hoje|agora|amanha|ai|la|de))\b")),
    ("delegar", re.compile(r"\b(claude|codex)\b")),
    # ler antes de mandar: "ve se tem mensagem importante no whats" e leitura, nao envio
    ("ler_whatsapp", re.compile(r"\b(whats\w*|zap)\b.*\b(ve|ver|veja|checa\w*|cheque|olha\w*|ler|le|leia|tem|chegou|"
                                r"nova\w*|importante\w*|nao lida\w*|o que (falaram|mandaram))\b|"
                                r"\b(ve|ver|veja|checa\w*|cheque|olha\w*|ler|le|leia|tem|chegou|novas?|importante\w*)\b"
                                r".*\b(whats\w*|zap)\b")),
    ("ler_whatsapp", WA_READ_RX),  # ler uma conversa: "le a conversa da Ana", "o que o Marquinho me mandou?"
    ("whatsapp", re.compile(r"\b(whats\w*|zap)\b")),
    # ler a caixa de entrada: "tenho e-mail novo?", "chegou e-mail do banco?" (escrever/mandar e-mail nao e isso)
    ("ler_email", re.compile(rf"^(?!.*\b(mand(a|e|ar)|envi(a|e|ar)|escrev(e|a|er)|respond(e|a)|encaminh(a|e|ar))\b)"
                             rf"(.*\b{MAIL_WORDS}\b.*\b{MAIL_READ}\b|.*\b{MAIL_READ}\b.*\b{MAIL_WORDS}\b)")),
    ("buscar_web", re.compile(r"\b(dolar(es)?|euros?|bitcoins?|cotacao|preco\w*|quanto custa|quanto (ta|esta) (o|a)|"
                              r"na internet|na web|pesquis\w*|procura\w* (na|no|sobre)|noticia\w*|quem ganhou|"
                              r"resultado d[oa])\b|"
                              # conversao com valor: "300 dolares em reais", "10 milhas pra km" (a conta e feita la)
                              rf"\b(\d[\d.,]*|um|uma|dois|meio|cem|mil)\s*(mil\s+)?{CONV_UNITS}\b.*\b(em|para|pra|pro)\s+"
                              rf"{CONV_UNITS}\b|\bquant[oa]s? (reais|dolares|euros|libras|ienes|bitcoins?)\b.*\d")),
    ("buscar_web", FOOTBALL_RX),  # resultado, proximo jogo, placar, tabela (dados da ESPN, web.buscar)
    ("ler_tela", re.compile(r"\b(minha tela|na tela|aberto aqui|essa janela|nessa janela|nessa pagina|nessa aba|"
                            r"o que (ta|esta) aberto|o que (ta|esta) escrito)\b")),
    # arquivo do PC: "abre aquele PDF que baixei hoje", "qual o ultimo arquivo que baixei?"
    ("arquivos", re.compile(r"\b(pdfs?|planilhas?|arquivos?|boletos?|comprovantes?|curriculos?|que (eu )?(baixei|salvei)|"
                            r"ultimo download|meus downloads|pasta (de |dos? |das? |minha |meus |minhas )?(downloads?|"
                            r"documentos|imagens|fotos|videos|musicas|area de trabalho))\b")),
    ("midia", re.compile(r"\b(volume|musica|proxima musica|pausa a)\b")),
    ("criar_lembrete", re.compile(r"\b(me lembr\w*|me avis\w*|lembrete|timer)\b")),
    ("lista", LIST_RX),  # lista de compras/tarefas (depois do lembrete: "me lembra de ver a lista" e lembrete)
    # depois do lembrete: "me lembra da reuniao" e lembrete; "tenho reuniao amanha?" e leitura da agenda
    ("agenda", re.compile(r"\b(minha agenda|na agenda|da agenda|compromisso\w*|reunio\w*|reuniao|"
                          r"(o que|que que|oque) (eu )?tenho (marcado|agendado|pra|para|hoje|amanha|essa|esta|"
                          r"na|no|de)|tenho (algo|alguma coisa|algum evento) (marcad\w*|agendad\w*|hoje|amanha)|"
                          r"como (ta|esta|vai ser) (o meu dia|meu dia|minha semana|a minha semana))\b")),
]
# ferramentas so de leitura que o proprio Donnie chama se o modelo insistir em nao chamar (e a rotina, que so
# agenda o que o usuario disse com todas as letras e pode ser cancelada)
# (e a lista, que so recebe os itens que o usuario disse e e um arquivo de texto dele)
FORCEABLE = {"ler_copiado", "tempo", "ler_whatsapp", "ler_email", "buscar_web", "ler_tela", "agenda", "arquivos", "criar_rotina",
             "lista", "criar_alarme"}  # o alarme so agenda o horario que o usuario disse (e pode ser cancelado)


def force_args(name: str, text: str) -> dict:
    """Argumentos de uma chamada feita pelo proprio Donnie, tirados do que o usuario falou."""
    if name == "buscar_web":
        return {"pergunta": text}
    if name == "tempo":  # "tempo em Maceio", "chover em Belo Horizonte amanha"
        m = re.search(r"\b(?:em|no|na|de)\s+((?:[A-ZÀ-Ú][\w'-]+)(?:\s+(?:(?:d[oae]s?|del)\b|[A-ZÀ-Ú][\w'-]+))*)", text)
        args = {"cidade": re.sub(r"\s+(d[oae]s?|del)$", "", m.group(1).strip())} if m and normalize(m.group(1)) not in ("hoje", "amanha") else {}
        if re.search(r"\bdepois de amanh", normalize(text)):
            args["quando"] = "depois_de_amanha"
        elif "amanh" in normalize(text):
            args["quando"] = "amanha"
        return args
    if name == "agenda":  # o acoes.agenda_range entende a frase inteira ("tenho reuniao na sexta?")
        return {"quando": text}
    if name == "arquivos":  # o arquivos.entender tira tipo, data e nome da frase inteira (nunca abre programa)
        return {"busca": text, "abrir": bool(re.search(r"\babr(e|a|ir)\b", normalize(text)))}
    if name == "criar_rotina":  # "todo dia as 8h me fala o tempo" -> pedido, horario e dias tirados da frase
        return rotinas.do_texto(text) or {"pedido": text}
    if name == "criar_alarme":  # "me acorda as 7", "alarme daqui a 20 minutos", "todo dia util as 6h"
        text = alarm_text(text)
        said = normalize(text)
        m = re.search(r"\bdaqui a (\d+|um|uma|meia) ?(minutos?|horas?)\b", said)
        if m:
            n = {"um": 1, "uma": 1, "meia": 0.5}.get(m.group(1)) or float(m.group(1))
            return {"em_minutos": n * (60 if m.group(2).startswith("hora") else 1)}
        rot = rotinas.do_texto(text) or {}
        args = {"horario": rotinas.hora(text), "dias": rot.get("dias")}
        if "depois de amanh" in said:
            args["data"] = (__import__("datetime").date.today() + __import__("datetime").timedelta(days=2)).isoformat()
        return {k: v for k, v in args.items() if v}
    if name == "lista":  # "poe arroz e feijao na lista": acao, itens e nome tirados da frase
        return {k: v for k, v in (listas.do_texto(text) or {"acao": "ver"}).items() if v}
    if name == "ler_tela" and NOTIF_RX.search(normalize(text)):  # "tem notificacao do zap?": so desse app
        return {"janela": notif_window(text)}
    if name == "whatsapp":  # so abre a conversa: o texto da mensagem nunca e tirado daqui (nada e enviado)
        target = wa_target(text)
        return {"destino": target} if target else {}
    if name == "ler_whatsapp":  # "le a conversa da Ana": essa conversa; senao, a lista de conversas
        target = wa_read_target(text)
        return {"conversa": target} if target else {}
    return {}


# pedido de mensagem/conversa no WhatsApp ("manda mensagem pro Marquinho", "fala com a Ana no zap")
WA_SEND_RE = re.compile(r"\b(mand\w*|envi\w*|fal[ae]r? (com|pr[oa]|para)|avis\w*|respond\w*|escrev\w*|"
                        r"abr\w* a conversa|entr\w* na conversa|chama\w* (o|a)?)\b")
WA_SKIP = {"whatsapp", "whats", "zap", "brave", "chrome", "edge", "donnie", "pc", "mensagem", "voce", "ele", "ela"}
WA_KIN = r"(?:mae|mãe|pai|irma|irmã|irmao|irmão|esposa|marido|namorada|namorado|vo|vó|avo|avó|avô|tia|tio)"


def wa_target(text: str, trigger: re.Pattern | None = WA_SEND_RE) -> str:
    """O contato ou grupo que o usuario disse num pedido de WhatsApp ('' se nao da para saber com seguranca).
    Nomes vem com letra maiuscula na transcricao ("pro Marquinho"); parentes e grupos podem vir em minuscula."""
    if trigger is not None and not trigger.search(normalize(text)):
        return ""
    prep = r"\b(?:pr[oa]|para(?: [oa])?|com(?: [oa])?|a[oa]|d[oa])\s+"
    for m in re.finditer(prep + r"((?:[A-ZÀ-Ú][\w'-]+)(?:\s+(?:d[aoe]s?\s+)?[A-ZÀ-Ú][\w'-]+)*)", text):
        if normalize(m.group(1)).split()[0] not in WA_SKIP:
            return m.group(1)
    m = re.search(r"\bgrupo\s+(?:d[aoe]s?\s+)?([\wÀ-ú'-]{3,})", text, re.I)
    if m and normalize(m.group(1)) not in WA_SKIP:
        return m.group(1)
    m = re.search(prep + "(?:minha |meu )?(" + WA_KIN + r")\b", text, re.I)
    return m.group(1) if m else ""


# ler UMA conversa: "le a conversa da Ana", "o que o Marquinho me mandou?", "o que falaram no grupo da familia?"
# (precisa de palavra do WhatsApp ou de "me mandou/me disse": "o que o Lula falou" e noticia, nao conversa)
WA_READ_RE = re.compile(r"\b(le|ler|leia|ve|ver|veja|mostra\w*|olha\w*|checa\w*|confer\w*|resum\w*|o que|oque|que que)\b"
                        r".*\b(conversa|mensage\w*|falou|falaram|mandou|mandaram|disse|disseram|escreveu|escreveram|"
                        r"respondeu|responderam)\b")
WA_READ_CTX_RE = re.compile(r"\b(whats\w*|zap|conversa|mensage\w*|grupo|me (mandou|mandaram|falou|falaram|disse|"
                            r"disseram|escreveu|escreveram|respondeu|responderam))\b")
WA_SEND_NOW_RE = re.compile(r"\b(manda|mande|envia|envie|escreve|escreva|avisa|avise|responde|responda)\b")
_WA_SAID = r"\s+(?:me\s+|te\s+)?(?:mandou|mandaram|falou|disse|escreveu|respondeu)\b"


def wa_read_target(text: str) -> str:
    """O contato ou grupo cuja conversa o usuario quer LER ('' se nao for leitura de uma conversa)."""
    n = normalize(text)
    if not WA_READ_RE.search(n) or not WA_READ_CTX_RE.search(n) or WA_SEND_NOW_RE.search(n):
        return ""
    m = re.search(r"\b(?:que|se)\s+(?:o|a)\s+([A-ZÀ-Ú][\w'-]+(?:\s+[A-ZÀ-Ú][\w'-]+)*)" + _WA_SAID, text)
    if m and normalize(m.group(1)).split()[0] not in WA_SKIP:
        return m.group(1)
    m = re.search(r"\b(?:que|se)\s+(?:o|a)\s+(?:minha |meu )?(" + WA_KIN + ")" + _WA_SAID, text, re.I)
    if m:
        return m.group(1)
    return wa_target(text, trigger=None)


# responder a conversa que acabou de ser lida ou aberta: "responde ele dizendo que...", "fala pra ela que ..."
# (verbo no imperativo: "ve se ela respondeu" e leitura; sem ele/ela, so "responde que sim" conta)
WA_REPLY_RE = re.compile(r"\b(respond[ae]|mand[ae]|fal[ae]|diz|diga|avis[ae]|escrev[ae])\b"
                         r"(\s+(?:(?:pr[oa]|para|pra|a)\s+)?(?:ele|ela|eles|elas|dele|dela)\b)?")
WA_REPLY_RE_I = re.compile(WA_REPLY_RE.pattern, re.I)
WA_PRONOUNS = {"ele","ela", "eles", "elas", "dele", "dela", "pra ele", "pra ela", "para ele", "para ela"}
_WA_MSG_RES = (re.compile(r"(?i)\b(?:dizendo|falando|avisando|escrevendo|respondendo)\s+(?:que\s+)?(.+)$"),
               re.compile(r"(?i)\bque\s+(.+)$"), re.compile(r":\s*(.+)$"))


def _call_args(c: dict) -> dict:
    a = (c.get("function") or {}).get("arguments") or {}
    if isinstance(a, str):
        try:
            a = json.loads(a)
        except Exception:
            a = {}
    return a if isinstance(a, dict) else {}


def last_chat(messages: list[dict]) -> str:
    """A ultima conversa do WhatsApp lida ou aberta nesta conversa com o Donnie ('' se nenhuma)."""
    for m in reversed(messages):
        for c in reversed(m.get("tool_calls") or []) if m.get("role") == "assistant" else ():
            name = (c.get("function") or {}).get("name")
            a = _call_args(c)
            who = str(a.get("conversa") if name == "ler_whatsapp" else a.get("destino") if name == "whatsapp" else "")
            if who.strip() and normalize(who) not in WA_PRONOUNS:
                return who.strip()
    return ""


def wa_reply(text: str, messages: list[dict]) -> dict:
    """'Responde ele dizendo que eu confirmo' logo depois de ler/abrir uma conversa: {destino, mensagem} com o
    contato dessa conversa e o texto dito pelo usuario ({} se nao for isso). Pedido com nome vai pelo modelo."""
    n = normalize(text)
    m = WA_REPLY_RE.search(n)
    if not m or not (m.group(2) or m.group(1).startswith("respond")):
        return {}
    named = wa_target(text)
    if named and normalize(named) not in WA_PRONOUNS:
        return {}
    who = last_chat(messages)
    if not who:
        return {}
    orig = WA_REPLY_RE_I.search(text)  # o mesmo verbo no texto original (o texto da mensagem sai com acentos)
    tail = text[orig.end():] if orig else ""
    if not m.group(2) and not re.match(r"(?i)\s*,?\s*(?:que|dizendo|falando|avisando|escrevendo|respondendo|:)", tail):
        return {}  # "responde o Pedro que...", "responde a minha mae": outro contato, nao a conversa lida
    msg = ""
    for rx in _WA_MSG_RES:
        found = rx.search(tail)
        if found:
            msg = found.group(1)
            break
    msg = re.sub(r"(?i)\s+(?:n[oa]|pelo|pela)\s+(?:whats\w*|zap\w*)\b.*$", "", msg).strip().rstrip(".,;")
    return {"destino": who, "mensagem": (msg[:1].upper() + msg[1:]) if msg else ""}


def forceable(name: str | None, text: str) -> bool:
    """O proprio Donnie pode chamar essa ferramenta com argumentos tirados da fala? (leitura, rotina, ou so
    abrir a conversa do WhatsApp com o contato que o usuario disse, sem mensagem)"""
    return bool(name) and (name in FORCEABLE or (name == "whatsapp" and bool(wa_target(text))))


# argumentos que precisam ter aparecido na conversa (o modelo pequeno as vezes inventa uma cidade, um contato
# ou o texto de uma mensagem: "mensagem" exige que a maior parte das palavras tenha sido dita)
GROUNDED = {"tempo": ("cidade",), "whatsapp": ("destino", "mensagem"), "ler_whatsapp": ("conversa",),
            "delegar": ("projeto",), "fechar_app": ("nome",), "lista": ("itens",),
            "criar_lembrete": ("em_minutos", "horario"), "criar_rotina": ("horario",),
            "criar_alarme": ("em_minutos", "horario")}
# horario/minutos so valem se o usuario falou algum tempo (o modelo inventava "daqui a 10 minutos")
TIME_SAID_RE = re.compile(r"\d|\b(um|uma|dois|duas|tres|quatro|cinco|seis|sete|oito|nove|dez|onze|doze|quinze|vinte|"
                          r"trinta|quarenta|cinquenta|meia|meio dia|meia noite|minuto\w*|hora\w*|manha|tarde|noite|"
                          r"amanha|depois)\b")
# "nao tenho acesso", "nao consigo": recusa que pode ser falta de atencao as ferramentas que ele TEM
REFUSAL_RE = re.compile(r"\b(nao (tenho|tem) (acesso|como)|nao (consigo|posso|sei) (fazer|acessar|abrir|ler|ver|"
                        r"mandar|enviar|pedir|usar|controlar|criar|agendar)|ainda nao consigo|nao e possivel|"
                        r"sem acesso|nao tenho permissao|fora do meu alcance)\b")
# "vou fazer X" sem fazer tambem conta: o modelo pequeno as vezes promete em vez de chamar a ferramenta
TURN_CHECK_S = 0.35  # pausa em que ele avalia se voce terminou (Smart Turn + texto parcial)
MAX_PAUSE_S = 1.3  # se parecer que voce nao terminou, espera ate isso antes de encerrar
# frase terminando assim provavelmente continua ("abre o Brave e...")
DANGLING_RE = re.compile(r"\b(e|ou|mas|que|de|do|da|dos|das|o|a|os|as|um|uma|pra|para|pro|com|no|na|em|por|se|"
                         r"quando|porque|tipo|entao|ai|mais|meu|minha|seu|sua|esse|essa|isso|aquele|tambem|depois)$")
# mandar mensagem: nenhuma ferramenta do Donnie envia nada (so MCP poderia)
# resultado de ferramenta que significa "nao deu" (repetir a mesma chamada nao adianta)
FAIL_RE = re.compile(r"^(erro|falta|nao consegui|nao achei|nao sei|ainda nao sei|cidade desconhecida|repetida|"
                     r"precisa entrar|a ferramenta \w+ nao existe)|\bnao existe\b")
SEND_RE = re.compile(r"\b(enviei|enviada|enviado|mandei|mensagem (foi )?(enviada|mandada)|avisei|respondi)\b")
MAX_UTTER_S = 20
MIN_UTTER_S = 0.35
PRE_ROLL_S = 0.4
HISTORY_TURNS = 6
OLLAMA = "http://127.0.0.1:11434"
# modo GPU suave: o texto entra na placa em blocos menores (picos de carga menores; mesmo valor em
# todo o Donnie, senao o Ollama recarrega o modelo a cada troca)
NUM_BATCH = 128
LOCK_PORT = 47811

# jeitos como o reconhecimento de voz costuma escrever "Donnie"
JARVIS_VARIANTS = ["jarvis", "jarves", "jarvys", "jarviz", "javis", "jarbas", "jarvi", "djarvis", "giarvis", "charvis"]
# "Donnie" (o nome do projeto, de Donnie Darko) como o reconhecimento costuma escrever
DONNIE_VARIANTS = ["donnie", "donny", "doni", "donie", "dony", "donni", "donne", "donnye", "dhonnie"]
WAKE_RE = re.compile(r"\b(" + "|".join(JARVIS_VARIANTS) + r")\b")


def build_wake_re(word: str, extras: list[str] | None = None) -> re.Pattern:
    """Palavra de ativacao configuravel ("Donnie", "Sexta", "Alfred"...) + variantes extras do usuario."""
    base = normalize(word or "Donnie")
    words = [base] + [normalize(e) for e in (extras or []) if e and e.strip()]
    if base == "jarvis":
        words += JARVIS_VARIANTS
    if base == "donnie":
        # o nome novo + o antigo: ele continua atendendo por "Jarvis" enquanto voce se acostuma
        words += DONNIE_VARIANTS + JARVIS_VARIANTS
    words = sorted({w for w in words if w}, key=len, reverse=True)
    return re.compile(r"\b(" + "|".join(re.escape(w) for w in words) + r")\b")

# Tamanho da resposta: quanto menor, mais rapido ele responde e fala.
LENGTHS = {
    "curta": ("no maximo 1 frase curta", 70),
    "media": ("no maximo 2 ou 3 frases", 160),
    "longa": ("ate 6 frases, se precisar", 380),
}

DEFAULTS = {
    "tarefas_voz": True,  # tarefa vencida toca som e fala (testado em 16/12 sem crash; o toast do Windows e que ficou desligado)
    "celular_ligado": False,  # falar pelo celular (mesmo Wi-Fi): desligado ate voce ligar nos Ajustes
    "celular_token": "",  # segredo do link/QR do celular (so neste PC)
    "atalho_falar": True,  # Ctrl+Alt+D: o proximo som vira pedido, sem dizer Donnie
    "atalho_busca": True,  # Alt+Espaco abre o painel direto na aba Buscar
    "clip_on": True,  # guardar o historico de copiados (so texto, so na memoria)
    "tabs_off": [],  # abas do painel que o usuario escondeu (Agora e Ajustes nunca saem)
    "voice_speed": 1.0,  # ElevenLabs aceita 0.7 a 1.2
    "length": "curta",
    "model": "",  # vazio = default_model do OpenJarvis
    "sensitivity": 3.0,  # limiar = ruido de fundo x sensibilidade (menor = mais sensivel)
    "followup_s": 8.0,
    "muted": False,
    "always_on_top": True,
    "beep": True,  # bipe ao ouvir "Donnie"
    "island_engine": "rust",  # rust (ilha/donnie-ilha.exe) | python (hud_ilha.py)
    "acc_font": 0, "acc_contrast": False, "acc_motion": False, "acc_glass": False, "acc_color": False, "acc_big": False,  # acessibilidade do app
    "simple": False, "orb_color": "perola", "orb_eyes": "redondos", "app_welcome": False,  # modo simples, aparencia do orbe, passo a passo do app
    "vault": "",  # pasta do cofre do Obsidian (vazio = acha sozinho)
    "nome": "",  # como o Donnie te chama na tela Inicio
    "island_anchor": "baixo-direita",  # canto da Dynamic Island: topo|baixo - esquerda|centro|direita
    "hud_x": None,  # (antigo) posicao livre da luz
    "hud_y": None,
    # --- Inteligencia de voz (aprendizado passivo)
    "mic_device": "",  # nome do microfone ("" = padrao do Windows)
    "learning": False,  # liga/desliga o aprendizado (sempre comeca desligado...)
    "learning_autostart": False,  # ...a menos que isto esteja ligado
    "whisper_model": "base",  # base (leve) ou small (mais preciso)
    "whisper_threads": 6,  # nucleos do reconhecimento de fala (6 = todos os nucleos fisicos do Ryzen 5 3600)
    "turn_patience": 1.3,  # segundos que ele espera numa pausa quando a frase parece incompleta
    "stt_engine": "parakeet",  # parakeet (rapido e preciso, CPU) | whisper
    "think": "auto",  # auto (pensa em acoes e correcoes) | sempre | nunca
    "brain": "auto",  # auto (Groq se houver chave, senao local) | groq | local
    "cloud_private": False, "textos": "", "habito_agua": 0, "habito_pausa": 0,  # deixa conversa com WhatsApp/e-mail/tela ir para a nuvem
    "wake_reply": False,  # dizer "Oi! Pode falar." quando chamam so o nome (desligado: so o som, mais rapido)
    "learn_pause_fullscreen": True,
    "learn_cpu_max": 70,
    "learn_ram_min_gb": 2.0,
    # --- Sons
    "sound_pack": "vidro",  # vidro, suave, digital, nenhum
    "sound_volume": 0.55,
    "sound_end": True,  # som quando termina de ouvir voce
    "sound_errors": True,
    "sound_ready": False,  # som quando o Donnie liga
    # --- Modos
    "mode_opts": {},  # opcoes que o usuario mudou em cada modo
    "game_auto": True,  # entra no modo Jogo sozinho com jogo em tela cheia
    "hotkey": True,  # Ctrl+Alt+J: aperte para falar, em qualquer modo
    # --- Bom dia, o que aconteceu?
    "briefing_auto": "volta",  # volta (ao voltar ao PC de manha), horario, pedido (so quando eu pedir)
    "briefing_time": "08:00",
    "briefing_speak": True,  # le o resumo em voz alta
    "briefing_overlay": True,  # mostra o HUD do bom dia na tela quando voce esta na frente do PC
    "weather_city": "",  # cidade para o tempo no bom dia (vazio = sem tempo; usa a Open-Meteo, sem chave)
    "weather_geo": {},
    "briefing_sources": {},  # fontes desligadas pelo usuario: {"email": false, ...}
    "notif_exclude": [],  # apps cujas notificacoes ficam de fora
    "ics_urls": [],  # links ICS privados da agenda (Google/Outlook)
    "imap": {},  # (antigo) uma conta IMAP; as novas ficam em email_accounts
    "email_accounts": [],  # contas de e-mail (conexoes.py): senha/token criptografados com a conta do Windows
    "last_briefing": 0.0,
    # --- Identidade
    "wake_word": "Donnie",  # como chamar o assistente (pode ser qualquer nome)
    "wake_extras": [],  # jeitos como o reconhecimento escreve o nome errado ("sesta" para "Sexta")
    "tts_engine": "auto",  # auto | elevenlabs | windows (vozes do proprio Windows, sem instalar nada)
    "windows_voice": "",  # vazio = primeira voz em portugues
    "onboarded": False,  # primeira execucao guiada ja feita?
    # --- Acoes
    "actions_enabled": True,
    "actions_perm": {},  # por categoria: auto | perguntar | bloquear (padrao em acoes.DEFAULT_PERM)
    "mcp_enabled": {},  # servidor MCP -> ligado (padrao: ligado, mas so entra quando voce cita o nome)
    "mcp_aliases": {},  # servidor -> outros nomes que o ativam (ex.: {"playwright": ["navegador automatico"]})
    "mind_enabled": True,  # mente: reflete e pesquisa sozinho quando o PC esta parado
    "mind_initiative": True,  # conta o que descobriu quando voce volta (de dia, no maximo 2x por dia)
    "notes_dir": "",  # vazio = E:\OpenJarvis\notas (pode ser a pasta do seu Obsidian)
    "project_roots": [r"E:\Trabalho"],
    "project_open": "explorer",  # explorer | vscode | cursor
    "delegate_edits": False,  # agentes podem editar arquivos? (padrao: so leitura)
}

YES_RE = re.compile(r"\b(sim|pode|claro|manda|confirmo|faz|faca|ok|beleza|bora|isso|positivo|com certeza)\b")
NO_RE = re.compile(r"\b(nao|cancela|cancelar|deixa|esquece|negativo|para)\b")

BRIEF_RE = re.compile(r"\b(bom dia|o que aconteceu|o que rolou|resumo da noite|resumo do dia|me atualiza|novidades)\b")

# Estados mostrados no painel
AGUARDANDO = "aguardando"
OUVINDO = "ouvindo"
ENTENDENDO = "entendendo"
PENSANDO = "pensando"
FALANDO = "falando"
PAUSADO = "pausado"
ERRO = "erro"
INICIANDO = "iniciando"


def load_settings() -> dict:
    s = dict(DEFAULTS)
    try:
        s.update(json.loads(SETTINGS_FILE.read_text(encoding="utf-8-sig")))  # -sig: aceita arquivo com BOM
    except Exception:
        log.exception("ajustes.json invalido; usando os padroes")
    return s


def save_settings(s: dict) -> None:
    try:
        s = {k: v for k, v in s.items() if not k.startswith("_")}  # chaves "_" sao so de execucao
        SETTINGS_FILE.write_text(json.dumps(s, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception:
        log.exception("nao consegui salvar ajustes")


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9 ]+", " ", text).strip()


def strip_wake(text: str, rx: re.Pattern = WAKE_RE) -> str:
    norm = normalize(text)
    m = rx.search(norm)
    if not m:
        return norm
    return re.sub(r"\s+", " ", (norm[: m.start()] + " " + norm[m.end():]).strip())


def list_models() -> list[str]:
    try:
        with urllib.request.urlopen(f"{OLLAMA}/api/tags", timeout=5) as r:
            return sorted(m["name"] for m in json.load(r).get("models", []))
    except Exception:
        return []


def list_mics() -> list[str]:
    """Microfones de entrada (so a API de audio padrao, sem duplicatas)."""
    try:
        default_in = sd.default.device[0]
        api = sd.query_devices(default_in)["hostapi"] if default_in is not None and default_in >= 0 else 0
        names = []
        for d in sd.query_devices():
            if d["max_input_channels"] > 0 and d["hostapi"] == api and d["name"] not in names:
                names.append(d["name"])
        return names
    except Exception:
        return []


def _mic_index(name: str):
    if not name:
        return None
    try:
        api = sd.query_devices(sd.default.device[0])["hostapi"]
        for i, d in enumerate(sd.query_devices()):
            if d["name"] == name and d["max_input_channels"] > 0 and d["hostapi"] == api:
                return i
    except Exception:
        pass
    return None


def beep(kind: str) -> None:
    try:
        import winsound

        if kind == "wake":
            winsound.Beep(880, 90)
            winsound.Beep(1320, 110)
        elif kind == "erro":
            winsound.Beep(300, 250)
    except Exception:
        pass




__all__ = ["AGUARDANDO", "ALARM_RX", "BLOCK", "BRIEF_RE", "CLAIM_RE", "CLAIM_TOOL", "CONV_UNITS", "Callable", "DANGLING_RE", "DEFAULTS", "DONNIE_VARIANTS", "ECHO_STATE_RE", "ENTENDENDO", "ERRO", "FAIL_RE", "FALANDO", "FOOTBALL_RX", "FORCEABLE", "GROUNDED", "HERE", "HISTORY_TURNS", "INICIANDO", "JARVIS_VARIANTS", "LENGTHS", "LIST_RX", "LOCK_PORT", "LOG_FILE", "MAIL_READ", "MAIL_WORDS", "MAX_PAUSE_S", "MAX_UTTER_S", "MIN_UTTER_S", "NOTIF_RX", "NO_RE", "NUM_BATCH", "OLLAMA", "OUVINDO", "PAUSADO", "PENSANDO", "PRE_ROLL_S", "Path", "REFUSAL_RE", "ROUTINE_RX", "SAMPLE_RATE", "SEND_RE", "SETTINGS_FILE", "SILENCE_END_S", "STOP_FILE", "TIME_SAID_RE", "TOOL_HINTS", "TURN_CHECK_S", "WAKE_RE", "WA_KIN", "WA_PRONOUNS", "WA_READ_CTX_RE", "WA_READ_RE", "WA_READ_RX", "WA_REPLY_RE", "WA_REPLY_RE_I", "WA_SEND_NOW_RE", "WA_SEND_RE", "WA_SKIP", "YES_RE", "_FootballRx", "_ListRx", "_RoutineRx", "_WA_MSG_RES", "_WA_SAID", "_WaReadRx", "_call_args", "_mic_index", "alarm_text", "alarme", "beep", "build_wake_re", "deque", "force_args", "forceable", "futebol", "json", "last_chat", "list_mics", "list_models", "listas", "load_settings", "log", "logging", "normalize", "notif_window", "notificacoes", "np", "os", "queue", "re", "rotinas", "save_settings", "sd", "socket", "strip_wake", "sys", "threading", "time", "unicodedata", "urllib", "wa_read_target", "wa_reply", "wa_target"]
