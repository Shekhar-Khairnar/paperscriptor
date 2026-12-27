"""Working together: merged saves, conflicts, who is here, changes seen by others, clearing the chat, and the
password page when the app is shared on the network. No network, no LaTeX. Run: python tests/test_sharing.py"""
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
os.environ["OPENROUTER_API_KEY"] = ""
import uvicorn  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from paperscriptor import config, latex, server, workspace  # noqa: E402
from paperscriptor.workspace import presence  # noqa: E402
from paperscriptor.workspace import project as wproject  # noqa: E402
from paperscriptor.workspace.merge import merge3, text_hash  # noqa: E402

config.RUNS_DIR = tempfile.mkdtemp()
latex.engine = lambda: None
c = TestClient(server.app)

# ---- 1. three-way merge
base = "a\nb\nc\nd\ne\n"
assert merge3(base, "A\nb\nc\nd\ne\n", "a\nb\nc\nd\nE\n") == "A\nb\nc\nd\nE\n"          # different lines
assert merge3(base, "a\nB\nc\nd\ne\n", "a\nb\nC\nd\ne\n") == "a\nB\nC\nd\ne\n"          # neighbouring lines
assert merge3(base, "a\nX\nc\nd\ne\n", "a\nY\nc\nd\ne\n") is None                        # the same line
assert merge3(base, "a\nX\nc\nd\ne\n", "a\nX\nc\nd\ne\n") == "a\nX\nc\nd\ne\n"          # the same change
assert merge3(base, "new\n" + base, base + "end\n") == "new\n" + base + "end\n"           # additions at both ends
assert merge3(base, "a\nc\nd\ne\n", "a\nb\nc\nd\ne\nf\n") == "a\nc\nd\ne\nf\n"           # a deletion and an addition
assert merge3(base, base + "x\n", base + "y\n") is None                                  # both added at the same place
assert merge3(base, base, "z\n") == "z\n" and merge3(base, "z\n", base) == "z\n"


def project(files, main="main.tex"):
    pid = f"20990107-{uuid.uuid4().int % 1000000:06d}-{uuid.uuid4().hex[:8]}"
    run = os.path.join(config.RUNS_DIR, pid)
    for rel, data in files.items():
        path = os.path.join(run, "paper", *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(data)
    workspace.load_state(run, main)
    return pid, run


DOC = "\\documentclass{article}\n\\begin{document}\nIntro.\n\nMethod.\n\nResults.\n\\end{document}\n"
pid, run = project({"main.tex": DOC})
read = lambda: open(os.path.join(run, "paper", "main.tex"), encoding="utf-8").read()
save = lambda **b: c.post(f"/api/projects/{pid}/file", json={"path": "main.tex", **b})

# ---- 2. reading gives the content's hash; a save from the same start writes and answers with the new one
d = c.get(f"/api/projects/{pid}/file", params={"path": "main.tex"}).json()
assert d["hash"] == text_hash(DOC)
mine = DOC.replace("Intro.", "Intro, by Ana.")
r = save(text=mine, base=DOC, by="Ana")
assert r.status_code == 200 and read() == mine and r.json()["saved"] == {"path": "main.tex", "text": mine, "hash": text_hash(mine)}
assert r.json()["messages"][-1]["text"].startswith("Ana edited main.tex")

# ---- 3. Ben started from the old text and changed another line: both changes are kept, Ben gets the merged text
bens = DOC.replace("Results.", "Results, by Ben.")
r = save(text=bens, base=DOC, by="Ben")
both = DOC.replace("Intro.", "Intro, by Ana.").replace("Results.", "Results, by Ben.")
assert r.status_code == 200 and read() == both and r.json()["saved"]["text"] == both, read()

# ---- 4. the same line changed by both: refused, nothing written; force saves over it (a version keeps theirs)
versions = len(r.json()["versions"])
r = save(text=DOC.replace("Intro.", "Intro, by Cleo."), base=DOC, by="Cleo")
assert r.status_code == 409 and "changed by someone else" in r.json()["detail"] and read() == both
r = save(text=DOC.replace("Intro.", "Intro, by Cleo."), base=DOC, by="Cleo", force=True)
assert r.status_code == 200 and "Intro, by Cleo." in read() and len(r.json()["versions"]) == versions + 1
# ---- 4b. typed on while a save is on its way, and that save comes back merged: the page's own code, against the server
JS = r"""
const assert = require("node:assert");
const [port, pid] = process.argv.slice(2), START = "Alice\nMiddle\nBob\n", real = fetch;
let text, during = [], log = [];
const api = (path, body) => real(`http://127.0.0.1:${port}/api/projects/${pid}/file${path}`, body && { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }).then(r => r.json());
const disk = async () => (await api("?path=notes.txt")).text;
const bob = async (from, to) => { const base = await disk(); await api("", { path: "notes.txt", text: base.replace(from, to), base, by: "Bob" }); };
const $ = () => ({}), renderEditor = () => {}, compile = () => {}, me = { name: "Alice" }, netMessage = e => e.message;
const alert = t => log.push(t), confirm = t => { log.push(t); return false; };
const ed = {}, editor = { get: () => text, set: t => { text = t; } };
const type = (from, to) => { text = text.replace(from, to); ed.dirty = text !== ed.openText; };
PAGE_FETCH
SAVE_CODE
async function start(...steps) {
  await api("", { path: "notes.txt", text: START, force: true });
  const d = await api("?path=notes.txt");
  Object.assign(ed, { id: pid, open: "notes.txt", openText: d.text, openHash: d.hash, dirty: false, data: { latex: {} } });
  text = d.text; during = steps; log = [];
}
(async () => {
  // the audit's sequence
  await start(() => type("Middle", "Alice typed while saving"));
  await bob("Bob", "Bob wrote this");
  type("Alice", "Alice started"); await saveFile(false);
  assert(ed.dirty); assert(await saveFile(false));
  const want = "Alice started\nAlice typed while saving\nBob wrote this\n";
  assert.equal(await disk(), want); assert.equal(text, want); assert(!ed.dirty); assert.deepEqual(log, []);
  // Bob writes again meanwhile, and Alice doesn't stop typing
  await start(() => type("Middle", "Middle 1"), async () => { type("Middle 1", "Middle 2"); });
  await bob("Bob", "Bob 1"); type("Alice", "Alice 1"); await saveFile(false);
  await bob("Bob 1", "Bob 2"); assert(await settle());
  assert.equal(await disk(), "Alice 1\nMiddle 2\nBob 2\n"); assert.equal(text, await disk());
  // typed on the line that Bob changed: asked, and nothing is lost on either side
  await start(() => type("Bob", "Alice here"));
  await bob("Bob", "Bob wrote this"); type("Alice", "Alice started"); await saveFile(false);
  assert(!(await saveFile(false))); assert(/changed by someone else/.test(log[0]));
  assert.equal(await disk(), "Alice started\nMiddle\nBob wrote this\n"); assert(text.includes("Alice here") && ed.dirty);
  // what was typed is taken back: nothing to save, but the page still sees that the file has something new
  await start(() => type("Middle", "Middle!"));
  await bob("Bob", "Bob wrote this"); type("Alice", "Alice started"); await saveFile(false); type("Middle!", "Middle");
  assert(!ed.dirty); assert.notEqual(ed.openHash, (await api("?path=notes.txt")).hash);
  // nothing typed: the merged text is shown at once
  await start(); await bob("Bob", "Bob wrote this"); type("Alice", "Alice started"); assert(await saveFile(false));
  assert.equal(text, "Alice started\nMiddle\nBob wrote this\n"); assert(!ed.dirty);
  console.log("ok");
})().catch(e => { console.error(e); process.exit(1); });
"""
FETCH = """globalThis.fetch = async (url, o) => { const r = await real(`http://127.0.0.1:${port}${url}`, o); await during.shift()?.(); return r; };"""
if node := shutil.which("node"):
    with open(os.path.join(os.path.dirname(HERE), "paperscriptor", "static", "js", "app.js"), encoding="utf-8") as f:
        app = f.read()
    at = app.index("  // One save at a time:")
    script = JS.replace("PAGE_FETCH", FETCH).replace("SAVE_CODE", app[at:app.index("  // ----- sharing: who else is here", at)])
    web = uvicorn.Server(uvicorn.Config(server.app, host="127.0.0.1", port=0, log_level="error"))
    thread = threading.Thread(target=web.run, daemon=True)
    thread.start()
    while not web.started:
        assert thread.is_alive()
        time.sleep(0.02)
    typed, _ = project({"main.tex": DOC, "notes.txt": "x\n"})
    out = subprocess.run([node, "-", str(web.servers[0].sockets[0].getsockname()[1]), typed], input=script, capture_output=True, text=True, encoding="utf-8", timeout=60)
    web.should_exit = True
    thread.join(10)
    assert out.returncode == 0 and out.stdout.strip() == "ok", out.stderr or out.stdout

# ---- 4c. read at the very moment a save replaces the file: the reader waits (Windows refuses to open it then)
real_open, refusals = open, []


def replaced_now(path, *a, **k):
    if str(path).endswith(("main.tex", "state.json")) and len(refusals) < 4:
        refusals.append(path)
        raise PermissionError(13, "Permission denied")
    return real_open(path, *a, **k)


wproject.open = replaced_now
r = c.get(f"/api/projects/{pid}")
del wproject.open
assert r.status_code == 200 and len(refusals) == 4, r.text

# an old editor without base still saves as before
r = c.post(f"/api/projects/{pid}/file", json={"path": "main.tex", "text": both})
assert r.status_code == 200 and read() == both

# ---- 5. pulse: who else is here, the open file's hash and who saved it, a stamp that changes with the project
pulse = lambda client, name, file="main.tex", editing=False: c.post(
    f"/api/projects/{pid}/pulse", json={"client": client, "name": name, "file": file, "editing": editing}).json()
a = pulse("tab-a", "Ana")
assert a["people"] == [] and a["file"]["hash"] == text_hash(both) and a["file"]["by"] == ""
b = pulse("tab-b", "Ben", "main.tex", True)
assert b["people"] == [{"name": "Ana", "file": "main.tex", "editing": False}]
assert pulse("tab-a", "Ana")["people"] == [{"name": "Ben", "file": "main.tex", "editing": True}]
stamp = a["stamp"]
assert pulse("tab-a", "Ana")["stamp"] == stamp                       # nothing changed
text = read().replace("Method.", "Method, by Ben.")
c.post(f"/api/projects/{pid}/file", json={"path": "main.tex", "text": text, "base": read(), "by": "Ben"})
a = pulse("tab-a", "Ana")
assert a["stamp"] != stamp and a["file"] == {"path": "main.tex", "hash": text_hash(text), "by": "Ben"}
presence._rooms[os.path.basename(run)]["tab-b"]["seen"] -= presence.GONE_AFTER + 1   # Ben closed the tab
assert pulse("tab-a", "Ana")["people"] == []
assert pulse("tab-a", "Ana", "../../etc/passwd")["file"] is None      # never outside the project

# ---- 6. clearing the chat keeps files and versions
before = c.get(f"/api/projects/{pid}").json()
assert before["messages"]
d = c.post(f"/api/projects/{pid}/chat/clear").json()
assert d["messages"] == [] and d["versions"] == before["versions"] and read() == text
workspace._busy[pid] = object()
assert c.post(f"/api/projects/{pid}/chat/clear").status_code == 409
del workspace._busy[pid]

# ---- 7. shared on the network: a password page in front of everything, for everyone but this computer
assert c.get("/api/config").json()["sharing"] is False
config.HOST, config.SHARE_PASSWORD = "0.0.0.0", "s3cret"
try:
    assert c.get("/api/config").status_code == 401
    r = c.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert c.get("/static/js/app.js", follow_redirects=False).status_code == 303
    assert c.get("/login").status_code == 200
    assert c.post("/login", data={"password": "wrong"}, follow_redirects=False).status_code == 401
    r = c.post("/login", data={"password": "s3cret"}, follow_redirects=False)
    assert r.status_code == 303 and "ps_share" in r.cookies
    assert c.get("/api/config").json()["sharing"] is True                  # the cookie is sent from now on
    c.cookies.clear()
    c.cookies.set("ps_share", "forged")
    assert c.get("/api/config").status_code == 401
    c.cookies.clear()
    local = TestClient(server.app, client=("127.0.0.1", 50000))
    assert local.get("/api/config").status_code == 200                     # the computer running the app
    config.SHARE_PASSWORD = ""
    try:
        server.serve(open_browser=False)
        raise AssertionError("started without a password")
    except SystemExit as e:
        assert "SHARE_PASSWORD" in str(e)
finally:
    config.HOST, config.SHARE_PASSWORD = "127.0.0.1", ""
assert c.get("/api/config").status_code == 200

print("ALL SHARING TESTS PASSED")
