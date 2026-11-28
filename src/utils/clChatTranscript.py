"""The conversation of the Claude chat, as a list of items the dashboard can draw.

Claude Code's headless mode (`claude -p --input-format stream-json --output-format stream-json`) talks in events: streamed text, tool calls and
their results, permission requests, the end of a turn. This turns that stream into a transcript: an ordered list of items, each with a stable id,
and `feed(event)` returns the ops that change it (`upsert` an item, `status`), so the page only ever has to draw items by id.

Items (all have `id` and `kind`):
  user        {text, images, voice}
  assistant   {text, streaming}
  thinking    {text, streaming}
  tool        {name, input, summary, status: running|done|error, result}
  permission  {request_id, tool, input, summary, description, suggestions, status: pending|allowed|denied}
  notice      {text, level: info|warn|error}
No I/O and no MQTT here: tests/test_clChatTranscript.py drives it with recorded events."""
import json
from typing import Any, Dict, List, Optional

from utils.clClaudeSpeech import find_say, hide_say

RESULT_CHARS = 20_000          # a tool's output is kept up to this long (the page shows the start of it)


def summarize_tool(name: str, tool_input: Any) -> str:
    """One line that says what a tool call is about: the command, the file, the pattern."""
    if not isinstance(tool_input, dict):
        return ""
    for key in ("command", "file_path", "path", "pattern", "url", "query", "description", "prompt", "skill", "name"):
        value = tool_input.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip().splitlines()[0][:240]
    for value in tool_input.values():
        if isinstance(value, str) and value.strip():
            return value.strip().splitlines()[0][:240]
    return ""


def _result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
        return "\n".join(p for p in parts if p)
    return "" if content is None else str(content)


class ChatTranscript:
    def __init__(self) -> None:
        self.items: List[Dict[str, Any]] = []
        self.status: Dict[str, Any] = {"state": "idle", "model": None, "mode": None, "session_id": None, "cost": 0.0, "rate": None}
        self._by_id: Dict[str, Dict[str, Any]] = {}
        self._blocks: Dict[Any, str] = {}          # (message id, block index) -> item id: ties a streamed block to its final one
        self._final_seen: Dict[str, int] = {}      # message id -> how many of its blocks have arrived whole
        self._tool_items: Dict[str, str] = {}      # tool_use id -> item id
        self._message = None                       # the message being streamed
        self._counter = 0
        self.turn_text = ""                        # what the assistant wrote in this turn
        self.say = None                            # the "[say] ..." sentence of this turn: what is read aloud
        self.voice_turn = False                    # this turn was asked by voice: it is always answered aloud
        self.last_block = ""                       # the last thing the assistant wrote (the fallback when there is no [say])
        self._process_total = 0.0                  # the CLI's running total for the process that is talking (its `total_cost_usd` counts every turn so far)
        self._raw: Dict[str, str] = {}             # item id -> its text as written, with the [say] line the page does not show

    # ---- items ----
    def _next_id(self, prefix: str) -> str:
        self._counter += 1
        return f"{prefix}{self._counter}"

    def _put(self, item: Dict[str, Any]) -> Dict[str, Any]:
        if item["id"] not in self._by_id:
            self.items.append(item)
        self._by_id[item["id"]] = item
        return {"op": "upsert", "item": item}

    def _set(self, item_id: str, **fields) -> Optional[Dict[str, Any]]:
        item = self._by_id.get(item_id)
        if item is None:
            return None
        item.update(fields)
        return {"op": "upsert", "item": item}

    def _status(self, **fields) -> Dict[str, Any]:
        self.status.update({k: v for k, v in fields.items()})
        return {"op": "status", "status": dict(self.status)}

    def snapshot(self) -> Dict[str, Any]:
        return {"items": self.items, "status": dict(self.status)}

    def new_process(self) -> None:
        """A new claude process takes over this conversation: its cost total starts again from zero."""
        self._process_total = 0.0

    def clear(self) -> List[Dict[str, Any]]:
        self.__init__()
        return [{"op": "reset", "items": [], "status": dict(self.status)}]

    # ---- what we do ----
    def add_user(self, text: str, images: int = 0, voice: bool = False) -> List[Dict[str, Any]]:
        self.turn_text, self.say, self.last_block, self.voice_turn = "", None, "", bool(voice)
        return [self._put({"id": self._next_id("u"), "kind": "user", "text": text, "images": images, "voice": voice}), self._status(state="busy")]

    def add_notice(self, text: str, level: str = "info") -> List[Dict[str, Any]]:
        return [self._put({"id": self._next_id("n"), "kind": "notice", "text": text, "level": level})]

    def permission_answered(self, request_id: str, allowed: bool) -> List[Dict[str, Any]]:
        op = self._set(f"perm:{request_id}", status="allowed" if allowed else "denied")
        return [op] if op else []

    # ---- what Claude does ----
    def feed(self, ev: Dict[str, Any]) -> List[Dict[str, Any]]:
        kind = ev.get("type")
        handler = getattr(self, f"_on_{kind}", None)
        return handler(ev) if handler else []

    def _on_system(self, ev):
        sub = ev.get("subtype")
        if sub == "init":
            return [self._status(model=ev.get("model"), mode=ev.get("permissionMode"), session_id=ev.get("session_id"))]
        if sub == "status":
            fields = {}
            if ev.get("permissionMode"):
                fields["mode"] = ev["permissionMode"]
            if ev.get("status") == "requesting":
                fields["state"] = "busy"
            return [self._status(**fields)] if fields else []
        return []

    def _on_rate_limit_event(self, ev):
        info = ev.get("rate_limit_info") or {}
        window = (info.get("unifiedWindows") or {}).get("five_hour") or {}
        rate = window.get("utilization")
        return [self._status(rate=rate)] if rate is not None else []

    def _on_stream_event(self, ev):
        e = ev.get("event") or {}
        t = e.get("type")
        if t == "message_start":
            self._message = (e.get("message") or {}).get("id")
            return []
        if t == "content_block_start":
            return self._block_start(e)
        if t == "content_block_delta":
            return self._block_delta(e)
        if t == "content_block_stop":
            item_id = self._blocks.get((self._message, e.get("index")))
            op = self._set(item_id, streaming=False) if item_id and self._by_id[item_id]["kind"] in ("assistant", "thinking") else None
            return [op] if op else []
        return []

    def _block_start(self, e):
        block, index = e.get("content_block") or {}, e.get("index")
        kind = block.get("type")
        if kind in ("text", "thinking"):
            item_id = f"{self._message}:{index}"
            self._blocks[(self._message, index)] = item_id
            self._raw[item_id] = block.get(kind) or ""
            return [self._put({"id": item_id, "kind": "assistant" if kind == "text" else "thinking", "text": hide_say(self._raw[item_id]) if kind == "text" else block.get(kind) or "", "streaming": True})]
        if kind == "tool_use":
            item_id = block.get("id") or f"{self._message}:{index}"
            self._blocks[(self._message, index)] = item_id
            self._tool_items[item_id] = item_id
            return [self._put({"id": item_id, "kind": "tool", "name": block.get("name"), "input": block.get("input") or {}, "summary": "", "status": "running", "result": None})]
        return []

    def _block_delta(self, e):
        item_id = self._blocks.get((self._message, e.get("index")))
        item = self._by_id.get(item_id) if item_id else None
        delta = e.get("delta") or {}
        if item is None:
            return []
        if delta.get("type") == "text_delta" and item["kind"] == "assistant":
            self._raw[item_id] = self._raw.get(item_id, "") + delta.get("text", "")
            return [self._set(item_id, text=hide_say(self._raw[item_id]))]
        if delta.get("type") == "thinking_delta" and item["kind"] == "thinking":
            return [self._set(item_id, text=item["text"] + delta.get("thinking", ""))]
        return []                                                   # (a tool's input arrives whole in the assistant message)

    def _on_assistant(self, ev):
        message = ev.get("message") or {}
        mid = message.get("id")
        ops = []
        for block in message.get("content") or []:
            index = self._final_seen.get(mid, 0)
            self._final_seen[mid] = index + 1
            kind = block.get("type")
            item_id = self._blocks.get((mid, index))
            if kind == "text":
                raw = block.get("text", "")
                said = find_say(raw)
                if said:
                    self.say = said
                text = hide_say(raw)
                if text.strip():
                    self.turn_text += ("\n" if self.turn_text else "") + text
                    self.last_block = text
                if item_id and item_id in self._by_id:
                    ops.append(self._set(item_id, text=text, streaming=False))
                else:
                    ops.append(self._put({"id": item_id or f"{mid}:{index}", "kind": "assistant", "text": text, "streaming": False}))
            elif kind == "thinking":
                text = block.get("thinking", "")
                if item_id and item_id in self._by_id:
                    ops.append(self._set(item_id, text=text or self._by_id[item_id]["text"], streaming=False))
                else:
                    ops.append(self._put({"id": item_id or f"{mid}:{index}", "kind": "thinking", "text": text, "streaming": False}))
            elif kind == "tool_use":
                tool_id = block.get("id") or f"{mid}:{index}"
                summary = summarize_tool(block.get("name", ""), block.get("input"))
                if tool_id in self._by_id:
                    ops.append(self._set(tool_id, name=block.get("name"), input=block.get("input") or {}, summary=summary))
                else:
                    self._tool_items[tool_id] = tool_id
                    ops.append(self._put({"id": tool_id, "kind": "tool", "name": block.get("name"), "input": block.get("input") or {}, "summary": summary,
                                          "status": "running", "result": None}))
        return [o for o in ops if o]

    def _on_user(self, ev):
        content = (ev.get("message") or {}).get("content")
        if not isinstance(content, list):
            return []
        ops = []
        for block in content:
            if block.get("type") == "tool_result":
                tool_id = block.get("tool_use_id")
                if tool_id in self._by_id:
                    text = _result_text(block.get("content"))
                    ops.append(self._set(tool_id, status="error" if block.get("is_error") else "done", result=text[:RESULT_CHARS]))
            elif block.get("type") == "text" and block.get("text", "").startswith("[Request interrupted"):
                ops.extend(self.add_notice("Interrupted", "warn"))
        return [o for o in ops if o]

    def _on_control_request(self, ev):
        req = ev.get("request") or {}
        if req.get("subtype") != "can_use_tool":
            return []
        rid = ev.get("request_id")
        name, tool_input = req.get("tool_name"), req.get("input") or {}
        return [self._put({"id": f"perm:{rid}", "kind": "permission", "request_id": rid, "tool": req.get("display_name") or name, "tool_name": name,
                           "input": tool_input, "summary": summarize_tool(name or "", tool_input), "description": req.get("description") or "",
                           "suggestions": req.get("permission_suggestions") or [], "tool_use_id": req.get("tool_use_id"), "status": "pending"})]

    def _on_result(self, ev):
        ops = []
        for item in self.items:                                    # nothing is still streaming or waiting once the turn is over
            if item["kind"] in ("assistant", "thinking") and item.get("streaming"):
                ops.append(self._set(item["id"], streaming=False))
            elif item["kind"] == "tool" and item["status"] == "running":
                ops.append(self._set(item["id"], status="error" if ev.get("is_error") else "done"))
        cost = ev.get("total_cost_usd")
        if ev.get("is_error") or (ev.get("subtype") or "success") != "success":
            detail = ev.get("result") if isinstance(ev.get("result"), str) else ""
            ops.extend(self.add_notice(detail or f"The turn ended: {ev.get('subtype') or 'error'}", "error"))
        spent = self.status.get("cost")
        if cost is not None:                                       # `total_cost_usd` is the process's running total: only what it grew by is new
            spent = round(float(spent or 0) + max(float(cost) - self._process_total, 0.0), 4)
            self._process_total = float(cost)
        ops.append(self._status(state="idle", cost=spent,
                                session_id=ev.get("session_id") or self.status.get("session_id")))
        ops.append({"op": "turn_end", "text": self.turn_text, "say": self.say, "last": self.last_block, "voice": self.voice_turn, "error": bool(ev.get("is_error"))})
        self._message = None
        return [o for o in ops if o]


def dumps(ops: List[Dict[str, Any]]) -> str:
    return json.dumps({"ops": ops}, ensure_ascii=False)
