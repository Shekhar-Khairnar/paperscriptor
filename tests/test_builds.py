"""Builds that run at the same time: a slow build of an older text never replaces the PDF, the jumps to the source or the
record of a newer one, whatever ends first. The compiler is a fake one that waits until the test lets it go. Offline.
Run: python tests/test_builds.py"""
import gzip
import os
import re
import sys
import tempfile
import threading
import time
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fastapi.testclient import TestClient  # noqa: E402

from paperscriptor import config, latex, llm, server, workspace  # noqa: E402
from paperscriptor.workspace import build as wbuild  # noqa: E402

config.RUNS_DIR = tempfile.mkdtemp()
llm.supports_tools = lambda model: False
c = TestClient(server.app)
DOC = "\\documentclass{article}\n\\begin{document}\nText one.\n\\end{document}\n"
GATES: dict[str, tuple[threading.Event, threading.Event]] = {}       # a word of the text -> (it has started, it may end)
FOLDERS: list[str] = []


def fake_compile(folder, main="main.tex", timeout=600, search_dirs=()):
    """The PDF holds the text as it is when the build ends, as a shared folder would give it."""
    with open(os.path.join(folder, main), encoding="utf-8") as f:
        text = f.read()
    FOLDERS.append(folder)
    for word, (started, go) in GATES.items():
        if word in text:
            started.set()
            assert go.wait(30)
    with open(os.path.join(folder, main), encoding="utf-8") as f:
        now = f.read()
    if "BROKEN" in now:
        return {"ok": False, "pdf": None, "engine": "fake", "errors": [], "seconds": 0, "message": "It stopped.", "status": "no_pdf"}
    stem = os.path.join(folder, os.path.splitext(os.path.basename(main))[0])
    with open(stem + ".pdf", "wb") as f:
        f.write(b"%PDF " + now.encode())
    with gzip.open(stem + ".synctex.gz", "wt", encoding="utf-8") as f:
        f.write(f"SyncTeX\nInput:1:{os.path.abspath(folder)}/{main}\n{now}")
    with open(stem + ".aux", "w", encoding="utf-8") as f:
        f.write(now)
    return {"ok": True, "pdf": stem + ".pdf", "engine": "fake", "errors": [], "seconds": 0, "message": "", "status": "ok"}


latex.compile_project, latex.engine = fake_compile, lambda: "fake"


def project(**files) -> str:
    run = os.path.join(config.RUNS_DIR, f"20990108-{uuid.uuid4().int % 1000000:06d}-{uuid.uuid4().hex[:8]}")
    for rel, text in {"main.tex": DOC, **files}.items():
        full = os.path.join(run, "paper", *rel.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as f:
            f.write(text)
    workspace.load_state(run, "main.tex")
    return run


def slow(run: str, word: str):
    """Start a build of the text that has this word; it ends when the returned function is called."""
    GATES[word] = started, go = threading.Event(), threading.Event()
    failed: list[BaseException] = []

    def build():
        try:
            workspace.compile_run(run)
        except BaseException as e:   # noqa: BLE001
            failed.append(e)
    t = threading.Thread(target=build)
    t.start()
    assert started.wait(30)

    def end():
        go.set()
        t.join(30)
        GATES.pop(word)
        assert not failed and not t.is_alive(), failed
    return end


def write(run: str, text: str) -> int:
    return workspace.save_file(run, "main.tex", DOC.replace("Text one.", text))["version"]


def shown(run: str) -> tuple[str, int, int]:
    """(the words in the PDF, the version it is said to be, the version of the record); all the files must agree."""
    base = os.path.join(run, "output", "main")
    with open(base + ".pdf", "rb") as f:
        pdf = f.read().decode()
    with gzip.open(base + ".synctex.gz", "rt", encoding="utf-8") as f:
        sync = f.read()
    with open(base + ".aux", encoding="utf-8") as f:
        aux = f.read()
    assert sync.endswith(aux) and pdf.endswith(aux)
    place = sync.split("\n")[1].replace("\\", "/")
    assert place == f"Input:1:{os.path.abspath(run)}/paper/main.tex".replace("\\", "/"), place      # not the folder it was built in
    s = workspace.load_state(run)
    return re.findall(r"Text .*", pdf)[0], s["pdf_version"], s["compile"]["version"]


# ---- the audit's sequence: version 1 starts, version 2 is saved and built, version 1 ends last ----
run = project()
end = slow(run, "Text one.")
assert write(run, "Text two.") == 2
workspace.compile_run(run)
assert shown(run) == ("Text two.", 2, 2)
end()
assert shown(run) == ("Text two.", 2, 2)
assert c.get(f"/api/projects/{os.path.basename(run)}/pdf").content.endswith(b"Text two.\n\\end{document}\n")
with open(os.path.join(run, "paper.pdf"), "rb") as f:
    assert b"Text two." in f.read()
assert len(set(FOLDERS)) == 2 and all("compile-" in f for f in FOLDERS)                          # each in a folder of its own
assert not [n for n in os.listdir(os.path.join(run, "build")) if n.startswith("compile-")]       # and nothing is left of them
assert os.listdir(os.path.join(run, "paper")) == ["main.tex"]                                       # the author's files only
assert not [n for n in os.listdir(os.path.join(run, "output")) if n.endswith(".tmp")]

# ---- the other order: each build is shown when it ends, and says which version it is ----
run = project()
end = slow(run, "Text one.")
write(run, "Text two.")
end()
assert shown(run) == ("Text one.", 1, 1)                 # what was read at the start, though the file changed since
workspace.compile_run(run)
assert shown(run) == ("Text two.", 2, 2)

# ---- the same version built twice (a picture or the results changed in between): the later start wins ----
run = project()
end = slow(run, "Text one.")
kept, GATES["Text one."] = GATES["Text one."], (threading.Event(), threading.Event())
GATES["Text one."][1].set()
workspace.compile_run(run)
second = workspace.load_state(run)["compile"]
GATES["Text one."] = kept
end()
assert workspace.load_state(run)["compile"] == second and second["build"] == 2

# ---- the newer build fails: its errors stay, and the older PDF is the best there is ----
run = project()
end = slow(run, "Text one.")
write(run, "Text two. BROKEN")
workspace.compile_run(run)
assert workspace.load_state(run)["compile"]["message"] == "It stopped." and not workspace.summary(run)["pdf"]
end()
s = workspace.load_state(run)
assert shown(run) == ("Text one.", 1, 2) and s["compile"]["message"] == "It stopped." and not s["compile"]["pdf"]

# ---- a chat edit shows its own PDF: a build from before it doesn't replace that ----
run = project()
end = slow(run, "Text one.")
llm.LLM.stream_chat = lambda self, *a, **k: "Done.\n\nmain.tex\n<<<<<<< SEARCH\nText one.\n=======\nText by the chat.\n>>>>>>> REPLACE\n"
d = c.post(f"/api/projects/{os.path.basename(run)}/chat", json={"message": "change it", "model": "x/y", "api_key": "k"}).json()
assert d["version"] == 2 and shown(run) == ("Text by the chat.", 2, 2), d["messages"][-1]
end()
assert shown(run) == ("Text by the chat.", 2, 2)

# ---- another main file is chosen meanwhile: the build of the first paper isn't shown as the other one ----
run = project(**{"sub/main.tex": DOC.replace("one", "of the supplement")})
end = slow(run, "Text one.")
workspace.set_main(run, "sub/main.tex")
end()
assert workspace.load_state(run)["compile"] is None and not workspace.summary(run)["pdf"]
workspace.compile_run(run)
with open(os.path.join(run, "output", "sub", "main.pdf"), "rb") as f:
    assert b"of the supplement" in f.read()

# ---- five at once, started and ended in any order ----
run = project()
threads = []
for n in range(5):
    write(run, f"Text number {n}.")
    threads.append(threading.Thread(target=workspace.compile_run, args=(run,)))
    threads[-1].start()
for t in threads:
    t.join(60)
last = workspace.load_state(run)
assert last["builds"] == 5 and last["compile"]["build"] == last["pdf_build"] == 5
assert shown(run) == ("Text number 4.", last["version"], last["version"])

# ---- the PDF is open in a program that locks it: said plainly, and nothing is mixed ----
before = shown(run)
write(run, "Text six.")
real = wbuild.journal.patiently


def locked(action, *paths):
    if str(paths[-1]).endswith("main.pdf"):
        raise PermissionError(13, "in use")
    return real(action, *paths)


wbuild.journal.patiently = locked
record = workspace.compile_run(run)["compile"]
wbuild.journal.patiently = real
assert not record["pdf"] and "Close the PDF" in record["message"] and shown(run)[:2] == before[:2], record
workspace.compile_run(run)
assert shown(run)[0] == "Text six."

# ---- what a build needs is in its folder: a figure beside a .tex of its name, the other paper's .aux, a shipped .bbl ----
run = project(**{"figures/arch.tex": "x", "figures/arch.pdf": "%PDF", "main.bbl": "x", "refs.bib": "", "supp.tex": DOC, "supp.aux": "labels", "main.log": "old"})
seen: list[set] = []


def look(folder, *a, **k):
    seen.append({os.path.relpath(os.path.join(d, f), folder).replace("\\", "/") for d, _, fs in os.walk(folder) for f in fs})
    return fake_compile(folder, *a, **k)


latex.compile_project = look
left = os.path.join(run, "build", "compile-99")
os.makedirs(left)
os.utime(left, (time.time() - 7200,) * 2)
workspace.compile_run(run)
latex.compile_project = fake_compile
assert seen == [{"main.tex", "figures/arch.tex", "figures/arch.pdf", "main.bbl", "refs.bib", "supp.tex", "supp.aux"}], seen
assert not os.path.exists(left)                          # left by a crash, two hours ago
print("ALL BUILD TESTS PASSED")
