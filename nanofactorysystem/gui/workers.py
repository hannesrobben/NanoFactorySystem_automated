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


class SystemWorker(QObject):
    """Owner of the devices while no run is active (T197; design §4.3, decision S-G4).

    One worker thread creates the ``System`` and executes every device command; the command queue
    has length 1 (a second command while one runs is refused — Albameasure ``stage.py`` pattern).
    LASER OFF is never refused: it is executed right after the running command.

    Signals
    -------
    done(str, object)
        Description and result of a finished command.
    failed(str, str)
        Description and message (traceback in the log).
    busy(bool)
    """

    done = Signal(str, object)
    failed = Signal(str, str)
    busy = Signal(bool)

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self.system: Any = None
        self._command: Optional[tuple[str, Callable]] = None
        self._priority: Optional[tuple[str, Callable]] = None
        self._condition = threading.Condition()
        self._running = False
        self._stop = False
        self._thread = threading.Thread(target=self._loop, name="nanofactory-system-worker",
                                        daemon=True)
        self._thread.start()

    @property
    def connected(self) -> bool:
        """A ``System`` is open."""
        return self.system is not None

    def submit(self, description: str, fn: Callable[[Any], Any]) -> bool:
        """Run ``fn(system)`` in the worker; False (refused) while another command runs or waits."""
        with self._condition:
            if self._running or self._command is not None:
                return False
            self._command = (description, fn)
            self._condition.notify()
        return True

    def submit_priority(self, description: str, fn: Callable[[Any], Any]) -> None:
        """Run ``fn(system)`` as soon as the running command ends (LASER OFF)."""
        with self._condition:
            self._priority = (description, fn)
            self._condition.notify()

    def connect_system(self, factory: Callable[[], Any]) -> bool:
        """Create the ``System`` in the worker thread (``factory()``)."""
        def open_system(_system):
            self.system = factory()
            return self.system
        return self.submit("connect", open_system)

    def disconnect_system(self) -> bool:
        """Close the ``System`` (laser off and devices closed by ``System.close``)."""
        def close(system):
            if system is not None:
                system.close()
            self.system = None
        return self.submit("disconnect", close)

    def wait_idle(self, timeout: float = 30.0) -> bool:
        """Wait until nothing runs or waits (tests, shutdown)."""
        import time

        end = time.monotonic() + timeout
        while time.monotonic() < end:
            with self._condition:
                if not self._running and self._command is None and self._priority is None:
                    return True
            time.sleep(0.01)
        return False

    def shutdown(self) -> None:
        """Close the system and stop the thread."""
        if self.system is not None:
            self.wait_idle()
            self.disconnect_system()
            self.wait_idle()
        with self._condition:
            self._stop = True
            self._condition.notify()
        self._thread.join(5.0)

    def _loop(self) -> None:
        import logging

        log = logging.getLogger("nanofactorysystem.gui")
        while True:
            with self._condition:
                while self._command is None and self._priority is None and not self._stop:
                    self._condition.wait()
                if self._stop and self._command is None and self._priority is None:
                    return
                item = self._priority if self._priority is not None else self._command
                if item is self._priority:
                    self._priority = None
                else:
                    self._command = None
                self._running = True
            self.busy.emit(True)
            description, fn = item
            try:
                result = fn(self.system)
            except Exception as exc:  # noqa: BLE001 - shown in the panel, traceback in the log
                log.exception("Device command %s failed", description)
                self.failed.emit(description, f"{type(exc).__name__}: {exc}")
            else:
                self.done.emit(description, result)
            finally:
                with self._condition:
                    self._running = False
                self.busy.emit(False)
