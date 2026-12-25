"""M3 consistency: the parts of one manuscript checked against each other and against its own tables, with no
results file needed. Uses tests/fixtures/consistency_demo (a correct paper and a copy with one planted error of each
kind) and tests/fixtures/evidence_demo. Offline.
Run: python tests/test_consistency.py"""
import os
import shutil
import sys
import tempfile
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from paperscriptor import config, evidence, pipeline, workspace  # noqa: E402
from paperscriptor.verification import report as vreport  # noqa: E402
from paperscriptor.verification.consistency import Sections, check_consistency  # noqa: E402
from paperscriptor.verification.extract import scan_project, scan_text  # noqa: E402
from paperscriptor.verification.numerical import Evidence, check_scan  # noqa: E402

config.RUNS_DIR = tempfile.mkdtemp()
HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixtures", "consistency_demo")
EV_FIX = os.path.join(HERE, "fixtures", "evidence_demo")


def findings(paper=None, text=None):
    scan = scan_project(paper, "main.tex") if paper else scan_text(text, "main.tex")
    ev = Evidence([])
    return check_consistency(scan, ev, check_scan(scan, ev))


def doc(body: str) -> str:
    return "\\documentclass{article}\n\\begin{document}\n" + body + "\n\\end{document}\n"


def project(src: str, results: str | None = None) -> str:
    run = os.path.join(config.RUNS_DIR, f"20990101-{uuid.uuid4().hex[:6]}-{uuid.uuid4().hex[:8]}")
    shutil.copytree(src, os.path.join(run, "paper"))
    os.makedirs(os.path.join(run, "workspace"))
    workspace.load_state(run, "main.tex")
    if results:
        import json
        mapping = json.load(open(os.path.join(EV_FIX, "mapping.json"), encoding="utf-8"))
        data = open(os.path.join(EV_FIX, results), "rb").read()
        evidence.open_store(run).import_table("results.csv", data, mapping, confirm=True)
    return run


# ---------------------------------------------------------------- 1. the correct papers: nothing to report
assert findings(os.path.join(FIX, "paper")) == []
assert findings(os.path.join(EV_FIX, "paper")) == []   # "validation F1 0.870" is never compared with the test column

# two rows of a table are two models, also when the results know neither name
table = doc("\\section{Results}\n\\begin{table}\\caption{Test F1.}\\begin{tabular}{lc}\nModel & Test F1 \\\\\nAlpha & 0.780 \\\\\nBeta & 0.820 \\\\\n\\end{tabular}\\end{table}")
scan = scan_text(table, "main.tex")
store = evidence.open_store(tempfile.mkdtemp())
store.import_table("r.csv", "model,split,metric,value\nGamma,test,f1,0.7\nDelta,test,f1,0.6\n")
ev = Evidence(store.observations())
assert check_consistency(scan, ev, check_scan(scan, ev)) == []
# and a row the results don't know isn't wrong because the only result, of another model, has another value
store = evidence.open_store(tempfile.mkdtemp())
store.import_table("r.csv", "model,split,metric,value\nBeta,test,f1,0.83\n")
assert [(c["status"], c["reason"]) for c in check_scan(scan, Evidence(store.observations()))] == [("review", "no_matching_observation"), ("contradicted", "value_mismatch")]

# ---------------------------------------------------------------- 2. one planted error of each kind
got = findings(os.path.join(FIX, "broken"))
seen = {(f["kind"], f["reason"], f["anchor"]["text"]): f for f in got}
planted = [
    ("table", "table_mismatch", "0.860"),                      # abstract against the results table
    ("superiority", "superiority_contradicted", "outperforms all baselines"),   # Ranker has the better MAE
    ("count", "stage_order", "112"),                           # more analyzed than randomized
    ("count", "inconsistent_count", "10"),                     # 10-fold in Results, 5-fold twice elsewhere
    ("direction", "direction_from_to", "lowers"),              # "lowers MAE from 2.85 to 3.10"
    ("direction", "direction_wrong", "higher is better"),      # for MAE
    ("value", "inconsistent_value", "0.818"),                  # Discussion against Results (no table row)
    ("setting", "inconsistent_setting", None),                 # learning rate 3e-4 against 1e-3
    ("dataset", "dataset_name_variants", "ToyReviews2"),       # against ToyReviews-2
]
for kind, reason, text in planted:
    hit = [f for f in got if f["kind"] == kind and f["reason"] == reason
           and (text is None or f["anchor"]["text"] == text)]
    assert hit, (kind, reason, text, [(f["kind"], f["reason"], f["anchor"]["text"]) for f in got])
extra = [f for f in got if not any(f["kind"] == k and f["reason"] == r and (t is None or f["anchor"]["text"] == t)
                                   for k, r, t in planted)]
# the only other finding is real: the swapped "from 2.85 to 3.10" also gives gated fusion an MAE the table lacks
assert [(f["kind"], f["anchor"]["text"]) for f in extra] == [("table", "3.10")], extra
f = seen[("table", "table_mismatch", "0.860")]
assert f["status"] == "contradicted" and f["anchor"]["section"] == "Abstract" and f["mentions"][0]["text"] == "0.840"
assert f["mentions"][0]["where"] == "table" and f["mentions"][0]["section"] == "Results"
assert f["anchor"]["path"] == "main.tex" and f["anchor"]["line"] == 8 and f["anchor"]["len16"] == 5
assert "Abstract" not in seen[("value", "inconsistent_value", "0.818")]["anchor"]["section"]
assert seen[("value", "inconsistent_value", "0.818")]["anchor"]["section"] == "Discussion"
assert seen[("dataset", "dataset_name_variants", "ToyReviews2")]["status"] == "review"
assert all(f["claim_id"].startswith("k_") and f["type"] == "consistency" for f in got)
assert len({f["claim_id"] for f in got}) == len(got)

# sections follow \input and \appendix
scan = scan_project(os.path.join(FIX, "broken"), "main.tex")
sec = Sections(scan)
results = scan.files["sections/results.tex"]
assert sec.at("sections/results.tex", results.index("Gated fusion reaches")) == "Results"
assert sec.at("sections/results.tex", results.index("With a validation")) == "Discussion"
assert sec.at("main.tex", scan.files["main.tex"].index("The learning rate is")) == "Appendix: Training details"
assert sec.at("main.tex", scan.files["main.tex"].index("On the ToyReviews")) == "Abstract"

# ---------------------------------------------------------------- 3. what must not be reported
quiet = [
    # different stages and groups are different counts
    "We enrolled 120 participants. In total, 112 participants were analyzed.",
    "The splits contain 18,000 training cases and 3,600 validation cases, for 21,600 cases in total.",
    "Each class has 1,200 examples per class in the corpus. The corpus contains 28,800 examples.",
    # training and inference settings; a sweep is not a setting
    "Training uses a batch size of 128. Inference uses a batch size of 1.",
    "We searched the learning rate over 0.001 or 0.0001. The learning rate is 0.001.",
    # a correct improvement, and a decrease said as a decrease
    "Fusion improves MAE from 3.10 to 2.85. The loss decreases from 0.9 to 0.4.",
    # different datasets, not two spellings of one
    "We use the CIFAR-10 dataset and the CIFAR-100 dataset.",
    # a negated claim and a cited one
    "Our model does not achieve state-of-the-art results. Prior work reports state-of-the-art results \\cite{x}.",
]
for body in quiet:
    out = findings(text=doc(body))
    assert out == [], (body, [(f["kind"], f["anchor"]["text"], f["message"]) for f in out])

# the spread, units and names next to a table are not results
table = ("\\begin{table}\\caption{Test results.}\\begin{tabular}{lcc}\\toprule Model & Micro-F1 & AUROC \\\\ \\midrule "
         "Rules & 71.4 & 0.802 \\\\ DistilBERT & 85.2 $\\pm$ 0.6 & 0.931 $\\pm$ 0.004 \\\\ \\bottomrule"
         "\\end{tabular}\\end{table}\n")
body = ("DistilBERT reaches 85.2 $\\pm$ 0.6 micro-F1 and 0.931 $\\pm$ 0.004 AUROC at 94 ms per 60-second window on an "
        "8-core CPU, at 2,310 ms for the 7B model.\n" + table)
assert findings(text=doc(body)) == [], findings(text=doc(body))
wrong = findings(text=doc(body.replace("reaches 85.2", "reaches 86.2", 1)))
assert [(f["kind"], f["anchor"]["text"]) for f in wrong] == [("table", "86.2")], wrong

# differences, names and settings beside the table are not results either
for line in ("The gap over Rules is +16.7 micro-F1.", "Shared pooling costs 2.5 micro-F1 points and 1.5 AUROC points.",
             "DistilBERT is 2.4 points higher than Rules.", "On Blur-3 the micro-F1 of DistilBERT drops; at "
             "$\\sigma=2.0$ the AUROC of DistilBERT falls.", "Fusion improves micro-F1 from 71.4 to 85.2."):
    out = findings(text=doc(line + "\n" + table))
    assert out == [], (line, [(f["kind"], f["anchor"]["text"], f["message"]) for f in out])

# rules that fire on their own
one = findings(text=doc("Fusion improves MAE from 2.85 to 3.10."))
assert [(f["reason"], f["anchor"]["text"]) for f in one] == [("direction_from_to", "improves")], one
one = findings(text=doc("We report accuracy (lower is better)."))
assert [f["reason"] for f in one] == ["direction_wrong"], one
one = findings(text=doc("We enrolled 120 participants. Later, 130 participants were analyzed."))
assert [(f["reason"], f["anchor"]["text"]) for f in one] == [("stage_order", "130")], one
one = findings(text=doc("Our method achieves state-of-the-art results."))
assert [(f["reason"], f["status"]) for f in one] == [("superiority_unchecked", "review")], one
one = findings(text=doc("We use 5-fold cross-validation. Results use ten-fold cross-validation. Folds come from "
                        "5-fold splits."))
assert [(f["reason"], f["anchor"]["text"], f["status"]) for f in one] == [("inconsistent_count", "ten", "contradicted")]

# ---------------------------------------------------------------- 4. in the report, the CLI view and TODO.md
run = project(os.path.join(FIX, "broken"))
rep = vreport.verify_project(run)
mine = [c for c in rep["claims"] if c["type"] == "consistency"]
assert rep["summary"]["consistency"] == len(mine) == 10 and rep["claims"][:10] == mine   # listed first
assert "10 disagreements between parts of the paper" in rep["message"]
assert any("disagree with another part of the paper" in b for b in vreport.blocking(rep))
assert rep["coverage"]["numbers_checked"] == sum(1 for c in rep["claims"]
                                                if c["type"] not in ("comparison", "consistency"))
text = vreport.render_text(rep)
assert "The table in Results gives 0.840." in text and 'Results (sections/results.tex:17): "0.840"' in text
md = vreport.export(rep, "md")
assert "see Results sections/results.tex:17 (0.840)" in md and "\\documentclass" not in md
abstract = next(c for c in mine if c["anchor"]["text"] == "0.860")
detail = vreport.claim_detail(run, abstract["claim_id"])
assert detail["proposal"]["new"] == "0.840" and detail["sources"] == [] and detail["history"] == []
assert not evidence.has_store(run)       # reading a project without results never creates a store
found = pipeline.results_check(run, type("J", (), {"log": lambda self, m: None})())
assert found["results"] == [] and len(found["between"]) == 8    # the setting and the spelling are reviews
todo = pipeline.add_contradictions("x\n## Always\n", found)
assert "## Statements that disagree with another part of the paper" in todo and "## Statements your" not in todo
assert '"0.860" (Abstract): The table in Results gives 0.840.' in todo

# with results: a contradiction the results check already reports is never repeated here
run = project(os.path.join(EV_FIX, "paper"), results="results_refreshed.csv")
rep = vreport.verify_project(run)
assert rep["summary"]["contradicted"] >= 5 and rep["summary"]["consistency"] == 0, \
    [(c["kind"], c["anchor"]["text"]) for c in rep["claims"] if c["type"] == "consistency"]

# ---------------------------------------------------------------- 5. page numbers in citations are not results
for cite in (r"\cite[41]{a}", r"\parencite[41]{a}", r"\parencites[41]{a}[52]{b}", r"\autocites[41]{a}{b}", r"\volcite{41}{a}",
             r"\Textcite[see][p.~41]{a2020}", r"\citep*[e.g.][41]{a}", r"\nocite{a41}"):
    scan = scan_text(f"The error is 12.5 {cite} for all.")
    assert [n.text for u in scan.units for n in u.numbers] == ["12.5"] and not scan.macros, (cite, scan)
    assert all(u.cited for u in scan.units) == ("nocite" not in cite), cite

print("ALL CONSISTENCY TESTS PASSED")
