"""A conversation the chat service had before a restart, read back from the CLI's own transcript (`<config dir>/projects/<project>/<session id>.jsonl`).

`claude --resume <id>` gives Claude its memory of the conversation, but in the headless streaming mode the CLI replays nothing, so the window would be empty
while Claude remembered. This rebuilds the window's items from the same file: every user message, answer, thinking block and tool call (with its result)
goes through the same ChatTranscript the live events do. Pure: files in, items out. Nothing here talks to MQTT or starts a process."""
import glob
import json
import os
from typing import Any, Dict, Iterable, List, Optional

from utils.clChatTranscript import ChatTranscript

MAX_ITEMS = 300                      # a long conversation shows its latest part (Claude still remembers all of it)
HIDDEN_PREFIXES = ("<command-", "<local-command", "<system-reminder", "<bash-")      # what the CLI records for slash commands and local output: not a message


def find_transcript(config_dir: str, session_id: Optional[str]) -> Optional[str]:
    """The jsonl of a CLI session, wherever the CLI put it (it names the project folder after the working directory). None: there is none."""
    if not session_id or not all(c.isalnum() or c == "-" for c in session_id):
        return None
    found = glob.glob(os.path.join(config_dir, "projects", "*", f"{session_id}.jsonl"))
    return max(found, key=os.path.getmtime) if found else None


def read_records(path: str) -> List[Dict[str, Any]]:
    out = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                rec = json.loads(line)
            except ValueError:
                continue                                            # a half-written last line
            if isinstance(rec, dict):
                out.append(rec)
    return out


def _user_text(content: Any) -> (str, int):
    """What the person typed in a user record, and how many pictures came with it: ("", 0) for a record that is only tool results."""
    if isinstance(content, str):
        return content, 0
    texts, images = [], 0
    for block in content if isinstance(content, list) else []:
        if block.get("type") == "text":
            texts.append(block.get("text", ""))
        elif block.get("type") == "image":
            images += 1
    return "\n".join(t for t in texts if t), images


def fill(transcript: ChatTranscript, records: Iterable[Dict[str, Any]]) -> ChatTranscript:
    """Replays the records into `transcript` (which should be new)."""
    cost = None
    for rec in records:
        kind = rec.get("type")
        if kind == "cost-state":
            cost = rec.get("totalCostUSD", cost)
            continue
        if kind not in ("user", "assistant") or rec.get("isSidechain") or rec.get("isMeta") or rec.get("isCompactSummary"):
            continue
        message = rec.get("message") or {}
        if kind == "assistant":
            transcript.feed({"type": "assistant", "message": message})
            continue
        transcript.feed({"type": "user", "message": message})        # its tool results
        text, images = _user_text(message.get("content"))
        if (text or images) and not text.lstrip().startswith(HIDDEN_PREFIXES) and not text.startswith("[Request interrupted"):
            transcript.add_user(text, images)
    transcript.feed({"type": "result", "subtype": "success"})        # nothing is still running: the process that ran it is gone
    transcript.status.update(state="idle", cost=round(float(cost), 4) if cost else 0.0)
    if len(transcript.items) > MAX_ITEMS:
        hidden = len(transcript.items) - MAX_ITEMS
        transcript.items = transcript.items[hidden:]
        transcript._by_id = {i["id"]: i for i in transcript.items}
        transcript.items.insert(0, {"id": "n0", "kind": "notice", "text": f"{hidden} earlier items are not shown (Claude still remembers them).", "level": "info"})
    return transcript


def load(config_dir: str, session_id: Optional[str]) -> Optional[ChatTranscript]:
    """The transcript of a CLI session as the window would have shown it, or None when there is no file (or it holds no conversation)."""
    path = find_transcript(config_dir, session_id)
    if path is None:
        return None
    try:
        transcript = fill(ChatTranscript(), read_records(path))
    except OSError:
        return None
    transcript.status["session_id"] = session_id
    return transcript if transcript.items else None
