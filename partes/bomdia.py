"""Bom dia, o que aconteceu e vigias (volta ao PC, tela cheia)."""

from __future__ import annotations

from nucleo import *  # noqa: F401,F403 (mesmos nomes de antes da divisao)


class BomDiaMixin:
    """Parte da classe Assistant (metodos movidos sem alteracao)."""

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

        n, poe = 0, False
        while not self.should_stop():
            try:
                if self.settings.get("game_auto", True) and modos.mode_options(self.settings, "jogo").get("auto", True):
                    n += 1
                    if n % 5 == 1:  # a lista de processos e mais cara: confere a cada ~15 s
                        poe = modos.poe_rodando()
                    game = modos.fullscreen_game() or poe
                    if game and self.mode == "normal":
                        self.set_mode("jogo", auto=True)
                    elif not game and self.mode == "jogo" and self.mode_auto:
                        self.set_mode("normal")
            except Exception:
                log.exception("vigia de tela cheia")
            self._stop.wait(3)
