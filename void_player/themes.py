import numpy as np

THEME_ORDER = ["void", "adaptive", "mono", "catppuccin", "gruvbox"]

THEMES = {
    "void": {
        "name": "void",
        "accent": "#7c3aed",
        "accent_bright": "#a78bfa",
        "accent_soft": "#c4b5fd",
        "border": "#2e1f47",
        "border_dim": "#27272a",
        "text": "#ede9fe",
        "muted": "#71717a",
    },
    "adaptive": {
        "name": "adaptive",
        "accent": "#7c3aed",
        "accent_bright": "#a78bfa",
        "accent_soft": "#c4b5fd",
        "border": "#2e1f47",
        "border_dim": "#27272a",
        "text": "#f4f4f5",
        "muted": "#71717a",
    },
    "mono": {
        "name": "mono",
        "accent": "#a1a1aa",
        "accent_bright": "#e4e4e7",
        "accent_soft": "#d4d4d8",
        "border": "#3f3f46",
        "border_dim": "#27272a",
        "text": "#fafafa",
        "muted": "#71717a",
    },
    "catppuccin": {
        "name": "catppuccin",
        "accent": "#cba6f7",
        "accent_bright": "#b4befe",
        "accent_soft": "#f5c2e7",
        "border": "#313244",
        "border_dim": "#24273a",
        "text": "#cdd6f4",
        "muted": "#6c7086",
    },
    "gruvbox": {
        "name": "gruvbox",
        "accent": "#d79921",
        "accent_bright": "#fabd2f",
        "accent_soft": "#ebdbb2",
        "border": "#504945",
        "border_dim": "#32302f",
        "text": "#fbf1c7",
        "muted": "#928374",
    },
}


def _to_hex(rgb: np.ndarray) -> str:
    c = np.clip(rgb * 255.0, 0, 255).astype(np.int32)
    return f"#{int(c[0]):02x}{int(c[1]):02x}{int(c[2]):02x}"


def extract_adaptive_theme(cover_arr: np.ndarray | None) -> dict:
    if cover_arr is None:
        return dict(THEMES["void"], name="adaptive")
    try:
        sub = cover_arr[::6, ::6].reshape(-1, 3)
        cmax = sub.max(axis=1)
        cmin = sub.min(axis=1)
        sat = cmax - cmin
        lum = 0.299 * sub[:, 0] + 0.587 * sub[:, 1] + 0.114 * sub[:, 2]

        mask = (sat > 0.16) & (lum > 0.10) & (lum < 0.92)
        if np.count_nonzero(mask) < 20:
            return dict(THEMES["mono"], name="adaptive")

        cand = sub[mask]
        score = sat[mask] * (0.4 + lum[mask])
        cutoff = float(np.percentile(score, 82))
        top = cand[score >= cutoff]
        base = top.mean(axis=0)

        peak = float(base.max())
        if peak > 0.01:
            accent = np.clip(base * (0.82 / peak), 0.0, 1.0)
        else:
            accent = np.array([0.49, 0.23, 0.93], dtype=np.float32)

        bright = np.clip(accent * 0.72 + 0.28, 0.0, 1.0)
        soft = np.clip(accent * 0.45 + 0.55, 0.0, 1.0)
        border = np.clip(accent * 0.42, 0.08, 1.0)
        return {
            "name": "adaptive",
            "accent": _to_hex(accent),
            "accent_bright": _to_hex(bright),
            "accent_soft": _to_hex(soft),
            "border": _to_hex(border),
            "border_dim": "#27272a",
            "text": "#f4f4f5",
            "muted": "#71717a",
        }
    except Exception:
        return dict(THEMES["void"], name="adaptive")


def resolve_theme(name: str, cover_arr: np.ndarray | None = None) -> dict:
    if name == "adaptive":
        return extract_adaptive_theme(cover_arr)
    return dict(THEMES.get(name, THEMES["void"]))
