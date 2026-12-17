"""Escuta do Donnie: detectar voz, saber quando voce terminou de falar e transcrever. Tudo na CPU.

  Silero VAD     probabilidade de voz a cada 32 ms (no lugar do volume do microfone)
  Smart Turn v3  "ele terminou ou so pausou?" olhando o jeito que a frase acaba (pipecat-ai/smart-turn)
  Parakeet v3    reconhecimento de fala multilingue da NVIDIA via ONNX (istupakov/onnx-asr);
                 ~0,5 s para 6 s de fala num Ryzen 5 3600, contra ~2,2 s do Whisper small

Mesma receita dos assistentes de voz de referencia (huggingface/speech-to-speech, GLaDOS, Pipecat).
"""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path

import numpy as np

log = logging.getLogger("jarvis_voz.escuta")
SR = 16000
BLOCK = 512  # 32 ms: o tamanho que o Silero espera
MODELS = Path(os.environ.get("OPENJARVIS_HOME", r"E:\OpenJarvis")) / "modelos"


def _session(path: Path, threads: int = 1):
    import onnxruntime as ort

    so = ort.SessionOptions()
    so.intra_op_num_threads = threads
    so.inter_op_num_threads = 1
    so.log_severity_level = 4
    return ort.InferenceSession(str(path), sess_options=so, providers=["CPUExecutionProvider"])


class StreamVAD:
    """Silero VAD em tempo real: um bloco de 512 amostras por vez, guardando o estado."""

    def __init__(self) -> None:
        import faster_whisper

        path = Path(faster_whisper.__file__).parent / "assets" / "silero_vad_v6.onnx"
        self.s = _session(path)
        self.reset()

    def reset(self) -> None:
        self.h = np.zeros((1, 1, 128), np.float32)
        self.c = np.zeros((1, 1, 128), np.float32)
        self.ctx = np.zeros(64, np.float32)

    def __call__(self, block: np.ndarray) -> float:
        x = np.concatenate([self.ctx, block.astype(np.float32)])[None, :]
        out, self.h, self.c = self.s.run(None, {"input": x, "h": self.h, "c": self.c})
        self.ctx = block[-64:].astype(np.float32)
        return float(np.asarray(out).reshape(-1)[0])


class TurnDetector:
    """Smart Turn v3: probabilidade (0..1) de a frase ter terminado, pelos ultimos 8 s de audio."""

    def __init__(self) -> None:
        from faster_whisper.feature_extractor import FeatureExtractor

        self.s = _session(MODELS / "smart-turn" / "smart-turn-v3.0.onnx")
        self.fe = FeatureExtractor(feature_size=80)

    def __call__(self, audio: np.ndarray) -> float:
        a = audio[-8 * SR:].astype(np.float32)
        a = (a - a.mean()) / np.sqrt(a.var() + 1e-7)  # mesmo do WhisperFeatureExtractor(do_normalize=True)
        a = np.pad(a, (0, 8 * SR - len(a)))
        feats = self.fe(a, padding=0)[:, :800].astype(np.float32)
        out = self.s.run(None, {"input_features": feats[None]})[0]
        p = float(np.asarray(out).reshape(-1)[0])
        return p if 0.0 <= p <= 1.0 else float(1 / (1 + np.exp(-p)))


class Parakeet:
    """Reconhecimento de fala (Parakeet TDT 0.6B v3, int8)."""

    def __init__(self, threads: int = 6) -> None:
        import onnx_asr
        import onnxruntime as ort

        so = ort.SessionOptions()
        so.intra_op_num_threads = threads
        so.log_severity_level = 4
        t0 = time.monotonic()
        self.m = onnx_asr.load_model("nemo-parakeet-tdt-0.6b-v3", str(MODELS / "parakeet-v3"),
                                     quantization="int8", sess_options=so)
        log.info("parakeet v3 carregado em %.1fs (%d threads)", time.monotonic() - t0, threads)

    def __call__(self, audio: np.ndarray) -> str:
        audio = audio.astype(np.float32)
        if len(audio) <= 18 * SR:
            return (self.m.recognize(audio) or "").strip()
        # trechos longos (reuniao): o modelo aceita ~20 s por vez
        parts = [audio[i:i + 15 * SR] for i in range(0, len(audio), 15 * SR)]
        return " ".join((self.m.recognize(p) or "").strip() for p in parts if len(p) > SR // 4).strip()


def available() -> bool:
    try:
        import onnx_asr  # noqa: F401
    except Exception:
        return False
    return (MODELS / "parakeet-v3" / "encoder-model.int8.onnx").exists()
