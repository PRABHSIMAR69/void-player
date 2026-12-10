import base64
import ctypes
import io
import math
import queue
import sys
import time
import tkinter as tk
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw, ImageEnhance, ImageFont, ImageTk

_ROOT = str(Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from void_player import __version__
from void_player.backend import create_backend
from void_player.config import load_config, save_config
from void_player.lyrics import LyricsData, LyricsManager
from void_player.themes import THEME_ORDER, resolve_theme

STYLES = ["hd", "ascii", "dots", "pixel"]
STYLE_LABELS = {"hd": "HD", "ascii": "ASC", "dots": "DOT", "pixel": "PIX"}
QUALITIES = ["low", "med", "high", "ultra"]
QUAL_LABELS = {"low": "Low", "med": "Med", "high": "High", "ultra": "Ult"}
ASCII_RAMP = "  .,:-=+*#%@"
SYM_PREV = "\u00ab"
SYM_PLAY = "\u25b8"
SYM_PAUSE = "||"
SYM_NEXT = "\u00bb"
FONT_CANDIDATES = [
    "C:/Windows/Fonts/consolab.ttf",
    "C:/Windows/Fonts/consola.ttf",
    "C:/Windows/Fonts/lucon.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    "/System/Library/Fonts/Menlo.ttc",
]


def _fmt_time(sec: float) -> str:
    s = max(0, int(sec))
    mins, rem = divmod(s, 60)
    return f"{mins:02d}:{rem:02d}"


def _enable_hidpi():
    if sys.platform == "win32":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass


def _apply_win11_dark_frame(root: tk.Tk, accent_hex: str):
    if sys.platform != "win32":
        return
    try:
        root.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id()
        dwm = ctypes.windll.dwmapi.DwmSetWindowAttribute
        dark = ctypes.c_int(1)
        dwm(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark))
        cap = ctypes.c_int(0x000D0909)
        dwm(hwnd, 35, ctypes.byref(cap), ctypes.sizeof(cap))
        txt = ctypes.c_int(0x00E4E4E7)
        dwm(hwnd, 36, ctypes.byref(txt), ctypes.sizeof(txt))
        hx = accent_hex.lstrip("#")
        r, g, b = int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)
        bdr = ctypes.c_int((b << 16) | (g << 8) | r)
        dwm(hwnd, 34, ctypes.byref(bdr), ctypes.sizeof(bdr))
    except Exception:
        pass


def _load_mono_font(size: int):
    for fp in FONT_CANDIDATES:
        if Path(fp).exists():
            try:
                return ImageFont.truetype(fp, size)
            except Exception:
                continue
    return ImageFont.load_default()


class ArtSurfaceRenderer:
    def __init__(self):
        self.cover_arr: np.ndarray | None = None
        self.cover_id: int = 0
        self.style: str = "hd"
        self.quality: str = "high"
        self._atlas_cache: dict[tuple[int, int], np.ndarray] = {}
        self._dot_cache: dict[tuple[int, int], np.ndarray] = {}
        self._boost_luts: dict[int, np.ndarray] = {}
        self._tex_key: tuple | None = None
        self._base_u8: np.ndarray | None = None
        self._ambient_grid: dict[int, tuple[np.ndarray, np.ndarray]] = {}

    def load_cover(self, raw: bytes | None):
        self.cover_id += 1
        self._tex_key = None
        self._base_u8 = None
        if not raw:
            self.cover_arr = None
            return
        try:
            img = Image.open(io.BytesIO(raw)).convert("RGB")
            img = img.resize((384, 384), Image.Resampling.LANCZOS)
            img = ImageEnhance.Sharpness(img).enhance(1.22)
            arr = np.asarray(img, dtype=np.float32) / 255.0
            lum = 0.299 * arr[..., 0] + 0.587 * arr[..., 1] + 0.114 * arr[..., 2]
            p96 = float(np.percentile(lum, 96))
            if p96 > 0.04:
                gain = min(1.65, 0.92 / max(p96, 0.25))
                arr = np.clip(arr * gain, 0.0, 1.0)
            self.cover_arr = arr
        except Exception:
            self.cover_arr = None

    def _get_boost_lut(self, boost: float) -> np.ndarray:
        b_key = int(round(max(1.0, min(1.8, boost)) * 50))
        lut = self._boost_luts.get(b_key)
        if lut is None:
            lut = np.clip(np.arange(256, dtype=np.float32) * (b_key / 50.0), 0.0, 255.0).astype(np.uint8)
            self._boost_luts[b_key] = lut
        return lut

    def _get_ascii_atlas(self, cw: int, ch: int) -> np.ndarray:
        k = (cw, ch)
        atlas = self._atlas_cache.get(k)
        if atlas is not None:
            return atlas
        font = _load_mono_font(max(6, ch))
        masks = []
        for ch_sym in ASCII_RAMP:
            im = Image.new("L", (cw, ch), 0)
            draw = ImageDraw.Draw(im)
            try:
                bbox = draw.textbbox((0, 0), ch_sym, font=font)
                tw = bbox[2] - bbox[0]
                th = bbox[3] - bbox[1]
                ox = (cw - tw) // 2 - bbox[0]
                oy = (ch - th) // 2 - bbox[1]
            except Exception:
                ox, oy = 0, 0
            draw.text((ox, oy), ch_sym, fill=255, font=font)
            masks.append(np.asarray(im, dtype=np.float32) / 255.0)
        atlas = np.stack(masks, axis=0)
        self._atlas_cache[k] = atlas
        return atlas

    def _get_dot_masks(self, cell: int, levels: int = 12) -> np.ndarray:
        k = (cell, levels)
        masks = self._dot_cache.get(k)
        if masks is not None:
            return masks
        yy, xx = np.mgrid[0:cell, 0:cell].astype(np.float32)
        cx = (cell - 1) * 0.5
        cy = (cell - 1) * 0.5
        dist = np.hypot(xx - cx, yy - cy)
        max_r = cell * 0.48
        out = [np.zeros((cell, cell), dtype=np.float32)]
        for i in range(1, levels):
            rad = max_r * (i / (levels - 1)) ** 0.72
            m = np.clip((rad - dist) * 1.8 + 0.5, 0.0, 1.0)
            out.append(m.astype(np.float32))
        masks = np.stack(out, axis=0)
        self._dot_cache[k] = masks
        return masks

    def _build_base_u8(self, size: int) -> np.ndarray | None:
        if self.cover_arr is None:
            return None
        key = (self.cover_id, self.style, self.quality, size)
        if self._tex_key == key and self._base_u8 is not None:
            return self._base_u8

        src = (self.cover_arr * 255.0).astype(np.uint8)
        pil_src = Image.fromarray(src, mode="RGB")

        if self.style == "hd":
            hd_map = {"low": 64, "med": 128, "high": 224, "ultra": size}
            inter = min(size, hd_map[self.quality])
            im = pil_src.resize((inter, inter), Image.Resampling.LANCZOS)
            if inter != size:
                im = im.resize((size, size), Image.Resampling.BILINEAR)
            tex_u8 = np.asarray(im, dtype=np.uint8)

        elif self.style == "pixel":
            px_map = {"low": 24, "med": 40, "high": 64, "ultra": 108}
            g = px_map[self.quality]
            im = pil_src.resize((g, g), Image.Resampling.BOX).resize((size, size), Image.Resampling.NEAREST)
            tex_u8 = np.asarray(im, dtype=np.uint8)

        elif self.style == "dots":
            cell_map = {"low": 10, "med": 7, "high": 5, "ultra": 3}
            cell = max(3, int(round(cell_map[self.quality] * (size / 196.0))))
            gw = max(8, size // cell)
            gh = max(8, size // cell)
            small = np.asarray(pil_src.resize((gw, gh), Image.Resampling.LANCZOS), dtype=np.float32) / 255.0
            lum = 0.299 * small[..., 0] + 0.587 * small[..., 1] + 0.114 * small[..., 2]
            masks = self._get_dot_masks(cell, 12)
            idx = np.clip((lum * 11.0).astype(np.int32), 0, 11)
            idx[lum < 0.04] = 0
            alpha = masks[idx]
            lit = alpha[..., None] * small[:, :, None, None, :]
            rendered = (np.clip(lit.transpose(0, 2, 1, 3, 4).reshape(gh * cell, gw * cell, 3), 0.0, 1.0) * 255.0).astype(np.uint8)
            tex_u8 = np.zeros((size, size, 3), dtype=np.uint8)
            oy = (size - rendered.shape[0]) // 2
            ox = (size - rendered.shape[1]) // 2
            tex_u8[oy : oy + rendered.shape[0], ox : ox + rendered.shape[1]] = rendered

        else:
            ch_map = {"low": (9, 12), "med": (7, 9), "high": (5, 7), "ultra": (4, 5)}
            base_cw, base_ch = ch_map[self.quality]
            sc = max(1.0, size / 196.0)
            cw = max(4, int(round(base_cw * sc)))
            ch = max(5, int(round(base_ch * sc)))
            gw = max(10, size // cw)
            gh = max(10, size // ch)
            small = np.asarray(pil_src.resize((gw, gh), Image.Resampling.LANCZOS), dtype=np.float32) / 255.0
            lum = 0.299 * small[..., 0] + 0.587 * small[..., 1] + 0.114 * small[..., 2]
            atlas = self._get_ascii_atlas(cw, ch)
            n_ch = len(ASCII_RAMP) - 1
            idx = np.clip((lum * n_ch).astype(np.int32), 0, n_ch)
            idx[lum < 0.045] = 0
            alpha = atlas[idx]
            cmax = np.maximum(small.max(axis=-1, keepdims=True), 0.12)
            vivid = np.clip(small * (0.65 + 0.55 / cmax), 0.0, 1.0)
            lit = alpha[..., None] * vivid[:, :, None, None, :]
            rendered = (np.clip(lit.transpose(0, 2, 1, 3, 4).reshape(gh * ch, gw * cw, 3), 0.0, 1.0) * 255.0).astype(np.uint8)
            tex_u8 = np.zeros((size, size, 3), dtype=np.uint8)
            oy = (size - rendered.shape[0]) // 2
            ox = (size - rendered.shape[1]) // 2
            tex_u8[oy : oy + rendered.shape[0], ox : ox + rendered.shape[1]] = rendered

        self._tex_key = key
        self._base_u8 = tex_u8
        return tex_u8

    def _render_ambient(self, size: int, t: float, accent_hex: str) -> Image.Image:
        grid = self._ambient_grid.get(size)
        if grid is None:
            if len(self._ambient_grid) > 2:
                self._ambient_grid.clear()
            s = np.linspace(-1.0, 1.0, size, dtype=np.float32)
            X, Y = np.meshgrid(s, s)
            self._ambient_grid[size] = (X, Y)
        else:
            X, Y = grid
        r = np.hypot(X, Y)
        ang = np.arctan2(Y, X)
        wave = np.sin(r * 9.0 - t * 2.8 + np.sin(ang * 3.0 + t))
        glow = np.exp(-(((wave - 0.35) / 0.32) ** 2)) * np.exp(-((r / 0.88) ** 2))
        hx = accent_hex.lstrip("#")
        col = np.array([int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)], dtype=np.float32) / 255.0
        rgb = np.clip(glow[..., None] * col * 1.15, 0.0, 1.0)
        return Image.fromarray((rgb * 255.0).astype(np.uint8), mode="RGB")

    def render_image(self, size: int, t: float, bass: float, mid: float, punch: float, accent_hex: str, static: bool = False) -> Image.Image:
        base_u8 = self._build_base_u8(size)
        if base_u8 is None:
            return self._render_ambient(size, t, accent_hex)

        if static:
            return Image.fromarray(base_u8, mode="RGB")

        zoom = 1.014 + 0.010 * math.sin(t * 2.1) + 0.024 * bass + 0.044 * punch
        crop = max(16, int(round(size / zoom)))
        margin = (size - crop) // 2
        sub = base_u8[margin : margin + crop, margin : margin + crop] if margin > 0 else base_u8
        boost = 1.0 + 0.12 * bass + 0.08 * mid + 0.24 * punch
        if boost > 1.02:
            sub = self._get_boost_lut(boost)[sub]
        im = Image.fromarray(sub, mode="RGB")
        if margin > 0:
            resample = Image.Resampling.NEAREST if self.style == "pixel" else Image.Resampling.BILINEAR
            return im.resize((size, size), resample)
        return im


class VoidWidgetApp:
    def __init__(self):
        _enable_hidpi()
        self.cfg = load_config()
        self.theme_name = str(self.cfg.get("theme", "adaptive"))
        if self.theme_name not in THEME_ORDER:
            self.theme_name = "adaptive"
        self.theme_c = resolve_theme(self.theme_name, None)

        self.renderer = ArtSurfaceRenderer()
        self.renderer.style = str(self.cfg.get("widget_style", "hd"))
        if self.renderer.style not in STYLES:
            self.renderer.style = "hd"
        self.renderer.quality = str(self.cfg.get("widget_quality", "high"))
        if self.renderer.quality not in QUALITIES:
            self.renderer.quality = "high"

        self.eco_mode = bool(self.cfg.get("eco_mode", False))
        self.pinned = True
        self.expanded = False

        self.ev_queue: queue.Queue = queue.Queue()
        self.title = ""
        self.artist = ""
        self.album = ""
        self.source = "Media"
        self.sessions = 0
        self.state = "idle"
        self.track_pos = 0.0
        self.track_dur = 0.0
        self.pos_sync_ts = 0.0
        self.bass = 0.0
        self.mid = 0.0
        self.treble = 0.0
        self.smooth_bass = 0.0
        self.slow_bass = 0.0
        self.smooth_mid = 0.0

        self.lyrics_data: LyricsData | None = None
        self.lyrics_status = "idle"
        self.lyric_offset = 0.0
        self._lyric_req_id = 0
        self._last_lyric_key: tuple = ()
        self._last_lyric_sig: tuple = ()
        self._lyric_auto_retried = False

        self._t0 = time.monotonic()
        self._fps_frames = 0
        self._fps_ts = time.monotonic()
        self._fps = 0.0
        self._static_drawn_sig: tuple | None = None
        self._tk_img: ImageTk.PhotoImage | None = None
        self._tk_img_size: int = 0
        self._last_pos_str = ""
        self._last_dur_str = ""
        self._last_prog_sig: tuple = ()
        self._last_eq_sig: tuple = ()
        self._last_wrap = 0
        self._drag_x = 0
        self._drag_y = 0

        self.root = tk.Tk()
        self.root.title("void-widget // Live Lyrics")
        self.root.update_idletasks()
        try:
            self.dpi_scale = max(1.0, min(2.0, float(self.root.winfo_fpixels("1i")) / 96.0))
        except Exception:
            self.dpi_scale = 1.0

        self.root.resizable(True, True)
        self.root.minsize(self._s(620), self._s(248))
        try:
            self.root.attributes("-topmost", True)
        except Exception:
            pass
        try:
            self.root.attributes("-alpha", 0.97)
        except Exception:
            pass

        self.bg_outer = "#050507"
        self.bg_card = "#09090d"
        self.bg_btn = "#14141c"
        self.root.configure(bg=self.bg_outer)

        self._build_ui()
        self._apply_layout(initial=True)
        self._apply_theme()
        self._bind_events()

        self.lyrics_mgr = LyricsManager(self._on_lyrics_bg)
        self.backend = create_backend(self._on_backend_event)
        self.backend.set_live(True)

        self.root.after(16, self._tick)

    def _s(self, px: int) -> int:
        return max(1, int(round(px * self.dpi_scale)))

    def _font(self, size: int, bold: bool = False):
        fam = "Segoe UI" if sys.platform == "win32" else "DejaVu Sans"
        return (fam, size, "bold" if bold else "normal")

    def _mfont(self, size: int, bold: bool = False):
        fam = "Consolas" if sys.platform == "win32" else "DejaVu Sans Mono"
        return (fam, size, "bold" if bold else "normal")

    def _build_ui(self):
        self.card = tk.Frame(self.root, bg=self.bg_outer)
        self.card.pack(fill="both", expand=True)

        # Compact toolbar
        self.header = tk.Frame(self.card, bg=self.bg_card, height=self._s(28))
        self.header.pack(fill="x", side="top")
        self.header.pack_propagate(False)

        self.lbl_badge = tk.Label(self.header, text=" VOID // LIVE ", bg=self.theme_c["accent"], fg="#000000", font=self._mfont(8, True))
        self.lbl_badge.pack(side="left", padx=(self._s(8), self._s(6)), pady=self._s(4))

        self.lbl_src = tk.Label(self.header, text="Waiting for Spotify / Feishin...", bg=self.bg_card, fg="#a1a1aa", font=self._mfont(8))
        self.lbl_src.pack(side="left")

        self.btn_pin = self._mk_btn(self.header, "Pin*", self._toggle_pin, side="right", padx=(self._s(2), self._s(6)))
        self.btn_size = self._mk_btn(self.header, "Big", self._toggle_size, side="right")
        self.btn_app = self._mk_btn(self.header, "App", self._cycle_app, side="right")

        self.lbl_fps = tk.Label(self.header, text="60fps", bg=self.bg_card, fg="#52525b", font=self._mfont(8))
        self.lbl_fps.pack(side="right", padx=(self._s(4), self._s(6)))

        # Body
        self.body = tk.Frame(self.card, bg=self.bg_outer, padx=self._s(10), pady=self._s(8))
        self.body.pack(fill="both", expand=True)

        self.art_frame = tk.Frame(self.body, bg=self.theme_c["border"], padx=1, pady=1)
        self.art_frame.pack(side="left", anchor="n")

        init_art = (self._s(192) // 2) * 2
        self.art_size = init_art
        self.art_canvas = tk.Canvas(self.art_frame, width=init_art, height=init_art, bg="#000000", highlightthickness=0, bd=0)
        self.art_canvas.pack()
        self._img_item = self.art_canvas.create_image(0, 0, anchor="nw")

        self.right = tk.Frame(self.body, bg=self.bg_outer)
        self.right.pack(side="left", fill="both", expand=True, padx=(self._s(12), 0))

        self.lbl_title = tk.Label(self.right, text="Nothing Playing", bg=self.bg_outer, fg="#fafafa", font=self._font(12, True), anchor="w")
        self.lbl_title.pack(side="top", fill="x")

        self.lbl_artist = tk.Label(self.right, text="Play a track in Spotify, Feishin, or browser", bg=self.bg_outer, fg="#a1a1aa", font=self._font(9), anchor="w")
        self.lbl_artist.pack(side="top", fill="x", pady=(0, self._s(6)))

        # Pack bottom rows BEFORE lyrics so controls and timestamps can never clip
        self.ctrl_row = tk.Frame(self.right, bg=self.bg_outer)
        self.ctrl_row.pack(side="bottom", fill="x", pady=(self._s(4), 0))

        self.btn_prev = self._mk_btn(self.ctrl_row, SYM_PREV, self._prev_track, side="left")
        self.btn_play = self._mk_btn(self.ctrl_row, SYM_PLAY, self._toggle_pause, side="left")
        self.btn_next = self._mk_btn(self.ctrl_row, SYM_NEXT, self._next_track, side="left")

        eq_w, eq_h = self._s(34), self._s(18)
        self.eq_h = eq_h
        self.eq_canvas = tk.Canvas(self.ctrl_row, width=eq_w, height=eq_h, bg=self.bg_outer, highlightthickness=0, bd=0)
        self.eq_canvas.pack(side="left", padx=(self._s(6), self._s(4)))
        self._eq_ids = [
            self.eq_canvas.create_rectangle(0, 0, 0, 0, fill=self.theme_c["accent"], outline=""),
            self.eq_canvas.create_rectangle(0, 0, 0, 0, fill=self.theme_c["accent_bright"], outline=""),
            self.eq_canvas.create_rectangle(0, 0, 0, 0, fill=self.theme_c["accent_soft"], outline=""),
        ]

        self.btn_eco = self._mk_btn(self.ctrl_row, "Eco", self._toggle_eco, side="right")
        self.btn_theme = self._mk_btn(self.ctrl_row, "void", self._cycle_theme, side="right")
        self.btn_qual = self._mk_btn(self.ctrl_row, "High", self._cycle_quality, side="right")
        self.btn_style = self._mk_btn(self.ctrl_row, "HD", self._cycle_style, side="right")

        self.prog_row = tk.Frame(self.right, bg=self.bg_outer)
        self.prog_row.pack(side="bottom", fill="x", pady=(self._s(6), self._s(2)))

        # Pack BOTH timestamps before the expanding bar so duration never clips
        self.lbl_pos = tk.Label(self.prog_row, text="00:00", bg=self.bg_outer, fg="#a1a1aa", font=self._mfont(8))
        self.lbl_pos.pack(side="left")

        self.lbl_dur = tk.Label(self.prog_row, text="00:00", bg=self.bg_outer, fg="#71717a", font=self._mfont(8))
        self.lbl_dur.pack(side="right")

        self.prog_h = self._s(10)
        self.prog_canvas = tk.Canvas(self.prog_row, height=self.prog_h, bg=self.bg_outer, highlightthickness=0, bd=0, cursor="hand2")
        self.prog_canvas.pack(side="left", fill="x", expand=True, padx=self._s(6))
        self._prog_bg_id = self.prog_canvas.create_rectangle(0, 0, 1, 1, fill="#27272a", outline="")
        self._prog_fg_id = self.prog_canvas.create_rectangle(0, 0, 0, 0, fill=self.theme_c["accent_bright"], outline="")
        self.prog_canvas.bind("<Button-1>", self._on_progress_click)

        # OLED Synced Lyrics panel fills the middle cleanly
        self.lyr_box = tk.Frame(self.right, bg=self.bg_card, padx=self._s(10), pady=self._s(6))
        self.lyr_box.pack(side="top", fill="both", expand=True)
        self.lyr_box.bind("<Configure>", self._on_lyr_resize)

        self.lbl_lyr_prev = tk.Label(self.lyr_box, text="", bg=self.bg_card, fg="#52525b", font=self._font(8), anchor="w", justify="left")
        self.lbl_lyr_prev.pack(fill="x")

        self.lbl_lyr_cur = tk.Label(self.lyr_box, text="Synced lyrics appear here", bg=self.bg_card, fg="#ede9fe", font=self._font(10, True), anchor="w", justify="left")
        self.lbl_lyr_cur.pack(fill="x", pady=self._s(2))

        self.lbl_lyr_next = tk.Label(self.lyr_box, text="", bg=self.bg_card, fg="#71717a", font=self._font(8), anchor="w", justify="left")
        self.lbl_lyr_next.pack(fill="x")

    def _mk_btn(self, parent, text: str, cmd, side="left", padx=None):
        pad = (self._s(2), self._s(2)) if padx is None else padx
        b = tk.Label(parent, text=f" {text} ", bg=self.bg_btn, fg="#d4d4d8", font=self._mfont(8, True), cursor="hand2")
        b.pack(side=side, padx=pad, pady=self._s(2))
        b.bind("<Button-1>", lambda _e: cmd())
        b.bind("<Enter>", lambda _e: b.configure(bg="#272736", fg="#ffffff"))
        b.bind("<Leave>", lambda _e: b.configure(bg=self.bg_btn, fg="#d4d4d8"))
        return b

    def _on_lyr_resize(self, event):
        wrap = max(self._s(160), event.width - self._s(22))
        if abs(wrap - self._last_wrap) >= 4:
            self._last_wrap = wrap
            self.lbl_lyr_prev.configure(wraplength=wrap)
            self.lbl_lyr_cur.configure(wraplength=wrap)
            self.lbl_lyr_next.configure(wraplength=wrap)

    def _bind_events(self):
        for w in (self.header, self.lbl_badge, self.lbl_src, self.lbl_fps, self.art_canvas):
            w.bind("<ButtonPress-1>", self._start_drag)
            w.bind("<B1-Motion>", self._on_drag)

        for w in (self.lyr_box, self.lbl_lyr_cur):
            w.bind("<Double-Button-1>", lambda _e: self._retry_lyrics())

        self.root.bind("<Escape>", lambda _e: self._quit())
        self.root.bind("q", lambda _e: self._quit())
        self.root.bind("<space>", lambda _e: self._toggle_pause())
        self.root.bind("n", lambda _e: self._next_track())
        self.root.bind("p", lambda _e: self._prev_track())
        self.root.bind("<Left>", lambda _e: self.backend.media_seek(-5.0))
        self.root.bind("<Right>", lambda _e: self.backend.media_seek(5.0))
        self.root.bind("<Tab>", lambda _e: (self._cycle_app(), "break")[1])
        self.root.bind("m", lambda _e: self._cycle_style())
        self.root.bind("r", lambda _e: self._cycle_quality())
        self.root.bind("t", lambda _e: self._cycle_theme())
        self.root.bind("e", lambda _e: self._toggle_eco())
        self.root.bind("c", lambda _e: self._toggle_size())
        self.root.bind("a", lambda _e: self._toggle_pin())
        self.root.bind("u", lambda _e: self._retry_lyrics())
        self.root.bind(",", lambda _e: self._nudge_lyrics(-0.25))
        self.root.bind(".", lambda _e: self._nudge_lyrics(0.25))

    def _start_drag(self, event):
        self._drag_x = event.x_root - self.root.winfo_x()
        self._drag_y = event.y_root - self.root.winfo_y()

    def _on_drag(self, event):
        x = event.x_root - self._drag_x
        y = event.y_root - self._drag_y
        self.root.geometry(f"+{x}+{y}")

    def _apply_layout(self, initial: bool = False):
        if self.expanded:
            w, h, art_sz = self._s(900), self._s(384), (self._s(296) // 2) * 2
            t_sz, a_sz, lc_sz, ls_sz = 15, 10, 13, 9
        else:
            w, h, art_sz = self._s(680), self._s(268), (self._s(192) // 2) * 2
            t_sz, a_sz, lc_sz, ls_sz = 12, 9, 10, 8

        self.art_size = art_sz
        self.art_canvas.configure(width=art_sz, height=art_sz)
        self.lbl_title.configure(font=self._font(t_sz, True))
        self.lbl_artist.configure(font=self._font(a_sz))
        self.lbl_lyr_cur.configure(font=self._font(lc_sz, True))
        self.lbl_lyr_prev.configure(font=self._font(ls_sz))
        self.lbl_lyr_next.configure(font=self._font(ls_sz))

        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        if initial:
            x = max(20, sw - w - self._s(36))
            y = max(20, sh - h - self._s(96))
        else:
            cur_x = self.root.winfo_x()
            cur_y = self.root.winfo_y()
            x = min(max(0, cur_x), max(0, sw - w))
            y = min(max(0, cur_y), max(0, sh - h))
        self.root.geometry(f"{w}x{h}+{x}+{y}")
        self._static_drawn_sig = None
        self._last_prog_sig = ()
        self._last_eq_sig = ()

    def _apply_theme(self):
        self.theme_c = resolve_theme(self.theme_name, self.renderer.cover_arr)
        ac = self.theme_c["accent"]
        ab = self.theme_c["accent_bright"]
        sf = self.theme_c["accent_soft"]
        bd = self.theme_c["border"]
        tx = self.theme_c["text"]

        self.art_frame.configure(bg=bd)
        self.lbl_badge.configure(bg=ab, fg="#000000")
        self.lbl_title.configure(fg=tx)
        self.lbl_lyr_cur.configure(fg=ab)
        self.prog_canvas.itemconfig(self._prog_fg_id, fill=ab)
        for cid, col in zip(self._eq_ids, (ac, ab, sf)):
            self.eq_canvas.itemconfig(cid, fill=col)
        self._update_btn_labels()
        _apply_win11_dark_frame(self.root, ac)

    def _update_btn_labels(self):
        self.btn_style.configure(text=f" {STYLE_LABELS[self.renderer.style]} ")
        self.btn_qual.configure(text=f" {QUAL_LABELS[self.renderer.quality]} ")
        self.btn_theme.configure(text=f" {self.theme_name[:4]} ")
        self.btn_eco.configure(text=" Eco* " if self.eco_mode else " Eco ")
        self.btn_pin.configure(text=" Pin* " if self.pinned else " Pin ")
        self.btn_size.configure(text=" Mini " if self.expanded else " Big ")

    def _save_prefs(self):
        self.cfg["theme"] = self.theme_name
        self.cfg["eco_mode"] = self.eco_mode
        self.cfg["widget_style"] = self.renderer.style
        self.cfg["widget_quality"] = self.renderer.quality
        save_config(self.cfg)

    def _toggle_pin(self):
        self.pinned = not self.pinned
        try:
            self.root.attributes("-topmost", self.pinned)
        except Exception:
            pass
        self._update_btn_labels()

    def _toggle_size(self):
        self.expanded = not self.expanded
        self._apply_layout(initial=False)
        self._update_btn_labels()

    def _toggle_eco(self):
        self.eco_mode = not self.eco_mode
        self._static_drawn_sig = None
        self._update_btn_labels()
        self._save_prefs()

    def _cycle_style(self):
        idx = (STYLES.index(self.renderer.style) + 1) % len(STYLES)
        self.renderer.style = STYLES[idx]
        self._static_drawn_sig = None
        self._update_btn_labels()
        self._save_prefs()

    def _cycle_quality(self):
        idx = (QUALITIES.index(self.renderer.quality) + 1) % len(QUALITIES)
        self.renderer.quality = QUALITIES[idx]
        self._static_drawn_sig = None
        self._update_btn_labels()
        self._save_prefs()

    def _cycle_theme(self):
        idx = (THEME_ORDER.index(self.theme_name) + 1) % len(THEME_ORDER)
        self.theme_name = THEME_ORDER[idx]
        self._apply_theme()
        self._save_prefs()

    def _cycle_app(self):
        self.backend.media_cycle_session()

    def _toggle_pause(self):
        self.backend.media_toggle()

    def _next_track(self):
        self.backend.media_next()

    def _prev_track(self):
        self.backend.media_prev()

    def _retry_lyrics(self):
        if not self.title:
            return
        self.lyrics_data = None
        self.lyrics_status = "loading"
        self._lyric_req_id = self.lyrics_mgr.fetch(self.title, self.artist, self.album, self.track_dur, None, force=True)
        self._last_lyric_sig = ()
        self._render_lyrics()

    def _auto_retry_lyrics(self, snap_key: tuple):
        if snap_key != self._last_lyric_key or self.lyrics_status == "ready":
            return
        self._retry_lyrics()

    def _nudge_lyrics(self, delta: float):
        self.lyric_offset = round(max(-5.0, min(5.0, self.lyric_offset + delta)), 2)
        self._last_lyric_sig = ()
        self._render_lyrics()

    def _on_progress_click(self, event):
        if self.track_dur <= 0:
            return
        w = max(1, self.prog_canvas.winfo_width())
        ratio = max(0.0, min(1.0, event.x / w))
        target = ratio * self.track_dur
        self.backend.media_seek(target - self._current_pos())

    def _on_backend_event(self, ev: dict):
        self.ev_queue.put(("backend", ev))

    def _on_lyrics_bg(self, req_id: int, data: LyricsData | None):
        self.ev_queue.put(("lyrics", req_id, data))

    def _current_pos(self) -> float:
        pos = self.track_pos
        if self.state == "playing" and self.pos_sync_ts > 0.0:
            pos += max(0.0, time.monotonic() - self.pos_sync_ts)
            if self.track_dur > 0.0:
                pos = min(self.track_dur, pos)
        return max(0.0, pos)

    def _drain_events(self):
        while True:
            try:
                item = self.ev_queue.get_nowait()
            except queue.Empty:
                break
            if item[0] == "lyrics":
                _, rid, data = item
                if rid == self._lyric_req_id:
                    self.lyrics_data = data
                    if data and data.has_any:
                        self.lyrics_status = "ready"
                        self._lyric_auto_retried = True
                    else:
                        self.lyrics_status = "none"
                        if not self._lyric_auto_retried and self.title:
                            self._lyric_auto_retried = True
                            snap = self._last_lyric_key
                            self.root.after(2500, lambda s=snap: self._auto_retry_lyrics(s))
                    self._last_lyric_sig = ()
                    self._render_lyrics()
                continue

            ev = item[1]
            kind = ev.get("event")
            if kind == "level":
                self.bass = float(ev.get("bass", 0.0))
                self.mid = float(ev.get("mid", 0.0))
                self.treble = float(ev.get("treble", 0.0))
                dur = float(ev.get("dur", 0.0))
                if dur > 0:
                    self.track_pos = float(ev.get("pos", self.track_pos))
                    self.track_dur = dur
                    self.pos_sync_ts = time.monotonic()
            elif kind == "live_track":
                self.title = ev.get("title", "") or "Unknown Track"
                self.artist = ev.get("artist", "") or ev.get("source", "Media")
                self.album = ev.get("album", "")
                self.source = ev.get("source", "Media")
                self.sessions = int(ev.get("sessions", self.sessions or 1))
                self.state = ev.get("state", "playing")
                self.track_pos = float(ev.get("pos", 0.0))
                self.track_dur = float(ev.get("dur", 0.0))
                self.pos_sync_ts = time.monotonic()
                if self.state != "playing":
                    self.bass = self.mid = self.treble = 0.0
                cover_b64 = ev.get("cover_b64")
                if cover_b64:
                    try:
                        self.renderer.load_cover(base64.b64decode(cover_b64))
                        self._static_drawn_sig = None
                        if self.theme_name == "adaptive":
                            self._apply_theme()
                    except Exception:
                        pass
                self._update_track_labels()
                lkey = (self.title.strip(), self.artist.strip())
                if lkey != self._last_lyric_key or self.lyrics_status == "none":
                    self._last_lyric_key = lkey
                    self._lyric_auto_retried = False
                    self.lyrics_data = None
                    self.lyrics_status = "loading"
                    self._lyric_req_id = self.lyrics_mgr.fetch(self.title, self.artist, self.album, self.track_dur, None)
                    self._last_lyric_sig = ()
                    self._render_lyrics()
            elif kind == "live_empty":
                self.title = ""
                self.artist = ""
                self.state = "idle"
                self.track_pos = 0.0
                self.track_dur = 0.0
                self.bass = self.mid = self.treble = 0.0
                self.renderer.load_cover(None)
                self.lyrics_data = None
                self.lyrics_status = "idle"
                self._last_lyric_key = ()
                self._update_track_labels()
                self._render_lyrics()

    def _update_track_labels(self):
        if not self.title:
            self.root.title("void-widget // Live Lyrics")
            self.lbl_title.configure(text="Nothing Playing")
            self.lbl_artist.configure(text="Play a track in Spotify, Feishin, or browser")
            self.lbl_src.configure(text="Waiting for media...")
            self.btn_play.configure(text=f" {SYM_PLAY} ")
            return
        self.root.title(f"{self.title} - {self.artist} | void-widget")
        max_c = 44 if self.expanded else 34
        t_txt = self.title if len(self.title) <= max_c else self.title[: max_c - 1] + "..."
        a_txt = self.artist if len(self.artist) <= max_c else self.artist[: max_c - 1] + "..."
        self.lbl_title.configure(text=t_txt)
        self.lbl_artist.configure(text=a_txt)
        app_tag = f"{self.source} ({self.sessions} apps)" if self.sessions > 1 else self.source
        self.lbl_src.configure(text=app_tag)
        self.btn_play.configure(text=f" {SYM_PAUSE} " if self.state == "playing" else f" {SYM_PLAY} ")

    def _render_lyrics(self):
        if self.lyrics_status == "idle":
            sig = ("idle",)
            if sig == self._last_lyric_sig:
                return
            self._last_lyric_sig = sig
            self.lbl_lyr_prev.configure(text="")
            self.lbl_lyr_cur.configure(text="Play music to stream synced lyrics")
            self.lbl_lyr_next.configure(text="m: style  r: quality  t: theme  a: pin")
            return
        if self.lyrics_status == "loading":
            sig = ("loading",)
            if sig == self._last_lyric_sig:
                return
            self._last_lyric_sig = sig
            self.lbl_lyr_prev.configure(text="")
            self.lbl_lyr_cur.configure(text="Fetching synced lyrics...")
            self.lbl_lyr_next.configure(text="")
            return
        if self.lyrics_data is None or not self.lyrics_data.has_any:
            sig = ("none",)
            if sig == self._last_lyric_sig:
                return
            self._last_lyric_sig = sig
            self.lbl_lyr_prev.configure(text="")
            self.lbl_lyr_cur.configure(text="No synced lyrics found")
            self.lbl_lyr_next.configure(text="Press u or double-click here to retry")
            return

        pos = self._current_pos()
        prev_l, cur_l, next_l, idx = self.lyrics_data.get_window(pos, self.lyric_offset)
        sig = ("line", idx, round(self.lyric_offset, 2))
        if sig == self._last_lyric_sig:
            return
        self._last_lyric_sig = sig
        self.lbl_lyr_prev.configure(text=prev_l)
        self.lbl_lyr_cur.configure(text=cur_l)
        self.lbl_lyr_next.configure(text=next_l)

    def _render_progress_and_eq(self):
        pos = self._current_pos()
        pos_s = _fmt_time(pos)
        dur_s = _fmt_time(self.track_dur)
        if pos_s != self._last_pos_str:
            self._last_pos_str = pos_s
            self.lbl_pos.configure(text=pos_s)
        if dur_s != self._last_dur_str:
            self._last_dur_str = dur_s
            self.lbl_dur.configure(text=dur_s)

        pw = max(20, self.prog_canvas.winfo_width())
        fw = int(pw * max(0.0, min(1.0, pos / self.track_dur))) if self.track_dur > 0 else 0
        psig = (pw, fw)
        if psig != self._last_prog_sig:
            self._last_prog_sig = psig
            cy = self.prog_h // 2
            self.prog_canvas.coords(self._prog_bg_id, 0, cy - 1, pw, cy + 1)
            if fw > 0:
                self.prog_canvas.coords(self._prog_fg_id, 0, cy - 2, fw, cy + 2)
            else:
                self.prog_canvas.coords(self._prog_fg_id, 0, 0, 0, 0)

        h_max = max(6, self.eq_h - self._s(3))
        b_h = max(2, int(min(1.0, self.smooth_bass * 1.35) * h_max))
        m_h = max(2, int(min(1.0, self.smooth_mid * 1.35) * h_max))
        t_h = max(2, int(min(1.0, self.treble * 1.50) * h_max))
        esig = (b_h, m_h, t_h)
        if esig != self._last_eq_sig:
            self._last_eq_sig = esig
            bw = self._s(6)
            step = self._s(10)
            y1 = self.eq_h - self._s(2)
            for i, (cid, bh) in enumerate(zip(self._eq_ids, esig)):
                x0 = self._s(3) + i * step
                self.eq_canvas.coords(cid, x0, y1 - bh, x0 + bw, y1)

    def _blit_art(self, im: Image.Image):
        if self._tk_img is None or self._tk_img_size != self.art_size:
            self._tk_img = ImageTk.PhotoImage(im)
            self._tk_img_size = self.art_size
            self.art_canvas.itemconfig(self._img_item, image=self._tk_img)
            return
        try:
            self._tk_img.paste(im)
        except Exception:
            self._tk_img = ImageTk.PhotoImage(im)
            self.art_canvas.itemconfig(self._img_item, image=self._tk_img)

    def _tick(self):
        now = time.monotonic()
        self._drain_events()

        self.smooth_bass = self.smooth_bass * 0.60 + self.bass * 0.40
        self.slow_bass = self.slow_bass * 0.90 + self.bass * 0.10
        self.smooth_mid = self.smooth_mid * 0.65 + self.mid * 0.35
        punch = min(max(0.0, self.smooth_bass - self.slow_bass) * 4.2, 1.0)

        paused = self.state != "playing"
        static = (self.eco_mode or paused) and self.renderer.cover_arr is not None
        static_sig = (self.renderer.cover_id, self.renderer.style, self.renderer.quality, self.art_size, static)

        if (not static) or (self._static_drawn_sig != static_sig):
            im = self.renderer.render_image(
                self.art_size,
                now - self._t0,
                min(1.0, self.smooth_bass * 1.3),
                min(1.0, self.smooth_mid * 1.3),
                punch,
                self.theme_c["accent_bright"],
                static=static,
            )
            self._blit_art(im)
            self._static_drawn_sig = static_sig if static else None
            self._fps_frames += 1

        if now - self._fps_ts >= 0.8:
            self._fps = self._fps_frames / (now - self._fps_ts)
            self._fps_frames = 0
            self._fps_ts = now
            fps_txt = "eco" if (static and self.eco_mode) else (f"{self._fps:.0f}fps" if not paused else "idle")
            self.lbl_fps.configure(text=fps_txt)

        if self.lyrics_data and self.lyrics_data.has_synced:
            self._render_lyrics()
        self._render_progress_and_eq()

        delay = 100 if static else max(4, int(16 - (time.monotonic() - now) * 1000))
        self.root.after(delay, self._tick)

    def _quit(self):
        try:
            self.backend.shutdown()
        except Exception:
            pass
        self.root.destroy()

    def run(self):
        self.root.protocol("WM_DELETE_WINDOW", self._quit)
        self.root.mainloop()


def launch_widget():
    VoidWidgetApp().run()


if __name__ == "__main__":
    launch_widget()
