// The Spotify Browser window's pure logic (tests/test_webSpotify.py runs it under node): its state, applying the service's three answers
// (library, search, a playlist's songs), the rows each view shows and the spotify.control payloads its buttons send. No DOM here.
// The contract with the service is docs/spotify_backend_plan.md.

export const MIN_QUERY = 2;            // Spotify is not asked about one letter
export const PAGE = 10;                // the search answers 10 at a time

/** Lower case, accents removed: "Música" matches "musica" (the playlists are Portuguese as often as English). */
export const normalize = (s) => String(s ?? "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
export const queryReady = (q) => String(q ?? "").trim().length >= MIN_QUERY;

export const createState = (tab = "mine") => ({
  tab,                                  // "mine" | "spotify"
  q: "",
  library: { loaded: false, playlists: [], error: null, retryAfter: 0, stale: false, partial: false, fetchedAt: 0 },
  search: { reqId: null, query: "", offset: 0, tracks: [], playlists: [], hasMore: false, loading: false, error: null, retryAfter: 0 },
  open: null,                           // the playlist row being looked into
  songs: { reqId: null, items: [], hasMore: false, nextOffset: 0, loading: false, error: null, retryAfter: 0, canReorder: false },
  seq: 0,
});

const nextId = (state) => `r${++state.seq}`;
const uniqueBy = (list, key) => { const seen = new Set(); return list.filter((x) => x && !seen.has(x[key]) && seen.add(x[key])); };

// ---------- applying answers ----------

/** The library (retained topic). A failed refresh that still has the old list keeps showing it, marked stale. */
export function applyLibrary(state, p) {
  const lib = state.library;
  if (!p || typeof p !== "object") return false;
  const list = Array.isArray(p.playlists) ? p.playlists.filter((x) => x && x.id) : null;
  if (list && (!p.error || list.length)) lib.playlists = list;
  lib.error = p.error || null; lib.retryAfter = p.retry_after || 0;
  lib.stale = !!p.stale; lib.partial = !!p.partial; lib.fetchedAt = p.fetched_at || lib.fetchedAt;
  lib.loaded = lib.loaded || (!!list && (!p.error || list.length > 0));      // a failed answer with nothing in it is not a library
  return true;
}
/** No answer in time: tell the view, unless something already arrived. */
export function libraryTimedOut(state) {
  if (state.library.loaded) return false;
  state.library.error = "silent";
  return true;
}

/** A search is asked for (offset 0 = a new query, more = the next page). Returns the action's arguments, or null if the query is too short (and clears the results). */
export function beginSearch(state, query, offset = 0) {
  const q = String(query ?? "").trim();
  const s = state.search;
  if (!queryReady(q)) { s.reqId = null; s.loading = false; s.query = ""; s.tracks = []; s.playlists = []; s.hasMore = false; s.error = null; s.offset = 0; return null; }
  s.reqId = nextId(state); s.loading = true; s.error = null;
  if (offset === 0) s.offset = 0;
  return { query: q, kinds: "track,playlist", offset, request_id: s.reqId };
}
/** Applies a search answer. False = it was not for the latest request (typed on since), so nothing changed. */
export function applySearch(state, p) {
  const s = state.search;
  if (!p || p.request_id == null || p.request_id !== s.reqId) return false;
  s.loading = false;
  if (p.error) { s.error = p.error; s.retryAfter = p.retry_after || 0; return true; }
  s.error = null; s.query = p.query ?? s.query;
  const offset = p.offset || 0;
  s.tracks = offset ? uniqueBy([...s.tracks, ...(p.tracks || [])], "uri") : (p.tracks || []).filter(Boolean);
  s.playlists = offset ? uniqueBy([...s.playlists, ...(p.playlists || [])], "id") : (p.playlists || []).filter(Boolean);
  s.offset = offset; s.hasMore = !!p.has_more;
  return true;
}

/** A playlist is opened. Returns the action's arguments, or null when its songs are not shared (nothing is asked, the view says why). */
export function beginSongs(state, playlist, offset = 0) {
  const sg = state.songs;
  if (offset === 0) { state.open = playlist; sg.items = []; sg.hasMore = false; sg.nextOffset = 0; }
  sg.error = null;
  if (!playlist.owned) { sg.reqId = null; sg.loading = false; return null; }
  sg.reqId = nextId(state); sg.loading = true;
  return { playlist_id: playlist.id, offset, request_id: sg.reqId };
}
export function applySongs(state, p) {
  const sg = state.songs;
  if (!p || p.request_id == null || p.request_id !== sg.reqId) return false;
  sg.loading = false;
  if (p.error) { sg.error = p.error; sg.retryAfter = p.retry_after || 0; return true; }
  const offset = p.offset || 0;
  sg.items = offset ? uniqueBy([...sg.items, ...(p.items || [])], "uri") : (p.items || []).filter(Boolean);
  sg.hasMore = !!p.has_more; sg.error = null; sg.canReorder = !!p.can_reorder;
  sg.nextOffset = Number.isInteger(p.next_offset) ? p.next_offset : offset + (p.items || []).length;      // the service counts the rows it dropped (local files, episodes), the window must not
  return true;
}
export function closePlaylist(state) { state.open = null; state.songs.reqId = null; state.songs.loading = false; state.songs.items = []; state.songs.error = null; }

// ---------- what is shown ----------

/** Words all have to appear, in the name or the owner, ignoring case and accents. */
export function filterPlaylists(list, q) {
  const words = normalize(q).split(/\s+/).filter(Boolean);
  if (!words.length) return list;
  return list.filter((p) => { const hay = normalize(`${p.name} ${p.owner || ""}`); return words.every((w) => hay.includes(w)); });
}

export const songsText = (n) => `${n} song${n === 1 ? "" : "s"}`;
export const durationText = (ms) => { const s = Math.max(0, Math.round((ms || 0) / 1000)); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; };
export function playlistSub(p) {
  const by = p.mine || (p.owned && p.mine === undefined) ? "you" : p.owner || "unknown";
  return `by ${by}${p.count != null ? ` · ${songsText(p.count)}` : ""}`;
}

export const playlistRow = (p) => ({ kind: "playlist", key: p.uri || `pl:${p.id}`, id: p.id, uri: p.uri, title: p.name, sub: playlistSub(p), meta: "", image: p.image || null,
  owned: !!p.owned, canOpen: !!p.owned, locked: !p.owned, canQueue: false, raw: p });
export const songRow = (t) => ({ kind: "song", key: t.uri, uri: t.uri, title: t.title, sub: [t.artist, t.album].filter(Boolean).join(" · "), meta: durationText(t.duration_ms),
  image: t.image || null, canOpen: false, locked: false, canQueue: true });
export const trackRow = (t, i) => ({ kind: "track", key: t.uri, uri: t.uri, index: i, pos: t.pos, num: i + 1, title: t.title, sub: t.artist || "", meta: durationText(t.duration_ms), image: null, canOpen: false, locked: false, canQueue: true });

/** The rows of the list view (not of a playlist): the filtered library, or the search results under their headings. */
export function listRows(state) {
  if (state.tab === "mine") return filterPlaylists(state.library.playlists, state.q).map(playlistRow);
  if (!queryReady(state.q)) return [];
  const s = state.search, rows = [];
  if (s.tracks.length) rows.push({ kind: "head", key: "h:songs", title: "Songs" }, ...s.tracks.map(songRow));
  if (s.playlists.length) rows.push({ kind: "head", key: "h:playlists", title: "Playlists" }, ...s.playlists.map((p) => playlistRow({ owned: false, ...p })));
  return rows;
}
export const songRows = (state) => state.songs.items.map(trackRow);

export function errorText(code, retryAfter = 0) {
  switch (code) {
    case "rate_limited": return retryAfter ? `Spotify is limiting requests. Try again in ${retryAfter}s.` : "Spotify is limiting requests. Try again in a moment.";
    case "no_device": return "Spotify isn't running on any device.";
    case "auth": return "Spotify needs you to sign in again.";
    case "offline": return "Can't reach Spotify. Check the connection.";
    case "not_available": return "Spotify doesn't share this playlist's songs.";
    case "silent": return "Spotify isn't answering. Is the Spotify service running?";
    case "bad_request": return "Spotify didn't understand that request.";
    default: return "Spotify returned an error.";
  }
}

/** What fills the list when it has no rows, or the whole drill-in when there are no songs: { kind: "loading" | "hint" | "empty" | "error" | "locked", title, sub, retry } or null. */
export function emptyState(state) {
  if (state.open) {
    const sg = state.songs;
    if (!state.open.owned) return { kind: "locked", title: "Spotify doesn't share this playlist's songs", sub: "Only playlists you own or collaborate on can be opened. You can still play this one from the start, or shuffled." };
    if (sg.error) return { kind: "error", title: errorText(sg.error, sg.retryAfter), retry: true };
    if (sg.loading && !sg.items.length) return { kind: "loading", title: "Loading songs…" };
    if (!sg.items.length) return { kind: "empty", title: "This playlist is empty" };
    return null;
  }
  const lib = state.library;
  if (state.tab === "mine") {
    if (lib.error && !lib.playlists.length) return { kind: "error", title: errorText(lib.error, lib.retryAfter), retry: true };
    if (!lib.loaded) return { kind: "loading", title: "Loading your playlists…" };
    if (!lib.playlists.length) return { kind: "empty", title: "You have no playlists yet", sub: "Use the Search Spotify tab to find something to play." };
    if (!listRows(state).length) return { kind: "empty", title: `No playlist matches “${state.q.trim()}”`, sub: "Try the Search Spotify tab to look in all of Spotify." };
    return null;
  }
  const s = state.search;
  if (!queryReady(state.q)) return { kind: "hint", title: "Type at least 2 characters to search all of Spotify", sub: "Songs and playlists, 10 results per page" };
  if (s.error) return { kind: "error", title: errorText(s.error, s.retryAfter), retry: true };
  if (s.loading && !s.tracks.length && !s.playlists.length) return { kind: "loading", title: "Searching…" };
  if (!s.tracks.length && !s.playlists.length) return { kind: "empty", title: `No results for “${state.q.trim()}”`, sub: "Check the spelling, or try an artist or a song title." };
  return null;
}

/** The dim line above the list. */
export function captionFor(state) {
  if (state.open) {
    const sg = state.songs;
    return state.open.owned ? (sg.items.length ? `${songsText(sg.items.length)} shown${sg.hasMore ? ", more below" : ""}${canReorder(state) ? " · drag a song to reorder" : ""}` : "") : "Songs not shared by Spotify";
  }
  const lib = state.library;
  if (state.tab === "mine") {
    if (!lib.loaded) return "";
    const n = lib.playlists.length, shown = listRows(state).length;
    const tail = lib.stale ? " · could not refresh, showing the last list" : lib.partial ? " · only the first ones fit" : "";
    return (state.q.trim() ? `${shown} of ${n} playlists match, filtered on this computer` : `${n} playlist${n === 1 ? "" : "s"} · type to filter`) + tail;
  }
  const s = state.search;
  if (!queryReady(state.q)) return "Searches all of Spotify";
  if (s.loading) return "Searching…";
  const n = s.tracks.length + s.playlists.length;
  return n ? `${n} results${s.hasMore ? " so far" : ""}` : "";
}

/** Is this row the one that is playing? Songs by their title against the media status (it also follows what was started elsewhere); a playlist stays marked from the click. */
export function isPlayingRow(row, mediaTitle, playingKey) {
  if (row.kind === "playlist") return playingKey != null && row.key === playingKey;
  return !!mediaTitle && normalize(row.title) === normalize(mediaTitle);
}

// ---------- what the buttons send (spotify.control, always silent: the window has its own line) ----------

/** Play a row. `context` is the playlist the row is a song of (play it there, so the rest of the playlist follows). */
export function playPayload(row, context) {
  if (row.kind === "playlist") return { action: "play_uri", context_uri: row.uri, silent: true };
  if (row.kind === "track" && context) return { action: "play_uri", context_uri: context.uri, offset_uri: row.uri, silent: true };
  return { action: "play_uri", uri: row.uri, silent: true };
}
export const queuePayload = (row) => (row.canQueue ? { action: "queue_add", uri: row.uri, silent: true } : null);
/** Shuffle play of a playlist: shuffle on, then the playlist (the service handles them in order). */
export const shufflePayloads = (playlist) => [{ action: "shuffle", enabled: true, silent: true }, { action: "play_uri", context_uri: playlist.uri, silent: true }];
export const libraryPayload = (force = false) => ({ action: "library", ...(force ? { force: true } : {}), silent: true });

// ---------- reordering the songs of an open playlist (it edits the playlist itself, on every device) ----------

/** Can the songs of the open playlist be dragged into a new order? Only in a playlist you can edit, when the service has the permission. */
export const canReorder = (state) => !!(state.open && state.open.owned && state.songs.canReorder && state.songs.items.length > 1);
/** The spotify.control payload that moves the song at index `from` to where the song at index `to` is now, or null if it cannot. Positions are the playlist's own (a hidden local file keeps its place). */
export function movePayload(state, from, to) {
  const items = state.songs.items, it = items[from], other = items[to];
  if (!canReorder(state) || from === to || !it || !other || !Number.isInteger(it.pos) || !Number.isInteger(other.pos)) return null;
  return { action: "move_playlist_item", playlist_id: state.open.id, uri: it.uri, from_pos: it.pos, to_pos: other.pos, silent: true };
}
/** Shows the move at once: the song takes the other's place and every song it passed shifts one the other way, as Spotify will renumber them. Returns the song's new index. */
export function applyMove(state, from, to) {
  const items = state.songs.items, it = items[from], at = items[to].pos, dir = to > from ? 1 : -1;
  for (let k = from + dir; k !== to + dir; k += dir) items[k].pos -= dir;
  it.pos = at; items.splice(from, 1); items.splice(to, 0, it);
  return to;
}
/** The gap (0 = before the first row, n = after the last) the pointer is nearest, given the vertical middle of every row and the pointer's y. */
export function dropSlot(mids, y) { let s = 0; while (s < mids.length && y > mids[s]) s++; return s; }
/** Where the dragged row ends up when dropped in `slot`; null when that is where it already is. */
export function slotToIndex(from, slot) { const to = slot > from ? slot - 1 : slot; return to === from ? null : to; }

export const startedText = (row) => `Playing “${row.title}”`;
export const queuedText = (row) => `Added “${row.title}” to the queue`;
