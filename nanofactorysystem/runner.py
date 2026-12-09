""" Run an experiment in a worker thread with progress events and run control (T97, GUI_READINESS §6).

    runner = ExperimentRunner(spec, user=..., resin_edges=..., backend="dummy", plane=plane)
    runner.events.subscribe(print)
    runner.start()                     # worker thread
    runner.control.pause(); runner.control.resume(); runner.control.abort("layer"); runner.control.stop_now()
    folder = runner.result(timeout=None)   # experiment folder, or the exception of the run

``run_experiment()`` / ``run_substrate()`` stay as they are; the runner calls ``run_experiment`` in its own
thread, so a GUI needs no Python script. One worker thread per run owns ``Experiment``, ``System`` and all
devices, and is the only writer of ``experiment.h5`` (rule 1–2 of the design). Questions of the run
(``confirm``) are asked through the given callback; a GUI provides one that posts the question to its
thread and waits there (the worker waits, the GUI does not).
"""

from __future__ import annotations

import logging
import threading
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

from .run_control import EventBus, EventLogHandler, RunAborted, RunControl, RunStopped, bind, unbind

__all__ = ["ExperimentRunner"]


class ExperimentRunner:
    """ ``run_experiment`` of one spec in a worker thread.

    Parameters
    ----------
    spec : ExperimentSpec or None
        None together with ``restart_folder``.
    restart_folder : path-like, optional
        Continue an aborted experiment with ``restart_experiment()`` instead of a new run.
    events : EventBus, optional
    control : RunControl, optional
    confirm : callable, optional
        ``confirm(question) -> bool`` for the questions of ``run_experiment`` and for recovery R2 / R3.
    **kwargs
        Passed to :func:`nanofactorysystem.experiment_spec.run_experiment` (``user``, ``resin_edges``,
        ``backend``, ``plane``, ``path``, ``substrate`` …).
    """

    def __init__(self, spec: Any, *, events: Optional[EventBus] = None, control: Optional[RunControl] = None,
                 confirm: Optional[Callable[[str], bool]] = None, restart_folder: Optional[Path] = None,
                 **kwargs: Any):
        self.spec = spec
        self.restart_folder = None if restart_folder is None else Path(restart_folder)
        self.events = events if events is not None else EventBus()
        self.control = control if control is not None else RunControl(self.events)
        if self.control.events is None:
            self.control.events = self.events
        self.confirm = confirm
        self.kwargs = dict(kwargs)
        self.run_id = f"run-{uuid.uuid4().hex[:12]}"
        self.events.run_id = self.run_id
        self._thread: Optional[threading.Thread] = None
        self._result: Optional[Path] = None
        self._error: Optional[BaseException] = None
        self.reason: Optional[str] = None

    def start(self) -> threading.Thread:
        """ Start the worker thread. """
        if self._thread is not None:
            raise RuntimeError("a runner runs once")
        self._thread = threading.Thread(target=self._run, name=f"nanofactory-{self.run_id}", daemon=True)
        self._thread.start()
        return self._thread

    def run(self) -> Path:
        """ Run in the calling thread (what ``run_experiment`` does, plus events and control). """
        self._run()
        return self.result()

    @property
    def running(self) -> bool:
        """ The worker thread is alive. """
        return self._thread is not None and self._thread.is_alive()

    def result(self, timeout: Optional[float] = None) -> Path:
        """ Wait for the end; return the experiment folder or raise the run's exception. """
        if self._thread is not None:
            self._thread.join(timeout)
            if self._thread.is_alive():
                raise TimeoutError("the run has not finished yet")
        if self._error is not None:
            raise self._error
        return self._result

    def _restart(self) -> Path:
        """ ``restart_experiment()`` of an earlier, aborted run (``restart_folder``). """
        from .experiment import Experiment

        keys = ("backend", "resume_stopped", "program_loader")
        extra = {k: v for k, v in self.kwargs.items() if k in keys}
        parameters = Experiment.parameters_from_dictionary(self.restart_folder)
        with Experiment(**parameters, events=self.events, control=self.control,
                        confirm_recovery=self._ask, **extra) as experiment:
            experiment.restart_experiment()
            return experiment.path

    def _ask(self, question: str) -> bool:
        self.events.emit("confirm_requested", message=question, data={"question": question})
        return True if self.confirm is None else bool(self.confirm(question))

    def _run(self) -> None:
        from .experiment_spec import run_experiment

        bind(self.control)
        handler = EventLogHandler(self.events)
        root = logging.getLogger()
        root.addHandler(handler)
        name = self.spec.name if self.spec is not None else str(self.restart_folder)
        self.events.emit("run_started", message=name,
                         data={"experiment": name, "restart": self.restart_folder is not None})
        try:
            self.control.checkpoint("step")
            if self.restart_folder is not None:
                self._result = self._restart()
            else:
                self._result = run_experiment(self.spec, confirm=self._ask, events=self.events,
                                              control=self.control, **self.kwargs)
            self.reason = "finished"
        except RunStopped as error:
            self.reason, self._error = "stopped", error
        except (RunAborted, KeyboardInterrupt) as error:
            self.reason, self._error = "aborted", error
        except BaseException as error:  # noqa: BLE001 - reported as event and by result()
            self.reason, self._error = "failed", error
            # the cause goes into the message: the GUI event log shows messages, not tracebacks
            logging.getLogger(__name__).exception("Run failed: %s: %s", type(error).__name__, error)
        finally:
            root.removeHandler(handler)
            self.events.emit("run_finished", data={
                "reason": self.reason, "paused_s": self.control.paused_total_s,
                "folder": None if self._result is None else str(self._result),
                "error": None if self._error is None else f"{type(self._error).__name__}: "
                                                         f"{self._error}"})
            unbind()
