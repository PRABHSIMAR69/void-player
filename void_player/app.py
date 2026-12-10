import base64
import random
import shutil
import string
import subprocess
import sys
import threading
import time
from pathlib import Path
from rich.segment import Segment
from textual import on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.strip import Strip
from textual.widget import Widget
from textual.widgets import Button, Input, Label, ListItem, ListView, Static
from void_player.animator import BLACK_STYLE, AsciiAnimator
from void_player.backend import create_backend, detect_platform, to_windows_path
from void_player.config import load_config, resolve_music_dir, save_config
from void_player.library import SUPPORTED_EXTS, Track, extract_cover_bytes, scan_library
from void_player.lyrics import LyricsData, LyricsManager
from void_player.themes import THEME_ORDER, resolve_theme

REPEAT_MODES = ["off", "all", "one"]


def _fmt_time(sec: float) -> str:
    s = max(0, int(sec))
    mins, rem = divmod(s, 60)
    return f"{mins:02d}:{rem:02d}"


def _fuzzy_match(query: str, text: str) -> bool:
    q = query.strip().lower()
    if not q:
        return True
    t = text.lower()
    if q in t:
        return True
    it = iter(t)
    return all(ch in it for ch in q)


def _quick_roots() -> list[tuple[str, Path]]:
    roots: list[tuple[str, Path]] = []
    for label, p in [
        ("Music", Path.home() / "Music"),
        ("Downloads", Path.home() / "Downloads"),
        ("Home", Path.home()),
    ]:
        if p.exists():
            roots.append((label, p))
    if sys.platform == "win32":
        for ch in string.ascii_uppercase:
            dp = Path(f"{ch}:/")
            if dp.exists():
                roots.append((f"Drive {ch}:", dp))
    elif detect_platform() == "wsl":
        for ch in ("c", "d", "e", "f"):
            dp = Path(f"/mnt/{ch}")
            if dp.exists():
                roots.append((f"Win {ch.upper()}:", dp))
    return roots


class MiniBtn(Button):
    can_focus = False


class AsciiCanvas(Widget):
    def __init__(self, visualizer: AsciiAnimator, **kwargs):
        super().__init__(**kwargs)
        self.visualizer = visualizer
        self._strips: list[Strip] = []

    def render_frame(self, bass: float, mid: float, treble: float, paused: bool = False) -> bool:
        w = self.content_size.width
        h = self.content_size.height
        if w < 16 or h < 8:
            return False
        strips, changed = self.visualizer.render_strips(w, h, bass, mid, treble, paused=paused)
        self._strips = strips
        if changed:
            self.refresh()
        return changed

    def render_line(self, y: int) -> Strip:
        if 0 <= y < len(self._strips):
            return self._strips[y]
        w = max(1, self.content_size.width)
        return Strip([Segment(" " * w, BLACK_STYLE)], w)


class FolderModal(ModalScreen):
    CSS = """
    FolderModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.80);
    }
    #folder-box {
        width: 74;
        max-width: 94%;
        height: 24;
        background: #000000;
        border: solid #7c3aed;
        border-title-color: #a78bfa;
        padding: 1;
    }
    #folder-input {
        height: 3;
        background: #09090b;
        color: #ede9fe;
        border: solid #27272a;
        margin-bottom: 1;
    }
    #dir-list {
        height: 1fr;
        background: #000000;
        scrollbar-color: #3f3f46;
        scrollbar-background: #000000;
    }
    #folder-actions {
        height: 1;
        margin-top: 1;
    }
    #folder-actions Button {
        min-width: 14;
        height: 1;
        border: none;
        background: #18181b;
        color: #ede9fe;
        margin-right: 1;
    }
    #folder-hint {
        height: 1;
        color: #71717a;
        margin-top: 1;
    }
    """

    BINDINGS = [
        ("escape", "cancel", "Cancel"),
        ("s", "select_current", "Select"),
        ("backspace", "go_parent", "Parent"),
        ("j", "down", "Down"),
        ("k", "up", "Up"),
    ]

    def __init__(self, current_dir: Path, theme: dict):
        super().__init__()
        self.current_dir = current_dir.expanduser().resolve() if current_dir.exists() else Path.home()
        self.theme_c = theme
        self.entries: list[Path] = []

    def compose(self) -> ComposeResult:
        ab = self.theme_c["accent_bright"]
        with Vertical(id="folder-box"):
            yield Input(value=str(self.current_dir), placeholder="Type or paste a folder path and press Enter...", id="folder-input")
            yield ListView(id="dir-list")
            with Horizontal(id="folder-actions"):
                yield MiniBtn("Select This Folder", id="btn-folder-select")
                yield MiniBtn("Cancel", id="btn-folder-cancel")
            yield Static(
                f"[bold {ab}]enter[/] open   [bold {ab}]s[/] select current   [bold {ab}]backspace[/] up   [bold {ab}]esc[/] cancel",
                id="folder-hint",
            )

    def on_mount(self):
        box = self.query_one("#folder-box", Vertical)
        box.styles.border = ("solid", self.theme_c["accent"])
        box.styles.border_title_color = self.theme_c["accent_bright"]
        self._load_dir(self.current_dir)
        self.query_one("#dir-list", ListView).focus()

    def _in_input(self) -> bool:
        return isinstance(self.focused, Input)

    def _count_audio(self, folder: Path) -> int:
        n = 0
        try:
            for item in folder.iterdir():
                if item.is_file() and item.suffix.lower() in SUPPORTED_EXTS:
                    n += 1
                    if n >= 99:
                        break
        except Exception:
            pass
        return n

    def _load_dir(self, path: Path):
        if not path.exists() or not path.is_dir():
            return
        self.current_dir = path.resolve()
        box = self.query_one("#folder-box", Vertical)
        audio_here = self._count_audio(self.current_dir)
        tag = f"{audio_here}+ audio files here" if audio_here >= 99 else f"{audio_here} audio files here"
        box.border_title = f" select music folder // {tag} "

        inp = self.query_one("#folder-input", Input)
        inp.value = str(self.current_dir)

        lv = self.query_one("#dir-list", ListView)
        lv.clear()
        self.entries = []
        ac = self.theme_c["accent"]
        ab = self.theme_c["accent_bright"]
        mu = self.theme_c["muted"]

        parent = self.current_dir.parent
        if parent != self.current_dir:
            self.entries.append(parent)
            lv.append(ListItem(Label(f"[bold {ab}]..[/]  [{mu}](parent folder)[/]")))

        try:
            subdirs = sorted(
                (p for p in self.current_dir.iterdir() if p.is_dir() and not p.name.startswith(".")),
                key=lambda x: x.name.lower(),
            )
        except Exception:
            subdirs = []

        for d in subdirs[:120]:
            self.entries.append(d)
            lv.append(ListItem(Label(f"[{ac}]/[/] {d.name}")))

        for label, root_p in _quick_roots():
            if root_p.resolve() != self.current_dir:
                self.entries.append(root_p)
                lv.append(ListItem(Label(f"[bold {ab}]@[/] {label} [{mu}]({root_p})[/]")))

    @on(ListView.Selected, "#dir-list")
    def on_dir_picked(self, event: ListView.Selected):
        idx = event.list_view.index
        if idx is not None and 0 <= idx < len(self.entries):
            self._load_dir(self.entries[idx])

    @on(Input.Submitted, "#folder-input")
    def on_path_submitted(self, event: Input.Submitted):
        raw = event.value.strip().strip("\"")
        if not raw:
            return
        p = Path(raw).expanduser()
        if p.exists() and p.is_dir():
            if p.resolve() == self.current_dir:
                self.dismiss(("select", self.current_dir))
            else:
                self._load_dir(p)
                self.query_one("#dir-list", ListView).focus()

    @on(Button.Pressed, "#btn-folder-select")
    def on_btn_select(self):
        self.action_select_current()

    @on(Button.Pressed, "#btn-folder-cancel")
    def on_btn_cancel(self):
        self.action_cancel()

    def action_select_current(self):
        if self._in_input():
            return
        self.dismiss(("select", self.current_dir))

    def action_go_parent(self):
        if self._in_input():
            return
        if self.current_dir.parent != self.current_dir:
            self._load_dir(self.current_dir.parent)

    def action_cancel(self):
        self.dismiss(("cancel", None))

    def action_down(self):
        if not self._in_input():
            self.query_one("#dir-list", ListView).action_cursor_down()

    def action_up(self):
        if not self._in_input():
            self.query_one("#dir-list", ListView).action_cursor_up()


class HelpModal(ModalScreen):
    CSS = """
    HelpModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.82);
    }
    #help-box {
        width: 76;
        max-width: 94%;
        height: auto;
        max-height: 92%;
        background: #000000;
        border: solid #7c3aed;
        border-title-color: #a78bfa;
        padding: 1 2;
    }
    #help-body {
        height: auto;
        color: #d4d4d8;
    }
    #help-hint {
        height: 1;
        margin-top: 1;
        color: #71717a;
    }
    """

    BINDINGS = [
        ("escape", "close", "Close"),
        ("q", "close", "Close"),
        ("question_mark", "close", "Close"),
    ]

    def __init__(self, theme: dict):
        super().__init__()
        self.theme_c = theme

    def _row(self, lk: str, ld: str, rk: str, rd: str) -> str:
        ab = self.theme_c["accent_bright"]
        tx = self.theme_c["text"]
        mu = self.theme_c["muted"]
        return (
            f"  [bold {ab}]{lk:<12}[/] [{tx}]{ld:<18}[/]"
            f"[{mu}]|[/]  "
            f"[bold {ab}]{rk:<12}[/] [{tx}]{rd:<18}[/]"
        )

    def compose(self) -> ComposeResult:
        ac = self.theme_c["accent"]
        ab = self.theme_c["accent_bright"]
        mu = self.theme_c["muted"]
        lines = [
            f"[bold {ac}]PLAYBACK[/]",
            self._row("enter", "play selected", "space", "pause / resume"),
            self._row("up / down", "browse tracks", "pgup / pgdn", "scroll list"),
            self._row("n / p", "next / prev track", "s", "stop playback"),
            self._row("left / right", "seek -/+ 5s", "+ / -", "volume (100% pure)"),
            self._row("z / o", "shuffle / repeat", "g", "pick music folder"),
            "",
            f"[bold {ac}]VISUALS & LYRICS[/]",
            self._row("m", "render mode", "v", "shader mode"),
            self._row("t", "color theme", "e", "eco static (0% CPU)"),
            self._row("[ / ]", "animation speed", "f / b", "expand / sidebar"),
            self._row("y", "toggle lyrics", ", / .", "sync -/+ 0.25s"),
            self._row("u", "retry lyrics", "w", "floating widget"),
            "",
            f"[bold {ac}]LIVE SYNC & SYSTEM[/]",
            self._row("l", "toggle live sync", "tab", "switch media app"),
            self._row("d", "output DAC picker", "/", "fuzzy search"),
            self._row("r", "rescan folder", "q", "quit void-player"),
        ]
        with Vertical(id="help-box"):
            yield Static("\n".join(lines), id="help-body")
            yield Static(
                f"[bold {ab}]esc / ? / q[/] close   [{mu}]tip: press w for the 60fps desktop widget[/]",
                id="help-hint",
            )

    def on_mount(self):
        box = self.query_one("#help-box", Vertical)
        box.border_title = " void-player // keybindings "
        box.styles.border = ("solid", self.theme_c["accent"])
        box.styles.border_title_color = self.theme_c["accent_bright"]

    def action_close(self):
        self.dismiss()


class DeviceModal(ModalScreen):
    CSS = """
    DeviceModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.78);
    }
    #modal-box {
        width: 68;
        max-width: 90%;
        height: 18;
        background: #000000;
        border: solid #7c3aed;
        border-title-color: #a78bfa;
        padding: 1;
    }
    #device-list {
        height: 1fr;
        background: #000000;
        scrollbar-color: #3f3f46;
        scrollbar-background: #000000;
    }
    #modal-hint {
        height: 1;
        color: #71717a;
        padding: 0 1;
    }
    """

    BINDINGS = [
        ("escape", "cancel", "Cancel"),
        ("q", "cancel", "Cancel"),
        ("r", "refresh", "Rescan"),
        ("j", "down", "Down"),
        ("k", "up", "Up"),
    ]

    def __init__(self, devices: list[dict], selected_id: int | None, preferred: str, theme: dict, api_label: str):
        super().__init__()
        self.devices = devices
        self.selected_id = selected_id
        self.preferred = preferred
        self.theme_c = theme
        self.api_label = api_label
        self.options: list[tuple[int | None, str]] = [(None, "")]

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-box"):
            yield ListView(id="device-list")
            ab = self.theme_c["accent_bright"]
            yield Static(
                f"[bold {ab}]enter[/] select & save   [bold {ab}]r[/] rescan USB   [bold {ab}]esc[/] cancel",
                id="modal-hint",
            )

    def on_mount(self):
        box = self.query_one("#modal-box", Vertical)
        box.styles.border = ("solid", self.theme_c["accent"])
        box.styles.border_title_color = self.theme_c["accent_bright"]
        self.populate(self.devices, self.selected_id, self.preferred, scanning=True)
        self.query_one("#device-list", ListView).focus()

    def populate(self, devices: list[dict], selected_id: int | None, preferred: str = "", scanning: bool = False):
        self.devices = devices
        self.selected_id = selected_id
        self.preferred = preferred
        box = self.query_one("#modal-box", Vertical)
        box.border_title = (
            f" output device // scanning {self.api_label}... "
            if scanning
            else f" output device // {self.api_label} ({len(devices)} found) "
        )
        lv = self.query_one("#device-list", ListView)
        lv.clear()
        ac = self.theme_c["accent"]
        ab = self.theme_c["accent_bright"]
        tx = self.theme_c["text"]
        mu = self.theme_c["muted"]

        auto_mark = f"[bold {ab}]*[/]" if self.selected_id is None and not self.preferred else " "
        lv.append(ListItem(Label(f"{auto_mark} [bold {tx}]Auto[/] [{mu}](System Default {self.api_label})[/]")))
        self.options = [(None, "")]
        for dev in self.devices:
            d_id = dev["id"]
            d_name = str(dev.get("name", "Unknown"))
            self.options.append((d_id, d_name))
            m = f"[bold {ab}]*[/]" if self.selected_id == d_id else " "
            khz = round(dev.get("sr", 48000) / 1000, 1)
            tags = ""
            if dev.get("is_default"):
                tags += " [dim](default)[/]"
            if self.preferred and self.preferred.lower() in d_name.lower():
                tags += f" [{ab}](saved)[/]"
            lv.append(ListItem(Label(f"{m} {d_name[:40]} [{ac}]{khz}kHz[/{ac}]{tags}")))

    def action_refresh(self):
        box = self.query_one("#modal-box", Vertical)
        box.border_title = f" output device // rescanning {self.api_label}... "
        self.app.backend.list_devices()

    @on(ListView.Selected)
    def on_selected(self, event: ListView.Selected):
        idx = event.list_view.index
        if idx is not None and 0 <= idx < len(self.options):
            dev_id, dev_name = self.options[idx]
            self.dismiss(("select", dev_id, dev_name))

    def action_cancel(self):
        self.dismiss(("cancel", None, ""))

    def action_down(self):
        self.query_one("#device-list", ListView).action_cursor_down()

    def action_up(self):
        self.query_one("#device-list", ListView).action_cursor_up()


class VoidPlayerApp(App):
    AUTO_FOCUS = "#track-list"
    TITLE = "void-player"

    CSS = """
    Screen {
        background: #000000;
        color: #d4d4d8;
    }
    #workspace {
        height: 1fr;
        background: #000000;
    }
    #sidebar {
        width: 26%;
        min-width: 28;
        max-width: 40;
        height: 100%;
        background: #000000;
    }
    #search-box {
        display: none;
        height: 3;
        background: #09090b;
        color: #ede9fe;
        border: solid #7c3aed;
        padding: 0 1;
    }
    #track-list {
        height: 1fr;
        background: #000000;
        border: solid #27272a;
        border-title-color: #a78bfa;
        border-title-align: left;
        scrollbar-color: #3f3f46;
        scrollbar-background: #000000;
    }
    #track-list:focus {
        border: solid #7c3aed;
    }
    ListView > ListItem {
        background: #000000;
        color: #a1a1aa;
        padding: 0 1;
    }
    ListView > ListItem.--highlight {
        background: #18181b;
        color: #fafafa;
        text-style: bold;
    }
    #controls {
        height: 1;
        background: #09090b;
    }
    #controls Button {
        width: 1fr;
        min-width: 3;
        height: 1;
        border: none;
        padding: 0;
        background: #09090b;
        color: #a1a1aa;
    }
    #controls Button:hover {
        background: #18181b;
        color: #fafafa;
    }
    #deck {
        height: 9;
        background: #000000;
        border: solid #27272a;
        border-title-color: #71717a;
        border-title-align: left;
        padding: 0 1;
        color: #a1a1aa;
    }
    #stage {
        width: 1fr;
        height: 100%;
        background: #000000;
    }
    #art-pane {
        width: 100%;
        height: 1fr;
        background: #000000;
        border: solid #2e1f47;
        border-title-color: #a78bfa;
        border-title-align: left;
    }
    #art-pane.fullscreen {
        border: solid #2e1f47;
        padding: 0;
    }
    #lyrics-bar {
        height: 5;
        background: #000000;
        border: solid #27272a;
        border-title-color: #a78bfa;
        border-title-align: left;
        padding: 0 2;
        content-align: center middle;
        text-align: center;
    }
    #mini-hud {
        display: none;
        height: 1;
        background: #09090b;
        color: #d4d4d8;
        padding: 0 1;
    }
    #status-bar {
        height: 1;
        background: #09090b;
        color: #71717a;
        padding: 0 1;
    }
    """

    BINDINGS = [
        ("space", "toggle_pause", "Pause"),
        ("l", "toggle_live", "Live"),
        Binding("tab", "cycle_live_source", "Source", priority=True),
        ("w", "open_widget", "Widget"),
        ("y", "toggle_lyrics", "Lyrics"),
        ("u", "retry_lyrics", "Retry"),
        ("comma", "lyric_earlier", "Sync-"),
        ("full_stop", "lyric_later", "Sync+"),
        ("g", "open_folder", "Folder"),
        ("e", "toggle_eco", "Eco"),
        ("m", "cycle_render", "Render"),
        ("v", "cycle_shader", "Shader"),
        ("t", "cycle_theme", "Theme"),
        ("d", "open_devices", "DAC"),
        ("z", "toggle_shuffle", "Shuffle"),
        ("o", "cycle_repeat", "Repeat"),
        ("plus", "vol_up", "Vol+"),
        ("equals_sign", "vol_up", "Vol+"),
        ("minus", "vol_down", "Vol-"),
        ("question_mark", "open_help", "Help"),
        ("slash", "open_search", "Search"),
        ("escape", "close_search", "Clear"),
        ("left", "seek_back", "Back"),
        ("right", "seek_fwd", "Fwd"),
        ("up", "cursor_up", "Up"),
        ("down", "cursor_down", "Down"),
        ("pageup", "page_up", "PageUp"),
        ("pagedown", "page_down", "PageDown"),
        ("f", "toggle_fullscreen", "Expand"),
        ("b", "toggle_sidebar", "Sidebar"),
        ("]", "speed_up", "Faster"),
        ("[", "speed_down", "Slower"),
        ("n", "next_track", "Next"),
        ("p", "prev_track", "Prev"),
        ("j", "cursor_down", "Down"),
        ("k", "cursor_up", "Up"),
        ("s", "stop_track", "Stop"),
        ("r", "rescan", "Rescan"),
        ("q", "quit", "Quit"),
    ]

    def __init__(self, music_dir: Path | None = None, start_live: bool | None = None):
        super().__init__()
        self.cfg = load_config()
        if music_dir is not None:
            self.music_dir = music_dir.expanduser()
        else:
            self.music_dir = resolve_music_dir(str(self.cfg.get("music_dir", "")))
        self.start_live = start_live if start_live is not None else bool(self.cfg.get("start_live", False))
        self.preferred_dac: str = str(self.cfg.get("preferred_dac", ""))
        self.theme_name: str = str(self.cfg.get("theme", "void"))
        if self.theme_name not in THEME_ORDER:
            self.theme_name = "void"
        self.theme_c: dict = resolve_theme(self.theme_name, None)

        self.volume: int = int(max(0, min(100, self.cfg.get("volume", 100))))
        self.shuffle: bool = bool(self.cfg.get("shuffle", False))
        self.repeat_mode: str = str(self.cfg.get("repeat", "all"))
        if self.repeat_mode not in REPEAT_MODES:
            self.repeat_mode = "all"
        self.show_lyrics: bool = bool(self.cfg.get("show_lyrics", True))

        self.tracks: list[Track] = []
        self.filtered_indices: list[int] = []
        self._play_history: list[int] = []
        self.current_idx: int = -1
        self.current_track: Track | None = None
        self.playback_state: str = "idle"
        self.playback_error: str = ""
        self.output_mode: str = "WASAPI"
        self.audio_devices: list[dict] = []
        self.selected_device_id: int | None = None
        self.audio_bass: float = 0.0
        self.audio_mid: float = 0.0
        self.audio_treble: float = 0.0
        self.track_pos: float = 0.0
        self.track_dur: float = 0.0
        self._pos_sync_ts: float = 0.0
        self.live_mode: bool = False
        self.live_title: str = ""
        self.live_artist: str = ""
        self.live_album: str = ""
        self.live_source: str = "Media"
        self.live_sessions: int = 0
        self.live_state: str = "idle"
        self.live_error: str = ""
        self.notice_text: str = ""
        self._notice_until: float = 0.0
        self.is_fullscreen: bool = False
        self.sidebar_visible: bool = True
        self._deck_dirty: bool = True
        self._last_sig: tuple = ()
        self._frame_start: float = 0.0
        self._frame_scheduled: bool = False

        self.lyrics_data: LyricsData | None = None
        self.lyrics_status: str = "idle"
        self._lyrics_req_id: int = 0
        self._last_lyric_sig: tuple = ()
        self._last_lyric_key: tuple = ()
        self._last_lyric_args: tuple = ("", "", "", 0.0, None)
        self._lyric_auto_retried: bool = False
        self.lyric_offset: float = 0.0
        self._fps: float = 0.0
        self._fps_frames: int = 0
        self._fps_ts: float = time.monotonic()

        self.visualizer = AsciiAnimator()
        self.visualizer.set_render_mode(str(self.cfg.get("render_mode", "halfblock")))
        self.visualizer.set_mode(str(self.cfg.get("shader", "cover")))
        self.visualizer.eco_mode = bool(self.cfg.get("eco_mode", False))
        self.visualizer.speed = float(self.cfg.get("speed", 1.25))
        self._ui_tid = threading.get_ident()
        self.lyrics_mgr = LyricsManager(self._on_lyrics_ready_bg)
        self.backend = create_backend(self._handle_bridge_event, preferred_dac=self.preferred_dac)

    def compose(self) -> ComposeResult:
        with Horizontal(id="workspace"):
            with Vertical(id="sidebar"):
                yield Input(placeholder="/ filter tracks...", id="search-box", disabled=True)
                yield ListView(id="track-list")
                with Horizontal(id="controls"):
                    yield MiniBtn("«", id="btn-prev")
                    yield MiniBtn("▸", id="btn-play")
                    yield MiniBtn("»", id="btn-next")
                    yield MiniBtn("−", id="btn-vdown")
                    yield MiniBtn("+", id="btn-vup")
                    yield MiniBtn("dir", id="btn-dir")
                yield Static("", id="deck")
            with Vertical(id="stage"):
                yield AsciiCanvas(self.visualizer, id="art-pane")
                yield Static("", id="lyrics-bar")
        yield Static("", id="mini-hud")
        yield Static("", id="status-bar")

    def on_mount(self):
        self._update_track_border()
        deck = self.query_one("#deck", Static)
        deck.border_title = " deck "
        lbar = self.query_one("#lyrics-bar", Static)
        lbar.border_title = " lyrics "
        lbar.display = self.show_lyrics
        self.backend.set_volume(self.volume / 100.0)
        self._apply_theme()
        self._rescan_library()
        self._render_lyrics(force=True)
        self.query_one("#track-list", ListView).focus()
        if self.start_live:
            self._set_live_mode(True)
        self.set_interval(0.05, self._tick_lyrics)
        self.set_timer(0.02, self._tick_animation)

    def _set_notice(self, msg: str, duration: float = 3.5):
        self.notice_text = msg
        self._notice_until = time.monotonic() + duration
        self._render_status_bar()

    def _update_track_border(self):
        tl = self.query_one("#track-list", ListView)
        folder_label = self.music_dir.name or str(self.music_dir)
        tl.border_title = f" {folder_label[:18]} ({len(self.tracks)}) "

    def _save_state(self):
        self.cfg["music_dir"] = str(self.music_dir)
        self.cfg["theme"] = self.theme_name
        self.cfg["render_mode"] = self.visualizer.active_render_mode
        self.cfg["shader"] = self.visualizer.modes[self.visualizer.mode_idx]
        self.cfg["speed"] = self.visualizer.speed
        self.cfg["preferred_dac"] = self.preferred_dac
        self.cfg["volume"] = self.volume
        self.cfg["shuffle"] = self.shuffle
        self.cfg["repeat"] = self.repeat_mode
        self.cfg["eco_mode"] = self.visualizer.eco_mode
        self.cfg["show_lyrics"] = self.show_lyrics
        save_config(self.cfg)

    def _apply_theme(self):
        self.theme_c = resolve_theme(self.theme_name, self.visualizer.cover_arr)
        ac = self.theme_c["accent"]
        ab = self.theme_c["accent_bright"]
        bd = self.theme_c["border"]
        dm = self.theme_c["border_dim"]
        mu = self.theme_c["muted"]

        art = self.query_one("#art-pane", AsciiCanvas)
        art.styles.border = ("solid", bd)
        art.styles.border_title_color = ab

        lbar = self.query_one("#lyrics-bar", Static)
        lbar.styles.border = ("solid", bd)
        lbar.styles.border_title_color = ab

        tl = self.query_one("#track-list", ListView)
        tl.styles.border = ("solid", ac if tl.has_focus else dm)
        tl.styles.border_title_color = ab

        deck = self.query_one("#deck", Static)
        deck.styles.border = ("solid", dm)
        deck.styles.border_title_color = mu

        sb = self.query_one("#search-box", Input)
        sb.styles.border = ("solid", ac)

        self._update_canvas_title()
        self._render_status_bar()
        self._refresh_track_list(sb.value)
        self._render_lyrics(force=True)
        self._deck_dirty = True

    def _in_search(self) -> bool:
        return isinstance(self.focused, Input) and self.focused.display and not self.focused.disabled

    def _update_canvas_title(self):
        pane = self.query_one("#art-pane", AsciiCanvas)
        prefix = f"live:{self.live_source.lower()}" if self.live_mode else "canvas"
        if self.visualizer.eco_mode and self.visualizer.active_mode == "cover":
            rate_str = "eco"
        elif self._is_paused():
            rate_str = "idle"
        else:
            rate_str = f"{self._fps:.0f}fps"
        pane.border_title = (
            f" {prefix} // {self.visualizer.active_mode} "
            f"| {self.visualizer.active_render_mode} | {self.theme_name} ({rate_str}) "
        )

    def _render_status_bar(self):
        bar = self.query_one("#status-bar", Static)
        ac = self.theme_c["accent"]
        ab = self.theme_c["accent_bright"]
        badge = f"[bold #000000 on {ab}] LIVE [/]" if self.live_mode else f"[bold #000000 on {ac}] VOID [/]"
        if self.notice_text and time.monotonic() < self._notice_until:
            bar.update(f"{badge}  [{ab}]{self.notice_text}[/{ab}]")
            return
        self.notice_text = ""
        live_hint = f"[bold {ab}]tab[/] app  " if self.live_mode else f"[bold {ab}]g[/] dir  "
        bar.update(
            f"{badge}  "
            f"[bold {ab}]l[/] live  "
            f"{live_hint}"
            f"[bold {ab}]w[/] widget  "
            f"[bold {ab}]y[/] lyrics  "
            f"[bold {ab}]m[/] mode  "
            f"[bold {ab}]e[/] eco  "
            f"[bold {ab}]t[/] theme  "
            f"[bold {ab}]d[/] dac  "
            f"[bold {ab}]?[/] help  "
            f"[bold {ab}]q[/] quit"
        )

    def _eq_str(self) -> str:
        ac = self.theme_c["accent"]
        ab = self.theme_c["accent_bright"]
        sf = self.theme_c["accent_soft"]
        tx = self.theme_c["text"]
        b = int(min(self.audio_bass * 8, 6))
        m = int(min(self.audio_mid * 8, 6))
        t = int(min(self.audio_treble * 8, 6))
        return (
            f"[{ac}]B[/{ac}][{ab}]" + ("|" * b) + f"[/{ab}][#27272a]" + ("." * (6 - b)) + "[/#27272a] "
            f"[{ac}]M[/{ac}][{sf}]" + ("|" * m) + f"[/{sf}][#27272a]" + ("." * (6 - m)) + "[/#27272a] "
            f"[{ac}]T[/{ac}][{tx}]" + ("|" * t) + f"[/{tx}][#27272a]" + ("." * (6 - t)) + "[/#27272a]"
        )

    def _flags_str(self) -> str:
        ab = self.theme_c["accent_bright"]
        shf = f"[{ab}]SHF[/{ab}]" if self.shuffle else "[#52525b]shf[/]"
        if self.repeat_mode == "one":
            rpt = f"[{ab}]RPT:1[/{ab}]"
        elif self.repeat_mode == "all":
            rpt = f"[{ab}]RPT[/{ab}]"
        else:
            rpt = "[#52525b]rpt[/]"
        vol_col = ab if self.volume == 100 else "#a1a1aa"
        return f"[{vol_col}]VOL {self.volume}%[/{vol_col}]  {shf}  {rpt}"

    def _current_pos(self) -> float:
        pos = self.track_pos
        if not self._is_paused() and self._pos_sync_ts > 0.0:
            pos += max(0.0, time.monotonic() - self._pos_sync_ts)
            if self.track_dur > 0.0:
                pos = min(self.track_dur, pos)
        return max(0.0, pos)

    def _progress_str(self, width: int = 10) -> str:
        ac = self.theme_c["accent"]
        pos = self._current_pos()
        ratio = min(1.0, max(0.0, pos / self.track_dur)) if self.track_dur > 0 else 0.0
        filled = int(ratio * width)
        bar = f"[{ac}]" + ("=" * filled) + f"[/{ac}][#27272a]" + ("-" * (width - filled)) + "[/#27272a]"
        return f"[#a1a1aa]{_fmt_time(pos)}[/] {bar} [#71717a]{_fmt_time(self.track_dur)}[/]"

    def _trigger_lyrics_fetch(
        self,
        title: str,
        artist: str,
        album: str = "",
        dur: float = 0.0,
        track_path: Path | None = None,
        force: bool = False,
    ):
        key = (title.strip(), artist.strip(), str(track_path or ""))
        if not force and key == self._last_lyric_key and self.lyrics_status != "none":
            return
        self._last_lyric_key = key
        self._last_lyric_args = (title, artist, album, dur, track_path)
        if not force:
            self._lyric_auto_retried = False
        if not title.strip():
            self.lyrics_data = None
            self.lyrics_status = "idle"
            self._render_lyrics(force=True)
            return
        self.lyrics_data = None
        self.lyrics_status = "loading"
        self._lyrics_req_id = self.lyrics_mgr.fetch(title, artist, album, dur, track_path, force=force)
        self._render_lyrics(force=True)

    def _on_lyrics_ready_bg(self, req_id: int, data: LyricsData | None):
        if not self.is_running:
            return
        if threading.get_ident() == self._ui_tid:
            self._apply_lyrics_result(req_id, data)
        else:
            try:
                self.call_from_thread(self._apply_lyrics_result, req_id, data)
            except Exception:
                pass

    def _apply_lyrics_result(self, req_id: int, data: LyricsData | None):
        if req_id != self._lyrics_req_id:
            return
        self.lyrics_data = data
        if data and data.has_any:
            self.lyrics_status = "ready"
            self._lyric_auto_retried = True
        else:
            self.lyrics_status = "none"
            if not self._lyric_auto_retried and self._last_lyric_args[0].strip():
                self._lyric_auto_retried = True
                snap_key = self._last_lyric_key
                self.set_timer(2.5, lambda: self._auto_retry_lyrics(snap_key))
        self._render_lyrics(force=True)

    def _auto_retry_lyrics(self, snap_key: tuple):
        if snap_key != self._last_lyric_key or self.lyrics_status == "ready":
            return
        title, artist, album, dur, tpath = self._last_lyric_args
        if title.strip():
            self._trigger_lyrics_fetch(title, artist, album, dur or self.track_dur, tpath, force=True)

    def _render_lyrics(self, force: bool = False):
        if not self.show_lyrics:
            return
        lbar = self.query_one("#lyrics-bar", Static)
        ab = self.theme_c["accent_bright"]
        tx = self.theme_c["text"]
        mu = self.theme_c["muted"]

        if self.lyrics_status == "idle":
            sig = ("idle",)
            if not force and sig == self._last_lyric_sig:
                return
            self._last_lyric_sig = sig
            lbar.border_title = " lyrics // y to hide "
            lbar.update(f"[{mu}]play a song to stream synced lyrics[/]")
            return

        if self.lyrics_status == "loading":
            sig = ("loading",)
            if not force and sig == self._last_lyric_sig:
                return
            self._last_lyric_sig = sig
            lbar.border_title = " lyrics // fetching... "
            lbar.update(f"[{mu}]searching synced lyrics...[/]")
            return

        if self.lyrics_data is None or not self.lyrics_data.has_any:
            sig = ("none",)
            if not force and sig == self._last_lyric_sig:
                return
            self._last_lyric_sig = sig
            lbar.border_title = " lyrics // u to retry "
            lbar.update("[#52525b]no synced lyrics found (press u to retry)[/]")
            return

        pos = self._current_pos()
        prev_l, cur_l, next_l, idx = self.lyrics_data.get_window(pos, self.lyric_offset)
        sig = ("line", idx, self.lyrics_data.source, round(self.lyric_offset, 2))
        if not force and sig == self._last_lyric_sig:
            return
        self._last_lyric_sig = sig

        mode_tag = "synced" if self.lyrics_data.has_synced else "plain"
        off_s = f" {self.lyric_offset:+.2f}s" if abs(self.lyric_offset) > 0.01 else ""
        lbar.border_title = f" lyrics // {mode_tag} ({self.lyrics_data.source}){off_s} "
        max_w = max(24, (lbar.content_size.width or 60) - 4)
        p_txt = prev_l[:max_w]
        c_txt = cur_l[:max_w]
        n_txt = next_l[:max_w]
        lbar.update(
            f"[#52525b]{p_txt}[/]\n"
            f"[bold {ab}]>[/] [bold {tx}]{c_txt}[/]\n"
            f"[{mu}]{n_txt}[/]"
        )

    def _render_deck(self):
        deck = self.query_one("#deck", Static)
        hud = self.query_one("#mini-hud", Static)
        ab = self.theme_c["accent_bright"]
        tx = self.theme_c["text"]
        eq = self._eq_str()
        flags = self._flags_str()

        if self.live_mode:
            if self.live_error:
                deck.update(f"[#f87171]{self.live_error[:28]}[/]\n\n{eq}")
                hud.update(f"[#f87171]{self.live_error}[/]  {eq}")
                return
            if not self.live_title:
                deck.update(
                    f"[bold {ab}]LIVE SYNC[/]\n"
                    "[#71717a]waiting for media...[/]\n"
                    "[#52525b]Spotify, Feishin, browser[/]\n"
                    "[#52525b]tab: switch active app[/]\n"
                    f"{eq}"
                )
                hud.update(f"[bold {ab}]LIVE[/]  [#71717a]waiting for media (tab: switch app)[/]  {eq}")
                return
            state_icon = "▸" if self.live_state == "playing" else "||" if self.live_state == "paused" else "▪"
            src_extra = f" [tab:{self.live_sessions}]" if self.live_sessions > 1 else ""
            prog_line = self._progress_str(9) if self.track_dur > 0 else "[#52525b]tab: switch media app[/]"
            deck.update(
                f"[bold {tx}]{state_icon} {self.live_title[:28]}[/]\n"
                f"[#a1a1aa]{self.live_artist[:28]}[/]\n"
                f"[{ab}]{self.live_source}[/{ab}][#52525b]{src_extra} LIVE[/]\n"
                f"{prog_line}\n"
                f"{eq}"
            )
            hud_prog = f"  {self._progress_str(10)}" if self.track_dur > 0 else ""
            hud.update(
                f"[bold {tx}]{state_icon} {self.live_title}[/] "
                f"[#71717a]- {self.live_artist}[/]  "
                f"[{ab}]({self.live_source} | LIVE)[/{ab}]{hud_prog}  "
                f"{eq}"
            )
            return

        if self.playback_error:
            deck.update(
                f"[#f87171]audio error:[/]\n"
                f"[#fca5a5]{self.playback_error[:28]}[/]\n"
                "[#52525b]d: pick DAC | ?: help[/]\n"
                f"{flags}\n"
                f"{eq}"
            )
            hud.update(f"[#f87171]{self.playback_error}[/]  {flags}")
            return

        if not self.current_track:
            dac_hint = f"dac: {self.preferred_dac[:20]}" if self.preferred_dac else "d: pick DAC | w: widget"
            deck.update(
                "[#71717a]no track loaded[/]\n"
                "[#52525b]g: folder | l: live sync[/]\n"
                f"[#52525b]{dac_hint}[/]\n"
                f"{flags}\n"
                f"{eq}"
            )
            hud.update(f"[#71717a]idle[/]  {flags}  {eq}")
            return

        title = self.current_track.title[:28]
        artist = self.current_track.artist[:28]
        state_icon = "▸" if self.playback_state == "playing" else "||" if self.playback_state == "paused" else "▪"
        prog = self._progress_str(9)
        deck.update(
            f"[bold {tx}]{state_icon} {title}[/]\n"
            f"[#a1a1aa]{artist}[/]\n"
            f"[{ab}]{self.current_track.quality_badge}[/{ab}] [#52525b]{self.output_mode}[/]\n"
            f"{prog}\n"
            f"{flags}\n"
            f"{eq}"
        )
        hud.update(
            f"[bold {tx}]{state_icon} {self.current_track.title}[/] "
            f"[#71717a]- {self.current_track.artist}[/]  "
            f"[{ab}]({self.current_track.quality_badge} | {self.output_mode})[/{ab}]  "
            f"{self._progress_str(10)}  {flags}  {eq}"
        )

    def _is_paused(self) -> bool:
        if self.live_mode:
            return self.live_state != "playing"
        return self.playback_state != "playing"

    def _tick_lyrics(self):
        if self.notice_text and time.monotonic() >= self._notice_until:
            self._render_status_bar()
        if isinstance(self.screen, (DeviceModal, HelpModal, FolderModal)):
            return
        if self._is_paused():
            return
        if self.show_lyrics and self.lyrics_data and self.lyrics_data.has_synced:
            self._render_lyrics(force=False)
        cur_sec = int(self._current_pos())
        if self._last_sig and cur_sec != self._last_sig[3]:
            self._deck_dirty = True

    def _tick_animation(self):
        self._frame_scheduled = False
        if isinstance(self.screen, (DeviceModal, HelpModal, FolderModal)):
            self.set_timer(0.25, self._tick_animation)
            return

        self._frame_start = time.monotonic()
        paused = self._is_paused()
        pane = self.query_one("#art-pane", AsciiCanvas)
        did_refresh = pane.render_frame(self.audio_bass, self.audio_mid, self.audio_treble, paused=paused)

        cur_sec = int(self._current_pos())
        sig = (
            int(self.audio_bass * 8),
            int(self.audio_mid * 8),
            int(self.audio_treble * 8),
            cur_sec,
            self.playback_state,
            self.live_state,
        )
        if self._deck_dirty or sig != self._last_sig:
            self._deck_dirty = False
            self._last_sig = sig
            self._render_deck()

        if did_refresh:
            self._frame_scheduled = True
            self.call_after_refresh(self._schedule_next_frame)
        else:
            self.set_timer(0.25 if paused else 0.12, self._tick_animation)

    def _schedule_next_frame(self):
        if not self._frame_scheduled:
            return
        self._frame_scheduled = False
        now = time.monotonic()
        elapsed = now - self._frame_start
        self._fps_frames += 1
        if now - self._fps_ts >= 1.0:
            self._fps = self._fps_frames / (now - self._fps_ts)
            self._fps_frames = 0
            self._fps_ts = now
            self._update_canvas_title()
        if self._is_paused() or (self.visualizer.eco_mode and self.visualizer.active_mode == "cover"):
            self.set_timer(0.25, self._tick_animation)
            return
        delay = max(0.002, (1.0 / 60.0) - elapsed)
        self.set_timer(delay, self._tick_animation)

    def _refresh_track_list(self, query: str = ""):
        track_list = self.query_one("#track-list", ListView)
        track_list.clear()
        self.filtered_indices = []
        self._update_track_border()
        if not self.tracks:
            track_list.append(ListItem(Label("[#52525b]empty - press g for folder[/]")))
            return
        ac = self.theme_c["accent"]
        for idx, track in enumerate(self.tracks):
            haystack = f"{track.title} {track.artist} {track.album} {track.codec}"
            if _fuzzy_match(query, haystack):
                self.filtered_indices.append(idx)
                label = f"[{ac}]{idx + 1:02d}[/{ac}] {track.title[:26]}"
                track_list.append(ListItem(Label(label)))
        if not self.filtered_indices:
            track_list.append(ListItem(Label("[#52525b]no matches[/]")))

    def _rescan_library(self):
        self.tracks = scan_library(self.music_dir)
        q = self.query_one("#search-box", Input).value
        self._refresh_track_list(q)

    def action_rescan(self):
        if self._in_search():
            return
        self._rescan_library()

    def _on_cover_updated(self):
        if self.theme_name == "adaptive":
            self._apply_theme()
        else:
            self._update_canvas_title()

    def _pick_next_index(self, auto: bool = False) -> int | None:
        if not self.tracks:
            return None
        if auto and self.repeat_mode == "one" and self.current_idx >= 0:
            return self.current_idx
        if self.shuffle:
            if len(self.tracks) == 1:
                return 0 if (not auto or self.repeat_mode != "off") else None
            pool = [i for i in range(len(self.tracks)) if i != self.current_idx]
            return random.choice(pool)
        nxt = self.current_idx + 1
        if nxt >= len(self.tracks):
            if auto and self.repeat_mode == "off":
                return None
            return 0
        return nxt

    def _play_index(self, idx: int, push_history: bool = True):
        if not self.tracks:
            return
        if self.live_mode:
            self.live_mode = False
            self.backend.set_live(False)
            self._render_status_bar()
        idx = idx % len(self.tracks)
        if push_history and self.current_idx >= 0 and self.current_idx != idx:
            self._play_history.append(self.current_idx)
            if len(self._play_history) > 64:
                self._play_history.pop(0)
        self.playback_error = ""
        self.current_idx = idx
        self.current_track = self.tracks[idx]
        self.track_pos = 0.0
        self.track_dur = self.current_track.duration
        self._pos_sync_ts = time.monotonic()
        self.visualizer.load_cover(extract_cover_bytes(self.current_track.path))
        self._on_cover_updated()
        self._trigger_lyrics_fetch(
            self.current_track.title,
            self.current_track.artist,
            self.current_track.album,
            self.current_track.duration,
            self.current_track.path,
        )
        self.backend.play(self.current_track.path)
        self._deck_dirty = True

    @on(Button.Pressed, "#btn-prev")
    def on_btn_prev(self):
        self.action_prev_track()

    @on(Button.Pressed, "#btn-play")
    def on_btn_play(self):
        if not self.live_mode and self.current_track is None and self.filtered_indices:
            tl = self.query_one("#track-list", ListView)
            idx = tl.index if tl.index is not None and tl.index < len(self.filtered_indices) else 0
            self._play_index(self.filtered_indices[idx])
            return
        self.action_toggle_pause()

    @on(Button.Pressed, "#btn-next")
    def on_btn_next(self):
        self.action_next_track()

    @on(Button.Pressed, "#btn-vdown")
    def on_btn_vdown(self):
        self.action_vol_down()

    @on(Button.Pressed, "#btn-vup")
    def on_btn_vup(self):
        self.action_vol_up()

    @on(Button.Pressed, "#btn-dir")
    def on_btn_dir(self):
        self.action_open_folder()

    @on(ListView.Selected, "#track-list")
    def on_track_selected(self, event: ListView.Selected):
        idx = event.list_view.index
        if idx is None or idx >= len(self.filtered_indices):
            return
        self._play_index(self.filtered_indices[idx])

    @on(Input.Changed, "#search-box")
    def on_search_changed(self, event: Input.Changed):
        self._refresh_track_list(event.value)

    @on(Input.Submitted, "#search-box")
    def on_search_submitted(self, event: Input.Submitted):
        if len(self.filtered_indices) == 1:
            self._play_index(self.filtered_indices[0])
            self.action_close_search()
            return
        self.query_one("#track-list", ListView).focus()

    def _handle_bridge_event(self, event: dict):
        if not self.is_running:
            return
        if threading.get_ident() == self._ui_tid:
            self._update_status(event)
        else:
            try:
                self.call_from_thread(self._update_status, event)
            except Exception:
                pass

    def _update_status(self, event: dict):
        kind = event.get("event")
        if kind == "level":
            self.audio_bass = float(event.get("bass", 0.0))
            self.audio_mid = float(event.get("mid", 0.0))
            self.audio_treble = float(event.get("treble", 0.0))
            pos = float(event.get("pos", self.track_pos))
            dur = float(event.get("dur", 0.0))
            if not self.live_mode or dur > 0:
                self.track_pos = pos
                self._pos_sync_ts = time.monotonic()
                if dur > 0:
                    self.track_dur = dur
            return
        if kind == "devices":
            self.audio_devices = event.get("devices", [])
            self.selected_device_id = event.get("selected")
            if isinstance(self.screen, DeviceModal):
                self.screen.populate(self.audio_devices, self.selected_device_id, self.preferred_dac, scanning=False)
            return
        if kind == "live_track":
            self.live_error = ""
            self.live_title = event.get("title", "")
            self.live_artist = event.get("artist", "")
            self.live_album = event.get("album", "")
            self.live_source = event.get("source", "Media")
            self.live_sessions = int(event.get("sessions", self.live_sessions or 1))
            self.live_state = event.get("state", "playing")
            self.track_pos = float(event.get("pos", 0.0))
            self.track_dur = float(event.get("dur", 0.0))
            self._pos_sync_ts = time.monotonic()
            if self.live_state != "playing":
                self.audio_bass = self.audio_mid = self.audio_treble = 0.0
            cover_b64 = event.get("cover_b64")
            if cover_b64:
                try:
                    self.visualizer.load_cover(base64.b64decode(cover_b64))
                    self._on_cover_updated()
                except Exception:
                    pass
            else:
                self._update_canvas_title()
            self._trigger_lyrics_fetch(
                self.live_title,
                self.live_artist,
                self.live_album,
                self.track_dur,
                None,
            )
            self._deck_dirty = True
            return
        if kind == "live_empty":
            self.live_title = ""
            self.live_artist = ""
            self.live_album = ""
            self.live_state = "idle"
            self.track_pos = 0.0
            self.track_dur = 0.0
            self.audio_bass = self.audio_mid = self.audio_treble = 0.0
            self._trigger_lyrics_fetch("", "")
            self._update_canvas_title()
            self._deck_dirty = True
            return
        if kind == "live_error":
            self.live_error = event.get("message", "Live sync error")
            self._deck_dirty = True
            return
        if kind == "error":
            self.playback_error = event.get("message", "Audio playback error")
            self.playback_state = "stopped"
            self.audio_bass = self.audio_mid = self.audio_treble = 0.0
            self._deck_dirty = True
            return
        if kind == "playing":
            self.playback_error = ""
            self.playback_state = "playing"
            self.output_mode = event.get("mode", self.backend.platform_label)
            self._pos_sync_ts = time.monotonic()
            self._update_canvas_title()
        elif kind == "paused":
            self.track_pos = self._current_pos()
            self.playback_state = "paused"
            self.audio_bass = self.audio_mid = self.audio_treble = 0.0
            self._update_canvas_title()
        elif kind == "resumed":
            self.playback_state = "playing"
            self._pos_sync_ts = time.monotonic()
            self._update_canvas_title()
        elif kind == "stopped":
            self.playback_state = "stopped"
            self.audio_bass = self.audio_mid = self.audio_treble = 0.0
            self.track_pos = 0.0
            self._update_canvas_title()
        elif kind == "finished":
            self.audio_bass = self.audio_mid = self.audio_treble = 0.0
            nxt = self._pick_next_index(auto=True)
            if nxt is not None:
                self._play_index(nxt, push_history=(nxt != self.current_idx))
                return
            self.playback_state = "stopped"
            self._update_canvas_title()
        self._deck_dirty = True

    def _set_live_mode(self, enabled: bool):
        self.live_mode = enabled
        self.audio_bass = self.audio_mid = self.audio_treble = 0.0
        self.track_pos = 0.0
        self.track_dur = 0.0
        self._pos_sync_ts = 0.0
        self.live_error = ""
        self.playback_error = ""
        if self.live_mode:
            self.live_title = ""
            self.live_artist = ""
            self._trigger_lyrics_fetch("", "")
            self.backend.set_live(True)
        else:
            self.backend.set_live(False)
            if self.current_track:
                self.track_dur = self.current_track.duration
                self.visualizer.load_cover(extract_cover_bytes(self.current_track.path))
                self._trigger_lyrics_fetch(
                    self.current_track.title,
                    self.current_track.artist,
                    self.current_track.album,
                    self.current_track.duration,
                    self.current_track.path,
                )
            else:
                self.visualizer.load_cover(None)
                self._trigger_lyrics_fetch("", "")
            self._on_cover_updated()
        self._render_status_bar()
        self._update_canvas_title()
        self._deck_dirty = True

    def action_retry_lyrics(self):
        if self._in_search():
            return
        if self.live_mode and self.live_title:
            self._set_notice("retrying lyrics...")
            self._trigger_lyrics_fetch(self.live_title, self.live_artist, self.live_album, self.track_dur, None, force=True)
        elif not self.live_mode and self.current_track:
            self._set_notice("retrying lyrics...")
            self._trigger_lyrics_fetch(
                self.current_track.title,
                self.current_track.artist,
                self.current_track.album,
                self.current_track.duration,
                self.current_track.path,
                force=True,
            )

    def action_lyric_earlier(self):
        if self._in_search():
            return
        self.lyric_offset = round(max(-5.0, self.lyric_offset - 0.25), 2)
        self._render_lyrics(force=True)

    def action_lyric_later(self):
        if self._in_search():
            return
        self.lyric_offset = round(min(5.0, self.lyric_offset + 0.25), 2)
        self._render_lyrics(force=True)

    def action_toggle_lyrics(self):
        if self._in_search():
            return
        self.show_lyrics = not self.show_lyrics
        lbar = self.query_one("#lyrics-bar", Static)
        lbar.display = self.show_lyrics
        if self.show_lyrics:
            self._render_lyrics(force=True)
        self._save_state()

    def action_open_widget(self):
        if self._in_search():
            return
        plat = detect_platform()
        widget_py = Path(__file__).resolve().parent / "widget.py"
        try:
            if plat == "wsl":
                py_exe = shutil.which("pythonw.exe") or shutil.which("python.exe")
                if not py_exe:
                    self._set_notice("python.exe missing - run void-player --setup-wsl")
                    return
                subprocess.Popen(
                    [py_exe, to_windows_path(widget_py)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            elif plat == "windows":
                pyw = shutil.which("pythonw") or sys.executable
                subprocess.Popen([pyw, str(widget_py)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                try:
                    import tkinter  # noqa: F401
                except Exception:
                    self._set_notice("widget needs python3-tk (sudo apt install python3-tk)")
                    return
                subprocess.Popen(
                    [sys.executable, str(widget_py)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            self._set_notice("launched void-widget")
        except Exception as exc:
            self._set_notice(f"widget failed: {str(exc)[:36]}")

    def action_open_folder(self):
        if self._in_search():
            return
        self.push_screen(FolderModal(self.music_dir, self.theme_c), self._on_folder_picked)

    def _on_folder_picked(self, result):
        if not result:
            return
        action, picked = result
        if action == "select" and picked is not None:
            self.music_dir = Path(picked)
            self.current_idx = -1
            self._play_history.clear()
            self._rescan_library()
            self._save_state()
            self._deck_dirty = True
            self.query_one("#track-list", ListView).focus()

    def action_toggle_eco(self):
        if self._in_search():
            return
        self.visualizer.toggle_eco()
        self._update_canvas_title()
        self._save_state()

    def action_cycle_live_source(self):
        if self._in_search() or not self.live_mode:
            return
        self.backend.media_cycle_session()

    def action_open_help(self):
        if self._in_search():
            return
        self.push_screen(HelpModal(self.theme_c))

    def action_toggle_shuffle(self):
        if self._in_search():
            return
        self.shuffle = not self.shuffle
        self._save_state()
        self._deck_dirty = True

    def action_cycle_repeat(self):
        if self._in_search():
            return
        idx = (REPEAT_MODES.index(self.repeat_mode) + 1) % len(REPEAT_MODES)
        self.repeat_mode = REPEAT_MODES[idx]
        self._save_state()
        self._deck_dirty = True

    def action_vol_up(self):
        if self._in_search():
            return
        self.volume = min(100, self.volume + 5)
        self.backend.set_volume(self.volume / 100.0)
        self._save_state()
        self._deck_dirty = True

    def action_vol_down(self):
        if self._in_search():
            return
        self.volume = max(0, self.volume - 5)
        self.backend.set_volume(self.volume / 100.0)
        self._save_state()
        self._deck_dirty = True

    def action_cycle_theme(self):
        if self._in_search():
            return
        idx = (THEME_ORDER.index(self.theme_name) + 1) % len(THEME_ORDER)
        self.theme_name = THEME_ORDER[idx]
        self._apply_theme()
        self._save_state()

    def action_open_search(self):
        if self._in_search():
            return
        if self.is_fullscreen:
            self.action_toggle_fullscreen()
        if not self.sidebar_visible:
            self.sidebar_visible = True
            self.query_one("#sidebar", Vertical).display = True
        box = self.query_one("#search-box", Input)
        box.disabled = False
        box.display = True
        box.focus()

    def action_close_search(self):
        box = self.query_one("#search-box", Input)
        if box.display or not box.disabled:
            box.value = ""
            box.display = False
            box.disabled = True
            self._refresh_track_list("")
            self.query_one("#track-list", ListView).focus()

    def action_open_devices(self):
        if self._in_search():
            return
        self.backend.list_devices()
        self.push_screen(
            DeviceModal(
                self.audio_devices,
                self.selected_device_id,
                self.preferred_dac,
                self.theme_c,
                self.backend.platform_label,
            ),
            self._on_device_picked,
        )

    def _on_device_picked(self, result):
        if not result:
            return
        action, dev_id, dev_name = result
        if action == "select":
            self.selected_device_id = dev_id
            self.preferred_dac = dev_name if dev_id is not None else ""
            self.backend.set_device(dev_id, dev_name)
            self._save_state()
            self._deck_dirty = True

    def action_seek_back(self):
        if self._in_search():
            return
        if self.live_mode:
            self.backend.media_seek(-5.0)
        else:
            self.backend.seek(-5.0)

    def action_seek_fwd(self):
        if self._in_search():
            return
        if self.live_mode:
            self.backend.media_seek(5.0)
        else:
            self.backend.seek(5.0)

    def action_toggle_live(self):
        if self._in_search():
            return
        self._set_live_mode(not self.live_mode)

    def action_toggle_fullscreen(self):
        if self._in_search():
            return
        self.is_fullscreen = not self.is_fullscreen
        sidebar = self.query_one("#sidebar", Vertical)
        hud = self.query_one("#mini-hud", Static)
        art = self.query_one("#art-pane", AsciiCanvas)
        if self.is_fullscreen:
            sidebar.display = False
            hud.display = True
            art.add_class("fullscreen")
        else:
            sidebar.display = self.sidebar_visible
            hud.display = False
            art.remove_class("fullscreen")

    def action_toggle_sidebar(self):
        if self._in_search():
            return
        if self.is_fullscreen:
            self.action_toggle_fullscreen()
            return
        self.sidebar_visible = not self.sidebar_visible
        self.query_one("#sidebar", Vertical).display = self.sidebar_visible

    def action_cycle_render(self):
        if self._in_search():
            return
        self.visualizer.cycle_render_mode()
        self._update_canvas_title()
        self._save_state()

    def action_cycle_shader(self):
        if self._in_search():
            return
        self.visualizer.cycle_mode()
        self._update_canvas_title()
        self._save_state()

    def action_speed_up(self):
        if self._in_search():
            return
        self.visualizer.adjust_speed(0.25)
        self._update_canvas_title()
        self._save_state()

    def action_speed_down(self):
        if self._in_search():
            return
        self.visualizer.adjust_speed(-0.25)
        self._update_canvas_title()
        self._save_state()

    def action_next_track(self):
        if self._in_search():
            return
        if self.live_mode:
            self.backend.media_next()
        elif self.tracks:
            nxt = self._pick_next_index(auto=False)
            if nxt is not None:
                self._play_index(nxt)

    def action_prev_track(self):
        if self._in_search():
            return
        if self.live_mode:
            self.backend.media_prev()
        elif self.tracks:
            if self.shuffle and self._play_history:
                self._play_index(self._play_history.pop(), push_history=False)
            else:
                self._play_index(self.current_idx - 1, push_history=False)

    def action_cursor_down(self):
        if not self._in_search():
            self.query_one("#track-list", ListView).action_cursor_down()

    def action_cursor_up(self):
        if not self._in_search():
            self.query_one("#track-list", ListView).action_cursor_up()

    def action_page_down(self):
        if not self._in_search():
            tl = self.query_one("#track-list", ListView)
            for _ in range(8):
                tl.action_cursor_down()

    def action_page_up(self):
        if not self._in_search():
            tl = self.query_one("#track-list", ListView)
            for _ in range(8):
                tl.action_cursor_up()

    def action_toggle_pause(self):
        if self._in_search():
            return
        if self.live_mode:
            self.backend.media_toggle()
        else:
            self.backend.toggle_pause()

    def action_stop_track(self):
        if not self._in_search() and not self.live_mode:
            self.backend.stop()

    def on_unmount(self):
        self.backend.shutdown()
