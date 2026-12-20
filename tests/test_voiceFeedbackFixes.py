"""Fixes from the first live test of the voice-control batch: the lists that did not speak, the double replies, the screen that hung the terminal service,
an app that was not focused when it was running, and the two new dashboard pieces (the device menu and the note cards)."""
import json
import os
import shutil
import subprocess
import sys
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
sys.path.insert(0, os.path.join(ROOT, 'src'))
from clDaemon import CentralDaemon


@pytest.fixture
def daemon(mocker):
    def fake_slm(core_config):
        engine = MagicMock(enabled=False)
        engine.parse_intent_async = AsyncMock(return_value=None)
        engine.generate_reply_async = AsyncMock(return_value=None)
        return engine
    mocker.patch("clDaemon.SLMInferenceEngine", side_effect=fake_slm)
    mocker.patch("clDaemon.ReplySLMEngine", side_effect=fake_slm)
    d = CentralDaemon()
    d.loader.update_json_atomic = MagicMock()
    return d


# ------------------------------------------------------------------------------------------------ reminders
class TestListMyReminders:
    @pytest.fixture
    def utilities(self, mocker, tmp_path):
        import clUtilities
        mocker.patch.object(clUtilities, "REMINDERS_DIR", str(tmp_path))
        u = clUtilities.JarvisUtilities()
        u.mqtt_client = AsyncMock()
        return u

    def _write(self, tmp_path, rid, text, hours):
        from datetime import datetime, timedelta
        (tmp_path / f"{rid}.json").write_text(json.dumps({"id": rid, "text": text, "time": (datetime.now() + timedelta(hours=hours)).isoformat()}))

    def _feedback(self, u):
        return [json.loads(c.args[1]) for c in u.mqtt_client.publish.call_args_list if c.args[0] == "jarvis/feedback"][0]

    @pytest.mark.asyncio
    async def test_the_list_is_spoken(self, utilities, tmp_path):
        self._write(tmp_path, "1", "call the bank", 2)
        self._write(tmp_path, "2", "water the plants", 5)
        await utilities.handle_reminder_list()
        fb = self._feedback(utilities)
        assert fb["action"] == "list" and fb["device"] == "reminders"
        assert fb["message"].startswith("You have 2 reminders: call the bank at") and "water the plants" in fb["message"]

    @pytest.mark.asyncio
    async def test_none_is_said_too(self, utilities):
        await utilities.handle_reminder_list()
        assert self._feedback(utilities)["message"] == "You have no reminders scheduled."

    @pytest.mark.asyncio
    async def test_a_long_list_names_three_and_counts_the_rest(self, utilities, tmp_path):
        for i in range(5):
            self._write(tmp_path, str(i), f"task {i}", i + 1)
        await utilities.handle_reminder_list()
        assert self._feedback(utilities)["message"].endswith("and 2 more.")

    @pytest.mark.asyncio
    async def test_delete_mode_asks_which_one(self, utilities, tmp_path):
        self._write(tmp_path, "1", "call the bank", 2)
        await utilities.handle_reminder_list(is_delete_mode=True)
        fb = self._feedback(utilities)
        assert fb["action"] == "request_delete_selection" and "Which one would you like to delete" in fb["message"]

    @pytest.mark.asyncio
    async def test_delete_mode_with_nothing_to_delete_does_not_ask(self, utilities):
        await utilities.handle_reminder_list(is_delete_mode=True)
        fb = self._feedback(utilities)
        assert fb["action"] == "list" and fb["message"] == "You have no reminders scheduled."

    @pytest.mark.asyncio
    async def test_the_number_picks_the_reminder_to_delete(self, daemon):
        daemon.active_context = {"type": "reminder_delete", "expires_at": time.time() + 30, "reminders": [{"id": "a"}, {"id": "b"}]}
        queue, _ = await daemon.route_voice_command("1")
        assert queue == [({"id": "b"}, "reminder.delete")]
        assert daemon.active_context["type"] is None

    @pytest.mark.asyncio
    async def test_a_number_out_of_range_deletes_nothing(self, daemon):
        daemon.active_context = {"type": "reminder_delete", "expires_at": time.time() + 30, "reminders": [{"id": "a"}]}
        queue, _ = await daemon.route_voice_command("5")
        assert "reminder.delete" not in [a for _, a in (queue or [])]


# ------------------------------------------------------------------------------------------------ one voice per command
class TestNoDoubleReply:
    @pytest.mark.asyncio
    async def test_an_actuator_error_cancels_the_optimistic_reply(self, daemon):
        client = AsyncMock()
        daemon._error_spoken_at = time.monotonic() + 5          # the failure arrived while the reply was being made
        await daemon._speak_natural_reply(client, "spotify.control", {"action": "play"}, "play x", False, None, {"target_topic": "t", "command": {}})
        client.publish.assert_not_called()

    @pytest.mark.asyncio
    async def test_an_old_error_does_not_silence_the_next_command(self, daemon):
        client = AsyncMock()
        daemon._error_spoken_at = time.monotonic() - 5
        await daemon._speak_natural_reply(client, "spotify.control", {"action": "play"}, "play x", False, None, {"target_topic": "t", "command": {}})
        assert client.publish.call_args.args[0] == "jarvis/sys/tts_request"

    def test_the_lists_speak_for_themselves(self):
        src = open(os.path.join(ROOT, "src", "clDaemon.py"), encoding="utf-8").read()
        assert '"intent_set_default_light", "list_saved"' in src
        assert 'action_id in ("reminder.list", "reminder.pick_delete"' in src


# ------------------------------------------------------------------------------------------------ the terminal service
@pytest.fixture
def terminal(mocker):
    import clTerminal
    mocker.patch.object(clTerminal.TerminalManager, "_load_shortcuts")
    mocker.patch("clTerminal.subprocess.Popen")
    m = clTerminal.TerminalManager()
    m.shortcuts = {"apps": {"discord": {"windows": "Update.exe --processStart Discord.exe", "windows_kill": "Discord.exe",
                                         "linux": "/usr/bin/flatpak run com.discordapp.Discord", "linux_kill": "Discord"}}, "folders": {}, "system_keywords": {}}
    return m


class TestOpeningARunningApp:
    def test_a_running_app_is_brought_to_the_front_not_launched_again(self, terminal, mocker):
        import clTerminal
        mocker.patch.object(clTerminal, "CURRENT_OS", "windows")
        focus = mocker.patch.object(terminal, "_focus_app", return_value=True)
        assert terminal._handle_open("discord") == (True, "Brought discord to the front.")
        focus.assert_called_once_with("Discord.exe")
        clTerminal.subprocess.Popen.assert_not_called()

    def test_one_that_is_not_running_is_launched(self, terminal, mocker):
        import clTerminal
        mocker.patch.object(clTerminal, "CURRENT_OS", "windows")
        mocker.patch.object(terminal, "_focus_app", return_value=False)
        assert terminal._handle_open("discord") == (True, "Launched application: discord")
        assert clTerminal.subprocess.Popen.call_args.args[0] == "Update.exe --processStart Discord.exe"

    def test_a_focus_error_falls_back_to_launching(self, terminal, mocker):
        import clTerminal
        mocker.patch.object(clTerminal, "CURRENT_OS", "windows")
        mocker.patch.object(terminal, "_focus_app", side_effect=OSError("no"))
        assert terminal._handle_open("discord")[1] == "Launched application: discord"

    def test_any_running_app_is_focused_not_only_the_listed_ones(self, terminal, mocker):
        import clTerminal
        mocker.patch.object(clTerminal, "CURRENT_OS", "windows")
        focus = mocker.patch.object(terminal, "_focus_app", return_value=True)
        assert terminal._handle_open("notepad") == (True, "Brought notepad to the front.")
        focus.assert_called_once_with("notepad.exe")

    def test_an_unknown_name_that_is_not_running_is_still_not_found(self, terminal, mocker):
        import clTerminal
        mocker.patch.object(clTerminal, "CURRENT_OS", "windows")
        mocker.patch.object(terminal, "_focus_app", return_value=False)
        assert terminal._handle_open("zzzqq") == (False, "Target 'zzzqq' not found.")

    def test_a_voiced_name_cannot_smuggle_a_path_into_the_lookup(self, terminal, mocker):
        import clTerminal
        mocker.patch.object(clTerminal, "CURRENT_OS", "windows")
        focus = mocker.patch.object(terminal, "_focus_app", return_value=False)
        terminal._handle_open("zz\\evil/app")
        assert focus.call_args.args[0] == "zzevilapp.exe"

    def test_firefox_is_a_known_app_with_its_own_kill_target(self):
        apps = json.load(open(os.path.join(ROOT, "config", "system.json"), encoding="utf-8"))["apps"]
        assert apps["firefox"]["windows_kill"] == "firefox.exe" and "chrome" in apps and "edge" in apps

    def test_the_browser_is_focused_when_one_is_already_open(self, terminal, mocker):
        import clTerminal
        mocker.patch.object(clTerminal, "CURRENT_OS", "windows")
        mocker.patch.object(terminal, "_focus_app", side_effect=lambda exe: exe == "firefox.exe")
        opened = mocker.patch("clTerminal.webbrowser.open")
        assert terminal._handle_open("browser") == (True, "Brought the browser to the front.")
        opened.assert_not_called()

    def test_linux_looks_for_the_window_by_its_class(self, terminal, mocker):
        import clTerminal
        mocker.patch.object(clTerminal, "CURRENT_OS", "linux")
        mocker.patch("clTerminal.shutil.which", side_effect=lambda n: "/usr/bin/wmctrl" if n == "wmctrl" else None)
        run = mocker.patch("clTerminal.subprocess.run", return_value=MagicMock(returncode=0))
        assert clTerminal.TerminalManager._focus_app("Discord") is True
        assert run.call_args.args[0] == ["wmctrl", "-x", "-a", "Discord"]

    def test_linux_without_either_tool_just_launches(self, mocker):
        import clTerminal
        mocker.patch.object(clTerminal, "CURRENT_OS", "linux")
        mocker.patch("clTerminal.shutil.which", return_value=None)
        assert clTerminal._linux_focus_app("Discord") is False

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows windows")
    def test_the_windows_helper_finds_nothing_for_an_app_that_is_not_there(self):
        import clTerminal
        assert clTerminal._windows_focus_app("no_such_app_here.exe") is False


class TestClosingAnApp:
    def test_the_kill_is_reported_by_what_happened(self, terminal, mocker):
        import clTerminal
        mocker.patch.object(clTerminal, "CURRENT_OS", "windows")
        run = mocker.patch("clTerminal.subprocess.run", return_value=MagicMock(returncode=0))
        assert terminal._handle_close("discord") == (True, "Sent termination signal to process: Discord.exe")
        assert run.call_args.args[0] == ["taskkill", "/F", "/IM", "Discord.exe", "/T"]

    def test_an_app_that_was_not_running_is_said_so(self, terminal, mocker):
        import clTerminal
        mocker.patch.object(clTerminal, "CURRENT_OS", "windows")
        mocker.patch("clTerminal.subprocess.run", return_value=MagicMock(returncode=128))
        assert terminal._handle_close("discord") == (False, "Discord is not running.")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows display")
class TestTheScreen:
    def test_the_monitor_is_switched_by_posting_never_by_a_blocking_broadcast(self, terminal, mocker):
        import clTerminal
        mocker.patch.object(clTerminal, "CURRENT_OS", "windows")
        user32 = MagicMock()
        mocker.patch("ctypes.windll", MagicMock(user32=user32, kernel32=MagicMock()), create=True)
        assert terminal._handle_power("eco_mode_on")[0] is True
        user32.PostMessageW.assert_called_once_with(0xFFFF, 0x0112, 0xF170, 2)
        user32.SendMessageW.assert_not_called()

    def test_waking_it_posts_the_power_on_and_nudges_the_mouse(self, terminal, mocker):
        import clTerminal
        mocker.patch.object(clTerminal, "CURRENT_OS", "windows")
        user32, kernel32 = MagicMock(), MagicMock()
        mocker.patch("ctypes.windll", MagicMock(user32=user32, kernel32=kernel32), create=True)
        assert terminal._handle_power("eco_mode_off")[0] is True
        user32.PostMessageW.assert_called_once_with(0xFFFF, 0x0112, 0xF170, -1)
        kernel32.SetThreadExecutionState.assert_called_once()
        assert user32.mouse_event.call_count == 2


class TestOneStuckCommandDoesNotFreezeTheService:
    def test_the_listener_gives_up_on_a_command_after_a_timeout(self):
        import clTerminal
        src = open(clTerminal.__file__, encoding="utf-8").read()
        assert "asyncio.wait_for(asyncio.to_thread(" in src and "timeout=COMMAND_TIMEOUT_S" in src
        assert 0 < clTerminal.COMMAND_TIMEOUT_S <= 60


# ------------------------------------------------------------------------------------------------ the page
def _node(script):
    out = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


def _module(name):
    return "file:///" + os.path.join(ROOT, "web", "js", name).replace("\\", "/")


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
class TestDeviceMenuModel:
    def menu(self, answer):
        return _node(f'import {{ deviceMenu }} from "{_module("devices-model.js")}";\nconsole.log(JSON.stringify(deviceMenu({json.dumps(answer)})))')

    def test_the_active_device_comes_first_then_by_name(self):
        m = self.menu({"devices": [{"id": "b", "name": "Zed", "type": "Speaker"}, {"id": "a", "name": "Alpha", "type": "Computer"},
                                   {"id": "c", "name": "Mid", "type": "Smartphone", "is_active": True}]})
        assert [r["name"] for r in m["rows"]] == ["Mid", "Alpha", "Zed"] and m["rows"][0]["active"] is True
        assert [r["kind"] for r in m["rows"]] == ["Phone", "Computer", "Speaker"] and m["note"] == ""

    def test_nothing_listed_says_what_to_do(self):
        assert "Open Spotify" in self.menu({"devices": []})["note"]

    def test_an_error_is_not_mistaken_for_no_devices(self):
        assert self.menu({"devices": [], "error": "x"})["note"] == "Spotify did not answer."

    @pytest.mark.parametrize("answer", [None, {}, {"devices": "no"}, {"devices": [None, {"name": "no id"}]}])
    def test_garbage_gives_an_empty_menu(self, answer):
        assert self.menu(answer)["rows"] == []

    def test_the_media_window_has_the_button_and_asks_for_the_list(self):
        media = open(os.path.join(ROOT, "web", "js", "media.js"), encoding="utf-8").read()
        assert 'ctl({ action: "devices" })' in media and 'ctl({ action: "transfer_to", device_id: r.id })' in media
        assert 'bridge.on("jarvis/sys/spotify_devices"' in media and os.path.exists(os.path.join(ROOT, "assets", "icons", "devices.svg"))


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
class TestNoteCards:
    NOW = "new Date(2026, 11, 19, 15, 0)"

    def card(self, note):
        return _node(f'import {{ noteCard }} from "{_module("notes-model.js")}";\nconsole.log(JSON.stringify(noteCard({json.dumps(note)}, {self.NOW})))')

    def when(self, iso):
        return _node(f'import {{ whenLabel }} from "{_module("notes-model.js")}";\nconsole.log(JSON.stringify(whenLabel({json.dumps(iso)}, {self.NOW})))')

    def test_when_a_note_was_made(self):
        assert self.when("2026-12-19T09:05:00") == "Today 09:05"
        assert self.when("2026-12-18T23:59:00") == "Yesterday"
        assert self.when("2026-12-01T10:00:00") == "1 Dec"
        assert self.when("2025-03-04T10:00:00") == "4 Mar 2025"
        assert self.when("garbage") == "" and self.when(None) == ""

    def test_a_card_squeezes_the_text_to_a_preview(self):
        c = self.card({"title": " Shopping ", "text": "milk\n\n  eggs\nbread", "time_created": "2026-12-19T10:00:00"})
        assert c == {"title": "Shopping", "untitled": False, "preview": "milk eggs bread", "words": 3, "when": "Today 10:00"}

    def test_an_untitled_empty_note(self):
        c = self.card({"id": "1", "title": "", "text": ""})
        assert c["title"] == "New note" and c["untitled"] is True and c["preview"] == "" and c["words"] == 0

    def test_a_long_note_is_cut(self):
        c = self.card({"text": "word " * 100})
        assert c["preview"].endswith("…") and len(c["preview"]) <= 161 and c["words"] == 100



# ------------------------------------------------------------------------------------------------ phrasings that went to the wrong action
class TestTodoPhrasings:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("phrase, task", [("add buy groceries to my todo list", "buy groceries"), ("add milk to my to do list", "milk"),
                                              ("add call mom to the todo list", "call mom")])
    async def test_adding_a_task_is_not_reading_the_list(self, daemon, phrase, task):
        queue, _ = await daemon.route_voice_command(phrase)
        assert queue == [({"task": task}, "todo.create")]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("phrase", ["show my todo list", "show my to do list", "what is on my todo list"])
    async def test_reading_the_list_still_reads_it(self, daemon, phrase):
        queue, _ = await daemon.route_voice_command(phrase)
        assert [a for _, a in queue] == ["todo.list"]
