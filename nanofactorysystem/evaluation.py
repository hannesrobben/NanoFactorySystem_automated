""" Evaluations on top of ``ExperimentFile`` (T67): structure heights against the target first.

Decision of 2026-12-05 (T67): the first evaluation compares the stitched DHM ``LayerProduct`` of every
measured layer with its target through MIRA's ``evaluate_layer`` (no comparison code here, CLAUDE.md
rule). Further evaluations (voxel sizes, camera before / after, DHM coverage) follow later in the same
pattern: inputs read with :class:`~nanofactorysystem.storage.ExperimentFile`, results stored under
``/analysis`` with their parameters, comparable over the experiments of a substrate.

- :func:`layer_groups`: the stored DHM groups (``/dhm_groups``) with structure, layer and phase.
- :func:`evaluate_structure_heights`: one ``DeviationReport`` per layer group, stored as
  ``/analysis/structures/<structure>/structure_heights_layer<NNN>`` (arrays of the report, its header,
  the statistics and the parameters as attributes). The target comes from the caller (a mapping or a
  callable ``(structure, layer_id) → LayerTarget``; the target rasteriser of T89 will provide it).
- :func:`compare_over_substrate`: the statistics of every stored height evaluation of a substrate's
  experiments as table rows.

``mira`` is optional: the default evaluator imports it on first use and says how to install it; tests
pass their own evaluator. The layout of the results is the one T90 uses for its reports.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import numpy as np

__all__ = ["EVALUATION_NAME", "HeightEvaluation", "layer_groups", "mira_evaluator", "evaluate_structure_heights",
           "compare_over_substrate", "result_name"]

log = logging.getLogger(__name__)

EVALUATION_NAME = "structure_heights"
#: Statistics of a ``DeviationReport`` copied into the comparison table.
TABLE_KEYS = ("rmse", "mae", "sigma", "mean", "n_valid")


def result_name(layer_id: int) -> str:
    """ Name of the stored height evaluation of one layer. """

    return f"{EVALUATION_NAME}_layer{int(layer_id):03d}"


@dataclass
class HeightEvaluation:
    """ One evaluated layer: where it is stored and its statistics (``None`` + reason when skipped). """

    structure: str
    layer_id: int
    group_id: str
    path: Optional[str] = None
    stats: dict = field(default_factory=dict)
    skipped: str = ""


def layer_groups(experiment_file, *, structure: Optional[str] = None, kinds=("layer",),
                 phases=("layer", "after")) -> list[dict]:
    """ Stored DHM groups with ``group_id``, ``structure``, ``layer_id``, ``phase``, ``kind``.

    Parameters
    ----------
    experiment_file : ExperimentFile
    structure : str, optional
        Only this structure.
    kinds, phases : tuple of str
        Group kinds and capture phases to keep (backgrounds and "before" captures are skipped).
    """

    rows = []
    for group_id in experiment_file._store_call("dhm_groups"):
        _, _, info = experiment_file._store_call("read_layer_product", group_id)
        row = {"group_id": group_id, "structure": str(info.get("structure", "")),
               "layer_id": int(info.get("layer_id", -1)), "phase": str(info.get("phase", "")),
               "kind": str(info.get("kind", ""))}
        if structure is not None and row["structure"] != structure:
            continue
        if row["kind"] in kinds and row["phase"] in phases:
            rows.append(row)
    return sorted(rows, key=lambda r: (r["structure"], r["layer_id"], r["group_id"]))


def mira_evaluator(header: dict, buffers: dict, target: Any, context: Mapping, settings: Mapping):
    """ Default evaluator: MIRA ``evaluate_layer`` → ``(report header, {name: array})``.

    Raises
    ------
    ImportError
        If ``mira`` is not installed (``pip install mira`` from the MIRA repository).
    """

    try:
        from mira.api import evaluate_layer
        from mira.products import LayerProduct
    except ImportError as exc:  # optional dependency (CLAUDE.md)
        raise ImportError("the structure-height evaluation needs mira (install it from the MIRA repository) "
                          f"or an evaluator passed explicitly: {exc}") from exc
    product = LayerProduct.from_message(header, [buffers[d["name"]] for d in header.get("buffers", [])])
    report = evaluate_layer(product, target, context=dict(context), settings=dict(settings))
    report_header, report_buffers = report.to_message()
    return report_header, dict(report_buffers)


def evaluate_structure_heights(path, targets, *, evaluator: Optional[Callable] = None,
                               settings: Optional[Mapping] = None, context: Optional[Mapping] = None,
                               structure: Optional[str] = None, wait_s: float = 0.0) -> list[HeightEvaluation]:
    """ Compare every measured layer product with its target and store the reports (T67).

    Parameters
    ----------
    path : path-like
        ``experiment.h5`` or the experiment folder.
    targets : mapping or callable
        ``{(structure, layer_id): LayerTarget}`` or ``targets(structure, layer_id)``; a missing target
        (None / absent) skips the layer with the reason in the result.
    evaluator : callable, optional
        ``evaluator(header, buffers, target, context, settings) → (report header, {name: array})``;
        default :func:`mira_evaluator`.
    settings, context : mapping, optional
        Passed to the evaluator (``evaluate_layer`` settings and context such as ``phase_sign``) and
        stored with the result.
    structure : str, optional
        Only this structure.
    wait_s : float
        How long to wait for the file lock if an experiment process holds it.

    Returns
    -------
    list of HeightEvaluation
    """

    from nanofactorysystem.storage import ExperimentFile

    path = Path(path)
    experiment_file = ExperimentFile(path / "experiment.h5" if path.is_dir() else path)
    evaluator = evaluator or mira_evaluator
    settings, context = dict(settings or {}), dict(context or {})
    lookup = targets if callable(targets) else (lambda s, l: targets.get((s, l)))
    results = []
    for row in layer_groups(experiment_file, structure=structure):
        entry = HeightEvaluation(row["structure"], row["layer_id"], row["group_id"])
        target = lookup(row["structure"], row["layer_id"])
        if target is None:
            entry.skipped = "no target"
            results.append(entry)
            continue
        header, buffers, _ = experiment_file._store_call("read_layer_product", row["group_id"])
        report_header, arrays = evaluator(header, buffers, target, context, settings)
        stats = dict(report_header.get("stats") or {})
        entry.stats = stats
        entry.path = experiment_file.save_result(
            result_name(row["layer_id"]), {name: np.asarray(a) for name, a in arrays.items()},
            attrs={"evaluation": EVALUATION_NAME, "group_id": row["group_id"], "layer_id": row["layer_id"],
                   "phase": row["phase"], "report": report_header, "stats": stats, "settings": settings,
                   "context": context, "evaluator": getattr(evaluator, "__name__", type(evaluator).__name__)},
            structure=row["structure"], wait_s=wait_s)
        log.info(f"{row['structure']} layer {row['layer_id']}: stored {entry.path}")
        results.append(entry)
    return results


def compare_over_substrate(root, substrate: str, *, structure: Optional[str] = None) -> list[dict]:
    """ Statistics of every stored height evaluation of a substrate's experiments (T67).

    Parameters
    ----------
    root : path-like
        Data root (see ``find_experiments``).
    substrate : str
        Substrate label or UUID.
    structure : str, optional
        Only this structure name.

    Returns
    -------
    list of dict
        One row per experiment, structure and layer: ``experiment``, ``folder``, ``structure``,
        ``layer_id``, ``group_id`` and the statistics of :data:`TABLE_KEYS` (None if absent).
    """

    from nanofactorysystem.storage import ExperimentFile
    from nanofactorysystem.storage.substrate_store import find_experiments

    rows = []
    for entry in find_experiments(Path(root), substrate=substrate):
        file = Path(entry["folder"]) / "experiment.h5"
        if not file.is_file():
            continue
        experiment_file = ExperimentFile(file)
        prefix = "/analysis/structures/"
        for result_path in experiment_file.results():
            if not result_path.startswith(prefix) or f"/{EVALUATION_NAME}_layer" not in result_path:
                continue
            name_of_structure, name = result_path[len(prefix):].split("/", 1)
            if structure is not None and name_of_structure != structure:
                continue
            _, attrs = experiment_file.load_result(name, structure=name_of_structure)
            stats = dict(attrs.get("stats") or {})
            rows.append({"experiment": entry.get("label") or Path(entry["folder"]).name,
                         "folder": str(entry["folder"]), "structure": name_of_structure,
                         "layer_id": int(attrs.get("layer_id", -1)), "group_id": attrs.get("group_id", ""),
                         **{key: stats.get(key) for key in TABLE_KEYS}})
    return rows
