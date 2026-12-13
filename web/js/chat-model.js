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
export const createStore = () => ({ items: [], byId: new Map(), status: { state: "starting", model: null, mode: null, speak: "auto", cost: 0 }, info: { commands: [], models: [] } });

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

/** "2h 14m", "35m", "3 days": how long until `epochSeconds`. */
export function untilText(epochSeconds, nowSeconds) {
  const s = Math.max(0, epochSeconds - nowSeconds), m = Math.round(s / 60);
  if (m < 1) return "under a minute";
  if (m < 60) return `${m}m`;
  if (m < 24 * 60) return `${Math.floor(m / 60)}h ${String(m % 60).padStart(2, "0")}m`.replace(" 00m", "");
  const d = Math.round(m / 1440);
  return `${d} day${d > 1 ? "s" : ""}`;
}

const WINDOW_NAMES = { five_hour: "5h limit", seven_day: "weekly limit" };
const WARN_AT = 0.8;
/** What the composer says about the account's usage, from the windows the service last heard of ({ window: { utilization, resetsAt, status } }).
 *  A window whose reset time has passed is over, so it is not believed any more. { text, level: "" | "warn" | "hit", title }. */
export function limitInfo(limits, nowSeconds) {
  const live = {};
  let expired = false;
  for (const [name, w] of Object.entries(limits || {})) {
    if (w && w.resetsAt && w.resetsAt <= nowSeconds) { if (name === "five_hour") expired = true; continue; }
    if (w) live[name] = w;
  }
  const blocked = (w) => w.status && !String(w.status).startsWith("allowed");
  const hit = Object.entries(live).find(([, w]) => blocked(w));
  if (hit) {
    const [name, w] = hit;
    return { text: `${WINDOW_NAMES[name] || "Usage limit"} reached${w.resetsAt ? ` · resets in ${untilText(w.resetsAt, nowSeconds)}` : ""}`, level: "hit", title: "Claude will not answer until the limit resets." };
  }
  const parts = [];
  let level = "";
  const five = live.five_hour, week = live.seven_day;
  if (five && five.utilization != null) {
    parts.push(`${Math.round(five.utilization * 100)}% of the 5h limit${five.resetsAt ? ` · resets in ${untilText(five.resetsAt, nowSeconds)}` : ""}`);
    if (five.utilization >= WARN_AT) level = "warn";
  }
  if (week && week.utilization != null && week.utilization >= WARN_AT) { parts.push(`${Math.round(week.utilization * 100)}% of the weekly limit`); level = "warn"; }
  if (!parts.length && expired) return { text: "5h limit reset", level: "", title: "The 5-hour window has reset; the usage shows again after your next message." };
  return { text: parts.join(" · "), level, title: "How much of your Claude usage limit is used (it belongs to the account, not to this tab)." };
}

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

/** The "@file" being typed just before the caret: {start, query} (start = where its "@" is) or null. An "@" counts only at the start of the text or after
 *  whitespace (an e-mail address is not a mention), and the word must still be being typed (no whitespace between the "@" and the caret). */
export function mentionAt(text, caret) {
  const before = String(text ?? "").slice(0, caret ?? 0);
  const m = /(^|\s)@([^\s@]*)$/.exec(before);
  return m ? { start: before.length - m[2].length - 1, query: m[2] } : null;
}

/** The text with that mention completed to "@path " and where the caret goes (after the space). */
export function applyMention(text, mention, caret, path) {
  const t = String(text ?? "");
  const head = t.slice(0, mention.start) + "@" + path + " ";
  return { text: head + t.slice(caret), caret: head.length };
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
  if (m) return `${m[1][0].toUpperCase()}${m[1].slice(1)} ${m[2]}.${m[3]}`;
  return ["opus", "sonnet", "haiku", "fable"].includes(id) ? `${id[0].toUpperCase()}${id.slice(1)}` : id === "default" ? "Default" : id || "";      // the CLI's own short names
}

// ---- the Workbench: the conversation on one side, what Claude is doing (steps, files changed, a pending permission) in a panel on the other

/** The steps of the current turn (everything after your last message): tool calls and permission requests. */
export function turnSteps(items) {
  let start = 0;
  for (let i = items.length - 1; i >= 0; i--) if (items[i].kind === "user") { start = i + 1; break; }
  return items.slice(start).filter((i) => i.kind === "tool" || i.kind === "permission");
}
export function stepStats(steps) {
  const done = steps.filter((s) => (s.kind === "tool" ? s.status !== "running" : s.status !== "pending")).length;
  return { total: steps.length, done };
}

const FILE_TOOLS = new Set(["Edit", "Write", "MultiEdit", "NotebookEdit"]);
const countLines = (s) => (s ? String(s).split("\n").length : 0);
/** The files Claude has changed in this conversation, from the tool calls that finished: [{ path, plus, minus }]. */
export function fileChanges(items) {
  const by = new Map();
  for (const it of items) {
    if (it.kind !== "tool" || it.status !== "done" || !FILE_TOOLS.has(it.name)) continue;
    const i = it.input || {};
    const path = i.file_path || i.notebook_path || it.summary;
    if (!path) continue;
    let plus = 0, minus = 0;
    if (it.name === "Edit") { plus = countLines(i.new_string); minus = countLines(i.old_string); }
    else if (it.name === "MultiEdit") for (const e of i.edits || []) { plus += countLines(e.new_string); minus += countLines(e.old_string); }
    else if (it.name === "Write") plus = countLines(i.content);
    else plus = countLines(i.new_source);
    const cur = by.get(path) || { path, plus: 0, minus: 0 };
    cur.plus += plus; cur.minus += minus;
    by.set(path, cur);
  }
  return [...by.values()];
}

/** What the robot is doing: idle, think, work, ask (a permission is waiting), talk (an answer is being written). */
export function robotState(items, status) {
  if (status.state === "ended" || status.state === "starting") return "idle";
  if (items.some((i) => i.kind === "permission" && i.status === "pending")) return "ask";
  if (status.state !== "busy") return "idle";
  const last = items[items.length - 1];
  if (last && last.kind === "assistant" && last.streaming) return "talk";
  if (items.some((i) => i.kind === "tool" && i.status === "running")) return "work";
  return "think";
}
export const robotText = (state, status) => (status.state === "starting" ? "Starting…" : status.state === "ended" ? "Session ended"
  : { idle: "Ready", think: "Thinking…", work: "Working…", ask: "Waiting for your OK", talk: "Answering" }[state]);

/** How the window is laid out, from its size in design px: wide (a panel column), rail (the panel folds into a thin rail), strip (a status bar on top,
 *  the panel is a drawer); `short`: the composer shrinks to a line; `tiny`: the status bar drops its detail. */
export function layoutFor(w, h) {
  return { mode: w >= 760 ? "wide" : w >= 520 ? "rail" : "strip", short: h < 380, tiny: w < 400 };
}

// ---- several sessions: each is a conversation of its own (src/clClaudeChat.py keeps one Claude process per session)

/** What a session's tab shows: ask (Claude needs a decision), work (busy), done (it finished while you looked elsewhere), or nothing. */
export const badgeOf = (store, unread = false) => (robotState(store.items, store.status) === "ask" ? "ask" : isBusy(store.status) ? "work" : unread ? "done" : "");

/** The session `delta` places after `id` in `order`, wrapping around (Alt+Right is +1, Alt+Left is -1). */
export function stepSession(order, id, delta) {
  if (!order.length) return null;
  const at = order.indexOf(id);
  return order[(((at < 0 ? 0 : at) + delta) % order.length + order.length) % order.length];
}

/** The session to show once `id` is closed: the one that takes its place (the next, else the previous). null: none are left. */
export function afterClose(order, id) {
  const at = order.indexOf(id), rest = order.filter((s) => s !== id);
  return rest.length ? rest[Math.min(Math.max(at, 0), rest.length - 1)] : null;
}

/** Another session that is waiting for you (the title bar offers a way to it): { id, title } of the first one that is not `current`. */
export function needsYou(sessions, current) {
  const s = sessions.find((x) => x.id !== current && x.badge === "ask");
  return s ? { id: s.id, title: s.title } : null;
}
