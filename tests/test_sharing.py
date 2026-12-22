"""Working together: merged saves, conflicts, who is here, changes seen by others, clearing the chat, and the
password page when the app is shared on the network. No network, no LaTeX. Run: python tests/test_sharing.py"""
import os
import sys
import tempfile
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
os.environ["OPENROUTER_API_KEY"] = ""
from fastapi.testclient import TestClient  # noqa: E402

from paperscriptor import config, latex, server, workspace  # noqa: E402
from paperscriptor.workspace import presence  # noqa: E402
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
