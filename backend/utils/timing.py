"""Tiny timing helpers."""
from __future__ import annotations

import time
from contextlib import contextmanager


@contextmanager
def timed(label: str, sink: list | None = None):
    t0 = time.perf_counter()
    yield
    dt = (time.perf_counter() - t0) * 1000
    if sink is not None:
        sink.append((label, dt))


def now() -> float:
    return time.time()


def monotonic() -> float:
    return time.monotonic()
