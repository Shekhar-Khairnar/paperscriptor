"""Fixes without a model for problems that LaTeX itself measured (diagnosis.py): figures, tables and long names that
don't fit their column, pictures taller than the page, invisible characters.

Each fix changes only how the thing is placed, never a number or a word. A caller compiles the result and keeps it only
when it is better (improves()): a wide table may first become table* and only then be shrunk."""

import os
import re

from .diagnosis import INVISIBLE, TWO_CAPTIONS, environment

ROUNDS = 3
_GRAPHIC = re.compile(r"\\includegraphics\*?\s*(?:\[((?:[^\[\]]|\[[^\]]*\])*)\])?\s*\{([^}]+)\}")
_SIZE_KEYS = {"width", "height", "totalheight", "scale", "keepaspectratio"}
_TWO_COLUMN = re.compile(r"\\documentclass\s*\[[^\]]*\b(?:twocolumn|sigconf|sigplan|siggraph|sigchi|acmtog|acmlarge|reprint|"
                         r"iicol)\b|\\twocolumn\b|\\documentclass\s*(?:\[(?![^\]]*onecolumn)[^\]]*\])?\s*\{IEEEtran\}|"
                         r"\\usepackage\s*(?:\[[^\]]*\])?\s*\{(?:cvpr|icml\d+|iccv|eccv2col|acl|aaai\d*)\}")


def two_columns(main_text: str) -> bool:
    return bool(_TWO_COLUMN.search(re.sub(r"(?<!\\)%.*", "", main_text)))


def _aspect(path: str) -> float:
    """Width divided by height of a picture; 1.0 when it can't be read."""
    try:
        if path.lower().endswith(".pdf"):
            from pypdf import PdfReader
            box = PdfReader(path).pages[0].mediabox
            return float(box.width) / float(box.height)
        from docx.image.image import Image   # python-docx reads the size of PNG and JPEG files
        image = Image.from_file(path)
        return image.px_width / image.px_height
    except Exception:
        return 1.0


def _sized(options: str | None, size: str) -> str:
    """The \\includegraphics options with a new size; trim, clip, angle and page stay."""
    parts = re.split(r",(?![^{}]*\})", options or "")
    keep = [p.strip() for p in parts if p.strip() and p.split("=")[0].strip() not in _SIZE_KEYS]
    return "[" + ",".join([size, *keep]) + "]"


def _figure(block: str, env: str, problem: dict, two: bool, folder: str) -> str:
    pictures = list(_GRAPHIC.finditer(block))
    if not pictures:
        return block
    starred = env.endswith("*") or env.startswith("wrap")
    if problem["kind"] == "tall":
        part = 0.8 / len(pictures) if len(pictures) > 1 and "\\\\" in block else 0.8
        size = f"width=\\linewidth,height={part:.2g}\\textheight,keepaspectratio"
        return _GRAPHIC.sub(lambda m: "\\includegraphics" + _sized(m.group(1), size) + "{" + m.group(2) + "}", block)
    if len(pictures) == 1:
        asked = re.search(r"width\s*=\s*([\d.]*)\s*\\textwidth", pictures[0].group(1) or "")
        across = asked and float(asked.group(1) or 1) >= 0.9 and _aspect(os.path.join(folder, pictures[0].group(2))) >= 2
        if two and not starred and across:      # a wide picture that was meant for the whole page
            return _starred(block, env)
        m = pictures[0]
        return block[:m.start()] + "\\includegraphics" + _sized(m.group(1), "width=\\linewidth") + "{" + m.group(2) + "}" + block[m.end():]
    if two and not starred:                     # several pictures side by side
        return _starred(block, env)
    share = f"width={0.96 / len(pictures):.2f}\\linewidth"
    if "\\begin{subfigure}" in block or "\\begin{minipage}" in block or "\\subfloat" in block or "\\\\" in block:
        return block
    return _GRAPHIC.sub(lambda m: "\\includegraphics" + _sized(m.group(1), share) + "{" + m.group(2) + "}", block)


def _starred(block: str, env: str) -> str:
    """figure -> figure*. \\columnwidth is one column even there, so sizes keep meaning what they say."""
    # only the top of a page or a page of its own can hold it: [h] alone would push it to the end of the paper
    block = re.sub(r"(\\begin\{" + env + r"\})\[[^\]tp]*\]", r"\1[t]", block)
    return block.replace(f"\\begin{{{env}}}", f"\\begin{{{env}*}}").replace(f"\\end{{{env}}}", f"\\end{{{env}*}}")


def _table(block: str, env: str, problem: dict, two: bool, noted: bool) -> str:
    """noted: the table is inside threeparttable, which breaks in \\resizebox unless a varwidth box holds it."""
    if two and env == "table" and problem["by"] > 25:
        return _starred(block, env)
    if re.search(r"\\(?:resizebox|scalebox)|\\begin\{adjustbox\}", block):
        return block
    before, after = ("\\begin{varwidth}{3\\linewidth}%\n", "\\end{varwidth}") if noted else ("", "")
    start = re.search(r"\\begin\{(tabular[*x]?)\}", block)
    if not start or start.group(1) == "tabularx":
        return block
    end = block.rfind(f"\\end{{{start.group(1)}}}")
    if end < 0:
        return block
    end += len(f"\\end{{{start.group(1)}}}")
    return block[:start.start()] + "\\resizebox{\\linewidth}{!}{%\n" + before + block[start.start():end] + after + "}" + block[end:]


def _one_caption(text: str) -> str:
    """\\caption{\\caption{Text.}} -> \\caption{Text.}"""
    while m := TWO_CAPTIONS.search(text):
        depth, end = 1, m.end()
        while end < len(text) and depth:
            depth += {"{": 1, "}": -1}.get(text[end], 0) if text[end - 1] != "\\" else 0
            end += 1
        inner = text.rfind("\\caption", m.start(), m.end())
        if depth or inner <= m.start():
            break
        text = text[:inner] + text[m.end():end - 1] + text[end:]
    return text


def _breakable(block: str) -> str:
    """Lets a long file path or name in \\texttt break after / . - : and _."""
    def one(m):
        return "\\texttt{" + re.sub(r"(\\_|[/.:-])(?=\w)", r"\1\\allowbreak ", m.group(1)) + "}"
    return re.sub(r"\\texttt\{((?:[^{}\\]|\\_)*(?:[/.:-]|\\_)(?:[^{}\\]|\\_)*)\}", lambda m: one(m) if len(m.group(1)) >= 20 else m.group(0), block)


def with_package(tex: str, package: str, options: str = "") -> str:
    """The main file with a package loaded at the end of its preamble; unchanged when it is there."""
    head = re.sub(r"(?<!\\)%.*", "", tex.split("\\begin{document}")[0])
    if any(package in m.group(1).replace(" ", "").split(",") for m in re.finditer(r"\\usepackage\s*(?:\[[^\]]*\])?\s*\{([^}]*)\}", head)):
        return tex
    return tex.replace("\\begin{document}", f"\\usepackage{f'[{options}]' if options else ''}{{{package}}}\n\\begin{{document}}", 1)


def can_fix(problems: list[dict]) -> int:
    return sum(bool(p.get("auto")) for p in problems)


def apply(texts: dict[str, str], problems: list[dict], main: str, folder: str, only=None, span: bool = True) -> tuple[dict[str, str], list[str]]:
    """({path: new text} for the files that change, [what was done]). texts: the project's text files; only: the ids of
    the problems to fix (None: all); span: whether a figure or table may take both columns, which needs more space."""
    problems = [p for p in problems if only is None or p["id"] in only]
    new = dict(texts)
    done: list[str] = []
    needs_varwidth = False
    two = span and two_columns(texts.get(main, ""))
    notes_class = bool(re.search(r"\\documentclass\s*(?:\[[^\]]*\])?\s*\{sn-jnl\}", texts.get(main, "")))
    places = [p for p in problems if p.get("auto") and p["kind"] in ("wide", "tall") and p.get("file") in new]
    for p in sorted(places, key=lambda p: -p["line"]):     # from the end, so line numbers above stay right
        rows = new[p["file"]].split("\n")
        env, first, last = environment(new[p["file"]], p["line"])
        if not env:
            first, last = p["place"][1], p["place"][2]
            while last < len(rows) and rows[last].strip():  # the whole paragraph
                last += 1
        block = "\n".join(rows[first - 1:last])
        kind = env.rstrip("*").replace("wrap", "")
        if kind == "figure":
            fixed = _figure(block, env, p, two, folder)
        elif kind == "table":
            fixed = _table(block, env, p, two, notes_class or "{threeparttable}" in block)
            needs_varwidth |= "{varwidth}" in fixed
        else:
            fixed = block if env else _breakable(block)
        if fixed != block:
            new[p["file"]] = "\n".join(rows[:first - 1] + [fixed] + rows[last:])
            label = re.search(r"\\label\{([^}]+)\}", block)
            what = f"{kind} {label.group(1)}" if label and kind else kind or "a long name"
            how = "placed across both columns" if fixed.count("*}") > block.count("*}") else \
                "allowed to break over lines" if not kind else "made to fit"
            done.append(f"{what} ({p['file']}, line {p['line']}) {how}")
    if needs_varwidth:
        new[main] = with_package(new[main], "varwidth")
    if "\\resizebox" in "".join(new.values()) and "\\resizebox" not in "".join(texts.values()) and \
            "\\includegraphics" not in re.sub(r"(?<!\\)%.*", "", new.get(main, "")):
        new[main] = with_package(new.get(main, ""), "graphicx")
    if any(p["kind"] == "caption" for p in problems):
        for rel, text in new.items():
            if rel.endswith(".tex") and (fixed := _one_caption(text)) != text:
                new[rel] = fixed
                done.append(f"doubled \\caption removed from {rel}")
    if any(p.get("auto") and p["kind"] == "character" for p in problems):
        for rel, text in new.items():
            if rel.endswith((".tex", ".bib")) and any(c in text for c in INVISIBLE):
                new[rel] = text.translate({ord(c): None for c in INVISIBLE})
                done.append(f"invisible characters removed from {rel}")
    return {rel: text for rel, text in new.items() if text != texts[rel]}, done


def _weight(problems: list[dict]) -> float:
    return sum(p.get("by", 1.0) + 1 for p in problems if p["kind"] in ("wide", "tall", "character"))


def improves(before: dict, after: dict) -> bool:
    """Whether a compile with the fixes is better: still a PDF, no new errors, and fewer of them or less that doesn't
    fit."""
    errors = len(before["errors"]) - len(after["errors"])
    if (before["pdf"] and not after["pdf"]) or errors < 0:
        return False
    return errors > 0 or bool(after["pdf"] and not before["pdf"]) or _weight(after["problems"]) < _weight(before["problems"])


def settle(texts: dict[str, str], main: str, folder: str, first: dict, compile_with, only=None,
           span: bool = True) -> tuple[dict[str, str], dict, list[str]]:
    """Fix, compile and look again, at most ROUNDS times. compile_with(texts) -> compile result. Returns (the texts that
    changed, the last good result, what was done). Changes that don't make the paper better are dropped."""
    start, best, now = texts, first, texts
    done: list[str] = []
    trial, last = texts, first
    pending: list[str] = []
    for _ in range(ROUNDS):
        changes, what = apply(trial, last["problems"], main, folder, only, span)
        if not changes:
            break
        trial = {**trial, **changes}
        pending += what
        last = compile_with(trial)
        if improves(best, last):
            now, best, done, pending = trial, last, done + pending, []
    return {rel: text for rel, text in now.items() if text != start[rel]}, best, done
