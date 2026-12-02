##########################################################################
# Copyright (c) 2026 Hannes Robben                                       #
# <hannes.robben@phoenixd.uni-hannover.de>                               #
# This program is free software under the terms of the MIT license.      #
##########################################################################
"""UI metadata of configuration dataclasses (T186, decision GUI-E4).

GUI forms are generated from the configuration classes. Every field may carry
metadata under the key ``"ui"`` of ``dataclasses.field(metadata=...)``; the keys
are defined here and nowhere else:

========== =============================================================
key        meaning
========== =============================================================
label      short text of the form row
unit       physical unit (one of :data:`UNIT_SUFFIXES`); the field name
           ends with the matching suffix (``_um``, ``_s``, ``_mw``, …)
min, max   inclusive range a form accepts; every value in it passes the
           validation of the class
step       increment of a spin box
decimals   decimals shown
help       one or two sentences (tool tip)
section    group of the form
advanced   hidden behind "advanced" in a simple form
choices    allowed values of a text or enum field
========== =============================================================

All keys are optional; a field without metadata gets a form row from its name
and type. The metadata changes no behaviour: validation stays in the classes.

Examples
--------
>>> from dataclasses import dataclass
>>> @dataclass
... class Example:
...     width_um: float = ui_field(10.0, label="Width", unit="µm", min=0.0)
>>> field_ui(Example)["width_um"]["unit"]
'µm'
"""
from __future__ import annotations

import dataclasses
from typing import Any

__all__ = ["UI_KEYS", "UNIT_SUFFIXES", "field_ui", "ui", "ui_field"]

#: The metadata keys of a form row (GUI-E4).
UI_KEYS = ("label", "unit", "min", "max", "step", "decimals", "help", "section", "advanced", "choices")

#: Unit → suffix the field name carries (units in names, system convention).
UNIT_SUFFIXES = {
    "µm": "_um",
    "nm": "_nm",
    "mm": "_mm",
    "s": "_s",
    "µs": "_us",
    "mW": "_mw",
    "deg": "_deg",
    "µm/s": "_um_s",
    "mm/s": "_mm_s",
    "px": "_px",
}


def ui(**metadata: Any) -> dict:
    """ Metadata dict for ``dataclasses.field(metadata=...)``.

    Parameters
    ----------
    **metadata
        Keys of :data:`UI_KEYS`.

    Returns
    -------
    dict
        ``{"ui": {...}}``.

    Raises
    ------
    ValueError
        For an unknown key or unit, or ``min > max``.
    """

    unknown = sorted(set(metadata) - set(UI_KEYS))
    if unknown:
        raise ValueError(f"Unknown UI metadata keys {unknown}; allowed: {list(UI_KEYS)}")
    unit = metadata.get("unit")
    if unit is not None and unit not in UNIT_SUFFIXES:
        raise ValueError(f"Unknown unit {unit!r}; known: {sorted(UNIT_SUFFIXES)}")
    low, high = metadata.get("min"), metadata.get("max")
    if low is not None and high is not None and low > high:
        raise ValueError(f"min {low} > max {high}")
    if "choices" in metadata:
        metadata["choices"] = tuple(metadata["choices"])
    return {"ui": dict(metadata)}


def ui_field(default: Any = dataclasses.MISSING, *, default_factory: Any = dataclasses.MISSING,
             metadata: dict | None = None, **ui_metadata: Any):
    """ ``dataclasses.field`` with UI metadata.

    Parameters
    ----------
    default, default_factory
        As for ``dataclasses.field``.
    metadata : dict, optional
        Further metadata (merged; the key ``"ui"`` is reserved).
    **ui_metadata
        Keys of :data:`UI_KEYS`.

    Returns
    -------
    dataclasses.Field
    """

    merged = dict(metadata or {})
    merged.update(ui(**ui_metadata))
    if default_factory is not dataclasses.MISSING:
        return dataclasses.field(default_factory=default_factory, metadata=merged)
    return dataclasses.field(default=default, metadata=merged)


def field_ui(cls_or_instance: Any) -> dict[str, dict]:
    """ UI metadata of every field of a dataclass, in field order (empty dict without metadata). """

    return {f.name: dict(f.metadata.get("ui", {})) for f in dataclasses.fields(cls_or_instance)}
