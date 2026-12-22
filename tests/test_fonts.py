"""Fonts in the PDF: Tectonic gets Times from paperscriptor/fonts. Offline, no LaTeX engine.
Run: python tests/test_fonts.py"""
import os
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from paperscriptor import latex  # noqa: E402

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

print("ALL FONT TESTS PASSED")
