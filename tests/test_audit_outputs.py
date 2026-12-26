"""What a build and an export leave behind: which PDFs are the compiler's and which are the author's, a PDF that is
always shown with its own labels and jumps, and staged builds and downloads that run at the same time. The compiler is
a fake one. Offline. Run: python tests/test_audit_outputs.py"""
import gzip
import io
import os
import sys
import tempfile
import threading
import time
import uuid
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fastapi.testclient import TestClient  # noqa: E402

from paperscriptor import config, latex, llm, server, workspace  # noqa: E402
from paperscriptor.workspace import build as wbuild  # noqa: E402

config.RUNS_DIR = tempfile.mkdtemp()
llm.supports_tools = lambda model: False
c = TestClient(server.app)
DOC = "\\documentclass{article}\n\\begin{document}\nText one.\n\\end{document}\n"
hook = {}        # "during": called with the folder and the text while a build runs


def fake_compile(folder, main="main.tex", timeout=600, search_dirs=()):
    """The PDF is the text and the figure; a text with BROKEN gives an error."""
    path = os.path.join(folder, *main.split("/"))
    with open(path, encoding="utf-8") as f:
        text = f.read()
    if "during" in hook:
        hook["during"](folder, text)
        with open(path, encoding="utf-8") as f:
            text = f.read()
    figure = os.path.join(folder, "figures", "plot.png")
    seen = open(figure, "rb").read() if os.path.exists(figure) else b""
    stem = os.path.join(folder, os.path.splitext(os.path.basename(main))[0])
    with open(stem + ".pdf", "wb") as f:
        f.write(b"%PDF " + text.encode() + seen)
    with gzip.open(stem + ".synctex.gz", "wt", encoding="utf-8") as f:
        f.write(text)
    with open(stem + ".aux", "w", encoding="utf-8") as f:
        f.write(text)
    errors = [{"file": main, "line": 3, "message": "Undefined control sequence"}] if "BROKEN" in text else []
    return {"ok": not errors, "pdf": stem + ".pdf", "engine": "fake", "errors": errors, "seconds": 0, "message": "",
            "status": "errors" if errors else "ok"}


latex.compile_project, latex.engine = fake_compile, lambda: "fake"


def put(run: str, rel: str, data) -> None:
    full = os.path.join(run, "paper", *rel.split("/"))
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "wb") as f:
        f.write(data if isinstance(data, bytes) else data.encode())


def project(files=None, main="main.tex") -> str:
    run = os.path.join(config.RUNS_DIR, f"20990109-{uuid.uuid4().int % 1000000:06d}-{uuid.uuid4().hex[:8]}")
    for rel, data in {"main.tex": DOC, **(files or {})}.items():
        put(run, rel, data)
    workspace.load_state(run, main)
    return run


def url(run: str) -> str:
    return f"/api/projects/{os.path.basename(run)}"


def zipped(run: str) -> dict[str, bytes]:
    r = c.get(url(run) + "/zip")
    assert r.status_code == 200, r.text
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        return {n: z.read(n) for n in z.namelist()}


def listed(run: str) -> set[str]:
    return {f["path"] for f in workspace.list_files(run)}


def names(run: str) -> list[str]:
    return sorted(zipped(run))


# ---- the main file is renamed after a build: the old PDF isn't part of the project ----
run = project()
workspace.compile_run(run)
assert names(run) == ["main.tex"]
workspace.rename_file(run, "main.tex", "study.tex")
assert names(run) == ["study.tex"] and listed(run) == {"study.tex"}
workspace.save_file(run, "study.tex", DOC.replace("one", "two"))
workspace.compile_run(run)
assert names(run) == ["study.tex"] and listed(run) == {"study.tex"}, names(run)
# a PDF the author adds under the old name is the author's
put(run, "main.pdf", b"%PDF a figure")
assert names(run) == ["main.pdf", "study.tex"]
# a generated paper: its first PDF was made before the editor opened it
run = project({"main.pdf": b"%PDF made by the pipeline"})
workspace.rename_file(run, "main.tex", "study.tex")
assert names(run) == ["study.tex"]
# renamed with its folder, moved back by undoing, and another main file chosen
run = project({"src/main.tex": DOC, "supp.tex": DOC}, main="src/main.tex")
workspace.compile_run(run)
workspace.rename_file(run, "src", "source")
workspace.compile_run(run)
workspace.set_main(run, "supp.tex")
workspace.compile_run(run)
workspace.set_main(run, "main.tex")
workspace.compile_run(run)
assert names(run) == ["main.tex", "source/main.tex", "supp.tex"], names(run)
# a chat reply renames it
run = project()
workspace.compile_run(run)
llm.LLM.stream_chat = lambda self, *a, **k: "Renamed.\n\nMOVE main.tex -> study.tex\n"
d = c.post(url(run) + "/chat", json={"message": "rename main.tex to study.tex", "model": "x/y", "api_key": "k"}).json()
if d["main"] == "study.tex":
    assert names(run) == ["study.tex"], names(run)
else:
    raise AssertionError(d["messages"][-1])
# going back to the version before the rename, too
workspace.restore(run, 1)
workspace.compile_run(run)
assert names(run) == ["main.tex"], names(run)
# a project from before this was recorded: the main files of its versions say which PDFs are output
run = project({"study.pdf": b"%PDF older build"})
workspace.rename_file(run, "main.tex", "study.tex")
workspace.rename_file(run, "study.tex", "last.tex")
state = workspace.load_state(run)
state.pop("outputs")
workspace.save_state(run, state)
assert names(run) == ["last.tex"], names(run)
# another document includes the output: then it is needed
put(run, "last.tex", DOC.replace("Text one.", "\\includepdf[pages=-]{study.pdf}"))
assert names(run) == ["last.tex", "study.pdf"]
put(run, "last.tex", DOC.replace("Text one.", "% \\includepdf{study.pdf}"))
assert names(run) == ["last.tex"]

# ---- a figure beside its source ----
USES = DOC.replace("Text one.", "\\includegraphics{figures/score}")
run = project({"main.tex": USES, "figures/score.tex": "\\documentclass{standalone}", "figures/score.pdf": b"%PDF score",
               "top.tex": "\\documentclass{standalone}", "top.pdf": b"%PDF top"})
want = ["figures/score.pdf", "figures/score.tex", "main.tex", "top.pdf", "top.tex"]
workspace.compile_run(run)
assert names(run) == want and zipped(run)["figures/score.pdf"] == b"%PDF score" and listed(run) == set(want)
seen: list[bool] = []
hook["during"] = lambda folder, text: seen.append(os.path.exists(os.path.join(folder, "figures", "score.pdf")))
wbuild.compile_staged(run, "main.tex", {})
hook.clear()
assert seen == [True]


# ---- one of the files of a PDF is locked: all of them stay as they were ----
def parts(run: str) -> list[str]:
    base = os.path.join(run, "paper", "main")
    with open(base + ".pdf", "rb") as f, gzip.open(base + ".synctex.gz", "rt") as g, open(base + ".aux") as h:
        return ["two" if "two" in t else "one" for t in (f.read().decode(), g.read(), h.read())]


real = wbuild.journal.patiently
for ending in (".pdf", ".synctex.gz", ".aux", "state.json"):
    run = project()
    workspace.compile_run(run)
    assert parts(run) == ["one"] * 3
    workspace.save_file(run, "main.tex", DOC.replace("one", "two"))

    def locked(action, *paths, ending=ending):
        if str(paths[-1]).endswith("main" + ending):
            raise PermissionError(13, "in use")
        return real(action, *paths)
    save = wbuild.save_state

    def fails(run_, state):
        if state.get("pdf_version") == 2:
            raise OSError(28, "No space left on device")
        save(run_, state)
    wbuild.journal.patiently = locked
    if ending == "state.json":
        wbuild.save_state = fails
    try:
        record = workspace.compile_run(run)["compile"]
    except OSError:
        record = None
    wbuild.journal.patiently, wbuild.save_state = real, save
    state = workspace.load_state(run)
    assert parts(run) == ["one"] * 3 and state["pdf_version"] == 1, (ending, parts(run))
    if ending == "state.json":
        assert record is None and not wbuild.journal.pending(run)
    else:
        assert not record["pdf"] and "couldn't replace" in record["message"], record
    assert not [n for n in os.listdir(os.path.join(run, "paper")) if n.endswith("tmp")]
    workspace.compile_run(run)
    assert parts(run) == ["two"] * 3 and workspace.load_state(run)["pdf_version"] == 2

# ---- a figure is replaced while the chat's edit compiles: that PDF isn't the newest version ----
run = project({"figures/plot.png": b"OLD"})
workspace.compile_run(run)
EDIT = "Done.\n\nmain.tex\n<<<<<<< SEARCH\nText one.\n=======\nText by the chat.\n>>>>>>> REPLACE\n"
llm.LLM.stream_chat = lambda self, *a, **k: EDIT
hook["during"] = lambda folder, text: "by the chat" in text and put(run, "figures/plot.png", b"NEW")
d = c.post(url(run) + "/chat", json={"message": "change it", "model": "x/y", "api_key": "k"}).json()
hook.clear()
assert d["version"] == 2 and d["pdf_version"] == 1, (d["version"], d["pdf_version"])      # the page compiles it again
workspace.compile_run(run)
with open(os.path.join(run, "paper", "main.pdf"), "rb") as f:
    assert f.read().endswith(b"NEW")
# nothing changed meanwhile: the edit's PDF is shown at once
run = project({"figures/plot.png": b"OLD"})
d = c.post(url(run) + "/chat", json={"message": "change it", "model": "x/y", "api_key": "k"}).json()
assert d["version"] == d["pdf_version"] == 2
# the check before new results are written doesn't take a build with another figure for the current one
folders: list[str] = []
hook["during"] = lambda folder, text: folders.append(folder.replace("\\", "/"))
wbuild.compile_check(run, {})
assert len(folders) == 1
put(run, "figures/plot.png", b"NEW")
wbuild.compile_check(run, {})
hook.clear()
assert len(folders) == 3 and "/staged-before/" in folders[1], folders

# ---- two staged builds at once: each sees its own text ----
run = project()
both = threading.Barrier(2, timeout=10)


def meet(folder, text):
    both.wait()                                   # both have written their files
    both.wait() if "BROKEN" not in text else (time.sleep(0.05), both.wait())


hook["during"] = meet
results: dict[str, dict] = {}


def staged(word: str) -> None:
    try:
        results[word] = wbuild.compile_staged(run, "main.tex", {"main.tex": DOC.replace("one", word)})
    except Exception as e:   # noqa: BLE001
        results[word] = {"failed": repr(e)}


threads = [threading.Thread(target=staged, args=(w,)) for w in ("BROKEN", "fine")]
for t in threads:
    t.start()
for t in threads:
    t.join(30)
hook.clear()
assert not results["BROKEN"].get("ok", True) and results["fine"].get("ok"), results
assert not [n for d in ("staged", "staged-before") if os.path.isdir(p := os.path.join(run, "build", d)) for n in os.listdir(p)]

# ---- a download that is slow gets the .zip that was made for it ----
run = project()
sent = []
RealResponse = server.FileResponse


def slow(path, *a, **k):
    sent.append(path)
    if len(sent) == 1:                            # a second download comes before the first one is sent
        workspace.save_file(run, "main.tex", DOC.replace("one", "two"))
        assert b"Text two." in zipped(run)["main.tex"]
    return RealResponse(path, *a, **k)


server.FileResponse = slow
first = zipped(run)
server.FileResponse = RealResponse
assert b"Text one." in first["main.tex"], first
assert len(set(sent)) == 2 and not any(os.path.exists(p) for p in sent)          # and nothing is left of them
assert os.path.basename(workspace.build_zip(run)) == "paper.zip" and os.path.exists(os.path.join(run, "paper.zip"))

# ---- what a crash left is removed an hour later, and nothing that is in use ----
old, new = (os.path.join(run, "build", "staged", n) for n in ("old", "new"))
left = os.path.join(run, "build", "download-x.zip")
for p in (old, new):
    os.makedirs(p)
open(left, "wb").close()
for p in (old, left):
    os.utime(p, (time.time() - 7200,) * 2)
workspace.compile_run(run)
assert os.path.isdir(new) and not os.path.exists(old) and not os.path.exists(left)
print("ALL OUTPUT TESTS PASSED")
