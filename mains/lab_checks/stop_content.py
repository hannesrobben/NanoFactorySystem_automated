"""What a program contains up to the line where it stopped early (T176).

The early ends of the DOE experiment stop at the same line of a part (layer 68: ~16680, layer 69:
~68780) wherever the part starts in the layer. If something is counted from the program start, the
count up to the stop is the same for every early end, also across layers, and larger than what any
complete run contained. This script prints, for each ``program:line``, the bytes up to that line
and the number of statements of each kind (first word), so the counts can be compared.

Usage (``mains/`` as working directory)::

    python lab_checks/stop_content.py --experiment "C:\\...\\DOE_circle_V2-A_20261128-1302" ^
        program_surface_16bit.068.resume_from_83197.part01of40:16684 ^
        program_surface_16bit.069.resume_from_668711.part1of2:68784 ^
        program_surface_16bit.069.resume_from_737449.part1of3:29991

The program names and lines are those of ``early_end_report.py``; a complete run gives the counts a
program reached without stopping.
"""
import argparse
import re
from collections import Counter
from pathlib import Path

_WORD = re.compile(r"^\s*([$A-Za-z~][\w$\[\].~]*)")
_IFOV_BLOCK = re.compile(r"^\s*IFOV\s+(ON|OFF)", re.I)


def find_program(experiment: Path, stem: str) -> Path:
    """ Program file with this stem under ``structures/`` or ``resume/``. """

    for folder in (experiment / "structures", experiment / "resume"):
        for suffix in (".txt", ".pgm"):
            for path in folder.rglob(stem + suffix):
                return path
    raise FileNotFoundError(f"{stem}: no program file under {experiment}")


def content(path: Path, stop: int) -> tuple[int, int, Counter]:
    """ Bytes and statements (by first word) of lines 1..stop; also counts motion words A/B/X/Y/Z. """

    counts: Counter = Counter()
    size = 0
    with open(path, "rb") as f:
        for number, raw in enumerate(f, start=1):
            if number > stop:
                break
            size += len(raw)
            line = raw.decode(errors="replace").split("'", 1)[0]
            match = _WORD.match(line)
            if not match:
                continue
            word = match.group(1).upper()
            word = re.sub(r"\[\d+\]", "[]", word)
            counts[word] += 1
            if word in ("LINEAR", "RAPID", "G1", "G0", "CW", "CCW"):
                counts["(motion)"] += 1
    return stop, size, counts


def main(argv=None):
    parser = argparse.ArgumentParser(description="Bytes and statements of programs up to their stop line")
    parser.add_argument("--experiment", required=True)
    parser.add_argument("runs", nargs="+", help="program stem and line, e.g. program_x.068.part01of16:16670")
    options = parser.parse_args(argv)

    experiment = Path(options.experiment)
    results = []
    for item in options.runs:
        stem, _, line = item.rpartition(":")
        path = find_program(experiment, stem)
        results.append((stem, *content(path, int(line))))

    words = sorted({w for *_, counts in results for w in counts},
                   key=lambda w: -max(counts[w] for *_, counts in results))
    header = ["program", "line", "bytes"] + words
    rows = [[stem, str(line), str(size)] + [str(counts[w]) for w in words] for stem, line, size, counts in results]
    widths = [max(len(header[i]), *(len(r[i]) for r in rows)) for i in range(len(header))]
    for row in [header] + rows:
        print("  ".join(cell.rjust(widths[i]) if i else cell.ljust(widths[i]) for i, cell in enumerate(row)))


if __name__ == "__main__":
    main()
