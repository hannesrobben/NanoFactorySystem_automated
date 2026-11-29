"""Continue a layer that stopped in the middle, without exposing its printed part twice (T170).

Case of 2026-11-28: layer 69 of ``surface_16bit`` stopped in part 6 of 11 after an axis fault of X.
``restart_experiment.py`` would print layer 69 again from its start, which exposes about 419 000
already written lines a second time. This script continues the layer behind the point where it stopped:

1. ``plan`` (no hardware): reads every controller command log of the layer (the sessions in the
   experiment file and the ``A3200*.log`` files that earlier ``run`` calls wrote to ``resume/``), finds
   the part that stopped and the last program line the controller reported, maps it to the layer
   program (also through an earlier continued program) and takes the stop furthest into the layer.
   It writes the rest of the layer to ``<experiment>/resume/``:
   ``<layer>.resume_from_<line>.txt`` (whole program) and ``split/`` (parts of at most 80 000 lines,
   each with the full layer setup, as the normal print). Prints what was printed and what is skipped.
2. ``run``: checks the controller (every axis enabled and homed, task 1 not in error), asks, runs the
   parts on task 1 one after another and then records the layer as printed in the experiment file.
   Its controller log goes to ``resume/A3200_<time>.log`` and into the experiment file in any case,
   so if it stops again, ``plan`` and ``run`` simply continue behind the new stop.
3. ``mark``: only records the layer as printed (if you ran the parts yourself, e.g. in the Femtika
   software). After ``run`` or ``mark``, ``restart_experiment.py`` continues with the next layer.

Why nothing is exposed twice: the controller cannot execute a line it has not read, so the stage is
never ahead of the reported line. The rest starts at the first laser-off move (``RAPID``) behind the
reported line plus ``--margin-lines`` (default 1). If the lookahead was ahead of the motion, a short
piece stays unexposed (a gap), never a double exposure. ``--next-column`` also skips the rest of the
hatch line in which the fault happened (about 100 lines, one 0.25 µm line).

Before ``run``: the sample has not been moved since the original print (the program holds the absolute
coordinates of its plane fit), all axes are enabled and homed (homing does not change the absolute
coordinates), and nothing else runs on the controller.

Usage (``mains/`` as working directory)::

    python resume_layer.py plan --experiment "C:\\...\\DOE_circle_V2-A_20261128-1302"
    python resume_layer.py run  --experiment "C:\\...\\DOE_circle_V2-A_20261128-1302"
    python resume_layer.py mark --experiment "C:\\...\\DOE_circle_V2-A_20261128-1302"
    python restart_experiment.py ...      # continues with layer 68

Options: ``--next-column``, ``--margin-lines N``, ``--part-line N`` (instead of the line from the log),
``--part-lines N`` (size of the parts of the rest written now, e.g. 30000; ``--max-lines`` stays the size of
the original split; the size is written into the rest program, so a later stop in it is mapped correctly),
``--stem program_surface_16bit.069.part06of11`` (instead of the last part loaded in the log),
``--dry-run`` (``run`` on the simulated controller, the experiment file is not changed).
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from nanofactorysystem.aerobasic.programs.split import MAX_PROGRAM_LINES  # noqa: E402
from nanofactorysystem.resume_layer import (find_layer_stop, mark_layer_printed, plan_from_stop,  # noqa: E402
                                            write_resume_program)


def controller_logs(experiment: Path) -> list[tuple[str, str]]:
    """ Every controller log of the experiment: the sessions of the experiment file and the
    ``A3200*.log`` files of earlier ``run`` calls in ``resume/``. """

    from nanofactorysystem.storage import ExperimentStore

    logs = ExperimentStore.open(experiment).read_logs("a3200")
    found = [(f"session {session}", logs[session]) for session in sorted(logs)]
    resume = experiment / "resume"
    if resume.is_dir():
        found += [(str(path), path.read_text()) for path in sorted(resume.rglob("A3200*.log"))]
    return found


def make_plan(options):
    """ Find the stop, write the rest of the layer and print a summary. Returns everything ``run`` needs. """

    experiment = Path(options.experiment)
    try:
        stop, stops = find_layer_stop(experiment, controller_logs(experiment), stem=options.stem,
                                      part_line=options.part_line, max_lines=options.max_lines)
    except ValueError as error:
        raise SystemExit(f"{error} ({experiment / 'experiment.h5'}, {experiment / 'resume'})")
    layer_path = stop.origin.layer_path
    lines = layer_path.read_text().splitlines()
    for s in stops:
        mark = "->" if s is stop else "  "
        print(f"{mark} {s.source}: {s.point.stem} stopped on task {s.point.task_id}; last reported line "
              f"{s.point.last_line} (error state at line {s.point.error_line}) = layer line {s.stop_index + 1}")
    print(f"Used: {stop.point.stem}, line {stop.part_line} = layer line {stop.stop_index + 1} "
          f"(the stop furthest into the layer)")
    plan = plan_from_stop(lines, stop.stop_index, margin_lines=options.margin_lines, next_column=options.next_column)
    program, parts = write_resume_program(lines, plan, experiment / "resume", layer_path.name,
                                          max_lines=options.part_lines or options.max_lines)
    structure = layer_path.parent.parent.name
    layer_id = int(layer_path.name.split(".")[-2])
    print(f"Layer program {layer_path.name}: {plan.layer_lines} lines, body {plan.header_end + 1}-{plan.footer_start}")
    print(f"  printed (not written again): body lines {plan.header_end + 1}-{plan.stop_index + 1} "
          f"({plan.printed_body_lines} lines), stop line: {lines[plan.stop_index]}")
    print(f"  skipped (never written):     {plan.skipped_lines} lines")
    print(f"  rest from line {plan.resume_index + 1}: {lines[plan.resume_index]} ({plan.remaining_body_lines} lines)")
    print(f"Rest of the layer: {program}")
    for p in parts:
        print(f"  part: {p}")
    note = (f"Rest of layer {layer_id} of {structure} after the stop of {stop.point.stem} ({stop.source}, reported "
            f"line {stop.part_line}): layer lines {plan.resume_index + 1}-{plan.footer_start} printed from "
            f"{program.name}; lines {plan.stop_index + 2}-{plan.resume_index} skipped (T170)")
    return experiment, structure, layer_id, parts, note


def store_log(experiment: Path, text: str, dry_run: bool) -> Path:
    """ Keep the controller log of a run: ``resume/A3200_<time>.log`` and a session of the experiment file.

    A dry run writes ``resume/dry_run_A3200.log`` only, which ``plan`` does not read.
    """

    import datetime

    resume = experiment / "resume"
    resume.mkdir(parents=True, exist_ok=True)
    if dry_run:
        path = resume / "dry_run_A3200.log"
        path.write_text(text)
        return path
    path = resume / f"A3200_{datetime.datetime.now():%Y%m%d-%H%M%S}.log"
    path.write_text(text)
    try:
        from nanofactorysystem.storage import ExperimentStore

        store = ExperimentStore.open(experiment)
        store.begin_session("resume")
        try:
            store.write_log("a3200", text)
        finally:
            store.end_session("finished")
    except Exception as error:  # the file in resume/ is enough for plan; never hide the run's own error
        print(f"The controller log could not be stored in the experiment file ({error}); it is in {path}")
    return path


def switch_ifov_off(controller, folder: Path) -> None:
    """ Run ``IFOV OFF`` as a program on task 1 before the first part (T173).

    A layer program sends ``LINEAR X.. Y..`` in line 4, before its own ``IFOV OFF``. A program that ended
    early (2026-11-29: "complete" at line 68780 of 79991) never ran its footer and left IFOV on, and the next
    part stopped at that line with task error 229. Switching IFOV off does not move anything.
    """

    program = Path(folder) / "ifov_off.pgm"
    program.write_text("' Switch IFOV off on task 1 before a continued layer (T173)\nIFOV OFF\nEND PROGRAM\n")
    print("IFOV OFF on task 1")
    task = controller.run_program_as_task(program, task_id=1)
    task.wait_to_finish()
    task.finish()


def run_parts(experiment: Path, parts, dry_run: bool) -> None:
    """ Check the controller, ask, and run the parts on task 1 one after another. """

    from nanofactorysystem.aerobasic.ascii import AerotechError
    from nanofactorysystem.devices.aerotech import Aerotech3200
    from nanofactorysystem.devices.aerotech.health import controller_health

    if dry_run:
        from nanofactorysystem.backends.dummy import FakeA3200Transport, SimulatedWorld
        transport = FakeA3200Transport(SimulatedWorld(seed=0))
        controller = Aerotech3200(transport_factory=lambda: transport, program_dir=Path(parts[0]).parent)
    else:
        controller = Aerotech3200()
    controller.connect()
    try:
        report = controller_health(controller.api, tasks=(1,), check_processes=not dry_run)
        print(report.text())
        if not report.ok:
            raise SystemExit("The controller is not ready (see above): enable and home every axis, then try again.")
        if not dry_run and input(f"Run {len(parts)} part(s) on task 1 now? Type yes: ").strip().lower() != "yes":
            raise SystemExit("Not started.")
        switch_ifov_off(controller, Path(parts[0]).parent)
        for k, part in enumerate(parts, start=1):
            print(f"Part {k} of {len(parts)}: {Path(part).name}")
            task = controller.run_program_as_task(part, task_id=1)
            try:
                task.wait_to_finish()
                task.finish()
            except AerotechError:
                task.abort()
                print(f"Part {k} failed. The layer is NOT recorded as printed. Fix the cause, then run 'plan' "
                      f"again: it reads the log of this run and continues behind the new stop.")
                raise
    finally:
        try:
            controller.close()
        finally:
            print(f"Controller log of this run: {store_log(experiment, controller.command_log(), dry_run)}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Continue a stopped layer without exposing its printed part twice")
    parser.add_argument("action", choices=("plan", "run", "mark"))
    parser.add_argument("--experiment", required=True, help="experiment folder (with experiment.h5)")
    parser.add_argument("--stem", default=None, help="part that stopped (default: last part loaded in the log)")
    parser.add_argument("--part-line", type=int, default=None, help="reported line instead of the one in the log")
    parser.add_argument("--margin-lines", type=int, default=1, help="lines skipped behind the stop in any case")
    parser.add_argument("--next-column", action="store_true", help="also skip the rest of the hatch line")
    parser.add_argument("--max-lines", type=int, default=MAX_PROGRAM_LINES, help="part size of the original split")
    parser.add_argument("--part-lines", type=int, default=None,
                        help="part size of the rest written now (default: --max-lines); stored in the rest program")
    parser.add_argument("--dry-run", action="store_true", help="run on the simulated controller, file unchanged")
    options = parser.parse_args(argv)

    experiment, structure, layer_id, parts, note = make_plan(options)
    if options.action == "plan":
        print("Nothing was run. Check the lines above, then use 'run' (or 'mark' after running the parts yourself).")
        return
    if options.action == "run":
        run_parts(experiment, parts, options.dry_run)
    if options.dry_run:
        print("Dry run: the experiment file is not changed.")
        return
    session = mark_layer_printed(experiment, structure, layer_id, note)
    print(f"Layer {layer_id} of {structure} recorded as printed (session {session}). "
          f"restart_experiment.py continues with the next layer.")


if __name__ == "__main__":
    main()
