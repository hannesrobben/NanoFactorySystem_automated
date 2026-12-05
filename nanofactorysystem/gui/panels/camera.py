"""Camera panel with the layout overlay (T196; design ``docs/design/SYSTEM_GUI.md`` §4.3).

- The live image comes through the camera service subscription (T95) and ``nfqt.live.FramePump``:
  latest frame only, "stale" after max(2 s, exposure + 1 s), overlays hidden while stale.
- The target layout (cells of the experiment) is drawn over the image through the camera calibration
  of T189: image pixel (relative to the image centre) = P2D⁻¹ · (object − stage), the formula of
  ``tools.transform.Transform.camera_pos``; ``P2D`` and its use are unchanged (axis rule). Without a
  calibration no overlay is drawn.
- Exposure / gain changes go through the camera service (``CameraService.apply``), never to the driver.

Templates: Albameasure ``camera.py``, ``camera_window``, ``overlay.py`` (colleague, used with
permission).
"""

from __future__ import annotations

from typing import Any, Callable, Iterable, Optional

import numpy as np
from PySide6.QtWidgets import (QDoubleSpinBox, QFormLayout, QHBoxLayout, QLabel, QPushButton,
                               QVBoxLayout, QWidget)

from nfqt.image import ImageView, OverlayItem
from nfqt.live import FramePump

__all__ = ["CameraPanel", "stage_to_image_px", "cell_overlay"]


def stage_to_image_px(points_um: Iterable, stage_um, p2d_um_per_px, image_shape) -> np.ndarray:
    """Image coordinates ``(column, row)`` of stage points (``Transform.camera_pos`` + image centre).

    Parameters
    ----------
    points_um : (n, 2)
        Object positions ``(x, y)`` in stage µm.
    stage_um : (2,)
        Stage position ``(x, y)`` of the image.
    p2d_um_per_px : (2, 2)
        Calibration matrix (stage µm per pixel, T189).
    image_shape : (rows, columns)
    """
    pts = np.asarray(list(points_um), dtype=float).reshape(-1, 2)
    rel = np.linalg.solve(np.asarray(p2d_um_per_px, dtype=float), (pts - np.asarray(stage_um)[:2]).T).T
    centre = np.array([image_shape[1] / 2.0, image_shape[0] / 2.0])
    return rel + centre


def cell_overlay(layout: Any, stage_um, p2d_um_per_px, image_shape) -> list[OverlayItem]:
    """Polylines of all cells of an ``ExperimentLayout`` in image pixels."""
    items = []
    for cell in layout.cells:
        cx, cy = cell.center_um
        h = cell.size_um / 2.0
        corners = [(cx - h, cy - h), (cx + h, cy - h), (cx + h, cy + h), (cx - h, cy + h), (cx - h, cy - h)]
        px = stage_to_image_px(corners, stage_um, p2d_um_per_px, image_shape)
        items.append(OverlayItem("polyline", (px[:, 0], px[:, 1]), color="g",
                                 label=", ".join(cell.structures)))
    return items


class CameraPanel(QWidget):
    """Live camera view with stale indicator, layout overlay and exposure / gain.

    Parameters
    ----------
    service : CameraService
    calibration : CameraCalibration, optional
    stage_position : callable, optional
        Returns the stage ``(x, y)`` in µm of the shown image (the last reported position).
    layout : ExperimentLayout, optional
    """

    def __init__(self, service: Any, *, calibration: Any = None,
                 stage_position: Optional[Callable[[], Any]] = None, layout: Any = None,
                 max_fps: float = 10.0, parent: QWidget | None = None):
        super().__init__(parent)
        self.service = service
        self.calibration = calibration
        self.stage_position = stage_position
        self.layout_data = layout
        self.view = ImageView(self, title=self.tr("Camera"), unit="px")
        self.status = QLabel(self.tr("no image"), self)
        self.exposure_box = QDoubleSpinBox(self)
        self.exposure_box.setRange(1.0, 1e7)
        self.exposure_box.setDecimals(0)
        self.exposure_box.setSuffix(" µs")
        self.gain_box = QDoubleSpinBox(self)
        self.gain_box.setRange(0.0, 48.0)
        self.gain_box.setDecimals(1)
        self.apply_button = QPushButton(self.tr("Apply exposure / gain"), self)
        form = QFormLayout()
        form.addRow(self.tr("Exposure"), self.exposure_box)
        form.addRow(self.tr("Gain"), self.gain_box)
        row = QHBoxLayout()
        row.addLayout(form)
        row.addWidget(self.apply_button)
        layout_ = QVBoxLayout(self)
        layout_.addWidget(self.view, 1)
        layout_.addWidget(self.status)
        layout_.addLayout(row)
        self.subscription = service.subscribe(max_fps=max_fps)
        self.pump = FramePump(self.subscription, max_fps=max_fps, parent=self)
        self.pump.frame.connect(self.show_frame)
        self.pump.stale.connect(self._on_stale)
        self.pump.fresh.connect(lambda: self._draw_overlay())
        self.apply_button.clicked.connect(self.apply_settings)
        self.frames_shown = 0
        self.last_frame: Any = None

    def start(self) -> None:
        """Start polling the subscription."""
        self.pump.start()

    def stop(self) -> None:
        """Stop polling and close the subscription."""
        self.pump.stop(close_subscription=True)

    def set_layout(self, layout: Any) -> None:
        """The layout drawn over the image."""
        self.layout_data = layout
        self._draw_overlay()

    def show_frame(self, frame: Any) -> None:
        """Show one frame (called by the pump)."""
        self.last_frame = frame
        self.frames_shown += 1
        self.view.set_image(np.asarray(frame.image), unit="counts")
        exposure = getattr(frame, "exposure_us", None)
        self.status.setText(self.tr("frame {i} · exposure {e} · dropped {d}").format(
            i=frame.index, e="–" if exposure is None else f"{exposure:.0f} µs",
            d=getattr(self.subscription, "dropped", 0)))
        self._draw_overlay()

    def _on_stale(self, age_s: float) -> None:
        self.status.setText(self.tr("image is stale ({age:.1f} s)").format(age=age_s))
        self.view.set_overlay([])

    def overlay_items(self) -> list[OverlayItem]:
        """Overlay of the current frame (empty without calibration, layout or stage position)."""
        if (self.calibration is None or self.layout_data is None or self.stage_position is None
                or self.last_frame is None):
            return []
        stage = self.stage_position()
        if stage is None:
            return []
        return cell_overlay(self.layout_data, stage, self.calibration.p2d,
                            np.asarray(self.last_frame.image).shape)

    def _draw_overlay(self) -> None:
        if self.pump.is_stale:
            return
        self.view.set_overlay(self.overlay_items())

    def apply_settings(self) -> None:
        """Exposure and gain through the camera service."""
        self.service.apply({"ExposureTime": float(self.exposure_box.value()),
                            "Gain": float(self.gain_box.value())})
