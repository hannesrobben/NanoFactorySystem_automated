"""DHM operation panel (T198, former OffAxisHolo L6, O9) through ``dhmconnect.client``.

Controller role on the DHM service: optical configuration and parameter set, exposure / gain,
automatic exposure and OPL scan (calibration jobs), background, and a status line (state, queue,
laser, background). Every command is refused while a measurement job runs (state ``MEASURING`` or a
running / queued job). Commands run in a background job, never in the GUI thread.

DHM laser on / off (controller only, confirmed), snapshot and fringe contrast use the device calls of
DHMConnect DL-B19 (``device.laser``, ``device.snapshot``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Optional

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (QDoubleSpinBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel,
                               QLineEdit, QPushButton, QSpinBox, QVBoxLayout, QWidget)

__all__ = ["DhmPanel", "measurement_running"]

BUSY_STATES = ("MEASURING", "CALIBRATING", "BACKGROUND")


def measurement_running(status: dict) -> bool:
    """True while the service measures or a job runs or waits."""
    return (status.get("state") in BUSY_STATES or bool(status.get("running_job"))
            or int(status.get("queue_depth") or 0) > 0)


def _run_now(area, operation, *, on_success=None, description=""):
    result = operation(None, lambda *_a: None)
    if on_success is not None:
        on_success(result)
    return result


class DhmPanel(QWidget):
    """Operate the DHM service as controller.

    Parameters
    ----------
    client : dhmconnect.client.DhmServiceClient
        A connected client in the controller role.
    run_job : callable, optional
        ``run_job(area, operation, on_success=…)`` of the main window.
    """

    def __init__(self, client: Any, *, run_job: Optional[Callable] = None,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self.client = client
        self.run_job = run_job or _run_now
        self.parameter_set: Optional[dict] = None
        self.last_status: dict = {}
        self.last_result: Any = None

        config = QGroupBox(self.tr("Configuration"), self)
        config_form = QFormLayout(config)
        self.optical_edit = QLineEdit("zeiss_63x", config)
        self.set_label = QLabel(self.tr("no parameter set"), config)
        self.load_button = QPushButton(self.tr("Configure with parameter set…"), config)
        config_form.addRow(self.tr("Optical configuration"), self.optical_edit)
        config_form.addRow(self.tr("Parameter set"), self.set_label)
        config_form.addRow(self.load_button)

        camera = QGroupBox(self.tr("Camera"), self)
        camera_form = QFormLayout(camera)
        self.exposure_box = QDoubleSpinBox(camera)
        self.exposure_box.setRange(1.0, 1e6)
        self.exposure_box.setValue(16800.0)
        self.exposure_box.setSuffix(" µs")
        self.gain_box = QDoubleSpinBox(camera)
        self.gain_box.setRange(0.0, 48.0)
        self.apply_camera_button = QPushButton(self.tr("Apply exposure / gain"), camera)
        self.auto_exposure_button = QPushButton(self.tr("Automatic exposure"), camera)
        camera_form.addRow(self.tr("Exposure"), self.exposure_box)
        camera_form.addRow(self.tr("Gain"), self.gain_box)
        row = QHBoxLayout()
        row.addWidget(self.apply_camera_button)
        row.addWidget(self.auto_exposure_button)
        camera_form.addRow(row)

        calibration = QGroupBox(self.tr("OPL and background"), self)
        cal_form = QFormLayout(calibration)
        self.opl_button = QPushButton(self.tr("OPL scan"), calibration)
        self.background_frames = QSpinBox(calibration)
        self.background_frames.setRange(1, 1000)
        self.background_frames.setValue(16)
        self.background_button = QPushButton(self.tr("Acquire background"), calibration)
        cal_form.addRow(self.opl_button)
        cal_form.addRow(self.tr("Background frames"), self.background_frames)
        cal_form.addRow(self.background_button)

        self.status_label = QLabel("–", self)
        self.status_label.setWordWrap(True)
        device = QGroupBox(self.tr("Laser and snapshot"), self)
        device_layout = QHBoxLayout(device)
        self.laser_on_button = QPushButton(self.tr("DHM laser on…"), device)
        self.laser_off_button = QPushButton(self.tr("DHM laser off"), device)
        self.snapshot_button = QPushButton(self.tr("Snapshot"), device)
        self.contrast_label = QLabel(self.tr("fringe contrast –"), device)
        for w in (self.laser_on_button, self.laser_off_button, self.snapshot_button, self.contrast_label):
            device_layout.addWidget(w)
        self.missing_label = device
        self.snapshot_image = None
        self.message = QLabel("", self)
        self.message.setWordWrap(True)
        layout = QVBoxLayout(self)
        for w in (config, camera, calibration, self.status_label, self.message, self.missing_label):
            layout.addWidget(w)
        layout.addStretch(1)

        self.load_button.clicked.connect(self._ask_parameter_set)
        self.apply_camera_button.clicked.connect(self.apply_camera)
        self.auto_exposure_button.clicked.connect(lambda: self.calibrate("exposure"))
        self.opl_button.clicked.connect(lambda: self.calibrate("opl_scan"))
        self.background_button.clicked.connect(self.acquire_background)
        self.laser_on_button.clicked.connect(lambda: self.set_laser(True))
        self.laser_off_button.clicked.connect(lambda: self.set_laser(False))
        self.snapshot_button.clicked.connect(self.snapshot)
        self.timer = QTimer(self)
        self.timer.setInterval(2000)
        self.timer.timeout.connect(self.refresh_status)

    # -- status ------------------------------------------------------------------------------
    def refresh_status(self) -> dict:
        """Read and show the service status."""
        try:
            status = self.client.status()
        except Exception as exc:  # noqa: BLE001 - lost service
            self.status_label.setText(self.tr("status failed: {e}").format(e=exc))
            return {}
        self.last_status = status
        laser = (status.get("laser") or {}).get("state", "?")
        self.status_label.setText(self.tr(
            "state {s} · queue {q} · laser {l} · background {b} · parameter set {p}").format(
            s=status.get("state"), q=status.get("queue_depth"), l=laser,
            b=status.get("background_id") or "–", p=status.get("parameter_set_id") or "–"))
        return status

    def _refuse_if_busy(self) -> bool:
        status = self.refresh_status()
        if measurement_running(status):
            self.message.setText(self.tr("Refused: a measurement job runs on the service."))
            return True
        return False

    # -- commands ----------------------------------------------------------------------------
    def configure(self, parameter_set: dict, optical_config: Optional[str] = None) -> bool:
        """Load the optical configuration and a parameter set (with the camera values)."""
        if self._refuse_if_busy():
            return False
        self.parameter_set = dict(parameter_set)
        optical = optical_config or self.optical_edit.text().strip()
        self.set_label.setText(f"{parameter_set.get('parameter_set_id')} — {parameter_set.get('name', '')}")
        return self._run("configure", lambda: self.client.configure(
            optical, self.parameter_set, exposure_us=self.exposure_box.value(),
            gain=self.gain_box.value()))

    def apply_camera(self) -> bool:
        """Exposure and gain through ``configure`` (same configuration and parameter set)."""
        if self.parameter_set is None:
            self.message.setText(self.tr("Configure with a parameter set first."))
            return False
        return self.configure(self.parameter_set)

    def calibrate(self, kind: str) -> bool:
        """``exposure`` or ``opl_scan`` calibration job; waits for its result in a background job."""
        if self._refuse_if_busy():
            return False
        return self._run(kind, lambda: self.client.calibrate(kind).wait(300.0))

    def acquire_background(self) -> bool:
        """Background job with the chosen number of frames."""
        if self._refuse_if_busy():
            return False
        n = self.background_frames.value()
        return self._run("background", lambda: self.client.acquire_background(n).wait(300.0))

    def set_laser(self, on: bool, *, ask=None) -> bool:
        """Switch the DHM laser (on needs a confirmation; off is never asked)."""
        if self._refuse_if_busy():
            return False
        if on:
            from PySide6.QtWidgets import QMessageBox

            ask = ask or (lambda q: QMessageBox.question(self, self.tr("DHM laser"), q) == QMessageBox.Yes)
            if not ask(self.tr("Switch the DHM laser ON?")):
                return False
        return self._run("laser on" if on else "laser off", lambda: self.client.laser(on))

    def snapshot(self) -> bool:
        """One hologram with its fringe contrast."""
        if self._refuse_if_busy():
            return False

        def take():
            result, image = self.client.snapshot()
            self.snapshot_image = image  # plain data; widgets change only in the GUI thread (done)
            return result

        return self._run("snapshot", take)

    def _run(self, name: str, call) -> bool:
        def done(result):  # GUI thread
            self.last_result = result
            if isinstance(result, dict) and "fringe_contrast" in result:
                self.contrast_label.setText(self.tr("fringe contrast {c:.3f}").format(
                    c=result["fringe_contrast"]))
            self.message.setText(self.tr("{n} done").format(n=name))
            self.refresh_status()

        self.message.setText(self.tr("{n} …").format(n=name))
        self.run_job("dhm", lambda cancel, progress: call(), on_success=done,
                     description=self.tr("DHM: {n}").format(n=name))
        return True

    def _ask_parameter_set(self) -> None:
        from PySide6.QtWidgets import QFileDialog
        import json

        path, _ = QFileDialog.getOpenFileName(self, self.tr("Parameter set"), "",
                                              "Parameter sets (*.json)")
        if path:
            self.configure(json.loads(Path(path).read_text(encoding="utf-8")))
