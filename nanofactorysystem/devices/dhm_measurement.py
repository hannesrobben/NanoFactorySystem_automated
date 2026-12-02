##########################################################################
# Measurement role of the DHM (T82).
##########################################################################
"""``LegacyDhmAdapter``: the ``DhmMeasurement`` role on top of ``devices.Dhm``.

The legacy path (``DhmServ`` protocol v6) measures synchronously: ``measure``
records the holograms at once and returns a finished handle; ``result`` returns
the ``HoloContainer``. The adapter only forwards to the existing calls, so the
command sequence on the DHM and the stored data stay unchanged.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Optional

from ..dhm.optimage import optImageMedian

__all__ = ["LegacyDhmAdapter", "LegacyDhmJob"]


@dataclass
class LegacyDhmJob:
    """ Finished measurement of the legacy path (``measure`` is synchronous). """

    capture: dict[str, Any]
    recipe: dict[str, Any]
    container: Any = field(repr=False)


class LegacyDhmAdapter:
    """ ``DhmMeasurement`` for the legacy DHM (``devices.Dhm``).

    Parameters
    ----------
    dhm : devices.Dhm
        Opened legacy DHM facade.
    logger : logging.Logger, optional
    """

    kind = "legacy"

    def __init__(self, dhm, logger: Optional[logging.Logger] = None):
        self.dhm = dhm
        self.log = logger or getattr(dhm, "log", None) or logging.getLogger(__name__)

    def configure(self, **settings: Any) -> dict[str, Any]:
        """ Apply settings; the legacy path knows ``opl_motor_um`` (OPL motor position).

        The Koala configuration is loaded when ``devices.Dhm`` opens; other
        keys are ignored.
        """
        applied = {}
        if settings.get("opl_motor_um") is not None:
            self.dhm.device.MotorPos = settings["opl_motor_um"]
            applied["opl_motor_um"] = settings["opl_motor_um"]
        return applied

    def calibrate(self, kind: str, **params: Any) -> dict[str, Any]:
        """ Run a calibration with the legacy algorithms.

        ``kind = "exposure"`` (``vmedian``, default 127): ``optImageMedian``;
        ``kind = "opl_scan"`` (optional start ``m0``): ``Dhm.motorscan``, result
        ``opl_motor_um`` (best position) and ``motor_pos_um`` (read back).
        """
        if kind == "exposure":
            image, count = optImageMedian(dhm=self.dhm, vmedian=params.get("vmedian", 127), logger=self.log)
            return {"kind": kind, "image_count": count}
        if kind == "opl_scan":
            m0 = self.dhm.motorscan(params.get("m0"))
            return {"kind": kind, "opl_motor_um": m0, "motor_pos_um": self.dhm.device.MotorPos}
        raise ValueError(f"legacy DHM: unknown calibration kind {kind!r} (exposure, opl_scan)")

    def acquire_background(self, n_frames: Optional[int] = None, **params: Any) -> dict[str, Any]:
        """ Not available in the legacy path: the reconstruction runs offline. """
        raise NotImplementedError("the legacy DHM path records no background (service mode only)")

    def measure(self, capture: dict[str, Any], recipe: dict[str, Any]) -> LegacyDhmJob:
        """ Record ``recipe["n_frames"]`` holograms at ``capture["position"]``.

        ``recipe["optimize_exposure"]`` (default False) switches the exposure
        optimisation of ``Dhm.container`` on.
        """
        container = self.dhm.container(
            opt=bool(recipe.get("optimize_exposure", False)),
            loc=capture.get("position"),
            image_count=recipe.get("n_frames", 0),
        )
        return LegacyDhmJob(dict(capture), dict(recipe), container)

    def result(self, handle: LegacyDhmJob) -> Any:
        """ The ``HoloContainer`` of a measurement. """
        return handle.container

    def parameters(self) -> dict[str, Any]:
        """ Parameters of the legacy DHM (for ``data/dhm.json``). """
        return self.dhm.parameters()

    def close(self) -> None:
        """ Close the legacy DHM connection. """
        self.dhm.close()
