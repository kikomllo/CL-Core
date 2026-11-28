// The Claude Code robot, drawn from rectangles so each part can move (the CSS in 27-claude-chat.css animates them by state):
// idle (blinks), think (looks around, dots above), work (arms and legs), ask (an arm up and a question mark: it needs you), talk (its eyes move with the words).
// The same shape as assets/icons/claude.svg, the dock's icon.

const SVG = '<svg class="rb rb-idle" viewBox="-1 -3 26 25" aria-hidden="true"><g class="body"><rect class="p" x="3" y="5" width="18" height="12.1"/>' +
  '<rect class="p armL" x="0" y="10.95" width="3" height="3.1"/><rect class="p armR" x="21" y="10.95" width="3" height="3.1"/>' +
  '<rect class="p legA" x="4.49" y="17" width="1.51" height="3"/><rect class="p legB" x="7.49" y="17" width="1.51" height="3"/>' +
  '<rect class="p legB" x="15" y="17" width="1.51" height="3"/><rect class="p legA" x="18" y="17" width="1.51" height="3"/>' +
  '<g class="eyes"><rect class="e" x="6" y="8.1" width="1.49" height="2.85"/><rect class="e" x="16.5" y="8.1" width="1.5" height="2.85"/></g></g>' +
  '<text class="q" x="19.5" y="3">?</text><rect class="d d1" x="8" y="1.4" width="1.7" height="1.7"/><rect class="d d2" x="11.2" y="1.4" width="1.7" height="1.7"/>' +
  '<rect class="d d3" x="14.4" y="1.4" width="1.7" height="1.7"/></svg>';

/** A robot `size` design px wide (the dashboard's unit), in `state`. */
export function robotEl(size = 24, state = "idle") {
  const el = document.createElement("span");
  el.className = "rbw";
  el.style.cssText = `width:calc(${size} * var(--u));height:calc(${size} * var(--u))`;
  el.innerHTML = SVG;
  setRobot(el, state);
  return el;
}
export function setRobot(el, state) {
  const svg = el.firstChild;
  if (svg && svg.getAttribute("data-s") !== state) { svg.setAttribute("class", `rb rb-${state}`); svg.setAttribute("data-s", state); }
}
