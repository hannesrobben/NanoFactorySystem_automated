##########################################################################
# Copyright (c) 2026 Hannes Robben                                       #
# <hannes.robben@phoenixd.uni-hannover.de>                               #
# This program is free software under the terms of the MIT license.      #
##########################################################################
"""Experiment summary: what was printed with which parameters (design §10, T49)."""
import datetime
from typing import Any, Optional

from ..time_estimate import format_duration
from .records import ExperimentRecord, StructureRecord

SUMMARY_NAME = "experiment_summary.json"

# Structure types that are markers of the experiment, not user structures
MARKER_TYPES = ("CORNER", "QRCODE")

# Constructor arguments of the drawing classes that hold slice, hatch, velocity and power
SLICE_KEYS = ("slice_size", "slice_size_opt", "layer_height")
HATCH_KEYS = ("hatch_size", "hatch_distance", "hatch_dist", "hatch_size_opt")
VELOCITY_KEYS = ("velocity", "scan_speed_um_s", "horizontal_velocity", "F")
POWER_KEYS = ("power", "power_val")

COLUMNS = ("name", "type", "x_um", "y_um", "slice_um", "hatch_um", "power_mw", "layer_power_mw", "velocity",
           "velocity_unit", "estimated_s", "duration_s",
           "voxel_width_um", "voxel_height_um", "ifov", "dhm", "camera", "n_layers", "printed_layers", "status")


def _first_number(arguments: dict, keys) -> Optional[float]:
    for key in keys:
        value = arguments.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    return None


def _seconds_between(start: str, end: str) -> Optional[float]:
    """ Seconds between two ISO 8601 timestamps, None if one is missing. """

    if not start or not end:
        return None
    parse = lambda text: datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))  # noqa: E731
    return (parse(end) - parse(start)).total_seconds()


def _estimated(record: ExperimentRecord, name: str) -> Optional[float]:
    """ Expected seconds of a structure from the stored time estimate (T28), None without estimate. """

    if not record.time_estimate:
        return None
    layers = record.time_estimate.get("structures", {}).get(name)
    return float(sum(layers)) if layers is not None else None


def _power_range(powers: list[float]) -> Optional[str]:
    """ ``"<min>-<max>"`` of the layer powers (or the single value), None without power per layer. """

    if not powers:
        return None
    low, high = min(powers), max(powers)
    return f"{low:g}" if low == high else f"{low:g}-{high:g}"


def print_parameters(structure: StructureRecord) -> dict[str, Any]:
    """ Return slice, hatch, velocity and power of a structure from its constructor arguments.

    The drawing classes name these parameters differently (``slice_size``,
    ``hatch_size``/``hatch_distance``, ``velocity``/``F``/``scan_speed_um_s``,
    …); the first known name wins, missing values are None.

    Parameters
    ----------
    structure : StructureRecord

    Returns
    -------
    dict
        ``slice_um``, ``hatch_um``, ``velocity``, ``velocity_unit``,
        ``power_mw``, ``voxel_width_um`` and ``voxel_height_um``. Slicer
        structures (``Model3D_Slicer``) report the slice and hatch size they
        were sliced with (after voxel compensation, T54) and the voxel size
        used (None without voxel data). The velocity is given as passed to
        the structure; ``velocity_unit`` is ``"mm/s"`` for IFOV structures
        (``IFOV_Lines`` and the structures built on it) and ``"um/s"``
        otherwise; for ``Model3D_Slicer`` values below 500 are mm/s (its IFOV
        convention). The power
        is the power the structure itself sets (IFOV structures), else the
        power set for the structure before printing (design decision D5).
    """

    config = structure.config if isinstance(structure.config, dict) else {}
    arguments = config.get("__init__", {})
    slicing = (config.get("params") or {}).get("slicing") or {}
    voxel = config.get("voxel") or {}
    if slicing:  # Model3D_Slicer: own JSON format with the job parameters
        arguments = {"slice_size": slicing.get("layer_height_um"), "hatch_size": slicing.get("hatch_spacing_um"),
                     "velocity": config.get("velocity"), "power": config.get("power")}
    own_power = _first_number(arguments, POWER_KEYS)
    velocity = _first_number(arguments, VELOCITY_KEYS)
    ifov_class = "IFOV" in structure.structure_class.rsplit(".", 1)[-1].upper()
    if slicing:  # IFOV convention of Model3D_Slicer: 500–25000 in um/s, smaller values in mm/s
        ifov_class = velocity is not None and velocity < 500
    return {
        "voxel_width_um": _first_number(voxel, ("width_um",)),
        "voxel_height_um": _first_number(voxel, ("height_um",)),
        "slice_um": _first_number(arguments, SLICE_KEYS),
        "hatch_um": _first_number(arguments, HATCH_KEYS),
        "velocity": velocity,
        "velocity_unit": "mm/s" if ifov_class else "um/s",
        "power_mw": own_power if own_power is not None else structure.power_mw,
    }


def _printing_duration(record: ExperimentRecord) -> Optional[float]:
    """ Seconds from the start of the first printed structure to the end of the last one, None before. """

    started = [s.started for s in record.structures if s.started]
    ended = [s.ended for s in record.structures if s.ended]
    if not started or not ended:
        return None
    return _seconds_between(min(started), max(ended))


def _dhm_config(record: ExperimentRecord) -> Optional[dict]:
    """ DHM configuration of the latest session that recorded one (T79), or None. """

    sessions = (record.dhm or {}).get("sessions") or {}
    if not sessions:
        return None
    latest = sessions[sorted(sessions)[-1]]
    pixel = latest.get("pixel_um")
    return {"adapter": latest.get("adapter", ""), "parameter_set_id": latest.get("parameter_set_id", ""),
            "config_hash": latest.get("config_hash", ""),
            "pixel_um": [float(v) for v in pixel] if pixel is not None else None,
            "pixel_source": latest.get("pixel_source", ""), "service_version": latest.get("service_version", "")}


def summary(record: ExperimentRecord, dhm_coverage: Optional[dict] = None) -> dict[str, Any]:
    """ Return the summary of an experiment.

    Parameters
    ----------
    record : ExperimentRecord
    dhm_coverage : dict, optional
        DHM coverage per structure (``ExperimentStore.dhm_coverage()``, T209,
        decision SI1); stored as ``dhm_coverage`` when not empty.

    Returns
    -------
    dict
        Experiment fields (``experiment_uuid``, ``experiment_label``,
        ``substrate_label``, ``objective``, ``setup``, ``drop_direction``,
        ``plane_fit_mode``, ``program_source``, ``dhm_usage``, ``camera_capture``, ``started``,
        ``status``, ``estimated_s`` and ``duration_s``: expected and actual
        printing time, T28), ``dhm_config`` (DHM configuration of the latest
        session, T79: ``adapter``, ``parameter_set_id``, ``config_hash``,
        ``pixel_um``, ``pixel_source``, ``service_version``; only present when
        the file has a DHM record), ``dhm_coverage`` (only when given and not
        empty) and ``structures``, one row per user structure (corners
        and QR code excluded) with the keys in :data:`COLUMNS`.
    """

    parameters = record.parameters
    dhm = bool(parameters.get("dhm_usage", False))
    camera = bool(parameters.get("camera_capture", True))  # files before T45 always took camera images
    rows = []
    for structure in record.structures:
        if structure.type in MARKER_TYPES:
            continue
        printed = sum(1 for event in record.progress.get(structure.name, []) if event.get("status") == "ok")
        rows.append({
            "name": structure.name,
            "type": structure.type,
            "x_um": structure.center_um[0],
            "y_um": structure.center_um[1],
            **print_parameters(structure),
            "layer_power_mw": _power_range(structure.layer_powers_mw),
            "estimated_s": _estimated(record, structure.name),
            "duration_s": _seconds_between(structure.started, structure.ended),
            "ifov": structure.setup == "IFOV_on",
            "dhm": dhm,
            "camera": camera,
            "n_layers": structure.n_layers,
            "printed_layers": printed,
            "status": structure.status,
        })
    data = {
        "experiment_uuid": record.uuid,
        "experiment_label": record.label,
        "substrate_label": record.substrate_label,
        "objective": record.objective.get("key", ""),
        "setup": parameters.get("setup", ""),
        "drop_direction": parameters.get("drop_direction", ""),
        "plane_fit_mode": parameters.get("plane_fit_mode"),
        "program_source": parameters.get("program_source", "DRAWING"),
        "dhm_usage": dhm,
        "camera_capture": camera,
        "started": record.created,
        "status": record.status,
        "estimated_s": float(record.time_estimate["total_s"]) if record.time_estimate else None,
        "duration_s": _printing_duration(record),
        "structures": [{column: row[column] for column in COLUMNS} for row in rows],
    }
    dhm_config = _dhm_config(record)
    if dhm_config:  # only with a DHM record, so the stored summary of older experiments stays the same
        data["dhm_config"] = dhm_config
    if dhm_coverage:  # only with service captures, so summaries without them stay the same
        data["dhm_coverage"] = dhm_coverage
    return data


def _coverage_line(name: str, item: dict) -> str:
    """ One log line with the DHM coverage of a structure (T209). """

    def part(label: str, counts: dict) -> str:
        if not counts.get("planned"):
            return ""
        text = f"{label} {counts['acknowledged']}/{counts['planned']} acknowledged"
        extra = [f"{counts[key]} {key}" for key in ("stored", "pending", "failed", "missing") if counts.get(key)]
        return text + (f" ({', '.join(extra)})" if extra else "")

    parts = [p for p in (part("captures", item["captures"]), part("groups", item["groups"])) if p]
    line = f"DHM {name}: " + "; ".join(parts)
    if item.get("first_loss"):
        line += f"; first loss: {item['first_loss']}"
    return line


def format_table(data: dict[str, Any]) -> str:
    """ Format a summary as fixed-width text table for the log.

    Parameters
    ----------
    data : dict
        Result of :func:`summary`.

    Returns
    -------
    str
        A header line with the experiment and one line per structure.
    """

    def text(value) -> str:
        if value is None:
            return "-"
        if isinstance(value, bool):
            return "yes" if value else "no"
        if isinstance(value, float):
            return f"{value:g}"
        return str(value)

    header = (f"Experiment {data['experiment_uuid']} {data['experiment_label']} ({data['objective']}, "
              f"{data['setup']}, drop {data['drop_direction']}, status {data['status']})")
    if data.get("estimated_s") is not None:
        header += (f"; printing time expected {format_duration(data['estimated_s'])}, actual "
                   f"{format_duration(data.get('duration_s'))}")
    dhm = data.get("dhm_config")
    if dhm:
        pixel = "x".join(f"{v:g}" for v in dhm["pixel_um"]) if dhm.get("pixel_um") else "-"
        header += (f"; DHM {dhm['adapter']} {dhm['parameter_set_id'] or '-'} "
                   f"({(dhm['config_hash'] or '-')[:8]}), pixel {pixel} um ({dhm['pixel_source']})")
    rows = [[text(row[column]) for column in COLUMNS] for row in data["structures"]]
    widths = [max([len(column)] + [len(row[i]) for row in rows]) for i, column in enumerate(COLUMNS)]
    lines = [header, "  ".join(column.ljust(w) for column, w in zip(COLUMNS, widths))]
    lines += ["  ".join(value.ljust(w) for value, w in zip(row, widths)) for row in rows]
    if not rows:
        lines.append("(no user structures)")
    lines += [_coverage_line(name, item) for name, item in (data.get("dhm_coverage") or {}).items()]
    return "\n".join(lines)
