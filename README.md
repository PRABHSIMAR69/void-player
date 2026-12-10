# void-player

A minimalist terminal lossless audio player and live audio-reactive ASCII visualizer for Windows, Linux, WSL2, and macOS.

<!-- Record a 10-15s clip with OBS or Win+Alt+R and drag-and-drop it here in the GitHub editor -->

## Features

* **Lossless & Multi-Format Local Playback:** Plays FLAC, WAV, MP3, OGG, OPUS, and AIFF with a buffered RAM decoder thread and real-time 3-band FFT (Bass / Mid / Treble).
* **In-App Folder Browser (`g`):** Browse folders and drives directly inside the TUI or paste a path to save your music library.
* **Bit-Perfect WASAPI Exclusive + WSL2 Bridge:** Uses WASAPI Exclusive on Windows and bridges audio out of WSL2 via `python.exe` without resampling. Native PipeWire/ALSA on Linux and CoreAudio on macOS.
* **Live Sync (`void live`):** Hooks into Windows Media Controls (SMTC) or Linux MPRIS (`playerctl`) to sync Spotify, Feishin, YouTube/browsers, and mpv with live album art, progress bar, seeking, and `Tab` app switching.
* **Floating 60 FPS Desktop Widget (`void-widget`):** Always-on-top frameless widget with ESP/OLED synced lyrics and independent art style (`HD`, `ASCII`, `DOTS`, `PIXEL`) + quality (`Low`/`Med`/`High`/`Ultra`) controls that never shrink UI text.
* **3 TUI Render Modes (`m`) + Eco Mode (`e`):** Switch between `ascii`, `halfblock`, and `braille`, or toggle `e` (Eco static mode, ~0% CPU) for smooth background video playback on laptops.
* **5 Dark Themes (`t`):** `void`, `adaptive` (auto-matches the current album cover), `mono`, `catppuccin`, and `gruvbox`.
* **Hot-Plug DAC Picker (`d`) & Persistent Config:** Detects USB DACs without restarting and saves preferences to `~/.config/void-player/config.toml`.

## One-Command Install

**Windows (PowerShell — auto-installs dependencies & configures PATH):**

```powershell
irm https://raw.githubusercontent.com/PRABHSIMAR69/void-player/main/install.ps1 | iex
```

*(Tip: Use **Windows Terminal** instead of legacy Command Prompt for smooth 24-bit colors and halfblock/braille rendering.)*

**Linux / macOS / WSL2:**

```bash
curl -fsSL https://raw.githubusercontent.com/PRABHSIMAR69/void-player/main/install.sh | sh
```

**Fallback if `void` is not on your PATH yet:**

```bash
python -m void_player --live
```

### Platform & App Notes

| Platform / App | Setup Note |
| :--- | :--- |
| **Windows** | `install.ps1` sets up WASAPI audio, SMTC Live Sync, and PATH automatically. |
| **Feishin (Windows)** | Enable **Settings -> Hotkeys -> Enable Media Session** and restart Feishin. If using the `mpv` backend, switch to Web or add `--media-controls=yes` in MPV parameters. Press `Tab` in Live Sync to switch active media apps. |
| **Linux** | Install `libportaudio2` for local audio and `playerctl` (optional) for Live Sync. |
| **WSL2** | `install.sh` auto-runs `void-player --setup-wsl` to install Windows bridge packages. |
| **macOS** | Uses CoreAudio and AppleScript for Spotify Live Sync out of the box. |

Run diagnostics anytime:

```bash
void-player --doctor
```

## Usage

```bash
void-widget              # Launch floating 60 FPS desktop widget + synced lyrics
void-live                # Start TUI in Live Sync (also works: void live)
void-player              # Open local library (press g to pick any folder)
void-player ~/Music      # Open a specific folder directly
```

## Keybindings

Press `?` inside the app anytime, or click the `|<  >/||  >|  -  +  Dir` bar in the sidebar.

| Key | Action |
| :--- | :--- |
| `Up` / `Down` / `PgUp` / `PgDn` | Navigate tracks |
| `Enter` / `Space` | Play selected track / Pause or Resume |
| `n` / `p` | Next / Previous track |
| `Left` / `Right` | Seek -/+ 5 seconds (local & Live Sync) |
| `+` / `-` | Volume (100% = untouched passthrough) |
| `z` / `o` | Toggle Shuffle / Cycle Repeat (`off`, `all`, `one`) |
| `g` | Open interactive Folder Picker |
| `l` / `Tab` | Toggle Live Sync / Switch active media app |
| `y` | Toggle OLED-style synced lyrics (local `.lrc` + LRCLIB) |
| `m` | Cycle render mode (`ascii`, `halfblock`, `braille`) |
| `e` | Toggle Eco static cover mode (ultra-low CPU for laptops) |
| `v` | Cycle shader (`cover`, `prism`, `void`) |
| `t` | Cycle theme (`void`, `adaptive`, `mono`, `catppuccin`, `gruvbox`) |
| `[` / `]` | Decrease / Increase animation speed |
| `d` | Output device / USB DAC picker |
| `/` / `r` | Fuzzy search / Rescan folder |
| `f` / `b` / `?` / `q` | Expand / Toggle bar / Help / Quit |

## Roadmap (v0.2.0)

* [ ] Community Shader Plugin loader (`~/.config/void-player/shaders/`)
* [ ] Synced lyrics overlay (`y` key via local `.lrc` & LRCLIB)
* [ ] Built-in 10-band biquad Parametric EQ for IEMs
* [ ] Optional Discord Rich Presence

## License

MIT
