"""Regression cases for the number guard: errors where every number exists somewhere in the results, so the
plain number guard can't see them. Uses tests/fixtures/evidence_demo. Run: python tests/test_measures.py"""
import importlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from paperscriptor import guards, pipeline  # noqa: E402

wchat = importlib.import_module("paperscriptor.workspace.chat")
ROOT = os.path.join(HERE, "fixtures", "evidence_demo")


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


RESULTS = read("results.csv")
EXPECTED = json.loads(read("expected.json"))
CONTROL = {"main.tex": read("paper", "main.tex"), "sections/results.tex": read("paper", "sections", "results.tex")}


def corrupted(name):
    case = EXPECTED["corruptions"][name]
    return CONTROL[case["replaces"]], read("corrupted", f"{name}.tex")


# ---- 1. the plain number guard misses the first three errors and catches the invented value ----
# (recorded on the reviewed baseline c5e0060; the function is unchanged, so this still holds)
for name in ("swapped_f1_recall", "sign_flip", "ten_folds", "ten_folds_words"):
    old, new = corrupted(name)
    assert guards.unsupported_numbers(new, old, RESULTS) == [], name
old, new = corrupted("invented_value")
assert guards.unsupported_numbers(new, old, RESULTS) == ["0.912"]

# ---- 2. the measure guard catches them ----
old, new = corrupted("swapped_f1_recall")
found = guards.measure_mismatches(new, old, RESULTS)
assert len(found) == 2, found
assert found[0].startswith("F1 0.910") and "recall in your materials" in found[0], found
assert found[1].startswith("recall 0.820") and "F1 in your materials" in found[1], found

old, new = corrupted("sign_flip")
assert guards.measure_mismatches(new, old, RESULTS) == ["correlation 0.420 (your materials give -0.42: the sign differs)"]

for name in ("ten_folds", "ten_folds_words"):  # "10-fold" and "ten-fold"
    old, new = corrupted(name)
    assert guards.measure_mismatches(new, old, RESULTS) == ["10 folds (your materials give 5)"], name

# the invented value: reported once, with its measure, by the combined check
old, new = corrupted("invented_value")
assert guards.number_issues(new, old, RESULTS + old, RESULTS) == ["F1 0.912 (your materials give F1 0.78, 0.82, 0.87)"]

# ---- 3. controls: the correct manuscript, conversions and changes are not flagged ----
for text in CONTROL.values():
    assert guards.measure_mismatches(text, "", RESULTS) == [], text
    assert guards.number_issues(text, "", RESULTS + text, RESULTS) == []
assert guards.measure_mismatches("Fusion reaches 82.0% F1 and a recall of 91%.", "", RESULTS) == []
assert guards.measure_mismatches("F1 improves by 4.0 points over the baseline.", "", RESULTS) == []
assert guards.measure_mismatches("A precision of 0.5 on the toy set.", "", RESULTS) == []  # not in the results: not judged here
assert guards.measure_mismatches("macro-F1 of 0.910", "", RESULTS) == []  # macro-F1 is not F1
assert guards.measure_mismatches(r"$\rho=-0.42$ and $\rho = −0.420$", "", RESULTS) == []  # Unicode minus
assert guards.measure_mismatches("The F1 is 0.910.", "The F1 is 0.910.", RESULTS) == []  # already in the text
# wide tables and percentages in the materials
wide = "model,F1,recall\nfusion,82.0%,91.0%\n"
assert guards.table_pairs(wide) == [("f1", 82.0, 1, True), ("recall", 91.0, 1, True)]
assert guards.measure_mismatches("an F1 of 0.910", "", wide)[0].startswith("F1 0.910 (that is the recall")
# measures in prose notes count as materials too
assert guards.measure_mismatches("we used 10 folds", "", "Protocol: 5 folds, seed 1.") == ["10 folds (your materials give 5)"]

# ---- 4. automatic fixes: a fix that swaps a measure is refused, a correct one is applied ----
part = "Fusion reaches a strong score on the test split of the toy data.\n"
issues = [{"text": "Fusion reaches a strong score", "type": "missing_result", "fix": "Fusion reaches a test F1 of 0.910"}]
out, n = pipeline._apply_fixes(part, issues, sources=RESULTS + part, materials=RESULTS)
assert n == 0 and out == part and "recall" in issues[0]["blocked"], issues
issues = [{"text": "Fusion reaches a strong score", "type": "missing_result", "fix": "Fusion reaches a test F1 of 0.820"}]
out, n = pipeline._apply_fixes(part, issues, sources=RESULTS + part, materials=RESULTS)
assert n == 1 and "0.820" in out
# callers that pass no materials keep the old behaviour (sources are used for both checks)
issues = [{"text": "Fusion reaches a strong score", "type": "missing_result", "fix": "Fusion reaches a test F1 of 0.910"}]
assert pipeline._apply_fixes(part, issues, sources=RESULTS)[1] == 0

# ---- 5. chat edits: swapped measures get their own note, invented numbers keep theirs ----
old, new = corrupted("swapped_f1_recall")
changes = guards.hunks({"sections/results.tex": old}, {"sections/results.tex": new})
note = wchat._number_note(changes, RESULTS + old, RESULTS)
assert "doesn't match your notes" in note and "F1 0.910" in note and "Please check this number" not in note, note
assert changes[0]["numbers"] == [] and len(changes[0]["mismatches"]) + len(changes[-1]["mismatches"]) >= 2, changes
changes = guards.hunks({"a.tex": "Accuracy is high."}, {"a.tex": "Accuracy is 97.2."})
assert "97.2" in wchat._number_note(changes, "acc 91.2", "acc 91.2") and changes[0]["numbers"] == ["97.2"]

print("ALL MEASURE TESTS PASSED")
