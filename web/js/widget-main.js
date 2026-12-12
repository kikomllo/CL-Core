// The page of a floating (unpinned) window: widget.html?id=<window id>, loaded by shell/main.js in a window of its own. It shows that one window
// filling the whole page; moving (the title bar), resizing, closing and pinning back are done through the shell (ui.js, widgetMode).
import { setSkin } from "./skin.js";
import { getGlobal, startZoomInput } from "./zoom.js";
import { openWindow, iconsReady } from "./ui.js";
import { bridge } from "./bridge.js";
import { startActivity } from "./activity.js";
import { mediaWindow } from "./media.js";
import { lightsWindow } from "./lights.js";
import { todoWindow } from "./todo.js";
import { notesWindow } from "./notes.js";
import { remindersWindow } from "./reminders.js";
import { settingsWindow } from "./settings.js";
import { logsWindow } from "./logs.js";
import { updatesWindow } from "./updates.js";
import { claudeWindow } from "./claude.js";
import { spotifyWindow } from "./spotify-browser.js";
import { startBoot } from "./boot.js";

const DEFS = [mediaWindow, lightsWindow, remindersWindow, todoWindow, notesWindow, settingsWindow, updatesWindow, claudeWindow, logsWindow, spotifyWindow];

// One fluid unit like the dashboard's, from the monitor the window is on (not the window: it is small), and again when it is dragged to another.
function setUnit() {
  const long = Math.max(screen.width, screen.height), short = Math.min(screen.width, screen.height);
  const base = Math.min(long / 1920, short / 1080), u = base * getGlobal() + "px";
  document.documentElement.style.setProperty("--ub", base + "px");
  document.documentElement.style.setProperty("--u", u); document.documentElement.style.setProperty("--ug", u);
  window.dispatchEvent(new Event("jarvis-unit"));
}
setUnit(); addEventListener("resize", setUnit);
// the global zoom: the content scales, the window (its frame) stays as it is, like the dashboard's windows (it only grows if its content no longer fits)
addEventListener("jarvis-zoom", setUnit);
startZoomInput(); startActivity(bridge);
const boot = startBoot({ readout: false });      // while the system starts the window stays clear (the dashboard shows the readout), then comes in

fetch("/api/config").then((r) => r.json()).catch(() => ({})).then((s) => setSkin(s.theme));

const id = new URLSearchParams(location.search).get("id");
const def = DEFS.find((d) => d.id === id);
if (def) {
  document.title = def.title;
  const opened = boot.ready.then(() => openWindow(def));        // once the system is online: the window asks its service for data as it opens
  // The shell shows the window only when this says it is built, so what appears is complete: the icons are in, the data connection is up and
  // the first data has arrived (the dashboard's copy stays under it until then). Never later than 1.5 s, whatever is missing.
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const connected = new Promise((r) => bridge.onConnection((up) => up && r()));
  Promise.race([(async () => { await opened; await iconsReady(); await connected; await sleep(180); await iconsReady(); })(), sleep(1500)])
    .then(() => window.jarvisShell && window.jarvisShell.floatReady());
} else if (window.jarvisShell) window.jarvisShell.closeSelf();          // an id that is no window: nothing to show
