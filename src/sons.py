"""Sons do Donnie, sintetizados localmente (nada baixado, sem direitos autorais).

Pacotes:
  vidro    sinos cristalinos (parciais inarmonicas de sino + cauda curta)
  suave    pops abafados, quase so uma "presenca"
  digital  blips limpos e curtos
  nenhum   silencio

Eventos:
  ativou    ouviu o nome / comecou a ouvir
  fim       terminou de ouvir (vai pensar)
  pronto    ligou e esta pronto
  erro      algo falhou
  lembrete  lembrete/timer (fase 4)
  modo_on   entrou num modo (fase 2)
  modo_off  saiu de um modo
  feito     acao concluida

Os WAVs sao gerados uma vez por (pacote, evento, volume) e guardados em sons/cache.
Tocam com winsound em modo assincrono (nao disputa o audio da voz do Donnie).
"""

from __future__ import annotations

import io
import threading
import wave
from pathlib import Path

import numpy as np

SR = 44100
HERE = Path(__file__).resolve().parent.parent
CACHE = HERE / "sons" / "cache"

PACKS = {
    "vidro": "Vidro",
    "suave": "Suave",
    "digital": "Digital",
    "nenhum": "Nenhum",
}
EVENTS = ("ativou", "fim", "pronto", "erro", "lembrete", "modo_on", "modo_off", "feito")

_lock = threading.Lock()


def _env(n: int, attack: float, decay: float) -> np.ndarray:
    t = np.arange(n) / SR
    a = np.clip(t / max(attack, 1e-4), 0, 1)
    a = a * a * (3 - 2 * a)
    return a * np.exp(-t / max(decay, 1e-4))


def _bell(f: float, dur: float = 0.9, bright: float = 1.0) -> np.ndarray:
    """Sino de vidro: parciais inarmonicas com decaimentos diferentes."""
    n = int(SR * dur)
    t = np.arange(n) / SR
    out = np.zeros(n)
    for ratio, amp, dec in ((1.0, 1.0, 0.42), (2.756, 0.32 * bright, 0.18), (5.404, 0.12 * bright, 0.08),
                            (8.933, 0.05 * bright, 0.04)):
        out += amp * np.sin(2 * np.pi * f * ratio * t) * np.exp(-t / dec)
    return out * _env(n, 0.004, 10)


def _pop(f: float, dur: float = 0.16) -> np.ndarray:
    """Pop abafado: senoide com o tom caindo rapido."""
    n = int(SR * dur)
    t = np.arange(n) / SR
    freq = f * (1 + 0.6 * np.exp(-t / 0.012))
    phase = 2 * np.pi * np.cumsum(freq) / SR
    return np.sin(phase) * _env(n, 0.002, 0.045)


def _blip(f: float, dur: float = 0.09) -> np.ndarray:
    """Blip digital: quadrada suavizada (saturacao leve) bem curta."""
    n = int(SR * dur)
    t = np.arange(n) / SR
    s = np.tanh(2.2 * np.sin(2 * np.pi * f * t)) * 0.6
    return s * _env(n, 0.002, 0.03)


def _seq(parts: list[tuple[float, np.ndarray]], total: float) -> np.ndarray:
    out = np.zeros(int(SR * total))
    for start, sig in parts:
        i = int(SR * start)
        j = min(i + len(sig), len(out))
        out[i:j] += sig[: j - i]
    return out


def _reverb(x: np.ndarray, amount: float = 0.22) -> np.ndarray:
    """Cauda curta (alguns ecos difusos) para dar 'ar' ao som."""
    out = x.copy()
    for delay, gain in ((0.029, 0.5), (0.047, 0.38), (0.071, 0.27), (0.097, 0.18), (0.131, 0.11)):
        d = int(SR * delay)
        out[d:] += x[:-d] * gain * amount
    return out


def _design(pack: str, event: str) -> np.ndarray:
    # notas (Hz): E5 659, G#5 831, A5 880, B5 988, C#6 1109, E6 1319, A4 440, E4 330
    if pack == "vidro":
        seqs = {
            "ativou": [(0.0, _bell(1319, 0.7) * 0.8), (0.07, _bell(1976, 0.8) * 0.55)],
            "fim": [(0.0, _bell(1109, 0.6, 0.6) * 0.55)],
            "pronto": [(0.0, _bell(988, 0.9)), (0.09, _bell(1319, 0.9) * 0.7), (0.18, _bell(1976, 1.0) * 0.45)],
            "erro": [(0.0, _bell(523, 0.6, 0.4) * 0.7), (0.13, _bell(440, 0.7, 0.4) * 0.6)],
            "lembrete": [(0.0, _bell(1319, 0.8)), (0.16, _bell(1319, 0.8) * 0.8), (0.32, _bell(1760, 1.0) * 0.7)],
            "modo_on": [(0.0, _bell(880, 0.7) * 0.7), (0.08, _bell(1109, 0.7) * 0.6), (0.16, _bell(1319, 0.9) * 0.6)],
            "modo_off": [(0.0, _bell(1319, 0.7) * 0.6), (0.08, _bell(1109, 0.7) * 0.55), (0.16, _bell(880, 0.9) * 0.5)],
            "feito": [(0.0, _bell(1568, 0.6) * 0.6), (0.06, _bell(2093, 0.7) * 0.4)],
        }
        x = _seq(seqs[event], 1.4)
        return _reverb(x, 0.3)
    if pack == "suave":
        seqs = {
            "ativou": [(0.0, _pop(620)), (0.06, _pop(830) * 0.8)],
            "fim": [(0.0, _pop(520) * 0.8)],
            "pronto": [(0.0, _pop(520)), (0.07, _pop(700) * 0.8), (0.14, _pop(930) * 0.7)],
            "erro": [(0.0, _pop(300)), (0.1, _pop(240) * 0.9)],
            "lembrete": [(0.0, _pop(830)), (0.12, _pop(830)), (0.24, _pop(1100) * 0.9)],
            "modo_on": [(0.0, _pop(500)), (0.07, _pop(750))],
            "modo_off": [(0.0, _pop(750)), (0.07, _pop(500))],
            "feito": [(0.0, _pop(900) * 0.8)],
        }
        return _reverb(_seq(seqs[event], 0.6), 0.15)
    if pack == "digital":
        seqs = {
            "ativou": [(0.0, _blip(1200)), (0.06, _blip(1800) * 0.8)],
            "fim": [(0.0, _blip(900) * 0.8)],
            "pronto": [(0.0, _blip(800)), (0.07, _blip(1200)), (0.14, _blip(1600))],
            "erro": [(0.0, _blip(320, 0.14)), (0.16, _blip(260, 0.14))],
            "lembrete": [(0.0, _blip(1400)), (0.1, _blip(1400)), (0.2, _blip(1900))],
            "modo_on": [(0.0, _blip(900)), (0.06, _blip(1350))],
            "modo_off": [(0.0, _blip(1350)), (0.06, _blip(900))],
            "feito": [(0.0, _blip(1600) * 0.8)],
        }
        return _seq(seqs[event], 0.5)
    return np.zeros(int(SR * 0.05))


def _to_wav(x: np.ndarray, volume: float) -> bytes:
    peak = float(np.max(np.abs(x))) or 1.0
    x = x / peak * 0.85 * max(0.0, min(volume, 1.0))
    fade = int(SR * 0.02)
    if len(x) > fade:
        x[-fade:] *= np.linspace(1, 0, fade)
    pcm = (x * 32767).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


def sound_file(pack: str, event: str, volume: float) -> Path | None:
    if pack not in PACKS or pack == "nenhum" or event not in EVENTS or volume <= 0:
        return None
    vol = round(float(volume), 2)
    path = CACHE / f"{pack}_{event}_{int(vol * 100)}.wav"
    with _lock:
        if not path.exists():
            CACHE.mkdir(parents=True, exist_ok=True)
            path.write_bytes(_to_wav(_design(pack, event), vol))
    return path


def play(pack: str, event: str, volume: float = 0.6) -> None:
    """Toca sem bloquear. Nunca levanta erro (som e enfeite, nao pode derrubar nada)."""
    try:
        import winsound

        path = sound_file(pack, event, volume)
        if path:
            winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
    except Exception:
        pass
