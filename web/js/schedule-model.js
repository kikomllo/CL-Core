// The timed on/off rules of one device (settings.automation_settings.schedules), pure: the editor's list logic, testable under node.
// A rule: {id, name, enabled, time "HH:MM", days ["mon".."sun"], targets [light_target], action "on"|"off", color, lum, max_on_minutes, grace_minutes}.
export const DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
export const DAY_LETTERS = { mon: "M", tue: "T", wed: "W", thu: "T", fri: "F", sat: "S", sun: "S" };
export const DEFAULT_MAX_ON = 120;                                  // what the engine uses for a heater rule that has none
export const MAX_ON_CAP = 720;

/** How a light's name becomes the target a rule stores (the same form `light.set` takes). */
export const targetOf = (name) => String(name).toLowerCase().replace(/ /g, "_");
const same = (a, b) => targetOf(a) === targetOf(b);

/** The rules of one device: `own` are the ones for that device alone (editable here), `shared` also name other devices (edited in core.json). */
export function rulesFor(all, name) {
  const mine = (all || []).filter((r) => (r.targets || []).some((t) => same(t, name)));
  return { own: mine.filter((r) => r.targets.length === 1), shared: mine.filter((r) => r.targets.length > 1) };
}

/** A new rule for a device: 07:00 every day, switching it on; a plug starts with the heater's maximum so the fail-safe is visible. */
export function newRule(all, name, plug) {
  const base = targetOf(name);
  let n = 1;
  while ((all || []).some((r) => r.id === `${base}-${n}`)) n++;
  return { id: `${base}-${n}`, name: "", enabled: true, time: "07:00", days: [...DAYS], targets: [base], action: "on", color: null, lum: null,
    max_on_minutes: plug ? DEFAULT_MAX_ON : null, grace_minutes: 10 };
}

/** The list with one rule changed (a patch of its fields) or removed (`patch` null). Other rules are left as they are. */
export function change(all, id, patch) {
  return (all || []).flatMap((r) => (r.id !== id ? [r] : patch === null ? [] : [normalise({ ...r, ...patch })]));
}

/** Keeps what a patch can break consistent: an "off" rule carries no brightness or maximum. */
function normalise(r) {
  return r.action === "off" ? { ...r, lum: null, max_on_minutes: null } : r;
}

export const validTime = (t) => /^([01]?\d|2[0-3]):[0-5]\d$/.test(String(t));

/** "Every day", "Weekdays", "Weekends", else the day names ("Mon, Wed"). */
export function daysText(days) {
  const set = new Set(days || []);
  if (set.size === 7) return "Every day";
  if (set.size === 5 && !set.has("sat") && !set.has("sun")) return "Weekdays";
  if (set.size === 2 && set.has("sat") && set.has("sun")) return "Weekends";
  return DAYS.filter((d) => set.has(d)).map((d) => d[0].toUpperCase() + d.slice(1)).join(", ") || "No days";
}

/** One line for a rule: "07:00 · Weekdays · on · off after 120 min". */
export function describe(r) {
  const parts = [r.time, daysText(r.days), r.action];
  if (r.action === "on" && r.max_on_minutes) parts.push(`off after ${r.max_on_minutes} min`);
  return parts.join(" · ");
}

/** A whole number within bounds from what was typed, or null (empty or not a number). */
export function wholeIn(text, low, high) {
  const v = String(text).trim();
  if (!/^\d+$/.test(v)) return null;
  const n = Number(v);
  return n >= low && n <= high ? n : null;
}
