"""What went wrong, in plain words: turns a LaTeX run and a failed model call into problems an author can act on.

A problem is {"cause", "kind", "what", "fix", "file", "line", "auto"}:
- cause: "setup" (this computer: a font, a package or the engine is missing), "paper" (the LaTeX text or a picture),
  "model" (the AI model gave no usable answer), "service" (an online service refused or didn't answer) or "app";
- kind: wide, tall, caption, reference, citation, character, picture, font, package, command, latex, engine or answer;
- auto: PaperScriptor can fix it without a model (see fit.py).
LaTeX says most of this only in its log: a figure that covers the next column is not an error for LaTeX."""

import hashlib
import os
import re

INVISIBLE = "\u00ad\u200b\u200c\u200d\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2060\u2066\u2067\u2068\u2069\ufeff"
PACKAGE_OF = (("booktabs", r"\\(?:top|mid|bottom|cmid)rule\s"), ("graphicx", r"\\includegraphics\s"), ("multirow", r"\\multirow\s"),
              ("amsmath", r"\\(?:text|eqref|operatorname|dfrac|tfrac|boldsymbol)\s"), ("amssymb", r"\\(?:mathbb|geqslant|leqslant|checkmark)\s"),
              ("hyperref", r"\\(?:href|autoref)\s"), ("url", r"\\url\s"), ("xcolor", r"\\(?:textcolor|color|definecolor)\s"),
              ("cleveref", r"\\[cC]ref\s"), ("subcaption", r"\\(?:subcaption|subfloat)\s"), ("siunitx", r"\\(?:SI|qty|num|si)\s"))
TWO_CAPTIONS = re.compile(r"\\caption\s*(?:\[[^\]]*\])?\{\s*\\caption\s*(?:\[[^\]]*\])?\{")
WIDE_PT = 5.0     # smaller overhangs (under 2 mm) are normal in LaTeX and can't be seen
_FILE = re.compile(r"[^\s()<>{}\[\]\"]+\.(?:tex|bbl|bib|sty|cls|def|cfg|clo|aux|out|toc|fd|ldf|lof|lot|ltx|dfu|mkii|brf|code)\b|"
                   r"[^()<>{}\[\]\"\n]+?\.(?:tex|bbl|sty|cls|def|cfg|clo|fd)\b")
_WIDE = re.compile(r"Overfull \\hbox \((\d+(?:\.\d+)?)pt too wide\) (?:in (?:paragraph|alignment) at lines (\d+)--(\d+)|"
                   r"detected at line (\d+))")
_TALL = re.compile(r"Float too large for page by (\d+(?:\.\d+)?)pt on input line (\d+)")
_UNDEFINED = re.compile(r"(Reference|Citation) [`']([^']+)' (?:on page \S+ )?undefined(?: on input line (\d+))?")
_LOST_CHAR = re.compile(r"Missing character: There is no (.) (?:\((U\+[0-9A-F]+)\)|\(\"([0-9A-F]+)\)|in font)")
_PICTURE = re.compile(r"\(file ([^)]+\.(?:png|jpe?g|pdf|eps))\)|(?:picture or PDF file|File) [`']([^']+\.(?:png|jpe?g|pdf|eps))'", re.I)
_ENV = re.compile(r"\\(begin|end)\{(figure\*?|table\*?|wrapfigure|wraptable|equation\*?|align\*?|gather\*?|multline\*?|"
                  r"eqnarray\*?|displaymath|longtable|lstlisting|verbatim|algorithm\*?|algorithmic)\}")


def unwrapped(log: str) -> str:
    """The log without the line breaks LaTeX puts after 79 characters."""
    return re.sub(r"(?m)^(.{79})\n", r"\1", log.replace("\r\n", "\n"))


def _located(log: str):
    """[(line of the log, the source file LaTeX was reading)], from the parentheses LaTeX prints around each file."""
    stack: list[str | None] = []
    quiet = False       # lines after a box warning show pieces of the text, with parentheses of their own
    for line in log.split("\n"):
        if quiet:
            quiet = bool(line.strip())
            yield line, next((f for f in reversed(stack) if f), None)
            continue
        yield line, next((f for f in reversed(stack) if f), None)
        if line.startswith(("Overfull ", "Underfull ")):
            quiet = True
            continue
        i = 0
        while i < len(line):
            if line[i] == "(":
                m = _FILE.match(line, i + 1)
                stack.append(m.group(0).strip().replace("\\", "/") if m else None)
                i = m.end() if m else i + 1
                continue
            if line[i] == ")" and stack:
                stack.pop()
            i += 1


def environment(text: str, line: int) -> tuple[str, int, int]:
    """(name, first line, last line) of the outermost float, equation or listing around a line; ("", line, line) in
    running text."""
    open_: list[tuple[str, int]] = []
    for n, row in enumerate(text.split("\n"), 1):
        for m in _ENV.finditer(re.sub(r"(?<!\\)%.*", "", row)):
            if m.group(1) == "begin":
                open_.append((m.group(2), n))
            elif open_:
                name, start = open_.pop()
                if not open_ and start <= line <= n:
                    return name, start, n
        if n > line and not open_:
            break
    return "", line, line


def _named(env: str, block: str) -> str:
    """'The figure "fig:plot"'."""
    kind = re.sub(r"^wrap|\*$", "", env)
    word = {"figure": "figure", "table": "table", "longtable": "table", "algorithm": "algorithm", "algorithmic": "algorithm",
            "lstlisting": "code listing", "verbatim": "code listing"}.get(kind, "equation" if kind else "line of text")
    label = re.search(r"\\label\{([^}]+)\}", block)
    return f"The {word}" + (f" \"{label.group(1)}\"" if label else "")


def _about(block: str) -> str:
    """What tells a float from the others: its label, else its caption or its first words."""
    m = re.search(r"\\label\{([^}]+)\}", block) or re.search(r"\\caption(?:\[[^\]]*\])?\{(.{1,60})", block)
    return m.group(1) if m else " ".join(re.sub(r"\\begin\{[^}]*\}(?:\[[^\]]*\])?", "", block).split())[:60]


def _mm(points: str) -> str:
    return f"{max(1, round(float(points) * 0.3515))} mm"


def problem(cause, kind, what, fix, file=None, line=None, auto=False, name="", **more) -> dict:
    """name: what the problem is about (a label, a key), so that it is the same problem after the text around it moved."""
    key = "|".join((cause, "wide" if kind == "tall" else kind, file or "", name or what))
    return {"id": hashlib.sha256(key.encode()).hexdigest()[:10], "cause": cause, "kind": kind, "what": what, "fix": fix,
            "file": file, "line": line, "auto": auto, **more}


def _too_big(log: str, main: str, read) -> list[dict]:
    out: list[dict] = []
    seen: set = set()
    for line, file in _located(log):
        wide, tall = _WIDE.search(line), _TALL.search(line)
        hit = tall or wide
        if not hit or (wide and float(wide.group(1)) < WIDE_PT):
            continue
        rel = (file or main)
        rel = rel[2:] if rel.startswith("./") else rel
        at = int(hit.group(2) or hit.group(4))
        until = int(wide.group(3) or at) if wide else at
        text = read(rel)
        if text is None and not rel.endswith(".bbl"):
            rel, text = main, read(main)
        by = float(hit.group(1))
        if rel.endswith(".bbl"):
            if "bbl" not in seen:
                out.append(problem("paper", "wide", f"An entry in the reference list is {_mm(str(by))} too wide.",
                                   "Usually a long web address: put it in \\url{...} in the .bib file.", None, None))
            seen.add("bbl")
            continue
        env, first, last = environment(text or "", at)
        if (rel, first, last, bool(tall)) in seen:   # one report for each float, with the largest overhang
            old = next(p for p in out if p.get("place") == [rel, first, last] and p["kind"] == ("tall" if tall else "wide"))
            if by <= old["by"]:
                continue
            out.remove(old)
        seen.add((rel, first, last, bool(tall)))
        rows = (text or "").split("\n")
        block = "\n".join(rows[first - 1:last]) if env else "\n".join(rows[at - 1:until])
        name = _named(env, block if env else "")
        kind = re.sub(r"^wrap|\*$", "", env)
        auto = False
        if tall:
            what = f"{name} is {_mm(str(by))} too tall for the page."
            auto = kind == "figure"
            fix = "Make the picture smaller." if auto else "Split it in two, or use a smaller font size."
        else:
            what = f"{name} is {_mm(str(by))} too wide for its column, so it covers what is next to it."
            if kind == "figure":
                auto, fix = "\\includegraphics" in block, "Set the picture's width to \\linewidth, or use figure* for a wide figure."
            elif kind == "table":
                auto, fix = "\\begin{tabular" in block and by < 300, "Use table* so it spans both columns, or shrink it to fit."
                if not auto:
                    fix = "It is too wide to shrink and stay readable: remove columns or split it in two."
            elif env:
                fix = "Break it over two lines, for example with multline or split."
            else:
                auto = bool(re.search(r"\\texttt\{[^{}]{20,}\}", block))
                what = f"A line of text is {_mm(str(by))} too wide for its column."
                fix = ("Let the long name break over two lines." if auto else
                       "Reword it, or put a long web address or file path in \\url{...} or \\path{...}.")
        out.append(problem("paper", "tall" if tall else "wide", what, fix, rel, first if env else at, auto, by=by,
                           place=[rel, first, last], name=_about(block)))
    return out


def _of_error(e: dict, engine: str | None) -> dict:
    """An error LaTeX reported, with its cause."""
    msg, where = e["message"], {"file": e.get("file"), "line": e.get("line")}
    near = msg.split("(near: ", 1)[1].rstrip(")") if "(near: " in msg else ""
    # MiKTeX and TeX Live install packages in different ways; Tectonic downloads them itself
    get = ("Check that this computer is online and downloads are allowed (Settings > Network), then compile again."
           if engine == "tectonic" else "Install it with MiKTeX Console or tlmgr, then compile again.")
    m = re.search(r"File [`']([^']+)\.(sty|cls|bst|def|fd)' not found", msg)
    if m:
        name = f"{m.group(1)}.{m.group(2)}"
        if m.group(2) == "cls":
            return problem("setup", "package", f"The template's class file {name} is missing.",
                           f"Add the venue's LaTeX files to the project, or: {get[0].lower() + get[1:]}", **where)
        return problem("setup", "package", f"The LaTeX package file {name} isn't installed on this computer.", get, **where)
    m = _PICTURE.search(msg)
    if m:
        name = (m.group(1) or m.group(2)).lstrip("./")
        if "not found" in msg.lower():
            return problem("paper", "picture", f"The picture {name} is missing.", "Add the file to the project.", **where)
        return problem("paper", "picture", f"The picture {name} can't be read: it is missing, damaged or not a real PNG, "
                       "JPG or PDF.", "Open it in another program and save it again as PNG or PDF, then replace it.", **where)
    m = re.search(r"Unicode character (.*?)\s*\(U\+([0-9A-F]+)\)", msg)
    if m:
        return _bad_char(chr(int(m.group(2), 16)), where)
    m = re.search(r"Environment (\S+) undefined", msg)
    if m:
        return problem("paper", "command", f"LaTeX doesn't know the environment {m.group(1)}.",
                       "The package that defines it isn't loaded at the top of the main file, or the name is wrong.", **where)
    if "Undefined control sequence" in msg:
        known = next((q for q, rx in PACKAGE_OF if re.search(rx, near + " ")), "")
        if known:
            return problem("paper", "command", f"The paper uses a command of the package {known} without loading it.",
                           f"Add \\usepackage{{{known}}} at the top of the main file.", auto=True, name="package " + known, **where)
        names = re.findall(r"\\[A-Za-z@]+", near)
        return problem("paper", "command", "LaTeX doesn't know the command" + (f" {names[-1]}" if names else " used here") + ".",
                       "The package that defines it isn't loaded at the top of the main file, or the name is wrong.", **where)
    if re.search(r"font .* not (?:loadable|found)|\.tfm|mktexpk", msg, re.I):
        return problem("setup", "font", f"A font can't be loaded: {msg[:200]}", get, **where)
    if "xdvipdfmx" in msg:
        return problem("setup", "engine", msg[:500], "The text above names the file or font that stopped the PDF.", **where)
    m = re.search(r"Command (\\\S+) unavailable in encoding", msg)
    if m:
        return problem("paper", "command", f"The accent {m.group(1)} can't be printed with this font encoding.",
                       "Add \\usepackage[T1]{fontenc} at the top of the main file.", auto=True, name="package fontenc", **where)
    plain = {"Missing \\begin{document}": "There is text before \\begin{document}: move it below or delete it.",
             "Missing $ inserted": "Math is used outside $...$, or a _ or ^ in normal text needs a backslash.",
             "Extra }": "There is a } too many, or a { is missing before it.",
             "Missing }": "A { is never closed.", "Runaway argument": "A { is never closed.",
             "Misplaced alignment tab": "An & in normal text needs a backslash: \\&.",
             "Extra alignment tab": "A table row has more cells than the table has columns.",
             "ended by": "A \\begin{...} and its \\end{...} don't match.",
             "Too many unprocessed floats": "Too many figures and tables wait for a place: add \\clearpage.",
             "Emergency stop": "LaTeX gave up here: fix the first error above it."}
    fix = next((v for k, v in plain.items() if k in msg), "Open the line and compare it with a part that works.")
    return problem("paper", "latex", msg, fix, **where)


def _of_errors(errors: list[dict], engine: str | None, texts: dict[str, str], exists) -> list[dict]:
    """The LaTeX errors as problems, without the ones that only follow from another: an unknown environment also
    "ends" wrongly, and a picture that can't be read also has no size."""
    out: list[dict] = []
    for e in errors:
        p = _of_error(e, engine)
        msg = e["message"]
        if any(q["kind"] == "picture" for q in out) and re.search(r"Division by 0|Cannot determine size", msg):
            continue
        if any((name := re.search(r"environment (\S+)\.$", q["what"])) and f"\\end{{{name.group(1)}}}" in msg for q in out):
            continue
        if p["kind"] == "picture":
            name = re.search(r"The picture (.+?) (?:is missing|can't be read)", p["what"])
            if name and not p["line"]:
                p.update(_find(name.group(1), texts))
            if name and "can't be read" in p["what"] and not os.path.isabs(name.group(1)) and not exists(name.group(1)):
                p.update(what=f"The picture {name.group(1)} is missing.", fix="Add the file to the project.")
        if "caption@" in msg and any(TWO_CAPTIONS.search(t) for t in texts.values()):
            p = problem("paper", "caption", "A \\caption has a second \\caption inside it.", "Remove the inner \\caption{...}.",
                        p["file"], p["line"], auto=True)
        if any((q["file"], q["line"]) == (p["file"], p["line"]) and (p["kind"] == "latex" or q["what"] == p["what"])
               for q in out if p["line"]):   # one mistake makes LaTeX stumble several times on its line
            continue
        if p["kind"] == "picture" and any(q["what"] == p["what"] for q in out):
            continue
        out.append(p)
    return out


def _bad_char(ch: str, where: dict) -> dict:
    code = f"U+{ord(ch):04X}"
    if ch in INVISIBLE:
        return problem("paper", "character", f"There is an invisible character ({code}) in the text. It often comes with "
                       "copied text.", "Remove it.", auto=True, **where)
    return problem("paper", "character", f"The font has no character \"{ch}\" ({code}), so it is missing in the PDF.",
                   "Write it as a LaTeX command, for example \\'{e} for an accent, or in math mode.", **where)


def _find(what: str, files: dict[str, str]) -> dict:
    """The first place of a text in the project's LaTeX files."""
    for rel, text in files.items():
        if what in text:
            return {"file": rel, "line": text[:text.index(what)].count("\n") + 1}
    return {"file": None, "line": None}


def of_compile(res: dict, log: str, paper_dir: str, main: str) -> list[dict]:
    """The problems of one LaTeX run (latex.compile_project's result and its log)."""
    engine = res.get("engine")
    if res["status"] == "no_engine":
        return [problem("setup", "engine", "No LaTeX engine is installed yet, so no PDF can be made.",
                        "Press \"Set up PDF preview\" in the editor (Windows), or install TeX Live or MiKTeX.")]
    if res["status"] == "crashed":
        return [problem("setup", "engine", res["message"], "Restart the app. If it happens again, reinstall the LaTeX engine.")]
    if res["status"] == "timeout":
        return [problem("setup", "engine", "LaTeX took too long and was stopped.",
                        "Compile again: the first time can be slow while packages download. If it stops again, a very "
                        "large picture or an endless loop in the text is likely.")]
    cache: dict[str, str | None] = {}

    def read(rel: str) -> str | None:
        if rel not in cache:
            path = os.path.join(paper_dir, *rel.split("/"))
            inside = os.path.abspath(path).startswith(os.path.abspath(paper_dir) + os.sep)
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    cache[rel] = f.read() if inside else None
            except OSError:
                cache[rel] = None
        return cache[rel]

    log = unwrapped(log)
    used = {m.group(1) for m in re.finditer(r"\((?:\./)?([\w./-]+\.tex)\b", log)} | {main}
    texts = {rel: text for rel in sorted(used, key=lambda r: r != main) if (text := read(rel)) is not None}

    def bibs() -> dict[str, str]:
        names = [n for n in sorted(os.listdir(paper_dir)) if n.lower().endswith(".bib")] if os.path.isdir(paper_dir) else []
        return {n: t for n in names if (t := read(n)) is not None}
    out = _of_errors(res["errors"], engine, texts, lambda rel: os.path.isfile(os.path.join(paper_dir, *rel.split("/"))))
    done = {p["what"] for p in out if p["kind"] == "character"}
    for ch in dict.fromkeys(m.group(1) for m in _LOST_CHAR.finditer(re.sub(r"(?m)^Missing character: .*nullfont.*$", "", log))):
        where = _find(ch, texts)
        if not where["file"]:
            where = _find(ch, bibs())
        if where["file"] and (p := _bad_char(ch, where))["what"] not in done:   # characters of packages don't matter
            out.append(p)
    fonts = res.get("fonts") or []
    for used_font in dict.fromkeys(f["used"] for f in fonts):
        names = ", ".join(f["font"] for f in fonts if f["used"] == used_font)
        out.append(problem("setup", "font", f"This computer doesn't have {names}. LaTeX used {used_font} instead, so the PDF "
                           "doesn't look like the template.",
                           "Install MiKTeX or TeX Live and restart the app: PaperScriptor then uses it instead of Tectonic."
                           if engine == "tectonic" else "Install the font package in MiKTeX or TeX Live, then compile again."))
    out += _too_big(log, main, read)
    seen = set()
    for m in _UNDEFINED.finditer(log):
        kind, key = m.group(1), m.group(2)
        if (kind, key) in seen or res["status"] == "no_pdf":   # an unfinished run has no numbers yet
            continue
        seen.add((kind, key))
        where = {"file": None, "line": None}
        for rel, text in texts.items():
            hit = re.search(r"\\\w*(?:ref|cite)\w*\*?(?:\[[^\]]*\])*\{[^}]*" + re.escape(key), text)
            if hit:
                where = {"file": rel, "line": text[:hit.start()].count("\n") + 1}
                break
        out.append(problem("paper", "reference", f"The text points to \"{key}\", which doesn't exist, so the PDF shows ??.",
                           "Correct the name, or add \\label{" + key + "} to the figure, table or section.", **where)
                   if kind == "Reference" else
                   problem("paper", "citation", f"The citation \"{key}\" has no entry in the reference list, so the PDF shows ?.",
                           "Add the paper to the .bib file, or ask the chat to find it.", **where))
    for p in out:
        if p["line"] and not p["file"]:     # Tectonic names no file for the main one
            p["file"] = main
        if (p["file"] or "").endswith(".bbl"):     # BibTeX writes that file: the place to change is in the .bib
            ch = re.search(r"\(U\+([0-9A-F]+)\)", p["what"])
            p.update(_find(chr(int(ch.group(1), 16)), bibs()) if ch else {"file": None, "line": None})
            if not p["file"]:
                p["what"] = "In the reference list: " + p["what"]
    if len(out) > 1:                        # LaTeX's last words after an error say nothing new
        out = [p for p in out if not re.search(r"^Emergency stop|Fatal error occurred", p["what"])] or out[:1]
    if not res["pdf"] and not out:
        out.append(problem("setup", "engine", f"No PDF was made. The engine's last message: {res['message']}",
                           "Compile again. If it stays, reinstall the LaTeX engine."))
    return out


# --------------------------------------------------------------------------- #
# Model calls
# --------------------------------------------------------------------------- #
_MODEL_CAUSES = (
    ("setup", r"isn't running|start the ollama|ollama serve", "Start the Ollama app, then try again."),
    ("setup", r"isn't installed in ollama|ollama pull", "Download the model on the home page, then try again."),
    ("setup", r"key has expired", "Enter the new key in the Models card, or in the .env file and start the app again."),
    ("setup", r"\(401\)|api key", "Check the OpenRouter key in the Models card."),
    ("setup", r"\(402\)|out of credits", "Add credits at openrouter.ai, or pick a local model."),
    ("setup", r"is off in \w+ mode|(?:offline|hybrid) mode allows", "Change the network mode in Settings, or pick a local model."),
    ("setup", r"out of memory|more system memory", "Pick a smaller model, or close other programs."),
    ("model", r"context (?:length|window)|maximum context", "The text is too long for this model: pick one that reads more."),
    ("model", r"no answer|writes no text|still thinking|empty response|did not return",
     "Try again with less reasoning effort, or pick another model."),
    ("service", r"\b(?:429|5\d\d)\b|after retries|time(?:d )?out|connection", "Wait a minute and try again, or pick another model."),
)


def of_failure(message: str) -> dict | None:
    """The cause of a model call that failed, or None when the message fits no known one."""
    for cause, rx, fix in _MODEL_CAUSES:
        if re.search(rx, message, re.I):
            return problem(cause, "answer", message, fix)
    return None


def explained(message: str) -> str:
    """A failed model call's message with its cause and what to do, where they are known."""
    p = of_failure(message)
    return f"{message} (Cause: {CAUSES[p['cause']]}. {p['fix']})" if p else message


CAUSES = {"setup": "Your setup", "paper": "Paper", "venue": "Venue rule", "model": "AI model", "service": "Online service", "app": "PaperScriptor"}


def verdict(problems: list[dict]) -> str:
    """One sentence on whose fault it is, for the run log and the editor."""
    causes = {p["cause"] for p in problems}
    if not causes:
        return ""
    if causes == {"setup"}:
        return "The cause is this computer's setup, not the AI model or your paper."
    if "setup" in causes and "model" not in causes:
        return "Part of this is this computer's setup, not the AI model."
    return ""
