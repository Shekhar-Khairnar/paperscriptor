"""Column mappings: which column of a results table holds the dataset, model, metric, split, aggregation, unit,
value, its standard deviation, and optional dimensions (seed, fold, cohort, run, time point, hardware).

A mapping is saved per source. Its JSON form (see tests/fixtures/evidence_demo/mapping.json):

    {"schema_version": 1,
     "layout": "long" | "wide",
     "records": "/runs",                     # JSON only: pointer to the array of records ("" = the top level)
     "columns": {"dataset": "dataset", ...}, # dimension -> column name (CSV/TSV) or field path (JSON, "a/b")
     "metrics": {"f1": "F1", ...},           # wide layout: metric -> column holding its value
     "constants": {"dataset": "toy"},        # one file, one dataset: the same value for every row
     "inapplicable": ["seed"],               # dimensions that don't apply to this source
     "extra_dimensions": {"study": "study"}} # other columns that are part of the identity of a result

A dimension can be absent (not mapped), unknown (mapped, but the cell is empty) or inapplicable (declared so).
They are kept apart in the logical key: UNKNOWN and INAPPLICABLE are explicit values.
"""

import hashlib
import json
import re
from dataclasses import dataclass, field

CORE_DIMENSIONS = ("dataset", "model", "metric", "split", "aggregation")
OPTIONAL_DIMENSIONS = ("seed", "fold", "cohort", "run", "time_point", "hardware")
DIMENSIONS = CORE_DIMENSIONS + OPTIONAL_DIMENSIONS
ROLES = DIMENSIONS + ("value", "unit", "std")
UNKNOWN = "<unknown>"
INAPPLICABLE = "<inapplicable>"

# header names that usually hold each role (lower case, spaces and dashes as "_")
_ROLE_NAMES = {
    "dataset": {"dataset", "data", "corpus", "benchmark", "task", "dataset_name"},
    "model": {"model", "method", "system", "approach", "model_name", "algorithm"},
    "metric": {"metric", "measure", "metric_name", "score_name"},
    "split": {"split", "subset", "partition", "eval_split", "data_split"},
    "aggregation": {"aggregation", "agg", "aggregate", "averaging", "average", "pooling"},
    "unit": {"unit", "units"},
    "value": {"value", "score", "result", "metric_value", "val"},
    "std": {"std", "sd", "stdev", "std_dev", "standard_deviation"},
    "seed": {"seed", "random_seed"},
    "fold": {"fold", "cv_fold"},
    "cohort": {"cohort", "group", "population"},
    "run": {"run", "run_id", "runid", "trial"},
    "time_point": {"time_point", "timepoint", "time", "step", "epoch", "checkpoint"},
    "hardware": {"hardware", "gpu", "device", "accelerator"},
}
# column headers that are metrics in a wide table
_METRIC_HEADERS = re.compile(
    r"^(?:macro[_ ]?f1|micro[_ ]?f1|f1(?:[_ ]score)?|precision|recall|accuracy|acc|auc|auroc|roc[_ ]auc|mae|rmse|mse|"
    r"rho|spearman|pearson|r2|bleu|rouge[_\-]?\w*|map|ndcg(?:@\d+)?|recall@\d+|top[_\-]?\d|latency(?:[_ ]ms)?|"
    r"throughput|loss|perplexity|ppl|iou|miou|dice|wer|cer|em|exact[_ ]match)$", re.I)
_STD = re.compile(r"^(?:(?P<a>.+)_(?:std|sd|stdev|std_dev)|(?:std|sd|stdev)_(?P<b>.+))$")


def norm_header(name: str) -> str:
    return re.sub(r"[\s\-]+", "_", (name or "").strip().lower())


@dataclass
class Mapping:
    layout: str = "long"
    columns: dict = field(default_factory=dict)
    metrics: dict = field(default_factory=dict)
    constants: dict = field(default_factory=dict)
    inapplicable: list = field(default_factory=list)
    extra_dimensions: dict = field(default_factory=dict)
    records: str = ""

    @classmethod
    def from_json(cls, data) -> "Mapping":
        if isinstance(data, str):
            data = json.loads(data)
        data = data or {}
        m = cls(layout=data.get("layout", "long"), columns=dict(data.get("columns") or {}),
                metrics=dict(data.get("metrics") or {}), constants=dict(data.get("constants") or {}),
                inapplicable=list(data.get("inapplicable") or []),
                extra_dimensions=dict(data.get("extra_dimensions") or {}), records=data.get("records") or "")
        m.validate()
        return m

    def to_json(self) -> dict:
        return {"schema_version": 1, "layout": self.layout, "records": self.records,
                "columns": dict(sorted(self.columns.items())), "metrics": dict(sorted(self.metrics.items())),
                "constants": dict(sorted(self.constants.items())), "inapplicable": sorted(self.inapplicable),
                "extra_dimensions": dict(sorted(self.extra_dimensions.items()))}

    def version(self) -> str:
        """A short hash of the mapping: a different mapping makes a different snapshot of the same bytes."""
        return hashlib.sha256(json.dumps(self.to_json(), sort_keys=True).encode()).hexdigest()[:16]

    def validate(self):
        if self.layout not in ("long", "wide"):
            raise ValueError("layout must be 'long' or 'wide'.")
        unknown = set(self.columns) - set(ROLES)
        if unknown:
            raise ValueError(f"Unknown role(s) in columns: {', '.join(sorted(unknown))}. Use: {', '.join(ROLES)}.")
        if self.layout == "long" and "value" not in self.columns:
            raise ValueError("A long table needs a value column.")
        if self.layout == "long" and "metric" not in self.columns and "metric" not in self.constants:
            raise ValueError("A long table needs a metric column (or a constant metric).")
        if self.layout == "wide" and not self.metrics:
            raise ValueError("A wide table needs at least one metric column.")
        clash = set(self.inapplicable) & (set(self.columns) | set(self.constants))
        if clash:
            raise ValueError(f"{', '.join(sorted(clash))} can't be both mapped and inapplicable.")
        bad = set(self.inapplicable) - set(DIMENSIONS)
        if bad:
            raise ValueError(f"Unknown dimension(s) marked inapplicable: {', '.join(sorted(bad))}.")

    def missing_core(self) -> list[str]:
        """Core dimensions the mapping leaves absent (neither a column, a constant nor inapplicable)."""
        have = set(self.columns) | set(self.constants) | set(self.inapplicable)
        if self.layout == "wide":
            have.add("metric")
        return [d for d in CORE_DIMENSIONS if d not in have]


def guess_mapping(headers: list[str], rows: list[list[str]] | None = None) -> tuple[Mapping, list[str]]:
    """A first mapping from the header names (and a few rows), for the author to confirm. Returns (mapping, notes)."""
    notes, columns, used = [], {}, set()
    normed = [norm_header(h) for h in headers]
    for role, names in _ROLE_NAMES.items():
        for h, n in zip(headers, normed):
            if n in names and h not in used:
                columns[role] = h
                used.add(h)
                break
    if "metric" in columns and "value" in columns:
        mapping = Mapping(layout="long", columns=columns)
    else:
        metrics = {}
        for h, n in zip(headers, normed):
            m = _STD.match(n)          # "f1_std": the spread of f1
            if h not in used and _METRIC_HEADERS.match((m.group("a") or m.group("b")) if m else n):
                metrics[n] = h
                used.add(h)
        columns.pop("value", None)
        used.discard(columns.pop("std", ""))
        if not metrics:
            numeric = _numeric_columns(headers, rows or [])
            metrics = {norm_header(h): h for h in numeric if h not in used}
            if metrics:
                notes.append("No column is named like a metric; every numeric column is treated as one. Check them.")
        mapping = Mapping(layout="wide", columns=columns, metrics=metrics)
    extra = [h for h in headers if h not in used and h not in mapping.metrics.values()]
    if extra:
        mapping.extra_dimensions = {norm_header(h): h for h in extra}
        notes.append("Other columns are kept as part of each result's identity: " + ", ".join(extra) + ".")
    for d in mapping.missing_core():
        notes.append(f"No {d} column was found. Set a constant if the whole file has one {d}, mark it inapplicable, "
                     "or map a column.")
    return mapping, notes


def _numeric_columns(headers, rows) -> list[str]:
    out = []
    for j, h in enumerate(headers):
        cells = [r[j] for r in rows[:20] if j < len(r) and r[j].strip()]
        if cells and all(re.fullmatch(r"[-+−]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?%?", c.strip()) for c in cells):
            out.append(h)
    return out


def logical_key(source_id: str, dims: dict) -> str:
    """The identity of a result: its source and its confirmed dimensions. Not its row, value or snapshot, so the same
    result keeps its key when rows are reordered or the value changes in a rerun."""
    return source_id + "|" + "|".join(f"{k}={dims[k]}" for k in sorted(dims))
