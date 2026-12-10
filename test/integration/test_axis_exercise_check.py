"""Lab check of the axis exercise (T231): the five test programs and a dry run of one step."""
import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[2] / "mains" / "lab_checks" / "axis_exercise_check.py"


@pytest.fixture
def check():
    spec = importlib.util.spec_from_file_location("axis_exercise_check", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_write_produces_the_five_programs(check, tmp_path):
    files = check.main(["write", "--out", str(tmp_path)])
    assert [f.name for f in files] == ["T0_small_rapid.pgm", "T1_small_arc.pgm", "T2_full_rapid.pgm",
                                       "T3_full_arc.pgm", "T4_arc_full_circle.pgm"]
    programs = check.programs()
    for file in files:
        text = file.read_text(encoding="ascii")
        assert text == programs[file.stem]
        assert "GALVO LASEROVERRIDE A OFF" in text and "END PROGRAM" in text
    assert "RAPID Z-1 F1" in programs["T1_small_arc"] and "CW X-1 Y0 I-0.5 J0 F1" in programs["T1_small_arc"]
    assert "RAPID Z-10 F1" in programs["T3_full_arc"] and "CCW X-20 Y0 I-10 J0 F1" in programs["T3_full_arc"]
    assert "CW X0 Y0 I-1 J0 F1" in programs["T4_arc_full_circle"]
    assert "CW " not in programs["T0_small_rapid"] and "CW " not in programs["T2_full_rapid"]


def test_committed_reference_programs_match_the_generator(check):
    programs = check.programs()
    for name, text in programs.items():
        assert (check.PROGRAMS / f"{name}.pgm").read_text(encoding="ascii") == text, name


@pytest.mark.parametrize("step", ["T1", "T0", "T4"])
def test_dry_run_step_returns_to_the_start(check, tmp_path, step):
    result = check.main(["run", "--step", step, "--dry-run", "--out", str(tmp_path / "run"),
                         "--programs", str(tmp_path / "programs")])
    stored = json.loads((tmp_path / "run" / "result.json").read_text(encoding="utf-8"))
    assert stored == result
    assert result["step"].startswith(step) and result["backend"] == "dummy"
    assert result["error"] is None and result["axis_faults"] == {}
    assert result["deviation_um"] < 1.0
    assert result["duration_s"] >= 0


def test_unknown_step_is_refused(check, tmp_path):
    with pytest.raises(SystemExit):
        check.main(["run", "--step", "T9", "--dry-run", "--out", str(tmp_path)])
