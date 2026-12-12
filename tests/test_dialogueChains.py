"""Whole dialogue flows with the real daemon routing, the real ActionRouter and the real Utilities handlers over a fake bus (no MQTT, TTS or mic):
what the daemon answers to a context question must be accepted by the service that asked it."""
import json
import os
import sys
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'src')))
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'src', 'utils')))
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'src', 'nlp')))

import clUtilities
from clDaemon import CentralDaemon
from utils.clActionRouter import ActionRouter


class Bus:
    def __init__(self):
        self.out = []

    async def publish(self, topic, payload, *args, **kwargs):
        self.out.append((topic, json.loads(payload) if isinstance(payload, str) else payload))

    def last_feedback(self):
        return [p for t, p in self.out if t == "jarvis/feedback"][-1]


@pytest.fixture
def chain(mocker, tmp_path):
    def fake_slm(core_config):
        engine = MagicMock(enabled=False)
        engine.parse_intent_async = AsyncMock(return_value=None)
        engine.generate_reply_async = AsyncMock(return_value=None)
        return engine
    mocker.patch("clDaemon.SLMInferenceEngine", side_effect=fake_slm)
    mocker.patch("clDaemon.ReplySLMEngine", side_effect=fake_slm)
    events = tmp_path / "events"
    events.mkdir()
    mocker.patch.object(clUtilities, "EVENTS_DIR", str(events))
    daemon = CentralDaemon()
    daemon.loader.update_json_atomic = MagicMock()
    bus = Bus()
    util = clUtilities.JarvisUtilities()
    util.mqtt_client = bus
    util.handle_calendar_list = AsyncMock()
    router = ActionRouter()

    async def say(text):
        """What the user says goes through the daemon; whatever it dispatches to the calendar reaches the Utilities handler."""
        queue, _ = await daemon.route_voice_command(text)
        for cmd, action_id in queue:
            topic, payload = router.prepare(action_id, **cmd)
            assert topic, f"{action_id} did not resolve"
            if topic == "jarvis/sys/calendar/create":
                await util.handle_calendar_create(payload)
        return queue

    return daemon, bus, events, say


class TestScheduleAMeeting:
    @pytest.mark.asyncio
    async def test_the_event_name_and_the_time_are_both_carried_to_the_stored_event(self, chain):
        daemon, bus, events, say = chain
        await say("schedule a meeting")
        assert bus.last_feedback()["action"] == "request_calendar_add"
        daemon.active_context = {"type": "calendar_add_target", "expires_at": time.time() + 30}          # what the feedback handler sets
        await say("dentist appointment")
        fb = bus.last_feedback()
        assert fb["action"] == "request_calendar_time" and fb["event"] == "dentist appointment"
        daemon.active_context = {"type": "calendar_time_target", "expires_at": time.time() + 30, "event": fb["event"]}
        await say("tomorrow at 3 pm")
        (name,) = os.listdir(events)
        stored = json.loads((events / name).read_text(encoding="utf-8"))
        assert stored["summary"] == "dentist appointment" and stored["start"]["dateTime"].endswith("T15:00:00")


class TestWhatIsOnMyCalendar:
    @pytest.mark.asyncio
    async def test_the_voice_question_asks_for_the_spoken_agenda_and_the_drawer_for_a_silent_list(self, chain):
        daemon, bus, events, say = chain
        queue, _ = await daemon.route_voice_command("what is on my calendar")
        assert [a for _, a in queue] == ["calendar.read"]
        router = ActionRouter()
        assert router.prepare("calendar.read") == ("jarvis/sys/calendar/request", {"action": "read"})
        assert router.prepare("calendar.list") == ("jarvis/sys/calendar/request", {"action": "list"})
