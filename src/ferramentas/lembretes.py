"""Lembretes, alarmes e rotinas (criar, listar, cancelar, disparar na hora)."""

from __future__ import annotations

from acoes_base import *  # noqa: F401,F403 (mesmos nomes de antes da divisao)


class LembretesMixin:
    """Parte da classe Actions (metodos movidos sem alteracao)."""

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

    # ------------------------------------------------ pomodoro (cada troca e um lembrete kind='pomodoro')
    POMO_RE = re.compile(r"Pomodoro: (foco|pausa) (\d+) de (\d+) \((\d+)/(\d+) min\)")

    def _pomo_next(self, fase: str, n: int, total: int, foco: int, pausa: int) -> dt.datetime:
        mins = foco if fase == "foco" else pausa
        due = dt.datetime.now() + dt.timedelta(minutes=mins)
        with self._db() as c:
            c.execute("INSERT INTO jarvis_reminders(due, text, created, kind) VALUES (?,?,?,?)",
                      (due.timestamp(), f"Pomodoro: {fase} {n} de {total} ({foco}/{pausa} min)", time.time(), "pomodoro"))
        return due

    def _do_pomodoro(self, acao: str = "iniciar", foco: float | None = None, pausa: float | None = None,
                     ciclos: float | None = None) -> str:
        with self._db() as c:
            had = c.execute("UPDATE jarvis_reminders SET cancelled=1 WHERE kind='pomodoro' AND fired=0 AND cancelled=0").rowcount
        if acao == "parar":
            self.a.events.add("acao", "Pomodoro encerrado")
            return "Pomodoro encerrado." if had else "Não tinha nenhum pomodoro rodando."
        foco, pausa = max(1, round(foco or 25)), max(1, round(pausa or 5))
        total = max(1, min(12, round(ciclos or 4)))
        self._pomo_next("foco", 1, total, foco, pausa)
        self.a.events.add("acao", f"Pomodoro: {total} blocos de {foco} min", f"Pausas de {pausa} min.")
        return (f"Pomodoro começou: {_min(foco)} de foco, depois {_min(pausa)} de pausa, {total} vez{'es' if total > 1 else ''}."
                " Eu aviso cada troca.")

    def _pomo_fired(self, text: str) -> str:
        """Fim de uma fase: agenda a proxima e devolve o que falar."""
        m = self.POMO_RE.fullmatch(text)
        if not m:
            return "Pomodoro."
        fase, n, total, foco, pausa = m.group(1), *map(int, m.groups()[1:])
        if fase == "foco" and n >= total:
            return f"Pomodoro concluído: {total} bloco{'s' if total > 1 else ''} de foco. Bom trabalho!"
        if fase == "foco":
            self._pomo_next("pausa", n, total, foco, pausa)
            return f"Fim do foco {n} de {total}. Pausa de {_min(pausa)}."
        self._pomo_next("foco", n + 1, total, foco, pausa)
        return f"Fim da pausa. Foco {n + 1} de {total}: {_min(foco)}."

    # ------------------------------------------------ habitos (agua e pausa, so com voce no PC)
    HABITOS = {"agua": "Hora de beber um copo de água.",
               "pausa": "Você está há {m} minutos no PC. Levanta, estica as pernas e descansa a vista."}

    def _do_habito(self, tipo: str, minutos: float = 0) -> str:
        if tipo not in self.HABITOS:
            return "Só sei lembrar de água e de pausa."
        m = max(0, min(240, round(minutos or 0)))
        m = max(m, 10) if m else 0
        self.a.update_setting(f"habito_{tipo}", m)
        self.__dict__.setdefault("_habit_t", {}).pop(tipo, None)  # conta de novo a partir de agora
        nome = "beber água" if tipo == "agua" else "fazer pausa"
        self.a.events.add("acao", f"Hábito: {nome}", f"A cada {m} minutos." if m else "Desligado.")
        return f"Pronto: te lembro de {nome} a cada {m} minutos enquanto você estiver no PC." if m else f"Desliguei o lembrete de {nome}."

    def _run_habits(self, now: float, idle: float | None = None) -> None:
        st = self.__dict__.setdefault("_habit_t", {})
        if idle is None:
            import bomdia

            idle = bomdia.user_idle_seconds()
        # shortcut: horario fixo 8h-22h; virar ajuste se alguem trabalhar de madrugada
        acordado = 8 <= dt.datetime.fromtimestamp(now).hour < 22
        ocupado = self.a.mode in ("reuniao", "aula", "jogo") or self.a.settings.get("muted")
        for tipo, frase in self.HABITOS.items():
            mins = int(self.a.settings.get(f"habito_{tipo}") or 0)
            if not mins:
                st.pop(tipo, None)
                continue
            last = st.setdefault(tipo, now)
            if tipo == "pausa" and idle >= 5 * 60:
                st[tipo] = now  # ficou longe do PC: isso ja foi a pausa
                continue
            if now - last < mins * 60 or idle >= 10 * 60 or not acordado or ocupado:
                continue  # longe, de noite ou em reuniao: espera (avisa quando der)
            st[tipo] = now
            texto = frase.format(m=round((now - last) / 60))
            self.a.events.add("acao", texto, source="lembrete")
            toast("Donnie", texto)
            self.a.sound("lembrete")
            self.a.say_async(texto)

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
                    if r.get("kind") == "pomodoro":  # troca de fase: fala mesmo no modo foco (foi pedido)
                        frase = self._pomo_fired(r["text"]) if now - r["due"] < 15 * 60 else "Pomodoro parado: o PC dormiu."
                        self.a.events.add("acao", frase, source="lembrete")
                        toast("Pomodoro", frase)
                        self.a.sound("lembrete")
                        if not self.a.settings.get("muted"):
                            self.a.say_async(frase)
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
                self._run_habits(now)
            except Exception:
                log.exception("lembretes")
            self.a._stop.wait(5)


def _min(n: int) -> str:
    return f"{n} minuto{'s' if n != 1 else ''}"
