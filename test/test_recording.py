"""Recording of the print process from the camera feed (T94)."""
import h5py
import numpy as np
import pytest

from nanofactorysystem.camera.recording import RecordingSettings, assign_layers, segments
from nanofactorysystem.camera.service import FeedSettings
from nanofactorysystem.experiment import _recording_settings
from nanofactorysystem.storage import ExperimentStore

from test_experiment import _ifov_experiment, add_rectangle, make_experiment


def test_settings_and_argument_forms():
    assert _recording_settings(None) is None and _recording_settings(False) is None
    assert _recording_settings(True) == RecordingSettings()
    assert _recording_settings({"container": "h5"}).suffix == ".h5"
    for bad in ({"container": "avi"}, {"codec": "mjpg"}, {"scope": "layer"}, {"max_fps": 0}):
        with pytest.raises(ValueError):
            RecordingSettings(**bad)
    with pytest.raises(TypeError):
        _recording_settings("yes")


def test_frames_are_mapped_to_the_layer_printed_at_their_time():
    progress = {"rect": [{"layer_id": 0, "started": "2026-12-04T10:00:00.000Z", "ended": "2026-12-04T10:00:05.000Z"},
                         {"layer_id": 1, "started": "2026-12-04T10:00:06.000Z",
                          "ended": "2026-12-04T10:00:09.000Z"}]}
    times = ["2026-12-04T10:00:01.000000Z", "2026-12-04T10:00:05.500000Z", "2026-12-04T10:00:08.000000Z"]
    structures, layers = assign_layers(times, progress)
    assert structures == ["rect", "", "rect"] and layers.tolist() == [0, -1, 1]
    assert segments(["a", "a", "", "a", "b"], [0, 0, -1, 1, 1]) == [
        {"structure": "a", "layer_id": 0, "first_frame": 0, "last_frame": 1},
        {"structure": "a", "layer_id": 1, "first_frame": 3, "last_frame": 3},
        {"structure": "b", "layer_id": 1, "first_frame": 4, "last_frame": 4}]


def test_one_mp4_per_structure_with_its_frame_table(test_config, dummy_backend, no_sleep, tmp_path):
    with _ifov_experiment(tmp_path, dummy_backend, camera_feed=FeedSettings(fps=200.0),
                          recording=True) as experiment:
        experiment.build_programs()
        experiment.print_experiment()
    recordings = ExperimentStore.open(tmp_path).read_recordings()
    (name, record), = recordings.items()
    assert name.startswith("ifov_s") and record["structure"] == "ifov" and record["scope"] == "structure"
    assert record["container"] == "mp4" and record["codec"] in ("mp4v", "avc1")
    assert record["file"] == f"recordings/{name}.mp4" and (tmp_path / record["file"]).stat().st_size > 0
    assert record["end_reason"] == "finished" and record["width"] > 0 and record["height"] > 0
    table = record["frame_table"]
    assert record["frames"] == len(table["frame_index"]) == len(table["time_utc"]) > 0
    assert set(table["structure"]) <= {"ifov", ""}
    assert np.all(np.diff(table["frame_index"]) > 0)
    for segment in record["segments"]:  # every segment lies inside the frame list, one layer each
        assert segment["structure"] == "ifov" and 0 <= segment["first_frame"] <= segment["last_frame"]
        assert set(table["layer_id"][segment["first_frame"]:segment["last_frame"] + 1]) == {segment["layer_id"]}


def test_lossless_h5_for_the_whole_print(test_config, dummy_backend, no_sleep, tmp_path):
    settings = RecordingSettings(scope="experiment", container="h5")
    with _ifov_experiment(tmp_path, dummy_backend, camera_feed=FeedSettings(fps=200.0),
                          recording=settings) as experiment:
        experiment.build_programs()
        experiment.print_experiment()
    (name, record), = ExperimentStore.open(tmp_path).read_recordings().items()
    assert name.startswith("experiment_") and record["codec"] == "none"
    with h5py.File(tmp_path / record["file"], "r") as f:
        assert f["frames"].shape[0] == record["frames"] > 0


def test_an_aborted_print_still_closes_and_stores_the_recording(test_config, dummy_backend, no_sleep, tmp_path):
    with _ifov_experiment(tmp_path, dummy_backend, camera_feed=FeedSettings(fps=200.0),
                          recording=True) as experiment:
        with pytest.raises(RuntimeError, match="abort"):
            with experiment._recording("structure", "aborted") as recorder:
                import time
                deadline = time.monotonic() + 5.0
                while not recorder._index and time.monotonic() < deadline:
                    time.sleep(0.01)  # at least one frame written
                raise RuntimeError("abort")
    (record,) = ExperimentStore.open(tmp_path).read_recordings().values()
    assert (tmp_path / record["file"]).exists() and record["frames"] >= 1
    assert record["end_reason"] == "aborted"


def test_a_size_limit_ends_the_recording_not_the_print(test_config, dummy_backend, no_sleep, tmp_path):
    settings = RecordingSettings(container="h5", max_size_mb=1e-6)  # ends at the first check
    with _ifov_experiment(tmp_path, dummy_backend, camera_feed=FeedSettings(fps=200.0),
                          recording=settings) as experiment:
        experiment.build_programs()
        experiment.print_experiment()
    store = ExperimentStore.open(tmp_path)
    (record,) = store.read_recordings().values()
    assert record["end_reason"] == "size_limit" and record["frames"] >= 1
    assert store.read().status == "finished"


def test_overview_mosaic_can_be_stored_smaller(test_config, dummy_backend, no_sleep, tmp_path):
    (tmp_path / "full").mkdir()
    (tmp_path / "small").mkdir()
    with make_experiment(tmp_path / "full", dummy_backend, overview_capture=True) as experiment:
        experiment.plane_fit(plane=dummy_backend.world.sample.plane())
        add_rectangle(experiment)
        experiment.capture_overview("before")
    full, _ = ExperimentStore.open(tmp_path / "full").read_overview("before")
    with make_experiment(tmp_path / "small", dummy_backend, overview_capture=True,
                         overview_downscale=2) as experiment:
        experiment.plane_fit(plane=dummy_backend.world.sample.plane())
        add_rectangle(experiment)
        experiment.capture_overview("before")
    small, metadata = ExperimentStore.open(tmp_path / "small").read_overview("before")
    assert small.shape == full[::2, ::2].shape and metadata["downscale"] == 2
