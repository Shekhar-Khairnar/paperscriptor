"""M3: long results checks run as background jobs. A job finishes and saves; a stopped job saves nothing; a newer
check supersedes an older one; a paper changed during the check isn't saved as the latest report; the API answers
202 for long papers and 404 for unknown jobs. Uses tests/fixtures/evidence_demo. Offline.
Run: python tests/test_scan_jobs.py"""
import os
import shutil
import sys
import tempfile
import threading
import time
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from paperscriptor import config, server, workspace  # noqa: E402
from paperscriptor.verification import jobs as vjobs  # noqa: E402
from paperscriptor.verification import report as vreport  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

config.RUNS_DIR = tempfile.mkdtemp()
FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "evidence_demo")
_n = [0]


def project() -> tuple[str, str]:
    _n[0] += 1
    pid = f"20990101-{_n[0]:06d}-{uuid.uuid4().hex[:8]}"
    run = os.path.join(config.RUNS_DIR, pid)
    shutil.copytree(os.path.join(FIX, "paper"), os.path.join(run, "paper"))
    os.makedirs(os.path.join(run, "workspace"), exist_ok=True)
    workspace.load_state(run, "main.tex")
    return pid, run


def wait(job, seconds=20.0):
    end = time.time() + seconds
    while job.finished is None:
        assert time.time() < end, f"job still {job.status} in {job.phase}"
        time.sleep(0.02)
    return job


def gated(gate: threading.Event, entered: threading.Event | None = None):
    """A check that waits for the test between two phases (where a real check could be stopped)."""
    def work(run, cancelled=None, save=True, progress=None):
        progress("waiting for the test")
        if entered:
            entered.set()
        assert gate.wait(10)
        return vreport.verify_project(run, cancelled=cancelled, save=save, progress=progress)
    return work


# ---------------------------------------------------------------- 1. a job runs to the end and saves its report
pid, run = project()
job = wait(vjobs.start(run))
assert job.status == "done" and job.saved and not job.superseded, job.view()
assert job.result and job.result["claims"]
saved = vreport.latest_report(run)
assert saved and saved["freshness"] == "current" and saved["revision"] == job.result["revision"]
assert vjobs.get(job.id) is job and job.view()["phase"] == "done"

# ---------------------------------------------------------------- 2. a stopped job saves nothing
pid2, run2 = project()
gate, entered = threading.Event(), threading.Event()
job = vjobs.start(run2, work=gated(gate, entered))
assert entered.wait(10) and job.status == "running" and job.phase == "waiting for the test"
assert vjobs.cancel(job.id) is job and job.reason == "stopped"
gate.set()
wait(job)
assert job.status == "cancelled" and not job.saved and job.result is None, job.view()
assert vreport.latest_report(run2) is None
assert vjobs.cancel("unknown") is None and vjobs.get("unknown") is None

# ---------------------------------------------------------------- 3. a newer check supersedes the older one
gate_a, entered_a = threading.Event(), threading.Event()
a = vjobs.start(run2, work=gated(gate_a, entered_a))
assert entered_a.wait(10)
b = vjobs.start(run2)
assert a.cancel_requested and a.reason == "superseded"
wait(b)
gate_a.set()
wait(a)
assert a.status == "cancelled" and not a.saved and b.status == "done" and b.saved
assert vreport.latest_report(run2)["revision"] == b.result["revision"]
# a check run in the request also supersedes a background one
gate_c, entered_c = threading.Event(), threading.Event()
c = vjobs.start(run2, work=gated(gate_c, entered_c))
assert entered_c.wait(10)
vjobs.cancel_run(run2)
gate_c.set()
assert wait(c).status == "cancelled" and c.reason == "superseded"


# ---------------------------------------------------------------- 4. the paper changed while the check ran
def edit_during(run, cancelled=None, save=True, progress=None):
    rep = vreport.verify_project(run, cancelled=cancelled, save=save, progress=progress)
    with open(os.path.join(run, "paper", "main.tex"), "a", encoding="utf-8") as f:
        f.write("\n% edited while the check ran\n")
    return rep


pid3, run3 = project()
job = wait(vjobs.start(run3, work=edit_during))
assert job.status == "done" and job.superseded and not job.saved and job.result, job.view()
assert vreport.latest_report(run3) is None          # the result describes text that no longer exists


# ---------------------------------------------------------------- 5. an error is reported, not lost
def broken(run, cancelled=None, save=True, progress=None):
    raise ValueError("the results file can't be read")


job = wait(vjobs.start(run3, work=broken))
assert job.status == "error" and "can't be read" in job.error

# ---------------------------------------------------------------- 6. finished jobs are pruned
old_keep = vjobs.KEEP_SECONDS
vjobs.KEEP_SECONDS = 0
time.sleep(0.01)
fresh = wait(vjobs.start(run3))
assert vjobs.get(job.id) is None and vjobs.get(fresh.id) is fresh
vjobs.KEEP_SECONDS = old_keep

# ---------------------------------------------------------------- 7. the API
client = TestClient(server.app)
pid4, run4 = project()
r = client.post(f"/api/projects/{pid4}/evidence/scan", json={})
assert r.status_code == 200 and "job" not in r.json() and r.json()["claims"]   # a short paper: in the request
old_chars = vjobs.BACKGROUND_CHARS
vjobs.BACKGROUND_CHARS = 100                                                     # now the fixture is "long"
r = client.post(f"/api/projects/{pid4}/evidence/scan", json={})
assert r.status_code == 202 and r.json()["job"]["status"] == "running", r.json()
jid = r.json()["job"]["id"]
for _ in range(500):
    d = client.get(f"/api/projects/{pid4}/evidence/scan/{jid}").json()
    if d["job"]["status"] != "running":
        break
    time.sleep(0.02)
assert d["job"]["status"] == "done" and d["claims"] and d["report"]["freshness"] == "current", d["job"]
assert d["superseded"] is False and "saved" in d
vjobs.BACKGROUND_CHARS = old_chars
r = client.post(f"/api/projects/{pid4}/evidence/scan", json={"background": False})
assert r.status_code == 200 and "job" not in r.json()
r = client.post(f"/api/projects/{pid4}/evidence/scan", json={"background": True, "expected_revision": "older"})
assert r.status_code == 202
jid = r.json()["job"]["id"]
wait(vjobs.get(jid))
d = client.get(f"/api/projects/{pid4}/evidence/scan/{jid}").json()
assert d["superseded"] is True                       # computed for other text than the page expected
assert client.get(f"/api/projects/{pid4}/evidence/scan/nosuchjob").status_code == 404
assert client.get(f"/api/projects/{pid}/evidence/scan/{jid}").status_code == 404   # another project's job
assert client.post(f"/api/projects/{pid4}/evidence/scan/nosuchjob/cancel").status_code == 404
# stopping through the API
gate_d, entered_d = threading.Event(), threading.Event()
j = vjobs.start(run4, work=gated(gate_d, entered_d))
assert entered_d.wait(10)
r = client.post(f"/api/projects/{pid4}/evidence/scan/{j.id}/cancel")
assert r.status_code == 200 and r.json()["job"]["reason"] == "stopped"
gate_d.set()
wait(j)
d = client.get(f"/api/projects/{pid4}/evidence/scan/{j.id}").json()
assert d["job"]["status"] == "cancelled" and "claims" not in d

print("ALL SCAN JOB TESTS PASSED")
