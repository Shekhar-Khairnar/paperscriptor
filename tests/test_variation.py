"""Is a difference larger than the variation between repeated runs? Offline.
Run: python tests/test_variation.py"""
import os
import sys
import tempfile
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from paperscriptor import config, evidence, pipeline, workspace  # noqa: E402
from paperscriptor.evidence.ingestion import parse  # noqa: E402
from paperscriptor.evidence.mapping import guess_mapping  # noqa: E402
from paperscriptor.verification import report as vreport, variation  # noqa: E402

config.RUNS_DIR = tempfile.mkdtemp()

# ---- the t distribution, against printed tables ----
for df, t in ((1, 12.706), (4, 2.776), (9, 2.262), (30, 2.042), (1000, 1.962)):
    assert abs(variation.p_value(t, df) - 0.05) < 2e-4 and abs(variation.critical(df) - t) < 2e-3, (df, t)
assert abs(variation.p_value(2.0, 10) - 0.07339) < 1e-4 and variation.p_value(0, 5) == 1
assert variation.spread_of("f1_std") == variation.spread_of("std_f1") == "f1" and variation.spread_of("standard") is None


def project(rows: str, sentences: str, name: str = "results.csv") -> str:
    """A project whose results are these rows, with the column mapping guessed as in the app."""
    run = os.path.join(config.RUNS_DIR, f"20990101-000000-{uuid.uuid4().hex[:8]}")
    os.makedirs(os.path.join(run, "paper"))
    with open(os.path.join(run, "paper", "main.tex"), "w", encoding="utf-8") as f:
        f.write("\\documentclass{article}\n\\begin{document}\n\\section{Results}\n" + sentences + "\n\\end{document}\n")
    workspace.load_state(run, "main.tex")
    if rows:
        head = parse(rows.encode(), "csv", None)
        mapping, _ = guess_mapping(head.headers, head.sample_rows)
        evidence.open_store(run).import_table(name, rows.encode(), mapping.to_json(), confirm=True)
    return run


def only(run: str, kind: str) -> dict:
    found = [c for c in vreport.verify_project(run)["claims"] if c["type"] == kind]
    assert len(found) == 1, found
    return found[0]


def seeds(**models) -> str:
    return "model,seed,metric,value,unit\n" + "".join(
        f"{m},{i},f1,{v:.3f},fraction\n" for m, values in models.items() for i, v in enumerate(values, 1))


WINS = "The fusion model outperforms the baseline in F1."
CLEAR = seeds(fusion=(.820, .824, .818, .822, .826), baseline=(.780, .786, .779, .781, .784))
NOISE = seeds(fusion=(.820, .790, .835, .801, .812), baseline=(.811, .806, .799, .818, .802))

# ---- repeated runs ----
c = only(project(CLEAR, WINS), "comparison")
assert c["status"] == "derived" and "5 seeds" in c["explanation"] and "paired t-test, p < 0.001" in c["explanation"], c
assert len(c["evidence"]) == 10
noisy = project(NOISE, WINS)
c = only(noisy, "comparison")
assert (c["status"], c["reason"]) == ("review", "within_variation") and "interval -0." in c["explanation"], c
c = only(project(seeds(fusion=(.7, .71), baseline=(.8, .81)), WINS), "comparison")
assert c["reason"] == "comparison_contradicted"                                     # chance never hides an error
other = CLEAR.replace("baseline,1", "baseline,11").replace("baseline,2", "baseline,12")
assert "Welch" in only(project(other, WINS), "comparison")["explanation"]           # not the same seeds: not paired
same = only(project(seeds(fusion=(.82, .83), baseline=(.80, .81)), WINS), "comparison")
assert same["status"] == "derived"                                                  # the same step in every seed

# "significantly" needs a test: the runs give one
c = only(project(CLEAR, "The fusion model significantly outperforms the baseline in F1."), "comparison")
assert c["status"] == "derived", c
c = only(project(NOISE, "The fusion model significantly outperforms the baseline in F1."), "comparison")
assert c["reason"] == "within_variation"
single = "model,metric,value,unit\nfusion,f1,0.82,fraction\nbaseline,f1,0.78,fraction\n"
c = only(project(single, "The fusion model significantly outperforms the baseline in F1."), "comparison")
assert c["reason"] == "significance_without_test"
assert only(project(single, WINS), "comparison")["reason"] == "comparison_supported"

# ---- a number of repeated runs is their mean, not the best one ----
for value, status, reason in (("0.822", "derived", "mean_of_runs"), ("82.2\\%", "derived", "mean_of_runs"),
                              ("0.826", "review", "best_of_runs"), ("0.790", "review", "not_mean_of_runs")):
    c = only(project(CLEAR, f"The fusion model reaches an F1 of {value}."), "value")
    assert (c["status"], c["reason"]) == (status, reason), (value, c)
assert only(project(CLEAR, "With seed 2, the fusion model reaches an F1 of 0.824."), "value")["status"] == "direct"
two = CLEAR.replace("model,seed", "model,split,seed").replace("fusion,", "fusion,test,").replace("baseline,", "baseline,test,")
two += "fusion,validation,1,f1,0.9,fraction\n"
assert only(project(two, "The fusion model reaches an F1 of 0.822."), "value")["reason"] == "ambiguous_context"

# ---- a table in percent, with its caption in another file ----
def cells(head: str, a: str, b: str, caption: str = "F1 on the test set.") -> set:
    run = project(single, "\\begin{table}\\caption{" + caption + "}\n\\input{tables/main}\n\\end{table}\n")
    os.makedirs(os.path.join(run, "paper", "tables"))
    with open(os.path.join(run, "paper", "tables", "main.tex"), "w", encoding="utf-8") as f:
        f.write("\\begin{tabular}{lc}\nModel & " + head + " \\\\\nFusion & " + a + " \\\\\nBaseline & " + b + " \\\\\n\\end{tabular}\n")
    return {c["status"] for c in vreport.verify_project(run)["claims"] if c["anchor"]["path"] == "tables/main.tex"}


assert cells("Score", "82.0", "78.0") == cells("F1 (\\%)", "82", "78", "Results.") == cells("Score", "0.82", "0.78") == {"direct"}
assert cells("Score", "92.0", "88.0") == cells("F1 (\\%)", "0.82", "0.78") == {"contradicted"}
assert cells("Score", "82.0", "78.0", "Results.") == set()                          # no measure named anywhere

# ---- a mean and its spread, without the runs ----
for rows in ("model,f1,f1_std\nfusion,0.815,0.012\nbaseline,0.809,0.010\n",
             "model,metric,value,std\nfusion,f1,0.815,0.012\nbaseline,f1,0.809,0.010\n",
             "model,metric,aggregation,value\nfusion,f1,mean,0.815\nfusion,f1,std,0.012\nbaseline,f1,mean,0.809\nbaseline,f1,std,0.010\n"):
    c = only(project(rows, WINS), "comparison")
    assert c["reason"] == "within_variation" and "(0.006)" in c["explanation"] and "(0.012)" in c["explanation"], c
    assert only(project(rows, "The fusion model reaches an F1 of 0.815."), "value")["status"] == "direct"
wide_gap = "model,f1,f1_std\nfusion,0.915,0.012\nbaseline,0.809,0.010\n"
assert only(project(wide_gap, WINS), "comparison")["status"] == "derived"

# ---- the paper's own table, with no results file ----
TABLE = """\\begin{table}
\\caption{Results on the test set.}
\\begin{tabular}{lc}
Model & F1 \\\\
Fusion & 81.5 $\\pm$ 1.2 \\\\
Baseline & 80.9 $\\pm$ 1.0 \\\\
\\end{tabular}
\\end{table}
"""
own = project("", TABLE + WINS)
found = [c for c in vreport.verify_project(own)["claims"] if c["reason"] == "within_variation"]
assert len(found) == 1 and found[0]["status"] == "review" and "(0.6)" in found[0]["explanation"], found
assert not [c for c in vreport.verify_project(project("", TABLE.replace("81.5", "91.5") + WINS))["claims"] if c["reason"] == "within_variation"]

# ---- it reaches the Issues list and TODO.md ----
listed = [i for i in workspace.list_issues(noisy)["issues"] if i["kind"] == "chance"]
assert len(listed) == 1 and listed[0]["level"] == "should" and listed[0]["line"] == 4 and listed[0]["tab"] == "evidence"
job = type("J", (), {"log": lambda self, m: None})()
found = pipeline.results_check(noisy, job)
assert len(found["chance"]) == 1 and "can be chance" in pipeline.add_contradictions("x\n## Always\n", found)
# ---- an ablation is its own model, however the sentence puts it ----
FULL = "model,split,f1\nfusion,test,0.820\nbaseline,test,0.780\n"
SAYS = ("Without the gate, fusion has a test F1 of 0.803.", "Fusion without the gate has a test F1 of 0.803.", "Without the gate, our model has a test F1 of 0.803.",
        "Fusion has a test F1 of 0.820, compared with 0.803 without the gate.")
for name in ("fusion without gate", "fusion w/o gate", "fusion_no_gate", "fusion (no gate)"):
    for text in SAYS:
        got = [c for c in vreport.verify_project(project(FULL + name + ",test,0.803\n", text))["claims"] if c["type"] == "value"]
        assert got[-1]["status"] == "direct" and got[-1]["context"]["model"] == name, (name, text, got)
    wrong = only(project(FULL + name + ",test,0.803\n", SAYS[0].replace("0.803", "0.900")), "value")
    assert wrong["status"] == "contradicted", wrong
for text in SAYS + ("Fusion has a test F1 of 0.820. Without the gate, fusion has a test F1 of 0.803.",):      # results without the ablation: a question, not an error
    got = [c for c in vreport.verify_project(project(FULL, text))["claims"] if c["type"] == "value"]
    assert got[-1]["status"] == "review" and not [c for c in got if c["status"] == "contradicted"], (text, got)
assert only(project(FULL, "Fusion has a test F1 of 0.900."), "value")["status"] == "contradicted"
ablation = "\\begin{table}\n\\caption{Test F1.}\n\\begin{tabular}{lc}\nModel & F1 \\\\\nFusion & 0.820 \\\\\nFusion w/o gate & 0.803 \\\\\n\\end{tabular}\n\\end{table}\n"
got = vreport.verify_project(project(FULL, ablation + SAYS[0]))["claims"]
assert not [c for c in got if c["status"] == "contradicted"], got
# ---- the level of an interval and the number of runs aren't results ----
SEEDS = "model,seed,f1\n" + "".join(f"{m},{i},{v}\n" for m, vs in (("fusion", (.81, .82, .83)), ("baseline", (.77, .78, .79))) for i, v in enumerate(vs, 1))
for text in ("Test F1 by model. Error bars are 95\\% confidence intervals of the mean F1 over 3 seeds.", "The F1 of fusion has a 95\\% CI over 2 runs."):
    assert vreport.verify_project(project(SEEDS, text))["claims"] == [], text
[c] = vreport.verify_project(project(SEEDS, "We report the mean F1 of fusion over 10 seeds."))["claims"]
assert c["status"] == "review" and c["reported"]["text"] == "10" and c["context"]["metric"] == "seeds" and c["reason"] == "fewer_runs", c
print("ALL VARIATION TESTS PASSED")
