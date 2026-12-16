"""The Files pane's operations: folders, moving and copying files and folders, deleting, and undo. Offline.
Run: python tests/test_files.py"""
import os
import sys
import tempfile
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from fastapi.testclient import TestClient  # noqa: E402

from paperscriptor import config, latex, llm, server, workspace  # noqa: E402

config.RUNS_DIR = tempfile.mkdtemp()
latex.engine = lambda: None
c = TestClient(server.app)
DOC = "\\documentclass{article}\n\\begin{document}\nHi.\n\\end{document}\n"

pid = f"20990107-{uuid.uuid4().int % 1000000:06d}-{uuid.uuid4().hex[:8]}"
run = os.path.join(config.RUNS_DIR, pid)
at = lambda rel: os.path.join(run, "paper", *rel.split("/"))
for rel, data in {"to/main.tex": DOC, "vgtc.cls": "% c\n", "Fig1 Overview.png": "PNG", "sections/a.tex": "A\n"}.items():
    os.makedirs(os.path.dirname(at(rel)), exist_ok=True)
    with open(at(rel), "w", newline="\n") as f:
        f.write(data)
workspace.load_state(run, "to/main.tex")


def post(op, code=200, **body):
    r = c.post(f"/api/projects/{pid}/{op}", json=body)
    assert r.status_code == code, (op, body, r.status_code, r.text[:300])
    return r.json()


paths = lambda d: [f["path"] for f in d["files"]]

# ---- folders: created empty, listed, not twice, only with names every system accepts
d = post("folder", path="figures/raw")
assert d["folders"] == ["figures", "figures/raw", "sections", "to"] and d["version"] == 1, d["folders"]
assert "already exists" in post("folder", 400, path="figures")["detail"]
for bad in ('a"b', "a?b", "end.", "x/ y", "../out", "C:/x", ".hidden"):
    post("folder", 400, path=bad)
    post("rename", 400, path="vgtc.cls", new_path=bad)
assert not os.path.exists(os.path.join(run, "out"))

# ---- moving the main file: it stays the main file; moving back through undo
d = post("rename", path="to/main.tex", new_path="main.tex")
assert d["main"] == "main.tex" and "to/main.tex" not in paths(d) and d["messages"][-1]["text"].startswith("Moved to/main.tex to main.tex")
assert "to" in d["folders"], "a folder the author emptied stays until it is deleted"
d = post("restore", version=1)
assert d["main"] == "to/main.tex" and not os.path.exists(at("main.tex"))

# ---- files with spaces, copies, and never over an existing file
d = post("rename", path="Fig1 Overview.png", new_path="figures/Fig1 Overview.png")
assert "figures/Fig1 Overview.png" in paths(d)
d = post("copy", path="figures/Fig1 Overview.png", new_path="figures/raw/copy.png")
assert open(at("figures/raw/copy.png")).read() == "PNG" and "figures/Fig1 Overview.png" in paths(d)
assert "already exists" in post("copy", 400, path="vgtc.cls", new_path="to/main.tex")["detail"]
assert "already exists" in post("rename", 400, path="vgtc.cls", new_path="to/main.tex")["detail"]
post("copy", 404, path="nope.tex", new_path="x.tex")

# ---- whole folders: moved with everything in them (also the main file), never into themselves
d = post("rename", path="to", new_path="sections/to")
assert d["main"] == "sections/to/main.tex" and "to" not in d["folders"]
assert "into itself" in post("rename", 400, path="sections", new_path="sections/to/sections")["detail"]
d = post("rename", path="sections", new_path="Sections")          # only upper/lower case
assert d["main"] == "Sections/to/main.tex" and "Sections/a.tex" in paths(d), paths(d)

# ---- deleting: not the main file or its folder; a folder goes with its files, and text comes back with undo
assert "main file" in post("delete", 400, path="Sections/to/main.tex")["detail"]
assert "main file" in post("delete", 400, path="Sections")["detail"] and os.path.exists(at("Sections/a.tex"))
post("new", path="old/b.tex")
v = post("copy", path="vgtc.cls", new_path="old/c.cls")["version"]
d = post("delete", path="old")
assert "old" not in d["folders"] and "the folder old (2 files)" in d["messages"][-1]["text"] and "Undo can't" not in d["messages"][-1]["text"]
d = post("restore", version=v)
assert "old/b.tex" in paths(d) and "old/c.cls" in paths(d)
d = post("delete", path="figures")
assert "Undo can't bring back non-text files" in d["messages"][-1]["text"] and "figures" not in d["folders"]
post("folder", path="empty")
v = d["version"]
d = post("delete", path="empty")
assert "empty" not in d["folders"] and d["version"] == v, "an empty folder makes no version"
post("delete", 404, path="empty")

# ---- the chat: a folder it empties goes away
llm.supports_tools = lambda model: False
llm.LLM.stream_chat = lambda self, *a, **k: "Moved.\nMOVE Sections/to/main.tex -> main.tex\n"
d = post("chat", message="move main to the root", model="ollama/fake:1b")
assert d["main"] == "main.tex" and "Sections/to" not in d["folders"] and "Sections" in d["folders"], d["folders"]

print("ALL FILE TESTS PASSED")
