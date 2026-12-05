"""Camera panel (T196): live frames through the service, stale indicator, layout overlay, settings."""

import time

import numpy as np
import pytest

from nanofactorysystem.camera.calibration import CameraCalibration
from nanofactorysystem.camera.service import FeedSettings
from nanofactorysystem.gui.panels.camera import CameraPanel, stage_to_image_px


def _calibration(p2d):
    return CameraCalibration(p2d_um_per_px=p2d, feature_stage_um=[0.0, 0.0], rms_um=0.0,
                             residuals_um=[], n_positions=3, identity={}, scale_x_um_per_px=0.1,
                             scale_y_um_per_px=0.1, rotation_deg=0.0, shear_deg=0.0, mirror=True)


def test_stage_to_image_follows_transform_camera_pos():
    p2d = [[0.1, 0.0], [0.0, -0.1]]  # mirrored y, 0.1 µm / px
    px = stage_to_image_px([(101.0, 50.0), (100.0, 51.0)], (100.0, 50.0), p2d, (100, 200))
    # camera_pos = P2D⁻¹ (object − stage): +1 µm in x → +10 px, +1 µm in y → −10 px; centre (100, 50)
    assert px[0] == pytest.approx([110.0, 50.0]) and px[1] == pytest.approx([100.0, 40.0])


def test_live_frames_stale_overlay_and_settings(qtbot, dummy_system):
    from types import SimpleNamespace

    service = dummy_system.camera_service
    service.start_feed(FeedSettings(fps=50.0))
    cell = SimpleNamespace(center_um=(0.0, 0.0), size_um=10.0, structures=["rect"])
    panel = CameraPanel(service, calibration=_calibration([[0.1, 0.0], [0.0, 0.1]]),
                        stage_position=lambda: (0.0, 0.0), layout=SimpleNamespace(cells=[cell]),
                        max_fps=50.0)
    qtbot.addWidget(panel)
    panel.start()
    qtbot.waitUntil(lambda: panel.frames_shown >= 2, timeout=10000)
    assert panel.view.data.ndim == 2 and "frame" in panel.status.text()
    items = panel.overlay_items()
    assert len(items) == 1 and len(panel.view.overlay_items) == 1
    xs, ys = items[0].data
    h, w = np.asarray(panel.last_frame.image).shape
    assert min(xs) == pytest.approx(w / 2 - 50) and max(ys) == pytest.approx(h / 2 + 50)
    service.stop_feed()
    panel.pump.poll(now_s=time.monotonic() + 60)  # drains frames still queued
    panel.pump.poll(now_s=time.monotonic() + 60)  # far in the future: the last frame is stale
    assert panel.pump.is_stale and "stale" in panel.status.text()
    assert panel.view.overlay_items == []
    panel.exposure_box.setValue(1234)
    panel.gain_box.setValue(2.0)
    panel.apply_settings()
    assert service.get("ExposureTime") == pytest.approx(1234.0)
    assert service.get("Gain") == pytest.approx(2.0)
    panel.stop()


def test_no_overlay_without_calibration(qtbot, dummy_system):
    panel = CameraPanel(dummy_system.camera_service, stage_position=lambda: (0.0, 0.0))
    qtbot.addWidget(panel)
    panel.show_frame(dummy_system.camera_service.snapshot())
    assert panel.overlay_items() == [] and panel.view.overlay_items == []
    panel.stop()
