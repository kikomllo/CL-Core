"""The text rules that make docs/todo.md a to-do list (src/utils/clTodoMd.py)."""
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'src')))

from utils import clTodoMd as md

DOC = """# Tracker

## Spotify (`docs/x.md`)

- [ ] **Reorder** from [Up Next](https://x): playlists only.
- [ ] **Reorder** twin with the same title.
- [x] **Ticked already**
- [ ] No bold, so the line itself is the title

## Done recently

- [x] Old thing
"""


def test_only_open_top_level_tasks_outside_done_are_listed():
    items = md.parse_open(DOC)
    assert [i["task"] for i in items] == ["Spotify: Reorder", "Spotify: Reorder", "Spotify: No bold, so the line itself is the title"]
    assert all(i["list_name"] == "CL-Core" for i in items)


def test_ids_are_stable_and_twins_differ():
    a = md.parse_open(DOC)
    b = md.parse_open("# Added above\n\n" + DOC)
    assert [i["id"] for i in a] == [i["id"] for i in b]
    assert len({i["id"] for i in a}) == 3


def test_a_long_line_is_cut_for_the_row():
    item = md.parse_open("## A\n\n- [ ] " + "word " * 100 + "\n")[0]
    assert len(item["task"]) <= len("A: ") + md.MAX_TASK


def test_complete_moves_the_block_to_the_top_of_done_and_keeps_line_endings():
    crlf = DOC.replace("\n", "\r\n")
    target = md.parse_open(crlf)[0]["id"]
    out = md.complete(crlf, target)
    assert out.count("\r\n") == out.count("\n")                       # no bare LF slipped in
    done = out.split("## Done recently")[1]
    assert done.index("- [x] **Reorder** from") < done.index("Old thing")
    assert "- [ ] **Reorder** from" not in out


def test_complete_of_a_missing_task_is_none():
    assert md.complete(DOC, "md-00000000") is None


def test_add_creates_the_inbox_above_done_then_appends_to_it():
    once = md.add(DOC, "First **idea**")
    assert once.index(md.INBOX_HEADING) < once.index("- [ ] **First idea**") < once.index(md.DONE_HEADING)
    twice = md.add(once, "Second")
    assert twice.count(md.INBOX_HEADING) == 1
    assert twice.index("**First idea**") < twice.index("**Second**") < twice.index(md.DONE_HEADING)


def test_the_real_tracker_parses_with_unique_ids():
    path = os.path.join(os.path.dirname(__file__), '..', 'docs', 'todo.md')
    items = md.parse_open(open(path, encoding="utf-8").read())
    assert items and len({i["id"] for i in items}) == len(items)
