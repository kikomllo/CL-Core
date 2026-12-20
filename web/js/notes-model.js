// What a note card in the Notes window shows (pure, so it can be tested under node).
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const pad = (n) => String(n).padStart(2, "0");
const dayStart = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();

/** "Today 14:05", "Yesterday", "12 Dec" (+ the year when it is not this one); "" for a missing or unreadable time. */
export function whenLabel(iso, now = new Date()) {
  const d = new Date(iso);
  if (!iso || Number.isNaN(d.getTime())) return "";
  const days = Math.round((dayStart(now) - dayStart(d)) / 86400000);
  if (days === 0) return `Today ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  if (days === 1) return "Yesterday";
  return `${d.getDate()} ${MONTHS[d.getMonth()]}${d.getFullYear() === now.getFullYear() ? "" : " " + d.getFullYear()}`;
}

/** `{title, untitled, preview, words, when}`: the preview is the text with its blank lines and line breaks squeezed to single spaces, cut to 160 characters. */
export function noteCard(n, now = new Date()) {
  const text = String((n && n.text) || "");
  const flat = text.replace(/\s+/g, " ").trim();
  const title = String((n && n.title) || "").trim();
  return {
    title: title || "New note", untitled: !title,
    preview: flat.length > 160 ? flat.slice(0, 160).trimEnd() + "…" : flat,
    words: flat ? flat.split(" ").length : 0,
    when: whenLabel(n && n.time_created, now),
  };
}
