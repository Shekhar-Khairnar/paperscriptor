"""Figures and tables that follow the results (charts.py, tables.py), and diagrams (diagrams.py), inside a project.

figures/x.figure.json is drawn as figures/x.pdf before every compile, whenever the results or the file changed.
tables/x.table.json is written as tables/x.tex, a text file: that happens when it is saved, in a results refresh and
from the Issues tab. A written table that someone changed by hand is left alone.

figures/x.drawio is drawn as figures/x.pdf when it changed. A PDF that isn't ours (exported from draw.io) stays. A model
describes a diagram in figures/x.diagram.json, and the app turns that into the .drawio file."""

import base64
import hashlib
import json
import os
import posixpath
import re
import uuid

from .. import charts, diagnosis, diagrams, evidence, fit, journal, locking, tables
from ..evidence import measures as meaning
from .project import (BETTER_FILE, WorkspaceError, _abs, _braced, _by_hand, _commit, _event, _paper, _put_files, _read, _snapshot, _all_or_nothing, load_state,
                      safe_rel, save_state)

SUFFIX = {"figure": ".figure.json", "table": ".table.json"}
DIAGRAM, DESCRIBED = ".drawio", ".diagram.json"
MARK = b"%PaperScriptor diagram "      # the last line of a PDF drawn from a .drawio file, with what it was drawn from
VERSION = 1      # of the drawings: a new look draws every figure again


def kind_of(path: str) -> str:
    return next((k for k, s in SUFFIX.items() if path.endswith(s)), "")


def out_of(path: str) -> str:
    kind = kind_of(path)
    return path[:-len(SUFFIX[kind])] + (".pdf" if kind == "figure" else ".tex")


class Results:
    """The active results of a project."""

    def __init__(self, run: str, observations: list[dict] | None = None):
        store = evidence.open_store(run) if evidence.has_store(run) else None
        self.all = observations if observations is not None else store.observations() if store else []
        self.names = {s["id"]: s["display_name"] for s in store.list_sources()} if store else {}

    def of(self, spec: dict) -> list[dict]:
        name = spec.get("results") if isinstance(spec, dict) else None
        if not name:
            return self.all
        if name not in self.names.values():
            raise charts.SpecError(f"This project has no results file \"{name}\". It has: {', '.join(self.names.values()) or 'none'}.")
        return [o for o in self.all if self.names.get(o["source_id"]) == name]


def _spec(text: str) -> dict:
    try:
        return json.loads(text)
    except ValueError as e:
        raise charts.SpecError(f"The file isn't valid JSON: {e}")


def _wrong(path: str, message: str) -> dict:
    return diagnosis.problem("paper", "live", f"{path} can't be used: {message}", "Open the file, or make it again with New figure in "
                             "the Evidence tab.", path, 1, name=path, level="must", rule="")


def _write(path: str, data: bytes) -> None:
    """Whole or not at all, also when two builds draw the same picture at once."""
    part = f"{path}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        with open(part, "wb") as f:
            f.write(data)
        journal.patiently(os.replace, part, path)
    finally:
        if os.path.exists(part):
            os.remove(part)


def draw(run: str, folder: str | None = None) -> list[dict]:
    """Draw the figures of a project, or of a copy of it in folder, that are missing or out of date. Returns the problems.
    A project without results (another computer) keeps the pictures it has."""
    folder = folder or _paper(run)
    wrong = _diagrams(folder)
    specs = [os.path.join(d, f) for d, _, files in os.walk(folder) for f in files if f.endswith(SUFFIX["figure"])]
    if not specs:
        return wrong
    results, out = Results(run), wrong
    cache = os.path.join(run, "build", "figures")
    os.makedirs(cache, exist_ok=True)
    for full in sorted(specs):
        rel = os.path.relpath(full, folder).replace("\\", "/")
        target = os.path.join(folder, *out_of(rel).split("/"))
        if not results.all and os.path.exists(target):
            continue
        try:
            spec = _spec(_read(full))
            chart, _ = charts.vega_spec(spec, results.of(spec))
            key = hashlib.sha256(json.dumps([VERSION, chart], sort_keys=True).encode()).hexdigest()[:24]
            kept = os.path.join(cache, key + ".pdf")
            if not os.path.exists(kept):
                data, _ = charts.draw(spec, results.of(spec))
                _write(kept, data)
            with open(kept, "rb") as f:
                data = f.read()
            if not os.path.exists(target) or open(target, "rb").read() != data:
                _write(target, data)
        except charts.SpecError as e:
            out.append(_wrong(rel, str(e)))
        except OSError as e:
            out.append(_wrong(rel, f"its picture can't be saved ({e.strerror})."))
    return out


def is_drawn(path: str) -> bool:
    """A picture this module drew from a .drawio file."""
    try:
        with open(path, "rb") as f:
            f.seek(max(0, os.path.getsize(path) - 120))
            return MARK in f.read()
    except OSError:
        return False


def _diagrams(folder: str) -> list[dict]:
    """Draw each .drawio file that changed as the PDF beside it. A PDF that came from somewhere else is left alone."""
    out = []
    for full in sorted(os.path.join(d, f) for d, _, files in os.walk(folder) for f in files if f.lower().endswith(DIAGRAM)):
        rel, target = os.path.relpath(full, folder).replace("\\", "/"), full[:-len(DIAGRAM)] + ".pdf"
        try:
            with open(full, "rb") as f:
                text = f.read().decode("utf-8", "replace")
            mark = MARK + hashlib.sha256(f"{VERSION}|{text}".encode()).hexdigest()[:24].encode() + b"\n"
            if os.path.exists(target):
                with open(target, "rb") as f:
                    f.seek(max(0, os.path.getsize(target) - 120))
                    end = f.read()
                if MARK not in end or end.endswith(mark):
                    continue
            data, _ = diagrams.draw(text)
            _write(target, data.rstrip(b"\n") + b"\n" + mark)
        except charts.SpecError as e:
            out.append(diagnosis.problem("paper", "live", f"The diagram {rel} can't be drawn: {e}", "Open it in draw.io and save it again, or export it there as PDF.",
                                         rel, None, name=rel, level="must", rule=""))
        except OSError as e:
            out.append(diagnosis.problem("paper", "live", f"The picture of {rel} can't be saved ({e.strerror}).", "Close the PDF in other programs.", rel, None, name=rel, level="must", rule=""))
    return out


def _room(name: str, texts: dict[str, str]) -> str:
    """The width the paper has for this diagram: a column or the page (figure*) in a two-column paper, else the text. Empty: not placed yet."""
    papers = [re.sub(r"(?<!\\)%.*", "", t) for p, t in texts.items() if p.endswith(".tex")]
    if not any(fit.two_columns(t) for t in papers if "\\documentclass" in t):
        return "text" if any("\\documentclass" in t for t in papers) else ""
    for t in papers:
        for m in re.finditer(r"\\begin\{figure(\*?)\}(.*?)\\end\{figure\1\}", t, re.S):
            if re.search(rf"[{{/]{re.escape(name)}(?:\.pdf)?\s*\}}", m.group(2)):
                return "full" if m.group(1) else "column"
    return ""


def described(new: dict[str, str], old: dict[str, str]) -> list[str]:
    """Turn the diagrams a model described into .drawio files, in place. Returns notes for the author."""
    notes = []
    for path in [p for p in new if p.lower().endswith(DESCRIBED) and new[p] != old.get(p)]:
        text = new.pop(path)
        target = path[:-len(DESCRIBED)] + DIAGRAM
        try:
            spec, room = _spec(text), _room(posixpath.basename(target)[:-len(DIAGRAM)], new)
            if not isinstance(spec, dict):
                raise charts.SpecError("A diagram is a JSON object with \"nodes\" and \"edges\".")
            if room and not (room == "text" and spec.get("width") == "column"):
                spec["width"] = room              # the figure it stands in decides, not the model
            new[target], width, said = diagrams.make(spec)
            notes += said
            if width == "full" and not room:
                notes.append(f"{posixpath.basename(target)} is as wide as the page: use figure* in a two-column paper.")
        except charts.SpecError as e:
            notes.append(f"The diagram {target} wasn't made: {e}")
    return notes


def _table(path: str, text: str, results: Results) -> tuple[str, str]:
    spec = _spec(text)
    table = tables.make(spec, results.of(spec))
    return tables.latex(table, path), table.note


def written(texts: dict[str, str], results: Results) -> tuple[dict[str, str], list[dict]]:
    """({path: the table as it should be} for the tables that differ from the results, the problems)."""
    new, wrong = {}, []
    if not results.all:
        return new, wrong
    for path, text in texts.items():
        if kind_of(path) != "table":
            continue
        out = out_of(path)
        if out in texts and tables.edited(texts[out]):
            continue
        try:
            tex = _table(path, text, results)[0]
        except charts.SpecError as e:
            wrong.append(_wrong(path, str(e)))
            continue
        if texts.get(out, "").replace("\r\n", "\n") != tex:
            new[out] = tex
    return new, wrong


# --------------------------------------------------------------------------- #
# Captions: the sentences the app wrote ("Error bars are ...") follow the figure, the author's own words stay
# --------------------------------------------------------------------------- #
_FLOAT = re.compile(r"\\begin\{(figure|table)(\*?)\}.*?\\end\{\1\2\}", re.S)
_OVER = r"\d+(?: to \d+)? \w+"
_BARS = re.compile(r"\berror bars?\b|\bconfidence intervals?\b|\b95\s*\\?%\s*(?:CIs?|intervals?)\b", re.I)


def _note(path: str, text: str, results: Results) -> str | None:
    """What the app says about a figure or table in its caption; None when it can't be made."""
    try:
        spec = _spec(text)
        return _table(path, text, results)[1] if kind_of(path) == "table" else charts.vega_spec(spec, results.of(spec))[1]
    except charts.SpecError:
        return None


def _ours(text: str, results: Results) -> re.Pattern:
    """The sentences the app writes about this figure or table, whatever it showed before."""
    names = _spec(text).get("names") or {}
    every = {tables.escape(charts.pretty(m, n)) for m in charts.measures_of(results.all) for n in (names, None)}
    one = rf"(?:{'|'.join(sorted(map(re.escape, every), key=len, reverse=True)) or '(?!)'})(?: \([^()]{{1,14}}\))?"
    return re.compile("(?:" + "|".join((
        rf"Error bars are 95\\% confidence intervals of the mean over {_OVER}\.", r"Error bars are one standard deviation\.",
        rf"Each cell shows {one}(?:, (?:lower|higher) is better)?(?: and {one}(?:, (?:lower|higher) is better)?)*\.",
        rf"Mean \$\\pm\$ standard deviation(?: over {_OVER})?\.",
        r"Bold: the best value(?: and those within the variation between runs \(t-test, \$p \\geq 0\.05\$\))?\.")) + r")\s*")


def _own_sentences(said: str, ours: re.Pattern) -> list[re.Match]:
    """Where the app's sentences are in a caption: whole sentences only, never the end of one the author wrote."""
    return [m for m in ours.finditer(said) if re.search(r"(?:^|[.!?][)}\]'\"]*)\s*$", said[:m.start()])]


def _caption(texts: dict[str, str], path: str) -> tuple[str, int, int] | None:
    """(file, start, end) of the caption of this figure or table; None when it shares its float with another."""
    parts = out_of(path)[:-4].split("/")
    refs = {"/".join(parts[i:]) for i in range(max(1, len(parts) - 1))}
    for p, text in texts.items():
        for m in _FLOAT.finditer(text) if p.endswith(".tex") and not is_written(p, texts) else ():
            shown = re.findall(r"\\(?:includegraphics|input)\*?\s*(?:\[[^\]]*\]\s*)?\{([^{}]+)\}", m.group(0))
            if not any(re.sub(r"\.(?:pdf|tex)$", "", s.strip()).removeprefix("./") in refs for s in shown):
                continue
            head = re.search(r"\\caption\*?\s*(?:\[[^\]]*\]\s*)?(?=\{)", m.group(0))
            if len(shown) == 1 and head:
                start = m.start() + head.end() + 1
                return p, start, start + len(_braced(text, start - 1))
            return None
    return None


def captions(texts: dict[str, str], results: Results, only=None, add: bool = False) -> dict[str, str]:
    """{file: text} with the app's sentences in the captions as the figures and tables (only: these) are now. add: put
    the sentence there when the caption has none."""
    new: dict[str, str] = {}
    for path in [p for p in texts if kind_of(p) and (only is None or p in only)] if results.all else []:
        now, at = _note(path, texts[path], results), _caption({**texts, **new}, path)
        if now is None or at is None:
            continue
        file, start, end = at
        text = new.get(file, texts[file])
        said = text[start:end]
        found = _own_sentences(said, _ours(texts[path], results))
        if found:
            ends = [m.end() for m in found]
            rest = "".join(said[a:b] for a, b in zip(ends, [m.start() for m in found[1:]] + [len(said)]))
            words = " ".join(x for x in (said[:found[0].start()].rstrip(), now, rest.strip()) if x)
            if " ".join(words.split()) == " ".join(said.split()):
                continue
        elif add and now:
            words = said.rstrip() + ("" if said.rstrip()[-1:] in ".!?" else ".") + " " + now
        else:
            continue
        new[file] = text[:start] + words + text[end:]
    return new


def _outdated(texts: dict[str, str], results: Results) -> list[dict]:
    """Captions that describe a figure or table as it was."""
    out = []
    for path in [p for p in texts if kind_of(p)] if results.all else []:
        name = out_of(path)
        at = _caption(texts, path)
        if not at:
            continue
        line = texts[at[0]].count("\n", 0, at[1]) + 1
        if captions(texts, results, {path}):
            out.append(diagnosis.problem("paper", "live_caption", f"The caption of {name} describes it as it was before.", "Write the app's sentence in it again.",
                                         at[0], line, True, name=path, about=path, level="must", rule=""))
        elif kind_of(path) == "figure" and "Error bars" not in (_note(path, texts[path], results) or "Error bars") and _BARS.search(texts[at[0]][at[1]:at[2]]):
            out.append(diagnosis.problem("paper", "live_caption", f"The caption of {name} describes error bars, but the figure has none.",
                                         "Take that out of the caption, or choose another chart.", at[0], line, name=path, about=path, level="must", rule=""))
    return out


def issues(run: str, texts: dict[str, str]) -> list[dict]:
    """Tables and captions that no longer say what the results say."""
    if not any(kind_of(p) for p in texts):
        return []
    results = Results(run)
    new, wrong = written(texts, results)
    return wrong + _outdated(texts, results) + [diagnosis.problem("paper", "table", f"The table {out} no longer matches the results.", "Write it again from the results.",
                                      out, 1, True, name=out, level="must", rule="") for out in new]


def fill(run: str, new: dict[str, str], old: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    """What a chat edit's figures and tables give: (the written tables and the captions of the files it changed, notes for the author)."""
    changed = {p for p, t in new.items() if kind_of(p) and t != old.get(p)}
    if not changed:
        return {}, []
    results = Results(run)
    wrote, wrong = written({p: t for p, t in new.items() if kind_of(p) != "table" or p in changed}, results)
    for p in changed:
        if kind_of(p) == "figure":
            try:
                spec = _spec(new[p])
                charts.vega_spec(spec, results.of(spec))
            except charts.SpecError as e:
                wrong.append(_wrong(p, str(e)))
    wrote |= captions({**new, **wrote}, results, changed)
    return wrote, [w["what"] for w in wrong]


def is_written(path: str, texts: dict[str, str]) -> bool:
    """A table this module writes from the results: its numbers don't come from a model."""
    return path.endswith(".tex") and path[:-4] + SUFFIX["table"] in texts


# --------------------------------------------------------------------------- #
# The editor's panel
# --------------------------------------------------------------------------- #
def options(run: str) -> dict:
    """What a figure or table can show, and the ones the project has."""
    results = Results(run)
    dims = {d: charts.values_of(results.all, d)[:60] for d in sorted({d for o in results.all for d in o["dims"] if d != "metric"})}
    items = []
    for path, text in _snapshot(run).items():
        if kind := kind_of(path):
            try:
                spec, wrong = _spec(text), ""
            except charts.SpecError as e:
                spec, wrong = {}, str(e)
            items.append({"path": path, "kind": kind, "out": out_of(path), "spec": spec, "problem": wrong})
    said = meaning.own(evidence.open_store(run).dir) if results.all else {}
    return {"measures": [{"id": m, "label": charts.pretty(m), "better": said.get(m), "name_says": meaning.direction(m)} for m in charts.measures_of(results.all)],
            "columns": {d: v for d, v in dims.items() if v}, "repeats": [d for d in ("seed", "fold", "run") if dims.get(d)],
            "sources": sorted(set(results.names.values())), "charts": charts.CHARTS, "styles": charts.STYLES, "items": items}


def _shows(text: str, metric: str) -> bool:
    try:
        spec = _spec(text)
    except charts.SpecError:
        return False
    return isinstance(spec, dict) and metric in charts.as_list(spec.get("measures")) + charts.as_list(spec.get("measure"))


def say_better(run: str, metric: str, value: str | None) -> dict:
    """The author says which way is better for a measure: higher, lower, "" (neither) or None (as its name says). The
    tables and captions that show it are written again, and all of it is one version, so going back brings it back."""
    results = Results(run)
    if metric not in charts.measures_of(results.all):
        raise WorkspaceError(f"The results have no measure \"{metric}\". They have: {', '.join(charts.measures_of(results.all)) or 'none'}.", 404)
    if value is not None and value not in meaning.BETTER:
        raise WorkspaceError("Say higher, lower or neither.")
    folder = evidence.open_store(run).dir
    with locking.project_lock(run):
        if meaning.own(folder).get(metric) != value:
            state, texts = load_state(run), _snapshot(run)
            way = meaning.direction(metric) if value is None else value
            results.all = [{**o, "better": way} if o["metric"] == metric else o for o in results.all]
            about = {p for p, t in texts.items() if kind_of(p) and _shows(t, metric)}
            new = written({p: t for p, t in texts.items() if kind_of(p) != "table" or p in about}, results)[0]
            new |= captions({**texts, **new}, results, about)
            what = f"Better {charts.pretty(metric)}: {way or 'neither'}"
            with _by_hand(run, "choosing which way is better", list(new), [BETTER_FILE]):
                meaning.say(folder, metric, value)
                _put_files(run, new)
                version = _commit(run, state, what)
                _event(state, f"{what}{', so ' + ', '.join(sorted(new)) + ' changed' if new else ''} (version {version}).", version)
                save_state(run, state)
    return options(run)


def preview(run: str, kind: str, spec: dict) -> dict:
    """The figure as a PNG (base64), or the table's cells, with a sentence for the caption. Nothing is saved."""
    results = Results(run)
    if not results.all:
        raise WorkspaceError("Add your results first (Evidence tab, Add results).", 409)
    try:
        if kind == "figure":
            png, note = charts.draw(spec, results.of(spec), "png")
            return {"png": base64.b64encode(png).decode(), "note": note}
        table = tables.make(spec, results.of(spec))
        return {"heads": table.heads, "rows": table.rows, "note": table.note}
    except charts.SpecError as e:
        raise WorkspaceError(str(e), 422)


def _place(text: str, line: int | None) -> int:
    """Where a new figure or table goes: the end of the paragraph at this line (1-based), outside any environment; else
    the end of the results section; else the end of the text."""
    end = re.search(r"\\(?:bibliography\s*\{|begin\{thebibliography\}|appendix\b|backmatter\b|end\{document\})", text)
    last = end.start() if end else len(text)
    start = text.find("\\begin{document}")
    start = start + len("\\begin{document}") if start >= 0 else 0
    at = None
    if line:
        at = sum(len(row) + 1 for row in text.split("\n")[:line]) - 1
    else:
        heads = [m for m in re.finditer(r"\\section\*?\s*\{([^}]*)\}", text)]
        for i, m in enumerate(heads):
            if re.search(r"result|experiment|evaluation", m.group(1), re.I):
                return heads[i + 1].start() if i + 1 < len(heads) and heads[i + 1].start() < last else last
    if at is None or not start <= at <= last:
        return last
    for m in re.finditer(r"\n[ \t]*\n|\Z", text[at:last]):
        before = re.sub(r"(?<!\\)%.*", "", text[start:at + m.start()])
        if before.count("\\begin{") == before.count("\\end{"):
            return at + m.start()
    return last


def save(run: str, kind: str, spec: dict, name: str, caption: str = "", path: str = "", file: str = "", line: int | None = None,
         insert: bool = True) -> dict:
    """Save a figure or table as one version: its file, the written table, and (new ones) its place in the paper with a
    caption and a label. path: the file to change; without it, a new one called name."""
    if kind not in SUFFIX:
        raise WorkspaceError("Choose figure or table.")
    said = preview(run, kind, spec)
    with locking.project_lock(run):
        state, texts = load_state(run), _snapshot(run)
        main = state["main"]
        if path:
            if path not in texts or kind_of(path) != kind:
                raise WorkspaceError("That figure or table isn't in the project any more.", 404)
        else:
            stem = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or kind
            folder = posixpath.dirname(main)
            base = posixpath.join(folder, "figures" if kind == "figure" else "tables", stem)
            n, path = 2, safe_rel(base + SUFFIX[kind])
            while path in texts or os.path.exists(_abs(run, out_of(path))):
                path, n = safe_rel(f"{base}-{n}{SUFFIX[kind]}"), n + 1
        new = {path: json.dumps(spec, indent=2, ensure_ascii=False) + "\n"}
        out = out_of(path)
        if kind == "table":
            new[out] = _table(path, new[path], Results(run))[0]
        label = f"{'fig' if kind == 'figure' else 'tab'}:{posixpath.basename(path)[:-len(SUFFIX[kind])]}"
        used = any(re.search(rf"\{{{re.escape(ref)}(?:\.pdf|\.tex)?\}}", t) for p, t in texts.items() if p.endswith(".tex")
                   for ref in {out[:-4], posixpath.relpath(out[:-4], posixpath.dirname(main) or ".")})
        if insert and not used:
            target = file if file in texts and file.endswith(".tex") and not is_written(file, texts) else main
            try:
                words = tables.caption(caption.strip() or name.strip())
            except charts.SpecError as e:
                raise WorkspaceError(str(e), 422)
            words = " ".join(x for x in (words + ("." if caption.strip() and words[-1:] not in ".!?" else ""), said["note"]) if x)
            ref = posixpath.relpath(out[:-4], posixpath.dirname(main) or ".")
            star = "*" if kind == "figure" and spec.get("width") == "full" else ""
            if kind == "figure":
                block = (f"\\begin{{figure{star}}}[t]\n\\centering\n\\includegraphics{{{ref}.pdf}}\n\\caption{{{words}}}\n\\label{{{label}}}\n"
                         f"\\end{{figure{star}}}")
            else:
                block = f"\\begin{{table}}[t]\n\\centering\n\\small\n\\caption{{{words}}}\n\\label{{{label}}}\n\\input{{{ref}}}\n\\end{{table}}"
            at = _place(texts[target], line if target == file else None)
            text = texts[target]
            new[target] = text[:at].rstrip("\n") + "\n\n" + block + "\n\n" + text[at:].lstrip("\n")
            new[main] = fit.with_package(new.get(main, texts[main]), "graphicx" if kind == "figure" else "booktabs")
        elif path in texts:
            results = Results(run)
            new |= captions({**texts, **new}, results, {path}, add=_note(path, texts[path], results) == "")
        changed = {p: t for p, t in new.items() if t != texts.get(p)}
        if changed:
            what = f"{kind.capitalize()} {posixpath.basename(out)[:-4]} from the results"
            with _all_or_nothing(run, "save a figure or table", list(changed)):
                _put_files(run, changed)
                version = _commit(run, state, what)
                _event(state, f"{what} (version {version}).", version)
                save_state(run, state)
    return {"path": path, "out": out, "label": label, "note": said["note"]}


DIAGRAM_GUIDE = """--- DIAGRAMS ---
To draw a diagram (the method, an architecture, a pipeline), create figures/NAME.diagram.json and use
\\includegraphics{figures/NAME.pdf} (no width option) in a figure with a caption and a label. Describe what is connected; the
app places the boxes, draws them and keeps the result as figures/NAME.drawio, which the author can edit in draw.io.
{"width": "column", "nodes": [{"id": "enc", "label": "Text encoder", "detail": "BERT-base", "kind": "model", "group": "g1"}, {"id": "fuse", "label": "Gated fusion", "kind": "model"}],
 "edges": [{"from": "enc", "to": "fuse", "label": "text vector", "style": "dashed"}], "groups": [{"id": "g1", "label": "Encoders"}], "highlight": ["fuse"]}
- kind: step, model (learned), data (a store), input, output, decision, note (text alone). highlight: the paper's own part, one or two boxes.
- width: "column", "text" (one-column paper) or "full" (figure*). Leave it out to let the app choose. direction: "right" or "down", optional.
- 4 to 10 boxes. A reader must understand it in a few seconds: one idea in each box, and no box or arrow that the message doesn't need.
  groups: only around two or more boxes.
- Few words. label: a name of 1 to 3 words, never a sentence. detail: only when the reader needs it, at most 5 words (a size, a model name).
  Text on an arrow: only what isn't clear without it, 1 to 3 words. Explain the rest in the caption or the text.
- icon: a small symbol beside the name. Leave it out: the app finds one that fits the name. Give one only when the name doesn't say what the
  box is ("Stage 2"); "none": no icon in this box; "icons": false for the whole diagram. Icons: """ + ", ".join(diagrams.ICONS) + """.
- Don't set fonts, sizes, colors or bold: the app sizes the text and the boxes, and makes the names of groups, of highlighted boxes and of boxes with a detail bold.
- Plain text with Unicode for symbols (no LaTeX). Only what the paper says, nothing invented.
- Refer to the figure in the text, in the sentence that describes what it shows.
- To change an existing diagram, write its whole description again: the new one replaces the .drawio file. For a new word in a label,
  edit the text in the .drawio file instead, so the author's own arrangement stays.
Never draw with TikZ unless the author asks for it.
"""
ASKS = re.compile(r"\b(?:diagram|drawio|draw\.io|draw|flow ?chart|architecture|pipeline figure|schematic|block diagram|overview figure|sketch)\b", re.I)


GUIDE = """--- FIGURES AND TABLES FROM THE RESULTS ---
The project has checked results, so you can add a figure or a table that the app draws from them. Never type its numbers.
- Figure: create figures/NAME.figure.json and use \\includegraphics{figures/NAME.pdf} (no width option). Example:
  {"chart": "bar", "measure": "f1", "x": "model", "color": "dataset", "where": {"split": "test"}, "highlight": "ours"}
  chart: bar, dot, line (numbers on x), strip (single runs), heatmap (x and color). style: clean, journal, mono.
  width: "column" (3.25 in), "text" (5.5 in) or "full" (6.875 in, in figure*). Also: order, names (labels), percent, decimals, colors.
- Table: create tables/NAME.table.json and use \\input{tables/NAME} inside a table environment (needs booktabs). Example:
  {"measures": ["f1", "recall"], "rows": "model", "columns": "dataset", "where": {"split": "test"}}
  The app writes tables/NAME.tex, with the best values in bold. Never edit that file.
- "where" must leave one result for each mark or cell; repeated seeds, folds or runs are averaged by themselves, and every figure then shows their
  95% intervals without being asked: there is no option for it. "percent": false keeps 0.82 instead of 82.0; use it when the text does.
- Refer to each new figure or table in the text.
"""


def guide(run: str) -> str:
    """What the chat needs to know to make figures and tables from this project's results; empty without results."""
    results = Results(run)
    if not results.all:
        return ""
    have = options(run)
    columns = "; ".join(f"{d}: {', '.join(v[:12])}{', …' if len(v) > 12 else ''}" for d, v in have["columns"].items())
    return GUIDE + f"Measures: {', '.join(m['id'] for m in have['measures'][:40])}\nColumns and their values: {columns[:3000]}\n"
