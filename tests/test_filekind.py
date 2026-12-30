"""What each file of a project is (filekind.py), and that only the paper is checked as a paper: main file, Issues tab, chat,
writing check. Offline: fake engine, fake model.
Run: python tests/test_filekind.py"""
import io
import json
import os
import re
import sys
import tempfile
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fastapi.testclient import TestClient  # noqa: E402

from paperscriptor import cli, config, filekind, ingest, latex, llm, server, venues, workspace  # noqa: E402
from paperscriptor.workspace import agent, issues as wi  # noqa: E402
from paperscriptor.workspace.chat import EDITOR_SYSTEM_PROMPT, _context, plan_file_ops  # noqa: E402

latex.engine = lambda *a, **k: None
ABSTRACT = "\\begin{abstract}\nWe study fusion.\n\\end{abstract}\n"


def tex(title="", body="\\section{Introduction}\nText.", cls="article", pre=""):
    return (f"\\documentclass{{{cls}}}\n{pre}" + (f"\\title{{{title}}}\n" if title else "")
            + "\\begin{document}\n" + ("\\maketitle\n" if title else "") + body + "\n\\end{document}\n")


S = "\\renewcommand{\\thefigure}{S\\arabic{figure}}\n"
# ---- one file at a time: what it says decides, then its name ----
for rel, text, kind in (
        # a paper stays a paper, also without its title or abstract, and whatever it is called
        ("main.tex", tex("Fusion", ABSTRACT), "paper"), ("main.tex", tex(), "paper"), ("main.tex", tex("Fusion"), "paper"),
        ("supplementary.tex", tex("Fusion", ABSTRACT), "paper"), ("review.tex", tex("A Review of Gated Fusion", ABSTRACT), "paper"),
        ("review.tex", tex("Review of Gated Fusion"), "paper"), ("dose_response.tex", tex("Dose Response of X"), "paper"),
        ("supplementation.tex", tex(), "paper"), ("x.tex", tex("Supporting Information Systems in Hospitals"), "paper"),
        ("x.tex", tex("Appendix Cancer Outcomes"), "paper"), ("x.tex", tex("Supplementary oxygen in intensive care", ABSTRACT), "paper"),
        ("main.tex", tex("Fusion", "\\section{Introduction}\nText.\n\\appendix\n" + S + "\\section*{Supplementary Material}"), "paper"),
        # supplements
        ("supplementary.tex", tex("Fusion"), "supplement"), ("MAVISSupplementary.tex", tex(), "supplement"), ("SI.tex", tex(), "supplement"),
        ("x.tex", tex("Supplementary Material for Fusion"), "supplement"), ("x.tex", tex("Fusion: Supplementary Material", ABSTRACT), "supplement"),
        ("x.tex", tex("Fusion \\\\ \\large Supplementary Material"), "supplement"), ("x.tex", tex("", "\\section*{Supplementary Material}\nMore."), "supplement"),
        ("x.tex", tex("", S + "\\section{More}"), "supplement"), ("x.tex", tex("", "\\section{Appendix A: Proofs}"), "supplement"),
        ("sections/supp.tex", "\\section{More}", "supplement"),
        # answers, letters, slides
        ("response.tex", tex("Response to Reviewers"), "response"), ("rebuttal.tex", tex("Fusion"), "response"),
        ("x.tex", tex("", "\\textbf{Response to the reviewers' comments}\n\nDear Editor,"), "response"),
        ("x.tex", tex("", "\\begin{letter}{X}\\opening{Dear Editor,} We submit.", "letter"), "letter"), ("cover_letter.tex", tex("", "Hello."), "letter"),
        ("talk.tex", tex("Fusion", "", "beamer"), "slides"), ("sections/intro.tex", "\\section{Introduction}", "latex"),
        # plain text is never the paper
        ("review_supplementary.txt", "Table S2 has no caption.", "review"), ("review_supplementary.txt", "Supplementary Material\n\nTable S1", "supplement"),
        ("a.txt", "Reviewer #1\nThe paper is good.", "review"), ("a.txt", "Response to Reviewers\n\nReviewer 1: x", "response"),
        ("a.txt", "Dear Editor,\nplease find", "letter"), ("notes.txt", "Run 3 had an F1 of 0.8.", "text"), ("notes.md", "# Title\n\nAbstract: x", "text"),
        ("literature_review.md", "Smith 2020", "text"), ("preview.txt", "x", "text"), ("supply.txt", "x", "text"), ("supp_notes.txt", "x", "supplement"),
        ("results.csv", "a,b", "other")):
    assert filekind.of(rel, text) == kind, (rel, filekind.of(rel, text), kind, text)

# ---- the reported problem: a paper, its supplement and review_supplementary.txt ----
PAPER = tex("Gated Fusion of Notes", ABSTRACT + "\\section{Introduction}\nText.")
SUPP = tex("", "\\section*{Supplementary Material}\nMore tables.\nTODO\n")
NOTES = "Table S2 has no caption.\nThe text repeats Section 3.\n"
root = config.RUNS_DIR = tempfile.mkdtemp()
client = TestClient(server.app)
count = 0


def project(main=None, **files):
    global count
    count += 1
    pid = f"20260101-000000-{count:08x}"
    run = os.path.join(root, pid)
    os.makedirs(os.path.join(run, "paper"))
    for rel, text in files.items():
        with open(os.path.join(run, "paper", rel.replace("_tex", ".tex").replace("_txt", ".txt")), "w", encoding="utf-8") as f:
            f.write(text)
    if main:
        workspace.load_state(run, main)
    return pid, run


def kinds_of(d):
    return {p["kind"] for p in d["issues"]}


# a new project takes the paper as its main file, whatever the names are and also next to a main.tex that isn't the paper
for name, other in (("wacv_paper", "supplementary"), ("zz", "aa_supplementary"), ("manuscript", "main")):
    pid, run = project(**{f"{name}_tex": PAPER, f"{other}_tex": SUPP.replace("\\section*", "\\maketitle\n\\section*"), "review_supplementary_txt": NOTES})
    d = workspace.list_issues(run)
    assert d["main"] == f"{name}.tex" and d["kind"] == "paper" and d["issues"] == [], (name, d["main"], d["issues"])
    assert d["files"]["review_supplementary.txt"] == {"kind": "review", "used": False, "label": "a review"}, d["files"]
data = io.BytesIO()
with zipfile.ZipFile(data, "w") as z:
    z.writestr("p/a_supplementary.tex", SUPP.replace("\\section*", "\\maketitle\\section*"))
    z.writestr("p/z.tex", PAPER)
assert ingest.unpack_project([("p.zip", data.getvalue())], tempfile.mkdtemp()) == "z.tex"
# a kit whose documentation is a document too: still last
assert ingest._main_candidates({"guide.tex": PAPER.encode(), "supp.tex": SUPP.encode(), "sample.tex": PAPER.encode()}) == ["sample.tex", "supp.tex", "guide.tex"]

# a project that already has the supplement as its main file: no false issues, what is wrong with it stays, and the paper is offered
pid, run = project("supplementary.tex", manuscript_tex=PAPER, supplementary_tex=SUPP, review_supplementary_txt=NOTES)
d = client.get(f"/api/projects/{pid}/issues").json()
assert (d["main"], d["kind"], d["papers"], kinds_of(d)) == ("supplementary.tex", "supplement", ["manuscript.tex"], {"unfinished"}), d
assert d["gaps"] is None and d["rules"] == 0
assert workspace.load_state(run)["main"] == "supplementary.tex"                                  # the author's choice stays
assert client.post(f"/api/projects/{pid}/main", json={"path": "manuscript.tex"}).status_code == 200
d = client.get(f"/api/projects/{pid}/issues").json()
assert d["kind"] == "paper" and d["issues"] == [] and d["files"]["supplementary.tex"]["kind"] == "supplement"

# a paper without its title and abstract is told so, as before, also when both stand in other files or under a heading
pid, run = project(main_tex=tex())
assert kinds_of(workspace.list_issues(run)) == {"title", "abstract"}
pid, run = project(main_tex=tex("", "\\input{front}\n\\section{Introduction}\nText.\n\\input{supplementary}"), front_tex="\\title{Fusion}\n" + ABSTRACT,
                   supplementary_tex="\\section{More}\nTODO\n")
d = workspace.list_issues(run)
assert kinds_of(d) == {"unfinished"} and d["files"]["supplementary.tex"]["used"] and d["issues"][0]["file"] == "supplementary.tex", d
pid, run = project(main_tex=tex("Fusion", "\\section*{Abstract}\nWe study fusion.\n\\section{Introduction}\nText."))
assert workspace.list_issues(run)["issues"] == []
pid, run = project(main_tex=tex("Fusion", "\\section*{Abstract}\n\n\\section{Introduction}\nText."))
assert kinds_of(workspace.list_issues(run)) == {"abstract"}

# a venue's rules are the paper's: the Nature sections aren't asked of a supplement
nature = "\\documentclass[sn-nature]{sn-jnl}\n\\begin{document}\nTITLE\\section{Introduction}\nText.\n\\end{document}\n"
rules = venues.BUILTIN["nature"]
assert "section" in {p["kind"] for p in wi.of_source({"main.tex": nature.replace("TITLE", "")}, "main.tex", rules)}
assert wi.of_source({"main.tex": nature.replace("TITLE", "\\title{Supplementary Information}")}, "main.tex", rules) == []

# ---- a text file can't become the main file ----
pid, run = project(main_tex=PAPER, review_supplementary_txt=NOTES)
assert client.post(f"/api/projects/{pid}/main", json={"path": "review_supplementary.txt"}).status_code == 400
try:
    workspace.rename_file(run, "main.tex", "paper.txt")
    raise AssertionError("the main file was renamed to .txt")
except workspace.WorkspaceError as e:
    assert ".tex" in str(e)
files, moves, _, notes, _ = plan_file_ops([("move", "main.tex", "paper.txt")], {"main.tex": PAPER}, {"main.tex"}, "main.tex")
assert "main.tex" in files and not moves and "must end in .tex" in notes[0], notes
workspace.rename_file(run, "main.tex", "fusion.tex")
assert workspace.load_state(run)["main"] == "fusion.tex"
state = workspace.load_state(run)      # 2.1.0 could leave a project like this: the paper is found again
workspace.save_state(run, {**state, "main": "review_supplementary.txt"})
assert workspace.load_state(run)["main"] == "fusion.tex" and workspace.list_issues(run)["issues"] == []

# ---- the chat and its tools know what the files are ----
pid, run = project(main_tex=PAPER, supplementary_tex=SUPP, review_supplementary_txt=NOTES, notes_txt="Run 3.", data_tex="\\section{Data}")
state, files = workspace.load_state(run), wi._snapshot(run)
seen, _ = _context(run, state, files, "review_supplementary.txt", message="check this file for errors")
assert "=== FILE: main.tex (MAIN FILE, compiled) ===" in seen and "=== FILE: supplementary.tex (looks like a supplement, not the paper) ===" in seen
assert "=== FILE: review_supplementary.txt (open in the editor, looks like a review, not the paper) ===" in seen, seen
assert re.search(r"review_supplementary\.txt  \(\w+, looks like a review, ", seen), seen
assert "=== FILE: notes.txt ===" in seen and "=== FILE: notes.txt (open in the editor, not part of the paper) ===" in _context(run, state, files, "notes.txt")[0]
seen, _ = _context(run, {**state, "main": "supplementary.tex"}, files, None)
assert "=== FILE: supplementary.tex (MAIN FILE, compiled, looks like a supplement, not the paper) ===" in seen
for prompt in (EDITOR_SYSTEM_PROMPT, agent.AGENT_SYSTEM_PROMPT):
    assert "Not every file is the paper" in prompt
listed = agent.Workspace(run, state, files, None, llm.Job("x", run)).t_list_files({})
assert "supplementary.tex" in listed and "characters, looks like a supplement" in listed and "main.tex  (MAIN FILE)" in listed, listed

# ---- so does the model that checks the writing ----
asked = []


def fake_chat(self, model, system, user, **_kw):
    asked.append(user)
    return json.dumps({"venue": "J", "rules": []} if system == venues.READ_SYSTEM else {"issues": []})


llm.LLM.chat = fake_chat
for main, head in (("main.tex", "--- PAPER ---"), ("supplementary.tex", "--- THIS IS A SUPPLEMENT, NOT THE PAPER ---")):
    workspace.set_main(run, main)
    workspace.set_guidelines(run, "Write in the active voice. The abstract has at most 150 words.")
    wi.review(run, "test/model", "k")
    assert head in asked[-1], asked[-1]

# ---- the command line says which file it checked ----
out, sys.stdout = sys.stdout, io.StringIO()
try:
    cli.resolve = lambda _p: run
    code = cli.main(["check", "x", "--no-compile"])
    said = sys.stdout.getvalue()
finally:
    sys.stdout = out
assert "Checked: supplementary.tex" in said and "looks like a supplement, not the paper" in said and "--main main.tex" in said, (code, said)

print("ALL FILE KIND TESTS PASSED")
