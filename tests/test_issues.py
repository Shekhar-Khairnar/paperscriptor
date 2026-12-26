"""The Issues tab (workspace/issues.py): the venue's rules checked on the source and the PDF, the fixes, the review and
camera-ready versions, and rules a model reads from author guidelines. Offline: fake engine, fake model.
Run: python tests/test_issues.py"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fastapi.testclient import TestClient  # noqa: E402

from paperscriptor import config, latex, llm, pagecheck, pdfmeasure, server, venues, workspace  # noqa: E402
from paperscriptor.workspace import issues as wi  # noqa: E402


def read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


# ---- every built-in rule quotes the venue's own guidelines ----
for name, rules in venues.BUILTIN.items():
    text = venues._flat(read(os.path.join(config.TEMPLATES_DIR, name, "guidelines.md")))
    for r in rules:
        assert venues._flat(r["quote"]) in text, (name, r["check"])
        if r["check"] in venues.CHECKS and isinstance(r["value"], int) and not isinstance(r["value"], bool) and r["check"] != "abstract_paragraphs":
            assert venues._stated(r["value"], r["quote"]), (name, r["check"])

ICLR = ("\\documentclass{article}\n\\usepackage{iclr2025_conference,times}\n%EXTRA\n\\title{Fusion of Notes}\n\\author{A. Model}\n"
        "\\begin{document}\n\\maketitle\n\\begin{abstract}\nShort.\n\\end{abstract}\n\\section{Introduction}\nWe study fusion in Table~\\ref{tab:a} "
        "and Figure~\\ref{fig:a}.\nBODY\n"
        "\\begin{table}[t]\n\\caption{Results.}\n\\label{tab:a}\n\\centering\n\\begin{tabular}{ll}\nF1 & 0.8 \\\\\n\\end{tabular}\n\\end{table}\n"
        "\\begin{figure}[t]\n\\centering\n\\includegraphics{figures/a.png}\n\\caption{A plot.}\n\\label{fig:a}\n\\end{figure}\n"
        "\\bibliography{references}\n\\bibliographystyle{iclr2025_conference}\n\\end{document}\n")
CVPR = ("\\documentclass[10pt,twocolumn,letterpaper]{article}\n\\usepackage{cvpr}\n\\def\\paperID{12345678}\n\\def\\confYear{2025}\n"
        "\\title{Fusion of Notes}\n\\author{A. Model}\n\\begin{document}\n\\maketitle\n\\begin{abstract}\nShort.\n\\end{abstract}\n"
        "\\section{Introduction}\nText.\nBODY\n\\end{document}\n")
NATURE = ("\\documentclass[sn-nature]{sn-jnl}\n\\begin{document}\n\\title{Fusion of notes}\n\\author{A}\n\\abstract{Short.}\n\\maketitle\n"
          "\\section{Introduction}\nText.\n\\section{Results}\nText.\nBODY\n\\section{Discussion}\nText.\n\\section{Methods}\nText.\nMETHODS\n"
          "\\bmhead{Data availability}\nOpen.\n\\bmhead{Code availability}\nOpen.\n\\end{document}\n")


def found(venue: str, tex: str, **files) -> dict[str, dict]:
    """{kind: issue} for a paper."""
    template = read(os.path.join(config.TEMPLATES_DIR, venue, "template.tex"))
    out = wi.of_source({"main.tex": tex, **{k.replace("_tex", ".tex"): v for k, v in files.items()}}, "main.tex", venues.BUILTIN[venue], template)
    return {p["kind"]: p for p in out}


# ---- a paper that follows the rules has no issues ----
for venue, tex in (("iclr2025", ICLR), ("cvpr2025", CVPR), ("nature", NATURE)):
    assert found(venue, tex.replace("BODY", "").replace("METHODS", "")) == {}, (venue, found(venue, tex.replace("BODY", "")))

# ---- and each broken rule is named, with its line and sentence ----
table = "\\begin{table}\n\\begin{tabular}{l}x\\end{tabular}\n\\caption{B.}\\label{tab:b}\n\\end{table}\nSee \\ref{tab:b}."
for venue, tex, kind, line_has in (
        ("iclr2025", ICLR.replace("BODY", table), "caption_place", "\\begin{table}"),
        ("iclr2025", ICLR.replace("Short.", "One.\n\nTwo."), "abstract_paragraphs", "\\begin{abstract}"),
        ("iclr2025", ICLR.replace("{iclr2025_conference}\n\\end", "{plain}\n\\end"), "bibstyle", "\\bibliographystyle"),
        ("iclr2025", ICLR.replace("%EXTRA", "\\usepackage[margin=1in]{geometry}"), "layout", "geometry"),
        ("iclr2025", ICLR.replace("%EXTRA", "\\linespread{0.9}"), "layout", "\\linespread"),
        ("iclr2025", ICLR.replace("BODY", "A.\\vspace{-2mm} B."), "spacing", "\\vspace"),
        ("iclr2025", ICLR.replace("BODY", "\\section*{Acknowledgments}\nWe thank X."), "identity", "Acknowledgments"),
        ("iclr2025", ICLR.replace("BODY", "Code: \\url{https://github.com/ada/fusion}."), "identity", "github.com"),
        ("iclr2025", ICLR.replace("BODY", "In our previous work we did this."), "identity", "previous work"),
        ("iclr2025", ICLR.replace("BODY", "\\TODO{numbers}"), "unfinished", "\\TODO"),
        ("iclr2025", ICLR.replace("{Fusion of Notes}", "{My Title}"), "title", "\\title"),
        ("iclr2025", ICLR.replace("Figure~\\ref{fig:a}", "a figure"), "unused", "\\begin{figure}"),
        ("iclr2025", ICLR.replace("\\caption{A plot.}\n", ""), "caption", "\\begin{figure}"),
        ("cvpr2025", CVPR.replace("BODY", "\\[ x = 1 \\]"), "equations", "\\["),
        ("cvpr2025", CVPR.replace("{cvpr}", "[review]{cvpr}"), "paper_id", "\\paperID"),
        ("cvpr2025", CVPR.replace("A. Model", "Ambitious AI Researcher"), "authors", "Ambitious"),
        ("nature", NATURE.replace("Fusion of notes", "A very long title about the fusion of clinical notes and tables in hospitals of all sizes"),
         "title_characters", "\\title"),
        ("nature", NATURE.replace("{Short.}", "{" + "word " * 201 + "}"), "abstract_words", "\\abstract"),
        ("nature", NATURE.replace("BODY", "\\subsection{A subheading that is much longer than allowed}\nText."), "heading_characters", "\\subsection"),
        ("nature", NATURE.replace("\\bmhead{Code availability}\nOpen.\n", ""), "section", ""),
        ("nature", NATURE.replace("BODY", "\\section{Related Work}\nText."), "section", "Related Work"),
        ("nature", NATURE.replace("METHODS", table), "place", "\\begin{table}"),
        ("nature", NATURE.replace("BODY", "\\bibliographystyle{plain}"), "bibstyle", "\\bibliographystyle"),
        ("nature", NATURE.replace("BODY", "word " * 4301), "words", ""),
        ("nature", NATURE.replace("BODY", "Acknowledgements here."), "unfinished", "here.")):
    tex = tex.replace("BODY", "").replace("METHODS", "")
    p = found(venue, tex).get(kind)
    assert p, (venue, kind, found(venue, tex))
    assert p["fix"] and (p["rule"] or p["cause"] == "paper"), p
    assert not line_has or line_has in tex.split("\n")[p["line"] - 1], (kind, p, tex.split("\n")[(p["line"] or 1) - 1])
# the words stand in the file they come from
split = found("nature", NATURE.replace("BODY", "\\input{part}").replace("METHODS", ""), part_tex="One.\nTODO\n")
assert (split["unfinished"]["file"], split["unfinished"]["line"]) == ("part.tex", 2) and split["files"]["file"] == "main.tex", split
# comments don't count, and neither does a word that only looks alike
assert found("iclr2025", ICLR.replace("BODY", "% TODO \\vspace{-1mm} our previous work\nThe mastodon stands here. Our recent results hold.")) == {}
# the camera-ready version may thank people and link its code
final = venues.with_version(ICLR.replace("BODY", "Code: https://github.com/ada/fusion. In our previous work."), "final")
assert "identity" not in found("iclr2025", final)

# ---- review and camera-ready ----
for tex, start in ((ICLR, "review"), (CVPR, "final"), (CVPR.replace("{cvpr}", "[review]{cvpr}"), "review"),
                   ("\\documentclass{article}\n\\usepackage[final]{neurips_2025}\n\\begin{document}\n", "final"),
                   ("\\documentclass{article}\n\\usepackage{icml2025}\n\\begin{document}\n", "review")):
    assert venues.version_of(tex) == start, tex
    other = "final" if start == "review" else "review"
    switched = venues.with_version(tex, other)
    assert venues.version_of(switched) == other and venues.with_version(switched, start) == tex, switched
assert venues.version_of("\\documentclass{article}") == "" and venues.version_of(ICLR.replace("%EXTRA", "% \\iclrfinalcopy")) == "review"

# ---- the fixes ----
bad = ICLR.replace("BODY", table).replace("{iclr2025_conference}\n\\end", "{plain}\n\\end").replace("%EXTRA", "\\usepackage[margin=1in]{geometry}\n\\linespread{0.9}")
todo = wi.of_source({"main.tex": bad}, "main.tex", venues.BUILTIN["iclr2025"], "")
fixed, done = wi.repair({"main.tex": bad}, todo)
assert len(done) == 4 and wi.of_source(fixed, "main.tex", venues.BUILTIN["iclr2025"], "") == [], (done, fixed["main.tex"])
assert "\\begin{table}\n\\caption{B.}\\label{tab:b}\n\\begin{tabular}{l}x\\end{tabular}\n\\end{table}" in fixed["main.tex"], fixed["main.tex"]
below = wi._move_caption(ICLR, "tab:a", "below")
assert below.index("\\end{tabular}") < below.index("\\caption{Results.}") and wi._move_caption(below, "tab:a", "above").count("\\caption") == 2

# ---- the PDF: pages of main text ----
T = pdfmeasure.Text


def page(n, rows, size=9.96, font="NimbusRomNo9L-Regu"):
    return [T(n, x, x + 200, y, size, font, text) for x, y, text in rows]


text = [t for n in (1, 2, 3) for t in page(n, [(58.5, 100 + 12 * i, "body text") for i in range(40)] + [(319.5, 100 + 12 * i, "body text") for i in range(40)])]
two = [[0.8125, 4.0625], [4.4375, 7.6875]]
assert pagecheck.body_style(text) == ("Times", 10)
assert pagecheck.main_pages(text, [], two) is None
refs = page(4, [(58.5, 100 + 12 * i, "[1] a paper") for i in range(3)])
top = page(4, [(58.5, 80, "References")], 11.96, "NimbusRomNo9L-Medi")
assert pagecheck.main_pages(text + top + refs, [], two) == 3                                    # it starts page 4
later = page(4, [(319.5, 300, "References")], 11.96) + page(4, [(58.5, 100, "body text")])
assert pagecheck.main_pages(text + later + refs, [], two) == 4                                  # after text on page 4
assert pagecheck.main_pages(text + top + refs, [pdfmeasure.Picture(4, 58, 550, 20, 70)], two) == 4  # below a figure
ethics = page(3, [(319.5, 90, "Ethics Statement")], 11.96)
assert pagecheck.main_pages(text + ethics + top + refs, [], two, ("ethics statement",)) == 3
long = [T(2, 58.5, 330.0, 650.0, 9.96, "CMMI10", "x = y")]
assert [s[0] for s in pagecheck.sticking_out(text + long, two)] == [2] and pagecheck.sticking_out(text, two) == []
header = [T(n, 100.0, 500.0, 40.0, 8.0, "NimbusSanL-Bold", f"CONFIDENTIAL REVIEW COPY {n}") for n in (1, 2, 3)]
assert pagecheck.sticking_out(text + header, two) == []                                          # a running header

# ---- rules a model reads: kept only when the guidelines say so ----
GUIDE = ("Manuscripts have at most twelve pages. The abstract is limited to 150 words. Every paper needs a Data availability section. "
         "Reviewing is double-anonymous. Write in the active voice.")
answer = [{"check": "pages", "value": 12, "level": "must", "quote": "Manuscripts have at most twelve pages."},
          {"check": "abstract_words", "value": "150", "quote": "The abstract is limited to 150 words."},
          {"check": "sections", "value": ["Data availability", "Ethics"], "quote": "Every paper needs a Data availability section."},
          {"check": "anonymous", "value": True, "quote": "Reviewing is double-anonymous."},
          {"check": "references", "value": 40, "quote": "At most 40 references are allowed."},          # not in the guidelines
          {"check": "title_characters", "value": 90, "quote": "The abstract is limited to 150 words."},   # another number
          {"check": "font", "value": "Times", "quote": "Write in the active voice."}, {"check": "nonsense", "value": 1, "quote": GUIDE}, "x"]
kept = venues.checked_rules(answer, GUIDE)
assert [(r["check"], r["value"]) for r in kept] == [("pages", 12), ("abstract_words", 150), ("sections", ["Data availability"]), ("anonymous", True)], kept
assert venues.checked_rules(None, GUIDE) == []


# ---- in the app ----
def fake_run(cmd, cwd=None, env=None, **_kw):
    for ext, data in ((".log", b"(./main.tex)\n"), (".pdf", b"%PDF-1.4 fake")):
        with open(os.path.join(cwd, "main" + ext), "wb") as f:
            f.write(data)
    return subprocess.CompletedProcess(cmd, 0, "", "")


latex.subprocess = types.SimpleNamespace(run=fake_run, TimeoutExpired=subprocess.TimeoutExpired)
latex.engine = lambda: "pdflatex"
config.RUNS_DIR = tempfile.mkdtemp()
client = TestClient(server.app)


def project(pid: str, tex: str) -> str:
    run = os.path.join(config.RUNS_DIR, pid)
    os.makedirs(os.path.join(run, "paper", "figures"))
    with open(os.path.join(run, "paper", "main.tex"), "w", encoding="utf-8", newline="") as f:
        f.write(tex)
    shutil.copy(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "pipeline.png"), os.path.join(run, "paper", "figures", "a.png"))
    workspace.load_state(run, "main.tex")
    return run


pid = "20260101-000000-aaaaaaaa"
run = project(pid, bad.replace("Figure~\\ref{fig:a}", "a figure"))
d = client.get(f"/api/projects/{pid}/issues").json()
assert d["venue"] == "ICLR 2025" and d["version"] == "review" and not d["compiled"] and d["fixable"] == 4, d
assert [p["level"] for p in d["issues"]] == sorted((p["level"] for p in d["issues"]), key="must should".split().index)
one = next(p for p in d["issues"] if p["kind"] == "bibstyle")
assert "iclr2025_conference.bst" in one["rule"] and one["cause"] == "venue", one
r = client.post(f"/api/projects/{pid}/fix", json={"ids": [one["id"]]}).json()      # one Fix button
assert r["fixed"] == ["reference style set to iclr2025_conference"] and r["version"] == 2, r
r = client.post(f"/api/projects/{pid}/fix").json()                                  # all the rest at once
assert len(r["fixed"]) == 3 and r["version"] == 3, r["fixed"]
d = client.get(f"/api/projects/{pid}/issues").json()
assert [p["kind"] for p in d["issues"] if p["kind"] != "pdf"] == ["unused"] and d["fixable"] == 0 and d["compiled"], d["issues"]
assert client.post(f"/api/projects/{pid}/fix").status_code == 409
# the version switch: one version, and back
r = client.post(f"/api/projects/{pid}/paper-version", json={"version": "final"}).json()
assert r["version"] == 4 and "Camera-ready" in r["versions"][-1]["note"] and "\\iclrfinalcopy" in read(os.path.join(run, "paper", "main.tex"))
assert client.post(f"/api/projects/{pid}/paper-version", json={"version": "draft"}).status_code == 400
workspace.restore(run, 1)
assert read(os.path.join(run, "paper", "main.tex")) == bad.replace("Figure~\\ref{fig:a}", "a figure")

# another venue: its guidelines are pasted, a model reads them, and code checks the paper
pid = "20260101-000000-bbbbbbbb"
plain = ("\\documentclass{article}\n\\title{Fusion}\n\\author{Ada Lovelace}\n\\begin{document}\n\\begin{abstract}\n" + "word " * 151
         + "\n\\end{abstract}\n\\section{Introduction}\nIt was found that fusion helps.\n\\end{document}\n")
run = project(pid, plain)
d = client.get(f"/api/projects/{pid}/issues").json()
assert d["venue"] == "" and not d["guidelines"] and d["issues"] == [], d
asked = []


def fake_chat(self, model, system, user, **_kw):
    asked.append(system)
    self.job.cost += 0.01
    if system == venues.READ_SYSTEM:
        return json.dumps({"venue": "Journal of Fusion", "rules": answer})
    return json.dumps({"issues": [{"rule": "Write in the active voice.", "text": "It was found that", "why": "Passive voice.", "fix": "Write \"We found\"."},
                                  {"rule": "Never use colour.", "text": "Fusion", "why": "x", "fix": "y"},                 # not a rule
                                  {"rule": "Write in the active voice.", "text": "It is not there", "why": "x", "fix": "y"}]})  # not in the paper


llm.LLM.chat = fake_chat
body = {"model": "test/model", "api_key": "k"}
assert client.post(f"/api/projects/{pid}/issues/review", json=body).status_code == 409 and not asked      # no guidelines: no paid call
assert client.post(f"/api/projects/{pid}/guidelines", json={"text": GUIDE}).json()["guidelines"]
os.environ.pop("OPENROUTER_API_KEY", None)
assert client.post(f"/api/projects/{pid}/issues/review", json={"model": "test/model"}).status_code == 400 and not asked
d = client.post(f"/api/projects/{pid}/issues/review", json=body).json()
assert d["venue"] == "Journal of Fusion" and d["rules"] == 4 and d["cost"] == 0.02 and d["reviewed"], d
assert {p["kind"] for p in d["issues"]} == {"abstract_words", "section", "authors", "writing"}, d["issues"]
writing = next(p for p in d["issues"] if p["kind"] == "writing")
assert writing["line"] == 9 and writing["level"] == "should" and writing["rule"] == "Write in the active voice.", writing
assert workspace.load_state(run)["cost"] == 0.02
client.post(f"/api/projects/{pid}/issues/review", json=body)
assert asked.count(venues.READ_SYSTEM) == 1 and asked.count(venues.REVIEW_SYSTEM) == 2      # the rules are read once
workspace.save_file(run, "main.tex", plain.replace("It was found that fusion", "We found that fusion"))
assert "writing" not in {p["kind"] for p in workspace.list_issues(run)["issues"]}                # gone with the passage
d = client.post(f"/api/projects/{pid}/guidelines", json={"text": ""}).json()
assert not d["guidelines"] and d["issues"] == []

# the built-in guidelines also tell the app's own writer to use a made-up author: no rule of the venue, so a model never sees it
for name in ("cvpr2025", "iclr2025", "nature"):
    given = read(os.path.join(config.TEMPLATES_DIR, name, "guidelines.md"))
    seen = wi._OURS.sub("", given)
    assert re.search(r"Ambitious|placeholder author|will reside", given) and not re.search(r"Ambitious|placeholder author|author information placeholder|will reside", seen), name
    assert len(given) - len(seen) < 700 and "blind" in seen.lower() + "blind" * (name == "nature"), name

print("ALL ISSUES TESTS PASSED")
