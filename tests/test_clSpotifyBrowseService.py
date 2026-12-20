"""The Spotify service's side of the Spotify Browser window (src/clSpotify.py): play_uri, queue_add, waiting for a device, the shared 429 cooldown and
`handle_browse`, the listener's branch for the window's reads. The reads themselves are tested in test_clSpotifyBrowse.py."""
import asyncio
import json
import os
import sys
import types

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'src')))
from unittest.mock import patch, MagicMock, AsyncMock


@pytest.fixture(autouse=True)
def no_local_client(mocker):
    """A test run must never press a button on the real Spotify client of the dev machine."""
    mocker.patch("clSpotify.send_spotify_command", return_value=False)
    mocker.patch("clSpotify.set_spotify_shuffle", return_value=False)
    mocker.patch("clSpotify.set_spotify_repeat", return_value=False)
    mocker.patch("clSpotify.seek_spotify", return_value=False)


@pytest.fixture(autouse=True)
def isolated_lyrics_cache(mocker, tmp_path):
    mocker.patch("clSpotify.LYRICS_CACHE_DIR", str(tmp_path / "lyrics_cache"))


@pytest.fixture
def manager():
    with patch.dict(os.environ, {"SPOTIPY_CLIENT_ID": "dummy", "SPOTIPY_CLIENT_SECRET": "dummy", "SPOTIPY_REDIRECT_URI": "dummy", "LYRICS_YTMUSIC_ENABLED": "0"}):
        with patch('spotipy.SpotifyOAuth'), patch('spotipy.Spotify'):
            from clSpotify import SpotifyManager
            m = SpotifyManager()
            m.DEVICE_POLL_SECONDS, m.DEVICE_WAIT_SECONDS = 0.01, 0.06
            return m


class Fail(Exception):
    def __init__(self, status, headers=None):
        super().__init__(f"http {status}")
        self.http_status, self.headers = status, headers or {}


class TestPlayUri:
    def test_a_song_is_played_on_the_active_device(self, manager, mocker):
        mocker.patch.object(manager, "_ensure_device_patient", return_value="dev")
        ok, _ = manager.execute_command("play_uri", uri="spotify:track:abc")
        assert ok is True
        manager.sp.start_playback.assert_called_once_with(device_id="dev", uris=["spotify:track:abc"])

    def test_a_playlist_from_one_of_its_songs(self, manager, mocker):
        mocker.patch.object(manager, "_ensure_device_patient", return_value="dev")
        manager.execute_command("play_uri", context_uri="spotify:playlist:p1", offset_uri="spotify:track:abc")
        manager.sp.start_playback.assert_called_once_with(device_id="dev", context_uri="spotify:playlist:p1", offset={"uri": "spotify:track:abc"})

    def test_a_uri_of_the_wrong_kind_never_reaches_the_player(self, manager, mocker):
        ensure = mocker.patch.object(manager, "_ensure_device_patient", return_value="dev")
        for kwargs in ({"uri": "spotify:playlist:p1"}, {"uri": "http://x"}, {"context_uri": "spotify:track:abc"}, {"offset_uri": "spotify:track:abc"}, {}):
            ok, msg = manager.execute_command("play_uri", **kwargs)
            assert ok is False and "not something I can play" in msg
        assert manager.sp.start_playback.call_count == 0 and ensure.call_count == 0

    def test_no_device_even_after_waiting_is_an_error(self, manager, mocker):
        mocker.patch.object(manager, "_ensure_device_patient", return_value=None)
        ok, msg = manager.execute_command("play_uri", uri="spotify:track:abc")
        assert ok is False and "not active" in msg and manager.sp.start_playback.call_count == 0

    def test_playing_marks_the_local_state_so_the_status_does_not_lag(self, manager, mocker):
        mocker.patch.object(manager, "_ensure_device_patient", return_value="dev")
        manager.execute_command("play_uri", uri="spotify:track:abc")
        assert manager._local_playing_state is True


class TestQueueAdd:
    def test_a_song_is_queued_and_the_loaded_queue_refreshed(self, manager, mocker):
        mocker.patch.object(manager, "_ensure_device_patient", return_value="dev")
        manager.queue.loaded = True
        refresh = mocker.patch.object(manager, "refresh_queue", return_value=True)
        ok, _ = manager.execute_command("queue_add", uri="spotify:track:abc")
        assert ok is True
        manager.sp.add_to_queue.assert_called_once_with("spotify:track:abc", device_id="dev")
        refresh.assert_called_once()

    def test_a_queue_nobody_asked_for_is_not_fetched(self, manager, mocker):
        mocker.patch.object(manager, "_ensure_device_patient", return_value="dev")
        refresh = mocker.patch.object(manager, "refresh_queue")
        manager.execute_command("queue_add", uri="spotify:track:abc")
        assert refresh.call_count == 0

    def test_only_songs_can_be_queued(self, manager, mocker):
        mocker.patch.object(manager, "_ensure_device_patient", return_value="dev")
        ok, msg = manager.execute_command("queue_add", uri="spotify:playlist:p1")
        assert ok is False and "song" in msg and manager.sp.add_to_queue.call_count == 0


class TestWaitingForTheDevice:
    def test_an_active_device_needs_no_waiting(self, manager, mocker):
        mocker.patch.object(manager, "_ensure_active_device", return_value="dev")
        assert manager._ensure_device_patient() == "dev"
        assert manager.sp.devices.call_count == 0

    def test_the_device_that_shows_up_a_moment_after_the_wake_up_is_found(self, manager, mocker):
        mocker.patch.object(manager, "_ensure_active_device", return_value=None)
        manager.sp.devices.side_effect = [{"devices": [{"id": "a", "is_active": False}]}, {"devices": [{"id": "a", "is_active": False}, {"id": "b", "is_active": True}]}]
        assert manager._ensure_device_patient() == "b"

    def test_it_gives_up_after_the_wait(self, manager, mocker):
        mocker.patch.object(manager, "_ensure_active_device", return_value=None)
        manager.sp.devices.return_value = {"devices": []}
        assert manager._ensure_device_patient() is None

    def test_it_does_not_ask_while_the_rate_limit_says_wait(self, manager, mocker):
        mocker.patch.object(manager, "_ensure_active_device", return_value=None)
        mocker.patch.object(manager, "_check_rate_limit", return_value=False)
        assert manager._ensure_device_patient() is None and manager.sp.devices.call_count == 0


class TestSharedCooldown:
    def test_a_429_sets_the_cooldown_for_every_caller(self, manager):
        manager._note_429(Fail(429, {"Retry-After": "7"}))
        assert 5 < manager._cooldown_left() <= 7 and manager._check_rate_limit() is False

    def test_a_missing_or_odd_retry_after_means_30_seconds(self, manager):
        manager._note_429(Fail(429))
        assert 28 < manager._cooldown_left() <= 30
        manager._note_429(Fail(429, {"Retry-After": "soon"}))
        assert 28 < manager._cooldown_left() <= 30

    def test_the_playback_poll_still_notes_a_429(self, manager):
        manager.sp.current_playback.side_effect = _spotipy_429()
        with pytest.raises(Exception):
            manager._get_current_playback(force_refresh=True)
        assert manager._cooldown_left() > 0

    def test_a_429_from_a_command_is_noted_too(self, manager, mocker):
        mocker.patch.object(manager, "_ensure_device_patient", return_value="dev")
        manager.sp.start_playback.side_effect = _spotipy_429()
        ok, _ = manager.execute_command("play_uri", uri="spotify:track:abc")
        assert ok is False and manager._cooldown_left() > 0


def _spotipy_429():
    from spotipy.exceptions import SpotifyException
    return SpotifyException(429, -1, "limit", headers={"Retry-After": "9"})


def published(client):
    return [(c.args[0], json.loads(c.args[1]), c.kwargs.get("retain", False)) for c in client.publish.call_args_list]


class TestHandleBrowse:
    @pytest.mark.asyncio
    async def test_the_library_is_published_retained_on_its_topic(self, manager, mocker):
        import clSpotify
        mocker.patch.object(manager.browser, "library", return_value={"playlists": [{"id": "p1"}], "total": 1})
        client = MagicMock(publish=AsyncMock())
        await clSpotify.handle_browse(manager, client, {"action": "library", "force": True})
        manager.browser.library.assert_called_once_with(True)
        assert published(client) == [("jarvis/sys/spotify_library", {"playlists": [{"id": "p1"}], "total": 1}, True)]

    @pytest.mark.asyncio
    async def test_a_failure_with_nothing_to_show_is_not_retained(self, manager, mocker):
        import clSpotify
        mocker.patch.object(manager.browser, "library", return_value={"playlists": [], "error": "auth"})
        client = MagicMock(publish=AsyncMock())
        await clSpotify.handle_browse(manager, client, {"action": "library"})
        assert published(client)[0][2] is False

    @pytest.mark.asyncio
    async def test_a_stale_list_after_a_failed_refresh_is_still_retained(self, manager, mocker):
        import clSpotify
        mocker.patch.object(manager.browser, "library", return_value={"playlists": [{"id": "p1"}], "stale": True, "error": "offline"})
        client = MagicMock(publish=AsyncMock())
        await clSpotify.handle_browse(manager, client, {"action": "library"})
        assert published(client)[0][2] is True

    @pytest.mark.asyncio
    async def test_a_search_answers_on_its_own_topic_with_the_request_id_and_is_not_retained(self, manager):
        import clSpotify
        manager.sp.current_user.return_value = {"id": "me"}
        manager.sp.search.return_value = {"tracks": {"items": [{"uri": "spotify:track:t1", "name": "S", "type": "track", "artists": [], "album": {}}], "next": None}, "playlists": {"items": [None], "next": None}}
        client = MagicMock(publish=AsyncMock())
        await clSpotify.handle_browse(manager, client, {"action": "search", "query": "synth", "kinds": "track,playlist", "offset": 0, "request_id": "r7"})
        [(topic, answer, retain)] = published(client)
        assert topic == "jarvis/sys/spotify_search" and retain is False and answer["request_id"] == "r7" and answer["tracks"][0]["title"] == "S"

    @pytest.mark.asyncio
    async def test_a_search_typed_over_while_it_ran_publishes_nothing(self, manager):
        import clSpotify
        manager.sp.current_user.return_value = {"id": "me"}

        def slow_search(**kwargs):
            manager.browse_latest["search"] = "r2"                     # the next keystroke's request arrived while this one was running
            return {"tracks": {"items": [], "next": None}, "playlists": {"items": [], "next": None}}
        manager.sp.search.side_effect = slow_search
        client = MagicMock(publish=AsyncMock())
        await clSpotify.handle_browse(manager, client, {"action": "search", "query": "synth", "request_id": "r1"})
        assert published(client) == []

    @pytest.mark.asyncio
    async def test_a_playlists_songs_answer_on_their_own_topic(self, manager, mocker):
        import clSpotify
        mocker.patch.object(manager.browser, "playlist_tracks", return_value={"request_id": "r3", "items": []})
        client = MagicMock(publish=AsyncMock())
        await clSpotify.handle_browse(manager, client, {"action": "playlist_tracks", "playlist_id": "p1", "offset": 0, "request_id": "r3"})
        assert published(client) == [("jarvis/sys/spotify_playlist", {"request_id": "r3", "items": [], "can_reorder": True}, False)]

    @pytest.mark.asyncio
    async def test_a_crash_in_a_read_is_logged_not_raised(self, manager, mocker):
        import clSpotify
        mocker.patch.object(manager.browser, "library", side_effect=RuntimeError("boom"))
        client = MagicMock(publish=AsyncMock())
        await clSpotify.handle_browse(manager, client, {"action": "library"})
        assert published(client) == []

    def test_the_three_reads_are_the_browse_actions_and_playback_is_not(self):
        import clSpotify
        assert set(clSpotify.BROWSE_ACTIONS) == {"library", "search", "playlist_tracks"}


class TestWiring:
    def test_the_per_request_answers_are_not_replayed_to_a_new_page(self):
        text = open(os.path.join(os.path.dirname(__file__), "..", "src", "clWebUI.py"), encoding="utf-8").read()
        line = next(l for l in text.splitlines() if l.startswith("NO_REPLAY"))
        assert "jarvis/sys/spotify_search" in line and "jarvis/sys/spotify_playlist" in line and "spotify_library" not in line

    def test_the_actions_schema_carries_what_the_window_sends(self):
        schema = json.load(open(os.path.join(os.path.dirname(__file__), "..", "config", "actions.json"), encoding="utf-8"))["spotify"]["control"]["schema"]
        for field in ("query", "kinds", "offset", "request_id", "playlist_id", "context_uri", "offset_uri", "force", "uri"):
            assert field in schema, field

    def test_the_listener_passes_the_new_fields_and_refreshes_the_status_after_play_uri(self):
        text = open(os.path.join(os.path.dirname(__file__), "..", "src", "clSpotify.py"), encoding="utf-8").read()
        assert 'context_uri=payload.get("context_uri")' in text and 'offset_uri=payload.get("offset_uri")' in text
        assert '"play_queue_item", "play_uri"]' in text

    @pytest.mark.asyncio
    async def test_a_playlists_songs_say_whether_they_may_be_reordered(self, manager, mocker, tmp_path):
        import clSpotify
        mocker.patch.object(manager.browser, "playlist_tracks", return_value={"request_id": "r1", "items": [], "has_more": False})
        client = MagicMock(publish=AsyncMock())
        manager.write_cache_path = str(tmp_path / "none")
        await clSpotify.handle_browse(manager, client, {"action": "playlist_tracks", "playlist_id": "p1", "request_id": "r1"})
        (tmp_path / "token").write_text("{}")
        manager.write_cache_path = str(tmp_path / "token")
        await clSpotify.handle_browse(manager, client, {"action": "playlist_tracks", "playlist_id": "p1", "request_id": "r2"})
        assert [a["can_reorder"] for _, a, _ in published(client)] == [False, True]
