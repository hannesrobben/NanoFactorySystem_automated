# parameters.py
"""Process parameters for TPP slicing.

All spatial values are in micrometers (um), consistent with the HDF5
protocol (voxel_size_um, scan_speed in um/s). Input geometry is scaled
to um at load time (see geometry_io.load_geometry).
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any

from ...ui_meta import ui_field


@dataclass(frozen=True)
class LaserParameters:
    """Laser process parameters (stored as HDF5 metadata)."""
    power_mw: float = ui_field(50.0, label="Laser power", unit="mW", min=0.0, step=0.05, decimals=2,
                               section="Laser")
    scan_speed_um_s: float = ui_field(10_000.0, label="Scan speed", unit="µm/s", min=0.0, step=100.0,
                                      decimals=0, section="Laser")


@dataclass(frozen=True)
class SlicingParameters:
    """Geometric slicing/hatching parameters.

    Attributes:
        layer_height_um: Distance between slice planes.
        hatch_spacing_um: Distance between hatch lines within a layer.
        hatch_strategy: Name of a registered hatching strategy
            (see hatching.available_strategies()).
        hatch_angle_deg: Base hatch direction (0 = along X).
        contour_offset_um: Inward offset of the outline before hatching.
            Compensates for the lateral voxel radius so the printed part
            matches the design dimensions. 0 disables it.
        num_contour_lines: Perimeter lines to print before infill
            (like "walls" in FDM slicing). 0 = infill only.
        z_epsilon_um: Offset of the first slice plane above z_min. Slicing
            exactly at z_min hits the mesh tangentially and yields
            degenerate sections.
        voxel_height_um: Axial voxel size. If > 0, the first and the last
            slice plane lie half of it inside the bottom and top surface
            and the planes in between are spaced evenly (at most
            layer_height_um), so the printed part matches the design
            height. 0 keeps the planes of z_epsilon_um + n * layer_height_um.
        spacing_mode: How voxel data sets the spacing (voxel.SpacingMode):
            "voxel_overlap" derives hatch spacing and layer height from the
            voxel size and voxel_overlap; "static_hatching" keeps them and
            warns about gaps. Without voxel data it has no effect.
        voxel_overlap: Overlap ratio of neighbouring lines and layers for
            "voxel_overlap", in [0, 1).
    """
    layer_height_um: float = ui_field(0.2, label="Slice distance", unit="µm", min=0.001, step=0.05,
                                      decimals=3, section="Slicing", help="Distance of the slice planes (> 0).")
    hatch_spacing_um: float = ui_field(0.2, label="Hatch distance", unit="µm", min=0.001, step=0.05,
                                       decimals=3, section="Slicing", help="Distance of the hatch lines (> 0).")
    hatch_strategy: str = ui_field("alternating", label="Hatch strategy",
                                   choices=("alternating", "linear_x", "linear_y", "cross", "concentric"),
                                   section="Slicing")
    hatch_angle_deg: float = ui_field(0.0, label="Hatch angle", unit="deg", min=-180.0, max=180.0, step=5.0,
                                      decimals=1, section="Slicing", help="0 = along x.")
    contour_offset_um: float = ui_field(0.0, label="Contour offset", unit="µm", step=0.05, decimals=3,
                                        section="Slicing", advanced=True)
    num_contour_lines: int = ui_field(0, label="Contour lines", min=0, step=1, section="Slicing", advanced=True)
    z_epsilon_um: float = ui_field(1e-3, label="First plane offset", unit="µm", min=0.0, step=0.001,
                                   decimals=4, section="Slicing", advanced=True)
    voxel_height_um: float = ui_field(0.0, label="Voxel height", unit="µm", min=0.0, step=0.1, decimals=3,
                                      section="Slicing", advanced=True, help="0: planes from z_epsilon_um.")
    spacing_mode: str = ui_field("voxel_overlap", label="Spacing with voxel data",
                                 choices=("voxel_overlap", "static_hatching"), section="Slicing", advanced=True)
    voxel_overlap: float = ui_field(0.3, label="Voxel overlap", min=0.0, max=0.95, step=0.05, decimals=2,
                                    section="Slicing", advanced=True, help="In [0, 1).")

    def __post_init__(self) -> None:
        if self.layer_height_um <= 0:
            raise ValueError("layer_height_um must be > 0")
        if self.hatch_spacing_um <= 0:
            raise ValueError("hatch_spacing_um must be > 0")
        if self.num_contour_lines < 0:
            raise ValueError("num_contour_lines must be >= 0")
        if self.voxel_height_um < 0:
            raise ValueError("voxel_height_um must be >= 0")
        if self.spacing_mode not in ("voxel_overlap", "static_hatching"):
            raise ValueError("spacing_mode must be 'voxel_overlap' or 'static_hatching'")
        if not 0.0 <= self.voxel_overlap < 1.0:
            raise ValueError("voxel_overlap must be in [0, 1)")


@dataclass(frozen=True)
class JobParameters:
    """Everything needed to reproduce a slicing job."""
    slicing: SlicingParameters = field(default_factory=SlicingParameters)
    laser: LaserParameters = field(default_factory=LaserParameters)
    voxel_size_um: tuple[float, float, float] = (0.1, 0.1, 0.2)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
