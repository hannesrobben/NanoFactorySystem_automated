"""Camera calibration with orientation, mirror and camera identity (T189)."""
import math

import numpy as np
import pytest

from nanofactorysystem.camera.calibration import (
    CameraCalibration,
    CameraCalibrationError,
    calibrate_camera,
    camera_identity,
    check_identity,
    feature_centroid,
    fit_camera_calibration,
)
from nanofactorysystem.camera.service import Frame


def _p2d(scale=0.2, angle_deg=0.0, mirror=False):
    """ µm per pixel: image x along stage direction ``angle``; mirror flips image y. """
    a = math.radians(angle_deg)
    rotation = np.array([[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]])
    return scale * rotation @ np.diag([1.0, -1.0 if mirror else 1.0])


def _observe(p2d, feature_um, stages):
    """ Pixel position of a fixed feature for each stage position: px = P2D^-1 (c - s). """
    return (np.linalg.inv(p2d) @ (np.asarray(feature_um) - np.asarray(stages)).T).T


STAGES = np.array([[0, 0], [20, 0], [0, 20], [-20, 0], [0, -20], [15, 15]], dtype=float) + [1000.0, 2000.0]


@pytest.mark.parametrize("angle, mirror", [(0.0, False), (12.5, False), (-90.0, True), (3.0, True)])
def test_rotated_and_mirrored_camera_is_recovered(angle, mirror):
    p2d = _p2d(0.17, angle, mirror)
    feature = (1003.0, 1998.0)
    cal = fit_camera_calibration(STAGES, _observe(p2d, feature, STAGES))
    np.testing.assert_allclose(cal.p2d, p2d, atol=1e-12)
    assert cal.feature_stage_um == pytest.approx(feature)
    assert cal.rms_um < 1e-9 and cal.n_positions == 6
    assert cal.mirror is mirror
    assert cal.scale_x_um_per_px == pytest.approx(0.17) and cal.scale_y_um_per_px == pytest.approx(0.17)
    assert cal.rotation_deg == pytest.approx(angle, abs=1e-9)
    assert cal.shear_deg == pytest.approx(0.0, abs=1e-9)


def test_the_start_value_of_the_config_is_a_mirror():
    # cameraPitch [[0.2, 0], [0, -0.2]] (COORDINATE_FRAMES.md): image row -> -y
    cal = fit_camera_calibration(STAGES, _observe(np.diag([0.2, -0.2]), (1000, 2000), STAGES))
    assert cal.mirror and cal.rotation_deg == pytest.approx(0.0, abs=1e-9)
    np.testing.assert_allclose(cal.camera_pitch(), [[0.2, 0.0], [0.0, -0.2]], atol=1e-12)


def test_noise_and_the_residual_limit():
    p2d = _p2d(0.2, 5.0)
    pixels = _observe(p2d, (1000, 2000), STAGES) + np.random.default_rng(1).normal(0, 0.25, (6, 2))
    cal = fit_camera_calibration(STAGES, pixels, max_rms_um=0.2)
    assert 0 < cal.rms_um < 0.2
    np.testing.assert_allclose(cal.p2d, p2d, atol=0.01)
    bad = pixels.copy()
    bad[3] += (40.0, 0.0)  # feature not found correctly in one image
    # least squares spreads one wrong point over the others, so only the limit is checked here
    with pytest.raises(CameraCalibrationError, match=r"exceeds the limit.*worst position \d.*repeat the calibration"):
        fit_camera_calibration(STAGES, bad, max_rms_um=0.2)


def test_too_few_or_collinear_positions_name_the_next_action():
    with pytest.raises(CameraCalibrationError, match="at least three"):
        fit_camera_calibration(STAGES[:2], np.zeros((2, 2)))
    line = np.column_stack([np.arange(4.0), np.zeros(4)])
    with pytest.raises(CameraCalibrationError, match="both x and y"):
        fit_camera_calibration(line, line)


def test_identity_check_and_json_round_trip(tmp_path):
    identity = {"family": "mvBlueFOX3", "product": "X", "serial": "A1", "pixel_format": "Mono8",
                "binning": None, "width": 1280, "height": 1024, "offset_x": 0, "offset_y": 0}
    cal = fit_camera_calibration(STAGES, _observe(_p2d(), (1000, 2000), STAGES), identity=identity)
    back = CameraCalibration.load(cal.save(tmp_path / "cal.json"))
    assert back == cal
    check_identity(back, dict(identity))
    check_identity(back, {**identity, "pixel_format": None})  # unknown values are not compared
    with pytest.raises(CameraCalibrationError, match="serial.*Calibrate this camera"):
        check_identity(back, {**identity, "serial": "B2"})
    with pytest.raises(CameraCalibrationError, match="width"):
        check_identity(back, {**identity, "width": 640})


def test_feature_centroid():
    img = np.full((101, 121), 10.0)
    img[60:63, 30:33] = 200.0  # centre at row 61, column 31
    assert feature_centroid(img) == pytest.approx((31 - 60, 61 - 50))
    with pytest.raises(CameraCalibrationError, match="flat"):
        feature_centroid(np.zeros((5, 5)))


def test_calibrate_camera_on_the_dummy_system(dummy_system, monkeypatch):
    service = dummy_system.camera_service
    p2d = _p2d(0.2, -7.0, mirror=True)
    start = dummy_system.current_pos()
    feature = (start["X"] + 3.0, start["Y"] - 2.0)

    def synthetic_snapshot(settings=None, timeout_s=None, requested_by=""):
        position = dummy_system.current_pos()
        x, y = _observe(p2d, feature, [(position["X"], position["Y"])])[0]
        img = np.full((1024, 1280), 20, np.uint8)
        row, col = int(round(511.5 + y)), int(round(639.5 + x))
        img[row - 2:row + 3, col - 2:col + 3] = 250
        return Frame(img, 1, "", 0.0, None, None, "snapshot", requested_by)

    monkeypatch.setattr(service, "snapshot", synthetic_snapshot)
    before = np.array(dummy_system.transform.P2D)
    cal = calibrate_camera(dummy_system, max_rms_um=0.5)
    np.testing.assert_allclose(cal.p2d, p2d, atol=0.02)  # pixel rounding of the synthetic spot
    assert cal.mirror and cal.rotation_deg == pytest.approx(-7.0, abs=0.5)
    assert cal.identity == camera_identity(service) and cal.identity["serial"] == "SIM00001"
    end = dummy_system.current_pos()
    assert (end["X"], end["Y"]) == pytest.approx((start["X"], start["Y"]))
    np.testing.assert_array_equal(dummy_system.transform.P2D, before)  # P2D is not changed
    with pytest.raises(CameraCalibrationError, match="serial"):
        other = CameraCalibration(**{**cal.__dict__, "identity": {**cal.identity, "serial": "OTHER"}})
        calibrate_camera(dummy_system, previous=other)
