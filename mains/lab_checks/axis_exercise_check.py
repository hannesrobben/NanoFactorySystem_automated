##########################################################################
# Copyright (c) 2026 Hannes Robben                                       #
# <hannes.robben@phoenixd.uni-hannover.de>                               #
# This program is free software under the terms of the MIT license.      #
##########################################################################
"""Lab check T231: does the axis exercise run on the controller as intended (RAPID and CW / CCW)?

The axis exercise lifts Z, drives XY circles with the laser off and lowers Z again; with
``AXIS_EXERCISE = True`` an experiment runs it after every program part (guide:
``docs/guides/AXIS_EXERCISE.md``). CW / CCW have not been used on this controller like this, so five
test programs check it step by step before the switch is used in a print:

======================== ===================================================================
``T0_small_rapid.pgm``   RAPID variant (72-chord polygons), radii 0.5 mm CW / 1 mm CCW, Z lift 1 mm
``T1_small_arc.pgm``     ARC variant (CW / CCW half circles), same small geometry
``T2_full_rapid.pgm``    RAPID variant, defaults: 5 mm CW / 10 mm CCW, Z lift 10 mm (about 2.5 min)
``T3_full_arc.pgm``      ARC variant, defaults (about 2 min 15 s)
``T4_arc_full_circle``   one full circle ``CW X0 Y0 I-1 J0`` (r = 1 mm), Z lift 1 mm
======================== ===================================================================

All moves are relative and end at the start point; the galvo laser override stays OFF. Before every
step the objective must be clear of the sample (no substrate, or Z far away from it).

Run with ``mains/`` as the working directory::

    cd mains
    python -m lab_checks.axis_exercise_check write                 # (re)write the five programs
    python -m lab_checks.axis_exercise_check run --step T0         # lab PC: run T0 on task 2
    python -m lab_checks.axis_exercise_check run --step T1 --dry-run

Each ``write`` leaves the programs in ``mains/lab_checks/axis_exercise/`` for Motion Composer
(load on task 2, start, watch). ``run`` does the same from Python: it records the position before and
after, the duration, the task state and the axis faults in ``result.json`` of a new folder
``mains/lab_checks/axis_exercise_runs/<step>_<timestamp>/`` (or ``--out``).
"""
from __future__ import annotations

import argparse
import datetime
import json
import math
import time
from pathlib import Path
from typing import Callable, Optional

from nanofactorysystem.aerobasic.programs.axis_exercise import (AxisExerciseSpec, axis_exercise_program,
                                                                exercise_duration_s)

HERE = Path(__file__).resolve().parent
PROGRAMS = HERE / "axis_exercise"                   # the five programs (reference copies are committed)
RUNS = HERE / "axis_exercise_runs"                  # results of ``run`` (not committed)
TASK = 2                                            # task 1 prints; the exercise runs on task 2
SMALL = dict(sequence=((0.5, "CW"), (1.0, "CCW")), z_lift_mm=1.0)
SPECS = {
    "T0_small_rapid": AxisExerciseSpec(variant="rapid", **SMALL),
    "T1_small_arc": AxisExerciseSpec(variant="arc", **SMALL),
    "T2_full_rapid": AxisExerciseSpec(variant="rapid"),
    "T3_full_arc": AxisExerciseSpec(variant="arc"),
}
FULL_CIRCLE = "T4_arc_full_circle"
FULL_CIRCLE_RADIUS_MM = 1.0
FULL_CIRCLE_Z_MM = 1.0


def full_circle_program() -> str:
    """ T4: one full circle with a single ``CW`` command (end point = start point).

    Returns
    -------
    str
        AeroBasic program text (ASCII).
    """

    r, z = FULL_CIRCLE_RADIUS_MM, FULL_CIRCLE_Z_MM
    return "\n".join([
        "' Axis exercise lab check (T231) - T4 full circle",
        f"' one CW command with end point = start point, centre {r:g} mm in -X; Z lift {z:g} mm; F 1 mm/s; "
        f"about {(2 * z + 2 * math.pi * r):.0f} s",
        "' Expected: one 360 deg circle. Nothing or an error means full circles need two half circles.",
        "METRIC", "SECONDS", "VELOCITY ON", "WAIT MODE AUTO", "GALVO LASEROVERRIDE A OFF", "INCREMENTAL",
        f"RAPID Z-{z:g} F1",
        f"CW X0 Y0 I-{r:g} J0 F1",
        f"RAPID Z{z:g} F1",
        "WAIT MOVEDONE X Y Z", "ABSOLUTE", "GALVO LASEROVERRIDE A OFF", "END PROGRAM", "",
    ])


def programs() -> dict[str, str]:
    """ The five test programs by name (without ``.pgm``), in step order. """

    texts = {name: axis_exercise_program(spec, title=name) for name, spec in SPECS.items()}
    texts[FULL_CIRCLE] = full_circle_program()
    return texts


def expected_duration_s(name: str) -> float:
    """ Expected run time of a test program at 1 mm/s (without acceleration). """

    if name == FULL_CIRCLE:
        return 2 * FULL_CIRCLE_Z_MM + 2 * math.pi * FULL_CIRCLE_RADIUS_MM
    return exercise_duration_s(SPECS[name])


def write(out: Path = PROGRAMS) -> list[Path]:
    """ Write the five programs as ASCII ``.pgm`` files.

    Parameters
    ----------
    out : Path
        Folder (created if missing).

    Returns
    -------
    list of Path
        The written files in step order.
    """

    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    files = []
    for name, text in programs().items():
        path = out / f"{name}.pgm"
        path.write_text(text, encoding="ascii", newline="\r\n")
        files.append(path)
    return files


def step_name(step: str) -> str:
    """ Full program name of a step ``T0`` .. ``T4`` (or the full name itself).

    Raises
    ------
    ValueError
        For an unknown step.
    """

    for name in programs():
        if step == name or name.startswith(f"{step}_"):
            return name
    raise ValueError(f"Unknown step {step!r}; use T0 .. T4.")


def _xyz_mm(controller) -> list[float]:
    point = controller.xyz
    return [float(point.X), float(point.Y), float(point.Z)]


def run_step(step: str, controller, *, out: Path, programs_dir: Path = PROGRAMS, backend: str = "real") -> dict:
    """ Run one test program on task 2 and store the result in ``out/result.json``.

    Parameters
    ----------
    step : str
        ``T0`` .. ``T4``.
    controller : Aerotech3200
        Connected controller.
    out : Path
        Result folder (created).
    programs_dir : Path
        Folder of the programs; they are (re)written there first, so the run uses the generator output.
    backend : {"real", "dummy"}
        Stored in the result.

    Returns
    -------
    dict
        ``step``, ``file``, ``backend``, ``start_mm``, ``end_mm``, ``deviation_um``, ``duration_s``,
        ``expected_s``, ``task_state``, ``axis_faults``, ``error``, ``time``.
    """

    from nanofactorysystem.devices.aerotech.health import axis_faults

    name = step_name(step)
    write(programs_dir)
    program = Path(programs_dir) / f"{name}.pgm"
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    result = {"step": name, "file": str(program), "backend": backend, "task": TASK,
              "time": datetime.datetime.now().isoformat(timespec="seconds"),
              "expected_s": round(expected_duration_s(name), 1), "error": None, "task_state": None}
    result["start_mm"] = _xyz_mm(controller)
    started = time.monotonic()
    task = None
    try:
        task = controller.run_program_as_task(program, task_id=TASK)
        task.wait_to_finish()
        result["task_state"] = getattr(task.task_state, "name", str(task.task_state))
        task.finish()
    except Exception as error:  # noqa: BLE001 - every failure is a result of the check
        result["error"] = f"{type(error).__name__}: {error}"
        if task is not None:
            try:
                task.abort()
            except Exception:  # noqa: BLE001 - the first error is the one to report
                pass
    result["duration_s"] = round(time.monotonic() - started, 1)
    result["end_mm"] = _xyz_mm(controller)
    result["deviation_um"] = round(1000 * math.dist(result["start_mm"], result["end_mm"]), 3)
    try:
        result["axis_faults"] = axis_faults(controller.api)
    except Exception as error:  # noqa: BLE001
        result["axis_faults"] = {"unreadable": str(error)}
    (out / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


def _ask(question: str) -> bool:
    return input(f"{question} Type yes to continue: ").strip().lower() == "yes"


def main(argv: Optional[list[str]] = None, *, confirm: Callable[[str], bool] = _ask):
    """ Command line: ``write [--out DIR]`` or ``run --step T0..T4 [--dry-run] [--out DIR] [--programs DIR]``.

    Returns
    -------
    list of Path or dict
        The written files (``write``) or the result (``run``); None if the run was not confirmed.
    """

    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    write_parser = commands.add_parser("write", help="write the five test programs")
    write_parser.add_argument("--out", type=Path, default=PROGRAMS)
    run_parser = commands.add_parser("run", help="run one test program on task 2")
    run_parser.add_argument("--step", required=True, choices=["T0", "T1", "T2", "T3", "T4"])
    run_parser.add_argument("--dry-run", action="store_true", help="simulated controller")
    run_parser.add_argument("--out", type=Path, default=None, help="result folder")
    run_parser.add_argument("--programs", type=Path, default=PROGRAMS, help="folder of the programs")
    args = parser.parse_args(argv)

    if args.command == "write":
        files = write(args.out)
        for file in files:
            print(file)
        return files

    name = step_name(args.step)
    out = args.out or RUNS / f"{name}_{datetime.datetime.now():%Y%m%d-%H%M%S}"
    from nanofactorysystem.devices.aerotech import Aerotech3200
    if args.dry_run:
        controller = Aerotech3200(dummy=True, program_dir=Path(out) / "exec")
        backend = "dummy"
    else:
        question = (f"REAL controller: {name} lifts Z and drives X/Y circles (laser off, "
                    f"about {expected_duration_s(name):.0f} s). Is the objective clear of the sample?")
        if not confirm(question):
            print("Not confirmed; nothing was run.")
            return None
        controller = Aerotech3200(program_dir=Path(out) / "exec")
        controller.connect()
        backend = "real"
    try:
        result = run_step(name, controller, out=out, programs_dir=args.programs, backend=backend)
    finally:
        controller.close()
    print(json.dumps(result, indent=2))
    return result


if __name__ == "__main__":
    main()
