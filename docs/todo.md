# CL-Core to-do list

The one place to see what is still to implement. Updated 2026-12-01. Each item says where its detail lives. **Size**: S = under an hour, M = a day or two, L = several days or more. Tick a box when it is done and move it to "Done recently" at the bottom; when a new plan is written, add it here.

## What can be worked on right now (triage, 2026-12-01)

One line per item; the detail is in the section named. Order inside a group is the order I would take them.

**Ready: code only, no owner input, testable without hardware**
5. **Windows media overlay shows the stale title after a queue jump** (S, optional, *Spotify*).
7. **Spikes (1 hour each, decide before building)**: notification feed (does Windows allow it) and embedded player (`mpv` + `yt-dlp`), *Other ideas*.
8. **Reorder from Up Next** (M, *Spotify*): the 30-minute scope check first; the search window it was waiting on now exists.

**Ready, but needs you in the room** (the work is mine, the live run is yours)
- **Spotify Browser F7**: use the window for real, then update `docs/context/spotify.md` for the browser and measure `--playback` (play with context + offset, queue) and a collaborative playlist.
- **Restart the ecosystem once**, then the live checks in *Owner to-dos* (pin/unpin, zoom, boot cover, Claude chat). Most of that branch work is already in `main`.

**One batch, GPU-heavy (pause other heavy work, ~50 min each model)**: the three `intents.json` additions that all need the same retrain: colour commands, plug phrasing ("turn off the heater", with its own spoken replies), and `spotify_transfer_here`. Do the intents and reply wording first (M), train once at the end (`training/CLAUDE.md`).

**Blocked**
- **Google Calendar, all phases**: waiting on the Google Cloud project (owner to-do). Nothing in it can be live-tested before that.
- **Ultron Phase 0 / rollout / laptop voice gate**: needs the laptop.
- **Ultron persona (3.3 wake word)**: needs a Colab training run; 3.1/3.2 (the `persona` setting, rewriting `responses.json`) are ready but should wait for the retrain batch.
- **Lyrics sync from audio**: parked until the web UI rebuild is done.

**Not worth starting yet**: adaptive endpoint (optional, risk of cutting people off), replacing the VS Code session, the "mirror the VS Code session" ideas, CL-Core's own accounts as a calendar provider.

## Owner to-dos (things only you can do)

- [ ] **Revoke the Hugging Face token** that was pasted in chat (S, security). Nothing needs it any more. (`voice_latency_plan.md`)
- [ ] **Live-check the Up Next title fix**: click a row in the queue and confirm the player shows the song that really plays. (S)
- [ ] **Restart the ecosystem once and live-check the web UI work**: pin/unpin a window (no gap, no shift, no growth), "show the logs" / "show my todo list" from the overlay (floats), zoom (Ctrl + / - / 0, Ctrl+wheel over a window: only its content scales, the title bar stays; Settings > Display), the overlay orb in the corner, the boot cover, the media widget's volume bar and the Spotify Browser at their smallest size. The branches `wip/web-ui-floating-windows`, `feat/boot-cover` and `feat/full-terminal` are already merged into `main`; `feat/claude-chat` (15 commits) and the uncommitted Spotify Browser work are not. (S) (`web_ui_plan.md`)
- [ ] **Commit the uncommitted work** on `feat/claude-chat` (Spotify Browser backend + window, media widget fixes, per-window zoom) in logical commits, then merge the branch. (S)
- [ ] **Live-check Start on login** on the desktop and on the laptop: log out and back in, JARVIS should start. (S each)
- [ ] **Re-pick the audio output device** in Settings: the pinned "Altifalantes (Realtek High Definition Audio)" no longer exists, so TTS falls back to the default. (S)
- [ ] **Barge-in live checklist** (say "Hey Jarvis, stop" over a long reply, PTT key, abort key, echo guard). (S) (`voice_latency_plan.md`)
- [ ] **Google Cloud project** (Desktop-app OAuth client, Calendar API, publish as "In production" so tokens do not expire after 7 days). Needed before the calendar. (S-M) (`google_calendar_plan.md`)

## Web front end (`docs/web_ui_plan.md`)

- [ ] **Port the dashboard from PyQt6 to HTML/CSS/JS** served by `src/clWebUI.py` (MQTT over a WebSocket bridge, no broker config). Done so far: bridge, orb, clock, media widget, window manager, dock. Left: a standalone presence view; tests; shell follow-ups: voice/keybind monitor switching, the overlay's option prompts, `ui_lite`. Supervisor wiring is done ("Web UI" in `clJarvis.py`/`modules.json`/`boot.py`). (L)

## Smart devices (`docs/smart_devices_plan.md`, in this order)

- [ ] **LSC Smart Connect plug (Tuya, local)**: built and tested with a fake device (`kind: plug`, `clTuya.py`, `tuya` branch, plug row, "all lights" excludes plugs). Live-checked 2026-11-25 on the owner's heater (on, off, toggle, colour refused; status follows). Left: voice phrasing ("turn off the heater", batch with the colour retrain). (S)
- [ ] Later: watts in the plug's row if it is an energy-meter model; skip a schedule after a manual change; voice "turn the heater on at seven". (M)
- [ ] **Voice lines for devices that are not lights**: the spoken reply to "turn off the heater" is the light wording ("lights off"). Give plugs their own replies ("heater off" / "switching the heater on"), chosen from the target's `kind` in `clControl`'s feedback or the daemon's reply path, and add plug phrasing to `config/intents.json` (`{light_target}` already routes "the heater"; check `benchmark_slm.py`). **Batch with the colour-command retrain** so the models are trained once (`training/CLAUDE.md`). (M)

## Google Calendar (`docs/google_calendar_plan.md`)

- [ ] **Phase 1, read-only sync**: `clGoogleCalendar.py`, OAuth (loopback + PKCE), cache, merge refactor in `clUtilities`, sync label, Settings tab, tests, setup doc. Primary calendar only. (L)
- [ ] **Phase 2, write-back**: create/edit/delete in Google, new events default to Google, fix the edit path that drops description/end first. (L)
- [ ] **Phase 3, several calendars**: a button on the calendar header to choose shown calendars (own colours) and a calendar switch in the create-event dialog. (M)
- [ ] Phase 4 extras: recurring "this and following", all-day creation, push local events to Google. (M)
- [ ] Later: CL-Core's own accounts as another provider (keep the merge point provider-neutral). (L)

## Spotify

- [ ] **Spotify Browser window** (decided 2026-12-01: a window opened from a new playlist circle in the media widget, not a drawer): find your playlists and songs by typing, play or queue them. Order: 30-minute API spike, then the backend (`spotify_backend_plan.md`: `library` / `search` / `playlist_tracks` / `play_uri` / `queue_add` in a new `utils/clSpotifyBrowse.py`), then the window with *My playlists* and play, then search, drill-in and queue, covers last. Liked Songs left out. (L, 7 phases) (`spotify_search_plan.md`)
  - [x] Front end built against the planned contract (`spotify_frontend_plan.md`: model + 40 tests, window, media circle, `spotify.control` schema fields), seen by screenshot against a fake service. Left for it: the real service (F7).
  - [x] Step 0 read-only half run (2026-12-01): search cap 10 confirmed, a followed playlist's songs are a 403, rows are `item`, count is `items.total`, null sizes and null entries exist (`spotify_backend_plan.md`, "Measured facts"). Still to measure: `--playback` (play with context + offset, queue), a collaborative playlist.
  - [x] **The backend** (`spotify_backend_plan.md`, built and run live on 2026-12-01: library, search, a playlist's songs, refused bad uris; `play_uri` / `queue_add` unit-tested, not run live through the service). Left: **use the window for real (F7)**, the Spotify section of `docs/context/spotify.md`, optional voice reuse of the cached library. (M)
- [ ] **Reorder from Up Next**: playlists you own only (the queue cannot be reordered through the API); needs a new permission scope; 30-minute check first; do together with search. (M) (`spotify_reorder_plan.md`)
- [ ] **Lyrics sync from audio** (parked until the web UI rebuild is done): lyrics with no timestamps drift, so sample ~4 s of system audio, run Whisper with word timestamps, match against the known lyrics and store corrected timings in the lyrics cache (`aligned`). Start with plain-only tracks ("Cem anos" by Alcool Club is the test), then an offset check for synced ones. (L, 4 slices) (`lyrics_sync_plan.md`)
- [ ] The Windows media overlay can still show the stale title after a queue jump (only the dashboard is corrected). (S, optional)
- [ ] **Known edge case, left as is (2026-11-27): Windows' media session for Spotify got stuck on one title.** Read straight from Windows (winsdk), outside JARVIS, it still named the old track (with a position that kept running) while the Web API and the Spotify app named the track really playing; the widget only mirrored Windows. The owner's account of how it started: "previous song" given through JARVIS near the end of a track, so the command raced the track change. A real track change did not clear it, because Windows itself was stuck; so it is not an ecosystem fault. Not fixed in code because every approach needs Web API requests, which the module avoids on purpose (a 20 s check was rejected). If it is picked up: no polling; spot it from the local readings alone (same title as the previous reading but a different duration) and ask the API only then, once, at most a few times per stuck track, and once on the first reading after a start; correct the title and artist for as long as that reading stays the same. What cleared it for the owner was not recorded (restarting the Spotify app is the untested guess). (S)

## Voice and NLP

- [ ] **Colour commands never match the fast path** ("change the light to red"): `config/intents.json` template + regenerate and retrain both SLMs. **Batch with the heater/plug phrasing** so the models are trained once; audition/train only with other heavy work paused. (M) (`voice_latency_plan.md`, `training/CLAUDE.md`)
- [ ] Adaptive endpoint (shorter wait for short complete commands, ~0.2 s gain, risk of cutting people off); only behind a setting. (S, optional)

## Ultron (`docs/ultron_plan.md`)

- [ ] **Phase 0**: laptop pull, `--profile lite`, laptop baseline measurement. (S)
- [ ] **Voice**: 1.4 model distribution through Hugging Face (deferred), 1.6 laptop gate, tune `light`/`full` by ear with the real voice. (M)
- [ ] **Look (Phase 2)**: tune by eye on the real dashboard; the "evil setup" extras (red-eye orb, etc.); `ui_lite` for the lite machine; then switch `"theme": "ultron"` on. (M-L)
- [ ] **Persona (Phase 3)**: 3.1 `settings.persona` and no "sir"; 3.2 rewrite `responses.json`; 3.3 train the "ultron" wake word (Colab) and make the wake word a setting; 3.4 check the intent model; 3.5 rewrite the reply dataset and retrain the reply model. (L)
- [ ] **Rollout (Phases 4-5)**: `docs/context/ultron.md`, a clear message in `boot.py` when the voice model is missing, run the measurement harness on both machines, switch the checked-in defaults only when both pass. (M)

## Replacing the VS Code session with the chat (`docs/claude_bridge_plan.md` is history)

- [ ] **Replace the VS Code session** (config-dir cutover, configurable model/permission mode per machine, token-cost measuring). (L)

## Other ideas (not started, lower priority)

- [ ] **Notification feed widget** (WhatsApp/Discord/Instagram previews read from OS notifications): 1-hour spike on whether Windows allows it first. (M) (`notification_feed_plan.md`)
- [ ] **Embedded YouTube player** (`mpv` + `yt-dlp` spike first, a web view only if that is not enough). (M) (`embedded_player_plan.md`)

## Tech debt and housekeeping


Found while rewriting the context docs from the code (2026-12-11), each checked against the code. None is a crash:
Resource check on the desktop (2026-12-14, idle ecosystem, 10 s samples): the Python services are fine (19 processes, ~1.0 GB, every one at ~0% CPU; the daemon 198 MB, TTS 142, mic 139; the 19 venv launcher stubs add ~190 MB, known). The cost is the Electron shell: ~480 MB and **~25% of one core while idle** (GPU process ~16%, renderer ~6%, main ~3%), with everything else near zero.
- [ ] **Electron idle load, what is left** (S-M). Done 2026-12-14: the chat robot's idle blink no longer loops in CSS (a looping animation makes the page produce a frame every 16 ms, and the shell's window is transparent and full-screen, so every frame is recomposited by the GPU), and idle Claude tabs end their process after 10 minutes. Measured after the orb change: GPU 6-10%, renderer 5%, main 3-5%. Still to try, in this order, re-sampling `electron.exe` (gpu-process) for 10 s each time with the dashboard idle: close every window to see what the orb alone costs; the orb canvas is `position: fixed; inset: 0`, so each of its frames damages the whole screen (a canvas just as tall as its band would not; the canvas draw itself is ~0.25 ms per frame in a headless-Edge benchmark, so the cost is the recomposite, not the drawing); the main process still uses 3-5% (look for what wakes it: `shell/main.js` has a 2 s parent check only). A dashboard on a second monitor is never covered, so the orb draws all day for nobody: done 2026-12-14, the shell reports "away" (no input for 2 minutes, OS idle time) and a settled orb drops to 8 fps; needs a shell restart. Left: a full-screen game or video over the dashboard does not stop the orb either (a transparent window is never reported as occluded).
- [ ] **Redis is unused scaffold.** `redis==8.0.0` is pinned in `requirements.txt`, `clRedisClient.py` is imported nowhere and `tests/test_redis_migration.py` is empty. Remove the pin and files, or finish the migration. (S) (`config.md`)
- [ ] **`ConfigLoader` only schema-validates `intents.json`**; the other config files are read unchecked. Decide whether that is enough. (S) (`config.md`)
- [ ] **Old layouts under Electron display ids** stay in the shell profile's localStorage (`jarvis.layout.v2` keys like `11869051`) now that layouts are keyed by monitor name + orientation; harmless, prune if it ever matters. (S) (`web-shell.md`)

- [ ] **Port the tray icon into the Electron shell, then drop PyQt6 from `requirements.txt`.** `clTrayIcon.py` (PyQt6) is the only tray and the only reason a runtime dependency on Qt remains besides the Ultron head model (`src/ui/clUltron*.py`, the generator for `gap_head.json`, also needs PyQt6 to run `clWebHeadExport.py`). (M)

- [ ] **Claude context rewrite (started 2026-12-10; backup of the old context in `c:\GitHub\CL-Core_context_backup_20261210\`, outside the repo).** Done 2026-12-11: `CLAUDE.md` router and every `docs/context/*.md` rebuilt from the code, `web_ui_plan.md` slimmed to a status page, `training/CLAUDE.md` split (SLM stays, voice training moved to `docs/context/voice-training.md`). Blind test done 2026-12-11 (six tasks; it found missing recipes and storage/reset notes, now added to `daemon.md`, `web-ui.md`, `voice-pipeline.md`, `claude-chat.md`, `tts.md`). Nested `CLAUDE.md` files exist for `training/`, `web/` and `shell/` (not `src/`: one flat folder of unrelated services). Left: (2) with approval: a generated code map (not recommended), a `CLAUDE.local.md` for the laptop (the desktop's exists; root clutter moved to `outputs/transcripts/`, deny-read rules are in `.claude/settings.json`); (3) small undocumented Qt widgets (`clMarqueeLabel`, `clNoteWidget`, `clReminderWidget`, `clUpdateWidget`, `clZoomTextEdit`) and utilities (`clColour`, `clEnvLoader`, `clLogging`). (M)

## Inbox (added from the dashboard)

- [ ] **Every widget should have a marquee when its text does not fit.**
- [ ] **Check if the included libraries can be reduced.**
- [ ] **Check if a listener for media changes can be added.**
- [ ] **Nicknames: the user can say "open (x)" and it opens an app, widget, etc.**
- [ ] **Settings widget: the options are tight against the bars and options, check the paddings and formatting of the panels.**
- [ ] **Media widget: make the 4 tab circles bigger (30/34 instead of 24/28, icons 15/17), raise the row cap from 232 to about 280, maybe show the chosen device in App Volume.**
- [ ] **Lyrics with too many lines appear in front of the UI: hide what leaves the space reserved for them, so zooming out the visualizer reveals them but a small zoom does not.**
- [ ] **A low confidence score on music does not pull a list of songs, visually.**

## Done recently

- [x] Lyrics (2026-12-15): the font cap is 320 % (was 160 %); when there is no room the previous (bottom) rows go first and one is always kept, the upcoming rows are cropped only after that (also at runtime, when a long line wraps into more rows than planned); a "Same size for every line" toggle in Settings > System > Lyrics gives every row the big size and keeps the dimmer colour, weight and fade. 14 new tests in `tests/test_webLyrics.py`; not looked at on screen yet (reload the dashboard), especially a very big font and the revolver when a previous row is dropped. `docs/context/web-widgets.md`.
- [x] Orb frame rate (2026-12-14): the orb no longer falls to 8 fps when it settles; it runs every frame while changing (including the wave height settling) and a steady 30 fps at rest (`frameGap` in `orb-model.js`, 5 tests). No presence detection: a hidden window already stops drawing. Not looked at on screen yet; if the deflation still feels slow after a reload, the cause is the easing constants in `orb.js` `step` (opacity 0.1 per tick), and if the laptop shows idle CPU, cache the bloom gradient. `docs/context/web-widgets.md`.
- [x] Claude chat: `@file` mentions and reopening closed sessions (2026-12-12): `@` in the composer lists matching project files (`clChatFiles.py`), a `↺` button in the tab row brings a closed conversation back with its history; tests in `test_clChatFiles.py`, `test_clClaudeChat.py`, `test_webChat.py`. Not looked at on screen yet. Details in `docs/context/claude-chat.md`.
- [x] Settings -> Lights: the Tapo colour correction slider and the Tuya add-device form (2026-12-12): type `tuya` with kind, device id, version, write-only local key (`.env`) and a LAN scan button; tests in `tests/test_webDevices.py`. Not looked at on screen yet. Whether 2.2 should become the default is still your call (your `core.json` has 2.2, the code default is 1).
- [x] Schedule editor (2026-12-12): a clock button on each light/plug row opens a popover to add, edit and delete that device's timed rules (time, days, on/off, brightness, off-after); saves the whole list through `/api/settings`. Still open: a colour field. Not yet looked at on screen: check it in the dashboard. `docs/context/web-widgets.md`.
- [x] Timed on/off engine in `clAutomation` (2026-12-12): weekday + time rules, grace window for missed triggers, once per day (persisted), colour/brightness for lights, the heater max-on fail-safe persisted in `data/automation_state.json`, per-machine `schedules_enabled`; 19 tests. Details in `docs/context/automation.md`.
- [x] Start on login follows the repo (2026-12-12): `boot.py` runs `clAutostart.refresh()`, which rewrites an enabled entry that points at another folder or interpreter (this also upgrades the old `python.exe` shortcut to `pythonw.exe`); `TestRefreshAtBoot` in `tests/test_clAutostart.py`. The live log-out/log-in check is still an owner to-do.
- [x] The to-do widget and this file are one list (2026-12-12): the widget's "CL-Core" list is every open task here (tick = moved to "Done recently", add = goes under Inbox, edits to the file show within ~2 s); the 41 tasks the widget held were merged into the file (nine new ones under Inbox) and moved to `data/todos/.trash/`. Details in `docs/context/web-widgets.md`.
- [x] Silent mode no longer leaks (2026-12-12): removed the `"alarm"` text exemption in `clTTS.py`; only the alarm-ringing prompts and the reminder speech/audio set `ignore_silent`, so "Alarm set for 7:00" and the other confirmations stay muted (`TestSilentMode` in `tests/test_clTTS.py`). Needs an ecosystem restart to take effect.
- [x] Removed the Claude terminal bridge (2026-12-12): `clClaudeBridge.py` and its Windows/tmux/plain backends, the session base, their tests and `claude-bridge.md` (about 1,600 lines; also the idle ~137 MB `claude` it started at boot, `tmux` and `pyte` as dependencies, the `claude.keys/control_key/resize` actions). "Ask claude" with the chat service down now asks the supervisor to start it and only says "Claude chat is offline." if it does not come up. Signing in is now a manual `claude` run with the chat's config dir (`claude-chat.md`). (M)
- [x] Retired the Qt dashboard (2026-12-12): `clUI.py`, the `src/ui` widgets (only the Ultron head model stays, it is the source of the web head), `clCalendarWidget`, the scaler/smooth-border/skin-Qt/theme helpers, `modules.json` `"UI"`, the Qt tests and docs (`qt-ui.md`, `qt-skin.md` → `skin.md`, `claude-bridge-widget.md`). Without Node the shell is switched off for the run and the dashboard stays reachable in a browser. PyQt6 stays for `clTrayIcon.py` and the head model. The Qt calibration publisher (`user_activity` on key/click) was replaced by `web/js/activity.js`. (L)
- [x] `tests/test_docsDrift.py`: the Claude docs may not name files or MQTT topics that do not exist, and every `docs/context/*.md` must be in the `CLAUDE.md` table (mutation-checked). (S)
- [x] Context-rewrite quick fixes: the mic now honours `mic_control cancel` (drops pending listening windows, test added), the stale `wakeword_diagnostics` debug flag renamed to the live `wakeword_debug_logging` in both configs, `data/notes/` gitignored, Kokoro memory figure corrected (~300 MB peak). (S)
- [x] The daemon's follow-up and alarm paths now dispatch real action ids (`todo.create`, `calendar.create` with `event`/`time_str`/`id` in its schema, `alarm.control`, new `alarm.deactivate`): they used `utilities.*` ids that were not in `actions.json`, so the answers were dropped. Test: `TestContextActionsResolve`; needs an ecosystem restart and a live try (schedule an event by voice, dismiss a ringing alarm). (S) Live-checked 2026-12-12 after a restart: the to-do follow-up ("add to my todo list" then the item) creates the task; the calendar flow (event, then time) is checked end to end without any sound by `tests/test_dialogueChains.py`; alarm-delete and alarm-dismiss are covered by unit tests plus their subscribers (`clUtilities.py`, `clAlarmTrigger.py`, the daemon) taking the payload.
- [x] "Switch music to this device" (`spotify.control` action `transfer_here`, intent `spotify_transfer_here`): moves Spotify playback to this computer through Spotify Connect (device named after the hostname, else the only Computer-type device; launches the client if it is not running; keeps play/pause state). Fast path only: the SLMs and grammar were not retrained for it yet, so retrain them with the next `intents.json` batch (`training/CLAUDE.md`). Untested live.
- [x] Retrained both SLMs for `spotify_rewind` and `spotify_prev` (`previous`) locally (RTX 2060 Super, ~50 min): the benchmark passes every category, including the 4 new cases, where the old action model failed Rewind, Gibberish and the compound reminder. The new GGUFs are in `training/jarvis-*/`; they replace the ones in `models/` the moment the daemon releases the files (an old copy is in `models/backup_before_rewind/`). The other machine needs the two files copied over by hand (`models/` is not in git).
- [x] Claude chat in the dashboard's Claude window (branch `feat/claude-chat`; `docs/context/claude-chat.md`): Claude Code in its headless streaming mode drawn as a Workbench (the conversation, and a panel with the Claude Code robot, the steps, the files changed and the permission sheet; it becomes a rail or a drawer in narrower windows), with streaming Markdown, Allow / Always / Deny permissions, slash menu from the CLI's own commands, model / permission-mode / voice chips, pasted images, Esc to stop, links through the shell, **several sessions at once** as tabs or a list, each with its own process, robot and draft, a badge when one needs you or finishes, and a title-bar pill that jumps to it), voice questions and spoken answers moved onto it, the old terminal drawing (snapshot mirror, local line editing, raw ConPTY tee, fixed-grid xterm) removed. Left: restart the ecosystem (`python boot.py`) so the supervisor starts "Claude Chat"; `@file` mentions; a list of closed sessions to reopen (the tabs themselves now survive a restart, with model, edit mode and voice flag per tab, and Claude resumes with `--resume`); not starting the terminal bridge's PTY session while the chat is online (it is still the fallback); try it on the Linux machine (the chat service is pure Python/subprocess, untested there).
- [x] Full terminal in the dashboard's Claude window (branch `feat/full-terminal`): xterm.js on a real shell kept by the new Console service, replacing the slow snapshot mirror for `/terminal` (typing, paste, colours, scrollback); the Claude window's grid now follows its height (no vertical scrollbar). Left: restart the ecosystem and use it for real; run it once on the Linux machine (`pty` backend untested there). (`web_ui_plan.md`)
- [x] Startup cover for the web dashboard (branch `feat/boot-cover`, off `main`): windows and dock stay off the screen, the orb runs alone and big, and a module readout fills until the supervisor's retained `jarvis/sys/boot_state` says online; then everything slides in filled. Left: live-check with a real restart, then merge. (`web_ui_plan.md`)
- [x] Shut down the computer by voice, with a spoken confirmation: an exact phrase, "yes", a 20 s delay that "cancel" stops (`docs/context/daemon.md`). Left: "restart the computer" (not built; today it restarts a module) and a live check of the real shutdown by the owner. Overnight voice capture (`collect_voice.py capture --unattended`, `training/CLAUDE.md`).
- [x] Customisable colour swatches in the light colour picker (web and Qt): right-click opens a colour wheel that recolours the bulb live and keeps the colour (`core.json` `settings.light_swatches`); Reset per swatch. (`smart_devices_plan.md`)
- [x] Test-suite housekeeping: the Linux-only Bluetooth scanner tests skip on Windows, the bridge env-var test no longer depends on the Claude Code session running it, and "wait cancel that command" / "please stop doing that" now abort (`wait` and `doing` are filler in `clAbort.py`; a phrase with any other content word is still a command).
- [x] Floating (unpinned) windows in the web UI, like the Qt widgets: own always-on-top window, any monitor, also from the overlay; seamless unpin/pin (no gap, exact position, Windows' open animation hidden). (`web_ui_plan.md`)
- [x] Zoom: the whole UI and per window (a factor on the fluid unit: only the content scales, window frames stay as they are); keys, Ctrl+wheel, badge, Settings. (`web_ui_plan.md`)
- [x] Light reliability (one session per Tapo bulb, timeouts that return, self-refreshing status), hidden-console boot on Windows, "restart ui module" restarting the window, overlay 200x200 in the corner and flash-free mode switch, tab-strip scrolling, session restore, to-do trash (`data/todos/.trash`), show-logs/show-todo by voice. (`daemon.md`, `cross-platform.md`, `web_ui_plan.md`)
- [x] Colour button on the Smart Lights rows (popup with 8 colours, 3 whites, brightness and white-temperature sliders; `rgb`/`temp` in `light.set`; colour fields in `light_status`; per-light `colour` override). Not committed yet. Follow-ups: the hue strip for any colour (second version); the same button in the web front end.
- [x] Start on login setting (Windows Startup shortcut, Linux XDG autostart): `c3af532`
- [x] Spotify queue-jump backend and the stale-title fix: `35ec7a8`
- [x] Clickable Up Next rows and drawer state kept across a restart: `b555951`
- [x] Web UI: the dashboard opens on the monitor it was last on (the primary one if gone) and keeps window positions, sizes and zoom levels per monitor, a monitor with nothing set for a window using the previous monitor's values. (`web_ui_plan.md` "Window layout")
- [x] Responsive layout and a layout per monitor: `d4a3f54`
- [x] Live Logs widget reads only the tail, condensed by default: `5914868`
- [x] Ultron voice picked by the skin and loudness-matched; dataset audit tools: `75fba4c`, `eaa0991`
- [x] Plans for Spotify search/reorder, notification feed, embedded player: `5e5cd62`
