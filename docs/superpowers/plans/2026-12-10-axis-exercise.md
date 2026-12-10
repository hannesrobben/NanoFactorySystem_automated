# Axis exercise between programs — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Run a separate axis-exercise program (Z −10 mm, slow XY circles, back, Z +10 mm, laser off) after every program part that completed on the controller, switched by `AXIS_EXERCISE` at the top of the experiment scripts.

**Architecture:** A pure generator writes the exercise program (RAPID or ARC variant). Both runners (library `ProgramRunner.run`, ASCII `Experiment._run_layer`) call one experiment method after each completed part; it runs the program on task 2 and checks the return to the start point. A failure raises `AxisExerciseError`, which bypasses the layer-failure path.

**Tech Stack:** Python 3.12, pytest, dummy A3200 backend.

**Spec:** `docs/design/AXIS_EXERCISE.md` (approved by the maintainer 2026-12-10).

## Global Constraints

- Units in the program: mm and mm/s (`METRIC`, `SECONDS`); all moves `INCREMENTAL`; F = 1 mm/s default for X, Y and Z.
- Z: lift is Z −10 mm first, Z +10 mm at the end; radius ≤ 10 mm; z lift ≤ 10 mm.
- Laser: `GALVO LASEROVERRIDE A OFF` before the first move; no `LINEAR` in the program; at the end restore `AUTO` for setup `IFOV_on`, `OFF` otherwise.
- Task 2 for the exercise; task 1 untouched.
- Switch False (`axis_exercise=None`): programs, command logs, spec JSON and golden files unchanged.
- Failure: stop, message "Run stopped in the axis exercise after <structure> layer <i>, part <k>/<n> (printed up to line <L>): <cause>"; the layer stays "ok".
- `application = "dip_in"` with the exercise: refused.

## Review Focus

1. Split layer with several parts → one exercise after every part (not only after the layer).
2. Exercise fails after the last part of a layer → layer recorded "ok", progress entry `axis_exercise_failed`, no T178 continuation.
3. Restart after an exercise stop → continues with the next part/layer, nothing printed twice.
4. `every_n_programs = 2` → exercise after parts 2, 4, … counted across layers and structures.
5. Deviation after the exercise > 1 µm → warning in the log, run continues.

---

### Task 1: Generator and spec dataclass

**Files:**
- Create: `nanofactorysystem/aerobasic/programs/axis_exercise.py`
- Test: `test/test_aerobasic/test_axis_exercise.py`, goldens `test/golden/axis_exercise_rapid.txt`, `test/golden/axis_exercise_arc.txt`

**Interfaces — Produces:**
- `@dataclass(frozen=True) AxisExerciseSpec(variant: str = "arc", sequence: tuple[tuple[float, str], ...] = ((5.0, "CW"), (10.0, "CCW")), speed_mm_s: float = 1.0, z_lift_mm: float = 10.0, every_n_programs: int = 1, polygon_points: int = 72)`; `validate()` raises `ValueError`; `to_json() -> dict`, `from_json(dict)`.
- `axis_exercise_program(spec, *, restore_override: str = "OFF", title: str = "") -> str` (full text, ends with `END PROGRAM`).
- `exercise_moves(spec) -> list[tuple[str, dict[str, float]]]` (relative moves: `("RAPID"|"CW"|"CCW", {"X":…, "Y":…, "Z":…, "I":…, "J":…})`).
- `exercise_duration_s(spec) -> float` (path length / speed).

- [ ] Tests: sums of X, Y, Z of all moves == 0 (both variants, abs 1e-9); max distance of any visited point from start ≤ 10 mm and == largest radius; no line starts with `LINEAR`; `GALVO LASEROVERRIDE A OFF` before the first `RAPID`; every motion line ends with `F1`; ARC: each circle = 2 half circles (`CW X-10 Y0 I-5 J0 F1` then `CW X10 Y0 I5 J0 F1` for r = 5, start at +X); validator refuses radius 10.5, descending radii, z lift 11, direction "XX", every_n 0; duration of defaults ≈ 134 s (± 1 s, ARC) ; goldens of both default programs with `restore_override="OFF"`.
- [ ] Implement; run `pytest test/test_aerobasic/test_axis_exercise.py --update-golden` once, inspect, then without the flag.
- [ ] Commit `feat(aerobasic): axis exercise program generator [T231]`.

### Task 2: Dummy controller simulates CW / CCW

**Files:** Modify `nanofactorysystem/backends/dummy/a3200.py` (motion branch); Test `test/backends/test_dummy_arcs.py`.

- [ ] Test: in INCREMENTAL, `CW X-10 Y0 I-5 J0 F1` moves the simulated stage by −10 mm in X; in ABSOLUTE the end point is the given point; the RAPID and ARC exercise programs run through `run_program` end at the start position (X, Y, Z within 1e-9 mm) with `not_simulated == 0` except header words that are already not simulated today (`METRIC`, `SECONDS`, `WAIT MODE`, `WAIT MOVEDONE`).
- [ ] Implement: treat `CW|CCW|G2|G3` like a move to the end point (I/J/R ignored for the position; feed from F).
- [ ] Commit `feat(dummy): simulate the end point of CW and CCW [T231]`.

### Task 3: `ProgramRunner.run(after_part=…)`

**Files:** Modify `nanofactorysystem/devices/aerotech/loader.py` (`run`); Test `test/devices/test_program_loader.py`.

**Interfaces — Produces:** `run(items, on_item_done=None, after_part: Optional[Callable[[Hashable, Path, int, int, Optional[int]], None]] = None)`; `after_part(key, part, k, n, last_line)` with 1-based `k` of `n` parts of that item; called after the part completed and was removed and after `on_item_done` (for the last part), before the deferred compile of the next part. An exception from it: `discard_all()`, then re-raise unchanged.

- [ ] Tests: 2 items with 3 and 1 parts → calls `(a, p1, 1, 3, …), (a, p2, 2, 3, …), (a, p3, 3, 3, …), (b, q1, 1, 1, …)` in this order, the last after `on_item_done("b")`; an exception in `after_part` propagates as the same type and no program stays added.
- [ ] Implement, run the loader tests, commit `feat(loader): callback after every completed part [T231]`.

### Task 4: Experiment runs the exercise after each part

**Files:** Modify `nanofactorysystem/experiment.py`; Create error in `nanofactorysystem/experiment.py` next to `PrintStoppedError`; Test `test/integration/test_axis_exercise_run.py`.

**Interfaces:**
- `Experiment(..., axis_exercise: Optional[AxisExerciseSpec] = None)`; stored in the experiment config dict only when not None (key `"axis_exercise"`, `to_json()`), restored with `data.get`.
- `class AxisExerciseError(RuntimeError)` with attributes `structure, layer_id, part, k, n, last_line`.
- `Experiment._after_part(name, layer_id, part, k, n, last_line) -> None`: counts parts (`every_n_programs`), runs the program written once to `<experiment>/programs/axis_exercise_<variant>.txt` via `self.a3200.run_program_as_task(path, task_id=2)`, `wait_to_finish()`, `finish()`; position command before/after via `self.a3200.position("XYZ")`, deviation > 1 µm → `log.warning`; logs start, end, duration, positions; on any exception: `store.update_progress(name, layer_id, "axis_exercise_failed", error=..., part=k, parts=n, line=last_line)` (if the store accepts extra fields, else in `error` text), `events.emit("axis_exercise_failed", ...)`, raise `AxisExerciseError` with the message from the Global Constraints. Checkpoint (pause/abort) before it starts.
- Library path: pass `after_part=lambda key, part, k, n, line: self._after_part(name, key, part, k, n, line)` in `_print_layers_with_library`; `AxisExerciseError` is not an `AerotechError`, so it leaves the `except AerotechError` block untouched.
- ASCII path: call after each successful part in `_run_layer` (needs `name`, `layer_id`).

- [ ] Tests (dummy backend, small structure, 2 layers, one layer split into 2 parts by a low `max_part_lines` or a prepared split): with `axis_exercise=AxisExerciseSpec()` the dummy call log shows the exercise program 3 times on task 2 and the stage ends at the structure position; with `None` no task-2 program; library and ASCII loader both; a forced failure (monkeypatched `run_program_as_task` raising on task 2) → `AxisExerciseError`, message contains "axis exercise", "part 1/2", layer progress "ok"; `every_n_programs=2` → 1 call for 3 parts... (parts 2 only); deviation warning with a monkeypatched position.
- [ ] Golden command logs unchanged (`pytest test/backends/test_command_logs.py`).
- [ ] Commit `feat(experiment): run the axis exercise after every part [T231]`.

### Task 5: Spec field, dip-in refusal, scripts

**Files:** Modify `nanofactorysystem/experiment_spec.py` (`ExperimentSpec.axis_exercise: Optional[AxisExerciseSpec] = ui_field(None, section="Printing", advanced=True)`; `to_json` adds group `"maintenance": {"axis_exercise": …}` only when not None; `from_json` accepts the group; `experiment_arguments` passes it), `nanofactorysystem/substrate_plan.py` (`run_substrate`: `ValueError` when `application == "dip_in"` and any experiment has `axis_exercise`), `mains/main.py`, `mains/main_PNG.py`, `mains/Experiments/hollow_rect/chain_hollow_rect.py` (switch block: `AXIS_EXERCISE = False`, `AXIS_EXERCISE_VARIANT = "arc"`; spec gets `axis_exercise=AxisExerciseSpec(variant=…) if AXIS_EXERCISE else None`). Tests in `test/test_experiment_spec.py` (or the existing spec test file) and `test/test_substrate_plan.py`.

- [ ] Tests: JSON round trip with and without; spec JSON without the switch equal to before (no `maintenance` key); dip-in refusal message names "axis exercise" and "dip_in"; each script imports and builds its spec with the switch True and False (no hardware).
- [ ] Commit `feat(spec): AXIS_EXERCISE switch in the spec and the main scripts [T231]`.

### Task 6: Lab check and documentation

**Files:** Create `mains/lab_checks/axis_exercise_check.py` (`write [--out DIR]`: T0–T4 `.pgm` files as in design §7; `run --step T0..T4 [--dry-run]`: runs one file on task 2, records positions before/after, duration, task state, axis faults into `<out>/result.json`, asks for confirmation before REAL); `docs/guides/AXIS_EXERCISE.md` (operator guide, Motion Composer steps); `_system/LAB_PC_CHECKS(.de).md` new A9 item, `_system/LAB_TESTS_GUIDE(.de).md` lab block, `_system/OPERATION_CHANGES(.de).md` entry; `TODO.md` T231 (Done) and follow-up T232 (dip-in geometry); `WORKLOG.md`.

- [ ] Test `test/integration/test_axis_exercise_check.py`: `write` produces 5 files whose content equals the generator output; `run --step T1 --dry-run` ends with the stage at the start position.
- [ ] Commit `feat(lab): axis exercise lab check [T231]`, then `docs(todo): ...`.
