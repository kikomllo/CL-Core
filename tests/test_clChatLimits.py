"""The account's usage limits as the CLI reports them (utils/clChatLimits.py)."""
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'src')))
from utils import clChatLimits as L


def test_an_event_gives_both_windows():
    ev = {"rate_limit_info": {"unifiedWindows": {"five_hour": {"utilization": 0.28, "resetsAt": 5, "status": "allowed"}, "seven_day": {"utilization": 0.3, "resetsAt": 9, "status": "allowed"}, "other": {}}}}
    assert L.from_event(ev) == {"five_hour": {"utilization": 0.28, "resetsAt": 5, "status": "allowed"}, "seven_day": {"utilization": 0.3, "resetsAt": 9, "status": "allowed"}}
    assert L.from_event({"rate_limit_info": {}}) == {}


def test_the_error_of_a_hit_limit_names_the_window_and_its_reset():
    now = datetime(2026, 11, 28, 11, 0).timestamp()
    got = L.from_error("You've hit your 5-hour limit · resets 5:50am (Europe/Lisbon)", now)
    assert got["five_hour"]["status"] == "rejected" and datetime.fromtimestamp(got["five_hour"]["resetsAt"]) == datetime(2026, 11, 29, 5, 50)      # the next 5:50am
    got = L.from_error("You've hit your weekly limit · resets 3pm", now)
    assert "seven_day" in got and datetime.fromtimestamp(got["seven_day"]["resetsAt"]) == datetime(2026, 11, 28, 15, 0)


def test_a_limit_with_no_named_window_or_time():
    got = L.from_error("You've hit your limit", 0)
    assert got == {"five_hour": {"utilization": 1.0, "resetsAt": None, "status": "rejected"}}


def test_other_text_is_not_a_limit():
    assert L.from_error("boom", 0) == {} and L.from_error(None, 0) == {} and L.from_error("rate limited by a proxy", 0) == {}


def test_merge_reports_a_change_only_when_there_is_one():
    limits = {}
    assert L.merge(limits, {"five_hour": {"utilization": 0.1}}) and not L.merge(limits, {"five_hour": {"utilization": 0.1}}) and L.merge(limits, {"five_hour": {"utilization": 0.2}})
