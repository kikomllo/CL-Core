import pytest
import asyncio
import os
import sys
import types
from datetime import datetime, timezone
from unittest.mock import MagicMock, AsyncMock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'src')))

import clTerminal
from clTerminal import (
    TerminalManager, _get_linux_media_state, _get_windows_media_state,
    _get_linux_spotify_state, _get_windows_spotify_state,
)


@pytest.fixture
def manager(mocker):
    mocker.patch.object(TerminalManager, "_load_shortcuts")
    m = TerminalManager()
    m.shortcuts = {"apps": {}, "folders": {}, "system_keywords": {}}
    return m


@pytest.fixture
def fake_windll(mocker):
    """ctypes.windll doesn't exist at all on non-Windows Python, so it must
    be injected (create=True) rather than just patched."""
    fake = MagicMock()
    mocker.patch("ctypes.windll", fake, create=True)
    return fake


class TestVolumeControlWindows:
    def test_sets_master_volume_via_pycaw(self, manager, mocker, fake_windll):
        mocker.patch("clTerminal.CURRENT_OS", "windows")
        fake_endpoint_volume = MagicMock()
        fake_audio_utilities = MagicMock()
        fake_audio_utilities.GetSpeakers.return_value.EndpointVolume = fake_endpoint_volume
        fake_pycaw_module = types.ModuleType("pycaw.pycaw")
        fake_pycaw_module.AudioUtilities = fake_audio_utilities
        mocker.patch.dict(sys.modules, {"pycaw": types.ModuleType("pycaw"), "pycaw.pycaw": fake_pycaw_module})

        success, msg = manager.execute_command("volume", level=40)

        assert success is True
        fake_endpoint_volume.SetMasterVolumeLevelScalar.assert_called_once_with(0.4, None)

    def test_clamps_level_to_0_100_range(self, manager, mocker, fake_windll):
        mocker.patch("clTerminal.CURRENT_OS", "windows")
        fake_endpoint_volume = MagicMock()
        fake_audio_utilities = MagicMock()
        fake_audio_utilities.GetSpeakers.return_value.EndpointVolume = fake_endpoint_volume
        fake_pycaw_module = types.ModuleType("pycaw.pycaw")
        fake_pycaw_module.AudioUtilities = fake_audio_utilities
        mocker.patch.dict(sys.modules, {"pycaw": types.ModuleType("pycaw"), "pycaw.pycaw": fake_pycaw_module})

        manager.execute_command("volume", level=250)

        fake_endpoint_volume.SetMasterVolumeLevelScalar.assert_called_once_with(1.0, None)

    def test_reports_error_when_pycaw_not_installed(self, manager, mocker, fake_windll):
        mocker.patch("clTerminal.CURRENT_OS", "windows")
        mocker.patch.dict(sys.modules, {"pycaw": None, "pycaw.pycaw": None})

        success, msg = manager.execute_command("volume", level=50)

        assert success is False
        assert "pycaw" in msg.lower()


class TestVolumeControlLinux:
    def test_prefers_wpctl_when_available(self, manager, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "linux")
        mocker.patch("clTerminal.shutil.which", side_effect=lambda name: "/usr/bin/wpctl" if name == "wpctl" else None)
        mock_popen = mocker.patch("clTerminal.subprocess.Popen")

        success, msg = manager.execute_command("volume", level=60)

        assert success is True
        mock_popen.assert_called_once_with(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "60%"])

    def test_falls_back_to_amixer_when_nothing_else_available(self, manager, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "linux")
        mocker.patch("clTerminal.shutil.which", side_effect=lambda name: "/usr/bin/amixer" if name == "amixer" else None)
        mock_popen = mocker.patch("clTerminal.subprocess.Popen")

        success, msg = manager.execute_command("volume", level=30)

        assert success is True
        mock_popen.assert_called_once_with(["amixer", "sset", "Master", "30%"])


def _fake_windows_sessions_module(mocker, sessions):
    """_all_windows_audio_sessions() walks AudioUtilities.GetAllDevices() and
    each device's own session enumerator (not the old GetAllSessions(),
    which only saw the default device) -- one fake device's enumerator
    yields `sessions` directly, and AudioSession/QueryInterface are both
    passthroughs so the pre-built fake session objects (with .Process,
    .SimpleAudioVolume, etc. already set) come out unchanged."""
    fake_ctls = []
    for session in sessions:
        ctl = MagicMock()
        ctl.QueryInterface.return_value = session
        fake_ctls.append(ctl)

    fake_enumerator = MagicMock()
    fake_enumerator.GetCount.return_value = len(fake_ctls)
    fake_enumerator.GetSession.side_effect = lambda i: fake_ctls[i]

    fake_device = MagicMock()
    fake_device.AudioSessionManager.GetSessionEnumerator.return_value = fake_enumerator

    fake_audio_utilities = MagicMock()
    fake_audio_utilities.GetAllSessions.return_value = sessions
    fake_audio_utilities.GetAllDevices.return_value = [fake_device]

    fake_pycaw_module = types.ModuleType("pycaw.pycaw")
    fake_pycaw_module.AudioUtilities = fake_audio_utilities
    fake_pycaw_module.AudioSession = lambda ctl2: ctl2
    fake_pycaw_module.IAudioSessionControl2 = object

    fake_constants_module = types.ModuleType("pycaw.constants")
    fake_constants_module.EDataFlow = MagicMock(eRender=MagicMock(value=0))
    fake_constants_module.DEVICE_STATE = MagicMock(ACTIVE=MagicMock(value=1))

    mocker.patch.dict(sys.modules, {
        "pycaw": types.ModuleType("pycaw"),
        "pycaw.pycaw": fake_pycaw_module,
        "pycaw.constants": fake_constants_module,
    })
    return fake_audio_utilities


def _fake_windows_session(name, volume=0.5, muted=False, no_process=False, pid=1234):
    s = MagicMock()
    if no_process:
        s.Process = None
    else:
        s.Process.name.return_value = name
        s.Process.pid = pid  # a real int -- passed to ctypes in _get_process_aumid
    s.SimpleAudioVolume.GetMasterVolume.return_value = volume
    s.SimpleAudioVolume.GetMute.return_value = muted
    return s


class TestListAppVolumesWindows:
    def test_groups_sessions_by_process_name_and_skips_system_sounds(self, manager, mocker):
        # Tests _list_app_volumes_windows() directly, not the filtered
        # list_app_volumes() (which now drops anything without a matching
        # media session -- see TestListAppVolumesMergesMediaSessions below).
        mocker.patch("clTerminal.CURRENT_OS", "windows")
        spotify1 = _fake_windows_session("Spotify.exe", volume=0.7, muted=False)
        spotify2 = _fake_windows_session("Spotify.exe", volume=0.7, muted=False)  # 2nd session, same app
        chrome = _fake_windows_session("chrome.exe", volume=0.4, muted=True)
        system_sounds = _fake_windows_session("", no_process=True)
        _fake_windows_sessions_module(mocker, [spotify1, spotify2, chrome, system_sounds])

        apps = manager._list_app_volumes_windows()

        # id keeps the real process name (used to re-match sessions for
        # set/mute); name is the display-friendly, ".exe"-stripped version;
        # pid backs the exact AUMID lookup in list_app_volumes()'s merge.
        assert apps == [
            {"id": "Spotify.exe", "name": "Spotify", "volume": 70, "muted": False, "pid": 1234},
            {"id": "chrome.exe", "name": "chrome", "volume": 40, "muted": True, "pid": 1234},
        ]

    def test_returns_empty_list_when_pycaw_not_installed(self, manager, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "windows")
        mocker.patch.object(manager, "_list_windows_media_sessions", return_value={})
        mocker.patch.dict(sys.modules, {"pycaw": None, "pycaw.pycaw": None})

        assert manager.list_app_volumes() == []


class TestSetAppVolumeAndMuteWindows:
    def test_set_app_volume_applies_to_every_session_for_that_app(self, manager, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "windows")
        s1 = _fake_windows_session("chrome.exe")
        s2 = _fake_windows_session("chrome.exe")
        _fake_windows_sessions_module(mocker, [s1, s2])

        success, msg = manager.execute_command("set_app_volume", target="chrome.exe", level=60)

        assert success is True
        s1.SimpleAudioVolume.SetMasterVolume.assert_called_once_with(0.6, None)
        s2.SimpleAudioVolume.SetMasterVolume.assert_called_once_with(0.6, None)

    def test_set_app_volume_reports_error_when_app_not_found(self, manager, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "windows")
        _fake_windows_sessions_module(mocker, [])

        success, msg = manager.execute_command("set_app_volume", target="ghost.exe", level=60)

        assert success is False

    def test_toggle_app_mute_flips_every_session_for_that_app(self, manager, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "windows")
        s1 = _fake_windows_session("chrome.exe", muted=False)
        s2 = _fake_windows_session("chrome.exe", muted=False)
        _fake_windows_sessions_module(mocker, [s1, s2])

        success, msg = manager.execute_command("toggle_app_mute", target="chrome.exe")

        assert success is True
        s1.SimpleAudioVolume.SetMute.assert_called_once_with(True, None)
        s2.SimpleAudioVolume.SetMute.assert_called_once_with(True, None)


SAMPLE_PACTL_OUTPUT = (
    "Sink Input #123\n"
    "\tMute: no\n"
    "\tVolume: front-left: 45875 /  70% / -8.94 dB,   front-right: 45875 /  70% / -8.94 dB\n"
    "\tProperties:\n"
    "\t\tapplication.name = \"Spotify\"\n"
    "\n"
    "Sink Input #456\n"
    "\tMute: yes\n"
    "\tVolume: front-left: 32768 /  50% / -12.00 dB,   front-right: 32768 /  50% / -12.00 dB\n"
    "\tProperties:\n"
    "\t\tapplication.name = \"Firefox\"\n"
)


class TestParsePactlSinkInputs:
    def test_parses_multiple_apps(self):
        apps = TerminalManager._parse_pactl_sink_inputs(SAMPLE_PACTL_OUTPUT)

        assert apps == [
            {"id": "123", "name": "Spotify", "volume": 70, "muted": False},
            {"id": "456", "name": "Firefox", "volume": 50, "muted": True},
        ]

    def test_skips_entries_without_an_application_name(self):
        output = "Sink Input #1\n\tMute: no\n\tVolume: front-left: 0 /  10% / 0 dB\n"

        assert TerminalManager._parse_pactl_sink_inputs(output) == []


class TestListAppVolumesLinux:
    def test_returns_parsed_apps(self, manager, mocker):
        # Tests _list_app_volumes_linux() directly, not the filtered
        # list_app_volumes() (which now drops anything without a matching
        # media session -- see TestListAppVolumesMergesMediaSessions below).
        mocker.patch("clTerminal.CURRENT_OS", "linux")
        mocker.patch("clTerminal.shutil.which", return_value="/usr/bin/pactl")
        mocker.patch("clTerminal.subprocess.run").return_value.stdout = SAMPLE_PACTL_OUTPUT

        apps = manager._list_app_volumes_linux()

        assert apps == [
            {"id": "123", "name": "Spotify", "volume": 70, "muted": False},
            {"id": "456", "name": "Firefox", "volume": 50, "muted": True},
        ]

    def test_returns_empty_list_when_pactl_missing(self, manager, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "linux")
        mocker.patch("clTerminal.shutil.which", return_value=None)
        mocker.patch.object(manager, "_list_linux_media_sessions", return_value={})

        assert manager.list_app_volumes() == []


class TestSetAppVolumeAndMuteLinux:
    def test_set_app_volume_calls_pactl(self, manager, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "linux")
        mocker.patch("clTerminal.shutil.which", return_value="/usr/bin/pactl")
        mock_popen = mocker.patch("clTerminal.subprocess.Popen")

        success, msg = manager.execute_command("set_app_volume", target="123", level=80)

        assert success is True
        mock_popen.assert_called_once_with(["pactl", "set-sink-input-volume", "123", "80%"])

    def test_toggle_app_mute_flips_and_calls_pactl(self, manager, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "linux")
        mocker.patch("clTerminal.shutil.which", return_value="/usr/bin/pactl")
        mocker.patch("clTerminal.subprocess.run").return_value.stdout = SAMPLE_PACTL_OUTPUT
        mock_popen = mocker.patch("clTerminal.subprocess.Popen")

        success, msg = manager.execute_command("toggle_app_mute", target="123")

        assert success is True
        mock_popen.assert_called_once_with(["pactl", "set-sink-input-mute", "123", "1"])  # 123 was unmuted

    def test_toggle_app_mute_reports_error_when_not_found(self, manager, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "linux")
        mocker.patch("clTerminal.shutil.which", return_value="/usr/bin/pactl")
        mocker.patch("clTerminal.subprocess.run").return_value.stdout = SAMPLE_PACTL_OUTPUT

        success, msg = manager.execute_command("toggle_app_mute", target="999")

        assert success is False


def _fake_pycaw_device(device_id, friendly_name):
    d = MagicMock()
    d.id = device_id
    d.FriendlyName = friendly_name
    return d


class TestListOutputDevicesWindows:
    def test_returns_id_and_friendly_name_pairs(self, manager, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "windows")
        devices = [
            _fake_pycaw_device("{render-1}", "Speakers (Realtek)"),
            _fake_pycaw_device("{render-2}", "Headset (USB)"),
        ]
        fake_audio_utilities = MagicMock()
        fake_audio_utilities.GetAllDevices.return_value = devices
        fake_pycaw_module = types.ModuleType("pycaw.pycaw")
        fake_pycaw_module.AudioUtilities = fake_audio_utilities
        fake_constants_module = types.ModuleType("pycaw.constants")
        fake_constants_module.EDataFlow = MagicMock(eRender=MagicMock(value=0))
        fake_constants_module.DEVICE_STATE = MagicMock(ACTIVE=MagicMock(value=1))
        mocker.patch.dict(sys.modules, {
            "pycaw": types.ModuleType("pycaw"), "pycaw.pycaw": fake_pycaw_module,
            "pycaw.constants": fake_constants_module,
        })

        result = manager.list_output_devices()

        assert result == [
            {"id": "{render-1}", "name": "Speakers (Realtek)"},
            {"id": "{render-2}", "name": "Headset (USB)"},
        ]

    def test_returns_empty_list_when_pycaw_not_installed(self, manager, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "windows")
        mocker.patch.dict(sys.modules, {"pycaw": None, "pycaw.pycaw": None, "pycaw.constants": None})

        assert manager.list_output_devices() == []


SAMPLE_PACTL_SINKS_OUTPUT = (
    "Sink #0\n"
    "\tState: RUNNING\n"
    "\tName: alsa_output.pci-0000_00_1f.3.analog-stereo\n"
    "\tDescription: Built-in Audio Analog Stereo\n"
    "\n"
    "Sink #1\n"
    "\tState: SUSPENDED\n"
    "\tName: usb_headset.analog-stereo\n"
    "\tDescription: USB Headset\n"
)


class TestListOutputDevicesLinux:
    def test_parses_sink_name_and_description(self, manager, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "linux")
        mocker.patch("clTerminal.shutil.which", return_value="/usr/bin/pactl")
        mocker.patch("clTerminal.subprocess.run").return_value.stdout = SAMPLE_PACTL_SINKS_OUTPUT

        result = manager.list_output_devices()

        assert result == [
            {"id": "alsa_output.pci-0000_00_1f.3.analog-stereo", "name": "Built-in Audio Analog Stereo"},
            {"id": "usb_headset.analog-stereo", "name": "USB Headset"},
        ]

    def test_returns_empty_list_when_pactl_missing(self, manager, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "linux")
        mocker.patch("clTerminal.shutil.which", return_value=None)

        assert manager.list_output_devices() == []


class TestSetAppOutputDeviceWindows:
    def test_resolves_pid_and_invokes_the_routing_helper(self, manager, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "windows")
        session = _fake_windows_session("chrome.exe", pid=4242)
        _fake_windows_sessions_module(mocker, [session])
        mock_run = mocker.patch("clTerminal.subprocess.run")
        mock_run.return_value.returncode = 0
        mock_run.return_value.stdout = "OK\n"

        success, msg = manager.execute_command("set_app_output_device", target="chrome.exe", device_id="{render-1}")

        assert success is True
        args = mock_run.call_args[0][0]
        assert args[0] == sys.executable
        assert args[1].endswith("clAppAudioRouting.py")
        assert args[2] == "4242"
        assert args[3] == "{render-1}"

    def test_empty_device_id_is_passed_through_as_a_clear_request(self, manager, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "windows")
        session = _fake_windows_session("chrome.exe", pid=4242)
        _fake_windows_sessions_module(mocker, [session])
        mock_run = mocker.patch("clTerminal.subprocess.run")
        mock_run.return_value.returncode = 0
        mock_run.return_value.stdout = "OK\n"

        success, msg = manager.execute_command("set_app_output_device", target="chrome.exe", device_id=None)

        assert success is True
        assert mock_run.call_args[0][0][3] == ""

    def test_reports_error_when_app_not_found(self, manager, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "windows")
        _fake_windows_sessions_module(mocker, [])

        success, msg = manager.execute_command("set_app_output_device", target="ghost.exe", device_id="{render-1}")

        assert success is False

    def test_reports_error_when_helper_script_fails(self, manager, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "windows")
        session = _fake_windows_session("chrome.exe", pid=4242)
        _fake_windows_sessions_module(mocker, [session])
        mock_run = mocker.patch("clTerminal.subprocess.run")
        mock_run.return_value.returncode = 1
        mock_run.return_value.stdout = "ERROR: SetPersistedDefaultAudioEndpoint(role=0) failed: HRESULT 0x80070005\n"

        success, msg = manager.execute_command("set_app_output_device", target="chrome.exe", device_id="{render-1}")

        assert success is False
        assert "HRESULT" in msg


class TestSetAppOutputDeviceLinux:
    def test_moves_sink_input_to_the_chosen_sink(self, manager, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "linux")
        mocker.patch("clTerminal.shutil.which", return_value="/usr/bin/pactl")
        mock_popen = mocker.patch("clTerminal.subprocess.Popen")

        success, msg = manager.execute_command("set_app_output_device", target="123", device_id="usb_headset.analog-stereo")

        assert success is True
        mock_popen.assert_called_once_with(["pactl", "move-sink-input", "123", "usb_headset.analog-stereo"])

    def test_empty_device_id_resolves_and_moves_to_the_default_sink(self, manager, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "linux")
        mocker.patch("clTerminal.shutil.which", return_value="/usr/bin/pactl")
        mocker.patch("clTerminal.subprocess.run").return_value.stdout = "alsa_output.default\n"
        mock_popen = mocker.patch("clTerminal.subprocess.Popen")

        success, msg = manager.execute_command("set_app_output_device", target="123", device_id=None)

        assert success is True
        mock_popen.assert_called_once_with(["pactl", "move-sink-input", "123", "alsa_output.default"])

    def test_reports_error_when_pactl_missing(self, manager, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "linux")
        mocker.patch("clTerminal.shutil.which", return_value=None)

        success, msg = manager.execute_command("set_app_output_device", target="123", device_id="sink")

        assert success is False


class TestNormalizeAppKey:
    """The two OS APIs name the same app differently -- pycaw's
    'Spotify.exe' vs. SMTC's AUMID; pactl's 'Spotify' vs. MPRIS's
    'spotify.instance1234' -- so matching them needs both stripped down to
    the same comparable form."""

    @pytest.mark.parametrize("raw,expected", [
        ("Spotify.exe", "spotify"),
        ("chrome.EXE", "chrome"),
        ("spotify.instance1234", "spotify"),
        ("Spotify", "spotify"),
        ("", ""),
    ])
    def test_strips_exe_suffix_and_mpris_instance_suffix(self, raw, expected):
        assert TerminalManager._normalize_app_key(raw) == expected


class TestFindMatchingMediaSession:
    def test_matches_by_substring_either_direction(self, manager):
        sessions = {
            "SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify": {"title": "Song", "status": "Playing", "player": "SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify"},
            "chromium.instance5678": {"title": "Video", "status": "Paused", "player": "chromium.instance5678"},
        }

        spotify_match = manager._find_matching_media_session("Spotify.exe", sessions)
        assert spotify_match is not None
        assert spotify_match["title"] == "Song"

        chrome_match = manager._find_matching_media_session("chromium", sessions)
        assert chrome_match is not None
        assert chrome_match["title"] == "Video"

    def test_returns_none_when_nothing_matches(self, manager):
        sessions = {"spotify": {"title": "Song", "status": "Playing", "player": "spotify"}}

        assert manager._find_matching_media_session("discord.exe", sessions) is None

    def test_returns_none_for_an_empty_app_name(self, manager):
        assert manager._find_matching_media_session("", {"spotify": {}}) is None


class TestListAppVolumesMergesMediaSessions:
    """list_app_volumes() only returns apps with a matching media session
    (SMTC/MPRIS) -- it's a "what can I control" list, not a general volume
    mixer, so an app with volume but no media session (e.g. Discord voice
    chat) doesn't appear in the result at all."""

    def test_windows_matched_app_gets_now_playing_and_media_player(self, manager, mocker):
        # No AUMID for either process here (see _get_process_aumid) --
        # exercises the fuzzy name-matching fallback specifically. The
        # PID-exact-match path is covered separately below.
        mocker.patch("clTerminal.CURRENT_OS", "windows")
        mocker.patch.object(manager, "_get_process_aumid", return_value=None)
        spotify = _fake_windows_session("Spotify.exe", volume=0.7, muted=False)
        discord = _fake_windows_session("Discord.exe", volume=0.9, muted=False)
        _fake_windows_sessions_module(mocker, [spotify, discord])
        mocker.patch.object(manager, "_list_windows_media_sessions", return_value={
            "SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify": {
                "title": "Midnight City", "artist": "M83", "status": "Playing",
                "player": "SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify",
            },
        })

        apps = {a["id"]: a for a in manager.list_app_volumes()}

        assert apps["Spotify.exe"]["now_playing"] == "Midnight City"
        assert apps["Spotify.exe"]["is_playing"] is True
        assert apps["Spotify.exe"]["media_player"] == "SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify"
        # Discord has volume but no matching media session -- excluded entirely.
        assert "Discord.exe" not in apps

    def test_windows_matches_by_exact_pid_aumid_when_names_share_nothing(self, manager, mocker):
        """Live bug: Netflix playing in Firefox never matched, because
        Firefox never registers a human-readable AUMID -- its own SMTC
        session reports an opaque, Windows-generated id ("308046B0AF4A39CB")
        that shares no substring with "firefox" at all. Asking Windows for
        the exact AUMID of Firefox's own process (via GetApplicationUserModelId)
        finds it directly, without needing the id to look like anything."""
        mocker.patch("clTerminal.CURRENT_OS", "windows")
        firefox = _fake_windows_session("firefox.exe", volume=0.6, muted=False, pid=5555)
        _fake_windows_sessions_module(mocker, [firefox])
        mocker.patch.object(manager, "_get_process_aumid", side_effect=lambda pid: "308046B0AF4A39CB" if pid == 5555 else None)
        mocker.patch.object(manager, "_list_windows_media_sessions", return_value={
            "308046B0AF4A39CB": {"title": "Stranger Things", "artist": "", "status": "Paused", "player": "308046B0AF4A39CB"},
        })

        apps = {a["id"]: a for a in manager.list_app_volumes()}

        assert apps["firefox.exe"]["now_playing"] == "Stranger Things"
        assert apps["firefox.exe"]["media_player"] == "308046B0AF4A39CB"

    def test_windows_falls_back_to_a_different_process_with_the_same_name(self, manager, mocker):
        """Live bug (round 2): even after the exact-PID lookup above, real
        Firefox testing showed the PID pycaw picked as owning the audio
        session (19036) had no AUMID at all -- Firefox is multi-process,
        and the AUMID ended up registered on a *different* firefox.exe
        process that pycaw's own session enumeration never surfaced. Only
        a system-wide scan for every process sharing that same name finds it."""
        mocker.patch("clTerminal.CURRENT_OS", "windows")
        firefox = _fake_windows_session("firefox.exe", volume=0.6, muted=False, pid=19036)
        _fake_windows_sessions_module(mocker, [firefox])
        # pycaw's own pid has no AUMID; a sibling process (19037, never seen
        # by pycaw at all) is the one actually registered with SMTC.
        mocker.patch.object(manager, "_get_process_aumid", side_effect=lambda pid: {19037: "308046B0AF4A39CB"}.get(pid))
        mocker.patch.object(manager, "_list_windows_media_sessions", return_value={
            "308046B0AF4A39CB": {"title": "Stranger Things", "artist": "", "status": "Paused", "player": "308046B0AF4A39CB"},
        })

        fake_psutil = types.ModuleType("psutil")
        fake_psutil.process_iter = MagicMock(return_value=[
            MagicMock(pid=19036, info={"name": "firefox.exe"}),
            MagicMock(pid=19037, info={"name": "firefox.exe"}),
            MagicMock(pid=42, info={"name": "chrome.exe"}),
        ])
        mocker.patch.dict(sys.modules, {"psutil": fake_psutil})

        apps = {a["id"]: a for a in manager.list_app_volumes()}

        assert apps["firefox.exe"]["now_playing"] == "Stranger Things"
        assert apps["firefox.exe"]["media_player"] == "308046B0AF4A39CB"

    def test_windows_pairs_a_browser_with_a_leftover_media_session_when_unambiguous(self, manager, mocker):
        """Live bug (round 3), confirmed on a real machine: Firefox
        registers no AUMID on any of its running processes at all, and
        SMTC's own API exposes no PID either -- there's no attribute left
        to match on. The only way to catch this is pairing a still-
        unmatched browser with whatever media session nothing else
        claimed, when there's exactly one on each side."""
        mocker.patch("clTerminal.CURRENT_OS", "windows")
        firefox = _fake_windows_session("firefox.exe", volume=0.44, muted=False, pid=19036)
        _fake_windows_sessions_module(mocker, [firefox])
        mocker.patch.object(manager, "_get_process_aumid", return_value=None)
        mocker.patch.object(manager, "_find_media_session_by_process_name", return_value=None)
        mocker.patch.object(manager, "_list_windows_media_sessions", return_value={
            "308046B0AF4A39CB": {"title": "Netflix", "artist": "", "status": "Playing", "player": "308046B0AF4A39CB"},
        })

        apps = {a["id"]: a for a in manager.list_app_volumes()}

        assert apps["firefox.exe"]["now_playing"] == "Netflix"
        assert apps["firefox.exe"]["is_playing"] is True
        assert apps["firefox.exe"]["media_player"] == "308046B0AF4A39CB"

    def test_windows_prefers_the_playing_session_over_a_paused_leftover(self, manager, mocker):
        """A browser with several tabs can leave several sessions behind --
        e.g. Netflix paused in one tab, YouTube actually playing in another.
        The actively playing one should win rather than making the whole
        match bail out as ambiguous."""
        mocker.patch("clTerminal.CURRENT_OS", "windows")
        firefox = _fake_windows_session("firefox.exe", volume=0.44, muted=False, pid=19036)
        _fake_windows_sessions_module(mocker, [firefox])
        mocker.patch.object(manager, "_get_process_aumid", return_value=None)
        mocker.patch.object(manager, "_find_media_session_by_process_name", return_value=None)
        mocker.patch.object(manager, "_list_windows_media_sessions", return_value={
            "308046B0AF4A39CB": {"title": "Netflix", "artist": "", "status": "Paused", "player": "308046B0AF4A39CB"},
            "9F1A22C3D4E5F607": {"title": "Some YouTube Video", "artist": "", "status": "Playing", "player": "9F1A22C3D4E5F607"},
        })

        apps = {a["id"]: a for a in manager.list_app_volumes()}

        assert apps["firefox.exe"]["now_playing"] == "Some YouTube Video"
        assert apps["firefox.exe"]["is_playing"] is True
        assert apps["firefox.exe"]["media_player"] == "9F1A22C3D4E5F607"

    def test_windows_does_not_pair_when_multiple_browsers_are_unmatched(self, manager, mocker):
        """Pairing a browser with a leftover session is a guess -- with two
        browsers open and only one leftover session, there's no way to
        know which one it belongs to, so neither gets matched rather than
        risking controlling the wrong app's playback."""
        mocker.patch("clTerminal.CURRENT_OS", "windows")
        firefox = _fake_windows_session("firefox.exe", volume=0.44, muted=False, pid=1)
        chrome = _fake_windows_session("chrome.exe", volume=0.5, muted=False, pid=2)
        _fake_windows_sessions_module(mocker, [firefox, chrome])
        mocker.patch.object(manager, "_get_process_aumid", return_value=None)
        mocker.patch.object(manager, "_find_media_session_by_process_name", return_value=None)
        mocker.patch.object(manager, "_list_windows_media_sessions", return_value={
            "308046B0AF4A39CB": {"title": "Netflix", "artist": "", "status": "Playing", "player": "308046B0AF4A39CB"},
        })

        apps = {a["id"]: a for a in manager.list_app_volumes()}

        assert apps == {}

    def test_windows_pairs_a_paused_browser_even_alongside_a_paused_spotify_session(self, manager, mocker):
        """Live bug: pausing YouTube in Firefox made its whole row vanish
        from the app-volume mixer, even though the media session was still
        very much alive (a media key could still resume it). Spotify's own
        paused SMTC session -- unclaimed here because Spotify isn't
        currently in `apps` at all, and already has its own dedicated media
        control elsewhere -- was being counted as a second "leftover"
        candidate alongside Firefox's, making the pairing look ambiguous
        (2 candidates, neither "Playing") and dropping Firefox entirely.
        Spotify's session must never compete for this pairing."""
        mocker.patch("clTerminal.CURRENT_OS", "windows")
        firefox = _fake_windows_session("firefox.exe", volume=0.44, muted=False, pid=19036)
        _fake_windows_sessions_module(mocker, [firefox])
        mocker.patch.object(manager, "_get_process_aumid", return_value=None)
        mocker.patch.object(manager, "_find_media_session_by_process_name", return_value=None)
        mocker.patch.object(manager, "_list_windows_media_sessions", return_value={
            "SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify": {
                "title": "Midnight City", "artist": "M83", "status": "Paused",
                "player": "SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify",
            },
            "308046B0AF4A39CB": {"title": "Some YouTube Video", "artist": "", "status": "Paused", "player": "308046B0AF4A39CB"},
        })

        apps = {a["id"]: a for a in manager.list_app_volumes()}

        assert apps["firefox.exe"]["now_playing"] == "Some YouTube Video"
        assert apps["firefox.exe"]["is_playing"] is False
        assert apps["firefox.exe"]["media_player"] == "308046B0AF4A39CB"

    def test_linux_matched_app_gets_now_playing_and_media_player(self, manager, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "linux")
        mocker.patch("clTerminal.shutil.which", return_value="/usr/bin/pactl")
        mocker.patch("clTerminal.subprocess.run").return_value.stdout = SAMPLE_PACTL_OUTPUT
        mocker.patch.object(manager, "_list_linux_media_sessions", return_value={
            "spotify": {"title": "Midnight City", "artist": "M83", "status": "Playing", "player": "spotify"},
        })

        apps = {a["id"]: a for a in manager.list_app_volumes()}

        assert apps["123"]["now_playing"] == "Midnight City"  # Spotify's sink-input id
        assert apps["123"]["is_playing"] is True
        assert apps["123"]["media_player"] == "spotify"
        # Firefox (id 456) has no matching media session here -- excluded entirely.
        assert "456" not in apps


class TestListWindowsMediaSessions:
    """Live bug: Netflix playing in Firefox never showed a play/pause
    button, even though the OS's own media keys could control it -- a
    strict Playing(4)/Paused(5)-only filter was dropping browser-hosted
    DRM/streaming sessions that report one of SMTC's other states
    (Opened/Changing/Stopped) instead."""

    def test_includes_a_session_reporting_stopped_not_playing_or_paused(self, manager, fake_winsdk_smtc):
        session = MagicMock()
        session.source_app_user_model_id = "firefox.exe"
        session.get_playback_info.return_value.playback_status = 3  # Stopped
        session.try_get_media_properties_async = AsyncMock(return_value=MagicMock(title="Stranger Things", artist=""))
        fake_winsdk_smtc.get_sessions.return_value = [session]

        sessions = manager._list_windows_media_sessions()

        assert "firefox.exe" in sessions
        assert sessions["firefox.exe"]["title"] == "Stranger Things"
        assert sessions["firefox.exe"]["status"] == "Paused"  # anything but Playing(4) reads as not-playing

    def test_excludes_a_closed_session(self, manager, fake_winsdk_smtc):
        session = MagicMock()
        session.source_app_user_model_id = "ghost.exe"
        session.get_playback_info.return_value.playback_status = 0  # Closed
        fake_winsdk_smtc.get_sessions.return_value = [session]

        sessions = manager._list_windows_media_sessions()

        assert "ghost.exe" not in sessions

    def test_one_bad_session_does_not_hide_every_other_apps_match(self, manager, fake_winsdk_smtc):
        broken = MagicMock()
        broken.source_app_user_model_id = "broken.exe"
        broken.get_playback_info.side_effect = Exception("transient WinRT error")

        spotify = MagicMock()
        spotify.source_app_user_model_id = "Spotify.exe"
        spotify.get_playback_info.return_value.playback_status = 4  # Playing
        spotify.try_get_media_properties_async = AsyncMock(return_value=MagicMock(title="Midnight City", artist="M83"))

        fake_winsdk_smtc.get_sessions.return_value = [broken, spotify]

        sessions = manager._list_windows_media_sessions()

        assert "broken.exe" not in sessions
        assert sessions["Spotify.exe"]["title"] == "Midnight City"


class TestToggleAppPlayback:
    def test_windows_toggles_the_matching_smtc_session(self, manager, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "windows")
        session = MagicMock()
        session.source_app_user_model_id = "SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify"
        session.try_toggle_play_pause_async = AsyncMock()
        _fake_windows_sessions_module(mocker, [])  # unused by this path, just satisfies the pycaw import
        fake_session_manager = MagicMock()
        fake_session_manager.get_sessions.return_value = [session]
        fake_smtc_cls = MagicMock()
        fake_smtc_cls.request_async = AsyncMock(return_value=fake_session_manager)
        control_module = types.ModuleType("winsdk.windows.media.control")
        control_module.GlobalSystemMediaTransportControlsSessionManager = fake_smtc_cls
        mocker.patch.dict(sys.modules, {"winsdk.windows.media.control": control_module})

        success, msg = manager.execute_command("toggle_app_playback", target="SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify")

        assert success is True
        session.try_toggle_play_pause_async.assert_called_once()

    def test_windows_reports_error_when_session_not_found(self, manager, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "windows")
        fake_session_manager = MagicMock()
        fake_session_manager.get_sessions.return_value = []
        fake_smtc_cls = MagicMock()
        fake_smtc_cls.request_async = AsyncMock(return_value=fake_session_manager)
        control_module = types.ModuleType("winsdk.windows.media.control")
        control_module.GlobalSystemMediaTransportControlsSessionManager = fake_smtc_cls
        mocker.patch.dict(sys.modules, {"winsdk.windows.media.control": control_module})

        success, msg = manager.execute_command("toggle_app_playback", target="ghost")

        assert success is False

    def test_linux_calls_playerctl_play_pause_on_the_target_player(self, manager, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "linux")
        mocker.patch("clTerminal.shutil.which", return_value="/usr/bin/playerctl")
        mock_popen = mocker.patch("clTerminal.subprocess.Popen")

        success, msg = manager.execute_command("toggle_app_playback", target="spotify")

        assert success is True
        mock_popen.assert_called_once_with(["playerctl", "--player", "spotify", "play-pause"])


class TestMediaControlWindows:
    """Windows has no play/pause split -- both map to the same toggle key."""

    @pytest.mark.parametrize("action,expected_vk,expected_label", [
        ("media_play", 0xB3, "play/pause"),
        ("media_pause", 0xB3, "play/pause"),
        ("media_next", 0xB0, "next"),
        ("media_prev", 0xB1, "previous"),
    ])
    def test_sends_correct_virtual_key(self, manager, mocker, fake_windll, action, expected_vk, expected_label):
        mocker.patch("clTerminal.CURRENT_OS", "windows")

        success, msg = manager.execute_command(action)

        assert success is True
        assert expected_label in msg
        calls = fake_windll.user32.keybd_event.call_args_list
        assert calls[0].args[0] == expected_vk
        assert calls[1].args[0] == expected_vk


class TestMediaControlLinux:
    def test_uses_playerctl(self, manager, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "linux")
        mocker.patch("clTerminal.shutil.which", return_value="/usr/bin/playerctl")
        mock_popen = mocker.patch("clTerminal.subprocess.Popen")

        success, msg = manager.execute_command("media_next")

        assert success is True
        mock_popen.assert_called_once_with(["playerctl", "next"], stdout=mocker.ANY, stderr=mocker.ANY)

    def test_reports_error_when_playerctl_missing(self, manager, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "linux")
        mocker.patch("clTerminal.shutil.which", return_value=None)

        success, msg = manager.execute_command("media_play")

        assert success is False
        assert "playerctl" in msg.lower()

    def test_unsupported_os_reports_error(self, manager, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "darwin")

        success, msg = manager.execute_command("media_play")

        assert success is False


class TestEcoModeWindows:
    def test_eco_on_pauses_media_and_powers_down_monitor(self, manager, mocker, fake_windll):
        mocker.patch("clTerminal.CURRENT_OS", "windows")
        mocker.patch.object(manager, "_something_is_playing_windows", return_value=True)

        success, msg = manager.execute_command("eco_mode_on")

        assert success is True
        fake_windll.user32.keybd_event.assert_called()
        fake_windll.user32.PostMessageW.assert_called_once_with(0xFFFF, 0x0112, 0xF170, 2)

    def test_eco_on_does_not_start_music_when_nothing_is_playing(self, manager, mocker, fake_windll):
        """The play/pause key is a toggle: sent while paused it would start the music as the screen goes off."""
        mocker.patch("clTerminal.CURRENT_OS", "windows")
        mocker.patch.object(manager, "_something_is_playing_windows", return_value=False)

        assert manager.execute_command("eco_mode_on")[0] is True

        fake_windll.user32.keybd_event.assert_not_called()
        fake_windll.user32.PostMessageW.assert_called_once()

    @pytest.mark.parametrize("sessions, expected", [({"a": {"status": "Paused"}}, False), ({"a": {"status": "Paused"}, "b": {"status": "Playing"}}, True), ({}, False)])
    def test_playing_is_read_from_the_media_sessions(self, manager, mocker, sessions, expected):
        mocker.patch.object(manager, "_list_windows_media_sessions", return_value=sessions)
        assert manager._something_is_playing_windows() is expected

    def test_unreadable_media_sessions_count_as_not_playing(self, manager, mocker):
        mocker.patch.object(manager, "_list_windows_media_sessions", side_effect=RuntimeError("winrt"))
        assert manager._something_is_playing_windows() is False

    def test_eco_off_nudges_mouse_to_wake_display(self, manager, mocker, fake_windll):
        mocker.patch("clTerminal.CURRENT_OS", "windows")

        success, msg = manager.execute_command("eco_mode_off")

        assert success is True
        assert fake_windll.user32.mouse_event.call_count == 2


class TestEcoModeLinux:
    def test_eco_on_uses_playerctl_pause_and_xset(self, manager, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "linux")
        mocker.patch("clTerminal.shutil.which", return_value="/usr/bin/x")
        mock_popen = mocker.patch("clTerminal.subprocess.Popen")

        success, msg = manager.execute_command("eco_mode_on")

        assert success is True
        calls = [c.args[0] for c in mock_popen.call_args_list]
        assert ["playerctl", "pause"] in calls
        assert ["xset", "dpms", "force", "off"] in calls

    def test_eco_off_uses_xset(self, manager, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "linux")
        mocker.patch("clTerminal.shutil.which", return_value="/usr/bin/xset")
        mock_popen = mocker.patch("clTerminal.subprocess.Popen")

        success, msg = manager.execute_command("eco_mode_off")

        assert success is True
        mock_popen.assert_called_once_with(["xset", "dpms", "force", "on"], stdout=mocker.ANY, stderr=mocker.ANY)


@pytest.fixture
def fake_winsdk_smtc(mocker):
    fake_manager = MagicMock()
    fake_session_manager_cls = MagicMock()
    fake_session_manager_cls.request_async = AsyncMock(return_value=fake_manager)

    control_module = types.ModuleType("winsdk.windows.media.control")
    control_module.GlobalSystemMediaTransportControlsSessionManager = fake_session_manager_cls
    media_module = types.ModuleType("winsdk.windows.media")
    media_module.control = control_module
    windows_module = types.ModuleType("winsdk.windows")
    windows_module.media = media_module
    winsdk_module = types.ModuleType("winsdk")
    winsdk_module.windows = windows_module

    mocker.patch.dict(sys.modules, {
        "winsdk": winsdk_module,
        "winsdk.windows": windows_module,
        "winsdk.windows.media": media_module,
        "winsdk.windows.media.control": control_module,
    })
    return fake_manager


class TestWindowsMediaState:
    """_get_windows_media_state is SMTC-based (free, local, no Spotify Web
    API calls) -- the Windows equivalent of playerctl below."""

    @pytest.mark.asyncio
    async def test_reads_playing_session(self, fake_winsdk_smtc, mocker):
        now = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        mocker.patch("clTerminal.datetime").now.return_value = now
        session = MagicMock()
        session.get_playback_info.return_value.playback_status = 4  # Playing
        session.try_get_media_properties_async = AsyncMock(return_value=MagicMock(title="Song", artist="Artist"))
        timeline = MagicMock()
        timeline.position.total_seconds.return_value = 12.5
        timeline.end_time.total_seconds.return_value = 200.0
        timeline.last_updated_time = now  # no elapsed time since the snapshot -- no extrapolation
        session.get_timeline_properties.return_value = timeline
        fake_winsdk_smtc.get_current_session.return_value = session

        state = await _get_windows_media_state()

        assert state == {"title": "Song", "artist": "Artist", "status": "Playing", "position": 12.5, "duration": 200.0, "shuffle": None, "repeat": None, "can_seek": False, "can_next": False, "can_prev": False}

    @pytest.mark.asyncio
    async def test_extrapolates_position_by_time_elapsed_since_the_smtc_snapshot(self, fake_winsdk_smtc, mocker):
        """Live bug: SMTC only pushes a fresh timeline snapshot when the
        source app calls UpdateTimelineProperties, not continuously -- live
        measurement against a real, currently-playing Spotify session
        showed the raw position already ~1.5s stale by the time it's read
        here. Every downstream consumer (MediaWidget's progress bar,
        LyricsDisplay's karaoke sync) then inherited that lag permanently
        until the next snapshot."""
        mocker.patch("clTerminal.datetime").now.return_value = datetime(2024, 1, 1, 12, 0, 3, tzinfo=timezone.utc)
        session = MagicMock()
        session.get_playback_info.return_value.playback_status = 4  # Playing
        session.try_get_media_properties_async = AsyncMock(return_value=MagicMock(title="Song", artist="Artist"))
        timeline = MagicMock()
        timeline.position.total_seconds.return_value = 12.5
        timeline.end_time.total_seconds.return_value = 200.0
        timeline.last_updated_time = datetime(2024, 1, 1, 12, 0, 1, tzinfo=timezone.utc)  # 2s before "now"
        session.get_timeline_properties.return_value = timeline
        fake_winsdk_smtc.get_current_session.return_value = session

        state = await _get_windows_media_state()

        assert state["position"] == 14.5

    @pytest.mark.asyncio
    async def test_does_not_extrapolate_a_paused_session(self, fake_winsdk_smtc, mocker):
        mocker.patch("clTerminal.datetime").now.return_value = datetime(2024, 1, 1, 12, 0, 3, tzinfo=timezone.utc)
        session = MagicMock()
        session.get_playback_info.return_value.playback_status = 5  # Paused
        session.try_get_media_properties_async = AsyncMock(return_value=MagicMock(title="Song", artist="Artist"))
        timeline = MagicMock()
        timeline.position.total_seconds.return_value = 12.5
        timeline.end_time.total_seconds.return_value = 200.0
        timeline.last_updated_time = datetime(2024, 1, 1, 12, 0, 1, tzinfo=timezone.utc)  # 2s before "now"
        session.get_timeline_properties.return_value = timeline
        fake_winsdk_smtc.get_current_session.return_value = session

        state = await _get_windows_media_state()

        assert state["position"] == 12.5

    @pytest.mark.asyncio
    async def test_extrapolation_is_clamped_to_the_track_duration(self, fake_winsdk_smtc, mocker):
        mocker.patch("clTerminal.datetime").now.return_value = datetime(2024, 1, 1, 12, 0, 30, tzinfo=timezone.utc)
        session = MagicMock()
        session.get_playback_info.return_value.playback_status = 4  # Playing
        session.try_get_media_properties_async = AsyncMock(return_value=MagicMock(title="Song", artist="Artist"))
        timeline = MagicMock()
        timeline.position.total_seconds.return_value = 195.0
        timeline.end_time.total_seconds.return_value = 200.0
        timeline.last_updated_time = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)  # 30s before "now"
        session.get_timeline_properties.return_value = timeline
        fake_winsdk_smtc.get_current_session.return_value = session

        state = await _get_windows_media_state()

        assert state["position"] == 200.0

    @pytest.mark.asyncio
    async def test_returns_none_when_no_session(self, fake_winsdk_smtc):
        fake_winsdk_smtc.get_current_session.return_value = None

        assert await _get_windows_media_state() is None

    @pytest.mark.asyncio
    async def test_returns_none_for_stopped_status(self, fake_winsdk_smtc):
        session = MagicMock()
        session.get_playback_info.return_value.playback_status = 3  # Stopped
        fake_winsdk_smtc.get_current_session.return_value = session

        assert await _get_windows_media_state() is None


class TestWindowsSpotifyState:
    """_get_windows_spotify_state scans every SMTC session for Spotify's own
    (matched by app user model ID) instead of whichever one the OS considers
    "current" -- the free, local counterpart to clSpotify.py's Web-API-based
    status(), used so the media widget's regular polling doesn't have to hit
    the real Spotify API just to show track/artist/position."""

    @pytest.mark.asyncio
    async def test_finds_spotify_among_multiple_sessions(self, fake_winsdk_smtc, mocker):
        now = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        mocker.patch("clTerminal.datetime").now.return_value = now
        browser_session = MagicMock()
        browser_session.source_app_user_model_id = "Chrome"
        spotify_session = MagicMock()
        spotify_session.source_app_user_model_id = "Spotify.exe"
        spotify_session.get_playback_info.return_value.playback_status = 4  # Playing
        spotify_session.try_get_media_properties_async = AsyncMock(return_value=MagicMock(title="Song", artist="Artist"))
        timeline = MagicMock()
        timeline.position.total_seconds.return_value = 5.0
        timeline.end_time.total_seconds.return_value = 180.0
        timeline.last_updated_time = now  # no elapsed time since the snapshot -- no extrapolation
        spotify_session.get_timeline_properties.return_value = timeline
        # Spotify isn't the first (or "current") session -- must not just grab session[0].
        fake_winsdk_smtc.get_sessions.return_value = [browser_session, spotify_session]

        state = await _get_windows_spotify_state()

        assert state == {"title": "Song", "artist": "Artist", "status": "Playing", "position": 5.0, "duration": 180.0, "shuffle": None, "repeat": None, "can_seek": False, "can_next": False, "can_prev": False}

    @pytest.mark.asyncio
    async def test_returns_none_when_spotify_has_no_session(self, fake_winsdk_smtc):
        browser_session = MagicMock()
        browser_session.source_app_user_model_id = "Chrome"
        fake_winsdk_smtc.get_sessions.return_value = [browser_session]

        assert await _get_windows_spotify_state() is None


def _fake_proc(stdout: bytes):
    proc = MagicMock()
    proc.communicate = AsyncMock(return_value=(stdout, b""))
    return proc


class TestLinuxMediaState:
    @pytest.mark.asyncio
    async def test_reads_playing_track(self, mocker):
        procs = [
            _fake_proc(b"Song Title\n"),
            _fake_proc(b"Some Artist\n"),
            _fake_proc(b"Playing\n"),
            _fake_proc(b"12.5\n"),
            _fake_proc(b"200000000\n"),  # microseconds
            _fake_proc(b"On\n"),         # shuffle
            _fake_proc(b"Playlist\n"),   # loop
        ]
        mocker.patch("clTerminal.asyncio.create_subprocess_exec", AsyncMock(side_effect=procs))

        state = await _get_linux_media_state()

        assert state == {"title": "Song Title", "artist": "Some Artist", "status": "Playing", "position": 12.5, "duration": 200.0,
                         "shuffle": True, "repeat": "context", "can_seek": None, "can_next": None, "can_prev": None}

    @pytest.mark.asyncio
    async def test_returns_none_when_not_playing_or_paused(self, mocker):
        procs = [_fake_proc(b"Song Title\n"), _fake_proc(b"Some Artist\n"), _fake_proc(b"Stopped\n")]
        mocker.patch("clTerminal.asyncio.create_subprocess_exec", AsyncMock(side_effect=procs))

        assert await _get_linux_media_state() is None


class TestLinuxSpotifyState:
    """_get_linux_spotify_state targets the MPRIS player named 'spotify'
    specifically (playerctl -l), regardless of which player playerctl
    considers current."""

    @pytest.mark.asyncio
    async def test_finds_spotify_among_multiple_players(self, mocker):
        procs = [
            _fake_proc(b"chromium.instance1\nspotify\n"),  # playerctl -l
            _fake_proc(b"Song Title\n"),
            _fake_proc(b"Some Artist\n"),
            _fake_proc(b"Playing\n"),
            _fake_proc(b"12.5\n"),
            _fake_proc(b"200000000\n"),  # microseconds
            _fake_proc(b"Off\n"),        # shuffle
            _fake_proc(b"None\n"),       # loop
        ]
        mocker.patch("clTerminal.asyncio.create_subprocess_exec", AsyncMock(side_effect=procs))

        state = await _get_linux_spotify_state()

        assert state == {"title": "Song Title", "artist": "Some Artist", "status": "Playing", "position": 12.5, "duration": 200.0,
                         "shuffle": False, "repeat": "off", "can_seek": None, "can_next": None, "can_prev": None}

    @pytest.mark.asyncio
    async def test_returns_none_when_spotify_is_not_running(self, mocker):
        mocker.patch("clTerminal.asyncio.create_subprocess_exec", AsyncMock(return_value=_fake_proc(b"chromium.instance1\n")))

        assert await _get_linux_spotify_state() is None


@pytest.fixture(autouse=True)
def fresh_smtc_manager():
    """The SMTC manager is cached module-wide; every test gets its own fake."""
    clTerminal._reset_smtc_manager()
    yield
    clTerminal._reset_smtc_manager()


class TestDebouncer:
    """One user action fires several OS events a few ms apart; they must
    collapse into a single wake-up of the poll loops."""

    @pytest.mark.asyncio
    async def test_a_burst_of_pokes_fires_the_callback_once(self):
        calls = []
        debouncer = clTerminal._Debouncer(asyncio.get_running_loop(), lambda: calls.append(1), delay=0.02)

        debouncer.poke(); debouncer.poke(); debouncer.poke()
        await asyncio.sleep(0.08)

        assert calls == [1]

    @pytest.mark.asyncio
    async def test_a_later_poke_fires_again(self):
        calls = []
        debouncer = clTerminal._Debouncer(asyncio.get_running_loop(), lambda: calls.append(1), delay=0.02)

        debouncer.poke()
        await asyncio.sleep(0.06)
        debouncer.poke()
        await asyncio.sleep(0.06)

        assert calls == [1, 1]

    @pytest.mark.asyncio
    async def test_pokes_from_another_thread_are_marshalled_onto_the_loop(self):
        calls = []
        loop = asyncio.get_running_loop()
        debouncer = clTerminal._Debouncer(loop, lambda: calls.append(1), delay=0.02)

        await loop.run_in_executor(None, debouncer.poke_threadsafe, "sender", "args")
        await asyncio.sleep(0.08)

        assert calls == [1]


class TestSmtcEventWatcher:
    """Windows listeners: the media keys, Spotify's own buttons and any other
    app all change SMTC state, and each change must wake the poll loops now
    instead of on the next 10s heartbeat."""

    def _session(self):
        session = MagicMock()
        session.add_media_properties_changed.return_value = "props-token"
        session.add_playback_info_changed.return_value = "playback-token"
        return session

    @pytest.mark.asyncio
    async def test_subscribes_to_manager_and_session_events(self, fake_winsdk_smtc):
        session = self._session()
        fake_winsdk_smtc.get_sessions.return_value = [session]
        debouncer = MagicMock()

        await clTerminal.SmtcEventWatcher(debouncer).sync()

        fake_winsdk_smtc.add_current_session_changed.assert_called_once()
        fake_winsdk_smtc.add_sessions_changed.assert_called_once()
        session.add_media_properties_changed.assert_called_once()
        session.add_playback_info_changed.assert_called_once()
        session.add_timeline_properties_changed.assert_called_once()  # only pokes on a position jump
        debouncer.poke.assert_called_once()  # initial refresh

    @pytest.mark.asyncio
    async def test_syncing_again_with_the_same_manager_does_not_resubscribe(self, fake_winsdk_smtc):
        fake_winsdk_smtc.get_sessions.return_value = [self._session()]
        watcher = clTerminal.SmtcEventWatcher(MagicMock())

        await watcher.sync()
        await watcher.sync()

        fake_winsdk_smtc.add_current_session_changed.assert_called_once()

    @pytest.mark.asyncio
    async def test_resubscribes_after_the_manager_was_reset(self, fake_winsdk_smtc):
        from winsdk.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as SMTC
        replacement = MagicMock()
        replacement.get_sessions.return_value = []
        fake_winsdk_smtc.get_sessions.return_value = []
        SMTC.request_async.side_effect = [fake_winsdk_smtc, replacement]
        watcher = clTerminal.SmtcEventWatcher(MagicMock())
        await watcher.sync()

        clTerminal._reset_smtc_manager()  # what the poll loops do after an error
        await watcher.sync()

        fake_winsdk_smtc.add_current_session_changed.assert_called_once()
        replacement.add_current_session_changed.assert_called_once()

    @pytest.mark.asyncio
    async def test_a_sessions_change_swaps_the_per_session_subscriptions(self, fake_winsdk_smtc):
        old_session, new_session = self._session(), self._session()
        fake_winsdk_smtc.get_sessions.return_value = [old_session]
        watcher = clTerminal.SmtcEventWatcher(MagicMock())
        await watcher.sync()

        fake_winsdk_smtc.get_sessions.return_value = [new_session]
        watcher._resubscribe_sessions()

        old_session.remove_media_properties_changed.assert_called_once_with("props-token")
        old_session.remove_playback_info_changed.assert_called_once_with("playback-token")
        new_session.add_playback_info_changed.assert_called_once()


class TestSharedSmtcManager:
    @pytest.mark.asyncio
    async def test_reads_reuse_one_manager_instead_of_requesting_a_new_one_each_time(self, fake_winsdk_smtc):
        from winsdk.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as SMTC
        fake_winsdk_smtc.get_current_session.return_value = None

        await _get_windows_media_state()
        await _get_windows_media_state()
        await _get_windows_spotify_state()

        assert SMTC.request_async.await_count == 1

    @pytest.mark.asyncio
    async def test_simultaneous_first_requests_build_only_one_manager(self, fake_winsdk_smtc):
        """Live finding: at startup the watcher and both poll loops ask at
        once; unguarded, each built its own and the watcher subscribed to a
        manager the polls then replaced."""
        from winsdk.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as SMTC

        async def slow_request():
            await asyncio.sleep(0.01)
            return MagicMock()
        SMTC.request_async.side_effect = slow_request

        managers = await asyncio.gather(clTerminal._get_smtc_manager(), clTerminal._get_smtc_manager(), clTerminal._get_smtc_manager())

        assert SMTC.request_async.call_count == 1
        assert managers[0] is managers[1] is managers[2]

    @pytest.mark.asyncio
    async def test_reset_forces_a_fresh_manager(self, fake_winsdk_smtc):
        from winsdk.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as SMTC
        fake_winsdk_smtc.get_current_session.return_value = None

        await _get_windows_media_state()
        clTerminal._reset_smtc_manager()
        await _get_windows_media_state()

        assert SMTC.request_async.await_count == 2


class TestFollowPlayerctl:
    @pytest.mark.asyncio
    async def test_every_line_playerctl_prints_pokes_the_debouncer(self, mocker):
        async def lines():
            yield b"Playing\n"
            yield b"Paused\n"

        proc = MagicMock(returncode=0)
        proc.stdout = lines()
        proc.wait = AsyncMock()
        create = mocker.patch("clTerminal.asyncio.create_subprocess_exec", AsyncMock(return_value=proc))
        debouncer = MagicMock()

        # The follower restarts playerctl after it exits; stop it at the restart delay.
        mocker.patch("clTerminal.asyncio.sleep", AsyncMock(side_effect=asyncio.CancelledError))
        with pytest.raises(asyncio.CancelledError):
            await clTerminal._follow_playerctl(["status"], debouncer)

        assert debouncer.poke.call_count == 2
        assert create.call_args.args[:4] == ("playerctl", "--all-players", "--follow", "status")


class TestSmtcShuffleRepeatState:
    """shuffle/repeat/can_* come free from the local session, so the UI can
    show them without a Spotify API call."""

    def _playing_session(self, mocker, **info):
        now = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        mocker.patch("clTerminal.datetime").now.return_value = now
        session = MagicMock()
        session.get_playback_info.return_value.playback_status = 4
        for key, value in info.items():
            setattr(session.get_playback_info.return_value, key, value)
        session.try_get_media_properties_async = AsyncMock(return_value=MagicMock(title="Song", artist="Artist"))
        timeline = MagicMock()
        timeline.position.total_seconds.return_value = 1.0
        timeline.end_time.total_seconds.return_value = 100.0
        timeline.last_updated_time = now
        session.get_timeline_properties.return_value = timeline
        return session

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode, name", [(0, "off"), (1, "track"), (2, "context")])
    async def test_repeat_modes_use_the_spotify_api_names(self, fake_winsdk_smtc, mocker, mode, name):
        fake_winsdk_smtc.get_current_session.return_value = self._playing_session(mocker, is_shuffle_active=True, auto_repeat_mode=mode)

        state = await _get_windows_media_state()

        assert state["repeat"] == name
        assert state["shuffle"] is True

    @pytest.mark.asyncio
    async def test_reports_none_when_the_app_does_not_expose_them(self, fake_winsdk_smtc, mocker):
        fake_winsdk_smtc.get_current_session.return_value = self._playing_session(mocker, is_shuffle_active=None, auto_repeat_mode=None)

        state = await _get_windows_media_state()

        assert state["shuffle"] is None
        assert state["repeat"] is None

    @pytest.mark.asyncio
    async def test_reports_which_controls_are_enabled(self, fake_winsdk_smtc, mocker):
        controls = MagicMock(is_playback_position_enabled=True, is_next_enabled=True, is_previous_enabled=False)
        fake_winsdk_smtc.get_current_session.return_value = self._playing_session(mocker, controls=controls)

        state = await _get_windows_media_state()

        assert (state["can_seek"], state["can_next"], state["can_prev"]) == (True, True, False)


class TestSeekDetection:
    """A seek (from our own seek action or inside Spotify) fires nothing but
    timeline events, which also fire every ~4.5s for plain position drift --
    only a jump away from where playback should be by now may poke."""

    def _watcher(self):
        debouncer = MagicMock()
        return clTerminal.SmtcEventWatcher(debouncer), debouncer

    def _session(self, position, playing, app_id="Spotify"):
        session = MagicMock()
        session.source_app_user_model_id = app_id
        session.get_playback_info.return_value.playback_status = 4 if playing else 5
        timeline = MagicMock()
        timeline.position.total_seconds.return_value = position
        timeline.last_updated_time = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        session.get_timeline_properties.return_value = timeline
        return session

    def test_the_first_event_only_records_a_baseline(self, mocker):
        mocker.patch("clTerminal.time.monotonic", return_value=100.0)
        watcher, debouncer = self._watcher()

        watcher._on_timeline_changed(self._session(10.0, playing=False))

        debouncer.poke_threadsafe.assert_not_called()

    def test_normal_drift_while_paused_does_not_poke(self, mocker):
        mocker.patch("clTerminal.time.monotonic", side_effect=[100.0, 104.5])
        watcher, debouncer = self._watcher()

        watcher._on_timeline_changed(self._session(10.0, playing=False))
        watcher._on_timeline_changed(self._session(10.0, playing=False))

        debouncer.poke_threadsafe.assert_not_called()

    def test_a_jump_in_position_pokes(self, mocker):
        mocker.patch("clTerminal.time.monotonic", side_effect=[100.0, 101.0])
        watcher, debouncer = self._watcher()

        watcher._on_timeline_changed(self._session(10.0, playing=False))
        watcher._on_timeline_changed(self._session(70.0, playing=False))

        debouncer.poke_threadsafe.assert_called_once()

    def test_playback_that_advances_as_expected_does_not_poke(self, mocker):
        """Playing: 4.5s of wall-clock should move the position ~4.5s."""
        now = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        mocker.patch("clTerminal.datetime").now.return_value = now
        mocker.patch("clTerminal.time.monotonic", side_effect=[100.0, 104.5])
        watcher, debouncer = self._watcher()

        watcher._on_timeline_changed(self._session(10.0, playing=True))
        watcher._on_timeline_changed(self._session(14.5, playing=True))

        debouncer.poke_threadsafe.assert_not_called()

    def test_each_app_keeps_its_own_baseline(self, mocker):
        mocker.patch("clTerminal.time.monotonic", side_effect=[100.0, 101.0])
        watcher, debouncer = self._watcher()

        watcher._on_timeline_changed(self._session(10.0, playing=False, app_id="Spotify"))
        watcher._on_timeline_changed(self._session(500.0, playing=False, app_id="Firefox"))

        debouncer.poke_threadsafe.assert_not_called()

    def test_a_session_that_errors_is_ignored(self):
        watcher, debouncer = self._watcher()
        session = MagicMock()
        session.get_timeline_properties.side_effect = OSError("gone")

        watcher._on_timeline_changed(session)

        debouncer.poke_threadsafe.assert_not_called()
