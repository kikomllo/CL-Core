"""The Claude chat's page: its pure logic (web/js/chat-model.js, web/js/markdown.js) run under node, and how the pieces are wired (read as text)."""
import json
import os
import re
import shutil
import subprocess

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def run(module, expr):
    path = os.path.join(ROOT, "web", "js", module).replace("\\", "/")
    script = f'import * as M from "file:///{path}";\nconsole.log(JSON.stringify({expr}));'
    out = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def md(text):
    return run("markdown.js", f"M.renderMarkdown({json.dumps(text)})")


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


class TestMarkdown:
    def test_nothing_Claude_writes_can_inject_markup(self):
        html = md("<script>alert(1)</script> <img src=x onerror=alert(1)>")
        assert "<script" not in html and "<img" not in html and "&lt;script&gt;" in html

    def test_emphasis_and_code(self):
        assert md("a **bold** and *it* and `x < y`") == "<p>a <strong>bold</strong> and <em>it</em> and <code>x &lt; y</code></p>"

    def test_snake_case_is_not_emphasis(self):
        assert "<em>" not in md("call snake_case_name and a_b_c")

    def test_links_open_only_web_addresses(self):
        assert 'href="https://x.com/a?b=1"' in md("[go](https://x.com/a?b=1)")
        assert "<a" not in md("[bad](javascript:alert(1))")
        assert 'href="http://y.org"' in md("see http://y.org.")

    def test_headings_are_one_step_smaller_than_their_level(self):
        assert md("# Title") == "<h2>Title</h2>" and md("### Deep") == "<h4>Deep</h4>"

    def test_nested_lists(self):
        assert md("- one\n  - nested\n- two") == "<ul><li>one<ul><li>nested</li></ul></li><li>two</li></ul>"
        assert md("1. a\n2. b") == "<ol><li>a</li><li>b</li></ol>"

    def test_a_fenced_block_is_escaped_and_has_a_copy_button(self):
        html = md("```js\nconst a = 1 < 2;\n```")
        assert "const a = 1 &lt; 2;" in html and 'data-copy="1"' in html and "<span>js</span>" in html

    def test_a_block_still_being_streamed_is_drawn_to_the_end(self):
        html = md("text\n\n```python\nprint(1)")
        assert "print(1)" in html and html.count("<pre>") == 1

    def test_tables_quotes_and_rules(self):
        assert "<th>a</th>" in md("| a | b |\n|---|---|\n| 1 | 2 |") and "<td>2</td>" in md("| a | b |\n|---|---|\n| 1 | 2 |")
        assert md("> quoted") == "<blockquote><p>quoted</p></blockquote>"
        assert md("---") == "<hr>"

    def test_a_line_that_only_looks_like_a_fence_still_moves_on(self):
        assert "weird" in md("~~~~ weird\nnext")


class TestOps:
    def test_reset_then_upserts_keep_order_and_ids(self):
        got = run("chat-model.js", """(() => {
          const s = M.createStore();
          M.applyOps(s, [{op: "reset", items: [{id: "a", kind: "user", text: "hi"}], status: {state: "idle"}}]);
          const changes = M.applyOps(s, [{op: "upsert", item: {id: "b", kind: "assistant", text: "x"}}, {op: "upsert", item: {id: "b", kind: "assistant", text: "xy"}}, {op: "status", status: {state: "busy"}}]);
          return {ids: s.items.map(i => i.id), text: s.byId.get("b").text, state: s.status.state, changes: changes.map(c => c.type + (c.isNew ? "+" : ""))};
        })()""")
        assert got == {"ids": ["a", "b"], "text": "xy", "state": "busy", "changes": ["item+", "item", "status"]}

    def test_a_reset_replaces_everything(self):
        got = run("chat-model.js", """(() => { const s = M.createStore();
          M.applyOps(s, [{op: "upsert", item: {id: "a"}}]); M.applyOps(s, [{op: "reset", items: [], status: {state: "idle"}}]); return [s.items.length, s.byId.size]; })()""")
        assert got == [0, 0]

    def test_info_arrives_with_commands_and_models(self):
        assert run("chat-model.js", """(() => { const s = M.createStore(); M.applyOps(s, [{op: "info", info: {commands: [{name: "x"}], models: []}}]); return s.info.commands.length; })()""") == 1


class TestFileMentions:
    def at(self, text, caret=None):
        caret = len(text) if caret is None else caret
        return run("chat-model.js", f"M.mentionAt({json.dumps(text)}, {caret})")

    def test_an_at_being_typed_gives_what_follows_it(self):
        assert self.at("look at @src/clD") == {"start": 8, "query": "src/clD"}
        assert self.at("@") == {"start": 0, "query": ""}
        assert self.at("a\n@x") == {"start": 2, "query": "x"}

    def test_an_email_address_or_a_finished_word_is_not_a_mention(self):
        assert self.at("mail me@home") is None
        assert self.at("see @file.py now") is None                 # the caret is past the word
        assert self.at("nothing here") is None

    def test_only_the_text_before_the_caret_counts(self):
        assert self.at("fix @src/a.py please", 9) == {"start": 4, "query": "src/"}

    def test_picking_replaces_the_word_and_puts_the_caret_after_the_space(self):
        text, caret = "fix @src/ please", 9
        r = run("chat-model.js", f'M.applyMention({json.dumps(text)}, M.mentionAt({json.dumps(text)}, {caret}), {caret}, "src/clDaemon.py")')
        assert r == {"text": "fix @src/clDaemon.py  please", "caret": 21}

    def test_the_composer_asks_the_service_and_closed_sessions_can_be_reopened(self):
        js = read("web", "js", "claude-chat.js")
        assert 'kind: "files"' in js and 'op.op === "files"' in js and "pickMention" in js
        assert 'kind: "reopen"' in js and "toggleRecent" in js and "recent = Array.isArray(op.recent)" in js
        assert '...(recent.length ? [h("button", { class: "s-new s-recent"' in js

    def test_the_narrow_layout_has_a_button_that_shows_and_hides_the_tab_row(self):
        js, css = read("web", "js", "claude-chat.js"), read("web", "css", "27-claude-chat.css")
        assert 'class: "cc-btn cc-tabsbtn"' in js and "setStripTabs" in js and "STRIP_TABS_KEY" in js and '"data-st"' in js
        assert '.cc[data-m="strip"][data-st="on"] .cc-tabs:not([hidden])' in css
        assert 'class: "plus tabs-back"' in js            # the rail (list style hides the tabs there) has its own way back to them          # replaceChildren(null) would write the text "null" into the tab row


class TestComposerLogic:
    COMMANDS = '[{name: "compact"}, {name: "clear"}, {name: "cost"}, {name: "design-sync"}, {name: "context"}]'

    def test_the_slash_menu_lists_commands_starting_with_what_is_typed_first(self):
        assert run("chat-model.js", f'M.slashMatches({self.COMMANDS}, "/c").map(c => c.name)') == ["compact", "clear", "cost", "context", "design-sync"]
        assert run("chat-model.js", f'M.slashMatches({self.COMMANDS}, "/co").map(c => c.name)') == ["compact", "cost", "context"]

    def test_the_menu_is_only_for_the_first_word(self):
        assert run("chat-model.js", f'M.slashMatches({self.COMMANDS}, "/compact now")') == []
        assert run("chat-model.js", f'M.slashMatches({self.COMMANDS}, "hello /co")') == []
        assert len(run("chat-model.js", f'M.slashMatches({self.COMMANDS}, "/")')) == 5

    def test_shift_tab_cycles_three_modes_and_never_reaches_bypass(self):
        assert [run("chat-model.js", f'M.nextMode("{m}")') for m in ("default", "acceptEdits", "plan")] == ["acceptEdits", "plan", "default"]
        assert run("chat-model.js", 'M.nextMode("bypassPermissions")') == "default"

    def test_history_is_newest_first_and_only_what_you_said(self):
        assert run("chat-model.js", 'M.historyOf([{kind: "user", text: "one"}, {kind: "assistant", text: "x"}, {kind: "user", text: "two"}])') == ["two", "one"]

    def test_only_pictures_can_be_attached(self):
        assert run("chat-model.js", '[M.isImage({type: "image/png"}), M.isImage({type: "application/pdf"}), M.isImage(null)]') == [True, False, False]


class TestToolsAndPermissions:
    def test_a_command_is_shown_as_the_command(self):
        assert run("chat-model.js", 'M.toolPreview("Bash", {command: "ls -la", description: "list"})') == {"type": "command", "text": "ls -la", "note": "list"}

    def test_an_edit_is_shown_as_a_diff(self):
        got = run("chat-model.js", 'M.toolPreview("Edit", {file_path: "a.py", old_string: "x = 1", new_string: "x = 2\\ny = 3"})')
        assert got["type"] == "diff" and got["path"] == "a.py"
        assert got["lines"] == [{"sign": "-", "t": "x = 1"}, {"sign": "+", "t": "x = 2"}, {"sign": "+", "t": "y = 3"}]

    def test_a_write_is_shown_as_the_start_of_the_file(self):
        got = run("chat-model.js", 'M.toolPreview("Write", {file_path: "f.txt", content: "a\\nb"})')
        assert got == {"type": "code", "path": "f.txt", "text": "a\nb"}

    def test_anything_else_is_its_input(self):
        got = run("chat-model.js", 'M.toolPreview("Grep", {pattern: "x"})')
        assert got["type"] == "json" and '"pattern": "x"' in got["text"]

    def test_the_always_button_says_what_it_would_allow(self):
        assert run("chat-model.js", 'M.alwaysLabel([{type: "setMode", mode: "acceptEdits"}])') == "Allow edits this session"
        assert run("chat-model.js", 'M.alwaysLabel([{type: "addRules", rules: [{toolName: "Bash", ruleContent: "git status"}]}])') == "Always allow Bash (git status)"
        assert run("chat-model.js", 'M.alwaysLabel([])') is None

    def test_a_long_rule_is_cut_short_on_the_button(self):
        label = run("chat-model.js", 'M.alwaysLabel([{type: "addRules", rules: [{toolName: "Bash", ruleContent: "python3 -c import paho.mqtt.publish as publish, json; publish.single"}]}])')
        assert len(label) < 60 and label.endswith("…)")


class TestSmallThings:
    def test_model_names(self):
        assert run("chat-model.js", 'M.prettyModel("claude-opus-5-5")') == "Opus 5.5"
        assert run("chat-model.js", 'M.prettyModel("claude-sonnet-5-5")') == "Sonnet 5.5"
        assert run("chat-model.js", 'M.prettyModel("something")') == "something"
        assert [run("chat-model.js", f'M.prettyModel("{n}")') for n in ("sonnet", "default")] == ["Sonnet", "Default"]

    def test_usage_text(self):
        assert run("chat-model.js", '[M.formatCost(0.1271), M.formatCost(2.5), M.formatCost(0)]') == ["$0.127", "$2.50", ""]

    def test_state_text(self):
        assert [run("chat-model.js", f'M.stateText({{state: "{s}"}})') for s in ("busy", "idle", "starting", "ended")] == ["Working…", "Ready", "Starting…", "Session ended"]


class TestWiring:
    def test_the_page_and_the_service_use_the_same_topics(self):
        js, py = read("web", "js", "claude-chat.js"), read("src", "clClaudeChat.py")
        for topic in ("jarvis/claude/chat/in", "jarvis/claude/chat/out"):
            assert topic in js and topic in py

    def test_the_web_bridge_never_replays_a_stale_conversation(self):
        assert '"jarvis/claude/chat/out"' in re.search(r"NO_REPLAY = \{[^}]*\}", read("src", "clWebUI.py")).group(0)

    def test_the_service_is_supervised_and_can_be_turned_off(self):
        assert '("Claude Chat", "src/clClaudeChat.py")' in read("clJarvis.py")
        assert '"Claude Chat": true' in read("config", "modules.json")

    def test_the_window_is_a_switch_between_the_chat_and_the_shell(self):
        js = read("web", "js", "claude.js")
        assert "createChat(chatHost" in js and "createConsole(termHost, SHELL)" in js and "claude.resize" not in js

    def test_links_leave_through_the_shell_never_by_navigating(self):
        assert "openExternal" in read("web", "js", "claude-chat.js") and "shell:open-external" in read("shell", "main.js")
        assert "https?" in read("shell", "main.js").split("shell:open-external")[1].split("\n")[0]

    def test_the_stylesheet_exists_and_is_in_the_unit(self):
        css = read("web", "css", "27-claude-chat.css")
        assert ".cc-turn" in css and ".cc-panel" in css and "var(--u)" in css


class TestWorkbench:
    """The panel's decisions: which steps belong to this turn, what changed, what the robot is doing, how the window is laid out."""

    ITEMS = """[
      {id: "u1", kind: "user", text: "old"}, {id: "t0", kind: "tool", name: "Read", status: "done"},
      {id: "u2", kind: "user", text: "now"},
      {id: "t1", kind: "tool", name: "Read", status: "done", summary: "a.py"},
      {id: "t2", kind: "tool", name: "Edit", status: "done", input: {file_path: "a.py", old_string: "x = 1", new_string: "x = 2\\ny = 3"}},
      {id: "t3", kind: "tool", name: "Write", status: "done", input: {file_path: "b.txt", content: "a\\nb\\nc"}},
      {id: "t4", kind: "tool", name: "Edit", status: "error", input: {file_path: "c.py", old_string: "x", new_string: "y"}},
      {id: "t5", kind: "tool", name: "Bash", status: "running"},
      {id: "p1", kind: "permission", status: "pending"}
    ]"""

    def test_only_the_steps_of_this_turn_are_in_the_panel(self):
        got = run("chat-model.js", f'M.turnSteps({self.ITEMS}).map(i => i.id)')
        assert got == ["t1", "t2", "t3", "t4", "t5", "p1"]

    def test_progress_counts_finished_steps_and_answered_permissions(self):
        assert run("chat-model.js", f'M.stepStats(M.turnSteps({self.ITEMS}))') == {"done": 4, "total": 6}
        assert run("chat-model.js", 'M.stepStats([{kind: "permission", status: "allowed"}, {kind: "tool", status: "running"}])') == {"done": 1, "total": 2}

    def test_files_changed_count_lines_and_skip_failed_edits(self):
        assert run("chat-model.js", f'M.fileChanges({self.ITEMS})') == [{"path": "a.py", "plus": 2, "minus": 1}, {"path": "b.txt", "plus": 3, "minus": 0}]

    def test_a_file_changed_twice_is_one_line(self):
        got = run("chat-model.js", 'M.fileChanges([{kind: "tool", name: "Edit", status: "done", input: {file_path: "a", old_string: "x", new_string: "y"}}, {kind: "tool", name: "Edit", status: "done", input: {file_path: "a", old_string: "x", new_string: "y"}}])')
        assert got == [{"path": "a", "plus": 2, "minus": 2}]

    def test_the_robot_follows_what_claude_is_doing(self):
        def state(items, st):
            return run("chat-model.js", f'M.robotState({items}, {{state: "{st}"}})')
        assert state("[]", "idle") == "idle"
        assert state('[{kind: "user"}]', "busy") == "think"
        assert state('[{kind: "tool", status: "running"}]', "busy") == "work"
        assert state('[{kind: "assistant", streaming: true}]', "busy") == "talk"
        assert state('[{kind: "permission", status: "pending"}]', "busy") == "ask"
        assert state('[{kind: "permission", status: "pending"}]', "ended") == "idle"
        assert state('[{kind: "tool", status: "running"}]', "idle") == "idle"

    def test_the_words_under_the_robot(self):
        assert run("chat-model.js", '[M.robotText("ask", {state: "busy"}), M.robotText("idle", {state: "idle"}), M.robotText("idle", {state: "starting"}), M.robotText("idle", {state: "ended"})]') == ["Waiting for your OK", "Ready", "Starting…", "Session ended"]

    def test_the_layout_follows_the_windows_size(self):
        assert run("chat-model.js", 'M.layoutFor(900, 600)') == {"mode": "wide", "short": False, "tiny": False}
        assert run("chat-model.js", 'M.layoutFor(760, 500)')["mode"] == "wide" and run("chat-model.js", 'M.layoutFor(759, 500)')["mode"] == "rail"
        assert run("chat-model.js", 'M.layoutFor(520, 500)')["mode"] == "rail" and run("chat-model.js", 'M.layoutFor(519, 500)')["mode"] == "strip"
        assert run("chat-model.js", 'M.layoutFor(360, 300)') == {"mode": "strip", "short": True, "tiny": True}
        assert run("chat-model.js", 'M.layoutFor(900, 379)')["short"] is True and run("chat-model.js", 'M.layoutFor(900, 380)')["short"] is False


class TestMenus:
    def test_the_menus_above_the_composer_are_as_tall_as_the_room_and_no_wider_than_it(self):
        css, js = read("web", "css", "27-claude-chat.css"), read("web", "js", "claude-chat.js")
        assert "--room" in js and js.count("fitMenu(") >= 2 and css.count("var(--room") == 2      # the model list and the slash list scroll inside the window
        pop = re.search(r"\.cc-pop \{[^}]*\}", css).group(0)
        assert "left: calc(12 * var(--u))" in pop and "right: calc(12 * var(--u))" in pop and "min-width" not in pop


class TestSlashMenu:
    """Arrowing through the slash list writes the highlighted command into the text bar and keeps it in view; the list itself follows what was typed."""

    def test_the_list_follows_what_was_typed_and_the_highlight_scrolls_into_view(self):
        js = read("web", "js", "claude-chat.js")
        assert "slashQuery" in js and "scrollIntoView({ block: \"nearest\" })" in js
        assert "input.value = `/${slash._found[slashAt].name}`" in js          # the preview in the text bar
        assert "input.value = slashQuery" in js                                # Escape puts back what was typed
        assert "slashMatches([...info.commands, LOCAL_COMMAND], slashQuery, 200)" in js

    def test_every_command_can_be_reached_not_only_the_first_eight(self):
        many = ", ".join('{name: "c%d"}' % i for i in range(60))
        assert len(run("chat-model.js", f'M.slashMatches([{many}], "/", 200)')) == 60


class TestWorkbenchWiring:
    def test_the_robot_is_the_dock_icon_drawn_in_parts(self):
        js = read("web", "js", "robot.js")
        for part in ("armL", "armR", "legA", "legB", "eyes"):
            assert part in js
        css = read("web", "css", "27-claude-chat.css")
        for state in ("idle", "think", "work", "ask", "talk"):
            assert f".rb-{state}" in css

    def test_an_idle_robot_runs_no_infinite_animation(self):
        # a running animation makes the page produce a frame every 16 ms, and each frame is recomposited in the shell's transparent full-screen window
        css = read("web", "css", "27-claude-chat.css")
        idle_rules = [line for line in css.splitlines() if ".rb-idle" in line]
        assert idle_rules and not any("infinite" in line for line in idle_rules)
        assert ".rb-idle.blink .e" in css and "classList.add(\"blink\")" in read("web", "js", "robot.js")

    def test_the_layout_modes_each_have_their_rules(self):
        css = read("web", "css", "27-claude-chat.css")
        assert '.cc[data-m="rail"]' in css and '.cc[data-m="strip"]' in css and '.cc[data-h="short"]' in css
        js = read("web", "js", "claude-chat.js")
        assert "layoutFor(w, hh)" in js and "syncOpen()" in js          # the panel opens by itself for a permission

    def test_the_panel_never_sets_the_windows_minimum_size(self):
        ui = read("web", "js", "ui.js")
        assert '".cc-side"' in ui and '".cc-body"' in ui

    def test_the_panel_is_elastic_in_height_too_and_the_tabs_in_width(self):
        # measured only in width, the panel's steps / files / session list set the window's row height: a long turn pinned the window at the screen's height
        ui = read("web", "js", "ui.js")
        assert re.search(r'sel: "\.cc-side", w: 0, h: 0', ui)
        assert re.search(r'sel: "\.cc-tabs", w: 0', ui)      # many session tabs must not stop the window narrowing to the strip layout


class TestSessionsLogic:
    def test_a_tab_says_what_the_session_needs(self):
        store = '{items:[], status:{state:"idle"}}'
        assert run("chat-model.js", f"M.badgeOf({store})") == ""
        assert run("chat-model.js", f"M.badgeOf({store}, true)") == "done"                     # it finished while you looked elsewhere
        assert run("chat-model.js", 'M.badgeOf({items:[], status:{state:"busy"}}, true)') == "work"
        ask = '{items:[{kind:"permission", status:"pending"}], status:{state:"busy"}}'
        assert run("chat-model.js", f"M.badgeOf({ask}, true)") == "ask"                        # a decision beats everything else

    def test_alt_arrows_wrap_around(self):
        assert run("chat-model.js", 'M.stepSession(["a","b","c"], "c", 1)') == "a"
        assert run("chat-model.js", 'M.stepSession(["a","b","c"], "a", -1)') == "c"
        assert run("chat-model.js", 'M.stepSession(["a","b","c"], "b", 1)') == "c"
        assert run("chat-model.js", 'M.stepSession([], "a", 1)') is None

    def test_closing_a_session_shows_its_neighbour(self):
        assert run("chat-model.js", 'M.afterClose(["a","b","c"], "b")') == "c"
        assert run("chat-model.js", 'M.afterClose(["a","b","c"], "c")') == "b"
        assert run("chat-model.js", 'M.afterClose(["a"], "a")') is None

    def test_the_title_bar_points_at_another_session_that_needs_you(self):
        rows = '[{id:"a",title:"One",badge:"ask"},{id:"b",title:"Two",badge:"ask"},{id:"c",title:"Three",badge:"work"}]'
        assert run("chat-model.js", f'M.needsYou({rows}, "a")') == {"id": "b", "title": "Two"}      # not the one you are on
        assert run("chat-model.js", f'M.needsYou({rows}, "x")') == {"id": "a", "title": "One"}
        assert run("chat-model.js", 'M.needsYou([{id:"c",title:"T",badge:"work"}], "a")') is None

    def test_the_ops_of_each_session_land_in_its_own_store(self):
        expr = ('(() => { const a = M.createStore(), b = M.createStore();'
                ' M.applyOps(a, [{op:"upsert", sid:"s1", item:{id:"1", kind:"user", text:"x"}}]);'
                ' M.applyOps(b, [{op:"status", sid:"s2", status:{state:"busy"}}]);'
                ' return [a.items.length, b.items.length, a.status.state, b.status.state]; })()')
        assert run("chat-model.js", expr) == [1, 0, "starting", "busy"]


class TestSessionsWiring:
    def test_the_page_tells_the_service_which_session_it_means(self):
        js = read("web", "js", "claude-chat.js")
        for kind in ("select", "new", "close", "rename"):
            assert f'"{kind}"' in js and f"_do_{kind}" in read("src", "clClaudeChat.py")
        assert "...(!ownSid && S.id ? { sid: S.id } : {})" in js                 # every message about the session on screen carries its id
        assert "nonce" in js                                                       # the new session is the one this window asked for

    def test_each_session_has_its_own_conversation_draft_and_scroll(self):
        js = read("web", "js", "claude-chat.js")
        assert "store: createStore()" in js and "attachments: []" in js and "scroll," in js and "text: \"\"" in js

    def test_the_sessions_can_be_tabs_or_a_list_and_the_choice_is_remembered(self):
        js, css = read("web", "js", "claude-chat.js"), read("web", "css", "27-claude-chat.css")
        assert 'localStorage.setItem(STYLE_KEY' in js and 'data-ss="list"' in css and 'data-ss="tabs"' in css
        for part in (".s-tab", ".row-s", ".cc-rail .rs", ".cc-swb", ".cc-smenu"):
            assert part in css

    def test_the_keyboard_works_the_sessions(self):
        js = read("web", "js", "claude-chat.js")
        for code in ("KeyN", "KeyW", "ArrowLeft", "ArrowRight", "Digit"):
            assert code in js

    def test_the_title_bar_points_at_a_session_that_needs_you(self):
        js = read("web", "js", "claude.js")
        assert "chatState.more" in js and "chat?.select(" in js and ".cl-more" in read("web", "css", "23-claude.css")


class TestLimits:
    NOW = 1_800_000_000

    def info(self, limits):
        return run("chat-model.js", f"M.limitInfo({json.dumps(limits)}, {self.NOW})")

    def test_the_usage_says_how_much_is_used_and_when_it_resets(self):
        got = self.info({"five_hour": {"utilization": 0.28, "resetsAt": self.NOW + 2 * 3600 + 14 * 60, "status": "allowed"}})
        assert got["text"] == "28% of the 5h limit · resets in 2h 14m" and got["level"] == ""

    def test_it_warns_when_the_limit_is_close(self):
        got = self.info({"five_hour": {"utilization": 0.86, "resetsAt": self.NOW + 600, "status": "allowed_warning"}, "seven_day": {"utilization": 0.9, "resetsAt": self.NOW + 86400 * 3, "status": "allowed"}})
        assert got["level"] == "warn" and "86% of the 5h limit" in got["text"] and "90% of the weekly limit" in got["text"]

    def test_a_limit_that_was_reached_says_so_in_words(self):
        got = self.info({"five_hour": {"utilization": 1, "resetsAt": self.NOW + 3 * 3600, "status": "rejected"}})
        assert got["text"] == "5h limit reached · resets in 3h" and got["level"] == "hit"
        got = self.info({"seven_day": {"utilization": 1, "resetsAt": None, "status": "rejected"}})
        assert got["text"] == "weekly limit reached" and got["level"] == "hit"

    def test_a_window_that_has_reset_is_not_believed_any_more(self):
        got = self.info({"five_hour": {"utilization": 1, "resetsAt": self.NOW - 60, "status": "rejected"}})
        assert got["text"] == "5h limit reset" and got["level"] == ""                  # no "reached", no stale percentage
        got = self.info({"five_hour": {"utilization": 0.9, "resetsAt": self.NOW - 1, "status": "allowed"}, "seven_day": {"utilization": 0.3, "resetsAt": self.NOW + 9999, "status": "allowed"}})
        assert got["text"] == "5h limit reset"

    def test_nothing_known_says_nothing(self):
        assert self.info({})["text"] == "" and self.info(None)["text"] == ""

    def test_times(self):
        assert [run("chat-model.js", f"M.untilText({self.NOW + s}, {self.NOW})") for s in (20, 35 * 60, 2 * 3600, 5 * 3600 + 5 * 60, 3 * 86400)] == ["under a minute", "35m", "2h", "5h 05m", "3 days"]

    def test_the_dollar_figure_is_only_a_tooltip(self):
        js = read("web", "js", "claude-chat.js")
        assert "usage.title" in js and "not charged on a subscription" in js and "usage.textContent = l.text" in js


class TestSelectable:
    def test_the_conversation_can_be_selected_and_copied_though_the_page_cannot(self):
        css = read("web", "css", "27-claude-chat.css")
        assert ".cc-scroll { user-select: text;" in css and ".cc-scroll button" in css and "user-select: none" in read("web", "css", "02-base.css")


def test_scrolling_up_stops_the_conversation_following_the_answer():
    """The stream scrolled to the bottom every frame, which cancelled a small or smooth scroll up, so a reader could not leave the end."""
    import os
    js = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web", "js", "claude-chat.js"), encoding="utf-8").read()
    assert 'scroll.addEventListener("wheel", (e) => { if (e.deltaY < 0) leave(); }' in js
    assert "const up = scroll.scrollTop < lastTop - 1" in js and "s.stick = up ? false" in js
    assert "nearBottom(s, 24)" in js          # following again needs the bottom, not just anywhere near it
