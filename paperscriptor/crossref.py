"""Crossref: does each cited paper's DOI lead to the same paper, and has the paper been retracted or corrected?

Two separate answers for each paper in the project's reference library (references.json):
- identity: the DOI's Crossref record has the same title (a paper without a DOI is looked up by title, and only a
  close title, year and first author give it one);
- status: the notices Crossref lists for the DOI ("updated-by": from the publisher or from Retraction Watch):
  retracted, concern (an expression of concern), corrected, none_found or unknown.

Unknown stays unknown. "none_found" means only that Crossref lists no notice; it does not prove that the paper was
never retracted. Without a DOI, with a DOI that Crossref doesn't know or that belongs to another title, when Crossref
doesn't answer, or when the network policy blocks the service 'crossref', the status is unknown and says why.

Answers are cached in runs/.cache/crossref.json by identifier (DOI, or title and year), with the cache format
version and Crossref's record version (its "indexed" time). A record is asked again after FRESH_DAYS (notices can
come years later), a DOI Crossref didn't know after MISS_DAYS, and always with refresh=True. Requests go one at a
time, at most about 4 a second, back off on 429 and 5xx (Retry-After when given) and stop after three failures in
a row. Only bibliographic fields and notices are kept; Crossref abstracts (the publisher's text) are not.
Set CROSSREF_MAILTO in .env to join Crossref's polite pool; it is sent only to Crossref, and only when set.
"""

from __future__ import annotations

import datetime
import difflib
import json
import os
import re
import threading
import time
from typing import Any
from urllib.parse import quote

import requests

from . import __version__, config, journal, net

API = "https://api.crossref.org/works"
CACHE_VERSION = 1
FRESH_DAYS = 30
MISS_DAYS = 7
SPACING = 0.25            # seconds between requests: one at a time, about 4 a second at most
MAX_WAIT = 30.0           # longest Retry-After honoured

RETRACTED = {"retraction", "partial_retraction", "withdrawal", "removal"}
CONCERN = {"expression_of_concern"}
CORRECTED = {"correction", "corrigendum", "erratum", "addendum", "clarification"}
REINSTATED = {"reinstatement"}


# --------------------------------------------------------------------------- #
# Cache
# --------------------------------------------------------------------------- #
_lock = threading.Lock()


def cache_path() -> str:
    return os.path.join(config.RUNS_DIR, ".cache", "crossref.json")


def _load_cache() -> dict:
    try:
        with open(cache_path(), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or data.get("version") != CACHE_VERSION:
        return {}                      # another cache format: ask again rather than misread it
    entries = data.get("entries")
    return entries if isinstance(entries, dict) else {}


def _cached(key: str, refresh: bool) -> dict | None:
    if refresh:
        return None
    with _lock:
        hit = _load_cache().get(key)
    if not isinstance(hit, dict):
        return None
    try:
        fetched = datetime.datetime.fromisoformat(hit["fetched"])
    except (KeyError, TypeError, ValueError):
        return None
    days = FRESH_DAYS if hit.get("found") else MISS_DAYS
    return hit if datetime.datetime.now() - fetched <= datetime.timedelta(days=days) else None


def _put(key: str, value: dict) -> dict:
    entry = {**value, "fetched": datetime.datetime.now().isoformat(timespec="seconds")}
    path = cache_path()
    with _lock:
        entries = _load_cache()
        entries[key] = entry
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"version": CACHE_VERSION, "entries": entries}, f, indent=1, ensure_ascii=False)
        journal.patiently(os.replace, tmp, path)
    return entry


# --------------------------------------------------------------------------- #
# Requests
# --------------------------------------------------------------------------- #
def _headers() -> dict:
    mailto = os.environ.get("CROSSREF_MAILTO", "").strip()
    return {"User-Agent": f"PaperScriptor/{__version__}" + (f" (mailto:{mailto})" if mailto else "")}


def _retry_after(r: Any, attempt: int) -> float:
    try:
        wait = float((getattr(r, "headers", None) or {}).get("Retry-After", ""))
    except (TypeError, ValueError):
        wait = 2.0 ** (attempt + 1)
    return max(0.0, min(wait, MAX_WAIT))


class Client:
    """One check: requests one at a time, a pause between them, and no more requests after Crossref keeps failing."""

    def __init__(self, job: Any = None, refresh: bool = False):
        self.job, self.refresh = job, refresh
        self.down = False
        self.calls = 0
        self._last = 0.0

    def get(self, url: str, params: dict | None = None) -> tuple[int, Any]:
        """(status code, JSON) for a 200 or a 404; (0, None) when Crossref couldn't answer."""
        net.check("crossref")
        if self.down:
            return 0, None
        for attempt in range(3):
            if self.job is not None:
                self.job.check()
            wait = SPACING - (time.time() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.time()
            self.calls += 1
            try:
                r = requests.get(url, params=params, headers=_headers(), timeout=20)
            except requests.RequestException:
                time.sleep(2.0 * (attempt + 1))
                continue
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(_retry_after(r, attempt))
                continue
            if r.status_code == 404:
                return 404, None
            if r.status_code != 200:
                return r.status_code, None
            try:
                return 200, r.json()
            except ValueError:
                return 0, None
        self.down = True
        return 0, None


# --------------------------------------------------------------------------- #
# Crossref records
# --------------------------------------------------------------------------- #
def norm_doi(value: Any) -> str:
    v = str(value or "").strip()
    return re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:)", "", v, flags=re.I).lower()


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def _date(parts: Any) -> str | None:
    try:
        p = [int(x) for x in (parts or {}).get("date-parts", [[]])[0] if x is not None]
    except (TypeError, ValueError, IndexError, AttributeError):
        return None
    return "-".join(f"{x:02d}" if i else str(x) for i, x in enumerate(p)) or None


def _year(work: dict) -> int | None:
    for field in ("issued", "published", "published-print", "published-online", "created"):
        d = _date(work.get(field))
        if d:
            return int(d[:4])
    return None


def _notices(work: dict) -> list[dict]:
    """The notices Crossref lists for a work, one per notice and type, with every source that reported it."""
    out: dict[tuple, dict] = {}
    for u in work.get("updated-by") or []:
        if not isinstance(u, dict):
            continue
        kind = re.sub(r"[\s-]+", "_", str(u.get("type") or "").strip().lower())
        doi = norm_doi(u.get("DOI"))
        if not kind:
            continue
        n = out.setdefault((doi, kind), {"type": kind, "label": u.get("label") or kind.replace("_", " ").capitalize(),
                                         "doi": doi or None, "date": _date(u.get("updated")), "sources": []})
        src = str(u.get("source") or "")
        if src and src not in n["sources"]:
            n["sources"].append(src)
    return sorted(out.values(), key=lambda n: n["date"] or "")


def _slim(work: dict) -> dict:
    """What is kept of a Crossref record: identity fields and notices, not the abstract."""
    return {
        "doi": norm_doi(work.get("DOI")),
        "title": " ".join((work.get("title") or [""])[0].split()),
        "subtitle": " ".join((work.get("subtitle") or [""])[0].split()) if work.get("subtitle") else "",
        "year": _year(work),
        "families": [str(a.get("family") or "").strip() for a in work.get("author") or [] if isinstance(a, dict)],
        "type": work.get("type"),
        "version": (work.get("indexed") or {}).get("date-time"),
        "notices": _notices(work),
    }


_MARKED = re.compile(r"^\W*(?:retracted|withdrawn|removed)(?:\s+(?:article|paper|chapter))?\s*[:\]-]\s*", re.I)


def _titles(slim: dict) -> list[str]:
    t = _MARKED.sub("", slim.get("title") or "")          # publishers put "RETRACTED:" before the title
    return [t, f"{t}: {slim['subtitle']}"] if slim.get("subtitle") else [t]


def same_title(title: str, slim: dict) -> bool:
    a = _norm(_MARKED.sub("", title))
    return bool(a) and any(difflib.SequenceMatcher(None, a, _norm(t)).ratio() >= 0.9 for t in _titles(slim))


def _first_family(rec: dict) -> str:
    authors = rec.get("authors") or []
    name = str(authors[0]) if authors else ""
    return _norm(name.split()[-1]) if name.split() else ""


def _same_paper(rec: dict, slim: dict) -> bool:
    """Title search: a close title, a year at most one apart (preprint and journal) and the same first author."""
    if not same_title(rec.get("title") or "", slim):
        return False
    y = rec.get("year")
    if isinstance(y, int) and slim.get("year") and abs(y - slim["year"]) > 1:
        return False
    first, families = _first_family(rec), [_norm(f) for f in slim.get("families") or [] if f]
    return not (first and families and first != families[0])


def work_by_doi(doi: str, client: Client) -> tuple[str, dict | None, str | None]:
    """("found", record, fetched) | ("not_found", None, fetched) | ("unavailable", None, None)."""
    key = f"doi:{doi}"
    hit = _cached(key, client.refresh)
    if hit is not None:
        return ("found" if hit.get("found") else "not_found"), hit.get("work"), hit["fetched"]
    code, data = client.get(f"{API}/{quote(doi, safe='/:;()')}")
    if code == 404:
        e = _put(key, {"found": False, "work": None})
        return "not_found", None, e["fetched"]
    message = (data or {}).get("message") if isinstance(data, dict) else None
    if code != 200 or not isinstance(message, dict):
        return "unavailable", None, None
    slim = _slim(message)
    e = _put(key, {"found": True, "work": slim})
    return "found", slim, e["fetched"]


def work_by_title(rec: dict, client: Client) -> tuple[str, dict | None, str | None]:
    """A DOI for a paper that has none: Crossref's bibliographic search, kept only for the same paper."""
    title = rec.get("title") or ""
    key = f"title:{_norm(title)}:{rec.get('year') or ''}"
    hit = _cached(key, client.refresh)
    if hit is not None:
        if not hit.get("found"):
            return "not_found", None, hit["fetched"]
        return work_by_doi(hit["doi"], client)
    code, data = client.get(API, {"query.bibliographic": title, "rows": 5})
    message = (data or {}).get("message") if isinstance(data, dict) else None
    if code != 200 or not isinstance(message, dict):
        return "unavailable", None, None
    same = [slim for slim in (_slim(i) for i in message.get("items") or [] if isinstance(i, dict) and i.get("DOI")) if _same_paper(rec, slim)]
    if same:        # one paper can have several records; the one that was retracted is the one to know about
        slim = next((s for s in same if status_of(s) == "retracted"), same[0])
        _put(key, {"found": True, "doi": slim["doi"]})
        e = _put(f"doi:{slim['doi']}", {"found": True, "work": slim})
        return "found", slim, e["fetched"]
    e = _put(key, {"found": False})
    return "not_found", None, e["fetched"]


def status_of(work: dict) -> str:
    """The most serious notice of a record. A reinstatement cancels the retractions dated before it."""
    notices = work.get("notices") or []
    reinstated = max((n["date"] or "" for n in notices if n["type"] in REINSTATED), default=None)
    live = [n for n in notices if not (reinstated is not None and n["type"] in RETRACTED
                                        and (n["date"] or "") <= reinstated)]
    kinds = {n["type"] for n in live}
    if kinds & RETRACTED or (_MARKED.match(work.get("title") or "") and reinstated is None):
        return "retracted"
    if kinds & CONCERN:
        return "concern"
    if kinds & CORRECTED:
        return "corrected"
    return "none_found"


def check_record(rec: dict, client: Client, sure: bool = True) -> dict:
    """The Crossref answer for one paper {title, year, authors, doi}. sure=False: the DOI comes from a paper database, which
    can name another record of the same title (a reprint, a comment), so the retracted one is searched for too."""
    out = _check(rec, client)
    if not sure and rec.get("doi") and out["status"] != "retracted" and out["why"] not in ("blocked", "unavailable"):
        found = _check({**rec, "doi": ""}, client)
        if found["status"] == "retracted" or out["identity"] != "match":
            return found
    return out


def _check(rec: dict, client: Client) -> dict:
    out: dict[str, Any] = {"identity": "unknown", "status": "unknown", "why": None, "doi": None, "doi_from": None,
                           "notices": [], "crossref_title": None, "crossref_year": None, "record_version": None,
                           "checked": None}
    if not net.allows("crossref"):
        out["why"] = "blocked"
        return out
    doi = norm_doi(rec.get("doi"))
    if doi:
        state, work, fetched = work_by_doi(doi, client)
        out.update(doi=doi, doi_from=rec.get("doi_from") or rec.get("source"))
    else:
        state, work, fetched = work_by_title(rec, client)
        if work:
            out.update(doi=work["doi"], doi_from="Crossref title search")
    out["checked"] = fetched
    if state == "unavailable":
        out["why"] = "unavailable"
        return out
    if not work:
        out["identity"] = "doi_not_found" if doi else "no_doi"
        out["why"] = "doi_not_found" if doi else "no_doi"
        return out
    out.update(crossref_title=work["title"], crossref_year=work.get("year"), record_version=work.get("version"))
    if not same_title(rec.get("title") or "", work):
        out["identity"], out["why"] = "other_paper", "other_paper"   # notices of another paper say nothing here
        return out
    out["identity"] = "match"
    out["notices"] = work.get("notices") or []
    out["status"] = status_of(work)
    return out
