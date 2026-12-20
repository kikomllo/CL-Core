// jarvis/sys/ui_control actions that open a dashboard window (tests/test_webUiControl.py runs this under node). "show the logs" and "show my
// todo list" (voice or the text bar) end up here. Mode switches (set_overlay / set_fullscreen) are handled by shell.js.
export const SHOW_ACTIONS = { show_logs: "widget_logs", show_todo: "widget_todo" };

/** The id of the window an action opens, or null if the action is not about opening a window. */
export const windowForAction = (action) => (Object.prototype.hasOwnProperty.call(SHOW_ACTIONS, action) ? SHOW_ACTIONS[action] : null);

/** How to show a window now: "open" it in the dashboard, or, while only the overlay is up (it draws no windows and takes no clicks), "float"
 *  it: a window of its own on top of other apps, like an unpinned Qt widget, without leaving the overlay. */
export const showPlan = (mode, canFloat) => (mode === "overlay" && canFloat ? "float" : "open");

/** "open / close the <window>" by voice (`show_window` / `hide_window` with the window's spoken key, made by src/utils/clWindowNames.py): the id of the window,
 *  or `calendar` (a drawer, not a window), and whether to show or hide it. Null for anything else. */
export const WINDOW_KEYS = {
  "music": "widget_media_controls", "lights": "widget_light_control", "reminders": "widget_reminders", "to-do list": "widget_todo", "notes": "widget_notes",
  "settings": "widget_settings", "updates": "widget_updates", "claude": "widget_claude", "logs": "widget_logs", "spotify browser": "widget_spotify_browser",
};
export const controlTarget = (p) => {
  const action = p && p.action;
  if (action !== "show_window" && action !== "hide_window") return null;
  const verb = action === "show_window" ? "show" : "hide";
  const key = String(p.window || "").toLowerCase();
  if (key === "calendar") return { calendar: true, verb };
  return Object.prototype.hasOwnProperty.call(WINDOW_KEYS, key) ? { id: WINDOW_KEYS[key], verb } : null;
};
