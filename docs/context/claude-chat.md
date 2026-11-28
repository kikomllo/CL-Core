# Claude chat (the dashboard's Claude window)

The Claude window is a **chat**, not a terminal: `src/clClaudeChat.py` keeps Claude Code running in its headless streaming mode and publishes the
conversation as items on MQTT; `web/js/claude-chat.js` draws them as a **Workbench**: the conversation on one side (a label and the text, no bubbles; tool
calls collapse into one line, "3 steps · 1 file changed"), and a panel on the other with the Claude Code robot (it blinks, thinks, works, raises an arm when it
needs you, moves while it talks: `web/js/robot.js`), a progress bar, the steps of this turn (click one for its command / diff / output), the files changed
(+/− lines) and a pending permission as a sheet with the full diff. Plus the slash menu, model / mode / voice chips and pasted images in the composer.

**Resizing** (`layoutFor` in `chat-model.js`, decided from the window's size in design px so a zoom counts): *wide* (760 and up) the panel is a 300 px column;
*rail* (520-760) it folds into a 62 px rail (robot, step counter, progress line) that opens over the conversation on a click; *strip* (under 520) no side
column, a status bar on top and the panel drops down from it as a drawer; *short* (under 380 tall) the composer is one line. In rail and strip the panel opens
by itself when Claude asks for permission (the steps shrink and the files list steps aside so the decision comes first) and closes when answered, unless you
opened it. `.cc-side` and `.cc-body` are elastic regions for the window's minimum size (`ui.js` ELASTIC), so the minimum is the title bar plus the composer. Nothing depends on a terminal grid, so the window can be any size and any zoom. The `>_` button (or `/terminal`) still switches to a
real shell terminal (`console.js`, `clConsole.py`, see `claude-bridge-widget.md`). Why not embed the real TUI: Claude draws no input box in a grid
under ~38 rows, every resize makes it redraw, and **on a ConPTY a grow is not followed by a redraw** (measured: after a resize to 150 columns the
main screen kept its 120-column dividers; only a shrink redraws), so a window-shaped terminal can never be reliable.

**Sessions.** Several conversations run at once, each with its own `claude` process, transcript, model, mode and Claude Code robot. They are **tabs** above the
conversation (default), or a **list** at the top of the panel (and a column of robots in the rail); the choice is remembered (`localStorage` `jarvis.claude.sessions.v1`,
buttons `☰` / `Tabs`). In the narrow *strip* layout a **switcher** in the status bar opens a menu (sessions, new, the shortcuts). A tab shows its robot, its name
and a badge: a spinner while it works, **!** / "Needs you" when a permission waits, a green dot when it finished while you were on another. The title bar gets a pill
("<session> needs you") that jumps to a session that is waiting. A session is named after its first message (double-click a tab to rename). Alt+N new, Alt+W close,
Alt+Left/Right neighbour, Alt+1-9 jump. Each session keeps its own draft, attachments, scroll position and history (Up arrow). Closing a session ends its process at once (no confirmation).
A new session starts with the model, edit mode and voice setting in use.

**Sessions survive a restart** (`data/claude_chat_sessions.json`, written by the service on every change; gitignored runtime state). Per tab it keeps the name, the **model**, the
**edit setting** (permission mode: ask / auto-edit / plan ...), the **Voice flag** (auto / all: now per tab, part of the tab's status) and the CLI's id of the conversation; plus which tab was
selected. After a restart the tabs come back, the history is rebuilt from the CLI's own transcript (`<config dir>/projects/*/<id>.jsonl`, `utils/clChatHistory.py`: messages, answers,
thinking, tool calls with results; the latest 300 items, a note says if more were left out), and the process (started when the tab is used) gets `--resume <id>`, so Claude remembers too.
A tab whose transcript is gone comes back empty with its settings. If a resumed process ends without a word twice (or its transcript vanished) the id is dropped and the next message starts
a new conversation. `/clear` drops the id and keeps the tab's settings. Not done: a list of closed sessions to reopen.

## The CLI protocol (measured against claude 2.1.332, 2026-11-28)
`claude -p --input-format stream-json --output-format stream-json --verbose --include-partial-messages --permission-prompt-tool stdio`
(`utils/clChatSession.py`). Lines of JSON, no terminal.
- In: `{"type":"user","message":{"role":"user","content":[{type:"text"|"image",...}]}}`. Control requests `{"type":"control_request","request_id","request":{"subtype":...}}`:
  `initialize` (answers with `commands`, `models`, `account`, `current_permission_mode`), `interrupt`, `set_permission_mode {mode}`, `set_model {model}`.
- Out: `system init` (only comes **with the first message**, not at start: which is why `initialize` is sent at once), `system status`, `stream_event`
  (message_start / content_block_start|delta|stop: text, thinking and tool-input deltas), `assistant` (a whole block each, same message id as its stream),
  `user` (tool results; `[Request interrupted by user]`), `control_request` `can_use_tool` (a permission request: answer with a `control_response`
  `{behavior: allow, updatedInput, updatedPermissions?}` or `{behavior: deny, message}`), `rate_limit_event`, `result`.
- `--permission-prompts host` alone does **not** produce permission requests (they are denied); `--permission-prompt-tool stdio` does.
- The CLI loads the project's CLAUDE.md like any session; the service runs it with the bridge's own `CLAUDE_CONFIG_DIR` (`data/claude_bridge_config`), a clean
  env (no `CLAUDE_CODE_*`), `--settings chat_settings.json` (a PreToolUse hook that blocks the standing "speak a summary" command, as the terminal bridge's)
  and `--append-system-prompt-file chat_prompt.txt` (the host reads answers aloud; keep them short and speakable).

## Pieces
| File | What |
|---|---|
| `src/utils/clChatSession.py` | the `claude` process: lines in / out, control requests, permission answers. No meaning, no MQTT. |
| `src/utils/clChatLimits.py` | the usage windows from the CLI's rate-limit event and the "hit your limit" error. Pure. |
| `src/utils/clChatHistory.py` | a conversation read back from the CLI's jsonl transcript into the same items. Pure. |
| `src/utils/clChatTranscript.py` | events -> items (`user`, `assistant`, `thinking`, `tool`, `permission`, `notice`) and the ops that change them (`upsert`, `status`, `reset`, `turn_end`). Pure. |
| `src/clClaudeChat.py` | the service: topics, one `Conversation` (process + transcript) per session, a 30 ms coalescing publisher, replay of every session on attach. Supervised as "Claude Chat" (`modules.json`). |
| `src/utils/clClaudeSpeech.py` | `speakable_text` / `speech_payload`, shared with the terminal bridge. |
| `web/js/markdown.js` | small safe Markdown (escape first; links http/https/mailto only). Pure. |
| `web/js/chat-model.js` | applying ops (to one session's store), slash matches, tool previews, permission-button labels, session helpers (`badgeOf`, `stepSession`, `afterClose`, `needsYou`). Pure. |
| `web/js/claude-chat.js`, `web/css/27-claude-chat.css` | the view. All sizes in the dashboard unit, so zoom and resize just work; `.cc-body` is an elastic region for the window's minimum size. |
| `web/js/claude.js` | the window: chat <-> shell switch, the state chip and the "needs you" pill in the title bar. |

## Topics
- `jarvis/claude/chat/in` JSON `{kind, sid?}` (`sid`: the session; without it the one last selected): `attach`, `send {text, images?}` (`/clear` and `/new` start that session over), `interrupt`,
  `permission {request_id, allow, always?}`, `set_mode {mode}`, `set_model {model}`, `set_speak {mode: "auto"|"all"}` (that tab's), and for sessions `new {nonce}`, `select`, `rename {title}`, `close`.
- `jarvis/claude/chat/out` `{ops:[...]}`; the ops of a session carry its `sid`: `reset {sid,items,status}` (a replay, on attach, one per session), `upsert {sid,item}`, `status {sid}`; global:
  `sessions {list:[{id,title}], selected?, created?, nonce?, closed?}` (the window selects `created` when the `nonce` is the one it asked with), `info {commands, models, account}`, `limits {limits}` (a session's `status` carries its `model`, `mode` and `speak`). In `NO_REPLAY` of `clWebUI.py`.
  A background session keeps streaming, its ops just land in its own store. **`select` is what a voice question follows**: it is answered in the selected session.
- `jarvis/claude/question` `{text}`: **voice** ("ask claude ..."): answered here, shown in the window as "by voice"; keys / control_key / cols payloads (the old Qt widget) are ignored.
- `jarvis/sys/speak`: at the end of every turn **a summary** is read aloud, never the answer: Claude is told (`CHAT_PROMPT`) to end each final answer with one line `[say] <one sentence, at most 20 words>`; the transcript hides that line (also while it streams, even a half-written `[sa`) and keeps it as `turn_end.say`; the service speaks only that (`summary_payload` in `utils/clClaudeSpeech.py`), or, if Claude forgot it, the start of its last message cut to 180 characters. A trailing "?" re-opens the mic. **A question asked by voice is always answered aloud** (a voice question answered in silence is no use); the Voice chip (per tab) decides only about typed messages: *auto* (default) leaves them silent, *all* reads them too. There is no "off": to silence everything, turn the speaker down.
- `jarvis/claude/chat/online` (retained, last will): while it is true the terminal bridge (`clClaudeBridge.py`) ignores voice questions, so nothing is asked twice; if the chat
  service is off, the terminal bridge answers as before.

## Behaviour worth knowing
- A session's process starts when something is sent in it (or when the window attaches, for the selected one); `initialize` (commands, models) is asked once, by the first process.
- A restart brings the tabs back (see Sessions); the history is rebuilt from the transcript because the CLI replays none in this mode.
- Permission mode starts at the CLI's own (`default`: it asks before edits); the chip cycles Ask / Auto-edit / Plan with Shift+Tab (never into bypass).
- Events and exits of an older session (after "/new") are ignored via a token, so a late exit is not shown as a crash.
- Links never navigate the dashboard: `claude-chat.js` calls `openExternal` (shell IPC `shell:open-external`, http/https only).
- The terminal bridge's PTY session still starts at boot (it is the fallback and the Qt widget's); not starting it while the chat is online is a to-do.

## Usage limits
The line under the composer is the **account's** usage, not a price: `78% of the 5h limit · resets in 2h 14m`, amber from 80 %, red `5h limit reached · resets in 3h` (or the weekly
limit) when the CLI says a window is blocked. Sources (`utils/clChatLimits.py`): the CLI's `rate_limit_event` (`unifiedWindows.five_hour|seven_day`: `utilization` 0-1, `resetsAt` epoch
seconds, `status` `allowed...` or not) and the error a turn ends with ("You've hit your 5-hour limit · resets 5:50am": window and next clock time are parsed). The service keeps the latest
word on each window, publishes `limits {limits}` (global, replayed on attach, saved in `claude_chat_sessions.json`), and `limitInfo` in `chat-model.js` **stops believing a window once its
`resetsAt` has passed** (it then says `5h limit reset` until the next message brings fresh numbers; re-checked every 30 s). The per-tab dollar figure is only the tooltip
(`total_cost_usd` is the process's *running* total, so the transcript adds only its growth, and a new process counts from zero): on a subscription it is the API-price equivalent, nothing charged.

## Zoom
The chat follows the dashboard's zoom and the window's own zoom like every window. The shell terminal (`>_`) has **its own zoom on top** (`zoom.js`
`getTerminal` / `setTerminal`, `TERMINAL_RANGE` 60-300 %, default 130 %, localStorage `jarvis.zoom.terminal.v1`, shared by every window): Ctrl + / - / 0 and
Ctrl+wheel act on it while the keyboard or the pointer is in a terminal (`.cl-term`) and on the whole UI everywhere else; `console.js` multiplies its text size
by it and refits on `jarvis-term-zoom`.

## Menus above the composer
The model list and the slash list are anchored to the composer's width, capped to the room above it (`--room`, set by `fitMenu`) and scroll inside the window.
The slash list follows what was typed (`slashQuery`); arrowing writes the highlighted command into the text bar as a preview and scrolls it into view; Enter / Tab
complete it, Escape puts back what was typed. All of the CLI's commands are reachable, not only the first few.

## Tests
`tests/test_clChatTranscript.py` (recorded events), `tests/test_clClaudeChat.py` (service with a fake session, the process wrapper with a fake process, voice),
`tests/test_webChat.py` (markdown and model under node, wiring). Live check: `JARVIS_SHELL_TEST=1 ... JARVIS_SHELL_EVAL=<js that clicks the Claude pill, types, waits>`
(a hidden window only paints after a wait: interact in `JARVIS_SHELL_EVAL`, then `JARVIS_SHELL_WAIT=3000` before the screenshot).

The whole dashboard is `user-select: none` (`02-base.css`); the conversation (`.cc-scroll`) opts back in so text can be selected and copied, with its buttons kept unselectable.
