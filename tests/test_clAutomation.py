"""Tests for the automation engine (presence lights) and the sun helper it uses."""
import json
import os
import sys
from datetime import datetime

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'src')))

import clAutomation as a

class TestSettings:
    def write(self, tmp_path, block, followup=None):
        settings = {"automation_settings": block}
        if followup is not None:
            settings["followup_settings"] = followup
        path = tmp_path / "core.json"
        path.write_text(json.dumps({"settings": settings}))
        return str(path)

    def test_defaults_when_missing(self, tmp_path):
        s = a.load_settings(str(tmp_path / "nope.json"))
        assert s["presence_lights"]["enabled"] is False and s["presence_lights"]["lights"] == []

    def test_overrides_and_junk_are_handled(self, tmp_path):
        path = self.write(tmp_path, {
            "enabled": "yes",
            "presence_lights": {"enabled": True, "lights": ["bedroom", 3, ""], "leave_delay_s": -5}})
        s = a.load_settings(path)
        assert s["enabled"] is True
        assert s["presence_lights"] == {
            "enabled": True, "lights": ["bedroom"], "off_on_leave": True, "leave_delay_s": 0.0}

    def test_evening_hours_come_from_followup_settings_by_default(self, tmp_path):
        s = a.load_settings(self.write(tmp_path, {}, {"evening_start_hour": 20, "evening_end_hour": 6}))
        assert (s["evening_start_hour"], s["evening_end_hour"]) == (20, 6)


class TestWindow:
    def test_window_is_the_evening_hours_and_wraps_midnight(self):
        settings = dict(a.DEFAULT_SETTINGS)
        at = lambda h: datetime(2026, 3, 3, h).timestamp()
        assert a.in_dark_window(at(22), settings) and a.in_dark_window(at(3), settings)
        assert a.in_dark_window(at(19), settings) and not a.in_dark_window(at(7), settings)
        assert not a.in_dark_window(at(12), settings)

    def test_a_same_day_range_does_not_wrap(self):
        settings = dict(a.DEFAULT_SETTINGS, evening_start_hour=18, evening_end_hour=23)
        at = lambda h: datetime(2026, 3, 3, h).timestamp()
        assert a.in_dark_window(at(20), settings) and not a.in_dark_window(at(2), settings)


def engine(lights=("bedroom",), *, enabled=True, off_on_leave=True, dark=True, delay=20):
    settings = json.loads(json.dumps(a.DEFAULT_SETTINGS))
    settings["presence_lights"].update(enabled=enabled, lights=list(lights),
                                       off_on_leave=off_on_leave, leave_delay_s=delay)
    e = a.AutomationEngine(lambda: settings, clock=lambda: 1000.0)
    a.in_dark_window = (lambda now, s: dark)
    return e


@pytest.fixture(autouse=True)
def restore_window():
    original = a.in_dark_window
    yield
    a.in_dark_window = original


ON = ("light.set", {"action": "on", "light_target": "bedroom", "silent": True})
OFF = ("light.set", {"action": "off", "light_target": "bedroom", "silent": True})


class TestPresenceLights:
    def test_arriving_after_dark_turns_the_lights_on(self):
        e = engine()
        e.on_presence_event("arrived", 1000)
        assert e.drain() == [ON]

    def test_arriving_in_daylight_does_nothing(self):
        e = engine(dark=False)
        e.on_presence_event("arrived", 1000)
        assert e.drain() == []

    def test_each_chosen_light_gets_its_own_action(self):
        e = engine(("bedroom", "kitchen"))
        e.on_presence_event("arrived", 1000)
        assert [kw["light_target"] for _, kw in e.drain()] == ["bedroom", "kitchen"]

    def test_leaving_turns_off_only_after_the_delay(self):
        e = engine(delay=20)
        e.on_presence_event("arrived", 1000)
        e.drain()
        e.on_presence_event("left", 2000)
        e.tick(2010)
        assert e.drain() == []
        e.tick(2020)
        assert e.drain() == [OFF]
        e.tick(2100)
        assert e.drain() == []

    def test_coming_back_within_the_delay_cancels_the_off(self):
        e = engine(delay=20, dark=False)
        e.on_presence_event("arrived", 1000)
        e.on_presence_event("left", 2000)
        e.on_presence_event("arrived", 2010)
        e.tick(2100)
        assert e.drain() == []

    def test_leaving_in_daylight_still_turns_the_lights_off(self):
        e = engine(dark=False)
        e.on_presence_event("arrived", 1000)
        e.on_presence_event("left", 2000)
        e.tick(2020)
        assert e.drain() == [OFF]

    def test_off_on_leave_can_be_disabled(self):
        e = engine(off_on_leave=False)
        e.on_presence_event("left", 2000)
        e.tick(3000)
        assert e.drain() == []

    def test_disabled_or_empty_rules_do_nothing(self):
        for kwargs in ({"enabled": False}, {"lights": ()}):
            e = engine(**kwargs)
            e.on_presence_event("arrived", 1000)
            e.on_presence_event("left", 2000)
            e.tick(3000)
            assert e.drain() == []

    def test_master_switch_off_does_nothing(self):
        e = engine()
        e.load_settings = lambda: dict(a.DEFAULT_SETTINGS, enabled=False,
                                       presence_lights={"enabled": True, "lights": ["bedroom"],
                                                        "off_on_leave": True, "leave_delay_s": 0})
        e.on_presence_event("arrived", 1000)
        assert e.drain() == []

    def test_a_second_arrival_while_home_is_ignored(self):
        e = engine()
        e.on_presence_event("arrived", 1000)
        e.drain()
        e.on_presence_event("arrived", 1500)  # monitor restarted
        assert e.drain() == []

    def test_retained_state_at_startup_prevents_a_false_arrival(self):
        e = engine()
        e.on_presence_state({"present": True})
        e.on_presence_event("arrived", 1000)
        assert e.drain() == []

    def test_retained_state_is_used_only_once(self):
        e = engine()
        e.on_presence_state({"present": True})
        e.on_presence_event("left", 1000)
        e.on_presence_state({"present": True})
        assert e.home is False

    def test_unknown_events_are_ignored(self):
        e = engine()
        e.on_presence_event("wandered", 1000)
        assert e.drain() == [] and e.home is None


class TestService:
    def test_actions_are_routed_through_the_action_router(self):
        svc = a.AutomationService(engine())
        svc.handle_message(a.EVENT_TOPIC, {"event": "arrived", "ts": 1000})
        (action_id, kwargs), = svc.engine.drain()
        topic, payload = svc.router.prepare(action_id, **kwargs)
        assert topic == "home/room/all/set"
        assert payload["action"] == "on" and payload["light_target"] == "bedroom"

    def test_presence_topic_seeds_home_state(self):
        svc = a.AutomationService(engine())
        svc.handle_message(a.PRESENCE_TOPIC, {"present": True})
        assert svc.engine.home is True


class TestRetryOnFailure:
    def test_a_failed_command_is_retried_after_a_delay(self):
        e = engine()
        e.on_presence_event("arrived", 1000)
        e.drain()
        e.on_light_feedback("bedroom", "on", "error", 1000)
        e.tick(1004)
        assert e.drain() == []                  # too soon
        e.tick(1005)
        assert e.drain() == [ON]

    def test_a_late_success_clears_the_pending_retry(self):
        e = engine()
        e.on_presence_event("arrived", 1000)
        e.drain()
        e.on_light_feedback("bedroom", "on", "error", 1000)
        e.on_light_feedback("bedroom", "on", "success", 1002)
        e.tick(1010)
        assert e.drain() == []

    def test_it_gives_up_after_the_third_attempt(self):
        e = engine()
        e.on_presence_event("arrived", 1000)     # attempt 1
        e.drain()
        e.on_light_feedback("bedroom", "on", "error", 1000)
        e.tick(1005)                              # attempt 2
        assert e.drain() == [ON]
        e.on_light_feedback("bedroom", "on", "error", 1005)
        e.tick(1010)                              # attempt 3
        assert e.drain() == [ON]
        e.on_light_feedback("bedroom", "on", "error", 1010)
        e.tick(1015)                              # no more retries
        assert e.drain() == []

    def test_feedback_for_a_different_action_or_light_is_ignored(self):
        e = engine()
        e.on_presence_event("arrived", 1000)
        e.drain()
        e.on_light_feedback("bedroom", "off", "error", 1000)   # wrong action
        e.on_light_feedback("kitchen", "on", "error", 1000)    # wrong light
        e.tick(1010)
        assert e.drain() == []

    def test_a_new_command_for_the_same_light_resets_the_attempt_count(self):
        e = engine()
        e.on_presence_event("arrived", 1000)      # attempt 1 of "on"
        e.drain()
        e.on_light_feedback("bedroom", "on", "error", 1000)
        e.on_presence_event("left", 1001)         # a fresh "off" supersedes the pending "on"
        e.tick(1030)
        assert e.drain() == [OFF]                 # not a stale retry of "on"

    def test_the_service_routes_feedback_by_topic(self):
        svc = a.AutomationService(engine())
        svc.engine.on_presence_event("arrived", 1000)
        svc.engine.drain()
        svc.handle_message(a.FEEDBACK_TOPIC, {"device": "smart_lights", "status": "error",
                                              "action_cmd": "on", "light_target": "bedroom"})
        assert "bedroom" in svc.engine._pending

    def test_feedback_from_something_else_is_ignored(self):
        svc = a.AutomationService(engine())
        svc.engine.on_presence_event("arrived", 1000)
        svc.engine.drain()
        svc.handle_message(a.FEEDBACK_TOPIC, {"device": "spotify", "status": "error"})
        assert "bedroom" in svc.engine._pending   # untouched


# ---- schedules (timed on/off, the heater fail-safe) -------------------------------------------------------------------
MON = datetime(2026, 12, 14)          # a Monday


def at(h, m=0, day=0):
    return MON.replace(day=MON.day + day, hour=h, minute=m).timestamp()


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def scheduled(*rules, state=None, plugs=("heater",), master=True, schedules_enabled=True, start=None):
    """An engine with these raw rules loaded the way core.json's would be (validated by clean_schedule)."""
    clock = Clock(start if start is not None else at(6, 0))
    settings = json.loads(json.dumps(a.DEFAULT_SETTINGS))
    settings.update(enabled=master, schedules_enabled=schedules_enabled,
                    schedules=[r for r in (a.clean_schedule(x, i) for i, x in enumerate(rules)) if r])
    e = a.AutomationEngine(lambda: settings, clock=clock, state_path=state, plug_checker=lambda: set(plugs))
    return e, clock


def rule(**kw):
    return {"id": "r1", "time": "07:00", "targets": ["bedroom"], "action": "on", **kw}


def fire(e, clock, t):
    clock.t = t
    e.tick()
    return e.drain()


class TestScheduleRules:
    def test_a_rule_missing_its_time_targets_or_action_is_dropped(self):
        assert a.clean_schedule({"time": "25:00", "targets": ["x"], "action": "on"}) is None
        assert a.clean_schedule({"time": "07:00", "targets": [], "action": "on"}) is None
        assert a.clean_schedule({"time": "07:00", "targets": ["x"], "action": "toggle"}) is None
        assert a.clean_schedule("junk") is None

    def test_defaults_and_junk_values_are_normalised(self):
        r = a.clean_schedule({"time": "7:05", "targets": ["x", 3, ""], "action": "on", "days": ["Mon", "xyz"], "lum": 500, "max_on_minutes": -1})
        assert r["minute"] == 7 * 60 + 5 and r["targets"] == ["x"] and r["days"] == ["mon"]
        assert r["lum"] is None and r["max_on_minutes"] is None and r["grace_minutes"] == a.DEFAULT_GRACE_MIN and r["enabled"] is True

    def test_core_json_rules_load_with_unique_ids(self, tmp_path):
        path = tmp_path / "core.json"
        path.write_text(json.dumps({"settings": {"automation_settings": {"schedules": [rule(), rule(), {"bad": 1}]}}}))
        s = a.load_settings(str(path))
        assert [r["id"] for r in s["schedules"]] == ["r1", "r1-b"] and s["schedules_enabled"] is True

    def test_plug_names_come_from_every_network_of_devices_json(self, tmp_path):
        path = tmp_path / "devices.json"
        path.write_text(json.dumps({"networks": {"home": {"Heater": {"kind": "plug"}, "lamp": {}}, "away": {"fan": {"kind": "plug"}}}}))
        assert a.plug_names(str(path)) == {"heater", "fan"}
        assert a.plug_names(str(tmp_path / "missing.json")) == set()


class TestScheduleFiring:
    def test_fires_once_at_its_time_and_not_before(self):
        e, clock = scheduled(rule())
        assert fire(e, clock, at(6, 59)) == []
        assert fire(e, clock, at(7, 0)) == [("light.set", {"action": "on", "light_target": "bedroom", "silent": True})]
        assert fire(e, clock, at(7, 1)) == []                      # once per day

    def test_colour_and_brightness_ride_along_for_a_light(self):
        e, clock = scheduled(rule(color="red", lum=40))
        assert fire(e, clock, at(7))[0][1] == {"action": "on", "light_target": "bedroom", "silent": True, "color": "red", "lum": 40}

    def test_only_on_the_chosen_weekdays(self):
        e, clock = scheduled(rule(days=["tue"]))
        assert fire(e, clock, at(7)) == []                         # Monday
        assert fire(e, clock, at(7, 0, day=1)) != []               # Tuesday

    def test_fires_again_the_next_matching_day(self):
        e, clock = scheduled(rule())
        assert fire(e, clock, at(7)) and not fire(e, clock, at(8))
        assert fire(e, clock, at(7, 0, day=1))

    def test_a_missed_time_fires_inside_the_grace_window_only(self):
        e, clock = scheduled(rule(grace_minutes=10), start=at(6))
        assert fire(e, clock, at(7, 8)) != []                      # the machine woke 8 min late
        e2, clock2 = scheduled(rule(grace_minutes=10), start=at(6))
        assert fire(e2, clock2, at(15)) == []                      # a missed 07:00 never fires at 15:00
        assert fire(e2, clock2, at(15, 5)) == []                   # and is not retried

    def test_a_restart_in_the_same_minute_does_not_repeat_it(self, tmp_path):
        state = str(tmp_path / "state.json")
        e, clock = scheduled(rule(), state=state)
        assert fire(e, clock, at(7)) != []
        e2, clock2 = scheduled(rule(), state=state)
        assert fire(e2, clock2, at(7, 0) + 30) == []

    def test_switches_to_disable_it_all(self):
        for kw in ({"master": False}, {"schedules_enabled": False}):
            e, clock = scheduled(rule(), **kw)
            assert fire(e, clock, at(7)) == []
        e, clock = scheduled(rule(enabled=False))
        assert fire(e, clock, at(7)) == []

    def test_a_failed_command_is_retried_with_its_colour(self):
        e, clock = scheduled(rule(color="red"))
        fire(e, clock, at(7))
        e.on_light_feedback("bedroom", "on", "error", now=clock.t)
        retry = fire(e, clock, at(7) + a.RETRY_DELAY_S)
        assert retry and retry[0][1]["color"] == "red"


class TestHeaterFailSafe:
    HEATER = dict(targets=["heater"])

    def test_a_plug_switched_on_goes_off_after_the_max_even_without_one_in_the_rule(self):
        e, clock = scheduled(rule(**self.HEATER))
        fire(e, clock, at(7))
        assert fire(e, clock, at(7) + a.DEFAULT_MAX_ON_MIN * 60 - 1) == []
        assert fire(e, clock, at(7) + a.DEFAULT_MAX_ON_MIN * 60) == [("light.set", {"action": "off", "light_target": "heater", "silent": True})]

    def test_the_rules_own_max_on_wins(self):
        e, clock = scheduled(rule(max_on_minutes=30, **self.HEATER))
        fire(e, clock, at(7))
        assert fire(e, clock, at(7, 30))[0][1]["action"] == "off"

    def test_a_plug_is_never_sent_a_colour(self):
        e, clock = scheduled(rule(color="red", lum=50, **self.HEATER))
        assert fire(e, clock, at(7))[0][1] == {"action": "on", "light_target": "heater", "silent": True}

    def test_the_off_survives_a_restart_and_fires_at_once_when_already_past(self, tmp_path):
        state = str(tmp_path / "state.json")
        e, clock = scheduled(rule(max_on_minutes=60, **self.HEATER), state=state)
        fire(e, clock, at(7))
        e2, clock2 = scheduled(rule(max_on_minutes=60, **self.HEATER), state=state, start=at(7, 30))
        assert fire(e2, clock2, at(7, 31)) == []                   # not due yet: still owed
        e3, clock3 = scheduled(rule(max_on_minutes=60, **self.HEATER), state=state, start=at(9))
        assert fire(e3, clock3, at(9))[0][1]["action"] == "off"    # the machine was off past the due time
        e4, clock4 = scheduled(rule(max_on_minutes=60, **self.HEATER), state=state, start=at(9, 1))
        assert fire(e4, clock4, at(9, 1)) == []                    # and it is not owed twice

    def test_an_explicit_off_cancels_the_pending_one(self):
        e, clock = scheduled(rule(**self.HEATER), dict(id="r2", time="08:00", targets=["heater"], action="off"))
        fire(e, clock, at(7))
        assert fire(e, clock, at(8))[0][1]["action"] == "off"
        assert fire(e, clock, at(9, 30)) == []                     # no second "off" from the max-on timer

    def test_the_fail_safe_runs_even_when_automation_is_switched_off(self):
        e, clock = scheduled(rule(max_on_minutes=10, **self.HEATER))
        fire(e, clock, at(7))
        e.load_settings()["enabled"] = False
        assert fire(e, clock, at(7, 10))[0][1]["action"] == "off"

    def test_a_light_rule_with_a_max_on_also_gets_one(self):
        e, clock = scheduled(rule(max_on_minutes=5))
        fire(e, clock, at(7))
        assert fire(e, clock, at(7, 5))[0][1]["action"] == "off"


class TestEditingATimeAfterItWasMissed:
    def test_a_rule_made_at_a_past_time_then_moved_ahead_still_fires_today(self):
        e, clock = scheduled(rule(time="07:00"), start=at(20, 0))
        assert fire(e, clock, at(20, 1)) == []                      # 07:00 is long past: skipped
        e.load_settings()["schedules"][0]["minute"] = 20 * 60 + 17      # the user sets 20:17 in the editor
        assert fire(e, clock, at(20, 16)) == []
        assert fire(e, clock, at(20, 17)) != []
        assert fire(e, clock, at(20, 18)) == []                     # and still only once at that time

    def test_a_restart_remembers_the_time_it_fired_at(self, tmp_path):
        state = str(tmp_path / "s.json")
        e, clock = scheduled(rule(), state=state)
        fire(e, clock, at(7))
        assert json.load(open(state))["last_fired"] == {"r1": "2026-12-14@420"}
