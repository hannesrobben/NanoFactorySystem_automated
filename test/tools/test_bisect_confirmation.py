"""Tests of the interface confirmation of the fine locator (T205, safety).

The bisection of ``tools.bisect.Locator`` used to stop as soon as the range reached the
resolution, also when the last exposure was a miss. Since T205 the resolved range is exposed
once more and reported only after a hit. The tests drive the locator with a scripted hit /
miss sequence, the same way ``tools.layer.Layer.scan`` does, without hardware.
"""
import logging
import random

import pytest

from nanofactorysystem.parameter import Interface, Result
from nanofactorysystem.tools.bisect import Locator


def make_locator(interface=Interface.LOW, max_retries=3):
    return Locator(z=100.0, dz=20.0, zmin=0.0, zmax=200.0, interface=interface, beta=0.7,
                   jitter=0.0, resolution=0.5, max_retries=max_retries)


def drive(locator, results):
    """Run the locator like Layer.scan; ``results(i, z, dz)`` returns the focus result."""
    exposures = []
    for z, dz in locator:
        result = results(len(exposures), z, dz)
        exposures.append((z, dz, result, locator.confirming))
        locator.register(z, dz, result)
        assert len(exposures) < 500, "locator does not terminate"
    return exposures


def physical(interface_z, interface=Interface.LOW):
    """Focus result of an ideal resin layer: hit if the exposed line crosses the interface."""
    def results(i, z, dz):
        return Result.HIT if z - 0.5 * dz <= interface_z <= z + 0.5 * dz else Result.MISS
    return results


@pytest.mark.parametrize("interface", [Interface.LOW, Interface.HIGH])
def test_search_ends_on_a_confirming_hit(interface):
    random.seed(0)
    locator = make_locator(interface)
    exposures = drive(locator, physical(93.3))

    assert locator.finished and locator.confirmed
    z, dz, result, confirming = exposures[-1]
    assert confirming and result == Result.HIT
    assert (z, dz) == (locator.z, locator.dz)
    assert z - 0.5 * dz <= 93.3 <= z + 0.5 * dz
    res = locator.result()
    assert res["confirmed"] is True
    assert res["confirmExposure"] == len(exposures) - 1
    assert res["confirmRetries"] == 0


def test_stop_after_a_miss_requests_a_confirmation_exposure():
    """The resolving bisection step is a miss: the old locator reported this range directly."""
    random.seed(1)
    locator = make_locator()

    def results(i, z, dz):
        if locator.confirming:
            return Result.HIT
        return Result.MISS if locator.dz < 4 * locator.resolution else Result.HIT

    exposures = drive(locator, results)
    resolving = [e for e in exposures if not e[3]][-1]
    assert resolving[2] == Result.MISS
    assert [e[3] for e in exposures[-1:]] == [True]
    assert sum(1 for e in exposures if e[3]) == 1
    assert locator.finished and locator.result()["confirmExposure"] == len(exposures) - 1


def test_confirmation_exposure_is_not_jittered():
    random.seed(2)
    locator = Locator(100.0, 20.0, 0.0, 200.0, Interface.HIGH, 0.7, 0.9, 0.5)
    while not locator.confirming:
        z, dz = next(locator)
        locator.register(z, dz, Result.HIT)
    assert next(locator) == (locator.z, locator.dz)


def test_confirmation_miss_reopens_the_search():
    random.seed(3)
    locator = make_locator()
    state = {"failed": False}

    def results(i, z, dz):
        if locator.confirming and not state["failed"]:
            state["failed"] = True
            return Result.MISS
        return physical(93.3)(i, z, dz)

    exposures = drive(locator, results)
    confirmations = [e for e in exposures if e[3]]
    assert [e[2] for e in confirmations] == [Result.MISS, Result.HIT]
    first = exposures.index(confirmations[0])
    assert not exposures[first + 1][3], "a bisection step must follow the reopened range"
    assert locator.finished
    assert locator.result()["confirmRetries"] == 1


def test_ambiguous_confirmation_counts_as_failed():
    random.seed(4)
    locator = make_locator()
    state = {"n": 0}

    def results(i, z, dz):
        if locator.confirming and state["n"] == 0:
            state["n"] += 1
            return Result.AMBIGUOUS
        return physical(93.3)(i, z, dz)

    drive(locator, results)
    assert locator.finished
    assert locator.result()["confirmRetries"] == 1


@pytest.mark.parametrize("max_retries", [0, 3])
def test_retries_exhausted_stop_without_result(max_retries):
    random.seed(5)
    locator = make_locator(max_retries=max_retries)

    def results(i, z, dz):
        return Result.MISS if locator.confirming else Result.HIT

    exposures = drive(locator, results)
    assert sum(1 for e in exposures if e[3]) == max_retries + 1
    assert not locator.finished
    assert locator.failure is not None and "not confirmed" in locator.failure
    with pytest.raises(StopIteration):
        next(locator)


def test_layer_scan_raises_on_unconfirmed_interface():
    """Layer.scan turns an unconfirmed interface into LayerDetectionError (clear stop)."""
    from nanofactorysystem.tools.layer import Layer, LayerDetectionError

    class FakeFocus:
        exposure = {}
        result = {"focusOffset": (0.0, 0.0), "focusArea": 1.0, "circularity": 1.0}

        def run(self, *args):
            pass

        def container(self):
            return type("C", (), {"uuid": "u"})()

    locator = make_locator(max_retries=1)

    class FakeLayer(Layer):
        def __init__(self):
            self.steps, self.offsets = [], []
            self.focus = FakeFocus()
            self.log = logging.getLogger("test")

        def __getitem__(self, key):
            return {"laserPower": 0.7, "stageSpeed": 200.0, "duration": 0.2}[key]

        def focus_result(self):
            return Result.MISS if locator.confirming else Result.HIT

    class Spiral:
        def position(self, index):
            return 0.0, 0.0

    with pytest.raises(LayerDetectionError, match="not confirmed"):
        FakeLayer().scan(Spiral(), locator, "fine low")
