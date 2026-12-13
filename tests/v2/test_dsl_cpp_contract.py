"""Anti-fake-green static contract tests: DSL <-> C++ native dispatch & real plastic macro geometry."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from creo_v2.compiler import compile_model_plan
from creo_v2.compiler.dsl_parser import KNOWN_OPS, OP_ALIASES
from creo_v2.domain.reverse import MatingPairSpec, SkeletonDocument
from creo_v2.domain.tolerances import FitCategory

REPO_ROOT = Path(__file__).resolve().parents[2]
V2_EXEC_CPP = REPO_ROOT / "native" / "v2_exec.cpp"
GENERIC_DISPATCH_CPP = REPO_ROOT / "native" / "generic_dispatch.cpp"
V2_ASSEMBLE_CPP = REPO_ROOT / "native" / "v2_assemble.cpp"
V2_RENDER_CPP = REPO_ROOT / "native" / "v2_render.cpp"
MODEL_TX_PY = REPO_ROOT / "src" / "creo_v2" / "application" / "model_tx_service.py"
EXPORT_SVC_PY = REPO_ROOT / "src" / "creo_v2" / "application" / "export_service.py"

_KIND_EQ_RE = re.compile(r'\bkind\s*==\s*"([a-zA-Z0-9_]+)"')
_TX_OP_EQ_RE = re.compile(r'\.get\("op"\)\s*==\s*"([a-zA-Z0-9_]+)"')


def _extract_cpp_supported_ops() -> set[str]:
    """Statically parse every op kind handled by v2_exec.cpp, generic_dispatch.cpp, and tx routing."""
    ops: set[str] = set()
    for path in (V2_EXEC_CPP, GENERIC_DISPATCH_CPP):
        text = path.read_text(encoding="utf-8", errors="replace")
        ops.update(_KIND_EQ_RE.findall(text))
    tx_text = MODEL_TX_PY.read_text(encoding="utf-8", errors="replace")
    ops.update(_TX_OP_EQ_RE.findall(tx_text))
    return ops


def _is_axis_aligned_rect(points: list[Any]) -> bool:
    """Return True if polygon vertices form a plain axis-aligned rectangle (only 2 distinct X and 2 Y)."""
    if len(points) < 4:
        return False
    xs = {round(float(pt[0]), 3) for pt in points}
    ys = {round(float(pt[1]), 3) for pt in points}
    return len(xs) <= 2 and len(ys) <= 2


def test_every_dsl_known_op_has_real_cpp_implementation() -> None:
    """Every non-macro op in dsl_parser.KNOWN_OPS MUST have a real C++ or tx handler (no fake-green)."""
    cpp_ops = _extract_cpp_supported_ops()
    non_macro_ops = {
        OP_ALIASES.get(op, op) for op in KNOWN_OPS if not op.startswith("macro:")
    }
    missing = sorted(non_macro_ops - cpp_ops)
    assert not missing, (
        f"DSL whitelist ops missing real C++ / tx dispatch implementation ({len(missing)}): {missing}"
    )


def test_critical_source_hardening_guards() -> None:
    """Static guards ensuring audited S0 truncation/dead-param/silent-drop bugs stay permanently fixed."""
    asm_src = V2_ASSEMBLE_CPP.read_text(encoding="utf-8", errors="replace")
    assert "computed < 60" not in asm_src, "v2_assemble.cpp still has hardcoded 60-pair clearance cap!"

    exp_src = EXPORT_SVC_PY.read_text(encoding="utf-8", errors="replace")
    assert "unique_parts[:16]" not in exp_src, "export_service.py still truncates DFM audit to unique_parts[:16]!"

    render_src = V2_RENDER_CPP.read_text(encoding="utf-8", errors="replace")
    assert not re.search(
        r"ProXSectionPlanarCreate\([^;]*PRO_XSEC_MODEL_EXCLUDE\s*,\s*nullptr\s*,",
        render_src,
        re.DOTALL,
    ), "v2_render.cpp still hardcodes nullptr for ProXSectionPlanarCreate exclude_parts!"


def _has_real_draft(ops: list[Any], *, min_deg: float = 0.4) -> bool:
    """True if lowered ops contain either a real `draft` op or an extrude with real `draft_angle`/`draft_deg`."""
    for op in ops:
        if op.op == "draft" and float(op.params.get("angle_deg", op.params.get("angle", 0.0))) >= min_deg:
            return True
        if op.op in ("extrude", "extrude_cut"):
            ang = float(op.params.get("draft_angle", op.params.get("draft_deg", 0.0)) or 0.0)
            if abs(ang) >= min_deg:
                return True
    return False


def test_macro_boss_real_draft_details_crater_relief_and_to_surface() -> None:
    """macro:boss must emit real draft, default root fillet + chamfer, real crater relief geometry, and gussets."""
    cpp_ops = _extract_cpp_supported_ops()

    plan_std = compile_model_plan(
        [
            {
                "op": "macro:boss",
                "label": "boss_fl",
                "screw_size": "M2.0",
                "wall_t_mm": 1.4,
                "point": [8.0, 10.0, 1.4],
                "height_mm": 6.5,
                "recess_below_parting_mm": 0.2,
                "gussets": 4,
                "depth_type": "to_surface",
                "to_surface_ref": {"select": "face", "where": {"role": "inner"}},
                "pull_dir": [0.0, 1.0, 0.0],
            }
        ],
        part_profile="raw",
    )
    op_kinds = [op.op for op in plan_std.ops]
    assert set(op_kinds) <= cpp_ops, f"macro:boss emitted unsupported ops: {set(op_kinds) - cpp_ops}"
    assert _has_real_draft(plan_std.ops, min_deg=0.4), "macro:boss must emit real draft op or draft_angle!"
    assert "round" in op_kinds, "macro:boss must enable root fillet by default (add_details=True)"
    assert "chamfer" in op_kinds, "macro:boss must enable lead-in chamfer by default (add_details=True)"

    # Verify custom pull_dir is respected on draft/extrude ops (not hardcoded [0,0,1])
    pull_carriers = [op for op in plan_std.ops if "pull_dir" in op.params]
    if pull_carriers:
        assert any(
            list(op.params.get("pull_dir", [])) == [0.0, 1.0, 0.0] for op in pull_carriers
        ), f"macro:boss ignored custom pull_dir: {[op.params for op in pull_carriers]}"

    # Verify depth_type propagates to primary extrusion
    cyl_op = next(op for op in plan_std.ops if op.op == "extrude" and "cyl" in (op.label or ""))
    assert cyl_op.params.get("depth_type") == "to_surface"

    # crater_relief=True MUST create real relief cut geometry, not merely bypass validation!
    plan_no_crater = compile_model_plan(
        [
            {
                "op": "macro:boss",
                "label": "b_plain",
                "wall_t_mm": 1.4,
                "inner_dia_mm": 1.6,
                "outer_dia_mm": 3.4,
                "height_mm": 5.5,
                "crater_relief": False,
            }
        ],
        part_profile="raw",
    )
    plan_crater = compile_model_plan(
        [
            {
                "op": "macro:boss",
                "label": "b_crater",
                "wall_t_mm": 1.4,
                "inner_dia_mm": 1.6,
                "outer_dia_mm": 4.2,
                "height_mm": 5.5,
                "crater_relief": True,
            }
        ],
        part_profile="raw",
    )
    crater_cuts = [
        op for op in plan_crater.ops if op.op == "extrude_cut" and "crater" in (op.label or "").lower()
    ]
    plain_cuts = [op for op in plan_no_crater.ops if op.op == "extrude_cut"]
    all_crater_cuts = [op for op in plan_crater.ops if op.op == "extrude_cut"]
    assert crater_cuts or len(all_crater_cuts) > len(plain_cuts), (
        "macro:boss with crater_relief=True must generate real crater relief cut geometry!"
    )


def test_macro_rib_network_real_draft_fillet_and_custom_segments() -> None:
    """macro:rib_network must actually lower draft_deg to draft op(s) + root fillet, never drop draft_deg."""
    cpp_ops = _extract_cpp_supported_ops()
    plan = compile_model_plan(
        [
            {
                "op": "macro:rib_network",
                "label": "inner_ribs",
                "wall_t_mm": 1.4,
                "rib_t_mm": 0.80,
                "height_mm": 3.5,
                "draft_deg": 0.8,
                "ribs": [
                    {"start": [-6.0, 0.0], "end": [6.0, 0.0]},
                    {"start": [0.0, -5.0], "end": [0.0, 5.0]},
                ],
                "pull_dir": [0.0, 0.0, 1.0],
            }
        ],
        part_profile="raw",
    )
    op_kinds = [op.op for op in plan.ops]
    assert set(op_kinds) <= cpp_ops
    assert _has_real_draft(plan.ops, min_deg=0.75), (
        "macro:rib_network validated draft_deg=0.8 but emitted ZERO draft ops or draft_angle!"
    )
    assert "round" in op_kinds, "macro:rib_network should emit root fillet round op(s)"


def test_macro_lip_groove_full_perimeter_beauty_groove_and_custom_contour() -> None:
    """macro:lip_groove must cut full-perimeter beauty groove (all 4 sides) and accept contour_points."""
    cpp_ops = _extract_cpp_supported_ops()
    rect_plan = compile_model_plan(
        [
            {
                "op": "macro:lip_groove",
                "label": "shell_lip",
                "side": "both",
                "outer_w_mm": 26.8,
                "outer_h_mm": 31.1,
                "wall_t_mm": 1.4,
                "clearance_mm": 0.08,
                "axial_gap_mm": 0.20,
                "beauty_groove_mm": 0.25,
            }
        ],
        part_profile="raw",
    )
    assert {op.op for op in rect_plan.ops} <= cpp_ops
    beauty_ops = [op for op in rect_plan.ops if "beauty" in (op.label or "").lower()]
    assert beauty_ops, "macro:lip_groove must emit beauty groove cut op(s)"
    # Full perimeter requires either >=4 edge strips OR a closed ring/polygon/outer+inner cut (not 1 single rect!)
    single_rect_only = (
        len(beauty_ops) == 1
        and isinstance(beauty_ops[0].params.get("profile"), dict)
        and beauty_ops[0].params["profile"].get("type") == "rect"
    )
    assert not single_rect_only, (
        "macro:lip_groove beauty_notch still cuts only a single rectangle strip instead of full perimeter!"
    )

    # Custom non-rectangular closed contour_points support
    contour = [[-12.0, -10.0], [10.0, -10.0], [14.0, 0.0], [10.0, 12.0], [-12.0, 12.0], [-15.0, 2.0]]
    custom_plan = compile_model_plan(
        [
            {
                "op": "macro:lip_groove",
                "label": "poly_lip",
                "side": "lip",
                "wall_t_mm": 1.4,
                "contour_points": contour,
                "beauty_groove_mm": 0.25,
            }
        ],
        part_profile="raw",
    )
    assert {op.op for op in custom_plan.ops} <= cpp_ops
    assert any(
        isinstance(op.params.get("profile"), dict)
        and op.params["profile"].get("type") in ("polygon", "polyline")
        for op in custom_plan.ops
    ), "macro:lip_groove with contour_points must lower polygon/polyline profile geometry"


def test_macro_snap_fit_real_taper_lead_angle_and_default_shutoff_draft() -> None:
    """macro:snap_fit must default add_shutoff_draft=True, taper beam, and build angled lead-in hook."""
    cpp_ops = _extract_cpp_supported_ops()
    plan_25 = compile_model_plan(
        [
            {
                "op": "macro:snap_fit",
                "label": "snap_a",
                "molding_strategy": "pass_through_hole",
                "wall_t_mm": 1.4,
                "beam_t_mm": 1.0,
                "beam_len_mm": 8.0,
                "engagement_mm": 0.6,
                "lead_angle_deg": 25.0,
                "shutoff_draft_deg": 4.5,
                "tapered": True,
                "pull_dir": [1.0, 0.0, 0.0],
            }
        ],
        part_profile="raw",
    )
    plan_35 = compile_model_plan(
        [
            {
                "op": "macro:snap_fit",
                "label": "snap_b",
                "molding_strategy": "pass_through_hole",
                "wall_t_mm": 1.4,
                "beam_t_mm": 1.0,
                "beam_len_mm": 8.0,
                "engagement_mm": 0.6,
                "lead_angle_deg": 35.0,
                "shutoff_draft_deg": 4.5,
                "tapered": True,
                "pull_dir": [1.0, 0.0, 0.0],
            }
        ],
        part_profile="raw",
    )
    assert {op.op for op in plan_25.ops} <= cpp_ops

    # 1) Default pass_through_hole MUST emit shutoff_* hole AND shutoff_* draft (>=3 deg) with custom pull_dir
    shutoff_holes = [op for op in plan_25.ops if (op.label or "").startswith("shutoff_") and op.op == "extrude_cut"]
    shutoff_drafts = [op for op in plan_25.ops if (op.label or "").startswith("shutoff_") and op.op == "draft"]
    assert shutoff_holes, "macro:snap_fit pass_through_hole must emit shutoff_* cut op"
    assert shutoff_drafts, "macro:snap_fit pass_through_hole must enable shutoff draft by default!"
    assert float(shutoff_drafts[0].params.get("angle_deg", 0.0)) >= 3.0
    assert list(shutoff_drafts[0].params.get("pull_dir", [])) == [1.0, 0.0, 0.0]

    # 2 & 3) Beam + Hook must use tapered non-rect profile with real angled lead-in ramp varying with lead_angle_deg
    def _poly_ops(ops: list[Any]) -> list[Any]:
        return [
            op
            for op in ops
            if op.op == "extrude"
            and isinstance(op.params.get("profile"), dict)
            and op.params["profile"].get("type") in ("polygon", "polyline")
        ]

    poly_25 = _poly_ops(plan_25.ops)
    poly_35 = _poly_ops(plan_35.ops)
    assert poly_25, "tapered snap_fit must emit polygon/polyline profile(s), not plain rect!"
    assert any(not _is_axis_aligned_rect(op.params["profile"].get("points", [])) for op in poly_25), (
        "snap_fit tapered beam/hook is still a plain axis-aligned rectangle!"
    )
    pts_25 = [op.params["profile"].get("points") for op in poly_25]
    pts_35 = [op.params["profile"].get("points") for op in poly_35]
    assert pts_25 != pts_35, "lead_angle_deg (25 vs 35) did not affect snap_fit hook geometry!"


def test_macro_pin_hole_pair_respects_axis_and_emits_draft_chamfer() -> None:
    """macro:pin_hole_pair / mating_half must honor MatingPairSpec.axis and emit draft + lead chamfer."""
    cpp_ops = _extract_cpp_supported_ops()
    skel = SkeletonDocument(
        mating_pairs={
            "pin_x": MatingPairSpec(
                pair_id="pin_x",
                fit_category=FitCategory.PRESS_FIT_PIN,
                male_part="shell_l",
                female_part="shell_r",
                nominal_diameter_mm=2.0,
                center_xyz_mm=(5.0, 10.0, 15.0),
                axis=(1.0, 0.0, 0.0),
                verified=True,
            )
        }
    )
    male_plan = compile_model_plan(
        [{"op": "macro:mating_half", "label": "pin_x_m", "pair_id": "pin_x", "side": "male"}],
        part_profile="raw",
        skeleton=skel,
    )
    female_plan = compile_model_plan(
        [{"op": "macro:mating_half", "label": "pin_x_f", "pair_id": "pin_x", "side": "female"}],
        part_profile="raw",
        skeleton=skel,
    )
    assert {op.op for op in male_plan.ops} <= cpp_ops
    assert {op.op for op in female_plan.ops} <= cpp_ops

    # X-axis mating pair must project onto YZ plane (not hardcoded XY!)
    male_ext = next(op for op in male_plan.ops if op.op == "extrude")
    assert str(male_ext.params.get("plane", "")).upper() in ("YZ", "RIGHT"), (
        f"mating_half ignored X-axis and used plane={male_ext.params.get('plane')}"
    )
    assert _has_real_draft(male_plan.ops, min_deg=0.4), "pin_hole_pair male must emit draft op or draft_angle"
    assert any(op.op == "chamfer" for op in female_plan.ops), "pin_hole_pair female must emit lead chamfer"

    # Smooth locating_pin (no crush ribs) must also emit male tip chamfer
    loc_plan = compile_model_plan(
        [{"op": "macro:pin_hole_pair", "label": "loc_x", "fit": "locating_pin", "side": "male", "axis": [1.0, 0.0, 0.0]}],
        part_profile="raw",
    )
    assert _has_real_draft(loc_plan.ops, min_deg=0.4)
    assert any(op.op == "chamfer" for op in loc_plan.ops), "locating_pin male must emit lead chamfer"


def test_macro_hinge_joint_real_ball_socket_revolve_and_trig_hard_stop() -> None:
    """macro:hinge_joint ball_socket must use revolve (never cylinder fallback) and trig-calculated hard stops."""
    cpp_ops = _extract_cpp_supported_ops()

    ball_plan = compile_model_plan(
        [
            {
                "op": "macro:hinge_joint",
                "label": "shoulder_ball",
                "joint_type": "ball_socket",
                "shaft_dia_mm": 5.0,
                "radial_gap_mm": 0.10,
                "axial_gap_mm": 0.12,
            }
        ],
        part_profile="raw",
    )
    ball_kinds = [op.op for op in ball_plan.ops]
    assert set(ball_kinds) <= cpp_ops
    assert "revolve" in ball_kinds or "revolve_cut" in ball_kinds, (
        f"ball_socket degraded to plain extrude instead of revolve spherical geometry: {ball_kinds}"
    )

    # Hard stop geometry must vary geometrically with hard_stop_deg angle range!
    stop_90 = compile_model_plan(
        [
            {
                "op": "macro:hinge_joint",
                "label": "h90",
                "joint_type": "pin_knuckle",
                "shaft_dia_mm": 3.0,
                "hard_stop_deg": [0, 90],
            }
        ],
        part_profile="raw",
    )
    stop_150 = compile_model_plan(
        [
            {
                "op": "macro:hinge_joint",
                "label": "h150",
                "joint_type": "pin_knuckle",
                "shaft_dia_mm": 3.0,
                "hard_stop_deg": [0, 150],
            }
        ],
        part_profile="raw",
    )
    s90_ops = [op.params for op in stop_90.ops if "stop" in (op.label or "").lower()]
    s150_ops = [op.params for op in stop_150.ops if "stop" in (op.label or "").lower()]
    assert s90_ops and s150_ops, "hinge_joint must emit hard stop feature(s)"
    assert s90_ops != s150_ops, "hard_stop_deg angles are ignored (identical stop geometry for 90 vs 150 deg)!"
