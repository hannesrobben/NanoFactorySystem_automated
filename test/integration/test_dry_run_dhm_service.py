"""Dry run of an experiment in DHM service mode on the fake service (T84).

``sys_args["dhm_service"]["usage"] = True`` replaces the legacy DHM by
``ServiceDhmAdapter``; the dummy backend gives it a ``FakeDhmServiceClient``.
Every capture is reserved, measured, stored as ``ProductSet`` and acknowledged.
Since T86 the ``CaptureContext`` carries the resin snapshot and its indices, so
the resin must be in the material registry and the wavelength configured.
"""
import json

import numpy as np
import pytest

from nanofactorysystem.aerobasic.programs.drawings.lines import Rectangle3D
from nanofactorysystem.devices.coordinate_system import Point2D, Point3D
from nanofactorysystem.experiment_spec import ExperimentSpec, StructureSpec, run_experiment
from nanofactorysystem.storage import ExperimentStore

RESIN_EDGES = [[5720, 22330], [-3333, 22420], [1660, 17212], [1200, 27190]]
CENTER = Point2D(1310, 19500)


@pytest.mark.slow
def test_service_mode_dry_run_stores_products(test_config, dummy_backend, no_sleep, tmp_path, dhm_registry,
                                              dhm_service_args):
    import matplotlib
    matplotlib.use("Agg")
    spec = ExperimentSpec(
        name="service_test", objective="Zeiss 20x", center=CENTER, grid=(1, 1), skip_corner=True,
        sys_args=dhm_service_args(), materials={"resin": "ResinDHM"},
        structures=[StructureSpec("rect", Rectangle3D(Point3D(0, 0, -1), 20, 20, 2, hatch_size=2.0,
                                                      slice_size=1.0, velocity=1000, acceleration=500))])

    folder = run_experiment(spec, user="Test", resin_edges=RESIN_EDGES, path=tmp_path / "out",
                            backend=dummy_backend, plane=dummy_backend.world.sample.plane(),
                            material_registry=dhm_registry)

    store = ExperimentStore.open(folder)
    record = store.read()
    assert record.status == "finished" and record.parameters["dhm_usage"]
    captures = [c for c in record.captures if c.kind == "dhm"]
    assert captures and not dummy_backend.world.calllog.filter(device="dhm")  # legacy DHM untouched
    for capture in captures:
        job = store.read_capture_job(capture.capture_id)
        assert job["adapter"] == "fake" and job["job_state"] == "acknowledged" and job["job_id"]
        assert job["context"]["experiment_uuid"] == record.uuid
        assert job["context"]["material"]["name"] == "ResinDHM" and job["context"]["n_surround"] == 1.508
        assert job["context"]["n_structure"] == 1.52 and job["context"]["propagation_index"] == 1.508
        header, buffers = store.read_dhm_result(capture.capture_id)
        assert header["job_id"] == job["job_id"] and header["capture"]["capture_id"] == capture.capture_id
        assert buffers["phase_rad"].shape == (8, 8) and np.isfinite(buffers["phase_rad"]).all()
    phases = {c.phase for c in captures}
    assert phases == {"before", "layer", "after"}


# ------------------------------------------------------------------ T86


def service_spec(sys_args, recipes=None, name="service_flow"):
    return ExperimentSpec(
        name=name, objective="Zeiss 20x", center=CENTER, grid=(1, 1), skip_corner=True, sys_args=sys_args,
        materials={"resin": "ResinDHM"}, dhm_recipes=None if recipes is None else recipes.to_dict(),
        structures=[StructureSpec("rect", Rectangle3D(Point3D(0, 0, -1), 20, 20, 2, hatch_size=2.0,
                                                      slice_size=1.0, velocity=1000, acceleration=500))])


def run(spec, backend, tmp_path, registry):
    return run_experiment(spec, user="Test", resin_edges=RESIN_EDGES, path=tmp_path / "out", backend=backend,
                          plane=backend.world.sample.plane(), material_registry=registry)


@pytest.mark.slow
def test_recipe_off_never_measures(test_config, dummy_backend, no_sleep, tmp_path, dhm_registry, dhm_service_args):
    import matplotlib
    matplotlib.use("Agg")
    from nanofactorysystem.measurement import DhmRecipe, RecipeSet
    folder = run(service_spec(dhm_service_args(), RecipeSet(default=DhmRecipe(mode="off"))), dummy_backend,
                 tmp_path, dhm_registry)
    assert dummy_backend.dhm_service.calls == []  # not even the hello (decision of 2026-11-18)
    assert not [c for c in ExperimentStore.open(folder).read().captures if c.kind == "dhm"]


@pytest.mark.slow
def test_groups_per_layer_with_overlap(test_config, dummy_backend, no_sleep, tmp_path, dhm_registry,
                                       dhm_service_args):
    """ Layer groups (open → 9 positions → close); results collected later, all stored at the end. """
    import matplotlib
    matplotlib.use("Agg")
    from nanofactorysystem.measurement import DhmRecipe, RecipeSet
    recipes = RecipeSet(default=DhmRecipe(mode="products", n_frames=2),
                        phases={"layer": {"group": {"fov_um": 89.0, "size_um": [20.0, 20.0], "seed": 3,
                                                    "jitter_um": 1.0}}})
    folder = run(service_spec(dhm_service_args(fakeProcessingPolls=2, maxPending=4), recipes), dummy_backend,
                 tmp_path, dhm_registry)
    store = ExperimentStore.open(folder)
    record = store.read()
    layers = [s.layer_files for s in record.structures if s.name == "rect"][0]
    groups = {group_id: store.read_layer_product(group_id) for group_id in store.dhm_groups()}
    layer_groups = [g for g in groups.values() if g[2]["kind"] == "layer"]
    background = [g for g in groups.values() if g[2]["kind"] == "background"]
    assert len(layer_groups) == len(layers) > 0
    for header, _, info in layer_groups:
        assert info["job_state"] == "acknowledged" and info["phase"] == "layer" and len(info["members"]) == 9
        assert header["message_type"] == "LayerProduct" and info["group_spec"]["jitter_seed"] == 3
    # SI3: one background group before the print at the raster positions of the object tiles
    assert len(background) == 1 and background[0][2]["phase"] == "before"
    def xy(info):  # z differs: the stage z of each capture
        return [(p["planned_um"]["x"], p["planned_um"]["y"]) for p in info["group_spec"]["positions"]]
    assert xy(background[0][2]) == xy(layer_groups[0][2])
    member = store.read_capture_job(background[0][2]["members"][0])
    assert member["context"]["phase"] == "background"
    singles = [c for c in record.captures if c.kind == "dhm" and not store.read_capture_job(c.capture_id)["group_id"]]
    assert {c.phase for c in singles} == {"before", "after"}
    assert all(store.read_capture_job(c.capture_id)["job_state"] == "acknowledged" for c in singles)
    assert store.read_dhm_calibrations("background") == {}  # the background is the group


def lose_service_after(monkeypatch, backend, n_measures):
    """ The fake service stops answering after ``n_measures`` measurements. """
    factory = backend.dhm_service_client

    def lossy_factory(config):
        client = factory(config)
        measure = client.measure

        def lossy(*args, **kwargs):
            if sum(name == "measure" for name, _ in client.calls) >= n_measures:
                client.unavailable = True
            return measure(*args, **kwargs)
        client.measure = lossy
        return client
    monkeypatch.setattr(backend, "dhm_service_client", lossy_factory)


@pytest.mark.slow
def test_lost_service_aborts_the_print(test_config, dummy_backend, no_sleep, tmp_path, dhm_registry,
                                       dhm_service_args, monkeypatch):
    import matplotlib
    matplotlib.use("Agg")
    from nanofactorysystem.devices.dhm_measurement import DhmServiceLostError
    from nanofactorysystem.measurement import DhmRecipe, RecipeSet
    lose_service_after(monkeypatch, dummy_backend, 2)
    with pytest.raises(DhmServiceLostError, match="restart_experiment"):
        run(service_spec(dhm_service_args(), RecipeSet(default=DhmRecipe(mode="products", n_frames=2))),
            dummy_backend, tmp_path, dhm_registry)
    store = ExperimentStore.open(next((tmp_path / "out").rglob("experiment.h5")).parent)
    states = [j["job_state"] for j in store.capture_jobs().values()]
    assert states.count("failed") == 1 and store.read_status() == "failed"


@pytest.mark.slow
def test_lost_service_continue_prints_without_dhm(test_config, dummy_backend, no_sleep, tmp_path, dhm_registry,
                                                  dhm_service_args, monkeypatch):
    import matplotlib
    matplotlib.use("Agg")
    from nanofactorysystem.measurement import DhmRecipe, RecipeSet
    lose_service_after(monkeypatch, dummy_backend, 2)
    recipes = RecipeSet(default=DhmRecipe(mode="products", n_frames=2, unavailable="continue"))
    folder = run(service_spec(dhm_service_args(), recipes), dummy_backend, tmp_path, dhm_registry)
    store = ExperimentStore.open(folder)
    assert store.read_status() == "finished"
    states = [j["job_state"] for j in store.capture_jobs().values()]
    assert states.count("failed") == 1 and states.count("acknowledged") == 2 and len(states) == 3
    # T209: the summary counts the captures skipped for the rest of the structure as missing
    record = store.read(include_captures=False)
    n_planned = 2 + record.structure("rect").n_layers  # before, every layer, after
    coverage = store.read_summary()["dhm_coverage"]["rect"]
    assert coverage["captures"] == {"planned": n_planned, "acknowledged": 2, "stored": 0, "pending": 0,
                                    "failed": 1, "missing": n_planned - 3}
    assert coverage["groups"]["planned"] == 0 and coverage["first_loss"].startswith("DHM service lost")
    summary_json = json.loads((folder / "experiment_summary.json").read_text())
    assert summary_json["dhm_coverage"]["rect"] == coverage


@pytest.mark.slow
def test_unreachable_service_refuses_to_print(test_config, dummy_backend, no_sleep, tmp_path, dhm_registry,
                                              dhm_service_args, monkeypatch):
    """ SI1: before the print the experiment always aborts when the DHM is used but unreachable. """
    import matplotlib
    matplotlib.use("Agg")
    from nanofactorysystem.devices.dhm_measurement import DhmServiceLostError
    factory = dummy_backend.dhm_service_client

    def unreachable(config):
        client = factory(config)
        client.unavailable = True
        return client
    monkeypatch.setattr(dummy_backend, "dhm_service_client", unreachable)
    with pytest.raises(DhmServiceLostError):
        run(service_spec(dhm_service_args()), dummy_backend, tmp_path, dhm_registry)
    store = ExperimentStore.open(next((tmp_path / "out").rglob("experiment.h5")).parent)
    assert store.capture_jobs() == {} and store.read_status() == "failed"
    assert all(s.status != "printed" for s in store.read().structures)


@pytest.mark.slow
def test_restart_after_a_lost_service(test_config, dummy_backend, no_sleep, tmp_path, dhm_registry,
                                      dhm_service_args, monkeypatch):
    """ SI1 abort, then restart_experiment() once the DHM-PC answers: the print and the captures continue. """
    import matplotlib
    matplotlib.use("Agg")
    from nanofactorysystem.devices.dhm_measurement import DhmServiceLostError
    from nanofactorysystem.experiment import Experiment
    from nanofactorysystem.measurement import DhmRecipe, RecipeSet
    factory = dummy_backend.dhm_service_client
    service = {}

    def same_service(config):  # the DHM-PC keeps its jobs across runs
        if "client" not in service:
            service["client"] = factory(config)
        return service["client"]
    monkeypatch.setattr(dummy_backend, "dhm_service_client", same_service)
    lose_service_after(monkeypatch, dummy_backend, 2)
    with pytest.raises(DhmServiceLostError):
        run(service_spec(dhm_service_args(), RecipeSet(default=DhmRecipe(mode="products", n_frames=2))),
            dummy_backend, tmp_path, dhm_registry)
    folder = next((tmp_path / "out").rglob("experiment.h5")).parent
    client = service["client"]
    client.unavailable = False  # the service answers again
    del client.measure
    monkeypatch.setattr(dummy_backend, "dhm_service_client", lambda config: client)

    with Experiment(**Experiment.parameters_from_dictionary(folder), backend=dummy_backend) as experiment:
        experiment.restart_experiment()

    store = ExperimentStore.open(folder)
    assert store.read_status() == "finished" and store.read().structure("rect").status == "printed"
    states = [j["job_state"] for j in store.capture_jobs().values()]
    assert states.count("failed") == 1 and states.count("acknowledged") == len(states) - 1 >= 3
    assert sum(name == "open_context" for name, _ in client.calls) >= 2  # context reopened by the restart


# ------------------------------------------------------------------ T105


@pytest.mark.slow
def test_publication_transfers_the_raw_data_after_the_print(test_config, dummy_backend, no_sleep, tmp_path,
                                                            dhm_registry, dhm_service_args):
    import matplotlib
    matplotlib.use("Agg")
    from nanofactorysystem.measurement import DhmRecipe, RecipeSet
    target = tmp_path / "archive"
    recipes = RecipeSet(default=DhmRecipe(publication=True))
    folder = run(service_spec(dhm_service_args(publicationTarget=str(target)), recipes), dummy_backend, tmp_path,
                 dhm_registry)

    calls = [name for name, _ in dummy_backend.dhm_service.calls]
    assert calls.index("close_context") < calls.index("download_experiment")  # never during the print
    assert calls[-1] == "download_experiment"
    store = ExperimentStore.open(folder)
    (transfer,) = store.read_dhm_transfers().values()
    assert transfer["status"] == "done" and transfer["target"] == str(target.resolve())
    captures = [c for c in store.read().captures if c.kind == "dhm"]
    assert transfer["n_files"] == len(captures) == len(transfer["downloaded"])
    import hashlib
    for entry in transfer["files"]:
        data = (target / entry["path"]).read_bytes()
        assert hashlib.sha256(data).hexdigest() == entry["sha256"] and len(data) == entry["bytes"]
    assert store.read().status == "finished"


@pytest.mark.slow
def test_without_publication_nothing_is_transferred(test_config, dummy_backend, no_sleep, tmp_path, dhm_registry,
                                                    dhm_service_args):
    import matplotlib
    matplotlib.use("Agg")
    folder = run(service_spec(dhm_service_args()), dummy_backend, tmp_path, dhm_registry)
    assert "download_experiment" not in [name for name, _ in dummy_backend.dhm_service.calls]
    assert ExperimentStore.open(folder).read_dhm_transfers() == {}


def test_a_failed_transfer_is_stored_not_raised(tmp_path):
    from nanofactorysystem.backends.dummy.dhm_service import FakeDhmServiceClient
    from nanofactorysystem.devices.dhm_measurement import ServiceDhmAdapter

    client = FakeDhmServiceClient()
    adapter = ServiceDhmAdapter(client, {"wavelengthNm": 674.994}, adapter_name="fake")
    with pytest.raises(RuntimeError):
        adapter.download_experiment(tmp_path)  # no context opened
    adapter.open_experiment("exp-t105")
    with pytest.raises(RuntimeError, match="not_allowed_in_state"):
        client.download_experiment("exp-t105", tmp_path)  # the context is still open
    assert adapter.close_experiment() == {"unacknowledged": 0}
    assert adapter.download_experiment(tmp_path)["files"] == []


# ------------------------------------------------------------------ T210


def _parameter_set(set_id, z_um, **instrument):
    import json
    from pathlib import Path as _P

    example = json.loads((_P(__file__).resolve().parents[1] / "contracts" / "ParameterSet.example.json")
                         .read_text(encoding="utf-8")) if (_P(__file__).resolve().parents[1] / "contracts"
                                                          / "ParameterSet.example.json").exists() else {
        "parameter_set_id": "x", "camera": {"roi_shape_px": [8, 8]}, "objective": {"pixel_um": [0.1, 0.1]},
        "wavelength_um": 0.674994, "reconstruction": {}}
    example = dict(example, parameter_set_id=set_id, config_hash=f"hash-{set_id}", **instrument)
    example["reconstruction"] = dict(example.get("reconstruction", {}), z_um=z_um)
    return example


def test_configurations_select_by_objective_and_phase():
    from nanofactorysystem.measurement.configurations import DhmConfigurationError, DhmConfigurations

    configurations = DhmConfigurations.from_mapping({"Zeiss 20x": {
        "optical_config": "zeiss_20x",
        "parameter_sets": {"default": _parameter_set("insitu", -2.0), "after": _parameter_set("developed", 0.0)}}})
    assert configurations.select("Zeiss 20x", "layer")[1]["parameter_set_id"] == "insitu"
    assert configurations.select("Zeiss 20x", "after")[1]["parameter_set_id"] == "developed"
    with pytest.raises(DhmConfigurationError, match="no DHM configuration"):
        configurations.select("Zeiss 63x", "layer")
    with pytest.raises(DhmConfigurationError, match="instrument constants"):
        configurations.add("Zeiss 20x", "before", _parameter_set("other", 0.0, wavelength_um=0.5))


@pytest.mark.slow
def test_service_is_configured_per_phase_and_sets_are_stored_once(test_config, dummy_backend, no_sleep,
                                                                  tmp_path, dhm_registry, dhm_service_args,
                                                                  monkeypatch):
    import matplotlib
    matplotlib.use("Agg")
    clients = []
    factory = dummy_backend.dhm_service_client
    monkeypatch.setattr(dummy_backend, "dhm_service_client", lambda config: clients.append(factory(config))
                        or clients[-1])
    configurations = {"Zeiss 20x": {"optical_config": "zeiss_20x", "parameter_sets": {
        "default": _parameter_set("insitu", -2.0), "after": _parameter_set("developed", 0.0)}}}
    folder = run_experiment(service_spec(dhm_service_args()), user="Test", resin_edges=RESIN_EDGES,
                            path=tmp_path / "out", backend=dummy_backend,
                            plane=dummy_backend.world.sample.plane(), material_registry=dhm_registry,
                            dhm_configurations=configurations)
    configures = [c for name, c in clients[-1].calls if name == "configure"]
    assert [c["optical_config"] for c in configures] == ["zeiss_20x", "zeiss_20x"]  # default, then after
    record = ExperimentStore.open(folder).read()
    assert set(record.dhm["parameter_sets"]) >= {"hash-insitu", "hash-developed"}
