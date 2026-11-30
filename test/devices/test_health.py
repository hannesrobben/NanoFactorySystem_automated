"""Tests for the controller health check and recovery level R0 (T133)."""
import pytest

from nanofactorysystem.aerobasic.ascii import AerotechAsciiInterface
from nanofactorysystem.backends.dummy import FakeA3200Transport, SimulatedWorld
from nanofactorysystem.devices.aerotech.health import controller_health, parse_tasklist, recover_r0


@pytest.fixture
def transport():
    return FakeA3200Transport(SimulatedWorld(seed=0))


@pytest.fixture
def api(transport):
    api = AerotechAsciiInterface(transport_factory=lambda: transport)
    api.connect()
    return api


def with_axis_fault(transport, axis="Z", fault=4):
    original = transport._axis_item

    def axis_item(name, item):
        if name == axis and item == "AxisFault":
            return str(fault)
        return original(name, item)

    transport._axis_item = axis_item


def test_healthy_controller(api):
    report = controller_health(api, check_processes=False)

    assert report.ok and report.version == "4.9.0.0"
    assert report.tasks == {1: "idle", 2: "idle"}
    assert report.axes["Z"] == {"fault": 0, "enabled": True, "homed": True}
    assert "Controller health: ok" in report.text()


def test_axis_fault_and_task_error_are_problems(api, transport):
    with_axis_fault(transport)
    transport.world.task(2).state = 8

    report = controller_health(api, check_processes=False)

    assert not report.ok
    assert report.problems == ["task 2 is in the error state", "axis Z has fault 4 (CwEOTLimit)"]


def test_disabled_or_unhomed_axis_is_a_problem(api, transport):
    # Lab 2026-11-28 (T169): after an axis fault and R0 the X axis was disabled and the check still said "ok"
    transport.world.enabled.discard("X")
    original = transport._axis_item
    transport._axis_item = lambda axis, item: "0" if (axis, item) == ("B", "AxisStatus") else original(axis, item)

    report = controller_health(api, check_processes=False)

    assert not report.ok
    assert report.problems == ["axis X is disabled", "axis B is not homed"]
    assert report.axes["X"] == {"fault": 0, "enabled": False, "homed": True}


def test_unreachable_interface(transport):
    api = AerotechAsciiInterface(transport_factory=lambda: transport)  # never connected

    report = controller_health(api, check_processes=False)

    assert not report.ok and not report.ascii_ok and "ASCII interface not usable" in report.problems[0]


def test_recovery_level_r0_moves_nothing(api, transport):
    transport.world.task(1).state = 8
    position = dict(transport.world.stage)

    steps = recover_r0(api)

    assert steps == ["task 1 stopped", "task 2 stopped", "python_aerobasic_program.pgm removed",
                     "faults acknowledged"]
    assert transport.world.task(1).state == 2 and transport.world.stage == position


def test_parse_tasklist_in_any_locale():
    text = ('"A3200CallbackService.exe","7264","Services","0","1.845.120 K"\r\n'
            '"A3200AsciiInterface.exe","7712","Services","0","34,560 K"\r\n'
            'INFO: No tasks are running which match the specified criteria.\r\n')

    rows = parse_tasklist(text)

    assert rows == [{"name": "A3200CallbackService.exe", "pid": 7264, "working_set_gb": 1.76},
                    {"name": "A3200AsciiInterface.exe", "pid": 7712, "working_set_gb": 0.033}]


def test_controller_health_script_dry_run(capsys):
    import importlib.util
    from pathlib import Path

    script = Path(__file__).parents[2] / "mains" / "controller_health.py"
    spec = importlib.util.spec_from_file_location("controller_health", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert module.main(["--dry-run", "--r0"]) == 0
    out = capsys.readouterr().out
    assert "R0: faults acknowledged" in out and "Controller health: ok" in out

    # T181: a program another process left added is removed by name
    assert module.main(["--dry-run", "--remove-program", "NFS_PROBE.PGM"]) == 0
    out = capsys.readouterr().out
    assert "R0: NFS_PROBE.PGM" in out and "R0: python_aerobasic_program.pgm" in out


def test_recovery_level_r0_removes_the_given_names(api, transport):
    """ T152: R0 removes the execution names the controller still lists and reports each removal. """

    removed = []

    steps = recover_r0(api, tasks=(1,), program_names=("nfs_abc123_0001_layer.pgm",), on_removed=removed.append)

    assert steps == ["task 1 stopped", "nfs_abc123_0001_layer.pgm removed", "faults acknowledged"]
    assert removed == ["nfs_abc123_0001_layer.pgm"]
    assert 'REMOVEPROGRAM "nfs_abc123_0001_layer.pgm"' in transport.world.calllog.commands()


def test_recovery_level_r1_restarts_the_interface_and_reconnects(api, transport):
    # T133: R1 terminates the ASCII interface (here simulated) and reconnects; nothing moves
    from nanofactorysystem.devices.aerotech.health import recover_r1
    restarts = []

    steps = recover_r1(api, lambda: restarts.append(1) or "terminated")

    assert restarts == [1] and steps[0] == "ASCII interface terminated: terminated"
    assert "answers again" in steps[1] and api.is_opened
    assert controller_health(api, check_processes=False).ok


def test_recovery_level_r1_gives_up_after_the_wait(api, transport):
    from nanofactorysystem.aerobasic.ascii import AerotechError
    from nanofactorysystem.devices.aerotech.health import recover_r1
    transport.refuse_connection = True

    with pytest.raises(AerotechError, match="did not answer within 2 s"):
        recover_r1(api, lambda: "", wait_s=2.0, interval_s=0.5, sleep=lambda s: None)


def test_recovery_level_r2_resets_the_controller(api, transport):
    from nanofactorysystem.devices.aerotech.health import reset_controller

    steps = reset_controller(api)

    assert "controller reset" in steps[0] and "enable and home" in steps[0]


def test_controller_health_script_recovery_levels(capsys):
    # T133: R1 without question, R2 and R3 only after the confirmation (a message box on the lab PC)
    import importlib.util
    from pathlib import Path

    script = Path(__file__).parents[2] / "mains" / "controller_health.py"
    spec = importlib.util.spec_from_file_location("controller_health", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    questions = []

    assert module.main(["--dry-run", "--r1"], confirm=lambda q: questions.append(q) or True) == 0
    assert "R1: ASCII interface terminated: simulated" in capsys.readouterr().out and not questions
    assert module.main(["--dry-run", "--r2"], confirm=lambda q: questions.append(q) or False) == 1
    assert "R2 not confirmed" in capsys.readouterr().out and "R2 resets the controller" in questions[-1]
    module.main(["--dry-run", "--r2"], confirm=lambda q: True)
    assert "R2: controller reset" in capsys.readouterr().out
    assert module.main(["--dry-run", "--r3"], confirm=lambda q: False) == 1


def test_enable_and_home_moves_y_out_of_the_way_before_x(api, transport):
    """ X can only be homed while Y stands at +80 000 µm; afterwards Y returns to 0 (maintainer 2026-11-30). """
    from nanofactorysystem.devices.aerotech.health import enable_and_home
    transport.world.enabled.discard("X")

    steps = enable_and_home(api)

    assert steps == ["ENABLE X Y Z A B", "HOME Y Z A B", "MOVEABS Y 80 10", "WAIT MOVEDONE Y", "HOME X",
                     "MOVEABS Y 0 10", "WAIT MOVEDONE Y"]
    commands = transport.world.calllog.commands()
    assert commands.index("HOME X") > commands.index("MOVEABS Y 80 10") > commands.index("HOME Y Z A B")
    assert "X" in transport.world.enabled and transport.world.stage["Y"] == 0.0
    assert controller_health(api, check_processes=False).ok


def test_controller_health_script_homes_after_confirmation(capsys):
    import importlib.util
    from pathlib import Path

    script = Path(__file__).parents[2] / "mains" / "controller_health.py"
    spec = importlib.util.spec_from_file_location("controller_health", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    questions = []

    assert module.main(["--dry-run", "--home"], confirm=lambda q: questions.append(q) or True) == 0
    out = capsys.readouterr().out
    assert "home: HOME X" in out and "Controller health: ok" in out and "+80 000" in questions[0]
    assert module.main(["--dry-run", "--home"], confirm=lambda q: False) == 1
    assert "Homing not confirmed." in capsys.readouterr().out
