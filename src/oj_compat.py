"""Camada de compatibilidade: o que o assistente usava do OpenJarvis, sem precisar dele instalado.

Instalar o OpenJarvis completo exige compilador C++ e Rust (varios GB). O assistente so usa:
  - tocar um WAV            -> play_wav
  - ler o config.toml       -> load_config (modelo padrao e ajustes de fala)
  - voz da ElevenLabs       -> get_tts_backend / voice_preferences
Aqui esta tudo isso com dependencias leves (sounddevice, soundfile, numpy). O config.toml do
OpenJarvis continua sendo lido do mesmo lugar (OPENJARVIS_HOME), entao as duas instalacoes convivem.
"""

from __future__ import annotations

import io
import json
import os
import struct
import tomllib
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path


# ---------------------------------------------------------------- audio
def play_wav(audio: bytes, sample_rate: int = 24000) -> None:
    import numpy as np
    import sounddevice as sd
    import soundfile as sf

    try:
        data, sr = sf.read(io.BytesIO(audio), dtype="float32")
    except Exception:  # PCM cru
        n = len(audio) // 2
        data = np.array(struct.unpack(f"{n}h", audio[: n * 2]), dtype="float32") / 32768.0
        sr = sample_rate
    sd.play(data, sr)
    sd.wait()


# ---------------------------------------------------------------- configuracao
@dataclass
class _Intel:
    default_model: str = "qwen3:4b-instruct-2507-q4_K_M"


@dataclass
class _Speech:
    model: str = "base"
    language: str = "pt"
    tts_backend: str = "elevenlabs"
    voice_id: str = ""
    voice_speed: float = 1.0


@dataclass
class Config:
    intelligence: _Intel = field(default_factory=_Intel)
    speech: _Speech = field(default_factory=_Speech)


def data_dir() -> Path:
    """Pasta de dados: OPENJARVIS_HOME (instalacao junto do OpenJarvis) ou JARVIS_HOME."""
    p = os.environ.get("OPENJARVIS_HOME") or os.environ.get("JARVIS_HOME")
    return Path(p) if p else Path(__file__).resolve().parent.parent / "dados"


def load_config() -> Config:
    cfg = Config()
    path = data_dir() / "config.toml"
    if path.exists():
        try:
            raw = tomllib.loads(path.read_text(encoding="utf-8"))
            intel = raw.get("intelligence") or {}
            sp = raw.get("speech") or {}
            cfg.intelligence.default_model = intel.get("default_model") or cfg.intelligence.default_model
            for k in ("model", "language", "tts_backend", "voice_id"):
                if sp.get(k):
                    setattr(cfg.speech, k, sp[k])
            if sp.get("voice_speed"):
                cfg.speech.voice_speed = float(sp["voice_speed"])
        except Exception:
            pass
    return cfg


def voice_preferences(cfg: Config) -> tuple[str, str, float]:
    return cfg.speech.tts_backend or "elevenlabs", cfg.speech.voice_id or "", float(cfg.speech.voice_speed or 1.0)


# ---------------------------------------------------------------- ElevenLabs
_EL_DEFAULT_VOICE = "JBFqnCBsd6RMkjVDRZzb"  # "George" (voz padrao, funciona no plano gratis)


@dataclass
class _TTSResult:
    audio: bytes
    sample_rate: int


class ElevenLabsTTS:
    backend_id = "elevenlabs"

    # flash v2.5: o modelo de menor latencia da ElevenLabs (fala portugues e gasta metade dos creditos)
    def __init__(self, api_key: str, model: str = "eleven_flash_v2_5") -> None:
        self._key = api_key.strip()
        self._model = os.environ.get("ELEVENLABS_MODEL", model)

    def _request(self, text: str, voice_id: str, speed: float, stream: bool) -> urllib.request.Request:
        voice = voice_id or os.environ.get("ELEVENLABS_VOICE_ID") or _EL_DEFAULT_VOICE
        data = {"text": text, "model_id": self._model, "voice_settings": {"speed": max(0.7, min(1.2, float(speed)))}}
        if "v2_5" in self._model:
            data["language_code"] = os.environ.get("ELEVENLABS_LANGUAGE", "pt")
        path = "/stream" if stream else ""
        return urllib.request.Request(
            f"https://api.elevenlabs.io/v1/text-to-speech/{voice}{path}?output_format=pcm_24000"
            + ("&optimize_streaming_latency=3" if stream else ""), data=json.dumps(data).encode(),
            headers={"xi-api-key": self._key, "Content-Type": "application/json", "Accept": "audio/pcm"})

    def stream(self, text: str, voice_id: str = "", speed: float = 1.0):
        """PCM 16 bits 24 kHz em pedacos, conforme chega: a fala comeca antes de a frase inteira ficar pronta."""
        try:
            r = urllib.request.urlopen(self._request(text, voice_id, speed, True), timeout=20)
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"ElevenLabs request failed (HTTP {e.code})") from None
        with r:
            while True:
                chunk = r.read1(9600) if hasattr(r, "read1") else r.read(9600)
                if not chunk:
                    break
                yield chunk

    def synthesize(self, text: str, voice_id: str = "", speed: float = 1.0, output_format: str = "wav") -> _TTSResult:
        req = self._request(text, voice_id, speed, False)
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                pcm = r.read()
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"ElevenLabs request failed (HTTP {e.code})") from None
        return _TTSResult(_pcm_to_wav(pcm, 24000), 24000)


def _pcm_to_wav(pcm: bytes, sr: int) -> bytes:
    import wave

    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm)
    return buf.getvalue()


def get_tts_backend(preferred: str = "elevenlabs"):
    key = os.environ.get("ELEVENLABS_API_KEY", "")
    if preferred in ("elevenlabs", "", None) and key:
        return ElevenLabsTTS(key)
    return None  # sem chave: o motor usa a voz do Windows


def load_env_file(path: Path) -> int:
    """Carrega KEY=VALOR de um .env.local para o ambiente (nunca imprime os valores)."""
    n = 0
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                k, v = k.strip(), v.strip().strip('"').strip("'")
                if k and k not in os.environ:
                    os.environ[k] = v
                    n += 1
    return n
