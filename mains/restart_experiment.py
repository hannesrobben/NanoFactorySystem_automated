"""Restart an aborted or stopped experiment on the lab PC: the single entry point after any print error.

Run it with the experiment folder (the one containing experiment.h5, or experiment_dictionary.json
and structures.json in folders written before the experiment file existed)::

    python restart_experiment.py --experiment "C:\\...\\DOE_circle_V2-A_20261128-1302"
    python restart_experiment.py --experiment "..." --part-lines 30000 --max-continuations 5

Parameters and progress are read from the experiment file; an old folder is imported into a new
experiment file first. The experiment keeps its UUID. Every layer that was not printed in an
earlier run is printed, also after several aborts.

A layer that stopped in the middle (early end, task error, abort) is continued behind the furthest
point any earlier run reached, so nothing is exposed twice (T178). The stop comes from the
experiment file or from the controller logs of every session (including runs of
``resume_layer.py``), and from the print journal ``print_journal.jsonl`` (T182): after a crash of the
PC, a killed process or Ctrl+C, the part that was running counts as printed up to its end, so the
layer goes on behind it (a gap is possible, never a double exposure). While printing, a layer that stops again is continued in the same run as soon
as the controller is healthy after recovery R0/R1 (at most ``--max-continuations`` times per
layer); IFOV is switched off first. Only if the controller stays unhealthy (e.g. an axis disabled)
does printing stop; fix the cause and run this script again.

Command-line options (``python restart_experiment.py --help`` prints the same)::

    --experiment PATH         experiment folder (with experiment.h5); required
    --loader NAME             "library" (default since 2026-11-30: compiled through the A3200 C
                              library, parts from the memory budget) or "ascii" (PROGRAM LOAD over
                              the ASCII interface, the path before T129)
    --part-lines N            maximum lines per program part (default: from the memory budget for
                              the library loader, 30000 for the ASCII loader; 0: the experiment's
                              default). It may differ from the earlier runs: where a layer stopped
                              is read from the part files themselves.
    --max-continuations N     how often a layer that stops is continued in the same run
                              (default 5; 0: never, printing stops at the first stop instead)
    --from-start              print failed layers again from their start (the behaviour before
                              T178, double exposure), e.g. for structures whose programs switch the
                              laser in their body and cannot be continued
    --no-mail                 do not mail the operator on error or completion (T206; default: as
                              configured in the "notify" section of nanofactory.json)
    --continue-on-failure     if a layer can neither be finished nor continued, go on with the next
                              layer instead of stopping (leaves the layer for reprint_layers)

Examples::

    python restart_experiment.py --experiment "C:\\...\\DOE_circle_V2-A_20261128-1302"
    python restart_experiment.py --experiment "..." --part-lines 20000 --max-continuations 3
    python restart_experiment.py --experiment "..." --from-start
"""
import argparse
from pathlib import Path

from nanofactorysystem.experiment import Experiment
from nanofactorysystem.notify import notify_run, resolve_notifier

DEFAULT_PART_LINES = 30000  # ASCII loader: 80 000-line parts ended early on 2026-11-29, 30 000-line parts ran (T176)


def restart(path, backend=None, notify=None, **options):
    """ Resume printing the experiment stored in ``path``.

    Parameters
    ----------
    path : str or Path
        Experiment folder.
    backend : optional
        ``None`` for the lab hardware, ``"dummy"`` or a ``DummyBackend`` for a dry run.
    notify : None, bool or Notifier, optional
        Mail to the operator on error and on completion (T206); None: from the configuration on the lab hardware.
    **options
        Passed to :class:`Experiment` (e.g. ``max_program_lines``, ``max_layer_continuations``,
        ``continue_failed_layers``).
    """

    parameters = Experiment.parameters_from_dictionary(path)
    notifier = resolve_notifier(notify, str(parameters.get("user", "")), backend=backend)
    with notify_run(notifier, "restart", Path(path).name) as report:
        report.add_folder(Path(path))
        with Experiment(**parameters, backend=backend, **options) as experiment:
            experiment.restart_experiment()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Restart a stopped experiment; continues stopped layers behind "
                                                 "their stop without exposing anything twice")
    parser.add_argument("--experiment", required=True, help="experiment folder (with experiment.h5)")
    parser.add_argument("--loader", choices=["library", "ascii"], default="library",
                        help="how layer programs are loaded (default library; ascii: PROGRAM LOAD over the ASCII "
                             "interface)")
    parser.add_argument("--part-lines", type=int, default=None,
                        help=f"maximum lines per program part (default: from the memory budget for the library "
                             f"loader, {DEFAULT_PART_LINES} for the ASCII loader; 0: the experiment's default)")
    parser.add_argument("--max-continuations", type=int, default=5,
                        help="how often a layer that stops is continued in the same run (0: never, stop instead)")
    parser.add_argument("--from-start", action="store_true",
                        help="print failed layers again from their start (double exposure; behaviour before T178)")
    parser.add_argument("--continue-on-failure", action="store_true",
                        help="go on with the next layer when a layer cannot be continued (leaves gaps for "
                             "reprint_layers); default: stop")
    parser.add_argument("--no-mail", action="store_true",
                        help="do not mail the operator on error or completion (T206; default: as configured)")
    options = parser.parse_args(argv)
    part_lines = options.part_lines
    if part_lines is None:
        part_lines = DEFAULT_PART_LINES if options.loader == "ascii" else 0
    restart(options.experiment,
            program_loader=options.loader,
            max_program_lines=part_lines or "auto",
            max_layer_continuations=options.max_continuations,
            continue_failed_layers=not options.from_start,
            stop_on_failure=not options.continue_on_failure,
            notify=False if options.no_mail else None)


if __name__ == "__main__":
    main()
