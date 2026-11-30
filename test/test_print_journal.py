"""The print journal and the restart after a crash or Ctrl+C (T182)."""
from pathlib import Path

import pytest

from nanofactorysystem.experiment import Experiment
from nanofactorysystem.print_journal import JOURNAL_NAME, append_event, layer_parts, read_events
from nanofactorysystem.storage import ExperimentStore

from test_experiment import _check_no_double_exposure, _ifov_experiment, _record_library_runs, _record_runs


def test_journal_pairs_starts_and_ends(tmp_path):
    part = tmp_path / "structures" / "s" / "programs" / "split" / "p.001.part1of2.txt"
    other = part.with_name("p.001.part2of2.txt")
    append_event(tmp_path, "start", "s", 1, part)
    append_event(tmp_path, "end", "s", 1, part, status="ok", line=10)
    append_event(tmp_path, "start", "s", 1, other)               # never ended: a crash
    append_event(tmp_path, "start", "t", 0, part)                # another structure
    with open(tmp_path / JOURNAL_NAME, "a") as f:
        f.write('{"event": "end", "struct')                      # cut off by the crash

    events = read_events(tmp_path)
    runs = layer_parts(events, tmp_path, "s")

    assert len(events) == 4 and events[0]["part"] == "structures/s/programs/split/p.001.part1of2.txt"
    assert [(r.part.name, r.line, r.status) for r in runs[1]] == [("p.001.part1of2.txt", 10, "ok"),
                                                                  ("p.001.part2of2.txt", None, "unknown")]
    assert read_events(tmp_path / "missing") == []


class Crash(Exception):
    """ Stands for a process that dies while a part runs (no handler runs). """


def test_restart_after_a_crash_of_a_library_run_continues_behind_the_running_part(
        test_config, dummy_backend, no_sleep, tmp_path, monkeypatch, caplog):
    from nanofactorysystem.devices.aerotech import loader as loader_module
    monkeypatch.setattr(loader_module, "used_memory_gb", lambda: 4.0)

    with pytest.raises(Crash):
        with _ifov_experiment(tmp_path, dummy_backend, max_program_lines=150, program_loader="library") as experiment:
            experiment.build_programs()
            layers = [Path(f) for f in experiment.structure_configs[0]["layer_files"]]
            runs = _record_library_runs(experiment, _record_runs(experiment))
            start = experiment._loader.start
            starts = []

            def crash_on_the_second_start(task_id):
                starts.append(task_id)
                start(task_id)
                if len(starts) == 2:
                    raise Crash()

            experiment._loader.start = crash_on_the_second_start
            experiment.print_experiment()
    progress = ExperimentStore.open(tmp_path).read().progress["ifov"]
    assert progress == [] or all(e["status"] == "ok" for e in progress)  # no failure stored: the process "died"

    with Experiment(**Experiment.parameters_from_dictionary(tmp_path), backend=dummy_backend) as experiment:
        more = _record_library_runs(experiment, _record_runs(experiment))
        experiment.restart_experiment()

    assert ExperimentStore.open(tmp_path).read().status == "finished"
    assert "was started but where it stopped is not known" in caplog.text
    names = [name for name, _ in runs + more]
    assert names[1].startswith(layers[0].stem + ".part2of")       # the part that ran when the process died
    assert any(".resume_from_" in name for name, _ in more)       # the layer went on behind it
    # The part counts as run to its end; a line at the cut may be left out (a gap), none runs twice
    _check_no_double_exposure(layers, runs + more, {1: None})


def test_ctrl_c_stops_the_ascii_part_and_the_restart_continues_behind_it(test_config, dummy_backend, no_sleep,
                                                                          tmp_path, monkeypatch):
    from nanofactorysystem.devices.aerotech.task import Task

    wait = Task.wait_to_finish
    calls = []

    def interrupted_on_the_second_part(self, *args, **kwargs):
        calls.append(self)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return wait(self, *args, **kwargs)

    with pytest.raises(KeyboardInterrupt):
        with _ifov_experiment(tmp_path, dummy_backend, max_program_lines=150) as experiment:
            experiment.build_programs()
            layers = [Path(f) for f in experiment.structure_configs[0]["layer_files"]]
            runs = _record_runs(experiment)
            monkeypatch.setattr(Task, "wait_to_finish", interrupted_on_the_second_part)
            experiment.print_experiment()
    monkeypatch.undo()
    commands = dummy_backend.calllog.commands()
    assert "PROGRAM 1 STOP" in commands
    ends = [e for e in read_events(tmp_path) if e["event"] == "end"]
    assert ends[-1]["status"] == "interrupted" and ends[-1]["line"] is None

    with Experiment(**Experiment.parameters_from_dictionary(tmp_path), backend=dummy_backend,
                    program_loader="ascii") as experiment:
        more = _record_runs(experiment)
        experiment.restart_experiment()

    assert ExperimentStore.open(tmp_path).read().status == "finished"
    assert any(".resume_from_" in name for name, _ in more)
    _check_no_double_exposure(layers, runs + more, {1: None})  # the interrupted part (run 2): a gap at most


def test_ctrl_c_while_loading_counts_nothing_of_the_part_as_printed(test_config, dummy_backend, no_sleep, tmp_path):
    with pytest.raises(KeyboardInterrupt):
        with _ifov_experiment(tmp_path, dummy_backend, max_program_lines=150) as experiment:
            experiment.build_programs()
            run = experiment.a3200.run_program_as_task
            loads = []

            def interrupted_load(path, *args, **kwargs):
                loads.append(path)
                if len(loads) == 2:
                    raise KeyboardInterrupt  # before the program was started
                return run(path, *args, **kwargs)

            experiment.a3200.run_program_as_task = interrupted_load
            experiment.print_experiment()

    ends = [e for e in read_events(tmp_path) if e["event"] == "end"]
    assert ends[-1]["status"] == "interrupted" and ends[-1]["line"] == 0
