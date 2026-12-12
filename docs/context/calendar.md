# Calendar

Read when working on calendar events (`src/clUtilities.py` handlers, `src/utils/clCalendarEvents.py`, `web/js/calendar-model.js`), the web drawer (`calendar.js`, drawn as in `web-widgets.md`, Calendar drawer), or the Google Calendar integration. The look is the "U3" design from the drawer design canvas.
Related: `daemon.md` (the voice dialogue contexts), `web-ui.md`, `docs/google_calendar_plan.md`.

## Data and service (UI-independent)
Events are one JSON file each in `data/events/<id>.json` (gitignored runtime state), owned by `clUtilities.py` (`EVENTS_DIR`), which also runs notes, to-dos, alarms and reminders. Everything goes over MQTT:
| Topic (in) | Payload | Handler |
|---|---|---|
| `jarvis/sys/calendar/create` | `{event, time_str, id?}` | `handle_calendar_create`: parses `time_str` with `dateparser` (`PREFER_DATES_FROM: future`, after `normalize_time_string` fixes "a.m." / "930 pm" spellings), writes the file (1 h long, `colorId "1"`, `source: "local"`; a given `id` **overwrites** that file: that is how an edit works), republishes the list, speaks "Event 'x' scheduled for …". Missing `event` → feedback `request_calendar_add` ("What event would you like to schedule?"); missing `time_str` → `request_calendar_time` ("When is this event?"); unparseable → "I couldn't figure out the time for that event, sir." |
| `jarvis/sys/calendar/request` | `{action: read\|list}` / `{action: daily_briefing}` | `handle_calendar_list` / `handle_calendar_briefing` |
| `jarvis/sys/calendar/control` | `{action: delete, id}` | `handle_calendar_delete` (removes the file, republishes) |
| out: `jarvis/sys/calendar/status` | `{status, events:[…]}` sorted by `sort_key` | what both dashboards draw |
Two requests on `jarvis/sys/calendar/request` (`handle_calendar_request`): `calendar.list` (`{action: "list"}`, what the web drawer sends) only republishes the list; `calendar.read` (intent `calendar_read`: "what's on my calendar", `{action: "read"}`) republishes it **and speaks the next three upcoming events with their day** (`handle_calendar_agenda`: "Your next 3 events are 'Gym' today at 06:00 PM; 'Dentist' tomorrow at 09:00 AM; 'Flight' Friday, December 18 at 02:30 PM."; none: "You have nothing coming up on your calendar, sir."). The daemon lists `calendar.read` in `actuator_self_reports` so it does not add its own reply. Keep the drawer on `calendar.list`: it asks on every start and open, and must stay silent. The other spoken agenda is the **daily briefing** (the daemon requests it when an alarm is dismissed): "Good morning sir. You have N events today. Your first event is 'x' at 9:00 AM." (no events: "…no events on your calendar for today."). The dashboards create/edit by publishing `calendar/create` themselves (the web page via `bridge`; `createPayload` in `calendar-model.js` builds `{event, time_str: "yyyy-MM-dd HH:mm", id?}`) and delete with `calendar/control`.
Voice creation: the `calendar.create` schema carries `event`, `time_str` and `id` next to the older `title/time/am_pm/day/date`, because `prepare` drops unknown fields; the follow-up answers ("what event?", "when?") dispatch `calendar.create` too (`daemon.md`).

## Event model (Python `clCalendarEvents.py` and its JS port `calendar-model.js`: keep them in step)

- Events use Google Calendar's resource shape: `id`, `summary`, `start`/`end` holding `dateTime` (timed) or `date` (all-day), plus `source`. Locally created events are stored one-per-file in `data/events/` and stamped `source: "local"`.
- **Never read `ev['start']['dateTime']` directly.** Go through `src/utils/clCalendarEvents.py` (`event_start`, `is_all_day`, `time_label`, `is_upcoming`, `sort_key`, `starts_on`, `is_editable`). It converts tz-aware times to local wall-clock (don't just strip `tzinfo`), handles all-day events, and returns `None`/sorts last for unreadable events instead of raising.
- `is_editable`: only `source == "local"` (and not `readOnly`) events open the edit dialog from the sheet (there are no per-row buttons; the dialog has Delete). Google events are read-only until write-back exists.
- A new event from `+` defaults to the selected day.
- Gotcha: `strftime("%-d")` is invalid on Windows; build day numbers from `dt.day`.
- The JS port differs on purpose in two places: `timeLabel` is 24-hour `HH:MM` (Python's default is `%I:%M %p`, "All day" in both), and a bare `date` is built from its parts (`new Date("2026-11-22")` would be UTC midnight). The JS grids are Monday-first. Tests: `tests/test_clCalendarEvents.py`, `test_webCalendarModel.py`, calendar handlers in `test_clUtilities.py`.

## Google Calendar integration (prepared, not built)

Done so far: the event model above (all-day, tz-aware, `source`, read-only handling), the hollow-ring/GOOGLE-tag presentation, and the (hidden) sync label. Not done: OAuth, sync, any config keys.

Full draft plan (architecture, auth, sync, phases, tests, open questions): `docs/google_calendar_plan.md`. Decided 2026-11-21: Google sign-in on every device (Google is the sync hub, no CL-Core server), new events default to Google, primary calendar first, then a calendar-header button to choose shown calendars and a calendar switch in the create-event dialog; CL-Core's own accounts may come later, so keep the merge point provider-neutral.

Planned shape, following the MQTT-only rule:
- A new `src/clGoogleCalendar.py` service owns OAuth tokens and the Google API. It never touches the UI directly.
- It writes fetched events (`source: "google"`, ids prefixed e.g. `g_`) somewhere `handle_calendar_list` can merge them into `jarvis/sys/calendar/status` (a cache file under `data/` or a retained MQTT topic; undecided), so the UI needs no changes beyond calling `set_sync_status`.
- Write-back (create/edit/delete) would go through the existing `jarvis/sys/calendar/create` / `control` topics, routed by the event's `source`; flip `is_editable` once that exists.
- Settings would live under `settings.calendar_settings` in `core.json`; secrets (client id/secret, tokens) in `.env`/`data/`, never `core.json`.
