//! Ilha do Donnie em Rust: o mesmo desenho do `hud_ilha.py` (pilula preta, luz, brilho de borda e onda),
//! sem Python no caminho de cada quadro. O Donnie conversa por linhas de texto:
//!   entrada:  `s <estado> <nivel 0..1> <aprendendo 0|1> <canto>`   (e `q` ou fim da entrada = sair)
//!             `a <valor 0..1|-1> <texto>`  (aviso rapido de 1,7 s: "Volume" com barra)
//!             `t <foco|pausa|timer> <fim em segundos unix>` | `t -`   (contagem regressiva na ilha parada)
//! Musica: a propria ilha le o "tocando agora" do Windows (Spotify, YouTube no navegador...), sem o Python.
//!   saida:    `rect x0 y0 x1 y1` (ilha em repouso, na tela) | `click` | `rclick` | `moved <canto>`
#![windows_subsystem = "windows"]

use std::io::{BufRead, Write};
use std::sync::{Arc, Mutex};
use std::time::{Instant, SystemTime, UNIX_EPOCH};

use windows_sys::Win32::Foundation::*;
use windows_sys::Win32::Graphics::Gdi::*;
use windows_sys::Win32::Media::{timeBeginPeriod, timeEndPeriod};
use windows_sys::Win32::System::LibraryLoader::{GetModuleHandleW, GetProcAddress};
use windows_sys::Win32::UI::HiDpi::{SetProcessDpiAwarenessContext, DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE};
use windows_sys::Win32::UI::Input::KeyboardAndMouse::{ReleaseCapture, SetCapture};
use windows_sys::Win32::UI::WindowsAndMessaging::*;

const W: i32 = 460;
const H: i32 = 120;
const IDLE: f32 = 34.0;
const IDLE_W: f32 = 100.0;
const ACTIVE_W: f32 = 226.0;
const ACTIVE_H: f32 = 38.0;
const REC_W: f32 = 150.0;
const TIMER_W: f32 = 170.0;
const MEDIA_W: f32 = 272.0;
const AVISO_W: f32 = 236.0; // aviso rapido (volume, mudo...): a ilha estica um instante
const SIDE: f32 = 14.0; // respiro entre a borda da pilula e o que vai dentro
const ORB_K: f32 = 0.38; // raio da luz = meia altura x isto
const BODY_A: f32 = 1.0; // corpo opaco: preto absoluto, igual ao painel aberto e a moldura do monitor
const GLUE_R: f32 = 13.0; // raio dos cantos de baixo quando colada no topo
const PAD: f32 = 22.0;
const EDGE: i32 = 10;
const MARGIN: f32 = 30.0;
const BODY: [f32; 3] = [0.0, 0.0, 0.0];
const TEXT: [f32; 3] = [245.0, 245.0, 245.0];
const ANCHORS: [&str; 6] = ["topo-esquerda", "topo-centro", "topo-direita", "baixo-esquerda", "baixo-centro", "baixo-direita"];

fn look(state: &str) -> ([f32; 3], [f32; 3]) {
    let (a, b) = match state {
        "iniciando" => ((150, 150, 150), (110, 110, 110)),
        "ouvindo" => ((127, 255, 212), (255, 255, 255)),
        "entendendo" => ((235, 235, 235), (255, 181, 71)),
        "pensando" => ((255, 181, 71), (255, 138, 101)),
        "falando" => ((255, 255, 255), (185, 185, 185)),
        "pausado" => ((120, 120, 120), (120, 120, 120)),
        "erro" => ((255, 100, 112), (255, 138, 101)),
        "gravando" => ((255, 84, 104), (255, 138, 101)),
        "gerando" => ((255, 181, 71), (235, 235, 235)),
        _ => ((235, 235, 235), (170, 170, 170)),
    };
    let f = |c: (u8, u8, u8)| [c.0 as f32, c.1 as f32, c.2 as f32];
    (f(a), f(b))
}

fn glow_of(state: &str) -> f32 {
    match state {
        "ouvindo" => 1.0,
        "falando" => 0.85,
        "entendendo" => 0.55,
        "pensando" => 0.5,
        "gravando" => 0.35,
        "gerando" => 0.45,
        _ => 0.0,
    }
}

// ------------------------------------------------ animacao (iguais ao Python)
struct Spring { x: f32, v: f32, omega: f32, zeta: f32 }

impl Spring {
    fn step(&mut self, target: f32, dt: f32) -> f32 {
        let dt = dt.min(0.1);
        let n = ((dt / 0.008) as i32).max(1);
        let h = dt / n as f32;
        for _ in 0..n {
            let a = self.omega * self.omega * (target - self.x) - 2.0 * self.zeta * self.omega * self.v;
            self.v += a * h;
            self.x += self.v * h;
        }
        self.x
    }
    fn moving(&self) -> bool { self.v.abs() > 0.5 }
}

// ------------------------------------------------ morph: a silhueta preta que vira o painel
// Desenhada aqui (sincronizada com o vsync) porque o WebView do painel roda sem GPU e nao anima liso.
// O painel so aparece depois, com o conteudo; a silhueta some quando ele ja esta por cima.
const OV: i32 = 28; // folga para a mola passar do tamanho (esquerda e direita)
const CLOSE_X: (f32, f32) = (28.0, 0.75); // (omega, zeta) da largura ao fechar
const CLOSE_Y: (f32, f32) = (25.0, 0.90); // e da altura
const CLOSE_DELAY_X: f32 = 0.10; // a largura espera: o cartao vira uma barra larga e baixa antes de afunilar (entrada ao contrario)
const OVB: i32 = 64; // idem embaixo (a altura passa mais, ~10% de 600 px)

struct Morph {
    hwnd: HWND, mem: HDC, dib: HBITMAP, bits: *mut u8, mw: i32, mh: i32,
    card: [f32; 4], isl: [f32; 4], sx: Spring, sy: Spring, tgt: f32, t: f32,
    active: bool, panel_up: bool, shown: bool, fade: f32, leaving: bool, hide_island: bool, hold: bool, hold_t: f32,
}

/// Silhueta preta com o topo reto (colado na borda) e so os cantos de baixo redondos, alfa em `buf` (BGRA pre-multiplicado).
fn raster(buf: &mut [u8], mw: i32, mh: i32, cx: f32, hw: f32, ty: f32, by: f32, rb: f32) {
    let x0 = ((cx - hw).floor() as i32 - 1).max(0);
    let x1 = ((cx + hw).ceil() as i32 + 1).min(mw);
    let y1 = (by.ceil() as i32 + 1).min(mh);
    for y in 0..y1.max(0) {
        let yf = y as f32 + 0.5;
        let at = clamp01(yf - ty + 0.5);
        if at <= 0.0 { continue; }
        let straight = yf < by - rb;
        for x in x0..x1 {
            let xf = x as f32 + 0.5;
            let d = if straight { (xf - cx).abs() - hw } else {
                let qx = (xf - cx).abs() - (hw - rb);
                let qy = yf - (by - rb);
                qx.max(0.0).hypot(qy.max(0.0)) + qx.max(qy).min(0.0) - rb
            };
            let a = clamp01(0.5 - d) * at;
            if a > 0.0 { buf[((y * mw + x) * 4 + 3) as usize] = (a * 255.0) as u8; }
        }
    }
}

impl Morph {
    unsafe fn new(hwnd: HWND, screen: HDC) -> Morph {
        Morph { hwnd, mem: CreateCompatibleDC(screen), dib: std::ptr::null_mut(), bits: std::ptr::null_mut(), mw: 0, mh: 0,
                card: [0.0; 4], isl: [0.0; 4], sx: Spring { x: 0.0, v: 0.0, omega: 21.4, zeta: 0.61 },
                sy: Spring { x: 0.0, v: 0.0, omega: 17.3, zeta: 0.60 }, tgt: 0.0, t: 0.0, active: false, panel_up: false, shown: false, fade: 0.0, leaving: false, hide_island: false, hold: false, hold_t: 0.0 }
    }

    unsafe fn command(&mut self, open: bool, rects: Option<[f32; 8]>) {
        if let Some(r) = rects {
            self.card = [r[0], r[1], r[2], r[3]];
            self.isl = [r[4], r[5], r[6], r[7]];
            let (mw, mh) = ((r[2] - r[0]) as i32 + 2 * OV, (r[3] - r[1]) as i32 + OVB);
            if (mw, mh) != (self.mw, self.mh) && mw > 0 && mh > 0 {
                let mut bmi: BITMAPINFO = std::mem::zeroed();
                bmi.bmiHeader.biSize = std::mem::size_of::<BITMAPINFOHEADER>() as u32;
                bmi.bmiHeader.biWidth = mw;
                bmi.bmiHeader.biHeight = -mh;
                bmi.bmiHeader.biPlanes = 1;
                bmi.bmiHeader.biBitCount = 32;
                let mut bits: *mut core::ffi::c_void = std::ptr::null_mut();
                let dib = CreateDIBSection(self.mem, &bmi, DIB_RGB_COLORS, &mut bits, std::ptr::null_mut(), 0);
                SelectObject(self.mem, dib);
                if !self.dib.is_null() { DeleteObject(self.dib); }
                self.dib = dib; self.bits = bits as *mut u8; self.mw = mw; self.mh = mh;
            }
        }
        if self.bits.is_null() { return; }
        if open {
            if !self.active {
                self.sx = Spring { x: 0.0, v: 0.0, omega: 21.4, zeta: 0.61 };
                self.sy = Spring { x: 0.0, v: 0.0, omega: 17.3, zeta: 0.60 };
                self.t = 0.0;
                self.fade = 0.0;
            } else {
                self.sx.omega = 21.4; self.sx.zeta = 0.61; self.sy.omega = 17.3; self.sy.zeta = 0.60;
            }
            self.tgt = 1.0;
            self.panel_up = false;
            self.leaving = false;
            self.hold = false;
        } else {
            if !self.active { self.sx.x = 1.0; self.sy.x = 1.0; self.sx.v = 0.0; self.sy.v = 0.0; self.fade = 1.0; }
            self.leaving = false;
            // saida = entrada ao contrario: a altura recolhe primeiro e a largura vem logo atras (quase sem passar do ponto)
            self.sx.omega = CLOSE_X.0; self.sx.zeta = CLOSE_X.1; self.sy.omega = CLOSE_Y.0; self.sy.zeta = CLOSE_Y.1;
            self.hold = true; // segura no tamanho cheio ate o painel sair da frente (x 3)
            self.hold_t = 0.0;
            self.t = 0.0;
            self.tgt = 0.0;
        }
        self.active = true;
    }

    /// Um quadro. Devolve 0 (rodando), 1 (abriu e o painel ja esta por cima) ou 2 (voltou a ser a ilha).
    unsafe fn frame(&mut self, dt: f32, screen: HDC) -> u8 {
        if self.hold { self.hold_t += dt; if self.hold_t > 0.3 { self.hold = false; self.t = 0.0; } } // seguranca se o x 3 se perder
        let dt = if self.hold { 0.0 } else { dt };
        self.t += dt;
        let open = self.tgt > 0.5;
        // a silhueta aparece/some em ~90 ms por cima da ilha: o orbe nao some de estalo
        if open { self.fade = (self.fade + dt / 0.09).min(1.0); }
        else {
            if self.sx.x < 0.06 && self.sy.x < 0.06 { self.leaving = true; }
            if self.leaving { self.fade = (self.fade - dt / 0.16).max(0.0); }
        }
        self.hide_island = if open { self.fade >= 1.0 } else { !self.leaving };
        if open {
            self.sx.step(self.tgt, dt);
            if self.t >= 0.05 { self.sy.step(self.tgt, dt); } // a altura sai um pouco depois: da o esticar
        } else {
            self.sy.step(self.tgt, dt);
            if self.t >= CLOSE_DELAY_X { self.sx.step(self.tgt, dt); } // na volta e a largura que vem depois
        }
        let (px, py) = (self.sx.x, self.sy.x);
        let lerp = |a: f32, b: f32, k: f32| a + (b - a) * k;
        let (l, r) = (lerp(self.isl[0], self.card[0], px), lerp(self.isl[2], self.card[2], px));
        let (t, b) = (lerp(self.isl[1], self.card[1], py), lerp(self.isl[3], self.card[3], py));
        let rf = 30.0 * (self.card[2] - self.card[0]) / 560.0; // = --r do CSS (30 px) na largura do cartao
        let rb = 13.0 + (rf - 13.0) * clamp01(py);
        let (wl, wt) = (self.card[0] - OV as f32, self.card[1]);
        let (mw, mh) = (self.mw, self.mh);
        std::ptr::write_bytes(self.bits, 0, (mw * mh * 4) as usize);
        let px_buf = std::slice::from_raw_parts_mut(self.bits, (mw * mh * 4) as usize);
        raster(px_buf, mw, mh, (l + r) / 2.0 - wl, (r - l) / 2.0, t - wt, b - wt, rb);
        let blend = BLENDFUNCTION { BlendOp: AC_SRC_OVER as u8, BlendFlags: 0, SourceConstantAlpha: (self.fade * self.fade * (3.0 - 2.0 * self.fade) * 255.0) as u8, AlphaFormat: AC_SRC_ALPHA as u8 };
        let dst = POINT { x: wl.round() as i32, y: wt.round() as i32 };
        let size = SIZE { cx: mw, cy: mh };
        let src = POINT { x: 0, y: 0 };
        UpdateLayeredWindow(self.hwnd, screen, &dst, &size, self.mem, &src, 0, &blend, ULW_ALPHA);
        if !self.shown {
            SetWindowPos(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW);
            self.shown = true;
        }
        let settled = (self.sx.x - self.tgt).abs() < 0.003 && (self.sy.x - self.tgt).abs() < 0.003
            && self.sx.v.abs() < 0.05 && self.sy.v.abs() < 0.05;
        if (open && settled && self.panel_up) || (!open && self.leaving && self.fade <= 0.0) {
            ShowWindow(self.hwnd, SW_HIDE);
            self.active = false;
            self.shown = false;
            return if open { 1 } else { 2 };
        }
        0
    }
}

fn ease_to(cur: f32, target: f32, dt: f32, rate: f32) -> f32 {
    cur + (target - cur) * (1.0 - (-rate * dt.min(0.1)).exp())
}

fn clamp01(v: f32) -> f32 { v.clamp(0.0, 1.0) }
fn mix3(a: [f32; 3], b: [f32; 3], t: f32) -> [f32; 3] { [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t] }
fn norm(c: [f32; 3]) -> [f32; 3] { [c[0] / 255.0, c[1] / 255.0, c[2] / 255.0] }

// ------------------------------------------------ estado vindo do Donnie
#[derive(Clone)]
struct Status { aviso: Option<(String, f32, f64)>, state: String, level: f32, learning: bool, anchor: String, timer: Option<(String, f64)>,
                media: Option<(String, bool)>, hidden: bool, mode: String,
    mcmd: Option<(bool, Option<[f32; 8]>)>, mup: bool, mgo: bool } // ("Artista - Titulo", e Spotify?)

struct Ilha {
    hwnd: HWND,
    glass: HWND,
    glass_rect: (i32, i32, i32, i32),
    hit: (i32, i32, i32, i32),
    clickthru: bool,
    x: i32,
    y: i32,
    anchor: String,
    sw: Spring,
    sh: Spring,
    level: f32,
    text_a: f32,
    timer_a: f32,
    aviso_a: f32,
    acache: (String, Vec<u8>, i32, i32),
    media_a: f32,
    mcache: (String, Vec<u8>, i32, i32),
    tcache: (String, Vec<u8>, i32, i32),
    glow_x: f32,
    learn_x: f32,
    mic_x: f32,
    dot: [f32; 3],
    bars: [f32; 7],
    last_active: f32,
    animating: bool,
    t0: Instant,
    last_t: f32,
    drag: Option<(i32, i32, i32, i32, bool)>,
    canvas: Vec<f32>, // rgba, W*H*4
}

static mut ILHA: *mut Ilha = std::ptr::null_mut();

fn say(line: &str) {
    let mut out = std::io::stdout().lock();
    let _ = writeln!(out, "{line}");
    let _ = out.flush();
}

fn work_area() -> RECT {
    let mut r = RECT { left: 0, top: 0, right: 0, bottom: 0 };
    unsafe { SystemParametersInfoW(SPI_GETWORKAREA, 0, &mut r as *mut _ as *mut _, 0) };
    r
}

impl Ilha {
    fn halign(&self) -> &str { self.anchor.split('-').nth(1).unwrap_or("direita") }
    fn top(&self) -> bool { self.anchor.starts_with("topo") }

    fn place(&mut self, anchor: &str) {
        self.anchor = if ANCHORS.contains(&anchor) { anchor.to_string() } else { "baixo-direita".to_string() };
        let r = work_area();
        let pad = PAD as i32;
        self.x = match self.halign() {
            "esquerda" => r.left + EDGE - pad,
            "direita" => r.right - W + pad - EDGE,
            _ => (r.left + r.right) / 2 - W / 2,
        };
        self.y = if self.top() { r.top } else { r.bottom - H + pad - EDGE }; // topo: encostada na borda
        if !self.hwnd.is_null() {
            unsafe { SetWindowPos(self.hwnd, HWND_TOPMOST, self.x, self.y, 0, 0, SWP_NOSIZE | SWP_NOACTIVATE) };
        }
        let (cx, cy) = self.shape_center(IDLE_W, IDLE);
        let x0 = (self.x as f32 + cx - IDLE_W / 2.0) as i32;
        let y0 = (self.y as f32 + cy - IDLE / 2.0) as i32;
        say(&format!("rect {} {} {} {}", x0, y0, x0 + IDLE_W as i32, y0 + IDLE as i32));
    }

    fn nearest_anchor(&self) -> String {
        let r = work_area();
        let (cx, cy) = (self.x as f32 + W as f32 / 2.0, self.y as f32 + H as f32 / 2.0);
        let wdt = (r.right - r.left) as f32;
        let col = if cx < r.left as f32 + wdt / 3.0 { "esquerda" } else if cx > r.left as f32 + 2.0 * wdt / 3.0 { "direita" } else { "centro" };
        format!("{}-{}", if cy < (r.top + r.bottom) as f32 / 2.0 { "topo" } else { "baixo" }, col)
    }

    fn shape_center(&self, w: f32, h: f32) -> (f32, f32) {
        let cx = match self.halign() {
            "esquerda" => PAD + w / 2.0,
            "direita" => W as f32 - PAD - w / 2.0,
            _ => W as f32 / 2.0,
        };
        let cy = if self.top() { h / 2.0 } else { H as f32 - PAD - h / 2.0 };
        (cx, cy)
    }

    /// Um quadro inteiro no `canvas` (rgb ja multiplicado pelo alpha, como o Python manda ao Windows).
    fn frame(&mut self, st: &Status) {
        let now = self.t0.elapsed().as_secs_f32();
        let dt = (now - self.last_t).min(1.0 / 45.0);
        self.last_t = now;
        let t = now;
        if st.anchor != self.anchor && self.drag.is_none() && !st.anchor.is_empty() {
            let a = st.anchor.clone();
            self.place(&a);
        }
        let state = st.state.as_str();
        let (ca, cb) = look(state);
        self.level = ease_to(self.level, st.level, dt, 9.0);
        let lvl = self.level;
        if state != "aguardando" && state != "pausado" {
            self.last_active = now;
        }
        let live = matches!(state, "ouvindo" | "entendendo" | "pensando" | "falando" | "gerando");
        let unix = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0);
        let aviso = st.aviso.clone().filter(|a| a.2 > unix && matches!(state, "aguardando" | "pausado"));
        let timer = st.timer.as_ref().filter(|_| aviso.is_none() && matches!(state, "aguardando" | "pausado"))
            .map(|(k, due)| (k.clone(), (due - unix).max(0.0)));
        let media = st.media.clone().filter(|_| timer.is_none() && aviso.is_none() && matches!(state, "aguardando" | "pausado"));
        let (mut tw, th) = if live { (ACTIVE_W, ACTIVE_H) } else if state == "gravando" { (REC_W, IDLE + 2.0) }
            else if aviso.is_some() { (AVISO_W, IDLE) }
            else if timer.is_some() { (TIMER_W, IDLE) }
            else if media.is_some() { (MEDIA_W, IDLE) } else { (IDLE_W, IDLE) };
        if state == "ouvindo" {
            tw += 10.0 * lvl;
        }
        let w = self.sw.step(tw, dt);
        let h = self.sh.step(th, dt);
        let span = (tw - IDLE_W).max(1.0);
        let progress = if tw > IDLE_W { clamp01((w - IDLE_W) / span) } else { 0.0 };
        let bars_on = live || state == "gravando";
        self.text_a = ease_to(self.text_a, if bars_on && progress > 0.45 { 1.0 } else { 0.0 }, dt, if bars_on { 12.0 } else { 20.0 });
        let ta = self.text_a;
        self.aviso_a = ease_to(self.aviso_a, if aviso.is_some() && progress > 0.45 { 1.0 } else { 0.0 }, dt, 14.0);
        self.timer_a = ease_to(self.timer_a, if timer.is_some() && progress > 0.45 { 1.0 } else { 0.0 }, dt, 12.0);
        self.media_a = ease_to(self.media_a, if media.is_some() && progress > 0.45 { 1.0 } else { 0.0 }, dt, 12.0);
        self.glow_x = ease_to(self.glow_x, glow_of(state) * (0.75 + 0.35 * lvl), dt, 3.0);
        let g_amt = self.glow_x;
        self.learn_x = ease_to(self.learn_x, if st.learning { 1.0 } else { 0.0 }, dt, 4.0);
        let l_amt = self.learn_x;
        self.animating = self.sw.moving() || self.sh.moving() || (ta - if bars_on { 1.0 } else { 0.0 }).abs() > 0.01
            || (self.aviso_a - if aviso.is_some() { 1.0 } else { 0.0 }).abs() > 0.01
            || (self.timer_a - if timer.is_some() { 1.0 } else { 0.0 }).abs() > 0.01
            || (self.media_a - if media.is_some() { 1.0 } else { 0.0 }).abs() > 0.01;
        let mic_on = !matches!(state, "pausado" | "erro" | "iniciando");
        self.mic_x = ease_to(self.mic_x, (1.0 - ta) * (1.0 - self.timer_a) * (1.0 - self.media_a) * (1.0 - self.aviso_a) * if mic_on { 1.0 } else { 0.0 }, dt, 8.0);

        self.canvas.iter_mut().for_each(|v| *v = 0.0);
        let (cx, cy) = self.shape_center(w, h);
        let (hw, hh) = (w / 2.0, h / 2.0);
        let x0 = (cx - hw - MARGIN).max(0.0) as i32;
        let x1 = ((cx + hw + MARGIN) as i32).min(W);
        let y0 = (cy - hh - MARGIN).max(0.0) as i32;
        let y1 = ((cy + hh + MARGIN) as i32).min(H);
        let seg = (hw - hh).max(0.0);
        let glued = self.top();
        let (c1, c2) = (norm(ca), norm(cb));
        let thinking = matches!(state, "pensando" | "entendendo" | "gerando");

        // luz do Donnie (raio animado como no Python)
        let r0 = hh * ORB_K;
        let (ox, oy) = (cx - hw + SIDE + r0 + 2.0, cy);
        let mut r_orb = r0;
        if state == "ouvindo" {
            r_orb *= 1.0 + 0.18 * lvl;
        } else if state == "falando" {
            r_orb *= 1.0 + 0.045 * (0.5 + 0.5 * (t * 4.2).sin());
        }
        r_orb *= 1.0 + 0.03 * (t * 1.5).sin();
        let reach = r0 * 2.6 + 10.0;
        let speed = match state { "ouvindo" => 1.0, "entendendo" => 1.3, "pensando" => 1.6, "falando" => 1.1, _ => 0.35 };
        let blobs: Vec<(f32, f32, [f32; 3])> = [(0.45f32, 1.0f32), (0.35, -1.6), (0.25, 2.3)].iter().enumerate().map(|(k, &(amp, sp))| {
            let aa = t * speed * sp + k as f32 * 2.1;
            let c = if k % 2 == 0 { c2 } else { c1 };
            (aa.cos() * r_orb * amp, aa.sin() * r_orb * amp, [c[0] * 0.55 + 0.25, c[1] * 0.55 + 0.25, c[2] * 0.55 + 0.25])
        }).collect();
        let halo_c = [c1[0] * 0.6 + c2[0] * 0.4, c1[1] * 0.6 + c2[1] * 0.4, c1[2] * 0.6 + c2[2] * 0.4];
        let mint = norm([127.0, 255.0, 212.0]);
        let orange = norm([255.0, 159.0, 10.0]);
        let (mx, my) = (cx + hw - SIDE - 3.0, cy);
        // cor do ponto: laranja normal, perola em foco, cinza no jogo (a voz fica quieta)
        let dot_t = match st.mode.as_str() { "jogo" => [0.42, 0.42, 0.42], "foco" => [0.93, 0.93, 0.91], _ => orange };
        for c in 0..3 { self.dot[c] = ease_to(self.dot[c], dot_t[c], dt, 6.0); }
        let dot_c = self.dot;
        if (0..3).any(|c| (self.dot[c] - dot_t[c]).abs() > 0.004) { self.animating = true; }

        for py in y0..y1 {
            for px in x0..x1 {
                let (xf, yf) = (px as f32, py as f32);
                // capsula (raio = metade da altura)
                let (d, _ny, ds) = if glued {
                    // retangulo que passa da borda de cima: topo reto, so os cantos de baixo redondos
                    let ext = GLUE_R + 6.0;
                    let (bcy, bhh) = (cy - ext / 2.0, hh + ext / 2.0);
                    let sd = |y: f32| {
                        let qx = (xf - cx).abs() - (hw - GLUE_R);
                        let qy = (y - bcy).abs() - (bhh - GLUE_R);
                        qx.max(0.0).hypot(qy.max(0.0)) + qx.max(qy).min(0.0) - GLUE_R
                    };
                    (sd(yf), ((yf - cy) / hh.max(1.0)).clamp(-1.0, 1.0), sd(yf - 3.0))
                } else {
                    let qx = xf.clamp(cx - seg, cx + seg);
                    let (dxn, dyn_) = (xf - qx, yf - cy);
                    let dist = (dxn * dxn + dyn_ * dyn_).sqrt() + 1e-6;
                    (dist - hh, dyn_ / dist, (dxn * dxn + (dyn_ - 3.0) * (dyn_ - 3.0)).sqrt() - hh)
                };
                let shadow = (-(ds.max(0.0)).powi(2) / (2.0 * 49.0)).exp() * 0.38 * clamp01(d + 0.5);

                let (mut grgb, mut ga) = ([0.0f32; 3], 0.0f32);
                if g_amt > 0.01 {
                    let ang = (yf - cy).atan2((xf - cx) * (h / w.max(1.0)));
                    let col = mix3(c1, c2, 0.5 + 0.5 * (ang * 2.0 + t * 1.2).sin());
                    let spread = 5.0 + 3.5 * lvl;
                    ga = (-(d.max(0.0)).powi(2) / (2.0 * spread * spread)).exp() * g_amt * 0.62;
                    if thinking {
                        ga *= 0.35 + 0.65 * (0.5 + 0.5 * (ang - t * 3.2).cos()).powi(3);
                    }
                    ga *= clamp01(d + 1.0);
                    grgb = [col[0] * ga, col[1] * ga, col[2] * ga];
                }
                let inside = clamp01(0.5 - d);
                let rim = (-((d + 0.8) * (d + 0.8)) / (2.0 * 0.49)).exp();
                let mut rgb = [0.0f32; 3];
                for c in 0..3 {
                    let mut b = BODY[c]; // sem brilho de topo nem fio de luz na borda: preto chapado
                    if g_amt > 0.01 {
                        b += rim * g_amt * 0.35 * (grgb[c] / ga.max(1e-3));
                    }
                    rgb[c] = clamp01(b) * inside * BODY_A + grgb[c] * (1.0 - inside);
                }
                let mut a = inside * BODY_A + (ga + shadow * (1.0 - ga)) * (1.0 - inside);

                // luz do Donnie
                let (dx, dy) = (xf - ox, yf - oy);
                if dx.abs() < reach && dy.abs() < reach {
                    let r = r_orb;
                    let dd = (dx * dx + dy * dy).sqrt();
                    let ang = dy.atan2(dx);
                    let mut body = mix3(c1, c2, 0.5 + 0.5 * (ang * 2.0 + t * speed * 1.7).sin());
                    for &(bx, by, bc) in &blobs {
                        let g = (-((dx - bx).powi(2) + (dy - by).powi(2)) / (2.0 * (r * 0.42).powi(2))).exp() * 0.6;
                        for c in 0..3 { body[c] += bc[c] * g; }
                    }
                    let hl = (-((dx + r * 0.35).powi(2) + (dy + r * 0.45).powi(2)) / (2.0 * (r * 0.35).powi(2))).exp() * 0.4;
                    let core = clamp01(r + 0.6 - dd);
                    let halo = if dd > r { (-(dd - r).powi(2) / (2.0 * (r * 0.6).powi(2))).exp() * 0.55 } else { 0.0 };
                    for c in 0..3 {
                        let bb = clamp01(body[c] + hl);
                        rgb[c] += halo_c[c] * halo * (1.0 - rgb[c]);
                        rgb[c] = bb * core + rgb[c] * (1.0 - core);
                    }
                    a = core + a * (1.0 - core);
                    if l_amt > 0.02 { // anel mint: aprendizado ligado
                        let mut ring = (-((dd - (r + 2.6)).powi(2)) / (2.0 * 0.75 * 0.75)).exp() * 0.9 * l_amt;
                        if state == "aguardando" { ring *= 0.75 + 0.25 * (t * 1.2).sin(); }
                        for c in 0..3 { rgb[c] = mint[c] * ring + rgb[c] * (1.0 - ring); }
                        a = ring + a * (1.0 - ring);
                    }
                }

                // ponto do microfone (laranja, como o do iOS)
                if self.mic_x > 0.02 {
                    let dd = ((xf - mx).powi(2) + (yf - my).powi(2)).sqrt();
                    let dot = clamp01(2.9 - dd) * self.mic_x;
                    let halo = (-dd * dd / (2.0 * 3.2 * 3.2)).exp() * 0.35 * self.mic_x;
                    for c in 0..3 {
                        rgb[c] += dot_c[c] * halo * (1.0 - rgb[c]);
                        rgb[c] = dot_c[c] * dot + rgb[c] * (1.0 - dot);
                    }
                }
                let i = ((py * W + px) * 4) as usize;
                self.canvas[i..i + 3].copy_from_slice(&rgb);
                self.canvas[i + 3] = a;
            }
        }
        // o vidro do Windows 11 tem cantos de 8 px: encolhe o bastante para caber dentro da curva da pilula
        let radius = if glued { GLUE_R } else { hh };
        let ins = ((radius - 8.0).max(0.0) * 0.42).ceil() as i32 + 1;
        self.update_glass(self.x + (cx - hw).round() as i32 + ins, self.y + if glued { -10 } else { (cy - hh).round() as i32 + ins },
                          self.x + (cx + hw).round() as i32 - ins, self.y + (cy + hh).round() as i32 - ins);
        self.hit = (self.x + (cx - hw) as i32, self.y + (cy - hh) as i32, self.x + (cx + hw) as i32, self.y + (cy + hh) as i32);
        if ta > 0.02 {
            self.wave(cx, cy, hw, hh, ta, state, ca, t);
        }
        if let Some((txt, val, _)) = aviso.filter(|_| self.aviso_a > 0.02) {
            self.aviso(&txt, val, ox + r0 + 12.0, cx + hw - SIDE - 2.0, cy);
        }
        if let Some((kind, left)) = timer.filter(|_| self.timer_a > 0.02) {
            self.countdown(&kind, left, cx + hw - SIDE - 2.0, cy);
        }
        if let Some((txt, spotify)) = media.filter(|_| self.media_a > 0.02) {
            self.now_playing(&txt, spotify, ox + r0 + 12.0, cx + hw - SIDE - 2.0, cy, t);
        }
    }

    /// Janela de vidro (desfoque do Windows) logo atras da pilula, um pouco menor que ela.
    fn update_glass(&mut self, x0: i32, y0: i32, x1: i32, y1: i32) {
        if self.glass.is_null() || (x0, y0, x1, y1) == self.glass_rect || x1 <= x0 || y1 <= y0 { return; }
        self.glass_rect = (x0, y0, x1, y1);
        let (w, h) = (x1 - x0, y1 - y0);
        unsafe { SetWindowPos(self.glass, self.hwnd, x0, y0, w, h, SWP_NOACTIVATE) };
    }

    /// "Artista - Titulo" no meio e um equalizador pequeno na ponta direita (verde no Spotify).
    fn now_playing(&mut self, txt: &str, spotify: bool, left: f32, right: f32, cy: f32, t: f32) {
        let eq_w = 16.0;
        let max_w = (MEDIA_W - (SIDE + IDLE * ORB_K + 14.0) - (SIDE + 2.0) - eq_w - 12.0) as i32; // largura final (nao a da animacao)
        if self.mcache.0 != txt {
            let mut chars: Vec<char> = txt.chars().collect();
            let mut s = txt.to_string();
            let (mut m, mut w, mut h) = unsafe { text_mask(&s, 13) };
            while w > max_w && chars.len() > 4 { // corta com reticencias ate caber
                chars.pop();
                s = chars.iter().collect::<String>().trim_end().to_string() + "…";
                (m, w, h) = unsafe { text_mask(&s, 13) };
            }
            self.mcache = (txt.to_string(), m, w, h);
        }
        let e = self.media_a.min(1.0);
        let fade = e * e * (3.0 - 2.0 * e);
        let col = norm(mix3(TEXT, [0.0, 0.0, 0.0], 0.12));
        let (w, h) = (self.mcache.2, self.mcache.3);
        let (x0, y0) = (left.round() as i32, (cy - h as f32 / 2.0).round() as i32);
        for y in 0..h {
            for x in 0..w {
                let (px, py) = (x0 + x, y0 + y);
                if px < 0 || py < 0 || px >= W || py >= H { continue; }
                let m = self.mcache.1[(y * w + x) as usize] as f32 / 255.0 * fade;
                if m <= 0.0 { continue; }
                let k = ((py * W + px) * 4) as usize;
                for c in 0..3 { self.canvas[k + c] = col[c] * m + self.canvas[k + c] * (1.0 - m); }
                self.canvas[k + 3] = m + self.canvas[k + 3] * (1.0 - m);
            }
        }
        let bar = norm(if spotify { [30.0, 215.0, 96.0] } else { [255.0, 69.0, 58.0] });
        for i in 0..3 {
            let fi = i as f32;
            let bh = 4.0 + 7.0 * (0.5 + 0.5 * (t * (5.0 + fi * 1.3) + fi * 2.0).sin());
            let bx = right - eq_w + fi * 6.0;
            for py in (cy - bh / 2.0).floor() as i32..(cy + bh / 2.0).ceil() as i32 {
                for px in bx.floor() as i32..(bx + 3.0).ceil() as i32 {
                    if px < 0 || py < 0 || px >= W || py >= H { continue; }
                    let cov = clamp01(1.0 - ((py as f32 + 0.5 - cy).abs() - bh / 2.0).max(0.0)) * fade;
                    let k = ((py * W + px) * 4) as usize;
                    for c in 0..3 { self.canvas[k + c] = bar[c] * cov + self.canvas[k + c] * (1.0 - cov); }
                    self.canvas[k + 3] = cov + self.canvas[k + 3] * (1.0 - cov);
                }
            }
        }
    }

    /// Aviso rapido: texto a esquerda ("Volume") e, se `val` >= 0, uma barra fina que enche ate `val` (0..1).
    fn aviso(&mut self, txt: &str, val: f32, left: f32, right: f32, cy: f32) {
        if self.acache.0 != txt {
            let (m, w, h) = unsafe { text_mask(txt, 13) };
            self.acache = (txt.to_string(), m, w, h);
        }
        let e = self.aviso_a.min(1.0);
        let fade = e * e * (3.0 - 2.0 * e);
        let col = norm(TEXT);
        let (w, h) = (self.acache.2, self.acache.3);
        let (x0, y0) = (left.round() as i32, (cy - h as f32 / 2.0).round() as i32);
        for y in 0..h {
            for x in 0..w {
                let (px, py) = (x0 + x, y0 + y);
                if px < 0 || py < 0 || px >= W || py >= H { continue; }
                let m = self.acache.1[(y * w + x) as usize] as f32 / 255.0 * fade;
                if m <= 0.0 { continue; }
                let k = ((py * W + px) * 4) as usize;
                for c in 0..3 { self.canvas[k + c] = col[c] * m + self.canvas[k + c] * (1.0 - m); }
                self.canvas[k + 3] = m + self.canvas[k + 3] * (1.0 - m);
            }
        }
        if val < 0.0 { return; }
        // barra: trilho cinza escuro e enchimento perola, pontas redondas, na ponta direita
        let (bw, bh) = (84.0f32, 5.0f32);
        let bx = right - bw;
        let fill = bw * clamp01(val);
        for py in (cy - bh).floor() as i32..(cy + bh).ceil() as i32 {
            for px in bx.floor() as i32..(bx + bw).ceil() as i32 {
                if px < 0 || py < 0 || px >= W || py >= H { continue; }
                let (fx, fy) = (px as f32 + 0.5 - bx, py as f32 + 0.5 - cy);
                let dx = (fx - (bh / 2.0)).max(0.0).min(bw - bh) ; // capsula: distancia ate o eixo central
                let d = ((fx - (bh / 2.0 + dx)).powi(2) + fy * fy).sqrt() - bh / 2.0;
                let cov = clamp01(0.5 - d) * fade;
                if cov <= 0.0 { continue; }
                let on = fx <= fill;
                let c3 = if on { [0.93, 0.93, 0.91] } else { [0.20, 0.20, 0.20] };
                let k = ((py * W + px) * 4) as usize;
                for c in 0..3 { self.canvas[k + c] = c3[c] * cov + self.canvas[k + c] * (1.0 - cov); }
                self.canvas[k + 3] = cov + self.canvas[k + 3] * (1.0 - cov);
            }
        }
    }

    /// "12:34" na ponta direita: laranja no foco, verde na pausa, branco no timer.
    fn countdown(&mut self, kind: &str, left: f64, right: f32, cy: f32) {
        let s = left.ceil() as i64;
        let txt = if s >= 3600 { format!("{}:{:02}:{:02}", s / 3600, s / 60 % 60, s % 60) } else { format!("{:02}:{:02}", s / 60, s % 60) };
        if self.tcache.0 != txt {
            let (m, w, h) = unsafe { text_mask(&txt, 15) };
            self.tcache = (txt, m, w, h);
        }
        let col = norm(match kind { "foco" => [255.0, 159.0, 10.0], "pausa" => [127.0, 255.0, 212.0], _ => TEXT });
        let (w, h) = (self.tcache.2, self.tcache.3);
        let (x0, y0) = ((right - w as f32).round() as i32, (cy - h as f32 / 2.0).round() as i32);
        let e = self.timer_a.min(1.0);
        let fade = e * e * (3.0 - 2.0 * e);
        for y in 0..h {
            for x in 0..w {
                let (px, py) = (x0 + x, y0 + y);
                if px < 0 || py < 0 || px >= W || py >= H { continue; }
                let m = self.tcache.1[(y * w + x) as usize] as f32 / 255.0 * fade;
                if m <= 0.0 { continue; }
                let k = ((py * W + px) * 4) as usize;
                for c in 0..3 { self.canvas[k + c] = col[c] * m + self.canvas[k + c] * (1.0 - m); }
                self.canvas[k + 3] = m + self.canvas[k + 3] * (1.0 - m);
            }
        }
    }

    /// Onda de audio na ponta direita.
    fn wave(&mut self, cx: f32, cy: f32, hw: f32, hh: f32, ta: f32, state: &str, ca: [f32; 3], t: f32) {
        let n = 7usize;
        let (gap, bw) = (4.6f32, 3.0f32);
        let span = n as f32 * gap;
        let right = cx + hw - SIDE - 2.0;
        let e = ta.min(1.0);
        let alpha = e * e * (3.0 - 2.0 * e);
        let col = norm(mix3(ca, TEXT, 0.12));
        let lvl = self.level;
        for i in 0..n {
            let fi = i as f32;
            let mid = 1.0 - (fi - (n as f32 - 1.0) / 2.0).abs() / ((n as f32 - 1.0) / 2.0);
            let target = match state {
                "ouvindo" | "gravando" => 0.14 + lvl * (0.45 + 0.55 * mid) * (0.7 + 0.3 * (t * 7.0 + fi * 1.7).sin()),
                "falando" => 0.2 + (0.25 + 0.4 * mid) * (0.5 + 0.5 * (t * (4.0 + fi * 0.6) + fi * 1.3).sin()),
                _ => 0.14 + 0.22 * (0.5 + 0.5 * (t * 3.0 - fi * 0.8).sin()) * (0.6 + 0.4 * mid),
            };
            self.bars[i] += (target - self.bars[i]) * 0.2;
            let bh = (self.bars[i] * hh * 1.5).max(3.0);
            let bx = right - span + fi * gap;
            let (rx0, rx1) = (bx, bx + bw);
            let (ry0, ry1) = (cy - bh / 2.0, cy + bh / 2.0);
            let rad = 1.5f32;
            let (bcx, bcy) = ((rx0 + rx1) / 2.0, (ry0 + ry1) / 2.0);
            let (ex, ey) = ((rx1 - rx0) / 2.0 - rad, (ry1 - ry0) / 2.0 - rad);
            for py in (ry0.floor() as i32 - 1).max(0)..(ry1.ceil() as i32 + 1).min(H) {
                for px in (rx0.floor() as i32 - 1).max(0)..(rx1.ceil() as i32 + 1).min(W) {
                    let qx = ((px as f32 + 0.5 - bcx).abs() - ex).max(0.0);
                    let qy = ((py as f32 + 0.5 - bcy).abs() - ey).max(0.0);
                    let cov = clamp01(0.5 - ((qx * qx + qy * qy).sqrt() - rad)) * alpha;
                    if cov <= 0.0 { continue; }
                    let k = ((py * W + px) * 4) as usize;
                    for c in 0..3 { self.canvas[k + c] = col[c] * cov + self.canvas[k + c] * (1.0 - cov); }
                    self.canvas[k + 3] = cov + self.canvas[k + 3] * (1.0 - cov);
                }
            }
        }
    }
}

unsafe extern "system" fn wndproc(hwnd: HWND, msg: u32, wp: WPARAM, lp: LPARAM) -> LRESULT {
    let il = ILHA;
    if il.is_null() {
        return DefWindowProcW(hwnd, msg, wp, lp);
    }
    let il = &mut *il;
    let mut pt = POINT { x: 0, y: 0 };
    match msg {
        WM_MOUSEACTIVATE => MA_NOACTIVATE as LRESULT,
        WM_LBUTTONDOWN => {
            GetCursorPos(&mut pt);
            il.drag = Some((pt.x, pt.y, il.x, il.y, false));
            SetCapture(hwnd);
            0
        }
        WM_MOUSEMOVE => {
            if let Some((sx, sy, wx, wy, moved)) = il.drag {
                GetCursorPos(&mut pt);
                if moved || (pt.x - sx).abs() + (pt.y - sy).abs() > 5 {
                    il.x = wx + pt.x - sx;
                    il.y = wy + pt.y - sy;
                    il.drag = Some((sx, sy, wx, wy, true));
                }
            }
            0
        }
        WM_LBUTTONUP => {
            if let Some((_, _, _, _, moved)) = il.drag.take() {
                ReleaseCapture();
                if moved {
                    let a = il.nearest_anchor();
                    il.place(&a); // gruda no canto mais perto
                    say(&format!("moved {a}"));
                } else {
                    say("click");
                }
            }
            0
        }
        WM_RBUTTONUP => {
            say("rclick");
            0
        }
        WM_DESTROY => {
            PostQuitMessage(0);
            0
        }
        _ => DefWindowProcW(hwnd, msg, wp, lp),
    }
}

/// Texto em tons de cinza (cobertura 0..255) desenhado pelo GDI, para compor por cima da pilula.
unsafe fn text_mask(s: &str, px: i32) -> (Vec<u8>, i32, i32) {
    let dc = CreateCompatibleDC(std::ptr::null_mut());
    const SS: i32 = 4; // desenha 4x maior e reduz: borda lisa em vez do serrilhado do GDI
    let face = wide("Segoe UI Variable Display");
    let font = CreateFontW(-px * SS, 0, 0, 0, 600, 0, 0, 0, DEFAULT_CHARSET as u32, OUT_DEFAULT_PRECIS as u32, CLIP_DEFAULT_PRECIS as u32,
                           ANTIALIASED_QUALITY as u32, (DEFAULT_PITCH | FF_DONTCARE) as u32, face.as_ptr());
    let old_font = SelectObject(dc, font);
    let t: Vec<u16> = s.encode_utf16().collect();
    let mut sz = SIZE { cx: 0, cy: 0 };
    GetTextExtentPoint32W(dc, t.as_ptr(), t.len() as i32, &mut sz);
    let (w, h) = ((sz.cx.max(1) + 2 * SS + SS - 1) / SS * SS, (sz.cy.max(1) + SS - 1) / SS * SS);
    let mut bmi: BITMAPINFO = std::mem::zeroed();
    bmi.bmiHeader.biSize = std::mem::size_of::<BITMAPINFOHEADER>() as u32;
    bmi.bmiHeader.biWidth = w;
    bmi.bmiHeader.biHeight = -h;
    bmi.bmiHeader.biPlanes = 1;
    bmi.bmiHeader.biBitCount = 32;
    let mut bits: *mut core::ffi::c_void = std::ptr::null_mut();
    let dib = CreateDIBSection(dc, &bmi, DIB_RGB_COLORS, &mut bits, std::ptr::null_mut(), 0);
    let old_bmp = SelectObject(dc, dib);
    SetBkMode(dc, TRANSPARENT as i32);
    SetTextColor(dc, 0x00FF_FFFF);
    TextOutW(dc, SS, 0, t.as_ptr(), t.len() as i32);
    GdiFlush();
    let raw = std::slice::from_raw_parts(bits as *const u8, (w * h * 4) as usize);
    let (ow, oh) = (w / SS, h / SS);
    let mut mask = vec![0u8; (ow * oh) as usize];
    for y in 0..oh {
        for x in 0..ow {
            let mut sum = 0u32;
            for sy in 0..SS { for sx in 0..SS { sum += raw[(((y * SS + sy) * w + x * SS + sx) * 4 + 1) as usize] as u32; } }
            mask[(y * ow + x) as usize] = (sum / (SS * SS) as u32) as u8;
        }
    }
    SelectObject(dc, old_bmp);
    SelectObject(dc, old_font);
    DeleteObject(dib);
    DeleteObject(font);
    DeleteDC(dc);
    (mask, ow, oh)
}

/// O que esta tocando agora no Windows (so se estiver tocando, nao pausado).
fn now_playing() -> Option<(String, bool)> {
    use windows::Media::Control::*;
    let mgr = GlobalSystemMediaTransportControlsSessionManager::RequestAsync().ok()?.join().ok()?;
    let s = mgr.GetCurrentSession().ok()?;
    let playing = s.GetPlaybackInfo().ok()?.PlaybackStatus().ok()?
        == GlobalSystemMediaTransportControlsSessionPlaybackStatus::Playing;
    if !playing { return None; }
    let p = s.TryGetMediaPropertiesAsync().ok()?.join().ok()?;
    let (title, artist) = (p.Title().ok()?.to_string(), p.Artist().ok().map(|a| a.to_string()).unwrap_or_default());
    if title.trim().is_empty() { return None; }
    let app = s.SourceAppUserModelId().map(|a| a.to_string().to_lowercase()).unwrap_or_default();
    let txt = if artist.trim().is_empty() { title } else { format!("{} – {}", artist.trim(), title.trim()) };
    Some((txt.split_whitespace().collect::<Vec<_>>().join(" "), app.contains("spotify")))
}

/// Capa da faixa (miniatura que o app de musica/video entrega ao Windows), em bytes de imagem; None se nao houver.
fn cover_bytes() -> Option<Vec<u8>> {
    use windows::Media::Control::*;
    use windows::Storage::Streams::DataReader;
    let mgr = GlobalSystemMediaTransportControlsSessionManager::RequestAsync().ok()?.join().ok()?;
    let p = mgr.GetCurrentSession().ok()?.TryGetMediaPropertiesAsync().ok()?.join().ok()?;
    let st = p.Thumbnail().ok()?.OpenReadAsync().ok()?.join().ok()?;
    let size = st.Size().ok()? as u32;
    if size == 0 || size > 8_000_000 { return None; }
    let rd = DataReader::CreateDataReader(&st.GetInputStreamAt(0).ok()?).ok()?;
    rd.LoadAsync(size).ok()?.join().ok()?;
    let mut buf = vec![0u8; size as usize];
    rd.ReadBytes(&mut buf).ok()?;
    Some(buf)
}

fn b64(d: &[u8]) -> String {
    const T: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut o = String::with_capacity(d.len() / 3 * 4 + 4);
    for c in d.chunks(3) {
        let n = (c[0] as u32) << 16 | (*c.get(1).unwrap_or(&0) as u32) << 8 | *c.get(2).unwrap_or(&0) as u32;
        o.push(T[(n >> 18) as usize & 63] as char);
        o.push(T[(n >> 12) as usize & 63] as char);
        o.push(if c.len() > 1 { T[(n >> 6) as usize & 63] as char } else { '=' });
        o.push(if c.len() > 2 { T[n as usize & 63] as char } else { '=' });
    }
    o
}

/// (posicao agora, duracao) da faixa em segundos; a posicao do Windows e a da ultima atualizacao, entao soma o tempo desde ela.
fn media_timeline() -> Option<(f64, f64)> {
    use windows::Media::Control::*;
    let mgr = GlobalSystemMediaTransportControlsSessionManager::RequestAsync().ok()?.join().ok()?;
    let t = mgr.GetCurrentSession().ok()?.GetTimelineProperties().ok()?;
    let dur = t.EndTime().ok()?.Duration as f64 / 1e7 - t.StartTime().ok()?.Duration as f64 / 1e7;
    let mut pos = t.Position().ok()?.Duration as f64 / 1e7 - t.StartTime().ok()?.Duration as f64 / 1e7;
    let now = SystemTime::now().duration_since(UNIX_EPOCH).ok()?.as_secs_f64() + 11_644_473_600.0; // segundos desde 1601
    let upd = t.LastUpdatedTime().ok()?.UniversalTime as f64 / 1e7;
    if upd > 1.0 { pos += (now - upd).clamp(0.0, 3600.0); }
    Some((pos.clamp(0.0, dur.max(0.0)), dur.max(0.0)))
}

/// Notificacoes novas do Windows (as mesmas da central): (app, titulo). `seen` guarda as ja vistas; a 1a leitura so as registra.
fn new_toasts(seen: &mut std::collections::HashSet<u32>, first: &mut bool) -> Vec<(String, String)> {
    use windows::UI::Notifications::{Management::*, *};
    let mut out = Vec::new();
    let Ok(l) = UserNotificationListener::Current() else { return out };
    if !matches!(l.GetAccessStatus(), Ok(UserNotificationListenerAccessStatus::Allowed)) { return out; }
    let Ok(op) = l.GetNotificationsAsync(NotificationKinds::Toast) else { return out };
    let Ok(list) = op.join() else { return out };
    for n in list {
        let Ok(id) = n.Id() else { continue };
        if !seen.insert(id) || *first { continue; }
        let app = n.AppInfo().and_then(|a| a.DisplayInfo()).and_then(|d| d.DisplayName()).map(|s| s.to_string()).unwrap_or_default();
        let title = (|| -> windows::core::Result<String> {
            let b = n.Notification()?.Visual()?.GetBinding(&KnownNotificationBindings::ToastGeneric()?)?;
            let t = b.GetTextElements()?;
            Ok(if t.Size()? > 0 { t.GetAt(0)?.Text()?.to_string() } else { String::new() })
        })().unwrap_or_default();
        out.push((app, title));
    }
    *first = false;
    out
}

/// Vidro: no Windows 11 o backdrop acrilico do sistema (DWM); antes disso, o desfoque da barra de tarefas.
unsafe fn acrylic(hwnd: HWND) {
    use windows_sys::Win32::Graphics::Dwm::*;
    let on: i32 = 1;
    DwmSetWindowAttribute(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE as u32, &on as *const _ as *const _, 4);
    let kind: i32 = DWMSBT_TRANSIENTWINDOW;
    let ok = DwmSetWindowAttribute(hwnd, DWMWA_SYSTEMBACKDROP_TYPE as u32, &kind as *const _ as *const _, 4) == 0;
    let m = windows_sys::Win32::UI::Controls::MARGINS { cxLeftWidth: -1, cxRightWidth: -1, cyTopHeight: -1, cyBottomHeight: -1 };
    DwmExtendFrameIntoClientArea(hwnd, &m);
    let round: i32 = 2; // DWMWCP_ROUND
    DwmSetWindowAttribute(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE as u32, &round as *const _ as *const _, 4);
    let none: u32 = 0xFFFF_FFFE; // DWMWA_COLOR_NONE: sem a borda colorida do Windows 11
    DwmSetWindowAttribute(hwnd, 34, &none as *const _ as *const _, 4); // DWMWA_BORDER_COLOR
    if ok { return; }
    #[repr(C)] struct Accent { state: u32, flags: u32, color: u32, anim: u32 }
    #[repr(C)] struct Data { attr: u32, data: *mut core::ffi::c_void, size: usize }
    let user32 = GetModuleHandleW(wide("user32.dll").as_ptr());
    let Some(f) = GetProcAddress(user32, b"SetWindowCompositionAttribute\0".as_ptr()) else { return };
    let f: unsafe extern "system" fn(HWND, *mut Data) -> i32 = std::mem::transmute(f);
    let mut a = Accent { state: 3, flags: 0, color: 0, anim: 0 }; // 3 = desfoque
    let mut d = Data { attr: 19, data: &mut a as *mut _ as *mut _, size: std::mem::size_of::<Accent>() };
    f(hwnd, &mut d);
}

fn wide(s: &str) -> Vec<u16> { s.encode_utf16().chain(std::iter::once(0)).collect() }

fn main() {
    let status = Arc::new(Mutex::new(Status { state: "iniciando".into(), level: 0.0, learning: false, anchor: String::new(), timer: None, aviso: None, media: None, hidden: false, mode: String::new(), mcmd: None, mup: false, mgo: false }));
    let quit = Arc::new(std::sync::atomic::AtomicBool::new(false));
    {
        let (status, quit) = (status.clone(), quit.clone());
        std::thread::spawn(move || { // o Donnie manda o estado; fim da entrada = o Donnie fechou
            for line in std::io::stdin().lock().lines() {
                let Ok(line) = line else { break };
                let p: Vec<&str> = line.split_whitespace().collect();
                match p.as_slice() {
                    ["q"] => break,
                    ["v", h] => status.lock().unwrap().hidden = *h == "1",
                    ["m", mode] => status.lock().unwrap().mode = mode.to_string(),
                    ["x", "0"] => status.lock().unwrap().mcmd = Some((false, None)),
                    ["x", "2"] => status.lock().unwrap().mup = true,
                    ["x", "3"] => status.lock().unwrap().mgo = true,
                    ["x", "1", r @ ..] if r.len() == 8 => {
                        let v: Vec<f32> = r.iter().map(|n| n.parse().unwrap_or(0.0)).collect();
                        let mut a = [0.0f32; 8];
                        a.copy_from_slice(&v);
                        status.lock().unwrap().mcmd = Some((true, Some(a)));
                    }
                    ["a", val, txt @ ..] if !txt.is_empty() => { // aviso rapido: valor (-1 = sem barra) e texto
                        let unix = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0);
                        status.lock().unwrap().aviso = Some((txt.join(" "), val.parse().unwrap_or(-1.0), unix + 1.7));
                    }
                    ["t", "-"] => status.lock().unwrap().timer = None,
                    ["t", kind, due] => status.lock().unwrap().timer = due.parse().ok().map(|d| (kind.to_string(), d)),
                    ["s", st, lvl, learn, anchor] => {
                        let mut s = status.lock().unwrap();
                        s.state = st.to_string();
                        s.level = lvl.parse().unwrap_or(0.0);
                        s.learning = *learn == "1";
                        s.anchor = anchor.to_string();
                    }
                    _ => {}
                }
            }
            quit.store(true, std::sync::atomic::Ordering::SeqCst);
        });
    }
    {
        let (status, quit) = (status.clone(), quit.clone());
        std::thread::spawn(move || unsafe { // le o "tocando agora" a cada segundo
            windows_sys::Win32::System::Com::CoInitializeEx(std::ptr::null(), windows_sys::Win32::System::Com::COINIT_MULTITHREADED as u32);
            let (mut seen, mut first) = (std::collections::HashSet::new(), true);
            let (mut last_txt, mut cover_tries, mut cover_ok) = (String::new(), 0u32, false);
            while !quit.load(std::sync::atomic::Ordering::SeqCst) {
                for (app, title) in new_toasts(&mut seen, &mut first) { // notificacao nova: aviso de 3 s na ilha
                    let mut t = if app.is_empty() { title } else if title.is_empty() { app.clone() } else { format!("{app}: {title}") };
                    t = t.split_whitespace().collect::<Vec<_>>().join(" ");
                    if t.chars().count() > 24 { t = t.chars().take(23).collect::<String>() + "…"; }
                    let unix = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0);
                    status.lock().unwrap().aviso = Some((t, -1.0, unix + 3.0));
                    say(&format!("notif {}", app));
                }
                let m = now_playing();
                if let Some((txt, _)) = &m { // avisa o Donnie a cada segundo enquanto toca (posicao e duracao) e uma vez ao parar
                    let (p, d) = media_timeline().unwrap_or((0.0, 0.0));
                    say(&format!("media {:.0} {:.0} {}", p, d, txt));
                    if *txt != last_txt { last_txt = txt.clone(); cover_tries = 0; cover_ok = false; }
                    if !cover_ok && (cover_tries < 6 || cover_tries % 3 == 0) { // a capa as vezes chega 1-2 s depois do titulo (ou bem depois, no navegador): tenta de novo, a cada 3 s apos as 6 primeiras
                        cover_tries += 1;
                        if let Some(b) = cover_bytes() {
                            say(&format!("cover {}", b64(&b))); cover_ok = true; // vai pelo pipe, nada e gravado em disco
                        } else if cover_tries == 6 { say("cover -"); }
                    }
                } else if status.lock().unwrap().media.is_some() {
                    say("media -");
                }
                status.lock().unwrap().media = m;
                std::thread::sleep(std::time::Duration::from_millis(1000));
            }
        });
    }
    let anchor = std::env::args().nth(1).unwrap_or_else(|| "baixo-direita".into());

    unsafe {
        SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE); // igual ao jarvis_hud (awareness 2)
        timeBeginPeriod(1); // sem isso cada espera vira ~15,6 ms e a animacao engasga
        let hinst = GetModuleHandleW(std::ptr::null());
        let class = wide("DonnieIlhaRust");
        let wc = WNDCLASSEXW {
            cbSize: std::mem::size_of::<WNDCLASSEXW>() as u32,
            style: 0,
            lpfnWndProc: Some(wndproc),
            cbClsExtra: 0,
            cbWndExtra: 0,
            hInstance: hinst,
            hIcon: std::ptr::null_mut(),
            hCursor: LoadCursorW(std::ptr::null_mut(), IDC_HAND),
            hbrBackground: std::ptr::null_mut(),
            lpszMenuName: std::ptr::null(),
            lpszClassName: class.as_ptr(),
            hIconSm: std::ptr::null_mut(),
        };
        RegisterClassExW(&wc);
        let mut il = Box::new(Ilha {
            hwnd: std::ptr::null_mut(), glass: std::ptr::null_mut(), glass_rect: (0, 0, 0, 0), hit: (0, 0, 0, 0), clickthru: false, x: 0, y: 0, anchor: String::new(),
            sw: Spring { x: IDLE_W, v: 0.0, omega: 11.0, zeta: 0.80 },
            sh: Spring { x: IDLE, v: 0.0, omega: 13.0, zeta: 0.90 },
            level: 0.0, text_a: 0.0, timer_a: 0.0, aviso_a: 0.0, acache: (String::new(), Vec::new(), 0, 0), tcache: (String::new(), Vec::new(), 0, 0), media_a: 0.0, mcache: (String::new(), Vec::new(), 0, 0), glow_x: 0.0, learn_x: 0.0, mic_x: 0.0, dot: [1.0, 0.62, 0.04], bars: [0.0; 7],
            last_active: 0.0, animating: false, t0: Instant::now(), last_t: 0.0, drag: None,
            canvas: vec![0.0; (W * H * 4) as usize],
        });
        il.place(&anchor);
        let gclass = wide("DonnieIlhaVidro");
        let gwc = WNDCLASSEXW { lpfnWndProc: Some(DefWindowProcW), lpszClassName: gclass.as_ptr(), hInstance: hinst,
                                cbSize: std::mem::size_of::<WNDCLASSEXW>() as u32, ..std::mem::zeroed() };
        RegisterClassExW(&gwc);
        il.glass = CreateWindowExW(WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TRANSPARENT,
            gclass.as_ptr(), wide("").as_ptr(), WS_POPUP, 0, 0, 1, 1,
            std::ptr::null_mut(), std::ptr::null_mut(), hinst, std::ptr::null());
        acrylic(il.glass);
        il.hwnd = CreateWindowExW(
            WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
            class.as_ptr(), wide("Donnie").as_ptr(), WS_POPUP, il.x, il.y, W, H,
            std::ptr::null_mut(), std::ptr::null_mut(), hinst, std::ptr::null());
        let mhwnd = CreateWindowExW(
            WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TRANSPARENT,
            gclass.as_ptr(), wide("").as_ptr(), WS_POPUP, 0, 0, 1, 1,
            std::ptr::null_mut(), std::ptr::null_mut(), hinst, std::ptr::null());
        ILHA = &mut *il;

        let screen = GetDC(std::ptr::null_mut());
        let mem = CreateCompatibleDC(screen);
        let mut bmi: BITMAPINFO = std::mem::zeroed();
        bmi.bmiHeader.biSize = std::mem::size_of::<BITMAPINFOHEADER>() as u32;
        bmi.bmiHeader.biWidth = W;
        bmi.bmiHeader.biHeight = -H;
        bmi.bmiHeader.biPlanes = 1;
        bmi.bmiHeader.biBitCount = 32;
        let mut bits: *mut core::ffi::c_void = std::ptr::null_mut();
        let dib = CreateDIBSection(mem, &bmi, DIB_RGB_COLORS, &mut bits, std::ptr::null_mut(), 0);
        SelectObject(mem, dib);
        ShowWindow(il.glass, SW_SHOWNOACTIVATE);
        ShowWindow(il.hwnd, SW_SHOWNOACTIVATE);
        let mut morph = Morph::new(mhwnd, screen);
        let mut mlast = 0.0f32;
        let mut last_hidden_frame = 0.0f32;

        let mut msg: MSG = std::mem::zeroed();
        let start = Instant::now();
        let (mut last_render, mut last_top, mut period) = (-1.0f32, 0.0f32, 1.0f32 / 8.0);
        let mut was_hidden = false;
        while !quit.load(std::sync::atomic::Ordering::SeqCst) {
            let tick = Instant::now();
            while PeekMessageW(&mut msg, std::ptr::null_mut(), 0, 0, PM_REMOVE) != 0 {
                TranslateMessage(&msg);
                DispatchMessageW(&msg);
            }
            let hid = status.lock().unwrap().hidden;
            if hid != was_hidden { // o painel abriu no lugar da ilha: ela some e volta quando ele fecha
                was_hidden = hid;
                ShowWindow(il.glass, if hid { SW_HIDE } else { SW_SHOWNOACTIVATE });
                ShowWindow(il.hwnd, if hid { SW_HIDE } else { SW_SHOWNOACTIVATE });
                last_render = -1.0;
            }
            {
                let mut st = status.lock().unwrap();
                let (cmd, up, go) = (st.mcmd.take(), std::mem::take(&mut st.mup), std::mem::take(&mut st.mgo));
                drop(st);
                if let Some((open, rects)) = cmd {
                    morph.command(open, rects);
                    let h = il.hit; // o tamanho que a ilha tem agora (musica/timer a deixam mais larga)
                    if h.2 > h.0 && h.3 > h.1 { morph.isl = [h.0 as f32, h.1 as f32, h.2 as f32, h.3 as f32]; }
                }
                if up { morph.panel_up = true; }
                if go { morph.hold = false; morph.t = 0.0; }
            }
            if morph.active {
                let nt = start.elapsed().as_secs_f32();
                let dt = (nt - mlast).clamp(0.001, 0.05);
                mlast = nt;
                let res = morph.frame(dt, screen);
                { let mut st = status.lock().unwrap(); st.hidden = if res == 2 { false } else { morph.hide_island }; }
                windows_sys::Win32::Graphics::Dwm::DwmFlush();
                continue;
            }
            mlast = start.elapsed().as_secs_f32();
            if hid {
                let hn = start.elapsed().as_secs_f32();
                if hn - last_hidden_frame > 0.05 { // so o estado (molas, tamanho): nada e mostrado
                    last_hidden_frame = hn;
                    let st = status.lock().unwrap().clone();
                    il.frame(&st);
                }
                std::thread::sleep(std::time::Duration::from_millis(16));
                continue;
            }
            let now = start.elapsed().as_secs_f32();
            let dragging = il.drag.map(|d| d.4).unwrap_or(false);
            // brilho e sombra tambem tem alfa: fora da pilula o clique passa para a janela de baixo
            let mut cur = POINT { x: 0, y: 0 };
            GetCursorPos(&mut cur);
            let (hx0, hy0, hx1, hy1) = il.hit;
            let over = il.drag.is_some() || (cur.x >= hx0 - 2 && cur.x <= hx1 + 2 && cur.y >= hy0 - 2 && cur.y <= hy1 + 2);
            if over == il.clickthru {
                il.clickthru = !over;
                let ex = GetWindowLongPtrW(il.hwnd, GWL_EXSTYLE);
                let t = WS_EX_TRANSPARENT as isize;
                SetWindowLongPtrW(il.hwnd, GWL_EXSTYLE, if over { ex & !t } else { ex | t });
            }
            if dragging || now - last_render >= period - 0.002 {
                last_render = now;
                let st = status.lock().unwrap().clone();
                il.frame(&st);
                let px = std::slice::from_raw_parts_mut(bits as *mut u8, (W * H * 4) as usize);
                for (i, p) in px.chunks_exact_mut(4).enumerate() {
                    let c = &il.canvas[i * 4..i * 4 + 4];
                    p[0] = (clamp01(c[2]) * 255.0) as u8;
                    p[1] = (clamp01(c[1]) * 255.0) as u8;
                    p[2] = (clamp01(c[0]) * 255.0) as u8;
                    p[3] = (clamp01(c[3]) * 255.0) as u8;
                }
                let blend = BLENDFUNCTION { BlendOp: AC_SRC_OVER as u8, BlendFlags: 0, SourceConstantAlpha: 255, AlphaFormat: AC_SRC_ALPHA as u8 };
                let dst = POINT { x: il.x, y: il.y };
                let size = SIZE { cx: W, cy: H };
                let src = POINT { x: 0, y: 0 };
                UpdateLayeredWindow(il.hwnd, screen, &dst, &size, mem, &src, 0, &blend, ULW_ALPHA);
                if now - last_top > 0.7 { // continua por cima do painel e de apps em tela cheia
                    SetWindowPos(il.hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
                    SetWindowPos(il.glass, il.hwnd, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
                    last_top = now;
                }
                let busy = il.animating || il.glow_x > 0.02 || (il.t0.elapsed().as_secs_f32() - il.last_active) < 3.0;
                period = if il.animating || dragging { 1.0 / 60.0 } else if busy { 1.0 / 30.0 }
                    else if il.media_a > 0.02 { 1.0 / 15.0 } else { 1.0 / 4.0 }; // equalizador da musica
            }
            let spent = tick.elapsed().as_secs_f32();
            if (il.animating || dragging) && !hid {
                // animando: acompanha o vsync do monitor (o sleep de 1/60 s deriva e gera trancos)
                let t = Instant::now();
                windows_sys::Win32::Graphics::Dwm::DwmFlush();
                if t.elapsed().as_secs_f32() < 0.003 { std::thread::sleep(std::time::Duration::from_millis(8)); } // DWM desligado: DwmFlush volta na hora
            } else if spent < 1.0 / 60.0 {
                std::thread::sleep(std::time::Duration::from_secs_f32(1.0 / 60.0 - spent));
            }
        }
        timeEndPeriod(1);
        DestroyWindow(il.hwnd);
        DestroyWindow(il.glass);
        ILHA = std::ptr::null_mut();
    }
}

#[cfg(test)]
mod testes {
    use super::*;

    fn quadro(l: f32, r: f32, t: f32, b: f32, rb: f32) -> (Vec<u8>, i32) {
        let (mw, mh) = (456, 664);
        let mut buf = vec![0u8; (mw * mh * 4) as usize];
        raster(&mut buf, mw, mh, (l + r) / 2.0, (r - l) / 2.0, t, b, rb);
        (buf, mw)
    }
    fn a(buf: &[u8], mw: i32, x: i32, y: i32) -> u8 { buf[((y * mw + x) * 4 + 3) as usize] }

    #[test]
    fn cartao_cheio_tem_topo_reto_e_cantos_de_baixo_redondos() {
        let (b, mw) = quadro(28.0, 428.0, 0.0, 600.0, 38.0);
        assert_eq!(a(&b, mw, 28, 0), 255, "canto de cima reto");
        assert_eq!(a(&b, mw, 427, 0), 255);
        assert_eq!(a(&b, mw, 228, 300), 255);
        assert_eq!(a(&b, mw, 20, 300), 0, "fora da lateral");
        assert!(a(&b, mw, 28, 598) < 40, "canto de baixo arredondado: {}", a(&b, mw, 28, 598));
        assert_eq!(a(&b, mw, 228, 599), 255);
        assert_eq!(a(&b, mw, 228, 610), 0);
    }

    #[test]
    fn pilula_pequena_fica_no_alto() {
        let (b, mw) = quadro(182.0, 274.0, 0.0, 32.0, 13.0);
        assert_eq!(a(&b, mw, 228, 0), 255);
        assert_eq!(a(&b, mw, 228, 20), 255);
        assert_eq!(a(&b, mw, 228, 40), 0);
        assert_eq!(a(&b, mw, 100, 10), 0);
    }

    #[test]
    fn saida_recolhe_sem_virar_fiapo_e_assenta() {
        let mut sx = Spring { x: 1.0, v: 0.0, omega: CLOSE_X.0, zeta: CLOSE_X.1 };
        let mut sy = Spring { x: 1.0, v: 0.0, omega: CLOSE_Y.0, zeta: CLOSE_Y.1 };
        let (mut mnx, mut mny, mut t, mut t_leave) = (1.0f32, 1.0f32, 0.0f32, None);
        for _ in 0..120 {
            sy.step(0.0, 1.0 / 60.0);
            t += 1.0 / 60.0;
            if t >= CLOSE_DELAY_X { sx.step(0.0, 1.0 / 60.0); }
            mnx = mnx.min(sx.x); mny = mny.min(sy.x);
            if t_leave.is_none() && sx.x < 0.06 && sy.x < 0.06 { t_leave = Some(t); }
        }
        println!("saida: minimo x {mnx:.3} y {mny:.3}; chega na ilha em {:.0} ms", t_leave.unwrap_or(9.0) * 1000.0);
        assert!(mnx > -0.06 && mny > -0.02, "nao pode virar fiapo");
        assert!(t_leave.unwrap_or(9.0) < 0.5, "rapida");
        assert!(sx.x.abs() < 0.003 && sy.x.abs() < 0.003, "assenta na ilha");
    }

    #[test]
    fn mola_passa_do_tamanho_mas_cabe_na_folga() {
        let mut sx = Spring { x: 0.0, v: 0.0, omega: 21.4, zeta: 0.61 };
        let mut sy = Spring { x: 0.0, v: 0.0, omega: 17.3, zeta: 0.60 };
        let (mut mx, mut my, mut t) = (0.0f32, 0.0f32, 0.0f32);
        for _ in 0..180 {
            sx.step(1.0, 1.0 / 60.0);
            t += 1.0 / 60.0;
            if t >= 0.05 { sy.step(1.0, 1.0 / 60.0); }
            mx = mx.max(sx.x); my = my.max(sy.x);
        }
        let extra_lado = (428.0 - 182.0) * (mx - 1.0); // cartao 400 de largura, pilula 92: cada lado anda ~154 px
        let extra_baixo = (600.0 - 32.0) * (my - 1.0);
        println!("overshoot x {mx:.3} y {my:.3}; lado {extra_lado:.1}px baixo {extra_baixo:.1}px; final {:.3} {:.3}", sx.x, sy.x);
        assert!(mx > 1.02 && my > 1.02, "tem que passar um pouco (efeito de mola)");
        assert!(extra_lado / 2.0 < OV as f32 && extra_baixo < OVB as f32, "cabe na folga da janela");
        assert!((sx.x - 1.0).abs() < 0.003 && (sy.x - 1.0).abs() < 0.003, "assenta no tamanho final");
    }
}
