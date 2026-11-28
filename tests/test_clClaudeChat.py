"""The Claude chat service and its session wrapper, with a fake process (no claude, no MQTT)."""
import io
import json
import os
import sys
import threading
import time

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'src')))
import pytest
from clClaudeChat import ClaudeChatService, TOPIC_IN, TOPIC_OUT
from utils import clChatSession
from utils.clChatSession import ChatSession, build_args, clean_env


class FakeSession:
    """What ClaudeChatService needs of a session; records what it is told."""

    def __init__(self, on_event, on_exit, **options):
        self.on_event, self.on_exit, self.options = on_event, on_exit, options
        self.alive, self.sent, self.controls, self.answers = False, [], [], []

    def start(self): self.alive = True
    def stop(self): self.alive = False
    def send_user(self, text, images=None): self.sent.append((text, images))
    def control(self, subtype, **fields):
        self.controls.append((subtype, fields))
        return "REQ-" + subtype
    def interrupt(self): self.controls.append(("interrupt", {}))
    def set_mode(self, mode): self.controls.append(("set_permission_mode", {"mode": mode}))
    def set_model(self, model): self.controls.append(("set_model", {"model": model}))
    def respond_permission(self, rid, allow, tool_input=None, message="", updated_permissions=None):
        self.answers.append((rid, allow, tool_input, updated_permissions))


@pytest.fixture
def svc():
    sent, sessions = [], []

    def factory(on_event, on_exit, **options):
        s = FakeSession(on_event, on_exit, **options)
        sessions.append(s)
        return s

    service = ClaudeChatService(lambda topic, payload, retain=False: sent.append((topic, json.loads(payload))), factory, flush_s=0)
    service.sent, service.sessions = sent, sessions
    return service


def say(service, **msg):
    service.handle(TOPIC_IN, json.dumps(msg))
    service.flush()


def last_ops(service):
    return service.sent[-1][1]["ops"]


class TestAttach:
    def test_a_window_that_opens_gets_the_conversation_and_the_session_starts(self, svc):
        say(svc, kind="attach")
        assert len(svc.sessions) == 1 and svc.sessions[0].alive
        assert svc.sessions[0].controls[0][0] == "initialize"           # the slash commands, the models and the account are asked for at once
        ops = last_ops(svc)
        assert ops[0]["op"] == "reset" and ops[0]["items"] == [] and ops[1]["op"] == "info"

    def test_the_info_from_the_cli_reaches_the_window(self, svc):
        say(svc, kind="attach")
        svc.sessions[0].on_event({"type": "control_response", "response": {"subtype": "success", "request_id": "REQ-initialize", "response": {
            "commands": [{"name": "compact", "description": "d", "argumentHint": "[x]"}],
            "models": [{"value": "opus", "displayName": "Opus", "description": "best"}],
            "account": {"subscriptionType": "Claude Pro"}, "current_permission_mode": "default", "claude_code_version": "2.1"}}})
        svc.flush()
        info = next(o["info"] for o in last_ops(svc) if o["op"] == "info")
        assert info["commands"][0] == {"name": "compact", "description": "d", "hint": "[x]"} and info["models"][0]["name"] == "Opus"
        assert info["account"] == "Claude Pro"

    def test_a_second_attach_reuses_the_session_and_replays_what_happened(self, svc):
        say(svc, kind="attach")
        say(svc, kind="send", text="hi")
        say(svc, kind="attach")
        assert len(svc.sessions) == 1
        reset = last_ops(svc)[0]
        assert reset["op"] == "reset" and [i["text"] for i in reset["items"]] == ["hi"]


class TestSending:
    def test_a_message_is_shown_and_sent(self, svc):
        say(svc, kind="send", text="  hello  ")
        assert svc.sessions[0].sent == [("hello", [])]
        items = [o["item"] for o in svc.sent[-1][1]["ops"] if o["op"] == "upsert"]
        assert items[0]["kind"] == "user" and items[0]["text"] == "hello"

    def test_an_empty_message_is_not_sent(self, svc):
        say(svc, kind="send", text="   ")
        assert svc.sessions == []

    def test_images_go_along(self, svc):
        say(svc, kind="send", text="what is this", images=[{"media_type": "image/png", "data": "AAAA"}, {"nonsense": 1}])
        assert svc.sessions[0].sent == [("what is this", [{"media_type": "image/png", "data": "AAAA"}])]

    def test_clear_starts_a_fresh_conversation_and_a_fresh_session(self, svc):
        say(svc, kind="send", text="one")
        first = svc.sessions[0]
        say(svc, kind="send", text="/clear")
        assert not first.alive and len(svc.sessions) == 2 and svc.sessions[1].alive
        assert svc.transcript.items == []

    def test_the_answer_of_a_turn_is_handed_over_for_speaking(self, svc):
        heard = []
        svc.on_turn_end = lambda text, error, **kw: heard.append((text, error))
        say(svc, kind="send", text="q")
        s = svc.sessions[0]
        s.on_event({"type": "assistant", "message": {"id": "m", "content": [{"type": "text", "text": "the answer"}]}})
        s.on_event({"type": "result", "subtype": "success", "is_error": False})
        assert heard == [("the answer", False)]


class TestControls:
    def test_interrupt_reaches_the_session(self, svc):
        say(svc, kind="attach")
        say(svc, kind="interrupt")
        assert ("interrupt", {}) in svc.sessions[0].controls

    def test_a_permission_answer_goes_back_with_the_original_input(self, svc):
        say(svc, kind="attach")
        svc.sessions[0].on_event({"type": "control_request", "request_id": "R1", "request": {
            "subtype": "can_use_tool", "tool_name": "Write", "input": {"file_path": "a"}, "permission_suggestions": [{"type": "setMode", "mode": "acceptEdits"}]}})
        say(svc, kind="permission", request_id="R1", allow=True, always=True)
        assert svc.sessions[0].answers == [("R1", True, {"file_path": "a"}, [{"type": "setMode", "mode": "acceptEdits"}])]
        assert svc.transcript.items[0]["status"] == "allowed"

    def test_a_plain_allow_does_not_change_the_rules(self, svc):
        say(svc, kind="attach")
        svc.sessions[0].on_event({"type": "control_request", "request_id": "R1", "request": {
            "subtype": "can_use_tool", "tool_name": "Write", "input": {}, "permission_suggestions": [{"type": "setMode", "mode": "acceptEdits"}]}})
        say(svc, kind="permission", request_id="R1", allow=True)
        assert svc.sessions[0].answers[0][3] is None

    def test_a_denial_is_recorded(self, svc):
        say(svc, kind="attach")
        svc.sessions[0].on_event({"type": "control_request", "request_id": "R1", "request": {"subtype": "can_use_tool", "tool_name": "Bash", "input": {}}})
        say(svc, kind="permission", request_id="R1", allow=False)
        assert svc.sessions[0].answers[0][1] is False and svc.transcript.items[0]["status"] == "denied"

    def test_an_answer_for_a_request_nobody_asked_is_ignored(self, svc):
        say(svc, kind="attach")
        say(svc, kind="permission", request_id="nope", allow=True)
        assert svc.sessions[0].answers == []

    def test_the_mode_and_the_model_are_set_and_remembered_for_a_restart(self, svc):
        say(svc, kind="attach")
        say(svc, kind="set_mode", mode="plan")
        say(svc, kind="set_model", model="sonnet")
        say(svc, kind="set_mode", mode="not-a-mode")
        controls = svc.sessions[0].controls
        assert ("set_permission_mode", {"mode": "plan"}) in controls and ("set_model", {"model": "sonnet"}) in controls
        assert svc.transcript.status["mode"] == "plan" and svc.transcript.status["model"] == "sonnet"
        say(svc, kind="send", text="/clear")
        assert svc.sessions[-1].options == {"model": "sonnet", "mode": "plan"}


class TestSessionEnding:
    def test_a_session_that_dies_says_so_and_the_next_message_starts_another(self, svc):
        say(svc, kind="attach")
        svc.sessions[0].alive = False
        svc.sessions[0].on_exit(1)
        svc.flush()
        assert svc.transcript.items[-1]["kind"] == "notice" and svc.transcript.status["state"] == "ended"
        say(svc, kind="send", text="again")
        assert len(svc.sessions) == 2

    def test_the_end_of_a_replaced_session_is_not_an_error(self, svc):
        say(svc, kind="send", text="one")
        old = svc.sessions[0]
        say(svc, kind="send", text="/new")
        old.on_exit(0)
        assert all(i["kind"] != "notice" for i in svc.transcript.items)

    def test_events_of_a_replaced_session_are_ignored(self, svc):
        say(svc, kind="send", text="one")
        old = svc.sessions[0]
        say(svc, kind="send", text="/new")
        old.on_event({"type": "assistant", "message": {"id": "late", "content": [{"type": "text", "text": "stale"}]}})
        assert svc.transcript.items == []


class TestPublishing:
    def test_a_burst_of_streamed_text_goes_out_as_one_message_with_the_last_state(self):
        sent = []
        service = ClaudeChatService(lambda t, p, retain=False: sent.append(json.loads(p)), lambda *a, **k: FakeSession(*a, **k), flush_s=10)
        service._queue([{"op": "upsert", "item": {"id": "a", "text": "H"}}])
        service._queue([{"op": "upsert", "item": {"id": "a", "text": "He"}}, {"op": "upsert", "item": {"id": "b", "text": "x"}}])
        service.flush()
        assert len(sent) == 1 and sent[0]["ops"] == [{"op": "upsert", "item": {"id": "a", "text": "He"}}, {"op": "upsert", "item": {"id": "b", "text": "x"}}]


class _Silent:
    """A pipe that stays open and says nothing, until the process is ended."""

    def __init__(self):
        self.closed = threading.Event()

    def __iter__(self):
        self.closed.wait(5)
        return iter(())


class FakeProc:
    def __init__(self):
        self.stdin = io.StringIO()
        self.stdout = _Silent()
        self.stderr = _Silent()
        self.returncode = None
    def poll(self): return self.returncode
    def wait(self, timeout=None): return 0
    def terminate(self):
        self.returncode = 0
        for pipe in (self.stdout, self.stderr):
            if isinstance(pipe, _Silent):
                pipe.closed.set()


class TestSession:
    def test_the_command_line(self):
        args = build_args("claude", model="opus", mode="plan", continue_session=True)
        assert args[:2] == ["claude", "-p"] and "stream-json" in args and "--include-partial-messages" in args
        assert args[args.index("--permission-prompt-tool") + 1] == "stdio"
        assert args[args.index("--model") + 1] == "opus" and args[args.index("--permission-mode") + 1] == "plan" and "--continue" in args
        assert "--model" not in build_args("claude")

    def test_the_environment_is_the_bridges_own(self):
        env = clean_env({"PATH": "p", "CLAUDE_CODE_ENTRYPOINT": "x", "ELECTRON_RUN_AS_NODE": "1", "CLAUDE_CONFIG_DIR": "~/.claude"}, "C:/cfg")
        assert env == {"PATH": "p", "CLAUDE_CONFIG_DIR": "C:/cfg"}

    def test_what_we_send_is_one_json_line_each(self):
        proc = FakeProc()
        s = ChatSession(lambda e: None, lambda c: None, cwd=".", config_dir="c", spawn=lambda a, c, e: proc, binary="claude")
        s.start()
        s.send_user("hi", [{"media_type": "image/png", "data": "AAA"}])
        rid = s.control("initialize")
        s.set_mode("plan")
        s.respond_permission("R1", True, {"a": 1}, updated_permissions=[{"type": "setMode"}])
        s.respond_permission("R2", False, message="no")
        lines = [json.loads(l) for l in proc.stdin.getvalue().splitlines()]
        assert lines[0]["message"]["content"] == [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAA"}}, {"type": "text", "text": "hi"}]
        assert lines[1] == {"type": "control_request", "request_id": rid, "request": {"subtype": "initialize"}}
        assert lines[2]["request"] == {"subtype": "set_permission_mode", "mode": "plan"}
        assert lines[3]["response"]["response"] == {"behavior": "allow", "updatedInput": {"a": 1}, "updatedPermissions": [{"type": "setMode"}]}
        assert lines[4]["response"]["response"] == {"behavior": "deny", "message": "no"}

    def test_events_are_read_line_by_line_and_the_exit_is_reported_once(self):
        proc = FakeProc()
        proc.stdout = io.StringIO('{"type": "system"}\n\nnot json\n{"type": "result"}\n')
        events, exits, done = [], [], threading.Event()
        s = ChatSession(events.append, lambda c: (exits.append(c), done.set()), cwd=".", config_dir="c", spawn=lambda a, c, e: proc, binary="claude")
        s.start()
        assert done.wait(2)
        assert events == [{"type": "system"}, {"type": "result"}] and len(exits) == 1

    def test_sending_to_a_session_that_is_not_running_says_so(self):
        s = ChatSession(lambda e: None, lambda c: None, cwd=".", config_dir="c", spawn=lambda a, c, e: FakeProc(), binary="claude")
        with pytest.raises(RuntimeError):
            s.send_user("hi")


class TestVoice:
    """A question asked by voice is answered here, shown in the window, and always answered aloud; a typed message only when the Voice chip says all."""

    def ask(self, svc, **payload):
        svc.handle("jarvis/claude/question", json.dumps(payload))
        svc.flush()

    def test_a_question_from_the_daemon_is_sent_and_marked_as_spoken(self, svc):
        self.ask(svc, text="what time is it")
        assert svc.sessions[0].sent == [("what time is it", [])]
        assert svc.transcript.items[0]["voice"] is True

    def test_the_old_widgets_keys_and_resizes_on_that_topic_are_not_ours(self, svc):
        self.ask(svc, keys="abc")
        self.ask(svc, control_key="ENTER")
        self.ask(svc, cols=100, rows=30)
        self.ask(svc, text="   ")
        assert svc.sessions == []

    def answer(self, svc, text="It is **noon**. Want more?", error=False):
        s = svc.sessions[0]
        s.on_event({"type": "assistant", "message": {"id": "m", "content": [{"type": "text", "text": text}]}})
        s.on_event({"type": "result", "subtype": "error_during_execution" if error else "success", "is_error": error, "result": "boom"})
        return [m for t, m in svc.sent if t == "jarvis/sys/speak"]

    def test_a_voice_question_is_always_answered_aloud(self, svc):
        self.ask(svc, text="what time is it")
        assert self.answer(svc) == [{"text": "It is noon. Want more?", "claude_session": True, "request_reply": True}]

    def test_a_voice_question_is_answered_aloud_whatever_the_chip_says(self, svc):
        say(svc, kind="set_speak", mode="auto")
        self.ask(svc, text="what time is it")
        assert len(self.answer(svc)) == 1

    def test_a_typed_message_is_answered_in_silence_by_default(self, svc):
        say(svc, kind="send", text="what time is it")
        assert svc.transcript.status["speak"] == "auto"
        assert self.answer(svc) == []

    def test_all_reads_the_typed_ones_aloud_too(self, svc):
        say(svc, kind="set_speak", mode="all")
        say(svc, kind="send", text="what time is it")
        assert svc.transcript.status["speak"] == "all" and len(self.answer(svc)) == 1

    def test_the_old_form_of_the_message_still_works_and_nonsense_is_ignored(self, svc):
        say(svc, kind="set_speak", on=True)
        assert svc.transcript.status["speak"] == "all"
        say(svc, kind="set_speak", mode="off")
        assert svc.transcript.status["speak"] == "all"                    # there is no off: a voice question must be answered

    def test_a_failed_turn_is_not_read_aloud(self, svc):
        self.ask(svc, text="what time is it")
        assert self.answer(svc, "partial", error=True) == []

    def test_the_session_has_the_voice_prompt_and_the_speak_blocker(self, tmp_path):
        import clClaudeChat
        args = clClaudeChat.write_session_files(str(tmp_path))
        assert args[0] == "--settings" and args[2] == "--append-system-prompt-file"
        settings = json.loads(open(args[1], encoding="utf-8").read())
        assert settings["hooks"]["PreToolUse"][0]["hooks"][0]["args"][-1] == "--block-speak"
        assert "[say]" in open(args[3], encoding="utf-8").read()


class TestSpokenSummary:
    """Only a summary is read aloud: the [say] sentence, or the start of the last message, never the whole answer."""

    def turn(self, svc, text):
        svc.handle("jarvis/claude/question", json.dumps({"text": "q"}))
        s = svc.sessions[0]
        s.on_event({"type": "assistant", "message": {"id": "m", "content": [{"type": "text", "text": text}]}})
        s.on_event({"type": "result", "subtype": "success", "is_error": False})
        return [m for t, m in svc.sent if t == "jarvis/sys/speak"]

    def test_the_say_sentence_is_all_that_is_spoken(self, svc):
        spoken = self.turn(svc, "Here is a long explanation. " * 30 + "\n\n- a\n- b\n\n[say] I fixed the bug and the tests pass.")
        assert [m["text"] for m in spoken] == ["I fixed the bug and the tests pass."]

    def test_a_say_sentence_that_asks_reopens_the_microphone(self, svc):
        spoken = self.turn(svc, "Details.\n[say] Want me to retrain the models?")
        assert spoken[0]["request_reply"] is True

    def test_without_one_only_the_start_of_the_last_message_is_spoken(self, svc):
        spoken = self.turn(svc, ("Sentence number one is here. " * 40).strip())
        assert len(spoken) == 1 and len(spoken[0]["text"]) <= 180 and spoken[0]["text"].endswith(".")

    def test_a_say_sentence_is_not_a_place_for_code_or_links(self, svc):
        spoken = self.turn(svc, "x\n[say] See `config/intents.json` at https://example.com for **details**.")
        assert spoken[0]["text"] == "See config/intents.json at for details."

    def test_the_summary_helpers(self):
        from utils.clClaudeSpeech import find_say, hide_say, short_spoken
        assert find_say("a\n[say] one\nb\n[say]   two  ") == "two" and find_say("nothing") is None and find_say("[say]   ") is None
        assert hide_say("text\n[say] spoken") == "text" and hide_say("text\n[sa") == "text" and hide_say("a [say] inline stays") == "a [say] inline stays"
        assert short_spoken("Short one.") == "Short one."
