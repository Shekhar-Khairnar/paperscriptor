"""Do the cited papers support the sentences, and were they retracted? Fake databases, fake model. Offline.
Run: python tests/test_sources.py"""
import contextlib
import io
import json
import os
import sys
import tempfile
import uuid
from urllib.parse import unquote

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fastapi.testclient import TestClient  # noqa: E402

from paperscriptor import cli, config, crossref, latex, llm, net, references, server, workspace  # noqa: E402
from paperscriptor.workspace import issues, sources  # noqa: E402

config.RUNS_DIR = tempfile.mkdtemp()
crossref.SPACING, latex.engine = 0, lambda: None
c = TestClient(server.app)
WORKS = {        # what Crossref knows: DOI -> (title, notices)
    "10.1/gone": ("A Cure for Everything", [("retraction", [2010, 2, 6]), ("correction", [2009, 1, 1])]),
    "10.1/back": ("A Result Restored", [("retraction", [2010]), ("reinstatement", [2012])]),
    "10.1/worry": ("A Doubtful Result", [("expression_of_concern", [2021, 5, 1])]),
    "10.1/good": ("Sparse Attention for Long Documents", []),
    "10.1/other": ("Growing Tomatoes", []),
}
ASKED: list[str] = []
DOWN = {"on": False}


class R:
    headers: dict = {}

    def __init__(self, code, data):
        self.status_code, self._data = code, data

    def json(self):
        return self._data


def work(doi):
    title, notices = WORKS[doi]
    return {"DOI": doi, "title": [title], "author": [{"family": "Hopper"}], "issued": {"date-parts": [[2020]]}, "abstract": "publisher's text",
            "updated-by": [{"type": t, "DOI": "10.1/n", "source": "retraction-watch", "updated": {"date-parts": [d]}} for t, d in notices]}


def fake_get(url, params=None, headers=None, timeout=None):
    assert url.startswith("https://api.crossref.org/works") and "@" not in str(headers)
    ASKED.append(url + str(params or ""))
    if DOWN["on"]:
        return R(400, {})
    if params:
        return R(200, {"message": {"items": [work(d) for d, (t, _) in WORKS.items() if t == params["query.bibliographic"]]}})
    doi = unquote(url.split("/works/")[1])
    return R(200, {"message": work(doi)}) if doi in WORKS else R(404, None)


crossref.requests.get = fake_get

# ---- Crossref: is it that paper, and what happened to it? ----
client = crossref.Client()


def notice(title, doi="", year=2020, authors=("Grace Hopper",)):
    b = crossref.check_record({"title": title, "doi": doi, "year": year, "authors": list(authors)}, client)
    return b["identity"], b["status"]


assert notice("A cure for everything", "https://doi.org/10.1/GONE") == ("match", "retracted")
assert notice("A Result Restored", "10.1/back") == ("match", "none_found")          # the retraction was taken back
assert notice("A Doubtful Result", "10.1/worry") == ("match", "concern")
assert notice("Sparse Attention for Long Documents", "10.1/other") == ("other_paper", "unknown")
assert notice("Unknown", "10.1/none") == ("doi_not_found", "unknown")
assert notice("Sparse Attention for Long Documents") == ("match", "none_found")     # no DOI: found by title, year and author
assert notice("Sparse Attention for Long Documents", year=2001) == ("no_doi", "unknown")
# a database can give the DOI of another record with the same title: the retracted one is found all the same
WORKS["10.1/comment"], WORKS["10.1/marked"] = ("A Cure for Everything", []), ("RETRACTED: Growing Tomatoes", [])
twin = {"title": "A Cure for Everything", "doi": "10.1/comment", "year": 2020, "authors": ["Grace Hopper"]}
assert crossref.check_record(twin, client)["status"] == "none_found" and crossref.check_record(twin, client, sure=False)["status"] == "retracted"
assert notice("Growing tomatoes", "10.1/marked") == ("match", "retracted")
del WORKS["10.1/comment"], WORKS["10.1/marked"]
n = len(ASKED)
assert notice("A Cure for Everything", "10.1/gone") == ("match", "retracted") and len(ASKED) == n       # kept, not asked again
with open(crossref.cache_path(), encoding="utf-8") as f:
    assert "publisher's text" not in f.read()
DOWN["on"] = True
assert crossref.check_record({"title": "New", "doi": "10.1/new"}, client)["why"] == "unavailable"
DOWN["on"] = False
net.set_mode("offline")
assert crossref.check_record({"title": "A Cure for Everything", "doi": "10.1/gone"}, client)["why"] == "blocked"
net.set_mode("cloud")

# ---- the sentences that cite something ----
DOC = """\\documentclass{article}
\\begin{document}
\\section{Introduction}
Long documents need sparse attention, e.g. with windows \\cite{hopper2020}. Everything can be cured \\citep{cure2009}, as
Smith et al. show \\cite{hopper2020,back2010}. % \\cite{hidden}
This sentence cites nothing.

\\citet{worry2021} report an error of 3\\%.
\\begin{table}\\caption{Data from \\cite{tomato}, on two sets.}\\end{table}
Ghosts exist in models \\cite{ghost2022}.
\\nocite{*}
\\bibliography{refs}
\\end{document}
"""
BIB = "".join(f"@{kind}{{{key},\n title={{{title}}},\n author={{Hopper, Grace}},\n year={{{year}}},\n doi={{{doi}}}\n}}\n" for kind, key, title, year, doi in (
    ("article", "hopper2020", "Sparse {A}ttention for Long Documents", 2020, "10.1/good"), ("article", "cure2009", "A Cure for Everything", 2020, "10.1/gone"),
    ("article", "back2010", "A Result Restored", 2020, "10.1/back"), ("article", "worry2021", "A Doubtful Result", 2020, "10.1/worry"),
    ("article", "tomato", "Sparse Attention for Long Documents", 2020, "10.1/other"), ("article", "ghost2022", "Ghosts in the Model", 2022, "")))
run = os.path.join(config.RUNS_DIR, f"20990101-000001-{uuid.uuid4().hex[:8]}")
os.makedirs(os.path.join(run, "paper"))
for name, text in (("main.tex", DOC), ("refs.bib", BIB)):
    with open(os.path.join(run, "paper", name), "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
workspace.load_state(run, "main.tex")
got = [(p["key"], p["sentence"], p["line"]) for p in sources.cited(issues.Source({"main.tex": DOC, "refs.bib": BIB}, "main.tex"))]
assert got == [("hopper2020", "Long documents need sparse attention, e.g. with windows [HERE].", 4),
               ("cure2009", "Everything can be cured [HERE], as Smith et al. show [other].", 4),
               ("hopper2020", "Everything can be cured [other], as Smith et al. show [HERE].", 5),
               ("back2010", "Everything can be cured [other], as Smith et al. show [HERE].", 5),
               ("worry2021", "[HERE] report an error of 3 %.", 8), ("tomato", "Data from [HERE], on two sets.", 9), ("ghost2022", "Ghosts exist in models [HERE].", 10)], got

# ---- the check ----
ABSTRACTS = {"Sparse Attention for Long Documents": "We propose sparse attention with windows for long documents. It needs less memory.",
             "A Cure for Everything": "We cure two diseases in mice.", "A Result Restored": "", "A Doubtful Result": "The model reaches an error of 5% on notes."}
LOOKED: list[str] = []


def fake_verify(title, year, cfg, state, job, notices=True):
    LOOKED.append(title)
    assert not notices                                                               # the check looks at the notices itself
    if title not in ABSTRACTS:
        state["last"] = "not_found"
        return None, None
    return {"title": title, "year": year, "abstract": ABSTRACTS[title], "authors": [{"name": "Grace Hopper"}]}, "Semantic Scholar"


references.verify_paper = fake_verify
SEEN: list[str] = []
REPLIES: list[dict] = []


def fake_chat(self, model, system, user, *a, **k):
    SEEN.append(user)
    self.job.cost += 0.002
    return json.dumps(REPLIES.pop(0))


llm.LLM.chat = fake_chat
url = f"/api/projects/{os.path.basename(run)}"
assert not c.get(url + "/issues").json()["sources"]["checked"]
REPLIES.append({"items": [
    {"n": 1, "verdict": "supports", "quote": "sparse attention with windows for long documents"},
    {"n": 2, "verdict": "supports", "quote": "cures everything"},                    # not in the abstract: an opinion
    {"n": 3, "verdict": "partly", "quote": "We cure two diseases in mice", "note": "Only two diseases, in mice."},
    {"n": 4, "verdict": "contradicts", "quote": "an error of 5% on notes", "note": "It says 5%."}, {"n": 77, "verdict": "supports"}, "junk"]})
d = c.post(url + "/sources", json={"model": "x/y", "api_key": "k"}).json()
assert d["cost"] == 0.002 and d["checked"] and len(SEEN) == 1 and "[HERE]" in SEEN[0] and "--- SOURCE tomato" in SEEN[0], d
assert SEEN[0].index("--- SOURCE hopper2020") < SEEN[0].index("[2] Everything can be cured [other]") < SEEN[0].index("--- SOURCE cure2009")
by = {(p["key"], p["line"]): p["verdict"] for p in d["places"]}
assert by == {("hopper2020", 4): "supports", ("cure2009", 4): "partly", ("hopper2020", 5): "unclear", ("back2010", 5): "no_abstract",
              ("worry2021", 8): "contradicts", ("tomato", 9): "", ("ghost2022", 10): "no_abstract"}, by
found = [i for i in c.get(url + "/issues").json()["issues"] if i["kind"] in ("retracted", "source", "support")]
said = {(i["kind"], i["level"], i["line"]): i["what"] + " " + i["fix"] for i in found}
assert set(said) == {("retracted", "must", 4), ("retracted", "should", 8), ("source", "should", 9), ("source", "should", 10), ("support", "should", 4),
                     ("support", "should", 8)}, said
assert "was retracted on 2010-02-06" in said["retracted", "must", 4] and "belongs to another paper: \"Growing Tomatoes\"" in said["source", "should", 9]
assert "Only two diseases, in mice." in said["support", "should", 4] and "Its abstract: \"We cure two diseases in mice\"" in said["support", "should", 4]
assert "No paper called \"Ghosts in the Model\"" in said["source", "should", 10]
assert references.load_library(run)["papers"]["hopper2020"]["abstract"].startswith("We propose")

# a changed sentence is asked about again, the others are not; a corrected paper has no old findings
with open(os.path.join(run, "paper", "main.tex"), encoding="utf-8") as f:
    text = f.read()
workspace.save_file(run, "main.tex", text.replace("an error of 3\\%", "an error of 5\\%").replace("Everything can be cured \\citep{cure2009}, as\n", "As\n"))
assert workspace.read_file(run, "main.tex")["text"] != text
left = [i["kind"] for i in workspace.list_issues(run)["issues"] if i["kind"] in ("retracted", "support")]
assert left == ["retracted"], left                                                   # the concern about worry2021 stays
REPLIES.append({"items": [{"n": n, "verdict": "supports", "quote": "error of 5%"} for n in (1, 2, 3)]})
LOOKED.clear()
d = c.post(url + "/sources", json={"model": "x/y", "api_key": "k"}).json()
assert "[1]" in SEEN[1] and "windows [HERE]" not in SEEN[1] and "error of 5 %" in SEEN[1], SEEN[1]
assert "Sparse Attention for Long Documents" not in LOOKED[:1] and {p["verdict"] for p in d["places"] if p["key"] == "worry2021"} == {"supports"}
# without a model: the notices only
d = c.post(url + "/sources", json={"ask": False}).json()
assert len(SEEN) == 2 and d["cost"] == 0
with contextlib.redirect_stdout(io.StringIO()) as out:
    assert cli.main(["sources", os.path.basename(run), "--no-model"]) == 0            # 1 with a retracted paper; that one is no longer cited
assert "should main.tex, line 8: The journal published an expression of concern" in out.getvalue(), out.getvalue()
net.set_mode("offline")
r = c.post(url + "/sources", json={"ask": False})
assert r.status_code == 400 and "offline" in r.json()["detail"].lower(), r.text
net.set_mode("cloud")
print("ALL SOURCES TESTS PASSED")
