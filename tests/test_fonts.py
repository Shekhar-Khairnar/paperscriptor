"""Fonts in the PDF: Tectonic gets Times from paperscriptor/fonts, and a font LaTeX replaced is reported. Offline,
no LaTeX engine.
Run: python tests/test_fonts.py"""
import contextlib
import io
import os
import re
import subprocess
import sys
import tempfile
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from paperscriptor import cli, latex, pipeline, workspace  # noqa: E402
from paperscriptor.workspace import build as wbuild  # noqa: E402

LOG = ""  # what the fake engine writes to main.log
calls = []


def fake_run(cmd, cwd=None, env=None, **_kw):
    calls.append((cmd, env))
    with open(os.path.join(cwd, "main.pdf"), "wb") as f:
        f.write(b"%PDF-1.4 fake")
    with open(os.path.join(cwd, "main.log"), "w", encoding="utf-8") as f:
        f.write(LOG)
    return subprocess.CompletedProcess(cmd, 0, "", "")


def compile_with(engine, **kw):
    calls.clear()
    folder = tempfile.mkdtemp()
    with open(os.path.join(folder, "main.tex"), "w", encoding="utf-8") as f:
        f.write("\\documentclass{article}\n\\begin{document}x\\end{document}\n")
    latex.engine = lambda: engine
    return latex.compile_project(folder, "main.tex", **kw)


latex.subprocess.run = fake_run

# ---- Tectonic looks in the app's font folder, after the folders of the project ----
assert compile_with("tectonic", search_dirs=["holder"])["ok"]
paths = [a for a in calls[0][0] if a.startswith("search-path=")]
assert paths == ["search-path=holder", f"search-path={latex.FONTS_DIR}"], paths
# pdflatex has Times of its own and doesn't get the folder
compile_with("pdflatex", search_dirs=["holder"])
assert calls and all(latex.FONTS_DIR not in " ".join(cmd) + env["TEXINPUTS"] for cmd, env in calls), calls

# ---- the definitions: every style exists, every font file is there, with its licence ----
with open(os.path.join(latex.FONTS_DIR, "tuptm.fd"), encoding="utf-8") as fh:
    fd = fh.read()
shapes = {(m[0], m[1]): m[2] for m in re.findall(r"\\DeclareFontShape\{TU\}\{ptm\}\{(\w+)\}\{(\w+)\}\{<->(.+)\}\{\}", fd)}
assert set(shapes) == {(s, f) for s in ("m", "b") for f in ("n", "it", "sc", "sl")} | \
    {("bx", f) for f in ("n", "it", "sc", "sl")}, sorted(shapes)
for (series, form), target in shapes.items():
    alias = re.match(r"ssub\*ptm/(\w+)/(\w+)$", target)
    if alias:  # an alias keeps the weight and points at a real font
        assert (alias[1] == "m") == (series == "m") and "[" in shapes[(alias[1], alias[2])], (series, form, target)
        continue
    name = re.match(r'"\[(texgyretermes-(\w+)\.otf)\]', target)
    assert name and os.path.getsize(os.path.join(latex.FONTS_DIR, name[1])) > 100_000, target
    assert ("bold" in name[2]) == (series != "m") and ("italic" in name[2]) == (form == "it"), (series, form, target)
    assert ("+smcp" in target) == (form == "sc"), target
assert os.path.exists(os.path.join(latex.FONTS_DIR, "GUST-FONT-LICENSE.txt"))

# ---- replaced fonts: read from the log, in plain words ----
SWAPS = r"""
LaTeX Font Warning: Font shape `TU/ptm/m/n' undefined
(Font)              using `TU/lmr/m/n' instead on input line 23.

LaTeX Font Warning: Font shape `TU/ptm/b/n' undefined
(Font)              using `TU/ptm/m/n' instead on input line 25.

LaTeX Font Warning: Font shape `TU/ptm/bx/n' undefined
(Font)              using `TU/ptm/m/n' instead on input line 26.
"""
HARMLESS = r"""
LaTeX Font Warning: Font shape `OMS/ptm/m/n' undefined
(Font)              using `OMS/cmsy/m/n' instead on input line 40.

LaTeX Font Warning: Font shape `OT1/cmr/m/n' in size <5.5> not available
(Font)              size <5> substituted on input line 9.
LaTeX Font Info:    Font shape `T1/ptm/bx/n' in size <10> not available
(Font)              Font shape `T1/ptm/b/n' tried instead on input line 9.
"""
# the replacement of bold is missing too: name the font that is really used, once
WANT = [{"font": "Times regular", "used": "Latin Modern regular"}, {"font": "Times bold", "used": "Latin Modern regular"}]
assert latex.font_swaps(SWAPS + HARMLESS) == WANT, latex.font_swaps(SWAPS + HARMLESS)
assert latex.font_swaps(SWAPS.replace("\n", "\r\n")) == WANT
assert latex.font_swaps(HARMLESS) == [] == latex.font_swaps("")
assert latex.font_swaps("Font shape `T1/cmr/bx/sc' undefined\n(Font)  using `T1/cmr/bx/n' instead") == \
    [{"font": "Computer Modern bold small caps", "used": "Computer Modern bold"}]
long = "LaTeX Font Warning: Font shape `TU/AVeryLongFontFamilyNameOfAJournal(0)/b/it' undefined"
wrapped = long[:79] + "\n" + long[79:] + "\n(Font)              using `TU/lmr/m/n' instead on input line 3."
assert latex.font_swaps(wrapped)[0]["font"] == "AVeryLongFontFamilyNameOfAJournal(0) bold italic", latex.font_swaps(wrapped)
loop = "Font shape `T1/a/b/n' undefined\n(Font) using `T1/a/m/n' instead\nFont shape `T1/a/m/n' undefined\n(Font) using `T1/a/b/n' instead"
assert isinstance(latex.font_swaps(loop), list)   # no endless loop

# ---- it reaches every place that shows a build: the result, the editor's record, the command line, the run log ----
LOG = SWAPS
res = compile_with("tectonic")
assert res["ok"] and res["fonts"] == WANT, res   # a warning, not an error
run = tempfile.mkdtemp()
os.makedirs(os.path.join(run, "paper"))
with open(os.path.join(run, "paper", "main.tex"), "w", encoding="utf-8") as fh:
    fh.write("\\documentclass{article}\n\\begin{document}x\\end{document}\n")
workspace.load_state(run, "main.tex")
summary = wbuild.compile_run(run)
assert summary["compile"]["fonts"] == WANT and summary["compile"]["ok"], summary["compile"]
assert wbuild.compile_staged(run, "main.tex", {})["fonts"] == WANT
out = io.StringIO()
with contextlib.redirect_stdout(out):
    cli.print_compile({**summary, "run_dir": run})
assert "missing font: Times bold, replaced by Latin Modern regular" in out.getvalue(), out.getvalue()
logs: list[str] = []
assert pipeline.compile_pdf(os.path.join(run, "paper"), types.SimpleNamespace(log=logs.append))
assert any("Missing fonts were replaced" in line and "Times bold by Latin Modern regular" in line for line in logs), logs
# a clean build says nothing
LOG = HARMLESS
assert wbuild.compile_run(run)["compile"]["fonts"] == []

print("ALL FONT TESTS PASSED")
