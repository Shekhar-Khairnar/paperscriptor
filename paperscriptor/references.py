"""Checking that papers exist (Semantic Scholar, then OpenAlex), keeping what was found about each one (the
project's reference library, references.json) and turning them into BibTeX."""

import datetime
import difflib
import json
import os
import re
import time

import requests

from . import crossref, journal, net
from .llm import Cancelled


S2_SEARCH_URL = "https://api.semanticscholar.org/graph/v1/paper/search"
OPENALEX_URL = "https://api.openalex.org/works"


# --------------------------------------------------------------------------- #
# Semantic Scholar verification
# --------------------------------------------------------------------------- #
def _date_allowed(paper: dict, cutoff: str) -> bool:
    try:
        cy, cm = (int(x) for x in cutoff.split("-")[:2])
    except Exception:
        return True
    pd = paper.get("publicationDate")
    if pd:
        try:
            y, m = (int(x) for x in pd.split("-")[:2])
            return (y, m) <= (cy, cm)
        except Exception:
            pass
    if paper.get("year"):
        return int(paper["year"]) <= cy
    return True


def _best_match(title, year_hint, cutoff, papers):
    """Pick the candidate whose title best matches (fuzzy), within the cutoff date."""
    best, best_score = None, 0.0
    for p in papers:
        if not p.get("title") or not _date_allowed(p, cutoff):
            continue
        raw = difflib.SequenceMatcher(None, title.lower(), p["title"].lower()).ratio() * 100
        if raw < 75:
            continue  # bonuses below must not lift a different paper over the threshold
        score = raw
        if year_hint and p.get("year") == year_hint:
            score += 10
        if p.get("abstract"):
            score += 2
        if "arxiv" not in (p.get("venue") or "arxiv").lower():
            score += 3  # prefer the published version over the preprint
        if score > best_score:
            best, best_score = p, score
    if not best or best_score <= 70:
        return None
    if not best.get("abstract"):
        # Publishers sometimes withhold abstracts; borrow one from a same-titled copy (e.g. the arXiv preprint)
        for p in papers:
            if p is not best and p.get("abstract") and _norm(p.get("title")) == _norm(best["title"]):
                best = {**best, "abstract": p["abstract"], "abstract_from": "a same-titled copy"}
                break
    return best


def s2_lookup(title, year_hint, cutoff, s2_key, job):
    """Returns (paper | None, status) with status in ok | nomatch | ratelimited | error."""
    headers = {"x-api-key": s2_key} if s2_key else {}
    params = {
        "query": title,
        "limit": 3,
        "fields": "title,authors,venue,year,abstract,tldr,citationCount,journal,publicationDate,externalIds,url",
    }
    net.check("literature")
    for attempt in range(3):
        job.check()
        try:
            r = requests.get(S2_SEARCH_URL, headers=headers, params=params, timeout=20)
        except requests.RequestException:
            time.sleep(2 * (attempt + 1))
            continue
        if r.status_code == 429:
            time.sleep(2 ** (attempt + 1))  # exponential backoff: 2s, 4s, 8s
            continue
        if r.status_code != 200:
            return None, "error"
        best = _best_match(title, year_hint, cutoff, r.json().get("data") or [])
        if best and not best.get("abstract") and (best.get("tldr") or {}).get("text"):
            # many journals withhold abstracts; S2's TLDR (a generated one-sentence summary) helps
            best = {**best, "abstract": best["tldr"]["text"], "abstract_from": "Semantic Scholar TLDR"}
        return best, ("ok" if best else "nomatch")
    return None, "ratelimited"


def _openalex_abstract(inverted: dict | None) -> str:
    if not inverted:
        return ""
    words = sorted((pos, w) for w, positions in inverted.items() for pos in positions)
    return " ".join(w for _, w in words)


def _openalex_to_paper(w: dict) -> dict:
    """Convert an OpenAlex work into the same shape Semantic Scholar returns."""
    src = (w.get("primary_location") or {}).get("source") or {}
    venue = (src.get("display_name") or "").split("/")[0].strip()
    if "arxiv" in venue.lower():
        venue = "arXiv"
    ids = {k: str(v) for k, v in (w.get("ids") or {}).items() if v}
    bib = w.get("biblio") or {}
    first, last = bib.get("first_page"), bib.get("last_page")
    pages = f"{first}--{last}" if first and last and first != last else first
    journal = {"name": venue, "volume": bib.get("volume"), "pages": pages} if src.get("type") == "journal" else None
    return {
        "title": w.get("display_name") or "",
        "authors": [{"name": a["author"]["display_name"]} for a in w.get("authorships") or []
                    if (a.get("author") or {}).get("display_name")],
        "venue": venue,               # "" when OpenAlex has no venue: unknown, never guessed
        "year": w.get("publication_year"),
        "externalIds": {**({"DOI": _doi(w.get("doi") or ids.get("doi"))} if (w.get("doi") or ids.get("doi")) else {}),
                        **({"OpenAlex": ids["openalex"].rsplit("/", 1)[-1]} if ids.get("openalex") else {}),
                        **({"PubMed": ids["pmid"].rsplit("/", 1)[-1]} if ids.get("pmid") else {})},
        "url": w.get("id") or "",
        "publicationDate": w.get("publication_date"),
        "abstract": _openalex_abstract(w.get("abstract_inverted_index")),
        "citationCount": w.get("cited_by_count") or 0,
        "journal": journal,
    }


def openalex_lookup(title, year_hint, cutoff, oa_key, job):
    """Fallback verification via OpenAlex. Returns (paper | None, status) like s2_lookup."""
    clean = re.sub(r"[^\w\s-]", " ", title)  # commas/colons break OpenAlex filter syntax
    params = {
        "filter": f"title.search:{clean}",
        "per-page": 5,
        "select": "id,doi,ids,display_name,publication_year,publication_date,authorships,primary_location,"
                  "cited_by_count,biblio,abstract_inverted_index",
    }
    if oa_key:
        params["api_key"] = oa_key
    net.check("literature")
    for attempt in range(3):
        job.check()
        try:
            r = requests.get(OPENALEX_URL, params=params, timeout=20)
        except requests.RequestException:
            time.sleep(2 * (attempt + 1))
            continue
        if r.status_code == 429:
            return None, "ratelimited"  # daily budget used up; retrying won't help
        if r.status_code != 200:
            return None, "error"
        papers = [_openalex_to_paper(w) for w in r.json().get("results") or []]
        best = _best_match(title, year_hint, cutoff, papers)
        return best, ("ok" if best else "nomatch")
    return None, "error"


def _safe(lookup, *args):
    """Run one lookup; an unexpected error (bad JSON, odd response) counts as 'not found', not a crash."""
    try:
        return lookup(*args)
    except Cancelled:
        raise
    except Exception:
        return None, "error"


def _strong_title(asked: str, found: str) -> bool:
    return difflib.SequenceMatcher(None, _norm(asked), _norm(found)).ratio() >= 0.9


def verify_paper(title, year_hint, cfg, state, job, notices=True):
    """(paper, source_name) of the paper with this title, or (None, None) with the reason in state["last"]. With notices,
    a paper that Crossref lists as retracted is refused, so it can't be cited."""
    paper, source = _find_paper(title, year_hint, cfg, state, job)
    doi = _doi((paper.get("externalIds") or {}).get("DOI")) if paper else ""
    if paper and notices and net.allows("crossref"):
        about = {"title": paper["title"], "year": paper.get("year"), "doi": doi, "authors": [a["name"] for a in paper.get("authors") or [] if a.get("name")]}
        try:
            block = crossref.check_record(about, state.setdefault("crossref", crossref.Client(job)), sure=False)
        except Cancelled:
            raise
        except Exception:        # an odd answer must not end a run: the paper stays, unchecked
            return paper, source
        if block["status"] == "retracted":
            state["last"] = "retracted"
            job.log(f"  Not used, because it was retracted: {paper['title']}")
            return None, None
        paper = {**paper, "crossref": block}
    return paper, source


def _find_paper(title, year_hint, cfg, state, job):
    """Semantic Scholar first; OpenAlex when S2 finds nothing, lacks an abstract, or is rate-limiting.
    A paper found without any abstract is still kept when its title matches almost exactly (it exists;
    the writer just gets less context). Returns (paper, source_name) or (None, None).
    When the network policy blocks the reference check, nothing is looked up and (None, None) is returned.
    state["last"] says why the last title was not verified: blocked, not_found, unavailable or weak_title."""
    state["last"] = ""
    if not net.allows("literature"):
        state["last"] = "blocked"
        if not state.get("told_blocked"):
            state["told_blocked"] = True
            job.log("  " + net.blocked_message("literature"))
        return None, None
    cutoff = cfg["cutoff"]
    no_abstract = None
    if not state["s2_down"]:
        paper, status = _safe(s2_lookup, title, year_hint, cutoff, cfg.get("s2_api_key"), job)
        time.sleep(1.1)  # stay under 1 request/second
        if status == "ratelimited":
            state["s2_streak"] += 1
            if state["s2_streak"] >= 2:
                state["s2_down"] = True
                job.log("  Semantic Scholar keeps rate-limiting (no API key?), so OpenAlex is used for the rest of this run.")
        else:
            state["s2_streak"] = 0
        if paper and paper.get("abstract"):
            return paper, "Semantic Scholar"
        if paper:
            no_abstract = (paper, "Semantic Scholar")
    if not state["oa_down"]:
        paper, status = _safe(openalex_lookup, title, year_hint, cutoff, cfg.get("openalex_api_key"), job)
        time.sleep(0.2)
        if status == "ratelimited":
            state["oa_down"] = True
            job.log("  OpenAlex's free daily budget is used up. A free OpenAlex key raises it "
                    "(https://openalex.org/settings/api).")
        if paper and paper.get("abstract"):
            return paper, "OpenAlex"
        if paper and not no_abstract:
            no_abstract = (paper, "OpenAlex")
    if no_abstract and _strong_title(title, no_abstract[0].get("title") or ""):
        return {**no_abstract[0], "abstract": no_abstract[0].get("abstract") or ""}, no_abstract[1]
    state["last"] = "weak_title" if no_abstract else (
        "unavailable" if state["s2_down"] and state["oa_down"] else "not_found")
    return None, None


# --------------------------------------------------------------------------- #
# The project's reference library: everything found about each cited paper, kept before any prompt shortens it
# --------------------------------------------------------------------------- #
LIBRARY_FILE = "references.json"
WHY_UNRESOLVED = {
    "blocked": "the reference check is off in this network mode",
    "not_found": "no paper with this title in Semantic Scholar or OpenAlex",
    "unavailable": "Semantic Scholar and OpenAlex were unavailable",
    "weak_title": "only a paper with a different title and no abstract was found",
    "title_mismatch": "the paper found has a different title",
    "retracted": "the paper was retracted",
}


def _doi(value) -> str:
    """A DOI without its resolver prefix ("https://doi.org/10.1/x" -> "10.1/x"); "" when there is none."""
    v = str(value or "").strip()
    return re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:)", "", v, flags=re.I)


def record(paper: dict, source: str, key: str, asked: str = "", year_hint=None) -> dict:
    """The library entry of a verified paper: its identity, provenance and full abstract. Unknown stays unknown:
    no venue is invented, and the abstract's origin is named (the database, its TLDR, or a same-titled copy)."""
    ext = {k: str(v) for k, v in (paper.get("externalIds") or {}).items() if v not in (None, "")}
    if ext.get("DOI"):
        ext["DOI"] = _doi(ext["DOI"])
    journal = paper.get("journal") or {}
    abstract = paper.get("abstract") or ""
    return {
        "citation_key": key, "title": paper.get("title") or "", "asked_title": asked or paper.get("title") or "",
        "authors": [a["name"] for a in paper.get("authors") or [] if a.get("name")],
        "year": paper.get("year") or year_hint, "publication_date": paper.get("publicationDate") or None,
        "venue": paper.get("venue") or None, "journal": journal.get("name") or None,
        "volume": journal.get("volume") or None, "pages": journal.get("pages") or None,
        "doi": ext.get("DOI") or None, "external_ids": ext, "url": paper.get("url") or None,
        "abstract": abstract,
        "abstract_from": (paper.get("abstract_from") or source) if abstract else None,
        "citation_count": paper.get("citationCount") or 0,
        "source": source, "retrieved": datetime.date.today().isoformat(), "crossref": paper.get("crossref"),
    }


def load_library(run: str) -> dict:
    try:
        with open(os.path.join(run, LIBRARY_FILE), encoding="utf-8") as f:
            lib = json.load(f)
    except (OSError, ValueError):
        lib = {}
    return {"version": 1, "papers": dict(lib.get("papers") or {}), "unresolved": list(lib.get("unresolved") or [])}


def save_library(run: str, papers=(), unresolved=()) -> dict:
    """Add verified papers (records) and titles that couldn't be verified to the project's library. A title that is
    verified later leaves the unresolved list."""
    lib = load_library(run)
    for p in papers:
        lib["papers"][p["citation_key"]] = p
    found = {_norm(p.get("asked_title") or "") for p in lib["papers"].values()} | \
        {_norm(p.get("title") or "") for p in lib["papers"].values()}
    old = [u for u in lib["unresolved"] if _norm(u["title"]) not in found]
    for u in unresolved:
        if _norm(u["title"]) in found:
            continue
        old = [x for x in old if _norm(x["title"]) != _norm(u["title"])]
        old.append({"title": u["title"], "year": u.get("year"), "why": u.get("why") or "not_found",
                    "where": u.get("where") or "", "time": u.get("time") or datetime.date.today().isoformat()})
    lib["unresolved"] = old
    tmp = os.path.join(run, LIBRARY_FILE + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(lib, f, indent=1, ensure_ascii=False)
    journal.patiently(os.replace, tmp, os.path.join(run, LIBRARY_FILE))
    return lib


def _norm(title: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (title or "").lower())


STOPWORDS = {"the", "a", "an", "in", "on", "at", "for", "to", "of", "and", "is", "are", "with", "by", "study"}


def _make_key(authors, year, title):
    last = authors[0]["name"].split()[-1] if authors and authors[0].get("name") else "Unknown"
    last = re.sub(r"[^a-zA-Z]", "", last).capitalize() or "Anon"
    words = [w.capitalize() for w in re.sub(r"[^a-zA-Z0-9\s]", "", title.lower()).split() if w not in STOPWORDS]
    return f"{last}{year or 'nd'}{''.join(words[:2]) or 'Paper'}"


def _bib_escape(s: str) -> str:
    return re.sub(r"(?<!\\)([&%#_$])", r"\\\1", str(s or ""))


def make_bibtex(papers: list) -> str:
    entries = []
    for p in papers:
        authors = " and ".join(_bib_escape(a) for a in p["authors"]) or "Unknown"
        if p.get("journal"):
            venue_line = f"  journal={{{_bib_escape(p['journal'])}}},\n"
            kind = "article"
        elif p.get("venue"):
            venue_line = f"  booktitle={{{_bib_escape(p['venue'])}}},\n"
            kind = "inproceedings"
        else:                       # venue unknown: no venue is invented
            venue_line, kind = "", "misc"
        entry = (
            f"@{kind}{{{p['citation_key']},\n"
            f"  title={{{{{_bib_escape(p['title'])}}}}},\n"
            f"  author={{{authors}}},\n{venue_line}"
            f"  year={{{p['year'] or ''}}}"
        )
        if p.get("volume"):
            entry += f",\n  volume={{{_bib_escape(p['volume'])}}}"
        if p.get("pages"):
            entry += f",\n  pages={{{_bib_escape(p['pages'])}}}"
        if p.get("doi"):
            entry += f",\n  doi={{{_bib_escape(p['doi'])}}}"
        entries.append(entry + "\n}")
    return "\n\n".join(entries) + "\n"
