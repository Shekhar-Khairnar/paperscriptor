"""The evidence gate for edits: which contradictions with the author's results an edit would add.

Used by the pipeline (automatic fixes that add one are refused) and by editor chat (the change is kept, with a
warning the author reviews). Only contradictions count: a claim that needs review never blocks an edit, and a
contradiction already in the old text is not blamed on the edit. Without evidence the gate does nothing; the older
number guard (guards.py) still applies.
"""

import json
from collections import Counter

from .. import evidence
from .extract import scan_text
from .numerical import Evidence, check_scan
from .report import REASON_TEXT


def load_evidence(run: str) -> Evidence | None:
    """The project's active observations, or None when it has no results to check against."""
    if not run or not evidence.has_store(run):
        return None
    obs = evidence.open_store(run).observations()
    return Evidence(obs) if obs else None


def contradictions(text: str, ev: Evidence, path: str = "snippet.tex") -> list:
    return [c for c in check_scan(scan_text(text, path), ev) if c["status"] == "contradicted"]


def _key(c: dict) -> str:
    ctx = {k: v for k, v in (c.get("context") or {}).items()}
    return json.dumps([c["type"], ctx, (c.get("reported") or {}).get("value"),
                       (c.get("reported") or {}).get("text")], sort_keys=True, default=str)


def new_contradictions(old: str, new: str, ev: Evidence | None, path: str = "snippet.tex") -> list:
    """Contradictions in new that old didn't already have (counted, so a second copy of an error is new)."""
    if ev is None or not new:
        return []
    before = Counter(_key(c) for c in contradictions(old or "", ev, path))
    out = []
    for c in contradictions(new, ev, path):
        k = _key(c)
        if before[k]:
            before[k] -= 1
        else:
            out.append(c)
    return out


def describe(c: dict) -> str:
    """One line for the author: what was written, what it was read as, and what the results give."""
    if c["type"] == "consistency":
        return f"\"{c['anchor']['text']}\" ({c['anchor'].get('section') or 'the paper'}): {c.get('message', '')}"
    ctx = c.get("context") or {}
    what = ", ".join(f"{v}" for k, v in ctx.items() if k in ("model", "metric", "split", "dataset") and v)
    if c["type"] == "comparison":
        calc = (c.get("calculation") or {}).get("expression", "")
        return f"\"{c['anchor']['text']}\" ({what}): {REASON_TEXT.get(c['reason'], c['reason'])}" + \
            (f" ({calc})" if calc else "")
    got = ", ".join(e["value"] for e in c.get("evidence") or [])
    if c["type"] == "difference":
        got = (c.get("calculation") or {}).get("result", got)
    return f"{c['anchor']['text']} ({what}): your results give {got}"
