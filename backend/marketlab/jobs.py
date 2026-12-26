"""Long work (downloads, scans, optimisations) in background threads, with progress and cancellation."""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from .errors import Cancelled, MarketLabError, NotFound

log = logging.getLogger("marketlab.jobs")


class Job:
    def __init__(self, kind: str, title: str):
        self.id = uuid.uuid4().hex[:12]
        self.kind, self.title = kind, title
        self.state = "queued"  # queued, running, done, failed, cancelled
        self.progress = 0.0
        self.message = ""
        self.detail: dict = {}
        self.result: Any = None
        self.error: str | None = None
        self.created_at = time.time()
        self.finished_at: float | None = None
        self._cancel = threading.Event()

    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def check(self) -> None:
        if self._cancel.is_set():
            raise Cancelled("Cancelled.")

    def update(self, progress: float | None = None, message: str | None = None, **detail) -> None:
        if progress is not None:
            self.progress = min(1.0, max(0.0, progress))
        if message is not None:
            self.message = message
        self.detail.update(detail)

    def dict(self, with_result: bool = False) -> dict:
        keys = ("id", "kind", "title", "state", "progress", "message", "detail", "error", "created_at", "finished_at")
        return {k: getattr(self, k) for k in keys} | ({"result": self.result} if with_result else {})


class JobManager:
    def __init__(self, workers: int = 3):
        self._pool = ThreadPoolExecutor(workers, thread_name_prefix="job")
        self._jobs: dict[str, Job] = {}

    def start(self, kind: str, title: str, fn: Callable[[Job], Any]) -> Job:
        job = Job(kind, title)
        self._jobs[job.id] = job
        done = sorted((j for j in self._jobs.values() if j.finished_at), key=lambda j: j.finished_at)
        for old in done[:-60]:
            self._jobs.pop(old.id, None)
        self._pool.submit(self._run, job, fn)
        return job

    def _run(self, job: Job, fn: Callable[[Job], Any]) -> None:
        try:
            job.check()
            job.state = "running"
            job.result = fn(job)
            job.progress, job.state = 1.0, "done"
        except Cancelled as e:
            job.state, job.error = "cancelled", e.message
            job.detail.update(e.details)
        except MarketLabError as e:
            job.state, job.error = "failed", e.message
        except Exception as e:  # noqa: BLE001
            log.exception("job %s (%s) crashed", job.id, job.kind)
            job.state, job.error = "failed", f"Unexpected error: {type(e).__name__}: {e}"
        finally:
            job.finished_at = time.time()

    def get(self, id: str) -> Job:
        if id not in self._jobs:
            raise NotFound("That job is no longer known.")
        return self._jobs[id]

    def list(self, kind: str | None = None) -> list[dict]:
        jobs = sorted(self._jobs.values(), key=lambda j: -j.created_at)
        return [j.dict() for j in jobs if kind is None or j.kind == kind]

    def cancel(self, id: str) -> dict:
        job = self.get(id)
        job._cancel.set()
        if job.state == "queued":
            job.state = "cancelled"
        return job.dict()

    def shutdown(self) -> None:
        for j in self._jobs.values():
            j._cancel.set()
        self._pool.shutdown(wait=False, cancel_futures=True)
