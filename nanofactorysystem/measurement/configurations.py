""" Optical configuration and parameter set of the DHM service per objective and phase (T210).

Decision of the maintainer (2026-12-05): one parameter set per objective **and** phase; further
configurations can be added later; the fixed instrument parameters (camera, objective pixel size,
wavelength) are identical across all materials and phases of one objective — only the material- /
phase-dependent part (z, refractive indices, unwrapping, …) differs.

    configurations = DhmConfigurations.from_mapping({
        "Zeiss 63x": {"optical_config": "zeiss_63x",
                      "parameter_sets": {"default": "zeiss63x_insitu.json", "after": "zeiss63x_developed.json"}},
    }, folder=spec_folder)
    optical_config, parameter_set = configurations.select("Zeiss 63x", "layer")   # falls back to "default"

An objective / phase without a set (and without ``default``) is refused (no guessing, G7).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

__all__ = ["INSTRUMENT_KEYS", "DhmConfigurationError", "DhmConfigurations"]

#: Parameter-set fields that must be equal for every set of one objective (instrument constants).
INSTRUMENT_KEYS = ("camera", "objective", "wavelength_um")


class DhmConfigurationError(ValueError):
    """ No configuration for an objective / phase, or inconsistent instrument constants. """


def _load(value: Any, folder: Optional[Path]) -> dict:
    if isinstance(value, Mapping):
        return dict(value)
    path = Path(value)
    if not path.is_absolute() and folder is not None:
        path = Path(folder) / path
    return json.loads(path.read_text(encoding="utf-8"))


@dataclass
class DhmConfigurations:
    """ ``{objective: {"optical_config": str, "parameter_sets": {phase: ParameterSet dict}}}``. """

    entries: dict = field(default_factory=dict)

    @classmethod
    def from_mapping(cls, mapping: Mapping[str, Any] | None, *, folder: Optional[Path] = None) -> "DhmConfigurations":
        """ Build from a mapping whose parameter sets are dicts or JSON file paths (relative to ``folder``). """
        entries = {}
        for objective, entry in dict(mapping or {}).items():
            if "optical_config" not in entry or "parameter_sets" not in entry:
                raise DhmConfigurationError(f"{objective}: needs 'optical_config' and 'parameter_sets'")
            sets = {str(phase): _load(value, folder) for phase, value in dict(entry["parameter_sets"]).items()}
            entries[str(objective)] = {"optical_config": str(entry["optical_config"]), "parameter_sets": sets}
        configurations = cls(entries)
        configurations.check_instrument_constants()
        return configurations

    def check_instrument_constants(self) -> None:
        """ Raise if the instrument constants of one objective differ between its parameter sets. """
        for objective, entry in self.entries.items():
            sets = entry["parameter_sets"]
            reference_phase, reference = next(iter(sets.items()), (None, None))
            for phase, parameter_set in sets.items():
                for key in INSTRUMENT_KEYS:
                    if parameter_set.get(key) != reference.get(key):
                        raise DhmConfigurationError(
                            f"{objective}: '{key}' differs between the parameter sets '{reference_phase}' and "
                            f"'{phase}'; instrument constants must be the same for every material and phase "
                            f"(decision 2026-12-05) — fix the parameter set files")

    def add(self, objective: str, phase: str, parameter_set: Mapping, optical_config: Optional[str] = None) -> None:
        """ Add (or replace) the set of one objective / phase (later configurations). """
        entry = self.entries.setdefault(objective, {"optical_config": optical_config or "", "parameter_sets": {}})
        if optical_config:
            entry["optical_config"] = optical_config
        entry["parameter_sets"][phase] = dict(parameter_set)
        self.check_instrument_constants()

    def select(self, objective: str, phase: Optional[str]) -> tuple[str, dict]:
        """ ``(optical_config, parameter_set)`` for an objective and phase (fallback ``default``). """
        entry = self.entries.get(objective)
        if entry is None:
            raise DhmConfigurationError(f"no DHM configuration for objective {objective!r} (known: "
                                        f"{sorted(self.entries) or 'none'}); add one before measuring")
        sets = entry["parameter_sets"]
        parameter_set = sets.get(phase or "default", sets.get("default"))
        if parameter_set is None:
            raise DhmConfigurationError(f"{objective}: no parameter set for phase {phase!r} and no 'default' "
                                        f"(known: {sorted(sets)})")
        return entry["optical_config"], parameter_set

    def __bool__(self) -> bool:
        return bool(self.entries)
