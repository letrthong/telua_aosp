"""Timing logs for locating slow steps in VectorDB queries."""

import logging
import time
from contextlib import contextmanager
from typing import Iterator

_log = logging.getLogger("telua.ai.timing")

SLOW_STEP_SECONDS = 0.5


@contextmanager
def timed(step: str, slow_s: float = SLOW_STEP_SECONDS) -> Iterator[None]:
    """Log the duration of a step: WARNING if slow, otherwise DEBUG.

    The duration is logged even when the step raises.
    Do not put query text or other user data in ``step``.
    """
    start = time.perf_counter()
    try:
        yield
    finally:
        log_elapsed(step, start, slow_s)


def log_elapsed(step: str, start: float, slow_s: float = SLOW_STEP_SECONDS) -> None:
    """Log the time since ``start``, a ``time.perf_counter()`` value.

    Use directly when a step starts and ends in different threads.
    """
    elapsed = time.perf_counter() - start
    level = logging.WARNING if elapsed >= slow_s else logging.DEBUG
    _log.log(level, "%s took %.3fs", step, elapsed)
