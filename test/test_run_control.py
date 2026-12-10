"""Run control and progress events (T97): runner, pause, abort, restart, stop_now, events."""

import logging
import threading
import time

import pytest

from nanofactorysystem.aerobasic.programs.drawings.lines import Rectangle3D
from nanofactorysystem.devices.coordinate_system import Point2D, Point3D
from nanofactorysystem.experiment import Experiment
from nanofactorysystem.experiment_spec import ExperimentSpec, StructureSpec
from nanofactorysystem.run_control import (EventBus, RunAborted, RunControl, RunStopped, bind,
                                           check_stop, unbind)
from nanofactorysystem.runner import ExperimentRunner
from nanofactorysystem.storage import ExperimentStore

RESIN_EDGES = [[5720, 22330], [-3333, 22420], [1660, 17212], [1200, 27190]]
CENTER = Point2D(1310, 19500)


def _spec(n=3):
    rect = Rectangle3D(Point3D(0, 0, -1), 20, 20, 2, hatch_size=2.0, slice_size=1.0, velocity=1000,
                       acceleration=500)
    return ExperimentSpec(name="runner_test", objective="Zeiss 20x", center=CENTER, grid=(1, n),
                          skip_corner=True,
                          structures=[StructureSpec(f"r{i}", rect, axes="XYZ") for i in range(n)])


def _runner(dummy_backend, tmp_path, **kwargs):
    import matplotlib
    matplotlib.use("Agg")
    runner = ExperimentRunner(_spec(), user="Test", resin_edges=RESIN_EDGES, path=tmp_path / "out",
                              backend=dummy_backend, plane=dummy_backend.world.sample.plane(), **kwargs)
    events = []
    runner.events.subscribe(events.append)
    return runner, events


# ------------------------------------------------------------------------------- unit level
def test_event_bus_without_subscribers_and_broken_subscriber(caplog):
    bus = EventBus()
    assert bus.emit("x") is None
    seen = []
    bus.subscribe(seen.append)

    def broken(event):
        raise RuntimeError("bad GUI")

    bus.subscribe(broken)
    with caplog.at_level(logging.ERROR):
        event = bus.emit("layer_started", structure="s", layer_id=1)
    assert seen == [event] and event.to_json()["schema_version"] == "1.0"
    bus.emit("layer_finished")
    assert len(seen) == 2  # broken subscriber removed, the bus goes on


def test_checkpoints_pause_resume_and_abort_rules():
    control = RunControl()
    control.checkpoint("layer")  # nothing requested: returns at once
    control.abort("structure")
    control.checkpoint("layer")  # abort after the structure: layers continue
    with pytest.raises(RunAborted):
        control.checkpoint("structure")
    control = RunControl(max_pause_s=0.05)
    control.pause("HR")
    drained = []
    threading.Timer(0.3, control.resume).start()
    control.checkpoint("layer", structure="s", layer_id=3, while_paused=lambda: drained.append(1))
    assert drained and control.pauses[0]["requested_by"] == "HR"
    assert control.paused_total_s > 0.2
    with pytest.raises(ValueError):
        control.abort("now")


def test_stop_now_raises_through_check_stop_only_when_bound():
    control = RunControl()
    check_stop()  # nothing bound: no-op
    bind(control)
    try:
        check_stop()
        control.stop_now()
        with pytest.raises(RunStopped):
            check_stop()
    finally:
        unbind()
    check_stop()
    assert issubclass(RunStopped, KeyboardInterrupt)


# ------------------------------------------------------------------------- dummy dry runs
@pytest.mark.slow
def test_runner_emits_events_for_steps_structures_and_layers(test_config, dummy_backend, no_sleep,
                                                           tmp_path):
    runner, events = _runner(dummy_backend, tmp_path)
    runner.start()
    folder = runner.result(timeout=300)
    kinds = [e.kind for e in events]
    assert kinds[0] == "run_started" and kinds[-1] == "run_finished"
    assert events[-1].data["reason"] == "finished" and runner.reason == "finished"
    steps = [e.data["step"] for e in events if e.kind == "step_started"]
    assert steps == ["plane_fit", "build", "print"]
    started = [e for e in events if e.kind == "structure_started"]
    assert [e.structure for e in started] == ["r0", "r1", "r2"] and started[0].total == 3
    finished = [e.data["status"] for e in events if e.kind == "structure_finished"]
    assert finished == ["printed"] * 3
    assert kinds.count("layer_started") == kinds.count("layer_finished") > 0
    assert all(e.run_id == runner.run_id for e in events)
    assert ExperimentStore.open(folder).read().status == "finished"


@pytest.mark.slow
def test_pause_abort_and_restart(test_config, dummy_backend, no_sleep, tmp_path):
    control = RunControl()
    runner, events = _runner(dummy_backend, tmp_path, control=control)

    def on_event(event):
        if event.kind == "structure_finished" and event.structure == "r0":
            control.pause("test")
        if event.kind == "paused":
            control.abort("layer")  # from the GUI while waiting

    runner.events.subscribe(on_event)
    runner.start()
    with pytest.raises(RunAborted):
        runner.result(timeout=300)
    assert runner.reason == "aborted"
    kinds = [e.kind for e in events]
    assert "paused" in kinds and "abort_requested" in kinds
    folder = tmp_path / "out" / "runner_test"
    record = ExperimentStore.open(folder).read()
    assert record.status == "aborted"
    assert record.structure("r0").status == "printed" and record.structure("r1").status != "printed"
    with Experiment(**Experiment.parameters_from_dictionary(folder), backend=dummy_backend) as experiment:
        experiment.restart_experiment()
    record = ExperimentStore.open(folder).read()
    assert record.status == "finished" and all(s.status == "printed" for s in record.structures)


@pytest.mark.slow
def test_stop_now_stops_the_run(test_config, dummy_backend, no_sleep, tmp_path):
    control = RunControl()
    runner, events = _runner(dummy_backend, tmp_path, control=control)
    runner.events.subscribe(lambda e: control.stop_now() if e.kind == "layer_started" else None)
    runner.start()
    with pytest.raises(RunStopped):
        runner.result(timeout=300)
    assert runner.reason == "stopped"
    assert [e.data["status"] for e in events if e.kind == "structure_finished"] == ["stopped"]
    assert ExperimentStore.open(tmp_path / "out" / "runner_test").read().status == "aborted"


@pytest.mark.slow
def test_confirm_question_is_an_event_and_can_stop_the_run(test_config, dummy_backend, no_sleep,
                                                           tmp_path):
    questions = []
    runner, events = _runner(dummy_backend, tmp_path,
                             confirm=lambda q: questions.append(q) or "plane" in q.lower())
    runner.start()
    folder = runner.result(timeout=300)
    assert questions[0] == "Run plane fitting?" and "FINAL STEP" in questions[-1]
    assert [e.message for e in events if e.kind == "confirm_requested"] == questions
    assert ExperimentStore.open(folder).read().status != "finished"  # print refused


@pytest.mark.slow
def test_stopped_structure_is_skipped_unless_resume_stopped(test_config, dummy_backend, no_sleep,
                                                            tmp_path, caplog):
    control = RunControl()
    runner, events = _runner(dummy_backend, tmp_path, control=control)
    runner.events.subscribe(lambda e: control.stop_now()
                            if e.kind == "layer_started" and e.structure == "r1" else None)
    runner.start()
    with pytest.raises(RunStopped):
        runner.result(timeout=300)
    folder = tmp_path / "out" / "runner_test"
    assert ExperimentStore.open(folder).read().structure("r1").status == "stopped"
    with caplog.at_level(logging.WARNING):
        with Experiment(**Experiment.parameters_from_dictionary(folder), backend=dummy_backend) as e:
            e.restart_experiment()
    record = ExperimentStore.open(folder).read()
    assert record.structure("r1").status == "stopped" and record.structure("r2").status == "printed"
    assert any("stopped by the user and is skipped" in r.message for r in caplog.records)
    with Experiment(**Experiment.parameters_from_dictionary(folder), backend=dummy_backend,
                    resume_stopped=True) as e:
        e.restart_experiment()
    assert ExperimentStore.open(folder).read().structure("r1").status == "printed"


def test_a_failed_run_names_its_cause(test_config, dummy_backend, no_sleep, tmp_path):
    """Regression: the GUI event log only said "Run failed"; the cause was in the traceback."""
    far = [[x + 50000, y] for x, y in RESIN_EDGES]  # the experiment lies outside this drop
    runner = ExperimentRunner(_spec(), user="Test", resin_edges=far, path=tmp_path / "out",
                              backend=dummy_backend, plane=dummy_backend.world.sample.plane())
    events = []
    runner.events.subscribe(events.append)
    runner.start()
    with pytest.raises(ValueError):
        runner.result(timeout=300)
    assert runner.reason == "failed"
    errors = [e.message for e in events if e.kind == "error"]
    assert any("outside the resin drop" in m for m in errors), errors
    finished = [e for e in events if e.kind == "run_finished"][-1]
    assert "outside the resin drop" in finished.data["error"]
