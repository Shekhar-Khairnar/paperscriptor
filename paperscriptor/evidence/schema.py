"""The evidence database: one SQLite file per project, at <project>/evidence/evidence.sqlite.

Records follow the v2 plan: sources, immutable snapshots and their observations (M1), textual excerpts (M1), and
claims, links, review decisions and sync proposals (filled from M2 on; their tables exist from the start so the
schema version doesn't have to change for them).

Each schema change is a numbered migration. Before a migration runs on a database that already has data, the file
is copied next to it (evidence.sqlite.bak-v<old>-<time>).
"""

import os
import shutil
import sqlite3
import time

SCHEMA_VERSION = 1

MIGRATIONS = {
    1: """
CREATE TABLE sources (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    kind TEXT NOT NULL,                    -- table (CSV/TSV/JSON results) or text (notes, logs)
    active_snapshot_id TEXT,
    mapping_json TEXT,                     -- the saved mapping of this source (tables only)
    mapping_confirmed INTEGER NOT NULL DEFAULT 0,
    created REAL NOT NULL,
    UNIQUE (project_id, display_name)
);
CREATE TABLE snapshots (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    source_id TEXT NOT NULL REFERENCES sources(id),
    sha256 TEXT NOT NULL,
    hash_basis TEXT NOT NULL,              -- raw_bytes or decoded_utf8_text
    parser_version TEXT NOT NULL,
    mapping_version TEXT NOT NULL,         -- hash of the mapping used to parse it ("" for text)
    mapping_json TEXT,
    format TEXT NOT NULL,                  -- csv, tsv, json or text
    complete INTEGER NOT NULL,             -- 0 when only a truncated preview was received
    n_records INTEGER NOT NULL DEFAULT 0,
    errors_json TEXT NOT NULL DEFAULT '[]',
    content_path TEXT NOT NULL,            -- the preserved content, relative to the evidence folder
    origin TEXT NOT NULL DEFAULT '',       -- web, cli-file, cli-folder, api
    created REAL NOT NULL
);
CREATE INDEX snapshots_source ON snapshots (source_id);
CREATE TABLE observations (
    id INTEGER PRIMARY KEY,
    project_id TEXT NOT NULL,
    snapshot_id TEXT NOT NULL REFERENCES snapshots(id),
    logical_key TEXT NOT NULL,
    dims_json TEXT NOT NULL,
    metric TEXT NOT NULL,
    raw_value TEXT,                        -- the cell as written
    decimal_value TEXT,                    -- exact decimal string; NULL when the cell is empty (unknown)
    unit TEXT NOT NULL DEFAULT '',
    record INTEGER,                        -- 1-based data record, header excluded (CSV/TSV)
    column_name TEXT,
    pointer TEXT,                          -- JSON pointer (JSON sources)
    line_start INTEGER,
    line_end INTEGER
);
CREATE INDEX observations_snapshot ON observations (snapshot_id);
CREATE INDEX observations_key ON observations (logical_key);
CREATE TABLE excerpts (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    snapshot_id TEXT NOT NULL REFERENCES snapshots(id),
    start INTEGER NOT NULL,
    end INTEGER NOT NULL,
    text TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'review', -- textual evidence always needs an author's review
    note TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL
);
CREATE TABLE claims (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    revision TEXT NOT NULL,
    path TEXT NOT NULL,
    span_start INTEGER NOT NULL,
    span_end INTEGER NOT NULL,
    context_hash TEXT NOT NULL,
    claim_type TEXT NOT NULL,
    reported_value TEXT,
    dims_json TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE links (
    id INTEGER PRIMARY KEY,
    project_id TEXT NOT NULL,
    claim_id TEXT NOT NULL REFERENCES claims(id),
    observation_ids TEXT NOT NULL,         -- JSON list
    excerpt_id TEXT,
    status TEXT NOT NULL,
    reason TEXT NOT NULL,
    calculation_json TEXT,
    precision_policy TEXT NOT NULL DEFAULT ''
);
CREATE TABLE review_decisions (
    id INTEGER PRIMARY KEY,
    project_id TEXT NOT NULL,
    claim_id TEXT NOT NULL,
    revision TEXT NOT NULL,
    evidence_version TEXT NOT NULL,
    action TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    time REAL NOT NULL
);
CREATE TABLE sync_proposals (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    base_revision TEXT NOT NULL,
    source_versions TEXT NOT NULL,         -- JSON {source id: snapshot id}
    affected_json TEXT NOT NULL,
    edits_json TEXT NOT NULL,
    state TEXT NOT NULL,
    created REAL NOT NULL
);
""",
}


class SchemaError(RuntimeError):
    pass


def connect(path: str) -> sqlite3.Connection:
    con = sqlite3.connect(path, timeout=30, isolation_level=None)  # transactions are explicit (BEGIN ... COMMIT)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA journal_mode = WAL")
    return con


def _statements(script: str) -> list[str]:
    """Split a migration into statements (a ';' inside a comment or a string doesn't end one)."""
    out, buf = [], ""
    for part in script.split(";")[:-1]:  # cut at each ';' that completes a statement, also inside one line
        buf += part + ";"
        if sqlite3.complete_statement(buf):
            out.append(buf.strip())
            buf = ""
    buf += script.split(";")[-1]
    if buf.strip() and not all(ln.strip().startswith("--") or not ln.strip() for ln in buf.splitlines()):
        raise SchemaError("A migration ends with an incomplete statement.")
    return out


def migrate(path: str, migrations: dict | None = None) -> sqlite3.Connection:
    """Open the database and bring it to the newest schema version, backing it up first if it holds data."""
    migrations = migrations or MIGRATIONS
    newest = max(migrations)
    existed = os.path.exists(path) and os.path.getsize(path) > 0
    con = connect(path)
    version = con.execute("PRAGMA user_version").fetchone()[0]
    if version > newest:
        con.close()
        raise SchemaError(f"This evidence database has schema version {version}, newer than this PaperScriptor "
                          f"({newest}). Update PaperScriptor to open it.")
    if version < newest and existed and version > 0:
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        backup = f"{path}.bak-v{version}-{time.strftime('%Y%m%d-%H%M%S')}"
        shutil.copy2(path, backup)
    for v in range(version + 1, newest + 1):
        con.execute("BEGIN IMMEDIATE")
        try:
            for statement in _statements(migrations[v]):
                con.execute(statement)
            con.execute(f"PRAGMA user_version = {v}")
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            con.close()
            raise
    return con
