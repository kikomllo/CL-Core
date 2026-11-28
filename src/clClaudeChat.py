"""The Claude chat service: Claude Code in its headless streaming mode, as topics, for the dashboard's chat window (web/js/claude-chat.js).

Same rule as every service: topics in, topics out. Nothing here draws or scrapes a terminal: Claude prints structured events, utils/clChatTranscript.py
turns them into a list of items (messages, tool calls, permission requests), and this publishes the changes.
  jarvis/claude/chat/in   JSON {"kind": ...}:
        attach                              a window opened: it is sent the whole conversation (and the session is started if it is not running)
        send {text, images?}                a message ([{"media_type","data"}] images, base64); "/clear" and "/new" start a fresh conversation
        interrupt                           stop the turn (Esc)
        permission {request_id, allow, always?}   the answer to a tool permission request
        set_mode {mode} / set_model {model}
  jarvis/claude/chat/out  {"ops": [...]} : {"op":"reset","items","status"} (a replay) | {"op":"upsert","item"} | {"op":"status","status"} | {"op":"info","info"}
        set_speak {mode}                    "auto" (default): a question asked by voice is answered aloud, a typed one is not; "all": typed ones too
  jarvis/claude/question  {"text": ...}  a question asked by voice (the daemon's "ask claude ..."): answered here and shown in the window
  jarvis/sys/speak        the end of every turn, as the terminal bridge did it (utils/clClaudeSpeech.py)
  jarvis/claude/chat/online {"online": bool} (retained, with a last will): tells the terminal bridge to leave the voice questions to this service
The session starts when a window attaches or a message arrives, in the project folder with the bridge's own CLAUDE_CONFIG_DIR."""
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


class ClaudeChatService:
    """`publish(topic, payload, retain=False)` sends an MQTT message; `session_factory(on_event, on_exit, **options)` makes the session (tests give a fake)."""

    def __init__(self, publish: Callable[..., None], session_factory: Optional[Callable[..., Any]] = None, flush_s: float = FLUSH_S):
        self._publish = publish
        self._factory = session_factory or self._default_factory
        self._flush_s = flush_s
        self.transcript = ChatTranscript()
        self.info: Dict[str, Any] = {}
        self._session = None
        self._init_request: Optional[str] = None
        self._model: Optional[str] = None
        self._mode: Optional[str] = None
        self._pending: List[Dict[str, Any]] = []
        self._timer: Optional[threading.Timer] = None
        self._lock = threading.RLock()
        self._current = None                       # a token for the running session: events and exits of an older one (a "new conversation") are ignored
        self.on_turn_end: Optional[Callable[..., None]] = self._speak_turn

    @staticmethod
    def _default_factory(on_event, on_exit, **options):
        return ChatSession(on_event, on_exit, cwd=ROOT, config_dir=CONFIG_DIR, extra_args=write_session_files(CONFIG_DIR), **options)

    def _speak_turn(self, text: str, error: bool, say: Optional[str] = None, last: str = "", voice: bool = False) -> None:
        """The end of a turn: a summary of it, read aloud: the "[say]" sentence Claude ends its answer with, or the start of its last message.
        A question asked by voice is ALWAYS answered aloud (a voice question that is answered in silence is no use); a typed one only in "all"."""
        wanted = voice or self.transcript.status.get("speak") == "all"
        payload = summary_payload(say, last or text) if wanted and not error else None
        if payload:
            self._publish(TOPIC_SPEAK, json.dumps(payload, ensure_ascii=False))

    # ---- the session ----
    def _ensure(self):
        with self._lock:
            if self._session is not None and self._session.alive:
                return self._session
            token = self._current = object()
            session = self._factory(lambda ev, t=token: self._on_event(ev, t), lambda code, t=token: self._on_exit(code, t), model=self._model, mode=self._mode)
            self._session = session
            session.start()
            self._init_request = session.control("initialize")
            self._queue([{"op": "status", "status": self._with(state="starting" if not self.transcript.items else self.transcript.status["state"])}])
            return session

    def _with(self, **fields) -> Dict[str, Any]:
        self.transcript.status.update(fields)
        return dict(self.transcript.status)

    def _new_conversation(self) -> None:
        with self._lock:
            session, self._session, self._current = self._session, None, None
            if session is not None:
                session.stop()
            ops = self.transcript.clear()
        self._queue(ops)

    def _on_exit(self, code, token) -> None:
        with self._lock:
            if token is not self._current:
                return                                              # an older session, ended on purpose
            self._session = None
        ops = self.transcript.add_notice(f"The Claude session ended (exit {code}). Send a message to start it again.", "warn")
        ops.append({"op": "status", "status": self._with(state="ended")})
        self._queue(ops)

    # ---- events from Claude ----
    def _on_event(self, ev: Dict[str, Any], token) -> None:
        if token is not self._current:
            return
        if ev.get("type") == "control_response":
            response = ev.get("response") or {}
            if response.get("request_id") == self._init_request and response.get("subtype") == "success":
                self._set_info(response.get("response") or {})
            return
        ops = self.transcript.feed(ev)
        for op in ops:
            if op.get("op") == "turn_end" and self.on_turn_end:
                try:
                    self.on_turn_end(op.get("text", ""), bool(op.get("error")), say=op.get("say"), last=op.get("last", ""), voice=bool(op.get("voice")))
                except Exception as e:
                    logging.error(f"[CLAUDE CHAT] turn end handler failed: {e}")
        self._queue([op for op in ops if op.get("op") != "turn_end"])

    def _set_info(self, r: Dict[str, Any]) -> None:
        self.info = {
            "commands": [{"name": c.get("name"), "description": c.get("description", ""), "hint": c.get("argumentHint", "")} for c in r.get("commands") or []],
            "models": [{"value": m.get("value"), "name": m.get("displayName"), "description": m.get("description", "")} for m in r.get("models") or []],
            "account": (r.get("account") or {}).get("subscriptionType"),
            "version": r.get("claude_code_version"),
        }
        mode = r.get("current_permission_mode")
        ops = [{"op": "info", "info": self.info}]
        if mode:
            ops.append({"op": "status", "status": self._with(mode=mode, state="idle" if self.transcript.status["state"] == "starting" else self.transcript.status["state"])})
        self._queue(ops)

    # ---- publishing: a burst of small changes goes out as one message, the last upsert of an item winning ----
    def _queue(self, ops: List[Dict[str, Any]]) -> None:
        if not ops:
            return
        with self._lock:
            for op in ops:
                if op.get("op") == "upsert":
                    index = next((i for i, p in enumerate(self._pending) if p.get("op") == "upsert" and p["item"]["id"] == op["item"]["id"]), None)
                    if index is not None:
                        self._pending[index] = op
                        continue
                elif op.get("op") in ("status", "info"):
                    self._pending = [p for p in self._pending if p.get("op") != op["op"]]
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
        try:
            msg = json.loads(payload)
            if topic == TOPIC_QUESTION:                              # the voice path (the old widget's keys and resizes on this topic are not for this service)
                if msg.get("keys") or msg.get("control_key") or msg.get("cols") or not str(msg.get("text", "")).strip():
                    return
                msg = {"kind": "send", "text": msg["text"], "voice": True}
            kind = msg.get("kind")
            getattr(self, f"_do_{kind}", self._unknown)(msg)
        except Exception as e:
            logging.error(f"[CLAUDE CHAT] {topic} failed: {e}")
            self._queue(self.transcript.add_notice(f"Something went wrong: {e}", "error"))

    def _unknown(self, msg) -> None:
        logging.debug(f"[CLAUDE CHAT] unknown message {msg.get('kind')!r}")

    def _do_attach(self, msg) -> None:
        self._ensure()
        self.flush()                                                # nothing older than the replay
        self._publish(TOPIC_OUT, json.dumps({"ops": [{"op": "reset", "items": self.transcript.items, "status": dict(self.transcript.status)},
                                                     {"op": "info", "info": self.info}]}, ensure_ascii=False))

    def _do_send(self, msg) -> None:
        text = str(msg.get("text", "")).strip()
        images = [i for i in (msg.get("images") or []) if isinstance(i, dict) and i.get("data") and i.get("media_type")]
        if not text and not images:
            return
        if text.lower() in ("/clear", "/new"):
            self._new_conversation()
            self._ensure()
            return
        session = self._ensure()
        self._queue(self.transcript.add_user(text, len(images), voice=bool(msg.get("voice"))))
        session.send_user(text or "(image)", images)

    def _do_interrupt(self, msg) -> None:
        if self._session is not None and self._session.alive:
            self._session.interrupt()

    def _do_permission(self, msg) -> None:
        rid, allow = msg.get("request_id"), bool(msg.get("allow"))
        item = next((i for i in self.transcript.items if i.get("kind") == "permission" and i.get("request_id") == rid), None)
        if item is None or self._session is None:
            return
        suggestions = item.get("suggestions") if (allow and msg.get("always")) else None
        self._session.respond_permission(rid, allow, tool_input=item.get("input"), updated_permissions=suggestions)
        self._queue(self.transcript.permission_answered(rid, allow))

    def _do_set_mode(self, msg) -> None:
        mode = msg.get("mode")
        if mode not in MODES:
            return
        self._mode = mode
        self._queue([{"op": "status", "status": self._with(mode=mode)}])
        if self._session is not None and self._session.alive:
            self._session.set_mode(mode)

    def _do_set_speak(self, msg) -> None:
        mode = msg.get("mode") or ("all" if msg.get("on") else "auto")          # ("on" is the old form of the message)
        if mode in ("auto", "all"):
            self._queue([{"op": "status", "status": self._with(speak=mode)}])

    def _do_set_model(self, msg) -> None:
        model = msg.get("model")
        if not model:
            return
        self._model = model
        if self._session is not None and self._session.alive:
            self._session.set_model(model)
        self._queue([{"op": "status", "status": self._with(model=model)}])

    def close(self) -> None:
        with self._lock:
            session, self._session, self._current = self._session, None, None
        if session is not None:
            session.stop()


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
