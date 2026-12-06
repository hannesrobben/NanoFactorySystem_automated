# Work order: intensive lab day — new features and program types (T167, with T69)

Status: work order 2026-12-06 (draft for the maintainer). Lab guide and scripts follow once the questions of §3 are
answered and T148 (power switch, D9) has run. Base set of program types decided 2026-12-06 (maintainer); further
commands become new todos.

## 1 Goal

One prepared lab day that (1) closes T69 — the features of phases 1–4 and B on the real hardware — and (2) shows how
the base set of program types and commands behaves on fine structures, so that the slicer and the drawings can use
them deliberately.

## 2 Blocks of the day (about 6 h at the machine, plus SEM)

| Block | Content | Script | Time | Needs |
|---|---|---|---|---|
| A | T69: substrate plan, plane fit `CORNERS` + tilt warning, camera captures with positions, overview before / after (in focus?), power per layer, repetition, summary and time estimate, slicer block, unpack, restart after Ctrl+C | `mains/lab_checks/new_features_check.py` (exists, T68) | 1.5 h | – |
| B1 | CW / CCW arcs: full circles and quarter arcs, radius 2 / 5 / 20 µm, both directions, at one power and speed; compare the written radius and the start / end junction | `mains/lab_checks/program_types_check.py` (to write) | 1 h print | §3 questions 1–2 |
| B2 | Velocity series 0.1 / 0.2 / 0.5 / 1 / 2 / 5 mm/s on fine structures: line pairs at 0.5 / 1 / 2 µm gap, 2 µm squares with steep edges, short segments of 1–2 µm where the laser on/off timing matters | same script | 1 h print | power from LP4 |
| B3 | `GALVO LASEROVERRIDE` timing at line ends: lines with the override `ON` / `OFF` / `AUTO`, and the same line with a short dwell before the laser goes off; read overshoot / missing ends | same script | 45 min print | §3 question 3, T148 result |
| B4 | `VELOCITY ON` / `OFF` at corners: square and zig-zag paths (90° and 30° corners) with blending on and off; read corner rounding and dose spots | same script | 45 min print | §3 question 4 |
| C | Development, SEM (45° for the edges), optional confocal | – | 2–3 h (separate day) | – |

Each block of B is one experiment of one substrate chain (`run_substrate`), 63x, IFOV setup unless §3 says that arcs
need the stage axes; every grid cell carries one variant and an empty neighbour; corner markers and QR code as usual.

## 3 Questions to answer before the scripts are written (A3200 help 6.04 on the lab PC, as in T148)

1. **Arcs in IFOV mode:** do `CW` / `CCW` work on the galvo axes A / B (`CW A.. B.. R..`) inside `IFOV ON`, or only
   on the stages X / Y? Which plane must be selected (`PLANE`)? Does a full circle need two half arcs?
2. **Arc speed:** is `F` of `CW` / `CCW` the path speed (as for `LINEAR`), and does IFOV keep its fixed writing speed
   (5 mm/s for 63x) for arcs as well?
3. **`GALVO LASEROVERRIDE`:** what do `ON` / `OFF` / `AUTO` do exactly, and when does the laser gate switch relative to
   the start and end of a move (look-ahead, `LASEROVERRIDE` with `IFOV`)? Is there a documented delay parameter?
4. **`VELOCITY ON` / `OFF`:** does blending act on galvo moves in IFOV, and how does it interact with `LOOKAHEAD FAST`
   and the ramp settings of the layer header (`RAMP MODE RATE`)?
5. **Dummy controller:** `CW` / `CCW` are not simulated by `FakeA3200Transport` yet; the dry run of the script needs
   them (arc as a sequence of the end point is enough for timing; T167 adds it).

## 4 Evaluation

| Block | Measured | Method | Decision it supports |
|---|---|---|---|
| A | every checklist point of `new_features_check.py` | camera, files, unpacked folder | T69 closed or new todos `(found during T167)` |
| B1 | radius error, roundness, junction defect per radius and direction | SEM top view, fit of a circle | whether the slicer / drawings may emit arcs instead of polylines |
| B2 | line width and gap closure per speed and gap; edge steepness of the squares | SEM, width profile | speed limits for fine structures; input for the voxel fit |
| B3 | missing or extra length at the line ends per override mode and dwell | SEM, length against design | default override mode and end dwell |
| B4 | corner rounding radius and dose spot per corner angle with blending on / off | SEM | blending default for hatching and contours |

Every result goes into WORKLOG.md (working, or a new todo `(found during T167)`); B1–B4 numbers also into this file
(§5, after the lab day).

## 5 Results

(filled after the lab day)
