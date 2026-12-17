"""Travas que corrigem a chamada do modelo pequeno (rotina, lista, notificacoes, WhatsApp)."""

from __future__ import annotations

from nucleo import *  # noqa: F401,F403 (mesmos nomes de antes da divisao)


class TravasMixin:
    """Parte da classe Assistant (metodos movidos sem alteracao)."""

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
                return [TravasMixin._chat_open(c) for c in calls]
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
