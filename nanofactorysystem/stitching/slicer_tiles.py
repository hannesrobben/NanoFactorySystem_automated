""" Stitched IFOV_off printing of slicer structures (T214, design STITCHING_IFOV_OFF.md §6, S2, S3, S8).

Maintainer decision of 2026-12-06: whatever the input (PNG height map, STL or another mesh format), a grid is
laid over the sliced structure whose cell is the field the objective prints, with or without the DHM (S2:
:func:`~nanofactorysystem.stitching.tiling.max_tile_um`). Every layer is cut at the grid lines (hard cut, S3)
and printed tile after tile, all tiles of a layer before the next layer (S1 snake order).

Every (layer, tile) piece is its own layer program that starts with the tile move (stage, ``WAIT MOVEDONE``,
settle dwell) in its header, exactly like the stitched height-function structures. A single file per layer with
stage moves in its body would break the program splitter (> 80 000 lines, T125) and the layer continuation after
an error (T170 / T178): both repeat only the header, so a part would continue at the wrong tile. The print order
is the same: the tiles of a layer one after another.

Clipping (S3): each path element of a layer is intersected with the half-open tile cells; a piece lying exactly
on an inner grid line belongs to the lower tile only, so nothing is written twice and the total path length is
kept. Every piece keeps its power and speed. The galvo writes the pieces relative to the tile centre through the
coordinate system of the experiment (calibrated transform, S4 option A).
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, Optional, Tuple

import numpy as np

from ..aerobasic.programs.drawings.base import DrawableAeroBasicProgram, DrawableObject
from ..devices.coordinate_system import CoordinateSystem, Point3D

__all__ = ["SlicerTile", "tile_grid", "clip_paths", "StitchedSlicerStructure"]

log = logging.getLogger(__name__)

_EPS = 1e-9


@dataclass(frozen=True)
class SlicerTile:
    """ One grid cell: ``tile_index = (i, j)`` (i left → right, j bottom → top) and its centre / bounds in µm. """

    tile_index: Tuple[int, int]
    tile_center: Tuple[float, float]
    bounds: Tuple[float, float, float, float]  # x0, y0, x1, y1


def tile_grid(bounds_xy, tile_um: float) -> tuple[list[SlicerTile], tuple[int, int]]:
    """ Smallest grid of ``tile_um`` cells centred on the footprint ``(x0, y0, x1, y1)``.

    Returns
    -------
    tuple of (list of SlicerTile, (nx, ny))
    """

    x0, y0, x1, y1 = (float(v) for v in bounds_xy)
    if tile_um <= 0:
        raise ValueError("tile size must be positive")
    nx = max(1, math.ceil((x1 - x0) / tile_um - 1e-9))
    ny = max(1, math.ceil((y1 - y0) / tile_um - 1e-9))
    left = (x0 + x1) / 2 - nx * tile_um / 2
    bottom = (y0 + y1) / 2 - ny * tile_um / 2
    tiles = []
    for j in range(ny):
        for i in range(nx):
            bx0, by0 = left + i * tile_um, bottom + j * tile_um
            tiles.append(SlicerTile((i, j), (bx0 + tile_um / 2, by0 + tile_um / 2),
                                    (bx0, by0, bx0 + tile_um, by0 + tile_um)))
    return tiles, (nx, ny)


@dataclass
class _Piece:
    points: np.ndarray            # (k, 2) µm, structure frame
    power_mw: Optional[float]
    speed_um_s: Optional[float]


def clip_paths(elements, tiles: list[SlicerTile], shape: tuple[int, int]) -> Dict[Tuple[int, int], list]:
    """ Cut the path elements of one layer at the tile borders (hard cut, S3).

    Parameters
    ----------
    elements : iterable of PathElement
        Elements of one layer (structure frame, µm).
    tiles : list of SlicerTile
    shape : (nx, ny)
        Grid size; a piece on an inner upper border is given to the neighbour only.

    Returns
    -------
    dict
        ``{tile_index: [_Piece, ...]}`` in element order.
    """

    from shapely import box, get_parts
    from shapely.geometry import LineString

    nx, ny = shape
    out: Dict[Tuple[int, int], list] = {t.tile_index: [] for t in tiles}
    cells = [(t, box(*t.bounds)) for t in tiles]
    for element in elements:
        xy = np.asarray(element.points, float)[:, :2]
        if element.closed:
            xy = np.vstack([xy, xy[:1]])
        line = LineString(xy)
        lo = xy.min(axis=0)
        hi = xy.max(axis=0)
        for tile, cell in cells:
            bx0, by0, bx1, by1 = tile.bounds
            if hi[0] < bx0 - _EPS or lo[0] > bx1 + _EPS or hi[1] < by0 - _EPS or lo[1] > by1 + _EPS:
                continue
            for part in get_parts(line.intersection(cell)):
                if part.geom_type != "LineString" or part.length <= _EPS:
                    continue
                coords = np.asarray(part.coords)[:, :2]
                i, j = tile.tile_index
                on_right = i < nx - 1 and np.all(np.abs(coords[:, 0] - bx1) <= _EPS)
                on_top = j < ny - 1 and np.all(np.abs(coords[:, 1] - by1) <= _EPS)
                if on_right or on_top:
                    continue  # lies on the border: the neighbour's lower border keeps it
                out[tile.tile_index].append(_Piece(coords, element.power_mw, element.speed_um_s))
    return out


@dataclass
class _TileLayer:
    tile: SlicerTile
    layer_index: int
    z_um: float
    pieces: list = field(default_factory=list)


class StitchedSlicerStructure(DrawableObject):
    """ A slicer structure (``Model3D_Slicer``: PNG height map, STL, …) printed in FOV tiles (T214).

    Use with ``StructureType.STITCHING``, setup ``IFOV_off`` and axes ``"ABZ"``. The tile size is the S2 limit
    of the objective (with or without the DHM, set by the experiment through :meth:`resolve_tile_size`) unless
    ``tile_um`` is given (it must not exceed the limit).

    Parameters
    ----------
    slicer : Model3D_Slicer
        The structure to slice (its slicing parameters, velocity and power are used).
    tile_um : float, optional
        Tile pitch; None takes the S2 limit at build time.
    """

    def __init__(self, slicer, tile_um: Optional[float] = None):
        super().__init__()
        self.slicer = slicer
        self.tile_um = None if tile_um is None else float(tile_um)
        self._mapping: Optional[dict] = None

    # ---------------------------------------------------------------- experiment interface
    @property
    def center_point(self) -> Point3D:
        return self.slicer.center_point

    @property
    def fov_size(self) -> tuple:
        """ ``(tile, tile)``: the experiment checks ``fov_size × usable_fov_fraction`` against S2. """
        if self.tile_um is None:
            raise ValueError("the tile size is not resolved yet (resolve_tile_size)")
        return (self.tile_um, self.tile_um)

    usable_fov_fraction = 1.0

    def resolve_tile_size(self, objective: str, *, dhm: bool) -> float:
        """ Take the S2 limit of ``objective`` as tile size if none was given; returns the tile size. """
        from .tiling import max_tile_um

        if self.tile_um is None:
            self.tile_um = float(max_tile_um(objective, dhm=dhm))
        return self.tile_um

    def tile_layers(self) -> tuple[list[SlicerTile], tuple[int, int], list[_TileLayer]]:
        """ Grid and the non-empty (layer, tile) pieces of the sliced job. """
        if self.tile_um is None:
            raise ValueError("the tile size is not resolved yet (resolve_tile_size)")
        job = self.slicer.toolpath_job
        layers = [g for g in job.groups if g.z_um is not None]
        skipped = len(job.groups) - len(layers)
        if skipped:
            log.warning(f"StitchedSlicerStructure: {skipped} shell group(s) without a layer z are not printed")
        points = [e.points[:, :2] for g in layers for e in g.elements]
        if not points:
            return [], (0, 0), []
        stacked = np.vstack(points)
        tiles, shape = tile_grid((*stacked.min(axis=0), *stacked.max(axis=0)), self.tile_um)
        pieces = []
        for k, group in enumerate(layers):
            clipped = clip_paths(group.elements, tiles, shape)
            for tile in tiles:
                if clipped[tile.tile_index]:
                    pieces.append(_TileLayer(tile, k, float(group.z_um), clipped[tile.tile_index]))
        return tiles, shape, pieces

    @staticmethod
    def _order(tiles: list[SlicerTile], pieces: list[_TileLayer], strategy: str) -> list[_TileLayer]:
        rows: dict[int, list] = {}
        for tile in tiles:
            rows.setdefault(tile.tile_index[1], []).append(tile)
        snake = []
        for n, j in enumerate(sorted(rows)):
            row = sorted(rows[j], key=lambda t: t.tile_index[0])
            snake.extend(row if n % 2 == 0 else row[::-1])
        rank = {t.tile_index: r for r, t in enumerate(snake)}
        if strategy == "TILE_FIRST":
            return sorted(pieces, key=lambda p: (rank[p.tile.tile_index], p.layer_index))
        if strategy == "LAYER_FIRST":
            return sorted(pieces, key=lambda p: (p.layer_index, rank[p.tile.tile_index]))
        if strategy == "LAYER_FIRST_SNAKE":
            return sorted(pieces, key=lambda p: (p.layer_index, rank[p.tile.tile_index] if p.layer_index % 2 == 0
                                                 else -rank[p.tile.tile_index]))
        raise ValueError(f"unknown tile order {strategy!r}")

    def iterate_layers(self, coordinate_system: CoordinateSystem,
                       strategy: str = "LAYER_FIRST_SNAKE") -> Iterator[DrawableAeroBasicProgram]:
        """ One program per non-empty (layer, tile) in ``strategy`` order (galvo relative to the tile centre).

        Raises
        ------
        ValueError
            If an element overrides the power while the structure has no power to return to.
        """
        from ..aerobasic import GalvoLaserOverrideMode
        from ..devices.power_calibration import resolve_power_calibration

        tiles, _, pieces = self.tile_layers()
        base_power = self.slicer.power
        velocity = self.slicer._velocity_um_s(self.slicer.velocity)
        cx, cy, cz = self.center_point.X, self.center_point.Y, self.center_point.Z
        self._mapping = {}
        for layer_id, entry in enumerate(self._order(tiles, pieces, strategy)):
            tx, ty = entry.tile.tile_center
            self._mapping[layer_id] = {"tile_index": entry.tile.tile_index, "tile_center": (tx, ty),
                                       "layer_idx_in_tile": entry.layer_index}
            z = cz + entry.z_um
            program = DrawableAeroBasicProgram(coordinate_system)
            program.comment(f"\n; Tile {entry.tile.tile_index}, Layer {entry.layer_index}, Z={entry.z_um:.3f}, "
                            f"{strategy}, slicer, X offset {tx:g}, y offset {ty:g}, ")
            program.LINEAR(Z=z)
            power = base_power
            for piece in entry.pieces:
                wanted = piece.power_mw if piece.power_mw is not None else base_power
                if wanted != power:
                    if wanted is None:
                        raise ValueError("an element overrides the laser power but the slicer structure has no "
                                         "power of its own to return to; pass power= to Model3D_Slicer")
                    program.POWER(float(resolve_power_calibration(None).ptoa(wanted)))
                    power = wanted
                speed = piece.speed_um_s or velocity
                local = piece.points - (tx, ty) + (cx, cy)
                # travel names Z as well, so the splitter can cut here (it needs every axis of the body)
                program.LINEAR(X=float(local[0, 0]), Y=float(local[0, 1]), Z=z, F=speed)
                program.GALVO_LASER_OVERRIDE(GalvoLaserOverrideMode.ON)
                for x, y in local[1:]:
                    program.LINEAR(X=float(x), Y=float(y), F=speed)
                program.GALVO_LASER_OVERRIDE(GalvoLaserOverrideMode.OFF)
            if power != base_power and base_power is not None:
                program.POWER(float(resolve_power_calibration(None).ptoa(base_power)))
            yield program

    def get_tile_center_for_layer(self, layer_id: int) -> Tuple[float, float]:
        """ Tile centre (µm, relative to the structure centre) of program layer ``layer_id``. """
        if self._mapping is None:
            raise RuntimeError("iterate_layers() must be called first")
        return self._mapping[layer_id]["tile_center"]

    def get_tile_info_for_layer(self, layer_id: int) -> Dict:
        """ ``tile_index``, ``tile_center`` and ``layer_idx_in_tile`` (the z layer) of program layer ``layer_id``. """
        if self._mapping is None:
            raise RuntimeError("iterate_layers() must be called first")
        return self._mapping.get(layer_id)

    def to_json(self) -> dict[str, Any]:
        """ Provenance: the slicer record plus the tile size (the programs are stored with the experiment). """
        return {"type": type(self).__name__, "tile_um": self.tile_um, "slicer": self.slicer.to_json()}
