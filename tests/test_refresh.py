"""M4: refreshing results. A rerun's file is staged, every affected statement is listed with exact replacements
where they are safe, and nothing changes until the author applies; text and results change together, as one
version, and undo restores both. Uses tests/fixtures/evidence_demo. Offline.
Run: python tests/test_refresh.py"""
import io
import json
import os
import shutil
import sys
import tempfile
import uuid
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from paperscriptor import cli, config, evidence, latex, server, workspace  # noqa: E402
from paperscriptor.verification import refresh  # noqa: E402
from paperscriptor.verification import report as vreport  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

config.RUNS_DIR = tempfile.mkdtemp()
latex.engine = lambda: None   # no LaTeX engine until section 10 (never the real one on this computer)
FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "evidence_demo")
MAPPING = json.load(open(os.path.join(FIX, "mapping.json"), encoding="utf-8"))
R = "sections/results.tex"
_n = [0]


def fixture(name):
    return open(os.path.join(FIX, name), "rb").read()


OLD, NEW = fixture("results.csv"), fixture("results_refreshed.csv")


def project(edits=None, results=True):
    _n[0] += 1
    pid = f"20990101-{_n[0]:06d}-{uuid.uuid4().hex[:8]}"
    run = os.path.join(config.RUNS_DIR, pid)
    shutil.copytree(os.path.join(FIX, "paper"), os.path.join(run, "paper"))
    for path, pairs in (edits or {}).items():
        full = os.path.join(run, "paper", *path.split("/"))
        text = open(full, encoding="utf-8").read()
        for old, new in pairs:
            assert text.count(old) == 1, (path, old)
            text = text.replace(old, new)
        open(full, "w", encoding="utf-8", newline="").write(text)
    os.makedirs(os.path.join(run, "workspace"), exist_ok=True)
    workspace.load_state(run, "main.tex")
    if results:
        evidence.open_store(run).import_table("results.csv", OLD, MAPPING, confirm=True)
    return pid, run


def read(run, rel):
    return open(os.path.join(run, "paper", *rel.split("/")), encoding="utf-8").read()


def paper(run):
    return {rel: read(run, rel) for rel in ("main.tex", R)}


def active(run):
    return evidence.open_store(run).get_source("results.csv")["active_snapshot_id"]


def raises(code, fn, *args, **kw):
    try:
        fn(*args, **kw)
    except refresh.RefreshError as e:
        assert e.code == code, (e.code, str(e))
        return str(e)
    raise AssertionError(f"{fn.__name__} didn't fail")


# ---------------------------------------------------------------- 1. staging changes nothing and lists everything
pid, run = project()
before, snap0 = paper(run), active(run)
prop = refresh.stage(run, "results.csv", NEW)
assert prop["status"] == "open" and paper(run) == before and active(run) == snap0       # nothing written or activated
assert prop["new_snapshot"] != snap0 and evidence.open_store(run).snapshot(prop["new_snapshot"])
assert prop["diff"]["changed"] == 1 and prop["diff"]["unchanged"] == 6
assert prop["diff"]["entries"][0]["old"] == ["0.820"] and prop["diff"]["entries"][0]["new"] == ["0.760"]
patches = [i for i in prop["items"] if i["kind"] == "patch"]
assert [(i["anchor"]["path"], i["anchor"]["line"]) for i in patches] == [("main.tex", 8), (R, 4), (R, 12), (R, 19)]
assert all(i["patch"]["old"] == "0.820" and i["patch"]["new"] == "0.760" for i in patches)      # all four test F1
conclusion = [i for i in prop["items"] if i["kind"] == "conclusion"]
assert len(conclusion) == 1 and conclusion[0]["anchor"]["text"] == "outperforms" and conclusion[0]["patch"] is None
assert conclusion[0]["related"] == [patches[1]["id"]]                       # the value in the same sentence
assert not any("0.870" in i["anchor"]["text"] for i in prop["items"])      # validation F1 untouched
assert [p["anchor"]["text"] for p in prop["possible"]] == ["0.82"]         # "F1 was 0.82.": not linked, listed
assert prop["figures"] == []
assert refresh.get(run, prop["id"])["items"] == prop["items"]              # kept on disk: survives a restart
# the same file again: nothing changed
same = refresh.stage(run, "results.csv", OLD)
assert same["status"] == "unchanged" and not same["items"]
raises(404, refresh.stage, run, "other.csv", NEW)
raises(404, refresh.get, run, "r_0000000000")
raises(404, refresh.get, run, "../x")
_, bare = project(results=False)
raises(404, refresh.stage, bare, "results.csv", NEW)
assert not os.path.exists(os.path.join(bare, "evidence"))

# ---------------------------------------------------------------- 2. partial acceptance, then undo
ids = [patches[0]["id"], patches[1]["id"]]
out = refresh.apply(run, prop["id"], accept=ids)
after = paper(run)
assert out["compile"]["checked"] is False and "No LaTeX engine" in out["compile"]["note"]   # skipped, with a note
assert "test F1 of 0.760, compared" in after["main.tex"]
assert "with a test F1 of 0.760 against 0.780" in after[R]
assert "Fusion reaches 0.820.}" in after[R] and "Fusion & 0.820" in after[R]      # rejected: left as they were
assert "fusion reaches an F1 of 0.870" in after[R] and "F1 was 0.82." in after[R]
assert active(run) == prop["new_snapshot"]
state = workspace.load_state(run)
v = state["versions"][-1]
assert v["n"] == out["version"] and v["evidence"]["to"] == prop["new_snapshot"] and v["evidence"]["from"] == snap0
assert "2 numbers updated" in state["messages"][-1]["text"]
rep = vreport.latest_report(run)
bad = [c for c in rep["claims"] if c["status"] == "contradicted"]
assert {(c["anchor"]["line"], c["anchor"]["text"]) for c in bad if c["type"] == "value"} == {(12, "0.820"), (19, "0.820")}
assert any(c["type"] == "comparison" for c in bad)                          # rejected stale statements stay flagged
assert rep["freshness"] == "current"
assert "can't be applied again" in raises(409, refresh.apply, run, prop["id"])   # reapplying never duplicates
raises(409, refresh.cancel, run, prop["id"])
undone = refresh.undo(run, prop["id"])
assert paper(run) == before and active(run) == snap0 and undone["refresh"]["status"] == "undone"
assert workspace.load_state(run)["versions"][-1]["evidence"]["to"] == snap0
assert not [c for c in vreport.latest_report(run)["claims"] if c["status"] == "contradicted"]
raises(409, refresh.undo, run, prop["id"])

# ---------------------------------------------------------------- 3. accept all; undo refused after a later edit
pid, run = project()
prop = refresh.stage(run, "results.csv", NEW)
refresh.apply(run, prop["id"])
text = read(run, R)
assert text.count("0.760") == 3 and "0.820" not in text and "0.870" in text and "F1 was 0.82." in text
assert "0.760" in read(run, "main.tex")
workspace.save_file(run, R, text + "\n% a later edit\n")
assert "changed since the refresh" in raises(409, refresh.undo, run, prop["id"])

# ---------------------------------------------------------------- 4. the paper or the results changed meanwhile
pid, run = project()
prop = refresh.stage(run, "results.csv", NEW)
workspace.save_file(run, R, read(run, R).replace("F1 was 0.82.", "F1 was 0.82 overall."))
edited = paper(run)
assert "paper changed" in raises(409, refresh.apply, run, prop["id"])
assert paper(run) == edited and active(run) != prop["new_snapshot"]       # nothing written, nothing activated
# deleted text: the sentence with a proposed replacement is gone
pid, run = project()
prop = refresh.stage(run, "results.csv", NEW)
workspace.save_file(run, R, read(run, R).replace("Fusion has a test recall of 0.910. ", ""))
raises(409, refresh.apply, run, prop["id"])
# another refresh was applied first
pid, run = project()
first = refresh.stage(run, "results.csv", NEW)
second = refresh.stage(run, "results.csv", NEW.replace(b"0.760", b"0.700"))
refresh.apply(run, second["id"])
assert "results changed" in raises(409, refresh.apply, run, first["id"])
# cancelled: nothing changes, and it can't be applied later
pid, run = project()
before = paper(run)
prop = refresh.stage(run, "results.csv", NEW)
assert refresh.cancel(run, prop["id"])["status"] == "cancelled"
raises(409, refresh.apply, run, prop["id"])
assert paper(run) == before and active(run) == evidence.open_store(run).get_source("results.csv")["active_snapshot_id"]
raises(400, refresh.apply, run, refresh.stage(run, "results.csv", NEW)["id"], accept=["i99"])

# ---------------------------------------------------------------- 5. an interrupted apply is rolled back
pid, run = project()
before, snap0 = paper(run), active(run)
prop = refresh.stage(run, "results.csv", NEW)
real_activate = evidence.EvidenceStore.activate


def crash(self, ref, snapshot_id):
    raise OSError("power cut")


evidence.EvidenceStore.activate = crash
try:
    refresh.apply(run, prop["id"])
    raise AssertionError("no crash")
except OSError:
    pass
evidence.EvidenceStore.activate = real_activate
assert paper(run) != before                                    # the files were half written ...
assert refresh.recover(run) and paper(run) == before and active(run) == snap0   # ... and are put back
assert "interrupted" in workspace.load_state(run)["messages"][-1]["text"]
assert not refresh.recover(run)
assert refresh.get(run, prop["id"])["status"] == "open"
refresh.apply(run, prop["id"])                                 # and the refresh can still be applied
assert active(run) == prop["new_snapshot"]

# ---------------------------------------------------------------- 6. differences: patched, or flagged when reversed
DIFF = ("Fusion has a test recall of 0.910.",
        "Fusion has a test recall of 0.910. Fusion outperforms the baseline in test F1 by 4 percentage points.")
pid, run = project({R: [DIFF]})
prop = refresh.stage(run, "results.csv", NEW)                  # 0.820 -> 0.760: fusion now trails by 2 points
rev = [i for i in prop["items"] if i["type"] == "difference"]
assert len(rev) == 1 and rev[0]["kind"] == "reversed" and rev[0]["patch"] is None, rev
assert "other way" in rev[0]["why"]
pid, run = project({R: [DIFF]})
prop = refresh.stage(run, "results.csv", NEW.replace(b"0.760", b"0.800"))   # still ahead, by 2 points
d = [i for i in prop["items"] if i["type"] == "difference"]
assert len(d) == 1 and d[0]["kind"] == "patch" and (d[0]["patch"]["old"], d[0]["patch"]["new"]) == ("4 percentage points", "2 percentage points"), d
assert not [i for i in prop["items"] if i["kind"] == "conclusion"]          # "outperforms" still holds
refresh.apply(run, prop["id"])
assert "by 2 percentage points" in read(run, R)
# a replacement may change digits only, never the words, units or LaTeX around them
assert refresh._only_number_changes({"old": "82.0\\%", "new": "76.0\\%"})
assert not refresh._only_number_changes({"old": "4 percentage points", "new": "2"})

# ---------------------------------------------------------------- 7. figures that may show old results
FIG = ("\\end{table}", "\\end{table}\n\\begin{figure}\n\\includegraphics[width=\\linewidth]{plots/f1.png}\n"
       "\\caption{Test F1 of each model.}\n\\end{figure}\n\\begin{figure}\n\\includegraphics{plots/arch.png}\n"
       "\\caption{The architecture.}\n\\end{figure}")
pid, run = project({R: [FIG]})
prop = refresh.stage(run, "results.csv", NEW)
assert [(f["path"], f["images"], f["names"]) for f in prop["figures"]] == [(R, ["plots/f1.png"], ["f1"])], prop["figures"]

# ---------------------------------------------------------------- 8. the API
c = TestClient(server.app)
pid, run = project()
base = f"/api/projects/{pid}/evidence/refresh"
r = c.post(base, files={"file": ("results_rerun.csv", NEW)}, data={"source": "results.csv"})
assert r.status_code == 200 and r.json()["status"] == "open", r.text
d = r.json()
assert "before" not in d and len([i for i in d["items"] if i["patch"]]) == 4
assert c.get(f"{base}/{d['id']}").json()["items"] == d["items"]
assert c.post(base, files={"file": ("nope.csv", NEW)}).status_code == 404
assert c.get(f"{base}/r_0000000000").status_code == 404
a = c.post(f"{base}/{d['id']}/apply", json={"accept": [d["items"][0]["id"]]})
assert a.status_code == 200 and a.json()["refresh"]["applied"] == [d["items"][0]["id"]], a.text
assert a.json()["report"]["summary"]["contradicted"] >= 3
assert c.post(f"{base}/{d['id']}/apply", json={}).status_code == 409
assert c.post(f"{base}/{d['id']}/cancel").status_code == 409
u = c.post(f"{base}/{d['id']}/undo")
assert u.status_code == 200 and u.json()["refresh"]["status"] == "undone"
assert "0.820, compared" in read(run, "main.tex")
d2 = c.post(base, files={"file": ("results.csv", NEW)}).json()
assert c.post(f"{base}/{d2['id']}/cancel").json()["status"] == "cancelled"
assert c.post(f"/api/projects/{pid}/evidence/refresh/{d2['id']}/apply", json={}).status_code == 409

# ---------------------------------------------------------------- 9. the CLI


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue() + err.getvalue()


pid, run = project()
rerun = os.path.join(config.RUNS_DIR, "rerun.csv")
open(rerun, "wb").write(NEW)
code, out = run_cli("evidence", pid, "refresh", rerun, "--name", "results.csv")
assert code == 0 and "1 changed, 6 unchanged" in out and "fusion" in out and "0.820 -> 0.760" in out, out
assert out.count("0.820 -> 0.760") == 5 and "Rewrite or check these yourself (1)" in out and "Nothing has changed" in out
rid = out.split("apply ")[-1].split()[0]
assert rid.startswith("r_") and "0.820, compared" in read(run, "main.tex")
code, out = run_cli("evidence", pid, "refresh", rerun, "--name", "results.csv", "--json")
assert code == 0 and json.loads(out)["status"] == "open"
code, out = run_cli("evidence", pid, "apply", rid, "--accept", "i1")
assert code == 0 and "Updated 1 number" in out and f"undo {rid}" in out, out
assert "0.760, compared" in read(run, "main.tex")
code, out = run_cli("evidence", pid, "apply", rid)
assert code == 2 and "can't be applied again" in out, out
code, out = run_cli("evidence", pid, "undo", rid)
assert code == 0 and "back as they were" in out and "0.820, compared" in read(run, "main.tex"), out
code, out = run_cli("evidence", pid, "refresh", os.path.join(FIX, "results.csv"))
assert code == 0 and "same results" in out, out
code, out = run_cli("evidence", pid, "refresh", rerun)               # rerun.csv isn't a kept source
assert code == 2 and "isn't one of this project's results files" in out, out
code, out = run_cli("evidence", pid, "apply")
assert code == 2 and "refresh id" in out
code, out = run_cli("evidence", pid, "cancel", "r_0000000000")
assert code == 2 and "Unknown refresh" in out

# ---------------------------------------------------------------- 10. compile check before writing
calls: list = []
MODE: dict = {}


def fake_compile(paper_dir, main="main.tex", timeout=600, search_dirs=()):
    """A fake LaTeX: one error that is always there; with MODE["bad"] a new error once 0.760 is in the text;
    with MODE["nopdf"] no PDF then; with MODE["edit"] the author saves a file while the copy compiles."""
    calls.append(paper_dir)
    text = "".join(open(os.path.join(r, f), encoding="utf-8").read()
                   for r, _, fs in os.walk(paper_dir) for f in fs if f.endswith(".tex"))
    if MODE.get("edit") and os.sep + "staged" + os.sep in paper_dir:
        full = os.path.join(MODE["edit"], "paper", *R.split("/"))
        open(full, "a", encoding="utf-8").write("\n% a save during the compile\n")
    errors = [{"file": "main.tex", "line": 2, "message": "Overfull \\hbox (near: abstract)"}]
    if MODE.get("bad") and "0.760" in text:
        errors.append({"file": R, "line": 4, "message": "Missing $ inserted (near: 0.760)"})
    made = not (MODE.get("nopdf") and "0.760" in text)
    pdf = os.path.join(paper_dir, "main.pdf")
    if made:
        open(pdf, "wb").write(b"%PDF-1.4 fake")
    return {"ok": made and not errors, "pdf": pdf if made else None, "engine": "pdflatex", "errors": errors,
            "seconds": 0.1, "message": "" if made else "Fatal error occurred, no output PDF file produced!"}


def failure(fn, *args, **kw):
    try:
        fn(*args, **kw)
    except refresh.RefreshError as e:
        return e
    raise AssertionError(f"{fn.__name__} didn't fail")


latex.engine = lambda: "pdflatex"
latex.compile_project = fake_compile
build_dir = lambda run: os.path.join(run, "build") + os.sep  # noqa: E731

# no new errors: the text is compiled in a copy under run/build, never in the project; the old error isn't new
pid, run = project()
prop = refresh.stage(run, "results.csv", NEW)
calls.clear()
out = refresh.apply(run, prop["id"])
assert out["compile"]["checked"] and out["compile"]["new_errors"] == [], out["compile"]
assert out["compile"]["note"] == "Compiled with pdflatex: no new LaTeX errors."
assert len(calls) == 2 and all(p.startswith(build_dir(run)) for p in calls)   # the current text, then the new one
assert not os.path.exists(os.path.join(run, "paper", "main.pdf")) and "0.760, compared" in read(run, "main.tex")
assert refresh.get(run, prop["id"])["compile"]["checked"]
# a compile of the current text is the baseline: only the new text is compiled
pid, run = project()
workspace.compile_run(run)
prop = refresh.stage(run, "results.csv", NEW)
calls.clear()
assert refresh.apply(run, prop["id"])["compile"]["new_errors"] == [] and len(calls) == 1
# no replacement accepted: no text changes, nothing to compile
pid, run = project()
prop = refresh.stage(run, "results.csv", NEW)
calls.clear()
out = refresh.apply(run, prop["id"], accept=[])
assert out["compile"] is None and calls == [] and active(run) == prop["new_snapshot"]

# compilation regression: refused with the new error, nothing written; then written on request
MODE.update(bad=True)
pid, run = project()
before, snap0 = paper(run), active(run)
prop = refresh.stage(run, "results.csv", NEW)
e = failure(refresh.apply, run, prop["id"])
assert e.code == 422 and "adds 1 LaTeX error." in str(e) and "Nothing was written" in str(e), str(e)
assert [x["message"] for x in e.details["compile"]["new_errors"]] == ["Missing $ inserted (near: 0.760)"]
assert e.details["compile"]["new_errors"][0]["file"] == R and not e.details["compile"]["pdf_lost"]
assert paper(run) == before and active(run) == snap0 and refresh.get(run, prop["id"])["status"] == "open"
assert not os.path.exists(os.path.join(run, "evidence", "refresh", "journal.json"))
out = refresh.apply(run, prop["id"], allow_new_errors=True)
assert out["refresh"]["status"] == "applied" and len(out["compile"]["new_errors"]) == 1
assert "0.760, compared" in read(run, "main.tex") and active(run) == prop["new_snapshot"]
MODE.clear()

# the PDF is no longer produced: refused too
MODE.update(nopdf=True)
pid, run = project()
prop = refresh.stage(run, "results.csv", NEW)
e = failure(refresh.apply, run, prop["id"])
assert e.code == 422 and e.details["compile"]["pdf_lost"] and "no PDF is produced" in str(e), str(e)
assert e.details["compile"]["new_errors"][0]["message"].startswith("Fatal error")
MODE.clear()

# the author saved a file while the copy compiled: refused, their text kept, results unchanged
pid, run = project()
MODE.update(edit=run)
before, snap0 = paper(run), active(run)
prop = refresh.stage(run, "results.csv", NEW)
assert "changed since" in raises(409, refresh.apply, run, prop["id"])
assert read(run, R).endswith("% a save during the compile\n") and "0.820, compared" in read(run, "main.tex")
assert active(run) == snap0 and refresh.get(run, prop["id"])["status"] == "open"
MODE.clear()

# the API: 422 with the errors, then allow_new_errors
MODE.update(bad=True)
pid, run = project()
base = f"/api/projects/{pid}/evidence/refresh"
d = c.post(base, files={"file": ("results.csv", NEW)}).json()
r = c.post(f"{base}/{d['id']}/apply", json={})
assert r.status_code == 422 and r.json()["detail"]["compile"]["new_errors"][0]["line"] == 4, r.text
assert "Nothing was written" in r.json()["detail"]["message"]
r = c.post(f"{base}/{d['id']}/apply", json={"allow_new_errors": True})
assert r.status_code == 200 and r.json()["compile"]["new_errors"], r.text

# the CLI: the new error is printed; --allow-errors writes anyway
pid, run = project()
code, out = run_cli("evidence", pid, "refresh", rerun, "--name", "results.csv")
rid = out.split("apply ")[-1].split()[0]
code, out = run_cli("evidence", pid, "apply", rid)
assert code == 2 and f"new LaTeX error: {R}:4: Missing $" in out and "--allow-errors" in out, out
assert "0.820, compared" in read(run, "main.tex")
code, out = run_cli("evidence", pid, "apply", rid, "--allow-errors")
assert code == 0 and "adds 1 LaTeX error" in out and "Updated 4 numbers" in out, out
MODE.clear()

print("ALL REFRESH TESTS PASSED")
