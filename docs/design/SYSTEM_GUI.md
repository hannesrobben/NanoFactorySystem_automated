# System GUI version 0 (T191, F15)

Status: approved 2026-12-05 (maintainer; decisions S-G1–S-G9 in §14, all as proposed)

Todo: T191. Follow-ups: T192 (skeleton), T193 (layout map and structure table), T194 (structure editor), T195 (run
view), T196 (camera panel), T197 (stage and laser panels), T198 (DHM operation panel), T199 (embedded OffAxisHolo /
MIRA views). Inputs: F15, decisions G3, O9, GUI-E1–E11 (table "Decided" in `TODO.md`), the approved headless-core
design (`GUI_READINESS.md`, T96 / T97), `CAMERA_LIVE.md`, `COORDINATE_FRAMES.md` (draft, T183) and the review of the
colleague's software (`Code/Output_Software/20_…`, `50_…`, `70_…`, `80_…` §2.4). The maintainer's GUI sketch is lost;
T191 was released from it on 2026-12-05 and the screens follow the review blueprints. Shared architecture with the
OffAxisHolo GUI (`OffAxisHolo/docs/gui/DESIGN.md`, L0) and the MIRA GUI (`MIRA/docs/gui/DESIGN.md`, MI-90).

## 1. Purpose and scope

`nanofactory-gui` (package `nanofactorysystem.gui`, extra `[gui]`) is one application to define substrates,
experiments and structures, see the layout, start and watch prints, operate stage, laser and DHM when no print runs,
and look at the results — with live camera and DHM views.

Rules that hold throughout:
- **The GUI is a client of the headless core.** It plans through the spec classes, prints only through
  `ExperimentRunner` / `RunControl` and shows progress only from `RunEvent`s (T97). It never calls the controller
  while a run is active.
- **Nothing is computed on the Work-PC** for holograms or evaluations (GUI-E2): embedded OffAxisHolo and MIRA views
  get their results from the DHM service.
- **Single writer:** only the runner's worker thread writes `experiment.h5` and `substrate.json`; the GUI reads
  with `ExperimentFile` (no locking) or from events.
- **Axis rule (2026-12-02):** stage µm are shown exactly as the controller reports them; no display flip, mirror or
  new convention. A map orientation can only come after T183 / F44 and an explicit decision (GUI-E11).
- **Hardware stays the default backend** of the core; the GUI connects only on an explicit action and every panel
  is first built and tested on the dummy backend.

## 2. Users and use cases

| # | Use case | Workspace |
|---|---|---|
| U1 | create or open a substrate, enter the resin edges, place experiments, check overlaps | Substrate |
| U2 | define an experiment: objective, grid, setup, plane fit, DHM recipe, camera, recording; add / edit / reorder structures; edit several at once; see the layout and the time estimate | Experiment |
| U3 | build the programs (with progress / cancel) and check them (layer preview) | Experiment |
| U4 | start a run, watch structure / layer progress, camera and DHM live, events; pause, resume, abort after layer / structure, stop now | Run |
| U5 | answer a question of the run (recovery confirmation R2 / R3) | Run (dialog) |
| U6 | operate stage, laser and DHM manually while no run is active (go to cell, jog, OPL scan, background) | Run (devices) |
| U7 | look at a finished or running experiment: summary, camera overview before / after, DHM products, deviation, logs; restart or reprint | Results |

## 3. Main window

One window, four workspaces as tabs in work order, a header that is always visible:

```
┌ NanoFactory · Substrate HR26-001 · Experiment HR26-001-B · operator HR · Zeiss 63x · backend REAL ● idle ┐
├─[Substrate]─[Experiment]─[Run]─[Results]──────────────────────────────────────────────────────────────────┤
│                         (workspace, see §4; docks float to a second monitor)                              │
├ Status: last action · warnings · DHM service: connected / observer · camera feed 9.8 fps ─────────────────┤
└ Dock: Log (collapsible) ──────────────────────────────────────────────────────────────────────────────────┘
```

The header shows the backend (REAL / DUMMY, colour coded) and the run state of the runner (`idle → building →
printing ⇄ paused → finished / aborted / failed`); buttons are enabled from that state only (`update_enabled()`).
Template: Alba Studio project host with work-order arrows (colleague).

## 4. Workspaces

### 4.1 Substrate (T193)

```
┌ Actions ─────────┬──────────── Substrate map (stage µm, pyqtgraph) ──────────┬ Substrate settings ────┐
│ [New substrate]  │ resin drop ellipse (from the 4 edge points)               │ form from SubstrateSpec │
│ [Open…]          │ existing experiments (grey, status colour)                 │ metadata (T186)         │
│ [+ Experiment]   │ planned experiments (rectangles, draggable)                │─────────────────────────│
│ [Check layout]   │ overlap / clearance violations in red                      │ experiments table       │
│ [Run substrate →]│ cursor: X 1234.5 µm  Y −80.0 µm                            │ (row ↔ map selection)   │
└──────────────────┴────────────────────────────────────────────────────────────┴─────────────────────────┘
```
Data: `SubstrateSpec`, `SubstrateStore`, `plan_substrate_layout` → `SubstrateLayout` (T184); the core checks
(`check_layout`), the GUI only shows. Template: IQprep map editor and object table.

### 4.2 Experiment (T193, T194)

```
┌ Structures (table) ─────────────┬──── Experiment layout (spec_layout) ──────┬ Properties ───────────┐
│ # ■ name  type  power hatch rep │ grid cells with names, corner markers,     │ ExperimentSpec form   │
│ 1 ■ rect  DRAW  20mW  0.2   0   │ QR code, plane-fit points, field of view   │ (sections: objective, │
│ 2 ■ lens  SLICE 18mW  0.1   2   │ hover: structure parameters                │ grid, setup, plane    │
│ [+][dup][↑][↓][Edit selection…] │ click cell ↔ table row                     │ fit, DHM, camera,     │
│ Time estimate: 2 h 14 min       │ [Preview layer…] (layer slider)            │ recording)            │
└─────────────────────────────────┴────────────────────────────────────────────┴ [Save spec] [Build →]─┘
```
- Structure editor (T194): form generated from `StructureSpec` metadata (T186) through `nfqt.ParamForm`; structure
  types come from the registered factories (`structure_factories`), each with its argument schema; height-map
  preview for height-function and slicer structures. Template: Deggsign `height_map_print_gui`, `FieldSpec`.
- Multi-edit: select several structures → set power / hatch / slicer options together (IQprep bulk edit).
- Undo / redo: snapshots of `ExperimentSpec.to_json()` in a `QUndoStack` (the spec is small).
- Build: `Experiment.build_programs(progress=, cancel=)` (T187) in a `Job`; the layer preview reads the built
  programs.
- Layout map: `spec_layout(spec)` → `ExperimentLayout`; one pyqtgraph item per layer of the tree (cells, markers,
  occupied area).

### 4.3 Run (T195, T196, T197, T198)

```
┌ Camera live (dock) ──────────────────────────┬ Progress ──────────────────────────────────────────┐
│ CameraService.subscribe(max_fps=10)          │ Structure 3/9 lens_rep1 · layer 41/120             │
│ overlay: current cell, field of view, stage  │ ▓▓▓▓▓▓▓▓░░░░ 34 %  elapsed 0:42 / est. 2:14        │
│ position (from the calibration T189)         │ events (RunEvent list, filter warnings)            │
│ age 0.1 s · 9.8 fps · dropped 3              │ controller health · memory                         │
├ DHM live (dock, embedded offaxisholo view) ──┼────────────────────────────────────────────────────┤
│ phase / intensity of the last capture        │ [⏸ Pause after layer] [▶ Resume]                    │
├ Devices (dock, enabled only when idle) ──────┤ [⏹ Abort after layer] [⏹ Abort after structure]    │
│ stage: position, jog, go to cell             │ [■ STOP NOW — software stop, not an emergency stop] │
│ laser: power, shutter; [LASER OFF] always on │                                                     │
│ DHM: parameter set, exposure, OPL scan, bg   │                                                     │
└──────────────────────────────────────────────┴────────────────────────────────────────────────────┘
```
- Commands only through `RunControl` (`pause`, `resume`, `abort(after=…)`, `stop_now`); the display only from
  `RunEvent`s through `nfqt` `QtEventBridge` (GUI_READINESS §3–§5).
- `confirm_requested` opens a modal Qt dialog in the GUI thread; the answer goes back to the waiting worker. The
  `Confirm` callback of the runner is the GUI's (T96).
- Camera panel (T196): the T95 subscription through `nfqt.FramePump` (latest frame only, stale after max(2 s,
  exposure + 1 s), overlays off when stale); the layout overlay uses the camera calibration of T189 (`P2D`
  unchanged); without a valid calibration no overlay is drawn.
- Devices (T197, T198): locked while a run is active (one owner: the runner's worker). When idle a separate
  *system worker* owns the devices (Albameasure stage pattern: queue of length 1, preconditions homed / enabled /
  `zMax` / health, stale lock). Every write (move, laser power, shutter, DHM laser) shows the target values and needs
  an explicit confirmation; **LASER OFF is always enabled**. The DHM panel talks to the service through
  `dhmconnect.client` (controller role only when no run holds it).

### 4.4 Results (T199)

Read-only through `ExperimentFile`: tree substrate → experiment → structure → capture; summary table (incl. DHM
coverage, T209), camera overview before / after, recordings (T94), DHM products in the embedded OffAxisHolo view,
deviation and registration in the embedded MIRA views (GUI-E2: data from the DHM service / `experiment.h5`, no local
computation), logs. Buttons "Restart experiment…" and "Reprint layers…" call the existing functions through the
runner in a worker.

## 5. Architecture

```
nanofactorysystem.gui.app          QApplication, main window, workspaces (thin)
nanofactorysystem.gui.panels.*     substrate_map, structure_table, structure_editor, run, camera, stage, laser, dhm,
                                   results — one file per panel (≤ ~300 lines), views and controllers only
nanofactorysystem.gui.models       state without Qt: open substrate / spec (working copy + undo), run state,
                                   selection, connection state
nanofactorysystem.gui.workers      RunHost (starts ExperimentRunner / SubstrateRunner in a thread, holds
                                   RunControl and EventBus), SystemWorker (manual device control when idle)
nfqt                               ImageView, ParamForm, Job, LatestOnly, FramePump, QtEventBridge, LogDock,
                                   Session, export_bundle, docks (OffAxisHolo L10, GUI-E1)
embedded                           offaxisholo.gui and mira.gui panels with RemoteSource / RemoteCompute (T199)
core (unchanged by the GUI)        ExperimentSpec, SubstrateSpec, layout, ExperimentRunner / RunControl / EventBus
                                   (T97), CameraService (T93 / T95), ExperimentFile (T188), progress (T187)
```

- `import nanofactorysystem` never imports Qt; `nanofactorysystem.gui` imports PySide6 / pyqtgraph and, optionally,
  `offaxisholo.gui`, `mira.gui` and `dhmconnect.client` (each missing package hides its panel with a note).
- Threads: GUI thread (widgets only), runner worker thread (one per run, owns `Experiment`, `System`, devices,
  writes the store), system worker (devices when idle), camera thread (core, T93), `Job` threads for build /
  unpack / long reads. Events and commands are JSON-serialisable (P1), so the runner can move to its own process
  later without changing the GUI.
- Session (`nfqt.session`): window layout in `QSettings`, last files and the spec working copy in `session.json`; a
  session never connects to hardware or moves anything.
- Text: English, every string through `tr()` (GUI-E9). Delivery: uv environment, extra `[gui]`, entry point
  `nanofactory-gui`; no EXE (hardware, GUI-E8).

## 6. Templates from the colleague (GUI-E10)

| Template | Target | State / computation from | Change |
|---|---|---|---|
| Alba Studio `studio.py` (project host, workflow arrows) | main window, workspaces | spec classes, `SubstrateStore` | state from files / store, not from panels |
| IQprep `project_editor`, `bulk_edit`, `layout.py` | substrate map, structure table | layout model (T184) | pyqtgraph, `QUndoStack`, no axis flip |
| Deggsign `height_map_print_gui`, `design_fields`, `freeform_editor` | structure editor | `StructureSpec`, height functions | form from metadata (T186), preview |
| Albameasure `stage.py`, `laser_panel`, `devices.py` | stage / laser panels | backends, dummy backend | explicit write confirmation kept |
| Albameasure `camera.py`, `camera_window`, `overlay.py` | camera panel | `CameraService`, camera calibration (T189) | `FramePump`, layout tree overlay |
| Albameasure `runner.py`, `map_run.py`, `video_stops.py` | run view | `ExperimentRunner`, `RunControl`, `RunEvent` | GUI steers only through `RunControl` |

Adapted sections carry "Adapted from <project>/<module>.<function> (colleague, used with permission)"; never a 1:1
copy (`Output_Software/70_Programmierung_Design.md` §3).

## 7. Safety UI

- LASER OFF is always enabled and works through the system worker or, during a run, through `stop_now()` plus the
  laser-off path of the runner.
- STOP NOW is labelled as a software stop; the hardware emergency stop stays the safety device (GUI_READINESS §5).
- Every write to a device asks for confirmation with the target values; no write happens from a session restore,
  a hover or a drag without release.
- Device panels are disabled while a run is active, while the backend is disconnected, and while the camera image
  is stale (for moves that use the image).
- A GUI crash never stops a print uncontrolled: the runner's worker finishes the current layer program; a restarted
  GUI attaches as observer only (open point S-G9).

## 8. Prerequisites in the core

| Needed for | Todo | State |
|---|---|---|
| any run view | T96 (rest: `show=False`), **T97** (runner, `RunControl`, `EventBus`) | open (T97 priority low → should rise with the GUI) |
| layout map | T184 | done |
| forms | T186 | done |
| progress / cancel | T187 | done |
| results | T188 (`ExperimentFile` in the package), T209 | done |
| camera panel | T93, T95, T189 | done (lab checks A9.8–A9.10 open) |
| DHM panel / embedding | DHMConnect DL-C1, DL-C2, DL-C4, DL-B14; OffAxisHolo L14; MIRA MI-92 / MI-93 | DHMConnect side done; views open |
| shared Qt blocks | OffAxisHolo L10 (`nfqt`) | open |

## 9. Tests

Models and workers without Qt (dummy backend, `SimulatedWorld` where it applies); panels with `pytest-qt` offscreen,
skipped without PySide6; a dry run through `RunHost` with a list collector for events checks pause, abort and the
confirmation path; a test checks that no panel writes to a device while a run is active. No pixel snapshots.

## 10. Order of version 0

1. T192 skeleton (after `nfqt` L10).
2. T193 substrate and experiment workspaces, T194 structure editor — offline planning, no hardware risk.
3. T97 in the core, then T195 run view against the dummy backend, then the lab.
4. T196 camera panel, T197 stage / laser panels, T198 DHM panel.
5. T199 embedded views (after L14, MI-92 / MI-93).

## 11. Coordinates and display

All maps use stage µm as the controller reports them (`COORDINATE_FRAMES.md`); axis 0 / 1 of images as stored. The
y axis of the pyqtgraph view points up (mathematical orientation) and x to the right; this is a plain plot of the
stage numbers, not a convention. A different screen orientation (GUI-E11 sketch) needs T183 / F44 and a decision.

## 12. What changes in the core

Nothing for this design. T97 is the main missing piece; `RunHost` uses only the API of GUI_READINESS §6.

## 13. Risks

| Risk | Measure |
|---|---|
| GUI and runner both talk to the controller | devices locked during a run; the system worker exists only while idle |
| A dialog blocks the print | questions only through `Confirm` in the worker; the GUI thread never waits |
| Accidental device writes | explicit confirmation with target values; LASER OFF always available |
| Large `experiment.h5` read in the GUI thread | reads in `Job`s; only headers in the GUI thread |
| Hardware backend by mistake | header shows REAL / DUMMY; connecting needs an explicit action |

## 14. Decisions for the maintainer

| ID | Question | Proposal | Decision |
|---|---|---|---|
| S-G1 | Scope and order of version 0 | offline planning first (Substrate, Experiment), then run view after T97, then device panels, then embedding (§10) | as proposed |
| S-G2 | Window structure | one window, four workspace tabs in work order, header always visible, floating docks (§3) | as proposed |
| S-G3 | Connecting to the hardware | the GUI starts disconnected; "Connect…" chooses REAL or DUMMY explicitly; a session never connects | as proposed |
| S-G4 | Manual device control | only when idle, through a system worker; every write confirmed with target values; LASER OFF always enabled | as proposed |
| S-G5 | Open questions of the run (R2 / R3) | modal dialog without timeout; the run waits at its checkpoint; with T206 a mail after a configurable waiting time | as proposed |
| S-G6 | Undo | spec snapshots in a `QUndoStack` | as proposed |
| S-G7 | Parameter-grid generator ("rows = power, columns = hatch", IQWriter) | after the structure table (version 0.1), not in the first version | as proposed |
| S-G8 | Operator name | required before a run starts; default from the last session; stored with the run | as proposed |
| S-G9 | Runner location | worker thread in the GUI process for version 0; a separate runner process (survives a GUI crash, GUI attaches as observer) as a later todo | as proposed; the separate runner process is F46 |
