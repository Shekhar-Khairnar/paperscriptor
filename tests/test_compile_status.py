"""Audit fix (P1): a compile check tells a valid PDF from a failed or inconclusive build. A fake compiler plays each
case of the table (no real LaTeX). Uses tests/fixtures/evidence_demo. Offline.
Run: python tests/test_compile_status.py"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from fastapi.testclient import TestClient  # noqa: E402

from paperscriptor import config, evidence, latex, server, workspace  # noqa: E402
sys.path.insert(0, HERE)
import compile_fake  # noqa: E402
from paperscriptor.verification import refresh  # noqa: E402
from paperscriptor.workspace import build as wbuild  # noqa: E402

config.RUNS_DIR = tempfile.mkdtemp()
REAL_COMPILE = latex.compile_project
FIX = os.path.join(HERE, "fixtures", "evidence_demo")
MAPPING = json.load(open(os.path.join(FIX, "mapping.json"), encoding="utf-8"))
OLD = open(os.path.join(FIX, "results.csv"), "rb").read()
NEW = open(os.path.join(FIX, "results_refreshed.csv"), "rb").read()


def project():
    pid = f"20990103-{uuid.uuid4().int % 1000000:06d}-{uuid.uuid4().hex[:8]}"
    run = os.path.join(config.RUNS_DIR, pid)
    shutil.copytree(os.path.join(FIX, "paper"), os.path.join(run, "paper"))
    os.makedirs(os.path.join(run, "workspace"), exist_ok=True)
    workspace.load_state(run, "main.tex")
    evidence.open_store(run).import_table("results.csv", OLD, MAPPING, confirm=True)
    return pid, run


fake = compile_fake.install


latex.engine = lambda: "pdflatex"
CHANGE = {"sections/results.tex": "% new text\n"}
CASES = [  # before, candidate, outcome, blocks the apply
    ("pdf", "pdf", "passed", False),
    ("pdf", "nopdf", "regressed", True),
    ("nopdf", "nopdf", "failed", True),
    ("nopdf", "pdf+err", "improved", False),
    ("pdf", "new-err", "regressed", True),
    ("pdf", "timeout", "regressed", True),
    ("nopdf", "crash", "failed", True),
]
for before, after, outcome, blocking in CASES:
    pid, run = project()
    fake(before, after)
    check = wbuild.compile_check(run, CHANGE)
    assert check["outcome"] == outcome and check["blocking"] is blocking, (before, after, check)
    assert check["checked"] is True
    if outcome != "passed":
        assert "no new LaTeX errors" not in check["note"], (before, after, check["note"])
    if after in ("nopdf", "timeout", "crash"):   # the engine's own message is kept when no error was parsed
        assert check["problem"] and check["problem"] in check["note"], check
    if outcome == "improved":
        assert "1 LaTeX error" in check["note"], check["note"]
    if after == "new-err":
        assert [e["line"] for e in check["new_errors"]] == [9]
# no engine: skipped, said plainly, nothing blocked
latex.engine = lambda: None
check = wbuild.compile_check(project()[1], CHANGE)
assert check["outcome"] == "skipped" and not check["blocking"] and not check["checked"] and "No LaTeX engine" in check["note"]
latex.engine = lambda: "pdflatex"

# a refresh whose new text can't be built: refused (422) unless the author accepts it; never a green note
pid, run = project()
fake("nopdf", "nopdf")
prop = refresh.stage(run, "results.csv", NEW)
c = TestClient(server.app)
r = c.post(f"/api/projects/{pid}/evidence/refresh/{prop['id']}/apply", json={})
assert r.status_code == 422 and r.json()["detail"]["compile"]["outcome"] == "failed", r.text
assert "inconclusive" in r.json()["detail"]["message"] and "format file" in r.json()["detail"]["message"]
r = c.post(f"/api/projects/{pid}/evidence/refresh/{prop['id']}/apply", json={"allow_new_errors": True})
assert r.status_code == 200 and r.json()["compile"]["outcome"] == "failed", r.text
assert "no new LaTeX errors" not in r.json()["compile"]["note"]
# the CLI says the same and fails without --allow-errors
pid, run = project()
prop = refresh.stage(run, "results.csv", NEW)
out = subprocess.run([sys.executable, "-c", f"""
import sys
sys.path.insert(0, {os.path.dirname(HERE)!r})
sys.path.insert(0, {HERE!r})
from paperscriptor import config, latex, cli
config.RUNS_DIR = {config.RUNS_DIR!r}
latex.engine = lambda: "pdflatex"
import compile_fake
compile_fake.install("nopdf", "nopdf")
sys.exit(cli.main(["evidence", {pid!r}, "apply", {prop['id']!r}]))
"""], capture_output=True, text=True, timeout=120)
assert out.returncode != 0 and "inconclusive" in out.stderr and "--allow-errors" in out.stderr, out.stderr

# the base build is reused only when it compiled exactly the current files
pid, run = project()
calls = []
fake("pdf", "pdf")
real = latex.compile_project
latex.compile_project = lambda d, *a, **k: calls.append(d) or real(d, *a, **k)
workspace.compile_run(run)                    # the project's own build of the current text
calls.clear()
wbuild.compile_check(run, CHANGE)
assert not any("staged-before" in p.replace("\\", "/") for p in calls), calls     # reused
state = workspace.load_state(run)
open(os.path.join(run, "paper", "references.bib"), "a", encoding="utf-8").write("% changed outside the app\n")
calls.clear()
wbuild.compile_check(run, CHANGE)
assert any("staged-before" in p.replace("\\", "/") for p in calls), calls          # the files differ: built again
latex.compile_project = real

# a build that finishes after the text changed is recorded for the text it compiled, not the newer one
pid, run = project()
v0 = workspace.load_state(run)["version"]


def slow_compile(paper_dir, main="main.tex", timeout=600, search_dirs=()):
    workspace.save_file(run, "sections/results.tex", "% edited during the compile\n")
    open(os.path.join(paper_dir, "main.pdf"), "wb").write(b"%PDF-1.4 fake")
    return {"ok": True, "pdf": os.path.join(paper_dir, "main.pdf"), "engine": "pdflatex", "errors": [],
            "seconds": 1, "message": "", "status": "ok"}


latex.compile_project = slow_compile
d = workspace.compile_run(run)
assert d["compile"]["version"] == v0 and d["version"] == v0 + 1, (d["compile"]["version"], d["version"])
assert d["pdf_version"] == v0                          # the PDF on screen says which version it shows

# a real timeout never reports an old PDF as new
latex.compile_project = REAL_COMPILE
paper_dir = tempfile.mkdtemp()
open(os.path.join(paper_dir, "main.tex"), "w").write("\\documentclass{article}\\begin{document}x\\end{document}")
open(os.path.join(paper_dir, "main.pdf"), "wb").write(b"%PDF old")
real_run = subprocess.run
latex.engine = lambda: "pdflatex"
latex.subprocess.run = lambda *a, **k: (_ for _ in ()).throw(subprocess.TimeoutExpired("pdflatex", 1))
res = latex.compile_project(paper_dir, "main.tex")
latex.subprocess.run = real_run
assert res["pdf"] is None and res["status"] == "timeout" and not res["ok"], res
# an empty PDF is not a PDF
os.remove(os.path.join(paper_dir, "main.pdf"))
latex.subprocess.run = lambda *a, **k: (open(os.path.join(paper_dir, "main.pdf"), "wb").close(),
                                        subprocess.CompletedProcess(a, 0, "", ""))[1]
res = latex.compile_project(paper_dir, "main.tex")
latex.subprocess.run = real_run
assert res["pdf"] is None and res["status"] == "no_pdf", res

print("ALL COMPILE STATUS TESTS PASSED")
