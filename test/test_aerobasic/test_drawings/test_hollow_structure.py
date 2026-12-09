"""HollowRectangle: layer plan, one program per layer, gap and side opening (T226)."""

import re

import numpy as np
import pytest

from nanofactorysystem.aerobasic.programs.drawings.hollow_structure import (HollowRectangle,
                                                                           hollow_rect_layer_plan)
from nanofactorysystem.devices.coordinate_system import CoordinateSystem, DropDirection, Point3D, Unit

# z_function 0 and drop direction UP: program values are the structure values in mm (Z = z / 1000)
CS = CoordinateSystem(offset_x=0, offset_y=0, z_function=0, drop_direction=DropDirection.UP, unit=Unit.um)


def _hollow(**kwargs):
    args = dict(center=Point3D(0, 0, -1), width=75, length=75, base_height=3, hollow_height=3, top_height=3,
                min_opening=25, hatch_size=0.2, slice_size=0.2, velocity=5000, acceleration=1e6)
    args.update(kwargs)
    return HollowRectangle(**args)


def _z_values_um(program) -> set[float]:
    return {round(float(v) * 1000, 4) for v in re.findall(r"Z(-?\d+\.\d+)", program.to_text())}


def _laser_segments_um(program) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    """(start, end) in µm of every straight laser-on move of a program (X / Y carried over)."""
    x = y = 0.0
    on = False
    segments = []
    for line in program.to_text().splitlines():
        if "LASEROVERRIDE" in line:
            on = line.rstrip().endswith("ON")
            continue
        if not line.startswith("LINEAR"):
            continue
        start = (x, y)
        mx = re.search(r"X(-?\d+\.\d+)", line)
        my = re.search(r"Y(-?\d+\.\d+)", line)
        x = float(mx.group(1)) * 1000 if mx else x
        y = float(my.group(1)) * 1000 if my else y
        if on and (x, y) != start:
            segments.append((start, (x, y)))
    return segments


def test_layer_plan_has_explicit_heights_without_overlap():
    plan = hollow_rect_layer_plan(-1.0, 3, 3, 3, 0.2)
    assert [sum(1 for layer in plan if layer.part == p) for p in ("floor", "channel", "ceiling")] == [15, 15, 15]
    z = [layer.z for layer in plan]
    assert z == pytest.approx([-1.0 + 0.2 * k for k in range(45)])
    assert plan[14].z == pytest.approx(1.8) and plan[15].z == pytest.approx(2.0)  # floor | channel
    assert plan[29].z == pytest.approx(4.8) and plan[30].z == pytest.approx(5.0)  # channel | ceiling


def test_layer_plan_gap_and_opening_layers():
    gap = hollow_rect_layer_plan(-1.0, 3, 3, 3, 0.2, omit_layers_below_top=4)
    channel = [layer.z for layer in gap if layer.part == "channel"]
    assert len(channel) == 11 and channel[-1] == pytest.approx(4.0)
    assert [layer.z for layer in gap if layer.part == "ceiling"][0] == pytest.approx(5.0)  # ceiling stays
    hole = hollow_rect_layer_plan(-1.0, 3, 3, 3, 0.2, side_opening_layers=8)
    opened = [layer.z for layer in hole if layer.opening]
    assert opened == pytest.approx([2.0 + 0.2 * k for k in range(8)])  # 1.6 µm from the channel floor


@pytest.mark.parametrize("kwargs", [dict(base_height=3.1), dict(omit_layers_below_top=15),
                                    dict(side_opening_width=5, side_opening_layers=0),
                                    dict(side_opening_width=60, side_opening_layers=2),
                                    dict(width=25)])
def test_invalid_parameters_are_refused(kwargs):
    with pytest.raises(ValueError):
        _hollow(**kwargs)


def test_every_layer_program_holds_only_its_own_layer():
    """Bug 2 of the old version: layer file k repeated the layers 0 … k."""
    hollow = _hollow()
    programs = list(hollow.iterate_layers(CS))
    assert len(programs) == 45
    for layer, program in zip(hollow.layer_plan(), programs):
        assert _z_values_um(program) == {round(layer.z, 4)}


def test_no_unexposed_height_between_the_parts():
    """Bug 1 of the old version: the walls ended 1 µm below the ceiling."""
    heights = sorted(min(_z_values_um(p)) for p in _hollow().iterate_layers(CS))
    assert np.diff(heights) == pytest.approx(np.full(44, 0.2))
    assert heights[0] == pytest.approx(-1.0) and heights[-1] == pytest.approx(7.8)


def test_walls_form_a_u_channel_open_at_minus_x():
    hollow = _hollow()
    channel_program = list(hollow.iterate_layers(CS))[15]
    points = np.array([p for segment in _laser_segments_um(channel_program) for p in segment])
    inside = (points[:, 0] > -37.4) & (points[:, 0] < 12.4) & (np.abs(points[:, 1]) < 12.4)
    assert not inside.any()  # nothing exposed inside the channel
    assert points[:, 0].min() == pytest.approx(-37.5) and points[:, 0].max() == pytest.approx(37.5)
    assert hollow.wall_thickness == 25 and hollow.channel_length == 50


def test_side_opening_leaves_out_the_plus_y_wall_at_the_dead_end():
    hollow = _hollow(side_opening_width=5, side_opening_layers=8)
    programs = list(hollow.iterate_layers(CS))

    def crosses_opening(program):
        for (x0, y0), (x1, y1) in _laser_segments_um(program):
            if y0 == pytest.approx(y1) and y0 > 12.4 and min(x0, x1) < 12.4 and max(x0, x1) > 7.6:
                return True
        return False

    opened = [crosses_opening(p) for p in programs[15:30]]
    assert opened == [False] * 8 + [True] * 7
    assert crosses_opening(list(_hollow().iterate_layers(CS))[15])  # without the opening the wall is closed


def test_gap_omits_the_channel_layers_below_the_ceiling():
    programs = list(_hollow(omit_layers_below_top=4).iterate_layers(CS))
    heights = sorted(min(_z_values_um(p)) for p in programs)
    assert len(programs) == 41
    assert 4.2 not in heights and 4.8 not in heights and 4.0 in heights and 5.0 in heights


def test_floor_lines_cover_the_whole_area_and_alternate():
    programs = list(_hollow().iterate_layers(CS))
    first, second = (_laser_segments_um(p) for p in programs[:2])
    assert all(a[1] == pytest.approx(b[1]) for a, b in first)  # lines along x
    assert all(a[0] == pytest.approx(b[0]) for a, b in second)  # lines along y
    xs = [p[0] for segment in first for p in segment]
    ys = [segment[0][1] for segment in first]
    assert min(xs) == pytest.approx(-37.5) and max(xs) == pytest.approx(37.5)
    assert min(ys) == pytest.approx(-37.5) and max(ys) == pytest.approx(37.5) and len(ys) == 376


def test_total_height_and_toolpath_plot():
    import matplotlib

    matplotlib.use("Agg")
    hollow = _hollow(side_opening_width=5, side_opening_layers=8)
    assert hollow.total_height == 9
    assert hollow.visualize_hollow_part(opening=True) is not None


def test_json_round_trip_keeps_the_defects():
    from nanofactorysystem.aerobasic.programs.drawings.base import structure_from_json

    hollow = _hollow(omit_layers_below_top=4, side_opening_width=5, side_opening_layers=8)
    again = structure_from_json(hollow.to_json())
    assert isinstance(again, HollowRectangle)
    assert again.layer_plan() == hollow.layer_plan()
    assert again.side_opening_width == 5 and again.alternating_hatch is True
