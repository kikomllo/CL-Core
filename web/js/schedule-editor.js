// The timed on/off editor of one light or plug (the clock button on its row in the Lights window): a popover listing that device's rules.
// Rules live in core.json (settings.automation_settings.schedules) and are saved whole through POST /api/settings after every change; the
// server validates and returns what it stored. clAutomation fires them (docs/context/automation.md).
import { h, icon } from "./ui.js";
import { pickerSpot } from "./picker-spot.js";
import { DAYS, DAY_LETTERS, MAX_ON_CAP, rulesFor, newRule, change, validTime, describe, wholeIn } from "./schedule-model.js";

const KEY = "automation_settings.schedules";

async function load() {
  try {
    const r = await fetch("/api/settings");
    if (!r.ok) return null;
    const s = await r.json();
    return { rules: Array.isArray(s.schedules) ? s.schedules : [], enabled: s.schedules_enabled !== false };
  } catch { return null; }
}

/** Saves the whole list; resolves to the list the server stored, or null when it refused (the editor then reloads what is really saved). */
async function save(rules) {
  try {
    const r = await fetch("/api/settings", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ key: KEY, value: rules }) });
    return r.ok ? (await r.json()).value : null;
  } catch { return null; }
}

/** Opens the editor for one light ({name, kind}) next to `anchor`. Returns {el, close}. */
export function openScheduleEditor(light, anchor) {
  const plug = light.kind === "plug";
  let all = [], enabled = true, ready = false, busy = Promise.resolve();
  const status = h("div", { class: "dim sched-status" }, "");
  const list = h("div", { class: "sched-list" });
  const el = h("div", { class: "picker panel sched-pop", role: "dialog", "aria-label": `Schedules of ${light.name}` },
    h("div", { class: "pk-title" }, light.name, h("span", { class: "dim" }, " · Schedule")), list, status);

  // Saves are queued so two quick edits never cross; a refusal puts the page back to what the server holds. `redraw: false` is for a field being typed
  // in (the time, a number): drawing the cards again would take the focus out of it mid-typing, so the card is left alone, and only a reply that differs
  // from what is already there (the server tidied something) draws it again.
  const commit = (next, { redraw = true } = {}) => {
    all = next; if (redraw) render();
    busy = busy.then(async () => {
      const stored = await save(all);
      if (stored) { status.textContent = ""; if (JSON.stringify(stored) !== JSON.stringify(all)) { all = stored; render(); } }
      else { status.textContent = "Not saved: check the time and the values."; const s = await load(); if (s) all = s.rules; render(); }
    });
  };
  const current = (id) => all.find((x) => x.id === id);
  const timers = new Map();
  /** Runs `fn` once the typing has paused (the field also commits at once on `change`, when it loses focus or Enter is pressed). */
  const later = (key, fn, ms = 500) => { clearTimeout(timers.get(key)); timers.set(key, setTimeout(fn, ms)); };
  const now = (key, fn) => { clearTimeout(timers.get(key)); fn(); };

  const field = (cls, node) => h("label", { class: "sched-f " + cls }, node);
  function ruleCard(r) {
    const time = h("input", { type: "time", class: "mod-input sched-time", value: r.time, "aria-label": "Time" });
    // A time input reports a value only when every part is filled, so an empty one is half typed: leave it alone, put the old time back only when it loses focus empty.
    const setTime = () => { if (validTime(time.value) && time.value !== current(r.id)?.time) commit(change(all, r.id, { time: time.value }), { redraw: false }); };
    time.addEventListener("input", () => later(`${r.id}:time`, setTime));
    time.addEventListener("change", () => now(`${r.id}:time`, setTime));
    time.addEventListener("blur", () => { if (!validTime(time.value)) time.value = current(r.id)?.time ?? r.time; });
    const on = h("button", { class: "switch" + (r.enabled ? " on" : ""), role: "switch", "aria-checked": String(r.enabled), "aria-label": "Enabled",
      onclick: () => commit(change(all, r.id, { enabled: !r.enabled })) }, h("i"));
    const action = h("select", { class: "mod-input sched-action", "aria-label": "Switch" },
      h("option", { value: "on", selected: r.action === "on" }, "Switch on"), h("option", { value: "off", selected: r.action === "off" }, "Switch off"));
    action.addEventListener("change", () => commit(change(all, r.id, { action: action.value, ...(action.value === "on" && plug && !r.max_on_minutes ? { max_on_minutes: 120 } : {}) })));
    const days = h("div", { class: "sched-days", role: "group", "aria-label": "Days" }, DAYS.map((d) => h("button", {
      class: "sched-day" + (r.days.includes(d) ? " on" : ""), "aria-pressed": String(r.days.includes(d)), title: d,
      onclick: () => { const next = r.days.includes(d) ? r.days.filter((x) => x !== d) : DAYS.filter((x) => x === d || r.days.includes(x)); if (next.length) commit(change(all, r.id, { days: next })); },
    }, DAY_LETTERS[d])));
    const del = h("button", { class: "bare", title: "Delete this schedule", "aria-label": "Delete this schedule", onclick: () => commit(change(all, r.id, null)) }, icon("close.svg", { size: 12 }));
    const extras = [];
    if (r.action === "on") {
      if (!plug) {
        const lum = h("input", { type: "number", class: "mod-input sched-num", min: 1, max: 100, placeholder: "—", value: r.lum ?? "", "aria-label": "Brightness" });
        const setLum = () => { const v = wholeIn(lum.value, 1, 100); if (v !== null || lum.value.trim() === "") commit(change(all, r.id, { lum: v }), { redraw: false }); };
        lum.addEventListener("input", () => later(`${r.id}:lum`, setLum));
        lum.addEventListener("change", () => now(`${r.id}:lum`, setLum));
        lum.addEventListener("blur", () => { if (wholeIn(lum.value, 1, 100) === null && lum.value.trim() !== "") lum.value = current(r.id)?.lum ?? ""; });
        extras.push(field("", [h("span", { class: "dim" }, "Brightness %"), lum]));
      }
      const max = h("input", { type: "number", class: "mod-input sched-num", min: 1, max: MAX_ON_CAP, placeholder: plug ? "120" : "—", value: r.max_on_minutes ?? "", "aria-label": "Switch off after" });
      const setMax = () => { const v = wholeIn(max.value, 1, MAX_ON_CAP); if (v !== null || max.value.trim() === "") commit(change(all, r.id, { max_on_minutes: v }), { redraw: false }); };
      max.addEventListener("input", () => later(`${r.id}:max`, setMax));
      max.addEventListener("change", () => now(`${r.id}:max`, setMax));
      max.addEventListener("blur", () => { if (wholeIn(max.value, 1, MAX_ON_CAP) === null && max.value.trim() !== "") max.value = current(r.id)?.max_on_minutes ?? ""; });
      extras.push(field("", [h("span", { class: "dim" }, plug ? "Off after (min)" : "Off after (min, optional)"), max]));
    }
    return h("div", { class: "sched-rule" + (r.enabled ? "" : " off") }, h("div", { class: "sched-top" }, on, time, action, del), days, extras.length ? h("div", { class: "sched-extra" }, extras) : null);
  }

  function render() {
    const { own, shared } = rulesFor(all, light.name);
    list.replaceChildren(
      ...(ready ? [] : [h("div", { class: "dim" }, "Loading…")]),
      ...(ready && !own.length && !shared.length ? [h("div", { class: "dim" }, plug ? "No schedule yet. A schedule switches the heater on and always off again." : "No schedule yet.")] : []),
      ...own.map(ruleCard),
      ...shared.map((r) => h("div", { class: "dim sched-shared" }, `${describe(r)} (shared with ${r.targets.length - 1} other device${r.targets.length > 2 ? "s" : ""}: edit it in core.json)`)),
      ...(ready && !enabled ? [h("div", { class: "dim sched-status" }, "Schedules are switched off on this machine (automation_settings.schedules_enabled).")] : []),
      ...(ready ? [h("button", { class: "btn sched-add", onclick: () => commit([...all, newRule(all, light.name, plug)]) }, "+ Add schedule")] : []));
  }

  render();
  document.body.append(el);
  const place = () => { const spot = pickerSpot(anchor.getBoundingClientRect(), el.getBoundingClientRect(), { width: innerWidth, height: innerHeight }); el.style.left = spot.left + "px"; el.style.top = spot.top + "px"; };
  place();
  load().then((s) => { if (s) { all = s.rules; enabled = s.enabled; } else status.textContent = "Could not read the schedules."; ready = true; render(); place(); });
  return { el, close: () => el.remove() };
}
