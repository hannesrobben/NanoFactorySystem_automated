# HollowRect chain: reference, gap, side opening (T224, T226)

Three experiments of hollow rectangles with a U-shaped channel, printed one after another on one substrate, as test
structures for the detection of hidden defects with the DHM. Script: `mains/Experiments/hollow_rect/chain_hollow_rect.py`
(run from `mains/`). Structure: `HollowRectangle` in `nanofactorysystem/aerobasic/programs/drawings/hollow_structure.py`.

## 1. Why a new print

The HollowRect print of 2026-04 (`mains/Experiments/old_experiment/DHM_tomography/hollow_rect_first_print_63xobj.py`)
used a `HollowRectangle` that computed wrong layers (fixed in T226, 2026-12-09):

- the channel walls ended too low: between the walls and the ceiling 1 µm (with `center.Z = −2`) stayed unexposed;
- one program was yielded per channel layer and kept growing, so layer file k repeated the layers 0 … k: the lower
  wall layers were exposed many times;
- the top floor layer and the first channel layer had the same z.

Data of that print do not show the intended structure. The old script still runs, now with the corrected class.

## 2. Structure

All values in µm; z = 0 is the resin–substrate interface found by the plane fit. 45 layers of 0.2 µm, hatch 0.2 µm,
0.3 mW, 5000 µm/s on the galvo axes ABZ, setup `IFOV_off`, structure type NORMAL.

```
top view (x →, y ↑)                       side view through the channel (x →, z ↑)

 +30.0 ┌───────────────────────┐            7.8 ┌──────────────────────────┐ ceiling 5.0 … 7.8 (15 layers)
       │█████████████ ▒ ███████│            5.0 ├──────────────────────────┤
 +10.0 │──────────────┐▒ ██████│            4.8 │                     ██████│ walls 2.0 … 4.8 (15 layers)
       │   channel    │ ███████│                │  channel → open     ██████│
 −10.0 │──────────────┘ ███████│            2.0 ├──────────────────────────┤
       │███████████████████████│            1.8 │                          │ floor −1.0 … 1.8 (15 layers)
 −30.0 └───────────────────────┘           −1.0 └──────────────────────────┘ (1 µm in the substrate)
     −30.0   open end  +10.0  +30.0
         ▒ = side opening of experiment 3: x 5 … 10, through the +y wall
```

- Floor and ceiling: full 60 × 60 µm, lines along x and along y alternating from layer to layer.
- Walls: concentric U loops 0.2 µm apart, 20 µm thick; channel 20 µm wide (line centres; the free width is smaller
  by one voxel width) and 40 µm long, open at −x, dead end at x = +10.
- Geometry in the script: `LENGTH_UM` (y), `CHANNEL_WIDTH_UM` and `CHANNEL_LENGTH_UM`. The wall thickness
  `(LENGTH_UM − CHANNEL_WIDTH_UM) / 2` (side walls and dead end) and the width `WIDTH_UM` (x) follow from them; the
  longer side is the grid cell and must fit into the field of view with its run-up (section 4).
- Printed with the 63x objective (drop direction DOWN): the ceiling first, the floor last.

| Experiment | Variant | Layers |
|---|---|---|
| 1 `hollow_rect_reference` | no defect | 45 |
| 2 `hollow_rect_gap` | the 4 channel layers below the ceiling (z = 4.2 … 4.8) are left out: 0.8 µm gap between walls and ceiling | 41 |
| 3 `hollow_rect_defect` | opening 5 µm wide through the +y side wall at the dead end, in the 8 lowest channel layers (z = 2.0 … 3.4, 1.6 µm) | 45 |

Layout per experiment: 3 × 3 copies, 75 µm apart, 250 µm from the grid to the corner markers (830 × 830 µm). The three
experiments lie side by side along x, centres 1125 µm apart (`CENTERS`).

## 3. Captures

As in the print of 2026-04 (legacy DHM path, `legacy_raw`):

- 10 holograms before every structure on the still empty field: the in-situ background of that position;
- 10 holograms after every layer (`LAYER_CAPTURES = False` switches them off);
- 20 holograms after the structure;
- a camera image after every structure, a camera overview before and after the experiment.

## 4. Operation

1. Enter the lab values marked `# LAB:`: `RESIN_EDGES`, `CENTERS`, `SUBSTRATE_LABEL`, substrate and resin; then set
   `POSITIONS_CONFIRMED = True`. A real run refuses to start before that.
2. `python -m Experiments.hollow_rect.chain_hollow_rect --layout`: checks overlaps and the resin drop, shows the plot.
3. `python -m Experiments.hollow_rect.chain_hollow_rect --dry-run`: the whole chain on simulated hardware, with the
   estimated printing time per experiment.
4. `python -m Experiments.hollow_rect.chain_hollow_rect`: every step is confirmed in a message box; before experiment 2
   and 3 the script asks again. `--only gap defect` prints only these variants (e.g. after an abort).

The factory refuses to build when the acceleration of the galvo axes is unknown, or when a floor line with its run-up
and run-out (v² / a on each side) is longer than the field of view (150 µm).

## 5. What the evaluation should look for

- Reference: a closed block 60 × 60 µm (top layer at z = 7.8 µm), with a channel 20 µm wide, 40 µm long and 3 µm
  high, open at −x.
- Gap: walls and ceiling are separated by 0.8 µm (as written). Whether the gap stays open depends on the axial voxel
  length at 0.3 mW: if it is longer than about 0.8 µm, the lowest ceiling layer reaches the walls and the gap closes
  partly; if not, the ceiling is a free slab and can sag or be lost in development. Both outcomes are results; compare
  with the reference in the DHM phase and in the SEM.
- Defect: a 5 µm × 1.6 µm opening in the +y wall at the dead end; developer can pass through it, so less residual
  resin is expected near the dead end than in the reference.
