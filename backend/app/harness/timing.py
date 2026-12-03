"""Per-job stage timing using a monotonic clock, without storing document content."""

from __future__ import annotations

from collections.abc import Callable
from time import perf_counter


class StageTimings:
    def __init__(self, clock: Callable[[], float] = perf_counter) -> None:
        self._clock = clock
        self._stage: str | None = None
        self._started = 0.0
        self._seconds: dict[str, float] = {}

    def start(self, stage: str) -> None:
        now = self._clock()
        self._finish_at(now)
        self._stage, self._started = stage, now

    def finish(self) -> dict[str, float]:
        self._finish_at(self._clock())
        return {stage: round(seconds, 3) for stage, seconds in self._seconds.items()}

    def _finish_at(self, now: float) -> None:
        if self._stage is not None:
            self._seconds[self._stage] = self._seconds.get(self._stage, 0.0) + max(0.0, now - self._started)
            self._stage = None
