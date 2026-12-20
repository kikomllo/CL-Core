"""What the Spotify Browser window asks of the Spotify service (docs/spotify_backend_plan.md): my playlists, a search, the songs of one playlist.

No MQTT and no OS code here, and no import of spotipy: `sp` is whatever object has the spotipy calls, so a test can hand in a fake. The browse calls never
raise: each returns the dict that is published, with `error` set instead (rate_limited, auth, offline, not_available, bad_request, error).
The shapes below are what the real API returned for the owner's account (the plan's "Measured facts"): the song count of a playlist is `items.total`,
a playlist row of the songs is `item`, a search is capped at 10 and may contain `null` playlists, an image may have no width.
"""
import re
import threading
import time
from collections import OrderedDict
from typing import Any, Callable, Dict, List, Optional, Tuple

PAGE = 10                       # a search page: the API refuses more
SONGS_PAGE = 50                 # the songs of a playlist, per request
MIN_QUERY = 2
LIBRARY_PAGE = 50
LIBRARY_MAX_PAGES = 20          # 1000 playlists
LIBRARY_TTL = 600.0
SEARCH_TTL = 60.0
SEARCH_CACHE_MAX = 50
SONGS_TTL = 300.0
SONGS_CACHE_MAX = 40
SEARCH_MAX_OFFSET = 1000
KINDS = ("track", "playlist")

_URI = re.compile(r"^spotify:(track|playlist|album|artist):[A-Za-z0-9]{1,64}$")


# ---------- pure helpers ----------

def uri_kind(uri: Any) -> Optional[str]:
    """'track' | 'playlist' | 'album' | 'artist' for a Spotify uri, None for anything else (nothing else is ever sent to the player)."""
    m = _URI.match(uri) if isinstance(uri, str) else None
    return m.group(1) if m else None


def playback_args(uri: Optional[str] = None, context_uri: Optional[str] = None, offset_uri: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """The keyword arguments of `start_playback` for a song (`uri`) or a context (`context_uri`, optionally starting at the song `offset_uri`), or None if
    anything is not a valid uri or the kinds do not fit (a song as a context, a playlist as a song, an offset without a context)."""
    if context_uri:
        if uri_kind(context_uri) not in ("playlist", "album", "artist") or uri:
            return None
        if offset_uri:
            return {"context_uri": context_uri, "offset": {"uri": offset_uri}} if uri_kind(offset_uri) == "track" and uri_kind(context_uri) != "artist" else None
        return {"context_uri": context_uri}
    if offset_uri or uri_kind(uri) != "track":
        return None
    return {"uris": [uri]}


def pick_image(images: Any, min_width: int = 96) -> Optional[str]:
    """One cover url: the smallest picture at least `min_width` wide, else the largest; pictures without a size (a playlist mosaic has none) give the first url."""
    pics = [i for i in (images or []) if isinstance(i, dict) and i.get("url")]
    if not pics:
        return None
    sized = [i for i in pics if isinstance(i.get("width"), int)]
    if not sized:
        return pics[0]["url"]
    big = [i for i in sized if i["width"] >= min_width]
    return (min(big, key=lambda i: i["width"]) if big else max(sized, key=lambda i: i["width"]))["url"]


def _count(raw: Dict[str, Any]) -> Optional[int]:
    for key in ("items", "tracks"):             # `items.total` today; `tracks.total` in the older shape
        part = raw.get(key)
        if isinstance(part, dict) and isinstance(part.get("total"), int):
            return part["total"]
    return None


def trim_playlist(raw: Any, me_id: Optional[str]) -> Optional[Dict[str, Any]]:
    """What a playlist row paints. None for a null entry (a search has them) or one without an id. `mine`: I own it; `owned`: its songs can be listed (mine or collaborative)."""
    if not isinstance(raw, dict) or not raw.get("id") or not raw.get("uri"):
        return None
    owner = raw.get("owner") if isinstance(raw.get("owner"), dict) else {}
    mine = bool(me_id) and owner.get("id") == me_id
    collaborative = bool(raw.get("collaborative"))
    return {"id": raw["id"], "uri": raw["uri"], "name": raw.get("name") or "", "owner": owner.get("display_name") or owner.get("id") or "",
            "mine": mine, "owned": mine or collaborative, "collaborative": collaborative, "count": _count(raw),
            "image": pick_image(raw.get("images")), "snapshot_id": raw.get("snapshot_id")}


def trim_track(raw: Any) -> Optional[Dict[str, Any]]:
    """What a song row paints. None for a null entry, a local file or an episode (neither can be played from here)."""
    if not isinstance(raw, dict) or raw.get("is_local") or raw.get("type", "track") != "track" or not raw.get("uri"):
        return None
    album = raw.get("album") if isinstance(raw.get("album"), dict) else {}
    return {"uri": raw["uri"], "title": raw.get("name") or "", "artist": ", ".join(a.get("name", "") for a in raw.get("artists") or [] if isinstance(a, dict) and a.get("name")),
            "album": album.get("name") or "", "duration_ms": raw.get("duration_ms") or 0, "image": pick_image(album.get("images"))}


def trim_row(row: Any) -> Optional[Dict[str, Any]]:
    """A playlist-songs row: the song is `item` (it was `track`; kept as a fallback if it is an object)."""
    if not isinstance(row, dict):
        return None
    inner = row.get("item")
    if not isinstance(inner, dict) and isinstance(row.get("track"), dict):
        inner = row["track"]
    return trim_track(inner)


def clean_request(query: Any, kinds: Any = None, offset: Any = 0) -> Optional[Dict[str, Any]]:
    """The search as it will be asked, or None if it is not worth asking (under MIN_QUERY characters). Kinds are limited to songs and playlists, the offset is a
    whole number of pages and never beyond what the API takes."""
    q = str(query or "").strip()
    if len(q) < MIN_QUERY:
        return None
    wanted = [k.strip() for k in str(kinds or ",".join(KINDS)).split(",")]
    chosen = tuple(k for k in KINDS if k in wanted) or KINDS
    try:
        off = int(offset or 0)
    except (TypeError, ValueError):
        off = 0
    off = max(0, min(off, SEARCH_MAX_OFFSET)) // PAGE * PAGE
    return {"query": q, "kinds": chosen, "offset": off}


def error_code(exc: BaseException, not_found: str = "error") -> Tuple[str, int]:
    """(code, retry_after seconds) for a failed call. A spotipy SpotifyException is recognised by its http_status, a network failure (requests errors are OSErrors)
    is `offline`. `not_found` is what a 403/404 means for this call: for a playlist's songs it is `not_available`."""
    status = getattr(exc, "http_status", None)
    if status == 429:
        headers = getattr(exc, "headers", None) or {}
        try:
            return "rate_limited", int(headers.get("Retry-After", 30))
        except (TypeError, ValueError):
            return "rate_limited", 30
    if status == 401:
        return "auth", 0
    if status in (403, 404):
        return not_found, 0
    if status == 400:
        return "bad_request", 0
    if status is None and isinstance(exc, (OSError, TimeoutError)):
        return "offline", 0
    return "error", 0


class TtlCache:
    """A small LRU with a time to live; thread-safe; the clock can be replaced in a test."""

    def __init__(self, max_size: int, ttl: float, clock: Callable[[], float] = time.monotonic):
        self._max, self._ttl, self._clock = max_size, ttl, clock
        self._data: "OrderedDict[Any, Tuple[float, Any]]" = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: Any) -> Any:
        with self._lock:
            hit = self._data.get(key)
            if not hit:
                return None
            if self._clock() - hit[0] > self._ttl:
                del self._data[key]
                return None
            self._data.move_to_end(key)
            return hit[1]

    def set(self, key: Any, value: Any) -> None:
        with self._lock:
            self._data[key] = (self._clock(), value)
            self._data.move_to_end(key)
            while len(self._data) > self._max:
                self._data.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


# ---------- the browse calls ----------

class SpotifyBrowser:
    """`sp`: the spotipy client (or a fake). `guard()`: False when the shared rate limit says wait (the manager's `_check_rate_limit`). `note_429(exc)`: records a 429's
    cooldown for everyone. `cooldown_left()`: seconds until requests may go again. One browse call runs at a time (a lock), and a call that is no longer the newest
    of its kind (`is_current()` False) is dropped before it costs a request."""

    def __init__(self, sp: Any, guard: Callable[[], bool] = lambda: True, note_429: Callable[[BaseException], None] = lambda e: None,
                 cooldown_left: Callable[[], float] = lambda: 0.0, clock: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time):
        self.sp, self._guard, self._note_429, self._cooldown_left, self._clock, self._wall = sp, guard, note_429, cooldown_left, clock, wall
        self._lock = threading.Lock()
        self._me: Optional[str] = None
        self._library: Optional[Tuple[float, Dict[str, Any]]] = None
        self._known: Dict[str, Dict[str, Any]] = {}          # playlist id -> its trimmed row, from the library (owned? snapshot_id?)
        self._search = TtlCache(SEARCH_CACHE_MAX, SEARCH_TTL, clock)
        self._songs = TtlCache(SONGS_CACHE_MAX, SONGS_TTL, clock)

    # -- shared bits --
    def _failed(self, exc: BaseException, not_found: str = "error") -> Dict[str, Any]:
        code, retry = error_code(exc, not_found)
        if code == "rate_limited":
            self._note_429(exc)
        out: Dict[str, Any] = {"error": code}
        if retry:
            out["retry_after"] = retry
        return out

    def _blocked(self) -> Dict[str, Any]:
        return {"error": "rate_limited", "retry_after": max(1, int(self._cooldown_left() + 0.999))}

    def _me_id(self) -> Optional[str]:
        if self._me is None:
            self._me = (self.sp.current_user() or {}).get("id")
        return self._me

    # -- my playlists --
    def library(self, force: bool = False) -> Dict[str, Any]:
        with self._lock:
            if not force and self._library and self._clock() - self._library[0] < LIBRARY_TTL:
                return self._library[1]
            old = self._library[1] if self._library else None
            if not self._guard():
                return self._stale(old, self._blocked())
            try:
                me = self._me_id()
                rows: List[Dict[str, Any]] = []
                partial, total, offset = False, None, 0
                for page in range(LIBRARY_MAX_PAGES):
                    if page and not self._guard():           # the first page was checked above
                        partial = True
                        break
                    raw = self.sp.current_user_playlists(limit=LIBRARY_PAGE, offset=offset) or {}
                    total = raw.get("total", total)
                    rows += [r for r in (trim_playlist(x, me) for x in raw.get("items") or []) if r]
                    if not raw.get("next"):
                        break
                    offset += LIBRARY_PAGE
                else:
                    partial = True
            except Exception as exc:                        # noqa: BLE001 -- the answer says what went wrong
                return self._stale(old, self._failed(exc))
            payload: Dict[str, Any] = {"fetched_at": self._wall(), "me": {"id": me}, "total": total if total is not None else len(rows), "playlists": rows}
            if partial:
                payload["partial"] = True
            self._known = {r["id"]: r for r in rows}
            self._library = (self._clock(), payload)
            return payload

    @staticmethod
    def _stale(old: Optional[Dict[str, Any]], failure: Dict[str, Any]) -> Dict[str, Any]:
        """A failed refresh keeps showing the last list, marked stale; with none, an empty one with the error."""
        if old:
            return {**old, "stale": True, **failure}
        return {"playlists": [], **failure}

    # -- search --
    def search(self, query: Any, kinds: Any = None, offset: Any = 0, request_id: Any = None, is_current: Callable[[], bool] = lambda: True) -> Optional[Dict[str, Any]]:
        """One page of a search. None when the call was superseded (nothing is published)."""
        base = {"request_id": request_id, "query": str(query or "").strip(), "offset": 0, "tracks": [], "playlists": [], "has_more": False}
        req = clean_request(query, kinds, offset)
        if req is None:
            return {**base, "error": "bad_request"}
        base["offset"] = req["offset"]
        key = (req["query"].lower(), req["kinds"], req["offset"])
        cached = self._search.get(key)
        if cached is not None:
            return {**cached, "request_id": request_id}
        with self._lock:
            if not is_current():
                return None
            if not self._guard():
                return {**base, **self._blocked()}
            try:
                raw = self.sp.search(q=req["query"], type=",".join(req["kinds"]), limit=PAGE, offset=req["offset"]) or {}
                me = self._me_id()                  # one request the first time, so my own playlists are marked mine in a search too
            except Exception as exc:                        # noqa: BLE001
                return {**base, **self._failed(exc)}
            if not is_current():
                return None
        tracks_part, playlists_part = raw.get("tracks") or {}, raw.get("playlists") or {}
        answer = {**base, "tracks": [t for t in (trim_track(x) for x in tracks_part.get("items") or []) if t],
                  "playlists": [p for p in (trim_playlist(x, me) for x in playlists_part.get("items") or []) if p],
                  "has_more": bool(tracks_part.get("next") or playlists_part.get("next"))}
        self._search.set(key, {k: v for k, v in answer.items() if k != "request_id"})
        return answer

    def note_snapshot(self, playlist_id: str, snapshot: Optional[str]) -> None:
        """The playlist was edited here: its new snapshot id is what the songs cache is keyed on, so the next read is of the new order."""
        known = self._known.get(playlist_id)
        if known is not None and snapshot:
            known["snapshot_id"] = snapshot

    # -- the songs of one playlist --
    def playlist_tracks(self, playlist_id: Any, offset: Any = 0, request_id: Any = None, is_current: Callable[[], bool] = lambda: True) -> Optional[Dict[str, Any]]:
        base = {"request_id": request_id, "playlist_id": playlist_id, "offset": 0, "items": [], "has_more": False, "next_offset": 0}
        if not isinstance(playlist_id, str) or not re.match(r"^[A-Za-z0-9]{1,64}$", playlist_id):
            return {**base, "error": "bad_request"}
        try:
            off = max(0, int(offset or 0))
        except (TypeError, ValueError):
            off = 0
        base["offset"] = base["next_offset"] = off
        known = self._known.get(playlist_id)
        if known is not None and not known["owned"]:       # the library says Spotify will not share them: no request
            return {**base, "error": "not_available"}
        key = (playlist_id, (known or {}).get("snapshot_id") or "", off)     # a changed playlist has a new snapshot_id: a new key
        cached = self._songs.get(key)
        if cached is not None:
            return {**cached, "request_id": request_id}
        with self._lock:
            if not is_current():
                return None
            if not self._guard():
                return {**base, **self._blocked()}
            try:
                raw = self.sp.playlist_items(playlist_id, limit=SONGS_PAGE, offset=off) or {}
            except Exception as exc:                        # noqa: BLE001
                return {**base, **self._failed(exc, not_found="not_available")}
            if not is_current():
                return None
        rows = raw.get("items") or []
        answer = {**base, "items": [{**t, "pos": off + i} for i, t in ((i, trim_row(r)) for i, r in enumerate(rows)) if t], "has_more": bool(raw.get("next")), "next_offset": off + len(rows)}
        self._songs.set(key, {k: v for k, v in answer.items() if k != "request_id"})
        return answer
