# web/ (the dashboard page)

Loaded automatically when working under `web/`. Everything else: the root `CLAUDE.md`.

Read `docs/context/web-ui.md` first (windows, layout, zoom, CSS, skins, the settings pattern), then the doc for the widget you touch: `docs/context/web-widgets.md`; the Claude window is `docs/context/claude-chat.md`; skins and the Ultron head are `docs/context/skin.md`. Server side: `src/clWebUI.py` and `src/utils/clWeb*.py`.

Rules that bite here: plain ES modules, no build step; write colours in the JARVIS palette (they are recoloured per skin); a window's saved layout is the source of truth and is keyed per monitor (`geo.displayKey`); nothing is saved from a window that is not drawn. Tests are `tests/test_web*.py` (JS logic runs under node).
