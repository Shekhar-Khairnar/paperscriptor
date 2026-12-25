"""Which experiments does the paper still need? From the results (no model) and with a fake model. Offline.
Run: python tests/test_gaps.py"""
import contextlib
import csv
import io
import json
import os
import sys
import tempfile
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fastapi.testclient import TestClient  # noqa: E402

from paperscriptor import cli, config, evidence, latex, llm, server, workspace  # noqa: E402
from paperscriptor.workspace import gaps  # noqa: E402

config.RUNS_DIR = tempfile.mkdtemp()
latex.engine = lambda: None
c = TestClient(server.app)
DOC = """\\documentclass{article}
\\begin{document}
\\begin{abstract}We present Fusion. It is robust to noisy
input and works on any language.\\end{abstract}
\\section{Experiments}
We compare Fusion with BERT and LSTM on MNLI and QNLI. Our gate is what makes Fusion strong, and it runs in real time on a phone.
We tested English only, which is a limitation. """ + "The rest of this text describes the setup of the experiments in detail. " * 5 + """
\\section{Conclusion}
Fusion is better.
\\bibliography{refs}
Our gate is what
\\end{document}
"""


def project(name, results, doc=DOC, file="results.csv"):
    pid = f"20990109-{uuid.uuid4().int % 1000000:06d}-{uuid.uuid4().hex[:8]}"
    run = os.path.join(config.RUNS_DIR, pid)
    os.makedirs(os.path.join(run, "paper"))
    with open(os.path.join(run, "paper", "main.tex"), "w", encoding="utf-8") as f:
        f.write(doc)
    workspace.load_state(run, "main.tex")
    if results:
        evidence.open_store(run).import_table(file, results)
    return pid, run


def rows_of(plan):
    return list(csv.DictReader(io.StringIO(plan["text"]), delimiter="\t" if plan["name"].endswith("tsv") else ","))


def kinds(run):
    return {g["kind"]: g for g in gaps.view(run)["gaps"]}


HEAD = "model,dataset,split,seed,metric,value,note\n"


def table(entries):
    return HEAD + "".join(f"{m},{d},test,{s},{k},0.{70 + i % 20},x\n" for i, (m, d, s, k) in enumerate(entries))


# ---- a complete grid with enough seeds has no gaps ----
FULL = [(m, d, s, k) for m in ("Fusion", "BERT", "LSTM") for d in ("MNLI", "QNLI") for s in (1, 2, 3) for k in ("f1", "accuracy")]
_, run = project("full", table(FULL))
assert gaps.view(run)["gaps"] == [], gaps.view(run)["gaps"]
assert gaps.plan(run) == []

# ---- a model without a dataset, one without a measure, an ablation, uneven seeds ----
entries = [e for e in FULL if e[:2] != ("LSTM", "QNLI") and not (e[0] == "BERT" and e[3] == "accuracy") and not (e[0] == "BERT" and e[2] == 3)]
pid, run = project("holes", table([*entries, *(("Fusion w/o gate", "MNLI", s, "f1") for s in (1, 2, 3))]))
seen = kinds(run)
assert "LSTM has no results on QNLI" in seen["hole"]["what"] and seen["hole"]["rows"] == 3, seen["hole"]
assert "BERT has no Accuracy on MNLI" in seen["measure"]["what"], seen["measure"]
assert "different numbers of runs: BERT 2" in seen["repeats"]["what"], seen["repeats"]["what"]
assert not any("w/o" in g["what"] for g in gaps.view(run)["gaps"] if g["kind"] in ("hole", "measure")), "an ablation needs one dataset only"
[p] = gaps.plan(run)
rows = rows_of(p)
assert p["name"] == "to-run-results.csv" and p["text"].startswith(HEAD) and all(r["value"] == "" for r in rows) and p["rows"] == len(rows)
assert {(r["model"], r["dataset"], r["seed"]) for r in rows if r["model"] == "LSTM"} == {("LSTM", "QNLI", s) for s in "123"}
assert {(r["dataset"], r["seed"]) for r in rows if r["model"] == "BERT" and r["metric"] == "f1"} == {("MNLI", "3"), ("QNLI", "3")}
assert len({tuple(r.items()) for r in rows}) == len(rows), "each run once"

# the plan, filled in and added to the results file, closes the gaps
done = table([*entries, *(("Fusion w/o gate", "MNLI", s, "f1") for s in (1, 2, 3))]) + "".join(
    ",".join(r[h] or "0.81" if h == "value" else r[h] for h in HEAD.strip().split(",")) + "\n" for r in rows)
evidence.open_store(run).import_table("results.csv", done)
left = gaps.view(run)["gaps"]
assert not [g for g in left if g["kind"] in ("hole", "repeats")], [g["what"] for g in left]

# ---- one value per model: no way to tell chance; the plan adds a seed column ----
_, run = project("single", "model,dataset,metric,value\nFusion,MNLI,f1,0.82\nBERT,MNLI,f1,0.78\n")
one = kinds(run)["repeats"]
assert "one value for each model" in one["what"] and one["rows"] == 6
[p] = gaps.plan(run)
assert p["text"].splitlines()[0] == "model,dataset,metric,value,seed" and {r["seed"] for r in rows_of(p)} == {"1", "2", "3"}
# averages with a spread say enough
_, run = project("spread", "model,dataset,metric,value,std\nFusion,MNLI,f1,0.82,0.01\nBERT,MNLI,f1,0.78,0.01\n")
assert gaps.view(run)["gaps"] == [], gaps.view(run)["gaps"]
# folds can't be added: two models with the same five are fine
_, run = project("folds", "model,dataset,fold,metric,value\n" + "".join(f"{m},MNLI,{f},f1,0.8{f}\n" for m in ("Fusion", "BERT") for f in range(1, 3)))
assert gaps.view(run)["gaps"] == [], gaps.view(run)["gaps"]
# one model alone is no comparison
_, run = project("alone", "model,dataset,metric,value\nFusion,MNLI,f1,0.82\nFusion,QNLI,f1,0.8\n")
assert gaps.view(run)["gaps"] == []

# ---- a wide file, with a column that describes the model (its size) ----
wide = "model,dataset,params_m,seed,f1,accuracy\n" + "".join(
    f"{m},{d},{n},{s},0.8,{'' if m == 'BERT' else '0.9'}\n" for m, n in (("Fusion", 12), ("BERT", 110), ("LSTM", 5)) for d in ("MNLI", "QNLI") for s in (1, 2, 3)
    if (m, d) != ("LSTM", "QNLI"))
_, run = project("wide", wide)
run_store = evidence.open_store(run)
m = run_store.list_sources()[0]["mapping"]
m = {**m, "metrics": {"f1": "f1", "accuracy": "accuracy"}, "extra_dimensions": {"params_m": "params_m"}}
run_store.set_mapping("results.csv", m)
seen = kinds(run)
assert "LSTM has no results on QNLI" in seen["hole"]["what"] and "BERT has no Accuracy" in seen["measure"]["what"], seen
[p] = gaps.plan(run)
assert p["text"] == "model,dataset,params_m,seed,f1,accuracy\n" + "".join(f"LSTM,QNLI,5,{s},,\n" for s in "123"), p["text"]

# ---- results the paper never mentions ----
_, run = project("silent", table([*FULL, *((m, "SNLI", s, k) for m in ("Fusion", "BERT", "LSTM") for s in (1, 2, 3) for k in ("f1", "accuracy"))]))
assert "has results for SNLI, but the paper never mentions it" in kinds(run)["unnamed"]["what"]
# names of its own ("proposed" for Fusion): nothing can be said about what is mentioned
_, run = project("names", table([({"Fusion": "ours_v2", "BERT": "b1", "LSTM": "b2"}[m], "MNLI", s, k) for m, d, s, k in FULL if d == "MNLI"]))
assert "unnamed" not in kinds(run)

# ---- what a model finds: only with the paper's own words ----
PROMPTS: list[str] = []
ANSWER = {"gaps": [
    {"claim": "Our gate is what makes Fusion strong", "missing": "The gate is never removed.", "experiment": "Train Fusion without the gate.", "effort": "training",
     "rows": [{"model": "Fusion w/o gate", "dataset": "MNLI", "metric": "f1"}, {"model": "Fusion w/o gate", "dataset": "QNLI", "metric": "f1"}], "instead": "We believe that the gate helps Fusion."},
    {"claim": "It is robust to noisy input", "missing": "No noise test.", "experiment": "Add noise.", "effort": "evaluation", "rows": [], "instead": "It loses 3 points on noisy input."},
    {"claim": "it cures all diseases of the world", "missing": "x", "experiment": "y"},
    {"claim": "Fusion with BERT and LSTM", "missing": "", "experiment": "y"}, "junk",
    {"claim": "We compare Fusion with BERT", "missing": "Known.", "experiment": "None.", "effort": "years", "rows": [{"model": "bert", "dataset": "mnli", "metric": "f1"}, {"dataset": "x"}]}]}


def fake(self, model, system, prompt, **kw):
    PROMPTS.append(prompt)
    return json.dumps(ANSWER)


llm.LLM.chat = fake
pid, run = project("model", table(FULL))
url = f"/api/projects/{pid}"
r = c.post(url + "/gaps", json={"model": "ollama/fake:1b"})
assert r.status_code == 200, r.text
d = r.json()
by = {g["claim"]: g for g in d["gaps"]}
assert len(by) == 3 and d["checked"] and d["open"] == 3, list(by)
gate = by["Our gate is what makes Fusion strong"]
assert (gate["file"], gate["line"], gate["status"], gate["rows"], gate["effort"]) == ("main.tex", 6, "open", 2, "training"), gate
noise = by["It is robust to noisy input"]
assert noise["line"] == 3 and noise["instead"] == "", "a claim over two lines is found; a number of the model's own is dropped"
assert by["We compare Fusion with BERT"]["status"] == "have" and by["We compare Fusion with BERT"]["effort"] == ""
assert d["gaps"][0]["status"] == "have", "results that wait for the paper come first"
assert "Fusion | MNLI (" not in PROMPTS[0] and "results.csv: Fusion | MNLI | f1, accuracy | 3 run(s)" in PROMPTS[0], PROMPTS[0][:600]
assert "\\end{document}" not in PROMPTS[0] and "We tested English only" in PROMPTS[0]
assert "for example: \"We believe that the gate helps Fusion.\"" in gate["tell"] and "Don't invent" in gate["tell"]
[p] = c.get(url + "/gaps/plan").json()["files"]
assert [(x["model"], x["dataset"], x["split"], x["value"]) for x in rows_of(p)] == [("Fusion w/o gate", "MNLI", "test", ""), ("Fusion w/o gate", "QNLI", "test", "")], p["text"]

# not needed, and back
d = c.put(f"{url}/gaps/{gate['id']}", json={"skip": True}).json()
assert d["open"] == 2 and d["rows"] == 0 and d["gaps"][-1]["status"] == "skipped" and c.get(url + "/gaps/plan").json()["files"] == []
assert c.put(f"{url}/gaps/{gate['id']}", json={"skip": False}).json()["open"] == 3
assert c.put(f"{url}/gaps/nothing", json={}).status_code == 404
assert c.get(url + "/issues").json()["gaps"]["open"] == 3

# the results arrive: the gap says so. The author rewords the claim: the gap is gone.
evidence.open_store(run).import_table("results.csv", table([*FULL, *(("Fusion w/o gate", x, s, "f1") for x in ("MNLI", "QNLI") for s in (1, 2, 3))]))
assert {g["claim"]: g["status"] for g in gaps.view(run)["gaps"]}["Our gate is what makes Fusion strong"] == "have"
with open(os.path.join(run, "paper", "main.tex"), "w", encoding="utf-8") as f:
    f.write(DOC.replace("Our gate is what makes", "The gate may make"))
assert "Our gate is what makes Fusion strong" not in {g["claim"] for g in gaps.view(run)["gaps"]}

# without results the model still reads the paper, and its plan is a plain table
pid, run = project("bare", None)
d = c.post(f"/api/projects/{pid}/gaps", json={"model": "ollama/fake:1b"}).json()
assert not d["results"] and "none added to this project" in PROMPTS[-1] and d["open"] == 3
[p] = gaps.plan(run)
assert p["name"] == "to-run-results.csv" and p["text"].splitlines()[:2] == ["model,dataset,metric,value", "Fusion w/o gate,MNLI,f1,"], p
pid, _ = project("empty", None, "\\documentclass{article}\\begin{document}Hi.\\end{document}")
assert c.post(f"/api/projects/{pid}/gaps", json={"model": "ollama/fake:1b"}).status_code == 409

# ---- the command line ----
with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
    code = cli.main(["gaps", os.path.basename(run), "--model", "ollama/fake:1b", "--json", "--plan", os.path.join(config.RUNS_DIR, "plan")])
assert code == 0 and json.loads(out.getvalue())["open"] == 3 and os.path.exists(os.path.join(config.RUNS_DIR, "plan", "to-run-results.csv"))
n = len(PROMPTS)
with contextlib.redirect_stdout(io.StringIO()) as out:
    assert cli.main(["gaps", os.path.basename(run), "--no-model"]) == 0
assert len(PROMPTS) == n and "3 missing." in out.getvalue(), out.getvalue()
print("ALL GAP TESTS PASSED")
