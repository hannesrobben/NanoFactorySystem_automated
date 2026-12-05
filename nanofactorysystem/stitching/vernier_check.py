""" 2 × 2 vernier check of a fitted galvo ↔ stage transform (T213, design STITCHING_IFOV_OFF.md §5, S5).

The check prints four tiles like a stitched structure: the stage moves to every tile centre (``WAIT
MOVEDONE`` + settle dwell, S7) and the galvo writes lines with the calibrated transform (S4 option A,
``g = M⁻¹ (s − t)``). At the inner tile borders (x = 0 and y = 0 of the pattern) sit eight verniers, two
per border segment: one measures the offset along the border, one across it. A vernier is a main scale
(pitch ``p``) written by one tile and a vernier scale (pitch ``p · (1 − 1/N)``) written by the neighbour,
side by side; the zero line of both scales is longer. If the transform were exact both zero lines would
lie on one line.

Reading
-------
- Under the microscope: the index ``k`` where a main line and a vernier line coincide gives the offset
  ``δ = k · p / N`` (vernier tile relative to main tile along the measured axis; ``k > 0`` on the positive
  side of the axis). It is readable for ``|k| ≤ (n_lines − 1) / 2``.
- From a camera image (:func:`evaluate_vernier_image`): the image is resampled in stage µm along the scale,
  the line centres of both scales are fitted, and ``δ`` is the distance of the two fitted zero positions. The
  camera matrix comes from the in-situ camera fit of the calibration print
  (``GalvoStageCalibration.camera_um_per_px``), so no camera sign convention is assumed (T183 open).

Ideal value 0; the remaining offset is the stitching error at that border. Limits only warn (S6). New,
opt-in code: the print is checked in the lab with the maintainer (T204) before it is relied on.
"""

from __future__ import annotations

import logging
import math
from dataclasses import asdict, dataclass, field
from typing import Iterator, Optional

import numpy as np

from ..aerobasic.programs.drawings.base import DrawableAeroBasicProgram, DrawableObject
from ..devices.coordinate_system import CoordinateSystem, Point2D
from .galvo_calibration import DEFAULT_LIMITS, GalvoStageCalibration
from .tiling import SETTLE_DWELL_S

__all__ = ["Vernier", "VernierLayout", "vernier_layout", "vernier_check_program", "VernierCheckStructure",
           "VernierResult", "evaluate_vernier_image", "summarise", "TILE_ORDER"]

log = logging.getLogger(__name__)

#: Print order of the four tiles (snake, S1): (i, j) with i left → right, j bottom → top.
TILE_ORDER = ((0, 0), (1, 0), (1, 1), (0, 1))


@dataclass(frozen=True)
class Vernier:
    """ One vernier at an inner tile border (µm, relative to the pattern centre).

    ``axis_vec`` is the measured direction ``u``; the lines run along ``side_vec`` (``v``). The main
    scale lies at ``v > 0``, the vernier scale at ``v < 0``.
    """

    name: str
    axis: str                       # measured stage axis, "x" or "y"
    main_tile: tuple
    vernier_tile: tuple
    center_um: tuple
    axis_vec: tuple
    side_vec: tuple


@dataclass(frozen=True)
class VernierLayout:
    """ Tiles and verniers of the check with the scale geometry (all lengths in µm). """

    tile_um: float
    pitch_um: float
    divisions: int
    n_lines: int
    line_length_um: float
    gap_um: float
    zero_extension_um: float
    verniers: tuple

    @property
    def vernier_pitch_um(self) -> float:
        """ Pitch of the vernier scale, ``p · (1 − 1/N)``. """
        return self.pitch_um * (1.0 - 1.0 / self.divisions)

    @property
    def resolution_um(self) -> float:
        """ Offset per coincidence index, ``p / N``. """
        return self.pitch_um / self.divisions

    @property
    def indices(self) -> np.ndarray:
        half = (self.n_lines - 1) // 2
        return np.arange(-half, half + 1)

    def tile_center(self, tile) -> np.ndarray:
        """ Centre of tile ``(i, j)``: ``((i − ½) T, (j − ½) T)``. """
        return np.array([(tile[0] - 0.5) * self.tile_um, (tile[1] - 0.5) * self.tile_um])

    def scale_lines(self, vernier: Vernier, which: str) -> np.ndarray:
        """ Segments ``(n, 2, 2)`` (start, end; x, y) of the ``"main"`` or ``"vernier"`` scale. """
        u, v = np.asarray(vernier.axis_vec, float), np.asarray(vernier.side_vec, float)
        c = np.asarray(vernier.center_um, float)
        pitch = self.pitch_um if which == "main" else self.vernier_pitch_um
        sign = 1.0 if which == "main" else -1.0
        segments = []
        for k in self.indices:
            length = self.line_length_um + (self.zero_extension_um if k == 0 else 0.0)
            near, far = self.gap_um / 2.0, self.gap_um / 2.0 + length
            base = c + k * pitch * u
            segments.append([base + sign * near * v, base + sign * far * v])
        return np.asarray(segments)

    def lines_of_tile(self, tile) -> np.ndarray:
        """ Every segment written by tile ``(i, j)``, ``(n, 2, 2)``. """
        parts = [self.scale_lines(v, "main") for v in self.verniers if tuple(v.main_tile) == tuple(tile)]
        parts += [self.scale_lines(v, "vernier") for v in self.verniers if tuple(v.vernier_tile) == tuple(tile)]
        return np.concatenate(parts) if parts else np.zeros((0, 2, 2))


def vernier_layout(tile_um: float, *, pitch_um: float = 2.0, divisions: int = 10, n_lines: int = 11,
                   line_length_um: float = 4.0, gap_um: float = 1.0, zero_extension_um: float = 2.0,
                   position_fraction: float = 0.25) -> VernierLayout:
    """ The eight verniers of a 2 × 2 tiling with tile pitch ``tile_um``.

    Parameters
    ----------
    tile_um : float
        Tile pitch (the tile size of the stitched structures to check).
    pitch_um : float
        Main-scale pitch; the vernier scale has ``pitch_um · (1 − 1/divisions)``.
    divisions : int
        ``N``: resolution ``pitch_um / N`` per coincidence index.
    n_lines : int
        Lines per scale (odd).
    line_length_um, gap_um, zero_extension_um : float
        Line length, gap between the two scales, extra length of the zero lines.
    position_fraction : float
        Distance of the two verniers of a border segment from the segment centre, as a fraction of the tile.

    Raises
    ------
    ValueError
        For an even ``n_lines``, fewer than 2 divisions or scales that do not fit next to each other.
    """

    if n_lines % 2 == 0 or n_lines < 3:
        raise ValueError("n_lines must be odd and at least 3")
    if divisions < 2:
        raise ValueError("divisions must be at least 2")
    half_extent = (n_lines - 1) / 2 * pitch_um + pitch_um
    if half_extent > position_fraction * tile_um or gap_um / 2 + line_length_um + zero_extension_um > \
            position_fraction * tile_um:
        raise ValueError(f"the scales ({2 * half_extent:g} µm) do not fit at {position_fraction:g} of a "
                         f"{tile_um:g} µm tile; use fewer lines or a smaller pitch")
    d = position_fraction * tile_um
    verniers = []
    for j in (0, 1):  # vertical border x = 0 between (0, j) and (1, j)
        cy = (j - 0.5) * tile_um
        verniers.append(Vernier(f"x0_row{j}_along_y", "y", (0, j), (1, j), (0.0, cy - d), (0.0, 1.0), (-1.0, 0.0)))
        verniers.append(Vernier(f"x0_row{j}_across_x", "x", (0, j), (1, j), (0.0, cy + d), (1.0, 0.0), (0.0, 1.0)))
    for i in (0, 1):  # horizontal border y = 0 between (i, 0) and (i, 1)
        cx = (i - 0.5) * tile_um
        verniers.append(Vernier(f"y0_col{i}_along_x", "x", (i, 0), (i, 1), (cx - d, 0.0), (1.0, 0.0), (0.0, -1.0)))
        verniers.append(Vernier(f"y0_col{i}_across_y", "y", (i, 0), (i, 1), (cx + d, 0.0), (0.0, 1.0), (1.0, 0.0)))
    return VernierLayout(float(tile_um), float(pitch_um), int(divisions), int(n_lines), float(line_length_um),
                         float(gap_um), float(zero_extension_um), tuple(verniers))


def _galvo_inverse(calibration: Optional[GalvoStageCalibration]):
    if calibration is None:
        return lambda points: np.asarray(points, float)
    return calibration.inverse


def vernier_check_program(layout: VernierLayout, coordinate_system: CoordinateSystem,
                          calibration: Optional[GalvoStageCalibration], *, velocity_um_s: float = 100.0,
                          settle_s: float = SETTLE_DWELL_S) -> DrawableAeroBasicProgram:
    """ One layer program: for every tile the stage move, then the tile's scale lines with the galvo.

    Stage moves go through ``coordinate_system`` (local µm, pattern centre = origin, Z = 0 at the
    interface). Galvo commands are ``M⁻¹ (s − t)`` of the target ``s`` relative to the tile centre
    (identity without a calibration: the uncalibrated reference of T204), in the IFOV convention
    ``A = x``, ``B = y`` scaled to the controller unit. New, opt-in code: check it in the lab (T204).

    Parameters
    ----------
    layout : VernierLayout
    coordinate_system : CoordinateSystem
    calibration : GalvoStageCalibration or None
    velocity_um_s : float
        Galvo writing speed.
    settle_s : float
        Dwell after every tile move (S7).
    """

    from ..aerobasic import GalvoLaserOverrideMode, WaitMode
    from ..aerobasic.programs import AeroBasicProgram

    unit = coordinate_system.unit.value  # µm → controller unit; raw A / B moves are not converted
    inverse = _galvo_inverse(calibration)
    program = DrawableAeroBasicProgram(coordinate_system)
    source = "identity (uncalibrated)" if calibration is None else f"calibration of {calibration.date}"
    program.comment(f"galvo-stage vernier check (T213): 2 x 2 tiles of {layout.tile_um:g} um, {source}")
    AeroBasicProgram.RAPID(program, A=0.0, B=0.0)
    for tile in TILE_ORDER:
        centre = layout.tile_center(tile)
        program.comment(f"tile {tile}")
        program.LINEAR(X=float(centre[0]), Y=float(centre[1]), Z=0.0)
        program.WAIT(WaitMode.MOVE_DONE)
        program.DWELL(settle_s)
        for start, end in layout.lines_of_tile(tile):
            g0, g1 = inverse(np.array([start - centre, end - centre]))
            AeroBasicProgram.RAPID(program, A=float(g0[0]) * unit, B=float(g0[1]) * unit)
            program.GALVO_LASER_OVERRIDE(GalvoLaserOverrideMode.ON)
            AeroBasicProgram.LINEAR(program, A=float(g1[0]) * unit, B=float(g1[1]) * unit, F=velocity_um_s * unit)
            program.GALVO_LASER_OVERRIDE(GalvoLaserOverrideMode.OFF)
        AeroBasicProgram.RAPID(program, A=0.0, B=0.0)
    program.LINEAR(X=0.0, Y=0.0, Z=0.0)
    return program


class VernierCheckStructure(DrawableObject):
    """ The 2 × 2 vernier check as a printable structure (``StructureType.NORMAL``, axes ``"XYZ"``).

    Parameters
    ----------
    tile_um : float
        Tile pitch to check (e.g. 70 µm for 63x with the DHM).
    calibration : GalvoStageCalibration, optional
        Transform to check; None writes with the identity (the "before" print of T204).
    pitch_um, divisions, n_lines, line_length_um, gap_um, zero_extension_um : see :func:`vernier_layout`
    velocity_um_s : float
        Galvo writing speed.
    settle_s : float
        Dwell after every tile move.
    """

    def __init__(self, tile_um: float, calibration: Optional[GalvoStageCalibration] = None, *,
                 pitch_um: float = 2.0, divisions: int = 10, n_lines: int = 11, line_length_um: float = 4.0,
                 gap_um: float = 1.0, zero_extension_um: float = 2.0, velocity_um_s: float = 100.0,
                 settle_s: float = SETTLE_DWELL_S):
        super().__init__()
        self.tile_um = float(tile_um)
        self.calibration = calibration
        self.pitch_um = float(pitch_um)
        self.divisions = int(divisions)
        self.n_lines = int(n_lines)
        self.line_length_um = float(line_length_um)
        self.gap_um = float(gap_um)
        self.zero_extension_um = float(zero_extension_um)
        self.velocity_um_s = float(velocity_um_s)
        self.settle_s = float(settle_s)
        self.layout  # validate now, not at build time

    @property
    def layout(self) -> VernierLayout:
        return vernier_layout(self.tile_um, pitch_um=self.pitch_um, divisions=self.divisions, n_lines=self.n_lines,
                              line_length_um=self.line_length_um, gap_um=self.gap_um,
                              zero_extension_um=self.zero_extension_um)

    @property
    def center_point(self) -> Point2D:
        return Point2D(0.0, 0.0)

    def iterate_layers(self, coordinate_system: CoordinateSystem) -> Iterator[DrawableAeroBasicProgram]:
        yield vernier_check_program(self.layout, coordinate_system, self.calibration,
                                    velocity_um_s=self.velocity_um_s, settle_s=self.settle_s)


# ------------------------------------------------------------------------------------------ evaluation
@dataclass
class VernierResult:
    """ Measured offset of one vernier: vernier tile relative to main tile along ``axis`` (µm). """

    name: str
    axis: str
    main_tile: list
    vernier_tile: list
    offset_um: float
    coincidence_index: int
    readable: bool
    main_pitch_um: float
    vernier_pitch_um: float
    fit_rms_um: float
    n_main: int
    n_vernier: int
    notes: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def _peaks(profile: np.ndarray, step_um: float, pitch_um: float) -> np.ndarray:
    """ Sub-sample centres of the bright lines of a 1-D profile (positions in samples). """
    from scipy.signal import find_peaks

    data = profile - np.median(profile)
    if data.max() <= 0:
        return np.zeros(0)
    found, _ = find_peaks(data, height=0.35 * data.max(), distance=max(1, int(0.6 * pitch_um / step_um)))
    half = max(1, int(0.3 * pitch_um / step_um))
    centres = []
    for index in found:
        lo, hi = max(0, index - half), min(len(data), index + half + 1)
        window = np.clip(data[lo:hi] - 0.35 * data[index], 0, None)
        if window.sum() > 0:
            centres.append(lo + float((np.arange(hi - lo) * window).sum() / window.sum()))
    return np.asarray(centres)


def _fit_scale(positions_um: np.ndarray, zero_um: float, pitch_um: float) -> tuple[float, float, float, int]:
    """ Fit ``u_k = a + k · p`` with ``k`` from the zero line; returns ``(a, p, rms, n)``. """
    k = np.round((positions_um - zero_um) / pitch_um)
    if len(positions_um) < 3:
        raise ValueError(f"only {len(positions_um)} lines of a scale found")
    design = np.column_stack([np.ones_like(k), k])
    (a, p), *_ = np.linalg.lstsq(design, positions_um, rcond=None)
    residual = positions_um - (a + p * k)
    return float(a), float(p), float(np.sqrt(np.mean(residual ** 2))), int(len(k))


def evaluate_vernier_image(image: np.ndarray, vernier: Vernier, layout: VernierLayout, camera_um_per_px,
                           camera_offset_um=(0.0, 0.0), *, step_um: float = 0.05) -> VernierResult:
    """ Offset of one vernier from a camera image taken with the stage at the vernier centre (galvo 0).

    Parameters
    ----------
    image : ndarray
        Camera image (lines bright).
    vernier : Vernier
    layout : VernierLayout
    camera_um_per_px : array_like (2, 2)
        ``C`` of ``s = C · (column, row) + t``: stage µm relative to the stage position of the image. Use
        the in-situ fit of the calibration print (``GalvoStageCalibration.camera_um_per_px``).
    camera_offset_um : array_like (2,)
        ``t`` (``GalvoStageCalibration.camera_offset_um``).
    step_um : float
        Sampling step along the scale.

    Returns
    -------
    VernierResult

    Raises
    ------
    ValueError
        If a scale or a zero line is not found.
    """
    from scipy.ndimage import map_coordinates

    data = np.asarray(image, float)
    camera = np.asarray(camera_um_per_px, float)
    offset = np.asarray(camera_offset_um, float)
    u_vec, v_vec = np.asarray(vernier.axis_vec, float), np.asarray(vernier.side_vec, float)
    half = layout.indices.max() * layout.pitch_um + layout.pitch_um
    u = np.arange(-half, half + step_um / 2, step_um)
    near, length, extra = layout.gap_um / 2, layout.line_length_um, layout.zero_extension_um

    def profile(v_lo: float, v_hi: float) -> np.ndarray:
        v = np.linspace(v_lo, v_hi, 9)
        points = u[:, None, None] * u_vec + v[None, :, None] * v_vec  # (nu, nv, 2) stage µm from the centre
        pixels = np.linalg.solve(camera, (points.reshape(-1, 2) - offset).T)  # (2, n): column, row
        values = map_coordinates(data, [pixels[1], pixels[0]], order=1, mode="nearest")
        return values.reshape(len(u), len(v)).mean(axis=1)

    samples = np.arange(len(u))
    scales = {}
    for which, sign, pitch in (("main", 1.0, layout.pitch_um), ("vernier", -1.0, layout.vernier_pitch_um)):
        zone = sorted((sign * (near + length + 0.25 * extra), sign * (near + length + 0.75 * extra)))
        zero = np.interp(_peaks(profile(*zone), step_um, pitch), samples, u)
        if len(zero) == 0:
            raise ValueError(f"{vernier.name}: zero line of the {which} scale not found; check focus and exposure")
        zero_um = float(zero[np.argmin(np.abs(zero))])
        # Two half bands: a rotated print tilts the lines, so the zero position is extrapolated to the
        # border between the scales (v = 0), where both tiles meet.
        fits = []
        for lo, hi in ((0.1, 0.5), (0.5, 0.9)):
            band = sorted((sign * (near + lo * length), sign * (near + hi * length)))
            positions = np.interp(_peaks(profile(*band), step_um, pitch), samples, u)
            fits.append((sign * (near + (lo + hi) / 2 * length),) + _fit_scale(positions, zero_um, pitch))
        (v1, a1, p1, r1, n1), (v2, a2, p2, r2, n2) = fits
        scales[which] = (a1 - v1 * (a2 - a1) / (v2 - v1), (p1 + p2) / 2, math.hypot(r1, r2) / math.sqrt(2),
                         min(n1, n2))
    (a, p_main, rms_m, n_m), (b, p_vern, rms_v, n_v) = scales["main"], scales["vernier"]
    delta = b - a
    index = int(round(delta / layout.resolution_um))
    notes = []
    if abs(p_main - layout.pitch_um) > 0.02 * layout.pitch_um:
        notes.append(f"main pitch {p_main:.3f} µm differs from {layout.pitch_um:g} µm: check the camera matrix")
    return VernierResult(vernier.name, vernier.axis, list(vernier.main_tile), list(vernier.vernier_tile),
                         float(delta), index, abs(index) <= layout.indices.max(), p_main, p_vern,
                         float(math.hypot(rms_m, rms_v)), n_m, n_v, notes)


def summarise(results: list[VernierResult], limits: dict = DEFAULT_LIMITS) -> dict:
    """ Maximum and RMS offset over the verniers, with warnings above the residual limit (S6: warn only). """
    offsets = np.array([r.offset_um for r in results], float)
    summary = {"n": int(len(offsets)), "max_abs_um": float(np.abs(offsets).max()) if len(offsets) else None,
               "rms_um": float(np.sqrt(np.mean(offsets ** 2))) if len(offsets) else None, "warnings": []}
    if len(offsets) and summary["max_abs_um"] > limits["max_um"]:
        summary["warnings"].append(f"vernier check: largest border offset {summary['max_abs_um']:.3f} µm above "
                                   f"{limits['max_um']} µm; repeat the calibration (T213) before stitching")
    return summary
