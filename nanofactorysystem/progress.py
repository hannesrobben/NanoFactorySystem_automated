##########################################################################
# Copyright (c) 2026 Hannes Robben                                       #
# <hannes.robben@phoenixd.uni-hannover.de>                               #
# This program is free software under the terms of the MIT license.      #
##########################################################################
"""Progress and cancel for long core calls (T187).

Long calls (slicing, program build, program optimiser, overview stitching,
experiment unpacker) accept two optional keyword arguments:

``progress(fraction, message)``
    Called in the calling thread with ``fraction`` in [0, 1] (non-decreasing)
    and a short text. It must return at once; a GUI re-emits it as a signal.
    An exception in the callback is logged and ignored, except
    :class:`OperationCancelled`, which cancels the call.
``cancel``
    A :class:`CancelToken`, a ``threading.Event`` or a callable returning True
    when the call shall stop. It is checked between steps; a cancelled call
    raises :class:`OperationCancelled` and leaves no partial output files.

Without both arguments the calls behave exactly as before.

Examples
--------
>>> token = CancelToken()
>>> seen = []
>>> p = Progress(lambda f, m: seen.append(round(f, 2)), token)
>>> p.report(0.5, "half")
>>> seen
[0.5]
>>> token.cancel()
>>> p.check()
Traceback (most recent call last):
...
nanofactorysystem.progress.OperationCancelled: cancelled
"""
from __future__ import annotations

import logging
import threading
from typing import Any, Callable, Iterable, Iterator, Optional, TypeVar

__all__ = ["CancelToken", "OperationCancelled", "Progress", "ProgressCallback"]

log = logging.getLogger(__name__)

#: Signature of a progress callback.
ProgressCallback = Callable[[float, str], None]

T = TypeVar("T")


class OperationCancelled(Exception):
    """ A long call was cancelled through its cancel token; no partial output files are left. """


class CancelToken:
    """ Thread-safe cancel flag (set from the GUI thread, checked in the worker). """

    def __init__(self):
        self._event = threading.Event()

    def cancel(self) -> None:
        """ Request the call to stop at its next check. """
        self._event.set()

    @property
    def cancelled(self) -> bool:
        """ True once :meth:`cancel` was called. """
        return self._event.is_set()

    def raise_if_cancelled(self, message: str = "cancelled") -> None:
        """ Raise :class:`OperationCancelled` if cancelled. """
        if self.cancelled:
            raise OperationCancelled(message)


def _is_cancelled(cancel: Any) -> bool:
    if cancel is None:
        return False
    if isinstance(cancel, CancelToken):
        return cancel.cancelled
    if hasattr(cancel, "is_set"):
        return bool(cancel.is_set())
    if callable(cancel):
        return bool(cancel())
    raise TypeError(f"cancel must be a CancelToken, a threading.Event or a callable, not {type(cancel).__name__}")


class Progress:
    """ Reports progress of one call (or a sub-range of it) and checks the cancel token.

    Parameters
    ----------
    callback : callable, optional
        ``callback(fraction, message)``.
    cancel : CancelToken, threading.Event or callable, optional
    start, end : float
        Sub-range of the overall progress this object reports into.
    """

    def __init__(self, callback: Optional[ProgressCallback] = None, cancel: Any = None, *, start: float = 0.0,
                 end: float = 1.0):
        _is_cancelled(cancel)  # type check at once
        self.callback = callback
        self.cancel = cancel
        self.start = float(start)
        self.end = float(end)

    @property
    def active(self) -> bool:
        """ False when there is neither a callback nor a cancel token (nothing to do). """
        return self.callback is not None or self.cancel is not None

    def check(self) -> None:
        """ Raise :class:`OperationCancelled` if the call was cancelled. """
        if _is_cancelled(self.cancel):
            raise OperationCancelled("cancelled")

    def report(self, fraction: float, message: str = "", *, check: bool = True) -> None:
        """ Check the cancel token (unless ``check`` is False), then report ``fraction`` (0 … 1 of this sub-range). """

        if check:
            self.check()
        if self.callback is None:
            return
        fraction = min(max(float(fraction), 0.0), 1.0)
        try:
            self.callback(self.start + fraction * (self.end - self.start), message)
        except OperationCancelled:
            raise
        except Exception:  # a broken callback never stops the work
            log.exception("Progress callback failed (ignored)")

    def sub(self, start: float, end: float) -> "Progress":
        """ A Progress for the part ``start`` … ``end`` (fractions of this one). """

        span = self.end - self.start
        return Progress(self.callback, self.cancel, start=self.start + start * span, end=self.start + end * span)

    def items(self, iterable: Iterable[T], total: int, message: str = "", *, every: int = 1) -> Iterator[T]:
        """ Yield the items; report ``i / total`` before every ``every``-th item and 1 at the end. """

        total = max(int(total), 1)
        every = max(int(every), 1)
        for index, item in enumerate(iterable):
            if index % every == 0:
                self.report(index / total, message)
            yield item
        self.report(1.0, message)
