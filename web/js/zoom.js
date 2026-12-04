// The zoom state and its input (keys, Ctrl+wheel, a badge that says the level). The maths is in zoom-model.js. The state is kept in localStorage,
// which the dashboard and every floating window share, so a change in one reaches the others through the "storage" event.
import { clampZoom, stepZoom, wheelSteps, zoomKey, parseZoomStore, percent, WIDGET_RANGE, TERMINAL_RANGE, TERMINAL_DEFAULT } from "./zoom-model.js";
import { currentDisplay, displayChain, fromDisplays } from "./display.js";

// The zoom is kept per monitor: the global zoom and each window's own, written under the monitor the dashboard is on. A monitor with no value of its
// own for one of them uses the one from the monitor used before it (display-model.js), so a new monitor starts out like the last one.
const KEY = "jarvis.zoom.v2", OLD_KEY = "jarvis.zoom.v1";
const read = (k) => { try { return JSON.parse(localStorage.getItem(k)); } catch { return null; } };
const load = () => parseZoomStore(read(KEY), read(OLD_KEY));
let store = load();
const save = () => { try { localStorage.setItem(KEY, JSON.stringify(store)); } catch { /* private mode */ } };
const own = () => (store[currentDisplay()] ||= { widgets: {} });

export const getGlobal = () => fromDisplays((k) => store[k] && store[k].global) ?? 1;
/** The zoom of one window (1 = none): only its content scales, its frame stays what it is. It multiplies the global zoom. */
export const getWidget = (id) => fromDisplays((k) => store[k] && store[k].widgets && store[k].widgets[id]) ?? 1;

const announce = () => window.dispatchEvent(new CustomEvent("jarvis-zoom", { detail: { global: getGlobal() } }));
const announceWidget = (id) => window.dispatchEvent(new CustomEvent("jarvis-widget-zoom", { detail: { id } }));

// What is zoomed right now, to tell what changed after the store was changed here, by another window, or by a move to another monitor.
const widgetIds = () => new Set(displayChain().flatMap((k) => Object.keys((store[k] && store[k].widgets) || {})));
const snapshot = () => ({ global: getGlobal(), widgets: Object.fromEntries([...widgetIds()].map((id) => [id, getWidget(id)])) });
let last = snapshot();
function refresh() {
  const now = snapshot(), before = last;
  last = now;
  if (before.global !== now.global) announce();
  for (const id of new Set([...Object.keys(before.widgets), ...Object.keys(now.widgets)])) if ((before.widgets[id] || 1) !== (now.widgets[id] || 1)) announceWidget(id);
}

// The shell terminal's own zoom: a factor on its text size, on top of the global and the window's zoom. Ctrl + / - / 0 and Ctrl+wheel act on it while the
// pointer or the keyboard is in a terminal (.cl-term), on the rest of the UI everywhere else. Kept in localStorage like the others, shared by every window
// (and by every monitor).
const TERM_KEY = "jarvis.zoom.terminal.v1";
const loadTerminal = () => { try { const n = Number(JSON.parse(localStorage.getItem(TERM_KEY))); return n > 0 ? clampZoom(n, TERMINAL_RANGE) : TERMINAL_DEFAULT; } catch { return TERMINAL_DEFAULT; } };
let terminal = loadTerminal();
export const getTerminal = () => terminal;
export function setTerminal(z) {
  const n = clampZoom(z, TERMINAL_RANGE);
  if (n === terminal) return;
  terminal = n;
  try { localStorage.setItem(TERM_KEY, JSON.stringify(n)); } catch { /* private mode */ }
  window.dispatchEvent(new Event("jarvis-term-zoom"));
}
const inTerminal = (el) => !!(el && el.closest && el.closest(".cl-term"));

/** Sets the zoom of the whole UI on this monitor (the unit follows, and the windows with it). */
export function setGlobal(z) {
  const n = clampZoom(z);
  if (own().global === n) return;                 // set on this monitor already (a value equal to the inherited one is still kept: it stops following the primary)
  own().global = n; save(); refresh();
}

export function setWidget(id, z) {
  const n = clampZoom(z, WIDGET_RANGE);
  if (own().widgets[id] === n) return;
  own().widgets[id] = n; save(); refresh();
}

/** Back to no zoom for every window, on this monitor. */
export function resetWidgets() {
  const ids = [...widgetIds()].filter((id) => getWidget(id) !== 1);
  if (!ids.length) return;
  for (const id of ids) own().widgets[id] = 1;
  save(); refresh();
}

addEventListener("storage", (e) => {                                  // another window of the UI changed something: tell this one what differs
  if (e.key === TERM_KEY) { const n = loadTerminal(); if (n !== terminal) { terminal = n; window.dispatchEvent(new Event("jarvis-term-zoom")); } return; }
  if (e.key !== KEY) return;
  store = load(); refresh();
});
addEventListener("jarvis-display", refresh);                          // the dashboard moved to another monitor: its zooms apply

// ---------------------------------------------------------------- the badge
let badge = null, badgeTimer = null;
function showBadge(text, onReset) {
  if (!badge) {
    badge = document.createElement("div");
    badge.className = "zoom-badge"; badge.title = "Double-click to reset";
    document.body.append(badge);
  }
  badge.textContent = text; badge.hidden = false;
  badge.ondblclick = onReset;
  clearTimeout(badgeTimer);
  badgeTimer = setTimeout(() => { badge.hidden = true; }, 1400);
}
const showWidgetBadge = (id, title) => showBadge(`${title} ${percent(getWidget(id))} %`, () => { setWidget(id, 1); showWidgetBadge(id, title); });
const showTerminalBadge = () => showBadge(`Terminal ${percent(terminal)} %`, () => { setTerminal(TERMINAL_DEFAULT); showTerminalBadge(); });
const showGlobalBadge = () => showBadge(`Zoom ${percent(getGlobal())} %`, () => { setGlobal(1); showGlobalBadge(); });

// ---------------------------------------------------------------- input
/** Ctrl + / - / 0 and Ctrl+Alt+wheel zoom the whole UI; Ctrl+wheel over empty space does too, and over a window it zooms that window alone.
 *  `enabled()` says whether input counts (not in the overlay, which takes no input and is not zoomed). */
export function startZoomInput({ enabled = () => document.documentElement.dataset.mode !== "overlay" } = {}) {
  let acc = 0;
  addEventListener("wheel", (e) => {
    if (!e.ctrlKey || !enabled()) return;
    e.preventDefault();
    if (!e.altKey && inTerminal(e.target)) {                      // over the terminal the wheel is the terminal's own zoom
      const t = wheelSteps(acc, e.deltaY); acc = t.acc;
      if (!t.steps) return;
      let z = terminal;
      for (let i = 0; i < Math.abs(t.steps); i++) z = stepZoom(z, Math.sign(t.steps), TERMINAL_RANGE);
      setTerminal(z); showTerminalBadge();
      return;
    }
    // over a window the wheel is that window's zoom (a floating window is one window: the whole page); with Alt, or over empty space, the whole UI's
    const win = !e.altKey && ((e.target.closest && e.target.closest(".win")) || (document.documentElement.dataset.mode === "widget" && document.querySelector(".win")));
    const r = wheelSteps(acc, e.deltaY); acc = r.acc;
    if (!r.steps) return;
    if (win) {
      let z = getWidget(win.dataset.id);
      for (let i = 0; i < Math.abs(r.steps); i++) z = stepZoom(z, Math.sign(r.steps), WIDGET_RANGE);
      setWidget(win.dataset.id, z); showWidgetBadge(win.dataset.id, (win.querySelector(".win-title") || {}).textContent || "Window");
      return;
    }
    let z = getGlobal();
    for (let i = 0; i < Math.abs(r.steps); i++) z = stepZoom(z, Math.sign(r.steps));
    setGlobal(z); showGlobalBadge();
  }, { passive: false, capture: true });
  addEventListener("keydown", (e) => {
    const k = zoomKey(e);
    if (!k || !enabled()) return;
    e.preventDefault(); e.stopPropagation();                    // before a terminal window can take Ctrl+- for itself
    if (inTerminal(document.activeElement)) {                   // typing in the terminal: its own zoom
      setTerminal(k === "reset" ? TERMINAL_DEFAULT : stepZoom(terminal, k === "in" ? 1 : -1, TERMINAL_RANGE));
      showTerminalBadge();
      return;
    }
    setGlobal(k === "reset" ? 1 : stepZoom(getGlobal(), k === "in" ? 1 : -1));
    showGlobalBadge();
  }, true);
}
