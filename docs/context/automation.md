# Automation engine (`src/clAutomation.py`)

Read when working on `clAutomation.py`, `settings.automation_settings`, or the Settings Presence tab's "Presence Lights" section (`web/js/settings-tabs.js` + `src/utils/clWebSettings.py`). The source of the events: `monitor.md`. The actuator: `lights.md`.

## What it does
A supervised service ("Automation", `modules.json`, `module_ready` = "automation") that reacts to events from other services and asks actuators to act. It only speaks MQTT: it subscribes to `jarvis/sys/presence/event`, to the retained `jarvis/sys/presence` (only to learn at startup whether you are already home) and to `jarvis/feedback`, and publishes `ActionRouter` actions (`light.set` → `home/room/all/set`); it never imports the monitor or the light service. `AutomationEngine` is pure logic (events and clock ticks in, an `outbox` of `(action_id, kwargs)` out, injectable clock and settings loader); `AutomationService` does the MQTT, ticks every second and turns the outbox into topics through `ActionRouter.prepare`.

## The one rule today: presence lights
- **Arrived** → the chosen lights turn on, only inside the evening window (default 19:00 → 07:00, wraps midnight: `in_dark_window`). Ignored if the engine already thinks you are home (`home` seeded from the retained presence state, so a monitor restart never causes a false arrival); an arrival also cancels a pending "off".
- **Left** → after `leave_delay_s` (default 5, on top of the monitor's own timeout) the chosen lights turn off, **at any time of day** (`off_on_leave`). Arriving again inside the delay cancels it.
- One `light.set {action: on|off, light_target: <name>, silent: true}` per light name; `clControl` resolves a name to one light, so a "group" is just the list of names. The rule is active only when `enabled` (master) and `presence_lights.enabled` and the list is non-empty.

## Settings: `config/core.json` → `settings.automation_settings`
`enabled` (master switch, default true), `evening_start_hour` / `evening_end_hour` (fall back to `settings.followup_settings`' 19 / 7, which the proactive follow-ups use too), and `presence_lights`: `enabled` (default **false**), `lights` (names as saved in `devices.json`), `off_on_leave` (true), `leave_delay_s`. Re-read on every presence event and when a delayed "off" fires, so edits apply without a restart; wrongly typed values are ignored. The Presence tab writes the master/light choices (web keys `automation_settings.presence_lights.enabled` and `….light.<name>`, handled by `clWebSettings.py`); the hours are edited in the file.

## Failed light commands are retried
`clControl` raises `LightCommandError` when a light cannot be reached or refuses a command, and the handler then publishes `jarvis/feedback {device: "smart_lights", status: "error", light_target, action_cmd}` (it used to log the failure and report success). The engine tracks each light it commanded (`_pending`, by name) and reacts to that feedback: an `error` matching a pending command schedules a retry `RETRY_DELAY_S` = 5 s later, `MAX_ATTEMPTS` = 3 in all (the first send plus two retries), then it logs a warning and gives up; `success` clears the entry. Feedback for any other command (a voice command's own, or a stale reply after the state changed) is ignored. A fresh command for the same light resets the attempt count, and scheduling the deferred "off" cancels any retry still pending for an "on" that is now stale.

## Known limits / next
- `clControl` updates its sticky `last_target` on every named command, so an automatic light change also changes what a bare "turn it off" means afterwards; it also falls back to the default bulb when a name matches nothing. A no-side-effect or strict mode there would make automation safer.
- No manual-override tracking yet: a light you switched yourself is still turned off on leave.
- Only presence triggers exist. Scheduled (time-of-day) triggers, weekday conditions and named groups are the planned next step; keep the rule shape "trigger + conditions + actions" so they slot in.

## Tests
`tests/test_clAutomation.py` (settings, evening window, presence lights, the service, retry on failure), `test_clWebSettings.py` (the web switches).
