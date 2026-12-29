"""Finding the quantitative statements of a LaTeX manuscript, with exact source spans.

The scan starts at the main file and follows \\input, \\include and \\subfile. It never expands macros: TeX is not run.
Comments, labels, references, citation keys, file paths, lengths and verbatim code are blanked out with spaces, so
every offset in the blanked text is the offset in the file. What is left (prose, math, captions, table bodies) is split
into units: sentences, caption sentences and table cells. Each unit lists its numbers.

Offsets are Python string indices (Unicode code points) into the file as read with universal newlines ("\\r\\n" read
as "\\n"); line numbers count from 1.
"""

import os
import re
from dataclasses import dataclass, field

from .. import citations

MAX_FILES = 200

# commands whose arguments are never prose (the command and its arguments are blanked, like citations)
_NON_PROSE = ("label", "ref", "eqref", "autoref", "cref", "Cref", "pageref", "nameref",
              "input", "include", "subfile", "includegraphics", "includepdf", "bibliography",
              "bibliographystyle", "addbibresource", "usepackage", "RequirePackage", "documentclass", "url",
              "graphicspath", "setlength", "addtolength", "setcounter", "addtocounter", "hspace", "vspace",
              "fontsize", "linespread", "newcommand", "renewcommand", "providecommand", "DeclareMathOperator",
              "newenvironment", "renewenvironment", "def", "let", "newcounter", "hypersetup", "geometry",
              "begin", "end", "rule", "resizebox", "scalebox", "multicolumn", "multirow", "cmidrule", "cline",
              "arraystretch", "renewrobustcmd")
_CITES_RE = re.compile(r"\\(?!nocite)[A-Za-z]*[cC]ite[A-Za-z]*")   # the sentence cites a paper
_VERBATIM_ENVS = ("verbatim", "verbatim*", "lstlisting", "minted", "comment", "Verbatim", "alltt")
_TABULAR_ENVS = ("tabular", "tabular*", "tabularx", "tabulary", "longtable", "array")
_CMD_RE = re.compile(r"\\(" + "|".join(sorted(map(re.escape, _NON_PROSE), key=len, reverse=True)) + r")(?![A-Za-z])\*?")
_LENGTH_RE = re.compile(r"[-+]?\d*\.?\d+\s*(?:pt|cm|mm|in|em|ex|bp|sp|pc|\\(?:text|line|column)width|"
                        r"\\(?:text|paper)height|\\baselineskip)(?![A-Za-z])")
_DEF_RE = re.compile(r"\\(?:re)?newcommand\*?\s*\{?\\([A-Za-z]+)\}?|\\def\s*\\([A-Za-z]+)")
_INPUT_RE = re.compile(r"\\(?:input|include|subfile)\s*\{([^}]+)\}")
_CAPTION_RE = re.compile(r"\\caption(?:of\{[^}]*\})?\s*(?:\[[^\]]*\])?\s*\{")
_KNOWN_MACROS = set(_NON_PROSE) | {
    "section", "subsection", "subsubsection", "paragraph", "subparagraph", "chapter", "part", "title", "author",
    "maketitle", "emph", "textbf", "textit", "texttt", "textsc", "textrm", "textsf", "underline", "mathbf",
    "mathrm", "mathit", "mathcal", "mathbb", "boldsymbol", "frac", "dfrac", "tfrac", "sqrt", "pm", "mp", "times",
    "cdot", "approx", "sim", "leq", "geq", "le", "ge", "neq", "rho", "alpha", "beta", "gamma", "delta", "Delta",
    "sigma", "mu", "lambda", "epsilon", "varepsilon", "theta", "tau", "eta", "pi", "phi", "psi", "omega", "chi",
    "item", "centering", "caption", "toprule", "midrule", "bottomrule", "hline", "small", "footnotesize",
    "scriptsize", "tiny", "large", "Large", "normalsize", "footnote", "noindent", "par", "newline", "linebreak",
    "quad", "qquad", "ldots", "dots", "cdots", "textsuperscript", "textsubscript", "left", "right", "big", "Big",
    "text", "mathsf", "operatorname", "hat", "bar", "tilde", "vec", "dot", "abstract", "keywords", "and",
    "thanks", "date", "appendix", "tableofcontents", "clearpage", "newpage", "bibitem", "hfill", "vfill",
    "medskip", "smallskip", "bigskip", "enspace", "thinspace", "ensuremath", "mbox", "makebox", "fbox", "phantom",
    "percent", "textpercent", "infty", "partial", "nabla", "sum", "prod", "int", "log", "exp", "min", "max",
    "arg", "lim", "sup", "inf", "mathop", "limits", "displaystyle", "textstyle", "to", "rightarrow", "leftarrow",
    "uparrow", "downarrow", "checkmark", "xmark", "dagger", "ddagger", "S", "P", "textasciitilde", "lesssim",
    "gtrsim", "ll", "gg", "propto", "equiv", "in", "notin", "subset", "subseteq", "cup", "cap", "mid", "vert",
    "lvert", "rvert", "langle", "rangle", "lfloor", "rfloor", "lceil", "rceil", "prime", "circ", "bullet",
    "star", "ast", "vspace", "hspace", "textwidth", "linewidth", "columnwidth", "addlinespace", "specialrule",
    "theoremstyle", "proof", "qed", "label", "tnote", "tablenotes", "Huge", "huge", "it", "bf", "rm", "sc", "em",
    "sf", "tt", "upshape", "itshape", "bfseries", "mdseries", "normalfont", "selectfont", "color", "textcolor",
    "colorbox", "href", "eg", "ie", "etal", "wrt", "vs", "etc", "Eq", "Fig", "Tab", "Sec", "xspace",
}

NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
                "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20, "hundred": 100}
_NUM_RE = re.compile(r"(?<![\w.\\])(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+)(?:[eE]([-+]?\d+))?(?![\w])")
_WORD_NUM_RE = re.compile(r"\b(" + "|".join(NUMBER_WORDS) + r")(?=[- ](?:fold|folds|seeds?|runs?|repetitions?|"
                          r"trials?|splits?|repeats?)\b)", re.I)
_PCT_AFTER = re.compile(r"\s*(?:\\%|%|\s?percent\b(?!age))")
_PP_AFTER = re.compile(r"\s*(?:percentage[- ]points?|pp\b|p\.p\.)", re.I)
_APPROX_BEFORE = re.compile(r"(?:about|approximately|approx\.|around|roughly|nearly|almost|~|\\sim|\\approx)\s*\$?\s*$",
                            re.I)


@dataclass
class Number:
    start: int            # span in the file
    end: int
    text: str             # as written, e.g. "-0.420", "82.0\\%", "ten"
    value: str            # signed decimal string of the number itself (percent not divided)
    percent: bool = False
    pp: bool = False      # percentage points
    word: bool = False    # written as a word ("ten-fold")
    approx: bool = False
    decimals: int = 0


@dataclass
class Unit:
    path: str
    kind: str             # sentence, caption or cell
    start: int
    end: int
    text: str             # the blanked text of the unit (same length as the span)
    raw: str              # the original text of the span
    line: int
    numbers: list = field(default_factory=list)
    layers: list = field(default_factory=list)   # wider context, nearest first: [(kind, text)]
    beside: list = field(default_factory=list)   # a cell's row, as [(column header, text)], and what is above it
    cited: bool = False


@dataclass
class Scan:
    main: str
    files: dict = field(default_factory=dict)       # path -> text
    units: list = field(default_factory=list)
    skipped: list = field(default_factory=list)     # {"path", "line", "what"}
    missing: list = field(default_factory=list)     # \input targets that weren't found
    macros: list = field(default_factory=list)      # unknown macros used in prose: {"name", "path", "line"}
    definitions: list = field(default_factory=list) # \newcommand with a number in it: {"name", "path", "line"}
    complete: bool = True


def _blank(chars: list, a: int, b: int):
    for i in range(max(0, a), min(len(chars), b)):
        if chars[i] != "\n":
            chars[i] = " "


def _group_end(text: str, i: int, open_="{", close="}") -> int:
    """Index after the group that opens at text[i] (balanced, skipping escaped braces), or len(text)."""
    depth = 0
    j = i
    while j < len(text):
        c = text[j]
        if c == "\\":
            j += 2
            continue
        if c == open_:
            depth += 1
        elif c == close:
            depth -= 1
            if depth == 0:
                return j + 1
        j += 1
    return len(text)


def _skip_args(text: str, j: int, name: str) -> int:
    """After a command name: its optional [..] and mandatory {..} arguments (the first two for href)."""
    count = 0
    while j < len(text):
        k = j
        while k < len(text) and text[k] in " \t":
            k += 1
        if k < len(text) and text[k] == "[":
            j = _group_end(text, k, "[", "]")
            continue
        if k < len(text) and text[k] == "{":
            j = _group_end(text, k)
            count += 1
            if name in ("begin", "end") and count == 1:
                # \begin{tabular}{lc}: the column spec is not prose either
                env = text[k + 1:j - 1].strip()
                if name == "begin" and env in _TABULAR_ENVS:
                    continue
                if name == "begin":
                    continue  # \begin{table}[t]: the optional placement argument
                return j
            if name in ("newcommand", "renewcommand", "providecommand", "multicolumn", "multirow",
                        "resizebox", "scalebox", "setlength", "addtolength", "setcounter", "addtocounter",
                        "newenvironment", "renewenvironment", "DeclareMathOperator") and count < (
                    3 if name in ("multicolumn", "multirow", "newenvironment", "renewenvironment") else 2):
                continue
            return j
        return j
    return j


def blank_latex(text: str) -> tuple[str, list]:
    """Text with non-prose parts replaced by spaces (same length), and what was skipped: [(start, what)]."""
    chars = list(text)
    skipped = []
    # comments: % to end of line, unless escaped
    for m in re.finditer(r"(?<!\\)(?:\\\\)*%[^\n]*", text):
        a = m.start() + m.group().index("%")
        _blank(chars, a, m.end())
    work = "".join(chars)
    # verbatim environments
    for env in _VERBATIM_ENVS:
        for m in re.finditer(r"\\begin\{" + re.escape(env) + r"\}.*?\\end\{" + re.escape(env) + r"\}", work, re.S):
            _blank(chars, m.start(), m.end())
            skipped.append((m.start(), f"{env} block"))
    for m in re.finditer(r"\\verb\*?(.).*?\1", work):
        _blank(chars, m.start(), m.end())
    work = "".join(chars)
    for c in citations.find(work):
        _blank(chars, c.start, c.end)
    work = "".join(chars)
    # commands whose arguments are not prose
    for m in _CMD_RE.finditer(work):
        name = m.group(1)
        end = _skip_args(work, m.end(), name)
        _blank(chars, m.start(), end)
    # \href{url}{text}: drop the url only
    for m in re.finditer(r"\\href\s*\{", work):
        _blank(chars, m.start(), _group_end(work, m.end() - 1))
    work = "".join(chars)
    for m in _LENGTH_RE.finditer(work):
        _blank(chars, m.start(), m.end())
    # math environments that hold no reported values are kept: equations can state results
    return "".join(chars), skipped


def _line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def reachable_files(paper_dir: str, main: str) -> tuple[dict, list]:
    """{path: text} of the main file and every file it inputs (depth first), and inputs that were not found."""
    files: dict = {}
    missing: list = []
    order = [main]
    while order and len(files) < MAX_FILES:
        rel = order.pop(0)
        if rel in files:
            continue
        full = os.path.join(paper_dir, *rel.split("/"))
        try:
            with open(full, encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            missing.append(rel)
            continue
        files[rel] = text
        found = []
        stripped, _ = blank_latex_comments_only(text)
        for m in _INPUT_RE.finditer(stripped):
            target = m.group(1).strip().replace("\\", "/")
            if not target.lower().endswith(".tex"):
                target += ".tex"
            base = os.path.dirname(rel)
            for cand in (target, os.path.normpath(os.path.join(base, target)).replace("\\", "/")):
                if os.path.isfile(os.path.join(paper_dir, *cand.split("/"))):
                    target = cand
                    break
            if target not in files and target not in found:
                found.append(target)
        order = found + order
    return files, missing


def blank_latex_comments_only(text: str) -> tuple[str, None]:
    chars = list(text)
    for m in re.finditer(r"(?<!\\)(?:\\\\)*%[^\n]*", text):
        _blank(chars, m.start() + m.group().index("%"), m.end())
    return "".join(chars), None


def _numbers(blank: str, raw: str, offset: int) -> list:
    """Numbers in a blanked unit. offset: where the unit starts in the file."""
    out = []
    for m in _NUM_RE.finditer(blank):
        a, b = m.start(), m.end()
        digits = m.group(1).replace(",", "")  # "2,310 ms"
        value = digits if m.group(2) is None else f"{digits}e{m.group(2)}"
        # sign: a minus right before the digits, not after a digit or letter (that is a range or a hyphen)
        neg = False
        k = a - 1
        while k >= 0 and blank[k] in " {":
            k -= 1
        if k >= 0 and blank[k] in "-−" and (k == 0 or not (blank[k - 1].isalnum() or blank[k - 1] in ")]}")):
            neg, a = True, k
        tail = blank[b:]
        pct = _PCT_AFTER.match(tail)
        pp = _PP_AFTER.match(tail)
        if pct:
            b += pct.end()
        elif pp:
            b += pp.end()
        if m.group(2) is None and "." in digits:
            decimals = len(digits.split(".")[1])
        else:
            decimals = 0
        approx = bool(_APPROX_BEFORE.search(blank[max(0, a - 20):a]))
        out.append(Number(offset + a, offset + b, raw[a:b], ("-" if neg else "") + value, bool(pct), bool(pp),
                          False, approx, decimals))
    for m in _WORD_NUM_RE.finditer(blank):
        n = NUMBER_WORDS[m.group(1).lower()]
        out.append(Number(offset + m.start(), offset + m.end(), raw[m.start():m.end()], str(n), word=True))
    return sorted(out, key=lambda n: n.start)


_SENT_END = re.compile(r"(?<=[.!?])(?<!\be\.g\.)(?<!\bi\.e\.)(?<!\bal\.)(?<!\bvs\.)(?<!\bFig\.)(?<!\bEq\.)"
                       r"(?<!\bSec\.)(?<!\bTab\.)(?<!\bapprox\.)(?<!\bcf\.)(?<!\bresp\.)(?<!\bNo\.)\s+|\n\s*\n")


def _sentences(blank: str, a: int, b: int) -> list[tuple[int, int]]:
    """(start, end) of sentences between a and b."""
    out, pos = [], a
    for m in _SENT_END.finditer(blank, a, b):
        if m.start() > pos:
            out.append((pos, m.start()))
        pos = m.end()
    if pos < b:
        out.append((pos, b))
    return [(s, e) for s, e in out if blank[s:e].strip()]


def _tabular_cells(blank: str, a: int, b: int) -> list[list[tuple[int, int]]]:
    """Rows of cells (spans) of a tabular body."""
    rows, row_start = [], a
    seps = [m for m in re.finditer(r"\\\\(?:\s*\[[^\]]*\])?|\\tabularnewline", blank[a:b])]
    bounds = [(row_start, a + m.start(), a + m.end()) for m in seps]
    spans, prev = [], a
    for _, s, e in bounds:
        spans.append((prev, s))
        prev = e
    spans.append((prev, b))
    for s, e in spans:
        cells, c0 = [], s
        for m in re.finditer(r"(?<!\\)&", blank[s:e]):
            cells.append((c0, s + m.start()))
            c0 = s + m.end()
        cells.append((c0, e))
        rows.append(cells)
    return rows


_RULES = re.compile(r"\\(?:toprule|midrule|bottomrule|hline|addlinespace|specialrule|endhead|endfirsthead|"
                    r"endfoot|endlastfoot)\b(?:\s*\[[^\]]*\])?")


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", _RULES.sub(" ", s)).strip()


def scan_project(paper_dir: str, main: str, cancelled=None) -> Scan:
    files, missing = reachable_files(paper_dir, main)
    scan = Scan(main=main, files=files, missing=missing)
    if missing:
        scan.complete = False
    outer = _outer_captions(files)
    for path, text in files.items():
        if cancelled and cancelled():
            scan.complete = False
            scan.skipped.append({"path": path, "line": 1, "what": "check cancelled before this file"})
            continue
        _scan_file(scan, path, text, outer.get(path, ""))
    scan.units.sort(key=lambda u: (u.path != main, u.path, u.start))
    return scan


def scan_text(text: str, path: str = "snippet.tex") -> Scan:
    """Scan one piece of LaTeX held in memory (a file being edited, or a proposed replacement sentence)."""
    scan = Scan(main=path, files={path: text})
    _scan_file(scan, path, text)
    scan.units.sort(key=lambda u: u.start)
    return scan


def _outer_captions(files: dict) -> dict:
    """{path: caption} of the files a float loads with \\input: such a table has its caption in another file."""
    out: dict = {}
    for text in files.values():
        for m in re.finditer(r"\\begin\{(table\*?|figure\*?)\}(.*?)\\end\{\1\}", text, re.S):
            names = [n.group(1).strip().removesuffix(".tex") for n in _INPUT_RE.finditer(m.group(2))]
            cap = _CAPTION_RE.search(m.group(2)) if names else None
            if cap:
                caption = m.group(2)[cap.end():_group_end(m.group(2), cap.end() - 1) - 1]
                out.update({p: caption for p in files for n in names if p == n + ".tex" or p.endswith("/" + n + ".tex")})
    return out


def _scan_file(scan: Scan, path: str, text: str, outer: str = "") -> None:
    blank, skipped = blank_latex(text)
    for pos, what in skipped:
        scan.skipped.append({"path": path, "line": _line_of(text, pos), "what": what})
    # numbers inside macro definitions are never checked
    for m in _DEF_RE.finditer(text):
        body_end = _skip_args(text, m.end(), "newcommand")
        if re.search(r"\d", text[m.end():body_end]):
            scan.definitions.append({"name": "\\" + (m.group(1) or m.group(2)), "path": path,
                                     "line": _line_of(text, m.start())})
    defined = {d["name"][1:] for d in scan.definitions}
    for m in re.finditer(r"\\([A-Za-z]+)", blank):
        name = m.group(1)
        if name not in _KNOWN_MACROS and (name in defined or not name.startswith(("text", "math"))):
            scan.macros.append({"name": "\\" + name, "path": path, "line": _line_of(text, m.start())})
    taken = [False] * len(text)
    # tables: cells with their column header, row label and the caption
    for m in re.finditer(r"\\begin\{(table\*?|figure\*?|longtable)\}(.*?)\\end\{\1\}", text, re.S):
        caps, ranges = _captions(text, blank, path, m.start(), m.end(), scan)
        cap_text = " ".join(c.text for c in caps)
        for t in re.finditer(r"\\begin\{(" + "|".join(map(re.escape, _TABULAR_ENVS)) + r")\}", text[m.start():m.end()]):
            ta = m.start() + t.end()
            te = text.find("\\end{" + t.group(1) + "}", ta)
            if te < 0:
                continue
            _table_units(text, blank, path, ta, te, cap_text, scan)
            for i in range(ta, te):
                taken[i] = True
        for ca, ce in ranges:
            for i in range(ca, ce):
                taken[i] = True
    # tabulars outside table floats
    for t in re.finditer(r"\\begin\{(" + "|".join(map(re.escape, _TABULAR_ENVS)) + r")\}", text):
        ta = t.end()
        if ta < len(text) and taken[ta]:
            continue
        te = text.find("\\end{" + t.group(1) + "}", ta)
        if te < 0:
            continue
        _table_units(text, blank, path, ta, te, outer, scan)
        for i in range(ta, te):
            taken[i] = True
    # captions of figures outside floats, then the prose
    for ca, ce in _captions(text, blank, path, 0, len(text), scan, skip=taken)[1]:
        for i in range(ca, ce):
            taken[i] = True
    prose = "".join(" " if taken[i] and blank[i] != "\n" else blank[i] for i in range(len(text)))
    for s, e in _sentences(prose, 0, len(prose)):
        unit = Unit(path, "sentence", s, e, prose[s:e], text[s:e], _line_of(text, s))
        unit.cited = bool(_CITES_RE.search(text[s:e]))
        unit.numbers = _numbers(prose[s:e], text[s:e], s)
        if unit.numbers or re.search(r"[A-Za-z]", unit.text):
            scan.units.append(unit)


def _captions(text, blank, path, a, b, scan, skip=None) -> tuple[list, list]:
    """Caption sentences as units, and the spans of the whole \\caption commands."""
    out, ranges = [], []
    for m in _CAPTION_RE.finditer(text, a, b):
        if skip and skip[m.start()]:
            continue
        brace = m.end() - 1
        end = _group_end(text, brace)
        ranges.append((m.start(), end))
        ca, ce = brace + 1, end - 1
        full = blank[ca:ce]
        for s, e in _sentences(blank, ca, ce):
            unit = Unit(path, "caption", s, e, blank[s:e], text[s:e], _line_of(text, s))
            unit.numbers = _numbers(blank[s:e], text[s:e], s)
            unit.layers = [("caption", full)]
            unit.cited = bool(_CITES_RE.search(text[s:e]))
            scan.units.append(unit)
            out.append(unit)
    return out, ranges


def _table_units(text, blank, path, a, b, caption, scan):
    rows = _tabular_cells(blank, a, b)
    headers: list[str] = []
    top: list[str] = []           # the first row of a table without a header: "Threshold & 0.3 & 0.5"
    for cells in rows:
        texts = [_clean(blank[s:e]) for s, e in cells]
        if not any(texts):
            continue
        nums = [_numbers(blank[s:e], text[s:e], s) for s, e in cells]
        if not any(nums[1:]) and not headers:
            headers = texts
            continue
        if not any(nums[1:]):
            # a second header row adds to the first (e.g. a units row)
            headers = [((headers[i] if i < len(headers) else "") + " " + t).strip() for i, t in enumerate(texts)]
            continue
        label = texts[0] if texts else ""
        top = top or texts
        for j, (s, e) in enumerate(cells):
            if not nums[j] or j == 0 and len(cells) > 1:
                continue
            head = headers[j] if j < len(headers) else ""
            unit = Unit(path, "cell", s, e, blank[s:e], text[s:e], _line_of(text, s), nums[j])
            unit.layers = [("cell", f"{label} {head}".strip()), ("header", head), ("row", label),
                           ("caption", caption)]
            unit.beside = [(h, t) for k, (h, t) in enumerate(zip(headers, texts)) if k != j]
            if not headers and top is not texts and j < len(top):
                unit.beside.append((top[0], top[j]))
            scan.units.append(unit)
