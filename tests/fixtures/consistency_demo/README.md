# consistency_demo fixture

Synthetic paper for the consistency tests (`tests/test_consistency.py`). Every number is made up. You may copy and
change these files without restriction (CC0 1.0).

| Folder | Use |
|---|---|
| `paper/` | The correct control paper (`main.tex` with `sections/results.tex`). The check must find nothing |
| `broken/` | The same paper with one planted error of each kind |

The planted errors in `broken/`:

| Where | Error | Kind |
|---|---|---|
| Abstract | test F1 0.860; the results table gives 0.840 | table |
| Introduction | "outperforms all baselines"; Ranker has the better MAE in the table (2.80) | superiority |
| Method | 112 participants analyzed but only 104 randomized | count (stage order) |
| Results | 10-fold cross-validation; Method and the appendix say 5-fold | count |
| Conclusion | "lowers MAE from 2.85 to 3.10" | direction |
| Results | MAE "(higher is better)" | direction |
| Discussion | validation F1 0.818; Results gives 0.828 (no table row) | value |
| Appendix | learning rate $10^{-3}$; Method gives $3\times10^{-4}$ | setting (review) |
| Results | "ToyReviews2"; elsewhere "ToyReviews-2" | dataset name (review) |

The swapped "from 2.85 to 3.10" also gives gated fusion an MAE of 3.10 that the table doesn't have, so the check
reports ten findings in total.
