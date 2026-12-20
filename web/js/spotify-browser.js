// The Spotify Browser window: find one of your playlists (instant filter) or anything on Spotify, look inside a playlist you own, play it or queue a song.
// It only talks MQTT: it asks the Spotify service (spotify.control actions) and draws the answers on jarvis/sys/spotify_library | spotify_search | spotify_playlist.
// Plan: docs/spotify_frontend_plan.md; the service side: docs/spotify_backend_plan.md; the logic worth testing is in spotify-model.js.
import { bridge } from "./bridge.js";
import { h, icon, loadUiState, saveUiState } from "./ui.js";
import { savedChoice } from "./session-model.js";
import * as M from "./spotify-model.js";

const ctl = (payload) => bridge.act("spotify.control", payload);       // the payloads are made (silent) by the model
const DEBOUNCE_MS = 350;       // after the last keystroke, before Spotify is asked
const SILENT_MS = 8000;        // the service did not answer the library request (the first call after a start took 4.6 s when measured)
const TOAST_MS = 2600;

export const spotifyWindow = {
  id: "widget_spotify_browser", title: "Spotify Browser", w: 520, h: 620,
  build(body) {
    const state = M.createState(savedChoice(loadUiState(), "spotify.tab", ["mine", "spotify"], "mine"));
    let mediaTitle = "", playingKey = null, lastActAt = 0, lastMoveAt = 0, alive = true, rowEls = [];
    let searchTimer, silentTimer, toastTimer;

    // ----- frame -----
    const input = h("input", { class: "sb-input", type: "text", spellcheck: "false", autocomplete: "off", "aria-label": "Search" });
    const clear = h("button", { class: "bare", type: "button", hidden: true, title: "Clear", "aria-label": "Clear search" }, icon("close.svg", { size: 11 }));
    const search = h("label", { class: "sb-search" }, icon("search.svg", { size: 15 }), input, clear);
    const tabMine = h("button", { class: "tab-pill", type: "button" }, "My playlists"), tabSpotify = h("button", { class: "tab-pill", type: "button" }, "Search Spotify");
    const refresh = h("button", { class: "round xs", type: "button", title: "Refresh from Spotify", "aria-label": "Refresh your playlists from Spotify" }, icon("refresh.svg", { size: 11 }));
    const bar = h("div", { class: "sb-bar" }, h("div", { class: "tabs-pill fixed" }, tabMine, tabSpotify), h("span", { class: "sb-grow" }), refresh);
    const openHead = h("div", { class: "sb-open", hidden: true });
    const cap = h("div", { class: "sb-cap" });
    const scroll = h("div", { class: "sb-scroll" });
    const toast = h("div", { class: "sb-toast", role: "status", hidden: true });
    const root = h("div", { class: "sb" }, search, bar, openHead, cap, scroll, toast);
    body.append(root);

    // ----- small pieces -----
    function say(text, error = false) {
      toast.textContent = text; toast.classList.toggle("error", error); toast.hidden = false;
      clearTimeout(toastTimer); toastTimer = setTimeout(() => { toast.hidden = true; }, TOAST_MS);
    }
    function cover(url, extra = "") {
      const el = h("span", { class: `sb-cover ${extra}`.trim() }, icon("note.svg", { size: extra.includes("big") ? 22 : 18 }));
      if (url) {
        const img = h("img", { src: url, alt: "", loading: "lazy", decoding: "async" });
        img.onerror = () => img.remove();                  // the placeholder stays
        el.append(img);
      }
      return el;
    }
    const roundBtn = (name, label, cls, onclick, size = 12) => h("button", { class: `round ${cls}`.trim(), type: "button", title: label, "aria-label": label, onclick }, icon(name, { size }));

    // ----- actions -----
    function askLibrary(force = false) {
      ctl(M.libraryPayload(force));
      clearTimeout(silentTimer);
      silentTimer = setTimeout(() => { if (alive && M.libraryTimedOut(state)) render(); }, SILENT_MS);
    }
    function runSearch() {
      clearTimeout(searchTimer);
      const a = M.beginSearch(state, state.q, 0);
      if (a) ctl({ action: "search", ...a, silent: true });
      render();
    }
    function moreSearch() {
      const a = M.beginSearch(state, state.search.query, state.search.offset + M.PAGE);
      if (a) ctl({ action: "search", ...a, silent: true });
      render();
    }
    function openPlaylist(row) {
      const a = M.beginSongs(state, row, 0);
      if (a) ctl({ action: "playlist_tracks", ...a, silent: true });
      render(); scroll.scrollTop = 0;
    }
    function moreSongs() {
      const a = M.beginSongs(state, state.open, state.songs.nextOffset);
      if (a) ctl({ action: "playlist_tracks", ...a, silent: true });
      render();
    }
    function move(row, dir) {
      const p = M.movePayload(state, row.index, dir); if (!p) return;
      lastActAt = Date.now(); lastMoveAt = lastActAt; ctl(p); M.applyMove(state, row.index, dir); render();
    }
    function back() { M.closePlaylist(state); render(); }
    function setTab(tab) {
      if (state.tab === tab) return;
      state.tab = tab; saveUiState("spotify.tab", tab);
      if (tab === "spotify" && M.queryReady(state.q) && state.search.query !== state.q.trim()) runSearch();
      else render();
      input.focus();
    }
    function play(row) {
      lastActAt = Date.now(); ctl(M.playPayload(row, state.open));
      playingKey = row.kind === "playlist" ? row.key : (state.open ? state.open.key : playingKey);
      say(M.startedText(row)); markPlaying();
    }
    function queue(row) {
      const p = M.queuePayload(row); if (!p) return;
      lastActAt = Date.now(); ctl(p); say(M.queuedText(row));
    }
    function shuffle(pl) {
      lastActAt = Date.now(); M.shufflePayloads(pl).forEach(ctl);
      playingKey = pl.key; say(`Shuffling “${pl.title}”`); markPlaying();
    }

    // ----- drawing -----
    function stateEl(e) {
      const glyph = { locked: "lock.svg", hint: "search.svg", error: "refresh.svg" }[e.kind];
      return h("div", { class: `sb-state ${e.kind}` },
        glyph ? h("span", { class: "glyph" }, icon(glyph, { size: 20 })) : null,
        h("b", {}, e.title), e.sub ? h("span", {}, e.sub) : null,
        e.retry ? h("button", { class: "btn", type: "button", onclick: retry }, "Try again") : null);
    }
    function retry() {
      if (state.open) openPlaylist(state.open);
      else if (state.tab === "mine") { state.library.error = null; askLibrary(true); render(); }
      else runSearch();
    }
    function rowEl(row) {
      if (row.kind === "head") return h("div", { class: "sb-head" }, row.title);
      // A playlist row opens the playlist (its songs); only its cover and the play button start it. A song or a track starts on a click anywhere on it.
      const isPlaylist = row.kind === "playlist";
      const text = h("span", { class: "sb-text" }, h("span", { class: "sb-title" }, row.title), h("span", { class: "sb-sub" }, row.sub));
      const lead = row.kind === "track" ? h("span", { class: "sb-num" }, String(row.num)) : cover(row.image, row.kind === "song" ? "song" : "");
      const main = isPlaylist
        ? h("button", { class: "sb-main", type: "button", "aria-label": `Open ${row.title}`, onclick: () => openPlaylist(row) }, text)
        : h("button", { class: "sb-main", type: "button", "aria-label": `Play ${row.title}`, onclick: () => play(row) }, lead, text);
      const coverBtn = isPlaylist ? h("button", { class: "sb-cover-btn", type: "button", title: "Play", "aria-label": `Play ${row.title}`, onclick: () => play(row) }, lead) : null;
      const acts = h("div", { class: "sb-acts" });
      const el = h("div", { class: "sb-row" }, coverBtn, main, h("span", { class: "sb-eq", title: "Now playing" }, h("i"), h("i"), h("i")),
        row.meta ? h("span", { class: "sb-meta" }, row.meta) : null, acts);
      // a list can be 200 playlists: the buttons (and their icons) are made when a row is first pointed at or focused, not all at once
      const fill = () => acts.append(...[        // append() would write a null as the text "null": only the buttons that apply
        roundBtn("play.svg", "Play", "play", () => play(row)),
        row.canQueue && roundBtn("add.svg", "Add to queue", "", () => queue(row), 13),
        row.kind === "track" && M.canMove(state, row.index, -1) && roundBtn("chevron_up.svg", "Move up in the playlist", "mv", () => move(row, -1), 14),
        row.kind === "track" && M.canMove(state, row.index, 1) && roundBtn("chevron_down.svg", "Move down in the playlist", "mv", () => move(row, 1), 14),
        row.canOpen && roundBtn("chevron_right.svg", "Open playlist", "", () => openPlaylist(row), 14),
        row.locked && roundBtn("lock.svg", "Spotify doesn't share this playlist's songs", "locked", () => openPlaylist(row))].filter(Boolean));
      el.addEventListener("pointerenter", fill, { once: true }); el.addEventListener("focusin", () => { if (!acts.firstChild) fill(); }, { once: true });
      el._row = row; rowEls.push({ row, el });
      return el;
    }
    function markPlaying() { for (const { row, el } of rowEls) el.classList.toggle("on", M.isPlayingRow(row, mediaTitle, playingKey)); }

    function renderOpen() {
      const pl = state.open;
      const text = h("span", { class: "sb-text" }, h("span", { class: "sb-title" }, pl.title), h("span", { class: "sb-sub" }, pl.sub));
      openHead.replaceChildren(roundBtn("chevron_left.svg", "Back to playlists", "", back, 14), cover(pl.image, "big"), text,
        h("button", { class: "sb-btn-play", type: "button", "aria-label": "Play playlist", onclick: () => play(pl) }, icon("play.svg", { size: 11 }), "Play"),
        roundBtn("shuffle.svg", "Shuffle play", "", () => shuffle(pl), 14));
    }
    function renderList() {
      rowEls = [];
      const rows = state.open ? M.songRows(state) : M.listRows(state);
      const empty = M.emptyState(state);
      const nodes = empty && !rows.length ? [stateEl(empty)] : rows.map(rowEl);
      if (!empty || rows.length) {
        const more = state.open ? state.songs.hasMore && !state.songs.loading : state.tab === "spotify" && state.search.hasMore && !state.search.loading;
        if (more) nodes.push(h("button", { class: "btn sb-more", type: "button", onclick: state.open ? moreSongs : moreSearch }, "Show more"));
        if (empty && empty.kind === "error") nodes.push(stateEl(empty));
      }
      scroll.classList.toggle("busy", !state.open && state.tab === "spotify" && state.search.loading && rows.length > 0);
      scroll.replaceChildren(...nodes);
      markPlaying();
    }
    function render() {
      const drill = !!state.open;
      search.hidden = bar.hidden = drill; openHead.hidden = !drill;
      tabMine.setAttribute("aria-pressed", String(state.tab === "mine")); tabSpotify.setAttribute("aria-pressed", String(state.tab === "spotify"));
      refresh.style.visibility = state.tab === "mine" ? "" : "hidden"; refresh.tabIndex = state.tab === "mine" ? 0 : -1;      // hidden, not removed: it keeps its room so the minimum width is the same on both tabs
      input.placeholder = state.tab === "mine" ? "Filter your playlists" : "Search songs and playlists on Spotify";
      if (input.value !== state.q) input.value = state.q;
      clear.hidden = !state.q;
      cap.textContent = M.captionFor(state);
      if (drill) renderOpen();
      renderList();
    }

    // ----- input -----
    input.addEventListener("input", () => {
      state.q = input.value;
      if (state.tab === "spotify") { clearTimeout(searchTimer); searchTimer = setTimeout(runSearch, DEBOUNCE_MS); if (!M.queryReady(state.q)) runSearch(); }
      render();
    });
    clear.onclick = () => { state.q = ""; if (state.tab === "spotify") runSearch(); else render(); input.focus(); };
    tabMine.onclick = () => setTab("mine"); tabSpotify.onclick = () => setTab("spotify");
    refresh.onclick = () => { say("Refreshing from Spotify…"); askLibrary(true); };
    root.addEventListener("keydown", (e) => {
      const mains = () => [...scroll.querySelectorAll(".sb-main")];
      if (e.key === "Escape") {
        if (state.open) { e.preventDefault(); back(); }
        else if (state.q) { e.preventDefault(); input.value = ""; input.dispatchEvent(new Event("input")); }
      } else if (e.key === "Enter" && e.target === input && state.tab === "spotify") {
        e.preventDefault(); runSearch();
      } else if (e.key === "Enter" && e.shiftKey && e.target.closest) {            // Shift+Enter on a song: add it to the queue
        const row = e.target.closest(".sb-row")?._row;
        if (row && row.canQueue) { e.preventDefault(); queue(row); }
      } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        const list = mains(), i = list.indexOf(document.activeElement), next = e.key === "ArrowDown" ? i + 1 : i - 1;
        if (!list.length) return;
        e.preventDefault();
        if (next < 0) input.focus(); else if (next < list.length) list[next].focus();
      }
    });

    // ----- what the service says -----
    const offLib = bridge.on("jarvis/sys/spotify_library", (d) => { clearTimeout(silentTimer); if (M.applyLibrary(state, d)) render(); });
    const offSearch = bridge.on("jarvis/sys/spotify_search", (d) => { if (M.applySearch(state, d)) render(); });
    const offSongs = bridge.on("jarvis/sys/spotify_playlist", (d) => { if (M.applySongs(state, d)) render(); });
    const offMedia = bridge.on("jarvis/sys/media_status", (d) => { const t = (d && d.title) || ""; if (t !== mediaTitle) { mediaTitle = t; markPlaying(); } });
    const offFeedback = bridge.on("jarvis/feedback", (d) => {            // the window is silent: what went wrong is said here (only right after something was asked)
      if (!d || d.device !== "spotify" || d.status !== "error" || Date.now() - lastActAt > 6000) return;
      say(d.message || "Spotify could not do that.", true);
      if (lastMoveAt && Date.now() - lastMoveAt < 6000 && state.open) { lastMoveAt = 0; const a = M.beginSongs(state, state.open, 0); if (a) ctl({ action: "playlist_tracks", ...a, silent: true }); render(); }      // a refused move: show the playlist as it really is
    });

    render();
    askLibrary(false);
    requestAnimationFrame(() => { if (alive) input.focus(); });
    return {
      onClose() {
        alive = false; [searchTimer, silentTimer, toastTimer].forEach(clearTimeout);
        [offLib, offSearch, offSongs, offMedia, offFeedback].forEach((f) => f());
      },
    };
  },
};
