"""Live feed interface of an experiment (T95, ``docs/design/CAMERA_LIVE.md`` §6)."""
import threading

import pytest

from nanofactorysystem.camera.service import FeedSettings
from nanofactorysystem.experiment import _feed_settings

from test_experiment import _ifov_experiment


def test_frames_arrive_while_a_dry_run_prints(test_config, dummy_backend, no_sleep, tmp_path):
    experiment = _ifov_experiment(tmp_path, dummy_backend, camera_feed=FeedSettings(fps=200.0))
    frames, done = [], threading.Event()
    subscription = experiment.camera.subscribe()

    def consume():
        while not done.is_set():
            frame = subscription.get(timeout=0.2)
            if frame is not None:
                frames.append(frame)

    consumer = threading.Thread(target=consume)
    consumer.start()
    with experiment:
        assert experiment.camera.mode == "threaded"
        experiment.build_programs()
        experiment.print_experiment()
        printed = len(frames)
    done.set()
    consumer.join(5.0)
    assert experiment.camera.mode == "direct"  # stopped when the experiment closed
    assert printed > 0 and all(f.kind == "feed" for f in frames)
    indices = [f.index for f in frames]
    assert indices == sorted(indices)
    assert [f.time_utc for f in frames] == sorted(f.time_utc for f in frames)
    assert experiment.store.read().status == "finished"


def test_without_camera_feed_no_thread_runs(test_config, dummy_backend, no_sleep, tmp_path):
    with _ifov_experiment(tmp_path, dummy_backend) as experiment:
        assert experiment.camera.mode == "direct"
        assert not any(t.name == "camera-service" for t in threading.enumerate())


def test_camera_feed_argument_forms():
    assert _feed_settings(None) is None and _feed_settings(False) is None
    assert _feed_settings(True) == FeedSettings()
    assert _feed_settings({"fps": 2, "exposure": 1000.0}) == FeedSettings(fps=2, exposure=1000.0)
    with pytest.raises(TypeError):
        _feed_settings("fast")
