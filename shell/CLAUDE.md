# shell/ (the Electron window around the dashboard)

Loaded automatically when working under `shell/`. Everything else: the root `CLAUDE.md`.

Read `docs/context/web-shell.md` first (overlay and fullscreen modes, monitors, floating windows, startup) and `docs/context/web-ui.md` for the page it shows. Python side: `src/clShell.py`, `src/utils/clShellSupport.py`.

Rules that bite here: `ELECTRON_RUN_AS_NODE` must be unset (VS Code sets it, and Electron then runs as plain Node with no window); layouts and zoom are keyed by `geo.displayKey`, never Electron's display id; `shell:display` is sent before the window is resized; the shell needs a restart for display or `main.js` changes (a page reload is not enough). Tests: `tests/test_shellGeometry.py`, `tests/test_clShell.py`, `tests/test_webFloat.py`.
