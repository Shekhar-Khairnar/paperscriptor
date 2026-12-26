"""Audit of 935b6e5, files and versions: restoring, "Bring back", rejecting a chat change, uploads, saving and the main
file never lose or change something the author didn't ask for. Offline.
Run: python tests/test_audit_files.py"""
import gzip
import os
import sys
import tempfile
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from fastapi.testclient import TestClient  # noqa: E402

from paperscriptor import config, latex, llm, server, workspace  # noqa: E402
from paperscriptor.workspace import project as wproject  # noqa: E402

config.RUNS_DIR = tempfile.mkdtemp()
latex.engine = lambda: None
llm.supports_tools = lambda model: False
REPLY = {"text": ""}
llm.LLM.stream_chat = lambda self, *a, **k: REPLY["text"]
DOC = "\\documentclass{article}\n\\begin{document}\nText.\n\\end{document}\n"
c = TestClient(server.app)
ONE_NAME = os.path.exists(__file__.replace("test_audit_files", "TEST_AUDIT_FILES"))   # Windows, macOS: case is ignored


def project(files=None):
    pid = f"20990107-{uuid.uuid4().int % 1000000:06d}-{uuid.uuid4().hex[:8]}"
    run = os.path.join(config.RUNS_DIR, pid)
    for rel, text in {"main.tex": DOC, "z.tex": "Old z.\n", **(files or {})}.items():
        full = os.path.join(run, "paper", *rel.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as f:
            f.write(text if isinstance(text, bytes) else text.encode())
    workspace.load_state(run, "main.tex")
    return pid, run


def names(run):
    return sorted(wproject._all_files(run))


def read(run, rel):
    with open(os.path.join(run, "paper", *rel.split("/")), encoding="utf-8") as f:
        return f.read()


def post(pid, what, **body):
    return c.post(f"/api/projects/{pid}/{what}", json=body)


def state(run):
    return workspace.load_state(run)


def snapshot(run):
    """Every file with its bytes, and the history: what must be the same after a refused change."""
    files = {}
    for rel in names(run):
        with open(os.path.join(run, "paper", *rel.split("/")), "rb") as f:
            files[rel] = f.read()
    return files, state(run)["versions"], state(run)["main"]


def chat(pid, text, message="do it"):
    REPLY["text"] = text
    d = post(pid, "chat", message=message, api_key="k", model="openai/gpt-6-luna").json()
    return d["messages"][-1]


# ---------------------------------------------------------------- 1. restoring after a case-only rename
def test_restore_case_rename():
    for old, new in (("main.tex", "Main.tex"), ("z.tex", "Z.tex")):
        pid, run = project()
        assert post(pid, "rename", path=old, new_path=new).status_code == 200
        assert new in names(run)
        d = post(pid, "restore", version=1).json()
        assert names(run) == ["main.tex", "z.tex"], names(run)
        assert read(run, "main.tex") == DOC and read(run, "z.tex") == "Old z.\n" and d["main"] == "main.tex"
        post(pid, "restore", version=2)                                 # and forward again
        assert new in names(run) and old not in names(run) and len(names(run)) == 2, names(run)


def test_restore_folder_case():
    pid, run = project({"sec/a.tex": "A\n", "sec/fig.png": b"\x89PNG"})
    post(pid, "rename", path="sec", new_path="Sec")
    post(pid, "restore", version=1)
    assert read(run, "sec/a.tex") == "A\n" and "sec/a.tex" in names(run), names(run)
    # a figure isn't versioned: where names ignore case it is in the same folder, elsewhere it stays where it was
    assert ("sec/fig.png" if ONE_NAME else "Sec/fig.png") in names(run), names(run)


def test_restore_keeps_different_files_apart():
    if ONE_NAME:
        return          # needs a system where a.tex and A.tex are two files
    pid, run = project({"a.tex": "small\n", "A.tex": "big\n"})
    post(pid, "file", path="a.tex", text="changed\n")
    post(pid, "restore", version=1)
    assert read(run, "a.tex") == "small\n" and read(run, "A.tex") == "big\n"


def test_restore_failure_changes_nothing():
    pid, run = project()
    post(pid, "rename", path="z.tex", new_path="Z.tex")
    post(pid, "file", path="main.tex", text=DOC.replace("Text", "New"))
    before = snapshot(run)
    real, count = wproject._write, [0]

    def write(path, text):
        count[0] += 1
        if count[0] == 2:
            raise OSError("disk full")
        real(path, text)
    wproject._write = write
    try:
        workspace.restore(run, 1)
        raise AssertionError("no error")
    except OSError:
        pass
    finally:
        wproject._write = real
    assert snapshot(run) == before, names(run)


# ---------------------------------------------------------------- 2. "Bring back" restores the change that was shown
def test_bring_back_the_shown_change():
    pid, run = project()
    post(pid, "file", path="z.tex", text="New z.\n")
    shown = c.get(f"/api/projects/{pid}/compare", params={"a": 1}).json()["changes"][0]
    post(pid, "new", path="a.tex")                                       # sorts before z.tex: the ids move
    body = {"version": 1, "key": shown.get("key", ""), "line": shown["line"], "change": shown["id"]}
    r = post(pid, "restore-part", **body)
    assert r.status_code == 200, r.text
    assert read(run, "z.tex") == "Old z.\n" and "a.tex" in names(run)
    before = snapshot(run)
    assert post(pid, "restore-part", **body).status_code == 409 and snapshot(run) == before   # done already


def test_bring_back_refuses_a_stale_change():
    pid, run = project()
    post(pid, "file", path="z.tex", text="New z.\n")
    post(pid, "new", path="a.tex")
    created, changed = c.get(f"/api/projects/{pid}/compare", params={"a": 1}).json()["changes"]
    post(pid, "file", path="z.tex", text="Newer z.\n")
    post(pid, "file", path="a.tex", text="Work in the new file.\n")
    before = snapshot(run)
    for change in (created, changed):
        r = post(pid, "restore-part", version=1, key=change.get("key", ""), line=change["line"], change=change["id"])
        assert r.status_code == 409 and snapshot(run) == before, (change, r.text)


def test_bring_back_repeated_changes():
    pid, run = project({"z.tex": "a\nb\nc\nX\na\nb\nc\nd\ne\na\nb\nc\nX\na\nb\nc\n"})
    post(pid, "file", path="z.tex", text=read(run, "z.tex").replace("X", "Y"))
    one, two = c.get(f"/api/projects/{pid}/compare", params={"a": 1}).json()["changes"]
    r = post(pid, "restore-part", version=1, key=two.get("key", ""), line=two["line"], change=2)
    assert r.status_code == 200 and read(run, "z.tex").count("X") == 1 and read(run, "z.tex").rindex("X") > 15


# ---------------------------------------------------------------- 3. rejecting a chat change
def test_reject_new_file_keeps_later_work():
    pid, run = project()
    m = chat(pid, "Added.\nadded.tex\n<<<<<<< SEARCH\n=======\nBy the chat.\n>>>>>>> REPLACE\n")
    post(pid, "file", path="added.tex", text="By the author.\n")
    r = post(pid, "undo-change", version=m["version"], change=m["changes"][0]["id"])
    assert r.status_code == 409 and read(run, "added.tex") == "By the author.\n", r.text
    m = chat(pid, "Added.\nmore.tex\n<<<<<<< SEARCH\n=======\nBy the chat.\n>>>>>>> REPLACE\n")     # untouched: goes
    assert post(pid, "undo-change", version=m["version"], change=m["changes"][0]["id"]).status_code == 200
    assert "more.tex" not in names(run)


def test_reject_move_puts_the_file_back():
    pid, run = project()
    m = chat(pid, "Moved.\nMOVE z.tex -> sec/moved.tex\nMOVE main.tex -> paper.tex\n")
    assert names(run) == ["paper.tex", "sec/moved.tex"] and state(run)["main"] == "paper.tex"
    for change in m["changes"]:
        r = post(pid, "undo-change", version=m["version"], change=change["id"])
        assert r.status_code == 200, r.text
    assert names(run) == ["main.tex", "z.tex"] and read(run, "z.tex") == "Old z.\n", names(run)
    assert state(run)["main"] == "main.tex"


def test_reject_move_checks_both_ends():
    pid, run = project()
    m = chat(pid, "Moved.\nMOVE z.tex -> moved.tex\nmoved.tex\n<<<<<<< SEARCH\nOld z.\n=======\nBetter z.\n>>>>>>> REPLACE\n")
    undo = {"version": m["version"], "change": m["changes"][0]["id"]}
    post(pid, "new", path="z.tex")
    before = snapshot(run)
    assert post(pid, "undo-change", **undo).status_code == 409 and snapshot(run) == before    # z.tex is taken
    post(pid, "delete", path="z.tex")
    post(pid, "file", path="moved.tex", text="Mine.\n")
    before = snapshot(run)
    assert post(pid, "undo-change", **undo).status_code == 409 and snapshot(run) == before    # edited since
    post(pid, "file", path="moved.tex", text="Better z.\n")
    assert post(pid, "undo-change", **undo).status_code == 200
    assert "moved.tex" not in names(run) and read(run, "z.tex") == "Old z.\n"                 # the move and its edit


def test_reject_move_saved_by_an_older_version():
    pid, run = project()
    m = chat(pid, "Moved.\nMOVE z.tex -> moved.tex\n")
    st = state(run)
    st["messages"][-1]["changes"][0].pop("moved_from", None)            # as 2.0.0 saved it: a new file
    st["messages"][-1]["changes"][0].update(created=True, old="")
    workspace.save_state(run, st)
    assert post(pid, "undo-change", version=m["version"], change=1).status_code == 200
    assert names(run) == ["main.tex", "z.tex"], names(run)


# ---------------------------------------------------------------- 8. uploads: all of them or none
def upload(pid, *files, folder=""):
    return c.post(f"/api/projects/{pid}/upload", data={"folder": folder}, files=[("files", (n, d)) for n, d in files])


def test_upload_checks_everything_first():
    pid, run = project({"fig.png": b"old figure", "sec/a.tex": "A\n"})
    before = snapshot(run)
    good = ("main.tex", DOC.replace("Text", "Replaced").encode())
    for bad in ((".hidden", b"x"), ("../out.tex", b"x"), ("MAIN.tex", b"x"), ("sec", b"x"), ("z.tex/inside.tex", b"x")):
        r = upload(pid, good, ("fig.png", b"new figure"), bad)
        assert r.status_code == 400, (bad, r.text)
        assert snapshot(run) == before, (bad, names(run))
    r = upload(pid, good, ("fig.png", b"new figure"), ("deep/er/b.tex", b"B\n"))
    assert r.status_code == 200 and "Replaced" in read(run, "main.tex") and read(run, "deep/er/b.tex") == "B\n"
    assert "can't bring back the old fig.png" in state(run)["messages"][-1]["text"]


def test_upload_write_failure_rolls_back():
    pid, run = project({"fig.png": b"old figure"})
    before = snapshot(run)
    real = os.replace

    def replace(src, dst):
        if str(dst).endswith("last.png"):
            raise OSError(28, "No space left on device")
        return real(src, dst)
    wproject.os.replace = replace
    try:
        r = upload(pid, ("main.tex", DOC.replace("Text", "New").encode()), ("fig.png", b"new figure"), ("new/last.png", b"x"))
    finally:
        wproject.os.replace = real
    assert r.status_code == 409 and snapshot(run) == before, (r.text, names(run))
    assert not os.path.exists(os.path.join(run, "paper", "new"))
    assert not os.path.exists(os.path.join(run, "workspace", "journal_files"))


# ---------------------------------------------------------------- 9. a save the editor couldn't open again
def test_save_size_limit():
    pid, run = project()
    before = snapshot(run)
    for text in ("a" * 2_000_001, "é" * 1_000_001):                      # the limit counts bytes, not characters
        r = post(pid, "file", path="z.tex", text=text)
        assert r.status_code == 413 and "2 MB" in r.json()["detail"], r.status_code
        assert snapshot(run) == before
    assert post(pid, "file", path="z.tex", text="é" * 1_000_000).status_code == 200
    assert c.get(f"/api/projects/{pid}/file", params={"path": "z.tex"}).status_code == 200


# ---------------------------------------------------------------- 10. saving a file that was renamed meanwhile
def test_stale_save_after_rename():
    pid, run = project()
    post(pid, "rename", path="z.tex", new_path="section.tex")
    before = snapshot(run)
    r = post(pid, "file", path="z.tex", text="Draft.\n", base="Old z.\n")
    assert r.status_code == 409 and "no longer exists" in r.json()["detail"] and snapshot(run) == before, r.text
    r = post(pid, "file", path="z.tex", text="Draft.\n", base="Old z.\n", force=True)    # the author asks for it
    assert r.status_code == 200 and read(run, "z.tex") == "Draft.\n" and read(run, "section.tex") == "Old z.\n"
    assert post(pid, "file", path="brand-new.tex", text="x\n").status_code == 200        # no base: a new file
    post(pid, "rename", path="section.tex", new_path="Section.tex")
    r = post(pid, "file", path="section.tex", text="Draft.\n", base="Old z.\n")
    assert r.status_code == 409 and "Section.tex" in names(run) and "section.tex" not in names(run), r.text


# ---------------------------------------------------------------- 13. another main file is a version of its own
def test_set_main_is_a_version():
    pid, run = project({"second.tex": DOC.replace("Text", "Second"), "sub/main.tex": DOC})
    st = state(run)
    st["compile"], st["pdf_version"] = {"version": 1, "main": "main.tex", "pdf": True}, 1
    workspace.save_state(run, st)
    d = post(pid, "main", path="second.tex").json()
    assert d["version"] == 2 and d["versions"][-1]["main"] == "second.tex", d["versions"][-1]
    assert d["compile"] is None and d["pdf_version"] is None
    assert post(pid, "restore", version=2).json()["main"] == "second.tex"
    assert post(pid, "restore", version=1).json()["main"] == "main.tex"
    # both build main.pdf: the PDF of the other paper isn't shown as this one's
    with open(os.path.join(run, "paper", "main.pdf"), "wb") as f:
        f.write(b"%PDF")
    with gzip.open(os.path.join(run, "paper", "main.synctex.gz"), "wt") as f:
        f.write("x")
    assert post(pid, "main", path="sub/main.tex").json()["pdf"] is False


# ---------------------------------------------------------------- audit of ecfce42: one failed step changes nothing
def everything(run):
    out = {}
    for d, _, files in os.walk(run):
        for f in files:
            if f == ".project.lock":              # made by the first change, holds nothing
                continue
            with open(os.path.join(d, f), "rb") as fh:
                out[os.path.relpath(os.path.join(d, f), run)] = fh.read()
    return out


def test_failed_change_by_hand_leaves_nothing():
    changes = (("file", dict(path="z.tex", text="New z.\n")), ("new", dict(path="new/a.tex")), ("delete", dict(path="z.tex")), ("delete", dict(path="sec")),
               ("copy", dict(path="z.tex", new_path="copy/z.tex")), ("rename", dict(path="z.tex", new_path="moved/z.tex")),
               ("rename", dict(path="sec", new_path="part")), ("main", dict(path="second.tex")))
    real_commit, real_save = wproject._commit, wproject.save_state

    def full(*a, **k):
        raise OSError(28, "No space left on device")

    def late(run, *a, **k):                       # the snapshot is written, then the state isn't
        real_commit(run, *a, **k)
        raise OSError(28, "No space left on device")
    for what, body in changes:
        for step, broken in (("_commit", full), ("_commit", late), ("save_state", full)):
            pid, run = project({"second.tex": DOC, "sec/a.tex": "A\n", "sec/fig.png": b"picture"})
            before = everything(run)
            setattr(wproject, step, broken)
            try:
                r = post(pid, what, **body)
            finally:
                wproject._commit, wproject.save_state = real_commit, real_save
            assert r.status_code == 409 and "nothing was changed" in r.json()["detail"], (what, step, r.status_code, r.text)
            assert everything(run) == before, (what, body, step, set(everything(run)) ^ set(before))
            r = post(pid, what, **body)
            assert r.status_code == 200 and r.json()["version"] == 2, (what, r.text)


# ---------------------------------------------------------------- the main file stays a complete document
def test_upload_keeps_the_main_file_whole():
    pid, run = project()
    before = snapshot(run)
    for name in ("main.tex", *(["MAIN.TEX"] if ONE_NAME else [])):
        for data in (b"Just some text.\n", b"", DOC.replace("\\end{document}", "").encode()):
            r = upload(pid, (name, data), ("fig.png", b"x"))
            assert r.status_code in (400, 409, 422) and snapshot(run) == before, (name, data, r.status_code, r.text)


def test_main_file_in_other_letters():
    if not ONE_NAME:
        return
    pid, run = project({"sec/a.tex": "A\n"})
    before = snapshot(run)
    r = post(pid, "delete", path="MAIN.TEX")
    assert r.status_code in (400, 409) and snapshot(run) == before, r.text
    d = post(pid, "rename", path="MAIN.TEX", new_path="paper.tex").json()
    assert d["main"] == "paper.tex" and names(run) == ["paper.tex", "sec/a.tex", "z.tex"], d
    assert post(pid, "delete", path="SEC/A.TEX").status_code == 200 and "sec/a.tex" not in names(run)


failed = []
for name, test in list(globals().items()):
    if name.startswith("test_"):
        try:
            test()
        except Exception as e:   # noqa: BLE001 (every test runs, so one failure doesn't hide the next)
            failed.append(name)
            print(f"FAIL {name}: {type(e).__name__}: {str(e)[:300]}")
assert not failed, failed
print("ALL AUDIT FILE TESTS PASSED")
