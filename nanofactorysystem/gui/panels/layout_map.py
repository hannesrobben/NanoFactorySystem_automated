"""Layout map (T193): the layout tree of T184 in today's stage µm, as ``layout_figure`` draws it.

- All grid cells in **one** pyqtgraph item (a single ``PlotDataItem`` with NaN separators), cell
  names as text, the experiment rectangle, corner markers, QR code, plane-fit points; selection
  handles (highlight) only for the selected cells.
- Rectangle zoom (toggle), frame selection (drag with Shift), click selection (Ctrl adds), hover
  tooltip with the cell's structures, scale in µm, an optional camera mosaic underneath in the
  same frame.
- No display convention (axis rule of 2026-12-02): x to the right, y up, values as in the layout.

Template: IQprep ``project_editor.PositionView`` (colleague, used with permission).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QVBoxLayout, QWidget

__all__ = ["LayoutMap", "cell_outline_xy"]


def cell_outline_xy(cells: Iterable[Any]) -> tuple[np.ndarray, np.ndarray]:
    """Coordinates of all cell squares as one polyline with NaN gaps (one plot item)."""
    xs, ys = [], []
    for cell in cells:
        cx, cy = cell.center_um
        h = cell.size_um / 2.0
        xs += [cx - h, cx + h, cx + h, cx - h, cx - h, np.nan]
        ys += [cy - h, cy - h, cy + h, cy + h, cy - h, np.nan]
    return np.asarray(xs, float), np.asarray(ys, float)


class LayoutMap(QWidget):
    """Map of an ``ExperimentLayout`` with selection.

    Signals
    -------
    selection_changed(object)
        The set of selected cell indices.
    """

    selection_changed = Signal(object)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.layout_data: Any = None
        self.selected: set[int] = set()
        self.plot_widget = pg.PlotWidget(self)
        self.plot = self.plot_widget.getPlotItem()
        self.plot.setAspectLocked(True)
        self.plot.setLabel("bottom", "x [µm]")
        self.plot.setLabel("left", "y [µm]")
        self.plot.showGrid(x=True, y=True, alpha=0.2)
        self.cells_item = pg.PlotDataItem(pen=pg.mkPen("g", width=1.2))
        self.selection_item = pg.PlotDataItem(pen=pg.mkPen("y", width=3))
        self.rect_item = pg.PlotDataItem(pen=pg.mkPen("w", width=1.5))
        self.markers_item = pg.ScatterPlotItem(symbol="s", size=10, pen=pg.mkPen("c"),
                                               brush=pg.mkBrush(0, 200, 200, 80))
        self.plane_item = pg.ScatterPlotItem(symbol="x", size=8, pen=pg.mkPen("m"))
        self.mosaic_item: pg.ImageItem | None = None
        for item in (self.cells_item, self.selection_item, self.rect_item, self.markers_item,
                     self.plane_item):
            self.plot.addItem(item)
        self.labels: list[pg.TextItem] = []
        self.zoom_box = QCheckBox(self.tr("Rectangle zoom"), self)
        self.hover_label = QLabel("", self)
        top = QHBoxLayout()
        top.addWidget(self.zoom_box)
        top.addWidget(self.hover_label, 1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(top)
        layout.addWidget(self.plot_widget, 1)
        self.zoom_box.toggled.connect(self._set_zoom_mode)
        self.plot.scene().sigMouseMoved.connect(self._on_hover)
        self.plot.scene().sigMouseClicked.connect(self._on_click)
        self._drag_start: QPointF | None = None
        self.plot.vb.mouseDragEvent = self._drag_event  # Shift-drag = frame selection

    # -- data --------------------------------------------------------------------------------
    def set_layout(self, layout: Any) -> None:
        """Draw an ``ExperimentLayout`` (keeps the selection of cells that still exist)."""
        first = self.layout_data is None
        self.layout_data = layout
        xs, ys = cell_outline_xy(layout.cells)
        self.cells_item.setData(xs, ys, connect="finite")
        rect = list(layout.rectangle_um) + [layout.rectangle_um[0]] if layout.rectangle_um else []
        self.rect_item.setData([p[0] for p in rect], [p[1] for p in rect])
        markers = [m.center_um for m in layout.corners]
        if layout.qrcode_um:
            markers.append(layout.qrcode_um)
        self.markers_item.setData([p[0] for p in markers], [p[1] for p in markers])
        self.plane_item.setData([p[0] for p in layout.plane_fit_points_um],
                                [p[1] for p in layout.plane_fit_points_um])
        for label in self.labels:
            self.plot.removeItem(label)
        self.labels = []
        for cell in layout.cells:
            text = pg.TextItem(", ".join(cell.structures) or str(cell.index), anchor=(0.5, 0.5),
                               color="w")
            text.setPos(*cell.center_um)
            self.plot.addItem(text)
            self.labels.append(text)
        valid = {c.index for c in layout.cells}
        self.selected &= valid
        self._draw_selection()
        if first:
            self.plot.autoRange()

    def set_substrate_layout(self, substrate_layout: Any) -> None:
        """Draw the experiments of a substrate plan (rectangles) and the resin-drop edge points."""
        xs, ys = [], []
        for experiment in substrate_layout.experiments:
            ring = list(experiment.rectangle_um) + [experiment.rectangle_um[0]]
            xs += [p[0] for p in ring] + [np.nan]
            ys += [p[1] for p in ring] + [np.nan]
        self.rect_item.setData(np.asarray(xs, float), np.asarray(ys, float), connect="finite")
        edges = substrate_layout.resin_edges_um
        self.markers_item.setData([p[0] for p in edges], [p[1] for p in edges])
        for label in self.labels:
            self.plot.removeItem(label)
        self.labels = []
        for experiment in substrate_layout.experiments:
            text = pg.TextItem(experiment.name, anchor=(0.5, 0.5), color="w")
            text.setPos(*experiment.center_um)
            self.plot.addItem(text)
            self.labels.append(text)
        self.cells_item.setData([], [])
        self.plot.autoRange()

    #: Colours of the run states of a cell (T195).
    STATUS_COLOURS = {"running": (241, 196, 15), "printed": (39, 174, 96), "failed": (192, 57, 43),
                      "stopped": (142, 68, 173), "aborted": (127, 140, 141)}

    def set_cell_status(self, statuses: dict) -> None:
        """Fill cells by run state: ``{cell index: "running" | "printed" | "failed" | "stopped"}``."""
        for item in getattr(self, "_status_items", []):
            self.plot.removeItem(item)
        self._status_items = []
        self.cell_status = dict(statuses)
        if self.layout_data is None:
            return
        for status, colour in self.STATUS_COLOURS.items():
            cells = [c for c in self.layout_data.cells if statuses.get(c.index) == status]
            if not cells:
                continue
            xs, ys = cell_outline_xy(cells)
            item = pg.PlotDataItem(xs, ys, connect="finite", pen=pg.mkPen(colour, width=1),
                                   fillLevel=None, brush=pg.mkBrush(*colour, 90))
            item.setZValue(-1)
            spots = pg.ScatterPlotItem([c.center_um[0] for c in cells], [c.center_um[1] for c in cells],
                                       size=[c.size_um for c in cells], pxMode=False, symbol="s",
                                       pen=pg.mkPen(None), brush=pg.mkBrush(*colour, 70))
            spots.setZValue(-2)
            for i in (item, spots):
                self.plot.addItem(i)
                self._status_items.append(i)

    def set_mosaic(self, image: np.ndarray | None, *, origin_um=(0.0, 0.0),
                   pixel_um=(1.0, 1.0)) -> None:
        """Camera mosaic underneath, in the same stage frame (origin = lower-left pixel corner)."""
        if self.mosaic_item is not None:
            self.plot.removeItem(self.mosaic_item)
            self.mosaic_item = None
        if image is None:
            return
        self.mosaic_item = pg.ImageItem(np.asarray(image), axisOrder="row-major")
        ny, nx = np.asarray(image).shape[:2]
        self.mosaic_item.setRect(origin_um[0], origin_um[1], nx * pixel_um[0], ny * pixel_um[1])
        self.mosaic_item.setZValue(-10)
        self.plot.addItem(self.mosaic_item)

    # -- selection ---------------------------------------------------------------------------
    def cell_at(self, x: float, y: float) -> Any:
        """The cell containing the point, or None."""
        if self.layout_data is None:
            return None
        for cell in self.layout_data.cells:
            cx, cy = cell.center_um
            h = cell.size_um / 2.0
            if abs(x - cx) <= h and abs(y - cy) <= h:
                return cell
        return None

    def select(self, indices: Iterable[int], *, add: bool = False, emit: bool = True) -> None:
        """Select cells by index."""
        indices = set(indices)
        self.selected = (self.selected | indices) if add else indices
        self._draw_selection()
        if emit:
            self.selection_changed.emit(set(self.selected))

    def select_frame(self, x0: float, y0: float, x1: float, y1: float, *, add: bool = False) -> None:
        """Select every cell whose centre lies in the frame."""
        lo_x, hi_x = sorted((x0, x1))
        lo_y, hi_y = sorted((y0, y1))
        inside = [c.index for c in self.layout_data.cells
                  if lo_x <= c.center_um[0] <= hi_x and lo_y <= c.center_um[1] <= hi_y]
        self.select(inside, add=add)

    def _draw_selection(self) -> None:
        if self.layout_data is None:
            return
        cells = [c for c in self.layout_data.cells if c.index in self.selected]
        xs, ys = cell_outline_xy(cells)
        self.selection_item.setData(xs, ys, connect="finite")

    # -- mouse -------------------------------------------------------------------------------
    def _set_zoom_mode(self, on: bool) -> None:
        self.plot.vb.setMouseMode(pg.ViewBox.RectMode if on else pg.ViewBox.PanMode)

    def _on_hover(self, pos) -> None:
        point = self.plot.vb.mapSceneToView(pos)
        cell = self.cell_at(point.x(), point.y())
        text = f"x {point.x():.1f} µm  y {point.y():.1f} µm"
        if cell is not None:
            text += f" · cell {cell.index}: {', '.join(cell.structures) or '(empty)'}"
        self.hover_label.setText(text)
        self.plot_widget.setToolTip(text if cell is not None else "")

    def _on_click(self, event) -> None:
        if event.button() != Qt.LeftButton:
            return
        point = self.plot.vb.mapSceneToView(event.scenePos())
        cell = self.cell_at(point.x(), point.y())
        add = bool(event.modifiers() & Qt.ControlModifier)
        self.select([] if cell is None else [cell.index], add=add)

    def _drag_event(self, event, axis=None) -> None:
        if event.modifiers() & Qt.ShiftModifier and event.button() == Qt.LeftButton:
            event.accept()
            if event.isStart():
                self._drag_start = self.plot.vb.mapSceneToView(event.buttonDownScenePos())
            if event.isFinish() and self._drag_start is not None:
                end = self.plot.vb.mapSceneToView(event.scenePos())
                self.select_frame(self._drag_start.x(), self._drag_start.y(), end.x(), end.y(),
                                  add=bool(event.modifiers() & Qt.ControlModifier))
                self._drag_start = None
            return
        pg.ViewBox.mouseDragEvent(self.plot.vb, event, axis)
