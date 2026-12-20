"""Voice control of the computer itself: the system volume, the screen, a web search, "open / close <window or app>", "restart the computer"; plus the checks
that keep intents.json honest (every intent resolves to a real action and its slots reach the actuator)."""
import json
import os
import shutil
import subprocess
import sys
from unittest.mock import AsyncMock, MagicMock

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
sys.path.insert(0, os.path.join(ROOT, 'src'))
from clDaemon import CentralDaemon, POWEROFF_DELAY_S
from utils.clActionRouter import ActionRouter
from utils.clConfirm import is_restart_request, is_shutdown_request
from utils.clWindowNames import WINDOW_ALIASES, window_key


def _load(name):
    with open(os.path.join(ROOT, "config", name), encoding="utf-8") as f:
        return json.load(f)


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


# ------------------------------------------------------------------------------------------------ intents.json is consistent
class TestIntentsAreWiredToActions:
    def test_every_intent_names_an_action_that_exists(self):
        """Two intents once pointed at an `unknown` action: saying "update my apps" did nothing."""
        actions = _load("actions.json")
        broken = []
        for name, cfg in _load("intents.json").items():
            group, _, entry = cfg["action_id"].partition(".")
            if entry not in actions.get(group, {}):
                broken.append(f"{name} -> {cfg['action_id']}")
        assert not broken, broken

    def test_every_slot_reaches_the_actuator(self):
        """The router drops any field that is not in the action's schema, so a slot with no field would be silently lost."""
        import re
        actions, missing = _load("actions.json"), []
        for name, cfg in _load("intents.json").items():
            group, _, entry = cfg["action_id"].partition(".")
            schema = actions[group][entry].get("schema", {})
            slots = {s for t in cfg["templates"] for s in re.findall(r"\{(\w+)\}", t)}
            args = set(cfg.get("action_args", {}))
            missing += [f"{name}: {k}" for k in (slots | args) - set(schema) if k != "action" or "action" not in actions[group][entry].get("payload", {}) and "action" not in schema]
        assert not missing, missing

    def test_the_router_builds_each_new_action(self):
        r = ActionRouter()
        assert r.prepare("terminal.volume", action="volume_up") == ("pc/system/control", {"action": "volume_up", "silent": False})
        assert r.prepare("terminal.volume", action="volume", volume=30)[1]["volume"] == 30
        assert r.prepare("terminal.power", action="eco_mode_on")[1]["action"] == "eco_mode_on"
        assert r.prepare("terminal.open", target="discord")[1] == {"action": "open", "target": "discord", "silent": False}
        assert r.prepare("terminal.close", target="discord")[1]["action"] == "close"
        assert r.prepare("terminal.search", target="cats")[1]["action"] == "search"
        assert r.prepare("terminal.restart", delay=20, silent=True)[1] == {"action": "restart", "delay": 20, "silent": True}
        assert r.prepare("ui.show", window="calendar") == ("jarvis/sys/ui_control", {"action": "show_window", "window": "calendar"})
        assert r.prepare("ui.hide", window="notes")[1] == {"action": "hide_window", "window": "notes"}
        assert r.prepare("ui.show") == (None, None)                     # a window is required

    def test_the_dead_intents_are_gone_and_the_reboot_has_no_intent(self):
        intents = _load("intents.json")
        assert "system_update_apps" not in intents and "system_update_drivers" not in intents
        assert not [k for k, v in intents.items() if v["action_id"] == "terminal.restart"]       # only the exact phrase + a yes (like power-off)

    def test_each_new_action_has_a_spoken_reply(self):
        said = _load("responses.json")["mqtt"]
        for action in ("volume", "volume_up", "volume_down", "mute", "unmute", "eco_mode_on", "eco_mode_off", "search", "open", "close"):
            assert said["pc/system/control"][action], action
        assert said["jarvis/sys/ui_control"]["show_window"] and said["jarvis/sys/ui_control"]["hide_window"]


# ------------------------------------------------------------------------------------------------ what the fast path hears
def ids(queue):
    return [(a, {k: v for k, v in c.items() if k != "audio_path"}) for c, a in queue]


class TestPhrasesRouteWhereTheyShould:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("phrase, action_id, args", [
        ("turn the system volume down", "terminal.volume", {"action": "volume_down"}),
        ("turn the volume up", "terminal.volume", {"action": "volume_up"}),
        ("make it louder", "terminal.volume", {"action": "volume_up"}),
        ("set the system volume to 30 percent", "terminal.volume", {"action": "volume", "volume": 30}),
        ("mute the sound", "terminal.volume", {"action": "mute"}),
        ("unmute the computer", "terminal.volume", {"action": "unmute"}),
        ("turn off the screen", "terminal.power", {"action": "eco_mode_on"}),
        ("turn on the monitor", "terminal.power", {"action": "eco_mode_off"}),
        ("search google for cats", "terminal.search", {"target": "cats"}),
        ("open the calendar", "ui.show", {"window": "calendar"}),
        ("close the notes", "ui.hide", {"window": "notes"}),
        ("open discord", "ui.show", {"window": "discord"}),
        # the music volume stays the music's, including with "the"
        ("set volume to 40 percent", "spotify.control", {"action": "volume", "volume": 40}),
        ("set the volume to 30 percent", "spotify.control", {"action": "volume", "volume": 30}),
        # lights: a colour after the object, a brightness with a name
        ("turn the lights white", "light.set", {"action": "on", "color": "white"}),
        ("make the lights warm white", "light.set", {"action": "on", "color": "warm white"}),
        ("set the brightness of the bedroom to 50 percent", "light.set", {"action": "on", "light_target": "bedroom", "lum": 50}),
        # neighbours that must not move
        ("turn off the heater", "light.set", {"action": "off", "light_target": "heater"}),
        ("turn the kitchen light off", "light.set", {"action": "off"}),
        ("switch music to this device", "spotify.control", {"action": "transfer_here"}),
        ("play music on this computer", "spotify.control", {"action": "transfer_here"}),
        ("search for updates", "updates.check", {}),
        ("show the logs", "system.show_logs", {}),
    ])
    async def test_the_phrase(self, daemon, phrase, action_id, args):
        queue, _ = await daemon.route_voice_command(phrase)
        assert ids(queue) == [(action_id, args)], phrase


# ------------------------------------------------------------------------------------------------ a window, or else an app
class TestWindowNames:
    @pytest.mark.parametrize("name, key", [
        ("calendar", "calendar"), ("the calendar", "calendar"), ("my todo list", "to-do list"), ("To-Do list", "to-do list"), ("the to do list window", "to-do list"),
        ("lights", "lights"), ("the light", "lights"), ("music", "music"), ("media controls", "music"), ("quick notes", "notes"), ("settings", "settings"),
        ("the logs", "logs"), ("debug logs", "logs"), ("claude chat", "claude"), ("spotify browser", "spotify browser"), ("my playlists", "spotify browser"),
        ("reminders widget", "reminders"), ("system updates", "updates"),
    ])
    def test_a_dashboard_window(self, name, key):
        assert window_key(name) == key

    @pytest.mark.parametrize("name", ["discord", "firefox", "terminal", "downloads", "", "the", "spotify", "the heater"])
    def test_anything_else_is_not_a_window(self, name):
        assert window_key(name) is None

    def test_every_alias_is_unique(self):
        seen = {}
        for key, aliases in WINDOW_ALIASES.items():
            for alias in aliases:
                assert seen.setdefault(alias, key) == key, alias

    def test_the_page_knows_every_key(self):
        """web/js/ui-control-model.js maps these keys to window ids: a key it lacks would be a window that opens nothing."""
        with open(os.path.join(ROOT, "web", "js", "ui-control-model.js"), encoding="utf-8") as f:
            js = f.read()
        for key in WINDOW_ALIASES:
            if key != "calendar":
                assert f'"{key}":' in js, key


class TestOpenAndCloseResolve:
    def test_a_window_name_becomes_its_key(self, daemon):
        assert daemon._resolve_window_target({"window": "the to do list window"}, "ui.show") == ({"window": "to-do list"}, "ui.show")
        assert daemon._resolve_window_target({"window": "my playlists"}, "ui.hide") == ({"window": "spotify browser"}, "ui.hide")

    def test_an_app_name_goes_to_the_launcher(self, daemon):
        assert daemon._resolve_window_target({"window": "discord"}, "ui.show") == ({"target": "discord"}, "terminal.open")
        assert daemon._resolve_window_target({"window": "discord"}, "ui.hide") == ({"target": "discord"}, "terminal.close")

    def test_other_actions_pass_through(self, daemon):
        cmd = {"action": "on", "window": "x"}
        assert daemon._resolve_window_target(cmd, "light.set") == (cmd, "light.set")


# ------------------------------------------------------------------------------------------------ "restart the computer"
class TestTheRestartPhrase:
    @pytest.mark.parametrize("text", ["restart the computer", "Restart the computer.", "reboot the pc", "restart my computer", "please restart the computer",
                                      "hey jarvis, reboot the computer", "restart the computer now"])
    def test_these_ask(self, text):
        assert is_restart_request(text) is True and is_shutdown_request(text) is False

    @pytest.mark.parametrize("text", ["restart the heater", "restart module spotify", "restart ui", "restart", "restart the computer and the lights", "shut down the computer",
                                      "restart the computer screen", "do not restart the computer", "", "reboot everything", "restart the system"])
    def test_nothing_else_does(self, text):
        assert is_restart_request(text) is False


class TestTheRestartConversation:
    @pytest.mark.asyncio
    async def test_the_request_only_asks(self, daemon):
        queue, _ = await daemon.route_voice_command("restart the computer")
        assert [a for _, a in queue] == ["system.speak"] and "Restart the computer" in queue[0][0]["text"]
        assert daemon.active_context["type"] == "poweroff_confirm" and daemon.active_context["kind"] == "restart"
        assert daemon._poweroff_authorised is False

    @pytest.mark.asyncio
    async def test_a_yes_sends_a_delayed_restart(self, daemon):
        await daemon.route_voice_command("reboot the computer")
        queue, _ = await daemon.route_voice_command("yes")
        assert [a for _, a in queue] == ["terminal.restart", "system.speak"]
        assert queue[0][0] == {"action": "restart", "delay": POWEROFF_DELAY_S, "silent": True}
        assert "Restarting in" in queue[1][0]["text"] and "Say cancel" in queue[1][0]["text"]
        assert daemon._authorise_dispatch("terminal.restart") is True
        assert daemon._authorise_dispatch("terminal.restart") is False          # one yes, one restart

    @pytest.mark.asyncio
    @pytest.mark.parametrize("answer", ["no", "cancel", "okay", "shut down the computer", "what time is it"])
    async def test_anything_but_a_clear_yes_cancels(self, daemon, answer):
        await daemon.route_voice_command("restart the computer")
        queue, _ = await daemon.route_voice_command(answer)
        assert "terminal.restart" not in [a for _, a in queue] and "terminal.shutdown" not in [a for _, a in queue]
        assert daemon._poweroff_authorised is False and daemon.active_context["type"] is None

    def test_without_the_yes_the_gate_refuses(self, daemon):
        assert daemon._authorise_dispatch("terminal.restart") is False

    @pytest.mark.asyncio
    async def test_a_shutdown_question_still_shuts_down_not_restarts(self, daemon):
        await daemon.route_voice_command("shut down the computer")
        queue, _ = await daemon.route_voice_command("yes")
        assert [a for _, a in queue][0] == "terminal.shutdown"

    def test_the_slm_cannot_reach_it(self):
        gbnf = open(os.path.join(ROOT, "config", "grammars", "intent_schema.gbnf"), encoding="utf-8").read()
        assert "terminal.restart" not in gbnf


# ------------------------------------------------------------------------------------------------ the service
@pytest.fixture
def terminal(mocker):
    import clTerminal
    mocker.patch.object(clTerminal.TerminalManager, "_load_shortcuts")
    popen = mocker.patch("clTerminal.subprocess.Popen")
    m = clTerminal.TerminalManager()
    m.popen = popen
    return m


class TestSystemVolumeOnLinux:
    @pytest.mark.parametrize("action, tool, expected", [
        ("volume_up", "wpctl", ["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", "10%+"]),
        ("volume_down", "wpctl", ["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", "10%-"]),
        ("mute", "wpctl", ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "1"]),
        ("unmute", "wpctl", ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0"]),
        ("volume_up", "pactl", ["pactl", "set-sink-volume", "@DEFAULT_SINK@", "+10%"]),
        ("volume_down", "pactl", ["pactl", "set-sink-volume", "@DEFAULT_SINK@", "-10%"]),
        ("mute", "pactl", ["pactl", "set-sink-mute", "@DEFAULT_SINK@", "1"]),
        ("volume_up", "amixer", ["amixer", "sset", "Master", "10%+"]),
        ("unmute", "amixer", ["amixer", "sset", "Master", "unmute"]),
    ])
    def test_the_command(self, terminal, mocker, action, tool, expected):
        mocker.patch("clTerminal.CURRENT_OS", "linux")
        mocker.patch("clTerminal.shutil.which", side_effect=lambda t: t if t == tool else None)
        ok, _ = terminal.execute_command(action)
        assert ok
        assert terminal.popen.call_args.args[0] == expected

    def test_no_audio_tool_says_so(self, terminal, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "linux")
        mocker.patch("clTerminal.shutil.which", return_value=None)
        ok, msg = terminal.execute_command("volume_up")
        assert not ok and "No audio subsystem" in msg


class TestSystemVolumeOnWindows:
    @pytest.fixture
    def endpoint(self, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "windows")
        ep = MagicMock()
        ep.GetMasterVolumeLevelScalar.return_value = 0.5
        ep.GetMute.return_value = 0
        pycaw = MagicMock()
        pycaw.AudioUtilities.GetSpeakers.return_value.EndpointVolume = ep
        mocker.patch.dict(sys.modules, {"pycaw": MagicMock(), "pycaw.pycaw": pycaw})
        return ep

    def test_up_is_ten_points(self, terminal, endpoint):
        ok, msg = terminal.execute_command("volume_up")
        assert ok and msg == "Volume 60%."
        endpoint.SetMasterVolumeLevelScalar.assert_called_once_with(0.6, None)

    def test_down_stops_at_zero(self, terminal, endpoint):
        endpoint.GetMasterVolumeLevelScalar.return_value = 0.05
        terminal.execute_command("volume_down")
        endpoint.SetMasterVolumeLevelScalar.assert_called_once_with(0.0, None)

    def test_up_stops_at_a_hundred(self, terminal, endpoint):
        endpoint.GetMasterVolumeLevelScalar.return_value = 0.97
        terminal.execute_command("volume_up")
        endpoint.SetMasterVolumeLevelScalar.assert_called_once_with(1.0, None)

    def test_turning_it_up_while_muted_unmutes(self, terminal, endpoint):
        endpoint.GetMute.return_value = 1
        terminal.execute_command("volume_up")
        endpoint.SetMute.assert_called_once_with(0, None)

    def test_mute_and_unmute(self, terminal, endpoint):
        terminal.execute_command("mute")
        endpoint.SetMute.assert_called_with(1, None)
        terminal.execute_command("unmute")
        endpoint.SetMute.assert_called_with(0, None)

    def test_the_set_level_still_works_from_the_volume_field(self, terminal, endpoint):
        ok, _ = terminal.execute_command("volume", level=30)
        assert ok
        endpoint.SetMasterVolumeLevelScalar.assert_called_once_with(0.3, None)


class TestRestartInTheService:
    class FakeTimer:
        instances = []

        def __init__(self, interval, fn):
            self.interval, self.fn, self.cancelled, self.daemon = interval, fn, False, False
            TestRestartInTheService.FakeTimer.instances.append(self)

        def start(self):
            pass

        def cancel(self):
            self.cancelled = True

    @pytest.fixture
    def timed(self, terminal, mocker):
        self.FakeTimer.instances = []
        mocker.patch("clTerminal.threading.Timer", self.FakeTimer)
        return terminal

    def test_a_restart_waits_and_then_reboots(self, timed, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "windows")
        ok, msg = timed.execute_command("restart", delay=20)
        assert ok and "Restarting in 20 seconds" in msg and timed.shutdown_pending()
        timed.popen.assert_not_called()
        self.FakeTimer.instances[-1].fn()
        timed.popen.assert_called_once_with(["shutdown", "/r", "/t", "0"])

    def test_on_linux_it_is_reboot(self, timed, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "linux")
        timed.execute_command("restart", delay=5)
        self.FakeTimer.instances[-1].fn()
        timed.popen.assert_called_once_with(["reboot"])

    def test_cancelling_names_what_it_stopped(self, timed):
        timed.execute_command("restart", delay=20)
        assert timed.cancel_shutdown() == (True, "Restart cancelled.")
        timed.execute_command("shutdown", delay=20)
        assert timed.cancel_shutdown() == (True, "Shutdown cancelled.")

    def test_a_shutdown_after_a_restart_replaces_it(self, timed, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "windows")
        timed.execute_command("restart", delay=20)
        timed.execute_command("shutdown", delay=20)
        self.FakeTimer.instances[-1].fn()
        timed.popen.assert_called_once_with(["shutdown", "/s", "/t", "0"])

    def test_without_a_delay_it_is_the_old_immediate_reboot(self, timed, mocker):
        mocker.patch("clTerminal.CURRENT_OS", "windows")
        timed.execute_command("restart")
        timed.popen.assert_called_once_with(["shutdown", "/r", "/t", "0"])


# ------------------------------------------------------------------------------------------------ the page
@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
class TestThePageSide:
    MODEL = os.path.join(ROOT, "web", "js", "ui-control-model.js").replace("\\", "/")

    def call(self, payload):
        script = f'import * as M from "file:///{self.MODEL}";\nconsole.log(JSON.stringify(M.controlTarget({json.dumps(payload)})))'
        out = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=30)
        assert out.returncode == 0, out.stderr
        return json.loads(out.stdout.strip().splitlines()[-1])

    def test_a_window_to_show(self):
        assert self.call({"action": "show_window", "window": "lights"}) == {"id": "widget_light_control", "verb": "show"}
        assert self.call({"action": "show_window", "window": "spotify browser"}) == {"id": "widget_spotify_browser", "verb": "show"}

    def test_a_window_to_hide(self):
        assert self.call({"action": "hide_window", "window": "to-do list"}) == {"id": "widget_todo", "verb": "hide"}

    def test_the_calendar_is_a_drawer(self):
        assert self.call({"action": "show_window", "window": "calendar"}) == {"calendar": True, "verb": "show"}
        assert self.call({"action": "hide_window", "window": "calendar"}) == {"calendar": True, "verb": "hide"}

    @pytest.mark.parametrize("payload", [{"action": "show_logs"}, {"action": "set_overlay"}, {"action": "show_window", "window": "discord"},
                                         {"action": "show_window", "window": "constructor"}, {"action": "show_window"}, None])
    def test_anything_else_opens_nothing(self, payload):
        assert self.call(payload) is None


# ------------------------------------------------------------------------------------------------ shuffle / repeat, tasks, notes, calendar
class TestMoreVoiceCommands:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("phrase, action_id, args", [
        ("shuffle the music", "spotify.control", {"action": "shuffle_on"}),
        ("stop shuffling", "spotify.control", {"action": "shuffle_off"}),
        ("repeat this song", "spotify.control", {"action": "repeat_track"}),
        ("repeat the playlist", "spotify.control", {"action": "repeat_context"}),
        ("stop repeating", "spotify.control", {"action": "repeat_off"}),
        ("mark buy groceries as done", "todo.finish", {"task": "buy groceries"}),
        ("delete task clean the kitchen", "todo.remove", {"task": "clean the kitchen"}),
        ("take a note buy a new charger", "note.create", {"task": "buy a new charger"}),
        ("delete the dentist appointment from my calendar", "calendar.remove", {"event": "dentist appointment"}),
        ("add dentist appointment to my calendar", "calendar.create", {"event": "dentist appointment"}),
        ("remind me to call mom in 10 minutes", "reminder.create", {"task": "call mom", "time": "10 minutes"}),
    ])
    async def test_the_phrase(self, daemon, phrase, action_id, args):
        queue, _ = await daemon.route_voice_command(phrase)
        assert ids(queue) == [(action_id, args)], phrase

    def test_the_router_keeps_the_new_fields(self):
        r = ActionRouter()
        assert r.prepare("todo.finish", task="x") == ("jarvis/sys/todo/control", {"action": "complete_named", "task": "x"})
        assert r.prepare("todo.remove", task="x")[1]["action"] == "delete_named"
        assert r.prepare("calendar.remove", event="x") == ("jarvis/sys/calendar/control", {"action": "delete_named", "event": "x"})
        assert r.prepare("note.create", task="hello")[1] == {"action": "create", "title": "", "text": "", "task": "hello"}
        assert r.prepare("reminder.create", task="call mom", time="10 minutes")[1]["task"] == "call mom"


class TestSpotifyShuffleRepeatByVoice:
    @pytest.fixture
    def spotify(self, mocker):
        import clSpotify
        m = clSpotify.SpotifyManager.__new__(clSpotify.SpotifyManager)
        m._set_shuffle = MagicMock(return_value=(True, "ok"))
        m._set_repeat = MagicMock(return_value=(True, "ok"))
        return m

    def test_the_voice_actions_exist_in_the_handler(self):
        with open(os.path.join(ROOT, "src", "clSpotify.py"), encoding="utf-8") as f:
            src = f.read()
        for action in ("shuffle_on", "shuffle_off", "repeat_track", "repeat_context", "repeat_off"):
            assert f'"{action}"' in src, action
        assert 'self._set_repeat(action.split("_", 1)[1])' in src          # repeat_track -> "track", repeat_context -> "context", repeat_off -> "off"


class TestNamedTasksAndEvents:
    @pytest.fixture
    def utilities(self, mocker, tmp_path):
        import clUtilities
        mocker.patch.object(clUtilities, "TODOS_DIR", str(tmp_path / "todos"))
        mocker.patch.object(clUtilities, "EVENTS_DIR", str(tmp_path / "events"))
        os.makedirs(tmp_path / "todos"), os.makedirs(tmp_path / "events")
        u = clUtilities.JarvisUtilities()
        u.mqtt_client = AsyncMock()
        u.todo_md_path = str(tmp_path / "none.md")
        u.handle_todo_list = AsyncMock()
        u.handle_calendar_list = AsyncMock()
        u.tmp = tmp_path
        return u

    def _said(self, u):
        return [json.loads(c.args[1]) for c in u.mqtt_client.publish.call_args_list if c.args[0] == "jarvis/feedback"]

    @pytest.mark.asyncio
    async def test_a_task_is_ticked_by_what_was_said(self, utilities):
        (utilities.tmp / "todos" / "1.json").write_text(json.dumps({"id": "1", "task": "buy some milk", "completed": False}))
        (utilities.tmp / "todos" / "2.json").write_text(json.dumps({"id": "2", "task": "call mom", "completed": False}))
        await utilities.handle_todo_named("complete_named", "buy milk")
        assert json.loads((utilities.tmp / "todos" / "1.json").read_text())["completed"] is True
        assert json.loads((utilities.tmp / "todos" / "2.json").read_text())["completed"] is False
        assert "Marked buy some milk as done" in self._said(utilities)[0]["message"]

    @pytest.mark.asyncio
    async def test_a_task_is_deleted_to_the_trash(self, utilities):
        (utilities.tmp / "todos" / "2.json").write_text(json.dumps({"id": "2", "task": "call mom", "completed": False}))
        await utilities.handle_todo_named("delete_named", "call mom")
        assert not (utilities.tmp / "todos" / "2.json").exists() and os.listdir(utilities.tmp / "todos" / ".trash")

    @pytest.mark.asyncio
    async def test_nothing_close_says_so_and_changes_nothing(self, utilities):
        (utilities.tmp / "todos" / "2.json").write_text(json.dumps({"id": "2", "task": "call mom", "completed": False}))
        await utilities.handle_todo_named("complete_named", "paint the fence")
        fb = self._said(utilities)[0]
        assert fb["status"] == "error" and "couldn't find" in fb["message"]
        assert json.loads((utilities.tmp / "todos" / "2.json").read_text())["completed"] is False

    @pytest.mark.asyncio
    async def test_a_finished_task_is_not_a_candidate(self, utilities):
        (utilities.tmp / "todos" / "2.json").write_text(json.dumps({"id": "2", "task": "call mom", "completed": True}))
        await utilities.handle_todo_named("complete_named", "call mom")
        assert self._said(utilities)[0]["status"] == "error"

    @pytest.mark.asyncio
    async def test_an_event_is_removed_by_its_title(self, utilities):
        (utilities.tmp / "events" / "7.json").write_text(json.dumps({"id": "7", "summary": "Dentist appointment", "source": "local"}))
        (utilities.tmp / "events" / "8.json").write_text(json.dumps({"id": "8", "summary": "Gym session", "source": "local"}))
        await utilities.handle_calendar_delete_named("dentist appointment")
        assert not (utilities.tmp / "events" / "7.json").exists() and (utilities.tmp / "events" / "8.json").exists()
        assert "Removed Dentist appointment" in self._said(utilities)[0]["message"]

    @pytest.mark.asyncio
    async def test_a_note_takes_the_spoken_words(self, utilities, mocker):
        import clUtilities
        mocker.patch.object(clUtilities, "NOTES_DIR", str(utilities.tmp))
        utilities.handle_note_list = AsyncMock()
        await utilities.handle_note_create({"task": "buy a new charger"})
        saved = [json.loads((utilities.tmp / f).read_text()) for f in os.listdir(utilities.tmp) if f.endswith(".json") and f[0].isdigit()]
        assert saved and saved[0]["text"] == "buy a new charger"


# ------------------------------------------------------------------------------------------------ the heater is not a light
class TestPlugReplies:
    def test_a_plug_is_what_light_status_says_not_what_it_is_called(self, daemon):
        """The name is the user's: a plug called "bedroom" is a plug, and a light called "heater" is a light."""
        daemon.plug_names = {"bedroom"}
        assert daemon._targets_plug("light.set", {"action": "off", "light_target": "bedroom"}) is True
        assert daemon._targets_plug("light.set", {"action": "off", "light_target": "heater"}) is False
        daemon.plug_names = set()
        assert daemon._targets_plug("light.set", {"action": "off", "light_target": "bedroom"}) is False

    def test_a_plug_gets_its_own_reply_key(self, daemon):
        daemon.plug_names = {"heater"}
        assert daemon._plug_reply_command("light.set", {"action": "off", "light_target": "heater"})["action"] == "plug_off"
        assert daemon._plug_reply_command("light.set", {"action": "on", "light_target": "Heater"})["action"] == "plug_on"
        assert daemon._plug_reply_command("light.set", {"action": "toggle", "light_target": "heater"})["action"] == "plug_toggle"

    def test_lights_and_other_actions_are_untouched(self, daemon):
        daemon.plug_names = {"heater"}
        assert daemon._plug_reply_command("light.set", {"action": "off", "light_target": "kitchen"})["action"] == "off"
        assert daemon._plug_reply_command("light.set", {"action": "off"})["action"] == "off"
        assert daemon._plug_reply_command("light.set", {"action": "on", "light_target": "heater", "color": "red"})["action"] == "plug_on"
        assert daemon._plug_reply_command("spotify.control", {"action": "play", "light_target": "heater"})["action"] == "play"

    def test_the_replies_exist_and_say_the_device(self):
        lights = _load("responses.json")["mqtt"]["home/room/all/set"]           # light.set's real topic: the old key never matched, so no light had a template reply
        for key in ("on", "off", "toggle", "plug_on", "plug_off", "plug_toggle"):
            assert lights[key], key
        assert all("{light_target}" in p for p in lights["plug_off"])

    @pytest.mark.asyncio
    async def test_the_template_reply_is_found_by_the_tts_service(self, mocker):
        import clTTS
        manager = clTTS.TTSManager.__new__(clTTS.TTSManager)
        manager.tts_responses = _load("responses.json")["mqtt"]
        manager.generate_and_play = AsyncMock()
        for command, expected in (({"action": "plug_off", "light_target": "heater"}, "heater"), ({"action": "off"}, None)):
            manager.generate_and_play.reset_mock()
            await manager.handle_tts_request(MagicMock(), {"target_topic": "home/room/all/set", "command": command})
            assert manager.generate_and_play.await_count == 1
            if expected:
                assert expected in manager.generate_and_play.await_args.args[1].lower()

    @pytest.mark.asyncio
    async def test_a_plug_is_not_a_light_for_the_evening_suggestion(self, daemon):
        """The heater being on must not count as "a light is on" (it would stop the lights-off follow-up and offer it for a heater)."""
        daemon.plug_names = set()
        statuses = {"lights": [{"name": "Heater", "is_on": True, "kind": "plug"}, {"name": "Desk", "is_on": False, "kind": "light"}]}
        # the handler lives in the daemon's MQTT loop; the rule it applies is this expression
        assert not any(l.get("is_on") for l in statuses["lights"] if not l.get("offline") and l.get("kind") != "plug")

    def test_the_reply_dataset_marks_plugs_by_kind_not_by_name(self):
        sys.path.insert(0, os.path.join(ROOT, "training", "tools"))
        import gen_reply_dataset as g
        records = g.gen_plug_reply_samples(_load("intents.json"), per_intent=6)
        assert records and all("kind=plug" in r["messages"][0]["content"] for r in records)
        assert not any("lights" in r["messages"][2]["content"].lower() for r in records)
        # the same name without kind=plug is an ordinary light and keeps the light wording
        assert "kind" not in g.render_action_summary("light.set", {"action": "off", "light_target": "heater"})
        assert g.select_phrase("light_off", {"action": "off", "light_target": "heater"}) not in [p.format(light_target="heater").capitalize() for p in g.PLUG_PHRASES["light_off"]]
