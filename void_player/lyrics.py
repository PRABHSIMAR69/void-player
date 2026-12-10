import bisect
import hashlib
import http.client
import json
import re
import socket
import ssl
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

CACHE_DIR = Path.home() / ".cache" / "void-player" / "lyrics"
LRC_TAG_RE = re.compile(r"\[(\d{1,2}):(\d{2})(?:[.:](\d{1,3}))?\]")
NOISE_RE = re.compile(
    r"\s*[\(\[](?:official|lyric|audio|video|hd|hq|4k|remaster(?:ed)?|feat\.?|ft\.?|explicit|clean|live|visualizer)[^\)\]]*[\)\]]",
    re.IGNORECASE,
)
GENERIC_ARTISTS = {
    "unknown artist", "spotify", "feishin", "chrome",
    "edge", "firefox", "brave", "zen", "opera", "windows", "media", "mpris",
}


class _IPv4HTTPSConnection(http.client.HTTPSConnection):
    def connect(self):
        infos = socket.getaddrinfo(self.host, self.port, socket.AF_INET, socket.SOCK_STREAM)
        last_err = None
        for fam, stype, proto, _, addr in infos:
            sock = None
            try:
                sock = socket.socket(fam, stype, proto)
                sock.settimeout(self.timeout)
                sock.connect(addr)
                self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
                return
            except OSError as exc:
                last_err = exc
                if sock is not None:
                    try:
                        sock.close()
                    except Exception:
                        pass
        if last_err is not None:
            raise last_err
        super().connect()


@dataclass
class LyricsData:
    synced: list[tuple[float, str]]
    plain: list[str]
    source: str = ""
    _times: list[float] = field(init=False, default_factory=list)

    def __post_init__(self):
        self._times = [t for t, _ in self.synced]

    @property
    def has_synced(self) -> bool:
        return len(self.synced) > 0

    @property
    def has_any(self) -> bool:
        return len(self.synced) > 0 or len(self.plain) > 0

    def active_index(self, pos: float, offset: float = 0.0) -> int:
        if not self._times:
            return -1
        return bisect.bisect_right(self._times, pos + offset + 0.25) - 1

    def get_window(self, pos: float, offset: float = 0.0) -> tuple[str, str, str, int]:
        if self.synced:
            idx = self.active_index(pos, offset)
            if idx < 0:
                nxt = self.synced[0][1] if self.synced else ""
                return "", "...", nxt, -1
            prev_l = self.synced[idx - 1][1] if idx > 0 else ""
            cur_l = self.synced[idx][1]
            next_l = self.synced[idx + 1][1] if idx + 1 < len(self.synced) else ""
            return prev_l, cur_l, next_l, idx
        if self.plain:
            p0 = self.plain[0] if len(self.plain) > 0 else ""
            p1 = self.plain[1] if len(self.plain) > 1 else ""
            return "", p0, p1, 0
        return "", "", "", -2


def parse_lrc(text: str) -> list[tuple[float, str]]:
    rows: list[tuple[float, str]] = []
    for raw_line in (text or "").splitlines():
        matches = list(LRC_TAG_RE.finditer(raw_line))
        if not matches:
            continue
        lyric = LRC_TAG_RE.sub("", raw_line).strip()
        for m in matches:
            mins = int(m.group(1))
            secs = int(m.group(2))
            frac = m.group(3) or "0"
            if len(frac) == 1:
                ms = int(frac) * 100
            elif len(frac) == 2:
                ms = int(frac) * 10
            else:
                ms = int(frac[:3])
            ts = mins * 60.0 + secs + ms / 1000.0
            rows.append((ts, lyric or "..."))
    rows.sort(key=lambda x: x[0])
    return rows


def _clean_query_part(val: str) -> str:
    s = NOISE_RE.sub("", val or "")
    s = re.sub(r"\s+-\s+(?:single|ep|remaster.*)$", "", s, flags=re.IGNORECASE)
    return " ".join(s.split()).strip()


def _http_json(path_and_query: str):
    headers = {
        "User-Agent": "void-player/0.2.2 (https://github.com/PRABHSIMAR69/void-player)",
        "Accept": "application/json",
    }
    ctx = ssl.create_default_context()
    for attempt in range(2):
        conn = None
        try:
            conn = _IPv4HTTPSConnection("lrclib.net", 443, timeout=6.0, context=ctx)
            conn.request("GET", path_and_query, headers=headers)
            resp = conn.getresponse()
            body = resp.read()
            if resp.status == 200:
                return json.loads(body.decode("utf-8", errors="ignore"))
            if resp.status in (400, 404):
                return None
        except Exception:
            if attempt == 0:
                time.sleep(0.35)
                continue
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    try:
        req = urllib.request.Request("https://lrclib.net" + path_and_query, headers=headers)
        with urllib.request.urlopen(req, timeout=6.0) as resp:
            return json.loads(resp.read().decode("utf-8", errors="ignore"))
    except Exception:
        return None


def _parse_lrclib_entry(item: dict) -> LyricsData | None:
    if not isinstance(item, dict):
        return None
    synced = parse_lrc(item.get("syncedLyrics") or "")
    plain = [ln.strip() for ln in (item.get("plainLyrics") or "").splitlines() if ln.strip()]
    if synced or plain:
        return LyricsData(synced=synced, plain=plain, source="lrclib")
    return None


def _score_candidate(item: dict, c_title: str, c_artist: str, duration: float) -> int:
    score = 0
    if item.get("syncedLyrics"):
        score += 100
    t = _clean_query_part(str(item.get("trackName") or "")).lower()
    a = _clean_query_part(str(item.get("artistName") or "")).lower()
    if t == c_title.lower():
        score += 40
    elif c_title.lower() in t:
        score += 20
    if c_artist:
        al = c_artist.lower()
        if a == al:
            score += 40
        elif al in a or a in al:
            score += 25
    if duration > 10:
        try:
            diff = abs(float(item.get("duration") or 0) - duration)
            if diff <= 3.0:
                score += 25
            elif diff <= 8.0:
                score += 10
        except Exception:
            pass
    return score


def _fetch_lrclib(title: str, artist: str, album: str, duration: float) -> LyricsData | None:
    c_title = _clean_query_part(title)
    c_artist = _clean_query_part(artist)
    if not c_title or c_title.lower() == "unknown track":
        return None

    has_artist = bool(c_artist) and c_artist.lower() not in GENERIC_ARTISTS

    if has_artist:
        params = {"track_name": c_title, "artist_name": c_artist}
        if album:
            params["album_name"] = _clean_query_part(album)
        if duration > 10:
            params["duration"] = str(int(round(duration)))
        data = _http_json("/api/get?" + urllib.parse.urlencode(params))
        parsed = _parse_lrclib_entry(data)
        if parsed and parsed.has_synced:
            return parsed

    queries = []
    if has_artist:
        queries.append(f"{c_artist} {c_title}")
    queries.append(c_title)

    best_entry: LyricsData | None = None
    best_score = -1
    for q in queries:
        results = _http_json("/api/search?" + urllib.parse.urlencode({"q": q}))
        if not isinstance(results, list):
            continue
        for item in results[:12]:
            parsed = _parse_lrclib_entry(item)
            if not parsed:
                continue
            sc = _score_candidate(item, c_title, c_artist if has_artist else "", duration)
            if sc > best_score:
                best_score = sc
                best_entry = parsed
        if best_entry and best_entry.has_synced and best_score >= 150:
            return best_entry
    return best_entry


class LyricsManager:
    def __init__(self, on_ready: Callable[[int, LyricsData | None], None]):
        self.on_ready = on_ready
        self._mem_cache: dict[str, LyricsData] = {}
        self._req_id = 0
        self._lock = threading.Lock()

    def _cache_key(self, title: str, artist: str) -> str:
        raw = f"{_clean_query_part(artist).lower()}||{_clean_query_part(title).lower()}"
        return hashlib.md5(raw.encode("utf-8", errors="ignore")).hexdigest()

    def _read_disk(self, key: str) -> LyricsData | None:
        p = CACHE_DIR / f"{key}.json"
        if not p.exists():
            return None
        try:
            obj = json.loads(p.read_text(encoding="utf-8"))
            if not obj.get("found"):
                p.unlink(missing_ok=True)
                return None
            synced = [(float(t), str(ln)) for t, ln in obj.get("synced", [])]
            plain = [str(ln) for ln in obj.get("plain", [])]
            if not synced and not plain:
                p.unlink(missing_ok=True)
                return None
            return LyricsData(synced=synced, plain=plain, source=str(obj.get("source", "cache")))
        except Exception:
            return None

    def _write_disk(self, key: str, data: LyricsData) -> None:
        if not data.has_any:
            return
        try:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            p = CACHE_DIR / f"{key}.json"
            payload = {
                "found": True,
                "source": data.source,
                "synced": [[round(t, 3), ln] for t, ln in data.synced],
                "plain": data.plain[:120],
            }
            p.write_text(json.dumps(payload), encoding="utf-8")
        except Exception:
            pass

    def fetch(self, title: str, artist: str, album: str = "", duration: float = 0.0, track_path: Path | None = None, force: bool = False) -> int:
        with self._lock:
            self._req_id += 1
            rid = self._req_id

        def worker():
            if track_path is not None:
                lrc_path = track_path.with_suffix(".lrc")
                if lrc_path.exists():
                    try:
                        txt = lrc_path.read_text(encoding="utf-8", errors="ignore")
                        synced = parse_lrc(txt)
                        plain = [ln.strip() for ln in txt.splitlines() if ln.strip() and not LRC_TAG_RE.search(ln)]
                        if synced or plain:
                            self.on_ready(rid, LyricsData(synced=synced, plain=plain, source="local .lrc"))
                            return
                    except Exception:
                        pass

            key = self._cache_key(title, artist)
            if not force:
                if key in self._mem_cache:
                    self.on_ready(rid, self._mem_cache[key])
                    return
                cached = self._read_disk(key)
                if cached is not None:
                    self._mem_cache[key] = cached
                    self.on_ready(rid, cached)
                    return

            fetched = _fetch_lrclib(title, artist, album, duration)
            if fetched is not None and fetched.has_any:
                self._mem_cache[key] = fetched
                self._write_disk(key, fetched)
            self.on_ready(rid, fetched)

        threading.Thread(target=worker, daemon=True).start()
        return rid
