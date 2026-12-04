"""Layouts and zoom levels are kept per monitor (web/js/display-model.js, display.js, zoom.js under node): a monitor starts out like the primaryone, and what is changed on it stays on it."""
import json
import os
import shutil
import subprocess

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JS = os.path.join(ROOT, "web", "js").replace("\\", "/")
node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def run(body, module="display-model.js"):
    script = f'import * as M from "file:///{JS}/{module}";\n' + body
    out = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


# a page's globals, enough for display.js and zoom.js: a localStorage, addEventListener and window.dispatchEvent that records what fires
SHIM = '''
const mem = {}; const listeners = {}; const fired = [];
globalThis.localStorage = { getItem: (k) => (k in mem ? mem[k] : null), setItem: (k, v) => { mem[k] = String(v); } };
globalThis.addEventListener = (t, f) => { (listeners[t] ||= []).push(f); };
globalThis.window = { dispatchEvent: (e) => { fired.push(e.type + (e.detail && e.detail.id ? ":" + e.detail.id : "")); (listeners[e.type] || []).forEach((f) => f(e)); return true; } };
const D = await import("file:///%s/display.js"); const Z = await import("file:///%s/zoom.js");
''' % (JS, JS)


def page(body):
    script = SHIM + body
    out = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


@node
class TestDisplayModel:
    def test_a_monitor_looks_at_itself_then_the_primary_then_the_old_single_layout(self):
        assert run('console.log(JSON.stringify(M.chain({key: "b", base: "a"})))') == ["b", "a", "_"]

    def test_the_primary_never_looks_at_another_monitor(self):
        # a fallback that followed the monitor used last let changes on monitor 2 reach back into monitor 1
        assert run('console.log(JSON.stringify(M.chain({key: "a", base: "a"})))') == ["a", "_"]

    def test_an_unknown_monitor_is_the_old_single_layout(self):
        assert run('console.log(JSON.stringify([M.chain(null), M.ownKey(null)]))') == [["_"], "_"]

    def test_moving_to_a_monitor_keeps_the_primary_when_it_is_not_given(self):
        assert run('console.log(JSON.stringify([M.touch({key: "a", base: "a"}, "b"), M.touch({key: "a", base: "a"}, "b", "c")]))') == [{"key": "b", "base": "a"}, {"key": "b", "base": "c"}]

    def test_a_bad_key_is_ignored(self):
        assert run('console.log(JSON.stringify(M.touch({key: "a", base: "a"}, "../x")))') == {"key": "a", "base": "a"}

    def test_the_first_set_value_along_the_chain_wins(self):
        assert run('console.log(JSON.stringify(M.firstDefined(["b", "a"], (k) => ({a: 5})[k])))') == 5

    def test_the_old_single_layout_becomes_the_last_resort_monitor(self):
        assert run('console.log(JSON.stringify(M.parseLayouts(null, {w1: {fx: 0.1}})))') == {"_": {"w1": {"fx": 0.1}}}

    def test_a_per_monitor_store_is_kept_as_it_is(self):
        assert run('console.log(JSON.stringify(M.parseLayouts({a: {w1: {fx: 0.2}}, b: 3}, {w1: {fx: 0.1}})))') == {"a": {"w1": {"fx": 0.2}}}


@node
class TestZoomStore:
    def test_the_old_zoom_is_the_last_resort_monitor(self):
        got = run('console.log(JSON.stringify(M.parseZoomStore(null, {global: 1.2, widgets: {w1: 1.5}})))', "zoom-model.js")
        assert got == {"_": {"global": 1.2, "widgets": {"w1": 1.5}}}

    def test_a_monitor_keeps_a_window_reset_to_one_and_has_no_global_until_set(self):
        got = run('console.log(JSON.stringify(M.parseZoomStore({a: {widgets: {w1: 1, bad: "x"}}, b: {global: 1.4, widgets: {}}}, null)))', "zoom-model.js")
        assert got == {"a": {"widgets": {"w1": 1}}, "b": {"widgets": {}, "global": 1.4}}


@node
class TestZoomPerMonitor:
    """Monitor "1" is the primary one (the base): "2" falls back to it, it falls back to nothing but the old zoom."""
    GO = 'const go = (k) => D.setDisplay(k, "1");\n'

    def test_what_is_zoomed_on_one_monitor_stays_there(self):
        got = page(self.GO + 'go("1"); Z.setGlobal(1.4); Z.setWidget("w1", 1.6); go("2"); Z.setGlobal(0.8);'
                   'const two = [Z.getGlobal(), Z.getWidget("w1")]; go("1"); console.log(JSON.stringify({two, one: [Z.getGlobal(), Z.getWidget("w1")]}))')
        assert got == {"two": [0.8, 1.6], "one": [1.4, 1.6]}      # w1 was never set on 2: it uses the primary's

    def test_changes_on_another_monitor_never_reach_the_primary(self):
        """The bug: monitor 1 had nothing of its own for a window, so after a change on monitor 2 it showed monitor 2's."""
        got = page(self.GO + 'go("1"); go("2"); Z.setGlobal(0.7); Z.setWidget("w1", 2); go("1"); console.log(JSON.stringify([Z.getGlobal(), Z.getWidget("w1")]))')
        assert got == [1, 1]

    def test_a_new_monitor_starts_out_like_the_primary(self):
        assert page(self.GO + 'go("1"); Z.setGlobal(1.3); go("2"); console.log(JSON.stringify(Z.getGlobal()))') == 1.3

    def test_a_value_set_on_a_monitor_stops_following_the_primary_even_when_it_is_the_same(self):
        got = page(self.GO + 'go("1"); Z.setGlobal(1.2); go("2"); Z.setGlobal(1.2); go("1"); Z.setGlobal(1.5); go("2"); console.log(JSON.stringify(Z.getGlobal()))')
        assert got == 1.2

    def test_a_window_reset_to_100_on_a_monitor_does_not_fall_back(self):
        got = page(self.GO + 'go("1"); Z.setWidget("w1", 1.6); go("2"); Z.setWidget("w1", 1); const two = Z.getWidget("w1"); go("1"); console.log(JSON.stringify([two, Z.getWidget("w1")]))')
        assert got == [1, 1.6]

    def test_moving_to_another_monitor_announces_only_what_differs(self):
        got = page(self.GO + 'go("1"); Z.setGlobal(1.4); Z.setWidget("w1", 1.6); go("2"); Z.setGlobal(0.8); fired.length = 0; go("1"); console.log(JSON.stringify(fired))')
        assert got == ["jarvis-display", "jarvis-zoom"]          # the global changed back to 1.4; w1 is 1.6 on both

    def test_reset_all_windows_acts_on_this_monitor_only(self):
        got = page(self.GO + 'go("1"); Z.setWidget("w1", 1.6); go("2"); Z.resetWidgets(); const two = Z.getWidget("w1"); go("1"); console.log(JSON.stringify([two, Z.getWidget("w1")]))')
        assert got == [1, 1.6]

    def test_the_old_zoom_still_applies_until_a_monitor_sets_its_own(self):
        script = 'mem["jarvis.zoom.v1"] = JSON.stringify({global: 1.5, widgets: {}});\n'
        out = subprocess.run(["node", "--input-type=module", "-e", SHIM.replace("const D", script + "const D") + 'console.log(JSON.stringify(Z.getGlobal()))'], capture_output=True, text=True, encoding="utf-8", timeout=30)
        assert out.returncode == 0, out.stderr
        assert json.loads(out.stdout.strip().splitlines()[-1]) == 1.5


def _read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


def test_the_window_manager_saves_and_reads_layouts_per_monitor():
    ui = _read("web", "js", "ui.js")
    assert "(l[currentDisplay()] ||= {})[id] = toLayout(" in ui          # a change goes to this monitor's layout only
    assert "const layoutOf = (id, layouts = loadLayouts()) => fromDisplays(" in ui
    assert 'addEventListener("jarvis-display", refit)' in ui              # moving to another monitor re-places every open window


def test_the_shell_tells_the_page_which_monitor_it_is_on_before_it_resizes():
    main, shell_js = _read("shell", "main.js"), _read("web", "js", "shell.js")
    assert main.index('send("shell:display"') < main.index("win.setBounds(bounds)")
    assert "if (shell.display) setDisplay(shell.display.id, shell.display.primary);" in shell_js and "shell.onDisplay(setDisplay)" in shell_js
