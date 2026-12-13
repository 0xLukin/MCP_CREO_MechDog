"""Phase 2 & 3 (100x evolution) live Creo 12.4 factory-grade hard-acceptance suite.

Focus: Plastic & transforming toy physical reverse-engineering -> Q-Tank factory standard modeling
-> 8-in-1 factory mold delivery (including real .drw/.pdf/.dxf 2D drawings & QA hard signoff).

Run explicitly against a live Creo 12.4 GUI session + latest build/creo_worker.exe:
    .venv\\Scripts\\python.exe -m pytest tests/v2_live/test_phase23_live.py -v -s
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from PIL import Image, ImageChops

from creo_v2.adapters.native_pipe import NativePipeCreoEngine
from creo_v2.adapters.workspace import LocalWorkspaceStore
from creo_v2.domain.errors import CreoV2Error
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


def _snapshot_dir(directory: Path) -> dict[str, tuple[int, int]]:
    snap: dict[str, tuple[int, int]] = {}
    if not directory.is_dir():
        return snap
    for p in directory.iterdir():
        st = p.stat()
        snap[p.name] = (st.st_size, st.st_mtime_ns)
    return snap


def _make_verified_skeleton(part_specs: dict[str, str]) -> SkeletonDocument:
    parts = {
        pid: PartInventoryEntry(
            part_id=pid,
            display_name=pid,
            material="ABS",
            surface_finish="spark_erode",
            nominal_wall_mm=1.6,
            file_ref=rel_path,
        )
        for pid, rel_path in part_specs.items()
    }
    pids = list(part_specs)
    return SkeletonDocument(
        product_name="P23_QTank_Factory_Standard",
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
            "pair_pin": MatingPairSpec(
                pair_id="pair_pin",
                fit_category=FitCategory.PRESS_FIT_PIN,
                male_part=pids[0],
                female_part=pids[1] if len(pids) > 1 else pids[0],
                nominal_diameter_mm=2.0,
                center_xyz_mm=(12.0, 0.0, 0.0),
                verified=True,
            )
        },
    )


@pytest.fixture(scope="module")
def live_p23_env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[AppContainer, Path, list[str], dict[str, Any]]]:
    work_dir = tmp_path_factory.mktemp("creo_p23_live")
    engine = NativePipeCreoEngine(REPO_ROOT, auto_spawn=True)
    probe = engine.ping()
    if probe.get("protocol_version") != 2:
        pytest.fail(f"Expected Creo v2 daemon, got: {probe}")
    if not probe.get("gui_available"):
        pytest.fail(f"Live Phase 2/3 acceptance requires Creo 12.4 GUI session: {probe}")

    store = LocalWorkspaceStore(work_dir)
    app = build_container(work_dir, engine=engine, store=store, load_reverse_ext=True)
    created_refs: list[str] = []
    metrics: dict[str, Any] = {}
    qtank_before = _snapshot_dir(QTANK_DIR)

    yield app, work_dir, created_refs, metrics

    for ref_str in reversed(created_refs):
        try:
            engine.session_action("erase", target=ModelRef.parse(ref_str), force_erase=True)
        except Exception:
            pass
    qtank_after = _snapshot_dir(QTANK_DIR)
    assert qtank_before == qtank_after, "Phase 2/3 live suite mutated Q-Tank directory!"
    print("\n=== LIVE PHASE 2/3 100x HARD METRICS ===")
    print(json.dumps(metrics, ensure_ascii=False, indent=2))


def test_p23_01_advanced_surface_and_molding_native_kernel(
    live_p23_env: tuple[AppContainer, Path, list[str], dict[str, Any]],
) -> None:
    """Live Creo 12.4: surface_offset Quilt (0 solid vol delta) + surface_thicken + G2 boundary_blend
    + split draft + variable-radius round + non-uniform shell + traj_rib + sketch text emboss."""
    app, work_dir, created, metrics = live_p23_env

    # 1A: True surface_offset Quilt (0 solid volume change) -> surface_thicken (real solid growth)
    surf_p = str(work_dir / "p23_surf_offset.prt")
    created.append(surf_p)
    r_base = app.model_tx_svc.execute_model_tx(
        target=surf_p,
        create=True,
        part_profile="raw",
        ops=[
            {"op": "set_accuracy", "label": "acc", "accuracy_mm": 0.001},
            {"op": "extrude", "label": "base_blk", "plane": "TOP", "profile": {"type": "rect", "center": [0.0, 0.0], "w": 24.0, "h": 18.0}, "depth_mm": 6.0},
        ],
        idempotency_key="p23_surf_base",
    )
    assert r_base["ok"] is True
    vol_base = float(r_base["summary"]["volume_mm3"])
    assert vol_base == pytest.approx(24.0 * 18.0 * 6.0, rel=0.02)

    r_off = app.model_tx_svc.execute_model_tx(
        target=surf_p,
        create=False,
        expected_revision=r_base["model"]["revision"],
        part_profile="raw",
        ops=[
            {
                "op": "surface_offset",
                "label": "off_quilt",
                "reference": {"select": "face", "where": {"feature": "BASE_BLK", "role": "top"}, "cardinality": "one"},
                "distance_mm": 2.0,
                "side": "positive",
            }
        ],
        idempotency_key="p23_surf_off",
    )
    assert r_off["ok"] is True
    vol_after_off = float(r_off["summary"]["volume_mm3"])
    assert abs(vol_after_off - vol_base) < 1.0, f"surface_offset mutated solid volume: {vol_base} -> {vol_after_off}"

    r_thk = app.model_tx_svc.execute_model_tx(
        target=surf_p,
        create=False,
        expected_revision=r_off["model"]["revision"],
        part_profile="raw",
        ops=[{"op": "surface_thicken", "label": "thk_cap", "reference": "OFF_QUILT", "thickness_mm": 1.2, "side": "positive", "mode": "add"}],
        idempotency_key="p23_surf_thk",
    )
    assert r_thk["ok"] is True
    vol_after_thk = float(r_thk["summary"]["volume_mm3"])
    assert vol_after_thk > vol_base + 100.0, f"surface_thicken failed to add solid volume: {vol_base} -> {vol_after_thk}"

    # 1B: G2 boundary_blend across 3 sections
    bb_p = str(work_dir / "p23_g2_blend.prt")
    created.append(bb_p)
    r_bb = app.model_tx_svc.execute_model_tx(
        target=bb_p,
        create=True,
        part_profile="raw",
        ops=[
            {"op": "set_accuracy", "label": "acc", "accuracy_mm": 0.001},
            {"op": "sketch", "label": "sec_1", "plane": "TOP", "offset_mm": 0.0, "entities": [{"type": "circle", "center": [0.0, 0.0], "radius": 10.0}]},
            {"op": "sketch", "label": "sec_2", "plane": "TOP", "offset_mm": 8.0, "entities": [{"type": "circle", "center": [0.0, 0.0], "radius": 12.5}]},
            {"op": "sketch", "label": "sec_3", "plane": "TOP", "offset_mm": 16.0, "entities": [{"type": "circle", "center": [0.0, 0.0], "radius": 8.0}]},
            {"op": "boundary_blend", "label": "hull_g2", "sections": ["SEC_1", "SEC_2", "SEC_3"], "continuity": "G2"},
        ],
        idempotency_key="p23_g2_blend",
    )
    assert r_bb["ok"] is True
    assert int(r_bb["summary"]["features"]) >= 5
    bb_bbox = r_bb["summary"]["bbox_mm"]
    assert float(bb_bbox[2]) == pytest.approx(16.0, abs=1.0)

    # 1C: Split draft + variable-radius round + non-uniform shell + traj_rib + sketch text emboss
    mold_p = str(work_dir / "p23_adv_molding.prt")
    created.append(mold_p)
    r_m1 = app.model_tx_svc.execute_model_tx(
        target=mold_p,
        create=True,
        part_profile="raw",
        ops=[
            {"op": "set_accuracy", "label": "acc", "accuracy_mm": 0.001},
            {"op": "datum_plane", "label": "SPLIT_MID", "reference": {"kind": "datum_plane", "axis": "z"}, "offset_mm": 6.0},
            {"op": "extrude", "label": "body_main", "plane": "TOP", "profile": {"type": "rect", "center": [0.0, 0.0], "w": 36.0, "h": 26.0}, "depth_mm": 12.0},
            {
                "op": "draft",
                "label": "split_dr",
                "faces": [{"select": "face", "where": {"feature": "BODY_MAIN", "role": "side"}, "cardinality": "many"}],
                "hinge_face": "SPLIT_MID",
                "pull_dir": [0.0, 0.0, 1.0],
                "split_by": "neutral",
                "angle_deg": 2.0,
                "angle2_deg": 2.5,
            },
            {
                "op": "round",
                "label": "var_rnd",
                "edges": [{"select": "edge", "where": {"feature": "BODY_MAIN", "role": "top", "normal": [1.0, 0.0, 0.0]}, "cardinality": "many"}],
                "variable_radii": [{"t": 0.0, "radius_mm": 0.8}, {"t": 1.0, "radius_mm": 2.2}],
            },
            {
                "op": "shell",
                "label": "var_shell",
                "thickness_mm": 1.4,
                "open_faces": [{"select": "face", "where": {"feature": "BODY_MAIN", "role": "bottom"}, "cardinality": "one"}],
                "spec_thicknesses": [{"face": {"select": "face", "where": {"feature": "BODY_MAIN", "role": "top"}, "cardinality": "one"}, "thickness_mm": 2.2}],
            },
        ],
        idempotency_key="p23_adv_molding_1",
    )
    assert r_m1["ok"] is True and r_m1["summary"]["solid"] is True

    r_m2 = app.model_tx_svc.execute_model_tx(
        target=mold_p,
        create=False,
        expected_revision=r_m1["model"]["revision"],
        part_profile="raw",
        ops=[
            {
                "op": "traj_rib",
                "label": "cross_rib",
                "plane": "TOP",
                "offset_mm": 9.8,
                "direction": "negative",
                "lines": [[[-8.0, 0.0], [8.0, 0.0]], [[0.0, -6.0], [0.0, 6.0]]],
                "thickness_mm": 0.9,
                "height_mm": 3.5,
                "draft_deg": 0.8,
                "top_round_mm": 0.2,
            },
            {
                "op": "extrude",
                "label": "logo_emboss",
                "plane": "TOP",
                "offset_mm": 12.0,
                "direction": "positive",
                "profile": {"type": "text", "name": "txt_qt", "text": "QT", "origin": [-4.0, -2.0], "height_mm": 4.0},
                "depth_mm": 0.4,
            },
        ],
        idempotency_key="p23_adv_molding_2",
    )
    assert r_m2["ok"] is True and r_m2["summary"]["solid"] is True
    assert float(r_m2["summary"]["volume_mm3"]) > float(r_m1["summary"]["volume_mm3"])

    metrics["p23_01_surface_and_molding"] = {
        "vol_base": round(vol_base, 2),
        "vol_after_surface_offset": round(vol_after_off, 2),
        "vol_after_surface_thicken": round(vol_after_thk, 2),
        "g2_blend_bbox_mm": r_bb["summary"]["bbox_mm"],
        "adv_molding_vol_mm3": round(float(r_m2["summary"]["volume_mm3"]), 2),
        "adv_molding_features": int(r_m2["summary"]["features"]),
    }


def test_p23_02_surgical_auto_heal_live_creo_closed_loop(
    live_p23_env: tuple[AppContainer, Path, list[str], dict[str, Any]],
) -> None:
    """Live Creo 12.4: oversized failing round + micro-gapped sketch converge cleanly with auto_heal=True."""
    app, work_dir, created, metrics = live_p23_env

    # 2A: Deliberately submit physically impossible R=3.5mm round inside a 4x4x3mm pocket (2*R=7.0 > 4.0mm width)
    # -> guaranteed Creo 12.4 failure -> auto_heal=True bisects radius (3.5 -> 2.275 -> 1.48mm) & succeeds!
    heal_p = str(work_dir / "p23_auto_heal.prt")
    created.append(heal_p)
    r_heal_base = app.model_tx_svc.execute_model_tx(
        target=heal_p,
        create=True,
        part_profile="raw",
        ops=[
            {"op": "set_accuracy", "label": "acc", "accuracy_mm": 0.001},
            {"op": "extrude", "label": "blk", "plane": "TOP", "profile": {"type": "rect", "center": [0.0, 0.0], "w": 16.0, "h": 12.0}, "depth_mm": 6.0},
            {"op": "extrude_cut", "label": "pocket", "plane": "TOP", "offset_mm": 6.0, "direction": "negative", "profile": {"type": "rect", "center": [0.0, 0.0], "w": 4.0, "h": 4.0}, "depth_mm": 3.0},
        ],
        idempotency_key="p23_auto_heal_base",
    )
    assert r_heal_base["ok"] is True
    r_heal = app.model_tx_svc.execute_model_tx(
        target=heal_p,
        create=False,
        expected_revision=r_heal_base["model"]["revision"],
        part_profile="raw",
        auto_heal=True,
        ops=[
            {
                "op": "round",
                "label": "giant_pocket_round",
                "radius_mm": 3.5,
                "edges": [{"select": "edge", "where": {"feature": "POCKET"}, "cardinality": "many"}],
            },
        ],
        idempotency_key="p23_auto_heal_round",
    )
    assert r_heal["ok"] is True and r_heal["summary"]["solid"] is True
    assert r_heal.get("healed") is True, f"Expected surgical auto_heal to trigger, got: {r_heal}"
    assert int(r_heal.get("healing_rounds", 0)) >= 1

    # 2B: Micro-gapped sketch (0.003mm gap) welded cleanly and extruded in live Creo
    weld_p = str(work_dir / "p23_weld_sketch.prt")
    created.append(weld_p)
    r_weld = app.model_tx_svc.execute_model_tx(
        target=weld_p,
        create=True,
        part_profile="raw",
        auto_heal=True,
        ops=[
            {"op": "set_accuracy", "label": "acc", "accuracy_mm": 0.001},
            {
                "op": "sketch",
                "label": "gapped_sk",
                "plane": "TOP",
                "entities": [
                    {"type": "line", "start": [0.0, 0.0], "end": [14.0, 0.0]},
                    {"type": "line", "start": [14.003, 0.0], "end": [14.0, 10.0]},
                    {"type": "line", "start": [14.0, 10.0], "end": [0.0, 10.0]},
                    {"type": "line", "start": [0.0, 10.0], "end": [0.0, 0.002]},
                ],
            },
            {"op": "extrude", "label": "weld_ext", "sketch": "GAPPED_SK", "depth_mm": 4.0},
        ],
        idempotency_key="p23_weld_sketch",
    )
    assert r_weld["ok"] is True and r_weld["summary"]["solid"] is True
    assert float(r_weld["summary"]["volume_mm3"]) == pytest.approx(14.0 * 10.0 * 4.0, rel=0.02)

    metrics["p23_02_surgical_heal"] = {
        "healed": r_heal.get("healed"),
        "healing_rounds": r_heal.get("healing_rounds"),
        "healing_log": r_heal.get("healing_log"),
        "welded_extrude_vol_mm3": round(float(r_weld["summary"]["volume_mm3"]), 2),
    }


def test_p23_03_top_down_skeleton_dag_simprep_famtable_and_exploded_render(
    live_p23_env: tuple[AppContainer, Path, list[str], dict[str, Any]],
) -> None:
    """Live Creo 12.4: Top-Down skeleton + Publish/Copy Geom (0 cycles) + Simprep + Famtable + Exploded View."""
    app, work_dir, created, metrics = live_p23_env

    asm_p = str(work_dir / "p23_skel_asm.asm")
    up_p = str(work_dir / "p23_td_up.prt")
    lo_p = str(work_dir / "p23_td_lo.prt")
    created.extend([asm_p, up_p, lo_p])

    for idx, (pp, z_off) in enumerate([(up_p, 0.0), (lo_p, 8.0)]):
        app.model_tx_svc.execute_model_tx(
            target=pp,
            create=True,
            part_profile="raw",
            ops=[
                {"op": "set_accuracy", "label": "acc", "accuracy_mm": 0.001},
                {"op": "extrude", "label": f"blk_{idx}", "plane": "TOP", "offset_mm": z_off, "profile": {"type": "rect", "center": [0.0, 0.0], "w": 20.0, "h": 16.0}, "depth_mm": 5.0},
            ],
            idempotency_key=f"p23_td_part_{idx}",
        )

    # Create assembly with two parts
    r_asm = app.assemble_svc.execute_assemble(
        target=asm_p,
        create=True,
        actions=[
            {"action": "place", "component": up_p, "instance_name": "td_up", "constraints": [{"type": "default"}]},
            {"action": "place", "component": lo_p, "instance_name": "td_lo", "constraints": [{"type": "default"}]},
        ],
        idempotency_key="p23_td_asm",
    )
    assert r_asm["ok"] is True

    # 1) Create skeleton + publish datum plane + one-way copy_geom into both parts
    r_sk = app.assemble_svc.execute_assemble(
        target=asm_p,
        create=False,
        actions=[
            {
                "action": "create_skeleton",
                "skeleton_name": "P23_MASTER_SKEL",
                "datums": [{"type": "plane", "name": "SPLIT_Z", "base": "XY", "offset_mm": 6.5}],
                "parameters": {"WALL_T": 1.4},
            }
        ],
    )
    assert r_sk["ok"] is True
    sk_rep = json.loads((work_dir / r_sk["report_path"]).read_text(encoding="utf-8"))
    sk_res = sk_rep["details"][0]
    skel_path = sk_res["skeleton_path"]
    created.append(skel_path)
    assert sk_res["track"] in ("aax_skeleton", "fixed_part_fallback")

    r_pg_cg = app.assemble_svc.execute_assemble(
        target=asm_p,
        create=False,
        actions=[
            {"action": "publish_geom", "target": skel_path, "name": "PUB_MAIN", "refs": ["SPLIT_Z"]},
            {"action": "copy_geom", "target": up_p, "source": skel_path, "assembly": asm_p, "publish_geom": "PUB_MAIN", "name": "CG_UP"},
            {"action": "copy_geom", "target": lo_p, "source": skel_path, "assembly": asm_p, "publish_geom": "PUB_MAIN", "name": "CG_LO"},
        ],
    )
    assert r_pg_cg["ok"] is True
    pg_rep = json.loads((work_dir / r_pg_cg["report_path"]).read_text(encoding="utf-8"))
    assert pg_rep["details"][1]["dag_audit"]["cycle_detected"] is False
    assert pg_rep["details"][2]["dag_audit"]["cycle_detected"] is False

    # Self-reference cycle MUST be blocked!
    with pytest.raises(CreoV2Error):
        app.assemble_svc.execute_assemble(
            target=asm_p,
            create=False,
            actions=[{"action": "copy_geom", "target": up_p, "source": up_p, "assembly": asm_p, "refs": ["TOP"]}],
        )

    # 2) Simprep create + activate + list
    r_sr = app.assemble_svc.execute_assemble(
        target=asm_p,
        create=False,
        actions=[
            {"action": "simprep", "op": "create", "name": "P23_LIGHT", "graphics_parts": ["p23_td_lo"], "activate": True},
            {"action": "simprep", "op": "list"},
        ],
    )
    assert r_sr["ok"] is True
    sr_rep = json.loads((work_dir / r_sr["report_path"]).read_text(encoding="utf-8"))
    rep_names = [r["name"].upper() for r in sr_rep["details"][1]["representations"]]
    assert "P23_LIGHT" in rep_names

    # 3) Famtable add_instance + list + retrieve on a part with parameter
    ft_res = app.engine.famtable(ModelRef.parse(up_p), action="add_instance", instance_name="P23_UP_ALT", values={}, work_dir=str(work_dir))
    assert ft_res.ok is True
    ft_list = app.engine.famtable(ModelRef.parse(up_p), action="list", work_dir=str(work_dir))
    assert any(i["name"].upper() == "P23_UP_ALT" for i in ft_list.instances)

    # 4) Exploded view color render <150KB with zero baseline drift
    before_h = app.inspect_svc.inspect(target=asm_p, level="summary")["model"]["state_hash"]
    r_exp = app.render_svc.render(target=asm_p, mode="exploded", explode_factor=1.8, inline_image=True, output_dir=str(work_dir / "p23_exp_render"))
    assert r_exp.payload["ok"] is True
    assert r_exp.image_bytes is not None and 0 < len(r_exp.image_bytes) <= 150 * 1024
    after_h = app.inspect_svc.inspect(target=asm_p, level="summary")["model"]["state_hash"]
    assert after_h == before_h, "Exploded render contaminated assembly state_hash!"

    metrics["p23_03_skeleton_simprep_famtable_exploded"] = {
        "skeleton_track": sk_res["track"],
        "is_creo_skeleton": sk_res["is_creo_skeleton"],
        "simprep_reps": rep_names,
        "famtable_instances": len(ft_list.instances),
        "exploded_kb": round(len(r_exp.image_bytes) / 1024.0, 1),
    }


def test_p23_04_transform_sequence_gear_slider_pull_opt_and_visual_diff(
    live_p23_env: tuple[AppContainer, Path, list[str], dict[str, Any]],
) -> None:
    """Live Creo 12.4: multi-stage transform_sequence + swept_envelope_stl + macro:gear & dovetail_slider
    + <150ms optimize_pull_dir + quantitative OpenCV compare."""
    app, work_dir, created, metrics = live_p23_env

    # 4A: Multi-stage transform_sequence with obstacle collision + swept_envelope_stl + full restore
    base_p = str(work_dir / "p23_seq_base.prt")
    arm_p = str(work_dir / "p23_seq_arm.prt")
    asm_p = str(work_dir / "p23_seq_asm.asm")
    created.extend([base_p, arm_p, asm_p])

    app.model_tx_svc.execute_model_tx(
        target=base_p,
        create=True,
        part_profile="raw",
        ops=[
            {"op": "set_accuracy", "label": "acc", "accuracy_mm": 0.001},
            {"op": "extrude", "label": "base_blk", "plane": "TOP", "profile": {"type": "rect", "center": [0.0, 0.0], "w": 36.0, "h": 36.0}, "depth_mm": 6.0},
            {"op": "extrude_cut", "label": "pin_bore", "plane": "TOP", "profile": {"type": "circle", "center": [0.0, 0.0], "diameter_mm": 4.2}, "depth_mm": 6.0},
            {"op": "extrude", "label": "obs_post", "plane": "TOP", "offset_mm": 6.0, "profile": {"type": "rect", "center": [0.0, 14.0], "w": 6.0, "h": 6.0}, "depth_mm": 8.0},
        ],
        idempotency_key="p23_seq_base",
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
        idempotency_key="p23_seq_arm",
    )
    r_pl = app.assemble_svc.execute_assemble(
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
        ],
        idempotency_key="p23_seq_place",
    )
    assert r_pl["ok"] is True

    swept_stl = work_dir / "p23_arm_swept.stl"
    r_seq = app.assemble_svc.execute_assemble(
        target=asm_p,
        create=False,
        transform_sequence={
            "stages": [
                {"name": "stage_approach", "joints": [{"instance_name": "arm", "start": 0.0, "end": 45.0, "step": 15.0}]},
                {"name": "stage_fold", "joints": [{"instance_name": "arm", "start": 45.0, "end": 120.0, "step": 15.0}]},
            ],
            "restore_initial": True,
            "swept_envelope_stl": {"output_path": str(swept_stl), "target_components": ["ARM"]},
        },
    )
    assert r_seq["ok"] is True
    ts_sum = r_seq["transform_sequence"]
    assert ts_sum["verdict"] == "FAIL" and ts_sum["collisions"] >= 1
    assert ts_sum["restored"] is True
    assert swept_stl.is_file() and swept_stl.stat().st_size > 200
    seq_rep = json.loads((work_dir / r_seq["report_path"]).read_text(encoding="utf-8"))
    pockets = seq_rep["details"][0]["clearance_pocket_suggestions"]
    assert len(pockets) >= 1 and pockets[0]["macro"]["op"] == "macro:clearance_pocket"

    # 4B: Real live macro:gear & macro:dovetail_slider
    mech_p = str(work_dir / "p23_gear_slider.prt")
    created.append(mech_p)
    r_gear = app.model_tx_svc.execute_model_tx(
        target=mech_p,
        create=True,
        part_profile="raw",
        ops=[
            {"op": "set_accuracy", "label": "acc", "accuracy_mm": 0.001},
            {"op": "macro:gear", "label": "spur_14", "module_mm": 0.8, "teeth": 14, "face_width_mm": 4.0, "bore_dia_mm": 3.0, "d_flat_mm": 2.5},
        ],
        idempotency_key="p23_gear",
    )
    assert r_gear["ok"] is True and r_gear["summary"]["solid"] is True and float(r_gear["summary"]["volume_mm3"]) > 200.0

    dt_p = str(work_dir / "p23_dovetail.prt")
    created.append(dt_p)
    r_dt = app.model_tx_svc.execute_model_tx(
        target=dt_p,
        create=True,
        part_profile="raw",
        ops=[
            {"op": "set_accuracy", "label": "acc", "accuracy_mm": 0.001},
            {"op": "macro:dovetail_slider", "label": "dt_rail", "side": "male", "length_mm": 16.0, "width_mm": 5.0, "depth_mm": 2.5},
        ],
        idempotency_key="p23_dt",
    )
    assert r_dt["ok"] is True and r_dt["summary"]["solid"] is True

    # 4C: <150ms optimize_pull_dir on drafted shell + quantitative visual compare
    opt_p = str(work_dir / "p23_pull_opt.prt")
    created.append(opt_p)
    app.model_tx_svc.execute_model_tx(
        target=opt_p,
        create=True,
        part_profile="raw",
        ops=[
            {"op": "set_accuracy", "label": "acc", "accuracy_mm": 0.001},
            {"op": "extrude", "label": "shell_blk", "plane": "TOP", "profile": {"type": "rect", "center": [0.0, 0.0], "w": 30.0, "h": 22.0}, "depth_mm": 10.0, "draft_angle": -2.5},
            {"op": "shell", "label": "hollow", "thickness_mm": 1.6, "open_faces": [{"select": "face", "where": {"feature": "@shell_blk", "role": "bottom"}, "cardinality": "one"}]},
        ],
        idempotency_key="p23_pull_opt",
    )
    opt_raw = app.engine.dfm_optimize_pull(ModelRef.parse(opt_p), work_dir=str(work_dir))
    assert opt_raw.elapsed_ms < 150, f"v2_dfm_optimize_pull exceeded 150ms redline: {opt_raw.elapsed_ms}ms"
    assert abs(opt_raw.recommended_pull_dir[2]) > 0.9, f"Expected +/-Z pull dir for Z-drafted shell, got {opt_raw.recommended_pull_dir}"

    dfm_opt_out = app.dfm_svc.audit(target=opt_p, optimize_pull_dir=True, material="ABS", nominal_wall_mm=1.6)
    assert dfm_opt_out.payload["ok"] is True and "pull_opt" in dfm_opt_out.payload

    # 4D: Quantitative compare against a slightly shifted synthetic reference photo
    ren_base = app.render_svc.render(target=opt_p, mode="single", inline_image=True, output_dir=str(work_dir / "p23_cmp_base"))
    assert ren_base.image_path is not None
    ref_img_p = work_dir / "p23_ref_photo.png"
    with Image.open(ren_base.image_path) as base_im:
        shifted = ImageChops.offset(base_im.convert("RGB"), 4, 3)
        shifted.save(ref_img_p)
    ren_cmp = app.render_svc.render(
        target=opt_p,
        mode="compare",
        reference_image=str(ref_img_p),
        inline_image=True,
        output_dir=str(work_dir / "p23_cmp_out"),
    )
    assert ren_cmp.payload["ok"] is True
    assert ren_cmp.image_bytes is not None and 0 < len(ren_cmp.image_bytes) <= 150 * 1024
    vdiff = ren_cmp.payload["visual_diff"]
    assert float(vdiff["iou"]) >= 0.75

    metrics["p23_04_seq_gear_opt_vdiff"] = {
        "transform_seq_verdict": ts_sum["verdict"],
        "transform_seq_collisions": ts_sum["collisions"],
        "swept_stl_bytes": swept_stl.stat().st_size,
        "gear_vol_mm3": round(float(r_gear["summary"]["volume_mm3"]), 2),
        "pull_opt_ms": opt_raw.elapsed_ms,
        "recommended_pull_dir": list(opt_raw.recommended_pull_dir),
        "visual_diff_iou": vdiff["iou"],
        "visual_diff_chamfer_pct": vdiff["chamfer_norm_pct"],
    }


def test_p23_05_qtank_standard_8_in_1_factory_package_with_live_2d_drawings(
    live_p23_env: tuple[AppContainer, Path, list[str], dict[str, Any]],
) -> None:
    """Live Creo 12.4: Q-Tank factory-standard 8-in-1 delivery with real .drw/.pdf/.dxf drawings,
    exploded view, 3D print compensation, mold brief, and 5-gate QA hard signoff."""
    app, work_dir, created, metrics = live_p23_env

    p_top = str(work_dir / "p23_fac_top.prt")
    p_bot = str(work_dir / "p23_fac_bot.prt")
    asm_main = str(work_dir / "p23_fac_tank.asm")
    created.extend([p_top, p_bot, asm_main])

    for tag, pp in [("top", p_top), ("bot", p_bot)]:
        r = app.model_tx_svc.execute_model_tx(
            target=pp,
            create=True,
            part_profile="raw",
            ops=[
                {"op": "set_accuracy", "label": "acc", "accuracy_mm": 0.001},
                {"op": "extrude", "label": f"shell_{tag}", "plane": "TOP", "profile": {"type": "rect", "center": [0.0, 0.0], "w": 32.0, "h": 24.0}, "depth_mm": 9.0, "draft_angle": -2.5},
                {"op": "shell", "label": f"hollow_{tag}", "thickness_mm": 1.6, "open_faces": [{"select": "face", "where": {"feature": f"@shell_{tag}", "role": "bottom"}, "cardinality": "one"}]},
            ],
            idempotency_key=f"p23_fac_{tag}",
        )
        assert r["ok"] is True

    r_asm = app.assemble_svc.execute_assemble(
        target=asm_main,
        create=True,
        actions=[
            {"action": "place", "component": p_top, "instance_name": "shell_top", "constraints": [{"type": "default"}]},
            {
                "action": "place",
                "component": p_bot,
                "instance_name": "shell_bot",
                "constraints": [
                    {"type": "mate", "asm_comp": "shell_top", "asm_ref": {"select": "face", "where": {"feature": "SHELL_TOP", "role": "bottom"}, "cardinality": "one"}, "comp_ref": {"select": "face", "where": {"feature": "SHELL_BOT", "role": "bottom"}, "cardinality": "one"}},
                    {"type": "align", "asm_comp": "shell_top", "asm_ref": "FRONT", "comp_ref": "FRONT"},
                    {"type": "align", "asm_comp": "shell_top", "asm_ref": "RIGHT", "comp_ref": "RIGHT"},
                ],
            },
        ],
        idempotency_key="p23_fac_asm",
    )
    assert r_asm["ok"] is True

    app.store.save_skeleton(_make_verified_skeleton({"p23_fac_top": p_top, "p23_fac_bot": p_bot}))

    pkg_dir = work_dir / "p23_factory_8in1"
    t0 = time.perf_counter()
    res = app.export_svc.export(
        target=asm_main,
        output_dir=str(pkg_dir),
        mode="factory_package",
        roundtrip_verify=True,
        bom_metadata={
            "product_name": "P23_QTank_Factory_Standard",
            "include_drawings": True,
            "max_critical_drawings": 1,
            "part_pull_dirs": {"p23_fac_top": [0.0, 0.0, 1.0], "p23_fac_bot": [0.0, 0.0, 1.0]},
            "transform_stages": [{"stage": "turret_open", "note": "Unfold upper turret 90 deg"}],
        },
    )
    pkg_s = time.perf_counter() - t0
    assert res["ok"] is True
    assert res["package_format"] == "8_in_1"
    assert res["qa_certified"] is True
    assert res["roundtrip_verified"] is True
    assert res["native_audit_passed"] is True
    assert res["drawings_generated"] >= 3
    assert res["has_exploded_view"] is True

    # Verify real non-empty 2D drawing files (.drw, .pdf, .dxf) + exploded image + QA certificate
    d06 = pkg_dir / "06_2D_Critical_Drawings"
    drw_files = [p for p in d06.glob("*.drw*") if p.stat().st_size > 0]
    pdf_files = [p for p in d06.glob("*.pdf") if p.stat().st_size > 100]
    dxf_files = [p for p in d06.glob("*.dxf") if p.stat().st_size > 100]
    assert drw_files, f"No non-empty .drw generated in {d06}: {list(d06.iterdir())}"
    assert pdf_files, f"No non-empty .pdf generated in {d06}: {list(d06.iterdir())}"
    assert dxf_files, f"No non-empty .dxf generated in {d06}: {list(d06.iterdir())}"

    d07 = pkg_dir / "07_Exploded_Assembly_Views"
    assert (d07 / "exploded_assembly_notes.html").is_file()
    assert any(p.stat().st_size > 500 for p in d07.glob("*.jpg"))

    qa_cert = json.loads((pkg_dir / "08_QA_Signoff_Certificate" / "qa_signoff_certificate.json").read_text(encoding="utf-8"))
    assert qa_cert["certified"] is True

    metrics["p23_05_factory_8in1"] = {
        "elapsed_s": round(pkg_s, 2),
        "drawings_generated": res["drawings_generated"],
        "drw_bytes": drw_files[0].stat().st_size,
        "pdf_bytes": pdf_files[0].stat().st_size,
        "dxf_bytes": dxf_files[0].stat().st_size,
        "qa_certified": qa_cert["certified"],
        "est_tooling_cny": res.get("est_tooling_cny"),
    }
