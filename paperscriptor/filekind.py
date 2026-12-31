"""What a text file of a project is: the paper, its supplement, a reply to reviewers, a review, a letter, slides or notes.

Only the paper needs a title, an abstract, a venue's sections and its limits. A file is told by what it says first and by
its name second: a paper that has its own title and abstract stays a paper, whatever the file is called."""

import posixpath
import re

PAPER, SUPPLEMENT, RESPONSE, REVIEW, LETTER, SLIDES = "paper", "supplement", "response", "review", "letter", "slides"
LATEX, TEXT, OTHER = "latex", "text", "other"
LABELS = {PAPER: "the paper", SUPPLEMENT: "a supplement", RESPONSE: "a reply to reviewers", REVIEW: "a review", LETTER: "a letter",
          SLIDES: "slides", LATEX: "a LaTeX file on its own", TEXT: "a text file", OTHER: "a data or support file"}
PROSE = (".txt", ".md", ".markdown", ".rst")
OPENING = 1500          # characters that show what a file is

_MATERIAL = (r"(?:(?:electronic|online)\s+)?(?:supplementa(?:ry|l)|supporting)\s+(?:online\s+)?"
             r"(?:materials?|information|info|documents?|files?|data|text|methods?|notes?|appendix|appendices|figures?|tables?|results?)")
# "Supplementary Material for X" and "X: Supplementary Material", but not "Supporting information systems in hospitals"
_SUPPLEMENT = re.compile(rf"^\W*(?:{_MATERIAL}|supplement|appendix|appendices)(?=\s*(?:$|[\n:.,;(–—-]|(?:for|to|of|accompanying)\b|[A-Z\d]\b))"
                         rf"|[\n:.(–—-]\s*(?:{_MATERIAL}|supplement|appendix)\W*(?:$|\n)", re.I)
_RESPONSE = re.compile(r"^\W*(?:(?:the|our|authors?['’]?s?|point[ -]by[ -]point|detailed)\s+)*(?:responses?|repl(?:y|ies)|answers?|rebuttal)\b"
                       r"[^\n.]{0,60}\b(?:reviewers?|referees?)\b|^\W*(?:authors?['’]?s?\s+)?rebuttal\b|^\W*point[ -]by[ -]point\b", re.I)
_REPLIES = re.compile(r"^\W*(?:(?:the|our|authors?['’]?s?)\s+)*(?:responses?|repl(?:y|ies)|answers?)\s+to\s+(?:the\s+)?(?:editors?|reviews?|comments)\b", re.I)
_REVIEW = re.compile(r"^\W*(?:peer\s+|meta[- ]?)?review\s*(?:$|\n|[:#]|\d|(?:of|for)\b)|^\W*(?:reviewer|referee)(?:\s+reports?|\s*[#:]?\s*\d|\s+comments)\b"
                     r"|\bcomments\s+(?:to|for)\s+(?:the\s+)?authors?\b", re.I)
_DEAR = re.compile(r"^(?:[^\n]*\n){0,12}\W*dear\s+(?:\w+\W+){0,3}?(?:editors?|editorial|prof|dr|sir|madam|colleagues?|chairs?)\b", re.I)
_S_NUMBERS = re.compile(r"\\renewcommand\s*\*?\{?\\the(?:figure|table|equation|section|page)\}?\s*\{\s*(?:\\\w+\s*\{?)?S")

_WORD = r"(?:^|[^a-z])"
_NAMES = (      # the first that fits. The name decides only when the text doesn't
    (RESPONSE, re.compile(_WORD + r"(?:rebuttal|(?:response|reply|answer)s?[\W_]*(?:to|letter|for)?[\W_]*(?:the[\W_]*)?(?:reviewer|referee|review|editor|letter)s?"
                                  r"|(?:author|our)s?[\W_]*(?:response|reply))")),
    (LETTER, re.compile(_WORD + r"cover[\W_]*letter")),
    (REVIEW, re.compile(r"(?<!literature)(?<!systematic)(?<!scoping)" + _WORD + r"(?:peer|meta)?(?:review(?!ed|[a-z]*[\W_]*(?:article|paper))|referee)")),
    (SUPPLEMENT, re.compile(r"supplementa(?:ry|l)(?![a-z])|supplement(?![a-z])|" + _WORD + r"(?:suppl?(?:mat)?|appendix|appendices)(?![a-z])|supporting[\W_]*info")),
)


def _bare(tex: str) -> str:
    """LaTeX without comments."""
    return re.sub(r"(?<!\\)%[^\n]*", "", tex)


def _braces(tex: str, brace: int) -> str:
    depth = 0
    for i in range(brace, len(tex)):
        if tex[i] in "{}" and (i == 0 or tex[i - 1] != "\\"):
            depth += 1 if tex[i] == "{" else -1
            if not depth:
                return tex[brace + 1:i]
    return ""


def _words(tex: str) -> str:
    """The words of a piece of LaTeX, with its line breaks."""
    tex = re.sub(r"\\(?:begin|end|vspace|hspace|label|date|author|thanks|includegraphics|input|include|setcounter|pagestyle|thispagestyle)\*?"
                 r"\s*(?:\[[^\]]*\])?\s*(?:\{[^{}]*\})*", " ", tex.replace("\\\\", "\n"))
    tex = re.sub(r"\\[a-zA-Z@]+\*?(?:\[[^\]]*\])?", " ", tex)
    return "\n".join(" ".join(row.split()) for row in re.sub(r"[{}~$]", " ", tex).split("\n") if row.strip())


def title(tex: str) -> str:
    """The words of the title, with its line breaks."""
    m = re.search(r"\\(?:icmltitle|[tT]itle)\s*(?:\[[^\]]*\])?\s*\{", tex)
    return _words(_braces(tex, m.end() - 1)) if m else ""


# an abstract in its environment or command, or under a heading, as in papers converted from Word
ABSTRACT_ENV = re.compile(r"\\begin\{(\w*abstract\*?)\}(.*?)\\end\{\1\}", re.S)
ABSTRACT_CMD = re.compile(r"\\abstract\s*\{")
ABSTRACT_HEAD = re.compile(r"\\(?:section|subsection|paragraph)\*?\s*\{\s*(?:\\\w+\s*\{?\s*)?abstract\s*[.:]?\s*\}+(.*?)"
                           r"(?=\\(?:section|subsection|paragraph|keywords|tableofcontents|newpage|clearpage)\b|\\begin\{(?:IEEE)?keywords?\}|\\end\{document\}|\Z)", re.S | re.I)


def _has_abstract(tex: str) -> bool:
    return any(p.search(tex) for p in (ABSTRACT_ENV, ABSTRACT_CMD, ABSTRACT_HEAD))


def is_document(tex: str) -> bool:
    return "\\documentclass" in _bare(tex)


def by_name(rel: str) -> str:
    """What the file's name says it is, or ""."""
    stem = posixpath.splitext(posixpath.basename(rel))[0]
    if re.search(r"(?:^|[\W_])SI(?:$|[\W_])", stem):         # Supporting Information; "si" can be anything
        return SUPPLEMENT
    stem = re.sub(r"(?<=[a-z])(?=[A-Z])", "_", stem).lower()
    return next((kind for kind, name in _NAMES if name.search(stem)), "")


def _by_opening(text: str) -> str:
    """What the first lines say it is, or ""."""
    for kind, says in ((RESPONSE, _RESPONSE), (RESPONSE, _REPLIES), (SUPPLEMENT, _SUPPLEMENT), (REVIEW, _REVIEW)):
        if says.search(text):
            return kind
    return ""


def of_document(rel: str, tex: str) -> str:
    """What a LaTeX document of its own (with \\documentclass) is. tex: with its \\input files in place, when known."""
    tex = _bare(tex)
    begin = tex.find("\\begin{document}")
    preamble, body = (tex[:begin], tex[begin:]) if begin >= 0 else (tex, "")
    m = re.search(r"\\documentclass\s*(?:\[[^\]]*\])?\s*\{([^}]*)\}", preamble)
    cls = m.group(1).strip().lower() if m else ""
    name, called = by_name(rel), title(tex)
    if "beamer" in cls:
        return SLIDES
    if called and _has_abstract(tex):          # a paper, unless its title says otherwise
        return RESPONSE if _RESPONSE.search(called) else SUPPLEMENT if _SUPPLEMENT.search(called) else PAPER
    if _has_abstract(tex) and name != SUPPLEMENT:
        return PAPER
    opening = _words(body[:3 * OPENING])[:OPENING]
    first = re.search(r"\\(?:chapter|part|section)\*?\s*(?:\[[^\]]*\])?\s*\{", body)
    heading = " ".join(_words(_braces(body, first.end() - 1)).split()) if first else ""
    for text in (called, heading, "\n".join(opening.split("\n")[:3])):
        if (kind := _by_opening(text)) and kind != REVIEW:      # "Review of ..." is also how a survey is called
            return kind
    if re.search(r"letter|lttr", cls) or _DEAR.search(opening):
        return RESPONSE if name == RESPONSE else LETTER
    if _S_NUMBERS.search(tex[:begin + first.start()] if first and begin >= 0 else tex):     # Figure S1 from the start on
        return SUPPLEMENT
    return name if name in (SUPPLEMENT, RESPONSE, LETTER) else PAPER


def of(rel: str, text: str) -> str:
    """What a file is, seen on its own. A .tex file without \\documentclass is a part of something: the caller knows of what."""
    ext = posixpath.splitext(rel.lower())[1]
    if ext in (".tex", ".ltx"):
        if is_document(text):
            return of_document(rel, text)
        name = by_name(rel)
        return _by_opening(_words(_bare(text)[:3 * OPENING])[:OPENING]) or ("" if name == REVIEW else name) or LATEX
    if ext not in PROSE:
        return OTHER
    opening = text.lstrip("\ufeff \t\r\n")[:OPENING]
    head = "\n".join([row for row in opening.split("\n") if row.strip()][:4])
    if kind := _by_opening(head):
        return kind
    if _DEAR.search(opening):
        return RESPONSE if by_name(rel) == RESPONSE else LETTER
    return REVIEW if _REVIEW.search(opening) else by_name(rel) or TEXT
