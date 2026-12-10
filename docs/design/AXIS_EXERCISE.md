# Axis exercise between programs (T231)

Status: design, 2026-12-10, for approval by the maintainer.

## 1. Why

When the stage runs long series of very small, short and fast moves, the axis manufacturer reports that oil
collects into a barrier that the axis must then overcome. This is the suspected cause of the `xOverCurrent`
fault. A regular large-area move spreads the oil again. The axis exercise is therefore **axis maintenance**,
not part of a structure.

## 2. Goals, non-goals, anti-goals

Goals
- A switch `AXIS_EXERCISE = True / False` at the top of an experiment script (like `POSITIONS_CONFIRMED`).
  If it is True, the experiment runs a separate exercise program **after every program part that was run
  on the controller**: after every layer, and after every part of a split layer (also with 400 000 lines).
- The exercise program: laser off, Z up 10 mm, XY circles around the start point (medium to large, radius
  at most 10 mm, clockwise and counter-clockwise), back to the start point, Z down 10 mm.
- Two standard programs: one with `RAPID` only (circles as polygons), one with `CW` / `CCW` arcs.
- A detailed lab test, with `.pgm` files that the operator can also start by hand in Motion Composer.

Non-goals
- No change of the layer program files (the maintainer does not want the moves inside them).
- No GUI control in this todo (the switch is a spec field; a check box in the Run workspace can follow).
- No exercise between helper programs (plane-fit z-line, the one-line `IFOV OFF` program).

Anti-goals (a failure even if it "works")
- The laser exposes during the exercise.
- The stage does not return exactly to its start point (X, Y, Z), so the next part prints offset.
- The exercise changes the modal state (speed, ABSOLUTE / INCREMENTAL) of the task that prints the layers.
- With the switch False, anything differs from today (programs, commands, golden files).

## 3. Constraints found in the code

- Units: programs are in mm; with `SECONDS`, F is in mm/s.
- Z: positive Z points into the substrate, away from the objective. "Lift" is **Z −10 mm** (confirmed by the
  maintainer, 2026-12-10), then **Z +10 mm** by the same amount. Nothing checks Z inside program files
  (`zMax` is checked only for immediate commands), so the exercise uses only relative moves.
- Laser: switched only with `GALVO LASEROVERRIDE A ON | OFF | AUTO`. In `AUTO` (setup IFOV_on) every
  `LINEAR` exposes; only `RAPID` stays dark. The exercise sets `OFF` explicitly before any move.
- Tasks: the layer parts run on task 1 (library loader and ASCII loader). Tasks 1 and 2 are usable on this
  controller; task 3 is inactive (`PROGRAM_LOADING.md`, 2026-11-24). Modal state (F, ABSOLUTE /
  INCREMENTAL, WAIT MODE) is per task.
- Run order: library loader `ProgramRunner.run` (`devices/aerotech/loader.py`) has one queue of all parts with
  `item_done` flags; ASCII loader `Experiment._run_layer` loops over the parts of a layer.

## 4. Approaches (the maintainer picked A)

- **A — run the exercise from the experiment after each part (picked).** A per-part callback in both runners;
  the exercise program runs on task 2 and is waited for, then the next part starts on task 1. Works with
  both loaders; DHM capture and pause / abort stay before it; costs 1–2 s of load time per exercise.
- B — put the exercise program into the queue of the library loader as an extra item. No gap, but changes
  the delicate add-ahead compile logic, works only with the library loader, and mixes with captures.
- C — write the moves into the layer files. Rejected by the maintainer.

## 5. Decided by the maintainer (2026-12-10)

- Separate program between programs, not inside them (approach A).
- After **every** program part, including every part of a split layer.
- Speed **1 mm/s** for X, Y and Z.
- Z −10 mm first, +10 mm at the end. Laser always off during the exercise.
- Not many circles: a practical compromise between time and use; the maintainer times it in the lab.
- Immersion: with the 63x objective the objective sits in immersion oil (standard); air bubbles are not
  expected to be a problem. With the 20x objective there is air. Both use the geometry of §6.1.
- **Dip-in** (objective directly in the resin, planned for the future) must be considered: until a geometry for
  it is decided, the axis exercise is **refused** for an experiment with `application = "dip_in"` (substrate
  plan), with a clear message (follow-up todo).
- **Failure of the exercise** (axis fault, e.g. `xOverCurrent`, task error or stall on task 2): the experiment
  **stops** (variant (a)). The message and the record say explicitly that it stopped **in the axis exercise**,
  not in the print, and name the last printed program: structure, layer, part `k of n` (for a split layer) and
  the last line that ran of that part. The layer before is recorded as printed, not as failed; a restart
  continues with the next part.
- `WAIT MODE AUTO`: the controller does not stop at the corners of the RAPID polygon. The lab test (T0, T2)
  confirms this; if RAPID still stops at every corner, the ARC variant is the default (my call).

## 6. Design

### 6.1 Exercise geometry (defaults, my call — maintainer may change)

All moves relative (`INCREMENTAL`), F = 1 mm/s, start point = current stage position P0.

| Step | Move | Path length | Time at 1 mm/s |
|---|---|---|---|
| 1 | Z −10 mm | 10 mm | 10 s |
| 2 | X +5 mm (to radius 5) | 5 mm | 5 s |
| 3 | circle r = 5 mm **clockwise** around P0 | 31.4 mm | 31 s |
| 4 | X +5 mm (to radius 10) | 5 mm | 5 s |
| 5 | circle r = 10 mm **counter-clockwise** around P0 | 62.8 mm | 63 s |
| 6 | X −10 mm (back to P0) | 10 mm | 10 s |
| 7 | Z +10 mm | 10 mm | 10 s |
| | **total** | | **≈ 134 s ≈ 2.3 min** |

The farthest point is 10 mm from P0 in X and in Y (radius 10). The sequence is a list of `(radius_mm,
direction)` with a validator (radii ascending, each ≤ 10 mm, Z lift ≤ 10 mm), so a longer or shorter
sequence needs no code change. Example time cost: HollowRect has 9 structures × 45 layers = 405 programs →
≈ 15 h extra per experiment. An optional `every_n_programs` (default 1) can thin it out.

### 6.2 The two standard programs

Both start with the same header and end with the same footer (they run on their own task, so this
changes nothing for task 1):

```
' Axis exercise (T231) — variant RAPID | ARC; radii 5 CW, 10 CCW; F 1 mm/s; Z lift 10 mm
METRIC
SECONDS
VELOCITY ON
WAIT MODE AUTO
GALVO LASEROVERRIDE A OFF
INCREMENTAL
RAPID Z-10 F1
...
RAPID Z10 F1
WAIT MOVEDONE X Y Z
ABSOLUTE
GALVO LASEROVERRIDE A <mode of the experiment setup: AUTO for IFOV_on, OFF otherwise>
END PROGRAM
```

- **RAPID variant:** each circle is a polygon of 72 relative `RAPID X.. Y.. F1` chords (5°; chord error at
  r = 10 mm: 0.04 mm). The radial moves are `RAPID`. No `LINEAR` anywhere (it would expose in AUTO).
- **ARC variant:** radial moves `RAPID`; each circle as **two half circles** (`CW X-10 Y0 I-5 J0 F1`, then
  `CW X10 Y0 I5 J0 F1` for r = 5), because a half circle has an unambiguous end point; a full circle with end
  point = start point depends on controller settings. The laser override stays OFF; whether `CW` / `CCW` can
  expose in AUTO is irrelevant because the override is OFF.

The generator is a pure function `axis_exercise_program(variant, sequence, speed_mm_s, z_lift_mm,
restore_override) -> str`, with a method on `AeroBasicAPI` only where a command is missing (`RAPID` with F
exists; `CW` / `CCW` exist).

### 6.3 Where it runs

- Spec: `ExperimentSpec.axis_exercise: AxisExerciseSpec | None` (`variant`, `sequence`, `speed_mm_s`,
  `z_lift_mm`, `every_n_programs`); `None` = off = today's behaviour. Stored in the experiment record.
  The chain scripts get `AXIS_EXERCISE = False` and `AXIS_EXERCISE_VARIANT = "arc"` at the top.
- The experiment writes the program once to `<experiment>/programs/axis_exercise_<variant>.pgm`.
- Library loader: `ProgramRunner.run(..., after_part=callback)`; called after a part has completed and been
  removed, before the next part is associated. Add-ahead compile of the next part continues meanwhile.
- ASCII loader: the same callback after each part in `_run_layer`.
- The callback runs the exercise program on **task 2** and waits for its end (stall timeout like the parts),
  then reads the X, Y, Z position command and compares it with P0. A deviation above 1 µm is a **logged
  warning**, not a stop (my call): every part starts with an absolute move of all axis (`split.py`), and the
  layer programs are absolute, so a small deviation does not shift the print.
- Only after a part that **completed normally** (my call). After a part that ended early, failed or was
  interrupted, the existing recovery (R0, health check, `IFOV OFF`, T178 continuation) runs as today; the
  continuation part is again a loaded program and gets its exercise when it completes.
- Exercise failure: its own error class `AxisExerciseError` (not routed through the layer `fail()` path, so a
  good layer is never marked failed or resumed); the progress store gets an `axis_exercise_failed` entry
  with structure, layer, part, part count and last line; GUI and log text: "Run stopped in the axis exercise
  after <structure> layer <i>, part <k>/<n> (printed up to line <L>): <cause>".
- Pause / abort: checked before the exercise starts. `stop_now()` also stops task 2. An abort during the
  exercise leaves Z up to 10 mm above; the log and the GUI message say so.
- Log and record: each exercise gets start, end, duration, positions before / after (experiment log and the
  `PartRecord`-like entry), so the maintainer can correlate `xOverCurrent` faults.

### 6.4 Dummy backend

Run the exercise on task 2 in the dummy controller; simulate `CW` / `CCW` end points (relative end point)
so that dry runs report the return to P0. Time estimate: path length / speed.

## 7. Lab test (detailed, because CW / CCW have not been used like this)

Files in `mains/lab_checks/axis_exercise/` (generated by `axis_exercise_check.py write`, also committed as
reference `.pgm` files):

| File | Content |
|---|---|
| `T0_small_rapid.pgm` | RAPID variant, radii 0.5 CW / 1 CCW, Z lift 1 mm |
| `T1_small_arc.pgm` | ARC variant, same small geometry |
| `T2_full_rapid.pgm` | RAPID variant, defaults (5 CW / 10 CCW, Z 10 mm) |
| `T3_full_arc.pgm` | ARC variant, defaults |
| `T4_arc_full_circle.pgm` | one full circle `CW X0 Y0 I-1 J0` (r = 1 mm), to learn whether full circles work |

Steps (each by hand in Motion Composer **or** with `axis_exercise_check.py run --step T0`):
1. Objective clear of the sample (no substrate, or Z already far away); note X, Y, Z.
2. T0, T1: small versions — watch direction (CW / CCW as seen from the camera / from above), the end
   position (= start ± 1 µm), no axis fault, laser shutter / power meter shows nothing.
3. T4: does a full circle run 360°, or nothing / an error?
4. T2, T3: full versions; time them; watch for the corner behaviour of RAPID with `WAIT MODE AUTO`.
5. With the script: dry run of a small experiment with `AXIS_EXERCISE = True` (DUMMY), then REAL with two
   layers of a test structure: the exercise runs after each part, positions match, log entries exist.

Results go into `LAB_PC_CHECKS.md` (new A9 item) and a lab block in `LAB_TESTS_GUIDE.md`.

## 8. Tests (office PC)

- Program text: header / footer, no `LINEAR`, override OFF before the first move, F1 on every move,
  relative moves sum to zero in X, Y, Z (both variants), farthest point ≤ 10 mm, golden files for both
  standard programs.
- Validator: radius > 10 mm, descending radii, Z lift > 10 mm refused; axis exercise with `dip_in` refused.
- Failure: a task-2 error in the exercise stops the run with `AxisExerciseError`; the record names structure,
  layer, part k/n and last line; the layer stays "printed".
- Runner: callback after every part (split layer with 3 parts → 3 exercises), not with the switch False;
  task 2 used; return check fails → run stops with a clear error.
- Golden files of the existing programs and command logs unchanged with the switch False.

## 9. Left to the builder

- Exact name of the spec field and of the chain-script switches.
- Whether `every_n_programs` counts parts or layers (parts, matching "every loaded program").
- Message texts.
