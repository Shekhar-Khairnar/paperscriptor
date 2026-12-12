"""Real LaTeX smoke test: compile a tiny document with the installed engine (pdflatex or Tectonic).

Not part of run_all.py. Without a LaTeX engine it prints SKIPPED and exits 0, unless --require is given (CI's
optional LaTeX job uses --require). Run: python tests/smoke_latex.py [--require]"""
import os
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


def main() -> int:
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
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    print("LATEX SMOKE TEST PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
