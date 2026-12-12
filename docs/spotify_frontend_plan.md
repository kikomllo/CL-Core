# Spotify browser: front-end plan (web dashboard)

Status: written 2026-12-01; **phases F1-F6 are built and seen working against a fake of the service; F7 (the real service) waits for the backend** (`spotify_backend_plan.md`), see "Progress" at the end. The shape was decided in `spotify_search_plan.md` (a window opened from a playlist circle in the media widget, two tabs, no Liked Songs) and prototyped in a design canvas. This file is only the web page side. The Qt dashboard (`src/ui`) gets nothing: the web dashboard is the default.

## What it is, in the dashboard's terms

A normal dashboard window (`openWindow`, so it can be dragged, resized, **unpinned** into its own always-on-top window, zoomed and recoloured by the skin like the others), id `widget_spotify_browser`, title "Spotify Browser", default 520 x 620 design px. It has **no dock pill**: it is opened by a new fourth circle in the media widget (playlist icon, small arrow badge, on-dot while open). Everything is drawn in the dashboard unit (`calc(N * var(--u))`) and the orange palette of `01-tokens.css`, never a new colour, so the skins recolour it.

## The contract it consumes

Exactly the one in `spotify_backend_plan.md`; the page never imports anything of the service.

| Page does | Topic / action | Notes |
|---|---|---|
| Opens | subscribes `jarvis/sys/spotify_library` (retained: instant) and sends `spotify.control {action: "library"}` | the service answers from its cache if fresh |
| Refresh button | `library` with `force: true` | |
| Types in *Search Spotify* | `search {query, kinds: "track,playlist", offset, request_id}` after a **350 ms debounce**, at least 2 characters, Enter sends at once | answer on `jarvis/sys/spotify_search`; **only the answer whose `request_id` is the latest is used** |
| Opens a playlist | `playlist_tracks {playlist_id, offset, request_id}` | answer on `jarvis/sys/spotify_playlist`; a playlist that is not owned is **not asked for**: the page already knows (`owned` flag) and shows the "not shared" state |
| Cover or Play button of a playlist; a click on a song |  `play_uri {uri}` (a song) / `{context_uri}` (a playlist) / `{context_uri, offset_uri}` (a song inside its playlist) | always `silent: true` |
| `+` on a song | `queue_add {uri}` | playlists have no `+` |
| Shuffle play | `shuffle {enabled: true}` then `play_uri {context_uri}` | the service handles commands in order |
| Toast text | `jarvis/feedback` where `device == "spotify"` and `status == "error"` (and the success message of the last action) | the window is silent, its own line says what happened |

Two MQTT topics hold answers per request, so `spotify_search` and `spotify_playlist` go in `NO_REPLAY` of `clWebUI.py` (backend phase 3).

## Files

| File | What |
|---|---|
| `web/js/spotify-model.js` | **pure** (run under node): the window's state, applying the three answers (stale ones ignored, pages appended), the local playlist filter (case- and accent-insensitive: Portuguese names), the rows each tab shows, the `spotify.control` payload for play / queue / shuffle, error texts, small formatters. No DOM. |
| `web/js/spotify-browser.js` | the window (`spotifyWindow`) and its view: search box, tabs, list, drill-in, toast, keyboard. |
| `web/css/28-spotify-browser.css` | its styles (one file per UI part, joined by the server). |
| `assets/icons/` | new: `playlists.svg`, `search.svg`, `lock.svg`, `note.svg`, `arrow_up_right.svg`. |
| `web/js/media.js`, `web/css/10-media.css` | the fourth circle. |
| `web/js/ui.js` | `toggleWindowAnywhere(def)` + `shownAnywhere(def)`: a button in one window opens another, also from a floating window's page (where `openWindow` would fill the page). |
| `web/js/main.js`, `web/js/widget-main.js` | the window is registered (restore after a restart, pin back, unpin) although it has no dock pill. |
| `tests/test_webSpotify.py` | the model under node; wiring read as text; the stylesheet rules that keep the minimum size meaningful. |

## The window

```
┌ Spotify Browser                                   ⌖ ✕ ┐
│ (⌕ Filter your playlists                       ✕)     │   search pill (placeholder follows the tab)
│ [My playlists][Search Spotify]                  (⟳)   │   tabs-pill + refresh
│ 8 of 8 playlists · filtered on this computer          │   caption (dim)
│ ┌▣┐ Late Night Coding            ▶ ＋ ›               │   row: cover, title, sub, hover actions
│ └─┘ by you · 64 songs                                 │
│ ...                                                   │
└──────────────────────────────────────────────────────┘
```

- **My playlists:** the cached library, filtered locally on every keystroke (zero requests). Rows: cover, name, `by <owner> · N songs`, and on hover or focus: Play, Open (playlists you own or collaborate on) or a lock (Spotify won't share its songs; opening it shows why and still offers Play and Shuffle).
- **Search Spotify:** under 2 characters a hint; then Songs and Playlists groups (10 each, "more" button when the answer says `has_more`, which asks `offset + 10` and appends); songs get Play and `+`, playlists get Play and Open/lock.
- **Inside a playlist:** back button, cover, name, `by owner · N songs`, **Play** and **Shuffle play**; the songs below each with Play-from-here (`context_uri` + `offset_uri`, so the rest of the playlist follows) and `+`. A playlist the service says is `not_available` shows the same lock state.
- **Now playing:** a song row is marked when its title equals the title in `jarvis/sys/media_status`; a playlist row stays marked from the click until another thing is started from the window.
- **States, all written out:** loading, no result, "Spotify isn't answering" (no answer within 5 s: a *Try again* button), rate limited (with the wait), not signed in, no device (Spotify is started by the service; if that fails the toast says so).
- **Keyboard:** Down / Up move between rows, Enter plays, Shift+Enter adds a song to the queue, Esc clears the search, then goes back out of a playlist.
- **Remembered:** the tab (`saveUiState("spotify.tab")`); the window's size and place and whether it is open or unpinned are the dashboard's own (layout, `OPEN_KEY`, shell state).

## Minimum size and zoom

`.sb-scroll` (the list) is an **elastic region** (`ELASTIC` in `ui.js`): the window's minimum is the title bar, the search pill, the tabs and a few rows, never the list's length. Ellipsised titles do not set the width. All sizes in `--u`, so the global and per-window zoom just work. The unit-tested rules: the elastic entry exists, no fixed `minW`/`minH` in the new files, the stylesheet uses only palette variables.

## Covers

`<img loading="lazy" decoding="async">` of the `image` url the service picked (smallest at least 96 px, ~5-15 KB), over a placeholder (orange gradient with the `note.svg` glyph) that stays if the image is missing or fails (`onerror` removes the image). Nothing is cached by the page; the browser's HTTP cache does it. No CSP blocks `i.scdn.co`.

## Opening it from the media widget

`media.js` gets a fourth circle in `.m-tabs` (widened from 3 to 4 circles): playlist icon, the arrow badge (it opens a window, not a drawer), `.on` and the on-dot while the window is open or floating. Click: `toggleWindowAnywhere(spotifyWindow)`. Whether the media widget is pinned or floating changes only *where* the browser opens (in the dashboard, or as its own window); `shownAnywhere` follows both (`windows-changed` and the shell's floating list).

## Tests

- `test_webSpotify.py`, model under node: stale `request_id` ignored; pages appended and a new query replaces; library error keeps the old list as stale; filter (case, accents, owner, several words, empty); rows per tab and the group headings; play/queue/shuffle payloads (song, playlist, song inside a playlist); owned vs locked decides what a row offers; error texts; formatters (`1 song`, `64 songs`, `3:42`).
- Wiring as text: the window is in `main.js` and `widget-main.js`, the media circle calls `toggleWindowAnywhere`, `ELASTIC` has `.sb-scroll`, the three new topics are subscribed and `silent: true` is on every action, `NO_REPLAY` has the two per-request topics (once the backend lands).
- Live check, with the dashboard's hidden-window harness only (`JARVIS_SHELL_TEST`, see `docs/context/web-shell.md`, test hooks): open the window, screenshot each state. Never a visible window or the whole suite.

## Phases

1. **F1 Model + tests.** (S)
2. **F2 Window shell and *My playlists*:** window, search pill, tabs, library list, covers, play, states. (M)
3. **F3 The way in:** media circle, `toggleWindowAnywhere`, registration in `main.js` / `widget-main.js`. (S)
4. **F4 *Search Spotify*:** debounce, request ids, groups, "more", queue. (M)
5. **F5 Drill-in:** playlist songs, play-from-here, Shuffle, the locked state. (M)
6. **F6 Polish:** now-playing marker, toast from feedback, keyboard, minimum size. (S)
7. **F7 Against the real service** (needs the backend): the library from the real account, every state, the other machine, then `docs/context/` notes and the todo. (S)

## Progress

**2026-12-01, built (F1-F6), all against the contract, none against the real service:**

- `web/js/spotify-model.js` (pure) with `tests/test_webSpotify.py` (40 tests: the model under node, plus wiring and stylesheet rules). The tests found one real bug while writing them (a failed library answer with an empty list counted as a loaded library).
- `web/js/spotify-browser.js` and `web/css/28-spotify-browser.css`: both tabs, covers (placeholder + lazy image), the playlist drill-in, the locked state, "show more", toast from `jarvis/feedback`, keyboard (arrows, Enter, Shift+Enter, Esc), the remembered tab. A row's hover buttons are built when it is first pointed at or focused (a library can be 200 playlists), and the "now playing" bars are CSS, so the list costs no icons up front.
- The way in: the fourth circle in `media.js`, `toggleWindowAnywhere` / `shownAnywhere` in `ui.js` (also from a floating media widget), the window registered in `main.js` (`EXTRA`, no dock pill) and `widget-main.js`, `.sb-scroll` elastic in `ELASTIC`. Five new icons in `assets/icons/`.
- `config/actions.json`: the new `spotify.control` fields (`query`, `kinds`, `offset`, `request_id`, `playlist_id`, `context_uri`, `offset_uri`, `force`). **`ActionRouter` drops any field the schema does not list**, so without this the window's requests would reach the service empty; the running web server reads it at start (restart the ecosystem).
- Seen working, by screenshot, in the dashboard's hidden-window harness (`JARVIS_SHELL_TEST`) against a throwaway fake of the service (`data/scratch/fake_spotify_browse.py`, gitignored, answers the three topics with made-up data): the library list, the search with its two headings, the playlist drill-in with 12 songs, the locked state, the hover buttons, the media widget's fourth circle with its arrow badge. The screenshots found two bugs the DOM probes did not (`Element.append(null)` wrote the text "null" beside the hover buttons: now filtered and covered by a test; the locked playlist's subtitle was cut off by the buttons). **Harness notes:** a hidden window only paints after a wait, so use `JARVIS_SHELL_WAIT=3500` before the shot (800 ms gave stale frames); the test profile remembers the tab and open windows between runs; `ActionRouter` in the *running* web server predates the new schema, so the probe scripts redirect `bridge.act` to `bridge.pub("pc/spotify/control", ...)`.
- **Not checked at all:** clicking Play / Queue / Shuffle (nothing is listening yet, and the real service must not be told to shuffle the owner's music for a test), the floating-window case, the Linux machine, covers from real urls, the 5 s "Spotify isn't answering" state on a screen.

**The backend now exists and answers on the real account (see `spotify_backend_plan.md`, Progress); F7 is the window used for real:** reload the dashboard (the web server was restarted for the new `actions.json` fields), open the media widget's playlist circle, play and queue something, check the rate-limit and not-signed-in states, the page in a floating window, the other machine; `docs/context/` notes; then tick the todo item. Also not done: the Qt dashboard (`src/ui`) gets nothing; a voice "open the playlists" (`ui-control-model.js`); a "more songs" auto-load on scroll (a button for now).
