"""3D models of the HollowRect variants (T233): volume, closed mesh, written STL."""
import importlib
import struct
import sys
from collections import Counter
from pathlib import Path

import numpy as np
import pytest

MAINS = Path(__file__).parents[2] / "mains"


@pytest.fixture
def models(monkeypatch):
    monkeypatch.syspath_prepend(str(MAINS))
    for name in ("Experiments.hollow_rect.export_models", "Experiments.hollow_rect.chain_hollow_rect"):
        sys.modules.pop(name, None)
    return importlib.import_module("Experiments.hollow_rect.export_models")


FULL, WALLS = 60 * 60, 60 * 60 - 40 * 20  # floor / ceiling area, U-wall area (µm²): channel 40 × 20


@pytest.mark.parametrize("kind, volume", [
    ("reference", FULL * 6 + WALLS * 3),            # floor 3 µm, walls 3 µm, ceiling 3 µm
    ("gap", FULL * 6 + WALLS * 2.2),                # 4 wall layers (0.8 µm) below the ceiling left out
    ("defect", FULL * 6 + WALLS * 3 - 5 * 20 * 1.6),  # 5 µm wide opening through the 20 µm wall, 8 layers
])
def test_volume_and_closed_mesh(models, kind, volume):
    grid = models.occupancy(models.structure(kind))
    xs, ys, zs, filled = grid
    assert models.volume_um3(*grid) == pytest.approx(volume, rel=1e-9)
    assert zs[0] == pytest.approx(-1.0) and zs[-1] == pytest.approx(8.0)
    tris = models.triangles(*grid)
    signed = np.einsum("ij,ij->i", tris[:, 0], np.cross(tris[:, 1], tris[:, 2])).sum() / 6
    assert signed == pytest.approx(volume, rel=1e-9)  # normals point outwards
    edges = Counter((tuple(t[a]), tuple(t[b])) for t in tris for a, b in ((0, 1), (1, 2), (2, 0)))
    assert all(edges[(b, a)] == n for (a, b), n in edges.items())  # watertight


def test_export_writes_binary_stl(models, tmp_path):
    files = models.export(tmp_path)
    assert [f.name for f in files] == [f"hollow_rect_{k}.stl" for k in ("reference", "gap", "defect")]
    data = files[0].read_bytes()
    (count,) = struct.unpack("<I", data[80:84])
    assert len(data) == 84 + 50 * count and count > 0
