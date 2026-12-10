import base64
import json
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable
import numpy as np


def detect_platform() -> str:
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    try:
        ver = Path("/proc/version").read_text(encoding="utf-8", errors="ignore").lower()
        if "microsoft" in ver or "wsl" in ver:
            return "wsl"
    except Exception:
        pass
    return "linux"


def to_windows_path(linux_path: Path) -> str:
    return subprocess.check_output(
        ["wslpath", "-w", str(linux_path.resolve())], text=True
    ).strip()


class WSLBridgeBackend:
    platform_label = "WASAPI"

    def __init__(self, on_event: Callable[[dict], None], preferred_dac: str = ""):
        self.on_event = on_event
        self.proc = None
        if shutil.which("python.exe") is None:
            threading.Timer(0.2, lambda: self.on_event({"event": "error", "message": "python.exe missing (run --setup-wsl)"})).start()
            return
        bridge_script = Path(__file__).resolve().parent / "bridge" / "win_audio_bridge.py"
        win_bridge_path = to_windows_path(bridge_script)

        try:
            self.proc = subprocess.Popen(
                ["python.exe", "-u", win_bridge_path],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1,
            )
            threading.Thread(target=self._read_loop, daemon=True).start()
            if preferred_dac:
                self.set_preferred(preferred_dac)
        except Exception as exc:
            msg = str(exc)
            threading.Timer(0.2, lambda: self.on_event({"event": "error", "message": msg})).start()

    def _read_loop(self):
        if self.proc is None or self.proc.stdout is None:
            return
        for line in self.proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                self.on_event(json.loads(line))
            except json.JSONDecodeError:
                continue

    def _send(self, payload: dict):
        if self.proc and self.proc.stdin and self.proc.poll() is None:
            try:
                print(json.dumps(payload), file=self.proc.stdin, flush=True)
            except Exception:
                pass

    def play(self, track_path: Path):
        self._send({"cmd": "play", "path": to_windows_path(track_path)})

    def toggle_pause(self):
        self._send({"cmd": "pause"})

    def stop(self):
        self._send({"cmd": "stop"})

    def seek(self, delta_sec: float):
        self._send({"cmd": "seek", "delta": float(delta_sec)})

    def set_volume(self, volume: float):
        self._send({"cmd": "set_volume", "volume": float(volume)})

    def list_devices(self):
        self._send({"cmd": "list_devices"})

    def set_device(self, device_id: int | None, device_name: str | None = None):
        self._send({"cmd": "set_device", "device_id": device_id, "device_name": device_name})

    def set_preferred(self, name: str | None):
        self._send({"cmd": "set_preferred", "name": name or ""})

    def set_live(self, enabled: bool):
        self._send({"cmd": "live_on" if enabled else "live_off"})

    def media_toggle(self):
        self._send({"cmd": "media_toggle"})

    def media_next(self):
        self._send({"cmd": "media_next"})

    def media_prev(self):
        self._send({"cmd": "media_prev"})

    def media_seek(self, delta_sec: float):
        self._send({"cmd": "media_seek", "delta": float(delta_sec)})

    def media_cycle_session(self):
        self._send({"cmd": "media_cycle_session"})

    def shutdown(self):
        if self.proc is None:
            return
        self._send({"cmd": "quit"})
        try:
            self.proc.wait(timeout=2)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass


class NativeWindowsBackend:
    platform_label = "WASAPI"

    def __init__(self, on_event: Callable[[dict], None], preferred_dac: str = ""):
        from void_player.bridge.win_audio_bridge import AudioEngine
        self.engine = AudioEngine(emit_cb=on_event)
        if preferred_dac:
            self.engine.set_preferred(preferred_dac)

    def play(self, track_path: Path):
        self.engine.play(str(track_path.resolve()))

    def toggle_pause(self):
        self.engine.toggle_pause()

    def stop(self):
        self.engine.stop()
        self.engine._emit({"event": "stopped"})

    def seek(self, delta_sec: float):
        self.engine.seek(delta_sec)

    def set_volume(self, volume: float):
        self.engine.set_volume(volume)

    def list_devices(self):
        threading.Thread(target=self.engine.refresh_devices, daemon=True).start()

    def set_device(self, device_id: int | None, device_name: str | None = None):
        self.engine.set_device(device_id, device_name)

    def set_preferred(self, name: str | None):
        self.engine.set_preferred(name)

    def set_live(self, enabled: bool):
        self.engine.set_live(enabled)

    def media_toggle(self):
        self.engine.dispatch_media_cmd("media_toggle")

    def media_next(self):
        self.engine.dispatch_media_cmd("media_next")

    def media_prev(self):
        self.engine.dispatch_media_cmd("media_prev")

    def media_seek(self, delta_sec: float):
        self.engine.dispatch_media_cmd("media_seek", delta_sec)

    def media_cycle_session(self):
        self.engine.dispatch_media_cmd("media_cycle_session")

    def shutdown(self):
        self.engine.shutdown()


class NativeUnixBackend:
    def __init__(self, on_event: Callable[[dict], None], preferred_dac: str = "", is_macos: bool = False):
        self.on_event = on_event
        self.is_macos = is_macos
        self.platform_label = "CoreAudio" if is_macos else "PipeWire/ALSA"
        self.stream = None
        self.stop_evt: threading.Event | None = None
        self.decoder_thread: threading.Thread | None = None
        self.pcm_queue: queue.Queue | None = None
        self.current_path: Path | None = None
        self.device_id: int | None = None
        self.device_name: str | None = preferred_dac.strip() or None
        self.volume: float = 1.0
        self.paused = False
        self.rms = 0.0
        self.cur_frame = 0
        self.total_frames = 0
        self.samplerate = 44100
        self.seek_gen = 0
        self.pending_seek_sec = 0.0
        self.seek_evt = threading.Event()
        self.fft_n = 1024
        self.hann = np.hanning(self.fft_n).astype(np.float32)
        self.fft_buf = np.zeros(self.fft_n, dtype=np.float32)
        self._fft_sr = 0
        self._b_mask = None
        self._m_mask = None
        self._t_mask = None
        self.live_mode = False
        self.live_playing = False
        self.live_pos = 0.0
        self.live_dur = 0.0
        self.live_pos_ts = 0.0
        self.pinned_player: str | None = None
        self.shutdown_flag = False
        self.lock = threading.Lock()
        self._art_cache: dict[str, str] = {}
        try:
            import sounddevice as sd
            import soundfile as sf
            self.sd = sd
            self.sf = sf
        except Exception:
            self.sd = None
            self.sf = None
        threading.Thread(target=self._level_loop, daemon=True).start()
        threading.Thread(target=self._mpris_loop, daemon=True).start()

    def _norm(self, name: str) -> str:
        return " ".join(re.sub(r"[(]\s*\d+\s*-\s*", "(", name or "").lower().split())

    def _list_devs(self) -> list[dict]:
        if self.sd is None:
            return []
        out = []
        try:
            default_out = self.sd.default.device[1]
            for idx, dev in enumerate(self.sd.query_devices()):
                if dev.get("max_output_channels", 0) <= 0:
                    continue
                out.append({
                    "id": int(idx),
                    "name": str(dev.get("name", f"Device {idx}")),
                    "sr": int(dev.get("default_samplerate", 48000)),
                    "is_default": idx == default_out,
                })
        except Exception:
            pass
        return out

    def _emit_devices(self):
        devs = self._list_devs()
        if self.device_name:
            norm = self._norm(self.device_name)
            matched = next((d["id"] for d in devs if d["name"] == self.device_name or self._norm(d["name"]) == norm), None)
            self.device_id = matched
        self.on_event({
            "event": "devices",
            "devices": devs,
            "selected": self.device_id,
            "preferred": self.device_name or "",
        })

    def _ensure_fft_masks(self, sr: int):
        if self._fft_sr == sr and self._b_mask is not None:
            return
        freqs = np.fft.rfftfreq(self.fft_n, d=1.0 / max(sr, 8000))
        self._b_mask = (freqs >= 20.0) & (freqs < 250.0)
        self._m_mask = (freqs >= 250.0) & (freqs < 2500.0)
        self._t_mask = (freqs >= 2500.0) & (freqs <= min(18000.0, sr * 0.48))
        self._fft_sr = sr

    def _level_loop(self):
        while not self.shutdown_flag:
            if self.stream is not None and not self.paused:
                time.sleep(0.033)
                self._ensure_fft_masks(self.samplerate)
                mag = np.abs(np.fft.rfft(self.fft_buf.copy() * self.hann)) / (self.fft_n * 0.5)
                bass = float(np.sqrt(np.mean(mag[self._b_mask] ** 2))) if np.any(self._b_mask) else 0.0
                mid = float(np.sqrt(np.mean(mag[self._m_mask] ** 2))) if np.any(self._m_mask) else 0.0
                treble = float(np.sqrt(np.mean(mag[self._t_mask] ** 2))) if np.any(self._t_mask) else 0.0
                sr = max(self.samplerate, 1)
                self.on_event({
                    "event": "level",
                    "rms": round(float(self.rms), 4),
                    "bass": round(min(1.0, bass * 5.2), 4),
                    "mid": round(min(1.0, mid * 8.5), 4),
                    "treble": round(min(1.0, treble * 15.0), 4),
                    "pos": round(self.cur_frame / sr, 3),
                    "dur": round(self.total_frames / sr, 2),
                })
            elif self.live_mode and self.live_playing and self.live_dur > 0.0:
                time.sleep(0.12)
                est = self.live_pos + max(0.0, time.monotonic() - self.live_pos_ts)
                est = min(self.live_dur, est)
                self.on_event({
                    "event": "level",
                    "rms": 0.25,
                    "bass": 0.30,
                    "mid": 0.25,
                    "treble": 0.20,
                    "pos": round(est, 3),
                    "dur": round(self.live_dur, 2),
                })
            else:
                time.sleep(0.15)

    def _fetch_art_b64(self, url: str) -> str | None:
        if not url:
            return None
        if url in self._art_cache:
            return self._art_cache[url]
        try:
            if url.startswith("file://"):
                p = Path(urllib.parse.unquote(urllib.parse.urlparse(url).path))
                if p.exists():
                    b64 = base64.b64encode(p.read_bytes()).decode("ascii")
                    self._art_cache[url] = b64
                    return b64
            elif url.startswith("http://") or url.startswith("https://"):
                req = urllib.request.Request(url, headers={"User-Agent": "void-player"})
                with urllib.request.urlopen(req, timeout=3) as resp:
                    raw = resp.read(5 * 1024 * 1024)
                    if raw:
                        b64 = base64.b64encode(raw).decode("ascii")
                        self._art_cache[url] = b64
                        return b64
        except Exception:
            pass
        return None

    def _pctl_prefix(self) -> list[str]:
        if self.pinned_player:
            return ["playerctl", "-p", self.pinned_player]
        return ["playerctl"]

    def _mpris_loop(self):
        has_pctl = (not self.is_macos) and (shutil.which("playerctl") is not None)
        last_key = None
        last_state = None
        while not self.shutdown_flag:
            if not self.live_mode:
                self.live_playing = False
                time.sleep(0.35)
                continue
            if not self.is_macos and not has_pctl:
                if last_state != "err":
                    last_state = "err"
                    self.on_event({"event": "live_error", "message": "install playerctl for MPRIS"})
                time.sleep(1.0)
                continue
            try:
                if has_pctl:
                    plist = subprocess.run(["playerctl", "-l"], capture_output=True, text=True, timeout=1.0)
                    scount = len([x for x in plist.stdout.splitlines() if x.strip()]) if plist.returncode == 0 else 1
                    fmt = "{{status}}\t{{playerName}}\t{{title}}\t{{artist}}\t{{album}}\t{{mpris:artUrl}}\t{{mpris:length}}\t{{position}}"
                    res = subprocess.run([*self._pctl_prefix(), "metadata", "--format", fmt], capture_output=True, text=True, timeout=1.5)
                    if res.returncode != 0 or not res.stdout.strip():
                        self.pinned_player = None
                        self.live_playing = False
                        if last_key is not None or last_state != "empty":
                            last_key = None
                            last_state = "empty"
                            self.on_event({"event": "live_empty"})
                        time.sleep(0.55)
                        continue
                    parts = (res.stdout.strip().split("\t") + [""] * 8)[:8]
                    st_raw, src, title, artist, album, art_url, len_us, pos_us = parts
                    state = "playing" if st_raw.lower() == "playing" else ("paused" if st_raw.lower() == "paused" else "stopped")
                    self.live_playing = state == "playing"
                    try:
                        self.live_dur = float(len_us) / 1_000_000.0 if len_us else 0.0
                    except Exception:
                        self.live_dur = 0.0
                    try:
                        self.live_pos = float(pos_us) / 1_000_000.0 if pos_us else 0.0
                        self.live_pos_ts = time.monotonic()
                    except Exception:
                        pass
                    key = (src, title, artist, album)
                    if key != last_key or state != last_state:
                        payload = {
                            "event": "live_track",
                            "title": title or "Unknown Track",
                            "artist": artist or src,
                            "album": album,
                            "source": (src or "MPRIS").capitalize(),
                            "sessions": max(1, scount),
                            "state": state,
                            "pos": round(self.live_pos, 3),
                            "dur": round(self.live_dur, 2),
                        }
                        if key != last_key:
                            b64 = self._fetch_art_b64(art_url)
                            if b64:
                                payload["cover_b64"] = b64
                        self.on_event(payload)
                        last_key = key
                        last_state = state
                elif self.is_macos:
                    script = "tell application \"Spotify\" to if it is running then return (player state as string) & tab & name of current track & tab & artist of current track & tab & artwork url of current track & tab & (duration of current track as string) & tab & (player position as string)"
                    res = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=1.5)
                    if res.returncode == 0 and res.stdout.strip():
                        parts = (res.stdout.strip().split("\t") + [""] * 6)[:6]
                        st_raw, title, artist, art_url, dur_ms, pos_s = parts
                        state = "playing" if st_raw.lower() == "playing" else "paused"
                        self.live_playing = state == "playing"
                        try:
                            self.live_dur = float(dur_ms) / 1000.0 if dur_ms else 0.0
                            self.live_pos = float(pos_s) if pos_s else 0.0
                            self.live_pos_ts = time.monotonic()
                        except Exception:
                            pass
                        key = ("spotify", title, artist)
                        if key != last_key or state != last_state:
                            payload = {
                                "event": "live_track",
                                "title": title or "Unknown Track",
                                "artist": artist or "Spotify",
                                "album": "",
                                "source": "Spotify",
                                "sessions": 1,
                                "state": state,
                                "pos": round(self.live_pos, 3),
                                "dur": round(self.live_dur, 2),
                            }
                            if key != last_key:
                                b64 = self._fetch_art_b64(art_url)
                                if b64:
                                    payload["cover_b64"] = b64
                            self.on_event(payload)
                            last_key = key
                            last_state = state
            except Exception:
                pass
            time.sleep(0.45)

    def set_volume(self, volume: float):
        self.volume = float(max(0.0, min(1.0, volume)))

    def list_devices(self):
        def _refresh():
            was_active = self.stream is not None and self.current_path is not None
            resume_p = self.current_path
            resume_f = self.cur_frame
            was_p = self.paused
            if was_active:
                self.stop()
            if self.sd is not None:
                try:
                    self.sd._terminate()
                    time.sleep(0.05)
                    self.sd._initialize()
                except Exception:
                    pass
            self._emit_devices()
            if was_active and resume_p:
                self.play(resume_p, start_frame=resume_f, start_paused=was_p)
        threading.Thread(target=_refresh, daemon=True).start()

    def set_preferred(self, name: str | None):
        self.device_name = (name or "").strip() or None
        if self.device_name is None:
            self.device_id = None
        self._emit_devices()

    def set_device(self, device_id: int | None, device_name: str | None = None):
        if device_id is None:
            self.device_id = None
            self.device_name = None
        else:
            self.device_id = int(device_id)
            self.device_name = device_name
        self._emit_devices()
        if self.stream is not None and self.current_path:
            self.play(self.current_path, start_frame=self.cur_frame, start_paused=self.paused)

    def play(self, track_path: Path, start_frame: int = 0, start_paused: bool = False):
        if self.sd is None or self.sf is None:
            self.on_event({"event": "error", "message": "install libportaudio2, sounddevice, soundfile"})
            return
        self.live_mode = False
        self.live_playing = False
        self.stop()
        try:
            audio_file = self.sf.SoundFile(str(track_path), "r")
            total_frames = int(len(audio_file))
            if start_frame > 0 and total_frames > 0:
                audio_file.seek(min(start_frame, max(0, total_frames - 1)))
        except Exception as exc:
            self.on_event({"event": "error", "message": str(exc)})
            return

        sr = int(audio_file.samplerate)
        channels = int(audio_file.channels)
        self.current_path = track_path
        self.samplerate = sr
        self.total_frames = total_frames
        self.cur_frame = start_frame
        self.seek_gen += 1
        base_gen = self.seek_gen
        self.pending_seek_sec = 0.0
        self.seek_evt.clear()

        stop_evt = threading.Event()
        decode_done = threading.Event()
        pcm_queue: queue.Queue = queue.Queue(maxsize=12)
        state = {"carry": None, "carry_gen": base_gen, "eof": False}
        decode_err = {"msg": ""}

        def decoder_loop():
            cur_gen = base_gen
            try:
                while not stop_evt.is_set():
                    if self.seek_evt.is_set():
                        self.seek_evt.clear()
                        delta = self.pending_seek_sec
                        self.pending_seek_sec = 0.0
                        target = int(self.cur_frame + delta * sr)
                        if total_frames > 0:
                            target = max(0, min(max(0, total_frames - 1), target))
                        else:
                            target = max(0, target)
                        try:
                            audio_file.seek(target)
                            self.cur_frame = target
                        except Exception:
                            pass
                        cur_gen += 1
                        self.seek_gen = cur_gen
                        while True:
                            try:
                                pcm_queue.get_nowait()
                            except queue.Empty:
                                break
                    data = audio_file.read(16384, dtype="float32", always_2d=True)
                    if len(data) == 0:
                        while not stop_evt.is_set():
                            try:
                                pcm_queue.put((cur_gen, None), timeout=0.1)
                                break
                            except queue.Full:
                                continue
                        break
                    while not stop_evt.is_set():
                        if self.seek_evt.is_set():
                            break
                        try:
                            pcm_queue.put((cur_gen, data), timeout=0.1)
                            break
                        except queue.Full:
                            continue
            except Exception as exc:
                decode_err["msg"] = str(exc)
            finally:
                decode_done.set()
                try:
                    audio_file.close()
                except Exception:
                    pass

        dec_thread = threading.Thread(target=decoder_loop, daemon=True)
        dec_thread.start()

        wait_until = time.monotonic() + 0.4
        while pcm_queue.qsize() < 2 and not decode_done.is_set() and time.monotonic() < wait_until:
            time.sleep(0.01)

        if decode_err["msg"]:
            stop_evt.set()
            self.on_event({"event": "error", "message": decode_err["msg"]})
            return

        def callback(outdata, frames, time_info, status):
            if self.paused or stop_evt.is_set():
                outdata.fill(0)
                self.rms = 0.0
                return
            block = np.zeros((frames, channels), dtype=np.float32)
            filled = 0
            cur_sgen = self.seek_gen
            if state["carry_gen"] != cur_sgen:
                state["carry"] = None
                state["carry_gen"] = cur_sgen
                state["eof"] = False
            while filled < frames:
                if state["carry"] is None:
                    try:
                        g, chunk = pcm_queue.get_nowait()
                    except queue.Empty:
                        break
                    if g != self.seek_gen:
                        continue
                    if chunk is None:
                        state["eof"] = True
                        break
                    state["carry"] = chunk
                    state["carry_gen"] = g
                c = state["carry"]
                take = min(frames - filled, len(c))
                block[filled : filled + take] = c[:take]
                filled += take
                if take < len(c):
                    state["carry"] = c[take:]
                else:
                    state["carry"] = None
            if filled > 0:
                mono = block[:filled].mean(axis=1) if channels > 1 else block[:filled, 0]
                self.rms = float(np.sqrt(np.mean(mono * mono)))
                n = len(mono)
                if n >= self.fft_n:
                    self.fft_buf[:] = mono[-self.fft_n:]
                else:
                    self.fft_buf[:-n] = self.fft_buf[n:]
                    self.fft_buf[-n:] = mono
                self.cur_frame += filled
            else:
                self.rms = 0.0
            vol = self.volume
            if vol < 0.999 and filled > 0:
                block[:filled] *= vol
            outdata[:] = block
            if state["eof"] and filled < frames:
                raise self.sd.CallbackStop()

        def on_finished():
            if not stop_evt.is_set() and state["eof"]:
                self.rms = 0.0
                self.on_event({"event": "finished"})

        try:
            stream = self.sd.OutputStream(
                device=self.device_id,
                samplerate=sr,
                channels=channels,
                dtype="float32",
                latency="high",
                blocksize=2048,
                callback=callback,
                finished_callback=on_finished,
            )
            with self.lock:
                self.stop_evt = stop_evt
                self.pcm_queue = pcm_queue
                self.decoder_thread = dec_thread
                self.stream = stream
                self.paused = start_paused
                self.stream.start()
            self.on_event({
                "event": "paused" if start_paused else "playing",
                "mode": self.platform_label,
                "samplerate": sr,
                "dur": round(total_frames / max(sr, 1), 2),
            })
        except Exception as exc:
            stop_evt.set()
            self.on_event({"event": "error", "message": str(exc)})

    def toggle_pause(self):
        with self.lock:
            if self.stream is not None:
                self.paused = not self.paused
                if self.paused:
                    self.rms = 0.0
                self.on_event({"event": "paused" if self.paused else "resumed"})

    def stop(self):
        with self.lock:
            old_stream = self.stream
            self.stream = None
            old_evt = self.stop_evt
            self.stop_evt = None
            old_q = self.pcm_queue
            self.pcm_queue = None
            old_thread = self.decoder_thread
            self.decoder_thread = None
            self.paused = False
            self.rms = 0.0
            self.cur_frame = 0
            self.total_frames = 0
            self.pending_seek_sec = 0.0
            self.seek_evt.clear()
            self.fft_buf.fill(0.0)
        if old_evt is not None:
            old_evt.set()
        if old_stream is not None:
            try:
                old_stream.stop()
                old_stream.close()
            except Exception:
                pass
        if old_q is not None:
            while True:
                try:
                    old_q.get_nowait()
                except queue.Empty:
                    break
        if old_thread is not None and old_thread.is_alive():
            old_thread.join(timeout=0.5)

    def seek(self, delta_sec: float):
        if self.stream is not None:
            self.pending_seek_sec += float(delta_sec)
            self.seek_evt.set()

    def set_live(self, enabled: bool):
        if enabled:
            self.stop()
        self.live_mode = enabled

    def media_toggle(self):
        if self.is_macos:
            subprocess.Popen(["osascript", "-e", "tell application \"Spotify\" to playpause"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif shutil.which("playerctl"):
            subprocess.Popen([*self._pctl_prefix(), "play-pause"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def media_next(self):
        if self.is_macos:
            subprocess.Popen(["osascript", "-e", "tell application \"Spotify\" to next track"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif shutil.which("playerctl"):
            subprocess.Popen([*self._pctl_prefix(), "next"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def media_prev(self):
        if self.is_macos:
            subprocess.Popen(["osascript", "-e", "tell application \"Spotify\" to previous track"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif shutil.which("playerctl"):
            subprocess.Popen([*self._pctl_prefix(), "previous"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def media_seek(self, delta_sec: float):
        if not self.is_macos and shutil.which("playerctl"):
            arg = f"{abs(delta_sec):.1f}+" if delta_sec >= 0 else f"{abs(delta_sec):.1f}-"
            subprocess.Popen([*self._pctl_prefix(), "position", arg], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def media_cycle_session(self):
        if not self.is_macos and shutil.which("playerctl"):
            try:
                res = subprocess.run(["playerctl", "-l"], capture_output=True, text=True, timeout=1.0)
                players = [p.strip() for p in res.stdout.splitlines() if p.strip()]
                if len(players) > 1:
                    idx = players.index(self.pinned_player) if self.pinned_player in players else -1
                    self.pinned_player = players[(idx + 1) % len(players)]
            except Exception:
                pass

    def shutdown(self):
        self.shutdown_flag = True
        self.stop()


def create_backend(on_event: Callable[[dict], None], preferred_dac: str = ""):
    plat = detect_platform()
    if plat == "wsl":
        return WSLBridgeBackend(on_event, preferred_dac=preferred_dac)
    if plat == "windows":
        return NativeWindowsBackend(on_event, preferred_dac=preferred_dac)
    return NativeUnixBackend(on_event, preferred_dac=preferred_dac, is_macos=(plat == "macos"))
