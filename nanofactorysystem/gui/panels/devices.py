"""Stage and laser panels with explicit write confirmation (T197; design §4.3, §7, S-G4).

- Positions in stage µm exactly as the controller reports them (``A3200.position``), no display
  convention (axis rule).
- Jog and absolute moves go through the :class:`~nanofactorysystem.gui.workers.SystemWorker` (one
  command at a time) and are refused while a print runs or while the devices are disconnected.
- Every write (move, laser power, laser on) shows the target values and needs a confirmation;
  **LASER OFF is always enabled** and is executed right after the running command.
- Hardware only after a lab check with the maintainer: connecting to the REAL backend asks first.

Templates: Albameasure ``stage.py``, ``laser_panel`` (colleague, used with permission).
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from PySide6.QtWidgets import (QDoubleSpinBox, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout,
                               QLabel, QMessageBox, QPushButton, QVBoxLayout, QWidget)

__all__ = ["DevicePanel"]

AXES = ("x", "y", "z")


class DevicePanel(QWidget):
    """Stage and laser control of an idle system.

    Parameters
    ----------
    worker : SystemWorker
    run_active : callable
        True while a print runs (every write is refused then).
    ask : callable, optional
        ``ask(question) -> bool``; default a modal ``QMessageBox`` (tests pass their own).
    """

    def __init__(self, worker: Any, run_active: Callable[[], bool], *,
                 ask: Optional[Callable[[str], bool]] = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.worker = worker
        self.run_active = run_active
        self.ask = ask or (lambda q: QMessageBox.question(self, self.tr("Confirm"), q)
                           == QMessageBox.Yes)
        self.positions: dict[str, float] = {}
        self.message = QLabel(self.tr("devices not connected"), self)
        self.message.setWordWrap(True)

        stage = QGroupBox(self.tr("Stage [µm, as reported by the controller]"), self)
        self.stage_box = stage
        grid = QGridLayout(stage)
        self.position_labels = {a: QLabel("–", stage) for a in AXES}
        self.target_boxes = {}
        for row, axis in enumerate(AXES):
            grid.addWidget(QLabel(axis.upper(), stage), row, 0)
            grid.addWidget(self.position_labels[axis], row, 1)
            box = QDoubleSpinBox(stage)
            box.setRange(-200000.0, 200000.0)
            box.setDecimals(3)
            box.setSuffix(" µm")
            self.target_boxes[axis] = box
            grid.addWidget(box, row, 2)
            minus, plus = QPushButton(f"−{axis.upper()}", stage), QPushButton(f"+{axis.upper()}", stage)
            minus.clicked.connect(lambda _=False, a=axis: self.jog(a, -1))
            plus.clicked.connect(lambda _=False, a=axis: self.jog(a, +1))
            grid.addWidget(minus, row, 3)
            grid.addWidget(plus, row, 4)
        self.step_box = QDoubleSpinBox(stage)
        self.step_box.setRange(0.001, 10000.0)
        self.step_box.setValue(10.0)
        self.step_box.setSuffix(" µm")
        self.speed_box = QDoubleSpinBox(stage)
        self.speed_box.setRange(1.0, 20000.0)
        self.speed_box.setValue(500.0)
        self.speed_box.setSuffix(" µm/s")
        self.move_button = QPushButton(self.tr("Move to target…"), stage)
        self.refresh_button = QPushButton(self.tr("Read position"), stage)
        form = QFormLayout()
        form.addRow(self.tr("Jog step"), self.step_box)
        form.addRow(self.tr("Speed"), self.speed_box)
        grid.addLayout(form, len(AXES), 0, 1, 3)
        grid.addWidget(self.move_button, len(AXES), 3)
        grid.addWidget(self.refresh_button, len(AXES), 4)

        laser = QGroupBox(self.tr("Laser"), self)
        laser_layout = QHBoxLayout(laser)
        self.power_box = QDoubleSpinBox(laser)
        self.power_box.setRange(0.0, 50.0)
        self.power_box.setDecimals(3)
        self.power_box.setSuffix(" mW")
        self.power_button = QPushButton(self.tr("Set power…"), laser)
        self.laser_on_button = QPushButton(self.tr("Laser on…"), laser)
        self.laser_off_button = QPushButton(self.tr("LASER OFF"), laser)
        self.laser_off_button.setStyleSheet("color: white; background: #c0392b; font-weight: bold")
        for w in (self.power_box, self.power_button, self.laser_on_button, self.laser_off_button):
            laser_layout.addWidget(w)

        layout = QVBoxLayout(self)
        layout.addWidget(stage)
        layout.addWidget(laser)
        layout.addWidget(self.message)
        layout.addStretch(1)

        self.move_button.clicked.connect(self.move_to_target)
        self.refresh_button.clicked.connect(self.read_position)
        self.power_button.clicked.connect(self.set_power)
        self.laser_on_button.clicked.connect(self.laser_on)
        self.laser_off_button.clicked.connect(self.laser_off)
        worker.done.connect(self._on_done)
        worker.failed.connect(lambda d, m: self.message.setText(self.tr("{d} failed: {m}").format(d=d, m=m)))
        worker.done.connect(lambda *_: self.update_enabled())
        worker.failed.connect(lambda *_: self.update_enabled())
        self.update_enabled()

    def update_enabled(self) -> None:
        """Grey out stage and laser controls while the devices are disconnected.

        The stage positions are cleared then, so no old values remain on screen. LASER OFF stays enabled. The guards of every action still apply; this only shows
        the operator what can be used.
        """
        connected = self.worker.connected
        if not connected and self.positions:  # no stale positions after a disconnect
            self.positions = {}
            for label in self.position_labels.values():
                label.setText("–")
        self.stage_box.setEnabled(connected)
        for widget in (self.power_box, self.power_button, self.laser_on_button):
            widget.setEnabled(connected)
        self.laser_off_button.setEnabled(True)

    # -- guards ------------------------------------------------------------------------------
    def _may_write(self) -> bool:
        if self.run_active():
            self.message.setText(self.tr("A print runs: the devices belong to it."))
            return False
        if not self.worker.connected:
            self.message.setText(self.tr("Connect the devices first."))
            return False
        return True

    def _submit(self, description: str, fn) -> bool:
        if not self.worker.submit(description, fn):
            self.message.setText(self.tr("Busy: wait for the running command."))
            return False
        self.message.setText(self.tr("{d} …").format(d=description))
        return True

    # -- stage -------------------------------------------------------------------------------
    def read_position(self) -> bool:
        """Read X, Y, Z from the controller."""
        if not self.worker.connected:
            self.message.setText(self.tr("Connect the devices first."))
            return False
        return self._submit("read position", lambda s: dict(zip(AXES, s.controller.position("XYZ"))))

    def jog(self, axis: str, sign: int) -> bool:
        """Relative move by the jog step (confirmed)."""
        if not self._may_write():
            return False
        step = sign * self.step_box.value()
        speed = self.speed_box.value()
        if not self.ask(self.tr("Move {a} by {d:+.3f} µm at {v:.0f} µm/s?").format(a=axis.upper(), d=step,
                                                                                    v=speed)):
            return False
        return self._submit(f"jog {axis}", lambda s: (s.controller.moveinc(speed, **{axis: step}),
                                                      dict(zip(AXES, s.controller.position("XYZ"))))[1])

    def move_to_target(self) -> bool:
        """Absolute move to the target values (confirmed with all three values)."""
        if not self._may_write():
            return False
        target = {a: self.target_boxes[a].value() for a in AXES}
        speed = self.speed_box.value()
        text = ", ".join(f"{a.upper()} {v:.3f}" for a, v in target.items())
        if not self.ask(self.tr("Move to {t} µm at {v:.0f} µm/s?").format(t=text, v=speed)):
            return False
        return self._submit("move", lambda s: (s.controller.moveabs(speed, **target),
                                               dict(zip(AXES, s.controller.position("XYZ"))))[1])

    # -- laser -------------------------------------------------------------------------------
    def set_power(self) -> bool:
        """Set the laser power (confirmed)."""
        if not self._may_write():
            return False
        power = self.power_box.value()
        if not self.ask(self.tr("Set the laser power to {p:.3f} mW?").format(p=power)):
            return False
        return self._submit("set power", lambda s: s.controller.power(power))

    def laser_on(self) -> bool:
        """Switch the laser on at the set power (confirmed)."""
        if not self._may_write():
            return False
        power = self.power_box.value()
        if not self.ask(self.tr("Switch the laser ON at {p:.3f} mW?").format(p=power)):
            return False
        return self._submit("laser on", lambda s: s.controller.laseron(power))

    def laser_off(self) -> None:
        """LASER OFF: never refused, never asks; runs right after the current command."""
        if not self.worker.connected:
            self.message.setText(self.tr("Devices not connected (laser is off with them)."))
            return
        self.worker.submit_priority("laser off", lambda s: s.controller.laseroff())
        self.message.setText(self.tr("laser off requested"))

    # -- results -----------------------------------------------------------------------------
    def _on_done(self, description: str, result: Any) -> None:
        if isinstance(result, dict) and set(result) == set(AXES):
            self.positions = {a: float(v) for a, v in result.items()}
            for axis, value in self.positions.items():
                self.position_labels[axis].setText(f"{value:.3f}")
        self.message.setText(self.tr("{d} done").format(d=description))
