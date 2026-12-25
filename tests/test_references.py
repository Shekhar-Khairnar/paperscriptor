"""Reference checks with fake Semantic Scholar / OpenAlex responses (no network). Run: python tests/test_references.py"""
import os, sys, tempfile, time, types
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from paperscriptor import config, llm, references

references.time = types.SimpleNamespace(sleep=lambda s: None, time=time.time)


class R:
    def __init__(self, status, data): self.status_code, self._d, self.text = status, data, str(data)
    def json(self): return self._d


S2 = {
    "With Abstract": {"title": "With Abstract", "year": 2020, "abstract": "Full abstract.", "authors": [{"name": "A B"}]},
    "Only A Tldr Here": {"title": "Only A Tldr Here", "year": 2009, "abstract": None, "tldr": {"text": "Short summary."},
                         "authors": [{"name": "C D"}]},
    "No Abstract At All In This Journal": {"title": "No Abstract At All In This Journal", "year": 2010, "abstract": None,
                                           "authors": [{"name": "E F"}]},
    "Effects of team training on surgical outcomes": {"title": "Effects of team training on surgical outcomes in rural hospitals: a cohort", "year": 2011,
                                                   "abstract": None, "authors": [{"name": "G H"}]},
}
OA_LIMITED = {"on": False}


def fake_get(url, headers=None, params=None, timeout=None):
    if "crossref" in url:
        if params:                              # a search by title
            return R(200, {"message": {"items": []}})
        return R(200, {"message": {"DOI": url.split("/works/")[1], "title": ["Withdrawn Result" if "bad" in url else "Long Abstract Paper"],
                                   "updated-by": [{"type": "retraction", "source": "retraction-watch"}] if "bad" in url else []}})
    if "openalex" in url:
        return R(429, {}) if OA_LIMITED["on"] else R(200, {"results": []})
    hit = S2.get(params["query"])
    assert "tldr" in params["fields"]
    return R(200, {"data": [hit] if hit else []})


references.requests.get = fake_get
config.RUNS_DIR = tempfile.mkdtemp()          # Crossref's answers are kept there
job = llm.Job("r", tempfile.mkdtemp())
cfg = {"cutoff": "2026-11", "s2_api_key": "k", "openalex_api_key": ""}


def check(title):
    state = {"s2_down": False, "s2_streak": 0, "oa_down": False}
    return references.verify_paper(title, None, cfg, state, job)


p, src = check("With Abstract")
assert p["abstract"] == "Full abstract." and src == "Semantic Scholar"
p, _ = check("Only A Tldr Here")
assert p["abstract"] == "Short summary."                      # TLDR fills in a missing abstract
OA_LIMITED["on"] = True
p, src = check("No Abstract At All In This Journal")
assert p and p["abstract"] == "" and src == "Semantic Scholar"  # exact title: kept even without any abstract
p, _ = check("Effects of team training on surgical outcomes")
assert p is None                                              # near-miss title without abstract: dropped
p, _ = check("A Paper That Does Not Exist")
assert p is None
OA_LIMITED["on"] = False

# M6: what was found is kept whole, with where it came from; unknown stays unknown
S2["Long Abstract Paper"] = {"title": "Long Abstract Paper", "year": 2021, "abstract": "x" * 2400, "venue": "",
                             "authors": [{"name": "I J"}], "externalIds": {"DOI": "10.1234/ABC.5", "ArXiv": "2101.00001",
                                                                           "CorpusId": 42},
                             "url": "https://www.semanticscholar.org/paper/abc", "publicationDate": "2021-03-04"}
st = {"s2_down": False, "s2_streak": 0, "oa_down": False}
p, src = references.verify_paper("Long Abstract Paper", None, cfg, st, job)
rec = references.record(p, src, "J2021Long", "Long abstract paper", None)
assert rec["abstract"] == "x" * 2400 and rec["abstract_from"] == "Semantic Scholar"   # not cut at 1,500
assert rec["doi"] == "10.1234/ABC.5" and rec["external_ids"] == {"DOI": "10.1234/ABC.5", "ArXiv": "2101.00001", "CorpusId": "42"}
assert rec["venue"] is None and rec["source"] == "Semantic Scholar" and len(rec["retrieved"]) == 10   # no arXiv guess
assert rec["asked_title"] == "Long abstract paper" and rec["publication_date"] == "2021-03-04"
p, src = check("Only A Tldr Here")
assert references.record(p, src, "k")["abstract_from"] == "Semantic Scholar TLDR"
p, src = check("No Abstract At All In This Journal")
assert references.record(p, src, "k")["abstract_from"] is None
# a retracted paper can't be cited: not by the pipeline, not by the chat
assert rec["crossref"]["status"] == "none_found"
S2["Withdrawn Result"] = {"title": "Withdrawn Result", "year": 2020, "abstract": "Strong.", "authors": [], "externalIds": {"DOI": "10.1234/bad"}}
st = {"s2_down": False, "s2_streak": 0, "oa_down": False}
assert references.verify_paper("Withdrawn Result", None, cfg, st, job) == (None, None) and st["last"] == "retracted"
assert references.verify_paper("Withdrawn Result", None, cfg, st, job, notices=False)[0]
# why a title wasn't verified
st = {"s2_down": False, "s2_streak": 0, "oa_down": False}
assert references.verify_paper("A Paper That Does Not Exist", None, cfg, st, job) == (None, None) and st["last"] == "not_found"
OA_LIMITED["on"] = True
st = {"s2_down": False, "s2_streak": 0, "oa_down": False}
references.verify_paper("Effects of team training on surgical outcomes", None, cfg, st, job)
assert st["last"] == "weak_title"
OA_LIMITED["on"] = False
# OpenAlex: identifiers kept, a missing venue is not called arXiv
w = {"id": "https://openalex.org/W123", "doi": "https://doi.org/10.5555/xyz", "display_name": "A Work", "publication_year": 2019,
     "ids": {"openalex": "https://openalex.org/W123", "pmid": "https://pubmed.ncbi.nlm.nih.gov/999"}, "authorships": [],
     "primary_location": {"source": None}}
op = references._openalex_to_paper(w)
assert op["venue"] == "" and op["externalIds"] == {"DOI": "10.5555/xyz", "OpenAlex": "W123", "PubMed": "999"}
orec = references.record(op, "OpenAlex", "Anon2019Work")
assert orec["venue"] is None and orec["doi"] == "10.5555/xyz" and orec["url"] == "https://openalex.org/W123"
w["primary_location"] = {"source": {"display_name": "arXiv (Cornell University)", "type": "repository"}}
assert references._openalex_to_paper(w)["venue"] == "arXiv"                     # a real arXiv venue is kept
# BibTeX: unknown venue -> @misc without a made-up booktitle; the DOI is kept
bib = references.make_bibtex([{"citation_key": "Anon2019Work", "title": "A Work", "authors": ["A B"], "year": 2019,
                               "venue": None, "doi": "10.5555/xyz"},
                              {"citation_key": "C2020", "title": "Conf Paper", "authors": [], "year": 2020, "venue": "NeurIPS"}])
assert "@misc{Anon2019Work," in bib and "booktitle" not in bib.split("@inproceedings")[0] and "doi={10.5555/xyz}" in bib
assert "@inproceedings{C2020," in bib and "booktitle={NeurIPS}" in bib and "arXiv" not in bib
# the project's library: merged, and a title verified later leaves the unresolved list
run = tempfile.mkdtemp()
references.save_library(run, [rec], [{"title": "Missing One", "year": 2020, "why": "not_found", "where": "Introduction"},
                                     {"title": "Later Found", "why": "unavailable"}])
lib = references.load_library(run)
assert list(lib["papers"]) == ["J2021Long"] and [u["title"] for u in lib["unresolved"]] == ["Missing One", "Later Found"]
assert lib["unresolved"][0]["where"] == "Introduction" and lib["unresolved"][1]["why"] == "unavailable"
later = {**rec, "citation_key": "K2022Later", "title": "Later Found", "asked_title": "Later Found"}
lib = references.save_library(run, [later], [{"title": "missing one", "why": "blocked"}])
assert sorted(lib["papers"]) == ["J2021Long", "K2022Later"]
assert [(u["title"], u["why"]) for u in lib["unresolved"]] == [("missing one", "blocked")]   # updated, not doubled
assert references.load_library(tempfile.mkdtemp()) == {"version": 1, "papers": {}, "unresolved": []}
print("ALL REFERENCE TESTS PASSED")
