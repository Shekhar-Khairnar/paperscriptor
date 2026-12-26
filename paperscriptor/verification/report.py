"""Running a verification of a project and keeping its report.

The report is saved beside the evidence (<project>/evidence/reports/latest.json, never in paper/) with the hashes of
the manuscript files it read and of the active evidence snapshots. When either changes, the saved report is stale:
latest_report() marks every claim "stale" until the project is checked again. Projects without an evidence store are
checked too: every measured number then needs review, and the consistency check (consistency.py) still compares the
parts of the paper with each other and with its tables. Their report is saved, but no evidence store is created.
"""

import csv
import hashlib
import io
import json
import os
import threading
import time
from types import SimpleNamespace
from typing import Any

from .. import evidence, journal, workspace
from .consistency import CONSISTENCY_VERSION, check_consistency
from .extract import scan_project
from .numerical import (ALIASES_VERSION, FORMULA_VERSION, Evidence, _compare_value, _evidence_ref, check_scan, dec,
                        places_of, show)

SCHEMA_VERSION = 1
STATUSES = ("direct", "derived", "review", "contradicted")
REASON_TEXT = {
    "unique_context_match": "matches the one result with this context",
    "unit_conversion": "matches after converting a fraction to a percent",
    "calculation_matches": "the calculation from your results gives this value",
    "comparison_supported": "your results support this comparison",
    "mean_of_runs": "matches the mean of your runs",
    "median_of_runs": "matches the median of your runs",
    "best_of_runs": "this is the best run, not the mean",
    "not_mean_of_runs": "this isn't the mean of your runs",
    "within_variation": "the difference is within the variation between runs, so it can be chance",
    "ambiguous_context": "several results fit; say which model, split or dataset is meant",
    "no_matching_observation": "no result with this measure and context in your evidence",
    "no_evidence_for_metric": "your evidence has no results for this measure",
    "fewer_runs": "your results have fewer runs than this",
    "unknown_value": "the matching result is empty in your file",
    "attributed_result": "the sentence cites a paper: is this your result or theirs?",
    "approximate_without_tolerance": "approximate wording; the value doesn't match at the precision shown",
    "unit_mismatch": "the units don't match",
    "comparison_needs_context": "the comparison names no clear pair of models and one measure",
    "direction_unknown": "for this measure the app doesn't know if a high or a low value is better; say it under New figure",
    "significance_without_test": "significance is claimed but your results have no test",
    "nonpositive_baseline": "a relative change needs a positive baseline",
    "value_mismatch": "your results give a different value",
    "sign_mismatch": "your results give the opposite sign",
    "count_mismatch": "your results give a different count",
    "calculation_mismatch": "the calculation from your results gives a different value",
    "comparison_contradicted": "your results show the opposite",
    "linked_by_author": "matches the result you linked",
    "link_missing": "the result you linked is no longer in your evidence; link it again",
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
    said = evidence.measures.own(store.dir)
    return _hash([f"{s['id']}={s['active_snapshot_id']}" for s in store.list_sources()] + [f"{m}: {b} is better" for m, b in sorted(said.items())])


def _report_path(run: str) -> str:
    return os.path.join(run, evidence.store.EVIDENCE_DIR, "reports", "latest.json")


def verify_project(run: str, cancelled=None, save: bool = True, main: str | None = None, progress=None,
                   observations: list | None = None) -> dict:
    """main: the main file, when the editor state doesn't exist yet (the end of a pipeline run). progress(phase) is
    called before each phase; it may raise to stop the check (a background job does that when it is cancelled).
    observations: check against these instead of the active evidence (a staged results refresh; not saved)."""
    state = {"main": main} if main else workspace.load_state(run)
    paper = os.path.join(run, "paper")
    if progress:
        progress("reading the paper")
    scan = scan_project(paper, state["main"], cancelled)
    store = evidence.open_store(run) if evidence.has_store(run) else None
    if progress:
        progress("checking numbers")
    if observations is None:
        observations = store.observations() if store else []
    ev = Evidence(observations)
    claims = check_scan(scan, ev)
    if progress:
        progress("comparing parts of the paper")
    claims = check_consistency(scan, ev, claims) + claims
    _apply_decisions(claims, store, observations)
    seen: dict = {}
    for c in claims:  # the same sentence twice in one file: keep ids unique and stable
        n = seen.get(c["claim_id"], 0)
        seen[c["claim_id"]] = n + 1
        if n:
            c["claim_id"] += f"-{n + 1}"
        c["freshness"] = "current"
        c["schema_version"] = SCHEMA_VERSION
        c["explanation"] = c.get("message") or REASON_TEXT.get(c["reason"], c["reason"])
    counts = {s: sum(1 for c in claims if c["status"] == s) for s in STATUSES}
    between = sum(1 for c in claims if c["type"] == "consistency")
    numbers = sum(len(u.numbers) for u in scan.units)
    defined = {d["name"] for d in scan.definitions}
    hidden = sorted({m["name"] for m in scan.macros if m["name"] in defined})
    coverage = {
        "files": sorted(scan.files), "missing_inputs": scan.missing, "complete": scan.complete and not hidden,
        "numbers_found": numbers, "numbers_checked": sum(1 for c in claims if c["type"] not in ("comparison", "consistency")),
        "skipped_regions": scan.skipped, "macros_with_numbers": scan.definitions, "hidden_numbers": hidden,
        "unknown_macros": sorted({m["name"] for m in scan.macros})[:50],
    }
    if not claims:
        message = "No claims checked."
    elif not ev.obs:
        message = "No evidence yet: every measured number needs review. Add your results files first."
    else:
        message = ", ".join(f"{counts[s]} {s}" for s in STATUSES if counts[s])
    if between:
        message += f" {between} disagreement{'s' if between > 1 else ''} between parts of the paper."
    report: dict[str, Any] = {"schema_version": SCHEMA_VERSION, "created": time.time(), "main": state["main"],
              "revision": manuscript_revision(scan.files), "evidence_version": evidence_version(store),
              "aliases_version": ALIASES_VERSION, "formula_version": FORMULA_VERSION,
              "consistency_version": CONSISTENCY_VERSION, "freshness": "current",
              "summary": dict(counts, claims=len(claims), consistency=between), "message": message, "coverage": coverage,
              "claims": claims}
    if save:
        save_report(run, report)
    return report


def save_report(run: str, report: dict) -> None:
    """Keep a report as the project's latest (a background check saves only when it finished and wasn't cancelled)."""
    path = _report_path(run)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{threading.get_ident()}.part"      # a background check may save at the same moment
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=1)
    journal.patiently(os.replace, tmp, path)
    if evidence.has_store(run):
        evidence.open_store(run).save_claims(report["revision"], report["claims"])


def current_revision(run: str, main: str | None = None) -> tuple[str, int]:
    """The manuscript revision now and its size in characters (the files the main file includes)."""
    from .extract import reachable_files
    files, _ = reachable_files(os.path.join(run, "paper"), main or workspace.load_state(run)["main"])
    return manuscript_revision(files), sum(len(t) for t in files.values())


def _apply_decisions(claims: list, store, observations: list | None = None) -> None:
    """Author decisions: a link picks the observation for a claim (by logical key, so it survives new snapshots); an
    exception records why a finding is acceptable without changing its status."""
    if store is None:
        return
    by_claim: dict = {}
    for d in store.decisions():
        by_claim.setdefault(d["claim_id"], []).append(d)
    for c in claims:
        history = by_claim.get(c["claim_id"], [])
        if not history:
            continue
        c["decisions"] = [{"action": d["action"], "reason": d["reason"], "time": d["time"]} for d in history]
        exceptions = [d for d in history if d["action"] == "exception"]
        if exceptions:
            c["exception"] = exceptions[-1]["reason"]
        links = [d for d in history if d["action"] in ("link", "unlink")]
        if not links or links[-1]["action"] != "link" or c["type"] != "value":
            continue
        key = json.loads(links[-1]["reason"]).get("logical_key", "")
        obs = [o for o in observations if o["logical_key"] == key] if observations is not None else \
            store.observations(key=key)
        c["linked_by_author"] = True
        if len(obs) != 1 or obs[0]["decimal_value"] is None:
            c.update(status="review", reason="link_missing", evidence=[], calculation=None)
            continue
        r = c["reported"]
        n = SimpleNamespace(value=r["value"], percent=r.get("percent", False), decimals=r.get("decimals", 0),
                            approx=r.get("approximate", False))
        status, reason, calc = _compare_value(n, obs[0])
        c.update(status=status, reason="linked_by_author" if status == "direct" else reason,
                 evidence=[_evidence_ref(obs[0])], calculation=calc)
        c.pop("candidates", None)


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
    between = sum(1 for c in report["claims"] if c["type"] == "consistency" and c["status"] == "contradicted")
    if s["contradicted"] - between:
        out.append(f"{s['contradicted'] - between} claim(s) contradict your results")
    if between:
        out.append(f"{between} statement(s) disagree with another part of the paper")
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
        for m in c.get("mentions") or []:
            lines.append(f"{'':15}{m.get('section') or 'elsewhere'} ({m['path']}:{m['line']}): \"{m['text']}\"")
        for m in c.get("also_matches") or []:
            lines.append(f"{'':15}the value written matches a result with "
                         + ", ".join(f"{k}={v}" for k, v in m["differs_in"].items()))
    cov = report["coverage"]
    if cov["missing_inputs"]:
        lines.append("Not found: " + ", ".join(cov["missing_inputs"]))
    if cov["hidden_numbers"]:
        lines.append("Not checked (numbers inside macros): " + ", ".join(cov["hidden_numbers"]))
    return "\n".join(lines)


def find_claim(report: dict, claim_id: str) -> dict | None:
    return next((c for c in report["claims"] if c["claim_id"] == claim_id), None)


def source_row(store, ref: dict) -> dict:
    """The evidence cell in its file: the header and the row (CSV/TSV), or the JSON pointer and value."""
    snap = store.snapshot(ref["snapshot_id"])
    src: dict = next((s for s in store.list_sources() if s["id"] == snap["source_id"]), {})
    out = {"source": src.get("display_name", ""), "snapshot_id": snap["id"], "sha256": snap["sha256"],
           "format": snap["format"], "value": ref["value"], "unit": ref["unit"]}
    if ref.get("pointer"):
        out["pointer"] = ref["pointer"]
        return out
    text = store.content(snap["id"]).replace("\r\n", "\n").replace("\r", "\n")
    delim = "\t" if snap["format"] == "tsv" else ","
    rows = list(csv.reader(io.StringIO(text, newline=""), delimiter=delim))
    header = rows[0] if rows else []
    data = [r for r in rows[1:] if any(c.strip() for c in r)]
    rec = ref.get("record") or 0
    row = data[rec - 1] if 0 < rec <= len(data) else []
    col = header.index(ref["column"]) if ref.get("column") in header else -1
    out.update(header=header, row=row, column=col, record=rec, line_start=ref.get("line_start"),
               line_end=ref.get("line_end"))
    return out


def claim_detail(run: str, claim_id: str) -> dict | None:
    """A claim of the latest report with its evidence cells, candidates and decision history."""
    report = latest_report(run)
    claim = find_claim(report, claim_id) if report else None
    if report is None or claim is None:
        return None
    store = evidence.open_store(run) if evidence.has_store(run) else None  # never create one just to read
    claim = dict(claim)
    refs = [e for e in claim.get("evidence") or [] if e.get("snapshot_id")]  # table cells have no snapshot
    claim["sources"] = [source_row(store, e) for e in refs] if store else []
    claim["candidate_sources"] = [dict(source_row(store, e), logical_key=_key_of(store, e))
                                  for e in claim.get("candidates") or []] if store else []
    claim["history"] = store.decisions(claim_id) if store else []
    claim["proposal"] = proposal(claim)
    claim["report_freshness"] = report["freshness"]
    return claim


def _key_of(store, ref: dict) -> str:
    obs = [o for o in store.observations(snapshot_id=ref["snapshot_id"], active_only=False)
           if o["id"] == ref["observation_id"]]
    return obs[0]["logical_key"] if obs else ""


def proposal(claim: dict) -> dict | None:
    """The exact replacement for a contradicted value: the evidence value at the precision and in the form the paper
    used (percent stays percent, the original suffix is kept). None when there is nothing safe to propose."""
    table = claim["type"] == "consistency" and claim.get("kind") == "table" and claim.get("claim_type") == "value"
    if claim["type"] != "value" and not table or claim["status"] != "contradicted" or \
            len(claim.get("evidence") or []) != 1 or not claim.get("reported"):
        return None
    ref, r = claim["evidence"][0], claim["reported"]
    v = dec(ref["decimal"])
    if v is None:
        return None
    if r.get("percent") and (ref["unit"] or "").lower() in ("fraction", "", "ratio", "proportion"):
        v = v * 100
    places = r.get("decimals", 0)
    shown = show(v, places) if places < places_of(v) else v
    old = claim["anchor"]["text"]
    digits = old.lstrip("+-−").split("\\")[0].rstrip("% ")
    tail = old[old.find(digits) + len(digits):] if digits and digits in old else ""
    new = f"{shown:f}" + tail
    if old.startswith("−") and new.startswith("-"):
        new = "−" + new[1:]
    a = claim["anchor"]
    return {"path": a["path"], "line": a["line"], "ch": a["ch"], "len16": a["len16"], "start": a["start"],
            "end": a["end"], "old": old, "new": new}


def export(report: dict, fmt: str = "md") -> str:
    """A shareable summary: claims, statuses, reasons and values. No source file contents, absolute paths, hashes of
    private files or secrets."""
    rows = [{"path": c["anchor"]["path"], "line": c["anchor"]["line"], "text": c["anchor"]["text"],
             "status": c["status"], "reason": c["reason"], "explanation": c["explanation"],
             "context": c.get("context") or {}, "evidence_values": [e["value"] for e in c.get("evidence") or []],
             "exception": c.get("exception"),
             "also_in": [f"{m.get('section') or ''} {m['path']}:{m['line']} ({m['text']})".strip()
                         for m in c.get("mentions") or []]} for c in report["claims"]]
    if fmt == "json":
        return json.dumps({"schema_version": SCHEMA_VERSION, "summary": report["summary"],
                           "freshness": report["freshness"], "claims": rows}, indent=1, ensure_ascii=False)
    s = report["summary"]
    out = ["# Results check", "", f"{report['message']}." + (" This report is out of date." if
                                                            report["freshness"] == "stale" else ""), "",
           "| Status | Count |", "|---|---|"] + [f"| {k} | {s[k]} |" for k in STATUSES] + [""]
    for status in ("contradicted", "review"):
        part = [r for r in rows if r["status"] == status]
        if part:
            out += [f"## {status.capitalize()}", ""]
            for r in part:
                ctx = ", ".join(f"{k}={v}" for k, v in r["context"].items() if v not in (None, "", []))
                line = f"- {r['path']}:{r['line']} `{r['text']}`: {r['explanation']}"
                if ctx:
                    line += f" ({ctx})"
                if r["evidence_values"]:
                    line += f"; results: {', '.join(r['evidence_values'])}"
                if r["also_in"]:
                    line += f"; see {', '.join(r['also_in'][:3])}"
                if r["exception"]:
                    line += f". Author's note: {r['exception']}"
                out.append(line)
            out.append("")
    return "\n".join(out)
