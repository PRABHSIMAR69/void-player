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

## Quick Start (One-Command Run or Install)

Instant run without permanent install (requires `uv`):

```bash
uvx --from git+https://github.com/PRABHSIMAR69/void-player.git void-player --live
```

Permanent one-command install (`uv`, `pipx`, or `pip`):

```bash
uv tool install git+https://github.com/PRABHSIMAR69/void-player.git
# or
pipx install git+https://github.com/PRABHSIMAR69/void-player.git
# or
pip install git+https://github.com/PRABHSIMAR69/void-player.git
```

### Platform Notes

| Platform | Extra Setup |
| :--- | :--- |
| **Windows** | None. WASAPI audio and SMTC Live Sync install automatically. |
| **macOS** | None. Uses CoreAudio and AppleScript for Spotify Live Sync. |
| **Linux** | Install `libportaudio2` for local audio and `playerctl` (optional) for Spotify / MPRIS Live Sync. |
| **WSL2** | Run `void-player --setup-wsl` once to install the Windows bridge packages via `python.exe`. |

Run diagnostics anytime to verify your audio backend and detected DACs:

```bash
void-player --doctor
```

## Usage

```bash
void-player              # Open local library (default: ~/Music/FLAC)
void-player ~/Music      # Open a specific folder
void-player --live       # Start directly in Spotify / OS Live Sync mode
void live                # Short alias for Live Sync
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
