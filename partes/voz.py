"""Fala, transcricao e conversa por voz (seguir ouvindo sem o nome)."""

from __future__ import annotations

from nucleo import *  # noqa: F401,F403 (mesmos nomes de antes da divisao)
from audio import Mic, Speaker  # noqa: E402,F401

PARAKEET_IDLE_S = 20 * 60  # sem ninguem falar por 20 min, a Parakeet sai da RAM


class VozMixin:
    """Parte da classe Assistant (metodos movidos sem alteracao)."""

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
        p = getattr(self, "parakeet", None)  # referencia local: o vigia pode soltar a Parakeet a qualquer momento
        if p is not None:
            t0 = time.monotonic()
            with self._stt_lock:
                text = p(audio)
            log.info("stt parakeet %.2fs (%.1fs de fala)", time.monotonic() - t0, len(audio) / SAMPLE_RATE)
            return text
        self._parakeet_back()
        return self._whisper_text(audio, fast=True)

    def _parakeet_back(self) -> None:
        """Parakeet solta por falta de uso: recarrega em segundo plano (~4 s); ate la o Whisper leve transcreve."""
        if not getattr(self, "_parakeet_threads", 0) or self.parakeet is not None or getattr(self, "_parakeet_loading", False):
            return
        self._parakeet_loading = True

        def run() -> None:
            try:
                import escuta
                self.parakeet = escuta.Parakeet(self._parakeet_threads)
                self._parakeet_t = time.time()
                log.info("parakeet de volta")
            except Exception:
                log.exception("recarregar a Parakeet")
            finally:
                self._parakeet_loading = False

        threading.Thread(target=run, name="parakeet-volta", daemon=True).start()

    def _parakeet_idle(self) -> None:
        """Sem ninguem falar por PARAKEET_IDLE_S, solta a Parakeet (~680 MB); ela volta na proxima fala."""
        import gc
        while not self.should_stop():
            time.sleep(30)
            if (self.parakeet is not None and self.state == AGUARDANDO
                    and time.time() - max(self.last_stt_ts, self._parakeet_t) > PARAKEET_IDLE_S):
                with self._stt_lock:
                    self.parakeet = None
                gc.collect()
                log.info("parakeet solta: ninguem falou em %d min", PARAKEET_IDLE_S // 60)

    def _transcribe(self, audio: np.ndarray, fast: bool = False) -> str:
        spec = getattr(getattr(self, "mic", None), "spec", None)
        if spec is not None and spec[0] is audio and (getattr(self, "parakeet", None) is not None or fast):
            return spec[1]  # ja transcrito durante a sua pausa: zero espera
        if getattr(self, "parakeet", None) is not None:
            self.last_stt_ts = time.time()
            return self._stt_text(audio)
        self._parakeet_back()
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
                why = self._brain_error(e)  # antes ficava vermelho e calado: agora diz o motivo e o que fazer
                self.on_event("answer", why)
                self._set_state(FALANDO)
                try:
                    self._say(why)
                except Exception:
                    log.exception("falar o erro")
                self._set_state(self._idle_state())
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
        self._parakeet_threads = 0  # 0 = Parakeet desligada (Whisper): nada para recarregar
        if self.settings.get("stt_engine", "parakeet") == "parakeet":
            try:
                import escuta

                if escuta.available():
                    self.on_event("info", "Carregando reconhecimento de voz (Parakeet)...")
                    self.parakeet = escuta.Parakeet(threads)
                    self._parakeet_threads, self._parakeet_t = threads, time.time()
                    if not getattr(self, "_parakeet_vigia", None):
                        self._parakeet_vigia = threading.Thread(target=self._parakeet_idle, name="parakeet-vigia", daemon=True)
                        self._parakeet_vigia.start()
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
