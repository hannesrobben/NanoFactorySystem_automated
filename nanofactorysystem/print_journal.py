"""Crash-safe journal of the program parts an experiment starts on the controller (T182).

Every part of a layer program (a part of the T125 split, a continued program of T178, or the layer
program itself) gets a ``start`` line before it is started and an ``end`` line when it has ended. Each
line is written to ``<experiment>/print_journal.jsonl`` and flushed to the disk at once, so the journal
survives a killed process or a crash of the PC, which the experiment file does not record.

:meth:`Experiment.restart_experiment` reads it: a layer with parts in the journal is never printed from
its start again. A part that has a ``start`` but no known end (crash, Ctrl+C) counts as printed up to its
last line: the restart continues behind it. That may leave a gap, never a double exposure.

Line format (one JSON object per line)::

    {"time": "...", "event": "start", "structure": "s", "layer_id": 68, "part": "structures/.../x.part1of3.txt"}
    {"time": "...", "event": "end", "structure": "s", "layer_id": 68, "part": "...", "status": "ok", "line": 79992}

``status`` is ``ok``, ``failed`` or ``interrupted``; ``line`` is the program line the task reported last
(``null`` if it is not known, e.g. after Ctrl+C).
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from nanofactorysystem.storage.records import utc_timestamp

__all__ = ["JOURNAL_NAME", "JournalPart", "append_event", "layer_parts", "read_events"]

JOURNAL_NAME = "print_journal.jsonl"


def append_event(folder: Path, event: str, structure: str, layer_id: int, part: Path, *,
                 status: Optional[str] = None, line: Optional[int] = None) -> None:
    """ Append one event to the journal of an experiment and write it through to the disk.

    Parameters
    ----------
    folder : Path
        Experiment folder.
    event : {"start", "end"}
    structure : str
    layer_id : int
    part : Path
        The program file that runs (stored relative to ``folder`` if it lies inside).
    status : {"ok", "failed", "interrupted"}, optional
        For ``end``.
    line : int, optional
        For ``end``: the program line the task reported last; None if it is not known.
    """

    folder, part = Path(folder), Path(part)
    try:
        part = part.resolve().relative_to(folder.resolve())
    except ValueError:
        pass
    record = {"time": utc_timestamp(), "event": event, "structure": structure, "layer_id": int(layer_id),
              "part": part.as_posix()}
    if event == "end":
        record["status"] = status
        record["line"] = None if line is None else int(line)
    with open(folder / JOURNAL_NAME, "a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")
        f.flush()
        os.fsync(f.fileno())


def read_events(folder: Path) -> list[dict]:
    """ Every event of the journal in the order written; an empty list without a journal.

    A last line cut off by a crash is ignored.
    """

    path = Path(folder) / JOURNAL_NAME
    if not path.is_file():
        return []
    events = []
    for text in path.read_text(encoding="utf-8").splitlines():
        try:
            events.append(json.loads(text))
        except json.JSONDecodeError:
            continue
    return events


@dataclass(frozen=True)
class JournalPart:
    """ One run of a part: the file, and the line it reached (None: not known, it may have run to its end). """

    layer_id: int
    part: Path
    line: Optional[int]
    status: str  # "ok", "failed", "interrupted" or "unknown" (a start without an end)


def layer_parts(events: list[dict], folder: Path, structure: str) -> dict[int, list[JournalPart]]:
    """ The runs of the parts of one structure, per layer.

    An ``end`` closes the last open ``start`` of the same part; a ``start`` without an ``end`` has the
    status ``unknown`` and the line None.

    Parameters
    ----------
    events : list of dict
        From :func:`read_events`.
    folder : Path
        Experiment folder (relative part paths are resolved against it).
    structure : str

    Returns
    -------
    dict
        Layer id → runs in the order they started.
    """

    runs: dict[int, list[JournalPart]] = {}
    open_runs: dict[tuple[int, str], int] = {}  # (layer, part) -> index in runs[layer]
    for event in events:
        if event.get("structure") != structure:
            continue
        layer_id, part = int(event["layer_id"]), str(event["part"])
        path = Path(folder) / part if not Path(part).is_absolute() else Path(part)
        layer_runs = runs.setdefault(layer_id, [])
        if event.get("event") == "start":
            open_runs[(layer_id, part)] = len(layer_runs)
            layer_runs.append(JournalPart(layer_id, path, None, "unknown"))
        elif event.get("event") == "end":
            line = event.get("line")
            run = JournalPart(layer_id, path, None if line is None else int(line), str(event.get("status")))
            index = open_runs.pop((layer_id, part), None)
            if index is None:
                layer_runs.append(run)  # e.g. a part that failed before it started
            else:
                layer_runs[index] = run
    return runs
