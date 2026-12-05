"""Structure table, multi-edit and structure editor (T193, T194).

- Table of the experiment's structures (name, type, power, axes, repetitions, strategy); its
  selection follows the map and drives it (both ways).
- Buttons: duplicate, remove, up / down, undo / redo (``QUndoStack`` commands on the spec
  snapshots of :class:`~nanofactorysystem.gui.models.SpecModel`).
- Multi-edit: the bulk form (power, axes, repetitions, strategy from the ``StructureSpec``
  metadata, T186) sets the same values on all selected structures (IQprep ``bulk_edit``).
- Structure editor: the full ``StructureSpec`` form (``nfqt.forms.ParamForm``, grouped by section,
  validated by the core) and a preview of the height map (µm axes) or of the cell footprint.
  Invalid values show the core's message.

Templates: IQprep ``project_editor`` / ``bulk_dialog``, Deggsign ``height_map_print_gui`` /
``design_fields`` (colleague, used with permission).
"""

from __future__ import annotations

import dataclasses
from typing import Any

import numpy as np
from PySide6.QtCore import Signal
from PySide6.QtGui import QUndoCommand, QUndoStack
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QLabel, QPushButton,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from nfqt.forms import ParamForm
from nfqt.image import ImageView

from ..models import BULK_FIELDS, STRUCTURE_COLUMNS, SpecModel, structure_row

__all__ = ["StructureTable", "StructureEditor", "SpecCommand", "BulkValues"]


class SpecCommand(QUndoCommand):
    """One edit of the spec as an undo command (redo = apply, undo = model snapshot)."""

    def __init__(self, panel: "StructureTable", text: str):
        super().__init__(text)
        self.panel = panel
        self.first = True  # the edit was already applied by StructureTable.run

    def redo(self) -> None:  # noqa: D401 - Qt API
        """First call: nothing (already applied); later: redo from the model's snapshots."""
        if self.first:
            self.first = False
        else:
            self.panel.model.redo()
        self.panel.refresh()

    def undo(self) -> None:  # noqa: D401 - Qt API
        """Undo through the model's snapshots."""
        self.panel.model.undo()
        self.panel.refresh()


@dataclasses.dataclass
class BulkValues:
    """The fields that can be set on several structures at once (metadata of StructureSpec)."""

    power_mw: float | None = None
    axes: str | None = None
    repeat: int | None = None
    strategy: str | None = None


def _bulk_class():
    """``BulkValues`` with the UI metadata copied from ``StructureSpec`` (one source, T186)."""
    from ...experiment_spec import StructureSpec

    meta = {f.name: f.metadata for f in dataclasses.fields(StructureSpec)}
    fields = []
    for name in BULK_FIELDS:
        tp = {"power_mw": float | None, "axes": str | None, "repeat": int | None,
              "strategy": str | None}[name]
        fields.append((name, tp, dataclasses.field(default=None, metadata=meta.get(name, {}))))
    return dataclasses.make_dataclass("BulkStructureValues", fields)


class StructureTable(QWidget):
    """Structure table with selection sync, multi-edit and undo.

    Signals
    -------
    selection_changed(object)
        Selected structure indices.
    spec_changed(object)
        The spec after an edit, undo or redo.
    messages(object)
        The core's validation messages after an edit (list of str).
    """

    selection_changed = Signal(object)
    spec_changed = Signal(object)
    messages = Signal(object)

    def __init__(self, model: SpecModel, parent: QWidget | None = None):
        super().__init__(parent)
        self.model = model
        self.undo_stack = QUndoStack(self)
        self.table = QTableWidget(0, len(STRUCTURE_COLUMNS), self)
        self.table.setHorizontalHeaderLabels([h for _, h in STRUCTURE_COLUMNS])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.bulk_form = ParamForm(_bulk_class(), parent=self)
        self.apply_bulk_button = QPushButton(self.tr("Set on selection"), self)
        buttons = QHBoxLayout()
        self.dup_button = QPushButton(self.tr("Duplicate"), self)
        self.remove_button = QPushButton(self.tr("Remove"), self)
        self.up_button = QPushButton("↑", self)
        self.down_button = QPushButton("↓", self)
        self.undo_button = QPushButton(self.tr("Undo"), self)
        self.redo_button = QPushButton(self.tr("Redo"), self)
        for b in (self.dup_button, self.remove_button, self.up_button, self.down_button,
                  self.undo_button, self.redo_button):
            buttons.addWidget(b)
        self.message_label = QLabel("", self)
        self.message_label.setWordWrap(True)
        self.message_label.setStyleSheet("color: #c0392b")
        layout = QVBoxLayout(self)
        layout.addWidget(self.table, 1)
        layout.addLayout(buttons)
        layout.addWidget(QLabel(self.tr("Edit the selection:"), self))
        layout.addWidget(self.bulk_form)
        layout.addWidget(self.apply_bulk_button)
        layout.addWidget(self.message_label)

        self.table.itemSelectionChanged.connect(self._on_selection)
        self.apply_bulk_button.clicked.connect(self.apply_bulk)
        self.dup_button.clicked.connect(lambda: self.run(self.tr("duplicate"),
                                                         lambda: self.model.duplicate(self.selected())))
        self.remove_button.clicked.connect(lambda: self.run(self.tr("remove"),
                                                            lambda: self.model.remove(self.selected())))
        self.up_button.clicked.connect(lambda: self._move(-1))
        self.down_button.clicked.connect(lambda: self._move(1))
        self.undo_button.clicked.connect(self.undo_stack.undo)
        self.redo_button.clicked.connect(self.undo_stack.redo)
        self.refresh()

    # -- table -------------------------------------------------------------------------------
    def refresh(self) -> None:
        """Rebuild the rows from the model (keeps the selection by index)."""
        keep = self.selected()
        self.table.blockSignals(True)
        self.table.setRowCount(len(self.model.spec.structures))
        for r, structure in enumerate(self.model.spec.structures):
            for c, text in enumerate(structure_row(structure)):
                self.table.setItem(r, c, QTableWidgetItem(text))
        self.table.clearSelection()
        for r in keep:
            if r < self.table.rowCount():
                self.table.selectRow(r) if len(keep) == 1 else self._add_row(r)
        self.table.blockSignals(False)
        self.undo_button.setEnabled(self.undo_stack.canUndo())
        self.redo_button.setEnabled(self.undo_stack.canRedo())
        self.spec_changed.emit(self.model.spec)

    def _add_row(self, r: int) -> None:
        for c in range(self.table.columnCount()):
            self.table.item(r, c).setSelected(True)

    def selected(self) -> list[int]:
        """Selected structure indices (sorted)."""
        return sorted({i.row() for i in self.table.selectedIndexes()})

    def select(self, indices, *, emit: bool = False) -> None:
        """Select rows (from the map)."""
        self.table.blockSignals(True)
        self.table.clearSelection()
        for r in indices:
            if r < self.table.rowCount():
                self._add_row(r)
        self.table.blockSignals(False)
        if emit:
            self.selection_changed.emit(self.selected())

    def _on_selection(self) -> None:
        self.selection_changed.emit(self.selected())

    # -- edits -------------------------------------------------------------------------------
    def run(self, text: str, apply) -> list[str] | None:
        """Run an edit as an undoable command; refused edits show the core's message."""
        try:
            messages = apply()  # validated by the core; raises ValueError when refused
        except ValueError as exc:
            self.message_label.setText(str(exc))
            return None
        self.undo_stack.push(SpecCommand(self, text))
        self.message_label.setText("\n".join(messages))
        self.messages.emit(messages)
        return messages

    def apply_bulk(self) -> list[str] | None:
        """Set the filled bulk values on all selected structures."""
        indices = self.selected()
        values = {k: v for k, v in dataclasses.asdict(self.bulk_form.candidate()).items()
                  if v is not None}
        if not indices or not values:
            self.message_label.setText(self.tr("Select structures and set at least one value."))
            return None
        return self.run(self.tr("set {n} value(s) on {k} structure(s)").format(
            n=len(values), k=len(indices)), lambda: self.model.set_structures(indices, **values))

    def _move(self, step: int) -> None:
        rows = self.selected()
        if len(rows) == 1:
            index = rows[0]
            self.run(self.tr("move"), lambda: self.model.move(index, step))
            self.select([index + step])


class StructureEditor(QWidget):
    """Form of one ``StructureSpec`` with a height-map / footprint preview (T194).

    Signals
    -------
    edited(int, object)
        Index and the new, validated ``StructureSpec``.
    """

    edited = Signal(int, object)

    _NOT_IN_FORM = ("structure", "height_data", "factory", "layer_power", "slicer",
                    "strategy_params")

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        from ...experiment_spec import StructureSpec

        self.index: int | None = None
        self.form = ParamForm(StructureSpec, StructureSpec(name="new"),
                              exclude=self._NOT_IN_FORM, show_advanced=True, parent=self)
        self.apply_button = QPushButton(self.tr("Apply to structure"), self)
        self.message = QLabel("", self)
        self.message.setWordWrap(True)
        self.message.setStyleSheet("color: #c0392b")
        self.preview = ImageView(self, title=self.tr("Preview"))
        layout = QVBoxLayout(self)
        layout.addWidget(self.form)
        layout.addWidget(self.apply_button)
        layout.addWidget(self.message)
        layout.addWidget(self.preview, 1)
        self.form.invalid.connect(self.message.setText)
        self.apply_button.clicked.connect(self.apply)

    def show_structure(self, index: int, structure: Any, cell: Any = None) -> None:
        """Edit structure ``index``; preview its height map or its cell footprint."""
        self.index = index
        self.form.set_value(structure)
        self.message.setText("")
        data = structure.height_data
        if isinstance(data, np.ndarray) and data.ndim == 2:
            size = cell.size_um if cell is not None else float(max(data.shape))
            pixel = (size / data.shape[0], size / data.shape[1])
            origin = ((cell.center_um[1] - size / 2 + pixel[0] / 2) if cell is not None else 0.0,
                      (cell.center_um[0] - size / 2 + pixel[1] / 2) if cell is not None else 0.0)
            self.preview.set_image(data.astype(float), pixel_um=pixel, origin_um=origin,
                                   unit="µm", cmap="viridis")
            self.preview.plot.setTitle(self.tr("Height map"))
        elif cell is not None:
            footprint = np.ones((2, 2))
            h = cell.size_um / 2
            self.preview.set_image(footprint, pixel_um=(cell.size_um / 2, cell.size_um / 2),
                                   origin_um=(cell.center_um[1] - h / 2, cell.center_um[0] - h / 2))
            self.preview.plot.setTitle(self.tr("Cell footprint (no height map)"))

    def apply(self) -> Any:
        """Validate the form (core) and emit the new structure."""
        if self.index is None:
            return None
        try:
            structure = self.form.candidate()
            validate = getattr(structure, "validate", None)
            if callable(validate):
                validate()
        except Exception as exc:  # noqa: BLE001 - the core's message with the next action
            self.message.setText(str(exc))
            return None
        self.message.setText("")
        self.edited.emit(self.index, structure)
        return structure
