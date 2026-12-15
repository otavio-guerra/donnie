"""Catalogo das ferramentas do Donnie (TOOLS, categorias, permissoes) e utilitarios comuns.

Saiu do acoes.py sem mudar o codigo; o acoes reexporta tudo daqui."""

from __future__ import annotations


import datetime as dt
import difflib
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
import webbrowser
from contextlib import contextmanager
from pathlib import Path

log = logging.getLogger("jarvis_voz.acoes")
HOME = Path(os.path.expanduser("~"))

TOOLS = [
    {"type": "function", "function": {
        "name": "criar_lembrete", "description": ("Cria um lembrete ou timer ('me lembra de...', 'me avisa daqui a...')."
                                                  " Se o usuario nao disse quando, chame mesmo assim so com o texto."),
        "parameters": {"type": "object", "properties": {
            "texto": {"type": "string", "description": "do que lembrar"},
            "em_minutos": {"type": "number", "description": "daqui a quantos minutos (para 'daqui a X')"},
            "horario": {"type": "string", "description": "HH:MM em 24h para um horario especifico (seis da tarde = 18:00)"},
            "data": {"type": "string", "description": "AAAA-MM-DD se nao for hoje"}}, "required": ["texto"]}}},
    {"type": "function", "function": {
        "name": "criar_alarme", "description": ("Alarme/despertador que toca ate o usuario mandar parar ('me acorda as"
                                                " 7h', 'poe um alarme pras 6:30', 'alarme todo dia util as 6h')."),
        "parameters": {"type": "object", "properties": {
            "horario": {"type": "string", "description": "HH:MM em 24h; sem 'da tarde/noite' e de manha (seis e meia = 06:30)"},
            "em_minutos": {"type": "number", "description": "daqui a quantos minutos (para 'daqui a X')"},
            "data": {"type": "string", "description": "AAAA-MM-DD se nao for hoje nem amanha"},
            "dias": {"type": "string", "description": "so se repete: todo_dia, dias_uteis, fim_de_semana ou 'segunda,quarta'"},
            "texto": {"type": "string", "description": "motivo, se o usuario disse (ex.: 'reuniao')"}}}}},
    {"type": "function", "function": {
        "name": "criar_rotina", "description": ("Agenda algo que se REPETE: todo dia, dias uteis ou certos dias da"
                                                " semana, num horario. Na hora voce mesmo faz o pedido (ex.: 'todo dia"
                                                " as 8h me fala o tempo e o dolar', 'toda segunda as 9h me lembra de"
                                                " pagar o aluguel')."),
        "parameters": {"type": "object", "properties": {
            "pedido": {"type": "string", "description": "o que fazer na hora, com as palavras do usuario, sem o horario"},
            "horario": {"type": "string", "description": "HH:MM em 24h"},
            "dias": {"type": "string", "description": ("todo_dia, dias_uteis, fim_de_semana ou dias da semana separados"
                                                       " por virgula (ex.: 'segunda,quarta')")}},
            "required": ["pedido"]}}},
    {"type": "function", "function": {
        "name": "listar_lembretes", "description": "Diz quais lembretes e rotinas estao agendados.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "cancelar_lembrete", "description": "Cancela um lembrete ou uma rotina agendada.",
        "parameters": {"type": "object", "properties": {"texto": {"type": "string", "description": "parte do texto do lembrete"}},
                       "required": ["texto"]}}},
    {"type": "function", "function": {
        "name": "pomodoro", "description": ("Pomodoro: blocos de foco com pausas, avisando cada troca ('comeca um"
                                            " pomodoro', 'pomodoro de 50 minutos'); 'parar' encerra."),
        "parameters": {"type": "object", "properties": {
            "acao": {"type": "string", "enum": ["iniciar", "parar"]},
            "foco": {"type": "number", "description": "minutos de foco (padrao 25)"},
            "pausa": {"type": "number", "description": "minutos de pausa (padrao 5)"},
            "ciclos": {"type": "number", "description": "quantos blocos de foco (padrao 4)"}},
            "required": ["acao"]}}},
    {"type": "function", "function": {
        "name": "habito", "description": ("Lembrete de habito que repete enquanto o usuario usa o PC: beber agua ou"
                                          " fazer pausa ('me lembra de beber agua a cada hora'). minutos=0 desliga."),
        "parameters": {"type": "object", "properties": {
            "tipo": {"type": "string", "enum": ["agua", "pausa"]},
            "minutos": {"type": "number", "description": "intervalo; 0 desliga"}}, "required": ["tipo", "minutos"]}}},
    {"type": "function", "function": {
        "name": "anotar", "description": "Salva uma nota ou uma tarefa do usuario.",
        "parameters": {"type": "object", "properties": {"texto": {"type": "string"},
                                                        "tipo": {"type": "string", "enum": ["nota", "tarefa"]}},
                       "required": ["texto", "tipo"]}}},
    {"type": "function", "function": {
        "name": "lista", "description": ("Lista de compras, de tarefas ou outra lista do usuario: colocar itens, dizer o"
                                         " que tem, tirar o que ele ja comprou/fez ou limpar. Use para 'poe X na lista',"
                                         " 'o que tem na lista?', 'tira X da lista', 'ja comprei X', 'limpa a lista'."),
        "parameters": {"type": "object", "properties": {
            "acao": {"type": "string", "enum": ["adicionar", "ver", "tirar", "limpar"]},
            "itens": {"type": "string", "description": "os itens com as palavras do usuario, separados por virgula"},
            "nome": {"type": "string", "description": "qual lista: 'compras' (padrao), 'tarefas' ou o nome que ele disser"}},
            "required": ["acao"]}}},
    {"type": "function", "function": {
        "name": "abrir", "description": ("Abre um programa, site ou pasta de projeto. Para abrir um site num navegador "
                                         "especifico (Brave, Chrome, Edge, Firefox, Opera), passe url e navegador."),
        "parameters": {"type": "object", "properties": {
            "alvo": {"type": "string", "description": "nome do app, site, projeto ou navegador"},
            "tipo": {"type": "string", "enum": ["app", "site", "projeto"]},
            "url": {"type": "string", "description": ("endereco completo quando for um site. Live ou canal de alguem: "
                                                      "https://www.twitch.tv/<nome> (ou youtube.com/@<nome> se disser YouTube)")},
            "navegador": {"type": "string", "description": "navegador pedido pelo usuario, se ele disser qual"}},
            "required": ["alvo"]}}},
    {"type": "function", "function": {
        "name": "fechar_app", "description": "Fecha um programa aberto no computador (ex.: TeamSpeak, Discord, Spotify).",
        "parameters": {"type": "object", "properties": {
            "nome": {"type": "string", "description": "nome do programa"},
            "forcar": {"type": "boolean", "description": "so true se o usuario pedir para forcar ou matar o processo"}},
            "required": ["nome"]}}},
    {"type": "function", "function": {
        "name": "executar_comando", "description": ("Roda um comando do PowerShell no computador e devolve a saida. "
                                                    "Use so quando nenhuma outra ferramenta servir."),
        "parameters": {"type": "object", "properties": {"comando": {"type": "string"}}, "required": ["comando"]}}},
    {"type": "function", "function": {
        "name": "buscar_web", "description": ("Voce CONSEGUE consultar a internet agora e receber a resposta: cotacao do"
                                              " dolar/euro/bitcoin, preco de produto, noticias, resultados de jogos,"
                                              " qualquer fato atual. Use sempre que a resposta depender de algo de hoje"
                                              " ou que voce nao sabe com certeza. Tambem CONVERTE valores de moeda ou"
                                              " unidade com a conta pronta ('300 dolares em reais', '10 milhas em km')."),
        "parameters": {"type": "object", "properties": {"pergunta": {"type": "string", "description": (
            "o que pesquisar, com as palavras e os numeros do usuario (ex.: 'preco RTX 4070 Super',"
            " '300 dolares em reais')")}}, "required": ["pergunta"]}}},
    {"type": "function", "function": {
        "name": "ler_whatsapp", "description": ("Le as conversas mais recentes do WhatsApp Web aberto no navegador do"
                                                " usuario (nome, hora, previa e total de nao lidas), sem abrir nenhuma."
                                                " Use para 've meu WhatsApp', 'tem mensagem importante?', 'quem me"
                                                " mandou mensagem?'. Com conversa=<nome>, abre essa conversa ou"
                                                " grupo e le as ultimas mensagens dela ('le a conversa da Ana', 'o que"
                                                " meu irmao me mandou?', 'o que falaram no grupo da familia?'). Para"
                                                " mandar mensagem, use whatsapp."),
        "parameters": {"type": "object", "properties": {
            "conversa": {"type": "string", "description": ("so o nome do contato ou grupo que o usuario disse, para ler"
                                                           " as mensagens dela (vazio = lista de conversas)")}}}}},
    {"type": "function", "function": {
        "name": "ler_email", "description": ("Le os e-mails mais recentes da caixa de entrada do Gmail/Outlook aberto"
                                             " no navegador do usuario (remetente, assunto, previa e total de nao"
                                             " lidos), sem abrir nenhum. Use para 'tenho e-mail novo?', 've meus"
                                             " e-mails', 'chegou e-mail do banco?', 'algum e-mail importante?'."),
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "ler_tela", "description": ("Le o texto de uma janela aberta no PC (ou da janela da frente): pagina do"
                                            " navegador, documento, chat. Use quando ele falar do que esta na"
                                            " tela ou numa janela/aba aberta."),
        "parameters": {"type": "object", "properties": {"janela": {"type": "string", "description": (
            "parte do nome da janela ou aba (ex.: 'YouTube', 'Word'); vazio = a janela da frente")}}}}},
    {"type": "function", "function": {
        "name": "pesquisar", "description": ("Abre uma pesquisa no navegador para o usuario VER (so quando ele pedir"
                                             " para abrir). Para saber a resposta, use buscar_web."),
        "parameters": {"type": "object", "properties": {"consulta": {"type": "string"}}, "required": ["consulta"]}}},
    {"type": "function", "function": {
        "name": "delegar", "description": ("Voce CONSEGUE pedir tarefas ao Claude Code ou ao Codex por aqui: use quando"
                                           " o usuario disser 'pede pro Claude/Codex...', 'manda o Claude...'. Eles"
                                           " trabalham num projeto (pasta) do usuario."),
        "parameters": {"type": "object", "properties": {"agente": {"type": "string", "enum": ["claude", "codex"]},
                                                        "projeto": {"type": "string"}, "tarefa": {"type": "string"}},
                       "required": ["agente", "tarefa"]}}},
    {"type": "function", "function": {
        "name": "midia", "description": "Controla musica/video e o volume do PC (Spotify, YouTube, qualquer player).",
        "parameters": {"type": "object", "properties": {
            "acao": {"type": "string", "enum": ["tocar_pausar", "proxima", "anterior", "aumentar_volume",
                                                 "diminuir_volume", "mudo", "volume"]},
            "nivel": {"type": "number", "description": "0 a 100, so para acao=volume"}}, "required": ["acao"]}}},
    {"type": "function", "function": {
        "name": "janela", "description": "Traz para a frente, minimiza ou maximiza a janela de um programa aberto.",
        "parameters": {"type": "object", "properties": {
            "nome": {"type": "string"}, "acao": {"type": "string", "enum": ["focar", "minimizar", "maximizar"]}},
            "required": ["nome", "acao"]}}},
    {"type": "function", "function": {
        "name": "ler_copiado", "description": ("Le o que o usuario copiou (Ctrl+C). Use SEMPRE que ele falar de algo que"
                                               " copiou: 'isso que eu copiei', 'o que ta no ctrl c', 'traduz/resume/"
                                               "explica isso que copiei'. Sem ela voce nao ve o texto."),
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "tempo", "description": "Previsao do tempo (temperatura e chance de chuva) de hoje, amanha ou depois.",
        "parameters": {"type": "object", "properties": {
            "cidade": {"type": "string", "description": "Cidade que o usuario falou, com o estado se ele disse"
                       " (ex.: 'Itabira, Minas Gerais'). Vazio = a cidade salva do usuario."},
            "quando": {"type": "string", "enum": ["hoje", "amanha", "depois_de_amanha"]}}}}},
    {"type": "function", "function": {
        "name": "agenda", "description": ("Le os compromissos da agenda do usuario (Google Agenda/Outlook): reunioes,"
                                          " aulas, aniversarios, eventos. Use para 'o que eu tenho hoje?', 'tenho"
                                          " reuniao amanha?', 'como ta minha semana?', 'qual meu proximo compromisso?'."),
        "parameters": {"type": "object", "properties": {"quando": {"type": "string", "description": (
            "'hoje', 'amanha', 'depois de amanha', 'semana', 'proxima semana', um dia da semana ('sexta') ou uma"
            " data ('20/11'), como o usuario falou. Vazio = hoje.")}}}}},
    {"type": "function", "function": {
        "name": "arquivos", "description": ("Acha arquivos do usuario no PC (Downloads, Documentos, Area de Trabalho,"
                                            " Imagens, abertos recentemente) pelo nome, tipo e data e abre se ele pedir."
                                            " Use para 'abre aquele PDF que baixei hoje', 'qual o ultimo arquivo que"
                                            " baixei?', 'acha a planilha de gastos', 'abre a pasta Downloads'."),
        "parameters": {"type": "object", "properties": {
            "busca": {"type": "string", "description": ("o que o usuario falou do arquivo, com as palavras dele (ex.:"
                                                        " 'pdf que baixei hoje', 'planilha de gastos'); vazio = o mais recente")},
            "tipo": {"type": "string", "enum": ["pdf", "imagem", "video", "audio", "planilha", "documento",
                                                 "apresentacao", "compactado", "instalador", "pasta", "qualquer"]},
            "quando": {"type": "string", "description": "'hoje', 'ontem', 'semana' ou 'mes' se ele disser; vazio = qualquer data"},
            "abrir": {"type": "boolean", "description": "true se ele pediu para abrir; false para so dizer quais sao"}}}}},
    {"type": "function", "function": {
        "name": "energia", "description": ("Bloqueia a tela, suspende, reinicia ou desliga o PC, agora ou daqui a X"
                                           " minutos ('desliga o PC daqui a 1 hora'); 'cancelar' desfaz o agendado."),
        "parameters": {"type": "object", "properties": {
            "acao": {"type": "string", "enum": ["bloquear", "suspender", "reiniciar", "desligar", "cancelar"]},
            "em_minutos": {"type": "number", "description": "daqui a quantos minutos (so desligar/reiniciar)"}},
            "required": ["acao"]}}},
    {"type": "function", "function": {
        "name": "whatsapp", "description": ("Abre o WhatsApp, entra numa conversa ou grupo pelo nome e, se o usuario "
                                            "pedir, manda uma mensagem. Use para qualquer pedido de mensagem no WhatsApp."),
        "parameters": {"type": "object", "properties": {
            "destino": {"type": "string", "description": ("so o nome do contato ou grupo, como o usuario falou, sem "
                                                          "palavras como 'grupo', 'WhatsApp' ou 'zap' (ex.: 'Eu', 'Ana')")},
            "mensagem": {"type": "string", "description": "texto a enviar (vazio = so abrir a conversa)"}},
            "required": ["destino"]}}},
]

CATEGORY = {"criar_lembrete": "lembrete", "criar_alarme": "lembrete", "criar_rotina": "lembrete", "listar_lembretes": "lembrete", "cancelar_lembrete": "lembrete",
            "pomodoro": "lembrete", "copiar_texto": "nota", "habito": "lembrete", "gerar_senha": "nota", "anotar": "nota", "lista": "nota", "abrir": "abrir", "pesquisar": "pesquisar", "delegar": "delegar",
            "fechar_app": "fechar", "executar_comando": "comando", "midia": "midia", "janela": "janela",
            "ler_copiado": "ler", "tempo": "ler", "buscar_web": "ler", "ler_whatsapp": "ler", "ler_email": "ler", "ler_tela": "ler", "agenda": "ler", "arquivos": "abrir", "energia": "energia", "whatsapp": "abrir"}
CATEGORY_LABEL = {"lembrete": "Lembretes e timers", "nota": "Notas, tarefas e listas", "abrir": "Abrir apps, sites, projetos e arquivos",
                  "fechar": "Fechar programas", "midia": "Música, vídeo e volume", "janela": "Mexer nas janelas",
                  "ler": "Ler (copiado, tempo, agenda, internet, WhatsApp, e-mail, notificações e janelas)", "pesquisar": "Pesquisar na internet",
                  "mensagem": "Mandar mensagens no WhatsApp",
                  "delegar": "Mandar tarefa para agentes", "comando": "Rodar comandos no PowerShell",
                  "energia": "Bloquear, suspender, reiniciar e desligar", "mcp": "Ferramentas MCP (Desigma e outros)"}
DEFAULT_PERM = {"lembrete": "auto", "nota": "auto", "abrir": "auto", "fechar": "auto", "pesquisar": "auto",
                "midia": "auto", "janela": "auto", "ler": "auto", "energia": "perguntar", "mensagem": "perguntar",
                "delegar": "perguntar", "comando": "perguntar", "mcp": "perguntar"}
VK = {"tocar_pausar": 0xB3, "proxima": 0xB0, "anterior": 0xB1, "aumentar_volume": 0xAF, "diminuir_volume": 0xAE,
      "mudo": 0xAD}
# processos que o Donnie nunca fecha (o Windows, o proprio Donnie e o modelo)
PROTECTED = {"system", "idle", "registry", "smss", "csrss", "wininit", "winlogon", "services", "lsass", "svchost",
             "dwm", "explorer", "fontdrvhost", "sihost", "ctfmon", "taskhostw", "runtimebroker", "conhost",
             "audiodg", "searchhost", "startmenuexperiencehost", "shellexperiencehost", "textinputhost",
             "lockapp", "securityhealthservice", "msmpeng", "python", "pythonw", "uv", "ollama", "ollama app",
             "msedgewebview2", "powershell", "pwsh", "cmd", "windowsterminal", "openconsole"}
BROWSERS = {
    "brave": ["BraveSoftware\\Brave-Browser\\Application\\brave.exe"],
    "chrome": ["Google\\Chrome\\Application\\chrome.exe"],
    "edge": ["Microsoft\\Edge\\Application\\msedge.exe"],
    "firefox": ["Mozilla Firefox\\firefox.exe"],
    "opera gx": ["Programs\\Opera GX\\opera.exe"],
    "opera": ["Programs\\Opera\\opera.exe"],
    "vivaldi": ["Vivaldi\\Application\\vivaldi.exe"],
}
BROWSER_NAME = {"brave": "Brave", "chrome": "Chrome", "edge": "Edge", "firefox": "Firefox", "opera gx": "Opera GX",
                "opera": "Opera", "vivaldi": "Vivaldi"}
SITES = {"youtube": "https://www.youtube.com", "gmail": "https://mail.google.com", "google": "https://www.google.com",
         "agenda": "https://calendar.google.com", "drive": "https://drive.google.com", "github": "https://github.com",
         "whatsapp": "https://web.whatsapp.com", "chatgpt": "https://chatgpt.com", "claude": "https://claude.ai",
         "notion": "https://www.notion.so", "figma": "https://www.figma.com", "linkedin": "https://www.linkedin.com",
         "instagram": "https://www.instagram.com", "spotify": "https://open.spotify.com",
         "twitch": "https://www.twitch.tv", "kick": "https://kick.com", "x": "https://x.com", "twitter": "https://x.com"}
AGENT_NAME = {"claude": "Claude Code", "codex": "Codex"}
# "abrir" com cara de arquivo do PC (o modelo as vezes manda para abrir em vez de arquivos)
FILE_REQ_RE = re.compile(r"\b(pdfs?|arquivos?|planilhas?|boletos?|comprovantes?|curriculos?|que (eu )?(baixei|salvei|recebi)"
                         r"|baixad[oa]s?|downloads?|pasta (de |dos? |das? |minha |meus |minhas )?(downloads?|documentos|"
                         r"imagens|fotos|videos|musicas|area de trabalho))\b|\.(pdf|docx?|xlsx?|pptx?|txt|csv|zip|rar|png|"
                         r"jpe?g|mp4|mp3)$")
APP_ALIASES = {"vs code": "visual studio code", "vscode": "visual studio code", "code": "visual studio code",
               "word": "word", "excel": "excel", "powerpoint": "powerpoint", "explorador": "explorador de arquivos",
               "calculadora": "calculadora", "bloco de notas": "bloco de notas", "terminal": "terminal",
               "configuracoes": "configurações", "edge": "microsoft edge"}


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", (text or "").lower())
    return "".join(c for c in text if not unicodedata.combining(c)).strip()


def _task(text: str) -> str:
    """Tarefa no meio de uma frase: sem maiuscula inicial e sem pontuacao final."""
    text = (text or "").strip().rstrip(".!?;")
    return text[:1].lower() + text[1:] if text[:2] != text[:2].upper() else text


def _best(query: str, names: list[str], cutoff: float = 0.55) -> str | None:
    q = _norm(query)
    exact = [n for n in names if _norm(n) == q]
    if exact:
        return exact[0]
    contains = [n for n in names if q and q in _norm(n)]
    if contains:
        return min(contains, key=len)
    m = difflib.get_close_matches(q, [_norm(n) for n in names], n=1, cutoff=cutoff)
    if m:
        return next(n for n in names if _norm(n) == m[0])
    return None


def _skeleton(text: str) -> str:
    """Esqueleto do som: o reconhecimento troca vogais e letras parecidas ("fobigan" ~ "fubgun")."""
    s = re.sub(r"^(the|o|a|os|as)\s+", "", _norm(text))
    s = re.sub(r"[^a-z0-9]", "", s)
    s = s.replace("ph", "f").replace("ch", "x").replace("qu", "k").replace("gu", "g")
    s = s.translate(str.maketrans("vpwkqcdzy", "fbugggtsi"))
    s = s[:1] + re.sub(r"[aeiou]", "", s[1:])
    return re.sub(r"(.)\1+", r"\1", s)


def sounds_like(a: str, b: str) -> float:
    """0..1: quanto dois nomes soam parecidos (texto e esqueleto do som)."""
    na = re.sub(r"[^a-z0-9]", "", re.sub(r"^(the|o|a)\s+", "", _norm(a)))
    nb = re.sub(r"[^a-z0-9]", "", _norm(b))
    if not na or not nb:
        return 0.0
    plain = difflib.SequenceMatcher(None, na, nb).ratio()
    sk = difflib.SequenceMatcher(None, _skeleton(a), _skeleton(b)).ratio()
    return max(plain, sk * 0.95)


CHANNEL_SITES = {  # host -> (regex do canal no endereco, como montar o endereco)
    "twitch.tv": (r"twitch\.tv/([A-Za-z0-9_]{3,25})(?:[/?#]|$)", "https://www.twitch.tv/{}"),
    "kick.com": (r"kick\.com/([A-Za-z0-9_-]{3,25})(?:[/?#]|$)", "https://kick.com/{}"),
    "youtube.com": (r"youtube\.com/@([A-Za-z0-9_.-]{3,30})", "https://www.youtube.com/@{}/live"),
}
NOT_CHANNELS = {"directory", "videos", "settings", "search", "downloads", "p", "jobs", "turbo", "prime", "subs",
                "login", "signup", "messages", "friends", "wallet", "inventory", "drops", "moderator", "popout",
                "following", "browse", "categories", "category", "about", "privacy", "terms", "watch", "results",
                "shorts", "feed", "channel", "embed", "live", "store"}


def toast(title: str, text: str) -> None:
    """Notificacao nativa do Windows (sem dependencias)."""
    def esc(s: str) -> str:
        return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("'", "&apos;")

    xml = f"<toast><visual><binding template='ToastGeneric'><text>{esc(title)}</text><text>{esc(text)}</text></binding></visual><audio silent='true'/></toast>"
    ps = ("[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null;"
          "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null;"
          f"$x = New-Object Windows.Data.Xml.Dom.XmlDocument; $x.LoadXml('{xml}');"
          "$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe';"
          "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($x))")
    try:
        subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], creationflags=0x08000000)
    except Exception:
        log.exception("toast")




__all__ = ["AGENT_NAME", "APP_ALIASES", "BROWSERS", "BROWSER_NAME", "CATEGORY", "CATEGORY_LABEL", "CHANNEL_SITES", "DEFAULT_PERM", "FILE_REQ_RE", "HOME", "NOT_CHANNELS", "PROTECTED", "Path", "SITES", "TOOLS", "VK", "_best", "_norm", "_skeleton", "_task", "contextmanager", "difflib", "dt", "json", "log", "logging", "os", "re", "shutil", "sounds_like", "sqlite3", "subprocess", "threading", "time", "toast", "unicodedata", "urllib", "webbrowser"]
