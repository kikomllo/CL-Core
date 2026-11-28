// The Claude window. Three things can be in it, one at a time, and the window only decides which:
//  - the Claude session as a real terminal (console.js, a FIXED grid whose text follows the window): when the bridge streams the session's output
//    (snapshots say `raw`, Windows);
//  - a full shell terminal (console.js, src/clConsole.py), switched to with "/terminal" or the >_ button, and back with "/claude";
//  - the older drawing of the bridge's snapshots (claude-mirror.js): only for a backend with no raw stream (tmux on Linux).
// The snapshots (jarvis/claude/screen) also carry the state the title bar shows (working / session / shell). None of the views stops the session
// behind it when it is switched away from, and none of them is created before it is known which one the backend needs: opening the window
// must never resize the session by accident.
import { bridge } from "./bridge.js";
import { h } from "./ui.js";
import { isBusy } from "./claude-model.js";
import { loadXterm, createConsole, SHELL, CLAUDE } from "./console.js";
import { createMirror } from "./claude-mirror.js";

const NO_ANSWER_MS = 6000;

export const claudeWindow = {
  id: "widget_claude", title: "Claude", w: 900, h: 620,
  build(body, win) {
    let msg = null, kind = null, termView = false, resetBridge = false;      // kind: null until the first snapshot, then "raw" or "mirror"
    let consoleView = null, claudeView = null, mirror = null;

    const chip = h("span", { class: "cl-chip" }, h("i", { class: "cl-pulse" }), h("span", {}, "…"));      // after the title: a pulse while the session works
    const wait = h("div", { class: "cl-wait" }, "Connecting to Claude…");
    const termHost = h("div", { class: "cl-term", hidden: true, "aria-label": "Terminal" });
    const claudeHost = h("div", { class: "cl-term", hidden: true, "aria-label": "Claude session" });
    const swap = h("button", { class: "chrome-btn cl-swap", title: "Switch between the Claude session and a terminal (/terminal, /claude)", "aria-label": "Switch between Claude and a terminal",
      onclick: () => showTerm(!termView) }, ">_");
    win.title.append(chip); win.head.insertBefore(swap, win.pin);
    const wrap = h("div", { class: "cl-wrap" }, wait, claudeHost, termHost);
    body.append(wrap);
    const noAnswer = setTimeout(() => { if (!kind) wait.textContent = CLAUDE.missing; }, NO_ANSWER_MS);

    function layout() {
      const showShell = termView, showClaude = !termView && kind === "raw", showMirror = !termView && kind === "mirror";
      wait.hidden = showShell || kind !== null;
      claudeHost.hidden = !showClaude; termHost.hidden = !showShell;
      mirror?.show(showMirror);
      if (!showShell && !showClaude) return;
      loadXterm().then(() => {
        if (showShell) { if (!consoleView) consoleView = createConsole(termHost, SHELL); consoleView.fit(); consoleView.focus(); }
        else { if (!claudeView) claudeView = createConsole(claudeHost, CLAUDE); claudeView.fit(); claudeView.focus(); }
      }).catch((e) => { (showShell ? termHost : claudeHost).textContent = `The terminal could not be loaded: ${e.message}`; });
    }
    function showTerm(on) { termView = on; layout(); updateChip(); }
    function updateChip() {
      const busy = !termView && isBusy(msg);
      chip.lastChild.textContent = busy ? "working" : termView ? "shell" : "session";
      chip.classList.toggle("busy", busy);
      swap.classList.toggle("on", termView);
    }

    const off = bridge.on("jarvis/claude/screen", (m) => {
      if (!m || typeof m !== "object") return;
      if (m.mode === "terminal" && !resetBridge) { resetBridge = true; bridge.act("claude.ask", { text: "/claude" }); }      // the bridge's old snapshot shell is not used here: back to Claude
      if (m.mode === "terminal") return;
      msg = m;
      const k = m.raw ? "raw" : "mirror";
      if (k !== kind) {
        kind = k;
        if (k === "mirror" && !mirror) { mirror = createMirror({ onSwitch: showTerm }); wrap.prepend(...mirror.els); }
        layout();
      }
      if (kind === "mirror") mirror.update(m);
      updateChip();
    });
    updateChip();
    return { onClose: () => { off(); clearTimeout(noAnswer); consoleView?.dispose(); claudeView?.dispose(); mirror?.dispose(); } };
  },
};
