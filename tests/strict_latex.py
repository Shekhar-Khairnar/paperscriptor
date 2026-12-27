"""Strict tests with a real LaTeX engine: is the PDF what the venue asks for, and does the app say what is wrong?

Not part of run_all.py (it needs pdflatex or Tectonic). Run: python tests/strict_latex.py [--tectonic] [--require] [--keep]

1. Format. A draft that breaks each venue's format (class options, margins, fonts, a styled title) goes through the
   app's own steps. The PDF must equal the PDF of the untouched template with the same text, letter by letter, and
   must have the font, sizes, margins, columns and line spacing written in the venue's rules (VENUES).
2. Faults. Papers broken on purpose, one fault each. The PDF is measured to prove that the fault is really there, and
   the app has to name that fault and no other, with its cause (this computer or the paper) and its line. GAPS lists
   faults the app doesn't name yet: a gap that gets fixed fails this test until it is taken off the list. A paper
   without a fault must stay quiet.
3. Fixes. The app repairs the faults it says it can repair, and the PDF is measured again: everything fits.
4. Venue rules. The Issues list of papers that break one rule each (too long, changed margins or font, an equation that
   CVPR's own style hides from LaTeX's log) names that rule, and says nothing about papers that keep them."""
import os
import re
import shutil
import struct
import sys
import tempfile
import zlib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from paperscriptor import config, fit, frontmatter, latex, pdfmeasure, pipeline, venues, workspace  # noqa: E402

IN = 72.0
# From each venue's author guidelines (templates/<venue>/guidelines.md). Styles: (family, bold, size in TeX points).
# Nature's rules give no numbers for the page, so its class file is only compared with the untouched template.
VENUES = {
    "cvpr2025": {"body": ("Times", False, 10), "title": ("Times", True, 14), "section": ("Times", True, 12),
                 "columns": [(0.8125 * IN, 4.09 * IN), (4.41 * IN, 7.6875 * IN)], "height": 8.875 * IN, "leading": None},
    "iclr2025": {"body": ("Times", False, 10), "title": ("Times", False, 17), "section": ("Times", False, 12),
                 "columns": [(1.5 * IN, 7.0 * IN)], "height": 9 * IN, "leading": 11},
    "nature": {"body": ("Computer Modern", False, 10), "title": None, "section": None, "columns": None, "height": None,
               "leading": None},
}
FAMILIES = (("Times", r"NimbusRom|Termes|TimesNewRoman|^Times"), ("Computer Modern", r"^CM|^SF|^LM|LatinModern"),
            ("Helvetica", r"NimbusSan|Heros|Helvetica|Arial"))

FILL = ("The encoder reads each note once and keeps a short summary of every section, so that long documents fit in "
        "memory. We train all models with the same schedule and report the mean of five runs on the held-out split. "
        "The baseline uses the same tokenizer, the same optimizer and the same number of parameters. ")
BIB = r"""@inproceedings{vaswani2017attention, title={Attention is all you need},
  author={Vaswani, Ashish and Shazeer, Noam}, booktitle={Advances in Neural Information Processing Systems}, year={2017}}
@article{beltagy2020longformer, title={Longformer: The long-document transformer},
  author={Beltagy, Iz and Peters, Matthew E.}, journal={arXiv preprint arXiv:2004.05150}, year={2020}}
"""
FIGURE = r"""\begin{figure}[t]
\centering
\includegraphics[width=\linewidth]{figures/plot.png}
\caption{Test F1 of both models.}
\label{fig:plot}
\end{figure}
"""
WIDE_FIGURE = r"""\begin{figure*}[t]
\centering
\includegraphics[width=\textwidth]{figures/wide.png}
\caption{Overview of the method.}
\label{fig:wide}
\end{figure*}
"""
TABLE = r"""\begin{table}[t]
\centering
\caption{Results on the test split.}
\label{tab:main}
\begin{tabular}{lcc}
\toprule
Model & F1 & Recall \\
\midrule
Baseline & 0.780 & 0.801 \\
Fusion & \textbf{0.820} & 0.910 \\
\bottomrule
\end{tabular}
\end{table}
"""
WIDE_TABLE = r"""\begin{table}[t]
\centering
\caption{Results on the test split.}
\label{tab:main}
\begin{tabular}{lcccccccc}
\toprule
Model & Accuracy & Precision & Recall & Specificity & F1 & AUROC & AUPRC & Latency \\
\midrule
Baseline & 0.780 & 0.780 & 0.780 & 0.780 & 0.780 & 0.780 & 0.780 & 0.780 \\
Fusion & 0.820 & 0.820 & 0.820 & 0.820 & 0.820 & 0.820 & 0.820 & 0.820 \\
\bottomrule
\end{tabular}
\end{table}
"""
LONG_EQUATION = r"""\begin{equation}
L = \sum_{i=1}^{n} \log p(y_i \mid x_i, \theta) + \lambda_1 \|W_1\|_2^2 + \lambda_2 \|W_2\|_2^2 + \lambda_3 \|W_3\|_2^2
  + \gamma \sum_{j} \alpha_j \beta_j
\end{equation}
"""
LONG_WORD = "We keep it in \\texttt{experiments/notes/fusion/seed42/checkpoints/final/model-best.safetensors} for reuse.\n"
ALGORITHM = "\\begin{nosuchbox}\nTrain the model.\n\\end{nosuchbox}\n"


# --------------------------------------------------------------------------- #
# The papers
# --------------------------------------------------------------------------- #
def body(extra: str = "", figure: str = FIGURE, table: str = TABLE) -> str:
    p = FILL * 3 + "\n\n"
    return ("\\section{\\textbf{Introduction}}\n\\label{sec:intro}\n" + p * 3
            + "Prior work \\cite{vaswani2017attention} and \\cite{beltagy2020longformer} is related.\n\n"
            + "\\section{Method}\n" + p * 3 + "\\begin{equation}\nS = q^\\top W c_i\n\\end{equation}\n"
            + "\\subsection{Training}\n" + p * 2 + WIDE_FIGURE
            + "\\section{Experiments}\nTable~\\ref{tab:main} and Figure~\\ref{fig:plot} show the results.\n" + p * 2
            + figure + table + extra + "\n" + p * 3 + "\\section{Conclusion}\n" + p)


def _tail(venue: str) -> str:
    return {"cvpr2025": "{\\small\\bibliographystyle{ieeenat_fullname}\\bibliography{references}}\n",
            "iclr2025": "\\bibliography{references}\n\\bibliographystyle{iclr2025_conference}\n",
            "nature": "\\backmatter\n\\bmhead{Data availability}\nThe data are synthetic.\n\\bibliography{references}\n",
            }[venue] + "\\end{document}\n"


def _template(venue: str) -> str:
    with open(os.path.join(config.TEMPLATES_DIR, venue, "template.tex"), encoding="utf-8") as f:
        return f.read()


def drafted(venue: str, text: str) -> str:
    """A draft with the format damage that models do, finished by the app's own steps."""
    abstract = f"\\abstract{{{FILL}}}\n\\maketitle\n" if venue == "nature" else \
        f"\\maketitle\n\\begin{{abstract}}\n{FILL}\n\\end{{abstract}}\n"
    draft = ("\\documentclass[12pt]{article}\n\\usepackage[margin=1in]{geometry}\n\\usepackage{helvet}\n"
             "\\setlength{\\columnsep}{40pt}\n\\title{\\textbf{\\Huge Fusion of Text and Tables}}\n\\author{A. Model}\n"
             "\\begin{document}\n" + abstract + text + _tail(venue))
    tex, _ = frontmatter.Lock(_template(venue), []).apply(draft)
    return pipeline.close_commented_braces(pipeline.add_missing_packages(tex)[0])


def untouched(venue: str, text: str) -> str:
    """The venue's template as it ships, with the same words."""
    t = _template(venue)
    head = t[:t.index("\\section{Introduction}")]
    for sample, ours in (("My Title", "Fusion of Text and Tables"), ("Article Title", "Fusion of Text and Tables"),
                         ("Abstract here.", FILL), ("Summary paragraph here.", FILL)):
        head = head.replace(sample, ours)
    text = text.replace("\\section{\\textbf{Introduction}}", "\\section{Introduction}")
    return pipeline.add_missing_packages(head + text + _tail(venue))[0]


def _png(w: int, h: int) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = (b"\0" + b"\x33\x66\xaa" * w) * h
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def compiled(root: str, name: str, venue: str, tex: str) -> tuple[dict, str]:
    d = os.path.join(root, name)
    shutil.copytree(os.path.join(config.TEMPLATES_DIR, venue), d)
    os.makedirs(os.path.join(d, "figures"))
    for path, data in (("figures/plot.png", _png(600, 360)), ("figures/wide.png", _png(1400, 400)),
                       ("figures/bad.png", b"not a picture"), ("references.bib", BIB.encode()), ("main.tex", tex.encode())):
        with open(os.path.join(d, *path.split("/")), "wb") as f:
            f.write(data)
    return latex.compile_project(d, timeout=200), d


# --------------------------------------------------------------------------- #
# 1. Format
# --------------------------------------------------------------------------- #
def style(font: str) -> tuple[str, bool]:
    family = next((name for name, rx in FAMILIES if re.search(rx, font)), font)
    return family, bool(re.search(r"Medi|Bold|CMBX|-Bd", font))


def format_problems(venue: str, got: dict, want: dict) -> list[str]:
    for which, res in (("the draft", got), ("the untouched template", want)):
        if res["status"] != "ok" or res["fonts"]:
            return [f"{which} doesn't compile cleanly: {res['status']} {res['errors'][:2]} {res['fonts'][:3]} {res['message']}"]
    _, _, texts, pics = pdfmeasure.measure(got["pdf"])
    _, _, texts0, pics0 = pdfmeasure.measure(want["pdf"])
    bad = []

    def place(items):
        return [(t.page, round(t.x0), round(t.y), t.font, round(t.size, 1), t.text) for t in items]
    if place(texts) != place(texts0):
        diff = next((a, b) for a, b in zip(place(texts) + [None], place(texts0) + [None]) if a != b)
        bad.append(f"the PDF differs from the template's: {diff[0]} instead of {diff[1]}")
    if len(pics) != 2 or len(pics0) != 2:
        bad.append(f"{len(pics)} of the 2 figures are in the PDF")
    rules = VENUES[venue]

    def size_of(t):
        return t.size * 72.27 / 72  # PDF points to TeX points
    body_style = Counter()
    for t in texts:
        body_style[(*style(t.font), round(size_of(t)))] += len(t.text)
    if body_style.most_common(1)[0][0] != rules["body"]:
        bad.append(f"the text is set in {body_style.most_common(1)[0][0]}, not {rules['body']}")
    first = {(*style(t.font), round(size_of(t))) for t in texts if t.page == 1}
    if rules["title"] and rules["title"] not in first:
        bad.append(f"no title in {rules['title']} on page 1")
    if rules["section"] and rules["section"] not in {(*style(t.font), round(size_of(t))) for t in texts}:
        bad.append(f"no section heading in {rules['section']}")
    prose = [t for t in texts if t.page == 2 and (*style(t.font), round(size_of(t))) == rules["body"]]
    if rules["columns"]:
        for a, b in rules["columns"]:
            inside = [t for t in prose if a - 3 <= t.x0 <= b]
            if not inside or abs(min(t.x0 for t in inside) - a) > 3 or abs(max(t.x1 for t in inside) - b) > 3:
                bad.append(f"the text doesn't fill the column from {a / IN:.2f} to {b / IN:.2f} inch")
        ys = sorted({t.y for t in prose})
        while len(ys) > 1 and ys[1] - ys[0] > 20:    # the running head
            ys.pop(0)
        while len(ys) > 1 and ys[-1] - ys[-2] > 20:  # the page number
            ys.pop()
        if ys and ys[-1] - ys[0] > rules["height"]:
            bad.append("the text is taller than the venue allows")
    if rules["leading"] and prose:
        ys = sorted({round(t.y, 1) for t in prose if t.x0 < rules["columns"][0][0] + 3})
        gap = Counter(round((b - a) * 72.27 / 72) for a, b in zip(ys, ys[1:])).most_common(1)[0][0]
        if gap != rules["leading"]:
            bad.append(f"lines are {gap} points apart, not {rules['leading']}")
    return bad


# --------------------------------------------------------------------------- #
# 2. Faults (in the two-column template)
# --------------------------------------------------------------------------- #
TOO_BIG = r"(?i)\btoo (wide|tall|large|long|big)\b|\bcolumn\b"
# name: (what goes in the paper, what the app must say, what the PDF must show)
FAULTS = {
    "a 12 cm figure in one column": (dict(figure=FIGURE.replace("width=\\linewidth", "width=12cm")), TOO_BIG, "wide"),
    "a page-wide figure in one column": (dict(figure=FIGURE.replace("\\linewidth", "\\textwidth")), TOO_BIG, "wide"),
    "a figure without a width": (dict(figure=FIGURE.replace("[width=\\linewidth]", "")), TOO_BIG, "wide"),
    "a figure taller than the page": (dict(figure=FIGURE.replace("\\linewidth", "\\linewidth,height=26cm")), TOO_BIG, "tall"),
    "a wide table in one column": (dict(table=WIDE_TABLE), TOO_BIG, "text"),
    "an equation wider than the column": (dict(extra=LONG_EQUATION), TOO_BIG, "text"),
    "a file path that can't break": (dict(extra=LONG_WORD), TOO_BIG, "text"),
    "a font that isn't installed": (dict(extra="{\\fontfamily{zzz}\\selectfont Another font.}\n"), r"zzz", ""),
    "a reference to nothing": (dict(extra="See Figure~\\ref{fig:nothere}.\n"), r"fig:nothere", ""),
    "a citation without an entry": (dict(extra="As shown in \\cite{nobody2020}.\n"), r"nobody2020", ""),
    "an unknown environment": (dict(extra=ALGORITHM), r"nosuchbox", ""),
    "a hidden character": (dict(extra="Accuracy\u202c rises.\n"), r"(?i)U\+202C", ""),
    "a missing picture": (dict(figure=FIGURE.replace("plot.png", "gone.png")), r"gone\.png", ""),
    "a damaged picture": (dict(figure=FIGURE.replace("plot.png", "bad.png")), r"bad\.png", ""),
}
SETUP = {"a font that isn't installed"}     # the fault is this computer's, not the paper's
# The app doesn't name these yet. Take a line off when it does.
GAPS: set[str] = set()
# The app repairs these itself.
REPAIRED = ("a 12 cm figure in one column", "a page-wide figure in one column", "a figure without a width",
            "a figure taller than the page", "a wide table in one column", "a file path that can't break",
            "a hidden character")


def said(res: dict) -> str:
    """Everything the app can tell the author about a compile, as one text."""
    rest = {k: v for k, v in res.items() if k not in ("pdf", "engine", "seconds", "status", "ok")}
    return "\n".join(str(v) for v in rest.values() if v)


def visible(kind: str, res: dict, starred: bool = False) -> bool:
    """Whether the PDF really shows the fault. starred: its figure or table spans both columns."""
    columns = VENUES["cvpr2025"]["columns"]
    _, height, texts, pics = pdfmeasure.measure(res["pdf"])
    if kind == "wide":
        left, right = columns[0][0], columns[1][1]
        full = [p for p in pics if abs(p.x0 - left) < 3 and abs(p.x1 - right) < 3]
        return len(full) > 1 + starred or any(p not in full and not any(a - 3 <= p.x0 and p.x1 <= b + 3 for a, b in columns)
                                    for p in pics)
    if kind == "tall":
        return any(p.bottom > height - 0.7 * IN for p in pics)
    if kind == "text":  # runs into the next column or off the right side of the text
        cells = [t for t in texts if t.text == "0.780"]  # a table row that starts in the left column
        row = max((t.x1 for t in cells), default=0) - min((t.x0 for t in cells), default=0)
        return any(t.x1 > columns[1][1] + 3 for t in texts) or row > columns[starred][1] - columns[0][0] + 3
    return True


def misplaced(name: str, problems: list[dict]) -> str:
    """What is wrong with the problems the app reports for a fault: their number, cause or line."""
    if len(problems) != 1:
        return f"the app reports {len(problems)} problems for one fault: {[p['what'] for p in problems]}"
    p = problems[0]
    if p["cause"] != ("setup" if name in SETUP else "paper"):
        return f"the app blames the wrong thing: {p['cause']}"
    if not p["fix"]:
        return "the app doesn't say how to fix it"
    if name not in SETUP:
        clean = set(drafted("cvpr2025", body()).split("\n"))
        rows = drafted("cvpr2025", body(**FAULTS[name][0])).split("\n")
        if p["file"] != "main.tex" or not any(r not in clean for r in rows[p["line"] - 1:p["line"] + 5]):
            return f"the app points to the wrong place: {p['file']}, line {p['line']}"
    return ""


def fix_problem(name: str, folder: str, res: dict) -> str:
    """Repair the paper the way the app does, and measure the new PDF."""
    folder = shutil.copytree(folder, folder + "-fixed")
    path = os.path.join(folder, "main.tex")

    def again(texts):
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(texts["main.tex"])
        return latex.compile_project(folder, timeout=200)
    with open(path, encoding="utf-8") as f:
        before = f.read()
    changed, after, done = fit.settle({"main.tex": before}, "main.tex", folder, res, again)
    if not changed or not done:
        return "the app changed nothing"
    if after["problems"] or after["status"] != "ok":
        return f"it still says: {[p['what'] for p in after['problems']] or after['message']}"
    if FAULTS[name][2] and visible(FAULTS[name][2], after, starred="*}" in changed["main.tex"].replace(WIDE_FIGURE, "")):
        return "the PDF still shows the fault"
    if len(pdfmeasure.measure(after["pdf"])[3]) != 2:
        return "a picture was lost"
    return ""


def fault_problem(name: str, res: dict) -> tuple[str, str]:
    """(what is wrong with this test, a line for the table)"""
    _, wanted, kind = FAULTS[name]
    gap = name in GAPS
    named = bool(re.search(wanted, said(res)))
    line = f"{'named' if named else 'NOT NAMED'}{' (known gap)' if gap and not named else ''}"
    if kind and not (res["pdf"] and visible(kind, res)):
        return "the PDF doesn't show the fault, so this case tests nothing", line
    if named and gap:
        return "the app names it now: take it off the list of gaps", line
    if not named and not gap:
        return f"the app doesn't name it. It says: {said(res)[:300] or 'nothing'}", line
    return ("" if gap else misplaced(name, res["problems"])), line


# --------------------------------------------------------------------------- #
# 4. Venue rules: the Issues list
# --------------------------------------------------------------------------- #
LONG = "".join(f"\\subsection{{Part {i}}}\n" + (FILL * 3 + "\n\n") * 6 for i in range(12))
BIT_WIDE = r"""\begin{equation}
L = \sum_{i=1}^{n} \log p(y_i \mid x_i, \theta) + \lambda_1 \|W_1\|_2^2 + \lambda_2 \|W\|_2^2 + abc + defghijk
\end{equation}
"""
SAMPLE = {"authors"}       # the drafts keep the template's sample author, which the list has to mention
RULES = {                  # name: (venue, the paper, the kinds of issues it must have besides SAMPLE)
    "cvpr2025 as it should be": ("cvpr2025", lambda: drafted("cvpr2025", body()), set()),
    "the CVPR review version": ("cvpr2025", lambda: venues.with_version(drafted("cvpr2025", body()), "review"), {"paper_id"}),
    "iclr2025 as it should be": ("iclr2025", lambda: drafted("iclr2025", body()), set()),
    "nature as it should be": ("nature", lambda: drafted("nature", body(table="").replace("Experiments}", "Results}").replace(
        "\\section{Conclusion}", "\\section{Discussion}").replace("Table~\\ref{tab:main} and ", "")).replace(
        "\\bibliography{", "\\bmhead{Code availability}\nThe code is public.\n\\bibliography{"), set()),
    "a CVPR paper of more than 8 pages": ("cvpr2025", lambda: drafted("cvpr2025", body(LONG)), {"pages"}),
    "an ICLR paper of more than 10 pages": ("iclr2025", lambda: drafted("iclr2025", body(LONG)), {"pages"}),
    "an equation CVPR's style keeps quiet about": ("cvpr2025", lambda: drafted("cvpr2025", body(BIT_WIDE)), {"wide"}),
    "an ICLR paper in Helvetica": ("iclr2025", lambda: drafted("iclr2025", body()).replace("\\begin{document}",
        "\\usepackage{helvet}\n\\renewcommand{\\familydefault}{\\sfdefault}\n\\begin{document}"), {"layout", "font"}),
    "an ICLR paper with other margins": ("iclr2025", lambda: drafted("iclr2025", body()).replace("\\begin{document}",
        "\\usepackage[margin=1in]{geometry}\n\\begin{document}"), {"layout"}),
}


def listed(root: str, name: str) -> str:
    """What is wrong with the Issues list of one paper."""
    venue, tex, wanted = RULES[name]
    run = os.path.join(root, re.sub(r"\W+", "-", name))
    paper = os.path.join(run, "paper")
    shutil.copytree(os.path.join(config.TEMPLATES_DIR, venue), paper)
    os.makedirs(os.path.join(paper, "figures"))
    for path, data in (("figures/plot.png", _png(600, 360)), ("figures/wide.png", _png(1400, 400)), ("references.bib", BIB.encode()),
                       ("main.tex", tex().replace("\\section{Method}", "\\section{Method}\nFigure~\\ref{fig:wide} shows it.").encode())):
        with open(os.path.join(paper, *path.split("/")), "wb") as f:
            f.write(data)
    workspace.load_state(run, "main.tex")
    workspace.compile_run(run)
    found = workspace.list_issues(run)
    kinds = {p["kind"] for p in found["issues"]} - SAMPLE
    if kinds != wanted:
        return f"the list has {sorted(kinds) or 'nothing'}, not {sorted(wanted) or 'nothing'}: {[p['what'] for p in found['issues']]}"
    if found["limit"]:      # the page of the reference list, found another way
        texts = pdfmeasure.measure(os.path.join(run, "output", "main.pdf"))[2]
        rows: dict = {}
        for t in texts:
            rows[(t.page, t.x0 > 300, round(t.y))] = rows.get((t.page, t.x0 > 300, round(t.y)), "") + t.text.strip()
        page = next((p for (p, _, _), text in rows.items() if text.lower().strip("0123456789") == "references"), 0)
        if not page - 1 <= found["pages"] <= page:
            return f"it counts {found['pages']} pages, but the references are on page {page}"
    return ""


def main() -> int:
    if "--tectonic" in sys.argv:
        if not (shutil.which("tectonic") or os.path.exists(latex.TECTONIC_EXE)):
            print("SKIPPED: Tectonic isn't installed.")
            return 1 if "--require" in sys.argv else 0
        latex.engine = lambda: "tectonic"
    if not latex.engine():
        print("SKIPPED: no LaTeX engine (pdflatex with bibtex, or Tectonic) is installed.")
        return 1 if "--require" in sys.argv else 0
    root = tempfile.mkdtemp(prefix="ps-strict-")
    papers = {f"{v}-{f.__name__}": (v, f(v, body())) for v in VENUES for f in (untouched, drafted)}
    papers |= {name: ("cvpr2025", drafted("cvpr2025", body(**kw))) for name, (kw, _, _) in FAULTS.items()}
    failed = 0
    try:
        with ThreadPoolExecutor(4) as ex:
            jobs = {name: ex.submit(compiled, root, f"p{i}", v, tex) for i, (name, (v, tex)) in enumerate(papers.items())}
            res = {name: job.result()[0] for name, job in jobs.items()}
            print(f"Compiled {len(jobs)} papers.")
            rules = {name: ex.submit(listed, root, name) for name in RULES}
            repairs = {name: ex.submit(fix_problem, name, jobs[name].result()[1], res[name]) for name in REPAIRED}
        print(f"Engine: {latex.engine()}\n\nFormat")
        for v in VENUES:
            bad = format_problems(v, res[f"{v}-drafted"], res[f"{v}-untouched"])
            if not bad and said(res[f"{v}-drafted"]):
                bad = [f"nothing is wrong, but the app says: {said(res[f'{v}-drafted'])[:300]}"]
            failed += bool(bad)
            print(f"  {'FAIL' if bad else 'ok  '}  {v}" + "".join(f"\n        {b}" for b in bad))
        print("\nFaults")
        gaps = 0
        for name in FAULTS:
            bad_case, line = fault_problem(name, res[name])
            failed += bool(bad_case)
            gaps += "known gap" in line
            print(f"  {'FAIL' if bad_case else 'ok  '}  {name}: {line}" + (f"\n        {bad_case}" if bad_case else ""))
        print(f"\n{len(FAULTS) - gaps} of {len(FAULTS)} faults are named by the app; {gaps} known gaps.")
        print("\nFixes")
        for name, job in repairs.items():
            failed += bool(job.result())
            print(f"  {'FAIL' if job.result() else 'ok  '}  {name}" + (f"\n        {job.result()}" if job.result() else ""))
        print("\nVenue rules")
        for name, job in rules.items():
            failed += bool(job.result())
            print(f"  {'FAIL' if job.result() else 'ok  '}  {name}" + (f"\n        {job.result()}" if job.result() else ""))
        if "--keep" in sys.argv:
            print("kept:", shutil.copytree(root, root + "-kept"))
    finally:
        shutil.rmtree(root, ignore_errors=True)
    print("STRICT LATEX TESTS FAILED" if failed else "STRICT LATEX TESTS PASSED")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
