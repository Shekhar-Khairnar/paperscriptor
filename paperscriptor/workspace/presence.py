"""Who has a project open, and whether it changed: each open editor asks every few seconds (a "pulse").

The answer is small: a stamp that changes whenever any file or the chat changes (the editor then reloads the
project), the content hash of the file the editor shows (it reloads or merges that file), and the other people
in the project with the file each one has open. Nothing here is saved; a restart forgets who was there."""

import hashlib
import os
import threading
import time

from .merge import text_hash
from .project import BUILD_EXT, _abs, _read, _state_path, safe_rel

GONE_AFTER = 15          # seconds without a pulse before someone is no longer shown
_lock = threading.Lock()
_rooms: dict[str, dict[str, dict]] = {}       # project id -> {client id: person}
_saved_by: dict[tuple, tuple] = {}            # (project id, path) -> (name, content hash) of the last save


def stamp(run: str) -> str:
    """Changes when a file is added, removed or written, or the chat or versions change."""
    h = hashlib.sha1()
    for root, dirs, files in os.walk(os.path.join(run, "paper")):
        dirs.sort()
        for name in sorted(files):
            if name.endswith(BUILD_EXT):
                continue
            try:
                st = os.stat(os.path.join(root, name))
            except OSError:
                continue
            h.update(f"{os.path.relpath(os.path.join(root, name), run)}|{st.st_mtime_ns}|{st.st_size}\n".encode())
    for extra in (_state_path(run), os.path.join(run, "workspace", "comments.json")):
        try:
            st = os.stat(extra)
            h.update(f"{extra}|{st.st_mtime_ns}|{st.st_size}\n".encode())
        except OSError:
            pass
    return h.hexdigest()[:16]


def saved(run: str, rel: str, name: str, content_hash: str):
    """Remember who saved a file, to say who changed it (only while it still has that content)."""
    if name:
        with _lock:
            _saved_by[(os.path.basename(run), rel)] = (name, content_hash)


def pulse(run: str, client: str, name: str, file: str = "", editing: bool = False) -> dict:
    pid, now = os.path.basename(run), time.time()
    client, name = (client or "")[:64], (name or "").strip()[:40]
    with _lock:
        room = _rooms.setdefault(pid, {})
        if client:
            room[client] = {"name": name or "Someone", "file": file, "editing": bool(editing), "seen": now}
        for k in [k for k, p in room.items() if now - p["seen"] > GONE_AFTER]:
            del room[k]
        people = [{"name": p["name"], "file": p["file"], "editing": p["editing"]} for k, p in room.items() if k != client]
    out = {"stamp": stamp(run), "people": people, "file": None}
    if file:
        try:
            path = _abs(run, safe_rel(file))
        except Exception:
            path = None
        if path and os.path.isfile(path):
            h = text_hash(_read(path))
            who, who_hash = _saved_by.get((pid, file), ("", ""))
            out["file"] = {"path": file, "hash": h, "by": who if who_hash == h else ""}
    return out
