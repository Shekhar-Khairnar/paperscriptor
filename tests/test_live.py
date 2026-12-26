"""Figures and tables made from the results: what they show, what they refuse, and that they follow a rerun. The figures
are really drawn; LaTeX and the model are fake. Offline.
Run: python tests/test_live.py"""
import io
import json
import os
import sys
import tempfile
import uuid
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import pypdf  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from paperscriptor import charts, config, evidence, latex, llm, server, tables, workspace  # noqa: E402
from paperscriptor.evidence.ingestion import parse  # noqa: E402
from paperscriptor.evidence.mapping import guess_mapping  # noqa: E402
from paperscriptor.verification import refresh, report as vreport  # noqa: E402

config.RUNS_DIR = tempfile.mkdtemp()
llm.supports_tools = lambda model: False
c = TestClient(server.app)
SEEN: list[str] = []       # what each compile found in the folder


def fake_compile(folder, main="main.tex", timeout=600, search_dirs=()):
    SEEN[:] = sorted(os.path.relpath(os.path.join(d, f), folder).replace("\\", "/") for d, _, fs in os.walk(folder) for f in fs)
    pdf = os.path.join(folder, "main.pdf")
    with open(pdf, "wb") as f:
        f.write(b"%PDF fake")
    return {"ok": True, "pdf": pdf, "engine": "fake", "errors": [], "seconds": 0, "message": "", "status": "ok"}


latex.compile_project, latex.engine = fake_compile, lambda: "fake"
DOC = ("\\documentclass{article}\n\\begin{document}\n\\section{Introduction}\nWe compare models.\n\n\\section{Results}\n"
       "On notes, the fusion model reaches an F1 of 0.822.\n\nMore text.\n\n\\section{Conclusion}\nDone.\n\\end{document}\n")


def rows(shift: float = 0.0) -> str:
    out = "model,dataset,split,seed,metric,value,unit\n"
    for data, less in (("notes", 0.0), ("charts", 0.1)):
        for model, values in (("fusion", (.820, .824, .818, .822, .826)), ("late", (.819, .826, .816, .824, .822)), ("baseline", (.780, .786, .779, .781, .784))):
            for i, v in enumerate(values, 1):
                up = shift if model == "fusion" else 0
                out += f"{model},{data},test,{i},f1,{v - less + up:.3f},fraction\n{model},{data},test,{i},latency_ms,{100 * v + i:.1f},ms\n"
    return out


def project(results: str | None = None) -> str:
    run = os.path.join(config.RUNS_DIR, f"20990101-{uuid.uuid4().int % 1000000:06d}-{uuid.uuid4().hex[:8]}")
    os.makedirs(os.path.join(run, "paper"))
    with open(os.path.join(run, "paper", "main.tex"), "w", encoding="utf-8") as f:
        f.write(DOC)
    workspace.load_state(run, "main.tex")
    text = rows() if results is None else results
    if text:
        head = parse(text.encode(), "csv", None)
        mapping, _ = guess_mapping(head.headers, head.sample_rows)
        evidence.open_store(run).import_table("results.csv", text.encode(), mapping.to_json(), confirm=True)
    return run


def refused(make, spec, obs) -> str:
    try:
        make(spec, obs)
    except charts.SpecError as e:
        return str(e)
    raise AssertionError(f"accepted: {spec}")


def read(run: str, rel: str) -> str:
    with open(os.path.join(run, "paper", *rel.split("/")), encoding="utf-8") as f:
        return f.read()


run = project()
obs = evidence.open_store(run).observations()
NOTES = {"dataset": "notes"}

# ---- what a figure shows ----
full, note = charts.vega_spec({"chart": "bar", "measure": "f1", "where": NOTES}, obs)
marks = {d["x"]: d for d in full["data"]["values"]}
assert abs(marks["Fusion"]["value"] - 82.2) < 1e-6 and marks["Fusion"]["label"] == "82.2" and "5 seeds" in note          # a mean, in percent
assert marks["Fusion"]["low"] < 82.2 < marks["Fusion"]["high"]
pdf, _ = charts.draw({"measure": "f1", "color": "dataset", "style": "journal"}, obs)
page = pypdf.PdfReader(io.BytesIO(pdf)).pages[0]
assert abs(float(page.mediabox.width) - 3.25 * 72) < 2, page.mediabox                                                    # a CVPR column
fonts = [f.get_object() for f in page["/Resources"]["/Font"].values()]
assert fonts and all("TeXGyreTermes" in f["/BaseFont"] for f in fonts), fonts
assert "Fusion" in page.extract_text()
for chart in charts.CHARTS:
    spec = {"chart": chart, "measure": "f1", "x": "dataset", "color": "model"} if chart == "heatmap" else {
        "chart": "line", "measure": "f1", "x": "seed", "color": "model", "where": NOTES} if chart == "line" else {"chart": chart, "measure": "f1", "where": NOTES}
    assert b"<svg" in charts.draw(spec, obs, "svg")[0], chart
wide, _ = charts.vega_spec({"measure": ["f1", "latency_ms"], "where": NOTES}, obs)
assert wide["resolve"]["scale"]["x"] == "independent"                                                                   # two measures: two scales

# ---- what it refuses, and what it says ----
assert "add it to \"where\"" in refused(charts.vega_spec, {"measure": "f1"}, obs) and "dataset" in refused(charts.vega_spec, {"measure": "f1"}, obs)
assert "They have: f1, latency_ms" in refused(charts.vega_spec, {"measure": "recall"}, obs)
assert "No result has dataset \"none\"" in refused(charts.vega_spec, {"measure": "f1", "where": {"dataset": "none"}}, obs)
assert "Unknown setting \"tilte\"" in refused(charts.vega_spec, {"measure": "f1", "tilte": "x"}, obs)
assert "needs numbers" in refused(charts.vega_spec, {"chart": "line", "measure": "f1", "where": NOTES}, obs)
assert "address" in refused(charts.vega_spec, {"measure": "f1", "where": NOTES, "vega": {"data": {"url": "http://example.com/x.csv"}}}, obs)

# ---- tables ----
table = tables.make({"measures": "f1", "columns": "dataset"}, obs)
best = {r[0]["text"]: r[1]["best"] for r in table.rows}
assert best == {"Fusion": True, "Late": True, "Baseline": False} and "within the variation" in table.note                # a tie over the seeds
low = tables.make({"measures": "latency_ms", "where": NOTES, "columns": ""}, obs)
assert low.heads[0][1][0] == "Latency (ms) ↓" and [r[0]["text"] for r in low.rows if r[1]["best"]] == ["Baseline"]
both = tables.latex(tables.make({"measures": ["f1", "latency_ms"], "columns": "dataset", "names": {"notes": "A & B"}}, obs), "tables/t.table.json")
assert "\\multicolumn{2}{c}{A \\& B}" in both and "\\cmidrule(lr){2-3}" in both and not tables.edited(both)
assert tables.edited(both.replace("82.2", "99.9")) and tables.edited("\\begin{tabular}")

# ---- in the editor: options, preview, save ----
pid = os.path.basename(run)
url = f"/api/projects/{pid}/live"
have = c.get(url).json()
assert [m["id"] for m in have["measures"]] == ["f1", "latency_ms"] and have["columns"]["dataset"] == ["notes", "charts"] and have["repeats"] == ["seed"]
bad = c.post(url + "/preview", json={"kind": "figure", "spec": {"measure": "f1"}})
assert bad.status_code == 422 and "where" in bad.json()["detail"]
assert c.post(url + "/preview", json={"kind": "figure", "spec": {"measure": "f1", "where": NOTES}}).json()["png"].startswith("iVBOR")
got = c.post(url, json={"kind": "figure", "spec": {"measure": "f1", "where": NOTES}, "name": "Main F1!", "caption": "F1 on the notes"}).json()
assert got["made"]["path"] == "figures/main-f1.figure.json" and got["version"] == 2
tex = read(run, "main.tex")
assert tex.index("More text.") < tex.index("\\begin{figure}[t]") < tex.index("\\section{Conclusion}") and "\\usepackage{graphicx}" in tex
assert "\\caption{F1 on the notes. Error bars are 95\\% confidence" in tex and "\\label{fig:main-f1}" in tex
t = c.post(url, json={"kind": "table", "spec": {"measures": ["f1"], "columns": "dataset"}, "name": "main", "caption": "All results.",
                      "file": "main.tex", "line": 5}).json()["made"]
tex = read(run, "main.tex")
assert tex.index("We compare models.") < tex.index("\\input{tables/main}") < tex.index("\\section{Results}") and "\\usepackage{booktabs}" in tex
assert "82.2 $\\pm$ 0.3" in read(run, "tables/main.tex")
workspace.compile_run(run)
assert "figures/main-f1.pdf" in SEEN and not workspace.load_state(run)["compile"]["missing"]
first = open(os.path.join(run, "paper", "figures", "main-f1.pdf"), "rb").read()
again = c.post(url, json={"kind": "figure", "spec": {"measure": "f1", "where": NOTES, "chart": "dot"}, "path": got["made"]["path"]}).json()
assert read(run, "main.tex") == tex and again["version"] == 4                    # a change keeps its place and caption
workspace.restore(run, 3)
workspace.compile_run(run)
assert open(os.path.join(run, "paper", "figures", "main-f1.pdf"), "rb").read() == first     # an old version brings its picture back
found = {x["status"] for x in vreport.verify_project(run)["claims"] if x["anchor"]["path"] == "tables/main.tex"}
assert found == {"derived"}, found                                               # the checker reads the written table, and agrees

# ---- a rerun: the text, the table and the figure change together, and back ----
prop = refresh.stage(run, "results.csv", rows(-0.03).encode())
assert not prop["figures"]                                                       # not "regenerate it yourself"
refresh.apply(run, prop["id"])
assert "0.792" in read(run, "main.tex") and "79.2 $\\pm$ 0.3" in read(run, "tables/main.tex")
workspace.compile_run(run)
assert open(os.path.join(run, "paper", "figures", "main-f1.pdf"), "rb").read() != first
refresh.undo(run, prop["id"])
workspace.compile_run(run)
assert "82.2 $\\pm$ 0.3" in read(run, "tables/main.tex") and open(os.path.join(run, "paper", "figures", "main-f1.pdf"), "rb").read() == first

# ---- results that changed without a refresh: the Issues tab says so and writes the table again ----
store = evidence.open_store(run)
store.import_table("results.csv", rows(0.05).encode(), store.get_source("results.csv")["mapping"], confirm=True)
listed = [i for i in workspace.list_issues(run)["issues"] if i["kind"] == "table"]
assert len(listed) == 1 and listed[0]["auto"] and listed[0]["file"] == "tables/main.tex"
workspace.fix(run, [listed[0]["id"]])
assert "87.2 $\\pm$ 0.3" in read(run, "tables/main.tex") and not [i for i in workspace.list_issues(run)["issues"] if i["kind"] == "table"]
workspace.save_file(run, "tables/main.tex", read(run, "tables/main.tex").replace("Dataset", "Data").replace("Fusion", "Ours"))
store.import_table("results.csv", rows().encode(), store.get_source("results.csv")["mapping"], confirm=True)
assert not [i for i in workspace.list_issues(run)["issues"] if i["kind"] == "table"]          # changed by hand: the author's now

# ---- a broken figure file is named, and stops nothing ----
workspace.new_file(run, "figures/odd.figure.json")
workspace.save_file(run, "figures/odd.figure.json", '{"measure": "speed"}')
record = workspace.compile_run(run)["compile"]
assert record["pdf"] and [p["file"] for p in record["problems"]] == ["figures/odd.figure.json"] and "speed" in record["problems"][0]["what"]

# ---- the chat can add them; the app writes the numbers ----
asked: list[str] = []


def chat(reply: str):
    def stream(self, model, system, user, temperature=0.7, history=(), on_text=None):
        asked.append(user)
        return reply
    llm.LLM.stream_chat = stream
    fresh = project()
    d = c.post(f"/api/projects/{os.path.basename(fresh)}/chat", json={"message": "Add a figure and a table of F1", "model": "x/y", "api_key": "k"}).json()
    return fresh, d["messages"][-1]


figure, table_ = json.dumps({"measure": "f1", "where": NOTES}), json.dumps({"measures": ["f1"], "columns": "dataset"})
fresh, said = chat("Added both.\n\n" + "".join(f"{p}\n<<<<<<< SEARCH\n=======\n{t}\n>>>>>>> REPLACE\n\n" for p, t in (
    ("figures/f1.figure.json", figure), ("tables/f1.table.json", table_)))
    + "main.tex\n<<<<<<< SEARCH\nMore text.\n=======\nMore text.\n\\includegraphics{figures/f1.pdf}\n\\input{tables/f1}\n>>>>>>> REPLACE\n")
assert "FIGURES AND TABLES FROM THE RESULTS" in asked[0] and "dataset: notes, charts" in asked[0]
assert "82.2 $\\pm$ 0.3" in read(fresh, "tables/f1.tex") and os.path.exists(os.path.join(fresh, "paper", "figures", "f1.pdf")), said
assert "number" not in said["text"].lower(), said["text"]                         # its numbers are the results', not the model's
_, said = chat("Added.\n\nfigures/f1.figure.json\n<<<<<<< SEARCH\n=======\n{\"measure\": \"speed\"}\n>>>>>>> REPLACE\n")
assert "no measure \"speed\"" in said["text"], said

# ---- the .zip: made from the results as they are now, also when the paper was never compiled ----
def zipped(run: str, anyway: bool = False) -> dict[str, bytes]:
    r = c.get(f"/api/projects/{os.path.basename(run)}/zip" + ("?anyway=true" if anyway else ""))
    assert r.status_code == 200, r.text
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        return {n: z.read(n) for n in z.namelist()}


run = project()
url = f"/api/projects/{os.path.basename(run)}"
c.post(url + "/live", json={"kind": "figure", "spec": {"measure": "f1", "where": NOTES}, "name": "f1", "caption": "F1."})
c.post(url + "/live", json={"kind": "table", "spec": {"measures": ["f1"], "columns": "dataset"}, "name": "t", "caption": "All."})
before = {p: read(run, p) for p in ("main.tex", "tables/t.tex")}
one = zipped(run)
assert one["figures/f1.pdf"].startswith(b"%PDF") and b"82.2" in one["tables/t.tex"]
store = evidence.open_store(run)
store.import_table("results.csv", rows(0.05).encode(), store.get_source("results.csv")["mapping"], confirm=True)
two = zipped(run)
assert two["figures/f1.pdf"] != one["figures/f1.pdf"] and b"87.2" in two["tables/t.tex"]
assert {p: read(run, p) for p in before} == before and not os.path.exists(os.path.join(run, "build", "export"))    # the project stays as it is
workspace.new_file(run, "figures/odd.figure.json")
workspace.save_file(run, "figures/odd.figure.json", '{"measure": "speed"}')
r = c.get(url + "/zip")
assert r.status_code == 409 and "Not exported" in r.json()["detail"] and "speed" in r.json()["detail"], r.text
assert b"87.2" in zipped(run, True)["tables/t.tex"]

# ---- captions: the author's text stays text ----
for said, written in (("95% recall & precision", "95\\% recall \\& precision"), ("Cost in $ per run_id #2", "Cost in \\$ per run\\_id \\#2"),
                      ("Already 95\\% \\& $x_1$", "Already 95\\% \\& $x_1$"), ("\\textbf{Best} of \\cite{a_b}", "\\textbf{Best} of \\cite{a_b}")):
    assert tables.caption(said) == written, (said, tables.caption(said))
run = project()
url = f"/api/projects/{os.path.basename(run)}/live"
for kind, spec in (("figure", {"measure": "f1", "where": NOTES}), ("table", {"measures": ["f1"], "columns": "dataset"})):
    assert c.post(url, json={"kind": kind, "spec": spec, "name": kind, "caption": "95% recall & precision"}).status_code == 200
assert read(run, "main.tex").count("\\caption{95\\% recall \\& precision. ") == 2, read(run, "main.tex")
kept = read(run, "main.tex")
r = c.post(url, json={"kind": "figure", "spec": {"measure": "f1", "where": NOTES}, "name": "open", "caption": "An \\emph{open brace"})
assert r.status_code == 422 and "brace" in r.json()["detail"] and read(run, "main.tex") == kept, r.text

# ---- another chart: the app's sentence in the caption follows, the author's words stay ----
def shown() -> str:
    text = read(run, "main.tex")
    return text[text.index("\\caption{"):text.index("\\label{fig:figure}")]


workspace.save_file(run, "main.tex", kept.replace("precision. Error bars", "precision (ours). Error bars", 1).replace("runs.}", "runs. See the text.}", 1))
assert "Error bars are 95\\%" in shown() and "(ours)" in shown()
grid = {"chart": "heatmap", "measure": "f1", "x": "dataset", "color": "model"}
assert c.post(url, json={"kind": "figure", "spec": grid, "path": "figures/figure.figure.json"}).status_code == 200
assert "rror bars" not in shown() and "Each cell shows F1" in shown() and shown().startswith("\\caption{95\\% recall \\& precision (ours). "), shown()
# changed in the file itself: the Issues tab says so and writes the sentence again
workspace.save_file(run, "figures/figure.figure.json", json.dumps({"measure": "f1", "where": NOTES}))
found = [i for i in workspace.list_issues(run)["issues"] if i["kind"] == "live_caption"]
assert len(found) == 1 and found[0]["auto"], found
workspace.fix(run, [found[0]["id"]])
assert "Error bars are 95\\%" in shown() and "Each cell" not in shown() and "(ours)" in shown()
assert not [i for i in workspace.list_issues(run)["issues"] if i["kind"] == "live_caption"]
# the author's own sentence about error bars is theirs: it is reported, not changed
workspace.save_file(run, "main.tex", read(run, "main.tex").replace(shown(), "\\caption{Our error bars show the spread.}"))
c.post(url, json={"kind": "figure", "spec": grid, "path": "figures/figure.figure.json"})
found = [i for i in workspace.list_issues(run)["issues"] if i["kind"] == "live_caption"]
assert "Our error bars show the spread." in shown() and len(found) == 1 and not found[0]["auto"], (shown(), found)

# ---- what the author wrote is never taken for the app's sentence, however it ends ----
run = project()
url = f"/api/projects/{os.path.basename(run)}"
MEAN = "Mean $\\pm$ standard deviation over 5 seeds. Bold: the best value and those within the variation between runs (t-test, $p \\geq 0.05$)."
for spec in ({"measures": ["f1", "latency_ms"], "where": NOTES}, {"measures": ["f1"], "columns": "dataset"}, {"measures": ["f1"], "where": NOTES}):
    shows = "Each cell shows F1 (\\%), higher is better. " if spec.get("columns") else ""
    for said in ("Results on notes for F1.", "F1.", "F1", "Which model has the best F1? F1.", "We report the mean. F1, higher is better.", "Model A vs. F1.",
                 "Results on notes for F1 (in percent).", "Latency (ms).", "Here Error bars are one standard deviation."):
        c.post(url + "/live", json={"kind": "table", "spec": spec, "name": "cap", "caption": said})
        path = [p for p in workspace.project._snapshot(run) if p.endswith(".table.json")][-1]
        want = f"\\caption{{{said.rstrip('.')}. {shows}{MEAN}}}"
        assert want in read(run, "main.tex"), (said, read(run, "main.tex"))
        assert want.encode() in zipped(run)["main.tex"], (said, spec, zipped(run)["main.tex"].decode())
        # also when the table changes: only the app's part is another one
        other = {"measures": ["f1"], "columns": "dataset"} if not shows else {"measures": ["f1"], "where": NOTES}
        c.post(url + "/live", json={"kind": "table", "spec": other, "path": path})
        now = "" if shows else "Each cell shows F1 (\\%), higher is better. "
        assert f"\\caption{{{said.rstrip('.')}. {now}Mean" in read(run, "main.tex"), (said, read(run, "main.tex"))
        workspace.restore(run, 1)

# ---- no results: nothing to draw from, and pictures that are there stay ----
empty = project("")
assert c.post(f"/api/projects/{os.path.basename(empty)}/live/preview", json={"kind": "figure", "spec": {}}).status_code == 409
os.makedirs(os.path.join(empty, "paper", "figures"))
for name, data in (("a.figure.json", b'{"measure": "f1"}'), ("a.pdf", b"%PDF kept")):
    with open(os.path.join(empty, "paper", "figures", name), "wb") as f:
        f.write(data)
assert not workspace.compile_run(empty)["compile"]["problems"] and open(os.path.join(empty, "paper", "figures", "a.pdf"), "rb").read() == b"%PDF kept"
print("ALL LIVE FIGURE AND TABLE TESTS PASSED")
