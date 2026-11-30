# Lab session 2026-11-30: early ends and library loader

A plan for 1-2 hours. It works through the lab tests collected so far, most important first. Every step is a
test with the laser off (dry runs: laser gate forced OFF, power 0); nothing in this session prints, and the DOE
experiment is not continued here (maintainer decision 2026-11-30).

| Block | Todos | Time | Question |
|---|---|---|---|
| A | T176 | 35 min | When do early ends start, and does R3 (services only) cure them instead of a full restart? |
| B | T129, T132, T153, T154, T101 | 40 min | Is the library loader ready? It compiles in its own process, which would avoid the early ends altogether. |
| C | – | 3 min | Leave the controller in a clean state |
| D (optional) | T102 | 5 min | Camera exposure unit |

Background (T176): an ASCII-loaded program reports "complete" before its last line. The stop line is the same for a
program at any feed, after R2, without `CRITICAL`/`LOOKAHEAD`/`VELOCITY`, and in a shift test. But it falls over
days of uptime (68 780 on 11-29, ~8 400 on the morning of 11-30), and a full restart of PC and controller cured
it. `A3200CallbackService` was at 1.13 GB before the restart, 0.03 GB after it and 0.50 GB after one
80 000-line program. Suspected cause: the ASCII load compiles only what still fits.

## Preparation (5 min)

1. Open PowerShell **as administrator** (needed for R3 in block A):
   ```
   cd "C:\Users\Nanofactory\Documents\Automated Nanofactory\Code Github\NanoFactorySystem_automated"
   git checkout -- mains/restart_experiment.py
   git pull
   .venv\Scripts\Activate.ps1
   cd mains
   $exp = "C:\Users\Nanofactory\Documents\Femtika_Experiment\Hannes\DOE_circle_V2\DOE_circle_V2-A_20261128-1302"
   $f = "$exp\structures\surface_16bit\programs\split\program_surface_16bit.068.part15of16.txt"
   $layer = "C:\Users\Nanofactory\Documents\Femtika_Experiment\Hannes\DOE_circle_V1\DOE_circle_V1-B_20261121-2020\structures\surface_16bit\programs\program_surface_16bit.068.pgm"
   ```
2. Close Motion Composer.
3. Check the controller and note the memory line:
   ```
   python controller_health.py
   Get-Service *A3200* | Format-Table Name, DisplayName, Status
   ```
   If an axis is disabled or not homed: `python controller_health.py --home`.
4. In the session `Get-Service *A3200*` listed only `A3200CommService`: `A3200CallbackService` is a process of
   that service, so R3 (restart of `A3200CommService`) most likely restarts it too; the memory after R3 shows it.

## Block A: when do early ends start, does R3 cure them? (T176, 35 min)

Laser off; the stage moves to layer 68 and the objective to its print height, as in the probes of this morning.

| # | Command | Time | Note down |
|---|---|---|---|
| A1 | `python lab_checks/early_end_probe.py part --file $f --repeat 6` (type `yes`) | ~27 min | Per run: `complete` or the stop line, and the `A3200CallbackService` memory after the run |
| A1b | different programs (see below) | ~25 min | The same, for 10 different programs |
| A2 | only if a run ended early: `python controller_health.py --r3 --home` (confirm both message boxes) | 2 min | `A3200CallbackService` memory afterwards (did it drop to ~0.03 GB?) |
| A3 | only after A2: `python lab_checks/early_end_probe.py part --file $f` | 5 min | Runs to line 79 992? |

Result of A1 in the session: five loads of the same program ran to their end and `A3200CallbackService` stayed at
0.504-0.506 GB. The same program does not make it grow (the freed memory is reused, or the compiled program is
kept), but a print loads a different part every time. A1b therefore loads 10 different programs: the second half
(`--from-fraction 0.5`) of random parts of other layers, about 2 minutes each, laser off:

```
$split = "$exp\structures\surface_16bit\programs\split"
$parts = Get-ChildItem $split -Filter "program_surface_16bit.0*.part*.txt" | Where-Object { $_.Name -notmatch "\.06[89]\.|\.07" } | Get-Random -Count 10
foreach ($p in $parts) { "yes" | python lab_checks/early_end_probe.py part --file $p.FullName --from-fraction 0.5 | Tee-Object -Append probe_mix.txt }
```

If no run ends early, the memory values still show how fast the service grows; skip A2 and A3.

| Result | Consequence |
|---|---|
| Early ends start at a certain memory, A3 runs to the end | R3 is the cure: `Experiment` gets an automatic R3 when the memory passes that value (instead of a restart) |
| A3 still ends early | R3 is not enough; try restarting the callback service by name (`Restart-Service <name from Get-Service>`), else the library loader (block B) is the way |
| No early end in 6 runs | The state builds up more slowly than one 80k load per 4 min; the memory values set the warning threshold |

## Block B: library loader (session 3b, T129/T132/T153/T154/T101, 40 min)

The steps of section "Session 3b" in `docs/guides/PROGRAM_LOADING_LAB_TESTS.md` (safety notes there). From
`mains\lab_checks` (`cd lab_checks`):

| # | Command | Time | Answers |
|---|---|---|---|
| B1 | `python program_loading_lab.py system` | 1 min | Every axis `enabled: True, homed: True` |
| B2 | `python program_loading_lab.py ascii-names` | 1 min | T152: ends with `PASSED` |
| B3 | `python program_loading_lab.py path-limit` | 1 min | T154: longest path that loads (nothing to judge on site) |
| B4 | `python program_loading_lab.py runner --axes-safe --lines 100000` | 12 min | T132: 4 parts on task 1, each to its last line, gaps < 1 s |
| B5 | objective at a safe Z, shutter closed: `python program_loading_lab.py layer-dry --file $layer --axes-safe --part-lines 200000 --max-parts 3` (type `DRY`) | 15 min | P5: 3 parts of 200 000 lines of the real layer 68, dry, each to its last line. **This is the direct test of the library loader against the early ends**: 200 000-line parts are far beyond where the ASCII loads stopped. |
| B6 | shutter closed: `python program_loading_lab.py states --axes-safe` | 3 min | T101: modes per phase (nothing to judge on site); leaves IFOV modes set, see C1 |
| B7 | `python program_loading_lab.py system` | 1 min | Final state |

B5 moves the stage in X/Y around the current position (never Z). If the objective must stay in the resin or oil
of the DOE substrate, check that the printed X/Y range is free, or skip B5.

| Result | Consequence |
|---|---|
| B4 and B5 pass | The library loader is ready; next: one real DOE layer with `program_loader="library"`, then the default switch (maintainer decision R9) |
| B5 fails with an error code | Send the folder; the loader is changed only if the cause is in it |

## Block C: clean state (3 min)

| # | Command | Note |
|---|---|---|
| C0 | `cd ..` | back to `mains` after block B |
| C1 | `python controller_health.py --r3 --home` (or restart the A3200 software as usual) | B6 leaves IFOV modes set and block A grew the callback service; note its memory afterwards |

## Block D (optional): camera exposure unit (T102, 5 min)

Close the camera view of the Femtika software, then `python lab_checks/program_loading_lab.py camera`: the log
line ends with `unit us` if the unit is µs.

## What to send back

- the console output of every block (copy the PowerShell window or redirect: `... | Tee-Object -Append lab.txt`);
- block A: the folders `C:\Users\Nanofactory\nfs_probe\<time>` of A1 and A3;
- block B: the folder `program_loading_lab_<date>`;
- the names of the A3200 services (preparation step 3).
