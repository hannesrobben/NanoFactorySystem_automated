"""DHM measurement recipes (T85, ``docs/design/DHM_SERVICE_INTEGRATION.md`` §5).

``DhmRecipe`` is this side of the contract ``MeasurementRecipe``: what to measure
for one capture. ``RecipeSet`` holds the experiment default with overrides per
phase (``before``, ``layer``, ``after``), per structure, and per structure and
phase; ``RecipeSet.resolve(structure, phase)`` gives the effective recipe.

Unknown keys are kept in ``DhmRecipe.extra`` and sent to the service untouched,
so new modes on the DHM-PC need no change here. In ``legacy_raw`` only
``n_frames`` has an effect.
"""
from __future__ import annotations

import copy
import dataclasses
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional

from ..ui_meta import ui_field

__all__ = [
    "DhmRecipe", "LEGACY_N_FRAMES", "MODES", "PHASES", "RecipeSet", "legacy_n_frames",
]

MODES = ("off", "legacy_raw", "products", "products_and_raw")
PHASES = ("before", "layer", "after")

#: Hologram counts of the legacy mode (before, layer, after): grid structures and corners / QR code.
LEGACY_N_FRAMES = {"grid": {"before": 10, "layer": 10, "after": 20},
                   "marker": {"before": 1, "layer": 1, "after": 11}}

_PRODUCTS_TO_OUTPUTS = {"phase": "phase", "intensity": "intensity_rel", "field": "field", "stability": "stability"}
#: Products that need ``MeasurementRecipe`` 1.1 (DHMConnect DL-A3c); without them the message stays 1.0.
_PRODUCTS_SINCE_1_1 = {"stability"}


def legacy_n_frames(kind: str, phase: str) -> int:
    """ Number of holograms of the legacy mode.

    Parameters
    ----------
    kind : {"grid", "marker"}
        Grid structure, or corner / QR code.
    phase : {"before", "layer", "after"}
    """
    return LEGACY_N_FRAMES[kind][phase]


@dataclass
class DhmRecipe:
    """ Recipe of one DHM capture (fields and defaults of design §5).

    ``n_frames = None`` means the legacy count of the structure kind and phase
    (:func:`legacy_n_frames`). ``group`` holds the settings of the plan
    generator (``fov_um`` and ``size_um`` required, ``PlanSettings`` fields,
    ``seed``, ``single_shot``; T86), or None for one capture per position.
    ``wait_for_evaluation = true`` (unknown key, kept in ``extra`` and sent)
    makes the print wait for the result of each capture (SI2, OM2).
    """

    mode: str = ui_field("legacy_raw", label="Mode", choices=MODES, section="DHM recipe")
    n_frames: Optional[int] = ui_field(None, label="Frames", min=1, step=1, section="DHM recipe",
                                       help="None: the legacy count of the structure kind and phase.")
    selection: dict = ui_field(default_factory=lambda: {"policy": "all", "min_frames": 1}, label="Frame selection",
                               section="DHM recipe", advanced=True)
    metrics: bool = ui_field(True, label="Frame metrics", section="DHM recipe", advanced=True)
    keep_raw: str = ui_field("all", label="Keep raw frames", choices=("none", "rejected", "selected", "all"),
                             section="DHM recipe", advanced=True)
    publication: bool = ui_field(False, label="Publication (transfer all raw data)", section="DHM recipe",
                                 advanced=True)
    raw_transfer: Optional[bool] = ui_field(None, label="Transfer raw frames", section="DHM recipe", advanced=True)
    products: list = ui_field(default_factory=lambda: ["phase", "intensity"], label="Products",
                              choices=tuple(_PRODUCTS_TO_OUTPUTS), section="DHM recipe")
    exposure: dict = ui_field(default_factory=lambda: {"policy": "calibrated", "time_us": None}, label="Exposure",
                              section="DHM recipe", advanced=True)
    background: dict = ui_field(default_factory=lambda: {"policy": "per_structure", "max_age_s": 3600},
                                label="Background", section="DHM recipe", advanced=True)
    z_hint: dict = ui_field(default_factory=lambda: {"source": "parameter_set"}, label="z hint",
                            section="DHM recipe", advanced=True)
    group: Optional[dict] = ui_field(None, label="Group (plan settings)", section="DHM recipe", advanced=True,
                                     help="fov_um and size_um required; None: one capture per position.")
    reference_exclusion: str = ui_field("all_printed", label="Reference exclusion",
                                        choices=("all_printed", "since_background"), section="DHM recipe",
                                        advanced=True)
    unwrap: str = ui_field("fast2d", label="Unwrapping", choices=("fast2d", "least_squares", "none", "temporal"),
                           section="DHM recipe", advanced=True)
    post: dict = ui_field(default_factory=dict, label="Post-processing", section="DHM recipe", advanced=True)
    unavailable: str = ui_field("abort", label="DHM unavailable", choices=("abort", "continue"),
                                section="DHM recipe")
    extra: dict = ui_field(default_factory=dict, label="Other keys", section="DHM recipe", advanced=True)

    def __post_init__(self):
        if self.mode not in MODES:
            raise ValueError(f"DHM recipe mode {self.mode!r} is not one of {MODES}")
        if self.n_frames is not None and int(self.n_frames) < 1:
            raise ValueError(f"n_frames must be at least 1, not {self.n_frames}")
        unknown = set(self.products) - set(_PRODUCTS_TO_OUTPUTS)
        if unknown:
            raise ValueError(f"unknown products {sorted(unknown)} (phase, intensity, field, stability)")
        if self.unavailable not in ("abort", "continue"):
            raise ValueError(f"unavailable must be 'abort' or 'continue', not {self.unavailable!r}")

    # conversion
    @classmethod
    def from_dict(cls, values: Mapping[str, Any]) -> DhmRecipe:
        """ Build a recipe; keys that are not fields go to ``extra``. """
        names = {f.name for f in dataclasses.fields(cls)} - {"extra"}
        known = {k: copy.deepcopy(v) for k, v in values.items() if k in names}
        extra = {**copy.deepcopy(dict(values.get("extra", {}))),
                 **{k: copy.deepcopy(v) for k, v in values.items() if k not in names and k != "extra"}}
        return cls(**known, extra=extra)

    def to_dict(self) -> dict:
        """ All fields plus the unknown keys at top level (the stored form). """
        values = dataclasses.asdict(self)
        extra = values.pop("extra")
        return {**values, **extra}

    def merged(self, changes: Mapping[str, Any]) -> DhmRecipe:
        """ A copy with ``changes`` applied (dict fields are replaced, not merged). """
        return DhmRecipe.from_dict({**self.to_dict(), **dict(changes)})

    def effective_n_frames(self, kind: str, phase: str) -> int:
        """ ``n_frames``, or the legacy count of the structure kind and phase. """
        return int(self.n_frames) if self.n_frames is not None else legacy_n_frames(kind, phase)

    def to_message(self, n_frames: int) -> dict:
        """ The contract ``MeasurementRecipe`` for the service (1.0; 1.1 when it asks for ``stability``).

        Field names of the contract: ``products`` → ``outputs`` (``intensity``
        → ``intensity_rel``), ``exposure.time_us`` → ``exposure_us``, ``post`` →
        ``postprocess``. Unknown keys of ``extra`` are added untouched. The product
        ``stability`` (|<U>| / <|U|> per pixel, OffAxisHolo K24) needs version 1.1
        (T211); messages without it keep 1.0, so older services still accept them.
        """
        exposure = dict(self.exposure)
        time_us = exposure.pop("time_us", None)
        message = {
            "message_type": "MeasurementRecipe",
            "schema_version": "1.1" if _PRODUCTS_SINCE_1_1 & set(self.products) else "1.0",
            "n_frames": int(n_frames), "shift_pattern": None,
            "exposure": {**exposure, "exposure_us": time_us},
            "selection": copy.deepcopy(self.selection), "metrics": bool(self.metrics),
            "outputs": [_PRODUCTS_TO_OUTPUTS[p] for p in self.products],
            "keep_raw": self.keep_raw, "publication": bool(self.publication),
            "reference_exclusion": self.reference_exclusion, "unwrap": self.unwrap,
            "postprocess": [{"name": name, "params": dict(params or {})} for name, params in self.post.items()],
        }
        message.update(copy.deepcopy(self.extra))
        return message

    def ignored_in_legacy(self) -> list[str]:
        """ Fields that differ from the defaults but have no effect in ``legacy_raw``. """
        default = DhmRecipe().to_dict()
        return sorted(k for k, v in self.to_dict().items()
                      if k not in ("mode", "n_frames") and default.get(k, None) != v)


@dataclass
class RecipeSet:
    """ Experiment default recipe with overrides (design §5).

    Resolution order (later wins): ``default`` → ``phases[phase]`` →
    ``structures[structure]`` → ``structure_phases[structure][phase]``. Each
    override is a dict of changed fields.
    """

    default: DhmRecipe = field(default_factory=DhmRecipe)
    phases: dict = field(default_factory=dict)
    structures: dict = field(default_factory=dict)
    structure_phases: dict = field(default_factory=dict)

    def __post_init__(self):
        for phase in list(self.phases) + [p for d in self.structure_phases.values() for p in d]:
            if phase not in PHASES:
                raise ValueError(f"unknown phase {phase!r} (before, layer, after)")
        self.resolve(None, "before")  # validates the default and the phase overrides

    def resolve(self, structure: Optional[str], phase: str) -> DhmRecipe:
        """ Effective recipe of a structure (None: experiment level) in a phase. """
        if phase not in PHASES:
            raise ValueError(f"unknown phase {phase!r} (before, layer, after)")
        recipe = self.default.merged(self.phases.get(phase, {}))
        if structure is not None:
            recipe = recipe.merged(self.structures.get(structure, {}))
            recipe = recipe.merged(self.structure_phases.get(structure, {}).get(phase, {}))
        return recipe

    def to_dict(self) -> dict:
        """ JSON form (stored with the experiment). """
        return {"schema": "nanofactory.dhm_recipes/1", "default": self.default.to_dict(),
                "phases": copy.deepcopy(self.phases), "structures": copy.deepcopy(self.structures),
                "structure_phases": copy.deepcopy(self.structure_phases)}

    @classmethod
    def from_dict(cls, values: Mapping[str, Any]) -> RecipeSet:
        """ Inverse of :meth:`to_dict`. """
        return cls(default=DhmRecipe.from_dict(values.get("default", {})),
                   phases=copy.deepcopy(dict(values.get("phases", {}))),
                   structures=copy.deepcopy(dict(values.get("structures", {}))),
                   structure_phases=copy.deepcopy(dict(values.get("structure_phases", {}))))
