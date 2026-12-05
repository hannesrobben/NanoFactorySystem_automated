""" Tiles of stitched IFOV_off structures (T203, design STITCHING_IFOV_OFF.md §3–§5, decisions S1, S2, S4).

- :func:`fields_of_view` / :func:`max_tile_um`: the objective and DHM fields of view are configuration
  parameters (``objective:<name>`` keys ``fovUm``, ``dhmFovUm``, ``stitchTileDhmUm``); S2: with the DHM a tile
  is at most ``stitchTileDhmUm`` (63x: 70 µm; else 0.82 × DHM FOV, ``unverified`` until the DHM FOV is
  measured), without the DHM at most 0.95 of the objective FOV.
- :func:`snake_layer_first`: S1, all tiles of a layer before the next layer, row by row with alternating
  direction, and the tile order reversed every other layer so that a layer starts where the last one ended.
- :class:`GalvoStageCoordinateSystem`: S4 option A, the program generator writes ``g = M⁻¹ (s − t)`` so that
  the spot lands at the target position ``s`` relative to the tile centre.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Iterable, Iterator, Optional

import numpy as np

from ..devices.coordinate_system import CoordinateSystem

__all__ = ["DEFAULT_FIELDS", "FieldsOfView", "fields_of_view", "max_tile_um", "check_tile_pitch",
           "snake_layer_first", "GalvoStageCoordinateSystem", "SETTLE_DWELL_S"]

log = logging.getLogger(__name__)

#: S7: settle dwell after a tile move (checked in T204).
SETTLE_DWELL_S = 0.2

#: Built-in fields of view in µm (decision S2, 2026-12-05); the configuration may override every value.
#: ``dhm_verified`` is False where the DHM FOV is an estimate.
DEFAULT_FIELDS = {
    "Zeiss 63x": {"fovUm": 150.0, "dhmFovUm": 85.0, "stitchTileDhmUm": 70.0, "dhmFovVerified": True},
    "Zeiss 20x": {"fovUm": 500.0, "dhmFovUm": 270.0, "dhmFovVerified": False},
}
DHM_TILE_FRACTION = 0.82
NO_DHM_TILE_FRACTION = 0.95


@dataclass(frozen=True)
class FieldsOfView:
    """ Fields of view of one objective in µm. """

    objective: str
    fov_um: float
    dhm_fov_um: Optional[float]
    stitch_tile_dhm_um: Optional[float]
    dhm_verified: bool


def fields_of_view(objective: str) -> FieldsOfView:
    """ Objective and DHM field of view from ``objective:<name>`` of the configuration, else the defaults.

    Raises
    ------
    ValueError
        If neither the configuration nor the defaults know the objective FOV.
    """

    from ..config import sysConfig

    values = dict(DEFAULT_FIELDS.get(objective, {}))
    values.update({k: v for k, v in sysConfig.section(f"objective:{objective}").items()
                   if k in ("fovUm", "dhmFovUm", "stitchTileDhmUm", "dhmFovVerified")})
    if "fovUm" not in values:
        raise ValueError(f"no field of view for objective {objective!r}: set 'fovUm' (and 'dhmFovUm') in "
                         f"the section 'objective:{objective}' of nanofactory.json")
    return FieldsOfView(objective, float(values["fovUm"]),
                        float(values["dhmFovUm"]) if values.get("dhmFovUm") is not None else None,
                        float(values["stitchTileDhmUm"]) if values.get("stitchTileDhmUm") is not None else None,
                        bool(values.get("dhmFovVerified", False)))


def max_tile_um(objective: str, *, dhm: bool) -> float:
    """ Largest tile pitch in µm for an objective (S2). """

    fields = fields_of_view(objective)
    if not dhm:
        return NO_DHM_TILE_FRACTION * fields.fov_um
    if fields.stitch_tile_dhm_um is not None:
        return fields.stitch_tile_dhm_um
    if fields.dhm_fov_um is None:
        raise ValueError(f"no DHM field of view for objective {objective!r}: set 'dhmFovUm' in the section "
                         f"'objective:{objective}' of nanofactory.json")
    if not fields.dhm_verified:
        log.warning(f"DHM field of view of {objective} ({fields.dhm_fov_um:g} µm) is unverified; the tile limit "
                    f"{DHM_TILE_FRACTION * fields.dhm_fov_um:g} µm is an estimate (S2)")
    return DHM_TILE_FRACTION * fields.dhm_fov_um


def check_tile_pitch(pitch_um: Iterable[float], objective: str, *, dhm: bool, name: str = "") -> None:
    """ Refuse a tile pitch above the S2 limit, naming the largest allowed usable fraction. """

    limit = max_tile_um(objective, dhm=dhm)
    pitch = [float(p) for p in pitch_um]
    if max(pitch) > limit + 1e-9:
        raise ValueError(f"{name}: tile pitch {max(pitch):g} µm exceeds {limit:g} µm for {objective} "
                         f"({'with' if dhm else 'without'} the DHM, decision S2); reduce fov_size × "
                         f"usable_fov_fraction to at most {limit:g} µm")


def snake_layer_first(tiles: list, n_layers_of) -> Iterator[tuple]:
    """ S1 order: ``(tile, layer_index)`` for all tiles of a layer, snake within the layer.

    Parameters
    ----------
    tiles : list
        Objects with ``tile_index = (i, j)`` (i left → right, j bottom → top, TileManager convention).
    n_layers_of : callable
        Number of layers of a tile.
    """

    rows: dict[int, list] = {}
    for tile in tiles:
        rows.setdefault(int(tile.tile_index[1]), []).append(tile)
    ordered = []
    for k, j in enumerate(sorted(rows)):
        row = sorted(rows[j], key=lambda t: t.tile_index[0])
        ordered.extend(row if k % 2 == 0 else row[::-1])
    max_layers = max((n_layers_of(t) for t in tiles), default=0)
    for layer in range(max_layers):
        for tile in (ordered if layer % 2 == 0 else ordered[::-1]):
            if layer < n_layers_of(tile):
                yield tile, layer


class GalvoStageCoordinateSystem(CoordinateSystem):
    """ Galvo coordinate system of a stitched structure with the calibrated transform (S4 option A).

    ``X`` / ``Y`` are target positions in µm relative to the tile centre (plus the offsets of the base
    class); they are written as galvo commands ``(A, B) = M⁻¹ ((x, y) − t)``. Because the transform mixes
    the axes, the last X / Y are kept and both A and B are written on every move.
    """

    def __init__(self, calibration=None, **kwargs):
        super().__init__(**kwargs)
        self.axis_mapping = {"X": "A", "Y": "B"}
        self.calibration = calibration
        if calibration is None:
            self._inverse = np.eye(2)
            self._offset = np.zeros(2)
        else:
            self._inverse = np.linalg.inv(np.asarray(calibration.matrix, float))
            self._offset = np.asarray(calibration.offset_um, float)
        self._last = np.zeros(2)

    def convert(self, coordinate):
        out = {}
        if "X" in coordinate or "Y" in coordinate:
            target = np.array([coordinate.get("X", self._last[0]), coordinate.get("Y", self._last[1])], float)
            self._last = target
            shifted = target + (self.offset_x, self.offset_y)
            galvo = self._inverse @ (shifted - self._offset)
            out["A"], out["B"] = float(galvo[0]), float(galvo[1])
        if "Z" in coordinate:
            x = coordinate.get("X", self._last[0]) + self.offset_x
            y = coordinate.get("Y", self._last[1]) + self.offset_y
            out["Z"] = coordinate["Z"] + self.z_function(x, y)
        return {k: v * self.unit.value for k, v in out.items()}

    def to_unit(self, unit):
        other = GalvoStageCoordinateSystem(self.calibration, offset_x=self.offset_x, offset_y=self.offset_y,
                                           z_function=self.z_function, drop_direction=self.drop_direction,
                                           unit=unit)
        return other
