import asyncio
import base64
import datetime
import hashlib
import json
import queue
import re
import sys
import threading
import time
import numpy as np
import sounddevice as sd
import soundfile as sf

try:
    from winrt.windows.media.control import (
        GlobalSystemMediaTransportControlsSessionManager as MediaManager,
        GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
    )
    from winrt.windows.storage.streams import Buffer, InputStreamOptions
    HAS_WINRT = True
except Exception:
    HAS_WINRT = False

FFT_N = 1024
DECODE_CHUNK = 16384
HANN_WIN = np.hanning(FFT_N).astype(np.float32)

MUSIC_APP_HINTS = ("feishin", "spotify", "mpv", "apple", "tidal", "foobar", "musicbee", "vlc", "aimp")


def _normalize_dev_name(name: str) -> str:
    cleaned = re.sub(r"[(]\s*\d+\s*-\s*", "(", name or "")
    return " ".join(cleaned.lower().split())


def _match_device(devs: list[dict], target_name: str | None) -> tuple[int | None, str | None]:
    if not target_name:
        return None, None
    for d in devs:
        if d["name"] == target_name:
            return d["id"], d["name"]
    norm = _normalize_dev_name(target_name)
    for d in devs:
        if _normalize_dev_name(d["name"]) == norm:
            return d["id"], d["name"]
    low = target_name.lower()
    for d in devs:
        if low in d["name"].lower() or d["name"].lower() in low:
            return d["id"], d["name"]
    return None, None


def _create_peak_meter():
    try:
        from ctypes import POINTER, cast
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioMeterInformation
        speakers = AudioUtilities.GetSpeakers()
        dev = getattr(speakers, "_dev", speakers)
        iface = dev.Activate(IAudioMeterInformation._iid_, CLSCTX_ALL, None)
        return cast(iface, POINTER(IAudioMeterInformation))
    except Exception:
        pass
    try:
        from ctypes import POINTER, cast
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioMeterInformation
        enum = AudioUtilities.GetDeviceEnumerator()
        dev = enum.GetDefaultAudioEndpoint(0, 1)
        iface = dev.Activate(IAudioMeterInformation._iid_, CLSCTX_ALL, None)
        return cast(iface, POINTER(IAudioMeterInformation))
    except Exception:
        return None


def _friendly_source(app_id: str) -> str:
    low = (app_id or "").lower()
    mapping = [
        ("feishin", "Feishin"),
        ("mpv", "mpv"),
        ("spotify", "Spotify"),
        ("apple", "Apple Music"),
        ("tidal", "Tidal"),
        ("foobar", "foobar2000"),
        ("musicbee", "MusicBee"),
        ("vlc", "VLC"),
        ("brave", "Brave"),
        ("zen", "Zen"),
        ("opera", "Opera"),
        ("chrome", "Chrome"),
        ("edge", "Edge"),
        ("firefox", "Firefox"),
    ]
    for needle, label in mapping:
        if needle in low:
            return label
    clean = (app_id or "").split("!")[0].split(".")[-1]
    clean = re.sub(r"\.exe$", "", clean, flags=re.IGNORECASE)
    return clean[:14] if clean else "Windows"


def _td_to_sec(val) -> float:
    if val is None:
        return 0.0
    fn = getattr(val, "total_seconds", None)
    if callable(fn):
        try:
            return max(0.0, float(fn()))
        except Exception:
            return 0.0
    dur = getattr(val, "duration", None)
    if isinstance(dur, (int, float)):
        return max(0.0, float(dur) / 10_000_000.0)
    return 0.0


def _dt_to_age_sec(val) -> float | None:
    if val is None:
        return None
    try:
        if isinstance(val, datetime.datetime):
            now = datetime.datetime.now(datetime.timezone.utc)
            dt = val if val.tzinfo is not None else val.replace(tzinfo=datetime.timezone.utc)
            age = (now - dt).total_seconds()
            if -5.0 <= age <= 36000.0:
                return max(0.0, age)
    except Exception:
        pass
    return None


def _get_wasapi_info():
    try:
        apis = sd.query_hostapis()
        for idx, api in enumerate(apis):
            if "wasapi" in api.get("name", "").lower():
                default_out = api.get("default_output_device", -1)
                return idx, (int(default_out) if default_out is not None and default_out >= 0 else None)
    except Exception:
        pass
    return None, None


def _list_output_devices():
    wasapi_idx, default_out = _get_wasapi_info()
    out = []
    try:
        devs = sd.query_devices()
        for idx, dev in enumerate(devs):
            if dev.get("max_output_channels", 0) <= 0:
                continue
            if wasapi_idx is not None and dev.get("hostapi") != wasapi_idx:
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


async def _read_thumbnail_b64(thumb_ref) -> str | None:
    if thumb_ref is None:
        return None
    stream = None
    try:
        stream = await thumb_ref.open_read_async()
        chunks = bytearray()
        buf = Buffer(65536)
        while True:
            out = await stream.read_async(buf, 65536, InputStreamOptions.NONE)
            if out is None or out.length == 0:
                break
            raw = bytes(out)
            if not raw:
                break
            chunks.extend(raw)
            if len(chunks) > 5 * 1024 * 1024:
                break
        if chunks:
            return base64.b64encode(bytes(chunks)).decode("ascii")
    except Exception:
        return None
    finally:
        if stream is not None:
            try:
                stream.close()
            except Exception:
                pass
    return None


class AudioEngine:
    def __init__(self, emit_cb=None):
        self._emit_cb = emit_cb
        self.stream = None
        self.stop_evt: threading.Event | None = None
        self.decoder_thread: threading.Thread | None = None
        self.pcm_queue: queue.Queue | None = None
        self.current_path: str | None = None
        self.device_id: int | None = None
        self.device_name: str | None = None
        self.volume: float = 1.0
        self.paused = False
        self.rms = 0.0
        self.cur_frame = 0
        self.total_frames = 0
        self.samplerate = 44100
        self.seek_gen = 0
        self.pending_seek_sec = 0.0
        self.seek_evt = threading.Event()
        self.fft_buf = np.zeros(FFT_N, dtype=np.float32)
        self._fft_sr = 0
        self._b_mask = None
        self._m_mask = None
        self._t_mask = None
        self._meter_reset = False
        self.live_mode = False
        self.live_playing = False
        self.live_pos = 0.0
        self.live_dur = 0.0
        self.live_pos_ts = 0.0
        self.pinned_app_id: str | None = None
        self.reset_smtc = False
        self.shutdown_flag = False
        self.smtc_loop = None
        self.smtc_manager = None
        self.current_session = None
        self.lock = threading.Lock()
        self.emit_lock = threading.Lock()
        threading.Thread(target=self._level_loop, daemon=True).start()
        threading.Thread(target=self._smtc_thread_main, daemon=True).start()
        self.emit_devices()

    def _emit(self, payload: dict):
        if self._emit_cb is not None:
            try:
                self._emit_cb(payload)
            except Exception:
                pass
            return
        with self.emit_lock:
            print(json.dumps(payload), flush=True)

    def _reinit_portaudio(self):
        try:
            sd._terminate()
        except Exception:
            pass
        time.sleep(0.05)
        try:
            sd._initialize()
        except Exception:
            pass
        self._meter_reset = True

    def emit_devices(self):
        devs = _list_output_devices()
        if self.device_name:
            matched_id, _ = _match_device(devs, self.device_name)
            self.device_id = matched_id
        self._emit({
            "event": "devices",
            "devices": devs,
            "selected": self.device_id,
            "preferred": self.device_name or "",
        })

    def set_preferred(self, name: str | None):
        self.device_name = (name or "").strip() or None
        if self.device_name is None:
            self.device_id = None
        self.emit_devices()

    def set_volume(self, volume: float):
        self.volume = float(max(0.0, min(1.0, volume)))

    def refresh_devices(self):
        was_active = self.stream is not None and self.current_path is not None
        resume_path = self.current_path
        resume_frame = self.cur_frame
        was_paused = self.paused

        if was_active:
            self.stop()
        self._reinit_portaudio()
        self.emit_devices()

        if was_active and resume_path:
            self.play(resume_path, start_frame=resume_frame, start_paused=was_paused)

    def _ensure_fft_masks(self, sr: int):
        if self._fft_sr == sr and self._b_mask is not None:
            return
        freqs = np.fft.rfftfreq(FFT_N, d=1.0 / max(sr, 8000))
        self._b_mask = (freqs >= 20.0) & (freqs < 250.0)
        self._m_mask = (freqs >= 250.0) & (freqs < 2500.0)
        self._t_mask = (freqs >= 2500.0) & (freqs <= min(18000.0, sr * 0.48))
        self._fft_sr = sr

    def _compute_bands(self):
        self._ensure_fft_masks(self.samplerate)
        snap = self.fft_buf.copy()
        mag = np.abs(np.fft.rfft(snap * HANN_WIN)) / (FFT_N * 0.5)
        bass = float(np.sqrt(np.mean(mag[self._b_mask] ** 2))) if np.any(self._b_mask) else 0.0
        mid = float(np.sqrt(np.mean(mag[self._m_mask] ** 2))) if np.any(self._m_mask) else 0.0
        treble = float(np.sqrt(np.mean(mag[self._t_mask] ** 2))) if np.any(self._t_mask) else 0.0
        return (
            round(min(1.0, bass * 5.2), 4),
            round(min(1.0, mid * 8.5), 4),
            round(min(1.0, treble * 15.0), 4),
        )

    def _current_live_pos(self) -> float:
        est = self.live_pos
        if self.live_playing and self.live_pos_ts > 0.0:
            est += max(0.0, time.monotonic() - self.live_pos_ts)
        if self.live_dur > 0.0:
            est = min(self.live_dur, est)
        return max(0.0, est)

    def _level_loop(self):
        try:
            import comtypes
            comtypes.CoInitialize()
        except Exception:
            pass
        meter = None
        prev_val = 0.0
        while not self.shutdown_flag:
            if self.stream is not None and not self.paused:
                time.sleep(0.033)
                bass, mid, treble = self._compute_bands()
                sr = max(self.samplerate, 1)
                self._emit({
                    "event": "level",
                    "rms": round(float(self.rms), 4),
                    "bass": bass,
                    "mid": mid,
                    "treble": treble,
                    "pos": round(self.cur_frame / sr, 3),
                    "dur": round(self.total_frames / sr, 2),
                })
            elif self.live_mode and self.live_playing:
                time.sleep(0.033)
                if meter is None or self._meter_reset:
                    self._meter_reset = False
                    meter = _create_peak_meter()
                val = 0.0
                if meter is not None:
                    try:
                        val = float(meter.GetPeakValue())
                    except Exception:
                        meter = None
                        val = 0.0
                delta = max(0.0, val - prev_val)
                prev_val = val * 0.7 + prev_val * 0.3
                self._emit({
                    "event": "level",
                    "rms": round(min(val * 0.72, 1.0), 4),
                    "bass": round(min(1.0, val * 0.85 + delta * 1.4), 4),
                    "mid": round(min(1.0, val * 0.68), 4),
                    "treble": round(min(1.0, val * 0.55 + delta * 1.8), 4),
                    "pos": round(self._current_live_pos(), 3),
                    "dur": round(self.live_dur, 2),
                })
            else:
                time.sleep(0.15)

    def _pick_session(self, manager):
        sessions = []
        try:
            sessions = list(manager.get_sessions())
        except Exception:
            pass
        if not sessions:
            try:
                cur = manager.get_current_session()
                return cur, (1 if cur else 0)
            except Exception:
                return None, 0

        count = len(sessions)
        if self.pinned_app_id:
            for s in sessions:
                if (s.source_app_user_model_id or "") == self.pinned_app_id:
                    return s, count
            self.pinned_app_id = None

        playing = []
        for s in sessions:
            try:
                if s.get_playback_info().playback_status == PlaybackStatus.PLAYING:
                    playing.append(s)
            except Exception:
                pass

        if playing:
            for s in playing:
                low = (s.source_app_user_model_id or "").lower()
                if any(h in low for h in MUSIC_APP_HINTS):
                    return s, count
            return playing[0], count

        for s in sessions:
            low = (s.source_app_user_model_id or "").lower()
            if any(h in low for h in MUSIC_APP_HINTS):
                return s, count

        try:
            cur = manager.get_current_session()
            return (cur or sessions[0]), count
        except Exception:
            return sessions[0], count

    def _smtc_thread_main(self):
        loop = asyncio.new_event_loop()
        self.smtc_loop = loop
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._smtc_watch())
        except Exception:
            pass

    async def _smtc_watch(self):
        if not HAS_WINRT:
            while not self.shutdown_flag:
                if self.live_mode and self.reset_smtc:
                    self.reset_smtc = False
                    self._emit({"event": "live_error", "message": "winrt media packages missing"})
                await asyncio.sleep(0.4)
            return

        manager = await MediaManager.request_async()
        self.smtc_manager = manager
        last_key = None
        last_state = None
        last_tl_sig = None
        last_thumb_hash = ""
        retry_at = 0.0

        while not self.shutdown_flag:
            if not self.live_mode:
                self.live_playing = False
                await asyncio.sleep(0.35)
                continue

            if self.reset_smtc:
                self.reset_smtc = False
                last_key = None
                last_state = None
                last_tl_sig = None
                last_thumb_hash = ""
                retry_at = 0.0

            try:
                session, scount = self._pick_session(manager)
                self.current_session = session
                if session is None:
                    self.live_playing = False
                    self.live_pos = 0.0
                    self.live_dur = 0.0
                    last_tl_sig = None
                    if last_key is not None or last_state != "empty":
                        last_key = None
                        last_state = "empty"
                        self._emit({"event": "live_empty"})
                    await asyncio.sleep(0.45)
                    continue

                app_id = session.source_app_user_model_id or ""
                pb = session.get_playback_info()
                status = pb.playback_status
                if status == PlaybackStatus.PLAYING:
                    state = "playing"
                elif status == PlaybackStatus.PAUSED:
                    state = "paused"
                else:
                    state = "stopped"
                self.live_playing = state == "playing"

                info = await session.try_get_media_properties_async()
                title = (info.title or "").strip() if info else ""
                artist = (info.artist or "").strip() if info else ""
                album = (info.album_title or "").strip() if info else ""

                if not title and not artist:
                    await asyncio.sleep(0.25)
                    continue

                key = (app_id, title, artist, album)
                if key != last_key:
                    last_tl_sig = None

                try:
                    tl = session.get_timeline_properties()
                    if tl is not None:
                        raw_pos = _td_to_sec(getattr(tl, "position", None))
                        raw_dur = _td_to_sec(getattr(tl, "end_time", None))
                        raw_upd = getattr(tl, "last_updated_time", None)
                        tl_sig = (round(raw_pos, 3), round(raw_dur, 3), str(raw_upd), state)
                        if tl_sig != last_tl_sig:
                            last_tl_sig = tl_sig
                            age = _dt_to_age_sec(raw_upd)
                            est = (raw_pos + age) if (state == "playing" and age is not None) else raw_pos
                            if raw_dur > 0.0:
                                est = min(raw_dur, est)
                            self.live_pos = max(0.0, est)
                            self.live_dur = raw_dur
                            self.live_pos_ts = time.monotonic()
                except Exception:
                    pass

                cur_pos = self._current_live_pos()

                if key != last_key:
                    await asyncio.sleep(0.16)
                    info2 = await session.try_get_media_properties_async()
                    cover_b64 = await _read_thumbnail_b64(info2.thumbnail if info2 else None)
                    t_hash = hashlib.md5(cover_b64.encode("ascii")).hexdigest() if cover_b64 else ""
                    payload = {
                        "event": "live_track",
                        "title": title or "Unknown Track",
                        "artist": artist or _friendly_source(app_id),
                        "album": album,
                        "source": _friendly_source(app_id),
                        "sessions": scount,
                        "state": state,
                        "pos": round(self._current_live_pos(), 3),
                        "dur": round(self.live_dur, 2),
                    }
                    if cover_b64:
                        payload["cover_b64"] = cover_b64
                    self._emit(payload)
                    if not cover_b64 or (last_thumb_hash and t_hash == last_thumb_hash):
                        retry_at = time.monotonic() + 0.9
                    else:
                        retry_at = 0.0
                    last_key = key
                    last_state = state
                    if t_hash:
                        last_thumb_hash = t_hash
                elif retry_at > 0.0 and time.monotonic() >= retry_at:
                    retry_at = 0.0
                    cover_b64 = await _read_thumbnail_b64(info.thumbnail if info else None)
                    t_hash = hashlib.md5(cover_b64.encode("ascii")).hexdigest() if cover_b64 else ""
                    if cover_b64 and t_hash != last_thumb_hash:
                        last_thumb_hash = t_hash
                        self._emit({
                            "event": "live_track",
                            "title": title or "Unknown Track",
                            "artist": artist or _friendly_source(app_id),
                            "album": album,
                            "source": _friendly_source(app_id),
                            "sessions": scount,
                            "state": state,
                            "pos": round(cur_pos, 3),
                            "dur": round(self.live_dur, 2),
                            "cover_b64": cover_b64,
                        })
                elif state != last_state:
                    last_state = state
                    self._emit({
                        "event": "live_track",
                        "title": title or "Unknown Track",
                        "artist": artist or _friendly_source(app_id),
                        "album": album,
                        "source": _friendly_source(app_id),
                        "sessions": scount,
                        "state": state,
                        "pos": round(cur_pos, 3),
                        "dur": round(self.live_dur, 2),
                    })
            except Exception:
                pass

            await asyncio.sleep(0.25)

    async def _do_media_cmd(self, action: str, delta: float = 0.0):
        if action == "media_cycle_session":
            if self.smtc_manager is None:
                return
            try:
                sessions = list(self.smtc_manager.get_sessions())
                if len(sessions) <= 1:
                    self.pinned_app_id = None
                    self.reset_smtc = True
                    return
                cur_id = (self.current_session.source_app_user_model_id or "") if self.current_session else ""
                ids = [(s.source_app_user_model_id or "") for s in sessions]
                idx = ids.index(cur_id) if cur_id in ids else -1
                self.pinned_app_id = ids[(idx + 1) % len(ids)]
                self.reset_smtc = True
            except Exception:
                pass
            return

        session = self.current_session
        if session is None:
            return
        try:
            if action == "media_toggle":
                await session.try_toggle_play_pause_async()
            elif action == "media_next":
                await session.try_skip_next_async()
            elif action == "media_prev":
                await session.try_skip_previous_async()
            elif action == "media_seek":
                target = max(0.0, self._current_live_pos() + delta)
                if self.live_dur > 0.0:
                    target = min(self.live_dur, target)
                await session.try_change_playback_position_async(int(target * 10_000_000))
                self.live_pos = target
                self.live_pos_ts = time.monotonic()
        except Exception:
            pass

    def dispatch_media_cmd(self, action: str, delta: float = 0.0):
        if self.smtc_loop is not None:
            asyncio.run_coroutine_threadsafe(self._do_media_cmd(action, delta), self.smtc_loop)

    def set_live(self, enabled: bool):
        if enabled:
            self.stop()
            self.live_mode = True
            self.reset_smtc = True
            self._meter_reset = True
        else:
            self.live_mode = False
            self.live_playing = False

    def set_device(self, device_id, device_name: str | None = None):
        if device_id is None:
            self.device_id = None
            self.device_name = None
        else:
            self.device_id = int(device_id)
            if device_name:
                self.device_name = device_name
            else:
                devs = _list_output_devices()
                self.device_name = next((d["name"] for d in devs if d["id"] == self.device_id), None)
        self.emit_devices()
        if self.stream is not None and self.current_path:
            resume_frame = self.cur_frame
            was_paused = self.paused
            self.play(self.current_path, start_frame=resume_frame, start_paused=was_paused)

    def seek(self, delta_sec: float):
        if self.stream is not None:
            self.pending_seek_sec += float(delta_sec)
            self.seek_evt.set()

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

    def _try_open_stream(self, sr: int, channels: int, make_cb, on_finished, allow_exclusive: bool = True):
        _, default_wasapi = _get_wasapi_info()
        target_dev = self.device_id if self.device_id is not None else default_wasapi

        if allow_exclusive:
            for fmt in ("int32", "int16"):
                try:
                    stream = sd.OutputStream(
                        device=target_dev,
                        samplerate=sr,
                        channels=channels,
                        dtype=fmt,
                        latency="high",
                        callback=make_cb(fmt),
                        finished_callback=on_finished,
                        extra_settings=sd.WasapiSettings(exclusive=True),
                    )
                    return stream, "WASAPI Exclusive", target_dev
                except Exception:
                    continue

        try:
            stream = sd.OutputStream(
                device=target_dev,
                samplerate=sr,
                channels=channels,
                dtype="float32",
                latency="high",
                blocksize=2048,
                callback=make_cb("float32"),
                finished_callback=on_finished,
            )
            return stream, "WASAPI Shared", target_dev
        except Exception:
            pass

        stream = sd.OutputStream(
            samplerate=sr,
            channels=channels,
            dtype="float32",
            latency="high",
            blocksize=2048,
            callback=make_cb("float32"),
            finished_callback=on_finished,
        )
        return stream, "Default Output", None

    def play(self, win_path: str, start_frame: int = 0, start_paused: bool = False):
        self.live_mode = False
        self.live_playing = False
        self.stop()
        if self.device_name and self.device_id is None:
            self._reinit_portaudio()
            self.emit_devices()
        try:
            audio_file = sf.SoundFile(win_path, "r")
            total_frames = int(len(audio_file))
            if start_frame > 0 and total_frames > 0:
                audio_file.seek(min(start_frame, max(0, total_frames - 1)))
        except Exception as exc:
            self._emit({"event": "error", "message": str(exc)})
            return

        sr = int(audio_file.samplerate)
        channels = int(audio_file.channels)
        self.current_path = win_path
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
        state = {"carry": None, "carry_gen": base_gen, "eof": False, "ticks": 0}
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

                    data = audio_file.read(DECODE_CHUNK, dtype="float32", always_2d=True)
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
            err = decode_err["msg"]
            self._emit({"event": "error", "message": f"Decode: {err}"})
            return

        def make_cb(fmt: str):
            def callback(outdata, frames, time_info, status):
                state["ticks"] += 1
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
                    if n >= FFT_N:
                        self.fft_buf[:] = mono[-FFT_N:]
                    else:
                        self.fft_buf[:-n] = self.fft_buf[n:]
                        self.fft_buf[-n:] = mono
                    self.cur_frame += filled
                else:
                    self.rms = 0.0

                vol = self.volume
                if vol < 0.999 and filled > 0:
                    block[:filled] *= vol

                if fmt == "int32":
                    outdata[:] = (np.clip(block, -1.0, 1.0) * 2147483647.0).astype(np.int32)
                elif fmt == "int16":
                    outdata[:] = (np.clip(block, -1.0, 1.0) * 32767.0).astype(np.int16)
                else:
                    outdata[:] = block

                if state["eof"] and filled < frames:
                    raise sd.CallbackStop()
            return callback

        def on_finished():
            if not stop_evt.is_set() and state["eof"]:
                self.rms = 0.0
                self._emit({"event": "finished"})

        try:
            stream, mode, target_dev = self._try_open_stream(sr, channels, make_cb, on_finished, allow_exclusive=True)
        except Exception:
            self._reinit_portaudio()
            self.emit_devices()
            try:
                stream, mode, target_dev = self._try_open_stream(sr, channels, make_cb, on_finished, allow_exclusive=True)
            except Exception as exc:
                stop_evt.set()
                self._emit({"event": "error", "message": str(exc)})
                return

        with self.lock:
            self.stop_evt = stop_evt
            self.pcm_queue = pcm_queue
            self.decoder_thread = dec_thread
            self.stream = stream
            self.paused = start_paused
            self.stream.start()

        if not start_paused and mode == "WASAPI Exclusive":
            deadline = time.monotonic() + 0.55
            while state["ticks"] < 2 and time.monotonic() < deadline and not stop_evt.is_set():
                time.sleep(0.03)
            if state["ticks"] < 2 and not stop_evt.is_set():
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass
                try:
                    stream, mode, target_dev = self._try_open_stream(sr, channels, make_cb, on_finished, allow_exclusive=False)
                    with self.lock:
                        self.stream = stream
                        self.stream.start()
                except Exception as exc:
                    stop_evt.set()
                    self._emit({"event": "error", "message": str(exc)})
                    return

        dev_name = "Default"
        try:
            if target_dev is not None:
                dev_name = str(sd.query_devices(target_dev).get("name", "Default"))
        except Exception:
            pass

        self._emit({
            "event": "paused" if start_paused else "playing",
            "mode": mode,
            "device": dev_name,
            "samplerate": sr,
            "dur": round(total_frames / max(sr, 1), 2),
        })

    def toggle_pause(self):
        with self.lock:
            if self.stream is not None:
                self.paused = not self.paused
                if self.paused:
                    self.rms = 0.0
                self._emit({"event": "paused" if self.paused else "resumed"})

    def shutdown(self):
        self.shutdown_flag = True
        self.stop()


def main():
    engine = AudioEngine()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue

        cmd = msg.get("cmd")
        if cmd == "play":
            engine.play(msg["path"])
        elif cmd == "pause":
            engine.toggle_pause()
        elif cmd == "stop":
            engine.stop()
            engine._emit({"event": "stopped"})
        elif cmd == "seek":
            engine.seek(msg.get("delta", 0.0))
        elif cmd == "set_volume":
            engine.set_volume(float(msg.get("volume", 1.0)))
        elif cmd == "list_devices":
            engine.refresh_devices()
        elif cmd == "set_device":
            engine.set_device(msg.get("device_id"), msg.get("device_name"))
        elif cmd == "set_preferred":
            engine.set_preferred(msg.get("name"))
        elif cmd == "live_on":
            engine.set_live(True)
        elif cmd == "live_off":
            engine.set_live(False)
        elif cmd in ("media_toggle", "media_next", "media_prev", "media_cycle_session"):
            engine.dispatch_media_cmd(cmd)
        elif cmd == "media_seek":
            engine.dispatch_media_cmd("media_seek", float(msg.get("delta", 0.0)))
        elif cmd == "quit":
            engine.shutdown()
            break


if __name__ == "__main__":
    main()
