// Which monitor the dashboard is on, and how per-monitor settings (window layouts, zoom levels) fall back (tests/test_webDisplay.py runs this under node).
// Each monitor keeps its own layout and zoom, filled in as the user changes things on it. What a monitor has no value for is taken from the BASE monitor
// (the primary one: "monitor 1"), and last from LEGACY: the single layout/zoom saved before there was one per monitor. The base itself falls back to LEGACY
// only, so changing things on another monitor never reaches back into the primary one (a fallback that followed the monitor used last did exactly that).

export const LEGACY = "_";

const ok = (k) => typeof k === "string" && /^[\w-]{1,64}$/.test(k) && k !== LEGACY;

/** The saved display state, whatever was stored: {key: the monitor the dashboard is on (null: unknown), base: the primary monitor (null: unknown)}. */
export function parseDisplay(raw) {
  const r = raw && typeof raw === "object" ? raw : {};
  return { key: ok(r.key) ? r.key : null, base: ok(r.base) ? r.base : null };
}

/** The state after the dashboard moved to monitor `key` (`base`: the primary monitor, kept when not given). A bad key changes nothing. */
export function touch(state, key, base) {
  const s = parseDisplay(state);
  if (!ok(key)) return s;
  return { key, base: ok(base) ? base : s.base };
}

/** The monitor whose settings are written (LEGACY where the monitor is unknown: a plain browser tab). */
export const ownKey = (state) => (state && state.key) || LEGACY;

/** Where to look for a value, best first: this monitor, the base monitor, then LEGACY. */
export function chain(state) {
  const s = parseDisplay(state);
  return [...new Set([ownKey(s), s.base, LEGACY].filter(Boolean))];
}

/** The first value `get(monitorKey)` finds along `keys` (null and undefined count as not set). */
export function firstDefined(keys, get) {
  for (const k of keys) { const v = get(k); if (v !== undefined && v !== null) return v; }
  return undefined;
}

/** The layouts stored per monitor, {monitor: {window id: layout}}: `raw` is the current store; without one the old single layout (`old`) becomes LEGACY's. */
export function parseLayouts(raw, old) {
  const objects = (o) => (o && typeof o === "object" && !Array.isArray(o) ? o : null);
  const cur = objects(raw);
  if (cur) return Object.fromEntries(Object.entries(cur).filter(([, v]) => objects(v)));
  const legacy = objects(old);
  return legacy ? { [LEGACY]: legacy } : {};
}
