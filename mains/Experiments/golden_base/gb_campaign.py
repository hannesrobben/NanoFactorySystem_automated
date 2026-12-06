##########################################################################
# Copyright (c) 2026 Hannes Robben                                       #
# <hannes.robben@phoenixd.uni-hannover.de>                               #
# This program is free software under the terms of the MIT license.      #
##########################################################################
"""Capture protocols B–F of the golden base on a printed GP-01 experiment (T217).

GP-01 (``gp01.py``) takes protocol A while printing (32 frames before / after every structure). This
script adds the other captures to the same experiment file, through the legacy DHM path
(``Experiment.measure``), and lists every capture with its protocol in ``gb_campaign.jsonl`` next to the
experiment file; ``golden_base export`` copies that information into the GB-raw sidecars.

=========  ==========================================================================  =======
Protocol   Captures                                                                    Frames
=========  ==========================================================================  =======
C          z stack: stage z − 4 … + 4 µm in 1 µm around the z at the start, S1_a and    8
           S3, object and background (empty neighbour cell) at every z
D          9 positions (3 × 3, 2 µm) on S1_a and on its empty neighbour, three times    32
           ``D_INTERVAL_S`` apart (drift)
E          3 × 3 stage offsets (± 4 µm for 63x, ± 10 µm for 20x) on S4, DHM + camera    8
F          10 dark frames (laser off) and 10 flat frames (reference arm blocked) on     10
           the empty neighbour of S1_a; the operator confirms the state before each
B          after development and remounting: object and background of every            32
           structure, all positions shifted by ``--shift-um`` (marker position now −
           marker position in the file)
=========  ==========================================================================  =======

C, D, E and F run in situ, right after GP-01 on the same mount. Z is moved only by protocol C (relative,
at most ``Z_STACK_UM`` from the start z, with the ``zMax`` check of the controller helpers) and goes back
to the start z afterwards.

Run (with ``mains/`` as working directory)
------------------------------------------
- In situ:   ``python -m Experiments.golden_base.gb_campaign --experiment <folder> --protocols C D E F``
- Developed: ``python -m Experiments.golden_base.gb_campaign --experiment <folder> --protocols B --shift-um DX DY``
- Dry run (prints a small GP-01 first): ``python -m Experiments.golden_base.gb_campaign --dry-run``
"""
import argparse
import json
import time
from pathlib import Path
from typing import Callable, Iterable, Optional

from nanofactorysystem.storage.golden_base import CAMPAIGN_FILE, campaign_protocols  # noqa: F401 (re-export)
PROTOCOLS = ("B", "C", "D", "E", "F")
Z_STACK_UM = [float(dz) for dz in range(-4, 5)]
Z_SPEED_UM_S = 100.0
D_STEP_UM = 2.0
D_REPETITIONS = 3
D_INTERVAL_S = 15 * 60.0                              # three passes over 30 min
E_OFFSET_UM = {"Zeiss 63x": 4.0, "Zeiss 20x": 10.0}
FRAMES = {"B": 32, "C": 8, "D": 32, "E": 8, "F": 10}
C_STRUCTURES = ("S1_a", "S3")
D_STRUCTURE = "S1_a"
E_STRUCTURE = "S4"


def grid_offsets(step_um: float, n: int = 3) -> list[tuple[float, float]]:
    """ ``n × n`` offsets in µm centred on 0, row by row from −y to +y. """

    half = (n - 1) / 2
    return [((i - half) * step_um, (j - half) * step_um) for j in range(n) for i in range(n)]


def _console_confirm(message: str) -> bool:
    return input(f"{message} [y/N] ").strip().lower() == "y"


class Campaign:
    """ Captures of protocols B–F on an open GP-01 experiment.

    Parameters
    ----------
    experiment : Experiment
        The reopened GP-01 experiment (``Experiment(**Experiment.parameters_from_dictionary(folder))``).
    confirm : callable
        ``confirm(message) -> bool`` for the operator steps (protocol F, start of B).
    shift_um : (float, float)
        Added to every stored structure position (protocol B after remounting).
    sleep : callable, optional
        Wait function; default ``time.sleep`` at call time.
    """

    def __init__(self, experiment, *, confirm: Callable[[str], bool] = _console_confirm,
                 shift_um: tuple[float, float] = (0.0, 0.0), sleep: Optional[Callable[[float], None]] = None):
        self.exp = experiment
        self.confirm = confirm
        self.shift_um = (float(shift_um[0]), float(shift_um[1]))
        # looked up at call time, so a patched time.sleep (dry run: virtual clock) is used
        self.sleep = sleep if sleep is not None else (lambda seconds: time.sleep(seconds))
        self.log_path = Path(experiment.path) / CAMPAIGN_FILE
        record = experiment.store.read()
        self.objective = record.objective.get("key") or record.objective.get("name") or "Zeiss 63x"
        self.centers = {s.name: (s.center_um[0], s.center_um[1]) for s in record.structures if s.type == "IFOV"}
        if not {"S1_a", "S2"} <= set(self.centers):
            raise ValueError("not a GP-01 experiment: S1_a and S2 are missing")
        # checkerboard: S2 is two cells to the right of S1_a, the cell between them is empty
        self.pitch_um = (self.centers["S2"][0] - self.centers["S1_a"][0]) / 2

    # ------------------------------------------------------------------ helpers
    def _coordinate(self, name: str, background: bool = False) -> dict:
        x, y = self.centers[name]
        if background:
            x += self.pitch_um                       # the empty neighbour to the right (checkerboard)
        return {"X": (x + self.shift_um[0]) / 1000.0, "Y": (y + self.shift_um[1]) / 1000.0}

    def _capture_ids(self) -> set:
        return {c.capture_id for c in self.exp.store.read().captures}

    def _measure(self, protocol: str, name: str, *, role: str, background: bool = False,
                 offsets_um: Optional[list] = None, frames: Optional[int] = None, **info) -> list[str]:
        before = self._capture_ids()
        self.exp.measure(self._coordinate(name, background), structure=name, phase="after",
                         dhm_image_count=frames or FRAMES[protocol], offsets_um=offsets_um)
        new = sorted(self._capture_ids() - before)
        entry = {"protocol": protocol, "structure": name, "role": role, "capture_ids": new,
                 "offsets_um": offsets_um or [(0.0, 0.0)], "shift_um": list(self.shift_um),
                 "time": time.strftime("%Y-%m-%dT%H:%M:%S"), **info}
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
        return new

    # ---------------------------------------------------------------- protocols
    def protocol_b(self) -> None:
        """ Developed sample: object and background of every structure (32 frames). """

        if not self.confirm(f"Protocol B: developed sample mounted, shift {self.shift_um} µm applied?"):
            raise RuntimeError("protocol B not confirmed")
        for name in self.centers:
            self._measure("B", name, role="object")
            self._measure("B", name, role="background", background=True)

    def protocol_c(self) -> None:
        """ z stack around the start z, object and background at every z; back to the start z. """

        controller = self.exp.system.controller
        z0 = float(controller.position("Z"))
        try:
            for dz in Z_STACK_UM:
                controller.moveabs(Z_SPEED_UM_S, z=z0 + dz)
                for name in C_STRUCTURES:
                    if name not in self.centers:
                        continue
                    self._measure("C", name, role="object", z_start_um=z0, dz_um=dz)
                    self._measure("C", name, role="background", background=True, z_start_um=z0, dz_um=dz)
        finally:
            controller.moveabs(Z_SPEED_UM_S, z=z0)

    def protocol_d(self) -> None:
        """ 9 positions on S1_a and on its empty neighbour, ``D_REPETITIONS`` passes ``D_INTERVAL_S`` apart. """

        offsets = grid_offsets(D_STEP_UM)
        for repetition in range(D_REPETITIONS):
            if repetition:
                self.sleep(D_INTERVAL_S)
            self._measure("D", D_STRUCTURE, role="object", offsets_um=offsets, repetition=repetition)
            self._measure("D", D_STRUCTURE, role="background", background=True, offsets_um=offsets,
                          repetition=repetition)

    def protocol_e(self) -> None:
        """ 3 × 3 stage offsets on S4 with DHM and camera. """

        camera = self.exp.camera_capture
        self.exp.camera_capture = True
        try:
            self._measure("E", E_STRUCTURE, role="calibration",
                          offsets_um=grid_offsets(E_OFFSET_UM.get(self.objective, 4.0)))
        finally:
            self.exp.camera_capture = camera

    def protocol_f(self) -> None:
        """ Dark and flat frames on the empty neighbour of S1_a (operator sets the state). """

        if not self.confirm("Protocol F: laser off / beam blocked for the dark frames?"):
            raise RuntimeError("protocol F (dark) not confirmed")
        self._measure("F", "S1_a", role="dark", background=True)
        if not self.confirm("Protocol F: laser on, reference arm blocked, field defocused for the flat frames?"):
            raise RuntimeError("protocol F (flat) not confirmed")
        self._measure("F", "S1_a", role="flat", background=True)
        self.confirm("Protocol F done: unblock the reference arm.")

    def run(self, protocols: Iterable[str]) -> None:
        """ Run the protocols in the given order. """

        for protocol in protocols:
            if protocol not in PROTOCOLS:
                raise ValueError(f"unknown protocol {protocol!r} ({', '.join(PROTOCOLS)})")
            getattr(self, f"protocol_{protocol.lower()}")()


def run(folder: Path, protocols: Iterable[str], *, backend=None, shift_um=(0.0, 0.0),
        confirm: Callable[[str], bool] = _console_confirm, sleep: Optional[Callable[[float], None]] = None) -> None:
    """ Reopen a GP-01 experiment and run the protocols. """

    from nanofactorysystem.experiment import Experiment
    with Experiment(**Experiment.parameters_from_dictionary(folder), backend=backend) as experiment:
        Campaign(experiment, confirm=confirm, shift_um=shift_um, sleep=sleep).run(protocols)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--experiment", type=Path, help="folder of the printed GP-01 experiment")
    parser.add_argument("--protocols", nargs="+", choices=PROTOCOLS, default=["C", "D", "E", "F"])
    parser.add_argument("--shift-um", nargs=2, type=float, default=(0.0, 0.0), metavar=("DX", "DY"),
                        help="protocol B: marker position now minus marker position in the file")
    parser.add_argument("--dry-run", action="store_true", help="small GP-01 and all protocols on simulated hardware")
    options = parser.parse_args()
    if options.dry_run:
        import dataclasses

        import matplotlib
        matplotlib.use("Agg")
        from Experiments.golden_base import gp01
        from nanofactorysystem.backends.dummy.dry_run import dry_run
        from nanofactorysystem.experiment_spec import run_experiment
        with dry_run(gp01.USER) as simulated:
            spec = gp01.experiment_spec("Zeiss 63x")
            spec = dataclasses.replace(spec, structures=spec.structures[:9])      # S1_a, S2, S3, S1_b, S4
            folder = run_experiment(spec, user=gp01.USER, resin_edges=gp01.RESIN_EDGES,
                                    path=simulated.workdir / "gp01", backend=simulated.backend,
                                    plane=simulated.plane, show_plot=False)
            run(folder, ["C", "D", "E", "F", "B"], backend=simulated.backend, confirm=lambda message: True)
            print(f"Dry run finished: {folder / CAMPAIGN_FILE}")
    elif options.experiment is None:
        parser.error("--experiment is required without --dry-run")
    else:
        run(options.experiment, options.protocols, shift_um=tuple(options.shift_um))
