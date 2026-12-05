""" Evaluation pipeline on ExperimentFile (T67): structure heights against the target. """

import sys
from pathlib import Path

import numpy as np
import pytest

from nanofactorysystem.evaluation import (compare_over_substrate, evaluate_structure_heights, layer_groups,
                                          mira_evaluator, result_name)
from nanofactorysystem.storage import ExperimentFile

sys.path.insert(0, str(Path(__file__).parent / "storage"))
from dhm_example import write_dhm_example  # noqa: E402


def fake_evaluator(header, buffers, target, context, settings):
    """ Stand-in for MIRA: deviation = phase − target, statistics of it. """

    phase = np.asarray(buffers["phase_rad"], float)
    deviation = (phase - target).astype(np.float32)
    stats = {"rmse": float(np.sqrt(np.mean(deviation ** 2))), "mae": float(np.mean(np.abs(deviation))),
             "sigma": float(deviation.std()), "mean": float(deviation.mean()), "n_valid": int(deviation.size)}
    return ({"message_type": "DeviationReport", "domain": "phase", "stats": stats,
             "group_id": header.get("group_id")},
            {"deviation": deviation, "valid": np.ones(deviation.shape, bool)})


@pytest.fixture
def example(tmp_path):
    return write_dhm_example(tmp_path / "experiment")


def test_layer_groups_lists_the_measured_layers(example):
    rows = layer_groups(ExperimentFile(example))
    assert rows == [{"group_id": "grp-0001", "structure": "pillar_03", "layer_id": 4, "phase": "layer",
                     "kind": "layer"}]
    assert layer_groups(ExperimentFile(example), structure="other") == []


def test_heights_are_evaluated_and_stored_under_analysis(example):
    header, buffers, _ = ExperimentFile(example)._store_call("read_layer_product", "grp-0001")
    target = np.zeros_like(np.asarray(buffers["phase_rad"], float))
    results = evaluate_structure_heights(example.parent, {("pillar_03", 4): target}, evaluator=fake_evaluator,
                                         settings={"k": 2.0}, context={"phase_sign": -1})
    assert len(results) == 1 and results[0].skipped == ""
    assert results[0].path == "/analysis/structures/pillar_03/" + result_name(4)
    data, attrs = ExperimentFile(example).load_result(result_name(4), structure="pillar_03")
    assert data["deviation"].shape == target.shape and data["valid"].all()
    assert attrs["settings"] == {"k": 2.0} and attrs["context"] == {"phase_sign": -1}
    assert attrs["evaluator"] == "fake_evaluator" and attrs["group_id"] == "grp-0001"
    assert attrs["stats"]["rmse"] == pytest.approx(results[0].stats["rmse"])
    assert attrs["report"]["domain"] == "phase"


def test_a_layer_without_target_is_skipped(example):
    results = evaluate_structure_heights(example, lambda structure, layer: None, evaluator=fake_evaluator)
    assert results[0].skipped == "no target" and results[0].path is None
    assert ExperimentFile(example).results() == []


def test_default_evaluator_names_the_missing_mira(monkeypatch):
    monkeypatch.setitem(sys.modules, "mira", None)
    monkeypatch.setitem(sys.modules, "mira.api", None)
    with pytest.raises(ImportError, match="needs mira"):
        mira_evaluator({}, {}, None, {}, {})


def test_results_are_compared_over_a_substrate(tmp_path):
    from nanofactorysystem.storage.substrate_store import SubstrateStore

    store = SubstrateStore(tmp_path)
    label = store.create("Hannes", "HR").label
    rmse = []
    for i, letter in enumerate("AB"):
        folder_name = f"{label}-{letter}_20261205-080{i}"
        file = write_dhm_example(tmp_path / label / folder_name)
        store.register_experiment(label, {"uuid": f"u{i}", "label": f"{label}-{letter}", "path": folder_name,
                                          "started": f"2026-12-05T08:0{i}:00.000Z", "objective": "Zeiss 63x",
                                          "status": "finished"})
        _, buffers, _ = ExperimentFile(file)._store_call("read_layer_product", "grp-0001")
        target = np.full(np.shape(buffers["phase_rad"]), 0.1 * i)
        rmse.append(evaluate_structure_heights(file, {("pillar_03", 4): target},
                                               evaluator=fake_evaluator)[0].stats["rmse"])
    rows = compare_over_substrate(tmp_path, label)
    assert [r["experiment"] for r in rows] == [f"{label}-A", f"{label}-B"]
    assert [r["rmse"] for r in rows] == pytest.approx(rmse)
    assert {r["structure"] for r in rows} == {"pillar_03"} and {r["layer_id"] for r in rows} == {4}
    assert compare_over_substrate(tmp_path, label, structure="other") == []
