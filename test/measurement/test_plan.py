"""Capture-position plan generator (T85): coverage, ring anchoring, reproducibility."""
import json
from pathlib import Path

import pytest

from nanofactorysystem.measurement import (PlanSettings, background_group, coverage, default_jitter_um, dhm_fov_um,
                                           plan_group, positions_xy)

CONTRACTS = Path(__file__).parents[1] / "storage" / "data" / "contracts"
MATERIAL = json.loads((CONTRACTS / "GroupSpec.example.json").read_text("utf-8"))["structure"]["material"]
FOV_63X = dhm_fov_um(0.0869, 1024)  # ≈ 89 µm


def square(cx, cy, side):
    h = side / 2
    return [[[cy - h, cx - h], [cy + h, cx - h], [cy + h, cx + h], [cy - h, cx + h]]]


def plan(footprint, **kwargs):
    kwargs.setdefault("settings", PlanSettings())
    return plan_group(footprint, fov_um=FOV_63X, z_um=32.5, structure_id="s", layer_index=4, material=MATERIAL,
                      created_utc="2026-12-02T00:00:00Z", **kwargs)


def test_small_structure_gets_nine_positions_ring_first():
    group = plan(square(1200, 850, 20))
    assert group["group_kind"] == "layer" and len(group["positions"]) == 9
    assert [p["role"] for p in group["positions"]] == ["ring"] * 8 + ["center"]
    assert group["positions"][-1]["planned_um"] == {"x": 1200.0, "y": 850.0, "z": 32.5}
    step = 0.1 * FOV_63X
    xs = sorted({round(x, 6) for x, _ in positions_xy(group)})
    assert xs == pytest.approx([1200 - step, 1200, 1200 + step])
    assert all(p["n_frames"] == 10 for p in group["positions"])
    assert group["stitching"] == {"min_positions": 9, "min_coverage": 4, "min_overlap_um": 23.0,
                                  "border_band_um": 6.5, "unwrap": "fast2d"}
    assert coverage(square(1200, 850, 20), positions_xy(group), FOV_63X, 6.5) == 9


def test_more_positions_add_a_second_ring():
    group = plan(square(0, 0, 5), settings=PlanSettings(min_positions=20))
    roles = [p["role"] for p in group["positions"]]
    assert len(roles) == 25 and roles[:16] == ["ring"] * 16 and roles[16:24] == ["inner"] * 8


def test_large_structure_ring_on_the_border_and_min_coverage():
    footprint = square(0, 0, 300)
    group = plan(footprint)
    ring = [p for p in group["positions"] if p["role"] == "ring"]
    for p in ring:  # every ring tile centre lies on the bounding box: ≈ 50 % substrate
        x, y = p["planned_um"]["x"], p["planned_um"]["y"]
        assert min(abs(abs(x) - 150), abs(abs(y) - 150)) < 1e-6
    roles = [p["role"] for p in group["positions"]]
    assert roles.index("inner") > roles.index("ring") and roles[-1] == "extra"
    assert coverage(footprint, positions_xy(group), FOV_63X, 6.5) >= 4
    step = FOV_63X - 23.0
    neighbours = [ring[i + 1]["planned_um"]["x"] - ring[i]["planned_um"]["x"] for i in range(3)]
    assert all(0 < d <= step + 1e-9 for d in neighbours)


def test_overlap_follows_the_border_band():
    assert PlanSettings(border_band_um=10).overlap_um() == 30.0
    assert PlanSettings(border_band_um=1, min_overlap_um=40).overlap_um() == 40.0
    with pytest.raises(ValueError, match="no step"):
        plan_group(square(0, 0, 500), fov_um=20, z_um=0, structure_id="s", layer_index=0, material=MATERIAL)


def test_jitter_is_reproducible_from_the_seed():
    settings = PlanSettings(jitter_um=default_jitter_um("Zeiss 63x"))
    a = plan(square(0, 0, 300), settings=settings, seed=7)
    b = plan(square(0, 0, 300), settings=settings, seed=7)
    c = plan(square(0, 0, 300), settings=settings, seed=8)
    plain = plan(square(0, 0, 300))
    assert a == b and a["jitter_seed"] == 7 and a["positions"] != c["positions"]
    for jittered, exact in zip(positions_xy(a), positions_xy(plain)):
        assert abs(jittered[0] - exact[0]) <= 1.0 and abs(jittered[1] - exact[1]) <= 1.0
    assert plain["jitter_seed"] is None
    assert default_jitter_um("Zeiss 20x") == 3.0


def test_single_shot_and_background_group():
    single = plan(square(5, 6, 300), single_shot=True, n_frames=1, exposure_us=120.0)
    assert single["group_kind"] == "single"
    assert single["positions"] == [{"tile_index": 0, "planned_um": {"x": 5.0, "y": 6.0, "z": 32.5},
                                    "role": "single", "n_frames": 1, "exposure_us": 120.0}]
    group = plan(square(0, 0, 20))
    background = background_group(group, created_utc="t")
    assert background["group_kind"] == "background" and background["positions"] == group["positions"]
    assert group["group_kind"] == "layer"  # not changed


def test_l_shaped_footprint_is_covered():
    footprint = [[[0, 0], [200, 0], [200, 60], [60, 60], [60, 200], [0, 200]]]  # [y, x]
    group = plan(footprint)
    assert coverage(footprint, positions_xy(group), FOV_63X, 6.5) >= 4


def test_matches_the_contract_when_dhmconnect_is_installed():
    schemas = pytest.importorskip("dhmconnect.schemas")
    schemas.validate(plan(square(0, 0, 300), seed=3, settings=PlanSettings(jitter_um=1.0)), "GroupSpec")
