import pytest
import asyncio
import os
import sys
import json
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'src')))

from clUtilities import JarvisUtilities


@pytest.fixture
def utilities():
    u = JarvisUtilities()
    u.mqtt_client = AsyncMock()
    u.todo_md_path = os.path.join(os.path.dirname(__file__), "no-such-todo.md")      # never the repo's real tracker
    return u


class TestScheduleRouting:
    """schedule_systemd_timer must dispatch to the right OS-specific scheduler."""

    def test_routes_to_windows_task_scheduler_on_win32(self, utilities, mocker):
        mocker.patch("clUtilities.sys.platform", "win32")
        mock_schedule = mocker.patch.object(utilities, "_schedule_windows_task", return_value=True)
        scheduled_time = datetime(2026, 6, 1, 7, 30, 0)

        result = utilities.schedule_systemd_timer("jarvis-alarm", "clAlarmTrigger.py", "123", scheduled_time)

        assert result is True
        mock_schedule.assert_called_once()
        args = mock_schedule.call_args[0]
        assert args[0] == "jarvis-alarm"
        assert args[1] == "123"
        assert args[3] == scheduled_time

    def test_uses_systemd_run_on_linux(self, utilities, mocker):
        mocker.patch("clUtilities.sys.platform", "linux")
        mock_run = mocker.patch("clUtilities.subprocess.run")
        scheduled_time = datetime(2026, 6, 1, 7, 30, 0)

        result = utilities.schedule_systemd_timer("jarvis-alarm", "clAlarmTrigger.py", "123", scheduled_time)

        assert result is True
        cmd = mock_run.call_args[0][0]
        assert cmd[0] == "systemd-run"
        assert "--on-calendar=2026-06-01 07:30:00" in cmd
        assert "jarvis-alarm-123" in cmd


class TestWindowsTaskScheduling:
    """_schedule_windows_task builds a Task Scheduler XML trigger fired at
    real wall-clock time (surviving DST shifts and system sleep), instead of
    the old time.sleep()-in-a-detached-process approach."""

    def _capture_xml(self, mocker):
        written = {}
        real_fdopen = os.fdopen

        def fake_fdopen(fd, mode, encoding=None):
            f = real_fdopen(fd, mode, encoding=encoding)
            original_write = f.write

            def spy_write(data):
                written["xml"] = written.get("xml", "") + data
                return original_write(data)

            f.write = spy_write
            return f

        mocker.patch("clUtilities.os.fdopen", side_effect=fake_fdopen)
        return written

    def test_creates_task_with_wall_clock_trigger_and_wake_settings(self, utilities, mocker):
        written = self._capture_xml(mocker)
        mock_run = mocker.patch("clUtilities.subprocess.run")
        scheduled_time = datetime(2026, 6, 1, 7, 30, 0)

        result = utilities._schedule_windows_task("jarvis-alarm", "999", r"C:\path\clAlarmTrigger.py", scheduled_time)

        assert result is True
        xml = written["xml"]
        assert "<StartBoundary>2026-06-01T07:30:00</StartBoundary>" in xml
        assert "<EndBoundary>2026-06-01T08:30:00</EndBoundary>" in xml
        assert "<WakeToRun>true</WakeToRun>" in xml
        assert "<StartWhenAvailable>true</StartWhenAvailable>" in xml
        assert "999" in xml

        create_cmd = mock_run.call_args[0][0]
        assert create_cmd[:3] == ["schtasks", "/Create", "/TN"]
        assert "jarvis-alarm-999" in create_cmd

    def test_escapes_xml_special_characters_in_path(self, utilities, mocker):
        written = self._capture_xml(mocker)
        mocker.patch("clUtilities.subprocess.run")

        utilities._schedule_windows_task(
            "jarvis-reminder", "1", r"C:\Users\Test & Co\clReminderTrigger.py", datetime(2026, 1, 1, 9, 0, 0)
        )

        assert "Test &amp; Co" in written["xml"]
        assert "Test & Co" not in written["xml"]

    def test_returns_false_and_still_cleans_up_temp_file_on_schtasks_failure(self, utilities, mocker):
        import subprocess
        mocker.patch(
            "clUtilities.subprocess.run",
            side_effect=subprocess.CalledProcessError(1, "schtasks", stderr="access denied")
        )
        mock_remove = mocker.patch("clUtilities.os.remove")

        result = utilities._schedule_windows_task("jarvis-alarm", "1", "trigger.py", datetime.now())

        assert result is False
        mock_remove.assert_called_once()

    def test_task_name_format(self):
        assert JarvisUtilities._windows_task_name("jarvis-alarm", "12345") == "jarvis-alarm-12345"


class TestCancelScheduledTimer:
    """Cancelling an alarm/reminder must actually tear down whatever the OS
    scheduled -- Task Scheduler on Windows, systemd on Linux."""

    def test_windows_deletes_via_schtasks(self, mocker):
        mocker.patch("clUtilities.sys.platform", "win32")
        mock_run = mocker.patch("clUtilities.subprocess.run")

        JarvisUtilities.cancel_scheduled_timer("jarvis-alarm", "42")

        cmd = mock_run.call_args[0][0]
        assert cmd == ["schtasks", "/Delete", "/TN", "jarvis-alarm-42", "/F"]

    def test_linux_stops_and_resets_systemd_unit(self, mocker):
        mocker.patch("clUtilities.sys.platform", "linux")
        mock_run = mocker.patch("clUtilities.subprocess.run")

        JarvisUtilities.cancel_scheduled_timer("jarvis-reminder", "42")

        calls = [c.args[0] for c in mock_run.call_args_list]
        assert ["systemctl", "--user", "stop", "jarvis-reminder-42.timer"] in calls
        assert ["systemctl", "--user", "stop", "jarvis-reminder-42.service"] in calls
        assert ["systemctl", "--user", "reset-failed", "jarvis-reminder-42.*"] in calls

    def test_never_raises_even_if_subprocess_missing(self, mocker):
        mocker.patch("clUtilities.sys.platform", "win32")
        mocker.patch("clUtilities.subprocess.run", side_effect=FileNotFoundError("schtasks not found"))

        # Must not propagate -- callers (handle_alarm_delete etc.) don't expect this to raise.
        JarvisUtilities.cancel_scheduled_timer("jarvis-alarm", "42")


class TestAlarmReminderDeleteWiring:
    """The delete handlers must route cancellation through cancel_scheduled_timer
    (whichever OS backs it) rather than assuming systemctl exists.

    ALARMS_DIR/REMINDERS_DIR are redirected to a tmp_path for every test here --
    they normally point at data/alarms and data/reminders, which per CLAUDE.md
    hold live per-user runtime state, not test fixtures."""

    @pytest.fixture(autouse=True)
    def isolated_dirs(self, tmp_path, mocker):
        alarms_dir = tmp_path / "alarms"
        reminders_dir = tmp_path / "reminders"
        alarms_dir.mkdir()
        reminders_dir.mkdir()
        mocker.patch("clUtilities.ALARMS_DIR", str(alarms_dir))
        mocker.patch("clUtilities.REMINDERS_DIR", str(reminders_dir))
        return alarms_dir, reminders_dir

    @pytest.mark.asyncio
    async def test_handle_alarm_delete_cancels_and_removes_file(self, utilities, mocker, isolated_dirs):
        alarms_dir, _ = isolated_dirs
        mock_cancel = mocker.patch.object(utilities, "cancel_scheduled_timer")
        alarm_path = alarms_dir / "alarm_test_1.json"
        alarm_path.write_text(json.dumps({"id": "alarm_test_1"}))

        await utilities.handle_alarm_delete("alarm_test_1")

        mock_cancel.assert_called_once_with("jarvis-alarm", "alarm_test_1")
        assert not alarm_path.exists()

    @pytest.mark.asyncio
    async def test_handle_reminder_delete_cancels_and_removes_file(self, utilities, mocker, isolated_dirs):
        _, reminders_dir = isolated_dirs
        mock_cancel = mocker.patch.object(utilities, "cancel_scheduled_timer")
        reminder_path = reminders_dir / "reminder_test_1.json"
        reminder_path.write_text(json.dumps({"id": "reminder_test_1"}))

        await utilities.handle_reminder_delete("reminder_test_1")

        mock_cancel.assert_called_once_with("jarvis-reminder", "reminder_test_1")
        assert not reminder_path.exists()

    @pytest.mark.asyncio
    async def test_handle_reminder_create_deletes_scratch_audio_after_copying(self, utilities, mocker, isolated_dirs, tmp_path):
        """clWhisper.py's per-command scratch WAV otherwise accumulates
        forever (nothing else ever deleted it) -- once a voice-message
        reminder has its own permanent copy, the scratch original is no
        longer needed and clUtilities.py should remove it itself."""
        _, reminders_dir = isolated_dirs
        scratch_dir = tmp_path / "scratch"
        scratch_dir.mkdir()
        mocker.patch("clUtilities.SCRATCH_DIR", str(scratch_dir))
        mocker.patch.object(utilities, "schedule_systemd_timer", return_value=True)

        audio_src = scratch_dir / "voice_command_test.wav"
        audio_src.write_bytes(b"fake-wav-bytes")

        await utilities.handle_reminder_create({
            "time": "in 5 minutes",
            "task": "check the oven",
            "reminder_id": "reminder_audio_test",
            "audio_path": str(audio_src),
        })

        audio_dest = reminders_dir / "reminder_audio_test.wav"
        assert audio_dest.exists()
        assert audio_dest.read_bytes() == b"fake-wav-bytes"
        assert not audio_src.exists()

    @pytest.mark.asyncio
    async def test_handle_reminder_create_does_not_delete_audio_outside_scratch(self, utilities, mocker, isolated_dirs, tmp_path):
        """A payload-supplied audio_path pointing anywhere other than
        data/scratch/ must never be deleted -- it isn't clUtilities.py's to
        clean up, and tmp_audio_path comes straight from an MQTT payload."""
        _, reminders_dir = isolated_dirs
        scratch_dir = tmp_path / "scratch"
        scratch_dir.mkdir()
        mocker.patch("clUtilities.SCRATCH_DIR", str(scratch_dir))
        mocker.patch.object(utilities, "schedule_systemd_timer", return_value=True)

        outside_audio = tmp_path / "not_scratch" / "some_audio.wav"
        outside_audio.parent.mkdir()
        outside_audio.write_bytes(b"fake-wav-bytes")

        await utilities.handle_reminder_create({
            "time": "in 5 minutes",
            "task": "check the oven",
            "reminder_id": "reminder_audio_test_2",
            "audio_path": str(outside_audio),
        })

        assert outside_audio.exists()

    @pytest.mark.asyncio
    async def test_a_reminder_without_a_recording_makes_no_cloud_request(self, utilities, mocker, isolated_dirs):
        """Live bug: every text-created reminder called cloud edge-tts (403 since 2026-10-10), waited ~2s and logged an
        error. clReminderTrigger.py already speaks the text with the local voice when the reminder fires."""
        _, reminders_dir = isolated_dirs
        mocker.patch.object(utilities, "schedule_systemd_timer", return_value=True)
        edge = mocker.MagicMock()
        mocker.patch.dict(sys.modules, {"edge_tts": edge})

        await utilities.handle_reminder_create({"time": "in 5 minutes", "reminder_id": "reminder_no_audio"})

        edge.Communicate.assert_not_called()
        meta = json.loads((reminders_dir / "reminder_no_audio.json").read_text())
        assert meta["audio_path"] == ""
        assert meta["text"] == "you asked me to remind you"          # not the time phrase ("in 5 minutes")

    @pytest.mark.asyncio
    async def test_the_task_is_kept_as_the_spoken_reminder_text(self, utilities, mocker, isolated_dirs):
        _, reminders_dir = isolated_dirs
        mocker.patch.object(utilities, "schedule_systemd_timer", return_value=True)

        await utilities.handle_reminder_create({"time": "in 5 minutes", "task": "check the oven", "reminder_id": "reminder_task"})

        meta = json.loads((reminders_dir / "reminder_task.json").read_text())
        assert meta["text"] == "check the oven" and meta["audio_path"] == ""

    @pytest.mark.asyncio
    async def test_handle_alarm_delete_all_cancels_every_alarm(self, utilities, mocker, isolated_dirs):
        alarms_dir, _ = isolated_dirs
        mock_cancel = mocker.patch.object(utilities, "cancel_scheduled_timer")
        paths = []
        for aid in ("alarm_all_1", "alarm_all_2"):
            p = alarms_dir / f"{aid}.json"
            p.write_text(json.dumps({"id": aid}))
            paths.append(p)

        await utilities.handle_alarm_delete("all")

        cancelled_ids = {c.args[1] for c in mock_cancel.call_args_list}
        assert cancelled_ids == {"alarm_all_1", "alarm_all_2"}
        assert all(not p.exists() for p in paths)


class TestTodoCreateSilentFlag:
    """A task typed into the UI is already visible on screen the instant
    it's added -- a spoken confirmation on top of that only makes sense for
    voice-added tasks, where it's the only feedback the user gets."""

    @pytest.fixture
    def isolated_todos_dir(self, tmp_path, mocker):
        todos_dir = tmp_path / "todos"
        todos_dir.mkdir()
        mocker.patch("clUtilities.TODOS_DIR", str(todos_dir))
        return todos_dir

    def _speak_calls(self, utilities):
        return [
            c for c in utilities.mqtt_client.publish.call_args_list
            if c.args[0] == "jarvis/sys/speak"
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", [{"task": "Buy milk"}, {"task": "Buy milk", "silent": False}, {"task": "Buy milk", "silent": True}])
    async def test_the_service_never_speaks_a_confirmation_itself(self, utilities, isolated_todos_dir, payload):
        """The daemon answers a voice-added task in JARVIS's own words (and stays quiet for the UI's `silent` ones); speaking here too
        gave two confirmations ("Added to your to-do list." plus the daemon's reply)."""
        await utilities.handle_todo_create(payload)

        assert self._speak_calls(utilities) == []
        assert len(list(isolated_todos_dir.iterdir())) == 1


class TestTodoCompleteCanMarkIncomplete:
    """Unchecking a completed task in the UI now marks it incomplete again
    instead of deleting it -- handle_todo_complete takes a completed flag
    rather than always hardcoding True, so the one action covers both
    directions of the toggle."""

    @pytest.fixture
    def isolated_todos_dir(self, tmp_path, mocker):
        todos_dir = tmp_path / "todos"
        todos_dir.mkdir()
        mocker.patch("clUtilities.TODOS_DIR", str(todos_dir))
        return todos_dir

    def _write_todo(self, todos_dir, todo_id, completed):
        (todos_dir / f"{todo_id}.json").write_text(
            json.dumps({"id": todo_id, "task": "Buy milk", "completed": completed}),
            encoding="utf-8",
        )

    def _read_todo(self, todos_dir, todo_id):
        return json.loads((todos_dir / f"{todo_id}.json").read_text(encoding="utf-8"))

    @pytest.mark.asyncio
    async def test_completed_false_marks_an_incomplete_task_instead_of_deleting(self, utilities, isolated_todos_dir):
        self._write_todo(isolated_todos_dir, "1", completed=True)

        await utilities.handle_todo_complete("1", False)

        assert (isolated_todos_dir / "1.json").exists()
        assert self._read_todo(isolated_todos_dir, "1")["completed"] is False

    @pytest.mark.asyncio
    async def test_completed_true_marks_it_complete(self, utilities, isolated_todos_dir):
        self._write_todo(isolated_todos_dir, "1", completed=False)

        await utilities.handle_todo_complete("1", True)

        assert self._read_todo(isolated_todos_dir, "1")["completed"] is True

    @pytest.mark.asyncio
    async def test_omitting_completed_defaults_to_true(self, utilities, isolated_todos_dir):
        """Existing callers (e.g. a voice command) only ever pass an id --
        must keep completing by default, not just when told to explicitly."""
        self._write_todo(isolated_todos_dir, "1", completed=False)

        await utilities.handle_todo_complete("1")

        assert self._read_todo(isolated_todos_dir, "1")["completed"] is True


class TestNoteHandlers:
    """The quick-notes widget: create/update/delete/list, mirroring the
    todo handlers' shape but simpler -- a note is just free text with no
    completed state or list grouping."""

    @pytest.fixture
    def isolated_notes_dir(self, tmp_path, mocker):
        notes_dir = tmp_path / "notes"
        notes_dir.mkdir()
        mocker.patch("clUtilities.NOTES_DIR", str(notes_dir))
        return notes_dir

    def _write_note(self, notes_dir, note_id, text, title="", time_created="2026-01-01T00:00:00"):
        (notes_dir / f"{note_id}.json").write_text(
            json.dumps({"id": note_id, "title": title, "text": text, "time_created": time_created}),
            encoding="utf-8",
        )

    def _read_note(self, notes_dir, note_id):
        return json.loads((notes_dir / f"{note_id}.json").read_text(encoding="utf-8"))

    def _status_calls(self, utilities):
        return [
            c for c in utilities.mqtt_client.publish.call_args_list
            if c.args[0] == "jarvis/sys/note/status"
        ]

    @pytest.mark.asyncio
    async def test_create_writes_a_note_file_and_republishes_the_list(self, utilities, isolated_notes_dir):
        await utilities.handle_note_create({"text": "Buy milk"})

        files = list(isolated_notes_dir.glob("*.json"))
        assert len(files) == 1
        assert json.loads(files[0].read_text(encoding="utf-8"))["text"] == "Buy milk"
        assert len(self._status_calls(utilities)) == 1

    @pytest.mark.asyncio
    async def test_create_allows_an_empty_note(self, utilities, isolated_notes_dir):
        """The "+ Add Note" flow creates an empty note immediately, then the
        user types into it and it autosaves on focus-out -- creation must
        not require text up front like todo does."""
        await utilities.handle_note_create({})

        files = list(isolated_notes_dir.glob("*.json"))
        assert len(files) == 1
        assert json.loads(files[0].read_text(encoding="utf-8"))["text"] == ""

    @pytest.mark.asyncio
    async def test_creating_two_notes_back_to_back_gets_distinct_ids(self, utilities, isolated_notes_dir):
        """Unlike a todo (created after the user finishes typing a task
        name), a note is created the instant "+ Add Note" is clicked --
        second-precision ids (like todo's) could collide if two notes are
        added within the same second."""
        await utilities.handle_note_create({"text": "First"})
        await utilities.handle_note_create({"text": "Second"})

        files = list(isolated_notes_dir.glob("*.json"))
        assert len(files) == 2

    @pytest.mark.asyncio
    async def test_update_changes_the_text(self, utilities, isolated_notes_dir):
        self._write_note(isolated_notes_dir, "1", "Old text", title="Groceries")

        await utilities.handle_note_update("1", "Groceries", "New text")

        assert self._read_note(isolated_notes_dir, "1")["text"] == "New text"

    @pytest.mark.asyncio
    async def test_update_changes_the_title(self, utilities, isolated_notes_dir):
        self._write_note(isolated_notes_dir, "1", "Buy milk", title="")

        await utilities.handle_note_update("1", "Groceries", "Buy milk")

        assert self._read_note(isolated_notes_dir, "1")["title"] == "Groceries"

    @pytest.mark.asyncio
    async def test_create_stores_the_title(self, utilities, isolated_notes_dir):
        await utilities.handle_note_create({"title": "Groceries", "text": "Buy milk"})

        files = list(isolated_notes_dir.glob("*.json"))
        assert json.loads(files[0].read_text(encoding="utf-8"))["title"] == "Groceries"

    @pytest.mark.asyncio
    async def test_delete_removes_the_file(self, utilities, isolated_notes_dir):
        self._write_note(isolated_notes_dir, "1", "Buy milk")

        await utilities.handle_note_delete("1")

        assert not (isolated_notes_dir / "1.json").exists()

    @pytest.mark.asyncio
    async def test_list_sorts_newest_first_by_creation_time(self, utilities, isolated_notes_dir):
        # Sorted by time_created (stable across edits), not last-updated --
        # editing a note must not make it jump around the list mid-type.
        self._write_note(isolated_notes_dir, "1", "Oldest", time_created="2026-01-01T00:00:00")
        self._write_note(isolated_notes_dir, "2", "Newest", time_created="2026-01-03T00:00:00")
        self._write_note(isolated_notes_dir, "3", "Middle", time_created="2026-01-02T00:00:00")

        await utilities.handle_note_list()

        payload = json.loads(self._status_calls(utilities)[-1].args[1])
        assert [n["id"] for n in payload["notes"]] == ["2", "3", "1"]


class TestCalendarHandlersAcceptGoogleShapedEvents:
    """Events can arrive in Google Calendar's shape (all-day ones have start.date, not
    start.dateTime). EVENTS_DIR is redirected to a tmp_path -- it normally points at live
    per-user data/events."""

    @pytest.fixture
    def events_dir(self, tmp_path, mocker):
        d = tmp_path / "events"
        d.mkdir()
        mocker.patch("clUtilities.EVENTS_DIR", str(d))
        return d

    def _write(self, events_dir, ev):
        (events_dir / f"{ev['id']}.json").write_text(json.dumps(ev))

    @pytest.mark.asyncio
    async def test_list_sorts_mixed_and_unreadable_events_without_raising(self, utilities, events_dir):
        self._write(events_dir, {"id": "late", "summary": "Late", "start": {"dateTime": "2026-10-12T18:00:00"}})
        self._write(events_dir, {"id": "allday", "summary": "Holiday", "start": {"date": "2026-10-12"}})
        self._write(events_dir, {"id": "broken", "summary": "Broken"})

        await utilities.handle_calendar_list()

        payload = json.loads(utilities.mqtt_client.publish.call_args.args[1])
        assert [e["id"] for e in payload["events"]] == ["allday", "late", "broken"]

    @pytest.mark.asyncio
    async def test_briefing_announces_an_all_day_event_as_all_day(self, utilities, events_dir):
        today = datetime.now().date().isoformat()
        self._write(events_dir, {"id": "h", "summary": "Holiday", "start": {"date": today}})

        await utilities.handle_calendar_briefing()

        spoken = json.loads(utilities.mqtt_client.publish.call_args.args[1])["text"]
        assert "Holiday' all day" in spoken

    @pytest.mark.asyncio
    async def test_created_events_are_marked_local(self, utilities, events_dir, mocker):
        mocker.patch("clUtilities.dateparser.search.search_dates", return_value=[("x", datetime(2026, 10, 12, 9, 0))])

        await utilities.handle_calendar_create({"event": "Dentist", "time_str": "2026-10-12 09:00"})

        saved = json.loads(next(events_dir.glob("*.json")).read_text())
        assert saved["source"] == "local"


class TestCalendarAgenda:
    """"What's on my calendar" speaks the next three events with their day; the drawer's own refresh (`list`) stays silent."""

    @pytest.fixture
    def events_dir(self, tmp_path, mocker):
        d = tmp_path / "events"
        d.mkdir()
        mocker.patch("clUtilities.EVENTS_DIR", str(d))
        return d

    def _event(self, events_dir, id, summary, start):
        (events_dir / f"{id}.json").write_text(json.dumps({"id": id, "summary": summary, "start": start}))

    def _spoken(self, utilities):
        calls = [c for c in utilities.mqtt_client.publish.call_args_list if c.args[0] == "jarvis/sys/speak"]
        return [json.loads(c.args[1])["text"] for c in calls]

    @pytest.mark.asyncio
    async def test_it_names_the_next_three_with_today_tomorrow_and_a_dated_day(self, utilities, events_dir):
        now = datetime.now().replace(microsecond=0)
        later_today = now.replace(hour=23, minute=59) if now.hour < 23 else now + timedelta(seconds=30)
        tomorrow = (now + timedelta(days=1)).replace(hour=9, minute=0, second=0)
        far = (now + timedelta(days=10)).replace(hour=14, minute=30, second=0)
        self._event(events_dir, "a", "Gym", {"dateTime": later_today.isoformat()})
        self._event(events_dir, "b", "Dentist", {"dateTime": tomorrow.isoformat()})
        self._event(events_dir, "c", "Flight", {"dateTime": far.isoformat()})
        self._event(events_dir, "d", "Fourth", {"dateTime": (far + timedelta(days=5)).isoformat()})
        self._event(events_dir, "e", "Past", {"dateTime": (now - timedelta(days=2)).isoformat()})

        await utilities.handle_calendar_agenda()

        (text,) = self._spoken(utilities)
        assert text.startswith("Your next 3 events are 'Gym' today at")
        assert "'Dentist' tomorrow at 09:00 AM" in text
        assert f"'Flight' {far.strftime('%A')}, {far.strftime('%B')} {far.day} at 02:30 PM" in text
        assert "Fourth" not in text and "Past" not in text

    @pytest.mark.asyncio
    async def test_a_single_event_and_an_empty_calendar(self, utilities, events_dir):
        await utilities.handle_calendar_agenda()
        assert self._spoken(utilities) == ["You have nothing coming up on your calendar, sir."]

        utilities.mqtt_client.publish.reset_mock()
        self._event(events_dir, "x", "Holiday", {"date": (datetime.now() + timedelta(days=1)).date().isoformat()})
        await utilities.handle_calendar_agenda()
        assert self._spoken(utilities) == ["Your next event is 'Holiday' tomorrow."]

    @pytest.mark.asyncio
    async def test_the_service_speaks_for_read_but_not_for_the_drawers_list(self, events_dir, mocker):
        for action, speaks in (("read", True), ("list", False)):
            u = JarvisUtilities()
            u.mqtt_client = AsyncMock()
            u.handle_calendar_agenda = AsyncMock()
            u.handle_calendar_list = AsyncMock()
            await u.handle_calendar_request({"action": action})
            assert u.handle_calendar_agenda.called is speaks and u.handle_calendar_list.called


class TestTodoDeleteGoesToTrash:
    """Deleting a task moves it to data/todos/.trash instead of removing it, so a mis-click is recoverable."""

    @pytest.fixture
    def todos_dir(self, tmp_path, mocker):
        d = tmp_path / "todos"
        d.mkdir()
        mocker.patch("clUtilities.TODOS_DIR", str(d))
        return d

    def _write(self, d, todo_id, task="Buy milk"):
        (d / f"{todo_id}.json").write_text(json.dumps({"id": todo_id, "task": task, "completed": False}), encoding="utf-8")

    @pytest.mark.asyncio
    async def test_the_task_leaves_the_list_but_its_content_is_kept(self, utilities, todos_dir):
        self._write(todos_dir, "1")
        await utilities.handle_todo_delete("1")
        assert not (todos_dir / "1.json").exists()
        kept = list((todos_dir / ".trash").glob("1-*.json"))
        assert len(kept) == 1 and json.loads(kept[0].read_text(encoding="utf-8"))["task"] == "Buy milk"

    @pytest.mark.asyncio
    async def test_the_published_list_does_not_include_trashed_tasks(self, utilities, todos_dir):
        self._write(todos_dir, "1")
        self._write(todos_dir, "2", "Keep me")
        await utilities.handle_todo_delete("1")
        status = [c for c in utilities.mqtt_client.publish.call_args_list if c.args[0] == "jarvis/sys/todo/status"][-1]
        assert [t["id"] for t in json.loads(status.args[1])["todos"]] == ["2"]

    @pytest.mark.asyncio
    async def test_a_trashed_copy_can_be_restored_by_copying_it_back(self, utilities, todos_dir):
        self._write(todos_dir, "1")
        await utilities.handle_todo_delete("1")
        import shutil
        shutil.copy(next((todos_dir / ".trash").glob("1-*.json")), todos_dir / "1.json")
        await utilities.handle_todo_list()
        status = [c for c in utilities.mqtt_client.publish.call_args_list if c.args[0] == "jarvis/sys/todo/status"][-1]
        assert [t["id"] for t in json.loads(status.args[1])["todos"]] == ["1"]

    @pytest.mark.asyncio
    async def test_old_trash_is_pruned_by_deletion_age_not_task_age(self, utilities, todos_dir):
        import os, time
        trash = todos_dir / ".trash"
        trash.mkdir()
        stale = trash / "9-1.json"
        stale.write_text("{}", encoding="utf-8")
        old = time.time() - 31 * 86400
        os.utime(stale, (old, old))
        self._write(todos_dir, "1")
        os.utime(todos_dir / "1.json", (old, old))               # a task created long ago, deleted today
        await utilities.handle_todo_delete("1")
        assert not stale.exists()
        assert len(list(trash.glob("1-*.json"))) == 1

    @pytest.mark.asyncio
    async def test_an_unknown_id_is_a_noop(self, utilities, todos_dir):
        await utilities.handle_todo_delete("404")
        assert not (todos_dir / ".trash").exists()


class TestTodoRequestShowsTheList:
    """"Show my todo list" (voice or the text bar) must open the To-Do window, also from the overlay; the window's own refresh must not."""

    @pytest.fixture
    def todos_dir(self, tmp_path, mocker):
        d = tmp_path / "todos"
        d.mkdir()
        mocker.patch("clUtilities.TODOS_DIR", str(d))
        return d

    def _topics(self, utilities):
        return [(c.args[0], json.loads(c.args[1])) for c in utilities.mqtt_client.publish.call_args_list]

    @pytest.mark.asyncio
    async def test_a_request_without_a_source_publishes_the_list_and_asks_the_dashboard_to_show_it(self, utilities, todos_dir):
        await utilities.handle_todo_request({"action": "list"})
        topics = self._topics(utilities)
        assert ("jarvis/sys/ui_control", {"action": "show_todo"}) in topics
        assert any(t == "jarvis/sys/todo/status" for t, _ in topics)

    @pytest.mark.asyncio
    async def test_a_window_refreshing_itself_does_not_ask_to_be_shown(self, utilities, todos_dir):
        await utilities.handle_todo_request({"action": "list", "source": "ui"})
        topics = self._topics(utilities)
        assert all(t != "jarvis/sys/ui_control" for t, _ in topics)
        assert any(t == "jarvis/sys/todo/status" for t, _ in topics)

    def test_the_web_window_can_send_its_source_through_the_action_router(self):
        from utils.clActionRouter import ActionRouter
        topic, payload = ActionRouter().prepare("todo.list", source="ui")
        assert topic == "jarvis/sys/todo/request" and payload == {"action": "list", "source": "ui"}
        topic, payload = ActionRouter().prepare("todo.list")
        assert payload == {"action": "list"}


SAMPLE_MD = """# Tracker

## Owner to-dos

- [ ] **Revoke the token**: nothing needs it.

## Spotify (`docs/x.md`)

- [ ] **Reorder from Up Next**: playlists only.
  - [x] sub step done

## Done recently

- [x] Old thing
"""


class TestTodoListFromTheTrackerFile:
    """docs/todo.md is the widget's "CL-Core" list: shown, ticked and added to from the dashboard."""

    @pytest.fixture
    def tracker(self, utilities, tmp_path, mocker):
        d = tmp_path / "todos"; d.mkdir()
        mocker.patch("clUtilities.TODOS_DIR", str(d))
        md = tmp_path / "todo.md"
        md.write_text(SAMPLE_MD, encoding="utf-8")
        utilities.todo_md_path = str(md)
        return md

    def _published(self, utilities):
        calls = [c for c in utilities.mqtt_client.publish.call_args_list if c.args[0] == "jarvis/sys/todo/status"]
        return json.loads(calls[-1].args[1])["todos"]

    @pytest.mark.asyncio
    async def test_open_tasks_are_listed_with_the_cl_core_list_name(self, utilities, tracker):
        await utilities.handle_todo_list()
        todos = self._published(utilities)
        assert [t["task"] for t in todos] == ["Revoke the token", "Spotify: Reorder from Up Next"]
        assert {t["list_name"] for t in todos} == {"CL-Core"}
        assert len(todos) == 2 and all(t["id"].startswith("md-") and not t["completed"] for t in todos)

    @pytest.mark.asyncio
    async def test_ticking_moves_the_task_to_done_recently(self, utilities, tracker):
        await utilities.handle_todo_list()
        target = next(t for t in self._published(utilities) if t["task"].startswith("Spotify"))
        await utilities.handle_todo_complete(target["id"], True)

        text = tracker.read_text(encoding="utf-8")
        assert "- [ ] **Reorder from Up Next**" not in text
        done = text.split("## Done recently")[1]
        assert done.index("- [x] **Reorder from Up Next**") < done.index("Old thing")
        assert "  - [x] sub step done" in done                      # its sub-lines travel with it
        assert [t["task"] for t in self._published(utilities)] == ["Revoke the token"]

    @pytest.mark.asyncio
    async def test_a_task_added_in_the_widget_goes_to_the_inbox(self, utilities, tracker):
        await utilities.handle_todo_create({"task": "Marquee on every widget", "list_name": "CL-Core", "silent": True})
        text = tracker.read_text(encoding="utf-8")
        assert text.index("## Inbox") < text.index("- [ ] **Marquee on every widget**") < text.index("## Done recently")
        assert any(t["task"] == "Marquee on every widget" for t in self._published(utilities))

    @pytest.mark.asyncio
    async def test_deleting_a_tracker_task_from_the_widget_changes_nothing(self, utilities, tracker):
        await utilities.handle_todo_list()
        target = self._published(utilities)[0]
        await utilities.handle_todo_delete(target["id"])
        assert tracker.read_text(encoding="utf-8") == SAMPLE_MD

    @pytest.mark.asyncio
    async def test_private_lists_still_live_in_data_todos(self, utilities, tracker, tmp_path):
        await utilities.handle_todo_create({"task": "Buy milk", "list_name": "Groceries", "silent": True})
        assert tracker.read_text(encoding="utf-8") == SAMPLE_MD
        assert {t["list_name"] for t in (await self._list(utilities))} == {"Groceries", "CL-Core"}

    async def _list(self, utilities):
        await utilities.handle_todo_list()
        return self._published(utilities)

    @pytest.mark.asyncio
    async def test_an_edit_made_outside_the_widget_is_published_again(self, utilities, tracker, mocker):
        mocker.patch("clUtilities.TODO_MD_POLL_S", 0.01)
        task = asyncio.ensure_future(utilities._watch_todo_md())
        await asyncio.sleep(0.05)
        before = len([c for c in utilities.mqtt_client.publish.call_args_list if c.args[0] == "jarvis/sys/todo/status"])
        tracker.write_text(SAMPLE_MD + "\n- [ ] **Late**\n", encoding="utf-8")
        await asyncio.sleep(0.1)
        task.cancel()
        after = len([c for c in utilities.mqtt_client.publish.call_args_list if c.args[0] == "jarvis/sys/todo/status"])
        assert before == 0 and after >= 1
