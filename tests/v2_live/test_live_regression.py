"""Compact end-to-end live Creo 12.4 regression suite (Phase 1~4, 9 tests).

Run explicitly against a running Creo 12.4 GUI session + v2 daemon:
    .venv\\Scripts\\python.exe -m pytest tests/v2_live -v

Never included in default offline `pytest tests/v2` (<5s CI).
Never kills the resident Creo daemon; cleans up created temporary models via `erase`.
"""

from __future__ import annotations

import csv
import json
import os
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from creo_v2.adapters.native_pipe import NativePipeCreoEngine
from creo_v2.adapters.workspace import LocalWorkspaceStore
from creo_v2.domain.errors import CreoV2Error, ErrorCode
from creo_v2.domain.models import ModelRef
from creo_v2.domain.reverse import (
    ConfidenceTier,
    DimensionCriticality,
    DimensionProvenance,
    DimensionSource,
    PartInventoryEntry,
    SkeletonDocument,
)
from creo_v2.mcp.bootstrap import AppContainer, build_container

REPO_ROOT = Path(__file__).resolve().parents[2]
SAMPLE_PART = Path(r"F:\cadworkspace\Q战车D款\c-1.prt.10")


def _force_erase_reg_models(engine: NativePipeCreoEngine, extra_refs: list[str] | None = None) -> None:
    """Safely force-erase only REG_* test models from Creo memory (assemblies first, then parts)."""
    asm_targets: list[ModelRef] = []
    prt_targets: list[ModelRef] = []
    seen: set[tuple[str, str]] = set()

    def _add(ref: ModelRef) -> None:
        if not ref.model_name.lower().startswith("reg_"):
            return
        key = (ref.model_name.lower(), ref.model_type)
        if key in seen:
            return
        seen.add(key)
        (asm_targets if ref.model_type == "assembly" else prt_targets).append(ref)

    try:
        listed = engine.session_action("list")
        for item in listed.get("models") or []:
            if isinstance(item, dict):
                name = str(item.get("name") or "").strip()
                mtype = str(item.get("type") or "part").lower()
                if name:
                    ext = "asm" if mtype == "assembly" else "prt"
                    _add(ModelRef.parse(f"{name.lower()}.{ext}"))
    except Exception:
        pass

    for raw in extra_refs or []:
        try:
            _add(ModelRef.parse(raw))
        except Exception:
            pass

    for ref in (*asm_targets, *prt_targets):
        try:
            engine.session_action("erase", target=ref, force_erase=True)
        except Exception:
            pass


@pytest.fixture(scope="module")
def live_env() -> Iterator[tuple[AppContainer, Path, list[str]]]:
    work_dir = REPO_ROOT / ".tmp" / f"v2_live_reg_{os.getpid()}"
    if work_dir.exists():
        shutil.rmtree(work_dir, ignore_errors=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    # Reuse the resident Creo v2 daemon bound to REPO_ROOT; isolate workspace files in ASCII work_dir.
    engine = NativePipeCreoEngine(REPO_ROOT, auto_spawn=False)
    store = LocalWorkspaceStore(work_dir)
    app = build_container(work_dir, engine=engine, store=store)
    created_models: list[str] = []

    try:
        status = app.engine.health_probe()
        if not status.get("ok"):
            pytest.skip(f"Live Creo v2 daemon not healthy: {status}")
    except Exception as exc:
        pytest.skip(f"Live Creo v2 daemon unavailable: {exc}")

    # Pre-run idempotent cleanup of any leftover REG_* models from interrupted prior runs
    _force_erase_reg_models(engine)

    yield app, work_dir, created_models

    # Gentle cleanup: force-erase REG_* assemblies then parts without killing the daemon
    _force_erase_reg_models(engine, created_models)
    shutil.rmtree(work_dir, ignore_errors=True)


def _verified_skeleton() -> SkeletonDocument:
    return SkeletonDocument(
        product_name="Live_Reg_Toy",
        parts={
            "reg_shell_l": PartInventoryEntry(
                part_id="reg_shell_l", display_name="Left Shell", quantity=1,
                material="ABS", surface_finish="spark_erode", nominal_wall_mm=1.6,
            ),
            "reg_shell_r": PartInventoryEntry(
                part_id="reg_shell_r", display_name="Right Shell", quantity=1,
                material="ABS", surface_finish="spark_erode", nominal_wall_mm=1.6,
            ),
        },
        dimensions={
            "shell_wall_mm": DimensionProvenance(
                value_mm=1.6, source=DimensionSource.CALIPER,
                tier=ConfidenceTier.L1_HARD, criticality=DimensionCriticality.WALL_DRAFT,
                verified=True,
            ),
        },
    )


def test_01_session_health_and_licenses(live_env: tuple[AppContainer, Path, list[str]]) -> None:
    app, _wdir, _created = live_env
    ping = app.engine.ping()
    assert ping.get("protocol_version") == 2
    assert ping.get("gui_available") is True
    probe = app.engine.health_probe()
    assert probe.get("ok") is True
    lic = app.engine.probe_licenses()
    assert isinstance(lic, dict)


def test_02_inspect_zero_write_and_zero_other(live_env: tuple[AppContainer, Path, list[str]]) -> None:
    if not SAMPLE_PART.is_file():
        pytest.skip(f"Sample model not found: {SAMPLE_PART}")
    app, _wdir, _created = live_env
    before_files = set(SAMPLE_PART.parent.iterdir())
    res = app.inspect_svc.inspect(target=str(SAMPLE_PART), level="summary")
    after_files = set(SAMPLE_PART.parent.iterdir())
    assert before_files == after_files, "Inspect must write 0 KB to sample directory"
    assert res["ok"] is True
    assert res["summary"].get("other_features", 0) == 0
    tree = app.inspect_svc.inspect(target=str(SAMPLE_PART), level="tree", limit=20)
    assert tree["ok"] is True and len(tree.get("items", [])) > 0


def test_03_model_tx_plastic_shell_macros_and_rollback(live_env: tuple[AppContainer, Path, list[str]]) -> None:
    app, work_dir, created = live_env
    part_path = str(work_dir / "reg_shell_l.prt")
    created.append(part_path)

    # Route A open thin shell + set_accuracy(0.001) + boss + rib_network
    ops: list[dict[str, Any]] = [
        {"op": "set_accuracy", "label": "acc", "accuracy_mm": 0.001},
        {
            "op": "extrude", "label": "base_block", "plane": "TOP",
            "profile": {"type": "rect", "cx": 16.0, "cy": 0.0, "w": 28.0, "h": 32.0},
            "depth_mm": 12.0,
        },
        {
            "op": "draft", "label": "ext_draft", "angle_deg": 2.0, "pull_dir": [0, 0, 1],
            "selector": {"select": "face", "where": {"feature": "@base_block", "role": "side"}, "cardinality": "many"},
        },
        {
            "op": "round", "label": "ext_r", "radius_mm": 2.0,
            "selector": {"select": "edge", "where": {"feature": "@base_block", "role": "top"}, "cardinality": "many"},
        },
        {
            "op": "shell", "label": "hollow", "thickness_mm": 1.6,
            "open_faces": [{"select": "face", "where": {"feature": "@base_block", "role": "bottom"}, "cardinality": "one"}],
        },
        {"op": "macro:boss", "label": "boss_1", "screw_size": "M2.0", "wall_t_mm": 1.6, "point": [16.0, 6.0, 1.6], "height_mm": 6.0, "gussets": 2, "add_details": False},
        {"op": "macro:rib_network", "label": "rib_1", "wall_t_mm": 1.6, "lines": [{"start": [8.0, -6.0], "end": [24.0, -6.0]}], "height_mm": 4.0},
    ]
    r1 = app.model_tx_svc.execute_model_tx(
        target=part_path, create=True, part_profile="thin_shell",
        ops=ops, idempotency_key="live_reg_shell_l_v1",
    )
    assert r1["ok"] is True
    rev1 = r1["model"]["revision"]
    hash1 = r1["model"]["state_hash"]
    assert r1["summary"]["solid"] is True
    assert abs(r1["summary"]["accuracy_mm"] - 0.001) <= 1e-4

    # Trigger intentional rollback failure and verify model remains unchanged
    with pytest.raises(CreoV2Error):
        app.model_tx_svc.execute_model_tx(
            target=part_path, expected_revision=rev1, part_profile="raw",
            ops=[{"op": "round", "label": "bad_r", "radius_mm": 999.0, "selector": {"select": "edge", "where": {"role": "top"}, "cardinality": "many"}}],
            idempotency_key="live_reg_shell_l_bad",
        )
    after = app.inspect_svc.inspect(target=part_path, level="summary")
    assert after["model"]["state_hash"] == hash1


def test_04_mirror_part_shell_pair(live_env: tuple[AppContainer, Path, list[str]]) -> None:
    app, work_dir, created = live_env
    src = str(work_dir / "reg_shell_l.prt")
    dst = str(work_dir / "reg_shell_r.prt")
    if not (Path(src).exists() or any(work_dir.glob("reg_shell_l.prt*"))):
        pytest.skip("Prerequisite reg_shell_l.prt not created")
    created.append(dst)

    insp = app.inspect_svc.inspect(target=src, level="summary")
    res = app.model_tx_svc.execute_model_tx(
        target=src, expected_revision=insp["model"]["revision"], part_profile="raw",
        ops=[{"op": "mirror_part", "label": "mir_r", "output_path": dst, "mirror_plane": "RIGHT", "mode": "shell_pair_mirror"}],
        idempotency_key="live_reg_mirror_r",
    )
    assert res["ok"] is True
    assert len(res.get("produced_models", [])) >= 1
    assert Path(dst).exists() or any(work_dir.glob("reg_shell_r.prt*"))


def test_05_render_six_views_and_section_zero_drift(live_env: tuple[AppContainer, Path, list[str]]) -> None:
    app, work_dir, _created = live_env
    src = str(work_dir / "reg_shell_l.prt")
    if not (Path(src).exists() or any(work_dir.glob("reg_shell_l.prt*"))):
        pytest.skip("Prerequisite reg_shell_l.prt not created")

    before_hash = app.inspect_svc.inspect(target=src, level="summary")["model"]["state_hash"]
    r_six = app.render_svc.render(target=src, mode="six_views", inline_image=True, output_dir=str(work_dir / "renders"))
    assert r_six.payload["ok"] is True
    assert r_six.image_bytes is not None and 0 < len(r_six.image_bytes) <= 150 * 1024

    r_sec = app.render_svc.render(
        target=src, mode="section",
        section_planes=[{"axis": "x", "offset_mm": 16.0}, {"axis": "z", "offset_mm": 6.0}],
        inline_image=True, output_dir=str(work_dir / "renders_sec"),
    )
    assert r_sec.payload["ok"] is True
    assert r_sec.image_bytes is not None and 0 < len(r_sec.image_bytes) <= 150 * 1024

    after_hash = app.inspect_svc.inspect(target=src, level="summary")["model"]["state_hash"]
    assert after_hash == before_hash, "Read-only renders must NOT cause BASELINE_DRIFT"


def test_06_assemble_interference_matrix(live_env: tuple[AppContainer, Path, list[str]]) -> None:
    app, work_dir, created = live_env
    left_p = str(work_dir / "reg_shell_l.prt")
    right_p = str(work_dir / "reg_shell_r.prt")
    if not any(work_dir.glob("reg_shell_l.prt*")):
        pytest.skip("Prerequisite parts not created")
    asm_path = str(work_dir / "reg_car_mode.asm")
    created.append(asm_path)

    res = app.assemble_svc.execute_assemble(
        target=asm_path, create=True,
        actions=[
            {"action": "place", "component": left_p, "instance_name": "shell_l", "constraints": [{"type": "default"}]},
            {"action": "place", "component": right_p, "instance_name": "shell_r", "constraints": [{"type": "default"}]},
        ],
        check_interference=True,
        idempotency_key="live_reg_asm_car",
    )
    assert res["ok"] is True
    assert res["interference"]["verdict"] in ("PASS", "PASS_WITH_INTENT")


def test_07_kinematic_sweep_and_snapshot(live_env: tuple[AppContainer, Path, list[str]]) -> None:
    app, work_dir, created = live_env
    base_p = str(work_dir / "reg_hinge_base.prt")
    arm_p = str(work_dir / "reg_hinge_arm.prt")
    asm_p = str(work_dir / "reg_hinge_asm.asm")
    created.extend([base_p, arm_p, asm_p])

    app.model_tx_svc.execute_model_tx(
        target=base_p, create=True, part_profile="raw",
        ops=[
            {"op": "set_accuracy", "label": "acc", "accuracy_mm": 0.001},
            {"op": "extrude", "label": "blk", "plane": "TOP", "profile": {"type": "rect", "x": 0, "y": 0, "w": 20, "h": 20}, "depth_mm": 6},
            {"op": "extrude", "label": "hole", "plane": "TOP", "profile": {"type": "circle", "cx": 0, "cy": 0, "r": 2.0}, "depth_mm": 6, "cut": True},
        ],
        idempotency_key="live_reg_hbase",
    )
    app.model_tx_svc.execute_model_tx(
        target=arm_p, create=True, part_profile="raw",
        ops=[
            {"op": "set_accuracy", "label": "acc", "accuracy_mm": 0.001},
            {"op": "extrude", "label": "bar", "plane": "TOP", "profile": {"type": "rect", "x": 8, "y": 0, "w": 24, "h": 8}, "depth_mm": 4},
            {"op": "extrude", "label": "pin", "plane": "TOP", "profile": {"type": "circle", "cx": 0, "cy": 0, "r": 1.9}, "depth_mm": 10},
        ],
        idempotency_key="live_reg_harm",
    )
    res = app.assemble_svc.execute_assemble(
        target=asm_p, create=True,
        actions=[
            {"action": "place", "component": base_p, "instance_name": "base", "constraints": [{"type": "default"}]},
            {"action": "place", "component": arm_p, "instance_name": "arm", "constraints": [{"type": "default"}]},
            {"action": "snapshot", "name": "MODE_A"},
        ],
        check_interference=True, idempotency_key="live_reg_hasm",
    )
    assert res["ok"] is True


def test_08_dfm_audit_and_heatmap(live_env: tuple[AppContainer, Path, list[str]]) -> None:
    app, work_dir, _created = live_env
    src = str(work_dir / "reg_shell_l.prt")
    if not any(work_dir.glob("reg_shell_l.prt*")):
        pytest.skip("Prerequisite reg_shell_l.prt not created")

    out = app.dfm_svc.audit(
        target=src, main_pull_dir=[0.0, 0.0, 1.0], material="ABS",
        nominal_wall_mm=1.6, surface_finish="spark_erode", render_heatmap=True,
    )
    assert out.payload["ok"] is True
    assert len(json.dumps(out.payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) <= 1536
    if out.image_bytes is not None:
        assert 0 < len(out.image_bytes) <= 150 * 1024


def test_09_factory_package_gate_and_5_in_1_delivery(live_env: tuple[AppContainer, Path, list[str]]) -> None:
    app, work_dir, _created = live_env
    asm_path = str(work_dir / "reg_car_mode.asm")
    if not any(work_dir.glob("reg_car_mode.asm*")):
        pytest.skip("Prerequisite reg_car_mode.asm not created")

    # 1) Unverified skeleton must HARD BLOCK factory_package
    unverified = _verified_skeleton()
    unverified.dimensions["shell_wall_mm"] = DimensionProvenance(
        value_mm=1.6, source=DimensionSource.ASTRA_VISION,
        tier=ConfidenceTier.L3_DRAFT, criticality=DimensionCriticality.WALL_DRAFT,
        verified=False,
    )
    app.store.save_skeleton(unverified)
    with pytest.raises(CreoV2Error) as exc_info:
        app.export_svc.export(target=asm_path, output_dir=str(work_dir / "blocked_pkg"), mode="factory_package")
    assert exc_info.value.error.code == ErrorCode.VALIDATION_ERROR

    # 2) Verified L1_HARD skeleton unlocks full 5-in-1 delivery package
    app.store.save_skeleton(_verified_skeleton())
    pkg_dir = work_dir / "factory_delivery_live"
    res = app.export_svc.export(
        target=asm_path, output_dir=str(pkg_dir), mode="factory_package",
        bom_source_assembly=asm_path,
        bom_metadata={"material": "ABS", "color_code": "WHITE"},
    )
    assert res["ok"] is True
    assert res["roundtrip_verified"] is True
    assert res["native_audit_passed"] is True
    assert len(json.dumps(res, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) <= 1536

    # Verify all 5 delivery deliverables exist & audit passes cleanly
    nat_audit = json.loads((pkg_dir / "01_Creo_Native/native_audit.json").read_text(encoding="utf-8"))
    assert nat_audit["passed"] is True
    assert nat_audit["accuracy_ok"] is True
    rt = json.loads((pkg_dir / "02_Mold_CAD_Universal/roundtrip_verification.json").read_text(encoding="utf-8"))
    assert rt["all_roundtrip_verified"] is True
    assert len(rt["step_files"]) >= 1
    assert not list((pkg_dir / "02_Mold_CAD_Universal").glob("*__out.log*"))
    assert (pkg_dir / "03_SLA_Prototype_STL/SLA_PROTOTYPE_NOTES.md").is_file()
    assert (pkg_dir / "04_DFM_And_Interference/dfm_and_interference_report.md").is_file()
    assert (pkg_dir / "05_Mold_BOM.csv").is_file() and (pkg_dir / "05_Mold_BOM.md").is_file()
    with (pkg_dir / "05_Mold_BOM.csv").open("r", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) >= 2
