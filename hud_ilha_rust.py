"""Ponte para a ilha em Rust (ilha/): mesma cara do hud_ilha.Ilha para o jarvis_hud.

O Python so manda o estado (uma linha ~30 vezes por segundo) e recebe cliques; o desenho de cada quadro
fica no donnie-ilha.exe (~9 MB, <1% de CPU), e nao engasga quando o Donnie esta ocupado.
Se o exe faltar ou cair, volta sozinho para a ilha em Python.
"""
from __future__ import annotations

import base64
import logging
import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import hud_ilha

log = logging.getLogger("jarvis_voz.ilha")
EXE = Path(__file__).resolve().parent / "ilha" / "target" / "release" / "donnie-ilha.exe"


def available() -> bool:
    return EXE.exists()


class IlhaRust:
    def __init__(self, get_status, on_click, on_right_click, on_moved, anchor: str = "baixo-direita") -> None:
        self.get_status, self.on_click, self.on_right_click, self.on_moved = get_status, on_click, on_right_click, on_moved
        self.anchor_name = anchor if anchor in hud_ilha.ANCHORS else "baixo-direita"
        self._rect: tuple[int, int, int, int] | None = None
        self._got_rect = threading.Event()
        self._quit = threading.Event()
        self._proc: subprocess.Popen | None = None
        self._fallback: hud_ilha.Ilha | None = None

    # ------------------------------------------------ o que o jarvis_hud usa
    @property
    def halign(self) -> str:
        return self._fallback.halign if self._fallback else self.anchor_name.split("-")[1]

    @property
    def top(self) -> bool:
        return self._fallback.top if self._fallback else self.anchor_name.startswith("topo")

    def island_rect(self) -> tuple[int, int, int, int]:
        if self._fallback:
            return self._fallback.island_rect()
        self._got_rect.wait(2.0)
        return self._rect or (0, 0, 92, 32)

    def set_hidden(self, hidden: bool) -> None:
        """Esconde a ilha enquanto o painel esta aberto no lugar dela (so a ilha em Rust sabe)."""
        p = self._proc
        if self._fallback or not p or p.poll() is not None:
            return
        try:
            p.stdin.write(f"v {1 if hidden else 0}\n")
            p.stdin.flush()
        except Exception:
            pass

    @property
    def morph_ok(self) -> bool:
        """So a ilha em Rust sabe desenhar a silhueta que vira o painel."""
        p = self._proc
        return bool(p and not self._fallback and p.poll() is None)

    def aviso(self, texto: str, valor: float = -1.0) -> None:
        """Aviso rapido na ilha parada (~1,7 s): texto e, se valor >= 0, uma barra de 0 a 1."""
        self._send(f"a {valor:.3f} {texto.replace(chr(10), ' ')}")

    capa: str | None = None  # data URI da capa da faixa que esta tocando
    capa_id: int = 0
    media_pos: tuple | None = None  # (posicao, duracao, quando chegou)
    media: str | None = None  # o que toca agora (a ilha le do Windows e avisa quando muda)

    def _send(self, line: str) -> None:
        p = self._proc
        if self._fallback or not p or p.poll() is not None:
            return
        try:
            p.stdin.write(line + "\n")
            p.stdin.flush()
        except Exception:
            pass

    def morph(self, open_: bool, card: tuple = (), island: tuple = ()) -> None:
        """Abre: a ilha vira o cartao (card e island em px da tela: l t r b). Fecha: o cartao volta a ser a ilha."""
        if open_:
            self._send("x 1 " + " ".join(str(int(v)) for v in (*card, *island)))
        else:
            self._send("x 0")

    def morph_go(self) -> None:
        """O painel ja saiu da frente: a silhueta cheia pode recolher ate a ilha."""
        self._send("x 3")

    def morph_up(self) -> None:
        """O painel ja esta por cima: a silhueta pode sumir quando assentar."""
        self._send("x 2")

    def stop(self) -> None:
        self._quit.set()
        if self._fallback:
            self._fallback.stop()
        p = self._proc
        if p and p.poll() is None:
            try:
                p.stdin.write("q\n")
                p.stdin.flush()
            except Exception:
                pass

    # ------------------------------------------------ processo
    def _set_capa(self, ler: bool | None) -> None:
        """Capa da faixa: a ilha grava os bytes num arquivo temporario e avisa; aqui vira data URI. None/False = sem capa."""
        uri = None
        if ler:
            try:
                b = Path(tempfile.gettempdir(), "donnie_capa.bin").read_bytes()
                mime = "image/png" if b[:4] == b"\x89PNG" else "image/bmp" if b[:2] == b"BM" else "image/webp" if b[8:12] == b"WEBP" else "image/jpeg"
                uri = f"data:{mime};base64," + base64.b64encode(b).decode()
            except OSError:
                uri = None
        if uri != self.capa:
            self.capa, self.capa_id = uri, self.capa_id + 1

    def _read(self, p: subprocess.Popen) -> None:
        for line in p.stdout:
            parts = line.split()
            if not parts:
                continue
            if parts[0] == "rect" and len(parts) == 5:
                self._rect = tuple(int(v) for v in parts[1:])
                self._got_rect.set()
            elif parts[0] == "media":
                f = line.strip().split(None, 3)  # media <pos> <dur> <texto>  |  media -
                if len(f) == 4 and f[1].isdigit() and f[2].isdigit():
                    self.media = f[3]
                    self.media_pos = (float(f[1]), float(f[2]), time.time())
                else:
                    self.media = None
                    self.media_pos = None
                    self._set_capa(None)
            elif parts[0] == "cover":
                self._set_capa(line.strip() == "cover ok")
            elif parts[0] == "notif":
                log.info("ilha: notificacao nova (%s)", line.strip()[6:].strip() or "?")
            elif parts[0] == "click":
                threading.Thread(target=self.on_click, daemon=True).start()
            elif parts[0] == "rclick":
                threading.Thread(target=self.on_right_click, daemon=True).start()
            elif parts[0] == "moved" and len(parts) == 2:
                self.anchor_name = parts[1]
                threading.Thread(target=self.on_moved, args=(parts[1],), daemon=True).start()

    def run(self) -> None:
        try:
            p = self._proc = subprocess.Popen(
                [str(EXE), self.anchor_name], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                bufsize=1, creationflags=subprocess.CREATE_NO_WINDOW)
        except Exception:
            log.exception("ilha em Rust nao abriu; usando a ilha em Python")
            return self._use_python()
        threading.Thread(target=self._read, args=(p,), name="ilha-cliques", daemon=True).start()
        last, last_t, last_m = None, None, None
        while not self._quit.is_set() and p.poll() is None:
            try:
                st = self.get_status()
                anchor = st.get("anchor") or self.anchor_name
                if anchor in hud_ilha.ANCHORS:
                    self.anchor_name = anchor
                line = (f"s {st.get('state', 'aguardando')} {float(st.get('level', 0.0)):.3f} "
                        f"{1 if st.get('learning') else 0} {self.anchor_name}\n")
                if line != last or st.get("level"):
                    p.stdin.write(line)
                    p.stdin.flush()
                    last = line
                mline = f"m {st.get('mode') or 'normal'}\n"
                if mline != last_m:
                    p.stdin.write(mline)
                    p.stdin.flush()
                    last_m = mline
                tm = st.get("timer")
                tline = f"t {tm[0]} {tm[1]:.1f}\n" if tm else "t -\n"
                if tline != last_t:
                    p.stdin.write(tline)
                    p.stdin.flush()
                    last_t = tline
            except (BrokenPipeError, OSError):
                break
            except Exception:
                log.exception("ilha: estado")
            time.sleep(1 / 30)
        if not self._quit.is_set():
            log.error("ilha em Rust fechou (codigo %s); usando a ilha em Python", p.poll())
            self._use_python()

    def _use_python(self) -> None:
        self._fallback = hud_ilha.Ilha(self.get_status, self.on_click, self.on_right_click, self.on_moved,
                                       anchor=self.anchor_name)
        if not self._quit.is_set():
            self._fallback.run()
