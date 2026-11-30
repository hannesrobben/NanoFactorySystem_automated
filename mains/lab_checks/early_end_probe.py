"""Probe runs to find out why programs report "complete" before their last line (T176).

Two kinds of runs, both with the laser off; everything happens on task 1 like a print:

``part``       a real part, made dry: every ``GALVO LASEROVERRIDE`` set to OFF and ``$AO[0].A`` to 0;
               ``--feed-scale 0.5`` halves every feed rate. The stage moves to the structure and the
               objective to the print height of that layer, as in the print (the sample must not have
               been moved). Compare where it ends:
               - same line at half speed           -> a line/program limit
               - about the same time, fewer lines  -> something stops the task after a time
               - runs to the end dry               -> it depends on the laser or on the real print
               ``--no-critical`` comments out ``CRITICAL START``/``END`` (the whole layer is one
               critical section), ``--no-xy-line`` the legacy ``LINEAR X0 Y19`` before the setup:
               if the part then runs past the line where it stopped, that block is the cause.
               ``--comment-out WORD`` comments out every line starting with WORD (``LOOKAHEAD``,
               ``VELOCITY``, ...), to test header settings one by one; ``--replace OLD=NEW``
               replaces whole lines (``"WAIT MODE AUTO=WAIT MODE MOVEDONE"``).
               ``--from-line N`` keeps header and footer and starts the body behind line N (shift
               test): stops at the same original line -> a line there ends the program; runs about
               as many lines as before -> something is counted from the program start.
               ``--from-fraction 0.5`` does the same at a fraction of the program (parts of any size;
               a line behind the end of a part is refused with a clear message, T181).
``synthetic``  ``--seconds 120``: slow 2 µm galvo moves (A only), IFOV off, laser off, few lines. If
               this also ends after ~50 s, neither the program content nor IFOV is the cause.

Ctrl+C stops the probe on task 1 and removes it; a probe does not start while task 1 still runs a program
(T181).

After every run the task state and the axis faults are read before anything is acknowledged
(R0 hides faults otherwise), and the controller log is written next to the probe programs.

Usage (``mains/`` as working directory; the axes must be enabled and homed)::

    python lab_checks/early_end_probe.py part --file "...\\program_surface_16bit.068.resume_from_83197.part01of40.txt"
    python lab_checks/early_end_probe.py part --file "..." --feed-scale 0.5
    python lab_checks/early_end_probe.py part --file "..." --no-critical
    python lab_checks/early_end_probe.py part --file "..." --no-xy-line
    python lab_checks/early_end_probe.py synthetic --seconds 120
    (add --repeat 3 to run the same program several times)
"""
import argparse
import datetime
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

_GATE = re.compile(r"^(\s*GALVO\s+LASEROVERRIDE\s+\w+\s+)(\w+)(.*)$", re.IGNORECASE)
_POWER = re.compile(r"^(\s*\$AO\[0\]\.A\s*=\s*)(.+)$", re.IGNORECASE)
_FEED = re.compile(r"(?<![A-Z$])F(-?\d+(?:\.\d*)?)", re.IGNORECASE)
_FEED_LINE = re.compile(r"^(\s*[A-Z]?F)(-?\d+(?:\.\d*)?)(\s*)$", re.IGNORECASE)  # F5, AF5, BF5, ZF1
_MOTION = re.compile(r"^\s*(RAPID|LINEAR|G0|G1)\b", re.IGNORECASE)
_CRITICAL = re.compile(r"^\s*CRITICAL\s+(START|END)\b", re.IGNORECASE)
_SETUP = re.compile(r"^\s*(CRITICAL\s+START|LOOKAHEAD)\b", re.IGNORECASE)
_XY_MOVE = re.compile(r"^\s*(RAPID|LINEAR|G0|G1)\b.*\b[XY]-?\d", re.IGNORECASE)


def dry_program(lines: list[str], feed_scale: float = 1.0, *, no_critical: bool = False,
                no_xy_line: bool = False, comment_out: tuple = (),
                replace: tuple = ()) -> tuple[list[str], dict]:
    """ A copy of a program with the laser off: gate lines OFF, ``$AO[0].A`` 0, feed rates scaled.

    Parameters
    ----------
    lines : list of str
        Program lines.
    feed_scale : float
        Factor for every feed rate (``F`` words on motion lines and the lines ``F5``, ``AF5``, ``BF5``, ``ZF1``).
    no_critical : bool
        Comment out ``CRITICAL START`` / ``CRITICAL END`` (the whole layer is one critical section).
    no_xy_line : bool
        Comment out the stage moves in X/Y before ``CRITICAL START`` / ``LOOKAHEAD`` (the legacy
        ``LINEAR X0 Y19`` line at the top of every layer program).
    comment_out : tuple of str
        Comment out every line that starts with one of these words (case-insensitive), e.g.
        ``"LOOKAHEAD"`` or ``"VELOCITY"``; never a gate line.
    replace : tuple of (str, str)
        Replace every line that equals the first text (case- and space-insensitive) by the second,
        e.g. ``("WAIT MODE AUTO", "WAIT MODE MOVEDONE")``.

    Returns
    -------
    (list of str, dict)
        The dry program and what was changed (counts).
    """

    out, info = [], {"gate_lines": 0, "power_lines": 0, "feed_words": 0, "critical_lines": 0, "xy_lines": 0,
                       "commented_lines": 0, "replaced_lines": 0}
    prefixes = tuple(word.strip().upper() for word in comment_out if word.strip())

    def norm(text: str) -> str:
        return " ".join(text.split()).upper()

    replacements = {norm(old): new.strip() for old, new in replace}
    in_header = True
    for line in lines:
        if _SETUP.match(line):
            in_header = False
        gate = _GATE.match(line)
        if replacements and norm(line) in replacements:
            line = replacements[norm(line)]
            info["replaced_lines"] += 1
        elif prefixes and not gate and line.strip().upper().startswith(prefixes):
            line = "' (probe) " + line.strip()
            info["commented_lines"] += 1
        elif no_critical and _CRITICAL.match(line):
            line = "' (probe) " + line.strip()
            info["critical_lines"] += 1
        elif no_xy_line and in_header and _XY_MOVE.match(line):
            line = "' (probe) " + line.strip()
            info["xy_lines"] += 1
        elif gate:
            line = f"{gate.group(1)}OFF{gate.group(3)}"
            info["gate_lines"] += 1
        elif _POWER.match(line):
            line = _POWER.sub(r"\g<1>0", line)
            info["power_lines"] += 1
        elif feed_scale != 1.0 and (feed := _FEED_LINE.match(line)):
            line = f"{feed.group(1)}{float(feed.group(2)) * feed_scale:.6g}{feed.group(3)}"
            info["feed_words"] += 1
        elif feed_scale != 1.0 and _MOTION.match(line):
            def scale(match):
                info["feed_words"] += 1
                return f"F{float(match.group(1)) * feed_scale:.6g}"
            line = _FEED.sub(scale, line)
        out.append(line)
    if info["gate_lines"] == 0:
        raise ValueError("The program has no GALVO LASEROVERRIDE line: it cannot be made dry safely")
    return out, info


def from_line(lines: list[str], line: int) -> tuple[list[str], int]:
    """ The program with its header and footer but the body only from the first ``RAPID`` behind ``line``.

    Shift test: if the shortened program stops at the same *content* as the full one, a line there
    ends the program; if it runs about as many lines as before from its start, something is counted.

    Parameters
    ----------
    lines : list of str
        Program lines (a layer program, a part or a continued program).
    line : int
        1-based line; the body continues at the first full ``RAPID`` behind it.

    Returns
    -------
    (list of str, int)
        The shortened program and the offset: original line = line of the shortened program + offset
        (for body lines).

    Raises
    ------
    ValueError
        If no ``RAPID`` is left behind ``line`` (e.g. ``line`` beyond the end of a short part; the parts
        of DOE_circle_V2 have 30 000 lines, T181).
    """

    from nanofactorysystem.resume_layer import LayerCompleteError, plan_from_stop

    try:
        plan = plan_from_stop(lines, line - 1, margin_lines=0)
    except LayerCompleteError as error:
        raise ValueError(f"nothing to run behind line {line}: the program has {len(lines)} lines and no RAPID "
                         f"behind that line (use --from-fraction for parts of different sizes)") from error
    out = lines[:plan.header_end] + lines[plan.resume_index:plan.footer_start] + lines[plan.footer_start:]
    return out, plan.resume_index - plan.header_end


def fraction_line(lines: list[str], fraction: float) -> int:
    """ 1-based line at ``fraction`` (0 < fraction < 1) of a program, for ``--from-fraction``. """

    if not 0.0 < fraction < 1.0:
        raise ValueError(f"--from-fraction must be between 0 and 1, not {fraction}")
    return max(1, int(len(lines) * fraction))


def synthetic_program(seconds: float, step_mm: float = 0.002, move_s: float = 1.0) -> list[str]:
    """ Slow back-and-forth galvo moves in A with the laser off, ``seconds`` long, IFOV off. """

    feed = step_mm / move_s
    moves = max(2, int(round(seconds / move_s)))
    lines = ["' Early-end probe (T176): slow galvo moves, laser off, IFOV off", "IFOV OFF", "ABSOLUTE",
             "GALVO LASEROVERRIDE A OFF", "$AO[0].A=0", "RAPID A0 B0"]
    for k in range(moves):
        lines.append(f"LINEAR A{step_mm if k % 2 == 0 else 0:g} F{feed:g}")
    lines += ["RAPID A0 B0", "END PROGRAM"]
    return lines


def _ifov_off(controller, folder: Path) -> None:
    program = folder / "ifov_off.pgm"
    program.write_text("' IFOV off before a probe (T176)\nIFOV OFF\nEND PROGRAM\n")
    task = controller.run_program_as_task(program, task_id=1)
    task.wait_to_finish()
    task.finish()


def run_probe(controller, program: Path, total: int, offset: int = 0) -> str:
    """ Run one probe program on task 1 and describe how it ended (state and faults read first). """

    from nanofactorysystem.aerobasic.ascii import AerotechError
    from nanofactorysystem.devices.aerotech.health import controller_health

    started = time.time()
    task = controller.run_program_as_task(program, task_id=1)
    outcome = "complete"
    try:
        task.wait_to_finish(stall_timeout=1200.0)
    except AerotechError as error:
        outcome = f"FAILED: {error}"
    except BaseException:
        # Ctrl+C: stop the probe and remove it, otherwise it keeps task 1 busy and stays added (T181)
        try:
            task.abort()
            print(f"\n{program.name} stopped on task 1 and removed.")
        except Exception as error:  # noqa: BLE001 - the interrupt is the one to report
            print(f"\nCould not stop {program.name} on task 1 ({error}): run  python controller_health.py --r0")
        raise
    elapsed = time.time() - started
    line = task.current_line
    state = controller_health(controller.api, tasks=(1,), check_processes=True)  # before anything is acknowledged
    try:
        task.finish() if outcome == "complete" else task.abort()
    except AerotechError as error:
        outcome += f" (clean-up: {error})"
    rate = f"{int(line) / elapsed:.0f} lines/s" if elapsed > 0 and line else "-"
    original = f" (original line {int(line) + offset})" if offset and line else ""
    return (f"{program.name}: {outcome}\n  line {line}{original} of {total} after {elapsed:.1f} s ({rate})\n"
            f"  state right after the run (nothing acknowledged yet):\n  " + state.text().replace("\n", "\n  "))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Probe runs (laser off) to find the cause of early ends")
    parser.add_argument("kind", choices=("part", "synthetic"))
    parser.add_argument("--file", help="part: the program part to run dry")
    parser.add_argument("--feed-scale", type=float, default=1.0, help="part: factor for every feed rate")
    parser.add_argument("--no-critical", action="store_true",
                        help="part: comment out CRITICAL START / CRITICAL END (one critical section per layer)")
    parser.add_argument("--no-xy-line", action="store_true",
                        help="part: comment out the X/Y stage move before the setup (legacy LINEAR X0 Y19)")
    parser.add_argument("--comment-out", action="append", default=[], metavar="WORD",
                        help="part: comment out every line starting with WORD, e.g. LOOKAHEAD or VELOCITY "
                             "(repeatable)")
    parser.add_argument("--replace", action="append", default=[], metavar="OLD=NEW",
                        help='part: replace every line equal to OLD by NEW, e.g. '
                             '"WAIT MODE AUTO=WAIT MODE MOVEDONE" (repeatable)')
    parser.add_argument("--from-line", type=int, default=0,
                        help="part: keep header and footer, start the body at the first RAPID behind this line "
                             "(shift test: same content or same count?)")
    parser.add_argument("--from-fraction", type=float, default=0.0,
                        help="part: like --from-line, at this fraction of the program (e.g. 0.5: the second half; "
                             "works for parts of any size)")
    parser.add_argument("--seconds", type=float, default=120.0, help="synthetic: duration of the program")
    parser.add_argument("--repeat", type=int, default=1, help="run the same program this many times")
    parser.add_argument("--out", default=None, help="folder for the probe programs and the log "
                                                    "(default: ~/nfs_probe/<time>)")
    options = parser.parse_args(argv)
    if any("=" not in item for item in options.replace):
        parser.error("--replace needs OLD=NEW, e.g. \"WAIT MODE AUTO=WAIT MODE MOVEDONE\"")

    folder = Path(options.out) if options.out else Path.home() / "nfs_probe" / f"{datetime.datetime.now():%Y%m%d-%H%M%S}"
    folder.mkdir(parents=True, exist_ok=True)
    offset = 0
    if options.kind == "part":
        if not options.file:
            raise SystemExit("part needs --file")
        source = Path(options.file)
        lines = source.read_text().splitlines()
        if options.from_fraction:
            try:
                options.from_line = fraction_line(lines, options.from_fraction)
            except ValueError as error:
                parser.error(str(error))
        if options.from_line:
            try:
                lines, offset = from_line(lines, options.from_line)
            except ValueError as error:
                raise SystemExit(f"{source.name}: {error}. Not started.")
            print(f"Shortened copy: the body continues at the first RAPID behind original line {options.from_line}; "
                  f"original line = probe line + {offset} (body lines)")
        lines, info = dry_program(lines, options.feed_scale,
                                  no_critical=options.no_critical, no_xy_line=options.no_xy_line,
                                  comment_out=tuple(options.comment_out),
                                  replace=tuple(tuple(item.split("=", 1)) for item in options.replace))
        tags = "".join(tag for tag, on in (("_nocritical", options.no_critical), ("_noxy", options.no_xy_line),
                                           (f"_from{options.from_line}", bool(options.from_line)),
                                           ("_no" + "_".join(w.lower() for w in options.comment_out),
                                            bool(options.comment_out)),
                                           ("_replaced", bool(options.replace))) if on)
        program = folder / f"probe_dry_x{options.feed_scale:g}{tags}_{source.stem}.pgm"
        print(f"Dry copy of {source.name}: {info['gate_lines']} gate line(s) OFF, {info['power_lines']} power line(s) "
              f"0, {info['feed_words']} feed rate(s) x{options.feed_scale:g}, {info['critical_lines']} CRITICAL "
              f"line(s), {info['xy_lines']} X/Y header move(s) and {info['commented_lines']} line(s) of "
              f"{options.comment_out or '-'} commented out, {info['replaced_lines']} line(s) replaced")
        print("The stage moves to the structure and the objective to the print height of this layer (laser off).")
    else:
        lines = synthetic_program(options.seconds)
        program = folder / f"probe_synthetic_{options.seconds:g}s.pgm"
        print(f"Synthetic program: {len(lines)} lines, about {options.seconds:g} s of 2 um galvo moves in A, laser off")
    program.write_text("\n".join(lines) + "\n")
    total = max(i for i, line in enumerate(lines, start=1) if line.strip())

    from nanofactorysystem.devices.aerotech import Aerotech3200
    from nanofactorysystem.devices.aerotech.health import controller_health

    controller = Aerotech3200()
    controller.connect()
    try:
        report = controller_health(controller.api, tasks=(1,))
        print(report.text())
        if report.tasks.get(1) in ("program_running", "program_paused"):
            raise SystemExit("Task 1 is still running a program (an earlier probe stopped with Ctrl+C, or a print?). "
                             "If it is a probe: python controller_health.py --r0, then try again. Not started.")
        if not report.ok:
            raise SystemExit("The controller is not ready (see above): enable and home every axis, then try again.")
        if input(f"Run {program.name} {options.repeat} time(s) on task 1 now? Type yes: ").strip().lower() != "yes":
            raise SystemExit("Not started.")
        for k in range(1, options.repeat + 1):
            _ifov_off(controller, folder)
            print(f"Run {k} of {options.repeat}:")
            print(run_probe(controller, program, total, offset))
    finally:
        try:
            controller.close()
        finally:
            log = folder / "A3200_probe.log"
            log.write_text(controller.command_log())
            print(f"Controller log: {log}")


if __name__ == "__main__":
    main()
