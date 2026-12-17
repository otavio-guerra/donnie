"""Alarme de verdade: toca repetindo, com volume subindo, ate o usuario mandar parar.

Parar: falar "para", "desliga", "ja acordei"... (sem precisar do nome enquanto toca), o botao do painel.
Soneca: "soneca", "mais 10 minutos", "me deixa dormir" (padrao 5 min).
Toca mesmo nos modos silenciosos (reuniao, aula, jogo, foco); para sozinho depois de RING_MAX_S e avisa no Feed.
O som e sintetizado aqui (nada baixado) e toca com winsound numa thread propria.
"""

from __future__ import annotations

import io
import logging
import re
import threading
import time
import wave

import numpy as np

log = logging.getLogger("jarvis_voz.alarme")

SR = 22050
RING_MAX_S = 10 * 60
SNOOZE_DEFAULT = 5
# depois do normalize (sem acento, minusculo)
SNOOZE_RE = re.compile(r"\b(soneca|adia\w*|mais (um|uns|uma|\d+|cinco|dez|quinze|vinte|trinta) ?(minutinho|minuto)s?|"
                       r"daqui a pouco|me deixa dormir|deixa eu dormir|so mais um pouco|mais um pouco)\b")
STOP_RE = re.compile(r"\b(para|pare|parar|pode parar|chega|desliga\w*|desativa\w*|silencio|cala a boca|"
                     r"ja acordei|acordei|to acordad\w*|estou acordad\w*|levantei|ja levantei|ok|beleza|valeu|"
                     r"obrigad\w*|ta bom|tudo bem|entendi|ja vou|chega de alarme)\b")
_MIN_WORDS = {"um": 1, "uma": 1, "uns": 2, "cinco": 5, "dez": 10, "quinze": 15, "vinte": 20, "trinta": 30}


def snooze_minutes(said: str) -> int:
    m = re.search(r"\b(\d+|um|uma|uns|cinco|dez|quinze|vinte|trinta) ?(minutinho|minuto)s?\b", said)
    if not m:
        return SNOOZE_DEFAULT
    n = int(m.group(1)) if m.group(1).isdigit() else _MIN_WORDS[m.group(1)]
    return max(1, min(n, 60))


def command(said: str) -> tuple[str, int] | None:
    """('soneca', minutos), ('parar', 0) ou None. `said` ja normalizado."""
    if SNOOZE_RE.search(said):
        return "soneca", snooze_minutes(said)
    if STOP_RE.search(said):
        return "parar", 0
    return None


def _cycle(level: float) -> bytes:
    """Um ciclo de ~1,6 s: quatro bipes duplos e um respiro (o respiro deixa o microfone ouvir 'para')."""
    t = np.arange(int(SR * 0.11)) / SR
    env = np.minimum(1, t / 0.006) * np.minimum(1, (t[-1] - t) / 0.02 + 1e-9)
    beep = (np.sin(2 * np.pi * 988 * t) * 0.7 + np.sin(2 * np.pi * 1976 * t) * 0.3) * env
    out = np.zeros(int(SR * 1.6))
    for k in range(4):
        i = int(SR * k * 0.16)
        out[i:i + len(beep)] += beep
    pcm = (out / (np.max(np.abs(out)) or 1) * 0.9 * level * 32767).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


class Alarm:
    """Um alarme tocando por vez. `hold()` pausa o som (ex.: enquanto o Donnie fala ou ouve)."""

    def __init__(self, on_end=None, hold=None, start_level: float = 0.35, ramp_s: float = 60.0) -> None:
        self.on_end = on_end  # on_end(label, motivo) motivo: parado | soneca | sem_resposta
        self.hold = hold or (lambda: False)
        self.start_level, self.ramp_s = start_level, ramp_s
        self.label = ""
        self.since = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._cache: dict[int, bytes] = {}
        self._lock = threading.Lock()

    @property
    def ringing(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self._stop.is_set()

    def status(self) -> dict | None:
        return {"label": self.label, "since": self.since} if self.ringing else None

    def ring(self, label: str) -> bool:
        with self._lock:
            if self.ringing:
                log.info("alarme ja tocando; ignorei %r", label)
                return False
            self.label, self.since = label, time.time()
            self._stop = threading.Event()
            self._thread = threading.Thread(target=self._run, args=(self._stop,), name="alarme", daemon=True)
            self._thread.start()
            return True

    def stop(self, reason: str = "parado") -> str | None:
        """Para o som. Devolve o rotulo do alarme que tocava (ou None se nao tocava nada)."""
        with self._lock:
            if not self.ringing:
                return None
            self._stop.set()
            label = self.label
        try:
            import winsound

            winsound.PlaySound(None, winsound.SND_PURGE)
        except Exception:
            pass
        if self.on_end:
            try:
                self.on_end(label, reason)
            except Exception:
                log.exception("on_end do alarme")
        return label

    def _sound(self, level: float) -> bytes:
        key = int(level * 10)
        if key not in self._cache:
            self._cache[key] = _cycle(key / 10)
        return self._cache[key]

    def _run(self, stop: threading.Event) -> None:
        import winsound

        start = time.time()
        while not stop.is_set():
            elapsed = time.time() - start
            if elapsed > RING_MAX_S:
                threading.Thread(target=self.stop, args=("sem_resposta",), daemon=True).start()
                return
            if self.hold():
                stop.wait(0.3)
                continue
            level = min(1.0, self.start_level + (1 - self.start_level) * elapsed / self.ramp_s)
            try:
                winsound.PlaySound(self._sound(level), winsound.SND_MEMORY | winsound.SND_NODEFAULT)
            except Exception:
                log.exception("som do alarme")
                stop.wait(1.6)
