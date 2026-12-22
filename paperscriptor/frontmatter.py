"""The template's front matter stays the template's: code keeps it, not the model.

Every writing step returns the whole .tex file, and a model (a small local one most of all) may rewrite the preamble,
bold or resize the title, drop \\maketitle, or replace the author block. The class and style files already set fonts,
sizes and the title layout, so none of that is the model's job. `Lock` rebuilds the front of each draft from the
template and takes only the title text, the abstract, the keywords and safe additions (packages the text needs, its
own macros) from the model. Authors come from the author, never from the model; with no authors given the template's
own block stays (the placeholder, right for a double-blind submission)."""
from __future__ import annotations

import re

AUTHOR_CMDS = {
    "author", "authors", "affiliation", "affil", "institution", "email", "ead", "address", "institute",
    "authorrunning", "orcid", "IEEEauthorblockN", "IEEEauthorblockA", "authornote", "additionalaffiliation",
    "correspondingauthor", "corres", "icmlauthor", "icmlaffiliation", "icmlcorrespondingauthor",
}
AUTHOR_ENVS = {"icmlauthorlist", "authors"}
KEYWORD_CMDS, KEYWORD_ENVS = {"keywords", "keyword", "icmlkeywords"}, {"IEEEkeywords", "keyword", "keywords"}
AND_STYLES = re.compile(r"\b(iclr|neurips|nips|colm|acl|emnlp|naacl|aaai)", re.I)
TITLE_CMDS = {"title", "icmltitle"}
CONTAINERS = {"document", "frontmatter"}   # read through these: the title block is inside (Elsevier)

# packages that change fonts, page size, margins or spacing: the class decides these
BLOCKED_PKGS = {
    "geometry", "fullpage", "a4wide", "a4", "vmargin", "times", "mathptmx", "newtxtext", "newtxmath", "txfonts",
    "helvet", "lmodern", "fontspec", "mathpazo", "palatino", "charter", "kpfonts", "libertine", "libertinus",
    "tgtermes", "tgheros", "sourcesanspro", "titlesec", "sectsty", "titling", "setspace", "parskip", "anyfontsize",
    "fancyhdr", "multicol", "lineno", "authblk",
}
# lengths that set the page; a draft may still tune its own tables (\tabcolsep, \arraystretch)
PAGE_LENGTHS = {
    "textwidth", "textheight", "oddsidemargin", "evensidemargin", "topmargin", "headheight", "headsep", "footskip",
    "columnsep", "parindent", "parskip", "baselineskip", "marginparwidth", "voffset", "hoffset", "paperwidth",
    "paperheight", "linewidth", "columnwidth", "topskip",
}
# commands a draft may add to the preamble (its own macros, theorem styles, colours, package settings)
SAFE_CMDS = {
    "usepackage", "RequirePackage", "newcommand", "renewcommand", "providecommand", "DeclareMathOperator", "def",
    "let", "newtheorem", "theoremstyle", "newenvironment", "renewenvironment", "usetikzlibrary", "pgfplotsset",
    "definecolor", "colorlet", "graphicspath", "sisetup", "hypersetup", "captionsetup", "newcolumntype",
    "DeclareMathAlphabet", "newcounter", "newlength", "crefname", "Crefname", "newacronym", "makeatletter",
    "makeatother", "SetKwInput", "SetKw", "algnewcommand", "algrenewcommand", "newif", "setlength", "addtolength",
    "DeclareRobustCommand", "NewDocumentCommand", "RenewDocumentCommand", "ProvideDocumentCommand",
    "DeclareDocumentCommand", "NewDocumentEnvironment", "DeclarePairedDelimiter", "DeclarePairedDelimiterX",
    "mathtoolsset", "tikzset", "lstset", "lstdefinestyle", "tcbset", "tcbuselibrary", "newtcolorbox", "newsavebox",
}
# their first argument is a command, and it may stand without braces: \newcommand\name{...}, \setlength\tabcolsep{4pt}
NAMES_A_COMMAND = {
    "newcommand", "renewcommand", "providecommand", "DeclareMathOperator", "DeclareRobustCommand", "NewDocumentCommand",
    "RenewDocumentCommand", "ProvideDocumentCommand", "DeclareDocumentCommand", "DeclarePairedDelimiter",
    "DeclarePairedDelimiterX", "setlength", "addtolength", "newlength", "newif", "newsavebox",
}
# what a draft may not redefine: the page, the fonts and the title block
LAYOUT_TARGETS = {
    "baselinestretch", "familydefault", "rmdefault", "sfdefault", "ttdefault", "normalsize", "small", "footnotesize",
    "large", "Large", "LARGE", "huge", "Huge", "maketitle", "title", "author", "section", "subsection",
    "subsubsection", "paragraph", "thepage", "and", "And", "AND",
}
TITLE_STYLE = ("textbf", "bfseries", "bf", "large", "Large", "LARGE", "huge", "Huge", "small", "normalsize",
               "selectfont", "centering", "sffamily", "rmfamily", "scshape", "mdseries", "MakeUppercase", "uppercase",
               "textsc", "textsf", "fontsize", "fontfamily", "color", "textcolor", "boldmath", "vspace", "hspace")
PLACEHOLDER_TITLES = {"", "my title", "article title", "title", "paper title", "your title here", "title of the paper"}


# --------------------------------------------------------------------------- #
# Reading LaTeX: groups, commands, environments
# --------------------------------------------------------------------------- #
def _group_end(s: str, i: int) -> int:
    """s[i] is '{' or '['; the index just after its matching close, or -1. Skips escapes and comments."""
    close = "}" if s[i] == "{" else "]"
    depth, n, j = 0, len(s), i
    while j < n:
        c = s[j]
        if c == "\\":
            j += 2
            continue
        if c == "%":
            k = s.find("\n", j)
            j = n if k < 0 else k + 1
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if close == "}" and depth == 0:
                return j + 1
            if depth < 0:
                return -1
        elif c == "]" and close == "]" and depth == 0:
            return j + 1
        j += 1
    return -1


def _args_end(s: str, j: int) -> int:
    """Past the star and the [..]/{..} arguments that follow a command name at j (spaces allowed between)."""
    if j < len(s) and s[j] == "*":
        j += 1
    while True:
        k = j
        while k < len(s) and s[k] in " \t":
            k += 1
        if k < len(s) and s[k] in "{[":
            end = _group_end(s, k)
            if end < 0:
                return j
            j = end
        else:
            return j


def tokens(s: str) -> list[dict]:
    """Split LaTeX into top-level pieces: {kind: cmd|env|comment|text, name, start, end}."""
    out: list[dict] = []
    i, n = 0, len(s)
    while i < n:
        c = s[i]
        if c == "%":
            k = s.find("\n", i)
            end = n if k < 0 else k + 1
            out.append({"kind": "comment", "name": "", "start": i, "end": end})
            i = end
        elif c == "\\":
            m = re.match(r"\\begin\s*\{([^}]+)\}", s[i:])
            if m:
                env = m.group(1)
                depth, kind = 0, "env"
                pat = re.compile(r"\\(begin|end)\s*\{" + re.escape(env) + r"\}")
                end = i + m.end()  # no \end here (\begin{document} in the front matter): the \begin alone
                if env not in CONTAINERS:
                    for hit in pat.finditer(s, i):
                        depth += 1 if hit.group(1) == "begin" else -1
                        if depth == 0:
                            end = hit.end()
                            break
                if end == i + m.end():
                    kind = "begin"
                out.append({"kind": kind, "name": env, "start": i, "end": end})
                i = end
                continue
            m = re.match(r"\\([A-Za-z@]+|.)", s[i:])
            if not m:
                out.append({"kind": "text", "name": "", "start": i, "end": i + 1})
                i += 1
                continue
            name = m.group(1)
            j = i + m.end()
            if name == "twocolumn" and s[j:j + 1] == "[":  # ICML's title block is inside the brackets
                out.append({"kind": "begin", "name": name, "start": i, "end": j + 1})
                i = j + 1
                continue
            if name in ("def",):  # \def\name#1{...}
                mm = re.match(r"\s*\\[A-Za-z@]+[^{]*", s[j:])
                if mm:
                    j += mm.end()
            elif name in ("let",):
                mm = re.match(r"\s*\\[A-Za-z@]+\s*=?\s*\\[A-Za-z@]+", s[j:])
                if mm:
                    j += mm.end()
            elif name in NAMES_A_COMMAND:
                mm = re.match(r"\*?\s*\\[A-Za-z@]+", s[j:])  # \newcommand\name{...} without braces
                if mm:
                    j += mm.end()
            end = _args_end(s, j) if name.isalpha() or "@" in name else j
            out.append({"kind": "cmd", "name": name, "start": i, "end": end})
            i = end
        else:
            end = i + 1
            while end < n and s[end] not in "\\%":
                end += 1
            out.append({"kind": "text", "name": "", "start": i, "end": end})
            i = end
    for t in out:
        t["text"] = s[t["start"]:t["end"]]
    return out


def _last_arg(text: str) -> tuple[int, int] | None:
    """(start, end) of the content of the last {..} argument of a command's text."""
    spans, j = [], 0
    while True:
        k = text.find("{", j)
        if k < 0:
            break
        end = _group_end(text, k)
        if end < 0:
            break
        spans.append((k + 1, end - 1))
        j = end
    return spans[-1] if spans else None


def _opt_arg(text: str) -> str | None:
    m = re.match(r"\\[A-Za-z]+\*?\s*", text)
    if m and text[m.end():m.end() + 1] == "[":
        end = _group_end(text, m.end())
        if end > 0:
            return text[m.end() + 1:end - 1]
    return None


def _doc_start(s: str) -> int:
    """Where \\begin{document} is, not counting one in a comment, or -1."""
    return _uncommented(s).find("\\begin{document}")


def _uncommented(s: str) -> str:
    """The text with its comments blanked out, every other character at its own place."""
    return re.sub(r"\\.|%[^\n]*", lambda m: m.group(0) if m.group(0)[0] == "\\" else " " * len(m.group(0)), s)


def _body_start(s: str) -> int:
    """Where the body begins: the first section-level command (or \\input) after \\begin{document}."""
    s = _uncommented(s)
    b = s.find("\\begin{document}")
    if b < 0:
        return -1
    m = re.compile(r"\\(section|chapter|part)\*?\s*[\[{]|\\(input|include)\s*\{|\\end\{document\}").search(s, b)
    return m.start() if m else len(s)


def _has_body(s: str) -> bool:
    s = _uncommented(s)
    b = s.find("\\begin{document}")
    return b >= 0 and bool(re.compile(r"\\(section|chapter|part)\*?\s*[\[{]|\\(input|include)\s*\{").search(s, b))


def _defined_name(t: dict) -> str | None:
    """What a command defines or sets: a command, a length, a theorem or an environment (LaTeX keeps them all in one
    list of names)."""
    m = re.match(r"\\(?:" + "|".join(NAMES_A_COMMAND) + r"|def|let)\*?\s*\{?\s*\\([A-Za-z@]+)", t["text"]) \
        or re.match(r"\\(?:newtheorem|(?:re)?newenvironment|NewDocumentEnvironment|newtcolorbox)\*?\s*(?:\[[^\]]*\]\s*)?"
                    r"\{\s*([^{}\s]+)\s*\}", t["text"])
    return m.group(1) if m else None


def _packages(text: str) -> list[str]:
    m = re.match(r"\\(?:usepackage|RequirePackage)\s*(\[[^\]]*\])?\s*\{([^}]*)\}", text)
    return [p.strip() for p in m.group(2).split(",") if p.strip()] if m else []


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"(?<!\\)%.*", "", text)).strip()


# --------------------------------------------------------------------------- #
# The parts the model writes: title, abstract, keywords
# --------------------------------------------------------------------------- #
def clean_title(title: str) -> tuple[str, list[str]]:
    """The title text without the formatting a model adds (bold, sizes, fonts, colours). Returns (text, removed)."""
    removed, t = [], title
    for _ in range(4):
        before = t
        for name in TITLE_STYLE:
            pat = re.compile(r"\\" + name + r"(?![A-Za-z])\s*")
            for m in list(pat.finditer(t))[::-1]:
                j = m.end()
                if name in ("fontsize",):  # two arguments, then \selectfont
                    end = _args_end(t, j)
                    t = t[:m.start()] + t[end:]
                elif name in ("textcolor",):  # {colour}{text} -> text
                    k = t.find("{", j)
                    end1 = _group_end(t, k) if k == j else -1
                    if end1 > 0 and end1 < len(t) and t[end1] == "{":
                        end2 = _group_end(t, end1)
                        t = t[:m.start()] + t[end1 + 1:end2 - 1] + t[end2:]
                    else:
                        continue
                elif name in ("color", "fontfamily", "vspace", "hspace"):
                    end = _args_end(t, j)
                    t = t[:m.start()] + t[end:]
                elif j < len(t) and t[j] == "{":  # \textbf{X} -> X
                    end = _group_end(t, j)
                    if end < 0:
                        continue
                    t = t[:m.start()] + t[j + 1:end - 1] + t[end:]
                else:  # a switch: \bfseries, \Large
                    t = t[:m.start()] + t[j:]
                if name not in removed:
                    removed.append(name)
        if t == before:
            break
    t = t.strip()
    while t.startswith("{") and _group_end(t, 0) == len(t):  # {X} -> X
        t = t[1:-1].strip()
    t = re.sub(r"(\\\\\s*)+$", "", t).strip()
    return t, removed


def clean_headings(body: str) -> tuple[str, int]:
    """Section headings without bold, sizes or fonts (the class styles them). Returns (body, headings changed)."""
    count = 0
    out, j = [], 0
    for m in re.finditer(r"\\(section|subsection|subsubsection|paragraph)\*?\s*(\[[^\]]*\])?\s*\{", body):
        k = m.end() - 1
        if k < j:
            continue
        end = _group_end(body, k)
        if end < 0:
            continue
        inner = body[k + 1:end - 1]
        text, removed = clean_title(inner)
        if removed and text:
            out.append(body[j:k + 1] + text + "}")
            count += 1
        else:
            out.append(body[j:end])
        j = end
    out.append(body[j:])
    return "".join(out), count


def _find(toks: list[dict], names: set, kind="cmd") -> dict | None:
    return next((t for t in toks if t["kind"] == kind and t["name"] in names), None)


def model_parts(tex: str) -> dict:
    """The title, abstract and keywords the model wrote (anywhere in its front matter)."""
    end = _body_start(tex)
    front = tex[:end] if end > 0 else tex
    toks = tokens(front)
    parts: dict = {}
    t = _find(toks, TITLE_CMDS)
    if t:
        span = _last_arg(t["text"])
        if span:
            parts["title"] = t["text"][span[0]:span[1]]
            parts["short_title"] = _opt_arg(t["text"])
    a = _find(toks, {"abstract"}, "env")
    if a:
        inner = re.sub(r"^\\begin\{abstract\}", "", a["text"])
        parts["abstract"] = re.sub(r"\\end\{abstract\}$", "", inner).strip("\n")
    else:
        a = _find(toks, {"abstract"})
        span = _last_arg(a["text"]) if a else None
        if a and span:
            parts["abstract"] = a["text"][span[0]:span[1]]
    k = _find(toks, KEYWORD_CMDS)
    span = _last_arg(k["text"]) if k else None
    if k and span:
        parts["keywords"] = k["text"][span[0]:span[1]]
    else:
        k = _find(toks, KEYWORD_ENVS, "env")
        if k:
            parts["keywords"] = re.sub(r"^\\begin\{[^}]+\}|\\end\{[^}]+\}$", "", k["text"]).strip("\n")
        elif parts.get("abstract"):  # LNCS: \keywords inside the abstract
            m = re.search(r"\\keywords?\s*\{", parts["abstract"])
            end = _group_end(parts["abstract"], m.end() - 1) if m else -1
            if m and end > 0:
                parts["keywords"] = parts["abstract"][m.end():end - 1]
    return parts


def _placeholder(text: str) -> bool:
    plain = re.sub(r"%.*", "", text or "")
    plain = re.sub(r"\s+", " ", plain).strip().lower().rstrip(".")
    return plain in PLACEHOLDER_TITLES or plain in {"abstract here", "summary paragraph here", "keyword1, keyword2",
                                                    "keyword1, keyword2, keyword3", "keywords"} \
        or "lorem ipsum" in plain


# --------------------------------------------------------------------------- #
# Authors
# --------------------------------------------------------------------------- #
def parse_authors(text: str) -> list[dict]:
    """One author per line: 'Name; Affiliation; email' (the affiliation and email may be left out)."""
    out = []
    for line in (text or "").splitlines():
        line = line.strip().strip("-*").strip()
        if not line:
            continue
        parts = [p.strip() for p in re.split(r"\s*[;|]\s*", line)]
        email = next((p for p in parts[1:] if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", p)), "")
        rest = [p for p in parts[1:] if p and p != email]
        out.append({"name": parts[0], "affiliation": ", ".join(rest), "email": email})
    return [a for a in out if a["name"]]


def _esc(text: str) -> str:
    """Special characters made safe. One the author already escaped (\\&), and accents, stay as they are."""
    return re.sub(r"\\.|[&%#_$]", lambda m: m.group(0) if m.group(0)[0] == "\\" else "\\" + m.group(0), text or "")


def author_style(block: str) -> str:
    if "IEEEauthorblock" in block:
        return "ieee"
    if "\\fnm" in block or "\\orgname" in block or ("\\affil" in block and "\\author*" in block):
        return "springer"
    if "\\institution" in block:
        return "acm"
    if "\\institute" in block:
        return "lncs"
    if "\\ead" in block:
        return "elsevier"
    if "icmlauthor" in block:
        return "icml"
    return "generic"


def render_authors(authors: list[dict], style: str, block: str = "") -> str | None:
    """The author block in the template's own commands, or None for a style this can't write."""
    if not authors:
        return None
    affs: list[str] = []
    for a in authors:
        if a["affiliation"] and a["affiliation"] not in affs:
            affs.append(a["affiliation"])
    num = {aff: i for i, aff in enumerate(affs, 1)}
    if style == "ieee":
        parts = []
        for a in authors:
            lines = [_esc(x) for x in a["affiliation"].split(", ") if x] if a["affiliation"] else []
            if a["email"]:
                lines.append(_esc(a["email"]))
            info = " \\\\ ".join(lines)
            parts.append(f"\\IEEEauthorblockN{{{_esc(a['name'])}}}\n\\IEEEauthorblockA{{{info}}}")
        return "\\author{" + "\n\\and\n".join(parts) + "}"
    if style == "acm":
        out = []
        for a in authors:
            bits = [x.strip() for x in a["affiliation"].split(",") if x.strip()]
            country = bits.pop() if len(bits) > 1 else ""
            aff = f"  \\institution{{{_esc(', '.join(bits) or a['affiliation'])}}}\n"
            aff += f"  \\country{{{_esc(country)}}}\n" if country else "  \\country{}\n"
            out.append(f"\\author{{{_esc(a['name'])}}}\n" + (f"\\email{{{_esc(a['email'])}}}\n" if a["email"] else "")
                       + "\\affiliation{\n" + aff + "}")
        return "\n".join(out)
    if style == "lncs":
        names = " \\and ".join(_esc(a["name"]) + (f"\\inst{{{num[a['affiliation']]}}}" if a["affiliation"] and len(affs) > 1 else "")
                               for a in authors)
        insts = []
        for aff in affs or [""]:
            mails = [a["email"] for a in authors if a["affiliation"] == aff and a["email"]]
            insts.append(_esc(aff) + ("\\\\\n\\email{" + _esc(", ".join(mails)) + "}" if mails else ""))
        head = f"\\author{{{names}}}\n"
        if "\\authorrunning" in block:
            last = [a["name"].split()[-1] for a in authors]
            head += f"\\authorrunning{{{_esc(last[0] + ' et al.' if len(last) > 2 else ' and '.join(last))}}}\n"
        return head + "\\institute{" + " \\and\n".join(insts) + "}"
    if style == "springer":
        rows = []
        for i, a in enumerate(authors):
            first, _, last = a["name"].rpartition(" ")
            n = num.get(a["affiliation"])
            ref = f"[{n}]" if n else ""
            rows.append(f"\\author{'*' if i == 0 else ''}{ref}{{\\fnm{{{_esc(first or last)}}}"
                       + (f" \\sur{{{_esc(last)}}}" if first else "") + "}"
                       + (f"\\email{{{_esc(a['email'])}}}" if a["email"] else ""))
        first_aff = num.get(authors[0]["affiliation"])
        for aff, n in num.items():
            rows.append(f"\\affil{'*' if n == first_aff else ''}[{n}]{{\\orgname{{{_esc(aff)}}}}}")
        return "\n".join(rows)
    if style == "elsevier":
        out = []
        for a in authors:
            n = num.get(a["affiliation"])
            out.append(f"\\author{f'[{n}]' if n else ''}{{{_esc(a['name'])}}}" + (f"\n\\ead{{{_esc(a['email'])}}}" if a["email"] else ""))
        for aff, n in num.items():
            out.append(f"\\affiliation[{n}]{{organization={{{_esc(aff)}}}}}" if "organization=" in block
                       else f"\\address[{n}]{{{_esc(aff)}}}")
        return "\n".join(out)
    if style == "generic":
        sep = "\n\\And\n" if "\\And" in block else "\n\\and\n"
        people = []
        for a in authors:
            lines = [_esc(a["name"])] + ([_esc(a["affiliation"])] if a["affiliation"] else []) \
                + ([f"\\texttt{{{_esc(a['email'])}}}"] if a["email"] else [])
            people.append("\\\\\n".join(lines))
        return "\\author{" + sep.join(people) + "\n}"
    return None


def _structural(t: dict) -> bool:
    """A piece of the title block (not the preamble, not the text)."""
    if t["kind"] == "cmd":
        return t["name"] in ({"maketitle", "abstract", "printAffiliationsAndNotice"} | TITLE_CMDS | AUTHOR_CMDS | KEYWORD_CMDS)
    return t["kind"] == "env" and t["name"] in ({"abstract"} | AUTHOR_ENVS | KEYWORD_ENVS)


def _without_sample_prose(toks: list[dict]) -> list[dict]:
    """The template's pieces without sample text between its title block and its first section."""
    doc = next((i for i, t in enumerate(toks) if t["kind"] == "begin" and t["name"] == "document"), len(toks))
    last = max((i for i, t in enumerate(toks) if i > doc and _structural(t)), default=doc)
    lead = toks[last + 1:]
    words = re.findall(r"[A-Za-z]{2,}", " ".join(t["text"] for t in lead if t["kind"] == "text"))
    if len(words) < 12:
        return toks
    return toks[:last + 1] + [{"kind": "text", "name": "", "start": 0, "end": 0, "text": "\n\n"}] + \
        [t for t in lead if t["kind"] in ("comment", "begin") or t["name"] in SAFE_CMDS | {"end"}]


def _author_runs(toks: list[dict]) -> list[list[int]]:
    """Index runs of author tokens (with the blank text and comments between them)."""
    runs: list[list[int]] = []
    cur: list[int] = []
    gap: list[int] = []
    for i, t in enumerate(toks):
        is_author = (t["kind"] == "cmd" and t["name"] in AUTHOR_CMDS) or (t["kind"] == "env" and t["name"] in AUTHOR_ENVS)
        if is_author:
            cur += gap + [i]
            gap = []
        elif cur and (t["kind"] == "comment" or (t["kind"] == "text" and not t["text"].strip())):
            gap.append(i)
        elif cur:
            runs.append(cur)
            cur, gap = [], []
    if cur:
        runs.append(cur)
    return runs


# --------------------------------------------------------------------------- #
# The lock
# --------------------------------------------------------------------------- #
class Lock:
    """Keeps a template's front matter through every step that rewrites the paper."""

    def __init__(self, template_tex: str, authors: list[dict] | None = None):
        self.authors = authors or []
        self.notes: list[str] = []        # every repair, in order, without repeats
        self.problems: list[str] = []     # what code could not settle
        self.filled = ""                  # how the authors went in, for the log
        self.template = template_tex
        self.ok = "\\begin{document}" in template_tex and _body_start(template_tex) > 0
        if self.ok and self.authors:
            self.template = self._fill_authors(template_tex)

    # -- authors, once, in the template itself (so the outline and every step see them) --
    def _fill_authors(self, tex: str) -> str:
        end = _body_start(tex)
        front, rest = tex[:end], tex[end:]
        toks = tokens(front)
        runs = _author_runs(toks)
        if not runs:
            self.problems.append("The template has no author block that PaperScriptor recognises: add the authors "
                                 "to main.tex by hand.")
            return tex
        block = "".join(toks[i]["text"] for run in runs for i in run)
        style = author_style(block)
        if AND_STYLES.search(" ".join(p for t in toks for p in _packages(t["text"]))):
            block += "\\And"   # these styles lay authors out with \\And, whatever the sample block shows
        text = render_authors(self.authors, style, block)
        if text is None:
            self.problems.append(f"The template's author commands ({style}) can't be filled in automatically: add the "
                                 "authors to main.tex by hand, in the template's own commands.")
            return tex
        first = runs[0]
        out, skip = [], {i for run in runs for i in run}
        for i, t in enumerate(toks):
            if i == first[0]:
                out.append(text)
            if i not in skip:
                out.append(t["text"])
        self.filled = f"Authors: {len(self.authors)} filled in with the template's own commands ({style} style)"
        front = "".join(out)
        m = re.search(r"\\renewcommand\s*\{?\\shortauthors\}?\s*\{", front)  # ACM's running head
        if m:
            end = _group_end(front, m.end() - 1)
            if end > 0:
                last = [a["name"].split()[-1] for a in self.authors]
                short = last[0] + " et al." if len(last) > 2 else " and ".join(last)
                front = front[:m.end()] + _esc(short) + front[end - 1:]
        return front + rest

    def _note(self, text: str):
        if text not in self.notes:
            self.notes.append(text)

    def apply(self, tex: str) -> tuple[str, list[str]]:
        """The draft with the template's front matter put back. Returns (tex, what was repaired in this draft)."""
        if not self.ok or not _has_body(tex):  # no sections: front and body can't be told apart safely
            return tex, []
        m_end = _body_start(tex)
        t_end = _body_start(self.template)
        m_front, body = tex[:m_end], tex[m_end:]
        t_front = self.template[:t_end]
        parts = model_parts(tex)
        fixed: list[str] = []

        t_toks, m_toks = tokens(t_front), tokens(m_front)
        t_toks = _without_sample_prose(t_toks)
        out = []
        for t in t_toks:
            text = t["text"]
            if t["kind"] == "cmd" and t["name"] in TITLE_CMDS and parts.get("title") is not None:
                title, removed = clean_title(parts["title"])
                if removed:
                    fixed.append("removed formatting from the title (" + ", ".join("\\" + r for r in removed) + ")")
                if title and not _placeholder(title):
                    opt = parts.get("short_title")
                    head = f"\\{t['name']}"
                    text = f"{head}[{opt}]{{{title}}}" if opt and not _placeholder(opt) else f"{head}{{{title}}}"
            elif t["kind"] == "env" and t["name"] == "abstract" and parts.get("abstract"):
                abstract = parts["abstract"].strip("\n")
                kw = re.search(r"\\keywords?\s*\{", text)  # LNCS keeps \keywords inside the abstract
                if kw and not re.search(r"\\keywords?\s*\{", abstract):
                    end = _group_end(text, kw.end() - 1)
                    cmd = text[kw.start():end] if end > 0 else ""
                    if cmd and parts.get("keywords"):
                        cmd = cmd[:kw.end() - kw.start()] + parts["keywords"].strip() + "}"
                    abstract += "\n" + cmd
                text = "\\begin{abstract}\n" + abstract + "\n\\end{abstract}"
            elif t["kind"] == "cmd" and t["name"] == "abstract" and parts.get("abstract"):
                span = _last_arg(text)
                if span:
                    text = text[:span[0]] + parts["abstract"].strip() + text[span[1]:]
            elif t["kind"] == "cmd" and t["name"] in KEYWORD_CMDS and parts.get("keywords"):
                span = _last_arg(text)
                if span:
                    text = text[:span[0]] + parts["keywords"].strip() + text[span[1]:]
            elif t["kind"] == "env" and t["name"] in KEYWORD_ENVS and parts.get("keywords"):
                text = f"\\begin{{{t['name']}}}\n" + parts["keywords"].strip("\n") + f"\n\\end{{{t['name']}}}"
            out.append(text)
        new_front = "".join(out)

        # what the template sets and the draft lost
        t_norm = {_norm(t["text"]) for t in t_toks if t["kind"] in ("cmd", "env")}
        dc_t = _find(t_toks, {"documentclass"})
        dc_m = _find(m_toks, {"documentclass"})
        if dc_t and dc_m and _norm(dc_t["text"]) != _norm(dc_m["text"]):
            fixed.append("put back the template's \\documentclass line")
        t_pkgs = {p for t in t_toks if t["kind"] == "cmd" for p in _packages(t["text"])}
        m_pkgs = {p for t in m_toks if t["kind"] == "cmd" for p in _packages(t["text"])}
        if t_pkgs - m_pkgs:
            fixed.append("put back the template's packages (" + ", ".join(sorted(t_pkgs - m_pkgs)) + ")")
        if _find(t_toks, {"maketitle"}) and not _find(m_toks, {"maketitle"}):
            fixed.append("put back \\maketitle")
        t_auth = "".join(t_toks[i]["text"] for run in _author_runs(t_toks) for i in run)
        m_auth = "".join(m_toks[i]["text"] for run in _author_runs(m_toks) for i in run)
        if _norm(t_auth) and _norm(t_auth) != _norm(m_auth):
            fixed.append("put back the author block" + (" (from the Authors box)" if self.authors else " of the template"))

        # what the draft adds: keep its own macros and the packages the text needs, drop layout changes
        t_defined = {_defined_name(t) for t in t_toks if t["kind"] == "cmd"} - {None}
        t_names = {t["name"] for t in t_toks}
        pre_extra, head_extra, dropped, unknown = [], [], [], []
        m_doc = _doc_start(m_front)
        # prose or figures the draft put between its title block and the first section stay, whole
        structural = [t["end"] for t in m_toks if t["start"] > m_doc and _structural(t)]
        lead_start = max(structural, default=m_doc + len("\\begin{document}"))
        lead = m_front[lead_start:]
        keep_lead = len(re.findall(r"[A-Za-z]{2,}", re.sub(r"\\[A-Za-z]+|%.*", "", lead))) >= 12 \
            or re.search(r"\\begin\{(figure|table)", lead)
        if parts.get("abstract") and not _find(t_toks, {"abstract"}, "env") and not _find(t_toks, {"abstract"}):
            head_extra.append("\\begin{abstract}\n" + parts["abstract"].strip("\n") + "\n\\end{abstract}")
        if parts.get("title") and not _find(t_toks, TITLE_CMDS):
            pre_extra.append("\\title{" + clean_title(parts["title"])[0] + "}")
        if keep_lead:
            head_extra.append(lead.strip())
        for t in m_toks:
            norm = _norm(t["text"])
            if t["kind"] == "comment" or not norm or norm in t_norm or (keep_lead and t["start"] >= lead_start):
                continue
            in_pre = t["start"] < m_doc
            name = t["name"]
            if t["kind"] == "cmd" and name in {"documentclass", "maketitle", "date"} | TITLE_CMDS | AUTHOR_CMDS | KEYWORD_CMDS:
                continue
            if t["kind"] == "cmd" and name == "abstract" and parts.get("abstract"):
                continue
            if t["kind"] == "env" and name in ({"document", "abstract"} | AUTHOR_ENVS | KEYWORD_ENVS):
                continue
            if t["kind"] == "cmd" and name in ("usepackage", "RequirePackage"):
                pk = _packages(t["text"])
                keep = [p for p in pk if p not in BLOCKED_PKGS and p not in t_pkgs]
                gone = [p for p in pk if p in BLOCKED_PKGS and p not in t_pkgs]
                if gone:
                    dropped.append("\\usepackage{" + ",".join(gone) + "}")
                if keep:  # packages always go in the preamble
                    found = re.match(r"\\(?:usepackage|RequirePackage)\s*(\[[^\]]*\])", t["text"])
                    opts = found.group(1) if found else ""
                    pre_extra.append(f"\\usepackage{opts if len(keep) == len(pk) else ''}{{{','.join(keep)}}}")
                continue
            if t["kind"] == "cmd" and name in SAFE_CMDS:
                defined = _defined_name(t)
                if name in ("setlength", "addtolength") and defined not in PAGE_LENGTHS:
                    (pre_extra if in_pre else head_extra).append(t["text"])
                    continue
                if defined and (defined in t_defined or defined in LAYOUT_TARGETS or defined in PAGE_LENGTHS):
                    dropped.append("\\" + defined + " redefined")
                    continue
                (pre_extra if in_pre else head_extra).append(t["text"])
                continue
            if t["kind"] == "cmd" and name in ("linespread", "pagestyle", "thispagestyle", "fontsize", "selectfont",
                                                "geometry"):
                dropped.append(_norm(t["text"])[:60])
            elif in_pre and name not in t_names and re.fullmatch(r"[A-Za-z]{2,}\*?", name):
                unknown.append(f"\\begin{{{name}}}" if t["kind"] == "env" else "\\" + name)
        if dropped:
            fixed.append("removed layout changes the template doesn't make (" + "; ".join(dropped[:6]) + ")")
        if unknown:
            fixed.append("left out of the preamble (" + "; ".join(list(dict.fromkeys(unknown))[:6]) + "): add it to main.tex "
                         "if the text needs it")

        if pre_extra:
            k = _doc_start(new_front)
            new_front = new_front[:k] + "\n".join(pre_extra) + "\n" + new_front[k:]
        if head_extra:
            new_front = new_front.rstrip("\n") + "\n\n" + "\n\n".join(head_extra) + "\n\n"
        if not new_front.endswith("\n"):
            new_front += "\n"
        body, heads = clean_headings(body)
        if heads:
            fixed.append("removed formatting from " + str(heads) + " heading(s)")
        for f in fixed:
            self._note(f)
        return new_front + body, fixed

    def check(self, tex: str) -> list[str]:
        """What the author still has to settle in the front matter (placeholders, authors code couldn't write)."""
        items = list(self.problems)
        parts, sample = model_parts(tex), model_parts(self.template)

        def same(key):  # still the template's own text, or an obvious placeholder
            return key in parts and (_placeholder(parts[key]) or _norm(parts[key]) == _norm(sample.get(key) or "\0"))
        if "title" in parts and (_placeholder(clean_title(parts["title"])[0]) or same("title")):
            items.append("The title is still the template's placeholder.")
        if same("abstract"):
            items.append("The abstract is still the template's sample text.")
        if same("keywords"):
            items.append("The keywords are still the template's sample keywords: replace them with your own.")
        plain = re.sub(r"(?<!\\)%.*", "", tex)
        if self.authors and "iclr" in " ".join(re.findall(r"\\usepackage[^}]*\}", plain)) and "\\iclrfinalcopy" not in plain:
            items.append("ICLR's style prints \"Anonymous authors\" until you add \\iclrfinalcopy before "
                         "\\begin{document}: do that for the accepted version only.")
        if not self.authors and self.ok:
            toks = tokens(self.template[:_body_start(self.template)])
            if _author_runs(toks):
                items.append("The author block is the template's placeholder. That is right for a double-blind "
                             "submission; for the final version, add the authors (the Authors box, or main.tex).")
        return items


# --------------------------------------------------------------------------- #
# Guidelines: typesetting rules are the class file's job
# --------------------------------------------------------------------------- #
LAYOUT_NOTE = r"""
## Layout comes from the template
* Fonts, font sizes, margins, columns, spacing and the look of the title, authors and headings come from the
  template's class and style files. Never set them yourself: no \textbf, \Large or \fontsize in the title or headings,
  no font, margin or spacing packages, no \setlength for the page.
* Keep the template's \documentclass line, its packages, its author block and \maketitle exactly as they are.
  Write the title text, the abstract, the keywords (if the template has them) and the body.
"""
_TYPESET = re.compile(
    r"\b\d+(\.\d+)?\s*-?\s*(point|pt)\b|\b(Times|Helvetica|Arial|Courier)\b|\bbold ?face\b|"
    r"\b\d+(\.\d+)?\s*(inch|inches|cm|mm)\b|\$?\d+\\frac|\bfont\b|\bfonts\b|\bsingle-spaced\b|\bdouble-spaced\b|"
    r"\bline spacing\b", re.I)
_KEEP_RULE = re.compile(r"\b\d+\s*-?\s*(pages?|words?|characters?)\b|page limit|anonym|blind|\\usepackage|\\includegraphics", re.I)


def layout_free(guidelines: str) -> str:
    """The venue rules without hand-typesetting instructions (sizes, fonts, margins), plus a note that the class sets
    them. Sections left empty are dropped."""
    out: list[str] = []
    section: list[str] = []

    def flush():
        nonlocal section
        heading = section and section[0].lstrip().startswith("#")
        if section and (not heading or any(x.strip() for x in section[1:])):
            out.extend(section)
        section = []

    for line in guidelines.splitlines():
        if line.lstrip().startswith("#"):
            flush()
            section = [line]
            continue
        if _TYPESET.search(line) and "\\rule" not in line:  # drop the sentences about type and margins, keep the rest of the line
            kept = []
            for part in re.split(r"(?<=[^\d][.;])\s+", line):
                if _TYPESET.search(part) and _KEEP_RULE.search(part):  # "8 pages max, 10pt font": keep the first half
                    part = ", ".join(x for x in re.split(r",\s+", part) if not _TYPESET.search(x) or _KEEP_RULE.search(x))
                elif _TYPESET.search(part):
                    continue
                kept.append(part)
            line = " ".join(kept)
            if not re.search(r"[A-Za-z]{3}", line):
                continue
        if not section:
            section = [""]
        section.append(line)
    flush()
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip("\n") + "\n"
    return text + LAYOUT_NOTE
