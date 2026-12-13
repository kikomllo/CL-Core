"""docs/todo.md as a to-do list the dashboard can show and edit.

The file stays the source of truth: every top-level unchecked `- [ ]` line outside "Done recently" is a task of the widget's
"CL-Core" list. Ticking one moves its block to the top of "Done recently" as `- [x]`; a task added from the widget goes under
"Inbox". Everything here is text in, text out (clUtilities does the file and MQTT work), so it is testable without either.
"""
import hashlib
import re

LIST_NAME = "CL-Core"
DONE_HEADING = "## Done recently"
INBOX_HEADING = "## Inbox (added from the dashboard)"
ID_PREFIX = "md-"
MAX_TASK = 150

_OPEN = re.compile(r"^- \[ \] (.*)$")
_HEADING = re.compile(r"^## (.*)$")


def is_md_id(todo_id) -> bool:
    return str(todo_id).startswith(ID_PREFIX)


def _plain(text: str) -> str:
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)         # [label](link) -> label
    return re.sub(r"[*`]", "", text).strip()


def _title(body: str) -> str:
    """The bold lead of a task line ("**Timed on/off**: ..."), else the start of the line."""
    m = re.match(r"\*\*(.+?)\*\*", body)
    text = _plain(m.group(1)) if m else _plain(body)
    text = text.rstrip(":. ")
    return text if len(text) <= MAX_TASK else text[:MAX_TASK - 1].rstrip() + "…"


def _section_name(heading: str) -> str:
    return re.split(r"\s*\(", _plain(heading), maxsplit=1)[0].strip()


def _id_for(body: str, seen: dict) -> str:
    """Stable while the task's wording is: a hash of its title, so an edit elsewhere in the file keeps it (a twin gets a suffix)."""
    base = hashlib.sha1(_title(body).lower().encode("utf-8")).hexdigest()[:8]
    n = seen[base] = seen.get(base, 0) + 1
    return f"{ID_PREFIX}{base}" + (f"-{n}" if n > 1 else "")


def parse_open(text: str) -> list:
    """[{id, task, list_name, line}] for the open tasks, in file order. `line` is the index of the task's first line."""
    out, section, seen = [], "", {}
    for i, line in enumerate(text.splitlines()):
        h = _HEADING.match(line)
        if h:
            section = h.group(1)
            continue
        m = _OPEN.match(line)
        if not m or _section_name(section).lower() == "done recently":
            continue
        task = _title(m.group(1))
        prefix = _section_name(section)
        if prefix and not prefix.lower().startswith(("what can", "owner to-dos", "inbox")):
            task = f"{prefix}: {task}"
        out.append({"id": _id_for(m.group(1), seen), "task": task, "list_name": LIST_NAME, "line": i})
    return out


def _block_end(lines: list, start: int) -> int:
    """One past the last line of the task that starts at `start`: its indented sub-lines belong to it."""
    end = start + 1
    while end < len(lines) and lines[end].startswith((" ", "\t")) and lines[end].strip():
        end += 1
    return end


def _find(lines: list, text: str, todo_id: str):
    for item in parse_open(text):
        if item["id"] == todo_id:
            return item["line"]
    return None


def complete(text: str, todo_id: str):
    """The file with that task ticked and moved to the top of "Done recently", or None when there is no such open task."""
    lines = text.splitlines()
    start = _find(lines, text, todo_id)
    if start is None:
        return None
    end = _block_end(lines, start)
    block = ["- [x] " + lines[start][len("- [ ] "):]] + lines[start + 1:end]
    del lines[start:end]
    for i, line in enumerate(lines):
        if line.strip() == DONE_HEADING:
            at = i + 1
            while at < len(lines) and not lines[at].strip():
                at += 1
            lines[at:at] = block
            break
    else:
        lines += ["", DONE_HEADING, ""] + block
    return _join(lines, text)


def add(text: str, task: str) -> str:
    """The file with `task` appended to the Inbox section (made just above "Done recently" when missing)."""
    lines = text.splitlines()
    item = f"- [ ] **{_plain(task).replace('**', '')}**"
    if INBOX_HEADING in lines:
        at = lines.index(INBOX_HEADING) + 1
        while at < len(lines) and not lines[at].startswith("## "):
            at += 1
        while lines[at - 1].strip() == "":
            at -= 1
        lines.insert(at, item)
    else:
        done = next((i for i, l in enumerate(lines) if l.strip() == DONE_HEADING), len(lines))
        lines[done:done] = [INBOX_HEADING, "", item, ""]
    return _join(lines, text)


def _join(lines: list, original: str) -> str:
    nl = "\r\n" if "\r\n" in original else "\n"
    return nl.join(lines) + (nl if original.endswith(("\n", "\r\n")) else "")
