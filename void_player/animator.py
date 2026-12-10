import io
import math
import time
import numpy as np
from PIL import Image, ImageEnhance
from rich.color import Color
from rich.segment import Segment
from rich.style import Style
from textual.strip import Strip

RAMP_BYTES = np.frombuffer(
    b"  .,:;~-_+<>i!lI?/|()1{}[]rcvunxzjftLCJUYXZO0Qoahkbdpqwm*WMB8&%$#@",
    dtype=np.uint8,
)
RAMP_MAX = len(RAMP_BYTES) - 1
HALF_BLOCK = chr(0x2580)
BRAILLE_CHARS = [" "] + [chr(0x2800 + i) for i in range(1, 256)]
BAYER_4X2 = np.array(
    [[0.08, 0.44], [0.62, 0.26], [0.17, 0.53], [0.70, 0.35]],
    dtype=np.float32,
)[None, :, None, :]
BAYER_4X4 = (
    np.array(
        [
            [0, 8, 2, 10],
            [12, 4, 14, 6],
            [3, 11, 1, 9],
            [15, 7, 13, 5],
        ],
        dtype=np.float32,
    )
    / 16.0
    - 0.5
)
BLACK_COLOR = Color.from_rgb(0, 0, 0)
BLACK_STYLE = Style(color=BLACK_COLOR, bgcolor=BLACK_COLOR)


class AsciiAnimator:
    def __init__(self):
        self.cover_arr: np.ndarray | None = None
        self._cover_id: int = 0
        self.modes = ["cover", "prism", "void"]
        self.mode_idx = 0
        self.render_modes = ["halfblock", "ascii", "braille"]
        self.render_idx = 0
        self.eco_mode: bool = False
        self.smooth_bass = 0.0
        self.slow_bass = 0.0
        self.smooth_mid = 0.0
        self.smooth_treble = 0.0
        self.speed = 1.25
        self.phase_t = 0.0
        self.last_tick = time.monotonic()
        self._grid_key: tuple[int, int, str] | None = None
        self._X: np.ndarray | None = None
        self._Y: np.ndarray | None = None
        self._roi: tuple[int, int, int, int, int, int, int, int] = (0, 0, 0, 0, 0, 0, 0, 0)
        self._roi_X: np.ndarray | None = None
        self._roi_Y: np.ndarray | None = None
        self._roi_grain: np.ndarray | None = None
        self._dither_cache: dict[tuple[int, int], np.ndarray] = {}
        self._blank_strip_cache: tuple[int, Strip] | None = None
        self._frame_half: float = 0.94
        self._aspect: float = 1.0
        self._fg_cache: dict[int, Style] = {}
        self._hb_cache: dict[int, Style] = {}
        self._static_key: tuple | None = None
        self._static_strips: list[Strip] | None = None
        self._row_sig: tuple | None = None
        self._prev_keys: np.ndarray | None = None
        self._prev_aux: np.ndarray | None = None
        self._prev_strips: list[Strip] | None = None

    @property
    def active_mode(self) -> str:
        mode = self.modes[self.mode_idx]
        if mode == "cover" and self.cover_arr is None:
            return "prism"
        return mode

    @property
    def active_render_mode(self) -> str:
        return self.render_modes[self.render_idx]

    def _reset_caches(self):
        self._static_key = None
        self._static_strips = None
        self._row_sig = None
        self._prev_keys = None
        self._prev_aux = None
        self._prev_strips = None

    def set_mode(self, name: str):
        if name in self.modes:
            self.mode_idx = self.modes.index(name)
            self._reset_caches()

    def set_render_mode(self, name: str):
        if name in self.render_modes:
            self.render_idx = self.render_modes.index(name)
            self._fg_cache.clear()
            self._hb_cache.clear()
            self._reset_caches()

    def toggle_eco(self) -> bool:
        self.eco_mode = not self.eco_mode
        self._reset_caches()
        return self.eco_mode

    def cycle_mode(self) -> str:
        self.mode_idx = (self.mode_idx + 1) % len(self.modes)
        self._reset_caches()
        return self.active_mode

    def cycle_render_mode(self) -> str:
        self.render_idx = (self.render_idx + 1) % len(self.render_modes)
        self._fg_cache.clear()
        self._hb_cache.clear()
        self._reset_caches()
        return self.active_render_mode

    def adjust_speed(self, delta: float) -> float:
        self.speed = round(max(0.4, min(2.8, self.speed + delta)), 2)
        return self.speed

    def load_cover(self, image_bytes: bytes | None):
        self._cover_id += 1
        self._reset_caches()
        if not image_bytes:
            self.cover_arr = None
            return
        try:
            img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
            img = img.resize((360, 360), Image.Resampling.LANCZOS)
            img = ImageEnhance.Sharpness(img).enhance(1.35)
            img = ImageEnhance.Contrast(img).enhance(1.08)
            arr = np.asarray(img, dtype=np.float32) / 255.0
            lum = 0.299 * arr[..., 0] + 0.587 * arr[..., 1] + 0.114 * arr[..., 2]
            p96 = float(np.percentile(lum, 96))
            if p96 > 0.04:
                gain = min(1.85, 0.92 / max(p96, 0.22))
                arr = np.clip(arr * gain, 0.0, 1.0)
            arr = np.power(arr, 0.82)
            self.cover_arr = arr
            self.mode_idx = 0
        except Exception:
            self.cover_arr = None

    def _blank_strip(self, cols: int) -> Strip:
        if self._blank_strip_cache is None or self._blank_strip_cache[0] != cols:
            self._blank_strip_cache = (cols, Strip([Segment(" " * cols, BLACK_STYLE)], cols))
        return self._blank_strip_cache[1]

    def _get_grid(self, cols: int, rows: int, rmode: str):
        key = (cols, rows, rmode)
        if self._grid_key != key:
            aspect = cols / max(rows * 2.04, 1.0)
            if rmode == "halfblock":
                sx, sy = 1, 2
            elif rmode == "braille":
                sx, sy = 2, 4
            else:
                sx, sy = 1, 1
            gw, gh = cols * sx, rows * sy
            xs = np.linspace(-aspect, aspect, gw, dtype=np.float32)
            ys = np.linspace(-1.0, 1.0, gh, dtype=np.float32)
            self._X, self._Y = np.meshgrid(xs, ys)
            self._aspect = aspect
            frame = min(1.0, aspect) * 0.95
            self._frame_half = frame

            x_idx = np.flatnonzero(np.abs(xs) <= frame)
            y_idx = np.flatnonzero(np.abs(ys) <= frame)
            if len(x_idx) > 0 and len(y_idx) > 0:
                c0 = (int(x_idx[0]) // sx) * sx
                c1 = min(gw, ((int(x_idx[-1]) + sx) // sx) * sx)
                r0 = (int(y_idx[0]) // sy) * sy
                r1 = min(gh, ((int(y_idx[-1]) + sy) // sy) * sy)
            else:
                c0, c1, r0, r1 = 0, gw, 0, gh

            col0, col1 = c0 // sx, c1 // sx
            row0, row1 = r0 // sy, r1 // sy
            self._roi = (r0, r1, c0, c1, row0, row1, col0, col1)
            self._roi_X = self._X[r0:r1, c0:c1]
            self._roi_Y = self._Y[r0:r1, c0:c1]
            rng = np.random.default_rng(29)
            self._roi_grain = rng.uniform(-1.0, 1.0, size=(8, r1 - r0, c1 - c0)).astype(np.float32)
            self._dither_cache.clear()
            self._grid_key = key
            self._reset_caches()
        return self._X, self._Y, self._aspect

    def _get_dither(self, h: int, w: int) -> np.ndarray:
        k = (h, w)
        d = self._dither_cache.get(k)
        if d is None:
            if len(self._dither_cache) > 4:
                self._dither_cache.clear()
            d = np.tile(BAYER_4X4, ((h + 3) // 4, (w + 3) // 4))[:h, :w, None]
            self._dither_cache[k] = d
        return d

    def _get_fg_style(self, k: int) -> Style:
        style = self._fg_cache.get(k)
        if style is None:
            if len(self._fg_cache) > 4096:
                self._fg_cache.clear()
            style = Style(
                color=Color.from_rgb((k >> 16) & 255, (k >> 8) & 255, k & 255),
                bgcolor=BLACK_COLOR,
            )
            self._fg_cache[k] = style
        return style

    def _get_hb_style(self, k: int) -> Style:
        style = self._hb_cache.get(k)
        if style is None:
            if len(self._hb_cache) > 8192:
                self._hb_cache.clear()
            fg = (k >> 24) & 0xFFFFFF
            bg = k & 0xFFFFFF
            style = Style(
                color=Color.from_rgb((fg >> 16) & 255, (fg >> 8) & 255, fg & 255),
                bgcolor=Color.from_rgb((bg >> 16) & 255, (bg >> 8) & 255, bg & 255),
            )
            self._hb_cache[k] = style
        return style

    @staticmethod
    def _seg_dist(X: np.ndarray, Y: np.ndarray, ax: float, ay: float, bx: float, by: float):
        dx = bx - ax
        dy = by - ay
        len2 = dx * dx + dy * dy + 1e-8
        u = np.clip(((X - ax) * dx + (Y - ay) * dy) / len2, 0.0, 1.0)
        px = ax + u * dx
        py = ay + u * dy
        return np.hypot(X - px, Y - py), u

    def _render_cover_roi(self, t: float, bass: float, mid: float, treble: float, punch: float, static: bool = False) -> np.ndarray:
        assert self.cover_arr is not None
        assert self._roi_X is not None and self._roi_Y is not None and self._roi_grain is not None
        h, w, _ = self.cover_arr.shape
        X = self._roi_X
        Y = self._roi_Y
        frame = self._frame_half

        if static:
            inv = 0.5 / frame
            ix = np.clip(((X * inv + 0.5) * (w - 1)).astype(np.int32), 0, w - 1)
            iy = np.clip(((Y * inv + 0.5) * (h - 1)).astype(np.int32), 0, h - 1)
            return self.cover_arr[iy, ix].copy()

        zoom = 1.018 + 0.012 * math.sin(t * 1.8) + 0.024 * bass + 0.044 * punch
        inv = 0.5 / (frame * zoom)
        ix = np.clip(((X * inv + 0.5) * (w - 1)).astype(np.int32), 0, w - 1)
        iy = np.clip(((Y * inv + 0.5) * (h - 1)).astype(np.int32), 0, h - 1)

        sampled = self.cover_arr[iy, ix]
        boost = np.float32(1.0 + 0.14 * bass + 0.12 * mid + 0.28 * punch)
        out = sampled * boost

        if self.active_render_mode != "halfblock":
            grain_amp = np.float32(0.024 + 0.032 * treble + 0.022 * punch)
            grain = self._roi_grain[int(t * 10.0) % 8] * grain_amp
            lit = np.max(sampled, axis=-1) > 0.032
            out[lit] += grain[lit, None]
        np.clip(out, 0.0, 1.0, out=out)
        return out

    def _render_prism(self, X: np.ndarray, Y: np.ndarray, aspect: float, t: float, bass: float, mid: float, treble: float, punch: float) -> np.ndarray:
        rgb = np.zeros((X.shape[0], X.shape[1], 3), dtype=np.float32)
        kick = bass + 0.9 * punch

        v0x, v0y = -0.08, -0.60
        v1x, v1y = -0.66, 0.46
        v2x, v2y = 0.50, 0.46

        d01, _ = self._seg_dist(X, Y, v0x, v0y, v1x, v1y)
        d12, _ = self._seg_dist(X, Y, v1x, v1y, v2x, v2y)
        d20, _ = self._seg_dist(X, Y, v2x, v2y, v0x, v0y)
        d_edge = np.minimum(np.minimum(d01, d12), d20)

        glass = (
            0.96 * np.exp(-((d_edge / 0.020) ** 2))
            + 0.28 * np.exp(-((d_edge / 0.068) ** 2))
        ) * (0.95 + 0.28 * kick)
        rgb += glass[..., None] * np.array([0.84, 0.86, 1.0], dtype=np.float32)

        ex, ey = -0.358, -0.091
        sx = -aspect - 0.15
        sy = ey + 0.26 * (ex - sx)
        d_beam, u_beam = self._seg_dist(X, Y, sx, sy, ex, ey)
        shimmer = 0.82 + 0.18 * np.sin(u_beam * 28.0 - t * 8.5)
        beam = (
            np.exp(-((d_beam / 0.016) ** 2))
            + 0.34 * np.exp(-((d_beam / 0.055) ** 2))
        ) * shimmer * (0.95 + 0.42 * kick)
        rgb += beam[..., None] * np.array([0.96, 0.96, 1.0], dtype=np.float32)

        hit = np.exp(-((np.hypot(X - ex, Y - ey) / 0.082) ** 2)) * (0.68 + 0.45 * kick)
        rgb += hit[..., None] * np.array([0.92, 0.92, 1.0], dtype=np.float32)

        in_tri = (
            (Y <= v1y)
            & (((X - v0x) * (v1y - v0y) - (Y - v0y) * (v1x - v0x)) >= 0.0)
            & (((X - v0x) * (v2y - v0y) - (Y - v0y) * (v2x - v0x)) <= 0.0)
        )
        u_in = np.clip((X - ex) / 0.58, 0.0, 1.0)
        y_top = ey + u_in * (-0.22 - ey)
        y_bot = ey + u_in * (0.06 - ey)
        dist_w = np.maximum(0.0, np.maximum(y_top - Y, Y - y_bot))
        wedge = (
            in_tri
            * np.exp(-((dist_w / 0.025) ** 2))
            * (0.58 - 0.18 * u_in)
            * (0.92 + 0.38 * mid)
        )
        rgb += wedge[..., None] * np.array([0.90, 0.88, 1.0], dtype=np.float32)

        spectrum = np.array([
            [1.00, 0.16, 0.24],
            [1.00, 0.50, 0.10],
            [1.00, 0.90, 0.18],
            [0.16, 0.92, 0.46],
            [0.18, 0.66, 1.00],
            [0.64, 0.30, 1.00],
        ], dtype=np.float32)

        ray_len = aspect + 0.7
        for kb, col in enumerate(spectrum):
            f = (kb + 0.5) / 6.0
            tr = 0.36 + f * 0.26
            bx0 = v0x + tr * (v2x - v0x)
            by0 = v0y + tr * (v2y - v0y)
            angle = 0.04 + f * 0.34
            bx1 = bx0 + math.cos(angle) * ray_len
            by1 = by0 + math.sin(angle) * ray_len

            dx_pos = np.clip(X - bx0, 0.0, 1.8)
            band_energy = bass if kb < 2 else (mid if kb < 4 else treble)
            wave = 0.016 * np.sin(dx_pos * 8.5 - t * 6.0 + kb * 0.85) * (0.8 + 2.6 * band_energy) * dx_pos
            d_b, u_b = self._seg_dist(X, Y - wave, bx0, by0, bx1, by1)
            w_b = 0.016 + 0.052 * u_b
            sh = 0.84 + 0.16 * np.sin(u_b * 24.0 - t * 6.8 + kb)
            fade = np.clip(1.06 - 0.30 * u_b, 0.24, 1.0)
            g_b = np.exp(-((d_b / w_b) ** 2)) * sh * fade * (0.88 + 0.50 * band_energy)
            rgb += g_b[..., None] * col

        spark = (0.045 + 0.055 * treble) * np.sin(X * 39.0 + Y * 27.0 + t * 5.8)
        lit = np.max(rgb, axis=-1) > 0.04
        rgb[lit] = np.clip(rgb[lit] + spark[lit, None], 0.0, 1.0)
        return np.clip(rgb, 0.0, 1.0)

    def _render_void(self, X: np.ndarray, Y: np.ndarray, t: float, bass: float, mid: float, treble: float, punch: float) -> np.ndarray:
        kick = bass + 0.9 * punch
        r = np.hypot(X, Y)
        ang = np.arctan2(Y, X)

        rings = np.sin(r * (10.5 + kick * 3.8) - t * 3.8 + np.sin(ang * 3.0 + t * 1.2))
        flow = np.sin(X * 4.2 + t * 1.6) * np.cos(Y * 3.8 - t * 1.4)
        field = 0.55 * rings + 0.45 * flow

        crest = np.exp(-(((field - 0.42) / 0.25) ** 2))
        halo = np.exp(-((r / (0.92 + 0.28 * kick)) ** 2))
        energy = np.clip(crest * (0.38 + 0.85 * halo) * (0.85 + 0.55 * kick), 0.0, 1.0)

        violet_mix = 0.5 + 0.5 * np.sin(ang * 2.0 - r * 3.0 + t * 1.3 + mid)
        red = energy * (0.58 + 0.34 * violet_mix)
        green = energy * (0.32 + 0.46 * (1.0 - violet_mix) * energy + 0.12 * treble)
        blue = energy * (0.90 + 0.10 * violet_mix)
        return np.clip(np.stack([red, green, blue], axis=-1), 0.0, 1.0)

    def _quant_step(self, area: int, heavy: bool = False) -> int:
        if area > 22000:
            return 48 if heavy else 40
        if area > 10000:
            return 24 if heavy else 24
        return 12 if heavy else 16

    def _encode_ascii(self, rgb: np.ndarray, cols: int, rows: int, row0: int, col0: int) -> tuple[list[Strip], bool]:
        sub_rows, sub_cols = rgb.shape[0], rgb.shape[1]
        lum = 0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]
        char_idx = np.clip((lum * RAMP_MAX).astype(np.int32), 0, RAMP_MAX)
        char_idx[lum < 0.032] = 0

        step = self._quant_step(cols * rows, heavy=False)
        q = ((rgb * 255.0).astype(np.int32) // step) * step + (step // 2)
        np.clip(q, 0, 255, out=q)
        keys = (q[..., 0] << 16) | (q[..., 1] << 8) | q[..., 2]
        keys[char_idx <= 1] = -1

        blank_strip = self._blank_strip(cols)
        sig = ("ascii", cols, rows, row0, col0, sub_rows, sub_cols)
        can_reuse = self._row_sig == sig and self._prev_keys is not None and self._prev_aux is not None and self._prev_strips is not None
        if can_reuse:
            diff_rows = np.any((keys != self._prev_keys) | (char_idx != self._prev_aux), axis=1)
            if not np.any(diff_rows):
                return self._prev_strips, False
            strips = list(self._prev_strips)
        else:
            strips = [blank_strip] * rows
            diff_rows = np.ones(sub_rows, dtype=bool)

        char_bytes = RAMP_BYTES[char_idx]
        char_bytes[char_idx <= 1] = 32
        flat_str = char_bytes.tobytes().decode("ascii")

        left_seg = Segment(" " * col0, BLACK_STYLE) if col0 > 0 else None
        right_pad = cols - (col0 + sub_cols)
        right_seg = Segment(" " * right_pad, BLACK_STYLE) if right_pad > 0 else None
        get_style = self._get_fg_style

        for r_i in np.flatnonzero(diff_rows).tolist():
            row_keys = keys[r_i]
            if row_keys[0] == -1 and bool(np.all(row_keys == -1)):
                strips[row0 + r_i] = blank_strip
                continue
            row_str = flat_str[r_i * sub_cols : (r_i + 1) * sub_cols]
            changes = np.flatnonzero(row_keys[1:] != row_keys[:-1]) + 1
            segs: list[Segment] = [left_seg] if left_seg is not None else []
            start = 0
            for end in changes.tolist():
                k = int(row_keys[start])
                segs.append(Segment(row_str[start:end], BLACK_STYLE if k == -1 else get_style(k)))
                start = end
            k = int(row_keys[start])
            segs.append(Segment(row_str[start:sub_cols], BLACK_STYLE if k == -1 else get_style(k)))
            if right_seg is not None:
                segs.append(right_seg)
            strips[row0 + r_i] = Strip(segs, cols)

        self._row_sig = sig
        self._prev_keys = keys
        self._prev_aux = char_idx
        self._prev_strips = strips
        return strips, True

    def _encode_halfblock(self, rgb: np.ndarray, cols: int, rows: int, row0: int, col0: int) -> tuple[list[Strip], bool]:
        sub_rows = rgb.shape[0] // 2
        sub_cols = rgb.shape[1]
        lum = 0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]
        step = self._quant_step(cols * rows, heavy=True)
        dith = self._get_dither(rgb.shape[0], rgb.shape[1]) * np.float32(step * 0.65)
        q = np.clip((rgb * 255.0) + dith, 0.0, 255.0).astype(np.int32)
        q = (q // step) * step
        q[lum < 0.025] = 0

        top = q[0::2]
        bot = q[1::2]
        top_k = (top[..., 0].astype(np.int64) << 16) | (top[..., 1].astype(np.int64) << 8) | top[..., 2].astype(np.int64)
        bot_k = (bot[..., 0].astype(np.int64) << 16) | (bot[..., 1].astype(np.int64) << 8) | bot[..., 2].astype(np.int64)
        keys = (top_k << 24) | bot_k

        blank_strip = self._blank_strip(cols)
        sig = ("halfblock", cols, rows, row0, col0, sub_rows, sub_cols)
        can_reuse = self._row_sig == sig and self._prev_keys is not None and self._prev_strips is not None
        if can_reuse:
            diff_rows = np.any(keys != self._prev_keys, axis=1)
            if not np.any(diff_rows):
                return self._prev_strips, False
            strips = list(self._prev_strips)
        else:
            strips = [blank_strip] * rows
            diff_rows = np.ones(sub_rows, dtype=bool)

        left_seg = Segment(" " * col0, BLACK_STYLE) if col0 > 0 else None
        right_pad = cols - (col0 + sub_cols)
        right_seg = Segment(" " * right_pad, BLACK_STYLE) if right_pad > 0 else None
        get_hb = self._get_hb_style

        for r_i in np.flatnonzero(diff_rows).tolist():
            row_keys = keys[r_i]
            if row_keys[0] == 0 and bool(np.all(row_keys == 0)):
                strips[row0 + r_i] = blank_strip
                continue
            changes = np.flatnonzero(row_keys[1:] != row_keys[:-1]) + 1
            segs: list[Segment] = [left_seg] if left_seg is not None else []
            start = 0
            for end in changes.tolist():
                k = int(row_keys[start])
                n = end - start
                segs.append(Segment(" " * n, BLACK_STYLE) if k == 0 else Segment(HALF_BLOCK * n, get_hb(k)))
                start = end
            k = int(row_keys[start])
            n = sub_cols - start
            segs.append(Segment(" " * n, BLACK_STYLE) if k == 0 else Segment(HALF_BLOCK * n, get_hb(k)))
            if right_seg is not None:
                segs.append(right_seg)
            strips[row0 + r_i] = Strip(segs, cols)

        self._row_sig = sig
        self._prev_keys = keys
        self._prev_aux = None
        self._prev_strips = strips
        return strips, True

    def _encode_braille(self, rgb: np.ndarray, cols: int, rows: int, row0: int, col0: int) -> tuple[list[Strip], bool]:
        sub_rows = rgb.shape[0] // 4
        sub_cols = rgb.shape[1] // 2
        lum = 0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]
        lum_4d = lum.reshape(sub_rows, 4, sub_cols, 2)
        bits = (lum_4d > BAYER_4X2) & (lum_4d > 0.05)

        bmask = (
            (bits[:, 0, :, 0].astype(np.uint16) << 0)
            | (bits[:, 1, :, 0].astype(np.uint16) << 1)
            | (bits[:, 2, :, 0].astype(np.uint16) << 2)
            | (bits[:, 0, :, 1].astype(np.uint16) << 3)
            | (bits[:, 1, :, 1].astype(np.uint16) << 4)
            | (bits[:, 2, :, 1].astype(np.uint16) << 5)
            | (bits[:, 3, :, 0].astype(np.uint16) << 6)
            | (bits[:, 3, :, 1].astype(np.uint16) << 7)
        )

        rgb_5d = rgb.reshape(sub_rows, 4, sub_cols, 2, 3)
        cell_rgb = np.clip(rgb_5d.max(axis=(1, 3)) * 0.65 + rgb_5d.mean(axis=(1, 3)) * 0.35, 0.0, 1.0)
        step = self._quant_step(cols * rows, heavy=False)
        q = ((cell_rgb * 255.0).astype(np.int32) // step) * step + (step // 2)
        np.clip(q, 0, 255, out=q)
        keys = (q[..., 0] << 16) | (q[..., 1] << 8) | q[..., 2]
        keys[bmask == 0] = -1

        blank_strip = self._blank_strip(cols)
        sig = ("braille", cols, rows, row0, col0, sub_rows, sub_cols)
        can_reuse = self._row_sig == sig and self._prev_keys is not None and self._prev_aux is not None and self._prev_strips is not None
        if can_reuse:
            diff_rows = np.any((keys != self._prev_keys) | (bmask != self._prev_aux), axis=1)
            if not np.any(diff_rows):
                return self._prev_strips, False
            strips = list(self._prev_strips)
        else:
            strips = [blank_strip] * rows
            diff_rows = np.ones(sub_rows, dtype=bool)

        left_seg = Segment(" " * col0, BLACK_STYLE) if col0 > 0 else None
        right_pad = cols - (col0 + sub_cols)
        right_seg = Segment(" " * right_pad, BLACK_STYLE) if right_pad > 0 else None
        get_style = self._get_fg_style
        btable = BRAILLE_CHARS

        for r_i in np.flatnonzero(diff_rows).tolist():
            row_keys = keys[r_i]
            if row_keys[0] == -1 and bool(np.all(row_keys == -1)):
                strips[row0 + r_i] = blank_strip
                continue
            row_str = "".join(btable[m] for m in bmask[r_i].tolist())
            changes = np.flatnonzero(row_keys[1:] != row_keys[:-1]) + 1
            segs: list[Segment] = [left_seg] if left_seg is not None else []
            start = 0
            for end in changes.tolist():
                k = int(row_keys[start])
                segs.append(Segment(row_str[start:end], BLACK_STYLE if k == -1 else get_style(k)))
                start = end
            k = int(row_keys[start])
            segs.append(Segment(row_str[start:sub_cols], BLACK_STYLE if k == -1 else get_style(k)))
            if right_seg is not None:
                segs.append(right_seg)
            strips[row0 + r_i] = Strip(segs, cols)

        self._row_sig = sig
        self._prev_keys = keys
        self._prev_aux = bmask
        self._prev_strips = strips
        return strips, True

    def render_strips(self, cols: int, rows: int, bass: float, mid: float, treble: float, paused: bool = False) -> tuple[list[Strip], bool]:
        cols = max(16, cols)
        rows = max(8, rows)

        rmode = self.active_render_mode
        mode = self.active_mode
        static_cover = (mode == "cover") and (self.eco_mode or paused)
        skey = (cols, rows, mode, rmode, self._cover_id, static_cover)
        if static_cover and self._static_key == skey and self._static_strips is not None:
            return self._static_strips, False

        now = time.monotonic()
        dt = min(now - self.last_tick, 0.1)
        self.last_tick = now
        if not paused:
            self.phase_t += dt * self.speed

        self.smooth_bass = self.smooth_bass * 0.55 + bass * 0.45
        self.slow_bass = self.slow_bass * 0.90 + bass * 0.10
        self.smooth_mid = self.smooth_mid * 0.62 + mid * 0.38
        self.smooth_treble = self.smooth_treble * 0.55 + treble * 0.45

        b = min(self.smooth_bass * 1.4, 1.0)
        m = min(self.smooth_mid * 1.4, 1.0)
        tr = min(self.smooth_treble * 1.4, 1.0)
        punch = min(max(0.0, self.smooth_bass - self.slow_bass) * 4.5, 1.0)

        X, Y, aspect = self._get_grid(cols, rows, rmode)
        t = self.phase_t

        if mode == "cover":
            rgb = self._render_cover_roi(t, b, m, tr, punch, static=static_cover)
            _, _, _, _, row0, _, col0, _ = self._roi
        elif mode == "prism":
            rgb = self._render_prism(X, Y, aspect, t, b, m, tr, punch)
            row0, col0 = 0, 0
        else:
            rgb = self._render_void(X, Y, t, b, m, tr, punch)
            row0, col0 = 0, 0

        if rmode == "halfblock":
            strips, changed = self._encode_halfblock(rgb, cols, rows, row0, col0)
        elif rmode == "braille":
            strips, changed = self._encode_braille(rgb, cols, rows, row0, col0)
        else:
            strips, changed = self._encode_ascii(rgb, cols, rows, row0, col0)

        if static_cover:
            self._static_key = skey
            self._static_strips = strips
        return strips, changed
