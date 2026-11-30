"""Program runs from controller logs and the early-end probe programs (T176)."""
import importlib.util
from pathlib import Path

import pytest

from nanofactorysystem.devices.aerotech.run_report import classify, program_runs, summarise_early_ends

MAINS = Path(__file__).parents[2] / "mains"


def entry(command, answer, t):
    return f"[SUCCESS] '{command}\\n' -> '{answer}' <{t:.3f} -> {t + 0.02:.3f} ping=20ms>"


def run_log(stem, t0, lines, end_state, counter=1):
    """ Load, start and polls every 0.5 s reaching ``lines[-1]``, ending in ``end_state``. """

    out = [entry(f'PROGRAM 1 LOAD "C:\\\\Users\\\\lab\\\\nfs_ab12cd_{counter:04d}_{stem}.pgm"', "", t0),
           entry("PROGRAM 1 START", "", t0 + 1)]
    query = "~STATUS (1, TaskMode) (1, TaskState) (1, TaskStatus0) (1, TaskStatus1) (1, TaskStatus2) (1, ProgramLineNumber)"
    for k, line in enumerate(lines):
        state = end_state if k == len(lines) - 1 else 4
        out.append(entry(query, f"2 {state} 0 0 0 {line}", t0 + 1 + 0.5 * (k + 1)))
    out += [entry("PROGRAM 1 STOP", "", t0 + 2 + 0.5 * len(lines)),  # clean-up: the task is idle afterwards
            entry(query, f"2 2 0 0 0 {lines[-1]}", t0 + 3 + 0.5 * len(lines))]
    return out


def test_runs_with_duration_line_and_end():
    log = "\n".join(["Commands:", *run_log("program_s.068.part01of42", 1000.0, [100, 8000, 16679], 7),
                     *run_log("ifov_off", 1100.0, [3], 7, counter=2),
                     *run_log("program_s.068.resume_from_33303.part01of41", 1200.0, [50, 16678], 7, counter=3),
                     *run_log("program_s.069.part01of03", 1300.0, [10, 20, 29991], 7, counter=4),
                     *run_log("program_s.067.part02of05", 1400.0, [10, 77], 8, counter=5)])

    runs = program_runs(log, "session 007")

    assert [r.stem for r in runs] == ["program_s.068.part01of42", "ifov_off", "program_s.068.resume_from_33303.part01of41",
                                      "program_s.069.part01of03", "program_s.067.part02of05"]
    first = runs[0]
    assert first.last_line == 16679 and first.last_state == 7 and first.duration_s == pytest.approx(1.5)
    assert first.lines_per_s == pytest.approx(16679 / 1.5) and first.source == "session 007"
    kinds = [classify(runs[0], 29991), classify(runs[2], 29991), classify(runs[3], 29991), classify(runs[4], 29991),
             classify(runs[3], None)]
    assert kinds == ["early end", "early end", "complete", "error", "complete (length unknown)"]
    text = summarise_early_ends(zip([runs[0], runs[2], runs[3], runs[4]], kinds[:4]))
    assert text[0] == "2 early end(s), 1 complete run(s), 1 task error(s)"
    assert "line 16678-16679" in text[1]
    assert "took longer than the shortest early end" in text[2]  # the 069 part ran 1.5 s, the 068 one 1.0 s


def _probe():
    spec = importlib.util.spec_from_file_location("early_end_probe", MAINS / "lab_checks" / "early_end_probe.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_dry_program_switches_the_laser_off_and_scales_the_feed_rates():
    probe = _probe()
    lines = ["GALVO LASEROVERRIDE A AUTO", "$AO[0].A=1.54", "F5", "AF5", "BF5", "ZF1", "IFOV ON",
             "RAPID A-1.0 B-1.0", "LINEAR A-1.0 B-0.99 F4", "' F9 in a comment", "IFOV OFF", "END PROGRAM"]

    dry, info = probe.dry_program(lines, 0.5)

    assert dry[:6] == ["GALVO LASEROVERRIDE A OFF", "$AO[0].A=0", "F2.5", "AF2.5", "BF2.5", "ZF0.5"]
    assert dry[7:10] == ["RAPID A-1.0 B-1.0", "LINEAR A-1.0 B-0.99 F2", "' F9 in a comment"]
    assert info == {"gate_lines": 1, "power_lines": 1, "feed_words": 5, "critical_lines": 0, "xy_lines": 0,
                    "commented_lines": 0, "replaced_lines": 0}
    assert probe.dry_program(lines)[0][2:6] == ["F5", "AF5", "BF5", "ZF1"]
    with pytest.raises(ValueError, match="cannot be made dry"):
        probe.dry_program(["LINEAR A1 B1"])


def test_dry_program_can_drop_the_critical_section_and_the_xy_header_move():
    probe = _probe()
    lines = ["' Part 15 of 16", "LINEAR X0.0000000000 Y19.0000000000", "LOOKAHEAD FAST", "CRITICAL START",
             "GALVO LASEROVERRIDE A AUTO", "LINEAR X1 Y2", "LINEAR A1 B1", "CRITICAL END", "IFOV OFF"]

    dry, info = probe.dry_program(lines, no_critical=True, no_xy_line=True)

    assert dry[1] == "' (probe) LINEAR X0.0000000000 Y19.0000000000" and dry[3] == "' (probe) CRITICAL START"
    assert dry[5] == "LINEAR X1 Y2"  # behind the setup: kept
    assert dry[7] == "' (probe) CRITICAL END" and info["critical_lines"] == 2 and info["xy_lines"] == 1
    assert probe.dry_program(lines)[0][1:4] == lines[1:4]


def test_synthetic_probe_runs_on_the_simulated_controller(test_config, dummy_backend, tmp_path):
    from nanofactorysystem.devices.aerotech import Aerotech3200

    probe = _probe()
    lines = probe.synthetic_program(10)
    assert lines[1] == "IFOV OFF" and "GALVO LASEROVERRIDE A OFF" in lines and len(lines) == 6 + 10 + 2
    program = tmp_path / "probe.pgm"
    program.write_text("\n".join(lines) + "\n")
    controller = Aerotech3200(transport_factory=lambda: dummy_backend.transport, program_dir=tmp_path)
    controller.connect()
    try:
        text = probe.run_probe(controller, program, len(lines))
    finally:
        controller.close()
    assert "probe.pgm: complete" in text and f"line {len(lines)} of {len(lines)}" in text
    assert "nothing acknowledged yet" in text
    assert not dummy_backend.world.exposures


def test_stop_content_counts_bytes_and_statements_up_to_the_stop(tmp_path, capsys):
    spec = importlib.util.spec_from_file_location("stop_content", MAINS / "lab_checks" / "stop_content.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    split = tmp_path / "structures" / "s" / "split"
    split.mkdir(parents=True)
    (split / "p.part1of2.txt").write_text("' Part 1\nIFOV ON\n$AO[0].A=1.2\nLINEAR A1 B2 F3\nRAPID A0 B0\n"
                                          "LINEAR A1 B1 ' F9\nIFOV OFF\n", newline="\n")

    _, size, counts = module.content(split / "p.part1of2.txt", 5)
    assert size == len("' Part 1\nIFOV ON\n$AO[0].A=1.2\nLINEAR A1 B2 F3\nRAPID A0 B0\n")
    assert counts == {"IFOV": 1, "$AO[].A": 1, "LINEAR": 1, "RAPID": 1, "(motion)": 2}

    module.main(["--experiment", str(tmp_path), "p.part1of2:7"])
    out = capsys.readouterr().out.splitlines()
    assert out[0].split()[:3] == ["program", "line", "bytes"] and out[1].startswith("p.part1of2")


def test_from_line_keeps_header_and_footer_and_starts_behind_the_line():
    probe = _probe()
    body = []
    for k in range(6):
        body += [f"RAPID A{k} B0", f"LINEAR A{k} B1"]
    lines = ["' Part 1 of 2", "GALVO LASEROVERRIDE A AUTO", "IFOV ON", *body, "IFOV OFF", "END PROGRAM"]

    short, offset = probe.from_line(lines, 7)  # line 7 is "LINEAR A1 B1"; the next RAPID is line 8

    assert short[:3] == lines[:3] and short[3] == "RAPID A2 B0" and short[-2:] == ["IFOV OFF", "END PROGRAM"]
    assert lines[3 + offset] == short[3] and offset == 4  # probe line 4 is original line 8


def test_from_line_behind_the_end_of_a_short_part_is_a_clear_error():
    # T181: --from-line 40000 on the 30 000-line parts of DOE_circle_V2 raised LayerCompleteError
    probe = _probe()
    lines = ["' Part 1 of 2", "GALVO LASEROVERRIDE A AUTO", "IFOV ON", "RAPID A0 B0", "LINEAR A1 B1", "IFOV OFF",
             "END PROGRAM"]

    with pytest.raises(ValueError, match="nothing to run behind line 40000: the program has 7 lines"):
        probe.from_line(lines, 40000)
    assert probe.fraction_line(lines, 0.5) == 3
    with pytest.raises(ValueError, match="between 0 and 1"):
        probe.fraction_line(lines, 1.5)


def test_an_interrupted_probe_is_stopped_and_removed(test_config, dummy_backend, tmp_path, monkeypatch):
    # T181: Ctrl+C left the probe running on task 1 and added on the controller
    from nanofactorysystem.devices.aerotech import Aerotech3200
    from nanofactorysystem.devices.aerotech.task import Task

    probe = _probe()
    lines = probe.synthetic_program(10)
    program = tmp_path / "probe.pgm"
    program.write_text("\n".join(lines) + "\n")
    controller = Aerotech3200(transport_factory=lambda: dummy_backend.transport, program_dir=tmp_path)
    controller.connect()

    def interrupted(self, *args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(Task, "wait_to_finish", interrupted)
    try:
        with pytest.raises(KeyboardInterrupt):
            probe.run_probe(controller, program, len(lines))
    finally:
        controller.close()
    assert controller.exec_programs == {}
    assert not any(name.startswith("nfs_") for name in dummy_backend.transport.loaded_programs)
    assert "PROGRAM 1 STOP" in dummy_backend.calllog.commands()


def test_dry_program_comments_out_lines_by_their_first_word():
    probe = _probe()
    lines = ["LOOKAHEAD FAST", "VELOCITY ON", "GALVO LASEROVERRIDE A AUTO", "LINEAR A1 B1", "lookahead fast"]

    dry, info = probe.dry_program(lines, comment_out=("LOOKAHEAD", "galvo"))

    assert dry[0] == "' (probe) LOOKAHEAD FAST" and dry[4] == "' (probe) lookahead fast"
    assert dry[2] == "GALVO LASEROVERRIDE A OFF"  # the gate is always switched off, never commented out
    assert dry[1] == "VELOCITY ON" and info["commented_lines"] == 2


def test_dry_program_replaces_whole_lines():
    probe = _probe()
    lines = ["WAIT  mode auto", "GALVO LASEROVERRIDE A AUTO", "LINEAR A1 B1", "WAIT MODE AUTO ' comment"]

    dry, info = probe.dry_program(lines, replace=(("WAIT MODE AUTO", "WAIT MODE MOVEDONE"),))

    assert dry[0] == "WAIT MODE MOVEDONE" and dry[3] == lines[3] and info["replaced_lines"] == 1
    with pytest.raises(SystemExit):
        probe.main(["part", "--file", "x.txt", "--replace", "WAIT MODE AUTO"])


def test_stop_content_path_figures(tmp_path):
    spec = importlib.util.spec_from_file_location("stop_content", MAINS / "lab_checks" / "stop_content.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    program = tmp_path / "p.txt"
    program.write_text("IFOV ON\nRAPID A0.0 B0.5\nLINEAR A0.0005 B0.5\nRAPID A0.0100 B0.5\nLINEAR A0.0050 B0.5\n"
                       "RAPID A0.0 B0.6\n", newline="\n")

    figures = module.geometry(program, 5)

    assert figures["path_mm"] == pytest.approx(0.0005 + 0.0095 + 0.005, abs=1e-6)
    assert figures["exposed_mm"] == pytest.approx(0.0055, abs=1e-6)
    assert figures["short_linear"] == 1 and figures["reversals"] == 1 and figures["rows"] == 1
    assert figures["a_range_mm"] == 0.01 and figures["distinct_numbers"] == 5
