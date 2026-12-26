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
node = shutil.which("node")
if not node:
    print("SKIPPED: Node isn't installed")
    sys.exit(0)
out = subprocess.run([node, "-"], input=PAGE + code + CASES, capture_output=True, text=True, encoding="utf-8", timeout=60)
assert out.returncode == 0 and out.stdout.strip() == "ok", out.stderr or out.stdout
# every way out goes through it: nothing else opens or closes the editor
assert app.count("openEditor(") == 2 and app.count("closeEditor(") == 2, "a new way out of a paper must go through route()"
print("ALL NAVIGATION TESTS PASSED")
