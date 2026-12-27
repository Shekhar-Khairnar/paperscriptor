"""Compiling: missing-figure placeholders, LaTeX errors, PDF<->source jumps (SyncTeX) and the .zip export."""

import contextlib
import gzip
import hashlib
import json
import os
import posixpath
import re
import shutil
import time
import uuid
import zipfile

from .. import journal, latex, locking
from .project import (
    BUILD_EXT,
    MAX_TEXT,
    OUTPUT,
    SHOWN,
    WorkspaceError,
    _abs,
    _all_files,
    _all_or_nothing,
    _file_hash,
    _included,
    _left_in_paper,
    _outputs,
    _paper,
    _pdf_for,
    _put_files,
    _read,
    _snapshot,
    _source_files,
    is_text,
    load_state,
    safe_rel,
    save_state,
    summary,
)
from . import live
from .chat import INPUT_RE


# --------------------------------------------------------------------------- #
# Compile and download
# --------------------------------------------------------------------------- #
GRAPHICS_RE = re.compile(r"\\includegraphics\*?\s*(?:\[[^\]]*\])?\s*\{([^}]+)\}")
GRAPHICSPATH_RE = re.compile(r"\\graphicspath\s*\{((?:\s*\{[^}]*\})+)\s*\}")
GRAPHIC_EXTS = (".pdf", ".png", ".jpg", ".jpeg", ".eps")


def _strip_comment(line: str) -> str:
    return re.sub(r"(?<!\\)%.*", "", line)


def _used_tex_files(run: str, main: str) -> list[str]:
    """The main file plus every .tex file it pulls in with \\input / \\include (recursively)."""
    order, queue = [], [main]
    while queue:
        cur = queue.pop(0)
        if cur in order or not os.path.isfile(_abs(run, cur)):
            continue
        order.append(cur)
        text = "\n".join(_strip_comment(l) for l in _read(_abs(run, cur)).splitlines())
        for ref in INPUT_RE.findall(text):
            ref = posixpath.normpath(ref.strip())
            for cand in (ref, ref + ".tex"):
                try:
                    cand = safe_rel(cand)
                except WorkspaceError:
                    continue
                if os.path.isfile(_abs(run, cand)):
                    queue.append(cand)
                    break
    return order


def missing_figures(run: str, main: str) -> list[dict]:
    """Figures used with \\includegraphics whose files are not in the project: [{file, line, name}]."""
    used = _used_tex_files(run, main)
    paths = [""]
    for rel in used:
        for group in GRAPHICSPATH_RE.findall(_read(_abs(run, rel))):
            paths += [d.strip() for d in re.findall(r"\{([^}]*)\}", group)]
    missing, seen = [], set()
    for rel in used:
        for i, line in enumerate(_read(_abs(run, rel)).splitlines(), 1):
            for name in GRAPHICS_RE.findall(_strip_comment(line)):
                name = name.strip()
                if not name or "#" in name or "\\" in name:
                    continue  # macro arguments, not real file names
                ext = os.path.splitext(name)[1].lower()
                cands = [name] if ext in GRAPHIC_EXTS else [name + e for e in GRAPHIC_EXTS]
                found = any(os.path.isfile(os.path.join(_paper(run), *(posixpath.join(d, c).split("/"))))
                            for d in paths for c in cands if posixpath.normpath(posixpath.join(d, c))[:2] != "..")
                if not found and name not in seen:
                    seen.add(name)
                    missing.append({"file": rel, "line": i, "name": name})
    return missing


def _png(width: int, height: int) -> bytes:
    """A light grey PNG with a darker border (pure Python, used as a placeholder figure)."""
    import struct
    import zlib
    rows = []
    for y in range(height):
        edge = y < 4 or y >= height - 4
        row = bytearray([0])
        for x in range(width):
            row += b"\x9a\x9a\x9a" if edge or x < 4 or x >= width - 4 else b"\xe6\xe6\xe6"
        rows.append(bytes(row))
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b"")


def _placeholder_pdf(label: str) -> bytes:
    text = re.sub(r"[()\\]", "", label)[:60]
    content = (f"0.9 g 0 0 400 250 re f 0.6 G 4 w 2 2 396 246 re S 0.35 g "
               f"BT /F1 14 Tf 20 120 Td (Missing figure: {text}) Tj ET\n")
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 400 250] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            f"<< /Length {len(content)} >>\nstream\n{content}endstream", "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offs = "%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n" + "".join(f"{o:010d} 00000 n \n" for o in offs)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF"
    return out.encode("latin-1")


def _make_placeholders(run: str, missing: list[dict], root: str | None = None) -> str | None:
    """Write placeholder images for missing figures into run/build/placeholders, or into root (never into the
    project)."""
    if not missing:
        return None
    root = root or os.path.join(run, "build", "placeholders")
    shutil.rmtree(root, ignore_errors=True)
    png = None
    for m in missing:
        name = m["name"]
        ext = os.path.splitext(name)[1].lower()
        if ext not in GRAPHIC_EXTS:
            name, ext = name + ".png", ".png"
        if ext == ".eps":
            continue  # can't be placed by every engine; the error message will name it
        target = os.path.normpath(os.path.join(root, *name.split("/")))
        if not target.startswith(os.path.normpath(root) + os.sep):
            continue
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "wb") as f:
            if ext == ".pdf":
                f.write(_placeholder_pdf(posixpath.basename(m["name"])))
            else:
                png = png or _png(400, 250)
                f.write(png)  # .jpg/.jpeg too: graphicx reads the file type from the data
    return root


def included_outputs(run: str, root: str, main: str | None = None) -> dict[str, str]:
    """{path: file}: compiled PDFs of other documents of the project that the text includes by name (a supplement that shows
    the paper). They aren't files of the author, but root, a copy of the project, needs them."""
    files = _all_files(root)
    built = {doc: pdf for doc in files if doc.lower().endswith(".tex") and doc != main and os.path.isfile(pdf := _pdf_for(run, doc))}
    said = _included(root, files)[0] if built else set()
    names = {posixpath.basename(f) for f in files}
    return {path: pdf for doc, pdf in built.items() for path in (os.path.splitext(doc)[0] + ".pdf", posixpath.basename(os.path.splitext(doc)[0]) + ".pdf")
            if path in said and posixpath.basename(path) not in names}


def _job_name(root: str, main: str, missing: list[dict]) -> dict[str, str]:
    """LaTeX writes the PDF of plot.tex as plot.pdf, over a figure of that name or in its place. The build then gets
    another name."""
    stem = posixpath.basename(os.path.splitext(main)[0])
    files = _all_files(root)
    figures = {posixpath.basename(f)[:-4].casefold() for f in files if f.lower().endswith(".pdf")}
    figures |= {re.sub(r"\.pdf$", "", posixpath.basename(m["name"]).casefold()) for m in missing}
    if stem.casefold() not in figures:
        return {}
    taken, job = {posixpath.basename(os.path.splitext(f)[0]).casefold() for f in files} | figures, stem + "-paper"
    while job.casefold() in taken:
        job += "x"
    return {"job": job}


def _compile_in(run: str, root: str, main: str) -> tuple[dict, list[dict]]:
    """Compile root/paper/main, a copy of the project, with what it uses of the project's other documents and with
    placeholders for missing figures. The PDF, its jumps and labels go to root/output. Returns the result, with files
    relative to the paper, and the missing figures."""
    paper_dir = _paper(root)
    for doc in _all_files(root) if os.path.isdir(os.path.join(run, OUTPUT)) else []:
        labels = os.path.join(run, *_outputs(doc)[2].split("/"))      # \externaldocument{supplement} reads its labels
        if doc != main and doc.lower().endswith(".tex") and os.path.isfile(labels):
            for name in (doc, posixpath.basename(doc)):
                shutil.copyfile(labels, _abs(root, os.path.splitext(name)[0] + ".aux"))
    for path, pdf in included_outputs(run, root, main).items():
        os.makedirs(os.path.dirname(_abs(root, path)), exist_ok=True)
        shutil.copyfile(pdf, _abs(root, path))
    missing = missing_figures(root, main)
    holder = _make_placeholders(root, missing, os.path.join(root, "placeholders"))
    named = _job_name(root, main, missing)
    res = latex.compile_project(paper_dir, main, search_dirs=[holder] if holder else [], **named)
    if res["pdf"]:
        stem = named.get("job") or posixpath.basename(os.path.splitext(main)[0])
        for ext, rel in zip(SHOWN, _outputs(main)):
            made, kept = os.path.join(paper_dir, stem + ext), os.path.join(root, *rel.split("/"))
            if os.path.isfile(made):
                os.makedirs(os.path.dirname(kept), exist_ok=True)
                shutil.copyfile(made, kept)
        res["pdf"] = _pdf_for(root, main)
    names = {posixpath.basename(m["name"]) for m in missing}
    res["errors"] = [e for e in res["errors"]  # placeholders stand in for these
                     if not (names and "picture" in e["message"].lower() and any(n in e["message"] for n in names))]
    res["problems"] = [p for p in res.get("problems") or []
                       if not (p["kind"] == "picture" and any(n in p["what"] for n in names))]
    paper_abs = os.path.abspath(paper_dir).replace("\\", "/").rstrip("/") + "/"
    for e in res["errors"] + res["problems"]:
        f = (e.get("file") or "").replace("\\", "/")
        if f and (os.path.isabs(f) or ":" in f[:3]):
            fa = os.path.abspath(f).replace("\\", "/")
            e["file"] = fa[len(paper_abs):] if fa.lower().startswith(paper_abs.lower()) else None
            if not e["file"]:
                said = "message" if "message" in e else "what"
                e[said] = f"{posixpath.basename(f)}: {e[said]}"
        elif not f and e.get("line"):
            e["file"] = main
    return res, missing


def inputs_hash(files: dict, main: str, engine: str | None) -> str:
    """What a build depends on: every text file, the main file and the engine (images are not hashed)."""
    return hashlib.sha256(json.dumps([sorted(files.items()), main, engine]).encode()).hexdigest()[:20]


def assets_hash(run: str, copy: str | None = None) -> str:
    """The figures and other files a build depends on that aren't versioned text, in the project or in a copy of it. A
    picture drawn from a .drawio file counts as that text."""
    root = copy or run
    return hashlib.sha256(json.dumps([[rel, "drawn" if rel.lower().endswith(".pdf") and live.is_drawn(_abs(root, rel)) else _file_hash(_abs(root, rel))]
                                      for rel in _source_files(run, copy) if not _versioned(root, rel)]).encode()).hexdigest()[:20]


STAGED_DIR = "staged"


def compile_staged(run: str, main: str, changes: dict[str, str], name: str = STAGED_DIR, folder: str | None = None) -> dict:
    """Compile the project with some files replaced by new text (changes: path -> text), in a copy: a new folder in
    run/build/<name>, removed afterwards, or folder, which the caller removes. The project, its PDF and its compile record
    stay as they are. Returns a compile record without "time"; "pdf" is True when a PDF was produced."""
    root = folder or os.path.join(run, "build", name, uuid.uuid4().hex[:8])
    _sweep(run)
    try:
        return _staged(run, main, changes, root)
    finally:
        if not folder:
            shutil.rmtree(root, ignore_errors=True)


def _staged(run: str, main: str, changes: dict[str, str], root: str) -> dict:
    shutil.rmtree(root, ignore_errors=True)
    copy = os.path.join(root, "paper")
    with locking.project_lock(run):      # one state of the project, not half of a change
        for rel in _source_files(run):
            dest = os.path.join(copy, *rel.split("/"))
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.copyfile(_abs(run, rel), dest)
    for rel, text in changes.items():
        dest = os.path.join(copy, *safe_rel(rel).split("/"))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "w", encoding="utf-8", newline="") as f:
            f.write(text)
    res, _ = _compile_in(run, root, main)
    return {"ok": bool(res["pdf"]) and not res["errors"], "errors": res["errors"], "message": res["message"],
            "engine": res["engine"], "fonts": res.get("fonts") or [], "problems": res["problems"],
            "seconds": res["seconds"], "pdf": bool(res["pdf"]), "main": main,
            "status": res.get("status") or ("ok" if res["pdf"] else "no_pdf")}


def _working(run: str, name: str) -> str:
    """The folder for the chat's builds. One chat works on a project at a time in each process, and the command line can
    be another one, so each has its own."""
    return os.path.join(run, "build", f"{name}-{os.getpid()}")


def compile_files(run: str, main: str, texts: dict[str, str], others: dict[str, str], name: str = "chat") -> dict:
    """Compile a working copy of the project in run/build/<name>: texts {path: text}, and others {path: the project
    file it comes from} for figures and other files that aren't text. The project stays as it is. Returns a record
    like compile_staged."""
    root = _working(run, name)
    _sweep(run)
    shutil.rmtree(root, ignore_errors=True)
    copy = _paper(root)
    for rel, source in others.items():
        if os.path.isfile(_abs(run, source)):
            dest = _abs(root, rel)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.copyfile(_abs(run, source), dest)
    for rel, text in texts.items():
        dest = _abs(root, rel)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "w", encoding="utf-8", newline="") as f:
            f.write(text)
    live.draw(run, copy)
    assets = assets_hash(run, root)
    res, missing = _compile_in(run, root, main)
    return {"ok": bool(res["pdf"]) and not res["errors"], "errors": res["errors"], "message": res["message"],
            "engine": res["engine"], "fonts": res.get("fonts") or [], "problems": res["problems"],
            "seconds": res["seconds"], "pdf": bool(res["pdf"]), "main": main,
            "missing": missing, "assets": assets, "status": res.get("status") or ("ok" if res["pdf"] else "no_pdf")}


DRAFT_DIR = "draft"


def compile_draft(run: str, main: str, texts: dict[str, str], moves: dict[str, str], copies: dict[str, str]) -> dict:
    """Compile what a chat reply would make of the project, without touching the project: texts are all its text
    files, moves {from: to} and copies {to: from} apply to its other files. Returns a compile record like that of
    compile_run(); publish_draft() puts its PDF in the project once the reply is saved."""
    others = {moves.get(rel, rel): rel for rel in _source_files(run) if rel not in texts and not _versioned(run, rel)}
    others.update(copies)
    record = compile_files(run, main, texts, others, name=DRAFT_DIR)
    return {**record, "time": time.time(), "inputs": inputs_hash(texts, main, latex.engine())}


def _versioned(run: str, rel: str) -> bool:
    """A text file the editor works on (a larger one is only passed along)."""
    return is_text(rel) and os.path.getsize(_abs(run, rel)) <= MAX_TEXT


def publish_draft(run: str, state: dict, record: dict) -> bool:
    """Show the PDF of the last compile_draft() as the project's, with its labels and jumps to the source, and note it in
    state (the caller saves it). The caller holds the lock and has written the draft. False when the project isn't what
    was compiled (something else changed meanwhile), and the project then has to be compiled again, or when the PDF can't
    be replaced, which the record then says."""
    if record["inputs"] != inputs_hash(_snapshot(run), record["main"], latex.engine()):
        return False
    live.draw(run)       # figures the edit made: the draft drew them in its copy
    if record["assets"] != assets_hash(run):
        return False     # a figure was replaced meanwhile
    return _publish(run, state, record, _next_build(state), state["version"], _working(run, DRAFT_DIR))


# --------------------------------------------------------------------------- #
# Which build is shown. Builds are numbered in the order in which they read the project, and each works in a folder of
# its own, so a slow one can finish at any time without touching what a newer one made.
# --------------------------------------------------------------------------- #
def _next_build(state: dict) -> int:
    state["builds"] = state.get("builds", 0) + 1
    return state["builds"]


def _publish(run: str, state: dict, record: dict, number: int, version: int, root: str) -> bool:
    """Make this build the project's, under the project's lock: its record and its PDF, each only when no newer build
    gave one (a newer build that failed keeps its errors, and this PDF is still the newest there is). root: the folder it
    was built in. False when the PDF can't be put in place."""
    if record["main"] != state["main"]:
        return True                 # another main file was chosen meanwhile: this is a build of another paper
    shown = True
    if record["pdf"] and number > state.get("pdf_build", 0):
        shown = _show(run, root, record["main"])
        if shown:
            state["pdf_build"], state["pdf_version"] = number, version
        else:
            record = {**record, "ok": False, "pdf": False, "status": "no_pdf",
                      "message": "The new PDF couldn't replace the old one. Close the PDF in other programs and compile again."}
    if number > (state.get("compile") or {}).get("build", 0):
        state["compile"] = {**record, "version": version, "build": number}
    return shown


def shown_files(main: str) -> list[str]:
    """What showing a build of main changes, as paths in the project's folder. paper.pdf is a second copy, for the author."""
    return [*_outputs(main), "paper.pdf"]


def _show(run: str, root: str, main: str) -> bool:
    """Put the PDF built in root in the project, with its labels and its jumps to the source: all of them, or none when
    one can't be replaced (False)."""
    built, target = os.path.splitext(_pdf_for(root, main))[0], os.path.splitext(_pdf_for(run, main))[0]
    new, old, done = {}, {}, []
    os.makedirs(os.path.dirname(target), exist_ok=True)
    try:
        for ext in SHOWN:     # all of them are ready, and the old ones kept, before the first one is replaced
            name = f"{target}{ext}.{uuid.uuid4().hex[:8]}"
            if os.path.exists(target + ext):
                old[ext] = name + ".old.tmp"
                shutil.copyfile(target + ext, old[ext])
            if not os.path.exists(built + ext):
                continue
            new[ext] = name + ".tmp"
            if ext == ".synctex.gz":
                _retarget(built + ext, new[ext], _paper(root), _paper(run))
            else:
                shutil.copyfile(built + ext, new[ext])
        for ext in SHOWN:
            if ext in new:
                journal.patiently(os.replace, new[ext], target + ext)
            elif ext in old:          # an older PDF's jumps would lead to the wrong lines
                journal.patiently(os.remove, target + ext)
            done.append(ext)
    except OSError:
        for ext in done:
            with contextlib.suppress(OSError):
                if ext in old:
                    journal.patiently(os.replace, old[ext], target + ext)
                elif ext in new:
                    journal.patiently(os.remove, target + ext)
        return False
    finally:
        for tmp in [*new.values(), *old.values()]:
            with contextlib.suppress(OSError):
                os.remove(tmp)
    second = os.path.join(run, "paper.pdf")
    try:                                   # open in another program: it stays the older one, whole
        shutil.copyfile(target + ".pdf", second + ".tmp")
        journal.patiently(os.replace, second + ".tmp", second)
    except OSError:
        with contextlib.suppress(OSError):
            os.remove(second + ".tmp")
    return True


def _retarget(source: str, dest: str, there: str, here: str) -> None:
    """A SyncTeX file names the source files by their full paths: those of the folder it was built in become the
    project's."""
    there, here = (os.path.abspath(p).replace("\\", "/") for p in (there, here))
    with gzip.open(source, "rt", encoding="utf-8", errors="surrogateescape", newline="") as f:
        lines = f.read().split("\n")
    for i, line in enumerate(lines):
        if line.startswith("Input:"):
            tag, _, name = line[6:].partition(":")
            name = name.replace("\\", "/")
            if name.lower().startswith(there.lower() + "/"):
                lines[i] = f"Input:{tag}:{here}{name[len(there):]}"
    with gzip.open(dest, "wt", encoding="utf-8", errors="surrogateescape", newline="") as f:
        f.write("\n".join(lines))


def _error_key(e: dict) -> tuple:
    """An error's identity across two builds: the text near it may differ (a replaced number), the place doesn't."""
    return (e.get("file"), e.get("line"), re.sub(r"\s*\(near: .*\)$", "", e.get("message") or ""))


def compile_check(run: str, changes: dict[str, str]) -> dict:
    """Would these new file texts build as well as the current ones? Compiles them in run/build (never in the
    project) and compares with the current build: the project's last build when it compiled exactly the current
    files with the same engine, else a fresh build of a copy.

    Returns {checked, engine, outcome, blocking, new_errors, pdf_before, pdf_after, pdf_lost, problem, note}.
    outcome: skipped (no LaTeX engine), passed (a PDF, no new errors), improved (a PDF where the current text gives
    none), regressed (new errors, or the PDF is no longer produced) or failed (no PDF with the new text nor the
    current one: inconclusive, never a success). blocking is True for regressed and failed: the caller writes only
    if the author accepts it. problem is the engine's message when the new text produced no PDF."""
    eng = latex.engine()
    if not eng:
        return {"checked": False, "engine": None, "outcome": "skipped", "blocking": False, "new_errors": [],
                "pdf_before": None, "pdf_after": None, "pdf_lost": False, "problem": "",
                "note": "No LaTeX engine is installed, so the new text was not compiled before it was written."}
    state = load_state(run)
    main = state["main"]
    last = state.get("compile") or {}
    current = inputs_hash(_snapshot(run), main, eng)
    if last.get("inputs") == current and last.get("main") == main and last.get("engine") == eng and last.get("assets") == assets_hash(run):
        base = last
    else:
        base = compile_staged(run, main, {}, name=STAGED_DIR + "-before")
    after = compile_staged(run, main, changes)
    known = {_error_key(e) for e in base.get("errors") or []}
    new_errors = [e for e in after["errors"] if _error_key(e) not in known]
    pdf_before, pdf_after = bool(base.get("pdf")), bool(after["pdf"]) and after.get("status") in ("ok", "errors")
    problem = "" if pdf_after else (after.get("message") or "the engine gave no message")
    n, left = len(new_errors), len(after["errors"])
    if pdf_after and not pdf_before:     # the current text builds nothing to compare with: every error is "remaining"
        outcome = "improved"
        note = (f"Compiled with {eng}: the new text produces a PDF, which the current text doesn't"
                + (f"; {left} LaTeX error{'' if left == 1 else 's'} remain." if left else "."))
    elif n:
        outcome = "regressed"
        note = (f"Compiled with {eng}: the new text adds {n} LaTeX error{'' if n == 1 else 's'}"
                + (f" and no PDF is produced ({problem})." if not pdf_after else "."))
    elif not pdf_after and pdf_before:
        outcome = "regressed"
        note = f"Compiled with {eng}: the new text no longer produces a PDF ({problem})."
        new_errors = [{"file": None, "line": None, "message": problem}]
    elif not pdf_after:
        outcome = "failed"
        note = (f"Compiled with {eng}, but no PDF was produced, with the new text or with the current one "
                f"({problem}). The check is inconclusive.")
    else:
        outcome = "passed"
        note = f"Compiled with {eng}: no new LaTeX errors."
    return {"checked": True, "engine": eng, "outcome": outcome, "blocking": outcome in ("regressed", "failed"),
            "new_errors": new_errors, "pdf_before": pdf_before, "pdf_after": pdf_after,
            "pdf_lost": pdf_before and not pdf_after, "problem": problem, "note": note}


RUN_DIR = "compile-"


def compile_run(run: str) -> dict:
    """Build the PDF of the project as it is now, in a copy of its own (run/build/compile-N), and show it unless a newer
    build was faster. The record in state["compile"] names the version it compiled (the text may change while it runs)
    and the hash of its files ("inputs"); state["pdf_version"] names the version of the PDF on screen, which stays the
    last good one when a build produces none."""
    journal.recover(run)
    live.draw(run)            # slow the first time, so before the lock; the copy then finds its pictures ready
    with locking.project_lock(run):
        state = load_state(run)
        main, version, number = state["main"], state["version"], _next_build(state)
        save_state(run, state)
        root = os.path.join(run, "build", f"{RUN_DIR}{number}")
        _sweep(run)
        try:
            own, files = os.path.splitext(posixpath.basename(main))[0], _all_files(run)
            skip = {own + ext for ext in BUILD_EXT} | set(_left_in_paper(run, run, files))
            for rel in files:      # all but this paper's own output (a shipped .bbl is input)
                if rel in skip:
                    continue
                dest = _abs(root, rel)
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                shutil.copyfile(_abs(run, rel), dest)
            inputs = inputs_hash(_snapshot(root), main, latex.engine())
            wrong = live.draw(run, _paper(root))
            assets = assets_hash(run, root)
        except BaseException as e:
            shutil.rmtree(root, ignore_errors=True)
            if isinstance(e, OSError):
                raise WorkspaceError(f"Couldn't copy the project to compile it ({e.strerror or e}). Free some disk space, then try again.", 409)
            raise
    try:
        res, missing = _compile_in(run, root, main)
        record = {"ok": bool(res["pdf"]) and not res["errors"], "errors": res["errors"], "message": res["message"],
                  "engine": res["engine"], "fonts": res.get("fonts") or [], "problems": wrong + res["problems"],
                  "seconds": res["seconds"], "time": time.time(),
                  "pdf": bool(res["pdf"]), "main": main, "missing": missing, "inputs": inputs, "assets": assets,
                  "status": res.get("status") or ("ok" if res["pdf"] else "no_pdf")}
        journal.recover(run)
        with locking.project_lock(run):
            state = load_state(run)  # may have changed during a long compile
            with _all_or_nothing(run, "showing the new PDF", [], built=shown_files(main)):    # the PDF and what is said about it
                _publish(run, state, record, number, version, root)
                save_state(run, state)
    finally:
        shutil.rmtree(root, ignore_errors=True)
    return summary(run)


def _sweep(run: str) -> None:
    """Remove what builds, trials and downloads left when a crash cut them short: none runs for an hour."""
    build = os.path.join(run, "build")
    for folder, starts in [(build, (RUN_DIR, ZIP_NAME, DRAFT_DIR, "chat", "before"))] + [
            (os.path.join(build, n), ("",)) for n in (STAGED_DIR, STAGED_DIR + "-before", "fix")]:
        for name in os.listdir(folder) if os.path.isdir(folder) else []:
            full = os.path.join(folder, name)
            with contextlib.suppress(OSError):
                if name.startswith(starts) and time.time() - os.path.getmtime(full) > 3600:
                    shutil.rmtree(full) if os.path.isdir(full) else os.remove(full)


ZIP_NAME = "download-"


def download_zip(run: str, anyway: bool = False) -> str:
    """build_zip() for one download, in a file of its own that the caller removes: a later one doesn't change it."""
    os.makedirs(os.path.join(run, "build"), exist_ok=True)
    _sweep(run)
    return build_zip(run, anyway, os.path.join(run, "build", f"{ZIP_NAME}{uuid.uuid4().hex[:8]}.zip"))


def write_zip(run: str, out: str, root: str) -> None:
    """Every .zip of a paper is written here: the author's files in root (the project or a copy of it), and the compiled PDFs
    they include. Nothing else that LaTeX made: a .synctex.gz names folders of this computer."""
    with zipfile.ZipFile(out + ".part", "w", zipfile.ZIP_DEFLATED) as z:
        for rel in _source_files(run, root):
            z.write(_abs(root, rel), rel)
        for rel, pdf in included_outputs(run, root).items():
            z.write(pdf, rel)
    journal.patiently(os.replace, out + ".part", out)


def build_zip(run: str, anyway: bool = False, out: str = "") -> str:
    """The project as a .zip. The figures, tables and captions that come from the results are made again for it, in a
    copy, so they say what the results say now, also when the paper wasn't compiled since. One that can't be made stops
    the export (409) unless anyway: the .zip then has the file as it is in the project, if there is one."""
    journal.recover(run)
    out, root = out or os.path.join(run, "paper.zip"), os.path.join(run, "build", "export")
    with locking.project_lock(run):
        texts = _snapshot(run)
        paper, wrong = _paper(run), []
        try:
            if any(live.kind_of(p) or p.lower().endswith(live.DIAGRAM) for p in texts):
                paper = _paper(root)
                shutil.rmtree(root, ignore_errors=True)
                shutil.copytree(_paper(run), paper)
                results = live.Results(run)
                new, wrong = live.written(texts, results)
                new |= live.captions({**texts, **new}, results)
                _put_files(root, new)
                wrong += live.draw(run, paper)
            if wrong and not anyway:
                raise WorkspaceError("Not exported, because the .zip would be out of date or incomplete. " + " ".join(p["what"] for p in wrong[:5]), 409)
            write_zip(run, out, os.path.dirname(paper))
        finally:
            shutil.rmtree(root, ignore_errors=True)
    return out


def sync_forward(run: str, rel: str, line: int) -> dict:
    from .. import synctex
    state = load_state(run)
    path = os.path.splitext(_pdf_for(run, state["main"]))[0] + ".synctex.gz"
    hit = synctex.forward(path, _paper(run), safe_rel(rel), int(line))
    if not hit:
        raise WorkspaceError("No position found. Compile first, then try again.", 404)
    return hit


def sync_inverse(run: str, page: int, x: float, y: float) -> dict:
    from .. import synctex
    state = load_state(run)
    path = os.path.splitext(_pdf_for(run, state["main"]))[0] + ".synctex.gz"
    hit = synctex.inverse(path, _paper(run), int(page), float(x), float(y))
    if not hit or not os.path.isfile(_abs(run, hit["path"])):
        raise WorkspaceError("No source line found for that spot.", 404)
    return hit
