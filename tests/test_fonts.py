"""Fonts in the PDF: Tectonic gets the fonts of common templates from paperscriptor/fonts, and a font LaTeX replaced is reported. Offline,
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
# pdflatex has these fonts of its own and doesn't get the folder
compile_with("pdflatex", search_dirs=["holder"])
assert calls and all(latex.FONTS_DIR not in " ".join(cmd) + env["TEXINPUTS"] for cmd, env in calls), calls

# ---- the definitions: every style of every family ends at a real font file with the right weight, slant and scale ----
files = os.listdir(latex.FONTS_DIR)
SHAPE = re.compile(r"\\DeclareFontShape\{TU\}\{([^}]+)\}\{(\w+)\}\{(\w+)\}\{<->(.+)\}\{\}")
FACE = re.compile(r"(.*)\\UnicodeFontFile\{([^}]+)\}\{([^}]*)\}$")
faces, heads = {}, {}
for fd in (f for f in files if f.endswith(".fd")):
    with open(os.path.join(latex.FONTS_DIR, fd), encoding="ascii") as fh:
        text = fh.read()
    family = re.search(r"\\DeclareFontFamily\{TU\}\{([^}]+)\}", text)
    assert family and fd == f"tu{family[1].lower()}.fd", fd   # LaTeX looks for the name in lower case first
    heads[family[1]] = text
    for name, series, form, target in SHAPE.findall(text):
        assert name == family[1] and (name, series, form) not in faces, (fd, series, form)
        faces[name, series, form] = target
    assert text.count("\\DeclareFontShape") == sum(k[0] == family[1] for k in faces), fd


def resolve(family, series, form, depth=0):
    """The font file an alias ends at: (scale, file, features)."""
    target = faces[family, series, form]
    link = re.match(r"ssub\*(.+)/(\w+)/(\w+)$", target)
    if link:
        assert depth < 5, target
        return ("", link[1], "") if link[1].startswith("lm") else resolve(*link.groups(), depth + 1)
    face = FACE.match(target)
    assert face, target
    return face.groups()


BOLD = re.compile(r"-Bold|-bold|75F|76F|77F")
ITALIC = re.compile(r"[Ii]talic|56F|76F")
used = set()
for (family, series, form) in faces:
    scale, name, features = resolve(family, series, form)
    if name.startswith("lm"):   # Latin Modern is part of LaTeX
        assert family in ("cmr", "cmss", "cmtt", "txtt", "pxtt"), family
        continue
    used.add(name)
    if name.startswith("texgyrechorus"):   # one style only
        continue
    assert bool(BOLD.search(name)) == (series in ("b", "bx", "bc")), (family, series, form, name)
    if form == "it" and family != "zi4":   # Inconsolata has no italic, in pdflatex either
        assert ITALIC.search(name) or "slant=" in features, (family, series, form, name)
    if form == "n":
        assert not ITALIC.search(name) and "slant" not in features and "smcp" not in features, (family, series, name)
    if form == "sc" and not family.startswith("PT") and family != "zi4":
        assert "+smcp" in features, (family, series, form)
for family in heads:   # what a paper uses most
    assert {(family, s, f) for s in ("m", "b", "bx") for f in ("n", "it", "sl")} <= set(faces), family
# every family the laptop's paper and the common templates ask for
assert {"ptm", "phv", "pcr", "ppl", "pplx", "pplj", "pnc", "pbk", "pag", "pzc", "bch", "put", "txr", "txss", "txtt", "pxr",
        "pxss", "pxtt", "zi4", "cmr", "cmss", "cmtt", "PTSans-TLF", "PTSansNarrow-TLF", "PTSerif-TLF", "PTMono-TLF",
        "qtm", "qhv", "qhvc", "qcr", "qpl", "qcs", "qbk", "qag", "qzc"} == set(heads), sorted(heads)
# the scaled options of the packages still work, code keeps its hyphens and quotes
for family, macro in (("phv", "Hv@scale"), ("PTSans-TLF", "PTSans@scale"), ("PTSansNarrow-TLF", "PTSansNarrow@scale"),
                      ("qhv", "qhv@scale"), ("qcr", "qcr@scale"), ("zi4", "zifour@scaled")):
    assert macro in heads[family] and resolve(family, "m", "n")[0].startswith("\\"), family
assert resolve("txss", "b", "n")[0] == "s*[0.95]"
for family in ("pcr", "qcr", "zi4", "PTMono-TLF"):
    assert "TeXLigatures" not in heads[family], family

# ---- the files: each one named exists, none is left over, each has its licence and is in NOTICE ----
shipped = {f for f in files if f.endswith((".otf", ".ttf"))}
assert used == shipped, used ^ shipped
for f in shipped:
    with open(os.path.join(latex.FONTS_DIR, f), "rb") as fb:
        data = fb.read()
    assert data[:4] in (b"OTTO", b"\0\1\0\0") and len(data) > 30_000, f
licences = {"texgyre": "GUST-FONT-LICENSE.txt", "PT": "PT_Free_Font_License_eng_1.3.txt", "XCharter": "README-XCharter.txt",
            "Erewhon": "OFL-Erewhon.txt", "Inconsolatazi4": "OFL-Inconsolata.txt"}
with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "NOTICE"), encoding="utf-8") as fh:
    notice = fh.read()
for f in shipped:
    licence = next((v for k, v in licences.items() if f.startswith(k)), "")
    assert licence in files and licence in notice, f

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
assert "[Your setup] This computer doesn't have Times regular, Times bold. LaTeX used Latin Modern regular" in out.getvalue(), \
    out.getvalue()
assert "not the AI model or your paper" in out.getvalue()   # the author blamed the model for this once
logs: list[str] = []
assert pipeline.compile_pdf(os.path.join(run, "paper"), types.SimpleNamespace(log=logs.append))
assert any("[Your setup]" in line and "Times bold. LaTeX used Latin Modern regular" in line for line in logs), logs
# a clean build says nothing
LOG = HARMLESS
assert wbuild.compile_run(run)["compile"]["fonts"] == []

print("ALL FONT TESTS PASSED")
