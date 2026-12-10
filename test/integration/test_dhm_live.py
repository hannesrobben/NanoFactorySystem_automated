"""Live view of the DHM hologram (T237): spectrum analysis and a headless dry run against the simulated DHM."""
import importlib.util
import json
from pathlib import Path

import numpy as np
import pytest

SCRIPT = Path(__file__).parents[2] / "mains" / "lab_checks" / "dhm_live.py"


@pytest.fixture
def live():
    spec = importlib.util.spec_from_file_location("dhm_live", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _fringes(fx=40, fy=-25, shape=(256, 320), mean=100.0, amplitude=60.0):
    h, w = shape
    y, x = np.mgrid[0:h, 0:w]
    return mean + amplitude * np.cos(2 * np.pi * (fx * x / w + fy * y / h))


def test_first_order_and_modulation_of_synthetic_fringes(live):
    holo = _fringes()
    stats = live.analyse(holo, dc_radius=10)
    assert (abs(stats["first_order_px"][0]), abs(stats["first_order_px"][1])) == (40, 25)
    assert stats["first_order_px"][0] * stats["first_order_px"][1] < 0  # same direction as (40, -25)
    assert stats["modulation"] == pytest.approx(0.6, abs=0.02)  # amplitude / mean
    flat = live.analyse(np.full((256, 320), 100.0), dc_radius=10)
    assert flat["modulation"] < 0.01


def test_overflow_pixels_are_counted(live):
    holo = np.zeros((64, 64), dtype=np.uint8)
    holo[:3, :4] = 255
    assert live.analyse(holo, dc_radius=4)["overflow"] == 12


def test_frame_is_a_colour_image_in_both_views(live):
    holo = _fringes().clip(0, 255).astype(np.uint8)
    for spectrum in (False, True):
        image, stats = live.frame(holo, dc_radius=10, spectrum=spectrum)
        assert image.ndim == 3 and image.shape[2] == 3 and image.dtype == np.uint8
        assert stats["overflow"] == 0


def test_dry_run_sets_the_motor_and_saves(live, test_config, dummy_backend, tmp_path):
    out = tmp_path / "live"
    frames = live.main(["--dry-run", "--user", "Test", "--motor", "900", "--frames", "3", "--no-window",
                        "--save", "--out", str(out)], backend=dummy_backend)
    assert len(frames) == 3 and all(f["motor_um"] == pytest.approx(900.0) for f in frames)
    saved = sorted(p.suffix for p in out.iterdir())
    assert saved == [".json", ".npy", ".png"]
    data = json.loads(next(out.glob("*.json")).read_text(encoding="utf-8"))
    assert data["motor_um"] == pytest.approx(900.0) and "modulation" in data
    assert np.load(next(out.glob("*.npy"))).ndim == 2


def test_modulation_peaks_at_the_simulated_opl_optimum(live, test_config, dummy_backend):
    optimum = dummy_backend.world.opl_optimum
    near = live.main(["--dry-run", "--user", "Test", "--motor", str(optimum), "--frames", "1", "--no-window"],
                     backend=dummy_backend)[0]
    far = live.main(["--dry-run", "--user", "Test", "--motor", str(optimum + 1500), "--frames", "1",
                     "--no-window"], backend=dummy_backend)[0]
    assert near["modulation"] > 3 * far["modulation"]
