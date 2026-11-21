"""Run independent tasks in worker processes within a memory budget, yielding results in order.

Archives are written entry by entry, so results have to come back in the
order their entries appear; the work behind them (lossy changes, codecs)
doesn't depend on other entries and can run in parallel.

Each task carries an estimate of its peak memory. A task starts only when
the estimates of everything started but not yet consumed fit within the
memory that was free at the start (less a margin and a baseline per
worker), and the memory free right now still has room for it. That keeps
many small tasks running side by side while big ones (whole maps, large
textures) run a few at a time, and backs off when other programs need
memory. The margin scales with the machine: a tenth of its memory, and at
least 2 GiB.

When nothing else is running, the next task always starts, however little
memory is free: a short machine gets a build that runs one task at a time
(and leans on the page file if it must), never one that stops.
"""

from __future__ import annotations

import ctypes
import os
import sys
from collections import deque
from concurrent.futures import Future, ProcessPoolExecutor
from typing import Any, Callable, Iterable, Iterator

MIN_MARGIN = 2 << 30  # left free for the rest of the system, at least
MARGIN_SHARE = 0.1  # ...or this share of the machine's memory, if more
WORKER_BASELINE = 150 << 20  # an idle worker: Python, numpy and the codecs


def _memory_status():
    """(free, total) physical memory in bytes, or (None, None) if unknown."""
    if sys.platform == "win32":
        class MemoryStatus(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong),
                        ("total_physical", ctypes.c_ulonglong), ("available_physical", ctypes.c_ulonglong),
                        ("total_page_file", ctypes.c_ulonglong), ("available_page_file", ctypes.c_ulonglong),
                        ("total_virtual", ctypes.c_ulonglong), ("available_virtual", ctypes.c_ulonglong),
                        ("available_extended_virtual", ctypes.c_ulonglong)]
        status = MemoryStatus()
        status.length = ctypes.sizeof(status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return status.available_physical, status.total_physical
        return None, None
    try:
        page = os.sysconf("SC_PAGE_SIZE")
        return os.sysconf("SC_AVPHYS_PAGES") * page, os.sysconf("SC_PHYS_PAGES") * page
    except (ValueError, OSError, AttributeError):
        return None, None


def available_memory() -> int | None:
    """Physical memory free right now, in bytes, or None if unknown."""
    return _memory_status()[0]


def margin() -> int:
    """Memory to leave free for the rest of the system."""
    total = _memory_status()[1]
    return max(MIN_MARGIN, int(MARGIN_SHARE * total)) if total else MIN_MARGIN


Task = tuple[int | None, Callable[..., Any], tuple]  # (memory estimate or None to run here, function, arguments)


class Runner:
    """Runs tasks in order: inline with jobs=1, otherwise in a pool of worker processes.

    initializer(*initargs) runs once in each worker (and here, for inline tasks),
    so large shared state is sent once instead of with every task.
    """

    def __init__(self, jobs: int, initializer: Callable | None = None, initargs: tuple = ()):
        self.jobs = max(1, jobs)
        if initializer:
            initializer(*initargs)
        self._pool = None
        self._budget = 0
        self._margin = margin()
        if self.jobs > 1:
            self._pool = ProcessPoolExecutor(self.jobs, initializer=initializer, initargs=initargs)
            free = available_memory()
            self._budget = (free - self._margin - self.jobs * WORKER_BASELINE) if free is not None else 1 << 62

    def __enter__(self) -> Runner:
        return self

    def __exit__(self, *exc) -> None:
        if self._pool:
            self._pool.shutdown(cancel_futures=True)

    def run(self, tasks: Iterable[Task], reserve: int = 0) -> Iterator[Any]:
        """Each task's result, in the order the tasks came.

        reserve is memory the caller needs meanwhile (say, for the output it assembles), kept out of the budget.
        """
        if not self._pool:
            for _, func, args in tasks:
                yield func(*args)
            return
        pending: deque[tuple[int | None, Future]] = deque()
        reserved, queued = reserve, 0

        def oldest():
            nonlocal reserved, queued
            cost, future = pending.popleft()
            if cost is not None:
                reserved -= cost
                queued -= 1
            return future.result()

        for estimate, func, args in tasks:
            if estimate is None:
                done: Future = Future()
                done.set_result(func(*args))
                pending.append((None, done))
                continue
            # With nothing queued, the task starts whatever memory says, so the build keeps going.
            while queued and not self._fits(estimate, reserved, queued):
                yield oldest()
            pending.append((estimate, self._pool.submit(func, *args)))
            reserved += estimate
            queued += 1
            while pending and pending[0][1].done():  # hand back whatever is ready, in order
                yield oldest()
        while pending:
            yield oldest()

    def _fits(self, estimate: int, reserved: int, queued: int) -> bool:
        if queued >= 16 * self.jobs:  # finished results wait here until the ones before them are done
            return False
        if reserved + estimate > self._budget:
            return False
        free = available_memory()
        return free is None or free - self._margin >= estimate
