"""What went wrong and whose fault it is (diagnosis.py), and the fixes that need no model (fit.py), from the LaTeX log
to the editor, the command line and a written paper. Offline: a fake engine writes the log a real one would.
Real PDFs are measured in tests/strict_latex.py. Run: python tests/test_diagnosis.py"""
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fastapi.testclient import TestClient  # noqa: E402

from paperscriptor import cli, config, diagnosis, fit, latex, pipeline, server, workspace  # noqa: E402
from paperscriptor.workspace import build as wbuild  # noqa: E402

CVPR = "\\documentclass[10pt,twocolumn]{article}\n"
FIGURE = "\\begin{figure}[t]\n\\centering\n\\includegraphics[width=12cm]{figures/a.png}\n\\caption{A.}\n\\label{fig:a}\n\\end{figure}\n"
TABLE = ("\\begin{table}[h]\n\\caption{B.}\n\\label{tab:b}\n\\begin{tabular}{lll}\nWIDE & 1 & 2 \\\\\n\\end{tabular}\n"
         "\\end{table}\n")


def paper(body: str) -> str:
    return CVPR + "\\begin{document}\n" + body + "\\end{document}\n"


def of(log: str, tex: str = paper("Text.\n"), errors=(), files=(), **res) -> list[dict]:
    """The problems of a made-up LaTeX run."""
    folder = tempfile.mkdtemp()
    for rel, text in (("main.tex", tex), *files):
        path = os.path.join(folder, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    base = {"status": "ok", "pdf": "x.pdf", "engine": "pdflatex", "errors": list(errors), "message": "", "fonts": []}
    return diagnosis.of_compile({**base, **res}, log, folder, "main.tex")


def err(message: str, line: int | None = 3, file: str | None = "main.tex") -> dict:
    return {"file": file, "line": line, "message": message}


# ---- too wide and too tall: which figure, by how much, in which file ----
tex = paper(FIGURE + TABLE)
at = tex.split("\n").index("\\begin{figure}[t]") + 1
p, = of(f"(./main.tex\nOverfull \\hbox (104.29712pt too wide) in paragraph at lines {at + 2}--{at + 2}\n []\n\n)", tex)
assert (p["cause"], p["kind"], p["file"], p["line"], p["auto"]) == ("paper", "wide", "main.tex", at, True), p
assert "\"fig:a\"" in p["what"] and "37 mm too wide" in p["what"], p
p, = of(f"(./main.tex\nLaTeX Warning: Float too large for page by 119.44975pt on input line {at + 5}.\n)", tex)
assert p["kind"] == "tall" and "42 mm too tall" in p["what"] and p["auto"], p
assert of("(./main.tex\nOverfull \\hbox (3.2pt too wide) in paragraph at lines 3--3\n []\n\n)", tex) == []   # can't be seen
# one report for a figure, with its largest overhang; the line stands in the file that LaTeX was reading
part = "Intro.\n\n" + FIGURE
log = ("(./main.tex (./sections/method.tex\nOverfull \\hbox (20.0pt too wide) in paragraph at lines 5--5\n []\n\n"
       "Overfull \\hbox (60.0pt too wide) in paragraph at lines 5--5\n [] (unbalanced \n\n) [1]\n"
       "Overfull \\hbox (30.0pt too wide) in paragraph at lines 3--3\n []\n\n)")
two = of(log, paper("Text.\n\\input{sections/method}\n"), files=[("sections/method.tex", part)])
assert [(q["file"], q["line"], q["by"]) for q in two] == [("sections/method.tex", 3, 60.0), ("main.tex", 3, 30.0)], two
# LaTeX breaks its log after 79 characters
line = f"Overfull \\hbox (104.29712pt too wide) in paragraph at lines {at + 2}--{at + 2} and more words"
assert len(of("(./main.tex\n" + line[:79] + "\n" + line[79:] + "\n []\n\n)", tex)) == 1
# an equation and a very wide table are for the author
eq = paper("\\begin{equation}\nx\n\\end{equation}\n")
assert not of("(./main.tex\nOverfull \\hbox (54.5pt too wide) detected at line 5\n)", eq)[0]["auto"]
assert not of("(./main.tex\nOverfull \\hbox (400.0pt too wide) in paragraph at lines 6--6\n []\n\n)", paper(TABLE))[0]["auto"]

# ---- whose fault: this computer or the paper ----
p, = of("", errors=[err("LaTeX Error: File `siunitx.sty' not found.")])
assert p["cause"] == "setup" and "siunitx.sty" in p["what"] and "MiKTeX Console" in p["fix"], p
assert "online" in of("", errors=[err("LaTeX Error: File `siunitx.sty' not found.")], engine="tectonic")[0]["fix"]
p, = of("", fonts=[{"font": "Times bold", "used": "Latin Modern regular"}, {"font": "Times italic", "used": "Latin Modern regular"}])
assert p["cause"] == "setup" and "Times bold, Times italic" in p["what"], p
assert diagnosis.verdict([p]) == "The cause is this computer's setup, not the AI model or your paper."
assert diagnosis.verdict([]) == "" == diagnosis.verdict([{"cause": "paper"}])
assert "Part of this" in diagnosis.verdict([p, {"cause": "paper"}])
assert [q["cause"] for q in of("", status="no_engine", pdf=None)] == ["setup"]
assert [q["cause"] for q in of("", status="timeout", pdf=None)] == ["setup"]
assert "format file" in of("", status="no_pdf", pdf=None, message="I can't find the format file")[0]["what"]
p, = of("LaTeX Warning: Reference `fig:x' on page 2 undefined on input line 4.\n", paper("See \\ref{fig:x}.\n"))
assert (p["kind"], p["line"]) == ("reference", 3) and "fig:x" in p["what"], p
p, = of("Package natbib Warning: Citation `nobody2020' on page 2 undefined on input line 4.\n", paper("By \\citep[p. 3]{a,nobody2020}.\n"))
assert (p["kind"], p["line"]) == ("citation", 3), p
p, = of("Missing character: There is no \u202c (U+202C) in font x!\n", paper("Text\u202c.\n"))
assert (p["kind"], p["line"], p["auto"]) == ("character", 3, True), p
assert of("Missing character: There is no \u02d8 in font x!\n") == []      # not in the paper: a package's own test

# ---- one mistake is one problem ----
p, = of("", paper("\\begin{box9}\nx\n\\end{box9}\n"), [
    err("LaTeX Error: Environment box9 undefined."), err("LaTeX Error: \\begin{document} ended by \\end{box9}.", 5)])
assert p["kind"] == "command" and "box9" in p["what"], p
p, = of("", paper(FIGURE), [err("pdfTeX error: pdflatex (file ./figures/a.png): libpng: internal error", None, None)],
        [("figures/a.png", "broken")])
assert "figures/a.png can't be read" in p["what"] and p["line"] == 5, p
p, = of("", paper(FIGURE), [err("Unable to load picture or PDF file 'figures/a.png'.", 5, None), err("Package graphics Error: Division by 0.", 5, None),
                                err("Unable to load picture or PDF file 'figures/a.png'.", None, None)])
assert "figures/a.png is missing" in p["what"] and p["file"] == "main.tex", p
twice = paper("\\begin{figure}\n\\caption{\\caption{Mean \\textbf{F1} \\} here.}}\n\\end{figure}\n")
p, = of("", twice, [err("Argument of \\caption@ydblarg has an extra }.", 4), err("Missing number, treated as zero.", 4)])
assert p["kind"] == "caption" and p["auto"], p
assert latex._errors("!pdfTeX error: pdflatex (file ./figures/a.png): libpng: internal error\n", "")[0]["message"].startswith("pdfTeX error")

# ---- failed model calls ----
for message, cause in (("Ollama isn't running at http://127.0.0.1:11434. Start the Ollama app", "setup"),
                       ("OpenRouter rejected the API key (401). Check the key.", "setup"),
                       ("Your OpenRouter API key has expired (401). Make a new one at openrouter.ai/settings/keys.", "setup"),
                       ("OpenRouter says the account is out of credits (402).", "setup"),
                       ("the model used its whole output allowance thinking and gave no answer (twice)", "model"),
                       ("The local model 'x' failed: empty response from model", "model"),
                       ("outline: the model did not return a complete LaTeX document.", "model"),
                       ("OpenRouter call failed after retries: HTTP 503: overloaded", "service")):
    assert (diagnosis.of_failure(message) or {}).get("cause") == cause, message
    assert message in diagnosis.explained(message) and "Cause: " in diagnosis.explained(message)
assert diagnosis.explained("Something else") == "Something else"

# ---- the fixes ----
two = CVPR + "\\begin{document}\n"
for text, wanted in (("\\documentclass[10pt,twocolumn,letterpaper]{article}", True), ("\\documentclass[sigconf]{acmart}", True),
                     ("\\documentclass[conference]{IEEEtran}", True), ("\\documentclass[onecolumn]{IEEEtran}", False),
                     ("\\documentclass{article}\n\\usepackage{cvpr}", True), ("\\documentclass{article}\n\\usepackage[review]{cvpr}", True),
                     ("\\documentclass{article}\n\\usepackage{iclr2025_conference}", False),
                     ("\\documentclass{article} % twocolumn", False)):
    assert fit.two_columns(text) is wanted, text


def fixed(block: str, kind: str = "wide", by: float = 60.0, head: str = two, name: str = "main.tex") -> str:
    text = head + block
    line = head.count("\n") + 1
    new, _ = fit.apply({name: text}, [diagnosis.problem("paper", kind, "", "", name, line, True, by=by, place=[name, line, line])],
                       "main.tex", tempfile.mkdtemp())
    return new.get(name, text)[len(head):]


assert "[width=\\linewidth]{figures/a.png}" in fixed(FIGURE) and "figure*" not in fixed(FIGURE)
trimmed = FIGURE.replace("[width=12cm]", "[scale=0.9,trim={1cm 2cm 3cm 4cm},clip]")
assert "[width=\\linewidth,trim={1cm 2cm 3cm 4cm},clip]" in fixed(trimmed), fixed(trimmed)
assert "height=0.8\\textheight,keepaspectratio" in fixed(FIGURE, "tall")
pair = FIGURE.replace("\\includegraphics[width=12cm]{figures/a.png}", "\\includegraphics[width=8cm]{a}\n\\includegraphics[width=8cm]{b}")
assert fixed(pair).startswith("\\begin{figure*}[t]") and fixed(pair).rstrip().endswith("\\end{figure*}")
one = "\\documentclass{article}\n\\begin{document}\n"
assert fixed(pair, head=one).count("width=0.48\\linewidth") == 2
# [h] alone has no meaning for table*: LaTeX would put it at the end of the paper
assert fixed(TABLE).startswith("\\begin{table*}[t]") and fixed(TABLE.replace("[h]", "[htbp]")).startswith("\\begin{table*}[htbp]")
assert "\\resizebox{\\linewidth}{!}{%\n\\begin{tabular}{lll}" in fixed(TABLE, by=20) and "\\end{tabular}}" in fixed(TABLE, by=20)
assert "\\resizebox" in fixed(TABLE, head=one) and "table*" not in fixed(TABLE, head=one)
again = fixed(TABLE, by=20)
assert fixed(again, by=20) == again                          # not twice
word = "See \\texttt{runs/fusion\\_v2/seed42/model-best.safetensors} now.\n"
assert "runs/\\allowbreak fusion\\_\\allowbreak v2/" in fixed(word), fixed(word)
assert fixed("See \\texttt{short} now.\n") == "See \\texttt{short} now.\n"
assert fit._one_caption(twice) == twice.replace("\\caption{\\caption{Mean \\textbf{F1} \\} here.}}", "\\caption{Mean \\textbf{F1} \\} here.}")
# numbers and words never change
plain = lambda s: re.findall(r"WIDE|\d+", re.sub(r"\\(?:resizebox|includegraphics).*", "", s))  # noqa: E731
assert plain(fixed(TABLE)) == plain(TABLE) == plain(fixed(TABLE, by=20))

# ---- a fix is kept only when the PDF gets better ----
ok = {"pdf": True, "errors": [], "problems": []}
wide = {**ok, "problems": [{"kind": "wide", "by": 60.0, "auto": True}]}
assert fit.improves(wide, ok) and not fit.improves(ok, ok) and not fit.improves(ok, wide)
assert not fit.improves(wide, {**ok, "errors": [1]}) and not fit.improves(wide, {**ok, "pdf": None})
assert fit.improves({**wide, "errors": [1], "problems": []}, wide)     # it builds without the error: more can be seen


# ---- in the app: a fake engine that measures tables and figures ----
def fake_run(cmd, cwd=None, env=None, **_kw):
    if cmd[0] == "pdflatex":
        with open(os.path.join(cwd, "main.tex"), encoding="utf-8") as f:
            text = f.read()
        log = "(./main.tex\n"
        for i, row in enumerate(text.split("\n"), 1):
            env_ = diagnosis.environment(text, i)
            block = "\n".join(text.split("\n")[env_[1] - 1:env_[2]])
            if ("WIDE" in row and env_[0] == "table" and "resizebox" not in block) or "width=12cm" in row:
                log += f"Overfull \\hbox (60.0pt too wide) in paragraph at lines {i}--{i}\n []\n\n"
        with open(os.path.join(cwd, "main.log"), "w", encoding="utf-8") as f:
            f.write(log + ")\n")
        with open(os.path.join(cwd, "main.pdf"), "wb") as f:
            f.write(b"%PDF-1.4 fake")
    return subprocess.CompletedProcess(cmd, 0, "", "")


latex.subprocess = types.SimpleNamespace(run=fake_run, TimeoutExpired=subprocess.TimeoutExpired)
latex.engine = lambda: "pdflatex"
config.RUNS_DIR = server.RUNS_DIR = tempfile.mkdtemp()
pid = "20260101-000000-abcdef12"
run = os.path.join(config.RUNS_DIR, pid)
os.makedirs(os.path.join(run, "paper", "figures"))
with open(os.path.join(run, "paper", "figures", "a.png"), "wb") as fh:
    fh.write(wbuild._png(40, 20))
main_path = os.path.join(run, "paper", "main.tex")
with open(main_path, "w", encoding="utf-8", newline="") as fh:
    fh.write(paper(FIGURE + TABLE))
workspace.load_state(run, "main.tex")
client = TestClient(server.app)
d = client.post(f"/api/projects/{pid}/compile").json()
assert [q["kind"] for q in d["compile"]["problems"]] == ["wide", "wide"] and d["compile"]["ok"], d["compile"]
before = open(main_path, encoding="utf-8").read()
assert before == paper(FIGURE + TABLE)                     # compiling never changes the paper
r = client.post(f"/api/projects/{pid}/fix")
d = r.json()
assert r.status_code == 200 and len(d["fixed"]) == 2 and d["compile"]["problems"] == [], d
assert d["version"] == 2 and "tab:b" in d["versions"][-1]["note"] and "fig:a" in d["messages"][-1]["text"], d["versions"]
after = open(main_path, encoding="utf-8").read()
assert "\\begin{table*}" in after and "width=\\linewidth" in after
r = client.post(f"/api/projects/{pid}/fix")                # nothing left: says so, writes nothing
assert r.status_code == 409 and workspace.load_state(run)["version"] == 2
workspace.restore(run, 1)
assert open(main_path, encoding="utf-8").read() == before

# the paper changed while the fixes were tried: the author's text stays
real = fit.settle


def slow(*args):
    out = real(*args)
    with open(main_path, "a", encoding="utf-8") as f:
        f.write("% mine\n")
    return out


fit.settle = slow
assert client.post(f"/api/projects/{pid}/fix").status_code == 409
assert open(main_path, encoding="utf-8").read() == before + "% mine\n"
fit.settle = real

# the command line
out = io.StringIO()
with contextlib.redirect_stdout(out):
    assert cli.main(["compile", pid]) == 0 and cli.main(["fix", pid]) == 0
assert "[Paper] main.tex, line" in out.getvalue() and f"paperscriptor fix {pid}" in out.getvalue(), out.getvalue()
assert "fixed: figure fig:a" in out.getvalue(), out.getvalue()

# a written paper arrives with its figures and tables in place, and the editor lists the change
run2 = tempfile.mkdtemp()
os.makedirs(os.path.join(run2, "paper", "figures"))
for name in ("main.tex", "template.tex"):
    with open(os.path.join(run2, "paper", name), "w", encoding="utf-8") as fh:
        fh.write(before)
with open(os.path.join(run2, "auto_edits.json"), "w", encoding="utf-8") as fh:
    json.dump({"before": before, "issues": []}, fh)
logs: list[str] = []
assert pipeline.compile_pdf(os.path.join(run2, "paper"), types.SimpleNamespace(log=logs.append))
written = open(os.path.join(run2, "paper", "main.tex"), encoding="utf-8").read()
assert "\\begin{table*}" in written and any("Layout:" in line for line in logs) and not any("[Paper]" in line for line in logs), logs
assert not os.path.exists(os.path.join(run2, "build", "fit"))
note = next(m for m in workspace.load_state(run2, "main.tex")["messages"] if m.get("auto"))
assert "layout check" in note["text"] and all("layout" in c["why"] for c in note["changes"]), note

print("ALL DIAGNOSIS TESTS PASSED")
