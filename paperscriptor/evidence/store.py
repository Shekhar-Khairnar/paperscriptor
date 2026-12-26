"""The evidence store of one project: <project>/evidence/evidence.sqlite plus the preserved snapshot contents in
<project>/evidence/snapshots/. Both live outside paper/, so they never reach the exported LaTeX .zip.

Importing the same content with the same parser and mapping again returns the existing snapshot (idempotent). A
changed file, or the same file with another mapping, makes a new immutable snapshot of the same source; the source's
active snapshot moves to it. Observations are keyed by logical identity (source + dimensions), never by row number,
so reordering rows changes nothing and diffs compare like with like.
"""

import hashlib
import json
import os
import threading
import time
from collections.abc import Callable

from .. import locking
from . import measures, schema
from .ingestion import PARSER_VERSION, TABLE_FORMATS, decode, format_of, parse
from .mapping import Mapping, guess_mapping, logical_key

EVIDENCE_DIR = "evidence"
DB_NAME = "evidence.sqlite"
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()
# Called with the project folder after the active results change (an import, a new mapping, activate()), still
# holding the project's lock. The workspace uses it to keep each version's results with its text.
listeners: list[Callable[[str], None]] = []


class EvidenceError(ValueError):
    """A problem the author can fix; the message is shown as is."""

    def __init__(self, message: str, code: int = 400):
        super().__init__(message)
        self.code = code


def _lock(path: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(os.path.abspath(path), threading.Lock())


def _sha(data) -> tuple[str, str]:
    """(sha256, hash basis). Bytes are hashed as received; text (the web app sends decoded text) as UTF-8."""
    if isinstance(data, (bytes, bytearray)):
        return hashlib.sha256(data).hexdigest(), "raw_bytes"
    return hashlib.sha256(str(data).encode("utf-8")).hexdigest(), "decoded_utf8_text"


def _row(r) -> dict:
    d = dict(r)
    for k in ("dims_json", "errors_json", "mapping_json"):
        if k in d:
            d[k.removesuffix("_json")] = json.loads(d.pop(k)) if d[k] else None
    return d


class EvidenceStore:
    def __init__(self, run_dir: str):
        self.run_dir = os.path.abspath(run_dir)
        self.project_id = os.path.basename(self.run_dir)
        self.dir = os.path.join(self.run_dir, EVIDENCE_DIR)
        self.path = os.path.join(self.dir, DB_NAME)
        os.makedirs(os.path.join(self.dir, "snapshots"), exist_ok=True)
        with _lock(self.path):
            schema.migrate(self.path).close()

    # ------------------------------------------------------------------ basics
    def _con(self):
        return schema.connect(self.path)

    def _query(self, sql: str, args=()) -> list[dict]:
        con = self._con()
        try:
            return [_row(r) for r in con.execute(sql, args).fetchall()]
        finally:
            con.close()

    def source_id(self, name: str) -> str:
        """Stable id of a source in this project: the same file name gets the same id on every import."""
        return "src_" + hashlib.sha256(f"{self.project_id}\0{name}".encode()).hexdigest()[:12]

    def get_source(self, ref: str) -> dict:
        rows = self._query("SELECT * FROM sources WHERE project_id = ? AND (id = ? OR display_name = ?)",
                           (self.project_id, ref, ref))
        if not rows:
            raise EvidenceError(f"No evidence source '{ref}' in this project.", 404)
        return rows[0]

    def list_sources(self) -> list[dict]:
        out = []
        for s in self._query("SELECT * FROM sources WHERE project_id = ? ORDER BY display_name", (self.project_id,)):
            snaps = self._query("SELECT id, sha256, hash_basis, complete, n_records, errors_json, created, origin, "
                                "format, mapping_version FROM snapshots WHERE source_id = ? ORDER BY created",
                                (s["id"],))
            s["snapshots"] = snaps
            s["active"] = next((x for x in snaps if x["id"] == s["active_snapshot_id"]), None)
            out.append(s)
        return out

    def snapshot(self, snapshot_id: str) -> dict:
        rows = self._query("SELECT * FROM snapshots WHERE project_id = ? AND id = ?", (self.project_id, snapshot_id))
        if not rows:
            raise EvidenceError(f"No snapshot '{snapshot_id}' in this project.", 404)
        return rows[0]

    def content(self, snapshot_id: str) -> str:
        snap = self.snapshot(snapshot_id)
        with open(os.path.join(self.dir, snap["content_path"]), "rb") as f:
            return decode(f.read()) if snap["hash_basis"] == "raw_bytes" else f.read().decode("utf-8")

    # ------------------------------------------------------------------ previews and mappings
    def preview(self, name: str, data, mapping=None, complete: bool = True) -> dict:
        """What importing would give, without saving anything: headers, sample rows, the mapping (the saved one of
        this source, the one given, or a guess), notes and errors, and the first observations."""
        fmt = format_of(name)
        if fmt not in TABLE_FORMATS:
            raise EvidenceError(f"'{name}' is not a CSV, TSV or JSON results file.")
        head = parse(data, fmt, None, complete)
        notes: list = []
        confirmed = False
        if mapping is not None:
            m = mapping if isinstance(mapping, Mapping) else _mapping(mapping)
        else:
            saved = self._query("SELECT mapping_json, mapping_confirmed FROM sources WHERE project_id = ? AND "
                                "display_name = ?", (self.project_id, name))
            if saved and saved[0]["mapping"]:
                m, confirmed = Mapping.from_json(saved[0]["mapping"]), bool(saved[0]["mapping_confirmed"])
            else:
                m, notes = guess_mapping(head.headers, head.sample_rows)
        res = parse(data, fmt, m, complete) if not head.errors else head
        return {"name": name, "format": res.format, "headers": head.headers, "sample_rows": head.sample_rows[:10],
                "n_records": head.n_records, "mapping": m.to_json(), "mapping_confirmed": confirmed,
                "missing_dimensions": m.missing_core(), "notes": notes, "errors": res.errors,
                "complete": complete, "observations": res.observations[:20], "n_observations": len(res.observations)}

    # ------------------------------------------------------------------ imports
    def import_table(self, name: str, data, mapping=None, *, origin: str = "api", complete: bool = True,
                     confirm: bool = False, activate: bool = True) -> dict:
        """Import a CSV / TSV / JSON results file as a snapshot of the source called name. mapping: a Mapping or its
        JSON; without one, the source's saved mapping is used, else a guessed one (marked unconfirmed).
        activate=False stages the snapshot: it is kept, but the source's active results stay as they were until
        activate() (a results refresh waits for the author's review)."""
        fmt = format_of(name)
        if fmt not in TABLE_FORMATS:
            raise EvidenceError(f"'{name}' is not a CSV, TSV or JSON results file.")
        if mapping is None:
            pv = self.preview(name, data, None, complete)
            m, confirmed = Mapping.from_json(pv["mapping"]), pv["mapping_confirmed"]
        else:
            m, confirmed = (mapping if isinstance(mapping, Mapping) else _mapping(mapping)), confirm
        return self._import(name, "table", fmt, data, m, origin, complete, confirmed or confirm, activate)

    def import_text(self, name: str, data, *, origin: str = "api", complete: bool = True) -> dict:
        """Keep a notes or log document as textual evidence. Nothing is parsed from it: a passage can only be linked
        by hand (add_excerpt), and such a link always needs the author's review."""
        return self._import(name, "text", "text", data, None, origin, complete, False)

    def _import(self, name, kind, fmt, data, m: Mapping | None, origin, complete, confirmed,
                activate: bool = True) -> dict:
        sha, basis = _sha(data)
        sid = self.source_id(name)
        mv = m.version() if m else ""
        snap_id = "snap_" + hashlib.sha256(f"{sid}|{sha}|{basis}|{PARSER_VERSION}|{mv}|{int(complete)}".encode()
                                           ).hexdigest()[:12]
        with locking.project_lock(self.run_dir):
            existing = self._query("SELECT * FROM snapshots WHERE id = ?", (snap_id,))
            res = None
            if not existing:
                res = parse(data, fmt, m, complete) if kind == "table" else None
                rel = os.path.join("snapshots", f"{snap_id}.{'txt' if fmt == 'text' else fmt}")
                tmp = os.path.join(self.dir, rel + ".part")
                with open(tmp, "wb") as f:
                    f.write(data if isinstance(data, (bytes, bytearray)) else str(data).encode("utf-8"))
                os.replace(tmp, os.path.join(self.dir, rel))
            con = self._con()
            try:
                con.execute("BEGIN IMMEDIATE")
                now = time.time()
                src = con.execute("SELECT * FROM sources WHERE id = ?", (sid,)).fetchone()
                if src is None:
                    con.execute("INSERT INTO sources (id, project_id, display_name, kind, created) VALUES (?,?,?,?,?)",
                                (sid, self.project_id, name, kind, now))
                elif src["kind"] != kind:
                    raise EvidenceError(f"'{name}' was imported before as {src['kind']} evidence, not {kind}.")
                if not existing:
                    con.execute(
                        "INSERT INTO snapshots (id, project_id, source_id, sha256, hash_basis, parser_version, "
                        "mapping_version, mapping_json, format, complete, n_records, errors_json, content_path, origin,"
                        " created) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (snap_id, self.project_id, sid, sha, basis, PARSER_VERSION, mv,
                         json.dumps(m.to_json()) if m else None, res.format if res else fmt, int(complete),
                         res.n_records if res else 0, json.dumps(res.errors if res else []), rel, origin, now))
                    if res:
                        self._insert_observations(con, snap_id, sid, res.observations)
                if activate:
                    con.execute("UPDATE sources SET active_snapshot_id = ? WHERE id = ?", (snap_id, sid))
                if m and activate:
                    con.execute("UPDATE sources SET mapping_json = ?, mapping_confirmed = ? WHERE id = ?",
                                (json.dumps(m.to_json()), int(bool(confirmed)), sid))
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise
            finally:
                con.close()
            if activate:
                self._changed()
        snap = self.snapshot(snap_id)
        snap["reused"] = bool(existing)
        snap["source"] = self.get_source(sid)
        return snap

    def _insert_observations(self, con, snap_id, source_id, observations):
        con.executemany(
            "INSERT INTO observations (project_id, snapshot_id, logical_key, dims_json, metric, raw_value, "
            "decimal_value, unit, record, column_name, pointer, line_start, line_end) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(self.project_id, snap_id, logical_key(source_id, o["dims"]), json.dumps(o["dims"], sort_keys=True),
              o["metric"], o["raw_value"], o["decimal_value"], o["unit"], o.get("record"), o.get("column"),
              o.get("pointer"), o.get("line_start"), o.get("line_end")) for o in observations])

    def set_mapping(self, ref: str, mapping, confirmed: bool = True) -> dict:
        """Save the author's mapping for a source and re-parse its active content with it (a new snapshot)."""
        src = self.get_source(ref)
        if src["kind"] != "table" or not src["active_snapshot_id"]:
            raise EvidenceError(f"'{src['display_name']}' is not a results table.")
        snap = self.snapshot(src["active_snapshot_id"])
        with open(os.path.join(self.dir, snap["content_path"]), "rb") as f:
            raw = f.read()
        data = raw if snap["hash_basis"] == "raw_bytes" else raw.decode("utf-8")
        return self._import(src["display_name"], "table", snap["format"], data, _mapping(mapping), snap["origin"],
                            bool(snap["complete"]), confirmed)

    def _changed(self) -> None:
        for fn in listeners:
            fn(self.run_dir)

    def active_results(self) -> dict:
        """{source id: active snapshot id} of every source: what a version of the paper was checked against."""
        return {r["id"]: r["active_snapshot_id"] for r in
                self._query("SELECT id, active_snapshot_id FROM sources WHERE project_id = ?", (self.project_id,))}

    def activate(self, ref: str, snapshot_id: str, expect: str | None = None, notify: bool = True) -> dict:
        """Make one of a source's snapshots its active results (a reviewed refresh, or undoing one). The source's
        mapping follows the snapshot's. Returns the source.
        expect: the snapshot that must still be active, checked inside the write transaction (409 otherwise), so a
        newer import can't be replaced by a change prepared before it. notify=False: the caller records the change
        with a version itself (refresh, restore)."""
        src = self.get_source(ref)
        snap = self.snapshot(snapshot_id)
        if snap["source_id"] != src["id"]:
            raise EvidenceError(f"Snapshot '{snapshot_id}' doesn't belong to '{src['display_name']}'.")
        with locking.project_lock(self.run_dir):
            con = self._con()
            try:
                con.execute("BEGIN IMMEDIATE")
                if expect is not None:
                    now = con.execute("SELECT active_snapshot_id FROM sources WHERE id = ?", (src["id"],)).fetchone()
                    if now is None or now["active_snapshot_id"] != expect:
                        raise EvidenceError(f"The results of '{src['display_name']}' changed in the meantime.", 409)
                con.execute("UPDATE sources SET active_snapshot_id = ? WHERE id = ?", (snapshot_id, src["id"]))
                if snap.get("mapping"):
                    con.execute("UPDATE sources SET mapping_json = ? WHERE id = ?",
                                (json.dumps(snap["mapping"]), src["id"]))
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise
            finally:
                con.close()
            if notify:
                self._changed()
        return self.get_source(src["id"])

    def rebuild(self) -> int:
        """Re-parse every table snapshot from its preserved content (after a parser change or a damaged index).
        Returns the number of observations written."""
        n = 0
        with locking.project_lock(self.run_dir):
            con = self._con()
            try:
                con.execute("BEGIN IMMEDIATE")
                con.execute("DELETE FROM observations WHERE project_id = ?", (self.project_id,))
                for snap in con.execute("SELECT * FROM snapshots WHERE project_id = ? AND format != 'text'",
                                        (self.project_id,)).fetchall():
                    with open(os.path.join(self.dir, snap["content_path"]), "rb") as f:
                        raw = f.read()
                    data = raw if snap["hash_basis"] == "raw_bytes" else raw.decode("utf-8")
                    m = Mapping.from_json(snap["mapping_json"]) if snap["mapping_json"] else None
                    res = parse(data, snap["format"], m, bool(snap["complete"]))
                    self._insert_observations(con, snap["id"], snap["source_id"], res.observations)
                    n += len(res.observations)
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise
            finally:
                con.close()
        return n

    # ------------------------------------------------------------------ observations
    def observations(self, snapshot_id: str | None = None, source: str | None = None, key: str | None = None,
                     active_only: bool = True) -> list[dict]:
        sql = ("SELECT o.*, s.source_id FROM observations o JOIN snapshots s ON s.id = o.snapshot_id "
               "WHERE o.project_id = ?")
        args: list = [self.project_id]
        if snapshot_id:
            sql += " AND o.snapshot_id = ?"
            args.append(snapshot_id)
        elif active_only:
            sql += " AND o.snapshot_id IN (SELECT active_snapshot_id FROM sources WHERE project_id = ?)"
            args.append(self.project_id)
        if source:
            sql += " AND s.source_id = ?"
            args.append(self.get_source(source)["id"])
        if key:
            sql += " AND o.logical_key = ?"
            args.append(key)
        found = self._query(sql + " ORDER BY o.snapshot_id, o.record, o.metric", args)
        said = measures.own(self.dir)
        return [{**o, "unit": measures.plain(o["unit"]), **({"better": said[o["metric"]]} if o["metric"] in said else {})} for o in found]

    def resolve(self, key: str) -> dict:
        """The active observation for a logical key. Several rows with the same identity are ambiguous: all are listed
        and none is picked (no first row, no best run)."""
        obs = self.observations(key=key)
        if not obs:
            return {"status": "missing", "observations": []}
        if len(obs) > 1:
            return {"status": "ambiguous", "observations": obs}
        return {"status": "unknown" if obs[0]["decimal_value"] is None else "unique", "observations": obs}

    def diff(self, old_snapshot: str, new_snapshot: str) -> dict:
        """Compare two snapshots by logical key: changed, unit_changed, added, removed, duplicate and unchanged.
        Row order never matters."""
        def groups(sid):
            out: dict = {}
            for o in self.observations(snapshot_id=sid, active_only=False):
                out.setdefault(o["logical_key"], []).append(o)
            return out
        a, b = groups(old_snapshot), groups(new_snapshot)
        res: dict = {k: [] for k in ("changed", "unit_changed", "added", "removed", "duplicate", "unchanged")}
        for key in sorted(set(a) | set(b)):
            olds, news = a.get(key, []), b.get(key, [])
            entry = {"key": key, "dims": (news or olds)[0]["dims"], "old": olds, "new": news}
            if len(olds) > 1 or len(news) > 1:
                res["duplicate"].append(entry)
            elif not olds:
                res["added"].append(entry)
            elif not news:
                res["removed"].append(entry)
            elif olds[0]["unit"] != news[0]["unit"]:
                res["unit_changed"].append(entry)
            elif olds[0]["decimal_value"] != news[0]["decimal_value"]:
                res["changed"].append(entry)
            else:
                res["unchanged"].append(entry)
        return res

    # ------------------------------------------------------------------ textual evidence
    def add_excerpt(self, ref: str, start: int, end: int, text: str, note: str = "") -> dict:
        """Link an exact passage of a document. The text must match the preserved snapshot at start:end exactly
        (offsets count Unicode code points). Excerpts always need the author's review."""
        src = self.get_source(ref)
        if not src["active_snapshot_id"]:
            raise EvidenceError(f"'{src['display_name']}' has no content yet.")
        content = self.content(src["active_snapshot_id"]).replace("\r\n", "\n")
        if not (0 <= start < end <= len(content)) or content[start:end] != text:
            raise EvidenceError("The excerpt doesn't match the document at that place. Select the passage again.")
        eid = "exc_" + hashlib.sha256(f"{src['active_snapshot_id']}|{start}|{end}".encode()).hexdigest()[:12]
        with locking.project_lock(self.run_dir):
            con = self._con()
            try:
                con.execute("INSERT OR IGNORE INTO excerpts (id, project_id, snapshot_id, start, end, text, note, created)"
                            " VALUES (?,?,?,?,?,?,?,?)",
                            (eid, self.project_id, src["active_snapshot_id"], start, end, text, note, time.time()))
            finally:
                con.close()
        return self._query("SELECT * FROM excerpts WHERE id = ?", (eid,))[0]

    def save_claims(self, revision: str, claims: list) -> None:
        """Replace this project's claims and links with those of a new check (one transaction)."""
        with locking.project_lock(self.run_dir):
            con = self._con()
            try:
                con.execute("BEGIN IMMEDIATE")
                con.execute("DELETE FROM links WHERE project_id = ?", (self.project_id,))
                con.execute("DELETE FROM claims WHERE project_id = ?", (self.project_id,))
                for c in claims:
                    a = c["anchor"]
                    con.execute("INSERT INTO claims (id, project_id, revision, path, span_start, span_end, context_hash,"
                                " claim_type, reported_value, dims_json) VALUES (?,?,?,?,?,?,?,?,?,?)",
                                (c["claim_id"], self.project_id, revision, a["path"], a["start"], a["end"],
                                 c.get("context_hash") or "", c["type"], (c.get("reported") or {}).get("value"),
                                 json.dumps(c.get("context") or {}, sort_keys=True)))
                    con.execute("INSERT INTO links (project_id, claim_id, observation_ids, status, reason, "
                                "calculation_json, precision_policy) VALUES (?,?,?,?,?,?,?)",
                                (self.project_id, c["claim_id"],
                                 json.dumps([e["observation_id"] for e in c.get("evidence") or []]), c["status"],
                                 c["reason"], json.dumps(c.get("calculation")) if c.get("calculation") else None,
                                 "ROUND_HALF_UP at displayed precision"))
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise
            finally:
                con.close()

    def claims(self) -> list[dict]:
        return self._query("SELECT c.*, l.status, l.reason, l.observation_ids FROM claims c JOIN links l ON "
                           "l.claim_id = c.id AND l.project_id = c.project_id WHERE c.project_id = ? ORDER BY c.path, "
                           "c.span_start", (self.project_id,))

    def add_decision(self, claim_id: str, revision: str, evidence_version: str, action: str, reason: str = "") -> dict:
        """Record an author's decision about a claim (exception, link, unlink). It never changes the evidence status."""
        with locking.project_lock(self.run_dir):
            con = self._con()
            try:
                cur = con.execute("INSERT INTO review_decisions (project_id, claim_id, revision, evidence_version, action,"
                                  " reason, time) VALUES (?,?,?,?,?,?,?)",
                                  (self.project_id, claim_id, revision, evidence_version, action, reason, time.time()))
                rid = cur.lastrowid
            finally:
                con.close()
        return self._query("SELECT * FROM review_decisions WHERE id = ?", (rid,))[0]

    def decisions(self, claim_id: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM review_decisions WHERE project_id = ?", [self.project_id]
        if claim_id:
            sql += " AND claim_id = ?"
            args.append(claim_id)
        return self._query(sql + " ORDER BY time, id", args)

    def excerpts(self) -> list[dict]:
        return self._query("SELECT * FROM excerpts WHERE project_id = ? ORDER BY created", (self.project_id,))


def _mapping(data) -> Mapping:
    try:
        return Mapping.from_json(data)
    except (ValueError, TypeError) as e:
        raise EvidenceError(f"The mapping isn't valid: {e}")


def open_store(run_dir: str) -> EvidenceStore:
    return EvidenceStore(run_dir)


def has_store(run_dir: str) -> bool:
    """Projects made before evidence existed have no store; they open and work as before."""
    return os.path.exists(os.path.join(run_dir, EVIDENCE_DIR, DB_NAME))
