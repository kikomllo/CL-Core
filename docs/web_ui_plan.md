# Web front end plan (status)

Why: Qt's QSS fought us (smooth-border engine, skin recolouring, scaler injector, responsive layout hacks). A web UI gets rounded borders, CSS variables for skins, grid/unit layout, canvas/SVG and `xterm.js` for free.

**How it works now is in the context docs, not here**: `docs/context/web-ui.md` (architecture, windows, layout, zoom, CSS, skins, settings pattern), `web-shell.md` (Electron: modes, monitors, floating windows), `web-widgets.md` (each widget), `claude-chat.md` (the Claude window). Skins: `skin.md`. The Qt dashboard was removed on 2026-12-12. This file only keeps status and the design sources. The earlier long-form notes (superseded Claude-terminal iterations, per-feature histories) are in git history and in the context backup `CL-Core_context_backup_20261210/`.

## Design sources (claude.ai artifacts; the web UI is built from these, not from the Qt look)
- Media Widget Concept `54d1885c-0c6a-4780-b2de-d1fea000a661` (card chrome, hover fader, App Volume rows), Media Widget Redesign `03f758a2-4e10-4700-898c-a1acbf5c08ad` (badge + shuffle/repeat, seek, queue, three circles).
- Dashboard Clock `c93ffcaa-4423-43b1-86fb-b79386789a71`, Widget Dock Row `e1a5c254-33ba-45f0-b8b0-428903733cb8` (capsule pills that grow a label, command bar), Visualizer Glow Concept `d3e3a50f-396b-4601-a2e5-bb627ad5e314` (glow on the lines), Ecosystem Palette Preview `fc531fe9-29ec-4b1a-a880-452649e6f1eb` (tokens), Lyrics Revolver `b0680b33-33f6-46f7-8e77-327055fa37b4`.
- Calendar Drawer Designs `1a444e04-2ee9-41cf-9b60-6d6a756589c0` (the chosen one is "U3", `CurrentU3.dc.html`; Lights*/Todo*/Notes* boards too).
- Ported from the `Brand*` module boards (Lights/To-Do/Notes) with the Qt widgets' data flow.
- Still to read when porting: Ultron Console `93bb5ea1-7e6d-4556-afe2-82e4af1f2458`, Light Colour Button `eb35c82d-fe3c-4254-9f92-ca68e69436d9` (to compare with the web colour popover), Claude Sign-in Code UI Sketches `b0532da2-5327-4b2c-b241-9bfe9d318a13`.
- Read them with `Artifact action=read` (single pages) or `list_files` + `read_file` (Design canvases: `project/*.dc.html`).

## Done
Bridge, orb (JARVIS skin, line glow), clock, window manager (title bar, pin/unpin = floating window), dock + command bar, media widget, lyrics revolver, Settings (all tabs), calendar drawer, audio pills, Ultron skin and head (`gap` only), Live Logs, Updates window, Claude window (chat), shell terminal (xterm), Electron shell, startup cover, per-monitor layouts and zoom (keyed by `geo.displayKey`), supervisor wiring (`"Web UI"` native service, `tests/test_webSupervisor.py`).

## Left
- A standalone presence view (the Settings Presence tab exists; the Qt dashboard has none either, so optional).
- ~~Retire `clUI.py`~~: done 2026-12-12 (the Qt dashboard, its widgets and tests are gone; PyQt6 stays for the tray and the Ultron head model).
- Shell follow-ups: monitor switching by voice/keybind (the dashboard follows the pointer today), the overlay's option prompts and resize handle, `ui_lite` for the lite machine.
- The `stages` and `sprite` Ultron heads are not ported (a setting of either falls back to `gap`); the web lyrics settings are not in the Qt `LyricsDisplay`.
- The Console (`>_` shell terminal) is not yet exercised on Linux (the `pty` backend is written and unit-tested with a fake).
- The To-Do/Notes/Media inner layouts differ from Qt on purpose (they follow the design artifacts).
