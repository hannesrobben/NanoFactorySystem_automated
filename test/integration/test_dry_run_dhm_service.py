"""Dry run of an experiment in DHM service mode on the fake service (T84).

``sys_args["dhm_service"]["usage"] = True`` replaces the legacy DHM by
``ServiceDhmAdapter``; the dummy backend gives it a ``FakeDhmServiceClient``.
Every capture is reserved, measured, stored as ``ProductSet`` and acknowledged.
"""
import numpy as np
import pytest

from nanofactorysystem.aerobasic.programs.drawings.lines import Rectangle3D
from nanofactorysystem.devices.coordinate_system import Point2D, Point3D
from nanofactorysystem.experiment_spec import ExperimentSpec, StructureSpec, default_sys_args, run_experiment
from nanofactorysystem.storage import ExperimentStore

RESIN_EDGES = [[5720, 22330], [-3333, 22420], [1660, 17212], [1200, 27190]]
CENTER = Point2D(1310, 19500)


@pytest.mark.slow
def test_service_mode_dry_run_stores_products(test_config, dummy_backend, no_sleep, tmp_path):
    import matplotlib
    matplotlib.use("Agg")
    sys_args = default_sys_args()
    sys_args["dhm_service"] = {"usage": True, "fakeShape": [8, 8], "pollInterval": 0.0}
    spec = ExperimentSpec(
        name="service_test", objective="Zeiss 20x", center=CENTER, grid=(1, 1), skip_corner=True,
        sys_args=sys_args,
        structures=[StructureSpec("rect", Rectangle3D(Point3D(0, 0, -1), 20, 20, 2, hatch_size=2.0,
                                                      slice_size=1.0, velocity=1000, acceleration=500))])

    folder = run_experiment(spec, user="Test", resin_edges=RESIN_EDGES, path=tmp_path / "out",
                            backend=dummy_backend, plane=dummy_backend.world.sample.plane())

    store = ExperimentStore.open(folder)
    record = store.read()
    assert record.status == "finished" and record.parameters["dhm_usage"]
    captures = [c for c in record.captures if c.kind == "dhm"]
    assert captures and not dummy_backend.world.calllog.filter(device="dhm")  # legacy DHM untouched
    for capture in captures:
        job = store.read_capture_job(capture.capture_id)
        assert job["adapter"] == "fake" and job["job_state"] == "acknowledged" and job["job_id"]
        assert job["context"]["experiment_uuid"] == record.uuid
        header, buffers = store.read_dhm_result(capture.capture_id)
        assert header["job_id"] == job["job_id"] and header["capture"]["capture_id"] == capture.capture_id
        assert buffers["phase_rad"].shape == (8, 8) and np.isfinite(buffers["phase_rad"]).all()
    phases = {c.phase for c in captures}
    assert phases == {"before", "layer", "after"}
