""" Program runs read back from controller command logs: when, how long, how far (T176).

Every ``PROGRAM <task> LOAD`` starts a run; the ``~STATUS`` polls of that task that follow
(every 0.5 s while a program runs) give its task state and program line over time. The log line
of every command ends with ``<sent -> received ping=...>`` (epoch seconds), so the duration of a
run and its line rate can be read from the log alone, also long after the print.

Used by ``mains/lab_checks/early_end_report.py`` to see whether early ends ("complete" before the
last line) happen after a fixed time, a fixed number of lines, or neither.
"""
from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

from nanofactorysystem.aerobasic.constants.tasks import TaskState

__all__ = ["ProgramRun", "program_runs", "classify", "mark_continued", "summarise_early_ends"]

_LOAD = re.compile(r"'PROGRAM (?P<task>\d+) LOAD \"(?P<path>[^\"]*?)\\?\"")
_EXEC_NAME = re.compile(r"nfs_[0-9a-f]+_\d+_(?P<stem>.+)$")
_POLL = re.compile(r"\[SUCCESS\] '~STATUS \((?P<task>\d+), TaskMode\) \((?P=task), TaskState\).*"
                   r"\((?P=task), ProgramLineNumber\)\\n' -> '(?P<values>[-\d ]+)'")
_TIME = re.compile(r"<(?P<sent>\d+(?:\.\d+)?) -> (?P<received>\d+(?:\.\d+)?)")
_START = re.compile(r"'PROGRAM (?P<task>\d+) (?:START|RUN)\b")

STATE_COMPLETE = TaskState.program_complete.value  # 7
STATE_RUNNING = TaskState.program_running.value    # 4
STATE_ERROR = TaskState.error.value                # 8


@dataclass
class ProgramRun:
    """ One program loaded and run on a task, as the command log shows it.

    Attributes
    ----------
    source : str
        Log the run was read from.
    stem : str
        Program name without the execution prefix ``nfs_<session>_<counter>_`` and suffix.
    task_id : int
    loaded_at : float or None
        Epoch seconds of the load command.
    started_at : float or None
        Epoch seconds of the start command (or of the first poll if no start command is logged).
    last_poll_at : float or None
        Epoch seconds of the poll that showed the end (the first ``complete`` or ``error``), else of the
        last poll.
    last_line : int
        Highest program line reported up to the end.
    last_state : int or None
        Task state at the end (7 complete, 8 error; 4 running if the log ends while it runs). Polls
        after the end (``PROGRAM STOP``, idle) are kept in ``polls`` only.
    polls : list of (float, int, int)
        ``(time, state, line)`` of every poll.
    """

    source: str
    stem: str
    task_id: int
    loaded_at: Optional[float] = None
    started_at: Optional[float] = None
    last_poll_at: Optional[float] = None
    last_line: int = 0
    last_state: Optional[int] = None
    polls: list = field(default_factory=list)

    @property
    def duration_s(self) -> Optional[float]:
        """ Seconds from the start to the last poll. """

        if self.started_at is None or self.last_poll_at is None:
            return None
        return self.last_poll_at - self.started_at

    @property
    def lines_per_s(self) -> Optional[float]:
        duration = self.duration_s
        return self.last_line / duration if duration else None


def _time(line: str) -> Optional[float]:
    match = _TIME.search(line)
    return float(match.group("sent")) if match else None


def program_runs(log_text: str, source: str = "") -> list[ProgramRun]:
    """ Every program run in a controller command log.

    Parameters
    ----------
    log_text : str
        Controller command log (``/logs/a3200/<session>`` or an ``A3200*.log`` file).
    source : str
        Name of the log, kept in every run.

    Returns
    -------
    list of ProgramRun
        In log order.
    """

    runs: list[ProgramRun] = []
    current: Optional[ProgramRun] = None
    for line in log_text.splitlines():
        load = _LOAD.search(line)
        if load:
            stem = Path(load.group("path").replace("\\\\", "\\").replace("\\", "/")).stem
            match = _EXEC_NAME.match(stem)
            current = ProgramRun(source, match.group("stem") if match else stem, int(load.group("task")),
                                 loaded_at=_time(line))
            runs.append(current)
            continue
        if current is None:
            continue
        start = _START.search(line)
        if start and int(start.group("task")) == current.task_id and current.started_at is None:
            current.started_at = _time(line)
            continue
        poll = _POLL.search(line)
        if poll is None or int(poll.group("task")) != current.task_id:
            continue
        values = [int(v) for v in poll.group("values").split()]
        t, state, number = _time(line), values[1], values[-1]
        if current.started_at is None:
            current.started_at = t
        current.polls.append((t, state, number))
        if current.last_state in (STATE_COMPLETE, STATE_ERROR):
            continue  # polls after the end (stop, idle, clean-up) do not change how the run ended
        current.last_poll_at, current.last_state = t, state
        current.last_line = max(current.last_line, number)
    return runs


def classify(run: ProgramRun, total_lines: Optional[int]) -> str:
    """ ``"complete"``, ``"early end"``, ``"error"``, ``"complete (length unknown)"`` or ``"unknown"``. """

    if run.last_state == STATE_ERROR:
        return "error"
    if run.last_state == STATE_COMPLETE:
        if total_lines is None:
            return "complete (length unknown)"
        return "complete" if run.last_line >= total_lines else "early end"
    return "unknown"


_LAYER_OF = re.compile(r"^(?P<layer>.+?\.\d{3})(?:\.resume_from_\d+)?(?:\.part\d+of\d+)?$")


def mark_continued(runs: list[ProgramRun], kinds: list[str]) -> list[str]:
    """ A complete run of unknown length that is followed by a continuation of its layer ended early.

    The parts of a printed layer are deleted, so the length of an early-ended part is often unknown
    later. ``Experiment`` (T178) and ``resume_layer.py`` continue such a layer with
    ``<layer>.resume_from_<N>``; if the next program of the same task after the run is a continuation of
    the same layer, the run stopped before its end.

    Parameters
    ----------
    runs : list of ProgramRun
        Runs of one log, in log order.
    kinds : list of str
        Their classes from :func:`classify`.

    Returns
    -------
    list of str
        The classes, with ``"early end"`` for such runs.
    """

    out = list(kinds)
    programs = [(i, run) for i, run in enumerate(runs) if _LAYER_OF.match(run.stem)]
    for (i, run), (_, following) in zip(programs, programs[1:]):
        if out[i] != "complete (length unknown)" or following.task_id != run.task_id:
            continue
        layer = _LAYER_OF.match(run.stem).group("layer")
        if following.stem.startswith(layer + ".resume_from_"):
            out[i] = "early end"
    return out


def summarise_early_ends(rows: Iterable[tuple[ProgramRun, str]]) -> list[str]:
    """ What the early ends have in common: duration and line number, and the longest normal runs.

    Parameters
    ----------
    rows : iterable of (ProgramRun, str)
        Runs with their class from :func:`classify`.

    Returns
    -------
    list of str
        Lines of text.
    """

    rows = list(rows)
    early = [run for run, kind in rows if kind == "early end" and run.duration_s is not None]
    complete = [run for run, kind in rows if kind.startswith("complete") and run.duration_s is not None]
    text = [f"{len(early)} early end(s), {len(complete)} complete run(s), "
            f"{sum(1 for _, kind in rows if kind == 'error')} task error(s)"]
    if early:
        durations = [run.duration_s for run in early]
        lines = [run.last_line for run in early]
        text.append(f"early ends: duration {min(durations):.1f}-{max(durations):.1f} s (median "
                    f"{statistics.median(durations):.1f} s), line {min(lines)}-{max(lines)}")
        shortest = min(durations)
        first = min(run.started_at for run in early)
        later = [run for run in complete if run.started_at >= first]
        longer = [run for run in later if run.duration_s > shortest]
        if longer:
            best = max(longer, key=lambda run: run.duration_s)
            text.append(f"since the first early end, {len(longer)} of {len(later)} complete run(s) took longer than the "
                        f"shortest early end ({shortest:.1f} s), the longest {best.duration_s:.1f} s ({best.stem}): "
                        f"a fixed time limit alone does not explain the early ends")
        else:
            text.append(f"since the first early end, none of {len(later)} complete run(s) took longer than "
                        f"{shortest:.1f} s: consistent with a time limit")
    return text
