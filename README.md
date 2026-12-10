<div align="center">

# void-player

**A lightweight terminal lossless music player, audio-reactive visualizer, and 60 FPS floating synced-lyrics widget.**

![Version](https://img.shields.io/badge/version-v0.2.2-7c3aed?style=flat-square)
![Python](https://img.shields.io/badge/python-3.11%2B-3776ab?style=flat-square&logo=python&logoColor=white)
![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20WSL2%20%7C%20Linux%20%7C%20macOS-18181b?style=flat-square)
![License](https://img.shields.io/badge/license-MIT-22c55e?style=flat-square)

One command to install. Zero manual config. Works with your local **FLAC / MP3 / WAV** library or mirrors **Spotify, Feishin, YouTube, and browsers** live with time-synced lyrics.

<br/>
<img src="assets/tui-live.png" alt="void-player terminal Live Sync with Braille visualizer and synced lyrics" width="94%"/>

</div>

---

## Showcase

| 60 FPS Floating Desktop Widget (`void-widget`) | Live 3-Band Reactive Visualizer (`void-live`) |
| :---: | :---: |
| <img src="assets/widget.png" alt="void-widget floating desktop window with album art and synced lyrics" width="100%"/> | <img src="assets/tui-braille.png" alt="High-FPS terminal Braille visualizer with live EQ bars" width="100%"/> |
| *Native Alt+Tab & taskbar window, always-on-top pin, independent art quality (`HD`/`ASC`/`DOT`/`PIX`), and OLED synced lyrics.* | *Row-diff cached NumPy RLE engine up to 60 FPS, real-time Bass/Mid/Treble EQ, and 0% CPU Eco static mode.* |

---

## One-Command Install

Paste the command for your OS into a terminal — dependencies and `PATH` are configured automatically.

### Windows (PowerShell)
```powershell
irm https://raw.githubusercontent.com/PRABHSIMAR69/void-player/main/install.ps1 | iex
```
> **Tip:** Open **Windows Terminal** (not legacy Command Prompt) for crisp 24-bit colors and smooth Braille/halfblock art.

### Linux / macOS / WSL2
```bash
curl -fsSL https://raw.githubusercontent.com/PRABHSIMAR69/void-player/main/install.sh | sh
```

### Launch Immediately
```bash
void-widget              # Floating 60 FPS desktop widget + synced lyrics
void-live                # Terminal Live Sync (Spotify / Feishin / browser)
void-player              # Local lossless player (press g to pick any folder)
void-player ~/Music      # Open a specific folder directly
```

*(If your terminal does not recognize `void` right away, open a new terminal window or run `python -m void_player --live`.)*

---

## What It Can Do

### 1. Local Lossless Player (`void-player`)
* **Multi-Format Playback:** Plays **FLAC, WAV, MP3, OGG, OPUS, and AIFF** via a dedicated background RAM decoder thread (zero stutter or underruns) with a real-time **3-band FFT** (Bass / Mid / Treble).
* **Bit-Perfect WASAPI Exclusive + WSL2 Bridge:** Opens USB DACs in native **WASAPI Exclusive** (`int32`/`int16`) with automatic Shared fallback. Inside **WSL2**, bridges audio directly to Windows `python.exe` with zero resampling. Native PipeWire/ALSA on Linux and CoreAudio on macOS.
* **Hot-Plug USB DAC Picker (`d`):** Detects newly plugged DACs without restarting and remembers your preferred output device.
* **In-App Folder Picker (`g`) & Fuzzy Search (`/`):** Browse drives/folders or paste paths directly inside the app, filter tracks live, and control volume (`100%` = untouched passthrough), shuffle (`z`), repeat (`o`), and seeking (`Left`/`Right`).

### 2. Live Sync & OLED Synced Lyrics (`void-live`)
* **Event-Driven OS Media Sync:** Hooks into **Windows SMTC**, **Linux MPRIS (`playerctl`)**, and **macOS AppleScript** to mirror **Spotify, Feishin, mpv, and browsers** with instant pause/play response, album art, progress seeking, and **`Tab`** app switching.
* **Time-Synced Lyrics (`y`):** Streams timestamped lyrics from local `.lrc` files or keyless **LRCLIB** with local caching, auto-retry (`u`), and `,` / `.` ±0.25s sync offset nudging.
* **Fast & Lightweight Visuals (`m`, `v`, `e`, `t`):** Row-diff cached NumPy renderer across **`halfblock`**, **`ascii`**, and **`braille`** modes, **`cover` / `prism` / `void`** shaders, **5 dark themes** (including **`adaptive`** album-color extraction), and **`e` Eco Mode** (0% CPU static cover when you want maximum battery or background video headroom).

### 3. Native 60 FPS Floating Desktop Widget (`void-widget`)
* **Real OS Window + Always-on-Top:** Appears in **Taskbar & `Alt + Tab`**, uses a native dark Windows 11 frame, pins over any browser tab or workspace (`a`), and launches directly from inside the TUI via **`w`**.
* **Independent Art Style & Quality:** Switch between **`HD`**, **`ASC`** (ASCII), **`DOT`** (LED matrix), and **`PIX`** (pixel art) across **`Low` / `Med` / `High` / `Ult`** at a locked 60 FPS without ever shrinking your title, controls, or lyrics.
* **Zero-Churn Rendering:** Reuses a single Tk image buffer and canvas geometry in-place (`~0.3 ms/frame`) and drops to idle sleep when paused.

---

## Platform & App Notes

| Platform / App | Notes |
| :--- | :--- |
| **Windows** | Everything (WASAPI, SMTC Live Sync, `void-widget`, `PATH`) installs automatically via `install.ps1`. |
| **WSL2** | `install.sh` auto-runs `void-player --setup-wsl` to install Windows bridge packages via `python.exe`. |
| **Feishin (Windows)** | Turn on **Settings -> Hotkeys -> Enable Media Session** and restart Feishin. If using the `mpv` backend, switch to Web or add `--media-controls=yes` in MPV parameters. Press `Tab` in Live Sync to switch apps. |
| **Linux** | Optional system packages: `libportaudio2` (local audio), `playerctl` (MPRIS Live Sync), `python3-tk` (`void-widget`). |
| **macOS** | Works out of the box with CoreAudio and Spotify AppleScript sync (`brew install python-tk` if needed for `void-widget`). |

Run built-in diagnostics anytime to verify your setup and audio devices:
```bash
void-player --doctor
```

---

## Keybindings

### TUI (`void-player` / `void-live`)
Press `?` inside the app anytime for the full cheatsheet, or click the sidebar `«  ▸  »  −  +  dir` bar.

| Key | Action |
| :--- | :--- |
| `Up` / `Down` / `j` / `k` / `PgUp` / `PgDn` | Navigate tracks |
| `Enter` / `Space` | Play selected track / Pause or Resume |
| `n` / `p` / `s` | Next / Previous / Stop |
| `Left` / `Right` | Seek -/+ 5 seconds (local & Live Sync) |
| `+` / `-` | Volume (`100%` = bit-perfect passthrough) |
| `z` / `o` | Toggle Shuffle / Cycle Repeat (`off`, `all`, `one`) |
| `w` | Open the floating 60 FPS desktop widget |
| `l` / `Tab` | Toggle Live Sync / Switch active media app |
| `y` / `u` / `,` / `.` | Toggle lyrics / Retry fetch / Nudge sync ±0.25s |
| `m` / `v` / `e` | Render mode / Shader (`cover`, `prism`, `void`) / Eco static mode |
| `t` / `[` / `]` | Cycle theme / Animation speed |
| `g` / `d` | Interactive Folder Picker / Output USB DAC Picker |
| `/` / `r` | Fuzzy search / Rescan folder |
| `f` / `b` / `?` / `q` | Expand canvas / Toggle sidebar / Help modal / Quit |

### Floating Desktop Widget (`void-widget`)

| Key / Action | Effect |
| :--- | :--- |
| `Drag` header or art | Reposition anywhere (multi-monitor friendly) |
| `Click` progress bar | Jump / seek directly to timestamp |
| `Space` / `n` / `p` / `Left` / `Right` | Play-Pause / Next / Prev / Seek ±5s |
| `m` / `r` | Cycle art style (`HD`/`ASC`/`DOT`/`PIX`) / quality (`Low`–`Ult`) |
| `a` / `c` / `t` / `e` | Pin on top / Big-Mini size / Theme / Eco static mode |
| `Tab` / `u` / `,` / `.` | Switch media app / Retry lyrics (or double-click lyrics) / Nudge sync ±0.25s |
| `Esc` / `q` | Close widget |

Preferences are saved automatically to `~/.config/void-player/config.toml`.

---

## Manual / Developer Install
```bash
pip install https://github.com/PRABHSIMAR69/void-player/archive/refs/heads/main.zip
# or with uv:
uv tool install "void-player @ https://github.com/PRABHSIMAR69/void-player/archive/refs/heads/main.zip"
```

## License

MIT © 2026 Prabhsimar Singh
