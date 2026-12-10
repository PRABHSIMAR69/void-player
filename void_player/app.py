import base64
import random
import threading
import time
from pathlib import Path
from rich.segment import Segment
from textual import on
from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.strip import Strip
from textual.widget import Widget
from textual.widgets import Input, Label, ListItem, ListView, Static
from void_player.animator import BLACK_STYLE, AsciiAnimator
from void_player.backend import create_backend
from void_player.config import load_config, save_config
from void_player.library import Track, extract_cover_bytes, scan_library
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


class AsciiCanvas(Widget):
    def __init__(self, visualizer: AsciiAnimator, **kwargs):
        super().__init__(**kwargs)
        self.visualizer = visualizer
        self._strips: list[Strip] = []

    def render_frame(self, bass: float, mid: float, treble: float) -> bool:
        w = self.content_size.width
        h = self.content_size.height
        if w < 16 or h < 8:
            return False
        self._strips = self.visualizer.render_strips(w, h, bass, mid, treble)
        self.refresh()
        return True

    def render_line(self, y: int) -> Strip:
        if 0 <= y < len(self._strips):
            return self._strips[y]
        w = max(1, self.content_size.width)
        return Strip([Segment(" " * w, BLACK_STYLE)], w)


class HelpModal(ModalScreen):
    CSS = """
    HelpModal {
        align: center middle;
        background: rgba(0, 0, 0, 0.80);
    }
    #help-box {
        width: 68;
        max-width: 92%;
        height: 22;
        background: #000000;
        border: solid #7c3aed;
        border-title-color: #a78bfa;
        padding: 1 2;
    }
    #help-body {
        height: 1fr;
        color: #d4d4d8;
    }
    #help-hint {
        height: 1;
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

    def compose(self) -> ComposeResult:
        ac = self.theme_c["accent"]
        ab = self.theme_c["accent_bright"]
        tx = self.theme_c["text"]
        mu = self.theme_c["muted"]
        body = "\n".join([
            f"[bold {ac}]PLAYBACK[/]",
            f"  [bold {ab}]enter[/]        play track       [bold {ab}]space[/]     pause / resume",
            f"  [bold {ab}]n / p[/]        next / prev      [bold {ab}]s[/]         stop",
            f"  [bold {ab}]left / right[/] seek -/+ 5s      [bold {ab}]+ / -[/]     volume (100% = bit-perfect)",
            f"  [bold {ab}]z[/]            shuffle toggle   [bold {ab}]o[/]         repeat (off / all / one)",
            "",
            f"[bold {ac}]VISUALS & THEME[/]",
            f"  [bold {ab}]m[/]            render mode      [{mu}]ascii / halfblock / braille[/]",
            f"  [bold {ab}]v[/]            shader           [{mu}]cover / prism / void[/]",
            f"  [bold {ab}]t[/]            color theme      [{mu}]void / adaptive / mono / catppuccin / gruvbox[/]",
            f"  [bold {ab}][ / ][/]        animation speed  [bold {ab}]f / b[/]     expand canvas / toggle bar",
            "",
            f"[bold {ac}]LIBRARY & SYSTEM[/]",
            f"  [bold {ab}]l[/]            live sync        [{mu}]Spotify / OS media + cover art[/]",
            f"  [bold {ab}]/[/]            fuzzy search     [bold {ab}]r[/]         rescan folder",
            f"  [bold {ab}]d[/]            output device    [{mu}]pick & save preferred DAC[/]",
            f"  [bold {ab}]j / k[/]        move cursor      [bold {ab}]q[/]         quit [bold {tx}]void-player[/]",
        ])
        with Vertical(id="help-box"):
            yield Static(body, id="help-body")
            yield Static(f"[bold {ab}]esc / ? / q[/] close", id="help-hint")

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
                f"[bold {ab}]enter[/] select & save  [bold {ab}]r[/] rescan USB  [bold {ab}]esc[/] cancel",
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
        width: 24%;
        min-width: 26;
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
    #deck {
        height: 9;
        background: #000000;
        border: solid #27272a;
        border-title-color: #71717a;
        border-title-align: left;
        padding: 0 1;
        color: #a1a1aa;
    }
    #art-pane {
        width: 1fr;
        height: 100%;
        background: #000000;
        border: solid #2e1f47;
        border-title-color: #a78bfa;
        border-title-align: left;
    }
    #art-pane.fullscreen {
        border: solid #2e1f47;
        padding: 0;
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
        self.music_dir = music_dir if music_dir is not None else Path(self.cfg["music_dir"]).expanduser()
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

        self.tracks: list[Track] = []
        self.filtered_indices: list[int] = []
        self._play_history: list[int] = []
        self.current_idx: int = -1
        self.current_track: Track | None = None
        self.playback_state: str = "idle"
        self.output_mode: str = "WASAPI"
        self.audio_devices: list[dict] = []
        self.selected_device_id: int | None = None
        self.audio_bass: float = 0.0
        self.audio_mid: float = 0.0
        self.audio_treble: float = 0.0
        self.track_pos: float = 0.0
        self.track_dur: float = 0.0
        self.live_mode: bool = False
        self.live_title: str = ""
        self.live_artist: str = ""
        self.live_source: str = "Spotify"
        self.live_state: str = "idle"
        self.live_error: str = ""
        self.is_fullscreen: bool = False
        self.sidebar_visible: bool = True
        self._deck_dirty: bool = True
        self._last_sig: tuple = ()
        self._frame_start: float = 0.0
        self._frame_scheduled: bool = False

        self.visualizer = AsciiAnimator()
        self.visualizer.set_render_mode(str(self.cfg.get("render_mode", "ascii")))
        self.visualizer.set_mode(str(self.cfg.get("shader", "cover")))
        self.visualizer.speed = float(self.cfg.get("speed", 1.25))
        self._ui_tid = threading.get_ident()
        self.backend = create_backend(self._handle_bridge_event, preferred_dac=self.preferred_dac)

    def compose(self) -> ComposeResult:
        with Horizontal(id="workspace"):
            with Vertical(id="sidebar"):
                yield Input(placeholder="/ filter tracks...", id="search-box", disabled=True)
                yield ListView(id="track-list")
                yield Static("", id="deck")
            yield AsciiCanvas(self.visualizer, id="art-pane")
        yield Static("", id="mini-hud")
        yield Static("", id="status-bar")

    def on_mount(self):
        track_list = self.query_one("#track-list", ListView)
        track_list.border_title = " tracks "
        deck = self.query_one("#deck", Static)
        deck.border_title = " deck "
        self.backend.set_volume(self.volume / 100.0)
        self._apply_theme()
        self._rescan_library()
        track_list.focus()
        if self.start_live:
            self._set_live_mode(True)
        self.set_timer(0.03, self._tick_animation)

    def _save_state(self):
        self.cfg["theme"] = self.theme_name
        self.cfg["render_mode"] = self.visualizer.active_render_mode
        self.cfg["shader"] = self.visualizer.modes[self.visualizer.mode_idx]
        self.cfg["speed"] = self.visualizer.speed
        self.cfg["preferred_dac"] = self.preferred_dac
        self.cfg["volume"] = self.volume
        self.cfg["shuffle"] = self.shuffle
        self.cfg["repeat"] = self.repeat_mode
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
        self._deck_dirty = True

    def _in_search(self) -> bool:
        return isinstance(self.focused, Input) and self.focused.display and not self.focused.disabled

    def _update_canvas_title(self):
        pane = self.query_one("#art-pane", AsciiCanvas)
        prefix = f"live:{self.live_source.lower()}" if self.live_mode else "canvas"
        pane.border_title = (
            f" {prefix} // {self.visualizer.active_mode} "
            f"| {self.visualizer.active_render_mode} | {self.theme_name} ({self.visualizer.speed:.2f}x) "
        )

    def _render_status_bar(self):
        bar = self.query_one("#status-bar", Static)
        ac = self.theme_c["accent"]
        ab = self.theme_c["accent_bright"]
        badge = f"[bold #000000 on {ab}] LIVE [/]" if self.live_mode else f"[bold #000000 on {ac}] VOID [/]"
        bar.update(
            f"{badge}  "
            f"[bold {ab}]l[/] live  "
            f"[bold {ab}]/[/] find  "
            f"[bold {ab}]m[/] mode  "
            f"[bold {ab}]v[/] shader  "
            f"[bold {ab}]t[/] theme  "
            f"[bold {ab}]d[/] dac  "
            f"[bold {ab}]f[/] expand  "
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

    def _progress_str(self, width: int = 10) -> str:
        ac = self.theme_c["accent"]
        ratio = min(1.0, max(0.0, self.track_pos / self.track_dur)) if self.track_dur > 0 else 0.0
        filled = int(ratio * width)
        bar = f"[{ac}]" + ("=" * filled) + f"[/{ac}][#27272a]" + ("-" * (width - filled)) + "[/#27272a]"
        return f"[#a1a1aa]{_fmt_time(self.track_pos)}[/] {bar} [#71717a]{_fmt_time(self.track_dur)}[/]"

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
                    "[#71717a]waiting for media...[/]\n\n"
                    "[#52525b]press ? for all keys[/]\n"
                    f"{eq}"
                )
                hud.update(f"[bold {ab}]LIVE[/]  [#71717a]waiting for media...[/]  {eq}")
                return
            state_icon = ">" if self.live_state == "playing" else "||" if self.live_state == "paused" else "[]"
            deck.update(
                f"[bold {tx}]{state_icon} {self.live_title[:28]}[/]\n"
                f"[#a1a1aa]{self.live_artist[:28]}[/]\n"
                f"[{ab}]{self.live_source}[/{ab}] [#52525b]LIVE SYNC[/]\n\n"
                f"{eq}"
            )
            hud.update(
                f"[bold {tx}]{state_icon} {self.live_title}[/] "
                f"[#71717a]- {self.live_artist}[/]  "
                f"[{ab}]({self.live_source} | LIVE)[/{ab}]  "
                f"{eq}"
            )
            return

        if not self.current_track:
            dac_hint = f"dac: {self.preferred_dac[:20]}" if self.preferred_dac else "d: pick DAC | ?: help"
            deck.update(
                "[#71717a]no track loaded[/]\n"
                "[#52525b]flac/wav/mp3/ogg/opus[/]\n"
                f"[#52525b]{dac_hint}[/]\n"
                f"{flags}\n"
                f"{eq}"
            )
            hud.update(f"[#71717a]idle[/]  {flags}  {eq}")
            return

        title = self.current_track.title[:28]
        artist = self.current_track.artist[:28]
        state_icon = ">" if self.playback_state == "playing" else "||" if self.playback_state == "paused" else "[]"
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
            f"[{ab}]({self.current_track.quality_badge} | {self.output_mode})[/]  "
            f"{self._progress_str(10)}  {flags}  {eq}"
        )

    def _tick_animation(self):
        self._frame_scheduled = False
        if isinstance(self.screen, (DeviceModal, HelpModal)):
            self.set_timer(0.16, self._tick_animation)
            return

        self._frame_start = time.monotonic()
        pane = self.query_one("#art-pane", AsciiCanvas)
        did_refresh = pane.render_frame(self.audio_bass, self.audio_mid, self.audio_treble)

        sig = (
            int(self.audio_bass * 8),
            int(self.audio_mid * 8),
            int(self.audio_treble * 8),
            int(self.track_pos),
        )
        if self._deck_dirty or sig != self._last_sig:
            self._deck_dirty = False
            self._last_sig = sig
            self._render_deck()

        if did_refresh:
            self._frame_scheduled = True
            self.call_after_refresh(self._schedule_next_frame)
        else:
            self.set_timer(0.05, self._tick_animation)

    def _schedule_next_frame(self):
        if not self._frame_scheduled:
            return
        self._frame_scheduled = False
        pane = self.query_one("#art-pane", AsciiCanvas)
        area = pane.content_size.width * pane.content_size.height
        target = (1.0 / 20.0) if area > 26000 else (1.0 / 30.0)
        elapsed = time.monotonic() - self._frame_start
        self.set_timer(max(0.008, target - elapsed), self._tick_animation)

    def _refresh_track_list(self, query: str = ""):
        track_list = self.query_one("#track-list", ListView)
        track_list.clear()
        self.filtered_indices = []
        if not self.tracks:
            track_list.append(ListItem(Label("[#52525b]empty (~/Music/FLAC)[/]")))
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
        self.current_idx = idx
        self.current_track = self.tracks[idx]
        self.track_pos = 0.0
        self.track_dur = self.current_track.duration
        self.visualizer.load_cover(extract_cover_bytes(self.current_track.path))
        self._on_cover_updated()
        self.backend.play(self.current_track.path)
        self._deck_dirty = True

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
            if not self.live_mode:
                self.track_pos = float(event.get("pos", self.track_pos))
                dur = float(event.get("dur", 0.0))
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
            self.live_source = event.get("source", "Spotify")
            self.live_state = event.get("state", "playing")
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
            self._deck_dirty = True
            return
        if kind == "live_empty":
            self.live_title = ""
            self.live_artist = ""
            self.live_state = "idle"
            self.audio_bass = self.audio_mid = self.audio_treble = 0.0
            self._deck_dirty = True
            return
        if kind == "live_error":
            self.live_error = event.get("message", "Live sync error")
            self._deck_dirty = True
            return
        if kind == "playing":
            self.playback_state = "playing"
            self.output_mode = event.get("mode", self.backend.platform_label)
        elif kind == "paused":
            self.playback_state = "paused"
            self.audio_bass = self.audio_mid = self.audio_treble = 0.0
        elif kind == "resumed":
            self.playback_state = "playing"
        elif kind == "stopped":
            self.playback_state = "stopped"
            self.audio_bass = self.audio_mid = self.audio_treble = 0.0
            self.track_pos = 0.0
        elif kind == "finished":
            self.audio_bass = self.audio_mid = self.audio_treble = 0.0
            nxt = self._pick_next_index(auto=True)
            if nxt is not None:
                self._play_index(nxt, push_history=(nxt != self.current_idx))
                return
            self.playback_state = "stopped"
        self._deck_dirty = True

    def _set_live_mode(self, enabled: bool):
        self.live_mode = enabled
        self.audio_bass = self.audio_mid = self.audio_treble = 0.0
        self.live_error = ""
        if self.live_mode:
            self.live_title = ""
            self.live_artist = ""
            self.backend.set_live(True)
        else:
            self.backend.set_live(False)
            if self.current_track:
                self.visualizer.load_cover(extract_cover_bytes(self.current_track.path))
            else:
                self.visualizer.load_cover(None)
            self._on_cover_updated()
        self._render_status_bar()
        self._update_canvas_title()
        self._deck_dirty = True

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
        if not self._in_search() and not self.live_mode:
            self.backend.seek(-5.0)

    def action_seek_fwd(self):
        if not self._in_search() and not self.live_mode:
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
