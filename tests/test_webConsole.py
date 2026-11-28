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


def test_copy_and_paste_are_handled_in_the_terminal():
    page = read("web", "js", "console.js")
    assert "attachCustomKeyEventHandler" in page and "navigator.clipboard" in page and 'k === "v"' in page


def test_a_terminal_whose_service_is_not_running_says_so():
    page = read("web", "js", "console.js")
    assert "service.missing" in page and "python boot.py" in page


def test_a_terminal_never_sets_its_windows_minimum_size():
    """Live 2026-11-28: the terminal's own content (40 rows at a font that grows with the window) was counted as the window's fixed content, so the
    minimum size grew with the window (772x492 for a 760x480 window) and it could not be dragged smaller. It is an elastic region like the other terminals."""
    ui = read("web", "js", "ui.js")
    assert '".t-screen, .cl-term"' in ui and '".cc-body"' in ui      # the shell terminal and the Claude chat's conversation


def test_the_zoom_scales_the_terminals_text_and_a_window_s_own_zoom_counts():
    js = read("web", "js", "console.js")
    assert "function unitAt(host)" in js and "calc(100 * var(--u))" in js and "jarvis-widget-zoom" in js
