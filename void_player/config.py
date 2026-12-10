import json
import tomllib
from pathlib import Path

CONFIG_DIR = Path.home() / ".config" / "void-player"
CONFIG_PATH = CONFIG_DIR / "config.toml"

DEFAULTS = {
    "music_dir": "",
    "preferred_dac": "",
    "theme": "void",
    "render_mode": "halfblock",
    "shader": "cover",
    "speed": 1.25,
    "volume": 100,
    "shuffle": False,
    "repeat": "all",
    "eco_mode": False,
    "show_lyrics": True,
    "widget_style": "hd",
    "widget_quality": "high",
    "start_live": False,
}


def resolve_music_dir(configured: str) -> Path:
    if configured:
        p = Path(configured).expanduser()
        if p.exists() and p.is_dir():
            return p
    for cand in (
        Path.home() / "Music" / "FLAC",
        Path.home() / "Music",
        Path.home() / "Downloads",
    ):
        if cand.exists() and cand.is_dir():
            return cand
    return Path.home()


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    if CONFIG_PATH.exists():
        try:
            with CONFIG_PATH.open("rb") as f:
                raw = tomllib.load(f)
            for k, default_v in DEFAULTS.items():
                if k in raw and isinstance(raw[k], type(default_v)):
                    cfg[k] = raw[k]
                elif k == "speed" and isinstance(raw.get(k), (int, float)):
                    cfg[k] = float(raw[k])
                elif k == "volume" and isinstance(raw.get(k), (int, float)):
                    cfg[k] = int(max(0, min(100, raw[k])))
        except Exception:
            pass
    else:
        save_config(cfg)
    return cfg


def save_config(cfg: dict) -> None:
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        spd = float(cfg.get("speed", 1.25))
        vol = int(max(0, min(100, cfg.get("volume", 100))))
        shf = "true" if cfg.get("shuffle", False) else "false"
        eco = "true" if cfg.get("eco_mode", False) else "false"
        lyr = "true" if cfg.get("show_lyrics", True) else "false"
        start_live = "true" if cfg.get("start_live", False) else "false"
        lines = [
            "# void-player configuration",
            "music_dir = " + json.dumps(str(cfg.get("music_dir", ""))),
            "preferred_dac = " + json.dumps(str(cfg.get("preferred_dac", ""))),
            "theme = " + json.dumps(str(cfg.get("theme", "void"))),
            "render_mode = " + json.dumps(str(cfg.get("render_mode", "halfblock"))),
            "shader = " + json.dumps(str(cfg.get("shader", "cover"))),
            f"speed = {spd:.2f}",
            f"volume = {vol}",
            f"shuffle = {shf}",
            "repeat = " + json.dumps(str(cfg.get("repeat", "all"))),
            f"eco_mode = {eco}",
            f"show_lyrics = {lyr}",
            "widget_style = " + json.dumps(str(cfg.get("widget_style", "hd"))),
            "widget_quality = " + json.dumps(str(cfg.get("widget_quality", "high"))),
            f"start_live = {start_live}",
        ]
        CONFIG_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except Exception:
        pass
