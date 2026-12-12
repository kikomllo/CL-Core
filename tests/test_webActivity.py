"""The dashboard tells the presence monitor the user is at this PC (web/js/activity.js under node): real input only, at most once per 5 s."""
import json
import os
import shutil
import subprocess

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ACT = os.path.join(ROOT, "web", "js", "activity.js").replace("\\", "/")
node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def run(body):
    script = f'import * as A from "file:///{ACT}";\n' + body
    out = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


SETUP = """const L = {}; globalThis.addEventListener = (t, f) => { L[t] = f; };
const sent = []; const bridge = { pub: (t, p) => sent.push([t, p]) };
let clock = 100000; A.startActivity(bridge, () => clock);"""


@node
class TestShouldReport:
    def test_the_first_input_always_reports(self):
        assert run("console.log(A.shouldReport(null, 1))") is True

    def test_it_waits_five_seconds(self):
        assert run("console.log([A.shouldReport(0, 4999), A.shouldReport(0, 5000)])") == [False, True]


@node
class TestStartActivity:
    def test_a_key_press_and_a_click_publish_the_activity_topic(self):
        out = run(SETUP + "L.keydown({isTrusted: true}); clock += 6000; L.pointerdown({isTrusted: true}); console.log(JSON.stringify(sent))")
        assert out == [["jarvis/sys/user_activity", {"source": "ui", "ts": 100}], ["jarvis/sys/user_activity", {"source": "ui", "ts": 106}]]

    def test_input_inside_the_gap_is_not_sent_again(self):
        out = run(SETUP + "L.keydown({isTrusted: true}); clock += 1000; L.pointerdown({isTrusted: true}); L.keydown({isTrusted: true}); console.log(sent.length)")
        assert out == 1

    def test_a_script_made_event_is_not_the_user(self):
        assert run(SETUP + "L.keydown({isTrusted: false}); console.log(sent.length)") == 0
