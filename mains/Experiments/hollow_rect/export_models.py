##########################################################################
# Copyright (c) 2026 Hannes Robben                                       #
# <hannes.robben@phoenixd.uni-hannover.de>                               #
# This program is free software under the terms of the MIT license.      #
##########################################################################
"""3D models of the three HollowRect variants (reference, gap, side opening) for CAD viewers such as Fusion 360.

The model is built from the same layer plan the printer gets (``HollowRectangle.layer_plan()`` of the chain
``chain_hollow_rect.py``): every layer is a slab of one slice height, ``[z, z + slice]``, and covers the area its
programs write, measured at the line centres (the voxel width is not added). Floor and ceiling cover the whole
square, a channel layer the U-shaped walls; an opening layer leaves out the side opening, and omitted layers
(gap) are missing.

Units: **1 file unit = 1 µm**. Import into Fusion 360 with the unit "mm" (a 60 µm part is then 60 mm wide, i.e.
1000 : 1), or with "m" scaled by 1e-6 for true size. z = 0 is the substrate surface; the floor starts 1 µm inside
the substrate. The STL is a closed (watertight) mesh; in Fusion 360: Insert → Insert Mesh, then
Mesh → Modify → Convert Mesh (Prismatic) to get a solid body.

Run with ``mains/`` as the working directory::

    cd mains
    python -m Experiments.hollow_rect.export_models                # writes models/hollow_rect_<kind>.stl
    python -m Experiments.hollow_rect.export_models --out <folder>
"""
from __future__ import annotations

import argparse
import struct
from pathlib import Path
from typing import Optional

import numpy as np

from Experiments.hollow_rect import chain_hollow_rect as chain
from nanofactorysystem.aerobasic.programs.drawings.hollow_structure import HollowRectangle
from nanofactorysystem.structure_factories import BuildContext

OUT = Path(__file__).resolve().parent / "models"
# Only the geometry is used; the acceleration just has to allow the floor and ceiling lines.
CONTEXT = BuildContext(objective="Zeiss 63x", setup="IFOV_off", accel_a_um=2e6, power_min_mw=0.0,
                       power_max_mw=20.0)


def structure(kind: str) -> HollowRectangle:
    """ The structure of one variant, built by the chain's own factory. """

    return chain.structures(kind)[0].factory.build(CONTEXT)


def occupancy(rect: HollowRectangle) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """ Cell grid of the solid: grid lines in x, y, z (µm, relative to the centre in x / y) and filled cells.

    Returns
    -------
    xs, ys, zs : ndarray
        Grid lines; cell ``(i, j, k)`` spans ``[xs[i], xs[i+1]] × [ys[j], ys[j+1]] × [zs[k], zs[k+1]]``.
    filled : ndarray of bool, shape (len(xs) - 1, len(ys) - 1, len(zs) - 1)
    """

    half_x, half_y, wall = rect.x_dim / 2, rect.y_dim / 2, rect.wall_thickness
    dead_end = half_x - wall                                  # inner face of the dead end
    opening = float(getattr(rect, "side_opening_width", 0.0) or 0.0)
    xs = np.unique([-half_x, dead_end - opening, dead_end, half_x])
    ys = np.unique([-half_y, -half_y + wall, half_y - wall, half_y])
    slice_um = rect.slice_size
    layers = rect.layer_plan()
    z0 = layers[0].z
    index = [round((layer.z - z0) / slice_um) for layer in layers]  # layer k: z0 + k · slice
    zs = z0 + np.arange(max(index) + 2) * slice_um
    centres_x, centres_y = (xs[:-1] + xs[1:]) / 2, (ys[:-1] + ys[1:]) / 2
    cx, cy = np.meshgrid(centres_x, centres_y, indexing="ij")
    cavity = (cx < dead_end) & (np.abs(cy) < half_y - wall)
    side_opening = (cx > dead_end - opening) & (cx < dead_end) & (cy > half_y - wall)
    filled = np.zeros((len(xs) - 1, len(ys) - 1, len(zs) - 1), dtype=bool)
    for k, layer in zip(index, layers):
        if layer.part == "channel":
            region = ~cavity & ~side_opening if layer.opening else ~cavity
        else:
            region = np.ones_like(cavity)
        filled[:, :, k] |= region
    return xs, ys, zs, filled


def triangles(xs: np.ndarray, ys: np.ndarray, zs: np.ndarray, filled: np.ndarray) -> np.ndarray:
    """ Outward-facing triangles of the boundary of the filled cells, shape ``(n, 3, 3)``. """

    grid = (xs, ys, zs)
    shape = filled.shape
    padded = np.pad(filled, 1)
    out = []
    for axis in range(3):
        for side in (-1, 1):
            shift = [0, 0, 0]
            shift[axis] = side
            neighbour = padded[tuple(slice(1 + s, 1 + s + n) for s, n in zip(shift, shape))]
            for i, j, k in np.argwhere(filled & ~neighbour):
                idx = [i, j, k]
                lo = [grid[a][idx[a]] for a in range(3)]
                hi = [grid[a][idx[a] + 1] for a in range(3)]
                plane = hi[axis] if side > 0 else lo[axis]
                u, v = [a for a in range(3) if a != axis]
                corners = []
                for cu, cv in ((lo[u], lo[v]), (hi[u], lo[v]), (hi[u], hi[v]), (lo[u], hi[v])):
                    p = [0.0, 0.0, 0.0]
                    p[axis], p[u], p[v] = plane, cu, cv
                    corners.append(p)
                # (u, v, axis) is right-handed for axis 0 and 2 (u<v cyclic); flip for axis 1 and for the low side
                flip = (side < 0) != (axis == 1)
                a, b, c, d = corners
                out += [[a, c, b], [a, d, c]] if flip else [[a, b, c], [a, c, d]]
    return np.asarray(out, dtype=float)


def volume_um3(xs: np.ndarray, ys: np.ndarray, zs: np.ndarray, filled: np.ndarray) -> float:
    """ Volume of the filled cells in µm³. """

    cell = np.einsum("i,j,k->ijk", np.diff(xs), np.diff(ys), np.diff(zs))
    return float(cell[filled].sum())


def write_stl(path: Path, tris: np.ndarray, name: str) -> Path:
    """ Write a binary STL (normals computed from the winding). """

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    normals = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    normals /= np.linalg.norm(normals, axis=1, keepdims=True)
    header = f"{name}; 1 unit = 1 um; z = 0 substrate surface".encode("ascii")[:80].ljust(80, b" ")
    with path.open("wb") as f:
        f.write(header)
        f.write(struct.pack("<I", len(tris)))
        for n, t in zip(normals, tris):
            f.write(struct.pack("<12fH", *n, *t.ravel(), 0))
    return path


def export(out: Path = OUT, kinds: Optional[list[str]] = None) -> list[Path]:
    """ Write ``hollow_rect_<kind>.stl`` for every variant.

    Returns
    -------
    list of Path
    """

    files = []
    for kind in kinds or chain.KINDS:
        grid = occupancy(structure(kind))
        files.append(write_stl(Path(out) / f"hollow_rect_{kind}.stl", triangles(*grid), f"HollowRect {kind}"))
        print(f"{files[-1]}: volume {volume_um3(*grid):.1f} um^3")
    return files


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, default=OUT)
    export(parser.parse_args().out)
