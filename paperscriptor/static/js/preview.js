// All file content is rendered as text or embedded images. Keep it separate from the editable buffer.
window.PSPreview = (() => {
  function element(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }

  function table(rows, numbered) {
    const wrap = element("div", "file-grid");
    wrap.tabIndex = 0;
    const grid = element("table");
    const head = grid.createTHead(), body = grid.createTBody();
    rows.forEach((cells, i) => {
      const row = (i === 0 ? head : body).insertRow();
      if (numbered) row.append(element("th", "file-row-num", i + 1));
      for (const cell of cells) row.append(element(i ? "td" : "th", "", cell));
    });
    wrap.append(grid);
    return wrap;
  }

  // Preserve number literals, duplicate keys and escapes. Re-serializing parsed JSON can round large IDs.
  function json(text) {
    const source = text.replace(/^\uFEFF/, "");
    try { JSON.parse(source); }
    catch { return { kind: "text", text, notice: "Invalid JSON. Switch to Source to edit." }; }
    const tokens = /"(?:\\.|[^"\\])*"|\{\s*\}|\[\s*\]|[{}\[\],:]|[^\s{}\[\],:"]+/g;
    let depth = 0, out = "", last = "";
    for (const [token] of source.matchAll(tokens)) {
      if (token === "}" || token === "]") depth--;
      if (last === "{" || last === "[" || last === "," || token === "}" || token === "]") out += "\n" + "  ".repeat(depth);
      out += token === ":" ? ": " : token;
      if (token === "{" || token === "[") depth++;
      if (depth > 100 || out.length > 4_000_000) {
        return { kind: "text", text, notice: "Showing original JSON because the formatted view is too large." };
      }
      last = token;
    }
    return { kind: "text", text: out, notice: "Formatted JSON" };
  }

  function render(viewer, data, onSheet) {
    const panel = element("div", "file-preview");
    const top = element("div", "file-preview-bar");
    if (data.sheets) {
      const select = element("select");
      select.setAttribute("aria-label", "Worksheet");
      data.sheets.forEach((name, i) => select.add(new Option(name, i, false, i === data.sheet)));
      select.addEventListener("change", () => onSheet(Number(select.value)));
      top.append(select);
    }
    if (data.kind === "table") {
      const rows = data.rows, width = rows.reduce((n, row) => Math.max(n, row.length), 0);
      top.append(element("span", "", rows.length + " rows · " + width + " columns"));
      panel.append(rows.length ? table(rows, true) : element("p", "file-empty", "This table is empty."));
    } else if (data.kind === "document") {
      const doc = element("article", "file-document");
      for (const block of data.blocks) {
        if (block.kind === "table") doc.append(table(block.rows, false));
        else if (block.kind === "image") {
          const img = element("img");
          img.src = block.src; img.alt = "Embedded image"; img.loading = "lazy"; doc.append(img);
        } else {
          const tag = block.kind === "title" ? "h1" : block.kind === "heading" ? "h2" : "p";
          doc.append(element(tag, "file-" + block.kind, block.text));
        }
      }
      if (!doc.childElementCount) doc.append(element("p", "file-empty", "No readable content found."));
      panel.append(doc);
    } else {
      panel.append(element("pre", "file-plain", data.text));
    }
    if (data.notice) top.append(element("span", "", data.notice));
    else top.append(element("span", "", data.sheets || data.kind !== "table" ? "Read-only preview" : "Table preview"));
    if (data.truncated) top.append(element("span", "file-clipped", "Partial preview · Download for the full file"));
    panel.prepend(top);
    viewer.replaceChildren(panel);
  }

  return { json, render };
})();
