"""The full terminal in the Claude window: how the pieces are wired (read as text: importing clJarvis starts the supervisor, the page needs a browser)."""
import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(*parts):
    with open(os.path.join(ROOT, *parts), "r", encoding="utf-8") as f:
        return f.read()


def test_xterm_is_vendored_so_the_terminal_works_offline():
    for name in ("xterm.js", "xterm.css", "addon-fit.js", "LICENSE"):
        assert os.path.exists(os.path.join(ROOT, "web", "vendor", "xterm", name))


def test_the_supervisor_starts_the_console_service_and_it_can_be_switched_off():
    assert re.search(r'NATIVE_SERVICES\.append\(\("Console",\s*"src/clConsole\.py"\)\)', read("clJarvis.py"))
    assert json.loads(read("config", "modules.json"))["native"]["Console"] is True
    assert '"clConsole.py"' in read("boot.py")                  # a stale one is swept before the ecosystem starts


def test_the_service_says_it_is_ready_so_the_boot_count_completes():
    assert '"module": "console"' in read("src", "clConsole.py")


def test_the_web_bridge_never_replays_a_stale_terminal_chunk():
    assert '"jarvis/console/out"' in re.search(r"NO_REPLAY = \{[^}]*\}", read("src", "clWebUI.py")).group(0)


def test_the_page_talks_to_the_service_by_the_same_topics():
    page = read("web", "js", "console.js")
    for topic in ("jarvis/console/input", "jarvis/console/resize", "jarvis/console/attach", "jarvis/console/out"):
        assert topic in page and topic in read("src", "clConsole.py")


def test_the_claude_window_switches_to_it_locally_and_never_sends_the_slash_commands_as_text():
    js = read("web", "js", "claude.js")
    assert 'import { loadXterm, createConsole, SHELL, CLAUDE } from "./console.js"' in js
    assert "onclick: () => showTerm(!termView)" in js
    mirror = read("web", "js", "claude-mirror.js")
    assert 'value.trim() === "/terminal"' in mirror and "onSwitch(true)" in mirror


def test_copy_and_paste_are_handled_in_the_terminal():
    page = read("web", "js", "console.js")
    assert "attachCustomKeyEventHandler" in page and "navigator.clipboard" in page and 'k === "v"' in page


def test_the_claude_grid_is_tall_enough_for_its_input_box():
    """Claude draws no input box in a grid of about 36 rows or fewer (measured on the live session), so its fixed grid has 40."""
    assert "grid: { cols: 120, rows: 40 }" in read("web", "js", "console.js")


def test_the_claude_session_is_drawn_by_a_terminal_when_the_bridge_streams_it():
    js = read("web", "js", "claude.js")
    assert 'm.raw ? "raw" : "mirror"' in js and "createConsole(claudeHost, CLAUDE)" in js
    page = read("web", "js", "console.js")
    for topic in ("jarvis/claude/input", "jarvis/claude/attach", "jarvis/claude/out"):
        assert topic in page and topic in read("src", "clClaudeBridge.py")


def test_a_terminal_whose_service_is_not_running_says_so():
    page = read("web", "js", "console.js")
    assert "service.missing" in page and "python boot.py" in page


def test_a_terminal_never_sets_its_windows_minimum_size():
    """Live 2026-11-28: the terminal's own content (40 rows at a font that grows with the window) was counted as the window's fixed content, so the
    minimum size grew with the window (772x492 for a 760x480 window) and it could not be dragged smaller. It is an elastic region like the other terminals."""
    assert '".t-screen, .cl-screen, .cl-term"' in read("web", "js", "ui.js")


def test_the_claude_grid_is_fixed_and_is_the_bridges_own_size():
    """The Claude session is never resized by the dashboard: its grid is the bridge's size, only the text follows the window and the zoom."""
    page = read("web", "js", "console.js")
    cols, rows = re.search(r"grid: \{ cols: (\d+), rows: (\d+) \}", page).groups()
    src = read("src", "utils", "clClaudeSession.py")
    assert f"COLS = {cols}" in src and f"ROWS = {rows}" in src
    assert "if (!fixed) term.onResize" in page            # nothing a fixed grid does ever reaches the session as a resize


def test_zooming_scales_the_text_of_the_fixed_grid():
    """Live 2026-11-28: the text was fitted to the window after every zoom, so Ctrl + / zoomed nothing. It is fitted at no zoom and the zoom (global or
    the window's own, measured with a probe because a window's --u is a calc()) scales that size."""
    js = read("web", "js", "console.js")
    assert "function unitsAt(host)" in js and "set(Math.max(MIN_FONT_PX, half(size * Math.max(1, u / ub))))" in js


def test_opening_the_claude_window_never_resizes_the_session():
    """The drawing that resizes the grid (claude-mirror.js) is only created once a snapshot says the backend has no raw stream."""
    js = read("web", "js", "claude.js")
    assert 'if (k === "mirror" && !mirror) { mirror = createMirror' in js and "claude.resize" not in js
    assert "claude.resize" not in read("web", "js", "console.js")
