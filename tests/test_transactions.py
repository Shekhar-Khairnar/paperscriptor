"""Audit fixes (P0): a results refresh can't overwrite newer results or text; restoring a version brings back its
results too; an apply or undo that stops half way (a crash, a power cut) recovers to one consistent state.
Uses tests/fixtures/evidence_demo; crashes are real: a child process ends itself at each boundary. Offline.
Run: python tests/test_transactions.py"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
from fastapi.testclient import TestClient  # noqa: E402

from paperscriptor import config, evidence, journal, latex, locking, server, workspace  # noqa: E402
from paperscriptor.verification import refresh  # noqa: E402
from paperscriptor.verification import report as vreport  # noqa: E402
from paperscriptor.workspace import build as wbuild  # noqa: E402

config.RUNS_DIR = tempfile.mkdtemp()
latex.engine = lambda: None
FIX = os.path.join(HERE, "fixtures", "evidence_demo")
MAPPING = json.load(open(os.path.join(FIX, "mapping.json"), encoding="utf-8"))
R = "sections/results.tex"
OLD = open(os.path.join(FIX, "results.csv"), "rb").read()                       # A: fusion test F1 0.820
NEW = open(os.path.join(FIX, "results_refreshed.csv"), "rb").read()             # B: 0.760
C = NEW.replace(b"fusion,f1,0.760", b"fusion,f1,0.750")                          # C: 0.750, imported meanwhile
EXTRA = OLD.replace(b"toy", b"other")                                             # a second source: another dataset
EXTRA_C = EXTRA.replace(b"0.780", b"0.700")
assert C != NEW and EXTRA != OLD and EXTRA_C != EXTRA
_n = [0]


def project():
    _n[0] += 1
    pid = f"20990102-{_n[0]:06d}-{uuid.uuid4().hex[:8]}"
    run = os.path.join(config.RUNS_DIR, pid)
    shutil.copytree(os.path.join(FIX, "paper"), os.path.join(run, "paper"))
    os.makedirs(os.path.join(run, "workspace"), exist_ok=True)
    workspace.load_state(run, "main.tex")
    evidence.open_store(run).import_table("results.csv", OLD, MAPPING, confirm=True)
    return pid, run


def read(run, rel):
    return open(os.path.join(run, "paper", *rel.split("/")), encoding="utf-8").read()


def paper(run):
    return {rel: read(run, rel) for rel in ("main.tex", R)}


def active(run, name="results.csv"):
    return evidence.open_store(run).get_source(name)["active_snapshot_id"]


def versions(run):
    return [v["n"] for v in workspace.load_state(run)["versions"]]


def version_files(run):
    return sorted(os.listdir(os.path.join(run, "workspace", "versions")))


def fails(code, fn, *args, **kw):
    try:
        fn(*args, **kw)
    except (refresh.RefreshError, workspace.WorkspaceError) as e:
        assert e.code == code, (e.code, str(e))
        return str(e)
    raise AssertionError(f"{fn.__name__} didn't fail")


real_check = wbuild.compile_check


def pause_compile(during):
    """Run during() while the refresh compiles its copy (no sleeps: the compile waits for it)."""
    def check(run, texts):
        during()
        return real_check(run, texts)
    refresh.wbuild.compile_check = check


def in_thread(fn):
    out = {}

    def go():
        try:
            out["value"] = fn()
        except Exception as e:   # noqa: BLE001
            out["error"] = e
    t = threading.Thread(target=go)
    t.start()
    t.join(20)
    assert not t.is_alive(), "blocked: the long compile must not hold the project"
    if "error" in out:
        raise out["error"]
    return out.get("value")


# ---------------------------------------------------------------- 1. P0: a stale refresh can't overwrite newer results
pid, run = project()
before, snap_a = paper(run), active(run)
prop = refresh.stage(run, "results.csv", NEW)
n_before = versions(run)
snap_c = {}
pause_compile(lambda: snap_c.update(id=in_thread(
    lambda: evidence.open_store(run).import_table("results.csv", C, MAPPING, confirm=True)["id"])))
msg = fails(409, refresh.apply, run, prop["id"])
assert "results changed" in msg, msg
assert active(run) == snap_c["id"] != prop["new_snapshot"]                       # C, imported later, stays active
assert paper(run) == before and versions(run) == n_before                        # no text change, no new version
assert not any("Refreshed" in v["note"] for v in workspace.load_state(run)["versions"])
assert refresh.get(run, prop["id"])["status"] == "open"                          # not applied; the author re-prepares
assert not journal.pending(run)
workspace.save_file(run, R, read(run, R) + "% the lock was released\n")           # nothing left held
refresh.wbuild.compile_check = real_check

# the paper is edited while the copy compiles
pid, run = project()
prop = refresh.stage(run, "results.csv", NEW)
pause_compile(lambda: in_thread(lambda: workspace.save_file(run, R, read(run, R).replace("F1 was 0.82.", "F1: 0.82."))))
assert "paper changed" in fails(409, refresh.apply, run, prop["id"])
assert "F1: 0.82." in read(run, R) and active(run) != prop["new_snapshot"]
refresh.wbuild.compile_check = real_check

# another source's results change meanwhile (a calculation may use them): also stale
pid, run = project()
evidence.open_store(run).import_table("extra.csv", EXTRA, MAPPING, confirm=True)
prop = refresh.stage(run, "results.csv", NEW)
pause_compile(lambda: in_thread(lambda: evidence.open_store(run).import_table("extra.csv", EXTRA_C, MAPPING,
                                                                              confirm=True)))
assert "results changed" in fails(409, refresh.apply, run, prop["id"])
refresh.wbuild.compile_check = real_check

# two refreshes prepared from the same results: only the first to finish is applied (here from another process)
CHILD_APPLY = """
import sys
sys.path.insert(0, sys.argv[1])
from paperscriptor import config, latex
from paperscriptor.verification import refresh
config.RUNS_DIR = sys.argv[2]
latex.engine = lambda: None
refresh.apply(sys.argv[3], sys.argv[4])
"""
pid, run = project()
first = refresh.stage(run, "results.csv", NEW)
second = refresh.stage(run, "results.csv", C)


def other_process_applies():
    r = subprocess.run([sys.executable, "-c", CHILD_APPLY, ROOT, config.RUNS_DIR, run, first["id"]],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr


pause_compile(other_process_applies)
assert "results changed" in fails(409, refresh.apply, run, second["id"])
assert active(run) == first["new_snapshot"] and refresh.get(run, first["id"])["status"] == "applied"
assert refresh.get(run, second["id"])["status"] == "open"
refresh.wbuild.compile_check = real_check

# the project lock holds across processes
CHILD_LOCK = """
import sys, time
sys.path.insert(0, sys.argv[1])
from paperscriptor import locking
with locking.project_lock(sys.argv[2]):
    print("locked", flush=True)
    time.sleep(1.5)
"""
pid, run = project()
child = subprocess.Popen([sys.executable, "-c", CHILD_LOCK, ROOT, run], stdout=subprocess.PIPE, text=True)
assert child.stdout.readline().strip() == "locked"
t0 = time.time()
workspace.save_file(run, R, read(run, R) + "% waited\n")
assert time.time() - t0 > 0.5, "saved while another process held the project"
child.wait(30)
try:
    with locking.project_lock(run, timeout=0.2):
        with locking.project_lock(run, timeout=0.2):      # the same thread may enter again
            pass
except locking.ProjectBusy:
    raise AssertionError("reentrant lock refused")

# refreshes of two projects at the same time: no deadlock
(p1, r1), (p2, r2) = project(), project()
props = {r1: refresh.stage(r1, "results.csv", NEW), r2: refresh.stage(r2, "results.csv", NEW)}
threads = [threading.Thread(target=refresh.apply, args=(r, props[r]["id"])) for r in (r1, r2)]
for t in threads:
    t.start()
for t in threads:
    t.join(60)
    assert not t.is_alive()
assert active(r1) == props[r1]["new_snapshot"] and active(r2) == props[r2]["new_snapshot"]

# ---------------------------------------------------------------- 2. P0: restoring a version restores its results
pid, run = project()
evidence.open_store(run).import_table("extra.csv", EXTRA, MAPPING, confirm=True)      # a second source, never refreshed
extra = active(run, "extra.csv")
before, snap_a = paper(run), active(run)
v_a = workspace.load_state(run)["version"]       # results were added after this version was made: it still knows them
assert workspace.load_state(run)["versions"][-1]["results"] == {
    evidence.open_store(run).source_id("results.csv"): snap_a, evidence.open_store(run).source_id("extra.csv"): extra}
prop = refresh.stage(run, "results.csv", NEW)
v_b = refresh.apply(run, prop["id"])["version"]
after = paper(run)
d = workspace.restore(run, v_a)
assert paper(run) == before and active(run) == snap_a and active(run, "extra.csv") == extra
assert d["restored_results"] and not d.get("results_note")
rep = vreport.latest_report(run)
assert rep["freshness"] == "current" and not [c for c in rep["claims"] if c["status"] == "contradicted"]
assert workspace.load_state(run)["versions"][-1]["results"][evidence.open_store(run).source_id("results.csv")] == snap_a
workspace.restore(run, v_b)                                                          # and forward again
assert paper(run) == after and active(run) == prop["new_snapshot"] and active(run, "extra.csv") == extra
# the same as the refresh's own undo
pid2, run2 = project()
a2 = active(run2)
p2 = refresh.stage(run2, "results.csv", NEW)
refresh.apply(run2, p2["id"])
refresh.undo(run2, p2["id"])
restored_via_undo = (paper(run2), active(run2) == a2)
pid3, run3 = project()
a3 = active(run3)
v3 = workspace.load_state(run3)["version"]
refresh.apply(run3, refresh.stage(run3, "results.csv", NEW)["id"])
workspace.restore(run3, v3)
assert (paper(run3), active(run3) == a3) == restored_via_undo == (paper(run2), True)
# the CLI restores the same way (a new process: the association is read from disk)
r = subprocess.run([sys.executable, "-c", """
import sys
sys.path.insert(0, sys.argv[1])
from paperscriptor import config, cli
config.RUNS_DIR = sys.argv[2]
sys.exit(cli.main(["restore", sys.argv[3], sys.argv[4]]))
""", ROOT, config.RUNS_DIR, pid, str(v_a)], capture_output=True, text=True, timeout=120)
assert r.returncode == 0, r.stderr + r.stdout
assert paper(run) == before and active(run) == snap_a
# a source added after the version: kept, and said so (never silently)
evidence.open_store(run).import_table("late.csv", EXTRA_C, MAPPING, confirm=True)
d = workspace.restore(run, v_b)
assert "late.csv" in d["results_note"] and active(run, "late.csv")
# a version whose snapshot is gone: refused, nothing changed
state = workspace.load_state(run)
state["versions"][-1]["results"] = {evidence.open_store(run).source_id("results.csv"): "snap_000000000000"}
workspace.save_state(run, state)
broken = state["versions"][-1]["n"]
workspace.save_file(run, R, read(run, R) + "% later\n")
now, snap_now = paper(run), active(run)
assert "snap_000000000000" in fails(409, workspace.restore, run, broken)
assert paper(run) == now and active(run) == snap_now
# a version from before results were kept with versions: text only, and only when asked
state = workspace.load_state(run)
legacy = state["versions"][0]
legacy.pop("results", None)
workspace.save_state(run, state)
assert "text only" in fails(409, workspace.restore, run, legacy["n"])
assert paper(run) == now
workspace.restore(run, legacy["n"], text_only=True)
assert active(run) == snap_now                                                       # results left as they were
# restoring one part keeps the results
pid, run = project()
v_a = workspace.load_state(run)["version"]
prop = refresh.stage(run, "results.csv", NEW)
refresh.apply(run, prop["id"])
change = workspace.compare_versions(run, v_a)["changes"][0]
workspace.restore_part(run, v_a, change["key"], change["line"])
assert active(run) == prop["new_snapshot"]
# after reopening, the editor can still offer Undo while it is safe (and not once the files changed)
pid, run = project()
prop = refresh.stage(run, "results.csv", NEW)
assert refresh.undoable(run) is None
refresh.apply(run, prop["id"])
u = TestClient(server.app).get(f"/api/projects/{pid}/evidence/refresh").json()["undoable"]
assert u["id"] == prop["id"] and u["source"] == "results.csv" and u["n"] == 4, u
workspace.save_file(run, R, read(run, R) + "% edited after the refresh\n")
assert refresh.undoable(run) is None
# through the API: 409 with a clear message for a legacy version
pid, run = project()
state = workspace.load_state(run)
state["versions"][0].pop("results", None)
workspace.save_state(run, state)
c = TestClient(server.app)
res = c.post(f"/api/projects/{pid}/restore", json={"version": state["versions"][0]["n"]})
assert res.status_code == 409 and "text only" in res.json()["detail"], res.text
assert c.post(f"/api/projects/{pid}/restore", json={"version": state["versions"][0]["n"],
                                                    "text_only": True}).status_code == 200

# ---------------------------------------------------------------- 3. P0: interrupted apply and undo recover consistently
CHILD_CRASH = """
import os, sys
sys.path.insert(0, sys.argv[1])
from paperscriptor import config, evidence, journal, latex
from paperscriptor.verification import refresh
from paperscriptor.workspace import project as wsp
config.RUNS_DIR = sys.argv[2]
latex.engine = lambda: None
run, rid, action, point = sys.argv[3:7]
die = lambda: os._exit(3)
calls = [0]
real_write, real_activate, real_state, real_save = wsp._write, evidence.EvidenceStore.activate, wsp.save_state, refresh._save
if point in ("journal", "between_files"):
    nth = {"journal": 1, "between_files": 2}[point]
    def write(path, text):
        calls[0] += 1
        if calls[0] == nth:
            die()
        real_write(path, text)
    wsp._write = write
elif point == "rollback":
    real_put = journal._put
    def put(full, text):
        calls[0] += 1
        if calls[0] == 2:
            die()
        real_put(full, text)
    journal._put = put
elif point == "after_activate":
    def activate(self, *a, **k):
        real_activate(self, *a, **k)
        die()
    evidence.EvidenceStore.activate = activate
elif point == "after_version":
    def save_state(r, s):
        real_state(r, s)
        die()
    wsp.save_state = save_state
elif point == "after_status":
    def save(r, p):
        real_save(r, p)
        if p["status"] in ("applied", "undone"):
            die()
    refresh._save = save
elif point == "before_cleanup":
    journal.done = lambda r: die()
if point == "rollback":
    journal.recover(run)
else:
    (refresh.apply if action == "apply" else refresh.undo)(run, rid)
os._exit(0)
"""


def crash(run, rid, action, point):
    r = subprocess.run([sys.executable, "-c", CHILD_CRASH, ROOT, config.RUNS_DIR, run, rid, action, point],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 3, (point, r.returncode, r.stderr)


def snapshot(run, rid):
    return (paper(run), active(run), refresh.get(run, rid)["status"], versions(run), version_files(run))


for point in ("journal", "between_files", "after_activate", "after_version", "after_status", "before_cleanup"):
    # apply
    pid, run = project()
    prop = refresh.stage(run, "results.csv", NEW)
    expected = snapshot(run, prop["id"])
    crash(run, prop["id"], "apply", point)
    assert journal.pending(run), point
    c = TestClient(server.app)
    assert c.get(f"/api/projects/{pid}").status_code == 200       # opening the project recovers it first
    assert not journal.pending(run)
    assert snapshot(run, prop["id"]) == expected, point          # text, results, status and history agree
    assert "interrupted" in workspace.load_state(run)["messages"][-1]["text"]
    assert not journal.recover(run) and snapshot(run, prop["id"]) == expected   # a second recovery changes nothing
    refresh.apply(run, prop["id"])                                 # and the refresh can still be applied
    assert active(run) == prop["new_snapshot"]
    # undo
    expected = snapshot(run, prop["id"])
    crash(run, prop["id"], "undo", point)
    assert journal.recover(run), point
    assert snapshot(run, prop["id"]) == expected, point
    assert refresh.undo(run, prop["id"])["refresh"]["status"] == "undone"

# recovery itself is interrupted: it can resume
pid, run = project()
prop = refresh.stage(run, "results.csv", NEW)
expected = snapshot(run, prop["id"])
crash(run, prop["id"], "apply", "after_activate")
crash(run, prop["id"], "apply", "rollback")
assert journal.pending(run)
assert journal.recover(run) and snapshot(run, prop["id"]) == expected
# a damaged journal: kept for the author, the project stays usable, and nothing is guessed
pid, run = project()
os.makedirs(os.path.dirname(journal.path(run)), exist_ok=True)
open(journal.path(run), "w").write("{not json")
assert not journal.recover(run)
assert os.path.exists(journal.path(run) + ".damaged") and not journal.pending(run)
assert "couldn't be recovered" in workspace.load_state(run)["messages"][-1]["text"]
# an exception (not a crash) during apply is rolled back at once
pid, run = project()
prop = refresh.stage(run, "results.csv", NEW)
expected = snapshot(run, prop["id"])
real_activate = evidence.EvidenceStore.activate
evidence.EvidenceStore.activate = lambda self, *a, **k: (_ for _ in ()).throw(OSError("disk full"))
try:
    refresh.apply(run, prop["id"])
    raise AssertionError("no error")
except OSError:
    pass
evidence.EvidenceStore.activate = real_activate
assert not journal.pending(run) and snapshot(run, prop["id"]) == expected
# a reader during a live apply never rolls it back
pid, run = project()
prop = refresh.stage(run, "results.csv", NEW)
inside, release = threading.Event(), threading.Event()


def slow_activate(self, *a, **k):
    inside.set()
    release.wait(10)
    return real_activate(self, *a, **k)


evidence.EvidenceStore.activate = slow_activate
t = threading.Thread(target=refresh.apply, args=(run, prop["id"]))
t.start()
assert inside.wait(10) and journal.pending(run)
got = {}
reader = threading.Thread(target=lambda: got.update(recovered=journal.recover(run)))
reader.start()
reader.join(0.3)
release.set()
t.join(30)
reader.join(30)
evidence.EvidenceStore.activate = real_activate
assert got["recovered"] is False and active(run) == prop["new_snapshot"]
assert refresh.get(run, prop["id"])["status"] == "applied"

print("ALL TRANSACTION TESTS PASSED")
