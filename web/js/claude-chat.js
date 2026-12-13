// The Claude chat, laid out as a Workbench: the conversation on one side, and what Claude is doing (the robot, the steps of this turn, the files it changed,
// a permission waiting for you) in a panel on the other. src/clClaudeChat.py keeps Claude Code running in its headless streaming mode (one process per
// session) and publishes the conversations as items (messages, tool calls, permission requests) on jarvis/claude/chat/out; this draws them and sends what you
// do (a message, Stop, an answer to a permission request, a mode or model change) on jarvis/claude/chat/in. Nothing depends on a terminal grid, so the
// window can be any size:
//   wide (760+ design px)  the panel is a column beside the conversation;
//   rail (520-760)         the panel folds into a thin rail (the robot, a step counter, a progress line); it opens over the conversation on a click,
//                          and by itself when Claude needs a decision;
//   strip (under 520)      no side column: a status bar on top, and the panel drops down from it as a drawer;
//   short (under 380 tall) the composer shrinks to a line.
// Several sessions can run at once, each a conversation of its own with its own robot: they are tabs above the conversation (or a list in the panel, a
// column of robots in the rail), and a switcher in the status bar when the window is narrow. A session that needs you or finishes says so on its tab.
import { bridge } from "./bridge.js";
import { h, icon } from "./ui.js";
import { openExternal } from "./shell.js";
import { renderMarkdown } from "./markdown.js";
import { robotEl, setRobot } from "./robot.js";
import { createStore, applyOps, isBusy, formatCost, limitInfo, slashMatches, mentionAt, applyMention, toolPreview, alwaysLabel, resultSummary, historyOf, modeLabel, nextMode,
         prettyModel, isImage, turnSteps, stepStats, fileChanges, robotState, robotText, layoutFor, badgeOf, stepSession, afterClose, needsYou } from "./chat-model.js";

export const TOPIC_IN = "jarvis/claude/chat/in", TOPIC_OUT = "jarvis/claude/chat/out";
export const STYLE_KEY = "jarvis.claude.sessions.v1";                // "tabs" | "list": how the sessions are shown (when the window is wide enough for either)
const NO_ANSWER_MS = 5000;
const LOCAL_COMMAND = { name: "terminal", description: "Open a shell terminal in this window (the >_ button goes back)" };
const RESULT_DOM_CHARS = 6000;                                      // how much of a tool's output is put on the page (the rest is in the conversation anyway)
const ROBOT_WORDS = { idle: "idle", think: "thinking", work: "working", ask: "needs you", talk: "answering" };
const isStep = (i) => i && (i.kind === "tool" || i.kind === "permission");
export const STRIP_TABS_KEY = "jarvis.claude.striptabs.v1";         // "on" | "off": the tab row in the narrowest layout (where a menu in the status bar replaces it)
const readStripTabs = () => { try { return localStorage.getItem(STRIP_TABS_KEY) === "on"; } catch { return false; } };
const readStyle = () => { try { return localStorage.getItem(STYLE_KEY) === "list" ? "list" : "tabs"; } catch { return "tabs"; } };

/** `onState({ busy, text, state, more })` is called whenever the state of the session on screen changes (the window's title bar shows it); `more` is another
 *  session that is waiting for you ({ id, title }) or null. Returns { focus, select, dispose }. */
export function createChat(host, { onState = () => {}, onTerminal = () => {} } = {}) {
  const sessions = new Map();                                       // id -> a session: its conversation and the view of it
  const gone = new Set();                                           // ids that were closed: nothing more is drawn for them
  let order = [], S = null;                                         // the ids in tab order; the session on screen
  let info = { commands: [], models: [] }, limits = {};             // what every session shares: the CLI's commands and models, and the account's usage limits
  let recent = [], mention = null, mentionTimer = null, mentionNonce = null;       // closed sessions that can come back; the "@file" being completed
  let heard = false, slashAt = 0, slashQuery = "", pinned = false, auto = false, panelQueued = false, renaming = false, pendingNonce = null, lastSig = "", style = readStyle();

  // ---------------------------------------------------------------- structure
  const jump = h("button", { class: "cc-jump", type: "button", hidden: true, "aria-label": "Jump to the latest message", onclick: () => toBottom(S, true) }, "↓");
  const body = h("div", { class: "cc-body" }, jump);
  const hintBar = h("div", { class: "cc-hint", hidden: true });

  const input = h("textarea", { class: "cc-input", rows: "1", placeholder: "Message Claude…", "aria-label": "Message Claude", spellcheck: "false" });
  const sendBtn = h("button", { class: "cc-send", type: "button", "aria-label": "Send", title: "Send (Enter)", onclick: () => (isBusy(S.store.status) && !input.value.trim() ? stop() : send()) });
  const slash = h("div", { class: "cc-slash", role: "listbox", hidden: true });
  const mentions = h("div", { class: "cc-slash cc-mention", role: "listbox", "aria-label": "Files", hidden: true });
  const atts = h("div", { class: "cc-atts", hidden: true });
  const modeChip = h("button", { class: "cc-chip", type: "button", title: "Permissions: how much Claude asks before acting (Shift+Tab)", onclick: () => setMode(nextMode(S.store.status.mode)) });
  const modelChip = h("button", { class: "cc-chip", type: "button", title: "Model", onclick: () => togglePop() });
  const pop = h("div", { class: "cc-pop", role: "menu", hidden: true });
  const speakChip = h("button", { class: "cc-chip", type: "button", title: "Voice questions are always answered aloud. Auto: typed messages are answered in silence. All: typed ones are read aloud too.", onclick: () => pub("set_speak", { mode: S.store.status.speak === "all" ? "auto" : "all" }) });
  const usage = h("span", { class: "cc-usage" });
  const meta = h("div", { class: "cc-meta" }, modeChip, h("span", { class: "cc-modelwrap" }, modelChip, pop), speakChip, h("span", { class: "cc-spacer" }), usage);
  const dock = h("div", { class: "cc-dock" }, slash, mentions, atts, h("div", { class: "cc-compose" }, input, sendBtn), meta);

  // the sessions: tabs above the conversation, a list in the panel, robots in the rail, a switcher in the status bar
  const tabs = h("div", { class: "cc-tabs", role: "tablist", "aria-label": "Sessions", hidden: true });
  const listEl = h("div", { class: "cc-sessions" });
  const railEl = h("div", { class: "cc-rail" });
  const menu = h("div", { class: "cc-smenu", role: "menu" });
  const switcher = h("button", { class: "cc-swb", type: "button", "aria-label": "Sessions", onclick: (e) => toggleMenu(e.currentTarget) });

  // the status bar (narrow windows) and the panel (every size: a column, a drawer or an overlay)
  const stripTitle = h("span", { class: "st" }), stripSub = h("span", { class: "sm" }), stripFill = h("i");
  let stripTabs = readStripTabs();
  const tabsBtn = h("button", { class: "cc-btn cc-tabsbtn", type: "button", title: "Show the session tabs", "aria-pressed": String(stripTabs), onclick: () => setStripTabs(!stripTabs) }, "Tabs");
  const strip = h("div", { class: "cc-strip" }, switcher, stripTitle, stripSub, h("span", { class: "gap" }), h("span", { class: "bar3" }, stripFill), tabsBtn,
    h("button", { class: "cc-btn", type: "button", onclick: () => openPanel() }, "Steps"));
  const statRobot = robotEl(44), statTitle = h("b"), statSub = h("small"), barFill = h("i"), stepCount = h("span"), stepsEl = h("ul", { class: "cc-steps" }), filesEl = h("div", { class: "cc-files" }), sheetEl = h("div", { class: "cc-sheetwrap" });
  const panel = h("div", { class: "cc-panel" }, listEl,
    h("div", { class: "cc-stat" }, statRobot, h("div", {}, statTitle, statSub), h("span", { class: "gap" }), h("button", { class: "cc-x", type: "button", "aria-label": "Close", onclick: () => closePanel() }, "✕")),
    h("div", { class: "cc-bar" }, barFill), h("div", { class: "cc-sec" }, h("span", {}, "Steps"), stepCount), stepsEl,
    h("div", { class: "cc-sec files-h" }, h("span", {}, "Files changed")), filesEl, sheetEl);
  const tabRobot = robotEl(34), tabN = h("span", { class: "n" }), tabFill = h("i");
  const tab = h("button", { class: "cc-tab", type: "button", "aria-label": "Open the activity panel", onclick: () => openPanel() }, tabRobot, tabN, h("span", { class: "v" }, tabFill));
  const side = h("aside", { class: "cc-side" }, railEl, tab, panel);
  const scrim = h("div", { class: "cc-scrim", onclick: () => closePanel() });
  const probe = h("span", { class: "cc-probe", "aria-hidden": "true" });
  const root = h("div", { class: "cc", "data-m": "wide", "data-h": "tall", "data-w": "ok", "data-ss": style, "data-st": stripTabs ? "on" : "off" }, h("div", { class: "cc-main" }, tabs, strip, body, hintBar, dock), side, scrim, menu, probe);
  host.append(root);

  /** One session: the conversation (its own store and its own scrolling list) and what the view keeps of it. */
  function makeSession(id) {
    const empty = h("div", { class: "cc-empty" }, robotEl(64, "idle"), h("div", { class: "cc-empty-title" }, "Claude"),
      h("div", { class: "cc-empty-sub" }, "Ask a question or hand it a task in this project."),
      h("div", { class: "cc-empty-keys" }, h("span", {}, "Enter ", h("i", {}, "send")), h("span", {}, "Shift+Enter ", h("i", {}, "new line")), h("span", {}, "/ ", h("i", {}, "commands")), h("span", {}, "Esc ", h("i", {}, "stop"))));
    const list = h("div", { class: "cc-list" });
    const scroll = h("div", { class: "cc-scroll", tabindex: "-1", hidden: true }, empty, list);
    const s = { id, title: "New session", store: createStore(), els: new Map(), open: new Set(), redraw: new Map(), empty, list, scroll, stick: true, top: 0, history: [], historyAt: -1, recall: "",
      text: "", attachments: [], turnStart: 0, unread: false };
    // Following the answer is the default, and the reader's choice to stop: the moment they scroll UP (the wheel, a touch drag, the keys, the scroll
    // bar: the position goes up, which the stream's own scrolling never does) it stops following, even before they are 90 px away. The stream scrolls
    // to the bottom each frame, which used to cancel a small or smooth scroll, so nobody could leave. It follows again only when they come back to
    // the bottom (or press the jump button).
    const leave = () => { if (s !== S) return; s.stick = false; jump.hidden = false; };
    scroll.addEventListener("wheel", (e) => { if (e.deltaY < 0) leave(); }, { passive: true });
    let lastTop = 0;
    scroll.addEventListener("scroll", () => {
      if (s !== S || scroll.hidden) return;
      const up = scroll.scrollTop < lastTop - 1; lastTop = scroll.scrollTop;
      s.stick = up ? false : s.stick ? nearBottom(s) : nearBottom(s, 24);
      s.top = scroll.scrollTop; jump.hidden = s.stick;
    });
    scroll.addEventListener("click", () => { if (!getSelection()?.toString()) input.focus(); });
    body.insertBefore(scroll, jump);
    return s;
  }
  function session(id) {
    let s = sessions.get(id);
    if (!s) { s = makeSession(id); sessions.set(id, s); }
    return s;
  }
  S = makeSession(null); S.scroll.hidden = false;                  // until the service says which sessions there are

  // ---------------------------------------------------------------- layout: the panel changes shape with the window
  function applyLayout() {
    const u = probe.getBoundingClientRect().width / 100 || 1;       // the dashboard's unit as this window has it (zoom included)
    const w = root.clientWidth / u, hh = root.clientHeight / u;
    if (!w || !hh) return;
    const l = layoutFor(w, hh);
    if (root.dataset.m !== l.mode) closeMenu();
    root.dataset.m = l.mode; root.dataset.h = l.short ? "short" : "tall"; root.dataset.w = l.tiny ? "tiny" : "ok";
    if (l.mode === "wide") root.classList.remove("open");
    syncOpen();
  }
  const ro = new ResizeObserver(applyLayout);
  ro.observe(root);
  window.addEventListener("jarvis-unit", applyLayout); window.addEventListener("jarvis-widget-zoom", applyLayout);
  const pending = () => S.store.items.find((i) => i.kind === "permission" && i.status === "pending");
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
  const nearBottom = (s, within = 90) => s.scroll.scrollHeight - s.scroll.scrollTop - s.scroll.clientHeight < within;
  function toBottom(s, force) { if (force) s.stick = true; if (s.stick && s === S) requestAnimationFrame(() => { s.scroll.scrollTop = s.scroll.scrollHeight; jump.hidden = true; }); }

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
  const indexOf = (s, item) => s.store.items.findIndex((i) => i.id === item.id);
  /** The run of tool calls and permission requests this item is in: the conversation shows one line for it ("3 steps"), the panel has the detail. */
  function runOf(s, item) {
    const items = s.store.items;
    const at = indexOf(s, item);
    let a = at, b = at;
    while (a > 0 && isStep(items[a - 1])) a--;
    while (b < items.length - 1 && isStep(items[b + 1])) b++;
    return items.slice(a, b + 1);
  }
  function stepRef(s, item) {
    const run = runOf(s, item);
    if (run[0].id !== item.id) return h("div", { class: "cc-item", hidden: true });
    const asking = run.some((i) => i.kind === "permission" && i.status === "pending"), running = run.some((i) => i.kind === "tool" && i.status === "running");
    const files = fileChanges(run).length;
    const text = `${run.length} step${run.length > 1 ? "s" : ""}${files ? ` · ${files} file${files > 1 ? "s" : ""} changed` : ""}${asking ? " · waiting for you" : running ? " · working" : ""}`;
    return h("div", { class: "cc-item cc-refwrap" }, h("button", { class: `cc-ref${asking ? " ask" : ""}`, type: "button", onclick: () => openPanel() }, text, h("span", { class: "go" }, " →")));
  }
  function assistantEl(s, item) {
    if (!item.text && !item.streaming) return h("div", { class: "cc-item", hidden: true });          // a block that was only its [say] line
    let prev = null;
    for (let i = indexOf(s, item) - 1; i >= 0; i--) { const k = s.store.items[i].kind; if (isStep(s.store.items[i]) || k === "thinking") continue; prev = k; break; }
    const text = h("div", { class: "cc-md" });
    text.innerHTML = renderMarkdown(item.text);
    const el = h("div", { class: "cc-item cc-turn c", "data-streaming": item.streaming ? "1" : "0" }, prev === "assistant" ? null : h("div", { class: "lbl" }, "Claude"), text);
    el._body = text;
    return el;
  }
  function build(s, item) {
    switch (item.kind) {
      case "user": return h("div", { class: "cc-item cc-turn u" }, h("div", { class: "lbl" }, "You", item.voice ? " · by voice" : ""), h("div", { class: "txt" }, item.text, item.images ? h("span", { class: "cc-imgnote" }, ` · ${item.images} image${item.images > 1 ? "s" : ""}`) : null));
      case "assistant": return assistantEl(s, item);
      case "thinking":
        if (!item.text) return item.streaming ? h("div", { class: "cc-item cc-think live" }, h("span", { class: "spin" }), h("span", {}, "thinking")) : h("div", { class: "cc-item", hidden: true });
        return h("details", { class: "cc-item cc-think" }, h("summary", {}, h("span", {}, item.streaming ? "Thinking…" : "Thought")), h("div", { class: "cc-think-text" }, item.text));
      case "tool": case "permission": return stepRef(s, item);
      case "notice": return h("div", { class: `cc-item cc-note ${item.level || "info"}` }, item.text);
      default: return h("div", { class: "cc-item", hidden: true });
    }
  }
  function replace(s, item) {
    const el = build(s, item), old = s.els.get(item.id);
    if (old) old.replaceWith(el); else s.list.append(el);
    s.els.set(item.id, el);
  }
  function draw(s, item) {
    if (!item) return;
    const was = nearBottom(s);
    const old = s.els.get(item.id);
    if (item.kind === "assistant" && old && old._body) {                    // streamed text: only its body changes, at most once a frame
      old.dataset.streaming = item.streaming ? "1" : "0";
      s.redraw.set(item.id, item);
      if (s.redraw.size === 1) requestAnimationFrame(() => {
        for (const it of s.redraw.values()) { const e = s.els.get(it.id); if (e && e._body) e._body.innerHTML = renderMarkdown(it.text); }
        s.redraw.clear();
        if (s.stick && s === S) s.scroll.scrollTop = s.scroll.scrollHeight;
      });
      return;
    }
    replace(s, item);
    if (isStep(item)) { const first = runOf(s, item)[0]; if (first.id !== item.id) replace(s, first); }      // the run's one line counts its steps
    if (was || item.kind === "user") s.stick = true;
    toBottom(s, false);
  }
  function redrawAll(s) {
    s.list.replaceChildren(); s.els.clear();
    for (const item of s.store.items) { const el = build(s, item); s.list.append(el); s.els.set(item.id, el); }
    s.empty.hidden = s.store.items.length > 0;
    s.history = historyOf(s.store.items);
    s.stick = true; toBottom(s, true);
  }

  // ---------------------------------------------------------------- the panel: steps, files, a permission
  function stepRow(item) {
    const perm = item.kind === "permission", isOpen = S.open.has(item.id);
    const mark = perm ? (item.status === "pending" ? h("span", { class: "spin" }) : item.status === "allowed" ? h("span", { class: "ok" }, "✓") : h("span", { class: "bad" }, "✕"))
      : item.status === "running" ? h("span", { class: "spin" }) : item.status === "error" ? h("span", { class: "bad" }, "✕") : h("span", { class: "ok" }, "✓");
    const head = h("button", { class: "cc-step", type: "button", "aria-expanded": String(isOpen), onclick: () => { isOpen ? S.open.delete(item.id) : S.open.add(item.id); paintPanel(); } },
      mark, h("span", { class: "tn" }, perm ? "Permission" : item.name || "Tool"), h("span", { class: "sum" }, perm ? `${item.tool || ""} ${item.summary || ""}`.trim() : item.summary || ""),
      !perm && item.status !== "running" && item.result ? h("span", { class: "res" }, resultSummary(item.result)) : null);
    const detail = isOpen && !perm ? h("div", { class: "cc-step-detail" }, previewEl(item.name, item.input),
      item.result ? h("pre", { class: "cc-code cc-result" }, item.result.length > RESULT_DOM_CHARS ? `${item.result.slice(0, RESULT_DOM_CHARS)}\n… (${item.result.length - RESULT_DOM_CHARS} more characters)` : item.result) : null) : null;
    return h("li", { "data-status": item.status }, head, detail);
  }
  function sheetFor(item) {
    const label = alwaysLabel(item.suggestions);
    const answer = (allow, always) => pub("permission", { request_id: item.request_id, allow, always: !!always });
    return h("div", { class: "cc-sheet" }, h("h4", {}, `${item.tool || "A tool"} ${item.summary || ""}`.trim()), h("p", {}, "Claude is asking before it does this."),
      previewEl(item.tool_name || item.tool, item.input),
      h("div", { class: "act" }, h("button", { class: "cc-btn primary", type: "button", onclick: () => answer(true, false) }, "Allow"),
        label ? h("button", { class: "cc-btn", type: "button", onclick: () => answer(true, true) }, label) : null,
        h("button", { class: "cc-btn", type: "button", onclick: () => answer(false, false) }, "Deny")));
  }
  function elapsed() { return S.turnStart && isBusy(S.store.status) ? ` · ${Math.max(0, Math.round((Date.now() - S.turnStart) / 1000))}s` : ""; }
  function subText(steps, st) {
    const { total, done } = stepStats(steps);
    return total ? `${done} of ${total} step${total > 1 ? "s" : ""}${elapsed()}` : isBusy(st) ? `Starting the task${elapsed()}` : S.store.items.length ? "Nothing running" : "No task running";
  }
  function paintPanel() {
    panelQueued = false;
    const store = S.store, st = store.status, state = robotState(store.items, st), steps = turnSteps(store.items), { total, done } = stepStats(steps), files = fileChanges(store.items), p = pending();
    const text = robotText(state, st), pct = total ? Math.round((done / total) * 100) : 0;
    const sub = subText(steps, st);
    [statRobot, tabRobot].forEach((r) => setRobot(r, state));
    statTitle.textContent = stripTitle.textContent = text; statSub.textContent = stripSub.textContent = sub;
    barFill.style.width = stripFill.style.width = `${pct}%`; tabFill.style.height = `${pct}%`; tabN.textContent = String(done); stepCount.textContent = String(total);
    tabN.hidden = !total;
    stepsEl.replaceChildren(...steps.map(stepRow));
    filesEl.replaceChildren(...(files.length ? files.map((f) => h("div", {}, h("span", { class: "fp" }, f.path), h("span", {}, h("span", { class: "plus" }, `+${f.plus}`), " ", h("span", { class: "minus" }, `−${f.minus}`))))
      : [h("div", { class: "none" }, "none yet")]));
    sheetEl.replaceChildren(...(p ? [sheetFor(p)] : []));
    syncOpen();
    const rows = paintSessions();
    onState({ busy: isBusy(st), text: state === "ask" ? "Needs you" : isBusy(st) ? text : st.state === "idle" ? "Ready" : text, state, more: needsYou(rows, S.id) });
  }
  const schedulePanel = () => { if (!panelQueued) { panelQueued = true; requestAnimationFrame(paintPanel); } };
  const ticker = setInterval(() => { if (isBusy(S.store.status)) statSub.textContent = stripSub.textContent = subText(turnSteps(S.store.items), S.store.status); }, 1000);      // the seconds of the task keep counting

  // ---------------------------------------------------------------- the sessions: tabs, a list, robots, a switcher
  const badgeEl = (b, short) => (b === "ask" ? h("span", { class: `b ask${short ? " short" : ""}`, title: "Needs you" }, short ? "!" : "Needs you")
    : b === "work" ? h("span", { class: "b" }, h("span", { class: "spin" })) : b === "done" ? h("span", { class: "b done", title: "Finished" }) : null);
  function rowsOf() {
    return order.map((id) => sessions.get(id)).filter(Boolean).map((s) => ({ id: s.id, title: s.title, robot: robotState(s.store.items, s.store.status), badge: badgeOf(s.store, s.unread) }));
  }
  /** Draws the tabs, the list, the rail and the switcher (only when something about them changed). Returns the rows. */
  function paintSessions(force) {
    const rows = rowsOf(), at = S.id;
    const sig = JSON.stringify([rows, at, style, recent]);
    if (renaming || (sig === lastSig && !force)) return rows;
    lastSig = sig;
    tabs.hidden = !rows.length;
    tabs.replaceChildren(...rows.map((r) => h("button", { class: "s-tab", type: "button", role: "tab", "data-sid": r.id, "aria-selected": String(r.id === at), title: r.title, onclick: () => show(r.id) },
      robotEl(18, r.robot), h("span", { class: "t" }, r.title), badgeEl(r.badge, true),
      h("span", { class: "x", role: "button", "aria-label": `Close ${r.title}`, title: "Close (Alt+W)", onclick: (e) => { e.stopPropagation(); closeSession(r.id); } }, "✕"))),
      h("button", { class: "s-new", type: "button", title: "New session (Alt+N)", "aria-label": "New session", onclick: () => newSession() }, "+"),
      ...(recent.length ? [h("button", { class: "s-new s-recent", type: "button", title: "Reopen a closed session", "aria-label": "Reopen a closed session", "aria-haspopup": "menu", onclick: (e) => toggleRecent(e.currentTarget) }, "↺")] : []),
      h("button", { class: "s-style", type: "button", title: "Show the sessions as a list in the panel", "aria-label": "Show the sessions as a list", onclick: () => setStyle("list") }, "☰"));
    listEl.replaceChildren(h("div", { class: "hd" }, h("span", {}, "Sessions"), h("span", { class: "hd-act" },
      h("button", { type: "button", onclick: () => newSession() }, "+ New"),
      recent.length ? h("button", { type: "button", title: "Reopen a closed session", onclick: (e) => toggleRecent(e.currentTarget) }, "↺ Recent") : null, h("button", { type: "button", title: "Show the sessions as tabs", onclick: () => setStyle("tabs") }, "Tabs"))),
      ...rows.map((r) => h("button", { class: "row-s", type: "button", "data-sid": r.id, "aria-selected": String(r.id === at), onclick: () => show(r.id) },
        robotEl(22, r.robot), h("span", { class: "t" }, r.title, h("small", {}, ROBOT_WORDS[r.robot] || "")), badgeEl(r.badge))));
    railEl.replaceChildren(...rows.map((r) => h("button", { class: "rs", type: "button", "data-sid": r.id, "aria-selected": String(r.id === at), title: r.title, onclick: () => show(r.id) },
      robotEl(26, r.robot), r.badge === "ask" ? h("span", { class: "b ask short" }, "!") : badgeEl(r.badge, true))), h("button", { class: "plus", type: "button", "aria-label": "New session", title: "New session (Alt+N)", onclick: () => newSession() }, icon("add.svg", { size: 14 })),
      h("button", { class: "plus tabs-back", type: "button", "aria-label": "Show the sessions as tabs", title: "Show the sessions as tabs", onclick: () => setStyle("tabs") }));      // the list style hides the tabs: the way back is here too
    const cur = rows.find((r) => r.id === at) || rows[0];
    switcher.replaceChildren(robotEl(18, cur ? cur.robot : "idle"), h("span", { class: "t" }, cur ? cur.title : "Claude"), h("span", { class: "n" }, String(rows.length || 1)),
      rows.some((r) => r.id !== at && r.badge === "ask") ? h("span", { class: "b ask short" }, "!") : null, " ▾");
    const sel = tabs.querySelector('[aria-selected="true"]');
    if (sel && tabs.scrollWidth > tabs.clientWidth) sel.scrollIntoView({ block: "nearest", inline: "nearest" });
    return rows;
  }
  /** The narrowest layout (a status bar with a sessions menu instead of tabs): this button puts the tab row back, and takes it away again. */
  function setStripTabs(on) {
    stripTabs = on; root.dataset.st = on ? "on" : "off"; tabsBtn.setAttribute("aria-pressed", String(on)); lastSig = "";
    try { localStorage.setItem(STRIP_TABS_KEY, on ? "on" : "off"); } catch { /* a private window: it is simply not remembered */ }
    paintSessions(true);
  }
  function setStyle(next) {
    style = next; root.dataset.ss = next; lastSig = "";
    try { localStorage.setItem(STYLE_KEY, next); } catch { /* a private window: it is simply not remembered */ }
    paintSessions(true);
  }
  function toggleMenu(anchor) {
    if (menu.classList.contains("on")) { closeMenu(); return; }
    const rows = rowsOf(), at = S.id;
    menu.replaceChildren(h("div", { class: "cap" }, "Sessions"),
      ...rows.map((r) => h("button", { class: "row-s", type: "button", role: "menuitem", "aria-selected": String(r.id === at), onclick: () => { closeMenu(); show(r.id); } }, robotEl(22, r.robot), h("span", { class: "t" }, r.title), badgeEl(r.badge))),
      h("div", { class: "sep" }), h("button", { class: "row-s", type: "button", role: "menuitem", onclick: () => { closeMenu(); newSession(); } }, h("span", { class: "t" }, "＋ New session")),
      h("div", { class: "sep" }), h("div", { class: "keys" }, h("kbd", {}, "Alt"), "+", h("kbd", {}, "N"), " new · ", h("kbd", {}, "Alt"), "+", h("kbd", {}, "W"), " close", h("br"),
        h("kbd", {}, "Alt"), "+", h("kbd", {}, "←"), h("kbd", {}, "→"), " switch · ", h("kbd", {}, "Alt"), "+", h("kbd", {}, "1-9"), " jump"));
    const a = anchor.getBoundingClientRect(), r = root.getBoundingClientRect();
    menu.style.left = `${Math.max(6, Math.min(a.left - r.left, r.width - menu.offsetWidth - 6))}px`; menu.style.top = `${a.bottom - r.top + 4}px`;
    menu.classList.add("on");
    menu.style.left = `${Math.max(6, Math.min(a.left - r.left, r.width - menu.offsetWidth - 6))}px`;
  }
  /** The menu of closed conversations: one click brings one back as a new tab (the service reads its history and resumes it). */
  function toggleRecent(anchor) {
    if (menu.classList.contains("on")) { closeMenu(); return; }
    menu.replaceChildren(h("div", { class: "cap" }, "Reopen a closed session"),
      ...recent.map((r) => h("button", { class: "row-s", type: "button", role: "menuitem", title: r.title,
        onclick: () => { closeMenu(); pendingNonce = `n${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`; bridge.pub(TOPIC_IN, { kind: "reopen", cli_session: r.id, nonce: pendingNonce }); } }, h("span", { class: "t" }, r.title))));
    const a = anchor.getBoundingClientRect(), r = root.getBoundingClientRect();
    menu.classList.add("on");
    menu.style.left = `${Math.max(6, Math.min(a.left - r.left, r.width - menu.offsetWidth - 6))}px`; menu.style.top = `${a.bottom - r.top + 4}px`;
  }
  function closeMenu() { menu.classList.remove("on"); }
  document.addEventListener("pointerdown", (e) => { if (menu.classList.contains("on") && !menu.contains(e.target) && !switcher.contains(e.target) && !e.target.closest(".s-recent, .cc-sessions .hd-act button")) closeMenu(); });

  function beginRename(host, id) {
    const s = sessions.get(id);
    if (!s || renaming) return;
    renaming = true;
    const field = h("input", { value: s.title, "aria-label": "Session name", maxlength: "60" }), label = host.querySelector(".t");
    label.replaceWith(field); field.focus(); field.select();
    const done = (ok) => { if (!renaming) return; renaming = false; if (ok && field.value.trim() && field.value.trim() !== s.title) pub("rename", { sid: id, title: field.value.trim() }, true); paintSessions(true); };
    field.addEventListener("blur", () => done(true));
    field.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); done(true); } if (e.key === "Escape") done(false); e.stopPropagation(); });
  }
  root.addEventListener("dblclick", (e) => { const t = e.target.closest && e.target.closest(".s-tab .t, .row-s .t"); const host = t && t.closest("[data-sid]"); if (host) beginRename(host, host.dataset.sid); });

  /** Puts a session on screen: its conversation, its draft in the composer, its panel. */
  function show(id) {
    const s = sessions.get(id);
    if (!s || s === S) { if (s) input.focus(); return; }
    const prev = S;
    prev.text = input.value;
    if (prev.id === null) s.text = prev.text;                        // what was typed before the service answered goes with you
    S = s; s.unread = false;
    if (prev.id === null) prev.scroll.remove();                      // the empty page shown before the service answered
    for (const x of sessions.values()) x.scroll.hidden = x !== s;
    input.value = s.text; slashQuery = ""; slash.hidden = true; pop.hidden = true; closeMentions(); autosize(); paintAtts();
    jump.hidden = s.stick;
    requestAnimationFrame(() => { s.scroll.scrollTop = s.stick ? s.scroll.scrollHeight : s.top; });
    bridge.pub(TOPIC_IN, { kind: "select", sid: id });
    paintStatus(); paintPanel(); paintSessions(true);
    input.focus();
  }
  const newSession = () => { pendingNonce = `n${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`; bridge.pub(TOPIC_IN, { kind: "new", nonce: pendingNonce }); };
  const closeSession = (id) => bridge.pub(TOPIC_IN, { kind: "close", sid: id });
  /** The sessions the service says there are (their titles, which one the window should open on, a new one asked for here, one closed). */
  function onSessions(op) {
    const before = order;
    order = (op.list || []).map((x) => x.id);
    recent = Array.isArray(op.recent) ? op.recent : [];
    for (const x of op.list || []) { const s = session(x.id); s.title = x.title || s.title; }
    if (op.closed) {
      gone.add(op.closed);
      const s = sessions.get(op.closed);
      if (s) {
        const next = S === s ? afterClose(before, op.closed) : null;
        if (S === s) { s.scroll.remove(); sessions.delete(op.closed); S = makeSession(null); S.scroll.hidden = false; }      // (replaced at once by the next one)
        else { s.scroll.remove(); sessions.delete(op.closed); }
        if (next && sessions.has(next)) show(next);
      }
    }
    if (S.id === null && order.length) show(order.includes(op.selected) ? op.selected : order[0]);
    if (op.created && op.nonce && op.nonce === pendingNonce) { pendingNonce = null; show(op.created); }
    lastSig = "";
  }

  // ---------------------------------------------------------------- status, chips
  function paintStatus() {
    const st = S.store.status, busy = isBusy(st);
    root.classList.toggle("busy", busy);
    sendBtn.classList.toggle("stop", busy && !input.value.trim());
    sendBtn.title = busy && !input.value.trim() ? "Stop (Esc)" : "Send (Enter)";
    sendBtn.setAttribute("aria-label", sendBtn.title.split(" ")[0]);
    modeChip.textContent = modeLabel(st.mode);
    modeChip.dataset.mode = st.mode || "";
    modelChip.textContent = `${prettyModel(st.model) || "Model"} ▾`;
    speakChip.textContent = st.speak === "all" ? "Voice: all" : "Voice: auto";
    paintUsage();
    schedulePanel();
  }
  /** The account's usage under the composer: how much of the limit is used and when it resets, or that it was reached. The dollar figure of the tab is only a tooltip:
   *  on a subscription it is what the tokens would cost at API prices, nothing that is charged. */
  function paintUsage() {
    const l = limitInfo(limits, Date.now() / 1000), cost = formatCost(S.store.status.cost);
    usage.textContent = l.text;
    usage.dataset.level = l.level;
    usage.title = [l.title, cost ? `This tab so far: about ${cost} at API prices (not charged on a subscription).` : ""].filter(Boolean).join(" ");
  }
  const usageTimer = setInterval(paintUsage, 30000);                // a window that resets stops being shown even when nothing is said
  function paintPop() {
    pop.replaceChildren(...(info.models || []).map((m) => h("button", { class: "cc-pop-item", type: "button", role: "menuitem", onclick: () => { pub("set_model", { model: m.value }); pop.hidden = true; } },
      h("b", {}, m.name), h("span", {}, m.description))));
  }
  // a menu above the composer is as tall as the room above it, never taller than the window: it scrolls instead
  const fitMenu = (el) => { el.style.setProperty("--room", `${Math.max(72, dock.offsetTop - 10)}px`); };
  function togglePop() { if (!pop.hidden) { pop.hidden = true; return; } paintPop(); pop.hidden = !pop.children.length; if (!pop.hidden) fitMenu(pop); }
  document.addEventListener("pointerdown", (e) => { if (!pop.hidden && !pop.parentElement.contains(e.target)) pop.hidden = true; });
  /** A message to the service about the session on screen (a message for no session in particular, before the service has said which there are, goes to its selected one). */
  function pub(kind, extra = {}, ownSid = false) { bridge.pub(TOPIC_IN, { kind, ...(!ownSid && S.id ? { sid: S.id } : {}), ...extra }); }
  const setMode = (mode) => pub("set_mode", { mode });

  // ---------------------------------------------------------------- the service
  const off = bridge.on(TOPIC_OUT, (m) => {
    if (!m || !Array.isArray(m.ops)) return;
    heard = true; hintBar.hidden = true;
    for (const op of m.ops) {
      if (op.op === "sessions") onSessions(op);
      else if (op.op === "info") { info = { commands: [], models: [], ...op.info }; paintSlash(); }
      else if (op.op === "limits") { limits = op.limits || {}; paintUsage(); }
      else if (op.op === "files") { if (op.nonce && op.nonce === mentionNonce) paintMentions(op.list || []); }
      else if (op.sid && !gone.has(op.sid)) {
        const s = session(op.sid), wasBusy = isBusy(s.store.status);
        for (const c of applyOps(s.store, [op])) {
          if (c.type === "reset") redrawAll(s);
          else if (c.type === "item") {
            s.empty.hidden = true; draw(s, c.item);
            if (c.item.kind === "user") { s.history = historyOf(s.store.items); if (c.isNew) s.turnStart = Date.now(); }
          }
        }
        if (wasBusy && !isBusy(s.store.status) && s !== S) s.unread = true;          // it finished while you were looking at another
        if (s === S && op.op === "status") paintStatus();
      }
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
    if (!text && !S.attachments.length) return;
    if (text.toLowerCase() === "/terminal") { input.value = ""; slashQuery = ""; autosize(); paintSlash(); onTerminal(); return; }      // a local command: never sent to Claude
    pub("send", { text, images: S.attachments.map((a) => ({ media_type: a.media_type, data: a.data })) });
    input.value = ""; slashQuery = ""; closeMentions(); S.attachments = []; paintAtts(); S.historyAt = -1; S.recall = ""; autosize(); paintSlash(); paintStatus();
    S.stick = true; toBottom(S, true);
  }
  const stop = () => pub("interrupt");

  // The slash menu follows what was TYPED (slashQuery); arrowing through it writes the highlighted command into the text bar as a preview, without changing
  // the list, and keeps the highlighted line in view. Enter or Tab completes it ("/compact "), Escape puts back what was typed, a click completes too.
  function paintSlash() {
    const found = slashMatches([...info.commands, LOCAL_COMMAND], slashQuery, 200);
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

  // "@" completes a file name: what is typed after it is sent to the service (debounced), which answers with the project's files that match; arrows move,
  // Tab or Enter write "@path " into the text, Esc closes. Claude reads the file itself from the path.
  function closeMentions() { mention = null; clearTimeout(mentionTimer); mentionNonce = null; mentions.hidden = true; mentions._found = []; }
  function updateMention() {
    const m = slash.hidden ? mentionAt(input.value, input.selectionStart) : null;
    if (!m) { closeMentions(); return; }
    if (mention && mention.m.start === m.start && mention.m.query === m.query) return;
    mention = { m, at: 0 };
    clearTimeout(mentionTimer);
    mentionTimer = setTimeout(() => { mentionNonce = `f${Date.now().toString(36)}${Math.random().toString(36).slice(2, 5)}`; bridge.pub(TOPIC_IN, { kind: "files", query: m.query, nonce: mentionNonce }); }, 120);
  }
  function paintMentions(list) {
    if (!mention) return;
    mentions._found = list; mention.at = Math.min(mention.at, Math.max(list.length - 1, 0));
    mentions.hidden = !list.length;
    mentions.replaceChildren(...list.map((path, i) => {
      const slashAt2 = path.lastIndexOf("/");
      return h("button", { class: "cc-slash-item" + (i === mention.at ? " on" : ""), type: "button", role: "option", "aria-selected": String(i === mention.at),
        onpointerenter: () => { mention.at = i; markMentions(false); }, onpointerdown: (e) => { e.preventDefault(); pickMention(path); } },
        h("b", {}, slashAt2 < 0 ? path : path.slice(slashAt2 + 1)), h("span", {}, slashAt2 < 0 ? "" : path.slice(0, slashAt2)));
    }));
    if (list.length) fitMenu(mentions);
  }
  function markMentions(reveal) {
    [...mentions.children].forEach((el, i) => { el.classList.toggle("on", i === mention.at); el.setAttribute("aria-selected", String(i === mention.at)); });
    if (reveal && mentions.children[mention.at]) mentions.children[mention.at].scrollIntoView({ block: "nearest" });
  }
  function pickMention(path) {
    if (!mention) return;
    const r = applyMention(input.value, mention.m, input.selectionStart, path);
    input.value = r.text; input.setSelectionRange(r.caret, r.caret); closeMentions(); input.focus(); autosize();
  }
  const mentionOpen = () => !mentions.hidden && mentions._found && mentions._found.length;

  input.addEventListener("input", () => { slashQuery = input.value; slashAt = 0; autosize(); paintSlash(); paintStatus(); updateMention(); });
  input.addEventListener("click", updateMention);
  input.addEventListener("keyup", (e) => { if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) updateMention(); });
  input.addEventListener("blur", () => setTimeout(closeMentions, 150));
  input.addEventListener("keydown", (e) => {
    if (mentionOpen()) {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); mention.at = (mention.at + (e.key === "ArrowDown" ? 1 : mentions._found.length - 1)) % mentions._found.length; markMentions(true); return; }
      if (e.key === "Tab" || (e.key === "Enter" && !e.shiftKey)) { e.preventDefault(); pickMention(mentions._found[mention.at]); return; }
      if (e.key === "Escape") { e.preventDefault(); closeMentions(); return; }
    }
    const menuOpen = !slash.hidden && slash._found && slash._found.length;
    if (menuOpen && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
      e.preventDefault();
      slashAt = (slashAt + (e.key === "ArrowDown" ? 1 : slash._found.length - 1)) % slash._found.length;
      markSlash(true); input.value = `/${slash._found[slashAt].name}`; autosize();
      return;
    }
    if (menuOpen && (e.key === "Tab" || (e.key === "Enter" && !e.shiftKey))) { e.preventDefault(); pick(slash._found[slashAt]); return; }
    if (e.key === "Escape") { e.preventDefault(); if (menuOpen) { slash.hidden = true; input.value = slashQuery; autosize(); } else if (isBusy(S.store.status)) stop(); else closePanel(); return; }
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); return; }
    if (e.key === "Tab" && e.shiftKey) { e.preventDefault(); setMode(nextMode(S.store.status.mode)); return; }
    if (e.key === "ArrowUp" && !input.value.slice(0, input.selectionStart).includes("\n") && S.history.length && (input.value === "" || S.historyAt >= 0)) {
      e.preventDefault();
      if (S.historyAt < 0) S.recall = input.value;
      S.historyAt = Math.min(S.historyAt + 1, S.history.length - 1); input.value = S.history[S.historyAt]; autosize(); return;
    }
    if (e.key === "ArrowDown" && S.historyAt >= 0 && !input.value.slice(input.selectionEnd).includes("\n")) {
      e.preventDefault();
      S.historyAt -= 1; input.value = S.historyAt < 0 ? S.recall : S.history[S.historyAt]; autosize();
    }
  });

  // sessions from the keyboard: Alt+N a new one, Alt+W closes this one, Alt+Left/Right the neighbour, Alt+1..9 jumps
  root.addEventListener("keydown", (e) => {
    if (!e.altKey || e.ctrlKey || e.metaKey || renaming) return;
    const digit = /^Digit([1-9])$/.exec(e.code);
    if (e.code === "KeyN") newSession();
    else if (e.code === "KeyW") { if (S.id) closeSession(S.id); }
    else if (e.code === "ArrowLeft" || e.code === "ArrowRight") { const to = stepSession(order, S.id, e.code === "ArrowRight" ? 1 : -1); if (to) show(to); }
    else if (digit) { const to = order[Number(digit[1]) - 1]; if (to) show(to); }
    else return;
    e.preventDefault();
  });

  // pictures: pasted or dropped, shown as thumbnails, sent with the message
  function paintAtts() {
    atts.hidden = !S.attachments.length;
    atts.replaceChildren(...S.attachments.map((a, i) => h("span", { class: "cc-att" }, h("img", { src: a.url, alt: a.name }), h("button", { type: "button", "aria-label": "Remove", onclick: () => { S.attachments.splice(i, 1); paintAtts(); } }, "×"))));
  }
  function attach(files) {
    const to = S;                                                   // a picture belongs to the session it was dropped on, even if you switch before it is read
    for (const file of files) {
      if (!isImage(file)) continue;
      const reader = new FileReader();
      reader.onload = () => { const url = String(reader.result); to.attachments.push({ media_type: file.type, data: url.slice(url.indexOf(",") + 1), url, name: file.name || "image" }); if (to === S) paintAtts(); };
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

  return {
    focus: () => input.focus(),
    select: (id) => show(id),
    dispose() { off(); clearTimeout(quiet); clearInterval(ticker); clearInterval(usageTimer); ro.disconnect(); window.removeEventListener("jarvis-unit", applyLayout); window.removeEventListener("jarvis-widget-zoom", applyLayout); },
  };
}
