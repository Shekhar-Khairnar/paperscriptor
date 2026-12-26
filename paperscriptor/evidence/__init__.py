"""Experimental evidence: immutable snapshots of results files, their parsed observations, and (later) the claims in
the manuscript that rely on them. One SQLite database per project, outside the exported paper folder.

- schema.py     tables, schema version, migrations
- ingestion.py  CSV / TSV / JSON parsing into observations, with exact locations
- mapping.py    which column is the dataset, model, metric...; guessing a mapping; logical keys
- store.py      the project store: sources, snapshots, observations, excerpts; diffs between snapshots
- measures.py   what a measure's numbers mean: units that go together, and which way is better
- capture.py    turning a run's input documents into snapshots (web app and CLI)
- experiments.py  experiment runs exported from a tracker (W&B first) as one results source, with checkpoint rules
"""

from .ingestion import PARSER_VERSION, ParseResult, parse
from .mapping import Mapping, guess_mapping
from .store import EvidenceError, EvidenceStore, has_store, open_store

__all__ = ["PARSER_VERSION", "ParseResult", "parse", "Mapping", "guess_mapping", "EvidenceError", "EvidenceStore",
           "has_store", "open_store"]
