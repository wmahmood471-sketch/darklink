"""A single-thread deadline scheduler.

Used by :class:`going_dark.lxmf_transport.LxmfTransport` for ACK timeouts so
that a node with many reports in flight uses one timer thread instead of one
``threading.Timer`` thread per send.

* ``schedule(delay, fn)`` returns a handle; ``cancel(handle)`` drops it.
* Callbacks run on the scheduler thread, in deadline order. A callback that
  raises is logged and does not stop the scheduler.
* The worker thread is a daemon, started lazily on first use. :meth:`close`
  stops it and discards anything still scheduled.
"""

from __future__ import annotations

import heapq
import itertools
import logging
import threading
import time
from typing import Callable

log = logging.getLogger(__name__)


class _Entry:
    __slots__ = ("deadline", "seq", "fn", "cancelled")

    def __init__(self, deadline: float, seq: int, fn: Callable[[], None]):
        self.deadline = deadline
        self.seq = seq
        self.fn = fn
        self.cancelled = False

    def __lt__(self, other: "_Entry") -> bool:
        return (self.deadline, self.seq) < (other.deadline, other.seq)


class DeadlineScheduler:
    def __init__(self, *, clock: Callable[[], float] = time.monotonic, name: str = "deadline-scheduler"):
        self._clock = clock
        self._name = name
        self._heap: list[_Entry] = []
        self._seq = itertools.count()
        self._cond = threading.Condition()
        self._thread: threading.Thread | None = None
        self._closed = False

    # ------------------------------------------------------------------ #
    def schedule(self, delay: float, fn: Callable[[], None]) -> _Entry:
        """Run ``fn()`` once, ``delay`` seconds from now (unless cancelled)."""
        with self._cond:
            if self._closed:
                raise RuntimeError("scheduler is closed")
            entry = _Entry(self._clock() + max(0.0, float(delay)), next(self._seq), fn)
            heapq.heappush(self._heap, entry)
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name=self._name, daemon=True)
                self._thread.start()
            self._cond.notify()
            return entry

    def cancel(self, entry: _Entry | None) -> None:
        if entry is None:
            return
        with self._cond:
            if not entry.cancelled:
                entry.cancelled = True
                # Drop cancelled entries from the top so the heap does not grow
                # with ACKed sends; deeper ones are skipped when they surface.
                while self._heap and self._heap[0].cancelled:
                    heapq.heappop(self._heap)
                self._cond.notify()

    def pending(self) -> int:
        """Number of scheduled, not yet run or cancelled, callbacks."""
        with self._cond:
            return sum(1 for e in self._heap if not e.cancelled)

    @property
    def thread_count(self) -> int:
        """Worker threads currently owned by this scheduler (0 or 1)."""
        with self._cond:
            return 1 if self._thread is not None and self._thread.is_alive() else 0

    def close(self) -> None:
        """Stop the worker; pending callbacks are discarded."""
        with self._cond:
            self._closed = True
            self._heap.clear()
            self._cond.notify_all()
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5)

    # ------------------------------------------------------------------ #
    def _run(self) -> None:
        while True:
            with self._cond:
                while True:
                    if self._closed:
                        return
                    while self._heap and self._heap[0].cancelled:
                        heapq.heappop(self._heap)
                    if not self._heap:
                        self._cond.wait()
                        continue
                    wait = self._heap[0].deadline - self._clock()
                    if wait <= 0:
                        entry = heapq.heappop(self._heap)
                        entry.cancelled = True  # cancel() after this point is a no-op
                        break
                    self._cond.wait(wait)
            try:
                entry.fn()
            except Exception:
                log.exception("scheduled callback failed")
