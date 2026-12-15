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
        assert ops[0]["op"] == "reset" and ops[0]["sid"] == "s1" and ops[0]["items"] == []
        assert [o["op"] for o in ops[1:]] == ["sessions", "info", "limits"] and ops[1]["list"] == [{"id": "s1", "title": "New session"}] and ops[1]["selected"] == "s1"
        assert ops[0]["status"]["speak"] == "auto"

    def test_the_info_from_the_cli_reaches_the_window(self, svc):
        say(svc, kind="attach")
        svc.sessions[0].on_event({"type": "control_response", "response": {"subtype": "success", "request_id": "REQ-initialize", "response": {
            "commands": [{"name": "compact", "description": "d", "argumentHint": "[x]"}],
            "models": [{"value": "opus", "displayName": "Opus", "description": "best"}],
            "account": {"subscriptionType": "Claude Pro"}, "current_permission_mode": "default", "claude_code_version": "2.1"}}})
        svc.flush()
        info = [o["info"] for t, m in svc.sent if t == "jarvis/claude/chat/out" for o in m["ops"] if o["op"] == "info"][-1]          # (the flush timer may have split the burst)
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


class TestIdleSuspension:
    """A tab that has been idle for a while gives its claude process (130-165 MB) back and carries on with --resume on the next message."""

    def later(self, svc, seconds=601):
        return time.monotonic() + seconds

    def test_an_idle_session_is_ended_after_the_delay_and_nothing_is_shown(self, svc):
        say(svc, kind="send", text="hi")
        s = svc.sessions[0]
        s.on_event({"type": "result", "subtype": "success", "is_error": False})              # the turn is over: idle
        svc.flush()
        sent_before = len(svc.sent)
        assert svc.suspend_idle(now=self.later(svc)) == ["s1"]
        assert not s.alive and svc.convs["s1"].session is None
        svc.flush()
        assert len(svc.sent) == sent_before                                                  # no "session ended" notice
        assert [i["text"] for i in svc.transcript.items if i["kind"] == "user"] == ["hi"]    # the conversation stays in the tab

    def test_it_is_not_ended_before_the_delay(self, svc):
        say(svc, kind="send", text="hi")
        svc.sessions[0].on_event({"type": "result", "subtype": "success", "is_error": False})
        assert svc.suspend_idle(now=time.monotonic() + 599) == [] and svc.sessions[0].alive

    def test_a_session_in_the_middle_of_a_turn_is_never_ended(self, svc):
        say(svc, kind="send", text="long job")                                                # busy: no result yet
        assert svc.suspend_idle(now=self.later(svc, 99999)) == [] and svc.sessions[0].alive

    def test_a_pending_permission_keeps_the_session(self, svc):
        say(svc, kind="send", text="run it")
        svc.sessions[0].on_event({"type": "control_request", "request_id": "r1", "request": {"subtype": "can_use_tool", "tool_name": "Bash", "input": {"command": "ls"}}})
        assert svc.suspend_idle(now=self.later(svc, 99999)) == []

    def test_the_next_message_starts_a_new_process_that_resumes_the_conversation(self, svc):
        say(svc, kind="send", text="one")
        svc.sessions[0].on_event({"type": "system", "subtype": "init", "session_id": "cli-1", "model": "m", "permissionMode": "default"})
        svc.sessions[0].on_event({"type": "result", "subtype": "success", "is_error": False})
        svc.suspend_idle(now=self.later(svc))
        say(svc, kind="send", text="two")
        assert len(svc.sessions) == 2 and svc.sessions[1].alive
        assert svc.sessions[1].options["resume"] == "cli-1" and svc.sessions[1].sent == [("two", [])]

    def test_activity_restarts_the_clock(self, svc):
        say(svc, kind="send", text="hi")
        s = svc.sessions[0]
        s.on_event({"type": "result", "subtype": "success", "is_error": False})
        svc.convs["s1"].last_active = time.monotonic() - 700
        s.on_event({"type": "assistant", "message": {"id": "m2", "content": [{"type": "text", "text": "still here"}]}})      # an event from Claude counts as activity
        assert svc.suspend_idle() == []

    def test_only_the_idle_tab_is_ended(self, svc):
        say(svc, kind="send", sid="s1", text="a")
        new(svc)
        say(svc, kind="send", sid="s2", text="b")
        svc.sessions[0].on_event({"type": "result", "subtype": "success", "is_error": False})
        assert svc.suspend_idle(now=self.later(svc)) == ["s1"] and svc.sessions[1].alive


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
        conv = service._conv(None)
        service._queue(conv, [{"op": "upsert", "item": {"id": "a", "text": "H"}}])
        service._queue(conv, [{"op": "upsert", "item": {"id": "a", "text": "He"}}, {"op": "upsert", "item": {"id": "b", "text": "x"}}])
        service.flush()
        assert len(sent) == 1 and sent[0]["ops"] == [{"op": "upsert", "sid": "s1", "item": {"id": "a", "text": "He"}}, {"op": "upsert", "sid": "s1", "item": {"id": "b", "text": "x"}}]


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


class TestBackgroundStart:
    """Creating the claude process takes 2-3.5 s on Windows (the 300 MB exe is scanned at every launch): it must not hold up the caller."""

    def slow_spawn(self, proc, gate, started):
        def spawn(args, cwd, env):
            started.set()
            assert gate.wait(5)
            return proc
        return spawn

    def make(self, proc=None, **kw):
        gate, started, exits = threading.Event(), threading.Event(), []
        proc = proc or FakeProc()
        s = ChatSession(lambda e: None, exits.append, cwd=".", config_dir="c", spawn=self.slow_spawn(proc, gate, started), binary="claude", background_start=True, **kw)
        return s, proc, gate, started, exits

    def test_start_returns_at_once_and_what_was_sent_meanwhile_goes_out_in_order(self):
        s, proc, gate, started, _ = self.make()
        t = time.time()
        s.start()
        assert time.time() - t < 1 and s.alive                      # not blocked by the slow spawn, and already counted as running
        assert started.wait(2)
        rid = s.control("initialize")
        s.send_user("hello")
        assert proc.stdin.getvalue() == ""                          # nothing could be written yet
        gate.set()
        deadline = time.time() + 3
        while len(proc.stdin.getvalue().splitlines()) < 2 and time.time() < deadline:
            time.sleep(0.01)
        lines = [json.loads(l) for l in proc.stdin.getvalue().splitlines()]
        assert lines[0]["request_id"] == rid and lines[1]["message"]["content"][-1]["text"] == "hello"
        s.send_user("later")                                        # and afterwards it is written directly
        assert json.loads(proc.stdin.getvalue().splitlines()[-1])["message"]["content"][-1]["text"] == "later"

    def test_a_second_start_while_launching_does_not_create_another_process(self):
        calls = []
        gate = threading.Event()

        def spawn(a, c, e):
            calls.append(1)
            gate.wait(5)
            return FakeProc()
        s = ChatSession(lambda e: None, lambda c: None, cwd=".", config_dir="c", spawn=spawn, binary="claude", background_start=True)
        s.start(); s.start()
        gate.set()
        time.sleep(0.2)
        assert len(calls) == 1

    def test_a_stop_while_launching_ends_the_process_once_it_exists(self):
        proc = FakeProc()
        s, proc, gate, started, exits = self.make(proc)
        s.start()
        assert started.wait(2)
        s.stop()
        gate.set()
        time.sleep(0.2)
        assert proc.returncode == 0 and exits == [] and not s.alive

    def test_a_spawn_that_fails_is_reported_as_an_exit(self):
        exits, done = [], threading.Event()

        def spawn(a, c, e):
            raise OSError("blocked")
        s = ChatSession(lambda e: None, lambda c: (exits.append(c), done.set()), cwd=".", config_dir="c", spawn=spawn, binary="claude", background_start=True)
        s.start()
        assert done.wait(2) and exits == [None] and not s.alive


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
        prompt = open(args[3], encoding="utf-8").read()
        assert "[say]" in prompt and "ALWAYS IN ENGLISH" in prompt and "Portuguese" in prompt      # the voice only speaks English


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


def new(svc, nonce="n1"):
    say(svc, kind="new", nonce=nonce)
    return svc.order[-1]


class TestSessions:
    """Several conversations at once: each has its own process, transcript, model and mode, and keeps working while another is on screen."""

    def test_a_new_session_is_empty_and_announced_with_the_nonce_it_was_asked_with(self, svc):
        sid = new(svc, "mine")
        ops = [o for m in svc.sent for o in m[1]["ops"]]
        assert sid == "s2" and svc.order == ["s1", "s2"]
        assert {"op": "sessions", "list": [{"id": "s1", "title": "New session"}, {"id": "s2", "title": "New session"}], "recent": [], "created": "s2", "nonce": "mine"} in ops
        assert any(o["op"] == "reset" and o["sid"] == "s2" and o["items"] == [] for o in ops)
        assert svc.sessions == []                                          # no process until something is said in it

    def test_each_session_has_its_own_process_and_conversation(self, svc):
        say(svc, kind="send", sid="s1", text="one")
        s2 = new(svc)
        say(svc, kind="send", sid=s2, text="two")
        assert len(svc.sessions) == 2 and svc.sessions[0].sent == [("one", [])] and svc.sessions[1].sent == [("two", [])]
        assert [i["text"] for i in svc.convs["s1"].transcript.items] == ["one"] and [i["text"] for i in svc.convs["s2"].transcript.items] == ["two"]

    def test_the_ops_of_a_session_carry_its_id(self, svc):
        s2 = new(svc)
        say(svc, kind="send", sid=s2, text="hello")
        ops = [o for m in svc.sent for o in m[1]["ops"] if o["op"] == "upsert"]
        assert ops and all(o["sid"] == s2 for o in ops)

    def test_a_session_keeps_working_in_the_background(self, svc):
        say(svc, kind="send", sid="s1", text="long task")
        s2 = new(svc)
        say(svc, kind="select", sid=s2)
        svc.sessions[0].on_event({"type": "assistant", "message": {"id": "m", "content": [{"type": "text", "text": "still going"}]}})
        svc.flush()
        assert [i["text"] for i in svc.convs["s1"].transcript.items if i["kind"] == "assistant"] == ["still going"]
        ups = [o for m in svc.sent for o in m[1]["ops"] if o["op"] == "upsert" and o["item"]["kind"] == "assistant"]
        assert ups[-1]["sid"] == "s1"

    def test_a_session_is_named_after_its_first_message(self, svc):
        say(svc, kind="send", text="Add a rewind voice command to the Spotify module")
        assert svc.convs["s1"].title == "Add a rewind voice comman…"
        say(svc, kind="send", text="and a second message")
        assert svc.convs["s1"].title == "Add a rewind voice comman…"          # only the first one names it
        say(svc, kind="rename", sid="s1", title="Spotify rewind")
        assert svc.convs["s1"].title == "Spotify rewind"
        say(svc, kind="rename", sid="s1", title="   ")
        assert svc.convs["s1"].title == "Spotify rewind"

    def test_a_voice_question_goes_to_the_session_that_was_last_selected(self, svc):
        s2 = new(svc)
        say(svc, kind="select", sid=s2)
        svc.handle("jarvis/claude/question", json.dumps({"text": "what time is it"}))
        assert [i["text"] for i in svc.convs[s2].transcript.items] == ["what time is it"] and svc.convs["s1"].transcript.items == []

    def test_a_message_without_an_id_goes_to_the_selected_session(self, svc):
        s2 = new(svc)
        say(svc, kind="select", sid=s2)
        say(svc, kind="send", text="hi")
        assert svc.convs[s2].transcript.items and not svc.convs["s1"].transcript.items

    def test_closing_a_session_stops_its_process_and_selects_a_neighbour(self, svc):
        say(svc, kind="send", sid="s1", text="a")
        s2 = new(svc)
        say(svc, kind="send", sid=s2, text="b")
        say(svc, kind="select", sid="s1")
        say(svc, kind="close", sid="s1")
        assert not svc.sessions[0].alive and svc.order == [s2] and svc.selected == s2
        ops = [o for m in svc.sent for o in m[1]["ops"]]
        assert any(o["op"] == "sessions" and o.get("closed") == "s1" for o in ops)

    def test_closing_the_last_session_opens_an_empty_one(self, svc):
        say(svc, kind="close", sid="s1")
        assert len(svc.order) == 1 and svc.order[0] != "s1" and svc.selected == svc.order[0]

    def test_the_end_of_a_closed_sessions_process_is_not_an_error_anywhere(self, svc):
        say(svc, kind="send", sid="s1", text="a")
        s2 = new(svc)
        old = svc.sessions[0]
        say(svc, kind="close", sid="s1")
        old.on_exit(0)
        assert all(i["kind"] != "notice" for i in svc.convs[s2].transcript.items)

    def test_clear_starts_only_that_session_over(self, svc):
        say(svc, kind="send", sid="s1", text="keep me")
        s2 = new(svc)
        say(svc, kind="send", sid=s2, text="one")
        say(svc, kind="send", sid=s2, text="/clear")
        assert svc.convs["s1"].transcript.items and svc.convs[s2].transcript.items == []
        assert svc.sessions[0].alive and not svc.sessions[1].alive and len(svc.sessions) == 3

    def test_permissions_and_interrupts_reach_the_right_process(self, svc):
        say(svc, kind="send", sid="s1", text="a")
        s2 = new(svc)
        say(svc, kind="send", sid=s2, text="b")
        svc.sessions[1].on_event({"type": "control_request", "request_id": "R9", "request": {"subtype": "can_use_tool", "tool_name": "Bash", "input": {"command": "ls"}}})
        say(svc, kind="permission", sid=s2, request_id="R9", allow=True)
        assert svc.sessions[1].answers and not svc.sessions[0].answers
        say(svc, kind="interrupt", sid="s1")
        assert ("interrupt", {}) in svc.sessions[0].controls and ("interrupt", {}) not in svc.sessions[1].controls

    def test_the_model_and_mode_are_per_session_and_the_last_choice_starts_the_next_one(self, svc):
        say(svc, kind="set_model", sid="s1", model="sonnet")
        say(svc, kind="set_mode", sid="s1", mode="plan")
        s2 = new(svc)
        assert svc.convs[s2].model == "sonnet" and svc.convs[s2].mode == "plan"
        say(svc, kind="set_mode", sid=s2, mode="acceptEdits")
        assert svc.convs["s1"].mode == "plan" and svc.convs[s2].mode == "acceptEdits"

    def test_the_commands_and_models_are_asked_for_once_not_by_every_session(self, svc):
        say(svc, kind="attach")
        s2 = new(svc)
        say(svc, kind="send", sid=s2, text="hi")
        asked = [c for s in svc.sessions for c in s.controls if c[0] == "initialize"]
        assert len(asked) == 1

    def test_a_window_that_opens_later_gets_every_session(self, svc):
        say(svc, kind="send", sid="s1", text="first")
        s2 = new(svc)
        say(svc, kind="send", sid=s2, text="second")
        say(svc, kind="attach")
        ops = last_ops(svc)
        resets = {o["sid"]: [i["text"] for i in o["items"]] for o in ops if o["op"] == "reset"}
        assert resets == {"s1": ["first"], s2: ["second"]} and ops[2]["op"] == "sessions"

    def test_a_dead_process_in_one_session_does_not_touch_the_others(self, svc):
        say(svc, kind="send", sid="s1", text="a")
        s2 = new(svc)
        say(svc, kind="send", sid=s2, text="b")
        svc.sessions[0].alive = False
        svc.sessions[0].on_exit(1)
        assert svc.convs["s1"].transcript.status["state"] == "ended" and svc.convs[s2].transcript.status["state"] == "busy"

    def test_a_new_session_starts_with_the_model_and_mode_in_use_and_shows_them(self, svc):
        say(svc, kind="send", sid="s1", text="hi")
        svc.sessions[0].on_event({"type": "system", "subtype": "init", "model": "claude-sonnet-5-5", "session_id": "x"})
        svc.sessions[0].on_event({"type": "control_response", "response": {"subtype": "success", "request_id": "REQ-initialize", "response": {"current_permission_mode": "default"}}})
        s2 = new(svc)
        status = svc.convs[s2].transcript.status
        assert status["model"] == "claude-sonnet-5-5" and status["mode"] == "default"
        assert svc.convs[s2].model == "claude-sonnet-5-5"


# ---- the sessions survive a restart ----
def write_transcript(config_dir, cli_id, records):
    folder = os.path.join(config_dir, "projects", "C--proj")
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, f"{cli_id}.jsonl"), "w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r) + "\n")


CONVERSATION = [
    {"type": "mode", "mode": "default", "sessionId": "x"},
    {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": "list the modules"}]}},
    {"type": "assistant", "message": {"id": "m1", "content": [{"type": "text", "text": "Reading.\n\n[say] Looking."}]}},
    {"type": "assistant", "message": {"id": "m1", "content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}]}},
    {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "a\nb"}]}},
    {"type": "user", "isMeta": True, "message": {"role": "user", "content": "<local-command-caveat>x</local-command-caveat>"}},
    {"type": "assistant", "message": {"id": "m2", "content": [{"type": "text", "text": "There are two."}]}},
    {"type": "cost-state", "totalCostUSD": 0.25},
]


class Restart:
    """A service on a state file and a config dir that outlive it, as on disk."""

    def __init__(self, tmp_path):
        self.state, self.config = str(tmp_path / "sessions.json"), str(tmp_path / "config")
        self.sent, self.sessions = [], []

    def start(self):
        def factory(on_event, on_exit, **options):
            s = FakeSession(on_event, on_exit, **options)
            self.sessions.append(s)
            return s
        return ClaudeChatService(lambda topic, payload, retain=False: self.sent.append((topic, json.loads(payload))), factory, flush_s=0, state_path=self.state, config_dir=self.config)


@pytest.fixture
def restart(tmp_path):
    return Restart(tmp_path)


def learn(svc, sid, cli_id):
    """The CLI says which of its sessions this conversation is (its init event)."""
    svc.convs[sid].session.on_event({"type": "system", "subtype": "init", "session_id": cli_id, "model": "claude-sonnet-5-5", "permissionMode": "default"})


class TestRestart:
    def test_a_conversation_comes_back_with_its_history_and_is_resumed(self, restart):
        write_transcript(restart.config, "cli-1", CONVERSATION)
        first = restart.start()
        say(first, kind="send", sid="s1", text="list the modules")
        learn(first, "s1", "cli-1")
        again = restart.start()
        assert again.order == ["s1"] and again.convs["s1"].title == "list the modules" and again.convs["s1"].cli_session == "cli-1"
        kinds = [(i["kind"], i.get("text") or i.get("summary")) for i in again.convs["s1"].transcript.items]
        assert kinds == [("user", "list the modules"), ("assistant", "Reading."), ("tool", "ls"), ("assistant", "There are two.")]
        tool = again.convs["s1"].transcript.items[2]
        assert tool["status"] == "done" and tool["result"] == "a\nb"
        say(again, kind="attach")
        assert restart.sessions[-1].options["resume"] == "cli-1"               # Claude remembers it too

    def test_the_voice_marker_and_local_command_noise_are_not_shown(self, restart):
        write_transcript(restart.config, "cli-1", CONVERSATION)
        first = restart.start()
        say(first, kind="send", sid="s1", text="x")
        learn(first, "s1", "cli-1")
        shown = " ".join(str(i.get("text")) for i in restart.start().convs["s1"].transcript.items)
        assert "[say]" not in shown and "local-command" not in shown

    def test_every_tab_keeps_its_model_edit_setting_and_voice_flag(self, restart):
        write_transcript(restart.config, "cli-1", CONVERSATION)
        write_transcript(restart.config, "cli-2", CONVERSATION[:3])
        first = restart.start()
        say(first, kind="send", sid="s1", text="a")
        learn(first, "s1", "cli-1")
        say(first, kind="set_model", sid="s1", model="opus")
        say(first, kind="set_mode", sid="s1", mode="plan")
        say(first, kind="set_speak", sid="s1", mode="all")
        say(first, kind="new", nonce="n")
        say(first, kind="send", sid="s2", text="b")
        learn(first, "s2", "cli-2")
        say(first, kind="set_model", sid="s2", model="haiku")
        say(first, kind="set_mode", sid="s2", mode="acceptEdits")
        say(first, kind="set_speak", sid="s2", mode="auto")
        again = restart.start()
        got = {s: (again.convs[s].model, again.convs[s].mode, again.convs[s].speak) for s in again.order}
        assert got == {"s1": ("opus", "plan", "all"), "s2": ("haiku", "acceptEdits", "auto")}
        status = again.convs["s1"].transcript.status
        assert (status["model"], status["mode"], status["speak"]) == ("opus", "plan", "all")              # and the window is shown them
        say(again, kind="select", sid="s1")
        say(again, kind="send", sid="s1", text="more")
        assert restart.sessions[-1].options["model"] == "opus" and restart.sessions[-1].options["mode"] == "plan"

    def test_an_empty_tab_is_kept_too_with_its_settings(self, restart):
        first = restart.start()
        say(first, kind="set_speak", sid="s1", mode="all")
        say(first, kind="new", nonce="n")
        again = restart.start()
        assert again.order == ["s1", "s2"] and again.convs["s1"].speak == "all" and again.convs["s1"].cli_session is None

    def test_the_voice_setting_is_per_tab_and_decides_whether_a_typed_answer_is_spoken(self, restart):
        svc = restart.start()
        say(svc, kind="set_speak", sid="s1", mode="all")
        s2 = new(svc)
        svc.convs[s2].speak = "auto"
        for sid, spoken in (("s1", 1), (s2, 0)):
            say(svc, kind="send", sid=sid, text="hi")
            session = svc.convs[sid].session
            session.on_event({"type": "assistant", "message": {"id": "m" + sid, "content": [{"type": "text", "text": "ok"}]}})
            session.on_event({"type": "result", "subtype": "success"})
        said = [m for t, m in restart.sent if t == "jarvis/sys/speak"]
        assert len(said) == 1

    def test_the_selected_tab_and_the_names_survive(self, restart):
        write_transcript(restart.config, "cli-1", CONVERSATION)
        first = restart.start()
        say(first, kind="send", sid="s1", text="a")
        learn(first, "s1", "cli-1")
        say(first, kind="rename", sid="s1", title="Modules")
        s2 = new(first)
        say(first, kind="select", sid=s2)
        again = restart.start()
        assert again.convs["s1"].title == "Modules" and again.selected == s2 and again._next == 3

    def test_a_closed_tab_does_not_come_back(self, restart):
        first = restart.start()
        s2 = new(first)
        say(first, kind="close", sid="s1")
        assert restart.start().order == [s2]

    def test_a_cleared_session_starts_over_and_keeps_its_settings(self, restart):
        write_transcript(restart.config, "cli-1", CONVERSATION)
        first = restart.start()
        say(first, kind="set_mode", sid="s1", mode="plan")
        say(first, kind="send", sid="s1", text="a")
        learn(first, "s1", "cli-1")
        say(first, kind="send", sid="s1", text="/clear")
        assert first.convs["s1"].cli_session is None and first.convs["s1"].transcript.status["mode"] == "plan"
        assert restart.sessions[-1].options.get("resume") is None
        assert restart.start().convs["s1"].cli_session is None

    def test_a_conversation_whose_transcript_is_gone_comes_back_as_an_empty_tab(self, restart):
        first = restart.start()
        say(first, kind="send", sid="s1", text="a")
        learn(first, "s1", "cli-gone")
        again = restart.start()
        assert again.convs["s1"].transcript.items == [] and again.convs["s1"].cli_session is None and again.convs["s1"].title == "a"

    def test_a_resume_the_cli_refuses_is_dropped_so_the_next_message_starts_a_new_conversation(self, restart):
        write_transcript(restart.config, "cli-1", CONVERSATION)
        first = restart.start()
        say(first, kind="send", sid="s1", text="a")
        learn(first, "s1", "cli-1")
        again = restart.start()
        say(again, kind="attach")
        for _ in range(2):                                                     # it ends without a word, twice
            again.convs["s1"].session.on_exit(1)
            say(again, kind="send", sid="s1", text="x")
        assert again.convs["s1"].cli_session is None
        assert restart.sessions[-1].options.get("resume") is None

    def test_a_broken_state_file_is_just_a_fresh_start(self, restart):
        os.makedirs(os.path.dirname(restart.state), exist_ok=True)
        with open(restart.state, "w") as f:
            f.write("{not json")
        assert restart.start().order == ["s1"]


class TestReopeningClosedSessions:
    def sessions_op(self, restart):
        return [o for t, m in restart.sent for o in m["ops"] if o["op"] == "sessions"][-1]

    def test_a_closed_conversation_is_offered_and_comes_back_with_its_history(self, restart):
        write_transcript(restart.config, "cli-1", CONVERSATION)
        svc = restart.start()
        s2 = new(svc)
        say(svc, kind="send", sid="s1", text="list the modules")
        learn(svc, "s1", "cli-1")
        say(svc, kind="close", sid="s1")
        assert self.sessions_op(restart)["recent"] == [{"id": "cli-1", "title": "list the modules"}]

        say(svc, kind="reopen", cli_session="cli-1", nonce="n9")
        op = self.sessions_op(restart)
        assert op["nonce"] == "n9" and op["created"] in svc.convs and op["recent"] == []
        back = svc.convs[op["created"]]
        assert back.title == "list the modules" and back.cli_session == "cli-1" and [i["kind"] for i in back.transcript.items][0] == "user"
        assert svc.order == [s2, back.sid]

    def test_the_list_survives_a_restart_and_is_newest_first_without_repeats(self, restart):
        first = restart.start()
        for n in (1, 2):
            sid = new(first)
            say(first, kind="send", sid=sid, text=f"talk {n}")
            learn(first, sid, f"cli-{n}")
            say(first, kind="close", sid=sid)
        assert [c["cli_session"] for c in restart.start().closed] == ["cli-2", "cli-1"]

    def test_a_tab_that_never_had_a_conversation_is_not_kept(self, restart):
        svc = restart.start()
        new(svc)
        say(svc, kind="close", sid="s1")
        assert svc.closed == []

    def test_the_list_is_capped(self, restart):
        from clClaudeChat import MAX_CLOSED
        svc = restart.start()
        for n in range(MAX_CLOSED + 5):
            sid = new(svc)
            say(svc, kind="send", sid=sid, text="x")
            learn(svc, sid, f"cli-{n}")
            say(svc, kind="close", sid=sid)
        assert len(svc.closed) == MAX_CLOSED and svc.closed[0]["cli_session"] == f"cli-{MAX_CLOSED + 4}"

    def test_an_unknown_conversation_is_ignored_and_a_transcript_that_is_gone_gives_an_empty_tab(self, restart):
        svc = restart.start()
        say(svc, kind="reopen", cli_session="nope")
        assert svc.order == ["s1"]
        sid = new(svc)
        say(svc, kind="send", sid=sid, text="a")
        learn(svc, sid, "cli-gone")
        say(svc, kind="close", sid=sid)
        say(svc, kind="reopen", cli_session="cli-gone")
        back = svc.convs[svc.order[-1]]
        assert back.transcript.items == [] and back.cli_session is None and back.title == "a"


class TestFileMentions:
    def test_the_matching_files_are_answered_with_the_nonce(self, svc):
        svc._files = type("F", (), {"find": lambda self, q, limit=30: [f"src/{q}.py"]})()
        say(svc, kind="files", query="clDaemon", nonce="f1")
        assert last_ops(svc) == [{"op": "files", "nonce": "f1", "list": ["src/clDaemon.py"]}]


class TestResumeArguments:
    def test_the_process_is_asked_to_resume_by_id(self):
        args = build_args("claude", resume="abc-123")
        assert args[args.index("--resume") + 1] == "abc-123" and "--continue" not in args

    def test_without_an_id_there_is_no_resume(self):
        assert "--resume" not in build_args("claude")


class TestLimits:
    def test_the_limits_the_cli_reports_reach_every_window_and_a_late_one(self, svc):
        say(svc, kind="send", text="hi")
        svc.sessions[0].on_event({"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {
            "five_hour": {"utilization": 0.28, "resetsAt": 1800000000, "status": "allowed"}, "seven_day": {"utilization": 0.3, "resetsAt": 1800500000, "status": "allowed"}}}})
        svc.flush()
        sent = [o for t, m in svc.sent if t == "jarvis/claude/chat/out" for o in m["ops"] if o["op"] == "limits"]
        assert sent[-1]["limits"]["five_hour"] == {"utilization": 0.28, "resetsAt": 1800000000, "status": "allowed"}
        say(svc, kind="attach")
        assert next(o for o in last_ops(svc) if o["op"] == "limits")["limits"]["seven_day"]["utilization"] == 0.3

    def test_a_turn_that_ends_because_the_limit_was_hit_says_which_limit(self, svc):
        say(svc, kind="send", text="hi")
        svc.sessions[0].on_event({"type": "result", "subtype": "success", "is_error": True, "result": "You've hit your 5-hour limit · resets 5:50am (Europe/Lisbon)"})
        window = svc.limits["five_hour"]
        assert window["status"] == "rejected" and window["resetsAt"] > time.time()

    def test_other_errors_are_not_limits(self, svc):
        say(svc, kind="send", text="hi")
        svc.sessions[0].on_event({"type": "result", "subtype": "error_during_execution", "is_error": True, "result": "boom"})
        assert svc.limits == {}

    def test_the_limits_survive_a_restart(self, restart):
        first = restart.start()
        say(first, kind="send", text="hi")
        restart.sessions[0].on_event({"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {"five_hour": {"utilization": 0.5, "resetsAt": 1800000000, "status": "allowed"}}}})
        assert restart.start().limits["five_hour"]["utilization"] == 0.5
