""" Galvo ↔ stage calibration (T202): fit, self-calibrating image evaluation, file, warnings, program. """

import datetime as dt
import math

import numpy as np
import pytest

from nanofactorysystem.stitching import galvo_calibration as gc


def _transform(theta_deg=1.5, sx=1.02, sy=0.97, shear=0.01, offset=(0.8, -0.4)):
    t = math.radians(theta_deg)
    rotation = np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]])
    return rotation @ np.array([[sx, sx * shear], [0.0, sy]]), np.array(offset)


def test_fit_affine_recovers_matrix_and_decomposition():
    matrix, offset = _transform()
    galvo = gc.calibration_pattern(70.0).galvo_um
    found, t, residuals = gc.fit_affine(galvo, galvo @ matrix.T + offset)
    assert np.allclose(found, matrix) and np.allclose(t, offset)
    assert np.abs(residuals).max() < 1e-9
    parts = gc.decompose(found)
    assert parts["rotation_deg"] == pytest.approx(1.5)
    assert parts["scale_x"] == pytest.approx(1.02) and parts["scale_y"] == pytest.approx(0.97)
    assert parts["shear"] == pytest.approx(0.01) and parts["mirror"] is False


def _render(points_px, shape=(512, 512), sigma=1.5):
    y, x = np.indices(shape)
    image = np.zeros(shape)
    for cx, cy in points_px:
        image += np.exp(-((x - cx) ** 2 + (y - cy) ** 2) / (2 * sigma ** 2))
    return image + np.random.default_rng(0).normal(0, 0.01, shape)


@pytest.mark.parametrize("mirror", [False, True])
def test_evaluate_image_is_independent_of_the_camera_orientation(mirror):
    pattern = gc.calibration_pattern(70.0, n=5)
    matrix, offset = _transform()
    # Real camera: 0.17 µm/px, rotated by 3° and optionally mirrored (unknown to the evaluation).
    t = math.radians(3.0)
    camera = 0.17 * np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]])
    if mirror:
        camera = camera @ np.diag([1.0, -1.0])
    centre = np.array([256.0, 256.0])
    to_px = lambda stage_um: np.linalg.solve(camera, stage_um.T).T + centre  # noqa: E731
    stage_dots = to_px(pattern.stage_um)
    galvo_dots = to_px(pattern.galvo_um @ matrix.T + offset)
    image = _render(np.vstack([stage_dots, galvo_dots]))
    # Only the pixel size is given (no rotation, no mirror, no sign convention): enough to find the
    # spots; the stage grid calibrates the camera in the same image.
    result = gc.evaluate_image(image, pattern, 0.17 * np.eye(2), objective="Zeiss 63x")
    assert np.allclose(result.matrix, matrix, atol=2e-3)
    assert np.allclose(result.offset_um, offset, atol=0.02)
    assert result.rms_residual_um < 0.02 and result.n_points == 25
    assert result.inverse(result.apply(pattern.galvo_um)) == pytest.approx(pattern.galvo_um)


def test_evaluate_image_names_the_missing_grid():
    pattern = gc.calibration_pattern(70.0)
    with pytest.raises(ValueError, match="stage-grid"):
        gc.evaluate_image(np.zeros((256, 256)), pattern, 0.17 * np.eye(2), objective="Zeiss 63x")


def _calibration(**kwargs):
    values = dict(objective="Zeiss 63x", matrix=[[1, 0], [0, 1]], offset_um=[0, 0], rotation_deg=0.0,
                  scale_x=1.0, scale_y=1.0, shear=0.0, mirror=False, rms_residual_um=0.05,
                  max_residual_um=0.1, n_points=25)
    values.update(kwargs)
    return gc.GalvoStageCalibration(**values)


def test_file_round_trip_and_path(tmp_path):
    path = gc.calibration_path("Zeiss 63x", folder=tmp_path)
    assert path.name == "galvo_stage_zeiss_63x.json"
    _calibration().save(path)
    assert gc.load_current("Zeiss 63x", folder=tmp_path) == _calibration(date=gc.GalvoStageCalibration.load(path).date)


def test_path_next_to_the_attenuator_calibration(tmp_path):
    from nanofactorysystem.config import use_config

    with use_config({"attenuator": {"calibrationFile": str(tmp_path / "cal" / "attenuator.json")}}):
        assert gc.calibration_path("Zeiss 20x").parent == tmp_path / "cal"
    with use_config({"system": {"galvoCalibrationFolder": str(tmp_path / "g")}}):
        assert gc.calibration_path("Zeiss 20x").parent == tmp_path / "g"


def test_limits_only_warn(tmp_path, caplog):
    old = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=60)).isoformat(timespec="seconds")
    calibration = _calibration(rms_residual_um=0.5, max_residual_um=1.0, date=old)
    assert len(calibration.warnings()) == 2
    calibration.save(gc.calibration_path("Zeiss 63x", folder=tmp_path))
    with caplog.at_level("WARNING"):
        loaded = gc.load_current("Zeiss 63x", folder=tmp_path)
    assert loaded.rms_residual_um == 0.5 and "days old" in caplog.text
    assert _calibration().warnings() == []


def test_pattern_program_writes_stage_then_galvo_dots():
    from nanofactorysystem.devices.coordinate_system import CoordinateSystem, Unit

    pattern = gc.calibration_pattern(70.0, n=3)
    system = CoordinateSystem(offset_x=1000, offset_y=2000, z_function=25000, unit=Unit.um)
    text = "\n".join(gc.calibration_pattern_program(pattern, system).lines)
    assert text.count("DWELL") == 18
    first_galvo = text.index("RAPID A0.014")  # 14 µm → 0.014 mm, the first galvo dot
    assert text.rindex("LINEAR X") < first_galvo  # every stage dot before the first galvo dot
    assert text.strip().splitlines()[-1].startswith("RAPID A0")


# ------------------------------------------------------------------------- T213: automated step
def test_calibration_structure_prints_and_is_evaluated(test_config, dummy_backend, no_sleep, tmp_path,
                                                       monkeypatch):
    """T213: print the pattern as a structure, take the camera image, fit, save, store, load at build."""
    from types import SimpleNamespace

    from nanofactorysystem.experiment import StructureType
    from nanofactorysystem.stitching.calibration_structure import GalvoCalibrationStructure
    from test_experiment import make_experiment

    matrix, offset = _transform(theta_deg=0.8, sx=1.01, sy=0.99, shear=0.0, offset=(0.6, -0.4))
    path = tmp_path / "experiment"
    path.mkdir()
    with make_experiment(path, dummy_backend) as experiment:
        experiment.plane_fit(plane=dummy_backend.world.sample.plane())
        experiment.add_structure(StructureType.NORMAL, "galvo_calibration", axes="XYZ", power=0.7,
                                 structure=GalvoCalibrationStructure(field_um=60.0, n=5))
        experiment.build_programs()
        experiment.print_experiment()
        assert experiment.store.read().structures[-1].status == "printed"
        pattern = GalvoCalibrationStructure(field_um=60.0, n=5).pattern
        p2d = np.array(experiment.system.transform.P2D, dtype=float)
        centre = np.array([256.0, 256.0])
        to_px = lambda s: np.linalg.solve(p2d, s.T).T + centre  # noqa: E731 - camera as the system sees it
        image = _render(np.vstack([to_px(pattern.stage_um), to_px(pattern.galvo_um @ matrix.T + offset)]))
        monkeypatch.setattr(experiment.system.camera_service, "snapshot",
                            lambda **kwargs: SimpleNamespace(image=image))
        result = experiment.evaluate_galvo_calibration(folder=tmp_path / "cal")
        assert np.allclose(result.matrix, matrix, atol=3e-3) and np.allclose(result.offset_um, offset, atol=0.05)
        stored = experiment.store.read_galvo_measurement("galvo_calibration")
        assert stored["image"].shape == image.shape and stored["file"].endswith("galvo_stage_zeiss_20x.json")
        assert stored["result"]["source_images"] == ["experiment.h5:/calibration/galvo_measurement/galvo_calibration"]
    loaded = gc.GalvoStageCalibration.load(tmp_path / "cal" / "galvo_stage_zeiss_20x.json")
    assert loaded.matrix == result.matrix and loaded.objective == "Zeiss 20x"


def test_evaluate_refuses_an_unknown_structure(test_config, dummy_backend, no_sleep, tmp_path):
    from test_experiment import make_experiment

    path = tmp_path / "experiment"
    path.mkdir()
    with make_experiment(path, dummy_backend) as experiment, pytest.raises(ValueError, match="GalvoCalibration"):
        experiment.evaluate_galvo_calibration("nothing")
