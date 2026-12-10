""" Axis exercise program run between two printed programs (T231, ``docs/design/AXIS_EXERCISE.md``).

Long series of very small, short and fast moves let oil collect in the stage axes into a barrier the
axis must overcome later (suspected cause of the ``xOverCurrent`` fault). The exercise spreads it with
a slow large-area move: laser off, Z up by ``z_lift_mm`` (negative Z: away from the sample), XY circles
around the start point from a medium to the largest radius, clockwise and counter-clockwise, back to the
start point, Z down by the same amount.

All moves are relative (``INCREMENTAL``) and written with six decimals; the written increments are
differences of rounded points, so they cancel exactly and the stage returns to its start point. The
program never uses ``LINEAR`` (it exposes in ``GALVO LASEROVERRIDE AUTO``) and switches the laser
override OFF before the first move. It is meant to run on its own task (task 2), so the modal state of
the printing task stays untouched.

Two variants:

- ``"rapid"``: every circle is a polygon of ``polygon_points`` relative ``RAPID`` chords;
- ``"arc"``: every circle is two ``CW`` / ``CCW`` half circles (unambiguous end points).
"""

from __future__ import annotations

import dataclasses
import math
from dataclasses import dataclass
from typing import Any, Optional

__all__ = ["AxisExerciseSpec", "axis_exercise_program", "axis_exercise_setting", "check_axis_exercise",
           "exercise_moves",
           "exercise_duration_s", "MAX_RADIUS_MM", "MAX_Z_LIFT_MM"]

MAX_RADIUS_MM = 10.0
MAX_Z_LIFT_MM = 10.0
VARIANTS = ("rapid", "arc")
DIRECTIONS = ("CW", "CCW")
OVERRIDE_MODES = ("OFF", "AUTO")
DECIMALS = 6


@dataclass(frozen=True)
class AxisExerciseSpec:
    """ Settings of the axis exercise.

    Parameters
    ----------
    variant : {"arc", "rapid"}
        ``CW`` / ``CCW`` half circles, or polygons of ``RAPID`` chords.
    sequence : tuple of (float, str)
        Circles in order: radius in mm (ascending, at most 10 mm) and direction ``"CW"`` or ``"CCW"``.
        All circles are centred on the start point.
    speed_mm_s : float
        Speed of every move (X, Y and Z) in mm/s.
    z_lift_mm : float
        Lift before the circles (Z moves by ``-z_lift_mm``) and lowering after them; at most 10 mm.
    every_n_programs : int
        Run the exercise after every n-th completed program part (1 = after every part).
    polygon_points : int
        Chords per circle of the ``"rapid"`` variant.
    """

    variant: str = "arc"
    sequence: tuple[tuple[float, str], ...] = ((5.0, "CW"), (10.0, "CCW"))
    speed_mm_s: float = 1.0
    z_lift_mm: float = 10.0
    every_n_programs: int = 1
    polygon_points: int = 72

    def __post_init__(self):
        object.__setattr__(self, "sequence", tuple((float(r), str(d).upper()) for r, d in self.sequence))

    def validate(self) -> "AxisExerciseSpec":
        """ Refuse settings outside the decided limits.

        Returns
        -------
        AxisExerciseSpec
            ``self``, for chaining.

        Raises
        ------
        ValueError
            With a message naming the setting.
        """

        if self.variant not in VARIANTS:
            raise ValueError(f"Axis exercise variant {self.variant!r} is unknown; use one of {VARIANTS}.")
        if not self.sequence:
            raise ValueError("The axis exercise needs at least one circle.")
        radii = [r for r, _ in self.sequence]
        for radius, direction in self.sequence:
            if direction not in DIRECTIONS:
                raise ValueError(f"Circle direction {direction!r} is unknown; use 'CW' or 'CCW'.")
            if not 0.0 < radius <= MAX_RADIUS_MM:
                raise ValueError(f"Circle radius {radius} mm is outside (0, {MAX_RADIUS_MM:g} mm].")
        if any(b <= a for a, b in zip(radii, radii[1:])):
            raise ValueError(f"Circle radii must be strictly ascending (medium to large), got {radii}.")
        if not 0.0 <= self.z_lift_mm <= MAX_Z_LIFT_MM:
            raise ValueError(f"Z lift {self.z_lift_mm} mm is outside [0, {MAX_Z_LIFT_MM:g} mm].")
        if not self.speed_mm_s > 0.0:
            raise ValueError(f"Axis exercise speed must be positive, got {self.speed_mm_s} mm/s.")
        if int(self.every_n_programs) != self.every_n_programs or self.every_n_programs < 1:
            raise ValueError(f"every_n_programs must be an integer >= 1, got {self.every_n_programs}.")
        if self.variant == "rapid" and self.polygon_points < 8:
            raise ValueError(f"polygon_points must be at least 8, got {self.polygon_points}.")
        return self

    def to_json(self) -> dict[str, Any]:
        """ JSON-ready dict (lists instead of tuples). """

        data = dataclasses.asdict(self)
        data["sequence"] = [[r, d] for r, d in self.sequence]
        return data

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "AxisExerciseSpec":
        """ Rebuild from :meth:`to_json`; unknown keys are refused. """

        names = {f.name for f in dataclasses.fields(cls)}
        unknown = set(data) - names
        if unknown:
            raise ValueError(f"Unknown axis exercise keys: {sorted(unknown)}")
        values = dict(data)
        if "sequence" in values:
            values["sequence"] = tuple((float(r), str(d)) for r, d in values["sequence"])
        return cls(**values)


def _round(value: float) -> float:
    rounded = round(value, DECIMALS)
    return 0.0 if rounded == 0 else rounded


def exercise_moves(spec: AxisExerciseSpec) -> list[tuple[str, dict[str, float]]]:
    """ Relative moves of the exercise.

    Parameters
    ----------
    spec : AxisExerciseSpec

    Returns
    -------
    list of (str, dict)
        ``("RAPID" | "CW" | "CCW", {axis: increment in mm})``; arcs also carry the centre offset
        ``I``, ``J``. Increments are differences of points rounded to six decimals, so they cancel exactly.
    """

    spec.validate()
    moves: list[tuple[str, dict[str, float]]] = []
    if spec.z_lift_mm:
        moves.append(("RAPID", {"Z": -float(spec.z_lift_mm)}))
    x = 0.0  # every circle starts and ends at (radius, 0)
    for radius, direction in spec.sequence:
        moves.append(("RAPID", {"X": _round(radius - x)}))
        x = radius
        if spec.variant == "arc":
            moves.append((direction, {"X": _round(-2 * radius), "Y": 0.0, "I": _round(-radius), "J": 0.0}))
            moves.append((direction, {"X": _round(2 * radius), "Y": 0.0, "I": _round(radius), "J": 0.0}))
        else:
            sign = -1.0 if direction == "CW" else 1.0
            n = spec.polygon_points
            points = [(_round(radius * math.cos(sign * 2 * math.pi * k / n)),
                       _round(radius * math.sin(sign * 2 * math.pi * k / n))) for k in range(n)]
            points.append(points[0])
            for (x0, y0), (x1, y1) in zip(points, points[1:]):
                moves.append(("RAPID", {"X": _round(x1 - x0), "Y": _round(y1 - y0)}))
    moves.append(("RAPID", {"X": _round(-x)}))
    if spec.z_lift_mm:
        moves.append(("RAPID", {"Z": float(spec.z_lift_mm)}))
    return moves


def axis_exercise_setting(enabled: bool, variant: str = "arc") -> Optional[AxisExerciseSpec]:
    """ Turn the switch of an experiment script into a spec (T231).

    Parameters
    ----------
    enabled : bool
        ``AXIS_EXERCISE`` of the script; False switches the exercise off.
    variant : {"arc", "rapid"}
        ``AXIS_EXERCISE_VARIANT`` of the script.

    Returns
    -------
    AxisExerciseSpec or None
        The default exercise with the given variant, or None if switched off.

    Raises
    ------
    ValueError
        If the switch is on and the variant is unknown.
    """

    if not enabled:
        return None
    spec = AxisExerciseSpec(variant=variant)
    spec.validate()
    return spec


def check_axis_exercise(application: str, exercises) -> None:
    """ Refuse the axis exercise on a dip-in substrate (T231).

    The exercise lifts Z by up to 10 mm and moves XY by up to 10 mm; with the
    objective dipped into the resin this would drag it through the drop.
    The geometry for dip-in is open (T232).

    Parameters
    ----------
    application : {"drop", "dip_in"}
        Resin application of the substrate.
    exercises : iterable of AxisExerciseSpec or None
        The ``axis_exercise`` of every experiment.

    Raises
    ------
    ValueError
        If ``application`` is ``"dip_in"`` and any exercise is set.
    """

    if application == "dip_in" and any(exercise is not None for exercise in exercises):
        raise ValueError("The axis exercise is not allowed on a dip_in substrate (the objective is in the "
                         "resin); switch AXIS_EXERCISE off (T232).")


def _number(value: float) -> str:
    text = f"{value:.{DECIMALS}f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def axis_exercise_program(spec: AxisExerciseSpec, *, restore_override: str = "OFF", title: str = "") -> str:
    """ Text of the exercise program (AeroBasic, mm and mm/s).

    Parameters
    ----------
    spec : AxisExerciseSpec
    restore_override : {"OFF", "AUTO"}
        ``GALVO LASEROVERRIDE`` mode set at the end: ``"AUTO"`` for setup IFOV_on, ``"OFF"`` otherwise.
    title : str
        Extra text for the first comment line.

    Returns
    -------
    str
        The program, ending with ``END PROGRAM`` and a newline.
    """

    restore = restore_override.upper()
    if restore not in OVERRIDE_MODES:
        raise ValueError(f"restore_override must be one of {OVERRIDE_MODES}, got {restore_override!r}.")
    moves = exercise_moves(spec)
    feed = _number(spec.speed_mm_s)
    circles = ", ".join(f"{_number(r)} mm {d}" for r, d in spec.sequence)
    title = title.encode("ascii", "replace").decode("ascii")  # the controller compiler gets plain ASCII
    lines = [
        f"' Axis exercise (T231){' - ' + title if title else ''}",
        f"' variant {spec.variant}; circles {circles}; F {feed} mm/s; Z lift {_number(spec.z_lift_mm)} mm; "
        f"about {exercise_duration_s(spec):.0f} s",
        "' Run on its own task. Laser override OFF during all moves; relative moves end at the start point.",
        "METRIC",
        "SECONDS",
        "VELOCITY ON",
        "WAIT MODE AUTO",
        "GALVO LASEROVERRIDE A OFF",
        "INCREMENTAL",
    ]
    for kind, args in moves:
        words = [f"{axis}{_number(args[axis])}" for axis in ("X", "Y", "Z", "I", "J") if axis in args]
        lines.append(f"{kind} {' '.join(words)} F{feed}")
    lines += ["WAIT MOVEDONE X Y Z", "ABSOLUTE", f"GALVO LASEROVERRIDE A {restore}", "END PROGRAM"]
    return "\n".join(lines) + "\n"


def exercise_duration_s(spec: AxisExerciseSpec) -> float:
    """ Duration in seconds: path length / speed (acceleration ignored). """

    length = 0.0
    for kind, args in exercise_moves(spec):
        if kind == "RAPID":
            length += math.sqrt(sum(args.get(axis, 0.0) ** 2 for axis in "XYZ"))
        else:  # half circle
            length += math.pi * math.hypot(args["I"], args["J"])
    return length / spec.speed_mm_s
