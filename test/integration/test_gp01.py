"""Golden Print GP-01 script mains/Experiments/golden_base/gp01.py (T216)."""
import dataclasses
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from nanofactorysystem.aerobasic.programs.drawings.height_map import HeightMap_IFOV
from nanofactorysystem.experiment_spec import ExperimentSpec
from nanofactorysystem.structure_factories import BuildContext
from nanofactorysystem.substrate_plan import check_layout

MAINS = Path(__file__).parents[2] / "mains"


def context(objective="Zeiss 63x"):
    return BuildContext(objective=objective, setup="IFOV_on", power_min_mw=0.0, power_max_mw=20.0)


@pytest.fixture
def gp01(monkeypatch):
    monkeypatch.syspath_prepend(str(MAINS))
    spec = importlib.util.spec_from_file_location("gp01", MAINS / "Experiments" / "golden_base" / "gp01.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_height_maps(gp01):
    assert np.array_equal(gp01.steps_map(), [[0.5, 1.0], [2.0, 4.0]])
    stair = gp01.stair_map()
    assert stair.shape == (1, 8) and np.allclose(np.diff(stair[0]), 0.25) and stair[0, -1] == 2.0
    doe = gp01.doe_map()
    assert doe.shape == (5, 5) and set(np.unique(doe)) <= {0.0, 0.5, 1.0, 1.5, 2.0, 2.5}
    # every height is reached by 0.25 µm slices
    for heights in (gp01.steps_map(), stair, doe):
        assert np.allclose(np.mod(heights / gp01.SLICE_UM, 1.0), 0.0)


def test_marks_are_binary_and_the_l_mark_is_asymmetric(gp01):
    cross = gp01.cross_square_map(30.0, 2.0, 1.0, 0.5)
    assert cross.shape == (60, 60) and set(np.unique(cross)) == {0.0, 1.0}
    assert np.array_equal(cross, cross[::-1, :]) and np.array_equal(cross, cross.T)  # symmetric target
    mark = gp01.l_mark_map(20.0, 3.0, 1.0, 0.5)
    assert set(np.unique(mark)) == {0.0, 1.0}
    variants = [np.rot90(mark, k) for k in range(1, 4)] + [mark[::-1, :], mark[:, ::-1], mark.T]
    assert not any(np.array_equal(mark, v) for v in variants)
    # the vertical bar is at -x (left columns), the foot at -y (bottom rows)
    assert mark[:, 0].sum() > 0 and mark[-1, :].sum() > 0 and mark[0, -1] == 0


def test_fresnel_zones(gp01):
    heights = gp01.fresnel_map(60.0, 500.0, 0.674994, 1.5, 1.0, 0.5)
    zone = 0.674994 / 0.5
    assert heights.max() < zone and heights.min() >= 0.0
    assert heights[0, 0] == 0.0  # outside the aperture
    with pytest.raises(ValueError, match="larger"):
        gp01.fresnel_map(60.0, 500.0, 0.674994, 1.0, 1.0, 0.5)


def test_checkerboard_with_empty_neighbours(gp01, test_config):
    spec = gp01.experiment_spec("Zeiss 63x").resolved()
    assert spec.grid == (4, 4) and len(spec.structures) == 16
    names = [s.name if s.factory is not None else None for s in spec.structures]
    assert [n for n in names if n] == ["S1_a", "S2", "S3", "S1_b", "S4", "S5", "S1_c"]  # S6 without indices
    for index, name in enumerate(names):
        row, column = divmod(index, 4)
        if name is not None:
            assert (row + column) % 2 == 0
            neighbours = [(row + dr, column + dc) for dr, dc in ((0, 1), (0, -1), (1, 0), (-1, 0))]
            assert any(names[r * 4 + c] is None for r, c in neighbours if 0 <= r < 4 and 0 <= c < 4)


def test_dhm_protocol_a_and_captures(gp01, test_config):
    spec = gp01.experiment_spec("Zeiss 63x")
    assert spec.dhm_usage and spec.camera_capture and spec.overview_capture
    recipes = spec.dhm_recipes
    assert recipes["default"]["n_frames"] == 32 and recipes["default"]["mode"] == "legacy_raw"
    assert recipes["phases"] == {"layer": {"mode": "off"}}


def test_s6_needs_both_indices(gp01, monkeypatch, test_config):
    with pytest.raises(ValueError, match="FRESNEL"):
        gp01.height_map_of("S6", "Zeiss 63x")
    monkeypatch.setattr(gp01, "FRESNEL_N_STRUCTURE", 1.5)
    monkeypatch.setattr(gp01, "FRESNEL_N_SURROUND", 1.0)
    assert "S6" in gp01.structure_names()
    lens = gp01.gp01_structure(name="S6", objective="Zeiss 63x", power_mw=0.5, hatch_um=0.2).build(context())
    assert lens.width == pytest.approx(60.0)


@pytest.mark.parametrize("objective, scale", [("Zeiss 63x", 1.0), ("Zeiss 20x", 3.0)])
def test_structures_build_with_the_scaled_sizes(gp01, objective, scale):
    s1 = gp01.gp01_structure(name="S1_b", objective=objective, power_mw=0.5, hatch_um=0.2).build(context(objective))
    assert isinstance(s1, HeightMap_IFOV)
    assert s1.width == s1.length == pytest.approx(40.0 * scale)
    assert s1.center.Z == -1.0 and s1.socket_height == 1.0 and s1.max_height == pytest.approx(4.0)
    s2 = gp01.gp01_structure(name="S2", objective=objective, power_mw=0.5, hatch_um=0.2).build(context(objective))
    assert (s2.width, s2.length) == pytest.approx((48.0 * scale, 12.0 * scale))


def test_wrong_objective_is_refused(gp01):
    with pytest.raises(ValueError, match="set up for Zeiss 63x"):
        gp01.gp01_structure(name="S1_a", objective="Zeiss 63x", power_mw=0.5,
                            hatch_um=0.2).build(context("Zeiss 20x"))
    with pytest.raises(ValueError, match="set up for"):
        gp01.experiment_spec("Nikon 20x")


def test_lab_run_needs_the_lp4_parameters(gp01):
    with pytest.raises(RuntimeError, match="LP4"):
        gp01.main("Zeiss 63x")


def test_spec_round_trip_and_layout(gp01, test_config):
    for objective in ("Zeiss 63x", "Zeiss 20x"):
        spec = gp01.experiment_spec(objective)
        again = ExperimentSpec.from_json(json.loads(json.dumps(spec.to_json())))
        assert again.to_json() == spec.to_json()
        running = SimpleNamespace(objective=objective, setup="IFOV_on")
        built = [s.drawable(spec.program_source, spec.objective, running)
                 for s in (spec.structures[0], again.structures[0])]
        assert built[0].to_json() == built[1].to_json()
        areas = check_layout(gp01.substrate_spec(objective), gp01.experiments(objective))
        assert [a.name for a in areas] == [spec.name]


@pytest.mark.slow
def test_dry_run_takes_32_frames_before_and_after(gp01, test_config, dummy_backend, no_sleep, tmp_path):
    import matplotlib
    matplotlib.use("Agg")
    from nanofactorysystem.experiment_spec import run_experiment
    from nanofactorysystem.storage import ExperimentStore

    spec = gp01.experiment_spec("Zeiss 63x")
    # smaller than in the lab: the first row only (S1_a, empty, S2, empty), no corners
    spec = dataclasses.replace(spec, grid=(1, 4), skip_corner=True, structures=spec.structures[:4])
    folder = run_experiment(spec, user="Test", resin_edges=gp01.RESIN_EDGES, path=tmp_path / "out",
                            backend=dummy_backend, plane=dummy_backend.world.sample.plane(), show_plot=False)
    record = ExperimentStore.open(folder).read()
    assert record.status == "finished"
    dhm = [c for c in record.captures if c.kind == "dhm" and c.structure in ("S1_a", "S2")]
    assert {(c.structure, c.phase) for c in dhm} == {("S1_a", "before"), ("S1_a", "after"),
                                                      ("S2", "before"), ("S2", "after")}
    assert all(c.image_count == 32 for c in dhm)
