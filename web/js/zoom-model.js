// Zoom for the whole UI and for single windows (tests/test_webZoom.py runs this under node). Zoom is a factor on the fluid unit --u, which every
// size is written in (calc(N * var(--u))), so a zoomed UI is laid out again at the new size, not scaled as a picture: text stays sharp and the
// saved window layouts (in design px) follow by themselves.

export const GLOBAL_RANGE = [0.6, 2];
export const WIDGET_RANGE = [0.5, 2.5];
export const TERMINAL_RANGE = [0.6, 3];      // the shell terminal has its own zoom (it is read at a different distance than the chat) ...
export const TERMINAL_DEFAULT = 1.3;         // ... and starts larger than the rest of the UI
export const STEP = 0.1;

/** A usable zoom: a number in the range (rounded to 1 %), 1 for anything else. */
export function clampZoom(z, range = GLOBAL_RANGE) {
  const n = Number(z);
  if (!Number.isFinite(n) || n <= 0) return 1;
  return Math.min(range[1], Math.max(range[0], Math.round(n * 100) / 100));
}

/** One step in or out (dir +1 / -1), kept inside the range. */
export const stepZoom = (z, dir, range = GLOBAL_RANGE) => clampZoom(Math.round((z + (dir > 0 ? STEP : -STEP)) * 100) / 100, range);

export const percent = (z) => Math.round(z * 100);

/** The wheel turns that make whole steps: a notch is ~100 and a trackpad sends many small ones, so they are added up. Wheel up zooms in.
 *  Returns {steps (signed), acc (what is left over)}. */
export function wheelSteps(acc, deltaY, threshold = 80) {
  const total = acc + (Number.isFinite(deltaY) ? deltaY : 0);
  const n = Math.trunc(total / threshold);
  return { steps: -n, acc: total - n * threshold };
}

/** What a key press asks of the zoom: "in" (Ctrl + / =), "out" (Ctrl -), "reset" (Ctrl 0), or null. */
export function zoomKey(e) {
  if (!e || e.type !== "keydown" || !(e.ctrlKey || e.metaKey) || e.altKey) return null;
  if (e.key === "=" || e.key === "+") return "in";
  if (e.key === "-" || e.key === "_") return "out";
  if (e.key === "0") return "reset";
  return null;
}

/** The saved zoom state, whatever was stored: {global, widgets: {window id: factor}}, every value valid. */
export function parseZoomState(raw) {
  const r = raw && typeof raw === "object" ? raw : {};
  const widgets = {};
  if (r.widgets && typeof r.widgets === "object") {
    for (const [id, z] of Object.entries(r.widgets)) {
      const n = clampZoom(z, WIDGET_RANGE);
      if (/^[\w-]{1,64}$/.test(id) && n !== 1) widgets[id] = n;
    }
  }
  return { global: clampZoom(r.global, GLOBAL_RANGE), widgets };
}

/** The zoom saved per monitor, {monitor: {global?, widgets: {window id: factor}}}: `raw` is the current store; without one the old single zoom
 *  (`old`, see parseZoomState) becomes `legacy`'s. A monitor's own `global` is absent until set, and its window zooms keep a 1 (a reset on this
 *  monitor must not fall back to another monitor's zoom). */
export function parseZoomStore(raw, old, legacy = "_") {
  const objects = (o) => (o && typeof o === "object" && !Array.isArray(o) ? o : null);
  const cur = objects(raw);
  if (!cur) return objects(old) ? { [legacy]: parseZoomState(old) } : {};
  const out = {};
  for (const [key, v] of Object.entries(cur)) {
    if (!objects(v)) continue;
    const widgets = {};
    for (const [id, z] of Object.entries(objects(v.widgets) || {})) if (/^[\w-]{1,64}$/.test(id) && Number(z) > 0) widgets[id] = clampZoom(z, WIDGET_RANGE);
    out[key] = { widgets };
    if (Number(v.global) > 0) out[key].global = clampZoom(v.global, GLOBAL_RANGE);
  }
  return out;
}
