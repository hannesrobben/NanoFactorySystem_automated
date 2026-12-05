""" The galvo ↔ stage calibration pattern as a printable structure (T213).

``GalvoCalibrationStructure`` is a ``DrawableObject`` with one layer: the differential point grid of
:func:`~nanofactorysystem.stitching.galvo_calibration.calibration_pattern` (stage dots, then galvo dots).
It is added like any other structure (``StructureType.NORMAL``, axes ``"XYZ"``, setup IFOV_off), so it
is built, stored, printed and restarted by the normal experiment path; afterwards
:meth:`nanofactorysystem.experiment.Experiment.evaluate_galvo_calibration` takes the camera image and
writes the calibration file. New, opt-in code: check it in the lab (T204) before a real calibration.
"""

from __future__ import annotations

from typing import Iterator

from ..aerobasic.programs.drawings.base import DrawableAeroBasicProgram, DrawableObject
from ..devices.coordinate_system import CoordinateSystem, Point2D
from .galvo_calibration import CalibrationPattern, calibration_pattern, calibration_pattern_program

__all__ = ["GalvoCalibrationStructure"]


class GalvoCalibrationStructure(DrawableObject):
    """ Differential point grid for the galvo ↔ stage calibration.

    Parameters
    ----------
    field_um : float
        Field the grid spans (``usable`` of it), e.g. the tile size of the stitched structures.
    n : int
        Points per axis (``n × n`` per grid).
    dwell_s : float
        Exposure time of every dot in seconds.
    usable : float
        Fraction of ``field_um`` covered by the grid.
    center : Point2D
        Offset of the pattern centre from the grid cell (µm).
    """

    def __init__(self, field_um: float, n: int = 5, dwell_s: float = 0.1, usable: float = 0.8,
                 center: Point2D = Point2D(0.0, 0.0)):
        super().__init__()
        self.field_um = float(field_um)
        self.n = int(n)
        self.dwell_s = float(dwell_s)
        self.usable = float(usable)
        self.center = center

    @property
    def center_point(self) -> Point2D:
        return self.center

    @property
    def pattern(self) -> CalibrationPattern:
        """ The nominal stage and galvo positions. """

        return calibration_pattern(self.field_um, self.n, usable=self.usable)

    def iterate_layers(self, coordinate_system: CoordinateSystem) -> Iterator[DrawableAeroBasicProgram]:
        yield calibration_pattern_program(self.pattern, coordinate_system, dwell_s=self.dwell_s)
