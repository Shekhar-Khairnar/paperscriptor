"""Refreshing a project's results: a rerun's file replaces an evidence source only after the author has reviewed
every statement it affects.

1. stage(): the new file becomes a snapshot that is kept but not active. The paper is checked against the current
   and against the staged results; every statement linked to a result that changed, or whose status changes, is
   listed. Exact replacements are proposed only where they are safe: a single reported value (at the precision and
   in the form the paper used) and a difference whose direction didn't change. Comparisons the new results
   contradict, reversed differences and everything else are listed for the author to rewrite; prose is never
   rewritten here. Numbers that match an old value but aren't linked to it are listed apart, as are figures whose
   caption names a changed result (an image can't be checked, only regenerated).
2. apply(): the accepted replacements are written and the staged snapshot becomes active, as one version of the
   project that records both. The new text is compiled first, outside the project's lock (other changes can
   happen meanwhile); then, holding the lock, the paper and every source's active results and mapping must still
   be what the proposal was made from (409 otherwise: prepare it again), and the files, results, history and
   status are written under a recovery journal (paperscriptor/journal.py): an apply that stops half way is rolled
   back as a whole, whether by an error or a crash.
3. cancel() leaves the paper and the active results as they were. undo() restores both together, the same way.

The original results file is never written to; snapshots keep its content as received.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid
from typing import Any

from .. import evidence, journal, locking
from ..workspace import build as wbuild
from ..workspace import live as wlive
from ..workspace import project as wsp
from . import report as vreport
from .extract import reachable_files
from .numerical import dec, show

REFRESH_DIR = "refresh"
JOURNAL = "journal.json"      # the journal of versions before the shared one (read by recover() only)


class RefreshError(Exception):
    def __init__(self, msg: str, code: int = 400, details: dict | None = None):
        super().__init__(msg)
        self.code = code
        self.details = details or {}


def _dir(run: str) -> str:
    return os.path.join(run, evidence.store.EVIDENCE_DIR, REFRESH_DIR)


def _rel(rid: str) -> str:
    return f"{evidence.store.EVIDENCE_DIR}/{REFRESH_DIR}/{rid}.json"


def _path(run: str, rid: str) -> str:
    if not re.fullmatch(r"r_[0-9a-f]{10}", rid or ""):
        raise RefreshError("Unknown refresh.", 404)
    return os.path.join(_dir(run), f"{rid}.json")


def _base(store) -> dict:
    """What a proposal depends on besides the text: every source's active snapshot and mapping (a calculation can
    combine results of several sources)."""
    return {s["id"]: [s["active_snapshot_id"], s["mapping_confirmed"],
                      hashlib.sha256(json.dumps(s["mapping"], sort_keys=True).encode()).hexdigest()[:16]]
            for s in store.list_sources()}


def _save(run: str, prop: dict) -> None:
    os.makedirs(_dir(run), exist_ok=True)
    path = _path(run, prop["id"])
    with open(path + ".part", "w", encoding="utf-8") as f:
        json.dump(prop, f, indent=1)
    journal.patiently(os.replace, path + ".part", path)


def get(run: str, rid: str) -> dict:
    recover(run)
    path = _path(run, rid)
    if not os.path.exists(path):
        raise RefreshError("Unknown refresh.", 404)
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _paper_files(run: str) -> dict:
    return reachable_files(os.path.join(run, "paper"), wsp.load_state(run)["main"])[0]


# --------------------------------------------------------------------------- staging
def stage(run: str, name: str, data, mapping=None, origin: str = "web") -> dict:
    """Stage a new version of an existing results file and list what it changes in the paper (nothing is written to
    the paper or made active)."""
    recover(run)
    if not evidence.has_store(run):
        raise RefreshError("This project has no results yet. Add the file with Add results first.", 404)
    store = evidence.open_store(run)
    try:
        src = store.get_source(name)
    except evidence.EvidenceError:
        raise RefreshError(f"'{name}' isn't one of this project's results files. Add it with Add results, or "
                           "choose the file it replaces.", 404)
    if src["kind"] != "table" or not src["active_snapshot_id"]:
        raise RefreshError(f"'{name}' is not a results table.")
    old_snap = src["active_snapshot_id"]
    base = _base(store)
    try:
        new = store.import_table(src["display_name"], data, mapping if mapping is not None else src["mapping"],
                                 origin=origin, confirm=bool(src["mapping_confirmed"]), activate=False)
    except evidence.EvidenceError as e:
        raise RefreshError(str(e), e.code)
    files = _paper_files(run)
    prop: dict[str, Any] = {
        "id": "r_" + uuid.uuid4().hex[:10], "created": time.time(), "status": "open",
        "source": src["display_name"], "source_id": src["id"], "old_snapshot": old_snap, "new_snapshot": new["id"],
        "revision": vreport.manuscript_revision(files), "base": base, "errors": new.get("errors") or [],
        "items": [], "possible": [], "figures": [], "diff": None,
    }
    if new["id"] == old_snap:
        prop["status"] = "unchanged"
        _save(run, prop)
        return prop
    diff = store.diff(old_snap, new["id"])
    prop["diff"] = _diff_view(diff)
    old_obs = store.observations()
    new_obs = [o for o in old_obs if o["source_id"] != src["id"]] + store.observations(snapshot_id=new["id"])
    old_rep = vreport.verify_project(run, save=False, observations=old_obs)
    new_rep = vreport.verify_project(run, save=False, observations=new_obs)
    if old_rep["revision"] != new_rep["revision"] or vreport.manuscript_revision(_paper_files(run)) != prop["revision"]:
        raise RefreshError("The paper changed while the refresh was prepared. Try again.", 409)
    if _base(store) != base:
        raise RefreshError("The results changed while the refresh was prepared. Try again.", 409)
    changed = {e["key"] for k in ("changed", "unit_changed", "removed", "duplicate") for e in diff[k]}
    key_of = {o["id"]: o["logical_key"] for o in old_obs + new_obs}
    prop["items"] = _items(old_rep["claims"], new_rep["claims"], changed, key_of)
    seen = {i["claim_id"] for i in prop["items"]}
    prop["possible"] = _possible(old_rep["claims"], diff, seen)
    prop["figures"] = _figures(files, diff, {wlive.out_of(p)[:-4] for p in wsp._snapshot(run) if wlive.kind_of(p) == "figure"})
    _save(run, prop)
    return prop


def _diff_view(diff: dict) -> dict:
    """The diff for people: what changed, by result identity (row order never matters)."""
    def value(obs):
        return [o["raw_value"] for o in obs]
    out: dict[str, Any] = {k: len(v) for k, v in diff.items()}
    out["entries"] = [{"kind": k, "dims": e["dims"], "old": value(e["old"]), "new": value(e["new"]),
                       "old_unit": (e["old"] or [{}])[0].get("unit"), "new_unit": (e["new"] or [{}])[0].get("unit")}
                      for k in ("changed", "unit_changed", "added", "removed", "duplicate") for e in diff[k]][:200]
    return out


def _vals(claim: dict) -> list[str]:
    return [f"{_label(r['dims'])} {r['value']}" for r in claim.get("evidence") or []]


def _label(dims: dict) -> str:
    return " ".join(str(dims[k]) for k in ("model", "split", "metric") if dims.get(k))


def _sign(claim: dict) -> int:
    ev = claim.get("evidence") or []
    if len(ev) != 2:
        return 0
    a, b = dec(ev[0]["decimal"]), dec(ev[1]["decimal"])
    if a is None or b is None:
        return 0
    return (a > b) - (a < b)


def _items(old_claims: list, new_claims: list, changed: set, key_of: dict) -> list:
    new_by_id = {c["claim_id"]: c for c in new_claims}
    items: list[dict] = []
    for old in old_claims:
        new = new_by_id.get(old["claim_id"])
        if new is None:
            continue
        linked = any(key_of.get(r.get("observation_id")) in changed for r in old.get("evidence") or [])
        if not linked and new["status"] == old["status"]:
            continue
        item: dict[str, Any] = {
            "id": f"i{len(items) + 1}", "claim_id": old["claim_id"], "type": old["type"], "anchor": old["anchor"],
            "old_status": old["status"], "new_status": new["status"], "explanation": new.get("explanation", ""),
            "before": _vals(old), "after": _vals(new),
            "calculation_before": (old.get("calculation") or {}).get("expression"),
            "calculation_after": (new.get("calculation") or {}).get("expression"),
            "patch": None, "kind": "review", "why": "",
        }
        patch = vreport.proposal(new) if new["status"] == "contradicted" else None
        means = [(c.get("calculation") or {}) for c in (old, new)]
        if old["reason"] == "mean_of_runs" and means[1].get("operation") == "mean":      # a mean stays a mean of the new runs
            item["before"], item["after"] = [means[0]["result"]], [means[1]["result"]]
            if new["status"] != "derived":
                patch = vreport.proposal({**new, "status": "contradicted", "evidence": [{**new["evidence"][0], "decimal": means[1]["result"]}]})
        if old["type"] == "difference" and new["status"] == "contradicted":
            patch = None
            if _sign(old) and _sign(new) and _sign(old) != _sign(new):
                item["kind"] = "reversed"
                item["why"] = ("The difference now goes the other way (" + ", ".join(item["after"]) + "). Rewrite this "
                               "sentence yourself.")
            elif (new.get("calculation") or {}).get("result") is not None:
                patch = _difference_patch(new)
        if patch and not _only_number_changes(patch):
            patch = None
            item["why"] = "The value changed, but this number can't be replaced safely. Edit it yourself."
        if patch:
            item.update(kind="patch", patch={k: patch[k] for k in ("path", "start", "end", "old", "new", "line")},
                        why=f"{patch['old']} becomes {patch['new']}.")
        elif old["type"] == "comparison" and new["status"] == "contradicted":
            item["kind"] = "conclusion"
            item["why"] = "The new results show the opposite (" + ", ".join(item["after"]) + "). Rewrite this yourself."
        elif not item["why"]:
            if new["status"] == old["status"] and new["status"] in ("direct", "derived"):
                continue   # linked to a changed result, but the value shown still matches at its precision
            item["why"] = f"Was {old['status']}, now {new['status']}: {item['explanation']}."
        items.append(item)
    # statements in the same sentence go together (a value and the conclusion drawn from it)
    by_sentence: dict = {}
    for it in items:
        by_sentence.setdefault((it["anchor"]["path"], it["anchor"].get("sentence")), []).append(it["id"])
    for it in items:
        it["related"] = [i for i in by_sentence[(it["anchor"]["path"], it["anchor"].get("sentence"))] if i != it["id"]]
    return items


def _difference_patch(claim: dict) -> dict | None:
    """A difference whose direction didn't change: the new size at the paper's precision, the suffix kept."""
    r, a = claim["reported"], claim["anchor"]
    got = dec(claim["calculation"]["result"])
    if got is None:
        return None
    old = a["text"]
    m = _NUMBER.search(old)   # "4 percentage points", "+2.5\\%": only the number changes
    if not m:
        return None
    new = old[:m.start()] + f"{show(got, r.get('decimals', 0)):f}" + old[m.end():]
    return {"path": a["path"], "start": a["start"], "end": a["end"], "old": old, "new": new, "line": a["line"]}


_NUMBER = re.compile(r"\d+(?:\.\d+)?")


def _only_number_changes(patch: dict) -> bool:
    """A replacement may change the digits and nothing else (no words, units or LaTeX lost)."""
    return _NUMBER.sub("#", patch["old"]) == _NUMBER.sub("#", patch["new"])


def _possible(old_claims: list, diff: dict, seen: set) -> list:
    """Numbers not linked to any result that equal, at their precision, an old value that changed."""
    olds = []
    for k in ("changed", "unit_changed", "removed"):
        for e in diff[k]:
            for o in e["old"]:
                v = dec(o["decimal_value"])
                if v is not None:
                    olds.append((v, o))
    out = []
    for c in old_claims:
        if c["claim_id"] in seen or c["type"] != "value" or c.get("evidence"):
            continue
        r = c.get("reported") or {}
        value, places = dec(r.get("value")), r.get("decimals", 0)
        if value is None:
            continue
        metric = (c.get("context") or {}).get("metric")
        for v, o in olds:
            if metric and metric != o["metric"] and not (isinstance(metric, list) and o["metric"] in metric):
                continue
            shown = v * 100 if r.get("percent") and (o["unit"] or "").lower() in ("fraction", "") else v
            if show(shown, places) == abs(value):
                out.append({"claim_id": c["claim_id"], "anchor": c["anchor"],
                            "why": f"Not linked to a result, but {r.get('text', value)} matches the old "
                                   f"{_label(o['dims'])} ({o['raw_value']}). Check it yourself."})
                break
    return out


_FIGURE = re.compile(r"\\begin\{figure\*?\}(.*?)\\end\{figure\*?\}", re.S)
_GRAPHIC = re.compile(r"\\includegraphics(?:\[[^\]]*\])?\{([^}]*)\}")
_CAPTION = re.compile(r"\\caption(?:\[[^\]]*\])?\{")


def _figures(files: dict, diff: dict, live: set) -> list:
    """Figures with an image whose caption names a changed result (model or metric): regenerate and recheck them. Not
    the ones the app draws from the results (live: their paths without the ending): those follow by themselves."""
    names = set()
    for k in ("changed", "unit_changed", "removed"):
        for e in diff[k]:
            for d in ("model", "metric"):
                if e["dims"].get(d):
                    names.add(str(e["dims"][d]).lower())
    out = []
    for path, text in files.items():
        for m in _FIGURE.finditer(text):
            body = m.group(1)
            graphics = [g for g in _GRAPHIC.findall(body) if not any(p.endswith(re.sub(r"\.\w+$", "", g.strip())) for p in live)]
            cap = _CAPTION.search(body)
            caption = wsp._braced(body, cap.end() - 1)[1:-1] if cap else ""
            hits = sorted(n for n in names if re.search(rf"(?<![A-Za-z0-9]){re.escape(n)}(?![A-Za-z0-9])", caption, re.I))
            if graphics and hits:
                out.append({"path": path, "line": text.count("\n", 0, m.start()) + 1, "images": graphics,
                            "names": hits, "why": f"The image may show old results ({', '.join(hits)}). Regenerate "
                                                  "it from the new results and check its caption."})
    return out


# --------------------------------------------------------------------------- applying, cancelling, undoing
def _blocks(check: dict | None) -> bool:
    return check is not None and bool(check.get("blocking", check.get("new_errors")))


def _replaced(prop: dict, patches: list, files: dict) -> dict:
    """The new text of every file with an accepted replacement; 409 when a replaced passage changed."""
    new_texts = {}
    for path in sorted({p["patch"]["path"] for p in patches}):
        text = files[path]
        for it in sorted((p for p in patches if p["patch"]["path"] == path), key=lambda p: -p["patch"]["start"]):
            pt = it["patch"]
            if text[pt["start"]:pt["end"]] != pt["old"]:
                raise RefreshError(f"{path}, line {pt['line']} no longer reads '{pt['old']}'. Prepare the refresh "
                                   "again.", 409)
            text = text[:pt["start"]] + pt["new"] + text[pt["end"]:]
        new_texts[path] = text
    return new_texts


def _new_texts(run: str, prop: dict, patches: list, files: dict, store) -> dict:
    """The accepted replacements, and the tables and captions written from the results as the new results give them."""
    after = [o for o in store.observations() if o["source_id"] != prop["source_id"]] + store.observations(snapshot_id=prop["new_snapshot"])
    specs = {p: t for p, t in wsp._snapshot(run).items() if wlive.kind_of(p) == "table"}
    made = wlive.written({**specs, **files}, wlive.Results(run, after))[0] if specs else {}
    texts = {**_replaced(prop, patches, files), **{p: t for p, t in made.items() if p in files}}
    said = wlive.captions({**wsp._snapshot(run), **texts}, wlive.Results(run, after))
    return {**texts, **{p: t for p, t in said.items() if p in files}}


def _still_current(run: str, prop: dict, store) -> dict:
    """The paper's files when the paper and every source's results are still what the proposal was made from."""
    if store.get_source(prop["source_id"])["active_snapshot_id"] != prop["old_snapshot"] or \
            ("base" in prop and _base(store) != prop["base"]):
        raise RefreshError("The results changed since this refresh was prepared. Prepare it again.", 409)
    files = _paper_files(run)
    if vreport.manuscript_revision(files) != prop["revision"]:
        raise RefreshError("The paper changed since this refresh was prepared. Prepare it again.", 409)
    return files


def apply(run: str, rid: str, accept: list | None = None, allow_new_errors: bool = False) -> dict:
    """Write the accepted replacements (None: all of them) and make the staged results active, as one version.

    Before writing, the new text is compiled in run/build (never in the project) and compared with the current
    build. New errors, a PDF that is no longer produced or a build that produces none refuse the apply with code
    422 and the check in details["compile"], unless allow_new_errors. Without a LaTeX engine the check is skipped
    and the result says so. The compile runs without the project's lock; everything is checked again under it."""
    journal.recover(run)
    with locking.project_lock(run):
        prop = get(run, rid)
        if prop["status"] != "open":
            raise RefreshError(f"This refresh is {prop['status']}; it can't be applied again.", 409)
        patches = [i for i in prop["items"] if i["patch"] and (accept is None or i["id"] in accept)]
        unknown = set(accept or []) - {i["id"] for i in prop["items"] if i["patch"]}
        if unknown:
            raise RefreshError(f"No replacement with id {', '.join(sorted(unknown))} in this refresh.")
        store = evidence.open_store(run)
        new_texts = _new_texts(run, prop, patches, _still_current(run, prop, store), store)
        state = wsp.load_state(run)
        for path, text in new_texts.items():
            wsp._check_main(state, path, text)
    check = wbuild.compile_check(run, new_texts) if new_texts else None
    if check is not None and _blocks(check) and not allow_new_errors:
        raise RefreshError(f"{check['note']} Nothing was written.", 422, {"compile": check})
    with locking.project_lock(run):
        prop = get(run, rid)   # another window may have applied or cancelled it meanwhile
        if prop["status"] != "open":
            raise RefreshError(f"This refresh is {prop['status']}; it can't be applied again.", 409)
        files = _still_current(run, prop, store)
        if _new_texts(run, prop, patches, files, store) != new_texts:
            raise RefreshError("The paper changed since this refresh was prepared. Prepare it again.", 409)
        state = wsp.load_state(run)
        before = {p: files[p] for p in new_texts}
        journal.begin(run, f"the results refresh from {prop['source']}",
                      ["paper/" + p for p in new_texts] + [_rel(rid)], {prop["source_id"]: prop["old_snapshot"]})
        try:
            for path, text in new_texts.items():
                wsp._write(wsp._abs(run, path), text)
            store.activate(prop["source_id"], prop["new_snapshot"], expect=prop["old_snapshot"], notify=False)
            n = wsp._commit(run, state, f"Refreshed results from {prop['source']}")
            state["versions"][-1]["evidence"] = {"source_id": prop["source_id"], "from": prop["old_snapshot"],
                                                 "to": prop["new_snapshot"], "refresh": rid}
            left = len([i for i in prop["items"] if i not in patches])
            wsp._event(state, f"Refreshed results from {prop['source']}: {len(patches)} number"
                              f"{'' if len(patches) == 1 else 's'} updated, {left} statement"
                              f"{'' if left == 1 else 's'} left to review (version {n}).", n)
            wsp.save_state(run, state)
            prop.update(status="applied", applied=[p["id"] for p in patches], version=n, applied_at=time.time(),
                        before=before, after={p: _sha(t) for p, t in new_texts.items()}, compile=check)
            _save(run, prop)
            journal.done(run)
        except evidence.EvidenceError as e:
            journal.rollback(run)
            raise RefreshError(f"{e} Prepare the refresh again.", e.code)
        except BaseException:
            journal.rollback(run)
            raise
    rep = vreport.verify_project(run)
    return {"refresh": _public(prop), "version": n, "compile": check,
            "report": {k: rep[k] for k in ("summary", "message", "revision")}}


def cancel(run: str, rid: str) -> dict:
    """Drop a prepared refresh: the paper and the active results stay as they are (the staged snapshot is kept,
    inactive, like any earlier snapshot)."""
    journal.recover(run)
    with locking.project_lock(run):
        prop = get(run, rid)
        if prop["status"] not in ("open", "unchanged"):
            raise RefreshError(f"This refresh is {prop['status']}; there is nothing to cancel.", 409)
        prop["status"] = "cancelled"
        _save(run, prop)
    return _public(prop)


def undo(run: str, rid: str) -> dict:
    """Put back the paper's text and the previous results together, as a new version."""
    journal.recover(run)
    with locking.project_lock(run):
        prop = get(run, rid)
        if prop["status"] != "applied":
            raise RefreshError("Only an applied refresh can be undone.", 409)
        store = evidence.open_store(run)
        if store.get_source(prop["source_id"])["active_snapshot_id"] != prop["new_snapshot"]:
            raise RefreshError("The results changed again since this refresh. Use the version history instead.", 409)
        current = {p: wsp._read(wsp._abs(run, p)) for p in prop["before"]}
        edited = [p for p, t in current.items() if _sha(t) != prop["after"][p]]
        if edited:
            raise RefreshError(f"{', '.join(edited)} changed since the refresh, so it can't be undone on its own. "
                               "Use the version history instead.", 409)
        state = wsp.load_state(run)
        journal.begin(run, f"undoing the results refresh from {prop['source']}",
                      ["paper/" + p for p in prop["before"]] + [_rel(rid)], {prop["source_id"]: prop["new_snapshot"]})
        try:
            for path, text in prop["before"].items():
                wsp._write(wsp._abs(run, path), text)
            store.activate(prop["source_id"], prop["old_snapshot"], expect=prop["new_snapshot"], notify=False)
            n = wsp._commit(run, state, f"Undid the results refresh from {prop['source']}")
            state["versions"][-1]["evidence"] = {"source_id": prop["source_id"], "from": prop["new_snapshot"],
                                                 "to": prop["old_snapshot"], "refresh": rid}
            wsp._event(state, f"Undid the results refresh from {prop['source']}: text and results are as before "
                              f"(version {n}).", n)
            wsp.save_state(run, state)
            prop.update(status="undone", undone_version=n)
            _save(run, prop)
            journal.done(run)
        except evidence.EvidenceError as e:
            journal.rollback(run)
            raise RefreshError(str(e), e.code)
        except BaseException:
            journal.rollback(run)
            raise
    vreport.verify_project(run)
    return {"refresh": _public(prop), "version": n}


def _public(prop: dict) -> dict:
    """The proposal without the saved file texts (they stay on disk for undo)."""
    return {k: v for k, v in prop.items() if k not in ("before", "after")}


def public(run: str, rid: str) -> dict:
    return _public(get(run, rid))


def undoable(run: str) -> dict | None:
    """The latest applied refresh that undo() would still accept (its new results active, its files as it left
    them), so the editor can offer Undo again after the project is reopened. None otherwise."""
    if not os.path.isdir(_dir(run)):
        return None
    props = []
    for name in os.listdir(_dir(run)):
        if re.fullmatch(r"r_[0-9a-f]{10}\.json", name):
            try:
                props.append(get_raw(run, name[:-5]))
            except (OSError, ValueError):
                continue
    applied = sorted((p for p in props if p.get("status") == "applied"), key=lambda p: p.get("applied_at") or 0)
    if not applied:
        return None
    p = applied[-1]
    try:
        if evidence.open_store(run).get_source(p["source_id"])["active_snapshot_id"] != p["new_snapshot"]:
            return None
    except evidence.EvidenceError:
        return None
    if any(_sha(wsp._read(wsp._abs(run, path))) != sha for path, sha in (p.get("after") or {}).items()):
        return None
    return {"id": p["id"], "version": p.get("version"), "source": p["source"], "n": len(p.get("applied") or []),
            "compile_note": (p.get("compile") or {}).get("note") or ""}


# --------------------------------------------------------------------------- recovery
def recover(run: str) -> bool:
    """Roll back an apply or undo that was interrupted (a crash, a power cut): text, results, history and the
    refresh's status go back to what they were before it started (paperscriptor/journal.py). Also reads the journal
    of earlier versions. True when something was rolled back."""
    legacy = os.path.join(_dir(run), JOURNAL)
    if os.path.exists(legacy) and not locking.held(run):
        with locking.project_lock(run):
            if os.path.exists(legacy):
                _recover_legacy(run, legacy)
                return True
    return journal.recover(run)


def _recover_legacy(run: str, path: str) -> None:
    """A journal written before the shared one: the files and results it saved, and the refresh's status to match."""
    with open(path, encoding="utf-8") as f:
        j = json.load(f)
    for rel, text in j["files"].items():
        wsp._write(wsp._abs(run, rel), text)
    if evidence.has_store(run):
        evidence.open_store(run).activate(j["source_id"], j["snapshot"], notify=False)
    try:
        prop = get_raw(run, j["refresh"])
        prop["status"] = "open" if j.get("action") == "apply" else "applied"
        _save(run, prop)
    except (RefreshError, OSError, ValueError, KeyError):
        pass
    state = wsp.load_state(run)
    n = wsp._commit(run, state, "Rolled back an interrupted results refresh")
    wsp._event(state, f"A results refresh was interrupted; text and results were put back as they were (version {n}).", n)
    wsp.save_state(run, state)
    os.remove(path)


def get_raw(run: str, rid: str) -> dict:
    with open(_path(run, rid), encoding="utf-8") as f:
        return json.load(f)
