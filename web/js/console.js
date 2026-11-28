// A real terminal in the dashboard: xterm.js (vendored in web/vendor/xterm, no network) drawing a session that lives in a service, over MQTT.
// Nothing is interpreted on this side or in between: keystrokes go to the session as typed (paste included) and its output comes back as it
// printed, so typing, colours, full-screen programs, selection and scrollback are a terminal's own. The session belongs to its service, not to
// this window: closing the window or restarting the dashboard leaves it (and whatever runs in it) alone, and a window that opens later gets a replay.
//
// Two kinds of terminal, because they need opposite things from the window:
//  - the shell (SHELL, src/clConsole.py) follows the window: the grid is as many cells as fit, and the shell is told the new size;
//  - the Claude session (CLAUDE, src/clClaudeBridge.py) has a FIXED grid, and the text follows the window: the grid is never resized by anyone (Claude
//    draws no input box in a grid under ~38 rows, and every resize makes its screen redraw, so resizing is where it broke), the replay is always
//    valid, and zooming only changes the text size, never the grid. A window too small for the zoom scrolls.
import { bridge } from "./bridge.js";
import { skinCss } from "./skin.js";

export const SHELL = { input: "jarvis/console/input", attach: "jarvis/console/attach", out: "jarvis/console/out",
                       missing: "The console service is not running. Restart JARVIS (python boot.py) to start it.",
                       resize: (cols, rows) => bridge.pub("jarvis/console/resize", { cols, rows }) };
// grid: the size of Claude's session. It must be the bridge's own (ClaudeSessionBase.COLS/ROWS, checked by a test).
export const CLAUDE = { input: "jarvis/claude/input", attach: "jarvis/claude/attach", out: "jarvis/claude/out", grid: { cols: 120, rows: 40 },
                        missing: "The Claude bridge did not answer. Restart JARVIS (python boot.py) to start it." };
const FONT_PX = 13;                                  // design px; the dashboard's unit scales it (zoom included)
const MIN_FONT_PX = 6;                               // the smallest text a fixed grid is fitted down to
const SCROLLBACK = 5000;

// the dashboard's orange-only scheme: every ANSI colour is a step on the amber ramp (dark to bright), so a coloured program stays readable
const ANSI = ["#3a2410", "#ff7733", "#ffbb44", "#ffd27a", "#c97a2a", "#e0884a", "#ffcf9a", "#e8d5c0",
              "#7a5a3a", "#ff9966", "#ffd070", "#ffe3a3", "#e6a05c", "#f0a870", "#ffe2c0", "#fff4e6"];
const theme = () => {
  const names = ["black", "red", "green", "yellow", "blue", "magenta", "cyan", "white"];
  const t = { background: "rgba(0,0,0,0)", foreground: skinCss("#ffe6cc"), cursor: skinCss("#ffaa00"), cursorAccent: "#140a00", selectionBackground: skinCss("rgba(255,150,0,.35)") };
  ANSI.forEach((c, i) => { t[i < 8 ? names[i] : "bright" + names[i - 8][0].toUpperCase() + names[i - 8].slice(1)] = skinCss(c); });
  return t;
};

let loading = null;
/** Loads xterm.js and its fit addon once (plain scripts: they define window.Terminal and window.FitAddon). */
export function loadXterm() {
  if (window.Terminal && window.FitAddon) return Promise.resolve();
  return loading || (loading = new Promise((resolve, reject) => {
    const css = document.createElement("link"); css.rel = "stylesheet"; css.href = "/vendor/xterm/xterm.css"; document.head.append(css);
    const script = (src) => new Promise((res, rej) => { const s = document.createElement("script"); s.src = src; s.onload = res; s.onerror = () => rej(new Error(`could not load ${src}`)); document.head.append(s); });
    script("/vendor/xterm/xterm.js").then(() => script("/vendor/xterm/addon-fit.js")).then(resolve, (e) => { loading = null; reject(e); });
  }));
}

// The unit as the terminal's own window has it (global zoom times the window's zoom), and the unit without any zoom, in px: measured with a probe,
// because a window's --u is a calc() and cannot be parsed. The ratio is the zoom this window is at.
function unitsAt(host) {
  const probe = (css) => {
    const el = document.createElement("div");
    el.style.cssText = `position:absolute;visibility:hidden;pointer-events:none;height:0;width:calc(100 * ${css});`;
    host.append(el);
    const w = el.getBoundingClientRect().width / 100;
    el.remove();
    return w;
  };
  const u = probe("var(--u)") || 1;
  return { u, ub: probe("var(--ub, var(--u))") || u };
}
const half = (n) => Math.round(n * 2) / 2;
const FONT = '"Cascadia Mono", "Cascadia Code", "JetBrains Mono", ui-monospace, Consolas, "DejaVu Sans Mono", monospace';

/** A terminal in `host` (an element with a size) on `service` (SHELL or CLAUDE). Returns { fit, focus, dispose }. Needs loadXterm() to have finished. */
export function createConsole(host, service = SHELL) {
  const fixed = service.grid || null;
  const term = new window.Terminal({ fontFamily: FONT, fontSize: Math.max(9, half(FONT_PX * unitsAt(host).u)), theme: theme(), cursorBlink: true, allowTransparency: true,
                                     scrollback: SCROLLBACK, macOptionIsMeta: true, allowProposedApi: true, ...(fixed || {}) });
  let screenHost = host;                              // where xterm lives: a fixed grid sits in a box of its own, centred in the (scrollable) host
  if (fixed) { host.classList.add("fixed"); screenHost = document.createElement("div"); screenHost.className = "cl-grid"; host.append(screenHost); }
  const fitAddon = fixed ? null : new window.FitAddon.FitAddon();
  if (fitAddon) term.loadAddon(fitAddon);
  term.open(screenHost);
  host.xterm = term;                                  // for the tests and for poking at it from the console

  let timer = 0;
  term.onData((d) => bridge.pub(service.input, d));       // a shell that ended starts again on the next key (the service does that)
  if (!fixed) term.onResize(({ cols, rows }) => service.resize(cols, rows));      // every change of size, whoever made it: the service's shell always has this size

  // copy: Ctrl+Shift+C, or Ctrl+C while something is selected (otherwise Ctrl+C interrupts the program); paste: Ctrl+V / Ctrl+Shift+V
  // (the browser's own paste event, which xterm turns into the session's input; the key itself must not also send ^V)
  term.attachCustomKeyEventHandler((e) => {
    if (e.type !== "keydown") return true;
    const k = e.key.toLowerCase();
    if (e.ctrlKey && k === "c" && (e.shiftKey || term.hasSelection())) {
      if (term.hasSelection()) navigator.clipboard?.writeText(term.getSelection()).catch(() => {});
      return false;
    }
    if (e.ctrlKey && k === "v") return false;
    return true;
  });

  let heard = false;
  const off = bridge.on(service.out, (m) => {
    if (!m || typeof m !== "object") return;
    heard = true;
    if (m.reset) {                                                    // a replay: drawn at the size it was printed at
      term.reset();
      if (m.cols && m.rows && (m.cols !== term.cols || m.rows !== term.rows)) term.resize(m.cols, m.rows);
      term.write(m.d || "", fit);                                     // (the shell is then fitted to the window; a fixed grid only re-fits its text)
      return;
    }
    if (m.d) term.write(m.d);
    if (m.exit !== undefined && m.exit !== null) { term.write("\r\n\x1b[2m[the session ended: press any key for a new one]\x1b[0m\r\n"); }
  });

  // The shell: as many cells as fit the window (the service is told through onResize).
  function fitShell() {
    term.options.fontSize = Math.max(9, half(FONT_PX * unitsAt(host).u));
    if (fitAddon.proposeDimensions()) fitAddon.fit();
  }
  // Claude: the text size at which the whole fixed grid fits the window (tight to it, at any zoom out), times the zoom in (never below 1). Measured on xterm's own screen element, so it needs
  // nothing of xterm's internals: size the text up or down until the grid fits, then let the zoom scale it (and scroll if it no longer fits).
  function fitText() {
    const cs = getComputedStyle(host);
    const w = host.offsetWidth - host.clientLeft * 2 - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);      // not clientWidth: a scrollbar must not change the answer
    const h = host.offsetHeight - host.clientTop * 2 - parseFloat(cs.paddingTop) - parseFloat(cs.paddingBottom);
    const screen = term.element && term.element.querySelector(".xterm-screen");
    if (!screen || w <= 0 || h <= 0) return;
    const set = (px) => { term.options.fontSize = px; return { w: screen.offsetWidth, h: screen.offsetHeight }; };
    let probe = 24, g = set(probe);
    if (!g.w || !g.h) return;
    let size = Math.max(MIN_FONT_PX, Math.floor(probe * Math.min(w / g.w, h / g.h) * 2) / 2);
    g = set(size);
    while ((g.w > w || g.h > h) && size > MIN_FONT_PX) g = set(size -= 0.5);      // whole-pixel cells can round up: step down until it fits
    const { u, ub } = unitsAt(host);
    set(Math.max(MIN_FONT_PX, half(size * Math.max(1, u / ub))));      // only a zoom IN scales it: zooming out would leave the grid loose in a window that does not shrink with it
  }
  function fit() {
    if (!host.clientWidth || !host.clientHeight) return;            // hidden: nothing to measure
    if (fixed) fitText(); else fitShell();
  }
  const later = () => { clearTimeout(timer); timer = setTimeout(fit, 60); };
  const ro = new ResizeObserver(later); ro.observe(host);
  window.addEventListener("jarvis-unit", later); window.addEventListener("jarvis-widget-zoom", later);

  fit();
  bridge.pub(service.attach, "1");                                   // the session starts if it is not running; whatever it printed lately comes back as a replay
  // a service that is not running never answers: say so, instead of a terminal that silently takes no input
  const quiet = setTimeout(() => { if (!heard) term.write("\x1b[33m" + service.missing + "\x1b[0m\r\n"); }, 3000);
  return {
    fit, focus: () => term.focus(),
    dispose() { off(); ro.disconnect(); clearTimeout(timer); clearTimeout(quiet); window.removeEventListener("jarvis-unit", later); window.removeEventListener("jarvis-widget-zoom", later); term.dispose(); },
  };
}
