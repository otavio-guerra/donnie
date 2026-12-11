"""Donnie por voz, sempre ouvindo (motor).

Fica escutando o microfone. Quando ouve "Donnie" ("oi Donnie", "bom dia
Donnie", "fala Donnie, tudo bem?"), responde com o modelo local do Ollama e
fala a resposta com a voz configurada no OpenJarvis (ElevenLabs). Depois de
responder, escuta mais alguns segundos para continuar a conversa sem repetir
"Donnie".

O painel visual (jarvis_painel.py) usa a classe Assistant daqui. Rodando este
arquivo direto, o Donnie funciona sem janela.

Ligar:   Iniciar_Jarvis.vbs  (abre o painel; tambem roda ao entrar no Windows)
Parar:   Parar_Jarvis.cmd    (cria o arquivo PARAR; o assistente encerra sozinho)
Ajustes: ajustes.json        (salvo pelo painel)
Log:     jarvis_voz.log
"""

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

HERE = Path(__file__).resolve().parent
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
    "voice_speed": 1.0,  # ElevenLabs aceita 0.7 a 1.2
    "length": "curta",
    "model": "",  # vazio = default_model do OpenJarvis
    "sensitivity": 3.0,  # limiar = ruido de fundo x sensibilidade (menor = mais sensivel)
    "followup_s": 8.0,
    "muted": False,
    "always_on_top": True,
    "beep": True,  # bipe ao ouvir "Donnie"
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


# ---------------------------------------------------------------- microfone
class Mic:
    def __init__(self, assistant: "Assistant") -> None:
        self.a = assistant
        device = _mic_index(assistant.settings.get("mic_device", ""))
        self.stream = sd.InputStream(
            samplerate=SAMPLE_RATE, channels=1, dtype="int16", blocksize=BLOCK, device=device
        )
        self.stream.start()
        self.noise = self._calibrate()

    def close(self) -> None:
        try:
            self.stream.stop()
            self.stream.close()
        except Exception:
            pass

    @staticmethod
    def _rms(block: np.ndarray) -> float:
        return float(np.sqrt(np.mean(block.astype(np.float32) ** 2)) + 1e-9)

    def _calibrate(self) -> float:
        levels = []
        for _ in range(int(1.5 * SAMPLE_RATE / BLOCK)):
            data, _ = self.stream.read(BLOCK)
            levels.append(self._rms(data[:, 0]))
        noise = max(float(np.percentile(levels, 70)), 20.0)
        log.info("ruido de fundo=%.0f", noise)
        return noise

    @property
    def threshold(self) -> float:
        return max(self.noise * float(self.a.settings["sensitivity"]), 150.0)

    def flush(self) -> None:
        avail = self.stream.read_available
        if avail:
            self.stream.read(avail)

    # ------------------------------------------------ escuta nova: Silero VAD + Smart Turn + texto parcial
    def _vad_ready(self) -> bool:
        if getattr(self, "_vad", None) is None and not getattr(self, "_vad_failed", False):
            try:
                import escuta

                self._vad = escuta.StreamVAD()
                self._turn = escuta.TurnDetector()
            except Exception:
                log.exception("Silero/Smart Turn indisponiveis; usando o volume do microfone")
                self._vad_failed = True
        return getattr(self, "_vad", None) is not None

    @property
    def vad_threshold(self) -> float:
        # sensibilidade 1.5 (muito sensivel) .. 8 (pouco) -> limiar de voz 0.30 .. 0.70
        s = float(self.a.settings.get("sensitivity", 3.0))
        return min(0.7, max(0.3, 0.3 + (s - 1.5) / 6.5 * 0.4))

    def next_utterance(self, timeout: float | None = None,
                       on_start: Callable[[], None] | None = None, max_s: float | None = None) -> np.ndarray | None:
        """Espera uma fala completa. Voce pode pausar no meio: ele so encerra quando a frase parece acabada.
        max_s: corta trechos longos (som de fundo continuo, como uma live tocando) para o nome nao se perder."""
        if not self._vad_ready():
            return self._next_utterance_rms(timeout, on_start)
        vad, turn = self._vad, self._turn
        vad.reset()
        pre = deque(maxlen=int(PRE_ROLL_S * SAMPLE_RATE / BLOCK))
        frames: list[np.ndarray] = []
        speaking, voiced, silent, hot = False, 0, 0, 0
        checked_at = -1
        self.spec = None  # (audio, texto) transcrito durante a pausa: reaproveitado no final
        thr = self.vad_threshold
        blk = BLOCK / SAMPLE_RATE
        start = time.monotonic()
        while True:
            if self.a.should_stop() or self.a._reload_mic or self.a._reload_whisper:
                return None
            data, _ = self.stream.read(BLOCK)
            block = data[:, 0].astype(np.float32) / 32768.0
            if self.a.settings["muted"] and not self.a.force_listen.is_set():
                self.a.level = 0.0
                speaking, frames, silent, hot = False, [], 0, 0
                pre.clear()
                if timeout is not None and time.monotonic() - start > timeout:
                    return None
                continue
            p = vad(block)
            self.a.level = min(1.0, max(p, self._rms(data[:, 0]) / (self.threshold * 2.5)) if p > 0.2 else 0.0)
            if not speaking:
                pre.append(block)
                hot = hot + 1 if p > thr else 0
                if hot >= 2:  # 64 ms de voz de verdade (nao estalo, nao teclado)
                    speaking, frames, silent, voiced = True, list(pre), 0, hot
                    if on_start:
                        on_start()
                elif timeout is not None and time.monotonic() - start > timeout:
                    return None
                continue
            frames.append(block)
            if p > thr - 0.15:
                silent, voiced = 0, voiced + 1
                checked_at = -1
                self.spec = None
                if len(frames) * blk >= (max_s or MAX_UTTER_S):  # fala sem pausa nenhuma: entrega mesmo assim
                    return np.concatenate(frames)
                continue
            silent += 1
            pause = silent * blk
            too_long = len(frames) * blk >= (max_s or MAX_UTTER_S)
            if voiced * blk < MIN_UTTER_S and pause > 0.5:  # so um barulho curto
                speaking, frames, silent, hot, voiced = False, [], 0, 0, 0
                pre.clear()
                vad.reset()
                continue
            patience = float(self.a.settings.get("turn_patience", MAX_PAUSE_S))
            if pause >= TURN_CHECK_S and checked_at < 0 or too_long:
                checked_at = silent
                audio = np.concatenate(frames)
                done_p = turn(audio)
                text = self.a._stt_text(audio)  # especulativo: se voce nao voltar a falar, ja e o texto final
                self.spec = (audio, text)
                dangling = bool(DANGLING_RE.search(normalize(text))) if text else not text
                # so encerra rapido com bastante certeza; na duvida espera (cortar voce e pior que 1 s a mais)
                self._wait = (patience + 0.6) if dangling else (0 if done_p >= 0.75 else patience)
                self._recheck = not dangling and 0.3 <= done_p < 0.75
                log.info("pausa: fim=%.2f pendurada=%s -> %s", done_p, dangling,
                         "encerra" if not self._wait else f"espera ate {self._wait:.1f}s")
                if not self._wait or too_long:
                    return audio
            elif checked_at >= 0 and self._recheck and pause >= TURN_CHECK_S + 0.4:
                self._recheck = False  # meio da espera: reavalia com mais silencio no fim
                if turn(np.concatenate(frames)) >= 0.5:
                    return self.spec[0] if self.spec else np.concatenate(frames)
            elif checked_at >= 0 and pause >= self._wait:
                return self.spec[0] if self.spec else np.concatenate(frames)  # so silencio depois: reaproveita

    def _next_utterance_rms(self, timeout: float | None = None,
                            on_start: Callable[[], None] | None = None) -> np.ndarray | None:
        pre = deque(maxlen=int(PRE_ROLL_S * SAMPLE_RATE / BLOCK))
        frames: list[np.ndarray] = []
        speaking = False
        silent = 0
        end_blocks = int(SILENCE_END_S * SAMPLE_RATE / BLOCK)
        max_blocks = int(MAX_UTTER_S * SAMPLE_RATE / BLOCK)
        start = time.monotonic()
        while True:
            if self.a.should_stop() or self.a._reload_mic or self.a._reload_whisper:
                return None
            data, _ = self.stream.read(BLOCK)
            block = data[:, 0]
            if self.a.settings["muted"] and not self.a.force_listen.is_set():
                self.a.level = 0.0
                speaking, frames, silent = False, [], 0
                pre.clear()
                if timeout is not None and time.monotonic() - start > timeout:
                    return None
                continue
            rms = self._rms(block)
            thr = self.threshold
            self.a.level = min(rms / (thr * 2.5), 1.0)
            loud = rms > thr
            if not speaking:
                pre.append(block)
                if loud:
                    speaking = True
                    frames = list(pre)
                    silent = 0
                    if on_start:
                        on_start()
                elif timeout is not None and time.monotonic() - start > timeout:
                    return None
                continue
            frames.append(block)
            silent = 0 if loud else silent + 1
            if silent >= end_blocks or len(frames) >= max_blocks:
                audio = np.concatenate(frames).astype(np.float32) / 32768.0
                if len(audio) / SAMPLE_RATE < MIN_UTTER_S:
                    speaking, frames, silent = False, [], 0
                    pre.clear()
                    continue
                return audio


# ---------------------------------------------------------------- fala progressiva
class Speaker:
    """Fala a primeira frase assim que o modelo a escreve; o resto vai junto quando ele termina.
    Frases que afirmam uma acao ficam presas (gate) ate alguma ferramenta rodar de verdade."""

    def __init__(self, assistant: "Assistant") -> None:
        self.a = assistant
        assistant._interrupt = False  # uma interrupcao antiga nao pode calar a resposta nova
        self.buf = ""
        self.first = True
        self.spoken: list[str] = []
        self.held: list[str] = []
        self.gate: Callable[[str], bool] = lambda s: True
        self.q: queue.Queue = queue.Queue()
        self.t = threading.Thread(target=self._run, name="fala", daemon=True)
        self.t.start()

    def feed(self, delta: str) -> None:
        self.buf += delta
        if self.first:  # primeira frase: sai na hora (o resto espera para nao picotar a voz)
            m = re.match(r"\s*(.{8,}?[.!?…])\s", self.buf, re.S)
            if m:
                self._emit(m.group(1))
                self.buf = self.buf[m.end():]
                self.first = False

    def say(self, text: str) -> None:
        self.flush()
        self._emit(text, force=True)

    def say_if_silent(self, text: str) -> None:
        """Fim da resposta: fala o que sobrou no buffer; se nada saiu no streaming, fala a resposta final."""
        self.flush()
        if not self.spoken:
            self._emit(text, force=True)

    def flush(self) -> None:
        if self.buf.strip():
            self._emit(self.buf)
        self.buf = ""

    def _emit(self, text: str, force: bool = False) -> None:
        s = Assistant._clean(text)
        if not s:
            return
        if not force and not self.gate(s):
            self.held.append(s)
            return
        self.spoken.append(s)
        self.q.put(s)

    def release_held(self) -> None:
        held, self.held = self.held, []
        for s in held:
            self.spoken.append(s)
            self.q.put(s)

    def drop_held(self) -> None:
        self.held = []
        self.buf = ""

    def _run(self) -> None:
        while True:
            s = self.q.get()
            if s is None:
                return
            if getattr(self.a, "_interrupt", False):
                continue
            try:
                self.a._set_state(FALANDO)
                self.a._say(s)
            except Exception as e:
                log.exception("falha na voz")
                self.a.events.add("erro", "Não consegui falar a resposta", str(e))

    def finish(self) -> None:
        self.flush()
        self.q.put(None)
        self.t.join(timeout=120)


# ---------------------------------------------------------------- assistente
class Assistant:
    """Motor de voz. Chama on_event(tipo, dados) a cada mudanca de estado."""

    def __init__(self, on_event: Callable[[str, object], None] | None = None) -> None:
        self.on_event = on_event or (lambda kind, data: None)
        self.settings = load_settings()
        # o aprendizado so comeca ligado se o usuario pediu inicio automatico
        self.settings["learning"] = bool(self.settings.get("learning_autostart"))
        self._reload_mic = False
        self._reload_whisper = False
        self.last_stt_ts = 0.0
        self.whisper_name = ""
        self.tts = None  # definido no setup (o painel pode perguntar antes)
        self.voice_id = ""
        # --- modos
        self.mode = "normal"
        self.mode_auto = False  # True quando entrou sozinho (ex.: jogo em tela cheia)
        self.recording = None  # gravacao de reuniao/aula em andamento
        self.pc_audio = None
        self.finalizing = ""  # texto de progresso enquanto gera a ata
        self._stt_lock = threading.Lock()
        self.settings["_mode_no_learning"] = False
        self.default_model = "qwen3:4b-instruct-2507-q4_K_M"
        from voz_aprendizado import Learner

        from eventos import EventLog

        db = __import__("oj_compat").data_dir() / "memory.db"
        self.events = EventLog(db)
        self.learner = Learner(
            db, self.settings, model_fn=lambda: self.default_model,
            busy_fn=lambda: self.state not in (AGUARDANDO, PAUSADO),
            on_consolidated=self._on_consolidated)
        from acoes import Actions

        self.actions = Actions(self, db, db.parent)
        self._awaiting = None  # acao esperando "sim" ou "nao"
        self._paused: dict | None = None  # conversa com ferramentas parada esperando essa confirmacao
        self._turn_lock = threading.RLock()  # voz e texto (app) nunca respondem ao mesmo tempo
        from mcp_cliente import MCPHub

        self.mcp = MCPHub(self.settings)  # Desigma e outros servidores MCP, ligados so quando citados
        self.level = 0.0
        self.state = INICIANDO
        from cerebro import Brain

        self.brain = Brain(db.parent / "memoria_trabalho.json")  # conversa + acoes + tarefa em andamento
        from mente import Mind

        self.mind = Mind(self, db, db.parent)  # memoria longa, reflexao, curiosidade, propostas
        from evolucao import Evolution

        self.evolution = Evolution(self, self.mind)  # propostas viram codigo so com a sua aprovacao
        from revisao import Reviews

        self.reviews = Reviews(db, db.parent)  # mudancas dos agentes: copia separada + sua revisao
        t = self.brain.task
        if t and str(t.get("question", "")).startswith("Posso"):
            # o "Posso ...?" de antes de reiniciar/travar nao vale mais: nada foi feito
            t["log"] = (t.get("log") or []) + ["(o Donnie reiniciou antes da confirmacao: NADA foi feito)"]
            t["question"], t["done"] = "", True
            self.brain.save()
        self.force_listen = threading.Event()
        self._stop = threading.Event()
        self._speaking = False
        # o som pausa enquanto ele fala ou ouve (para o "para" ser entendido)
        self.alarm = alarme.Alarm(on_end=self._alarm_ended,
                                  hold=lambda: self.state in (FALANDO, OUVINDO) or self.force_listen.is_set())

    # -- alarme (toca ate mandar parar)
    def start_alarm(self, label: str) -> None:
        if not self.alarm.ring(label):
            return
        self.events.add("acao", f"{label} tocando", "Diga “para” ou “soneca”, ou toque em Parar no painel.",
                        pending=True, source="alarme")
        self.on_event("alarm", label)
        h, m = time.localtime().tm_hour, time.localtime().tm_min
        why = re.search(r"\((.+)\)$", label)
        hora_dita = f"{h} e {m}" if m else f"{h} {'hora' if h == 1 else 'horas'}"
        self.say_async(f"Alarme! São {hora_dita}." + (f" {why.group(1).capitalize()}." if why else ""))

    def _alarm_ended(self, label: str, reason: str) -> None:
        self.events.resolve_kind("acao", "alarme")
        self.on_event("alarm", None)
        if reason == "sem_resposta":
            self.events.add("acao", f"{label}: ninguém desligou", f"Toquei {alarme.RING_MAX_S // 60} minutos e parei sozinho.",
                            pending=True, source="lembrete")

    def alarm_command(self, text: str) -> bool:
        """Enquanto o alarme toca: 'para', 'ja acordei', 'soneca', 'mais 10 minutos' (com ou sem o nome)."""
        if not self.alarm.ringing:
            return False
        cmd = alarme.command(normalize(strip_wake(text, self.wake_re)))
        if not cmd:
            return False
        if cmd[0] == "soneca":
            self.snooze_alarm(cmd[1])
        else:
            self.stop_alarm()
        return True

    def stop_alarm(self) -> None:
        if self.alarm.stop("parado"):
            log.info("alarme desligado")
            self.say_async("Alarme desligado.")

    def snooze_alarm(self, minutes: int = alarme.SNOOZE_DEFAULT) -> None:
        label = self.alarm.stop("soneca")
        if label:
            self.actions.snooze(label, int(minutes))
            log.info("soneca de %s min", minutes)
            self.say_async(f"Soneca de {int(minutes)} minuto{'s' if int(minutes) != 1 else ''}.")

    # -- controle vindo do painel
    def update_setting(self, key: str, value) -> None:
        self.settings[key] = value
        saved = dict(self.settings)
        saved["learning"] = False  # nunca religa sozinho na proxima vez sem autostart
        save_settings(saved)
        if key == "muted":
            self._set_state(PAUSADO if value else AGUARDANDO)
        elif key == "mic_device":
            self._reload_mic = True
        elif key in ("whisper_model", "whisper_threads", "stt_engine"):
            self._reload_whisper = True
        elif key == "learning":
            log.info("aprendizado passivo %s pelo usuario", "LIGADO" if value else "desligado")
        self._log_setting(key, value)

    def stop(self) -> None:
        rec, self.recording = self.recording, None
        if rec and rec.segments:  # desligando no meio de uma gravacao: salva a transcricao na hora
            try:
                import modos

                base = __import__("oj_compat").data_dir()
                path, _ = modos.save(rec, {"titulo": f"{rec.kind} interrompida",
                                           "resumo": "O Donnie foi desligado durante a gravação. "
                                                     "A transcrição completa está no arquivo ao lado."}, base)
                self.events.add("modo", "Gravação salva ao desligar",
                                "A ata não foi gerada, mas a transcrição está guardada.", pending=True,
                                meta={"path": str(path)})
            except Exception:
                log.exception("salvar gravacao ao desligar")
        self._stop.set()
        self.learner.stop()
        self.interrupt_speech()
        try:
            self.mcp.stop_all()
        except Exception:
            pass

    # -- identidade
    @property
    def name(self) -> str:
        return (self.settings.get("wake_word") or "Donnie").strip()

    @property
    def wake_re(self) -> re.Pattern:
        key = (self.name, tuple(self.settings.get("wake_extras") or []))
        if getattr(self, "_wake_key", None) != key:
            self._wake_key, self._wake_rx = key, build_wake_re(*key[:1], list(key[1]))
        return self._wake_rx

    def _fix_wake(self, text: str) -> str:
        """Nome escrito parecido pelo reconhecimento ("Jervis", "Járvis", "Djarvis") vira o nome certo.
        So nas 4 primeiras palavras (onde a gente chama) e com som bem parecido, para nao pegar conversa."""
        if self.wake_re.search(normalize(text)):
            return text
        import difflib

        target = normalize(self.name)
        words = text.split()
        for i, w in enumerate(words[:4]):
            n = normalize(w)
            if len(n) >= 4 and difflib.SequenceMatcher(None, n, target).ratio() >= 0.72:
                log.info("nome reconhecido por aproximacao: %r", n)
                words[i] = re.sub(r"[\w-]+", self.name, w, count=1)
                return " ".join(words)
        return text

    # -- modos
    def opt(self, key: str, default=None):
        """Opcao do modo atual (cai no ajuste normal se o modo nao mexe nela)."""
        import modos

        return modos.mode_options(self.settings, self.mode).get(key, default)

    def set_mode(self, mode: str, auto: bool = False) -> None:
        import modos

        if mode not in modos.MODES or mode == self.mode:
            return
        if self.recording:  # saindo de reuniao/aula: gera o resultado em segundo plano
            self.finish_recording()
        prev = self.mode
        self.mode = mode
        self.mode_auto = auto
        opts = modos.mode_options(self.settings, mode)
        self.settings["_mode_no_learning"] = opts.get("learning", True) is False
        if mode in modos.RECORDING_MODES:
            self._start_recording(mode, opts)
        name = modos.MODES[mode]["nome"]
        if mode == "normal":
            self.events.add("modo", f"Voltei ao modo Normal", f"Saí do modo {modos.MODES[prev]['nome']}.")
        else:
            self.events.add("modo", f"Modo {name} ligado" + (" automaticamente" if auto else ""),
                            modos.MODES[mode]["desc"])
        self.sound("modo_on" if mode != "normal" else "modo_off")
        self.on_event("mode", mode)
        log.info("modo: %s%s", mode, " (automatico)" if auto else "")
        if mode == "jogo":  # libera a placa de video para o jogo (o modelo volta sozinho no proximo pedido)
            threading.Thread(target=self._unload_model, daemon=True).start()
        elif prev == "jogo":
            self._warm_t = 0.0
            self._warm_model()  # saiu do jogo: ja deixa o modelo pronto

    def _unload_model(self) -> None:
        try:
            model = self.settings.get("model") or self.default_model
            req = urllib.request.Request(f"{OLLAMA}/api/generate", data=json.dumps(
                {"model": model, "keep_alive": 0}).encode(), headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=20).read()
            log.info("modelo descarregado da placa de video (modo jogo)")
        except Exception as e:
            log.info("nao consegui descarregar o modelo: %s", e)

    def set_mode_option(self, mode: str, key: str, value) -> None:
        opts = dict(self.settings.get("mode_opts") or {})
        mo = dict(opts.get(mode, {}))
        mo[key] = value
        opts[mode] = mo
        self.update_setting("mode_opts", opts)
        if mode == self.mode:
            self.settings["_mode_no_learning"] = self.opt("learning", True) is False

    def _start_recording(self, kind: str, opts: dict) -> None:
        import modos

        self.recording = modos.Recording(kind, opts)
        if opts.get("capture_pc", True):
            rec = self.recording

            def pc_utterance(audio) -> None:
                if self.recording is rec and not rec.paused:
                    text = self._transcribe(audio)
                    rec.add("Outros" if kind == "reuniao" else "Áudio", text)
                    self.on_event("rec_line", text)

            self.pc_audio = modos.PcAudio(pc_utterance, lambda: self.should_stop() or self.recording is not rec)
            self.pc_audio.start()
        log.info("gravacao de %s iniciada (mic=%s, pc=%s)", kind, opts.get("capture_mic"), opts.get("capture_pc"))

    def pause_recording(self, on: bool) -> None:
        if self.recording:
            self.recording.pause(on)
            if self.pc_audio:
                self.pc_audio.paused = on

    def finish_recording(self, discard: bool = False) -> None:
        rec, self.recording, self.pc_audio = self.recording, None, None
        if not rec:
            return
        rec.end()  # congela a duracao (a ata mostra o tempo real gravado)
        if self.mode in ("reuniao", "aula"):
            self.mode = "normal"
            self.settings["_mode_no_learning"] = False
            self.on_event("mode", "normal")
        if discard:
            self.events.add("modo", "Gravação descartada", f"{len(rec.segments)} falas apagadas, nada foi salvo.")
            return
        threading.Thread(target=self._finalize, args=(rec,), name="ata", daemon=True).start()

    def _finalize(self, rec) -> None:
        import modos

        label = "ata da reunião" if rec.kind == "reuniao" else "resumo da aula"
        self.finalizing = f"Gerando a {label}"
        self.on_event("info", self.finalizing)
        try:
            model = self.default_model
            data = modos.summarize(rec, model, progress=lambda p: setattr(self, "finalizing", p))
            base = __import__("oj_compat").data_dir()
            path, tpath = modos.save(rec, data, base)
            title = data.get("titulo") or label.capitalize()
            eid = self.events.add(
                "reuniao" if rec.kind == "reuniao" else "aula",
                f"{'Ata pronta' if rec.kind == 'reuniao' else 'Resumo pronto'}: {title}",
                str(data.get("resumo") or ""), pending=True, source="ata",
                meta={"path": str(path), "transcript": str(tpath) if tpath else "",
                      "minutes": round(rec.elapsed / 60), "falas": len(rec.segments)})
            for t in (data.get("tarefas") or [])[:15]:
                if isinstance(t, dict) and t.get("tarefa"):
                    extra = ", ".join(x for x in (t.get("responsavel"), t.get("prazo")) if x and x != "?")
                    self.events.add("tarefa", t["tarefa"], extra and f"Responsável: {extra}", pending=True,
                                    source="reuniao", meta={"from": eid, "path": str(path)})
            self.sound("feito")
            log.info("%s salva em %s", label, path)
        except Exception as e:
            log.exception("falha ao gerar %s", label)
            # nada se perde: salva a transcricao crua para nao jogar a reuniao fora
            try:
                base = __import__("oj_compat").data_dir()
                path, _ = modos.save(rec, {"titulo": f"{rec.kind} sem resumo",
                                           "resumo": "Não consegui gerar o resumo. A transcrição está ao lado."}, base)
            except Exception:
                path = ""
            self.events.add("erro", f"Não consegui gerar a {label}", f"{e}\nA transcrição foi salva.",
                            pending=True, meta={"path": str(path)})
            self.sound("erro")
        finally:
            self.finalizing = ""

    def say_async(self, text: str) -> None:
        """Fala algo por iniciativa propria (lembrete, agente terminou), sem atropelar uma conversa."""
        def run() -> None:
            for _ in range(60):  # espera ate 30 s se ele estiver no meio de uma conversa
                if self.state in (AGUARDANDO, PAUSADO):
                    break
                time.sleep(0.5)
            try:
                self.on_event("answer", text)
                self._set_state(FALANDO)
                self._say(text)
            except Exception:
                log.exception("fala espontanea")
            finally:
                self._set_state(self._idle_state())

        threading.Thread(target=run, name="fala", daemon=True).start()

    # -- Bom dia, o que aconteceu?
    def briefing(self, trigger: str = "pedido", speak: bool | None = None, wait: bool = False) -> None:
        """Monta o resumo em segundo plano (ou espera, se wait=True) e fala se pedido."""
        if getattr(self, "_briefing_busy", False):
            return
        self._briefing_busy = True

        def run() -> None:
            import bomdia

            try:
                self.finalizing = "Montando seu resumo"
                self.on_event("info", self.finalizing)
                last = float(self.settings.get("last_briefing") or 0)
                since = max(last, time.time() - 36 * 3600) if last else time.time() - 12 * 3600
                b = bomdia.build(since, self.settings, self.default_model, self.events)
                if self.settings.get("email_accounts"):  # tokens renovados e status das contas
                    self.update_setting("email_accounts", self.settings["email_accounts"])
                away = getattr(self, "last_away", None)
                if away and b.get("metrics") is not None:
                    b["metrics"]["away"] = {"from": away[0], "to": away[1], "h": round((away[1] - away[0]) / 3600, 1)}
                day = time.strftime("%d/%m")
                hour = time.localtime().tm_hour
                title = ("Bom dia" if 5 <= hour < 12 else "Boa tarde" if 12 <= hour < 18 else "Boa noite") + \
                        f": o que aconteceu (resumo de {day})"
                self.events.add("briefing", title, bomdia.to_text(b), meta={
                    "spoken": b["spoken"], "sections": b["sections"], "counts": b["counts"], "metrics": b.get("metrics", {}),
                    "since": b["since"], "trigger": trigger})
                self.update_setting("last_briefing", b["until"])
                log.info("resumo pronto (%s): %d secoes", trigger, len(b["sections"]))
                self.finalizing = ""
                # voce esta na frente da tela? (mexeu no mouse/teclado ha pouco, ou acabou de voltar)
                idle = bomdia.user_idle_seconds()
                at_screen = trigger in ("volta", "app") or idle < 75
                b["at_screen"] = at_screen
                self.last_brief = b
                if self.settings.get("briefing_overlay", True) and self.mode != "jogo":
                    # o HUD com as metricas da noite: na hora se voce esta na tela; senao, quando voce chegar
                    self.on_event("briefing_overlay", b)
                do_speak = self.settings.get("briefing_speak", True) if speak is None else speak
                if do_speak and not self.settings.get("muted") and self.mode not in ("reuniao", "aula", "jogo"):
                    # na frente da tela: so um aviso curto (o resto esta no overlay);
                    # longe (ainda deitado): ele fala o resumo inteiro
                    hour = time.localtime().tm_hour
                    greet = "Bom dia" if 5 <= hour < 12 else "Boa tarde" if hour < 18 else "Boa noite"
                    first = re.split(r"(?<=[.!?])\s", b["spoken"], maxsplit=2)
                    text = (" ".join(first[:2]) + " O resto está na tela.") if at_screen and len(first) > 2 else b["spoken"]
                    if at_screen and not b.get("sections"):
                        text = f"{greet}! Nada novo desde o último resumo."
                    self.on_event("answer", text)
                    self._set_state(FALANDO)
                    try:
                        self._say(text)
                    finally:
                        self._set_state(self._idle_state())
                else:
                    self.sound("feito")
            except Exception as e:
                log.exception("falha no resumo")
                self.events.add("erro", "Não consegui montar o resumo", str(e))
            finally:
                self.finalizing = ""
                self._briefing_busy = False

        if wait:
            run()
        else:
            threading.Thread(target=run, name="bom-dia", daemon=True).start()

    def _watch_briefing(self) -> None:
        """Dispara o resumo sozinho: ao voltar ao PC de manha, ou num horario fixo."""
        import bomdia

        started = time.time()
        away_since = 0.0
        while not self.should_stop():
            try:
                mode = self.settings.get("briefing_auto", "volta")
                now = time.localtime()
                last = time.localtime(float(self.settings.get("last_briefing") or 0))
                done_today = (last.tm_year, last.tm_yday) == (now.tm_year, now.tm_yday) and self.settings.get("last_briefing")
                idle = bomdia.user_idle_seconds()
                if idle > 2 * 3600:
                    away_since = away_since or (time.time() - idle)  # quando voce saiu de fato
                elif away_since and idle < 20:
                    self.last_away = (away_since, time.time())  # voltou: entra nas metricas da noite
                if not done_today and self.mode == "normal" and not self.recording:
                    if mode == "volta" and 5 <= now.tm_hour < 13 and idle < 20:
                        # voltou depois de 2h longe, ou o PC acabou de ligar hoje
                        if away_since or time.time() - started < 15 * 60:
                            away_since = 0.0
                            self.briefing("volta")
                    elif mode == "horario":
                        hh, mm = (self.settings.get("briefing_time") or "08:00").split(":")
                        if (now.tm_hour, now.tm_min) >= (int(hh), int(mm)) and idle < 300:
                            self.briefing("horario")
            except Exception:
                log.exception("vigia do resumo")
            self._stop.wait(20)

    def _watch_fullscreen(self) -> None:
        """Entra/sai do modo Jogo sozinho quando um jogo abre/fecha em tela cheia."""
        import modos

        while not self.should_stop():
            try:
                if self.settings.get("game_auto", True) and modos.mode_options(self.settings, "jogo").get("auto", True):
                    game = modos.fullscreen_game()
                    if game and self.mode == "normal":
                        self.set_mode("jogo", auto=True)
                    elif not game and self.mode == "jogo" and self.mode_auto:
                        self.set_mode("normal")
            except Exception:
                log.exception("vigia de tela cheia")
            self._stop.wait(3)

    # -- sons e registro
    def sound(self, event: str) -> None:
        import sons

        if self.opt("sounds", True) is False and event not in ("modo_on", "modo_off", "feito"):
            return
        sons.play(self.settings.get("sound_pack", "vidro"), event,
                  float(self.settings.get("sound_volume", 0.55)))

    def _on_consolidated(self, added: int, reinforced: int, secs: float) -> None:
        detail = f"{added} novos e {reinforced} reforçados, em {secs:.0f} s."
        self.events.add("aprendizado", "Analisei como você fala", detail)
        if added:
            self.events.resolve_kind("aprendizado", "revisao")
            self.events.add("aprendizado", f"Revise {added} {'coisa nova' if added == 1 else 'coisas novas'} que aprendi",
                            "Abra Memória para conferir, editar ou apagar.", source="revisao", pending=True)

    def _log_setting(self, key: str, value) -> None:
        labels = {
            "muted": ("Microfone pausado" if value else "Microfone ligado", ""),
            "mic_device": ("Microfone trocado", str(value) or "Padrão do Windows"),
            "whisper_model": ("Reconhecimento trocado", "Preciso" if value == "small" else "Rápido"),
            "model": ("Modelo de resposta trocado", str(value) or "Padrão do Donnie"),
            "learning": ("Aprendizado ligado" if value else "Aprendizado desligado", ""),
        }
        if key in labels:
            title, detail = labels[key]
            self.events.add("sistema", title, detail)

    def should_stop(self) -> bool:
        return self._stop.is_set() or STOP_FILE.exists()

    def listen_now(self) -> None:
        """Botao 'Falar agora': o proximo som vira pedido, sem precisar dizer Donnie."""
        self.force_listen.set()
        self._warm_model()
        if self.settings.get("beep", True):
            self.sound("ativou")
        self._set_state(OUVINDO)

    def interrupt_speech(self) -> None:
        self._interrupt = True
        if self._speaking:
            try:
                sd.stop()
            except Exception:
                pass

    def clear_history(self) -> None:
        self.brain.clear()
        self.on_event("info", "Conversa reiniciada")

    # -- internos
    def _set_state(self, state: str) -> None:
        self.state = state
        self.on_event("state", state)

    def _idle_state(self) -> str:
        return PAUSADO if self.settings["muted"] else AGUARDANDO

    def _prompt(self, text: str, with_mcp: bool = True) -> tuple[str, list[dict], int, str]:
        """Prompt de sistema + ferramentas. Fica igual entre pedidos (a hora vai na mensagem do usuario),
        entao o Ollama reaproveita o que ja processou e responde bem mais rapido."""
        style, max_tokens = LENGTHS.get(self.opt("length", self.settings["length"]), LENGTHS["curta"])
        system = (
            f"Voce e {self.name}, assistente pessoal por voz do usuario, falando portugues do Brasil. "
            "Suas respostas serao lidas em voz alta: seja natural e simpatico, "
            f"responda com {style}, sem listas, sem markdown, sem emojis. "
            "A data e a hora atuais vem entre colchetes no inicio da mensagem do usuario."
        )
        try:
            system += self.learner.profile_prompt()
        except Exception:
            log.exception("perfil de comunicacao")
        try:
            system += self.mind.identity_prompt()
        except Exception:
            log.exception("identidade")
        model = self.settings["model"] or self.default_model
        use_tools = self.settings.get("actions_enabled", True) and self.recording is None
        tools: list[dict] = []
        if use_tools:
            import acoes

            tools = list(acoes.TOOLS)
            servers = self.mcp.relevant(text) if with_mcp else []  # Desigma etc. so quando voce cita o nome
            tools += self.mcp.tools_for(servers)
            system += (
                "\nComo agir:"
                "\n1. O pedido vem de reconhecimento de voz: nomes proprios podem vir escritos errado. Pense em como"
                " a palavra soa e use a conversa anterior e a tarefa em andamento para entender o que ele quis dizer."
                "\n2. Para acoes (lembrete, anotar, abrir app/site/projeto, fechar programa, pesquisar, pedir algo ao"
                " Claude Code ou ao Codex) use as ferramentas. Voce so faz algo chamando a ferramenta: nunca"
                " responda 'feito' ou 'vou fazer' sem chama-la. Tempo/clima/previsao: ferramenta tempo (voce nao"
                " sabe o tempo de cabeca). Bloquear/suspender/desligar o PC: ferramenta energia. Musica e volume:"
                " midia. Pedido com varias partes: uma ferramenta por parte,"
                " na ordem. Live ou canal de alguem sem plataforma dita: Twitch, https://www.twitch.tv/<nome>."
                " Se ele falar de algo que copiou ('isso que eu copiei', 'o que ta no ctrl c'), chame ler_copiado"
                " antes de responder: voce nao enxerga a area de transferencia sem essa ferramenta."
                "\n3. Leia o resultado de cada ferramenta. So diga que fez algo se o resultado confirmar. Se o"
                " resultado corrigiu um nome, use o nome corrigido. Se deu erro, tente outro caminho uma vez ou"
                " explique em uma frase o que aconteceu. Se o resultado disser FALTA, pergunte isso ao usuario;"
                " quando ele responder, chame a MESMA ferramenta de novo passando a resposta no parametro indicado."
                " Nunca chame a mesma ferramenta com os mesmos argumentos depois de ela falhar."
                "\n4. Se faltar uma informacao essencial ou houver duas interpretacoes fortes, pergunte em uma frase"
                " curta em vez de chutar."
                "\n5. Se houver uma tarefa em andamento ou esperando resposta, a fala do usuario provavelmente continua"
                " essa tarefa: siga de onde parou, sem cumprimentar de novo e sem recomecar."
                "\n6. Nao cumprimente se a ultima conversa foi ha poucos minutos. Para conversa, responda em texto."
                "\n7. Mensagem no WhatsApp (abrir conversa/grupo, mandar texto): use a ferramenta whatsapp com o"
                " destino exatamente como o usuario falou; se ele ja abriu o WhatsApp antes, a ferramenta usa a mesma"
                " aba. So diga que enviou se o resultado comecar com ENVIADA. E-mail, Discord e outros apps voce NAO"
                " consegue usar: no maximo abrir; diga isso com sinceridade em vez de responder outra coisa."
                "\n8. Nao termine com perguntas genericas como 'precisa de mais alguma coisa?'. So pergunte quando"
                " realmente precisar de uma informacao para continuar.")
            if servers:
                system += (f" Ferramentas mcp_ sao do {', '.join(servers)}: para criar algo, use varias chamadas em"
                           " sequencia (ex.: criar o documento, depois os elementos) e leia o resultado de cada uma.")
        return system, tools, max_tokens, model

    def _ask(self, text: str) -> str:
        t = self.brain.task
        recent = bool(t and time.time() - t["ts"] < 10 * 60)
        task_text = (t["goal"] + " " if recent else "") + text  # "deixa azul" ainda e sobre o Desigma
        system, tools, max_tokens, model = self._prompt(task_text)  # MCP citado na tarefa continua disponivel
        history = self.brain.messages()
        try:
            memories = self.mind.recall(text)  # o que ele lembra de outros dias sobre isso
        except Exception:
            log.exception("lembrar")
            memories = ""
        messages = [{"role": "system", "content": system}, *history,
                    {"role": "user", "content": self.brain.context() + memories + text}]
        think = bool(tools) and self.settings.get("think", "auto") != "nunca" and (
            self.settings.get("think") == "sempre" or self.brain.needs_thought(text))
        turn = f"t{time.time():.3f}"
        answer = self._agent_loop(text, model, messages, tools, max_tokens, start=1 + len(history), turn=turn,
                                  think=think)
        try:
            self.mind.record_conversation(text, answer)
        except Exception:
            log.exception("memoria longa")
        return answer

    def _warm_model(self) -> None:
        """Ao ouvir o nome: em segundo plano, deixa o modelo carregado e o prompt fixo ja processado."""
        if time.monotonic() - getattr(self, "_warm_t", 0.0) < 20:
            return
        self._warm_t = time.monotonic()

        def run() -> None:
            try:
                system, tools, _, model = self._prompt("", with_mcp=False)
                self._chat(model, [{"role": "system", "content": system}, *self.brain.messages(),
                                   {"role": "user", "content": self.brain.context() + "oi"}], tools, 1)
            except Exception as e:
                log.info("aquecimento do modelo falhou: %s", e)

        threading.Thread(target=run, name="aquecer-modelo", daemon=True).start()

    def _chat(self, model: str, messages: list[dict], tools: list[dict], max_tokens: int,
              think: bool = False, on_text: Callable[[str], None] | None = None) -> dict:
        """on_text: recebe o texto conforme o modelo escreve (para comecar a falar antes de ele terminar)."""
        ctx = 12288  # um tamanho so em todo o Donnie: trocar o tamanho recarrega o modelo (~17 s)
        predict = max_tokens if max_tokens <= 1 else max(max_tokens, 400 if tools else 0)
        if think:
            predict = 1400  # o raciocinio tambem conta tokens
        payload = {"model": model, "messages": messages, "stream": on_text is not None, "think": think,
                   "keep_alive": "2h", "options": {"temperature": 0.5, "num_ctx": ctx, "num_predict": predict,
                               "num_batch": NUM_BATCH}}
        if os.environ.get("DONNIE_TESTE"):  # bateria de testes: sempre a mesma resposta para o mesmo pedido
            payload["options"].update({"temperature": 0, "seed": 7})
        if tools:
            payload["tools"] = tools
        req = urllib.request.Request(f"{OLLAMA}/api/chat", data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"})
        if think and model in getattr(self, "_no_think", set()):  # ja sabemos que esse modelo nao pensa
            payload["think"] = False
            req = urllib.request.Request(f"{OLLAMA}/api/chat", data=json.dumps(payload).encode(),
                                         headers={"Content-Type": "application/json"})
        try:
            r = urllib.request.urlopen(req, timeout=180)
        except urllib.error.HTTPError as e:
            if not (think and e.code == 400):
                raise
            # modelo sem modo de pensar (ex.: instruct): lembra e tenta de novo sem
            self.__dict__.setdefault("_no_think", set()).add(model)
            payload["think"] = False
            r = urllib.request.urlopen(urllib.request.Request(
                f"{OLLAMA}/api/chat", data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json"}), timeout=180)
        with r:
            if on_text is None:
                data = json.load(r)
            else:
                content, thinking, calls, data = [], [], [], {}
                for line in r:
                    if not line.strip():
                        continue
                    chunk = json.loads(line)
                    m = chunk.get("message") or {}
                    if m.get("thinking"):
                        thinking.append(m["thinking"])
                    if m.get("tool_calls"):
                        calls.extend(m["tool_calls"])
                    if m.get("content"):
                        content.append(m["content"])
                        if not calls:
                            on_text(m["content"])
                    if chunk.get("done"):
                        data = chunk
                data["message"] = {"role": "assistant", "content": "".join(content),
                                   "thinking": "".join(thinking), "tool_calls": calls}
        ns = 1e9
        log.info("ollama: prompt %s tok em %.1fs, gerou %s tok em %.1fs (carregar %.1fs)",
                 data.get("prompt_eval_count"), (data.get("prompt_eval_duration") or 0) / ns,
                 data.get("eval_count"), (data.get("eval_duration") or 0) / ns, (data.get("load_duration") or 0) / ns)
        return data["message"]

    @staticmethod
    def _clean(answer: str) -> str:
        answer = re.sub(r"<think>.*?</think>", "", answer or "", flags=re.S)
        answer = re.sub(r"[\U0001F000-\U0001FAFF☀-➿️]", "", answer)  # emojis viram ruido na voz
        answer = re.sub(r"[*_#`>]", "", answer).strip().lstrip(".,;: ")
        # pergunta generica no fim ("Quer que eu faça algo mais?") so atrapalha na voz
        cut = re.sub(r"\s*(Quer|Deseja|Precisa)( que eu faça| de)? (algo|mais alguma coisa)[^?]*\?\s*$|"
                     r"\s*(Posso|Como posso) (te )?(ajudar|suportar)[^?]*\?\s*$", "", answer, flags=re.I).strip()
        return cut or answer

    @staticmethod
    def _grounded(value: str, messages: list[dict], most: bool = False) -> bool:
        """O valor (cidade, contato, projeto) apareceu no que o usuario disse ou nas memorias dele?
        most=True (texto de mensagem): a maior parte das palavras precisa ter sido dita, nao so uma."""
        import difflib

        said = " ".join(normalize(str(m.get("content", ""))) for m in messages
                        if m.get("role") == "user" and not str(m.get("content", "")).startswith("[aviso"))
        words = set(said.split())
        toks = [w for w in normalize(value).split() if len(w) >= 3] or normalize(value).split()
        if most:
            toks = [w for w in toks if w not in ("que", "pra", "para", "com", "uma", "por", "seu", "sua")] or toks
        hits = [bool(w in words or w in said or difflib.get_close_matches(w, words, n=1, cutoff=0.8)) for w in toks]
        return sum(hits) * 2 >= len(hits) if most else any(hits)

    @staticmethod
    def _tool_menu(tools: list[dict]) -> str:
        out = []
        for t in tools:
            f = t.get("function") or {}
            out.append(f"{f.get('name')} ({re.sub(r'\s+', ' ', f.get('description', ''))[:90]})")
        return "; ".join(out)

    @staticmethod
    def _call_sig(name: str, args: dict) -> str:
        clean = {k: normalize(str(v)) for k, v in (args or {}).items() if v not in (None, "")}
        return name + json.dumps(clean, sort_keys=True)

    def _tool_results(self, messages: list[dict]) -> dict[str, str]:
        """Chamada (ferramenta + argumentos) -> o que ela devolveu, nesta conversa e nas recentes."""
        out: dict[str, str] = {}
        queue: list[str] = []
        for m in messages:
            if m.get("role") == "assistant" and m.get("tool_calls"):
                queue = []
                for c in m["tool_calls"]:
                    fn = c.get("function") or {}
                    a = fn.get("arguments") or {}
                    if isinstance(a, str):
                        try:
                            a = json.loads(a)
                        except Exception:
                            a = {}
                    queue.append(self._call_sig(fn.get("name", ""), a))
            elif m.get("role") == "tool" and queue:
                out[queue.pop(0)] = str(m.get("content", ""))
        return out

    @staticmethod
    def _previous_exchange(messages: list[dict]) -> tuple[str, str]:
        """(ultima resposta do Donnie, pedido do usuario que veio antes dela), sem contar o pedido atual."""
        answer = ""
        for i in range(len(messages) - 2, 0, -1):
            m = messages[i]
            if not answer and m.get("role") == "assistant" and (m.get("content") or "").strip() and not m.get("tool_calls"):
                answer = m["content"]
            elif answer and m.get("role") == "user" and not str(m.get("content", "")).startswith("[aviso"):
                return answer, str(m.get("content", ""))
        return answer, ""

    @staticmethod
    def _last_tool(messages: list[dict]) -> str:
        for m in reversed(messages):
            if m.get("role") == "assistant" and m.get("tool_calls"):
                return ((m["tool_calls"][-1].get("function") or {}).get("name")) or ""
        return ""

    def _save_turn(self, turn: str, text: str, messages: list[dict], start: int, answer: str) -> None:
        msgs = [dict(m) for m in messages[start:]]
        if msgs and msgs[0].get("role") == "user":
            msgs[0]["content"] = text  # sem a linha de contexto (hora velha confundiria depois)
        self.brain.add_turn(turn, [*msgs, {"role": "assistant", "content": answer}])

    @staticmethod
    def _as_routine(text: str, calls: list[dict], tools: list[dict], state: dict) -> list[dict]:
        """'todo dia as 8h me fala o tempo e o dolar': o modelo pequeno chama tempo/buscar_web (ou um lembrete
        de uma vez so) para agora. Repeticao + horario na fala viram uma chamada de criar_rotina."""
        names = {(t.get("function") or {}).get("name") for t in tools}
        got = [(c.get("function") or {}).get("name", "") for c in calls]
        if "criar_alarme" in names and ALARM_RX.search(normalize(text)):
            # "me acorda as 7" / "alarme todo dia as 6": o modelo as vezes chama lembrete ou rotina (toca uma vez so)
            if "criar_alarme" in got or not {"criar_lembrete", "criar_rotina"} & set(got):
                return calls
            args = {}
            for c in calls:
                fn = c.get("function") or {}
                a = fn.get("arguments") or {}
                if isinstance(a, str):
                    try:
                        a = json.loads(a)
                    except Exception:
                        a = {}
                for k in ("horario", "em_minutos", "data", "dias"):
                    if a.get(k):
                        args.setdefault(k, a[k])
            rot = rotinas.do_texto(alarm_text(text)) or {}
            if rot.get("dias"):
                args["dias"] = rot["dias"]
            if rot.get("horario"):
                args["horario"] = rot["horario"]
            log.warning("pedido de alarme: %s virou criar_alarme %s", ",".join(got), args)
            return [{"function": {"name": "criar_alarme", "arguments": args}}]
        if ("criar_rotina" not in names or "criar_rotina" in state["tools"] or "criar_rotina" in got
                or not set(got) - {"listar_lembretes", "cancelar_lembrete"}):
            return calls
        args = rotinas.do_texto(text)
        if not args:
            return calls
        for c in calls:
            fn = c.get("function") or {}
            a = fn.get("arguments") or {}
            if isinstance(a, str):
                try:
                    a = json.loads(a)
                except Exception:
                    a = {}
            if fn.get("name") == "criar_lembrete" and str(a.get("texto") or "").strip():
                note = str(a["texto"]).strip()
                args["pedido"] = note if rotinas.lembrete(note) else "me lembra de " + note
                args.setdefault("horario", a.get("horario"))
        log.warning("repeticao + horario na fala: %s virou criar_rotina %s", ",".join(got), args)
        return [{"function": {"name": "criar_rotina", "arguments": {k: v for k, v in args.items() if v}}}]

    @staticmethod
    def _as_list(text: str, calls: list[dict], tools: list[dict]) -> list[dict]:
        """'poe arroz na lista de compras': o modelo pequeno anota uma nota solta (anotar) ou cria um lembrete sem
        hora. Vira lista; e a lista com a acao trocada ('ja comprei o cafe' como adicionar) segue o que foi dito."""
        names = {(t.get("function") or {}).get("name") for t in tools}
        want = listas.do_texto(text) if "lista" in names else None
        if not want:
            return calls
        out = []
        for c in calls:
            name = (c.get("function") or {}).get("name", "")
            a = _call_args(c)
            if name == "anotar" or (name == "criar_lembrete" and not (a.get("horario") or a.get("em_minutos"))):
                new = dict(want)
                if not new.get("itens") and new["acao"] in ("adicionar", "tirar"):
                    new["itens"] = ", ".join(listas.separar(str(a.get("texto") or "")))
            elif name == "lista" and (normalize(str(a.get("acao") or "")) != want["acao"]
                                      or (want.get("itens") and not str(a.get("itens") or "").strip())):
                new = {**a, "acao": want["acao"], "nome": a.get("nome") or want["nome"]}
                if want["acao"] in ("ver", "limpar"):
                    new.pop("itens", None)
                elif not str(a.get("itens") or "").strip():
                    new["itens"] = want.get("itens", "")
            else:
                out.append(c)
                continue
            new = {k: v for k, v in new.items() if v}
            log.warning("pedido de lista: %s %s virou lista %s", name, a, new)
            out.append({"function": {"name": "lista", "arguments": new}})
        return out

    @staticmethod
    def _as_notif(text: str, calls: list[dict], tools: list[dict]) -> list[dict]:
        """'o que chegou de notificacao?' / 'tem notificacao do zap?': o modelo pequeno le a tela, o WhatsApp ou o
        e-mail (ou a tela com outro nome). Vira ler_tela('notificacoes [do app que o usuario disse]'), que o
        acoes manda para a central de notificacoes do Windows."""
        names = {(t.get("function") or {}).get("name") for t in tools}
        if "ler_tela" not in names or not NOTIF_RX.search(normalize(text)):
            return calls
        out, want = [], notif_window(text)
        for c in calls:
            name = (c.get("function") or {}).get("name", "")
            a = _call_args(c)
            if name in ("ler_whatsapp", "ler_email") or (name == "ler_tela" and a.get("janela") != want):
                log.warning("pedido de notificacao: %s %s virou ler_tela %r", name, a, want)
                c = {"function": {"name": "ler_tela", "arguments": {"janela": want}}}
            out.append(c)
        return out

    @staticmethod
    def _as_chat_read(text: str, calls: list[dict], tools: list[dict]) -> list[dict]:
        """'le a conversa da Ana' / 'o que o Marquinho me mandou?': o modelo pequeno so abre a conversa
        (whatsapp sem mensagem) ou le a lista inteira. Vira ler_whatsapp com a conversa que o usuario disse."""
        names = {(t.get("function") or {}).get("name") for t in tools}
        target = wa_read_target(text) if "ler_whatsapp" in names else ""
        if not target:
            if "whatsapp" in names and wa_target(text):
                return [Assistant._chat_open(c) for c in calls]
            return calls
        out = []
        for c in calls:
            fn = c.get("function") or {}
            a = fn.get("arguments") or {}
            if isinstance(a, str):
                try:
                    a = json.loads(a)
                except Exception:
                    a = {}
            name = fn.get("name", "")
            if (name == "whatsapp" and not str(a.get("mensagem") or "").strip()) or (
                    name == "ler_whatsapp" and not str(a.get("conversa") or "").strip()):
                conv = str(a.get("destino") or "").strip() if name == "whatsapp" else ""
                conv = conv if conv and normalize(conv) in normalize(text) else target
                log.warning("pedido de ler a conversa %r: %s %s virou ler_whatsapp", conv, name, a)
                c = {"function": {"name": "ler_whatsapp", "arguments": {"conversa": conv}}}
            out.append(c)
        return out

    @staticmethod
    def _chat_open(c: dict) -> dict:
        """'manda mensagem pro X' (sem nada para ler): ler_whatsapp(conversa=X) vira whatsapp(destino=X), que so
        abre a conversa (o texto continua sendo perguntado ao usuario)."""
        fn = c.get("function") or {}
        a = fn.get("arguments") or {}
        if isinstance(a, str):
            try:
                a = json.loads(a)
            except Exception:
                a = {}
        conv = str(a.get("conversa") or "").strip() if fn.get("name") == "ler_whatsapp" else ""
        if not conv:
            return c
        log.warning("pedido de mensagem para %r: ler_whatsapp virou whatsapp (so abre a conversa)", conv)
        return {"function": {"name": "whatsapp", "arguments": {"destino": conv}}}

    @staticmethod
    def _as_reply(reply: dict, calls: list[dict]) -> list[dict]:
        """'responde ela que ja to indo': whatsapp com destino 'ela' (ou vazio) e sem o texto, ou ler a conversa
        de novo, vira whatsapp com o contato da conversa lida e o texto que o usuario disse."""
        if not reply:
            return calls
        out = []
        for c in calls:
            name = (c.get("function") or {}).get("name", "")
            a = _call_args(c)
            dest = str(a.get("destino") or "").strip()
            same = normalize(dest) == normalize(reply["destino"]) and not str(a.get("mensagem") or "").strip()
            if name == "whatsapp" and (not dest or normalize(dest) in WA_PRONOUNS or same):
                new = {"destino": reply["destino"],
                       "mensagem": str(a.get("mensagem") or "").strip() or reply.get("mensagem", "")}
            elif name == "ler_whatsapp" and reply.get("mensagem"):
                new = dict(reply)
            else:
                out.append(c)
                continue
            new = {k: v for k, v in new.items() if v}
            log.warning("responder a conversa %r: %s %s virou whatsapp %s", reply["destino"], name, a, new)
            out.append({"function": {"name": "whatsapp", "arguments": new}})
        return out

    def _agent_loop(self, text: str, model: str, messages: list[dict], tools: list[dict], max_tokens: int,
                    says: list[str] | None = None, start: int = 1, turn: str = "", think: bool = False) -> str:
        """Pensa -> usa ferramentas -> le os resultados -> repete (ate 6 rodadas) -> responde.
        Se uma acao precisa do seu "sim", a conversa para ali e continua quando voce responder."""
        says = says or []
        turn = turn or f"t{time.time():.3f}"
        t0 = time.monotonic()
        answer = ""
        used_tools = False
        retried_claim = False
        sp: Speaker | None = getattr(self, "_speaker", None)
        state = {"used": bool(says), "sent": any(str(s).startswith("ENVIADA") for s in says),  # retomada apos o "sim"
                 "sent_say": next((str(s) for s in says if str(s).startswith("ENVIADA")), ""),
                 "tools": {(c.get("function") or {}).get("name", "") for m in messages[start:]
                           if m.get("role") == "assistant" for c in (m.get("tool_calls") or [])}}

        prev_answer, prev_user = self._previous_exchange(messages)
        # ele tinha feito uma pergunta e o usuario respondeu algo novo (a resposta nao pode ser a mesma pergunta)
        prev_questions = [p for p in re.split(r"(?<=[.!?])\s+", prev_answer) if p.rstrip().endswith("?") and len(p) >= 20]
        user_moved_on = bool(prev_questions) and normalize(prev_user) != normalize(text)

        def repeats(s: str) -> bool:
            """A frase repete a resposta anterior mesmo depois de o usuario ter respondido algo novo?"""
            n = normalize(s)
            if not user_moved_on or len(n) < 25:
                return False
            import difflib

            return any(difflib.SequenceMatcher(None, n, normalize(p)).ratio() > 0.85 for p in prev_questions)

        def honest(s: str) -> bool:
            """A frase pode ser dita? Afirmar acao exige ferramenta; afirmar envio exige ferramenta de envio;
            e nao repete a pergunta anterior quando o usuario ja respondeu."""
            n = normalize(s)
            if SEND_RE.search(n) and not state["sent"]:
                return False
            if reply.get("mensagem") and not state["used"]:
                return False  # "responde ele que...": nada sai antes de a mensagem ir para o whatsapp
            if echoes_sent(s):
                return False
            if repeats(s):
                return False
            if tools and not state["used"] and not flags["refusal"] and REFUSAL_RE.search(n):
                return False  # "nao consigo" so sai depois de ele conferir as ferramentas
            # "tem um Brave aberto ai" -> "ta, o Brave ta aberto": repetir o estado que o usuario contou nao e
            # afirmar uma acao (so "aberto", "fechado", "pausado" ditos por ele nesta fala)
            n = " ".join(w for w in n.split() if not (ECHO_STATE_RE.fullmatch(w) and w in said_words))
            if state.get("blocked") and CLAIM_RE.search(n):
                return False  # preso na mesma ferramenta: nada de "vou verificar"
            if tools and state["used"]:
                ran = state["tools"]
                for rx, need in CLAIM_TOOL:  # fez uma acao, mas afirma outra que nao fez
                    if rx.search(n) and not ran.intersection(need):
                        return False
            return state["used"] or not tools or not CLAIM_RE.search(n)

        retried_repeat = False
        flags = {"refusal": False, "parts": False}
        said_words = set(normalize(text).split())
        from cerebro import ACTION_RE

        verbs = {m.group(0)[:4] for m in ACTION_RE.finditer(normalize(text))}
        multi = len(verbs) >= 2 and re.search(r"\b(e|depois|tambem|e depois)\b", normalize(text)) is not None
        # "responde ele dizendo que..." logo depois de ler/abrir uma conversa: contato e texto ja sabidos
        reply = wa_reply(text, messages) if any((t.get("function") or {}).get("name") == "whatsapp"
                                                for t in tools) else {}

        def echoes_sent(s: str) -> bool:
            """Depois de mandar, repetiu o texto da mensagem como se falasse com o contato ("Eu confirmo o
            churrasco, Marquinho!") sem dizer que mandou: o usuario nao entende que foi enviado."""
            m = re.search(r"“(.+?)”", state.get("sent_say") or "")
            if not m or SEND_RE.search(normalize(s)):
                return False
            toks = [w for w in normalize(m.group(1)).split() if len(w) >= 3] or normalize(m.group(1)).split()
            said = set(normalize(s).split())
            return bool(toks) and sum(w in said for w in toks) * 2 >= len(toks)

        if sp is not None:  # frase dizendo que fez algo so sai da boca dele se a acao rodou mesmo
            sp.gate = honest
        for _step in range(7):
            msg = self._chat(model, messages, tools, max_tokens, think=think,
                             on_text=sp.feed if sp is not None else None)
            if msg.get("thinking"):
                log.info("pensou (%.1fs): %s", time.monotonic() - t0, re.sub(r"\s+", " ", msg["thinking"])[:400])
            calls = (msg.get("tool_calls") or [])[:5]
            if not calls and flags.get("force") and flags["force"] not in state["tools"]:
                # avisado, ainda assim nao chamou a ferramenta de leitura obvia: o Donnie chama por ele
                log.warning("chamando %s pelo modelo (ele insistiu em nao chamar)", flags["force"])
                forced = flags.pop("force")
                calls = [{"function": {"name": forced, "arguments": force_args(forced, flags.pop("force_text", text))}}]
                msg = {"role": "assistant", "content": ""}
                if sp is not None:
                    sp.drop_held()
            if not calls and reply.get("mensagem") and not state["used"]:
                # respondeu em voz alta ("Confirmo o churrasco!") em vez de mandar: o Donnie chama o whatsapp
                # com o contato da conversa e o texto que o usuario disse (enviar continua pedindo o "sim")
                log.warning("responder a conversa %r sem chamar o whatsapp: chamando por ele (%r)",
                            reply["destino"], (msg.get("content") or "")[:80])
                calls = [{"function": {"name": "whatsapp", "arguments": dict(reply)}}]
                msg = {"role": "assistant", "content": ""}
                if sp is not None:
                    sp.drop_held()
            if not calls:
                answer = self._clean(msg.get("content"))
                if echoes_sent(answer):
                    log.warning("repetiu a mensagem enviada como resposta: %r", answer[:120])
                    answer = re.sub(r"^ENVIADA:\s*", "", state["sent_say"])
                    answer = answer[:1].upper() + answer[1:]
                    if sp is not None:
                        sp.drop_held()
                        sp.say(answer)
                    break
                rep = bool(tools) and any(repeats(s) for s in re.split(r"(?<=[.!?])\s+", answer))
                if rep and not retried_repeat:
                    # perguntou de novo a mesma coisa, mas o usuario ja respondeu: usa a resposta dele
                    retried_repeat = True
                    log.warning("resposta repetida depois de o usuario responder: %r", answer[:120])
                    if sp is not None:
                        sp.drop_held()
                    messages.append({"role": "user", "content": (
                        f"[aviso do sistema] (Sua resposta seria: \"{answer[:200]}\" e NAO foi dita.) " f"Voce repetiu a resposta anterior, mas o usuario JA respondeu: \"{text}\". "
                        "Use essa resposta: se e a informacao que faltava, chame a ferramenta de novo passando-a no "
                        "parametro certo. Se a ferramenta nao tem como receber essa informacao, diga com sinceridade, "
                        "em uma frase, que essa parte voce ainda nao consegue fazer.")})
                    think = True
                    continue
                if rep:
                    tool = self._last_tool(messages) or "conversa"
                    self.mind.report_problem("resposta_repetida", tool, (
                        f"Eu perguntei: \"{prev_answer[:200]}\". O usuario respondeu: \"{text[:200]}\". "
                        f"Mesmo assim respondi de novo: \"{answer[:200]}\" (ultima ferramenta: {tool})."))
                    answer = (f"Entendi “{text[:80]}”, mas não estou conseguindo usar essa informação aqui. "
                              "Anotei isso como um problema meu e já deixei uma correção pronta para você aprovar.")
                    if sp is not None:
                        sp.drop_held()
                        sp.say(answer)
                    break
                names = {(t.get("function") or {}).get("name") for t in tools}
                hint = next((h for h, rx in TOOL_HINTS if h in names and not state["used"]
                             and rx.search(normalize(text))), None)
                refused = not state["used"] and REFUSAL_RE.search(normalize(answer))
                if tools and not flags["refusal"] and (refused or hint):
                    # disse que nao consegue, ou o pedido e claramente de uma ferramenta que ele nao usou
                    flags["refusal"] = True
                    if forceable(hint, text):
                        flags["force"] = hint
                    log.warning("conferindo ferramentas (%s): %r", hint or "recusa", answer[:120])
                    if sp is not None:
                        sp.drop_held()
                    messages.append({"role": "user", "content": (
                        f"[aviso do sistema] (Sua resposta seria: \"{answer[:200]}\" e NAO foi dita.) " +
                        (f"Esse pedido parece ser para a ferramenta {hint}"
                         f" ({self._tool_menu([t for t in tools if (t.get('function') or {}).get('name') == hint])})."
                         " Se for, chame-a agora em vez de pedir algo ao usuario. Se nao for, repita sua resposta.")
                        if hint else
                        ("Antes de dizer que nao consegue, confira suas ferramentas: "
                         + self._tool_menu(tools) + ". Se alguma faz o que o usuario pediu, mesmo que em parte, chame"
                         " agora. Se nenhuma faz, repita sua resposta."))})
                    think = True
                    continue
                if multi and not flags["parts"] and state["used"] and "criar_rotina" not in state["tools"]:
                    done = {(m.get("tool_calls") or [{}])[0].get("function", {}).get("name") for m in messages
                            if m.get("role") == "assistant" and m.get("tool_calls")}
                    n_calls = sum(len(m.get("tool_calls") or []) for m in messages[start:] if m.get("role") == "assistant")
                    if n_calls < len(verbs):
                        # "abre o Spotify E aumenta o volume": fez menos acoes do que o pedido tinha
                        flags["parts"] = True
                        if sp is not None:
                            sp.drop_held()
                        messages.append({"role": "user", "content": (
                            f"[aviso do sistema] (Sua resposta seria: \"{answer[:200]}\" e NAO foi dita.) " f"O pedido tinha mais de uma parte: \"{text}\". Voce ja usou: "
                            f"{', '.join(sorted(x for x in done if x))}. Se faltou alguma parte, chame a ferramenta"
                            " dela agora. Se nao faltou nada, repita sua resposta final.")})
                        continue
                lie = bool(tools) and not honest(answer)
                if lie and not retried_claim:
                    # disse que fez algo sem chamar nenhuma ferramenta (ex.: "mensagem enviada"): corrige
                    retried_claim = True
                    log.warning("resposta afirmou uma acao sem ferramenta: %r", answer)
                    if sp is not None:
                        sp.drop_held()
                    messages.append({"role": "user", "content": (
                        f"[aviso do sistema] (Sua resposta seria: \"{answer[:200]}\" e NAO foi dita.) " "Voce disse que fez uma acao, mas nao chamou nenhuma ferramenta, entao "
                        "NADA foi feito. Suas ferramentas: " + self._tool_menu(tools) + ". Se uma delas faz o que o"
                        " usuario pediu, chame agora (se faltar uma informacao obrigatoria, pergunte). "
                        "Se nao existe ferramenta para isso, diga com sinceridade que ainda nao consegue fazer isso. "
                        "Se nao era uma acao, repita sua resposta.")})
                    think = True
                    continue
                cand, src = (hint, text) if hint and hint not in state["tools"] and forceable(hint, text) else (None, text)
                named = re.search(r"\bferramenta\s+([a-z_]+)", answer.lower())  # "chamando a ferramenta whatsapp"
                if lie and not cand and named and named.group(1) in names and named.group(1) not in state["tools"]:
                    # escreveu a chamada em vez de fazer: argumentos desta fala ou do pedido anterior ("Nao posso?")
                    cand = named.group(1)
                    src = text if forceable(cand, text) else prev_user
                    cand = cand if forceable(cand, src) else None
                if lie and cand and not flags.get("forced_once"):
                    # prometeu ("vou ver o tempo") e nao chamou, mas a ferramenta e obvia: o Donnie chama
                    flags["force"], flags["force_text"], flags["forced_once"] = cand, src, True
                    log.warning("prometeu sem chamar; chamando %s por ele", cand)
                    if sp is not None:
                        sp.drop_held()
                    continue
                if lie:  # insistiu na mentira: troca por uma frase honesta
                    log.warning("segunda resposta ainda afirmava uma acao nao feita: %r", answer)
                    real = [re.sub(r"^(ERRO|PRECISA ENTRAR|ENVIADA):\s*", "", s) for s in says if s]
                    answer = (real[-1] if real else  # o que a ferramenta disse de verdade (erro, QR code...)
                              "Não mandei nenhuma mensagem ainda. Se quiser, peça de novo e eu confirmo antes de enviar."
                              if SEND_RE.search(normalize(answer)) else "Isso eu ainda não consigo fazer por aqui.")
                    if sp is not None:
                        sp.drop_held()
                        sp.say(answer)
                break
            calls = self._as_routine(text, calls, tools, state)
            calls = self._as_list(text, calls, tools)
            calls = self._as_notif(text, calls, tools)
            calls = self._as_chat_read(text, calls, tools)
            calls = self._as_reply(reply, calls)
            state["used"] = True
            state["tools"].update((c.get("function") or {}).get("name", "") for c in calls)
            if any(re.search(r"(enviar|mensagem|send|message|mcp_)", (c.get("function") or {}).get("name", ""))
                   for c in calls):
                state["sent"] = True
            if sp is not None:
                sp.release_held()
            if not used_tools:
                used_tools = True
                self.brain.start_task(text)
            think = False  # so pensa de novo se algo der errado
            earlier = self._tool_results(messages)  # o que cada chamada (ferramenta + argumentos) ja devolveu
            messages.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls})
            for i, call in enumerate(calls):
                fn = call.get("function") or {}
                name = fn.get("name", "")
                args = fn.get("arguments") or {}
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except Exception:
                        args = {}
                log.info("acao: %s %s", name, args)
                dropped = []
                for key in GROUNDED.get(name, ()):
                    # so a fala de agora: a mensagem do usuario tambem leva o contexto (data e hora atuais)
                    said_time = key in ("em_minutos", "horario") and TIME_SAID_RE.search(normalize(alarm_text(text)))
                    if key in ("em_minutos", "horario") and args.get(key) and not said_time:
                        log.warning("%s=%r sem nenhum horario dito pelo usuario: ignorado", key, args[key])
                        args = {k: v for k, v in args.items() if k != key}
                    elif (key not in ("em_minutos", "horario") and args.get(key)
                          and not self._grounded(str(args[key]), messages, most=key in ("mensagem", "itens"))):
                        log.warning("%s=%r nao apareceu na conversa: ignorado (inventado?)", key, args[key])
                        dropped.append(f"{key}={str(args[key])[:80]!r}")
                        args = {k: v for k, v in args.items() if k != key}
                sig = self._call_sig(name, args)
                before = earlier.get(sig)
                if before is not None and FAIL_RE.search(normalize(before)):
                    # mesma chamada, mesmos argumentos, ja falhou: repetir nao muda nada
                    self.mind.report_problem("chamada_repetida", name, (
                        f"Pedido do usuario: \"{text[:200]}\". Chamei {name}({args}) de novo e ela ja tinha devolvido: "
                        f"\"{before[:200]}\"."))
                    result = (f"REPETIDA: voce ja chamou {name} com esses mesmos argumentos e o resultado foi: "
                              f"\"{before[:300]}\". Repetir nao muda nada. Se o usuario ja deu a informacao que faltava,"
                              " passe-a nos argumentos. Se nao ha como, diga ao usuario com sinceridade o que falta.")
                    says.append("(" + result[:60])
                    messages.append({"role": "tool", "tool_name": name, "content": result})
                    state["blocked"] = name
                    think = True
                    continue
                res = self.actions.handle(name, args)
                if res.get("confirm"):
                    # para aqui: pergunta "Posso ...?" e guarda a conversa para continuar depois do sim/nao
                    for later in calls[i + 1:]:
                        messages.append({"role": "tool", "tool_name": (later.get("function") or {}).get("name", ""),
                                         "content": "Nao executada: aguardando a confirmacao da acao anterior."})
                    self._awaiting = res["confirm"]
                    self._paused = {"eid": res["confirm"], "text": text, "model": model, "messages": messages,
                                    "tools": tools, "max_tokens": max_tokens, "tool_name": name, "says": says,
                                    "start": start, "turn": turn, "args": args}
                    answer = " ".join([*says, res["say"]])
                    if sp is not None:
                        sp.say(res["say"])  # "Posso ...?"
                    self.brain.log_action(name, args, "esperando confirmacao")
                    self.brain.end_task(answer, waiting=True)
                    self._save_turn(turn, text, messages, start, answer)
                    return answer
                result = str(res["say"])
                if name == "whatsapp" and result.startswith("ENVIADA"):
                    state["sent"] = True  # so agora "mandei a mensagem" e verdade
                    state["sent_say"] = result
                says.append(result)
                self.brain.log_action(name, args, result)
                note = (f"\n(Nao usei {', '.join(dropped)}: o usuario nao disse isso. Se faltar essa informacao, "
                        "pergunte a ele; nunca invente.)" if dropped else "")
                messages.append({"role": "tool", "tool_name": name, "content": result[:3000] + note})
                if FAIL_RE.search(normalize(result)):
                    think = True  # deu errado: pondera antes da proxima tentativa
        else:
            answer = ""
        if not answer:  # sem frase final do modelo: fala os resultados das acoes
            answer = (" ".join(s for s in says if not s.startswith(("ERRO", "(")))
                      or "Não entendi direito. Pode falar de outro jeito?")  # nunca finge que fez
        if state.get("blocked") and (CLAIM_RE.search(normalize(answer)) or repeats(answer)):
            # ficou preso na mesma ferramenta e ainda promete: fala a verdade (a correcao ja esta proposta)
            answer = (f"Entendi “{text[:80]}”, mas não estou conseguindo usar isso na ferramenta "
                      f"{state['blocked']}. Anotei como um problema meu e deixei uma correção pronta para você "
                      "aprovar em Mente, Evolução.")
            if sp is not None:
                sp.drop_held()
                sp.say(answer)
        log.info("modelo %s respondeu em %.1fs", model, time.monotonic() - t0)
        if used_tools or self.brain.waiting:
            self.brain.end_task(answer, waiting=False)
        self._save_turn(turn, text, messages, start, answer)
        return answer

    def ask_text(self, text: str, speak: bool = False) -> str:
        """Pedido digitado no app: mesmo cerebro, mesmas ferramentas; fala a resposta so se voce quiser."""
        with self._turn_lock:
            self.on_event("heard", text)
            t0 = time.monotonic()
            self._set_state(PENSANDO)
            sp = Speaker(self) if speak else None
            try:
                said = normalize(text)
                if self._awaiting and (YES_RE.search(said) or NO_RE.search(said)):
                    eid, self._awaiting = self._awaiting, None
                    answer = self.resolve_pending(eid, bool(YES_RE.search(said) and not NO_RE.search(said)))
                else:
                    self._speaker = sp
                    answer = self._ask(text)
            except Exception as e:
                log.exception("pedido digitado")
                self.events.add("erro", "Não consegui responder", f"Pedido: {text}\nMotivo: {e}")
                answer = f"Deu um erro: {e}"
            finally:
                self._speaker = None
            if sp is not None:
                sp.say_if_silent(answer)
                sp.finish()
            self.on_event("answer", answer)
            self.events.add("conversa", text, answer, meta={"model": self.settings.get("model") or self.default_model,
                                                            "secs": round(time.monotonic() - t0, 1), "via": "texto"})
            self._set_state(self._idle_state())
            return answer

    def resolve_pending(self, eid: int, ok: bool) -> str:
        """Seu "sim"/"nao" para uma acao: executa (ou nao) e, se fazia parte de um pedido maior, continua."""
        answer = self.actions.approve(eid, ok)
        p = self._paused
        if not p or p["eid"] != int(eid):
            return answer
        self._paused = None
        result = answer if ok else "O usuario recusou esta acao; nao insista."
        p["messages"].append({"role": "tool", "tool_name": p["tool_name"], "content": str(result)[:3000]})
        self.brain.log_action(p["tool_name"], p.get("args") or {}, result)
        if not ok:
            self.brain.end_task(answer, waiting=False)
            self._save_turn(p["turn"], p["text"], p["messages"], p["start"], answer)
            return answer
        try:
            return self._agent_loop(p["text"], p["model"], p["messages"], p["tools"], p["max_tokens"],
                                    says=[*p["says"], answer], start=p["start"], turn=p["turn"])
        except Exception:
            log.exception("continuando depois da confirmacao")
            return answer

    def _say(self, text: str) -> None:
        from oj_compat import play_wav

        speed = float(self.settings["voice_speed"])
        engine = self.settings.get("tts_engine", "auto")
        audio, rate = None, 24000
        cloud_ok = self.tts is not None and getattr(self.tts, "backend_id", "") not in ("", None)
        if engine in ("auto", "elevenlabs") and cloud_ok and hasattr(self.tts, "stream"):
            try:
                if self._say_stream(text, speed):
                    return
            except Exception as e:
                log.warning("voz em streaming falhou (%s); tentando inteira", e)
        if engine in ("auto", "elevenlabs") and cloud_ok:
            try:
                r = self.tts.synthesize(text, voice_id=self.voice_id, speed=speed, output_format="wav")
                audio, rate = r.audio, r.sample_rate
            except Exception as e:
                # sem cota, sem internet ou chave invalida: cai para a voz do Windows (nao fica mudo)
                log.warning("voz da nuvem falhou (%s); usando a voz do Windows", e)
                if engine == "elevenlabs" and not getattr(self, "_warned_tts", False):
                    self._warned_tts = True
                    self.events.add("erro", "A voz da ElevenLabs falhou; usei a voz do Windows", str(e)[:300])
        if audio is None:
            import voz_windows

            if not getattr(self, "_win_voice", None):
                self._win_voice = voz_windows.pick_voice(self.settings.get("windows_voice", ""))
            audio = voz_windows.synthesize(text, self._win_voice, speed)
            rate = 0  # o WAV ja diz a taxa
        self._speaking = True
        try:
            play_wav(audio, sample_rate=rate or 22050)
        finally:
            self._speaking = False

    def _say_stream(self, text: str, speed: float) -> bool:
        """Toca a voz conforme ela chega da ElevenLabs (comeca a falar em ~0,5 s)."""
        self._interrupt = False
        gen = self.tts.stream(text, voice_id=self.voice_id, speed=speed)
        first = next(gen, None)  # erro de rede/cota aparece aqui, antes de abrir o audio
        if first is None:
            return False
        self._speaking = True
        rest = first
        try:
            with sd.RawOutputStream(samplerate=24000, channels=1, dtype="int16", blocksize=2400) as out:
                for chunk in gen:
                    if self._interrupt or self.should_stop():
                        break
                    rest += chunk
                    n = len(rest) // 2 * 2  # amostras de 16 bits inteiras
                    out.write(rest[:n])
                    rest = rest[n:]
                if not self._interrupt:
                    out.write(rest[: len(rest) // 2 * 2] + b"\x00\x00" * 2400)  # 0,1 s de silencio no fim
        finally:
            self._speaking = False
        return True

    def _stt_text(self, audio: np.ndarray) -> str:
        """Transcricao rapida usada durante as pausas (Parakeet; ou o Whisper leve, se for o motor)."""
        if getattr(self, "parakeet", None) is not None:
            t0 = time.monotonic()
            with self._stt_lock:
                text = self.parakeet(audio)
            log.info("stt parakeet %.2fs (%.1fs de fala)", time.monotonic() - t0, len(audio) / SAMPLE_RATE)
            return text
        return self._whisper_text(audio, fast=True)

    def _transcribe(self, audio: np.ndarray, fast: bool = False) -> str:
        spec = getattr(getattr(self, "mic", None), "spec", None)
        if spec is not None and spec[0] is audio and (getattr(self, "parakeet", None) is not None or fast):
            return spec[1]  # ja transcrito durante a sua pausa: zero espera
        if getattr(self, "parakeet", None) is not None:
            self.last_stt_ts = time.time()
            return self._stt_text(audio)
        return self._whisper_text(audio, fast)

    def _whisper_text(self, audio: np.ndarray, fast: bool = False) -> str:
        """fast=True: modelo leve so para saber se chamaram o Donnie (~0,7 s em vez de ~2,3 s)."""
        model = self.whisper_fast if fast and getattr(self, "whisper_fast", None) else self.whisper
        t0 = time.monotonic()
        with self._stt_lock:  # microfone e audio do PC (reuniao) dividem o mesmo modelo
            segs, _ = model.transcribe(
                audio, language=self.language, beam_size=1, vad_filter=False,  # a fala ja vem recortada pelo Silero
                without_timestamps=True, condition_on_previous_text=False,
                initial_prompt=f"{self.name}, oi {self.name}.",
            )
            # descarta "falas" que o modelo inventa no silencio/ruido (ex.: repetir o prompt)
            text = " ".join(s.text for s in segs
                            if not (s.no_speech_prob > 0.6 and s.avg_logprob < -0.7)).strip()
        self.last_stt_ts = time.time()
        log.info("stt %s %.2fs", "rapido" if model is not self.whisper else "preciso", time.monotonic() - t0)
        # o audio so existe em memoria: nada e salvo em disco
        return text

    def _converse(self, request: str) -> None:
        """Responde e segue ouvindo alguns segundos sem precisar do nome."""
        while request and not self.should_stop():
            if self.alarm_command(request):
                return
            self.learner.ingest(request, "jarvis")
            self.on_event("heard", request)
            if self.settings.get("sound_end", True):
                self.sound("fim")
            # resposta a uma pergunta "Posso ...?" de uma acao que pede confirmacao
            if self._awaiting:
                eid, self._awaiting = self._awaiting, None
                said = normalize(request)
                if YES_RE.search(said) and not NO_RE.search(said):
                    self._set_state(PENSANDO)
                    answer = self.resolve_pending(eid, True)
                elif NO_RE.search(said):
                    answer = self.resolve_pending(eid, False)
                else:
                    answer = None  # falou de outra coisa: a aprovacao continua em Pendencias
                if answer:
                    self.on_event("answer", answer)
                    self._set_state(FALANDO)
                    self._say(answer)
                    self._set_state(self._idle_state())
                    return
            # "bom dia", "o que aconteceu?", "me atualiza": monta e fala o resumo
            if BRIEF_RE.search(normalize(request)) and len(normalize(request).split()) <= 9:
                self._set_state(PENSANDO)
                self.briefing("voz", speak=True, wait=True)
                return
            self._set_state(PENSANDO)
            t0 = time.monotonic()
            sp = None
            try:
                with self._turn_lock:
                    sp = self._speaker = Speaker(self)  # comeca a falar a 1a frase enquanto o resto e gerado
                    answer = self._ask(request)
            except Exception as e:
                self._speaker = None
                if sp is not None:
                    sp.finish()
                log.exception("falha ao responder")
                self.on_event("info", f"Erro no modelo: {e}")
                self.events.add("erro", "Não consegui responder", f"Pedido: {request}\nMotivo: {e}")
                self._set_state(ERRO)
                if self.settings.get("sound_errors", True):
                    self.sound("erro")
                time.sleep(1.5)
                return
            log.info("resposta: %s", answer)
            self.on_event("answer", answer)
            model = self.settings.get("model") or self.default_model
            self._speaker = None
            sp.say_if_silent(answer)  # nada foi falado no streaming (ex.: resposta montada dos resultados)
            sp.finish()  # espera terminar de falar
            self.events.add("conversa", request, answer,
                            meta={"model": model, "secs": round(time.monotonic() - t0, 1)})
            follow = float(self.opt("followup", self.settings["followup_s"]))
            if self._awaiting:
                follow = max(follow, 8.0)  # ele fez uma pergunta: espera o "sim" ou "nao"
            if self.brain.waiting:
                follow = max(follow, 12.0)  # perguntou algo sobre a tarefa: da tempo de voce pensar
            if follow <= 0 or self.settings["muted"]:
                return
            self.mic.flush()
            self._set_state(OUVINDO)
            audio = self.mic.next_utterance(timeout=follow)
            if audio is None:
                return
            self._set_state(ENTENDENDO)
            request = self._transcribe(audio)
            if request:
                log.info("ouvi (seguindo a conversa): %s", request)  # sem isso a revisao nao ve o que foi pedido

    @staticmethod
    def _log_heard(text: str) -> str:
        """Pedido ouvido sem passar pelo 'ouvi:' do nome (atalho, ou so o nome e depois o pedido)."""
        if text:
            log.info("ouvi (sem o nome): %s", text)
        return text

    def _load_whisper(self) -> None:
        from faster_whisper import WhisperModel

        threads = max(1, int(self.settings.get("whisper_threads", 4)))
        self.parakeet = None
        if self.settings.get("stt_engine", "parakeet") == "parakeet":
            try:
                import escuta

                if escuta.available():
                    self.on_event("info", "Carregando reconhecimento de voz (Parakeet)...")
                    self.parakeet = escuta.Parakeet(threads)
                    # whisper leve so para confirmar o nome em falas curtas (a Parakeet as vezes acha que e frances)
                    self.whisper_fast = WhisperModel("base", device="cpu", compute_type="int8", cpu_threads=threads)
                    self.whisper = self.whisper_fast
                    self.whisper_name = "parakeet"
                    return
            except Exception:
                log.exception("Parakeet falhou; usando o Whisper")
        name = self.settings.get("whisper_model") or self._fallback_whisper
        self.on_event("info", f"Carregando reconhecimento de voz ({name})...")
        self.whisper = WhisperModel(name, device="cpu", compute_type="int8", cpu_threads=threads)
        self.whisper_name = name
        # modelo leve so para ouvir o nome: o preciso so roda quando o pedido e mesmo para o Donnie
        fast = "base" if name not in ("base", "tiny") else None
        self.whisper_fast = WhisperModel(fast, device="cpu", compute_type="int8", cpu_threads=threads) if fast else None
        log.info("whisper %s (+%s para o nome), %d threads, CPU", name, fast or "-", threads)

    def _apply_reloads(self) -> None:
        if self._reload_whisper:
            self._reload_whisper = False
            self._set_state(INICIANDO)
            self._load_whisper()
            self.on_event("info", f"Pronto. Diga \"{self.name}\".")
            self._set_state(self._idle_state())
        if self._reload_mic:
            self._reload_mic = False
            self._set_state(INICIANDO)
            self.mic.close()
            self.on_event("info", "Trocando microfone (fique em silencio)...")
            self.mic = Mic(self)
            self.on_event("info", f"Pronto. Diga \"{self.name}\".")
            self._set_state(self._idle_state())

    def setup(self) -> None:
        from faster_whisper import WhisperModel
        from oj_compat import get_tts_backend, load_config, voice_preferences

        config = load_config()
        self.default_model = config.intelligence.default_model or "qwen3:4b-instruct-2507-q4_K_M"
        sp = config.speech
        self.language = sp.language or "pt"
        self._fallback_whisper = sp.model or "small"
        self._load_whisper()
        backend_id, self.voice_id, _ = voice_preferences(config)
        self.tts = get_tts_backend(backend_id)
        log.info("voz: %s (%s)", getattr(self.tts, "backend_id", None), self.voice_id)
        self.on_event("info", "Calibrando microfone (silencio)...")
        self.mic = Mic(self)

    def run(self) -> None:
        if STOP_FILE.exists():
            STOP_FILE.unlink()
        self._set_state(INICIANDO)
        try:
            self.setup()
        except Exception as e:
            log.exception("falha ao iniciar")
            self.on_event("info", f"Falha ao iniciar: {e}")
            self.events.add("erro", "O Donnie não conseguiu ligar", str(e))
            self._set_state(ERRO)
            return
        log.info("pronto: diga 'Donnie'")
        self._warm_model()  # ja carrega o modelo na placa: a 1a resposta nao espera ~18 s
        self.on_event("info", f"Pronto. Diga \"{self.name}\".")
        prev = self.events.list(limit=1, kind="sistema")
        if not (prev and prev[0]["title"] == "Donnie ligado" and time.time() - prev[0]["ts"] < 1800):
            self.events.add("sistema", "Donnie ligado",  # religou em menos de 30 min: nao repete no feed
                            f"Modelo {self.settings.get('model') or self.default_model}, "
                            f"reconhecimento {'preciso' if self.whisper_name == 'small' else 'rápido'}.")
        if self.settings.get("sound_ready", False):
            self.sound("pronto")
        self._set_state(self._idle_state())
        threading.Thread(target=self.learner.run, name="aprendizado", daemon=True).start()
        threading.Thread(target=self._watch_fullscreen, name="vigia-jogo", daemon=True).start()
        threading.Thread(target=self._watch_briefing, name="vigia-bom-dia", daemon=True).start()
        threading.Thread(target=self.actions.run_reminders, name="lembretes", daemon=True).start()
        threading.Thread(target=self.mind.run, name="mente", daemon=True).start()
        if self.settings.get("hotkey", True):
            import modos

            modos.Hotkey(self.listen_now)  # Ctrl+Alt+J: aperte para falar

        while not self.should_stop():
            try:
                self._apply_reloads()
            except Exception as e:
                log.exception("falha ao recarregar")
                self.on_event("info", f"Falha ao trocar: {e}")
                self._set_state(ERRO)
                time.sleep(2)
                continue
            forced = self.force_listen.is_set()

            def started() -> None:
                if self.force_listen.is_set():
                    self._set_state(OUVINDO)

            audio = self.mic.next_utterance(
                timeout=8.0 if forced else 0.5, on_start=started,
                max_s=None if forced or self.recording is not None else 8.0
            )
            # o botao pode ter sido apertado enquanto ja estava ouvindo
            forced = forced or self.force_listen.is_set()
            if audio is None:
                if forced:
                    self.force_listen.clear()
                    self._set_state(self._idle_state())
                continue
            if forced:
                self.force_listen.clear()
                self._set_state(ENTENDENDO)
                self._converse(self._log_heard(self._transcribe(audio)))
                self._set_state(self._idle_state())
                continue

            # modo Jogo: nao transcreve nada (CPU livre); so o atalho Ctrl+Alt+J faz ele ouvir
            if self.mode == "jogo" and self.opt("wake", False) is False and not self.alarm.ringing:
                continue
            rec = self.recording
            if rec is not None and not self.opt("capture_mic", True):
                continue  # aula so com audio do PC: o microfone fica de fora
            text = self._transcribe(audio, fast=rec is None)  # ata de reuniao/aula usa sempre o preciso
            if not text:
                continue
            text = self._fix_wake(text)  # "Jervis", "Járvis", "Charvis"... viram "Donnie"
            # alarme tocando: "para" / "soneca" valem sem o nome (frases curtas, para nao pegar a TV)
            if self.alarm.ringing and len(normalize(text).split()) <= 8 and self.alarm_command(text):
                continue
            if (rec is None and getattr(self, "parakeet", None) is not None and getattr(self, "whisper_fast", None)
                    and len(audio) < 3.5 * SAMPLE_RATE and not self.wake_re.search(normalize(text))):
                # a Parakeet detecta o idioma sozinha e um "Donnie" curto vira "J'ai" (frances):
                # confere com o Whisper leve, forcado em portugues e esperando o nome
                alt = self._fix_wake(self._whisper_text(audio, fast=True))
                if self.wake_re.search(normalize(alt)):
                    log.info("nome confirmado pelo whisper: %r -> %r", text[:30], alt[:30])
                    text = alt
            if rec is not None:
                rec.add("Você", text)
                self.on_event("rec_line", text)
                if not (self.opt("respond", False) and self.wake_re.search(normalize(text))):
                    continue  # em reuniao/aula ele so anota (a menos que a opcao responder esteja ligada)
            if self.mode == "jogo" and not self.wake_re.search(normalize(text)):
                continue
            if not self.wake_re.search(normalize(text)):
                if len(audio) < 4 * SAMPLE_RATE:  # diagnostico: so o comeco de falas curtas (onde a gente chama)
                    log.info("sem o nome: %r", " ".join(normalize(text).split()[:3]))
                self.learner.ingest(text, "ambiente")  # fala do dia a dia (so se o aprendizado estiver ligado)
                self.on_event("ambient", None)
                continue
            log.info("ouvi: %s", text)
            if self.settings.get("beep", True):
                self.sound("ativou")
            self._warm_model()  # carrega o modelo e o comeco do prompt enquanto voce ainda fala
            if len(strip_wake(text, self.wake_re)) < 2:
                self.on_event("heard", text)
                if self.settings.get("wake_reply", False):
                    self._set_state(FALANDO)
                    try:
                        self._say("Oi! Pode falar.")
                    except Exception:
                        log.exception("falha na voz")
                    self.mic.flush()
                self._set_state(OUVINDO)  # ja ouvindo: o som e a luz avisam, sem esperar uma frase falada
                audio = self.mic.next_utterance(timeout=float(self.settings["followup_s"]) or 8.0)
                if audio is not None:
                    self._set_state(ENTENDENDO)
                    self._converse(self._log_heard(self._transcribe(audio)))
            else:
                self._set_state(ENTENDENDO)
                if rec is None and getattr(self, "whisper_fast", None) and getattr(self, "parakeet", None) is None:
                    text = self._transcribe(audio) or text  # pedido junto com o nome: ouve de novo com o preciso
                self._converse(text)
            self._set_state(self._idle_state())

        log.info("encerrado")
        self.on_event("stopped", None)


def acquire_single_instance() -> socket.socket | None:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", LOCK_PORT))
        return s
    except OSError:
        return None


if __name__ == "__main__":
    lock = acquire_single_instance()
    if lock is None:
        log.info("ja existe um Donnie ouvindo; saindo")
        sys.exit(0)
    Assistant(lambda kind, data: log.info("%s: %s", kind, data)).run()
