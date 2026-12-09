// Safe Markdown Renderer & Assistant Prose Cleaner

export function esc(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

export function cleanAssistantProse(text, hasCard) {
  let lines = String(text || "").split("\n");
  if (hasCard) {
    lines = lines.filter((l) => !l.trim().startsWith("|"));
  }
  let joined = lines.join("\n");
  if (hasCard) {
    joined = joined
      .replace(/（注：部分或全部结果来自 mock 实现[^）]*）/g, "")
      .replace(/评估编号\s+[0-9a-zA-Z-]+。[^\n]*/g, "");
  }
  return joined.trim();
}

export function renderMarkdown(text) {
  const inline = (s) =>
    esc(s)
      .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(
        // 报告路径：macOS 是 /…/reports/x.pdf，Windows 是 C:\…\reports\x.pdf
        /((?:[A-Za-z]:)?[\\/][^\s，。）)]*[\\/]reports[\\/][^\s，。）)]+\.(?:pdf|docx|html|md|csv))/gi,
        (p) => `<a href="/api/download?path=${encodeURIComponent(p)}" target="_blank">${esc(p.split(/[\\/]/).pop())}</a>`
      );

  const lines = String(text || "").split("\n");
  let html = "";
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (line.trim().startsWith("```")) {
      i++;
      const code = [];
      while (i < lines.length && !lines[i].trim().startsWith("```")) code.push(lines[i++]);
      i++;
      html += `<pre><code>${esc(code.join("\n"))}</code></pre>`;
      continue;
    }
    if (line.trim().startsWith("|")) {
      const rows = [];
      while (i < lines.length && lines[i].trim().startsWith("|")) rows.push(lines[i++]);
      const cells = (r) =>
        r
          .trim()
          .replace(/^\||\|$/g, "")
          .split("|")
          .map((c) => c.trim());
      const body = rows.filter((r) => !/^\s*\|?\s*:?-{2,}/.test(r));
      html +=
        "<table>" +
        body
          .map(
            (r, k) =>
              "<tr>" +
              cells(r)
                .map((c) => (k === 0 ? `<th>${inline(c)}</th>` : `<td>${inline(c)}</td>`))
                .join("") +
              "</tr>"
          )
          .join("") +
        "</table>";
      continue;
    }
    if (/^#{1,4}\s/.test(line)) {
      html += `<h4>${inline(line.replace(/^#+\s/, ""))}</h4>`;
    } else if (/^\s*[-*]\s/.test(line)) {
      html += "<ul>";
      while (i < lines.length && /^\s*[-*]\s/.test(lines[i])) {
        html += `<li>${inline(lines[i++].replace(/^\s*[-*]\s/, ""))}</li>`;
      }
      html += "</ul>";
      continue;
    } else if (/^\s*\d+\.\s/.test(line)) {
      html += "<ol>";
      while (i < lines.length && /^\s*\d+\.\s/.test(lines[i])) {
        html += `<li>${inline(lines[i++].replace(/^\s*\d+\.\s/, ""))}</li>`;
      }
      html += "</ol>";
      continue;
    } else if (line.startsWith(">")) {
      html += `<blockquote>${inline(line.replace(/^>\s?/, ""))}</blockquote>`;
    } else if (line.trim()) {
      html += `<p>${inline(line)}</p>`;
    }
    i++;
  }
  return html;
}
