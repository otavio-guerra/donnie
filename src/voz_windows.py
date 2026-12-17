"""Voz do proprio Windows (SAPI): funciona offline, sem chave e sem instalar nada.

Usada quando nao ha chave da ElevenLabs (ou quando o usuario escolhe). Gera um WAV
com System.Speech via PowerShell e devolve os bytes; quem toca e o motor de voz.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile

_FLAGS = 0x08000000  # sem janela de console


def voices() -> list[dict]:
    ps = ("Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
          "$s.GetInstalledVoices() | Where-Object Enabled | ForEach-Object { [pscustomobject]@{name=$_.VoiceInfo.Name; "
          "culture=$_.VoiceInfo.Culture.Name; gender=[string]$_.VoiceInfo.Gender} } | ConvertTo-Json -Compress")
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                        "[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + ps],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, creationflags=_FLAGS)
    try:
        data = json.loads(r.stdout or "[]")
    except Exception:
        return []
    return data if isinstance(data, list) else [data]


def pick_voice(preferred: str = "") -> str:
    vs = voices()
    names = [v["name"] for v in vs]
    if preferred in names:
        return preferred
    pt = [v["name"] for v in vs if str(v.get("culture", "")).lower().startswith("pt")]
    return (pt or names or [""])[0]


def synthesize(text: str, voice: str = "", speed: float = 1.0) -> bytes:
    """Texto -> WAV (bytes). speed 0.7 a 1.2 vira Rate -3 a 2 do SAPI."""
    rate = max(-10, min(10, round((float(speed) - 1.0) * 10)))
    fd, path = tempfile.mkstemp(suffix=".wav", prefix="jarvis_voz_")
    os.close(fd)
    txt_fd, txt_path = tempfile.mkstemp(suffix=".txt", prefix="jarvis_txt_")
    with os.fdopen(txt_fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    try:
        ps = ("Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
              + (f"$s.SelectVoice('{voice.replace(chr(39), '')}'); " if voice else "")
              + f"$s.Rate = {rate}; $s.SetOutputToWaveFile('{path}'); "
              f"$s.Speak([IO.File]::ReadAllText('{txt_path}', [Text.Encoding]::UTF8)); $s.Dispose()")
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                       capture_output=True, timeout=60, creationflags=_FLAGS)
        with open(path, "rb") as fh:
            return fh.read()
    finally:
        for p in (path, txt_path):
            try:
                os.remove(p)
            except OSError:
                pass
