"""The schedule editor of the Lights window: the pure list logic (web/js/schedule-model.js) under node, and that the pieces are wired."""
import json
import os
import shutil
import subprocess

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODEL = os.path.join(ROOT, "web", "js", "schedule-model.js").replace("\\", "/")
node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def run(body):
    script = f'import * as m from "file:///{MODEL}";\n' + body
    out = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


@node
class TestModel:
    def test_a_new_rule_targets_the_device_and_a_plug_starts_with_the_heater_maximum(self):
        r = run('console.log(JSON.stringify([m.newRule([], "Living Room", false), m.newRule([], "Heater", true)]))')
        assert r[0]["targets"] == ["living_room"] and r[0]["max_on_minutes"] is None
        assert r[1]["targets"] == ["heater"] and r[1]["max_on_minutes"] == 120 and r[1]["action"] == "on"

    def test_new_rules_never_reuse_an_id(self):
        r = run('const a = [m.newRule([], "Heater", true)]; a.push(m.newRule(a, "Heater", true)); console.log(JSON.stringify(a.map(x => x.id)))')
        assert r == ["heater-1", "heater-2"]

    def test_rules_for_a_device_split_into_own_and_shared(self):
        r = run('''const all = [{id: "a", targets: ["heater"]}, {id: "b", targets: ["Heater", "bedroom"]}, {id: "c", targets: ["bedroom"]}];
                   const f = m.rulesFor(all, "Heater"); console.log(JSON.stringify([f.own.map(x => x.id), f.shared.map(x => x.id)]))''')
        assert r == [["a"], ["b"]]

    def test_change_patches_one_rule_and_leaves_the_rest(self):
        r = run('''const all = [{id: "a", time: "07:00", action: "on", max_on_minutes: 60, lum: 50, targets: ["x"]}, {id: "b", time: "08:00", action: "on", targets: ["x"]}];
                   console.log(JSON.stringify([m.change(all, "a", {time: "09:30"}), m.change(all, "a", null).map(x => x.id)]))''')
        assert r[0][0]["time"] == "09:30" and r[0][1]["time"] == "08:00" and r[1] == ["b"]

    def test_switching_to_off_drops_the_brightness_and_the_maximum(self):
        r = run('console.log(JSON.stringify(m.change([{id: "a", action: "on", max_on_minutes: 60, lum: 50}], "a", {action: "off"})[0]))')
        assert r["max_on_minutes"] is None and r["lum"] is None

    def test_day_text_and_description(self):
        r = run('''console.log(JSON.stringify([m.daysText(m.DAYS), m.daysText(["mon","tue","wed","thu","fri"]), m.daysText(["sat","sun"]), m.daysText(["wed","mon"]), m.daysText([]),
                   m.describe({time: "07:00", days: ["sat","sun"], action: "on", max_on_minutes: 120}), m.describe({time: "22:00", days: m.DAYS, action: "off", max_on_minutes: null})]))''')
        assert r == ["Every day", "Weekdays", "Weekends", "Mon, Wed", "No days", "07:00 · Weekends · on · off after 120 min", "22:00 · Every day · off"]

    def test_time_and_number_checks(self):
        r = run('''console.log(JSON.stringify([["7:05", "07:05", "24:00", "7:5", ""].map(m.validTime), [["", 1, 10], ["5", 1, 10], ["0", 1, 10], ["11", 1, 10], ["x", 1, 10], ["3.5", 1, 10]].map(a => m.wholeIn(...a))]))''')
        assert r == [[True, True, False, False, False], [None, 5, None, None, None, None]]


class TestWiring:
    def test_each_row_has_a_clock_button_that_opens_the_editor_and_it_closes_with_the_picker(self):
        lights = read("web", "js", "lights.js")
        assert 'import { openScheduleEditor } from "./schedule-editor.js"' in lights
        assert 'icon("schedule.svg"' in lights and "closeSched" in lights
        assert os.path.exists(os.path.join(ROOT, "assets", "icons", "schedule.svg"))

    def test_the_editor_saves_the_whole_list_through_the_settings_endpoint(self):
        editor = read("web", "js", "schedule-editor.js")
        assert '"automation_settings.schedules"' in editor and "/api/settings" in editor

    def test_the_styles_exist(self):
        css = read("web", "css", "13-lights.css")
        assert ".sched-pop" in css and ".sched-day.on" in css

    @node
    def test_the_editor_module_parses(self):
        src = os.path.join(ROOT, "web", "js", "schedule-editor.js")
        out = subprocess.run(["node", "--input-type=module", "--check"], input=open(src, encoding="utf-8").read(), capture_output=True, text=True, encoding="utf-8", timeout=30)
        assert out.returncode == 0, out.stderr
