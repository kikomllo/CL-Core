// The Claude chat, laid out as a Workbench: the conversation on one side, and what Claude is doing (the robot, the steps of this turn, the files it changed,
// a permission waiting for you) in a panel on the other. src/clClaudeChat.py keeps Claude Code running in its headless streaming mode and publishes the
// conversation as items (messages, tool calls, permission requests) on jarvis/claude/chat/out; this draws them and sends what you do (a message, Stop,
// an answer to a permission request, a mode or model change) on jarvis/claude/chat/in. Nothing depends on a terminal grid, so the window can be any size:
//   wide (760+ design px)  the panel is a column beside the conversation;
//   rail (520-760)         the panel folds into a thin rail (the robot, a step counter, a progress line); it opens over the conversation on a click,
//                          and by itself when Claude needs a decision;
//   strip (under 520)      no side column: a status bar on top, and the panel drops down from it as a drawer;
//   short (under 380 tall) the composer shrinks to a line.
import { bridge } from "./bridge.js";
import { h } from "./ui.js";
import { openExternal } from "./shell.js";
import { renderMarkdown } from "./markdown.js";
import { robotEl, setRobot } from "./robot.js";
import { createStore, applyOps, isBusy, formatCost, ratePercent, slashMatches, toolPreview, alwaysLabel, resultSummary, historyOf, modeLabel, nextMode,
         prettyModel, isImage, turnSteps, stepStats, fileChanges, robotState, robotText, layoutFor } from "./chat-model.js";

export const TOPIC_IN = "jarvis/claude/chat/in", TOPIC_OUT = "jarvis/claude/chat/out";
const NO_ANSWER_MS = 5000;
const LOCAL_COMMAND = { name: "terminal", description: "Open a shell terminal in this window (the >_ button goes back)" };
const RESULT_DOM_CHARS = 6000;                                      // how much of a tool's output is put on the page (the rest is in the conversation anyway)
const isStep = (i) => i && (i.kind === "tool" || i.kind === "permission");

/** `onState({ busy, text, state })` is called whenever the session's state changes (the window's title bar shows it). Returns { focus, dispose }. */
export function createChat(host, { onState = () => {}, onTerminal = () => {} } = {}) {
  const store = createStore();
  const els = new Map();                                            // item id -> its element
  const open = new Set();                                           // steps the user opened
  let stick = true, heard = false, history = [], historyAt = -1, draft = "", slashAt = 0, attachments = [], pinned = false, auto = false, turnStart = 0, panelQueued = false;
  const redraw = new Map();                                         // streamed items waiting for the next frame

  // ---------------------------------------------------------------- structure
  const list = h("div", { class: "cc-list" });
  const empty = h("div", { class: "cc-empty" }, robotEl(64, "idle"), h("div", { class: "cc-empty-title" }, "Claude"),
    h("div", { class: "cc-empty-sub" }, "Ask a question or hand it a task in this project."),
    h("div", { class: "cc-empty-keys" }, h("span", {}, "Enter ", h("i", {}, "send")), h("span", {}, "Shift+Enter ", h("i", {}, "new line")), h("span", {}, "/ ", h("i", {}, "commands")), h("span", {}, "Esc ", h("i", {}, "stop"))));
  const scroll = h("div", { class: "cc-scroll", tabindex: "-1" }, empty, list);
  const jump = h("button", { class: "cc-jump", type: "button", hidden: true, "aria-label": "Jump to the latest message", onclick: () => toBottom(true) }, "↓");
  const hintBar = h("div", { class: "cc-hint", hidden: true });

  const input = h("textarea", { class: "cc-input", rows: "1", placeholder: "Message Claude…", "aria-label": "Message Claude", spellcheck: "false" });
  const sendBtn = h("button", { class: "cc-send", type: "button", "aria-label": "Send", title: "Send (Enter)", onclick: () => (isBusy(store.status) && !input.value.trim() ? stop() : send()) });
  const slash = h("div", { class: "cc-slash", role: "listbox", hidden: true });
  const atts = h("div", { class: "cc-atts", hidden: true });
  const modeChip = h("button", { class: "cc-chip", type: "button", title: "Permissions: how much Claude asks before acting (Shift+Tab)", onclick: () => setMode(nextMode(store.status.mode)) });
  const modelChip = h("button", { class: "cc-chip", type: "button", title: "Model", onclick: () => togglePop() });
  const pop = h("div", { class: "cc-pop", role: "menu", hidden: true });
  const speakChip = h("button", { class: "cc-chip", type: "button", title: "Voice questions are always answered aloud. Auto: typed messages are answered in silence. All: typed ones are read aloud too.", onclick: () => bridge.pub(TOPIC_IN, { kind: "set_speak", mode: store.status.speak === "all" ? "auto" : "all" }) });
  const usage = h("span", { class: "cc-usage" });
  const meta = h("div", { class: "cc-meta" }, modeChip, h("span", { class: "cc-modelwrap" }, modelChip, pop), speakChip, h("span", { class: "cc-spacer" }), usage);
  const dock = h("div", { class: "cc-dock" }, slash, atts, h("div", { class: "cc-compose" }, input, sendBtn), meta);

  // the status bar (narrow windows) and the panel (every size: a column, a drawer or an overlay)
  const stripRobot = robotEl(26), stripTitle = h("span", { class: "st" }), stripSub = h("span", { class: "sm" }), stripFill = h("i");
  const strip = h("div", { class: "cc-strip" }, stripRobot, stripTitle, stripSub, h("span", { class: "gap" }), h("span", { class: "bar3" }, stripFill),
    h("button", { class: "cc-btn", type: "button", onclick: () => openPanel() }, "Steps"));
  const statRobot = robotEl(44), statTitle = h("b"), statSub = h("small"), barFill = h("i"), stepCount = h("span"), stepsEl = h("ul", { class: "cc-steps" }), filesEl = h("div", { class: "cc-files" }), sheetEl = h("div", { class: "cc-sheetwrap" });
  const panel = h("div", { class: "cc-panel" },
    h("div", { class: "cc-stat" }, statRobot, h("div", {}, statTitle, statSub), h("span", { class: "gap" }), h("button", { class: "cc-x", type: "button", "aria-label": "Close", onclick: () => closePanel() }, "✕")),
    h("div", { class: "cc-bar" }, barFill), h("div", { class: "cc-sec" }, h("span", {}, "Steps"), stepCount), stepsEl,
    h("div", { class: "cc-sec files-h" }, h("span", {}, "Files changed")), filesEl, sheetEl);
  const tabRobot = robotEl(34), tabN = h("span", { class: "n" }), tabFill = h("i");
  const tab = h("button", { class: "cc-tab", type: "button", "aria-label": "Open the activity panel", onclick: () => openPanel() }, tabRobot, tabN, h("span", { class: "v" }, tabFill));
  const side = h("aside", { class: "cc-side" }, tab, panel);
  const scrim = h("div", { class: "cc-scrim", onclick: () => closePanel() });
  const probe = h("span", { class: "cc-probe", "aria-hidden": "true" });
  const root = h("div", { class: "cc", "data-m": "wide", "data-h": "tall", "data-w": "ok" }, h("div", { class: "cc-main" }, strip, h("div", { class: "cc-body" }, scroll, jump), hintBar, dock), side, scrim, probe);
  host.append(root);

  // ---------------------------------------------------------------- layout: the panel changes shape with the window
  function applyLayout() {
    const u = probe.getBoundingClientRect().width / 100 || 1;       // the dashboard's unit as this window has it (zoom included)
    const w = root.clientWidth / u, hh = root.clientHeight / u;
    if (!w || !hh) return;
    const l = layoutFor(w, hh);
    root.dataset.m = l.mode; root.dataset.h = l.short ? "short" : "tall"; root.dataset.w = l.tiny ? "tiny" : "ok";
    if (l.mode === "wide") root.classList.remove("open");
    syncOpen();
  }
  const ro = new ResizeObserver(applyLayout);
  ro.observe(root);
  window.addEventListener("jarvis-unit", applyLayout); window.addEventListener("jarvis-widget-zoom", applyLayout);
  const pending = () => store.items.find((i) => i.kind === "permission" && i.status === "pending");
  function syncOpen() {                                             // Claude needs a decision: the panel opens by itself, and closes again once it is answered
    const p = pending();
    root.classList.toggle("has-sheet", !!p);
    if (root.dataset.m === "wide") return;
    if (p && !root.classList.contains("open")) { root.classList.add("open"); auto = true; }
    else if (!p && auto && !pinned) { root.classList.remove("open"); auto = false; }
  }
  function openPanel() { if (root.dataset.m === "wide") return; pinned = true; auto = false; root.classList.add("open"); }
  function closePanel() { pinned = false; auto = false; root.classList.remove("open"); }

  // ---------------------------------------------------------------- scrolling
  const nearBottom = () => scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 90;
  function toBottom(force) { if (force) stick = true; if (stick) requestAnimationFrame(() => { scroll.scrollTop = scroll.scrollHeight; jump.hidden = true; }); }
  scroll.addEventListener("scroll", () => { stick = nearBottom(); jump.hidden = stick; });

  // ---------------------------------------------------------------- the conversation
  function previewEl(name, inputObj) {
    const p = toolPreview(name, inputObj);
    if (p.type === "command") return h("div", { class: "cc-prev" }, p.note ? h("div", { class: "cc-prev-note" }, p.note) : null, h("pre", { class: "cc-code" }, `$ ${p.text}`));
    if (p.type === "diff") {
      return h("div", { class: "cc-prev" }, p.path ? h("div", { class: "cc-prev-note" }, p.path) : null,
        h("pre", { class: "cc-code cc-diff" }, p.lines.map((l) => h("span", { class: l.sign === "+" ? "add" : "del" }, `${l.sign} ${l.t}`))));
    }
    if (p.type === "code") return h("div", { class: "cc-prev" }, p.path ? h("div", { class: "cc-prev-note" }, p.path) : null, h("pre", { class: "cc-code" }, p.text));
    return h("div", { class: "cc-prev" }, h("pre", { class: "cc-code" }, p.text));
  }
  const indexOf = (item) => store.items.findIndex((i) => i.id === item.id);
  /** The run of tool calls and permission requests this item is in: the conversation shows one line for it ("3 steps"), the panel has the detail. */
  function runOf(item) {
    const items = store.items;
    const at = indexOf(item);
    let a = at, b = at;
    while (a > 0 && isStep(items[a - 1])) a--;
    while (b < items.length - 1 && isStep(items[b + 1])) b++;
    return items.slice(a, b + 1);
  }
  function stepRef(item) {
    const run = runOf(item);
    if (run[0].id !== item.id) return h("div", { class: "cc-item", hidden: true });
    const asking = run.some((i) => i.kind === "permission" && i.status === "pending"), running = run.some((i) => i.kind === "tool" && i.status === "running");
    const files = fileChanges(run).length;
    const text = `${run.length} step${run.length > 1 ? "s" : ""}${files ? ` · ${files} file${files > 1 ? "s" : ""} changed` : ""}${asking ? " · waiting for you" : running ? " · working" : ""}`;
    return h("div", { class: "cc-item cc-refwrap" }, h("button", { class: `cc-ref${asking ? " ask" : ""}`, type: "button", onclick: () => openPanel() }, text, h("span", { class: "go" }, " →")));
  }
  function assistantEl(item) {
    if (!item.text && !item.streaming) return h("div", { class: "cc-item", hidden: true });          // a block that was only its [say] line
    let prev = null;
    for (let i = indexOf(item) - 1; i >= 0; i--) { const k = store.items[i].kind; if (isStep(store.items[i]) || k === "thinking") continue; prev = k; break; }
    const body = h("div", { class: "cc-md" });
    body.innerHTML = renderMarkdown(item.text);
    const el = h("div", { class: "cc-item cc-turn c", "data-streaming": item.streaming ? "1" : "0" }, prev === "assistant" ? null : h("div", { class: "lbl" }, "Claude"), body);
    el._body = body;
    return el;
  }
  function build(item) {
    switch (item.kind) {
      case "user": return h("div", { class: "cc-item cc-turn u" }, h("div", { class: "lbl" }, "You", item.voice ? " · by voice" : ""), h("div", { class: "txt" }, item.text, item.images ? h("span", { class: "cc-imgnote" }, ` · ${item.images} image${item.images > 1 ? "s" : ""}`) : null));
      case "assistant": return assistantEl(item);
      case "thinking":
        if (!item.text) return item.streaming ? h("div", { class: "cc-item cc-think live" }, h("span", { class: "spin" }), h("span", {}, "thinking")) : h("div", { class: "cc-item", hidden: true });
        return h("details", { class: "cc-item cc-think" }, h("summary", {}, h("span", {}, item.streaming ? "Thinking…" : "Thought")), h("div", { class: "cc-think-text" }, item.text));
      case "tool": case "permission": return stepRef(item);
      case "notice": return h("div", { class: `cc-item cc-note ${item.level || "info"}` }, item.text);
      default: return h("div", { class: "cc-item", hidden: true });
    }
  }
  function replace(item) {
    const el = build(item), old = els.get(item.id);
    if (old) old.replaceWith(el); else list.append(el);
    els.set(item.id, el);
  }
  function draw(item) {
    if (!item) return;
    const was = nearBottom();
    const old = els.get(item.id);
    if (item.kind === "assistant" && old && old._body) {                    // streamed text: only its body changes, at most once a frame
      old.dataset.streaming = item.streaming ? "1" : "0";
      redraw.set(item.id, item);
      if (redraw.size === 1) requestAnimationFrame(() => { for (const it of redraw.values()) { const e = els.get(it.id); if (e && e._body) e._body.innerHTML = renderMarkdown(it.text); } redraw.clear(); if (stick) scroll.scrollTop = scroll.scrollHeight; });
      return;
    }
    replace(item);
    if (isStep(item)) { const first = runOf(item)[0]; if (first.id !== item.id) replace(first); }      // the run's one line counts its steps
    if (was || item.kind === "user") stick = true;
    toBottom(false);
  }
  function redrawAll() {
    list.replaceChildren(); els.clear();
    for (const item of store.items) { const el = build(item); list.append(el); els.set(item.id, el); }
    empty.hidden = store.items.length > 0;
    history = historyOf(store.items);
    stick = true; toBottom(true);
  }

  // ---------------------------------------------------------------- the panel: steps, files, a permission
  function stepRow(item) {
    const perm = item.kind === "permission", isOpen = open.has(item.id);
    const mark = perm ? (item.status === "pending" ? h("span", { class: "spin" }) : item.status === "allowed" ? h("span", { class: "ok" }, "✓") : h("span", { class: "bad" }, "✕"))
      : item.status === "running" ? h("span", { class: "spin" }) : item.status === "error" ? h("span", { class: "bad" }, "✕") : h("span", { class: "ok" }, "✓");
    const head = h("button", { class: "cc-step", type: "button", "aria-expanded": String(isOpen), onclick: () => { isOpen ? open.delete(item.id) : open.add(item.id); paintPanel(); } },
      mark, h("span", { class: "tn" }, perm ? "Permission" : item.name || "Tool"), h("span", { class: "sum" }, perm ? `${item.tool || ""} ${item.summary || ""}`.trim() : item.summary || ""),
      !perm && item.status !== "running" && item.result ? h("span", { class: "res" }, resultSummary(item.result)) : null);
    const detail = isOpen && !perm ? h("div", { class: "cc-step-detail" }, previewEl(item.name, item.input),
      item.result ? h("pre", { class: "cc-code cc-result" }, item.result.length > RESULT_DOM_CHARS ? `${item.result.slice(0, RESULT_DOM_CHARS)}\n… (${item.result.length - RESULT_DOM_CHARS} more characters)` : item.result) : null) : null;
    return h("li", { "data-status": item.status }, head, detail);
  }
  function sheetFor(item) {
    const label = alwaysLabel(item.suggestions);
    const answer = (allow, always) => bridge.pub(TOPIC_IN, { kind: "permission", request_id: item.request_id, allow, always: !!always });
    return h("div", { class: "cc-sheet" }, h("h4", {}, `${item.tool || "A tool"} ${item.summary || ""}`.trim()), h("p", {}, "Claude is asking before it does this."),
      previewEl(item.tool_name || item.tool, item.input),
      h("div", { class: "act" }, h("button", { class: "cc-btn primary", type: "button", onclick: () => answer(true, false) }, "Allow"),
        label ? h("button", { class: "cc-btn", type: "button", onclick: () => answer(true, true) }, label) : null,
        h("button", { class: "cc-btn", type: "button", onclick: () => answer(false, false) }, "Deny")));
  }
  function elapsed() { return turnStart && isBusy(store.status) ? ` · ${Math.max(0, Math.round((Date.now() - turnStart) / 1000))}s` : ""; }
  function subText(steps, s) {
    const { total, done } = stepStats(steps);
    return total ? `${done} of ${total} step${total > 1 ? "s" : ""}${elapsed()}` : isBusy(s) ? `Starting the task${elapsed()}` : store.items.length ? "Nothing running" : "No task running";
  }
  function paintPanel() {
    panelQueued = false;
    const s = store.status, state = robotState(store.items, s), steps = turnSteps(store.items), { total, done } = stepStats(steps), files = fileChanges(store.items), p = pending();
    const text = robotText(state, s), pct = total ? Math.round((done / total) * 100) : 0;
    const sub = subText(steps, s);
    [statRobot, stripRobot, tabRobot].forEach((r) => setRobot(r, state));
    statTitle.textContent = stripTitle.textContent = text; statSub.textContent = stripSub.textContent = sub;
    barFill.style.width = stripFill.style.width = `${pct}%`; tabFill.style.height = `${pct}%`; tabN.textContent = String(done); stepCount.textContent = String(total);
    tabN.hidden = !total;
    stepsEl.replaceChildren(...steps.map(stepRow));
    filesEl.replaceChildren(...(files.length ? files.map((f) => h("div", {}, h("span", { class: "fp" }, f.path), h("span", {}, h("span", { class: "plus" }, `+${f.plus}`), " ", h("span", { class: "minus" }, `−${f.minus}`))))
      : [h("div", { class: "none" }, "none yet")]));
    sheetEl.replaceChildren(...(p ? [sheetFor(p)] : []));
    syncOpen();
    onState({ busy: isBusy(s), text: state === "ask" ? "Needs you" : isBusy(s) ? text : s.state === "idle" ? "Ready" : text, state });
  }
  const schedulePanel = () => { if (!panelQueued) { panelQueued = true; requestAnimationFrame(paintPanel); } };
  const ticker = setInterval(() => { if (isBusy(store.status)) statSub.textContent = stripSub.textContent = subText(turnSteps(store.items), store.status); }, 1000);      // the seconds of the task keep counting

  // ---------------------------------------------------------------- status, chips
  function paintStatus() {
    const s = store.status, busy = isBusy(s);
    root.classList.toggle("busy", busy);
    sendBtn.classList.toggle("stop", busy && !input.value.trim());
    sendBtn.title = busy && !input.value.trim() ? "Stop (Esc)" : "Send (Enter)";
    sendBtn.setAttribute("aria-label", sendBtn.title.split(" ")[0]);
    modeChip.textContent = modeLabel(s.mode);
    modeChip.dataset.mode = s.mode || "";
    modelChip.textContent = `${prettyModel(s.model) || "Model"} ▾`;
    speakChip.textContent = s.speak === "all" ? "Voice: all" : "Voice: auto";
    const rate = ratePercent(s.rate), cost = formatCost(s.cost);
    usage.textContent = [rate != null ? `${rate}% of the 5h limit` : "", cost].filter(Boolean).join(" · ");
    schedulePanel();
  }
  function paintPop() {
    pop.replaceChildren(...(store.info.models || []).map((m) => h("button", { class: "cc-pop-item", type: "button", role: "menuitem", onclick: () => { bridge.pub(TOPIC_IN, { kind: "set_model", model: m.value }); pop.hidden = true; } },
      h("b", {}, m.name), h("span", {}, m.description))));
  }
  // a menu above the composer is as tall as the room above it, never taller than the window: it scrolls instead
  const fitMenu = (el) => { el.style.setProperty("--room", `${Math.max(72, dock.offsetTop - 10)}px`); };
  function togglePop() { if (!pop.hidden) { pop.hidden = true; return; } paintPop(); pop.hidden = !pop.children.length; if (!pop.hidden) fitMenu(pop); }
  document.addEventListener("pointerdown", (e) => { if (!pop.hidden && !pop.parentElement.contains(e.target)) pop.hidden = true; });
  const setMode = (mode) => bridge.pub(TOPIC_IN, { kind: "set_mode", mode });

  // ---------------------------------------------------------------- the service
  const off = bridge.on(TOPIC_OUT, (m) => {
    if (!m || !Array.isArray(m.ops)) return;
    heard = true; hintBar.hidden = true;
    for (const c of applyOps(store, m.ops)) {
      if (c.type === "reset") { redrawAll(); paintStatus(); }
      else if (c.type === "item") {
        empty.hidden = true; draw(c.item);
        if (c.item.kind === "user") { history = historyOf(store.items); if (c.isNew) turnStart = Date.now(); }
      } else if (c.type === "status") paintStatus();
      else if (c.type === "info") paintSlash();
    }
    schedulePanel();
  });
  bridge.pub(TOPIC_IN, { kind: "attach" });
  const quiet = setTimeout(() => { if (!heard) { hintBar.textContent = "The Claude chat service did not answer. Restart JARVIS (python boot.py) to start it."; hintBar.hidden = false; } }, NO_ANSWER_MS);
  paintStatus();
  requestAnimationFrame(applyLayout);

  // ---------------------------------------------------------------- composer
  function autosize() { input.style.height = "auto"; input.style.height = `${Math.min(input.scrollHeight, parseFloat(getComputedStyle(input).lineHeight || 20) * 9)}px`; }
  function send() {
    const text = input.value.trim();
    if (!text && !attachments.length) return;
    if (text.toLowerCase() === "/terminal") { input.value = ""; slashQuery = ""; autosize(); paintSlash(); onTerminal(); return; }      // a local command: never sent to Claude
    bridge.pub(TOPIC_IN, { kind: "send", text, images: attachments.map((a) => ({ media_type: a.media_type, data: a.data })) });
    input.value = ""; slashQuery = ""; attachments = []; paintAtts(); historyAt = -1; draft = ""; autosize(); paintSlash(); paintStatus();
    stick = true; toBottom(true);
  }
  const stop = () => bridge.pub(TOPIC_IN, { kind: "interrupt" });

  // The slash menu follows what was TYPED (slashQuery); arrowing through it writes the highlighted command into the text bar as a preview, without changing
  // the list, and keeps the highlighted line in view. Enter or Tab completes it ("/compact "), Escape puts back what was typed, a click completes too.
  let slashQuery = "";
  function paintSlash() {
    const found = slashMatches([...store.info.commands, LOCAL_COMMAND], slashQuery, 200);
    slashAt = Math.min(slashAt, Math.max(found.length - 1, 0));
    slash.hidden = !found.length;
    slash.replaceChildren(...found.map((c, i) => h("button", { class: "cc-slash-item", type: "button", role: "option",
      onpointerenter: () => { slashAt = i; markSlash(false); }, onpointerdown: (e) => { e.preventDefault(); pick(c); } }, h("b", {}, `/${c.name}`), h("span", {}, c.description || ""))));
    slash._found = found;
    if (found.length) { fitMenu(slash); markSlash(true); }
  }
  function markSlash(reveal) {
    [...slash.children].forEach((el, i) => { el.classList.toggle("on", i === slashAt); el.setAttribute("aria-selected", String(i === slashAt)); });
    if (reveal && slash.children[slashAt]) slash.children[slashAt].scrollIntoView({ block: "nearest" });
  }
  function pick(c) { input.value = `/${c.name} `; slashQuery = input.value; slash.hidden = true; input.focus(); autosize(); }

  input.addEventListener("input", () => { slashQuery = input.value; slashAt = 0; autosize(); paintSlash(); paintStatus(); });
  input.addEventListener("keydown", (e) => {
    const menu = !slash.hidden && slash._found && slash._found.length;
    if (menu && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
      e.preventDefault();
      slashAt = (slashAt + (e.key === "ArrowDown" ? 1 : slash._found.length - 1)) % slash._found.length;
      markSlash(true); input.value = `/${slash._found[slashAt].name}`; autosize();
      return;
    }
    if (menu && (e.key === "Tab" || (e.key === "Enter" && !e.shiftKey))) { e.preventDefault(); pick(slash._found[slashAt]); return; }
    if (e.key === "Escape") { e.preventDefault(); if (menu) { slash.hidden = true; input.value = slashQuery; autosize(); } else if (isBusy(store.status)) stop(); else closePanel(); return; }
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); return; }
    if (e.key === "Tab" && e.shiftKey) { e.preventDefault(); setMode(nextMode(store.status.mode)); return; }
    if (e.key === "ArrowUp" && !input.value.slice(0, input.selectionStart).includes("\n") && history.length && (input.value === "" || historyAt >= 0)) {
      e.preventDefault();
      if (historyAt < 0) draft = input.value;
      historyAt = Math.min(historyAt + 1, history.length - 1); input.value = history[historyAt]; autosize(); return;
    }
    if (e.key === "ArrowDown" && historyAt >= 0 && !input.value.slice(input.selectionEnd).includes("\n")) {
      e.preventDefault();
      historyAt -= 1; input.value = historyAt < 0 ? draft : history[historyAt]; autosize();
    }
  });

  // pictures: pasted or dropped, shown as thumbnails, sent with the message
  function paintAtts() {
    atts.hidden = !attachments.length;
    atts.replaceChildren(...attachments.map((a, i) => h("span", { class: "cc-att" }, h("img", { src: a.url, alt: a.name }), h("button", { type: "button", "aria-label": "Remove", onclick: () => { attachments.splice(i, 1); paintAtts(); } }, "×"))));
  }
  function attach(files) {
    for (const file of files) {
      if (!isImage(file)) continue;
      const reader = new FileReader();
      reader.onload = () => { const url = String(reader.result); attachments.push({ media_type: file.type, data: url.slice(url.indexOf(",") + 1), url, name: file.name || "image" }); paintAtts(); };
      reader.readAsDataURL(file);
    }
  }
  input.addEventListener("paste", (e) => { const files = [...(e.clipboardData?.files || [])]; if (files.some(isImage)) { e.preventDefault(); attach(files); } });
  dock.addEventListener("dragover", (e) => { if ([...(e.dataTransfer?.items || [])].some((i) => i.kind === "file")) e.preventDefault(); });
  dock.addEventListener("drop", (e) => { const files = [...(e.dataTransfer?.files || [])]; if (files.some(isImage)) { e.preventDefault(); attach(files); } });

  // links open in the browser (the dashboard window never navigates); code blocks copy
  root.addEventListener("click", (e) => {
    const a = e.target.closest && e.target.closest("a[data-ext]");
    if (a) { e.preventDefault(); openExternal(a.getAttribute("href")); return; }
    const copy = e.target.closest && e.target.closest("button[data-copy]");
    if (copy) {
      const code = copy.closest(".md-code")?.querySelector("code")?.textContent || "";
      navigator.clipboard?.writeText(code).then(() => { copy.textContent = "Copied"; setTimeout(() => { copy.textContent = "Copy"; }, 1200); }).catch(() => {});
    }
  });
  scroll.addEventListener("click", () => { if (!getSelection()?.toString()) input.focus(); });

  return {
    focus: () => input.focus(),
    dispose() { off(); clearTimeout(quiet); clearInterval(ticker); ro.disconnect(); window.removeEventListener("jarvis-unit", applyLayout); window.removeEventListener("jarvis-widget-zoom", applyLayout); },
  };
}
