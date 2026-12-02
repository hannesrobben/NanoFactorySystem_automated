"""UI metadata of the configuration dataclasses and the typed settings fronts (T186, GUI-E4)."""
import dataclasses
import importlib.util
import typing
from pathlib import Path

import pytest

from nanofactorysystem.aerobasic.slicer import hatching
from nanofactorysystem.aerobasic.slicer.parameters import LaserParameters, SlicingParameters
from nanofactorysystem.devices.coordinate_system import Point2D
from nanofactorysystem.experiment_spec import (CornerSpec, ExperimentSpec, StructureSpec, default_sys_args)
from nanofactorysystem.measurement.recipe import MODES, DhmRecipe
from nanofactorysystem.settings_fronts import (AttenuatorSettings, CameraSettings, FocusSettings, LayerSettings,
                                               SampleSettings, SlicerOptions, SystemSettings)
from nanofactorysystem.substrate_plan import SubstrateSpec
from nanofactorysystem.ui_meta import UI_KEYS, UNIT_SUFFIXES, field_ui, ui, ui_field

MAINS = Path(__file__).parents[1] / "mains"

#: Every class a GUI form is generated from.
CLASSES = [CornerSpec, ExperimentSpec, StructureSpec, SubstrateSpec, SlicingParameters, LaserParameters, DhmRecipe,
           CameraSettings, AttenuatorSettings, SampleSettings, FocusSettings, LayerSettings, SlicerOptions,
           SystemSettings]

#: Fields with a unit whose name has no unit suffix (kept for compatibility; the unit is in the metadata).
UNIT_NAME_EXCEPTIONS = {
    (ExperimentSpec, "center"),        # Point2D in stage µm, public name since T51
    (SubstrateSpec, "resin_edges"),    # list of (x, y) in stage µm, public name since T62
}

#: Numeric fields without a unit: counts, ratios, grey values, flags and values in a mixed or source unit.
UNITLESS = {
    (ExperimentSpec, "grid"), (ExperimentSpec, "n_mid_points"), (StructureSpec, "repeat"), (SlicingParameters, "num_contour_lines"),
    (SlicingParameters, "voxel_overlap"), (DhmRecipe, "n_frames"), (CameraSettings, "exposure_auto"),
    (CameraSettings, "gain"), (CameraSettings, "gain_auto"), (FocusSettings, "min_circularity"),
    (FocusSettings, "exposure_value"), (SlicerOptions, "velocity"), (SlicerOptions, "num_contour_lines"),
    (SlicerOptions, "voxel_overlap"), (SlicerOptions, "pixel_size"), (SlicerOptions, "base_height"),
}

#: Minimal constructor arguments of the classes with required fields.
REQUIRED = {
    ExperimentSpec: dict(name="t", objective="Zeiss 63x", center=Point2D(0.0, 0.0), grid=(1, 1)),
    StructureSpec: dict(name="s"),
    SubstrateSpec: dict(user="u", objective="Zeiss 63x", resin_edges=[[0, 0], [1, 1]]),
}

#: Classes whose constructor validates values (ranges are checked against it).
VALIDATED = [SlicingParameters, LaserParameters, DhmRecipe]


def _numeric(cls, name: str) -> bool:
    hint = typing.get_type_hints(cls)[name]
    args = [a for a in typing.get_args(hint) if a is not type(None)] or [hint]
    return any(a in (int, float) for a in args)


def _fields(classes=CLASSES):
    for cls in classes:
        for f in dataclasses.fields(cls):
            yield cls, f


def test_ui_rejects_unknown_keys_units_and_inverted_ranges():
    with pytest.raises(ValueError, match="Unknown UI metadata"):
        ui(label="x", colour="red")
    with pytest.raises(ValueError, match="Unknown unit"):
        ui(unit="inch")
    with pytest.raises(ValueError, match="min"):
        ui(min=2, max=1)
    assert ui(choices=["a", "b"]) == {"ui": {"choices": ("a", "b")}}


def test_ui_field_keeps_defaults_and_other_metadata():
    @dataclasses.dataclass
    class Example:
        width_um: float = ui_field(1.0, metadata={"other": 1}, unit="µm")
        items: list = ui_field(default_factory=list, label="Items")

    assert Example().width_um == 1.0 and Example().items == []
    assert dataclasses.fields(Example)[0].metadata["other"] == 1
    assert field_ui(Example) == {"width_um": {"unit": "µm"}, "items": {"label": "Items"}}


@pytest.mark.parametrize("cls", CLASSES, ids=lambda c: c.__name__)
def test_every_field_has_a_label_and_only_known_keys(cls):
    for name, meta in field_ui(cls).items():
        assert meta.get("label"), f"{cls.__name__}.{name} has no label"
        assert set(meta) <= set(UI_KEYS)


def test_unit_suffix_in_every_field_name():
    for cls, f in _fields():
        unit = f.metadata.get("ui", {}).get("unit")
        if unit is not None and (cls, f.name) not in UNIT_NAME_EXCEPTIONS:
            assert f.name.endswith(UNIT_SUFFIXES[unit]), f"{cls.__name__}.{f.name} lacks the suffix of {unit}"


def test_numeric_fields_name_their_unit_or_are_listed_unitless():
    by_suffix = sorted(UNIT_SUFFIXES.items(), key=lambda item: -len(item[1]))
    for cls, f in _fields():
        if not _numeric(cls, f.name):
            continue
        unit = f.metadata.get("ui", {}).get("unit")
        if (cls, f.name) in UNITLESS:
            assert unit is None, f"{cls.__name__}.{f.name} is listed as unitless but has unit {unit}"
            continue
        assert unit is not None, f"numeric field {cls.__name__}.{f.name} has no unit and is not listed as unitless"
        expected = next(u for u, suffix in by_suffix if f.name.endswith(suffix))
        assert unit == expected, f"{cls.__name__}.{f.name}: unit {unit} does not match the name"


def test_defaults_lie_inside_the_ranges():
    for cls, f in _fields():
        meta = f.metadata.get("ui", {})
        if f.default is dataclasses.MISSING or f.default is None or not isinstance(f.default, (int, float)):
            continue
        if "min" in meta:
            assert f.default >= meta["min"], f"{cls.__name__}.{f.name}"
        if "max" in meta:
            assert f.default <= meta["max"], f"{cls.__name__}.{f.name}"
        if "choices" in meta:
            assert f.default in meta["choices"], f"{cls.__name__}.{f.name}"


@pytest.mark.parametrize("cls", VALIDATED, ids=lambda c: c.__name__)
def test_range_limits_and_choices_pass_the_validation(cls):
    for name, meta in field_ui(cls).items():
        for key in ("min", "max"):
            if key in meta:
                cls(**{name: meta[key]})
        for choice in meta.get("choices", ()):
            if name == "products":
                cls(products=[choice])
            else:
                cls(**{name: choice})


@pytest.mark.parametrize("cls, name, value", [
    (SlicingParameters, "layer_height_um", 0.0),
    (SlicingParameters, "hatch_spacing_um", 0.0),
    (SlicingParameters, "num_contour_lines", -1),
    (SlicingParameters, "voxel_height_um", -0.1),
    (SlicingParameters, "voxel_overlap", 1.0),
    (SlicingParameters, "spacing_mode", "other"),
    (DhmRecipe, "n_frames", 0),
    (DhmRecipe, "mode", "other"),
    (DhmRecipe, "unavailable", "other"),
])
def test_values_outside_the_metadata_are_refused_by_the_validation(cls, name, value):
    meta = field_ui(cls)[name]
    if "choices" in meta:
        assert value not in meta["choices"]
    else:
        assert value < meta.get("min", float("-inf")) or value > meta.get("max", float("inf"))
    with pytest.raises(ValueError):
        cls(**{name: value})


def test_choices_agree_with_the_code():
    assert field_ui(DhmRecipe)["mode"]["choices"] == MODES
    assert set(field_ui(SlicingParameters)["hatch_strategy"]["choices"]) == set(hatching.available_strategies())
    assert field_ui(SlicerOptions)["hatch_strategy"]["choices"] == field_ui(SlicingParameters)["hatch_strategy"]["choices"]


@pytest.mark.parametrize("cls", list(REQUIRED), ids=lambda c: c.__name__)
def test_metadata_changes_no_construction(cls):
    obj = cls(**REQUIRED[cls])
    for f in dataclasses.fields(cls):
        if f.name not in REQUIRED[cls]:
            expected = f.default if f.default is not dataclasses.MISSING else f.default_factory()
            assert getattr(obj, f.name) == expected


# --------------------------------------------------------------------------- typed fronts

def test_system_settings_round_trip_and_typed_names():
    sys_args = default_sys_args()
    sys_args["camera"] = {"ExposureTime": 15000, "Gain": 2, "Unknown": "kept"}
    sys_args["controller"] = {"zMax": 25000.0}
    front = SystemSettings.from_sys_args(sys_args)
    assert front.layer.dz_fine_default_um == 25.0 and front.layer.laser_power_mw == 0.7
    assert front.sample.substrate_thickness_um == 700.0
    assert front.focus.offset_focus_detection_px == [120, -80]
    assert front.camera.exposure_time_us == 15000 and front.camera.extra == {"Unknown": "kept"}
    assert front.extra == {"plane": {}, "controller": {"zMax": 25000.0}}
    assert front.to_sys_args() == sys_args
    front.camera.exposure_time_us = 12000
    assert front.to_sys_args()["camera"]["ExposureTime"] == 12000
    assert sys_args["camera"]["ExposureTime"] == 15000  # the input is not changed


def test_fronts_never_add_defaults():
    assert SystemSettings.from_sys_args({}).to_sys_args() == {}
    assert SystemSettings.from_sys_args(None).to_sys_args() == {}
    assert SystemSettings.from_sys_args({"layer": {}}).to_sys_args() == {"layer": {}}
    assert SlicerOptions.from_dict({}).to_dict() == {}


def test_slicer_options_round_trip():
    slicer = {"velocity": 5, "hatch_size": 0.1, "slice_size": 0.2, "pixel_size": 1.0, "unit": "um",
              "power_map": None, "optimize": True}
    front = SlicerOptions.from_dict(slicer)
    assert front.hatch_size_um == 0.1 and front.slice_size_um == 0.2 and front.unit == "um"
    assert front.extra == {"power_map": None, "optimize": True}
    assert front.to_dict() == slicer


def _load(name, relative, monkeypatch):
    monkeypatch.syspath_prepend(str(MAINS))  # the scripts import Experiments.… from mains/
    spec = importlib.util.spec_from_file_location(name, MAINS / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _example_specs(monkeypatch):
    default = _load("default_experiment", "Experiments/default_experiment.py", monkeypatch)
    chain = _load("chain_rectangle_doe_lens", "Experiments/chain_rectangle_doe_lens.py", monkeypatch)
    return [default.experiment_spec()] + [chain.experiment_spec(kind) for kind in ("rectangle", "doe", "lens")]


def test_example_specs_round_trip(monkeypatch, test_config, tmp_path):
    """ Stored spec files stay readable, and the fronts reproduce every free dict of the examples. """

    for spec in _example_specs(monkeypatch):
        stored = spec.to_json(tmp_path / spec.name)
        assert ExperimentSpec.from_json(stored, tmp_path / spec.name).to_json(tmp_path / f"{spec.name}_2") == stored
        assert SystemSettings.from_sys_args(spec.sys_args).to_sys_args() == spec.sys_args
        for structure in spec.structures:
            assert SlicerOptions.from_dict(structure.slicer).to_dict() == structure.slicer
