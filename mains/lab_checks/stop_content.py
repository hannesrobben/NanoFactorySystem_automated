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
program reached without stopping. A second table gives path figures (A/B path length, exposed length,
moves shorter than 1 µm, direction reversals, rows, distinct numbers, A/B range) for a counter that is
not a plain statement count.
"""
import argparse
import re
from collections import Counter
from pathlib import Path

_WORD = re.compile(r"^\s*([$A-Za-z~][\w$\[\].~]*)")
_IFOV_BLOCK = re.compile(r"^\s*IFOV\s+(ON|OFF)", re.I)
_MOVE = re.compile(r"^\s*(RAPID|LINEAR|G0|G1)\b(?P<args>[^']*)", re.I)
_AXIS = re.compile(r"\b([ABXYZ])\s*(-?\d+(?:\.\d*)?)", re.I)
_NUMBER = re.compile(r"-?\d+\.\d+")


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


def geometry(path: Path, stop: int) -> dict:
    """ Path figures of lines 1..stop (absolute A/B moves, mm): what a time-free counter could sum up.

    Returns
    -------
    dict
        ``path_mm`` (A/B length of all moves), ``exposed_mm`` (LINEAR only), ``short_linear`` (LINEAR moves
        shorter than 1 µm), ``reversals`` (sign changes of the A step between moves), ``rows`` (distinct B
        values), ``distinct_numbers`` (distinct decimal literals), ``a_range_mm`` and ``b_range_mm``.
    """

    position: dict = {}
    figures = {"path_mm": 0.0, "exposed_mm": 0.0, "short_linear": 0, "reversals": 0}
    rows, numbers, a_values, b_values = set(), set(), [], []
    last_step = 0.0
    with open(path, errors="replace") as f:
        for number, line in enumerate(f, start=1):
            if number > stop:
                break
            numbers.update(_NUMBER.findall(line.split("'", 1)[0]))
            move = _MOVE.match(line)
            if not move:
                continue
            target = {axis.upper(): float(value) for axis, value in _AXIS.findall(move.group("args"))}
            if not {"A", "B"} & set(target):
                continue
            new = {**position, **target}
            if "A" in position and "B" in position:
                da, db = new.get("A", 0.0) - position["A"], new.get("B", 0.0) - position["B"]
                length = (da * da + db * db) ** 0.5
                figures["path_mm"] += length
                if move.group(1).upper() in ("LINEAR", "G1"):
                    figures["exposed_mm"] += length
                    figures["short_linear"] += length < 0.001
                if da and last_step and (da > 0) != (last_step > 0):
                    figures["reversals"] += 1
                if da:
                    last_step = da
            position = new
            if "B" in new:
                rows.add(new["B"])
                b_values.append(new["B"])
            if "A" in new:
                a_values.append(new["A"])
    figures["path_mm"] = round(figures["path_mm"], 6)
    figures["exposed_mm"] = round(figures["exposed_mm"], 6)
    figures["rows"] = len(rows)
    figures["distinct_numbers"] = len(numbers)
    figures["a_range_mm"] = round(max(a_values) - min(a_values), 4) if a_values else 0.0
    figures["b_range_mm"] = round(max(b_values) - min(b_values), 4) if b_values else 0.0
    return figures


def main(argv=None):
    parser = argparse.ArgumentParser(description="Bytes and statements of programs up to their stop line")
    parser.add_argument("--experiment", required=True)
    parser.add_argument("runs", nargs="+", help="program stem and line, e.g. program_x.068.part01of16:16670")
    options = parser.parse_args(argv)

    experiment = Path(options.experiment)
    results, shapes = [], []
    for item in options.runs:
        stem, _, line = item.rpartition(":")
        path = find_program(experiment, stem)
        results.append((stem, *content(path, int(line))))
        shapes.append((stem, int(line), geometry(path, int(line))))

    words = sorted({w for *_, counts in results for w in counts},
                   key=lambda w: -max(counts[w] for *_, counts in results))
    header = ["program", "line", "bytes"] + words
    rows = [[stem, str(line), str(size)] + [str(counts[w]) for w in words] for stem, line, size, counts in results]
    widths = [max(len(header[i]), *(len(r[i]) for r in rows)) for i in range(len(header))]
    _print_table(header, rows)
    print()
    keys = list(shapes[0][2]) if shapes else []
    _print_table(["program", "line"] + keys, [[stem, str(line)] + [str(shape[k]) for k in keys]
                                              for stem, line, shape in shapes])


def _print_table(header: list, rows: list) -> None:
    widths = [max(len(header[i]), *(len(r[i]) for r in rows)) for i in range(len(header))]
    for row in [header] + rows:
        print("  ".join(cell.rjust(widths[i]) if i else cell.ljust(widths[i]) for i, cell in enumerate(row)))


if __name__ == "__main__":
    main()
