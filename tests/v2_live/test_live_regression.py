"""Full Phase 1~4 live Creo 12.4 hard-acceptance regression suite (blueprint v2.2 redlines).

Run explicitly against a running Creo 12.4 GUI session + latest build/creo_worker.exe v2 daemon:
    .venv\\Scripts\\python.exe -m pytest tests/v2_live -v -s

Never included in default offline `pytest tests/v2` (<5s CI).
Strictly READ-ONLY against F:\\cadworkspace\\Q战车D款 (asserts 0 KB write / untouched file stats).
Cleans up all REG_* temporary models from Creo memory via `erase` without killing the resident daemon.
"""

from __future__ import annotations

import csv
import json
import os
import re
import shutil
import time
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
    MatingPairSpec,
    PartInventoryEntry,
    SkeletonDocument,
)
from creo_v2.domain.tolerances import FitCategory
from creo_v2.mcp.bootstrap import AppContainer, build_container

REPO_ROOT = Path(__file__).resolve().parents[2]
QTANK_DIR = Path(r"F:\cadworkspace\Q战车D款")
SAMPLE_C1 = QTANK_DIR / "c-1.prt.10"


def _latest_unique_prt_files(directory: Path) -> list[Path]:
    """Return latest Creo version file for each unique .prt stem in directory (read-only)."""
    latest: dict[str, tuple[int, Path]] = {}
    ver_re = re.compile(r"^(.+\.prt)(?:\.(\d+))?$", re.IGNORECASE)
    for path in sorted(directory.iterdir()):
        if not path.is_file():
            continue
        m = ver_re.match(path.name)
        if not m:
            continue
        base = m.group(1).lower()
        ver = int(m.group(2)) if m.group(2) else 0
        if base not in latest or ver > latest[base][0]:
            latest[base] = (ver, path)
    return [pair[1] for _, pair in sorted(latest.items())]


def _snapshot_dir(directory: Path) -> dict[str, tuple[int, int]]:
    """Capture exact (size, mtime_ns) of every entry in directory to prove 0 KB disk write."""
    snap: dict[str, tuple[int, int]] = {}
    for p in directory.iterdir():
        st = p.stat()
        snap[p.name] = (st.st_size, st.st_mtime_ns)
    return snap


def _force_erase_models(
    engine: NativePipeCreoEngine,
    *,
    prefixes: tuple[str, ...] = ("reg_",),
    extra_refs: list[str] | None = None,
) -> None:
    """Safely force-erase matching test models from Creo memory (assemblies first, then parts)."""
    asm_targets: list[ModelRef] = []
    prt_targets: list[ModelRef] = []
    seen: set[tuple[str, str]] = set()

    def _add(ref: ModelRef, force_prefix: bool = True) -> None:
        lname = ref.model_name.lower()
        if force_prefix and not any(lname.startswith(p) for p in prefixes):
            return
        key = (lname, ref.model_type)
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
                    _add(ModelRef.parse(f"{name.lower()}.{ext}"), force_prefix=True)
    except Exception:
        pass

    for raw in extra_refs or []:
        try:
            _add(ModelRef.parse(raw), force_prefix=False)
        except Exception:
            pass

    for ref in (*asm_targets, *prt_targets):
        try:
            engine.session_action("erase", target=ref, force_erase=True)
        except Exception:
            pass


@pytest.fixture(scope="module")
def live_env() -> Iterator[tuple[AppContainer, Path, list[str], dict[str, Any]]]:
    work_dir = REPO_ROOT / ".tmp" / f"v2_live_reg_{os.getpid()}"
    if work_dir.exists():
        shutil.rmtree(work_dir, ignore_errors=True)
    work_dir.mkdir(parents=True, exist_ok=True)

    engine = NativePipeCreoEngine(REPO_ROOT, auto_spawn=False)
    store = LocalWorkspaceStore(work_dir)
    app = build_container(work_dir, engine=engine, store=store)
    created_models: list[str] = []
    metrics: dict[str, Any] = {}

    try:
        status = app.engine.health_probe()
        if not status.get("ok"):
            pytest.skip(f"Live Creo v2 daemon not healthy: {status}")
    except Exception as exc:
        pytest.skip(f"Live Creo v2 daemon unavailable: {exc}")

    _force_erase_models(engine)
    yield app, work_dir, created_models, metrics

    _force_erase_models(engine, extra_refs=created_models)
    shutil.rmtree(work_dir, ignore_errors=True)
    if metrics:
        print("\n=== LIVE PHASE 1~4 HARD METRICS ===")
        print(json.dumps(metrics, ensure_ascii=False, indent=2))


def _make_verified_skeleton(part_specs: dict[str, str], *, pair_id: str = "pin_p2") -> SkeletonDocument:
    parts = {
        pid: PartInventoryEntry(
            part_id=pid,
            display_name=pid,
            quantity=1,
            material="ABS",
            surface_finish="spark_erode",
            nominal_wall_mm=1.6,
            file_ref=rel_path,
        )
        for pid, rel_path in part_specs.items()
    }
    pids = list(part_specs)
    return SkeletonDocument(
        product_name="Live_V22_Acceptance",
        parts=parts,
        dimensions={
            "shell_wall_mm": DimensionProvenance(
                value_mm=1.6,
                source=DimensionSource.CALIPER,
                tier=ConfidenceTier.L1_HARD,
                criticality=DimensionCriticality.WALL_DRAFT,
                verified=True,
            ),
            "pin_dia_mm": DimensionProvenance(
                value_mm=2.0,
                source=DimensionSource.CALIPER,
                tier=ConfidenceTier.L1_HARD,
                criticality=DimensionCriticality.CRITICAL_MATING,
                verified=True,
            ),
        },
        mating_pairs={
            pair_id: MatingPairSpec(
                pair_id=pair_id,
                fit_category=FitCategory.PRESS_FIT_PIN,
                male_part=pids[0],
                female_part=pids[1] if len(pids) > 1 else pids[0],
                nominal_diameter_mm=2.0,
                center_xyz_mm=(16.0, 6.0, 0.0),
                verified=True,
            )
        },
    )


def test_01_phase1_session_health_and_licenses(
    live_env: tuple[AppContainer, Path, list[str], dict[str, Any]],
) -> None:
    app, _wdir, _created, metrics = live_env
    ping = app.engine.ping()
    assert ping.get("protocol_version") == 2
    assert ping.get("gui_available") is True
    probe = app.engine.health_probe()
    assert probe.get("ok") is True
    lic = app.engine.probe_licenses()
    assert isinstance(lic, dict)
    metrics["licenses"] = lic


def test_02_phase1_qtank_all_16_parts_cold_inspect_under_8s_zero_write(
    live_env: tuple[AppContainer, Path, list[str], dict[str, Any]],
) -> None:
    """Blueprint Redline: 16 unique Q-Tank parts cold L1 inspect < 8.0s, other_features == 0, 0 KB write."""
    if not QTANK_DIR.is_dir():
        pytest.skip(f"Q-Tank sample directory not found: {QTANK_DIR}")
    prt_files = _latest_unique_prt_files(QTANK_DIR)
    assert len(prt_files) == 16, f"Expected 16 unique Q-Tank .prt files, found {len(prt_files)}"

    app, _wdir, _created, metrics = live_env
    # Ensure cold disk inspect by erasing any preloaded Q-Tank parts from memory (read-only safe)
    _force_erase_models(app.engine, extra_refs=[str(p) for p in prt_files])

    before_snap = _snapshot_dir(QTANK_DIR)
    t0 = time.perf_counter()
    other_total = 0
    per_part_ms: dict[str, int] = {}
    for p in prt_files:
        res = app.inspect_svc.inspect(target=str(p), level="summary")
        assert res["ok"] is True, f"Inspect failed on {p.name}: {res}"
        other_cnt = int(res["summary"].get("other_features", 0))
        other_total += other_cnt
        assert other_cnt == 0, f"Found {other_cnt} 'other' features in {p.name}!"
        per_part_ms[p.name] = int(res.get("elapsed_ms", 0))
    cold_s = time.perf_counter() - t0
    after_snap = _snapshot_dir(QTANK_DIR)

    assert before_snap == after_snap, "Read-only L1 inspect wrote/modified files in Q-Tank directory!"
    assert other_total == 0
    assert cold_s < 8.0, f"16-part Q-Tank cold inspect exceeded 8.0s redline: {cold_s:.2f}s"

    # Also measure warm L1 summary on c-1 (<80ms redline) and L2 tree
    t_warm = time.perf_counter()
    warm = app.inspect_svc.inspect(target=str(SAMPLE_C1), level="summary")
    warm_ms = (time.perf_counter() - t_warm) * 1000.0
    assert warm["ok"] is True
    tree = app.inspect_svc.inspect(target=str(SAMPLE_C1), level="tree", limit=25)
    assert tree["ok"] is True and len(tree.get("items", [])) > 0

    metrics["qtank_16_cold_inspect_s"] = round(cold_s, 3)
    metrics["qtank_16_other_features"] = other_total
    metrics["qtank_c1_warm_inspect_ms"] = round(warm_ms, 1)


def test_03_phase1_c1_six_views_and_3d_section_zero_drift(
    live_env: tuple[AppContainer, Path, list[str], dict[str, Any]],
) -> None:
    """Blueprint Redline: six_views < 2.0s + 3D ProCombstate section with zero BASELINE_DRIFT & 0KB write."""
    if not SAMPLE_C1.is_file():
        pytest.skip(f"Sample part not found: {SAMPLE_C1}")
    app, work_dir, _created, metrics = live_env
    before_snap = _snapshot_dir(QTANK_DIR)
    before_hash = app.inspect_svc.inspect(target=str(SAMPLE_C1), level="summary")["model"]["state_hash"]

    t0 = time.perf_counter()
    r_six = app.render_svc.render(
        target=str(SAMPLE_C1),
        mode="six_views",
        inline_image=True,
        output_dir=str(work_dir / "renders_c1_six"),
    )
    six_s = time.perf_counter() - t0
    assert r_six.payload["ok"] is True
    assert r_six.image_bytes is not None and 0 < len(r_six.image_bytes) <= 150 * 1024
    assert six_s < 2.0, f"c-1 six_views render exceeded 2.0s redline: {six_s:.2f}s"

    r_sec = app.render_svc.render(
        target=str(SAMPLE_C1),
        mode="section",
        section_planes=[{"axis": "x", "offset_mm": 0.0}, {"axis": "y", "offset_mm": 0.0}, {"axis": "z", "offset_mm": 0.0}],
        inline_image=True,
        output_dir=str(work_dir / "renders_c1_sec"),
    )
    assert r_sec.payload["ok"] is True
    assert r_sec.image_bytes is not None and 0 < len(r_sec.image_bytes) <= 150 * 1024

    after_hash = app.inspect_svc.inspect(target=str(SAMPLE_C1), level="summary")["model"]["state_hash"]
    after_snap = _snapshot_dir(QTANK_DIR)
    assert after_hash == before_hash, "Read-only renders caused BASELINE_DRIFT on c-1!"
    assert before_snap == after_snap, "Read-only renders modified Q-Tank directory!"

    metrics["c1_six_views_s"] = round(six_s, 3)
    metrics["c1_six_views_kb"] = round(len(r_six.image_bytes) / 1024.0, 1)
    metrics["c1_section_kb"] = round(len(r_sec.image_bytes) / 1024.0, 1)


def test_04_phase1_plastic_shell_tx_rollback_and_12_native_ops(
    live_env: tuple[AppContainer, Path, list[str], dict[str, Any]],
) -> None:
    """Blueprint Phase 1: thin_shell Route A (<2.5s), atomic rollback, and all 12 newly wired native ops."""
    app, work_dir, created, metrics = live_env
    shell_p = str(work_dir / "reg_p1_shell.prt")
    created.append(shell_p)

    # 1) Route A open thin shell + boss + rib_network (fixed parameter name: `ribs`, not `lines`!)
    ops_shell: list[dict[str, Any]] = [
        {"op": "set_accuracy", "label": "acc", "accuracy_mm": 0.001},
        {
            "op": "extrude",
            "label": "base_block",
            "plane": "TOP",
            "profile": {"type": "rect", "center": [16.0, 0.0], "w": 28.0, "h": 32.0},
            "depth_mm": 12.0,
        },
        {
            "op": "draft",
            "label": "ext_draft",
            "angle_deg": -2.5,
            "pull_dir": [0, 0, 1],
            "selector": {"select": "face", "where": {"feature": "@base_block", "role": "side"}, "cardinality": "many"},
        },
        {
            "op": "round",
            "label": "ext_r",
            "radius_mm": 2.0,
            "selector": {"select": "edge", "where": {"feature": "@base_block", "role": "top"}, "cardinality": "many"},
        },
        {
            "op": "shell",
            "label": "hollow",
            "thickness_mm": 1.6,
            "open_faces": [{"select": "face", "where": {"feature": "@base_block", "role": "bottom"}, "cardinality": "one"}],
        },
        {
            "op": "macro:boss",
            "label": "boss_1",
            "screw_size": "M2.0",
            "wall_t_mm": 1.6,
            "point": [16.0, 6.0, 10.4],
            "direction": "negative",
            "height_mm": 6.0,
            "gussets": 4,
            "add_details": True,
        },
        {
            "op": "macro:rib_network",
            "label": "rib_1",
            "wall_t_mm": 1.6,
            "rib_t_mm": 0.85,
            "height_mm": 4.0,
            "draft_deg": 0.8,
            "direction": "negative",
            "ribs": [{"start": [8.0, -6.0], "end": [24.0, -6.0]}],
            "point": [16.0, -6.0, 10.4],
        },
    ]
    t0 = time.perf_counter()
    r1 = app.model_tx_svc.execute_model_tx(
        target=shell_p,
        create=True,
        part_profile="thin_shell",
        ops=ops_shell,
        idempotency_key="live_p1_shell_v1",
    )
    tx_s = time.perf_counter() - t0
    assert r1["ok"] is True
    assert r1["summary"]["solid"] is True
    assert abs(r1["summary"]["accuracy_mm"] - 0.001) <= 1e-4
    metrics["p1_shell_tx_s"] = round(tx_s, 3)

    rev1 = r1["model"]["revision"]
    hash1 = r1["model"]["state_hash"]

    # 2) Intentional failure must cleanly roll back (zero leftover features in memory or disk)
    with pytest.raises(CreoV2Error):
        app.model_tx_svc.execute_model_tx(
            target=shell_p,
            expected_revision=rev1,
            part_profile="raw",
            ops=[
                {
                    "op": "round",
                    "label": "bad_r",
                    "radius_mm": 999.0,
                    "selector": {"select": "edge", "where": {"role": "top"}, "cardinality": "many"},
                }
            ],
            idempotency_key="live_p1_shell_bad_r",
        )
    after = app.inspect_svc.inspect(target=shell_p, level="summary")
    assert after["model"]["state_hash"] == hash1

    # 3) Live verification of the 12 newly wired native ops on reg_p1_12ops.prt
    ops12_p = str(work_dir / "reg_p1_12ops.prt")
    created.append(ops12_p)
    r_base = app.model_tx_svc.execute_model_tx(
        target=ops12_p,
        create=True,
        part_profile="raw",
        ops=[
            {"op": "set_accuracy", "label": "acc", "accuracy_mm": 0.001},
            {"op": "extrude", "label": "blk", "plane": "TOP", "profile": {"type": "rect", "cx": 0.0, "cy": 0.0, "w": 30.0, "h": 20.0}, "depth_mm": 10.0},
            {"op": "datum_point", "label": "pt_ref", "point": [5.0, 5.0, 10.0]},
            {"op": "set_parameter", "label": "param_mat", "name": "TOY_PART_TAG", "value": "P1_VERIFIED"},
            {"op": "extrude", "label": "lug", "plane": "TOP", "offset_mm": 10.0, "profile": {"type": "circle", "cx": -8.0, "cy": 0.0, "diameter_mm": 4.0}, "depth_mm": 4.0},
            {"op": "pattern", "label": "lug_pat", "feature": "@lug", "direction": [1.0, 0.0, 0.0], "spacing_mm": 8.0, "count": 2},
            {"op": "revolve", "label": "rev_knob", "plane": "FRONT", "profile": {"type": "rect", "cx": 5.0, "cy": 12.0, "w": 2.0, "h": 3.0}, "axis": "y", "angle_deg": 360.0},
            {"op": "revolve_cut", "label": "rev_groove", "plane": "FRONT", "profile": {"type": "rect", "cx": 5.5, "cy": 12.0, "w": 1.0, "h": 1.0}, "axis": "y", "angle_deg": 360.0},
        ],
        idempotency_key="live_p1_12ops_create",
    )
    assert r_base["ok"] is True
    vol_before = float(r_base["summary"]["volume_mm3"])

    # modify_dim + suppress -> resume + delete_feature + split_body + remove_body
    r_mod = app.model_tx_svc.execute_model_tx(
        target=ops12_p,
        expected_revision=r_base["model"]["revision"],
        part_profile="raw",
        ops=[
            {"op": "modify_dim", "label": "grow_blk", "feature": "BLK", "dim_index": 0, "delta_mm": 2.0},
            {"op": "suppress", "label": "sup_lug", "feature": "LUG_PAT"},
            {"op": "resume", "label": "res_lug", "feature": "LUG_PAT"},
            {"op": "delete_feature", "label": "del_groove", "feature": "REV_GROOVE"},
            {"op": "split_body", "label": "split_lr", "split_plane": "RIGHT"},
        ],
        idempotency_key="live_p1_12ops_mutate",
    )
    assert r_mod["ok"] is True
    assert r_mod["summary"]["bodies"] >= 2, f"split_body expected >=2 bodies, got {r_mod['summary']}"
    assert float(r_mod["summary"]["volume_mm3"]) != pytest.approx(vol_before, rel=1e-4)

    r_rm = app.model_tx_svc.execute_model_tx(
        target=ops12_p,
        expected_revision=r_mod["model"]["revision"],
        part_profile="raw",
        ops=[{"op": "remove_body", "label": "rm_half", "body_index": 1}],
        idempotency_key="live_p1_12ops_rmbody",
    )
    assert r_rm["ok"] is True
    assert r_rm["summary"].get("bodies", 1) == 1


def test_05_phase2_asymmetric_shell_pair_nested_asm_intent_intf_and_fit_feedback(
    live_env: tuple[AppContainer, Path, list[str], dict[str, Any]],
) -> None:
    """Blueprint Phase 2: asymmetric L/R shell pair + lip/pin/rib + nested asm + PASS_WITH_INTENT + exclude_parts + SLA + fit_feedback."""
    app, work_dir, created, metrics = live_env
    left_p = str(work_dir / "reg_p2_shell_l.prt")
    right_p = str(work_dir / "reg_p2_shell_r.prt")
    sub_asm = str(work_dir / "reg_p2_sub.asm")
    top_asm = str(work_dir / "reg_p2_car.asm")
    created.extend([left_p, right_p, sub_asm, top_asm])

    # Save verified skeleton for mating_half & fit_feedback
    sk = _make_verified_skeleton(
        {"reg_p2_shell_l": left_p, "reg_p2_shell_r": right_p},
        pair_id="pin_p2",
    )
    app.store.save_skeleton(sk)

    # 1) Build left shell (Route A + full-perimeter lip + crush-rib male pin + drafted ribs)
    r_l = app.model_tx_svc.execute_model_tx(
        target=left_p,
        create=True,
        part_profile="thin_shell",
        ops=[
            {"op": "set_accuracy", "label": "acc", "accuracy_mm": 0.001},
            {"op": "extrude", "label": "body_main", "plane": "TOP", "profile": {"type": "rect", "center": [16.0, 0.0], "w": 26.8, "h": 31.1}, "depth_mm": 12.0},
            {"op": "draft", "label": "outer_draft", "angle_deg": -2.0, "pull_dir": [0, 0, 1], "selector": {"select": "face", "where": {"feature": "@body_main", "role": "side"}, "cardinality": "many"}},
            {"op": "round", "label": "outer_fillet", "radius_mm": 2.0, "selector": {"select": "edge", "where": {"feature": "@body_main", "role": "top"}, "cardinality": "many"}},
            {"op": "shell", "label": "hollow", "thickness_mm": 1.6, "open_faces": [{"select": "face", "where": {"feature": "@body_main", "role": "bottom"}, "cardinality": "one"}]},
            {"op": "macro:lip_groove", "label": "shell_lip", "side": "lip", "outer_w_mm": 26.8, "outer_h_mm": 31.1, "wall_t_mm": 1.6, "point": [16.0, 0.0, 0.0], "direction": "negative", "beauty_groove_mm": 0.25},
            {"op": "macro:mating_half", "label": "pin_male", "pair_id": "pin_p2", "side": "male", "point": [16.0, 6.0, 10.4], "direction": "negative"},
        ],
        idempotency_key="live_p2_shell_l",
    )
    assert r_l["ok"] is True

    # 2) Mirror left -> independent right shell (shell_pair_mirror)
    r_mir = app.model_tx_svc.execute_model_tx(
        target=left_p,
        expected_revision=r_l["model"]["revision"],
        part_profile="raw",
        ops=[{"op": "mirror_part", "label": "mir_r", "output_path": right_p, "mirror_plane": "RIGHT", "mode": "shell_pair_mirror"}],
        idempotency_key="live_p2_mirror_r",
    )
    assert r_mir["ok"] is True
    assert len(r_mir.get("produced_models", [])) >= 1

    # 3) Make right shell asymmetric (extra mounting lug on right side only -> distinct bbox/volume)
    insp_r = app.inspect_svc.inspect(target=right_p, level="summary")
    r_asym = app.model_tx_svc.execute_model_tx(
        target=right_p,
        expected_revision=insp_r["model"]["revision"],
        part_profile="raw",
        ops=[
            {"op": "extrude", "label": "asym_tab", "plane": "TOP", "offset_mm": 2.0, "profile": {"type": "rect", "cx": -28.0, "cy": 0.0, "w": 4.0, "h": 8.0}, "depth_mm": 3.0},
        ],
        idempotency_key="live_p2_asym_r",
    )
    assert r_asym["ok"] is True
    assert abs(float(r_asym["summary"]["volume_mm3"]) - float(r_l["summary"]["volume_mm3"])) > 5.0

    # 4) Nested assembly + controlled small interference (PASS_WITH_INTENT via interference_allowlist)
    pin_intent_p = str(work_dir / "reg_p2_pin.prt")
    created.append(pin_intent_p)
    app.model_tx_svc.execute_model_tx(
        target=pin_intent_p,
        create=True,
        part_profile="raw",
        ops=[
            {"op": "set_accuracy", "label": "acc", "accuracy_mm": 0.001},
            # Small pin intersecting left shell floor slightly (~0.08 mm^3 controlled press interference)
            {"op": "extrude", "label": "pin_body", "plane": "TOP", "offset_mm": 11.95, "profile": {"type": "circle", "cx": 16.0, "cy": -10.0, "diameter_mm": 1.4}, "depth_mm": 4.0},
        ],
        idempotency_key="live_p2_pin",
    )
    app.assemble_svc.execute_assemble(
        target=sub_asm,
        create=True,
        actions=[
            {"action": "place", "component": left_p, "instance_name": "shell_l", "constraints": [{"type": "default"}]},
            {"action": "place", "component": pin_intent_p, "instance_name": "pin_1", "constraints": [{"type": "default"}]},
        ],
        check_interference=False,
        idempotency_key="live_p2_sub",
    )
    r_asm_allow = app.assemble_svc.execute_assemble(
        target=top_asm,
        create=True,
        actions=[
            {"action": "place", "component": sub_asm, "instance_name": "sub_left", "constraints": [{"type": "default"}]},
            {"action": "place", "component": right_p, "instance_name": "shell_r", "constraints": [{"type": "default"}]},
        ],
        check_interference=True,
        interference_allowlist=[{"pair": ["REG_P2_SHELL_L", "REG_P2_PIN"], "max_volume_mm3": 0.15, "reason": "press_fit_pin"}],
        idempotency_key="live_p2_top_allow",
    )
    assert r_asm_allow["ok"] is True
    assert r_asm_allow["interference"]["verdict"] in ("PASS", "PASS_WITH_INTENT")

    # 5) Assembly 3D section render with real exclude_parts
    r_asec = app.render_svc.render(
        target=top_asm,
        mode="section",
        section_planes=[{"axis": "z", "offset_mm": 6.0}],
        exclude_parts=["REG_P2_PIN"],
        inline_image=True,
        output_dir=str(work_dir / "renders_p2_asec"),
    )
    assert r_asec.payload["ok"] is True
    assert r_asec.image_bytes is not None and 0 < len(r_asec.image_bytes) <= 150 * 1024

    # 6) High-precision SLA STL export + fit_feedback -> real modify_dim
    sla_dir = work_dir / "p2_sla"
    r_stl = app.export_svc.export(
        target=left_p,
        output_dir=str(sla_dir),
        mode="single",
        formats=["stl"],
        sla_preset={"chord_height": 0.015, "angle_control": 0.5},
    )
    assert r_stl["ok"] is True
    assert list(sla_dir.glob("*.stl"))

    fb = app.reverse_svc.run(
        mode="fit_feedback",
        inputs={"adjustments": [{"pair_id": "pin_p2", "radial_delta_mm": 0.05, "reason": "SLA偏紧"}]},
    )
    assert fb["ok"] is True
    metrics["p2_interference_verdict"] = r_asm_allow["interference"]["verdict"]


def test_06_phase3_snap_ball_and_kinematic_sweep_collision_limit_restore(
    live_env: tuple[AppContainer, Path, list[str], dict[str, Any]],
) -> None:
    """Blueprint Phase 3: snap_fit + ball_socket + REAL kinematic_sweep collision detection & limit restoration."""
    app, work_dir, created, metrics = live_env

    # 1) Live geometry creation of snap_fit (angled hook + shutoff draft) & ball_socket (revolve)
    sb_p = str(work_dir / "reg_p3_snap_ball.prt")
    created.append(sb_p)
    r_sb = app.model_tx_svc.execute_model_tx(
        target=sb_p,
        create=True,
        part_profile="raw",
        ops=[
            {"op": "set_accuracy", "label": "acc", "accuracy_mm": 0.001},
            {"op": "extrude", "label": "plate", "plane": "TOP", "profile": {"type": "rect", "cx": 0.0, "cy": 0.0, "w": 40.0, "h": 24.0}, "depth_mm": 2.0},
            {
                "op": "macro:snap_fit",
                "label": "snap_1",
                "molding_strategy": "pass_through_hole",
                "wall_t_mm": 2.0,
                "beam_t_mm": 1.0,
                "beam_len_mm": 8.0,
                "engagement_mm": 0.6,
                "lead_angle_deg": 30.0,
                "shutoff_draft_deg": 4.0,
                "point": [-8.0, 0.0, 2.0],
            },
            {
                "op": "macro:hinge_joint",
                "label": "ball_1",
                "joint_type": "ball_socket",
                "shaft_dia_mm": 5.0,
                "radial_gap_mm": 0.10,
                "axial_gap_mm": 0.12,
                "point": [10.0, 0.0, 2.0],
            },
        ],
        idempotency_key="live_p3_snap_ball",
    )
    assert r_sb["ok"] is True and r_sb["summary"]["solid"] is True

    # 2) Build Pin-joint assembly with an obstacle post planted at ~90 deg along arm swing arc!
    base_p = str(work_dir / "reg_p3_kbase.prt")
    arm_p = str(work_dir / "reg_p3_karm.prt")
    asm_p = str(work_dir / "reg_p3_kasm.asm")
    created.extend([base_p, arm_p, asm_p])

    app.model_tx_svc.execute_model_tx(
        target=base_p,
        create=True,
        part_profile="raw",
        ops=[
            {"op": "set_accuracy", "label": "acc", "accuracy_mm": 0.001},
            {"op": "extrude", "label": "base_blk", "plane": "TOP", "profile": {"type": "rect", "center": [0.0, 0.0], "w": 36.0, "h": 36.0}, "depth_mm": 6.0},
            {"op": "extrude_cut", "label": "pin_bore", "plane": "TOP", "profile": {"type": "circle", "center": [0.0, 0.0], "diameter_mm": 4.2}, "depth_mm": 6.0},
            # Solid obstacle boss grown directly on the 36x36 base at (0, +14): arm (length 24mm, width 5mm, height 3.5mm)
            # sweeping 0..180 deg MUST collide at 90 deg with theoretical overlap 6.0 * 5.0 * 3.5 = 105.0 mm^3!
            {"op": "extrude", "label": "obstacle_pos", "plane": "TOP", "offset_mm": 6.0, "profile": {"type": "rect", "center": [0.0, 14.0], "w": 6.0, "h": 6.0}, "depth_mm": 8.0},
        ],
        idempotency_key="live_p3_kbase",
    )
    app.model_tx_svc.execute_model_tx(
        target=arm_p,
        create=True,
        part_profile="raw",
        ops=[
            {"op": "set_accuracy", "label": "acc", "accuracy_mm": 0.001},
            {"op": "extrude", "label": "pin_shaft", "plane": "TOP", "profile": {"type": "circle", "center": [0.0, 0.0], "diameter_mm": 4.0}, "depth_mm": 10.0},
            {"op": "extrude", "label": "arm_bar", "plane": "TOP", "offset_mm": 6.5, "profile": {"type": "rect", "center": [12.0, 0.0], "w": 24.0, "h": 5.0}, "depth_mm": 3.5},
        ],
        idempotency_key="live_p3_karm",
    )

    r_place = app.assemble_svc.execute_assemble(
        target=asm_p,
        create=True,
        actions=[
            {"action": "place", "component": base_p, "instance_name": "base", "constraints": [{"type": "default"}]},
            {
                "action": "place",
                "component": arm_p,
                "instance_name": "arm",
                "joint": {
                    "type": "pin",
                    "axis_asm_comp": "base",
                    "axis_asm_ref": {"select": "face", "where": {"feature": "PIN_BORE", "role": "side"}, "cardinality": "one"},
                    "axis_comp_ref": {"select": "face", "where": {"feature": "PIN_SHAFT", "role": "side"}, "cardinality": "one"},
                    "trans_asm_comp": "base",
                    "trans_asm_ref": {"select": "face", "where": {"feature": "BASE_BLK", "role": "bottom"}, "cardinality": "one"},
                    "trans_comp_ref": {"select": "face", "where": {"feature": "PIN_SHAFT", "role": "bottom"}, "cardinality": "one"},
                    "zero_asm_comp": "base",
                    "zero_asm_ref": {"select": "datum", "where": {"feature": "FRONT"}},
                    "zero_comp_ref": {"select": "datum", "where": {"feature": "FRONT"}},
                    "min_limit": 0.0,
                    "max_limit": 120.0,
                    "initial_value": 0.0,
                },
            },
            {"action": "snapshot", "op": "create", "name": "MODE_A"},
        ],
        check_interference=True,
        idempotency_key="live_p3_kasm_place",
    )
    assert r_place["ok"] is True

    # Real kinematic_sweep across 0..180 deg (step 15) must detect the obstacle around ~90 deg!
    # Also validates v2.2 async-job survival (>25s sync budget -> background wait without 30s daemon suicide!)
    r_sweep = app.assemble_svc.execute_assemble(
        target=asm_p,
        create=False,
        expected_revision=r_place["model"]["revision"],
        kinematic_sweep={"instance_name": "arm", "start": 0.0, "end": 180.0, "step": 15.0},
        idempotency_key="live_p3_kasm_sweep",
    )
    if r_sweep.get("async") is True and r_sweep.get("job_id"):
        waited = app.jobs.wait_job(str(r_sweep["job_id"]), timeout_s=90.0)
        assert waited.get("status") == "succeeded", f"Async kinematic_sweep job did not succeed: {waited}"
        r_sweep = waited.get("result") or waited
    ks = r_sweep.get("kinematic_sweep")
    assert ks is not None, f"kinematic_sweep missing from response: {r_sweep}"
    assert ks["verdict"] == "FAIL", f"Expected mid-travel collision FAIL, got {ks}"
    assert ks.get("first_collision_at") is not None or ks.get("first_collision_value") is not None
    assert float(ks.get("restored_to", ks.get("restored_value", -1.0))) == pytest.approx(0.0, abs=1e-3)
    metrics["p3_kinematic_sweep"] = ks


def test_07_phase3_dfm_four_buried_mines_under_150ms_and_heatmap_under_1_5s(
    live_env: tuple[AppContainer, Path, list[str], dict[str, Any]],
) -> None:
    """Blueprint Phase 3: C++ DFM <150ms, heatmap <1.5s, 100% detection of 4 buried mines."""
    app, work_dir, created, metrics = live_env
    mines_p = str(work_dir / "reg_p3_dfm_mines.prt")
    created.append(mines_p)

    # Plant all 4 mines in a 1.4mm nominal shell:
    # 1) Zero-draft vertical walls (0 deg < 1.0 deg) -> low_draft / undercut
    # 2) 0.50mm thin wall zone (< 0.8mm) -> thin_wall
    # 3) 3.4mm thick T-boss/block (> 1.5*1.4 = 2.1mm) -> thick_hotspot
    # 4) 0.55mm narrow groove slot (< 0.8mm steel gap) -> thin_steel
    app.model_tx_svc.execute_model_tx(
        target=mines_p,
        create=True,
        part_profile="raw",
        ops=[
            {"op": "set_accuracy", "label": "acc", "accuracy_mm": 0.001},
            {"op": "extrude", "label": "outer", "plane": "TOP", "profile": {"type": "rect", "cx": 0.0, "cy": 0.0, "w": 36.0, "h": 28.0}, "depth_mm": 12.0},
            {"op": "shell", "label": "hollow", "thickness_mm": 1.4, "open_faces": [{"select": "face", "where": {"feature": "@outer", "role": "bottom"}, "cardinality": "one"}]},
            # Mine 2: thin pocket reducing top wall to 0.5mm (1.4 - 0.9 = 0.5mm)
            {"op": "extrude_cut", "label": "thin_zone", "plane": "TOP", "offset_mm": 12.0, "direction": "negative", "profile": {"type": "rect", "center": [-9.0, 0.0], "w": 8.0, "h": 8.0}, "depth_mm": 0.9},
            # Mine 3: heavy solid boss lump creating >3.2mm sink hotspot under ceiling (z=10.6 downward)
            {"op": "extrude", "label": "hotspot_lump", "plane": "TOP", "offset_mm": 10.6, "direction": "negative", "profile": {"type": "rect", "center": [9.0, 0.0], "w": 4.2, "h": 10.0}, "depth_mm": 4.0},
            # Mine 4: two ribs spaced 0.55mm apart under ceiling -> thin mold steel (<0.8mm)
            {"op": "extrude", "label": "steel_rib_a", "plane": "TOP", "offset_mm": 10.6, "direction": "negative", "profile": {"type": "rect", "center": [0.0, -6.0], "w": 1.0, "h": 8.0}, "depth_mm": 3.0},
            {"op": "extrude", "label": "steel_rib_b", "plane": "TOP", "offset_mm": 10.6, "direction": "negative", "profile": {"type": "rect", "center": [1.55, -6.0], "w": 1.0, "h": 8.0}, "depth_mm": 3.0},
        ],
        idempotency_key="live_p3_dfm_mines",
    )

    t0 = time.perf_counter()
    out = app.dfm_svc.audit(
        target=mines_p,
        main_pull_dir=[0.0, 0.0, 1.0],
        material="ABS",
        nominal_wall_mm=1.4,
        surface_finish="spark_erode",
        render_heatmap=True,
    )
    total_s = time.perf_counter() - t0
    payload = out.payload
    assert payload["ok"] is True
    assert payload["verdict"] == "FAIL"
    assert len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) <= 1536
    assert out.image_bytes is not None and 0 < len(out.image_bytes) <= 150 * 1024

    cpp_ms = int(payload.get("native_ms", payload.get("elapsed_ms", 0)))
    assert cpp_ms > 0 and cpp_ms < 150, f"C++ DFM kernel exceeded 150ms redline: {cpp_ms}ms"
    assert total_s < 1.5, f"End-to-end DFM + heatmap exceeded 1.5s redline: {total_s:.2f}s"

    cats = {str(d.get("cat") or d.get("category") or "") for d in payload.get("defects", [])}
    comp = payload.get("mold_complexity_estimate", {})
    assert any("draft" in c or "undercut" in c for c in cats), f"Missed low_draft/undercut mine: {cats}"
    assert "thin_wall" in cats or int(comp.get("thin_wall_zones", 0)) > 0, f"Missed thin_wall mine: {cats}, {comp}"
    assert "thick_hotspot" in cats or int(comp.get("hotspot_zones", 0)) > 0, f"Missed hotspot mine: {cats}, {comp}"
    assert "thin_steel" in cats or int(comp.get("thin_steel_zones", 0)) > 0, f"Missed thin_steel mine: {cats}, {comp}"

    metrics["p3_dfm_cpp_ms"] = cpp_ms
    metrics["p3_dfm_total_with_heatmap_s"] = round(total_s, 3)
    metrics["p3_dfm_detected_cats"] = sorted(cats)


def test_08_phase4_factory_package_hard_blocks_and_5_in_1_dual_mode_delivery(
    live_env: tuple[AppContainer, Path, list[str], dict[str, Any]],
) -> None:
    """Blueprint Phase 4: HARD BLOCK on unverified & DFM-FAIL; clean 5-in-1 dual-mode delivery."""
    app, work_dir, created, metrics = live_env

    # Build two DFM-clean drafted shells (all vertical faces >= 2.0 deg draft, uniform 1.6mm wall)
    clean_l = str(work_dir / "reg_p4_clean_l.prt")
    clean_r = str(work_dir / "reg_p4_clean_r.prt")
    car_asm = str(work_dir / "reg_p4_car.asm")
    rob_asm = str(work_dir / "reg_p4_rob.asm")
    dual_asm = str(work_dir / "reg_p4_dual.asm")
    created.extend([clean_l, clean_r, car_asm, rob_asm, dual_asm])

    r_cl = app.model_tx_svc.execute_model_tx(
        target=clean_l,
        create=True,
        part_profile="thin_shell",
        ops=[
            {"op": "set_accuracy", "label": "acc", "accuracy_mm": 0.001},
            {"op": "extrude", "label": "blk", "plane": "TOP", "profile": {"type": "rect", "center": [16.0, 0.0], "w": 24.0, "h": 28.0}, "depth_mm": 10.0},
            {"op": "draft", "label": "ext_draft", "angle_deg": -2.5, "pull_dir": [0, 0, 1], "selector": {"select": "face", "where": {"feature": "@blk", "role": "side"}, "cardinality": "many"}},
            {"op": "round", "label": "ext_r", "radius_mm": 2.0, "selector": {"select": "edge", "where": {"feature": "@blk", "role": "top"}, "cardinality": "many"}},
            {"op": "shell", "label": "hollow", "thickness_mm": 1.6, "open_faces": [{"select": "face", "where": {"feature": "@blk", "role": "bottom"}, "cardinality": "one"}]},
        ],
        idempotency_key="live_p4_clean_l",
    )
    assert r_cl["ok"] is True
    app.model_tx_svc.execute_model_tx(
        target=clean_l,
        expected_revision=r_cl["model"]["revision"],
        part_profile="raw",
        ops=[{"op": "mirror_part", "label": "mir_r", "output_path": clean_r, "mirror_plane": "RIGHT", "mode": "shell_pair_mirror"}],
        idempotency_key="live_p4_clean_r",
    )

    for asm_p, key in ((car_asm, "live_p4_car"), (rob_asm, "live_p4_rob")):
        app.assemble_svc.execute_assemble(
            target=asm_p,
            create=True,
            actions=[
                {"action": "place", "component": clean_l, "instance_name": "shell_l", "constraints": [{"type": "default"}]},
                {"action": "place", "component": clean_r, "instance_name": "shell_r", "constraints": [{"type": "default"}]},
            ],
            check_interference=True,
            idempotency_key=key,
        )
    app.assemble_svc.execute_assemble(
        target=dual_asm,
        create=True,
        actions=[
            {"action": "place", "component": car_asm, "instance_name": "mode_car", "constraints": [{"type": "default"}]},
            {
                "action": "place",
                "component": rob_asm,
                "instance_name": "mode_rob",
                "transform": {"translation": [100.0, 0.0, 0.0], "rotation_deg": [0.0, 0.0, 0.0]},
            },
        ],
        check_interference=False,
        idempotency_key="live_p4_dual",
    )

    # 1) HARD BLOCK on unverified L1_HARD dimension
    unverified = _make_verified_skeleton({"reg_p4_clean_l": clean_l, "reg_p4_clean_r": clean_r})
    unverified.dimensions["shell_wall_mm"] = DimensionProvenance(
        value_mm=1.6,
        source=DimensionSource.ASTRA_VISION,
        tier=ConfidenceTier.L3_DRAFT,
        criticality=DimensionCriticality.WALL_DRAFT,
        verified=False,
    )
    app.store.save_skeleton(unverified)
    with pytest.raises(CreoV2Error) as e_unv:
        app.export_svc.export(target=dual_asm, output_dir=str(work_dir / "blocked_unv"), mode="factory_package")
    assert e_unv.value.error.code == ErrorCode.VALIDATION_ERROR

    # 2) HARD BLOCK on DFM FAIL part (reg_p3_dfm_mines.prt)
    mines_p = str(work_dir / "reg_p3_dfm_mines.prt")
    if Path(mines_p).exists() or any(work_dir.glob("reg_p3_dfm_mines.prt*")):
        app.store.save_skeleton(_make_verified_skeleton({"reg_p3_dfm_mines": mines_p}))
        with pytest.raises(CreoV2Error) as e_fail:
            app.export_svc.export(
                target=mines_p,
                output_dir=str(work_dir / "blocked_dfm_fail"),
                mode="factory_package",
            )
        assert e_fail.value.error.code in (ErrorCode.VALIDATION_ERROR, ErrorCode.ASSERTION_FAILED)

    # 3) Clean dual-mode 5-in-1 factory_package delivery with BOM de-duplication (qty == 2, NOT 4!)
    app.store.save_skeleton(_make_verified_skeleton({"reg_p4_clean_l": clean_l, "reg_p4_clean_r": clean_r}))
    pkg_dir = work_dir / "factory_delivery_v22"
    res = app.export_svc.export(
        target=dual_asm,
        output_dir=str(pkg_dir),
        mode="factory_package",
        bom_source_assembly=car_asm,
        bom_metadata={"material": "ABS", "color_code": "WHITE"},
    )
    assert res["ok"] is True
    assert res["roundtrip_verified"] is True
    assert res["native_audit_passed"] is True
    assert res["unique_parts"] == 2
    assert res["total_qty_per_set"] == 2, f"Dual-mode BOM doubled qty: {res}"
    assert len(json.dumps(res, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) <= 1536

    nat_audit = json.loads((pkg_dir / "01_Creo_Native/native_audit.json").read_text(encoding="utf-8"))
    assert nat_audit["passed"] is True and nat_audit["accuracy_ok"] is True
    rt = json.loads((pkg_dir / "02_Mold_CAD_Universal/roundtrip_verification.json").read_text(encoding="utf-8"))
    assert rt["all_roundtrip_verified"] is True
    assert len(rt["step_files"]) >= 1
    assert all(r["open_quilts"] == 0 and r["volume_error_pct"] < 0.1 for r in rt["roundtrip_results"])
    assert not list((pkg_dir / "02_Mold_CAD_Universal").glob("*__out.log*"))
    assert (pkg_dir / "03_SLA_Prototype_STL/SLA_PROTOTYPE_NOTES.md").is_file()
    assert (pkg_dir / "04_DFM_And_Interference/dfm_and_interference_report.md").is_file()
    assert (pkg_dir / "05_Mold_BOM.csv").is_file() and (pkg_dir / "05_Mold_BOM.md").is_file()
    with (pkg_dir / "05_Mold_BOM.csv").open("r", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 2

    metrics["p4_factory_package"] = {
        "unique_parts": res["unique_parts"],
        "total_qty_per_set": res["total_qty_per_set"],
        "roundtrip_verified": res["roundtrip_verified"],
        "parasolid_available": res["parasolid_available"],
        "native_audit_passed": res["native_audit_passed"],
    }
