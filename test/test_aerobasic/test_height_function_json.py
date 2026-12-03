"""Round trip of height-function structures through to_json() / structure_from_json() (T208)."""
import json
import warnings

import numpy as np
import pytest

from nanofactorysystem.aerobasic.programs.drawings.base import structure_from_json
from nanofactorysystem.aerobasic.programs.drawings.height_function_structures.structures import (
    BinaryGrating, BlazedGrating, CrossedGrating, CustomHeightFunctionStructure, FresnelLens, SinusoidalGrating,
    TriangularGrating)
from nanofactorysystem.devices.coordinate_system import Point2D, Point3D

PROCESS = dict(hatch_size=0.4, slice_size=0.15, velocity=1500, acceleration=600, hatch_angle_deg=30.0,
               alternating_hatch=False, hatch_angle_increment=45.0, fov_size=(120.0, 110.0),
               usable_fov_fraction=0.8, grid_resolution=200)

STRUCTURES = {
    "sinusoidal": lambda: SinusoidalGrating(Point3D(1.0, 2.0, -0.5), 40, 30, period=5.0, height=1.2,
                                            grating_angle_deg=10.0, phase_deg=20.0, base_height=0.3, **PROCESS),
    "binary": lambda: BinaryGrating(Point3D(0, 0, 0), 40, 40, period=4.0, height=1.0, duty_cycle=1.5,
                                    grating_angle_deg=5.0, **PROCESS),
    "blazed": lambda: BlazedGrating(Point2D(3.0, -4.0), 30, 30, period=6.0, height=0.8, phase_deg=45.0, **PROCESS),
    "triangular": lambda: TriangularGrating(Point3D(0, 0, 1.0), 30, 20, period=3.0, height=0.5, **PROCESS),
    "crossed": lambda: CrossedGrating(Point3D(0, 0, 0), 30, 30, period1=4.0, period2=5.0, height=0.7,
                                      angle1_deg=15.0, angle2_deg=100.0, base_height=0.2, **PROCESS),
    "fresnel_height": lambda: FresnelLens(Point3D(0, 0, 0), 50, 50, focal_length=300.0, wavelength=0.675,
                                          height=1.3, **PROCESS),
    "fresnel_indices": lambda: FresnelLens(Point3D(0, 0, 0), 50, 50, focal_length=300.0, wavelength=0.675,
                                           n_structure=1.52, n_surround=1.0, base_height=0.1, **PROCESS),
}


def height_on_grid(structure):
    x, y = np.meshgrid(np.linspace(-20, 20, 41), np.linspace(-15, 15, 31))
    return np.asarray(structure._create_height_function()(x, y), dtype=float)


@pytest.mark.parametrize("name", sorted(STRUCTURES))
def test_round_trip_gives_the_same_height_function(name):
    structure = STRUCTURES[name]()
    with warnings.catch_warnings():
        warnings.simplefilter("error")  # no argument may be lost
        data = json.loads(json.dumps(structure.to_json()))

    rebuilt = structure_from_json(data)

    assert type(rebuilt) is type(structure) and "__missing__" not in data
    assert data["__module__"] == type(structure).__module__ and data["number tiles"] == structure.n_tiles
    for key, value in PROCESS.items():
        assert data["__init__"][key] == (list(value) if isinstance(value, tuple) else value)
    np.testing.assert_array_equal(height_on_grid(rebuilt), height_on_grid(structure))
    assert rebuilt._get_z_range() == structure._get_z_range()
    assert rebuilt.center_point.as_tuple() == structure.center_point.as_tuple()
    assert rebuilt.base_z == structure.base_z
    assert json.loads(json.dumps(rebuilt.to_json())) == data


def test_binary_grating_keeps_the_duty_cycle_as_given():
    data = STRUCTURES["binary"]().to_json()
    assert data["__init__"]["duty_cycle"] == 1.5  # absolute width in µm; the structure normalises it to 0.375
    assert structure_from_json(data).duty_cycle == pytest.approx(0.375)


def test_custom_height_function_is_reported_as_missing():
    structure = CustomHeightFunctionStructure(Point3D(0, 0, 0), 20, 20, lambda x, y: 0 * x, 0.0, 1.0, **PROCESS)
    with pytest.warns(UserWarning, match="height_function"):
        data = structure.to_json()
    assert data["__missing__"] == ["height_function"]
    assert data["__init__"]["z_min"] == 0.0 and data["__init__"]["z_max"] == 1.0
    with pytest.raises(ValueError, match="height_function"):
        structure_from_json(data)


def test_json_written_before_t208_names_what_was_not_stored():
    data = STRUCTURES["blazed"]().to_json()
    del data["__module__"]
    data["__init__"] = {k: v for k, v in data["__init__"].items() if k not in PROCESS}  # the old form
    with pytest.raises(ValueError, match="hatch_size"):
        structure_from_json(data)
