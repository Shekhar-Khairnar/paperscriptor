"""Running a verification of a project and keeping its report.

The report is saved beside the evidence (<project>/evidence/reports/latest.json, never in paper/) with the hashes of
the manuscript files it read and of the active evidence snapshots. When either changes, the saved report is stale:
latest_report() marks every claim "stale" until the project is checked again. Projects without an evidence store are
checked too (every measured number then needs review), but nothing is written for them.
"""

import hashlib
import json
import os
import time

from .. import evidence, workspace
from .extract import scan_project
from .numerical import ALIASES_VERSION, FORMULA_VERSION, Evidence, check_scan

SCHEMA_VERSION = 1
STATUSES = ("direct", "derived", "review", "contradicted")
REASON_TEXT = {
    "unique_context_match": "matches the one result with this context",
    "unit_conversion": "matches after converting a fraction to a percent",
    "calculation_matches": "the calculation from your results gives this value",
    "comparison_supported": "your results support this comparison",
    "ambiguous_context": "several results fit; say which model, split or dataset is meant",
    "no_matching_observation": "no result with this measure and context in your evidence",
    "no_evidence_for_metric": "your evidence has no results for this measure",
    "unknown_value": "the matching result is empty in your file",
    "attributed_result": "the sentence cites a paper: is this your result or theirs?",
    "approximate_without_tolerance": "approximate wording; the value doesn't match at the precision shown",
    "unit_mismatch": "the units don't match",
    "comparison_needs_context": "the comparison names no clear pair of models and one measure",
    "significance_without_test": "significance is claimed but your results have no test",
    "nonpositive_baseline": "a relative change needs a positive baseline",
    "value_mismatch": "your results give a different value",
    "sign_mismatch": "your results give the opposite sign",
    "count_mismatch": "your results give a different count",
    "calculation_mismatch": "the calculation from your results gives a different value",
    "comparison_contradicted": "your results show the opposite",
}


def _hash(items) -> str:
    h = hashlib.sha256()
    for item in items:
        h.update(item.encode("utf-8", errors="replace"))
        h.update(b"\0")
    return h.hexdigest()[:16]


def manuscript_revision(files: dict) -> str:
    return _hash(f"{p}\n{t}" for p, t in sorted(files.items()))


def evidence_version(store) -> str:
    if store is None:
        return "none"
    return _hash(f"{s['id']}={s['active_snapshot_id']}" for s in store.list_sources())


def _report_path(run: str) -> str:
    return os.path.join(run, evidence.store.EVIDENCE_DIR, "reports", "latest.json")


def verify_project(run: str, cancelled=None, save: bool = True, main: str | None = None) -> dict:
    """main: the main file, when the editor state doesn't exist yet (the end of a pipeline run)."""
    state = {"main": main} if main else workspace.load_state(run)
    paper = os.path.join(run, "paper")
    scan = scan_project(paper, state["main"], cancelled)
    store = evidence.open_store(run) if evidence.has_store(run) else None
    ev = Evidence(store.observations() if store else [])
    claims = check_scan(scan, ev)
    seen: dict = {}
    for c in claims:  # the same sentence twice in one file: keep ids unique and stable
        n = seen.get(c["claim_id"], 0)
        seen[c["claim_id"]] = n + 1
        if n:
            c["claim_id"] += f"-{n + 1}"
        c["freshness"] = "current"
        c["schema_version"] = SCHEMA_VERSION
        c["explanation"] = REASON_TEXT.get(c["reason"], c["reason"])
    counts = {s: sum(1 for c in claims if c["status"] == s) for s in STATUSES}
    numbers = sum(len(u.numbers) for u in scan.units)
    defined = {d["name"] for d in scan.definitions}
    hidden = sorted({m["name"] for m in scan.macros if m["name"] in defined})
    coverage = {
        "files": sorted(scan.files), "missing_inputs": scan.missing, "complete": scan.complete and not hidden,
        "numbers_found": numbers, "numbers_checked": sum(1 for c in claims if c["type"] != "comparison"),
        "skipped_regions": scan.skipped, "macros_with_numbers": scan.definitions, "hidden_numbers": hidden,
        "unknown_macros": sorted({m["name"] for m in scan.macros})[:50],
    }
    if not claims:
        message = "No claims checked."
    elif not ev.obs:
        message = "No evidence yet: every measured number needs review. Add your results files first."
    else:
        message = ", ".join(f"{counts[s]} {s}" for s in STATUSES if counts[s])
    report = {"schema_version": SCHEMA_VERSION, "created": time.time(), "main": state["main"],
              "revision": manuscript_revision(scan.files), "evidence_version": evidence_version(store),
              "aliases_version": ALIASES_VERSION, "formula_version": FORMULA_VERSION, "freshness": "current",
              "summary": dict(counts, claims=len(claims)), "message": message, "coverage": coverage,
              "claims": claims}
    if save and store is not None:
        path = _report_path(run)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".part"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=1)
        os.replace(tmp, path)
        store.save_claims(report["revision"], claims)
    return report


def latest_report(run: str) -> dict | None:
    """The saved report, with freshness recomputed: stale when the manuscript or the active evidence changed."""
    path = _report_path(run)
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        report = json.load(f)
    from .extract import reachable_files
    files, _ = reachable_files(os.path.join(run, "paper"), report["main"])
    store = evidence.open_store(run) if evidence.has_store(run) else None
    if manuscript_revision(files) != report["revision"] or evidence_version(store) != report["evidence_version"]:
        report["freshness"] = "stale"
        for c in report["claims"]:
            c["freshness"] = "stale"
    return report


def blocking(report: dict, strict: bool = False) -> list[str]:
    """Why a check should fail (exit code 1). Contradictions always; with strict, also open reviews, incomplete
    coverage and a manuscript with no checked claims."""
    out = []
    s = report["summary"]
    if s["contradicted"]:
        out.append(f"{s['contradicted']} claim(s) contradict your results")
    if strict:
        if s["review"]:
            out.append(f"{s['review']} claim(s) need review")
        cov = report["coverage"]
        if not cov["complete"]:
            parts = []
            if cov["missing_inputs"]:
                parts.append("missing files " + ", ".join(cov["missing_inputs"]))
            if cov["hidden_numbers"]:
                parts.append("numbers inside macros " + ", ".join(cov["hidden_numbers"]))
            if any("cancelled" in x["what"] for x in cov["skipped_regions"]):
                parts.append("the check was cancelled")
            out.append("coverage is incomplete: " + "; ".join(parts or ["see coverage"]))
        if not s["claims"]:
            out.append("no claims checked")
    return out


def render_text(report: dict) -> str:
    lines = [f"Checked {len(report['coverage']['files'])} file(s) from {report['main']}: {report['message']}."]
    order = {"contradicted": 0, "review": 1, "derived": 2, "direct": 3}
    for c in sorted(report["claims"], key=lambda c: (order[c["status"]], c["anchor"]["path"], c["anchor"]["start"])):
        a = c["anchor"]
        ctx = c.get("context") or {}
        ctx_text = ", ".join(f"{k}={v}" for k, v in ctx.items() if v not in (None, [], ""))
        lines.append(f"[{c['status'].upper():12}] {a['path']}:{a['line']}  \"{a['text']}\"  {c['explanation']}"
                     + (f"  ({ctx_text})" if ctx_text else ""))
        for e in c.get("evidence") or []:
            where = e.get("pointer") or f"record {e.get('record')}, column {e.get('column')}"
            lines.append(f"{'':15}evidence: {e['value']} {e['unit']} at {where}")
        if c.get("calculation") and c["calculation"].get("expression"):
            lines.append(f"{'':15}calculation: {c['calculation']['expression']}")
        for m in c.get("also_matches") or []:
            lines.append(f"{'':15}the value written matches a result with "
                         + ", ".join(f"{k}={v}" for k, v in m["differs_in"].items()))
    cov = report["coverage"]
    if cov["missing_inputs"]:
        lines.append("Not found: " + ", ".join(cov["missing_inputs"]))
    if cov["hidden_numbers"]:
        lines.append("Not checked (numbers inside macros): " + ", ".join(cov["hidden_numbers"]))
    return "\n".join(lines)
