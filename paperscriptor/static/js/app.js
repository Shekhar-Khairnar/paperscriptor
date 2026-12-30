// PaperScriptor UI: home page (write a paper, papers list) and the editor (files, source, PDF, chat).
(() => {
  const $ = (id) => document.getElementById(id);
  const store = {
    get(k) { try { return localStorage.getItem(k); } catch { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch {} },
    del(k) { try { localStorage.removeItem(k); } catch {} },
  };
  const STEPS = [
    ["outline", "Outline"],
    ["literature", "Literature review"],
    ["writing", "Section writing"],
    ["refining", "Review and refine"],
    ["checking", "Fact check"],
    ["packaging", "Package LaTeX"],
  ];
  const ICON_CHECK = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>';
  const ICON_X = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" aria-hidden="true"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>';
  const ICON_DL = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>';

  let figures = []; // {file, caption, url}
  let jobId = null, logCount = 0, pollTimer = null, startedAt = 0, elapsedTimer = null;
  // Shared on the network (HOST in .env): each open tab says who it is, so others see who's in which file
  let sharingOn = false;
  const me = { client: Math.random().toString(36).slice(2) + Date.now().toString(36), name: store.get("my_name") || "" };

  // ---------- init ----------
  async function init() {
    const cfg = await fetch("/api/config").then(r => r.json());
    sharingOn = !!cfg.sharing;
    $("template").innerHTML = cfg.templates.map(t => `<option value="${t.id}">${t.label}</option>`).join("")
      + `<option value="__custom__">My own LaTeX template…</option>`;
    if (!store.get("writer_v2")) {  // the default writer changed; keep a model the user picked themselves
      for (const k of ["writer_model", "editor_model"]) if (OLD_WRITERS.includes(store.get(k))) store.del(k);
      store.set("writer_v2", "1");
    }
    $("reasoning").value = store.get("reasoning") ?? (cfg.default_reasoning || "");
    if (OLD_DEFAULTS.includes(store.get("search_model"))) store.del("search_model");  // forget an old default
    // the model boxes are filled by loadModels(): Local (Ollama) or Online (OpenRouter), whichever was used last
    $("writer_model").value = store.get(`writer_model_${modelSource()}`) || store.get("writer_model") || "";
    $("search_model").value = store.get(`search_model_${modelSource()}`) || store.get("search_model") || "";
    showModels();
    $("cutoff").value = store.get("cutoff") || cfg.default_cutoff;
    guides = cfg.guides || []; guidesDir = cfg.guides_dir || "";
    for (const g of guides) $("guide").add(new Option(g.title + (g.builtin ? "" : " (yours)"), g.id));
    $("guide").value = guides.some(g => g.id === store.get("guide")) ? store.get("guide") : "";
    showGuide();
    $("envHint").hidden = !cfg.env_key;
    // Old servers don't send this flag at all; the editor endpoints they lack are a sure sign too
    $("restartBanner").hidden = !cfg.restart_needed && "restart_needed" in cfg;
    const savedKey = store.get("api_key");
    if (savedKey) { $("api_key").value = savedKey; $("remember").checked = true; }
    for (const id of DRAFT_FIELDS) {
      const v = store.get("draft_" + id); if (v) $(id).value = v;
    }
    for (const id of ["use_literature", "use_web", "careful"]) {
      const v = store.get("draft_" + id); if (v !== null) $(id).checked = v === "1";
    }
    syncWebToggle();
    syncTemplate();
    if (cfg.network) showNetwork(cfg.network);
    loadModels();
    fetch("/api/prices").then(r => r.json()).then(d => { prices = d.prices || {}; showPrices(); }).catch(() => {});
    const last = (location.hash.match(/run=(\w+)/) || [])[1] || store.get("job_id");
    if (last) resume(last);
    loadPapers();
    route();
  }

  // ---------- drafts ----------
  // Writing guide: house rules the model follows in every step (the built-in ones, and .md files in your guides folder)
  let guides = [], guidesDir = "";
  function showGuide() {
    const g = guides.find(x => x.id === $("guide").value), hint = $("guide-hint");
    hint.textContent = "";
    if (!g) {
      hint.textContent = "Rules for how the paper is written: structure, citations, wording. The model follows the "
        + "guide in every step, and in the editor's chat afterwards."
        + (guidesDir ? ` To add your own, put a .md file with the rules in ${guidesDir}.` : "");
      return;
    }
    hint.append((g.credit || "The model follows this guide in every step, and in the editor's chat afterwards.") + " ");
    if (/^https?:\/\//.test(g.source)) {
      const a = document.createElement("a"); a.href = g.source; a.target = "_blank"; a.rel = "noopener"; a.textContent = "Original guide";
      hint.append(a);
    }
  }
  $("guide").addEventListener("change", () => { store.set("guide", $("guide").value); showGuide(); });
  const DRAFT_FIELDS = ["idea", "experimental_log", "instructions", "template", "refine_rounds", "template_rules", "authors", "max_searches", "budget"];
  // Instructions for the model: a ready-made one for complete data, added to whatever is already in the box
  const COMPLETE_DATA = "My materials are complete: they are all the data there is. Write the paper using only what is in "
    + "my notes, documents, template and figures. Do not invent numbers, results, settings, names or citations. Wherever "
    + "the paper needs something that isn't there, put a short visible placeholder such as "
    + "\\textbf{[AUTHOR: add the learning rate]} and keep writing.";
  $("instrComplete").addEventListener("click", () => {
    const box = $("instructions");
    if (!box.value.includes(COMPLETE_DATA)) box.value = box.value.trim() ? `${box.value.trim()}\n${COMPLETE_DATA}` : COMPLETE_DATA;
    box.dispatchEvent(new Event("input")); box.focus();
  });
  for (const id of DRAFT_FIELDS) {
    $(id).addEventListener("input", () => store.set("draft_" + id, $(id).value));
  }
  for (const id of ["use_literature", "use_web", "careful"]) {
    $(id).addEventListener("change", () => { store.set("draft_" + id, $(id).checked ? "1" : "0"); syncWebToggle(); });
  }
  function syncWebToggle() {
    $("use_web").disabled = !$("use_literature").checked || $("use_literature").disabled || !netAllows("web_search");
  }

  // ---------- network policy (offline / hybrid / cloud) ----------
  let network = null;
  const netAllows = (id) => !network || network.services.some(s => s.id === id && s.allowed);
  function showNetwork(s) {
    network = s;
    $("networkField").hidden = false;
    $("network").value = s.mode;
    const box = $("networkAllow");
    box.hidden = s.mode !== "hybrid";
    box.querySelectorAll("label").forEach(l => l.remove());
    for (const svc of s.services) {
      const label = document.createElement("label");
      label.title = `${svc.destination}. Sends: ${svc.data}.`;
      const input = document.createElement("input");
      input.type = "checkbox"; input.value = svc.id; input.checked = svc.allowed;
      input.addEventListener("change", setNetwork);
      label.append(input, document.createTextNode(svc.name));
      box.appendChild(label);
    }
    const off = s.services.filter(x => !x.allowed).map(x => x.name.toLowerCase());
    $("networkText").textContent = s.text + (off.length && s.mode !== "cloud" ? ` Off: ${off.join(", ")}.` : "") +
      (s.source === "PAPERSCRIPTOR_NETWORK" ? " Set in .env." : "");
    $("networkWarn").innerHTML = "";
    for (const w of s.warnings) { const li = document.createElement("li"); li.textContent = w; $("networkWarn").appendChild(li); }
    const lit = netAllows("literature");
    $("use_literature").disabled = !lit;
    if (!lit) $("use_literature").checked = false;
    else if (store.get("draft_use_literature") !== "0") $("use_literature").checked = true;
    syncWebToggle();
    if (prices !== null) showPrices();
  }
  async function setNetwork(e) {
    // switching to hybrid starts with nothing allowed; ticking a service adds it
    const fresh = e?.target === $("network") && network?.mode !== "hybrid";
    const allow = fresh ? [] : [...$("networkAllow").querySelectorAll("input:checked")].map(i => i.value);
    try {
      const r = await fetch("/api/network", { method: "POST", headers: { "Content-Type": "application/json" },
                                              body: JSON.stringify({ mode: $("network").value, allow }) });
      if (r.ok) {
        showNetwork(await r.json());
        if (netAllows("prices") && !Object.keys(prices || {}).length)
          fetch("/api/prices").then(r => r.json()).then(d => { prices = d.prices || {}; showPrices(); }).catch(() => {});
      }
    } catch (e) { /* the old setting stays */ }
  }
  $("network").addEventListener("change", setNetwork);

  $("toggleKey").addEventListener("click", () => {
    const show = $("api_key").type === "password";
    $("api_key").type = show ? "text" : "password";
    $("toggleKey").textContent = show ? "Hide" : "Show";
    $("toggleKey").setAttribute("aria-pressed", String(show));
  });
  $("remember").addEventListener("change", () => { if (!$("remember").checked) store.del("api_key"); });

  // Read text from any supported file via the local server (handles PDF and Word too)
  async function extractFile(file) {
    const fd = new FormData(); fd.append("file", file, file.name);
    const r = await fetch("/api/extract", { method: "POST", body: fd });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.detail || `Could not read ${file.name}.`);
    return d;
  }

  // Load a file into a textarea (appends if the box already has text)
  let loadTarget = null;
  document.querySelectorAll("[data-load]").forEach(b => b.addEventListener("click", () => {
    loadTarget = b.dataset.load; $("textFile").value = ""; $("textFile").click();
  }));
  $("textFile").addEventListener("change", async () => {
    const f = $("textFile").files[0]; if (!f || !loadTarget) return;
    const box = $(loadTarget), btn = document.querySelector(`[data-load="${loadTarget}"]`);
    btn.disabled = true; btn.textContent = "Reading…"; showError("");
    try {
      const d = await extractFile(f);
      box.value = box.value.trim() ? `${box.value.trim()}\n\n---\n\n${d.text}` : d.text;
      store.set("draft_" + loadTarget, box.value);
      if (d.warning) showError(`${f.name}: ${d.warning}`);
      box.focus();
    } catch (err) { showError(netMessage(err)); }
    btn.disabled = false; btn.textContent = "Load file";
  });

  // ---------- documents ----------
  let docs = []; // {file, name, role, text, chars, status: reading|ready|error, message}
  const guessRole = (n) => /result|experiment|eval|ablation|benchmark|table|metric|\blog\b|data|\.(csv|tsv|json)$/i.test(n) ? "results" : "idea";
  function addDocs(list) {
    for (const file of list) {
      const doc = { file, name: file.name, role: guessRole(file.name), text: "", chars: 0, status: "reading", message: "Reading…" };
      docs.push(doc);
      extractFile(file).then(d => {
        doc.text = d.text; doc.chars = d.chars; doc.truncated = !!d.truncated; doc.status = "ready";
        doc.message = `${d.chars.toLocaleString()} characters${d.warning ? " · " + d.warning : ""}`;
      }).catch(err => { doc.status = "error"; doc.message = err.message; })
        .finally(renderDocs);
    }
    renderDocs();
  }
  function renderDocs() {
    const ul = $("docList"); ul.innerHTML = "";
    docs.forEach((doc, i) => {
      const li = document.createElement("li"); li.className = "fig doc";
      li.innerHTML = `<div class="doc-main"><div class="name"></div><div class="status"></div></div>
        <div><label class="sr-only" for="role${i}">Use document ${i + 1} as</label>
          <select id="role${i}"><option value="idea">Idea</option><option value="results">Results</option><option value="both">Both</option></select></div>
        <button type="button" class="btn-sm" aria-label="Remove document ${i + 1}">Remove</button>`;
      li.querySelector(".name").textContent = doc.name;
      const st = li.querySelector(".status"); st.textContent = doc.message;
      if (doc.status === "error") st.classList.add("bad");
      const sel = li.querySelector("select"); sel.value = doc.role;
      sel.disabled = doc.status === "error";
      sel.addEventListener("change", () => { doc.role = sel.value; });
      li.querySelector("button").addEventListener("click", () => { docs.splice(docs.indexOf(doc), 1); renderDocs(); });
      ul.appendChild(li);
    });
  }
  $("docInput").addEventListener("change", (e) => {
    routeFiles([...e.target.files].map(f => ({ file: f, path: f.name }))); e.target.value = "";
  });

  // ---------- a whole folder: documents, figures and a captions file ----------
  const FIG_NAME = /([\w\-. ]+?\.(?:png|jpe?g|pdf))/i;
  function parseCaptions(text) {
    const caps = {}, lines = text.split(/\r?\n/);
    lines.forEach((line, i) => {
      const m = line.match(FIG_NAME); if (!m) return;
      let rest = line.slice(m.index + m[0].length).replace(/^[\s*_`:|\-\u2013\u2014]+/, "").replace(/[*_`]+$/, "").trim();
      if (!rest) rest = (lines.slice(i + 1, i + 3).find(l => l.trim() && !FIG_NAME.test(l)) || "").replace(/[*_`]/g, "").trim();
      if (rest) caps[m[1].trim().split("/").pop().toLowerCase()] = rest;
    });
    return caps;
  }
  function isFigure(path) {
    const low = path.toLowerCase();
    if (/\.(png|jpe?g)$/.test(low)) return true;
    if (!low.endsWith(".pdf")) return false;
    const parts = low.split("/");
    return parts[parts.length - 1].startsWith("fig") || parts.slice(0, -1).some(p => /^(figs?|figures?|imgs?|images?|plots|charts)$/.test(p));
  }
  // Sort any mix of files: documents are read, images become figures, a "caption" file fills in captions,
  // reviewer comments and unsupported files are skipped with a note. items: [{file, path}]
  async function routeFiles(items, { pdfAsFigure = false } = {}) {
    const all = items.filter(x => !/(^|\/)(\.|__MACOSX|__pycache__)/.test(x.path));
    const capFiles = all.filter(x => /caption/i.test(x.file.name) && /\.(md|txt|markdown)$/i.test(x.file.name));
    const figs = all.filter(x => !capFiles.includes(x) && (isFigure(x.path) || (pdfAsFigure && /\.pdf$/i.test(x.file.name))));
    const skipped = [], docs = [];
    for (const x of all) {
      if (capFiles.includes(x) || figs.includes(x)) continue;
      if (/review/i.test(x.file.name)) skipped.push(`${x.file.name} (reviewer comments: attach them in the editor chat)`);
      else if (/\.(md|markdown|txt|tex|pdf|docx|csv|tsv|json)$/i.test(x.file.name)) docs.push(x.file);
      else skipped.push(x.file.name);
    }
    if (docs.length) addDocs(docs);
    const before = figures.length;
    if (figs.length) addFiles(figs.map(x => x.file));
    let caps = {};
    for (const cf of capFiles) { try { caps = { ...caps, ...parseCaptions(await cf.file.text()) }; } catch {} }
    figures.slice(before).forEach(f => { const c = caps[f.file.name.toLowerCase()]; if (c && !f.caption) f.caption = c; });
    renderFigures();
    const captioned = figures.slice(before).filter(f => f.caption).length;
    const shown = skipped.slice(0, 5).join(", ") + (skipped.length > 5 ? ` and ${skipped.length - 5} more` : "");
    $("folderNote").textContent = `Added ${docs.length} document(s) and ${figs.length} figure(s)` +
      (figs.length ? ` (${captioned} with captions)` : "") + (skipped.length ? `. Skipped: ${shown}.` : ".");
  }

  // Files and folders dropped from Explorer/Finder (folders are read recursively)
  async function droppedItems(e) {
    const entries = [...(e.dataTransfer.items || [])].map(i => i.webkitGetAsEntry && i.webkitGetAsEntry()).filter(Boolean);
    if (!entries.length) return [...e.dataTransfer.files].map(f => ({ file: f, path: f.name }));
    const out = [];
    const readAll = (reader) => new Promise((resolve, reject) => {
      const acc = [];
      const next = () => reader.readEntries(batch => { if (!batch.length) resolve(acc); else { acc.push(...batch); next(); } }, reject);
      next();
    });
    const walk = async (entry, prefix) => {
      if (entry.isFile) {
        const file = await new Promise((resolve, reject) => entry.file(resolve, reject));
        out.push({ file, path: prefix + file.name });
      } else if (entry.isDirectory) {
        for (const child of await readAll(entry.createReader())) await walk(child, `${prefix}${entry.name}/`);
      }
    };
    for (const entry of entries) await walk(entry, "");
    return out;
  }

  $("folderBtn").addEventListener("click", () => { $("folderInput").value = ""; $("folderInput").click(); });
  $("folderInput").addEventListener("change", (e) => {
    routeFiles([...e.target.files].map(f => ({ file: f, path: f.webkitRelativePath || f.name })));
  });
  setupDrop($("docDrop"), async (e) => routeFiles(await droppedItems(e)));

  // ---------- custom LaTeX template ----------
  let tplFiles = []; // {file, path}
  function syncTemplate() { $("customTpl").hidden = $("template").value !== "__custom__"; }
  $("template").addEventListener("change", syncTemplate);
  $("tplFilesBtn").addEventListener("click", () => { $("tplFiles").value = ""; $("tplFiles").click(); });
  $("tplFolderBtn").addEventListener("click", () => { $("tplFolder").value = ""; $("tplFolder").click(); });
  $("tplFiles").addEventListener("change", (e) => setTpl([...e.target.files].map(f => ({ file: f, path: f.name }))));
  $("tplFolder").addEventListener("change", (e) => setTpl([...e.target.files].map(f => ({ file: f, path: f.webkitRelativePath || f.name }))));
  $("tplClearBtn").addEventListener("click", () => setTpl([]));
  function setTpl(list) {
    tplFiles = list.filter(x => !/(^|\/)(\.|__MACOSX)/.test(x.path));
    $("tplClearBtn").hidden = !tplFiles.length;
    if (!tplFiles.length) {
      $("tplSummary").textContent = "No template files chosen yet.";
      return;
    }
    const names = tplFiles.map(x => x.path);
    const shown = names.slice(0, 6).join(", ") + (names.length > 6 ? `, and ${names.length - 6} more` : "");
    $("tplSummary").textContent = `${names.length} file(s): ${shown}`;
  }

  // ---------- figures ----------
  function addFiles(list) {
    for (const file of list) {
      if (!/\.(png|jpe?g|pdf)$/i.test(file.name)) { showError(`"${file.name}" is not a PNG, JPG or PDF.`); continue; }
      const url = /\.pdf$/i.test(file.name) ? null : URL.createObjectURL(file);
      figures.push({ file, caption: "", url });
    }
    renderFigures();
  }
  function renderFigures() {
    const ul = $("figList"); ul.innerHTML = "";
    figures.forEach((f, i) => {
      const li = document.createElement("li"); li.className = "fig";
      const thumb = f.url ? `<img class="thumb" src="${f.url}" alt="">` : `<div class="thumb">PDF</div>`;
      li.innerHTML = `${thumb}
        <div><div class="name"></div>
          <label class="sr-only" for="cap${i}">Caption for figure ${i + 1}</label>
          <input type="text" id="cap${i}" placeholder="Caption, e.g. Accuracy vs. training steps"></div>
        <button type="button" class="btn-sm" aria-label="Remove figure ${i + 1}">Remove</button>`;
      li.querySelector(".name").textContent = f.file.name;
      const cap = li.querySelector("input"); cap.value = f.caption;
      cap.addEventListener("input", () => { f.caption = cap.value; });
      li.querySelector("button").addEventListener("click", () => {
        if (f.url) URL.revokeObjectURL(f.url);
        figures.splice(i, 1); renderFigures();
      });
      ul.appendChild(li);
    });
  }
  $("figInput").addEventListener("change", (e) => {
    routeFiles([...e.target.files].map(f => ({ file: f, path: f.name })), { pdfAsFigure: true }); e.target.value = "";
  });
  function setupDrop(el, onFiles) {
    ["dragenter", "dragover"].forEach(ev => el.addEventListener(ev, e => { e.preventDefault(); el.classList.add("over"); }));
    ["dragleave", "drop"].forEach(ev => el.addEventListener(ev, e => { e.preventDefault(); el.classList.remove("over"); }));
    el.addEventListener("drop", e => onFiles(e));
  }
  setupDrop($("drop"), async (e) => routeFiles(await droppedItems(e), { pdfAsFigure: true }));

  // ---------- submit ----------
  function showError(msg) { $("formError").textContent = msg || ""; }

  $("form").addEventListener("submit", async (e) => {
    e.preventDefault(); showError("");
    if (docs.some(d => d.status === "reading")) { showError("Wait until all documents have been read."); return; }
    const readyDocs = docs.filter(d => d.status === "ready");
    if (!$("idea").value.trim() && !$("experimental_log").value.trim() && !readyDocs.length) {
      showError("Add your idea, your results, or at least one document."); $("idea").focus(); return;
    }
    const custom = $("template").value === "__custom__";
    if (custom && !tplFiles.length) { showError("Choose your LaTeX template files, or pick a built-in template."); $("tplFilesBtn").focus(); return; }

    const src = modelSource();
    if (models.loaded) {
      const used = [$("writer_model").value.trim()].concat($("use_literature").checked ? [$("search_model").value.trim()] : []);
      if (src === "online" && used.some(m => !m)) {
        showError("Add an online model first (its OpenRouter id), or switch to Local."); $("addModel").focus(); return;
      }
      if (src === "local") {
        if (used.some(m => !m)) {
          showError("No local model is selected. Add one by name below, or click Show removed recommendations.");
          $("addModel").focus(); return;
        }
        if (!models.ollama) { showError("Ollama isn't running on this computer. Start it and click Check again, or switch to Online."); return; }
        const missing = used.map(findLocal).find(m => m && !m.installed);
        if (missing) { showError(`Download ${missing.label || missing.id} first (button above), or pick another local model.`); return; }
      }
    }
    const key = src === "online" ? $("api_key").value.trim() : "";  // local runs send nothing to OpenRouter
    if ($("remember").checked && key) store.set("api_key", key);
    for (const id of HOME_PICKERS) {
      const v = $(id).value.trim();
      if (v) { store.set(id, v); store.set(`${id}_${src}`, v); }
    }
    store.set("reasoning", $("reasoning").value);
    store.set("cutoff", $("cutoff").value);

    const fd = new FormData();
    fd.append("api_key", key);
    fd.append("writer_model", $("writer_model").value.trim());
    fd.append("search_model", $("search_model").value.trim());
    fd.append("reasoning", $("reasoning").value);
    fd.append("template", $("template").value);
    fd.append("template_rules", custom ? $("template_rules").value : "");
    const materials = {
      idea: $("idea").value,
      experimental_log: $("experimental_log").value,
      instructions: $("instructions").value,
      authors: $("authors").value,
      guide: $("guide").value,
      documents: readyDocs.map(d => ({ name: d.name, role: d.role, text: d.text, truncated: !!d.truncated })),
    };
    fd.append("materials", new Blob([JSON.stringify(materials)], { type: "application/json" }), "materials.json");
    if (custom) tplFiles.forEach(x => fd.append("template_files", x.file, x.path));
    fd.append("cutoff", $("cutoff").value);
    fd.append("use_literature", $("use_literature").checked);
    fd.append("use_web", $("use_literature").checked && $("use_web").checked);
    fd.append("careful", $("careful").checked);
    fd.append("refine_rounds", $("refine_rounds").value);
    fd.append("max_searches", String(parseInt($("max_searches").value, 10) || 20));
    fd.append("budget", String(Math.max(0, parseFloat($("budget").value) || 0)));
    fd.append("s2_api_key", $("s2_api_key").value.trim());
    fd.append("openalex_api_key", $("openalex_api_key").value.trim());
    fd.append("captions", JSON.stringify(figures.map(f => f.caption)));
    figures.forEach(f => fd.append("figures", f.file, f.file.name));

    $("runBtn").disabled = true; $("runBtn").textContent = "Starting…";
    try {
      const r = await fetch("/api/jobs", { method: "POST", body: fd });
      const d = await r.json();
      if (!r.ok) {
        const detail = Array.isArray(d.detail) ? d.detail.map(x => x.msg).join("; ") : d.detail;
        throw new Error(detail || "Could not start the run.");
      }
      startJob(d.id, true);
    } catch (err) {
      showError(netMessage(err)); $("runBtn").disabled = false; $("runBtn").textContent = "Write my paper";
    }
  });

  // ---------- progress ----------
  function startJob(id, fresh) {
    jobId = id; logCount = 0; store.set("job_id", id);
    $("log").textContent = ""; $("files").innerHTML = ""; $("texPreview").hidden = true;
    $("previewBtn").hidden = true; $("emptyState").hidden = true; $("progress").hidden = false;
    $("cancelBtn").hidden = false; $("cancelBtn").disabled = false;
    $("runBtn").disabled = true; $("runBtn").textContent = "Writing…";
    startedAt = Date.now();
    clearInterval(elapsedTimer);
    elapsedTimer = setInterval(updateElapsed, 1000);
    if (fresh) $("h-progress").scrollIntoView({ block: "start", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
    poll();
  }
  async function resume(id) {
    const r = await fetch(`/api/jobs/${id}`);
    if (!r.ok) { store.del("job_id"); return; }
    startJob(id, false);
  }
  let finishedAt = null;
  function updateElapsed() {
    const s = Math.max(0, Math.floor(((finishedAt || Date.now()) - startedAt) / 1000));
    $("elapsed").textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
  }
  async function poll() {
    clearTimeout(pollTimer);
    let d;
    try {
      const r = await fetch(`/api/jobs/${jobId}?since=${logCount}`);
      if (r.status === 404) { finish(); $("statusLine").textContent = "This run is no longer on the server."; return; }
      d = await r.json();
    } catch { pollTimer = setTimeout(poll, 4000); return; }
    render(d);
    if (d.status === "running") pollTimer = setTimeout(poll, 2000); else finish();
  }
  function render(d) {
    if (d.logs.length) {
      const el = $("log");
      const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
      el.textContent += (el.textContent ? "\n" : "") + d.logs.join("\n");
      if (atBottom) el.scrollTop = el.scrollHeight;
    }
    logCount = d.log_count;
    if (d.started_at) startedAt = d.started_at * 1000;
    finishedAt = d.finished_at ? d.finished_at * 1000 : null;
    updateElapsed();
    $("cost").textContent = `$${d.cost.toFixed(2)}`;
    $("tokens").textContent = tokenText(d.tokens);
    $("tokens").title = tokenTitle(d.tokens);
    $("runDir").textContent = `Saved in ${d.run_dir}`;

    const idx = STEPS.findIndex(s => s[0] === d.step);
    $("steps").innerHTML = STEPS.map(([key, label], i) => {
      let cls = "", icon = "";
      if (d.status === "done" || i < idx) { cls = "done"; icon = ICON_CHECK; }
      else if (i === idx && d.status === "running") cls = "active";
      else if (i === idx && (d.status === "error" || d.status === "cancelled")) { cls = "failed"; icon = ICON_X; }
      const state = cls === "done" ? "done" : cls === "active" ? "in progress" : cls === "failed" ? "stopped" : "waiting";
      return `<li class="step ${cls}"><span class="dot">${icon}</span><span>${label}<span class="sr-only"> (${state})</span></span></li>`;
    }).join("");

    const line = $("statusLine");
    line.className = "status-line";
    if (d.status === "running") line.textContent = `Working on: ${STEPS[idx] ? STEPS[idx][1] : d.step}`;
    if (d.status === "done") { line.textContent = "Your paper is ready."; line.classList.add("ok"); }
    if (d.status === "error") { line.textContent = `Stopped with an error: ${d.error}`; line.classList.add("bad"); }
    if (d.status === "cancelled") { line.textContent = "Run cancelled."; line.classList.add("bad"); }

    const order = ["paper.pdf", "paper.zip", "main.tex", "references.bib", "outline.json", "reviews.json", "fact_check.json"];
    const files = d.files.slice().sort((a, b) => order.indexOf(a) - order.indexOf(b));
    $("files").innerHTML = files.map(f => `<a href="/api/jobs/${d.id}/files/${encodeURIComponent(f)}" download>${ICON_DL}${f}</a>`).join("");
    $("previewBtn").hidden = !d.files.includes("main.tex");
    $("openEditorBtn").hidden = !(d.status === "done" && d.project);
    $("openEditorBtn").dataset.project = d.project || "";
    if (d.status !== "running" && !render.listed) { render.listed = true; loadPapers(); }
  }
  $("openEditorBtn").addEventListener("click", () => { location.hash = "edit=" + $("openEditorBtn").dataset.project; });
  function finish() {
    clearInterval(elapsedTimer);
    $("cancelBtn").hidden = true;
    $("runBtn").disabled = false; $("runBtn").textContent = "Write my paper";
  }
  $("cancelBtn").addEventListener("click", async () => {
    $("cancelBtn").disabled = true;
    await fetch(`/api/jobs/${jobId}/cancel`, { method: "POST" }).catch(() => {});
  });
  $("previewBtn").addEventListener("click", async () => {
    const pre = $("texPreview");
    const open = pre.hidden;
    if (open) pre.textContent = await fetch(`/api/jobs/${jobId}/files/main.tex`).then(r => r.text());
    pre.hidden = !open;
    $("previewBtn").setAttribute("aria-expanded", String(open));
    $("previewBtn").textContent = open ? "Hide main.tex" : "Preview main.tex";
  });

  // =====================================================================
  // Papers list and import
  // =====================================================================
  let defaultModel = "";

  // ----- Models, in two sections: Local (Ollama on this computer) and Online (OpenRouter) -----
  // Local lists the recommended models (Inkling 2 Mini, Qwen 4, Muse Glimmer, Gemma 4; each offered for download when
  // it isn't installed) and the models added by name in this browser. Other models Ollama has are not listed, but
  // typing their name selects them. Online lists the OpenRouter ids added by name in this browser. The home page uses
  // one section at a time; the editor's picker shows both.
  let models = { local: [], recommended: [], installed: [], online: [], ollama: false, url: "", loaded: false };
  const HOME_PICKERS = ["writer_model", "search_model"];
  const isLocalId = (m) => (m || "").toLowerCase().startsWith("ollama/");

  const savedList = (key) => {
    try { return JSON.parse(store.get(key) || "[]").filter(x => typeof x === "string" && x); } catch { return []; }
  };
  const myOnline = () => savedList("online_models");
  function setMyOnline(ids) { store.set("online_models", JSON.stringify([...new Set(ids)])); }
  const myLocal = () => savedList("local_models");
  function setMyLocal(ids) { store.set("local_models", JSON.stringify([...new Set(ids)])); }
  // Recommendations taken off the list with their ✕ in this browser (by name, e.g. "Qwen 4")
  const hiddenRec = () => savedList("hidden_recommended");
  function setHiddenRec(labels) { store.set("hidden_recommended", JSON.stringify([...new Set(labels)])); }
  // The recommendations not taken off the list, then the installed models this browser added (a model removed from
  // Ollama drops out)
  function buildLocal(recommended) {
    const hidden = hiddenRec(), low = (id) => id.toLowerCase();
    const list = recommended.filter(m => !hidden.includes(m.label));
    for (const id of myLocal()) {
      const m = models.installed.find(x => low(x.id) === low(id) || low(x.id) === low(id) + ":latest");
      if (m && !list.some(x => low(x.id) === low(m.id))) list.push({ id: m.id, label: "", installed: true, size_gb: m.size_gb, mine: true });
    }
    return list;
  }
  function rememberLocal(id) {  // a model added or downloaded here stays in the Local list
    if (!id || !isLocalId(id) || models.local.some(m => !m.mine && m.id.toLowerCase() === id.toLowerCase())) return;
    setMyLocal(myLocal().concat(id));
  }
  function onlineList() {
    const shipped = models.online.map(m => m.id);
    return models.online.concat(myOnline().filter(id => !shipped.includes(id)).map(id => ({ id, label: "" })));
  }
  function modelSource() {
    const s = store.get("model_source");
    if (s === "local" || s === "online") return s;
    const w = store.get("writer_model");
    return w && !isLocalId(w) ? "online" : "local";  // a new computer starts on Local
  }
  function findLocal(id) {  // a listed model, else one Ollama has (Ollama adds ":latest" to a name without a tag)
    const low = (id || "").toLowerCase();
    if (!low) return undefined;
    const same = (m) => m.id.toLowerCase() === low || m.id.toLowerCase() === low + ":latest";
    const listed = models.local.find(same);
    if (listed) return listed;
    const m = models.installed.find(same);
    return m ? { id: m.id, label: "", installed: true, size_gb: m.size_gb } : undefined;
  }
  function modelText(m) {
    if (!isLocalId(m.id)) return m.label ? `${m.id} · ${m.label}` : m.id;
    const name = m.label || m.id.slice("ollama/".length);
    if (!m.installed) return `${name} · download${m.download_gb ? ` ${m.download_gb} GB` : ""}`;
    return name + (m.size_gb ? ` · ${m.size_gb} GB` : "");
  }
  const optionsHtml = (list) => list.map(m => `<option value="${escapeHtml(m.id)}"${m.note ? ` title="${escapeHtml(m.note)}"` : ""}>${escapeHtml(modelText(m))}</option>`).join("");

  function loadModels() {
    return fetch("/api/models").then(r => r.json()).then(d => {
      models = { local: [], recommended: d.local || [], installed: d.installed || [], online: d.online || [],
                 ollama: !!d.ollama, url: d.ollama_url || "", loaded: true };
      models.local = buildLocal(models.recommended);
      // a model this browser used before stays in its list (Online, or Local while it is installed)
      for (const v of [...HOME_PICKERS.map(k => store.get(k)), store.get("editor_model"),
                       ...HOME_PICKERS.map(k => store.get(`${k}_local`))]) {
        if (v && !isLocalId(v) && !onlineList().some(m => m.id === v)) setMyOnline(myOnline().concat(v));
        const m = v && isLocalId(v) ? findLocal(v) : null;   // an installed model that isn't listed yet
        if (m && m.installed && !models.local.includes(m)) rememberLocal(m.id);
      }
      models.local = buildLocal(models.recommended);
      defaultModel = (models.local[0] || {}).id || "";
      showModels();  // also rebuilds the lists after a download
      edPicker();
    }).catch(() => { models.loaded = true; showModels(); });
  }

  function showModels() {
    const src = modelSource(), local = src === "local";
    for (const b of document.querySelectorAll(".src-seg button")) b.setAttribute("aria-selected", String(b.dataset.src === src));
    $("localPanel").hidden = !local; $("onlinePanel").hidden = local; $("hfBox").hidden = !local;
    $("srcSub").textContent = local
      ? "Free, and your paper never leaves this computer. Ollama runs the models."
      : "Models run on OpenRouter's servers and are billed to your OpenRouter account.";
    $("addModel").placeholder = local ? "Ollama name or Hugging Face model, e.g. gemma4:26b" : "OpenRouter id, e.g. openai/gpt-oss-120b";
    $("addHint").textContent = local
      ? "Type an Ollama model name, or paste a Hugging Face model name or link (a GGUF repo). If it isn't on this "
        + "computer yet, it is downloaded automatically; for Hugging Face, the build that fits your GPU is picked."
      : "Type any model id from openrouter.ai/models. It is saved in this browser.";
    $("addExamples").hidden = !local;
    const n = models.installed.length;
    $("ollamaState").textContent = !models.loaded ? "Looking for Ollama on this computer…"
      : models.ollama ? `Ollama is running on this computer with ${n} model${n === 1 ? "" : "s"} installed.`
      : `Ollama isn't running${models.url ? ` (looked at ${models.url})` : ""}. Install it from ollama.com, start it, then check again.`;
    $("ollamaRetry").hidden = !models.loaded || models.ollama;

    const list = local ? models.local : onlineList();
    for (const id of HOME_PICKERS) {
      const sel = $(id + "Pick");
      sel.innerHTML = list.length ? optionsHtml(list)
        : `<option value="">${!models.loaded ? "Looking for models…" : local ? "No local models listed: add one below" : "No online models yet: add one below"}</option>`;
      if (!models.loaded) continue;  // keep the remembered choice until the lists arrive
      const match = (v) => { const m = local ? findLocal(v) : list.find(x => x.id === v); return m && list.includes(m) ? m.id : undefined; };
      const pick = match($(id).value) || match(store.get(`${id}_${src}`)) || (list[0] || {}).id || "";
      sel.value = pick; $(id).value = pick;
    }
    renderMyModels();
    showModelNote();
    showPrices();
  }
  for (const b of document.querySelectorAll(".src-seg button")) b.addEventListener("click", () => {
    store.set("model_source", b.dataset.src); showModels();
  });
  for (const id of HOME_PICKERS) $(id + "Pick").addEventListener("change", () => {
    const v = $(id + "Pick").value; $(id).value = v;
    if (v) { store.set(id, v); store.set(`${id}_${modelSource()}`, v); }
    showModelNote(); showPrices();
  });
  $("ollamaRetry").addEventListener("click", () => { $("ollamaState").textContent = "Looking for Ollama…"; loadModels(); });

  // A chosen recommended model that isn't downloaded yet (on a new computer): offer the download
  // the chosen local model that isn't downloaded yet, if any
  const missingLocal = () => HOME_PICKERS.map(id => findLocal($(id).value)).find(m => m && !m.installed && m.download);
  function showModelNote() {
    let text = "", missing = null;
    if (modelSource() === "local" && models.ollama) {
      missing = missingLocal();
      if (missing) text = `${missing.label} isn't on this computer yet. Download it once (about ${missing.download_gb} GB); `
        + "after that it runs offline.";
    } else if (modelSource() === "online" && !onlineList().length) {
      text = "No online models yet. Add the OpenRouter id of the model you want below, for example openai/gpt-oss-120b.";
    }
    $("modelNote").hidden = !text; $("modelNoteText").textContent = text; $("starterGet").hidden = !missing;
    if (missing) $("starterGet").textContent = `Download ${missing.label}`;
  }
  $("starterGet").addEventListener("click", async () => {
    const m = missingLocal(); if (!m) return;
    if (!m.repo) { startPull(m.download); return; }   // an Ollama library name: Ollama picks the build
    $("hfBox").open = true; $("hfRepo").value = m.repo;
    const d = await findBuilds(m.repo);
    if (d && d.best) startPull(`hf.co/${d.repo}:${d.best}`);  // the largest build that fits the GPU
    else if (d) { $("hfProgress").hidden = false; $("hfBar").hidden = true;
                  $("hfStatus").textContent = "Pick a build that fits your computer's memory, then click Download."; }
  });

  // Add a model by name: Local downloads it through Ollama if needed; Online saves the OpenRouter id in this browser
  async function addModel() {
    const raw = $("addModel").value.trim(); if (!raw) return;
    const say = (t) => { $("addHint").textContent = t; };
    if (modelSource() === "online") {
      const id = raw.replace(/^https?:\/\/(www\.)?openrouter\.ai\//i, "").replace(/\/+$/, "");
      if (isLocalId(id)) { say("That is a local model: switch to Local to use it."); return; }
      if (!/^[\w.-]+\/[\w.:@~-]+$/.test(id)) { say("An OpenRouter id looks like provider/model, for example openai/gpt-oss-120b."); return; }
      setMyOnline(myOnline().concat(id));
      $("addModel").value = ""; $("writer_model").value = id; store.set("writer_model_online", id);
      showModels(); edPicker();
      say(`Added ${id}. It is in both model lists and selected for writing.`);
      return;
    }
    const name = raw.replace(/^ollama\//i, "");
    const have = findLocal("ollama/" + name);
    if (have && have.installed) {
      rememberLocal(have.id); models.local = buildLocal(models.recommended);
      $("writer_model").value = have.id; store.set("writer_model_local", have.id); showModels();
      say(`${have.id.slice("ollama/".length)} is already on this computer, so it is selected for writing.`);
      return;
    }
    if (!models.ollama) { say("Start Ollama first, then add the model again."); return; }
    // A Hugging Face name or link ("user/repo", huggingface.co/..., hf.co/...): download the build that fits the GPU,
    // unless the paste already names one ("user/repo:Q4_K_M")
    const hf = name.includes("/") && !/:[\w.-]+$/.test(name.replace(/^https?:\/\//i, ""));
    if (hf) {
      say(`Looking up the builds of ${name} on Hugging Face…`);
      const d = await findBuilds(name);
      if (!d) { say("That Hugging Face model couldn't be read. Check the name: it should be a GGUF repo, like unsloth/gemma-4-12b-it-GGUF."); return; }
      const ok = d.files.filter(f => !f.unsupported);
      const pick = d.best || (ok.find(f => /^Q4_K_M$/i.test(f.quant)) || ok.find(f => /Q4_K_M/i.test(f.quant)) || ok[0] || {}).quant;
      if (!pick) { say("No build of that model works on this computer."); return; }
      $("hfQuant").value = `hf.co/${d.repo}:${pick}`;
      $("addModel").value = "";
      say(`Downloading ${d.repo} (${pick}) through Ollama…`);
      startPull(`hf.co/${d.repo}:${pick}`);
      return;
    }
    $("addModel").value = "";
    say(`Downloading ${name} through Ollama…`);
    startPull(name);
  }
  $("addModelBtn").addEventListener("click", addModel);
  $("addExamples").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-fill]"); if (!b) return;
    $("addModel").value = b.dataset.fill; $("addModel").focus();
  });
  $("addModel").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); addModel(); } });

  // Every listed model as a tag with a ✕ (Online: the OpenRouter ids added here; Local: the recommendations and the
  // models added by name). Removing a local model only takes it off the list: it stays in Ollama.
  // Local also shows each recommendation with a ✕: it comes off the list in this browser (the model stays in Ollama,
  // and typing its name still finds it); "Show removed recommendations" brings them all back.
  function renderMyModels() {
    const online = modelSource() === "online";
    const chip = (attr, value, name) =>
      `<button type="button" class="btn-sm" ${attr}="${escapeHtml(value)}" aria-label="Remove ${escapeHtml(name)} from the list" `
      + `title="Remove from the list">${escapeHtml(name)} ✕</button>`;
    let html;
    if (online) html = myOnline().map(id => chip("data-id", id, id)).join("");
    else {
      html = models.local.map(m => m.mine ? chip("data-id", m.id, m.id.slice("ollama/".length))
                                          : chip("data-rec", m.label, m.label)).join("");
      const n = models.loaded ? models.recommended.filter(m => hiddenRec().includes(m.label)).length : 0;
      if (n) html += `<button type="button" class="btn-sm" data-restore="1">Show removed recommendations (${n})</button>`;
    }
    $("myModels").hidden = !html;
    $("myModels").innerHTML = html && `<span class="my-models-label">In your list:</span>${html}`;
  }
  function forgetChoice(id) {  // a model taken off the list is no longer picked anywhere
    for (const k of ["writer_model", "search_model", "editor_model", "writer_model_online", "search_model_online",
                     "writer_model_local", "search_model_local"])
      if (store.get(k) === id) store.del(k);
    for (const k of HOME_PICKERS) if ($(k).value === id) $(k).value = "";
    if ($("edModel").value === id) $("edModel").value = "";
  }
  $("myModels").addEventListener("click", (e) => {
    const restore = e.target.closest("button[data-restore]");
    if (restore) {
      setHiddenRec([]); models.local = buildLocal(models.recommended);
      showModels(); edPicker(); return;
    }
    const rec = e.target.closest("button[data-rec]");
    if (rec) {
      const m = models.local.find(x => !x.mine && x.label === rec.dataset.rec);
      setHiddenRec(hiddenRec().concat(rec.dataset.rec));
      models.local = buildLocal(models.recommended);
      if (m) forgetChoice(m.id);
      defaultModel = (models.local[0] || {}).id || "";
      showModels(); edPicker(); return;
    }
    const b = e.target.closest("button[data-id]"); if (!b) return;
    const id = b.dataset.id, low = id.toLowerCase();
    if (isLocalId(id)) {
      setMyLocal(myLocal().filter(x => x.toLowerCase() !== low && x.toLowerCase() + ":latest" !== low));
      models.local = models.local.filter(m => m.id !== id);
    } else setMyOnline(myOnline().filter(x => x !== id));
    forgetChoice(id);
    showModels(); edPicker();
  });

  // The editor's picker: both sections, plus "Other model…" for any name
  function edPicker() {
    const input = $("edModel");
    let sel = $("edModelPick");
    if (!sel) {
      sel = document.createElement("select");
      sel.id = "edModelPick";
      input.parentNode.insertBefore(sel, input);
      const label = document.querySelector('label[for="edModel"]');
      if (label) label.htmlFor = sel.id;
      input.placeholder = "Ollama name (gemma4:26b) or OpenRouter id";
      input.setAttribute("aria-label", "Other model");
      sel.addEventListener("change", () => {
        if (sel.value === "__other__") { input.hidden = false; input.value = ""; input.focus(); return; }
        input.value = sel.value; input.hidden = true;
        input.dispatchEvent(new Event("change"));
      });
    }
    const online = onlineList();
    sel.innerHTML = `<optgroup label="Local · this computer">${optionsHtml(models.local)}</optgroup>`
      + `<optgroup label="Online · OpenRouter">${online.length ? optionsHtml(online) : '<option value="" disabled>None added yet</option>'}</optgroup>`
      + `<option value="__other__">Other model…</option>`;
    syncEdPicker();
  }
  function syncEdPicker() {
    const input = $("edModel"), sel = $("edModelPick");
    if (!sel) return;
    if (!input.value) input.value = store.get("editor_model") || store.get("writer_model") || defaultModel;
    const local = isLocalId(input.value) && findLocal(input.value);
    if (local) input.value = local.id;
    const known = !!input.value && [...sel.options].some(o => o.value === input.value && !o.disabled);
    sel.value = known ? input.value : "__other__";
    input.hidden = known;
  }

  // ----- local models from Hugging Face or the Ollama library, downloaded and run by Ollama -----
  async function findBuilds(repo) {
    $("hfFind").disabled = true; $("hfStatus").textContent = ""; $("hfProgress").hidden = true;
    let d = null;
    try {
      const r = await fetch(`/api/hf/files?repo=${encodeURIComponent(repo)}`);
      d = await r.json();
      if (!r.ok) throw new Error(d.detail || "Couldn't read that model.");
      if (!d.files.length) throw new Error("This model has no GGUF files. Look for a repo whose name ends in -GGUF.");
      $("hfQuant").innerHTML = d.files.map(f => {
        const fit = d.vram_gb == null ? "" : f.unsupported ? " · not for your GPU (needs an RTX 50)"
          : f.fits ? ` · fits your ${d.vram_gb} GB GPU` : " · too big for your GPU (slow)";
        return `<option value="hf.co/${escapeHtml(d.repo)}:${escapeHtml(f.quant)}">${escapeHtml(f.quant)} · ${f.size_gb} GB${fit}${f.quant === d.best ? " · recommended" : ""}</option>`;
      }).join("");
      if (d.best) $("hfQuant").value = `hf.co/${d.repo}:${d.best}`;
      $("hfFiles").hidden = false;
    } catch (err) { d = null; $("hfProgress").hidden = false; $("hfBar").hidden = true; $("hfStatus").textContent = err.message; }
    $("hfFind").disabled = false;
    return d;
  }
  $("hfFind").addEventListener("click", () => { const repo = $("hfRepo").value.trim(); if (repo) findBuilds(repo); });
  $("hfPull").addEventListener("click", () => startPull($("hfQuant").value));
  async function startPull(name) {
    $("hfPull").disabled = true; $("addModelBtn").disabled = true; $("starterGet").disabled = true; $("hfUse").hidden = true;
    $("hfProgress").hidden = false; $("hfBar").hidden = false; $("hfBar").value = 0; $("hfStatus").textContent = "Starting…";
    try {
      const r = await fetch("/api/ollama/pull", { method: "POST", headers: { "Content-Type": "application/json" },
                                                 body: JSON.stringify({ name }) });
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || "The download didn't start.");
      pollPull();
    } catch (err) { $("hfStatus").textContent = err.message; pullDone(); }
  }
  function pullDone() { $("hfPull").disabled = false; $("addModelBtn").disabled = false; $("starterGet").disabled = false; }
  async function pollPull() {
    let d;
    try { d = await (await fetch("/api/ollama/pull")).json(); } catch { setTimeout(pollPull, 2000); return; }
    if (d.total) $("hfBar").value = Math.round(100 * d.completed / d.total);
    $("hfStatus").textContent = d.error ? d.error
      : d.status === "success" ? `Ready: ${d.model}`
      : d.total ? `${d.status}: ${(d.completed / 1e9).toFixed(1)} of ${(d.total / 1e9).toFixed(1)} GB` : d.status;
    if (d.running) { setTimeout(pollPull, 1000); return; }
    pullDone();
    if (d.status === "success") {
      $("hfBar").value = 100; rememberLocal(d.model); await loadModels();
      $("hfUse").hidden = false; $("hfUse").dataset.model = d.model;
    }
  }
  $("hfUse").addEventListener("click", () => {
    let m = $("hfUse").dataset.model; if (!m) return;
    m = (findLocal(m) || { id: m }).id;
    store.set("model_source", "local");
    for (const id of HOME_PICKERS) { $(id).value = m; store.set(id, m); store.set(id + "_local", m); }
    store.set("editor_model", m); $("edModel").value = m;
    showModels(); edPicker();
    $("hfStatus").textContent = `Using ${m.slice("ollama/".length)} for writing, paper search and Careful mode.`;
  });
  const OLD_DEFAULTS = ["google/gemini-3-flash-preview"];
  const OLD_WRITERS = ["thinkingmachines/inkling-2-small"];

  // Price per 1M tokens under each model box (from OpenRouter's public list)
  let prices = null;
  const money = (x) => "$" + (x >= 0.1 || x === 0 ? x.toFixed(2) : String(+x.toFixed(3)));  // $0.10, $1.00, $0.075
  function priceText(model) {
    if (!model) return "";
    if (model.startsWith("ollama/")) return "Free: runs on your computer.";
    if (!netAllows("remote_models")) return "Off in this network mode: cloud models can't be used.";
    if (!netAllows("prices")) return "Prices aren't shown: the price list is off in this network mode.";
    if (!prices) return "";
    const p = prices[model];
    if (!p) return "Price not listed on OpenRouter.";
    return `${money(p.input)} input · ${money(p.output)} output per 1M tokens`;
  }
  function showPrices() {
    for (const id of ["writer_model", "search_model"]) $(id + "Price").textContent = priceText($(id).value.trim());
  }
  for (const id of ["writer_model", "search_model"]) {
    $(id).addEventListener("change", showPrices);
    $(id).addEventListener("input", showPrices);
  }
  $("reasoning").addEventListener("change", () => store.set("reasoning", $("reasoning").value));

  // "128K in · 41K out (12K reasoning)"
  const fmtK = (n) => { n = n || 0; return n >= 1e6 ? (n / 1e6).toFixed(n >= 1e7 ? 0 : 1) + "M" : n >= 1000 ? (n / 1000).toFixed(n >= 1e4 ? 0 : 1) + "K" : String(n); };
  function tokenText(t) {
    if (!t || !(t.input || t.output)) return "0";
    const s = `${fmtK(t.input)} in · ${fmtK(t.output)} out`;
    return t.reasoning ? `${s} (${fmtK(t.reasoning)} reasoning)` : s;
  }
  function tokenTitle(t) {
    if (!t) return "";
    return `${(t.input || 0).toLocaleString()} input tokens, ${(t.output || 0).toLocaleString()} output tokens` +
      (t.reasoning ? `, of which ${t.reasoning.toLocaleString()} reasoning (billed as output)` : "");
  }
  // The papers list is collapsed unless the user opened it last time
  function showPapers(open) {
    $("papersToggle").setAttribute("aria-expanded", String(open));
    $("papers").hidden = $("papersSub").hidden = !open;
  }
  showPapers(store.get("papersOpen") === "1");
  $("papersToggle").addEventListener("click", () => {
    const open = $("papersToggle").getAttribute("aria-expanded") !== "true";
    showPapers(open); store.set("papersOpen", open ? "1" : "0");
  });
  async function loadPapers() {
    const d = await fetch("/api/projects").then(r => r.json()).catch(() => ({ projects: [] }));
    $("papersCount").textContent = d.projects.length ? `(${d.projects.length})` : "";
    const ul = $("papers"); ul.innerHTML = "";
    if (!d.projects.length) {
      ul.innerHTML = `<li class="empty">No papers yet.</li>`;
      return;
    }
    for (const p of d.projects) {
      const li = document.createElement("li");
      const b = document.createElement("button"); b.type = "button"; b.className = "p-open";
      b.innerHTML = `<span class="p-title"></span><span class="p-date"></span>`;
      b.querySelector(".p-title").textContent = p.title;
      b.querySelector(".p-date").textContent = new Date(p.updated * 1000).toLocaleDateString(undefined, { month: "short", day: "numeric" });
      b.title = p.title;
      b.setAttribute("aria-label", `Open ${p.title}`);
      b.addEventListener("click", () => { location.hash = "edit=" + p.id; });
      const del = document.createElement("button"); del.type = "button"; del.className = "p-del";
      del.title = "Delete this paper";
      del.setAttribute("aria-label", `Delete ${p.title}`);
      del.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>';
      del.addEventListener("click", () => deletePaper(p, del));
      li.append(b, del); ul.appendChild(li);
    }
  }
  async function deletePaper(p, btn) {
    if (!confirm(`Delete "${p.title}"?

It's moved to the runs/_deleted folder, so you can still get it back from there.`)) return;
    btn.disabled = true; $("importError").textContent = "";
    try {
      const r = await fetch(`/api/projects/${p.id}`, { method: "DELETE" });
      const d = await r.json().catch(() => ({}));
      if (r.status === 405) { $("restartBanner").hidden = false; throw new Error("The app needs a restart before it can delete papers. Close the run.bat window, start it again, then reload this page."); }
      if (!r.ok) throw new Error(d.detail || "Couldn't delete this paper.");
      if ($("openEditorBtn").dataset.project === p.id) $("openEditorBtn").hidden = true;
      loadPapers();
    } catch (err) { $("importError").textContent = netMessage(err); btn.disabled = false; }
  }
  // "Failed to fetch" means the browser couldn't reach the local server at all
  function netMessage(err) {
    return err instanceof TypeError ? "Couldn't reach the app. Check that run.bat is still running (start it again if you closed it), then reload this page and try again." : err.message;
  }
  $("importBtn").addEventListener("click", () => { $("importFiles").value = ""; $("importFiles").click(); });
  $("importFiles").addEventListener("change", async (e) => {
    const files = [...e.target.files]; if (!files.length) return;
    const fd = new FormData(); files.forEach(f => fd.append("files", f, f.name));
    $("importBtn").disabled = true; $("importBtn").textContent = "Opening…"; $("importError").textContent = "";
    try {
      const r = await fetch("/api/projects/import", { method: "POST", body: fd });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.detail || "Could not open that project.");
      location.hash = "edit=" + d.id;
    } catch (err) { $("importError").textContent = netMessage(err); }
    $("importBtn").disabled = false; $("importBtn").textContent = "Open a LaTeX project (.zip)";
  });

  // =====================================================================
  // Editor
  // =====================================================================
  const SVG = (inner) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${inner}</svg>`;
  const ICON = {
    chev: SVG('<polyline points="6 9 12 15 18 9"/>').replace("<svg", '<svg class="chev"'),
    folder: SVG('<path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/>'),
    tex: SVG('<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="8" y1="13" x2="16" y2="13"/><line x1="8" y1="17" x2="13" y2="17"/>'),
    bib: SVG('<path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/>'),
    image: SVG('<rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><polyline points="21 15 16 10 5 21"/>'),
    file: SVG('<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/>'),
  };
  const PDFJS = "https://cdnjs.cloudflare.com/ajax/libs/pdf.js/4.4.168/";
  const ed = {
    id: null, data: null, open: null, openText: "", dirty: false, view: "pdf", pane: "chat",
    busy: false, compiling: false, selection: "", selFile: null, pdfStamp: 0, collapsed: new Set(), installPoll: null,
    attachments: [], pdf: { doc: null, scale: "fit", pages: [], token: 0, url: null, failed: false },
  };
  const SUGGESTIONS = [
    "Shorten the abstract to about 150 words",
    "Fix grammar, typos and awkward sentences in every file",
    "Add citations for the main claims in the introduction",
    "Make the supplementary material consistent with the main paper",
    "Draw a diagram of our method and put it in the method section",
  ];
  const isSmall = () => matchMedia("(max-width: 899px)").matches;
  const isWide = () => matchMedia("(min-width: 1280px)").matches;
  const fileInfo = (p) => ed.data?.files.find(f => f.path === p);
  const rawUrl = (p) => `/api/projects/${ed.id}/raw?path=${encodeURIComponent(p)}&t=${Date.now()}`;
  const smooth = () => (matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth");

  async function api(path, body, method = "POST") {
    const opts = body === undefined ? { method } :
      { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
    const r = await fetch(`/api/projects/${ed.id}${path}`, opts);
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw Object.assign(new Error(typeof d.detail === "string" ? d.detail : "Something went wrong."), { status: r.status });
    return d;
  }
  async function apiGet(path) {
    const r = await fetch(`/api/projects/${ed.id}${path}`);
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof d.detail === "string" ? d.detail : "Something went wrong.");
    return d;
  }

  // The answer to a request is about the paper that was open when it was sent. False when another one is open now: the
  // caller then stops, and that paper isn't touched.
  async function take(answer) {
    const id = ed.id, d = await answer;
    if (ed.id !== id) return false;
    ed.data = d;
    return true;
  }

  // ----- code editor: CodeMirror when it loaded, a plain textarea otherwise -----
  let cm = null, settingText = false, visual = null;
  function initCodeEditor() {
    if (cm) return;
    if (!window.CodeMirror) { window.addEventListener("load", initCodeEditor, { once: true }); return; }
    const host = document.querySelector(".src-body");
    cm = window.CodeMirror(host, {
      lineNumbers: true, lineWrapping: true, matchBrackets: true, mode: "stex", indentUnit: 2, tabSize: 2,
      screenReaderLabel: "File contents", inputStyle: "contenteditable", spellcheck: false,
      extraKeys: {
        "Ctrl-S": () => saveOrCompile(), "Cmd-S": () => saveOrCompile(),
        "Ctrl-Enter": () => saveOrCompile(), "Cmd-Enter": () => saveOrCompile(),
        "Ctrl-J": () => syncToPdf(), "Cmd-J": () => syncToPdf(),
        "Alt-V": () => setMode(ed.mode === "visual" ? "code" : "visual"),
      },
    });
    if (window.PSVisual) visual = window.PSVisual(cm, {
      imageUrl: figureUrl, onCiteHover: showCiteCard,
      openFile: (p) => { if (fileInfo(p)) openFile(p); else flashPill(`${p} is not in the project.`); },
    });
    cm.on("change", () => { if (!settingText) onEdited(); });
    cm.on("cursorActivity", () => {
      if (ev.jumping) { $("selMenu").hidden = true; return; }   // a jump from the Evidence tab is not a selection for the chat
      const raw = cm.getSelection(), s = raw.trim();
      if (s) {   // where the selection is (UTF-16 offsets in the source, Code and Visual view alike)
        const a = cm.indexFromPos(cm.getCursor("from")) + (raw.length - raw.trimStart().length);
        setSelection(s, ed.open, { a, b: a + s.length });
      }
      placeSelMenu();
    });
    cm.on("scroll", () => { $("selMenu").hidden = true; });
    cm.on("cursorActivity", () => evAtCursor());
    // Take over from the plain textarea (the scripts may arrive after a file was opened)
    const ta = $("texEdit");
    settingText = true; cm.setValue(ta.value); cm.clearHistory(); settingText = false;
    if (ed.open) editor.mode(ed.open);
    cm.getWrapperElement().hidden = ta.hidden;
    ta.hidden = true;
    applyMode();
  }

  // ----- Visual / Code view of .tex files -----
  ed.mode = store.get("editor_view") === "code" ? "code" : "visual";
  const isTexFile = (p) => !!p && p.toLowerCase().endsWith(".tex");
  function setMode(m) {
    ed.mode = m; store.set("editor_view", m);
    applyMode();
    renderReview();
  }
  function applyMode() {
    const tex = isTexFile(ed.open) && !!fileInfo(ed.open)?.editable;
    $("modeSeg").hidden = !tex || !visual;
    document.querySelectorAll("#modeSeg [data-mode]").forEach(b => b.setAttribute("aria-selected", String(b.dataset.mode === ed.mode)));
    if (visual) visual.setOn(tex && ed.mode === "visual");
  }
  document.querySelectorAll("#modeSeg [data-mode]").forEach(b => b.addEventListener("click", () => setMode(b.dataset.mode)));
  // a figure in the readable view: the project's image file (stable URL, so it isn't reloaded on every keystroke)
  function figureUrl(name) {
    const base = ed.data?.main.includes("/") ? ed.data.main.slice(0, ed.data.main.lastIndexOf("/") + 1) : "";
    for (const stem of [name, base + name]) {
      for (const ext of ["", ".png", ".jpg", ".jpeg", ".gif", ".webp"]) {
        const f = fileInfo(stem + ext);
        if (f && f.kind === "image") return `/api/projects/${ed.id}/raw?path=${encodeURIComponent(f.path)}&s=${f.size}`;
      }
    }
    return null;
  }
  // ----- left pane: Files or Outline (sections, figures, tables, words, pages) -----
  function setLeft(which) {
    ed.left = which;
    document.querySelectorAll("#leftSeg [data-left]").forEach(b => b.setAttribute("aria-selected", String(b.dataset.left === which)));
    $("tree").hidden = which !== "files"; $("filesFoot").hidden = which !== "files";
    $("outline").hidden = which !== "outline";
    $("evidencePane").hidden = which !== "evidence"; $("issuesPane").hidden = which !== "issues"; $("reviewsPane").hidden = which !== "reviews";
    $("edGrid").dataset.left = which;
    $("newFileBtn").hidden = $("newFolderBtn").hidden = $("uploadBtn").hidden = $("refreshFilesBtn").hidden = which !== "files";
    if (which === "outline") loadOutline();
    if (which === "evidence") loadEvidence();
    if (which === "issues") loadIssues();
    if (which === "reviews") loadReviews();
  }
  document.querySelectorAll("#leftSeg [data-left]").forEach(b => b.addEventListener("click", () => setLeft(b.dataset.left)));
  async function loadOutline() {
    if (!ed.id || ed.left !== "outline") return;
    let o;
    try { o = await apiGet("/outline"); } catch (err) { $("outlineMeter").textContent = err.message; return; }
    const labels = ed.docinfo?.labels || {}, pages = ed.pdf?.doc?.numPages || 0;
    const lim = o.limit;
    const over = lim && pages > lim.pages;
    $("outlineMeter").innerHTML = "";
    $("outlineMeter").append(`${o.words.toLocaleString()} words` + (pages ? ` · ${pages} PDF page${pages > 1 ? "s" : ""}` : ""));
    if (lim) {
      const s = document.createElement("span"); s.className = over ? "meter-warn" : "meter-note";
      s.textContent = over ? `Over the limit? ${lim.note}` : lim.note;
      $("outlineMeter").append(document.createElement("br"), s);
    }
    const ul = $("outlineList"); ul.innerHTML = "";
    const counters = { figure: 0, table: 0 };
    for (const it of o.items) {
      const li = document.createElement("li"), b = document.createElement("button"); b.type = "button";
      b.className = `ol-${it.kind}`;
      b.style.paddingLeft = `${10 + Math.max(0, (it.level || 3) - 1) * 14}px`;
      let label = it.title || "(untitled)";
      if (!it.level) {
        counters[it.kind] += 1;
        const n = (it.label && labels[it.label]) || counters[it.kind];
        label = `${it.kind === "figure" ? "Figure" : "Table"} ${n}${it.title ? ": " + it.title : ""}`;
      }
      const t = document.createElement("span"); t.className = "ol-title"; t.textContent = label; b.appendChild(t);
      if (it.level) { const w = document.createElement("span"); w.className = "ol-words"; w.textContent = it.words.toLocaleString(); w.title = "words in this section"; b.appendChild(w); }
      b.title = `${it.file}, line ${it.line}`;
      b.addEventListener("click", async () => {
        await openFile(it.file, { line: it.line });
        if (ed.data.pdf && fileInfo(it.file)?.kind === "tex") setTimeout(() => syncToPdf(), 120);
      });
      li.appendChild(b); ul.appendChild(li);
    }
    if (!o.items.length) ul.innerHTML = '<li class="ol-empty">No sections yet.</li>';
  }


  // ----- Issues: what is wrong with the paper, its layout and the venue's rules (workspace/issues.py) -----
  const is = { data: null, open: null, seq: 0, key: "", timer: null, busy: "" };
  const IS_CAUSE = { setup: "Your setup", paper: "Paper", venue: "Venue rule", model: "AI model", service: "Online service", app: "PaperScriptor" };
  const isPlural = (n, one, many = one + "s") => `${n} ${n === 1 ? one : many}`;
  function isReset() {
    clearTimeout(is.timer);
    Object.assign(is, { data: null, open: null, key: "", busy: "" }); is.seq++;
    $("isGuideText").value = ""; renderIssues();
  }
  // a new version or a new PDF: list again, a little later so typing bursts merge. The badge needs it on every tab
  function isAfterChange() {
    const c = ed.data.compile, key = [ed.data.version, ed.data.main, ed.data.pdf_mtime, c?.version, (c?.problems || []).length].join("|");
    if (key === is.key || ed.compiling) return;
    is.key = key; clearTimeout(is.timer);
    is.timer = setTimeout(loadIssues, 600);
  }
  async function loadIssues() {
    if (!ed.id || is.busy) return;
    clearTimeout(is.timer);
    const seq = ++is.seq;
    if (!is.data) $("isSummary").textContent = "Checking…";
    try { const d = await apiGet("/issues"); if (seq === is.seq) { is.data = d; renderIssues(); } }
    catch (err) { if (seq === is.seq) $("isSummary").textContent = netMessage(err); }
  }
  // one job at a time: fixing, switching the version, asking the model. label: what the summary says meanwhile
  async function isRun(label, job) {
    if (is.busy || ed.busy || ed.compiling) { flashPill("Wait until the current step is done."); return; }
    if (!(await settle())) return;
    const id = ed.id, before = document.activeElement?.id;
    is.busy = label; is.seq++; renderIssues();
    let failed = "";
    try { await job(id); } catch (err) { failed = netMessage(err); }
    if (ed.id !== id) return;
    is.busy = ""; renderIssues();
    if (before) $(before)?.focus();
    if (failed) $("isSummary").textContent = failed; else await loadIssues();
  }
  async function isTakeProject(id, d) {      // the server changed the paper: show the new files and PDF
    if (ed.id !== id) return;
    ed.data = d; renderEditor(); await refreshOpen(); loadDocInfo();      // text typed meanwhile stays, and is merged when it is saved
  }
  function isFix(ids) {
    return isRun(ids ? "Fixing…" : "Fixing and compiling…", async id => {
      const d = await api("/fix", ids ? { ids } : {});
      await isTakeProject(id, d);
      if (d.fixed?.length) flashPill(`Fixed: ${d.fixed.join("; ")}`);
    });
  }
  function isAskChat(list) {
    send("Fix these issues in the paper:\n" + list.map(i => `- ${i.file ? `${i.file}${i.line ? ` line ${i.line}` : ""}: ` : ""}${i.what} ${i.fix}`).join("\n"));
  }
  function renderIssues() {
    const d = is.data, n = d?.must || 0, b = $("isBadge");
    b.hidden = !n; b.textContent = n || ""; b.title = n ? `${n} to fix before submission` : "";
    $("isTabSr").textContent = n ? `, ${n} to fix` : "";
    const busy = !!is.busy;
    for (const x of ["isFixAll", "isReview", "isSources", "isGaps", "isPlan", "isGuideSave", "isCompile"]) $(x).disabled = busy;
    $("isVersion").querySelectorAll("button").forEach(x => { x.disabled = busy; x.setAttribute("aria-pressed", String(d?.version === x.dataset.version)); });
    const list = $("isList"); list.innerHTML = "";
    if (busy) $("isSummary").textContent = is.busy;
    if (!d) { for (const x of ["isVersion", "isStale", "isGuide", "isFixAll", "isReview", "isSources", "isSrc", "isGaps", "isGap", "isFile", "isNotPaper"]) $(x).hidden = true; $("isVenue").textContent = ""; return; }
    $("isVenue").textContent = d.venue || "No venue rules yet";
    $("isVersion").hidden = !d.version;
    $("isStale").hidden = d.compiled || !ed.data?.latex.engine;
    $("isFixAll").hidden = !d.fixable; $("isFixAll").textContent = `Fix ${d.fixable} automatically`;
    $("isReview").hidden = !d.guidelines; $("isReview").textContent = d.reviewed ? "Check the writing again" : "Check the writing";
    $("isGuide").hidden = d.builtin;
    isRenderFile(); isRenderSources(d.sources); isRenderGaps(d.gaps);
    $("isGuideNote").textContent = d.guidelines ? "Saved. Paste new text to replace them."
      : "PaperScriptor has no rules for this venue. With its guidelines, Check the writing reads the rules from them.";
    if (!busy) {
      const pages = d.pages && d.limit ? ` ${d.pages} of ${isPlural(d.limit, "page")} used.` : "";
      const head = d.must ? `${isPlural(d.must, "issue")} to fix before submission` + (d.should ? `, ${d.should} to look at.` : ".")
        : d.should ? `Nothing blocks the submission. ${isPlural(d.should, "thing")} to look at.`
        : !d.compiled ? "No issues in the text."
        : d.rules ? `Ready: the paper passes the ${isPlural(d.rules, "rule")} checked here.` : "No issues found.";
      $("isSummary").textContent = head + pages + (d.verdict ? ` ${d.verdict}` : "");
    }
    for (const i of d.issues) list.appendChild(isItem(i));
  }
  // which file the list is about, and what the open file is when it isn't part of it (filekind.py)
  function isRenderFile() {
    const d = is.data, line = $("isFile"), box = $("isNotPaper");
    line.hidden = !d; box.hidden = !d || d.kind === "paper"; if (!d) return;
    const f = d.files[ed.open], label = d.files[d.main]?.label;
    line.textContent = `Checked: ${d.main}` + (d.kind === "paper" ? " and the files it reads." : ".");
    if (f && !f.used && f.kind !== "other") {
      line.textContent += f.kind === "paper" ? ` ${ed.open} is another paper, so it isn't in this list.`
        : f.kind === "latex" ? ` ${ed.open} isn't used by it, so it isn't in this list.`
        : ` ${ed.open} looks like ${f.label}, not the paper, so it isn't in this list.`;
    }
    if (box.hidden) return;
    const papers = d.papers.filter(p => p !== d.main), say = document.createElement("span");
    say.textContent = `The main file, ${d.main}, looks like ${label}. So its title, abstract and sections aren't checked, and neither are the venue's rules. `
      + (papers.length ? "Choose the paper as the main file to check it: " : "If it is the paper, give it a title and an abstract.");
    box.replaceChildren(say, ...papers.slice(0, 4).flatMap(p => { const b = makeBtn(p, () => setMain(p)); b.className = "btn-sm"; b.disabled = !!is.busy; return [b, " "]; }));
  }
  // every sentence that cites something, with the words of the source that decide it
  const SRC_VERDICT = { supports: "Supported", partly: "Says less", contradicts: "Says the opposite", unrelated: "Another topic", unclear: "Not in the abstract", no_abstract: "No abstract", "": "Not checked" };
  function isRenderSources(s) {
    const n = s?.counts || {}, all = s?.places.length || 0;
    $("isSources").hidden = !all; $("isSources").textContent = s?.checked ? "Check the sources again" : "Check the sources";
    $("isSrc").hidden = !s?.checked; if (!s?.checked) return;
    const read = (n.unclear || 0) + (n.no_abstract || 0);
    $("isSrcSum").textContent = `Sources: ${n.supports || 0} of ${isPlural(all, "citation")} supported by the abstract` + (read ? `, ${read} to check in the paper itself` : "") + (n.new ? `, ${n.new} not checked` : "");
    const ul = $("isSrcList"); ul.innerHTML = "";
    const order = ["contradicts", "unrelated", "partly", "unclear", "no_abstract", "", "supports"];
    for (const p of [...s.places].sort((a, b) => order.indexOf(a.verdict) - order.indexOf(b.verdict))) {
      const li = document.createElement("li"), top = document.createElement("span"), what = document.createElement("b"), go = makeBtn(`${p.file}:${p.line}`, () => openFile(p.file, { line: p.line, quiet: isSmall() }));
      what.textContent = SRC_VERDICT[p.verdict]; go.className = "ev-rf-where"; top.append(what, ` · ${p.key} `, go); li.appendChild(top);
      const t = document.createElement("span"); t.textContent = p.text; li.appendChild(t);
      if (p.quote) { const q = document.createElement("blockquote"); q.className = "is-rule"; q.textContent = p.quote; li.appendChild(q); }
      ul.appendChild(li);
    }
  }
  const GAP_EFFORT = { analysis: "from what you have", evaluation: "an evaluation run", training: "a training run" };
  const GAP_TELL = { claim: "Reword the claim", unnamed: "Report them", have: "Put them in the paper" };
  function isRenderGaps(g) {
    $("isGaps").hidden = !g; $("isGaps").textContent = g?.checked ? "Look for missing experiments again" : "Find missing experiments";
    const box = $("isGap"), was = !box.hidden; box.hidden = !g?.gaps.length && !g?.checked; if (box.hidden) return;
    if (!was) box.open = g.open > 0 && g.open < 6;
    const skipped = g.gaps.length - g.open;
    $("isGapSum").textContent = `Missing experiments: ${g.open || "none found"}` + (skipped ? `, ${skipped} not needed` : "");
    $("isGapNote").textContent = g.results ? "" : "Add your results in the Evidence tab, and missing runs, seeds and measures are listed here too.";
    $("isPlan").hidden = !g.rows; $("isPlan").textContent = `Plan of the runs (${isPlural(g.rows, "row")})`;
    const ul = $("isGapList"), el = (tag, text, cls) => { const e = document.createElement(tag); if (text) e.textContent = text; if (cls) e.className = cls; return e; };
    ul.innerHTML = "";
    for (const x of g.gaps) {
      const li = el("li"), row = el("div", "", "is-buttons");
      if (x.status === "skipped") {
        li.append(el("span", x.what, "ev-note")); row.append(makeBtn("Needed after all", () => isSkip(x, false))); li.append(row); ul.append(li); continue;
      }
      const top = el("span"); top.append(el("b", x.status === "have" ? "Results are in" : x.what));
      if (GAP_EFFORT[x.effort] && x.status === "open") top.append(` · ${GAP_EFFORT[x.effort]}`);
      if (x.file) { const go = makeBtn(`${x.file}:${x.line}`, () => openFile(x.file, { line: x.line, quiet: isSmall() })); go.className = "ev-rf-where"; top.append(" ", go); }
      li.append(top);
      if (x.claim) li.append(el("blockquote", x.claim, "is-rule"));
      li.append(el("span", x.status === "have" ? "Your results now have what this passage needs. Put them in the paper." : x.do));
      row.append(makeBtn(GAP_TELL[x.status === "have" ? "have" : x.kind] || "Name it as a limitation", () => { if (is.busy) return; send(x.tell); }), makeBtn("Not needed", () => isSkip(x, true)));
      li.append(row); ul.append(li);
    }
  }
  const isSkip = (g, skip) => isRun("Saving…", () => api(`/gaps/${g.id}`, { skip }, "PUT"));
  function isItem(i) {
    const el = (tag, cls, text) => { const e = document.createElement(tag); e.className = cls; if (text != null) e.textContent = text; return e; };
    const li = el("li", `ev-item is-${i.level}`), b = el("button", "ev-row"), open = is.open === i.id;
    b.type = "button"; b.setAttribute("aria-expanded", String(open));
    const icon = el("span", "ev-icon", i.level === "must" ? "!" : "?"); icon.setAttribute("aria-hidden", "true");
    const main = el("span", "ev-main"), top = el("span", "ev-top");
    top.append(el("span", "ev-status", IS_CAUSE[i.cause] || i.cause));
    if (i.level === "should") top.append(el("span", "ev-where", "worth a look"));
    if (i.file) top.append(el("span", "ev-where", i.file + (i.line ? `:${i.line}` : "")));
    main.append(top, el("span", "is-what", i.what), el("span", "ev-expl", i.fix));
    b.append(icon, main); li.appendChild(b);
    b.addEventListener("click", async () => {
      is.open = open ? null : i.id; renderIssues();
      $("isList").querySelector('[aria-expanded="true"]')?.focus();
      if (!open && i.file && fileInfo(i.file)) await openFile(i.file, { line: i.line, quiet: isSmall() });
    });
    if (!open) return li;
    const box = el("div", "ev-detail"), row = el("div", "is-buttons");
    if (i.rule) box.append(el("p", "ev-src-cap", `From the ${is.data.venue || "venue"} guidelines:`), el("blockquote", "is-rule", i.rule));
    const add = (text, run, solid) => { const x = makeBtn(text, run); x.className = `btn-sm${solid ? " btn-solid" : ""}`; x.disabled = !!is.busy; row.appendChild(x); };
    if (i.auto) add("Fix this", () => isFix([i.id]), true);
    if (i.tab) add("Open Evidence", () => setLeft(i.tab));
    if (i.kind === "picture") add("Upload figures", () => { $("figUploadInput").value = ""; $("figUploadInput").click(); });
    else if (!i.auto && !i.tab && i.file && ["paper", "venue"].includes(i.cause)) add("Ask the chat to fix this", () => isAskChat([i]));
    if (row.children.length) box.appendChild(row);
    if (box.children.length) li.appendChild(box);
    return li;
  }
  $("isFixAll").addEventListener("click", () => isFix(null));
  $("isCompile").addEventListener("click", () => $("compileBtn").click());
  $("isVersion").querySelectorAll("button").forEach(b => b.addEventListener("click", () => {
    if (b.dataset.version !== is.data?.version) isRun("Switching the version…", async id => isTakeProject(id, await api("/paper-version", { version: b.dataset.version })));
  }));
  $("isReview").addEventListener("click", () => isRun("The model is reading the paper against the guidelines…", async () => {
    const d = await api("/issues/review", { model: $("edModel").value.trim(), reasoning: $("edReasoning").value, api_key: $("api_key").value.trim() || store.get("api_key") || "" });
    if (d.cost) { ed.data.cost += d.cost; renderEditor(); }
  }));
  $("isSources").addEventListener("click", () => isRun("Looking up the cited papers…", async id => {
    const tick = setInterval(async () => {      // what it is doing: a long list takes a minute or two
      const s = await apiGet("/chat/status").catch(() => ({}));
      if (is.busy && ed.id === id && s.busy) $("isSummary").textContent = is.busy = s.stage;
    }, 1200);
    try {
      const d = await api("/sources", { model: $("edModel").value.trim(), reasoning: $("edReasoning").value, api_key: $("api_key").value.trim() || store.get("api_key") || "" });
      if (d.cost) { ed.data.cost += d.cost; renderEditor(); }
    } finally { clearInterval(tick); }
  }));
  $("isGaps").addEventListener("click", () => isRun("Reading the paper as a reviewer would…", async () => {
    const d = await api("/gaps", { model: $("edModel").value.trim(), reasoning: $("edReasoning").value, api_key: $("api_key").value.trim() || store.get("api_key") || "" });
    if (d.cost) { ed.data.cost += d.cost; renderEditor(); }
    $("isGap").open = true;
  }));
  $("isPlan").addEventListener("click", () => isRun("Writing the plan…", async () => {
    for (const f of (await apiGet("/gaps/plan")).files) {
      const a = document.createElement("a"); a.download = f.name; a.href = URL.createObjectURL(new Blob([f.text], { type: "text/csv" }));
      a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 10000);
    }
  }));
  $("isGuide").addEventListener("submit", e => {
    e.preventDefault();
    const text = $("isGuideText").value;
    if (!text.trim() && !(is.data?.guidelines && confirm("Remove the saved guidelines?"))) return;
    isRun("Saving…", async () => { await api("/guidelines", { text }); $("isGuideText").value = ""; });
  });

  // ----- Reviews: one point of a reviewer at a time, with its reply and its change (workspace/reviews.py) -----
  const rv = { data: null, open: null, seq: 0, version: null, busy: "", stop: false };
  const RV_STATUS = { open: "Open", yours: "Needs you", check: "Check the reply", answered: "Answered", done: "Done" };
  const RV_ICON = { open: "", yours: "!", check: "?", answered: "✓", done: "✓" };
  function rvReset() { Object.assign(rv, { data: null, open: null, version: null, busy: "" }); rv.seq++; $("rvText").value = ""; renderReviews(); }
  // the replies are compared with the paper, so a new version can make one untrue
  function rvAfterChange() {
    if (ed.data.version === rv.version) return;
    rv.version = ed.data.version;
    if (!rv.busy) loadReviews();
  }
  async function loadReviews() {
    if (!ed.id || rv.busy) return;
    const seq = ++rv.seq;
    try { const d = await apiGet("/reviews"); if (seq === rv.seq) { rv.data = d; renderReviews(); } }
    catch (err) { if (seq === rv.seq) $("rvSummary").textContent = netMessage(err); }
  }
  async function rvCall(method, path, body) {
    const r = await fetch(`/api/projects/${ed.id}/reviews${path}`, { method, headers: { "Content-Type": "application/json" }, body: body && JSON.stringify(body) });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof d.detail === "string" ? d.detail : "Something went wrong.");
    return d;
  }
  async function rvDo(label, job) {      // one change to the list; what fails is said above it
    if (rv.busy) return;
    const id = ed.id, focus = document.activeElement?.id;
    rv.busy = label; rv.seq++; renderReviews();
    let failed = "";
    try { const d = await job(); if (ed.id === id && d) rv.data = d; } catch (err) { failed = netMessage(err); }
    if (ed.id !== id) return;
    rv.busy = ""; renderReviews();
    if (focus) $(focus)?.focus();
    if (failed) $("rvSummary").textContent = failed;
  }
  async function rvAnswer(points, note) {
    if (rv.busy || ed.busy || ed.compiling) { flashPill("Wait until the current step is done."); return; }
    const id = ed.id;
    rv.stop = false;
    for (const [n, p] of points.entries()) {
      rv.busy = points.length > 1 ? `Answering point ${n + 1} of ${points.length}…` : "Writing the reply…"; rv.open = p.id; renderReviews();
      const d = await send(`Answer ${p.label}: ${p.ask}${note ? `\n\n${note}` : ""}`, { path: `/reviews/${p.id}/answer`, body: { note, edit: $("rvEdit").checked } });
      if (ed.id !== id) return;
      if (d?.reviews) rv.data = d.reviews;
      if (!d || rv.stop) break;
    }
    rv.busy = ""; await loadReviews();
  }
  function renderReviews() {
    const d = rv.data, busy = !!rv.busy, n = d?.points.length || 0, c = d?.counts || {}, todo = (c.open || 0) + (c.yours || 0) + (c.check || 0), b = $("rvBadge");
    b.hidden = !todo; b.textContent = todo || ""; b.title = todo ? `${isPlural(todo, "point")} to answer` : "";
    $("rvTabSr").textContent = todo ? `, ${todo} to answer` : "";
    $("rvActions").hidden = $("rvEditRow").hidden = $("rvClear").hidden = !n;
    for (const x of ["rvAll", "rvMd", "rvTex", "rvAdd", "rvFile", "rvClear"]) $(x).disabled = busy;
    $("rvAll").hidden = !c.open; $("rvAll").textContent = `Answer ${isPlural(c.open || 0, "open point")}`;
    $("rvFormNote").textContent = n ? "More reviews are added to the list." : "Each point becomes one entry. The reviews stay on this computer, outside the paper's files; the chat's model reads them to find the points.";
    $("rvSummary").textContent = busy ? rv.busy : !n ? "Paste the reviews to answer them point by point."
      : todo ? `${(c.answered || 0) + (c.done || 0)} of ${isPlural(n, "point")} answered.` + (c.yours ? ` ${c.yours} ${c.yours === 1 ? "needs" : "need"} something from you.` : "") + (c.check ? ` ${isPlural(c.check, "reply", "replies")} to check.` : "")
      : `All ${isPlural(n, "point")} answered. Read the replies once more before you send them.`;
    const list = $("rvList"), scroll = $("reviewsPane").scrollTop; list.innerHTML = "";
    let ul = null, who = "";
    for (const p of d?.points || []) {
      if (p.reviewer !== who) {
        who = p.reviewer;
        const h = document.createElement("h3"), t = document.createElement("span"), len = document.createElement("span"), mine = d.points.filter(x => x.reviewer === who);
        h.className = "rv-who"; t.textContent = who; len.className = "ev-where"; len.textContent = `${mine.reduce((a, x) => a + x.reply.length, 0).toLocaleString()} characters`;
        const copy = makeBtn("Copy", () => navigator.clipboard.writeText(rvText(mine)).then(() => flashPill(`The answer to ${mine[0].reviewer} is copied.`)));
        copy.className = "btn-sm"; copy.setAttribute("aria-label", `Copy the answer to ${who}`); copy.disabled = !mine.some(x => x.reply);
        h.append(t, len, copy); ul = document.createElement("ul"); ul.className = "ev-list"; ul.setAttribute("aria-label", who); list.append(h, ul);
      }
      ul.appendChild(rvItem(p));
    }
    const left = d?.left || [];
    $("rvLeft").hidden = !left.length; $("rvLeftSum").textContent = `${isPlural(left.length, "passage")} with nothing to answer`;
    $("rvLeftList").innerHTML = "";
    for (const p of left) {
      const li = document.createElement("li"), t = document.createElement("span"), add = makeBtn("Answer this too", () => rvDo("Adding…", () => rvCall("POST", `/passages/${p.n}`)));
      t.textContent = `${p.reviewer}${p.part ? `, ${p.part.toLowerCase()}` : ""}: ${p.text}`; add.className = "btn-sm"; add.disabled = busy; li.append(t, add); $("rvLeftList").appendChild(li);
    }
    $("reviewsPane").scrollTop = scroll;
  }
  const rvText = points => points.map((p, i) => `**Point ${i + 1}.** ${p.ask}\n\n${p.reply || "(No reply yet.)"}${p.places.length ? `\n\n*Changed in: ${p.places.join("; ")}.*` : ""}`).join("\n\n");
  function rvItem(p) {
    const el = (tag, cls, text) => { const e = document.createElement(tag); e.className = cls; if (text != null) e.textContent = text; return e; };
    const li = el("li", `ev-item rv-${p.status}`), b = el("button", "ev-row"), open = rv.open === p.id;
    b.type = "button"; b.id = `rv-${p.id}`; b.setAttribute("aria-expanded", String(open));
    const icon = el("span", "ev-icon", RV_ICON[p.status]); icon.setAttribute("aria-hidden", "true");
    const main = el("span", "ev-main"), top = el("span", "ev-top");
    top.append(el("span", "ev-status", RV_STATUS[p.status]), el("span", "ev-where", p.kind === "other" ? "" : p.kind));
    main.append(top, el("span", "is-what", p.ask)); b.append(icon, main); li.appendChild(b);
    b.addEventListener("click", () => { rv.open = open ? null : p.id; renderReviews(); $(`rv-${p.id}`)?.focus(); });
    if (!open) return li;
    const box = el("div", "ev-detail"), busy = !!rv.busy;
    box.append(el("blockquote", "is-rule rv-quote", p.quote));
    if (p.needs) box.append(el("p", "rv-warn", `Only you can give this: ${p.needs}`));
    const rf = el("div", "rv-field"), rl = el("label", "", "Your reply"), t = el("textarea", ""); rl.htmlFor = t.id = `rvReply-${p.id}`; t.value = p.reply; t.disabled = busy; t.rows = 3;
    t.placeholder = "Write it yourself, or let the model write it";
    t.addEventListener("change", () => rvDo("Saving…", () => rvCall("PUT", `/${p.id}`, { reply: t.value })));
    rf.append(rl, t); box.append(rf);
    for (const x of p.problems) box.append(el("p", "rv-warn", `${x.what} ${x.fix}`));
    if (p.places.length) box.append(el("p", "ev-note", `Changed in: ${p.places.join("; ")}`));
    const f = el("div", "rv-field"), l = el("label", "", "What should the reply say? (optional)"), note = el("input", ""); l.htmlFor = note.id = `rvNote-${p.id}`; note.type = "text"; note.disabled = busy;
    note.placeholder = "For example: we disagree, see Table 2";
    note.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); rvAnswer([p], note.value.trim()); } });
    f.append(l, note); box.append(f);
    const row = el("div", "is-buttons");
    const add = (text, run, solid) => { const x = makeBtn(text, run); x.className = `btn-sm${solid ? " btn-solid" : ""}`; x.disabled = busy; row.appendChild(x); };
    add(p.reply ? "Write it again" : "Write the reply", () => rvAnswer([p], note.value.trim()), !p.reply);
    if (p.reply && p.status !== "done") add("Done", () => rvDo("Saving…", () => rvCall("PUT", `/${p.id}`, { done: true })), true);
    if (p.status === "done") add("Not done", () => rvDo("Saving…", () => rvCall("PUT", `/${p.id}`, { done: false })));
    add("Nothing to answer", () => { if (!p.reply || confirm("Remove this point and its reply?")) rvDo("Removing…", () => rvCall("DELETE", `/${p.id}`)); });
    box.appendChild(row); li.appendChild(box);
    return li;
  }
  $("rvAll").addEventListener("click", () => {
    const open = rv.data.points.filter(p => p.status === "open");
    if (open.length < 2 || confirm(`Answer ${open.length} points? The model is asked once for each. You can stop in the chat.`)) rvAnswer(open, "");
  });
  for (const [id, fmt] of [["rvMd", "md"], ["rvTex", "tex"]]) $(id).addEventListener("click", () => { location.href = `/api/projects/${ed.id}/reviews/letter?fmt=${fmt}`; });
  $("rvForm").addEventListener("submit", e => {
    e.preventDefault();
    if (!$("rvText").value.trim()) { $("rvText").focus(); return; }
    rvDo("Reading the reviews…", async () => {
      const d = await rvCall("POST", "", { text: $("rvText").value, model: $("edModel").value.trim(), reasoning: $("edReasoning").value, api_key: $("api_key").value.trim() || store.get("api_key") || "" });
      $("rvText").value = ""; if (d.cost) { ed.data.cost += d.cost; renderEditor(); }
      return d;
    });
  });
  $("rvFile").addEventListener("click", () => { $("rvFileInput").value = ""; $("rvFileInput").click(); });
  $("rvFileInput").addEventListener("change", e => rvDo("Reading the file…", async () => {
    const d = await extractFile(e.target.files[0]); $("rvText").value = [$("rvText").value.trim(), d.text].filter(Boolean).join("\n\n");
  }));
  $("rvClear").addEventListener("click", () => { if (confirm("Remove all reviews and replies of this project? Changes to the paper stay.")) rvDo("Removing…", () => rvCall("DELETE", "")); });

  // ----- figures and tables made from the results (workspace/live.py): pick what to show, see it, add it -----
  const fig = { have: null, kind: "figure", path: "", spec: null, caption: "", seq: 0, timer: null, busy: false, touched: false };
  const FIG_CHARTS = { bar: "Bars", dot: "Dots with intervals", line: "Lines over time", strip: "Every run", heatmap: "Heatmap" };
  const FIG_STYLES = { clean: "Clean", journal: "Journal (the paper's serif font)", mono: "Black and white" };
  const FIG_WIDTHS = { column: "One column", text: "Text width (one-column paper)", full: "Both columns" };
  async function figOpen() {
    try { fig.have = await apiGet("/live"); } catch (err) { $("evSummary").textContent = netMessage(err); return; }
    if (!fig.have.measures.length) { $("evSummary").textContent = "Add your results first: figures and tables are drawn from them."; return; }
    fig.kind = "figure"; figStart(""); $("figPick")?.focus();
  }
  function figClose() { fig.have = null; fig.seq++; clearTimeout(fig.timer); $("evLive").hidden = true; $("evLive").innerHTML = ""; $("evFigures").focus(); }
  // a new one starts with a choice that works: the first measure, models compared, one value for every other column
  function figStart(path) {
    const h = fig.have, item = h.items.find(i => i.path === path);
    fig.path = path; fig.caption = ""; fig.touched = false;
    if (item) { fig.kind = item.kind; fig.spec = structuredClone(item.spec); }
    else {
      const cols = figColumns(), x = cols.includes("model") ? "model" : cols[0] || h.repeats[0];
      fig.spec = fig.kind === "figure" ? { chart: "bar", measure: h.measures[0].id, x } : { measures: h.measures.slice(0, 3).map(m => m.id), rows: x };
    }
    figRender(); figPreview();
  }
  // columns with one value say nothing in a figure
  const figColumns = () => Object.keys(fig.have.columns).filter(c => !fig.have.repeats.includes(c) && (fig.have.columns[c].length > 1 || c === "model"));
  function figUsed() { const s = fig.spec; return (fig.kind === "figure" ? [s.x, s.color] : [s.rows, s.columns]).filter(Boolean); }
  function figWhere() {       // every column that isn't shown needs one value, or several results fit one mark
    const where = { ...(fig.spec.where || {}) }, used = figUsed();
    for (const c of figColumns()) {
      if (used.includes(c)) { if (!Array.isArray(where[c])) delete where[c]; }
      else if (!where[c] && fig.have.columns[c].length > 1) where[c] = fig.have.columns[c][0];
    }
    if (Object.keys(where).length) fig.spec.where = where; else delete fig.spec.where;
  }
  function figRender() {
    const box = $("evLive"), h = fig.have, s = fig.spec, focus = document.activeElement?.id; figWhere();
    box.hidden = false; box.innerHTML = "";
    const cap = t => t[0].toUpperCase() + t.slice(1).replace(/_/g, " ");
    const pick = (id, label, options, value, set) => {
      const row = document.createElement("div"), l = document.createElement("label"), sel = document.createElement("select");
      row.className = "ev-map-row"; l.htmlFor = sel.id = id; l.textContent = label;
      for (const [v, t] of options) { const o = document.createElement("option"); o.value = v; o.textContent = t; o.selected = v === (value ?? ""); sel.appendChild(o); }
      sel.addEventListener("change", () => { set(sel.value); figRender(); figPreview(); });
      row.append(l, sel); box.appendChild(row);
    };
    const put = (key, v) => { if (v) s[key] = v; else delete s[key]; };
    // which way is better, once for the whole project: bold values, arrows and claims such as "outperforms" follow it
    const better = id => {
      const m = h.measures.find(x => x.id === id); if (!m) return;
      const from = { higher: "Higher (from its name)", lower: "Lower (from its name)" }[m.name_says] || "Not known: nothing is called the best";
      pick(`figBetter-${id}`, `Better ${m.label}`, [["auto", from], ["higher", "Higher"], ["lower", "Lower"], ["", "Neither"]], m.better ?? "auto", async v => {
        const before = m.better, paper = ed.id;
        m.better = v === "auto" ? null : v;
        try {
          if (!(await settle())) { m.better = before; figRender(); figPreview(); return; }
          const have = await api("/evidence/better", { measure: id, better: m.better }, "PUT");
          if (ed.id !== paper) return;
          ed.data = have.project;            // the tables that show it were written again, as one version
          if (fig.have) { fig.have = have; figPreview(); }
          renderEditor(); await refreshOpen();
          if (ed.data.latex.engine) compile();
          if (ev.report) evScan();
        } catch (err) {
          m.better = before;
          if (ed.id === paper && fig.have) { figRender(); figPreview(); }
          alert(netMessage(err));
        }
      });
    };
    const head = document.createElement("b"); head.textContent = "Figure or table from the results"; box.appendChild(head);
    pick("figPick", "Edit", [["", "New"], ...h.items.map(i => [i.path, i.out])], fig.path, v => figStart(v));
    if (!fig.path) pick("figKind", "Make a", [["figure", "Figure"], ["table", "Table"]], fig.kind, v => { fig.kind = v; figStart(""); });
    const cols = figColumns().map(c => [c, cap(c)]), all = [...cols, ...h.repeats.map(c => [c, cap(c)])], measures = h.measures.map(m => [m.id, m.label]);
    if (fig.kind === "figure") {
      pick("figChart", "Chart", h.charts.map(c => [c, FIG_CHARTS[c] || c]), s.chart || "bar", v => {
        s.chart = v;
        if (v === "heatmap" && !s.color) s.color = cols.map(c => c[0]).find(c => c !== s.x);
        if (v === "line") {                 // lines need numbers along the bottom
          const n = [...cols, ...all].map(c => c[0]).find(c => h.columns[c].every(x => x.trim() !== "" && !isNaN(x)));
          if (n && s.x !== n) { s.color = s.x; s.x = n; }
        }
        put("color", s.color);
      });
      pick("figMeasure", "Measure", measures, Array.isArray(s.measure) ? s.measure[0] : s.measure, v => { s.measure = v; });
      if (s.chart !== "line") [].concat(s.measure || []).forEach(better);
      pick("figX", s.chart === "line" ? "Along the bottom" : "Compare", s.chart === "line" ? all : cols, s.x || "model", v => { s.x = v; if (s.color === v) delete s.color; });
      pick("figColor", s.chart === "heatmap" ? "Against" : "Color by", [["", "Nothing"], ...cols.filter(c => c[0] !== s.x)], s.color, v => put("color", v));
    } else {
      const set = document.createElement("fieldset"), lg = document.createElement("legend"); set.className = "ev-map-set"; lg.textContent = "Measures"; set.appendChild(lg);
      const on = [].concat(s.measures || []);
      for (const [id, label] of measures) {
        const l = document.createElement("label"), c = document.createElement("input"), t = document.createElement("span"); l.className = "ev-map-check";
        c.type = "checkbox"; c.id = `figMeasure-${id}`; c.checked = on.includes(id); t.textContent = label; l.append(c, t); set.appendChild(l);
        c.addEventListener("change", () => { s.measures = measures.map(m => m[0]).filter(m => m === id ? c.checked : [].concat(s.measures || []).includes(m)); figRender(); figPreview(); });
      }
      box.appendChild(set);
      on.forEach(better);
      pick("figRows", "Rows", cols, s.rows || "model", v => { s.rows = v; if (s.columns === v) delete s.columns; });
      pick("figCols", "Columns", [["", "Measures only"], ...cols.filter(c => c[0] !== (s.rows || "model"))], s.columns, v => put("columns", v));
    }
    for (const c of figColumns().filter(c => !figUsed().includes(c) && h.columns[c].length > 1)) {
      pick(`figWhere-${c}`, cap(c), h.columns[c].map(v => [v, v]), String([].concat(s.where?.[c] ?? "")[0]), v => { s.where = { ...(s.where || {}), [c]: v }; });
    }
    if (fig.kind === "figure") {
      const marks = h.columns[s.color || s.x || "model"] || [];
      if (!["line", "heatmap"].includes(s.chart)) pick("figHigh", "Highlight", [["", "Nothing"], ...marks.map(v => [v, v])], s.highlight, v => put("highlight", v));
      pick("figStyle", "Style", h.styles.map(v => [v, FIG_STYLES[v] || v]), s.style || "clean", v => { s.style = v; });
      if (typeof (s.width || "") === "string") pick("figWidth", "Width", Object.entries(FIG_WIDTHS), s.width || "column", v => { s.width = v; });
    }
    if (!fig.path) {
      const row = document.createElement("div"), l = document.createElement("label"), i = document.createElement("input"); row.className = "ev-map-row";
      i.type = "text"; i.id = l.htmlFor = "figCaption"; l.textContent = "Caption"; i.value = fig.caption; i.placeholder = figTitle();
      i.addEventListener("input", () => { fig.caption = i.value; }); row.append(l, i); box.appendChild(row);
    }
    const view = document.createElement("div"); view.className = "fig-view"; view.id = "figView"; box.appendChild(view);
    const note = document.createElement("p"); note.className = "ev-note"; note.id = "figNote"; note.setAttribute("role", "status"); box.appendChild(note);
    const row = document.createElement("div"); row.className = "ev-actions-row";
    const ok = makeBtn(fig.path ? "Save" : "Add to the paper", figSave), no = makeBtn("Close", figClose);
    ok.className = "btn-sm btn-solid"; ok.id = "figSave"; ok.disabled = true; no.className = "btn-sm"; row.append(ok, no); box.appendChild(row);
    if (focus && box.querySelector(`[id="${CSS.escape(focus)}"]`)) $(focus).focus();
  }
  function figTitle() {
    const s = fig.spec, label = id => fig.have.measures.find(m => m.id === id)?.label || id;
    const only = Object.entries(s.where || {}).filter(([c]) => fig.have.columns[c]?.length > 1).map(([, v]) => [].concat(v).join(" and "));
    return `${[].concat(s.measure || s.measures || []).map(label).join(" and ")} by ${figUsed().join(" and ").replace(/_/g, " ")}` + (only.length ? ` on ${only.join(", ")}` : "");
  }
  function figPreview() {
    clearTimeout(fig.timer);
    const seq = ++fig.seq;
    fig.timer = setTimeout(async () => {
      let d;
      try { d = await api("/live/preview", { kind: fig.kind, spec: fig.spec }); }
      catch (err) { if (seq === fig.seq && $("figNote")) { $("figView").innerHTML = ""; $("figNote").textContent = netMessage(err); $("figSave").disabled = true; } return; }
      if (seq !== fig.seq || !$("figView")) return;
      const view = $("figView"); view.innerHTML = "";
      if (d.png) { const i = document.createElement("img"); i.src = `data:image/png;base64,${d.png}`; i.alt = `Preview: ${figTitle()}`; view.appendChild(i); }
      else {
        const t = document.createElement("table"); t.className = "ev-table";
        for (const r of d.heads) { const tr = t.insertRow(); for (const [text, span] of r) { const th = document.createElement("th"); th.scope = "col"; th.colSpan = span; th.textContent = text; tr.appendChild(th); } }
        for (const r of d.rows) { const tr = t.insertRow(); for (const x of r) { const td = tr.insertCell(); td.textContent = x.text; if (x.best) td.className = "fig-best"; } }
        view.appendChild(t);
      }
      $("figNote").textContent = d.note.replace(/\\([%_&#])/g, "$1").replace(/\$\\pm\$/g, "±").replace(/\$p \\geq 0.05\$/g, "p ≥ 0.05");
      $("figSave").disabled = fig.busy;
    }, 250);
  }
  async function figSave() {
    if (fig.busy || !(await settle())) return;
    fig.busy = true; $("figSave").disabled = true; $("figNote").textContent = "Saving…";
    const id = ed.id;
    try {
      const d = await api("/live", { kind: fig.kind, spec: fig.spec, path: fig.path, name: fig.caption.trim() || figTitle(), caption: fig.caption.trim() || figTitle() });
      if (ed.id !== id) return;
      ed.data = d; fig.busy = false; figClose(); renderEditor(); await refreshOpen();
      flashPill(`${d.made.out} saved. It follows your results from now on.`);
      if (ed.data.latex.engine) compile();
    } catch (err) { if ($("figNote")) $("figNote").textContent = netMessage(err); }
    fig.busy = false; if ($("figSave")) $("figSave").disabled = false;
  }
  $("evFigures").addEventListener("click", () => fig.have ? figClose() : figOpen());

  // ----- Evidence: every measured number checked against the project's results (verification/) -----
  const ev = { report: null, claims: [], filter: "problems", open: null, seq: 0, version: null, marks: [], timer: null,
               hasEvidence: false, preview: null, job: null, sources: [], refresh: null, refreshDone: null, refreshFor: "", refreshSeq: 0, runs: null, runsSeq: 0 };
  const EV_LABEL = { contradicted: "Contradicted", review: "Needs review", direct: "Verified", derived: "Verified" };
  const EV_ICON = { contradicted: "✕", review: "?", direct: "✓", derived: "✓" };
  const evFilters = [
    ["problems", "Problems", c => c.status === "contradicted" || c.status === "review"],
    ["contradicted", "Contradicted", c => c.status === "contradicted"],
    ["review", "Review", c => c.status === "review"],
    ["between", "Between parts", c => c.type === "consistency" && (c.status === "contradicted" || c.status === "review")],
    ["verified", "Verified", c => c.status === "direct" || c.status === "derived"],
    ["all", "All", () => true],
  ];
  // a statement that disagrees with another part of the paper, not with the results file
  function evLabel(c) { return c.type === "consistency" && c.status === "contradicted" ? "Disagrees" : EV_LABEL[c.status]; }
  function evReset() {
    ev.report = null; ev.claims = []; ev.open = null; ev.seq++; ev.version = null; ev.preview = null; ev.job = null; ev.sources = []; ev.refresh = null; ev.refreshDone = null;
    $("evStop").hidden = true;
    if (fig.have) figClose();
    evClearMarks(); evBadge();
  }
  async function loadEvidence() {
    if (!ed.id) return;
    const seq = ++ev.seq;
    let d;
    try { d = await apiGet("/evidence/claims"); } catch (err) { $("evSummary").textContent = err.message; return; }
    if (seq !== ev.seq) return;
    ev.hasEvidence = d.has_evidence;
    loadSources();
    if (!d.report || d.report.freshness === "stale") return evScan();
    evTake(d);
  }
  // a long paper is checked in the background (202 + job): poll it, and let the author stop it
  async function evScan() {
    if (!ed.id) return;
    const seq = ++ev.seq;
    $("evScan").disabled = true; $("evSummary").textContent = "Checking…";
    try {
      let d = await api("/evidence/scan", {});
      if (seq !== ev.seq) return;          // a newer check was started: drop this one
      if (d.job) {
        ev.job = d.job.id; $("evStop").hidden = false; $("evStop").disabled = false;
        while (d.job.status === "running") {
          $("evSummary").textContent = `Checking a long paper: ${d.job.phase}… (${Math.round(d.job.seconds)} s)`;
          await new Promise(res => setTimeout(res, 500));
          if (seq !== ev.seq) return;
          d = await apiGet(`/evidence/scan/${d.job.id}`);
          if (seq !== ev.seq) return;
        }
        if (d.job.status === "error") throw new Error(d.job.error || "The check failed.");
        if (d.job.status === "cancelled") {
          renderEvidence();                // the last saved findings stay
          $("evSummary").textContent = "Check stopped. Nothing was saved" + (ev.report ? "; the findings below are from the last check." : ".");
          return;
        }
      }
      ev.hasEvidence = d.saved;
      evTake(d);
      if (d.superseded && ev.report) { ev.report.freshness = "stale"; renderEvidence(); }  // the paper changed meanwhile
    } catch (err) { if (seq === ev.seq) $("evSummary").textContent = err.message; }
    finally {
      if (seq === ev.seq) { ev.job = null; $("evStop").hidden = true; }
      $("evScan").disabled = false;
    }
  }
  async function evStopScan() {
    if (!ev.job) return;
    $("evStop").disabled = true;
    try { await api(`/evidence/scan/${ev.job}/cancel`); }
    catch (err) { $("evSummary").textContent = err.message; }
  }
  function evTake(d) {
    ev.report = d.report; ev.claims = d.claims || []; ev.version = ed.data?.version ?? null;
    // without results every number needs review; what the paper says against itself comes first
    if (!ev.hasEvidence && ev.filter === "problems" && ev.claims.some(c => c.type === "consistency")) ev.filter = "between";
    if (ev.open && !ev.claims.some(c => c.claim_id === ev.open)) ev.open = null;
    renderEvidence(); evMarks(); evBadge();
  }
  // a new version (a save, a chat edit, undo or restore): check again, a little later so typing bursts merge
  function evAfterChange() {
    if (!ev.report || ed.data?.version === ev.version) return;
    clearTimeout(ev.timer);
    ev.timer = setTimeout(() => { if (ed.left === "evidence") evScan(); else { ev.report.freshness = "stale"; renderEvidence(); evBadge(); } }, 600);
  }
  function evBadge() {
    const b = $("evBadge"), n = ev.report?.summary?.contradicted || 0;
    b.hidden = !n; b.textContent = n ? String(n) : "";
    b.title = n ? `${n} statement${n > 1 ? "s" : ""} contradicted by your results or another part of the paper` : "";
    $("evTabSr").textContent = n ? `, ${n} contradicted` : "";
  }
  function renderEvidence() {
    const list = $("evList"); list.innerHTML = "";
    const r = ev.report;
    $("evStale").hidden = !(r && r.freshness === "stale");
    $("evExport").hidden = !r;
    if (r) $("evExport").href = `/api/projects/${ed.id}/evidence/export?format=md`;
    if (!(ev.preview && $("evPreview").contains(document.activeElement))) renderEvPreview();  // keep the form being edited
    renderSources();
    if (!(ev.refresh && $("evRefresh").contains(document.activeElement))) renderRefresh();
    if (!(ev.runs && $("evRuns").contains(document.activeElement))) renderRuns();
    renderRefreshDone();
    if (!r) { $("evSummary").textContent = ""; $("evFilters").innerHTML = ""; return; }
    const s = r.summary, verified = s.direct + s.derived;
    const between = s.consistency || 0, statements = s.claims - between;
    const betweenText = between ? ` ${between} place${between > 1 ? "s" : ""} disagree${between > 1 ? "" : "s"} with another part of the paper.` : "";
    if (!ev.hasEvidence) {
      $("evSummary").textContent = "No results in this project yet. Add your results file (CSV, TSV or JSON) to check the paper's numbers against it."
        + (between ? betweenText : " The paper's parts and tables agree with each other.");
    } else if (!s.claims) {
      $("evSummary").textContent = "No claims checked. The paper has no measured numbers this check can read.";
    } else {
      const bad = s.contradicted - ev.claims.filter(c => c.type === "consistency" && c.status === "contradicted").length;
      const rev = s.review - ev.claims.filter(c => c.type === "consistency" && c.status === "review").length;
      $("evSummary").textContent = `${statements} statement${statements === 1 ? "" : "s"} checked: ${verified} verified, ${rev} need${rev === 1 ? "s" : ""} review, ${bad} contradicted.` + betweenText;
    }
    const cov = r.coverage;
    if (cov && !cov.complete) {
      const p = document.createElement("span"); p.className = "ev-cov";
      const bits = [];
      if (cov.missing_inputs?.length) bits.push(`not found: ${cov.missing_inputs.join(", ")}`);
      if (cov.hidden_numbers?.length) bits.push(`numbers inside macros not checked: ${cov.hidden_numbers.join(", ")}`);
      p.textContent = ` Incomplete: ${bits.join("; ") || "part of the paper was not checked"}.`;
      $("evSummary").appendChild(p);
    }
    const fbox = $("evFilters"); fbox.innerHTML = "";
    for (const [id, label, test] of evFilters) {
      const n = ev.claims.filter(test).length;
      const b = document.createElement("button"); b.type = "button"; b.className = "ev-chip";
      b.setAttribute("aria-pressed", String(ev.filter === id));
      const t = document.createElement("span"); t.textContent = label;
      const c = document.createElement("span"); c.className = "ev-count"; c.textContent = n;
      b.append(t, c);
      b.addEventListener("click", () => { ev.filter = id; renderEvidence(); });
      fbox.appendChild(b);
    }
    const test = evFilters.find(f => f[0] === ev.filter)[2];
    const shown = ev.claims.filter(test);
    if (!shown.length) {
      const li = document.createElement("li"); li.className = "ev-empty";
      li.textContent = ev.filter === "problems" && ev.claims.length ? "No problems found." : "Nothing here.";
      list.appendChild(li); return;
    }
    for (const c of shown) list.appendChild(evItem(c));
  }
  function evItem(c) {
    const li = document.createElement("li"); li.className = `ev-item ev-${c.status}`;
    const b = document.createElement("button"); b.type = "button"; b.className = "ev-row";
    b.setAttribute("aria-expanded", String(ev.open === c.claim_id));
    const icon = document.createElement("span"); icon.className = "ev-icon"; icon.setAttribute("aria-hidden", "true"); icon.textContent = EV_ICON[c.status];
    const main = document.createElement("span"); main.className = "ev-main";
    const top = document.createElement("span"); top.className = "ev-top";
    const st = document.createElement("span"); st.className = "ev-status"; st.textContent = evLabel(c);
    const where = document.createElement("span"); where.className = "ev-where";
    where.textContent = (c.anchor.section ? `${c.anchor.section} · ` : "") + `${c.anchor.path}:${c.anchor.line}`;
    top.append(st, where);
    const phrase = c.type === "comparison" || (c.type === "consistency" && ["superiority", "direction", "dataset"].includes(c.kind));
    const q = document.createElement("span"); q.className = "ev-quote"; q.textContent = phrase ? `“${c.anchor.text}”` : c.anchor.text;
    const ex = document.createElement("span"); ex.className = "ev-expl"; ex.textContent = c.explanation + (c.exception ? ` · Your note: ${c.exception}` : "");
    main.append(top, q, ex);
    b.append(icon, main);
    b.addEventListener("click", () => evSelect(c.claim_id, true));
    li.appendChild(b);
    if (ev.open === c.claim_id) { const box = document.createElement("div"); box.className = "ev-detail"; box.id = "evDetail"; box.textContent = "Loading…"; li.appendChild(box); evDetail(c.claim_id, box); }
    return li;
  }
  async function evSelect(id, jump) {
    const c = ev.claims.find(x => x.claim_id === id); if (!c) return;
    ev.open = ev.open === id && jump ? null : id;
    renderEvidence();
    if (jump && ev.open) await evJump(c.anchor);
    const el = $("evDetail"); if (el) el.parentElement.scrollIntoView({ block: "nearest" });
  }
  async function evJump(a) {
    if (ed.open !== a.path) await openFile(a.path, { quiet: isSmall() });
    setTimeout(() => { ev.jumping = true; try { editor.select(a.line, a.ch, a.len16); } finally { ev.jumping = false; } }, 40);
  }
  async function evDetail(id, box) {
    let d;
    try { d = await apiGet(`/evidence/claims/${encodeURIComponent(id)}`); } catch (err) { box.textContent = err.message; return; }
    if (ev.open !== id) return;
    box.innerHTML = "";
    const add = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; box.appendChild(e); return e; };
    add("p", "ev-sentence", d.anchor.sentence);
    if (d.type === "consistency") {
      if (d.mentions?.length) {
        add("p", "ev-src-cap", d.mentions.length > 1 ? "The other places:" : "The other place:");
        const ul = add("ul", "ev-also");
        for (const m of d.mentions) {
          const li = document.createElement("li"), b = document.createElement("button");
          b.type = "button"; b.className = "ev-also-btn";
          const w = document.createElement("span"); w.className = "ev-where";
          w.textContent = `${m.section || "Elsewhere"}${m.where === "table" ? " (table)" : m.where === "caption" ? " (caption)" : ""} · ${m.path}:${m.line}`;
          const t = document.createElement("span"); t.className = "ev-also-text"; t.textContent = m.sentence;
          b.append(w, t);
          b.title = "Show this place in the source";
          b.addEventListener("click", () => evJump(m));
          li.appendChild(b); ul.appendChild(li);
        }
      }
    }
    const ctx = Object.entries(d.context || {}).filter(([, v]) => v !== "" && v != null && !(Array.isArray(v) && !v.length));
    if (ctx.length) {
      const dl = add("dl", "ev-ctx");
      for (const [k, v] of ctx) { const dt = document.createElement("dt"); dt.textContent = k.replace("_", " "); const dd = document.createElement("dd"); dd.textContent = Array.isArray(v) ? v.join(" or ") : v; dl.append(dt, dd); }
    }
    if (d.implied?.length) add("p", "ev-note", `Not named in the sentence, taken as the only match: ${d.implied.join(", ")}.`);
    for (const s of d.sources || []) box.appendChild(evSourceTable(s));
    if (d.calculation?.expression) add("p", "ev-calc", `Calculation: ${d.calculation.expression}` + (d.calculation.rounding ? ` (${d.calculation.rounding})` : ""));
    for (const m of d.also_matches || []) add("p", "ev-note", "The value written matches a result with " + Object.entries(m.differs_in).map(([k, v]) => `${k} = ${v}`).join(", ") + ".");
    const actions = add("div", "ev-actions-row");
    if (d.proposal) {
      const p = document.createElement("button"); p.type = "button"; p.className = "btn-sm btn-solid";
      p.textContent = `Change to ${d.proposal.new}`;
      p.title = "Puts your result's value into the source. Save to keep it.";
      p.addEventListener("click", () => evApplyProposal(d.proposal));
      actions.appendChild(p);
    }
    if (d.type === "value" && (d.candidate_sources?.length || d.linked_by_author)) {
      const rl = document.createElement("button"); rl.type = "button"; rl.className = "btn-sm"; rl.textContent = d.linked_by_author ? "Change link" : "Link to a result";
      rl.addEventListener("click", () => evRelink(d, box));
      actions.appendChild(rl);
    }
    const exb = document.createElement("button"); exb.type = "button"; exb.className = "btn-sm"; exb.textContent = d.exception ? "Edit note" : "Explain exception";
    exb.addEventListener("click", () => evException(d, box));
    actions.appendChild(exb);
    if ((d.history || []).length) {
      const h = add("p", "ev-note", "History: " + d.history.map(x => `${x.action}${x.action === "exception" ? ` (“${x.reason}”)` : ""}, ${new Date(x.time * 1000).toLocaleString()}`).join("; "));
      h.classList.add("ev-hist");
    }
  }
  function evSourceTable(s) {
    const wrap = document.createElement("div"); wrap.className = "ev-src";
    const cap = document.createElement("p"); cap.className = "ev-src-cap";
    cap.textContent = s.pointer ? `${s.source} · ${s.pointer}` : `${s.source} · record ${s.record}${s.line_start ? `, line ${s.line_start}${s.line_end && s.line_end !== s.line_start ? "–" + s.line_end : ""}` : ""}`;
    wrap.appendChild(cap);
    if (s.header?.length) {
      const scroll = document.createElement("div"); scroll.className = "ev-table-wrap";
      const t = document.createElement("table"); t.className = "ev-table";
      const hr = document.createElement("tr"), dr = document.createElement("tr");
      s.header.forEach((h, i) => {
        const th = document.createElement("th"); th.scope = "col"; th.textContent = h;
        const td = document.createElement("td"); td.textContent = s.row[i] ?? "";
        if (i === s.column) { th.className = td.className = "ev-cell"; td.setAttribute("aria-label", `${h}: ${s.row[i]} (the value used)`); }
        hr.appendChild(th); dr.appendChild(td);
      });
      t.append(hr, dr); scroll.appendChild(t); wrap.appendChild(scroll);
    } else {
      const v = document.createElement("p"); v.className = "ev-calc"; v.textContent = `Value: ${s.value} ${s.unit || ""}`; wrap.appendChild(v);
    }
    return wrap;
  }
  async function evApplyProposal(p) {
    if (ed.open !== p.path) await openFile(p.path, { quiet: isSmall() });
    if (!editor.replaceAt(p.line, p.ch, p.len16, p.old, p.new)) {
      alert("That text has changed since the check. Rescan and try again."); return;
    }
    $("evSummary").textContent = `Changed ${p.old} to ${p.new} in ${p.path}. Save to keep it; the check runs again after saving.`;
  }
  function evRelink(d, box) {
    box.querySelector(".ev-form")?.remove();
    const f = document.createElement("form"); f.className = "ev-form";
    const lg = document.createElement("fieldset"); const leg = document.createElement("legend"); leg.textContent = "Which result does this number report?"; lg.appendChild(leg);
    (d.candidate_sources || []).forEach((s, i) => {
      const lab = document.createElement("label"); const r = document.createElement("input"); r.type = "radio"; r.name = "evlink"; r.value = s.logical_key; if (!i) r.checked = true;
      const dims = s.logical_key.split("|").slice(1).map(x => x.replace("=", " ")).join(", ");
      lab.append(r, ` ${s.value} ${s.unit || ""} (${dims})`); lg.appendChild(lab);
    });
    if (d.linked_by_author) { const lab = document.createElement("label"); const r = document.createElement("input"); r.type = "radio"; r.name = "evlink"; r.value = ""; if (!d.candidate_sources?.length) r.checked = true; lab.append(r, " Remove my link"); lg.appendChild(lab); }
    const ok = document.createElement("button"); ok.type = "submit"; ok.className = "btn-sm btn-solid"; ok.textContent = "Link";
    const cancel = document.createElement("button"); cancel.type = "button"; cancel.className = "btn-sm"; cancel.textContent = "Cancel"; cancel.addEventListener("click", () => f.remove());
    f.append(lg, ok, cancel);
    f.addEventListener("submit", async (e) => {
      e.preventDefault();
      const key = (f.querySelector("input[name=evlink]:checked") || {}).value ?? "";
      try { await api("/evidence/links", { claim_id: d.claim_id, logical_key: key, expected_revision: ev.report?.revision || "" }); }
      catch (err) { alert(err.message); return; }
      await loadEvidence();
    });
    box.appendChild(f);
  }
  function evException(d, box) {
    box.querySelector(".ev-form")?.remove();
    const f = document.createElement("form"); f.className = "ev-form";
    const lab = document.createElement("label"); lab.textContent = "Why is this acceptable? (kept with the finding; its status stays)";
    const ta = document.createElement("textarea"); ta.rows = 2; ta.value = d.exception || ""; ta.required = true; lab.appendChild(ta);
    const ok = document.createElement("button"); ok.type = "submit"; ok.className = "btn-sm btn-solid"; ok.textContent = "Save note";
    const cancel = document.createElement("button"); cancel.type = "button"; cancel.className = "btn-sm"; cancel.textContent = "Cancel"; cancel.addEventListener("click", () => f.remove());
    f.append(lab, ok, cancel);
    f.addEventListener("submit", async (e) => {
      e.preventDefault();
      try { await api("/evidence/decisions", { claim_id: d.claim_id, action: "exception", reason: ta.value }); }
      catch (err) { alert(err.message); return; }
      await loadEvidence();
    });
    box.appendChild(f); ta.focus();
  }
  // ----- results files and their columns: which column holds the dataset, model, measure, value... -----
  // A new upload and a file already in the project use the same editor. Every change is previewed on the server
  // (nothing saved) so the author sees how many values are read and what is still missing before saving.
  const EV_ROLES = [["dataset", "Dataset"], ["model", "Model"], ["metric", "Measure"], ["split", "Split"],
                    ["aggregation", "Aggregation"], ["value", "Value"], ["unit", "Unit"]];
  const EV_MORE = [["std", "Standard deviation"], ["seed", "Seed"], ["fold", "Fold"], ["cohort", "Cohort"], ["run", "Run"], ["time_point", "Time point"],
                   ["hardware", "Hardware"]];
  const evNorm = h => String(h || "").trim().toLowerCase().replace(/[\s-]+/g, "_");
  async function loadSources() {
    try { ev.sources = (await apiGet("/evidence")).sources.filter(s => s.kind === "table"); }
    catch { ev.sources = []; }
    renderSources();
    if (!ev.refreshDone && !ev.refresh && ev.sources.length) {   // after reopening: Undo stays available while it is safe
      try {
        const u = (await apiGet("/evidence/refresh")).undoable;
        if (u && !ev.refreshDone && !ev.refresh) {
          ev.refreshDone = { id: u.id, version: u.version, source: u.source, n: u.n, compileNote: u.compile_note };
          renderRefreshDone();
        }
      } catch { /* the Undo offer is optional */ }
    }
  }
  function renderSources() {
    const box = $("evSources"); box.innerHTML = "";
    const list = ev.sources || [];
    box.hidden = !list.length || !!ev.preview || !!ev.refresh || !!ev.runs;
    for (const s of list) {
      const row = document.createElement("div"); row.className = "ev-source";
      const name = document.createElement("span"); name.className = "ev-source-name"; name.textContent = s.display_name;
      const info = document.createElement("span"); info.className = "ev-source-info";
      info.textContent = s.experiments ? `${s.active?.n_records ?? 0} values · from experiment runs`
        : `${s.active?.n_records ?? 0} rows · ` + (s.mapping_confirmed ? "columns checked" : "columns guessed");
      if (!s.mapping_confirmed && !s.experiments) info.classList.add("ev-guessed");
      const b = document.createElement("button"); b.type = "button"; b.className = "btn-sm"; b.textContent = "Columns";
      b.setAttribute("aria-label", `Columns of ${s.display_name}`);
      b.addEventListener("click", () => evOpenSource(s.display_name));
      const rb = document.createElement("button"); rb.type = "button"; rb.className = "btn-sm"; rb.textContent = "Refresh";
      rb.setAttribute("aria-label", `New results for ${s.display_name}`);
      rb.title = s.experiments ? "Choose the rerun's exports: see what they change in the paper before anything is changed"
        : "Choose the rerun's file: see what it changes in the paper before anything is changed";
      rb.addEventListener("click", () => s.experiments ? evRunsOpen("refresh", s.display_name) : evRefreshPick(s.display_name));
      const btns = document.createElement("span"); btns.className = "ev-source-btns";
      if (s.experiments) btns.append(rb); else btns.append(b, rb);   // runs are read with their import settings
      row.append(name, info, btns); box.appendChild(row);
    }
  }
  async function evOpenSource(name) {
    let d;
    try { d = await api(`/evidence/sources/${encodeURIComponent(name)}/preview`, {}); }
    catch (err) { $("evSummary").textContent = err.message; return; }
    evOpenEditor({ mode: "source", source: name, data: d });
  }
  function evOpenEditor(p) {
    p.mapping = JSON.parse(JSON.stringify(p.data.mapping)); p.seq = 0; p.error = "";
    ev.preview = p; ev.runs = null; renderEvidence();
    $("evPreview").querySelector("select, input")?.focus();
  }
  // the role a dimension has now: a column, a constant, "doesn't apply" or absent
  function evRoleValue(m, r) {
    if (m.columns[r] !== undefined) return "col:" + m.columns[r];
    if (m.constants[r] !== undefined) return "const";
    if ((m.inapplicable || []).includes(r)) return "na";
    return "";
  }
  function evSetRole(m, r, v) {
    delete m.columns[r]; delete m.constants[r]; m.inapplicable = (m.inapplicable || []).filter(x => x !== r);
    if (v.startsWith("col:")) {
      const h = v.slice(4);
      m.columns[r] = h;
      for (const [k, col] of Object.entries(m.metrics)) if (col === h) delete m.metrics[k];
      for (const [k, col] of Object.entries(m.extra_dimensions)) if (col === h) delete m.extra_dimensions[k];
    } else if (v === "const") m.constants[r] = "";
    else if (v === "na") m.inapplicable.push(r);
  }
  function evSample(d, h) {
    const j = d.headers.indexOf(h);
    const vals = [...new Set(d.sample_rows.map(r => r[j]).filter(x => x !== undefined && String(x).trim() !== ""))];
    return vals.slice(0, 2).join(", ");
  }
  function evRoleField(p, r, label) {
    const m = p.mapping, d = p.data, id = `evRole-${r}`;
    const wrap = document.createElement("div"); wrap.className = "ev-map-row";
    const l = document.createElement("label"); l.htmlFor = id; l.textContent = label;
    const sel = document.createElement("select"); sel.id = id; sel.dataset.key = r;
    const opts = [["", "Not in this file"]];
    for (const h of d.headers) { const s = evSample(d, h); opts.push(["col:" + h, s ? `${h} (e.g. ${s})` : h]); }
    if (r !== "std") opts.push(["const", "Same for every row…"]);
    if (!["value", "unit", "metric", "std"].includes(r)) opts.push(["na", "Doesn't apply"]);
    const cur = evRoleValue(m, r);
    for (const [v, t] of opts) { const o = document.createElement("option"); o.value = v; o.textContent = t; o.selected = v === cur; sel.appendChild(o); }
    sel.addEventListener("change", () => { evSetRole(m, r, sel.value); renderEvPreview(r); evRepreview(); });
    wrap.append(l, sel);
    if (cur === "const") {
      const cid = `evConst-${r}`;
      const cl = document.createElement("label"); cl.htmlFor = cid; cl.className = "ev-map-sub"; cl.textContent = `${label} of every row`;
      const inp = document.createElement("input"); inp.type = "text"; inp.id = cid; inp.dataset.key = "const-" + r;
      inp.value = m.constants[r] || ""; inp.spellcheck = false;
      inp.addEventListener("input", () => { m.constants[r] = inp.value.trim(); evRepreview(); });
      wrap.append(cl, inp);
    }
    return wrap;
  }
  function evCheckList(p, legend, help, items, isOn, toggle) {
    const fs = document.createElement("fieldset"); fs.className = "ev-map-set";
    const lg = document.createElement("legend"); lg.textContent = legend; fs.appendChild(lg);
    if (help) { const hp = document.createElement("p"); hp.className = "ev-note"; hp.textContent = help; fs.appendChild(hp); }
    for (const h of items) {
      const l = document.createElement("label"); l.className = "ev-map-check";
      const c = document.createElement("input"); c.type = "checkbox"; c.checked = isOn(h); c.dataset.key = "chk-" + legend + "-" + h;
      c.addEventListener("change", () => { toggle(h, c.checked); renderEvPreview(c.dataset.key); evRepreview(); });
      const t = document.createElement("span"); const s = evSample(p.data, h);
      t.textContent = s ? `${h} (e.g. ${s})` : h;
      l.append(c, t); fs.appendChild(l);
    }
    return fs;
  }
  function renderEvPreview(focusKey) {
    const box = $("evPreview"); box.innerHTML = ""; box.hidden = !ev.preview;
    if (!ev.preview) return;
    const p = ev.preview, d = p.data, m = p.mapping;
    const h = document.createElement("p"); h.className = "ev-map-title";
    h.textContent = `${d.name}: ${d.n_records} rows, ${d.headers.length} columns`;
    box.appendChild(h);
    if (p.mode === "source" && !d.mapping_confirmed) {
      const g = document.createElement("p"); g.className = "ev-note"; g.textContent = "These columns were guessed from the header names. Check them, then save.";
      box.appendChild(g);
    }
    // the table's shape
    const shape = document.createElement("fieldset"); shape.className = "ev-map-set ev-map-shape";
    const lg = document.createElement("legend"); lg.textContent = "Each row holds"; shape.appendChild(lg);
    for (const [v, t] of [["long", "one value (a measure column and a value column)"], ["wide", "several measures, one column each"]]) {
      const l = document.createElement("label"); l.className = "ev-map-check";
      const rb = document.createElement("input"); rb.type = "radio"; rb.name = "evLayout"; rb.value = v; rb.checked = m.layout === v; rb.dataset.key = "layout-" + v;
      rb.addEventListener("change", () => {
        m.layout = v;
        if (v === "wide") { delete m.columns.value; delete m.columns.metric; delete m.constants.metric; }
        else m.metrics = {};
        renderEvPreview(rb.dataset.key); evRepreview();
      });
      const s = document.createElement("span"); s.textContent = t; l.append(rb, s); shape.appendChild(l);
    }
    box.appendChild(shape);
    // one row per dimension the check needs
    const fields = document.createElement("div"); fields.className = "ev-map-fields";
    for (const [r, label] of EV_ROLES) {
      if (m.layout === "wide" && (r === "value" || r === "metric")) continue;
      fields.appendChild(evRoleField(p, r, label));
    }
    box.appendChild(fields);
    const more = document.createElement("details"); more.className = "ev-map-more";
    more.open = EV_MORE.some(([r]) => evRoleValue(m, r) !== "") || !!p.moreOpen;
    more.addEventListener("toggle", () => { p.moreOpen = more.open; });
    const sm = document.createElement("summary"); sm.textContent = "More: standard deviation, seed, fold, cohort, run, time point, hardware";
    more.appendChild(sm);
    for (const [r, label] of EV_MORE) if (r !== "std" || m.layout !== "wide") more.appendChild(evRoleField(p, r, label));
    box.appendChild(more);
    // the columns no role uses: measures (wide tables) and columns that tell results apart
    const used = new Set(Object.values(m.columns));
    if (m.layout === "wide") {
      const free = d.headers.filter(c => !used.has(c));
      box.appendChild(evCheckList(p, "Measure columns", "Tick each column that holds the values of one measure.", free,
        c => Object.values(m.metrics).includes(c),
        (c, on) => {
          for (const [k, col] of Object.entries(m.metrics)) if (col === c) delete m.metrics[k];
          if (on) { m.metrics[evNorm(c)] = c; for (const [k, col] of Object.entries(m.extra_dimensions)) if (col === c) delete m.extra_dimensions[k]; }
        }));
    }
    const rest = d.headers.filter(c => !used.has(c) && !Object.values(m.metrics).includes(c));
    if (rest.length) {
      box.appendChild(evCheckList(p, "Other columns", "Tick the ones that tell results apart (a study or task column, for example). The others are ignored.", rest,
        c => Object.values(m.extra_dimensions).includes(c),
        (c, on) => {
          for (const [k, col] of Object.entries(m.extra_dimensions)) if (col === c) delete m.extra_dimensions[k];
          if (on) m.extra_dimensions[evNorm(c)] = c;
        }));
    }
    // what the server read with these columns
    const st = document.createElement("div"); st.className = "ev-map-status"; st.id = "evMapStatus"; st.setAttribute("role", "status");
    box.appendChild(st);
    const row = document.createElement("div"); row.className = "ev-actions-row";
    const ok = document.createElement("button"); ok.type = "button"; ok.className = "btn-sm btn-solid"; ok.id = "evMapSave";
    ok.textContent = p.mode === "source" ? "Save columns" : "Import";
    const no = document.createElement("button"); no.type = "button"; no.className = "btn-sm"; no.textContent = "Cancel";
    no.addEventListener("click", () => { ev.preview = null; renderEvidence(); });
    ok.addEventListener("click", evSaveMapping);
    row.append(ok, no); box.appendChild(row);
    renderEvMapStatus();
    if (focusKey) box.querySelector(`[data-key="${CSS.escape(focusKey)}"]`)?.focus();
  }
  function renderEvMapStatus() {
    const st = $("evMapStatus"), p = ev.preview; if (!st || !p) return;
    st.innerHTML = ""; const d = p.data;
    const line = (text, cls) => { const e = document.createElement("p"); e.className = cls || "ev-note"; e.textContent = text; st.appendChild(e); };
    if (p.pending) line("Reading the file with these columns…");
    else if (p.error) line(p.error, "ev-map-err");
    else {
      line(`${d.n_observations} value${d.n_observations === 1 ? "" : "s"} read from ${d.n_records} rows.`, "ev-map-count");
      const names = Object.fromEntries([...EV_ROLES, ...EV_MORE]);
      for (const r of d.missing_dimensions || []) line(`No ${names[r].toLowerCase()} yet: pick its column, give one for every row, or say it doesn't apply.`, "ev-map-warn");
      for (const e of (d.errors || []).slice(0, 3)) line(e.message + (e.line ? ` (line ${e.line})` : ""), "ev-map-err");
      if ((d.errors || []).length > 3) line(`${d.errors.length - 3} more problems.`, "ev-map-err");
      const obs = (d.observations || []).slice(0, 3);
      if (obs.length) {
        const ul = document.createElement("ul"); ul.className = "ev-map-obs"; ul.setAttribute("aria-label", "First values read");
        for (const o of obs) {
          const li = document.createElement("li");
          const order = ["model", "dataset", "split", "aggregation"];   // then the rest, as the file has them
          const keys = Object.keys(o.dims).filter(k => k !== "metric").sort((a, b) => ((order.indexOf(a) + 1) || 99) - ((order.indexOf(b) + 1) || 99));
          const ctx = keys.map(k => o.dims[k] || "?").join(" · ");
          li.textContent = `${ctx}: ${o.metric} = ${o.raw_value}${o.unit ? " " + o.unit : ""}`;
          ul.appendChild(li);
        }
        st.appendChild(ul);
      }
    }
    const empty = Object.entries(p.mapping.constants).filter(([, v]) => !v).map(([k]) => k);
    if (empty.length && !p.pending) {
      const names = Object.fromEntries([...EV_ROLES, ...EV_MORE]);
      line(`Type the ${empty.map(k => names[k].toLowerCase()).join(" and ")} of every row.`, "ev-map-warn");
    }
    const save = $("evMapSave");
    if (save) save.disabled = !!(p.pending || p.error || !d.n_observations || empty.length);
  }
  function evRepreview() {
    const p = ev.preview; if (!p) return;
    p.pending = true; renderEvMapStatus();
    clearTimeout(p.timer);
    p.timer = setTimeout(async () => {
      const seq = ++p.seq;
      let d = null, error = "";
      try {
        if (p.mode === "source") d = await api(`/evidence/sources/${encodeURIComponent(p.source)}/preview`, { mapping: p.mapping });
        else {
          const fd = new FormData(); fd.append("file", p.file, p.file.name); fd.append("mapping", JSON.stringify(p.mapping));
          const r = await fetch(`/api/projects/${ed.id}/evidence/preview`, { method: "POST", body: fd });
          d = await r.json().catch(() => ({}));
          if (!r.ok) { error = typeof d.detail === "string" ? d.detail : "Couldn't read the file with these columns."; d = null; }
        }
      } catch (err) { error = err.message; }
      if (ev.preview !== p || seq !== p.seq) return;     // closed, or a newer change is on its way
      p.pending = false; p.error = error;
      if (d) p.data = { ...d, headers: p.data.headers, sample_rows: p.data.sample_rows };
      renderEvMapStatus();
    }, 250);
  }
  async function evSaveMapping() {
    const p = ev.preview; if (!p || p.pending || p.error) return;
    $("evMapSave").disabled = true;
    try {
      if (p.mode === "source") await api("/evidence/mapping", { source: p.source, mapping: p.mapping, confirmed: true });
      else {
        const fd = new FormData(); fd.append("file", p.file, p.file.name);
        fd.append("mapping", JSON.stringify(p.mapping)); fd.append("confirm", "true");
        const r = await fetch(`/api/projects/${ed.id}/evidence/import`, { method: "POST", body: fd });
        const res = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(typeof res.detail === "string" ? res.detail : "Import failed.");
      }
    } catch (err) { p.error = err.message; renderEvMapStatus(); return; }
    ev.preview = null; renderEvidence(); await loadSources(); await evScan();
  }
  // ----- refresh results: a rerun's file replaces a kept one after the author reviewed what it changes -----
  // The server stages the file and lists every affected statement (verification/refresh.py). Only exact number
  // replacements can be applied here; conclusions and reversed differences are for the author to rewrite.
  function evRefreshPick(source) {
    ev.refreshFor = source; $("evRefreshInput").value = ""; $("evRefreshInput").click();
  }
  async function evRefreshStage(file, source, url, form) {   // returns an error message, or "" when staged
    if (!(await settle())) return "";
    const seq = ++ev.refreshSeq;
    $("evSummary").textContent = `Comparing ${file.name} with ${source}…`;
    let fd = form;
    if (!fd) { fd = new FormData(); fd.append("file", file, file.name); fd.append("source", source); }
    const r = await fetch(`/api/projects/${ed.id}${url || "/evidence/refresh"}`, { method: "POST", body: fd });
    const d = await r.json().catch(() => ({}));
    if (seq !== ev.refreshSeq) {           // another file was chosen meanwhile: drop this one
      if (r.ok && d.id) api(`/evidence/refresh/${d.id}/cancel`).catch(() => {});
      return "";
    }
    if (!r.ok) {
      const msg = typeof d.detail === "string" ? d.detail : d.detail?.message || "Couldn't read that file.";
      $("evSummary").textContent = msg; return msg;
    }
    ev.preview = null; ev.runs = null; ev.refreshDone = null;
    ev.refresh = { prop: d, file, source, accept: new Set(d.items.filter(i => i.patch).map(i => i.id)), error: "", busy: false };
    renderEvidence();
    $("evRefresh").querySelector("h3, button")?.focus();
    return "";
  }
  function evEl(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; }
  function evPlaceBtn(a) {
    const b = evEl("button", "ev-rf-where", `${a.path}, line ${a.line}`); b.type = "button";
    b.title = "Show it in the source";
    b.addEventListener("click", () => openFile(a.path, { line: a.line }));
    return b;
  }
  // the sentence with the old number struck through and the new one after it (text only, never HTML)
  function evSentence(a, patch) {
    const p = evEl("p", "ev-rf-sentence"); const s = a.sentence || a.text;
    const k = patch ? s.indexOf(patch.old) : -1;
    if (k < 0) { p.textContent = s; return p; }
    p.append(s.slice(0, k), evEl("del", "", patch.old), " ", evEl("ins", "", patch.new), s.slice(k + patch.old.length));
    return p;
  }
  const EV_RF_KIND = { conclusion: "Conclusion no longer holds", reversed: "Difference now goes the other way", review: "Check this", patch: "Replacement" };
  function renderRefresh() {
    const box = $("evRefresh"); box.innerHTML = ""; box.hidden = !ev.refresh;
    if (!ev.refresh) return;
    const rf = ev.refresh, p = rf.prop;
    const h = evEl("h3", "ev-map-title", `New results for ${p.source}`); h.tabIndex = -1; box.appendChild(h);
    box.appendChild(evEl("p", "ev-note", `From ${rf.file.name}. Nothing changes until you apply.`));
    const close = (label, solid) => { const b = evEl("button", "btn-sm" + (solid ? " btn-solid" : ""), label); b.type = "button"; return b; };
    if (p.status === "unchanged") {
      box.appendChild(evEl("p", "ev-map-count", "This file gives the same results. There is nothing to change."));
      const b = close("Close", true); b.addEventListener("click", () => { ev.refresh = null; renderEvidence(); });
      const row = evEl("div", "ev-actions-row"); row.appendChild(b); box.appendChild(row); return;
    }
    // what changed in the results, by identity (row order doesn't count)
    const d = p.diff;
    const counts = [["changed", "changed"], ["unit_changed", "changed unit"], ["added", "added"], ["removed", "removed"], ["duplicate", "duplicated"], ["unchanged", "unchanged"]]
      .filter(([k]) => d[k]).map(([k, t]) => `${d[k]} ${t}`).join(", ");
    box.appendChild(evEl("p", "ev-map-count", `Results: ${counts}.`));
    const ul = evEl("ul", "ev-map-obs"); ul.setAttribute("aria-label", "Changed results");
    const order = ["model", "dataset", "split", "metric"];
    for (const e of d.entries.filter(e => e.kind !== "unchanged").slice(0, 8)) {
      const ctx = order.filter(k => e.dims[k]).map(k => e.dims[k]).join(" · ");
      ul.appendChild(evEl("li", "", `${ctx}: ${e.old.join(", ") || "none"} → ${e.new.join(", ") || "none"}${e.kind === "duplicate" ? " (several rows)" : ""}`));
    }
    if (ul.children.length) box.appendChild(ul);
    for (const e of (p.errors || []).slice(0, 3)) box.appendChild(evEl("p", "ev-map-err", e.message + (e.line ? ` (line ${e.line})` : "")));
    // exact replacements, by file
    const patches = p.items.filter(i => i.patch), other = p.items.filter(i => !i.patch);
    if (patches.length) {
      const fs = evEl("fieldset", "ev-map-set ev-rf-set");
      const lg = evEl("legend", "", `Number replacements (${patches.length})`); fs.appendChild(lg);
      const tools = evEl("div", "ev-actions-row");
      for (const [t, on] of [["Select all", true], ["Select none", false]]) {
        const b = close(t); b.addEventListener("click", () => { rf.accept = new Set(on ? patches.map(i => i.id) : []); renderRefresh(); $("evRefresh").querySelector(`[data-rf-tool="${t}"]`)?.focus(); });
        b.dataset.rfTool = t; tools.appendChild(b);
      }
      fs.appendChild(tools);
      let file = "";
      for (const it of patches) {
        if (it.anchor.path !== file) { file = it.anchor.path; fs.appendChild(evEl("p", "ev-rf-file", file)); }
        const row = evEl("div", "ev-rf-item");
        const id = `evRf-${it.id}`;
        const c = document.createElement("input"); c.type = "checkbox"; c.id = id; c.checked = rf.accept.has(it.id);
        c.addEventListener("change", () => { c.checked ? rf.accept.add(it.id) : rf.accept.delete(it.id); renderRefreshFoot(); });
        const lab = document.createElement("label"); lab.htmlFor = id; lab.className = "ev-rf-label";
        lab.append(evEl("span", "ev-rf-change", `${it.patch.old} → ${it.patch.new}`));
        if (it.related?.length) lab.append(evEl("span", "ev-rf-rel", " · same sentence as a statement to rewrite"));
        const body = evEl("div", "ev-rf-body"); body.append(lab, evSentence(it.anchor, it.patch), evPlaceBtn(it.anchor));
        row.append(c, body); fs.appendChild(row);
      }
      box.appendChild(fs);
    }
    // what the author has to rewrite or look at
    const checks = [...other.map(i => ({ kind: EV_RF_KIND[i.kind] || "Check this", anchor: i.anchor, why: i.why })),
                    ...p.possible.map(x => ({ kind: "Not linked, may be the old value", anchor: x.anchor, why: x.why })),
                    ...p.figures.map(f => ({ kind: "Figure may show old results", anchor: { path: f.path, line: f.line, sentence: f.images.join(", ") }, why: f.why }))];
    if (checks.length) {
      const sec = evEl("div", "ev-rf-set");
      sec.appendChild(evEl("p", "ev-rf-head", `Rewrite or check yourself (${checks.length})`));
      for (const x of checks) {
        const row = evEl("div", "ev-rf-item ev-rf-check");
        const body = evEl("div", "ev-rf-body");
        body.append(evEl("span", "ev-rf-kind", x.kind), evSentence(x.anchor, null), evEl("p", "ev-note", x.why), evPlaceBtn(x.anchor));
        row.appendChild(body); sec.appendChild(row);
      }
      box.appendChild(sec);
    }
    if (!p.items.length && !checks.length) box.appendChild(evEl("p", "ev-note", "No statement in the paper uses the changed results."));
    const st = evEl("div", "ev-map-status"); st.id = "evRfStatus"; st.setAttribute("role", "status"); box.appendChild(st);
    const row = evEl("div", "ev-actions-row");
    const ok = close("", true); ok.id = "evRfApply"; ok.addEventListener("click", () => evRefreshApply(false));
    const no = close("Cancel"); no.addEventListener("click", evRefreshCancel);
    row.append(ok, no); box.appendChild(row);
    renderRefreshFoot();
  }
  function renderRefreshFoot() {
    const rf = ev.refresh; if (!rf) return;
    const n = rf.accept.size, ok = $("evRfApply"), st = $("evRfStatus");
    ok.textContent = n ? `Apply ${n} replacement${n === 1 ? "" : "s"}` : "Use the new results, change no text";
    ok.disabled = rf.busy;
    st.innerHTML = "";
    if (rf.error) {
      st.appendChild(evEl("p", "ev-map-err", rf.error));
      if (rf.stale) { const b = evEl("button", "btn-sm", "Prepare again"); b.type = "button"; b.addEventListener("click", () => evRefreshStage(rf.file, rf.source)); st.appendChild(b); }
      if (rf.compileErrors) {   // the new text adds LaTeX errors or builds no PDF: show why, let the author decide
        const list = evEl("ul", "ev-rf-errs");
        for (const e of rf.compileErrors) {
          const li = evEl("li", "");
          li.appendChild(evEl("span", "", e.message));
          if (e.file && e.line) li.appendChild(evPlaceBtn({ path: e.file, line: e.line }));
          list.appendChild(li);
        }
        if (rf.compileErrors.length) st.appendChild(list);
        const b = evEl("button", "btn-sm", "Apply anyway"); b.type = "button"; b.disabled = rf.busy;
        b.addEventListener("click", () => evRefreshApply(true)); st.appendChild(b);
      }
    } else {
      const left = rf.prop.items.length - n;
      st.appendChild(evEl("p", "ev-note", `Applying switches to the new results and saves one version you can undo.${left ? ` ${left} statement${left === 1 ? "" : "s"} will stay flagged in the list below until you fix them.` : ""}`));
    }
  }
  async function evRefreshApply(force) {
    const rf = ev.refresh; if (!rf || rf.busy) return;
    if (!(await settle())) return;
    rf.busy = true; rf.error = ""; rf.compileErrors = null; renderRefreshFoot();
    $("evRfStatus").appendChild(evEl("p", "ev-note", "Compiling a copy with the new numbers before writing them…"));
    try {
      const r = await fetch(`/api/projects/${ed.id}/evidence/refresh/${rf.prop.id}/apply`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ accept: [...rf.accept], allow_new_errors: force === true }) });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) {
        const det = d.detail;
        rf.busy = false; rf.stale = r.status === 409;
        rf.error = typeof det === "string" ? det : (det?.message || "Couldn't apply the refresh.");
        rf.compileErrors = r.status === 422 && det?.compile ? det.compile.new_errors : null;
        renderRefreshFoot(); return;
      }
      ev.refresh = null;
      ev.refreshDone = { id: rf.prop.id, version: d.version, source: rf.prop.source, n: d.refresh.applied.length,
        compileNote: d.compile ? d.compile.note : "" };
      await evReloadProject();
    } catch (err) { rf.busy = false; rf.error = err.message; renderRefreshFoot(); }
  }
  async function evRefreshCancel() {
    const rf = ev.refresh; if (!rf) return;
    try { await api(`/evidence/refresh/${rf.prop.id}/cancel`); } catch { /* already gone: nothing to keep */ }
    ev.refresh = null; renderEvidence(); $("evScan").focus();
  }
  async function evRefreshUndo() {
    const done = ev.refreshDone; if (!done) return;
    if (!(await settle())) return;
    try { await api(`/evidence/refresh/${done.id}/undo`); }
    catch (err) { done.error = err.message; renderRefreshDone(); return; }
    ev.refreshDone = { ...done, undone: true };
    await evReloadProject();
  }
  // text and results changed on the server: reload the project, the open file, the PDF and the check
  async function evReloadProject() {
    if (!(await take(apiGet("")))) return;
    renderEditor();
    await refreshOpen();
    if (ed.data.latex?.engine) compile();
    await loadSources();
    await evScan();
    renderRefreshDone();
  }
  function renderRefreshDone() {
    const box = $("evRefreshDone"), done = ev.refreshDone;
    box.innerHTML = ""; box.hidden = !done;
    if (!done) return;
    const text = done.message ? done.message : done.undone ? `Refresh of ${done.source} undone: text and results are as before.`
      : `Switched to the new ${done.source} and updated ${done.n} number${done.n === 1 ? "" : "s"} (version ${done.version}).`;
    box.appendChild(evEl("span", "", text));
    if (done.compileNote && !done.undone) box.appendChild(evEl("span", "ev-note", " " + done.compileNote));
    if (done.error) box.appendChild(evEl("span", "ev-map-err", " " + done.error));
    if (!done.undone && !done.error && !done.message) { const b = evEl("button", "btn-sm", "Undo"); b.type = "button"; b.addEventListener("click", evRefreshUndo); box.appendChild(b); }
    const x = evEl("button", "btn-sm", "Dismiss"); x.type = "button"; x.addEventListener("click", () => { ev.refreshDone = null; renderRefreshDone(); });
    box.appendChild(x);
  }
  // ----- experiment runs (W&B exports): gather the files, preview with editable settings, import or refresh -----
  // The server reads them (evidence/experiments.py); identity comes from the settings, never from the run id.
  const RUN_FILE = /(^|\/)(wandb-summary\.json|wandb-metadata\.json|config\.ya?ml|config\.json)$|\.(csv|tsv|jsonl)$|history[^/]*\.json$/i;
  const RUN_SKIP = /(^|\/)(\.[^/]*|media|artifacts|logs)\//i;   // a run folder's large or binary parts stay local
  function evRunsOpen(mode, source) {
    ev.preview = null; ev.refresh = null; ev.refreshDone = null;
    ev.runs = { mode, source: source || "", files: [], skipped: 0, data: null, profile: null, overrides: {}, name: "", error: "", busy: "" };
    renderEvidence();
    $("evRuns").querySelector("h3")?.focus();
  }
  function evRunsAdd(list, fromFolder) {
    const r = ev.runs; if (!r) return;
    for (const f of list) {
      const path = f.runPath || (fromFolder && f.webkitRelativePath) || f.name;
      if (fromFolder && !f.runPath && (!RUN_FILE.test(path) || RUN_SKIP.test(path))) { r.skipped++; continue; }
      r.files = r.files.filter(x => x.path !== path); r.files.push({ path, file: f });
    }
    r.error = "";
    if (fromFolder && !r.files.length) r.error = "That folder has no W&B exports (run folders with config and summary files, or history tables).";
    if (r.mode === "refresh" || !r.files.length) renderRuns(); else evRunsPreview();
  }
  function evRunsForm(extra) {
    const fd = new FormData();
    for (const x of ev.runs.files) { fd.append("files", x.file, x.file.name); fd.append("paths", x.path); }
    for (const [k, v] of Object.entries(extra || {})) fd.append(k, v);
    return fd;
  }
  function evRunsPending() {   // include/exclude choices still waiting for their reason
    return Object.entries(ev.runs?.overrides || {}).filter(([, o]) => !o.reason.trim()).map(([id]) => id);
  }
  function evRunsProfile() {
    const r = ev.runs; if (!r.profile) return "";
    const chosen = Object.entries(r.overrides).filter(([, o]) => o.reason.trim())
      .map(([run, o]) => ({ run, action: o.action, reason: o.reason.trim() }));
    return JSON.stringify({ ...r.profile, overrides: (r.profile.overrides || []).filter(o => o.action === "set").concat(chosen) });
  }
  async function evRunsPreview() {
    const r = ev.runs; if (!r || !r.files.length) return;
    const seq = ++ev.runsSeq; r.busy = "Reading the runs…"; renderRuns();
    const res = await fetch(`/api/projects/${ed.id}/evidence/runs/preview`, { method: "POST", body: evRunsForm({ profile: evRunsProfile() }) });
    const d = await res.json().catch(() => ({}));
    if (seq !== ev.runsSeq || ev.runs !== r) return;   // newer settings were sent meanwhile
    r.busy = "";
    if (!res.ok) r.error = typeof d.detail === "string" ? d.detail : "Couldn't read those files.";
    else { r.error = ""; r.data = d; r.profile = d.profile; if (!r.name) r.name = `${d.tracker}_runs.json`; }
    renderRuns();
  }
  function evRunsBlocked() {
    const r = ev.runs, d = r?.data;
    if (!d || r.busy || r.error) return "";
    if ((d.problems || []).some(p => p.blocking)) return "Fix the problem above first.";
    if (evRunsPending().length) return "Give a reason for each run you include or leave out.";
    if (!r.name.trim().toLowerCase().endsWith(".json")) return "The name must end in .json.";
    return "";
  }
  function evRunsCanImport() {
    const b = $("evRunsGo"), why = $("evRunsWhyNot"), r = ev.runs; if (!b || !r) return;
    const blocked = evRunsBlocked();
    b.disabled = !r.data || !!r.busy || !!r.error || !!blocked;
    why.textContent = blocked; why.hidden = !blocked;
  }
  function evRunsSpecs(d, cur) {   // where a field can come from: config keys, the run's name or id
    const opts = [["", "(not set)"], ...d.config_keys.map(k => [`config:${k}`, `config: ${k}`]), ["name", "run name"], ["id", "run id"]];
    if (cur && !opts.some(([v]) => v === cur)) opts.push([cur, cur.replace(/^constant:/, "always: ")]);
    return opts;
  }
  function renderRuns() {
    const box = $("evRuns"), r = ev.runs;
    const focus = box.contains(document.activeElement) ? document.activeElement.id : "";
    box.innerHTML = ""; box.hidden = !r;
    if (!r) return;
    const btn = (label, solid, id) => { const b = evEl("button", "btn-sm" + (solid ? " btn-solid" : ""), label); b.type = "button"; if (id) b.id = id; return b; };
    const refresh = r.mode === "refresh";
    const h = evEl("h3", "ev-map-title", refresh ? `New runs for ${r.source}` : "Add experiment runs"); h.tabIndex = -1; box.appendChild(h);
    box.appendChild(evEl("p", "ev-note", refresh
      ? "Choose the rerun's exports. They are read with the settings this file was imported with; nothing changes until you apply."
      : "W&B run folders (wandb/run-*), history tables with a _step column, or the runs export. Nothing is saved until you import."));
    const pick = evEl("div", "ev-actions-row");
    const fb = btn("Add folder", false, "evRunsDirBtn"); fb.addEventListener("click", () => { $("evRunsDir").value = ""; $("evRunsDir").click(); });
    const fl = btn("Add files", false, "evRunsFilesBtn"); fl.addEventListener("click", () => { $("evRunsFiles").value = ""; $("evRunsFiles").click(); });
    pick.append(fb, fl);
    if (r.files.length) {
      const c = btn("Clear", false, "evRunsClear");
      c.addEventListener("click", () => { Object.assign(r, { files: [], skipped: 0, data: null, error: "", overrides: {} }); ev.runsSeq++; renderRuns(); });
      pick.appendChild(c);
    }
    box.appendChild(pick);
    // or read them from W&B on the server (its client and login; the network mode must allow it)
    const wb = evEl("details", "ev-map-more"); wb.open = !!r.wbOpen;
    wb.addEventListener("toggle", () => { r.wbOpen = wb.open; });
    wb.appendChild(evEl("summary", "", "Read from W&B instead"));
    const wbf = evEl("div", "ev-map-fields");
    for (const [id, label, ph, val] of [["evRunsWbProject", "Project", "entity/project", r.wbProject || ""],
                                         ["evRunsWbIds", "Run ids", "all runs, or ids with commas", r.wbIds || ""]]) {
      const row = evEl("div", "ev-map-row"), inp = document.createElement("input"); inp.type = "text"; inp.id = id;
      inp.placeholder = ph; inp.value = val; inp.autocomplete = "off"; inp.spellcheck = false;
      const lab = evEl("label", "", label); lab.htmlFor = id; row.append(lab, inp); wbf.appendChild(row);
    }
    const wbGo = btn("Read runs", false, "evRunsWbGo"); wbGo.disabled = !!r.busy;
    wbGo.addEventListener("click", evRunsFetch);
    wbf.appendChild(wbGo);
    wbf.appendChild(evEl("p", "ev-note", "Uses the W&B client and login on the computer running PaperScriptor (pip install wandb, then wandb login). The full history is read, not a sample."));
    wb.appendChild(wbf); box.appendChild(wb);
    if (r.files.length) {
      const folders = new Set(r.files.map(x => (x.path.match(/(?:^|\/)(run-[^/]+)\//) || [])[1]).filter(Boolean));
      const loose = r.files.filter(x => !/(?:^|\/)run-[^/]+\//.test(x.path)).map(x => x.path);
      const bits = [`${r.files.length} file${r.files.length === 1 ? "" : "s"}`];
      if (folders.size) bits.push(`${folders.size} run folder${folders.size === 1 ? "" : "s"}`);
      if (loose.length) bits.push(loose.slice(0, 4).join(", ") + (loose.length > 4 ? ` and ${loose.length - 4} more` : ""));
      if (r.skipped) bits.push(`${r.skipped} other file${r.skipped === 1 ? "" : "s"} in the folder not sent`);
      box.appendChild(evEl("p", "ev-rf-file", bits.join(" · ")));
    }
    const live = evEl("p", "ev-note", r.busy); live.setAttribute("role", "status"); box.appendChild(live);
    if (r.error) { const e = evEl("p", "ev-map-err", r.error); e.setAttribute("role", "alert"); box.appendChild(e); }
    const done = evEl("div", "ev-actions-row");
    const cancel = btn("Cancel", false, "evRunsCancel");
    cancel.addEventListener("click", () => { ev.runs = null; ev.runsSeq++; renderEvidence(); $("evImportRuns").focus(); });
    if (refresh) {
      const go = btn("Compare", true, "evRunsGo"); go.disabled = !r.files.length || !!r.busy;
      go.addEventListener("click", evRunsRefresh);
      done.append(go, cancel); box.appendChild(done);
      if (focus) document.getElementById(focus)?.focus();
      return;
    }
    const d = r.data;
    if (d && r.profile) {
      const used = d.runs.filter(x => x.imported).length;
      box.appendChild(evEl("p", "ev-map-count", `${d.runs.length} run${d.runs.length === 1 ? "" : "s"}, ${used} used · ${d.n_records} value${d.n_records === 1 ? "" : "s"}`));
      const probs = d.problems || [];
      if (probs.length) {
        const pb = evEl("div", "ev-runs-probs");
        if (probs.some(p => p.blocking)) pb.setAttribute("role", "alert");
        pb.appendChild(evEl("p", "ev-rf-head", "Check before importing"));
        for (const p of probs) pb.appendChild(evEl("p", p.blocking ? "ev-map-err" : "ev-map-warn", p.message));
        box.appendChild(pb);
      }
      for (const n of d.notes || []) box.appendChild(evEl("p", "ev-note", n));
      // what names each value
      const ids = evEl("fieldset", "ev-map-set ev-map-fields"); ids.appendChild(evEl("legend", "", "What names each value"));
      for (const [f, label] of [["model", "Model"], ["dataset", "Dataset"], ["seed", "Seed"]]) {
        const row = evEl("div", "ev-map-row"), id = `evRunsF-${f}`;
        const lab = evEl("label", "", label); lab.htmlFor = id;
        const sel = document.createElement("select"); sel.id = id;
        for (const [v, t] of evRunsSpecs(d, r.profile[f])) { const o = new Option(t, v); o.selected = v === (r.profile[f] || ""); sel.appendChild(o); }
        sel.addEventListener("change", () => { r.profile[f] = sel.value; evRunsPreview(); });
        row.append(lab, sel); ids.appendChild(row);
      }
      box.appendChild(ids);
      // which checkpoint is reported
      const cps = evEl("fieldset", "ev-map-set"); cps.appendChild(evEl("legend", "", "Which checkpoint is reported"));
      const rules = () => r.profile.checkpoints;
      const has = rule => rules().find(c => c.rule === rule);
      const setRule = (rule, on, base) => {
        r.profile.checkpoints = on ? [...rules().filter(c => c.rule !== rule), base] : rules().filter(c => c.rule !== rule);
        evRunsPreview();
      };
      const vms = d.validation_metrics || [];
      const firstStep = (d.records.find(x => Number.isInteger(x.step)) || {}).step ?? 0;
      const kinds = [
        ["final", "Final checkpoint (the last logged value)", { rule: "final" }],
        ["summary", "Run summary (what W&B shows for the run)", { rule: "summary" }],
        ["best_validation", vms.length ? "Best validation score" : "Best validation score (no validation metric logged)",
          { rule: "best_validation", metric: vms[0], direction: /loss|err|mae|mse|wer|perplex/i.test(vms[0] || "") ? "min" : "max" }],
        ["step", "A step you choose", { rule: "step", step: firstStep }],
      ];
      for (const [rule, label, base] of kinds) {
        const lab = evEl("label", "ev-map-check"), cb = document.createElement("input");
        cb.type = "checkbox"; cb.id = `evRunsCp-${rule}`; cb.checked = !!has(rule);
        cb.disabled = rule === "best_validation" && !vms.length && !cb.checked;
        cb.addEventListener("change", () => setRule(rule, cb.checked, base));
        lab.append(cb, document.createTextNode(label)); cps.appendChild(lab);
        const c = has(rule);
        if (c && rule === "best_validation") {
          const sub = evEl("div", "ev-runs-sub ev-map-fields");
          const mrow = evEl("div", "ev-map-row"), ms = document.createElement("select"); ms.id = "evRunsBvMetric";
          const ml = evEl("label", "", "Metric"); ml.htmlFor = ms.id;
          for (const m of vms) { const o = new Option(m, m); o.selected = m === c.metric; ms.appendChild(o); }
          ms.addEventListener("change", () => { c.metric = ms.value; evRunsPreview(); });
          const drow = evEl("div", "ev-map-row"), ds = document.createElement("select"); ds.id = "evRunsBvDir";
          const dl = evEl("label", "", "Best is"); dl.htmlFor = ds.id;
          for (const [v, t] of [["max", "the highest"], ["min", "the lowest"]]) { const o = new Option(t, v); o.selected = v === c.direction; ds.appendChild(o); }
          ds.addEventListener("change", () => { c.direction = ds.value; evRunsPreview(); });
          mrow.append(ml, ms); drow.append(dl, ds); sub.append(mrow, drow);
          sub.appendChild(evEl("p", "ev-note", "Chosen on validation only: test results never pick the checkpoint."));
          cps.appendChild(sub);
        }
        if (c && rule === "step") {
          const sub = evEl("div", "ev-runs-sub ev-map-fields");
          const srow = evEl("div", "ev-map-row"), si = document.createElement("input"); si.type = "number"; si.min = "0"; si.step = "1"; si.id = "evRunsStep";
          si.value = String(c.step); const sl = evEl("label", "", "Step"); sl.htmlFor = si.id;
          si.addEventListener("change", () => { const v = parseInt(si.value, 10); if (Number.isInteger(v) && v >= 0) { c.step = v; evRunsPreview(); } });
          const wrow = evEl("div", "ev-map-row"), wi = document.createElement("input"); wi.type = "text"; wi.id = "evRunsStepWhy";
          wi.value = c.reason || ""; wi.placeholder = "e.g. the early-stopping step";
          const wl = evEl("label", "", "Why"); wl.htmlFor = wi.id;
          wi.addEventListener("change", () => { if (wi.value.trim()) c.reason = wi.value.trim(); else delete c.reason; evRunsPreview(); });
          srow.append(sl, si); wrow.append(wl, wi); sub.append(srow, wrow); cps.appendChild(sub);
        }
      }
      box.appendChild(cps);
      // which runs are used; a change from the default needs a reason, kept with the values
      const rs = evEl("fieldset", "ev-map-set"); rs.appendChild(evEl("legend", "", "Runs"));
      d.runs.forEach((run, i) => {
        const o = r.overrides[run.id];
        const lab = evEl("label", "ev-map-check"), cb = document.createElement("input");
        cb.type = "checkbox"; cb.id = `evRunsUse-${i}`; cb.checked = o ? o.action === "include" : run.imported;
        const bits = [run.name || run.id, run.state, run.model, run.seed ? `seed ${run.seed}` : ""].filter(x => x && x !== "unknown");
        lab.append(cb, document.createTextNode(bits.join(" · ")));
        if (["crashed", "failed", "killed", "running", "pending"].includes(run.state)) lab.classList.add("ev-guessed");
        cb.addEventListener("change", () => {
          const sent = o && o.reason.trim();
          if (o) delete r.overrides[run.id]; else r.overrides[run.id] = { action: cb.checked ? "include" : "exclude", reason: "" };
          if (sent) evRunsPreview(); else { renderRuns(); document.getElementById(`evRunsWhy-${i}`)?.focus(); }
        });
        rs.appendChild(lab);
        if (o) {
          const sub = evEl("div", "ev-runs-sub ev-map-fields"), row = evEl("div", "ev-map-row");
          const wi = document.createElement("input"); wi.type = "text"; wi.id = `evRunsWhy-${i}`; wi.value = o.reason;
          const wl = evEl("label", "", o.action === "include" ? "Why include" : "Why leave out"); wl.htmlFor = wi.id;
          const hint = evEl("p", o.reason.trim() ? "ev-note" : "ev-map-warn", "Required. The reason is kept with this run's values.");
          hint.id = `evRunsWhyHint-${i}`; wi.setAttribute("aria-describedby", hint.id); wi.required = true;
          wi.addEventListener("input", () => { o.reason = wi.value; hint.className = wi.value.trim() ? "ev-note" : "ev-map-warn"; evRunsCanImport(); });
          wi.addEventListener("change", () => { if (o.reason.trim()) evRunsPreview(); });
          row.append(wl, wi); sub.append(row, hint); rs.appendChild(sub);
        }
      });
      box.appendChild(rs);
      // the first values, as they will be kept
      if (d.records.length) {
        box.appendChild(evEl("p", "ev-rf-head", "First values"));
        const ul = evEl("ul", "ev-map-obs"); ul.setAttribute("aria-label", "First values");
        for (const x of d.records.slice(0, 8)) {
          const ctx = [x.model, x.dataset, `${x.split} ${x.metric}`, x.seed, x.checkpoint].filter(v => v && v !== "<unknown>").join(" · ");
          ul.appendChild(evEl("li", "", `${ctx}: ${x.value}${Number.isInteger(x.step) ? ` (step ${x.step})` : ""}`));
        }
        box.appendChild(ul);
      }
      const nrow = evEl("div", "ev-map-row"), ni = document.createElement("input"); ni.type = "text"; ni.id = "evRunsName"; ni.value = r.name;
      const nl = evEl("label", "", "Save as"); nl.htmlFor = ni.id;
      ni.addEventListener("input", () => { r.name = ni.value; evRunsCanImport(); });
      nrow.append(nl, ni); box.appendChild(nrow);
    }
    const go = btn(d ? `Import ${d.n_records} value${d.n_records === 1 ? "" : "s"}` : "Import", true, "evRunsGo");
    go.addEventListener("click", evRunsImport);
    done.append(go, cancel); box.appendChild(done);
    const why = evEl("p", "ev-map-warn", ""); why.id = "evRunsWhyNot"; box.appendChild(why);
    evRunsCanImport();
    if (focus) document.getElementById(focus)?.focus();
  }
  async function evRunsFetch() {
    const r = ev.runs; if (!r) return;
    r.wbProject = $("evRunsWbProject").value.trim(); r.wbIds = $("evRunsWbIds").value;
    if (!r.wbProject) { r.error = "Give the W&B project as entity/project."; renderRuns(); $("evRunsWbProject").focus(); return; }
    r.busy = "Reading the runs from W&B…"; r.error = ""; renderRuns();
    let d;
    try { d = await api("/evidence/runs/fetch", { project: r.wbProject, runs: r.wbIds.split(",").map(x => x.trim()).filter(Boolean) }); }
    catch (err) { if (ev.runs === r) { r.busy = ""; r.error = err.message; renderRuns(); } return; }
    if (ev.runs !== r) return;
    r.busy = "";
    evRunsAdd(d.files.map(f => Object.assign(new File([f.text], f.path.split("/").pop()), { runPath: f.path })), false);
  }
  async function evRunsImport() {
    const r = ev.runs; if (!r || evRunsBlocked() || !r.data) return;
    r.busy = "Importing…"; renderRuns();
    const res = await fetch(`/api/projects/${ed.id}/evidence/runs/import`, { method: "POST", body: evRunsForm({ profile: evRunsProfile(), name: r.name.trim() }) });
    const d = await res.json().catch(() => ({}));
    if (ev.runs !== r) return;
    r.busy = "";
    if (!res.ok) { r.error = typeof d.detail === "string" ? d.detail : "Import failed."; renderRuns(); return; }
    ev.runs = null;
    ev.refreshDone = { message: d.reused ? `These runs were already imported as ${r.name.trim()}; nothing changed.`
      : `Imported ${d.experiments?.n_records ?? r.data.n_records} values from ${r.data.runs.filter(x => x.imported).length} runs as ${r.name.trim()}.` };
    renderEvidence(); await loadSources(); await evScan();
  }
  async function evRunsRefresh() {
    const r = ev.runs; if (!r || !r.files.length) return;
    r.busy = "Comparing with the imported runs…"; r.error = ""; renderRuns();
    const err = await evRefreshStage({ name: `${r.files.length} run file${r.files.length === 1 ? "" : "s"}` }, r.source,
      "/evidence/runs/refresh", evRunsForm({ source: r.source }));
    if (ev.runs === r) { r.busy = ""; r.error = err; renderRuns(); }
  }
  $("evImportRuns").addEventListener("click", () => evRunsOpen("new"));
  $("evRunsDir").addEventListener("change", () => evRunsAdd($("evRunsDir").files, true));
  $("evRunsFiles").addEventListener("change", () => evRunsAdd($("evRunsFiles").files, false));
  $("evRefreshInput").addEventListener("change", () => {
    const f = $("evRefreshInput").files[0]; if (f && ev.refreshFor) evRefreshStage(f, ev.refreshFor);
  });
  $("evImport").addEventListener("click", () => { $("evImportInput").value = ""; $("evImportInput").click(); });
  $("evImportInput").addEventListener("change", async () => {
    const f = $("evImportInput").files[0]; if (!f) return;
    const fd = new FormData(); fd.append("file", f, f.name);
    const r = await fetch(`/api/projects/${ed.id}/evidence/preview`, { method: "POST", body: fd });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) { $("evSummary").textContent = typeof d.detail === "string" ? d.detail : "Couldn't read that file."; return; }
    evOpenEditor({ mode: "new", file: f, data: d });
  });
  // underline the checked numbers of the open file; selecting one shows its evidence
  function evClearMarks() { for (const m of ev.marks) m.clear(); ev.marks = []; }
  function evMarks() {
    evClearMarks();
    if (!cm || !ed.open || !ev.report || ev.report.freshness === "stale") return;
    for (const c of ev.claims) {
      if (c.anchor.path !== ed.open) continue;
      const from = { line: c.anchor.line - 1, ch: c.anchor.ch }, to = { line: c.anchor.line - 1, ch: c.anchor.ch + c.anchor.len16 };
      if (cm.getRange(from, to) !== c.anchor.text) continue;   // the text moved: wait for the next check
      ev.marks.push(cm.markText(from, to, { className: `ev-mark ev-m-${c.status}`, attributes: { title: `${evLabel(c)}: ${c.explanation}` } }));
    }
  }
  function evAtCursor() {
    if (!cm || ed.left !== "evidence" || !ev.report) return;
    const cur = cm.getCursor();
    const hit = ev.claims.find(c => c.anchor.path === ed.open && c.anchor.line - 1 === cur.line && cur.ch >= c.anchor.ch && cur.ch <= c.anchor.ch + c.anchor.len16);
    if (hit && hit.claim_id !== ev.open) {
      const test = evFilters.find(f => f[0] === ev.filter)[2];
      if (!test(hit)) ev.filter = "all";
      evSelect(hit.claim_id, false);
    }
  }
  $("evScan").addEventListener("click", evScan);
  $("evStop").addEventListener("click", evStopScan);
  $("evStaleScan").addEventListener("click", evScan);

  // ----- compare two versions in readable text, and bring back single parts -----
  function wordDiff(a, b) {   // [[op, text]] with op "=", "-" or "+", on words
    const tok = (s) => s.split(/(\s+|[.,;:()])/).filter(x => x !== "");  // punctuation apart, so "x," matches "x"
    const A = tok(a), B = tok(b);
    if (A.length * B.length > 400000) return [["-", a], ["+", b]];
    const dp = Array.from({ length: A.length + 1 }, () => new Uint16Array(B.length + 1));
    for (let i = A.length - 1; i >= 0; i--) for (let j = B.length - 1; j >= 0; j--)
      dp[i][j] = A[i] === B[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
    const out = []; let i = 0, j = 0;
    const push = (op, t) => { if (out.length && out[out.length - 1][0] === op) out[out.length - 1][1] += t; else out.push([op, t]); };
    while (i < A.length && j < B.length) {
      if (A[i] === B[j]) { push("=", A[i]); i++; j++; }
      else if (dp[i + 1][j] >= dp[i][j + 1]) push("-", A[i++]); else push("+", B[j++]);
    }
    while (i < A.length) push("-", A[i++]); while (j < B.length) push("+", B[j++]);
    return out;
  }
  const readable = (t) => (window.PSVisual?.plain ? t.split("\n").map(l => window.PSVisual.plain(l)).filter(Boolean).join("\n") : t);
  $("compareBtn").addEventListener("click", () => {
    const vs = ed.data.versions.slice().reverse();
    $("cmpFrom").innerHTML = vs.map(v => `<option value="${v.n}">v${v.n} · ${escapeHtml(v.note)}</option>`).join("");
    $("cmpTo").innerHTML = `<option value="0">Now (current files)</option>` + vs.map(v => `<option value="${v.n}">v${v.n} · ${escapeHtml(v.note)}</option>`).join("");
    const prev = vs.find(v => v.n < ed.data.version);
    $("cmpFrom").value = String(prev ? prev.n : vs[vs.length - 1].n); $("cmpTo").value = "0";
    $("compareDlg").showModal();
    showCompare();
  });
  $("compareClose").addEventListener("click", () => $("compareDlg").close());
  $("cmpFrom").addEventListener("change", showCompare);
  $("cmpTo").addEventListener("change", showCompare);
  async function showCompare() {
    const a = Number($("cmpFrom").value), b = Number($("cmpTo").value), body = $("cmpBody");
    body.textContent = "Comparing…";
    let d;
    try { d = await apiGet(`/compare?a=${a}&b=${b}`); } catch (err) { body.textContent = err.message; return; }
    if (a !== Number($("cmpFrom").value) || b !== Number($("cmpTo").value)) return;   // other versions were chosen meanwhile
    body.innerHTML = "";
    $("cmpHint").textContent = d.changes.length
      ? `${d.changes.length} changed part${d.changes.length > 1 ? "s" : ""}. Red was removed, green was added.` + (b === 0 ? ` "Bring back" restores that part from v${a} and keeps everything else.` : "")
      : "No differences.";
    let lastFile = null;
    for (const c of d.changes) {
      if (c.file !== lastFile) { const h = document.createElement("h3"); h.textContent = c.file; body.appendChild(h); lastFile = c.file; }
      const box = document.createElement("div"); box.className = "cmp-part";
      const p = document.createElement("p");
      for (const [op, t] of wordDiff(readable(c.old || ""), readable(c.new || ""))) {
        const s = document.createElement(op === "=" ? "span" : op === "-" ? "del" : "ins"); s.textContent = t; p.appendChild(s);
      }
      box.appendChild(p);
      const foot = document.createElement("div"); foot.className = "cmp-foot";
      foot.append(c.created ? "New file" : c.deleted ? "File deleted" : `Line ${c.line}`);
      if (b === 0) {
        const btn = document.createElement("button"); btn.type = "button"; btn.className = "btn-sm"; btn.textContent = "Bring back";
        btn.addEventListener("click", async () => {
          if (!(await settle())) return;
          try {
            if (!(await take(api("/restore-part", { version: a, key: c.key, line: c.line })))) return;
            renderEditor(); await refreshOpen(); showCompare();
            if (ed.data.latex.engine) compile();
          } catch (err) { alert(err.message); if (err.status === 409) showCompare(); }  // the files changed since: compare again
        });
        foot.appendChild(btn);
      }
      box.appendChild(foot); body.appendChild(box);
    }
  }

  // ----- comments on passages, shown under the passage, with "Ask AI to resolve" -----
  let commentWidgets = [];
  function renderComments() {
    if (!cm) return;
    commentWidgets.forEach(w => w.clear()); commentWidgets = [];
    const list = (ed.data?.comments || []).filter(c => c.file === ed.open && !c.resolved);
    if (!list.length || !fileInfo(ed.open)?.editable) return;
    const lines = cm.getValue().split("\n");
    for (const c of list) {
      const first = (c.anchor || "").split("\n").map(s => s.trim()).find(s => s.length >= 4);
      let line = Math.min(lines.length - 1, Math.max(0, c.line - 1));
      if (first) {
        const hits = lines.map((l, i) => (l.includes(first) ? i : -1)).filter(i => i >= 0);
        if (hits.length) line = hits.reduce((x, y) => (Math.abs(y - c.line + 1) < Math.abs(x - c.line + 1) ? y : x));
      }
      const box = document.createElement("div"); box.className = "cmt"; box.setAttribute("role", "note");
      const t = document.createElement("div"); t.className = "cmt-text"; t.textContent = c.text; box.appendChild(t);
      const btns = document.createElement("div"); btns.className = "cmt-btns";
      const mk = (label, fn, solid) => { const b = document.createElement("button"); b.type = "button"; b.className = "btn-sm" + (solid ? " btn-solid" : ""); b.textContent = label; b.addEventListener("click", fn); btns.appendChild(b); };
      mk("Ask AI to resolve", () => {
        setSelection(c.anchor || lines[line], c.file);
        send(`Address this comment on the selected passage, and change only what it asks for: ${c.text}`);
      }, true);
      mk("Resolve", () => updateComment(c.id, { resolved: true }));
      mk("Delete", () => { if (confirm("Delete this comment?")) updateComment(c.id, { delete: true }); });
      box.appendChild(btns);
      commentWidgets.push(cm.addLineWidget(line, box, { coverGutter: false }));
    }
  }
  async function updateComment(id, change) {
    try { if (await take(api("/comments/update", { id, ...change }))) renderEditor(); } catch (err) { alert(err.message); }
  }
  async function addComment() {
    const anchor = cm.getSelection(), line = cm.getCursor("from").line + 1;
    const text = (prompt("Your comment on the selected passage") || "").trim();
    if (!text) return;
    try { if (await take(api("/comments", { path: ed.open, line, anchor, text }))) renderEditor(); } catch (err) { alert(err.message); }
  }

  // ----- voice requests: record, transcribe with the local Whisper model, send unless the user starts typing -----
  function voiceHint(text, ms = 4000) {
    const h = $("voiceHint"); h.textContent = text; h.hidden = false;
    clearTimeout(voiceHint.t); voiceHint.t = setTimeout(() => { h.hidden = true; }, ms);
  }
  const voice = { rec: null, chunks: [], stream: null, sendTimer: 0 };
  async function voiceReady() {
    let s;
    try { s = await (await fetch("/api/voice")).json(); } catch { voiceHint("The app's server isn't reachable."); return false; }
    if (s.installed) return true;
    if (s.installing) { voiceHint("Voice input is still being set up…"); return false; }
    if (!confirm("Voice requests use a Whisper model on this computer; nothing is sent anywhere.\n\nSet it up now? " +
                 "This installs faster-whisper into the app (about 1.3 GB with GPU support, one time). " +
                 `Model: ${s.model}`)) return false;
    await fetch("/api/voice/setup", { method: "POST" });
    const btn = $("micBtn"); btn.disabled = true; btn.title = "Setting up voice input…";
    for (;;) {
      await new Promise(r => setTimeout(r, 3000));
      try { s = await (await fetch("/api/voice")).json(); } catch { continue; }
      if (!s.installing) break;
    }
    btn.disabled = false; btn.title = "Speak a request (runs on this computer with Whisper)";
    if (s.error || !s.installed) { alert((s.error || "Voice setup didn't finish.") + "\n\n" + (s.log || "")); return false; }
    voiceHint("Voice input is ready. Press the microphone and speak.");
    return false;
  }
  async function toggleVoice() {
    const btn = $("micBtn");
    if (voice.rec) { voice.rec.stop(); return; }
    if (ed.busy || !(await voiceReady())) return;
    try { voice.stream = await navigator.mediaDevices.getUserMedia({ audio: true }); }
    catch { alert("The browser couldn't use the microphone. Allow microphone access for this page and try again."); return; }
    voice.chunks = [];
    voice.rec = new MediaRecorder(voice.stream);
    voice.rec.ondataavailable = (e) => { if (e.data.size) voice.chunks.push(e.data); };
    voice.rec.onstop = async () => {
      voice.stream.getTracks().forEach(t => t.stop());
      voice.rec = null; btn.classList.remove("recording"); btn.setAttribute("aria-pressed", "false");
      const blob = new Blob(voice.chunks, { type: voice.chunks[0]?.type || "audio/webm" });
      if (blob.size < 2000) return;
      btn.classList.add("busy"); $("prompt").placeholder = "Transcribing…";
      try {
        const fd = new FormData(); fd.append("audio", blob, "voice.webm");
        const r = await fetch("/api/voice/transcribe", { method: "POST", body: fd }), d = await r.json();
        if (!r.ok) throw new Error(d.detail || "Couldn't transcribe the recording.");
        if (!d.text) { voiceHint("No speech was heard."); return; }
        const box = $("prompt");
        box.value = (box.value.trim() ? box.value.trim() + " " : "") + d.text; autoGrow(); box.focus();
        voiceHint("Sending in 2 seconds; type to edit it first.", 2200);
        clearTimeout(voice.sendTimer);
        voice.sendTimer = setTimeout(() => { const t = box.value.trim(); if (t && !ed.busy) send(t); }, 2000);
      } catch (err) { alert(err.message); }
      finally { btn.classList.remove("busy"); $("prompt").placeholder = "Ask for a change…"; }
    };
    voice.rec.start();
    btn.classList.add("recording"); btn.setAttribute("aria-pressed", "true");
    voiceHint("Listening… press the microphone again when you're done.", 10 * 60 * 1000);
  }
  $("micBtn").addEventListener("click", toggleVoice);
  $("prompt").addEventListener("keydown", () => clearTimeout(voice.sendTimer));  // typing means: let me edit first

  // ----- selection menu: quick requests about the selected passage -----
  const SEL_PROMPTS = {
    rewrite: "Rewrite the selected passage so it reads clearly. Keep every fact, number, citation and reference.",
    shorten: "Shorten the selected passage by about a third without losing any fact, number, citation or reference.",
    formal: "Make the selected passage more formal and technical, as in a journal paper. Keep every fact, number, citation and reference.",
    human: "Rewrite the selected passage so it does not read as machine-written: plain concrete words, varied sentence length, " +
           "no filler or inflated words, and no qualifiers about what the result does not show. Keep every fact, number, citation and reference.",
    cite: "Add citations for the claims in the selected passage.",
  };
  let selTimer = 0;
  function placeSelMenu() {
    clearTimeout(selTimer);
    const menu = $("selMenu");
    if (!cm || !cm.somethingSelected() || ed.busy || cm.getSelection().trim().length < 3) { menu.hidden = true; return; }
    selTimer = setTimeout(() => {   // after the mouse or keys settle
      if (!cm.somethingSelected()) { menu.hidden = true; return; }
      const c = cm.cursorCoords(cm.getCursor("to"), "window");
      menu.hidden = false;
      const w = menu.offsetWidth, h = menu.offsetHeight;
      menu.style.left = `${Math.max(8, Math.min(c.left - w / 2, innerWidth - w - 8))}px`;
      menu.style.top = `${c.bottom + 8 + h > innerHeight ? c.top - h - 8 : c.bottom + 8}px`;
    }, 250);
  }
  $("selMenu").addEventListener("mousedown", (e) => e.preventDefault());  // keep the selection in the editor
  $("selMenu").addEventListener("click", (e) => {
    const b = e.target.closest("[data-ask]"); if (!b) return;
    $("selMenu").hidden = true;
    if (b.dataset.ask === "ask") { if (isSmall()) setPane("chat"); $("prompt").focus(); return; }
    if (b.dataset.ask === "comment") { addComment(); return; }
    send(SEL_PROMPTS[b.dataset.ask]);
  });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") $("selMenu").hidden = true; });

  // hover a citation in the readable view: title, authors, year and venue from the project's .bib
  function showCiteCard(chip, keys) {
    const bib = ed.docinfo?.bib || {};
    let card = $("citeCard");
    if (!card) {
      card = document.createElement("div"); card.id = "citeCard"; card.className = "cite-card"; card.setAttribute("role", "tooltip");
      document.body.appendChild(card);
    }
    card.innerHTML = "";
    for (const k of keys) {
      const b = bib[k], item = document.createElement("div"); item.className = "cite-item";
      const t = document.createElement("b"); t.textContent = b?.title || k; item.appendChild(t);
      const meta = document.createElement("span");
      meta.textContent = b ? [b.authors && b.authors.split(/\s+and\s+/i).slice(0, 3).join(", ") + (b.authors.split(/\s+and\s+/i).length > 3 ? " et al." : ""),
                              b.venue, b.year].filter(Boolean).join(" · ") : "Not found in the bibliography";
      item.appendChild(meta); card.appendChild(item);
    }
    const r = chip.getBoundingClientRect();
    card.hidden = false;
    card.style.left = `${Math.max(8, Math.min(r.left, innerWidth - card.offsetWidth - 8))}px`;
    card.style.top = `${r.bottom + 6 + card.offsetHeight > innerHeight ? r.top - card.offsetHeight - 6 : r.bottom + 6}px`;
    chip.setAttribute("aria-describedby", "citeCard");
    chip.addEventListener("mouseleave", () => { card.hidden = true; }, { once: true });
  }
  async function loadDocInfo() {
    if (!visual || !ed.id) return;
    const id = ed.id;
    try { const d = await apiGet("/docinfo"); if (ed.id === id) { ed.docinfo = d; visual.setInfo(d); } } catch {}
  }
  const editor = {
    get: () => cm ? cm.getValue() : $("texEdit").value,
    set(text, keepScroll) {
      settingText = true;
      if (cm) {
        const sc = cm.getScrollInfo(), cur = cm.getCursor();
        cm.setValue(text); cm.clearHistory();
        if (keepScroll) { cm.scrollTo(sc.left, sc.top); cm.setCursor(cur); } else cm.scrollTo(0, 0);
      } else {
        const ta = $("texEdit"), top = ta.scrollTop; ta.value = text; ta.scrollTop = keepScroll ? top : 0;
      }
      settingText = false;
    },
    show(on) {
      if (cm) { cm.getWrapperElement().hidden = !on; if (on) setTimeout(() => cm.refresh(), 0); }
      else $("texEdit").hidden = !on;
    },
    mode(path) {
      if (!cm) return;
      const ext = (path.split(".").pop() || "").toLowerCase();
      cm.setOption("mode", ["tex", "sty", "cls", "bib", "bbl", "ltx", "dtx", "bst", "def", "cfg", "clo"].includes(ext) ? "stex" : null);
    },
    line: () => cm ? cm.getCursor().line + 1 : $("texEdit").value.slice(0, $("texEdit").selectionStart).split("\n").length,
    jump(line) {
      const n = Math.max(0, (line || 1) - 1);
      if (cm) {
        cm.setCursor({ line: n, ch: 0 });
        cm.scrollIntoView({ from: { line: Math.max(0, n - 3), ch: 0 }, to: { line: n + 8, ch: 0 } });
        const h = cm.addLineClass(n, "background", "cm-flash");
        setTimeout(() => cm.removeLineClass(h, "background", "cm-flash"), 1600);
        cm.focus();
      } else {
        const ta = $("texEdit"), lines = ta.value.split("\n");
        const pos = lines.slice(0, n).reduce((a, l) => a + l.length + 1, 0);
        ta.focus(); ta.setSelectionRange(pos, pos + (lines[n] || "").length);
        ta.scrollTop = Math.max(0, n - 5) * 20;
      }
    },
    refresh: () => { if (cm) cm.refresh(); },
    // ch and len are UTF-16 units, the way the server reports them (see verification/numerical.py)
    select(line, ch, len) {
      const n = Math.max(0, (line || 1) - 1);
      if (cm) {
        const from = { line: n, ch }, to = { line: n, ch: ch + len };
        cm.scrollIntoView({ from: { line: Math.max(0, n - 3), ch: 0 }, to: { line: n + 6, ch: 0 } });
        cm.setSelection(from, to); cm.focus();
      } else {
        const ta = $("texEdit"), lines = ta.value.split("\n");
        const pos = lines.slice(0, n).reduce((a, l) => a + l.length + 1, 0) + ch;
        ta.focus(); ta.setSelectionRange(pos, pos + len); ta.scrollTop = Math.max(0, n - 5) * 20;
      }
    },
    replaceAt(line, ch, len, expect, text) {
      const n = Math.max(0, (line || 1) - 1);
      if (cm) {
        const from = { line: n, ch }, to = { line: n, ch: ch + len };
        if (cm.getRange(from, to) !== expect) return false;
        cm.replaceRange(text, from, to); cm.setSelection(from, { line: n, ch: ch + text.length }); cm.focus();
        return true;
      }
      const ta = $("texEdit"), lines = ta.value.split("\n");
      const pos = lines.slice(0, n).reduce((a, l) => a + l.length + 1, 0) + ch;
      if (ta.value.slice(pos, pos + len) !== expect) return false;
      ta.setRangeText(text, pos, pos + len, "select"); ta.dispatchEvent(new Event("input")); ta.focus();
      return true;
    },
  };

  // Every way out of a paper comes through here, also the browser's own Back and Forward: its unsaved text is saved
  // first, and when that fails the author decides. The editor still shows that paper meanwhile.
  let leaving = false;
  const wanted = () => location.hash.match(/edit=([\w-]+)/)?.[1] || "";
  async function route() {
    if (leaving) return;                     // the loop below reads the address again after each save
    if (ed.id && wanted() !== ed.id) document.activeElement?.blur?.();      // a reply being typed is saved when its field loses the focus
    leaving = true;
    try {
      while (ed.id && (ed.dirty || ed.saving) && wanted() !== ed.id) {      // a save on its way is waited for, also when the text was changed back
        if (await saveFile(false)) continue;       // still dirty when more was typed during the save
        if (confirm(`Your changes to ${ed.open} are not saved.\n\nOK: leave the paper and lose them.\nCancel: stay in the paper.`)) { ed.dirty = false; ed.id = null; break; }      // opened again, it shows what was saved
        history.pushState("", "", `${location.pathname}#edit=${ed.id}`);
        return;
      }
    } finally { leaving = false; }
    const id = wanted();
    if (id && id === ed.id && !$("editor").hidden) return;       // back again before it had left
    if (id) openEditor(id); else { ed.id = null; closeEditor(); }
  }
  window.addEventListener("hashchange", route);

  async function openEditor(id) {
    document.body.classList.add("editor-mode");
    $("home").hidden = true; $("editor").hidden = false; $("backBtn").hidden = false;
    $("edTitle").hidden = false; $("brandName").hidden = true; $("edTools").hidden = false;
    initCodeEditor();
    if (ed.id !== id) {
      Object.assign(ed, { id, data: null, open: null, openText: "", dirty: false, selection: "", selFile: null, pdfStamp: 0, attachments: [] });
      ed.pdf = { doc: null, scale: "fit", pages: [], token: 0, url: null, failed: false };
      ed.collapsed.clear();
      $("panePdf").innerHTML = ""; editor.set(""); $("msgs").innerHTML = ""; $("tree").innerHTML = "";
      renderAttachments(); evReset(); isReset(); rvReset();
    }
    $("edModel").value = store.get("editor_model") || store.get("writer_model") || defaultModel;
    $("edReasoning").value = store.get("editor_reasoning") ?? "";
    syncEdPicker();
    $("zipLink").href = `/api/projects/${id}/zip`;
    $("pdfLink").hidden = true;
    setPane(isSmall() ? "chat" : "source");
    setView("pdf");
    try {
      const d = await apiGet("");
      if (ed.id !== id) return;              // another paper was opened meanwhile
      if (!Array.isArray(d.files)) {
        $("restartBanner").hidden = false;
        throw new Error("The app's server is an older version. Close the run.bat window, start it again, then reload this page.");
      }
      ed.data = d;
      renderEditor();
      startPulse();
      await openFile(fileInfo(ed.open) ? ed.open : d.main, { quiet: true });
      if (ed.id !== id) return;
      loadDocInfo();
      const stale = !d.compile || d.compile.version !== d.version || d.compile.main !== d.main || !d.pdf;
      if (d.latex.engine && stale && !d.busy) compile();
      if (d.busy) { setBusy(true); renderMessages(); pollLive(); }
    } catch (err) {
      if (ed.id !== id) return;
      $("panePdf").innerHTML = ""; $("panePdf").appendChild(emptyState("Couldn't open this paper", err.message));
    }
  }
  function closeEditor() {
    if ($("editor").hidden) return;
    clearInterval(pulseTimer);
    document.body.classList.remove("editor-mode");
    $("home").hidden = false; $("editor").hidden = true; $("backBtn").hidden = true;
    $("edTitle").hidden = true; $("brandName").hidden = false; $("edTools").hidden = true;
    document.title = "PaperScriptor";
    loadPapers();
  }
  $("backBtn").addEventListener("click", () => { history.pushState("", "", location.pathname); route(); });
  window.addEventListener("beforeunload", (e) => { if (ed.dirty || ed.saving) { e.preventDefault(); e.returnValue = ""; } });

  // the .zip is made from what is on the screen; figures and tables from the results are made again for it
  $("zipLink").addEventListener("click", async (e) => {
    e.preventDefault();
    const url = $("zipLink").href;
    if (!(await settle())) return;
    $("zipLink").setAttribute("aria-busy", "true");
    try {
      let r = await fetch(url);
      if (r.status === 409) {
        const d = await r.json();
        if (!confirm(`${d.detail}\n\nOK: export anyway, with the files as they are.\nCancel: don't export.`)) return;
        r = await fetch(`${url}?anyway=true`);
      }
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || "The export failed.");
      const a = document.createElement("a"), blob = URL.createObjectURL(await r.blob());
      a.href = blob; a.download = "paper.zip"; a.click();
      setTimeout(() => URL.revokeObjectURL(blob), 10000);
    } catch (err) { alert(netMessage(err)); }
    finally { $("zipLink").removeAttribute("aria-busy"); }
  });

  // ----- panes -----
  function setPane(p) {   // phones: one pane at a time
    ed.pane = p; $("edGrid").dataset.pane = p;
    document.querySelectorAll(".ed-tabs [data-pane]").forEach(b => b.setAttribute("aria-selected", String(b.dataset.pane === p)));
    if (p === "source" || p === "pdf") setView(p);
    if (p === "chat") setTimeout(scrollChat, 0);
    if (p === "source") editor.refresh();
    if (p === "pdf") setTimeout(refitPdf, 0);
  }
  function setView(v) {   // medium screens: source or PDF in the middle
    ed.view = v; $("edGrid").dataset.view = v;
    document.querySelectorAll("button[data-view]").forEach(b => b.setAttribute("aria-selected", String(b.dataset.view === v)));
    if (v === "source") setTimeout(() => editor.refresh(), 0); else setTimeout(refitPdf, 0);
  }
  document.querySelectorAll(".ed-tabs [data-pane]").forEach(b => b.addEventListener("click", () => setPane(b.dataset.pane)));
  document.querySelectorAll("button[data-view]").forEach(b => b.addEventListener("click", () => setView(b.dataset.view)));
  function showSource() { if (isSmall()) setPane("source"); else if (!isWide()) setView("source"); }
  function showPdf() { if (isSmall()) setPane("pdf"); else if (!isWide()) setView("pdf"); }

  function renderEditor() {
    const d = ed.data; if (!d) return;
    evAfterChange(); isAfterChange(); rvAfterChange();
    $("edTitle").textContent = d.title;
    document.title = `${d.title} · PaperScriptor`;
    const tk = d.tokens || {};
    $("edCost").textContent = `$${d.cost.toFixed(d.cost < 0.1 ? 3 : 2)}` + (tk.input || tk.output ? ` · ${fmtK((tk.input || 0) + (tk.output || 0))} tokens` : "");
    $("edCost").title = "OpenRouter cost of this chat so far" + (tk.input || tk.output ? `: ${tokenTitle(tk)}` : "");
    $("versionSel").innerHTML = d.versions.slice().reverse().map(v =>
      `<option value="${v.n}">${v.n === d.version ? "Current: " : ""}v${v.n} · ${escapeHtml(v.note)}</option>`).join("");
    $("versionSel").value = String(d.version);
    const mc = d.main_candidates || [];
    const cands = mc.includes(d.main) ? mc : [d.main, ...mc];
    $("mainSel").innerHTML = cands.map(p => `<option value="${escapeHtml(p)}">${escapeHtml(p)}</option>`).join("");
    $("mainSel").value = d.main;
    renderTree();
    renderSourceHead();
    if (!ed.busy) renderMessages();
    renderPdf();
    renderBanner();
    $("compileBtn").disabled = ed.compiling;
    $("pdfLink").hidden = !d.pdf;
    $("pdfLink").href = `/api/projects/${ed.id}/pdf?download=1&t=${d.pdf_mtime}`;
    renderReview();
  }

  function escapeHtml(s) { return String(s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]); }
  function scrollChat() { const m = $("msgs"); m.scrollTop = m.scrollHeight; }

  // ----- file tree -----
  function renderTree() {
    const root = { key: "", dirs: {}, files: [] };
    const nodeFor = (folder) => {
      let node = root;
      if (folder) folder.split("/").forEach((part, i, parts) => {
        node = node.dirs[part] ||= { key: parts.slice(0, i + 1).join("/"), dirs: {}, files: [] };
      });
      return node;
    };
    (ed.data.folders || []).forEach(nodeFor);
    for (const f of ed.data.files) nodeFor(dirOf(f.path)).files.push(f);
    const ul = $("tree"); ul.innerHTML = "";
    const row = (path, isDir, main) => {  // the file or folder, and its menu button
      const li = document.createElement("li"), r = document.createElement("div"); r.className = "tree-row";
      r.dataset.path = path; r.dataset.dir = isDir ? "1" : "";
      main.draggable = true;
      const more = document.createElement("button"); more.type = "button"; more.className = "tree-more";
      more.innerHTML = ICON_MORE; more.title = "More";
      more.setAttribute("aria-label", `More for ${path}`); more.setAttribute("aria-haspopup", "menu");
      more.addEventListener("click", () => { const b = more.getBoundingClientRect(); openFileMenu(b.right, b.bottom + 2, path, isDir, more); });
      r.append(main, more); li.appendChild(r);
      return li;
    };
    const draw = (node, depth, parent) => {
      for (const name of Object.keys(node.dirs).sort((a, b) => a.localeCompare(b))) {
        const dir = node.dirs[name], open = !ed.collapsed.has(dir.key);
        const b = document.createElement("button"); b.type = "button";
        b.style.paddingLeft = `${8 + depth * 14}px`;
        b.setAttribute("aria-expanded", String(open));
        b.innerHTML = `${ICON.chev}${ICON.folder}<span class="nm"></span>`;
        b.querySelector(".nm").textContent = name; b.title = dir.key;
        b.addEventListener("click", () => { open ? ed.collapsed.add(dir.key) : ed.collapsed.delete(dir.key); renderTree(); });
        const li = row(dir.key, true, b);
        if (open) { const sub = document.createElement("ul"); draw(dir, depth + 1, sub); li.appendChild(sub); }
        parent.appendChild(li);
      }
      for (const f of node.files.sort((a, b) => a.path.localeCompare(b.path))) {
        const b = document.createElement("button"); b.type = "button";
        b.style.paddingLeft = `${8 + depth * 14 + 15}px`;
        if (f.path === ed.open) b.setAttribute("aria-current", "true");
        const icon = f.kind === "tex" || f.kind === "text" ? ICON.tex : f.kind === "bib" ? ICON.bib : f.kind === "image" ? ICON.image : ICON.file;
        b.innerHTML = `${icon}<span class="nm"></span>${f.path === ed.data.main ? '<span class="badge">Main</span>' : ""}`;
        b.querySelector(".nm").textContent = (f.path === ed.open && ed.dirty ? "● " : "") + baseOf(f.path);
        b.title = f.path;
        b.addEventListener("click", () => openFile(f.path));
        parent.appendChild(row(f.path, false, b));
      }
    };
    draw(root, 0, ul);
  }

  // ----- Files pane: menu (right-click, the ⋯ button or the keyboard's menu key), dialogs, drag to move -----
  const ICON_MORE = '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><circle cx="5" cy="12" r="1.8"/><circle cx="12" cy="12" r="1.8"/><circle cx="19" cy="12" r="1.8"/></svg>';
  const dirOf = (p) => p.includes("/") ? p.slice(0, p.lastIndexOf("/")) : "";
  const baseOf = (p) => p.slice(p.lastIndexOf("/") + 1);
  const joinPath = (dir, name) => (dir ? dir + "/" : "") + name;
  const ROOT_LABEL = "Top folder";

  let menuFrom = null;  // where the focus goes back to
  function closeFileMenu(refocus) {
    if ($("fileMenu").hidden) return;
    $("fileMenu").hidden = true;
    if (refocus && menuFrom?.isConnected) menuFrom.focus();
    menuFrom = null;
  }
  function openFileMenu(x, y, path, isDir, from) {
    closeFileMenu(false);
    const menu = $("fileMenu"), isMain = path === ed.data.main, dir = path === null ? "" : isDir ? path : dirOf(path);
    const items = path === null ? [] : isDir ? [
      ["Rename…", () => renamePath(path)], ["Move to…", () => movePath(path)], ["Delete folder…", () => deletePath(path, true), "danger"], null,
    ] : [
      ["Open", () => openFile(path)],
      !isMain && path.toLowerCase().endsWith(".tex") && ["Set as main file", () => setMain(path)],
      ["Rename…", () => renamePath(path)], ["Move to…", () => movePath(path)], ["Make a copy…", () => copyPath(path)],
      ["Download", () => { const a = document.createElement("a"); a.href = `/api/projects/${ed.id}/raw?path=${encodeURIComponent(path)}&download=1`; a.click(); }],
      ["Delete…", () => deletePath(path, false), "danger", isMain && "The main file can't be deleted. Set another main file first."], null,
    ];
    items.push(["New file…", () => newFileIn(dir)], ["New folder…", () => newFolderIn(dir)], ["Upload files…", () => uploadTo(dir)]);
    menu.innerHTML = "";
    for (const it of items.filter(x => x !== false)) {
      if (!it) { const hr = document.createElement("hr"); menu.appendChild(hr); continue; }
      const b = document.createElement("button"); b.type = "button"; b.setAttribute("role", "menuitem"); b.tabIndex = -1;
      b.textContent = it[0]; if (it[2]) b.className = it[2];
      if (it[3]) { b.setAttribute("aria-disabled", "true"); b.title = it[3]; }
      b.addEventListener("click", () => { if (it[3]) return; closeFileMenu(true); it[1](); });
      menu.appendChild(b);
    }
    menu.setAttribute("aria-label", path === null ? "Files" : path);
    menu.hidden = false; menuFrom = from;
    const w = menu.offsetWidth, h = menu.offsetHeight;  // keep it on the screen
    menu.style.left = `${Math.max(8, Math.min(x, innerWidth - w - 8))}px`;
    menu.style.top = `${Math.max(8, y + h > innerHeight - 8 ? Math.min(y - h, innerHeight - h - 8) : y)}px`;
    menu.querySelector("button").focus();
  }
  $("fileMenu").addEventListener("keydown", (e) => {
    const all = [...$("fileMenu").querySelectorAll("button")], i = all.indexOf(document.activeElement);
    const go = { ArrowDown: (i + 1) % all.length, ArrowUp: (i - 1 + all.length) % all.length, Home: 0, End: all.length - 1 }[e.key];
    if (go !== undefined) { e.preventDefault(); all[go].focus(); }
    else if (e.key === "Escape" || e.key === "Tab") { e.preventDefault(); e.stopPropagation(); closeFileMenu(true); }
  });
  document.addEventListener("pointerdown", (e) => { if (!$("fileMenu").contains(e.target)) closeFileMenu(false); });
  addEventListener("blur", () => closeFileMenu(false));
  addEventListener("resize", () => closeFileMenu(false));
  $("tree").addEventListener("scroll", () => closeFileMenu(false));
  $("tree").addEventListener("contextmenu", (e) => {
    e.preventDefault();
    const r = e.target.closest(".tree-row"), btn = r?.querySelector("button");
    let { clientX: x, clientY: y } = e;
    if (r && !x && !y) { const b = r.getBoundingClientRect(); x = b.left + 24; y = b.bottom; }  // opened with the keyboard
    openFileMenu(x, y, r ? r.dataset.path : null, !!r?.dataset.dir, btn || null);
  });

  // One small dialog for names and folders. run(name, folder) does the work; an error stays in the dialog.
  let fileDlgRun = null;
  function fileDialog({ title, ok, label = "", name = null, folder = null, skip = () => false, hint = "", run }) {
    $("fileDlgTitle").textContent = title; $("fileDlgOk").textContent = ok;
    $("fileDlgHint").textContent = hint; $("fileDlgHint").hidden = !hint; $("fileDlgError").textContent = "";
    $("fileDlgNameRow").hidden = name === null; $("fileDlgNameLabel").textContent = label; $("fileDlgName").value = name ?? "";
    $("fileDlgFolderRow").hidden = folder === null;
    $("fileDlgFolder").innerHTML = "";
    for (const f of ["", ...(ed.data.folders || [])].filter(f => !skip(f))) $("fileDlgFolder").add(new Option(f || ROOT_LABEL, f, false, f === folder));
    fileDlgRun = run;
    $("fileDlg").showModal();
    if (name !== null) {  // the name is selected without its ending, ready to type over
      const inp = $("fileDlgName"), dot = name.lastIndexOf(".");
      inp.focus(); inp.setSelectionRange(0, dot > 0 ? dot : name.length);
    } else $("fileDlgFolder").focus();
  }
  $("fileDlgCancel").addEventListener("click", () => $("fileDlg").close());
  $("fileDlgForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const name = $("fileDlgName").value.trim();
    if (!$("fileDlgNameRow").hidden && (!name || /[\\/]/.test(name))) {
      $("fileDlgError").textContent = name ? "A name can't contain a slash. Choose the folder below instead." : "Type a name."; return;
    }
    $("fileDlgOk").disabled = true;
    try { await fileDlgRun(name, $("fileDlgFolder").value); $("fileDlg").close(); }
    catch (err) { $("fileDlgError").textContent = netMessage(err); }
    $("fileDlgOk").disabled = false;
  });

  // Run a file operation, then show the result; the open file stays open, also under a new path
  async function fileOp(url, body, moved = null) {
    if (ed.busy) throw new Error("The model is working on the project. Wait for it to finish, or press stop.");
    if (!(await settle())) throw new Error("Your unsaved changes couldn't be saved, so nothing was moved.");
    const main = ed.data.main;
    if (!(await take(api(url, body)))) return false;
    if (ed.data.main !== main) { ed.pdfStamp = 0; ed.pdf.url = null; }  // the main file moved: its PDF is built again
    const renamed = moved && ed.open && (ed.open === moved.from || ed.open.startsWith(moved.from + "/"))
      ? moved.to + ed.open.slice(moved.from.length) : null;
    if (renamed) ed.open = ed.dirty ? renamed : null;        // typed while it moved: that text stays, under the new name
    renderEditor();
    if (renamed && !ed.dirty && fileInfo(renamed)) await openFile(renamed, { quiet: true });
    else if (!ed.open || !fileInfo(ed.open)) { ed.open = null; ed.openText = ""; ed.dirty = false; await openFile(ed.data.main, { quiet: true }); }
    else renderSourceHead();
    if (ed.data.main !== main && ed.data.latex.engine) compile();
  }
  const show = (folder) => { for (let f = folder; f; f = dirOf(f)) ed.collapsed.delete(f); };  // open the folders around it
  function newFileIn(folder) {
    fileDialog({ title: "New file", ok: "Create", label: "Name", name: "untitled.tex", folder, hint: "A text file, such as .tex, .bib, .md or .txt.",
      run: async (name, dir) => { const p = joinPath(dir, name); show(dir); if (await fileOp("/new", { path: p }) !== false) await openFile(p); } });
  }
  function newFolderIn(folder) {
    fileDialog({ title: "New folder", ok: "Create", label: "Name", name: "", folder,
      run: async (name, dir) => { show(dir); await fileOp("/folder", { path: joinPath(dir, name) }); } });
  }
  function renamePath(path) {
    fileDialog({ title: `Rename ${baseOf(path)}`, ok: "Rename", label: "New name", name: baseOf(path),
      run: (name) => { const to = joinPath(dirOf(path), name); return fileOp("/rename", { path, new_path: to }, { from: path, to }); } });
  }
  async function moveInto(path, dir) {
    const to = joinPath(dir, baseOf(path));
    if (to === path) return;
    show(dir);
    await fileOp("/rename", { path, new_path: to }, { from: path, to });
  }
  function movePath(path) {
    fileDialog({ title: `Move ${baseOf(path)}`, ok: "Move", folder: dirOf(path), skip: (f) => f === path || f.startsWith(path + "/"),
      hint: "Files that refer to it (\\input, \\includegraphics) are not changed.", run: (_, dir) => moveInto(path, dir) });
  }
  function copyPath(path) {
    const b = baseOf(path), dot = b.lastIndexOf("."), name = dot > 0 ? `${b.slice(0, dot)}-copy${b.slice(dot)}` : `${b}-copy`;
    fileDialog({ title: `Copy ${b}`, ok: "Copy", label: "Name of the copy", name, folder: dirOf(path),
      run: async (n, dir) => { show(dir); await fileOp("/copy", { path, new_path: joinPath(dir, n) }); } });
  }
  async function deletePath(path, isDir) {
    const inside = isDir ? ed.data.files.filter(f => f.path.startsWith(path + "/")) : ed.data.files.filter(f => f.path === path);
    const lost = inside.some(f => !f.editable);
    const what = isDir ? `the folder ${path}` + (inside.length ? ` and the ${inside.length} file${inside.length > 1 ? "s" : ""} in it` : "") : path;
    if (!confirm(`Delete ${what}?` + (!inside.length ? "" : lost ? " Images and other non-text files can't be brought back."
                                                                 : " You can bring it back with the version list."))) return;
    try { await fileOp("/delete", { path }); } catch (err) { alert(netMessage(err)); }
  }
  let uploadFolder = null;  // set when the upload was started from a folder's menu
  function uploadTo(folder) { uploadFolder = folder; $("uploadInput").value = ""; $("uploadInput").click(); }

  // Drag a file or folder onto a folder (or the empty space below, for the top folder)
  const DRAG = "application/x-paperscriptor-path";
  let dragged = null;
  const dropFolder = (el) => { const r = el.closest?.(".tree-row"); return !r ? "" : r.dataset.dir ? r.dataset.path : dirOf(r.dataset.path); };
  const canDrop = (dir) => dragged !== null && dir !== dirOf(dragged) && dir !== dragged && !dir.startsWith(dragged + "/");
  function markDrop(dir) {
    $("tree").classList.toggle("drop-root", dir === "");
    document.querySelectorAll("#tree .drop-in").forEach(x => x.classList.remove("drop-in"));
    if (dir) [...document.querySelectorAll("#tree .tree-row")].find(r => r.dataset.dir && r.dataset.path === dir)?.classList.add("drop-in");
  }
  $("tree").addEventListener("dragstart", (e) => {
    const r = e.target.closest?.(".tree-row"); if (!r) return;
    dragged = r.dataset.path; e.dataTransfer.setData(DRAG, dragged); e.dataTransfer.effectAllowed = "move";
  });
  $("tree").addEventListener("dragend", () => { dragged = null; markDrop(null); });
  $("tree").addEventListener("dragover", (e) => {
    const dir = dropFolder(e.target), files = [...e.dataTransfer.types].includes("Files");
    if (files || canDrop(dir)) { e.preventDefault(); if (!files) e.dataTransfer.dropEffect = "move"; markDrop(dir); } else markDrop(null);
  });
  $("tree").addEventListener("dragleave", (e) => { if (!$("tree").contains(e.relatedTarget)) markDrop(null); });
  $("tree").addEventListener("drop", async (e) => {
    const dir = dropFolder(e.target), path = dragged; markDrop(null);
    if (path === null || !canDrop(dir)) return;  // files from outside: the pane's own drop handler uploads them
    e.preventDefault(); e.stopPropagation(); dragged = null;
    try { await moveInto(path, dir); } catch (err) { alert(netMessage(err)); }
  });

  // ----- source pane -----
  const hasDataView = (path) => /\.(csv|tsv|json|drawio)$/i.test(path);
  let viewRequest = 0;
  async function displayFile(preview, sheet = 0) {
    const path = ed.open, info = fileInfo(path), id = ed.id, token = ++viewRequest;
    const current = () => token === viewRequest && id === ed.id && path === ed.open;
    const viewer = $("viewer");
    const dataFile = info?.editable && hasDataView(path);
    ed.dataPreview = !!dataFile && preview;
    $("dataModes").hidden = !dataFile;
    $("dataPreview").setAttribute("aria-selected", String(ed.dataPreview));
    $("dataSource").setAttribute("aria-selected", String(!ed.dataPreview));
    const source = info?.editable && !ed.dataPreview;
    editor.show(source);
    viewer.hidden = !!source;
    viewer.replaceChildren();
    if (source) return;
    if (!info) { viewer.textContent = "File not found."; return; }
    if (info.kind === "image") {
      const img = document.createElement("img"); img.src = rawUrl(path); img.alt = path; viewer.appendChild(img);
    } else if (info.kind === "pdf") {
      const frame = document.createElement("iframe"); frame.src = rawUrl(path) + "#view=FitH"; frame.title = path; viewer.appendChild(frame);
    } else if (/\.(mp3|wav|ogg|m4a|mp4|webm|mov)$/i.test(path)) {
      const media = document.createElement(/\.(mp4|webm|mov)$/i.test(path) ? "video" : "audio");
      media.controls = true; media.preload = "metadata"; media.src = rawUrl(path);
      media.addEventListener("error", () => { if (current()) viewer.textContent = "This browser can't play the file. Download it to open it."; });
      viewer.append(media);
    } else {
      viewer.textContent = "Loading preview…";
      try {
        const data = dataFile && /\.json$/i.test(path)
          ? window.PSPreview.json(editor.get())
          : await api("/preview", { path, sheet, text: dataFile ? editor.get() : null });
        if (current() && data.kind === "diagram") showDiagram(viewer, data, path);
        else if (current()) window.PSPreview.render(viewer, data, index => displayFile(true, index));
      } catch (err) { if (current()) viewer.textContent = err.message; }
    }
  }
  // ----- diagrams: a .drawio file as it is in the paper, and draw.io's own editor in a window -----
  const DRAWIO = "https://embed.diagrams.net", dio = { frame: null, path: "", xml: "", timer: null };
  function showDiagram(viewer, d, path) {
    const box = document.createElement("div"), bar = document.createElement("div"); box.className = "file-preview"; bar.className = "file-preview-bar";
    const edit = makeBtn("Edit in draw.io", () => dioOpen(path, d.xml)); edit.className = "btn-sm btn-solid"; edit.disabled = !d.edit;
    const says = document.createElement("span"); says.setAttribute("role", "status");
    says.textContent = d.edit ? d.notes.join(" ") : "The draw.io editor needs the internet, which your network mode doesn't allow. The draw.io desktop app can open this file: download it, change it and upload it again.";
    bar.append(edit, says); box.append(bar);
    if (d.png) { const i = document.createElement("img"); i.className = "diagram"; i.src = `data:image/png;base64,${d.png}`; i.alt = `Diagram ${path}`; box.append(i); }
    viewer.replaceChildren(box);
  }
  function dioOpen(path, xml) {
    Object.assign(dio, { path, xml, frame: document.createElement("iframe") });
    $("drawioTitle").textContent = path; $("drawioNote").textContent = "Loading draw.io…";
    dio.frame.title = "draw.io editor"; dio.frame.src = `${DRAWIO}/?embed=1&proto=json&spin=1&libraries=1&saveAndExit=1&dark=${matchMedia("(prefers-color-scheme: dark)").matches ? 1 : 0}`;
    $("drawioFrame").replaceChildren(dio.frame); $("drawioDlg").showModal();
    dio.timer = setTimeout(() => { $("drawioNote").textContent = "draw.io doesn't answer. Check your internet connection, or open the file in the draw.io desktop app."; }, 20000);
  }
  function dioClose() { clearTimeout(dio.timer); dio.frame = null; $("drawioFrame").replaceChildren(); if ($("drawioDlg").open) $("drawioDlg").close(); }
  async function dioSave(xml) {
    if (ed.open !== dio.path || !xml) return false;
    editor.set(xml, true); ed.dirty = editor.get() !== ed.openText;
    if (!(await saveFile(true))) return false;
    dio.xml = xml; displayFile(true);
    return true;
  }
  window.addEventListener("message", async e => {
    if (e.origin !== DRAWIO || !dio.frame || e.source !== dio.frame.contentWindow) return;
    let m; try { m = JSON.parse(e.data); } catch { return; }
    const tell = x => dio.frame?.contentWindow.postMessage(JSON.stringify(x), DRAWIO);
    if (m.event === "init") { clearTimeout(dio.timer); $("drawioNote").textContent = ""; tell({ action: "load", xml: dio.xml, title: dio.path.split("/").pop(), autosave: 0 }); }
    else if (m.event === "save") {
      const ok = await dioSave(m.xml);
      if (ok) tell({ action: "status", message: "Saved", modified: false });
      if (ok && m.exit) dioClose();
    } else if (m.event === "exit" && (!m.modified || confirm("Close draw.io without saving the last changes?"))) dioClose();
  });
  $("drawioClose").addEventListener("click", () => { if (confirm("Close draw.io? Changes you didn't save there are lost.")) dioClose(); });
  $("drawioDlg").addEventListener("cancel", e => { e.preventDefault(); $("drawioClose").click(); });
  $("dataPreview").addEventListener("click", () => displayFile(true));
  $("dataSource").addEventListener("click", () => displayFile(false));

  function renderSourceHead() {
    const d = ed.data, p = ed.open, info = fileInfo(p);
    $("srcTitle").innerHTML = p ? `${ed.dirty ? '<span class="dirty">● </span>' : ""}<span></span>` : "No file open";
    if (p) $("srcTitle").lastChild.textContent = p;
    $("setMainBtn").hidden = !p || p === d.main || !p.toLowerCase().endsWith(".tex");
    $("saveBtn").hidden = !ed.dirty;
    $("deleteBtn").disabled = !p || p === d.main;
    $("deleteBtn").title = p === d.main ? "The main file can't be deleted" : "Delete this file";
    $("renameBtn").disabled = !p;
    $("downloadBtn").hidden = !info;
    if (info) $("downloadBtn").href = `/api/projects/${ed.id}/raw?path=${encodeURIComponent(p)}&download=1`;
    $("syncBtn").hidden = !(info && info.kind === "tex" && d.pdf);
    const here = (ed.people || []).filter(x => p && x.file === p).map(x => x.name);
    const note = p && ed.remote && ed.dirty ? `${ed.remote} changed this file. Save to merge their changes with yours.`
      : here.length ? `${here.join(", ")} ${here.length > 1 ? "are" : "is"} also in this file` : "";
    $("srcNote").textContent = note; $("srcNote").hidden = !note;
    $("srcNote").classList.toggle("warn", !!(ed.remote && ed.dirty));
  }

  async function openFile(path, { quiet = false, line = null } = {}) {
    if (!path) return;
    const paper = ed.id;
    if (ed.open !== path && (!(await settle()) || ed.id !== paper)) return;
    const info = fileInfo(path);
    const same = ed.open === path, id = ed.id, token = ++viewRequest;
    ed.open = path;
    if (!same) { ed.dirty = false; ed.openText = ""; }
    if (ed.selFile && ed.selFile !== path) setSelection("");
    renderTree(); renderSourceHead(); isRenderFile();
    if (!quiet) showSource();
    if (info?.editable && (!same || (!ed.openText && !ed.dirty))) {
      $("dataModes").hidden = true;
      editor.show(false); $("viewer").hidden = false; $("viewer").textContent = "Opening…";
      try {
        const d = await apiGet(`/file?path=${encodeURIComponent(path)}`);
        if (ed.id !== id || ed.open !== path || token !== viewRequest) return;
        ed.openText = d.text; ed.openHash = d.hash || ""; ed.remote = ""; editor.mode(path); editor.set(d.text, false); evMarks();
      } catch (err) { if (token === viewRequest) $("viewer").textContent = err.message; return; }
    }
    applyMode(); renderReview();
    await displayFile(!line && (same ? ed.dataPreview : !!ed.openText.trim()));
    if (ed.id !== id || ed.open !== path) return;
    if (line) setTimeout(() => { if (ed.id === id && ed.open === path) editor.jump(line); }, 30);
  }

  async function refreshOpen() {
    if (!ed.open || !fileInfo(ed.open)) { ed.open = null; ed.dirty = false; return openFile(ed.data.main, { quiet: true }); }
    if (ed.dirty) return;
    if (!fileInfo(ed.open).editable) return displayFile(true);
    try {
      const id = ed.id, path = ed.open;
      const d = await apiGet(`/file?path=${encodeURIComponent(path)}`);
      if (ed.id !== id || ed.open !== path) return;      // most papers have a main.tex
      if (!ed.dirty) { ed.openHash = d.hash || ""; ed.remote = ""; }
      if (d.text !== ed.openText && !ed.dirty) {
        ed.openText = d.text; editor.set(d.text, true); evMarks();
        if (ed.dataPreview) await displayFile(true);
      }
    } catch {}
    renderReview();
  }

  // ----- review of AI changes: highlighted in the document with Keep / Reject until reviewed -----
  function pendingChanges() {
    const out = [];
    for (const m of ed.data?.messages || []) {
      if (m.role !== "assistant" || !m.version) continue;
      for (const c of m.changes || []) if (!c.accepted && !c.undone) out.push({ ...c, version: m.version });
    }
    return out;
  }
  let outlineTimer = 0;
  function renderReview() {
    renderComments();
    if (ed.left === "outline") { clearTimeout(outlineTimer); outlineTimer = setTimeout(loadOutline, 400); }
    const all = pendingChanges();
    const bar = $("reviewBar");
    bar.hidden = !all.length || ed.busy;
    if (all.length) {
      const here = all.filter(c => c.file === ed.open).length;
      $("reviewCount").textContent = `${all.length} AI change${all.length > 1 ? "s" : ""} to review` +
        (here && here < all.length ? ` (${here} in this file)` : "");
    }
    if (!visual || !cm) return;
    if (ed.busy || ed.dirty || !fileInfo(ed.open)?.editable) { visual.review.clear(); return; }
    visual.review.set(all.filter(c => c.file === ed.open), { accept: acceptChange, reject: rejectChange });
  }
  async function acceptChange(c) {
    try { if (await take(api("/accept-changes", { version: c.version, change: c.id }))) { renderEditor(); renderReview(); } }
    catch (err) { alert(err.message); }
  }
  async function rejectChange(c) {
    if (ed.busy) return;
    if (!(await settle())) return;
    try {
      if (!(await take(api("/undo-change", { version: c.version, change: c.id })))) return;
      renderEditor();
      await refreshOpen();
      if (ed.data.latex.engine) compile();
    } catch (err) { alert(err.message); }
  }
  $("reviewKeepAll").addEventListener("click", async () => {
    try { if (await take(api("/accept-changes", {}))) { renderEditor(); renderReview(); } } catch (err) { alert(err.message); }
  });
  $("reviewNext").addEventListener("click", async () => {
    const all = pendingChanges(); if (!all.length) return;
    const here = all.filter(c => c.file === ed.open);
    const cur = editor.line();
    const files = [...new Set(all.map(c => c.file))];
    const nextFile = files[(files.indexOf(ed.open) + 1) % files.length];
    const next = here.find(c => c.line > cur) || all.find(c => c.file === nextFile);
    if (next.file !== ed.open || ed.dataPreview) await openFile(next.file, { line: next.line });
    else editor.jump(next.line);
  });

  function onEdited() {
    const was = ed.dirty;
    ed.dirty = editor.get() !== ed.openText;
    if (was !== ed.dirty) { renderSourceHead(); renderTree(); }
  }
  $("texEdit").addEventListener("input", onEdited);
  $("texEdit").addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && (e.key.toLowerCase() === "s" || e.key === "Enter")) { e.preventDefault(); saveOrCompile(); }
  });
  ["select", "mouseup", "keyup"].forEach(ev => $("texEdit").addEventListener(ev, () => {
    const ta = $("texEdit"), raw = ta.value.slice(ta.selectionStart, ta.selectionEnd), s = raw.trim();
    if (s) { const a = ta.selectionStart + (raw.length - raw.trimStart().length); setSelection(s, ed.open, { a, b: a + s.length }); }
  }));
  function saveOrCompile() { if (ed.dirty) saveFile(true); else compile(); }
  function setSelection(s, file = null, range = null) {
    ed.selection = s; ed.selFile = s ? file : null; ed.selRange = s ? range : null;
    $("selChip").hidden = !s;
    $("selText").textContent = s ? `Selected in ${file}: ${s.replace(/\s+/g, " ").slice(0, 100)}` : "";
  }
  $("selClear").addEventListener("click", () => setSelection(""));
  $("saveBtn").addEventListener("click", () => saveFile(true));

  // Saving sends the text this editor started from: if someone else (or the chat) changed the file since, the
  // server merges both. Changes to the same lines come back as a conflict, and the author decides.
  // One save at a time: the next one starts from what the last one wrote, not from the text before it.
  let saves = Promise.resolve();
  function saveFile(compileAfter) {
    const asked = ed.dirty, job = saves.then(() => {
      if (ed.dirty) return saveNow(compileAfter);
      if (asked && compileAfter && ed.data?.latex.engine) compile();      // the save before it wrote this text too
      return true;
    });
    saves = job.catch(() => {});
    return job;
  }
  // Everything typed is on the disk, also what was typed during a save. Call it before anything that replaces the text.
  async function settle() {
    while (ed.dirty) if (!(await saveFile(false))) return false;
    return true;
  }
  async function saveNow(compileAfter, force = false) {
    const id = ed.id, path = ed.open, text = editor.get();
    $("saveBtn").disabled = true; ed.saving = true;
    try {
      const r = await fetch(`/api/projects/${id}/file`, { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path, text, base: ed.openText, by: me.name, force }) });
      const d = await r.json().catch(() => ({}));
      if (ed.id !== id) {                    // the author left this paper: its answer says nothing about the one that is open now
        if (!r.ok) alert(`${path} of the paper you left wasn't saved: ${d.detail || "something went wrong"}`);
        return r.ok;
      }
      const gone = /no longer exists/.test(d.detail || "");   // renamed, moved or deleted since it was opened
      if (r.status === 409 && !force && (gone || /changed by someone else/.test(d.detail || ""))) {
        const ok = gone ? `create ${path} again with your text (you then have both files, if it was renamed)`
          : "save your version over theirs (theirs stays in the version history)";
        if (!confirm(`${d.detail}\n\nOK: ${ok}.\nCancel: keep editing without saving.`)) return false;
        return await saveNow(compileAfter, true);
      }
      if (!r.ok) throw new Error(typeof d.detail === "string" ? d.detail : "Something went wrong.");
      ed.data = d;
      const s = d.saved || { text, hash: "" };
      if (ed.open === path) {
        const merged = s.text !== text, typed = editor.get() !== text;     // someone else's changes are in it; typed on during the save
        if (merged && !typed) editor.set(s.text, true);
        // Text typed on top of what was sent doesn't have their changes, so the next save starts from what was sent and
        // the server merges again. The old hash stays: the page then still sees that the file on the disk is another one.
        if (merged && typed) ed.openText = text;
        else { ed.openText = s.text; ed.openHash = s.hash; ed.remote = ""; }
        ed.dirty = editor.get() !== ed.openText;
      }
      renderEditor();
      if (compileAfter && ed.data.latex.engine) compile();
      return true;
    } catch (err) { alert(netMessage(err)); return false; }
    finally { $("saveBtn").disabled = false; ed.saving = false; }
  }

  // ----- sharing: who else is here, and changes made by others (or by the chat in another tab) -----
  let pulseTimer = 0, pulsing = false;
  async function pulse() {
    if (!ed.id || !ed.data || document.hidden || pulsing) return;
    pulsing = true;
    const id = ed.id, path = ed.open && fileInfo(ed.open)?.editable ? ed.open : "";
    try {
      const d = await api("/pulse", { client: me.client, name: me.name, file: path, editing: !!ed.dirty });
      if (ed.id !== id) return;
      ed.people = d.people || []; renderPeople();
      if (ed.busy || ed.saving || ed.compiling) return;
      if (ed.stamp && d.stamp !== ed.stamp) {
        if (!(await take(apiGet("")))) return;
        renderEditor();
      }
      ed.stamp = d.stamp;
      const f = d.file;
      if (f && f.path === ed.open && ed.openHash && f.hash !== ed.openHash) {
        if (!ed.dirty) await refreshOpen();
        else if (ed.remote !== (f.by || "Someone")) { ed.remote = f.by || "Someone"; renderSourceHead(); }
      }
    } catch {} finally { pulsing = false; }
  }
  function startPulse() {
    clearInterval(pulseTimer); ed.stamp = ""; ed.people = [];
    pulseTimer = setInterval(pulse, sharingOn ? 2000 : 4000);
    if (sharingOn && !me.name) askName();
    pulse();
  }
  document.addEventListener("visibilitychange", () => { if (!document.hidden) pulse(); });
  function askName() {
    const n = (prompt("Your name, shown to the others working on this paper:", me.name) || "").trim().slice(0, 40);
    if (n) { me.name = n; store.set("my_name", n); }
    renderPeople();
  }
  function renderPeople() {
    const box = $("people"), others = ed.people || [];
    box.hidden = !sharingOn && !others.length;
    if (box.hidden) return;
    box.innerHTML = "";
    const you = document.createElement("button");
    you.type = "button"; you.className = "linkish"; you.title = "Change your name";
    you.textContent = `You: ${me.name || "no name"}`; you.addEventListener("click", askName);
    box.append(you);
    if (others.length) box.append(" · Also here: " + others.map(p => `${p.name}${p.file ? ` (${p.file}${p.editing ? ", editing" : ""})` : ""}`).join(", "));
    renderSourceHead();
  }

  $("setMainBtn").addEventListener("click", () => setMain(ed.open));
  $("mainSel").addEventListener("change", () => setMain($("mainSel").value));
  async function setMain(path) {
    if (!path || path === ed.data.main) return;
    if (!(await settle())) return;
    try {
      if (!(await take(api("/main", { path })))) return;
      ed.pdfStamp = 0; ed.pdf.url = null;
      renderEditor();
      if (ed.data.latex.engine) { showPdf(); compile(); }
    } catch (err) { alert(err.message); if (ed.data) $("mainSel").value = ed.data.main; }
  }

  $("newFileBtn").addEventListener("click", () => newFileIn(ed.open ? dirOf(ed.open) : ""));
  $("newFolderBtn").addEventListener("click", () => newFolderIn(""));
  $("renameBtn").addEventListener("click", () => { if (ed.open) renamePath(ed.open); });
  async function uploadFiles(files, folder = "") {
    if (!files.length) return;
    const fd = new FormData(); files.forEach(f => fd.append("files", f, f.name)); fd.append("folder", folder);
    $("uploadBtn").disabled = true;
    const id = ed.id;
    try {
      const r = await fetch(`/api/projects/${ed.id}/upload`, { method: "POST", body: fd });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.detail || "Upload failed.");
      if (ed.id === id) {
        ed.data = d; renderEditor();
        if (files.some(f => joinPath(folder, f.name) === ed.open)) await refreshOpen();
      }
    } catch (err) { alert(netMessage(err)); }
    $("uploadBtn").disabled = false;
  }
  $("uploadBtn").addEventListener("click", () => { uploadFolder = null; $("uploadInput").value = ""; $("uploadInput").click(); });
  // Refresh: read the project again from disk (files changed outside the app, or a list that looks out of date)
  $("refreshFilesBtn").addEventListener("click", async () => {
    const b = $("refreshFilesBtn");
    b.disabled = true; b.classList.add("spinning");
    try {
      if (await take(apiGet(""))) { renderEditor(); await refreshOpen(); }
    } catch (err) { alert(netMessage(err)); }
    b.disabled = false; b.classList.remove("spinning");
  });
  $("uploadInput").addEventListener("change", (e) => {
    const files = [...e.target.files]; if (!files.length) return;
    if (uploadFolder !== null) { const to = uploadFolder; uploadFolder = null; show(to); uploadFiles(files, to); return; }
    const dir = ed.open && ed.open.includes("/") ? ed.open.slice(0, ed.open.lastIndexOf("/")) : "";
    const folder = dir && confirm(`Put the files in the folder "${dir}"?\n\nPress Cancel to put them in the top folder.`) ? dir : "";
    uploadFiles(files, folder);
  });
  (() => {   // drag and drop onto the Files pane
    const pane = document.querySelector(".ed-grid .files");
    ["dragenter", "dragover"].forEach(ev => pane.addEventListener(ev, (e) => { if ([...e.dataTransfer.types].includes("Files")) { e.preventDefault(); pane.classList.add("drag-over"); } }));
    ["dragleave", "drop"].forEach(ev => pane.addEventListener(ev, (e) => { if (ev === "dragleave" && pane.contains(e.relatedTarget)) return; pane.classList.remove("drag-over"); }));
    pane.addEventListener("drop", (e) => { e.preventDefault(); const to = e.target.closest("#tree") ? dropFolder(e.target) : ""; show(to); uploadFiles([...e.dataTransfer.files], to); });
  })();
  $("deleteBtn").addEventListener("click", () => { if (ed.open && ed.open !== ed.data.main) deletePath(ed.open, false); });

  // ----- versions -----
  $("versionSel").addEventListener("change", () => {
    const n = Number($("versionSel").value);
    if (n !== ed.data.version) restoreVersion(n);
  });
  async function restoreVersion(n) {
    if (ed.busy) return;
    const id = ed.id, discard = ed.dirty;
    if (discard && !confirm("Discard your unsaved changes?")) { $("versionSel").value = String(ed.data.version); return; }
    try {
      try {
        if (!(await take(api("/restore", { version: n })))) return;
      } catch (err) {
        // a version saved before versions kept their results: the server explains, the author decides
        if (!/text only/i.test(err.message) || ed.id !== id) throw err;
        if (!confirm(err.message)) { $("versionSel").value = String(ed.data.version); return; }
        if (!(await take(api("/restore", { version: n, text_only: true })))) return;
      }
      if (discard) ed.dirty = false;          // not what was typed since
      renderEditor();
      await refreshOpen();
      if (ed.data.latex.engine) compile();
    } catch (err) { alert(err.message); }
  }

  // ----- messages -----
  $("clearChatBtn").addEventListener("click", async () => {
    if (ed.busy) { alert("The chat is working on a request. Stop it first, then clear the chat."); return; }
    if (!ed.data?.messages.length) return;
    if (!confirm("Clear this paper's chat for everyone?\n\nFiles and versions stay, and any version can still be restored. The Keep and Undo buttons on old chat edits go away.")) return;
    try { if (await take(api("/chat/clear"))) renderEditor(); } catch (err) { alert(netMessage(err)); }
  });
  function renderMessages() {
    const box = $("msgs"); box.innerHTML = "";
    const msgs = ed.data.messages;
    if (!msgs.length && !ed.busy) {
      const div = document.createElement("div"); div.className = "chat-empty";
      div.innerHTML = `<h2>What should change?</h2>
        <p>Ask in plain words. The model can edit any text file in the project, several at once, and can add real,
        checked references. Select text in the editor to point at a passage, or attach notes and results with the clip.
        ${ed.data.has_inputs ? "" : " This project has no notes or results attached, so the model won't add new numbers."}</p>
        <div class="suggest"></div>`;
      SUGGESTIONS.forEach(s => {
        const b = document.createElement("button"); b.type = "button"; b.textContent = s;
        b.addEventListener("click", () => { $("prompt").value = s; autoGrow(); $("prompt").focus(); });
        div.querySelector(".suggest").appendChild(b);
      });
      box.appendChild(div);
    }
    const lastEdit = [...msgs].reverse().find(m => m.role === "assistant" && m.version);
    for (const m of msgs) box.appendChild(messageEl(m, m === lastEdit && m.version === ed.data.version));
    if (ed.busy) {
      const t = document.createElement("div"); t.className = "msg assistant"; t.id = "liveMsg";
      t.innerHTML = `<div id="liveText"></div><div class="live-stage"><span class="spinner"></span><span id="liveStage">Thinking…</span></div>`;
      box.appendChild(t);
    }
    scrollChat();
  }

  function messageEl(m, isLatest) {
    const div = document.createElement("div");
    if (m.role === "event") { div.className = "event"; div.textContent = m.text; return div; }
    div.className = `msg ${m.role}${m.error ? " error" : ""}`;
    if (m.attachments?.length) {
      const a = document.createElement("div"); a.className = "atts";
      m.attachments.forEach(n => { const s = document.createElement("span"); s.textContent = n; a.appendChild(s); });
      div.appendChild(a);
    }
    if (m.selection) {
      const q = document.createElement("div"); q.className = "quote";
      q.textContent = (m.selection_file ? `${m.selection_file}: ` : "") + m.selection; div.appendChild(q);
    }
    div.appendChild(document.createTextNode(m.text));
    if (m.role === "assistant" && m.version) {
      const foot = document.createElement("div"); foot.className = "msg-foot";
      if (!m.diff || typeof m.diff !== "object") m.diff = { added: 0, removed: 0, files: [], text: String(m.diff || "") };
      const files = m.diff.files || [];
      foot.innerHTML = `<span><span class="add">+${m.diff.added}</span> <span class="del">−${m.diff.removed}</span> lines${files.length > 1 ? ` in ${files.length} files` : ""} · v${m.version}</span>`;
      const show = document.createElement("button"); show.type = "button"; show.textContent = "Show changes";
      show.setAttribute("aria-expanded", "false");
      let pre = null;
      show.addEventListener("click", () => {
        if (!pre) { pre = diffEl(m.diff.text); div.appendChild(pre); } else pre.hidden = !pre.hidden;
        const open = !pre.hidden; show.textContent = open ? "Hide changes" : "Show changes";
        show.setAttribute("aria-expanded", String(open));
      });
      foot.appendChild(show);
      if (isLatest && m.prev_version) {
        const undo = document.createElement("button"); undo.type = "button"; undo.textContent = "Undo";
        undo.addEventListener("click", () => restoreVersion(m.prev_version));
        foot.appendChild(undo);
      }
      if (m.changes?.length) {
        const rev = document.createElement("button"); rev.type = "button";
        rev.textContent = `${m.changes.length} change${m.changes.length > 1 ? "s" : ""}`;
        rev.setAttribute("aria-expanded", "false");
        let list = null;
        rev.addEventListener("click", () => {
          if (!list) { list = changesEl(m); div.appendChild(list); } else list.hidden = !list.hidden;
          rev.setAttribute("aria-expanded", String(!list.hidden));
        });
        foot.appendChild(rev);
      }
      if (files.length) {
        const fl = document.createElement("div"); fl.className = "msg-files";
        files.forEach((p, i) => {
          if (i) fl.appendChild(document.createTextNode(", "));
          const a = document.createElement("a"); a.href = "#"; a.textContent = p;
          a.addEventListener("click", (e) => { e.preventDefault(); if (fileInfo(p)) openFile(p); });
          fl.appendChild(a);
        });
        foot.appendChild(fl);
      }
      div.appendChild(foot);
    } else if (m.role === "assistant" && (m.tokens || m.cost) && !m.error) {
      const foot = document.createElement("div"); foot.className = "msg-foot"; foot.textContent = "No files changed.";
      div.appendChild(foot);
    }
    return div;
  }

  // One row per changed block: where, what it was, what it is now, flagged numbers, and an Undo for just that change.
  function changesEl(m) {
    const box = document.createElement("div"); box.className = "changes";
    for (const c of m.changes) {
      const row = document.createElement("div"); row.className = "change" + (c.undone ? " undone" : "");
      const head = document.createElement("div"); head.className = "change-head";
      const where = document.createElement("a"); where.href = "#";
      where.textContent = c.moved_from ? `${c.moved_from} moved to ${c.file}${c.old !== c.new ? ", with edits" : ""}`
        : c.created ? `${c.file} (new file)` : `${c.file}, line ${c.line}`;
      where.addEventListener("click", (e) => { e.preventDefault(); if (fileInfo(c.file)) openFile(c.file, { line: c.line }); });
      head.appendChild(where);
      if (c.undone || c.accepted) {
        head.appendChild(Object.assign(document.createElement("span"), { className: "change-state", textContent: c.undone ? "Rejected" : "Kept" }));
      } else {
        const keep = document.createElement("button"); keep.type = "button"; keep.textContent = "Keep";
        keep.setAttribute("aria-label", `Keep the change in ${c.file} at line ${c.line}`);
        keep.addEventListener("click", () => acceptChange({ ...c, version: m.version }));
        const btn = document.createElement("button"); btn.type = "button"; btn.textContent = "Reject";
        btn.setAttribute("aria-label", `Reject the change in ${c.file} at line ${c.line}`);
        btn.addEventListener("click", () => rejectChange({ ...c, version: m.version }));
        const grp = document.createElement("span"); grp.className = "change-btns"; grp.append(keep, btn);
        head.appendChild(grp);
      }
      row.appendChild(head);
      if (c.why) { const w = document.createElement("div"); w.className = "change-why"; w.textContent = c.why; row.appendChild(w); }
      if (c.old && !c.created && !c.moved_from && !/\.drawio$/i.test(c.file)) { const o = document.createElement("div"); o.className = "change-old"; o.textContent = c.old.slice(0, 600); row.appendChild(o); }
      const drawing = /\.drawio$/i.test(c.file);
      if (drawing) { const n = document.createElement("div"); n.className = "change-new"; n.textContent = "The diagram was drawn. Open it to see or edit it."; row.appendChild(n); }
      if (c.new && !c.moved_from && !drawing) { const n = document.createElement("div"); n.className = "change-new"; n.textContent = c.new.slice(0, 600); row.appendChild(n); }
      if (c.numbers?.length) {
        const w = document.createElement("div"); w.className = "change-warn";
        w.textContent = `Check: ${c.numbers.join(", ")} (not in your notes or results)`;
        row.appendChild(w);
      }
      if (c.mismatches?.length) {
        const w = document.createElement("div"); w.className = "change-warn";
        w.textContent = `Doesn't match your notes or results: ${c.mismatches.join("; ")}`;
        row.appendChild(w);
      }
      box.appendChild(row);
    }
    return box;
  }

  function diffEl(text) {
    const pre = document.createElement("pre"); pre.className = "diff";
    for (const line of text.split("\n")) {
      const s = document.createElement("span");
      s.className = line.startsWith("### ") ? "d-file" : line.startsWith("+") ? "d-add" : line.startsWith("-") ? "d-del" : line.startsWith("@@") ? "d-hunk" : "";
      s.textContent = line.startsWith("### ") ? line.slice(4) : line.startsWith("@@") ? "···" : line || " ";
      pre.appendChild(s);
    }
    return pre;
  }

  // ----- PDF: PDF.js viewer that keeps your place, with the browser viewer as fallback -----
  function emptyState(title, text, buttons = []) {
    const div = document.createElement("div"); div.className = "pv-empty";
    const h = document.createElement("h2"); h.textContent = title; div.appendChild(h);
    if (text) { const p = document.createElement("p"); p.textContent = text; div.appendChild(p); }
    if (buttons.length) {
      const row = document.createElement("div"); row.className = "actions"; row.style.justifyContent = "center";
      buttons.forEach(b => row.appendChild(b)); div.appendChild(row);
    }
    return div;
  }
  function makeBtn(label, onClick, solid) {
    const b = document.createElement("button"); b.type = "button"; b.textContent = label;
    if (solid) b.className = "btn-solid"; b.addEventListener("click", onClick); return b;
  }
  function statusPill(text, spin = true) {
    const s = document.createElement("div"); s.className = "pill-status"; s.setAttribute("role", "status");
    s.innerHTML = `${spin ? '<span class="spinner"></span>' : ""}<span></span>`; s.lastChild.textContent = text; return s;
  }
  function withSpinner(el) { el.querySelector(".pv-empty").prepend(Object.assign(document.createElement("span"), { className: "spinner" })); }

  let pdfjsLib = null;
  async function loadPdfjs() {
    if (pdfjsLib) return pdfjsLib;
    const mod = await import(PDFJS + "pdf.min.mjs");
    mod.GlobalWorkerOptions.workerSrc = PDFJS + "pdf.worker.min.mjs";
    return (pdfjsLib = mod);
  }

  function renderSetupBanner() {
    const d = ed.data, lt = d.latex, b = $("setupBanner");
    b.hidden = !!lt.engine || !d.pdf;   // with no PDF at all, the big empty state offers setup instead
    if (b.hidden) return;
    b.innerHTML = "";
    const p = document.createElement("p");
    if (lt.installing) {
      b.appendChild(Object.assign(document.createElement("span"), { className: "spinner" }));
      p.textContent = "Setting up PDF preview: downloading Tectonic (about 21 MB). This happens only once.";
      b.appendChild(p);
      return;
    }
    p.textContent = (lt.error ? lt.error + " " : "") +
      "This PDF came with your project, so it won't change when you edit. To rebuild it, set up a LaTeX engine once" +
      (lt.can_install ? " (free, about 21 MB)." : ": install TeX Live or Tectonic, then reload this page.");
    b.appendChild(p);
    if (lt.can_install) b.appendChild(makeBtn(lt.error ? "Try again" : "Set up PDF preview", setupLatex, true));
  }

  function renderPdf() {
    const d = ed.data, pane = $("panePdf"), lt = d.latex;
    renderSetupBanner();
    pane.querySelectorAll(".pill-status").forEach(x => x.remove());
    $("zoomBar").hidden = !d.pdf || ed.pdf.failed;
    if (d.pdf) {
      const url = `/api/projects/${ed.id}/pdf?t=${d.pdf_mtime}`;
      if (ed.pdfStamp !== d.pdf_mtime || !pane.querySelector(".pdfv, iframe")) { ed.pdfStamp = d.pdf_mtime; showPdfDoc(url); }
      if (ed.compiling) pane.appendChild(statusPill(`Compiling ${d.main}…`));
      return;
    }
    ed.pdf.doc = null; $("pageInd").textContent = "";
    pane.innerHTML = "";
    if (ed.compiling) {
      pane.appendChild(emptyState(`Compiling ${d.main}…`, "The first time can take a few minutes while LaTeX packages download.")); withSpinner(pane);
    } else if (lt.installing) {
      pane.appendChild(emptyState("Setting up PDF preview…", "Downloading Tectonic (about 21 MB). This happens only once.")); withSpinner(pane);
    } else if (!lt.engine) {
      pane.appendChild(emptyState("PDF preview needs LaTeX",
        (lt.error ? lt.error + " " : "") + (lt.can_install
          ? "Press the button to download Tectonic, a free LaTeX engine (about 21 MB, from GitHub). The first compile then downloads the LaTeX packages it needs. If you already use MiKTeX or TeX Live, it's used instead."
          : "Install TeX Live or Tectonic, then reload this page."),
        lt.can_install ? [makeBtn("Set up PDF preview", setupLatex, true)] : []));
    } else {
      const c = d.compile;
      pane.appendChild(emptyState(c && !c.pdf ? "The PDF couldn't be built" : "No PDF yet",
        c && !c.pdf ? "See the errors above. You can ask the chat to fix them." : `Main file: ${d.main}`, [makeBtn("Compile", compile, true)]));
    }
  }

  function currentPdfPos() {
    const v = $("panePdf").querySelector(".pdfv"); if (!v || !ed.pdf.pages.length) return null;
    const top = v.scrollTop;
    for (const p of ed.pdf.pages) {
      if (p.div.offsetTop + p.div.offsetHeight > top) return { page: p.num, frac: Math.max(0, (top - p.div.offsetTop) / p.div.offsetHeight) };
    }
    return null;
  }
  function pdfScale(baseWidth, container) {
    if (ed.pdf.scale === "fit") return Math.max(0.3, (container.clientWidth - 32) / baseWidth);
    return ed.pdf.scale;
  }

  async function showPdfDoc(url, keepPos = true) {
    const pane = $("panePdf");
    if (ed.pdf.failed) { pane.innerHTML = ""; const f = document.createElement("iframe"); f.title = "PDF preview"; f.src = url + "#view=FitH"; pane.appendChild(f); return; }
    const token = ++ed.pdf.token;
    const pos = keepPos ? currentPdfPos() : null;
    let lib, doc;
    try { lib = await loadPdfjs(); } catch (err) {
      console.warn("PDF.js unavailable, using the browser viewer", err);
      ed.pdf.failed = true; $("zoomBar").hidden = true;
      return showPdfDoc(url, false);
    }
    // in one piece: a compile can replace the file while its parts are read. That, or a slow disk, passes: try again
    for (let n = 1; !doc; n++) {
      try { doc = await lib.getDocument({ url, isEvalSupported: false, disableRange: true, disableStream: true }).promise; } catch (err) {
        if (token !== ed.pdf.token) return;
        if (n < 4) { await new Promise(r => setTimeout(r, 400 * n)); if (token !== ed.pdf.token) return; continue; }
        console.warn("The PDF couldn't be read", err);
        ed.pdfStamp = null;                // the next compile, or opening the paper again, starts over
        if (!pane.querySelector(".pdfv")) { pane.innerHTML = ""; pane.appendChild(emptyState("The PDF couldn't be shown", "Compile again, or open it with the PDF button above.", [makeBtn("Compile", compile, true)])); }
        return;
      }
    }
    if (token !== ed.pdf.token) { doc.destroy(); return; }
    const old = ed.pdf.doc;
    const first = await doc.getPage(1);
    const base = first.getViewport({ scale: 1 });
    let viewer = pane.querySelector(".pdfv");
    const fresh = !viewer;
    const holder = document.createElement("div");
    const scale = pdfScale(base.width, viewer || pane);
    const pages = [];
    for (let n = 1; n <= doc.numPages; n++) {
      const div = document.createElement("div"); div.className = "pdfv-page"; div.dataset.page = n;
      div.style.width = `${base.width * scale}px`; div.style.height = `${base.height * scale}px`;
      holder.appendChild(div);
      pages.push({ num: n, div, rendered: false, scale });
    }
    ed.pdf.doc = doc; ed.pdf.url = url; ed.pdf.pages = pages; ed.pdf.base = base;
    // Render the pages around the old position before swapping, so the view doesn't jump or flash
    const target = pos ? Math.min(pos.page, doc.numPages) : 1;
    await Promise.all(pages.filter(p => Math.abs(p.num - target) <= 1).map(p => renderPage(p, token)));
    if (token !== ed.pdf.token) return;
    if (old && old !== doc) old.destroy();
    if (fresh) {
      pane.innerHTML = "";
      viewer = document.createElement("div"); viewer.className = "pdfv"; viewer.tabIndex = 0;
      viewer.setAttribute("aria-label", "PDF preview. Double-click to jump to the source.");
      pane.appendChild(viewer);
      viewer.addEventListener("scroll", onPdfScroll, { passive: true });
      viewer.addEventListener("dblclick", onPdfDblClick);
    }
    viewer.replaceChildren(...holder.childNodes);
    if (pos) { const p = pages[target - 1]; viewer.scrollTop = p.div.offsetTop + pos.frac * p.div.offsetHeight; }
    else viewer.scrollTop = 0;
    if (ed.compiling) pane.appendChild(statusPill(`Compiling ${ed.data.main}…`));
    observePages(viewer);
    updateZoomLabel(); onPdfScroll();
  }

  let pageObserver = null;
  function observePages(viewer) {
    pageObserver?.disconnect();
    const token = ed.pdf.token;
    pageObserver = new IntersectionObserver((entries) => {
      for (const e of entries) {
        if (!e.isIntersecting) continue;
        const p = ed.pdf.pages[Number(e.target.dataset.page) - 1];
        if (p && !p.rendered) renderPage(p, token);
      }
    }, { root: viewer, rootMargin: "600px 0px" });
    ed.pdf.pages.forEach(p => pageObserver.observe(p.div));
  }

  async function renderPage(p, token) {
    if (p.rendered || !ed.pdf.doc) return;
    p.rendered = true;
    try {
      const page = await ed.pdf.doc.getPage(p.num);
      if (token !== ed.pdf.token) return;
      const dpr = Math.min(window.devicePixelRatio || 1, 2.5);
      const vp = page.getViewport({ scale: p.scale * dpr });
      const canvas = document.createElement("canvas");
      canvas.width = Math.floor(vp.width); canvas.height = Math.floor(vp.height);
      canvas.setAttribute("aria-label", `Page ${p.num}`);
      await page.render({ canvasContext: canvas.getContext("2d"), viewport: vp }).promise;
      if (token !== ed.pdf.token) return;
      p.div.querySelector("canvas")?.remove();
      p.div.prepend(canvas);
    } catch (err) { p.rendered = false; }
  }

  function onPdfScroll() {
    const pos = currentPdfPos();
    $("pageInd").textContent = pos && ed.pdf.doc ? `${pos.page} / ${ed.pdf.doc.numPages}` : "";
  }
  function updateZoomLabel() {
    const p = ed.pdf.pages[0];
    $("zoomFit").textContent = ed.pdf.scale === "fit" ? "Fit" : `${Math.round((p ? p.scale : 1) * 100)}%`;
  }
  function setZoom(next) {
    if (!ed.pdf.doc) return;
    ed.pdf.scale = next;
    showPdfDoc(ed.pdf.url, true);
  }
  $("zoomFit").addEventListener("click", () => setZoom("fit"));
  $("zoomIn").addEventListener("click", () => { const s = ed.pdf.pages[0]?.scale || 1; setZoom(Math.min(4, +(s * 1.2).toFixed(2))); });
  $("zoomOut").addEventListener("click", () => { const s = ed.pdf.pages[0]?.scale || 1; setZoom(Math.max(0.3, +(s / 1.2).toFixed(2))); });
  let refitTimer = null;
  function refitPdf() {
    if (!ed.pdf.doc || ed.pdf.scale !== "fit") return;
    const v = $("panePdf").querySelector(".pdfv"); if (!v || !v.clientWidth) return;
    const want = pdfScale(ed.pdf.base.width, v);
    if (Math.abs(want - (ed.pdf.pages[0]?.scale || 0)) > 0.01) showPdfDoc(ed.pdf.url, true);
  }
  new ResizeObserver(() => { clearTimeout(refitTimer); refitTimer = setTimeout(refitPdf, 250); }).observe($("panePdf"));

  // ----- adjustable column widths: drag a border between panes, double-click it to reset -----
  (function columnResizers() {
    const grid = $("edGrid"); if (!grid) return;
    const KEY = "ps.columns";
    let saved = {};
    try { saved = JSON.parse(store.get(KEY) || "{}") || {}; } catch { saved = {}; }
    const sec = (cls) => grid.querySelector(`:scope > section.${cls}`);
    const files = sec("files"), source = sec("source"), preview = sec("preview"), chat = sec("chat");
    const shown = (el) => !!el && el.offsetWidth > 0;
    const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
    function apply() {
      const set = (name, v) => (v ? grid.style.setProperty(name, v) : grid.style.removeProperty(name));
      set("--w-files", saved.files && saved.files + "px");
      set("--w-chat", saved.chat && saved.chat + "px");
      set("--fr-src", saved.split && saved.split + "fr");
      set("--fr-pdf", saved.split && (1 - saved.split).toFixed(3) + "fr");
    }
    const handles = {};
    for (const [k, label] of [["files", "Resize the Files column"], ["split", "Resize the source and PDF columns"], ["chat", "Resize the Chat column"]]) {
      const h = document.createElement("div");
      h.className = "col-handle"; h.dataset.col = k; h.tabIndex = 0;
      h.setAttribute("role", "separator"); h.setAttribute("aria-orientation", "vertical");
      h.setAttribute("aria-label", label); h.title = "Drag to resize. Double-click to reset.";
      grid.prepend(h); handles[k] = h;
    }
    function place() {
      const g = grid.getBoundingClientRect(); if (!g.width) return;
      const at = (h, x, on) => {
        h.hidden = !on; if (!on) return;
        h.style.left = (x - g.left) + "px";
        h.setAttribute("aria-valuenow", String(Math.round(((x - g.left) / g.width) * 100)));
      };
      at(handles.files, files.getBoundingClientRect().right, shown(files) && (shown(source) || shown(preview)));
      at(handles.split, source.getBoundingClientRect().right, shown(source) && shown(preview));
      at(handles.chat, chat.getBoundingClientRect().left, shown(chat) && (shown(source) || shown(preview)));
    }
    function setFromX(k, x) {
      const g = grid.getBoundingClientRect();
      const mid = shown(source) && shown(preview) ? 520 : 300;   // room the middle columns keep
      if (k === "files") saved.files = Math.round(clamp(x - g.left, 150, Math.min(480, g.width - (shown(chat) ? chat.offsetWidth : 0) - mid)));
      else if (k === "chat") saved.chat = Math.round(clamp(g.right - x, 280, Math.min(720, g.width - (shown(files) ? files.offsetWidth : 0) - mid)));
      else {
        const l = source.getBoundingClientRect().left, r = preview.getBoundingClientRect().right;
        saved.split = +clamp((x - l) / (r - l), 0.2, 0.8).toFixed(3);
      }
      apply(); place();
    }
    function done() {
      store.set(KEY, JSON.stringify(saved));
      if (cm) cm.refresh();
    }
    let drag = null;
    for (const h of Object.values(handles)) {
      h.addEventListener("pointerdown", (e) => {
        if (e.button !== 0) return;
        e.preventDefault(); h.setPointerCapture(e.pointerId);
        drag = h.dataset.col; h.classList.add("dragging"); document.body.classList.add("col-dragging");
      });
      h.addEventListener("pointermove", (e) => { if (drag) setFromX(drag, e.clientX); });
      const end = () => {
        if (!drag) return;
        drag = null; h.classList.remove("dragging"); document.body.classList.remove("col-dragging"); done();
      };
      h.addEventListener("pointerup", end);
      h.addEventListener("pointercancel", end);
      h.addEventListener("lostpointercapture", end);
      h.addEventListener("dblclick", () => { delete saved[h.dataset.col]; apply(); place(); done(); });
      h.addEventListener("keydown", (e) => {
        if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
        e.preventDefault();
        const step = (e.shiftKey ? 64 : 16) * (e.key === "ArrowLeft" ? -1 : 1);
        setFromX(h.dataset.col, h.getBoundingClientRect().left + h.offsetWidth / 2 + step); done();
      });
    }
    apply();
    const ro = new ResizeObserver(place);
    ro.observe(grid); [files, source, preview, chat].forEach((s) => s && ro.observe(s));
  })();

  async function onPdfDblClick(e) {
    const pageDiv = e.target.closest(".pdfv-page"); if (!pageDiv) return;
    const p = ed.pdf.pages[Number(pageDiv.dataset.page) - 1];
    const rect = pageDiv.getBoundingClientRect();
    const x = (e.clientX - rect.left) / p.scale, y = (e.clientY - rect.top) / p.scale;
    try {
      const hit = await apiGet(`/synctex/inverse?page=${p.num}&x=${x.toFixed(1)}&y=${y.toFixed(1)}`);
      await openFile(hit.path, { line: hit.line });
    } catch (err) { flashPill(err.message); }
  }
  async function syncToPdf() {
    if (!ed.open || !ed.pdf.doc) return;
    try {
      const hit = await apiGet(`/synctex/forward?path=${encodeURIComponent(ed.open)}&line=${editor.line()}`);
      showPdf();
      const p = ed.pdf.pages[hit.page - 1], v = $("panePdf").querySelector(".pdfv");
      if (!p || !v) return;
      v.scrollTo({ top: Math.max(0, p.div.offsetTop + hit.y * p.scale - 120), behavior: smooth() });
      const mark = document.createElement("div"); mark.className = "pdfv-mark"; mark.style.top = `${hit.y * p.scale}px`;
      p.div.appendChild(mark); setTimeout(() => mark.remove(), 2000);
    } catch (err) { flashPill(err.message); }
  }
  $("syncBtn").addEventListener("click", syncToPdf);
  function flashPill(text) {
    const pill = statusPill(text, false); $("panePdf").appendChild(pill); setTimeout(() => pill.remove(), 3500);
  }

  function renderMissing() {
    const c = ed.data.compile, b = $("missingBanner");
    const list = c && c.main === ed.data.main && !ed.compiling ? (c.missing || []) : [];
    b.hidden = !list.length; if (!list.length) return;
    b.innerHTML = "";
    const p = document.createElement("p");
    p.textContent = `${list.length} figure${list.length > 1 ? "s are" : " is"} missing from the project, so grey placeholders are shown. ` +
      "Upload the image files (or drag them onto Files) and the PDF updates.";
    b.appendChild(p);
    b.appendChild(makeBtn("Upload figures", () => { $("figUploadInput").value = ""; $("figUploadInput").click(); }, true));
    const ul = document.createElement("ul"); ul.className = "fig-list";
    list.forEach(m => {
      const li = document.createElement("li");
      const btn = document.createElement("button"); btn.type = "button";
      btn.textContent = `${m.name} (${m.file}, line ${m.line})`;
      btn.addEventListener("click", () => openFile(m.file, { line: m.line }));
      li.appendChild(btn); ul.appendChild(li);
    });
    b.appendChild(ul);
  }
  // Put each uploaded figure where the paper expects it (e.g. figures/fig1.png), matching by file name
  $("figUploadInput").addEventListener("change", async (e) => {
    const files = [...e.target.files]; if (!files.length) return;
    const wanted = (ed.data.compile?.missing || []).map(m => m.name);
    const groups = {};
    for (const f of files) {
      const hit = wanted.find(w => w.split("/").pop().toLowerCase() === f.name.toLowerCase()) ||
                  wanted.find(w => w.split("/").pop().replace(/\.[^.]+$/, "").toLowerCase() === f.name.replace(/\.[^.]+$/, "").toLowerCase());
      const folder = hit && hit.includes("/") ? hit.slice(0, hit.lastIndexOf("/")) : "";
      (groups[folder] ||= []).push(f);
    }
    for (const [folder, list] of Object.entries(groups)) await uploadFiles(list, folder);
    if (ed.data.latex.engine) compile();
  });

  function renderBanner() {
    renderMissing();
    const c = ed.data.compile, b = $("errBanner");
    const show = c && !ed.compiling && c.version === ed.data.version && c.main === ed.data.main && ed.data.latex.engine;
    // records from before version 2 have LaTeX's own errors only
    const list = c?.problems || (c?.errors || []).map(e => ({ cause: "paper", what: e.message, fix: "", file: e.file, line: e.line }));
    b.hidden = !show || (!list.length && !!c.pdf); if (b.hidden) return;
    b.innerHTML = ""; b.classList.toggle("warn", !!c.pdf);
    // a failed build keeps the last good PDF on screen: say which version it shows
    const old = !c.pdf && ed.data.pdf && ed.data.pdf_version && ed.data.pdf_version !== c.version ? ` The PDF shown is from version ${ed.data.pdf_version}.` : "";
    const row = document.createElement("div"), p = document.createElement("p"); row.className = "is-banner";
    const count = {};
    list.forEach(i => { count[i.cause] = (count[i.cause] || 0) + 1; });
    const where = { setup: "in your setup", paper: "in the paper", venue: "with the venue's rules", model: "with the AI model", service: "with an online service", app: "in PaperScriptor" };
    const by = Object.entries(count).map(([cause, n], k) => `${n}${k ? "" : ` problem${n > 1 ? "s" : ""}`} ${where[cause]}`);
    p.textContent = (c.pdf ? "" : "The PDF couldn't be built. ") +
      (list.length === 1 ? `${IS_CAUSE[list[0].cause]}: ${list[0].what}` : list.length ? `${by.join(", ")}.` : c.message || "") + old;
    row.appendChild(p);
    const auto = list.filter(i => i.auto).map(i => i.id);
    if (auto.length) row.appendChild(makeBtn(auto.length > 1 ? `Fix ${auto.length}` : "Fix this", () => isFix(auto), true));
    if (list.length) row.appendChild(makeBtn("Show issues", () => { setLeft("issues"); if (isSmall()) setPane("files"); }));
    const ask = list.filter(i => !i.auto && i.cause === "paper");
    if (ask.length) row.appendChild(makeBtn("Ask the chat", () => isAskChat(ask)));
    b.appendChild(row);
  }

  async function compile() {
    if (!ed.data) return;
    if (ed.compiling) { ed.again = ed.id; return; }        // the running build has the text as it was when it started
    if (!ed.data.latex.engine) {
      if (!ed.data.latex.installing && ed.data.latex.can_install &&
          confirm("Compiling needs a LaTeX engine, which isn't set up yet.\n\nDownload Tectonic now? It's free, about 21 MB from GitHub, and only needed once. The first compile then downloads the LaTeX packages it needs, which can take a few minutes.")) {
        setupLatex();
      } else { renderSetupBanner(); }
      return;
    }
    ed.compiling = true; renderPdf(); renderBanner(); $("compileBtn").disabled = true;
    const id = ed.id;
    try {
      const d = await api("/compile");
      if (ed.id === id) ed.data = d;
    } catch (err) { if (ed.id === id) flashPill(err.message); }
    ed.compiling = false;
    const again = ed.again && ed.again === ed.id; ed.again = null;
    if (ed.id === id) { renderEditor(); loadDocInfo(); }  // figure and table numbers come from the compile
    if (again) await compile();
  }
  $("compileBtn").addEventListener("click", async () => { if (ed.dirty) await saveFile(true); else compile(); showPdf(); });

  async function setupLatex() {
    try { const r = await fetch("/api/latex/setup", { method: "POST" }); ed.data.latex = await r.json(); } catch {}
    renderPdf();
    clearInterval(ed.installPoll);
    ed.installPoll = setInterval(async () => {
      const lt = await fetch("/api/latex").then(r => r.json()).catch(() => null);
      if (!lt || !ed.data) return;
      ed.data.latex = lt;
      if (!lt.installing) { clearInterval(ed.installPoll); renderEditor(); if (lt.engine) compile(); }
      else renderPdf();
    }, 1500);
  }

  // ----- chat attachments -----
  $("attachBtn").addEventListener("click", () => { $("attachInput").value = ""; $("attachInput").click(); });
  $("attachInput").addEventListener("change", (e) => {
    for (const file of e.target.files) {
      const a = { name: file.name, text: "", status: "reading" };
      ed.attachments.push(a);
      extractFile(file).then(d => { a.text = d.text; a.status = "ready"; })
        .catch(err => { a.status = "error"; a.error = err.message; })
        .finally(renderAttachments);
    }
    renderAttachments();
  });
  function renderAttachments() {
    const box = $("attChips"); box.innerHTML = "";
    box.hidden = !ed.attachments.length;
    ed.attachments.forEach((a, i) => {
      const chip = document.createElement("span"); chip.className = `att-chip${a.status === "error" ? " bad" : ""}`;
      chip.innerHTML = `<span></span><button type="button" aria-label="Remove ${escapeHtml(a.name)}">×</button>`;
      chip.firstChild.textContent = a.status === "reading" ? `${a.name} (reading…)` : a.status === "error" ? `${a.name}: ${a.error}` : a.name;
      chip.title = chip.firstChild.textContent;
      chip.lastChild.addEventListener("click", () => { ed.attachments.splice(i, 1); renderAttachments(); });
      box.appendChild(chip);
    });
  }

  // ----- chat -----
  function autoGrow() { const t = $("prompt"); t.style.height = "auto"; t.style.height = Math.min(t.scrollHeight, 220) + "px"; }
  $("prompt").addEventListener("input", autoGrow);
  $("prompt").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); if (!ed.busy) $("composer").requestSubmit(); }
  });
  $("edModel").addEventListener("change", () => {
    let v = $("edModel").value.trim();
    if (v && !v.includes("/")) v = $("edModel").value = "ollama/" + v;  // "qwen3:14b": an Ollama name (OpenRouter ids have a "/")
    store.set("editor_model", v);
    if (v && !isLocalId(v) && !onlineList().some(m => m.id === v)) { setMyOnline(myOnline().concat(v)); showModels(); edPicker(); }
  });
  $("edReasoning").addEventListener("change", () => store.set("editor_reasoning", $("edReasoning").value));
  $("composer").addEventListener("submit", (e) => {
    e.preventDefault();
    if (ed.busy) { stopChat(); return; }
    const text = $("prompt").value.trim(); if (text) send(text);
  });

  function setBusy(on) {
    ed.busy = on;
    const b = $("sendBtn");
    b.setAttribute("aria-label", on ? "Stop" : "Send");
    b.innerHTML = on
      ? '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><rect x="7" y="7" width="10" height="10" rx="2"/></svg>'
      : '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="12" y1="19" x2="12" y2="5"/><polyline points="5 12 12 5 19 12"/></svg>';
    if (on) $("selMenu").hidden = true;
    renderReview();
  }

  let liveTimer = null;
  function pollLive() {
    clearTimeout(liveTimer);
    const id = ed.id;
    liveTimer = setTimeout(async () => {
      if (!ed.busy || ed.id !== id) return;
      try {
        const s = await apiGet("/chat/status");
        const box = $("msgs"), atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 60;
        if (!ed.busy || ed.id !== id) return;
        if (s.busy) {
          const lt = $("liveText"), st = $("liveStage");
          if (lt && s.reply !== undefined) lt.textContent = s.reply;
          if (st && !st.dataset.stopping) st.textContent = s.stage || "Working…";
          if (atBottom) scrollChat();
          if (s.edit) showLiveEdit(s.edit);
        } else if (ed.busy && !ed.waitingReply) {
          // Request finished in another tab or after a reload
          endLiveEdit(); if (!(await take(apiGet("")))) return; setBusy(false); renderEditor(); await refreshOpen(); return;
        }
      } catch {}
      pollLive();
    }, ed.liveFile ? 300 : 600);
  }

  // The edit the model is writing right now, shown in the document: it scrolls there, strikes the old text through
  // and types the new text after it. The real change is applied (and can be reviewed) when the reply is done.
  let liveOpening = false;
  async function showLiveEdit(edit) {
    if (!visual || !cm || !edit.search) return;
    if (edit.complete && ed.lastPreview === edit.path + "#" + edit.index) return;
    const path = edit.path && fileInfo(edit.path)?.editable ? edit.path : ed.open;
    if (path !== ed.open) {
      if (ed.dirty || liveOpening) return;
      liveOpening = true;
      visual.live.clear();
      try { await openFile(path, { quiet: true }); } finally { liveOpening = false; }
      if (ed.open !== path || !ed.busy) return;
    }
    if (ed.dataPreview) await displayFile(false);
    if (visual.live.show(edit)) {
      if (edit.complete) ed.lastPreview = edit.path + "#" + edit.index;
      ed.liveFile = path;
      if (!isSmall() && !isWide() && ed.view !== "source") setView("source");  // phones stay on the chat
    }
  }
  function endLiveEdit() {
    ed.lastPreview = null;
    ed.liveFile = null;
    if (visual) visual.live.clear();
  }

  // The selection's place in the saved file, in code points (Python counts those; JavaScript counts UTF-16 units),
  // so an edit changes this occurrence of a repeated passage. null when it no longer matches the open file.
  const codePoints = (t) => { let n = 0; for (const _ of t) n++; return n; };
  function selectionSpanFor(selection, file, range) {
    if (!selection || !range || !file || file !== ed.open) return null;
    const doc = editor.get();
    if (doc.slice(range.a, range.b) !== selection) return null;
    const start = codePoints(doc.slice(0, range.a));
    return { path: file, start, end: start + codePoints(selection), text: selection };
  }

  // job: a request the app words itself, {path, body}, instead of what is typed in the chat
  async function send(text, job) {
    if (ed.busy || !ed.data) return;
    if (ed.attachments.some(a => a.status === "reading")) { alert("Wait until the attached files have been read."); return; }
    if (!(await settle())) return;
    const id = ed.id, selection = job ? "" : ed.selection, selFile = job ? null : ed.selFile, before = ed.data.version, startedOn = ed.open;
    const selectionSpan = selectionSpanFor(selection, selFile, ed.selRange);
    const atts = job ? [] : ed.attachments.filter(a => a.status === "ready").map(a => ({ name: a.name, text: a.text }));
    ed.data.messages.push({ role: "user", text, selection: selection || undefined, selection_file: selFile || undefined,
                            attachments: atts.length ? atts.map(a => a.name) : undefined });
    if (!job) { $("prompt").value = ""; autoGrow(); setSelection(""); ed.attachments = []; renderAttachments(); }
    setBusy(true); ed.waitingReply = true; renderMessages(); pollLive();
    if (isSmall()) setPane("chat");
    let d = null;
    try {
      d = await api(job ? job.path : "/chat", {
        ...(job ? job.body : { message: text, selection, selection_span: selectionSpan, open_path: selFile || ed.open || "", attachments: atts }),
        model: $("edModel").value.trim(),
        reasoning: $("edReasoning").value,
        api_key: $("api_key").value.trim() || store.get("api_key") || "",
      });
      if (ed.id === id) ed.data = d;
    } catch (err) {
      const now = job && ed.id === id ? await apiGet("").catch(() => null) : null;     // it may have changed the paper all the same
      if (ed.id === id && now) ed.data = now;
      if (ed.id === id && ed.data.messages.at(-1)?.text !== err.message) ed.data.messages.push({ role: "assistant", text: netMessage(err), error: true });
    }
    ed.waitingReply = false;
    clearTimeout(liveTimer);
    endLiveEdit();
    setBusy(false);
    if (ed.id !== id) return;
    renderEditor();
    const reply = ed.data.messages.at(-1);
    const changes = reply?.version > before ? reply.changes || [] : [];
    const first = changes.find(c => isTexFile(c.file) && fileInfo(c.file)?.editable);
    if (first && ed.open === startedOn && !ed.dirty && !changes.some(c => c.file === ed.open)) {
      await openFile(first.file, { quiet: true, line: first.line });
    } else {
      await refreshOpen();
    }
    const c = ed.data.compile;  // the chat compiles to check its edit; recompile only if that didn't happen
    if (ed.data.version !== before && ed.data.latex.engine && (!c || c.version !== ed.data.version || c.main !== ed.data.main)) await compile();
    return d;
  }
  async function stopChat() {
    rv.stop = true;
    $("sendBtn").disabled = true;
    await api("/stop").catch(() => {});
    $("sendBtn").disabled = false;
    const el = $("liveStage"); if (el) { el.dataset.stopping = "1"; el.textContent = "Stopping…"; }
  }

  init();
})();
