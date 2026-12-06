"""Golden base manifest: build once, verify always (T216)."""
import json

import pytest

from nanofactorysystem.storage import golden_base as gb


def _base(root):
    (root / "GB-raw" / "63x").mkdir(parents=True)
    (root / "GB-raw" / "63x" / "S1_a_after.tif").write_bytes(b"\x01\x02" * 100)
    (root / "GB-ref").mkdir()
    (root / "GB-ref" / "steps.csv").write_text("structure,height_um\nS1_a,4.01\n", encoding="utf-8")
    (root / "scratch.txt").write_text("not part of a layer", encoding="utf-8")
    return root


def test_build_and_verify(tmp_path):
    root = _base(tmp_path / "GB-v1")
    manifest = gb.build_manifest(root, version="GB-v1", objectives=["Zeiss 63x"], structures=["S1_a"],
                                 software={"nanofactorysystem": "abc1234"}, parameters={"power_mw": 0.5})
    assert manifest["schema"] == gb.SCHEMA
    assert [f["path"] for f in manifest["files"]] == ["GB-raw/63x/S1_a_after.tif", "GB-ref/steps.csv"]
    assert manifest["files"][0]["size"] == 200
    assert json.loads((root / "manifest.json").read_text(encoding="utf-8"))["version"] == "GB-v1"
    result = gb.verify_manifest(root)
    assert result.ok and result.checked == 2


def test_never_rebuilt(tmp_path):
    root = _base(tmp_path / "GB-v1")
    gb.build_manifest(root, version="GB-v1")
    with pytest.raises(FileExistsError, match="never rebuilt"):
        gb.build_manifest(root, version="GB-v1")


def test_verify_reports_missing_changed_and_extra(tmp_path):
    root = _base(tmp_path / "GB-v1")
    gb.build_manifest(root, version="GB-v1")
    (root / "GB-ref" / "steps.csv").write_text("structure,height_um\nS1_a,9.99\n", encoding="utf-8")
    (root / "GB-raw" / "63x" / "S1_a_after.tif").unlink()
    (root / "GB-products").mkdir()
    (root / "GB-products" / "new.npz").write_bytes(b"x")
    result = gb.verify_manifest(root)
    assert not result.ok
    assert result.missing == ["GB-raw/63x/S1_a_after.tif"]
    assert result.changed == ["GB-ref/steps.csv"]
    assert result.extra == ["GB-products/new.npz"]
    only_raw = gb.verify_manifest(root, layers=["GB-raw"])
    assert only_raw.missing and not only_raw.changed and not only_raw.extra


def test_empty_base_and_wrong_schema(tmp_path):
    with pytest.raises(ValueError, match="no files"):
        gb.build_manifest(tmp_path, version="GB-v0")
    (tmp_path / "manifest.json").write_text('{"schema": "other"}', encoding="utf-8")
    with pytest.raises(ValueError, match="schema"):
        gb.verify_manifest(tmp_path)


def test_command_line(tmp_path, capsys):
    root = _base(tmp_path / "GB-v1")
    assert gb._main(["build", str(root), "--version", "GB-v1", "--software", "mira=def5678"]) == 0
    assert gb._main(["verify", str(root)]) == 0
    (root / "GB-ref" / "steps.csv").write_text("changed", encoding="utf-8")
    assert gb._main(["verify", str(root)]) == 1
    assert "changed: GB-ref/steps.csv" in capsys.readouterr().out


def test_root_from_the_environment(tmp_path, monkeypatch):
    monkeypatch.delenv(gb.ENV_ROOT, raising=False)
    assert gb.golden_base_root() is None
    monkeypatch.setenv(gb.ENV_ROOT, str(tmp_path / "missing"))
    assert gb.golden_base_root() is None
    monkeypatch.setenv(gb.ENV_ROOT, str(tmp_path))
    assert gb.golden_base_root() == tmp_path


def test_real_golden_base_is_intact():
    root = gb.golden_base_root()
    if root is None:
        pytest.skip(f"{gb.ENV_ROOT} not set: no golden base on this PC")
    result = gb.verify_manifest(root)
    assert result.ok, f"missing {result.missing}, changed {result.changed}, extra {result.extra}"


def test_export_raw_writes_lossless_tiff_stacks_and_sidecars(tmp_path):
    import cv2
    import numpy as np

    from nanofactorysystem.storage import CaptureRecord, ExperimentRecord, ExperimentStore, StructureRecord

    store = ExperimentStore.create(tmp_path / "exp", ExperimentRecord(
        uuid="0f0e0d0c-0000-4000-8000-0000000000aa", parameters={"grid": [1, 1]},
        objective={"key": "Zeiss 63x"}, software={"git_commit": "abc"}))
    store.add_structure(StructureRecord(
        index=0, name="S1_a", type="IFOV", grid_index=0, corner_position="", axes="XYZ", setup="IFOV_on",
        center_um=(0.0, 0.0, 20000.0), reference_um=(0.0, 0.0), power_mw=0.5, structure_class="HeightMap_IFOV",
        config={}, layer_files=[], program_file="s1.txt", layer_order=1, dhm_image_count=32))
    rng = np.random.default_rng(216)
    holograms = rng.integers(0, 256, (3, 16, 20), dtype=np.uint8)
    camera = rng.integers(0, 65535, (8, 8), dtype=np.uint16)
    for kind, data, phase in (("dhm", holograms, "after"), ("camera", camera, "after")):
        store.add_capture(CaptureRecord(kind=kind, structure="S1_a", phase=phase, layer_id=0, image_index=0,
                                        image_count=len(data) if kind == "dhm" else 1, offset_um=(0.0, 0.0),
                                        commanded_um=(0.0, 0.0, None)),
                          data, device={"exposure_us": 120})
    target = tmp_path / "GB-raw" / "Zeiss 63x" / "gp01_63x"
    files = gb.export_raw(tmp_path / "exp", target)
    assert sorted(p.name for p in files) == ["S1_a_after_L0_camera_0001.tiff", "S1_a_after_L0_dhm_0000.tiff"]
    ok, pages = cv2.imreadmulti(str(target / "S1_a_after_L0_dhm_0000.tiff"), flags=cv2.IMREAD_UNCHANGED)
    assert ok and np.array_equal(np.stack(pages), holograms)
    ok, pages = cv2.imreadmulti(str(target / "S1_a_after_L0_camera_0001.tiff"), flags=cv2.IMREAD_UNCHANGED)
    assert ok and np.array_equal(pages[0], camera)
    sidecar = json.loads((target / "S1_a_after_L0_dhm_0000.json").read_text(encoding="utf-8"))
    assert sidecar["frames"] == 3 and sidecar["device"] == {"exposure_us": 120}
    assert sidecar["experiment_uuid"].endswith("aa") and sidecar["capture"]["structure"] == "S1_a"
    assert (target / "experiment_record.json").exists()
    with pytest.raises(FileExistsError):
        gb.export_raw(tmp_path / "exp", target)
    only_dhm = gb.export_raw(tmp_path / "exp", tmp_path / "dhm_only", kinds=["dhm"])
    assert len(only_dhm) == 1


def test_export_raw_lists_service_captures_without_raw_frames(tmp_path):
    import shutil
    from pathlib import Path

    example = Path(__file__).parent / "data" / "dhm_example"
    shutil.copytree(example, tmp_path / "exp")
    files = gb.export_raw(tmp_path / "exp", tmp_path / "raw", kinds=["dhm"])
    skipped = json.loads((tmp_path / "raw" / "skipped_captures.json").read_text(encoding="utf-8"))
    assert skipped and all(s["reason"] == "no raw data in the experiment file" for s in skipped)
    assert len(files) + len(skipped) >= 5
