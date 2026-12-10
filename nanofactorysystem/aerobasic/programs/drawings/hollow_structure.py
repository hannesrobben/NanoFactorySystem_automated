"""Hollow rectangle: floor, a U-shaped channel and a ceiling, printed layer by layer (T226).

The structure is a closed block of ``width`` × ``length`` with a channel inside. The channel is open at the −x end
and closed at the +x end (dead end); it is ``min_opening`` wide (in y) and runs from the −x edge to
``width/2 − wall`` with ``wall = (length − min_opening) / 2``. Side view (x → right, z ↑)::

    z ↑  ┌──────────────────────────────┐  ceiling  (top_height)
         │                              │
         ┊ ← open end      channel   ┃█ │  channel  (hollow_height): U-shaped walls
         │                           dead end
         └──────────────────────────────┘  floor    (base_height), starts at center.Z

Every layer is computed from one plan (:func:`hollow_rect_layer_plan`) with explicit z values
``center.Z + k · slice_size``; no part overlaps another and every layer is its own program. Two optional defects
serve as test structures for the detection: ``omit_layers_below_top`` leaves out the channel layers directly below
the ceiling (a gap), ``side_opening_width`` / ``side_opening_layers`` cut an opening into the +y side wall at the
dead end of the channel, from the channel floor upwards.

Corrected on 2026-12-09 (T226). The version of 2026-04-14 ended the channel walls ``center.Z`` too low (≈ 1 µm
between walls and ceiling stayed unexposed), yielded one growing program for all channel layers (layer file k
repeated the layers 0 … k) and printed the first channel layer twice.
"""

from __future__ import annotations

import warnings
from dataclasses import dataclass
from collections.abc import Iterator
from typing import Any

import numpy as np

from nanofactorysystem.aerobasic.programs.drawings import DrawableAeroBasicProgram, DrawableObject
from nanofactorysystem.aerobasic.programs.drawings.lines import HatchingDirection, PolyLines, XLines, YLines
from nanofactorysystem.devices.coordinate_system import CoordinateSystem, Point2D, Point3D

__all__ = ["HollowLayer", "hollow_rect_layer_plan", "HollowRectangle"]

#: Smallest channel height; thinner channels do not develop (maintainer note of 2026-04-14).
MIN_HOLLOW_HEIGHT_UM = 2.0

_TOLERANCE_UM = 1e-6


@dataclass(frozen=True)
class HollowLayer:
    """One layer of a hollow rectangle.

    Attributes
    ----------
    z : float
        Height of the layer in µm, in the frame of the structure (``center.Z`` is the first floor layer).
    part : str
        ``"floor"``, ``"channel"`` or ``"ceiling"``.
    index : int
        Index of the layer within its part, counted from the bottom.
    opening : bool
        True for a channel layer with the side opening.
    """

    z: float
    part: str
    index: int
    opening: bool = False


def _layer_count(height: float, slice_size: float, name: str) -> int:
    """Number of layers of ``height`` with ``slice_size``; the height must be a whole number of slices."""
    if height < 0:
        raise ValueError(f"{name} must not be negative (got {height} µm).")
    n = round(height / slice_size)
    if abs(n * slice_size - height) > 1e-3:
        raise ValueError(f"{name} = {height} µm is not a whole number of slices of {slice_size} µm "
                         f"({height / slice_size:.3f}); choose a multiple of the slice size.")
    return n


def hollow_rect_layer_plan(z0: float, base_height: float, hollow_height: float, top_height: float,
                           slice_size: float, *, omit_layers_below_top: int = 0,
                           side_opening_layers: int = 0) -> list[HollowLayer]:
    """Layers of a hollow rectangle from the bottom to the top.

    Parameters
    ----------
    z0 : float
        z of the first floor layer in µm.
    base_height, hollow_height, top_height : float
        Heights of floor, channel and ceiling in µm; each a whole number of slices (``round(h / slice_size)``
        layers, the first at the bottom of the part).
    slice_size : float
        Distance between two layers in µm.
    omit_layers_below_top : int
        Channel layers directly below the ceiling that are left out (their z stays reserved).
    side_opening_layers : int
        Channel layers from the channel floor upwards that carry the side opening.

    Returns
    -------
    list of HollowLayer
        Layer k has ``z = z0 + k · slice_size``; omitted layers are missing from the list.

    Raises
    ------
    ValueError
        If a height is not a whole number of slices, the slice size is not positive, or the omitted and opening
        layers do not fit into the channel.
    """
    if slice_size <= 0:
        raise ValueError(f"slice_size must be positive (got {slice_size} µm).")
    n_floor = _layer_count(base_height, slice_size, "base_height")
    n_channel = _layer_count(hollow_height, slice_size, "hollow_height")
    n_ceiling = _layer_count(top_height, slice_size, "top_height")
    if n_channel == 0:
        raise ValueError("hollow_height must hold at least one layer.")
    if not 0 <= omit_layers_below_top < n_channel:
        raise ValueError(f"omit_layers_below_top must be in [0, {n_channel - 1}] (got {omit_layers_below_top}).")
    if not 0 <= side_opening_layers <= n_channel - omit_layers_below_top:
        raise ValueError(f"side_opening_layers must be in [0, {n_channel - omit_layers_below_top}] "
                         f"(got {side_opening_layers}).")

    layers: list[HollowLayer] = []
    k = 0
    for part, count in (("floor", n_floor), ("channel", n_channel), ("ceiling", n_ceiling)):
        for i in range(count):
            z = round(z0 + k * slice_size, 9)
            k += 1
            if part == "channel" and i >= n_channel - omit_layers_below_top:
                continue
            layers.append(HollowLayer(z, part, i, opening=part == "channel" and i < side_opening_layers))
    return layers


class HollowRectangle(DrawableObject):
    """Block with a U-shaped channel inside (see the module docstring).

    Parameters
    ----------
    center : Point3D
        x / y of the centre; ``center.Z`` is the z of the first floor layer (e.g. −1 for a floor that starts
        1 µm inside the substrate).
    base_height, hollow_height, top_height : float
        Heights of floor, channel and ceiling in µm (whole numbers of ``slice_size``). A channel lower than
        2 µm is raised to 2 µm with a warning (development).
    width, length : float
        Size in x and y in µm.
    min_opening : float
        Width of the channel in y in µm (line centres; the real opening is smaller by one voxel width). At least
        2 µm.
    hatch_size, slice_size : float
        Line and layer distance in µm.
    velocity, acceleration : float
        Writing speed in µm/s and acceleration in µm/s² (``acceleration`` sets the run-up of the floor and ceiling
        lines).
    power : float, optional
        Not used for printing: the power comes from ``StructureSpec.power_mw``. Kept for older scripts.
    hatching_direction : HatchingDirection
        Line direction of the first floor layer.
    alternate_hatching_direction : bool
        Turn the line direction by 90° from one floor / ceiling layer to the next.
    omit_layers_below_top : int
        Channel layers directly below the ceiling that are not printed (gap test structure).
    side_opening_width : float
        Width in x (µm) of an opening through the +y side wall that ends at the dead end of the channel.
    side_opening_layers : int
        Channel layers from the channel floor upwards that carry the opening.
    """

    default_acceleration: float = 20_000
    default_power: float = 0.7
    # Constructor parameter stored under another attribute name (for to_json(), T77)
    _json_attributes = {"alternate_hatching_direction": "alternating_hatch"}

    def __init__(self,
                 center: Point3D,
                 base_height: float,
                 hollow_height: float,
                 top_height: float,
                 width: float,
                 length: float,
                 min_opening: float = 5,
                 *,
                 hatch_size: float,
                 slice_size: float,
                 velocity: float,
                 acceleration: float | None = None,
                 power: float | None = None,
                 hatching_direction: HatchingDirection = HatchingDirection.X,
                 alternate_hatching_direction: bool = True,
                 omit_layers_below_top: int = 0,
                 side_opening_width: float = 0.0,
                 side_opening_layers: int = 0,
                 ):
        super().__init__()
        self.center = center
        self.x_dim = width
        self.y_dim = length

        if hollow_height < MIN_HOLLOW_HEIGHT_UM:
            warnings.warn(f"hollow_height {hollow_height} µm raised to {MIN_HOLLOW_HEIGHT_UM} µm so that the "
                          f"channel develops.", stacklevel=2)
            hollow_height = MIN_HOLLOW_HEIGHT_UM
        self.base_height = base_height
        self.hollow_height = hollow_height
        self.top_height = top_height

        self.min_opening = max(min_opening, 2)

        self.hatch_size = hatch_size
        self.slice_size = slice_size
        self.velocity = velocity
        self.acceleration = acceleration if acceleration is not None else self.default_acceleration
        self.power = power if power is not None else self.default_power
        self.hatching_direction = hatching_direction
        self.alternating_hatch = alternate_hatching_direction

        self.omit_layers_below_top = int(omit_layers_below_top)
        self.side_opening_width = float(side_opening_width)
        self.side_opening_layers = int(side_opening_layers)

        self._lines_for_hollow_part_dict = None
        self._lines_for_hollow_part = None

        if self.y_dim <= self.min_opening:
            raise ValueError(f"length {self.y_dim} µm must be larger than the channel width {self.min_opening} µm.")
        if self.x_dim <= self.wall_thickness:
            raise ValueError(f"width {self.x_dim} µm must be larger than the wall thickness "
                             f"{self.wall_thickness} µm (else there is no channel).")
        if self.side_opening_width < 0 or self.side_opening_width > self.channel_length:
            raise ValueError(f"side_opening_width must be in [0, {self.channel_length}] µm "
                             f"(got {self.side_opening_width}).")
        if (self.side_opening_width > 0) != (self.side_opening_layers > 0):
            raise ValueError("side_opening_width and side_opening_layers must both be set or both be 0.")
        self.layer_plan()  # validates heights, gap and opening layers

    # -- geometry ----------------------------------------------------------------------------
    @property
    def center_point(self) -> Point3D:
        return self.center

    @property
    def total_height(self) -> float:
        """Height of floor + channel + ceiling in µm (without ``center.Z``)."""
        return self.base_height + self.hollow_height + self.top_height

    @property
    def x_length(self) -> float:
        return self.x_dim

    @property
    def y_length(self) -> float:
        return self.y_dim

    @property
    def width(self):
        return self.x_dim

    @property
    def length(self):
        return self.y_dim

    @property
    def wall_thickness(self) -> float:
        """Thickness of the side walls and of the dead end in µm (line centres)."""
        return (self.y_dim - self.min_opening) / 2

    @property
    def channel_length(self) -> float:
        """Length of the channel in x from the open end to the dead end in µm."""
        return self.x_dim - self.wall_thickness

    @property
    def boundary_box(self):
        """The four corners (2D) of the structure."""
        bottom_left = Point2D(X=self.center_point.X - self.x_dim / 2, Y=self.center_point.Y - self.y_dim / 2)
        bottom_right = Point2D(X=bottom_left.X + self.x_dim, Y=bottom_left.Y)
        top_right = Point2D(X=bottom_left.X + self.x_dim, Y=bottom_left.Y + self.y_dim)
        top_left = Point2D(X=bottom_left.X, Y=bottom_left.Y + self.y_dim)
        return [bottom_left, bottom_right, top_right, top_left]

    def layer_plan(self) -> list[HollowLayer]:
        """The layers of this structure (:func:`hollow_rect_layer_plan`)."""
        return hollow_rect_layer_plan(self.center.Z, self.base_height, self.hollow_height, self.top_height,
                                      self.slice_size, omit_layers_below_top=self.omit_layers_below_top,
                                      side_opening_layers=self.side_opening_layers)

    def _loop_offsets(self) -> np.ndarray:
        """Offsets of the concentric wall loops from the outer edge, from 0 to the wall thickness."""
        n = max(round(self.wall_thickness / self.hatch_size), 1)
        return np.linspace(0.0, self.wall_thickness, n + 1)

    def wall_paths(self, opening: bool = False) -> list[list[Point2D]]:
        """Laser-on paths of one channel layer: concentric U loops, alternately reversed.

        Each loop runs from the open end along −y, around the dead end and back along +y. With ``opening`` the
        +y part of every loop is split at ``x ∈ [dead end − side_opening_width, dead end]`` (laser off there).
        """
        bl0, br0, tr0, tl0 = self.boundary_box
        x_end = self.center.X + self.x_dim / 2 - self.wall_thickness  # inner face of the dead end
        x_open = x_end - self.side_opening_width
        paths: list[list[Point2D]] = []
        for k, o in enumerate(self._loop_offsets()):
            bl = Point2D(X=bl0.X, Y=bl0.Y + o)
            br = Point2D(X=br0.X - o, Y=br0.Y + o)
            tr = Point2D(X=tr0.X - o, Y=tr0.Y - o)
            tl = Point2D(X=tl0.X, Y=tl0.Y - o)
            if opening and self.side_opening_width > 0:
                first = [bl, br, tr]
                if tr.X - x_end > _TOLERANCE_UM:
                    first.append(Point2D(X=x_end, Y=tr.Y))
                pieces = [first, [Point2D(X=x_open, Y=tl.Y), tl]]
            else:
                pieces = [[bl, br, tr, tl]]
            if k % 2:
                pieces = [piece[::-1] for piece in pieces[::-1]]
            paths.extend(pieces)
        return paths

    def calculate_hollow_lines(self) -> list[Any]:
        """Wall loops without opening (also as coordinate dicts in ``lines_hollow_part_dict``)."""
        lines = self.wall_paths(opening=False)
        self._lines_for_hollow_part = lines
        self._lines_for_hollow_part_dict = [[p.as_dict() for p in line] for line in lines]
        return lines

    @property
    def lines_hollow_part(self):
        if self._lines_for_hollow_part is None:
            return self.calculate_hollow_lines()
        return self._lines_for_hollow_part

    @property
    def lines_hollow_part_dict(self):
        if self._lines_for_hollow_part_dict is None:
            self.calculate_hollow_lines()
        return self._lines_for_hollow_part_dict

    # -- programs ----------------------------------------------------------------------------
    def _solid_layer(self, program: DrawableAeroBasicProgram, coordinate_system: CoordinateSystem, z: float,
                     direction: HatchingDirection) -> None:
        """Hatch the full ``width`` × ``length`` area at height ``z`` with lines along ``direction``."""
        x0, x1 = self.center.X - self.x_dim / 2, self.center.X + self.x_dim / 2
        y0, y1 = self.center.Y - self.y_dim / 2, self.center.Y + self.y_dim / 2
        if direction == HatchingDirection.X:  # lines along x, stepped in y
            positions = np.linspace(y0, y1, max(round(self.y_dim / self.hatch_size), 1) + 1)
            span = (x0, x1)
        elif direction == HatchingDirection.Y:  # lines along y, stepped in x
            positions = np.linspace(x0, x1, max(round(self.x_dim / self.hatch_size), 1) + 1)
            span = (y0, y1)
        else:
            raise ValueError(f"Hatching direction {direction} is not supported (X or Y).")
        for i, position in enumerate(positions):
            segment = [span[0], span[1]] if i % 2 == 0 else [span[1], span[0]]
            if direction == HatchingDirection.X:
                line = XLines(float(position), z, [segment], velocity=self.velocity, acceleration=self.acceleration)
            else:
                line = YLines(float(position), z, [segment], velocity=self.velocity, acceleration=self.acceleration)
            program.add_programm(line.draw_on(coordinate_system))

    def iterate_layers(self, coordinate_system: CoordinateSystem) -> Iterator[DrawableAeroBasicProgram]:
        """One new program per layer of :meth:`layer_plan`, from the bottom to the top."""
        direction = self.hatching_direction
        for layer in self.layer_plan():
            program = DrawableAeroBasicProgram(coordinate_system)
            program.comment(f"\n[HollowRectangle] {layer.part} layer {layer.index} at z = {layer.z:.3f} µm"
                            + (" with side opening" if layer.opening else ""))
            program.LINEAR(Z=layer.z)
            if layer.part == "channel":
                paths = [[p.as_dict() for p in path] for path in self.wall_paths(opening=layer.opening)]
                program.add_programm(PolyLines(paths, F=self.velocity).draw_on(coordinate_system))
            else:
                self._solid_layer(program, coordinate_system, layer.z, direction)
                if self.alternating_hatch:
                    direction = direction.flip()
            yield program

    # -- inspection --------------------------------------------------------------------------
    def analyze_structure(self):
        """Print the dimensions and show the toolpath of a channel layer."""
        print("Structure width: \t", self.x_dim, "\nStructure length: \t", self.y_dim, "\nStructure height: \t",
              self.total_height)
        print("Structure boundary box: \t", self.boundary_box)
        print(f"Base height: \t{self.base_height}\nHollow height:\t{self.hollow_height}\nTop height:\t{self.top_height}")
        import matplotlib.pyplot as plt

        self.visualize_hollow_part()
        plt.show()

    def visualize_hollow_part(self, ax=None, color_by_index=True, close_polygon=False, opening=False):
        """Plot the wall paths of one channel layer as connected lines.

        Parameters
        ----------
        ax : matplotlib axes, optional
            Axes to plot into; a new figure is created if omitted (and returned).
        color_by_index : bool
            Colour the paths from blue (early) to red (late).
        close_polygon : bool
            Connect the last point of each path with its first.
        opening : bool
            Show a layer with the side opening.
        """
        import matplotlib.pyplot as plt
        from matplotlib.collections import LineCollection

        fig = None
        if ax is None:
            fig, ax = plt.subplots(figsize=(8, 8))
        paths = self.wall_paths(opening=opening)
        segments = []
        for group in paths:
            coords = [(p.X, p.Y) for p in group]
            if close_polygon:
                coords.append(coords[0])
            segments.extend(zip(coords[:-1], coords[1:]))
        if color_by_index:
            colors = plt.cm.coolwarm(np.linspace(0, 1, len(segments)))
            lc = LineCollection(segments, colors=colors, linewidths=0.8)
        else:
            lc = LineCollection(segments, colors="steelblue", linewidths=0.8)
        ax.add_collection(lc)
        ax.autoscale()
        ax.set_aspect("equal")
        ax.set_xlabel("X [µm]")
        ax.set_ylabel("Y [µm]")
        ax.set_title(f"Toolpath — {len(paths)} paths")
        if color_by_index:
            sm = plt.cm.ScalarMappable(cmap="coolwarm", norm=plt.Normalize(0, len(paths)))
            plt.colorbar(sm, ax=ax, label="Path index (time →)")
        return fig if fig is not None else ax


if __name__ == "__main__":
    test = HollowRectangle(center=Point3D(X=0, Y=0, Z=-1), width=75, length=75, base_height=3, hollow_height=3,
                           top_height=3, min_opening=25, hatch_size=0.2, slice_size=0.2, velocity=5_000,
                           side_opening_width=5, side_opening_layers=8)
    test.analyze_structure()
