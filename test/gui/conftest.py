"""System GUI tests: offscreen, skipped without PySide6 / pyqtgraph / pytest-qt / nfqt (T192)."""

import importlib.util
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

for _module in ("PySide6", "pyqtgraph", "pytestqt", "nfqt"):
    if importlib.util.find_spec(_module) is None:
        collect_ignore_glob = ["test_panel*.py", "test_window*.py"]
        break

MAINS = Path(__file__).resolve().parents[2] / "mains"


@pytest.fixture
def chain_spec(monkeypatch):
    """The rectangle experiment of the chain example (named factories, saveable)."""
    monkeypatch.syspath_prepend(str(MAINS))
    spec = importlib.util.spec_from_file_location("chain_rectangle_doe_lens",
                                                  MAINS / "Experiments/chain_rectangle_doe_lens.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.experiment_spec("rectangle")
