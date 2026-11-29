""" Continue a layer that stopped in the middle without exposing its printed part again (T170).

On 2026-11-28 layer 69 of ``surface_16bit`` stopped in part 6 of 11 after an axis fault.
``restart_experiment()`` prints a failed layer again from its start, which exposes every line
that was already written a second time. This module finds where the layer stopped and writes a
program that starts behind that point:

1. :func:`failure_point` reads the controller command log of the session (``/logs/a3200`` in
   ``experiment.h5``): the last program part loaded on task 1 and the program line numbers the
   task reported until it stopped (``~STATUS ... (1, ProgramLineNumber)``, every 0.5 s, and once
   more in the error state).
2. :func:`plan_resume` maps that part line to the line of the layer program and chooses the
   first ``RAPID`` behind it that names every moved axis (laser off, absolute position), at
   least ``margin_lines`` lines later. With ``next_column`` the rest of the hatch line in which
   the fault happened is skipped as well.
3. :func:`write_resume_program` writes ``header + replayed power/feed + rest of the body +
   footer`` and splits it into parts of at most ``max_lines`` lines like the build does.
4. :func:`mark_layer_printed` records the layer as printed in the experiment file (a new
   session), so that ``restart_experiment()`` continues with the next layer.

Why this never exposes a printed line twice: the controller cannot execute a move it has not
read yet, so the physical position is never ahead of the reported program line. Starting behind
the reported line can leave a gap (if the lookahead was ahead of the motion), never an overlap.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from nanofactorysystem.aerobasic.programs.split import (MAX_PROGRAM_LINES, _AXIS_WORD, _LASER_GATE, _MOTION, _RAPID,
                                                        _ReplayState, _arguments, _axes, _is_body_line, plan_split,
                                                        split_program_file)

__all__ = ["FailurePoint", "LayerCompleteError", "LayerStop", "PartOrigin", "ResumePlan", "controller_logs",
           "failure_point", "find_layer_stop", "layer_program_for_part", "layer_stop_from_part", "layer_stop_index",
           "layer_stops_from_logs", "mark_layer_printed", "part_runs", "plan_from_stop", "plan_resume", "resolve_part",
           "source_line_of_part", "write_resume_program"]

_LOAD = re.compile(r"'PROGRAM (\d+) LOAD \"[^\"]*?nfs_[0-9a-f]+_\d+_(?P<stem>[^\"\\/]+?)\.pgm\\?\"")
_TASK_POLL = re.compile(r"\[SUCCESS\] '~STATUS \((\d+), TaskMode\) \(\1, TaskState\).*\(\1, ProgramLineNumber\)"
                        r"\\n' -> '(?P<values>[-\d ]+)'")
_PART = re.compile(r"^(?P<layer>.+)\.part(?P<k>\d+)of(?P<n>\d+)$")
_RESUME = re.compile(r"^(?P<layer>.+)\.resume_from_(?P<start>\d+)$")
_INITIALIZED = re.compile(r"^Initialized: (?P<time>.+)$", re.MULTILINE)
_PART_SIZE = re.compile(r"split into parts of at most (?P<lines>\d+) lines")
_SPLIT_NOTE = re.compile(r"^' Part (?P<k>\d+) of (?P<n>\d+) of .*\(lines (?P<begin>\d+)-(?P<end>\d+)\), split because")
_ERROR_STATE = 8  # TaskState.error


class LayerCompleteError(ValueError):
    """ No laser-off move is left behind the stop line: nothing of the layer remains to be printed. """


@dataclass
class FailurePoint:
    """ Where a program part stopped, read from the controller command log.

    Attributes
    ----------
    stem : str
        Stem of the part file, e.g. ``program_surface_16bit.069.part06of11``.
    task_id : int
        Task the part ran on.
    last_line : int
        Highest program line number the task reported for this part.
    error_line : int or None
        Line number reported together with the error state (None if the log has no error state).
    """

    stem: str
    task_id: int
    last_line: int
    error_line: Optional[int]


@dataclass
class ResumePlan:
    """ Where a layer program is continued.

    Attributes
    ----------
    layer_lines : int
        Lines of the layer program.
    header_end, footer_start : int
        Body of the layer program is ``lines[header_end:footer_start]`` (0-based).
    stop_index : int
        0-based layer program line that corresponds to the reported part line (the line that
        was executing or the last one read; everything up to it counts as printed).
    resume_index : int
        0-based layer program line of the first move of the continued program (a ``RAPID``).
    """

    layer_lines: int
    header_end: int
    footer_start: int
    stop_index: int
    resume_index: int

    @property
    def printed_body_lines(self) -> int:
        """ Body lines up to the stop line (they are not written again). """

        return self.stop_index + 1 - self.header_end

    @property
    def skipped_lines(self) -> int:
        """ Body lines between the stop line and the resume line that are not written at all. """

        return self.resume_index - self.stop_index - 1

    @property
    def remaining_body_lines(self) -> int:
        """ Body lines the continued program writes. """

        return self.footer_start - self.resume_index


def _body_bounds(lines: list[str]) -> tuple[int, int]:
    """ First body line and first footer line, as :func:`~nanofactorysystem.aerobasic.programs.split.plan_split`
    reads them (also for programs short enough not to be split). """

    footer_start = len(lines)
    while footer_start > 0 and not _MOTION.match(lines[footer_start - 1]):
        footer_start -= 1
    if footer_start == 0:
        raise ValueError("The layer program has no motion lines")
    header_end = footer_start
    while header_end > 0 and _is_body_line(lines[header_end - 1]):
        header_end -= 1
    return header_end, footer_start


def failure_point(log_text: str, stem: Optional[str] = None) -> FailurePoint:
    """ Find the part that stopped and the last line it reported in a controller command log.

    Parameters
    ----------
    log_text : str
        Controller command log of one session (``/logs/a3200/<session>`` or ``A3200.log``).
    stem : str, optional
        Stem of the part to look for; default: the last part loaded in the log.

    Returns
    -------
    FailurePoint

    Raises
    ------
    ValueError
        If no matching ``PROGRAM LOAD`` or no line number poll after it is in the log.
    """

    lines = log_text.splitlines()
    loads = [(i, m) for i, line in enumerate(lines) if (m := _LOAD.search(line))
             and (stem is None or m.group("stem") == stem)]
    if not loads:
        raise ValueError(f"No PROGRAM LOAD {'of ' + stem if stem else ''} in the controller log")
    start, match = loads[-1]
    task_id, found_stem = int(match.group(1)), match.group("stem")
    last_line, error_line = None, None
    for line in lines[start + 1:]:
        if _LOAD.search(line):
            break
        poll = _TASK_POLL.search(line)
        if poll is None or int(poll.group(1)) != task_id:
            continue
        values = [int(v) for v in poll.group("values").split()]
        state, number = values[1], values[-1]
        last_line = number if last_line is None else max(last_line, number)
        if state == _ERROR_STATE and error_line is None:
            error_line = number
    if last_line is None:
        raise ValueError(f"No program line number of task {task_id} after the load of {found_stem} in the log")
    return FailurePoint(found_stem, task_id, last_line, error_line)


def layer_program_for_part(experiment: Path, stem: str) -> tuple[Path, int, int]:
    """ Layer program file, part number and part count of a part stem.

    Parameters
    ----------
    experiment : Path
        Experiment folder.
    stem : str
        Part stem, e.g. ``program_surface_16bit.069.part06of11``.

    Returns
    -------
    (Path, int, int)
        ``structures/<name>/programs/<layer stem>.txt``, k and n of ``part<k>of<n>``.
    """

    if _PART.match(stem) is None:
        raise ValueError(f"{stem} is not the name of a program part (<layer>.part<k>of<n>)")
    origin = resolve_part(experiment, stem)
    return origin.layer_path, origin.part, origin.n_parts


def _stop_in_program(program_lines: list[str], part: int, n_parts: int, part_line: int,
                     max_lines: int) -> int:
    """ 0-based line of a split program that the reported line of one of its parts corresponds to.

    A line in the header of a part gives the line before the first body line of the part
    (nothing of its body was written).
    """

    plan = plan_split(program_lines, max_lines)
    if plan.n_parts != n_parts:
        raise ValueError(f"The program splits into {plan.n_parts} parts, the log names {n_parts}: "
                         f"different program or part size")
    body_start, footer_start = _body_bounds(program_lines)
    bounds = [body_start, *plan.cuts, footer_start]
    begin, end = bounds[part - 1], bounds[part]
    state = _ReplayState()
    state.update(program_lines[body_start:begin])
    if plan.n_parts == 1:
        offset = body_start  # the program itself ran: its line numbers are the program lines
    else:
        offset = 1 + body_start + (len(state.lines()) if part > 1 else 0)  # note line + header + replay
    index_in_part = part_line - 1
    if index_in_part < offset:
        return begin - 1
    return min(begin + index_in_part - offset, end - 1)


def plan_resume(layer_lines: list[str], part: int, n_parts: int, part_line: int, *,
                max_lines: int = MAX_PROGRAM_LINES, margin_lines: int = 1, next_column: bool = False) -> ResumePlan:
    """ Map the reported line of a part of the layer program to the layer and choose where to continue.

    Parameters
    ----------
    layer_lines : list of str
        Lines of the whole layer program.
    part, n_parts : int
        Part that stopped (1-based) and number of parts, as in the part file name.
    part_line : int
        Program line number the task reported last (1-based line of the part file).
    max_lines : int
        Part size the layer was split with.
    margin_lines, next_column
        See :func:`plan_from_stop`.

    Returns
    -------
    ResumePlan

    Raises
    ------
    ValueError
        If the split does not give ``n_parts`` parts, the body gates the laser itself, or no
        place to continue is left.
    """

    stop = _stop_in_program(layer_lines, part, n_parts, part_line, max_lines)
    return plan_from_stop(layer_lines, stop, margin_lines=margin_lines, next_column=next_column)


def plan_from_stop(layer_lines: list[str], stop: int, *, margin_lines: int = 1,
                   next_column: bool = False) -> ResumePlan:
    """ Choose where to continue a layer program behind a known stop line.

    Parameters
    ----------
    layer_lines : list of str
        Lines of the whole layer program.
    stop : int
        0-based layer line up to which everything counts as printed.
    margin_lines : int
        Lines behind the stop line that are skipped in any case (covers a 0-based line counter).
    next_column : bool
        Also skip the rest of the hatch line the stop line belongs to: continue at the first
        ``RAPID`` whose value in the hatch-step axis differs from the stop line.

    Returns
    -------
    ResumePlan

    Raises
    ------
    ValueError
        If the body gates the laser itself, the header does not set the laser gate to AUTO, or
        no place to continue is left.
    """

    body_start, footer_start = _body_bounds(layer_lines)
    header = layer_lines[:body_start]
    if any(_LASER_GATE.match(line) for line in layer_lines[body_start:footer_start]):
        raise ValueError("The body switches the laser gate itself; continuing it is not supported")
    gate = [m.group(1).upper() for line in header if (m := _LASER_GATE.match(line))]
    if not gate or gate[-1] != "AUTO":
        raise ValueError("The laser gate is not AUTO in the header: a RAPID would not be written with the laser off")

    words = "\n".join(_arguments(line) for line in layer_lines[body_start:footer_start] if _MOTION.match(line))
    body_axes = {axis.upper() for axis, _ in _AXIS_WORD.findall(words)}

    def values(line: str) -> dict[str, float]:
        return {axis.upper(): float(value) for axis, value in _AXIS_WORD.findall(_arguments(line))}

    column_axis, column_value = None, None
    if next_column and stop >= body_start:
        rapid = next((i for i in range(stop, body_start - 1, -1) if _RAPID.match(layer_lines[i])), None)
        if rapid is not None and rapid + 1 < footer_start:
            here, there = values(layer_lines[rapid]), values(layer_lines[rapid + 1])
            constant = [a for a in sorted(body_axes) if a in here and a in there and here[a] == there[a]]
            if constant:
                column_axis, column_value = constant[0], here[constant[0]]
    for i in range(max(stop + 1 + margin_lines, body_start), footer_start):
        line = layer_lines[i]
        if not _RAPID.match(line) or not body_axes <= _axes(line):
            continue
        if column_axis is not None and values(line)[column_axis] == column_value:
            continue
        return ResumePlan(len(layer_lines), body_start, footer_start, stop, i)
    raise LayerCompleteError("No RAPID move is left behind the stop line: the layer is complete or nearly complete")


@dataclass
class PartOrigin:
    """ Which program a part that ran on the controller was cut from.

    Attributes
    ----------
    layer_path : Path
        The layer program (``structures/<name>/programs/<layer>.txt``).
    program_path : Path
        The program that was split: the layer program, or a continued program
        ``resume/<layer>.resume_from_<start>.txt`` written by :func:`write_resume_program`.
    part, n_parts : int
        k and n of ``part<k>of<n>`` (1 and 1 for a continued program that ran unsplit).
    resume_start : int or None
        1-based layer line the continued program starts at (None for the layer program).
    """

    layer_path: Path
    program_path: Path
    part: int
    n_parts: int
    resume_start: Optional[int] = None


def resolve_part(experiment: Path, stem: str) -> PartOrigin:
    """ Find the program a part stem was cut from.

    Parameters
    ----------
    experiment : Path
        Experiment folder.
    stem : str
        Stem of the program loaded on the controller: ``<layer>.part<k>of<n>``,
        ``<layer>.resume_from_<start>.part<k>of<n>`` or ``<layer>.resume_from_<start>``.

    Returns
    -------
    PartOrigin

    Raises
    ------
    ValueError
        If the stem is neither a part of a layer program nor a continued program.
    FileNotFoundError
        If the layer program or the continued program is missing.
    """

    experiment = Path(experiment)
    match = _PART.match(stem)
    if match:
        program_stem, k, n = match.group("layer"), int(match.group("k")), int(match.group("n"))
    else:
        program_stem, k, n = stem, 1, 1
    resume = _RESUME.match(program_stem)
    if resume is None and match is None:
        raise ValueError(f"{stem} is not the name of a program part (<layer>.part<k>of<n>) or of a continued "
                         f"program (<layer>.resume_from_<line>)")
    layer_stem = resume.group("layer") if resume else program_stem
    name = layer_stem.split(".")[0].removeprefix("program_")
    layer_path = experiment / "structures" / name / "programs" / f"{layer_stem}.txt"
    if not layer_path.is_file():
        raise FileNotFoundError(layer_path)
    if resume is None:
        return PartOrigin(layer_path, layer_path, k, n)
    program_path = experiment / "resume" / f"{program_stem}.txt"
    if not program_path.is_file():
        raise FileNotFoundError(program_path)
    return PartOrigin(layer_path, program_path, k, n, int(resume.group("start")))


def layer_stop_index(layer_lines: list[str], origin: PartOrigin, part_line: int, *,
                     max_lines: int = MAX_PROGRAM_LINES, program_lines: Optional[list[str]] = None) -> int:
    """ 0-based layer line that the reported line of a part corresponds to.

    For a part of a continued program the line is mapped back through that program to the
    layer program, and the mapped line is checked to be the same text in both.

    Parameters
    ----------
    layer_lines : list of str
        Lines of the layer program.
    origin : PartOrigin
        From :func:`resolve_part`.
    part_line : int
        Program line number the task reported last (1-based line of the part file).
    max_lines : int
        Part size of the split of the layer program. A continued program that names its own part
        size in its first line (``split into parts of at most N lines``) is mapped with that size.
    program_lines : list of str, optional
        Lines of ``origin.program_path`` (read from the file if not given).

    Returns
    -------
    int

    Raises
    ------
    ValueError
        If the continued program does not match the layer program.
    """

    if origin.resume_start is None:
        return _stop_in_program(layer_lines, origin.part, origin.n_parts, part_line, max_lines)
    if program_lines is None:
        program_lines = origin.program_path.read_text().splitlines()
    size = _PART_SIZE.search(program_lines[0]) if program_lines else None
    j = _stop_in_program(program_lines, origin.part, origin.n_parts, part_line,
                         int(size.group("lines")) if size else max_lines)
    return _continued_to_layer(layer_lines, program_lines, origin.resume_start, j, origin.program_path.name,
                               origin.layer_path.name)


def _continued_to_layer(layer_lines: list[str], program_lines: list[str], resume_start: int, j: int,
                        program_name: str = "the continued program", layer_name: str = "the layer program") -> int:
    """ 0-based layer line of line ``j`` (0-based) of a continued program that starts at layer line ``resume_start``. """

    header_end, _ = _body_bounds(layer_lines)
    state = _ReplayState()
    state.update(layer_lines[header_end:resume_start - 1])
    body0 = 1 + header_end + len(state.lines())  # note line + layer header + replay
    first = resume_start - 1
    if body0 >= len(program_lines) or program_lines[body0] != layer_lines[first]:
        raise ValueError(f"{program_name} does not continue {layer_name} at line {resume_start}")
    if j < body0:
        return first - 1  # nothing of the continued body was written
    stop = first + j - body0
    if stop >= len(layer_lines) or program_lines[j] != layer_lines[stop]:
        raise ValueError(f"Line {j + 1} of {program_name} is not line {stop + 1} of {layer_name}")
    return stop


def source_line_of_part(part_lines: list[str], source_lines: list[str], part_line: int) -> int:
    """ 0-based line of the program a part was cut from that a reported part line corresponds to.

    The part is read as it is: a part written by the split names its line range in its first line
    (``' Part k of n of ... (lines b-e), split because ...``), so the part size of that split is not
    needed. A file without that line must be the program itself (it ran unsplit).

    Parameters
    ----------
    part_lines : list of str
        Lines of the file that ran on the controller.
    source_lines : list of str
        Lines of the program it was cut from.
    part_line : int
        Program line number the task reported last (1-based; 0 if the part never started).

    Returns
    -------
    int
        Everything of the source up to this line counts as printed. A line in the header of
        the part gives the line before its first body line (nothing of its body was written).

    Raises
    ------
    ValueError
        If the part does not belong to the source program.
    """

    body_start, footer_start = _body_bounds(source_lines)
    index = part_line - 1
    note = _SPLIT_NOTE.match(part_lines[0]) if part_lines else None
    if note is None:
        if len(part_lines) != len(source_lines) or part_lines[body_start:footer_start] != \
                source_lines[body_start:footer_start]:
            raise ValueError("The program that ran is neither a part of the source program nor the program itself")
        return body_start - 1 if index < body_start else min(index, footer_start - 1)
    begin, end = int(note.group("begin")) - 1, int(note.group("end"))
    body0 = len(part_lines) - (len(source_lines) - footer_start) - (end - begin)
    if body0 < 1 or begin < body_start or end > footer_start or part_lines[body0] != source_lines[begin]:
        raise ValueError(f"The part (lines {begin + 1}-{end}) does not belong to the source program")
    if index < body0:
        return begin - 1
    stop = min(begin + index - body0, end - 1)
    if part_lines[body0 + stop - begin] != source_lines[stop]:
        raise ValueError(f"Line {body0 + stop - begin + 1} of the part is not line {stop + 1} of the source program")
    return stop


def layer_stop_from_part(layer_path: Path, part_path: Path, part_line: int, *,
                         layer_lines: Optional[list[str]] = None) -> int:
    """ 0-based layer line up to which a program file that ran counts as printed.

    The file is the layer program itself, one of its parts, a continued program
    ``<layer>.resume_from_<N>`` or one of its parts (in ``split/`` next to the continued program).
    Only the files are read, so the part size of any split is not needed.

    Parameters
    ----------
    layer_path : Path
        The layer program.
    part_path : Path
        The file that ran on the controller.
    part_line : int
        Program line number the task reported last (0 if the file never started).
    layer_lines : list of str, optional
        Lines of the layer program (read if not given).

    Returns
    -------
    int

    Raises
    ------
    ValueError
        If the file does not belong to the layer program.
    """

    layer_path, part_path = Path(layer_path), Path(part_path)
    if layer_lines is None:
        layer_lines = layer_path.read_text().splitlines()
    part_lines = part_path.read_text().splitlines()
    match = _PART.match(part_path.stem)
    program_stem = match.group("layer") if match else part_path.stem
    resume = _RESUME.match(program_stem)
    if resume is None:
        return source_line_of_part(part_lines, layer_lines, part_line)
    if resume.group("layer") != layer_path.stem:
        raise ValueError(f"{part_path.name} does not continue {layer_path.name}")
    program_path = part_path if match is None else part_path.parent.parent / f"{program_stem}{part_path.suffix}"
    program_lines = part_lines if match is None else program_path.read_text().splitlines()
    j = source_line_of_part(part_lines, program_lines, part_line)
    return _continued_to_layer(layer_lines, program_lines, int(resume.group("start")), j, program_path.name,
                               layer_path.name)


def part_runs(log_text: str) -> dict[str, int]:
    """ Every program loaded in a controller log with the highest line number reported after its load.

    Parameters
    ----------
    log_text : str
        Controller command log of one session or run.

    Returns
    -------
    dict
        Program stem → highest reported line (0 if no line was reported after the load).
    """

    runs: dict[str, int] = {}
    current, task_id = None, None
    for line in log_text.splitlines():
        load = _LOAD.search(line)
        if load:
            task_id, current = int(load.group(1)), load.group("stem")
            runs.setdefault(current, 0)
            continue
        poll = _TASK_POLL.search(line) if current is not None else None
        if poll is not None and int(poll.group(1)) == task_id:
            runs[current] = max(runs[current], int(poll.group("values").split()[-1]))
    return runs


def layer_stops_from_logs(experiment: Path, layer_path: Path, logs: list[tuple[str, str]], *,
                          max_lines: int = MAX_PROGRAM_LINES) -> list[tuple[str, str, int, int]]:
    """ Every run of a program of one layer in the controller logs, mapped to the layer.

    A layer prints forward, so the highest of these stops is where the layer stands. A run whose
    part file still exists is mapped through the file (:func:`layer_stop_from_part`); otherwise
    through the split of the layer program with ``max_lines`` (:func:`layer_stop_index`, which
    refuses a different part count). Runs that cannot be mapped are left out.

    Parameters
    ----------
    experiment : Path
        Experiment folder (continued programs are in ``resume/``).
    layer_path : Path
        The layer program.
    logs : list of (str, str)
        ``(source, log text)`` pairs (see :func:`controller_logs`).
    max_lines : int
        Part size for runs whose part file is gone.

    Returns
    -------
    list of (str, str, int, int)
        ``(source, stem, reported line, 0-based layer stop)``.
    """

    experiment, layer_path = Path(experiment), Path(layer_path)
    layer_lines = None
    found = []
    prefix = layer_path.stem + "."
    for source, text in logs:
        for stem, line in part_runs(text).items():
            if stem != layer_path.stem and not stem.startswith(prefix):
                continue
            match = _PART.match(stem)
            program_stem = match.group("layer") if match else stem
            if stem == layer_path.stem:
                part = layer_path  # the layer program ran unsplit
            elif _RESUME.match(program_stem):
                part = experiment / "resume" / ("split" if match else "") / f"{stem}{layer_path.suffix}"
            elif match:
                part = layer_path.parent / "split" / f"{stem}{layer_path.suffix}"
            else:
                continue
            if layer_lines is None:
                layer_lines = layer_path.read_text().splitlines()
            try:
                if part.is_file():
                    stop = layer_stop_from_part(layer_path, part, line, layer_lines=layer_lines)
                else:
                    origin = resolve_part(experiment, stem)
                    if origin.layer_path.resolve() != layer_path.resolve():
                        continue
                    stop = layer_stop_index(layer_lines, origin, line, max_lines=max_lines)
            except (ValueError, FileNotFoundError):
                continue
            found.append((source, stem, line, stop))
    return found


def controller_logs(experiment: Path) -> list[tuple[str, str]]:
    """ Every controller log of an experiment: the sessions of the experiment file and the
    ``A3200*.log`` files that ``mains/resume_layer.py run`` wrote to ``resume/`` (not its dry runs). """

    from nanofactorysystem.storage import ExperimentStore

    experiment = Path(experiment)
    logs = ExperimentStore.open(experiment).read_logs("a3200")
    found = [(f"session {session}", logs[session]) for session in sorted(logs)]
    resume = experiment / "resume"
    if resume.is_dir():
        found += [(str(path), path.read_text()) for path in sorted(resume.rglob("A3200*.log"))]
    return found


@dataclass
class LayerStop:
    """ A stop found in one controller log, mapped to the layer program.

    Attributes
    ----------
    source : str
        Where the log came from (``session 000`` or the log file).
    point : FailurePoint
        What the log says.
    origin : PartOrigin
        Program the stopped part was cut from.
    part_line : int
        Reported line used for the mapping.
    stop_index : int
        0-based layer line up to which everything counts as printed.
    """

    source: str
    point: FailurePoint
    origin: PartOrigin
    part_line: int
    stop_index: int


def find_layer_stop(experiment: Path, logs: list[tuple[str, str]], *, stem: Optional[str] = None,
                    part_line: Optional[int] = None,
                    max_lines: int = MAX_PROGRAM_LINES) -> tuple[LayerStop, list[LayerStop]]:
    """ The stop furthest into the layer of the newest log, over every log of that layer.

    A layer prints forward, so the furthest stop of all runs of a layer (the first print and
    every continuation) is where the layer really stands. Taking it means a continuation is
    never planned from an older stop, which would expose the lines of a later run again.

    Parameters
    ----------
    experiment : Path
        Experiment folder.
    logs : list of (str, str)
        ``(source, log text)`` pairs: the session logs of ``/logs/a3200`` and the ``A3200*.log``
        files written by continuation runs.
    stem : str, optional
        Only use loads of this part.
    part_line : int, optional
        Reported line to use instead of the logged one; then the newest log with a matching
        load is used as it is.
    max_lines : int
        Part size of the split.

    Returns
    -------
    (LayerStop, list of LayerStop)
        The chosen stop and every stop found for its layer.

    Raises
    ------
    ValueError
        If no log contains a part load that can be mapped to a layer program.
    """

    found = []  # (time, order, LayerStop)
    layers: dict[Path, list[str]] = {}
    for order, (source, text) in enumerate(logs):
        try:
            point = failure_point(text, stem)
            origin = resolve_part(experiment, point.stem)
        except (ValueError, FileNotFoundError):
            continue
        if origin.layer_path not in layers:
            layers[origin.layer_path] = origin.layer_path.read_text().splitlines()
        used = point.last_line if part_line is None else part_line
        stop = layer_stop_index(layers[origin.layer_path], origin, used, max_lines=max_lines)
        time = m.group("time") if (m := _INITIALIZED.search(text)) else ""
        found.append((time, order, LayerStop(source, point, origin, used, stop)))
    if not found:
        raise ValueError("No program part load that belongs to a layer program is in the controller logs")
    newest = max(found, key=lambda f: (f[0], f[1]))[2]
    same = [f[2] for f in found if f[2].origin.layer_path == newest.origin.layer_path]
    if part_line is not None:
        return newest, same
    return max(same, key=lambda s: s.stop_index), same


def write_resume_program(layer_lines: list[str], plan: ResumePlan, out_dir: Path, layer_name: str, *,
                         max_lines: int = MAX_PROGRAM_LINES) -> tuple[Path, list[Path]]:
    """ Write the continued layer program and its parts.

    Parameters
    ----------
    layer_lines : list of str
        Lines of the whole layer program.
    plan : ResumePlan
        From :func:`plan_resume`.
    out_dir : Path
        Output folder (created).
    layer_name : str
        File name of the layer program (for the file names and the comment).
    max_lines : int
        Maximum lines per part. It is written into the first line of the continued program, so that
        a stop in one of its parts is mapped with this size later (:func:`layer_stop_index`).

    Returns
    -------
    (Path, list of Path)
        The whole continued program and its parts in print order (``[program]`` if short enough).
    """

    header, footer = layer_lines[:plan.header_end], layer_lines[plan.footer_start:]
    state = _ReplayState()
    state.update(layer_lines[plan.header_end:plan.resume_index])
    note = (f"' Rest of {layer_name}: continues at layer line {plan.resume_index + 1} after a stop at line "
            f"{plan.stop_index + 1}; lines {plan.header_end + 1}-{plan.stop_index + 1} were printed, "
            f"{plan.skipped_lines} lines skipped; split into parts of at most {max_lines} lines (T170)")
    lines = [note, *header, *state.lines(), *layer_lines[plan.resume_index:plan.footer_start], *footer]
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem, suffix = Path(layer_name).stem, Path(layer_name).suffix or ".txt"
    program = out_dir / f"{stem}.resume_from_{plan.resume_index + 1}{suffix}"
    program.write_text("\n".join(lines) + "\n")
    return program, split_program_file(program, max_lines, out_dir=out_dir / "split")


def mark_layer_printed(experiment: Path, structure: str, layer_id: int, note: str) -> str:
    """ Record a layer as printed in a new session of the experiment file.

    ``restart_experiment()`` then skips it and continues with the next layer in the print
    order.

    Parameters
    ----------
    experiment : Path
        Experiment folder.
    structure : str
        Structure name.
    layer_id : int
        Layer id.
    note : str
        What was printed; stored as the console log of the session.

    Returns
    -------
    str
        Session id.
    """

    from nanofactorysystem.storage import ExperimentStore
    from nanofactorysystem.storage.records import utc_timestamp

    store = ExperimentStore.open(Path(experiment))
    session = store.begin_session("restart")
    reason = "exception"
    try:
        store.update_progress(structure, layer_id, "ok", started=utc_timestamp())
        store.write_log("console", note)
        reason = "finished"
    finally:
        store.end_session(reason)
    return session
