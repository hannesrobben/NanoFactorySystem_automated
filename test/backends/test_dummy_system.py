"""Tests for System on the dummy backend and for the backend switch."""
import socket

import pytest

import nanofactorysystem.devices.camera as camera_module
import nanofactorysystem.devices.dhm as dhm_module
from nanofactorysystem import System
from nanofactorysystem.backends import DummyBackend, RealBackend, protocols, resolve_backend
from nanofactorysystem.backends.dummy import DummyCameraDriver, DummyDhmClient, FakeA3200Transport



def sys_args():
    """ Runtime arguments for System on the dummy backend. """

    return {"controller": {"zMax": 25000.0}}

STARTUP_COMMANDS = [
    "ACKNOWLEDGEALL",
    "~VERSION",
    "AXISSTATUS(X, DATAITEM_PositionFeedback)",
    "AXISSTATUS(Y, DATAITEM_PositionFeedback)",
    "AXISSTATUS(Z, DATAITEM_PositionFeedback)",
    "PROGRAM 1 STOP",
    # PROGRAM 1 LOAD "<program_dir>/__zline__.pgm" is checked separately
    "ABSOLUTE",
    "LINEAR A0.000000 B0.000000 F0.100000",
    "AXISSTATUS(X, DATAITEM_PositionFeedback)",
    "AXISSTATUS(Y, DATAITEM_PositionFeedback)",
    "AXISSTATUS(Z, DATAITEM_PositionFeedback)",
]


def _without_load(commands):
    return [c for c in commands if not c.startswith("PROGRAM 1 LOAD")]


def test_resolve_backend():
    assert isinstance(resolve_backend(None), RealBackend)
    assert isinstance(resolve_backend("real"), RealBackend)
    assert isinstance(resolve_backend("dummy"), DummyBackend)
    backend = DummyBackend()
    assert resolve_backend(backend) is backend
    with pytest.raises(ValueError, match="Unknown backend"):
        resolve_backend("simulated")


def test_system_startup_on_dummy_backend(test_config, dummy_backend, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    with System("Test", "Zeiss 20x", backend=dummy_backend, **sys_args()) as system:
        assert system.backend is dummy_backend
        commands = dummy_backend.calllog.commands()
        assert _without_load(commands) == STARTUP_COMMANDS
        load = [c for c in commands if c.startswith("PROGRAM 1 LOAD")]
        assert load == [f'PROGRAM 1 LOAD "{dummy_backend.workdir / "__zline__.pgm"}"']
        assert system.dhm.device.Config == 178

    # Nothing is written to the working directory; logs and programs go to the backend workdir
    assert [p.name for p in tmp_path.iterdir()] == ["dummy"]
    assert (dummy_backend.workdir / "A3200.log").is_file()
    assert dummy_backend.transport.unhandled == []


def test_system_roles(test_config, dummy_backend):
    with System("Test", "Zeiss 20x", backend=dummy_backend, **sys_args()) as system:
        assert isinstance(system.controller, protocols.LegacyMotionController)
        assert isinstance(system.a3200_new, protocols.TaskController)
        assert isinstance(system.controller.attenuator, protocols.AttenuatorRole)
        assert isinstance(system.camera, protocols.CameraRole)
        assert isinstance(system.dhm, protocols.DhmRole)
        assert isinstance(system.dhm_measurement, protocols.DhmMeasurement)


def test_close_finishes_when_the_home_move_fails(test_config, dummy_backend, caplog):
    # Lab 2026-11-28 (T169): an axis fault disabled X; the home move in close() raised "The axis is not
    # enabled", hid the PrintStoppedError and skipped saving the log and closing the camera
    system = System("Test", "Zeiss 20x", backend=dummy_backend, **sys_args())
    dummy_backend.transport.fail_next(r"^LINEAR", error="The axis is not enabled.", count=10)

    system.close()

    assert not system.opened
    assert (dummy_backend.workdir / "A3200.log").is_file()
    assert "Home move failed while closing" in caplog.text


def test_system_motion_zline_and_laser_state(test_config, dummy_backend):
    world = dummy_backend.world
    with System("Test", "Zeiss 20x", backend=dummy_backend, **sys_args()) as system:
        system.moveabs(x=100.0, y=50.0, z=20010.0)
        assert system.position("XYZ") == pytest.approx([100.0, 50.0, 20010.0])

        system.zline(1.0, 100.0, 10.0, 20.0)

    assert len(world.exposures) == 1
    exposure = world.exposures[0]
    assert exposure.start == pytest.approx((0.1, 0.05, 20.0))
    assert exposure.end == pytest.approx((0.1, 0.05, 20.02))
    assert exposure.power == pytest.approx(1.0, rel=1e-3)
    assert world.laser_on is False
    assert world.tasks[1].state == 7  # program_complete


def test_system_without_dhm(test_config, dummy_backend):
    with System("Test", "Zeiss 20x", backend=dummy_backend, dhm={"usage": False}, **sys_args()) as system:
        assert system.dhm is None
    assert not dummy_backend.calllog.filter(device="dhm")


def test_same_seed_gives_identical_runs(test_config, tmp_path):
    def run(seed, name):
        backend = DummyBackend(seed=seed, workdir=tmp_path / name)
        with System("Test", "Zeiss 20x", backend=backend, **sys_args()) as system:
            system.moveabs(z=20010.0)
            system.zline(1.0, 100.0, 10.0, 20.0)
            image = system.camera.getimage()
        records = [(r.device, r.call.replace(str(backend.workdir), "<workdir>"), r.args, r.result, r.t)
                   for r in backend.calllog]
        return records, image

    records_a, image_a = run(5, "a")
    records_b, image_b = run(5, "b")
    _, image_c = run(6, "c")

    assert records_a == records_b
    assert (image_a == image_b).all()
    assert not (image_a == image_c).all()


def test_real_backend_constructs_the_same_objects(test_config, tmp_path, monkeypatch):
    """ With the default backend, System opens the hardware exactly as before.

    The hardware constructors are patched to return simulated devices; the
    recorded construction arguments and commands must match the dummy backend.
    """

    monkeypatch.chdir(tmp_path)
    backend = DummyBackend(seed=0, workdir=tmp_path / "dummy")
    world = backend.world
    calls = {}

    def fake_socket(*args):
        calls["socket"] = args
        return FakeA3200Transport(world)

    def fake_camera_device(product, device_id):
        calls["camera"] = (product, device_id)
        return DummyCameraDriver(world)

    def fake_dhm_client(host, port, timeout):
        calls["dhm"] = (host, port, timeout)
        return DummyDhmClient(world, config_id=178)

    monkeypatch.setattr(socket, "socket", fake_socket)
    monkeypatch.setattr(camera_module, "CameraDevice", fake_camera_device)
    monkeypatch.setattr(dhm_module, "DhmClient", fake_dhm_client)
    calibration = backend.attenuator_args()

    with System("Test", "Zeiss 20x", attenuator=calibration, **sys_args()) as system:
        assert isinstance(system.backend, RealBackend)

    assert calls == {
        "socket": (socket.AF_INET, socket.SOCK_STREAM),
        "camera": (None, None),
        "dhm": ("192.168.22.2", 27182, 10.0),  # connect timeout added in T13
    }
    commands = world.calllog.commands()
    assert _without_load(commands)[:len(STARTUP_COMMANDS)] == STARTUP_COMMANDS
    assert f'PROGRAM 1 LOAD "{tmp_path / "__zline__.pgm"}"' in commands  # current working directory, as before
    assert (tmp_path / "A3200.log").is_file()


def test_zline_after_a_program_on_its_task_loads_the_zline_program_again(test_config, dummy_backend, tmp_path):
    # T135: layer programs run on task 1, where init_zline() loaded the z-line program
    from nanofactorysystem.aerobasic.programs import AeroBasicProgram

    world = dummy_backend.world
    with System("Test", "Zeiss 20x", backend=dummy_backend, **sys_args()) as system:
        system.moveabs(x=100.0, y=50.0, z=20010.0)
        system.zline(1.0, 100.0, 10.0, 20.0)
        program = AeroBasicProgram()
        program.send("DWELL 0.01")
        task = system.controller.run_program_as_task(program, task_id=1)
        task.wait_to_finish(update_interval=0.01)
        task.finish()                                   # removes the program, as after a printed layer

        system.zline(1.0, 100.0, 10.0, 20.0)

    zline_runs = [r for r in world.calllog.filter(device="program") if r.call.endswith("__zline__.pgm")]
    assert len(zline_runs) == 2 and len(world.exposures) == 2
