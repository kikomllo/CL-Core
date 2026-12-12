import json
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'src')))
from utils.clClaudeSpeech import speakable_text, MAX_SPOKEN_CHARS


class TestSpeakableText:
    def test_plain_text_passes_through(self):
        assert speakable_text("The sky is blue.") == "The sky is blue."

    def test_code_blocks_are_dropped(self):
        raw = "Here is the fix.\n```python\nprint('hi')\n```\nRun it again."
        assert speakable_text(raw) == "Here is the fix. Run it again."

    def test_code_only_answer_points_to_the_screen(self):
        assert speakable_text("```\nls -la\n```") == "The details are on screen."

    def test_markdown_marks_are_stripped(self):
        raw = "## Result\n- **bold** item\n- `code` item\n1. numbered"
        assert speakable_text(raw) == "Result bold item code item numbered"

    def test_links_keep_their_text_and_bare_urls_go(self):
        raw = "See [the docs](https://example.com/x) or https://example.com/y now."
        assert speakable_text(raw) == "See the docs or now."

    def test_tables_are_dropped(self):
        assert speakable_text("Summary:\n| a | b |\n|---|---|\n| 1 | 2 |") == "Summary:"

    def test_empty_stays_empty(self):
        assert speakable_text("   \n ") == ""

    def test_long_answer_is_cut_at_a_sentence_boundary(self):
        sentence = "This is a fairly ordinary sentence. "
        spoken = speakable_text(sentence * 100)
        assert len(spoken) <= MAX_SPOKEN_CHARS
        assert spoken.endswith("sentence.")


class TestBlockSpeakHook:
    def _call(self, command):
        return json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}})

    def test_blocks_the_standing_speak_command(self):
        from utils.clClaudeStopHook import is_speak_command
        cmd = "python -c \"publish.single('jarvis/sys/speak', json.dumps({'text': 'hi'}))\""
        assert is_speak_command(self._call(cmd)) is True

    def test_allows_ordinary_commands(self):
        from utils.clClaudeStopHook import is_speak_command
        assert is_speak_command(self._call("git status")) is False

    def test_garbage_input_is_not_a_block(self):
        from utils.clClaudeStopHook import is_speak_command
        assert is_speak_command("not json") is False

    def test_script_exits_2_and_explains_when_blocking(self):
        import subprocess
        script = os.path.join(os.path.dirname(__file__), "..", "src", "utils", "clClaudeStopHook.py")
        result = subprocess.run(
            [sys.executable, script, "--block-speak"],
            input=self._call("publish.single('jarvis/sys/speak', x)"),
            capture_output=True, text=True,
        )
        assert result.returncode == 2
        assert "already reads your final answer" in result.stderr

    def test_script_exits_0_for_other_commands(self):
        import subprocess
        script = os.path.join(os.path.dirname(__file__), "..", "src", "utils", "clClaudeStopHook.py")
        result = subprocess.run(
            [sys.executable, script, "--block-speak"], input=self._call("ls"), capture_output=True, text=True
        )
        assert result.returncode == 0
