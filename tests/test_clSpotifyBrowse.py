"""src/utils/clSpotifyBrowse.py: what the Spotify Browser window asks of the service, with a fake spotipy client (no network, no Spotify).
The shapes are the real ones measured on the owner's account (docs/spotify_backend_plan.md, "Measured facts")."""
import os
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))
from unittest.mock import MagicMock  # noqa: E402

from utils import clSpotifyBrowse as B  # noqa: E402


class Fail(Exception):
    """Looks like spotipy's SpotifyException to the module (http_status, headers)."""

    def __init__(self, status, headers=None):
        super().__init__(f"http {status}")
        self.http_status, self.headers = status, headers or {}


def pl(i, owner="me", collab=False, total=3, images=None, snap="s1"):
    return {"id": f"p{i}", "uri": f"spotify:playlist:p{i}", "name": f"Playlist {i}", "owner": {"id": owner, "display_name": owner.title()},
            "collaborative": collab, "items": {"total": total}, "images": images, "snapshot_id": snap}


def track(i, **over):
    t = {"uri": f"spotify:track:t{i}", "name": f"Song {i}", "type": "track", "duration_ms": 1000 * i, "artists": [{"name": "A"}, {"name": "B"}],
         "album": {"name": "LP", "images": [{"url": "big", "width": 640}, {"url": "mid", "width": 300}, {"url": "tiny", "width": 64}]}}
    t.update(over)
    return t


@pytest.fixture
def clock():
    class Clock:
        now = 1000.0

        def __call__(self):
            return self.now
    return Clock()


@pytest.fixture
def sp():
    m = MagicMock()
    m.current_user.return_value = {"id": "me"}
    m.current_user_playlists.return_value = {"items": [pl(1), pl(2, owner="spotify"), pl(3, owner="ana", collab=True)], "total": 3, "next": None}
    m.search.return_value = {"tracks": {"items": [track(1), None, track(2)], "next": "x"}, "playlists": {"items": [None, pl(9, owner="zed")], "next": None}}
    m.playlist_items.return_value = {"items": [{"item": track(1)}, {"item": track(2, is_local=True)}, {"item": track(3, type="episode")}, {"item": None}, {"item": track(4)}], "next": None}
    return m


@pytest.fixture
def browser(sp, clock):
    return B.SpotifyBrowser(sp, clock=clock, wall=lambda: 5.0)


class TestUris:
    def test_only_real_spotify_uris_are_playable(self):
        assert B.uri_kind("spotify:track:abc123") == "track" and B.uri_kind("spotify:playlist:p1") == "playlist"
        for bad in (None, "", "http://x", "spotify:user:me", "spotify:track:", "spotify:track:a b", 5, "spotify:track:abc; rm"):
            assert B.uri_kind(bad) is None

    def test_a_song_a_playlist_and_a_song_inside_a_playlist(self):
        assert B.playback_args(uri="spotify:track:a") == {"uris": ["spotify:track:a"]}
        assert B.playback_args(context_uri="spotify:playlist:p") == {"context_uri": "spotify:playlist:p"}
        assert B.playback_args(context_uri="spotify:playlist:p", offset_uri="spotify:track:a") == {"context_uri": "spotify:playlist:p", "offset": {"uri": "spotify:track:a"}}

    def test_kinds_that_do_not_fit_are_refused(self):
        assert B.playback_args(uri="spotify:playlist:p") is None            # a playlist is not a song
        assert B.playback_args(context_uri="spotify:track:a") is None       # a song is not a context
        assert B.playback_args(offset_uri="spotify:track:a") is None        # an offset needs a context
        assert B.playback_args(uri="spotify:track:a", context_uri="spotify:playlist:p") is None
        assert B.playback_args(context_uri="spotify:playlist:p", offset_uri="spotify:playlist:q") is None
        assert B.playback_args() is None


class TestTrimming:
    def test_the_smallest_cover_that_is_big_enough(self):
        assert B.pick_image([{"url": "a", "width": 640}, {"url": "b", "width": 300}, {"url": "c", "width": 60}]) == "b"

    def test_only_small_pictures_give_the_largest(self):
        assert B.pick_image([{"url": "a", "width": 60}, {"url": "b", "width": 40}]) == "a"

    def test_a_mosaic_without_sizes_gives_its_first_url(self):
        assert B.pick_image([{"url": "mosaic", "width": None, "height": None}]) == "mosaic"

    def test_no_pictures_give_none(self):
        assert B.pick_image(None) is None and B.pick_image([]) is None and B.pick_image([{"width": 100}]) is None

    def test_a_playlist_row(self):
        r = B.trim_playlist(pl(1, images=[{"url": "u", "width": None}]), "me")
        assert r == {"id": "p1", "uri": "spotify:playlist:p1", "name": "Playlist 1", "owner": "Me", "mine": True, "owned": True, "collaborative": False, "count": 3, "image": "u", "snapshot_id": "s1"}

    def test_someone_elses_playlist_is_not_owned_unless_collaborative(self):
        assert B.trim_playlist(pl(2, owner="spotify"), "me")["owned"] is False
        r = B.trim_playlist(pl(3, owner="ana", collab=True), "me")
        assert r["owned"] is True and r["mine"] is False

    def test_the_count_is_items_total_with_the_old_name_as_a_fallback(self):
        old = pl(1)
        del old["items"]
        old["tracks"] = {"total": 7}
        assert B.trim_playlist(old, "me")["count"] == 7
        gone = pl(1)
        del gone["items"]
        assert B.trim_playlist(gone, "me")["count"] is None

    def test_null_and_broken_playlists_are_dropped(self):
        assert B.trim_playlist(None, "me") is None and B.trim_playlist({"name": "no id"}, "me") is None and B.trim_playlist("x", "me") is None

    def test_a_song_row(self):
        assert B.trim_track(track(2)) == {"uri": "spotify:track:t2", "title": "Song 2", "artist": "A, B", "album": "LP", "duration_ms": 2000, "image": "mid"}

    def test_local_files_episodes_and_nulls_are_not_songs(self):
        assert B.trim_track(None) is None and B.trim_track(track(1, is_local=True)) is None and B.trim_track(track(1, type="episode")) is None

    def test_a_playlist_row_is_read_from_item_and_from_an_old_track_object(self):
        assert B.trim_row({"item": track(1)})["uri"] == "spotify:track:t1"
        assert B.trim_row({"track": track(2)})["uri"] == "spotify:track:t2"
        assert B.trim_row({"track": True}) is None and B.trim_row({"item": None}) is None and B.trim_row(None) is None


class TestSearchRequest:
    def test_a_short_query_is_not_worth_asking(self):
        assert B.clean_request("a") is None and B.clean_request("  a ") is None and B.clean_request(None) is None

    def test_defaults_and_trimming(self):
        assert B.clean_request(" synth ") == {"query": "synth", "kinds": ("track", "playlist"), "offset": 0}

    def test_only_songs_and_playlists_can_be_asked_for(self):
        assert B.clean_request("ab", "track")["kinds"] == ("track",)
        assert B.clean_request("ab", "artist,album")["kinds"] == ("track", "playlist")

    def test_the_offset_is_a_whole_page_and_never_beyond_the_api(self):
        assert [B.clean_request("ab", None, o)["offset"] for o in (0, 7, 10, 25, -5, 5000, "x", None)] == [0, 0, 10, 20, 0, 1000, 0, 0]


class TestErrors:
    def test_each_failure_has_a_code(self):
        assert B.error_code(Fail(429, {"Retry-After": "7"})) == ("rate_limited", 7)
        assert B.error_code(Fail(429)) == ("rate_limited", 30)
        assert B.error_code(Fail(401)) == ("auth", 0)
        assert B.error_code(Fail(400)) == ("bad_request", 0)
        assert B.error_code(Fail(403), "not_available") == ("not_available", 0)
        assert B.error_code(ConnectionError("down")) == ("offline", 0)
        assert B.error_code(ValueError("x")) == ("error", 0)

    def test_a_real_spotipy_exception_is_understood(self):
        from spotipy.exceptions import SpotifyException
        assert B.error_code(SpotifyException(429, -1, "limit", headers={"Retry-After": "12"})) == ("rate_limited", 12)


class TestCache:
    def test_it_forgets_after_the_ttl(self, clock):
        c = B.TtlCache(5, 10, clock)
        c.set("k", 1)
        assert c.get("k") == 1
        clock.now += 11
        assert c.get("k") is None

    def test_it_drops_the_least_recently_used(self, clock):
        c = B.TtlCache(2, 100, clock)
        c.set("a", 1)
        c.set("b", 2)
        c.get("a")
        c.set("c", 3)
        assert c.get("b") is None and c.get("a") == 1 and c.get("c") == 3


class TestLibrary:
    def test_the_library_lists_my_playlists_with_who_owns_them(self, browser):
        r = browser.library()
        assert [(p["id"], p["mine"], p["owned"]) for p in r["playlists"]] == [("p1", True, True), ("p2", False, False), ("p3", False, True)]
        assert r["me"] == {"id": "me"} and r["total"] == 3 and r["fetched_at"] == 5.0 and "partial" not in r

    def test_a_second_ask_within_the_ttl_makes_no_request(self, browser, sp):
        browser.library()
        browser.library()
        assert sp.current_user_playlists.call_count == 1 and sp.current_user.call_count == 1

    def test_force_asks_again_and_so_does_a_stale_cache(self, browser, sp, clock):
        browser.library()
        browser.library(force=True)
        assert sp.current_user_playlists.call_count == 2
        clock.now += B.LIBRARY_TTL + 1
        browser.library()
        assert sp.current_user_playlists.call_count == 3

    def test_it_pages_until_there_is_no_next(self, browser, sp):
        sp.current_user_playlists.side_effect = [{"items": [pl(1)], "total": 2, "next": "n"}, {"items": [pl(2)], "total": 2, "next": None}]
        r = browser.library()
        assert [p["id"] for p in r["playlists"]] == ["p1", "p2"]
        assert [c.kwargs["offset"] for c in sp.current_user_playlists.call_args_list] == [0, 50]

    def test_it_stops_at_the_page_cap_and_says_so(self, browser, sp):
        sp.current_user_playlists.return_value = {"items": [pl(1)], "total": 9999, "next": "more"}
        r = browser.library()
        assert sp.current_user_playlists.call_count == B.LIBRARY_MAX_PAGES and r["partial"] is True

    def test_a_limit_reached_part_way_gives_what_there_is_marked_partial(self, sp, clock):
        answers = iter([True, False])
        b = B.SpotifyBrowser(sp, guard=lambda: next(answers), clock=clock)
        sp.current_user_playlists.return_value = {"items": [pl(1)], "total": 100, "next": "n"}
        r = b.library()
        assert r["partial"] is True and len(r["playlists"]) == 1 and sp.current_user_playlists.call_count == 1

    def test_blocked_by_the_rate_limit_makes_no_request(self, sp, clock):
        b = B.SpotifyBrowser(sp, guard=lambda: False, cooldown_left=lambda: 11.2, clock=clock)
        r = b.library()
        assert r == {"playlists": [], "error": "rate_limited", "retry_after": 12} and sp.current_user_playlists.call_count == 0

    def test_a_failed_refresh_keeps_the_last_list_marked_stale(self, browser, sp):
        browser.library()
        sp.current_user_playlists.side_effect = Fail(429, {"Retry-After": "9"})
        r = browser.library(force=True)
        assert r["stale"] is True and r["error"] == "rate_limited" and r["retry_after"] == 9 and len(r["playlists"]) == 3

    def test_a_first_failure_is_an_empty_list_with_the_error(self, browser, sp):
        sp.current_user.side_effect = Fail(401)
        assert browser.library() == {"playlists": [], "error": "auth"}

    def test_a_429_is_reported_to_the_shared_cooldown(self, sp, clock):
        seen = []
        b = B.SpotifyBrowser(sp, note_429=seen.append, clock=clock)
        sp.current_user_playlists.side_effect = Fail(429, {"Retry-After": "3"})
        b.library()
        assert len(seen) == 1 and seen[0].http_status == 429

    def test_a_network_failure_is_offline(self, browser, sp):
        sp.current_user_playlists.side_effect = ConnectionError("no route")
        assert browser.library()["error"] == "offline"


class TestSearch:
    def test_one_page_of_songs_and_playlists(self, browser, sp):
        r = browser.search("synth", None, 0, "r1")
        assert r["request_id"] == "r1" and r["offset"] == 0 and r["has_more"] is True
        assert [t["uri"] for t in r["tracks"]] == ["spotify:track:t1", "spotify:track:t2"]
        assert [p["id"] for p in r["playlists"]] == ["p9"]
        sp.search.assert_called_once_with(q="synth", type="track,playlist", limit=10, offset=0)

    def test_the_limit_is_never_above_ten(self, browser, sp):
        browser.search("synth", None, 30, "r1")
        assert sp.search.call_args.kwargs["limit"] == 10 and sp.search.call_args.kwargs["offset"] == 30

    def test_my_own_playlist_in_a_result_is_marked_mine(self, browser, sp):
        sp.search.return_value = {"tracks": {"items": [], "next": None}, "playlists": {"items": [pl(5, owner="me")], "next": None}}
        assert browser.search("synth")["playlists"][0]["mine"] is True

    def test_a_short_query_is_a_bad_request_and_asks_nothing(self, browser, sp):
        r = browser.search("a", None, 0, "r2")
        assert r["error"] == "bad_request" and r["request_id"] == "r2" and sp.search.call_count == 0

    def test_a_repeated_page_comes_from_the_cache_with_the_new_request_id(self, browser, sp):
        browser.search("Synth", None, 0, "r1")
        again = browser.search("synth", None, 0, "r2")
        assert sp.search.call_count == 1 and again["request_id"] == "r2" and len(again["tracks"]) == 2

    def test_another_page_is_another_request(self, browser, sp):
        browser.search("synth", None, 0, "r1")
        browser.search("synth", None, 10, "r2")
        assert sp.search.call_count == 2

    def test_a_cached_page_expires(self, browser, sp, clock):
        browser.search("synth")
        clock.now += B.SEARCH_TTL + 1
        browser.search("synth")
        assert sp.search.call_count == 2

    def test_a_superseded_request_costs_nothing_and_publishes_nothing(self, browser, sp):
        assert browser.search("synth", None, 0, "r1", is_current=lambda: False) is None
        assert sp.search.call_count == 0

    def test_a_request_superseded_while_it_was_running_is_dropped_too(self, browser, sp):
        flags = iter([True, False])
        assert browser.search("synth", None, 0, "r1", is_current=lambda: next(flags)) is None
        assert sp.search.call_count == 1

    def test_blocked_by_the_rate_limit(self, sp, clock):
        b = B.SpotifyBrowser(sp, guard=lambda: False, cooldown_left=lambda: 4, clock=clock)
        r = b.search("synth", None, 0, "r1")
        assert r["error"] == "rate_limited" and r["retry_after"] == 4 and r["request_id"] == "r1" and sp.search.call_count == 0

    def test_a_failure_carries_the_request_id_and_is_not_cached(self, browser, sp):
        sp.search.side_effect = Fail(401)
        assert browser.search("synth", None, 0, "r1")["error"] == "auth"
        sp.search.side_effect = None
        assert "error" not in browser.search("synth", None, 0, "r2")


class TestPlaylistTracks:
    def test_the_songs_of_a_playlist_you_own(self, browser, sp):
        browser.library()
        r = browser.playlist_tracks("p1", 0, "r1")
        assert [t["uri"] for t in r["items"]] == ["spotify:track:t1", "spotify:track:t4"]       # the local file, the episode and the null are dropped
        assert r["has_more"] is False and r["request_id"] == "r1" and r["playlist_id"] == "p1"
        sp.playlist_items.assert_called_once_with("p1", limit=50, offset=0)

    def test_next_offset_counts_the_raw_rows_not_the_kept_songs(self, browser):
        browser.library()
        r = browser.playlist_tracks("p1", 0, "r1")
        assert r["next_offset"] == 5 and len(r["items"]) == 2

    def test_a_playlist_spotify_does_not_share_is_not_asked_for(self, browser, sp):
        browser.library()
        r = browser.playlist_tracks("p2", 0, "r1")
        assert r["error"] == "not_available" and sp.playlist_items.call_count == 0

    def test_a_collaborative_playlist_is_asked_for(self, browser, sp):
        browser.library()
        browser.playlist_tracks("p3", 0, "r1")
        assert sp.playlist_items.call_count == 1

    def test_an_unknown_playlist_is_asked_and_a_403_means_not_available(self, browser, sp):
        sp.playlist_items.side_effect = Fail(403)
        assert browser.playlist_tracks("zzz", 0, "r1")["error"] == "not_available"

    def test_the_same_page_is_cached_until_the_playlist_changes(self, browser, sp):
        browser.library()
        browser.playlist_tracks("p1", 0, "r1")
        browser.playlist_tracks("p1", 0, "r2")
        assert sp.playlist_items.call_count == 1
        sp.current_user_playlists.return_value = {"items": [pl(1, snap="s2")], "total": 1, "next": None}
        browser.library(force=True)
        browser.playlist_tracks("p1", 0, "r3")
        assert sp.playlist_items.call_count == 2

    def test_a_page_has_more_when_the_api_says_next(self, browser, sp):
        browser.library()
        sp.playlist_items.return_value = {"items": [{"item": track(1)}], "next": "n"}
        r = browser.playlist_tracks("p1", 50, "r1")
        assert r["has_more"] is True and r["offset"] == 50 and r["next_offset"] == 51

    def test_a_bad_id_is_refused(self, browser, sp):
        for bad in (None, "", "a/b", "x" * 80, 7):
            assert browser.playlist_tracks(bad, 0, "r")["error"] == "bad_request"
        assert sp.playlist_items.call_count == 0

    def test_superseded_and_blocked(self, browser, sp, clock):
        browser.library()
        assert browser.playlist_tracks("p1", 0, "r1", is_current=lambda: False) is None
        blocked = B.SpotifyBrowser(sp, guard=lambda: False, cooldown_left=lambda: 2, clock=clock)
        assert blocked.playlist_tracks("p1", 0, "r2")["error"] == "rate_limited"
        assert sp.playlist_items.call_count == 0

    def test_each_song_carries_its_place_in_the_playlist_even_after_dropped_rows(self, browser, sp):
        browser.library()
        r = browser.playlist_tracks("p1", 0, "r1")
        assert [t["pos"] for t in r["items"]] == [0, 4]                  # the local file, the episode and the null kept their places

    def test_a_later_page_counts_from_its_offset(self, browser, sp):
        browser.library()
        assert [t["pos"] for t in browser.playlist_tracks("p1", 50, "r1")["items"]] == [50, 54]

    def test_an_edit_made_here_makes_the_next_read_fresh(self, browser, sp):
        browser.library()
        browser.playlist_tracks("p1", 0, "r1")
        browser.note_snapshot("p1", "snap-new")
        browser.playlist_tracks("p1", 0, "r2")
        assert sp.playlist_items.call_count == 2
