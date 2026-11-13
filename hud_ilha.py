"""Ilha do Jarvis: uma Dynamic Island grudada no canto da tela que voce escolher.

Pilula preta no estilo Apple (sem texto): a luz do Jarvis na esquerda e, quando ele ouve,
pensa ou fala, a pilula se estica com uma mola e mostra a onda de audio na direita, com o
brilho de borda do Apple Intelligence em volta. Alpha por pixel (UpdateLayeredWindow): bordas
suaves e os cliques passam pelo vazio. Nao captura a tela (mais leve e mais estavel).

Cantos: topo-esquerda, topo-centro, topo-direita, baixo-esquerda, baixo-centro, baixo-direita.
Arrastar a ilha e soltar perto de outro canto faz ela grudar la.
"""

from __future__ import annotations

import ctypes
import math
import os
import time

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageGrab

import hud_luz as base
from hud_luz import H, W, _ellipsis, _font, _mix

TEXT = (244, 245, 250)
SOFT = (170, 176, 200)
MIDNIGHT = np.array((12, 18, 32), np.float32) / 255

# estado -> (cor A, cor B, titulo)
LOOK = {
    "iniciando": ((141, 147, 173), (140, 133, 255), "Iniciando"),
    "aguardando": ((108, 99, 255), (140, 133, 255), "Pronto"),
    "ouvindo": ((90, 169, 255), (140, 133, 255), "Ouvindo você"),
    "entendendo": ((140, 133, 255), (244, 114, 182), "Entendendo"),
    "pensando": ((255, 181, 71), (255, 138, 101), "Pensando"),
    "falando": ((127, 255, 212), (52, 211, 194), "Respondendo"),
    "pausado": ((141, 147, 173), (141, 147, 173), "Microfone pausado"),
    "erro": ((255, 100, 112), (255, 138, 101), "Algo deu errado"),
    "gravando": ((255, 84, 104), (255, 138, 101), "Gravando"),
    "gerando": ((255, 181, 71), (140, 133, 255), "Gerando o resumo"),
}
GLOW_STATES = {"ouvindo": 1.0, "falando": 0.85, "entendendo": 0.55, "pensando": 0.5,
               "gravando": 0.35, "gerando": 0.45}

F_TITLE = _font(12, "Semibold")
F_LINE = _font(12, "Regular")

IDLE = 32.0  # altura em repouso (a referencia do painel ao encaixar)
IDLE_W = 92.0  # largura em repouso
ACTIVE_W, ACTIVE_H = 208.0, 38.0  # ouvindo / pensando / falando
REC_W = 150.0  # gravando reuniao/aula
MAX_W = 380.0
PAD = 22.0  # da borda da janela ate a ilha (espaco para o brilho e a sombra)
RIGHT_PAD = PAD
EDGE = 10  # distancia da ilha ate a borda da tela
MARGIN = 30  # area calculada em volta da forma (sombra + brilho)
ANCHORS = ("topo-esquerda", "topo-centro", "topo-direita", "baixo-esquerda", "baixo-centro", "baixo-direita")
BODY = np.array((6, 6, 9), np.float32) / 255  # preto da Dynamic Island

VISIBLE_TO_CAPTURE = os.environ.get("JARVIS_HUD_VISIBLE") == "1"  # so para prints de teste


class ScreenGrabber:
    """Captura rapida de uma regiao da tela (BitBlt direto, ~1 ms) em RGB numpy.

    Janelas marcadas com SetWindowDisplayAffinity(EXCLUDEFROMCAPTURE) nao aparecem.
    """

    def __init__(self) -> None:
        self.w = self.h = 0
        self._screen = base.user32.GetDC(None)
        self._mem = base.gdi32.CreateCompatibleDC(self._screen)
        self._bmp = None
        self._bits = ctypes.c_void_p()

    def _ensure(self, w: int, h: int) -> None:
        if (w, h) == (self.w, self.h):
            return
        bmi = base.BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(base.BITMAPINFOHEADER)
        bmi.biWidth, bmi.biHeight, bmi.biPlanes, bmi.biBitCount = w, -h, 1, 32
        old = self._bmp
        self._bmp = base.gdi32.CreateDIBSection(self._mem, ctypes.byref(bmi), 0, ctypes.byref(self._bits), None, 0)
        base.gdi32.SelectObject(self._mem, self._bmp)
        if old:
            base.gdi32.DeleteObject(old)
        self.w, self.h = w, h

    def grab(self, x: int, y: int, w: int, h: int) -> np.ndarray:
        self._ensure(w, h)
        # SRCCOPY sem CAPTUREBLT: bem mais rapido, e janelas "layered" (como a ilha) ficam de fora
        base.gdi32.BitBlt(self._mem, 0, 0, w, h, self._screen, x, y, 0x00CC0020)
        buf = (ctypes.c_ubyte * (w * h * 4)).from_address(self._bits.value)
        arr = np.frombuffer(buf, np.uint8).reshape(h, w, 4)
        return arr[..., [2, 1, 0]].copy()  # BGRA -> RGB


base.gdi32.BitBlt.argtypes = [base.wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                              base.wintypes.HDC, ctypes.c_int, ctypes.c_int, base.wintypes.DWORD]
base.gdi32.DeleteObject.argtypes = [base.wintypes.HGDIOBJ]


def blur_rgb(rgb: np.ndarray, radius: float = 6) -> np.ndarray:
    """Desfoque em meia resolucao (rapido) devolvido no tamanho original, float 0..1."""
    h, w = rgb.shape[:2]
    img = Image.fromarray(rgb).resize((max(1, w // 2), max(1, h // 2)), Image.BILINEAR)
    img = img.filter(ImageFilter.GaussianBlur(radius)).resize((w, h), Image.BILINEAR)
    return np.asarray(img, np.float32) / 255


class Spring:
    """Mola baseada em tempo (independe da taxa de quadros).

    omega = rapidez, zeta = amortecimento (1 = sem quicar; 0.9 = um toque de vida, como a
    Dynamic Island). Integrada em sub-passos para continuar estavel se um quadro atrasar.
    """

    def __init__(self, x: float, omega: float = 12.0, zeta: float = 0.92) -> None:
        self.x, self.v, self.omega, self.zeta = x, 0.0, omega, zeta

    def step(self, target: float, dt: float) -> float:
        dt = min(dt, 0.1)
        n = max(1, int(dt / 0.008))
        h = dt / n
        for _ in range(n):
            a = self.omega ** 2 * (target - self.x) - 2 * self.zeta * self.omega * self.v
            self.v += a * h
            self.x += self.v * h
        return self.x

    @property
    def moving(self) -> bool:
        return abs(self.v) > 0.5


def ease_to(cur: float, target: float, dt: float, rate: float) -> float:
    """Aproximacao exponencial suave (para opacidades e brilhos)."""
    return cur + (target - cur) * (1 - math.exp(-rate * min(dt, 0.1)))


class Ilha(base.Luz):
    def __init__(self, *a, anchor: str = "baixo-direita", **kw) -> None:
        super().__init__(*a, **kw)
        self.anchor_name = anchor if anchor in ANCHORS else "baixo-direita"
        self.place(self.anchor_name)
        self.sw = Spring(IDLE_W, omega=11.0, zeta=0.80)  # largura: o "respiro" elastico da Dynamic Island
        self.sh = Spring(IDLE, omega=13.0, zeta=0.90)
        report = self.on_moved

        def snap(_x: int, _y: int) -> None:  # soltou depois de arrastar: gruda no canto mais perto
            self.place(self.nearest_anchor())
            report(self.anchor_name)

        self.on_moved = snap
        self.text_a = 0.0
        self.glow_x = 0.0
        self.learn_x = 0.0
        self._last_t = time.monotonic()
        self._hover_until = 0.0
        self._want_fast_bg = False
        self._bg = None
        self._bg_t = 0.0
        self._static_bg = None
        self._bars = np.zeros(5, np.float32)
        yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
        self._X, self._Y = xx, yy

    # ------------------------------------------------ janela
    def _create(self) -> None:
        if VISIBLE_TO_CAPTURE:  # fundo fixo capturado antes da janela existir
            self._static_bg = np.asarray(
                ImageGrab.grab(bbox=(int(self.x), int(self.y), int(self.x) + W, int(self.y) + H),
                               all_screens=True).convert("RGB"), np.float32) / 255
        super()._create()
        if not VISIBLE_TO_CAPTURE:
            pass  # sem SetWindowDisplayAffinity: o BitBlt sem CAPTUREBLT ja ignora janelas layered (a ilha)

    # ------------------------------------------------ canto da tela
    @property
    def halign(self) -> str:
        return self.anchor_name.split("-")[1]  # esquerda | centro | direita

    @property
    def top(self) -> bool:
        return self.anchor_name.startswith("topo")

    def place(self, anchor: str) -> None:
        """Posiciona a janela para a ilha ficar colada no canto escolhido."""
        self.anchor_name = anchor if anchor in ANCHORS else "baixo-direita"
        wl, wt, wr, wb = base.work_area()
        h = self.halign
        self.x = int(wl + EDGE - PAD if h == "esquerda" else wr - W + PAD - EDGE if h == "direita"
                     else (wl + wr) // 2 - W // 2)
        self.y = int(wt + EDGE - PAD if self.top else wb - H + PAD - EDGE)  # a API do Windows quer inteiros
        if self.hwnd:
            base.user32.SetWindowPos(self.hwnd, base.HWND_TOPMOST, int(self.x), int(self.y), 0, 0,
                                     base.SWP_NOSIZE | base.SWP_NOACTIVATE)

    def nearest_anchor(self) -> str:
        """Depois de arrastar: o canto mais perto de onde voce soltou."""
        wl, wt, wr, wb = base.work_area()
        cx, cy = self.x + W / 2, self.y + H / 2
        col = "esquerda" if cx < wl + (wr - wl) / 3 else "direita" if cx > wl + 2 * (wr - wl) / 3 else "centro"
        return ("topo-" if cy < (wt + wb) / 2 else "baixo-") + col

    def shape_center(self, w: float, h: float) -> tuple[float, float]:
        """Centro da pilula dentro da janela: cresce para longe da borda da tela."""
        a = self.halign
        cx = PAD + w / 2 if a == "esquerda" else W - PAD - w / 2 if a == "direita" else W / 2
        cy = PAD + h / 2 if self.top else H - PAD - h / 2
        return cx, cy

    def island_rect(self) -> tuple[int, int, int, int]:
        """Retangulo da ilha em repouso, na tela (o painel se encaixa nele)."""
        cx, cy = self.shape_center(IDLE_W, IDLE)
        x0, y0 = int(self.x + cx - IDLE_W / 2), int(self.y + cy - IDLE / 2)
        return x0, y0, int(x0 + IDLE_W), int(y0 + IDLE)

    def orb_center(self) -> tuple[int, int]:
        x0, y0, x1, y1 = self.island_rect()
        return (x0 + x1) // 2, (y0 + y1) // 2

    # ------------------------------------------------ fundo
    def _backdrop(self, now: float, fast: bool) -> np.ndarray:
        """Ultimo fundo desfocado (atualizado pela thread _bg_loop, sem travar o desenho)."""
        self._want_fast_bg = fast
        if self._static_bg is not None:
            if not hasattr(self, "_static_blur"):
                self._static_blur = blur_rgb((self._static_bg * 255).astype(np.uint8))
            return self._static_blur
        if self._bg is None:  # primeiro quadro
            self._bg = blur_rgb(ScreenGrabber().grab(int(self.x), int(self.y), W, H))
        return self._bg

    def _bg_loop(self) -> None:
        grabber = ScreenGrabber()
        while not self._quit.is_set():
            if self._static_bg is None:
                try:
                    self._bg = blur_rgb(grabber.grab(int(self.x), int(self.y), W, H))
                except Exception:
                    pass
            # modo leve: copia a tela raramente (cada copia passa pela camada grafica do Windows)
            self._quit.wait(0.75 if self._want_fast_bg else 3.0)

    # ------------------------------------------------ quadro
    def _frame(self) -> np.ndarray:
        now = time.monotonic()
        dt = min(now - self._last_t, 1 / 45)  # sem pulo ao sair do repouso
        self._last_t = now
        t = now - self._t0
        st = self.get_status()
        if st.get("anchor") and st["anchor"] != self.anchor_name and self._drag is None:
            self.place(st["anchor"])  # trocado nos ajustes
        state = st.get("state", "aguardando")
        ca, cb, _title = LOOK.get(state, LOOK["aguardando"])
        lvl = float(st.get("level", 0.0))
        self._level = ease_to(self._level, lvl, dt, 9.0)
        if state not in ("aguardando", "pausado"):
            self._last_active = now

        # tamanho: compacta em repouso; estica quando ouve/pensa/fala (sem texto, so luz e onda)
        live = state in ("ouvindo", "entendendo", "pensando", "falando", "gerando")
        if live:
            target_w, target_h = ACTIVE_W, ACTIVE_H
        elif state == "gravando":
            target_w, target_h = REC_W, IDLE + 2
        else:
            target_w, target_h = IDLE_W, IDLE
        if state == "ouvindo":  # respira com a sua voz
            target_w += 10 * self._level
        w = self.sw.step(target_w, dt)
        h = self.sh.step(target_h, dt)
        span = max(target_w - IDLE_W, 1.0)
        progress = float(np.clip((w - IDLE_W) / span, 0, 1)) if target_w > IDLE_W else 0.0
        bars_on = live or state == "gravando"
        self.text_a = ease_to(self.text_a, 1.0 if bars_on and progress > 0.45 else 0.0, dt,
                              12.0 if bars_on else 20.0)
        ta = self.text_a
        self.glow_x = ease_to(self.glow_x, GLOW_STATES.get(state, 0.0) * (0.75 + 0.35 * self._level), dt, 3.0)
        g_amt = self.glow_x
        self.learn_x = ease_to(self.learn_x, 1.0 if st.get("learning") else 0.0, dt, 4.0)
        l_amt = self.learn_x
        self._animating = self.sw.moving or self.sh.moving or abs(ta - (1.0 if bars_on else 0.0)) > 0.01

        canvas = np.zeros((H, W, 4), np.float32)
        cx, cy = self.shape_center(w, h)
        hw, hh = w / 2, h / 2
        x0 = int(max(cx - hw - MARGIN, 0))
        x1 = int(min(cx + hw + MARGIN, W))
        y0 = int(max(cy - hh - MARGIN, 0))
        y1 = int(min(cy + hh + MARGIN, H))
        X = self._X[y0:y1, x0:x1]
        Y = self._Y[y0:y1, x0:x1]

        # SDF da capsula (raio = metade da altura)
        seg = max(hw - hh, 0.0)
        px = np.clip(X, cx - seg, cx + seg)
        dxn, dyn = X - px, Y - cy
        dist = np.sqrt(dxn * dxn + dyn * dyn) + 1e-6
        d = dist - hh
        nx, ny = dxn / dist, dyn / dist

        # sombra macia (da profundidade sobre qualquer fundo)
        ds = np.sqrt(dxn ** 2 + (dyn - 3) ** 2) - hh
        shadow = np.exp(-np.clip(ds, 0, None) ** 2 / (2 * 7 ** 2)) * 0.38
        shadow *= np.clip(d + 0.5, 0, 1)

        # brilho de borda (Apple Intelligence): gira; pensando vira um feixe que corre a borda
        glow_rgb = np.zeros(X.shape + (3,), np.float32)
        glow_a = np.zeros(X.shape, np.float32)
        if g_amt > 0.01:
            ang = np.arctan2(dyn, (X - cx) * (h / max(w, 1)))
            mixv = 0.5 + 0.5 * np.sin(ang * 2 + t * 1.2)
            c1 = np.array(ca, np.float32) / 255
            c2 = np.array(cb, np.float32) / 255
            col = c1 * (1 - mixv[..., None]) + c2 * mixv[..., None]
            spread = 5 + 3.5 * self._level
            ga = np.exp(-np.clip(d, 0, None) ** 2 / (2 * spread ** 2)) * g_amt * 0.62
            if state in ("pensando", "entendendo", "gerando"):
                ga *= 0.35 + 0.65 * (0.5 + 0.5 * np.cos(ang - t * 3.2)) ** 3
            ga *= np.clip(d + 1.0, 0, 1)
            glow_rgb, glow_a = col * ga[..., None], ga

        # corpo: preto profundo com um leve volume (luz no alto) e um filete de luz na borda
        inside = np.clip(0.5 - d, 0, 1)
        top_l = np.clip(1 - (Y - (cy - hh)) / max(h, 1), 0, 1)
        body = BODY + (top_l ** 3)[..., None] * 0.05
        rim = np.exp(-((d + 0.8) ** 2) / (2 * 0.7 ** 2))
        light = np.clip(-ny, 0, 1)
        body = body + (rim * (0.05 + 0.20 * light ** 1.6))[..., None]
        if g_amt > 0.01:  # a borda interna pega a cor do brilho
            body = body + (rim * g_amt * 0.35)[..., None] * (glow_rgb / np.maximum(glow_a[..., None], 1e-3))
        body = np.clip(body, 0, 1)

        out_rgb = glow_rgb.copy()
        out_a = glow_a + shadow * (1 - glow_a)
        out_rgb = body * inside[..., None] + out_rgb * (1 - inside[..., None])
        out_a = inside + out_a * (1 - inside)

        # luz do Jarvis na ponta esquerda
        ox, oy = cx - hw + hh, cy
        orb_r = hh * 0.52
        reach = orb_r * 2.6 + 10
        oy0 = int(max(oy - reach - y0, 0))
        oy1 = int(min(oy + reach - y0, out_a.shape[0]))
        ox0 = int(max(ox - reach - x0, 0))
        ox1 = int(min(ox + reach - x0, out_a.shape[1]))
        sub_rgb, sub_a = self._orb_into(out_rgb[oy0:oy1, ox0:ox1], out_a[oy0:oy1, ox0:ox1],
                                        X[oy0:oy1, ox0:ox1], Y[oy0:oy1, ox0:ox1],
                                        ox, oy, orb_r, ca, cb, t, state, l_amt)
        out_rgb[oy0:oy1, ox0:ox1] = sub_rgb
        out_a[oy0:oy1, ox0:ox1] = sub_a

        # ponto do microfone (como o do iOS): laranja = ouvindo o ambiente; some quando pausado
        mic_on = state not in ("pausado", "erro", "iniciando")
        self._mic_x = ease_to(getattr(self, "_mic_x", 0.0), (1.0 - ta) * (1.0 if mic_on else 0.0), dt, 8.0)
        if self._mic_x > 0.02:
            mx, my = cx + hw - hh * 0.95, cy
            dd = np.sqrt((X - mx) ** 2 + (Y - my) ** 2)
            dot = np.clip(2.9 - dd, 0, 1) * self._mic_x
            halo = np.exp(-dd ** 2 / (2 * 3.2 ** 2)) * 0.35 * self._mic_x
            orange = np.array((255, 159, 10), np.float32) / 255
            out_rgb = out_rgb + orange * halo[..., None] * (1 - out_rgb)
            out_rgb = orange * dot[..., None] + out_rgb * (1 - dot[..., None])

        canvas[y0:y1, x0:x1, :3] = out_rgb
        canvas[y0:y1, x0:x1, 3] = out_a
        if ta > 0.02:
            canvas = self._content(canvas, cx, cy, hw, hh, ta, state, "", "", ca, t)
        return canvas

    def _orb_into(self, rgb, a, X, Y, ox, oy, R, ca, cb, t, state, l_amt):
        lvl = self._level
        if state == "ouvindo":
            R *= 1 + 0.18 * lvl
        elif state == "falando":
            R *= 1 + 0.045 * (0.5 + 0.5 * math.sin(t * 4.2))
        R *= 1 + 0.03 * math.sin(t * 1.5)
        dx, dy = X - ox, Y - oy
        d = np.sqrt(dx * dx + dy * dy)
        ang = np.arctan2(dy, dx)
        c1 = np.array(ca, np.float32) / 255
        c2 = np.array(cb, np.float32) / 255
        speed = {"ouvindo": 1.0, "entendendo": 1.3, "pensando": 1.6, "falando": 1.1}.get(state, 0.35)
        mixv = 0.5 + 0.5 * np.sin(ang * 2 + t * speed * 1.7)
        body = c1 * (1 - mixv[..., None]) + c2 * mixv[..., None]
        for k, (amp, sp) in enumerate(((0.45, 1.0), (0.35, -1.6), (0.25, 2.3))):
            aa = t * speed * sp + k * 2.1
            g = np.exp(-(((dx - math.cos(aa) * R * amp) ** 2 + (dy - math.sin(aa) * R * amp) ** 2)
                         / (2 * (R * 0.42) ** 2)))
            body = body + ((c2 if k % 2 == 0 else c1) * 0.55 + 0.25) * g[..., None] * 0.6
        hl = np.exp(-(((dx + R * 0.35) ** 2 + (dy + R * 0.45) ** 2) / (2 * (R * 0.35) ** 2)))
        body = np.clip(body + hl[..., None] * 0.4, 0, 1)
        core = np.clip(R + 0.6 - d, 0, 1)
        halo = np.exp(-np.clip(d - R, 0, None) ** 2 / (2 * (R * 0.6) ** 2)) * 0.55 * (d > R)
        halo_c = (c1 * 0.6 + c2 * 0.4)
        rgb = rgb + halo_c * halo[..., None] * (1 - rgb)  # brilho somado sobre o vidro
        rgb = body * core[..., None] + rgb * (1 - core[..., None])
        a = core + a * (1 - core)
        if l_amt > 0.02:  # anel mint: aprendizado ligado
            ring = np.exp(-((d - (R + 2.6)) ** 2) / (2 * 0.75 ** 2)) * 0.9 * l_amt
            if state == "aguardando":
                ring *= 0.75 + 0.25 * math.sin(t * 1.2)
            mint = np.array((127, 255, 212), np.float32) / 255
            rgb = mint * ring[..., None] + rgb * (1 - ring[..., None])
            a = ring + a * (1 - ring)
        return rgb, a

    def _content(self, canvas, cx, cy, hw, hh, ta, state, title, line, ca, t):
        """Onda de audio na ponta direita (sem texto: o estado ja esta na cor e no movimento)."""
        n = 7
        gap, bw = 4.6, 3.0
        span = n * gap
        right = cx + hw - hh * 0.95
        bx0 = int(max(right - span - 4, 0))
        bx1 = int(min(right + 6, W))
        by0 = int(max(cy - hh, 0))
        by1 = int(min(cy + hh + 1, H))
        img = Image.new("RGBA", (bx1 - bx0, by1 - by0), (0, 0, 0, 0))
        dr = ImageDraw.Draw(img)
        e = min(ta, 1.0)
        e = e * e * (3 - 2 * e)
        alpha = int(255 * e)
        lvl = self._level
        if len(self._bars) != n:
            self._bars = np.zeros(n, np.float32)
        for i in range(n):
            mid = 1 - abs(i - (n - 1) / 2) / ((n - 1) / 2)  # mais alto no meio, como a onda da Siri
            if state in ("ouvindo", "gravando"):
                target = 0.14 + lvl * (0.45 + 0.55 * mid) * (0.7 + 0.3 * math.sin(t * 7 + i * 1.7))
            elif state == "falando":
                target = 0.2 + (0.25 + 0.4 * mid) * (0.5 + 0.5 * math.sin(t * (4.0 + i * 0.6) + i * 1.3))
            else:  # pensando / entendendo / gerando: uma onda que passa devagar
                target = 0.14 + 0.22 * (0.5 + 0.5 * math.sin(t * 3.0 - i * 0.8)) * (0.6 + 0.4 * mid)
            self._bars[i] += (target - self._bars[i]) * 0.2
            bh = max(3.0, float(self._bars[i]) * hh * 1.5)
            x = right - span + i * gap - bx0
            y = cy - by0
            col = _mix(ca, TEXT, 0.12)
            dr.rounded_rectangle((x, y - bh / 2, x + bw, y + bh / 2), radius=1.5, fill=col + (alpha,))
        arr = np.asarray(img, np.float32) / 255
        a = arr[..., 3:4]
        dst = canvas[by0:by1, bx0:bx1]
        dst[..., :3] = arr[..., :3] * a + dst[..., :3] * (1 - a)
        dst[..., 3:4] = a + dst[..., 3:4] * (1 - a)
        return canvas

    def run(self) -> None:
        try:
            self._run()
        except Exception:
            base_log_exception()  # erro na ilha vai para o log (antes sumia na thread)

    def _run(self) -> None:
        """60 qps enquanto anima, poucos qps parada."""
        self._create()
        import threading

        try:  # timer de 1 ms: sem isso o Windows arredonda cada espera para ~15,6 ms e a animacao engasga
            ctypes.windll.winmm.timeBeginPeriod(1)
        except Exception:
            pass
        # sem captura de tela: a Dynamic Island e preta (mais leve e mais estavel)
        msg = base.MSG()
        last_top = 0.0
        last_render = 0.0
        last_hover = None
        period = 1 / 8
        while not self._quit.is_set():
            tick = time.perf_counter()
            while base.user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, base.PM_REMOVE):
                base.user32.TranslateMessage(ctypes.byref(msg))
                base.user32.DispatchMessageW(ctypes.byref(msg))
            self._check_hover()  # barato: checado a cada ~16 ms mesmo parada
            hover_changed = self._hover != last_hover
            now_p = time.perf_counter()
            if hover_changed or now_p - last_render >= period - 0.002:
                last_hover = self._hover
                last_render = now_p
                try:
                    self._present(self._frame())
                except Exception:
                    base_log_exception()
                now = time.monotonic()
                if now - last_top > 10.0:
                    base.user32.SetWindowPos(self.hwnd, base.HWND_TOPMOST, 0, 0, 0, 0,
                                             base.SWP_NOMOVE | base.SWP_NOSIZE | base.SWP_NOACTIVATE)
                    last_top = now
                animating = getattr(self, "_animating", False)
                busy = animating or self.glow_x > 0.02 or (now - self._last_active) < 3.0
                period = 1 / 40 if animating else (1 / 20 if busy else 1 / 4)  # leve para a GPU
            delay = (1 / 60) - (time.perf_counter() - tick)
            if delay > 0:
                time.sleep(delay)
        try:
            ctypes.windll.winmm.timeEndPeriod(1)
        except Exception:
            pass
        base.user32.DestroyWindow(self.hwnd)


def base_log_exception() -> None:
    import logging

    logging.getLogger("jarvis_voz").exception("ilha: falha ao desenhar")
