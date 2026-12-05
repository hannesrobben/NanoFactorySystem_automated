""" 2 × 2 vernier check of the galvo ↔ stage transform (T213): layout, program, image evaluation, experiment. """

import math

import numpy as np
import pytest

from nanofactorysystem.stitching import vernier_check as vc
from nanofactorysystem.stitching.galvo_calibration import GalvoStageCalibration, decompose


def _calibration(theta_deg=0.8, sx=1.01, sy=0.99, offset=(0.4, -0.3), camera=None):
    t = math.radians(theta_deg)
    matrix = np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]]) @ np.diag([sx, sy])
    parts = decompose(matrix)
    return GalvoStageCalibration(
        objective="Zeiss 63x", matrix=matrix.tolist(), offset_um=list(offset), rotation_deg=parts["rotation_deg"],
        scale_x=parts["scale_x"], scale_y=parts["scale_y"], shear=parts["shear"], mirror=parts["mirror"],
        rms_residual_um=0.03, max_residual_um=0.06, n_points=25, date="2026-12-06T00:00:00+00:00",
        camera_um_per_px=None if camera is None else np.asarray(camera).tolist(),
        camera_offset_um=None if camera is None else _offset(camera).tolist())


def test_layout_has_two_verniers_per_inner_border_segment():
    layout = vc.vernier_layout(70.0)
    assert len(layout.verniers) == 8
    assert sorted(v.axis for v in layout.verniers) == ["x"] * 4 + ["y"] * 4
    assert layout.resolution_um == pytest.approx(0.2) and layout.vernier_pitch_um == pytest.approx(1.8)
    for vernier in layout.verniers:
        main, vern = layout.scale_lines(vernier, "main"), layout.scale_lines(vernier, "vernier")
        assert main.shape == vern.shape == (11, 2, 2)
        u = np.asarray(vernier.axis_vec)
        zero = 5
        # zero lines of both scales on one line across the gap, zero lines longer than the others
        assert (main[zero, 0] - vern[zero, 0]) @ u == pytest.approx(0.0)
        assert np.linalg.norm(main[zero, 1] - main[zero, 0]) > np.linalg.norm(main[0, 1] - main[0, 0])
        # along-border verniers: main scale on the main tile's side of the border
        if vernier.name.endswith(("along_y", "along_x")):
            side = np.asarray(vernier.side_vec)
            to_main = layout.tile_center(vernier.main_tile) - np.asarray(vernier.center_um)
            assert side @ to_main > 0
    total = sum(len(layout.lines_of_tile(t)) for t in vc.TILE_ORDER)
    assert total == 8 * 2 * 11


def test_layout_refuses_scales_that_do_not_fit():
    with pytest.raises(ValueError, match="do not fit"):
        vc.vernier_layout(20.0)
    with pytest.raises(ValueError, match="odd"):
        vc.vernier_layout(70.0, n_lines=10)


def test_program_moves_to_every_tile_and_writes_calibrated_galvo_lines():
    from nanofactorysystem.devices.coordinate_system import CoordinateSystem, Unit

    calibration = _calibration()
    layout = vc.vernier_layout(70.0)
    system = CoordinateSystem(offset_x=1000, offset_y=2000, z_function=25000, unit=Unit.um)
    text = "\n".join(str(line) for line in vc.vernier_check_program(layout, system, calibration).lines)
    assert text.count("WAIT MOVEDONE X Y") == 4 and text.count("DWELL 0.2") == 4
    assert text.count("GALVO LASEROVERRIDE A ON") == 176
    # first tile (0, 0): centre (-35, -35) µm + offset → stage 965 / 1965 µm = 0.965 / 1.965 mm
    first_move = next(line for line in text.splitlines() if line.startswith("LINEAR X"))
    assert "X0.965" in first_move and "Y1.965" in first_move
    # the galvo commands are M⁻¹ (s − t) of the first line of tile (0, 0)
    start = layout.lines_of_tile((0, 0))[0, 0] - layout.tile_center((0, 0))
    g = calibration.inverse(start[None])[0] / 1000
    first_galvo = [line for line in text.splitlines() if line.startswith("RAPID A")][1]
    a_word, b_word = first_galvo.split()[1:3]
    assert float(a_word[1:]) == pytest.approx(g[0], abs=1e-9) and float(b_word[1:]) == pytest.approx(g[1], abs=1e-9)


def _landing(layout, used, true, tile, points):
    """ Where the spot lands: ``true`` transform of the galvo command made with ``used`` (identity if None). """
    centre = layout.tile_center(tile)
    command = (points - centre) if used is None else used.inverse(points - centre)
    return centre + true.apply(command)


def _render(segments_um, camera, shape=(480, 480), sigma_um=0.25):
    """ Image of segments (µm relative to the image's stage position) for ``s = C · px``. """
    rows, cols = np.indices(shape)
    stage = np.stack([cols.ravel(), rows.ravel()], axis=1) @ np.asarray(camera).T
    image = np.zeros(len(stage))
    for start, end in segments_um:
        d = end - start
        t = np.clip(((stage - start) @ d) / (d @ d), 0, 1)
        dist = np.linalg.norm(stage - (start + t[:, None] * d), axis=1)
        image += np.exp(-dist ** 2 / (2 * sigma_um ** 2))
    return image.reshape(shape) + np.random.default_rng(1).normal(0, 0.02, shape)


CENTRE_PX = np.array([240.0, 240.0])


def _offset(camera):
    """ ``t`` of ``s = C · px + t`` for images whose stage position is the pixel ``CENTRE_PX``. """
    return -np.asarray(camera) @ CENTRE_PX


def _camera(mirror):
    t = math.radians(2.0)
    camera = 0.1 * np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]])
    return camera @ np.diag([1.0, -1.0]) if mirror else camera


def _vernier_image(layout, vernier, used, true, camera):
    centre_px = CENTRE_PX
    image_centre = np.asarray(vernier.center_um)
    segments = []
    for which, tile in (("main", vernier.main_tile), ("vernier", vernier.vernier_tile)):
        lines = layout.scale_lines(vernier, which)
        landed = _landing(layout, used, true, tile, lines.reshape(-1, 2)).reshape(lines.shape)
        segments += list(landed - image_centre + np.asarray(camera) @ centre_px)
    return _render(segments, camera)


def _expected_offset(layout, vernier, used, true):
    """ Offset of the two zero lines at the border (their nominal common point, v = 0). """
    u, c = np.asarray(vernier.axis_vec), np.asarray(vernier.center_um, float)[None]
    return float((_landing(layout, used, true, vernier.vernier_tile, c)[0]
                  - _landing(layout, used, true, vernier.main_tile, c)[0]) @ u)


@pytest.mark.parametrize("mirror", [False, True])
def test_image_evaluation_measures_the_border_offset_of_an_uncalibrated_print(mirror):
    """Identity print with a rotated, scaled galvo: every vernier reads the analytic border offset."""
    layout = vc.vernier_layout(70.0)
    true = _calibration(theta_deg=0.6, sx=1.008, sy=0.993, offset=(0.3, -0.2))
    camera = _camera(mirror)
    for vernier in layout.verniers:
        image = _vernier_image(layout, vernier, None, true, camera)
        result = vc.evaluate_vernier_image(image, vernier, layout, camera, _offset(camera))
        expected = _expected_offset(layout, vernier, None, true)
        assert abs(expected) > 0.1  # a real error to find
        assert result.offset_um == pytest.approx(expected, abs=0.03), vernier.name
        assert result.n_main == result.n_vernier == 11
        assert result.coincidence_index == round(expected / layout.resolution_um)


def test_calibrated_print_reads_zero_and_summary_warns_only_above_the_limit():
    layout = vc.vernier_layout(70.0)
    true = _calibration()
    camera = _camera(False)
    results = [vc.evaluate_vernier_image(_vernier_image(layout, v, true, true, camera), v, layout, camera,
                                         _offset(camera))
               for v in layout.verniers]
    assert max(abs(r.offset_um) for r in results) < 0.03
    summary = vc.summarise(results)
    assert summary["n"] == 8 and summary["warnings"] == []
    bad = [vc.VernierResult(**{**results[0].to_dict(), "offset_um": 0.8})]
    assert "above" in vc.summarise(bad)["warnings"][0]


def test_missing_zero_line_is_named():
    layout = vc.vernier_layout(70.0)
    with pytest.raises(ValueError, match="zero line"):
        vc.evaluate_vernier_image(np.zeros((200, 200)), layout.verniers[0], layout, _camera(False))


def test_structure_json_round_trip_keeps_the_calibration():
    from nanofactorysystem.aerobasic.programs.drawings.base import structure_from_json

    structure = vc.VernierCheckStructure(70.0, _calibration(), pitch_um=2.5)
    rebuilt = structure_from_json(structure.to_json())
    assert isinstance(rebuilt, vc.VernierCheckStructure) and rebuilt.pitch_um == 2.5
    assert rebuilt.calibration == structure.calibration
    assert vc.VernierCheckStructure(70.0).to_json()["__init__"]["calibration"] is None


def test_vernier_check_prints_and_is_evaluated(test_config, dummy_backend, no_sleep, tmp_path, monkeypatch):
    """T213: print the 2 × 2 check with the calibration, take one image per vernier, store the offsets."""
    from types import SimpleNamespace

    from nanofactorysystem.experiment import StructureType
    from test_experiment import make_experiment

    camera = _camera(True)
    true = _calibration(camera=camera)
    layout = vc.vernier_layout(70.0)
    images = iter([_vernier_image(layout, v, true, true, camera) for v in layout.verniers])
    path = tmp_path / "experiment"
    path.mkdir()
    with make_experiment(path, dummy_backend) as experiment:
        experiment.plane_fit(plane=dummy_backend.world.sample.plane())
        experiment.add_structure(StructureType.NORMAL, "vernier_check", axes="XYZ", power=0.7,
                                 structure=vc.VernierCheckStructure(70.0, true))
        experiment.build_programs()
        experiment.print_experiment()
        assert experiment.store.read().structures[-1].status == "printed"
        monkeypatch.setattr(experiment.system.camera_service, "snapshot",
                            lambda **kwargs: SimpleNamespace(image=next(images)))
        result = experiment.evaluate_vernier_check()
        assert result["summary"]["max_abs_um"] < 0.03
        assert result["camera"]["source"].startswith("in-situ camera fit")
        stored = experiment.store.read_vernier_check("vernier_check")
        assert sorted(stored["images"]) == sorted(v.name for v in layout.verniers)
        assert stored["result"]["summary"]["n"] == 8


def test_evaluate_vernier_check_refuses_an_unknown_structure(test_config, dummy_backend, no_sleep, tmp_path):
    from test_experiment import make_experiment

    path = tmp_path / "experiment"
    path.mkdir()
    with make_experiment(path, dummy_backend) as experiment, pytest.raises(ValueError, match="VernierCheck"):
        experiment.evaluate_vernier_check("nothing")
