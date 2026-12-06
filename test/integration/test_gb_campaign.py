"""Capture protocols B-F of the golden base, mains/Experiments/golden_base/gb_campaign.py (T217)."""
import dataclasses
import importlib.util
import json
from pathlib import Path

import pytest

MAINS = Path(__file__).parents[2] / "mains"


def _load(monkeypatch, name):
    monkeypatch.syspath_prepend(str(MAINS))
    spec = importlib.util.spec_from_file_location(name, MAINS / "Experiments" / "golden_base" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_grid_offsets(monkeypatch):
    campaign = _load(monkeypatch, "gb_campaign")
    offsets = campaign.grid_offsets(2.0)
    assert len(offsets) == 9 and offsets[0] == (-2.0, -2.0) and offsets[4] == (0.0, 0.0)
    assert offsets[-1] == (2.0, 2.0)


@pytest.mark.slow
def test_protocols_on_a_dry_run_gp01(monkeypatch, test_config, dummy_backend, no_sleep, tmp_path):
    import matplotlib
    matplotlib.use("Agg")
    from nanofactorysystem.experiment_spec import run_experiment
    from nanofactorysystem.storage import ExperimentStore
    from nanofactorysystem.storage import golden_base as gb

    gp01 = _load(monkeypatch, "gp01")
    campaign = _load(monkeypatch, "gb_campaign")
    spec = gp01.experiment_spec("Zeiss 63x")
    spec = dataclasses.replace(spec, skip_corner=True, structures=spec.structures[:9])   # S1_a, S2, S3, S1_b, S4
    folder = run_experiment(spec, user="Test", resin_edges=gp01.RESIN_EDGES, path=tmp_path / "gp01",
                            backend=dummy_backend, plane=dummy_backend.world.sample.plane(), show_plot=False)
    questions = []
    monkeypatch.setattr(campaign, "D_INTERVAL_S", 1.0)
    campaign.run(folder, ["C", "D", "E", "F"], backend=dummy_backend,
                 confirm=lambda message: questions.append(message) or True)
    assert len(questions) == 3                                   # dark, flat, unblock

    protocols = gb.campaign_protocols(folder)
    captures = {c.capture_id: c for c in ExperimentStore.open(folder).read().captures}
    by_protocol = {}
    for capture_id, entry in protocols.items():
        by_protocol.setdefault(entry["protocol"], []).append(captures[capture_id])
    dhm = {p: [c for c in cs if c.kind == "dhm"] for p, cs in by_protocol.items()}
    # C: 9 z x 2 structures x (object + background), 8 frames
    assert len(dhm["C"]) == 9 * 2 * 2 and {c.image_count for c in dhm["C"]} == {8}
    dz = sorted({round(e["dz_um"]) for e in protocols.values() if e["protocol"] == "C"})
    assert dz == list(range(-4, 5))
    z = sorted({round(c.actual_um["Z"] - 20000.0) for c in dhm["C"]})
    assert z[0] - z[-1] == -8                                   # the stage really moved over 8 µm
    # D: 3 repetitions x 2 x 9 positions, 32 frames
    assert len(dhm["D"]) == 3 * 2 * 9 and {c.image_count for c in dhm["D"]} == {32}
    # E: 9 offsets of 4 µm with DHM and camera
    assert len(dhm["E"]) == 9 and len(by_protocol["E"]) == 18
    assert max(abs(c.offset_um[0]) for c in dhm["E"]) == 4.0
    # F: dark and flat, 10 frames each
    roles = sorted(protocols[c.capture_id]["role"] for c in dhm["F"])
    assert roles == ["dark", "flat"] and {c.image_count for c in dhm["F"]} == {10}

    # the export carries the protocol into the sidecars; GP-01 captures are protocol A
    gb.export_raw(folder, tmp_path / "raw", kinds=["dhm"])
    sidecars = [json.loads(p.read_text(encoding="utf-8")) for p in (tmp_path / "raw").glob("*.json")
                if p.name not in ("experiment_record.json", "skipped_captures.json")]
    seen = {s["protocol"]["protocol"] for s in sidecars}
    assert seen == {"A", "C", "D", "E", "F"}
    a_roles = {s["protocol"]["role"] for s in sidecars if s["protocol"]["protocol"] == "A"}
    assert a_roles == {"background", "object"}


def test_protocol_b_needs_confirmation(monkeypatch):
    campaign = _load(monkeypatch, "gb_campaign")

    class FakeStore:
        def read(self):
            from types import SimpleNamespace
            structures = [SimpleNamespace(name=n, type="IFOV", center_um=(x, 0.0, 0.0))
                          for n, x in (("S1_a", 0.0), ("S2", 300.0))]
            return SimpleNamespace(objective={"key": "Zeiss 63x"}, structures=structures, captures=[])

    from types import SimpleNamespace
    experiment = SimpleNamespace(path=".", store=FakeStore())
    run = campaign.Campaign(experiment, confirm=lambda message: False, shift_um=(5.0, -3.0))
    assert run.pitch_um == 150.0
    assert run._coordinate("S1_a", background=True) == {"X": 0.155, "Y": -0.003}
    with pytest.raises(RuntimeError, match="protocol B"):
        run.run(["B"])
    with pytest.raises(ValueError, match="unknown protocol"):
        run.run(["Z"])
