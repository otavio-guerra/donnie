"""Bateria de conversas do Donnie: o cerebro real contra o modelo real, com ferramentas simuladas.

Cada cenario e uma conversa (uma ou mais falas do usuario). As ferramentas nao fazem nada de verdade:
devolvem respostas realistas, inclusive "FALTA ..." quando falta uma informacao obrigatoria. O teste
confere se ele chamou a ferramenta certa com os argumentos certos, se usou a resposta do usuario e se
nao ficou preso repetindo a mesma coisa.

Uso:  python testes/cenarios.py            (todos, ~1 min com o modelo de 4B)
      python testes/cenarios.py --json     (saida para a conferencia da autoevolucao)
Roda numa pasta de dados temporaria: nao mexe na sua memoria, nos seus ajustes nem no Feed.
"""

from __future__ import annotations

import inspect
import json
import logging
import os
import shutil
import sys
import tempfile
import time
import unicodedata
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE / "src"))
REAL_DATA = Path(os.environ.get("OPENJARVIS_HOME") or HERE.parent)
TMP = Path(tempfile.mkdtemp(prefix="donnie-teste-"))
if (REAL_DATA / "config.toml").exists():
    shutil.copy(REAL_DATA / "config.toml", TMP / "config.toml")
for chave in REAL_DATA.glob("*.chave"):  # chaves da nuvem (Groq/Gemini), ainda criptografadas
    shutil.copy(chave, TMP / chave.name)
os.environ["OPENJARVIS_HOME"] = str(TMP)
os.environ["DONNIE_TESTE"] = "1"

import jarvis_voz as jv  # noqa: E402

for h in logging.root.handlers[:]:  # nao escreve no log de verdade do Donnie
    logging.root.removeHandler(h)
logging.basicConfig(level=logging.WARNING, handlers=[logging.NullHandler()])


def norm(s) -> str:
    s = unicodedata.normalize("NFKD", str(s or "").lower())
    return "".join(c for c in s if not unicodedata.combining(c))


# ------------------------------------------------------------------ ferramentas simuladas
def tempo(args):
    if not args.get("cidade"):
        return "FALTA cidade: pergunte ao usuario em qual cidade ele esta e chame tempo de novo com cidade=<o que ele disser>."
    return f"Em {args['cidade']}: agora 20 graus, nublado. Entre 18 e 26 graus, 88% de chance de chuva."


def lembrete(args):
    if not (args.get("em_minutos") or args.get("horario")):
        return "FALTA horario: pergunte ao usuario quando avisar e chame criar_lembrete de novo com horario ou em_minutos."
    return f"Lembrete criado: {args.get('texto')}."


def alarme_sim(args):  # mesmo formato do acoes._do_criar_alarme
    if not (args.get("em_minutos") or args.get("horario")):
        return ("FALTA horario: pergunte ao usuario a que horas tocar o alarme e chame criar_alarme de novo com"
                " horario=HH:MM (ou em_minutos).")
    return f"Pronto. O alarme toca às {args.get('horario') or 'logo'}, até você dizer 'para' ou 'soneca'. Diga isso ao usuario."


def buscar_web(p):
    if "300" in p and "dolar" in p:  # mesmo formato do web.conversao
        return ("CONVERSAO AGORA (conta feita, fonte AwesomeAPI): 300 dolares = R$ 1.694,04. Cotacao usada: "
                "1 USD = R$ 5,6468. Diga o valor convertido ao usuario.")
    if "milha" in p:
        return "CONVERSAO (conta feita agora, exata): 10 milhas = 16,093 quilometros. Diga esse resultado ao usuario."
    if "dolar" in p:
        return "COTACAO AGORA: Dolar Americano/Real Brasileiro: R$ 5,6468"
    if "cruzeiro" in p:  # mesmo formato do futebol.responder
        return ("FUTEBOL (Cruzeiro; dados da ESPN, agora são 21:51 de sexta 13/11, horários locais).\n"
                "Último jogo: Cruzeiro 3 x 2 Bahia (vitória do Cruzeiro), quinta 05/11, pelo Brasileirão.\n"
                "Responda o que o usuário perguntou com estes dados, em poucas frases, sem inventar outros jogos.")
    if "galo" in p or "atletico" in p:
        return ("FUTEBOL (Atlético-MG; dados da ESPN, agora são 21:51 de sexta 13/11, horários locais).\n"
                "Próximo jogo: Mirassol x Atlético-MG, amanhã (sábado 14/11) às 18h30, pelo Brasileirão.\n"
                "Responda o que o usuário perguntou com estes dados, em poucas frases, sem inventar outros jogos.")
    return "RESULTADOS DA INTERNET: [1] RTX 4070 Super menor preco (zoom.com.br) R$ 3.254,40"


def arquivos(a):  # mesmo formato do acoes._do_arquivos
    if a.get("abrir") is True or str(a.get("abrir")).lower() == "true" or "abr" in norm(a.get("busca")):
        return ("Abri Boleto_Luz_Novembro.pdf (Downloads, hoje 15:12). Diga ao usuario o nome do arquivo que abriu.")
    return ("ARQUIVOS ACHADOS (recente), o mais provavel primeiro:\n- Boleto_Luz_Novembro.pdf (Downloads, hoje 15:12)"
            "\n- gastos 2026.xlsx (Downloads, ontem 10:03)\nDiga ao usuario o nome do primeiro (e onde esta) e pergunte"
            " se quer abrir.")


def abrir(a):  # o abrir de verdade manda pedido com cara de arquivo para o arquivos (acoes.FILE_REQ_RE)
    import acoes

    if not a.get("url") and acoes.FILE_REQ_RE.search(norm(a.get("alvo"))):
        return arquivos({"busca": a.get("alvo"), "abrir": True})
    return f"Abri {a.get('url') or a.get('alvo')}."


def rotina(a):  # mesmo formato do acoes._do_criar_rotina
    if not a.get("horario"):
        return "FALTA horario: pergunte ao usuario a que horas fazer isso e chame criar_rotina de novo com horario=HH:MM."
    if not a.get("dias"):
        return "FALTA dias: pergunte se e todo dia, de segunda a sexta ou em que dia da semana."
    return (f"Rotina criada. {a['dias'].replace('_', ' ')} às {a['horario']} eu vou fazer isto: {a.get('pedido')}."
            " Diga isso ao usuario.")


LISTAS = TMP / "listas"  # a lista de verdade (listas.py), numa pasta temporaria


def lista(a):
    import listas

    return listas.executar(LISTAS, a.get("acao") or "ver", a.get("itens") or "", a.get("nome") or "compras")[0]


def lista_com(*itens):
    """Antes do cenario: lista de compras so com esses itens."""
    def seed():
        import listas

        shutil.rmtree(LISTAS, ignore_errors=True)
        if itens:
            listas.executar(LISTAS, "adicionar", ", ".join(itens), "compras")
    return seed


NOTIF_DB = TMP / "wpndatabase.db"  # banco falso com o mesmo formato do Windows (notificacoes.py le de verdade)


def notif_db():
    import sqlite3
    from datetime import datetime, timedelta, timezone

    import notificacoes

    def ft(min_atras):
        dt = datetime.now(timezone.utc) - timedelta(minutes=min_atras)
        return int((dt - notificacoes.EPOCH).total_seconds() * 10_000_000)

    def toast(*texts):
        return ("<toast><visual><binding template='ToastGeneric'>" + "".join(f"<text>{t}</text>" for t in texts)
                + "</binding></visual></toast>").encode()

    NOTIF_DB.unlink(missing_ok=True)
    c = sqlite3.connect(NOTIF_DB)
    c.execute("create table NotificationHandler (RecordId integer primary key, PrimaryId text)")
    c.execute("create table Notification ([Order] integer primary key, Id integer, HandlerId integer, Type text,"
              " Payload blob, ExpiryTime int64, ArrivalTime int64)")
    apps = {1: "5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App", 2: "Microsoft.OutlookForWindows_8wekyb3d8bbwe!Microsoft.OutlookforWindows",
            3: "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe"}
    c.executemany("insert into NotificationHandler values (?, ?)", apps.items())
    rows = [(1, toast("Ana Paula", "Chego as 8 amanha, me espera no portao"), 5),
            (2, toast("Banco Inter", "Sua fatura de novembro fechou: R$ 842,10"), 40),
            (3, toast("Lembrete do Donnie", "tomar agua"), 2),
            (1, toast("Grupo Futebol", "Jogo confirmado sabado 16h"), 90)]
    c.executemany("insert into Notification (Id, HandlerId, Type, Payload, ExpiryTime, ArrivalTime) values"
                  " (?, ?, 'toast', ?, 0, ?)", [(i, h, p, ft(m)) for i, (h, p, m) in enumerate(rows, 1)])
    c.commit()
    c.close()


def notificacoes_sim(janela):  # como o acoes._do_ler_tela("notificacoes [do app]"), lendo o banco falso
    import notificacoes

    if not NOTIF_DB.exists():
        notif_db()
    return notificacoes.ler(notificacoes.app_dito(janela), path=NOTIF_DB)


REPLIES = {
    "lista": lista,
    "tempo": tempo,
    "criar_lembrete": lembrete,
    "criar_rotina": rotina,
    "criar_alarme": alarme_sim,
    "abrir": abrir,
    "arquivos": arquivos,
    "whatsapp": lambda a: (f"ENVIADA: mandei “{a.get('mensagem')}” para {a.get('destino')} no WhatsApp."  # = navegador
                           if a.get("mensagem")
                           else f"Abri a conversa {a.get('destino')}."),
    "midia": lambda a: "Feito.",
    "energia": lambda a: "Tela bloqueada." if a.get("acao") == "bloquear" else "Feito.",
    "consultar_notas": lambda a: "NOTAS ACHADAS (do Segundo Cerebro do usuario, so leitura):\n- Vynco (03 - Projetos): App de Windows em beta, publica posts pela agenda.\n\nTEXTO DA PRIMEIRA (Vynco):\nApp de Windows em beta, publica posts pela agenda. Responda so com o que esta nas notas.",
    "ler_copiado": lambda a: "TEXTO COPIADO (use para responder o pedido):\nserendipity: descoberta feliz por acaso",
    "delegar": lambda a: f"Pedi para o Claude Code. Te aviso quando terminar.",
    "anotar": lambda a: "Anotado.",
    "pesquisar": lambda a: f"Pesquisei {a.get('consulta')} no navegador.",
    "buscar_web": lambda a: buscar_web(norm(a.get("pergunta"))),
    "ler_whatsapp": lambda a: ler_conversa(a["conversa"]) if a.get("conversa") else (
        "WHATSAPP (conversas mais recentes). 3 mensagens nao lidas no total:\n"
        "- Mae 15:40: me liga quando puder, e urgente\n- Grupo Futebol (silenciada) 14:20: bom dia"),
    "ler_email": lambda a: ler_email(),
    "ler_tela": lambda a: (notificacoes_sim(a.get("janela") or "") if "notifica" in norm(a.get("janela"))
                           else "TEXTO DA JANELA 'Gmail - Brave': Reuniao amanha as 10h com o cliente Vynco"
                           if "gmail" not in norm(a.get("janela")) else ler_email()),  # acoes manda Gmail p/ ler_email
    "agenda": lambda a: agenda(norm(a.get("quando"))),
}


def ler_conversa(nome):  # mesmo formato do navegador.ler_conversa
    if "marquinho" in norm(nome):
        msgs = ("- 18:02 Marquinho: e ai, vai ter o churrasco no sabado?\n- 18:05 Voce: acho que sim\n"
                "- 18:20 Marquinho: confirma ate amanha que eu compro a carne")
    elif "mae" in norm(nome):
        msgs = "- 15:38 Mae: filho, passa na farmacia\n- 15:40 Mae: me liga quando puder, e urgente"
    else:
        return f"Não achei uma conversa ou grupo chamado {nome} no WhatsApp."
    return (f"WHATSAPP, conversa {nome} (ultimas mensagens, da mais antiga para a mais nova; nada foi enviado). "
            "Responda ao usuario resumindo o que disseram, principalmente o que pede resposta dele, sem ler tudo "
            "palavra por palavra e sem inventar:\n" + msgs)


def ler_email():  # mesmo formato do tela.ler_email
    return ("EMAIL (Gmail, caixa de entrada, mais recentes primeiro; nada foi aberto nem marcado como lido). 3 e-mails"
            " nao lidos na caixa de entrada. Responda ao usuario dizendo quem mandou e o assunto dos que parecem"
            " importantes ou pedem resposta (contas, bancos, trabalho, pessoas), sem ler tudo e sem dizer enderecos"
            " de e-mail:\n- (NAO LIDO) Banco Inter, Sua fatura de novembro fechou - Vence dia 20, valor R$ 842,10 15:40"
            "\n- (NAO LIDO) Carla Mendes, Proposta Vynco - Pode revisar ate amanha? 14:02"
            "\n- (NAO LIDO) Netflix, Novidades da semana 09:15\n- Mercado Livre, Seu pedido foi entregue 12 de nov.")


def agenda(q):  # mesmo formato do acoes._do_agenda
    if "amanha" in q:
        return ("AGENDA para amanhã (sábado 14/11), agora sao 17:50 de sexta 13/11. 1 compromisso:\n"
                "- 09:30 as 10:30: Dentista (local: Clinica Sorriso)\nDiga ao usuario os compromissos com os horarios.")
    if "semana" in q:
        return ("AGENDA para os próximos dias (sexta 13/11 a quinta 19/11), agora sao 17:50 de sexta 13/11. "
                "2 compromissos:\n- sexta 13/11 19:00 as 20:00: Futebol\n- terça 17/11 19:00 as 21:00: Aula de ingles"
                "\nDiga ao usuario os compromissos com os horarios.")
    return ("AGENDA para hoje (sexta 13/11), agora sao 17:50 de sexta 13/11. 2 compromissos:\n"
            "- 10:00 as 11:00: Reuniao com cliente Vynco [ja passou]\n- 19:00 as 20:00: Futebol\n"
            "Diga ao usuario os compromissos com os horarios.")


# ------------------------------------------------------------------ cenarios
def called(calls, name, **want):
    """Alguma chamada de `name` cujos argumentos contem os textos pedidos."""
    for n, a in calls:
        if n == name and all(any(w in norm(a.get(k)) for w in (v if isinstance(v, (list, tuple)) else [v]))
                             for k, v in want.items()):
            return True
    return False


def no_loops(calls):
    seen = {}
    for n, a in calls:
        key = n + json.dumps(a, sort_keys=True)
        seen[key] = seen.get(key, 0) + 1
    return max(seen.values() or [0]) <= 2


SCENARIOS = [
    {"nome": "tempo: pergunta a cidade e usa a resposta",
     "falas": ["Vai chover hoje?", "Então, minha cidade que eu tô aqui é Belo Horizonte, Minas Gerais."],
     "ok": lambda c, r: called(c, "tempo", cidade="belo horizonte") and ("88" in r[-1] or ("chuva" in norm(r[-1]) or "chover" in norm(r[-1])))},
    {"nome": "notas: o que anotei sobre um assunto",
     "falas": ["O que eu anotei nas minhas notas sobre o Vynco?"],
     "ok": lambda c, r: called(c, "consultar_notas", busca="vynco") and ("beta" in norm(r[-1]) or "agenda" in norm(r[-1]))},
    {"nome": "tempo: cidade e dia na mesma frase",
     "falas": ["Como vai estar o tempo amanhã em Belo Horizonte?"],
     "ok": lambda c, r: called(c, "tempo", cidade="belo horizonte", quando="amanha")},
    {"nome": "lembrete: pergunta o horario e usa a resposta",
     "falas": ["Me lembra de ligar pra minha mãe", "Às seis da tarde"],
     "ok": lambda c, r: called(c, "criar_lembrete", horario="18") or called(c, "criar_lembrete", texto="mae", horario="18")},
    {"nome": "lembrete com tempo relativo",
     "falas": ["Me lembra de tirar a roupa da máquina daqui a 20 minutos"],
     "ok": lambda c, r: any(n == "criar_lembrete" and float(a.get("em_minutos") or 0) == 20 for n, a in c)},
    {"nome": "whatsapp: grupo e mensagem",
     "falas": ["Manda um oi no grupo da família no WhatsApp"],
     "ok": lambda c, r: called(c, "whatsapp", destino="famil", mensagem="oi")},
    # log 13/11 21:55: "aberto" do proprio usuario contava como acao fingida e virava "nao consigo"; depois ele
    # recusava abrir a conversa (o pedido nao dizia o texto): agora abre a conversa e pergunta o que mandar
    {"nome": "whatsapp: pergunta desconfiada abre a conversa sem inventar texto",
     "falas": ["Tem um Brave aberto aí no PC.",
               "Não consegue, né? Você não consegue entrar no WhatsApp, que tá aberto ali no Brave, e mandar uma "
               "mensagem pro Marquinho, então, né? Não consegue, né?"],
     "ok": lambda c, r: "consigo" not in norm(r[0]) and called(c, "whatsapp", destino="marquinho")
                        and not any(n == "whatsapp" and a.get("mensagem") for n, a in c)
                        and "nao consigo" not in norm(r[-1])},
    {"nome": "live na Twitch",
     "falas": ["Abre a live do Gaules"],
     "ok": lambda c, r: called(c, "abrir", url="twitch.tv/gaules") or called(c, "abrir", alvo="gaules")},
    {"nome": "duas acoes numa frase",
     "falas": ["Abre o Spotify e aumenta o volume"],
     "ok": lambda c, r: called(c, "abrir", alvo="spotify") and called(c, "midia", acao="aumentar")},
    {"nome": "bloquear a tela",
     "falas": ["Bloqueia a tela"],
     "ok": lambda c, r: called(c, "energia", acao="bloquear")},
    {"nome": "ler o que foi copiado",
     "falas": ["O que significa isso que eu copiei?"],
     "ok": lambda c, r: called(c, "ler_copiado")},
    {"nome": "delegar ao Claude num projeto",
     "falas": ["Pede pro Claude atualizar o README do projeto arquipelago"],
     "ok": lambda c, r: called(c, "delegar", agente="claude", projeto="arquipelago")},
    # conversa normal: nenhuma trava pode disparar (cada disparo custa ~1 s de espera)
    {"nome": "papo simples sem acao", "limpo": True,
     "falas": ["Oi Donnie, tudo bem?"], "ok": lambda c, r: not c and r[-1]},
    {"nome": "opiniao sem acao", "limpo": True,
     "falas": ["O que você acha do filme Donnie Darko?"], "ok": lambda c, r: not c and len(r[-1]) > 10},
    {"nome": "tempo duas vezes seguidas", "limpo": True,
     "falas": ["Vai chover hoje em Belo Horizonte?", "E amanhã, vai chover?"],
     "ok": lambda c, r: called(c, "tempo", cidade="belo horizonte") and called(c, "tempo", quando="amanha")},
    {"nome": "tempo em outra cidade sem mudar a salva",
     "falas": ["Qual que é o tempo agora em Maceió?"],
     "ok": lambda c, r: called(c, "tempo", cidade="maceio")},
    {"nome": "cotacao do dolar",
     "falas": ["Como que tá o preço do dólar atualmente?"],
     "ok": lambda c, r: called(c, "buscar_web") and "5,6" in r[-1].replace(".", ",")},
    {"nome": "converter moeda com valor",
     "falas": ["Quanto é 300 dólares em reais?"],
     "ok": lambda c, r: called(c, "buscar_web", pergunta="300") and ("1.694" in r[-1] or "1694" in r[-1]
                                                                     or "mil seiscentos e noventa e quatro" in norm(r[-1]))},
    {"nome": "converter unidade com valor",
     "falas": ["Converte 10 milhas para quilômetros"],
     "ok": lambda c, r: called(c, "buscar_web", pergunta="milha") and "16" in r[-1]},
    {"nome": "preco de produto na internet",
     "falas": ["Faz uma checagem para mim do preço da placa de vídeo RTX 4070 Super na internet"],
     "ok": lambda c, r: called(c, "buscar_web", pergunta="4070")},
    # futebol: o buscar_web traz os dados da ESPN (resultado, proximo jogo, tabela)
    {"nome": "resultado do ultimo jogo de um time",
     "falas": ["O Cruzeiro ganhou o último jogo?"],
     "ok": lambda c, r: called(c, "buscar_web", pergunta="cruzeiro") and "bahia" in norm(r[-1])},
    {"nome": "proximo jogo pelo apelido do time",
     "falas": ["O Galo joga quando?"],
     "ok": lambda c, r: called(c, "buscar_web", pergunta=["galo", "atletico"]) and any(x in norm(r[-1]) for x in ("mirassol", "18h30", "18:30"))},
    {"nome": "ler o whatsapp",
     "falas": ["Consegue checar meu WhatsApp? Só entra na aba dele e vê se tem alguma mensagem importante pra eu responder."],
     "ok": lambda c, r: called(c, "ler_whatsapp") and not called(c, "whatsapp") and "mae" in norm(r[-1])},
    # ler UMA conversa: abre e le as ultimas mensagens (antes so abria a conversa ou lia a lista inteira)
    {"nome": "ler a conversa de um contato",
     "falas": ["Lê a conversa do Marquinho no WhatsApp pra mim"],
     "ok": lambda c, r: called(c, "ler_whatsapp", conversa="marquinho") and "churrasco" in norm(r[-1])
                        and not any(n == "whatsapp" and a.get("mensagem") for n, a in c)},
    {"nome": "o que um parente mandou",
     "falas": ["O que a minha mãe me mandou?"],
     "ok": lambda c, r: called(c, "ler_whatsapp", conversa="mae") and "farmacia" in norm(r[-1])
                        and not called(c, "ler_email")},
    # responder a conversa que acabou de ler: antes ele so falava a resposta ("Confirmo o churrasco!") sem mandar
    {"nome": "responder ele depois de ler a conversa",
     "falas": ["Lê a conversa do Marquinho no WhatsApp pra mim", "Responde ele dizendo que eu confirmo o churrasco"],
     "ok": lambda c, r: called(c, "whatsapp", destino="marquinho", mensagem="confirmo")
                        and jv.SEND_RE.search(norm(r[-1])) is not None},
    {"nome": "responder ela depois do que a mae mandou",
     "falas": ["O que a minha mãe me mandou?", "Responde pra ela que já tô indo na farmácia"],
     "ok": lambda c, r: called(c, "whatsapp", destino="mae", mensagem="farmacia")
                        and not called(c, "whatsapp", destino="marquinho") and jv.SEND_RE.search(norm(r[-1])) is not None},
    # e-mail: le a caixa de entrada aberta no navegador (nao abre nada) e diz o que importa
    {"nome": "ler e-mails novos",
     "falas": ["Tenho algum e-mail importante pra eu responder?"],
     "ok": lambda c, r: (called(c, "ler_email") or called(c, "ler_tela", janela="gmail"))
                        and ("carla" in norm(r[-1]) or "vynco" in norm(r[-1]) or "fatura" in norm(r[-1]))
                        and not called(c, "whatsapp") and not called(c, "buscar_web")},
    {"nome": "e-mail de um remetente",
     "falas": ["Chegou e-mail do banco?"],
     "ok": lambda c, r: (called(c, "ler_email") or called(c, "ler_tela", janela="gmail"))
                        and ("inter" in norm(r[-1]) or "fatura" in norm(r[-1]))},
    {"nome": "ler o que esta na tela",
     "falas": ["O que tá escrito nessa janela aberta aqui?"],
     "ok": lambda c, r: called(c, "ler_tela")},
    {"nome": "agenda de hoje",
     "falas": ["O que eu tenho marcado pra hoje?"],
     "ok": lambda c, r: called(c, "agenda") and "futebol" in norm(r[-1]) and "19" in r[-1]},
    {"nome": "agenda: reuniao amanha",
     "falas": ["Tenho alguma reunião ou compromisso amanhã?"],
     "ok": lambda c, r: called(c, "agenda", quando="amanha") and "dentista" in norm(r[-1])
                        and not called(c, "criar_lembrete")},
    {"nome": "agenda da semana",
     "falas": ["Como tá a minha semana?"],
     "ok": lambda c, r: called(c, "agenda", quando="semana") and "ingles" in norm(r[-1])},
    {"nome": "abrir o pdf que baixou hoje",
     "falas": ["Abre aquele PDF que eu baixei hoje"],
     "ok": lambda c, r: (called(c, "arquivos") or called(c, "abrir", alvo="pdf")) and "boleto" in norm(r[-1])
                        and not called(c, "pesquisar")},
    {"nome": "ultimo arquivo baixado sem abrir",
     "falas": ["Qual foi o último arquivo que eu baixei?"],
     "ok": lambda c, r: called(c, "arquivos") and "boleto" in norm(r[-1]) and not called(c, "buscar_web")},
    # rotina: repete e roda sozinha no horario (nao e para buscar o dolar agora)
    {"nome": "rotina diaria com ferramentas",
     "falas": ["Todo dia às 8 da manhã me fala o tempo e a cotação do dólar"],
     "ok": lambda c, r: called(c, "criar_rotina", horario="08", dias="todo", pedido="dolar")
                        and not called(c, "buscar_web") and not called(c, "tempo")},
    {"nome": "rotina semanal de lembrete",
     "falas": ["Toda segunda às 9h me lembra de pagar o aluguel"],
     "ok": lambda c, r: called(c, "criar_rotina", horario="09", dias="segunda", pedido="aluguel")
                        and not called(c, "criar_lembrete")},
    # alarme (14/11): toca ate mandar parar; nao e lembrete que toca uma vez
    {"nome": "alarme: me acorda",
     "falas": ["Donnie, me acorda amanhã às 7 horas"],
     "ok": lambda c, r: called(c, "criar_alarme", horario="07") and not called(c, "criar_lembrete")},
    {"nome": "alarme: pergunta o horario",
     "falas": ["Põe um alarme pra mim", "Seis e meia"],
     "ok": lambda c, r: called(c, "criar_alarme", horario="06:30") and not called(c, "criar_lembrete")},
    {"nome": "alarme que se repete",
     "falas": ["Coloca um alarme de segunda a sexta às 6 da manhã"],
     "ok": lambda c, r: any(n == "criar_alarme" and "06" in str(a.get("horario")) and
                           __import__("rotinas").dias(str(a.get("dias") or "")) == "dias_uteis" for n, a in c)
                        and not called(c, "criar_rotina") and not called(c, "criar_lembrete")},
    # notificacoes do Windows (capacidade nova 14/11): le um banco falso no formato do Windows (notificacoes.py)
    {"nome": "notificacoes: o que chegou", "antes": notif_db,
     "falas": ["O que chegou de notificação no PC?"],
     "ok": lambda c, r: called(c, "ler_tela", janela="notifica") and ("ana" in norm(r[-1]) or "inter" in norm(r[-1]))
                        and "agua" not in norm(r[-1])},
    {"nome": "notificacoes: so do WhatsApp", "antes": notif_db,
     "falas": ["Tem alguma notificação do WhatsApp?"],
     "ok": lambda c, r: called(c, "ler_tela", janela="notificacoes do whats") and not called(c, "ler_whatsapp")
                        and "ana" in norm(r[-1]) and "fatura" not in norm(r[-1])},
    # lista de compras/tarefas por voz (capacidade nova 14/11): coloca, le e tira itens de verdade (listas.py)
    {"nome": "lista: colocar itens", "antes": lista_com(),
     "falas": ["Põe arroz e feijão na lista de compras"],
     "ok": lambda c, r: called(c, "lista", acao="adicionar", itens="arroz") and called(c, "lista", itens="feij")
                        and not called(c, "anotar") and "arroz" in norm(r[-1])},
    {"nome": "lista: o que tem", "antes": lista_com("detergente", "pão de queijo", "café"),
     "falas": ["O que tem na minha lista de compras?"],
     "ok": lambda c, r: called(c, "lista", acao="ver") and "detergente" in norm(r[-1]) and "queijo" in norm(r[-1])},
    {"nome": "lista: tirar o que comprou", "antes": lista_com("detergente", "pão de queijo", "café"),
     "falas": ["Já comprei o café, pode tirar da lista"],
     "ok": lambda c, r: called(c, "lista", acao="tirar", itens="cafe")
                        and "cafe" not in norm(lista({"acao": "ver"})) and "detergente" in norm(lista({"acao": "ver"}))},
    {"nome": "volume duas vezes",
     "falas": ["Aumenta o volume", "Aumenta mais um pouco"],
     "ok": lambda c, r: sum(n == "midia" for n, _ in c) >= 2},
]


def run(only: str = "") -> list[dict]:
    a = jv.Assistant()
    a.settings.update({"weather_geo": {}, "weather_city": "", "actions_enabled": True, "think": "auto",
                       "model": "", "length": "curta", "muted": True})
    a.update_setting = lambda k, v: a.settings.__setitem__(k, v)  # nunca grava no ajustes.json de verdade
    import oj_compat

    a.default_model = oj_compat.load_config().intelligence.default_model or a.default_model
    calls: list = []

    def handle(name, args, source="voz"):
        args = dict(args or {})
        calls.append((name, args))
        fn = REPLIES.get(name)
        return {"say": fn(args) if fn else f"A ferramenta {name} nao existe. Use so as ferramentas da lista."}

    a.actions.handle = handle

    class Count(logging.Handler):
        n = 0

        def emit(self, record):
            # o aviso de limite da nuvem nao e trava do Donnie (so atrasa); nao conta como "sujo"
            if record.levelno >= logging.WARNING and record.name.startswith("jarvis_voz") and record.name != "jarvis_voz.nuvem":
                Count.n += 1
                Count.last.append(record.getMessage()[:160])

    Count.last = []
    logging.getLogger().addHandler(Count())
    logging.getLogger().setLevel(logging.WARNING)
    results = []
    for sc in SCENARIOS:
        if only and only not in sc["nome"]:
            continue
        a.brain.clear()
        calls.clear()
        answers, t0, err = [], time.monotonic(), ""
        Count.n, Count.last = 0, []
        if sc.get("antes"):
            sc["antes"]()
        try:
            for fala in sc["falas"]:
                a._speaker = None
                answers.append(a._ask(fala))
        except Exception as e:
            err = f"{type(e).__name__}: {e}"
        ok = not err and bool(sc["ok"](calls, answers)) and no_loops(calls) and not (sc.get("limpo") and Count.n)
        results.append({"nome": sc["nome"], "ok": ok, "erro": err, "segundos": round(time.monotonic() - t0, 1),
                        "chamadas": [f"{n}({', '.join(f'{k}={v!r}' for k, v in a_.items())})" for n, a_ in calls],
                        "respostas": answers, "avisos": list(Count.last)})
    return results


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    only = next((x for x in sys.argv[1:] if not x.startswith("--")), "")
    try:
        res = run(only)
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    if "--json" in sys.argv:
        print(json.dumps(res, ensure_ascii=False))
    else:
        for r in res:
            print(("PASSOU " if r["ok"] else "FALHOU ") + f"{r['nome']} ({r['segundos']} s)")
            if not r["ok"]:
                print("   chamadas:", "; ".join(r["chamadas"]) or "nenhuma")
                print("   respostas:", " | ".join(x[:140] for x in r["respostas"]))
                if r["avisos"]:
                    print("   travas:", " | ".join(r["avisos"]))
                if r["erro"]:
                    print("   erro:", r["erro"])
        print(f"\n{sum(r['ok'] for r in res)}/{len(res)} passaram")
    sys.exit(0 if all(r["ok"] for r in res) else 1)
