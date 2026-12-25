"""Parsing results files into observations: one number per (result identity, metric), with where it came from.

CSV and TSV (long and wide layouts), and JSON record arrays with explicit field paths. Values keep their exact
decimal form (Decimal, never float). Empty cells are unknown, never zero. Non-finite values (NaN, Infinity) and
malformed rows are reported with their location and skipped. Duplicate headers stop the parse: it is unclear which
column is meant.
"""

import csv
import io
import json
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from .mapping import INAPPLICABLE, UNKNOWN, Mapping

PARSER_VERSION = "1"
TABLE_FORMATS = ("csv", "tsv", "json")


@dataclass
class ParseResult:
    format: str
    headers: list = field(default_factory=list)
    observations: list = field(default_factory=list)   # dicts, see _obs()
    errors: list = field(default_factory=list)         # {"message", "record"?, "line"?, "column"?, "pointer"?}
    n_records: int = 0
    complete: bool = True
    sample_rows: list = field(default_factory=list)    # first rows as strings, for mapping previews


def format_of(name: str) -> str | None:
    low = (name or "").lower()
    for ext, fmt in ((".csv", "csv"), (".tsv", "tsv"), (".tab", "tsv"), (".json", "json")):
        if low.endswith(ext):
            return fmt
    return None


def decode(data) -> str:
    if isinstance(data, str):
        return data
    for enc in ("utf-16", "utf-8-sig") if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


_THOUSANDS = re.compile(r"^[-+]?\d{1,3}(?:,\d{3})+(?:\.\d+)?$")


def parse_number(raw) -> tuple[str | None, str, str | None]:
    """(exact decimal string or None for an empty cell, unit hint, error). '82.0%' -> ('82.0', 'percent', None)."""
    text = ("" if raw is None else str(raw)).strip().replace("−", "-").replace("−", "-")
    if not text:
        return None, "", None
    unit = ""
    if text.endswith("%"):
        text, unit = text[:-1].strip(), "percent"
    if _THOUSANDS.match(text):
        text = text.replace(",", "")
    try:
        d = Decimal(text)
    except InvalidOperation:
        return None, unit, f"'{raw}' is not a number"
    if not d.is_finite():
        return None, unit, f"'{raw}' is not a finite number"
    return format(d, "f"), unit, None


def _dims(mapping: Mapping, get) -> dict:
    """Dimensions of one record. get(column) returns the cell text or None when the column is missing."""
    dims = {}
    for role, col in mapping.columns.items():
        if role in ("value", "unit", "std"):
            continue
        cell = get(col)
        cell = "" if cell is None else str(cell).strip()
        dims[role] = (cell.lower() if role == "metric" else cell) if cell else UNKNOWN
    for role, value in mapping.constants.items():
        if role not in dims and role not in ("value", "unit", "std"):
            dims[role] = str(value).lower() if role == "metric" else str(value)
    for role in mapping.inapplicable:
        dims[role] = INAPPLICABLE
    for name, col in mapping.extra_dimensions.items():
        cell = get(col)
        cell = "" if cell is None else str(cell).strip()
        dims[name] = cell or UNKNOWN
    return dims


def _obs(dims, metric, raw, unit, **where) -> dict:
    value, hint, _ = parse_number(raw)
    return {"dims": {**dims, "metric": metric}, "metric": metric, "raw_value": None if raw is None else str(raw),
            "decimal_value": value, "unit": unit or hint, **where}


def _error(place: dict, message: str) -> dict:
    """An error at a cell: record, column, line (first physical line) or JSON pointer."""
    out = {k: v for k, v in place.items() if k in ("record", "column", "pointer") and v is not None}
    if place.get("line_start"):
        out["line"] = place["line_start"]
    return {**out, "message": message}


def _records(mapping: Mapping, get, where, errors) -> list:
    """Observations of one record (one per metric in a wide layout)."""
    out: list = []
    dims = _dims(mapping, get)
    unit_col = mapping.columns.get("unit")
    unit = (get(unit_col) or "").strip() if unit_col else str(mapping.constants.get("unit", ""))
    if mapping.layout == "long":
        col = mapping.columns["value"]
        raw = get(col)
        metric = dims.get("metric", UNKNOWN)
        _, _, err = parse_number(raw)
        if err:
            errors.append(_error(where(col), err))
            return out
        ident = {k: v for k, v in dims.items() if k != "metric"}
        out.append(_obs(ident, metric, raw, unit, **where(col)))
        std = mapping.columns.get("std")
        if std and (get(std) or "").strip():     # kept as the result "<metric>_std"
            if err := parse_number(get(std))[2]:
                errors.append(_error(where(std), err))
            else:
                out.append(_obs(ident, f"{metric}_std", get(std), unit, **where(std)))
    else:
        for metric, col in sorted(mapping.metrics.items()):
            raw = get(col)
            _, _, err = parse_number(raw)
            if err:
                errors.append(_error(where(col), err))
                continue
            out.append(_obs(dims, metric.lower(), raw, unit, **where(col)))
    return out


def parse_table(text: str, fmt: str, mapping: Mapping | None, complete: bool = True) -> ParseResult:
    """CSV or TSV. Without a mapping only the headers and sample rows are read (for a mapping preview)."""
    res = ParseResult(format=fmt, complete=complete)
    delim = "\t" if fmt == "tsv" else ","
    first = text.split("\n", 1)[0]
    if fmt == "csv" and "\t" in first and "," not in first:
        delim, res.format = "\t", "tsv"
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim)
    try:
        headers = next(reader)
    except StopIteration:
        res.errors.append({"message": "The file is empty."})
        return res
    except csv.Error as e:
        res.errors.append({"message": f"Couldn't read the header: {e}", "line": 1})
        return res
    res.headers = [h.strip() for h in headers]
    seen: dict = {}
    for j, h in enumerate(res.headers):
        key = h.lower()
        if key in seen:
            res.errors.append({"message": f"Duplicate column '{h}' (columns {seen[key] + 1} and {j + 1}); "
                                          "rename one of them, then import again.", "line": 1, "column": h})
        seen.setdefault(key, j)
    if any("Duplicate column" in e["message"] for e in res.errors):
        return res
    index = {h: j for j, h in enumerate(res.headers)}
    rows, prev_line = [], reader.line_num
    while True:
        try:
            row = next(reader)
        except StopIteration:
            break
        except csv.Error as e:
            res.errors.append({"message": f"Malformed row: {e}", "line": prev_line + 1})
            prev_line = reader.line_num
            continue
        start, end = prev_line + 1, reader.line_num
        prev_line = end
        if not any(c.strip() for c in row):
            continue
        rows.append((row, start, end))
    if not complete and rows:  # the last row may have been cut in the middle
        row, start, _ = rows.pop()
        res.errors.append({"message": "The file was cut off here, so this row and everything after it were not "
                                      "received. Import the complete file.", "line": start})
    res.n_records = len(rows)
    res.sample_rows = [r for r, _, _ in rows[:20]]
    if mapping is None:
        return res
    missing = [c for c in list(mapping.columns.values()) + list(mapping.metrics.values()) +
               list(mapping.extra_dimensions.values()) if c not in index]
    if missing:
        res.errors.append({"message": "The mapping names columns this file doesn't have: " + ", ".join(missing)})
        return res
    for n, (row, start, end) in enumerate(rows, 1):
        if len(row) != len(res.headers):
            res.errors.append({"message": f"Row has {len(row)} cells but the header has {len(res.headers)}; "
                                          "it was skipped.", "record": n, "line": start})
            continue

        def get(col, row=row):
            return row[index[col]] if col in index else None

        def where(col, n=n, start=start, end=end):
            return {"record": n, "column": col, "line_start": start, "line_end": end}
        res.observations += _records(mapping, get, where, res.errors)
    return res


def _pointer_get(obj, path: str):
    """Value at a field path ('a/b', '/a/b' or 'a') of a JSON object, or None."""
    for part in [p for p in path.strip("/").split("/") if p]:
        part = part.replace("~1", "/").replace("~0", "~")
        if isinstance(obj, dict):
            obj = obj.get(part)
        elif isinstance(obj, list) and part.isdigit() and int(part) < len(obj):
            obj = obj[int(part)]
        else:
            return None
    return obj


def parse_json(text: str, mapping: Mapping | None, complete: bool = True) -> ParseResult:
    """A JSON array of records (at mapping.records, a JSON pointer). Numbers keep their exact written form."""
    res = ParseResult(format="json", complete=complete)
    dupes = []

    def pairs(items):
        keys = [k for k, _ in items]
        dupes.extend(k for k in set(keys) if keys.count(k) > 1)
        return dict(items)

    def bad_constant(name):
        raise ValueError(f"{name} is not a finite number")
    try:
        data = json.loads(text, parse_float=str, parse_int=str, parse_constant=bad_constant, object_pairs_hook=pairs)
    except ValueError as e:
        res.errors.append({"message": f"Not valid JSON: {e}" + ("" if complete else " (the file was cut off)")})
        return res
    if dupes:
        res.errors.append({"message": "Duplicate field(s) in one record: " + ", ".join(sorted(set(dupes))) +
                                      ". Fix the file, then import again."})
        return res
    root = (mapping.records if mapping else "") or ""
    records = _pointer_get(data, root) if root else data
    if not isinstance(records, list) or not all(isinstance(r, dict) for r in records):
        res.errors.append({"message": f"Expected an array of records at '{root or '/'}'. Set 'records' in the mapping "
                                      "to the JSON pointer of the array."})
        return res
    res.n_records = len(records)
    res.headers = sorted({k for r in records for k in r})
    res.sample_rows = [[str(r.get(h, "")) for h in res.headers] for r in records[:20]]
    if mapping is None:
        return res
    base = "/" + root.strip("/") if root.strip("/") else ""
    for n, rec in enumerate(records):
        def get(path, rec=rec):
            v = _pointer_get(rec, path)
            return None if v is None or isinstance(v, (dict, list)) else v

        def where(path, n=n):
            return {"record": n + 1, "pointer": f"{base}/{n}/{path.strip('/')}", "column": path}
        res.observations += _records(mapping, get, where, res.errors)
    return res


def parse(data, fmt: str, mapping: Mapping | None, complete: bool = True) -> ParseResult:
    """Parse bytes or text of a CSV, TSV or JSON results file."""
    if fmt not in TABLE_FORMATS:
        raise ValueError(f"Can't parse '{fmt}' as a table.")
    text = decode(data).replace("\r\n", "\n").replace("\r", "\n")
    return parse_json(text, mapping, complete) if fmt == "json" else parse_table(text, fmt, mapping, complete)
