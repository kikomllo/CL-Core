import json
import logging
import asyncio
import os
import shutil
import tempfile
import time
import subprocess
from datetime import datetime, timedelta
from xml.sax.saxutils import escape as xml_escape
import aiomqtt
import dateparser.search
import re

import sys
if sys.platform == 'win32':
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..' if 'src' in __file__ else 'src'))
from utils.clLogging import setup_logging
from utils import clCalendarEvents as calendar_events
from utils import clTodoMd as todo_md
setup_logging('CLUTILITIES')

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ALARMS_DIR = os.path.join(BASE_DIR, "..", "data", "alarms")
REMINDERS_DIR = os.path.join(BASE_DIR, "..", "data", "reminders")
TODOS_DIR = os.path.join(BASE_DIR, "..", "data", "todos")
NOTES_DIR = os.path.join(BASE_DIR, "..", "data", "notes")
EVENTS_DIR = os.path.join(BASE_DIR, "..", "data", "events")
SCRATCH_DIR = os.path.join(BASE_DIR, "..", "data", "scratch")
TODO_MD_PATH = os.path.join(BASE_DIR, "..", "docs", "todo.md")          # the project tracker, shown in the To-Do window as the "CL-Core" list
TODO_MD_POLL_S = 2

os.makedirs(ALARMS_DIR, exist_ok=True)
os.makedirs(REMINDERS_DIR, exist_ok=True)
os.makedirs(TODOS_DIR, exist_ok=True)
os.makedirs(NOTES_DIR, exist_ok=True)
os.makedirs(EVENTS_DIR, exist_ok=True)

class JarvisUtilities:
    def __init__(self):
        self.mqtt_client = None
        self.todo_md_path = TODO_MD_PATH
        self._todo_md_stamp = None

    def schedule_systemd_timer(self, unit_prefix: str, script_name: str, item_id: str, scheduled_time: datetime):
        time_str = scheduled_time.strftime('%Y-%m-%d %H:%M:%S')
        trigger_script = os.path.abspath(os.path.join(BASE_DIR, "utils", script_name))

        if sys.platform == 'win32':
            return self._schedule_windows_task(unit_prefix, item_id, trigger_script, scheduled_time)

        cmd = [
            "systemd-run", 
            "--user", 
            f"--on-calendar={time_str}", 
            "--unit", f"{unit_prefix}-{item_id}",
            "python3", trigger_script, item_id
        ]
        try:
            subprocess.run(cmd, check=True, capture_output=True, text=True)
            logging.info(f"Systemd timer scheduled for {time_str} (ID: {item_id})")
            return True
        except subprocess.CalledProcessError as e:
            logging.error(f"Failed to schedule systemd timer: {e.stderr}")
            return False

    def _schedule_windows_task(self, unit_prefix: str, item_id: str, trigger_script: str, scheduled_time: datetime) -> bool:
        """Windows equivalent of systemd-run --on-calendar=, via a Task Scheduler XML task."""
        task_name = self._windows_task_name(unit_prefix, item_id)
        start_boundary = scheduled_time.strftime('%Y-%m-%dT%H:%M:%S')
        # EndBoundary is just an orphan-cleanup safety net for DeleteExpiredTaskAfter.
        end_boundary = (scheduled_time + timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M:%S')
        command = xml_escape(sys.executable)
        arguments = xml_escape(f'"{trigger_script}" {item_id}')

        xml = f'''<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers>
    <TimeTrigger>
      <StartBoundary>{start_boundary}</StartBoundary>
      <EndBoundary>{end_boundary}</EndBoundary>
      <Enabled>true</Enabled>
    </TimeTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <WakeToRun>true</WakeToRun>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <DeleteExpiredTaskAfter>PT0S</DeleteExpiredTaskAfter>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{command}</Command>
      <Arguments>{arguments}</Arguments>
    </Exec>
  </Actions>
</Task>'''

        fd, xml_path = tempfile.mkstemp(suffix=".xml")
        try:
            with os.fdopen(fd, 'w', encoding='utf-16') as f:
                f.write(xml)
            subprocess.run(
                ["schtasks", "/Create", "/TN", task_name, "/XML", xml_path, "/F"],
                check=True, capture_output=True, text=True
            )
            logging.info(f"Windows scheduled task '{task_name}' created for {start_boundary} (ID: {item_id})")
            return True
        except subprocess.CalledProcessError as e:
            logging.error(f"Failed to schedule Windows task: {e.stderr}")
            return False
        finally:
            try:
                os.remove(xml_path)
            except Exception:
                pass

    @staticmethod
    def _windows_task_name(unit_prefix: str, item_id: str) -> str:
        return f"{unit_prefix}-{item_id}"

    @staticmethod
    def cancel_windows_task(unit_prefix: str, item_id: str) -> None:
        """Windows equivalent of `systemctl --user stop`/`reset-failed`."""
        task_name = JarvisUtilities._windows_task_name(unit_prefix, item_id)
        subprocess.run(["schtasks", "/Delete", "/TN", task_name, "/F"], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    @staticmethod
    def cancel_scheduled_timer(unit_prefix: str, item_id: str) -> None:
        """Cancels a pending trigger from schedule_systemd_timer, on whichever OS scheduled it."""
        try:
            if sys.platform == 'win32':
                JarvisUtilities.cancel_windows_task(unit_prefix, item_id)
            else:
                subprocess.run(["systemctl", "--user", "stop", f"{unit_prefix}-{item_id}.timer"], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                subprocess.run(["systemctl", "--user", "stop", f"{unit_prefix}-{item_id}.service"], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                subprocess.run(["systemctl", "--user", "reset-failed", f"{unit_prefix}-{item_id}.*"], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass

    async def run(self):
        logging.info("Utilities Module Online. Listening for alarms, reminders, and todos...")
        while True:
            watcher = None
            try:
                async with aiomqtt.Client("localhost") as client:
                    self.mqtt_client = client
                    await client.subscribe("jarvis/sys/alarm/create")
                    await client.subscribe("jarvis/sys/alarm/control")
                    await client.subscribe("jarvis/sys/reminder/create")
                    await client.subscribe("jarvis/sys/reminder/control")
                    await client.subscribe("jarvis/sys/todo/create")
                    await client.subscribe("jarvis/sys/todo/control")
                    await client.subscribe("jarvis/sys/todo/request")
                    await client.subscribe("jarvis/sys/note/create")
                    await client.subscribe("jarvis/sys/note/control")
                    await client.subscribe("jarvis/sys/note/request")
                    await client.subscribe("jarvis/sys/calendar/create")
                    await client.subscribe("jarvis/sys/calendar/request")
                    await client.subscribe("jarvis/sys/calendar/control")
                    await client.publish("jarvis/sys/module_ready", json.dumps({"module": "utilities"}))
                    watcher = asyncio.create_task(self._watch_todo_md())

                    async for message in client.messages:
                        topic = message.topic.value
                        try:
                            payload = json.loads(message.payload.decode('utf-8'))
                        except json.JSONDecodeError:
                            continue
                            
                        # ALARMS
                        if topic == "jarvis/sys/alarm/create":
                            await self.handle_alarm_create(payload)
                        elif topic == "jarvis/sys/alarm/control":
                            action = payload.get("action")
                            if action in ["list", "intent_delete_alarm"]:
                                await self.handle_alarm_list(is_delete_mode=(action == "intent_delete_alarm"))
                            elif action in ["delete", "cancel"]:
                                await self.handle_alarm_delete(payload.get("id"))
                            elif action == "delete_all":
                                await self.handle_alarm_delete("all")
                                
                        # REMINDERS
                        elif topic == "jarvis/sys/reminder/create":
                            await self.handle_reminder_create(payload)
                        elif topic == "jarvis/sys/reminder/control":
                            action = payload.get("action")
                            if action in ["list", "intent_delete_reminder"]:
                                await self.handle_reminder_list(is_delete_mode=(action == "intent_delete_reminder"))
                            elif action == "delete":
                                await self.handle_reminder_delete(payload.get("id"))
                                
                        # TODOS
                        elif topic == "jarvis/sys/todo/create":
                            await self.handle_todo_create(payload)
                        elif topic == "jarvis/sys/todo/control":
                            action = payload.get("action")
                            if action == "delete":
                                await self.handle_todo_delete(payload.get("id"))
                            elif action == "complete":
                                await self.handle_todo_complete(payload.get("id"), payload.get("completed", True))
                            elif action in ("complete_named", "delete_named"):
                                await self.handle_todo_named(action, payload.get("task"))
                            elif action == "list":
                                await self.handle_todo_list()
                        elif topic == "jarvis/sys/todo/request":
                            await self.handle_todo_request(payload)

                        # NOTES
                        elif topic == "jarvis/sys/note/create":
                            await self.handle_note_create(payload)
                        elif topic == "jarvis/sys/note/control":
                            action = payload.get("action")
                            if action == "delete":
                                await self.handle_note_delete(payload.get("id"))
                            elif action == "update":
                                await self.handle_note_update(payload.get("id"), payload.get("title", ""), payload.get("text", ""))
                        elif topic == "jarvis/sys/note/request":
                            await self.handle_note_list()

                        # CALENDAR
                        elif topic == "jarvis/sys/calendar/create":
                            await self.handle_calendar_create(payload)
                        elif topic == "jarvis/sys/calendar/request":
                            await self.handle_calendar_request(payload)
                        elif topic == "jarvis/sys/calendar/control":
                            action = payload.get("action")
                            if action == "delete":
                                await self.handle_calendar_delete(payload.get("id"))
                            elif action == "delete_named":
                                await self.handle_calendar_delete_named(payload.get("event"))
                            
            except Exception as e:
                logging.error(f"MQTT Error in Utilities: {e}")
                await asyncio.sleep(5)
            finally:
                if watcher:
                    watcher.cancel()

    # -------------------------------------------------------------------------
    # ALARM LOGIC
    # -------------------------------------------------------------------------
    async def handle_alarm_list(self, is_delete_mode=False):
        alarms = []
        for file in os.listdir(ALARMS_DIR):
            if file.endswith('.json'):
                try:
                    with open(os.path.join(ALARMS_DIR, file), 'r', encoding='utf-8') as f:
                        data = json.load(f)
                        dt = datetime.fromisoformat(data['time'])
                        if dt > datetime.now():
                            alarms.append(data)
                except Exception: pass
        alarms.sort(key=lambda x: datetime.fromisoformat(x['time']))
        
        action_name = "request_delete_selection" if is_delete_mode else "list"
        await self.mqtt_client.publish("jarvis/feedback", json.dumps({
            "device": "alarms",
            "status": "success",
            "action": action_name,
            "is_delete_mode": is_delete_mode,
            "alarms": alarms
        }))

        options = []
        if is_delete_mode and alarms: options.append("[ALL] Delete All Alarms")
        for i, a in enumerate(alarms):
            dt = datetime.fromisoformat(a['time'])
            options.append(f"[{i}] {dt.strftime('%m-%d %H:%M')}")
            
        title = "Delete Alarm" if is_delete_mode else "Active Alarms"
        await self.mqtt_client.publish("jarvis/sys/ui_options", json.dumps({
            "title": title,
            "options": options if options else ["No alarms scheduled"]
        }))

    async def handle_alarm_delete(self, alarm_id):
        if not alarm_id: return
        if str(alarm_id).lower().strip() == "all":
            for file in os.listdir(ALARMS_DIR):
                if file.endswith('.json'):
                    aid = file.replace('.json', '')
                    self.cancel_scheduled_timer("jarvis-alarm", aid)
                    os.remove(os.path.join(ALARMS_DIR, file))
            await self.mqtt_client.publish("jarvis/sys/speak", json.dumps({"text": "All alarms cancelled.", "skip_ducking": True}))
            return

        self.cancel_scheduled_timer("jarvis-alarm", alarm_id)

        file_path = os.path.join(ALARMS_DIR, f"{alarm_id}.json")
        if os.path.exists(file_path): os.remove(file_path)
        await self.mqtt_client.publish("jarvis/sys/speak", json.dumps({"text": "Alarm cancelled.", "skip_ducking": True}))

    async def handle_alarm_create(self, payload):
        raw_input = payload.get("time_str") or payload.get("time") or payload.get("raw_text") or ""
        time_input = self.normalize_time_string(raw_input)

        def parse_date():
            now = datetime.now()
            dt = dateparser.parse(time_input, languages=['en'], settings={'PREFER_DATES_FROM': 'future', 'RELATIVE_BASE': now})
            if not dt:
                dates = dateparser.search.search_dates(time_input, languages=['en'], settings={'PREFER_DATES_FROM': 'future', 'RELATIVE_BASE': now})
                if dates: dt = dates[0][1]
            return dt

        scheduled_time = await asyncio.to_thread(parse_date)
        if not scheduled_time:
            logging.warning(f"[ALARM] Could not parse alarm time from '{time_input}'.")
            await self.mqtt_client.publish("jarvis/sys/speak", json.dumps({"text": "I couldn't figure out the time for that alarm, sir.", "skip_ducking": True}))
            return
            
        if scheduled_time <= datetime.now(): scheduled_time += timedelta(days=1)
            
        alarm_id = str(int(time.time()))
        alarm_data = {
            "id": alarm_id,
            "time": scheduled_time.isoformat(),
            "challenge_type": "phrase",
            "expected_answer": "turn off alarm",
            "tts_prompt": "Wake up, sir! Alarm activated. Please speak the deactivation code to dismiss."
        }
        
        with open(os.path.join(ALARMS_DIR, f"{alarm_id}.json"), "w", encoding="utf-8") as f:
            json.dump(alarm_data, f, indent=2)
            
        success = self.schedule_systemd_timer("jarvis-alarm", "clAlarmTrigger.py", alarm_id, scheduled_time)
        if success:
            display_time = scheduled_time.strftime("%I:%M %p")
            await self.mqtt_client.publish("jarvis/sys/speak", json.dumps({"text": f"Alarm set for {display_time}.", "skip_ducking": True}))
        else:
            await self.mqtt_client.publish("jarvis/sys/speak", json.dumps({"text": "Failed to set alarm timer.", "skip_ducking": True}))

    # -------------------------------------------------------------------------
    # REMINDER LOGIC
    # -------------------------------------------------------------------------
    @staticmethod
    def _reminder_list_message(reminders, is_delete_mode=False):
        """The spoken answer to 'list my reminders' (the web UI does not show the ui_options list, so this is the only output)."""
        if not reminders:
            return "You have no reminders scheduled."
        if is_delete_mode:
            return f"You have {len(reminders)} reminder{'s' if len(reminders) != 1 else ''}. Which one would you like to delete? Say its number, starting at zero."
        first = reminders[:3]
        items = "; ".join(f"{r.get('text') or 'a reminder'} at {datetime.fromisoformat(r['time']).strftime('%A %H:%M')}" for r in first)
        more = f", and {len(reminders) - 3} more" if len(reminders) > 3 else ""
        return f"You have {len(reminders)} reminder{'s' if len(reminders) != 1 else ''}: {items}{more}."

    async def handle_reminder_list(self, is_delete_mode=False):
        reminders = []
        for file in os.listdir(REMINDERS_DIR):
            if file.endswith('.json'):
                try:
                    with open(os.path.join(REMINDERS_DIR, file), 'r') as f:
                        data = json.load(f)
                        dt = datetime.fromisoformat(data['time'])
                        if dt > datetime.now():
                            reminders.append(data)
                except Exception: pass
        reminders.sort(key=lambda x: datetime.fromisoformat(x['time']))
        
        await self.mqtt_client.publish("jarvis/feedback", json.dumps({
            "device": "reminders",
            "status": "success",
            "action": "request_delete_selection" if is_delete_mode and reminders else "list",
            "is_delete_mode": is_delete_mode,
            "reminders": reminders,
            "message": self._reminder_list_message(reminders, is_delete_mode)
        }))

        options = []
        for i, r in enumerate(reminders):
            dt = datetime.fromisoformat(r['time'])
            options.append(f"[{i}] {dt.strftime('%m-%d %H:%M')} - {r['text']}")
            
        title = "Delete Reminder" if is_delete_mode else "Active Reminders"
        await self.mqtt_client.publish("jarvis/sys/ui_options", json.dumps({
            "title": title,
            "options": options if options else ["No reminders scheduled"]
        }))

    async def handle_reminder_delete(self, reminder_id):
        if not reminder_id: return
        self.cancel_scheduled_timer("jarvis-reminder", reminder_id)

        file_path = os.path.join(REMINDERS_DIR, f"{reminder_id}.json")
        audio_path = os.path.join(REMINDERS_DIR, f"{reminder_id}.mp3")
        if os.path.exists(file_path): os.remove(file_path)
        if os.path.exists(audio_path): os.remove(audio_path)
            
        await self.mqtt_client.publish("jarvis/sys/speak", json.dumps({"text": "Reminder cancelled.", "skip_ducking": True}))
        
    async def handle_reminder_create(self, payload):
        raw_time = payload.get("time") or payload.get("raw_text") or payload.get("task") or ""
        time_input = self.normalize_time_string(raw_time)
        # "remind me in 5 minutes" has no task; speaking its time phrase back ("in 5 minutes") is meaningless.
        reminder_text = payload.get("task") or payload.get("raw_text") or "you asked me to remind you"
        tmp_audio_path = payload.get("audio_path", "")

        def parse_date():
            now = datetime.now()
            dt = dateparser.parse(time_input, languages=['en'], settings={'PREFER_DATES_FROM': 'future', 'RELATIVE_BASE': now})
            if not dt:
                dates = dateparser.search.search_dates(time_input, languages=['en'], settings={'PREFER_DATES_FROM': 'future', 'RELATIVE_BASE': now})
                if dates: dt = dates[0][1]
            return dt

        dt = await asyncio.to_thread(parse_date)
        if not dt:
            logging.warning("Could not parse time from reminder text.")
            await self.mqtt_client.publish("jarvis/sys/speak", json.dumps({"text": "I couldn't figure out the time for that reminder, sir.", "skip_ducking": True}))
            return
            
        reminder_id = payload.get("reminder_id", str(int(time.time())))
        
        audio_dest = os.path.join(REMINDERS_DIR, f"{reminder_id}.mp3")
        copied_user_audio = False
        fallback_reason = "No audio_path provided in payload"
        
        if tmp_audio_path:
            if os.path.exists(tmp_audio_path):
                ext = os.path.splitext(tmp_audio_path)[1]
                if ext:
                    audio_dest = os.path.join(REMINDERS_DIR, f"{reminder_id}{ext}")
                try:
                    import shutil
                    shutil.copy2(tmp_audio_path, audio_dest)
                    logging.info(f"Copied user audio from {tmp_audio_path} to {audio_dest}")
                    copied_user_audio = True
                    # Only ever delete a path actually inside data/scratch/ (payload-supplied).
                    scratch_dir = os.path.abspath(SCRATCH_DIR)
                    if os.path.commonpath([os.path.abspath(tmp_audio_path), scratch_dir]) == scratch_dir:
                        try:
                            os.remove(tmp_audio_path)
                        except Exception:
                            pass
                except Exception as e:
                    fallback_reason = f"Failed to copy user audio: {e}"
                    logging.error(fallback_reason)
                    audio_dest = os.path.join(REMINDERS_DIR, f"{reminder_id}.mp3")
            else:
                fallback_reason = f"Provided audio_path does not exist: {tmp_audio_path}"
        
        if not copied_user_audio:
            # No recording to replay. clReminderTrigger.py speaks the text with the local voice when the reminder
            # fires, so nothing is pre-generated here (the cloud edge-tts it used to call has been 403-ing).
            logging.info(f"[REMINDER] No recorded audio ({fallback_reason}); it will be spoken live when it fires.")
            audio_dest = ""

        meta = {
            "id": reminder_id,
            "text": reminder_text,
            "time": dt.isoformat(),
            "time_created": datetime.now().isoformat(),
            "audio_path": audio_dest
        }
        with open(os.path.join(REMINDERS_DIR, f"{reminder_id}.json"), 'w') as f:
            json.dump(meta, f, indent=2)
            
        success = self.schedule_systemd_timer("jarvis-reminder", "clReminderTrigger.py", reminder_id, dt)
        if success:
            await self.mqtt_client.publish("jarvis/sys/speak", json.dumps({"text": f"Reminder scheduled for {dt.strftime('%I:%M %p')}.", "skip_ducking": True}))
        else:
            await self.mqtt_client.publish("jarvis/sys/speak", json.dumps({"text": "Failed to schedule the reminder timer.", "skip_ducking": True}))

    # -------------------------------------------------------------------------
    # TODO LOGIC
    # -------------------------------------------------------------------------
    async def handle_todo_create(self, payload):
        task = payload.get("task")
        if not task:
            task = payload.get("raw_text")
        if not task:
            await self.mqtt_client.publish("jarvis/feedback", json.dumps({
                "device": "utilities",
                "status": "success",
                "action": "request_todo_add",
                "message": "What do you want me to add to the to-do list?"
            }))
            return
            
        if payload.get("list_name") == todo_md.LIST_NAME:
            self._edit_todo_md(lambda text: todo_md.add(text, task))
            await self.handle_todo_list()
            return

        todo_id = str(int(time.time()))
        todo_data = {
            "id": todo_id,
            "task": task,
            "list_name": payload.get("list_name", "My To-Do List"),
            "time_created": datetime.now().isoformat(),
            "completed": False
        }
        
        with open(os.path.join(TODOS_DIR, f"{todo_id}.json"), "w", encoding="utf-8") as f:
            json.dump(todo_data, f, indent=2)

        # No spoken confirmation here: the daemon already answers a voice-added task in JARVIS's own words (and stays quiet
        # for the UI's `silent` ones), so speaking too made two confirmations.
        await self.handle_todo_list()

    async def handle_todo_delete(self, todo_id):
        if not todo_id: return
        if todo_md.is_md_id(todo_id):
            logging.info("[TODO] The CL-Core list is docs/todo.md: a task there is not deleted from the widget (tick it, or edit the file).")
            return await self.handle_todo_list()
        file_path = os.path.join(TODOS_DIR, f"{todo_id}.json")
        if os.path.exists(file_path):
            self._trash_todo(file_path, str(todo_id))
        await self.handle_todo_list()

    TODO_TRASH_DAYS = 30

    def _trash_todo(self, file_path, todo_id):
        """A deleted task is moved to data/todos/.trash/<id>-<deleted epoch>.json, not removed (a whole list was lost to one
        mis-click once and only a log line saved it). Restore by copying the file back to data/todos/<id>.json; entries
        older than TODO_TRASH_DAYS are pruned on the next delete. If the move fails the task is still deleted."""
        trash = os.path.join(TODOS_DIR, ".trash")
        try:
            os.makedirs(trash, exist_ok=True)
            now = time.time()
            dest = os.path.join(trash, f"{todo_id}-{int(now)}.json")
            os.replace(file_path, dest)
            os.utime(dest, (now, now))             # a rename keeps the task's old mtime; the trash ages from the deletion
            cutoff = now - self.TODO_TRASH_DAYS * 86400
            for name in os.listdir(trash):
                old = os.path.join(trash, name)
                if os.path.getmtime(old) < cutoff:
                    os.remove(old)
        except OSError as e:
            logging.error(f"Could not move todo {todo_id} to the trash ({e}); deleting it.")
            try:
                os.remove(file_path)
            except OSError:
                pass

    async def handle_todo_complete(self, todo_id, completed=True):
        if not todo_id: return
        if todo_md.is_md_id(todo_id):
            if completed:                               # un-ticking has nowhere to go back to: a done task is in "Done recently" for good
                self._edit_todo_md(lambda text: todo_md.complete(text, str(todo_id)))
            return await self.handle_todo_list()
        file_path = os.path.join(TODOS_DIR, f"{todo_id}.json")
        if os.path.exists(file_path):
            try:
                with open(file_path, "r") as f:
                    data = json.load(f)
                data["completed"] = completed
                with open(file_path, "w") as f:
                    json.dump(data, f, indent=2)
            except Exception as e:
                logging.error(f"Failed to complete todo {todo_id}: {e}")
        await self.handle_todo_list()

    @staticmethod
    def _best_name_match(name, candidates, key):
        """The candidate whose text is closest to a spoken name (fuzzy, so "buy milk" finds "buy some milk"), or None when nothing is close enough."""
        from rapidfuzz import fuzz
        name = (name or "").strip().lower()
        if not name:
            return None
        scored = [(fuzz.token_set_ratio(name, str(key(c)).lower()), c) for c in candidates]
        scored = [s for s in scored if s[0] >= 75]
        return max(scored, key=lambda s: s[0])[1] if scored else None

    async def _say_feedback(self, message, status="success"):
        await self.mqtt_client.publish("jarvis/feedback", json.dumps({"device": "utilities", "status": status, "message": message}))

    async def handle_todo_named(self, action, name):
        """"Mark <task> as done" / "delete task <task>" by voice: finds the open task by what was said, then does what a click on it would."""
        todos = []
        for file in os.listdir(TODOS_DIR):
            if file.endswith('.json'):
                try:
                    with open(os.path.join(TODOS_DIR, file), 'r', encoding='utf-8') as f:
                        todo = json.load(f)
                    if not todo.get("completed"):
                        todos.append(todo)
                except Exception: pass
        todos += self._todo_md_open()
        match = self._best_name_match(name, todos, lambda t: t.get("task", ""))
        if not match:
            return await self._say_feedback(f"I couldn't find a task called {name}, sir." if name else "Which task, sir?", "error")
        if action == "delete_named":
            if todo_md.is_md_id(match["id"]):
                return await self._say_feedback("That one lives in the CL-Core to-do file, sir; I only tick those.", "error")
            await self.handle_todo_delete(match["id"])
            return await self._say_feedback(f"Deleted {match['task']}.")
        await self.handle_todo_complete(match["id"], True)
        await self._say_feedback(f"Marked {match['task']} as done.")

    async def handle_todo_request(self, payload):
        """jarvis/sys/todo/request: publish the list; unless a dashboard window is only refreshing itself (source "ui"), also ask the
        dashboard to show it, so "show my todo list" by voice or the text bar opens the window (also from the overlay)."""
        await self.handle_todo_list()
        if (payload or {}).get("source") != "ui":
            await self.mqtt_client.publish("jarvis/sys/ui_control", json.dumps({"action": "show_todo"}))

    # docs/todo.md as the "CL-Core" list (the text rules are in utils/clTodoMd.py)
    def _read_todo_md(self):
        try:
            with open(self.todo_md_path, "r", encoding="utf-8", newline="") as f:
                return f.read()
        except OSError:
            return None

    def _todo_md_open(self):
        text = self._read_todo_md()
        return todo_md.parse_open(text) if text is not None else []

    def _edit_todo_md(self, change) -> bool:
        """Read the file, apply `change(text) -> new text or None`, write it back whole (temp file + replace, so an editor never sees half)."""
        text = self._read_todo_md()
        new = change(text) if text is not None else None
        if new is None or new == text:
            return False
        tmp = f"{self.todo_md_path}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8", newline="") as f:
                f.write(new)
            os.replace(tmp, self.todo_md_path)
        except OSError as e:
            logging.error(f"Could not write docs/todo.md ({e}).")
            return False
        self._todo_md_stamp = self._todo_md_mtime()
        return True

    def _todo_md_mtime(self):
        try:
            return os.stat(self.todo_md_path).st_mtime_ns
        except OSError:
            return None

    async def _watch_todo_md(self):
        """The file is edited outside the widget too (by hand, by Claude Code): publish the list again when it changes."""
        self._todo_md_stamp = self._todo_md_mtime()
        while True:
            await asyncio.sleep(TODO_MD_POLL_S)
            stamp = self._todo_md_mtime()
            if stamp != self._todo_md_stamp:
                self._todo_md_stamp = stamp
                await self.handle_todo_list()

    async def handle_todo_list(self):
        todos = []
        for file in os.listdir(TODOS_DIR):
            if file.endswith('.json'):
                try:
                    with open(os.path.join(TODOS_DIR, file), 'r', encoding='utf-8') as f:
                        todos.append(json.load(f))
                except Exception: pass
                
        # Sort by uncompleted first, then by time created
        todos.sort(key=lambda x: (x.get('completed', False), x.get('time_created', '')))
        todos += [{k: v for k, v in t.items() if k != "line"} | {"completed": False} for t in self._todo_md_open()]

        await self.mqtt_client.publish("jarvis/sys/todo/status", json.dumps({
            "status": "success",
            "todos": todos
        }))

    # -------------------------------------------------------------------------
    # NOTE LOGIC
    # -------------------------------------------------------------------------
    async def handle_note_create(self, payload):
        note_id = str(int(time.time() * 1000))
        note_data = {
            "id": note_id,
            "title": payload.get("title", ""),
            "text": payload.get("text") or payload.get("task") or "",          # `task`: the voice form, "take a note <words>"
            "time_created": datetime.now().isoformat(),
        }

        with open(os.path.join(NOTES_DIR, f"{note_id}.json"), "w", encoding="utf-8") as f:
            json.dump(note_data, f, indent=2)

        await self.handle_note_list()

    async def handle_note_update(self, note_id, title, text):
        if not note_id: return
        file_path = os.path.join(NOTES_DIR, f"{note_id}.json")
        if os.path.exists(file_path):
            try:
                with open(file_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                data["title"] = title
                data["text"] = text
                with open(file_path, "w", encoding="utf-8") as f:
                    json.dump(data, f, indent=2)
            except Exception as e:
                logging.error(f"Failed to update note {note_id}: {e}")
        await self.handle_note_list()

    async def handle_note_delete(self, note_id):
        if not note_id: return
        file_path = os.path.join(NOTES_DIR, f"{note_id}.json")
        if os.path.exists(file_path):
            os.remove(file_path)
        await self.handle_note_list()

    async def handle_note_list(self):
        notes = []
        for file in os.listdir(NOTES_DIR):
            if file.endswith('.json'):
                try:
                    with open(os.path.join(NOTES_DIR, file), 'r', encoding='utf-8') as f:
                        notes.append(json.load(f))
                except Exception: pass

        # Newest first -- stable across edits, since time_created never
        # changes, unlike sorting by last-updated (which would make a note
        # jump around the list while the user is still typing in it).
        notes.sort(key=lambda x: x.get('time_created', ''), reverse=True)

        await self.mqtt_client.publish("jarvis/sys/note/status", json.dumps({
            "status": "success",
            "notes": notes
        }))

    # -------------------------------------------------------------------------
    # CALENDAR LOGIC
    # -------------------------------------------------------------------------
    async def handle_calendar_create(self, payload):
        event_title = payload.get("event") or payload.get("raw_text")
        time_str = payload.get("time_str")
        
        if not event_title:
            await self.mqtt_client.publish("jarvis/feedback", json.dumps({
                "device": "utilities",
                "status": "success",
                "action": "request_calendar_add",
                "message": "What event would you like to schedule?"
            }))
            return
            
        if not time_str:
            await self.mqtt_client.publish("jarvis/feedback", json.dumps({
                "device": "utilities",
                "status": "success",
                "action": "request_calendar_time",
                "event": event_title,
                "message": "When is this event?"
            }))
            return

        time_str = self.normalize_time_string(time_str)
        
        dt_res = dateparser.search.search_dates(time_str, settings={'PREFER_DATES_FROM': 'future'})
        if not dt_res:
            await self.mqtt_client.publish("jarvis/sys/speak", json.dumps({"text": "I couldn't figure out the time for that event, sir.", "skip_ducking": True}))
            return

        dt = dt_res[0][1]
        event_id = str(payload.get("id")) if payload.get("id") else str(int(time.time()))
        
        # GCal Compatible Schema Prep
        event_data = {
            "id": event_id,
            "summary": event_title,
            "start": {
                "dateTime": dt.isoformat(),
                "timeZone": "Local"
            },
            "end": {
                "dateTime": (dt + timedelta(hours=1)).isoformat(), # Default 1 hr duration
                "timeZone": "Local"
            },
            "description": "",
            "colorId": "1",
            "source": calendar_events.SOURCE_LOCAL
        }

        with open(os.path.join(EVENTS_DIR, f"{event_id}.json"), "w", encoding="utf-8") as f:
            json.dump(event_data, f, indent=2)

        # Broadcast UI refresh with updated events array
        await self.handle_calendar_list()

        display_time = f"{dt.strftime('%B')} {dt.day} at {dt.strftime('%I:%M %p')}" if dt.date() != datetime.now().date() else dt.strftime('%I:%M %p')
        await self.mqtt_client.publish("jarvis/sys/speak", json.dumps({"text": f"Event '{event_title}' scheduled for {display_time}.", "skip_ducking": True}))

    async def handle_calendar_delete(self, event_id):
        if not event_id: return
        file_path = os.path.join(EVENTS_DIR, f"{event_id}.json")
        if os.path.exists(file_path):
            try:
                os.remove(file_path)
            except Exception as e:
                logging.error(f"Failed to delete event {event_id}: {e}")
        await self.handle_calendar_list()

    async def handle_calendar_delete_named(self, name):
        """"Delete the dentist appointment from my calendar": the upcoming local event whose title is closest to what was said."""
        events = []
        for file in os.listdir(EVENTS_DIR):
            if file.endswith('.json'):
                try:
                    with open(os.path.join(EVENTS_DIR, file), 'r', encoding='utf-8') as f:
                        event = json.load(f)
                    if calendar_events.event_source(event) == calendar_events.SOURCE_LOCAL:
                        events.append(event)
                except Exception: pass
        match = self._best_name_match(name, events, lambda e: e.get("summary", ""))
        if not match:
            return await self._say_feedback(f"I couldn't find an event called {name}, sir." if name else "Which event, sir?", "error")
        await self.handle_calendar_delete(match["id"])
        await self._say_feedback(f"Removed {match.get('summary', 'the event')} from your calendar.")

    async def handle_calendar_list(self):
        events = []
        for file in os.listdir(EVENTS_DIR):
            if file.endswith('.json'):
                try:
                    with open(os.path.join(EVENTS_DIR, file), 'r', encoding='utf-8') as f:
                        events.append(json.load(f))
                except Exception as e:
                    logging.error(f"Failed to read event {file}: {e}")
                    
        events.sort(key=calendar_events.sort_key)
        await self.mqtt_client.publish("jarvis/sys/calendar/status", json.dumps({
            "status": "success",
            "events": events
        }))

    async def handle_calendar_request(self, payload):
        """`list`: refresh the dashboard's events silently. `read`: the same, and speak the next events (the voice request).
        `daily_briefing`: today's events, after an alarm is dismissed."""
        action = payload.get("action")
        if action in ("list", "read"):
            await self.handle_calendar_list()
            if action == "read":
                await self.handle_calendar_agenda()
        elif action == "daily_briefing":
            await self.handle_calendar_briefing()

    @staticmethod
    def spoken_day(start, today):
        """"today", "tomorrow", or "Friday, December 18" (no strftime %-d: invalid on Windows)."""
        delta = (start.date() - today).days
        if delta == 0:
            return "today"
        if delta == 1:
            return "tomorrow"
        return f"{start.strftime('%A')}, {start.strftime('%B')} {start.day}"

    async def handle_calendar_agenda(self, limit=3):
        """A voice "what's on my calendar": the next `limit` upcoming events with their day and time."""
        now = datetime.now()
        upcoming = []
        for file in os.listdir(EVENTS_DIR):
            if file.endswith('.json'):
                try:
                    with open(os.path.join(EVENTS_DIR, file), 'r', encoding='utf-8') as f:
                        ev = json.load(f)
                    if calendar_events.is_upcoming(ev, now):
                        upcoming.append(ev)
                except Exception as e:
                    logging.error(f"Failed to read event {file}: {e}")
        upcoming.sort(key=calendar_events.sort_key)
        upcoming = upcoming[:limit]

        if not upcoming:
            msg = "You have nothing coming up on your calendar, sir."
        else:
            parts = []
            for ev in upcoming:
                start = calendar_events.event_start(ev)
                when = self.spoken_day(start, now.date())
                if not calendar_events.is_all_day(ev):
                    when += f" at {calendar_events.time_label(ev)}"
                parts.append(f"'{ev.get('summary', 'an event')}' {when}")
            lead = "Your next event is" if len(parts) == 1 else f"Your next {len(parts)} events are"
            msg = f"{lead} {'; '.join(parts)}."
        await self.mqtt_client.publish("jarvis/sys/speak", json.dumps({"text": msg, "skip_ducking": True}))

    async def handle_calendar_briefing(self):
        today_events = []
        now = datetime.now()
        
        for file in os.listdir(EVENTS_DIR):
            if file.endswith('.json'):
                try:
                    with open(os.path.join(EVENTS_DIR, file), 'r', encoding='utf-8') as f:
                        ev = json.load(f)
                        if calendar_events.starts_on(ev, now.date()):
                            today_events.append(ev)
                except Exception as e:
                    logging.error(f"Failed to read event {file}: {e}")

        today_events.sort(key=calendar_events.sort_key)

        def when(ev):
            return "all day" if calendar_events.is_all_day(ev) else f"at {calendar_events.time_label(ev)}"

        if not today_events:
            msg = "Good morning sir. You have no events on your calendar for today."
        else:
            msg = f"Good morning sir. You have {len(today_events)} events today. "
            if len(today_events) == 1:
                ev = today_events[0]
                msg += f"Your only event is '{ev['summary']}' {when(ev)}."
            else:
                first_ev = today_events[0]
                msg += f"Your first event is '{first_ev['summary']}' {when(first_ev)}."

        await self.mqtt_client.publish("jarvis/sys/speak", json.dumps({"text": msg, "skip_ducking": True}))

    def normalize_time_string(self, time_input):
        time_input = re.sub(r'\ba\.m\.?', 'am', time_input, flags=re.IGNORECASE)
        time_input = re.sub(r'\bp\.m\.?', 'pm', time_input, flags=re.IGNORECASE)
        time_input = re.sub(r'\b(\d{1,2})\.(\d{2})\s*(am|pm)\b', r'\1:\2 \3', time_input, flags=re.IGNORECASE)
        time_input = re.sub(r'\b([1-9])([0-5]\d)\s*(am|pm)\b', r'\1:\2 \3', time_input, flags=re.IGNORECASE)
        time_input = re.sub(r'\b(1[0-2]|0[1-9])([0-5]\d)\s*(am|pm)\b', r'\1:\2 \3', time_input, flags=re.IGNORECASE)
        time_input = re.sub(r'\b(\d{1,2})\s*(am|pm)\b', r'\1:00 \2', time_input, flags=re.IGNORECASE)
        time_input = re.sub(r'\b(\d{1,2})\s*am\s*(\d{2})\b', r'\1:\2 am', time_input, flags=re.IGNORECASE)
        time_input = re.sub(r'\b(\d{1,2})\s*pm\s*(\d{2})\b', r'\1:\2 pm', time_input, flags=re.IGNORECASE)
        time_input = re.sub(r'\b(\d{1,2})\s+(\d{2})\s*(am|pm)\b', r'\1:\2 \3', time_input, flags=re.IGNORECASE)
        return time_input

if __name__ == "__main__":
    daemon = JarvisUtilities()
    asyncio.run(daemon.run())
