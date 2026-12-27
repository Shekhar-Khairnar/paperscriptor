"""A recovery journal for changes that write several things at once: paper files, the active results, the
version history and a refresh's status. Used by results refreshes (apply, undo), restoring a version, chat edits,
uploads and undoing one change.

The rule is simple: until done() removes the journal, the change hasn't happened. begin() saves everything the
change may write, as it was (a file that didn't exist is saved as None). If the process stops before done(), even
right after its last write, recover() puts every one of those back, makes the saved results active again and
removes version files the history doesn't list, so the files, results, history and status agree. Recovering twice
gives the same state, and an interrupted recovery can run again. Files that aren't text (figures, PDFs) are kept as
copies in workspace/journal_files.

Names are compared as the disk spells them: on Windows and macOS main.tex and Main.tex are one file, and a name in
another case than the one on disk counts as a file that doesn't exist.

begin() and done() are called while holding the project's lock, and recover() takes it, so a journal another
thread or process is still working on is never mistaken for an interrupted one. A journal that can't be read or
applied is kept (renamed .damaged) and the author is told; nothing is guessed.
"""

from __future__ import annotations

import filecmp
import json
import os
import re
import shutil
import time
from collections.abc import Callable
from typing import Any

from . import locking

NAME = os.path.join("workspace", "journal.json")
STATE = "workspace/state.json"
BLOBS = os.path.join("workspace", "journal_files")


def path(run: str) -> str:
    return os.path.join(run, NAME)


def pending(run: str) -> bool:
    return os.path.exists(path(run))


def _full(run: str, rel: str) -> str:
    rel = rel.replace("\\", "/")
    if rel.startswith("/") or ".." in rel.split("/") or ":" in rel:
        raise ValueError(f"bad journal path {rel!r}")
    return os.path.join(run, *rel.split("/"))


def on_disk(root: str, rel: str) -> str | None:
    """How the disk spells rel (a path under root), or None when there is no such file or folder. The answer differs
    from rel only in upper and lower case, and only on systems where both spellings are the same file."""
    if not os.path.exists(os.path.join(root, *rel.split("/"))):
        return None
    out: list[str] = []
    for part in rel.split("/"):
        names = os.listdir(os.path.join(root, *out))
        if part not in names:   # not listed in any case: the system matches names in yet another way, so trust it
            part = next((n for n in names if n.casefold() == part.casefold()), part)
        out.append(part)
    return "/".join(out)


def match_case(root: str, rel: str) -> None:
    """Rename a file or folder that exists under another upper/lower case spelling of rel to rel."""
    actual = on_disk(root, rel)
    if actual is None or actual == rel:
        return
    want, have = rel.split("/"), actual.split("/")
    for i, name in enumerate(want):
        if have[i] != name:
            folder = os.path.join(root, *want[:i])
            os.rename(os.path.join(folder, have[i]), os.path.join(folder, name))


def patiently(action: Callable[..., None], *paths: str) -> None:
    """os.replace or os.remove. On Windows a virus scanner or a sync program can hold a file for a moment: wait for it,
    a second in all."""
    for pause in (0.05, 0.1, 0.2, 0.3, 0.35):
        try:
            return action(*paths)
        except PermissionError:
            time.sleep(pause)
    action(*paths)


def _read(full: str) -> str | None:
    if not os.path.exists(full):
        return None
    with open(full, encoding="utf-8", newline="") as f:
        return f.read()


def _put(full: str, text: str | None) -> None:
    if text is None:
        if os.path.exists(full):
            patiently(os.remove, full)
        return
    os.makedirs(os.path.dirname(full), exist_ok=True)
    tmp = full + ".journal-tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    patiently(os.replace, tmp, full)


def _max_version(state_text: str | None) -> int:
    try:
        return max([int(v["n"]) for v in json.loads(state_text or "{}").get("versions") or []] or [0])
    except (ValueError, TypeError, KeyError):
        return 0


def begin(run: str, what: str, files: list[str], results: dict[str, str] | None = None,
          blobs: list[str] | None = None) -> None:
    """Save what a change may overwrite. files: text files, as paths relative to the project folder
    ("paper/main.tex", "evidence/refresh/r_x.json"); the version history (workspace/state.json) is always saved.
    results: {source id: snapshot id} to make active again on recovery. blobs: files of any kind, saved as copies."""
    def with_real(rels) -> set[str]:   # a file on disk under another spelling is saved under its own name too
        return set(rels) | {real for real in (on_disk(run, rel) for rel in rels) if real}

    rels = sorted(with_real(files) | {STATE})
    saved = {rel: _read(_full(run, rel)) if on_disk(run, rel) == rel else None for rel in rels}
    folder = os.path.join(run, BLOBS)
    shutil.rmtree(folder, ignore_errors=True)     # left by a change that ended while its journal was removed
    copies: dict[str, str | None] = {}
    for i, rel in enumerate(sorted(with_real(blobs or []))):
        copies[rel] = None
        if on_disk(run, rel) == rel and os.path.isfile(_full(run, rel)):
            os.makedirs(folder, exist_ok=True)
            copies[rel] = f"{i:04d}"
            shutil.copy2(_full(run, rel), os.path.join(folder, f"{i:04d}"))
    new_folders = set()
    for rel in [*rels, *copies]:
        parent = rel.rpartition("/")[0]
        while parent and not os.path.isdir(_full(run, parent)):
            new_folders.add(parent)
            parent = parent.rpartition("/")[0]
    data = {"what": what, "time": time.time(), "files": saved, "results": results or {}, "blobs": copies,
            "new_folders": sorted(new_folders, key=len, reverse=True), "max_version": _max_version(saved[STATE])}
    _put(path(run), json.dumps(data))


def done(run: str) -> None:
    """The change is complete: the commit point."""
    try:
        patiently(os.remove, path(run))
    except FileNotFoundError:
        pass
    shutil.rmtree(os.path.join(run, BLOBS), ignore_errors=True)


def _rollback(run: str, data: dict[str, Any]) -> None:
    blobs = data.get("blobs") or {}
    # what didn't exist goes first: it may be a saved file under another upper/lower case spelling
    for rel in [r for r, text in data["files"].items() if text is None] + [r for r, copy in blobs.items() if not copy]:
        _put(_full(run, rel), None)
    for folder in data.get("new_folders") or []:
        try:
            os.rmdir(_full(run, folder))          # only an empty folder
        except OSError:
            pass
    for rel, text in data["files"].items():
        if text is not None:
            match_case(run, rel)
            _put(_full(run, rel), text)
    for rel, copy in blobs.items():
        if copy:
            match_case(run, rel)
            full = _full(run, rel)
            if os.path.isfile(full) and filecmp.cmp(full, os.path.join(run, BLOBS, copy), shallow=False):
                continue        # not changed yet, and maybe open in another program
            os.makedirs(os.path.dirname(full), exist_ok=True)
            shutil.copy2(os.path.join(run, BLOBS, copy), full + ".journal-tmp")
            patiently(os.replace, full + ".journal-tmp", full)
    vdir = os.path.join(run, "workspace", "versions")
    if os.path.isdir(vdir):
        for name in os.listdir(vdir):
            m = re.fullmatch(r"v(\d+)\.json", name)
            if m and int(m.group(1)) > int(data.get("max_version") or 0):
                os.remove(os.path.join(vdir, name))     # written by the change, never listed in the history
    if data.get("results"):
        from . import evidence
        store = evidence.open_store(run)
        active = store.active_results()
        for source_id, snapshot_id in data["results"].items():
            if snapshot_id and active.get(source_id) != snapshot_id:
                store.activate(source_id, snapshot_id, notify=False)


def _tell(run: str, text: str) -> None:
    from .workspace import project as wsp
    try:
        state = wsp.load_state(run)
    except Exception:   # noqa: BLE001 (no state to tell: the project has no editor state yet)
        return
    wsp._event(state, text)
    wsp.save_state(run, state)


def rollback(run: str) -> None:
    """Undo a change that failed with an error, right away (the caller holds the project's lock, and re-raises its
    error). If the rollback fails too, the journal stays and the next recover() tries again."""
    try:
        with open(path(run), encoding="utf-8") as f:
            data = json.load(f)
        _rollback(run, data)
    except Exception:   # noqa: BLE001
        return
    done(run)


def recover(run: str) -> bool:
    """Roll back a change that was interrupted. True when something was rolled back."""
    if not pending(run) or locking.held(run):
        return False          # nothing to do, or this thread's own change is in progress
    with locking.project_lock(run):
        if not pending(run):
            return False      # it finished while we waited
        try:
            with open(path(run), encoding="utf-8") as f:
                data = json.load(f)
            what = str(data.get("what") or "a change")
            _rollback(run, data)
        except Exception as e:   # noqa: BLE001
            damaged = path(run) + ".damaged"
            if os.path.exists(damaged):
                damaged = f"{damaged}.{int(time.time())}"
            os.replace(path(run), damaged)
            _tell(run, "An interrupted change couldn't be recovered automatically "
                       f"({type(e).__name__}: {str(e)[:200]}). Its recovery record is kept in "
                       f"{os.path.relpath(damaged, run)}. Check the paper and its results before going on.")
            return False
        done(run)
        _tell(run, f"{what[:1].upper()}{what[1:]} was interrupted; the paper, its results and the history were put "
                   "back as they were before it.")
        return True
