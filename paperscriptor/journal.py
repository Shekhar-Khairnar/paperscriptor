"""A recovery journal for changes that write several things at once: paper files, the active results, the
version history and a refresh's status. Used by results refreshes (apply, undo) and by restoring a version.

The rule is simple: until done() removes the journal, the change hasn't happened. begin() saves everything the
change may write, as it was (a file that didn't exist is saved as None). If the process stops before done(), even
right after its last write, recover() puts every one of those back, makes the saved results active again and
removes version files the history doesn't list, so the files, results, history and status agree. Recovering twice
gives the same state, and an interrupted recovery can run again.

begin() and done() are called while holding the project's lock, and recover() takes it, so a journal another
thread or process is still working on is never mistaken for an interrupted one. A journal that can't be read or
applied is kept (renamed .damaged) and the author is told; nothing is guessed.
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any

from . import locking

NAME = os.path.join("workspace", "journal.json")
STATE = "workspace/state.json"


def path(run: str) -> str:
    return os.path.join(run, NAME)


def pending(run: str) -> bool:
    return os.path.exists(path(run))


def _full(run: str, rel: str) -> str:
    rel = rel.replace("\\", "/")
    if rel.startswith("/") or ".." in rel.split("/") or ":" in rel:
        raise ValueError(f"bad journal path {rel!r}")
    return os.path.join(run, *rel.split("/"))


def _read(full: str) -> str | None:
    if not os.path.exists(full):
        return None
    with open(full, encoding="utf-8", newline="") as f:
        return f.read()


def _put(full: str, text: str | None) -> None:
    if text is None:
        if os.path.exists(full):
            os.remove(full)
        return
    os.makedirs(os.path.dirname(full), exist_ok=True)
    tmp = full + ".journal-tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, full)


def _max_version(state_text: str | None) -> int:
    try:
        return max([int(v["n"]) for v in json.loads(state_text or "{}").get("versions") or []] or [0])
    except (ValueError, TypeError, KeyError):
        return 0


def begin(run: str, what: str, files: list[str], results: dict[str, str] | None = None) -> None:
    """Save what a change may overwrite. files: paths relative to the project folder ("paper/main.tex",
    "evidence/refresh/r_x.json"); the version history (workspace/state.json) is always saved. results: {source id:
    snapshot id} to make active again on recovery."""
    rels = sorted(set(files) | {STATE})
    saved = {rel: _read(_full(run, rel)) for rel in rels}
    data = {"what": what, "time": time.time(), "files": saved, "results": results or {},
            "max_version": _max_version(saved[STATE])}
    _put(path(run), json.dumps(data))


def done(run: str) -> None:
    """The change is complete: the commit point."""
    try:
        os.remove(path(run))
    except FileNotFoundError:
        pass


def _rollback(run: str, data: dict[str, Any]) -> None:
    for rel, text in data["files"].items():
        _put(_full(run, rel), text)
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
