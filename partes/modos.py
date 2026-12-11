"""Modos (foco, reuniao, aula, jogo), gravacao e fala espontanea do Donnie."""

from __future__ import annotations

from nucleo import *  # noqa: F401,F403 (mesmos nomes de antes da divisao)


class ModosMixin:
    """Parte da classe Assistant (metodos movidos sem alteracao)."""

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
