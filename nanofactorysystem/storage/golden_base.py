"""Manifest of the golden base: build once, verify always (T216).

The golden base (``_system/DATENBEDARF_UND_GOLDEN_BASE_2026-12-06.md`` §5) is a versioned, read-only
folder outside the repositories (``GOLDEN_BASE_ROOT``, e.g. ``D:\\DATA\\golden_base\\GB-v1``) with the
layers ``GB-raw``, ``GB-ref``, ``GB-products`` and ``GB-analysis``. ``manifest.json`` in its root lists
every file with SHA-256 and size, plus version, objectives, structures, software commits and the
parameters used. Data are never overwritten: a manifest that exists is never rebuilt; new data get a new
version folder (GB-v2).

Command line::

    python -m nanofactorysystem.storage.golden_base build <root> --version GB-v1 \
        --objective "Zeiss 63x" --structure S1_a ... --software nanofactorysystem=<commit> ...
    python -m nanofactorysystem.storage.golden_base verify <root>
    python -m nanofactorysystem.storage.golden_base export <experiment folder> <root>/GB-raw/<objective>

The manifest part uses the standard library only, so the other repositories can copy the verification;
:func:`export_raw` (experiment file → ``GB-raw``) needs h5py and OpenCV like the rest of the package.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Mapping, Optional

SCHEMA = "nanofactory.golden_base_manifest/1"
MANIFEST = "manifest.json"
LAYERS = ("GB-raw", "GB-ref", "GB-products", "GB-analysis")
ENV_ROOT = "GOLDEN_BASE_ROOT"
_CHUNK = 1 << 20


def sha256_of(path: Path) -> str:
    """ SHA-256 of a file (hex), read in 1 MiB chunks. """

    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(_CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


def _data_files(root: Path) -> list[Path]:
    files = []
    for layer in LAYERS:
        folder = root / layer
        if folder.is_dir():
            files.extend(p for p in sorted(folder.rglob("*")) if p.is_file())
    return files


def build_manifest(root: Path, *, version: str, objectives: Iterable[str] = (), structures: Iterable[str] = (),
                   software: Optional[Mapping[str, str]] = None, parameters: Optional[Mapping] = None,
                   notes: str = "") -> dict:
    """ Write ``manifest.json`` for the files below the four layers of ``root``.

    Parameters
    ----------
    root : Path
        Version folder of the golden base.
    version : str
        Version name, e.g. ``"GB-v1"``.
    objectives, structures : iterable of str
        What the base covers (e.g. ``"Zeiss 63x"``, ``"S1_a"``).
    software : mapping, optional
        Repository → commit of every package that produced data.
    parameters : mapping, optional
        Print parameters, material registry export, calibration files (names or contents).
    notes : str
        Free text.

    Returns
    -------
    dict
        The manifest as written.

    Raises
    ------
    FileExistsError
        If ``manifest.json`` exists (data are never overwritten).
    ValueError
        If no layer folder holds a file.
    """

    root = Path(root)
    target = root / MANIFEST
    if target.exists():
        raise FileExistsError(f"{target} exists; the golden base is never rebuilt, use a new version folder")
    files = _data_files(root)
    if not files:
        raise ValueError(f"no files below {', '.join(LAYERS)} in {root}")
    manifest = {
        "schema": SCHEMA,
        "version": version,
        "created_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "objectives": list(objectives),
        "structures": list(structures),
        "software": dict(software or {}),
        "parameters": dict(parameters or {}),
        "notes": notes,
        "files": [{"path": p.relative_to(root).as_posix(), "sha256": sha256_of(p), "size": p.stat().st_size}
                  for p in files],
    }
    target.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    return manifest


@dataclass
class Verification:
    """ Result of :func:`verify_manifest`.

    Attributes
    ----------
    version : str
    checked : int
        Files listed and compared.
    missing, changed, extra : list of str
        Listed files that are gone, whose SHA-256 or size differs, and files below the layers that the
        manifest does not list.
    """

    version: str
    checked: int = 0
    missing: list = field(default_factory=list)
    changed: list = field(default_factory=list)
    extra: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """ True when nothing is missing, changed or extra. """
        return not (self.missing or self.changed or self.extra)


def load_manifest(root: Path) -> dict:
    """ Read and check the schema of ``manifest.json``.

    Raises
    ------
    FileNotFoundError, ValueError
    """

    data = json.loads((Path(root) / MANIFEST).read_text(encoding="utf-8"))
    if data.get("schema") != SCHEMA:
        raise ValueError(f"unknown manifest schema {data.get('schema')!r} (expected {SCHEMA})")
    return data


def verify_manifest(root: Path, *, layers: Optional[Iterable[str]] = None) -> Verification:
    """ Compare the files of ``root`` with its manifest.

    Parameters
    ----------
    root : Path
        Version folder of the golden base.
    layers : iterable of str, optional
        Only these layers (default all four).

    Returns
    -------
    Verification
    """

    root = Path(root)
    manifest = load_manifest(root)
    wanted = tuple(layers) if layers is not None else LAYERS
    result = Verification(version=manifest["version"])
    listed = set()
    for entry in manifest["files"]:
        if entry["path"].split("/", 1)[0] not in wanted:
            continue
        listed.add(entry["path"])
        path = root / entry["path"]
        result.checked += 1
        if not path.is_file():
            result.missing.append(entry["path"])
        elif path.stat().st_size != entry["size"] or sha256_of(path) != entry["sha256"]:
            result.changed.append(entry["path"])
    for path in _data_files(root):
        relative = path.relative_to(root).as_posix()
        if relative.split("/", 1)[0] in wanted and relative not in listed:
            result.extra.append(relative)
    return result


def golden_base_root() -> Optional[Path]:
    """ ``GOLDEN_BASE_ROOT`` as a path, or None when unset or not a folder (tests then skip). """

    value = os.environ.get(ENV_ROOT)
    return Path(value) if value and Path(value).is_dir() else None


def _plain(value):
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if hasattr(value, "tolist"):
        return value.tolist()
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


CAMPAIGN_FILE = "gb_campaign.jsonl"


def campaign_protocols(experiment_folder: Path) -> dict[str, dict]:
    """ Capture id → protocol entry of ``gb_campaign.jsonl`` (written by
    ``mains/Experiments/golden_base/gb_campaign.py``, T217); empty without the file. """

    path = Path(experiment_folder) / CAMPAIGN_FILE
    result = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                entry = json.loads(line)
                for capture_id in entry.pop("capture_ids", []):
                    result[capture_id] = entry
    return result


def export_raw(experiment_folder: Path, target: Path, *, kinds: Iterable[str] = ("dhm", "camera")) -> list[Path]:
    """ Export the captures of one experiment into a ``GB-raw`` folder.

    Every capture becomes ``<structure>_<phase>_L<layer>_<kind>_<capture id>.tiff`` (all frames of a
    hologram series as pages, native bit depth, lossless) with a ``.json`` sidecar (capture record,
    device parameters, experiment UUID, objective, materials, golden-base protocol: from
    ``gb_campaign.jsonl`` (B–F) or A for the captures taken while printing). ``experiment_record.json`` holds the
    experiment metadata without the captures. Captures without raw frames (DHM service products) are
    listed in ``skipped_captures.json``. Nothing is overwritten.

    Parameters
    ----------
    experiment_folder : Path
        Folder with ``experiment.h5``.
    target : Path
        Output folder, e.g. ``<root>/GB-raw/Zeiss 63x/<experiment name>``.
    kinds : iterable of {"dhm", "camera"}
        Capture kinds to export.

    Returns
    -------
    list of Path
        The written TIFF files.

    Raises
    ------
    FileExistsError
        If an output file exists.
    """

    import dataclasses

    import cv2
    import numpy as np

    from .experiment_file import ExperimentFile

    source = ExperimentFile(Path(experiment_folder) / "experiment.h5")
    record = source.record(include_captures=True)
    target = Path(target)
    target.mkdir(parents=True, exist_ok=True)
    summary = target / "experiment_record.json"
    if summary.exists():
        raise FileExistsError(f"{summary} exists; GB-raw is never overwritten")
    meta = dataclasses.asdict(record)
    meta.pop("captures", None)
    summary.write_text(json.dumps(_plain(meta), indent=2, ensure_ascii=False), encoding="utf-8")
    written, skipped = [], []
    wanted = set(kinds)
    protocols = campaign_protocols(experiment_folder)
    for capture in record.captures:
        if capture.kind not in wanted:
            continue
        stem = f"{capture.structure}_{capture.phase}_L{capture.layer_id}_{capture.kind}_{capture.capture_id}"
        image_path, json_path = target / f"{stem}.tiff", target / f"{stem}.json"
        for path in (image_path, json_path):
            if path.exists():
                raise FileExistsError(f"{path} exists; GB-raw is never overwritten")
        try:
            _, data, device = source.capture(capture.capture_id)
        except KeyError:
            # DHM service capture: products only, the raw frames stay on the DHM-PC (exported there)
            skipped.append({"capture_id": capture.capture_id, "structure": capture.structure,
                            "phase": capture.phase, "reason": "no raw data in the experiment file"})
            continue
        frames = np.asarray(data)
        pages = [frames] if frames.ndim == 2 else list(frames)
        if not cv2.imwritemulti(str(image_path), pages):
            raise OSError(f"could not write {image_path}")
        sidecar = {"capture": capture.to_dict(), "device": _plain(device), "experiment_uuid": record.uuid,
                   "objective": _plain(record.objective), "materials": _plain(record.materials),
                   "frames": len(pages), "shape": list(pages[0].shape), "dtype": str(pages[0].dtype),
                   # protocol A is taken while printing: before = empty field (background), after = object
                   "protocol": protocols.get(capture.capture_id) or {
                       "protocol": "A", "role": "background" if capture.phase == "before" else "object"}}
        json_path.write_text(json.dumps(sidecar, indent=2, ensure_ascii=False), encoding="utf-8")
        written.append(image_path)
    if skipped:
        (target / "skipped_captures.json").write_text(json.dumps(skipped, indent=2), encoding="utf-8")
    return written


def _main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build", help="write manifest.json (never overwrites)")
    build.add_argument("root", type=Path)
    build.add_argument("--version", required=True)
    build.add_argument("--objective", action="append", default=[])
    build.add_argument("--structure", action="append", default=[])
    build.add_argument("--software", action="append", default=[], help="repository=commit")
    build.add_argument("--parameters", type=Path, help="JSON file with the parameters used")
    build.add_argument("--notes", default="")
    verify = commands.add_parser("verify", help="compare the files with manifest.json")
    verify.add_argument("root", type=Path)
    verify.add_argument("--layer", action="append", choices=LAYERS)
    export = commands.add_parser("export", help="experiment.h5 captures -> GB-raw (TIFF + JSON)")
    export.add_argument("experiment", type=Path)
    export.add_argument("target", type=Path)
    export.add_argument("--kind", action="append", choices=("dhm", "camera"))
    args = parser.parse_args(argv)
    if args.command == "export":
        files = export_raw(args.experiment, args.target, kinds=args.kind or ("dhm", "camera"))
        print(f"{len(files)} captures written to {args.target}")
        return 0
    if args.command == "build":
        software = dict(item.split("=", 1) for item in args.software)
        parameters = json.loads(args.parameters.read_text(encoding="utf-8")) if args.parameters else {}
        manifest = build_manifest(args.root, version=args.version, objectives=args.objective,
                                  structures=args.structure, software=software, parameters=parameters,
                                  notes=args.notes)
        print(f"{args.root / MANIFEST}: {len(manifest['files'])} files, version {manifest['version']}")
        return 0
    result = verify_manifest(args.root, layers=args.layer)
    print(f"{result.version}: {result.checked} files checked; missing {len(result.missing)}, "
          f"changed {len(result.changed)}, extra {len(result.extra)}")
    for label, items in (("missing", result.missing), ("changed", result.changed), ("extra", result.extra)):
        for item in items:
            print(f"  {label}: {item}")
    return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(_main())
