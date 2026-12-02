"""The process-wide PDFium lock.

PDFium's native library is not safe for concurrent calls from several threads, so every PDFium call in the process
(chat attachment rendering, drawing-recognition intake and vector extraction) runs while holding this one lock. It
is not re-entrant: taking it again on the thread that holds it raises instead of deadlocking every PDFium user.
Native handles are closed before the lock is released, never left to a garbage-collector finalizer that could run on
another thread.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager

PDFIUM_LOCK = threading.Lock()
_owner: int | None = None  # thread holding the lock through pdfium_locked()


@contextmanager
def pdfium_locked(check: Callable[[], None] | None = None, *, poll_s: float = 0.2) -> Iterator[None]:
    """Hold the PDFium lock; while waiting, ``check()`` runs every ``poll_s`` seconds (it raises to cancel the wait)."""
    global _owner
    me = threading.get_ident()
    if _owner == me:
        raise RuntimeError("the PDFium lock is not re-entrant: a locked block called another locking PDFium function")
    while not PDFIUM_LOCK.acquire(timeout=poll_s):
        if check is not None:
            check()
    _owner = me
    try:
        yield
    finally:
        _owner = None
        PDFIUM_LOCK.release()
