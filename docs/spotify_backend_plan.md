# Spotify browser: backend plan

Status: **built and checked live on 2026-12-01 (phases 1-4 below); see "Progress" at the end.** Written 2026-12-01. The UI side is in `spotify_search_plan.md` (decision: a Spotify Browser window, opened from a new circle in the media widget); this file is only what `clSpotify.py` has to provide for it. API facts below come from `spotify_search_plan.md` (February 2026 dev-mode migration) and are **unverified until step 0**.

## What the backend must do

Answer five questions for the window, over MQTT only, without spending API requests when nobody is looking:

1. *library*: my playlists (name, owner, count, cover, whether I own it).
2. *search*: songs and playlists anywhere on Spotify, 10 per page.
3. *playlist_tracks*: the songs of one playlist (only where Spotify allows).
4. *play_uri*: play a song, or a playlist/album, optionally starting at one song inside it.
5. *queue_add*: add a song to the queue (and keep Up Next honest).

## What the current code gives us, and what it means

| Found in `clSpotify.py` | Consequence |
|---|---|
| Every request path is `execute_command(...)` in a worker thread; its answer is only `(success, message)` for `jarvis/feedback`. | Browse answers are *data*, so they need their own topics and a branch in the MQTT listener **before** the generic "Execution Layer", the way `status` and `queue` already skip it. `play_uri` and `queue_add` are ordinary commands and go through `execute_command`. |
| `_check_rate_limit()` is shared, but the 429 handling (`Retry-After` cooldown, `known_limit`) exists only inside `_get_current_playback`. `refresh_queue` just blocks itself 30 s on any error. | Extract the 429 branch into `_note_429(e)` and use it for every browse call. A browse call that hits a limit must also stop playback polling from hammering the API. |
| `_play_playlist` calls `current_user_playlists(limit=50)` on every voice command and never pages. | The library cache fixes both (optional phase 4). |
| `QueueTracker` follows playback for free and refetches only when playback diverges from the queue, and only once a queue was ever requested. | After `play_uri` the tracker notices the divergence by itself. After `queue_add` it will **not** (the playing track did not change), so `queue_add` must call `refresh_queue()` and publish `jarvis/sys/spotify_queue`, but only if `queue.loaded` (nobody watching means no API cost). |
| `ActionRouter.prepare` rejects a payload whose field has the wrong type. | New fields must be declared in `config/actions.json` (`spotify.control` schema) with the right types, or the window's clicks are dropped silently. |
| `clWebUI.py` replays the last message of every topic to a new tab except those in `NO_REPLAY`. | `jarvis/sys/spotify_library` should be replayed (retained, the window opens instantly). Search and playlist answers are per-request and go in `NO_REPLAY`. |
| The scope already covers all of this (`playlist-read-private`, `playlist-read-collaborative`, `user-modify-playback-state`, `user-read-playback-state`). | **No re-consent, no `--auth` mode** for this feature (that is only needed for Liked Songs and reorder). `.cache` stays valid on both machines. |
| `clSpotify.py` is already 1615 lines. | The new logic goes in a new `src/utils/clSpotifyBrowse.py`; `clSpotify.py` gets thin wiring only. |

## Design

### New module `src/utils/clSpotifyBrowse.py` (no MQTT, no OS code, testable with a fake `sp`)

- **Pure helpers:** `pick_image(images, min_width=96)` (smallest image at least that wide, else the largest, `None` if there are none), `trim_playlist(raw, me_id)` and `trim_track(raw)` (return `None` for null entries, local files and episodes; read the row as `item`, fall back to `track`; one image url; no base64 ever), `trim_search(response)`, and `clean_request(...)` (query trimmed, at least 2 characters, `kinds` limited to `track`/`playlist`, `offset` clamped to a multiple of the page size and to the API's maximum).
- **`TtlCache`**: small LRU with a TTL and an injectable clock, thread-safe.
- **`SpotifyBrowser(sp, guard, note_429, clock)`**: the three read operations. They **never raise**: each returns the dict that gets published, with `error` set instead (`rate_limited` + `retry_after`, `auth`, `offline`, `not_available`, `bad_request`). `guard()` is the manager's `_check_rate_limit`; `note_429(e)` is the extracted cooldown setter.

### Actions (all on `pc/spotify/control`, via `spotify.control`)

New fields in the schema: `query` (string), `kinds` (string, `"track,playlist"`), `offset` (integer), `request_id` (string), `playlist_id` (string), `context_uri` (string), `offset_uri` (string), `force` (boolean). `uri` already exists (used by `play_queue_item`).

| Action | Fields | Answer |
|---|---|---|
| `library` | `force?` | **retained** `jarvis/sys/spotify_library`: `{fetched_at, me, total, partial?, stale?, error?, playlists:[{id, uri, name, owner, mine, owned, collaborative, count, image, snapshot_id}]}`; `mine` = the owner is me (the window writes "by you"), `owned` = mine or collaborative (the songs can be listed) |
| `search` | `query`, `kinds?`, `offset?`, `request_id` | `jarvis/sys/spotify_search`: `{request_id, query, offset, tracks:[{uri, title, artist, album, duration_ms, image}], playlists:[...], has_more, error?}` |
| `playlist_tracks` | `playlist_id`, `offset?`, `request_id` | `jarvis/sys/spotify_playlist`: `{request_id, playlist_id, offset, next_offset, items:[{uri, title, artist, album, duration_ms, image}], has_more}` or `{..., error:"not_available"}` |
| `play_uri` | `uri` (one song) **or** `context_uri` (+ `offset_uri`) | the usual `jarvis/feedback`; status refresh as for `play` |
| `queue_add` | `uri` | feedback, then the queue refresh above |

`play_uri` accepts only `spotify:track|playlist|album|artist:` uris, wakes Spotify through `_ensure_active_device()` exactly like voice does (error `no_device` only if that fails), and starts with `uris=[uri]` or `context_uri=` plus `offset={"uri": offset_uri}`. `queue_add` accepts tracks only.

### Not spending requests

- **Nothing runs in the background.** `library` is fetched when the window asks, never on a timer.
- **Library:** in memory, 10-minute TTL, `force` skips it (the refresh button). Paged 50 at a time up to 20 pages, checking `guard()` between pages; if blocked part-way it publishes what it has with `partial: true`.
- **Playlist songs:** cached per playlist and keyed by the library's `snapshot_id`, so a playlist that did not change is never refetched; with no library loaded, a 5-minute TTL.
- **Search:** LRU of 50 `(query, kinds, offset)` pages, 60 s TTL, so backspacing is free.
- **Fast typing:** the listener records the newest `request_id` per kind *on arrival* (in the event loop). A queued worker checks it before calling the API and before publishing; a superseded request is dropped without a request. Browse calls also take one lock so they never pile up in the thread pool.
- **Stale answers:** every answer echoes `request_id`; the window ignores any that is not its latest.

### Owned or not

`mine = owner.id == me.id`, `owned = mine or collaborative`. `me.id` comes from `sp.current_user()` once, then cached (does it need `user-read-private`? step 0). Not owned means `playlist_tracks` answers `not_available` **without calling the API**; the window shows the "Spotify doesn't share this playlist's songs" state from the prototype.

### Listener wiring

Handle the three read actions in one small `async def handle_browse(manager, mqtt_client, payload)` (testable with an `AsyncMock` client, since the listener itself has no tests today). It runs the work through `asyncio.to_thread`, publishes, and `continue`s, so there is no "Acknowledged" feedback and no generic status refresh. `play_uri` is added to the list of actions that trigger the delayed status refresh.

## Step 0: API spike (30 minutes, before any code)

A throwaway script, `data/scratch/spotify_spike.py` (gitignored), against the real account (read-only by default; `--playback` also starts a playlist and queues a song). Log the raw JSON and the time of each call, then write the answers into a "Measured facts" section here:

1. `search(type="track,playlist", limit=10)`: is the cap 10? does `offset` page? are there `None` entries? which image sizes?
2. `current_user_playlists(limit=50)`: field names (`items.total` or `tracks.total`?), `snapshot_id`, `images` null for empty playlists, `collaborative`.
3. `current_user()["id"]` without any extra scope.
4. `playlist_items` on one playlist you own, one you only follow, one collaborative: what exactly comes back (403, missing `items`, empty?) and the row key (`item` or `track`).
5. `start_playback(context_uri=..., offset={"uri": ...})` on a playlist, and `uris=[...]` for one song: what plays after it.
6. `add_to_queue`, then `queue()` straight away: is the new song there at once?
7. A 429 if one can be provoked cheaply: the `Retry-After` header, to confirm `_note_429`.

If 4 or 5 differ from the plan, the answers and the prototype's "not shared" state change; stop and decide with the owner.

## Measured facts (spike, 2026-12-01, real account, read-only part)

| Question | Measured | Consequence for the backend |
|---|---|---|
| Search cap | `limit=10` works, **`limit=11` is a 400 "Invalid limit"**; the answer says `next` exists; `offset=10` pages. | `clean_request` clamps `limit` to 10 (never above). |
| Page overlap | Page 2 (`offset=10`) **repeated 1 song of page 1**. | Dedupe by uri when appending (the window already does; do it in the service too). |
| Null entries | **2 of 10 playlists in a search were `null`**; none in the library. | `trim_playlist` returns `None` for them, never indexed. |
| Song count | In the library it is **`items.total`** (not `tracks.total`). | `count = raw["items"]["total"]`, with `tracks.total` as a fallback for older shapes. |
| Playlist images | Several own playlists have one image with **`width` and `height` null** (a mosaic); others have 640/300/60. Track albums have integer sizes. | `pick_image` must cope with null sizes: the smallest *known* size at least 96 px, else the first url. |
| Who am I | `current_user()` returns `id` with the current scopes (no `user-read-private` needed). The first call took 4.6 s (token refresh); the rest 60-540 ms. | `me.id` is available; the first library fetch may be slow, so the window's 5 s "not answering" timer may fire once: raise it to 8 s or have the service answer `{loading: true}` first. |
| Library | 49 playlists in one page of 50, 37 owned, 12 followed, 0 collaborative. | One request for most accounts; paging stays for the rest. |
| Songs of a playlist you own | Works; rows have **`item`** (no `track` object). | As planned. |
| Songs of a playlist you only follow | **403 Forbidden** (not an empty or missing field). | Map a 403 to `not_available`; the "not owned, so don't ask" shortcut stays and also saves the request. |

| Play a song inside its playlist | `start_playback(context_uri=<playlist>, offset={"uri": <song>})` **works**: the chosen song played and the context was that playlist (284 ms). | As planned for the window's "play from here". |
| No device | With Spotify not running, both `start_playback` and `add_to_queue` fail with **404 "Player command failed: No active device found"**. The service's wake-up (`_ensure_active_device`) returned *no device after 5 s* although Spotify did come up (and resumed its last music) a moment later, so the first command failed. | **`play_uri` / `queue_add` must wait for the device, not just wake it:** after the wake, poll `devices()` for an active one for up to 8 s before giving up; map the 404 to `no_device`. This is a new `_ensure_device_patient()`, the voice path stays as it is. |
| Queue after `add_to_queue` | Added in 205 ms; **the new song was at position 0 straight away** and still at 1.5 s and 4 s; the queue endpoint is capped at 20 entries. | `queue_add` refreshes the queue once, no delay needed. |
| Songs dropped by the service | A playlist page can lose rows (null, local file, episode). | The answer carries `next_offset` (the raw offset after the page) and the window pages with it, not with the number of songs it has. |
| Dedupe across pages | A stateless service cannot know page 1 when it answers page 2. | The window dedupes by uri (it does); the service does not. |

**Not measured:** a collaborative playlist (the account has none, so `owned = mine or collaborative` is unverified for the collaborative half), and a 429's `Retry-After` (not provoked on purpose). The playback run started a playlist of the owner's at its 3rd song and queued one song.

## Phases

1. **Spike** (above). (S)
2. **`clSpotifyBrowse.py`** with its pure helpers, cache and `SpotifyBrowser`, tests first. (M)
3. **Wiring:** `_note_429` extraction, `library` / `search` / `playlist_tracks` / `play_uri` / `queue_add` in the manager, `actions.json`, `handle_browse` + listener, `NO_REPLAY`, docs (the Spotify section of `docs/context/spotify.md`, the new topics). (M)
4. **Live check** with a tiny script that publishes each action and prints the answers and timings on this machine; then the same on the other machine (`.cache` is per checkout). (S)
5. **Optional: voice reuses the library.** `_play_playlist` reads the cached library (all playlists, one request saved per command) instead of `current_user_playlists(limit=50)`; the matching code stays as it is. Do it only if the existing `_play_playlist` tests pass unchanged. (S)

## Tests

`tests/test_clSpotifyBrowse.py` (pure module, fake `sp`, fake clock): image choice (none, one, several), null and local-file and episode entries dropped, `item` vs `track`, owned and collaborative, query shorter than 2 characters, offset clamping, cache hit makes no request, TTL expiry, `snapshot_id` change refetches, library paging stops at the cap and marks `partial`, rate-limit block returns `rate_limited` and makes no request, a 429 sets the cooldown, 401/network errors map to `auth`/`offline`, a not-owned playlist answers `not_available` with no request.

`tests/test_clSpotify.py` additions: `play_uri` with a track, with context + offset, with a bad uri prefix, with no device; `queue_add` refreshes and publishes the queue only when it was loaded; `handle_browse` drops a superseded `request_id` and echoes the current one; no browse action produces `jarvis/feedback`. `tests/test_clDaemon.py` / ActionRouter: the new schema fields validate and a wrong type is rejected.

## Decisions on the open questions (2026-12-01)

- **Library cache: memory only.** No file on disk; the retained `jarvis/sys/spotify_library` topic covers a window being reopened, and the service fetches again on its first `library` request after a restart.
- **Spoken feedback: silent.** The window sends `silent: true` like the media buttons and shows its own message; nothing is read aloud when a song is started from it.
- **No active device: start Spotify.** `play_uri` and `queue_add` go through `_ensure_active_device()`, the same wake-up as voice; `no_device` is only answered if that fails.

## Progress

**2026-12-01, built and run against the owner's real account:**

- `src/utils/clSpotifyBrowse.py` (pure helpers, `TtlCache`, `SpotifyBrowser`) with `tests/test_clSpotifyBrowse.py` (53 tests: images with and without sizes, null / local / episode rows, `item` vs `track`, owned and collaborative, the request cleaning, error codes, paging and its cap, partial lists, stale lists after a failed refresh, caches and their TTL, `snapshot_id`, superseded and rate-limited requests).
- `src/clSpotify.py`: `browser`, `_note_429` / `_cooldown_left` (the 429 branch of the playback poll, now shared by every caller and by a 429 inside any command), `_ensure_device_patient` (waits up to 8 s for the device after the wake-up), `play_uri`, `queue_add`, the two new `execute_command` actions, the listener's browse branch (`BROWSE_ACTIONS`, `handle_browse`, run as tasks so the newest request id of a kind is noted on arrival), the queue publish after `queue_add`, the status refresh after `play_uri`. `tests/test_clSpotifyBrowseService.py` (27 tests); the 161 existing tests of `test_clSpotify.py` still pass.
- `config/actions.json` (the new `spotify.control` fields) and `NO_REPLAY` in `clWebUI.py` (`spotify_search`, `spotify_playlist`; the library is replayed on purpose).
- **Live, through the real service and the web server's websocket:** the library (49 playlists in 3.9 s on the first call after a start), a search (10 songs, 7 playlists, 3 null entries dropped), the songs of a playlist you own (30), the songs of one you only follow (`not_available`, no request made), a too-short query (`bad_request`), a bad uri (refused, nothing played), and a search sent exactly as the page sends it (so the schema reaches the service).
- **Not run live:** `play_uri` and `queue_add` through the service (they are unit-tested, and the API calls under them were measured by the spike: play with context + offset works, a queued song lands at position 0), the 8 s device wait (unit-tested; it needs Spotify closed), a 429, a collaborative playlist.
- Left: phase 5 (voice reuses the cached library for "play my X playlist"), optional; the Spotify section of `docs/context/spotify.md` (the new actions and topics) once the window has been used for real.
