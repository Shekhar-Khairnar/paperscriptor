/* Visual mode, live AI edits and in-document review for the CodeMirror 5 source editor.

   Visual mode shows the same .tex file as a readable paper: commands are hidden, headings and emphasis are styled,
   citations and references become chips, math is typeset (KaTeX), figures and tables are previewed. Typing still
   edits the LaTeX itself, so nothing can drift out of sync. Click a figure, table, equation or the preamble to edit
   its source; it folds back when the cursor leaves it. */
(() => {
  "use strict";
  const KATEX = "https://cdnjs.cloudflare.com/ajax/libs/KaTeX/0.16.9/";
  const reducedMotion = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  function el(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }

  // index of the "}" that closes the "{" at text[i], or -1
  function closeBrace(text, i) {
    let depth = 0;
    for (let k = i; k < text.length; k++) {
      const ch = text[k];
      if (ch === "\\") { k++; continue; }
      if (ch === "{") depth++;
      else if (ch === "}" && --depth === 0) return k;
    }
    return -1;
  }

  // a LaTeX snippet as readable text (captions, table cells, tooltips)
  function plain(tex) {
    return tex.replace(/(?<!\\)%.*$/gm, "")
      .replace(/\\(?:label|cite[a-zA-Z]*)\*?(?:\[[^\]]*\])*\{[^{}]*\}/g, "")
      .replace(/\\(?:[cC]ref|ref|autoref|eqref)\{([^{}]*)\}/g, "$1")
      .replace(/\\([%&_#$])/g, "$1").replace(/\\,/g, " ").replace(/\\[;: ]/g, " ").replace(/\\[!@]/g, "")
      .replace(/---/g, "—").replace(/--/g, "–").replace(/``/g, "“").replace(/''/g, "”").replace(/~/g, " ")
      .replace(/\$([^$]*)\$/g, "$1")
      .replace(/\\[a-zA-Z]+\*?/g, "").replace(/[{}]/g, "").replace(/\s+/g, " ").trim();
  }

  // only the symbol escapes, so commands and citations stay visible (live edits, review boxes)
  function readable(tex) {
    return tex.replace(/\\([%&_#$])/g, "$1").replace(/\\,/g, " ").replace(/\\[;: ]/g, " ").replace(/\\[!@]/g, "")
      .replace(/---/g, "—").replace(/--/g, "–").replace(/~/g, " ");
  }

  // ---- KaTeX, loaded the first time Visual mode is used ----
  let katexState = "none";
  const katexWaiting = [];
  function loadKatex(done) {
    if (window.katex) { done(); return; }
    katexWaiting.push(done);
    if (katexState !== "none") return;
    katexState = "loading";
    const css = el("link"); css.rel = "stylesheet"; css.href = KATEX + "katex.min.css"; document.head.appendChild(css);
    const s = el("script"); s.src = KATEX + "katex.min.js"; s.defer = true;
    s.onload = () => { katexState = "ready"; katexWaiting.splice(0).forEach(f => f()); };
    s.onerror = () => { katexState = "failed"; };
    document.head.appendChild(s);
  }
  function mathEl(src, display) {
    const box = el(display ? "div" : "span", display ? "v-math-block" : "v-math");
    src = src.replace(/\\label\{[^{}]*\}|\\nonumber|\\notag/g, "");
    if (window.katex) {
      try { window.katex.render(src, box, { displayMode: display, throwOnError: false, output: "html" }); return box; } catch (e) { /* shown as text */ }
    }
    box.textContent = src.trim();
    box.classList.add("v-math-raw");
    return box;
  }

  const REF_NAMES = { fig: "Figure", tab: "Table", sec: "Section", eq: "Eq.", app: "Appendix", alg: "Algorithm", ch: "Chapter" };
  const HEADINGS = { section: "v-h1", subsection: "v-h2", subsubsection: "v-h3", paragraph: "v-h4", title: "v-title" };
  const INLINE = { textbf: "v-b", textit: "v-i", emph: "v-i", underline: "v-u", texttt: "v-tt", footnote: "v-fn" };
  const SYMBOLS = { "\\%": "%", "\\&": "&", "\\_": "_", "\\#": "#", "\\$": "$", "~": " ", "---": "—", "--": "–",
                    "``": "“", "''": "”", "\\item": "•", "\\ldots": "…", "\\dots": "…",
                    "\\,": " ", "\\;": " ", "\\:": " ", "\\ ": " " };

  window.PSVisual = function (cm, hooks) {
    let on = false, timer = 0, info = { labels: {}, bib: {} }, revealed = null;
    let marks = [], lineClasses = [], exclude = [];
    const P = (i) => cm.posFromIndex(i);

    function clearDecor() {
      marks.forEach(m => m.clear()); marks = [];
      lineClasses.forEach(([h, cls]) => cm.removeLineClass(h, "text", cls)); lineClasses = [];
    }

    function lastName(authors) {
      const first = (authors || "").split(/\s+and\s+/i)[0] || "";
      return (first.includes(",") ? first.split(",")[0] : first.split(" ").pop()).trim();
    }
    function citeLabel(keys) {
      return keys.map(k => { const b = info.bib[k]; return b && (b.authors || b.year) ? `${lastName(b.authors) || k}${b.year ? " " + b.year : ""}` : k; }).join("; ");
    }
    function refLabel(cmd, key) {
      const n = info.labels[key], kind = REF_NAMES[(key.split(":")[0] || "").toLowerCase()];
      if (cmd === "eqref") return `(${n || "?"})`;
      if (cmd === "ref") return n || key;
      return `${kind || ""} ${n || key}`.trim();
    }

    // ---- block previews ----
    function figureEl(body) {
      const box = el("div", "v-block v-figure");
      const names = [...body.matchAll(/\\includegraphics\*?(?:\[[^\]]*\])?\{([^}]+)\}/g)].map(m => m[1].trim());
      const row = el("div", "v-figure-imgs");
      for (const name of names) {
        const url = hooks.imageUrl ? hooks.imageUrl(name) : null;
        if (url) { const img = el("img"); img.src = url; img.alt = name; img.loading = "lazy"; row.appendChild(img); }
        else row.appendChild(el("div", "v-figure-missing", `Figure file: ${name}`));
      }
      if (names.length) box.appendChild(row);
      box.appendChild(captionEl(body, "Figure"));
      return box;
    }
    function captionEl(body, kind) {
      const i = body.search(/\\caption\*?(?:\[[^\]]*\])?\{/);
      const label = (body.match(/\\label\{([^}]*)\}/) || [])[1];
      const n = label && info.labels[label];
      const cap = el("div", "v-caption");
      cap.appendChild(el("b", null, `${kind}${n ? " " + n : ""}${i >= 0 ? ": " : ""}`));
      if (i >= 0) {
        const open = body.indexOf("{", i), close = closeBrace(body, open);
        cap.appendChild(document.createTextNode(plain(body.slice(open + 1, close < 0 ? undefined : close))));
      }
      return cap;
    }
    function tableEl(body) {
      const box = el("div", "v-block v-table");
      box.appendChild(captionEl(body, "Table"));
      const t = body.match(/\\begin\{tabular[x*]?\}(?:\{[^{}]*\})?(?:\{(?:[^{}]|\{[^{}]*\})*\})(.*?)\\end\{tabular[x*]?\}/s);
      if (t) {
        const table = el("table");
        const rows = t[1].replace(/\\(?:toprule|midrule|bottomrule|hline)\b(\[[^\]]*\])?|\\cline\{[^}]*\}|\\cmidrule(?:\([^)]*\))?\{[^}]*\}/g, "")
          .split(/\\\\(?:\[[^\]]*\])?/).map(r => r.trim()).filter(Boolean);
        rows.forEach((r, ri) => {
          const tr = el("tr");
          for (const cell of r.split(/(?<!\\)&/)) {
            const td = el(ri === 0 ? "th" : "td");
            const mc = cell.match(/\\multicolumn\{(\d+)\}\{[^}]*\}\{((?:[^{}]|\{[^{}]*\})*)\}/);
            if (mc) { td.colSpan = Number(mc[1]); td.textContent = plain(mc[2]); } else td.textContent = plain(cell);
            tr.appendChild(td);
          }
          table.appendChild(tr);
        });
        const wrap = el("div", "v-table-scroll"); wrap.appendChild(table); box.appendChild(wrap);
      }
      return box;
    }
    function noteEl(text, cls) { return el("div", "v-block v-note " + (cls || ""), text); }

    // ---- decorate the whole document ----
    function decorate() {
      timer = 0;
      cm.operation(() => {
        clearDecor();
        if (!on) return;
        const text = cm.getValue();
        const taken = [];
        const rev = revealed && revealed.find();
        const revRange = rev ? [cm.indexFromPos(rev.from), cm.indexFromPos(rev.to)] : null;
        const overlaps = (a, b, [x, y]) => a < y && b > x;
        // inChange: a symbol may be drawn inside a live or reviewed change, which otherwise stays as LaTeX
        const free = (a, b, inChange = false) => !taken.some(r => overlaps(a, b, r)) &&
          (inChange || (!exclude.some(r => overlaps(a, b, r)) && !reviewRanges.some(r => overlaps(a, b, r)))) &&
          !(revRange && overlaps(a, b, revRange));
        const replace = (a, b, node, opts = {}) => {
          if (!free(a, b, !!opts.inChange)) return false;
          if (opts.reveal) {
            node.title = "Click to edit the LaTeX";
            node.addEventListener("mousedown", (e) => { e.preventDefault(); reveal(a, b); });
          }
          marks.push(cm.markText(P(a), P(b), { replacedWith: node, atomic: true, readOnly: !!opts.readOnly,
                                               clearWhenEmpty: false, handleMouseEvents: !opts.reveal }));
          taken.push([a, b]);
          return true;
        };
        const hide = (a, b) => replace(a, b, el("span", "v-hidden"), { readOnly: true });

        // preamble and the end of the document
        const begin = text.indexOf("\\begin{document}");
        if (begin > 0) replace(0, begin + 16, noteEl("Preamble: document class, packages and title data", "v-preamble"), { reveal: true });
        const end = text.lastIndexOf("\\end{document}");
        if (end > 0) replace(end, text.length, noteEl("End of document", "v-end"), { reveal: true });

        // figures, tables, display math
        for (const m of text.matchAll(/\\begin\{(figure\*?|table\*?|equation\*?|align\*?|gather\*?|multline\*?|displaymath)\}/g)) {
          const env = m[1], close = `\\end{${env}}`, stop = text.indexOf(close, m.index);
          if (stop < 0) continue;
          const body = text.slice(m.index + m[0].length, stop), b = stop + close.length;
          if (reviewRanges.some(r => overlaps(m.index, b, r))) {  // a change inside: show the whole block as LaTeX
            if (!taken.some(r => overlaps(m.index, b, r))) {
              marks.push(cm.markText(P(m.index), P(b), { className: "v-raw" }));
              taken.push([m.index, b]);
            }
            continue;
          }
          const node = env.startsWith("figure") ? figureEl(body) : env.startsWith("table") ? tableEl(body)
            : mathEl(/^(align|gather|multline)/.test(env) ? `\\begin{aligned}${body}\\end{aligned}` : body, true);
          if (!env.startsWith("figure") && !env.startsWith("table")) node.classList.add("v-block");
          replace(m.index, b, node, { reveal: true });
        }
        for (const m of text.matchAll(/\\\[([\s\S]*?)\\\]|\$\$([\s\S]*?)\$\$/g)) {
          const node = mathEl(m[1] ?? m[2], true); node.classList.add("v-block");
          replace(m.index, m.index + m[0].length, node, { reveal: true });
        }

        // comments
        for (const m of text.matchAll(/(^|[^\\])(%.*)$/gm)) {
          const a = m.index + m[1].length, b = a + m[2].length;
          if (free(a, b)) { marks.push(cm.markText(P(a), P(b), { className: "v-comment" })); taken.push([a, b]); }
        }

        // headings and inline styles: hide the command and its closing brace, style the text between
        for (const m of text.matchAll(/\\(section|subsection|subsubsection|paragraph|title|textbf|textit|emph|underline|texttt|footnote)\*?(?:\[[^\]]*\])?\{/g)) {
          const open = m.index + m[0].length - 1, close = closeBrace(text, open);
          if (close < 0 || !free(m.index, open + 1) || !free(close, close + 1)) continue;
          hide(m.index, open + 1); hide(close, close + 1);
          const cls = HEADINGS[m[1]] || INLINE[m[1]];
          marks.push(cm.markText(P(open + 1), P(close), { className: cls }));
          if (HEADINGS[m[1]]) {
            const h = cm.addLineClass(P(m.index).line, "text", "v-line-" + cls);
            lineClasses.push([h, "v-line-" + cls]);
          }
        }

        // included files open on click; the bibliography commands become one note
        for (const m of text.matchAll(/\\(input|include|subfile)\{([^{}]+)\}|\\bibliographystyle\{[^{}]*\}|\\(bibliography|addbibresource|printbibliography)\b(?:\[[^\]]*\])?(?:\{([^{}]*)\})?/g)) {
          const a = m.index, b = a + m[0].length;
          if (m[1]) {
            const name = m[2].trim(), file = /\.tex$/i.test(name) ? name : name + ".tex";
            const chip = el("span", "v-chip v-input", `Included file: ${file}`);
            chip.title = "Open this file";
            chip.addEventListener("mousedown", (e) => { e.preventDefault(); hooks.openFile && hooks.openFile(file); });
            if (free(a, b)) {
              marks.push(cm.markText(P(a), P(b), { replacedWith: chip, atomic: true, handleMouseEvents: false }));
              taken.push([a, b]);
            }
          } else if (m[3]) replace(a, b, noteEl(`References${m[4] ? ` (from ${m[4]}.bib)` : ""}`, "v-bib"), { reveal: true });
          else hide(a, b);
        }

        // citations, references and labels as chips
        for (const m of text.matchAll(/\\(cite[a-zA-Z]*|[cC]ref|autoref|ref|eqref|label)\*?((?:\[[^\]]*\])*)\{([^{}]*)\}/g)) {
          const cmd = m[1], keys = m[3].split(",").map(k => k.trim()).filter(Boolean);
          const a = m.index, b = a + m[0].length;
          if (cmd === "label") { hide(a, b); continue; }
          let chip;
          if (cmd.startsWith("cite")) {
            chip = el("span", "v-chip v-cite", `[${citeLabel(keys)}]`);
            chip.dataset.keys = keys.join(",");
            if (hooks.onCiteHover) chip.addEventListener("mouseenter", () => hooks.onCiteHover(chip, keys));
          } else {
            chip = el("span", "v-chip v-ref", keys.map(k => refLabel(cmd.toLowerCase() === "cref" ? "cref" : cmd, k)).join(", "));
          }
          replace(a, b, chip);
        }

        // inline math
        for (const m of text.matchAll(/(?<![\\$])\$(?!\$)((?:\\.|[^$\\\n])+?)\$|\\\((.+?)\\\)/g)) {
          replace(m.index, m.index + m[0].length, mathEl(m[1] ?? m[2], false));
        }

        // simple symbols and list markers; other environment commands disappear
        for (const m of text.matchAll(/\\[%&_#$,;: ]|\\[!@]|~|---|--|``|''|\\item\b|\\l?dots\b|\\\\(?:\[[^\]]*\])?|\\(?:maketitle|noindent|centering|medskip|smallskip|bigskip|newpage|clearpage)\b|\\(begin|end)\{([a-zA-Z*]+)\}/g)) {
          const a = m.index, b = a + m[0].length, tok = m[0];
          if (m[1]) {
            if (m[1] === "begin" && m[2] === "abstract") replace(a, b, noteEl("Abstract", "v-abstract-head"), { readOnly: true });
            else hide(a, b);
          } else if (SYMBOLS[tok]) replace(a, b, el("span", "v-sym", SYMBOLS[tok]), { readOnly: tok.startsWith("\\"), inChange: true });
          else if (tok === "\\!" || tok === "\\@") replace(a, b, el("span", "v-hidden"), { readOnly: true, inChange: true });
          else hide(a, b);
        }
      });
    }

    function schedule(delay = 180) {
      clearTimeout(timer);
      timer = setTimeout(decorate, delay);
    }
    function reveal(a, b) {
      if (revealed) revealed.clear();
      clearDecor();  // the widget being clicked must go before the mark tracking its source is placed
      revealed = cm.markText(P(a), P(b), { className: "v-revealed", inclusiveLeft: true, inclusiveRight: true, clearWhenEmpty: false });
      decorate();
      cm.focus();
      // end of the block's first line (after "\begin{figure}[h]"), where typing can't break a command name
      const start = P(a), eol = cm.indexFromPos({ line: start.line, ch: cm.getLine(start.line).length });
      cm.setCursor(P(Math.min(b, Math.max(a + 1, eol))));
    }
    cm.on("changes", () => { if (on) schedule(); });
    cm.on("cursorActivity", () => {
      if (!on || !revealed) return;
      const r = revealed.find(), cur = cm.getCursor();
      if (!r || cm.indexFromPos(cur) < cm.indexFromPos(r.from) || cm.indexFromPos(cur) > cm.indexFromPos(r.to)) {
        revealed.clear(); revealed = null; schedule(60);
      }
    });

    // ---- live AI edits: scroll to the passage, strike it through and type the new text after it ----
    const liveItems = new Map();
    function locate(search) {
      const text = cm.getValue();
      let i = text.indexOf(search);
      if (i >= 0) return [i, i + search.length];
      const toks = search.split(/\s+/).filter(Boolean);
      if (!toks.length) return null;
      const re = new RegExp(toks.map(t => t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("\\s+"));
      const m = re.exec(text);
      return m ? [m.index, m.index + m[0].length] : null;
    }
    function locateStart(search) {  // while SEARCH is still streaming: find its first substantial line
      const first = search.split("\n").map(s => s.trim()).find(s => s.length >= 12);
      if (!first) return null;
      const i = cm.getValue().indexOf(first);
      return i < 0 ? null : [i, i + first.length];
    }
    function typeInto(item) {
      const step = () => {
        const left = item.target.length - item.shown;
        if (left <= 0) { item.anim = 0; return; }
        item.shown += reducedMotion() ? left : Math.max(1, Math.ceil(left / 12));
        item.node.textContent = readable(item.target.slice(0, item.shown));
        item.anim = requestAnimationFrame(step);
      };
      if (!item.anim) item.anim = requestAnimationFrame(step);
    }
    const live = {
      // edit: {index, path, search, replace, complete}; one item per edit block, updated as the block streams in
      show(edit) {
        if (!edit || !edit.search) return false;
        const key = edit.path + "#" + (edit.index ?? 0);
        let item = liveItems.get(key);
        const writingSearch = edit.replace == null;
        const range = locate(edit.search) || (writingSearch ? locateStart(edit.search) : null);
        if (!range) return !!item;
        const isNew = !item;
        if (isNew) { item = { shown: 0, target: "", anim: 0 }; liveItems.set(key, item); }
        const cls = writingSearch ? "v-live-line" : "v-live-old";
        if (isNew || item.range[0] !== range[0] || item.range[1] !== range[1] || item.cls !== cls) {
          item.marks?.forEach(x => x.clear());
          item.range = range; item.cls = cls;
          exclude = [...liveItems.values()].map(x => x.range);
          if (on) decorate();
          item.marks = [cm.markText(P(range[0]), P(range[1]), { className: cls })];
          if (!writingSearch) {
            item.node ||= el("span", "v-live-new");
            item.marks.push(cm.setBookmark(P(range[1]), { widget: item.node, insertLeft: true }));
          }
          if (isNew) cm.scrollIntoView({ from: P(range[0]), to: P(range[1]) }, Math.round(cm.getScrollInfo().clientHeight / 3));
        }
        if (item.node && edit.replace != null && edit.replace !== item.target) {
          item.target = edit.replace;
          if (item.shown > item.target.length) item.shown = 0;
          typeInto(item);
        }
        return true;
      },
      clear() {
        for (const item of liveItems.values()) { cancelAnimationFrame(item.anim); item.marks?.forEach(x => x.clear()); }
        liveItems.clear();
        exclude = [];
        if (on) schedule(0);
      },
      active: () => liveItems.size > 0,
    };

    // ---- review: changed blocks stay highlighted with Keep / Reject until reviewed ----
    let reviewWidgets = [], reviewLines = [], reviewRanges = [];
    function findBlock(lines, block, near) {
      let at = -1, best = Infinity;
      for (let i = 0; i + block.length <= lines.length; i++) {
        let ok = true;
        for (let k = 0; k < block.length; k++) if (lines[i + k] !== block[k]) { ok = false; break; }
        if (ok && Math.abs(i - near) < best) { at = i; best = Math.abs(i - near); }
      }
      return at;
    }
    const review = {
      set(changes, handlers) {
        review.clear();
        const lines = cm.getValue().split("\n");
        const placed = [];
        for (const c of changes) {
          if (c.moved_from) { placed.push({ c, first: 0, added: 0 }); continue; }  // one note at the top of the file
          const added = c.added ?? (c.new ? c.new.split("\n").length : 0);
          const newLines = added ? c.new.split("\n") : [];
          const block = [...(c.before || []), ...newLines, ...(c.after || [])];
          if (!block.length) continue;
          let first = findBlock(lines, block, c.line - 1 - (c.before || []).length);
          if (first >= 0) first += (c.before || []).length;
          else if (newLines.length) first = findBlock(lines, newLines, c.line - 1);  // a neighbouring line changed since
          if (first < 0) continue;
          placed.push({ c, first, added });
          // changed lines stay as LaTeX in Visual mode, so a change inside a table or figure is visible
          const a = cm.indexFromPos({ line: first, ch: 0 });
          const b = cm.indexFromPos({ line: first + Math.max(added, 1) - 1, ch: lines[first + Math.max(added, 1) - 1]?.length || 0 });
          reviewRanges.push([a, Math.max(b, a + 1)]);
        }
        if (on && reviewRanges.length) decorate();
        for (const { c, first, added } of placed) {
          for (let k = 0; k < added; k++) {
            const h = cm.addLineClass(first + k, "background", "v-rev-line");
            reviewLines.push(h);
          }
          const box = el("div", "v-rev");
          box.setAttribute("role", "group");
          box.setAttribute("aria-label", `Suggested change at line ${first + 1}`);
          const removed = c.moved_from ? 0 : c.removed ?? (c.old ? c.old.split("\n").length : 0);
          if (c.moved_from) box.appendChild(el("div", "v-rev-why", `Moved here from ${c.moved_from}${c.old !== c.new ? ", with edits" : ""}`));
          if (removed && c.old) box.appendChild(el("div", "v-rev-old", readable(c.old.length > 900 ? c.old.slice(0, 900) + "…" : c.old)));
          if (c.why) box.appendChild(el("div", "v-rev-why", c.why));
          if (c.numbers?.length) box.appendChild(el("div", "v-rev-warn", `Check: ${c.numbers.join(", ")} (not in your notes or results)`));
          if (c.mismatches?.length) box.appendChild(el("div", "v-rev-warn", `Doesn't match your notes or results: ${c.mismatches.join("; ")}`));
          const btns = el("div", "v-rev-btns");
          const keep = el("button", "btn-sm", added || c.moved_from ? "Keep" : "Keep deletion"); keep.type = "button";
          const rej = el("button", "btn-sm", "Reject"); rej.type = "button";
          keep.addEventListener("click", () => handlers.accept(c));
          rej.addEventListener("click", () => handlers.reject(c));
          btns.append(keep, rej);
          box.appendChild(btns);
          const anchor = added ? first : Math.max(0, first - 1);
          reviewWidgets.push(cm.addLineWidget(anchor, box, { above: !!added, coverGutter: false }));
        }
      },
      clear() {
        reviewWidgets.forEach(w => w.clear()); reviewWidgets = [];
        reviewLines.forEach(h => cm.removeLineClass(h, "background", "v-rev-line")); reviewLines = [];
        if (reviewRanges.length) { reviewRanges = []; if (on) schedule(0); }
      },
      first() { return reviewWidgets[0]?.line ? cm.getLineNumber(reviewWidgets[0].line) : null; },
    };

    return {
      setOn(value) {
        on = !!value;
        const w = cm.getWrapperElement();
        w.classList.toggle("cm-visual", on);
        cm.setOption("lineNumbers", !on);
        cm.setOption("spellcheck", on);
        if (on) { loadKatex(() => schedule(0)); decorate(); }
        else { if (revealed) { revealed.clear(); revealed = null; } clearTimeout(timer); cm.operation(clearDecor); }
        setTimeout(() => cm.refresh(), 0);
      },
      isOn: () => on,
      setInfo(next) { info = { labels: next?.labels || {}, bib: next?.bib || {} }; if (on) schedule(0); },
      refresh: () => { if (on) schedule(0); },
      live,
      review,
    };
  };
  window.PSVisual.plain = plain;  // readable text of a LaTeX snippet (used by Compare versions)
})();
