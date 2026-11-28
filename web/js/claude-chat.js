// The Claude chat: a conversation drawn the way a chat is, not a terminal. src/clClaudeChat.py keeps Claude Code running in its headless streaming
// mode and publishes the conversation as items (messages, tool calls, permission requests) on jarvis/claude/chat/out; this draws them and sends
// what you do (a message, Stop, an answer to a permission request, a mode or model change) on jarvis/claude/chat/in. Nothing here depends on a
// terminal grid, so the window can be any size and any zoom, and the text reflows.
import { bridge } from "./bridge.js";
import { h } from "./ui.js";
import { openExternal } from "./shell.js";
import { renderMarkdown } from "./markdown.js";
import { createStore, applyOps, isBusy, stateText, formatCost, ratePercent, slashMatches, toolPreview, alwaysLabel, resultSummary, historyOf,
         modeLabel, nextMode, MODES, prettyModel, isImage } from "./chat-model.js";

export const TOPIC_IN = "jarvis/claude/chat/in", TOPIC_OUT = "jarvis/claude/chat/out";
const NO_ANSWER_MS = 5000;
const LOCAL_COMMAND = { name: "terminal", description: "Open a shell terminal in this window (the >_ button goes back)" };
const RESULT_DOM_CHARS = 6000;                                      // how much of a tool's output is put on the page (the rest is in the conversation anyway)

/** A small spark: eight rounded rays of two lengths. Drawn here (it takes the colour of the text around it) rather than loaded. */
export function claudeMark(size = 18) {
  const rays = [0, 45, 90, 135, 180, 225, 270, 315].map((a, i) => {
    const len = i % 2 ? 7.2 : 9.6;
    const r = (a * Math.PI) / 180;
    return `<line x1="12" y1="12" x2="${(12 + Math.sin(r) * len).toFixed(2)}" y2="${(12 - Math.cos(r) * len).toFixed(2)}"/>`;
  }).join("");
  const span = document.createElement("span");
  span.className = "cc-mark";
  span.style.cssText = `width:calc(${size} * var(--u));height:calc(${size} * var(--u))`;
  span.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round">${rays}</svg>`;
  return span;
}

/** `onState({ busy, text })` is called whenever the session's state changes (the window's title bar shows it). Returns { focus, dispose }. */
export function createChat(host, { onState = () => {}, onTerminal = () => {} } = {}) {
  const store = createStore();
  const els = new Map();                                            // item id -> its element
  const open = new Set();                                           // tool cards the user opened
  let stick = true, heard = false, history = [], historyAt = -1, draft = "", slashAt = 0, attachments = [];
  const redraw = new Map();                                         // streamed items waiting for the next frame

  // ---------------------------------------------------------------- structure
  const list = h("div", { class: "cc-list" });
  const empty = h("div", { class: "cc-empty" }, claudeMark(34), h("div", { class: "cc-empty-title" }, "Claude"),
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
  const speakChip = h("button", { class: "cc-chip", type: "button", title: "Read Claude's answers aloud", onclick: () => bridge.pub(TOPIC_IN, { kind: "set_speak", on: store.status.speak === false }) });
  const usage = h("span", { class: "cc-usage" });
  const meta = h("div", { class: "cc-meta" }, modeChip, h("span", { class: "cc-modelwrap" }, modelChip, pop), speakChip, h("span", { class: "cc-spacer" }), usage);
  const dock = h("div", { class: "cc-dock" }, slash, atts, h("div", { class: "cc-compose" }, input, sendBtn), meta);
  const root = h("div", { class: "cc" }, h("div", { class: "cc-body" }, scroll, jump), hintBar, dock);
  host.append(root);

  // ---------------------------------------------------------------- scrolling
  const nearBottom = () => scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 90;
  function toBottom(force) { if (force) stick = true; if (stick) requestAnimationFrame(() => { scroll.scrollTop = scroll.scrollHeight; jump.hidden = true; }); }
  scroll.addEventListener("scroll", () => { stick = nearBottom(); jump.hidden = stick; });

  // ---------------------------------------------------------------- items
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

  function toolEl(item) {
    const isOpen = open.has(item.id);
    const head = h("button", { class: "cc-tool-head", type: "button", "aria-expanded": String(isOpen), onclick: () => { isOpen ? open.delete(item.id) : open.add(item.id); draw(store.byId.get(item.id)); } },
      h("span", { class: "cc-dot" }), h("span", { class: "cc-tool-name" }, item.name || "Tool"), h("span", { class: "cc-tool-sum" }, item.summary || ""),
      h("span", { class: "cc-tool-res" }, item.status === "running" ? "running…" : resultSummary(item.result)), h("span", { class: "cc-chev" }, isOpen ? "▾" : "▸"));
    const body = isOpen ? h("div", { class: "cc-tool-body" }, previewEl(item.name, item.input),
      item.result ? h("pre", { class: "cc-code cc-result" }, item.result.length > RESULT_DOM_CHARS ? `${item.result.slice(0, RESULT_DOM_CHARS)}\n… (${item.result.length - RESULT_DOM_CHARS} more characters)` : item.result) : null) : null;
    return h("div", { class: "cc-item cc-tool", "data-status": item.status }, head, body);
  }

  function permissionEl(item) {
    const pending = item.status === "pending";
    const label = alwaysLabel(item.suggestions);
    const answer = (allow, always) => bridge.pub(TOPIC_IN, { kind: "permission", request_id: item.request_id, allow, always: !!always });
    return h("div", { class: "cc-item cc-perm", "data-status": item.status },
      h("div", { class: "cc-perm-head" }, claudeMark(14), h("span", {}, pending ? "Claude wants to use " : item.status === "allowed" ? "Allowed " : "Declined "), h("b", {}, item.tool || "a tool"),
        h("span", { class: "cc-tool-sum" }, item.summary || "")),
      pending ? previewEl(item.tool_name || item.tool, item.input) : null,
      pending ? h("div", { class: "cc-perm-actions" },
        h("button", { class: "cc-btn primary", type: "button", onclick: () => answer(true, false) }, "Allow"),
        label ? h("button", { class: "cc-btn", type: "button", onclick: () => answer(true, true) }, label) : null,
        h("button", { class: "cc-btn", type: "button", onclick: () => answer(false, false) }, "Deny")) : null);
  }

  function assistantEl(item) {
    const body = h("div", { class: "cc-md" });
    body.innerHTML = renderMarkdown(item.text);
    const el = h("div", { class: "cc-item cc-assistant", "data-streaming": item.streaming ? "1" : "0" }, claudeMark(16), body);
    el._body = body;
    return el;
  }

  function build(item) {
    switch (item.kind) {
      case "user": return h("div", { class: "cc-item cc-user" }, h("div", { class: "cc-bubble" }, item.text, item.voice ? h("span", { class: "cc-imgnote" }, " · by voice") : null, item.images ? h("span", { class: "cc-imgnote" }, ` · ${item.images} image${item.images > 1 ? "s" : ""}`) : null));
      case "assistant": return assistantEl(item);
      case "thinking":
        if (!item.text) return item.streaming ? h("div", { class: "cc-item cc-think live" }, claudeMark(12), h("span", {}, "Thinking")) : h("div", { class: "cc-item", hidden: true });
        return h("details", { class: "cc-item cc-think" }, h("summary", {}, claudeMark(12), h("span", {}, item.streaming ? "Thinking…" : "Thought")), h("div", { class: "cc-think-text" }, item.text));
      case "tool": return toolEl(item);
      case "permission": return permissionEl(item);
      case "notice": return h("div", { class: `cc-item cc-note ${item.level || "info"}` }, item.text);
      default: return h("div", { class: "cc-item", hidden: true });
    }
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
    const el = build(item);
    if (old) old.replaceWith(el); else list.append(el);
    els.set(item.id, el);
    if (was || item.kind === "user") { stick = true; }
    toBottom(false);
  }

  function redrawAll() {
    list.replaceChildren(); els.clear();
    for (const item of store.items) { const el = build(item); list.append(el); els.set(item.id, el); }
    empty.hidden = store.items.length > 0;
    history = historyOf(store.items);
    stick = true; toBottom(true);
  }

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
    speakChip.textContent = s.speak === false ? "Voice off" : "Voice on";
    speakChip.classList.toggle("off", s.speak === false);
    const rate = ratePercent(s.rate), cost = formatCost(s.cost);
    usage.textContent = [rate != null ? `${rate}% of the 5h limit` : "", cost].filter(Boolean).join(" · ");
    onState({ busy, text: stateText(s), state: s.state });
  }
  function paintPop() {
    pop.replaceChildren(...(store.info.models || []).map((m) => h("button", { class: "cc-pop-item", type: "button", role: "menuitem", onclick: () => { bridge.pub(TOPIC_IN, { kind: "set_model", model: m.value }); pop.hidden = true; } },
      h("b", {}, m.name), h("span", {}, m.description))));
  }
  function togglePop() { if (!pop.hidden) { pop.hidden = true; return; } paintPop(); pop.hidden = !pop.children.length; }
  document.addEventListener("pointerdown", (e) => { if (!pop.hidden && !pop.parentElement.contains(e.target)) pop.hidden = true; });
  const setMode = (mode) => bridge.pub(TOPIC_IN, { kind: "set_mode", mode });

  // ---------------------------------------------------------------- the service
  const off = bridge.on(TOPIC_OUT, (m) => {
    if (!m || !Array.isArray(m.ops)) return;
    heard = true; hintBar.hidden = true;
    for (const c of applyOps(store, m.ops)) {
      if (c.type === "reset") { redrawAll(); paintStatus(); }
      else if (c.type === "item") { empty.hidden = true; draw(c.item); if (c.item.kind === "user") history = historyOf(store.items); }
      else if (c.type === "status") paintStatus();
      else if (c.type === "info") paintSlash();
    }
  });
  bridge.pub(TOPIC_IN, { kind: "attach" });
  const quiet = setTimeout(() => { if (!heard) { hintBar.textContent = "The Claude chat service did not answer. Restart JARVIS (python boot.py) to start it."; hintBar.hidden = false; } }, NO_ANSWER_MS);
  paintStatus();

  // ---------------------------------------------------------------- composer
  function autosize() { input.style.height = "auto"; input.style.height = `${Math.min(input.scrollHeight, parseFloat(getComputedStyle(input).lineHeight || 20) * 9)}px`; }
  function send() {
    const text = input.value.trim();
    if (!text && !attachments.length) return;
    if (text.toLowerCase() === "/terminal") { input.value = ""; autosize(); paintSlash(); onTerminal(); return; }      // a local command: never sent to Claude
    bridge.pub(TOPIC_IN, { kind: "send", text, images: attachments.map((a) => ({ media_type: a.media_type, data: a.data })) });
    input.value = ""; attachments = []; paintAtts(); historyAt = -1; draft = ""; autosize(); paintSlash(); paintStatus();
    stick = true; toBottom(true);
  }
  const stop = () => bridge.pub(TOPIC_IN, { kind: "interrupt" });

  function paintSlash() {
    const found = slashMatches([...store.info.commands, LOCAL_COMMAND], input.value);
    slashAt = Math.min(slashAt, Math.max(found.length - 1, 0));
    slash.hidden = !found.length;
    slash.replaceChildren(...found.map((c, i) => h("button", { class: `cc-slash-item${i === slashAt ? " on" : ""}`, type: "button", role: "option", "aria-selected": String(i === slashAt),
      onpointerdown: (e) => { e.preventDefault(); pick(c); } }, h("b", {}, `/${c.name}`), h("span", {}, c.description || ""))));
    slash._found = found;
  }
  function pick(c) { input.value = `/${c.name} `; slash.hidden = true; input.focus(); autosize(); }

  input.addEventListener("input", () => { slashAt = 0; autosize(); paintSlash(); paintStatus(); });
  input.addEventListener("keydown", (e) => {
    const menu = !slash.hidden && slash._found && slash._found.length;
    if (menu && (e.key === "ArrowDown" || e.key === "ArrowUp")) { e.preventDefault(); slashAt = (slashAt + (e.key === "ArrowDown" ? 1 : slash._found.length - 1)) % slash._found.length; paintSlash(); return; }
    if (menu && (e.key === "Tab" || (e.key === "Enter" && !e.shiftKey && !input.value.includes(" ")))) { e.preventDefault(); pick(slash._found[slashAt]); return; }
    if (e.key === "Escape") { e.preventDefault(); if (menu) { slash.hidden = true; } else if (isBusy(store.status)) stop(); return; }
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
    dispose() { off(); clearTimeout(quiet); },
  };
}
