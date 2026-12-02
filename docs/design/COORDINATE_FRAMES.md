# Coordinate frames — existing conventions (T183)

Status: draft 2026-12-02 (waits for the lab check of T183 and the approval of the maintainer)

This document describes the coordinate conventions **as they are in the code today**. It changes nothing: no
code, constant, transform or golden file was changed for it (axis rule of the maintainer, 2026-12-02: stage
coordinates, their signs, `Transform.P2D`, the galvo rotation, the layout / field / tile conventions and the
program generation stay as they are). §4 proposes named frames **for a later decision only**. Any change of a
convention is a separate todo after an explicit decision of the maintainer.

Sources of the review: `Code/Output_Software/40_Offene_Entscheidungen.md` E5 / E11, decision GUI-E11
(provisional), future todo F44 (camera orientation).

## 1. Machine axes

| Item | Convention | Where |
|---|---|---|
| Stage axes | `X`, `Y`, `Z` of the Aerotech controller; AeroBasic programs write mm (`Unit.mm`), the experiment computes in µm and converts with `Unit.um` | `devices/coordinate_system.py` (`CoordinateSystem.convert`, `Unit`) |
| z sign | **positive z points downwards** (z grows into the substrate side, away from the objective) | `DropDirection` docstring; `tools.layer.Layer` / `tools.detector.Scanner` keep the focus range with the highest z |
| Galvo axes | `A` (with x) and `B` (with y) of the IFOV galvo scanner; galvo coordinates are relative to the stage position: `CoordinateSystem(offset = −structure offset)`, `axis_mapping = {"X": "A", "Y": "B"}` | `Experiment._build_programs` (printing axes `ABZ`) |
| Galvo rotation | the galvo axis A is tilted against the stage; it is compensated by `GALVO ROTATION A -0.6` in the IFOV setup and by `COMPENSATE_GALVO_ROTATION(SingleAxis.A)` in IFOV structures (B is not compensated) | `aerobasic/programs/setups.py`, `drawings/base.py`, `lines.py`, `model3d.py`, `testprint/power_switch.py` |
| Structure frame | a structure is drawn in its own frame centred on its reference point; `CoordinateSystem.convert` adds the offset in x / y and `plane(x, y)` (or a constant) to z; the drop direction does **not** change z, only the layer order | `CoordinateSystem.convert`, `DropDirection` |

Observation of the maintainer (sketch "Production Room Top View", 2026-12-02, **to be checked**, not used
anywhere in the code): seen from above by an operator at the front, +x points to the back of the room, +y to the
right; y runs along the substrate length, x across its width; z = 0 at the top and positive downwards; the frame
is right-handed (x × y = +z, downwards).

## 2. Camera and DHM images

| Item | Convention | Where |
|---|---|---|
| Camera pixel ↔ stage | `Transform.P` maps image pixel coordinates `(px_x, px_y, 1)` **relative to the image centre** to µm: `object = stage + P · v_px`; `P2D = P[:2, :2]` in µm per pixel, `Pinv2D` the inverse. `px_x` is the image column, `px_y` the image row | `tools/transform.py` (`object_pos`, `camera_pos`, `stage_pos`) |
| Sign of the camera axes | start value `cameraPitch = [[0.2, 0], [0, −0.2]]` µm per pixel (both objectives): image column → +x, image **row → −y**. The real matrix comes from the layer / grid calibration (`update_layer`, `update_grid`) and may contain a rotation and other signs | `config.py`, `tools/layer.py` |
| Image display | images are shown and stored as arrays with row 0 at the top (image viewer, `imshow` default). With the start value above, screen up = +y and screen right = +x in the camera image | – |
| Overview mosaic | camera images are placed with `Pinv2D` around their stage positions; `Overview.origin_um` is the stage position of the centre of pixel (0, 0); the mosaic keeps the camera orientation | `overview.py` (`stitch_images`, `field_of_view_um`) |
| DHM image | **not known**. The DHM camera is a different camera; its orientation and sign against the stage axes have never been recorded | lab check (§5) |
| Contract rule X-G | at every contract boundary (DHMConnect, OffAxisHolo, MIRA): image axis 0 = y, axis 1 = x; pixel sizes and positions given as tuples are `(y, x)` in µm; MIRA converts to its internal `(x, y)` in m in one place | `docs/system/SOFTWARE_PLAN_OVERVIEW.md`, decision X-G |
| DHM messages from this package | positions are named dicts `{"x", "y", "z"}` in stage µm (`position_commanded_um`, `position_actual_um`, `planned_um` of a `GroupSpec`), so X-G does not apply to them; polygons (`occupied_um`, `polygon_um`) are lists of `[y, x]` vertices in stage µm (X-G). `CaptureContext.occupied_um` is sent as `null` until T89 / T95 | `dhm_flow.py`, `measurement/plan.py` |

X-G fixes the **order** of the two components and that axis 0 of an image is called y. It does **not** say whether
image row + is stage +y or −y; that depends on the camera (above) and is open for the DHM.

## 3. Geometry in stage µm

| Item | Convention | Where |
|---|---|---|
| Resin drop / substrate | resin corners `resin_corner_bl` (smaller x and y) and `resin_corner_tr` (larger x and y); the drop centre is their middle. There is **no substrate frame**: everything is in absolute stage µm of the current mounting | `Experiment.center_point`, `resin_drop.py`, `substrate_plan.py` |
| Experiment rectangle | `grid = (rows, cols)`: rows along y, columns along x. "Top" means the **smaller y**: `rectangle_tl = centre − (w/2, h/2)`, `rectangle_tr = centre + (w/2, −h/2)`, `rectangle_bl = centre + (−w/2, h/2)`, `rectangle_br = centre + (w/2, h/2)` | `Experiment.rectangle_*`, `layout.grid_geometry`, `ExperimentLayout` |
| Cells | print order row by row from TL: index `i * cols + j`, x grows with `j`, y grows with `i` (cell 0 at the smallest x and y) | `Experiment.iter_experiment_locations`, `structure_location`, `layout.grid_geometry` |
| Corner markers | at the rectangle corners TL, TR, BR, BL; the corner shape is rotated by 0° (TL), 90° (TR), 180° (BR), 270° (BL); TL is the **double corner** (`mark=True`) that marks the orientation | `Experiment.add_corner_structures`, `corner_location`, `layout.MarkerLayout` |
| QR code | centre in the middle of the TL–TR edge (smaller y); QR matrix row `j` → y = pitch · (j − (w−1)/2), column `i` → x: **row 0 at the smaller y**, column 0 at the smaller x | `Experiment.qrcode_location`, `drawings/qr_code.py` |
| Plane-fit points | in stage µm around `rectangle_tl` | `Experiment.plane_fit_points`, `layout.ExperimentLayout.plane_fit_points_um` |
| Experiment areas on a substrate | rectangles `lower` (smaller x, y) / `upper` in stage µm | `substrate_plan.Area`, `plot_substrate` |

## 4. Local frames of structures

| Item | Convention | Where |
|---|---|---|
| Test field (`ParameterField`) | 50 × 50 µm, centred on the field, **x right, y up**; row 0 is the lowest row (smallest y); header strip at the largest y with the L mark at its left (smallest x) and the field-id bits to the right | `testprint/field.py`, design `TEST_PRINT_PTD01.md` |
| Tiles (`TileManager`) | tile (0, 0) at the bottom left (smallest x and y); i grows with x, j grows with y | `drawings/tile_manager.py` |
| Height map | pixel row 0 at **+y** (top of the image = largest y), column 0 at −x: the image is printed as an image viewer shows it under a y-up display | `drawings/height_map.py` |
| Rotations | `Point2D.rotate2D`: counter-clockwise in a y-up frame (positive angle turns +x towards +y) | `devices/coordinate_system.py` |

## 5. Figures

| Figure | Display | Where |
|---|---|---|
| `layout_figure`, `draw_layout`, `plot_substrate`, `Experiment.plot_experiment` | matplotlib defaults: **+x right, +y up**. The corners called "TL" / "TR" (smaller y) are therefore drawn at the **bottom** of these figures | `layout.py`, `substrate_plan.py`, `experiment.py` |
| Tile plots | +x right, +y up (as the tile convention) | `tile_manager.TilePlotter` |
| Camera / overview images | row 0 at the top (§2) | `overview.py`, camera live view |

## 6. Inconsistencies found (documented, not changed)

1. **"Top" means two things.** The experiment rectangle calls the smaller y "top" (TL / TR, QR code edge), the
   test field, the tiles and the height map call the larger y "top", and all figures draw +y upwards — so the
   "top" corners appear at the bottom of `layout_figure` / `plot_substrate`.
2. **Matrix rows run in opposite directions.** The QR code maps matrix row 0 to the smaller y, the height map
   maps image row 0 to the larger y. With the camera start value (row → −y), a printed height map looks upright
   in the camera image and a printed QR code looks mirrored top to bottom (to be confirmed in the lab, §8).
3. **No substrate frame.** Layouts, overview images and DHM positions are in absolute stage µm of one mounting; a
   substrate that is taken off and put back has no common frame, and relative coordinates cannot be exported
   consistently.
4. **Drop direction vs. inspection.** A print with the drop facing DOWN is seen from the other side than in the
   SEM / confocal, where the sample lies the right way up; the image there is mirrored against the stage frame.
   Which axis flips has not been recorded.
5. **Camera and DHM orientation** against the stage axes are not documented (F44).

## 7. Proposal for a later decision (not implemented)

Named frames, each with a stated origin, unit and handedness, and one transform per arrow:

```
stage ──► substrate ──► experiment ──► field / structure
                │
                └──► sample (mirror flag per drop direction)
```

- `stage`: controller axes in µm (§1); the only frame the controller sees.
- `substrate`: origin and orientation from fiducials on the substrate (e.g. the double corner of the first
  experiment or a substrate mark), so that areas survive a remount.
- `experiment`: origin at the experiment centre, axes as the stage, "row" and "column" named explicitly instead
  of "top" / "bottom".
- `field` / `structure`: the existing local frames (§4), unchanged.
- `sample`: the frame of the developed sample as SEM / confocal see it, `substrate` plus a mirror flag that depends
  on the drop direction (which axis it flips comes from the lab check).
- Rule **"model ≠ display"**: data are always stored in one of these frames; a GUI or figure chooses its view
  (e.g. "top view from the front": screen up = +x, screen right = +y, a wish of the maintainer for later, not
  part of GUI version 0) and never stores display coordinates.

## 8. Lab check (with the maintainer)

Bundled with the lab day T167 / F44 (`_system/LAB_PC_CHECKS.md` A9.7):

1. Jog +x and +y by a known distance (e.g. 20 µm) and record the direction of the motion in the camera live image
   and in the DHM image (up / down / left / right). Note the calibrated `cameraPitch` (from `layer.zdc` or the
   experiment record).
2. Print an asymmetric marker (the L mark of the PTD header, or an experiment with corners and QR code) once with
   the drop DOWN and once with the drop UP; record how it looks in the camera, the DHM, the SEM and the confocal
   (L mark readable or mirrored; on which axis).
3. Compare the operator's view of the production room with the sketch of §1 (+x to the back, +y to the right).

Result → this document §2 / §6 and, if needed, a new todo for a convention change.
