from __future__ import annotations

from datetime import datetime, timezone
from threading import Lock
from time import monotonic


class TaskInterrupted(Exception):
    """The task stopped before dispatching the next operation."""


class TaskControl:
    def __init__(self, timeout_seconds: int):
        self.timeout_seconds = timeout_seconds
        self._deadline = monotonic() + timeout_seconds
        self._state = Lock()
        self._reason: str | None = None
        self._sealed = False
        self._steps: dict | None = None

    def _check_deadline(self, now: float) -> None:
        if not self._sealed and self._reason is None and now >= self._deadline:
            self._reason = "timed_out"

    def reason(self) -> str | None:
        with self._state:
            self._check_deadline(monotonic())
            return self._reason

    def is_set(self) -> bool:
        return self.reason() is not None

    def cancel(self) -> str | None:
        with self._state:
            self._check_deadline(monotonic())
            if not self._sealed and self._reason is None:
                self._reason = "cancelled"
            return self._reason

    def seal(self) -> str | None:
        with self._state:
            self._check_deadline(monotonic())
            self._sealed = True
            return self._reason

    def remaining(self) -> float:
        with self._state:
            now = monotonic()
            self._check_deadline(now)
            if self._reason:
                raise TaskInterrupted(self._reason)
            return self._deadline - now

    def step_progress(self, finished: int, total: int) -> None:
        with self._state:
            self._steps = {"finished": finished, "total": total}

    def snapshot(self) -> dict:
        with self._state:
            self._check_deadline(monotonic())
            return {
                "heartbeat_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "stop_reason": self._reason,
                "can_cancel": not self._sealed and self._reason is None,
                "step_progress": self._steps,
            }
