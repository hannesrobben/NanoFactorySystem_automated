"""Camera service with one owner of the driver (T93, ``docs/design/CAMERA_LIVE.md`` §3, §9)."""
import threading
import time

import numpy as np
import pytest

from nanofactorysystem.camera.service import CameraService, FeedSettings, Frame

FAST = FeedSettings(fps=100.0)


def _camera_calls(backend):
    return [(r.call, r.args) for r in backend.calllog.filter(device="camera")]


@pytest.fixture
def service(dummy_system):
    service = dummy_system.camera_service
    yield service
    service.close()
    assert service.mode == "direct"


def test_direct_mode_makes_the_device_calls_of_before(dummy_system, dummy_backend):
    service = dummy_system.camera_service
    assert service.mode == "direct" and service.feed_settings is None
    before = len(_camera_calls(dummy_backend))
    container = dummy_system.getimage()
    via_service = _camera_calls(dummy_backend)[before:]
    before = len(_camera_calls(dummy_backend))
    dummy_system.camera.container(loc=dummy_system.current_pos())
    direct = _camera_calls(dummy_backend)[before:]
    assert via_service == direct
    assert container.img.shape == (1024, 1280)
    assert service.latest().kind == "snapshot" and service.latest().requested_by == "system"
    assert not any(t.name == "camera-service" for t in threading.enumerate())


def test_feed_frames_reach_a_subscriber_in_order(service):
    subscription = service.subscribe()
    service.start_feed(FAST)
    assert service.mode == "threaded"
    frames = [subscription.get(timeout=2.0) for _ in range(4)]
    assert all(isinstance(f, Frame) and f.kind == "feed" for f in frames)
    indices = [f.index for f in frames]
    assert indices == sorted(indices) and len(set(indices)) == 4
    assert [f.monotonic_s for f in frames] == sorted(f.monotonic_s for f in frames)
    assert frames[0].time_utc.endswith("Z")
    service.stop_feed()
    assert service.mode == "direct"


def test_snapshot_during_the_feed_uses_the_measurement_exposure(service, dummy_system):
    service.apply({"ExposureTime": 12000})
    service.start_feed(FeedSettings(fps=100.0, exposure=3000.0, downscale=2))
    subscription = service.subscribe()
    feed = subscription.get(timeout=2.0)
    assert feed.exposure_us == 3000.0 and feed.image.shape == (512, 640)
    snapshot = service.snapshot(requested_by="measure")
    assert snapshot.kind == "snapshot" and snapshot.exposure_us == 12000.0
    assert snapshot.image.shape == (1024, 1280)
    container = dummy_system.getimage()  # the System path during a feed
    assert container.img.shape == (1024, 1280)
    assert subscription.get(timeout=2.0).exposure_us == 3000.0  # the feed resumes with its own settings
    service.stop_feed()
    assert dummy_system.camera.device["ExposureTime"] == 12000.0  # measurement exposure restored


def test_feed_follows_the_measurement_exposure_and_optimisation(service, dummy_system):
    service.start_feed(FAST)
    image, exposure = dummy_system.optexpose(127)  # runs in the camera thread
    assert exposure > 0
    subscription = service.subscribe()
    later = [subscription.get(timeout=2.0) for _ in range(2)]
    assert later[-1].exposure_us == pytest.approx(float(exposure))
    assert service.get("Width") == 1280


def test_a_slow_subscriber_drops_frames_without_slowing_the_feed(service):
    slow = service.subscribe(queue_size=1)
    fast = service.subscribe()
    service.start_feed(FAST)
    first = fast.get(timeout=2.0)
    for _ in range(6):  # time.sleep is virtual here (no_sleep); wait for real feed frames instead
        assert fast.get(timeout=2.0) is not None
    assert slow.dropped > 0
    assert fast.get(timeout=2.0).index > first.index
    limited = service.subscribe(max_fps=1.0)
    for _ in range(6):
        assert fast.get(timeout=2.0) is not None
    assert limited.get(timeout=0.5) is not None and limited.dropped > 0
    slow.close()
    assert slow.get(timeout=0.1) is None or slow.closed


def test_a_failing_driver_stops_the_feed_not_the_caller(service, dummy_system, monkeypatch):
    calls = {"n": 0}
    original = dummy_system.camera.getimage

    def flaky():
        calls["n"] += 1
        if calls["n"] > 3:
            raise RuntimeError("camera gone")
        return original()

    monkeypatch.setattr(dummy_system.camera, "getimage", flaky)
    service.start_feed(FAST)
    deadline = time.monotonic() + 3.0
    while service.mode == "threaded" and time.monotonic() < deadline:
        time.sleep(0.01)
    assert service.mode == "direct"
    assert isinstance(service.feed_error, RuntimeError)
    with pytest.raises(RuntimeError, match="camera gone"):
        service.snapshot()  # later snapshots raise as before


def test_close_on_an_exception_joins_the_thread(dummy_system):
    service = dummy_system.camera_service
    with pytest.raises(KeyboardInterrupt):
        try:
            service.start_feed(FAST)
            raise KeyboardInterrupt
        finally:
            service.close()
    assert service.mode == "direct"
    assert not any(t.name == "camera-service" and t.is_alive() for t in threading.enumerate())


def test_requests_from_several_threads_are_served(service):
    service.start_feed(FAST)
    results, errors = [], []

    def worker():
        try:
            results.append(service.snapshot(requested_by="worker").index)
        except BaseException as error:  # pragma: no cover - reported below
            errors.append(error)

    threads = [threading.Thread(target=worker) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5.0)
    assert not errors and len(set(results)) == 5


def test_feed_settings_are_checked():
    with pytest.raises(ValueError):
        FeedSettings(fps=0)
    with pytest.raises(ValueError):
        FeedSettings(exposure=-1)
    with pytest.raises(ValueError):
        FeedSettings(downscale=0)


def test_double_start_is_refused(service):
    service.start_feed(FAST)
    with pytest.raises(RuntimeError, match="already running"):
        service.start_feed(FAST)


def test_service_without_system(dummy_system):
    # a service can wrap any opened Camera facade, e.g. for scripts and the GUI
    own = CameraService(dummy_system.camera)
    frame = own.snapshot(settings={"ExposureTime": 5000}, requested_by="script")
    assert frame.exposure_us == 5000 and isinstance(frame.image, np.ndarray)
    assert dummy_system.camera.device["ExposureTime"] != 5000  # restored
