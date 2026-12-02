##########################################################################
# Copyright (c) 2026 Hannes Robben                                       #
# <hannes.robben@phoenixd.uni-hannover.de>                               #
# This program is free software under the terms of the MIT license.      #
##########################################################################
"""Typed fronts of the free settings dicts on the GUI path (T186).

``ExperimentSpec.sys_args``, ``StructureSpec.slicer`` and the camera section are
plain dicts with the keys of the device classes (``ExposureTime``,
``dzFineDefault``, …). A GUI edits them through the dataclasses here, which carry
UI metadata (:mod:`nanofactorysystem.ui_meta`) and names with units:

>>> front = SystemSettings.from_sys_args({"layer": {"dzFineDefault": 25.0}})
>>> front.layer.dz_fine_default_um
25.0
>>> front.to_sys_args()
{'layer': {'dzFineDefault': 25.0}}

Rules (no behaviour change):

- ``None`` means "not set": the key is left out of the dict and the device
  class uses its own default. The fronts never add a default value.
- Keys without a typed field are kept in ``extra`` and written back unchanged,
  so ``from_…(d).to_…() == d`` for every dict (round trip).
- The dicts stay the stored form; spec files do not change.
"""
from __future__ import annotations

import copy
import dataclasses
from dataclasses import dataclass
from typing import Optional

from .ui_meta import ui_field

__all__ = [
    "AttenuatorSettings", "CameraSettings", "FocusSettings", "LayerSettings", "SampleSettings", "SlicerOptions",
    "SystemSettings",
]

#: Metadata key that names the dict key of a typed field.
DICT_KEY = "dict_key"


def _key(name: str) -> dict:
    return {DICT_KEY: name}


class _DictFront:
    """ Mixin: conversion between a flat settings dict and the typed fields of a dataclass. """

    @classmethod
    def _mapped(cls) -> dict[str, str]:
        return {f.name: f.metadata[DICT_KEY] for f in dataclasses.fields(cls) if DICT_KEY in f.metadata}

    @classmethod
    def from_dict(cls, data: Optional[dict]):
        """ Typed front of ``data`` (keys without a field go to ``extra``). """

        data = copy.deepcopy(dict(data or {}))
        values = {name: data.pop(key) for name, key in cls._mapped().items() if key in data}
        return cls(**values, extra=data)

    def to_dict(self) -> dict:
        """ The settings dict: typed fields that are set (not None) plus ``extra``. """

        result = copy.deepcopy(self.extra)
        for name, key in self._mapped().items():
            value = getattr(self, name)
            if value is not None:
                result[key] = copy.deepcopy(value)
        return result


@dataclass
class CameraSettings(_DictFront):
    """ Camera section (``sys_args["camera"]``, defaults in ``devices.camera.Camera``). """

    exposure_time_us: Optional[float] = ui_field(
        None, metadata=_key("ExposureTime"), label="Exposure time", unit="µs", min=1.0, step=100.0, decimals=0,
        help="Exposure time of the camera image.", section="Camera")
    exposure_auto: Optional[int] = ui_field(
        None, metadata=_key("ExposureAuto"), label="Auto exposure", choices=(0, 1), section="Camera",
        advanced=True, help="0 = off; the experiment sets the exposure itself.")
    gain: Optional[float] = ui_field(
        None, metadata=_key("Gain"), label="Gain", min=0.0, step=1.0, decimals=1, section="Camera",
        advanced=True, help="Analog gain in the unit of the camera driver.")
    gain_auto: Optional[int] = ui_field(
        None, metadata=_key("GainAuto"), label="Auto gain", choices=(0, 1), section="Camera", advanced=True)
    acquisition_mode: Optional[str] = ui_field(
        None, metadata=_key("AcquisitionMode"), label="Acquisition mode", section="Camera", advanced=True)
    exposure_mode: Optional[str] = ui_field(
        None, metadata=_key("ExposureMode"), label="Exposure mode", section="Camera", advanced=True)
    gain_mode: Optional[str] = ui_field(
        None, metadata=_key("mvGainMode"), label="Gain mode", section="Camera", advanced=True)
    gain_selector: Optional[str] = ui_field(
        None, metadata=_key("GainSelector"), label="Gain selector", section="Camera", advanced=True)
    extra: dict = ui_field(default_factory=dict, label="Other keys", section="Camera", advanced=True)


@dataclass
class AttenuatorSettings(_DictFront):
    """ Attenuator section (``sys_args["attenuator"]``, defaults in ``devices.attenuator.Attenuator``). """

    fit_kind: Optional[str] = ui_field(
        None, metadata=_key("fitKind"), label="Calibration fit", choices=("poly", "linear", "quadratic", "cubic"),
        section="Attenuator", help="Interpolation of the power calibration (power ↔ attenuator position).")
    extra: dict = ui_field(default_factory=dict, label="Other keys", section="Attenuator", advanced=True)


@dataclass
class SampleSettings(_DictFront):
    """ Sample section (``sys_args["sample"]``): free description of substrate and resin. """

    name: Optional[str] = ui_field(None, metadata=_key("name"), label="Sample name", section="Sample")
    substrate: Optional[str] = ui_field(None, metadata=_key("substrate"), label="Substrate", section="Sample")
    substrate_thickness_um: Optional[float] = ui_field(
        None, metadata=_key("substrateThickness"), label="Substrate thickness", unit="µm", min=0.0, step=10.0,
        decimals=0, section="Sample")
    material: Optional[str] = ui_field(
        None, metadata=_key("material"), label="Resin", section="Sample",
        help="Resin name; the material registry name of the experiment wins (ExperimentSpec.materials).")
    material_thickness_um: Optional[float] = ui_field(
        None, metadata=_key("materialThickness"), label="Resin thickness", unit="µm", min=0.0, step=5.0,
        decimals=0, section="Sample")
    extra: dict = ui_field(default_factory=dict, label="Other keys", section="Sample", advanced=True)


@dataclass
class FocusSettings(_DictFront):
    """ Focus detection section (``sys_args["focus"]``, defaults in ``tools.focus.Focus``). """

    offset_focus_detection_px: Optional[list] = ui_field(
        None, metadata=_key("OffsetFocusDetection"), label="Focus detection offset", unit="px", section="Focus",
        advanced=True, help="Offset (x, y) of the image crop used for the focus detection.")
    min_circularity: Optional[float] = ui_field(
        None, metadata=_key("minCircularity"), label="Minimum circularity", min=0.0, max=1.0, step=0.05,
        decimals=2, section="Focus", advanced=True)
    exposure_value: Optional[int] = ui_field(
        None, metadata=_key("exposureValue"), label="Target brightness", min=0, max=255, step=1, section="Focus",
        advanced=True, help="Grey value the camera exposure is optimised to.")
    extra: dict = ui_field(default_factory=dict, label="Other keys", section="Focus", advanced=True)


@dataclass
class LayerSettings(_DictFront):
    """ Layer (resin interface) detection section (``sys_args["layer"]``, defaults in ``tools.layer.Layer``). """

    dz_fine_default_um: Optional[float] = ui_field(
        None, metadata=_key("dzFineDefault"), label="Fine scan range", unit="µm", min=0.0, step=1.0, decimals=1,
        section="Layer detection")
    laser_power_mw: Optional[float] = ui_field(
        None, metadata=_key("laserPower"), label="Detection laser power", unit="mW", min=0.0, step=0.05,
        decimals=2, section="Layer detection")
    extra: dict = ui_field(default_factory=dict, label="Other keys", section="Layer detection", advanced=True)


#: Typed sections of ``sys_args`` (key → front class).
_SECTIONS = {
    "attenuator": AttenuatorSettings,
    "sample": SampleSettings,
    "focus": FocusSettings,
    "layer": LayerSettings,
    "camera": CameraSettings,
}


@dataclass
class SystemSettings:
    """ Typed front of ``ExperimentSpec.sys_args``.

    Sections without a typed front (``plane``, ``controller``, ``dhm``, …) are kept
    in ``extra``; a section that is missing in the dict stays None.
    """

    attenuator: Optional[AttenuatorSettings] = ui_field(None, label="Attenuator", section="System")
    sample: Optional[SampleSettings] = ui_field(None, label="Sample", section="System")
    focus: Optional[FocusSettings] = ui_field(None, label="Focus detection", section="System", advanced=True)
    layer: Optional[LayerSettings] = ui_field(None, label="Layer detection", section="System", advanced=True)
    camera: Optional[CameraSettings] = ui_field(None, label="Camera", section="System", advanced=True)
    extra: dict = ui_field(default_factory=dict, label="Other sections", section="System", advanced=True)

    @classmethod
    def from_sys_args(cls, sys_args: Optional[dict]) -> "SystemSettings":
        """ Typed front of a ``sys_args`` dict. """

        data = copy.deepcopy(dict(sys_args or {}))
        sections = {name: front.from_dict(data.pop(name)) for name, front in _SECTIONS.items() if name in data}
        return cls(**sections, extra=data)

    def to_sys_args(self) -> dict:
        """ The ``sys_args`` dict. """

        result = copy.deepcopy(self.extra)
        for name in _SECTIONS:
            section = getattr(self, name)
            if section is not None:
                result[name] = section.to_dict()
        return result


@dataclass
class SlicerOptions(_DictFront):
    """ Typed front of ``StructureSpec.slicer`` (keyword arguments of ``Model3D_Slicer``). """

    velocity: Optional[float] = ui_field(
        None, metadata=_key("velocity"), label="Velocity", min=0.0, section="Slicer",
        help="Grating convention of IFOV_Lines: 500–25000 is read as µm/s, smaller values as mm/s.")
    hatch_size_um: Optional[float] = ui_field(
        None, metadata=_key("hatch_size"), label="Hatch distance", unit="µm", min=0.001, step=0.05, decimals=3,
        section="Slicer", help="Distance of the hatch lines (hatch_spacing_um); must be > 0.")
    slice_size_um: Optional[float] = ui_field(
        None, metadata=_key("slice_size"), label="Slice distance", unit="µm", min=0.001, step=0.05, decimals=3,
        section="Slicer", help="Distance of the slice planes (layer_height_um); must be > 0.")
    hatch_strategy: Optional[str] = ui_field(
        None, metadata=_key("hatch_strategy"), label="Hatch strategy",
        choices=("alternating", "linear_x", "linear_y", "cross", "concentric"), section="Slicer")
    hatch_angle_deg: Optional[float] = ui_field(
        None, metadata=_key("hatch_angle_deg"), label="Hatch angle", unit="deg", min=-180.0, max=180.0, step=5.0,
        decimals=1, section="Slicer", help="Base hatch direction; 0 = along x.")
    contour_offset_um: Optional[float] = ui_field(
        None, metadata=_key("contour_offset_um"), label="Contour offset", unit="µm", step=0.05, decimals=3,
        section="Slicer", advanced=True)
    num_contour_lines: Optional[int] = ui_field(
        None, metadata=_key("num_contour_lines"), label="Contour lines", min=0, step=1, section="Slicer",
        advanced=True)
    spacing_mode: Optional[str] = ui_field(
        None, metadata=_key("spacing_mode"), label="Spacing with voxel data",
        choices=("voxel_overlap", "static_hatching"), section="Slicer", advanced=True)
    voxel_overlap: Optional[float] = ui_field(
        None, metadata=_key("voxel_overlap"), label="Voxel overlap", min=0.0, max=0.95, step=0.05, decimals=2,
        section="Slicer", advanced=True, help="Overlap ratio of neighbouring lines and layers, in [0, 1).")
    unit: Optional[str] = ui_field(
        None, metadata=_key("unit"), label="Unit of the source", choices=("nm", "um", "mm", "cm", "m"),
        section="Slicer")
    pixel_size: Optional[float] = ui_field(
        None, metadata=_key("pixel_size"), label="Pixel size (in the source unit)", min=0.0, section="Slicer",
        help="Height maps only.")
    base_height: Optional[float] = ui_field(
        None, metadata=_key("base_height"), label="Base height (in the source unit)", min=0.0, section="Slicer",
        advanced=True, help="Height maps only.")
    extra: dict = ui_field(default_factory=dict, label="Other arguments", section="Slicer", advanced=True)
