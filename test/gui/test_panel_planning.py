"""Map, table, multi-edit, editor and the main window (offscreen; T192–T194)."""

import json

import numpy as np
import pytest
from PySide6.QtCore import QSettings

from nanofactorysystem.gui.app import SystemWindow
from nanofactorysystem.gui.models import SpecModel


@pytest.fixture
def window(qtbot, tmp_path):
    win = SystemWindow(session_path=tmp_path / "session.json",
                       settings=QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat))
    qtbot.addWidget(win)
    return win


@pytest.fixture
def loaded(window, chain_spec, tmp_path):
    path = SpecModel(chain_spec).save(tmp_path / "rect.json")
    window.open_spec(path)
    return window, window.experiment_ws


def test_window_header_tabs_and_disconnected_start(window):
    assert [window.tabs.tabText(i) for i in range(4)] == ["Substrate", "Experiment", "Run",
                                                          "Results"]
    assert "backend disconnected" in window.header_label.text()
    assert window.connect_button.isEnabled() and window.backend == "disconnected"
    assert window.file_menu.actions()[0].text() == "&Open experiment spec…"


def test_map_draws_one_item_for_all_cells_and_syncs_with_the_table(loaded):
    window, ws = loaded
    assert len(ws.map.layout_data.cells) == 9
    xs, _ = ws.map.cells_item.getData()
    assert np.isnan(xs).sum() == 9  # one polyline, NaN between cells
    ws.table.select([2], emit=True)
    name = ws.model.spec.structures[2].name
    selected = [c for c in ws.map.layout_data.cells if c.index in ws.map.selected]
    assert len(selected) == 1 and name in selected[0].structures
    assert ws.editor.index == 2
    cell = next(c for c in ws.map.layout_data.cells if ws.model.spec.structures[5].name in c.structures)
    ws.map.select([cell.index])
    assert ws.table.selected() == [5]
    ws.map.select_frame(-1e9, -1e9, 1e9, 1e9)
    assert ws.table.selected() == list(range(9))
    x, y = cell.center_um
    assert ws.map.cell_at(x, y).index == cell.index


def test_multi_edit_undo_and_core_refusal(loaded):
    window, ws = loaded
    ws.table.select([0, 1, 2])
    ws.table.bulk_form.editors["power_mw"].set_box.setChecked(True)
    ws.table.bulk_form.editors["power_mw"].widget.setValue(0.33)
    ws.table.apply_bulk()
    assert [s.power_mw for s in ws.model.spec.structures[:3]] == [0.33] * 3
    assert ws.table.table.item(1, 2).text() == "0.33"
    assert "*" in window.header_label.text()
    ws.table.undo_stack.undo()
    assert ws.model.spec.structures[0].power_mw != 0.33
    ws.table.undo_stack.redo()
    assert ws.model.spec.structures[0].power_mw == 0.33
    ws.table.select([0])
    ws.table.dup_button.click()  # grid full: the core's message, no change, no undo step
    assert "do not fit" in ws.table.message_label.text()
    assert len(ws.model.spec.structures) == 9


def test_structure_editor_applies_validated_values(loaded):
    window, ws = loaded
    ws.table.select([4], emit=True)
    ws.editor.form.editors["repeat"].widget.setValue(0)
    ws.editor.form.editors["power_mw"].set_box.setChecked(True)
    ws.editor.form.editors["power_mw"].widget.setValue(0.25)
    ws.editor.apply()
    assert ws.model.spec.structures[4].power_mw == 0.25
    assert ws.editor.preview.data is not None


def test_experiment_properties_and_save(loaded, tmp_path):
    window, ws = loaded
    ws.properties.editors["description"].widget.setText("GUI test")
    ws.properties.editors["description"].widget.editingFinished.emit()
    assert ws.model.spec.description == "GUI test"
    window.save()
    stored = json.loads(ws.model.path.read_text(encoding="utf-8"))
    assert "GUI test" in json.dumps(stored)


def test_substrate_plan_check(window, chain_spec):
    from nanofactorysystem.substrate_plan import SubstrateExperiment, SubstrateSpec
    import dataclasses

    fields = {f.name for f in dataclasses.fields(SubstrateSpec)}
    kwargs = {"label": "HR26-T", "user": "test", "objective": chain_spec.objective}
    if "resin_edges" in fields:
        cx, cy = chain_spec.center.X, chain_spec.center.Y
        kwargs["resin_edges"] = [(cx - 5000, cy), (cx + 5000, cy), (cx, cy - 5000), (cx, cy + 5000)]
    substrate = SubstrateSpec(**{k: v for k, v in kwargs.items() if k in fields})
    window.substrate_ws.set_plan(substrate, [SubstrateExperiment(chain_spec)])
    assert window.substrate_ws.list.count() == 1
    assert window.substrate_ws.result.text()
