"""Projects on disk: paths, the file list, state, versions, listing, and changes made by hand."""

import contextlib
import difflib
import functools
import hashlib
import json
import os
import posixpath
import re
import shutil
import threading
import time
from collections.abc import Callable

from .. import citations, config, diagrams, evidence, filekind, guards, ingest, journal, latex, llm, locking
from .merge import merge3, text_hash


PID_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{8}$")
TEXT_EXT = {".tex", ".bib", ".sty", ".cls", ".bst", ".txt", ".md", ".csv", ".tsv", ".json", ".cfg", ".def", ".clo",
            ".bbx", ".cbx", ".lbx", ".dtx", ".ins", ".ltx", ".tikz", ".yaml", ".yml", ".bbl", ".drawio"}
BUILD_EXT = (".aux", ".log", ".out", ".blg", ".brf", ".fls", ".fdb_latexmk", ".synctex.gz", ".toc", ".lof", ".lot", ".xdv",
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


@contextlib.contextmanager
def _all_or_nothing(run: str, what: str, paths, results: dict | None = None, more=(), built=()):
    """A change to several project files (paths; more: text files outside paper/; built: compiled files outside it) and the
    history, inside the project's lock: an error or a crash part way puts everything back as it was."""
    journal.begin(run, what, list(more), results, blobs=["paper/" + rel for rel in paths] + list(built))
    try:
        yield
        journal.done(run)
    except BaseException:
        journal.rollback(run)
        raise


@contextlib.contextmanager
def _by_hand(run: str, what: str, paths, more=(), built=()):
    """_all_or_nothing for one change the author makes: a disk that is full or a file that is locked is told plainly."""
    try:
        with _all_or_nothing(run, what, paths, more=more, built=built):
            yield
    except OSError as e:
        raise WorkspaceError(f"Couldn't finish {what} ({e.strerror or e}), so nothing was changed. Free some disk space or close "
                             "programs that have the file open, then try again.", 409)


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


def _there(run: str, rel: str) -> str:
    """rel as the disk spells it: on Windows and macOS MAIN.TEX is main.tex."""
    rel = safe_rel(rel)
    return journal.on_disk(_paper(run), rel) or rel


def _inside(run: str, folder: str) -> list[str]:
    """Every file in a folder of the project, also hidden ones."""
    return [os.path.relpath(os.path.join(d, f), _paper(run)).replace("\\", "/") for d, _, files in os.walk(_abs(run, folder)) for f in files]


def _ext(rel: str) -> str:
    low = rel.lower()
    return ".synctex.gz" if low.endswith(".synctex.gz") else os.path.splitext(low)[1]


def is_text(rel: str) -> bool:
    return _ext(rel) in TEXT_EXT


def _content(path: str, errors: str = "strict") -> str:
    """The text of a file. On Windows it can't be opened in the moment a save replaces it: wait for that, as writing does."""
    for pause in (0.01, 0.02, 0.05, 0.1, 0.2):
        try:
            with open(path, encoding="utf-8", errors=errors) as f:
                return f.read()
        except PermissionError:
            if os.path.isdir(path):
                raise
            time.sleep(pause)
    with open(path, encoding="utf-8", errors=errors) as f:
        return f.read()


def _read(path: str, limit: int | None = None) -> str:
    if not os.path.exists(path):
        return ""
    text = _content(path, "replace")
    return text[:limit] if limit else text


def _write(path: str, text: str):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    journal.patiently(os.replace, tmp, path)


def _write_bytes(path: str, data: bytes):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(data)
        journal.patiently(os.replace, tmp, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise


def _size(text: str) -> int:
    """Bytes the text takes in its file."""
    return len(text.encode("utf-8", "surrogatepass"))


def _put_files(run: str, texts: dict[str, str], removed=()) -> None:
    """Write and remove text files. Removing goes first and names get the spelling asked for, so a file that only
    changes between upper and lower case is never removed after it was written."""
    paper = _paper(run)
    for rel in removed:
        if journal.on_disk(paper, rel) == rel:
            journal.patiently(os.remove, _abs(run, rel))
    drop_empty_folders(run, removed)
    for rel, text in texts.items():
        journal.match_case(paper, rel)
        _write(_abs(run, rel), text)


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


# --------------------------------------------------------------------------- #
# What LaTeX made is kept in run/output, under the path of the document it was made from. paper/ holds the author's files
# only, so a build never replaces one of them, and nothing that was compiled is taken for one.
# --------------------------------------------------------------------------- #
OUTPUT = "output"
SHOWN = (".pdf", ".synctex.gz", ".aux")     # the PDF, its jumps to the source and its labels
_INCLUDED = re.compile(r"\\include(graphics|pdf)\*?\s*(?:\[[^\]]*\])?\s*\{([^}]+)\}")


def _outputs(doc: str) -> list[str]:
    """Where the PDF of a document is kept, with its jumps and labels: paths in the project's folder."""
    return [f"{OUTPUT}/{os.path.splitext(doc)[0]}{ext}" for ext in SHOWN]


def _pdf_for(run: str, main: str) -> str:
    return os.path.join(run, *_outputs(main)[0].split("/"))


def _file_hash(path: str) -> str:
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()[:20]
    except OSError:
        return ""


def _included(root: str, files: list[str]) -> tuple[set[str], set[str]]:
    """The PDFs the text includes by name, and those it can mean by a name without an ending (plot for plot.pdf)."""
    said, meant = set(), set()
    for rel in files:
        if rel.lower().endswith(".tex"):
            for kind, name in _INCLUDED.findall(re.sub(r"(?<!\\)%.*", "", _read(_abs(root, rel)))):
                name = posixpath.normpath(name.strip())
                if name.lower().endswith(".pdf"):
                    said.add(name)
                elif kind == "pdf":
                    said.add(name + ".pdf")
                else:
                    meant.add(name + ".pdf")
    return said, meant


def _drop_outputs(run: str, docs) -> None:
    """The documents are gone, so what was compiled from them goes too."""
    for doc in docs:
        for rel in _outputs(doc) if doc.lower().endswith(".tex") else ():
            with contextlib.suppress(OSError):
                os.remove(os.path.join(run, *rel.split("/")))


def _moved_outputs(moves: dict[str, str]) -> list[str]:
    """What _move_outputs() may change."""
    return [rel for doc in {*moves, *moves.values()} if doc.lower().endswith(".tex") for rel in _outputs(doc)]


def _move_outputs(run: str, moves: dict[str, str]) -> None:
    """Documents were moved {from: to}: their PDFs go with them. One that is open in another program stays behind; the
    next build makes it again."""
    for src, dst in moves.items():
        if not src.lower().endswith(".tex") or src == dst:
            continue
        if src.casefold() != dst.casefold():
            _drop_outputs(run, [dst])        # left by another document that had this name
        if dst in moves:                      # they changed places
            _drop_outputs(run, [src])
            continue
        for a, b in zip(_outputs(src), _outputs(dst)):
            a, b = (os.path.join(run, *p.split("/")) for p in (a, b))
            if os.path.exists(a):
                try:
                    os.makedirs(os.path.dirname(b), exist_ok=True)
                    os.replace(a, b)
                except OSError:
                    break


# ----- projects from before run/output: their PDFs were in paper/, among the author's files
def _old_outputs(root: str, state: dict, files: list[str]) -> dict[str, str]:
    """{PDF at the top of paper/: the document it was made from}, for those that a build surely put there: a .synctex.gz is
    beside it, or the project's history says so. Any other PDF is the author's, and so is one the text shows as a figure."""
    here, main = set(files), state["main"]
    docs = {posixpath.basename(os.path.splitext(d)[0]): d for d in [*(v["main"] for v in state.get("versions") or [] if v.get("main")), main]}
    recorded = state.get("outputs") or {}
    compiled = (state.get("compile") or {}).get("pdf") or state.get("pdf_version")
    out: dict[str, str] = {}
    names: tuple[set[str], set[str]] | None = None
    for pdf in [f for f in files if "/" not in f and f.lower().endswith(".pdf")]:
        doc = docs.get(pdf[:-4], pdf[:-4] + ".tex")
        built = pdf[:-4] + ".synctex.gz" in here
        if not (built or (doc == main and compiled) or (pdf in recorded and recorded[pdf] == _file_hash(_abs(root, pdf)))):
            continue
        names = names or _included(root, files)
        other = any(f != pdf and posixpath.basename(os.path.splitext(f)[0]) == pdf[:-4] and _ext(f) in {*IMAGE_EXT, ".pdf", ".eps"} for f in files)
        if (pdf in names[0] or (pdf in names[1] and not other)) and not (built and doc in here):
            continue
        out[pdf] = doc
    return out


def _separate(run: str, state: dict) -> bool:
    """Move the PDFs of earlier builds out of paper/. False when one is open in another program: it is copied, stays out
    of the file list and the .zip, and is moved another time."""
    done = True
    for pdf, doc in _old_outputs(run, state, _all_files(run)).items():
        move: Callable[[str, str], object] = os.replace
        for ext, rel in zip(SHOWN, _outputs(doc)):
            source, target = _abs(run, pdf[:-4] + ext), os.path.join(run, *rel.split("/"))
            if not os.path.isfile(source):
                continue
            try:
                os.makedirs(os.path.dirname(target), exist_ok=True)
                if os.path.exists(target) and _file_hash(target) != _file_hash(source):
                    target = target[:-len(ext)] + ".old" + ext       # never over another one
                try:
                    move(source, target)
                except PermissionError:       # the PDF comes first: what shows that a build made it stays with it
                    done, move = False, shutil.copyfile
                    move(source, target)
            except OSError:
                done = False
    return done


def _left_in_paper(run: str, root: str, files: list[str]) -> dict[str, str]:
    """The PDFs that _separate() still has to move."""
    if not any(f.lower().endswith(".pdf") for f in files):
        return {}
    state = {"main": "main.tex"}
    if os.path.exists(_state_path(run)):
        state = json.loads(_content(_state_path(run)))
    return {} if state.get("separate") or not state.get("main") else _old_outputs(root, state, files)


def _source_files(run: str, copy: str | None = None) -> list[str]:
    """The author's files in the project, or in a copy of it: everything but what LaTeX and BibTeX write."""
    root = copy or run
    files = _all_files(root)
    left = _left_in_paper(run, root, files)
    # a .bbl is made by bibtex, unless the project ships it instead of a .bib
    made = BUILD_EXT + ((".bbl",) if any(f.lower().endswith(".bib") for f in files) else ())
    return [f for f in files if not f.lower().endswith(made) and f not in left]


def list_files(run: str) -> list[dict]:
    out = []
    for rel in _source_files(run):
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
    if "main.tex" in cands and filekind.of("main.tex", _read(_abs(run, "main.tex"), 30_000)) == filekind.PAPER:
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
        state = json.loads(_content(path))
        if state.get("format") != 2:
            state = _migrate(run, state)
        if not state.get("separate"):
            with contextlib.suppress(locking.ProjectBusy), locking.project_lock(run):
                state = json.loads(_content(path))
                if not state.get("separate") and _separate(run, state):
                    state["separate"] = True
                    state.pop("outputs", None)
                    save_state(run, state)
        # the main file was deleted or renamed outside the app, or given a name that isn't .tex (2.1.0 allowed it)
        if not os.path.exists(_abs(run, state["main"])) or not state["main"].lower().endswith(".tex"):
            state["main"] = _find_main(run) or state["main"]
        return state
    main = main or _find_main(run)
    if not main:
        raise WorkspaceError("No .tex file with \\documentclass was found in this project.", 404)
    state = {"format": 2, "main": main, "messages": [], "version": 1, "cost": 0.0, "compile": None, "separate": _separate(run, {"main": main}),
             "versions": [{"n": 1, "note": "Original", "time": time.time(), "results": _results(run), "better": _better(run),
                           "main": main}]}
    _write_version(run, 1, _snapshot(run))
    _seed_auto_edits(run, state)
    save_state(run, state)
    return state


def _results(run: str) -> dict:
    """{source id: snapshot id}: the results the paper is checked against now ({} without any)."""
    return evidence.open_store(run).active_results() if evidence.has_store(run) else {}


BETTER_FILE = f"evidence/{evidence.measures.FILE}"


def _better(run: str) -> dict:
    """{measure: which way the author said is better}: it decides the bold values, so each version keeps it."""
    return evidence.measures.own(os.path.join(run, "evidence"))


def _commit(run: str, state: dict, note: str) -> int:
    """A new version: every text file, and the active results that go with them."""
    n = max(v["n"] for v in state["versions"]) + 1
    _write_version(run, n, _snapshot(run))
    state["versions"].append({"n": n, "note": note[:120], "time": time.time(), "results": _results(run), "better": _better(run),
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
        if path.lower().endswith(".drawio"):       # XML that says nothing to a reader
            lines.append(f"### {path}{label or ' (the drawing changed)'}")
            continue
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
            main = json.loads(_content(_state_path(run))).get("main")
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


def _bib_field(values: dict[str, str], name: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[{}]", "", values.get(name, ""))).strip()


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
    if not os.path.exists(aux):      # a paper written before run/output, whose PDF was never built
        aux = _abs(run, posixpath.basename(os.path.splitext(state["main"])[0]) + ".aux")
    for m in _NEWLABEL_RE.finditer(_read(aux, 2_000_000)):
        labels.setdefault(m.group(1), m.group(2))
    if not labels:
        labels = count_labels(_expanded(run, state["main"]))
    bib = {}
    for f in list_files(run):
        if f["kind"] == "bib" and f["size"] <= MAX_TEXT:
            for e in citations.entries(_read(_abs(run, f["path"]))):
                if not e.key:       # @comment, @string and @preamble have no key
                    continue
                values = citations.fields(e.body)
                bib[e.key] = {"title": _bib_field(values, "title")[:300], "authors": _bib_field(values, "author")[:300],
                              "year": _bib_field(values, "year")[:10],
                              "venue": (_bib_field(values, "journal") or _bib_field(values, "booktitle"))[:200]}
    return {"labels": labels, "bib": bib}


# --------------------------------------------------------------------------- #
# Outline, word counts, version comparison and comments
# --------------------------------------------------------------------------- #
_HEAD_RE = re.compile(r"\\(section|subsection|subsubsection)(\*?)\s*(?:\[[^\]]*\])?\s*\{")
_SKIP_CMD_RE = re.compile(r"\\(?:[a-zA-Z]*[cC]ite[a-zA-Z]*|[cC]ref|ref|eqref|autoref|label|input|include|includegraphics|bibliography\w*"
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


def _change_key(change: dict) -> str:
    """Identifies what a changed block says, wherever it is in the file: its path, texts and surrounding lines."""
    kind = "created" if change.get("created") else "deleted" if change.get("deleted") else "changed"
    parts = [kind, change["file"], change["old"], change["new"], change["before"], change["after"]]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:20]


def compare_versions(run: str, a: int, b: int = 0) -> dict:
    """What changed from version a to version b (0 = the files as they are now): changed blocks per file. Each has
    a "key", which restore_part() needs to put back that very change."""
    old, _ = _read_version(run, a)
    new = _snapshot(run) if not b else _read_version(run, b)[0]
    changes = guards.hunks(old, new)
    for path in sorted(set(old) - set(new)):
        changes.append({"id": len(changes) + 1, "file": path, "line": 1, "old": old[path], "new": "", "before": [],
                        "after": [], "deleted": True, "removed": old[path].count("\n") + 1, "added": 0})
    for change in changes:
        change["key"] = _change_key(change)
    return {"a": a, "b": b, "changes": changes}


@_locked
def restore_part(run: str, version: int, key: str, line: int = 0) -> dict:
    """Put one changed block back the way it was in an earlier version, leaving everything else as it is now. key and
    line: the change as compare_versions() showed it. When the files have changed so that it isn't there any more, or
    the same change is in several places and none is at that line, nothing is restored (409)."""
    state = load_state(run)
    found = [c for c in compare_versions(run, version)["changes"] if c["key"] == key]
    if len(found) > 1:
        found = [c for c in found if c["line"] == line]
    if len(found) != 1:
        raise WorkspaceError("That part has changed since. Compare the versions again.", 409)
    change = found[0]
    rel = safe_rel(change["file"])
    if change.get("deleted") or change.get("created"):
        then = _read_version(run, version)[0]
        now = journal.on_disk(_paper(run), rel)
        renamed = [p for p in then if p != rel and journal.on_disk(_paper(run), p) == rel]
        if (now and now != rel) or renamed:
            raise WorkspaceError(f"Only upper and lower case differ between {rel} and {now if now != rel else renamed[0]}"
                                 ", which are the same file on this computer. Rename the file in the Files pane.", 409)
    text = change["old"]
    if change.get("created"):
        if rel == state["main"]:
            raise WorkspaceError("This file is the main file now, so it can't be removed.")
    elif not change.get("deleted"):
        text = guards.revert(_read(_abs(run, rel)), change)
        if text is None:
            raise WorkspaceError("That part has changed since. Compare the versions again.", 409)
        _check_main(state, rel, text)
    with _by_hand(run, f"restoring part of {rel}", [rel]):
        if change.get("created"):
            os.remove(_abs(run, rel))
        else:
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
    person, the chat), both are merged; changes to the same lines are refused (409) unless force. A file that was
    there when the editor started (base) and is gone now is refused too: saving would bring it back beside its new
    name. force creates it on purpose."""
    state = load_state(run)
    rel = safe_rel(rel)
    if not is_text(rel):
        raise WorkspaceError(f"'{rel}' can't be edited as text.")
    text = text.replace("\r\n", "\n")
    actual = journal.on_disk(_paper(run), rel)
    if base is not None and actual != rel and not force:
        raise WorkspaceError(f"{rel} no longer exists: it was renamed, moved or deleted while you edited it"
                             + (f" (it is {actual} now)" if actual else "") + ". Your text was not saved.", 409)
    rel = actual or rel    # the same file under another upper/lower case spelling
    path = _abs(run, rel)
    current = _read(path) if os.path.exists(path) else None
    if base is not None and current is not None and not force:
        merged = merge3(base.replace("\r\n", "\n"), text, current)
        if merged is None:
            raise WorkspaceError(f"{rel} was changed by someone else while you edited it, on the same lines as your "
                                 "changes.", 409)
        text = merged
    if _size(text) > MAX_TEXT:   # it would be left out of the versions and couldn't be opened again
        raise WorkspaceError(f"{rel} would be {_size(text) / 1e6:.1f} MB. The editor saves text files up to "
                             f"{MAX_TEXT / 1e6:g} MB, so it was not saved. Split it into smaller files.", 413)
    _check_main(state, rel, text)
    if current != text:
        with _by_hand(run, f"saving {rel}", [rel]):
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
    with _by_hand(run, f"creating {rel}", [rel]):
        _write(path, f"% {rel}\n" if rel.endswith(".tex") else diagrams.EMPTY if rel.lower().endswith(".drawio") else "")
        n = _commit(run, state, f"Created {rel}")
        _event(state, f"Created {rel} (version {n}).", n)
        save_state(run, state)
    return summary(run)


@_locked
def delete_file(run: str, rel: str) -> dict:
    """Delete a file, or a folder with everything in it."""
    state = load_state(run)
    rel = _there(run, rel)
    path = _abs(run, rel)
    if rel == state["main"]:
        raise WorkspaceError("This is the main file. Choose another main file first.")
    if os.path.isdir(path):
        inside = [f["path"] for f in list_files(run) if f["path"].startswith(rel + "/")]
        if state["main"] in inside:
            raise WorkspaceError(f"The main file ({state['main']}) is in this folder. Move it or choose another main file first.")
        if not inside:  # an empty folder: nothing to keep a version of
            with _by_hand(run, f"deleting {rel}", _inside(run, rel)):
                shutil.rmtree(path)
            return summary(run)
        paths = _inside(run, rel)
        what, lost = f"the folder {rel} ({len(inside)} file{'s' if len(inside) > 1 else ''})", not all(map(is_text, inside))
    elif os.path.isfile(path):
        paths = [rel]
        what, lost = rel, not is_text(rel)
    else:
        raise WorkspaceError(f"'{rel}' doesn't exist.", 404)
    with _by_hand(run, f"deleting {rel}", paths):
        if os.path.isdir(path):
            shutil.rmtree(path)
        else:
            os.remove(path)
        n = _commit(run, state, f"Deleted {what}")
        _event(state, f"Deleted {what} (version {n})." + (" Undo can't bring back non-text files." if lost else ""), n)
        save_state(run, state)
    _drop_outputs(run, paths)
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
    rel, new_rel = _there(run, rel), _new_path(new_rel)
    src, dst = _abs(run, rel), _abs(run, new_rel)
    if not os.path.isfile(src):
        raise WorkspaceError(f"'{rel}' doesn't exist.", 404)
    if os.path.exists(dst):
        raise WorkspaceError(f"'{new_rel}' already exists.")
    with _by_hand(run, f"copying {rel}", [new_rel]):
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
        n = _commit(run, state, f"Copied {rel} to {new_rel}")
        _event(state, f"Copied {rel} to {new_rel} (version {n}).", n)
        save_state(run, state)
    return summary(run)


@_locked
def upload(run: str, uploads: list[tuple[str, bytes]], folder: str = "") -> dict:
    """Add files, replacing those with the same path: all of them or, when one can't be written, none."""
    state = load_state(run)
    if not uploads:
        raise WorkspaceError("Choose at least one file.")
    if sum(len(d) for _, d in uploads) > MAX_UPLOAD:
        raise WorkspaceError("The upload is larger than 50 MB.")
    folder = safe_rel(folder) if folder.strip("/ ") else ""
    paper, files, replaced = _paper(run), {}, []
    for name, data in uploads:    # check every name before anything is written
        rel = safe_rel(posixpath.join(folder, name.replace("\\", "/"))) if folder else safe_rel(name)
        actual = journal.on_disk(paper, rel)
        if actual and os.path.isdir(_abs(run, actual)):
            raise WorkspaceError(f"'{rel}' is a folder in this project, so nothing was uploaded.")
        rel = actual or rel       # a file that is there keeps its upper/lower case spelling
        if rel.casefold() in {p.casefold() for p in files}:
            raise WorkspaceError(f"Two of the files would be saved as '{rel}', so nothing was uploaded.")
        if actual and not is_text(rel):
            replaced.append(rel)
        if rel == state["main"]:
            _check_main(state, rel, data.decode("utf-8", "replace"))
        files[rel] = data
    parents = {p[:i] for p in files for i, ch in enumerate(p) if ch == "/"}
    for parent in sorted(parents):
        if os.path.isfile(_abs(run, parent)) or parent.casefold() in {p.casefold() for p in files}:
            raise WorkspaceError(f"'{parent}' is a file, so nothing can be put in it. Nothing was uploaded.")
    names = list(files)
    try:
        with _all_or_nothing(run, "an upload", names):
            for rel, data in files.items():
                _write_bytes(_abs(run, rel), data)
            n = _commit(run, state, f"Uploaded {len(names)} file(s)")
            shown = ", ".join(names[:4]) + (f" and {len(names) - 4} more" if len(names) > 4 else "")
            lost = f" Undo can't bring back the old {', '.join(replaced[:4])}." if replaced else ""
            _event(state, f"Uploaded {shown} (version {n}).{lost}", n)
            save_state(run, state)
    except OSError as e:
        raise WorkspaceError(f"Couldn't write the files ({e.strerror or e}), so nothing was uploaded.", 409)
    return summary(run)


@_locked
def set_main(run: str, rel: str) -> dict:
    state = load_state(run)
    rel = safe_rel(rel)
    if not rel.lower().endswith(".tex") or not os.path.isfile(_abs(run, rel)):
        raise WorkspaceError("Choose a .tex file.")
    rel = journal.on_disk(_paper(run), rel) or rel
    if rel != state["main"]:
        with _by_hand(run, "choosing the main file", []):
            _use_main(run, state, rel)
            n = _commit(run, state, f"Main file: {rel}")
            _event(state, f"Main file is now {rel} (version {n}).", n)
            save_state(run, state)
    return summary(run)


def _use_main(run: str, state: dict, rel: str, moved: bool = False) -> None:
    """Make another file the main file (moved: the same file at another place, and _move_outputs() took its PDF along).
    What is known about the PDF was about the file before it."""
    state["main"], state["compile"] = rel, None
    if not (moved and os.path.exists(_pdf_for(run, rel))):
        state["pdf_version"] = None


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
    better = entry.get("better") if store and not text_only else None      # None: a version from before this was kept
    if better == _better(run):
        better = None
    with _all_or_nothing(run, f"restoring version {n}", touched, {sid: current_results[sid] for sid in changes}, [BETTER_FILE]):
        for rel in files:   # main.tex and Main.tex can be one file: give it the version's spelling first
            journal.match_case(_paper(run), rel)
        if entry.get("main") in files and entry["main"] != state["main"]:
            _use_main(run, state, entry["main"])  # that version's main file (it may have been moved or changed since)
        gone = [rel for rel in _snapshot(run) if rel not in files and rel != state["main"]] if complete else []
        _put_files(run, files, gone)
        there = set(_all_files(run))
        wrong = [rel for rel, text in files.items() if rel not in there or _read(_abs(run, rel)) != text]
        if wrong or there.intersection(gone):
            raise WorkspaceError(f"Version {n} couldn't be put back completely ({', '.join(wrong + gone)[:200]}), so "
                                 "nothing was restored. Close other programs that have the files open and try again.", 409)
        for sid, snap in changes.items():
            store.activate(sid, snap, notify=False)
        if better is not None:
            evidence.measures.keep(store.dir, better)
        if state["main"] not in files and complete and (found := _find_main(run)):
            _use_main(run, state, found)
        note = ""
        if text_only and current_results:
            note = " Only the text was restored; the active results are as they were."
        elif added_later:
            note = (f" {', '.join(added_later)} {'was' if len(added_later) == 1 else 'were'} added after version {n} "
                    f"and {'stays' if len(added_later) == 1 else 'stay'} active.")
        if better is not None:
            note += " Which way is better for a measure is also as it was then."
        m = _commit(run, state, f"Restored version {n}")
        what = " and its results" if changes else ""
        _event(state, f"Went back to version {n}{what} (saved as version {m}).{note}", m)
        save_state(run, state)
    _drop_outputs(run, gone)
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
    """Undo one change of an AI edit (one block of lines, a new file or a moved file), leaving the edit's other
    changes and later work alone. A new or moved file that was edited since stays as it is (409)."""
    state = load_state(run)
    msg = next((m for m in state["messages"] if m.get("role") == "assistant" and m.get("version") == version), None)
    change = next((c for c in (msg or {}).get("changes") or [] if c.get("id") == change_id), None)
    if not change:
        raise WorkspaceError("That change no longer exists.", 404)
    if change.get("undone"):
        raise WorkspaceError("That change was already undone.", 409)
    rel = safe_rel(change["file"])
    path = _abs(run, rel)
    if journal.on_disk(_paper(run), rel) != rel or not os.path.isfile(path):
        raise WorkspaceError(f"'{rel}' no longer exists.", 404)
    source, source_text = _moved_from(run, msg or {}, change)
    if (source or change.get("created")) and _read(path) != change["new"]:
        raise WorkspaceError(f"{rel} has been edited since, so {'moving it back' if source else 'removing it'} would "
                             "lose that work. Use the version history, or delete it in the Files pane.", 409)
    what = f"Undid a change in {rel}"
    said = f"Undid one change in {rel}, line {change['line']}"
    if source:
        there = journal.on_disk(_paper(run), source)
        if there and there != rel:
            raise WorkspaceError(f"{source} exists again, so {rel} can't be moved back to it.", 409)
        texts, gone = {source: source_text}, [rel]
        what = said = f"Moved {rel} back to {source}"
    elif change.get("created"):
        if rel == state["main"]:
            raise WorkspaceError("This file is now the main file, so it can't be removed.")
        texts, gone = {}, [rel]
    else:
        text = guards.revert(_read(path), change)
        if text is None:
            raise WorkspaceError("That part of the file has been edited since, so this change can't be undone on its "
                                 "own. Use the version history instead.", 409)
        _check_main(state, rel, text)
        texts, gone = {rel: text}, []
    back = {rel: source} if source else {}
    with _all_or_nothing(run, "undoing a change", [*texts, *gone], built=_moved_outputs(back)):
        _put_files(run, texts, gone)
        _move_outputs(run, back)
        if source and state["main"] == rel:
            _use_main(run, state, source, moved=True)
        change["undone"] = True
        n = _commit(run, state, what)
        _event(state, f"{said} (version {n}).", n)
        save_state(run, state)
    _drop_outputs(run, gone)
    return summary(run)


def _moved_from(run: str, msg: dict, change: dict) -> tuple[str, str]:
    """(where the chat moved this file from, its text there), or ("", "") when the change isn't a move. Replies saved
    before moves were recorded list the file as new; the versions around the reply still tell."""
    if change.get("moved_from"):
        return safe_rel(change["moved_from"]), change["old"]
    if not change.get("created") or not msg.get("prev_version"):
        return "", ""
    try:
        before, after = _read_version(run, msg["prev_version"])[0], _read_version(run, msg["version"])[0]
    except WorkspaceError:
        return "", ""
    same = [p for p, text in before.items() if p not in after and text == change["new"] and text.strip()]
    return (same[0], before[same[0]]) if len(same) == 1 else ("", "")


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
        if not why and data.get("layout") and re.search(r"[*]\}|resizebox|linewidth|allowbreak|caption", c["new"]):
            why = ["layout: made to fit the page"]
        if why:
            c["why"] = "; ".join(dict.fromkeys(why))[:600]
    state["messages"].append({
        "role": "assistant", "time": time.time(), "version": 1, "auto": True, "changes": changes,
        "diff": _diff({"main.tex": before}, {"main.tex": after}),
        "text": "After writing, the editor pass and fact check" + (", then the layout check," if data.get("layout") else "")
                + f" changed {len(changes)} place(s) in main.tex. "
                "Review them: keep the ones you agree with and reject the others.",
    })


@_locked
def rename_file(run: str, rel: str, new_rel: str) -> dict:
    """Rename or move a file, or a folder with everything in it. The main file stays the main file."""
    state = load_state(run)
    rel, new_rel = _there(run, rel), _new_path(new_rel)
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
    if rel == state["main"] and not new_rel.lower().endswith(".tex"):
        raise WorkspaceError("This is the main file, so its name must end in .tex. Choose another main file first.")
    here = _inside(run, rel) if folder else [rel]
    docs = {p: new_rel + p[len(rel):] for p in here if p.lower().endswith(".tex")}
    with _by_hand(run, f"moving {rel}", [*here, *(new_rel + p[len(rel):] for p in here)], built=_moved_outputs(docs)):
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        journal.patiently(os.replace, src, dst)
        _move_outputs(run, docs)
        if state["main"] == rel:
            _use_main(run, state, new_rel, moved=True)
        elif folder and state["main"].startswith(rel + "/"):
            _use_main(run, state, new_rel + state["main"][len(rel):], moved=True)
        if folder and not any(f["path"].startswith(new_rel + "/") for f in list_files(run)):
            return summary(run)  # an empty folder: nothing to keep a version of
        moved = posixpath.basename(rel) == posixpath.basename(new_rel)
        what = f"{'Moved' if moved else 'Renamed'} {'the folder ' if folder else ''}{rel} to {new_rel}"
        n = _commit(run, state, what)
        _event(state, f"{what} (version {n}). References to it in other files were not changed.", n)
        save_state(run, state)
    return summary(run)
