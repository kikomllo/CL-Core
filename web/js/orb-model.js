// The orb's rules for the desktop shell's overlay window (tests/test_webOrb.py runs this under node). The overlay is a small click-through box
// that holds only the orb, so: it shows nothing at rest (the Qt overlay's orb fades out and shrinks when idle), the bloom must end inside
// the box (a glow that reaches the window's edge is cut off there and shows the rectangle), and the shell hides the window while nothing shows.

export const BLOOM_RADIUS = 170;

/** What an idle orb looks like: a dim orb on the dashboard, nothing in the overlay (opacity 0, shrunk to half). */
export const restingLook = (overlay) => (overlay ? { op: 0, scale: 0.5 } : { op: 0.8, scale: 0.8 });

/** The bloom's radius in px, `scale` being the orb's current scale. In the overlay it is held so it still fits the window at full scale:
 *  the bloom fades to exactly zero at its rim, so a smaller one has no visible edge. */
export function bloomRadius(u, W, H, scale, overlay) {
  const r = BLOOM_RADIUS * u;
  return overlay ? Math.min(r, Math.min(W, H) / 2 / Math.max(scale, 1)) : r;
}

/** The Ultron head is 300 design px across: in the overlay it is kept inside the window's width. */
export const headUnit = (u, W, overlay) => (overlay ? Math.min(u, (W * 0.8) / 300) : u);

export const IDLE_FPS = 30;

/** Whether the orb has stopped changing its look: IDLE and opacity, scale and wave height all at their targets. */
export const orbSettled = (o) => o.state === "IDLE" && Math.abs(o.opacity - o.tOpacity) < 0.01
  && Math.abs(o.scale - o.tScale) < 0.01 && Math.abs(o.amp - o.tAmp) < 0.5;

/** The shortest gap between two frames in ms: 0 (every display frame) while the orb is changing, `1000 / IDLE_FPS` once it has settled.
 *  The old 8 Hz rest made the deflation end in visible steps (the rings and waves keep turning at rest), so the rest rate is a smooth 30. */
export const frameGap = (o, away = false) => (orbSettled(o) ? 1000 / (away ? AWAY_FPS : IDLE_FPS) : 0);

/** While nobody has touched the keyboard or mouse for a couple of minutes (the shell says so: `away`) a settled orb has no one to look at it.
 *  A dashboard on a second monitor is never covered, so the browser's own "hidden windows do not draw" saving never applies to it. */
export const AWAY_FPS = 8;

/** Whether the overlay window has anything to show: the orb is visible or on its way up. When false the shell hides the window. */
export const overlayVisible = (opacity, targetOpacity) => targetOpacity > 0 || opacity > 0.01;
