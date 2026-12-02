"""``ServiceDhmAdapter`` on the fake DHM service of the dummy backend (T84)."""
import numpy as np
import pytest

from nanofactorysystem.backends import protocols
from nanofactorysystem.backends.dummy.dhm_service import FakeDhmServiceClient
from nanofactorysystem.devices.dhm_measurement import (DHM_SERVICE_DEFAULTS, DhmUnavailableError,
                                                        ServiceDhmAdapter)


def capture(capture_id="cap-1"):
    return {"message_type": "CaptureContext", "capture_id": capture_id, "structure_id": "s"}


@pytest.fixture
def client():
    return FakeDhmServiceClient(shape=(8, 8), seed=1, fail_captures={"cap-bad"})


@pytest.fixture
def adapter(client):
    adapter = ServiceDhmAdapter.connect({"pollInterval": 0.0}, client_factory=lambda config: client,
                                        adapter_name="fake")
    adapter.open_experiment("uuid-1", "label")
    return adapter


def test_adapter_has_the_role_and_defaults(adapter):
    assert isinstance(adapter, protocols.DhmMeasurement)
    assert adapter.mode == "products" and adapter.adapter_name == "fake"
    assert adapter.config["host"] == "192.168.22.2" and adapter.config["port"] == 27183
    assert DHM_SERVICE_DEFAULTS["usage"] is False and DHM_SERVICE_DEFAULTS["maxPending"] == 1
    assert adapter.parameters()["service"]["service"] == "fake"


def test_measure_result_acknowledge(adapter, client):
    handle = adapter.measure(capture(), {"n_frames": 3})
    assert adapter.wait_frames_acquired(handle, 1.0) and handle.frames_acquired.is_set()
    header, buffers = adapter.result(handle, timeout_s=1.0)
    assert header["message_type"] == "ProductSet" and header["job_id"] == handle.job_id
    assert [name for name, _ in buffers] == ["phase_rad", "intensity_rel"]
    assert buffers[0][1].shape == (8, 8) and buffers[0][1].dtype == np.float32
    assert len(header["reconstruction"]["frames"]) == 3
    assert [job["job_id"] for job in adapter.sync("uuid-1")] == [handle.job_id]
    adapter.acknowledge(handle.job_id)
    assert adapter.sync("uuid-1") == [] and adapter.pending == {}
    # idempotent by capture id, like the service
    assert adapter.measure(capture(), {"n_frames": 3}).job_id == handle.job_id


def test_failed_job_raises(adapter):
    handle = adapter.measure(capture("cap-bad"), {"n_frames": 1})
    with pytest.raises(RuntimeError, match="FAILED"):
        adapter.result(handle, timeout_s=1.0)


def test_measure_needs_an_open_experiment(client):
    adapter = ServiceDhmAdapter(client, {"pollInterval": 0.0})
    with pytest.raises(RuntimeError, match="open_experiment"):
        adapter.measure(capture(), {"n_frames": 1})


def test_calibrations_and_configure(adapter, client):
    assert adapter.configure(opl_motor_um=10.0) == {}  # nothing to load
    parameter_set = {"parameter_set_id": "ps", "config_hash": "abc"}
    assert adapter.configure(optical_config="zeiss_63x", parameter_set=parameter_set, exposure_us=100)[
        "config_hash"] == "abc"
    assert client.calls[-1] == ("configure", {"optical_config": "zeiss_63x", "exposure_us": 100})
    scan = adapter.calibrate("opl_scan", m0=800.0)
    assert scan["opl_motor_um"] == 800.0 and scan["motor_pos_um"] == 800.0
    background = adapter.acquire_background(4)
    assert background["background_id"].startswith("bg-")
    header, _ = adapter.result(adapter.measure(capture("cap-2"), {"n_frames": 1}), timeout_s=1.0)
    assert header["background_id"] == background["background_id"] and header["config_hash"] == "abc"


def test_connect_without_dhmconnect_or_service():
    def unreachable(config):
        raise DhmUnavailableError("no route")
    with pytest.raises(DhmUnavailableError, match="no route"):
        ServiceDhmAdapter.connect({}, client_factory=unreachable)

    class Silent(FakeDhmServiceClient):
        def connect(self):
            raise TimeoutError("timeout")
    with pytest.raises(DhmUnavailableError, match="not reachable"):
        ServiceDhmAdapter.connect({}, client_factory=lambda config: Silent())


def test_in_process_service_when_dhmconnect_is_installed():
    """ The real client against ``dhmconnect.testing`` (skipped where dhmconnect cannot be installed). """
    testing = pytest.importorskip("dhmconnect.testing")
    with testing.InProcessService() as service:
        client = service.client()
        adapter = ServiceDhmAdapter.connect({"resultTimeout": 20.0}, client_factory=lambda config: client)
        try:
            adapter.open_experiment("exp-1")
            adapter.configure(optical_config="zeiss_63x", parameter_set=service.parameter_set())
            adapter.acquire_background(4)
            handle = adapter.measure(service.capture(capture_id="c-1", experiment_uuid="exp-1"),
                                     service.recipe())
            header, buffers = adapter.result(handle)
            assert header["message_type"] == "ProductSet" and dict(buffers)["phase_rad"].ndim == 2
            adapter.acknowledge(handle.job_id)
        finally:
            adapter.close()
