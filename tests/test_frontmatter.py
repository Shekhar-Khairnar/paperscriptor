"""The template's front matter survives every draft (no network, no LaTeX). Run: python tests/test_frontmatter.py"""
import io
import os
import sys
import tempfile
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from paperscriptor import config, frontmatter as fm, ingest, pipeline  # noqa: E402

MESSY = r"""\documentclass[12pt]{article}
\usepackage[margin=1in]{geometry}
\usepackage{booktabs,helvet}
\renewcommand{\baselinestretch}{1.5}
\setlength{\textwidth}{7in}
\setlength{\tabcolsep}{4pt}
\newcommand{\method}{SRA}
\title{\textbf{\LARGE Sparse \textit{Retrieval} Attention}}
\author{Anonymous Authors}
\begin{document}
\begin{abstract}
We propose \method{} \cite{x}.
\end{abstract}
\section{\textbf{Introduction}}
Body \textbf{stays bold} \cite{x}.
\bibliography{references}
\end{document}
"""
AUTHORS = fm.parse_authors("Ada Lovelace; Dept. of CS, Univ. of London, UK; ada@lon.example\n\n"
                           "- Alan Turing; Dept. of CS, Univ. of London, UK; alan_t@lon.example\n"
                           "Grace Hopper | Yale & Co | grace@yale.example\nSolo Name")
assert [a["name"] for a in AUTHORS] == ["Ada Lovelace", "Alan Turing", "Grace Hopper", "Solo Name"]
assert AUTHORS[0]["affiliation"] == "Dept. of CS, Univ. of London, UK" and AUTHORS[3]["email"] == ""


def balanced(text):
    return fm._group_end("{" + text + "}", 0) == len(text) + 2


def front(tex):
    return tex[:fm._body_start(tex)]


def template(name):
    with open(os.path.join(config.TEMPLATES_DIR, name, "template.tex"), encoding="utf-8") as f:
        return f.read()


# 1. Built-in templates: everything but title, abstract and safe additions is the template's
for name in ("iclr2025", "cvpr2025", "nature"):
    tpl = template(name)
    lock = fm.Lock(tpl)
    out, fixed = lock.apply(MESSY)
    for line in front(tpl).splitlines():
        if line.startswith((r"\documentclass", r"\usepackage", r"\author", r"\affil", r"\maketitle", r"\def", r"\input")):
            assert line in out, (name, line)
    assert r"{Sparse \textit{Retrieval} Attention}" in out and r"We propose \method{} \cite{x}." in out, out
    assert "geometry" not in out and "helvet" not in out and "baselinestretch" not in out and "textwidth" not in out
    assert "booktabs" in out and r"\newcommand{\method}{SRA}" in out and r"\setlength{\tabcolsep}{4pt}" in out
    assert r"\section{Introduction}" in out and r"\textbf{stays bold}" in out
    assert out.count(r"\begin{document}") == out.count(r"\maketitle") == 1
    assert fixed and lock.apply(out) == (out, []), (name, lock.apply(out)[1])     # a clean draft is left alone
    assert any("double-blind" in x for x in lock.check(out))

# 2. Authors go into each venue's own commands
IEEE = r"""\documentclass[conference]{IEEEtran}
\begin{document}
\title{Conference Paper Title}
\author{\IEEEauthorblockN{1\textsuperscript{st} Given Name}
\IEEEauthorblockA{City, Country}
\and
\IEEEauthorblockN{2nd}\IEEEauthorblockA{City}}
\maketitle
\begin{abstract}
This document is a model.
\end{abstract}
\begin{IEEEkeywords}
component, formatting
\end{IEEEkeywords}
\section{Introduction}
x
\end{document}"""
ACM = r"""\documentclass[sigconf]{acmart}
\begin{document}
\title{The Name of the Title Is Hope}
\author{Ben Trovato}
\email{trovato@corporation.com}
\affiliation{%
  \institution{Institute}
  \country{USA}}
\renewcommand{\shortauthors}{Trovato et al.}
\begin{abstract}
A clear document.
\end{abstract}
\keywords{Do, Not}
\maketitle
\section{Introduction}
x
\end{document}"""
LNCS = r"""\documentclass[runningheads]{llncs}
\begin{document}
\title{Contribution Title}
\author{First Author\inst{1} \and Second Author\inst{2}}
\authorrunning{F. Author et al.}
\institute{Princeton \and Springer \email{lncs@springer.com}}
\maketitle
\begin{abstract}
The abstract.
\keywords{First keyword \and Second keyword.}
\end{abstract}
\section{First Section}
x
\end{document}"""
ELSEVIER = r"""\documentclass{elsarticle}
\begin{document}
\begin{frontmatter}
\title{Sample title}
\author[1]{Someone}
\ead{a@b.c}
\address[1]{Somewhere}
\begin{abstract}
Text.
\end{abstract}
\begin{keyword}
one \sep two
\end{keyword}
\end{frontmatter}
\section{Intro}
x
\end{document}"""
expect = {
    "iclr2025": [r"\texttt{ada@lon.example}", "\n\\And\nAlan Turing"],
    "nature": [r"\author*[1]{\fnm{Ada} \sur{Lovelace}}\email{ada@lon.example}", r"\affil[2]{\orgname{Yale \& Co}}"],
    "ieee": [r"\IEEEauthorblockN{Ada Lovelace}", r"UK \\ ada@lon.example}"],
    "acm": [r"\email{grace@yale.example}", r"\country{UK}", r"\renewcommand{\shortauthors}{Lovelace et al.}"],
    "lncs": [r"Alan Turing\inst{1}", r"\authorrunning{Lovelace et al.}", r"\keywords{First keyword \and Second keyword.}"],
    "elsevier": [r"\author[1]{Ada Lovelace}", r"\ead{ada@lon.example}", r"\address[2]{Yale \& Co}", r"\end{frontmatter}"],
}
for name, tpl in {"iclr2025": template("iclr2025"), "nature": template("nature"), "ieee": IEEE, "acm": ACM, "lncs": LNCS,
                  "elsevier": ELSEVIER}.items():
    lock = fm.Lock(tpl, AUTHORS)
    out, _ = lock.apply(MESSY)
    for want in expect[name] + [r"alan\_t@lon.example", "Solo", r"Yale \& Co", "Sparse", "We propose"]:
        assert want in out, (name, want, front(out))
    for gone in ("Trovato", "Princeton", "Given Name", "Ambitious", "Someone", "Contribution Title", "Sample title"):
        assert gone not in out, (name, gone)
    assert balanced(front(out)) and lock.filled and not lock.problems, name
    assert any("keywords" in x for x in lock.check(out)) == (name in ("ieee", "acm", "lncs", "elsevier")), (name, lock.check(out))
assert any("iclrfinalcopy" in x for x in fm.Lock(template("iclr2025"), AUTHORS).check(template("iclr2025")))

# 3. ICML: the title sits in \twocolumn[...]; its authors can't be written by code, which is said
ICML = r"""\documentclass{article}
\usepackage{icml2025}
\icmltitlerunning{Short}
\begin{document}
\twocolumn[
\icmltitle{Submission and Formatting Instructions}
\begin{icmlauthorlist}
\icmlauthor{First Last}{yyy}
\end{icmlauthorlist}
\icmlaffiliation{yyy}{Somewhere}
\vskip 0.3in
]
\printAffiliationsAndNotice{}
\begin{abstract}
Sample.
\end{abstract}
\section{Intro}
x
\end{document}"""
lock = fm.Lock(ICML, AUTHORS)
out, _ = lock.apply(MESSY)
assert r"\icmltitle{Sparse \textit{Retrieval} Attention}" in out and "\n]\n" in out and "We propose" in out, out
assert lock.problems and "First Last" in out

# 4. Nothing the draft wrote is lost: abstract in an \input file, prose and figures before the first section
KIT = "\\documentclass{article}\n\\begin{document}\n\\title{T}\n\\maketitle\n\\input{sec/0_abstract}\n\\end{document}"
assert "We propose" in fm.Lock(KIT).apply(MESSY)[0]
LEAD = MESSY.replace(r"\section{\textbf{Intro", "Clinical notes are long and hard to read for models \\cite{a}, so we study a "
                     "simple retrieval idea here.\n\\begin{figure}\\includegraphics{f}\\end{figure}\n\\section{\\textbf{Intro")
out = fm.Lock(template("nature")).apply(LEAD)[0]
assert r"for models \cite{a}, so we study" in out and out.count(r"\includegraphics{f}") == 1
SAMPLE = IEEE.replace(r"\section{Introduction}", "This sample text explains how to use the kit and it must not stay in "
                      "the paper at all.\n\\section{Introduction}")
assert "sample text explains" not in fm.Lock(SAMPLE).apply(MESSY)[0]
no_sections = "\\documentclass{article}\\begin{document}Hi\\end{document}"
assert fm.Lock(IEEE).apply(no_sections) == (no_sections, [])

# 5. Rules: typesetting goes, everything else stays
rules = fm.layout_free("# Rules\n* 8 pages max, 10pt Times, double-blind\n* Title in Times 14-point boldface. Capitalize nouns.\n"
                       "### Type style\nUse Times 8-point type.\n### Figures\nLabel the axes.\n")
assert "8 pages max, double-blind" in rules and "Capitalize nouns." in rules and "Label the axes." in rules
assert "Times" not in rules and "14-point" not in rules and "Type style" not in rules and "class and style files" in rules

# 6. Uploaded kits: the sample beats the how-to, and class files outside its folder are kept
buf = io.BytesIO()
with zipfile.ZipFile(buf, "w") as z:
    z.writestr("kit/doc/HOWTO.tex", IEEE)
    z.writestr("kit/latex/sample-conf.tex", IEEE)
    z.writestr("kit/styles/venue.sty", "% style")
dest = tempfile.mkdtemp()
main, others = ingest.build_custom_template([("kit.zip", buf.getvalue())], "", dest)
assert main == "sample-conf.tex" and others == ["doc/HOWTO.tex"], (main, others)
assert os.path.exists(os.path.join(dest, "venue.sty"))

# 7. The result reaches TODO.md
todo = pipeline.author_todo_md("x", {}, {"open": ["Keywords are samples."], "repaired": ["put back \\maketitle"]})
assert "- [ ] Keywords are samples." in todo and "- put back \\maketitle" in todo

# 8. What the draft defines for its own text: kept, or named when it is left out
OWN = r"""\documentclass{article}
\usepackage{amsthm}
\newtheorem{theorem}{Theorem}[section]
\newenvironment{keyfact}{\begin{quote}}{\end{quote}}
\begin{document}
\title{My title}
\author{Anonymous}
\maketitle
\section{Introduction}
x
\end{document}"""


def drafted(tpl, *preamble):
    return tpl.replace("\\begin{document}", "\n".join(preamble) + "\n\\begin{document}", 1).replace("My title", "Real title")


def test_own_commands_stay():
    lines = [r"\DeclarePairedDelimiter{\abs}{\lvert}{\rvert}", r"\DeclarePairedDelimiter\norm{\lVert}{\rVert}",
             r"\NewDocumentCommand{\R}{}{\mathbb{R}}", r"\NewDocumentCommand\grad{m}{\nabla #1}",
             r"\DeclareRobustCommand{\model}{NetX}", r"\DeclareRobustCommand\modelb[1]{NetY #1}",
             r"\tikzset{box/.style={draw}}", r"\lstset{basicstyle=\ttfamily}", r"\setlength\tabcolsep{4pt}",
             r"\newlength\gap", r"\newif\ifdraft"]
    for name in ("iclr2025", "cvpr2025", "nature"):
        tpl = template(name)
        lock = fm.Lock(tpl)
        out, fixed = lock.apply(drafted(tpl, *lines))
        for line in lines:
            assert line in front(out), (name, line)
        assert not fixed and lock.apply(out) == (out, []), (name, fixed)
    out, _ = fm.Lock(OWN).apply(drafted(OWN, r"\DeclareRobustCommand{\section}{\bfseries}", r"\setlength\textwidth{7in}"))
    assert "bfseries" not in out and "textwidth" not in out     # the layout is still the template's


def test_left_out_commands_are_named():
    out, fixed = fm.Lock(OWN).apply(drafted(OWN, r"\strangecommand{\foo}{bar}"))
    assert "strangecommand" not in out and any(r"\strangecommand" in f and "main.tex" in f for f in fixed), fixed
    assert fm.Lock(OWN).apply(drafted(OWN))[1] == []


def test_nothing_is_defined_twice():
    out, fixed = fm.Lock(OWN).apply(drafted(OWN, r"\newtheorem{theorem}{Theorem}", r"\newtheorem{lemma}[theorem]{Lemma}",
                                            r"\newenvironment{keyfact}{\begin{quote}\itshape}{\end{quote}}"))
    assert out.count(r"\newtheorem{theorem}") == out.count(r"\newenvironment{keyfact}") == 1, out
    assert r"\newtheorem{theorem}{Theorem}[section]" in out and r"\newtheorem{lemma}[theorem]{Lemma}" in out
    assert any("theorem" in f and "keyfact" in f for f in fixed), fixed


def test_comments_are_not_the_body():
    note = "% Use \\section{...} for headings, \\begin{document} comes first\n"
    kit = "% before \\begin{document}\n" + OWN.replace("\\title{My", note + "\\title{My")
    for draft in (kit.replace("My title", "Real title"), OWN.replace("My title", "Real title")):
        out, _ = fm.Lock(kit, AUTHORS[:1]).apply(draft)
        body = out[out.index("\n\\begin{document}"):]
        assert out.count("\\maketitle") == out.count("\\title{Real title}") == 1 and "Ada Lovelace" in body, out
        assert "\n\\section{...}" not in out and note in out, out
        assert body.index("\\title") < body.index("\\maketitle") < body.index("\\section{Introduction}")
    out, _ = fm.Lock(kit).apply(drafted(OWN, r"\newcommand{\mine}{x}"))
    assert out.index(r"\newcommand{\mine}") > out.index("\\documentclass"), out


def test_escaped_characters_stay_escaped():
    for typed, want in ((r"Math \& Physics, R&D", r"Math \& Physics, R\&D"), (r"50\% _x", r"50\% \_x"),
                        (r"G\"odel \\& Co", r"G\"odel \\\& Co")):
        assert fm._esc(typed) == want, fm._esc(typed)
    block = fm.render_authors(fm.parse_authors(r"Ada; Math \& Physics; ada_l@x.org"), "generic") or ""
    assert r"Math \& Physics" in block and r"\\&" not in block, block


failed = []
for name, test in list(globals().items()):
    if name.startswith("test_"):
        try:
            test()
        except Exception as e:   # noqa: BLE001 (every test runs, so one failure doesn't hide the next)
            failed.append(name)
            print(f"FAIL {name}: {type(e).__name__}: {str(e)[:400]}")
assert not failed, failed
print("ALL FRONT MATTER TESTS PASSED")
