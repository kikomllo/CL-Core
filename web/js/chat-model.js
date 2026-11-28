// The Claude chat's pure logic (tests/test_webChat.py runs it under node): applying the service's ops to the conversation, and the small decisions the
// view makes (the slash menu, what a tool call looks like, what an "allow always" button says). No DOM here.

export const MODES = [
  { id: "default", label: "Ask before edits", short: "Ask" },
  { id: "acceptEdits", label: "Edit automatically", short: "Auto-edit" },
  { id: "plan", label: "Plan mode", short: "Plan" },
  { id: "bypassPermissions", label: "Bypass permissions", short: "Bypass" },
];
const CYCLE = ["default", "acceptEdits", "plan"];            // Shift+Tab: bypassing every permission is never one key away
export const modeLabel = (id) => (MODES.find((m) => m.id === id) || { label: id || "…" }).label;
export const nextMode = (id) => CYCLE[(CYCLE.indexOf(id) + 1) % CYCLE.length];

/** An empty conversation. `items` is in order; `byId` finds one by its id. */
export const createStore = () => ({ items: [], byId: new Map(), status: { state: "starting", model: null, mode: null, cost: 0, rate: null }, info: { commands: [], models: [] } });

/** Applies the service's ops. Returns what changed, for the view: [{ type: "reset" } | { type: "item", item, isNew } | { type: "status" } | { type: "info" }]. */
export function applyOps(store, ops) {
  const changes = [];
  for (const op of ops || []) {
    if (op.op === "reset") {
      store.items = []; store.byId = new Map();
      for (const item of op.items || []) { store.items.push(item); store.byId.set(item.id, item); }
      if (op.status) store.status = { ...store.status, ...op.status };
      changes.push({ type: "reset" });
    } else if (op.op === "upsert" && op.item) {
      const isNew = !store.byId.has(op.item.id);
      if (isNew) store.items.push(op.item);
      else store.items[store.items.findIndex((i) => i.id === op.item.id)] = op.item;
      store.byId.set(op.item.id, op.item);
      changes.push({ type: "item", item: op.item, isNew });
    } else if (op.op === "status") {
      store.status = { ...store.status, ...op.status };
      changes.push({ type: "status" });
    } else if (op.op === "info") {
      store.info = { commands: [], models: [], ...op.info };
      changes.push({ type: "info" });
    }
  }
  return changes;
}

export const isBusy = (status) => status.state === "busy";
export const stateText = (status) => ({ busy: "Working…", idle: "Ready", starting: "Starting…", ended: "Session ended" }[status.state] || "…");
export const formatCost = (usd) => (usd ? `$${Number(usd).toFixed(usd < 1 ? 3 : 2)}` : "");
export const ratePercent = (rate) => (rate == null ? null : Math.round(rate * (rate <= 1 ? 100 : 1)));

/** The slash menu for what is typed so far ("/co" -> commands starting with it first, then those containing it). Only while the first word is being typed. */
export function slashMatches(commands, input, limit = 8) {
  const m = /^\/(\S*)$/.exec(input || "");
  if (!m) return [];
  const q = m[1].toLowerCase();
  const names = (commands || []).filter((c) => c && c.name);
  const starts = names.filter((c) => c.name.toLowerCase().startsWith(q));
  const has = names.filter((c) => !c.name.toLowerCase().startsWith(q) && c.name.toLowerCase().includes(q));
  return [...starts, ...has].slice(0, limit);
}

const lines = (s) => String(s ?? "").split("\n");
const clip = (arr, n) => (arr.length > n ? [...arr.slice(0, n), `… ${arr.length - n} more lines`] : arr);

/** What a tool call (or a permission request) looks like when opened: a command, a diff, some code, or the raw input. */
export function toolPreview(name, input) {
  const i = input && typeof input === "object" ? input : {};
  if (name === "Bash" && typeof i.command === "string") return { type: "command", text: i.command, note: i.description || "" };
  if (name === "Edit" && "old_string" in i) {
    return { type: "diff", path: i.file_path || "", lines: [...clip(lines(i.old_string), 20).map((t) => ({ sign: "-", t })), ...clip(lines(i.new_string), 20).map((t) => ({ sign: "+", t }))] };
  }
  if (name === "Write" && typeof i.content === "string") return { type: "code", path: i.file_path || "", text: clip(lines(i.content), 40).join("\n") };
  if (name === "MultiEdit" && Array.isArray(i.edits)) {
    return { type: "diff", path: i.file_path || "", lines: i.edits.flatMap((e) => [...clip(lines(e.old_string), 8).map((t) => ({ sign: "-", t })), ...clip(lines(e.new_string), 8).map((t) => ({ sign: "+", t }))]) };
  }
  return { type: "json", text: JSON.stringify(i, null, 2) };
}

/** The text of an "allow, and don't ask again" button, from what the CLI suggests. null: it offers nothing. */
export function alwaysLabel(suggestions) {
  const s = (suggestions || [])[0];
  if (!s) return null;
  if (s.type === "setMode") return s.mode === "acceptEdits" ? "Allow edits this session" : `Switch to ${modeLabel(s.mode)}`;
  if (s.type === "addRules") {
    const rule = (s.rules || [])[0] || {};
    const what = rule.ruleContent ? (rule.ruleContent.length > 28 ? `${rule.ruleContent.slice(0, 27)}…` : rule.ruleContent) : "";
    return `Always allow ${rule.toolName || "this"}${what ? ` (${what})` : ""}`;
  }
  return "Allow and don't ask again";
}

/** One line for the title bar / tool card: how long a result is. */
export const resultSummary = (result) => {
  if (result == null) return "";
  const n = String(result).split("\n").length;
  return n > 1 ? `${n} lines` : String(result).slice(0, 60);
};

/** The user's earlier messages, newest first, for the Up arrow in an empty composer. */
export const historyOf = (items) => items.filter((i) => i.kind === "user" && i.text).map((i) => i.text).reverse();

/** Clipboard / drop files that are pictures: [{ media_type, name }] of the ones a message can carry. */
export const IMAGE_TYPES = ["image/png", "image/jpeg", "image/gif", "image/webp"];
export const isImage = (file) => !!file && IMAGE_TYPES.includes(file.type);

/** "claude-opus-5-5" -> "Opus 5.5" (anything else as it is). */
export function prettyModel(id) {
  const m = /^claude-([a-z]+)-(\d+)-(\d+)/i.exec(id || "");
  return m ? `${m[1][0].toUpperCase()}${m[1].slice(1)} ${m[2]}.${m[3]}` : id || "";
}
