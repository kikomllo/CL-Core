// Tells the presence monitor the user is at this PC: a real key press or click in the dashboard, at most once per 5 s
// (the old Qt dashboard did the same). The monitor uses it to learn the in-room signal level (docs/context/monitor.md).
export const MIN_GAP_MS = 5000;

export function shouldReport(last, now, gap = MIN_GAP_MS) {
  return last === null || now - last >= gap;
}

export function startActivity(bridge, now = () => Date.now()) {
  let last = null;
  const report = (ev) => {
    if (!ev.isTrusted) return;                                   // a script's synthetic event is not the user
    const t = now();
    if (!shouldReport(last, t)) return;
    last = t;
    bridge.pub("jarvis/sys/user_activity", { source: "ui", ts: t / 1000 });
  };
  addEventListener("keydown", report, true);
  addEventListener("pointerdown", report, true);
}
