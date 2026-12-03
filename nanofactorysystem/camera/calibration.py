##########################################################################
# Copyright (c) 2026 Hannes Robben                                       #
# This program is free software under the terms of the MIT license.      #
##########################################################################
"""Camera calibration with orientation, mirror and camera identity (T189, GUI-E11).

The camera image is not oriented like the stage axes; ``Transform.P2D`` (µm per pixel) already holds rotation and
mirror, but nothing recorded which camera it belongs to or how well it fits. This module **records, checks and
reports** a calibration; it does not change ``P2D`` or the way it is applied (axis rule of 2026-12-02).

Model (the one of ``tools.transform.Transform``): ``object = stage + P2D @ px + offset`` with ``px = (x, y)`` in
pixels relative to the image centre (x = column, y = row). A fixed feature seen at ``px_i`` with the stage at
``s_i`` gives ``s_i = c - P2D @ px_i`` with ``c = object - offset``, the stage position that brings the feature to
the image centre. :func:`fit_camera_calibration` fits ``P2D`` and ``c`` by linear least squares from at least three
positions; :func:`calibrate_camera` moves the stage, takes the images and locates the feature.

Decomposition (documented values, not used for computing): ``scale_x_um_per_px`` / ``scale_y_um_per_px`` are the
lengths of the columns of ``P2D`` (stage µm per image pixel along image x / y), ``rotation_deg`` is the direction of
the image x axis in the stage frame (``atan2(P2D[1, 0], P2D[0, 0])``), ``mirror`` is ``det(P2D) < 0`` and
``shear_deg`` the deviation of the angle between the image axes from 90°.
"""
from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional, Sequence

import numpy as np

__all__ = ["CameraCalibration", "CameraCalibrationError", "IDENTITY_KEYS", "calibrate_camera", "camera_identity",
           "check_identity", "feature_centroid", "fit_camera_calibration"]

SCHEMA = "nanofactory.camera_calibration/1"

#: Identity keys that must agree between a calibration and the camera it is used with.
IDENTITY_KEYS = ("family", "product", "serial", "pixel_format", "binning", "width", "height", "offset_x",
                 "offset_y")


class CameraCalibrationError(ValueError):
    """ A calibration does not fit (residual above the limit) or belongs to another camera / ROI. """


@dataclass
class CameraCalibration:
    """ A fitted camera calibration with its camera identity and quality.

    Attributes
    ----------
    p2d_um_per_px : list of list of float
        2×2 matrix, stage µm per image pixel (the ``P2D`` / ``cameraPitch`` form).
    feature_stage_um : list of float
        ``(x, y)``: stage position that brings the feature to the image centre.
    rms_um : float
        RMS of the stage residuals.
    residuals_um : list of float
        Residual length per position.
    n_positions : int
    identity : dict
        Camera identity (``IDENTITY_KEYS``; unknown values are None).
    scale_x_um_per_px, scale_y_um_per_px, rotation_deg, shear_deg : float
    mirror : bool
    created_utc : str
    """

    p2d_um_per_px: list
    feature_stage_um: list
    rms_um: float
    residuals_um: list
    n_positions: int
    identity: dict
    scale_x_um_per_px: float
    scale_y_um_per_px: float
    rotation_deg: float
    shear_deg: float
    mirror: bool
    created_utc: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
                             .replace("+00:00", "Z"))

    @property
    def p2d(self) -> np.ndarray:
        return np.array(self.p2d_um_per_px, dtype=float)

    def camera_pitch(self) -> list:
        """ The matrix as the ``cameraPitch`` entry of an objective in ``~/nanofactory.json``. """

        return [list(map(float, row)) for row in self.p2d_um_per_px]

    def to_dict(self) -> dict:
        return {"schema": SCHEMA, **asdict(self)}

    @classmethod
    def from_dict(cls, data: dict) -> "CameraCalibration":
        data = dict(data)
        schema = data.pop("schema", SCHEMA)
        if schema != SCHEMA:
            raise CameraCalibrationError(f"Unknown camera calibration schema {schema!r} (expected {SCHEMA}).")
        return cls(**data)

    def save(self, path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
        return path

    @classmethod
    def load(cls, path) -> "CameraCalibration":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    def report(self) -> str:
        """ One line for the log. """

        mirror = "mirrored" if self.mirror else "not mirrored"
        return (f"camera {self.identity.get('serial')}: {self.scale_x_um_per_px:.5f} / {self.scale_y_um_per_px:.5f} "
                f"um/px, rotation {self.rotation_deg:.3f} deg, shear {self.shear_deg:.3f} deg, {mirror}, "
                f"RMS {self.rms_um:.3f} um from {self.n_positions} positions")


def _decompose(p2d: np.ndarray) -> dict:
    cx, cy = p2d[:, 0], p2d[:, 1]
    sx, sy = float(np.hypot(*cx)), float(np.hypot(*cy))
    angle = math.degrees(math.acos(max(-1.0, min(1.0, float(cx @ cy) / (sx * sy)))))
    return {
        "scale_x_um_per_px": sx,
        "scale_y_um_per_px": sy,
        "rotation_deg": math.degrees(math.atan2(p2d[1, 0], p2d[0, 0])),
        "shear_deg": angle - 90.0,
        "mirror": bool(np.linalg.det(p2d) < 0),
    }


def fit_camera_calibration(stage_um, pixel_px, *, identity: Optional[dict] = None,
                           max_rms_um: Optional[float] = None) -> CameraCalibration:
    """ Fit ``P2D`` and the feature position from stage positions and image positions of one feature.

    Parameters
    ----------
    stage_um : array_like (n, 2)
        Stage ``(x, y)`` in µm of each image.
    pixel_px : array_like (n, 2)
        Feature position ``(x, y)`` in pixels relative to the image centre (x = column, y = row).
    identity : dict, optional
        Camera identity (:func:`camera_identity`).
    max_rms_um : float, optional
        Limit of the RMS residual; above it :class:`CameraCalibrationError` is raised. No default.

    Returns
    -------
    CameraCalibration

    Raises
    ------
    CameraCalibrationError
        Fewer than three positions, positions on a line, or an RMS above ``max_rms_um``; the message names
        the next action.
    """

    s = np.asarray(stage_um, dtype=float)
    p = np.asarray(pixel_px, dtype=float)
    if s.ndim != 2 or s.shape[1:] != (2,) or s.shape != p.shape:
        raise CameraCalibrationError(f"Stage and pixel positions must both have shape (n, 2); got {s.shape}, "
                                     f"{p.shape}.")
    n = len(s)
    if n < 3:
        raise CameraCalibrationError(f"{n} position(s) given; at least three are needed. Add stage positions "
                                     f"that keep the feature in the image.")
    if np.linalg.matrix_rank(np.column_stack([p, np.ones(n)])) < 3:
        raise CameraCalibrationError("The feature positions lie on a line; P2D is undetermined. Move the stage in "
                                     "both x and y.")
    # s = c - P p  ->  per point: [1 0 -px -py 0 0; 0 1 0 0 -px -py] @ [cx cy P00 P01 P10 P11]
    a = np.zeros((2 * n, 6))
    a[0::2, 0] = 1.0
    a[1::2, 1] = 1.0
    a[0::2, 2:4] = -p
    a[1::2, 4:6] = -p
    solution, *_ = np.linalg.lstsq(a, s.reshape(-1), rcond=None)
    c = solution[:2]
    p2d = solution[2:].reshape(2, 2)
    residual = s - (c - p @ p2d.T)
    residuals = np.hypot(residual[:, 0], residual[:, 1])
    rms = float(np.sqrt(np.mean(residuals ** 2)))
    calibration = CameraCalibration(
        p2d_um_per_px=p2d.tolist(),
        feature_stage_um=[float(c[0]), float(c[1])],
        rms_um=rms,
        residuals_um=[float(r) for r in residuals],
        n_positions=n,
        identity=dict(identity or {}),
        **_decompose(p2d),
    )
    if max_rms_um is not None and rms > max_rms_um:
        worst = int(np.argmax(residuals))
        raise CameraCalibrationError(
            f"Camera calibration RMS {rms:.3f} um exceeds the limit {max_rms_um} um (worst position {worst}: "
            f"{residuals[worst]:.3f} um). Check that the feature was found in every image (focus, contrast) and "
            f"repeat the calibration; the current P2D stays in use.")
    return calibration


def camera_identity(service_or_camera) -> dict:
    """ Identity of the camera and its image format (``IDENTITY_KEYS``).

    ``service_or_camera`` is a ``CameraService`` (reads go through its owner thread) or a ``Camera``.
    """

    camera = getattr(service_or_camera, "camera", service_or_camera)
    get = getattr(service_or_camera, "get", None) or (lambda key: camera.device[key])

    def read(key):
        try:
            return get(key)
        except (KeyError, AttributeError, RuntimeError):
            return None

    info = camera.info()
    binning_h, binning_v = read("BinningHorizontal"), read("BinningVertical")
    return {
        "family": info.get("family"),
        "product": info.get("product"),
        "serial": info.get("serial"),
        "pixel_format": read("PixelFormat"),
        "binning": None if binning_h is None and binning_v is None else [binning_h, binning_v],
        "width": read("Width"),
        "height": read("Height"),
        "offset_x": read("OffsetX"),
        "offset_y": read("OffsetY"),
    }


def check_identity(calibration: CameraCalibration, identity: dict) -> None:
    """ Raise :class:`CameraCalibrationError` if ``identity`` differs from the calibrated camera.

    Keys unknown on either side (None) are not compared.
    """

    differences = [f"{key}: calibrated {calibration.identity.get(key)!r}, now {identity.get(key)!r}"
                   for key in IDENTITY_KEYS
                   if calibration.identity.get(key) is not None and identity.get(key) is not None
                   and calibration.identity.get(key) != identity.get(key)]
    if differences:
        raise CameraCalibrationError("The camera calibration belongs to another camera or image format ("
                                     + "; ".join(differences) + "). Calibrate this camera / ROI again.")


def feature_centroid(image, *, threshold: Optional[float] = None) -> tuple[float, float]:
    """ Centroid ``(x, y)`` in pixels relative to the image centre of the bright feature (above ``threshold``).

    Default threshold: halfway between the median and the maximum. Raises :class:`CameraCalibrationError` if
    nothing stands out.
    """

    img = np.asarray(image, dtype=float)
    if img.ndim == 3:
        img = img.mean(axis=2)
    low, high = float(np.median(img)), float(img.max())
    if high - low <= 0:
        raise CameraCalibrationError("No feature in the image (flat image). Move a marker into the field of view.")
    level = (low + high) / 2 if threshold is None else float(threshold)
    weight = np.clip(img - level, 0, None)
    total = weight.sum()
    if total <= 0:
        raise CameraCalibrationError("No feature above the threshold. Check focus and exposure.")
    rows, cols = np.indices(img.shape)
    y = float((rows * weight).sum() / total) - (img.shape[0] - 1) / 2
    x = float((cols * weight).sum() / total) - (img.shape[1] - 1) / 2
    return x, y


def calibrate_camera(system, offsets_um: Sequence[Sequence[float]] = ((0, 0), (20, 0), (0, 20), (-20, 0), (0, -20)),
                     *, locate: Callable = feature_centroid, max_rms_um: Optional[float] = None,
                     previous: Optional[CameraCalibration] = None) -> CameraCalibration:
    """ Move the stage around the current position, take an image at each offset and fit the calibration.

    Parameters
    ----------
    system : System
        Opened system; a feature (e.g. a corner marker) must be in the image at every offset.
    offsets_um : sequence of (dx, dy)
        Stage offsets in µm from the current position (at least three, not on a line).
    locate : callable
        ``locate(image) -> (x, y)`` in pixels relative to the image centre; default :func:`feature_centroid`.
    max_rms_um : float, optional
        Residual limit (:func:`fit_camera_calibration`).
    previous : CameraCalibration, optional
        A stored calibration; its camera identity must match this camera.

    Returns
    -------
    CameraCalibration
        The stage returns to the start position. ``P2D`` of the system is not changed.
    """

    service = system.camera_service
    identity = camera_identity(service)
    if previous is not None:
        check_identity(previous, identity)
    start = system.current_pos()
    stages, pixels = [], []
    try:
        for dx, dy in offsets_um:
            system.moveabs(x=start["X"] + float(dx), y=start["Y"] + float(dy))
            position = system.current_pos()
            image = service.snapshot(requested_by="camera_calibration").image
            pixels.append(locate(image))
            stages.append((position["X"], position["Y"]))
    finally:
        system.moveabs(x=start["X"], y=start["Y"])
    calibration = fit_camera_calibration(stages, pixels, identity=identity, max_rms_um=max_rms_um)
    system.log.info("Camera calibration: " + calibration.report())
    return calibration
