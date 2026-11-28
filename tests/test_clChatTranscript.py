"""The Claude chat's transcript: events recorded from the live CLI (headless stream-json mode, 2026-11-28) turned into items for the dashboard."""
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'src')))
from utils.clChatTranscript import ChatTranscript, summarize_tool


def stream(kind, **fields):
    return {"type": "stream_event", "event": {"type": kind, **fields}}


def feed_all(t, events):
    ops = []
    for e in events:
        ops += t.feed(e)
    return ops


TEXT_TURN = [
    {"type": "system", "subtype": "init", "model": "claude-opus-5-5", "permissionMode": "default", "session_id": "S1"},
    {"type": "system", "subtype": "status", "status": "requesting"},
    stream("message_start", message={"id": "m1"}),
    stream("content_block_start", index=0, content_block={"type": "text", "text": ""}),
    stream("content_block_delta", index=0, delta={"type": "text_delta", "text": "Hel"}),
    stream("content_block_delta", index=0, delta={"type": "text_delta", "text": "lo"}),
    {"type": "assistant", "message": {"id": "m1", "content": [{"type": "text", "text": "Hello"}]}},
    stream("content_block_stop", index=0),
    {"type": "result", "subtype": "success", "is_error": False, "total_cost_usd": 0.1, "session_id": "S1"},
]


class TestTextTurn:
    def test_streamed_text_grows_in_one_item_and_ends_up_whole(self):
        t = ChatTranscript()
        feed_all(t, TEXT_TURN)
        assert [(i["kind"], i["text"], i["streaming"]) for i in t.items] == [("assistant", "Hello", False)]

    def test_the_status_follows_the_turn(self):
        t = ChatTranscript()
        feed_all(t, TEXT_TURN[:2])
        assert t.status["state"] == "busy" and t.status["model"] == "claude-opus-5-5" and t.status["mode"] == "default"
        feed_all(t, TEXT_TURN[2:])
        assert t.status["state"] == "idle" and t.status["cost"] == 0.1

    def test_the_turn_end_carries_what_was_said_for_speaking_it(self):
        t = ChatTranscript()
        ops = feed_all(t, TEXT_TURN)
        assert [o for o in ops if o["op"] == "turn_end"] == [{"op": "turn_end", "text": "Hello", "say": None, "last": "Hello", "voice": False, "error": False}]

    def test_a_message_sent_from_the_window_is_an_item_and_makes_it_busy(self):
        t = ChatTranscript()
        ops = t.add_user("hi")
        assert t.items[0]["kind"] == "user" and t.items[0]["text"] == "hi" and t.status["state"] == "busy"
        assert ops[0]["op"] == "upsert"

    def test_without_streamed_pieces_the_whole_message_still_shows(self):
        t = ChatTranscript()
        feed_all(t, [{"type": "assistant", "message": {"id": "m9", "content": [{"type": "text", "text": "whole"}]}}])
        assert [(i["kind"], i["text"]) for i in t.items] == [("assistant", "whole")]


class TestTools:
    CALL = [
        stream("message_start", message={"id": "m2"}),
        stream("content_block_start", index=0, content_block={"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {}}),
        {"type": "assistant", "message": {"id": "m2", "content": [{"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {"command": "echo hi\nsecond", "description": "d"}}]}},
        {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": "hi", "is_error": False}]}},
    ]

    def test_a_tool_call_shows_what_it_runs_and_then_what_it_printed(self):
        t = ChatTranscript()
        feed_all(t, self.CALL[:2])
        assert t.items[0]["status"] == "running" and t.items[0]["name"] == "Bash"
        feed_all(t, self.CALL[2:])
        tool = t.items[0]
        assert tool["summary"] == "echo hi" and tool["status"] == "done" and tool["result"] == "hi" and len(t.items) == 1

    def test_a_failed_tool_is_marked(self):
        t = ChatTranscript()
        feed_all(t, self.CALL[:3])
        t.feed({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": [{"type": "text", "text": "nope"}], "is_error": True}]}})
        assert t.items[0]["status"] == "error" and t.items[0]["result"] == "nope"

    def test_a_tool_still_running_when_the_turn_ends_is_closed(self):
        t = ChatTranscript()
        feed_all(t, self.CALL[:3])
        t.feed({"type": "result", "subtype": "success", "is_error": False})
        assert t.items[0]["status"] == "done"

    def test_summaries(self):
        assert summarize_tool("Write", {"file_path": "a.txt", "content": "x"}) == "a.txt"
        assert summarize_tool("Grep", {"pattern": "foo", "path": "src"}) == "src" or summarize_tool("Grep", {"pattern": "foo"}) == "foo"
        assert summarize_tool("X", "not a dict") == ""


class TestPermissions:
    REQ = {"type": "control_request", "request_id": "R1", "request": {"subtype": "can_use_tool", "tool_name": "Write", "display_name": "Write",
           "input": {"file_path": "p.txt", "content": "hi"}, "description": "p.txt", "tool_use_id": "toolu_2",
           "permission_suggestions": [{"type": "setMode", "mode": "acceptEdits", "destination": "session"}]}}

    def test_a_permission_request_becomes_a_pending_item(self):
        t = ChatTranscript()
        t.feed(self.REQ)
        item = t.items[0]
        assert item["kind"] == "permission" and item["status"] == "pending" and item["request_id"] == "R1"
        assert item["summary"] == "p.txt" and item["suggestions"][0]["mode"] == "acceptEdits"

    def test_answering_it_updates_the_same_item(self):
        t = ChatTranscript()
        t.feed(self.REQ)
        t.permission_answered("R1", True)
        assert t.items[0]["status"] == "allowed" and len(t.items) == 1
        t.permission_answered("R1", False)
        assert t.items[0]["status"] == "denied"

    def test_other_control_requests_are_not_shown(self):
        assert ChatTranscript().feed({"type": "control_request", "request_id": "x", "request": {"subtype": "something_else"}}) == []


class TestOtherEvents:
    def test_an_interrupted_turn_says_so(self):
        t = ChatTranscript()
        t.feed({"type": "user", "message": {"content": [{"type": "text", "text": "[Request interrupted by user]"}]}})
        assert t.items[0]["kind"] == "notice" and t.items[0]["text"] == "Interrupted"

    def test_a_failed_turn_says_why(self):
        t = ChatTranscript()
        t.feed({"type": "result", "subtype": "error_during_execution", "is_error": True, "result": "boom"})
        assert t.items[0]["kind"] == "notice" and t.items[0]["level"] == "error" and t.items[0]["text"] == "boom"

    def test_the_limits_are_the_accounts_not_the_tabs(self):
        t = ChatTranscript()
        assert t.feed({"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {"five_hour": {"utilization": 0.32}}}}) == [] and "rate" not in t.status

    def test_the_mode_changes_follow_the_cli(self):
        t = ChatTranscript()
        t.feed({"type": "system", "subtype": "status", "status": None, "permissionMode": "plan"})
        assert t.status["mode"] == "plan"

    def test_unknown_events_are_ignored(self):
        assert ChatTranscript().feed({"type": "never_heard_of_it"}) == []

    def test_clearing_starts_a_new_conversation(self):
        t = ChatTranscript()
        feed_all(t, TEXT_TURN)
        ops = t.clear()
        assert t.items == [] and ops[0]["op"] == "reset"


class TestSaySentence:
    """The chat ends its answers with "[say] <one sentence>": that sentence is what is read aloud, and it is not shown."""

    def test_the_say_line_is_taken_out_of_the_text_and_kept_for_speaking(self):
        t = ChatTranscript()
        ops = feed_all(t, [{"type": "assistant", "message": {"id": "m", "content": [{"type": "text", "text": "I changed the file.\n\n- one\n- two\n\n[say] I changed the file and the tests pass."}]}},
                           {"type": "result", "subtype": "success", "is_error": False}])
        assert t.items[0]["text"] == "I changed the file.\n\n- one\n- two"
        end = [o for o in ops if o["op"] == "turn_end"][0]
        assert end["say"] == "I changed the file and the tests pass." and end["text"].startswith("I changed the file.")

    def test_while_it_streams_the_line_never_shows_not_even_half_of_it(self):
        t = ChatTranscript()
        t.feed(stream("message_start", message={"id": "m"}))
        t.feed(stream("content_block_start", index=0, content_block={"type": "text", "text": ""}))
        shown = []
        for piece in ("Done.", "\n\n[", "sa", "y] All ", "good."):
            t.feed(stream("content_block_delta", index=0, delta={"type": "text_delta", "text": piece}))
            shown.append(t.items[0]["text"])
        assert shown == ["Done.", "Done.", "Done.", "Done.", "Done."]

    def test_a_block_that_is_only_the_say_line_is_empty_on_the_page(self):
        t = ChatTranscript()
        feed_all(t, [{"type": "assistant", "message": {"id": "m", "content": [{"type": "text", "text": "[say] Finished."}]}}, {"type": "result", "subtype": "success", "is_error": False}])
        assert t.items[0]["text"] == "" and t.say == "Finished."

    def test_the_next_turn_starts_without_the_old_sentence(self):
        t = ChatTranscript()
        feed_all(t, [{"type": "assistant", "message": {"id": "m", "content": [{"type": "text", "text": "x\n[say] old"}]}}])
        t.add_user("again")
        assert t.say is None and t.last_block == ""


def test_the_cost_is_what_the_process_has_spent_not_the_sum_of_its_running_totals():
    t = ChatTranscript()
    for total in (0.20, 0.27, 0.30):                              # the CLI's total_cost_usd counts every turn so far
        t.feed({"type": "result", "subtype": "success", "total_cost_usd": total})
    assert t.status["cost"] == 0.30
    t.new_process()                                               # a resumed conversation: the new process counts from zero again
    t.feed({"type": "result", "subtype": "success", "total_cost_usd": 0.05})
    assert t.status["cost"] == 0.35
