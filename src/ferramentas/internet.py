"""Internet, WhatsApp, e-mail e tela: buscar e ler."""

from __future__ import annotations

from acoes_base import *  # noqa: F401,F403 (mesmos nomes de antes da divisao)


class InternetMixin:
    """Parte da classe Actions (metodos movidos sem alteracao)."""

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
