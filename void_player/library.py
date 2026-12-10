import base64
import os
from dataclasses import dataclass
from pathlib import Path
import mutagen
from mutagen.flac import Picture

SUPPORTED_EXTS = {".flac", ".wav", ".mp3", ".ogg", ".opus", ".aiff", ".aif"}
SKIP_DIRS = {
    ".git", ".venv", "venv", "node_modules", "__pycache__",
    "appdata", "windows", "program files", "program files (x86)",
    "programdata", "$recycle.bin", "system volume information",
    "proc", "sys", "dev", "run",
}


@dataclass
class Track:
    path: Path
    title: str
    artist: str
    album: str
    duration: float
    sample_rate: int
    bit_depth: int
    bitrate: int
    codec: str

    @property
    def quality_badge(self) -> str:
        if self.bit_depth > 0 and self.sample_rate > 0:
            khz = self.sample_rate / 1000
            khz_str = f"{khz:.1f}".rstrip("0").rstrip(".")
            return f"{self.bit_depth}b/{khz_str}k {self.codec}"
        if self.bitrate > 0:
            kbps = max(1, int(round(self.bitrate / 1000)))
            return f"{kbps}k {self.codec}"
        return self.codec

    @property
    def duration_str(self) -> str:
        mins, secs = divmod(max(0, int(self.duration)), 60)
        return f"{mins}:{secs:02d}"


def extract_cover_bytes(file_path: Path) -> bytes | None:
    try:
        audio = mutagen.File(file_path)
        if audio is not None:
            pics = getattr(audio, "pictures", None)
            if pics:
                return pics[0].data
            tags = getattr(audio, "tags", None)
            if tags is not None:
                for key in list(tags.keys()):
                    if str(key).startswith("APIC"):
                        frame = tags[key]
                        data = getattr(frame, "data", None)
                        if data:
                            return bytes(data)
                if "metadata_block_picture" in tags:
                    raw_list = tags["metadata_block_picture"]
                    if raw_list:
                        pic = Picture(base64.b64decode(raw_list[0]))
                        if pic.data:
                            return bytes(pic.data)
    except Exception:
        pass
    for name in ("cover.jpg", "cover.png", "folder.jpg", "folder.png", "front.jpg", "front.png"):
        candidate = file_path.parent / name
        if candidate.exists():
            try:
                return candidate.read_bytes()
            except Exception:
                pass
    return None


def _first_tag(tags, key: str, default: str) -> str:
    if not tags:
        return default
    val = tags.get(key)
    if not val:
        return default
    if isinstance(val, (list, tuple)):
        return str(val[0]).strip() or default
    return str(val).strip() or default


def scan_library(folder: Path, max_tracks: int = 5000) -> list[Track]:
    tracks: list[Track] = []
    if not folder.exists() or not folder.is_dir():
        return tracks

    files: list[Path] = []
    try:
        for root, dirs, filenames in os.walk(folder, onerror=lambda _e: None):
            dirs[:] = sorted(
                d for d in dirs
                if not d.startswith(".") and d.lower() not in SKIP_DIRS
            )
            for fn in sorted(filenames):
                p = Path(root) / fn
                if p.suffix.lower() in SUPPORTED_EXTS:
                    files.append(p)
                    if len(files) >= max_tracks:
                        break
            if len(files) >= max_tracks:
                break
    except Exception:
        pass

    for file_path in files:
        try:
            raw = mutagen.File(file_path)
            if raw is None or raw.info is None:
                continue
            easy = mutagen.File(file_path, easy=True)
            info = raw.info
            ext = file_path.suffix.lower().lstrip(".").upper()
            codec = "AIFF" if ext == "AIF" else ext
            tracks.append(
                Track(
                    path=file_path,
                    title=_first_tag(easy, "title", file_path.stem),
                    artist=_first_tag(easy, "artist", "Unknown Artist"),
                    album=_first_tag(easy, "album", "Unknown Album"),
                    duration=float(getattr(info, "length", 0.0) or 0.0),
                    sample_rate=int(getattr(info, "sample_rate", 0) or 0),
                    bit_depth=int(getattr(info, "bits_per_sample", 0) or 0),
                    bitrate=int(getattr(info, "bitrate", 0) or 0),
                    codec=codec,
                )
            )
        except Exception:
            continue
    return tracks
