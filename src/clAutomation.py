"""
Automation engine: reacts to events from other services and asks actuators to do things. It only
ever talks over MQTT -- it listens to the presence monitor and publishes ActionRouter actions.

Two kinds of rule. "Presence lights": when the paired device arrives in the evening the chosen
lights come on, and when it leaves they go off after a short delay. "Schedules": a device (a light or
the heater plug) is switched at a time on chosen weekdays; a plug that a schedule turns on is always
switched off again after max_on_minutes (the heater fail-safe, kept in data/automation_state.json so a
restart cannot forget it). Settings live in config/core.json -> settings.automation_settings.
"""
import asyncio
import json
import logging
import os
import sys
import time
from datetime import datetime
from typing import Callable, Dict, List, Optional, Tuple

sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..' if 'src' in __file__ else 'src'))
from utils.clLogging import setup_logging
setup_logging('AUTOMATION')

if sys.platform == 'win32':
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

import aiomqtt
from utils.clActionRouter import ActionRouter
from utils.clSchedule import DAYS, DEFAULT_GRACE_MIN, MAX_ON_CAP_MIN, clean_list, clean_schedule

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
CORE_JSON = os.path.join(REPO_ROOT, "config", "core.json")
DEVICES_JSON = os.path.join(REPO_ROOT, "config", "devices.json")
STATE_JSON = os.path.join(REPO_ROOT, "data", "automation_state.json")

PRESENCE_TOPIC = "jarvis/sys/presence"
EVENT_TOPIC = "jarvis/sys/presence/event"
FEEDBACK_TOPIC = "jarvis/feedback"

RETRY_DELAY_S = 5
MAX_ATTEMPTS = 3  # the first send plus two retries
SETTINGS_REFRESH_S = 5            # the schedules are looked at every second, core.json is re-read this often
DEFAULT_MAX_ON_MIN = 120          # a plug switched on by a schedule goes off again after this long unless the rule says otherwise

DEFAULT_SETTINGS = {
    "enabled": True,
    "schedules_enabled": True,  # per machine: turn it off on the one that should not fire them
    "schedules": [],
    "evening_start_hour": 19,   # lights only come on from this hour...
    "evening_end_hour": 7,      # ...until this one
    "presence_lights": {
        "enabled": False,
        "lights": [],          # light names as saved in devices.json
        "off_on_leave": True,
        "leave_delay_s": 5,    # extra wait after the monitor reports you left
    },
}


def plug_names(devices_path: str = DEVICES_JSON) -> set:
    """Names (lower case) of the devices marked kind "plug" in any network of devices.json: they get the max-on fail-safe."""
    try:
        with open(devices_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return set()
    groups = list((data.get("networks") or {}).values()) + [data.get("lights") or {}]
    return {str(name).lower() for group in groups if isinstance(group, dict)
            for name, dev in group.items() if isinstance(dev, dict) and str(dev.get("kind", "light")).lower() == "plug"}


def load_settings(core_path: str = CORE_JSON) -> dict:
    """Defaults overlaid with core.json's optional settings.automation_settings block."""
    try:
        with open(core_path, "r", encoding="utf-8") as f:
            core = json.load(f)
    except (OSError, ValueError):
        core = {}
    overrides = core.get("settings", {}).get("automation_settings", {})
    if not isinstance(overrides, dict):
        overrides = {}
    merged = json.loads(json.dumps(DEFAULT_SETTINGS))
    for key in ("enabled", "schedules_enabled"):
        if isinstance(overrides.get(key), bool):
            merged[key] = overrides[key]
    followup = core.get("settings", {}).get("followup_settings", {})
    for key in ("evening_start_hour", "evening_end_hour"):
        for source in (overrides, followup):
            if isinstance(source.get(key), int) and not isinstance(source.get(key), bool):
                merged[key] = source[key]
                break
    merged["schedules"] = clean_list(overrides.get("schedules"))
    rule = overrides.get("presence_lights", {})
    if isinstance(rule, dict):
        target = merged["presence_lights"]
        for key in ("enabled", "off_on_leave"):
            if isinstance(rule.get(key), bool):
                target[key] = rule[key]
        if isinstance(rule.get("lights"), list):
            target["lights"] = [str(name) for name in rule["lights"] if isinstance(name, str) and name.strip()]
        delay = rule.get("leave_delay_s")
        if isinstance(delay, (int, float)) and not isinstance(delay, bool):
            target["leave_delay_s"] = max(0, float(delay))
    return merged


def in_dark_window(now: float, settings: dict) -> bool:
    """Whether `now` falls between the evening start and end hours (overnight ranges wrap midnight)."""
    hour = datetime.fromtimestamp(now).hour
    start, end = settings["evening_start_hour"], settings["evening_end_hour"]
    return hour >= start or hour < end if start > end else start <= hour < end


class AutomationEngine:
    """Pure rule logic: feed it events and clock ticks, drain the actions it wants performed."""

    def __init__(self, settings_loader: Callable[[], dict] = load_settings,
                 clock: Callable[[], float] = time.time,
                 state_path: Optional[str] = None,
                 plug_checker: Callable[[], set] = plug_names):
        self._load_settings = settings_loader
        self._settings_cache: Optional[dict] = None
        self._settings_at = 0.0
        self.clock = clock
        self.state_path = state_path
        self.plug_checker = plug_checker
        state = self._read_state()
        self._last_fired: Dict[str, str] = state["last_fired"]       # schedule id -> "<date>@<minute of day>" it last fired or was skipped at
        self._off_due: Dict[str, float] = state["off_due"]           # device -> when its max-on "off" is due
        self.home: Optional[bool] = None
        self._leave_at: Optional[float] = None
        self.outbox: List[Tuple[str, dict]] = []
        # A light command can fail (offline bulb, a Tapo login refusal...); track it so a failure
        # gets retried instead of silently never happening. Keyed by light name.
        self._pending: Dict[str, dict] = {}
        self._retry_at: Dict[str, float] = {}

    def load_settings(self) -> dict:
        """The settings, re-read from disk at most every SETTINGS_REFRESH_S (the ticker runs every second)."""
        now = self.clock()
        if self._settings_cache is None or now - self._settings_at >= SETTINGS_REFRESH_S or now < self._settings_at:
            self._settings_cache, self._settings_at = self._load_settings(), now
        return self._settings_cache

    def _read_state(self) -> dict:
        state = {"last_fired": {}, "off_due": {}}
        try:
            with open(self.state_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, ValueError, TypeError):
            return state
        if isinstance(raw, dict):
            if isinstance(raw.get("last_fired"), dict):
                state["last_fired"] = {str(k): str(v) for k, v in raw["last_fired"].items()}
            if isinstance(raw.get("off_due"), dict):
                state["off_due"] = {str(k): float(v) for k, v in raw["off_due"].items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
        return state

    def _save_state(self):
        """What must survive a restart: which schedules fired today and which switched-on devices still owe an "off"."""
        if not self.state_path:
            return
        try:
            os.makedirs(os.path.dirname(self.state_path), exist_ok=True)
            tmp = f"{self.state_path}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"last_fired": self._last_fired, "off_due": self._off_due}, f)
            os.replace(tmp, self.state_path)
        except OSError as e:
            logging.warning(f"[AUTOMATION] Could not save {self.state_path}: {e}")

    def drain(self) -> List[Tuple[str, dict]]:
        actions, self.outbox = self.outbox, []
        return actions

    def _lights(self, action: str, settings: dict):
        for name in settings["presence_lights"]["lights"]:
            self._dispatch_light(name, action)
        logging.info(f"[AUTOMATION] Lights {action}: {', '.join(settings['presence_lights']['lights'])}.")

    def _dispatch_light(self, name: str, action: str, extra: Optional[dict] = None):
        """A fresh command (not a retry of one already in flight): resets the attempt count. `extra` (colour, brightness) rides along, retries too."""
        extra = extra or {}
        self.outbox.append(("light.set", {"action": action, "light_target": name, "silent": True, **extra}))
        self._pending[name] = {"action": action, "attempts": 1, "extra": extra}
        self._retry_at.pop(name, None)

    def on_light_feedback(self, target: str, action_cmd: str, status: str, now: Optional[float] = None):
        """A `jarvis/feedback` reply for a light command this engine issued (ignored otherwise, e.g.
        a voice command's own feedback, or a stale reply after the state changed again)."""
        pending = self._pending.get(target)
        if pending is None or pending["action"] != action_cmd:
            return
        if status == "success":
            del self._pending[target]
            self._retry_at.pop(target, None)
        elif status == "error":
            if pending["attempts"] >= MAX_ATTEMPTS:
                logging.warning(f"[AUTOMATION] Giving up on '{target}' {action_cmd} after "
                                f"{pending['attempts']} attempts.")
                del self._pending[target]
                self._retry_at.pop(target, None)
            else:
                now = self.clock() if now is None else now
                self._retry_at[target] = now + RETRY_DELAY_S

    def _active(self, settings: dict) -> bool:
        rule = settings["presence_lights"]
        return settings["enabled"] and rule["enabled"] and bool(rule["lights"])

    def on_presence_state(self, payload: dict):
        """The retained presence state, used only to learn whether you're already home at startup."""
        if self.home is None and isinstance(payload.get("present"), bool):
            self.home = payload["present"]

    def on_presence_event(self, event: str, now: Optional[float] = None):
        now = self.clock() if now is None else now
        settings = self.load_settings()
        if event == "arrived":
            was_home, self.home, self._leave_at = self.home, True, None
            if was_home:
                return  # the monitor restarted while you were home
            if self._active(settings) and in_dark_window(now, settings):
                self._lights("on", settings)
        elif event == "left":
            self.home = False
            if self._active(settings) and settings["presence_lights"]["off_on_leave"]:
                self._leave_at = now + settings["presence_lights"]["leave_delay_s"]
                # An "on" retry still in flight for one of these lights is now stale -- the
                # deferred "off" below supersedes it, so don't let it fire in the meantime.
                for name in settings["presence_lights"]["lights"]:
                    self._retry_at.pop(name, None)

    def tick(self, now: Optional[float] = None):
        now = self.clock() if now is None else now
        for name, when in list(self._retry_at.items()):
            if now >= when:
                del self._retry_at[name]
                pending = self._pending.get(name)
                if pending is None:
                    continue
                pending["attempts"] += 1
                self.outbox.append(("light.set", {"action": pending["action"], "light_target": name,
                                                   "silent": True, **pending.get("extra", {})}))
                logging.info(f"[AUTOMATION] Retrying '{name}' {pending['action']} "
                             f"(attempt {pending['attempts']}/{MAX_ATTEMPTS}).")
        self._tick_schedules(now)
        if self._leave_at is None or now < self._leave_at:
            return
        self._leave_at = None
        settings = self.load_settings()
        if self._active(settings):
            self._lights("off", settings)


    # ---- schedules -------------------------------------------------------------------------------------------------
    def _tick_schedules(self, now: float):
        for name, due in list(self._off_due.items()):             # the heater fail-safe: due now, or already past when we were off
            if now >= due:
                del self._off_due[name]
                self._dispatch_light(name, "off")
                logging.warning(f"[AUTOMATION] '{name}' was on for its maximum time: switching it off.")
                self._save_state()
        settings = self.load_settings()
        if not (settings["enabled"] and settings["schedules_enabled"]):
            return
        moment = datetime.fromtimestamp(now)
        today = moment.date().isoformat()
        if any(not mark.startswith(today) for mark in self._last_fired.values()):      # a new day: yesterday's "already fired" marks are done with
            self._last_fired = {k: v for k, v in self._last_fired.items() if v.startswith(today)}
        for rule in settings["schedules"]:
            if not rule["enabled"] or DAYS[moment.weekday()] not in rule["days"] or self._last_fired.get(rule["id"]) == f"{today}@{rule['minute']}":
                continue
            late_s = now - datetime.combine(moment.date(), datetime.min.time()).replace(hour=rule["minute"] // 60, minute=rule["minute"] % 60).timestamp()
            if late_s < 0:
                continue
            # Fired or skipped: either way not again today AT THIS TIME. The mark carries the time, so editing a rule's time (a rule just made at 07:00
            # is "missed" at once, then set to a time still ahead) makes it a new schedule for today instead of staying skipped.
            self._last_fired[rule["id"]] = f"{today}@{rule['minute']}"
            if late_s > rule["grace_minutes"] * 60:
                logging.info(f"[AUTOMATION] Schedule '{rule['id']}' was missed by {int(late_s // 60)} min: skipped.")
                self._save_state()
                continue
            self._fire_schedule(rule, now)
            self._save_state()

    def _fire_schedule(self, rule: dict, now: float):
        plugs = self.plug_checker()
        extra = {k: rule[k] for k in ("color", "lum") if rule[k] is not None} if rule["action"] == "on" else {}
        for name in rule["targets"]:
            is_plug = name.lower().replace(" ", "_") in plugs or name.lower() in plugs
            self._dispatch_light(name, rule["action"], {} if is_plug else extra)
            if rule["action"] == "off":
                self._off_due.pop(name, None)                       # an explicit "off" cancels the pending max-on one
            elif is_plug or rule["max_on_minutes"]:
                self._off_due[name] = now + (rule["max_on_minutes"] or DEFAULT_MAX_ON_MIN) * 60
        logging.info(f"[AUTOMATION] Schedule '{rule['id']}': {rule['action']} {', '.join(rule['targets'])}.")


class AutomationService:
    def __init__(self, engine: Optional[AutomationEngine] = None):
        self.engine = engine or AutomationEngine(state_path=STATE_JSON)
        self.router = ActionRouter()

    async def _flush(self, client):
        for action_id, kwargs in self.engine.drain():
            topic, payload = self.router.prepare(action_id, **kwargs)
            if topic:
                await client.publish(topic, json.dumps(payload))

    async def _ticker(self, client):
        while True:
            self.engine.tick()
            await self._flush(client)
            await asyncio.sleep(1)

    def handle_message(self, topic: str, payload: Dict):
        if topic == EVENT_TOPIC:
            self.engine.on_presence_event(str(payload.get("event")), payload.get("ts"))
        elif topic == PRESENCE_TOPIC:
            self.engine.on_presence_state(payload)
        elif topic == FEEDBACK_TOPIC and payload.get("device") == "smart_lights":
            target, action_cmd, status = payload.get("light_target"), payload.get("action_cmd"), payload.get("status")
            if target and action_cmd and status:
                self.engine.on_light_feedback(target, action_cmd, status)

    async def run(self):
        logging.info("[AUTOMATION] Online. Connecting to MQTT broker...")
        attempt = 0
        while True:
            try:
                async with aiomqtt.Client("localhost") as client:
                    attempt = 0
                    await client.subscribe(PRESENCE_TOPIC)
                    await client.subscribe(EVENT_TOPIC)
                    await client.subscribe(FEEDBACK_TOPIC)
                    await client.publish("jarvis/sys/module_ready", json.dumps({"module": "automation"}))
                    logging.info("[AUTOMATION] Subscribed. Ready.")
                    ticker = asyncio.create_task(self._ticker(client))
                    try:
                        async for message in client.messages:
                            try:
                                payload = json.loads(message.payload.decode())
                            except ValueError:
                                continue
                            if isinstance(payload, dict):
                                self.handle_message(str(message.topic), payload)
                                await self._flush(client)
                    finally:
                        ticker.cancel()
            except (aiomqtt.MqttError, OSError, ConnectionRefusedError) as e:
                delay = min(30, 2 ** attempt)
                logging.error(f"MQTT Connection Error: {e}. Retrying in {delay}s...")
                attempt += 1
                await asyncio.sleep(delay)
            except asyncio.CancelledError:
                break
            except Exception as e:
                delay = min(30, 2 ** attempt)
                logging.error(f"Unexpected automation error: {type(e).__name__}: {e}. Retrying in {delay}s...")
                attempt += 1
                await asyncio.sleep(delay)


if __name__ == "__main__":
    try:
        asyncio.run(AutomationService().run())
    except KeyboardInterrupt:
        pass
