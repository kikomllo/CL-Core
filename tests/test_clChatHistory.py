"""Reading a conversation back from the CLI's own transcript (utils/clChatHistory.py)."""
import json
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'src')))
from utils import clChatHistory as H
from utils.clChatTranscript import ChatTranscript


def user(text):
    return {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": text}]}}


def assistant(i, text):
    return {"type": "assistant", "message": {"id": f"m{i}", "content": [{"type": "text", "text": text}]}}


def test_a_tool_without_a_result_is_not_left_running():
    t = H.fill(ChatTranscript(), [user("go"), {"type": "assistant", "message": {"id": "m", "content": [{"type": "tool_use", "id": "t", "name": "Bash", "input": {"command": "x"}}]}}])
    assert t.items[-1]["status"] == "done" and t.status["state"] == "idle"


def test_side_chains_and_compaction_summaries_are_not_messages():
    t = H.fill(ChatTranscript(), [user("real"), {**user("agent talk"), "isSidechain": True}, {**user("summary"), "isCompactSummary": True}, assistant(1, "ok")])
    assert [i["text"] for i in t.items] == ["real", "ok"]


def test_slash_commands_and_interrupts_are_not_messages():
    t = H.fill(ChatTranscript(), [user("<command-name>/clear</command-name>"), user("[Request interrupted by user]"), user("hello")])
    assert [i["text"] for i in t.items if i["kind"] == "user"] == ["hello"]


def test_a_long_conversation_shows_its_latest_part_and_says_so():
    records = [r for i in range(H.MAX_ITEMS) for r in (user(f"q{i}"), assistant(i, f"a{i}"))]
    t = H.fill(ChatTranscript(), records)
    assert len(t.items) == H.MAX_ITEMS + 1 and t.items[0]["kind"] == "notice" and t.items[-1]["text"] == f"a{H.MAX_ITEMS - 1}"
    assert H.MAX_ITEMS in [len(t.items) - 1]


def test_a_half_written_last_line_is_skipped(tmp_path):
    path = tmp_path / "projects" / "p" / "abc-1.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(user("hi")) + "\n" + '{"type": "assi', encoding="utf-8")
    assert [i["text"] for i in H.load(str(tmp_path), "abc-1").items] == ["hi"]


def test_an_unknown_or_unsafe_id_finds_nothing(tmp_path):
    assert H.load(str(tmp_path), "nope") is None and H.find_transcript(str(tmp_path), "../x") is None and H.find_transcript(str(tmp_path), None) is None
