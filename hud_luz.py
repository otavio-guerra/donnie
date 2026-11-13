"""A luz do Donnie: um orbe vivo num canto da tela (janela com alpha por pixel).

- Janela Win32 "layered" (UpdateLayeredWindow): brilho suave sobre qualquer fundo,
  e os pixels transparentes deixam o clique passar para o que esta embaixo.
- Sempre no topo, fora da barra de tarefas, nao rouba o foco.
- Quando o Donnie esta ativo (ouvindo, pensando, falando) ou com o mouse em cima,
  uma pilula estilo Dynamic Island se abre ao lado com o estado e o texto.

Cores e tipografia: Vynco Design System 1.0 (Midnight, Vynco Purple, Mint, Ambar).
"""

from __future__ import annotations

import ctypes
import math
import threading
import time
from ctypes import wintypes
from typing import Callable

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

# ---------------------------------------------------------------- paleta Vynco
BRAND = (108, 99, 255)  # #6C63FF
ACCENT = (140, 133, 255)  # #8C85FF
BLUE = (90, 169, 255)  # #5AA9FF
PINK = (244, 114, 182)  # #F472B6
AMBER = (255, 181, 71)  # #FFB547
ORANGE = (255, 138, 101)  # #FF8A65
MINT = (127, 255, 212)  # #7FFFD4
TEAL = (52, 211, 194)  # #34D3C2
RED = (255, 100, 112)  # #FF6470
FAINT = (141, 147, 173)  # #8D93AD
TEXT = (244, 245, 250)  # #F4F5FA
SOFT = (170, 176, 200)  # #AAB0C8
MIDNIGHT = (12, 18, 32)  # #0C1220

# estado -> (cor A, cor B, rotulo, raio base, brilho, velocidade)
LOOK = {
    "iniciando": (FAINT, ACCENT, "INICIANDO", 11, 0.35, 0.8),
    "aguardando": (BRAND, ACCENT, "PRONTO", 10, 0.45, 0.5),
    "ouvindo": (BLUE, ACCENT, "OUVINDO", 14, 1.0, 1.6),
    "entendendo": (ACCENT, PINK, "ENTENDENDO", 13, 0.85, 2.2),
    "pensando": (AMBER, ORANGE, "PENSANDO", 13, 0.9, 2.8),
    "falando": (MINT, TEAL, "RESPONDENDO", 14, 1.0, 1.8),
    "pausado": (FAINT, FAINT, "MICROFONE PAUSADO", 8, 0.15, 0.3),
    "erro": (RED, ORANGE, "ERRO", 12, 0.9, 1.2),
}

W, H = 460, 120  # tela da janela (a maior parte e transparente)
ORB_BOX = 120  # quadrado do orbe, a direita
PILL_H = 50
PILL_MAX_W = 310

# ---------------------------------------------------------------- Win32
user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WS_POPUP = 0x80000000
WS_EX_LAYERED = 0x00080000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
ULW_ALPHA = 0x02
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205
WM_MOUSEACTIVATE = 0x0021
MA_NOACTIVATE = 3
PM_REMOVE = 0x0001
SW_SHOWNOACTIVATE = 4
HWND_TOPMOST = wintypes.HWND(-1)
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x0001, 0x0002, 0x0010

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class WNDCLASSEX(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR),
                ("hIconSm", wintypes.HICON)]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD), ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


class MSG(ctypes.Structure):
    _fields_ = [("hwnd", wintypes.HWND), ("message", wintypes.UINT), ("wParam", wintypes.WPARAM),
                ("lParam", wintypes.LPARAM), ("time", wintypes.DWORD), ("pt", wintypes.POINT)]


user32.DefWindowProcW.restype = LRESULT
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.CreateWindowExW.restype = wintypes.HWND
user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
user32.UpdateLayeredWindow.argtypes = [wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT),
                                       ctypes.POINTER(wintypes.SIZE), wintypes.HDC,
                                       ctypes.POINTER(wintypes.POINT), wintypes.COLORREF,
                                       ctypes.POINTER(BLENDFUNCTION), wintypes.DWORD]
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, wintypes.UINT]
gdi32.CreateDIBSection.restype = wintypes.HBITMAP
gdi32.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.c_void_p, wintypes.UINT,
                                   ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
user32.GetDC.restype = wintypes.HDC
user32.GetDC.argtypes = [wintypes.HWND]


def work_area() -> tuple[int, int, int, int]:
    r = wintypes.RECT()
    user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0)  # SPI_GETWORKAREA
    return r.left, r.top, r.right, r.bottom


# ---------------------------------------------------------------- fontes
def _font(size: int, weight: str) -> ImageFont.FreeTypeFont:
    for path in (r"C:\Windows\Fonts\SegUIVar.ttf", r"C:\Windows\Fonts\segoeui.ttf"):
        try:
            f = ImageFont.truetype(path, size)
            try:
                f.set_variation_by_name(weight)
            except Exception:
                pass
            return f
        except Exception:
            continue
    return ImageFont.load_default()


F_OVER = _font(11, "Semibold")
F_BODY = _font(13, "Regular")


def _ellipsis(text: str, font, max_w: int) -> str:
    if font.getlength(text) <= max_w:
        return text
    while text and font.getlength(text + "…") > max_w:
        text = text[:-1]
    return text.rstrip() + "…"


def _mix(a, b, t):
    return tuple(int(x + (y - x) * t) for x, y in zip(a, b))


# ---------------------------------------------------------------- luz
class Luz:
    """Janela da luz. Rode .run() numa thread propria."""

    def __init__(self, get_status: Callable[[], dict], on_click: Callable[[], None],
                 on_right_click: Callable[[], None], on_moved: Callable[[int, int], None],
                 pos: tuple[int, int] | None = None) -> None:
        self.get_status = get_status
        self.on_click = on_click
        self.on_right_click = on_right_click
        self.on_moved = on_moved
        l, t, r, b = work_area()
        self.x, self.y = pos if pos else (r - W - 12, b - H - 8)
        self.hwnd = None
        self._quit = threading.Event()
        self._pill = 0.0  # 0..1, animacao da pilula
        self._r = 10.0  # raio suavizado
        self._level = 0.0
        self._last_active = 0.0
        self._hover = False
        self._drag = None
        self._alpha = None
        self._t0 = time.monotonic()
        yy, xx = np.mgrid[0:ORB_BOX, 0:ORB_BOX].astype(np.float32)
        c = ORB_BOX / 2
        self._dx, self._dy = xx - c, yy - c
        self._d = np.sqrt(self._dx ** 2 + self._dy ** 2)
        self._ang = np.arctan2(self._dy, self._dx)

    # -------------------------------------------------------- render
    def _orb(self, t: float, st: dict) -> np.ndarray:
        state = st.get("state", "aguardando")
        ca, cb, _, base_r, glow, speed = LOOK.get(state, LOOK["aguardando"])
        lvl = float(st.get("level", 0.0))
        self._level += (lvl - self._level) * 0.35
        target = base_r
        if state == "ouvindo":
            target += 12 * self._level
        elif state == "aguardando":
            target += 4 * self._level
        elif state == "falando":
            target += 3.5 * abs(math.sin(t * 7.0)) + 1.5 * math.sin(t * 2.3)
        target += 0.8 * math.sin(t * 1.4)  # respiracao
        self._r += (target - self._r) * 0.18  # mola
        R = self._r

        d, ang = self._d, self._ang
        ca_ = np.array(ca, np.float32) / 255
        cb_ = np.array(cb, np.float32) / 255
        # corpo: gradiente angular girando entre as duas cores
        mixv = 0.5 + 0.5 * np.sin(ang * 2 + t * speed * 1.7)
        body = ca_[None, None, :] * (1 - mixv[..., None]) + cb_[None, None, :] * mixv[..., None]
        # manchas de luz que orbitam por dentro (efeito Siri)
        for k, (amp, sp) in enumerate(((0.45, 1.0), (0.35, -1.6), (0.25, 2.3))):
            a = t * speed * sp + k * 2.1
            sx, sy = math.cos(a) * R * amp, math.sin(a) * R * amp
            g = np.exp(-(((self._dx - sx) ** 2 + (self._dy - sy) ** 2) / (2 * (R * 0.42) ** 2)))
            col = cb_ if k % 2 == 0 else ca_
            body = body + (col[None, None, :] * 0.55 + 0.25) * g[..., None] * 0.6
        # brilho especular (vidro) no alto a esquerda
        hl = np.exp(-(((self._dx + R * 0.35) ** 2 + (self._dy + R * 0.45) ** 2) / (2 * (R * 0.35) ** 2)))
        body = body + hl[..., None] * 0.35
        body = np.clip(body, 0, 1)
        core = np.clip(R + 0.8 - d, 0, 1)  # disco com antialias
        # aura
        sigma = 6 + 10 * glow
        aura = np.exp(-(np.clip(d - R, 0, None) ** 2) / (2 * sigma ** 2)) * (0.55 * glow)
        aura *= (d > R - 1)
        aura_col = (ca_ * 0.6 + cb_ * 0.4)
        a = core + aura * (1 - core)
        rgb = body * core[..., None] + aura_col[None, None, :] * (aura * (1 - core))[..., None]
        if st.get("learning"):
            # anel mint: o aprendizado passivo esta ligado (sempre visivel)
            ring_r = R + 7
            width = 1.3
            ring = np.exp(-((d - ring_r) ** 2) / (2 * width ** 2)) * 0.85
            if st.get("learning_busy"):  # consolidando: o anel gira em arco
                arc = 0.5 + 0.5 * np.cos(ang - t * 3.0)
                ring *= 0.35 + 0.65 * arc
            mint = np.array(MINT, np.float32) / 255
            rgb = rgb * (1 - ring[..., None]) + mint[None, None, :] * ring[..., None]
            a = a + ring * (1 - a)
        out = np.empty((ORB_BOX, ORB_BOX, 4), np.float32)
        out[..., :3] = rgb  # ja pre-multiplicado
        out[..., 3] = a
        return out

    def _pill_img(self, st: dict, p: float) -> np.ndarray | None:
        if p <= 0.01:
            return None
        state = st.get("state", "aguardando")
        ca, cb, label, *_ = LOOK.get(state, LOOK["aguardando"])
        ease = 1 - (1 - p) ** 3
        pw = int(64 + (PILL_MAX_W - 64) * ease)
        img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ox = W - ORB_BOX // 2  # centro do orbe
        x1 = ox + 30
        x0 = x1 - pw
        y0 = (H - PILL_H) // 2
        y1 = y0 + PILL_H
        # sombra
        sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(sh).rounded_rectangle((x0 + 2, y0 + 6, x1 - 2, y1 + 6), radius=PILL_H // 2,
                                             fill=(0, 0, 0, int(110 * ease)))
        img = Image.alpha_composite(img, sh.filter(ImageFilter.GaussianBlur(9)))
        dr = ImageDraw.Draw(img)
        # corpo de vidro fume (translucido) com leve tinta da cor do estado
        body = _mix((22, 27, 44), ca, 0.08)
        dr.rounded_rectangle((x0, y0, x1, y1), radius=PILL_H // 2, fill=body + (int(212 * ease),))
        # borda especular: clara em cima, some no meio, volta fraca embaixo (Liquid Glass)
        rim = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(rim).rounded_rectangle((x0, y0, x1, y1), radius=PILL_H // 2,
                                              outline=(255, 255, 255, 255), width=1)
        grad = np.ones((H, 1), np.float32)
        ys = (np.arange(H, dtype=np.float32) - y0) / max(PILL_H, 1)
        grad[:, 0] = np.clip(np.where(ys < 0.5, 0.55 - ys * 1.0, 0.05 + (ys - 0.5) * 0.3), 0.04, 0.55)
        ra = np.asarray(rim, dtype=np.float32)
        ra[..., 3] *= grad * ease
        img = Image.alpha_composite(img, Image.fromarray(ra.astype(np.uint8), "RGBA"))
        # reflexo fino no alto, dentro da capsula
        hl = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(hl).rounded_rectangle((x0 + 14, y0 + 2, x1 - 40, y0 + 9), radius=4,
                                             fill=(255, 255, 255, int(16 * ease)))
        img = Image.alpha_composite(img, hl.filter(ImageFilter.GaussianBlur(2)))
        dr = ImageDraw.Draw(img)
        # texto (aparece depois que a pilula abriu)
        ta = max(0.0, (p - 0.45) / 0.55)
        if ta > 0:
            tx = x0 + 22
            maxw = (x1 - 62) - tx
            line = st.get("line") or st.get("info") or "Diga \u201cJarvis\u201d"
            col = _mix(TEXT, ca, 0.0)
            dr.text((tx, y0 + 8), label, font=F_OVER, fill=ca + (int(255 * ta),))
            dr.text((tx, y0 + 24), _ellipsis(line, F_BODY, maxw), font=F_BODY,
                    fill=col + (int(255 * ta),))
        arr = np.asarray(img, dtype=np.float32) / 255
        arr[..., :3] *= arr[..., 3:4]  # pre-multiplica
        return arr

    def _frame(self) -> np.ndarray:
        t = time.monotonic() - self._t0
        st = self.get_status()
        state = st.get("state", "aguardando")
        now = time.monotonic()
        if state not in ("aguardando", "pausado"):
            self._last_active = now
        want = self._hover or self._drag is not None or (now - self._last_active) < 3.5
        self._pill += ((1.0 if want else 0.0) - self._pill) * (0.16 if want else 0.12)
        canvas = self._pill_img(st, self._pill)
        if canvas is None:
            canvas = np.zeros((H, W, 4), np.float32)
        orb = self._orb(t, st)
        oy = (H - ORB_BOX) // 2
        ox = W - ORB_BOX
        dst = canvas[oy:oy + ORB_BOX, ox:ox + ORB_BOX]
        canvas[oy:oy + ORB_BOX, ox:ox + ORB_BOX] = orb + dst * (1 - orb[..., 3:4])
        return canvas

    # -------------------------------------------------------- janela
    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_MOUSEACTIVATE:
            return MA_NOACTIVATE
        if msg == WM_LBUTTONDOWN:
            pt = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            self._drag = (pt.x, pt.y, self.x, self.y, False)
            user32.SetCapture(hwnd)
            return 0
        if msg == WM_MOUSEMOVE and self._drag is not None:
            pt = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            sx, sy, wx, wy, moved = self._drag
            if moved or abs(pt.x - sx) + abs(pt.y - sy) > 5:
                self.x, self.y = wx + pt.x - sx, wy + pt.y - sy
                self._drag = (sx, sy, wx, wy, True)
            return 0
        if msg == WM_LBUTTONUP and self._drag is not None:
            user32.ReleaseCapture()
            moved = self._drag[4]
            self._drag = None
            if moved:
                self.on_moved(self.x, self.y)
            else:
                threading.Thread(target=self.on_click, daemon=True).start()
            return 0
        if msg == WM_RBUTTONUP:
            threading.Thread(target=self.on_right_click, daemon=True).start()
            return 0
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _create(self) -> None:
        self._proc = WNDPROC(self._wndproc)
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSEX()
        wc.cbSize = ctypes.sizeof(WNDCLASSEX)
        wc.lpfnWndProc = self._proc
        wc.hInstance = hinst
        wc.hCursor = user32.LoadCursorW(None, ctypes.c_void_p(32649))  # mao
        wc.lpszClassName = "JarvisLuz"
        user32.RegisterClassExW(ctypes.byref(wc))
        self.hwnd = user32.CreateWindowExW(
            WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
            "JarvisLuz", "Donnie", WS_POPUP, self.x, self.y, W, H, None, None, hinst, None)
        self._screen_dc = user32.GetDC(None)
        self._mem_dc = gdi32.CreateCompatibleDC(self._screen_dc)
        bmi = BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.biWidth, bmi.biHeight, bmi.biPlanes, bmi.biBitCount = W, -H, 1, 32
        self._bits = ctypes.c_void_p()
        self._dib = gdi32.CreateDIBSection(self._mem_dc, ctypes.byref(bmi), 0,
                                           ctypes.byref(self._bits), None, 0)
        gdi32.SelectObject(self._mem_dc, self._dib)
        user32.ShowWindow(self.hwnd, SW_SHOWNOACTIVATE)

    def _present(self, frame: np.ndarray) -> None:
        bgra = (np.clip(frame, 0, 1) * 255).astype(np.uint8)[..., [2, 1, 0, 3]]
        self._alpha = bgra[..., 3]
        frame_buf = np.ascontiguousarray(bgra)  # manter a referencia viva durante a copia
        ctypes.memmove(self._bits, frame_buf.ctypes.data, W * H * 4)
        blend = BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
        pt_dst = wintypes.POINT(int(self.x), int(self.y))
        size = wintypes.SIZE(W, H)
        pt_src = wintypes.POINT(0, 0)
        user32.UpdateLayeredWindow(self.hwnd, self._screen_dc, ctypes.byref(pt_dst), ctypes.byref(size),
                                   self._mem_dc, ctypes.byref(pt_src), 0, ctypes.byref(blend), ULW_ALPHA)

    def _check_hover(self) -> None:
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        lx, ly = pt.x - int(self.x), pt.y - int(self.y)
        inside = 0 <= lx < W and 0 <= ly < H and self._alpha is not None and self._alpha[ly, lx] > 8
        self._hover = bool(inside)

    def orb_center(self) -> tuple[int, int]:
        return int(self.x) + W - ORB_BOX // 2, int(self.y) + H // 2

    def anchor(self) -> tuple[int, int, int, int]:
        """Retangulo do orbe na tela (para posicionar o painel ao lado)."""
        ox = int(self.x) + W - ORB_BOX
        oy = int(self.y) + (H - ORB_BOX) // 2
        return ox, oy, ox + ORB_BOX, oy + ORB_BOX

    def stop(self) -> None:
        self._quit.set()

    def run(self) -> None:
        self._create()
        msg = MSG()
        last_top = 0.0
        while not self._quit.is_set():
            while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            self._check_hover()
            try:
                self._present(self._frame())
            except Exception:
                pass
            now = time.monotonic()
            if now - last_top > 2.0:  # continua por cima mesmo com apps em tela cheia
                user32.SetWindowPos(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
                last_top = now
            time.sleep(1 / 40)
        user32.DestroyWindow(self.hwnd)
