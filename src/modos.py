"""Modos do Donnie: presets que mudam o que ele escuta, quando responde e o que analisa.

  normal   responde quando ouve o nome (padrao)
  foco     so responde se chamado, sem sons, sem aprendizado, respostas curtas
  reuniao  grava e transcreve microfone + audio do PC; no fim gera a ata
           (resumo, decisoes, tarefas com responsavel, plano de acao, perguntas)
  aula     grava e transcreve (audio do PC por padrao); no fim gera resumo,
           pontos-chave, conceitos e flashcards
  jogo     quase sem CPU: nao transcreve nada; fala so com o atalho Ctrl+Alt+J

Cada pessoa pode ajustar as opcoes de cada modo (ficam em ajustes.json, mode_opts).
Tudo local: a gravacao vira texto na hora (o audio nunca vai para o disco) e a ata e
gerada pelo modelo do Ollama.
"""

from __future__ import annotations

import difflib
import json
import logging
import re
import threading
import time
import urllib.request
import warnings
from collections import deque
from pathlib import Path
from typing import Callable

import numpy as np

log = logging.getLogger("jarvis_voz.modos")
OLLAMA = "http://127.0.0.1:11434"

MODES = {
    "normal": {"nome": "Normal", "desc": "Responde quando ouve o nome."},
    "foco": {"nome": "Foco", "desc": "Só responde se chamado. Sem sons e sem aprendizado."},
    "reuniao": {"nome": "Reunião", "desc": "Grava a reunião e entrega resumo, decisões e tarefas."},
    "aula": {"nome": "Aula e vídeo", "desc": "Ouve uma aula e gera resumo, conceitos e flashcards."},
    "jogo": {"nome": "Jogo", "desc": "Quase sem uso de CPU. Fala só com Ctrl+Alt+J."},
}

# opcoes padrao de cada modo (o usuario pode mudar cada uma)
DEFAULT_OPTS = {
    "normal": {},
    "foco": {"sounds": False, "learning": False, "followup": 0, "length": "curta"},
    "reuniao": {"capture_mic": True, "capture_pc": True, "respond": False, "sounds": False,
                "learning": False, "save_transcript": True},
    "aula": {"capture_mic": False, "capture_pc": True, "respond": False, "sounds": False,
             "learning": False, "save_transcript": True},
    "jogo": {"wake": False, "learning": False, "sounds": True, "auto": True},
}

RECORDING_MODES = ("reuniao", "aula")
SAMPLE_RATE = 16000


def mode_options(settings: dict, mode: str) -> dict:
    opts = dict(DEFAULT_OPTS.get(mode, {}))
    opts.update((settings.get("mode_opts") or {}).get(mode, {}))
    return opts


# ---------------------------------------------------------------- audio do PC (loopback)
class PcAudio:
    """Escuta o que o PC esta tocando (a voz dos outros na call) e entrega falas."""

    BLOCK = 512

    def __init__(self, on_utterance: Callable[[np.ndarray], None], should_stop: Callable[[], bool]) -> None:
        self.on_utterance = on_utterance
        self.should_stop = should_stop
        self.paused = False
        self.level = 0.0
        self._thread = threading.Thread(target=self._run, name="audio-do-pc", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _run(self) -> None:
        warnings.filterwarnings("ignore", module="soundcard")
        try:
            import soundcard as sc

            spk = sc.default_speaker()
            loop = sc.get_microphone(id=str(spk.name), include_loopback=True)
        except Exception:
            log.exception("audio do PC indisponivel")
            return
        thr = 260.0  # escala int16
        end_blocks = int(0.9 * SAMPLE_RATE / self.BLOCK)
        max_blocks = int(25 * SAMPLE_RATE / self.BLOCK)
        frames: list[np.ndarray] = []
        pre: deque = deque(maxlen=int(0.4 * SAMPLE_RATE / self.BLOCK))
        speaking, silent = False, 0
        with loop.recorder(samplerate=SAMPLE_RATE, channels=1, blocksize=self.BLOCK * 2) as rec:
            while not self.should_stop():
                block = rec.record(numframes=self.BLOCK)[:, 0].astype(np.float32)
                if self.paused:
                    frames, speaking, silent = [], False, 0
                    self.level = 0.0
                    continue
                rms = float(np.sqrt(np.mean((block * 32768) ** 2)) + 1e-9)
                self.level = min(rms / (thr * 2.5), 1.0)
                loud = rms > thr
                if not speaking:
                    pre.append(block)
                    if loud:
                        speaking, silent, frames = True, 0, list(pre)
                    continue
                frames.append(block)
                silent = 0 if loud else silent + 1
                if silent >= end_blocks or len(frames) >= max_blocks:
                    audio = np.concatenate(frames)
                    frames, speaking, silent = [], False, 0
                    pre.clear()
                    if len(audio) / SAMPLE_RATE >= 0.5:
                        try:
                            self.on_utterance(audio)
                        except Exception:
                            log.exception("fala do PC")


# ---------------------------------------------------------------- gravacao (reuniao / aula)
class Recording:
    def __init__(self, kind: str, opts: dict) -> None:
        self.kind = kind
        self.opts = opts
        self.started = time.time()
        self.paused = False
        self.ended = 0.0
        self._paused_total = 0.0
        self._paused_at = 0.0
        self.segments: list[dict] = []  # {t, src, text}
        self._lock = threading.Lock()

    @property
    def elapsed(self) -> float:
        now = self._paused_at if self.paused else (self.ended or time.time())
        return now - self.started - self._paused_total

    def end(self) -> None:
        if not self.ended:
            if self.paused:
                self.pause(False)
            self.ended = time.time()

    def pause(self, on: bool) -> None:
        if on and not self.paused:
            self._paused_at = time.time()
        elif not on and self.paused:
            self._paused_total += time.time() - self._paused_at
        self.paused = on

    def add(self, src: str, text: str) -> None:
        text = (text or "").strip()
        if self.paused or len(text) < 2:
            return
        now = time.time()
        with self._lock:
            # com caixa de som, o microfone ouve o PC tambem: descarta a copia
            for seg in reversed(self.segments[-6:]):
                if now - seg["t"] > 12:
                    break
                if seg["src"] != src and difflib.SequenceMatcher(None, seg["text"].lower(), text.lower()).ratio() > 0.6:
                    return
            self.segments.append({"t": now, "src": src, "text": text})

    def lines(self, n: int = 4) -> list[dict]:
        with self._lock:
            return [{"src": s["src"], "text": s["text"]} for s in self.segments[-n:]]

    def transcript(self) -> str:
        with self._lock:
            segs = list(self.segments)
        out = []
        for s in segs:
            mm = int(s["t"] - self.started) // 60
            ss = int(s["t"] - self.started) % 60
            out.append(f"[{mm:02d}:{ss:02d}] {s['src']}: {s['text']}")
        return "\n".join(out)


# ---------------------------------------------------------------- ata (map-reduce com o modelo local)
def _llm_json(prompt: str, model: str, num_predict: int = 900, num_ctx: int = 12288) -> dict:
    body = json.dumps({
        "model": model, "prompt": prompt, "stream": False, "think": False, "format": "json",
        "keep_alive": "2h", "options": {"temperature": 0.2, "num_predict": num_predict, "num_ctx": num_ctx, "num_batch": 128},
    }).encode()
    req = urllib.request.Request(f"{OLLAMA}/api/generate", data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        raw = json.load(r)["response"]
    raw = re.sub(r"<think>.*?</think>", "", raw, flags=re.S).strip()
    return json.loads(raw)


def _chunks(text: str, size: int = 7000) -> list[str]:
    lines, out, cur = text.splitlines(), [], ""
    for ln in lines:
        if len(cur) + len(ln) > size and cur:
            out.append(cur)
            cur = ""
        cur += ln + "\n"
    if cur.strip():
        out.append(cur)
    return out


NOTE_PROMPT = {
    "reuniao": """Trecho da transcricao de uma reuniao (portugues; "Voce" e o dono do computador, "Outros" sao os demais
participantes; pode ter erros de transcricao). Extraia SO o que esta no texto, sem inventar.
Responda JSON: {{"pontos": [...], "decisoes": [...], "tarefas": [{{"tarefa": "...", "responsavel": "Voce|Outros|nome se dito|?", "prazo": "se dito ou ''"}}], "perguntas": [...]}}

Trecho:
{chunk}""",
    "aula": """Trecho da transcricao de uma aula ou video (portugues; pode ter erros de transcricao).
Extraia SO o que esta no texto, sem inventar.
Responda JSON: {{"pontos": [...], "conceitos": [{{"termo": "...", "explicacao": "..."}}], "exemplos": [...]}}

Trecho:
{chunk}""",
}

FINAL_PROMPT = {
    "reuniao": """Voce recebe anotacoes de uma reuniao (feitas trecho a trecho). Monte a ata final em portugues do Brasil,
clara e objetiva, sem inventar nada que nao esteja nas anotacoes. Una itens repetidos.
Responda JSON:
{{"titulo": "tema da reuniao em ate 6 palavras", "resumo": "3 a 6 frases",
 "decisoes": [...], "tarefas": [{{"tarefa": "...", "responsavel": "...", "prazo": "..."}}],
 "plano": ["proximo passo 1", "..."], "perguntas": ["questoes que ficaram em aberto"]}}

Anotacoes:
{notes}""",
    "aula": """Voce recebe anotacoes de uma aula ou video (feitas trecho a trecho). Monte o material de estudo final em
portugues do Brasil, sem inventar nada que nao esteja nas anotacoes. Una itens repetidos.
Responda JSON:
{{"titulo": "tema em ate 6 palavras", "resumo": "4 a 8 frases",
 "pontos_chave": [...], "conceitos": [{{"termo": "...", "explicacao": "..."}}],
 "flashcards": [{{"pergunta": "...", "resposta": "..."}}], "duvidas": ["o que vale revisar"]}}

Anotacoes:
{notes}""",
}


def summarize(rec: Recording, model: str, progress: Callable[[str], None] | None = None) -> dict:
    text = rec.transcript()
    if not text.strip():
        return {"titulo": "Sem falas", "resumo": "Nada foi captado durante a gravação."}
    chunks = _chunks(text)
    notes = []
    for i, ch in enumerate(chunks, 1):
        if progress:
            progress(f"Lendo a parte {i} de {len(chunks)}")
        try:
            notes.append(_llm_json(NOTE_PROMPT[rec.kind].format(chunk=ch), model))
        except Exception:
            log.exception("anotacao do trecho %d", i)
    if progress:
        progress("Montando o resultado final")
    return _llm_json(FINAL_PROMPT[rec.kind].format(notes=json.dumps(notes, ensure_ascii=False)[:24000]), model,
                     num_predict=1400)


def _fmt_time(secs: float) -> str:
    secs = int(secs)
    if secs < 60:
        return f"{secs} s"
    return f"{secs // 3600}h{secs % 3600 // 60:02d}" if secs >= 3600 else f"{secs // 60} min"


def _slug(text: str) -> str:
    import unicodedata

    text = unicodedata.normalize("NFKD", text.lower())
    text = "".join(c for c in text if not unicodedata.combining(c))  # "início" -> "inicio"
    return re.sub(r"[^a-z0-9]+", "-", text)[:40].strip("-")


def to_markdown(rec: Recording, data: dict) -> str:
    when = time.strftime("%d/%m/%Y %H:%M", time.localtime(rec.started))
    title = data.get("titulo") or ("Reunião" if rec.kind == "reuniao" else "Aula")
    md = [f"# {title}", "", f"{when}, {_fmt_time(rec.elapsed)} de gravação.", ""]
    if data.get("resumo"):
        md += ["## Resumo", "", str(data["resumo"]), ""]

    def bullets(key: str, label: str) -> None:
        items = [x for x in (data.get(key) or []) if x]
        if items:
            md.extend([f"## {label}", ""] + [f"- {x}" for x in items] + [""])

    if rec.kind == "reuniao":
        bullets("decisoes", "Decisões")
        tasks = data.get("tarefas") or []
        if tasks:
            md += ["## Tarefas", ""]
            for t in tasks:
                if isinstance(t, dict) and t.get("tarefa"):
                    extra = ", ".join(x for x in (t.get("responsavel"), t.get("prazo")) if x and x != "?")
                    md.append(f"- [ ] {t['tarefa']}" + (f" ({extra})" if extra else ""))
            md.append("")
        bullets("plano", "Plano de ação")
        bullets("perguntas", "Perguntas em aberto")
    else:
        bullets("pontos_chave", "Pontos-chave")
        concepts = [c for c in (data.get("conceitos") or []) if isinstance(c, dict) and c.get("termo")]
        if concepts:
            md += ["## Conceitos", ""] + [f"- **{c['termo']}**: {c.get('explicacao', '')}" for c in concepts] + [""]
        cards = [c for c in (data.get("flashcards") or []) if isinstance(c, dict) and c.get("pergunta")]
        if cards:
            md += ["## Flashcards", ""]
            for c in cards:
                md += [f"**P:** {c['pergunta']}", f"**R:** {c.get('resposta', '')}", ""]
        bullets("duvidas", "Para revisar")
    md += ["---", "", "Gerado localmente pelo Donnie. Confira os pontos importantes: a transcrição pode ter erros."]
    return "\n".join(md)


def save(rec: Recording, data: dict, base_dir: Path) -> tuple[Path, Path | None]:
    folder = base_dir / ("reunioes" if rec.kind == "reuniao" else "aulas")
    folder.mkdir(parents=True, exist_ok=True)
    slug = _slug(data.get("titulo") or rec.kind) or rec.kind
    stamp = time.strftime("%Y-%m-%d_%H%M", time.localtime(rec.started))
    path = folder / f"{stamp}_{slug}.md"
    path.write_text(to_markdown(rec, data), encoding="utf-8")
    tpath = None
    if rec.opts.get("save_transcript", True) and rec.segments:
        tpath = folder / f"{stamp}_{slug}_transcricao.md"
        tpath.write_text(f"# Transcrição: {data.get('titulo', rec.kind)}\n\n{rec.transcript()}\n", encoding="utf-8")
    return path, tpath


# ---------------------------------------------------------------- atalho global (aperte para falar)
class Hotkey:
    """Ctrl+Alt+J em qualquer lugar do Windows chama on_press (thread propria)."""

    def __init__(self, on_press: Callable[[], None]) -> None:
        self.on_press = on_press
        threading.Thread(target=self._run, name="atalho", daemon=True).start()

    def _run(self) -> None:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        MOD_ALT, MOD_CONTROL, MOD_NOREPEAT = 0x1, 0x2, 0x4000
        if not user32.RegisterHotKey(None, 1, MOD_ALT | MOD_CONTROL | MOD_NOREPEAT, ord("J")):
            log.warning("atalho Ctrl+Alt+J ja esta em uso por outro programa")
            return
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
            if msg.message == 0x0312:  # WM_HOTKEY
                try:
                    self.on_press()
                except Exception:
                    log.exception("atalho")


def poe_rodando() -> bool:
    """Path of Exile aberto (mesmo em janela ou borderless, onde a tela cheia nao aparece)."""
    try:
        import psutil

        return any((p.info["name"] or "").lower().startswith("pathofexile") for p in psutil.process_iter(["name"]))
    except Exception:
        return False


def fullscreen_game() -> bool:
    """True quando um jogo/app Direct3D esta em tela cheia."""
    try:
        import ctypes

        st = ctypes.c_int(0)
        ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(st))
        return st.value == 3  # QUNS_RUNNING_D3D_FULL_SCREEN
    except Exception:
        return False
