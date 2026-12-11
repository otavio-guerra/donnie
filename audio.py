"""Microfone (escuta com VAD) e fala progressiva do Donnie. Saiu do jarvis_voz.py sem mudar o codigo."""

from __future__ import annotations

from nucleo import *  # noqa: F401,F403 (mesmos nomes de antes da divisao)
from agente.conversa import ConversaMixin  # Speaker usa o mesmo _clean das respostas



# ---------------------------------------------------------------- microfone
class Mic:
    def __init__(self, assistant: "Assistant") -> None:
        self.a = assistant
        device = _mic_index(assistant.settings.get("mic_device", ""))
        self.stream = sd.InputStream(
            samplerate=SAMPLE_RATE, channels=1, dtype="int16", blocksize=BLOCK, device=device
        )
        self.stream.start()
        self.noise = self._calibrate()

    def close(self) -> None:
        try:
            self.stream.stop()
            self.stream.close()
        except Exception:
            pass

    @staticmethod
    def _rms(block: np.ndarray) -> float:
        return float(np.sqrt(np.mean(block.astype(np.float32) ** 2)) + 1e-9)

    def _calibrate(self) -> float:
        levels = []
        for _ in range(int(1.5 * SAMPLE_RATE / BLOCK)):
            data, _ = self.stream.read(BLOCK)
            levels.append(self._rms(data[:, 0]))
        noise = max(float(np.percentile(levels, 70)), 20.0)
        log.info("ruido de fundo=%.0f", noise)
        return noise

    @property
    def threshold(self) -> float:
        return max(self.noise * float(self.a.settings["sensitivity"]), 150.0)

    def flush(self) -> None:
        avail = self.stream.read_available
        if avail:
            self.stream.read(avail)

    # ------------------------------------------------ escuta nova: Silero VAD + Smart Turn + texto parcial
    def _vad_ready(self) -> bool:
        if getattr(self, "_vad", None) is None and not getattr(self, "_vad_failed", False):
            try:
                import escuta

                self._vad = escuta.StreamVAD()
                self._turn = escuta.TurnDetector()
            except Exception:
                log.exception("Silero/Smart Turn indisponiveis; usando o volume do microfone")
                self._vad_failed = True
        return getattr(self, "_vad", None) is not None

    @property
    def vad_threshold(self) -> float:
        # sensibilidade 1.5 (muito sensivel) .. 8 (pouco) -> limiar de voz 0.30 .. 0.70
        s = float(self.a.settings.get("sensitivity", 3.0))
        return min(0.7, max(0.3, 0.3 + (s - 1.5) / 6.5 * 0.4))

    def next_utterance(self, timeout: float | None = None,
                       on_start: Callable[[], None] | None = None, max_s: float | None = None) -> np.ndarray | None:
        """Espera uma fala completa. Voce pode pausar no meio: ele so encerra quando a frase parece acabada.
        max_s: corta trechos longos (som de fundo continuo, como uma live tocando) para o nome nao se perder."""
        if not self._vad_ready():
            return self._next_utterance_rms(timeout, on_start)
        vad, turn = self._vad, self._turn
        vad.reset()
        pre = deque(maxlen=int(PRE_ROLL_S * SAMPLE_RATE / BLOCK))
        frames: list[np.ndarray] = []
        speaking, voiced, silent, hot = False, 0, 0, 0
        checked_at = -1
        self.spec = None  # (audio, texto) transcrito durante a pausa: reaproveitado no final
        thr = self.vad_threshold
        blk = BLOCK / SAMPLE_RATE
        start = time.monotonic()
        while True:
            if self.a.should_stop() or self.a._reload_mic or self.a._reload_whisper:
                return None
            data, _ = self.stream.read(BLOCK)
            block = data[:, 0].astype(np.float32) / 32768.0
            if self.a.settings["muted"] and not self.a.force_listen.is_set():
                self.a.level = 0.0
                speaking, frames, silent, hot = False, [], 0, 0
                pre.clear()
                if timeout is not None and time.monotonic() - start > timeout:
                    return None
                continue
            p = vad(block)
            self.a.level = min(1.0, max(p, self._rms(data[:, 0]) / (self.threshold * 2.5)) if p > 0.2 else 0.0)
            if not speaking:
                pre.append(block)
                hot = hot + 1 if p > thr else 0
                if hot >= 2:  # 64 ms de voz de verdade (nao estalo, nao teclado)
                    speaking, frames, silent, voiced = True, list(pre), 0, hot
                    if on_start:
                        on_start()
                elif timeout is not None and time.monotonic() - start > timeout:
                    return None
                continue
            frames.append(block)
            if p > thr - 0.15:
                silent, voiced = 0, voiced + 1
                checked_at = -1
                self.spec = None
                if len(frames) * blk >= (max_s or MAX_UTTER_S):  # fala sem pausa nenhuma: entrega mesmo assim
                    return np.concatenate(frames)
                continue
            silent += 1
            pause = silent * blk
            too_long = len(frames) * blk >= (max_s or MAX_UTTER_S)
            if voiced * blk < MIN_UTTER_S and pause > 0.5:  # so um barulho curto
                speaking, frames, silent, hot, voiced = False, [], 0, 0, 0
                pre.clear()
                vad.reset()
                continue
            patience = float(self.a.settings.get("turn_patience", MAX_PAUSE_S))
            if pause >= TURN_CHECK_S and checked_at < 0 or too_long:
                checked_at = silent
                audio = np.concatenate(frames)
                done_p = turn(audio)
                text = self.a._stt_text(audio)  # especulativo: se voce nao voltar a falar, ja e o texto final
                self.spec = (audio, text)
                dangling = bool(DANGLING_RE.search(normalize(text))) if text else not text
                # so encerra rapido com bastante certeza; na duvida espera (cortar voce e pior que 1 s a mais)
                self._wait = (patience + 0.6) if dangling else (0 if done_p >= 0.75 else patience)
                self._recheck = not dangling and 0.3 <= done_p < 0.75
                log.info("pausa: fim=%.2f pendurada=%s -> %s", done_p, dangling,
                         "encerra" if not self._wait else f"espera ate {self._wait:.1f}s")
                if not self._wait or too_long:
                    return audio
            elif checked_at >= 0 and self._recheck and pause >= TURN_CHECK_S + 0.4:
                self._recheck = False  # meio da espera: reavalia com mais silencio no fim
                if turn(np.concatenate(frames)) >= 0.5:
                    return self.spec[0] if self.spec else np.concatenate(frames)
            elif checked_at >= 0 and pause >= self._wait:
                return self.spec[0] if self.spec else np.concatenate(frames)  # so silencio depois: reaproveita

    def _next_utterance_rms(self, timeout: float | None = None,
                            on_start: Callable[[], None] | None = None) -> np.ndarray | None:
        pre = deque(maxlen=int(PRE_ROLL_S * SAMPLE_RATE / BLOCK))
        frames: list[np.ndarray] = []
        speaking = False
        silent = 0
        end_blocks = int(SILENCE_END_S * SAMPLE_RATE / BLOCK)
        max_blocks = int(MAX_UTTER_S * SAMPLE_RATE / BLOCK)
        start = time.monotonic()
        while True:
            if self.a.should_stop() or self.a._reload_mic or self.a._reload_whisper:
                return None
            data, _ = self.stream.read(BLOCK)
            block = data[:, 0]
            if self.a.settings["muted"] and not self.a.force_listen.is_set():
                self.a.level = 0.0
                speaking, frames, silent = False, [], 0
                pre.clear()
                if timeout is not None and time.monotonic() - start > timeout:
                    return None
                continue
            rms = self._rms(block)
            thr = self.threshold
            self.a.level = min(rms / (thr * 2.5), 1.0)
            loud = rms > thr
            if not speaking:
                pre.append(block)
                if loud:
                    speaking = True
                    frames = list(pre)
                    silent = 0
                    if on_start:
                        on_start()
                elif timeout is not None and time.monotonic() - start > timeout:
                    return None
                continue
            frames.append(block)
            silent = 0 if loud else silent + 1
            if silent >= end_blocks or len(frames) >= max_blocks:
                audio = np.concatenate(frames).astype(np.float32) / 32768.0
                if len(audio) / SAMPLE_RATE < MIN_UTTER_S:
                    speaking, frames, silent = False, [], 0
                    pre.clear()
                    continue
                return audio


# ---------------------------------------------------------------- fala progressiva
class Speaker:
    """Fala a primeira frase assim que o modelo a escreve; o resto vai junto quando ele termina.
    Frases que afirmam uma acao ficam presas (gate) ate alguma ferramenta rodar de verdade."""

    def __init__(self, assistant: "Assistant") -> None:
        self.a = assistant
        assistant._interrupt = False  # uma interrupcao antiga nao pode calar a resposta nova
        self.buf = ""
        self.first = True
        self.spoken: list[str] = []
        self.held: list[str] = []
        self.gate: Callable[[str], bool] = lambda s: True
        self.q: queue.Queue = queue.Queue()
        self.t = threading.Thread(target=self._run, name="fala", daemon=True)
        self.t.start()

    def feed(self, delta: str) -> None:
        self.buf += delta
        if self.first:  # primeira frase: sai na hora (o resto espera para nao picotar a voz)
            m = re.match(r"\s*(.{8,}?[.!?…])\s", self.buf, re.S)
            if m:
                self._emit(m.group(1))
                self.buf = self.buf[m.end():]
                self.first = False

    def say(self, text: str) -> None:
        self.flush()
        self._emit(text, force=True)

    def say_if_silent(self, text: str) -> None:
        """Fim da resposta: fala o que sobrou no buffer; se nada saiu no streaming, fala a resposta final."""
        self.flush()
        if not self.spoken:
            self._emit(text, force=True)

    def flush(self) -> None:
        if self.buf.strip():
            self._emit(self.buf)
        self.buf = ""

    def _emit(self, text: str, force: bool = False) -> None:
        s = ConversaMixin._clean(text)
        if not s:
            return
        if not force and not self.gate(s):
            self.held.append(s)
            return
        self.spoken.append(s)
        self.q.put(s)

    def release_held(self) -> None:
        held, self.held = self.held, []
        for s in held:
            self.spoken.append(s)
            self.q.put(s)

    def drop_held(self) -> None:
        self.held = []
        self.buf = ""

    def _run(self) -> None:
        while True:
            s = self.q.get()
            if s is None:
                return
            if getattr(self.a, "_interrupt", False):
                continue
            try:
                self.a._set_state(FALANDO)
                self.a._say(s)
            except Exception as e:
                log.exception("falha na voz")
                self.a.events.add("erro", "Não consegui falar a resposta", str(e))

    def finish(self) -> None:
        self.flush()
        self.q.put(None)
        self.t.join(timeout=120)
