"""Acoes reais do Donnie. O modelo local escolhe a ferramenta (tool calling do Ollama) e
este modulo executa, com niveis de permissao e registro de tudo no Feed.

Ferramentas:
  criar_lembrete     lembrete/timer ("as 15h", "daqui a 10 minutos")
  listar_lembretes   o que esta agendado
  cancelar_lembrete  cancela pelo texto
  anotar             nota ou tarefa (Markdown; pode ser a pasta do seu Obsidian)
  abrir              app (atalhos do Menu Iniciar), site ou pasta de projeto
  pesquisar          busca no navegador
  delegar            pede uma tarefa ao Claude Code ou ao Codex (so leitura por padrao)

Permissoes por categoria (ajustes.json, actions_perm): auto | perguntar | bloquear.
"""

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
            "horario": {"type": "string", "description": "HH:MM em 24h"},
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
        "name": "energia", "description": "Bloqueia a tela, suspende, reinicia ou desliga o PC.",
        "parameters": {"type": "object", "properties": {
            "acao": {"type": "string", "enum": ["bloquear", "suspender", "reiniciar", "desligar"]}},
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
            "anotar": "nota", "lista": "nota", "abrir": "abrir", "pesquisar": "pesquisar", "delegar": "delegar",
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


class Actions:
    def __init__(self, assistant, db_path: Path, base_dir: Path) -> None:
        self.a = assistant
        self.db_path = db_path
        self.base = base_dir
        self._apps: dict[str, str] | None = None
        self._lock = threading.Lock()
        with self._db() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS jarvis_reminders (
                id INTEGER PRIMARY KEY, due REAL NOT NULL, text TEXT NOT NULL, created REAL,
                fired INTEGER DEFAULT 0, cancelled INTEGER DEFAULT 0)""")
            c.execute("""CREATE TABLE IF NOT EXISTS jarvis_routines (
                id INTEGER PRIMARY KEY, pedido TEXT NOT NULL, hh INTEGER NOT NULL, mm INTEGER NOT NULL,
                dias TEXT NOT NULL, created REAL, last_run REAL DEFAULT 0, cancelled INTEGER DEFAULT 0)""")
            for table in ("jarvis_reminders", "jarvis_routines"):  # 'alarme' toca ate mandar parar
                if "kind" not in {r[1] for r in c.execute(f"PRAGMA table_info({table})")}:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN kind TEXT DEFAULT 'lembrete'")

    @contextmanager
    def _db(self):
        c = sqlite3.connect(self.db_path, timeout=10)
        c.row_factory = sqlite3.Row
        try:
            yield c
            c.commit()
        finally:
            c.close()

    @property
    def settings(self) -> dict:
        return self.a.settings

    def perm(self, name: str) -> str:
        cat = CATEGORY.get(name, name)
        return (self.settings.get("actions_perm") or {}).get(cat, DEFAULT_PERM.get(cat, "perguntar"))

    # ------------------------------------------------ entrada principal
    def handle(self, name: str, args: dict, source: str = "voz") -> dict:
        """Devolve {"say": texto, "confirm": id_pendente|None}."""
        mcp = self.mcp_target(name)
        if name not in CATEGORY and not mcp:
            return {"say": f"A ferramenta {name} não existe. Use só as ferramentas da lista."}
        sending = name == "whatsapp" and bool(str((args or {}).get("mensagem") or "").strip())
        tier = self.perm("mcp" if mcp else "mensagem" if sending else name)  # enviar sempre pede o seu "sim"
        if tier == "bloquear":
            return {"say": f"A ação {CATEGORY_LABEL[CATEGORY.get(name, 'mcp')].lower()} está desligada nos ajustes."}
        if mcp and mcp[0] in self.a.mcp.approved:
            tier = "auto"  # voce ja liberou este servidor nesta sessao
        if name == "energia" and (args or {}).get("acao") == "bloquear" and tier == "perguntar":
            tier = "auto"  # bloquear a tela nao perde nada
        if tier == "perguntar" and name not in ("listar_lembretes",):
            desc = self.describe(name, args)
            eid = self.a.events.add("acao", f"Posso {desc}?", "Responda “sim” ou aprove aqui.", pending=True,
                                    source="aprovacao", meta={"action": name, "args": args})
            return {"say": f"Posso {desc}?", "confirm": eid}
        return {"say": self.execute(name, args, source)}

    def mcp_target(self, name: str) -> tuple[str, str] | None:
        hub = getattr(self.a, "mcp", None)
        return hub.resolve(name) if hub and name.startswith("mcp_") else None

    def describe(self, name: str, args: dict) -> str:
        mcp = self.mcp_target(name)
        if mcp:
            return f"usar o {mcp[0]} ({mcp[1].replace('_', ' ')})"
        if name == "whatsapp":
            if args.get("mensagem"):
                return f"mandar “{args['mensagem']}” para {args.get('destino', '')} no WhatsApp"
            return f"abrir a conversa {args.get('destino', '')} no WhatsApp"
        if name == "fechar_app":
            return f"fechar o {args.get('nome', 'programa')}"
        if name == "energia":
            return {"bloquear": "bloquear a tela", "suspender": "suspender o PC", "reiniciar": "reiniciar o PC",
                    "desligar": "desligar o PC"}.get(args.get("acao"), "mexer na energia do PC")
        if name == "executar_comando":
            return f"rodar o comando “{args.get('comando', '')[:120]}”"
        if name == "abrir" and (args.get("url") or args.get("navegador")):
            nav = f" no {args['navegador']}" if args.get("navegador") else ""
            return f"abrir {args.get('url') or args.get('alvo', '')}{nav}"
        if name == "delegar":
            proj = f" no projeto {args['projeto']}" if args.get("projeto") else ""
            return f"pedir para o {AGENT_NAME.get(args.get('agente'), 'agente')} {_task(args.get('tarefa', 'fazer a tarefa'))}{proj}"
        if name == "abrir":
            return f"abrir {args.get('alvo', '')}"
        if name == "arquivos":
            return f"{'abrir' if args.get('abrir') else 'procurar'} o arquivo {args.get('busca') or args.get('tipo') or ''}".strip()
        if name == "pesquisar":
            return f"pesquisar {args.get('consulta', '')}"
        if name == "anotar":
            return f"anotar \u201c{args.get('texto', '')}\u201d"
        if name == "lista":
            import listas

            dito = listas.falado(args.get("nome") or "compras")
            return {"adicionar": f"colocar \u201c{args.get('itens', '')}\u201d na {dito}",
                    "tirar": f"tirar \u201c{args.get('itens', '')}\u201d da {dito}",
                    "limpar": f"limpar a {dito}"}.get(args.get("acao"), f"ler a {dito}")
        if name == "criar_lembrete":
            return f"criar o lembrete \u201c{args.get('texto', '')}\u201d"
        if name == "criar_alarme":
            return f"criar um alarme {args.get('horario') or ''}".strip()
        if name == "cancelar_lembrete":
            return f"cancelar o lembrete \u201c{args.get('texto', '')}\u201d"
        if name == "criar_rotina":
            return f"criar a rotina \u201c{args.get('pedido', '')}\u201d"
        return name

    def approve(self, eid: int, ok: bool) -> str:
        ev = self.a.events.get(int(eid))
        self.a.events.resolve(int(eid))
        meta = ev.get("meta") or {}
        if not ok or not meta.get("action"):
            self.a.events.add("acao", "Ação cancelada", ev.get("title", "")[6:].rstrip("?"))
            return "Tudo bem, não vou fazer."
        mcp = self.mcp_target(meta["action"])
        if mcp:
            self.a.mcp.approved.add(mcp[0])  # um "sim" libera o servidor ate o Donnie fechar
        return self.execute(meta["action"], meta.get("args") or {}, "aprovado")

    def execute(self, name: str, args: dict, source: str = "voz") -> str:
        mcp = self.mcp_target(name)
        if mcp:
            try:
                out = self.a.mcp.server(mcp[0]).call(mcp[1], args or {})
            except Exception as e:
                log.exception("mcp %s", name)
                self.a.events.add("erro", f"O {mcp[0]} falhou em {mcp[1]}", str(e)[:300])
                return f"ERRO: o {mcp[0]} falhou: {e}"
            self.a.events.add("acao", f"{mcp[0]}: {mcp[1].replace('_', ' ')}", out[:300],
                              meta={"mcp": mcp[0], "args": args})
            return out
        try:
            import inspect

            fn = getattr(self, "_do_" + name)
            accepted = inspect.signature(fn).parameters
            given = {k: v for k, v in (args or {}).items() if v not in (None, "")}
            dropped = {k: v for k, v in given.items() if k not in accepted}
            missing = [p.name for p in accepted.values()
                       if p.default is inspect.Parameter.empty and p.name not in given and p.name != "self"]
            if dropped:
                # o modelo quis passar algo que a ferramenta nao recebe: sinal de ferramenta incompleta
                self._report("parametro_inexistente", name,
                             f"O modelo chamou {name} com {dropped}, mas {name} nao tem parametro para isso "
                             f"(aceita: {', '.join(accepted) or 'nada'}). A informacao foi perdida.")
            if missing:
                return (f"FALTA {', '.join(missing)}: pergunte ao usuario em uma frase e, quando ele responder,"
                        f" chame {name} de novo passando {missing[0]}=<a resposta dele>.")
            say = fn(**{k: v for k, v in given.items() if k in accepted})
        except Exception as e:
            log.exception("acao %s", name)
            self.a.events.add("erro", f"Não consegui {self.describe(name, args)}", str(e))
            self._report("excecao", name, f"{name}({args}) levantou {type(e).__name__}: {e}")
            return (f"ERRO ao executar {name}: {type(e).__name__}: {str(e)[:200]}. Explique ao usuario em uma frase"
                    " o que deu errado; nao repita a mesma chamada.")
        return say

    def _report(self, kind: str, tool: str, evidence: str) -> None:
        mind = getattr(self.a, "mind", None)
        if mind is not None:
            try:
                mind.report_problem(kind, tool, evidence)
            except Exception:
                log.exception("autodiagnostico")

    # ------------------------------------------------ lembretes
    def _do_criar_lembrete(self, texto: str, em_minutos: float | None = None, horario: str | None = None,
                           data: str | None = None) -> str:
        now = dt.datetime.now()
        if em_minutos:
            due = now + dt.timedelta(minutes=float(em_minutos))
        elif horario and re.match(r"^\d{1,2}\s*([:h]\s*(\d{2})?)?\s*(h|hs|horas)?$", horario.strip().lower()):
            hm = re.match(r"^(\d{1,2})\s*(?:[:h]\s*(\d{2})?)?", horario.strip().lower())
            hh, mm = hm.group(1), hm.group(2) or "0"
            day = dt.date.fromisoformat(data) if data and re.match(r"^\d{4}-\d{2}-\d{2}$", data) else now.date()
            due = dt.datetime.combine(day, dt.time(int(hh) % 24, int(mm) % 60))
            if due <= now and not data:
                due += dt.timedelta(days=1)  # "as 9h" ja passou hoje: amanha
        else:
            return ("FALTA horario: pergunte ao usuario quando avisar e chame criar_lembrete de novo com o mesmo"
                    " texto e horario=HH:MM (ou em_minutos).")
        with self._db() as c:
            c.execute("INSERT INTO jarvis_reminders(due, text, created) VALUES (?,?,?)", (due.timestamp(), texto, time.time()))
        when = self._when(due)
        self.a.events.add("acao", f"Lembrete criado: {texto}", f"Vou avisar {when}.")
        return f"Pronto. Vou te lembrar {when}."

    def _do_criar_alarme(self, horario: str | None = None, em_minutos: float | None = None, data: str | None = None,
                         dias: str | None = None, texto: str | None = None) -> str:
        """Alarme que toca ate mandar parar. Com `dias` vira rotina (kind=alarme); senao, um alarme so."""
        import rotinas

        now = dt.datetime.now()
        motivo = (texto or "").strip()
        if re.fullmatch(r"(o |um )?(alarme|despertador|acordar|me acord\w*|hora de acordar)?", _norm(motivo)):
            motivo = ""
        codigo = rotinas.dias(dias or "")
        if codigo == "uma_vez":
            codigo = None
        hm = rotinas.hora(horario or "")
        if em_minutos and not codigo:
            due = now + dt.timedelta(minutes=float(em_minutos))
        elif hm:
            hh, mm = (int(x) for x in hm.split(":"))
            if codigo:
                label = f"Alarme {hm}" + (f" ({motivo})" if motivo else "")
                with self._db() as c:
                    same = c.execute("SELECT id FROM jarvis_routines WHERE cancelled=0 AND kind='alarme' AND hh=? AND mm=?"
                                     " AND dias=?", (hh, mm, codigo)).fetchone()
                    if not same:
                        c.execute("INSERT INTO jarvis_routines(pedido, hh, mm, dias, created, kind) VALUES (?,?,?,?,?,?)",
                                  (label, hh, mm, codigo, time.time(), "alarme"))
                quando = f"{rotinas.dias_falado(codigo)} às {hm}"
                first = rotinas.proxima(hh, mm, codigo, now)
                self.a.events.add("acao", f"Alarme criado: {quando}", motivo.capitalize())
                prox = f" O primeiro toca {self._when(first)}." if first else ""
                return (f"Pronto. Alarme {quando}; toca até você dizer 'para' ou 'soneca'.{prox} Diga isso ao usuario.")
            day = dt.date.fromisoformat(data) if data and re.match(r"^\d{4}-\d{2}-\d{2}$", data) else now.date()
            due = dt.datetime.combine(day, dt.time(hh % 24, mm % 60))
            if due <= now:
                due += dt.timedelta(days=1)  # "me acorda as 7" dito a noite: amanha
        else:
            return ("FALTA horario: pergunte ao usuario a que horas tocar o alarme e chame criar_alarme de novo com"
                    " horario=HH:MM (ou em_minutos).")
        label = f"Alarme {due.strftime('%H:%M')}" + (f" ({motivo})" if motivo else "")
        with self._db() as c:
            c.execute("INSERT INTO jarvis_reminders(due, text, created, kind) VALUES (?,?,?,?)",
                      (due.timestamp(), label, time.time(), "alarme"))
        when = self._when(due)
        self.a.events.add("acao", f"Alarme criado: {when}", motivo.capitalize())
        return f"Pronto. O alarme toca {when}, até você dizer 'para' ou 'soneca'. Diga isso ao usuario."

    def snooze(self, label: str, minutes: int) -> dt.datetime:
        due = dt.datetime.now() + dt.timedelta(minutes=minutes)
        with self._db() as c:
            c.execute("INSERT INTO jarvis_reminders(due, text, created, kind) VALUES (?,?,?,?)",
                      (due.timestamp(), label, time.time(), "alarme"))
        return due

    def _ring(self, label: str, late_s: float = 0) -> None:
        """Hora do alarme: fala, toca ate mandar parar (mesmo nos modos silenciosos) e avisa no Feed."""
        if late_s > 15 * 60:  # o PC estava desligado/suspenso: tocar agora nao acorda ninguem a tempo
            self.a.events.add("acao", f"{label} não tocou", "O PC estava desligado ou suspenso na hora.",
                              pending=True, source="lembrete")
            toast("Alarme do Donnie", f"{label} não tocou: o PC estava desligado na hora.")
            return
        toast("Alarme do Donnie", f"{label}. Diga 'para' ou 'soneca'.")
        self.a.start_alarm(label)

    @staticmethod
    def _when(due: dt.datetime) -> str:
        now = dt.datetime.now()
        mins = (due - now).total_seconds() / 60
        if mins < 60:
            return f"daqui a {max(1, round(mins))} minuto{'s' if round(mins) != 1 else ''}"
        if due.date() == now.date():
            return f"às {due.strftime('%H:%M')}"
        if due.date() == now.date() + dt.timedelta(days=1):
            return f"amanhã às {due.strftime('%H:%M')}"
        return f"em {due.strftime('%d/%m às %H:%M')}"

    def reminders(self) -> list[dict]:
        with self._db() as c:
            return [dict(r) for r in c.execute("SELECT * FROM jarvis_reminders WHERE fired=0 AND cancelled=0 ORDER BY due")]

    def cancel(self, rid: int) -> None:
        with self._db() as c:
            c.execute("UPDATE jarvis_reminders SET cancelled=1 WHERE id=?", (int(rid),))

    def _do_listar_lembretes(self) -> str:
        items = self.reminders()
        routines = self.routines()
        if not items and not routines:
            return "Você não tem lembretes nem rotinas agendados."
        out = []
        if items:
            parts = [f"{r['text']} {self._when(dt.datetime.fromtimestamp(r['due']))}" for r in items[:4]]
            extra = f" e mais {len(items) - 4}" if len(items) > 4 else ""
            out.append(f"Você tem {len(items)} lembrete{'s' if len(items) > 1 else ''}: " + "; ".join(parts) + extra + ".")
        if routines:
            import rotinas

            parts = [f"{rotinas.falado(r['pedido'])} {rotinas.dias_falado(r['dias'])} às {r['hh']:02d}:{r['mm']:02d}" for r in routines[:4]]
            extra = f" e mais {len(routines) - 4}" if len(routines) > 4 else ""
            out.append(f"Rotina{'s' if len(routines) > 1 else ''}: " + "; ".join(parts) + extra + ".")
        return " ".join(out)

    def _do_cancelar_lembrete(self, texto: str) -> str:
        items = self.reminders()
        routines = self.routines()
        names = [r["text"] for r in items] + [r["pedido"] for r in routines]
        best = _best(re.sub(r"^(a |o )?(rotina|lembrete)\s+(de |do |da |que )?", "", _norm(texto)) or texto, names,
                     cutoff=0.4) or _best(texto, names, cutoff=0.4)
        if not best:
            return "Não achei esse lembrete nem rotina."
        rot = next((r for r in routines if r["pedido"] == best), None)
        if rot and not any(r["text"] == best for r in items):
            with self._db() as c:
                c.execute("UPDATE jarvis_routines SET cancelled=1 WHERE id=?", (rot["id"],))
            self.a.events.add("acao", f"Rotina cancelada: {best}")
            return f"Cancelei a rotina {__import__('rotinas').falado(best)}."
        rid = next(r["id"] for r in items if r["text"] == best)
        self.cancel(rid)
        self.a.events.add("acao", f"Lembrete cancelado: {best}")
        return f"Cancelei o lembrete {best}."

    # ------------------------------------------------ rotinas (pedido que roda sozinho no horario)
    def routines(self) -> list[dict]:
        with self._db() as c:
            return [dict(r) for r in c.execute("SELECT * FROM jarvis_routines WHERE cancelled=0 ORDER BY hh, mm")]

    def _do_criar_rotina(self, pedido: str, horario: str | None = None, dias: str | None = None) -> str:
        import rotinas

        hm = rotinas.hora(horario or "") or rotinas.hora(pedido)
        codigo = rotinas.dias(dias or "") or rotinas.dias(rotinas.RECUR_RE.search(rotinas.fold(pedido)).group(0)
                                                          if rotinas.RECUR_RE.search(rotinas.fold(pedido)) else "")
        what = rotinas.limpar(pedido) or pedido.strip()
        if not hm:
            return ("FALTA horario: pergunte ao usuario a que horas fazer isso e chame criar_rotina de novo com o mesmo"
                    " pedido e horario=HH:MM.")
        if not codigo:
            return ("FALTA dias: pergunte se e todo dia, de segunda a sexta ou em que dia da semana, e chame criar_rotina"
                    " de novo com o mesmo pedido e dias=<todo_dia, dias_uteis, fim_de_semana ou o dia>.")
        hh, mm = (int(x) for x in hm.split(":"))
        with self._db() as c:
            same = c.execute("SELECT id FROM jarvis_routines WHERE cancelled=0 AND pedido=? AND hh=? AND mm=? AND dias=?",
                             (what, hh, mm, codigo)).fetchone()
            if not same:
                c.execute("INSERT INTO jarvis_routines(pedido, hh, mm, dias, created) VALUES (?,?,?,?,?)",
                          (what, hh, mm, codigo, time.time()))
        first = rotinas.proxima(hh, mm, codigo, dt.datetime.now())
        quando = f"{rotinas.dias_falado(codigo)} às {hm}"
        self.a.events.add("acao", f"Rotina criada: {what}", f"{quando[:1].upper() + quando[1:]}.")
        note = rotinas.lembrete(what)
        fazer = f"te lembrar de {note}" if note else f"fazer isto: {what}"
        prox = f" A primeira vez é {self._when(first)}." if first else ""
        return f"Rotina criada. {quando[:1].upper() + quando[1:]} eu vou {fazer}.{prox} Diga isso ao usuario."

    def _run_routines(self, now: float) -> None:
        import rotinas

        agora = dt.datetime.fromtimestamp(now)
        for r in self.routines():
            sched = dt.datetime.combine(agora.date(), dt.time(r["hh"], r["mm"])).timestamp()
            if (agora.weekday() not in rotinas.dias_set(r["dias"]) or now < sched or (r["last_run"] or 0) >= sched
                    or (r["created"] or 0) >= sched):
                continue
            with self._db() as c:
                c.execute("UPDATE jarvis_routines SET last_run=?, cancelled=? WHERE id=?",
                          (now, 1 if r["dias"] == "uma_vez" else 0, r["id"]))
            if r.get("kind") == "alarme":
                self._ring(r["pedido"], now - sched)
                continue
            if now - sched > 2 * 3600:
                continue  # o PC estava desligado na hora: nao roda atrasado demais
            threading.Thread(target=self._fire_routine, args=(r,), name="rotina", daemon=True).start()

    def _fire_routine(self, r: dict) -> None:
        """Na hora: 'me lembra de X' so avisa; qualquer outro pedido roda pelo cerebro, com as ferramentas."""
        import rotinas

        quiet = self.a.mode in ("reuniao", "aula", "jogo", "foco") or self.a.settings.get("muted")
        note = rotinas.lembrete(r["pedido"])
        if note:
            self.a.events.add("acao", f"Lembrete: {note}", "Rotina.", pending=True, source="lembrete")
            toast("Lembrete do Donnie", note)
            self.a.sound("lembrete")
            if not quiet:
                self.a.say_async(f"Lembrete: {note}.")
            return
        try:
            self.a.sound("lembrete")
            answer = self.a.ask_text(r["pedido"], speak=not quiet)
            if quiet:
                toast("Rotina do Donnie", answer[:240])
        except Exception:
            log.exception("rotina %s", r.get("pedido"))

    def run_reminders(self) -> None:
        """Thread: dispara os lembretes na hora (voz, som, notificacao do Windows e Feed)."""
        while not self.a.should_stop():
            try:
                now = time.time()
                with self._db() as c:
                    due = [dict(r) for r in c.execute(
                        "SELECT * FROM jarvis_reminders WHERE fired=0 AND cancelled=0 AND due <= ?", (now,))]
                    for r in due:
                        c.execute("UPDATE jarvis_reminders SET fired=1 WHERE id=?", (r["id"],))
                for r in due:
                    if r.get("kind") == "alarme":
                        self._ring(r["text"], now - r["due"])
                        continue
                    late = now - r["due"] > 120
                    self.a.events.add("acao", f"Lembrete: {r['text']}", "Atrasado: o PC estava desligado na hora." if late else "",
                                      pending=True, source="lembrete")
                    toast("Lembrete do Donnie", r["text"])
                    self.a.sound("lembrete")
                    quiet = self.a.mode in ("reuniao", "aula", "jogo", "foco") or self.a.settings.get("muted")
                    if not quiet:
                        self.a.say_async(f"Lembrete: {r['text']}.")
                self._run_routines(now)
            except Exception:
                log.exception("lembretes")
            self.a._stop.wait(5)

    # ------------------------------------------------ notas e tarefas
    def notes_dir(self) -> Path:
        d = Path(self.settings.get("notes_dir") or (self.base / "notas"))
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _do_anotar(self, texto: str, tipo: str = "nota") -> str:
        d = self.notes_dir()
        stamp = time.strftime("%d/%m %H:%M")
        if tipo == "tarefa":
            f = d / "Tarefas.md"
            line = f"- [ ] {texto} ({stamp})\n"
            if not f.exists():
                line = "# Tarefas\n\n" + line
            self.a.events.add("tarefa", texto, "Anotada por voz.", pending=True, source="nota", meta={"path": str(f)})
        else:
            f = d / "Caixa de entrada.md"
            line = f"- {texto} ({stamp})\n"
            if not f.exists():
                line = "# Caixa de entrada\n\n" + line
            self.a.events.add("acao", f"Nota: {texto}", f"Salva em {f.name}.", meta={"path": str(f)})
        with open(f, "a", encoding="utf-8") as fh:
            fh.write(line)
        return "Anotado." if tipo == "nota" else "Tarefa criada."

    def _do_lista(self, acao: str = "ver", itens: str = "", nome: str = "compras") -> str:
        """Lista de compras/tarefas/outra em Markdown na pasta de notas (listas.py)."""
        import listas

        out, mudou = listas.executar(self.notes_dir(), acao, itens, nome or "compras")
        f = listas.arquivo(self.notes_dir(), nome or "compras")
        if mudou:
            dito = listas.falado(nome or "compras")
            acao_n = listas.fold(acao or "")
            if acao_n.startswith("adic") and f.name == "Tarefas.md":
                for t in mudou:  # tarefa nova aparece no Feed como a do anotar
                    self.a.events.add("tarefa", t, "Anotada por voz.", pending=True, source="nota", meta={"path": str(f)})
            else:
                sinal = "+" if acao_n.startswith("adic") else "-"
                self.a.events.add("acao", f"{dito[:1].upper() + dito[1:]}: {sinal} {', '.join(mudou)[:200]}",
                                  f"Em {f.name}.", meta={"path": str(f)})
        return out

    # ------------------------------------------------ abrir e pesquisar
    def _index_apps(self) -> dict[str, str]:
        if self._apps is None:
            apps: dict[str, str] = {}
            roots = [Path(os.path.expandvars(r"%ProgramData%\Microsoft\Windows\Start Menu\Programs")),
                     Path(os.path.expandvars(r"%APPDATA%\Microsoft\Windows\Start Menu\Programs")),
                     HOME / "Desktop", HOME / "OneDrive" / "Desktop", Path(os.path.expandvars(r"%PUBLIC%\Desktop"))]
            for r in roots:
                if r.exists():
                    for p in list(r.rglob("*.lnk")) + list(r.rglob("*.url")):
                        name = p.stem
                        if re.search(r"(uninstall|desinstalar|readme|help|ajuda|documentation)", name, re.I):
                            continue
                        apps.setdefault(name, str(p))
            self._apps = apps
        return self._apps

    def _known_projects(self) -> dict[str, str]:
        """Pastas onde os agentes ja trabalharam (Claude Code, Codex, Gemini): projetos reais, sem configurar nada."""
        if getattr(self, "_known_t", 0) > time.time() - 600:
            return self._known
        cwds: set[str] = set()
        files = sorted((HOME / ".claude" / "projects").glob("*/*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:300]
        for f in files:
            try:
                with open(f, encoding="utf-8", errors="ignore") as fh:
                    for _, line in zip(range(30), fh):
                        m = re.search(r'"cwd":"((?:[^"\\]|\\.)*)"', line)
                        if m:
                            cwds.add(json.loads(f'"{m.group(1)}"'))
                            break
            except Exception:
                pass
        for f in (HOME / ".gemini" / "tmp").glob("*/.project_root"):
            try:
                cwds.add(f.read_text(encoding="utf-8").strip())
            except Exception:
                pass
        for f in list((HOME / ".codex" / "sessions").rglob("*.jsonl"))[:200]:
            try:
                with open(f, encoding="utf-8", errors="ignore") as fh:
                    m = re.search(r'"cwd":"((?:[^"\\]|\\.)*)"', fh.readline())
                    if m:
                        cwds.add(json.loads(f'"{m.group(1)}"'))
            except Exception:
                pass
        found = {}
        for c in cwds:
            p = Path(c)
            if (not p.is_dir() or p == HOME or "scratch-workspaces" in c or re.match(r"agent-[0-9a-f]{8}-", p.name)
                    or p.name.lower() in ("system32", "desktop", "documents", "documentos")):
                continue
            found.setdefault(p.name, str(p))
        self._known, self._known_t = found, time.time()
        return found

    def projects(self) -> dict[str, str]:
        roots = self.settings.get("project_roots") or [r"E:\Trabalho"]
        found: dict[str, str] = dict(self._known_projects())
        for root in roots:
            r = Path(root)
            if not r.exists():
                continue
            for p in r.iterdir():
                if p.is_dir() and not p.name.startswith("."):
                    found.setdefault(p.name, str(p))
                    for sub in p.iterdir() if p.is_dir() else []:  # um nivel abaixo (ex.: Port/design-system)
                        if sub.is_dir() and not sub.name.startswith((".", "_", "node_modules")):
                            found.setdefault(sub.name, str(sub))
        return found

    def _open_project(self, path: str) -> None:
        how = self.settings.get("project_open", "explorer")
        exe = shutil.which("code") if how == "vscode" else shutil.which("cursor") if how == "cursor" else None
        if exe:
            subprocess.Popen([exe, path], creationflags=0x08000000)
        else:
            os.startfile(path)

    # ------------------------------------------------ navegadores
    def _browser_key(self, text: str) -> str | None:
        low = _norm(text)
        for key in BROWSERS:  # "opera gx" antes de "opera"
            if key in low or (key == "chrome" and "google chrome" in low):
                return key
        return None

    def _browser_exe(self, key: str) -> str | None:
        bases = [os.environ.get(v, "") for v in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")]
        bases += [d + ":\\Program Files" for d in "DE"] + [d + ":\\Programas" for d in "DE"]
        for rel in BROWSERS[key]:
            for b in bases:
                p = Path(b) / rel
                if b and p.exists():
                    return str(p)
        exe = shutil.which(Path(BROWSERS[key][0]).name)
        if exe:
            return exe
        lnk = _best(BROWSER_NAME[key], list(self._index_apps()), cutoff=0.8)  # instalado em outro lugar: segue o atalho
        path = self._index_apps().get(lnk or "", "")
        if path.lower().endswith(".lnk"):
            try:
                r = subprocess.run(["powershell", "-NoProfile", "-Command",
                                    f"(New-Object -ComObject WScript.Shell).CreateShortcut('{path}').TargetPath"],
                                   capture_output=True, text=True, timeout=10, creationflags=0x08000000)
                target = r.stdout.strip()
                if target.lower().endswith(".exe") and Path(target).exists():
                    return target
            except Exception:
                pass
        return None

    @staticmethod
    def _fix_url(url: str) -> str:
        url = url.strip().strip("\"'")
        if not re.match(r"^[a-z]+://", url, re.I):
            url = "https://" + url.lstrip("/")
        return url

    def _open_url(self, url: str, browser: str | None) -> str:
        if browser:
            exe = self._browser_exe(browser)
            if exe:
                subprocess.Popen([exe, url], creationflags=0x08000000)
                self.a.events.add("acao", f"Abri no {BROWSER_NAME[browser]}", url)
                return f"Abrindo no {BROWSER_NAME[browser]}."
            webbrowser.open(url)
            self.a.events.add("acao", f"Não achei o {BROWSER_NAME[browser]}; abri no navegador padrão", url)
            return f"Não achei o {BROWSER_NAME[browser]} instalado, então abri no navegador padrão."
        webbrowser.open(url)
        self.a.events.add("acao", "Abri um site", url)
        return "Abrindo."

    # ------------------------------------------------ navegador do Donnie (WhatsApp)
    def jarvis_browser(self):
        import navegador

        if getattr(self, "_jb", None) is None:
            exe = self._browser_exe("brave") or self._browser_exe("edge")
            if not exe:
                raise RuntimeError("não achei o Brave nem o Edge")
            self._jb = navegador.Browser(exe, self.base / "navegador")
        return self._jb

    def _do_whatsapp(self, destino: str = "", mensagem: str = "") -> str:
        import navegador

        out = navegador.whatsapp(self.jarvis_browser(), destino.strip(), (mensagem or "").strip())
        kind = "erro" if out.startswith(("ERRO", "PRECISA")) else "acao"
        self.a.events.add(kind, out.split(":", 1)[-1].strip()[:120] if kind == "acao" else "WhatsApp: " + out[:120],
                          meta={"destino": destino})
        if out.startswith("PRECISA"):
            toast("Donnie: conecte o WhatsApp", "Leia o QR code no navegador do Donnie (só uma vez).")
        return out

    def _do_abrir(self, alvo: str = "", tipo: str = "", url: str = "", navegador: str = "") -> str:
        alvo = (alvo or "").strip()
        if "whatsapp" in _norm(alvo + " " + url) and self.settings.get("jarvis_browser", True):
            return self._do_whatsapp()  # usa o navegador do Donnie e a aba que ja estiver aberta
        browser = self._browser_key(navegador) if navegador else None
        if not browser and (url or re.search(r"(?i)\b(live|canal|stream)\b", alvo)):
            browser = self._browser_key(alvo)
        if not url and tipo != "site" and FILE_REQ_RE.search(_norm(alvo)):
            return self._do_arquivos(busca=alvo, abrir=True)  # "abre o pdf que baixei hoje" e arquivo, nao app
        if not url:  # "live do fubgun" sem endereco: Twitch (ou YouTube, se ele disser)
            m = re.search(r"(?i)\b(?:live|canal|stream|twitch)\s+(?:d[oae]s?\s+)?@?([\w.-]+)", alvo)
            if m and _norm(m.group(1)) not in ("youtube", "twitch", "kick"):
                who = m.group(1)
                url = (f"https://www.youtube.com/@{who}/live" if "youtube" in _norm(alvo)
                       else f"https://kick.com/{who}" if "kick" in _norm(alvo) else f"https://www.twitch.tv/{who}")
        if url:
            url, note = self.resolve_channel(self._fix_url(url))
            say = self._open_url(url, browser)
            return f"{say} {note}".strip()
        if browser and _norm(alvo) in (browser, _norm(BROWSER_NAME[browser]), "navegador " + browser, ""):
            exe = self._browser_exe(browser)
            if exe:
                subprocess.Popen([exe], creationflags=0x08000000)
                self.a.events.add("acao", f"Abri o {BROWSER_NAME[browser]}")
                return f"Abrindo o {BROWSER_NAME[browser]}."
        if tipo in ("projeto", "") or "projeto" in _norm(alvo):
            name = _best(re.sub(r"(?i)^projeto\s+", "", alvo), list(self.projects()), cutoff=0.75)
            if name:
                path = self.projects()[name]
                self._open_project(path)
                self.a.events.add("acao", f"Abri o projeto {name}", path, meta={"path": path})
                return f"Abrindo o projeto {name}."
            if tipo == "projeto":
                return f"Não achei um projeto chamado {alvo} nas suas pastas de trabalho."
        if tipo in ("app", ""):
            apps = self._index_apps()
            alias = APP_ALIASES.get(_norm(alvo), alvo)
            name = _best(alias, list(apps), cutoff=0.78)  # alto: "figma" nao pode virar "desigma"
            if name:
                os.startfile(apps[name])
                self.a.events.add("acao", f"Abri {name}")
                return f"Abrindo {name}."
        key = _norm(alvo).replace(" ", "")
        url = SITES.get(key) or (f"https://{alvo.strip().lower()}" if re.match(r"^[\w-]+(\.[\w-]+)+(/.*)?$", alvo.strip()) else None)
        if url:
            if browser:
                return self._open_url(url, browser)
            webbrowser.open(url)
            self.a.events.add("acao", f"Abri {alvo}", url)
            return f"Abrindo {alvo}."
        return self._do_pesquisar(alvo)

    # ------------------------------------------------ canais (Twitch, Kick, YouTube)
    def _history_channels(self, host: str) -> dict[str, int]:
        """Canais desse site que voce ja visitou (historico local do Brave/Chrome/Edge; nada sai do PC)."""
        if getattr(self, "_hist_t", {}).get(host, 0) > time.time() - 300:
            return self._hist[host]
        rx = re.compile(CHANNEL_SITES[host][0], re.I)
        found: dict[str, int] = {}
        local = Path(os.environ.get("LOCALAPPDATA", ""))
        roots = [local / "BraveSoftware/Brave-Browser/User Data", local / "Google/Chrome/User Data",
                 local / "Microsoft/Edge/User Data"]
        import tempfile

        for root in roots:
            for hist in list(root.glob("*/History"))[:6] if root.exists() else []:
                try:
                    tmp = Path(tempfile.gettempdir()) / f"jarvis_hist_{os.getpid()}.db"
                    shutil.copy2(hist, tmp)  # copia: o navegador aberto trava o original
                    c = sqlite3.connect(tmp)
                    for url, n in c.execute("SELECT url, visit_count FROM urls WHERE url LIKE ? "
                                            "ORDER BY last_visit_time DESC LIMIT 3000", (f"%{host}/%",)):
                        m = rx.search(url)
                        if m and m.group(1).lower() not in NOT_CHANNELS:
                            found[m.group(1)] = found.get(m.group(1), 0) + int(n or 1)
                    c.close()
                    tmp.unlink(missing_ok=True)
                except Exception as e:
                    log.info("historico %s: %s", hist, e)
        # paginas que o proprio Donnie abriu por palpite nao provam nada (ex.: "fobigan" ouvido errado)
        try:
            with self._db() as c:
                for (detail,) in c.execute("SELECT detail FROM jarvis_events WHERE detail LIKE ?", (f"%{host}/%",)):
                    m = rx.search(detail or "")
                    if m and m.group(1) in found:
                        found[m.group(1)] -= 1
            found = {k: v for k, v in found.items() if v > 0}
        except Exception:
            log.exception("filtrando o historico")
        self._hist ={**getattr(self, "_hist", {}), host: found}
        self._hist_t = {**getattr(self, "_hist_t", {}), host: time.time()}
        return found

    @staticmethod
    def _web_channels(host: str, name: str) -> list[str]:
        """Busca rapida na web pelo canal (so o nome ouvido vai na busca)."""
        q = urllib.parse.quote(f"{name} {host.split('.')[0]}")
        req = urllib.request.Request(f"https://html.duckduckgo.com/html/?q={q}",
                                     headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
        try:
            with urllib.request.urlopen(req, timeout=6) as r:
                html = urllib.parse.unquote(r.read().decode("utf-8", "ignore"))
        except Exception as e:
            log.info("busca de canal falhou: %s", e)
            return []
        out = []
        for m in re.finditer(CHANNEL_SITES[host][0], html, re.I):
            h = m.group(1)
            if h.lower() not in NOT_CHANNELS and h not in out:
                out.append(h)
        return out[:10]

    def resolve_channel(self, url: str) -> tuple[str, str]:
        """O nome veio do reconhecimento de voz e pode estar errado: confere antes de abrir.
        Ordem: nomes que voce ja usou -> seu historico -> busca na web -> pagina de busca do site."""
        host = next((h for h in CHANNEL_SITES if h in url.lower()), None)
        if not host:
            return url, ""
        m = re.search(CHANNEL_SITES[host][0], url, re.I)
        if not m or m.group(1).lower() in NOT_CHANNELS:
            return url, ""
        heard = m.group(1)
        build = CHANNEL_SITES[host][1]
        vocab = list(self.settings.get("vocab") or [])
        hist = self._history_channels(host)
        exact = next((h for h in [*vocab, *hist] if h.lower() == heard.lower()), None)
        if exact:
            return build.format(exact), ""

        def best(cands):
            scored = sorted(((sounds_like(heard, c), c) for c in cands), reverse=True)
            return scored[0] if scored else (0.0, "")

        score, name = best([*vocab, *hist])
        source = "pelo seu histórico"
        if score < 0.72:
            web = self._web_channels(host, heard.replace("_", " "))
            wscore, wname = best(web)
            if wscore > score:
                score, name, source = wscore, wname, "numa busca na web"
        log.info("canal: ouvi %r -> %r (%.2f, %s)", heard, name, score, source)
        if score >= 0.72:
            self.learn_word(name)
            return build.format(name), f"(Entendi “{heard}”, mas o canal certo é {name}; achei {source}.)"
        if host == "twitch.tv":
            return (f"https://www.twitch.tv/search?term={urllib.parse.quote(heard)}",
                    f"(Não tenho certeza do nome “{heard}”, então abri a busca da Twitch. Diga o nome soletrado se não for esse.)")
        return url, f"(Não confirmei se o canal “{heard}” existe.)"

    def learn_word(self, word: str) -> None:
        """Guarda nomes proprios que deram certo: o reconhecimento de voz passa a escrever certo."""
        vocab = [w for w in (self.settings.get("vocab") or []) if w.lower() != word.lower()]
        self.a.update_setting("vocab", [word, *vocab][:200])

    # ------------------------------------------------ fechar programas
    def _processes(self) -> list[dict]:
        ps = ("Get-Process | Select-Object Id, ProcessName, MainWindowTitle, "
              "@{n='Desc';e={$_.Description}}, @{n='Win';e={[int64]$_.MainWindowHandle}} | ConvertTo-Json -Compress")
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=30, creationflags=0x08000000)
        data = json.loads(r.stdout or "[]")
        return data if isinstance(data, list) else [data]

    @staticmethod
    def _alive(pid: int) -> bool:
        import ctypes

        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x00100000 | 0x1000, False, int(pid))  # SYNCHRONIZE | QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            return k32.WaitForSingleObject(h, 0) == 0x102  # WAIT_TIMEOUT: ainda rodando
        finally:
            k32.CloseHandle(h)

    def _match_processes(self, nome: str) -> list[dict]:
        q = re.sub(r"^(o |a |meu |minha )", "", _norm(nome)).replace(" ", "")
        mine = os.getpid()
        procs = [p for p in self._processes() if p.get("Id") not in (0, 4, mine)
                 and _norm(p.get("ProcessName") or "") not in PROTECTED]
        flat = lambda s: _norm(s or "").replace(" ", "")  # noqa: E731
        hit = [p for p in procs if q and (q in flat(p.get("ProcessName")) or q in flat(p.get("Desc")))]
        if not hit:
            names = list({p["ProcessName"] for p in procs if p.get("ProcessName")})
            close = difflib.get_close_matches(q, [flat(n) for n in names], n=1, cutoff=0.8)
            if close:
                hit = [p for p in procs if flat(p.get("ProcessName")) == close[0]]
        if not hit:  # pelo titulo da janela (ex.: "Planilha - Excel")
            hit = [p for p in procs if p.get("Win") and q and q in flat(p.get("MainWindowTitle"))]
        return hit

    def _do_fechar_app(self, nome: str, forcar: bool = False) -> str:
        hit = self._match_processes(nome)
        if not hit:
            return f"O {nome} não está aberto."
        label = (hit[0].get("Desc") or hit[0].get("ProcessName") or nome).strip()
        label = re.sub(r"(?i)(\.exe|\s+(client|application|app))$", "", label)
        pids = [int(p["Id"]) for p in hit]
        flag = ["/F", "/T"] if forcar else []
        args = ["taskkill", *flag]
        for pid in pids:
            args += ["/PID", str(pid)]
        subprocess.run(args, capture_output=True, timeout=20, creationflags=0x08000000)
        for _ in range(16):  # espera ate 4 s fechar com calma
            if not any(self._alive(p) for p in pids):
                break
            time.sleep(0.25)
        left = [p for p in pids if self._alive(p)]
        if left and not forcar:
            # ainda tem janela visivel: provavelmente "deseja salvar?" -> nao forca.
            # sem janela (foi para a bandeja, como o TeamSpeak): nao ha nada para salvar -> fecha a forca
            showing = {int(p["Id"]) for p in self._processes() if p.get("Win") and int(p["Id"]) in left}
            if not showing:
                kill = ["taskkill", "/F", "/T"]
                for pid in left:
                    kill += ["/PID", str(pid)]
                subprocess.run(kill, capture_output=True, timeout=20, creationflags=0x08000000)
                time.sleep(0.5)
                left = [p for p in pids if self._alive(p)]
            else:
                self.a.events.add("acao", f"Pedi para fechar o {label}", "Ele está pedindo confirmação na tela.")
                return f"Pedi para o {label} fechar, mas ele está pedindo uma confirmação na tela, talvez para salvar algo."
        if left:
            self.a.events.add("erro", f"Não consegui fechar o {label}", f"Processos ainda abertos: {left}")
            return f"Não consegui fechar o {label}; talvez precise de permissão de administrador."
        self.a.events.add("acao", f"Fechei o {label}", f"{len(pids)} processo(s).")
        return f"Fechei o {label}."

    # ------------------------------------------------ midia, janelas, copiado, tempo, energia
    @staticmethod
    def _key(vk: int, times: int = 1) -> None:
        import ctypes

        u = ctypes.windll.user32
        for _ in range(times):
            u.keybd_event(vk, 0, 0, 0)
            u.keybd_event(vk, 0, 2, 0)  # KEYEVENTF_KEYUP

    def _do_midia(self, acao: str, nivel: float | None = None) -> str:
        a = _norm(acao)
        if a not in VK and a != "volume":  # o modelo as vezes inventa o nome ("pausar_pausar", "pular")
            a = ("volume" if nivel is not None else
                 "proxima" if re.search(r"prox|pul|next|avan", a) else
                 "anterior" if re.search(r"anter|volt|prev", a) else
                 "aumentar_volume" if re.search(r"aument|sob|alto|up", a) else
                 "diminuir_volume" if re.search(r"diminu|abaix|baix|down", a) else
                 "mudo" if re.search(r"mud|mute|silen", a) else "tocar_pausar")
        acao = a
        if acao == "volume" and nivel is not None:
            n = int(max(0, min(100, float(nivel))))
            self._key(VK["diminuir_volume"], 50)  # zera (cada tecla = 2%) e sobe ate o nivel
            self._key(VK["aumentar_volume"], round(n / 2))
            return f"Volume em {n}%."
        if acao not in VK:
            return "Não sei fazer isso com a mídia."
        self._key(VK[acao], 5 if acao in ("aumentar_volume", "diminuir_volume") else 1)  # 5 toques = 10%
        return {"tocar_pausar": "Pronto.", "proxima": "Próxima.", "anterior": "Voltei uma.",
                "aumentar_volume": "Aumentei o volume.", "diminuir_volume": "Abaixei o volume.",
                "mudo": "Alternei o mudo."}[acao]

    def _do_janela(self, nome: str, acao: str = "focar") -> str:
        import ctypes
        from ctypes import wintypes

        hit = [p for p in self._match_processes(nome) if p.get("Win")]
        if not hit:
            return f"Não achei uma janela do {nome} aberta."
        hwnd = int(hit[0]["Win"])
        u = ctypes.windll.user32
        u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        if acao == "minimizar":
            u.ShowWindow(hwnd, 6)
        elif acao == "maximizar":
            u.ShowWindow(hwnd, 3)
            u.SetForegroundWindow(hwnd)
        else:
            u.ShowWindow(hwnd, 9)  # restaura se estava minimizada
            u.keybd_event(0x12, 0, 0, 0)  # Alt: o Windows so deixa trazer para frente apos uma tecla
            u.SetForegroundWindow(hwnd)
            u.keybd_event(0x12, 0, 2, 0)
        label = (hit[0].get("Desc") or hit[0].get("ProcessName") or nome).replace(".exe", "")
        return {"minimizar": f"Minimizei o {label}.", "maximizar": f"Maximizei o {label}."}.get(acao, f"O {label} está na frente.")

    def _do_ler_copiado(self) -> str:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                            "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-Clipboard -Raw"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
                           creationflags=0x08000000)
        text = (r.stdout or "").strip()
        if not text:
            return "Não tem texto copiado agora."
        return "TEXTO COPIADO (use para responder o pedido, sem ler tudo em voz alta):\n" + text[:4000]

    def _do_tempo(self, cidade: str = "", quando: str = "hoje") -> str:
        import bomdia

        cidade = (cidade or "").strip()
        settings = self.settings
        if cidade:
            try:
                geo = bomdia.geocode(cidade)
            except Exception:
                return "Não consegui ver o tempo agora (sem internet?)."
            if not geo:
                return f"Não achei a cidade '{cidade}'. Pergunte o nome de novo, com o estado."
            settings = {"weather_geo": geo}
            if not self.settings.get("weather_geo"):
                # a 1a cidade que voce fala vira a sua cidade (Bom dia e proximas perguntas); muda em Conexoes
                self.a.update_setting("weather_city", cidade)
                self.a.update_setting("weather_geo", geo)
        days = {"hoje": 0, "amanha": 1, "depois_de_amanha": 2}
        idx = days.get(_norm(str(quando or "hoje")).replace(" ", "_"), 0)
        w = bomdia.weather(settings, idx)
        if not w:
            return ("FALTA cidade: pergunte ao usuario em qual cidade ele esta e chame tempo de novo com"
                    " cidade=<o que ele disser>." if not settings.get("weather_geo")
                    else "Não consegui ver o tempo agora (sem internet?).")
        rain = f", {w['rain']}% de chance de chuva." if w["rain"] else ", sem chuva prevista."
        if idx == 0:
            return f"Em {w['city']}: agora {w['now']} graus, {w['sky']}. Hoje entre {w['min']} e {w['max']} graus" + rain
        label = {1: "Amanhã", 2: "Depois de amanhã"}[idx]
        return f"Em {w['city']}: {label} {w['day_sky']}, entre {w['min']} e {w['max']} graus" + rain

    WEEKDAYS = ["segunda", "terca", "quarta", "quinta", "sexta", "sabado", "domingo"]
    WEEKDAYS_PT = ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"]

    @classmethod
    def agenda_range(cls, quando: str, today: dt.date | None = None) -> tuple[dt.date, int, str]:
        """'amanha', 'semana', 'sexta', '20/11'... -> (primeiro dia, quantos dias, rotulo)."""
        q, today = _norm(quando or "hoje"), today or dt.date.today()
        if "depois de amanha" in q or "depois_de_amanha" in q:
            return today + dt.timedelta(days=2), 1, "depois de amanhã"
        if "amanha" in q:
            return today + dt.timedelta(days=1), 1, "amanhã"
        if "fim de semana" in q or "final de semana" in q:
            sat = today + dt.timedelta(days=(5 - today.weekday()) % 7) if today.weekday() != 6 else today
            return sat, 2 if sat.weekday() == 5 else 1, "o fim de semana"
        if "semana" in q or "7 dias" in q or "sete dias" in q:
            if re.search(r"\b(proxima|que vem|seguinte)\b", q):
                first = today + dt.timedelta(days=7 - today.weekday())
                return first, 7, "a próxima semana"
            return today, 7 - today.weekday() if "essa" in q or "esta" in q else 7, "os próximos dias"
        m = re.search(r"\b(\d{1,2})\s*(?:/|de\s+)(\d{1,2}|\w+)", q)
        if m:
            months = ["janeiro", "fevereiro", "marco", "abril", "maio", "junho", "julho", "agosto", "setembro",
                      "outubro", "novembro", "dezembro"]
            mon = int(m.group(2)) if m.group(2).isdigit() else next(
                (i + 1 for i, n in enumerate(months) if m.group(2).startswith(n[:3])), 0)
            try:
                d = dt.date(today.year, mon, int(m.group(1)))
                if d < today - dt.timedelta(days=30):
                    d = d.replace(year=today.year + 1)
                return d, 1, d.strftime("%d/%m")
            except ValueError:
                pass
        for i, name in enumerate(cls.WEEKDAYS):
            if re.search(rf"\b{name}", q):
                ahead = (i - today.weekday()) % 7
                return today + dt.timedelta(days=ahead), 1, "hoje" if not ahead else cls.WEEKDAYS_PT[i]
        if re.search(r"\bproxim[oa]s?\b", q):  # "qual meu proximo compromisso?"
            return today, 7, "os próximos dias"
        return today, 1, "hoje"

    def _do_agenda(self, quando: str = "hoje") -> str:
        import bomdia

        if not [u for u in (self.settings.get("ics_urls") or []) if u.strip()]:
            import tela

            for name in ("Google Agenda", "Google Calendar", "Calendário", "Calendar"):
                out = tela.ler_tela(name)  # agenda aberta no navegador ou no Outlook: le de la
                if not out.startswith("NAO ACHEI"):
                    return "AGENDA (lida da janela aberta, sem link conectado): " + out
            return ("FALTA agenda conectada: diga ao usuario que, para ler os compromissos, ele precisa colar o link"
                    " ICS da agenda (Google Agenda: Configuracoes > sua agenda > 'Endereco secreto no formato iCal')"
                    " no app do Donnie, em Conexoes > Agenda. Nao invente compromissos.")
        first, days, label = self.agenda_range(quando)
        try:
            found, errors = bomdia.agenda(self.settings, first, days)
        except Exception as e:
            log.exception("agenda")
            return f"ERRO: não consegui ler a agenda ({type(e).__name__})."
        now = dt.datetime.now()
        day = lambda d: f"{self.WEEKDAYS_PT[d.weekday()]} {d.strftime('%d/%m')}"  # noqa: E731
        head = (f"AGENDA para {label} ({day(first)}" + (f" a {day(first + dt.timedelta(days=days - 1))}" if days > 1 else "")
                + f"), agora sao {now.strftime('%H:%M')} de {day(now.date())}")
        if not found:
            return head + (": nao consegui ler a agenda (" + "; ".join(errors) + ")." if errors
                           else ": nenhum compromisso marcado. Diga isso ao usuario.")
        lines = []
        for ev in found[:25]:
            when = "o dia todo" if ev["dia_todo"] else (ev["inicio"].strftime("%H:%M") + (
                " as " + ev["fim"].strftime("%H:%M") if ev["fim"] > ev["inicio"] else ""))
            past = not ev["dia_todo"] and ev["fim"] < now if ev["dia"] == now.date() else False
            lines.append(f"- {day(ev['dia']) + ' ' if days > 1 else ''}{when}: {ev['titulo']}"
                         + (f" (local: {ev['local'][:60]})" if ev["local"] else "") + (" [ja passou]" if past else ""))
        n = len(found)
        self.a.events.add("acao", f"Li a agenda para {label}", "\n".join(lines)[:400])
        return (f"{head}. {n} compromisso{'s' if n > 1 else ''}:\n" + "\n".join(lines)
                + ("\n(" + "; ".join(errors) + ")" if errors else "")
                + "\nDiga ao usuario os compromissos com os horarios, curto, sem inventar nenhum.")

    # ------------------------------------------------ arquivos do PC
    def _do_arquivos(self, busca: str = "", tipo: str = "", quando: str = "", abrir: bool = False) -> str:
        import arquivos

        tipo = "" if tipo == "qualquer" else _norm(str(tipo or ""))
        abrir = abrir is True or _norm(str(abrir)) in ("true", "sim", "1") or bool(re.search(r"\babr(e|a|ir)\b", _norm(busca)))
        e = arquivos.entender(busca)
        named_folder = tipo == "pasta" or re.search(r"\b(pasta|downloads?|area de trabalho|desktop)\b", _norm(busca))
        if named_folder and not (e["palavras"] or e["tipo"] or e["quando"] or tipo in arquivos.TIPOS):
            label = e["pasta"] or "Downloads"  # "abre a pasta Downloads"
            path = next((p for lb, p in arquivos.pastas() if lb == label), None)
            if not path:
                return f"NAO ACHEI a pasta {label} neste PC."
            if abrir or tipo == "pasta":
                os.startfile(str(path))
                self.a.events.add("acao", f"Abri a pasta {label}", str(path))
                return f"Abri a pasta {label}."
        found = arquivos.buscar(busca, "" if tipo == "pasta" else tipo, quando)
        what = " ".join(x for x in (tipo if tipo in arquivos.TIPOS else e["tipo"], quando or e["quando"],
                                     " ".join(e["palavras"])) if x) or "recente"
        if not found:
            return (f"NAO ACHEI nenhum arquivo ({what}) em Downloads, Documentos, Area de Trabalho, Imagens, Videos,"
                    " Musicas nem nos recentes. Diga isso ao usuario e pergunte o nome do arquivo ou quando ele salvou.")
        lines = [f"- {f['nome']} ({f['pasta']}, {arquivos.quando_falado(f['data'])})" for f in found[:5]]
        if not abrir:
            return (f"ARQUIVOS ACHADOS ({what}), o mais provavel primeiro:\n" + "\n".join(lines)
                    + "\nDiga ao usuario o nome do primeiro (e onde esta) e pergunte se quer abrir.")
        top = found[0]
        if arquivos.perigoso(top["nome"]):
            return (f"ACHEI {top['nome']} ({top['pasta']}), mas e um programa ou instalador: por seguranca nao abro"
                    " isso sozinho. Diga ao usuario onde ele esta para ele abrir se confiar no arquivo.")
        os.startfile(top["caminho"])
        self.a.events.add("acao", f"Abri o arquivo {top['nome']}", top["caminho"], meta={"path": top["caminho"]})
        others = ("\nOutros parecidos (se ele disser que nao era esse):\n" + "\n".join(lines[1:])) if len(lines) > 1 else ""
        return (f"Abri {top['nome']} ({top['pasta']}, {arquivos.quando_falado(top['data'])}). Diga ao usuario o nome"
                f" do arquivo que abriu.{others}")

    def _do_energia(self, acao: str) -> str:
        cmds = {"bloquear": ["rundll32.exe", "user32.dll,LockWorkStation"],
                "suspender": ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
                "reiniciar": ["shutdown", "/r", "/t", "15", "/c", "Donnie: reiniciando em 15 segundos"],
                "desligar": ["shutdown", "/s", "/t", "15", "/c", "Donnie: desligando em 15 segundos"]}
        if acao not in cmds:
            return "Não sei fazer isso."
        self.a.events.add("acao", f"Energia: {acao}")
        subprocess.Popen(cmds[acao], creationflags=0x08000000)
        return {"bloquear": "Tela bloqueada.", "suspender": "Suspendendo.",
                "reiniciar": "Reinicio em 15 segundos. Diga 'cancela' ou rode shutdown /a para cancelar.",
                "desligar": "Desligo em 15 segundos. Rode shutdown /a para cancelar."}[acao]

    # ------------------------------------------------ comandos
    def _do_executar_comando(self, comando: str) -> str:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", comando], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=60, creationflags=0x08000000,
                           cwd=str(HOME))
        out = (r.stdout or "").strip()
        err = (r.stderr or "").strip()
        self.a.events.add("acao" if r.returncode == 0 else "erro", f"Comando: {comando[:80]}",
                          (out or err)[:400] or "(sem saída)")
        text = out[:1500] or "(o comando não mostrou nada)"
        if r.returncode != 0:
            text = f"ERRO ({r.returncode}): {(err or out)[:1200]}"
        return text

    def _do_buscar_web(self, pergunta: str = "") -> str:
        import web

        if not pergunta.strip():
            return "FALTA pergunta: chame buscar_web de novo com pergunta=<o que o usuario quer saber>."
        out = web.buscar(pergunta)
        self.a.events.add("acao", f"Consultei na internet: {pergunta[:90]}", out[:400])
        return out

    def _do_ler_whatsapp(self, conversa: str = "") -> str:
        import tela

        # "conversa da Ana" -> "Ana", "grupo da familia" -> "familia" (um nome como "Grupo Futebol" fica inteiro)
        conversa = re.sub(r"(?i)^(a )?conversa (d[aoe]s?|com( [oa])?) |^(o )?grupo d[aoe]s? ", "", (conversa or "").strip())
        if conversa:
            return self._read_chat(conversa)
        out = tela.ler_whatsapp()
        if out.startswith("NAO ACHEI") and self.settings.get("jarvis_browser", True):
            return out + " (O navegador proprio do Donnie tambem pode ser usado, mas precisa do QR code uma vez.)"
        return out

    def _read_chat(self, conversa: str) -> str:
        """Ultimas mensagens de uma conversa: abre no navegador do Donnie (nada e enviado). Se ele nao estiver
        conectado, usa ao menos a previa dessa conversa no WhatsApp aberto no navegador do usuario."""
        import navegador
        import tela

        out = ""
        if self.settings.get("jarvis_browser", True):
            try:
                out = navegador.ler_conversa(self.jarvis_browser(), conversa)
            except Exception as e:
                out = f"ERRO: não consegui usar o navegador do Donnie ({e})."
            if out.startswith("WHATSAPP"):
                self.a.events.add("acao", f"Li a conversa {conversa} no WhatsApp", meta={"destino": conversa})
                return out
            if out.startswith("PRECISA"):
                toast("Donnie: conecte o WhatsApp", "Leia o QR code no navegador do Donnie (só uma vez).")
        try:  # previa na lista de conversas do navegador do usuario (so le, nao abre nada)
            lista = tela.ler_whatsapp(maximo=40)
        except Exception:
            lista = ""
        want = _norm(conversa)
        hits = [ln for ln in lista.splitlines() if ln.startswith("- ") and want and want in _norm(ln.split(":", 1)[0])]
        if hits:
            return ((out + " " if out else "") + "So consegui a previa (ultima mensagem) dessa conversa no WhatsApp"
                    " aberto no navegador do usuario; diga isso a ele e resuma a previa:\n" + "\n".join(hits[:3]))
        return out or f"Não achei a conversa {conversa} no WhatsApp."

    def _do_ler_email(self) -> str:
        import tela

        return tela.ler_email()  # como o ler_whatsapp: nao guarda o conteudo no Feed

    # "le a janela do Gmail": a caixa de entrada vira lista de remetente/assunto (e um e-mail aberto, o texto dele)
    MAIL_WINDOW_RE = re.compile(r"^(o |a |meu |minha )?(gmail|outlook|e[- ]?mails?|caixa de entrada|inbox)$")

    def _do_ler_tela(self, janela: str = "") -> str:
        import tela

        if self.MAIL_WINDOW_RE.match(_norm(janela)):
            return self._do_ler_email()
        if self.NOTIF_WINDOW_RE.search(_norm(janela)):
            # "notificacoes (do WhatsApp)": a central de notificacoes do Windows, lida do banco dela (so leitura)
            import notificacoes

            return notificacoes.ler(notificacoes.app_dito(janela))
        return tela.ler_tela(janela.strip())

    NOTIF_WINDOW_RE = re.compile(r"\bnotificac(ao|oes)\b|\bcentral de (notificac|aviso)")

    def _do_pesquisar(self, consulta: str) -> str:
        url = "https://www.google.com/search?q=" + urllib.parse.quote(consulta)
        webbrowser.open(url)
        self.a.events.add("acao", f"Pesquisei: {consulta}", url)
        return f"Pesquisando {consulta}."

    # ------------------------------------------------ delegar para agentes
    def _do_delegar(self, tarefa: str, agente: str = "claude", projeto: str = "") -> str:
        agente = agente if agente in AGENT_NAME else "claude"
        cwd = None
        if projeto:
            name = _best(projeto, list(self.projects()), cutoff=0.7)
            if not name:
                return f"Não achei o projeto {projeto} nas suas pastas de trabalho."
            cwd, projeto = self.projects()[name], name
        cwd = cwd or str(self.base)
        exe = shutil.which("claude" if agente == "claude" else "codex")
        if not exe:
            return f"O {AGENT_NAME[agente]} não está instalado neste PC."
        edits = bool(self.settings.get("delegate_edits", False))
        review = None
        if edits:
            # o agente nunca mexe na sua pasta: trabalha numa copia (git worktree) e voce revisa antes de aplicar
            review = self.a.reviews.prepare(cwd, projeto, AGENT_NAME[agente], tarefa)
            if review is None:
                edits = False  # sem git nao ha como mostrar o que mudou nem desfazer: so leitura
                self._no_git = projeto or cwd
            else:
                cwd = review["worktree"]
        out_dir = self.base / "agentes"
        out_dir.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"[^a-z0-9]+", "-", _norm(tarefa))[:40].strip("-") or "tarefa"
        out = out_dir / f"{time.strftime('%Y-%m-%d_%H%M')}_{agente}_{slug}.md"
        prompt = (f"{tarefa}\n\nResponda em portugues do Brasil, de forma objetiva. "
                  + ("Voce pode editar arquivos se for necessario (esta e uma copia do projeto; o usuario revisa o"
                     " diff antes de aplicar). Nao faca commit nem troque de branch. Termine com um resumo do que"
                     " mudou e de como testar." if edits else
                     "Nao altere nenhum arquivo: apenas analise e relate o que encontrou e o que recomenda."))
        if agente == "claude":
            cmd = [exe, "-p", prompt, "--output-format", "text"] + (["--permission-mode", "acceptEdits"] if edits else [])
        else:
            cmd = [exe, "exec", "-s", "workspace-write" if edits else "read-only", "-C", cwd, "--skip-git-repo-check",
                   "-o", str(out), prompt]
        label = f"{AGENT_NAME[agente]}{' em ' + projeto if projeto else ''}"
        eid = self.a.events.add("acao", f"Pedi para o {label}: {tarefa}",
                                "Rodando em segundo plano" + ("" if edits else ", só leitura") + ".",
                                meta={"agent": agente, "cwd": cwd})
        rid = review["id"] if review else None
        threading.Thread(target=self._run_agent, args=(cmd, cwd, out, label, tarefa, agente, eid, rid),
                         name=f"agente-{agente}", daemon=True).start()
        if review:
            return (f"Pedi para o {label}. Ele vai trabalhar numa cópia do projeto; quando terminar, você revisa"
                    " e aplica pelo app." + (" " + review["note"] if review["note"] else ""))
        if getattr(self, "_no_git", None):
            self._no_git = None
            if self.settings.get("delegate_edits", False):
                return (f"Pedi para o {label}, mas só para analisar: esse projeto não usa git, então eu não teria"
                        " como te mostrar o que mudou nem desfazer. Te aviso quando terminar.")
        return f"Pedi para o {label}. Te aviso quando terminar."

    def _run_agent(self, cmd, cwd, out: Path, label, tarefa, agente, eid, rid=None) -> None:
        t0 = time.time()
        try:
            r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=30 * 60, creationflags=0x08000000)
            text = r.stdout.strip() if agente == "claude" else (out.read_text(encoding="utf-8") if out.exists() else r.stdout)
            if agente == "claude" or not out.exists():
                out.write_text(f"# {label}: {tarefa}\n\n{text or r.stderr}\n", encoding="utf-8")
            ok = r.returncode == 0 and bool(text.strip())
            secs = time.time() - t0
            took = f"{round(secs)} s" if secs < 90 else f"{round(secs / 60)} min"
            first = re.sub(r"\s+", " ", re.sub(r"[#*`>_-]", " ", text or r.stderr or ""))[:280]
            spoken = f"O {label} terminou: {_task(tarefa)}. O resultado está no Feed."
            title = f"{label} {'terminou' if ok else 'não conseguiu'}: {_task(tarefa)}"
            if rid:
                ch = self.a.reviews.finish(rid, text or r.stderr or "", ok)
                n = len(ch.get("files") or [])
                if ch.get("status", "").startswith("pronta"):
                    title = f"{label} mudou {n} arquivo{'s' if n != 1 else ''} (falta você revisar): {_task(tarefa)}"
                    spoken = (f"O {label} terminou: {_task(tarefa)}. Mudou {n} arquivo{'s' if n != 1 else ''} numa"
                              " cópia do projeto; revise no app, em Agentes, para aplicar.")
                    ok = True
                elif ch.get("status") == "sem_mudanca":
                    title = f"{label} terminou sem mudar nada: {_task(tarefa)}"
                    spoken = f"O {label} terminou, mas não mudou nenhum arquivo. O relatório está no Feed."
            self.a.events.add("acao" if ok else "erro", title,
                              first + (f" ({took})" if ok else ""), pending=True, source="agente",
                              meta={"path": str(out), "review": rid})
            self.a.sound("feito" if ok else "erro")
            toast(f"{label} {'terminou' if ok else 'falhou'}", tarefa)
            if ok and self.a.mode == "normal" and not self.a.settings.get("muted"):
                self.a.say_async(spoken)
        except subprocess.TimeoutExpired:
            if rid:
                self.a.reviews.finish(rid, "Passou de 30 minutos e foi parado.", False)
            self.a.events.add("erro", f"{label} passou de 30 minutos e foi parado", tarefa, pending=True)
        except Exception as e:
            log.exception("agente")
            if rid:
                self.a.reviews.finish(rid, str(e), False)
            self.a.events.add("erro", f"Não consegui rodar o {label}", str(e), pending=True)
