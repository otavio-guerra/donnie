"""Donnie com HUD de Liquid Glass: a ilha no canto da tela + painel estilo Control Center.

- A ilha (hud_ilha.py) fica sempre visivel. Em repouso e um circulo de vidro com a luz do
  Donnie; quando ele ouve, pensa ou fala, vira uma capsula com texto ao vivo e onda de audio.
- Clique na ilha: o painel (painel.html) nasce dela. Botao direito: pausa/religa o microfone.
  Arraste para mudar de lugar (fica salvo).
- O vidro e real nos dois: capturamos o que esta atras das janelas (elas ficam fora da
  captura) e desfocamos/refratamos. Efeito colateral: o HUD nao aparece em prints e
  gravacoes de tela (JARVIS_HUD_VISIBLE=1 desliga isso).
"""

from __future__ import annotations

import base64
import json
import ctypes
import re
import shutil
import ctypes.wintypes
import io
import os
import sys
import threading
import time
from pathlib import Path

try:  # coordenadas em pixels reais (antes de criar qualquer janela)
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass

import webview  # noqa: E402
from PIL import ImageGrab  # noqa: E402

import hud_ilha  # noqa: E402
import hud_ilha_rust  # noqa: E402
import hud_luz  # noqa: E402
import painel_pc as pc  # noqa: E402
import painel_clip  # noqa: E402
import painel_tarefas  # noqa: E402
import painel_busca  # noqa: E402
import painel_prateleira  # noqa: E402
import jarvis_voz as jv  # noqa: E402

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent  # dados, icones e flags ficam na raiz do projeto
PANEL_W, PANEL_H = 640, 460  # (460: sobra altura para o cartao crescer ate 380 px por aba)
# antes: 640x330 # janela pedida (ilha larga 560x250 + margem para sombra); o Windows
# desconta a borda, entao a posicao do cartao e perguntada a pagina (setDock) em vez de calculada
DOCK_GAP = 8  # px entre o cartao e a ilha
VISIBLE = os.environ.get("JARVIS_HUD_VISIBLE") == "1"


class _MARGINS(ctypes.Structure):
    _fields_ = [("l", ctypes.c_int), ("r", ctypes.c_int), ("t", ctypes.c_int), ("b", ctypes.c_int)]


class App:
    def __init__(self) -> None:
        self.turns: list[dict] = []
        self.info = ""
        self.settings_rev = 0
        self.panel = None
        self.panel_visible = False
        self._hwnd = None
        self._scale = 1.0
        self._bd_stop = threading.Event()
        self.assistant = jv.Assistant(self._on_event)
        s = self.assistant.settings
        # ilha em Rust (leve, nao engasga) quando o exe existe; se cair, ela mesma volta para a do Python
        ilha = hud_ilha_rust.IlhaRust if (s.get("island_engine", "rust") == "rust" and hud_ilha_rust.available()) \
            else hud_ilha.Ilha
        self.luz = ilha(self._luz_status, self.toggle_panel, self.toggle_mute,
                                 self._moved, anchor=s.get("island_anchor", "baixo-direita"))

    # ------------------------------------------------ eventos do motor
    def _on_event(self, kind: str, data) -> None:
        if kind == "heard" and data:
            self.turns.append({"who": "me", "text": str(data)})
        elif kind == "answer":
            self.turns.append({"who": "jarvis", "text": str(data)})
        elif kind == "info":
            self.info = str(data)
            if data == "Conversa reiniciada":
                self.turns.clear()
        elif kind == "stopped":
            threading.Thread(target=self.shutdown, daemon=True).start()
        elif kind == "alarm" and data and self.panel and not self.panel_visible:
            # alarme tocando: abre o painel com o botao Parar (a faixa do topo mostra Parar e Soneca)
            threading.Thread(target=self.toggle_panel, name="alarme_painel", daemon=True).start()
        elif kind == "briefing_overlay":
            threading.Thread(target=self._brief_overlay, args=(data,), name="overlay", daemon=True).start()
        self.turns = self.turns[-20:]

    def _luz_status(self) -> dict:
        a = self.assistant
        state = a.state
        last_me = next((t["text"] for t in reversed(self.turns) if t["who"] == "me"), "")
        last_him = next((t["text"] for t in reversed(self.turns) if t["who"] == "jarvis"), "")
        line = {
            "ouvindo": "Pode falar",
            "entendendo": last_me or "Transcrevendo",
            "pensando": last_me,
            "falando": last_him,
            "pausado": "Botão direito para religar",
            "erro": self.info,
            "iniciando": self.info,
        }.get(state, last_him or "Diga “Donnie”")
        level = a.level
        rec = a.recording
        if rec is not None and state in (jv.AGUARDANDO, jv.PAUSADO):
            state = "gravando"  # a ilha fica aberta, vermelha, durante toda a reuniao/aula
            mins, secs = divmod(int(rec.elapsed), 60)
            line = (f"{'Reunião' if rec.kind == 'reuniao' else 'Aula'}, {mins:02d}:{secs:02d}"
                    + (" (pausada)" if rec.paused else ""))
            if a.pc_audio:
                level = max(level, a.pc_audio.level)
        elif a.finalizing and state in (jv.AGUARDANDO, jv.PAUSADO):
            state = "gerando"
            line = a.finalizing
        return {"state": state, "level": level, "line": line, "info": self.info,
                "anchor": a.settings.get("island_anchor", "baixo-direita"),
                "learning": bool(a.settings.get("learning")) and not a.settings.get("muted"),
                "learning_busy": a.learner.state == "consolidando", "timer": self._island_timer(),
                "mode": a.mode}

    def _vigia_tarefas(self) -> None:
        """Na hora do prazo de uma tarefa: aviso na ilha e Feed. Sem toast do Windows (o dump da queda de 16/12 mostra o PowerShell do toast em execucao) e, por padrao, sem som/voz."""
        a = self.assistant
        while not self._bd_stop.wait(20):
            try:
                for t in self.tarefas.vencidas():
                    quiet = a.mode in ("reuniao", "aula", "jogo", "foco") or a.settings.get("muted")
                    a.events.add("acao", f"Tarefa: {t['texto']}", "Prazo da tarefa.", pending=True, source="lembrete")
                    self.luz.aviso("Tarefa: " + t["texto"][:16] + ("…" if len(t["texto"]) > 16 else ""))
                    if a.settings.get("tarefas_voz", False):  # som e voz so se ligados: ate achar a causa da queda de 16/12 02:00
                        a.sound("lembrete")
                        if not quiet:
                            a.say_async(f"Tarefa: {t['texto']}.")
            except Exception:
                jv.log.exception("vigia de tarefas")

    def _avisos_volume(self) -> None:
        """Mostra na ilha um aviso rapido quando o volume ou o mudo mudam (tecla, mouse, painel ou voz)."""
        ult = caps_ult = None
        while not self._bd_stop.wait(0.3):
            try:
                v = pc.volume_get()
                if v is None:
                    continue
                if ult is not None and v != ult and hasattr(self.luz, "aviso") and not self._want_visible:
                    if v["muted"] != ult["muted"]:
                        self.luz.aviso("Mudo" if v["muted"] else "Som ligado", -1.0)
                    else:
                        self.luz.aviso(f"Volume {round(v['level'] * 100)}%", v["level"])
                ult = v
                caps = bool(ctypes.windll.user32.GetKeyState(0x14) & 1)
                if caps_ult is not None and caps != caps_ult and hasattr(self.luz, "aviso") and not self._want_visible:
                    self.luz.aviso("Caps Lock ligado" if caps else "Caps Lock desligado", -1.0)
                caps_ult = caps
            except Exception:
                jv.log.exception("avisos de volume")

    def _island_timer(self) -> tuple[str, float] | None:
        """Timer ou fase do pomodoro mais proximo (ate 3 h) para a contagem na ilha; le o banco a cada 2 s."""
        now = time.time()
        cache = getattr(self, "_timer_cache", (0.0, None))
        if now - cache[0] < 2:
            return cache[1]
        found = None
        try:
            for r in self.assistant.actions.reminders():  # ja vem em ordem de horario
                if r["due"] - now > 3 * 3600:
                    break
                if r.get("kind") == "pomodoro":
                    found = ("pausa" if ": pausa" in r["text"] else "foco", r["due"])
                elif r["text"].strip().lower().startswith(("timer", "temporizador")):
                    found = ("timer", r["due"])
                if found:
                    break
        except Exception:
            jv.log.exception("ilha: timer")
        self._timer_cache = (now, found)
        return found

    def _moved(self, anchor: str) -> None:
        self.assistant.update_setting("island_anchor", anchor)
        if self.panel_visible:
            self._place_panel()

    # ------------------------------------------------ janela do painel
    def _hwnd_of_panel(self):
        if self._hwnd is None:
            self._hwnd = int(str(self.panel.native.Handle.ToInt64()))
        return self._hwnd

    def _rect(self) -> tuple[int, int, int, int]:
        rc = ctypes.wintypes.RECT()
        ctypes.windll.user32.GetWindowRect(self._hwnd_of_panel(), ctypes.byref(rc))
        return rc.left, rc.top, rc.right, rc.bottom

    def _setup_window(self) -> None:
        """Janela 100% transparente (o vidro e desenhado pela pagina) e fora de capturas."""
        if getattr(self, "_setup_done", False):
            return
        try:
            from System import Action
            from System.Drawing import Color

            form = self.panel.native
            hwnd = self._hwnd_of_panel()
            form.Invoke(Action(lambda: setattr(form, "BackColor", Color.Black)))
            margins = _MARGINS(-1, -1, -1, -1)
            ctypes.windll.dwmapi.DwmExtendFrameIntoClientArea(hwnd, ctypes.byref(margins))
            for attr, val in ((20, 1), (33, 1), (38, 1)):  # escuro, sem cantos do sistema, sem backdrop
                v = ctypes.c_int(val)
                ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), 4)
            # sem SetWindowDisplayAffinity: o fundo e capturado com o painel escondido (modo leve)
            l, t, r, b = self._rect()
            self._scale = max((r - l) / PANEL_W, 0.5)
            self._setup_done = True
        except Exception:
            jv.log.exception("janela do painel")

    def _card_in_window(self) -> tuple[int, int, int, int]:
        """Onde o cartao esta dentro da janela (px reais). A pagina se arruma para o canto da ilha
        (cresce para baixo no topo, para cima embaixo) e responde a posicao exata."""
        align, top = self.luz.halign, self.luz.top
        try:
            il, it, ir, ib = self.luz.island_rect()  # o painel nasce do tamanho da ilha e cresce dai
            r = self.panel.evaluate_js(f"setDock({'true' if top else 'false'}, {align!r}, {ir - il}, {ib - it})")
            if r and len(r) == 4:
                return tuple(int(round(v)) for v in r)
        except Exception:
            jv.log.exception("encaixe do painel")
        sc = self._scale  # reserva: valores do CSS
        return int(40 * sc), int((0 if top else 66) * sc), int(560 * sc), int(250 * sc)

    def set_card_altura(self, h: float) -> None:
        """A aba pediu um cartao mais alto ou mais baixo (o CSS ja mudou): so atualiza onde ele esta, para o clique fora e o fechar."""
        if not hasattr(self, "_card_rect"):  # ainda nao abriu: _place_panel calcula na primeira abertura
            return
        l, t, r, b = self._card_rect
        ch = int(round(h * self._scale))
        self._card_rect = (l, t, r, t + ch) if self.luz.top else (l, b - ch, r, b)

    def _place_panel(self) -> None:
        """Cartao colado na ilha. No topo ele encosta na borda da tela e a ilha fica por cima da beirada
        dele, como um notch que cresceu; embaixo, fica logo acima da ilha."""
        wl, wt, wr, wb = hud_luz.work_area()
        sc = self._scale
        il, it, ir, ib = self.luz.island_rect()
        card_dx, card_dy, cw, ch = self._card_in_window()
        align = self.luz.halign  # o cartao se alinha a ilha: pela esquerda, pelo centro ou pela direita
        card_x = il if align == "esquerda" else ir - cw if align == "direita" else (il + ir) // 2 - cw // 2
        if self.luz.top:  # ilha no alto: o cartao nasce NO lugar dela (colado na borda) e cresce para baixo
            card_y = it
        else:
            card_y = it - int(DOCK_GAP * sc) - ch
        card_x = min(max(card_x, wl + 8), wr - cw - 8)
        card_y = min(card_y, wb - ch - 8) if self.luz.top else min(max(card_y, wt + 8), wb - ch - 8)
        self._card_rect = (card_x, card_y, card_x + cw, card_y + ch)
        x, y = card_x - card_dx, card_y - card_dy
        ctypes.windll.user32.SetWindowPos(self._hwnd_of_panel(), 0, int(x), int(y), 0, 0,
                                          0x0001 | 0x0004 | 0x0010)

    def _hide_taskbar_button(self) -> None:
        """Janela de ferramenta: sem botao na barra de tarefas nem no Alt+Tab."""
        u = ctypes.windll.user32
        u.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        h = self._hwnd_of_panel()
        ex = u.GetWindowLongPtrW(h, -20)
        new = (ex | 0x80) & ~0x40000
        if new != ex:
            u.SetWindowLongPtrW(h, -20, new)
            u.SetWindowPos(h, 0, 0, 0, 0, 0, 0x27)

    def _atalho_busca(self) -> None:
        """Tecla global Alt+Espaco: abre o painel na aba Buscar (ou so troca para ela se ja estiver aberto)."""
        u = ctypes.windll.user32
        if not u.RegisterHotKey(None, 1, 0x1 | 0x4000, 0x20):  # Alt | NOREPEAT, Espaco (Ctrl+Alt+Espaco ja e do app Claude)
            jv.log.warning("atalho da busca: Alt+Espaco ja esta em uso por outro programa")
            return
        # Ctrl+Alt+D: "falar agora" sem dizer Donnie (corta a fala dele, se estiver falando)
        falar = bool(u.RegisterHotKey(None, 2, 0x1 | 0x2 | 0x4000, ord("D")))
        if not falar:
            jv.log.warning("atalho de falar: Ctrl+Alt+D ja esta em uso por outro programa")
        msg = ctypes.wintypes.MSG()
        while not self._bd_stop.is_set():
            if u.PeekMessageW(ctypes.byref(msg), None, 0x312, 0x312, 1):  # WM_HOTKEY
                try:
                    st = self.assistant.settings
                    if msg.wParam == 2:
                        if st.get("atalho_falar", True):
                            self.assistant.interrupt_speech()
                            self.assistant.listen_now()
                        continue
                    if st.get("atalho_busca", True) and st.get("mode") != "jogo" and self.assistant.mode != "jogo":
                        if not self.panel_visible:
                            self.toggle_panel()
                        for _ in range(40):  # espera o painel abrir
                            if self.panel_visible:
                                break
                            time.sleep(0.05)
                        self.panel.evaluate_js("go('p-busca')")
                        u.SetForegroundWindow(self._hwnd_of_panel())
                except Exception:
                    jv.log.exception("atalho da busca")
            time.sleep(0.05)
        u.UnregisterHotKey(None, 1)
        if falar:
            u.UnregisterHotKey(None, 2)

    def _watch_outside_click(self) -> None:
        """Clique fora do cartao (e fora da ilha, que ja alterna o painel) fecha o painel."""
        u = ctypes.windll.user32
        pt, was = ctypes.wintypes.POINT(), True
        time.sleep(0.4)  # o clique que abriu o painel nao conta
        while self.panel_visible:
            down = bool(u.GetAsyncKeyState(0x01) & 0x8000)
            if down and not was:
                u.GetCursorPos(ctypes.byref(pt))
                l, t, r, b = self._card_rect
                il, it, ir, ib = self.luz.island_rect()
                inside = l <= pt.x <= r and t <= pt.y <= b
                on_island = il - 60 <= pt.x <= ir + 60 and it - 4 <= pt.y <= ib + 4  # largura maxima (musica)
                if not inside and not on_island and self.pagina != "p-prat":  # na aba Arquivos clicar fora nao fecha (da para arrastar do Explorer)
                    self.hide_panel()
                    return
            was = down
            time.sleep(0.015)

    def _grab_backdrop(self) -> None:
        """Captura o que esta atras do painel e manda para o vidro da pagina."""
        try:
            l, t, r, b = self._rect()
            if getattr(self, "_static_shot", None) is not None:
                img = self._static_shot
            else:
                from PIL import Image as _Image

                if not hasattr(self, "_grabber"):
                    self._grabber = hud_ilha.ScreenGrabber()
                img = _Image.fromarray(self._grabber.grab(l, t, r - l, b - t))
            small = img.resize((max(1, (r - l) // 2), max(1, (b - t) // 2)))
            buf = io.BytesIO()
            small.save(buf, "JPEG", quality=82)
            url = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
            self.panel.evaluate_js(f"setBackdrop('{url}')")
        except Exception:
            jv.log.exception("fundo do painel")

    def _backdrop_loop(self) -> None:
        """Modo leve: o fundo do vidro so e capturado ao abrir o painel (nada de captura continua)."""
        return

    def toggle_panel(self) -> None:
        """Abrir/fechar leva ~0,3 s: um segundo clique nesse meio tempo e ignorado (virava abre-fecha piscando)."""
        if not self._panel_lock.acquire(blocking=False):
            return
        try:
            self._toggle_panel()
        finally:
            self._panel_lock.release()

    def hide_panel(self) -> None:
        if not self._panel_lock.acquire(blocking=False):
            return
        try:
            self._hide_panel()
        finally:
            self._panel_lock.release()

    def _toggle_panel(self) -> None:
        if not self.panel:
            return
        if self.panel_visible:
            self.hide_panel()
            return
        self._setup_window()  # antes de mostrar, para nao piscar fundo opaco
        self._place_panel()
        morph = self.luz.top and getattr(self.luz, "morph_ok", False)
        if morph:
            # a ilha em Rust cresce em silhueta preta (liso, no vsync); o painel entra por cima com o conteudo
            self.luz.morph(True, self._card_rect, self.luz.island_rect())
            time.sleep(0.26)
        else:
            self._static_shot = None
            self._grab_backdrop()  # o painel ainda esta escondido: captura so o que esta atras
        self._want_visible = True
        self.panel.show()
        self._setup_window()
        self._place_panel()
        self._hide_taskbar_button()
        self.panel_visible = True
        self.panel.evaluate_js("openAnim(true)" if morph else "openAnim()")
        if morph:
            time.sleep(0.08)  # deixa o painel pintar antes de a silhueta sair de baixo
            self.luz.morph_up()
        else:
            threading.Timer(0.09, lambda: getattr(self.luz, "set_hidden", lambda _h: None)(True)).start()  # a ilha vira o painel

        def watch() -> None:
            try:
                self._watch_outside_click()
            except Exception:
                jv.log.exception("clique fora")

        threading.Thread(target=watch, daemon=True).start()

    def _on_shown(self) -> None:
        """O pywebview mostra janelas transparentes sozinho quando a pagina carrega:
        se ninguem pediu o painel, esconde de novo (era a 'tela feia' ao ligar)."""
        if not getattr(self, "_want_visible", False):
            self._setup_window()
            self.panel.hide()

    def _hide_panel(self) -> None:
        if not self.panel or not self.panel_visible:
            return
        self._want_visible = False
        self.panel_visible = False
        if self.luz.top and getattr(self.luz, "morph_ok", False):
            # saida = entrada ao contrario: o conteudo some, o painel sai e a silhueta cheia recolhe ate a ilha
            self.luz.morph(False)  # a silhueta nasce no tamanho do cartao, por baixo, e fica segurada
            try:
                self.panel.evaluate_js("fadeOutContent()")
            except Exception:
                pass
            time.sleep(0.11)
            self.panel.hide()
            try:
                self.panel.evaluate_js("prepOpen()")  # proxima abertura nao mostra o cartao velho antes do fade
            except Exception:
                pass
            self.luz.morph_go()
            return
        try:
            self.panel.evaluate_js("closeAnim()")
            time.sleep(0.2)
        except Exception:
            pass
        getattr(self.luz, "set_hidden", lambda _h: None)(False)  # a ilha volta antes do painel sumir
        self.panel.hide()

    def toggle_mute(self) -> None:
        self.assistant.update_setting("muted", not self.assistant.settings["muted"])
        self.settings_rev += 1

    # ------------------------------------------------ ciclo de vida
    # ------------------------------------------------ overlay do bom dia
    def _brief_overlay(self, b: dict) -> None:
        """Mostra o HUD do bom dia. Se voce ainda nao esta no PC (deitado), espera voce chegar."""
        import bomdia

        if not b.get("at_screen"):
            t0 = time.time()
            while bomdia.user_idle_seconds() > 4:
                if time.time() - t0 > 4 * 3600 or self._bd_stop.is_set():
                    return
                time.sleep(2)
            time.sleep(1.0)
        try:
            from PIL import ImageFilter

            shot = ImageGrab.grab()  # uma unica captura, so para o fundo desfocado do overlay
            shot = shot.resize((shot.width // 4, shot.height // 4)).filter(ImageFilter.GaussianBlur(6))
            buf = io.BytesIO()
            shot.convert("RGB").save(buf, "JPEG", quality=70)
            backdrop = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
        except Exception:
            backdrop = ""
        self.overlay_payload = {"spoken": b.get("spoken", ""), "metrics": b.get("metrics") or {},
                                "sections": b.get("sections") or [], "backdrop": backdrop}
        old = getattr(self, "overlay", None)
        if old is not None:
            try:
                old.destroy()
            except Exception:
                pass
        self.overlay = webview.create_window("Bom dia", url=str(HERE / "overlay.html"), js_api=self._api,
                                             fullscreen=True, frameless=True, on_top=True,
                                             background_color="#0B0E1A")
        self.overlay.events.closed += lambda: setattr(self, "overlay", None)

    def close_overlay(self) -> None:
        w = getattr(self, "overlay", None)
        self.overlay = None
        if w is not None:
            try:
                w.destroy()
            except Exception:
                pass

    # ------------------------------------------------ app em janela grande
    def open_app(self, page: str = "") -> None:
        """Abre (ou traz para frente) o app completo. Fechar so esconde: abrir de novo e instantaneo."""
        w = getattr(self, "appwin", None)
        if w is None:
            self.appwin = w = webview.create_window(
                "Donnie", url=str(HERE / "app.html"), js_api=self._api, width=1220, height=780,
                min_size=(940, 620), frameless=True, easy_drag=False, background_color="#0B0E1A")
            w.events.closed += lambda: setattr(self, "appwin", None)
            if page:
                w.events.loaded += lambda: w.evaluate_js(f"go({page!r})")
            return
        try:
            w.show()
            w.restore()
            if page:
                w.evaluate_js(f"go({page!r})")
        except Exception:
            jv.log.exception("abrindo o app")

    def shutdown(self) -> None:
        self._bd_stop.set()
        if getattr(self, "tray", None):
            self.tray.stop()
        self.assistant.stop()
        self.luz.stop()
        time.sleep(0.3)
        for w in (getattr(self, "appwin", None), getattr(self, "overlay", None), self.panel):
            try:  # todas as janelas: se uma ficar aberta, o processo nao termina
                if w:
                    w.destroy()
            except Exception:
                pass
        threading.Timer(4.0, lambda: os._exit(0)).start()  # garantia: nada segura o processo

    def _ligar_soltar(self) -> None:
        """Arquivos soltos em qualquer lugar do painel entram na prateleira (caminho completo vem do pywebview)."""
        from webview.dom import DOMEventHandler

        def soltou(e) -> None:
            try:
                fs = (e.get("dataTransfer") or {}).get("files") or []
                self.prateleira.add([f.get("pywebviewFullPath") for f in fs if f.get("pywebviewFullPath")])  # sem evaluate_js aqui: a lista se atualiza sozinha
            except Exception:
                jv.log.exception("soltar na prateleira")

        try:
            # so o drop vai ao Python; dragover/dragenter ficam so no JS (um handler Python por dragover travou o painel)
            self.panel.dom.document.events.drop += DOMEventHandler(soltou, True, True)
        except Exception:
            jv.log.exception("ligar soltar")

    def start(self) -> None:
        api = self._api = Api(self)
        self.panel = webview.create_window(
            "Donnie", url=str(HERE / "painel.html"), js_api=api, width=PANEL_W, height=PANEL_H,
            frameless=True, easy_drag=False, on_top=True, hidden=True, resizable=False,
            transparent=True, background_color="#000000", x=-4000, y=-4000)  # nasce fora da tela
        self._want_visible = False
        self.pagina = "p-agora"
        self.panel.events.loaded += self._ligar_soltar  # solta arquivos no painel -> prateleira
        self._panel_lock = threading.RLock()
        self.panel.events.shown += self._on_shown
        self.panel.events.loaded += self._on_shown  # o "mostrar sozinho" do pywebview acontece no carregamento
        threading.Thread(target=self.luz.run, daemon=True).start()
        threading.Thread(target=pc.contar_tela, args=(self._bd_stop,), name="tempo-de-tela", daemon=True).start()
        self.tarefas = painel_tarefas.compartilhada()
        self.prateleira = painel_prateleira.Prateleira()
        threading.Thread(target=lambda: (time.sleep(20), painel_busca.varrer_discos()), name="busca-discos", daemon=True).start()
        self.clip = painel_clip.Historico(lambda: bool(self.assistant.settings.get("clip_on", True)))
        threading.Thread(target=self.clip.vigiar, args=(self._bd_stop,), name="copiados", daemon=True).start()
        threading.Thread(target=self._avisos_volume, name="avisos-volume", daemon=True).start()
        threading.Thread(target=self._vigia_tarefas, name="vigia-tarefas", daemon=True).start()
        threading.Thread(target=self._atalho_busca, name="atalho-busca", daemon=True).start()
        threading.Thread(target=self.assistant.run, daemon=True).start()

        def watch_open() -> None:  # atalho "Abrir app do Donnie" cria este arquivo
            flag = ROOT / "ABRIR_APP"
            while not self._bd_stop.is_set():
                if flag.exists():
                    try:
                        page = flag.read_text(encoding="utf-8").strip()
                        flag.unlink()
                    except Exception:
                        page = ""
                    if page == "painel":
                        self.toggle_panel()
                    else:
                        self.open_app(page)
                brief = ROOT / "BOM_DIA"  # atalho "Bom dia do Donnie"
                if brief.exists():
                    try:
                        brief.unlink()
                    except Exception:
                        pass
                    self.assistant.briefing("app")
                time.sleep(0.7)

        threading.Thread(target=watch_open, name="abrir-app", daemon=True).start()

        import tray  # icone na bandeja: clique abre o app; botao direito tem o "Sair"

        a = self.assistant
        self.tray = tray.Tray(
            ROOT / "jarvis.ico", "Donnie", lambda: self.open_app(),
            [("Abrir o Donnie", lambda: self.open_app()),
             ("Painel rápido", self.toggle_panel),
             (lambda: "Ligar o microfone" if a.settings.get("muted") else "Pausar o microfone", self.toggle_mute),
             ("Bom dia: o que aconteceu?", lambda: a.briefing("app")),
             None,
             ("Sair do Donnie", self.shutdown)])
        threading.Thread(target=self.tray.run, name="bandeja", daemon=True).start()
        threading.Thread(target=self._backdrop_loop, daemon=True).start()

        def after_start() -> None:
            if not self.assistant.settings.get("onboarded"):  # primeira vez: abre o painel no passo a passo
                def first_run() -> None:
                    while self.assistant.state == jv.INICIANDO:
                        time.sleep(0.5)
                    time.sleep(1.0)
                    if not self.panel_visible:
                        self.toggle_panel()

                threading.Thread(target=first_run, daemon=True).start()
            # garantia: se o painel ficou "visivel" sem ninguem pedir, esconde (nao renderiza a toa)
            for _ in range(10):
                time.sleep(1.0)
                if not getattr(self, "_want_visible", False):
                    try:
                        hwnd = self._hwnd_of_panel()
                        if ctypes.windll.user32.IsWindowVisible(hwnd):
                            self._setup_window()
                            self.panel.hide()
                    except Exception:
                        pass
            if os.environ.get("JARVIS_TEST_BRIEF"):  # so para testes automaticos
                def run_brief() -> None:
                    while self.assistant.state == jv.INICIANDO:
                        time.sleep(0.5)
                    self.assistant.briefing("teste", speak=False)

                threading.Thread(target=run_brief, daemon=True).start()
            test_mode = os.environ.get("JARVIS_TEST_MODE")  # so para testes automaticos
            if test_mode:
                def run_test() -> None:
                    while self.assistant.state == jv.INICIANDO:
                        time.sleep(0.5)
                    self.assistant.set_mode(test_mode)
                    secs = float(os.environ.get("JARVIS_TEST_SECS", "40"))
                    time.sleep(secs)
                    self.assistant.finish_recording()

                threading.Thread(target=run_test, daemon=True).start()
            if os.environ.get("JARVIS_HUD_OPEN"):  # usado para testar o painel
                time.sleep(3.0)
                self.toggle_panel()
                page = os.environ.get("JARVIS_HUD_PAGE")  # p-agora, p-feed, p-modos, p-mem, p-ajustes
                if page:
                    time.sleep(1.2)
                    self.panel.evaluate_js(f"go('{page}')")

        # o WebView2 guarda app.html/painel.html no cache HTTP e mostra a tela velha depois de uma atualizacao;
        # so o cache de paginas sai (localStorage e logins ficam)
        shutil.rmtree(ROOT / ".webview" / "EBWebView" / "Default" / "Cache", ignore_errors=True)
        webview.start(after_start, private_mode=False, storage_path=str(ROOT / ".webview"))
        self._bd_stop.set()
        self.assistant.stop()
        self.luz.stop()


class Api:
    """Funcoes chamadas pelo painel (window.pywebview.api.*)."""

    def __init__(self, app: App) -> None:
        self._app = app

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

    def status(self) -> dict:
        a = self._app.assistant
        return {
            "state": a.state,
            "level": round(float(a.level), 3),
            "info": self._app.info,
            "turns": self._app.turns[-6:],
            "settings": {k: v for k, v in a.settings.items()
                         if not k.startswith(("hud_", "_")) and k not in ("imap", "ics_urls", "email_accounts")},
            "settings_rev": self._app.settings_rev,
            "pending_count": self._pending_count(),
            "mode": a.mode,
            "recording": a.recording is not None,
            "finalizing": a.finalizing,
            "alarm": a.alarm.status(),
            "groq": __import__("nuvem").status(),
            "gemini": __import__("nuvem").status("gemini"),
        }

    def _pending_count(self) -> int:
        now = time.monotonic()  # cache curto: o painel pergunta varias vezes por segundo
        if now - getattr(self, "_pc_t", 0) > 1.0:
            self._pc = len(self._app.assistant.events.pending())
            self._pc_t = now
        return self._pc

    def models(self) -> list[str]:
        return jv.list_models()

    # ---------------- aprender meu jeito de falar
    def voice_status(self) -> dict:
        a = self._app.assistant
        st = a.learner.status()
        name = a.whisper_name or a.settings.get("whisper_model")
        st.update({
            "mic_active": not a.settings.get("muted") and a.state not in (jv.INICIANDO, jv.ERRO),
            "stt": f"{'Rápido' if name == 'base' else 'Preciso'}, no processador",
            "last_stt_ts": a.last_stt_ts,
            "mic": a.settings.get("mic_device") or "Padrão do Windows",
        })
        return st

    def mics(self) -> list[str]:
        return jv.list_mics()

    def insights(self) -> list[dict]:
        return self._app.assistant.learner.insights()

    def categories(self) -> dict:
        from voz_aprendizado import CATEGORIES

        return CATEGORIES

    def update_insight(self, iid: int, text: str, category: str | None = None) -> bool:
        return self._app.assistant.learner.update_insight(int(iid), text, category)

    def add_insight(self, category: str, text: str) -> bool:
        return self._app.assistant.learner.add_insight(category, text)

    def delete_insight(self, iid: int) -> bool:
        return self._app.assistant.learner.delete_insight(int(iid))

    def clear_learning(self) -> None:
        self._app.assistant.learner.clear_all()
        self._app.assistant.events.resolve_kind("aprendizado", "revisao")
        self._app.assistant.events.add("sistema", "Aprendizado apagado", "Tudo o que eu tinha aprendido foi removido.")

    # ---------------- feed
    def feed(self, kind: str = "", limit: int = 60, before: float | None = None) -> list[dict]:
        return self._app.assistant.events.list(limit=limit, kind=kind or "", before=before)

    def pending(self) -> list[dict]:
        return self._app.assistant.events.pending()

    def resolve(self, eid: int) -> None:
        self._app.assistant.events.resolve(int(eid))

    def reviewed_memory(self) -> None:
        """Abriu a Memoria: a pendencia de revisao some."""
        self._app.assistant.events.resolve_kind("aprendizado", "revisao")

    def clear_feed(self) -> None:
        self._app.assistant.events.clear()

    # ---------------- modos
    def modes(self) -> list[dict]:
        import modos

        a = self._app.assistant
        return [{"id": k, "nome": v["nome"], "desc": v["desc"], "active": a.mode == k,
                 "opts": modos.mode_options(a.settings, k)} for k, v in modos.MODES.items()]

    def set_mode(self, mode: str) -> None:
        threading.Thread(target=self._app.assistant.set_mode, args=(mode,), daemon=True).start()

    def set_mode_option(self, mode: str, key: str, value) -> None:
        self._app.assistant.set_mode_option(mode, key, value)

    def recording_status(self) -> dict:
        a = self._app.assistant
        rec = a.recording
        out = {"active": rec is not None, "finalizing": a.finalizing, "mode": a.mode}
        if rec:
            out.update({"kind": rec.kind, "elapsed": rec.elapsed, "paused": rec.paused,
                        "count": len(rec.segments), "lines": rec.lines(4),
                        "pc_level": round(a.pc_audio.level, 3) if a.pc_audio else 0.0})
        return out

    def pause_recording(self, on: bool) -> None:
        self._app.assistant.pause_recording(bool(on))

    def finish_recording(self, discard: bool = False) -> None:
        threading.Thread(target=self._app.assistant.finish_recording, args=(bool(discard),), daemon=True).start()

    def open_path(self, path: str) -> bool:
        """Abre uma ata/transcricao (so arquivos dentro da pasta do Donnie)."""
        import os

        import oj_compat

        allowed = [oj_compat.data_dir().resolve(),
                   self._app.assistant.actions.notes_dir().resolve()]  # notas podem estar no Obsidian
        p = Path(path).resolve()
        if not p.exists() or not any(b == p or b in p.parents for b in allowed):
            return False
        os.startfile(str(p))
        return True

    # ---------------- primeira execucao
    def system_check(self) -> dict:
        models = jv.list_models()
        a = self._app.assistant
        has_key = getattr(a, "tts", None) is not None or bool(os.environ.get("ELEVENLABS_API_KEY"))
        return {"ollama": bool(models), "models": models, "model_ok": any(m.startswith("qwen3") for m in models),
                "elevenlabs": has_key, "name": a.name}

    def windows_voices(self) -> list[dict]:
        import voz_windows

        return voz_windows.voices()

    def preview_voice(self, engine: str, voice: str = "") -> None:
        a = self._app.assistant
        old = (a.settings.get("tts_engine"), a.settings.get("windows_voice"), getattr(a, "_win_voice", None))
        a.settings["tts_engine"], a.settings["windows_voice"] = engine, voice
        a._win_voice = voice or None

        def run() -> None:
            try:
                a._say(f"Oi! Eu sou {a.name}. É assim que eu falo.")
            finally:
                a.settings["tts_engine"], a.settings["windows_voice"], a._win_voice = old

        threading.Thread(target=run, daemon=True).start()

    def finish_onboarding(self, data: dict) -> None:
        a = self._app.assistant
        for key in ("wake_word", "tts_engine", "windows_voice", "mic_device"):
            if key in data and data[key] is not None:
                a.update_setting(key, data[key])
        a._win_voice = None
        a.update_setting("learning_autostart", bool(data.get("learning")))
        a.update_setting("learning", bool(data.get("learning")))
        a.update_setting("onboarded", True)
        a.events.add("sistema", f"{a.name} configurado", "Primeira execução concluída.")
        self._app.settings_rev += 1

    # ---------------- acoes
    def actions_info(self) -> dict:
        import acoes

        a = self._app.assistant
        perm = {**acoes.DEFAULT_PERM, **(a.settings.get("actions_perm") or {})}
        rems = []
        for r in a.actions.reminders():
            import datetime as _dt

            rems.append({"id": r["id"], "text": r["text"], "when": a.actions._when(_dt.datetime.fromtimestamp(r["due"]))})
        return {
            "enabled": a.settings.get("actions_enabled", True),
            "perm": [{"id": k, "label": acoes.CATEGORY_LABEL[k], "tier": perm.get(k, "perguntar")} for k in acoes.CATEGORY_LABEL],
            "reminders": rems,
            "notes_dir": str(a.actions.notes_dir()),
            "project_roots": "\n".join(a.settings.get("project_roots") or []),
            "project_open": a.settings.get("project_open", "explorer"),
            "delegate_edits": bool(a.settings.get("delegate_edits", False)),
            "projects": len(a.actions.projects()),
        }

    def actions_log(self, n: int = 40) -> list[dict]:
        """As ultimas acoes executadas (acoes.jsonl), a mais recente primeiro."""
        path = self._app.assistant.actions.db_path.parent / "acoes.jsonl"
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-int(n):]
        except OSError:
            return []
        out = []
        for ln in reversed(lines):
            try:
                out.append(json.loads(ln))
            except ValueError:
                continue
        return out

    def set_action_perm(self, cat: str, tier: str) -> None:
        if tier in ("auto", "perguntar", "bloquear"):
            p = dict(self._app.assistant.settings.get("actions_perm") or {})
            p[cat] = tier
            self._app.assistant.update_setting("actions_perm", p)

    def set_notes_dir(self, path: str) -> str:
        p = Path(path.strip().strip('"')) if path.strip() else None
        if p and not p.exists():
            return "Essa pasta não existe."
        self._app.assistant.update_setting("notes_dir", str(p) if p else "")
        return "Salvo."

    def set_project_roots(self, text: str) -> int:
        roots = [r.strip().strip('"') for r in (text or "").splitlines() if r.strip()]
        roots = [r for r in roots if Path(r).exists()]
        self._app.assistant.update_setting("project_roots", roots)
        return len(self._app.assistant.actions.projects())

    def cancel_reminder(self, rid: int) -> None:
        self._app.assistant.actions.cancel(int(rid))

    def stop_alarm(self) -> None:
        self._app.assistant.stop_alarm()

    def snooze_alarm(self, minutes: int = 5) -> None:
        self._app.assistant.snooze_alarm(int(minutes))

    def approve_action(self, eid: int, ok: bool) -> str:
        a = self._app.assistant
        if a._awaiting == int(eid):
            a._awaiting = None
        if ok and a._paused and a._paused.get("eid") == int(eid):
            # fazia parte de um pedido maior: continua em segundo plano e fala o resultado no fim
            threading.Thread(target=lambda: a.say_async(a.resolve_pending(int(eid), True)), daemon=True).start()
            return "Aprovado. Continuando o pedido."
        msg = a.resolve_pending(int(eid), bool(ok))
        if ok:
            a.say_async(msg)
        return msg

    def mcp_info(self) -> list[dict]:
        hub = self._app.assistant.mcp
        on = set(hub.enabled())
        return [{"name": n, "origem": s.get("origem", ""), "command": s.get("command", ""), "on": n in on,
                 "running": bool(hub.servers.get(n) and hub.servers[n].proc and hub.servers[n].proc.poll() is None),
                 "tools": len(hub.servers[n].tools) if n in hub.servers else None}
                for n, s in hub.known().items()]

    def set_mcp(self, name: str, on: bool) -> None:
        a = self._app.assistant
        m = dict(a.settings.get("mcp_enabled") or {})
        m[name] = bool(on)
        a.update_setting("mcp_enabled", m)
        if not on and name in a.mcp.servers:
            a.mcp.servers.pop(name).stop()

    def open_notes(self) -> None:
        import os as _os

        _os.startfile(str(self._app.assistant.actions.notes_dir()))

    # ---------------- bom dia
    def briefing_now(self) -> None:
        self._app.assistant.briefing("pedido")

    def briefing_sources(self) -> list[dict]:
        import bomdia

        on = self._app.assistant.settings.get("briefing_sources") or {}
        return [{"id": k, "nome": v[0], "desc": v[1], "enabled": on.get(k, True) is not False}
                for k, v in bomdia.SOURCES.items()]

    def set_briefing_source(self, sid: str, enabled: bool) -> None:
        s = dict(self._app.assistant.settings.get("briefing_sources") or {})
        s[sid] = bool(enabled)
        self._app.assistant.update_setting("briefing_sources", s)

    def set_ics(self, urls: str) -> int:
        lst = [u.strip() for u in re.split(r"[\s,;]+", urls or "") if u.strip().startswith(("http", "webcal"))]
        self._app.assistant.update_setting("ics_urls", lst)
        return len(lst)

    def set_imap(self, host: str, user: str, password: str = "", port: int = 993) -> dict:
        """A senha (de app) fica criptografada com a conta do Windows; nunca vai para o log."""
        import bomdia

        cfg = dict(self._app.assistant.settings.get("imap") or {})
        cfg.update({"host": (host or "").strip(), "user": (user or "").strip(), "port": int(port or 993)})
        if password:
            cfg["secret"] = bomdia.protect(password)
        if not cfg["host"]:
            cfg = {}
        self._app.assistant.update_setting("imap", cfg)
        return self.test_imap() if cfg else {"ok": True, "msg": "E-mail desligado."}

    def test_imap(self) -> dict:
        import imaplib

        import bomdia

        cfg = self._app.assistant.settings.get("imap") or {}
        if not cfg.get("secret"):
            return {"ok": False, "msg": "Falta a senha de app."}
        try:
            box = imaplib.IMAP4_SSL(cfg["host"], int(cfg.get("port") or 993), timeout=20)
            box.login(cfg["user"], bomdia.unprotect(cfg["secret"]))
            box.logout()
            return {"ok": True, "msg": "Conectado. Só leitura: nada é marcado como lido."}
        except Exception as e:
            return {"ok": False, "msg": f"Não conectou: {type(e).__name__}. Confira o servidor e a senha de app."}

    def email_info(self) -> dict:
        cfg = self._app.assistant.settings.get("imap") or {}
        return {"host": cfg.get("host", ""), "user": cfg.get("user", ""), "has_secret": bool(cfg.get("secret")),
                "ics": "\n".join(self._app.assistant.settings.get("ics_urls") or [])}

    def latest_briefing(self) -> dict:
        items = self._app.assistant.events.list(limit=1, kind="briefing")
        return items[0] if items else {}

    def speak_text(self, text: str) -> None:
        a = self._app.assistant

        def run() -> None:
            try:
                a._set_state(jv.FALANDO)
                a._say(text)
            finally:
                a._set_state(a._idle_state())

        threading.Thread(target=run, daemon=True).start()

    # ---------------- sons
    def sound_packs(self) -> dict:
        import sons

        return sons.PACKS

    def preview_sound(self, pack: str, event: str = "ativou", volume: float | None = None) -> None:
        import sons

        vol = float(volume if volume is not None else self._app.assistant.settings.get("sound_volume", 0.55))
        sons.play(pack, event, vol)

    def consolidate_now(self) -> None:
        self._app.assistant.learner.consolidate_now()

    def set_setting(self, key: str, value) -> None:
        if key in jv.DEFAULTS:
            self._app.assistant.update_setting(key, value)

    def set_groq_key(self, key: str) -> dict:
        return self.set_cloud_key("groq", key)

    def set_cloud_key(self, provider: str, key: str) -> dict:
        """Guarda a chave protegida pelo Windows e testa; a chave nunca volta para a pagina nem vai para o log."""
        import nuvem
        if provider not in nuvem.PROVIDERS:
            return {"ok": False, "msg": "Provedor desconhecido."}
        if not (key or "").strip():
            has = nuvem.has_key(provider)
            return {"ok": has, "msg": "Chave mantida." if has else "Cole a chave antes de salvar."}
        nuvem.save_key(key, provider)
        try:
            nuvem.chat([{"role": "user", "content": "Responda so: ok"}], [], 5, only=provider)
            return {"ok": True, "msg": "Chave salva e testada: " + nuvem.status(provider)["model"]}
        except Exception as e:
            code = getattr(e, "code", None)
            why = "chave recusada" if code in (401, 403) else f"{type(e).__name__}"
            return {"ok": False, "msg": f"Chave salva, mas o teste falhou ({why})."}

    # --- aba Hoje: clima (Open-Meteo, cidade dos Ajustes, cache de 10 min) ---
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

    # --- aba Buscar: programas do Menu Iniciar e arquivos recentes ---
    def busca(self, q: str = "") -> list:
        return painel_busca.buscar(q)

    def busca_conteudo(self, q: str = "") -> list:
        return painel_busca.buscar_conteudo(q)

    def busca_abrir(self, caminho: str, pasta: bool = False) -> bool:
        return painel_busca.abrir(caminho, bool(pasta))

    def busca_icone(self, caminho: str) -> str | None:
        return painel_busca.icone(caminho)

    # --- aba Prateleira: arquivos soltos no painel (so o caminho fica guardado) ---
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

    # --- aba Tarefas: lista com prazo em linguagem normal + bloco de notas ---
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

    # --- aba Copiados: historico da area de transferencia (so texto) ---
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

    # --- aba PC: volume, musica, apps abertos e tempo de tela ---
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

    def anim_stats(self, info: str) -> None:
        jv.log.info("painel anim: %s", info)

    def listen_now(self) -> None:
        self._app.assistant.listen_now()

    def stop_speech(self) -> None:
        self._app.assistant.interrupt_speech()

    def toggle_mute(self) -> None:
        self._app.toggle_mute()

    def new_chat(self) -> None:
        self._app.assistant.clear_history()

    def set_pagina(self, p: str) -> None:
        self._app.pagina = str(p)

    def card_altura(self, h: float = 250) -> None:
        self._app.set_card_altura(max(250.0, min(380.0, float(h))))

    def hide_panel(self) -> None:
        threading.Thread(target=self._app.hide_panel, daemon=True).start()

    def quit(self) -> None:
        threading.Thread(target=self._app.shutdown, daemon=True).start()

    # ------------------------------------------------ app em janela grande
    def open_app(self, page: str = "") -> None:
        self._app.open_app(page)

    def app_window(self, action: str) -> None:
        w = getattr(self._app, "appwin", None)
        if not w:
            return
        if action == "min":
            w.minimize()
        elif action == "max":
            self._maxed = not getattr(self, "_maxed", False)
            w.maximize() if self._maxed else w.restore()
        elif action == "close":
            w.hide()

    def conversation(self, limit: int = 80) -> list[dict]:
        """Linha do tempo: o que voce disse, o que ele respondeu e as acoes que ele fez."""
        ev = self._app.assistant.events.list(limit=300)
        keep = [e for e in ev if e.get("kind") in ("conversa", "acao", "erro")
                and e.get("source") != "aprovacao"][:limit]
        return list(reversed(keep))

    def task(self) -> dict:
        t = self._app.assistant.brain.task
        if not t or time.time() - t["ts"] > 30 * 60:
            return {}
        return {"goal": t["goal"], "log": t["log"][-8:], "question": t.get("question", ""), "done": t.get("done"),
                "ago": round(time.time() - t["ts"])}

    def send_text(self, text: str, speak: bool = False) -> None:
        text = (text or "").strip()
        if text:
            threading.Thread(target=self._app.assistant.ask_text, args=(text, bool(speak)), daemon=True).start()

    def vocab(self) -> list[str]:
        return list(self._app.assistant.settings.get("vocab") or [])

    def set_vocab(self, words: list[str]) -> None:
        clean: list[str] = []
        for w in words or []:
            w = str(w).strip()
            if w and w.lower() not in {c.lower() for c in clean}:
                clean.append(w[:40])
        self._app.assistant.update_setting("vocab", clean[:200])

    def clear_working_memory(self) -> None:
        self._app.assistant.brain.clear()

    # ---------------- cofre do Obsidian (aba Memoria)
    def vault_graph(self) -> dict:
        import cofre

        return cofre.graph(self._app.assistant.settings.get("vault", ""))

    def vault_note(self, rel: str) -> dict:
        import cofre

        return cofre.note(str(rel), self._app.assistant.settings.get("vault", ""))

    def vault_search(self, query: str) -> list:
        import cofre

        return cofre.search(str(query)[:80], self._app.assistant.settings.get("vault", ""))

    def vault_open(self, rel: str) -> bool:
        import cofre

        return cofre.open_in_obsidian(str(rel), self._app.assistant.settings.get("vault", ""))

    def vault_set(self, path: str) -> bool:
        if Path(str(path)).is_dir():
            self._app.assistant.update_setting("vault", str(path))
            return True
        return False

    def working_memory(self) -> dict:
        b = self._app.assistant.brain
        return {"turns": len(b.turns), "task": bool(b.task)}

    # ------------------------------------------------ mente (memoria longa, reflexao, curiosidade, evolucao)
    def mind_info(self) -> dict:
        a = self._app.assistant
        m = a.mind
        pick = lambda kind, n, status=None: [
            {"id": i["id"], "ts": i["ts"], "text": i["text"], "status": i["status"], "source": i["source"],
             "meta": i["meta"]} for i in m.items(kind, limit=n, status=status)]
        return {
            "enabled": a.settings.get("mind_enabled", True), "initiative": a.settings.get("mind_initiative", True),
            "busy": m.busy, "last_reflection": float(m.state("ultima_reflexao", "0") or 0),
            "last_research": float(m.state("ultima_pesquisa", "0") or 0), "counts": m.counts(),
            "who": m.who_am_i(), "who_versions": len(m.items("eu", limit=100)),
            "reflections": pick("reflexao", 30), "changes": pick("mudanca", 20),
            "questions": pick("pergunta", 40, ""), "answered": pick("pergunta", 20, "respondida"),
            "discoveries": pick("descoberta", 30), "facts": pick("fato", 200), "proposals": pick("proposta", 30),
        }

    def mind_docs(self) -> dict:
        m = self._app.assistant.mind
        return {"constitution": m.constitution(), "foundations": m.foundations()}

    def mind_think_now(self) -> str:
        a = self._app.assistant
        if a.mode != "normal":
            return "Agora não: ele não pensa sozinho em modo " + a.mode + "."
        a.mind.think_now()
        return "Ele vai refletir e pesquisar agora (leva uns 30 segundos)."

    def mind_delete(self, iid: int) -> None:
        item = self._app.assistant.mind.get(int(iid))
        if item and item["kind"] in ("fato", "pergunta", "descoberta", "reflexao", "conversa", "mudanca"):
            self._app.assistant.mind.delete(int(iid))

    def mind_add_question(self, text: str) -> None:
        text = (text or "").strip()
        if text:
            self._app.assistant.mind.add("pergunta", text[:300], source="usuario")

    def proposal(self, iid: int, action: str) -> str:
        ev = self._app.assistant.evolution
        try:
            return {"aprovar": ev.approve, "recusar": ev.reject, "aplicar": ev.apply, "desfazer": ev.undo,
                    "descartar": ev.reject}[action](int(iid))
        except KeyError:
            return "Ação desconhecida."
        except Exception as e:
            return f"Não deu certo: {e}"

    def proposal_diff(self, iid: int) -> str:
        return self._app.assistant.evolution.diff(int(iid))

    # ------------------------------------------------ mudancas dos agentes (revisar antes de aplicar)
    def agent_changes(self) -> list[dict]:
        return self._app.assistant.reviews.list()

    def agent_change(self, cid: int, action: str) -> str:
        rv = self._app.assistant.reviews
        try:
            return {"aplicar": rv.apply, "descartar": rv.discard, "desfazer": rv.undo}[action](int(cid))
        except KeyError:
            return "Ação desconhecida."
        except Exception as e:
            return f"Não deu certo: {e}"

    def agent_change_diff(self, cid: int) -> str:
        return self._app.assistant.reviews.diff(int(cid))

    def files(self, kind: str) -> list[dict]:
        """Arquivos que o Donnie gerou: reunioes, aulas, agentes, notas."""
        base = __import__("oj_compat").data_dir()
        folder = {"reunioes": base / "reunioes", "aulas": base / "aulas", "agentes": base / "agentes",
                  "notas": self._app.assistant.actions.notes_dir()}.get(kind)
        if not folder or not folder.exists():
            return []
        items = sorted(folder.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)[:80]
        return [{"name": p.stem.replace("_", " "), "path": str(p), "ts": p.stat().st_mtime} for p in items]

    def read_file(self, path: str) -> str:
        p = Path(path).resolve()
        roots = [__import__("oj_compat").data_dir().resolve(), self._app.assistant.actions.notes_dir().resolve()]
        if p.suffix.lower() != ".md" or not any(str(p).startswith(str(r)) for r in roots):
            return ""  # o app so le o que o proprio Donnie escreveu
        try:
            return p.read_text(encoding="utf-8", errors="replace")[:200_000]
        except Exception:
            return ""

    # ------------------------------------------------ conexoes (e-mail e sincronizacao)
    def _save_accounts(self, accs: list[dict]) -> None:
        self._app.assistant.update_setting("email_accounts", [a for a in accs if not a.get("legacy")])

    def providers(self) -> list[dict]:
        import conexoes

        return [{"id": k, **{x: v[x] for x in ("name", "color", "help", "link", "auth", "host", "port")}}
                for k, v in conexoes.PROVIDERS.items()]

    def email_accounts(self) -> list[dict]:
        import conexoes

        return [conexoes.public(a) for a in conexoes.accounts(self._app.assistant.settings)]

    def add_email(self, provider: str, user: str, password: str = "", host: str = "", port: int = 0,
                  client_id: str = "") -> dict:
        import conexoes

        if not (user or "").strip():
            return {"ok": False, "msg": "Falta o e-mail."}
        acc = conexoes.make_account(provider, user, password, host, port, "", client_id)
        accs = list(self._app.assistant.settings.get("email_accounts") or [])
        accs.append(acc)
        if acc["auth"] == "oauth":
            if not client_id:
                return {"ok": False, "msg": "Falta o ID do aplicativo (cliente) da Azure."}
            self._save_accounts(accs)
            return {"ok": True, "id": acc["id"], "oauth": True, "msg": "Conta criada. Agora faça o login da Microsoft."}
        if not password:
            return {"ok": False, "msg": "Falta a senha de app."}
        res = conexoes.test(acc)
        if res["ok"]:
            self._save_accounts(accs)
        return {**res, "id": acc["id"]}

    def remove_email(self, aid: str) -> None:
        s = self._app.assistant.settings
        if aid == "legacy":
            self._app.assistant.update_setting("imap", {})
            return
        self._save_accounts([a for a in (s.get("email_accounts") or []) if a["id"] != aid])

    def test_email(self, aid: str) -> dict:
        import conexoes

        accs = conexoes.accounts(self._app.assistant.settings)
        acc = next((a for a in accs if a["id"] == aid), None)
        if not acc:
            return {"ok": False, "msg": "Conta não encontrada."}
        res = conexoes.test(acc)
        self._save_accounts(accs)
        return res

    def ms_login_start(self, aid: str) -> dict:
        """Login da Microsoft por codigo: voce entra em microsoft.com/devicelogin e digita o codigo."""
        import conexoes

        accs = list(self._app.assistant.settings.get("email_accounts") or [])
        acc = next((a for a in accs if a["id"] == aid), None)
        if not acc or not (acc.get("oauth") or {}).get("client_id"):
            return {"ok": False, "msg": "Conta sem ID do aplicativo."}
        cid = acc["oauth"]["client_id"]
        r = conexoes.ms_device_start(cid)
        if "device_code" not in r:
            return {"ok": False, "msg": r.get("error_description") or r.get("error") or "A Microsoft recusou o pedido."}
        flows = self.__dict__.setdefault("_ms_flows", {})
        flows[aid] = {"state": "esperando", "msg": ""}

        def poll() -> None:
            end = time.time() + int(r.get("expires_in", 900))
            while time.time() < end:
                time.sleep(int(r.get("interval", 5)))
                tok = conexoes.ms_device_poll(cid, r["device_code"])
                if "access_token" in tok:
                    cur = list(self._app.assistant.settings.get("email_accounts") or [])
                    a = next((x for x in cur if x["id"] == aid), None)
                    if a:
                        conexoes.store_ms_tokens(a, tok)
                        res = conexoes.test(a)
                        self._save_accounts(cur)
                        flows[aid] = {"state": "ok" if res["ok"] else "erro", "msg": res["msg"]}
                    return
                if tok.get("error") not in ("authorization_pending", "slow_down"):
                    flows[aid] = {"state": "erro", "msg": tok.get("error_description", tok.get("error", ""))[:200]}
                    return
            flows[aid] = {"state": "erro", "msg": "O código expirou. Tente de novo."}

        threading.Thread(target=poll, name="login-microsoft", daemon=True).start()
        return {"ok": True, "code": r["user_code"], "url": r.get("verification_uri", "https://microsoft.com/devicelogin")}

    def ms_login_status(self, aid: str) -> dict:
        return self.__dict__.get("_ms_flows", {}).get(aid, {"state": "nenhum", "msg": ""})

    def sync_info(self) -> dict:
        import shutil as _sh

        import conexoes

        s = self._app.assistant.settings
        gh_ok = False
        if _sh.which("gh"):
            try:
                import subprocess as _sp

                gh_ok = _sp.run([_sh.which("gh"), "auth", "status"], capture_output=True, timeout=10,
                                creationflags=0x08000000).returncode == 0
            except Exception:
                pass
        return {"clouds": [{"name": n, "path": str(p)} for n, p in conexoes.cloud_folders()],
                "github": gh_ok, "ics": "\n".join(s.get("ics_urls") or []),
                "weather_city": s.get("weather_city", ""), "weather_name": (s.get("weather_geo") or {}).get("name", "")}

    def open_url(self, url: str) -> None:
        if str(url).startswith("https://"):
            import webbrowser

            webbrowser.open(url)

    # ------------------------------------------------ overlay do bom dia
    def overlay_data(self) -> dict:
        return getattr(self._app, "overlay_payload", None) or {}

    def close_overlay(self) -> None:
        threading.Thread(target=self._app.close_overlay, daemon=True).start()

    def show_last_briefing(self) -> bool:
        """Abre o overlay com o ultimo resumo (sem montar de novo)."""
        b = getattr(self._app.assistant, "last_brief", None)
        if not b:
            ev = self._app.assistant.events.list(limit=1, kind="briefing")
            if not ev:
                return False
            m = ev[0].get("meta") or {}
            b = {"spoken": m.get("spoken", ""), "sections": m.get("sections", []), "metrics": m.get("metrics", {})}
        threading.Thread(target=self._app._brief_overlay, args=({**b, "at_screen": True},), daemon=True).start()
        return True

    def briefing_app(self) -> None:
        self._app.assistant.briefing("app")

    def set_weather_city(self, city: str) -> dict:
        import bomdia

        a = self._app.assistant
        city = (city or "").strip()
        if not city:
            a.update_setting("weather_city", "")
            a.update_setting("weather_geo", {})
            return {"ok": True, "name": ""}
        try:
            geo = bomdia.geocode(city)
        except Exception as e:
            return {"ok": False, "error": f"Sem internet ou serviço fora do ar ({e})"}
        if not geo:
            return {"ok": False, "error": "Não achei essa cidade."}
        a.update_setting("weather_city", city)
        a.update_setting("weather_geo", geo)
        return {"ok": True, "name": geo["name"]}

    def engine_info(self) -> dict:
        a = self._app.assistant
        return {"stt": a.whisper_name, "model": a.settings.get("model") or a.default_model,
                "tts": "ElevenLabs" if getattr(a, "tts", None) else "Voz do Windows",
                "think": a.settings.get("think", "auto"), "mode": a.mode,
                "patience": float(a.settings.get("turn_patience", jv.MAX_PAUSE_S))}


def main() -> None:
    import oj_compat

    oj_compat.data_dir().mkdir(parents=True, exist_ok=True)
    oj_compat.load_env_file(oj_compat.data_dir() / ".env.local")  # chave da ElevenLabs, se houver
    lock = jv.acquire_single_instance()
    if lock is None:
        jv.log.info("ja existe um Donnie ouvindo; saindo")
        sys.exit(0)
    if jv.load_settings().get("webview_gpu", False) is False:
        # painel, app e overlay desenhados na CPU: a placa de video fica so para o Ollama
        # (3 telas azuis no driver da AMD com GPU dividida entre o modelo e janelas aceleradas)
        os.environ.setdefault("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "--disable-gpu --disable-gpu-compositing")
    App().start()


if __name__ == "__main__":
    main()
