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
from paperscriptor.workspace import project as wproject  # noqa: E402

config.RUNS_DIR = tempfile.mkdtemp()
llm.supports_tools = lambda model: False
c = TestClient(server.app)
DOC = "\\documentclass{article}\n\\begin{document}\nText one.\n\\end{document}\n"
hook = {}        # "during": called with the folder and the text while a build runs


def fake_compile(folder, main="main.tex", timeout=600, search_dirs=(), job=""):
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
    stem = os.path.join(folder, job or os.path.splitext(os.path.basename(main))[0])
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

# ---- a project from before run/output: the PDFs of its builds are in paper/ ----
def older(files: dict, main="main.tex", **more) -> str:
    run = project(files)
    state = workspace.load_state(run)
    del state["separate"]
    state.update({"main": main, **more})
    for name in [n for n in files if n.endswith(".pdf")]:      # put back: a new project had none of this
        put(run, name, files[name])
        if name[:-4] + ".synctex.gz" in files:
            put(run, name[:-4] + ".synctex.gz", files[name[:-4] + ".synctex.gz"])
    workspace.save_state(run, state)
    return run


def output(run: str) -> list[str]:
    top = os.path.join(run, "output")
    return sorted(os.path.relpath(os.path.join(d, f), top).replace("\\", "/") for d, _, fs in os.walk(top) for f in fs)


def built_one(stem: str) -> dict:
    return {stem + ".pdf": b"%PDF " + stem.encode(), stem + ".synctex.gz": b"x", stem + ".aux": b"y"}


# a generated paper that the editor never opened
run = project(built_one("main"))
assert names(run) == ["main.tex"] and output(run) == ["main.aux", "main.pdf", "main.synctex.gz"]
assert c.get(url(run) + "/pdf").content == b"%PDF main"
# earlier main files, one renamed outside the app (the history still says main.tex) while a figure has its name
FIG = DOC.replace("Text one.", "\\includegraphics{figures/main}")
run = older({**built_one("main"), **built_one("supp"), "supp.tex": DOC, "figures/main.png": b"PNG"})
os.replace(os.path.join(run, "paper", "main.tex"), os.path.join(run, "paper", "study.tex"))
put(run, "study.tex", FIG)
os.remove(os.path.join(run, "paper", "supp.tex"))
assert names(run) == ["figures/main.png", "study.tex"], names(run)
assert {"main.pdf", "supp.pdf"} <= set(output(run))                       # moved, not deleted
# no proof that a build made it: it is the author's, also with the name of the paper, and no build replaces it
for files, more in (({"main.pdf": b"%PDF mine"}, {}), ({"plot.tex": DOC, "plot.pdf": b"%PDF mine"}, {"main": "plot.tex"})):
    run = older(files, **more)
    mine = next(n for n in files if n.endswith(".pdf"))
    for _ in range(2):
        workspace.compile_run(run)
        assert zipped(run)[mine] == b"%PDF mine" and c.get(url(run) + "/pdf").content.startswith(b"%PDF \\documentclass")
# open in another program: it is shown and kept out of the list, and moved another time
run = older(built_one("main"))
real_replace = os.replace


def held(a, b):
    if str(a).endswith("main.pdf") and "paper" in str(a):
        raise PermissionError(13, "in use")
    return real_replace(a, b)


wproject.os.replace = held
assert names(run) == ["main.tex"] and workspace.summary(run)["pdf"] and listed(run) == {"main.tex"}
wproject.os.replace = real_replace
assert workspace.summary(run)["pdf"] and names(run) == ["main.tex"] and not os.path.exists(os.path.join(run, "paper", "main.pdf"))
assert workspace.load_state(run)["separate"] and output(run) == ["main.aux", "main.pdf", "main.synctex.gz"]

# ---- a figure with the name of the paper is never replaced ----
run = project({"plot.pdf": b"%PDF the figure", "main.tex": DOC.replace("Text one.", "\\includegraphics{plot}")})
workspace.compile_run(run)
workspace.rename_file(run, "main.tex", "plot.tex")
used: list[bytes] = []
hook["during"] = lambda folder, text: used.append(open(os.path.join(folder, "plot.pdf"), "rb").read())
for _ in range(2):
    d = workspace.compile_run(run)
    assert d["pdf"] and d["pdf_version"] == d["version"]
wbuild.compile_staged(run, "plot.tex", {})
hook.clear()
assert used == [b"%PDF the figure"] * 3                                  # and LaTeX finds it, not its own PDF
assert zipped(run)["plot.pdf"] == b"%PDF the figure"
assert b"includegraphics{plot}" in c.get(url(run) + "/pdf").content
workspace.restore(run, 1)
assert zipped(run)["plot.pdf"] == b"%PDF the figure"

# ---- the PDF goes with its document; another document of that name never gets it ----
run = project({"a/main.tex": DOC.replace("one", "A"), "b/main.tex": DOC.replace("one", "B")}, main="a/main.tex")
workspace.compile_run(run)
workspace.set_main(run, "b/main.tex")
assert not workspace.summary(run)["pdf"]
workspace.compile_run(run)
assert output(run) == [f"{d}/main{e}" for d in "ab" for e in (".aux", ".pdf", ".synctex.gz")]
d = workspace.rename_file(run, "b", "c")
assert d["pdf"] and d["pdf_version"] == 2 and b"Text B." in c.get(url(run) + "/pdf").content
workspace.delete_file(run, "a")
workspace.new_file(run, "a/main.tex")
assert not [n for n in output(run) if n.startswith("a/")]
# the main file is renamed outside the app: its old PDF stays out of the paper, whatever its figures are called
run = project({"figures/main.pdf": b"%PDF fig", "main.tex": FIG})
workspace.compile_run(run)
os.replace(os.path.join(run, "paper", "main.tex"), os.path.join(run, "paper", "study.tex"))
assert zipped(run) == {"figures/main.pdf": b"%PDF fig", "study.tex": FIG.encode()}
# a supplement that shows the paper, and uses its labels
run = project({"supp.tex": DOC.replace("Text one.", "\\externaldocument{main}\\includepdf[pages=-]{main.pdf}")})
workspace.compile_run(run)
workspace.set_main(run, "supp.tex")
hook["during"] = lambda folder, text: used.append(b" ".join(sorted(n.encode() for n in os.listdir(folder))))
d = workspace.compile_run(run)
hook.clear()
assert used[-1] == b"main.aux main.pdf main.tex supp.tex" and not d["compile"]["missing"]
assert names(run) == ["main.pdf", "main.tex", "supp.tex"] and listed(run) == {"main.tex", "supp.tex"}
put(run, "supp.tex", DOC.replace("Text one.", "% \\includepdf{main.pdf}\n\\includegraphics{figures/main}"))
assert names(run) == ["main.tex", "supp.tex"]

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
    base = os.path.join(run, "output", "main")
    with open(base + ".pdf", "rb") as f, gzip.open(base + ".synctex.gz", "rt") as g, open(base + ".aux") as h:
        out = ["two" if "two" in t else "one" for t in (f.read().decode(), g.read(), h.read())]
    with open(os.path.join(run, "paper.pdf"), "rb") as f:         # the copy the home page offers
        second = "two" if b"two" in f.read() else "one"
    assert second == out[0], (second, out)
    return out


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
    assert not [n for d in ("output", ".") for n in os.listdir(os.path.join(run, d)) if n.endswith("tmp")]
    workspace.compile_run(run)
    assert parts(run) == ["two"] * 3 and workspace.load_state(run)["pdf_version"] == 2

# only the second copy is open in another program: the new PDF is shown, and the home page gives that one
run = project()
workspace.compile_run(run)
workspace.save_file(run, "main.tex", DOC.replace("one", "two"))


def second_locked(action, *paths):
    if os.path.basename(str(paths[-1])) == "paper.pdf":
        raise PermissionError(13, "in use")
    return real(action, *paths)


wbuild.journal.patiently = second_locked
assert workspace.compile_run(run)["pdf_version"] == 2
wbuild.journal.patiently = real
job = llm.Job("20990109-000000-aaaaaaaa", run)
job.files["paper.pdf"] = os.path.join(run, "paper.pdf")
server.JOBS[job.id] = job
assert b"Text two." in c.get(f"/api/jobs/{job.id}/files/paper.pdf").content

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
with open(os.path.join(run, "output", "main.pdf"), "rb") as f:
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
