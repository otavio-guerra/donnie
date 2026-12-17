"""Ler o copiado, o tempo e a agenda."""

from __future__ import annotations

from acoes_base import *  # noqa: F401,F403 (mesmos nomes de antes da divisao)


class LeituraMixin:
    """Parte da classe Actions (metodos movidos sem alteracao)."""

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
