"""Report every program run of an experiment from its controller logs: duration, last line, how it ended (T176).

Reads the sessions of ``experiment.h5`` and the ``resume/A3200*.log`` files, needs no hardware and
changes nothing. It answers what the early ends ("complete" before the last line) have in common:

- the same duration (e.g. always ~50 s)    -> something stops the task after a time
- the same line number in every layer      -> a limit of the program/loader
- the same line number per layer only      -> compare the line rates: a time limit gives that too

Usage (``mains/`` as working directory)::

    python lab_checks/early_end_report.py --experiment "C:\\...\\DOE_circle_V2-A_20261128-1302"
    python lab_checks/early_end_report.py --experiment "..." --csv runs.csv
"""
import argparse
import csv
import datetime
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from nanofactorysystem.devices.aerotech.run_report import (classify, mark_continued, program_runs,  # noqa: E402
                                                           summarise_early_ends)
from nanofactorysystem.resume_layer import controller_logs  # noqa: E402


def program_files(experiment: Path) -> dict[str, Path]:
    """ Program files of the experiment by stem (layer programs, parts, continued programs and their parts). """

    found = {}
    for folder in (experiment / "structures", experiment / "resume"):
        if folder.is_dir():
            for path in folder.rglob("*.txt"):
                found.setdefault(path.stem, path)
            for path in folder.rglob("*.pgm"):
                found.setdefault(path.stem, path)
    return found


def last_statement_line(path: Path) -> int:
    """ 1-based number of the last non-empty line (the line a complete program reports last). """

    last = 0
    with open(path) as f:
        for number, line in enumerate(f, start=1):
            if line.strip():
                last = number
    return last


def main(argv=None):
    parser = argparse.ArgumentParser(description="Program runs of an experiment from its controller logs")
    parser.add_argument("--experiment", required=True, help="experiment folder (with experiment.h5)")
    parser.add_argument("--csv", default=None, help="also write the table to this CSV file")
    parser.add_argument("--all", action="store_true", help="also list the small helper programs (ifov_off, ...)")
    options = parser.parse_args(argv)

    experiment = Path(options.experiment)
    files = program_files(experiment)
    lengths: dict[str, int] = {}
    rows = []
    seen: set = set()
    for source, text in controller_logs(experiment):
        runs = program_runs(text, source)
        for run in runs:
            if run.stem in files and run.stem not in lengths:
                lengths[run.stem] = last_statement_line(files[run.stem])
        kinds = mark_continued(runs, [classify(run, lengths.get(run.stem)) for run in runs])
        for run, kind in zip(runs, kinds):
            if not (run.stem.startswith("program_") or options.all):  # helper programs: ifov_off, probes, z-line
                continue
            key = (run.stem, run.started_at)
            if key in seen:  # a continuation run is in its session log and in resume/A3200_<time>.log
                continue
            seen.add(key)
            rows.append((run, kind))

    table = []
    for run, kind in rows:
        started = datetime.datetime.fromtimestamp(run.started_at) if run.started_at else None
        table.append({
            "started": started.strftime("%Y-%m-%d %H:%M:%S") if started else "",
            "program": run.stem, "end": kind,
            "duration_s": f"{run.duration_s:.1f}" if run.duration_s is not None else "",
            "last_line": run.last_line, "lines": lengths.get(run.stem, ""),
            "lines_per_s": f"{run.lines_per_s:.0f}" if run.lines_per_s else "",
            "log": run.source,
        })
    widths = {key: max(len(key), *(len(str(r[key])) for r in table)) for key in table[0]} if table else {}
    columns = ["started", "duration_s", "last_line", "lines", "lines_per_s", "end", "program"]
    if table:
        print("  ".join(key.ljust(widths[key]) for key in columns))
        for r in table:
            mark = "  <--" if r["end"] in ("early end", "error") else ""
            print("  ".join(str(r[key]).ljust(widths[key]) for key in columns) + mark)
    print()
    for line in summarise_early_ends(rows):
        print(line)
    if options.csv:
        with open(options.csv, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(table[0]) if table else columns)
            writer.writeheader()
            writer.writerows(table)
        print(f"Table written to {options.csv}")


if __name__ == "__main__":
    main()
