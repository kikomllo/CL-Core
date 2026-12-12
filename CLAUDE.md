# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

CL-Core ("JARVIS Smart Home OS") is an async, local-first home-automation and NLP system built on an MQTT pub/sub backbone. Every service is an independent process that talks to every other service only through MQTT topics — never through direct imports of another service's code.

## Commands

- **Boot the full ecosystem**: `python boot.py` (on Windows it detaches and runs with no console window; `--console` keeps it in the current window and shows the logs, see `docs/context/cross-platform.md`) — creates/updates the venv from `requirements.txt`, takes a single-instance lock on port 64000 (killing any stale ecosystem processes), then execs `clJarvis.py`. `python clJarvis.py` runs the supervisor directly if the venv is already set up.
- **Run one microservice standalone** (for debugging): `python src/clDaemon.py`, `python src/clWhisper.py`, `python src/clControl.py`, etc. — run from the repo root; each service path-hacks `sys.path` to reach `src/utils` and `src/nlp`.
- **Bypass the microphone** for text-only NLP testing: `python src/clDebug.py`.
- **Tests**: `pytest` from the repo root. The full suite takes ~5 minutes: while iterating run just the touched files (`pytest tests/test_clX.py`), and the whole suite once at the end. Single test: `pytest tests/test_clDaemon.py::TestClass::test_name -v` or `pytest -k pattern`. `tests/conftest.py` provides `mock_mqtt` (mocks `aiomqtt.Client` — no real broker needed) and `message_stream`. Async tests are marked explicitly with `@pytest.mark.asyncio`.
- **Bundle source for external LLM review**: `python clBundler.py [file ...]` → `outputs/jarvis_ai_review.txt` (defaults to the root runner + everything under `src/`, `src/utils/`, `src/nlp/`, `config/*.json`).

## Architecture (overview)

- **Entry point**: `boot.py` → `clJarvis.py`. `clJarvis.py` is the master supervisor: spawns every microservice as a subprocess, tracks health, restarts crashed modules, and can trigger a full ecosystem reboot via an MQTT directive on `jarvis/sys/manager`. Its `TeeLogger` relays every subprocess's stdout to both the console and `logs/latest_run.log` on a per-thread reader; the console side writes through the OS's legacy codepage (cp1252 on Windows), which can't encode a lot of real subprocess output (box-drawing, spinners, emoji) — `reconfigure(errors="replace")` is applied to that stream so an unencodable character gets substituted instead of raising and permanently killing that one subprocess's log relay thread.
- **Central Brain** (`src/clDaemon.py`) routes voice commands through a fast fuzzy path and a grammar-constrained SLM path; **ActionRouter** (`src/utils/clActionRouter.py`) turns an `action_id` into an MQTT topic + payload via `config/actions.json`; actuators (`clControl.py`, `clSpotify.py`, `clTerminal.py`, `clTTS.py`, `clMonitor.py`) are independent MQTT subscribers.
- The dashboard is a decoupled MQTT client: the HTML dashboard (`web/`, served by `src/clWebUI.py` and shown by the Electron desktop shell `shell/`, launched by `src/clShell.py`; status in `docs/web_ui_plan.md`; its stylesheet is one file per UI part in `web/css/`, joined by the server into `/style.css`. Without the shell (no Node) the same page works in a browser at `http://127.0.0.1:8765/`. The old PyQt6 dashboard was removed on 2026-12-12; PyQt6 stays only for the tray (`clTrayIcon.py`) and the Ultron head model. Electron needs `ELECTRON_RUN_AS_NODE` unset (VS Code sets it).
- The dual-OS codebase (Linux and Windows) means OS-specific code branches on `CURRENT_OS`.

## Topic docs — read the matching file before working on that area

Detailed notes live in separate files so they're only loaded when relevant:

| Working on | Read |
|---|---|
| `clDaemon.py`, intent routing, transcript clean-up (wake word, cut-off commands), the SLM gate, dialogue contexts, follow-ups, ducking, power-off, "restart <module>" | `docs/context/daemon.md` |
| `config/*.json`, `ActionRouter`/`actions.json`, `ConfigLoader`, `core.json` vs `core.default.json`, profiles | `docs/context/config.md` |
| `clTTS.py`, `clTTSEngines.py`, `clVoice.py`: voices, phrase cache, Ultron voice | `docs/context/tts.md` |
| `clControl.py`: WiZ/Tapo lights, `light.set`, `light_status` | `docs/context/lights.md` |
| `clSpotify.py`, lyrics providers, rewind/previous | `docs/context/spotify.md` |
| `clMic.py`, `clWhisper.py`, wake word, endpointing/VAD, barge-in/echo cancelling, input devices, voice-command latency (`[LATENCY]` log lines) | `docs/context/voice-pipeline.md` |
| OS-specific code (the Windows/Linux matrix: volume, media, eco, autostart, alarms, SSID, PTT keys, process sweeps, hidden console, two-process note) or adding a new service | `docs/context/cross-platform.md` |
| The web dashboard: `web/` (windows, layout, zoom, CSS, skins, settings pattern), `clWebUI.py` | `docs/context/web-ui.md` |
| One web widget: dock/pills, orb/head, lyrics, calendar drawer, settings tabs, Lights, Live Logs, Updates, terminal, startup cover | `docs/context/web-widgets.md` |
| Electron shell: `shell/`, `clShell.py`, overlay/fullscreen, monitors, floating windows | `docs/context/web-shell.md` |
| Skins (`clSkin.py`, the recolour mapping, `web/js/skin.js`) and the Ultron head model (`src/ui/clUltronHead*.py`, `clWebHeadExport.py`) | `docs/context/skin.md` |
| Calendar: the data and `calendar.*` topics (`clUtilities.py`), event schema/`clCalendarEvents.py`, the web drawer model, Google Calendar prep | `docs/context/calendar.md` |
| Presence monitor: `clMonitor.py`, `utils/clBeacon.py`, beacon pairing, the Settings Presence tab | `docs/context/monitor.md` |
| Automation engine: `clAutomation.py`, presence lights, `settings.automation_settings` | `docs/context/automation.md` |
| The web dashboard's Claude window (the chat): `clClaudeChat.py`, sessions/tabs, voice questions and the `[say]` summary, the chat being down, sign-in, usage limits, the CLI's stream-json protocol | `docs/context/claude-chat.md` |
| SLM training, datasets, benchmarks, model paths (`training/`) | `training/CLAUDE.md` (auto-loads when working under `training/`; read it directly when editing `config/intents.json`) |
| Voice training: Piper fine-tune, the voice dataset (`collect_voice.py`), the Ultron voice, WSL jobs | `docs/context/voice-training.md` |

`tests/test_docsDrift.py` fails when these docs name a file or MQTT topic that no longer exists, or a doc is missing from this table: fix the doc when you rename or remove something (its header says where to allow runtime/planned paths).

**Before editing code in any area above, read its topic file first** — the docs hold constraints that aren't visible from the code alone, and skipping them tends to produce plausible implementations that break later. A change spanning two areas needs both files.

**Gotchas that apply everywhere** (details in the topic files):
- Services talk only via MQTT topics, never by importing each other.
- Branch OS-specific code on `CURRENT_OS`; Linux and Windows both run the full ecosystem. A new `aiomqtt` service must set `WindowsSelectorEventLoopPolicy` on `win32` (it fails on Windows only otherwise).
- The Claude chat uses its own `CLAUDE_CONFIG_DIR` (`data/claude_bridge_config/`), never `~/.claude/` — sharing it causes lock-contention hangs.
- Every spawn of the chat's `claude` must strip inherited `CLAUDE_CODE_*` env vars.
- Never use broad `pkill -f` patterns; they can match the user's live session.

**What is still to implement is tracked in `docs/todo.md`** (every plan, owner to-dos and tech debt in one checklist): when you finish a planned item tick it there and move it to "Done recently"; when a new plan or idea is written, add it. The smart-devices plan (colour button, LSC/Tuya plug, schedules) is `docs/smart_devices_plan.md`; the Google Calendar plan is `docs/google_calendar_plan.md`.

The old Claude terminal bridge (removed 2026-12-12) is described in `docs/claude_bridge_plan.md` for history. The voice latency / local TTS / barge-in plan and status (including what is mid-flight) is in `docs/voice_latency_plan.md`. The Ultron switch (voice on every device, then theme and persona) is planned in `docs/ultron_plan.md`.

**Standing instruction for any Claude Code session working in this repo**: when the JARVIS ecosystem is running live, speak a short, one-sentence summary of what you did or what's needed next at the end of every turn by publishing to `jarvis/sys/speak`, unconditionally — not only when reached through the voice bridge. Never add `ignore_silent`: silent mode mutes these summaries like every other reply. The one exception: if your system prompt says the host application already reads your answers aloud (the bridged voice session), do not run this; the bridge speaks every final answer itself and would double it:
  ```q
  python3 -c "import paho.mqtt.publish as publish, json; publish.single('jarvis/sys/speak', json.dumps({'text': '...'}), hostname='localhost')"
  ```

## Working in this repo

- Per-machine facts (GPU, which UI, voices, training environment) are in the gitignored `CLAUDE.local.md`, auto-loaded when it exists; `.claude/settings.json` denies reading the huge folders (`models/`, the venvs, training outputs, `node_modules`).
- `training/`, `web/` and `shell/` each have a short `CLAUDE.md` that auto-loads when working there and points at the topic docs.
- `models/` (~2GB of GGUF + faster-whisper HuggingFace cache blobs) is gitignored — never read or grep into it.
- `data/` holds only gitignored per-user runtime state (`todos/`, `reminders/`, `alarms/`, `events/`) — none of it is a fixture, don't treat its contents as canonical. The versioned training datasets live separately under `training/data/`.
- When editing `config/intents.json`, the action and reply models need regenerating/retraining together — see `training/CLAUDE.md`.
