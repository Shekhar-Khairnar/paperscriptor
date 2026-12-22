"""Projects on disk: paths, the file list, state, versions, listing, and changes made by hand."""

import difflib
import functools
import json
import os
import posixpath
import re
import shutil
import threading
import time

from .. import config, evidence, guards, ingest, journal, latex, llm, locking
from .merge import merge3, text_hash


PID_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{8}$")
TEXT_EXT = {".tex", ".bib", ".sty", ".cls", ".bst", ".txt", ".md", ".csv", ".tsv", ".json", ".cfg", ".def", ".clo",
            ".bbx", ".cbx", ".lbx", ".dtx", ".ins", ".ltx", ".tikz", ".yaml", ".yml", ".bbl"}
BUILD_EXT = (".aux", ".log", ".out", ".blg", ".fls", ".fdb_latexmk", ".synctex.gz", ".toc", ".lof", ".lot", ".xdv",
             ".nav", ".snm", ".vrb", ".run.xml", ".bcf", ".tmp")
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp"}
MAX_TEXT = 2_000_000                 # larger text files are not versioned or edited
MAX_UPLOAD = 50 * 1024 * 1024
MAX_CONTEXT_CHARS = 600_000          # project text sent to the model per request
MAX_INPUT_CHARS = 150_000
HISTORY_TURNS = 8
_busy: dict[str, llm.Job] = {}
_busy_guard = threading.Lock()


class WorkspaceError(Exception):
    def __init__(self, msg: str, code: int = 400):
        super().__init__(msg)
        self.code = code


def _locked(fn):
    """A change to a project (first argument: its folder) runs while holding the project's lock, after any change
    that was interrupted before has been rolled back."""
    @functools.wraps(fn)
    def wrapper(run, *args, **kwargs):
        journal.recover(run)
        with locking.project_lock(run):
            return fn(run, *args, **kwargs)
    return wrapper


# --------------------------------------------------------------------------- #
# Paths and files
# --------------------------------------------------------------------------- #
def run_dir(runs_root: str, pid: str) -> str:
    if not PID_RE.match(pid or ""):
        raise WorkspaceError("Unknown project.", 404)
    path = os.path.join(runs_root, pid)
    if not os.path.isdir(os.path.join(path, "paper")):
        raise WorkspaceError("This project has no paper yet.", 404)
    return path


def _paper(run: str) -> str:
    return os.path.join(run, "paper")


def safe_rel(rel: str) -> str:
    """Normalise a project-relative path; refuse anything that could leave the project folder."""
    rel = (rel or "").replace("\\", "/").strip().strip("/")
    norm = posixpath.normpath(rel) if rel else ""
    parts = norm.split("/")
    if (not norm or norm == "." or norm.startswith("../") or norm == ".." or ":" in parts[0]
            or any(p.startswith(".") or p == "__MACOSX" for p in parts)):
        raise WorkspaceError(f"'{rel}' is not a valid file name.")
    return norm


def _abs(run: str, rel: str) -> str:
    return os.path.join(_paper(run), *safe_rel(rel).split("/"))


def _ext(rel: str) -> str:
    low = rel.lower()
    return ".synctex.gz" if low.endswith(".synctex.gz") else os.path.splitext(low)[1]


def is_text(rel: str) -> bool:
    return _ext(rel) in TEXT_EXT


def _read(path: str, limit: int | None = None) -> str:
    if not os.path.exists(path):
        return ""
    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read()
    return text[:limit] if limit else text


def _write(path: str, text: str):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)


def _all_files(run: str) -> list[str]:
    paper, out = _paper(run), []
    for root, dirs, files in os.walk(paper):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d != "__MACOSX"]
        for name in files:
            if name.startswith(".") or name.endswith(".tmp"):
                continue
            out.append(os.path.relpath(os.path.join(root, name), paper).replace("\\", "/"))
    return sorted(out, key=str.lower)


def list_folders(run: str) -> list[str]:
    """Every folder in the project, empty ones included."""
    paper, out = _paper(run), []
    for root, dirs, _ in os.walk(paper):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d != "__MACOSX"]
        out += [os.path.relpath(os.path.join(root, d), paper).replace("\\", "/") for d in dirs]
    return sorted(out, key=str.lower)


def drop_empty_folders(run: str, paths) -> None:
    """Remove the folders these files were in if nothing is left in them (a file moved or deleted by the chat or by
    going back to a version)."""
    for rel in paths:
        folder = posixpath.dirname(rel)
        while folder:
            try:
                os.rmdir(_abs(run, folder))  # only removes an empty folder
            except (OSError, WorkspaceError):
                break
            folder = posixpath.dirname(folder)


def _new_path(rel: str) -> str:
    """A path for something new: a valid name on every system, without spaces or dots at the ends of its parts."""
    rel = safe_rel(rel)
    for part in rel.split("/"):
        if re.search(r'[<>:"|?*\x00-\x1f]', part) or part != part.strip() or part.endswith("."):
            raise WorkspaceError(f"'{part}' can't be used as a name. Leave out < > : \" | ? * and a dot or space at the end.")
    return rel


def _hidden(rel: str, all_set: set) -> bool:
    """Build outputs: aux/log files and the PDF next to a .tex file of the same name."""
    low = rel.lower()
    if low.endswith(BUILD_EXT):
        return True
    if low.endswith(".bbl"):  # generated by bibtex, unless the project ships it instead of a .bib
        return any(f.lower().endswith(".bib") for f in all_set)
    if low.endswith(".pdf"):
        stem = rel[:-4]
        if stem + ".tex" in all_set:
            return True
        if "/" not in rel:  # compiled output of a main file that lives in a subfolder
            return any(f.endswith("/" + stem + ".tex") for f in all_set)
    return False


def list_files(run: str) -> list[dict]:
    files = _all_files(run)
    all_set = set(files)
    out = []
    for rel in files:
        if _hidden(rel, all_set):
            continue
        ext = _ext(rel)
        kind = ("tex" if ext == ".tex" else "bib" if ext == ".bib" else "text" if ext in TEXT_EXT
                else "image" if ext in IMAGE_EXT else "pdf" if ext == ".pdf" else "other")
        size = os.path.getsize(_abs(run, rel))
        out.append({"path": rel, "size": size, "kind": kind, "editable": kind in ("tex", "bib", "text") and size <= MAX_TEXT})
    return out


def _snapshot(run: str) -> dict[str, str]:
    snap = {}
    for f in list_files(run):
        if f["editable"]:
            snap[f["path"]] = _read(_abs(run, f["path"]))
    return snap


def _main_candidates(run: str) -> list[str]:
    return [f["path"] for f in list_files(run)
            if f["kind"] == "tex" and "\\documentclass" in _read(_abs(run, f["path"]), 30_000)]


def _find_main(run: str) -> str | None:
    cands = _main_candidates(run)
    if not cands:
        return None
    if "main.tex" in cands:
        return "main.tex"
    try:
        return ingest._pick_main({c: _read(_abs(run, c), 30_000).encode() for c in cands})
    except ingest.InputError:
        return cands[0]


# --------------------------------------------------------------------------- #
# State and versions (each version is a snapshot of every text file)
# --------------------------------------------------------------------------- #
def _state_path(run: str) -> str:
    return os.path.join(run, "workspace", "state.json")


def _version_path(run: str, n: int) -> str:
    return os.path.join(run, "workspace", "versions", f"v{n:04d}.json")


def _write_version(run: str, n: int, files: dict, complete: bool = True):
    _write(_version_path(run, n), json.dumps({"complete": complete, "files": files}))


def _read_version(run: str, n: int) -> tuple[dict, bool]:
    path = _version_path(run, n)
    if not os.path.exists(path):
        raise WorkspaceError("That version doesn't exist.", 404)
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    return data["files"], data.get("complete", True)


def save_state(run: str, state: dict):
    _write(_state_path(run), json.dumps(state, indent=1))


def _migrate(run: str, state: dict) -> dict:
    """Older editor states kept only the main file per version; keep them as partial snapshots."""
    for v in state.get("versions", []):
        old = os.path.join(run, "workspace", "versions", f"v{v['n']:04d}.tex")
        if os.path.exists(old) and not os.path.exists(_version_path(run, v["n"])):
            _write_version(run, v["n"], {state["main"]: _read(old)}, complete=False)
    n = max([v["n"] for v in state.get("versions", [])] or [0]) + 1
    _write_version(run, n, _snapshot(run))
    state.setdefault("versions", []).append({"n": n, "note": "All project files", "time": time.time()})
    state.update(format=2, version=n)
    save_state(run, state)
    return state


def load_state(run: str, main: str | None = None) -> dict:
    path = _state_path(run)
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            state = json.load(f)
        if state.get("format") != 2:
            state = _migrate(run, state)
        if not os.path.exists(_abs(run, state["main"])):  # main file was deleted or renamed outside the app
            state["main"] = _find_main(run) or state["main"]
        return state
    main = main or _find_main(run)
    if not main:
        raise WorkspaceError("No .tex file with \\documentclass was found in this project.", 404)
    state = {"format": 2, "main": main, "messages": [], "version": 1, "cost": 0.0, "compile": None,
             "versions": [{"n": 1, "note": "Original", "time": time.time(), "results": _results(run),
                           "main": main}]}
    _write_version(run, 1, _snapshot(run))
    _seed_auto_edits(run, state)
    save_state(run, state)
    return state


def _results(run: str) -> dict:
    """{source id: snapshot id}: the results the paper is checked against now ({} without any)."""
    return evidence.open_store(run).active_results() if evidence.has_store(run) else {}


def _commit(run: str, state: dict, note: str) -> int:
    """A new version: every text file, and the active results that go with them."""
    n = max(v["n"] for v in state["versions"]) + 1
    _write_version(run, n, _snapshot(run))
    state["versions"].append({"n": n, "note": note[:120], "time": time.time(), "results": _results(run),
                              "main": state["main"]})  # restoring this version makes it the main file again
    state["version"] = n
    return n


def _note_results(run: str) -> None:
    """The active results changed without a text change (an import, a new mapping): the current version is now
    checked against them, so restoring it brings them back. Older versions keep what they had."""
    if not os.path.exists(_state_path(run)):
        return        # a paper still being written: its first version will record them
    with locking.project_lock(run):
        state = load_state(run)
        state["versions"][-1]["results"] = _results(run)
        save_state(run, state)


evidence.store.listeners.append(_note_results)


def _event(state: dict, text: str, version: int | None = None):
    msg = {"role": "event", "text": text, "time": time.time()}
    if version:
        msg["version"] = version
    state["messages"].append(msg)


def _diff(old: dict, new: dict) -> dict:
    lines, added, removed, changed = [], 0, 0, []
    for path in sorted(set(old) | set(new), key=str.lower):
        a, b = old.get(path), new.get(path)
        if a == b:
            continue
        changed.append(path)
        label = " (new file)" if a is None else " (deleted)" if b is None else ""
        body = list(difflib.unified_diff((a or "").splitlines(), (b or "").splitlines(), lineterm="", n=1))[2:]
        added += sum(1 for l in body if l.startswith("+"))
        removed += sum(1 for l in body if l.startswith("-"))
        lines += [f"### {path}{label}"] + body
    return {"added": added, "removed": removed, "files": changed, "text": "\n".join(lines[:600])}


# --------------------------------------------------------------------------- #
# Read-only views
# --------------------------------------------------------------------------- #
def _braced(text: str, start: int) -> str:
    depth = 0
    for i in range(start, min(len(text), start + 2000)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[start + 1:i]
    return ""


def title_of(tex: str) -> str:
    m = re.search(r"\\title\s*(\[[^\]]*\])?\s*\{", tex)
    if not m:
        return ""
    t = _braced(tex, m.end() - 1)
    t = re.sub(r"\\(thanks|footnote)\s*\{.*", "", t, flags=re.S)
    t = re.sub(r"\\\\|\\newline", " ", t)
    t = re.sub(r"\\[a-zA-Z]+\*?(\[[^\]]*\])?", "", t)
    t = re.sub(r"[{}~]", " ", t)
    return re.sub(r"\s+", " ", t).strip()[:140]


def list_projects(runs_root: str) -> list[dict]:
    out = []
    if not os.path.isdir(runs_root):
        return out
    for pid in sorted(os.listdir(runs_root), reverse=True):
        run = os.path.join(runs_root, pid)
        if not PID_RE.match(pid) or not os.path.isdir(_paper(run)):
            continue
        main = None
        try:
            with open(_state_path(run), encoding="utf-8") as f:
                main = json.load(f).get("main")
        except (OSError, ValueError):
            main = "main.tex" if os.path.exists(os.path.join(_paper(run), "main.tex")) else _find_main(run)
        if not main or not os.path.exists(_abs(run, main)):
            continue
        tex = _read(_abs(run, main), 30_000)
        if "\\documentclass" not in tex:
            continue
        out.append({
            "id": pid,
            "title": title_of(tex) or "Untitled paper",
            "updated": max(os.path.getmtime(_abs(run, main)),
                           os.path.getmtime(_state_path(run)) if os.path.exists(_state_path(run)) else 0),
            "imported": os.path.exists(os.path.join(run, "workspace", "imported")),
        })
    out.sort(key=lambda p: p["updated"], reverse=True)
    return out[:30]


def delete_project(runs_root: str, pid: str) -> str:
    """Move a project to runs/_deleted/ (not erased, so it can be recovered). Returns the new folder."""
    if not PID_RE.match(pid or ""):
        raise WorkspaceError("Unknown project.", 404)
    src = os.path.join(runs_root, pid)
    if not os.path.isdir(src):
        raise WorkspaceError("This paper no longer exists.", 404)
    if pid in _busy:
        raise WorkspaceError("The chat is still working on this paper. Stop it first.", 409)
    trash = os.path.join(runs_root, "_deleted")
    os.makedirs(trash, exist_ok=True)
    dst, n = os.path.join(trash, pid), 2
    while os.path.exists(dst):
        dst, n = os.path.join(trash, f"{pid}-{n}"), n + 1
    try:
        shutil.move(src, dst)
    except OSError as e:
        raise WorkspaceError(f"Couldn't move the folder (is a file from it open in another program?): {e}", 409)
    return dst


def _pdf_for(run: str, main: str) -> str:
    return os.path.join(_paper(run), os.path.splitext(posixpath.basename(main))[0] + ".pdf")


def summary(run: str) -> dict:
    state = load_state(run)
    pdf = _pdf_for(run, state["main"])
    return {
        "id": os.path.basename(run),
        "title": title_of(_read(_abs(run, state["main"]), 30_000)) or "Untitled paper",
        "main": state["main"],
        "main_candidates": _main_candidates(run),
        "files": list_files(run),
        "folders": list_folders(run),
        "version": state["version"],
        "versions": state["versions"],
        "messages": state["messages"],
        "cost": round(state.get("cost", 0.0), 4),
        "tokens": state.get("tokens") or {"input": 0, "output": 0, "reasoning": 0},
        "comments": _load_comments(run),
        "compile": state.get("compile"),
        "pdf_version": state.get("pdf_version"),   # the version the PDF on screen was built from
        "pdf": os.path.exists(pdf),
        "pdf_mtime": os.path.getmtime(pdf) if os.path.exists(pdf) else 0,
        "has_inputs": os.path.exists(os.path.join(run, "inputs", "idea.md")),
        "busy": os.path.basename(run) in _busy,
        "run_dir": run,
        "latex": latex.status(),
    }


def pdf_path(run: str) -> str | None:
    path = _pdf_for(run, load_state(run)["main"])
    return path if os.path.exists(path) else None


_NEWLABEL_RE = re.compile(r"\\newlabel\{([^}]+)\}\{\{([^}]*)\}")
_BIB_RE = re.compile(r"@(\w+)\s*\{\s*([^,\s]+)\s*,(.*?)(?=\n\s*@|\Z)", re.S)


def _bib_field(body: str, name: str) -> str:
    m = re.search(r"\b" + name + r"\s*=\s*", body, re.I)
    if not m:
        return ""
    rest = body[m.end():]
    if rest[:1] == "{":
        val = _braced(rest, 0)
    elif rest[:1] == '"':
        val = rest[1:rest.find('"', 1)] if '"' in rest[1:] else ""
    else:
        val = re.match(r"[^,\n]*", rest).group(0)
    return re.sub(r"\s+", " ", re.sub(r"[{}]", "", val)).strip()


_INPUT_RE = re.compile(r"\\(?:input|include|subfile)\s*\{([^}]+)\}")
_NUMBERED_RE = re.compile(r"\\(begin|end)\{(figure|table|equation|align|gather|multline)\*?\}|\\(section|subsection)(\*?)\{"
                          r"|\\label\{([^}]*)\}|\\appendix\b")


def _expanded(run: str, rel: str, depth: int = 0) -> str:
    """A .tex file with its \\input files pasted in (comments removed), as LaTeX reads it."""
    text = "\n".join(re.split(r"(?<!\\)%", line, 1)[0] for line in _read(_abs(run, rel), MAX_TEXT).split("\n"))
    if depth > 6:
        return text

    def paste(m):
        name = posixpath.normpath(posixpath.join(posixpath.dirname(rel), m.group(1).strip()))
        for cand in (name, name + ".tex"):
            try:
                if os.path.isfile(_abs(run, cand)):
                    return _expanded(run, cand, depth + 1)
            except WorkspaceError:
                pass
        return ""
    return _INPUT_RE.sub(paste, text)


def count_labels(tex: str) -> dict:
    """Label numbers counted from the source, used when the compile left no .aux file: figures, tables and
    equations in order, other labels get the number of their section (letters after \\appendix)."""
    labels, count, stack = {}, {"figure": 0, "table": 0, "equation": 0}, []
    sec, sub, appendix = 0, 0, False
    for m in _NUMBERED_RE.finditer(tex):
        if m.group(1) == "begin":
            kind = m.group(2) if m.group(2) in ("figure", "table") else "equation"
            starred = m.group(0).rstrip("}").endswith("*") and kind == "equation"
            if not starred:
                count[kind] += 1
            stack.append((kind, starred))
        elif m.group(1) == "end":
            if stack:
                stack.pop()
        elif m.group(3) and not m.group(4):
            if m.group(3) == "section":
                sec, sub = sec + 1, 0
            else:
                sub += 1
        elif m.group(0).startswith("\\appendix"):
            sec, sub, appendix = 0, 0, True
        elif m.group(5):
            if stack and not stack[-1][1]:
                labels.setdefault(m.group(5), str(count[stack[-1][0]]))
            else:
                s = chr(64 + sec) if appendix and 0 < sec <= 26 else str(sec)
                labels.setdefault(m.group(5), f"{s}.{sub}" if sub else s)
    return labels


def doc_info(run: str) -> dict:
    """For the readable view: label numbers ({label: "3"}, from the last compile or counted from the source) and
    bibliography entries ({key: {title, authors, year, venue}}) so citations can show author and year."""
    state = load_state(run)
    labels = {}
    aux = os.path.splitext(_pdf_for(run, state["main"]))[0] + ".aux"
    for m in _NEWLABEL_RE.finditer(_read(aux, 2_000_000)):
        labels.setdefault(m.group(1), m.group(2))
    if not labels:
        labels = count_labels(_expanded(run, state["main"]))
    bib = {}
    for f in list_files(run):
        if f["kind"] == "bib" and f["size"] <= MAX_TEXT:
            for typ, key, body in _BIB_RE.findall(_read(_abs(run, f["path"]))):
                if typ.lower() in ("comment", "string", "preamble"):
                    continue
                bib[key.strip()] = {"title": _bib_field(body, "title")[:300], "authors": _bib_field(body, "author")[:300],
                                    "year": _bib_field(body, "year")[:10],
                                    "venue": (_bib_field(body, "journal") or _bib_field(body, "booktitle"))[:200]}
    return {"labels": labels, "bib": bib}


# --------------------------------------------------------------------------- #
# Outline, word counts, version comparison and comments
# --------------------------------------------------------------------------- #
_HEAD_RE = re.compile(r"\\(section|subsection|subsubsection)(\*?)\s*(?:\[[^\]]*\])?\s*\{")
_SKIP_CMD_RE = re.compile(r"\\(?:cite[a-zA-Z]*|[cC]ref|ref|eqref|autoref|label|input|include|includegraphics|bibliography\w*"
                          r"|usepackage|documentclass|begin|end)\*?(?:\[[^\]]*\])*(?:\{[^{}]*\})?")


def _plain_words(code: str) -> str:
    text = _SKIP_CMD_RE.sub(" ", code)
    text = re.sub(r"\$[^$]*\$", " x ", text)
    text = re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?", " ", text)
    return re.sub(r"[{}~\\&$]", " ", text)


def _template_name(run: str) -> str:
    try:
        with open(os.path.join(run, "inputs", "settings.json"), encoding="utf-8") as f:
            return (json.load(f).get("template_dir") or "").replace("\\", "/").rstrip("/").split("/")[-1]
    except (OSError, ValueError):
        return ""


def outline(run: str) -> dict:
    """Sections, figures and tables in reading order (following \\input), each with its file and line, words per
    section, the total word count and the venue's page limit when the paper was written from a template."""
    state = load_state(run)
    items, seen, total = [], set(), [0]

    def walk(rel: str, depth: int, in_doc: bool) -> bool:
        if rel in seen or depth > 6:
            return in_doc
        seen.add(rel)
        env = None
        for i, line in enumerate(_read(_abs(run, rel), MAX_TEXT).split("\n"), 1):
            code = re.split(r"(?<!\\)%", line, 1)[0]
            if "\\begin{document}" in code:
                in_doc = True
            if re.search(r"\\end\{document\}|\\bibliography\{|\\printbibliography", code):
                in_doc = False
            for m in _INPUT_RE.finditer(code):
                name = posixpath.normpath(posixpath.join(posixpath.dirname(rel), m.group(1).strip()))
                for cand in (name, name + ".tex"):
                    try:
                        if os.path.isfile(_abs(run, cand)):
                            in_doc = walk(cand, depth + 1, in_doc)
                            break
                    except WorkspaceError:
                        continue
            h = _HEAD_RE.search(code)
            if h:
                title = _braced(code, h.end() - 1) or code[h.end():]
                items.append({"kind": h.group(1), "level": {"section": 1, "subsection": 2}.get(h.group(1), 3),
                              "title": " ".join(_plain_words(title).split())[:120], "file": rel, "line": i, "words": 0})
                continue
            b = re.search(r"\\begin\{(figure|table)\*?\}", code)
            if b:
                env = {"kind": b.group(1), "level": 0, "title": "", "file": rel, "line": i, "label": ""}
                items.append(env)
            if env is not None:
                c = re.search(r"\\caption\*?(?:\[[^\]]*\])?\{", code)
                if c and not env["title"]:
                    env["title"] = " ".join(_plain_words(_braced(code, c.end() - 1) or code[c.end():]).split())[:120]
                lab = re.search(r"\\label\{([^}]*)\}", code)
                if lab and not env["label"]:
                    env["label"] = lab.group(1)
                if re.search(r"\\end\{(figure|table)\*?\}", code):
                    env = None
                continue
            if in_doc:
                n = len(_plain_words(code).split())
                total[0] += n
                heads = [x for x in items if x["level"]]
                if heads:
                    heads[-1]["words"] += n
        return in_doc

    walk(state["main"], 0, False)
    from . import venue
    name = venue.current(run, _read(_abs(run, state["main"]), 30_000))
    return {"items": items, "words": total[0], "template": name, "limit": config.PAGE_LIMITS.get(name)}


def compare_versions(run: str, a: int, b: int = 0) -> dict:
    """What changed from version a to version b (0 = the files as they are now): changed blocks per file."""
    old, _ = _read_version(run, a)
    new = _snapshot(run) if not b else _read_version(run, b)[0]
    changes = guards.hunks(old, new)
    for path in sorted(set(old) - set(new)):
        changes.append({"id": len(changes) + 1, "file": path, "line": 1, "old": old[path], "new": "", "before": [],
                        "after": [], "deleted": True, "removed": old[path].count("\n") + 1, "added": 0})
    return {"a": a, "b": b, "changes": changes}


@_locked
def restore_part(run: str, version: int, change_id: int) -> dict:
    """Put one changed block back the way it was in an earlier version, leaving everything else as it is now."""
    state = load_state(run)
    change = next((c for c in compare_versions(run, version)["changes"] if c["id"] == change_id), None)
    if not change:
        raise WorkspaceError("That part has changed since. Compare the versions again.", 409)
    rel = safe_rel(change["file"])
    if change.get("deleted"):
        _write(_abs(run, rel), change["old"])
    elif change.get("created"):
        if rel == state["main"]:
            raise WorkspaceError("This file is the main file now, so it can't be removed.")
        os.remove(_abs(run, rel))
    else:
        text = guards.revert(_read(_abs(run, rel)), change)
        if text is None:
            raise WorkspaceError("That part has changed since. Compare the versions again.", 409)
        _check_main(state, rel, text)
        _write(_abs(run, rel), text)
    n = _commit(run, state, f"Restored part of {rel} from version {version}")
    _event(state, f"Brought back one part of {rel} from version {version} (saved as version {n}).", n)
    save_state(run, state)
    return summary(run)


def _comments_path(run: str) -> str:
    return os.path.join(run, "workspace", "comments.json")


def _load_comments(run: str) -> list:
    try:
        with open(_comments_path(run), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


@_locked
def add_comment(run: str, rel: str, line: int, anchor: str, text: str) -> dict:
    """A note on a passage. Kept in the workspace folder, never in the paper's files."""
    rel, text = safe_rel(rel), (text or "").strip()
    if not text:
        raise WorkspaceError("Write the comment first.")
    comments = _load_comments(run)
    comments.append({"id": max([c["id"] for c in comments] or [0]) + 1, "file": rel, "line": max(1, int(line or 1)),
                     "anchor": (anchor or "").strip()[:2000], "text": text[:4000], "time": time.time(), "resolved": False})
    _write(_comments_path(run), json.dumps(comments, indent=1))
    return summary(run)


@_locked
def update_comment(run: str, comment_id: int, resolved: bool | None = None, delete: bool = False) -> dict:
    comments = _load_comments(run)
    if not any(c["id"] == comment_id for c in comments):
        raise WorkspaceError("That comment no longer exists.", 404)
    if delete:
        comments = [c for c in comments if c["id"] != comment_id]
    else:
        for c in comments:
            if c["id"] == comment_id and resolved is not None:
                c["resolved"] = bool(resolved)
    _write(_comments_path(run), json.dumps(comments, indent=1))
    return summary(run)


def read_file(run: str, rel: str) -> dict:
    rel = safe_rel(rel)
    path = _abs(run, rel)
    if not os.path.isfile(path):
        raise WorkspaceError(f"'{rel}' doesn't exist.", 404)
    if not is_text(rel) or os.path.getsize(path) > MAX_TEXT:
        raise WorkspaceError(f"'{rel}' can't be opened as text.", 415)
    text = _read(path)
    return {"path": rel, "text": text, "hash": text_hash(text)}


def raw_path(run: str, rel: str) -> str:
    path = _abs(run, rel)
    if not os.path.isfile(path):
        raise WorkspaceError("File not found.", 404)
    return path


# --------------------------------------------------------------------------- #
# Changes made by hand
# --------------------------------------------------------------------------- #
def _check_main(state: dict, rel: str, text: str):
    if rel == state["main"] and ("\\documentclass" not in text or "\\end{document}" not in text):
        raise WorkspaceError(f"{rel} is the main file, and the change would remove \\documentclass or "
                             "\\end{document}, so it was not saved.")


@_locked
def save_file(run: str, rel: str, text: str, base: str | None = None, by: str = "", force: bool = False) -> dict:
    """Save the editor's text. base: the text the editor started from. If the file changed on disk since (another
    person, the chat), both are merged; changes to the same lines are refused (409) unless force."""
    state = load_state(run)
    rel = safe_rel(rel)
    if not is_text(rel):
        raise WorkspaceError(f"'{rel}' can't be edited as text.")
    text = text.replace("\r\n", "\n")
    path = _abs(run, rel)
    current = _read(path) if os.path.exists(path) else None
    if base is not None and current is not None and not force:
        merged = merge3(base.replace("\r\n", "\n"), text, current)
        if merged is None:
            raise WorkspaceError(f"{rel} was changed by someone else while you edited it, on the same lines as your "
                                 "changes.", 409)
        text = merged
    _check_main(state, rel, text)
    if current != text:
        _write(path, text)
        n = _commit(run, state, f"Edited {rel}")
        _event(state, f"{by or 'You'} edited {rel} (version {n}).", n)
        save_state(run, state)
    return {**summary(run), "saved": {"path": rel, "text": text, "hash": text_hash(text)}}


@_locked
def clear_chat(run: str) -> dict:
    """Remove the conversation. Files and versions stay; restoring a version still works."""
    if os.path.basename(run) in _busy:
        raise WorkspaceError("The chat is working on a request. Stop it first, then clear the chat.", 409)
    state = load_state(run)
    state["messages"] = []
    save_state(run, state)
    return summary(run)


@_locked
def new_file(run: str, rel: str) -> dict:
    state = load_state(run)
    rel = _new_path(rel)
    if not is_text(rel):
        raise WorkspaceError("New files must be text files, such as .tex, .bib or .md.")
    path = _abs(run, rel)
    if os.path.exists(path):
        raise WorkspaceError(f"'{rel}' already exists.")
    _write(path, f"% {rel}\n" if rel.endswith(".tex") else "")
    n = _commit(run, state, f"Created {rel}")
    _event(state, f"Created {rel} (version {n}).", n)
    save_state(run, state)
    return summary(run)


@_locked
def delete_file(run: str, rel: str) -> dict:
    """Delete a file, or a folder with everything in it."""
    state = load_state(run)
    rel = safe_rel(rel)
    path = _abs(run, rel)
    if rel == state["main"]:
        raise WorkspaceError("This is the main file. Choose another main file first.")
    if os.path.isdir(path):
        inside = [f["path"] for f in list_files(run) if f["path"].startswith(rel + "/")]
        if state["main"] in inside:
            raise WorkspaceError(f"The main file ({state['main']}) is in this folder. Move it or choose another main file first.")
        try:
            shutil.rmtree(path)
        except OSError as e:
            raise WorkspaceError(f"Couldn't delete all of {rel}: {e.strerror}. Close any program that has a file in it open.", 409)
        if not inside:  # an empty folder: nothing to keep a version of
            return summary(run)
        what, lost = f"the folder {rel} ({len(inside)} file{'s' if len(inside) > 1 else ''})", not all(map(is_text, inside))
    elif os.path.isfile(path):
        os.remove(path)
        what, lost = rel, not is_text(rel)
    else:
        raise WorkspaceError(f"'{rel}' doesn't exist.", 404)
    n = _commit(run, state, f"Deleted {what}")
    _event(state, f"Deleted {what} (version {n})." + (" Undo can't bring back non-text files." if lost else ""), n)
    save_state(run, state)
    return summary(run)


@_locked
def new_folder(run: str, rel: str) -> dict:
    rel = _new_path(rel)
    if os.path.exists(_abs(run, rel)):
        raise WorkspaceError(f"'{rel}' already exists.")
    os.makedirs(_abs(run, rel))
    return summary(run)


@_locked
def copy_file(run: str, rel: str, new_rel: str) -> dict:
    state = load_state(run)
    rel, new_rel = safe_rel(rel), _new_path(new_rel)
    src, dst = _abs(run, rel), _abs(run, new_rel)
    if not os.path.isfile(src):
        raise WorkspaceError(f"'{rel}' doesn't exist.", 404)
    if os.path.exists(dst):
        raise WorkspaceError(f"'{new_rel}' already exists.")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy2(src, dst)
    n = _commit(run, state, f"Copied {rel} to {new_rel}")
    _event(state, f"Copied {rel} to {new_rel} (version {n}).", n)
    save_state(run, state)
    return summary(run)


@_locked
def upload(run: str, uploads: list[tuple[str, bytes]], folder: str = "") -> dict:
    state = load_state(run)
    if not uploads:
        raise WorkspaceError("Choose at least one file.")
    if sum(len(d) for _, d in uploads) > MAX_UPLOAD:
        raise WorkspaceError("The upload is larger than 50 MB.")
    folder = safe_rel(folder) if folder.strip("/ ") else ""
    names = []
    for name, data in uploads:
        rel = safe_rel(posixpath.join(folder, name.replace("\\", "/"))) if folder else safe_rel(name)
        path = _abs(run, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        names.append(rel)
    n = _commit(run, state, f"Uploaded {len(names)} file(s)")
    shown = ", ".join(names[:4]) + (f" and {len(names) - 4} more" if len(names) > 4 else "")
    _event(state, f"Uploaded {shown} (version {n}).", n)
    save_state(run, state)
    return summary(run)


@_locked
def set_main(run: str, rel: str) -> dict:
    state = load_state(run)
    rel = safe_rel(rel)
    if not rel.lower().endswith(".tex") or not os.path.isfile(_abs(run, rel)):
        raise WorkspaceError("Choose a .tex file.")
    if rel != state["main"]:
        state["main"], state["compile"] = rel, None
        _event(state, f"Main file is now {rel}.")
        save_state(run, state)
    return summary(run)


@_locked
def restore(run: str, n: int, text_only: bool = False) -> dict:
    """Go back to version n: its text files and the results it was checked against, as one new version (both or
    neither). A source added after version n stays active and the result names it ("results_note"). A version saved
    before versions kept their results can bring back its text only, and only with text_only=True: the author is
    told first (409 otherwise)."""
    state = load_state(run)
    files, complete = _read_version(run, n)
    entry = next((v for v in state["versions"] if v["n"] == n), {})
    store = evidence.open_store(run) if evidence.has_store(run) else None
    current_results = store.active_results() if store else {}
    target = entry.get("results")
    if current_results and target is None and not text_only:
        raise WorkspaceError(f"Version {n} was saved before versions kept their results, so restoring it brings "
                             "back the text only; the active results stay as they are. Restore the text only?", 409)
    changes: dict = {}
    added_later: list = []
    if store and target is not None and not text_only:
        names = {s["id"]: s["display_name"] for s in store.list_sources()}
        for sid, snap in target.items():
            if not snap or sid not in current_results or current_results[sid] == snap:
                continue
            try:
                ok = store.snapshot(snap)["source_id"] == sid
            except evidence.EvidenceError:
                ok = False
            if not ok:
                raise WorkspaceError(f"Version {n} was checked against results snapshot {snap} of "
                                     f"{names.get(sid, sid)}, which is no longer in this project, so nothing was "
                                     "restored.", 409)
            changes[sid] = snap
        added_later = sorted(names[sid] for sid in current_results if sid not in target)
    current = _snapshot(run)
    touched = sorted(set(files) | (set(current) if complete else set()))
    journal.begin(run, f"restoring version {n}", ["paper/" + rel for rel in touched],
                  {sid: current_results[sid] for sid in changes})
    try:
        for rel, text in files.items():
            _write(_abs(run, rel), text)
        if entry.get("main") in files:  # the main file of that version (a chat may have moved it since)
            state["main"] = entry["main"]
        if complete:
            for rel in current:
                if rel not in files and rel != state["main"]:
                    os.remove(_abs(run, rel))
                    drop_empty_folders(run, [rel])
        for sid, snap in changes.items():
            store.activate(sid, snap, notify=False)
        if state["main"] not in files and complete:
            state["main"] = _find_main(run) or state["main"]
        note = ""
        if text_only and current_results:
            note = " Only the text was restored; the active results are as they were."
        elif added_later:
            note = (f" {', '.join(added_later)} {'was' if len(added_later) == 1 else 'were'} added after version {n} "
                    f"and {'stays' if len(added_later) == 1 else 'stay'} active.")
        m = _commit(run, state, f"Restored version {n}")
        what = " and its results" if changes else ""
        _event(state, f"Went back to version {n}{what} (saved as version {m}).{note}", m)
        save_state(run, state)
        journal.done(run)
    except BaseException:
        journal.rollback(run)
        raise
    if store:
        from ..verification import report as vreport   # the findings must describe the restored text and results
        vreport.verify_project(run)
    out = summary(run)
    out["restored_results"] = sorted(names[sid] for sid in changes) if changes else []
    if note:
        out["results_note"] = note.strip()
    return out


@_locked
def undo_change(run: str, version: int, change_id: int) -> dict:
    """Undo one change of an AI edit (one block of lines), leaving the edit's other changes and later work alone."""
    state = load_state(run)
    msg = next((m for m in state["messages"] if m.get("role") == "assistant" and m.get("version") == version), None)
    change = next((c for c in (msg or {}).get("changes") or [] if c.get("id") == change_id), None)
    if not change:
        raise WorkspaceError("That change no longer exists.", 404)
    if change.get("undone"):
        raise WorkspaceError("That change was already undone.", 409)
    rel = safe_rel(change["file"])
    path = _abs(run, rel)
    if change.get("created"):
        if rel == state["main"]:
            raise WorkspaceError("This file is now the main file, so it can't be removed.")
        if not os.path.isfile(path):
            raise WorkspaceError(f"'{rel}' no longer exists.", 404)
        os.remove(path)
    else:
        if not os.path.isfile(path):
            raise WorkspaceError(f"'{rel}' no longer exists.", 404)
        text = guards.revert(_read(path), change)
        if text is None:
            raise WorkspaceError("That part of the file has been edited since, so this change can't be undone on its "
                                 "own. Use the version history instead.", 409)
        _check_main(state, rel, text)
        _write(path, text)
    change["undone"] = True
    n = _commit(run, state, f"Undid a change in {rel}")
    _event(state, f"Undid one change in {rel}, line {change['line']} (version {n}).", n)
    save_state(run, state)
    return summary(run)


@_locked
def accept_changes(run: str, version: int | None = None, change_id: int | None = None) -> dict:
    """Mark AI changes as reviewed and kept: one change, every change of one edit, or (no version) all of them."""
    state = load_state(run)
    n = 0
    for m in state["messages"]:
        if m.get("role") != "assistant" or (version is not None and m.get("version") != version):
            continue
        for c in m.get("changes") or []:
            if (change_id is None or c.get("id") == change_id) and not c.get("undone") and not c.get("accepted"):
                c["accepted"] = True
                n += 1
    if not n and change_id is not None:
        raise WorkspaceError("That change no longer exists or was already reviewed.", 404)
    save_state(run, state)
    return summary(run)


def _seed_auto_edits(run: str, state: dict):
    """A generated paper: list what the editor pass and fact check changed as reviewable changes of version 1."""
    path = os.path.join(run, "auto_edits.json")
    if not os.path.exists(path) or state["main"] != "main.tex":
        return
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return
    before, after = data.get("before") or "", _read(_abs(run, "main.tex"))
    changes = guards.hunks({"main.tex": before}, {"main.tex": after}) if before and before != after else []
    if not changes:
        return
    issues = [i for i in data.get("issues") or [] if isinstance(i, dict) and i.get("applied")]
    for c in changes:
        why = [f"{i.get('type')}: {i.get('why')}" for i in issues
               if (i.get("fix") and str(i["fix"])[:60] in c["new"]) or (i.get("text") and str(i["text"])[:60] in c["old"])]
        if why:
            c["why"] = "; ".join(dict.fromkeys(why))[:600]
    state["messages"].append({
        "role": "assistant", "time": time.time(), "version": 1, "auto": True, "changes": changes,
        "diff": _diff({"main.tex": before}, {"main.tex": after}),
        "text": f"After writing, the editor pass and fact check changed {len(changes)} place(s) in main.tex. "
                "Review them: keep the ones you agree with and reject the others.",
    })


@_locked
def rename_file(run: str, rel: str, new_rel: str) -> dict:
    """Rename or move a file, or a folder with everything in it. The main file stays the main file."""
    state = load_state(run)
    rel, new_rel = safe_rel(rel), _new_path(new_rel)
    src, dst = _abs(run, rel), _abs(run, new_rel)
    folder = os.path.isdir(src)
    if not folder and not os.path.isfile(src):
        raise WorkspaceError(f"'{rel}' doesn't exist.", 404)
    if rel == new_rel:
        return summary(run)
    if folder and new_rel.startswith(rel + "/"):
        raise WorkspaceError("A folder can't be moved into itself.")
    if os.path.exists(dst) and not os.path.samefile(src, dst):  # the same file: only upper/lower case changes
        raise WorkspaceError(f"'{new_rel}' already exists.")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    try:
        os.replace(src, dst)
    except OSError as e:
        raise WorkspaceError(f"Couldn't move {rel}: {e.strerror}. Close any program that has it open.", 409)
    if state["main"] == rel:
        state["main"], state["compile"] = new_rel, None
    elif folder and state["main"].startswith(rel + "/"):
        state["main"], state["compile"] = new_rel + state["main"][len(rel):], None
    if folder and not any(f["path"].startswith(new_rel + "/") for f in list_files(run)):
        return summary(run)  # an empty folder: nothing to keep a version of
    moved = posixpath.basename(rel) == posixpath.basename(new_rel)
    what = f"{'Moved' if moved else 'Renamed'} {'the folder ' if folder else ''}{rel} to {new_rel}"
    n = _commit(run, state, what)
    _event(state, f"{what} (version {n}). References to it in other files were not changed.", n)
    save_state(run, state)
    return summary(run)
