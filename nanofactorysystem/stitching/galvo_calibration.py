""" Galvo ↔ stage calibration for stitched IFOV_off printing (T202, design STITCHING_IFOV_OFF.md §5, S5/S6).

Method (decision S5, 2026-12-05): a **differential point grid** in one camera field. Grid S is written with
the stage (galvo at A = B = 0), grid G with the galvo (stage still), both with the same nominal positions and a
small offset so they do not overlap. The stage grid calibrates the camera in the same image (its positions are
known from the stage), so the result does not depend on the camera orientation (still unchecked, F44 / A9.7).
A least-squares affine fit then maps commanded galvo coordinates ``g`` to stage positions ``s`` relative to the
field centre: ``s = M · g + t``, decomposed into rotation, scale per axis and shear, with residuals.

Storage: ``galvo_stage_<objective>.json`` next to the attenuator calibration (or the folder given in the
configuration), loaded as the IFOV_off stitching setting at every experiment start and restart (S6); residual
and age limits only **warn** (S6).

The print program of the pattern (:func:`calibration_pattern_program`) is new, opt-in code that changes no
existing program; it must pass the lab check (T204) with the maintainer before it is used for a real
calibration.
"""

from __future__ import annotations

import datetime as _dt
import json
import logging
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

import numpy as np

__all__ = ["GalvoStageCalibration", "CalibrationPattern", "calibration_pattern", "fit_affine",
           "decompose", "find_spots", "evaluate_image", "calibration_path", "load_current",
           "calibration_pattern_program", "DEFAULT_LIMITS"]

log = logging.getLogger(__name__)

#: Warning limits (S6: only warnings): RMS / max residual in µm (63x; scaled with the field for 20x) and age.
DEFAULT_LIMITS = {"rms_um": 0.2, "max_um": 0.5, "age_days": 30.0}


# ----------------------------------------------------------------------------------- pattern
@dataclass(frozen=True)
class CalibrationPattern:
    """Nominal positions (µm, relative to the field centre) of the two grids."""

    stage_um: np.ndarray       # (n, 2) positions written by the stage (x, y)
    galvo_um: np.ndarray       # (n, 2) commanded galvo positions (x, y)
    pitch_um: float
    offset_um: tuple[float, float]


def calibration_pattern(field_um: float, n: int = 5, *, usable: float = 0.8,
                        offset_fraction: tuple[float, float] = (0.5, 0.25)) -> CalibrationPattern:
    """An ``n × n`` grid over ``usable`` of the field; the galvo grid is shifted by ``offset_fraction``.

    The default shift (½ pitch in x, ¼ pitch in y) is asymmetric, so a mirrored or rotated
    correspondence between image and stage cannot match the galvo spots (T213): the evaluation does
    not need to know the sign convention of the camera matrix.
    """
    if n < 3:
        raise ValueError("a calibration grid needs at least 3 × 3 points")
    pitch = field_um * usable / (n - 1)
    axis = (np.arange(n) - (n - 1) / 2.0) * pitch
    xx, yy = np.meshgrid(axis, axis)
    grid = np.column_stack([xx.ravel(), yy.ravel()])
    offset = (offset_fraction[0] * pitch, offset_fraction[1] * pitch)
    return CalibrationPattern(grid.copy(), grid + np.asarray(offset), float(pitch), offset)


# ------------------------------------------------------------------------------------ fitting
def fit_affine(source: np.ndarray, target: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Least-squares ``target ≈ M · source + t``; returns ``(M (2, 2), t (2,), residual vectors (n, 2))``."""
    source = np.asarray(source, float)
    target = np.asarray(target, float)
    if source.shape != target.shape or source.shape[0] < 3:
        raise ValueError("need at least three point pairs of equal shape")
    design = np.column_stack([source, np.ones(len(source))])
    params, *_ = np.linalg.lstsq(design, target, rcond=None)
    matrix, offset = params[:2].T, params[2]
    residuals = target - (source @ matrix.T + offset)
    return matrix, offset, residuals


def decompose(matrix: np.ndarray) -> dict:
    """``M = R(θ) · [[sx, sx·h], [0, sy]]`` → rotation (deg), scales, shear (dimensionless), mirror."""
    m = np.asarray(matrix, float)
    theta = math.atan2(m[1, 0], m[0, 0])
    sx = math.hypot(m[0, 0], m[1, 0])
    rotation = np.array([[math.cos(theta), math.sin(theta)], [-math.sin(theta), math.cos(theta)]])
    upper = rotation @ m
    sy = upper[1, 1]
    return {"rotation_deg": math.degrees(theta), "scale_x": sx, "scale_y": abs(sy),
            "shear": upper[0, 1] / sx if sx else 0.0, "mirror": bool(np.linalg.det(m) < 0)}


# ------------------------------------------------------------------------------- image analysis
def find_spots(image: np.ndarray, *, threshold: Optional[float] = None, min_area_px: int = 3) -> np.ndarray:
    """Centroids ``(column, row)`` of bright spots (threshold: mean + 4 σ of the image by default)."""
    from scipy import ndimage

    data = np.asarray(image, float)
    if threshold is None:
        threshold = float(data.mean() + 4 * data.std())
    labels, count = ndimage.label(data > threshold)
    if count == 0:
        return np.zeros((0, 2))
    index = np.arange(1, count + 1)
    areas = ndimage.sum(np.ones_like(data), labels, index)
    centroids = np.array(ndimage.center_of_mass(data - threshold, labels, index))  # (row, col)
    keep = areas >= min_area_px
    return centroids[keep][:, ::-1]


def _match(predicted: np.ndarray, found: np.ndarray, tolerance: float) -> np.ndarray:
    """For each predicted point the nearest found point (NaN if farther than ``tolerance``)."""
    out = np.full(predicted.shape, np.nan)
    for i, point in enumerate(predicted):
        if len(found) == 0:
            break
        distance = np.hypot(*(found - point).T)
        j = int(np.argmin(distance))
        if distance[j] <= tolerance:
            out[i] = found[j]
    return out


def evaluate_image(image: np.ndarray, pattern: CalibrationPattern, p2d_um_per_px: np.ndarray, *,
                   objective: str, source_images: tuple = ()) -> "GalvoStageCalibration":
    """Fit the galvo → stage transform from one camera image of the printed pattern.

    ``p2d_um_per_px`` (T189 / ``Transform.P2D``) is only used to find the spots (predicted pixel
    positions, columns / rows relative to the image centre). Its sign convention is not assumed: the
    four sign variants ``P2D · diag(±1, ±1)`` are tried and the one matching the most stage and galvo
    spots is used (the asymmetric galvo offset of :func:`calibration_pattern` makes it unique). The
    transform itself comes from the stage grid in the same image (camera calibrated in situ).
    """
    shape = np.asarray(image).shape
    centre = np.array([shape[1] / 2.0, shape[0] / 2.0])
    found = find_spots(image)
    best = None
    for sx in (1.0, -1.0):
        for sy in (1.0, -1.0):
            p2d = np.asarray(p2d_um_per_px, float) @ np.diag([sx, sy])
            tolerance = 0.3 * pattern.pitch_um / float(np.sqrt(abs(np.linalg.det(p2d))))
            predict = lambda points, m=p2d: np.linalg.solve(m, np.asarray(points).T).T + centre  # noqa: E731
            stage_px = _match(predict(pattern.stage_um), found, tolerance)
            galvo_px = _match(predict(pattern.galvo_um), found, tolerance)
            score = int((~np.isnan(stage_px).any(axis=1)).sum() + (~np.isnan(galvo_px).any(axis=1)).sum())
            if best is None or score > best[0]:
                best = (score, stage_px, galvo_px)
    _, stage_px, galvo_px = best
    ok = ~np.isnan(stage_px).any(axis=1)
    if ok.sum() < 3:
        raise ValueError(f"only {int(ok.sum())} stage-grid spots found; check focus, power and exposure")
    camera, camera_offset, _ = fit_affine(stage_px[ok], pattern.stage_um[ok])  # pixel → stage µm in situ
    ok_g = ~np.isnan(galvo_px).any(axis=1)
    if ok_g.sum() < 3:
        raise ValueError(f"only {int(ok_g.sum())} galvo-grid spots found; check the galvo pattern")
    galvo_stage = galvo_px[ok_g] @ camera.T + camera_offset
    matrix, offset, residuals = fit_affine(pattern.galvo_um[ok_g], galvo_stage)
    lengths = np.hypot(*residuals.T)
    parts = decompose(matrix)
    return GalvoStageCalibration(
        objective=objective, matrix=matrix.tolist(), offset_um=offset.tolist(),
        rotation_deg=parts["rotation_deg"], scale_x=parts["scale_x"], scale_y=parts["scale_y"],
        shear=parts["shear"], mirror=parts["mirror"], rms_residual_um=float(np.sqrt(np.mean(lengths ** 2))),
        max_residual_um=float(lengths.max()), n_points=int(ok_g.sum()), source_images=list(source_images),
        method="differential point grid, affine least squares (T202, S5)",
        camera_um_per_px=camera.tolist(), camera_offset_um=camera_offset.tolist(), camera_image_shape=list(shape[:2]))


# ------------------------------------------------------------------------------------- record
@dataclass
class GalvoStageCalibration:
    """The fitted transform ``s = M · g + t`` of one objective with its quality."""

    objective: str
    matrix: list
    offset_um: list
    rotation_deg: float
    scale_x: float
    scale_y: float
    shear: float
    mirror: bool
    rms_residual_um: float
    max_residual_um: float
    n_points: int
    source_images: list = field(default_factory=list)
    method: str = ""
    date: str = field(default_factory=lambda: _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"))
    software_version: str = ""
    #: Camera fitted in situ by the stage grid (T213): ``s = C · (column, row) + t``, stage µm relative to the
    #: stage position of the image; None in files written before the vernier check.
    camera_um_per_px: Optional[list] = None
    camera_offset_um: Optional[list] = None
    camera_image_shape: Optional[list] = None

    def to_json(self) -> dict:
        """The record as plain data (structure JSON, ``encode_json_value``)."""
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict) -> "GalvoStageCalibration":
        """Inverse of :meth:`to_json`."""
        return cls(**data)

    def apply(self, galvo_um: np.ndarray) -> np.ndarray:
        """Stage positions of commanded galvo positions."""
        return np.asarray(galvo_um, float) @ np.asarray(self.matrix).T + np.asarray(self.offset_um)

    def inverse(self, stage_um: np.ndarray) -> np.ndarray:
        """Galvo commands that put the spot at the stage positions (option A of S4)."""
        return np.linalg.solve(np.asarray(self.matrix), (np.asarray(stage_um, float)
                                                         - np.asarray(self.offset_um)).T).T

    def warnings(self, limits: dict = DEFAULT_LIMITS, *, now: Optional[_dt.datetime] = None) -> list[str]:
        """S6: residual and age only warn."""
        out = []
        if self.rms_residual_um > limits["rms_um"] or self.max_residual_um > limits["max_um"]:
            out.append(f"galvo calibration of {self.objective}: residual RMS {self.rms_residual_um:.3f} µm / max "
                       f"{self.max_residual_um:.3f} µm above {limits['rms_um']} / {limits['max_um']} µm")
        now = now or _dt.datetime.now(_dt.timezone.utc)
        age = (now - _dt.datetime.fromisoformat(self.date)).total_seconds() / 86400.0
        if age > limits["age_days"]:
            out.append(f"galvo calibration of {self.objective} is {age:.0f} days old (limit {limits['age_days']:.0f})")
        return out

    def save(self, path: str | Path) -> Path:
        """Write JSON atomically."""
        import os
        import tempfile

        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(asdict(self), handle, indent=2)
        os.replace(tmp, path)
        return path

    @classmethod
    def load(cls, path: str | Path) -> "GalvoStageCalibration":
        """Read a calibration file."""
        return cls(**json.loads(Path(path).read_text(encoding="utf-8")))


def calibration_path(objective: str, *, folder: Optional[str | Path] = None) -> Path:
    """``galvo_stage_<objective>.json`` in ``folder``, else next to the attenuator calibration file (S5)."""
    if folder is None:
        from ..config import sysConfig

        attenuator, system = sysConfig.section("attenuator"), sysConfig.section("system")
        folder = system.get("galvoCalibrationFolder") or (
            Path(attenuator["calibrationFile"]).parent if attenuator.get("calibrationFile") else Path.home())
    name = objective.lower().replace(" ", "_")
    return Path(folder) / f"galvo_stage_{name}.json"


def load_current(objective: str, *, folder: Optional[str | Path] = None,
                 logger: Optional[logging.Logger] = None) -> GalvoStageCalibration:
    """Load the current calibration of an objective (at every start / restart, S6) and log its warnings."""
    calibration = GalvoStageCalibration.load(calibration_path(objective, folder=folder))
    for message in calibration.warnings():
        (logger or log).warning(message)
    return calibration


def calibration_pattern_program(pattern: CalibrationPattern, coordinate_system, *, dwell_s: float = 0.1):
    """One layer program that writes the pattern as dots (stage grid first, then galvo grid).

    Stage dots: galvo at A = B = 0, stage ``LINEAR`` to the point, laser gate on for ``dwell_s``.
    Galvo dots: stage back at the field centre, galvo ``RAPID`` to the commanded position, gate on.
    The galvo values use the same convention as the IFOV programs (``A = x``, ``B = y`` in µm,
    scaled to the controller unit like ``IFOV_AeroBasicProgram._apply_ifov_conversion``; no offset).
    Whether a galvo command of 1 mm moves the spot by 1 mm in the sample (the IFOV scaling of the
    objective) is exactly what the calibration measures. New, opt-in code: check it in the lab (T204) before use.

    Parameters
    ----------
    pattern : CalibrationPattern
        Nominal positions from :func:`calibration_pattern`.
    coordinate_system : CoordinateSystem
        Maps the local µm coordinates (field centre = origin) to the stage.
    dwell_s : float
        Exposure time of each dot in seconds.

    Returns
    -------
    DrawableAeroBasicProgram
    """
    from ..aerobasic import GalvoLaserOverrideMode
    from ..aerobasic.programs.drawings.base import DrawableAeroBasicProgram

    program = DrawableAeroBasicProgram(coordinate_system)
    program.comment("galvo-stage calibration pattern (T202): stage grid, then galvo grid")
    program.RAPID(A=0.0, B=0.0)  # galvo to its centre
    for x, y in pattern.stage_um:
        program.LINEAR(X=float(x), Y=float(y), Z=0.0)
        program.GALVO_LASER_OVERRIDE(GalvoLaserOverrideMode.ON)
        program.DWELL(dwell_s)
        program.GALVO_LASER_OVERRIDE(GalvoLaserOverrideMode.OFF)
    program.LINEAR(X=0.0, Y=0.0, Z=0.0)
    unit = coordinate_system.unit.value  # µm → controller unit; RAPID does not convert A / B itself
    for x, y in pattern.galvo_um:
        program.RAPID(A=float(x) * unit, B=float(y) * unit)
        program.GALVO_LASER_OVERRIDE(GalvoLaserOverrideMode.ON)
        program.DWELL(dwell_s)
        program.GALVO_LASER_OVERRIDE(GalvoLaserOverrideMode.OFF)
    program.RAPID(A=0.0, B=0.0)  # galvo to its centre
    return program
