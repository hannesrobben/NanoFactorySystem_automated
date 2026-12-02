"""``LegacyDhmAdapter``: the DhmMeasurement role on the legacy DHM (T82)."""
import pytest

from nanofactorysystem.backends import protocols
from nanofactorysystem.backends.dummy import DummyDhmClient, SimulatedWorld
from nanofactorysystem.config import sysConfig
from nanofactorysystem.devices import Dhm
from nanofactorysystem.devices.dhm_measurement import LegacyDhmAdapter


@pytest.fixture
def adapter(test_config):
    world = SimulatedWorld(seed=0)
    objective = sysConfig.objective("Zeiss 63x")
    driver = DummyDhmClient(world, config_id=objective["dhmId"], width=64, height=64)
    adapter = LegacyDhmAdapter(Dhm("Test", objective, driver=driver, dhm={"oplStep": 100.0}))
    adapter.world = world
    return adapter


def test_adapter_has_the_role(adapter):
    assert isinstance(adapter, protocols.DhmMeasurement)


def test_calibrations_and_configure(adapter):
    exposure = adapter.calibrate("exposure", vmedian=127)
    assert exposure["kind"] == "exposure" and exposure["image_count"] >= 1
    scan = adapter.calibrate("opl_scan", m0=800.0)
    assert scan["opl_motor_um"] == pytest.approx(adapter.world.opl_optimum, abs=100.0)
    assert adapter.configure(opl_motor_um=scan["opl_motor_um"], unknown=1) == {
        "opl_motor_um": scan["opl_motor_um"]}
    assert adapter.dhm.device.MotorPos == pytest.approx(scan["opl_motor_um"])
    with pytest.raises(ValueError, match="unknown calibration"):
        adapter.calibrate("focus")


def test_measure_returns_the_container_of_dhm_container(adapter):
    job = adapter.measure({"position": {"X": 1.0, "Y": 2.0, "Z": 3.0}}, {"n_frames": 3, "ignored": True})
    container = adapter.result(job)
    assert container["meas/image.png"].shape == (64, 64)
    assert container["meas/image_1.png"].shape == (64, 64)
    assert container["meas/image_2.png"].shape == (64, 64)  # n_frames = 3 in total
    assert job.recipe["n_frames"] == 3


def test_background_is_service_only(adapter, caplog):
    assert adapter.mode == "legacy_raw"
    assert adapter.acquire_background(16) is None
    assert adapter.acquire_background(16) is None
    assert sum("records no background" in r.message for r in caplog.records) == 1  # warned once
    assert adapter.sync("uuid") == [] and adapter.acknowledge("job") is None
