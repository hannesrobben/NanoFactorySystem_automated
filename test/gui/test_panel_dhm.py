"""DHM operation panel (T198) against dhmconnect.testing in the controller role."""

import pytest

pytest.importorskip("zmq")
pytest.importorskip("dhmconnect.testing")

from nanofactorysystem.gui.panels.dhm import DhmPanel, measurement_running  # noqa: E402


@pytest.fixture
def service():
    from dhmconnect.testing import InProcessService

    with InProcessService(shape=(32, 32)) as svc:
        with svc.client() as client:
            yield svc, client


def test_measurement_running_rule():
    assert measurement_running({"state": "MEASURING"})
    assert measurement_running({"state": "READY", "queue_depth": 2})
    assert not measurement_running({"state": "READY", "queue_depth": 0, "running_job": None})


def test_configure_calibrate_background_and_status(qtbot, service):
    svc, client = service
    panel = DhmPanel(client)  # jobs run synchronously in tests
    qtbot.addWidget(panel)
    assert not panel.apply_camera() and "parameter set first" in panel.message.text()
    assert panel.configure(svc.parameter_set(), optical_config="zeiss_63x")
    assert panel.last_status["state"] in ("CONFIGURED", "READY")
    assert panel.calibrate("exposure") and panel.last_result is not None
    assert panel.acquire_background()
    assert panel.refresh_status()["background_id"]
    assert "laser" in panel.status_label.text()
    panel.exposure_box.setValue(5000.0)
    assert panel.apply_camera()


def test_commands_refused_while_measuring(qtbot, service, monkeypatch):
    svc, client = service
    panel = DhmPanel(client)
    qtbot.addWidget(panel)
    monkeypatch.setattr(client, "status", lambda: {"state": "MEASURING", "queue_depth": 1})
    assert not panel.calibrate("opl_scan") and "Refused" in panel.message.text()
    assert not panel.acquire_background() and not panel.configure({"parameter_set_id": "x"})


def test_laser_and_snapshot(qtbot, service):
    svc, client = service
    panel = DhmPanel(client)
    qtbot.addWidget(panel)
    assert not panel.set_laser(True, ask=lambda q: False)
    assert panel.set_laser(True, ask=lambda q: True) and panel.last_result == "on"
    assert panel.snapshot() and panel.snapshot_image.shape == (32, 32)
    assert "fringe contrast 0." in panel.contrast_label.text()
    assert panel.set_laser(False) and panel.last_result == "off"
