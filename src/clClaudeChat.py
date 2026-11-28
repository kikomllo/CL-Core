"""The Claude chat service: Claude Code in its headless streaming mode, as topics, for the dashboard's chat window (web/js/claude-chat.js).

Same rule as every service: topics in, topics out. Nothing here draws or scrapes a terminal: Claude prints structured events, utils/clChatTranscript.py
turns them into a list of items (messages, tool calls, permission requests), and this publishes the changes. There can be several conversations at once
(sessions, tabs in the window): each has its own claude process, transcript, model and permission mode, and keeps working while another is on screen.
  jarvis/claude/chat/in   JSON {"kind": ..., "sid": <session id, default: the one last selected>}:
        attach                              a window opened: it is sent every session (and the selected one is started if it is not running)
        new {nonce?}                        a new, empty session (the `sessions` op that announces it carries the nonce back)
        select {sid} / close {sid} / rename {sid, title}
        send {text, images?}                a message ([{"media_type","data"}] images, base64); "/clear" and "/new" start that session over
        interrupt                           stop the turn (Esc)
        permission {request_id, allow, always?}   the answer to a tool permission request
        set_mode {mode} / set_model {model}
        set_speak {mode}                    for every session: "auto" (default): a question asked by voice is answered aloud, a typed one is not; "all": typed too
  jarvis/claude/chat/out  {"ops": [...]}, the ops of a session carry its "sid":
        {"op":"reset","sid","items","status"} (a replay) | {"op":"upsert","sid","item"} | {"op":"status","sid","status"}
        {"op":"sessions","list":[{"id","title"}],"selected"?,"created"?,"nonce"?,"closed"?} | {"op":"info","info"} | {"op":"settings","speak"}
  jarvis/claude/question  {"text": ...}  a question asked by voice (the daemon's "ask claude ..."): answered in the selected session, shown in the window
  jarvis/sys/speak        the end of a turn: a summary, read aloud (utils/clClaudeSpeech.py)
  jarvis/claude/chat/online {"online": bool} (retained, with a last will): tells the terminal bridge to leave the voice questions to this service
A session's process starts when a window attaches (the selected one) or a message arrives, in the project folder with the bridge's own CLAUDE_CONFIG_DIR."""
import json
import logging
import os
import sys
import threading
from typing import Any, Callable, Dict, List, Optional

sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..' if 'src' in __file__ else 'src'))
from utils.clLogging import setup_logging
from utils.clChatSession import ChatSession
from utils.clChatTranscript import ChatTranscript
from utils.clClaudeSpeech import summary_payload

TOPIC_IN, TOPIC_OUT = "jarvis/claude/chat/in", "jarvis/claude/chat/out"
TOPIC_QUESTION, TOPIC_ONLINE, TOPIC_SPEAK = "jarvis/claude/question", "jarvis/claude/chat/online", "jarvis/sys/speak"
ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
CONFIG_DIR = os.path.join(ROOT, "data", "claude_bridge_config")
FLUSH_S = 0.03                       # streamed text arrives in tiny pieces: a burst goes out as one message
MODES = ("default", "acceptEdits", "plan", "bypassPermissions")
DEFAULT_TITLE = "New session"
TITLE_CHARS = 26
CHAT_PROMPT = (
    "This session is shown in a chat window with a speaker. Do NOT run the speak/TTS command from the project's standing instruction. Write your answer "
    "normally for the screen, and end every final answer with ONE last line of the form `[say] <one plain sentence, at most 20 words, saying what you did "
    "or what you need from the user>`. Only that line is read aloud (and the line is not shown), so it must stand on its own, with no code, paths or "
    "markdown. Skip the line only when you are in the middle of a task and have not finished."
)


def write_session_files(config_dir: str):
    """Per-launch settings and prompt, passed as CLI flags so they only ever apply to this session: the same backstop the terminal bridge has, a
    PreToolUse hook that refuses the standing "speak a summary" shell command (the host already speaks every answer)."""
    hook = os.path.join(ROOT, "src", "utils", "clClaudeStopHook.py").replace(chr(92), "/")
    python = getattr(sys, "_base_executable", sys.executable).replace(chr(92), "/")
    settings = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": python, "args": [hook, "--block-speak"]}]}]}}
    settings_path, prompt_path = os.path.join(config_dir, "chat_settings.json"), os.path.join(config_dir, "chat_prompt.txt")
    os.makedirs(config_dir, exist_ok=True)
    with open(settings_path, "w", encoding="utf-8") as f:
        json.dump(settings, f)
    with open(prompt_path, "w", encoding="utf-8") as f:
        f.write(CHAT_PROMPT)
    return ["--settings", settings_path, "--append-system-prompt-file", prompt_path]


class Conversation:
    """One session: its transcript, its claude process and the token that says which process is the current one."""

    def __init__(self, sid: str, title: str = DEFAULT_TITLE):
        self.sid, self.title = sid, title
        self.transcript = ChatTranscript()
        self.session = None
        self.current = None                       # a token for the running process: events and exits of an older one (a "start over") are ignored
        self.init_request: Optional[str] = None
        self.model: Optional[str] = None
        self.mode: Optional[str] = None

    def with_status(self, **fields) -> Dict[str, Any]:
        self.transcript.status.update(fields)
        return dict(self.transcript.status)


class ClaudeChatService:
    """`publish(topic, payload, retain=False)` sends an MQTT message; `session_factory(on_event, on_exit, **options)` makes a process (tests give a fake)."""

    def __init__(self, publish: Callable[..., None], session_factory: Optional[Callable[..., Any]] = None, flush_s: float = FLUSH_S):
        self._publish = publish
        self._factory = session_factory or self._default_factory
        self._flush_s = flush_s
        self.convs: Dict[str, Conversation] = {}
        self.order: List[str] = []
        self.selected: Optional[str] = None       # where a voice question goes: the session the user last looked at
        self.info: Dict[str, Any] = {}
        self.speak = "auto"
        self._defaults: Dict[str, Optional[str]] = {"model": None, "mode": None}      # what a new session starts with: the last choice made anywhere
        self._info_asked = False
        self._next = 1
        self._pending: List[Dict[str, Any]] = []
        self._timer: Optional[threading.Timer] = None
        self._lock = threading.RLock()
        self.on_turn_end: Optional[Callable[..., None]] = self._speak_turn
        self._create()

    @staticmethod
    def _default_factory(on_event, on_exit, **options):
        return ChatSession(on_event, on_exit, cwd=ROOT, config_dir=CONFIG_DIR, extra_args=write_session_files(CONFIG_DIR), **options)

    @property
    def transcript(self) -> ChatTranscript:
        """The selected session's transcript."""
        return self._conv(None).transcript

    # ---- sessions ----
    def _create(self, title: str = DEFAULT_TITLE) -> Conversation:
        with self._lock:
            conv = Conversation(f"s{self._next}", title)
            self._next += 1
            conv.model, conv.mode = self._defaults["model"], self._defaults["mode"]
            conv.transcript.status.update({k: v for k, v in (("model", conv.model), ("mode", conv.mode)) if v})      # it shows what it will start with
            self.convs[conv.sid] = conv
            self.order.append(conv.sid)
            if self.selected is None:
                self.selected = conv.sid
            return conv

    def _conv(self, sid: Optional[str]) -> Conversation:
        return self.convs.get(sid or "") or self.convs.get(self.selected or "") or self.convs[self.order[0]]

    def _sessions_op(self, **extra) -> Dict[str, Any]:
        return {"op": "sessions", "list": [{"id": s, "title": self.convs[s].title} for s in self.order], **extra}

    def _tag(self, conv: Conversation, ops: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return [{**op, "sid": conv.sid} for op in ops]

    # ---- a session's process ----
    def _ensure(self, conv: Conversation):
        with self._lock:
            if conv.session is not None and conv.session.alive:
                return conv.session
            token = conv.current = object()
            conv.session = self._factory(lambda ev, t=token: self._on_event(conv, ev, t), lambda code, t=token: self._on_exit(conv, code, t), model=conv.model, mode=conv.mode)
            conv.session.start()
            if not self.info and not self._info_asked:                       # the slash commands, the models and the account: one process tells them all
                self._info_asked = True
                conv.init_request = conv.session.control("initialize")
            self._queue(conv, [{"op": "status", "status": conv.with_status(state="starting" if not conv.transcript.items else conv.transcript.status["state"])}])
            return conv.session

    def _stop(self, conv: Conversation) -> None:
        with self._lock:
            session, conv.session, conv.current = conv.session, None, None
        if session is not None:
            session.stop()

    def _on_exit(self, conv: Conversation, code, token) -> None:
        with self._lock:
            if token is not conv.current:
                return                                              # an older process, ended on purpose
            conv.session = None
        ops = conv.transcript.add_notice(f"The Claude session ended (exit {code}). Send a message to start it again.", "warn")
        ops.append({"op": "status", "status": conv.with_status(state="ended")})
        self._queue(conv, ops)

    # ---- events from Claude ----
    def _on_event(self, conv: Conversation, ev: Dict[str, Any], token) -> None:
        if token is not conv.current:
            return
        if ev.get("type") == "control_response":
            response = ev.get("response") or {}
            if response.get("request_id") == conv.init_request and response.get("subtype") == "success":
                self._set_info(response.get("response") or {}, conv)
            return
        ops = conv.transcript.feed(ev)
        for op in ops:
            if op.get("op") == "turn_end" and self.on_turn_end:
                try:
                    self.on_turn_end(op.get("text", ""), bool(op.get("error")), say=op.get("say"), last=op.get("last", ""), voice=bool(op.get("voice")))
                except Exception as e:
                    logging.error(f"[CLAUDE CHAT] turn end handler failed: {e}")
        if not self._defaults["model"] and conv.transcript.status.get("model"):
            self._defaults["model"] = conv.transcript.status["model"]           # what the CLI chose is what the next session starts with, until you choose
        self._queue(conv, [op for op in ops if op.get("op") != "turn_end"])

    def _set_info(self, r: Dict[str, Any], conv: Conversation) -> None:
        self.info = {
            "commands": [{"name": c.get("name"), "description": c.get("description", ""), "hint": c.get("argumentHint", "")} for c in r.get("commands") or []],
            "models": [{"value": m.get("value"), "name": m.get("displayName"), "description": m.get("description", "")} for m in r.get("models") or []],
            "account": (r.get("account") or {}).get("subscriptionType"),
            "version": r.get("claude_code_version"),
        }
        self._queue(None, [{"op": "info", "info": self.info}])
        mode = r.get("current_permission_mode")
        if mode:
            self._defaults["mode"] = self._defaults["mode"] or mode
            self._queue(conv, [{"op": "status", "status": conv.with_status(mode=mode, state="idle" if conv.transcript.status["state"] == "starting" else conv.transcript.status["state"])}])

    def _speak_turn(self, text: str, error: bool, say: Optional[str] = None, last: str = "", voice: bool = False) -> None:
        """The end of a turn: a summary of it, read aloud: the "[say]" sentence Claude ends its answer with, or the start of its last message.
        A question asked by voice is ALWAYS answered aloud (a voice question that is answered in silence is no use); a typed one only in "all"."""
        wanted = voice or self.speak == "all"
        payload = summary_payload(say, last or text) if wanted and not error else None
        if payload:
            self._publish(TOPIC_SPEAK, json.dumps(payload, ensure_ascii=False))

    # ---- publishing: a burst of small changes goes out as one message, the last upsert of an item winning ----
    def _queue(self, conv: Optional[Conversation], ops: List[Dict[str, Any]]) -> None:
        """`conv`: the session the ops belong to (they get its id), or None for ops that are about everything."""
        if not ops:
            return
        if conv is not None:
            ops = self._tag(conv, ops)
        with self._lock:
            for op in ops:
                sid = op.get("sid")
                if op.get("op") == "upsert":
                    index = next((i for i, p in enumerate(self._pending) if p.get("op") == "upsert" and p.get("sid") == sid and p["item"]["id"] == op["item"]["id"]), None)
                    if index is not None:
                        self._pending[index] = op
                        continue
                elif op.get("op") in ("status", "info", "settings", "sessions"):
                    self._pending = [p for p in self._pending if not (p.get("op") == op["op"] and p.get("sid") == sid)]
                self._pending.append(op)
            if self._timer is None:
                self._timer = threading.Timer(self._flush_s, self.flush)
                self._timer.daemon = True
                self._timer.start()

    def flush(self) -> None:
        with self._lock:
            ops, self._pending, self._timer = self._pending, [], None
        if ops:
            self._publish(TOPIC_OUT, json.dumps({"ops": ops}, ensure_ascii=False))

    # ---- messages from windows ----
    def handle(self, topic: str, payload: str) -> None:
        if topic not in (TOPIC_IN, TOPIC_QUESTION):
            return
        conv = None
        try:
            msg = json.loads(payload)
            if topic == TOPIC_QUESTION:                              # the voice path (the old widget's keys and resizes on this topic are not for this service)
                if msg.get("keys") or msg.get("control_key") or msg.get("cols") or not str(msg.get("text", "")).strip():
                    return
                msg = {"kind": "send", "text": msg["text"], "voice": True}
            kind = msg.get("kind")
            conv = self._conv(msg.get("sid"))
            getattr(self, f"_do_{kind}", self._unknown)(msg, conv)
        except Exception as e:
            logging.error(f"[CLAUDE CHAT] {topic} failed: {e}")
            conv = conv or self._conv(None)
            self._queue(conv, conv.transcript.add_notice(f"Something went wrong: {e}", "error"))

    def _unknown(self, msg, conv) -> None:
        logging.debug(f"[CLAUDE CHAT] unknown message {msg.get('kind')!r}")

    def _replay(self, conv: Conversation) -> Dict[str, Any]:
        return {"op": "reset", "sid": conv.sid, "items": conv.transcript.items, "status": dict(conv.transcript.status)}

    def _do_attach(self, msg, conv) -> None:
        self._ensure(self._conv(self.selected))
        self.flush()                                                # nothing older than the replay
        ops = [self._replay(self.convs[s]) for s in self.order] + [self._sessions_op(selected=self.selected), {"op": "info", "info": self.info}, {"op": "settings", "speak": self.speak}]
        self._publish(TOPIC_OUT, json.dumps({"ops": ops}, ensure_ascii=False))

    def _do_new(self, msg, conv) -> None:
        new = self._create()
        self._queue(new, [{"op": "reset", "items": [], "status": dict(new.transcript.status)}])
        self._queue(None, [self._sessions_op(created=new.sid, nonce=msg.get("nonce"))])

    def _do_select(self, msg, conv) -> None:
        self.selected = conv.sid

    def _do_rename(self, msg, conv) -> None:
        title = str(msg.get("title", "")).strip()[:60]
        if title:
            conv.title = title
            self._queue(None, [self._sessions_op()])

    def _do_close(self, msg, conv) -> None:
        self._stop(conv)
        with self._lock:
            del self.convs[conv.sid]
            self.order.remove(conv.sid)
            if self.selected == conv.sid:
                self.selected = self.order[0] if self.order else None
        if not self.order:
            fresh = self._create()
            self._queue(fresh, [{"op": "reset", "items": [], "status": dict(fresh.transcript.status)}])
        self._queue(None, [self._sessions_op(closed=conv.sid)])

    def _do_send(self, msg, conv) -> None:
        text = str(msg.get("text", "")).strip()
        images = [i for i in (msg.get("images") or []) if isinstance(i, dict) and i.get("data") and i.get("media_type")]
        if not text and not images:
            return
        if text.lower() in ("/clear", "/new"):
            self._stop(conv)
            self._queue(conv, conv.transcript.clear())
            self._ensure(conv)
            return
        session = self._ensure(conv)
        if conv.title == DEFAULT_TITLE and text:                     # a session is named after its first message
            conv.title = text if len(text) <= TITLE_CHARS else text[:TITLE_CHARS - 1].rstrip() + "…"
            self._queue(None, [self._sessions_op()])
        self._queue(conv, conv.transcript.add_user(text, len(images), voice=bool(msg.get("voice"))))
        session.send_user(text or "(image)", images)

    def _do_interrupt(self, msg, conv) -> None:
        if conv.session is not None and conv.session.alive:
            conv.session.interrupt()

    def _do_permission(self, msg, conv) -> None:
        rid, allow = msg.get("request_id"), bool(msg.get("allow"))
        item = next((i for i in conv.transcript.items if i.get("kind") == "permission" and i.get("request_id") == rid), None)
        if item is None or conv.session is None:
            return
        suggestions = item.get("suggestions") if (allow and msg.get("always")) else None
        conv.session.respond_permission(rid, allow, tool_input=item.get("input"), updated_permissions=suggestions)
        self._queue(conv, conv.transcript.permission_answered(rid, allow))

    def _do_set_mode(self, msg, conv) -> None:
        mode = msg.get("mode")
        if mode not in MODES:
            return
        conv.mode = self._defaults["mode"] = mode
        self._queue(conv, [{"op": "status", "status": conv.with_status(mode=mode)}])
        if conv.session is not None and conv.session.alive:
            conv.session.set_mode(mode)

    def _do_set_model(self, msg, conv) -> None:
        model = msg.get("model")
        if not model:
            return
        conv.model = self._defaults["model"] = model
        if conv.session is not None and conv.session.alive:
            conv.session.set_model(model)
        self._queue(conv, [{"op": "status", "status": conv.with_status(model=model)}])

    def _do_set_speak(self, msg, conv) -> None:
        mode = msg.get("mode") or ("all" if msg.get("on") else "auto")          # ("on" is the old form of the message)
        if mode in ("auto", "all"):
            self.speak = mode
            self._queue(None, [{"op": "settings", "speak": mode}])

    def close(self) -> None:
        for conv in list(self.convs.values()):
            self._stop(conv)


def main() -> None:
    import paho.mqtt.client as mqtt
    setup_logging('CLAUDE CHAT')
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)

    def publish(topic, payload, retain=False):
        client.publish(topic, payload, retain=retain)

    service = ClaudeChatService(publish)

    def on_connect(c, userdata, flags, reason_code, properties):
        c.subscribe(TOPIC_IN)
        c.subscribe(TOPIC_QUESTION)
        c.publish(TOPIC_ONLINE, json.dumps({"online": True}), qos=1, retain=True)
        c.publish("jarvis/sys/module_ready", json.dumps({"module": "claude chat"}), qos=1)
        logging.info("[CLAUDE CHAT] ready.")

    def on_message(c, userdata, msg):
        service.handle(msg.topic, msg.payload.decode("utf-8", "replace"))

    client.will_set(TOPIC_ONLINE, json.dumps({"online": False}), qos=1, retain=True)      # gone: the terminal bridge takes the voice questions again
    client.on_connect, client.on_message = on_connect, on_message
    client.connect("localhost", 1883, 60)
    try:
        client.loop_forever()
    except KeyboardInterrupt:
        pass
    finally:
        client.publish(TOPIC_ONLINE, json.dumps({"online": False}), qos=1, retain=True)
        service.close()


if __name__ == "__main__":
    main()
