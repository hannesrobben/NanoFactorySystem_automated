"""Planning state of the system GUI without Qt (T193, T194; design ``docs/design/SYSTEM_GUI.md``).

:class:`SpecModel` holds the working copy of an ``ExperimentSpec`` and its undo history as
snapshots of ``to_json()`` (decision S-G6: the spec is small). Every edit goes through the model,
which validates with the core (``spec.resolved()``, ``spec_layout``, substrate ``check_layout``)
and reports the core's messages unchanged. Saving writes the spec through ``ExperimentSpec.save``.

Coordinates are today's stage µm, exactly as ``layout_figure`` draws them (axis rule of
2026-12-02): nothing is moved or mirrored here.
"""

from __future__ import annotations

import copy
import dataclasses
import json
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

__all__ = ["SpecModel", "STRUCTURE_COLUMNS", "structure_row", "validation_messages"]

#: Columns of the structure table: (field, header).
STRUCTURE_COLUMNS = (("name", "Name"), ("structure_type", "Type"), ("power_mw", "Power [mW]"),
                     ("axes", "Axes"), ("repeat", "Repetitions"), ("strategy", "Strategy"))

#: Fields of ``StructureSpec`` that can be edited for several structures at once.
BULK_FIELDS = ("power_mw", "axes", "repeat", "strategy")


def structure_row(structure: Any) -> list[str]:
    """Text of one table row."""
    out = []
    for name, _ in STRUCTURE_COLUMNS:
        value = getattr(structure, name, None)
        if hasattr(value, "name"):
            value = value.name
        out.append("" if value is None else str(value))
    return out


def validation_messages(spec: Any) -> list[str]:
    """Problems the core finds in ``spec`` (empty list: valid)."""
    from ..layout import spec_layout

    messages = []
    try:
        resolved = spec.resolved()
    except Exception as exc:  # noqa: BLE001 - the core's validation message is the content
        return [f"{type(exc).__name__}: {exc}"]
    try:
        layout = spec_layout(resolved)
    except Exception as exc:  # noqa: BLE001
        return [f"{type(exc).__name__}: {exc}"]
    named = {name for cell in layout.cells for name in cell.structures}
    for structure in spec.structures:
        if structure.name and structure.name not in named:
            messages.append(f"Structure {structure.name!r} has no grid cell (grid too small?).")
    return messages


class SpecModel:
    """Working copy of an ``ExperimentSpec`` with undo / redo snapshots.

    Parameters
    ----------
    spec : ExperimentSpec
    path : path-like, optional
        Where it was loaded from (saving writes there unless another path is given).
    """

    def __init__(self, spec: Any, path: str | Path | None = None):
        self.spec = spec
        self.path = Path(path) if path else None
        self._undo: list[str] = []
        self._redo: list[str] = []
        self.dirty = False

    # -- persistence -------------------------------------------------------------------------
    @classmethod
    def load(cls, path: str | Path) -> "SpecModel":
        """Load a spec project file (``ExperimentSpec.load``)."""
        from ..experiment_spec import ExperimentSpec

        return cls(ExperimentSpec.load(Path(path)), path)

    def save(self, path: str | Path | None = None) -> Path:
        """Save the spec (``ExperimentSpec.save``); refuses a spec the core finds invalid."""
        problems = validation_messages(self.spec)
        if problems:
            raise ValueError("The experiment is not valid:\n" + "\n".join(problems))
        target = Path(path) if path else self.path
        if target is None:
            raise ValueError("no file name given")
        written = self.spec.save(target)
        self.path, self.dirty = Path(written), False
        return Path(written)

    # -- snapshots ---------------------------------------------------------------------------
    def _snapshot(self) -> str:
        return json.dumps(self.spec.to_json(), sort_keys=True, default=str)

    def _restore(self, snapshot: str) -> None:
        from ..experiment_spec import ExperimentSpec

        folder = self.path.parent if self.path else None
        self.spec = ExperimentSpec.from_json(json.loads(snapshot), folder)

    def _apply(self, new_spec: Any) -> Any:
        """Replace the spec after validating it with the core; returns the messages."""
        before = self._snapshot()
        problems = []
        try:
            new_spec.resolved()
        except Exception as exc:  # noqa: BLE001 - refuse an edit the core cannot resolve
            raise ValueError(f"{type(exc).__name__}: {exc}") from exc
        self._undo.append(before)
        self._redo.clear()
        self.spec = new_spec
        self.dirty = True
        problems = validation_messages(new_spec)
        return problems

    @property
    def can_undo(self) -> bool:
        """True when an undo step exists."""
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        """True when a redo step exists."""
        return bool(self._redo)

    def undo(self) -> None:
        """Go back one edit."""
        if self._undo:
            self._redo.append(self._snapshot())
            self._restore(self._undo.pop())
            self.dirty = True

    def redo(self) -> None:
        """Redo an undone edit."""
        if self._redo:
            self._undo.append(self._snapshot())
            self._restore(self._redo.pop())
            self.dirty = True

    # -- edits -------------------------------------------------------------------------------
    def set_experiment(self, **changes: Any) -> list[str]:
        """Change fields of the experiment."""
        return self._apply(dataclasses.replace(self.spec, **changes))

    def set_structures(self, indices: Iterable[int], **changes: Any) -> list[str]:
        """Set the same field values on several structures (multi-edit, IQprep bulk edit)."""
        unknown = set(changes) - {f.name for f in dataclasses.fields(self.spec.structures[0])} \
            if self.spec.structures else set()
        if unknown:
            raise ValueError(f"unknown structure fields {sorted(unknown)}")
        structures = list(self.spec.structures)
        for i in indices:
            structures[i] = dataclasses.replace(structures[i], **changes)
        return self._apply(dataclasses.replace(self.spec, structures=structures))

    def replace_structure(self, index: int, structure: Any) -> list[str]:
        """Replace one structure (structure editor)."""
        structures = list(self.spec.structures)
        structures[index] = structure
        return self._apply(dataclasses.replace(self.spec, structures=structures))

    def duplicate(self, indices: Sequence[int]) -> list[str]:
        """Append copies of the structures (name suffix ``_copy``)."""
        structures = list(self.spec.structures)
        names = {s.name for s in structures}
        for i in sorted(indices):
            new = copy.deepcopy(structures[i])
            name = f"{new.name}_copy"
            n = 2
            while name in names:
                name, n = f"{new.name}_copy{n}", n + 1
            names.add(name)
            structures.append(dataclasses.replace(new, name=name))
        return self._apply(dataclasses.replace(self.spec, structures=structures))

    def remove(self, indices: Sequence[int]) -> list[str]:
        """Remove structures."""
        drop = set(indices)
        structures = [s for i, s in enumerate(self.spec.structures) if i not in drop]
        return self._apply(dataclasses.replace(self.spec, structures=structures))

    def move(self, index: int, step: int) -> list[str]:
        """Move a structure up (−1) or down (+1) in the print order."""
        structures = list(self.spec.structures)
        j = index + step
        if not 0 <= j < len(structures):
            return validation_messages(self.spec)
        structures[index], structures[j] = structures[j], structures[index]
        return self._apply(dataclasses.replace(self.spec, structures=structures))

    # -- views -------------------------------------------------------------------------------
    def layout(self) -> Any:
        """``ExperimentLayout`` of the resolved spec (``spec_layout``, no hardware)."""
        from ..layout import spec_layout

        return spec_layout(self.spec.resolved())

    def cell_of(self, structure_name: str) -> int | None:
        """Index of the grid cell holding a structure."""
        for cell in self.layout().cells:
            if structure_name in cell.structures:
                return cell.index
        return None

    def structures_in(self, cell_indices: Iterable[int]) -> list[int]:
        """Structure indices placed in the given cells."""
        cells = {c.index: c for c in self.layout().cells}
        names = {name for i in cell_indices if i in cells for name in cells[i].structures}
        return [i for i, s in enumerate(self.spec.structures) if s.name in names]
