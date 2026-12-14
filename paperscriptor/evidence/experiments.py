"""Experiment imports (v2 M5): runs exported from an experiment tracker become an evidence snapshot.

Adapters read local exports (no account, no network) into Run objects. A profile says where each result's identity
comes from (model, dataset, seed: a config key, the run name or a constant) and which checkpoint is reported: the
final logged value, the best validation step (never chosen by a test metric), the tracker's run summary, or a step
the author chose. Each rule's results stay apart (the checkpoint is part of a result's identity) and seeds are never
merged. The result is one JSON document of flat records plus a column mapping, imported like any results table, so
checks, the Evidence tab and results refresh work unchanged. Run id, step, selection rule, commit and hardware travel
with each value as provenance; they are not part of its identity, so a rerun shows as a changed value. The original
export files are kept next to the snapshot.

Weights & Biases is the first adapter. It reads run folders (files/wandb-summary.json, wandb-metadata.json,
config.yaml or config.json), history tables exported with the public API (CSV, JSON or JSON lines with a _step
column; several runs need a run_id column), and the API's runs export (a CSV with name, config and summary columns
holding dictionaries). A flat runs table exported from the web page is a plain CSV: import it with Add results.
"""

from __future__ import annotations

import ast
import csv
import hashlib
import io
import itertools
import json
import math
import os
import re
from dataclasses import dataclass, field
from decimal import Decimal

from .. import net
from .ingestion import decode, parse_number
from .mapping import UNKNOWN, Mapping
from .store import EvidenceError, EvidenceStore

ADAPTER_VERSION = "1"
DOC_FORMAT = "paperscriptor-experiments"
ORIGINALS_DIR = "experiments"
STATES = ("finished", "running", "crashed", "failed", "killed", "pending")
SPLIT_WORDS = {"val": "validation", "valid": "validation", "validation": "validation", "dev": "validation",
               "test": "test", "train": "train", "training": "train"}
LOWER_IS_BETTER = re.compile(r"loss|error|err\b|mae|mse|rmse|wer|cer|perplexity|ppl|latency|time", re.I)
STEP_COLUMNS = ("_step", "step", "global_step", "trainer/global_step")
RUN_COLUMNS = ("run_id", "run", "id", "run_name", "name")
NOT_METRICS = {"_step", "_runtime", "_timestamp", "epoch", "step", "global_step", "trainer/global_step", "lr",
               "learning_rate"}
MODEL_KEYS = ("model", "method", "model_name", "arch", "architecture")
DATASET_KEYS = ("dataset", "dataset_name", "data", "task")
SEED_KEYS = ("seed", "random_seed")
DATASET_VERSION_KEYS = ("dataset_version", "data_version", "dataset_revision", "data_revision")
_RUN_DIR = re.compile(r"^(?:offline-)?run-\d{8}_\d{6}-([A-Za-z0-9]+)$")


@dataclass
class Run:
    id: str
    name: str = ""
    state: str = ""                                  # one of STATES, "" when the export doesn't say
    config: dict = field(default_factory=dict)       # key -> value as read (nested keys joined with ".")
    summary: dict = field(default_factory=dict)      # metric -> {"value": exact decimal string, "file": ...}
    history: list = field(default_factory=list)      # [{"step", "values": {metric: exact}, "file", "row"}]
    meta: dict = field(default_factory=dict)         # commit, remote, host, hardware, started, duration_s
    files: list = field(default_factory=list)


@dataclass
class Profile:
    """Where a result's identity comes from, and which checkpoint is reported. Field specs: "config:<key>", "name",
    "id", "constant:<value>" or "" (not set)."""
    model: str = ""
    dataset: str = ""
    seed: str = ""
    aggregation: str = ""                     # a constant for every value; "" = doesn't apply
    metrics: list = field(default_factory=list)   # original metric names to import; [] = all of them
    checkpoints: list = field(default_factory=list)  # [{"rule": "final"|"summary"|"best_validation"|"step", ...}]
    overrides: list = field(default_factory=list)    # [{"run", "action": include|exclude|set, "field", "value", "reason"}]

    @classmethod
    def from_json(cls, data) -> "Profile":
        if isinstance(data, str):
            data = json.loads(data)
        data = data or {}
        p = cls(**{k: data[k] for k in ("model", "dataset", "seed", "aggregation", "metrics", "checkpoints",
                                        "overrides") if k in data})
        p.validate()
        return p

    def to_json(self) -> dict:
        return {"model": self.model, "dataset": self.dataset, "seed": self.seed, "aggregation": self.aggregation,
                "metrics": list(self.metrics), "checkpoints": list(self.checkpoints), "overrides": list(self.overrides)}

    def validate(self) -> None:
        for name in ("model", "dataset", "seed"):
            spec = getattr(self, name)
            if spec and not (spec in ("name", "id") or spec.startswith(("config:", "constant:"))):
                raise ValueError(f"{name}: use config:<key>, name, id or constant:<value>, not '{spec}'.")
        if not self.checkpoints:
            raise ValueError("Choose at least one checkpoint rule (final, summary, best_validation or step).")
        for c in self.checkpoints:
            rule = c.get("rule")
            if rule not in ("final", "summary", "best_validation", "step"):
                raise ValueError(f"Unknown checkpoint rule '{rule}'.")
            if rule == "best_validation":
                if not c.get("metric") or c.get("direction") not in ("max", "min"):
                    raise ValueError("best_validation needs a metric and a direction (max or min).")
                if split_metric(c["metric"])[0] != "validation":
                    raise ValueError(f"'{c['metric']}' is not a validation metric. A checkpoint is never chosen by "
                                     "test or training results.")
            if rule == "step" and not isinstance(c.get("step"), int):
                raise ValueError("A chosen checkpoint needs its step number.")
        for o in self.overrides:
            if o.get("action") not in ("include", "exclude", "set"):
                raise ValueError(f"Unknown override action '{o.get('action')}'.")
            if not str(o.get("reason") or "").strip():
                raise ValueError(f"The override for run {o.get('run')} needs a reason.")
            if o["action"] == "set" and o.get("field") not in ("model", "dataset", "seed", "commit", "dataset_version"):
                raise ValueError("An override can set model, dataset, seed, commit or dataset_version.")


# --------------------------------------------------------------------------- reading values
def _exact(v) -> str | None:
    """An exact decimal string, or None (empty, NaN, infinite, not a number). Floats from YAML or Python literals are
    written with repr, the shortest form that reads back as the same value."""
    if v is None or isinstance(v, bool) or isinstance(v, (dict, list)):
        return None
    raw = repr(v) if isinstance(v, float) else str(v)
    value, unit, err = parse_number(raw)
    return None if err or unit else value


def split_metric(name: str) -> tuple[str, str]:
    """("validation", "f1") from "val/f1", "val_f1", "f1/val" or "valid-f1"; (UNKNOWN, "f1") without a split word."""
    tokens = [t for t in re.split(r"[/_\-.\s]+", name.strip().lower()) if t]
    if len(tokens) > 1 and tokens[0] in SPLIT_WORDS:
        return SPLIT_WORDS[tokens[0]], "_".join(tokens[1:])
    if len(tokens) > 1 and tokens[-1] in SPLIT_WORDS:
        return SPLIT_WORDS[tokens[-1]], "_".join(tokens[:-1])
    return UNKNOWN, "_".join(tokens) or name.strip().lower()


def _yaml_scalar(s: str):
    s = s.split(" #")[0].strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "'\"":
        return s[1:-1]
    low = s.lower()
    if low in ("null", "~", ""):
        return None
    if low in ("true", "false"):
        return low == "true"
    if re.fullmatch(r"[-+]?\d+", s):
        return int(s)
    return s     # floats stay text: the exact digits are kept


def _wandb_yaml(text: str) -> tuple[dict, list]:
    """W&B's config.yaml without PyYAML: top-level "key:" blocks with an indented "value: scalar". Settings whose
    value is nested are skipped and named. Returns (config, skipped keys)."""
    cfg: dict = {}
    nested: list = []
    key = None
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = re.match(r"([^\s:#][^:]*):\s*(.*)$", line)
        if m:                                       # a top-level key (no indent)
            key = m.group(1).strip()
            if m.group(2).strip():                  # "wandb_version: 1"
                cfg[key] = _yaml_scalar(m.group(2))
            continue
        m = re.match(r"(\s+)value:\s*(.*)$", line)
        if key is not None and m:
            if m.group(2).strip():
                cfg[key] = _yaml_scalar(m.group(2))
            elif not key.startswith("_"):
                nested.append(key)
    return cfg, nested


def _flatten(d: dict, prefix: str = "") -> dict:
    out: dict = {}
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict) and set(v) <= {"desc", "value"} and "value" in v:
            v = v["value"]               # W&B config.yaml: {desc, value} or {value}
        if isinstance(v, dict):
            out.update(_flatten(v, key + "."))
        else:
            out[key] = v
    return out


def _json(text: str):
    return json.loads(text, parse_float=str, parse_int=str, parse_constant=lambda c: None)


def _literal(cell: str):
    """A dictionary written by pandas into a CSV cell (Python literal, or JSON)."""
    cell = (cell or "").strip()
    if not cell:
        return {}
    try:
        return _json(cell)
    except ValueError:
        pass
    try:
        return ast.literal_eval(re.sub(r"(?<![\w'\"])(-?inf|nan|NaN)(?![\w'\"])", "None", cell))
    except (ValueError, SyntaxError):
        return None


def _rows(name: str, text: str) -> tuple[list[dict], list[str]] | None:
    """Rows of a CSV, JSON array or JSON lines file as dicts of strings, with the header; None if it isn't one."""
    low = name.lower()
    if low.endswith((".csv", ".tsv")):
        rd = csv.DictReader(io.StringIO(text, newline=""), delimiter="\t" if low.endswith(".tsv") else ",")
        rows = [dict(r) for r in rd]
        return rows, list(rd.fieldnames or [])
    if low.endswith(".jsonl"):
        out = [_json(line) for line in text.splitlines() if line.strip()]
    elif low.endswith(".json"):
        out = _json(text)
    else:
        return None
    if not isinstance(out, list) or not all(isinstance(r, dict) for r in out):
        return None
    head: list = []
    for r in out:
        head += [k for k in r if k not in head]
    return out, head


def _col(headers: list, names: tuple) -> str | None:
    low = {h.lower(): h for h in headers}
    return next((low[n] for n in names if n in low), None)


# --------------------------------------------------------------------------- the W&B adapter
def _run_folder(path: str) -> str:
    """The run id of a file in a W&B run folder (wandb/run-20261201_120000-abc123/files/x): "abc123"; else the
    folder name; "" at the top level."""
    parts = path.replace("\\", "/").split("/")[:-1]
    if parts and parts[-1] == "files":
        parts = parts[:-1]
    if not parts:
        return ""
    m = _RUN_DIR.match(parts[-1])
    return m.group(1) if m else parts[-1]


def read_wandb(files: list) -> tuple[list[Run], list[dict]]:
    """files: [(relative path, bytes or text)]. Returns the runs and the problems found while reading."""
    runs: dict[str, Run] = {}
    problems: list[dict] = []

    def run(rid: str) -> Run:
        return runs.setdefault(rid, Run(id=rid))

    for path, data in sorted(files, key=lambda f: f[0]):
        text = decode(data).replace("\r\n", "\n")
        base = os.path.basename(path.replace("\\", "/")).lower()
        folder = _run_folder(path)
        try:
            if base == "wandb-summary.json":
                r = run(folder or "run")
                summ = _json(text) or {}
                for k, v in _flatten(summ).items():
                    val = _exact(v)
                    if not k.startswith("_") and val is not None:
                        r.summary[k] = {"value": val, "file": path}
                if summ.get("_runtime") is not None:
                    r.meta.setdefault("duration_s", _exact(summ["_runtime"]))
                r.files.append(path)
            elif base == "wandb-metadata.json":
                r = run(folder or "run")
                m = _json(text) or {}
                git = m.get("git") or {}
                gpu = m.get("gpu") or ""
                count = m.get("gpu_count")
                r.meta.update({k: v for k, v in {
                    "commit": git.get("commit"), "remote": git.get("remote"), "host": m.get("host"),
                    "started": m.get("startedAt"), "program": m.get("program") or m.get("codePath"),
                    "hardware": (f"{count} x {gpu}" if gpu and count and str(count) != "1" else gpu) or None,
                }.items() if v})
                r.files.append(path)
            elif base in ("config.yaml", "config.yml", "config.json"):
                r = run(folder or "run")
                if base == "config.json":
                    cfg = _json(text) or {}
                else:
                    try:
                        import yaml   # PyYAML: optional; W&B writes the run config as YAML
                        cfg = yaml.safe_load(text) or {}
                    except ImportError:
                        cfg, nested = _wandb_yaml(text)
                        if nested:
                            problems.append({"kind": "unreadable", "file": path, "message": "Without PyYAML only "
                                             "simple settings are read; skipped: " + ", ".join(nested) + ". Install "
                                             "pyyaml, or export the config as config.json."})
                r.config.update({k: v for k, v in _flatten(cfg).items() if not k.startswith("_")})
                r.files.append(path)
            else:
                got = _rows(path, text)
                if got is None:
                    problems.append({"kind": "unreadable", "file": path, "message": "Not a W&B export this app reads "
                                     "(run folder files, a history table with _step, or a runs export)."})
                    continue
                rows, headers = got
                low = {h.lower() for h in headers}
                if {"name", "config", "summary"} <= low:
                    _runs_export(rows, headers, path, run, problems)
                elif _col(headers, STEP_COLUMNS):
                    _history(rows, headers, path, folder, run, problems)
                else:
                    problems.append({"kind": "unreadable", "file": path, "message": "No _step column: not a history "
                                     "table. A table of final results imports with Add results."})
        except (ValueError, TypeError) as e:
            problems.append({"kind": "unreadable", "file": path, "message": f"Couldn't read it: {e}"})
    for r in runs.values():
        r.state = r.state.lower() if r.state.lower() in STATES else ""   # the docs write states in either case
        r.name = r.name or r.id
    return sorted(runs.values(), key=lambda r: r.id), problems


def _runs_export(rows: list, headers: list, path: str, run, problems: list) -> None:
    """The public API's runs export: one run per row, config and summary written as dictionaries."""
    name_col, cfg_col, sum_col = (_col(headers, (n,)) for n in ("name", "config", "summary"))
    id_col, state_col = _col(headers, ("id", "run_id")), _col(headers, ("state",))
    for i, row in enumerate(rows, 1):
        cfg, summ = _literal(row.get(cfg_col) or ""), _literal(row.get(sum_col) or "")
        if not isinstance(cfg, dict) or not isinstance(summ, dict):
            problems.append({"kind": "unreadable", "file": path, "row": i,
                             "message": "The config or summary cell isn't a dictionary."})
            continue
        r = run(str(row.get(id_col) or row.get(name_col) or f"row{i}"))
        r.name = str(row.get(name_col) or r.name)
        if state_col and row.get(state_col):
            r.state = str(row[state_col]).lower()
        r.config.update({k: v for k, v in _flatten(cfg).items() if not k.startswith("_")})
        for k, v in _flatten(summ).items():
            val = _exact(v)
            if not k.startswith("_") and val is not None:
                r.summary[k] = {"value": val, "file": path, "row": i}
        r.files.append(path)


def _history(rows: list, headers: list, path: str, folder: str, run, problems: list) -> None:
    step_col = _col(headers, STEP_COLUMNS)
    run_col = _col(headers, RUN_COLUMNS)
    default = folder or os.path.splitext(os.path.basename(path.replace("\\", "/")))[0]
    for i, row in enumerate(rows, 1):
        step = _exact(row.get(step_col))
        if step is None or "." in step:
            problems.append({"kind": "unreadable", "file": path, "row": i, "message": "The step isn't a whole number."})
            continue
        r = run(str(row.get(run_col)) if run_col and row.get(run_col) not in (None, "") else default)
        values = {}
        for h in headers:
            if h in (step_col, run_col) or h.lower() in NOT_METRICS or h.startswith("_"):
                continue
            val = _exact(row.get(h))
            if val is not None:
                values[h] = val
        r.history.append({"step": int(step), "values": values, "file": path, "row": i})
        if path not in r.files:
            r.files.append(path)


ADAPTERS = {"wandb": read_wandb}


# --------------------------------------------------------------------------- profile, selection, records
def _resolve(spec: str, r: Run):
    if not spec:
        return None
    if spec == "name":
        return r.name
    if spec == "id":
        return r.id
    if spec.startswith("constant:"):
        return spec[len("constant:"):]
    v = r.config.get(spec[len("config:"):])
    return None if v is None or v == "" else (repr(v) if isinstance(v, float) else str(v))


def metric_names(runs: list) -> list[str]:
    names: list = []
    for r in runs:
        for h in r.history:
            names += [m for m in h["values"] if m not in names]
        names += [m for m in r.summary if m not in names]
    return sorted(names)


def guess_profile(runs: list) -> tuple[Profile, list[str]]:
    """A first profile for the author to confirm, and notes about what it couldn't decide."""
    notes = []
    keys = set.intersection(*(set(r.config) for r in runs)) if runs else set()

    def pick(cands):
        return next((f"config:{k}" for k in cands if k in keys), "")
    model, dataset, seed = pick(MODEL_KEYS), pick(DATASET_KEYS), pick(SEED_KEYS)
    if not model:
        model = "name"
        notes.append("No config key names the model in every run, so the run name is used. Choose a config key or "
                     "set a constant if that's wrong.")
    if not dataset:
        notes.append("No config key names the dataset. Set a constant if all runs use one dataset.")
    if not seed:
        notes.append("No seed in the configs. Runs of the same model will be told apart only if you set one.")
    has_history = any(r.history for r in runs)
    vals = [m for m in metric_names(runs) if split_metric(m)[0] == "validation"]
    rule: dict = {"rule": "final"} if has_history else {"rule": "summary"}
    if vals and has_history:
        notes.append("The final checkpoint is reported. If the paper reports the checkpoint with the best "
                     f"validation score, choose that rule instead (best_validation; validation metrics: {', '.join(vals)}).")
    return Profile(model=model, dataset=dataset, seed=seed, checkpoints=[rule]), notes


def _label(rule: dict) -> str:
    r = rule["rule"]
    if r == "best_validation":
        return f"best validation {split_metric(rule['metric'])[1]}"
    return {"final": "final checkpoint", "summary": "run summary", "step": "selected checkpoint"}[r]


def _select(r: Run, rule: dict, problems: list) -> dict:
    """{metric: {"value", "step", "file", "row", "why"}} for one run under one checkpoint rule."""
    out: dict = {}
    kind = rule["rule"]
    if kind == "summary":
        for m, v in r.summary.items():
            out[m] = {**v, "step": None, "why": "the tracker's run summary (usually the last logged value)"}
        return out
    rows = sorted(r.history, key=lambda h: h["step"])
    if not rows:
        problems.append({"kind": "no_history", "run": r.id, "message": f"Run {r.name} has no history, so the "
                         f"{_label(rule)} can't be found. Import its history, or use the run summary."})
        return out
    if kind == "final":
        for h in rows:
            for m, v in h["values"].items():
                out[m] = {"value": v, "step": h["step"], "file": h["file"], "row": h["row"],
                          "why": "the last logged value"}
        return out
    if kind == "step":
        step = rule["step"]
        why = f"step {step}, chosen by the author" + (f": {rule['reason']}" if rule.get("reason") else "")
    else:
        metric, best = rule["metric"], None
        logged = [h for h in rows if metric in h["values"]]
        for h in logged:
            v = Decimal(h["values"][metric])
            key = v if rule["direction"] == "max" else -v
            if best is None or key > best[0]:   # ties keep the earliest step
                best = (key, h["step"])
        if best is None:
            problems.append({"kind": "selection", "run": r.id, "message": f"Run {r.name} never logged {metric}, so "
                             "its best validation checkpoint is unknown."})
            return out
        step = best[1]
        why = f"the step with the {'highest' if rule['direction'] == 'max' else 'lowest'} {metric} " \
              f"({len(logged)} logged)"
    at = [h for h in rows if h["step"] == step]
    if not at:
        problems.append({"kind": "selection", "run": r.id, "message": f"Run {r.name} has no logged step {step}."})
        return out
    for m in sorted({m for h in at for m in h["values"]}):
        vals = {h["values"][m] for h in at if m in h["values"]}
        h = next(h for h in at if m in h["values"])
        if len(vals) > 1:
            problems.append({"kind": "duplicate_steps", "run": r.id, "message": f"Run {r.name} logged {m} twice at "
                             f"step {step} with different values ({', '.join(sorted(vals))}); it is left unknown."})
            continue
        out[m] = {"value": vals.pop(), "step": step, "file": h["file"], "row": h["row"], "why": why}
    return out


def build(runs: list, profile: Profile, tracker: str = "wandb") -> dict:
    """The import document: runs, flat records (one per value), the problems found, and the profile."""
    problems: list = []
    by_run: dict = {}
    for o in profile.overrides:
        by_run.setdefault(str(o["run"]), []).append(o)
    known = {r.id for r in runs}
    for rid in by_run:
        if rid not in known:
            problems.append({"kind": "override", "run": rid, "message": f"An override names run {rid}, which isn't in "
                             "these files."})
    wanted = set(profile.metrics)
    records, run_rows = [], []
    for r in runs:
        ovs = by_run.get(r.id, [])
        reasons = [f"{o['action']}{' ' + o['field'] if o.get('field') else ''}: {o['reason']}" for o in ovs]
        if any(o["action"] == "exclude" for o in ovs):
            run_rows.append({"id": r.id, "name": r.name, "state": r.state, "imported": False, "overrides": reasons})
            continue
        if r.state and r.state != "finished" and not any(o["action"] == "include" for o in ovs):
            problems.append({"kind": "unfinished", "run": r.id, "message": f"Run {r.name} is {r.state}; it is left out."
                             " Include it with a reason if its results are final."})
            run_rows.append({"id": r.id, "name": r.name, "state": r.state, "imported": False, "overrides": reasons})
            continue
        sets = {o["field"]: str(o["value"]) for o in ovs if o["action"] == "set"}
        ident = {d: sets.get(d) or _resolve(getattr(profile, d), r) for d in ("model", "dataset", "seed")}
        dataset_version = sets.get("dataset_version") or next(
            (str(r.config[k]) for k in DATASET_VERSION_KEYS if r.config.get(k) not in (None, "")), None)
        commit = sets.get("commit") or r.meta.get("commit")
        info = {"id": r.id, "name": r.name, "state": r.state or "unknown", "imported": True, "model": ident["model"],
                "dataset": ident["dataset"], "seed": ident["seed"], "commit": commit,
                "dataset_version": dataset_version, "hardware": r.meta.get("hardware"),
                "duration_s": r.meta.get("duration_s"), "started": r.meta.get("started"), "files": sorted(r.files),
                "overrides": reasons}
        run_rows.append(info)
        for rule in profile.checkpoints:
            chosen = _select(r, rule, problems)
            for m, v in sorted(chosen.items()):
                if wanted and m not in wanted:
                    continue
                split, metric = split_metric(m)
                records.append({
                    "dataset": ident["dataset"] or UNKNOWN, "model": ident["model"] or UNKNOWN,
                    "split": split, "metric": metric, "value": v["value"],
                    **({"seed": f"seed {ident['seed']}" if ident["seed"] else UNKNOWN} if profile.seed else {}),
                    "checkpoint": _label(rule), "original_metric": m,
                    "run_id": r.id, "run_name": r.name, "step": v["step"], "selected_by": v["why"],
                    "commit": commit, "hardware": info["hardware"], "dataset_version": dataset_version,
                    "source": f"{v['file']}" + (f", row {v['row']}" if v.get("row") else ""),
                    **({"overrides": reasons} if reasons else {})})
    records.sort(key=lambda x: (x["model"], x["dataset"], x.get("seed", ""), x["checkpoint"], x["split"], x["metric"],
                                x["run_id"]))
    problems += _checks(runs, run_rows, records, profile)
    if not records:
        problems.append({"kind": "empty", "message": "Nothing to import: no run gave a value under these rules.",
                         "blocking": True})
    return {"format": DOC_FORMAT, "version": 1, "tracker": tracker, "adapter_version": ADAPTER_VERSION,
            "profile": profile.to_json(), "runs": run_rows, "problems": problems, "records": records}


def _checks(runs: list, run_rows: list, records: list, profile: Profile) -> list:
    """What the author should see before importing: missing metadata, metric names that don't line up, and runs
    that claim the same identity or differ in settings."""
    out: list = []
    used = [r for r in run_rows if r["imported"]]
    for fld, label in (("seed", "seed"), ("commit", "git commit"), ("dataset_version", "dataset version"),
                       ("hardware", "hardware details"), ("model", "model"), ("dataset", "dataset")):
        missing = [r["name"] for r in used if not r.get(fld)]
        if missing and (fld not in ("seed", "model", "dataset") or getattr(profile, fld)):
            out.append({"kind": "missing_metadata", "field": fld, "message": f"{len(missing)} of {len(used)} runs have "
                        f"no {label}: {', '.join(missing[:5])}{'…' if len(missing) > 5 else ''}."})
    for r in runs:
        steps = [h["step"] for h in r.history]
        dup = sorted({s for s in steps if steps.count(s) > 1})
        if dup:
            out.append({"kind": "duplicate_steps", "run": r.id, "message": f"Run {r.name} logged steps "
                        f"{', '.join(map(str, dup[:5]))} more than once (a resumed run?). Values that differ there "
                        "are left unknown."})
    names = metric_names([r for r in runs if any(u["id"] == r.id for u in used)])
    alias: dict = {}
    for n in names:
        alias.setdefault(split_metric(n), []).append(n)
    for (split, metric), originals in sorted(alias.items()):
        if len(originals) > 1:
            out.append({"kind": "metric_names", "message": f"{', '.join(originals)} all read as {split} {metric}. "
                        "Keep one (metrics) so values aren't mixed."})
    have: dict = {}
    for r in runs:
        if any(u["id"] == r.id for u in used):
            for n in metric_names([r]):
                have.setdefault(n, set()).add(r.id)
    partial = sorted(n for n, ids in have.items() if 0 < len(ids) < len(used))
    if partial:
        out.append({"kind": "metric_names", "message": "Logged by some runs only: " + ", ".join(partial[:8]) +
                    ". Check that the runs measured the same thing."})
    unsplit = sorted({r["original_metric"] for r in records if r["split"] == UNKNOWN})
    if unsplit:
        out.append({"kind": "metric_names", "message": "No split in the name of " + ", ".join(unsplit[:8]) +
                    " (val/, test/, train/), so the paper's 'test' or 'validation' can't be matched to them."})
    groups: dict = {}
    for r in used:
        groups.setdefault((r.get("model"), r.get("dataset"), r.get("seed")), []).append(r)
    cfg = {r.id: r.config for r in runs}
    for (model, dataset, seed), rs in sorted(groups.items(), key=lambda g: str(g[0])):
        if len(rs) > 1:
            out.append({"kind": "conflict", "message": f"Runs {', '.join(r['name'] for r in rs)} have the same model, "
                        f"dataset and seed{' (' + str(seed) + ')' if seed else ''}, so their values can't be told "
                        "apart. Exclude the ones that aren't reported (with a reason), or set a seed."})
    by_model: dict = {}
    for r in used:
        by_model.setdefault(r.get("model"), []).append(r["id"])
    skip = {(profile.seed or "")[len("config:"):], (profile.model or "")[len("config:"):],
            (profile.dataset or "")[len("config:"):], "name", "state"}
    for model, ids in sorted(by_model.items(), key=lambda g: str(g[0])):
        if len(ids) < 2:
            continue
        keys = set().union(*(cfg[i] for i in ids)) - skip
        differ = sorted(k for k in keys if len({repr(cfg[i].get(k)) for i in ids}) > 1)
        if differ:
            out.append({"kind": "conflict", "message": f"Runs of {model} differ in {', '.join(differ[:6])}"
                        f"{'…' if len(differ) > 6 else ''}, not only in the seed. Check that they belong together."})
    return out


def mapping_for(profile: Profile) -> Mapping:
    cols = {"dataset": "dataset", "model": "model", "metric": "metric", "split": "split", "value": "value",
            "time_point": "checkpoint"}
    if profile.seed:
        cols["seed"] = "seed"
    m = Mapping(layout="long", columns=cols, records="/records")
    if profile.aggregation:
        m.constants["aggregation"] = profile.aggregation
    else:
        m.inapplicable.append("aggregation")
    m.validate()
    return m


def document_bytes(doc: dict) -> bytes:
    """The stored form: canonical JSON, so the same runs and profile always give the same snapshot."""
    return json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False).encode("utf-8")


# --------------------------------------------------------------------------- the service used by the API and CLI
def _read(tracker: str, files: list) -> tuple[list[Run], list[dict]]:
    if tracker not in ADAPTERS:
        raise EvidenceError(f"Unknown tracker '{tracker}'. This version reads: {', '.join(ADAPTERS)}.")
    if not files:
        raise EvidenceError("Choose the exported files or the run folders.")
    return ADAPTERS[tracker](files)


def _profile(data, runs) -> tuple[Profile, list[str]]:
    if data is None:
        return guess_profile(runs)
    try:
        return (data if isinstance(data, Profile) else Profile.from_json(data)), []
    except (ValueError, TypeError) as e:
        raise EvidenceError(f"The import settings aren't valid: {e}")


def preview(files: list, profile=None, tracker: str = "wandb") -> dict:
    """What importing would give, saving nothing: the runs, the profile (guessed when not given), notes, problems,
    and the first records."""
    runs, read_problems = _read(tracker, files)
    p, notes = _profile(profile, runs)
    doc = build(runs, p, tracker)
    return {"tracker": tracker, "profile": p.to_json(), "notes": notes, "problems": read_problems + doc["problems"],
            "runs": doc["runs"], "metrics": metric_names(runs), "n_records": len(doc["records"]),
            "config_keys": sorted({k for r in runs for k in r.config}),
            "validation_metrics": [m for m in metric_names(runs) if split_metric(m)[0] == "validation"],
            "records": doc["records"][:30]}


def import_runs(run_dir: str, name: str, files: list, profile, tracker: str = "wandb", origin: str = "api",
                confirm: bool = True, activate: bool = True) -> dict:
    """Import exported runs as the results source called name (a .json name). The original files are kept beside
    the snapshot. activate=False stages it for a results refresh."""
    if not name.lower().endswith(".json"):
        raise EvidenceError("Name the experiment source with a .json name, e.g. wandb_runs.json.")
    runs, read_problems = _read(tracker, files)
    p, _ = _profile(profile, runs)
    doc = build(runs, p, tracker)
    doc["problems"] = read_problems + doc["problems"]
    blocking = [x["message"] for x in doc["problems"] if x.get("blocking")]
    if blocking:
        raise EvidenceError(" ".join(blocking))
    originals = []
    for path, data in files:
        raw = data if isinstance(data, (bytes, bytearray)) else str(data).encode("utf-8")
        originals.append((path.replace("\\", "/").lstrip("/"), raw))
    doc["originals"] = [{"path": p_, "sha256": hashlib.sha256(raw).hexdigest()} for p_, raw in sorted(originals)]
    store = EvidenceStore(run_dir)
    snap = store.import_table(name, document_bytes(doc), mapping_for(p), origin=origin, confirm=confirm,
                              activate=activate)
    folder = os.path.join(store.dir, ORIGINALS_DIR, snap["id"])
    for rel, raw in originals:
        dest = os.path.normpath(os.path.join(folder, *[s for s in rel.split("/") if s not in ("", ".", "..")]))
        if dest.startswith(os.path.normpath(folder) + os.sep):
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest, "wb") as f:
                f.write(raw)
    snap["experiments"] = {"runs": doc["runs"], "problems": doc["problems"], "n_records": len(doc["records"])}
    return snap


def source_document(store: EvidenceStore, ref: str) -> dict | None:
    """The import document of a source made from experiment runs (None for an ordinary results file)."""
    src = store.get_source(ref)
    if not src["active_snapshot_id"]:
        return None
    try:
        doc = json.loads(store.content(src["active_snapshot_id"]))
    except ValueError:
        return None
    return doc if isinstance(doc, dict) and doc.get("format") == DOC_FORMAT else None


def refresh_data(store: EvidenceStore, ref: str, files: list) -> tuple[bytes, Mapping, dict]:
    """New exports for an experiment source, read with the source's own profile: (document, mapping, document as
    dict), ready for a results refresh (M4)."""
    old = source_document(store, ref)
    if old is None:
        raise EvidenceError(f"'{ref}' wasn't imported from experiment runs.")
    p = Profile.from_json(old["profile"])
    runs, read_problems = _read(old.get("tracker", "wandb"), files)
    doc = build(runs, p, old.get("tracker", "wandb"))
    doc["problems"] = read_problems + doc["problems"]
    blocking = [x["message"] for x in doc["problems"] if x.get("blocking")]
    if blocking:
        raise EvidenceError(" ".join(blocking))
    doc["originals"] = sorted(({"path": path.replace("\\", "/").lstrip("/"), "sha256": hashlib.sha256(
        data if isinstance(data, (bytes, bytearray)) else str(data).encode("utf-8")).hexdigest()}
        for path, data in files), key=lambda x: x["path"])
    return document_bytes(doc), mapping_for(p), doc


def collect(paths: list) -> list:
    """Files to read from paths on disk (files, or folders walked for W&B exports): [(relative path, bytes)]."""
    out = []
    for p in paths:
        if os.path.isdir(p):
            root = os.path.dirname(os.path.abspath(p).rstrip("\\/"))
            for dirpath, dirs, names in os.walk(p):
                dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in ("media", "artifacts", "logs"))
                for n in sorted(names):
                    low = n.lower()
                    if low in ("wandb-summary.json", "wandb-metadata.json", "config.yaml", "config.yml",
                               "config.json") or low.endswith((".csv", ".tsv", ".jsonl")) or \
                            (low.endswith(".json") and "history" in low):
                        full = os.path.join(dirpath, n)
                        with open(full, "rb") as f:
                            out.append((os.path.relpath(full, root).replace("\\", "/"), f.read()))
        else:
            with open(p, "rb") as f:
                out.append((os.path.basename(p), f.read()))
    return out


FETCH_MAX_RUNS = 200


def _plain(v):
    """A JSON-safe copy of what the W&B client returns: numbers, text, lists and dictionaries; NaN, infinity and
    objects (media, tables) left out."""
    if isinstance(v, bool) or v is None or isinstance(v, str):
        return v
    if isinstance(v, (int, float)):
        return v if math.isfinite(v) else None
    if isinstance(v, dict):
        out = {str(k): _plain(x) for k, x in v.items()}
        return {k: x for k, x in out.items() if x is not None}
    if isinstance(v, (list, tuple)):
        return [x for x in (_plain(x) for x in v) if x is not None]
    return None


def fetch_wandb(project: str, run_ids=None, api=None) -> list:
    """Runs read from W&B with its client (an optional extra, using the login already on this computer), written as
    the files read_wandb reads: a runs table (id, name, state, config, summary), the full history (scan_history,
    never the sampled history()) and each run's metadata. Returns [(relative path, bytes)]. project:
    "entity/project". Blocked unless the network mode allows "trackers"; nothing falls back."""
    project = (project or "").strip().strip("/")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", project):
        raise EvidenceError("Give the W&B project as entity/project.")
    ids = [str(i).strip() for i in (run_ids or []) if str(i).strip()]
    if any(not re.fullmatch(r"[\w-]+", i) for i in ids):
        raise EvidenceError("Run ids are letters, digits, '-' and '_' (the last part of a run's W&B address).")
    try:
        net.check("trackers", what="Reading runs from W&B")
    except net.NetworkBlocked as e:
        raise EvidenceError(str(e), 403)
    if api is None:
        try:
            import wandb  # optional: pip install wandb
        except ImportError:
            raise EvidenceError("Reading runs from W&B needs its client (pip install wandb), logged in with "
                                "'wandb login'. Or export the runs and add the files.")
        api = wandb.Api(timeout=30)
    try:
        if ids:
            runs = [api.run(f"{project}/{i}") for i in ids]
        else:
            runs = list(itertools.islice(api.runs(project), FETCH_MAX_RUNS + 1))
            if len(runs) > FETCH_MAX_RUNS:
                raise EvidenceError(f"{project} has more than {FETCH_MAX_RUNS} runs. Name the runs to read.")
        table, history, files = [], [], []
        for r in runs:
            rid = str(r.id)
            summary = getattr(r.summary, "_json_dict", None)
            table.append({"id": rid, "name": str(r.name or rid), "state": str(r.state or ""),
                          "config": json.dumps(_plain(dict(r.config)) or {}),
                          "summary": json.dumps(_plain(dict(summary if isinstance(summary, dict) else r.summary)) or {})})
            meta = _plain(getattr(r, "metadata", None) or {})
            if meta:
                files.append((f"wandb_api/{rid}/files/wandb-metadata.json", json.dumps(meta, indent=1).encode()))
            for row in r.scan_history(page_size=1000):
                rec = {k: v for k, v in (_plain(dict(row)) or {}).items() if not isinstance(v, (dict, list))}
                if "_step" in rec:
                    history.append({"run_id": rid, **rec})
    except EvidenceError:
        raise
    except Exception as e:   # the client's own errors: no login, no such project or run, no connection
        raise EvidenceError(f"W&B didn't answer for {project}: {type(e).__name__}: {str(e)[:200]}", 502)
    if not table:
        raise EvidenceError(f"{project} has no runs.")
    buf = io.StringIO()
    w = csv.DictWriter(buf, ["id", "name", "state", "config", "summary"], lineterminator="\n")
    w.writeheader()
    w.writerows(table)
    files.insert(0, ("wandb_api/runs.csv", buf.getvalue().encode("utf-8")))
    if history:
        files.insert(1, ("wandb_api/history.jsonl", "".join(json.dumps(h) + "\n" for h in history).encode("utf-8")))
    return files
