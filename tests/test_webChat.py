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

    def test_usage_text(self):
        assert run("chat-model.js", '[M.formatCost(0.1271), M.formatCost(2.5), M.formatCost(0), M.ratePercent(0.38), M.ratePercent(null)]') == ["$0.127", "$2.50", "", 38, None]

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
        assert ".cc-assistant" in css and "var(--u)" in css
