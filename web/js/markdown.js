// A small, safe Markdown renderer for the Claude chat (pure: tests/test_webChat.py runs it under node). Everything is escaped first and only the
// tags made here exist, so what Claude writes can never inject markup. Covers what an assistant writes: paragraphs, headings, bold / italic /
// strikethrough, inline code, fenced code blocks (with a copy button), bullet and numbered lists (nested by indentation), quotes, rules, tables and
// links (http, https and mailto only). Not a full CommonMark: no HTML, no footnotes, no reference links.

const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
export const escapeHtml = (s) => String(s).replace(/[&<>"']/g, (c) => ESC[c]);

const SAFE_URL = /^(https?:\/\/|mailto:)/i;
const safeHref = (url) => (SAFE_URL.test(url) ? escapeHtml(url) : null);

/** Inline markup of one already-extracted run of text: code, links, bold, italic, strikethrough, bare URLs. */
export function inline(text) {
  const stash = [];
  const keep = (html) => `\u0000${stash.push(html) - 1}\u0000`;
  let s = String(text);
  s = s.replace(/`([^`\n]+)`/g, (_, code) => keep(`<code>${escapeHtml(code)}</code>`));
  s = s.replace(/\[([^\]\n]+)\]\(([^)\s]+)\)/g, (m, label, url) => {
    const href = safeHref(url);
    return href ? keep(`<a href="${href}" data-ext="1">${inline(label)}</a>`) : m;
  });
  s = escapeHtml(s);
  s = s.replace(/(^|[\s(])(https?:\/\/[^\s<)]+[^\s<).,;:!?])/g, (_, lead, url) => `${lead}${keep(`<a href="${url}" data-ext="1">${url}</a>`)}`);
  s = s.replace(/\*\*([^*\n]+?)\*\*/g, "<strong>$1</strong>").replace(/(^|[^\w])__([^_\n]+?)__(?!\w)/g, "$1<strong>$2</strong>");
  s = s.replace(/(^|[^*\w])\*([^*\s][^*\n]*?)\*(?![*\w])/g, "$1<em>$2</em>").replace(/(^|[^\w])_([^_\s][^_\n]*?)_(?![\w])/g, "$1<em>$2</em>");
  s = s.replace(/~~([^~\n]+?)~~/g, "<del>$1</del>");
  return s.replace(/\u0000(\d+)\u0000/g, (_, i) => stash[+i]);
}

const BULLET = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;
const isTableSep = (l) => /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(l) && l.includes("-");
const cells = (l) => l.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());

function renderList(lines, start) {
  // a list is a run of bullet lines (and their indented continuations); the nesting follows the indentation
  const out = [];
  const stack = [];                                     // { indent, ordered }
  let i = start;
  for (; i < lines.length; i++) {
    const m = BULLET.exec(lines[i]);
    if (!m) { if (lines[i].trim() === "" || !/^\s+\S/.test(lines[i])) break; out.push(`<br>${inline(lines[i].trim())}`); continue; }
    const indent = m[1].replace(/\t/g, "    ").length, ordered = /\d/.test(m[2]);
    while (stack.length && indent < stack[stack.length - 1].indent) { out.push("</li>", `</${stack.pop().ordered ? "ol" : "ul"}>`); }
    if (stack.length && indent === stack[stack.length - 1].indent) out.push("</li>");
    else if (!stack.length || indent > stack[stack.length - 1].indent) { stack.push({ indent, ordered }); out.push(ordered ? "<ol>" : "<ul>"); }
    out.push(`<li>${inline(m[3])}`);
  }
  while (stack.length) out.push("</li>", `</${stack.pop().ordered ? "ol" : "ul"}>`);
  return { html: out.join(""), next: i };
}

/** The Markdown of one message as HTML. */
export function renderMarkdown(src) {
  const lines = String(src ?? "").replace(/\r\n?/g, "\n").split("\n");
  const html = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const fence = /^\s*(```+|~~~+)\s*([\w+#.-]*)\s*$/.exec(line);
    if (fence) {                                        // a fenced block runs to its closing fence, or to the end while it is still streaming
      const body = [];
      for (i++; i < lines.length && !new RegExp(`^\\s*${fence[1][0]}{${fence[1].length},}\\s*$`).test(lines[i]); i++) body.push(lines[i]);
      i++;
      const code = body.join("\n");
      html.push(`<div class="md-code"><div class="md-code-head"><span>${escapeHtml(fence[2] || "text")}</span><button type="button" class="md-copy" data-copy="1">Copy</button></div><pre><code>${escapeHtml(code)}</code></pre></div>`);
      continue;
    }
    if (line.trim() === "") { i++; continue; }
    const heading = /^(#{1,6})\s+(.*?)\s*#*\s*$/.exec(line);
    if (heading) { const n = Math.min(heading[1].length + 1, 6); html.push(`<h${n}>${inline(heading[2])}</h${n}>`); i++; continue; }
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) { html.push("<hr>"); i++; continue; }
    if (/^\s*>/.test(line)) {
      const quote = [];
      for (; i < lines.length && /^\s*>/.test(lines[i]); i++) quote.push(lines[i].replace(/^\s*>\s?/, ""));
      html.push(`<blockquote>${renderMarkdown(quote.join("\n"))}</blockquote>`);
      continue;
    }
    if (line.includes("|") && i + 1 < lines.length && isTableSep(lines[i + 1])) {
      const head = cells(line), rows = [];
      for (i += 2; i < lines.length && lines[i].includes("|") && lines[i].trim() !== ""; i++) rows.push(cells(lines[i]));
      html.push(`<div class="md-table"><table><thead><tr>${head.map((c) => `<th>${inline(c)}</th>`).join("")}</tr></thead><tbody>${rows.map((r) => `<tr>${r.map((c) => `<td>${inline(c)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`);
      continue;
    }
    if (BULLET.test(line)) { const list = renderList(lines, i); html.push(list.html); i = list.next; continue; }
    const para = [];
    for (; i < lines.length && lines[i].trim() !== "" && !/^\s*(```|~~~|#{1,6}\s|>)/.test(lines[i]) && !BULLET.test(lines[i]); i++) para.push(inline(lines[i]));
    if (!para.length) { para.push(inline(line)); i++; }       // a line that looks like a fence or a heading but is not one: plain text, and always moves on
    html.push(`<p>${para.join("<br>")}</p>`);
  }
  return html.join("");
}
