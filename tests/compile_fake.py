"""A fake LaTeX compiler for tests/test_compile_status.py (not a test itself): plays one outcome for the copy of the
current text (a folder named staged-before) and one for everything else."""
import os

from paperscriptor import latex

ERR = {"file": "sections/results.tex", "line": 3, "message": "Undefined control sequence."}


def install(before: str, after: str) -> None:
    """Each side: "pdf", "pdf+err", "new-err", "nopdf" (no PDF, no parsed error: a missing format file), "timeout"
    or "crash"."""
    def run(paper_dir, main="main.tex", timeout=600, search_dirs=()):
        side = before if "staged-before" in paper_dir.replace("\\", "/") else after
        pdf = os.path.join(paper_dir, "main.pdf")
        if side in ("pdf", "pdf+err", "new-err"):
            with open(pdf, "wb") as f:
                f.write(b"%PDF-1.4 fake")
            errs = [] if side == "pdf" else [dict(ERR)] if side == "pdf+err" else \
                [dict(ERR, line=9, message="Missing $ inserted.")]
            return {"ok": not errs, "pdf": pdf, "engine": "pdflatex", "errors": errs, "seconds": 0.1, "message": "",
                    "status": "ok" if not errs else "errors"}
        if side == "nopdf":
            return {"ok": False, "pdf": None, "engine": "pdflatex", "errors": [], "seconds": 0.1,
                    "message": "I can't find the format file `pdflatex.fmt'!", "status": "no_pdf"}
        if side == "timeout":
            return {"ok": False, "pdf": None, "engine": "pdflatex", "errors": [], "seconds": 600,
                    "message": "Compiling took too long and was stopped.", "status": "timeout"}
        return {"ok": False, "pdf": None, "engine": "pdflatex", "errors": [], "seconds": 0,
                "message": "Could not run pdflatex: [WinError 2]", "status": "crashed"}
    latex.compile_project = run
