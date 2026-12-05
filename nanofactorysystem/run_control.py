""" Run control and progress events of a print (T97, design ``docs/design/GUI_READINESS.md`` §3–§6).

- :class:`RunEvent` — a plain, JSON-serialisable progress event (decision P1).
- :class:`EventBus` — subscribers are called in the worker thread and must return at once; a failing
  subscriber is logged and unsubscribed, it never stops the print. Without subscribers it does nothing.
- :class:`RunControl` — thread-safe commands from another thread (a GUI): ``pause()``, ``resume()``,
  ``abort(after="layer" | "structure")`` and ``stop_now()``. They act only at **checkpoints** of the
  worker (before each step, structure and layer, after each capture), never while a layer program runs
  or a capture is taken — except ``stop_now()``, which stops the running part through the same path as
  Ctrl+C (a software stop, not a safety function; the hardware emergency stop stays the safety device).
- :class:`RunAborted` / :class:`RunStopped` are ``KeyboardInterrupt`` subclasses, so an abort ends the
  run exactly like Ctrl+C today (session ``end_reason = "aborted"``, status ``aborted``, continue with
  ``restart_experiment()``).

The worker thread registers its control with :func:`bind`; the wait loops of the controller tasks call
:func:`check_stop` (a no-op in scripts, which never bind a control), so scripts and dry runs are unchanged.
"""

from __future__ import annotations

import dataclasses
import datetime as _dt
import logging
import threading
import time
from collections.abc import Callable
from typing import Any, Optional

__all__ = ["SCHEMA_VERSION", "RunEvent", "EventBus", "RunControl", "RunAborted", "RunStopped", "bind",
           "unbind", "current", "check_stop", "EventLogHandler"]

SCHEMA_VERSION = "1.0"

log = logging.getLogger(__name__)


def _utc() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class RunAborted(KeyboardInterrupt):
    """ The run was aborted at a checkpoint (``abort(after=...)``); handled like Ctrl+C. """


class RunStopped(RunAborted):
    """ ``stop_now()``: the running part was stopped; the layer counts as stopped, never reprinted automatically. """


@dataclasses.dataclass(frozen=True)
class RunEvent:
    """ One progress event (GUI_READINESS §4).

    Attributes
    ----------
    kind : str
        ``run_started``, ``run_finished``, ``step_started``, ``step_finished``, ``structure_started``,
        ``structure_finished``, ``layer_started``, ``layer_finished``, ``capture_started``,
        ``capture_finished``, ``paused``, ``resumed``, ``abort_requested``, ``confirm_requested``,
        ``warning``, ``error``, …
    """

    kind: str
    time_utc: str = dataclasses.field(default_factory=_utc)
    run_id: str = ""
    experiment_uuid: str = ""
    structure: Optional[str] = None
    layer_id: Optional[int] = None
    capture_id: Optional[str] = None
    done: Optional[int] = None
    total: Optional[int] = None
    message: str = ""
    data: dict = dataclasses.field(default_factory=dict)
    schema_version: str = SCHEMA_VERSION

    def to_json(self) -> dict:
        """ Plain dict (P1: the runner can move to its own process without changing the GUI side). """
        return dataclasses.asdict(self)


class EventBus:
    """ Publish :class:`RunEvent` objects to subscribers (called in the publishing thread). """

    def __init__(self):
        self._subscribers: list[Callable[[RunEvent], None]] = []
        self._lock = threading.Lock()
        self.run_id = ""
        self.experiment_uuid = ""

    def subscribe(self, callback: Callable[[RunEvent], None]) -> Callable[[], None]:
        """ Add a subscriber; returns a function that removes it again. """
        with self._lock:
            self._subscribers.append(callback)
        return lambda: self.unsubscribe(callback)

    def unsubscribe(self, callback: Callable[[RunEvent], None]) -> None:
        """ Remove a subscriber (unknown ones are ignored). """
        with self._lock:
            if callback in self._subscribers:
                self._subscribers.remove(callback)

    @property
    def active(self) -> bool:
        """ True when someone listens. """
        return bool(self._subscribers)

    def emit(self, kind: str, **fields: Any) -> Optional[RunEvent]:
        """ Build and publish an event; does nothing without subscribers. """
        if not self._subscribers:
            return None
        fields.setdefault("run_id", self.run_id)
        fields.setdefault("experiment_uuid", self.experiment_uuid)
        event = RunEvent(kind, **fields)
        with self._lock:
            subscribers = list(self._subscribers)
        for callback in subscribers:
            try:
                callback(event)
            except Exception:  # noqa: BLE001 - a broken subscriber never stops the print
                log.exception("Event subscriber failed and was unsubscribed")
                self.unsubscribe(callback)
        return event


class RunControl:
    """ Thread-safe pause / resume / abort / stop of a run, acting at checkpoints.

    Parameters
    ----------
    events : EventBus, optional
        Receives ``paused``, ``resumed`` and ``abort_requested``.
    max_pause_s : float, optional
        A pause longer than this logs a warning once (P3).
    """

    def __init__(self, events: Optional[EventBus] = None, *, max_pause_s: Optional[float] = None):
        self.events = events
        self.max_pause_s = max_pause_s
        self._condition = threading.Condition()
        self._paused = False
        self._abort_after: Optional[str] = None
        self._stop = threading.Event()
        self.pauses: list[dict] = []  # {"start", "end", "where", "structure", "layer_id", "requested_by"}

    # -- commands (any thread) ---------------------------------------------------------------
    def pause(self, requested_by: str = "") -> None:
        """ Pause at the next checkpoint. """
        with self._condition:
            self._paused = True
            self._requested_by = requested_by

    def resume(self) -> None:
        """ Continue after a pause. """
        with self._condition:
            self._paused = False
            self._condition.notify_all()

    def abort(self, after: str = "layer") -> None:
        """ End the run at the next layer or structure checkpoint (like Ctrl+C). """
        if after not in ("layer", "structure"):
            raise ValueError("after must be 'layer' or 'structure'")
        with self._condition:
            self._abort_after = after
            self._paused = False
            self._condition.notify_all()
        if self.events is not None:
            self.events.emit("abort_requested", data={"mode": after})

    def stop_now(self) -> None:
        """ Stop the running layer program at once (software stop, not an emergency stop, P2). """
        self._stop.set()
        self.abort("layer")

    # -- state -------------------------------------------------------------------------------
    @property
    def paused(self) -> bool:
        """ A pause is requested or active. """
        return self._paused

    @property
    def abort_requested(self) -> Optional[str]:
        """ ``"layer"``, ``"structure"`` or None. """
        return self._abort_after

    @property
    def stop_requested(self) -> bool:
        """ ``stop_now()`` was called. """
        return self._stop.is_set()

    # -- worker side ---------------------------------------------------------------------------
    def checkpoint(self, where: str, *, structure: Optional[str] = None, layer_id: Optional[int] = None,
                   while_paused: Optional[Callable[[], None]] = None, poll_s: float = 0.5) -> None:
        """ Called by the worker at a checkpoint (``step``, ``structure``, ``layer``, ``capture``).

        Raises :class:`RunAborted` when an abort applies here; waits while paused (calling
        ``while_paused`` every ``poll_s``, e.g. to store asynchronous DHM results).
        """
        self._raise_if_aborted(where)
        if not self._paused:
            return
        start = time.monotonic()
        record = {"start": _utc(), "where": where, "structure": structure, "layer_id": layer_id,
                  "requested_by": getattr(self, "_requested_by", "")}
        if self.events is not None:
            self.events.emit("paused", structure=structure, layer_id=layer_id,
                             data={"where": where, "requested_by": record["requested_by"]})
        warned = False
        with self._condition:
            while self._paused and self._abort_after is None:
                self._condition.wait(poll_s)
                if while_paused is not None:
                    self._condition.release()
                    try:
                        while_paused()
                    finally:
                        self._condition.acquire()
                if (not warned and self.max_pause_s is not None
                        and time.monotonic() - start > self.max_pause_s):
                    log.warning(f"Run paused for more than {self.max_pause_s:.0f} s at {where}")
                    warned = True
        record["end"] = _utc()
        record["duration_s"] = round(time.monotonic() - start, 3)
        self.pauses.append(record)
        if self.events is not None:
            self.events.emit("resumed", structure=structure, layer_id=layer_id,
                             data={"paused_s": record["duration_s"]})
        self._raise_if_aborted(where)

    def _raise_if_aborted(self, where: str) -> None:
        after = self._abort_after
        if after is None:
            return
        if self._stop.is_set():
            raise RunStopped("stopped by user")
        if after == "layer" and where in ("layer", "structure", "step", "capture"):
            raise RunAborted(f"aborted by user after the {where}")
        if after == "structure" and where in ("structure", "step"):
            raise RunAborted("aborted by user after the structure")

    @property
    def paused_total_s(self) -> float:
        """ Sum of all pause durations. """
        return float(sum(p.get("duration_s", 0.0) for p in self.pauses))


# ---------------------------------------------------------------------------------- binding
_local = threading.local()


def bind(control: RunControl) -> None:
    """ Register the run control of the current (worker) thread. """
    _local.control = control


def unbind() -> None:
    """ Remove the control of the current thread. """
    _local.control = None


def current() -> Optional[RunControl]:
    """ The control bound to this thread, if any. """
    return getattr(_local, "control", None)


def check_stop() -> None:
    """ Raise :class:`RunStopped` if ``stop_now()`` was requested for this thread (no-op otherwise). """
    control = getattr(_local, "control", None)
    if control is not None and control.stop_requested:
        raise RunStopped("stopped by user")


class EventLogHandler(logging.Handler):
    """ Publish WARNING and ERROR records of the run as ``warning`` / ``error`` events. """

    def __init__(self, events: EventBus, level: int = logging.WARNING):
        super().__init__(level)
        self.events = events

    def emit(self, record: logging.LogRecord) -> None:  # noqa: D401 - logging API
        """ Publish the record. """
        try:
            self.events.emit("error" if record.levelno >= logging.ERROR else "warning",
                             message=record.getMessage(),
                             data={"logger": record.name,
                                   "exception": None if record.exc_info is None
                                   else repr(record.exc_info[1])})
        except Exception:  # noqa: BLE001 - logging must never raise
            self.handleError(record)
