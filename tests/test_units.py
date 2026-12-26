"""What a measure's numbers mean: results in different units are ranked, averaged and drawn in one unit or refused, and
which way is better comes from the author or from the measure's name, never from a guess. LaTeX is off. Offline.
Run: python tests/test_units.py"""
import contextlib
import io
import os
import sys
import tempfile
import uuid
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fastapi.testclient import TestClient  # noqa: E402

from paperscriptor import charts, cli, config, evidence, latex, server, tables, workspace  # noqa: E402
from paperscriptor.evidence import measures  # noqa: E402
from paperscriptor.evidence.ingestion import parse  # noqa: E402
from paperscriptor.evidence.mapping import guess_mapping  # noqa: E402
from paperscriptor.verification import report as vreport  # noqa: E402
from paperscriptor.workspace import live  # noqa: E402

config.RUNS_DIR = tempfile.mkdtemp()
latex.engine = lambda: None
c = TestClient(server.app)
HEAD = "model,split,metric,value,unit\n"
MIXED = HEAD + "fusion,test,f1,0.92,fraction\nbaseline,test,f1,80,percent\n"


def project(results: str, body: str = "Text.") -> str:
    run = os.path.join(config.RUNS_DIR, f"20990101-{uuid.uuid4().int % 1000000:06d}-{uuid.uuid4().hex[:8]}")
    os.makedirs(os.path.join(run, "paper"))
    with open(os.path.join(run, "paper", "main.tex"), "w", encoding="utf-8") as f:
        f.write("\\documentclass{article}\n\\begin{document}\n\\section{Results}\n" + body + "\n\\end{document}\n")
    workspace.load_state(run, "main.tex")
    head = parse(results.encode(), "csv", None)
    evidence.open_store(run).import_table("results.csv", results.encode(), guess_mapping(head.headers, head.sample_rows)[0].to_json(), confirm=True)
    return run


def obs(run: str) -> list[dict]:
    return evidence.open_store(run).observations()


def refused(make, spec: dict, found: list[dict]) -> str:
    try:
        make(spec, found)
    except charts.SpecError as e:
        return str(e)
    raise AssertionError(f"accepted: {spec}")


def best(run: str, measure: str, **spec) -> list[str]:
    return [r[0]["text"] for r in tables.make({"measures": measure, **spec}, obs(run)).rows if r[1]["best"]]


def claims(run: str) -> list[tuple[str, str]]:
    r = vreport.verify_project(run)
    return [(x["status"], x["reason"]) for x in r["claims"]] + [("finding", f["kind"]) for f in r.get("consistency", [])]


# ---- units: one scale for the ranking, the bars and the cells ----
assert measures.convert("0.92", "fraction", "percent") == "92" and measures.convert("1500", "ms", "s") == "1.5"
run = project(MIXED)
marks = {d["x"]: d["value"] for d in charts.vega_spec({"measure": "f1"}, obs(run))[0]["data"]["values"]}
assert {k: round(v, 6) for k, v in marks.items()} == {"Fusion": 92, "Baseline": 80}, marks
assert list(marks) == ["Fusion", "Baseline"]                                       # the best one first
table = tables.make({"measures": "f1"}, obs(run))
assert best(run, "f1") == ["Fusion"] and {r[0]["text"]: r[1]["text"] for r in table.rows} == {"Fusion": "92.0", "Baseline": "80.0"}, table.rows
# times too, and there the smaller one is the best
run = project(HEAD + "fusion,test,latency,1500,ms\nbaseline,test,latency,2,s\n")
assert best(run, "latency") == ["Fusion"]
# runs in two units have one mean
run = project("model,split,seed,metric,value,unit\nfusion,test,1,f1,0.90,fraction\nfusion,test,2,f1,92,percent\nbaseline,test,1,f1,0.8,fraction\nbaseline,test,2,f1,0.82,fraction\n")
marks = {d["x"]: d["value"] for d in charts.vega_spec({"measure": "f1"}, obs(run))[0]["data"]["values"]}
assert abs(marks["Fusion"] - 91) < 1e-6, marks

# every name of percent is percent, also when the figure asks for percent: 92 stays 92
for unit in ("percent", "percentage", "Percentage", "pct", "%"):
    run = project(HEAD + f"fusion,test,f1,92,{unit}\nbaseline,test,f1,80,{unit}\n", "Fusion reaches a test F1 of 92\\% and the baseline a test F1 of 80\\%.")
    for more in ({}, {"percent": True}, {"percent": False}):
        full = charts.vega_spec({"measure": "f1", **more}, obs(run))[0]["data"]["values"]
        assert {d["x"]: (d["value"], d["label"]) for d in full} == {"Fusion": (92, "92.0"), "Baseline": (80, "80.0")} and "(%)" in full[0]["measure"], (unit, more, full)
        table = tables.make({"measures": "f1", **more}, obs(run))
        assert [r[1]["text"] for r in table.rows] == ["92.0", "80.0"] and "(%)" in table.heads[0][1][0], (unit, more, table)
    assert all(x["status"] == "direct" for x in vreport.verify_project(run)["claims"]), (unit, claims(run))
# "percent": true is for the measure it fits: milliseconds stay milliseconds, and 92 without a unit isn't 9200%
run = project(HEAD + "a,test,f1,0.92,fraction\nb,test,f1,0.80,fraction\na,test,latency,15,ms\nb,test,latency,12,ms\na,test,tokens,92,\nb,test,tokens,80,\na,test,em,0.5,\nb,test,em,0.4,\n")
table = tables.make({"measures": ["f1", "latency", "tokens", "em"], "percent": True}, obs(run))
assert [c["text"] for c in table.rows[0]] == ["A", "92.0", "15.0", "92.0", "50.0"], table.rows
assert [h[0] for h in table.heads[0]][1:] == ["F1 (%) ↑", "Latency (ms) ↓", "Tokens", "EM (%) ↑"], table.heads

# ---- units that don't go together, or that nobody can tell, are refused with their names ----
for other in ("80,ms", "80,"):
    run = project(HEAD + f"fusion,test,f1,0.92,{'fraction' if other[-1] == 's' else 'percent'}\nbaseline,test,f1,{other}\n")
    for make in (charts.vega_spec, tables.make):
        said = refused(make, {"measure": "f1"} if make is charts.vega_spec else {"measures": "f1"}, obs(run))
        assert "unit" in said and ("ms" in said or "no unit" in said), said
    r = c.post(f"/api/projects/{os.path.basename(run)}/live/preview", json={"kind": "figure", "spec": {"measure": "f1"}})
    assert r.status_code == 422 and "unit" in r.json()["detail"], r.text

# ---- the claim checker ranks in one unit too ----
run = project(MIXED, "Fusion outperforms the baseline on test F1. Fusion reaches a test F1 of 0.92.")
assert not [x for x in claims(run) if x[0] in ("contradicted", "finding")], claims(run)

# ---- which way is better: from the name when it says so ----
for name, way in (("error_rate", "lower"), ("test_loss", "lower"), ("errorRate", "lower"), ("WER", "lower"), ("latency_ms", "lower"), ("f1", "higher"),
                  ("top1_accuracy", "higher"), ("roc_auc", "higher"), ("R2", "higher"), ("accuracy_drop", ""), ("error_reduction", ""), ("score", ""), ("zorbness", "")):
    assert measures.direction(name) == way, (name, measures.direction(name))
run = project(HEAD + "fusion,test,error_rate,0.08,fraction\nbaseline,test,error_rate,0.20,fraction\n", "Fusion outperforms the baseline on test error rate.")
assert best(run, "error_rate") == ["Fusion"] and "↓" in tables.make({"measures": "error_rate"}, obs(run)).heads[0][1][0]
assert not [x for x in claims(run) if x[0] in ("contradicted", "finding")], claims(run)

# ---- a name that says nothing: no winner, until the author says it ----
run = project(HEAD + "fusion,test,zorbness,3,\nbaseline,test,zorbness,7,\n", "Text.")
pid = os.path.basename(run)
url = f"/api/projects/{pid}/evidence/better"
head = tables.make({"measures": "zorbness"}, obs(run))
assert best(run, "zorbness") == [] and "Bold" not in head.note and not set("↑↓") & set(head.heads[0][1][0]), head
m = c.get(f"/api/projects/{pid}/live").json()["measures"][0]
assert (m["better"], m["name_says"]) == (None, "")
m = c.put(url, json={"measure": "zorbness", "better": "lower"}).json()["measures"][0]
assert (m["better"], m["name_says"]) == ("lower", "") and best(run, "zorbness") == ["Fusion"]
assert c.put(url, json={"measure": "zorbness", "better": "higher"}).status_code == 200 and best(run, "zorbness") == ["Baseline"]
assert c.put(url, json={"measure": "zorbness", "better": "up"}).status_code == 400 and c.put(url, json={"measure": "none", "better": "lower"}).status_code == 404
assert best(run, "zorbness") == ["Baseline"]
with contextlib.redirect_stdout(io.StringIO()) as out:
    assert cli.main(["evidence", pid, "better", "zorbness", "neither"]) == 0
assert "no value is called the best" in out.getvalue() and best(run, "zorbness") == []
with contextlib.redirect_stdout(io.StringIO()) as out:
    assert cli.main(["evidence", pid, "better", "zorbness", "auto"]) == 0
assert measures.own(evidence.open_store(run).dir) == {}

# ---- the choice, the table, the caption and the history are one change ----
latex.compile_project = lambda *a, **k: {"ok": False, "pdf": None, "engine": "", "errors": [], "seconds": 0, "message": "", "status": "failed"}
run = project(HEAD + "fusion,test,zorbness,3,\nbaseline,test,zorbness,7,\nfusion,test,f1,0.9,\nbaseline,test,f1,0.8,\n")
pid = os.path.basename(run)
url = f"/api/projects/{pid}/evidence/better"
for name, spec in (("z", {"measures": ["zorbness"], "columns": "split"}), ("f", {"measures": ["f1"]})):
    assert c.post(f"/api/projects/{pid}/live", json={"kind": "table", "spec": spec, "name": name, "caption": "Test."}).status_code == 200


def text(rel: str) -> str:
    with open(os.path.join(run, "paper", *rel.split("/")), encoding="utf-8") as f:
        return f.read()


def zipped(rel: str) -> str:
    with zipfile.ZipFile(io.BytesIO(c.get(f"/api/projects/{pid}/zip").content)) as z:
        return z.read(rel).decode()


other = text("tables/f.tex")
assert "textbf" not in text("tables/z.tex") and "caption{Test. Each cell shows Zorbness.}" in text("main.tex")
n = workspace.load_state(run)["version"]
for way, bold in (("lower", "3.00"), ("higher", "7.00")):
    d = c.put(url, json={"measure": "zorbness", "better": way}).json()
    n += 1
    assert d["project"]["version"] == n and d["project"]["versions"][-1]["better"] == {"zorbness": way}
    assert f"\\textbf{{{bold}}}" in text("tables/z.tex") and text("tables/z.tex").count("textbf") == 1 and text("tables/f.tex") == other
    assert f"caption{{Test. Each cell shows Zorbness, {way} is better. Bold: the best value.}}" in text("main.tex"), text("main.tex")
    assert all(zipped(p) == text(p) for p in ("tables/z.tex", "main.tex")) and not [i for i in workspace.list_issues(run)["issues"] if i["kind"] in ("table", "live_caption")]
assert c.put(url, json={"measure": "zorbness", "better": "higher"}).json()["project"]["version"] == n        # said already: nothing new
workspace.restore(run, n - 1)
assert "\\textbf{3.00}" in text("tables/z.tex") and measures.own(evidence.open_store(run).dir) == {"zorbness": "lower"} and zipped("tables/z.tex") == text("tables/z.tex")
workspace.restore(run, n - 2)
assert "textbf" not in text("tables/z.tex") and measures.own(evidence.open_store(run).dir) == {}
# a full disk: neither the choice nor the table changes
before = (text("tables/z.tex"), text("main.tex"), workspace.load_state(run)["versions"])
real = live.save_state


def full_disk(*a, **k):
    raise OSError(28, "No space left on device")


live.save_state = full_disk
r = c.put(url, json={"measure": "zorbness", "better": "lower"})
live.save_state = real
assert r.status_code == 409 and "nothing was changed" in r.json()["detail"], r.text
assert (text("tables/z.tex"), text("main.tex"), workspace.load_state(run)["versions"]) == before and measures.own(evidence.open_store(run).dir) == {}
print("ALL UNIT AND DIRECTION TESTS PASSED")
