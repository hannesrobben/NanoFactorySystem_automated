"""Dry run of the galvo ↔ stage lab check (mains/lab_checks/galvo_stage_check.py, T213 / T204)."""
import importlib.util
from pathlib import Path

import pytest

from nanofactorysystem.storage import ExperimentStore

SCRIPT = Path(__file__).parents[2] / "mains" / "lab_checks" / "galvo_stage_check.py"


def load():
    spec = importlib.util.spec_from_file_location("galvo_stage_check", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_layout_is_valid(test_config, tmp_path):
    module = load()
    folders, results = module.main(data_root=tmp_path / "root", layout_only=True)
    assert folders == [] and results == {}


@pytest.mark.slow
def test_dry_run_prints_both_experiments(test_config, dummy_backend, no_sleep, tmp_path, monkeypatch):
    import matplotlib
    matplotlib.use("Agg")
    module = load()
    monkeypatch.setattr(module, "USER", "Test")
    folders, results = module.main(backend=dummy_backend, plane=dummy_backend.world.sample.plane(),
                                   data_root=tmp_path / "root", evaluate=False)
    first, second = (ExperimentStore.open(f).read() for f in folders)
    assert first.status == second.status == "finished"
    assert [s.name for s in first.structures if s.type == "NORMAL"] == ["galvo_calibration", "vernier_identity"]
    assert [s.name for s in second.structures if s.type == "NORMAL"] == ["vernier_calibrated"]
    assert results == {} and module.report(results) == "nothing evaluated"
