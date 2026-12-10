import argparse
import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path
from void_player import __version__
from void_player.backend import detect_platform, to_windows_path
from void_player.config import CONFIG_PATH, load_config

WSL_WIN_PKGS = [
    "sounddevice",
    "soundfile",
    "numpy",
    "pillow",
    "winrt-Windows.Media.Control",
    "winrt-Windows.Storage.Streams",
    "winrt-Windows.Foundation",
    "pycaw",
]


def _configure_stdio():
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _run_setup_wsl() -> int:
    plat = detect_platform()
    if plat != "wsl":
        print(f"Detected platform: {plat} (not WSL2). Nothing to set up.")
        return 0
    if shutil.which("python.exe") is None:
        print("ERROR: python.exe not found in WSL PATH.")
        print("Install Python 3.11+ on Windows and check Add Python to PATH.")
        return 1
    print("Installing Windows WASAPI, SMTC & Widget packages via python.exe...")
    cmd = ["python.exe", "-m", "pip", "install", "--upgrade", *WSL_WIN_PKGS]
    res = subprocess.run(cmd)
    if res.returncode == 0:
        print("Done! Run: void-player --doctor")
    return res.returncode


def _run_doctor() -> int:
    plat = detect_platform()
    print(f"void-player v{__version__}")
    print(f"Platform   : {plat} ({sys.platform})")
    print(f"Python     : {sys.version.split()[0]}")
    print(f"Config     : {CONFIG_PATH}")
    ok = True

    try:
        load_config()
        print("ConfigLoad : OK")
    except Exception as exc:
        print(f"ConfigLoad : ERROR ({exc})")
        ok = False

    if plat == "wsl":
        py_exe = shutil.which("python.exe") or "MISSING"
        wslp = shutil.which("wslpath") or "MISSING"
        print(f"python.exe : {py_exe}")
        print(f"wslpath    : {wslp}")
        if py_exe == "MISSING" or wslp == "MISSING":
            ok = False
        else:
            probe = (
                "import importlib.util, sounddevice as sd; "
                "mods=[\"sounddevice\",\"soundfile\",\"numpy\",\"PIL\",\"tkinter\",\"pycaw\",\"winrt.windows.media.control\"]; "
                "miss=[m for m in mods if importlib.util.find_spec(m) is None]; "
                "apis=sd.query_hostapis(); "
                "w_idx=next((i for i,a in enumerate(apis) if \"wasapi\" in a[\"name\"].lower()), None); "
                "devs=[d[\"name\"] for d in sd.query_devices() if d[\"max_output_channels\"]>0 and (w_idx is None or d[\"hostapi\"]==w_idx)]; "
                "print(\"MISSING:\", \",\".join(miss) if miss else \"none\"); "
                "print(\"DEVICES:\", \" | \".join(devs[:6]) if devs else \"none\")"
            )
            res = subprocess.run(["python.exe", "-c", probe], capture_output=True, text=True)
            if res.returncode != 0:
                print("Windows bridge check FAILED. Run: void-player --setup-wsl")
                ok = False
            else:
                for line in res.stdout.strip().splitlines():
                    print(f"WinBridge  : {line}")
                    if line.startswith("MISSING:") and "none" not in line:
                        ok = False
    else:
        req_mods = ["textual", "mutagen", "numpy", "PIL", "sounddevice", "soundfile"]
        if plat == "windows":
            req_mods.extend(["pycaw", "winrt.windows.media.control"])
        for mod in req_mods:
            try:
                if "." in mod:
                    found = importlib.util.find_spec(mod) is not None
                    if not found:
                        raise ImportError("not installed")
                else:
                    __import__(mod)
                print(f"Module {mod:<28}: OK")
            except Exception as exc:
                print(f"Module {mod:<28}: MISSING ({exc})")
                ok = False

        tk_ok = importlib.util.find_spec("tkinter") is not None
        if tk_ok:
            print("Widget Tk  : OK")
        elif plat == "linux":
            print("Widget Tk  : missing (optional for void-widget -> sudo apt install python3-tk)")
        else:
            print("Widget Tk  : missing (optional for void-widget)")

        if plat == "linux":
            pctl = shutil.which("playerctl") or "not found (optional for Live Sync -> sudo apt install playerctl)"
            print(f"playerctl  : {pctl}")

        try:
            import sounddevice as sd
            outs = [d["name"] for d in sd.query_devices() if d["max_output_channels"] > 0]
            first_out = outs[0] if outs else "none"
            print(f"Outputs    : {len(outs)} found ({first_out})")
        except Exception as exc:
            hint = " (install libportaudio2)" if plat == "linux" else ""
            print(f"Outputs    : ERROR ({exc}){hint}")
            ok = False

    print("Status     : READY" if ok else "Status     : ACTION NEEDED")
    return 0 if ok else 1


def main_widget():
    _configure_stdio()
    plat = detect_platform()
    if plat == "wsl":
        py_exe = shutil.which("pythonw.exe") or shutil.which("python.exe")
        if not py_exe:
            print("ERROR: python.exe not found in PATH. Run: void-player --setup-wsl")
            raise SystemExit(1)
        widget_py = Path(__file__).resolve().parent / "widget.py"
        win_widget = to_windows_path(widget_py)
        subprocess.Popen([py_exe, win_widget], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print("Launched void-widget on Windows desktop.")
        return

    if importlib.util.find_spec("tkinter") is None:
        print("ERROR: Python tkinter is required for void-widget.")
        if plat == "linux":
            print("Install it with: sudo apt install python3-tk   (or dnf/pacman equivalent)")
        elif plat == "macos":
            print("Install it with: brew install python-tk")
        raise SystemExit(1)

    from void_player.widget import launch_widget
    launch_widget()


def main(argv_override: list[str] | None = None):
    _configure_stdio()
    argv = list(sys.argv[1:] if argv_override is None else argv_override)
    start_live = None
    if argv and argv[0] == "widget":
        main_widget()
        return
    if argv and argv[0] == "live":
        start_live = True
        argv = argv[1:]
    elif argv and argv[0] == "player":
        argv = argv[1:]

    parser = argparse.ArgumentParser(
        prog="void-player",
        description="Minimalist TUI lossless audio player, synced lyrics & 60 FPS desktop widget",
    )
    parser.add_argument("music_dir", nargs="?", default=None, help="Folder to scan for audio files")
    parser.add_argument("--live", action="store_true", help="Start in Spotify / Feishin / OS Live Sync mode")
    parser.add_argument("--widget", action="store_true", help="Launch the floating 60 FPS desktop widget")
    parser.add_argument("--doctor", action="store_true", help="Verify audio backend, DACs, and dependencies")
    parser.add_argument("--setup-wsl", action="store_true", help="Install Windows bridge packages from WSL2")
    parser.add_argument("-V", "--version", action="version", version=f"void-player {__version__}")
    args = parser.parse_args(argv)

    if args.setup_wsl:
        raise SystemExit(_run_setup_wsl())
    if args.doctor:
        raise SystemExit(_run_doctor())
    if args.widget:
        main_widget()
        return

    if args.live:
        start_live = True

    from void_player.app import VoidPlayerApp
    target = Path(args.music_dir).expanduser() if args.music_dir else None
    VoidPlayerApp(target, start_live=start_live).run()


def main_live():
    main(["--live", *sys.argv[1:]])


if __name__ == "__main__":
    main()
