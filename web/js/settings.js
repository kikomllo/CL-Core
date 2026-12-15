// Settings: System, Updates and Debug tabs (the rest of the Qt Settings widget is still to port).
// Data: GET/POST /api/settings (clWebUI.py -> utils/clWebSettings.py, an allow-list over core.json). A change is saved
// there, then the live action that goes with it is dispatched from here, exactly as the Qt widget did.
import { bridge } from "./bridge.js";
import { h, enableTabScroll, loadUiState, saveUiState } from "./ui.js";
import { savedChoice } from "./session-model.js";
import { getGlobal, setGlobal, resetWidgets } from "./zoom.js";
import { GLOBAL_RANGE, percent } from "./zoom-model.js";
import { getLyricsSettings, setLyricsSettings } from "./lyrics-settings.js";
import { COUNT_RANGE, SIZE_RANGE, percent as sizePercent } from "./lyrics-model.js";
import { audioTab, keybindsTab, presenceTab } from "./settings-tabs.js";
import { lightsTab, spotifyTab } from "./settings-lights.js";

const toggle = (key, label, after) => ({ kind: "toggle", key, label, after });
const select = (key, label, options, extra = {}) => ({ kind: "select", key, label, options, ...extra });
const flag = (name, label) => toggle(`debug_flags.${name}`, label, (on) => bridge.act("debug.set_flag", { flag: name, enabled: on }));

const TABS = [
  { id: "system", label: "System", sections: [
    { title: "Behavior", rows: [
      toggle("silent_mode", "Silent Mode (No Voice Output)", (on) => bridge.act("state.daemon", { action: on ? "silent_mode_on" : "silent_mode_off" })),
      toggle("enable_followup", "Follow-ups", (on) => bridge.act("state.daemon", { action: on ? "followup_on" : "followup_off" })),
    ] },
    { title: "Startup", rows: [toggle("start_on_login", "Start JARVIS when I log in")] },
    { title: "Display", rows: [{ kind: "zoom", label: "Zoom (Ctrl + / - / 0)" }, { kind: "zoomreset", label: "Zoom of single windows (Ctrl + wheel)" }] },
    { title: "Lyrics", rows: [
      { kind: "lyrics", field: "after", label: "Upcoming lines" },
      { kind: "lyrics", field: "before", label: "Previous lines" },
      { kind: "lyrics", field: "size", label: "Font size" },
      { kind: "lyricsflag", field: "uniform", label: "Same size for every line (still dimmer)" },
    ] },
    { title: "Persona (look and voice, needs a reboot)", rows: [select("theme", "Assistant", ["jarvis", "ultron"], { reboot: true })] },
    { title: "System Core", rows: [select("ecosystem_state", "Ecosystem Mode", ["normal", "debug", "background"], { after: (v) => bridge.act("state.change", { action: v }) })] },
    { title: "Inference Engine", rows: [
      select("stt_model", "STT Model Size", ["tiny", "base", "small", "medium", "large"], { reboot: true }),
      select("stt_processing_mode", "Multi-Language Transcription", ["parallel", "sequential"], { reboot: true }),
      select("hardware", "Hardware Acceleration", ["cpu", "cuda"], { reboot: true }),
    ] },
  ] },
  { id: "lights", label: "Lights", custom: lightsTab },
  { id: "spotify", label: "Spotify", custom: spotifyTab },
  { id: "updates", label: "Updates", sections: [
    { title: "Update Settings", rows: [select("update_mode", "Update Mode", ["confirm", "direct"])] },
  ] },
  { id: "keybinds", label: "Keybinds", custom: keybindsTab },
  { id: "audio", label: "Audio", custom: audioTab },
  { id: "presence", label: "Presence", custom: presenceTab },
  { id: "debug", label: "Debug", sections: [
    { title: "Diagnostics (console spam, off by default)", rows: [
      flag("wakeword_debug_logging", "Wake Word Confidence Logs"),
      flag("wakeword_debug_saving", "Wake Word Debug Clips (saved to data/scratch)"),
    ] },
    { title: "Training Data Capture (for future model retraining)", rows: [
      flag("capture_wakeword_positive", "Save successful wake word triggers"),
      flag("capture_stt_training_data", "Save correct STT-to-action pairs"),
    ] },
  ] },
];

const valueOf = (values, key) => (key.startsWith("debug_flags.") ? values.debug_flags?.[key.slice(12)] : values[key]);

export const settingsWindow = {
  id: "widget_settings", title: "Settings", w: 470, h: 500,
  build(body) {
    let values = {}, tab = savedChoice(loadUiState(), "settings.tab", TABS.map((t) => t.id), TABS[0].id);      // the tab you were on
    let zoomOff = null;
    const offs = [];                              // listeners to remove when the window closes
    const controls = new Map();                   // key -> set(value): the page is built once and synced in place (an open dropdown survives)
    const tabs = h("div", { class: "tabs-pill" });
    enableTabScroll(tabs);
    const pages = h("div", { class: "set-pages" });
    const reboot = h("button", { class: "btn mod-wide set-reboot", hidden: true, onclick: () => {
      bridge.act("system.restart_all"); reboot.hidden = true;
    } }, "Save & Reboot Ecosystem");
    body.append(h("div", { class: "mod" }, h("div", { class: "mod-head" }, h("div", { class: "mod-title" }, "Settings")), tabs, pages, reboot));

    async function save(row, value) {
      try {
        const r = await fetch("/api/settings", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ key: row.key, value }) });
        if (!r.ok) throw new Error(r.status);
        const stored = (await r.json()).value;
        if (stored !== value) controls.get(row.key)?.(stored);     // e.g. start on login that the OS refused
        else { row.after?.(value); if (row.reboot) reboot.hidden = false; }
      } catch { load(); }                                           // the write failed: show what is really saved
    }

    function control(row) {
      if (row.kind === "zoomreset") return h("button", { class: "btn", onclick: resetWidgets }, "Reset all");
      if (row.kind === "zoom") {                       // the zoom of the whole UI: client-side (localStorage), not a core.json setting
        const range = h("input", { type: "range", class: "slider", min: percent(GLOBAL_RANGE[0]), max: percent(GLOBAL_RANGE[1]), step: 5, "aria-label": row.label });
        const val = h("span", { class: "dim" }, "");
        const reset = h("button", { class: "bare", title: "Reset to 100 %", "aria-label": "Reset zoom", onclick: () => setGlobal(1) }, "↺");
        const paint = () => { range.value = percent(getGlobal()); val.textContent = percent(getGlobal()) + " %"; range.style.setProperty("--fill", ((range.value - range.min) / (range.max - range.min)) * 100 + "%"); };
        range.addEventListener("input", () => setGlobal(+range.value / 100));
        window.addEventListener("jarvis-zoom", paint); zoomOff = () => window.removeEventListener("jarvis-zoom", paint);
        paint();
        return h("span", { class: "set-zoom" }, range, val, reset);
      }
      if (row.kind === "lyrics") {                     // lines before / after and the font size of the lyrics: client-side (localStorage) like the zoom
        const isSize = row.field === "size", [lo, hi] = isSize ? SIZE_RANGE.map(sizePercent) : COUNT_RANGE;
        const range = h("input", { type: "range", class: "slider", min: lo, max: hi, step: isSize ? 5 : 1, "aria-label": row.label });
        const val = h("span", { class: "dim set-val" }, "");
        const paint = () => {
          const v = getLyricsSettings()[row.field];
          range.value = isSize ? sizePercent(v) : v; val.textContent = isSize ? sizePercent(v) + " %" : String(v);
          range.style.setProperty("--fill", ((range.value - range.min) / (range.max - range.min)) * 100 + "%");
        };
        range.addEventListener("input", () => setLyricsSettings({ [row.field]: isSize ? +range.value / 100 : +range.value }));
        window.addEventListener("jarvis-lyrics-settings", paint); offs.push(() => window.removeEventListener("jarvis-lyrics-settings", paint));
        paint();
        return h("span", { class: "set-zoom" }, range, val);
      }
      if (row.kind === "lyricsflag") {                 // a yes/no lyrics setting (client-side, like the sliders above)
        const sw = h("button", { class: "switch", role: "switch", "aria-label": row.label, onclick: () => setLyricsSettings({ [row.field]: !getLyricsSettings()[row.field] }) }, h("i"));
        const paint = () => { const on = !!getLyricsSettings()[row.field]; sw.classList.toggle("on", on); sw.setAttribute("aria-checked", String(on)); };
        window.addEventListener("jarvis-lyrics-settings", paint); offs.push(() => window.removeEventListener("jarvis-lyrics-settings", paint));
        paint();
        return sw;
      }
      if (row.kind === "toggle") {
        const sw = h("button", { class: "switch", role: "switch", "aria-label": row.label, onclick: () => {
          const on = !sw.classList.contains("on"); set(on); save(row, on);
        } }, h("i"));
        const set = (on) => { sw.classList.toggle("on", !!on); sw.setAttribute("aria-checked", String(!!on)); };
        controls.set(row.key, set);
        return sw;
      }
      const sel = h("select", { class: "mod-select", "aria-label": row.label, onchange: () => save(row, sel.value) },
        row.options.map((o) => h("option", { value: o }, o)));
      controls.set(row.key, (v) => { if (v != null) sel.value = v; });
      return sel;
    }

    const customs = [], customById = new Map();   // the tabs with their own builders: {sync(values)?, show()?, destroy()?}
    for (const t of TABS) {
      const page = h("div", { class: "set-page", "data-tab": t.id });
      if (t.custom) { const c = t.custom(page) || {}; customs.push(c); customById.set(t.id, c); }
      for (const s of t.sections || []) {
        page.append(h("div", { class: "set-section" }, s.title));
        for (const row of s.rows) page.append(h("label", { class: "set-row" }, h("span", { class: "set-label" }, row.label), control(row)));
      }
      pages.append(page);
    }
    function showTab() {
      saveUiState("settings.tab", tab);                                      // the tab you were on comes back after a reload
      tabs.replaceChildren(...TABS.map((t) => h("button", { class: "tab-pill", "aria-pressed": String(t.id === tab), onclick: () => { tab = t.id; showTab(); customById.get(t.id)?.show?.(); } }, t.label)));
      for (const p of pages.children) p.hidden = p.dataset.tab !== tab;
    }
    function sync() { for (const [key, set] of controls) set(valueOf(values, key)); customs.forEach((c) => c.sync?.(values)); }

    async function load() {
      try { values = await (await fetch("/api/settings")).json(); sync(); } catch { /* server not up yet: the next poll retries */ }
    }
    showTab(); customById.get(tab)?.show?.(); load();      // a restored tab starts its own work (polling...) like a clicked one
    // core.json can change under us (a voice command flips silent mode), so follow it like the Qt widget does
    const poll = setInterval(() => { if (!pages.contains(document.activeElement) || document.activeElement.tagName !== "SELECT") load(); }, 3000);
    return { onClose: () => { zoomOff?.(); offs.forEach((f) => f()); clearInterval(poll); customs.forEach((c) => c.destroy?.()); } };
  },
};
