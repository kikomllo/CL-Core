"""The Spotify Browser window: its pure logic (web/js/spotify-model.js) run under node, and how the pieces are wired (read as text).
The service it talks to is docs/spotify_backend_plan.md; the window is docs/spotify_frontend_plan.md."""
import json
import os
import re
import shutil
import subprocess

import pytest

from webcss import web_css

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
MODEL = os.path.join(ROOT, "web", "js", "spotify-model.js").replace("\\", "/")


def run(body):
    """Runs `body` (JS using M = the model); the last console.log is the result, as JSON."""
    script = f'import * as M from "file:///{MODEL}";\n' + body
    out = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


LIB = """const lib = [
  {id: "a", uri: "spotify:playlist:a", name: "Late Night Coding", owner: "Me", owned: true, mine: true, count: 64},
  {id: "b", uri: "spotify:playlist:b", name: "Música Boa", owner: "Me", owned: true, mine: true, count: 1},
  {id: "c", uri: "spotify:playlist:c", name: "Discover Weekly", owner: "Spotify", owned: false, count: 30},
  {id: "d", uri: "spotify:playlist:d", name: "Road Trip", owner: "Ana", owned: true, mine: false, count: 87}];"""


@needs_node
class TestLibrary:
    def test_the_library_is_taken_from_the_answer(self):
        assert run(LIB + 'const s = M.createState(); M.applyLibrary(s, {playlists: lib, fetched_at: 5}); console.log(JSON.stringify([s.library.loaded, s.library.playlists.length, s.library.fetchedAt]))') == [True, 4, 5]

    def test_a_failed_refresh_keeps_the_last_list_and_says_it_is_stale(self):
        r = run(LIB + """const s = M.createState(); M.applyLibrary(s, {playlists: lib});
          M.applyLibrary(s, {playlists: [], error: "rate_limited", retry_after: 7, stale: true});
          console.log(JSON.stringify([s.library.playlists.length, s.library.error, s.library.stale, s.library.retryAfter]))""")
        assert r == [4, "rate_limited", True, 7]

    def test_an_error_with_nothing_to_show_is_not_a_loaded_library(self):
        r = run('const s = M.createState(); M.applyLibrary(s, {playlists: [], error: "auth"}); console.log(JSON.stringify([s.library.loaded, M.emptyState(s).kind]))')
        assert r == [False, "error"]

    def test_no_answer_in_time_becomes_the_service_is_silent_unless_something_arrived(self):
        assert run('const s = M.createState(); const a = M.libraryTimedOut(s); console.log(JSON.stringify([a, s.library.error]))') == [True, "silent"]
        assert run(LIB + 'const s = M.createState(); M.applyLibrary(s, {playlists: lib}); console.log(JSON.stringify([M.libraryTimedOut(s), s.library.error]))') == [False, None]

    def test_null_entries_are_dropped(self):
        assert run('const s = M.createState(); M.applyLibrary(s, {playlists: [null, {id: "a", name: "A"}, {name: "no id"}]}); console.log(s.library.playlists.length)') == 1


@needs_node
class TestFilter:
    def test_it_ignores_case_and_accents(self):
        assert run(LIB + 'console.log(JSON.stringify(M.filterPlaylists(lib, "MUSICA").map(p => p.id)))') == ["b"]

    def test_every_word_must_appear_in_the_name_or_the_owner(self):
        assert run(LIB + 'console.log(JSON.stringify([M.filterPlaylists(lib, "road ana").map(p => p.id), M.filterPlaylists(lib, "road me").map(p => p.id)]))') == [["d"], []]

    def test_nothing_typed_shows_everything(self):
        assert run(LIB + 'console.log(M.filterPlaylists(lib, "   ").length)') == 4

    def test_the_my_playlists_rows_follow_the_text_and_say_when_none_match(self):
        r = run(LIB + """const s = M.createState(); M.applyLibrary(s, {playlists: lib}); s.q = "zzz";
          console.log(JSON.stringify([M.listRows(s).length, M.emptyState(s).title, M.captionFor(s)]))""")
        assert r[0] == 0 and "zzz" in r[1] and r[2].startswith("0 of 4")


@needs_node
class TestSearch:
    def test_a_short_query_asks_nothing_and_clears_the_results(self):
        r = run('const s = M.createState("spotify"); s.search.tracks = [{uri: "x"}]; const a = M.beginSearch(s, "a"); console.log(JSON.stringify([a, s.search.tracks.length, s.search.reqId]))')
        assert r == [None, 0, None]

    def test_a_query_gets_its_own_request_id(self):
        r = run('const s = M.createState("spotify"); const a = M.beginSearch(s, " synth "), b = M.beginSearch(s, "synthw"); console.log(JSON.stringify([a, b.request_id !== a.request_id]))')
        assert r[0] == {"query": "synth", "kinds": "track,playlist", "offset": 0, "request_id": "r1"} and r[1] is True

    def test_an_answer_for_an_older_request_is_ignored(self):
        r = run("""const s = M.createState("spotify"); const a = M.beginSearch(s, "synth"); const b = M.beginSearch(s, "synthw");
          const old = M.applySearch(s, {request_id: a.request_id, tracks: [{uri: "old", title: "Old"}]});
          const now = M.applySearch(s, {request_id: b.request_id, tracks: [{uri: "new", title: "New"}]});
          console.log(JSON.stringify([old, now, s.search.tracks.map(t => t.uri)]))""")
        assert r == [False, True, ["new"]]

    def test_the_next_page_is_added_without_repeats_and_a_new_query_replaces(self):
        r = run("""const s = M.createState("spotify"); let a = M.beginSearch(s, "synth");
          M.applySearch(s, {request_id: a.request_id, offset: 0, has_more: true, tracks: [{uri: "1"}, {uri: "2"}]});
          a = M.beginSearch(s, "synth", 10);
          M.applySearch(s, {request_id: a.request_id, offset: 10, has_more: false, tracks: [{uri: "2"}, {uri: "3"}]});
          const added = s.search.tracks.map(t => t.uri);
          a = M.beginSearch(s, "other"); M.applySearch(s, {request_id: a.request_id, offset: 0, tracks: [{uri: "9"}]});
          console.log(JSON.stringify([added, s.search.hasMore, s.search.tracks.map(t => t.uri)]))""")
        assert r == [["1", "2", "3"], False, ["9"]]

    def test_the_rows_have_songs_and_playlists_under_headings(self):
        r = run("""const s = M.createState("spotify"); s.q = "synth"; const a = M.beginSearch(s, "synth");
          M.applySearch(s, {request_id: a.request_id, tracks: [{uri: "t", title: "Song", artist: "Band", album: "LP", duration_ms: 222000}], playlists: [{id: "p", uri: "pl", name: "Mix", owner: "X", count: 1}]});
          console.log(JSON.stringify(M.listRows(s).map(r => [r.kind, r.title, r.sub, r.meta])))""")
        assert r == [["head", "Songs", None, None], ["song", "Song", "Band · LP", "3:42"], ["head", "Playlists", None, None], ["playlist", "Mix", "by X · 1 song", ""]]

    def test_a_service_error_is_shown_with_a_retry(self):
        r = run("""const s = M.createState("spotify"); s.q = "synth"; const a = M.beginSearch(s, "synth");
          M.applySearch(s, {request_id: a.request_id, error: "rate_limited", retry_after: 12}); const e = M.emptyState(s);
          console.log(JSON.stringify([e.kind, e.retry, e.title]))""")
        assert r[0] == "error" and r[1] is True and "12s" in r[2]

    def test_the_hint_shows_until_there_are_two_characters(self):
        assert run('const s = M.createState("spotify"); s.q = "a"; console.log(JSON.stringify(M.emptyState(s).kind))') == "hint"


@needs_node
class TestPlaylistSongs:
    def test_a_playlist_you_own_is_asked_for_its_songs(self):
        r = run(LIB + 'const s = M.createState(); const a = M.beginSongs(s, M.playlistRow(lib[0])); console.log(JSON.stringify([a, s.open.id]))')
        assert r[0]["playlist_id"] == "a" and r[0]["request_id"] == "r1" and r[1] == "a"

    def test_a_playlist_spotify_does_not_share_is_not_asked_for_and_the_state_says_why(self):
        r = run(LIB + 'const s = M.createState(); const a = M.beginSongs(s, M.playlistRow(lib[2])); console.log(JSON.stringify([a, M.emptyState(s).kind, M.captionFor(s)]))')
        assert r == [None, "locked", "Songs not shared by Spotify"]

    def test_the_songs_are_listed_and_a_stale_answer_ignored(self):
        r = run(LIB + """const s = M.createState(); const a = M.beginSongs(s, M.playlistRow(lib[0]));
          const stale = M.applySongs(s, {request_id: "r99", items: [{uri: "x"}]});
          M.applySongs(s, {request_id: a.request_id, items: [{uri: "t1", title: "One", artist: "A", duration_ms: 61000}], has_more: true});
          console.log(JSON.stringify([stale, M.songRows(s).map(r => [r.kind, r.num, r.title, r.meta]), s.songs.hasMore]))""")
        assert r == [False, [["track", 1, "One", "1:01"]], True]

    def test_the_next_page_starts_where_the_service_says_not_after_the_songs_shown(self):
        # the service drops local files and episodes, so 50 rows can be 47 songs: counting the songs would ask for rows already seen
        r = run(LIB + """const s = M.createState(); let a = M.beginSongs(s, M.playlistRow(lib[0]));
          M.applySongs(s, {request_id: a.request_id, offset: 0, next_offset: 50, has_more: true, items: [{uri: "t1"}, {uri: "t2"}]});
          const first = s.songs.nextOffset; a = M.beginSongs(s, s.open, s.songs.nextOffset);
          M.applySongs(s, {request_id: a.request_id, offset: 50, has_more: false, items: [{uri: "t3"}]});
          console.log(JSON.stringify([first, a.offset, s.songs.items.length, s.songs.nextOffset]))""")
        assert r == [50, 50, 3, 51]            # no next_offset in the second answer: offset + items

    def test_going_back_forgets_the_playlist(self):
        assert run(LIB + 'const s = M.createState(); M.beginSongs(s, M.playlistRow(lib[0])); M.closePlaylist(s); console.log(JSON.stringify([s.open, s.songs.reqId]))') == [None, None]

    def test_not_available_from_the_service_is_an_error_with_a_retry(self):
        r = run(LIB + """const s = M.createState(); const a = M.beginSongs(s, M.playlistRow(lib[0]));
          M.applySongs(s, {request_id: a.request_id, error: "offline"}); console.log(JSON.stringify([M.emptyState(s).kind, M.emptyState(s).retry]))""")
        assert r == ["error", True]


@needs_node
class TestRowsAndActions:
    def test_a_row_offers_open_only_for_a_playlist_whose_songs_are_shared(self):
        r = run(LIB + 'console.log(JSON.stringify(lib.map(p => { const r = M.playlistRow(p); return [r.canOpen, r.locked, r.canQueue]; })))')
        assert r == [[True, False, False], [True, False, False], [False, True, False], [True, False, False]]

    def test_the_subtitle_says_you_for_yours_and_the_owner_otherwise(self):
        assert run(LIB + 'console.log(JSON.stringify(lib.map(M.playlistSub)))') == ["by you · 64 songs", "by you · 1 song", "by Spotify · 30 songs", "by Ana · 87 songs"]

    def test_playing_a_playlist_a_song_and_a_song_inside_a_playlist(self):
        r = run(LIB + """const pl = M.playlistRow(lib[0]);
          console.log(JSON.stringify([M.playPayload(pl), M.playPayload(M.songRow({uri: "spotify:track:1", title: "S"})),
            M.playPayload(M.trackRow({uri: "spotify:track:2", title: "T"}, 0), pl)]))""")
        assert r == [{"action": "play_uri", "context_uri": "spotify:playlist:a", "silent": True},
                     {"action": "play_uri", "uri": "spotify:track:1", "silent": True},
                     {"action": "play_uri", "context_uri": "spotify:playlist:a", "offset_uri": "spotify:track:2", "silent": True}]

    def test_only_songs_can_be_queued(self):
        r = run(LIB + 'console.log(JSON.stringify([M.queuePayload(M.playlistRow(lib[0])), M.queuePayload(M.songRow({uri: "u", title: "S"}))]))')
        assert r == [None, {"action": "queue_add", "uri": "u", "silent": True}]

    def test_shuffle_play_turns_shuffle_on_then_plays_the_playlist(self):
        r = run(LIB + 'console.log(JSON.stringify(M.shufflePayloads(M.playlistRow(lib[0]))))')
        assert r == [{"action": "shuffle", "enabled": True, "silent": True}, {"action": "play_uri", "context_uri": "spotify:playlist:a", "silent": True}]

    def test_every_payload_is_silent(self):
        r = run(LIB + """const pl = M.playlistRow(lib[0]);
          console.log(JSON.stringify([M.libraryPayload(), M.libraryPayload(true), M.playPayload(pl), M.queuePayload(M.songRow({uri: "u", title: "S"})), ...M.shufflePayloads(pl)].map(p => p.silent === true)))""")
        assert all(r)

    def test_the_library_refresh_is_forced_only_by_the_button(self):
        assert run("console.log(JSON.stringify([M.libraryPayload(), M.libraryPayload(true)]))") == [{"action": "library", "silent": True}, {"action": "library", "force": True, "silent": True}]

    def test_a_song_is_marked_by_its_title_and_a_playlist_by_the_click(self):
        r = run(LIB + """const song = M.songRow({uri: "u", title: "Neon Harbor"}), pl = M.playlistRow(lib[0]);
          console.log(JSON.stringify([M.isPlayingRow(song, "neon harbor", null), M.isPlayingRow(song, "Other", null), M.isPlayingRow(song, "", null),
            M.isPlayingRow(pl, "x", pl.key), M.isPlayingRow(pl, "x", null)]))""")
        assert r == [True, False, False, True, False]


@needs_node
class TestTexts:
    def test_error_texts(self):
        r = run('console.log(JSON.stringify(["rate_limited", "no_device", "auth", "offline", "not_available", "silent", "weird"].map((c) => M.errorText(c, 0))))')
        assert len(set(r)) == len(r) and all(r)

    def test_formatters(self):
        assert run('console.log(JSON.stringify([M.songsText(1), M.songsText(64), M.durationText(222000), M.durationText(0), M.durationText(61000)]))') == ["1 song", "64 songs", "3:42", "0:00", "1:01"]

    def test_the_caption_follows_the_view(self):
        r = run(LIB + """const s = M.createState(); const a = [M.captionFor(s)];
          M.applyLibrary(s, {playlists: lib}); a.push(M.captionFor(s)); s.q = "road"; a.push(M.captionFor(s));
          s.tab = "spotify"; s.q = ""; a.push(M.captionFor(s)); console.log(JSON.stringify(a))""")
        assert r == ["", "4 playlists · type to filter", "1 of 4 playlists match, filtered on this computer", "Searches all of Spotify"]


class TestWiring:
    ui = read("web", "js", "ui.js")
    media = read("web", "js", "media.js")
    view = read("web", "js", "spotify-browser.js")
    css = web_css()

    def test_the_window_is_known_to_the_dashboard_and_to_its_floating_pages(self):
        assert re.search(r'EXTRA = \[\{ def: spotifyWindow', read("web", "js", "main.js"))
        assert "spotifyWindow" in read("web", "js", "widget-main.js").split("const DEFS")[1].splitlines()[0]

    def test_the_media_widgets_fourth_circle_opens_it_as_a_window_not_a_drawer(self):
        assert "toggleWindowAnywhere(spotifyWindow)" in self.media and 'icon("playlists.svg"' in self.media
        assert "qBtn, lyBtn, avBtn, plBtn" in self.media

    def test_its_list_is_an_elastic_region_so_the_minimum_size_does_not_grow_with_the_rows(self):
        assert re.search(r'sel: "\.sb-scroll", w: \d+, h: \d+', self.ui)

    def test_it_asks_the_service_only_through_spotify_control_and_listens_on_the_three_answer_topics(self):
        assert 'bridge.act("spotify.control", payload)' in self.view
        for topic in ("jarvis/sys/spotify_library", "jarvis/sys/spotify_search", "jarvis/sys/spotify_playlist"):
            assert f'"{topic}"' in self.view
        assert "import" not in re.sub(r'^import .*$', "", self.view, flags=re.M).split("export const spotifyWindow")[0]       # nothing but the page's own modules

    def test_the_search_waits_for_the_typing_to_stop(self):
        assert "DEBOUNCE_MS = 350" in self.view and "setTimeout(runSearch, DEBOUNCE_MS)" in self.view

    def test_the_stylesheet_uses_only_the_dashboards_unit_and_palette(self):
        sheet = read("web", "css", "28-spotify-browser.css")
        assert not re.search(r"\d(px|rem|em)\b", re.sub(r"\d+px solid|1px solid|\b1px\b|\b2px\b|999px|\.\d+em|calc\([^)]*\)", "", sheet)), "sizes are calc(N * var(--u))"
        assert ".sb-scroll" in self.css

    def test_a_playlist_row_opens_on_its_text_and_plays_from_its_cover_and_its_play_button_a_song_plays_anywhere(self):
        row = re.search(r"function rowEl\(row\) \{(.*?)\n    \}\n", self.view, re.S).group(1)
        assert 'onclick: () => openPlaylist(row) }, text)' in row                           # the playlist's text: open it
        assert re.search(r'class: "sb-cover-btn".*onclick: \(\) => play\(row\)', row)       # its cover: play it
        assert 'roundBtn("play.svg", "Play", "play", () => play(row))' in row               # the play button on the right: play it
        assert 'onclick: () => play(row) }, lead, text)' in row                             # a song: a click anywhere plays it

    def test_a_row_never_appends_null_into_the_dom(self):
        # Element.append(null) writes the text "null" (seen live next to the hover buttons): the optional buttons are filtered out instead
        assert "acts.append(...[" in self.view and ".filter(Boolean))" in self.view
        assert not re.search(r"\.append\([^)]*null", self.view)

    def test_the_icons_it_uses_exist(self):
        for name in re.findall(r'(?:icon|roundBtn)\("([a-z_]+\.svg)"', self.view + self.media):
            assert os.path.exists(os.path.join(ROOT, "assets", "icons", name)), name


@needs_node
class TestReorderingSongs:
    OPEN = """const s = M.createState(); const pl = {id: "p", uri: "spotify:playlist:p", name: "P", owned: true, mine: true};
      const a = M.beginSongs(s, pl, 0);
      M.applySongs(s, {request_id: a.request_id, offset: 0, can_reorder: %s, items: [{uri: "u1", title: "1", pos: 0}, {uri: "u2", title: "2", pos: 1}, {uri: "u3", title: "3", pos: 4}, {uri: "u4", title: "4", pos: 5}]});"""

    def go(self, js, can="true"):
        return run(self.OPEN % can + js)

    def test_the_payload_names_the_playlist_the_song_and_both_places(self):
        r = self.go("console.log(JSON.stringify(M.movePayload(s, 0, 1)));")
        assert r == {"action": "move_playlist_item", "playlist_id": "p", "uri": "u1", "from_pos": 0, "to_pos": 1, "silent": True}

    def test_a_song_dropped_far_away_lands_on_the_real_place_of_the_row_it_took(self):
        r = self.go("console.log(JSON.stringify(M.movePayload(s, 3, 0)));")           # the last song to the top
        assert (r["uri"], r["from_pos"], r["to_pos"]) == ("u4", 5, 0)
        r = self.go("console.log(JSON.stringify(M.movePayload(s, 0, 2)));")           # the first down past a hidden local file: the third's place is 4
        assert (r["from_pos"], r["to_pos"]) == (0, 4)

    def test_nothing_moves_to_where_it_is_or_to_a_row_that_is_not_there(self):
        assert self.go("console.log(JSON.stringify([M.movePayload(s, 1, 1), M.movePayload(s, 1, 9), M.movePayload(s, -1, 1)]));") == [None, None, None]

    def test_without_the_permission_or_on_a_playlist_you_cannot_edit_nothing_moves(self):
        assert self.go("console.log(JSON.stringify([M.canReorder(s), M.movePayload(s, 0, 1)]));", "false") == [False, None]
        assert self.go("s.open.owned = false; console.log(JSON.stringify(M.canReorder(s)));") is False

    def test_a_playlist_of_one_song_has_nothing_to_reorder(self):
        assert self.go("s.songs.items.length = 1; console.log(JSON.stringify(M.canReorder(s)));") is False

    def test_a_move_down_shows_at_once_and_renumbers_like_spotify_does(self):
        r = self.go("const at = M.applyMove(s, 0, 2); console.log(JSON.stringify([at, s.songs.items.map(x => [x.uri, x.pos])]));")
        assert r == [2, [["u2", 0], ["u3", 3], ["u1", 4], ["u4", 5]]]

    def test_a_move_up_renumbers_the_songs_it_passed_one_place_down(self):
        r = self.go("const at = M.applyMove(s, 3, 1); console.log(JSON.stringify([at, s.songs.items.map(x => [x.uri, x.pos])]));")
        assert r == [1, [["u1", 0], ["u4", 1], ["u2", 2], ["u3", 5]]]

    def test_a_second_move_straight_after_still_names_the_right_places(self):
        r = self.go("M.applyMove(s, 0, 1); console.log(JSON.stringify(M.movePayload(s, 1, 0)));")      # u1 went below u2; dragging it back up
        assert (r["uri"], r["from_pos"], r["to_pos"]) == ("u1", 1, 0)

    def test_the_rows_know_their_index_and_place(self):
        assert self.go("console.log(JSON.stringify(M.songRows(s).map(x => [x.index, x.pos])));") == [[0, 0], [1, 1], [2, 4], [3, 5]]

    def test_the_caption_tells_how_to_reorder_only_when_it_can_be_done(self):
        assert "drag a song to reorder" in self.go("console.log(JSON.stringify(M.captionFor(s)));")
        assert "drag" not in self.go("console.log(JSON.stringify(M.captionFor(s)));", "false")


@needs_node
class TestDropPlace:
    def test_the_gap_is_the_one_before_the_first_row_whose_middle_is_below_the_pointer(self):
        assert run("console.log(JSON.stringify([-5, 10, 31, 59, 200].map(y => M.dropSlot([20, 40, 60], y))));") == [0, 0, 1, 2, 3]

    def test_dropping_where_the_song_already_is_is_no_move(self):
        assert run("console.log(JSON.stringify([M.slotToIndex(2, 2), M.slotToIndex(2, 3)]));") == [None, None]

    def test_a_drop_below_means_one_less_because_the_song_leaves_its_own_place(self):
        assert run("console.log(JSON.stringify([M.slotToIndex(0, 3), M.slotToIndex(3, 0), M.slotToIndex(1, 4)]));") == [2, 0, 3]


class TestDragWiring:
    def test_a_song_row_of_an_editable_playlist_can_be_dragged_and_the_click_that_ends_a_drag_is_swallowed(self):
        js = read("web", "js", "spotify-browser.js")
        assert 'addEventListener("pointerdown", (e) => dragStart(e, row, el))' in js and "M.canReorder(state)" in js
        assert "M.slotToIndex(d.row.index, d.slot)" in js and "ev.stopPropagation()" in js and "capture: true, once: true" in js

    def test_the_buttons_on_a_row_do_not_start_a_drag_and_escape_cancels_one(self):
        js = read("web", "js", "spotify-browser.js")
        assert 'e.target.closest(".sb-acts")' in js and 'if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); dragStop(); }' in js

    def test_the_keyboard_can_reorder_too(self):
        assert "e.altKey && (e.key" in read("web", "js", "spotify-browser.js")

    def test_a_refused_move_reloads_the_playlist(self):
        js = read("web", "js", "spotify-browser.js")
        assert "lastMoveAt" in js and 'action: "playlist_tracks"' in js.split("a refused move")[0].split("lastMoveAt = 0")[-1]

    def test_the_drop_line_and_the_dragged_row_are_styled(self):
        css = read("web", "css", "28-spotify-browser.css")
        assert ".sb-drop" in css and ".sb-row.dragging" in css and "position: relative; flex: 1" in css

    def test_the_up_next_drawer_has_no_reorder_arrows(self):
        media = read("web", "js", "media.js")
        assert "move_queue_item" not in media and "q-mv" not in media
