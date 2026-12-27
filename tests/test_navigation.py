"""Leaving a paper in the editor, with a click or with the browser's Back and Forward: unsaved text is saved first, and
is lost only when the author says so. Runs the page's own routing code in Node with a fake page; needs Node. Offline.
Run: python tests/test_navigation.py"""
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
with open(os.path.join(ROOT, "paperscriptor", "static", "js", "app.js"), encoding="utf-8") as f:
    app = f.read()
start = app.index("  let leaving = false;")
code = app[start:app.index('  window.addEventListener("hashchange", route);', start)]

PAGE = r"""
const assert = require("node:assert");
let location, history, document, editorHidden, log, saves, answers, onSave;
const $ = () => ({ get hidden() { return editorHidden; } });
const ed = {};
const confirm = (text) => { log.push("ask"); assert(text.includes("main.tex")); return answers.shift(); };
const openEditor = (id) => { log.push("open " + id); ed.id = id; ed.dirty = false; editorHidden = false; };
const closeEditor = () => { log.push("close"); editorHidden = true; };
async function saveFile() {
  if (!ed.dirty) return true;
  log.push("save " + ed.id);
  await new Promise(r => setTimeout(r, 5));
  onSave?.();
  if (!saves.shift()) return false;
  ed.dirty = false;
  return true;
}
function start({ dirty = true, to, save = [], answer = [], during = null }) {
  Object.assign(ed, { id: "a", open: "main.tex", dirty });
  editorHidden = false; log = []; saves = save; answers = answer; onSave = during;
  location = { hash: to, pathname: "/" };
  history = { pushState: (_, __, url) => { log.push("back to " + url); location.hash = url.slice(1); } };
  document = { activeElement: { blur: () => log.push("blur") } };
}
"""
CASES = r"""
(async () => {
  // Back to the home page, and to another paper: saved first
  start({ to: "", save: [true] }); await route();
  assert.deepEqual(log, ["blur", "save a", "close"]);
  start({ to: "#edit=b", save: [true] }); await route();
  assert.deepEqual(log, ["blur", "save a", "open b"]);
  // nothing to save: it just goes
  start({ to: "#edit=b", dirty: false }); await route();
  assert.deepEqual(log, ["blur", "open b"]);
  // the save fails: the author stays, with the text and the address of the paper
  start({ to: "#edit=b", save: [false], answer: [false] }); await route();
  assert.deepEqual(log, ["blur", "save a", "ask", "back to /#edit=a"]);
  assert(ed.id === "a" && ed.dirty && !editorHidden);
  // or says that it may be lost
  start({ to: "", save: [false], answer: [true] }); await route();
  assert.deepEqual(log, ["blur", "save a", "ask", "close"]);
  assert(!ed.id && !ed.dirty);            // opened again, the paper is read from the disk, not from what was thrown away
  // Back and then Forward while it saves: still in the paper, nothing is opened again
  start({ to: "", save: [true], during: () => { location.hash = "#edit=a"; } }); await route();
  assert.deepEqual(log, ["blur", "save a"]);
  assert(!editorHidden);
  // a second step while it saves: one save, and the last address counts
  start({ to: "#edit=b", save: [true] });
  const first = route(); location.hash = "#edit=c"; await route(); await first;
  assert.deepEqual(log.filter(x => x !== "blur"), ["save a", "open c"]);
  // typed on during the save: that is saved too
  let typed = 0;
  start({ to: "", save: [true, true], during: () => { if (!typed++) setTimeout(() => {}, 0); } });
  const real = saves.shift.bind(saves);
  saves.shift = () => { const ok = real(); if (typed === 1) queueMicrotask(() => { ed.dirty = true; }); return ok; };
  await route();
  assert.deepEqual(log, ["blur", "save a", "save a", "close"]);
  console.log("ok");
})().catch(e => { console.error(e); process.exit(1); });
"""
# the real save and the app's own Back button, with a server that takes a moment
at = app.index("  // One save at a time:")
SAVE = app[at:app.index("  // ----- sharing: who else is here", at)]
at = app.index('  $("backBtn").addEventListener(')
BACK = app[at:app.index("\n", at)]
REAL = r"""
const assert = require("node:assert");
let text, disk, log, answers, during, broken, back, refuse = "";
const location = { hash: "#edit=a", pathname: "/" };
const history = { pushState: (_, __, url) => { location.hash = url.includes("#") ? url.slice(url.indexOf("#")) : ""; } };
const document = { activeElement: { blur() {} } }, me = { name: "" }, parts = { editor: { hidden: false }, saveBtn: {} };
const $ = id => id === "backBtn" ? { addEventListener: (_, f) => { back = f; } } : parts[id];
const ed = {}, editor = { get: () => text, set: t => { text = t; } };
const alert = () => log.push("alert"), confirm = () => { log.push("ask"); return answers.shift(); }, netMessage = e => e.message, renderEditor = () => {};
const compile = () => log.push("compile");
const type = t => { text += t; ed.dirty = true; };
const openEditor = id => log.push("open " + id), closeEditor = () => { log.push("close"); parts.editor.hidden = true; };
const later = ms => new Promise(r => setTimeout(r, ms));
const until = async done => { for (let i = 0; i < 2000 && !done(); i++) await later(1); assert(done(), log.join()); };
const left = () => until(() => log.at(-1) === "close"), stayed = () => until(() => log.at(-1) === "ask" && location.hash === "#edit=a");
async function fetch(url, { body }) {
  const { text: t, base } = JSON.parse(body);
  assert(url === "/api/projects/a/file"); log.push("save");
  await later(5); during.shift()?.(); await later(5);
  if (broken) throw new Error("no server");
  assert.equal(base, disk, "a save starts from what the last one wrote");
  if (refuse) { const detail = refuse; refuse = ""; return { ok: false, status: 500, json: async () => ({ detail }) }; }
  disk = t;
  return { ok: true, status: 200, json: async () => ({ latex: { engine: "x" }, saved: { text: t, hash: "" } }) };
}
function start(steps = [], answer = []) {
  Object.assign(ed, { id: "a", open: "main.tex", openText: "T", dirty: false, data: { latex: { engine: "x" } } });
  text = disk = "T"; log = []; answers = answer; during = steps; broken = false; location.hash = "#edit=a"; parts.editor.hidden = false;
}
"""
MORE = r"""
(async () => {
  // typed while the Back button's save is on its way, twice: saved too, then it leaves
  start([() => type(" two"), () => type(" three")]);
  type(" one"); back(); await left();
  assert.equal(disk, "T one two three"); assert.deepEqual(log, ["save", "save", "save", "close"]); assert(ed.id === null);
  // a save is on its way already (Ctrl+S), and more is typed before Back
  start(); type(" one"); saveFile(true); await until(() => log.length); type(" two"); back(); await left();
  assert.equal(disk, "T one two"); assert.deepEqual(log, ["save", "compile", "save", "close"]);
  // a save is on its way and the text is changed back meanwhile: it still waits, and saves what is on the screen
  start([() => { text = "T"; ed.dirty = false; }]); type(" one"); saveFile(false); await until(() => log.length); await until(() => !ed.dirty);
  back(); assert(ed.id === "a" && !log.includes("close")); await left();
  assert.equal(disk, "T"); assert.deepEqual(log, ["save", "save", "close"]);
  // another paper is open when the answer comes: nothing in it changes
  for (const ok of [true, false]) {
    start([() => { Object.assign(ed, { id: "b", data: "B", openText: "B text", openHash: "h", dirty: false }); text = "B text"; if (!ok) refuse = "disk full"; }]);
    type(" one"); assert.equal(await saveFile(true), ok);
    assert.deepEqual([ed.data, ed.openText, ed.openHash, ed.dirty, text], ["B", "B text", "h", false, "B text"]);
    assert.deepEqual(log, ok ? ["save"] : ["save", "alert"]);
  }
  // two saves in a row, the second with a compile: one save, and still compiled
  start(); type(" one"); saveFile(false); await saveFile(true);
  assert.deepEqual(log, ["save", "compile"]);
  // no server: the text stays where it is, or goes when the author says so
  start([], [false]); broken = true; type(" one"); back(); await stayed();
  assert(ed.id === "a" && ed.dirty && text === "T one" && location.hash === "#edit=a" && !parts.editor.hidden); assert.deepEqual(log, ["save", "alert", "ask"]);
  start([], [true]); broken = true; type(" one"); back(); await left();
  assert.deepEqual(log, ["save", "alert", "ask", "close"]);
  // settle(), before another file is opened or the server changes the paper
  start([() => type(" two")]); type(" one"); assert(await settle()); assert(!ed.dirty && disk === "T one two");
  start(); broken = true; type(" one"); assert(!(await settle())); assert(ed.dirty);
  console.log("ok");
})().catch(e => { console.error(e); process.exit(1); });
"""
# a save while a build runs: that text is built next, once, and in the paper that is open then
at = app.index("  async function compile() {")
COMPILE = app[at:app.index('  $("compileBtn").addEventListener', at)] + r"""
const assert = require("node:assert");
let log = [], waiting = [];
const ed = { id: "a", compiling: false, data: { version: 1, latex: { engine: "x" } } };
const $ = () => ({}), renderPdf = () => {}, renderBanner = renderPdf, renderEditor = renderPdf, loadDocInfo = renderPdf, flashPill = t => log.push(t);
const api = async () => { log.push(`build ${ed.id}${ed.data.version}`); await new Promise(r => waiting.push(r)); return { ...ed.data }; };
const tick = () => new Promise(r => setTimeout(r, 1));
(async () => {
  compile(); ed.data.version = 2; compile(); ed.data.version = 3; compile();
  waiting.shift()(); await tick(); waiting.shift()(); await tick();
  assert.deepEqual(log, ["build a1", "build a3"]); assert(!waiting.length && !ed.compiling);
  log = []; compile(); Object.assign(ed, { id: "b" }); compile();              // another paper was opened meanwhile
  waiting.shift()(); await tick(); waiting.shift()(); await tick();
  assert.deepEqual(log, ["build a3", "build b3"]);
  log = []; Object.assign(ed, { id: "a" }); compile(); compile(); ed.id = null; waiting.shift()(); await tick();
  assert.deepEqual(log, ["build a3"]);                                         // the paper was closed: nothing to build
  console.log("ok");
})().catch(e => { console.error(e); process.exit(1); });
"""
# answers that come after another paper was opened, which also has a main.tex
def part(start: str, end: str) -> str:
    return app[app.index(start):app.index(end, app.index(start))]


LATE = part("  async function take(answer) {", "  // ----- code editor: CodeMirror") + part("  async function refreshOpen() {", "  // ----- review of AI changes") \
    + part("  async function openEditor(id) {", "  function closeEditor() {") + r"""
const assert = require("node:assert");
let shown = "", waiting = [], log = [];
const el = { classList: { add() {} }, style: {}, set innerHTML(_) {}, appendChild() { log.push("said"); } };
const document = { body: el }, $ = () => el, store = { get: () => "" }, defaultModel = "";
const editor = { set: t => { shown = t; } }, fileInfo = () => ({ editable: true });
const none = () => {}, initCodeEditor = none, renderAttachments = none, evReset = none, isReset = none, rvReset = none, syncEdPicker = none, setPane = none,
  setView = none, isSmall = none, startPulse = none, evMarks = none, renderReview = none, displayFile = none, emptyState = none;
const renderEditor = () => log.push(`draw ${ed.data.id}`), openFile = async () => log.push(`file ${ed.id}`), loadDocInfo = () => log.push(`info ${ed.id}`), compile = none;
const ed = { collapsed: new Set() };
const apiGet = path => { const id = ed.id; return new Promise((ok, no) => waiting.push(fail => fail ? no(new Error("x")) : ok({ id, files: [], main: "main.tex", latex: {}, text: `text of ${id}`, hash: id }))); };
const tick = () => new Promise(r => setTimeout(r, 1));
(async () => {
  // A is slow to open, and B is opened meanwhile: A's answer changes nothing, late or as an error
  for (const fail of [false, true]) {
    Object.assign(ed, { id: null, data: null }); log = []; waiting = [];
    openEditor("a"); openEditor("b");
    waiting[1](); await tick(); waiting[0](fail); await tick();
    assert.equal(ed.data.id, "b"); assert.deepEqual(log, ["draw b", "file b", "info b"]);
  }
  // the text of the other paper's main.tex never gets into this one
  Object.assign(ed, { id: "a", open: "main.tex", openText: "old", dirty: false }); waiting = []; shown = "B's text";
  const late = refreshOpen(); Object.assign(ed, { id: "b", openText: "B's text", openHash: "b" });
  waiting[0](); await late;
  assert.deepEqual([shown, ed.openText, ed.openHash], ["B's text", "B's text", "b"]);
  // take() says whether the answer was used
  Object.assign(ed, { id: "a", data: "A" }); waiting = [];
  let used = take(apiGet("")); waiting[0](); assert.equal(await used, true); assert.equal(ed.data.id, "a");
  used = take(apiGet("")); ed.id = "b"; ed.data = "B"; waiting[1](); assert.equal(await used, false); assert.equal(ed.data, "B");
  console.log("ok");
})().catch(e => { console.error(e); process.exit(1); });
"""
node = shutil.which("node")
if not node:
    print("SKIPPED: Node isn't installed")
    sys.exit(0)
for script in (PAGE + code + CASES, REAL + code + SAVE + BACK + MORE, COMPILE, LATE):
    out = subprocess.run([node, "-"], input=script, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert out.returncode == 0 and out.stdout.strip() == "ok", out.stderr or out.stdout
# text that is typed during a save counts everywhere: nothing saves once and then replaces the text
assert "ed.dirty && !(await saveFile(false))" not in app, "use settle()"
# no answer is put in the page without looking whether its paper is still open
assert "ed.data = await" not in app, "use take()"
# every way out goes through it: nothing else opens or closes the editor
assert app.count("openEditor(") == 2 and app.count("closeEditor(") == 2, "a new way out of a paper must go through route()"
print("ALL NAVIGATION TESTS PASSED")
