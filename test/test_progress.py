"""Progress and cancel callbacks of long core calls (T187)."""
import threading

import numpy as np
import pytest

from nanofactorysystem.aerobasic.programs.optimize import optimize_file, optimize_lines
from nanofactorysystem.aerobasic.slicer.parameters import JobParameters, SlicingParameters
from nanofactorysystem.aerobasic.slicer.pipeline import slice_geometry
from nanofactorysystem.overview import stitch
from nanofactorysystem.progress import CancelToken, OperationCancelled, Progress

from test_experiment import _ifov_experiment


class Recorder:
    """ Progress callback that records every call and can cancel after ``cancel_after`` calls. """

    def __init__(self, token=None, cancel_after=None):
        self.calls = []
        self.token = token
        self.cancel_after = cancel_after

    def __call__(self, fraction, message):
        self.calls.append((fraction, message))
        if self.token is not None and self.cancel_after is not None and len(self.calls) >= self.cancel_after:
            self.token.cancel()

    @property
    def fractions(self):
        return [f for f, _ in self.calls]


def assert_monotonic_to_one(recorder):
    fractions = recorder.fractions
    assert fractions and all(0.0 <= f <= 1.0 for f in fractions)
    assert fractions == sorted(fractions)
    assert fractions[-1] == pytest.approx(1.0)


# --------------------------------------------------------------------------- Progress

def test_progress_sub_ranges_items_and_tokens():
    recorder = Recorder()
    progress = Progress(recorder)
    progress.sub(0.5, 1.0).sub(0.0, 0.5).report(0.5, "x")
    assert recorder.calls == [(0.625, "x")]
    recorder.calls.clear()
    assert list(progress.items(range(10), 10, "i", every=5)) == list(range(10))
    assert recorder.fractions == [0.0, 0.5, 1.0]
    assert not Progress().active and Progress(cancel=threading.Event()).active

    event = threading.Event()
    with_event = Progress(cancel=event)
    with_event.check()
    event.set()
    with pytest.raises(OperationCancelled):
        with_event.check()
    with pytest.raises(OperationCancelled):
        Progress(cancel=lambda: True).report(0.1)
    with pytest.raises(TypeError):
        Progress(cancel=42)
    token = CancelToken()
    Progress(cancel=token).report(1.0, check=False)
    token.cancel()
    Progress(cancel=token).report(1.0, check=False)  # a final report never cancels
    assert token.cancelled


def test_a_broken_callback_is_ignored_but_a_cancelling_one_cancels():
    def broken(fraction, message):
        raise RuntimeError("GUI gone")

    Progress(broken).report(0.5)

    def cancelling(fraction, message):
        raise OperationCancelled("by callback")

    with pytest.raises(OperationCancelled):
        Progress(cancelling).report(0.5)


# --------------------------------------------------------------------------- slicer

def _slice(tmp_path, **kwargs):
    height = np.zeros((20, 20))
    height[5:15, 5:15] = 3.0
    params = JobParameters(slicing=SlicingParameters(layer_height_um=0.5, hatch_spacing_um=0.5))
    return slice_geometry(height, params, pixel_size=1.0, ground_truth_path=tmp_path / "gt.glb", **kwargs)


def test_slicing_reports_progress_and_gives_the_same_job(tmp_path):
    recorder = Recorder()
    job = _slice(tmp_path, progress=recorder)
    assert_monotonic_to_one(recorder)
    assert {m for _, m in recorder.calls} >= {"preprocess", "slicing", "hatching", "sliced"}
    reference = _slice(tmp_path)
    assert [len(group.elements) for group in job.groups] == [len(group.elements) for group in reference.groups]


def test_cancelled_slicing_raises_and_removes_its_ground_truth(tmp_path):
    token = CancelToken()
    with pytest.raises(OperationCancelled):
        _slice(tmp_path, progress=Recorder(token, cancel_after=5), cancel=token)
    assert not (tmp_path / "gt.glb").exists()


# --------------------------------------------------------------------------- optimiser

LINES = ["G90", "F1"] + [f"LINEAR X{i * 0.001:.6f} Y0.000000" for i in range(12000)]


def test_optimiser_reports_progress_and_keeps_the_result():
    recorder = Recorder()
    lines, stats = optimize_lines(LINES, progress=recorder)
    assert_monotonic_to_one(recorder)
    assert len(recorder.calls) == 4  # every 5000 lines (0, 5000, 10000) and the end
    assert (lines, stats) == optimize_lines(LINES)


def test_cancelled_optimiser_writes_no_file(tmp_path):
    source = tmp_path / "p.pgm"
    source.write_text("\n".join(LINES))
    token = CancelToken()
    token.cancel()
    with pytest.raises(OperationCancelled):
        optimize_file(source, cancel=token)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["p.pgm"]


# --------------------------------------------------------------------------- overview stitching

def test_stitching_reports_progress_and_can_be_cancelled():
    images = [np.full((20, 30), 50 * i, dtype=np.uint8) for i in range(4)]
    positions = [(0.0, 0.0), (5.0, 0.0), (0.0, 3.0), (5.0, 3.0)]
    recorder = Recorder()
    mosaic = stitch(images, positions, [[0.2, 0.0], [0.0, -0.2]], pixel_um=0.2, progress=recorder)
    assert_monotonic_to_one(recorder)
    np.testing.assert_array_equal(mosaic.image, stitch(images, positions, [[0.2, 0.0], [0.0, -0.2]],
                                                       pixel_um=0.2).image)
    token = CancelToken()
    with pytest.raises(OperationCancelled):
        stitch(images, positions, [[0.2, 0.0], [0.0, -0.2]], progress=Recorder(token, cancel_after=3), cancel=token)


# --------------------------------------------------------------------------- program build

def test_build_reports_progress(test_config, dummy_backend, no_sleep, tmp_path):
    recorder = Recorder()
    with _ifov_experiment(tmp_path, dummy_backend) as experiment:
        experiment.build_programs(progress=recorder)
        assert experiment.structure_configs
    assert_monotonic_to_one(recorder)
    assert any("building ifov" in m for _, m in recorder.calls)


def test_cancelled_build_leaves_no_program_files(test_config, dummy_backend, no_sleep, tmp_path):
    checks = []

    def cancel_on_the_third_check():
        # 1: report before the structure, 2: layer 0 (written), 3: layer 1 -> cancelled with files on disk
        checks.append(1)
        return len(checks) >= 3

    with _ifov_experiment(tmp_path, dummy_backend) as experiment:
        structures = tmp_path / "structures"
        before = sorted(structures.rglob("*")) if structures.exists() else []
        with pytest.raises(OperationCancelled):
            experiment.build_programs(cancel=cancel_on_the_third_check)
        assert len(checks) == 3
        assert experiment.structure_configs is None
        after = sorted(structures.rglob("*")) if structures.exists() else []
        assert after == before
        assert experiment.store.read().status != "built"

        # a new build works and writes the programs
        experiment.build_programs()
        assert experiment.structure_configs
        assert sorted(structures.rglob("*")) != before
