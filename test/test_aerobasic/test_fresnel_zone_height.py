"""Fresnel lens zone height from wavelength and index contrast (T190, D11 of the review of 2026-12-02)."""
import warnings

import numpy as np
import pytest

from nanofactorysystem.aerobasic.programs.drawings.height_function_structures.height_functions import (
    HeightFunctions, fresnel_zone_height)

WAVELENGTH_UM = 0.675
N_STRUCTURE = 1.52   # SZ2080 cured (G7 / T108)
N_SURROUND = 1.0     # developed, in air
FOCAL_UM = 500.0


def phase_of(height_um):
    return 2 * np.pi * (N_STRUCTURE - N_SURROUND) * height_um / WAVELENGTH_UM


def test_zone_height():
    assert fresnel_zone_height(WAVELENGTH_UM, N_STRUCTURE, N_SURROUND) == pytest.approx(WAVELENGTH_UM / 0.52)
    with pytest.raises(ValueError, match="larger"):
        fresnel_zone_height(WAVELENGTH_UM, 1.0, 1.52)


def test_phase_step_is_two_pi_at_every_zone_boundary():
    f = HeightFunctions.fresnel_lens_from_index(FOCAL_UM, WAVELENGTH_UM, N_STRUCTURE, N_SURROUND)
    k = np.arange(1, 30)
    r_boundary = np.sqrt(2 * k * WAVELENGTH_UM * FOCAL_UM)      # π r² / (λ f) = 2π k
    eps = 1e-9 * r_boundary
    inside = f(r_boundary - eps, np.zeros_like(r_boundary))      # just before the wrap: top of the zone
    outside = f(r_boundary + eps, np.zeros_like(r_boundary))     # just after: start of the next zone
    step = phase_of(inside) - phase_of(outside)
    assert np.all(np.abs(step - 2 * np.pi) < 1e-6)


def test_old_signature_keeps_working_and_warns_on_a_wrong_height():
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        HeightFunctions.fresnel_lens(FOCAL_UM, WAVELENGTH_UM, 1.0)  # no indices: no check, as before
        HeightFunctions.fresnel_lens(FOCAL_UM, WAVELENGTH_UM, WAVELENGTH_UM / 0.52 * 1.005,
                                     n_structure=N_STRUCTURE, n_surround=N_SURROUND)  # within 1 %
    with pytest.warns(UserWarning, match=r"zone height 1 differs from .* = 1\.298"):
        HeightFunctions.fresnel_lens(FOCAL_UM, WAVELENGTH_UM, 1.0, n_structure=N_STRUCTURE, n_surround=N_SURROUND)


def test_structure_derives_the_height_and_round_trips():
    from nanofactorysystem.aerobasic.programs.drawings.height_function_structures.structures import FresnelLens
    from nanofactorysystem.devices.coordinate_system import Point3D

    process = dict(hatch_size=0.5, slice_size=0.2, velocity=1000, acceleration=500)
    lens = FresnelLens(Point3D(0, 0, 0), 50, 50, FOCAL_UM, WAVELENGTH_UM, n_structure=N_STRUCTURE,
                       n_surround=N_SURROUND, **process)
    assert lens.height == pytest.approx(WAVELENGTH_UM / 0.52)
    # the indices are part of the stored constructor arguments; the JSON form rebuilds the lens (T208)
    args = lens._init_args()
    assert args["n_structure"] == N_STRUCTURE and args["n_surround"] == N_SURROUND
    assert args["height"] == pytest.approx(lens.height)
    from nanofactorysystem.aerobasic.programs.drawings.base import structure_from_json
    rebuilt = structure_from_json(lens.to_json())
    assert (rebuilt.height, rebuilt.n_structure, rebuilt.n_surround) == (lens.height, N_STRUCTURE, N_SURROUND)
    with pytest.raises(ValueError, match="height or both"):
        FresnelLens(Point3D(0, 0, 0), 50, 50, FOCAL_UM, WAVELENGTH_UM, **process)
