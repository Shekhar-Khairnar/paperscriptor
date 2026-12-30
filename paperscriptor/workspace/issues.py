"""The Issues tab: everything that keeps the paper from being submitted, each with the rule, the place and the fix.

issues() joins what the last compile found (diagnosis.py) with the venue's rules (venues.py), checked on the source and
on the PDF. fix() repairs what needs no model, tries it on a copy first, and saves one new version."""

import bisect
import json
import os
import posixpath
import re
import shutil
import uuid
from typing import Any, Callable

from .. import citations, config, diagnosis, filekind, fit, frontmatter, journal, latex, llm, locking, net, pagecheck, pdfmeasure, venues
from . import live, venue
from .build import compile_run, compile_staged, inputs_hash, sync_inverse
from .chat import INPUT_RE
from .project import (
    WorkspaceError,
    _all_or_nothing,
    _commit,
    _event,
    _pdf_for,
    _plain_words,
    _put_files,
    _read,
    _snapshot,
    _template_name,
    load_state,
    save_state,
    summary,
)

FIX_DIR = "fix"
RULES_FILE = "venue_rules.json"
_FLOAT = re.compile(r"\\begin\{(figure|table)(\*?)\}(.*?)\\end\{\1\2\}", re.S)
_HEAD = re.compile(r"\\(section|subsection|subsubsection|bmhead|paragraph)\*?\s*(?:\[[^\]]*\])?\s*\{")
_SAMPLE = re.compile(r"(?m)^[ \t]*(?:[A-Z][\w,-]*(?: [\w,-]+){0,6} here\.)[ \t]*$|\\(?:todo|TODO|fixme)\b\s*(?:\[[^\]]*\])?\{|\b(?:TODO|FIXME|XXX)\b|"
                     r"\[citation needed\]|\blorem ipsum\b", re.M)
_SAMPLE_AUTHOR = re.compile(r"Ambitious AI Researcher|\\fnm\{Anonymous\}|researcher@institute\.ai|author@example\.org|First Author|Firstname")
_OWN_WORK = re.compile(r"\b(?:our|my)\s+(?:own\s+)?(?:previous|prior|earlier|past|recent)\s+(?:work|works|paper|papers|study|studies|"
                       r"publication|publications|research)\b", re.I)
_LINK = re.compile(r"(?:https?://)?(?:www\.)?(?:github\.com|gitlab\.com|bitbucket\.org|huggingface\.co)/[\w.-]+(?:/[\w./-]*)?", re.I)
_THANKS = {"acknowledgments", "acknowledgements", "acknowledgment", "acknowledgement", "funding"}
# packages whose only purpose is to change the page, its fonts or its spacing
_PAGE_PACKAGES = {"geometry", "fullpage", "a4wide", "a4", "vmargin", "helvet", "lmodern", "mathpazo", "palatino", "charter", "kpfonts",
                  "libertine", "libertinus", "titlesec", "sectsty", "setspace", "parskip", "savetrees", "anyfontsize"}


class Source:
    """The paper as LaTeX reads it: the main file with its \\input files in place, comments removed, and the file and
    line of every character."""

    def __init__(self, texts: dict[str, str], main: str):
        self.texts, self.main = texts, main
        self.rows: list[tuple[str, int]] = []
        out: list[str] = []
        self._walk(main, out, 0)
        self.text = "\n".join(out)
        self.starts = [0]
        for row in out:
            self.starts.append(self.starts[-1] + len(row) + 1)
        begin = self.text.find("\\begin{document}")
        self.preamble = self.text[:begin] if begin >= 0 else ""
        self.body_at = max(begin, 0)

    def _walk(self, rel: str, out: list[str], depth: int) -> None:
        for n, line in enumerate(self.texts.get(rel, "").split("\n"), 1):
            code = re.split(r"(?<!\\)%", line, maxsplit=1)[0]
            self.rows.append((rel, n))
            out.append(code)
            for m in INPUT_RE.finditer(code):
                name = posixpath.normpath(m.group(1).strip())
                hit = next((c for c in (name, name + ".tex") if c in self.texts and c != rel), None)
                if hit and depth < 6:
                    self._walk(hit, out, depth + 1)

    def at(self, offset: int) -> dict:
        file, line = self.rows[bisect.bisect_right(self.starts, offset) - 1]
        return {"file": file, "line": line}

    def group(self, brace: int) -> str:
        """The text inside the braces that open at an offset."""
        end = frontmatter._group_end(self.text, brace)
        return self.text[brace + 1:end - 1] if end > 0 else ""

    def headings(self) -> list[tuple[str, str, int]]:
        """[(command, plain title, offset)]"""
        return [(m.group(1), " ".join(_plain_words(self.group(m.end() - 1)).split()), m.start())
                for m in _HEAD.finditer(self.text, self.body_at)]

    def abstract(self) -> tuple[str, int]:
        m = filekind.ABSTRACT_ENV.search(self.text)
        if m:
            return m.group(2).strip(), m.start()
        m = filekind.ABSTRACT_CMD.search(self.text)
        if m:
            return self.group(m.end() - 1).strip(), m.start()
        m = filekind.ABSTRACT_HEAD.search(self.text, self.body_at)
        return (m.group(1).strip(), m.start()) if m else ("", -1)

    def title(self) -> tuple[str, int]:
        m = re.search(r"\\(?:icmltitle|[tT]itle)\s*(?:\[[^\]]*\])?\s*\{", self.text)
        return (" ".join(_plain_words(self.group(m.end() - 1).replace("\\\\", " ")).split()), m.start()) if m else ("", -1)

    def floats(self) -> list[dict]:
        out = []
        for m in _FLOAT.finditer(self.text, self.body_at):
            block = m.group(3)
            caps = [c.start() for c in re.finditer(r"\\caption\*?\s*(?:\[[^\]]*\])?\s*\{", block)]
            brace = block.find("{", caps[-1]) if caps else -1
            things = [t.start() for t in re.finditer(r"\\includegraphics|\\begin\{(?:tabular|tikzpicture|array|longtable)", block)]
            labels = re.findall(r"\\label\{([^}]+)\}", block)
            out.append({"kind": m.group(1), "at": m.start(), "block": block, "labels": labels, "captions": len(caps),
                        "caption": self.group(m.start(3) + brace).strip() if caps else "",
                        "above": bool(caps and things) and caps[-1] < things[0],
                        "below": bool(caps and things) and caps[-1] > things[-1],
                        "split": bool(re.search(r"subfigure|subtable|\\subfloat|minipage", block))})
        return out


def _words(tex: str) -> int:
    return len(_plain_words(tex).split())


def _issue(kind, what, fix_text, where=None, rule=None, auto=False, name="", cause=None, level=None, **more) -> dict:
    """A problem that names the venue's rule it breaks (rule: a rule of venues.py) or a fault of the paper itself."""
    where = where or {"file": None, "line": None}
    return diagnosis.problem(cause or ("venue" if rule else "paper"), kind, what, fix_text, where["file"], where["line"], auto, name=name,
                             level=level or (rule or {}).get("level", "must"),
                             rule=re.sub(r"[*`]", "", rule["quote"]) if rule else "", **more)


# --------------------------------------------------------------------------- #
# Checks on the source
# --------------------------------------------------------------------------- #
def file_kinds(texts: dict[str, str], main: str, src: "Source | None" = None) -> dict[str, dict]:
    """{path: {"kind", "used"}} of every text file. used: the main file reads it, so it is checked with the main file. A
    document's kind is told with its \\input files in place: its title and abstract may stand there."""
    src = src or Source(texts, main)
    used = {rel for rel, _ in src.rows}
    out = {}
    for rel, text in texts.items():
        if rel == main:
            kind = filekind.of_document(rel, src.text)
        elif rel.lower().endswith(".tex") and filekind.is_document(text):
            kind = filekind.of_document(rel, Source(texts, rel).text)
        else:
            kind = filekind.of(rel, text)
        out[rel] = {"kind": kind, "used": rel in used}
    return out


def looks_like(kinds: dict[str, dict], main: str) -> dict[str, str]:
    """{path: "a supplement"}: the files that plainly are something else than the paper or a part of it."""
    return {rel: filekind.LABELS[k["kind"]] for rel, k in kinds.items() if (rel == main or not k["used"])
            and k["kind"] not in (filekind.PAPER, filekind.LATEX, filekind.TEXT, filekind.OTHER)}


def of_source(texts: dict[str, str], main: str, rules: list[dict], template: str = "", kind: str = "") -> list[dict]:
    """The issues that show in the LaTeX files. template: the venue's own template, whose packages are allowed. kind: what
    the main file is (filekind.py), "" to find out. What only a paper needs is asked of a paper only."""
    src, out = Source(texts, main), []
    kind = kind or filekind.of_document(main, src.text)
    paper = kind == filekind.PAPER
    rules = rules if paper else []
    by_check: dict[str, list[dict]] = {}
    for r in rules:
        by_check.setdefault(r["check"], []).append(r)

    def limit(check: str, number: int, thing: str, unit: str, where: dict, how: str, name: str = ""):
        for r in by_check.get(check, []):
            if number > r["value"]:
                out.append(_issue(check, f"{thing} has {number} {unit}; the limit is {r['value']}.", how, where, r, name=name or thing))

    title, title_at = src.title()
    abstract, abstract_at = src.abstract()
    heads, floats = src.headings(), src.floats()
    names = [(cmd, t, plain_name(t), at) for cmd, t, at in heads]

    # what every venue asks for
    if paper and (title_at < 0 or frontmatter._placeholder(title)):
        out.append(_issue("title", "The paper has no title yet.", "Write it in \\title{...}.", src.at(title_at) if title_at >= 0 else None))
    if paper and (not abstract or frontmatter._placeholder(abstract)):
        out.append(_issue("abstract", "The paper has no abstract yet.", "Write it between \\begin{abstract} and \\end{abstract}.",
                          src.at(abstract_at) if abstract_at >= 0 else None))
    seen_samples = set()
    for m in _SAMPLE.finditer(src.text, src.body_at):
        where = src.at(m.start())
        line = src.texts[where["file"]].split("\n")[where["line"] - 1].strip()
        if frontmatter._placeholder(m.group(0)) or (where["file"], where["line"]) in seen_samples:
            continue
        seen_samples.add((where["file"], where["line"]))
        out.append(_issue("unfinished", f"This place isn't finished: \"{line[:80]}\".", "Write the text, or delete the line.", where))
    cited = {k.strip() for m in re.finditer(r"\\[a-zA-Z]*ref(?:range)?\*?((?:\{[^}]*\}){1,2})", src.text)
             for k in re.split(r"[{},]+", m.group(1)) if k.strip()}
    for f in floats if kind in (filekind.PAPER, filekind.SUPPLEMENT) else []:
        where, label = src.at(f["at"]), (f["labels"] or [""])[-1]
        thing = f"The {f['kind']}" + (f" \"{label}\"" if label else f" on line {where['line']}")
        if not f["caption"]:
            out.append(_issue("caption", f"{thing} has no caption.", "Add \\caption{...} that says what it shows.", where, name=label))
        if not any(name in cited for name in f["labels"]):
            out.append(_issue("unused", f"{thing} is never mentioned in the text.",
                              f"Point to it where it matters: {'Table' if f['kind'] == 'table' else 'Figure'}~\\ref{{{label or 'its label'}}}."
                              + ("" if label else " It needs a \\label after its caption first."), where, level="should", name="unused " + label))

    # the venue's numbers
    if abstract:
        limit("abstract_words", _words(abstract), "The abstract", "words", src.at(abstract_at), "Shorten it.")
        limit("abstract_paragraphs", len([p for p in re.split(r"\n\s*\n|\\par\b", abstract) if p.strip()]), "The abstract", "paragraphs",
              src.at(abstract_at), "Join the paragraphs into one: remove the empty lines.")
    if title:
        limit("title_characters", len(title), "The title", "characters", src.at(title_at), "Shorten it.")
    for cmd, t, _, at in names:
        if cmd in ("subsection", "subsubsection"):
            limit("heading_characters", len(t), f"The subheading \"{t[:60]}\"", "characters", src.at(at), "Shorten it.")
    for f in floats:
        limit("caption_words", _words(f["caption"]), f"The caption of {f['kind']} \"{(f['labels'] or ['?'])[-1]}\"", "words", src.at(f["at"]),
              "Move details to the text.")
    if by_check.get("references"):
        limit("references", len(citations.keys_in(src.text)), "The paper", "references", {"file": None, "line": None},
              "Keep the ones the argument needs.")
    if by_check.get("words"):
        ends = [at for cmd, _, n, at in names if cmd == "section" and n in ("methods", "online methods", "appendix")]
        stop = min([*ends, *(m.start() for m in re.finditer(r"\\backmatter|\\bibliography\{|\\begin\{thebibliography\}|\\appendix\b", src.text)),
                    len(src.text)])
        start = heads[0][2] if heads else src.body_at
        text = _FLOAT.sub(" ", src.text[start:stop])
        limit("words", _words(text) + _words(abstract), "The abstract and main text", "words", {"file": None, "line": None},
              "Move technical detail to Methods or to the supplement.")
    present = {n for _, _, n, _ in names}
    for r in by_check.get("sections", []):
        for wanted in r["value"]:
            if plain_name(wanted) not in present:
                out.append(_issue("section", f"The section \"{wanted}\" is missing.", "Add it.", None, r, name=wanted))
    for r in by_check.get("no_sections", []):
        for unwanted in r["value"]:
            for _, t, n, at in names:
                if n == plain_name(unwanted):
                    out.append(_issue("section", f"This venue has no \"{t}\" section.", "Move its text to the Introduction and the Discussion.",
                                      src.at(at), r, name=t))
    for r in by_check.get("no_floats_in", []):
        for section in r["value"]:
            for i, (cmd, _, n, at) in enumerate(names):
                if cmd == "section" and n == plain_name(section):
                    end = next((a for c, _, _, a in names[i + 1:] if c == "section"), len(src.text))
                    for f in floats:
                        if at < f["at"] < end:
                            out.append(_issue("place", f"A {f['kind']} stands in {section}.", "Move it to the section that discusses it.",
                                              src.at(f["at"]), r, name=(f["labels"] or [""])[-1]))
    for check, kind in (("table_caption", "table"), ("figure_caption", "figure")):
        for r in by_check.get(check, []):
            for f in floats:
                wrong = f["below"] if r["value"] == "above" else f["above"]
                if f["kind"] == kind and wrong:
                    label = (f["labels"] or [""])[-1]
                    out.append(_issue("caption_place", f"The caption of {kind} \"{label}\" is {'below' if f['below'] else 'above'} it.",
                                      f"Put it {r['value']} the {kind}.", src.at(f["at"]), r, name=label,
                                      auto=f["captions"] == 1 and not f["split"] and bool(label), label=label, to=r["value"]))
    for r in by_check.get("single_file", []):
        for m in INPUT_RE.finditer(src.text, src.body_at):
            out.append(_issue("files", f"The paper reads {m.group(1)} from another file.", "Paste its text into the main file.",
                              src.at(m.start()), r))
    for r in by_check.get("bibliography_style", []):
        hit = re.search(r"\\bibliographystyle\s*\{([^}]*)\}", src.text)
        if hit and hit.group(1).strip() != r["value"]:
            out.append(_issue("bibstyle", f"The reference list uses the style {hit.group(1)}.",
                              f"Use {r['value']}." if r["value"] else "Remove \\bibliographystyle.", src.at(hit.start()), r, auto=True,
                              name="bibstyle", to=r["value"]))
    for r in by_check.get("number_equations", []):
        free = [m.start() for m in re.finditer(r"(?<!\\)\\\[|\\begin\{(?:equation|align|gather|multline)\*\}|\$\$", src.text[src.body_at:])]
        if free:
            out.append(_issue("equations", f"{len(free)} displayed equation{'s have' if len(free) > 1 else ' has'} no number.",
                              "Use \\begin{equation} ... \\end{equation}.", src.at(src.body_at + free[0]), r, name="equations"))
    for r in by_check.get("layout", []):
        out += _layout_changes(src, r, template)
    for r in by_check.get("anonymous", []):
        out += _identity(src, r)
    version = venues.version_of(texts.get(main, ""))
    if not paper:
        return out
    if version != "review" and (m := _SAMPLE_AUTHOR.search(src.text[:heads[0][2] if heads else None])):
        out.append(_issue("authors", "The author block is still the template's sample.",
                          "Add the authors, or choose the review version if reviewers must not see them." if version else "Add the authors.",
                          src.at(m.start())))
    m = re.search(r"\\def\s*\\paperID\s*\{(12345678|\*+|)\}", src.text)
    if version == "review" and m:
        out.append(_issue("paper_id", "The paper ID is still the template's sample.", "Write the number the submission site gave you.",
                          src.at(m.start()), level="should"))
    return out


def plain_name(title: str) -> str:
    """A section title for comparing: "3. Data Availability:" -> "data availability"."""
    return re.sub(r"\s+", " ", re.sub(r"^[\d.\s]+|[^\w\s-]", "", title)).strip().lower()


def _layout_changes(src: Source, rule: dict, template: str) -> list[dict]:
    allowed = {p.strip() for m in re.finditer(r"\\usepackage\s*(?:\[[^\]]*\])?\s*\{([^}]*)\}", template) for p in m.group(1).split(",")}
    out = []
    for m in re.finditer(r"\\(?:usepackage|RequirePackage)\s*(?:\[[^\]]*\])?\s*\{([^}]*)\}", src.preamble):
        found = [p.strip() for p in m.group(1).split(",")]
        bad = [p for p in found if p in _PAGE_PACKAGES and p not in allowed]
        if bad:
            out.append(_issue("layout", f"The package {', '.join(bad)} changes the venue's page, fonts or spacing.", "Remove it.",
                              src.at(m.start()), rule, auto=len(bad) == len(found), code=m.group(0)))
    lengths = "|".join(sorted(frontmatter.PAGE_LENGTHS - {"linewidth", "columnwidth", "parindent"}))
    for m in re.finditer(r"\\(?:setlength|addtolength)\s*\{?\\(?:" + lengths + r")\}?\s*\{[^{}]*\}|\\linespread\s*\{[^{}]*\}|"
                         r"\\renewcommand\s*\{?\\baselinestretch\}?\s*\{[^{}]*\}|\\geometry\s*\{[^{}]*\}|"
                         r"\\(?:onecolumn|twocolumn|singlespacing|doublespacing|onehalfspacing)\b", src.text):
        if m.group(0) in template:
            continue
        out.append(_issue("layout", f"{m.group(0)[:60]} changes the venue's page or line spacing.", "Remove it.", src.at(m.start()), rule,
                          auto=True, code=m.group(0)))
    tight = [m.start() for m in re.finditer(r"\\vspace\*?\s*\{\s*-", src.text)]
    if tight:
        out.append(_issue("spacing", f"The text takes space away with a negative \\vspace in {len(tight)} place{'s' if len(tight) > 1 else ''}.",
                          "Remove them; shorten the text if it no longer fits.", src.at(tight[0]), rule, level="should", name="vspace"))
    return out


def _identity(src: Source, rule: dict) -> list[dict]:
    """What tells a reviewer who wrote the paper. Not for the camera-ready version."""
    version = venues.version_of(src.texts.get(src.main, ""))
    if version == "final":
        return []
    out = []
    if not version:      # this style prints the authors as they are
        m = re.search(r"\\author\b[^{\n]*\{", src.text)
        if m and not _SAMPLE_AUTHOR.search(src.group(m.end() - 1)) and not re.search(r"anonym", src.group(m.end() - 1), re.I):
            out.append(_issue("authors", "The PDF names the authors.", "Write \"Anonymous authors\" until the paper is accepted.",
                              src.at(m.start()), rule, name="authors"))
    for _, t, at in src.headings():
        if plain_name(t) in _THANKS:
            out.append(_issue("identity", f"The section \"{t}\" can tell reviewers who you are.",
                              "Take it out for the review; put it back in the camera-ready version.", src.at(at), rule, name=t))
    for m in _LINK.finditer(src.text, src.body_at):
        if not re.search(r"anonym", m.group(0), re.I):
            out.append(_issue("identity", f"The link {m.group(0)[:80]} can tell reviewers who you are.",
                              "If it is your own, use an anonymous copy, for example from anonymous.4open.science.", src.at(m.start()), rule,
                              level="should"))
    for m in _OWN_WORK.finditer(src.text, src.body_at):
        out.append(_issue("identity", f"\"{m.group(0)}\" tells reviewers that the cited work is yours.",
                          "Write about it as someone else's: \"Smith et al. showed ...\".", src.at(m.start()), rule))
    m = re.search(r"pdfauthor\s*=\s*\{?([^,}\]]+)", src.text)
    if m and m.group(1).strip():
        out.append(_issue("identity", "The PDF's properties name an author (pdfauthor).", "Remove pdfauthor from \\hypersetup.",
                          src.at(m.start()), rule, name="pdfauthor"))
    return out


# --------------------------------------------------------------------------- #
# Checks on the PDF
# --------------------------------------------------------------------------- #
def of_pdf(path: str, rules: list[dict], texts: dict[str, str], locate, fonts_missing: bool = False) -> tuple[list[dict], dict]:
    """(issues that show in the PDF, {"pages", "limit"}). locate(page, x, y) -> {path, line} or None."""
    width, height, words, pictures = pdfmeasure.measure(path)
    by = {r["check"]: r for r in rules}
    columns = by["columns"]["value"] if "columns" in by else None
    out, info = [], {"pages": None, "limit": None}
    if "pages" in by:
        r = by["pages"]
        pages = pagecheck.main_pages(words, pictures, columns, r.get("not_counted", ()))
        info = {"pages": pages, "limit": r["value"]}
        if pages and pages > r["value"]:
            out.append(_issue("pages", f"The main text has {pages} pages; the limit is {r['value']}.",
                              "Shorten the text, or move details to the appendix.", None, r, name="pages"))
    if "font" in by and not fonts_missing:     # a font this computer lacks is reported with its own cause
        want = by["font"]["value"]
        family, size = pagecheck.body_style(words)
        if (want["family"] and family != want["family"]) or size != want["size"]:
            out.append(_issue("font", f"The text is set in {family} {size} pt, not {want['family']} {want['size']} pt.",
                              "Remove the font package or size option from the preamble; the venue's style sets the font.", None, by["font"],
                              name="font"))
    if columns:
        if abs(width - 612) > 2 or abs(height - 792) > 2:
            out.append(_issue("paper_size", f"The page is {width / 72:.2f} x {height / 72:.2f} inches, not US letter.",
                              "Use the option letterpaper in \\documentclass.", None, by["columns"], name="paper size"))
        seen = set()
        for page, x, y, over in pagecheck.sticking_out(words, columns):
            hit = locate(page, x + 2, y)
            text = texts.get(hit["path"]) if hit else None
            if not hit or text is None:
                continue
            env, first, last = diagnosis.environment(text, hit["line"])
            before = text.split("\n")[:hit["line"]]
            in_front = hit["path"].endswith(".tex") and "\\begin{document}" in text and not re.search(r"\\section\b", "\n".join(before))
            # LaTeX's log has the figures and tables, also in styles that hide the rest
            if env.startswith(("figure", "table", "wrap", "algorithm", "longtable")) or in_front or (hit["path"], first) in seen:
                continue
            seen.add((hit["path"], first))
            block = "\n".join(text.split("\n")[first - 1:last])
            name = diagnosis._named(env, block if env else "")
            what = f"{name} is {diagnosis._mm(str(over))} too wide for its column (page {page})." if env else \
                f"A line of text is {diagnosis._mm(str(over))} too wide for its column (page {page})."
            out.append(_issue("wide", what, "Break it over two lines or make it smaller.", {"file": hit["path"], "line": first}, by["columns"],
                              name=diagnosis._about(block), place=[hit["path"], first, last]))
    return out, info


# --------------------------------------------------------------------------- #
# The rules of this project
# --------------------------------------------------------------------------- #
def _rules_path(run: str) -> str:
    return os.path.join(run, "workspace", RULES_FILE)


def _saved(run: str) -> dict:
    try:
        with open(_rules_path(run), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save(run: str, data: dict) -> None:
    os.makedirs(os.path.dirname(_rules_path(run)), exist_ok=True)
    tmp = _rules_path(run) + ".part"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    journal.patiently(os.replace, tmp, _rules_path(run))


# Lines in the built-in guidelines that tell the app's own writer how to use the template. The venue never said them.
_OURS = re.compile(r"^.*(?:author information placeholder|researcher@institute\.ai|all figures will reside in the).*\n?|^\* Keep the template's placeholder author.*\n(?:  .*\n)?|, use \"Ambitious AI Researcher\" instead", re.M)


def guidelines(run: str, main_text: str) -> str:
    """The venue's author guidelines: those the author gave, else those of the template the paper uses."""
    given = _saved(run).get("guidelines")
    if given:
        return given
    name = venue.current(run, main_text)
    folder = os.path.join(config.TEMPLATES_DIR, name) if name in config.TEMPLATE_LABELS else \
        os.path.join(run, "template_src") if _template_name(run) == "template_src" else ""
    return _OURS.sub("", _read(os.path.join(folder, "guidelines.md"), 60_000)) if folder else ""


def _venue(run: str, main_text: str) -> tuple[str, str, list[dict]]:
    """(id of a built-in venue or "", name to show, rules)."""
    saved, name = _saved(run), venue.current(run, main_text)
    if saved.get("guidelines") or name not in venues.BUILTIN:
        return "", saved.get("venue") or "", saved.get("rules") or []
    return name, config.TEMPLATE_LABELS[name], venues.BUILTIN[name]


def issues(run: str) -> dict:
    """Everything the Issues tab shows. Free: no model, no compile (the last compile's findings count only while the
    text is the one it compiled)."""
    state, texts = load_state(run), _snapshot(run)
    main = state["main"]
    src = Source(texts, main)
    kinds = file_kinds(texts, main, src)
    kind = kinds[main]["kind"] if main in kinds else filekind.PAPER
    paper = kind == filekind.PAPER
    name, label, rules = _venue(run, texts.get(main, ""))
    rules = rules if paper else []       # a venue's rules are about the paper
    template = _read(os.path.join(config.TEMPLATES_DIR, name, "template.tex"), 60_000) if name else ""
    found: list[dict] = []
    c = state.get("compile") or {}
    fresh = bool(c) and c.get("main") == main and c.get("inputs") == inputs_hash(texts, main, latex.engine())
    info = {"pages": None, "limit": None}
    if fresh:
        found += [{"level": "must", "rule": "", **p} for p in c.get("problems") or []]
        found += [_issue("picture", f"The picture {m['name']} is missing, so a grey box stands in for it.", "Add the file to the project.",
                         {"file": m["file"], "line": m["line"]}, name=m["name"]) for m in c.get("missing") or []]
    found += of_source(texts, main, rules, template, kind)
    pdf = _pdf_for(run, main)
    if fresh and c.get("pdf") and os.path.exists(pdf) and any(r["check"] in ("pages", "font", "columns") for r in rules):
        def locate(page, x, y):
            try:
                return sync_inverse(run, page, x, y)
            except WorkspaceError:
                return None
        try:
            seen, info = of_pdf(pdf, rules, texts, locate, fonts_missing=bool(c.get("fonts")))
        except Exception as e:     # a PDF this reader can't take apart: the other checks still count
            seen = [_issue("pdf", f"The PDF couldn't be measured ({type(e).__name__}), so its pages and fonts are not checked.",
                           "Compare it with the venue's rules by eye.", level="should", cause="app")]
        known = {(p["file"], p["line"]) for p in found if p["kind"] in ("wide", "tall")}
        found += [p for p in seen if p["kind"] != "wide" or (p["file"], p["line"]) not in known]
    for i in _saved(run).get("review") or []:       # passages the model named; gone when the text changed
        if i["file"] in texts and i["text"] in texts[i["file"]]:
            line = texts[i["file"]][:texts[i["file"]].index(i["text"])].count("\n") + 1
            found.append(_issue("writing", i["why"] or f"This passage breaks a rule: \"{i['text'][:120]}\"", i["fix"], {"file": i["file"], "line": line},
                                {"quote": i["rule"], "level": "should"}, name=i["text"], text=i["text"], by_model=True))
    from . import gaps, sources      # they use this module
    found += _results(run) + live.issues(run, texts) + sources.issues(run, src)
    unique: dict[str, dict] = {}
    for p in found:
        unique.setdefault(p["id"], p)
    done = sorted(unique.values(), key=lambda p: (p["level"] != "must", p["cause"] != "setup"))
    must = sum(p["level"] == "must" for p in done)
    return {"venue": label, "builtin": bool(name), "rules": len(rules), "guidelines": bool(guidelines(run, texts.get(main, ""))),
            "version": venues.version_of(texts.get(main, "")), "compiled": fresh, "issues": done, "must": must, "should": len(done) - must,
            "fixable": sum(bool(p["auto"]) for p in done), "verdict": diagnosis.verdict(c.get("problems") or []) if fresh else "", **info,
            "reviewed": bool(_saved(run).get("reviewed")), "sources": sources.view(run, src), "gaps": gaps.view(run, src) if paper else None,
            "main": main, "kind": kind, "files": {rel: {**k, "label": filekind.LABELS[k["kind"]]} for rel, k in kinds.items()},
            "papers": [rel for rel, k in kinds.items() if k["kind"] == filekind.PAPER and not k["used"]]}


def _results(run: str) -> list[dict]:
    """What the last check of the numbers found: one line for contradictions, and each difference that can be chance."""
    from ..verification import report
    try:
        last = report.latest_report(run) or {}
    except Exception:
        return []
    n = (last.get("summary") or {}).get("contradicted", 0)
    out = [_issue("results", f"{n} statement{'s disagree' if n > 1 else ' disagrees'} with your results or with another part of the paper.",
                  "Open the Evidence tab: it shows each one.", name="results", tab="evidence")] if n else []
    for c in last.get("claims") or []:
        if c["reason"] == "within_variation" and last["freshness"] == "current" and not c.get("exception"):
            out.append(_issue("chance", f"\"{c['anchor']['text']}\" may be chance. {c['explanation']}", "The Evidence tab shows the runs behind it.",
                              {"file": c["anchor"]["path"], "line": c["anchor"]["line"]}, level="should", name=c["claim_id"], tab="evidence"))
    return out


# --------------------------------------------------------------------------- #
# Fixes
# --------------------------------------------------------------------------- #
def _move_caption(text: str, label: str, to: str) -> str:
    """The caption (with its label) of one float, above or below what it describes."""
    for m in _FLOAT.finditer(text):
        block = m.group(0)
        if f"\\label{{{label}}}" not in block:
            continue
        c = re.search(r"[ \t]*\\caption\*?\s*(?:\[[^\]]*\])?\s*\{", block)
        end = frontmatter._group_end(block, c.end() - 1) if c else -1
        if not c or end < 0:
            return text
        after = re.match(r"\s*\\label\{[^}]*\}", block[end:])
        end += after.end() if after else 0
        caption = block[c.start():end].strip("\n")
        rest = block[:c.start()].rstrip("\n") + "\n" + block[end:].lstrip("\n")
        if to == "above":
            start = re.match(r"\\begin\{\w+\*?\}(?:\[[^\]]*\])?[^\n]*\n(?:[ \t]*\\(?:centering|small|footnotesize)\b[^\n]*\n)*", rest)
            at = start.end() if start else -1
        else:
            at = rest.rindex("\\end{")
        if at < 0:
            return text
        return text[:m.start()] + rest[:at] + caption + "\n" + rest[at:] + text[m.end():]
    return text


def repair(texts: dict[str, str], chosen: list[dict], main: str = "main.tex") -> tuple[dict[str, str], list[str]]:
    """Fix venue issues in the source. Returns (all texts, what was done)."""
    new, done = dict(texts), []
    for p in chosen:
        rel = p.get("file")
        if not p["auto"] or rel not in new:
            continue
        text = new[rel]
        if p["kind"] == "command":      # a missing package belongs in the main file, wherever the command is
            continue
        if p["kind"] == "caption_place":
            fixed = _move_caption(text, p["label"], p["to"])
            what = f"caption of {p['label']} moved {p['to']}"
        elif p["kind"] == "bibstyle":
            fixed = re.sub(r"\\bibliographystyle\s*\{[^}]*\}", lambda _: f"\\bibliographystyle{{{p['to']}}}" if p["to"] else "", text)
            what = f"reference style set to {p['to']}" if p["to"] else "\\bibliographystyle removed"
        elif p["kind"] == "layout":
            rows = text.split("\n")
            i = p["line"] - 1 - (len(texts[rel].split("\n")) - len(rows))
            at = next((k for k in (i, *range(len(rows))) if 0 <= k < len(rows) and p["code"] in rows[k]), None)
            if at is None:
                continue
            rest = rows[at].replace(p["code"], "", 1)
            fixed = "\n".join(rows[:at] + ([rest] if rest.strip() else []) + rows[at + 1:])
            what = f"{p['code'][:50]} removed"
        else:
            continue
        if fixed != text:
            new[rel] = fixed
            done.append(what)
    if main in new and any(p["kind"] == "command" and p["auto"] for p in chosen):
        fixed = new[main]
        for options, package in dict.fromkeys(m.groups() for p in chosen if p["kind"] == "command" and p["auto"]
                                              for m in re.finditer(r"\\usepackage(?:\[(\w+)\])?\{(\w+)\}", p["fix"])):
            fixed = fit.with_package(fixed, package, options or "")
            done.append(f"package {package} loaded")
        new[main] = fixed
    return new, done


def _pages(run: str, copy: str) -> int | None:
    """Pages of main text in the last trial, built in copy."""
    main = load_state(run)["main"]
    rules = {r["check"]: r for r in _venue(run, _read(os.path.join(run, "paper", main), 60_000))[2]}
    if "pages" not in rules or not os.path.exists(_pdf_for(copy, main)):
        return None
    try:
        _, _, words, pictures = pdfmeasure.measure(_pdf_for(copy, main))
    except Exception:
        return None
    pages = pagecheck.main_pages(words, pictures, rules["columns"]["value"] if "columns" in rules else None, rules["pages"].get("not_counted", ()))
    return pages if pages and pages > rules["pages"]["value"] else None


def fix(run: str, ids: list[str] | None = None) -> dict:
    """Fix issues that need no model (ids: only these). Each kind of fix is compiled in a copy and kept only when the
    PDF is no worse; the result is one new version. Returns the project summary with "fixed", what was done."""
    main, texts = load_state(run)["main"], _snapshot(run)
    chosen = [p for p in issues(run)["issues"] if p["auto"] and (ids is None or p["id"] in ids)]
    now, done = repair(texts, chosen, main)
    if any(p["kind"] == "table" for p in chosen):
        new = live.written(texts, live.Results(run))[0]
        for path in [p["file"] for p in chosen if p["kind"] == "table" and p["file"] in new]:
            now[path] = new[path]
            done.append(f"{path} written again from the results")
    if about := {p["about"] for p in chosen if p["kind"] == "live_caption"}:
        now |= live.captions(now, live.Results(run), about)
        done += [f"caption of {live.out_of(p)} written again" for p in sorted(about)]

    trial = os.path.join(run, "build", FIX_DIR, uuid.uuid4().hex[:8])     # two people can press Fix at once

    def compiled(new):
        return compile_staged(run, main, {rel: text for rel, text in new.items() if text != texts.get(rel)}, folder=trial)
    try:
        if latex.engine():
            first = compiled(texts)
            too_long = _pages(run, trial)
            if done:
                after = compiled(now)
                if len(after["errors"]) > len(first["errors"]) or (first["pdf"] and not after["pdf"]):
                    now, done = texts, []
                else:
                    first = after
            paper, only = os.path.join(run, "paper"), None if ids is None else set(ids)
            changes, _, more = fit.settle(now, main, paper, first, compiled, only)
            if changes and not too_long and _pages(run, trial):     # both columns take more space: over the limit, stay in one
                compiled(now)
                narrow, _, less = fit.settle(now, main, paper, first, compiled, only, span=False)
                if narrow and not _pages(run, trial):
                    changes, more = narrow, less
            now, done = {**now, **changes}, done + more
    finally:
        shutil.rmtree(trial, ignore_errors=True)
    changed = {rel: text for rel, text in now.items() if text != texts.get(rel)}
    if not changed:
        raise WorkspaceError("Nothing here can be fixed automatically. Each issue says what to change.", 409)
    _save_version(run, texts, changed, f"Issues: {done[0]}" + (f" and {len(done) - 1} more" if len(done) > 1 else ""),
                   f"Fixed: {'; '.join(done)}")
    return {**(compile_run(run) if latex.engine() else summary(run)), "fixed": done}


def _save_version(run: str, seen: dict[str, str], changed: dict[str, str], note: str, event: str) -> int:
    """Save changed files as one new version, if the project is still what the change was made from."""
    with locking.project_lock(run):
        if _snapshot(run) != seen:
            raise WorkspaceError("The paper changed while the fixes were tried, so nothing was written. Try again.", 409)
        state = load_state(run)
        with _all_or_nothing(run, "fix issues", list(changed)):
            _put_files(run, changed)
            n = _commit(run, state, note)
            _event(state, f"{event} (version {n}).", n)
            save_state(run, state)
    return n


def set_version(run: str, version: str) -> dict:
    """Switch the paper between the review version (anonymous, with line numbers) and the camera-ready one."""
    if version not in ("review", "final"):
        raise WorkspaceError("Choose review or final.")
    state, texts = load_state(run), _snapshot(run)
    main = state["main"]
    new = venues.with_version(texts[main], version)
    if not venues.version_of(texts[main]):
        raise WorkspaceError("This paper's style has no separate review version.", 409)
    if new != texts[main]:
        words = {"review": "Review version (anonymous)", "final": "Camera-ready version (with author names)"}[version]
        _save_version(run, texts, {main: new}, words, words)
    return compile_run(run) if latex.engine() else summary(run)


# --------------------------------------------------------------------------- #
# Reading a venue's rules, and the writing rules (these use a model)
# --------------------------------------------------------------------------- #
def set_guidelines(run: str, text: str) -> dict:
    """The author guidelines of a venue PaperScriptor doesn't know. Empty text goes back to the template's own."""
    with locking.project_lock(run):
        if text.strip():
            _save(run, {"guidelines": text.strip()[:200_000]})
        elif os.path.exists(_rules_path(run)):
            os.remove(_rules_path(run))
    return issues(run)


def ask_model(run: str, model: str, api_key: str, reasoning: str, work: Callable[[llm.LLM], Any]) -> tuple[Any, float]:
    """(what work(client) returns, its cost). The cost is added to the project, also when the work fails."""
    problem = net.check_model(model, llm.is_local(model))
    if problem:
        raise WorkspaceError(problem)
    if not api_key and not llm.is_local(model):
        raise WorkspaceError("Add your OpenRouter API key on the main page or in the .env file, or use a local model (ollama/<model>).")
    job = llm.Job(os.path.basename(run), run)
    try:
        return work(llm.LLM(api_key, job, reasoning)), round(job.cost, 5)
    except llm.LLMError as e:
        raise WorkspaceError(diagnosis.explained(str(e)), 502)
    finally:
        if job.cost or any(job.tokens.values()):
            with locking.project_lock(run):
                state = load_state(run)
                state["cost"] = state.get("cost", 0.0) + job.cost
                save_state(run, state)


def review(run: str, model: str, api_key: str, reasoning: str = "") -> dict:
    """Ask a model for the venue's rules (once, when they aren't built in) and for passages that break the rules about
    writing. Everything it says is checked against the guidelines and the paper word for word."""
    state, texts = load_state(run), _snapshot(run)
    main = state["main"]
    text = guidelines(run, texts.get(main, ""))
    if not text.strip():
        raise WorkspaceError("Add the venue's author guidelines first.", 409)
    src = Source(texts, main)
    used = {rel: texts[rel] for rel in dict.fromkeys(rel for rel, _ in src.rows)}
    kind = filekind.of_document(main, src.text)

    def work(client: llm.LLM) -> dict:
        found: dict = {}
        if not _venue(run, texts.get(main, ""))[0] and not _saved(run).get("rules"):
            name, rules = venues.read(text, client, model)
            found = {"venue": name, "rules": rules}
        return found | {"review": venues.review(text, used, client, model, kind), "reviewed": True}
    found, cost = ask_model(run, model, api_key, reasoning, work)
    with locking.project_lock(run):
        _save(run, {**_saved(run), **found})
    return {**issues(run), "cost": cost}
