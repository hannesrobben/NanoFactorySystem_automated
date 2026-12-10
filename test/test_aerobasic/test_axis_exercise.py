"""Axis exercise program (T231): geometry, laser safety, validation and the two standard programs."""

import math

import pytest

from nanofactorysystem.aerobasic.programs.axis_exercise import (
    AxisExerciseSpec, axis_exercise_program, exercise_duration_s, exercise_moves)


def _visited(moves):
    """Absolute XY points visited at the end of every move, starting at the origin."""
    x = y = 0.0
    points = [(0.0, 0.0)]
    for _, args in moves:
        x += args.get("X", 0.0)
        y += args.get("Y", 0.0)
        points.append((x, y))
    return points


@pytest.mark.parametrize("variant", ["rapid", "arc"])
def test_moves_return_to_the_start_and_stay_within_10_mm(variant):
    spec = AxisExerciseSpec(variant=variant)
    moves = exercise_moves(spec)
    for axis in "XYZ":
        assert sum(args.get(axis, 0.0) for _, args in moves) == pytest.approx(0.0, abs=1e-9)
    radius = max(math.hypot(x, y) for x, y in _visited(moves))
    assert radius == pytest.approx(10.0, abs=2e-6)  # polygon corners are rounded to 1e-6 mm
    assert moves[0] == ("RAPID", {"Z": -10.0}) and moves[-1] == ("RAPID", {"Z": 10.0})


@pytest.mark.parametrize("variant", ["rapid", "arc"])
def test_program_keeps_the_laser_off_and_moves_at_1_mm_s(variant):
    text = axis_exercise_program(AxisExerciseSpec(variant=variant), restore_override="AUTO")
    lines = [line.strip() for line in text.splitlines() if line.strip() and not line.startswith("'")]
    assert not any(line.upper().startswith("LINEAR") for line in lines)
    first_move = next(i for i, line in enumerate(lines) if line.startswith(("RAPID", "CW", "CCW")))
    assert "GALVO LASEROVERRIDE A OFF" in lines[:first_move]
    assert "INCREMENTAL" in lines[:first_move]
    motions = [line for line in lines if line.startswith(("RAPID", "CW", "CCW"))]
    assert motions and all(line.endswith(" F1") for line in motions)
    tail = lines[lines.index(motions[-1]) + 1:]
    assert tail == ["WAIT MOVEDONE X Y Z", "ABSOLUTE", "GALVO LASEROVERRIDE A AUTO", "END PROGRAM"]


def test_arc_variant_drives_each_circle_as_two_half_circles():
    lines = axis_exercise_program(AxisExerciseSpec(variant="arc")).splitlines()
    assert "CW X-10 Y0 I-5 J0 F1" in lines and "CW X10 Y0 I5 J0 F1" in lines
    assert "CCW X-20 Y0 I-10 J0 F1" in lines and "CCW X20 Y0 I10 J0 F1" in lines
    kinds = [kind for kind, _ in exercise_moves(AxisExerciseSpec(variant="arc"))]
    assert kinds.count("CW") == 2 and kinds.count("CCW") == 2


def test_rapid_variant_uses_polygons_of_72_chords():
    moves = exercise_moves(AxisExerciseSpec(variant="rapid"))
    assert all(kind == "RAPID" for kind, _ in moves)
    assert len(moves) == 2 + 3 + 2 * 72  # Z down/up, three radial moves, two polygons
    # every polygon corner lies on its circle
    radii = sorted({round(math.hypot(x, y), 4) for x, y in _visited(moves)})  # corners rounded to 1e-6 mm
    assert radii == [0.0, 5.0, 10.0]


def test_clockwise_and_counter_clockwise_polygons_turn_in_opposite_directions():
    moves = exercise_moves(AxisExerciseSpec(variant="rapid"))
    points = _visited(moves)
    # first chord of the r = 5 polygon starts at (5, 0): clockwise means y decreases
    first = points.index((5.0, 0.0))
    assert points[first + 1][1] < 0
    second = points.index((10.0, 0.0))
    assert points[second + 1][1] > 0


def test_default_duration_is_about_134_s():
    assert exercise_duration_s(AxisExerciseSpec(variant="arc")) == pytest.approx(134.2, abs=1.0)
    assert exercise_duration_s(AxisExerciseSpec(variant="rapid")) == pytest.approx(134.2, abs=1.0)


@pytest.mark.parametrize("kwargs, text", [
    ({"sequence": ((5.0, "CW"), (10.5, "CCW"))}, "10 mm"),
    ({"sequence": ((10.0, "CW"), (5.0, "CCW"))}, "ascending"),
    ({"z_lift_mm": 11.0}, "lift"),
    ({"sequence": ((5.0, "XX"),)}, "direction"),
    ({"every_n_programs": 0}, "every_n_programs"),
    ({"variant": "spline"}, "variant"),
    ({"speed_mm_s": 0.0}, "speed"),
    ({"sequence": ()}, "circle"),
])
def test_validation_refuses_unsafe_settings(kwargs, text):
    with pytest.raises(ValueError, match=text):
        AxisExerciseSpec(**kwargs).validate()


def test_json_round_trip():
    spec = AxisExerciseSpec(variant="rapid", sequence=((2.0, "CCW"), (8.0, "CW")), every_n_programs=3)
    assert AxisExerciseSpec.from_json(spec.to_json()) == spec


@pytest.mark.parametrize("variant", ["rapid", "arc"])
def test_standard_programs_match_the_golden_files(variant, golden):
    golden(f"axis_exercise_{variant}", axis_exercise_program(AxisExerciseSpec(variant=variant)))


@pytest.mark.parametrize("variant", ["rapid", "arc"])
def test_written_increments_sum_to_exactly_zero(variant):
    """The rounded numbers in the program text must cancel exactly, or the stage drifts each time."""
    import re
    from decimal import Decimal

    text = axis_exercise_program(AxisExerciseSpec(variant=variant))
    totals = {"X": Decimal(0), "Y": Decimal(0), "Z": Decimal(0)}
    for line in text.splitlines():
        if line.startswith(("RAPID", "CW", "CCW")):
            for axis, value in re.findall(r"\b([XYZ])(-?\d+(?:\.\d+)?)", line):
                totals[axis] += Decimal(value)
    assert totals == {"X": 0, "Y": 0, "Z": 0}


def test_program_text_is_ascii_even_with_a_non_ascii_title():
    text = axis_exercise_program(AxisExerciseSpec(), title="Versuch Höhe — 1")
    text.encode("ascii")  # the controller compiler gets plain ASCII
    assert "' Axis exercise (T231) - Versuch H?he ? 1" in text
