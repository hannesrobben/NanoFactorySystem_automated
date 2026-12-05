"""Workers of the system GUI (T195): the run host between the GUI thread and the print runner.

:class:`RunHost` starts an :class:`~nanofactorysystem.runner.ExperimentRunner` in its worker thread
(decision S-G9: a thread in the GUI process for version 0), forwards its ``RunEvent``s to the GUI
thread through ``nfqt.events.QtEventBridge`` and answers the run's questions: the worker posts the
question to the GUI thread and waits there for the answer, the GUI thread never waits for the worker
(GUI_READINESS rule 3). Questions have no timeout (S-G5); the run waits at its checkpoint.

Commands go only through ``RunControl`` (``pause``, ``resume``, ``abort``, ``stop_now``).
"""

from __future__ import annotations

import threading
from typing import Any, Callable, Optional

from PySide6.QtCore import QObject, Signal

from nfqt.events import QtEventBridge

from ..run_control import EventBus, RunControl

__all__ = ["RunHost"]


class RunHost(QObject):
    """Own one run at a time.

    Signals
    -------
    event(object)
        Every ``RunEvent`` (in the GUI thread).
    question(str, object)
        A question of the run and a callable ``answer(bool)``; the GUI shows a modal dialog and calls
        ``answer`` (in any thread).
    finished(str)
        The end reason (``finished``, ``aborted``, ``stopped``, ``failed``).
    """

    event = Signal(object)
    question = Signal(str, object)
    finished = Signal(str)

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self.runner: Any = None
        self.control: Optional[RunControl] = None
        self.events: Optional[EventBus] = None
        self.closing = False  # set while the GUI shuts down: questions are answered "no" at once
        self.bridge = QtEventBridge(self)
        self.bridge.event.connect(self._on_event)

    @property
    def running(self) -> bool:
        """A run is active."""
        return self.runner is not None and self.runner.running

    def start(self, spec: Any, **kwargs: Any) -> Any:
        """Start ``ExperimentRunner(spec, **kwargs)`` (``user``, ``resin_edges``, ``backend`` …)."""
        from ..runner import ExperimentRunner

        if self.running:
            raise RuntimeError("a run is already active")
        self.closing = False
        self.events = EventBus()
        self.control = RunControl(self.events)
        self.bridge.attach(self.events)
        self.runner = ExperimentRunner(spec, events=self.events, control=self.control,
                                       confirm=self._confirm_from_worker, **kwargs)
        self.runner.start()
        return self.runner

    def start_restart(self, folder: Any, **kwargs: Any) -> Any:
        """Continue an aborted experiment (``restart_experiment()``) in the worker thread."""
        from ..runner import ExperimentRunner

        if self.running:
            raise RuntimeError("a run is already active")
        self.events = EventBus()
        self.control = RunControl(self.events)
        self.bridge.attach(self.events)
        self.runner = ExperimentRunner(None, events=self.events, control=self.control,
                                       confirm=self._confirm_from_worker, restart_folder=folder, **kwargs)
        self.runner.start()
        return self.runner

    def _confirm_from_worker(self, question: str) -> bool:
        """Called in the worker: ask the GUI and wait for its answer (no timeout, S-G5)."""
        if self.closing:  # the GUI thread may be waiting for the run: never wait for it here
            return False
        answered = threading.Event()
        result = {"value": False}

        def answer(value: bool) -> None:
            result["value"] = bool(value)
            answered.set()

        self.question.emit(question, answer)
        answered.wait()
        return result["value"]

    def _on_event(self, event: Any) -> None:
        self.event.emit(event)
        if event.kind == "run_finished":
            self.bridge.detach(self.events)
            self.finished.emit(str(event.data.get("reason")))

    # -- commands ----------------------------------------------------------------------------
    def pause(self, requested_by: str = "") -> None:
        """Pause at the next checkpoint."""
        if self.control is not None:
            self.control.pause(requested_by)

    def resume(self) -> None:
        """Continue."""
        if self.control is not None:
            self.control.resume()

    def abort(self, after: str = "layer") -> None:
        """End after the current layer or structure."""
        if self.control is not None:
            self.control.abort(after)

    def stop_now(self) -> None:
        """Software stop of the running part (not an emergency stop)."""
        if self.control is not None:
            self.control.stop_now()

    def wait(self, timeout: float | None = None) -> Any:
        """Wait for the run (tests, closing the window)."""
        return None if self.runner is None else self.runner.result(timeout)
