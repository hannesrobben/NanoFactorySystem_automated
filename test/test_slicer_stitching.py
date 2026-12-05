""" Stitched IFOV_off printing of slicer structures (T214): FOV grid, hard cut, tile programs, dry run. """

import re
from pathlib import Path

import numpy as np
import pytest

from nanofactorysystem.aerobasic.slicer.toolpath import PathElement
from nanofactorysystem.devices.coordinate_system import Point3D, Unit
from nanofactorysystem.experiment import StructureType
from nanofactorysystem.stitching.slicer_tiles import StitchedSlicerStructure, clip_paths, tile_grid
from nanofactorysystem.stitching.tiling import GalvoStageCoordinateSystem

from test_experiment import make_experiment


def test_grid_covers_the_footprint_centred():
    tiles, shape = tile_grid((-50, -30, 50, 30), 40.0)
    assert shape == (3, 2) and len(tiles) == 6
    centres = {t.tile_index: t.tile_center for t in tiles}
    assert centres[(0, 0)] == pytest.approx((-40.0, -20.0)) and centres[(2, 1)] == pytest.approx((40.0, 20.0))
    assert tile_grid((0, 0, 40, 40), 40.0)[1] == (1, 1)  # exact multiple: no empty extra tile


def _element(points, closed=False, **kw):
    pts = np.asarray(points, float)
    return PathElement(np.column_stack([pts, np.zeros(len(pts))]), closed=closed, **kw)


def test_clipping_keeps_the_path_length_and_writes_nothing_twice():
    tiles, shape = tile_grid((-40, -40, 40, 40), 40.0)  # 2 × 2, inner borders x = 0, y = 0
    elements = [
        _element([(-35, -10), (35, 12)]),                       # crosses x = 0
        _element([(-30, -30), (30, -30), (30, 30)]),            # polyline across both borders
        _element([(-10, -10), (10, -10), (10, 10), (-10, 10)], closed=True),  # ring around the centre
        _element([(0, -35), (0, 35)]),                          # lies on the inner border x = 0
        _element([(-35, 0), (-5, 0)], power_mw=0.9),            # lies on y = 0, keeps its power
    ]
    total = sum(np.linalg.norm(np.diff(np.vstack([e.points[:, :2], e.points[:1, :2]] if e.closed
                                                 else [e.points[:, :2]]), axis=0), axis=1).sum() for e in elements)
    clipped = clip_paths(elements, tiles, shape)
    pieces = [(index, p) for index, items in clipped.items() for p in items]
    length = sum(np.linalg.norm(np.diff(p.points, axis=0), axis=1).sum() for _, p in pieces)
    assert length == pytest.approx(total, abs=1e-6)
    bounds = {t.tile_index: t.bounds for t in tiles}
    for index, piece in pieces:
        x0, y0, x1, y1 = bounds[index]
        assert np.all(piece.points[:, 0] >= x0 - 1e-9) and np.all(piece.points[:, 0] <= x1 + 1e-9)
        assert np.all(piece.points[:, 1] >= y0 - 1e-9) and np.all(piece.points[:, 1] <= y1 + 1e-9)
    on_border = [(i, p) for i, p in pieces if np.allclose(p.points[:, 0], 0.0)]
    assert sorted(i for i, _ in on_border) == [(1, 0), (1, 1)]  # the right tiles own x = 0 (lower border)
    assert {p.power_mw for _, p in pieces if np.allclose(p.points[:, 1], 0.0)} == {0.9}


def _height_map(size_px=100, height_um=1.0):
    data = np.zeros((size_px, size_px))
    data[10:-10, 10:-10] = height_um
    return data


def _slicer(**kw):
    from nanofactorysystem.aerobasic.programs.drawings.model3d import Model3D_Slicer

    arguments = dict(source=_height_map(), unit="um", pixel_size=1.0, velocity=1000, power=0.5, hatch_size=2.0,
                     slice_size=0.5, objective="Zeiss 20x", run_preprocess=False)
    arguments.update(kw)
    return Model3D_Slicer(Point3D(0, 0, -1), **arguments)


def test_tile_programs_stay_in_their_field_in_layer_first_snake_order():
    structure = StitchedSlicerStructure(_slicer(), tile_um=35.0)
    system = GalvoStageCoordinateSystem(None, z_function=20000.0, unit=Unit.um)
    programs = list(structure.iterate_layers(system))
    infos = [structure.get_tile_info_for_layer(i) for i in range(len(programs))]
    assert {tuple(i["tile_index"]) for i in infos} == {(0, 0), (1, 0), (2, 0), (0, 1), (1, 1), (2, 1),
                                                       (0, 2), (1, 2), (2, 2)}
    layers = [i["layer_idx_in_tile"] for i in infos]
    assert layers == sorted(layers)  # all tiles of a layer before the next layer (S1)
    first = [tuple(i["tile_index"]) for i in infos if i["layer_idx_in_tile"] == layers[0]]
    assert first[:3] == [(0, 0), (1, 0), (2, 0)] and first[3:6] == [(2, 1), (1, 1), (0, 1)]  # snake
    second = [tuple(i["tile_index"]) for i in infos if i["layer_idx_in_tile"] == layers[0] + 1]
    assert second == first[::-1]  # the next layer starts where the last one ended
    for program in programs:
        for line in (str(l) for l in program.lines):
            for value in re.findall(r"(?<![A-Z])[AB](-?\d+\.\d+)", line):
                assert abs(float(value)) <= 0.0175 + 1e-9  # ±17.5 µm = half a tile, in mm


def test_structure_without_a_tile_size_takes_the_s2_limit():
    structure = StitchedSlicerStructure(_slicer())
    with pytest.raises(ValueError, match="not resolved"):
        structure.fov_size
    assert structure.resolve_tile_size("Zeiss 63x", dhm=True) == pytest.approx(70.0)
    assert StitchedSlicerStructure(_slicer()).resolve_tile_size("Zeiss 63x", dhm=False) == pytest.approx(142.5)


def test_spec_wraps_a_stitched_slicer_structure():
    from nanofactorysystem.experiment_spec import ProgramSource, StructureSpec

    spec = StructureSpec("lens", height_data=_height_map(), structure_type=StructureType.STITCHING,
                         slicer={"unit": "um", "pixel_size": 1.0, "velocity": 1000, "power": 0.5, "hatch_size": 2.0,
                                 "slice_size": 0.5})
    structure = spec.drawable(ProgramSource.SLICER, "Zeiss 20x")
    assert isinstance(structure, StitchedSlicerStructure) and structure.tile_um is None
    assert spec.type_for(ProgramSource.SLICER) == StructureType.STITCHING


def _code(path):
    return [l.strip() for l in Path(path).read_text().splitlines() if l.strip() and not l.strip().startswith("'")]


def test_stitched_slicer_structure_is_printed_tile_by_tile(test_config, dummy_backend, no_sleep, tmp_path):
    from nanofactorysystem.aerobasic.programs.split import plan_split, split_lines

    path = tmp_path / "experiment"
    path.mkdir()
    with make_experiment(path, dummy_backend, galvo_calibration="identity") as experiment:
        experiment.plane_fit(plane=dummy_backend.world.sample.plane())
        experiment.add_structure(StructureType.STITCHING, "slab", axes="ABZ", power=0.5,
                                 structure=StitchedSlicerStructure(_slicer(), tile_um=35.0))
        experiment.build_programs()
        config = experiment.structure_configs[0]
        tiles = experiment.store.read_galvo_stage()["slab"]["tiles"]
        assert len(config["layer_files"]) == len(tiles) > 9
        for file, tile in zip(config["layer_files"], tiles):
            lines = _code(file)
            x, _ = tile["tile_center_mm"]
            assert lines[0].startswith("LINEAR X") and f"X{x:.10f}"[:9] in lines[0].replace(" ", "")
            assert lines[1] == "WAIT MOVEDONE X Y" and lines[2] == "DWELL 0.200"
            assert not any(l.startswith("LINEAR X") for l in lines[3:])  # the galvo writes, the stage stays
        # a tile program can be split: every part repeats the tile move
        lines = Path(config["layer_files"][0]).read_text().splitlines()
        parts = split_lines(lines, max_lines=plan_split(lines).header_end + 30)
        assert len(parts) > 1 and all(any(l.strip() == "WAIT MOVEDONE X Y" for l in part) for part in parts)
        experiment.print_experiment()
        assert experiment.store.read().structures[-1].status == "printed"


def test_tile_above_the_s2_limit_is_refused(test_config, dummy_backend, no_sleep, tmp_path):
    path = tmp_path / "experiment"
    path.mkdir()
    with make_experiment(path, dummy_backend, galvo_calibration="identity") as experiment:
        experiment.plane_fit(plane=dummy_backend.world.sample.plane())
        experiment.add_structure(StructureType.STITCHING, "slab", axes="ABZ", power=0.5,
                                 structure=StitchedSlicerStructure(_slicer(), tile_um=600.0))
        with pytest.raises(ValueError, match="exceeds"):
            experiment.build_programs()
