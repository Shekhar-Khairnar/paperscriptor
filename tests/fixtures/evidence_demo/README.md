# evidence_demo fixture

Synthetic data for the evidence and verification tests. Every number is made up. You may copy and change these files
without restriction (CC0 1.0).

| File | Use |
|---|---|
| `results.csv` | The first results snapshot (long format, one value per row) |
| `results_refreshed.csv` | The second snapshot. Only the fusion test F1 changes, from 0.820 to 0.760 |
| `results_reordered.csv` | The first snapshot with its rows in a different order. Same values |
| `mapping.json` | How the columns map to dataset, split, aggregation, model, metric, value and unit |
| `paper/` | The correct control manuscript (`main.tex` with `sections/results.tex`) |
| `corrupted/` | Copies of one manuscript file, each with one deliberate error |
| `expected.json` | Which file each corrupted copy replaces, the edits, and the finding a checker must report |

Points of the design:

- Test F1 of fusion is repeated in the abstract, the results text, the table and its caption.
- The validation F1 (0.870) must never be taken as the test F1.
- "format version 0.820" and the label `sec:f1-0820` have the same digits as a result but are not results.
- "F1 was 0.82." has no dataset, split or model, so a checker must ask for review.
- Before the refresh, fusion leads by 4 percentage points (relative change about 5.13%). After it, fusion trails by
  2 percentage points, so "Fusion outperforms the baseline" must be flagged.
