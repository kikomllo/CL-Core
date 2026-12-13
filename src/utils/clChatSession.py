"""One `claude` process in its headless streaming mode, for the dashboard's chat window.

    claude -p --input-format stream-json --output-format stream-json --verbose --include-partial-messages --permission-prompt-tool stdio

Lines of JSON in, lines of JSON out, no terminal: nothing is drawn or scraped, so nothing depends on a window size. Measured against the live CLI
(2026-11-28): a user message is `{"type":"user","message":{"role":"user","content":[...]}}`; a tool that needs permission arrives as a
`control_request` (`can_use_tool`) and waits for a `control_response`; `interrupt`, `set_model`, `set_permission_mode` and `initialize` (the slash
commands, the models, the account) are control requests too. The `init` event only comes with the first message.

This class only owns the process and the wire format. What the events mean is clChatTranscript.py; the MQTT side is clClaudeChat.py."""
import json
import logging
import os
import subprocess
import threading
import uuid
from typing import Any, Callable, Dict, List, Optional

LOG = "[CLAUDE CHAT]"


def claude_binary() -> str:
    """The native claude executable (the .cmd shim drops arguments under some shells)."""
    import shutil
    shim = shutil.which("claude.cmd") or shutil.which("claude")
    if not shim:
        raise FileNotFoundError("claude CLI not found on PATH -- install it with 'npm install -g @anthropic-ai/claude-code'")
    candidate = os.path.join(os.path.dirname(shim), "node_modules", "@anthropic-ai", "claude-code", "bin", "claude.exe")
    return candidate if os.path.exists(candidate) else shim


def clean_env(env: Dict[str, str], config_dir: str) -> Dict[str, str]:
    """No inherited CLAUDE_CODE_* markers (they make this look like a nested session and stop transcripts being saved), and the bridge's own config dir
    (sharing ~/.claude with a live session hangs login)."""
    out = {k: v for k, v in env.items() if not k.startswith("CLAUDE_CODE_") and k != "ELECTRON_RUN_AS_NODE"}
    out["CLAUDE_CONFIG_DIR"] = config_dir
    return out


def build_args(binary: str, model: Optional[str] = None, mode: Optional[str] = None, continue_session: bool = False,
               extra: Optional[List[str]] = None, resume: Optional[str] = None) -> List[str]:
    """`extra`: more arguments as they are (--settings, --append-system-prompt-file). `resume`: the id of an earlier CLI session to carry on."""
    args = [binary, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose", "--include-partial-messages",
            "--permission-prompt-tool", "stdio"]
    if model:
        args += ["--model", model]
    if mode:
        args += ["--permission-mode", mode]
    if resume:
        args += ["--resume", resume]
    elif continue_session:
        args.append("--continue")
    return args + list(extra or [])


def _default_spawn(args: List[str], cwd: str, env: Dict[str, str]):
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd, env=env, text=True,
                            encoding="utf-8", errors="replace", bufsize=1, creationflags=flags)


class ChatSession:
    """`on_event(dict)` gets every event Claude prints (on the reader thread); `on_exit(code)` is called once when the process ends.
    `spawn(args, cwd, env)` makes the process (tests give a fake with stdin/stdout/stderr, poll and kill).
    `background_start`: creating the process happens on a thread of its own, and what is sent meanwhile waits and goes out once it exists. Starting
    `claude.exe` (a ~300 MB file that Windows scans on every launch) takes 2-3.5 s inside `Popen`, which would otherwise hold up the service's
    one message thread and the window's first answer for that long."""

    def __init__(self, on_event: Callable[[Dict[str, Any]], None], on_exit: Callable[[Optional[int]], None], cwd: str, config_dir: str,
                 model: Optional[str] = None, mode: Optional[str] = None, continue_session: bool = False, spawn=None,
                 binary: Optional[str] = None, env: Optional[Dict[str, str]] = None, extra_args: Optional[List[str]] = None, resume: Optional[str] = None,
                 background_start: bool = False):
        self._on_event, self._on_exit = on_event, on_exit
        self._cwd, self._config_dir = cwd, config_dir
        self._model, self._mode, self._continue, self._resume = model, mode, continue_session, resume
        self._spawn = spawn or _default_spawn
        self._binary = binary
        self._extra = list(extra_args or [])
        self._env = env if env is not None else os.environ
        self._proc = None
        self._lock = threading.Lock()
        self._alive = False
        self._background = background_start
        self._launching = False                  # the process is being created on its thread
        self._waiting: List[Dict[str, Any]] = [] # what was sent before it existed
        self._cancelled = False

    @property
    def alive(self) -> bool:
        p = self._proc
        return self._launching or bool(p is not None and self._alive and p.poll() is None)

    def start(self) -> None:
        with self._lock:
            if self._proc is not None or self._launching:
                return
            args = build_args(self._binary or claude_binary(), self._model, self._mode, self._continue, self._extra, self._resume)      # (a missing CLI raises here, at once)
            if self._background:
                self._launching, self._cancelled = True, False
                threading.Thread(target=self._launch, args=(args,), name="chat-launch", daemon=True).start()
                return
            self._proc = self._spawn(args, self._cwd, clean_env(self._env, self._config_dir))
            self._alive = True
        self._run_readers(args)

    def _run_readers(self, args: List[str]) -> None:
        threading.Thread(target=self._read_loop, name="chat-reader", daemon=True).start()
        threading.Thread(target=self._err_loop, name="chat-stderr", daemon=True).start()
        logging.info(f"{LOG} session started ({' '.join(args[1:4])} ...).")

    def _launch(self, args: List[str]) -> None:
        """The slow part of `start`: create the process, then send what was waiting. A stop meanwhile ends it before it does anything."""
        try:
            proc = self._spawn(args, self._cwd, clean_env(self._env, self._config_dir))
        except Exception as e:
            logging.error(f"{LOG} could not start Claude: {e}")
            with self._lock:
                self._launching, self._waiting = False, []
            self._on_exit(None)
            return
        with self._lock:
            cancelled = self._cancelled
            if not cancelled:
                self._proc, self._alive = proc, True
                waiting, self._waiting = self._waiting, []        # in the same step as the process appearing, so nothing sent later can overtake them
                for message in waiting:
                    try:
                        proc.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
                        proc.stdin.flush()
                    except (OSError, ValueError) as e:
                        logging.warning(f"{LOG} could not send a waiting message: {e}")
                        break
            self._launching, self._waiting = False, []
        if cancelled:
            for closer in (proc.stdin.close, proc.terminate):
                try:
                    closer()
                except Exception:
                    pass
            return
        self._run_readers(args)

    def _read_loop(self) -> None:
        proc = self._proc
        try:
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    logging.debug(f"{LOG} not JSON: {line[:120]}")
                    continue
                try:
                    self._on_event(event)
                except Exception as e:
                    logging.error(f"{LOG} event handler failed: {e}")
        except (OSError, ValueError):
            pass
        finally:
            self._alive = False
            try:
                code = proc.poll()
                if code is None:
                    code = proc.wait(timeout=2)
            except Exception:
                code = None
            self._on_exit(code)

    def _err_loop(self) -> None:
        try:
            for line in self._proc.stderr:
                if line.strip():
                    logging.warning(f"{LOG} stderr: {line.strip()[:300]}")
        except (OSError, ValueError):
            pass

    # ---- what we send ----
    def _send(self, message: Dict[str, Any]) -> None:
        with self._lock:
            if self._launching:                  # the process is not there yet: it goes out the moment it is
                self._waiting.append(message)
                return
            if not self.alive:
                raise RuntimeError("the Claude session is not running")
            self._proc.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
            self._proc.stdin.flush()

    def send_user(self, text: str, images: Optional[List[Dict[str, str]]] = None) -> None:
        """`images`: [{"media_type": "image/png", "data": <base64>}]."""
        content: List[Dict[str, Any]] = [{"type": "image", "source": {"type": "base64", "media_type": i["media_type"], "data": i["data"]}} for i in images or []]
        content.append({"type": "text", "text": text})
        self._send({"type": "user", "message": {"role": "user", "content": content}})

    def control(self, subtype: str, **fields) -> str:
        request_id = uuid.uuid4().hex
        self._send({"type": "control_request", "request_id": request_id, "request": {"subtype": subtype, **fields}})
        return request_id

    def interrupt(self) -> None:
        self.control("interrupt")

    def set_mode(self, mode: str) -> None:
        self.control("set_permission_mode", mode=mode)

    def set_model(self, model: str) -> None:
        self.control("set_model", model=model)

    def respond_permission(self, request_id: str, allow: bool, tool_input: Optional[Dict[str, Any]] = None, message: str = "",
                           updated_permissions: Optional[List[Dict[str, Any]]] = None) -> None:
        if allow:
            body: Dict[str, Any] = {"behavior": "allow", "updatedInput": tool_input or {}}
            if updated_permissions:
                body["updatedPermissions"] = updated_permissions
        else:
            body = {"behavior": "deny", "message": message or "The user declined this."}
        self._send({"type": "control_response", "response": {"subtype": "success", "request_id": request_id, "response": body}})

    def stop(self) -> None:
        with self._lock:
            self._cancelled = True               # a process still being created is ended as soon as it exists
            self._waiting = []
        proc, self._proc = self._proc, None
        self._alive = False
        if proc is None:
            return
        try:
            proc.stdin.close()
        except Exception:
            pass
        try:
            proc.terminate()
        except Exception:
            pass
