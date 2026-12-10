"""Axis exercise between printed programs (T231) on the dummy backend: when it runs, where, and how it fails."""
import pytest

from nanofactorysystem.aerobasic.programs.axis_exercise import AxisExerciseSpec
from nanofactorysystem.experiment import AxisExerciseError, Experiment

from test_experiment import add_rectangle, make_experiment, printed_layers


@pytest.fixture
def low_memory_use(monkeypatch):
    from nanofactorysystem.devices.aerotech import loader as loader_module
    monkeypatch.setattr(loader_module, "used_memory_gb", lambda: 4.0)


def _runs(backend):
    """ (path, task) of every program run on the dummy controller, in order. """
    return [(record.call, record.args[0]) for record in backend.calllog.filter(device="program")]


def _print(path, backend, loader, exercise, max_lines=30, **kwargs):
    path.mkdir()
    with make_experiment(path, backend, program_loader=loader, axis_exercise=exercise, **kwargs) as experiment:
        experiment.max_program_lines = max_lines  # 30: small parts, every layer has several parts
        experiment.plane_fit(plane=backend.world.sample.plane())
        add_rectangle(experiment)
        experiment.build_programs()
        before = len(_runs(backend))
        experiment.print_experiment()
        return experiment, _runs(backend)[before:]


@pytest.mark.parametrize("loader", ["library", "ascii"])
def test_exercise_runs_on_task_2_after_every_part(test_config, dummy_backend, no_sleep, tmp_path, low_memory_use,
                                                  loader):
    experiment, runs = _print(tmp_path / "experiment", dummy_backend, loader, AxisExerciseSpec())
    exercises = [run for run in runs if "axis_exercise" in run[0]]
    if loader == "library":
        parts = len(dummy_backend.calllog.filter(device="loader", call="add"))
    else:
        parts = len([run for run in runs if "axis_exercise" not in run[0]])
    n_layers = len(experiment.structure_configs[0]["layer_files"])
    assert parts > n_layers  # split layers
    assert len(exercises) == parts and {task for _, task in exercises} == {2}
    assert printed_layers(experiment.path) == list(range(n_layers))
    assert (experiment.path / "programs" / "axis_exercise_arc.pgm").is_file()
    # the exercise moved the stage and came back: no exposure outside the structure
    assert "Axis exercise" in (experiment.path / "console.log").read_text(encoding="utf-8")


def test_switch_off_runs_no_exercise(test_config, dummy_backend, no_sleep, tmp_path, low_memory_use):
    experiment, runs = _print(tmp_path / "experiment", dummy_backend, "library", None)
    assert not any("axis_exercise" in run[0] for run in runs)
    assert not (experiment.path / "programs" / "axis_exercise_arc.pgm").exists()
    assert "axis_exercise" not in Experiment.parameters_from_dictionary(experiment.path)


def test_every_n_programs_thins_the_exercise_out(test_config, dummy_backend, no_sleep, tmp_path, low_memory_use):
    experiment, runs = _print(tmp_path / "experiment", dummy_backend, "library",
                              AxisExerciseSpec(variant="rapid", every_n_programs=2))
    parts = len(dummy_backend.calllog.filter(device="loader", call="add"))
    exercises = [run for run in runs if "axis_exercise_rapid" in run[0]]
    assert len(exercises) == parts // 2


def test_restart_keeps_the_exercise_settings(test_config, dummy_backend, no_sleep, tmp_path, low_memory_use):
    spec = AxisExerciseSpec(variant="rapid", every_n_programs=3)
    experiment, _ = _print(tmp_path / "experiment", dummy_backend, "library", spec)
    assert Experiment.parameters_from_dictionary(experiment.path)["axis_exercise"] == spec


@pytest.mark.parametrize("loader", ["library", "ascii"])
def test_a_failed_exercise_stops_the_run_and_names_where(test_config, dummy_backend, no_sleep, tmp_path,
                                                         low_memory_use, monkeypatch, loader):
    from nanofactorysystem.devices.aerotech import AerotechController

    original = AerotechController.run_program_as_task
    calls = []

    def run(self, program, *, task_id=None, **kwargs):
        if task_id == 2:
            calls.append(program)
            raise RuntimeError("simulated xOverCurrent on X")
        return original(self, program, task_id=task_id, **kwargs)

    monkeypatch.setattr(AerotechController, "run_program_as_task", run)
    path = tmp_path / "experiment"
    with pytest.raises(AxisExerciseError, match=r"Run stopped in the axis exercise after rect layer \d+, "
                                                r"part 1/\d+ \(printed up to line \d+\): .*xOverCurrent") as error:
        _print(path, dummy_backend, loader, AxisExerciseSpec())
    assert len(calls) == 1
    assert error.value.structure == "rect" and error.value.k == 1 and error.value.n > 1
    # the first part was printed: the layer continues behind it on a restart, nothing is exposed twice
    from nanofactorysystem.storage import ExperimentStore
    entry = ExperimentStore.open(path).read().progress["rect"][-1]
    assert entry["layer_id"] == error.value.layer_id and entry["status"] == "failed"
    assert entry.get("stop_line") and "axis exercise" in entry["error"]



@pytest.mark.parametrize("application, refused", [("dip_in", True), ("drop", False)])
def test_a_single_experiment_on_a_dip_in_substrate_refuses_the_exercise(test_config, dummy_backend, no_sleep,
                                                                         tmp_path, application, refused):
    """ Review finding: main.py tasks run single experiments on a substrate without run_substrate. """
    from nanofactorysystem.storage.substrate_store import SubstrateStore

    root = tmp_path / "data"
    store = SubstrateStore(root)
    label = store.create("Test", "TU", material={"substrate": "glass"}).label
    store.add_resin_drop(label, [[5720, 27190], [-3333, 17212]], material="SZ2080", application=application)
    if refused:
        with pytest.raises(ValueError, match="axis exercise.*dip_in"):
            make_experiment(None, dummy_backend, substrate_label=label, data_root=root,
                            axis_exercise=AxisExerciseSpec())
        assert not any((root / label).glob(f"{label}-*"))  # refused before the folder was created
    else:
        with make_experiment(None, dummy_backend, substrate_label=label, data_root=root,
                             axis_exercise=AxisExerciseSpec()) as experiment:
            assert experiment.axis_exercise == AxisExerciseSpec()


def _fail_first_exercise(monkeypatch):
    """ The first exercise on task 2 fails (simulated xOverCurrent); later ones run. """
    from nanofactorysystem.devices.aerotech import AerotechController

    original = AerotechController.run_program_as_task
    calls = []

    def run(self, program, *, task_id=None, **kwargs):
        if task_id == 2:
            calls.append(program)
            if len(calls) == 1:
                raise RuntimeError("simulated xOverCurrent on X")
        return original(self, program, task_id=task_id, **kwargs)

    monkeypatch.setattr(AerotechController, "run_program_as_task", run)
    return calls


@pytest.mark.parametrize("loader", ["library", "ascii"])
@pytest.mark.parametrize("split", [True, False])
def test_restart_after_an_exercise_stop_prints_nothing_twice(test_config, dummy_backend, no_sleep, tmp_path,
                                                             low_memory_use, monkeypatch, loader, split):
    """ Review findings: record and housekeeping after the stop, restart behind the part (k < n) or with the
    next layer (k == n), every layer printed exactly once. """
    from nanofactorysystem.storage import ExperimentStore

    _fail_first_exercise(monkeypatch)
    path = tmp_path / "experiment"
    with pytest.raises(AxisExerciseError, match="restart_experiment.py") as error:
        _print(path, dummy_backend, loader, AxisExerciseSpec(), max_lines=30 if split else None)
    assert (error.value.k < error.value.n) == split
    record = ExperimentStore.open(path).read()
    entry = record.progress["rect"][-1]
    assert entry["layer_id"] == error.value.layer_id and "axis exercise" in entry["error"]
    assert entry["status"] == ("failed" if split else "axis_exercise_failed")
    assert (path / "experiment_summary.json").is_file()  # housekeeping ran as for a stopped layer

    n_layers = len(list((path / "structures" / "rect" / "programs").glob("program_rect.*.txt")))
    assert n_layers > 1
    if split:
        # The test rectangle gates the laser in its body: T178 cannot continue behind the part (T234). The
        # message says so up front, and the restart refuses instead of exposing anything twice.
        assert "cannot continue layer" in str(error.value) and "--from-start" in str(error.value)
        with Experiment(**Experiment.parameters_from_dictionary(path), backend=dummy_backend) as restarted:
            with pytest.raises(ValueError, match="--from-start"):
                restarted.restart_experiment()
        return
    assert "continues with the layer after layer" in str(error.value)
    with Experiment(**Experiment.parameters_from_dictionary(path), backend=dummy_backend) as restarted:
        restarted.restart_experiment()
    printed = printed_layers(path)
    assert sorted(printed) == list(range(n_layers)) and len(printed) == n_layers  # each layer once
    assert ExperimentStore.open(path).read().status == "finished"
