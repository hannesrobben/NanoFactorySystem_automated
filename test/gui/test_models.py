"""Planning model without Qt (T193, T194)."""

import pytest

from nanofactorysystem.gui.models import SpecModel, structure_row, validation_messages


def test_rows_layout_and_validation(chain_spec):
    model = SpecModel(chain_spec)
    assert validation_messages(chain_spec) == []
    assert structure_row(chain_spec.structures[0])[0] == chain_spec.structures[0].name
    layout = model.layout()
    assert len(layout.cells) == 9
    first = chain_spec.structures[0].name
    cell = model.cell_of(first)
    assert model.structures_in([cell]) == [0]


def test_multi_edit_undo_redo_and_refusal(chain_spec):
    model = SpecModel(chain_spec)
    model.set_structures([0, 1], power_mw=0.42)
    assert [s.power_mw for s in model.spec.structures[:2]] == [0.42, 0.42]
    assert model.dirty and model.can_undo
    model.undo()
    assert model.spec.structures[0].power_mw != 0.42 and model.can_redo
    model.redo()
    assert model.spec.structures[0].power_mw == 0.42
    with pytest.raises(ValueError, match="do not fit"):
        model.duplicate([0])  # 3 x 3 grid is full: the core refuses
    assert len(model.spec.structures) == 9
    with pytest.raises(ValueError, match="unknown structure fields"):
        model.set_structures([0], colour="red")


def test_move_remove_save_and_load(chain_spec, tmp_path):
    model = SpecModel(chain_spec)
    names = [s.name for s in model.spec.structures]
    model.move(0, 1)
    assert [s.name for s in model.spec.structures][:2] == [names[1], names[0]]
    model.remove([8])
    assert len(model.spec.structures) == 8
    path = model.save(tmp_path / "spec.json")
    loaded = SpecModel.load(path)
    assert [s.name for s in loaded.spec.structures] == [s.name for s in model.spec.structures]
    assert not model.dirty
