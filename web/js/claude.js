// The Claude window. Two things can be in it, one at a time:
//  - the chat (claude-chat.js): Claude Code in its headless streaming mode, drawn as a conversation (src/clClaudeChat.py);
//  - a full shell terminal (console.js, src/clConsole.py), switched to with the >_ button or "/terminal", and back with the same button.
// Neither stops when it is switched away from. The title bar carries the chat's state (working / ready), and a pill when another session needs you.
import { h } from "./ui.js";
import { createChat } from "./claude-chat.js";
import { loadXterm, createConsole, SHELL } from "./console.js";

export const claudeWindow = {
  id: "widget_claude", title: "Claude", w: 900, h: 620,
  build(body, win) {
    let termView = false, chat = null, consoleView = null, chatState = { busy: false, text: "…", more: null };
    const chip = h("span", { class: "cl-chip" }, h("i", { class: "cl-pulse" }), h("span", {}, "…"));      // after the title: a pulse while Claude works
    const more = h("button", { class: "cl-more", type: "button", title: "Another session is waiting for you: go to it", onclick: () => chatState.more && chat?.select(chatState.more.id) });
    const chatHost = h("div", { class: "cc-host" });
    const termHost = h("div", { class: "cl-term", hidden: true, "aria-label": "Terminal" });
    const swap = h("button", { class: "chrome-btn cl-swap", title: "Switch between the Claude chat and a terminal", "aria-label": "Switch between Claude and a terminal", onclick: () => showTerm(!termView) }, ">_");
    win.title.append(chip, more); win.head.insertBefore(swap, win.pin);
    body.append(h("div", { class: "cl-wrap" }, chatHost, termHost));

    function updateChip() {
      chip.lastChild.textContent = termView ? "shell" : chatState.text;
      chip.classList.toggle("busy", !termView && chatState.busy);
      swap.classList.toggle("on", termView);
      const other = chatState.more;
      more.classList.toggle("on", !!other);
      if (other) more.textContent = `${other.title} needs you`;
    }
    function showTerm(on) {
      termView = on;
      chatHost.hidden = on; termHost.hidden = !on;
      updateChip();
      if (on) {
        loadXterm().then(() => { if (!consoleView) consoleView = createConsole(termHost, SHELL); consoleView.fit(); consoleView.focus(); })
          .catch((e) => { termHost.textContent = `The terminal could not be loaded: ${e.message}`; });
      } else chat?.focus();
    }
    chat = createChat(chatHost, { onState: (s) => { chatState = s; updateChip(); }, onTerminal: () => showTerm(true) });
    updateChip();
    queueMicrotask(() => chat.focus());
    return { onClose: () => { chat.dispose(); consoleView?.dispose(); } };
  },
};
