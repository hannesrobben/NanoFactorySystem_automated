"""One layout model for substrate, experiment and structures (T184)."""
import importlib.util
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from nanofactorysystem.layout import (
    ExperimentLayout,
    Rect,
    SubstrateLayout,
    field_layout,
    layout_from_record,
    plan_substrate_layout,
    spec_layout,
)
from nanofactorysystem.storage.records import CornerRecord, LayoutRecord
from nanofactorysystem.storage.substrate_store import layout_area_um
from nanofactorysystem.substrate_plan import Area, experiment_area, marker_clearance
from nanofactorysystem.experiment import QR_CODE_WIDTH_UM

MAINS = Path(__file__).resolve().parents[1] / "mains"


def _load(name, relative, monkeypatch):
    monkeypatch.syspath_prepend(str(MAINS))
    spec = importlib.util.spec_from_file_location(name, MAINS / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _example_specs(monkeypatch):
    default = _load("default_experiment", "Experiments/default_experiment.py", monkeypatch)
    chain = _load("chain_rectangle_doe_lens", "Experiments/chain_rectangle_doe_lens.py", monkeypatch)
    specs = [default.experiment_spec()] + [chain.experiment_spec(k) for k in ("rectangle", "doe", "lens")]
    # both marker cases and an off-centre position with non-integer sizes
    extra = [replace(s, skip_corner=not s.resolved().skip_corner) for s in specs]
    return specs + extra


# --- the former implementations, kept verbatim as the reference --------------------------------------
def _old_experiment_area(spec):
    resolved = spec.resolved()
    rows, cols = resolved.grid
    step = resolved.structure_size_um + resolved.padding_um
    half = np.array([cols * step - resolved.padding_um + 2 * resolved.margin_um,
                     rows * step - resolved.padding_um + 2 * resolved.margin_um]) / 2
    half = half + marker_clearance(resolved)
    center = np.array(resolved.center.as_tuple(), dtype=float)
    return Area(resolved.name, tuple(map(float, center - half)), tuple(map(float, center + half)))


def _old_layout_area_um(layout, clearance_um):
    rectangle = np.asarray(layout.rectangle_um, dtype=float)
    clearance = clearance_um if layout.corners or layout.qrcode_um is not None else 0.0
    return [[float(v) for v in rectangle.min(axis=0) - clearance],
            [float(v) for v in rectangle.max(axis=0) + clearance]]


def _record(rectangle, markers=True):
    corners = [CornerRecord(f"corner_{p}", p, tuple(r), (r[0] + 0.25, r[1] + 0.25), 0.0, p == "TL")
               for p, r in zip(("TL", "TR", "BR", "BL"), rectangle)] if markers else []
    qr = ((rectangle[0][0] + rectangle[1][0]) / 2, rectangle[0][1]) if markers else None
    return LayoutRecord(rectangle_um=np.asarray(rectangle, dtype=float),
                        grid_positions_um=np.asarray([[1.0, 2.0], [3.0, 4.0]]), corners=corners,
                        qrcode_um=qr, qrcode_text="uuid" if markers else "")


# --- tests ----------------------------------------------------------------------------------------------
def test_experiment_area_is_bit_identical_on_all_example_specs(monkeypatch):
    for spec in _example_specs(monkeypatch):
        assert experiment_area(spec) == _old_experiment_area(spec), spec.name


def test_stored_area_is_bit_identical():
    rectangle = [(-1050.3, 19250.1), (1049.7, 19250.1), (1049.7, 20749.9), (-1050.3, 20749.9)]
    for markers in (True, False):
        record = _record(rectangle, markers)
        for clearance in (QR_CODE_WIDTH_UM / 2, 0.0, 33.3):
            assert layout_area_um(record, clearance) == _old_layout_area_um(record, clearance)


def test_spec_and_stored_layout_agree(monkeypatch):
    for spec in _example_specs(monkeypatch):
        plan = spec_layout(spec)
        stored = layout_from_record(_record(plan.rectangle_um, bool(plan.corners)), plan.name)
        assert stored.rect.lower == pytest.approx(plan.rect.lower, abs=1e-9)
        assert stored.rect.upper == pytest.approx(plan.rect.upper, abs=1e-9)
        np.testing.assert_allclose(plan.rect.corners(), plan.rectangle_um, rtol=0, atol=1e-9)
        assert len(plan.markers) == (5 if plan.corners else 0)


def test_markers_of_a_layout():
    layout = layout_from_record(_record([(0, 0), (10, 0), (10, 8), (0, 8)]), "e")
    kinds = [(m.kind, m.position, m.double) for m in layout.markers]
    assert kinds == [("corner", "TL", True), ("corner", "TR", False), ("corner", "BR", False),
                     ("corner", "BL", False), ("qrcode", "QR", False)]
    assert layout.markers[-1].text == "uuid" and layout.markers[-1].center_um == (5.0, 0.0)
    assert layout.markers[0].center_um == (0.25, 0.25)  # actual centre, not the reference point


def test_rect_is_the_one_rectangle_type():
    r = Rect.around((10.0, 20.0), (2.0, 1.0))
    assert (r.lower, r.upper) == ((8.0, 19.0), (12.0, 21.0))
    assert r.size_um == (4.0, 2.0) and r.center_um == (10.0, 20.0)
    assert r.corners() == [(8.0, 19.0), (12.0, 19.0), (12.0, 21.0), (8.0, 21.0)]  # top = smaller y
    assert Rect.from_points(r.corners()) == r
    assert r.widened(1.0).to_json() == [[7.0, 18.0], [13.0, 22.0]]
    assert Area.from_rect("a", r).rect == r
    assert not r.overlaps(Rect((12.0, 19.0), (14.0, 21.0)))
    assert r.overlaps(Rect((11.0, 20.0), (14.0, 22.0)))


def test_substrate_layout_of_a_plan(monkeypatch):
    specs = _example_specs(monkeypatch)[:2]
    shifted = replace(specs[1], name="moved")

    class Substrate:
        label = "TU-26-001"
        resin_edges = [(0.0, 0.0), (1.0, 1.0)]

    tree = plan_substrate_layout(Substrate(), [specs[0], shifted])
    assert isinstance(tree, SubstrateLayout) and tree.label == "TU-26-001"
    assert [e.name for e in tree.experiments] == [specs[0].resolved().name, "moved"]
    assert all(isinstance(e, ExperimentLayout) for e in tree.experiments)
    assert tree.resin_edges_um == [(0.0, 0.0), (1.0, 1.0)]
    same_place = plan_substrate_layout(Substrate(), [specs[0], replace(specs[0], name="twin")])
    assert same_place.overlapping() == [(specs[0].resolved().name, "twin")]


def test_parameter_field_adapter_only_translates():
    from nanofactorysystem.testprint.field import CellSpec, ParameterField

    cells = (CellSpec("F1-r0c0", 0, 0, (-10.0, -12.0), {}, {}, "line"),
             CellSpec("F1-r1c0", 1, 0, (-10.0, 8.0), {}, {}, "line"))
    pf = ParameterField(field_id=1, name="F1_test", cells=cells, label_power_mw=0.5)
    placed = field_layout(pf, (100.0, 200.0))
    assert placed.rect == Rect((75.0, 175.0), (125.0, 225.0))
    assert [(c.cell_id, c.row, c.center_um) for c in placed.cells] == [
        ("F1-r0c0", 0, (90.0, 188.0)), ("F1-r1c0", 1, (90.0, 208.0))]
    # the field's own convention is kept: row 0 has the smaller y
    assert placed.cells[0].center_um[1] < placed.cells[1].center_um[1]
