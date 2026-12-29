"""M2 verification: claims in a LaTeX manuscript checked against the evidence by context (model, dataset, split,
metric), never by matching digits alone. Uses tests/fixtures/evidence_demo. Offline.
Run: python tests/test_verification.py"""
import io
import json
import os
import shutil
import sys
import tempfile
import uuid
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from paperscriptor import cli, config, evidence, workspace  # noqa: E402
from paperscriptor.verification import report as vreport  # noqa: E402
from paperscriptor.verification.extract import blank_latex, scan_project, scan_text  # noqa: E402
from paperscriptor.verification.numerical import Evidence, check_scan  # noqa: E402

config.RUNS_DIR = tempfile.mkdtemp()
FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "evidence_demo")
EXPECTED = json.load(open(os.path.join(FIX, "expected.json"), encoding="utf-8"))
MAPPING = json.load(open(os.path.join(FIX, "mapping.json"), encoding="utf-8"))
_n = [0]


def project(edits=None, files=None, results="results.csv", extra_csv=None):
    """A project folder with the fixture paper (optionally edited) and its results imported as evidence."""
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
    for path, text in (files or {}).items():
        full = os.path.join(run, "paper", *path.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        open(full, "w", encoding="utf-8", newline="").write(text)
    os.makedirs(os.path.join(run, "workspace"), exist_ok=True)
    workspace.load_state(run, "main.tex")
    if results:
        data = open(os.path.join(FIX, results), "rb").read() if results.endswith(".csv") else results
        if extra_csv:
            data += extra_csv
        evidence.open_store(run).import_table("results.csv", data, MAPPING, confirm=True)
    return run


def claims(rep, status=None, path=None):
    return [c for c in rep["claims"] if (status is None or c["status"] == status)
            and (path is None or c["anchor"]["path"] == path)]


def by_text(rep, text, kind=None):
    out = [c for c in rep["claims"] if c["anchor"]["text"] == text and (kind is None or c["type"] == kind)]
    return out


# ---------------------------------------------------------------- 1. the correct control manuscript
run = project()
rep = vreport.verify_project(run)
assert rep["summary"]["contradicted"] == 0, vreport.render_text(rep)
assert rep["summary"]["direct"] == 12 and rep["summary"]["derived"] == 1, rep["summary"]
assert rep["coverage"]["files"] == ["main.tex", "sections/results.tex"] and rep["coverage"]["complete"]
f1 = [c for c in claims(rep, "direct") if c["reported"]["value"] == "0.820"]
assert {(c["anchor"]["path"], c["anchor"]["line"]) for c in f1} == {
    ("main.tex", 8), ("sections/results.tex", 4), ("sections/results.tex", 12), ("sections/results.tex", 19)}, f1
ev0 = f1[0]["evidence"][0]
assert ev0["record"] == 2 and ev0["column"] == "value" and ev0["value"] == "0.820" and ev0["line_start"] == 3
assert f1[0]["context"] == {"dataset": "toy", "model": "fusion", "split": "test", "metric": "f1"}
# "F1 was 0.82." names no model or split: review, both candidates and the validation row listed, never a pass
amb = by_text(rep, "0.82")
assert len(amb) == 1 and amb[0]["status"] == "review" and amb[0]["reason"] == "ambiguous_context"
assert {c["decimal"] for c in amb[0]["candidates"]} == {"0.820", "0.780", "0.870"}
# validation F1 is checked against the validation row
val = by_text(rep, "0.870")[0]
assert val["status"] == "direct" and val["context"]["split"] == "validation"
# same digits in a version number, a label and a citation key are not claims
assert not [c for c in rep["claims"] if c["anchor"]["path"] == "main.tex" and c["anchor"]["line"] == 13]
assert all(c["anchor"]["text"] == open(os.path.join(run, "paper", c["anchor"]["path"]), encoding="utf-8").read()
           [c["anchor"]["start"]:c["anchor"]["end"]] for c in rep["claims"])
comp = [c for c in rep["claims"] if c["type"] == "comparison"]
assert len(comp) == 1 and comp[0]["status"] == "derived" and comp[0]["anchor"]["text"] == "outperforms"
assert vreport.blocking(rep) == [] and any("need review" in p for p in vreport.blocking(rep, strict=True))
# the report and claims are saved beside the evidence, never in the paper
assert os.path.exists(os.path.join(run, "evidence", "reports", "latest.json"))
assert not any("report" in f for f in os.listdir(os.path.join(run, "paper")))
saved = evidence.open_store(run).claims()
assert len(saved) == len(rep["claims"]) and {s["status"] for s in saved} == {"direct", "derived", "review"}

# ---------------------------------------------------------------- 2. the corrupted copies
for name, case in EXPECTED["corruptions"].items():
    run_c = project({case["replaces"]: case["edits"]})
    r = vreport.verify_project(run_c)
    bad = claims(r, "contradicted")
    got = sorted(f"{c['context']['metric']} {c['reported']['value']}" for c in bad)
    assert got == sorted(case["claims"]), (name, got, vreport.render_text(r))
    reasons = {c["reason"] for c in bad}
    want = {"swapped_metric": {"value_mismatch"}, "sign": {"sign_mismatch"}, "count": {"count_mismatch"},
            "wrong_split": {"value_mismatch"}, "invented": {"value_mismatch"}}.get(case["kind"])
    assert want is None or reasons == want, (name, reasons)
    assert vreport.blocking(r), name
    if case["kind"] == "swapped_metric":
        hint = {json.dumps(m["differs_in"], sort_keys=True) for c in bad for m in c["also_matches"]}
        assert '{"metric": "recall"}' in hint and '{"metric": "f1"}' in hint, hint
    if case["kind"] == "wrong_split":
        assert bad[0]["also_matches"][0]["differs_in"] == {"split": "validation"}, bad[0]
        assert bad[0]["context"]["split"] == "test"

# ---------------------------------------------------------------- 3. units, differences and comparisons
R = "sections/results.tex"
run = project({R: [("Fusion has a test recall of 0.910.",
                    "Fusion has a test F1 of 82.0\\% on the toy test split. "
                    "Fusion outperforms the baseline in test F1 by 4 percentage points. "
                    "Fusion outperforms the baseline in test F1, an improvement of 4\\%. "
                    "Fusion outperforms the baseline in test F1, a relative improvement of 5.13\\%. "
                    "Fusion reaches a test F1 of about 0.83. "
                    "The baseline outperforms fusion in test F1. "
                    "Fusion significantly outperforms the baseline in test F1.")]})
rep = vreport.verify_project(run)
pct = by_text(rep, "82.0\\%")[0]
assert pct["status"] == "direct" and pct["reason"] == "unit_conversion", pct
assert pct["calculation"]["expression"].startswith("0.820 × 100"), pct["calculation"]
pp = [c for c in rep["claims"] if c["type"] == "difference" and c["reported"]["kind"] == "percentage_points"][0]
assert pp["status"] == "derived" and pp["calculation"]["result"] == "4", pp
rel = [c for c in rep["claims"] if c["type"] == "difference" and c["reported"]["kind"] == "relative_percent"]
assert sorted((c["reported"]["value"], c["status"]) for c in rel) == [("4", "contradicted"), ("5.13", "derived")], rel
assert "0.040" in rel[0]["calculation"]["expression"] or "0.820" in rel[0]["calculation"]["expression"]
approx = by_text(rep, "0.83")[0]
assert approx["status"] == "review" and approx["reason"] == "approximate_without_tolerance", approx
comps = {c["anchor"]["sentence"].split(" in ")[0]: c for c in rep["claims"] if c["type"] == "comparison"}
assert comps["The baseline outperforms fusion"]["status"] == "contradicted"
assert comps["Fusion significantly outperforms the baseline"]["reason"] == "significance_without_test"

# lower is better for MAE; a duplicate identity is ambiguous and lists both rows
extra = b"demo,toy,test,pooled,baseline,mae,3.100,points\ndemo,toy,test,pooled,fusion,recall,0.900,fraction\n"
run = project({R: [("The test MAE of fusion is 2.733 points.",
                    "The test MAE of fusion is 2.733 points. Fusion outperforms the baseline in test MAE. "
                    "The baseline has a lower test MAE than fusion.")]}, extra_csv=extra)
rep = vreport.verify_project(run)
comps = sorted((c["anchor"]["text"], c["status"]) for c in rep["claims"] if c["type"] == "comparison")
assert ("lower test MAE than", "contradicted") in comps and ("outperforms", "derived") in comps, comps
dup = by_text(rep, "0.910")[0]
assert dup["status"] == "review" and dup["reason"] == "ambiguous_context" and len(dup["candidates"]) == 2

# ---------------------------------------------------------------- 4. after the refresh: every stale mention is found
run = project(results="results_refreshed.csv")
rep = vreport.verify_project(run)
bad = claims(rep, "contradicted")
values = sorted((c["anchor"]["path"], c["anchor"]["line"]) for c in bad if c["type"] == "value")
assert values == [("main.tex", 8), (R, 4), (R, 12), (R, 19)], values
assert [c["anchor"]["text"] for c in bad if c["type"] == "comparison"] == ["outperforms"]   # no digits, still flagged
assert by_text(rep, "0.870")[0]["status"] == "direct"                                     # validation untouched
assert all(c["status"] == "direct" for c in by_text(rep, "0.780"))

# ---------------------------------------------------------------- 5. what is never a clean pass
# no evidence at all: measured numbers need review; the report is kept, but no evidence store is created
run = project(results=None)
rep = vreport.verify_project(run)
assert rep["summary"]["direct"] == 0 and rep["summary"]["review"] >= 10 and "No evidence" in rep["message"]
assert not evidence.has_store(run) and vreport.latest_report(run)["revision"] == rep["revision"]
# zero claims
run = project(files={"main.tex": "\\documentclass{article}\\begin{document}Nothing measured here.\\end{document}\n"})
rep = vreport.verify_project(run)
assert rep["message"] == "No claims checked." and "no claims checked" in vreport.blocking(rep, strict=True)
# a number hidden in a macro, a missing \input and a cancelled check are incomplete coverage
run = project({"main.tex": [("\\begin{document}", "\\newcommand{\\fusionFone}{0.910}\n\\begin{document}"),
                            ("\\input{sections/results}", "\\input{sections/results}\n\\input{sections/missing}\n"
                             "Fusion reaches \\fusionFone{} test F1.")]})
rep = vreport.verify_project(run)
cov = rep["coverage"]
assert not cov["complete"] and cov["missing_inputs"] == ["sections/missing.tex"] and cov["hidden_numbers"] == ["\\fusionFone"]
assert any("coverage is incomplete" in p for p in vreport.blocking(rep, strict=True))
rep = vreport.verify_project(project(), cancelled=lambda: True, save=False)
assert not rep["coverage"]["complete"] and not rep["claims"]
# a result reported with a citation may be someone else's: review
run = project({R: [("Fusion has a test recall of 0.910.", "Fusion has a test recall of 0.910 \\cite{toy2024data}.")]})
cited = by_text(vreport.verify_project(run), "0.910")[0]
assert cited["status"] == "review" and cited["reason"] == "attributed_result"

# ---------------------------------------------------------------- 6. offsets: CRLF, non-ASCII, signs and ranges
text = ("\\documentclass{article}\r\n\\begin{document}\r\n% F1 of 0.999 in a comment\r\n"
        "Für 🙂 fusion, the test F1 is 0.820 and recall is 0.910.\r\nRange 0.1-0.3 and $\\rho = −0.420$ on test.\r\n"
        "\\end{document}\r\n")
run = project(files={"main.tex": text})
rep = vreport.verify_project(run)
content = open(os.path.join(run, "paper", "main.tex"), encoding="utf-8").read()
for c in rep["claims"]:
    assert content[c["anchor"]["start"]:c["anchor"]["end"]] == c["anchor"]["text"], c["anchor"]
assert not by_text(rep, "0.999")
assert by_text(rep, "0.820")[0]["anchor"]["line"] == 4 and by_text(rep, "0.820")[0]["status"] == "direct"
assert by_text(rep, "−0.420")[0]["reported"]["value"] == "-0.420" and by_text(rep, "−0.420")[0]["status"] == "direct"
scan = scan_project(os.path.join(run, "paper"), "main.tex")
rng = [n for u in scan.units for n in u.numbers if n.text in ("0.1", "0.3")]
assert [n.value for n in rng] == ["0.1", "0.3"], rng                  # a range separator is not a minus sign
assert not by_text(rep, "0.1") and not by_text(rep, "0.3")            # no measure named before them: not claims
run2 = project(files={"main.tex": "\\documentclass{article}\\begin{document}Fusion reaches 0.910 recall on the test "
                                  "split.\\end{document}\n"})
after = by_text(vreport.verify_project(run2), "0.910")
assert after and after[0]["context"]["metric"] == "recall" and after[0]["status"] == "direct", after
src = "See \\ref{tab:1} and \\cite[p.~3]{key2020} at 0.5\\textwidth; \\label{x9} 0.7"
blank, _ = blank_latex(src)
assert not any(ch.isdigit() for ch in blank.replace("0.7", "")) and "0.7" in blank and len(blank) == len(src)

# ---------------------------------------------------------------- 7. freshness
run = project()
vreport.verify_project(run)
assert vreport.latest_report(run)["freshness"] == "current"
path = os.path.join(run, "paper", "sections", "results.tex")
open(path, "a", encoding="utf-8").write("\n% a new comment\n")
assert vreport.latest_report(run)["freshness"] == "stale"
vreport.verify_project(run)
evidence.open_store(run).import_table("results.csv", open(os.path.join(FIX, "results_refreshed.csv"), "rb").read(),
                                      MAPPING)
stale = vreport.latest_report(run)
assert stale["freshness"] == "stale" and all(c["freshness"] == "stale" for c in stale["claims"])
assert vreport.latest_report(project(results=None)) is None


# ---------------------------------------------------------------- 8. CLI: stdout report, stderr diagnostics, exit codes
def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


good = os.path.basename(project())
code, out, err = run_cli("verify", good, "--offline")
assert code == 0 and "12 direct, 1 derived, 1 review" in out and not err, (code, out, err)
code, out, err = run_cli("verify", good, "--strict")
assert code == 1 and "need review" in err, (code, err)
bad = os.path.basename(project({R: EXPECTED["corruptions"]["swapped_f1_recall"]["edits"]}))
code, out, err = run_cli("verify", bad, "--format", "json")
data = json.loads(out)
assert code == 1 and data["summary"]["contradicted"] == 2 and "contradict" in err
assert data["schema_version"] == 1 and data["claims"][0]["anchor"]["path"]
code, out, err = run_cli("verify", bad)
assert "[CONTRADICTED]" in out and "the value written matches a result with metric=recall" in out, out
code, out, err = run_cli("verify", "nope-no-such-project")
assert code == 2 and "No paper matches" in err

# ---------------------------------------------------------------- 9. the gate: automatic fixes and chat edits
from paperscriptor import guards, llm, pipeline  # noqa: E402
from paperscriptor.verification import gate  # noqa: E402
import importlib  # noqa: E402
wchat = importlib.import_module("paperscriptor.workspace.chat")

run = project()
ev = gate.load_evidence(run)
assert gate.load_evidence(project(results=None)) is None
old = "Fusion outperforms the baseline on the test split, with a test F1 of 0.820 against 0.780."
wrong = old.replace("0.820", "0.870")                       # the validation value, reported as test
assert len(gate.new_contradictions(old, wrong, ev)) == 1
assert gate.new_contradictions(wrong, wrong, ev) == []    # an error already there is not blamed on the edit
assert gate.new_contradictions(wrong, wrong + " " + wrong, ev)   # a second copy is new
assert gate.new_contradictions(old, wrong, None) == []
assert "0.870" in gate.describe(gate.new_contradictions(old, wrong, ev)[0])
assert "your results give 0.820" in gate.describe(gate.new_contradictions(old, wrong, ev)[0])
flip = "The baseline outperforms fusion on the test split in F1."
assert gate.new_contradictions(old, flip, ev)[0]["type"] == "comparison"   # a claim without digits

# the legacy number guard lets the wrong-split value through (0.870 is in the materials); the gate refuses it
materials = open(os.path.join(FIX, "results.csv"), encoding="utf-8").read()
assert guards.number_issues(wrong, old, materials + old, materials) == []
part = "\\section{Results}\n" + old + "\nFusion has a test recall of 0.910.\n"
issues = [{"type": "number", "text": old, "fix": wrong, "why": "x"},
          {"type": "style", "text": "Fusion has a test recall of 0.910.", "fix": "Fusion reaches a test recall of 0.910.",
           "why": "y"}]
new_part, applied = pipeline._apply_fixes(part, issues, sources=materials + part, materials=materials, evidence=ev)
assert applied == 1 and "0.870" not in new_part and "reaches a test recall of 0.910" in new_part, new_part
assert issues[0]["blocked"].startswith("contradicts your results: 0.870"), issues[0]
new_part, applied = pipeline._apply_fixes(part, [dict(issues[0])], sources=materials + part, materials=materials)
assert applied == 1 and "0.870" in new_part              # without evidence: unchanged behaviour

# the finished paper is rechecked; contradictions go to TODO.md before the "Always" list
job = llm.Job("t", project({R: [("test recall of 0.910", "test recall of 0.820")]}))
found = pipeline.results_check(job.run_dir, job)
lines = found["results"]
assert found["between"] == [] and len(lines) == 1 and lines[0].startswith("sections/results.tex, line 5: 0.820"), lines
assert any("Results check: 12 direct" in x or "1 contradicted" in x for x in job.logs), job.logs
todo = pipeline.add_contradictions(pipeline.author_todo_md("x", {}), lines)
assert todo.index("## Statements your results contradict") < todo.index("## Always") and "- [ ] sections/" in todo
assert pipeline.add_contradictions("abc", []) == "abc"
nojob = llm.Job("u", project(results=None))
assert pipeline.results_check(nojob.run_dir, nojob) == {"results": [], "between": []} and not nojob.logs

# chat: the edit stays, with a warning on the change that caused it
path_r = os.path.join(run, "paper", "sections", "results.tex")
before = open(path_r, encoding="utf-8").read()
after = before.replace("with a test F1 of 0.820 against 0.780", "with a test F1 of 0.870 against 0.780")
changes = guards.hunks({R: before}, {R: after})
note = wchat._evidence_note(run, changes, {R: before}, {R: after}, [R])
assert note.startswith("Your results contradict what this edit says: 0.870"), note
assert any("your results give 0.820" in m for m in changes[0]["mismatches"]) and changes[0]["contradictions"]
same = guards.hunks({R: before}, {R: before.replace("Fusion has", "Fusion reaches")})
assert wchat._evidence_note(run, same, {R: before}, {R: before.replace("Fusion has", "Fusion reaches")}, [R]) == ""
assert wchat._evidence_note(project(results=None), changes, {R: before}, {R: after}, [R]) == ""

# ---------------------------------------------------------------- 10. editor API: scan, detail, links, notes, export
import subprocess  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from paperscriptor import server  # noqa: E402

client = TestClient(server.app)
run = project({R: [("Fusion has a test recall of 0.910.", "Fusion 🙂 has a test recall of 0.820.")]})
pid = os.path.basename(run)
base = f"/api/projects/{pid}/evidence"
assert client.get(f"{base}/claims").json()["report"] is None             # not checked yet
d = client.post(f"{base}/scan", json={}).json()
assert d["saved"] and d["report"]["summary"]["contradicted"] == 1 and not d["superseded"]
assert client.post(f"{base}/scan", json={"expected_revision": "old"}).json()["superseded"]
listed = client.get(f"{base}/claims", params={"status": "contradicted,review"}).json()
assert listed["has_evidence"] and {c["status"] for c in listed["claims"]} == {"contradicted", "review"}
assert len(client.get(f"{base}/claims", params={"file": "main.tex"}).json()["claims"]) == 3
bad = [c for c in listed["claims"] if c["status"] == "contradicted"][0]
# UTF-16 columns: the emoji is 1 code point but 2 UTF-16 units, so ch is one more than the code point column
line = open(os.path.join(run, "paper", R), encoding="utf-8").read().split("\n")[bad["anchor"]["line"] - 1]
assert bad["anchor"]["ch"] == line.index("0.820") + 1 and bad["anchor"]["len16"] == 5
node = shutil.which("node")
if node:
    js = ("const [t, a] = [process.argv[1], JSON.parse(process.argv[2])];"
          "const l = t.split('\\n')[a.line - 1]; process.stdout.write(l.slice(a.ch, a.ch + a.len16));")
    out = subprocess.run([node, "-e", js, open(os.path.join(run, "paper", R), encoding="utf-8").read(),
                          json.dumps(bad["anchor"])], capture_output=True, text=True, encoding="utf-8")
    assert out.stdout == "0.820", out
# detail: the evidence row with the cell used, and the exact correction
det = client.get(f"{base}/claims/{bad['claim_id']}").json()
src = det["sources"][0]
assert src["source"] == "results.csv" and src["header"][src["column"]] == "value" and src["row"][src["column"]] == "0.910"
assert src["row"][5] == "recall" and src["record"] == 3
assert det["proposal"]["old"] == "0.820" and det["proposal"]["new"] == "0.910" and det["proposal"]["ch"] == bad["anchor"]["ch"]
assert client.get(f"{base}/claims/c_nothing").status_code == 404
# link the ambiguous "F1 was 0.82." to the fusion test result: it becomes verified by the author's link
amb = [c for c in listed["claims"] if c["anchor"]["text"] == "0.82"][0]
ad = client.get(f"{base}/claims/{amb['claim_id']}").json()
assert len(ad["candidate_sources"]) == 3 and ad["proposal"] is None
key = [s_["logical_key"] for s_ in ad["candidate_sources"] if "model=fusion" in s_["logical_key"]
       and "split=test" in s_["logical_key"]][0]
assert client.post(f"{base}/links", json={"claim_id": amb["claim_id"], "logical_key": "src|nope"}).status_code == 400
assert client.post(f"{base}/links", json={"claim_id": amb["claim_id"], "logical_key": key,
                                         "expected_revision": "older"}).status_code == 409
lk = client.post(f"{base}/links", json={"claim_id": amb["claim_id"], "logical_key": key}).json()
assert lk["claim"]["status"] == "direct" and lk["claim"]["reason"] == "linked_by_author", lk["claim"]
wrong_metric = client.post(f"{base}/links", json={"claim_id": bad["claim_id"], "logical_key": key})
assert wrong_metric.status_code == 400 and "f1" in wrong_metric.json()["detail"]   # recall can't link to an F1 result
# a link survives new snapshots of the same file (it uses the result's identity)
evidence.open_store(run).import_table("results.csv", open(os.path.join(FIX, "results_reordered.csv"), "rb").read(),
                                      MAPPING)
again = client.post(f"{base}/scan", json={}).json()
assert [c for c in again["claims"] if c["claim_id"] == amb["claim_id"]][0]["reason"] == "linked_by_author"
# unlink: back to review
client.post(f"{base}/links", json={"claim_id": amb["claim_id"], "logical_key": ""})
assert [c for c in client.get(f"{base}/claims").json()["claims"] if c["claim_id"] == amb["claim_id"]][0]["status"] == "review"
# an exception note keeps the status and is shown with the finding
assert client.post(f"{base}/decisions", json={"claim_id": bad["claim_id"], "reason": " "}).status_code == 400
assert client.post(f"{base}/decisions", json={"claim_id": bad["claim_id"], "action": "hide", "reason": "x"}).status_code == 400
nd = client.post(f"{base}/decisions", json={"claim_id": bad["claim_id"], "reason": "Recall from the rerun."}).json()
assert nd["claim"]["exception"] == "Recall from the rerun." and nd["claim"]["status"] in ("contradicted", "review")
hist = client.get(f"{base}/claims/{bad['claim_id']}").json()["history"]
assert [h["action"] for h in hist][-1] == "exception" and hist[-1]["revision"]
# export: shareable, no absolute paths or source file contents
md = client.get(f"{base}/export").text
js_ = client.get(f"{base}/export", params={"format": "json"}).json()
assert md.startswith("# Results check") and "Recall from the rerun." in md and config.RUNS_DIR not in md
assert js_["summary"]["claims"] == len(js_["claims"]) and "study,dataset" not in json.dumps(js_)
# stale after an edit; the editor's scan replaces it
with open(os.path.join(run, "paper", R), "a", encoding="utf-8") as f:
    f.write("\n")
assert client.get(f"{base}/claims").json()["report"]["freshness"] == "stale"
assert client.post(f"{base}/links", json={"claim_id": amb["claim_id"], "logical_key": key}).status_code == 409
# a project without evidence: checked, the report kept (no store), the page offers to add results
old = os.path.basename(project(results=None))
assert client.get(f"/api/projects/{old}/evidence/claims").json() == {"report": None, "has_evidence": False}
d = client.post(f"/api/projects/{old}/evidence/scan", json={}).json()
assert d["saved"] is False and d["report"]["summary"]["review"] >= 10
got = client.get(f"/api/projects/{old}/evidence/claims").json()
assert got["has_evidence"] is False and got["report"]["revision"] == d["report"]["revision"]
assert client.get(f"/api/projects/{old}/evidence/claims/{d['claims'][0]['claim_id']}").json()["history"] == []
assert client.get(f"/api/projects/{old}/evidence/export").status_code == 200
assert not evidence.has_store(os.path.join(config.RUNS_DIR, old))

# ---------------------------------------------------------------- a parameter sweep: the setting is no result

SWEEP = "tau,precision,recall,f1\n0.3,0.71,0.92,0.80\n0.5,0.80,0.85,0.82\n0.7,0.90,0.70,0.79\n"


def table(caption, *rows):
    return "\\begin{table}\\caption{" + caption + "}\\begin{tabular}{lccc}" + " \\\\ ".join(rows) + " \\\\ \\end{tabular}\\end{table}"


def checked(csv, text):
    """[(number, status)] of a text against a results file, read with the guessed mapping as the app does."""
    folder = tempfile.mkdtemp()
    store = evidence.open_store(folder)
    store.import_table("sweep.csv", csv.encode(), confirm=True)
    return [(c["anchor"]["text"], c["status"]) for c in check_scan(scan_text(text), Evidence(store.observations()))]


ok = [("0.82", "direct")]
for text in ("The F1 at threshold 0.5 is 0.82.", "F1 is highest at a threshold of 0.5, where it reaches 0.82.",
             "The F1 at $\\tau=0.5$ is 0.82.", "The F1 for the threshold $\\tau$ of 0.5 is 0.82.", "The F1 at tau 0.5 is 0.82.",
             "With the threshold set to 0.5, F1 is 0.82.", "F1 is 0.82 when the threshold is 0.5.",
             "The F1 with a 0.5 threshold is 0.82."):
    assert checked(SWEEP, text) == ok, (text, checked(SWEEP, text))
assert checked(SWEEP, "The F1 at thresholds 0.3 and 0.5 is 0.80 and 0.82.") == [("0.80", "direct"), ("0.82", "direct")]
three = [("0.80", "direct"), ("0.82", "direct"), ("0.79", "direct")]
sweep_rows = ("0.3 & 0.80", "0.5 & 0.82", "0.7 & 0.79")
assert checked(SWEEP, table("F1 at the threshold 0.5 and others.", "Threshold & F1", *sweep_rows)) == three
# written as 0.30 in the paper and 0.3 in the results; the settings across the top
assert checked(SWEEP, table("F1; $\\tau=0.5$ is used.", "Threshold & F1", "0.30 & 0.80", "0.50 & 0.82", "0.70 & 0.79")) == three
assert checked(SWEEP, table("F1; $\\tau=0.5$ is used.", "Threshold & 0.3 & 0.5 & 0.7", "F1 & 0.80 & 0.82 & 0.79")) == three
# wrong results are still found, also when the wrong value is itself a setting
for text, want in (("The F1 at threshold 0.5 is 0.81.", [("0.81", "contradicted")]),
                   ("The F1 at threshold 0.5 is 0.7.", [("0.7", "contradicted")]),
                   ("At threshold 0.5, precision is 0.80 and F1 is 0.7.", [("0.80", "direct"), ("0.7", "contradicted")]),
                   ("At threshold 0.5, the F1 is 0.5.", [("0.5", "contradicted")]),
                   (table("F1; $\\tau=0.5$ is used.", "Threshold & F1", "0.3 & 0.80", "0.7 & 0.82"), [("0.80", "direct"), ("0.82", "contradicted")])):
    assert checked(SWEEP, text) == want, (text, checked(SWEEP, text))
# the words don't say which number is the setting, or the results lack it: review, never a contradiction
assert checked(SWEEP, "F1 at 0.5 is 0.82.") == [("0.5", "review"), ("0.82", "direct")]
assert checked(SWEEP, "The precision is 0.80 and the recall is 0.7.") == [("0.80", "review"), ("0.7", "review")]
assert checked(SWEEP, table("F1; $\\tau=0.5$ is used.", "Threshold & F1", "0.4 & 0.81")) == [("0.81", "review")]
# the setting in the second column: each row has its own, not the one the caption names
TWO = "domain,tau,latency_ms\nIID,0.20,0.88\nIID,0.60,1.20\nFlip,0.20,1.10\nFlip,0.60,1.60\n"
cap, head = "Latency by threshold; $\\tau=0.60$ is selected.", "Condition & $\\tau$ & Latency (ms)"
assert checked(TWO, table(cap, head, "IID & 0.20 & 0.88", "IID & 0.60 & 1.20", "Flip & 0.20 & 1.10", "Flip & 0.60 & 1.60")) == [
    ("0.88", "direct"), ("1.20", "direct"), ("1.10", "direct"), ("1.60", "direct")]
assert checked(TWO, table(cap, head, "IID & 0.20 & 1.20")) == [("1.20", "contradicted")]   # the value of another row
# a difference that equals a setting gives no verdict
assert checked("domain,tau,latency_ms\nIID,0.20,1.20\n", "On IID, its latency is 0.20 ms higher than before.") == [("0.20", "review"), ("higher than", "review")]
# a variant named after a setting has results: its row is checked
ABLATION = "model,f1\nfull,0.82\nno temperature,0.75\nplus dropout,0.77\n"
assert checked(ABLATION, table("Ablation.", "Model & F1", "full & 0.82", "No temperature & 0.99")) == [("0.82", "direct"), ("0.99", "contradicted")]
assert checked(ABLATION, table("F1 of each variant.", "Model & full & plus dropout", "ours & 0.82 & 0.99")) == [("0.82", "direct"), ("0.99", "contradicted")]
# a setting is a whole number in the text: 1 layer isn't in "1.20 ms"
LAYERS = "layers,latency_ms\n1,1.20\n5,3.10\n"
assert checked(LAYERS, "The latency with 5 layers is 3.10 ms.") == [("3.10", "direct")]
assert checked(LAYERS, "Latency is 1.25 ms.") == [("1.25", "review")]

print("ALL VERIFICATION TESTS PASSED")
