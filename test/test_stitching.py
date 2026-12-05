""" Stitched IFOV_off printing (T203): tile limits, snake order, calibrated galvo coordinates, dry run. """

import logging
import math
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from nanofactorysystem.aerobasic.programs.drawings import BinaryGrating, DrawableAeroBasicProgram
from nanofactorysystem.aerobasic.programs.drawings.lines import Rectangle3D
from nanofactorysystem.config import use_config
from nanofactorysystem.devices.coordinate_system import Point3D, Unit
from nanofactorysystem.experiment import StructureType
from nanofactorysystem.stitching import galvo_calibration as galvo
from nanofactorysystem.stitching import tiling

from test_experiment import make_experiment


# ------------------------------------------------------------------------------------------ limits (S2)
def test_tile_limits_follow_decision_s2(caplog):
    assert tiling.max_tile_um("Zeiss 63x", dhm=True) == 70.0
    assert tiling.max_tile_um("Zeiss 63x", dhm=False) == pytest.approx(142.5)
    with caplog.at_level(logging.WARNING):
        assert tiling.max_tile_um("Zeiss 20x", dhm=True) == pytest.approx(0.82 * 270)
    assert "unverified" in caplog.text
    assert tiling.max_tile_um("Zeiss 20x", dhm=False) == pytest.approx(475.0)


def test_fields_of_view_come_from_the_configuration():
    with use_config({"objective:Zeiss 63x": {"fovUm": 140.0, "dhmFovUm": 80.0}}):
        fields = tiling.fields_of_view("Zeiss 63x")
        assert (fields.fov_um, fields.dhm_fov_um) == (140.0, 80.0)
        assert tiling.max_tile_um("Zeiss 63x", dhm=False) == pytest.approx(133.0)
    with use_config({}), pytest.raises(ValueError, match="fovUm"):
        tiling.fields_of_view("Nikon 20x")


def test_tile_pitch_above_the_limit_is_refused():
    tiling.check_tile_pitch([70.0, 60.0], "Zeiss 63x", dhm=True)
    with pytest.raises(ValueError, match="70 µm"):
        tiling.check_tile_pitch([120.0, 120.0], "Zeiss 63x", dhm=True, name="grating")


# ------------------------------------------------------------------------------------------- order (S1)
def test_snake_order_reverses_rows_and_layers():
    tiles = [SimpleNamespace(tile_index=(i, j)) for j in range(2) for i in range(3)]
    order = list(tiling.snake_layer_first(tiles, lambda t: 2))
    first = [t.tile_index for t, layer in order if layer == 0]
    second = [t.tile_index for t, layer in order if layer == 1]
    assert first == [(0, 0), (1, 0), (2, 0), (2, 1), (1, 1), (0, 1)]
    assert second == first[::-1]  # the next layer starts where the last one ended (no return move)


def test_snake_order_skips_tiles_without_the_layer():
    tiles = [SimpleNamespace(tile_index=(0, 0), n=1), SimpleNamespace(tile_index=(1, 0), n=2)]
    order = [(t.tile_index, layer) for t, layer in tiling.snake_layer_first(tiles, lambda t: t.n)]
    assert order == [((0, 0), 0), ((1, 0), 0), ((1, 0), 1)]


# ---------------------------------------------------------------------------------- transform (S4)
def _calibration(theta_deg=1.0, scale=(1.01, 0.98), offset=(0.5, -0.3), objective="Zeiss 20x"):
    t = math.radians(theta_deg)
    matrix = np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]]) @ np.diag(scale)
    parts = galvo.decompose(matrix)
    return galvo.GalvoStageCalibration(
        objective=objective, matrix=matrix.tolist(), offset_um=list(offset), rotation_deg=parts["rotation_deg"],
        scale_x=parts["scale_x"], scale_y=parts["scale_y"], shear=parts["shear"], mirror=parts["mirror"],
        rms_residual_um=0.05, max_residual_um=0.1, n_points=25)


def test_galvo_commands_land_on_the_targets():
    calibration = _calibration()
    system = tiling.GalvoStageCoordinateSystem(calibration, z_function=100.0, unit=Unit.um)
    program = DrawableAeroBasicProgram(system)
    program.LINEAR(X=10.0, Y=-5.0)
    program.LINEAR(Y=7.0)  # only Y given: X stays 10, both galvo axes are written
    commands = []
    for line in program.lines:
        words = dict((w[0], float(w[1:])) for w in str(line).split()[1:])
        commands.append([words["A"] / Unit.um.value, words["B"] / Unit.um.value])
    landed = calibration.apply(np.array(commands))
    assert landed == pytest.approx(np.array([[10.0, -5.0], [10.0, 7.0]]), abs=1e-6)  # program text: 1e-10 mm


def test_identity_and_z_of_the_galvo_system():
    system = tiling.GalvoStageCoordinateSystem(None, offset_x=-2.0, z_function=100.0, unit=Unit.mm)
    assert system.convert({"X": 3.0, "Y": 4.0, "Z": 1.0}) == {"A": 1.0, "B": 4.0, "Z": 101.0}
    assert isinstance(system.to_unit(Unit.um), tiling.GalvoStageCoordinateSystem)


# ------------------------------------------------------------------------------------------- dry run
def grating(width=300.0, length=200.0, fov=200.0, usable=0.8):
    return BinaryGrating(center=Point3D(0, 0, -1), width=width, length=length, period=20, height=1.0,
                         duty_cycle=10, grating_angle_deg=0.0, base_height=0.0, hatch_size=2.0, slice_size=0.5,
                         velocity=1000, acceleration=500, aperture=None, hatch_angle_deg=0.0,
                         alternating_hatch=True, fov_size=(fov, fov), usable_fov_fraction=usable,
                         grid_resolution=80)


def _code(path):
    return [l.strip() for l in Path(path).read_text().splitlines() if l.strip() and not l.strip().startswith("'")]


@pytest.fixture
def calibration_file(tmp_path):
    return _calibration().save(tmp_path / "cal" / "galvo_stage_zeiss_20x.json")


def _stitched(tmp_path, backend, **kwargs):
    path = tmp_path / "experiment"
    path.mkdir(exist_ok=True)
    experiment = make_experiment(path, backend, **kwargs)
    return experiment


def test_stitched_structure_is_printed_tile_by_tile(test_config, dummy_backend, no_sleep, tmp_path,
                                                    calibration_file):
    with _stitched(tmp_path, dummy_backend, galvo_calibration=calibration_file) as experiment:
        experiment.plane_fit(plane=dummy_backend.world.sample.plane())
        experiment.add_structure(StructureType.STITCHING, "grating", axes="ABZ", power=0.7, structure=grating())
        experiment.build_programs()
        config = experiment.structure_configs[0]
        snapshot = experiment.store.read_galvo_stage()["grating"]  # the configs are re-read from the file
        tiles = snapshot["tiles"]
        assert len(config["layer_files"]) == len(tiles) and len(tiles) > 4
        assert {tuple(t["tile_index"]) for t in tiles} == {(0, 0), (1, 0), (0, 1), (1, 1)}
        first_layer = [tuple(t["tile_index"]) for t in tiles if t["layer_in_tile"] == 0]
        assert first_layer == [(0, 0), (1, 0), (1, 1), (0, 1)]  # S1 snake order
        centres = {tuple(t["tile_index"]): t["tile_center_mm"] for t in tiles}
        assert centres[(1, 0)][0] - centres[(0, 0)][0] == pytest.approx(0.160)  # pitch 0.8 × 200 µm
        assert centres[(0, 1)][1] - centres[(0, 0)][1] == pytest.approx(0.160)
        for file, tile in zip(config["layer_files"], tiles):
            lines = _code(file)
            x, y = tile["tile_center_mm"]
            assert lines[0].startswith("LINEAR X") and f"X{x:.10f}"[:9] in lines[0].replace(" ", "")
            assert lines[1] == "WAIT MOVEDONE X Y" and lines[2] == "DWELL 0.200"  # S7 settle
            assert not any(l.startswith("LINEAR X") for l in lines[3:])  # the galvo writes, the stage stays
        assert snapshot["order"] == "LAYER_FIRST_SNAKE"
        assert snapshot["calibration"]["matrix"] == _calibration().matrix
        assert snapshot["source"] == str(calibration_file) and len(snapshot["tiles"]) == len(tiles)
        experiment.print_experiment()
        assert experiment.store.read().structures[-1].status == "printed"


def test_split_parts_of_a_tile_layer_repeat_the_tile_move(test_config, dummy_backend, no_sleep, tmp_path,
                                                          calibration_file):
    from nanofactorysystem.aerobasic.programs.split import plan_split

    with _stitched(tmp_path, dummy_backend, galvo_calibration=calibration_file) as experiment:
        experiment.plane_fit(plane=dummy_backend.world.sample.plane())
        experiment.add_structure(StructureType.STITCHING, "grating", axes="ABZ", power=0.7, structure=grating())
        experiment.build_programs()
        lines = Path(experiment.structure_configs[0]["layer_files"][0]).read_text().splitlines()
        plan = plan_split(lines, max_lines=len(lines) // 2)
        header = [l.strip() for l in lines[:plan.header_end]]
        assert any(l.startswith("LINEAR X") for l in header) and "DWELL 0.200" in header


def test_missing_calibration_is_an_error(test_config, dummy_backend, no_sleep, tmp_path):
    with use_config({**test_config.config, "system": {"galvoCalibrationFolder": str(tmp_path / "none")}}), \
            _stitched(tmp_path, dummy_backend) as experiment:
        experiment.plane_fit(plane=dummy_backend.world.sample.plane())
        experiment.add_structure(StructureType.STITCHING, "grating", axes="ABZ", power=0.7, structure=grating())
        with pytest.raises(ValueError, match="no galvo ↔ stage calibration"):
            experiment.build_programs()


def test_identity_is_allowed_explicitly(test_config, dummy_backend, no_sleep, tmp_path, caplog):
    with _stitched(tmp_path, dummy_backend, galvo_calibration="identity") as experiment:
        experiment.plane_fit(plane=dummy_backend.world.sample.plane())
        experiment.add_structure(StructureType.STITCHING, "grating", axes="ABZ", power=0.7, structure=grating())
        with caplog.at_level(logging.WARNING):
            experiment.build_programs()
        assert "identity" in caplog.text
        assert experiment.store.read_galvo_stage()["grating"]["calibration"] == {"identity": True}


@pytest.mark.parametrize("structure, axes, message", [
    (Rectangle3D(Point3D(0, 0, -1), 10, 10, 3, hatch_size=1.0, slice_size=1.0, velocity=1000, acceleration=500),
     "ABZ", "height-function"),
    (grating(), "XYZ", "IFOV_off"),
    (grating(fov=600.0, usable=0.9), "ABZ", "exceeds"),
])
def test_stitching_is_refused_outside_its_scope(test_config, dummy_backend, no_sleep, tmp_path, structure, axes,
                                                message):
    with _stitched(tmp_path, dummy_backend, galvo_calibration="identity") as experiment:
        experiment.plane_fit(plane=dummy_backend.world.sample.plane())
        experiment.add_structure(StructureType.STITCHING, "s", axes=axes, power=0.7, structure=structure)
        with pytest.raises(ValueError, match=message):
            experiment.build_programs()


def test_restart_warns_when_the_calibration_changed(test_config, dummy_backend, no_sleep, tmp_path,
                                                    calibration_file, caplog):
    from nanofactorysystem.aerobasic.ascii import AerotechError

    with _stitched(tmp_path, dummy_backend, galvo_calibration=calibration_file) as experiment:
        experiment.plane_fit(plane=dummy_backend.world.sample.plane())
        experiment.add_structure(StructureType.STITCHING, "grating", axes="ABZ", power=0.7, structure=grating())
        experiment.build_programs()
    _calibration(theta_deg=2.0).save(calibration_file)
    with _stitched(tmp_path, dummy_backend, resume=True) as experiment, caplog.at_level(logging.WARNING):
        try:
            experiment.restart_experiment()
        except (AerotechError, ValueError):
            pass
    assert "galvo calibration changed since the build" in caplog.text


def _layer_captures(experiment, name):
    return sorted(c.layer_id for c in experiment.store.read().captures
                  if c.structure == name and c.phase == "layer" and c.kind == "camera")


@pytest.mark.parametrize("order", ["LAYER_FIRST_SNAKE", "TILE_FIRST"])
def test_layer_capture_after_the_last_tile_of_a_z_layer(test_config, dummy_backend, no_sleep, tmp_path,
                                                        calibration_file, order):
    """T214 (design §7): layer-first captures once per z layer, tile-first after every tile-layer."""
    with _stitched(tmp_path, dummy_backend, galvo_calibration=calibration_file, stitch_order=order) as experiment:
        experiment.plane_fit(plane=dummy_backend.world.sample.plane())
        experiment.add_structure(StructureType.STITCHING, "grating", axes="ABZ", power=0.7, structure=grating())
        experiment.build_programs()
        tiles = experiment.store.read_galvo_stage()["grating"]["tiles"]
        experiment.print_experiment()
        captured = _layer_captures(experiment, "grating")
    if order == "TILE_FIRST":
        assert captured == [t["layer_id"] for t in tiles]
        return
    z_layers = {t["layer_in_tile"] for t in tiles}
    assert len(captured) == len(z_layers)
    last_of_each = {}
    for t in tiles:  # print order is ascending ids for drop direction UP (20x)
        last_of_each[t["layer_in_tile"]] = t["layer_id"]
    assert captured == sorted(last_of_each.values())


def test_time_estimate_lists_the_tile_moves(test_config, dummy_backend, no_sleep, tmp_path, calibration_file):
    """T214 (design §8): moves and settle time of a stitched structure in /time_estimate."""
    with _stitched(tmp_path, dummy_backend, galvo_calibration=calibration_file) as experiment:
        experiment.plane_fit(plane=dummy_backend.world.sample.plane())
        experiment.add_structure(StructureType.STITCHING, "grating", axes="ABZ", power=0.7, structure=grating())
        experiment.build_programs()
        tiles = experiment.store.read_galvo_stage()["grating"]["tiles"]
        stitching = experiment.store.read().time_estimate["stitching"]["grating"]
    n_z = len({t["layer_in_tile"] for t in tiles})
    # snake order: 3 moves inside every z layer of a 2 x 2 tiling, none between z layers
    assert stitching["tile_moves"] == 3 * n_z and stitching["tile_layers"] == len(tiles)
    assert stitching["tile_move_mm"] == pytest.approx(3 * n_z * 0.160)
    assert stitching["settle_s"] == pytest.approx(0.2 * len(tiles))
