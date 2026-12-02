"""Recovery of unacknowledged DHM results after a crash (T106, SI4), on the fake service."""
import numpy as np
import pytest

from dhm_example import EXPERIMENT_UUID, _capture, _record, _structure
from nanofactorysystem.backends.dummy.dhm_service import FakeDhmServiceClient
from nanofactorysystem.devices.dhm_measurement import ServiceDhmAdapter
from nanofactorysystem.dhm_recovery import recover_dhm_orphans
from nanofactorysystem.storage import ExperimentStore


@pytest.fixture
def setup(tmp_path):
    store = ExperimentStore.create(tmp_path / "exp", _record())
    store.begin_session("new")
    store.add_structure(_structure())
    client = FakeDhmServiceClient(shape=(4, 4), seed=2)
    dhm = ServiceDhmAdapter(client, {"pollInterval": 0.0}, adapter_name="fake")
    dhm.open_experiment(EXPERIMENT_UUID)
    yield store, client, dhm
    store.end_session("test")


def send(store, dhm, index, *, write_job_id=True):
    capture_id = store.reserve_capture(_capture(4, index), recipe={"n_frames": 2}, context={"session_id": "1"},
                                       adapter="fake")
    handle = dhm.measure({"capture_id": capture_id}, {"n_frames": 2})
    if write_job_id:
        store.update_capture_job(capture_id, job_state="sent", job_id=handle.job_id)
    return capture_id, handle


def test_crash_between_result_and_acknowledge(setup):
    store, client, dhm = setup
    # 1: stored, then crash before acknowledge
    stored_id, stored = send(store, dhm, 0)
    header, buffers = dhm.result(stored)
    store.add_dhm_result(stored_id, header, buffers)
    # 2: result fetched, crash before it was stored
    fetched_id, fetched = send(store, dhm, 1)
    expected = dict(dhm.result(fetched)[1])
    # 3: crash right after measure, before the job id was written; the result was never fetched
    silent_id, silent = send(store, dhm, 2, write_job_id=False)
    # 4: a product of a capture this file does not know
    unknown = dhm.measure({"capture_id": "9999"}, {"n_frames": 1})
    dhm.result(unknown)

    report = recover_dhm_orphans(store, dhm, EXPERIMENT_UUID, reason="restart")

    assert report.acknowledged_only == [stored.job_id]
    assert sorted(report.stored) == sorted([fetched.job_id, silent.job_id])
    assert report.referenced == [unknown.job_id] and report.failed == [] and report.pending == []
    for capture_id in (stored_id, fetched_id, silent_id):
        assert store.read_capture_job(capture_id)["job_state"] == "acknowledged"
    assert not store.read_capture_job(stored_id)["recovered"]
    job = store.read_capture_job(fetched_id)
    assert job["recovered"] and job["job_id"] == fetched.job_id
    _, buffers = store.read_dhm_result(fetched_id)
    np.testing.assert_array_equal(buffers["phase_rad"], expected["phase_rad"])
    assert store.read_dhm_orphans()[unknown.job_id]["reason"] == "unknown capture"
    # acknowledged on the DHM-PC, the unknown one is kept there (nothing deleted)
    states = {job_id: job.state for job_id, job in client.jobs.items()}
    assert states[stored.job_id] == states[fetched.job_id] == states[silent.job_id] == "ACKED"
    assert states[unknown.job_id] == "DELIVERED" and unknown.job_id in client.products
    # a second recovery finds only the reference again and changes nothing
    again = recover_dhm_orphans(store, dhm, EXPERIMENT_UUID)
    assert again.referenced == [unknown.job_id] and again.stored == again.acknowledged_only == []


def test_failed_job_is_recorded(setup):
    store, client, dhm = setup
    client.fail_captures.add("0000")
    capture_id, handle = send(store, dhm, 0)
    report = recover_dhm_orphans(store, dhm, EXPERIMENT_UUID)
    assert report.failed == [handle.job_id]
    assert store.read_capture_job(capture_id)["job_state"] == "failed"


def test_nothing_to_recover(setup):
    store, _, dhm = setup
    assert recover_dhm_orphans(store, dhm, EXPERIMENT_UUID).count == 0
