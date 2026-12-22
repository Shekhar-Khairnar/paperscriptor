"""Real LaTeX smoke test: compile a tiny document with the installed engine (pdflatex or Tectonic).

Not part of run_all.py. Without a LaTeX engine it prints SKIPPED and exits 0, unless --require is given (CI's
optional LaTeX job uses --require). With Tectonic it also sets every style of every font in paperscriptor/fonts;
--tectonic picks Tectonic when pdflatex is installed too. Run: python tests/smoke_latex.py [--require] [--tectonic] [--keep]"""
import os
import re
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from paperscriptor import latex  # noqa: E402

DOC = r"""\documentclass{article}
\begin{document}
\section{Results}
Fusion reaches a test F1 of 0.820 (Table~\ref{tab:main}).
\begin{table}[h]
\centering
\caption{Test F1.}\label{tab:main}
\begin{tabular}{lc}
Model & F1 \\
Fusion & 0.820 \\
\end{tabular}
\end{table}
\end{document}
"""


def font_doc() -> str:
    """One line per family, with every style its definition file names."""
    lines = []
    for name in sorted(f for f in os.listdir(latex.FONTS_DIR) if f.endswith(".fd")):
        with open(os.path.join(latex.FONTS_DIR, name), encoding="ascii") as f:
            shapes = re.findall(r"\\DeclareFontShape\{TU\}\{([^}]+)\}\{(\w+)\}\{(\w+)\}", f.read())
        lines.append(f"\\noindent {shapes[0][0]}: " + " ".join(
            f"{{\\usefont{{TU}}{{{fam}}}{{{s}}}{{{form}}}Figure {s} {form} 0.82}}" for fam, s, form in shapes) + "\\par")
    return "\\documentclass{article}\n\\begin{document}\n\\small\\raggedright\n" + "\n".join(lines) + "\n\\end{document}\n"


def check_fonts(folder: str) -> str:
    """'' when Tectonic finds every font in paperscriptor/fonts, else what is wrong."""
    with open(os.path.join(folder, "fonts.tex"), "w", encoding="utf-8") as f:
        f.write(font_doc())
    res = latex.compile_project(folder, "fonts.tex", timeout=300)
    with open(os.path.join(folder, "fonts.log"), encoding="utf-8", errors="replace") as f:
        lost = sorted(set(re.findall(r"Missing character: There is no .{1,80}|Font shape .{1,60} undefined", f.read())))
    print(f"fonts: {res['seconds']} s, errors: {res['errors']}, replaced: {res['fonts']}, lost: {lost[:5]}")
    return "" if res["ok"] and not res["fonts"] and not lost else "a font in paperscriptor/fonts doesn't work."


def main() -> int:
    if "--tectonic" in sys.argv:
        if not (shutil.which("tectonic") or os.path.exists(latex.TECTONIC_EXE)):
            print("SKIPPED: Tectonic isn't installed.")
            return 1 if "--require" in sys.argv else 0
        latex.engine = lambda: "tectonic"
    if not latex.engine():
        print("SKIPPED: no LaTeX engine (pdflatex with bibtex, or Tectonic) is installed.")
        return 1 if "--require" in sys.argv else 0
    folder = tempfile.mkdtemp(prefix="ps-latex-")
    try:
        with open(os.path.join(folder, "main.tex"), "w", encoding="utf-8") as f:
            f.write(DOC)
        res = latex.compile_project(folder, "main.tex", timeout=300)
        print(f"engine {res['engine']}, {res['seconds']} s, errors: {res['errors']}, message: {res['message']!r}")
        if not res["pdf"] or not os.path.getsize(res["pdf"]):
            print("FAILED: no PDF was produced.")
            return 1
        if res["errors"]:
            print("FAILED: the tiny document has LaTeX errors.")
            return 1
        problem = check_fonts(folder) if res["engine"] == "tectonic" else ""
        if "--keep" in sys.argv:
            print("kept:", shutil.copytree(folder, folder + "-kept"))
        if problem:
            print(f"FAILED: {problem}")
            return 1
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    print("LATEX SMOKE TEST PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
