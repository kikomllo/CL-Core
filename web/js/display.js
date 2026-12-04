// The monitor the dashboard is on. The shell (shell/main.js) reports it, startShell passes it to setDisplay, and it is kept in localStorage so the
// floating windows (their own pages) follow the dashboard's monitor for what is kept per monitor (the global zoom). "jarvis-display" fires when it changes.
import { parseDisplay, touch, ownKey, chain, firstDefined } from "./display-model.js";

const KEY = "jarvis.display.v1";
const load = () => { try { return parseDisplay(JSON.parse(localStorage.getItem(KEY))); } catch { return parseDisplay(null); } };
let state = load();
const save = () => { try { localStorage.setItem(KEY, JSON.stringify(state)); } catch { /* private mode */ } };
const announce = () => window.dispatchEvent(new Event("jarvis-display"));

/** The key settings are written under for the current monitor. */
export const currentDisplay = () => ownKey(state);
/** The first value `get(monitorKey)` finds on this monitor, then on the base (primary) monitor, then in the old single layout. */
export const fromDisplays = (get) => firstDefined(chain(state), get);
/** Every monitor key in the order values are looked up. */
export const displayChain = () => chain(state);

/** The dashboard moved to monitor `key` (`base`: the primary monitor): what is kept per monitor is read from it from now on. */
export function setDisplay(key, base) {
  const before = state;
  state = touch(state, key, base);
  save();
  if (state.key !== before.key || state.base !== before.base) announce();
}

addEventListener("storage", (e) => {                       // the dashboard (another page) moved: this window follows
  if (e.key !== KEY) return;
  const before = state;
  state = load();
  if (state.key !== before.key || state.base !== before.base) announce();
});
