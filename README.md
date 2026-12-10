# void-player

A minimalist terminal lossless audio player and live audio-reactive ASCII visualizer for Windows, Linux, WSL2, and macOS.

<!-- Record a 10-15s clip with OBS or Win+Alt+R and drag-and-drop it here in the GitHub editor -->

## Features

* **Lossless & Multi-Format Local Playback:** Plays FLAC, WAV, MP3, OGG, OPUS, and AIFF with a buffered RAM decoder thread and real-time 3-band FFT (Bass / Mid / Treble).
* **Bit-Perfect WASAPI Exclusive + WSL2 Bridge:** Uses WASAPI Exclusive on Windows and automatically bridges audio out of WSL2 via `python.exe` without resampling. Native PipeWire/ALSA on Linux and CoreAudio on macOS.
* **Live Sync (`void live`):** Hooks into Windows Media Controls (SMTC) or Linux MPRIS (`playerctl`) to pull live track info, album art, and playback controls from Spotify, browsers, or any OS media app.
* **3 High-Speed Render Modes (`m`):** Switch live between `ascii` (cinema grain), `halfblock` (2x vertical TrueColor pixels), and `braille` (2x4 dithered dots), powered by a compositor-synced NumPy RLE engine.
* **5 Dark Themes (`t`):** `void`, `adaptive` (auto-extracts the dominant accent color from the current album cover), `mono`, `catppuccin`, and `gruvbox`.
* **Hot-Plug DAC Picker (`d`) & Persistent Config:** Detects newly plugged USB DACs without restarting and saves your preferred DAC, theme, render mode, volume, shuffle, and repeat settings to `~/.config/void-player/config.toml`.

## One-Command Install

**Windows (PowerShell — works out of the box, auto-configures PATH):**

```powershell
irm https://raw.githubusercontent.com/PRABHSIMAR69/void-player/main/install.ps1 | iex
```

*(Use **Windows Terminal** for crisp 24-bit colors and halfblock/braille rendering.)*

**Linux / macOS / WSL2:**

```bash
curl -fsSL https://raw.githubusercontent.com/PRABHSIMAR69/void-player/main/install.sh | sh
```

**Manual install (with `uv`, `pipx`, or `pip`):**

```bash
pip install https://github.com/PRABHSIMAR69/void-player/archive/refs/heads/main.zip
# If `void` is not on PATH, run via Python:
python -m void_player --live
```

### Platform Notes

| Platform | Extra Setup |
| :--- | :--- |
| **Windows** | None. WASAPI audio, SMTC Live Sync, and PATH are configured automatically by `install.ps1`. |
| **macOS** | None. Uses CoreAudio and AppleScript for Spotify Live Sync. |
| **Linux** | Install `libportaudio2` for local audio and `playerctl` (optional) for Spotify / MPRIS Live Sync. |
| **WSL2** | `install.sh` auto-runs `void-player --setup-wsl` to install the Windows bridge packages via `python.exe`. |

Run diagnostics anytime to verify your audio backend and detected DACs:

```bash
void-player --doctor
```

## Usage

```bash
void live                # Start directly in Spotify / OS Live Sync mode
void-player              # Open local library (default: ~/Music/FLAC)
void-player ~/Music      # Open a specific folder
python -m void_player    # Fallback launcher if Scripts is not on PATH
```

## Keybindings

Press `?` inside the app anytime to view the cheatsheet.

| Key | Action |
| :--- | :--- |
| `Enter` / `Space` | Play selected track / Pause or Resume |
| `n` / `p` | Next / Previous track |
| `Left` / `Right` | Seek -/+ 5 seconds (local playback) |
| `+` / `-` | Volume (100% = untouched passthrough) |
| `z` / `o` | Toggle Shuffle / Cycle Repeat (`off`, `all`, `one`) |
| `l` | Toggle Live Sync (Spotify / OS Media) |
| `m` | Cycle render mode (`ascii`, `halfblock`, `braille`) |
| `v` | Cycle shader (`cover`, `prism`, `void`) |
| `t` | Cycle color theme (`void`, `adaptive`, `mono`, `catppuccin`, `gruvbox`) |
| `[` / `]` | Decrease / Increase animation speed |
| `d` | Open output device / USB DAC picker |
| `/` | Fuzzy search local library |
| `f` / `b` | Expand canvas / Toggle sidebar |
| `r` / `?` / `q` | Rescan folder / Help modal / Quit |

## Roadmap (v0.2.0)

* [ ] Community Shader Plugin loader (`~/.config/void-player/shaders/`)
* [ ] Synced lyrics overlay (`y` key via local `.lrc` & LRCLIB)
* [ ] Built-in 10-band biquad Parametric EQ for IEMs
* [ ] Optional Discord Rich Presence

## License

MIT
