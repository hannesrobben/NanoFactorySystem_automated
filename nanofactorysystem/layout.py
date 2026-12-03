"""Layout of an experiment as plain data, and its figure without pyplot (T80).

:func:`grid_geometry` is the grid geometry of :class:`~nanofactorysystem.experiment.Experiment` (rows along y,
columns along x, the grid centred on the experiment centre). :func:`spec_layout` computes the layout of an
``ExperimentSpec`` without hardware (cells with their structure names, corner reference points, QR code),
:func:`experiment_layout` takes it from a running ``Experiment`` (corner markers with their actual centres).
:func:`draw_layout` draws a layout into an axes and :func:`layout_figure` returns a ``Figure`` that never opens a
window; ``Experiment.plot_experiment()`` and ``substrate_plan.plot_substrate()`` use them.

Layout tree (T184, GUI-E5): :class:`SubstrateLayout` → :class:`ExperimentLayout` → :class:`CellLayout` /
:class:`FieldLayout` → :class:`Marker`, with **one** rectangle type :class:`Rect`, all in today's absolute stage
µm (x, y) — nothing is moved, mirrored or rotated (axis rule of 2026-12-02, ``docs/design/COORDINATE_FRAMES.md``).
One translation function per source: plan (:func:`spec_layout`, :func:`plan_substrate_layout`), stored
(:func:`layout_from_record`), running (:func:`experiment_layout`); :func:`field_layout` reads a
``testprint.field.ParameterField`` into the tree. ``substrate_plan.experiment_area``, ``substrate_plan.Area`` and
``storage.substrate_store.layout_area_um`` are derived from it (:meth:`ExperimentLayout.occupied`).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Optional

import numpy as np

__all__ = ["Rect", "Marker", "CellLayout", "MarkerLayout", "FieldLayout", "FieldCellLayout", "ExperimentLayout",
           "SubstrateLayout", "grid_geometry", "spec_layout", "experiment_layout", "layout_from_record",
           "plan_substrate_layout", "field_layout", "draw_layout", "layout_figure"]


@dataclass(frozen=True)
class Rect:
    """ Axis-parallel rectangle in absolute stage µm, the one rectangle type of the layout tree.

    Parameters
    ----------
    lower : tuple of float
        ``(x, y)`` of the corner with the smaller coordinates.
    upper : tuple of float
        ``(x, y)`` of the corner with the larger coordinates.

    Notes
    -----
    "Top" is the smaller y, as everywhere in the experiment layout (``COORDINATE_FRAMES.md``).
    """

    lower: tuple[float, float]
    upper: tuple[float, float]

    @classmethod
    def around(cls, center_um, half_um) -> "Rect":
        """ Rectangle ``center ± half`` (half sizes ``(x, y)``). """

        cx, cy = (float(v) for v in center_um)
        hx, hy = (float(v) for v in half_um)
        return cls((cx - hx, cy - hy), (cx + hx, cy + hy))

    @classmethod
    def from_points(cls, points_um) -> "Rect":
        """ Bounding rectangle of points ``(n, 2)`` as ``(x, y)``. """

        p = np.asarray(points_um, dtype=float).reshape(-1, 2)
        return cls(tuple(float(v) for v in p.min(axis=0)), tuple(float(v) for v in p.max(axis=0)))

    def widened(self, margin_um: float) -> "Rect":
        """ The rectangle grown by ``margin_um`` on every side. """

        m = float(margin_um)
        return Rect((self.lower[0] - m, self.lower[1] - m), (self.upper[0] + m, self.upper[1] + m))

    @property
    def size_um(self) -> tuple[float, float]:
        """ ``(width, height)``. """

        return self.upper[0] - self.lower[0], self.upper[1] - self.lower[1]

    @property
    def center_um(self) -> tuple[float, float]:
        return (self.lower[0] + self.upper[0]) / 2, (self.lower[1] + self.upper[1]) / 2

    def corners(self) -> list[tuple[float, float]]:
        """ Corners TL, TR, BR, BL (top = smaller y), the order of ``ExperimentLayout.rectangle_um``. """

        (x0, y0), (x1, y1) = self.lower, self.upper
        return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]

    def overlaps(self, other: "Rect") -> bool:
        """ True if the interiors of both rectangles intersect. """

        return all(self.lower[i] < other.upper[i] and other.lower[i] < self.upper[i] for i in range(2))

    def inside(self, lower, upper) -> bool:
        """ True if the rectangle lies within ``lower``–``upper``. """

        return all(lower[i] <= self.lower[i] and self.upper[i] <= upper[i] for i in range(2))

    def to_json(self) -> list[list[float]]:
        """ ``[[x0, y0], [x1, y1]]`` (the form of ``area_um`` in ``substrate.json``). """

        return [[float(v) for v in self.lower], [float(v) for v in self.upper]]


@dataclass
class Marker:
    """ A marker of an experiment in the layout tree: a corner (TL, TR, BR, BL) or the QR code.

    Attributes
    ----------
    kind : {"corner", "qrcode"}
    position : str
        ``"TL"`` … ``"BL"`` for corners, ``"QR"`` for the QR code.
    center_um : tuple of float
        Centre in absolute stage µm.
    reference_um : tuple of float
        Reference point (the rectangle corner, or the QR centre).
    double : bool
        The double corner (the experiment's reference corner).
    text : str
        QR code text.
    """

    kind: str
    position: str
    center_um: tuple[float, float]
    reference_um: tuple[float, float]
    double: bool = False
    text: str = ""


@dataclass
class CellLayout:
    """ One grid cell: index in print order, centre and edge length in µm, structure names printed in it. """

    index: int
    center_um: tuple[float, float]
    size_um: float
    structures: list[str] = field(default_factory=list)


@dataclass
class MarkerLayout:
    """ A corner marker: position name (TL, TR, BR, BL), reference point and centre in µm, double corner. """

    position: str
    reference_um: tuple[float, float]
    center_um: tuple[float, float]
    double: bool = False


@dataclass
class ExperimentLayout:
    """ Geometry of one experiment in absolute stage µm.

    Attributes
    ----------
    name : str
        Experiment name.
    center_um : tuple of float
        Centre of the grid.
    rectangle_um : list of tuple
        Corners TL, TR, BR, BL of the experiment rectangle (grid plus margin).
    cells : list of CellLayout
        Grid cells in print order.
    corners : list of MarkerLayout
        Corner markers (empty with ``skip_corner``).
    qrcode_um : tuple of float, optional
        Centre of the QR code (middle of the upper rectangle edge); None without corners.
    qrcode_text : str
        Text of the QR code (the experiment UUID once the experiment exists).
    plane_fit_points_um : list of tuple
        Sample points of the plane fit.
    """

    name: str
    center_um: tuple[float, float]
    rectangle_um: list[tuple[float, float]]
    cells: list[CellLayout]
    corners: list[MarkerLayout] = field(default_factory=list)
    qrcode_um: Optional[tuple[float, float]] = None
    qrcode_text: str = ""
    plane_fit_points_um: list[tuple[float, float]] = field(default_factory=list)
    size_um: Optional[tuple[float, float]] = None
    fields: list["FieldLayout"] = field(default_factory=list)

    def to_json(self) -> dict:
        """ Plain JSON form (lists and numbers). """

        return asdict(self)

    @property
    def rect(self) -> Rect:
        """ The experiment rectangle (grid plus margin). """

        if self.size_um is not None:
            return Rect.around(self.center_um, (self.size_um[0] / 2, self.size_um[1] / 2))
        return Rect.from_points(self.rectangle_um)

    @property
    def has_markers(self) -> bool:
        return bool(self.corners) or self.qrcode_um is not None

    @property
    def markers(self) -> list[Marker]:
        """ Corner markers and QR code as :class:`Marker` (empty with ``skip_corner``). """

        markers = [Marker("corner", c.position, tuple(c.center_um), tuple(c.reference_um), c.double)
                   for c in self.corners]
        if self.qrcode_um is not None:
            markers.append(Marker("qrcode", "QR", tuple(self.qrcode_um), tuple(self.qrcode_um), False,
                                  self.qrcode_text))
        return markers

    def occupied(self, clearance_um: float) -> Rect:
        """ Area the experiment occupies: the rectangle, widened by ``clearance_um`` if it has markers.

        ``clearance_um`` is how far corner markers and QR code reach beyond the rectangle
        (``substrate_plan.marker_clearance(spec)`` for a plan, half the QR width for a stored experiment).
        A layout from a spec (``size_um`` set) computes ``centre ± (half size + clearance)``, a stored or running
        one ``min/max of the rectangle ∓ clearance`` — the arithmetic of the former ``experiment_area`` and
        ``layout_area_um``, so the numbers stay bit-identical.
        """

        clearance = float(clearance_um) if self.has_markers else 0.0
        if self.size_um is not None:
            return Rect.around(self.center_um, (self.size_um[0] / 2 + clearance, self.size_um[1] / 2 + clearance))
        return Rect.from_points(self.rectangle_um).widened(clearance)


@dataclass
class FieldCellLayout:
    """ One cell of a parameter field, placed in absolute stage µm.

    ``row`` / ``col`` keep the field's own convention (row 0 = lowest y, ``testprint.field``).
    """

    cell_id: str
    row: int
    col: int
    center_um: tuple[float, float]
    bounds: Optional[Rect] = None


@dataclass
class FieldLayout:
    """ A parameter field (``testprint.field.ParameterField``) placed in absolute stage µm. """

    name: str
    field_id: int
    rect: Rect
    cells: list[FieldCellLayout] = field(default_factory=list)


@dataclass
class SubstrateLayout:
    """ All experiments of one substrate in absolute stage µm.

    Attributes
    ----------
    label : str
        Substrate label.
    experiments : list of ExperimentLayout
    resin_edges_um : list of tuple, optional
        Edge points of the resin drop.
    """

    label: str
    experiments: list[ExperimentLayout] = field(default_factory=list)
    resin_edges_um: list[tuple[float, float]] = field(default_factory=list)

    def overlapping(self, clearance_um: float = 0.0) -> list[tuple[str, str]]:
        """ Pairs of experiment names whose occupied areas overlap. """

        areas = [(e.name, e.occupied(clearance_um)) for e in self.experiments]
        return [(a, b) for i, (a, ra) in enumerate(areas) for b, rb in areas[i + 1:] if ra.overlaps(rb)]


def grid_size(grid: tuple[int, int], structure_size_um: float, padding_um: float,
              margin_um: float) -> tuple[float, float]:
    """ ``(width, height)`` of an experiment rectangle (grid plus margin; ``grid[1]`` columns along x). """

    rows, cols = int(grid[0]), int(grid[1])
    step = structure_size_um + padding_um
    return cols * step - padding_um + 2 * margin_um, rows * step - padding_um + 2 * margin_um


def grid_geometry(center_um, grid: tuple[int, int], structure_size_um: float, padding_um: float,
                  margin_um: float) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    """ Rectangle corners (TL, TR, BR, BL) and cell centres (print order) of an experiment grid.

    The same geometry as ``Experiment.rectangle_tl`` / ``iter_experiment_locations``: ``grid[0]`` rows along y,
    ``grid[1]`` columns along x; "top" is the smaller y.

    Returns
    -------
    rectangle : list of (x, y)
    cells : list of (x, y)
    """

    rows, cols = int(grid[0]), int(grid[1])
    width, height = grid_size(grid, structure_size_um, padding_um, margin_um)
    cx, cy = float(center_um[0]), float(center_um[1])
    tl = (cx - width / 2, cy - height / 2)
    rectangle = [tl, (cx + width / 2, cy - height / 2), (cx + width / 2, cy + height / 2), (cx - width / 2, cy + height / 2)]
    cells = []
    for i in range(rows):
        for j in range(cols):
            cells.append((tl[0] + margin_um + j * (structure_size_um + padding_um) + structure_size_um / 2,
                          tl[1] + margin_um + i * (structure_size_um + padding_um) + structure_size_um / 2))
    return rectangle, cells


#: Structure types that take a grid cell (as in ``Experiment._build_programs``; DUMMY leaves its cell empty)
GRID_TYPES = ("NORMAL", "STITCHING", "IFOV", "REPEAT")


def _cell_names(structures, n_cells: int) -> list[list[str]]:
    """ Names of the grid structures of a spec per cell (repetitions as ``<name>_rep<n>``). """

    names: list[list[str]] = [[] for _ in range(n_cells)]
    index = 0
    for structure in structures:
        kind = getattr(getattr(structure, "structure_type", None), "name", "NORMAL")
        if kind == "DUMMY":
            index += 1
            continue
        if kind not in GRID_TYPES:
            continue
        for copy in range(1 + int(getattr(structure, "repeat", 0) or 0)):
            if index < n_cells:
                names[index].append(structure.name if copy == 0 else f"{structure.name}_rep{copy}")
            index += 1
    return names


def _experiment_cell_names(structures: list[dict], n_cells: int) -> list[list[str]]:
    """ Names of the grid structures of an ``Experiment`` per cell (the order of ``_build_programs``). """

    names: list[list[str]] = [[] for _ in range(n_cells)]
    index = 0
    for structure in structures:
        kind = getattr(structure.get("structure_type"), "name", "")
        if kind == "DUMMY":
            index += 1
        elif kind in GRID_TYPES:
            if index < n_cells:
                names[index].append(str(structure.get("name", "")))
            index += 1
    return names


def spec_layout(spec) -> ExperimentLayout:
    """ Layout of an ``ExperimentSpec`` without hardware.

    Corner markers are given by their reference points (the rectangle corners); the double corner (TL, as
    ``Experiment.add_corner_structures`` marks it) is flagged.

    Parameters
    ----------
    spec : ExperimentSpec

    Returns
    -------
    ExperimentLayout
    """

    from .plane_fitting import sample_points

    resolved = spec.resolved()
    center = (float(resolved.center.X), float(resolved.center.Y))
    rectangle, centers = grid_geometry(center, resolved.grid, resolved.structure_size_um, resolved.padding_um,
                                       resolved.margin_um)
    names = _cell_names(resolved.structures, len(centers))
    cells = [CellLayout(i, c, float(resolved.structure_size_um), names[i]) for i, c in enumerate(centers)]
    corners, qrcode = [], None
    if not resolved.skip_corner:
        corners = [MarkerLayout(p, r, r, p == "TL") for p, r in zip(("TL", "TR", "BR", "BL"), rectangle)]
        qrcode = ((rectangle[0][0] + rectangle[1][0]) / 2, rectangle[0][1])
    points = sample_points(resolved.plane_fit_mode, np.asarray(rectangle[0]), resolved.margin_um, resolved.padding_um,
                           resolved.structure_size_um, tuple(resolved.grid))
    size = grid_size(resolved.grid, resolved.structure_size_um, resolved.padding_um, resolved.margin_um)
    return ExperimentLayout(resolved.name, center, rectangle, cells, corners, qrcode, "",
                            [tuple(map(float, p)) for p in points], size_um=size)


def layout_from_record(record, name: str = "", structure_size_um: Optional[float] = None) -> ExperimentLayout:
    """ Layout of a stored experiment from its ``LayoutRecord`` (``experiment.h5`` / ``ExperimentStore.read()``).

    Parameters
    ----------
    record : LayoutRecord
    name : str
        Experiment label.
    structure_size_um : float, optional
        Edge length of the cells (0 when unknown).

    Returns
    -------
    ExperimentLayout
        Cells without structure names; centre = centre of the rectangle.
    """

    rectangle = [tuple(map(float, p)) for p in np.asarray(record.rectangle_um, dtype=float)]
    centers = [tuple(map(float, p)) for p in np.asarray(record.grid_positions_um, dtype=float).reshape(-1, 2)]
    size = float(structure_size_um or 0.0)
    cells = [CellLayout(i, c, size) for i, c in enumerate(centers)]
    corners = [MarkerLayout(c.position, tuple(map(float, c.reference_um)), tuple(map(float, c.center_um)), c.double)
               for c in record.corners]
    qrcode = tuple(map(float, record.qrcode_um)) if record.qrcode_um is not None else None
    center = Rect.from_points(rectangle).center_um if rectangle else (0.0, 0.0)
    return ExperimentLayout(name, center, rectangle, cells, corners, qrcode, record.qrcode_text)


def plan_substrate_layout(substrate, experiments) -> SubstrateLayout:
    """ Layout tree of a substrate plan (``SubstrateSpec`` plus ``SubstrateExperiment`` list or specs). """

    specs = [getattr(e, "spec", e) for e in experiments]
    edges = [tuple(map(float, p)) for p in (getattr(substrate, "resin_edges", None) or [])]
    return SubstrateLayout(str(getattr(substrate, "label", "")), [spec_layout(s) for s in specs], edges)


def field_layout(parameter_field, center_um) -> FieldLayout:
    """ Read a ``testprint.field.ParameterField`` into the tree (T184 adapter).

    The field's coordinates (centred on the field, row 0 = lowest y) are only translated to ``center_um``, as the
    printed ``ParameterFieldStructure`` does; the field's own convention is not changed.
    """

    cx, cy = (float(v) for v in center_um)
    half = float(parameter_field.size_um) / 2
    cells = []
    for cell in parameter_field.cells:
        bounds = None
        if cell.groups:
            x0, y0, x1, y1 = cell.bounds_um()
            bounds = Rect((x0 + cx, y0 + cy), (x1 + cx, y1 + cy))
        cells.append(FieldCellLayout(cell.cell_id, int(cell.row), int(cell.col),
                                     (float(cell.center_um[0]) + cx, float(cell.center_um[1]) + cy), bounds))
    return FieldLayout(parameter_field.name, int(parameter_field.field_id), Rect.around((cx, cy), (half, half)), cells)


def experiment_layout(experiment) -> ExperimentLayout:
    """ Layout of a running ``Experiment`` (corner markers with their actual centres, structures per cell).

    Parameters
    ----------
    experiment : Experiment

    Returns
    -------
    ExperimentLayout
    """

    layout = layout_from_record(experiment._layout(), getattr(experiment, "experiment_label", "") or "",
                                float(experiment.structure_size))
    names = _experiment_cell_names(experiment.structures, len(layout.cells))
    for cell, cell_names in zip(layout.cells, names):
        cell.structures = cell_names
    layout.center_um = tuple(map(float, np.asarray(experiment.absolute_grid_center)[:2]))
    layout.plane_fit_points_um = [tuple(map(float, p)) for p in experiment.sample_points_for_plane_fitting()]
    return layout


def draw_layout(ax, layout: ExperimentLayout, *, color: str = "green", label_cells: bool = True,
                legend: bool = True) -> None:
    """ Draw an experiment layout into ``ax``: rectangle, cells (with index), plane-fit points, corners, QR code.

    Parameters
    ----------
    ax : matplotlib.axes.Axes
    layout : ExperimentLayout
    color : str
        Colour of the cells.
    label_cells : bool
        Write the cell index (and the structure names) at every cell.
    legend : bool
        Give the artists legend labels.
    """

    from matplotlib.patches import Polygon, Rectangle

    def label(text):
        return text if legend else None

    ax.add_patch(Polygon(np.asarray(layout.rectangle_um), closed=True, edgecolor="blue", facecolor="none", lw=2,
                         label=label("Experiment Field")))
    for cell in layout.cells:
        x0, y0 = cell.center_um[0] - cell.size_um / 2, cell.center_um[1] - cell.size_um / 2
        ax.add_patch(Rectangle((x0, y0), cell.size_um, cell.size_um, edgecolor=color, facecolor="none", lw=1))
        if label_cells:
            text = f"{cell.index}" + (f" {', '.join(cell.structures)}" if cell.structures else "")
            ax.text(x0, y0, text, color=color, fontsize=6)
    if layout.cells:
        ax.scatter([c.center_um[0] for c in layout.cells], [c.center_um[1] for c in layout.cells], s=3, marker="x",
                   color=color, label=label("Structures"))
    if layout.plane_fit_points_um:
        ax.scatter(*zip(*layout.plane_fit_points_um), s=3, marker=".", color="red",
                   label=label("Plane Fitting Probe Points"))
    single = [c for c in layout.corners if not c.double]
    if single:
        ax.scatter([c.center_um[0] for c in single], [c.center_um[1] for c in single], s=12, marker="s",
                   color="orange", label=label("Corners"))
    for corner in layout.corners:
        if corner.double:
            ax.scatter([corner.center_um[0]], [corner.center_um[1]], s=30, marker="D", color="darkred",
                       label=label("Double corner (orientation)"))
        ax.annotate(corner.position, corner.center_um, fontsize=6, color="darkorange")
    if layout.qrcode_um is not None:
        ax.scatter([layout.qrcode_um[0]], [layout.qrcode_um[1]], s=20, marker="s", color="black",
                   label=label("QR code"))


def layout_figure(layout: ExperimentLayout, *, limits=None, title: Optional[str] = None):
    """ A figure of one layout that never opens a window (no pyplot).

    Parameters
    ----------
    layout : ExperimentLayout
    limits : ((x0, x1), (y0, y1)), optional
        Axis limits; default: the rectangle with 10 % space.
    title : str, optional

    Returns
    -------
    matplotlib.figure.Figure
    """

    from .utils.figures import new_figure

    figure, ax = new_figure(False)
    draw_layout(ax, layout)
    if limits is None:
        corners = np.asarray(layout.rectangle_um)
        span = corners.max(axis=0) - corners.min(axis=0)
        limits = tuple(zip(corners.min(axis=0) - 0.1 * span, corners.max(axis=0) + 0.1 * span))
    ax.set_xlim(*limits[0])
    ax.set_ylim(*limits[1])
    ax.set_aspect("equal")
    ax.set_title(title or layout.name, fontsize=8)
    ax.set_xlabel("X [um]")
    ax.set_ylabel("Y [um]")
    return figure
