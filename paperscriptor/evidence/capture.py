"""Turning the input documents of a new run into evidence snapshots, before they are merged into prompts.

Called from server.prepare_run, so the web app and the CLI share it. Materials may carry:

- documents: [{name, role, text, truncated?}]   text as extracted (web app, CLI --doc and folders)
- source_files: [{name, data: bytes, origin}]    the raw files, when the caller has them (CLI)

A raw file wins over the text of the same name: its bytes are hashed as received. Text only (the web app) is hashed
as decoded UTF-8 and marked incomplete when the extraction was cut off. Results tables (CSV, TSV, JSON) are parsed with
a guessed mapping the author confirms later; other documents are kept as textual evidence.
"""

import os

from .ingestion import TABLE_FORMATS, format_of
from .store import open_store

TEXT_SOURCE_EXTS = {".md", ".markdown", ".txt", ".tex", ".log", ".yaml", ".yml"}


def capture_inputs(run_dir: str, materials: dict, origin: str = "web") -> dict:
    """Snapshot every input document. Returns {tables: [...], texts: [...], errors: [...]} for the run log."""
    store = open_store(run_dir)
    raw = {}
    for f in materials.get("source_files") or []:
        name = str(f.get("name") or "").replace("\\", "/")
        if name and isinstance(f.get("data"), (bytes, bytearray)):
            raw[name] = f
    items: list[tuple[str, bytes | str, bool, str]] = []  # (name, data, complete, origin)
    for name, f in raw.items():
        items.append((name, bytes(f["data"]), True, f.get("origin") or origin))
    for doc in materials.get("documents") or []:
        name = str(doc.get("name") or "").replace("\\", "/")
        if not name or name in raw:
            continue
        items.append((name, str(doc.get("text") or ""), not doc.get("truncated"), origin))
    out: dict = {"tables": [], "texts": [], "errors": []}
    for name, data, complete, src_origin in items:
        fmt = format_of(name)
        try:
            if fmt in TABLE_FORMATS:
                snap = store.import_table(name, data, origin=src_origin, complete=complete)
                out["tables"].append({"name": name, "snapshot": snap["id"], "records": snap["n_records"],
                                      "errors": len(snap["errors"] or []), "complete": complete})
            else:
                if isinstance(data, bytes) and os.path.splitext(name.lower())[1] not in TEXT_SOURCE_EXTS:
                    text = raw[name].get("text") if name in raw else None
                    if not text:
                        continue  # a PDF or Word file nobody extracted text from: nothing to cite from
                    data = text  # excerpts point into the extracted text, so that is the snapshot
                snap = store.import_text(name, data, origin=src_origin, complete=complete)
                out["texts"].append({"name": name, "snapshot": snap["id"], "complete": complete})
        except Exception as e:  # evidence capture never stops a run
            out["errors"].append(f"{name}: {e}")
    return out


def summary(result: dict) -> str:
    parts = []
    if result["tables"]:
        parts.append(f"{len(result['tables'])} results table(s) ("
                     + ", ".join(f"{t['name']}: {t['records']} rows" for t in result["tables"]) + ")")
    if result["texts"]:
        parts.append(f"{len(result['texts'])} document(s) as text evidence")
    cut = [x["name"] for x in result["tables"] + result["texts"] if not x["complete"]]
    text = "Evidence kept: " + "; ".join(parts) + "." if parts else ""
    if cut:
        text += " Only part of " + ", ".join(cut) + " was received, so it is not marked complete."
    if result["errors"]:
        text += " Not kept: " + "; ".join(result["errors"])
    return text.strip()
