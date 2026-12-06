# Stitched IFOV_off structures larger than the field of view (T201)

Status: approved 2026-12-05 (maintainer). The decisions in §10 win over the proposals in §3–§5 where they differ (S2, S5, S6).

Implementation (2026-12-05): T202 `nanofactorysystem/stitching/galvo_calibration.py`; T203 V1 for height-function
structures (`stitching/tiling.py`, `StructureType.STITCHING` in `experiment.py`). At a restart the current
calibration file is loaded and compared with the snapshot (S6); a started structure keeps the transform its programs
were built with, so its tiles stay consistent. Open: slicer-based structures (S8, second), the layer capture after the
last tile of a z layer (§7), the time estimate per tile (§8) and the lab check (T204).

Todo: T201 (design). Follow-ups: T202 (galvo ↔ stage calibration), T203 (stitched printing), T204 (lab check).
Axis rule of 2026-12-02 applies throughout: stage coordinates, their signs, `Transform.P2D`, the galvo rotation of
`SetupIFOV`, the layout / field / tile conventions and the program generation of **existing** structures stay
exactly as they are. Everything below is opt-in for stitched structures; a structure that fits into one field is
printed byte-for-byte as today (golden programs unchanged).

## 1. Goal

A structure larger than the galvo field of view (FOV) is printed with `setup="IFOV_off"` as a grid of tiles: inside a
tile only the galvo (A / B) writes; between tiles the stage (X / Y) moves to the next tile centre while the laser gate
is off; the tiles meet without visible stitching errors (offset, rotation, scale mismatch at the borders below the
tolerance of T204).

## 2. Current state (inventory 2026-12-02)

| Item | Where | State |
|---|---|---|
| Old stitching option | `aerobasic/programs/drawings/old_to-delete/stitching.py` (frozen legacy; port, never edit) | `LargeStructureStitcher` with `LAYER_FIRST`, `TILE_FIRST`, `SNAKE_PATTERN`, overlap fraction 0–0.5, time estimate of 5 s per move; the clipping of the geometry per tile was **never implemented** (comment in `_create_tile_structure`) |
| Tile grid | `drawings/tile_manager.py` `TileManager` | `n_tiles = ceil(size / fov_use)` with `fov_use = fov × usable_fraction`; border tiles carry the remainder centred; tile (0, 0) bottom-left, i left → right, j **bottom → top** (documented convention, kept) |
| Tiled height-function structures | `drawings/height_function_structures/structures.py` | slices every tile separately, `iterate_layers(strategy="TILE_FIRST" \| "LAYER_FIRST")`, records `tile_index`, `tile_center` per program layer; the in-program stage move is commented out |
| Experiment | `experiment.py` (`stitching` branch around line 1490) | one layer program per (tile, layer); each starts with `LINEAR X<tile centre> Y<tile centre>` in mm (stage), then the galvo body. No galvo ↔ stage transform |
| Galvo rotation | `aerobasic/programs/setups.py` | `SetupIFOV` sends a fixed `GALVO ROTATION A -0.6`; `DefaultSetup` (IFOV_off) sends only `IFOV OFF`, i.e. **no compensation at all** for IFOV_off |
| Program splitting / continuation | `aerobasic/programs/split.py`, `resume_layer.py`, `experiment.py` (T125, T178, T182) | the stage `LINEAR X Y` is a body line: part 2… of a split layer and the rest program after a stop do **not** repeat it; power and feed are replayed (`_ReplayState`), the stage position is not |
| Time estimate | `time_estimate.py` | per program text; stage moves between tiles are ordinary `LINEAR` lines with the current feed |

Conclusion: the pieces exist, but (a) only height-function structures can be tiled, (b) the galvo and stage frames are
not matched, (c) a continuation inside a tile relies on the stage still being at the tile centre.

## 3. Tiling

- **Pitch and overlap.** Tile pitch `p = fov × usable_fraction` per axis (TileManager as today). The usable fraction
  keeps the written area away from the field edge, where the galvo distortion is largest. Proposal: 63x FOV 150 µm,
  usable 0.8 → pitch 120 µm; 20x FOV 500 µm, usable 0.8 → pitch 400 µm (S2).
- **Overlap region.** The geometry is cut at the **mid-line between two tile centres** (hard border): every line is
  written exactly once (no double exposure). The remaining field margin `(fov − p) / 2` per side is the reserve for the
  transform residual and for lines that end slightly behind the border (§6). Optional later: interlocking borders
  (alternating hatch ends) — not in V1 (S3).
- **Tile grid convention.** Unchanged (bottom-left origin, j bottom → top). Indices are only labels; the physical
  position of a tile is always `structure centre + tile_center_relative` in the existing stage frame.
- **Order per layer (S1).** Proposal `LAYER_FIRST` with a **snake order** of the tiles inside a layer (row by row,
  alternating direction) and the start tile alternating between layers so that the last tile of a layer is the first
  of the next (minimises moves). Reason: all tiles of a layer are written at the same z before the next layer, so the
  stitched borders grow together and the resin around a tile is not cured further ahead than its neighbour.
  `TILE_FIRST` stays selectable (fewer stage moves, but each tile is a free-standing column until its neighbours
  follow; risk of distortion at the borders).
- **Empty tiles** (no geometry in this layer) are skipped, no move.

## 4. z handling

- One z per layer for all tiles (the layer z of the structure). The substrate tilt is already applied by the
  coordinate system (plane fit) through the tile centre's x / y; each tile gets its own z offset at its centre from the
  plane — no change to the plane fit.
- Inside a tile the galvo writes at constant stage z (as today for IFOV_off). The residual tilt across one tile
  (≤ 150 µm × tilt) is printed as today for single-field structures.
- The stage move between tiles is XY only (z unchanged inside a layer). Between layers z moves as today.

## 5. Galvo ↔ stage transform

**Model.** For each objective an affine map from commanded galvo coordinates `g = (A, B)` (µm, in the units the program
writes) to the position of the written spot in the stage frame `s = (X, Y)` relative to the tile centre:

`s = M · g + t`, with `M = R(θ) · S · H` (rotation θ, scale `sx`, `sy` per axis, optional shear `h`), offset `t`.

The program must write `g = M⁻¹ · (s_target − t)` so that the spot lands at the target position `s_target` of the
structure geometry.

**Where it is applied (S4).**

| Option | How | Pro | Contra |
|---|---|---|---|
| **A (proposal)** | the program generator transforms the galvo coordinates of stitched structures with `M⁻¹`, `t` before writing them | pure software, testable on the dummy backend, visible in the program text, no controller state, no change to existing programs | the transform must be applied in one place for every structure family (§6) |
| B | `GALVO ROTATION` (and scale factors, if the A3200 offers them) on the controller | no change of the coordinates | controller state persists across programs and experiments (a forgotten reset damages the next print); only rotation; collides with the fixed `GALVO ROTATION A -0.6` of `SetupIFOV` (axis rule) |

Option A keeps every existing program unchanged (identity for non-stitched structures) and does not touch the
controller configuration. The `GALVO ROTATION A -0.6` of `SetupIFOV` stays as it is (IFOV_on only).

**Storage.** One calibration file per objective, in the pattern of the other calibrations (attenuator, voxel database):
`galvo_stage_<objective>.json` with `matrix` (2 × 2), `offset_um`, `rotation_deg`, `scale`, `shear`, `rms_residual_um`,
`max_residual_um`, `n_points`, `date`, `objective`, `source_images` (paths / UUIDs), `method` and the software version.
Path from the user configuration (`nanofactory.json`, key next to the attenuator calibration; S5).

**Rules.**
- A stitched structure without a calibration file for its objective is an **error** before program generation (no
  silent identity). An explicit `galvo_stage="identity"` is allowed for the calibration print itself (T202).
- A calibration older than a configurable age or with `rms_residual_um` above the limit is an error (limit S6;
  proposal 0.2 µm RMS, 0.5 µm max for 63x).
- The transform is stored with the structure in `experiment.h5` (snapshot), like the material snapshot.

**Measurement (T202).** A calibration print of a 2 × 2 tiling with crossing lines / verniers at the inner borders and a
grid of marks inside each tile; camera images of every tile (stage at known positions) give the mark positions in the
stage frame; a least-squares fit gives `M`, `t` and the residuals. Synthetic test images with known rotation / scale
check the fit (dummy test). The fit itself is a small numeric routine here (it is a calibration of this machine, not a
registration of products; MIRA is not needed).

**Implementation of the check (T213, 2026-12-06).** `stitching/vernier_check.py`: eight verniers at the inner
borders of a 2 × 2 tiling (per border segment one along and one across the border; main scale from one tile, vernier
scale of pitch `p (1 − 1/N)` from the neighbour, longer zero lines). Reading under the microscope `δ = k · p / N`;
from camera images: both scales resampled in stage µm with the in-situ camera fit of the calibration print (no camera
sign convention assumed), the line centres fitted in two half bands and the zero position extrapolated to the border
(a rotated print tilts the lines). The identity print is the "before" value of T204, the calibrated print the "after"
value; lab script `mains/lab_checks/galvo_stage_check.py`.

## 6. Structure families and program sources

| Family | Tiling in V1 | How |
|---|---|---|
| Height-function structures (`height_function_structures`) | **yes** (first) | already sliced per tile; add the transform and the hard border |
| Slicer-based structures (STL / PNG, `aerobasic/slicer`, toolpath jobs) | **yes** (second) | clip the toolpath of each layer with the tile polygon (shapely, already a dependency); hatch lines cut at the border, contours split into open paths; each piece keeps its feed / power |
| Basic drawings (`lines`, rectangles, corners, QR codes) | no | must fit into one field; a structure that does not fit is an error (as today) |
| Parameter-test fields, PTD-01 | no | designed per field |

Clipping rules: a path piece shorter than a minimum length (proposal 0.5 µm) is dropped; a hatch line is cut exactly
at the border (no extension into the neighbour); laser on / off at the cut follows the existing segment rules
(`LaserSegments`).

**Slicer structures (T214, maintainer decision 2026-12-06).** Whatever the input (PNG height map, STL or other
mesh), a grid whose cell is the printable field (S2: with or without the DHM) is laid over the sliced structure; every
layer is cut at the grid lines and printed tile after tile (layer first, snake). Implementation
`stitching/slicer_tiles.py`: one program per non-empty (layer, tile) with the tile move in its header, because the
splitter and the layer continuation repeat only the header (a single file per layer with stage moves in its body
would continue at the wrong tile after a split or an error); the print order is the same.

## 7. Program splitting, continuation and restart

- **One program layer = one (tile, layer).** The experiment keeps counting `layer_id` over program layers (as the
  height-function path does now) and stores `tile_index`, `tile_center_mm`, `layer_in_tile` per layer in the progress
  records, so the GUI and the restart can name a tile.
- **Stage position must be replayed.** The tile move `LINEAR X Y` is a body line today. For stitched structures it
  moves into the **header** of the layer program (a dedicated `' tile move` block between header and body, followed by
  `WAIT MOVEDONE` and a settle dwell), so that every part of a split layer and every rest program after a stop
  (T178) and every restart (T182) moves the stage to the tile centre before the galvo continues. Alternative:
  extend `_ReplayState` with the last stage X / Y. Proposal: header block (simpler, visible). This applies only to
  stitched structures; the single-field structure centre move stays as it is (golden programs unchanged).
- **Settle time.** After the move `WAIT MOVEDONE` and a dwell (proposal 0.2 s, S7) before the first galvo line.
- **Laser.** The gate is off during the move (`GALVO LASEROVERRIDE A OFF` as in `create_move_tile_program`; the body
  sets it to AUTO again).
- **Captures / DHM (operating modes).** With `LAYER_FIRST` the layer capture (`measure(phase="layer")`) runs after the
  **last tile** of a z layer, not after every tile; with `TILE_FIRST` after every tile-layer. Captures need the stage
  at the structure (or tile) centre: the capture position is the structure centre as today.

## 8. Time estimate

`estimate = Σ program bodies (as today) + n_moves × (move time + settle)`, move time from distance and the stage
rapid speed / acceleration (`time_estimate.py` already handles `LINEAR` lines; the settle dwell is a `DWELL` line, also
already estimated). For `LAYER_FIRST`: `n_moves ≈ n_layers × (n_tiles − 1) + (n_layers − 1)` (snake order: no return
move). The estimate of a stitched structure is shown per tile and in total before printing (T187 progress later).

## 9. Implementation plan (follow-ups)

1. **T202** calibration: calibration-file schema and loader, the calibration program (2 × 2 crossing lines, verniers,
   mark grid; `galvo_stage="identity"`), the fit with synthetic-image test, lab print and evaluation.
2. **T203** printing: transform in one function `apply_galvo_stage(points, calibration)` used by both families;
   hard-border clipping for slicer toolpaths; tile-move header block; `LAYER_FIRST` snake order; progress records
   with the tile; time estimate; dummy dry run of a 3 × 2 stitched structure (program text checked: every part and
   every rest program starts with the tile move); golden programs of existing structures unchanged.
3. **T204** lab check: stitched test structure (2 × 2 and 3 × 3, 63x and 20x), border offsets measured in camera /
   SEM images, compared with the calibration residual.

Tests (dummy backend, no hardware): transform round trip (`M⁻¹` then `M` = identity within 1e-9); clipping keeps the
total path length within 1e-6 µm and writes no segment twice; split / rest programs of a stitched layer start with
the tile move; missing calibration is an error; existing golden programs unchanged.

## 10. Decisions for the maintainer

Decided by the maintainer on 2026-12-05 (column "Decision").

| ID | Question | Proposal | Decision |
|---|---|---|---|
| S1 | Order: `LAYER_FIRST` with snake order, or `TILE_FIRST`? | `LAYER_FIRST` + snake, `TILE_FIRST` selectable | as proposed |
| S2 | Usable fraction of the field per objective | 0.8 (63x pitch 120 µm, 20x pitch 400 µm) | with the DHM the tile is bounded by the DHM field of view: 63x at most 70 × 70 µm (DHM FOV ≈ 85 µm); other objectives with the same ratio (≈ 0.82 × DHM FOV, 20x ≈ 220 µm, `unverified` until the DHM FOV is measured); without the DHM up to 0.95 of the objective FOV; objective and DHM FOV are configuration parameters |
| S3 | Border: hard mid-line cut (no double exposure) or a small overlap with double exposure / interlocking | hard cut in V1 | as proposed |
| S4 | Transform in the program generator (option A) or on the controller (`GALVO ROTATION`, option B) | A | as proposed (A) |
| S5 | Location of the calibration file | next to the attenuator calibration, path in `nanofactory.json` | as proposed; the calibration is automated: program prints a differential point grid (stage grid and galvo grid in one camera field) plus a 2 × 2 vernier tiling, camera capture after the print, affine least-squares fit writes the file, loadable as the IFOV_off stitching setting |
| S6 | Limits for the calibration residual and its maximum age | 0.2 µm RMS / 0.5 µm max (63x), 30 days | the current file is loaded at every experiment start and restart and snapshotted in `experiment.h5`; residual and age limits only warn |
| S7 | Settle dwell after a tile move | 0.2 s (checked in T204) | as proposed |
| S8 | Structure families in V1 | height-function structures, then slicer-based; basic drawings never tiled | as proposed |
