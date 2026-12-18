"""Abas PC, Hoje, Buscar, Tarefas, Copiados e Arquivos"""

from __future__ import annotations

import base64
import ctypes
import io
import json
import os
import re
import shutil
import sys
import threading
import time
from pathlib import Path

import jarvis_voz as jv
import painel_busca
import painel_clip
import painel_pc as pc
import painel_prateleira
import painel_tarefas

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


class AbasApi:
    """Abas PC, Hoje, Buscar, Tarefas, Copiados e Arquivos"""

    def pc_musica(self) -> dict:
        luz = self._app.luz
        txt, mp = getattr(luz, "media", None), getattr(luz, "media_pos", None)
        m = None
        if txt:
            pos, dur = (mp[0] + max(0.0, time.time() - mp[2]), mp[1]) if mp else (0.0, 0.0)
            m = {"texto": txt, "pos": min(pos, dur) if dur else 0.0, "dur": dur, "capa": getattr(luz, "capa_id", 0) if getattr(luz, "capa", None) else 0}
        return {"m": m, "vol": pc.volume_get()}

    def pc_capa(self) -> str | None:
        return getattr(self._app.luz, "capa", None)

    def hoje_info(self) -> dict:
        import bomdia

        c = getattr(self, "_clima_cache", None)
        if not c or time.time() - c[0] > 600:
            w = bomdia.weather(self._app.assistant.settings)
            c = self._clima_cache = (time.time() if w else time.time() - 540, w)  # falha: tenta de novo em 1 min
        return {"clima": c[1]}

    def discos_info(self) -> list:  # aba PC
        import shutil

        discos = []
        for letra in "CDEFGH":
            try:
                u = shutil.disk_usage(f"{letra}:\\")
                discos.append({"nome": letra + ":", "livre_gb": round(u.free / 2**30), "total_gb": round(u.total / 2**30)})
            except OSError:
                pass
        return discos

    def busca(self, q: str = "") -> list:
        return painel_busca.buscar(q)

    def busca_conteudo(self, q: str = "") -> list:
        return painel_busca.buscar_conteudo(q)

    def busca_abrir(self, caminho: str, pasta: bool = False) -> bool:
        return painel_busca.abrir(caminho, bool(pasta))

    def busca_icone(self, caminho: str) -> str | None:
        return painel_busca.icone(caminho)

    def prateleira_lista(self) -> list:
        return self._app.prateleira.lista()

    def prateleira_add(self, caminhos: list) -> int:
        return self._app.prateleira.add(caminhos)

    def prateleira_tirar(self, caminho: str) -> None:
        self._app.prateleira.tirar(caminho)

    def prateleira_limpar(self) -> None:
        self._app.prateleira.limpar()

    def prateleira_abrir(self, caminho: str, pasta: bool = False) -> bool:
        return self._app.prateleira.abrir(caminho, bool(pasta))

    def prateleira_copiar(self, caminho: str) -> bool:
        return self._app.prateleira.copiar(caminho)

    def prateleira_icone(self, caminho: str) -> str | None:
        return painel_busca.icone(caminho, confiavel=True) if caminho in self._app.prateleira.itens else None

    def tarefas_lista(self) -> list:
        return self._app.tarefas.lista()

    def tarefas_add(self, texto: str) -> dict | None:
        return self._app.tarefas.add(texto)

    def tarefas_alternar(self, id_: int) -> None:
        self._app.tarefas.alternar(id_)

    def tarefas_apagar(self, id_: int) -> None:
        self._app.tarefas.apagar(id_)

    def tarefas_limpar(self) -> None:
        self._app.tarefas.limpar_feitas()

    def nota_get(self) -> str:
        return self._app.tarefas.nota()

    def nota_set(self, texto: str) -> None:
        self._app.tarefas.nota(texto)

    def clip_lista(self, q: str = "") -> list:
        return self._app.clip.lista(q)

    def clip_usar(self, id_: int) -> bool:
        return self._app.clip.usar(id_)

    def clip_fixar(self, id_: int) -> None:
        self._app.clip.fixar(id_)

    def clip_apagar(self, id_: int) -> None:
        self._app.clip.apagar(id_)

    def clip_limpar(self) -> None:
        self._app.clip.limpar()

    def pc_overview(self) -> dict:
        return {"musica": getattr(self._app.luz, "media", None), "wifi": pc.wifi(), "vol": pc.volume_get(), "apps": pc.apps_abertos(), "stats": pc.pc_stats(), "tela": pc.tempo_de_tela()}

    def pc_volume(self, level: float) -> dict | None:
        return pc.volume_set(float(level))

    def pc_mute(self, on: bool) -> dict | None:
        return pc.volume_mute(bool(on))

    def pc_media(self, cmd: str) -> None:
        vk = {"playpause": 0xB3, "next": 0xB0, "prev": 0xB1}.get(cmd)
        if vk:
            u = ctypes.windll.user32
            u.keybd_event(vk, 0, 0, 0)
            u.keybd_event(vk, 0, 2, 0)

    def pc_close(self, pid: int, force: bool = False) -> bool:
        ok = pc.fechar_app(int(pid), bool(force))
        jv.log.info("painel: fechar app pid=%s forcar=%s -> %s", pid, force, ok)
        return ok
