"""Long checks as background jobs, so a big paper doesn't hold a web request open.

One job per project: starting a check cancels the one still running for the same project. A cancelled job saves
nothing. A job whose paper changed while it ran keeps its result for the page, but doesn't save it as the latest
report (it describes text that no longer exists). Finished jobs are kept for a while, then pruned.
"""

from __future__ import annotations

import threading
import time
import uuid
from typing import Any, Callable

from . import report as vreport

# papers longer than this (characters in the files the main file includes) are checked in the background
BACKGROUND_CHARS = 300_000
KEEP_SECONDS = 600     # finished jobs stay readable this long
KEEP_FINISHED = 20     # and at most this many


class ScanCancelled(Exception):
    pass


class ScanJob:
    def __init__(self, run: str, expected_revision: str = ""):
        self.id = uuid.uuid4().hex[:12]
        self.run = run
        self.expected_revision = expected_revision
        self.status = "running"      # running | done | error | cancelled
        self.phase = "starting"
        self.cancel_requested = False
        self.reason = ""             # why it was cancelled: "stopped" or "superseded"
        self.started = time.time()
        self.finished: float | None = None
        self.result: dict | None = None
        self.saved = False
        self.superseded = False      # the paper changed while the check ran
        self.error = ""

    def view(self) -> dict[str, Any]:
        return {"id": self.id, "status": self.status, "phase": self.phase, "reason": self.reason,
                "started": self.started, "finished": self.finished, "saved": self.saved,
                "superseded": self.superseded, "error": self.error,
                "seconds": round((self.finished or time.time()) - self.started, 1)}


_jobs: dict[str, ScanJob] = {}
_lock = threading.Lock()


def _prune() -> None:
    now = time.time()
    finished = sorted((j for j in _jobs.values() if j.finished), key=lambda j: j.finished or 0)
    old = [j for j in finished if now - (j.finished or now) > KEEP_SECONDS]
    old += finished[:max(0, len(finished) - KEEP_FINISHED)]
    for j in old:
        _jobs.pop(j.id, None)


def _cancel(job: ScanJob, reason: str) -> None:
    if job.status == "running" and not job.cancel_requested:
        job.cancel_requested = True
        job.reason = reason


def start(run: str, expected_revision: str = "", work: Callable[..., dict] | None = None) -> ScanJob:
    """Start a check of the project in a thread. work(run, cancelled=, save=, progress=) defaults to verify_project
    (tests pass a slow stand-in)."""
    job = ScanJob(run, expected_revision)
    with _lock:
        _prune()
        for other in _jobs.values():
            if other.run == run:
                _cancel(other, "superseded")
        _jobs[job.id] = job
    threading.Thread(target=_work, args=(job, work or vreport.verify_project), daemon=True).start()
    return job


def get(job_id: str) -> ScanJob | None:
    with _lock:
        return _jobs.get(job_id)


def cancel(job_id: str) -> ScanJob | None:
    with _lock:
        job = _jobs.get(job_id)
        if job:
            _cancel(job, "stopped")
        return job


def cancel_run(run: str) -> None:
    """Cancel the background check of a project (a check run in the request supersedes it)."""
    with _lock:
        for job in _jobs.values():
            if job.run == run:
                _cancel(job, "superseded")


def _work(job: ScanJob, work: Callable[..., dict]) -> None:
    def progress(phase: str) -> None:
        if job.cancel_requested:
            raise ScanCancelled()
        job.phase = phase

    try:
        rep = work(job.run, cancelled=lambda: job.cancel_requested, save=False, progress=progress)
        if job.cancel_requested:          # stopped during the last phase: the report may be partial
            raise ScanCancelled()
        job.phase = "saving"
        job.superseded = vreport.current_revision(job.run, rep.get("main"))[0] != rep["revision"]
        if not job.superseded:
            with _lock:                   # a newer job started meanwhile: its report wins
                newer = any(j.run == job.run and j.started > job.started for j in _jobs.values())
            if not newer and not job.cancel_requested:
                vreport.save_report(job.run, rep)
                job.saved = True
        job.result = rep
        job.status = "cancelled" if job.cancel_requested and not job.saved else "done"
    except ScanCancelled:
        job.status = "cancelled"
    except Exception as e:  # shown to the page; the thread must not die silently
        job.status = "error"
        job.error = str(e) or type(e).__name__
    finally:
        job.phase = job.status
        job.finished = time.time()
