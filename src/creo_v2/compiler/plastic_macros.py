"""Industrial plastic injection-molding macro lowering (Phase 2: boss, lip_groove, rib_network, pin_hole_pair/mating_half).

Pure offline compiler module (zero I/O): validates molding design rules and lowers high-level
macros into deterministic namespaced native ops executable by Creo 12.4 v2_exec_plan.
"""

from __future__ import annotations

import math
from typing import Any

from creo_v2.compiler.dsl_parser import CompiledOp
from creo_v2.domain.dfm_rules import (
    BOSS_WALL_RATIO_MAX,
    MAX_RIB_HEIGHT_RATIO,
    MOVING_JOINT_MIN_CLEARANCE_MM,
    RIB_THICKNESS_RATIO_MAX,
    RIB_THICKNESS_RATIO_MIN,
    RIB_TOP_MIN_MM,
    SHUTOFF_MIN_DRAFT_DEG,
    SNAP_FIT_MAX_STRAIN_ABS,
)
from creo_v2.domain.errors import CreoV2Error, ErrorCode
from creo_v2.domain.reverse import SkeletonDocument
from creo_v2.domain.tolerances import (
    M_SCREW_BOSS_TABLE,
    PLASTIC_TOLERANCE_TABLE,
    FitCategory,
)

LOWERABLE_MACROS: frozenset[str] = frozenset(
    {
        "macro:boss", "macro:lip_groove", "macro:rib_network",
        "macro:pin_hole_pair", "macro:mating_half",
        "macro:snap_fit", "macro:hinge_joint",
    }
)


def _f(params: dict[str, Any], key: str, default: float) -> float:
    val = params.get(key, default)
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"Macro param '{key}' must be numeric.", stage="macro_lowering", guide_topic="toy_macros")
    return float(val)


def _xy_z(params: dict[str, Any]) -> tuple[float, float, float]:
    pt = params.get("point") or params.get("center") or [0.0, 0.0, 0.0]
    if not isinstance(pt, (list, tuple)) or len(pt) not in (2, 3):
        raise CreoV2Error(ErrorCode.VALIDATION_ERROR, "Macro 'point'/'center' must be [x,y] or [x,y,z].", stage="macro_lowering", guide_topic="toy_macros")
    x, y = float(pt[0]), float(pt[1])
    z = float(pt[2]) if len(pt) == 3 else _f(params, "offset_mm", 0.0)
    return x, y, z


def _circle_edge_selector(feat_label: str, cx: float, cy: float, z: float, radius: float) -> dict[str, Any]:
    pad = max(0.4, radius * 0.25)
    return {
        "select": "edge",
        "where": {
            "feature": f"@{feat_label}",
            "curve_type": "circle",
            "radius_mm": round(radius, 3),
            "bbox": {
                "min": [round(cx - radius - pad, 3), round(cy - radius - pad, 3), round(z - 0.5, 3)],
                "max": [round(cx + radius + pad, 3), round(cy + radius + pad, 3), round(z + 0.5, 3)],
            },
        },
        "cardinality": "one",
    }


def _rect_poly_from_segment(x1: float, y1: float, x2: float, y2: float, thickness: float) -> list[list[float]]:
    dx, dy = x2 - x1, y2 - y1
    length = math.hypot(dx, dy)
    if length < 1e-4:
        raise CreoV2Error(ErrorCode.VALIDATION_ERROR, "Rib segment length must be > 0.", stage="macro_lowering", guide_topic="toy_macros")
    nx, ny = (-dy / length) * (thickness * 0.5), (dx / length) * (thickness * 0.5)
    return [
        [round(x1 + nx, 4), round(y1 + ny, 4)],
        [round(x2 + nx, 4), round(y2 + ny, 4)],
        [round(x2 - nx, 4), round(y2 - ny, 4)],
        [round(x1 - nx, 4), round(y1 - ny, 4)],
    ]


def _crush_rib_pin_polygon(
    cx: float, cy: float, base_r: float, rib_r: float, rib_count: int, *, segs_per_lobe: int = 6
) -> list[list[float]]:
    """Build a closed 2D polygon for a pin/hole perimeter with 3-4 evenly spaced crush ribs."""
    pts: list[list[float]] = []
    total = max(12, rib_count * segs_per_lobe)
    rib_half_angle = math.radians(min(12.0, 90.0 / max(rib_count, 3)))
    for i in range(total):
        theta = (2.0 * math.pi * i) / total
        on_rib = False
        for k in range(rib_count):
            center_ang = (2.0 * math.pi * k) / rib_count
            diff = abs((theta - center_ang + math.pi) % (2.0 * math.pi) - math.pi)
            if diff <= rib_half_angle:
                on_rib = True
                break
        r = rib_r if on_rib else base_r
        pts.append([round(cx + r * math.cos(theta), 4), round(cy + r * math.sin(theta), 4)])
    return pts


def _lower_boss(op: CompiledOp, warnings: list[str]) -> list[CompiledOp]:
    """Lower macro:boss (M1.6-M3.0 table, <=0.6-0.7T sink guard, recess, R0.3 root fillet, chamfer, gussets)."""
    p = op.params
    lbl = op.label or f"boss_{op.index + 1}"
    wall_t = _f(p, "wall_t_mm", 1.4)
    screw = p.get("screw_size")
    if isinstance(screw, str) and screw:
        std = M_SCREW_BOSS_TABLE.get(screw.upper())
        if std is None:
            raise CreoV2Error(
                ErrorCode.VALIDATION_ERROR,
                f"Unsupported screw_size '{screw}'. Supported: {', '.join(sorted(M_SCREW_BOSS_TABLE))}.",
                stage="macro_lowering", op_index=op.index, op_label=lbl, guide_topic="tolerance_table",
            )
        inner_dia = _f(p, "inner_dia_mm", std.pilot_hole_dia_mm)
        default_od = min(std.outer_dia_mm, round(inner_dia + 2.0 * min(0.65, BOSS_WALL_RATIO_MAX) * wall_t, 3))
        default_od = max(default_od, round(inner_dia + 1.2, 3))
        outer_dia = _f(p, "outer_dia_mm", default_od)
        height_mm = _f(p, "height_mm", std.min_engagement_mm + 1.0)
    else:
        inner_dia = _f(p, "inner_dia_mm", 1.6)
        outer_dia = _f(p, "outer_dia_mm", round(inner_dia + 2.0 * 0.6 * wall_t, 3))
        height_mm = _f(p, "height_mm", 6.0)

    if outer_dia <= inner_dia + 0.4:
        raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"Boss outer_dia_mm ({outer_dia}) must exceed inner_dia_mm ({inner_dia}) by >=0.4mm.", stage="macro_lowering", op_index=op.index, op_label=lbl, guide_topic="toy_macros")

    boss_wall = (outer_dia - inner_dia) * 0.5
    max_wall = BOSS_WALL_RATIO_MAX * wall_t
    crater_relief = bool(p.get("crater_relief", False))
    if boss_wall > max_wall + 1e-6 and not crater_relief:
        raise CreoV2Error(
            ErrorCode.VALIDATION_ERROR,
            f"BOSS 单侧壁厚 {boss_wall:.2f}mm 超过防缩水红线 0.7T={max_wall:.2f}mm (T={wall_t}mm)。",
            stage="macro_lowering", op_index=op.index, op_label=lbl, guide_topic="toy_macros",
            fix_hint=f"收紧 outer_dia_mm <= {inner_dia + 2*max_wall:.2f}mm，或开启 crater_relief=true 火山口减胶。",
        )
    if boss_wall > 0.6 * wall_t + 1e-6:
        warnings.append(f"{lbl}: BOSS 壁厚 {boss_wall:.2f}mm 处于 0.6T~0.7T 区间，建议配合离壁桥接或火山口减胶防外观缩水。")

    recess = _f(p, "recess_below_parting_mm", 0.2)
    eff_h = round(height_mm - recess, 3)
    if eff_h <= 0.8:
        raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"Effective boss height ({eff_h}mm) must be > 0.8mm.", stage="macro_lowering", op_index=op.index, op_label=lbl)

    cx, cy, z_base = _xy_z(p)
    plane = str(p.get("plane", "XY"))
    direction = str(p.get("direction", "positive"))
    sign = -1.0 if direction == "negative" else 1.0
    z_top = round(z_base + sign * eff_h, 3)
    hole_depth = _f(p, "hole_depth_mm", round(max(1.0, eff_h - 0.5), 3))
    root_fillet = _f(p, "root_fillet_mm", 0.3)
    chamfer_mm = _f(p, "chamfer_mm", 0.3)
    gusset_count = int(p.get("gussets", 0))
    add_details = bool(p.get("add_details", False))

    out: list[CompiledOp] = [
        CompiledOp(
            index=op.index, op="extrude", label=f"{lbl}_cyl",
            params={"plane": plane, "offset_mm": z_base, "direction": direction, "depth_mm": eff_h,
                    "profile": {"type": "circle", "center": [cx, cy], "diameter_mm": round(outer_dia, 3)}},
        )
    ]

    if gusset_count > 0:
        gusset_count = max(3, min(4, gusset_count))
        gusset_t = round(max(0.5, 0.5 * wall_t), 3)
        gusset_h = round(eff_h * 0.65, 3)
        gusset_len = round(outer_dia * 0.5 + wall_t * 1.2, 3)
        for k in range(gusset_count):
            ang = (2.0 * math.pi * k) / gusset_count
            x1, y1 = cx + (outer_dia * 0.35) * math.cos(ang), cy + (outer_dia * 0.35) * math.sin(ang)
            x2, y2 = cx + gusset_len * math.cos(ang), cy + gusset_len * math.sin(ang)
            out.append(
                CompiledOp(
                    index=op.index, op="extrude", label=f"{lbl}_gusset_{k + 1}",
                    params={"plane": plane, "offset_mm": z_base, "direction": direction, "depth_mm": gusset_h,
                            "profile": {"type": "polygon", "points": _rect_poly_from_segment(x1, y1, x2, y2, gusset_t)}},
                )
            )

    if inner_dia > 0:
        out.append(
            CompiledOp(
                index=op.index, op="extrude_cut", label=f"{lbl}_hole",
                params={"plane": plane, "offset_mm": z_top, "direction": "negative" if direction == "positive" else "positive",
                        "depth_mm": hole_depth, "profile": {"type": "circle", "center": [cx, cy], "diameter_mm": round(inner_dia, 3)}},
            )
        )

    if add_details and root_fillet > 0:
        out.append(
            CompiledOp(
                index=op.index, op="round", label=f"{lbl}_root_r",
                params={"radius_mm": root_fillet, "edges": _circle_edge_selector(f"{lbl}_cyl", cx, cy, z_base, outer_dia * 0.5)},
            )
        )
    if add_details and chamfer_mm > 0 and inner_dia > 0:
        out.append(
            CompiledOp(
                index=op.index, op="chamfer", label=f"{lbl}_lead_c",
                params={"distance_mm": chamfer_mm, "edges": _circle_edge_selector(f"{lbl}_hole", cx, cy, z_top, inner_dia * 0.5)},
            )
        )
    return out


def _lower_lip_groove(op: CompiledOp, warnings: list[str]) -> list[CompiledOp]:
    """Lower macro:lip_groove with 0.05-0.10mm radial clearance, 0.15-0.25mm axial gap, and 0.2-0.3mm beauty groove."""
    p = op.params
    lbl = op.label or f"lip_{op.index + 1}"
    tol = PLASTIC_TOLERANCE_TABLE[FitCategory.SHELL_LIP_GROOVE]
    clearance = _f(p, "clearance_mm", tol.default_radial_mm)
    axial_gap = _f(p, "axial_gap_mm", tol.default_axial_mm)
    beauty = _f(p, "beauty_groove_mm", 0.25)

    r_lo, r_hi = tol.radial_clearance_mm
    if not (r_lo - 1e-6 <= clearance <= r_hi + 1e-6):
        warnings.append(f"{lbl}: 止口径向间隙 {clearance:.2f}mm 超出推荐区间 [{r_lo}, {r_hi}]mm。")
    a_lo, a_hi = tol.axial_clearance_mm
    if not (a_lo - 1e-6 <= axial_gap <= a_hi + 1e-6):
        warnings.append(f"{lbl}: 止口轴向避空 {axial_gap:.2f}mm 超出推荐区间 [{a_lo}, {a_hi}]mm。")

    side = str(p.get("side", "lip")).lower()
    if side not in ("lip", "groove", "both"):
        raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"macro:lip_groove side must be lip|groove|both, got '{side}'.", stage="macro_lowering", op_index=op.index, op_label=lbl)

    wall_t = _f(p, "wall_t_mm", 1.4)
    outer_w = _f(p, "outer_w_mm", 26.8)
    outer_h = _f(p, "outer_h_mm", 31.1)
    lip_h = _f(p, "lip_height_mm", 1.2)
    step_t = round(wall_t * 0.5, 3)
    cx, cy, z_part = _xy_z(p)
    plane = str(p.get("plane", "XY"))
    direction = str(p.get("direction", "positive"))
    opp_dir = "negative" if direction == "positive" else "positive"

    out: list[CompiledOp] = []
    if side in ("lip", "both"):
        # Male inner protruding step recessed inward by outer half-wall + radial clearance
        lip_w = round(outer_w - 2.0 * (step_t + clearance), 3)
        lip_l = round(outer_h - 2.0 * (step_t + clearance), 3)
        inner_w = round(outer_w - 2.0 * wall_t, 3)
        inner_l = round(outer_h - 2.0 * wall_t, 3)
        if inner_w <= 1.0 or inner_l <= 1.0:
            raise CreoV2Error(ErrorCode.VALIDATION_ERROR, "Shell dimensions too small for lip_groove.", stage="macro_lowering", op_index=op.index, op_label=lbl)
        out.append(
            CompiledOp(
                index=op.index, op="extrude", label=f"{lbl}_lip_outer",
                params={"plane": plane, "offset_mm": z_part, "direction": direction, "depth_mm": round(lip_h, 3),
                        "profile": {"type": "rect", "w": lip_w, "h": lip_l, "center": [cx, cy]}},
            )
        )
        out.append(
            CompiledOp(
                index=op.index, op="extrude_cut", label=f"{lbl}_lip_cavity",
                params={"plane": plane, "offset_mm": z_part, "direction": direction, "depth_mm": round(lip_h + 0.1, 3),
                        "profile": {"type": "rect", "w": inner_w, "h": inner_l, "center": [cx, cy]}},
            )
        )
    if side in ("groove", "both"):
        # Female inner recess pocket with axial_gap clearance so exterior parting seam closes cleanly
        groove_w = round(outer_w - 2.0 * step_t, 3)
        groove_l = round(outer_h - 2.0 * step_t, 3)
        groove_depth = round(lip_h + axial_gap, 3)
        out.append(
            CompiledOp(
                index=op.index, op="extrude_cut", label=f"{lbl}_groove_step",
                params={"plane": plane, "offset_mm": z_part, "direction": opp_dir, "depth_mm": groove_depth,
                        "profile": {"type": "rect", "w": groove_w, "h": groove_l, "center": [cx, cy]}},
            )
        )
    if beauty > 0 and bool(p.get("add_beauty_groove", True)):
        bg = round(max(0.15, min(0.4, beauty)), 3)
        out.append(
            CompiledOp(
                index=op.index, op="extrude_cut", label=f"{lbl}_beauty_notch",
                params={"plane": plane, "offset_mm": z_part, "direction": opp_dir, "depth_mm": bg,
                        "profile": {"type": "rect", "w": round(outer_w - 2.0 * step_t, 3), "h": bg, "center": [cx, round(cy + outer_h * 0.5 - bg * 0.5, 3)]}},
            )
        )
    return out


def _lower_rib_network(op: CompiledOp, warnings: list[str]) -> list[CompiledOp]:
    """Lower macro:rib_network enforcing 0.5-0.6T base, >=0.4mm tip thickness, H<=3T, draft>=0.5deg."""
    p = op.params
    lbl = op.label or f"ribs_{op.index + 1}"
    wall_t = _f(p, "wall_t_mm", 1.4)
    rib_t = _f(p, "rib_t_mm", round(wall_t * 0.55, 3))
    height_mm = _f(p, "height_mm", round(wall_t * 2.2, 3))
    draft_deg = _f(p, "draft_deg", 0.8)

    if rib_t > wall_t * 0.7 + 1e-6:
        raise CreoV2Error(
            ErrorCode.VALIDATION_ERROR,
            f"加强筋根厚 {rib_t:.2f}mm 超过防缩水上限 0.7T={wall_t * 0.7:.2f}mm。",
            stage="macro_lowering", op_index=op.index, op_label=lbl, guide_topic="toy_macros",
            fix_hint=f"建议筋厚控制在 0.5T~0.6T ({wall_t * RIB_THICKNESS_RATIO_MIN:.2f}~{wall_t * RIB_THICKNESS_RATIO_MAX:.2f}mm)。",
        )
    if height_mm > wall_t * MAX_RIB_HEIGHT_RATIO + 1e-6:
        raise CreoV2Error(
            ErrorCode.VALIDATION_ERROR,
            f"加强筋高度 {height_mm:.2f}mm 超过 3T={wall_t * MAX_RIB_HEIGHT_RATIO:.2f}mm 充模/薄钢料红线。",
            stage="macro_lowering", op_index=op.index, op_label=lbl, guide_topic="toy_macros",
        )
    if draft_deg < 0.5 - 1e-6:
        raise CreoV2Error(
            ErrorCode.VALIDATION_ERROR,
            f"加强筋拔模角 {draft_deg:.2f}° 低于最小要求 0.5°。",
            stage="macro_lowering", op_index=op.index, op_label=lbl, guide_topic="toy_macros",
        )
    tip_t = rib_t - 2.0 * height_mm * math.tan(math.radians(draft_deg))
    if tip_t < RIB_TOP_MIN_MM - 1e-6:
        raise CreoV2Error(
            ErrorCode.VALIDATION_ERROR,
            f"加强筋顶厚 {tip_t:.2f}mm < {RIB_TOP_MIN_MM}mm（走胶不满风险）；请减小筋高或调整拔模角/筋厚。",
            stage="macro_lowering", op_index=op.index, op_label=lbl, guide_topic="toy_macros",
        )
    if rib_t > wall_t * RIB_THICKNESS_RATIO_MAX + 1e-6:
        warnings.append(f"{lbl}: 筋厚 {rib_t:.2f}mm 略高于 0.6T ({wall_t * RIB_THICKNESS_RATIO_MAX:.2f}mm)，注意外观面缩水。")

    cx, cy, z_base = _xy_z(p)
    plane = str(p.get("plane", "XY"))
    direction = str(p.get("direction", "positive"))
    segments = p.get("ribs")
    seg_list: list[tuple[float, float, float, float]] = []
    if isinstance(segments, list) and segments:
        for seg in segments:
            if not isinstance(seg, dict) or "start" not in seg or "end" not in seg:
                raise CreoV2Error(ErrorCode.VALIDATION_ERROR, "Each entry in 'ribs' requires 'start' and 'end' [x,y].", stage="macro_lowering", op_index=op.index, op_label=lbl)
            s, e = seg["start"], seg["end"]
            seg_list.append((float(s[0]), float(s[1]), float(e[0]), float(e[1])))
    else:
        count = max(1, int(p.get("count", 2)))
        span = _f(p, "span_mm", 12.0)
        spacing = _f(p, "spacing_mm", 5.0)
        axis = str(p.get("axis", "x")).lower()
        start_off = -0.5 * (count - 1) * spacing
        for k in range(count):
            off = start_off + k * spacing
            if axis == "y":
                seg_list.append((cx + off, cy - span * 0.5, cx + off, cy + span * 0.5))
            else:
                seg_list.append((cx - span * 0.5, cy + off, cx + span * 0.5, cy + off))

    out: list[CompiledOp] = []
    for idx, (x1, y1, x2, y2) in enumerate(seg_list):
        pts = _rect_poly_from_segment(x1, y1, x2, y2, rib_t)
        out.append(
            CompiledOp(
                index=op.index, op="extrude", label=f"{lbl}_r{idx + 1}",
                params={"plane": plane, "offset_mm": z_base, "direction": direction, "depth_mm": round(height_mm, 3),
                        "profile": {"type": "polygon", "points": pts}},
            )
        )
    return out


def _lower_pin_or_mating_half(
    op: CompiledOp, warnings: list[str], skeleton: SkeletonDocument | None
) -> list[CompiledOp]:
    """Lower macro:pin_hole_pair or macro:mating_half with crush ribs, axial gap, and skeleton sync."""
    p = op.params
    lbl = op.label or f"pin_{op.index + 1}"
    pair_id = p.get("pair_id")

    if op.op == "macro:mating_half":
        if not isinstance(pair_id, str) or not pair_id:
            raise CreoV2Error(ErrorCode.VALIDATION_ERROR, "macro:mating_half requires 'pair_id' registered in skeleton.yaml.", stage="macro_lowering", op_index=op.index, op_label=lbl, guide_topic="toy_macros")
        side = str(p.get("side", "")).lower()
        if side not in ("male", "female"):
            raise CreoV2Error(ErrorCode.VALIDATION_ERROR, "macro:mating_half requires side='male' or 'female'.", stage="macro_lowering", op_index=op.index, op_label=lbl)
    else:
        side = str(p.get("side", "male")).lower()
        if side not in ("male", "female", "both"):
            raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"Invalid side '{side}'; expected male|female|both.", stage="macro_lowering", op_index=op.index, op_label=lbl)

    pair_spec = skeleton.mating_pairs.get(pair_id) if (skeleton is not None and isinstance(pair_id, str)) else None
    if op.op == "macro:mating_half" and pair_spec is None and "nominal_dia_mm" not in p:
        raise CreoV2Error(
            ErrorCode.VALIDATION_ERROR,
            f"pair_id '{pair_id}' not found in .creo_v2/skeleton.yaml mating_pairs.",
            stage="macro_lowering", op_index=op.index, op_label=lbl,
            fix_hint="Register the pair in skeleton.yaml via caliper_blueprint or pass explicit nominal_dia_mm + point.",
        )

    fit_raw = str(p.get("fit") or (pair_spec.fit_category.value if pair_spec else FitCategory.LOCATING_PIN.value))
    try:
        fit_cat = FitCategory(fit_raw)
    except ValueError as exc:
        raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"Unknown fit category '{fit_raw}'.", stage="macro_lowering", op_index=op.index, op_label=lbl, guide_topic="tolerance_table") from exc

    tol = PLASTIC_TOLERANCE_TABLE[fit_cat]
    nom_dia = _f(p, "nominal_dia_mm", pair_spec.nominal_diameter_mm if pair_spec else 2.0)
    radial_clr = _f(p, "radial_clearance_mm", pair_spec.radial_clearance_mm if (pair_spec and pair_spec.radial_clearance_mm is not None) else tol.default_radial_mm)
    axial_gap = _f(p, "axial_gap_mm", pair_spec.axial_clearance_mm if (pair_spec and pair_spec.axial_clearance_mm is not None) else tol.default_axial_mm)
    pin_h = _f(p, "pin_height_mm", 4.0)
    boss_wall = _f(p, "boss_wall_mm", 0.9)

    if pair_spec is not None and "point" not in p and "center" not in p:
        cx, cy, z_base = pair_spec.center_xyz_mm
    else:
        cx, cy, z_base = _xy_z(p)

    crush_ribs = int(p.get("crush_ribs", 3 if fit_cat == FitCategory.PRESS_FIT_PIN else 0))
    if fit_cat == FitCategory.PRESS_FIT_PIN:
        if crush_ribs < 3:
            raise CreoV2Error(
                ErrorCode.VALIDATION_ERROR,
                "紧配插销 (press_fit_pin) 必须使用 3~4 条 0.10~0.15mm 压筋 (crush_ribs=3..4)，严禁全周死过盈撑裂薄壁。",
                stage="macro_lowering", op_index=op.index, op_label=lbl, guide_topic="tolerance_table",
            )
        crush_ribs = min(4, crush_ribs)

    plane = str(p.get("plane", "XY"))
    direction = str(p.get("direction", "positive"))
    opp_dir = "negative" if direction == "positive" else "positive"
    sign = -1.0 if direction == "negative" else 1.0
    out: list[CompiledOp] = []

    if side in ("male", "both"):
        if crush_ribs > 0:
            # Signed radial_clearance_mm: negative = tighter interference (larger rib_r), positive = looser (smaller rib_r)
            rib_h = 0.12
            rib_r = max(0.3, nom_dia * 0.5 - radial_clr)
            base_r = max(0.25, rib_r - rib_h)
            pts = _crush_rib_pin_polygon(cx, cy, base_r, rib_r, crush_ribs)
            profile: dict[str, Any] = {"type": "polygon", "points": pts}
        else:
            profile = {"type": "circle", "center": [cx, cy], "diameter_mm": round(nom_dia, 3)}
        out.append(
            CompiledOp(
                index=op.index, op="extrude", label=f"{lbl}_pin",
                params={"plane": plane, "offset_mm": z_base, "direction": direction, "depth_mm": round(pin_h, 3), "profile": profile},
            )
        )

    if side in ("female", "both"):
        hole_dia = round(nom_dia + (0.02 if crush_ribs > 0 else 2.0 * radial_clr), 3)
        outer_dia = round(hole_dia + 2.0 * boss_wall, 3)
        hole_depth = round(pin_h + axial_gap, 3)
        boss_h = round(hole_depth + 0.8, 3)
        z_top = round(z_base + sign * boss_h, 3)
        out.append(
            CompiledOp(
                index=op.index, op="extrude", label=f"{lbl}_socket_cyl",
                params={"plane": plane, "offset_mm": z_base, "direction": direction, "depth_mm": boss_h,
                        "profile": {"type": "circle", "center": [cx, cy], "diameter_mm": outer_dia}},
            )
        )
        out.append(
            CompiledOp(
                index=op.index, op="extrude_cut", label=f"{lbl}_socket_hole",
                params={"plane": plane, "offset_mm": z_top, "direction": opp_dir, "depth_mm": hole_depth,
                        "profile": {"type": "circle", "center": [cx, cy], "diameter_mm": hole_dia}},
            )
        )
    return out


def _c_clip_polygon(cx: float, cy: float, r_in: float, r_out: float, open_half_deg: float = 38.0, steps: int = 16) -> list[list[float]]:
    """Build closed 2D C-clip polygon leaving a snap-in opening around +X."""
    a0 = math.radians(open_half_deg)
    a1 = 2.0 * math.pi - a0
    outer = [
        [round(cx + r_out * math.cos(a0 + (a1 - a0) * i / steps), 4), round(cy + r_out * math.sin(a0 + (a1 - a0) * i / steps), 4)]
        for i in range(steps + 1)
    ]
    inner = [
        [round(cx + r_in * math.cos(a1 - (a1 - a0) * i / steps), 4), round(cy + r_in * math.sin(a1 - (a1 - a0) * i / steps), 4)]
        for i in range(steps + 1)
    ]
    return outer + inner


def _lower_snap_fit(op: CompiledOp, warnings: list[str]) -> list[CompiledOp]:
    """Lower macro:snap_fit with ABS strain (<3.5%) guard & auto shutoff_* pass-through hole."""
    p = op.params
    lbl = op.label or f"snap_{op.index + 1}"
    strategy = str(p.get("molding_strategy", ""))
    if strategy not in ("pass_through_hole", "lifter"):
        raise CreoV2Error(ErrorCode.VALIDATION_ERROR, "macro:snap_fit requires molding_strategy='pass_through_hole' or 'lifter'.", stage="macro_lowering", op_index=op.index, op_label=lbl, guide_topic="toy_macros")

    wall_t = _f(p, "wall_t_mm", 1.4)
    beam_t = _f(p, "beam_t_mm", round(wall_t * 0.7, 3))
    beam_len = _f(p, "beam_len_mm", 8.0)
    beam_w = _f(p, "beam_w_mm", 3.5)
    engagement = _f(p, "engagement_mm", 0.6)
    lead_deg = _f(p, "lead_angle_deg", 30.0)
    tapered = bool(p.get("tapered", False))

    if not (0.35 <= engagement <= 1.2):
        raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"卡扣扣合深度 engagement_mm={engagement:.2f}mm 超出塑料玩具合理范围 [0.4, 0.8]mm (上限 1.2mm)。", stage="macro_lowering", op_index=op.index, op_label=lbl, guide_topic="toy_macros")
    if not (0.4 <= engagement <= 0.8):
        warnings.append(f"{lbl}: 扣合深度 {engagement:.2f}mm 略偏离推荐区间 0.4~0.8mm。")
    if not (15.0 <= lead_deg <= 45.0):
        raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"卡扣导入角 lead_angle_deg={lead_deg:.1f}° 越界 (推荐 25°~35°)。", stage="macro_lowering", op_index=op.index, op_label=lbl, guide_topic="toy_macros")
    if not (25.0 <= lead_deg <= 35.0):
        warnings.append(f"{lbl}: 导入角 {lead_deg:.1f}° 偏离推荐 25°~35°。")
    if beam_len <= 1.5 or beam_t <= 0.4:
        raise CreoV2Error(ErrorCode.VALIDATION_ERROR, "Cantilever beam_len_mm (>1.5) and beam_t_mm (>0.4) invalid.", stage="macro_lowering", op_index=op.index, op_label=lbl)

    coeff = 1.09 if tapered else 1.5
    strain = (coeff * beam_t * engagement) / (beam_len * beam_len)
    if strain > SNAP_FIT_MAX_STRAIN_ABS + 1e-6:
        min_len = math.sqrt((coeff * beam_t * engagement) / SNAP_FIT_MAX_STRAIN_ABS)
        raise CreoV2Error(
            ErrorCode.VALIDATION_ERROR,
            f"悬臂卡扣 ABS 装配弯曲应变 {strain * 100:.2f}% 超过红线 3.5% (发白断裂风险)。",
            stage="macro_lowering", op_index=op.index, op_label=lbl, guide_topic="toy_macros",
            fix_hint=f"请将悬臂长 beam_len_mm 增加至 >= {min_len:.2f}mm，或减薄 beam_t_mm / 减小 engagement_mm。",
        )

    cx, cy, z_base = _xy_z(p)
    plane = str(p.get("plane", "XY"))
    direction = str(p.get("direction", "positive"))
    opp_dir = "negative" if direction == "positive" else "positive"
    sign = -1.0 if direction == "negative" else 1.0
    out: list[CompiledOp] = []

    if strategy == "pass_through_hole":
        shutoff_deg = _f(p, "shutoff_draft_deg", 5.0)
        if shutoff_deg < SHUTOFF_MIN_DRAFT_DEG - 1e-6:
            raise CreoV2Error(
                ErrorCode.VALIDATION_ERROR,
                f"穿孔免斜顶插穿面斜度 {shutoff_deg:.1f}° 低于生死红线 {SHUTOFF_MIN_DRAFT_DEG:.1f}° (建议 5.0° 防拉毛起批锋)。",
                stage="macro_lowering", op_index=op.index, op_label=lbl, guide_topic="toy_macros",
            )
        hole_w = round(beam_w + 0.6, 3)
        hole_h = round(engagement + 0.8, 3)
        hole_cx = round(cx + beam_t * 0.5 + hole_h * 0.5, 3)
        hole_depth = _f(p, "wall_cut_depth_mm", round(wall_t + 0.8, 3))
        hole_lbl = f"shutoff_{lbl}_hole"
        out.append(
            CompiledOp(
                index=op.index, op="extrude_cut", label=hole_lbl,
                params={"plane": plane, "offset_mm": round(z_base + sign * 0.2, 3), "direction": opp_dir,
                        "depth_mm": hole_depth, "profile": {"type": "rect", "w": hole_h, "h": hole_w, "center": [hole_cx, cy]}},
            )
        )
        if bool(p.get("add_shutoff_draft", False)):
            out.append(
                CompiledOp(
                    index=op.index, op="draft", label=f"shutoff_{lbl}_draft",
                    params={"angle_deg": shutoff_deg, "pull_dir": [0, 0, 1],
                            "selector": {"select": "face", "where": {"feature": f"@{hole_lbl}", "role": "side"}, "cardinality": "many"}},
                )
            )
    else:
        warnings.append(f"{lbl}: molding_strategy='lifter' 将增加模具斜顶机构成本。")

    # Cantilever beam + engagement hook lug
    out.append(
        CompiledOp(
            index=op.index, op="extrude", label=f"{lbl}_beam",
            params={"plane": plane, "offset_mm": z_base, "direction": direction, "depth_mm": round(beam_len, 3),
                    "profile": {"type": "rect", "w": round(beam_t, 3), "h": round(beam_w, 3), "center": [cx, cy]}},
        )
    )
    hook_h = round(max(0.8, engagement / math.tan(math.radians(lead_deg)) + 0.4), 3)
    z_hook = round(z_base + sign * max(0.5, beam_len - hook_h), 3)
    out.append(
        CompiledOp(
            index=op.index, op="extrude", label=f"{lbl}_hook",
            params={"plane": plane, "offset_mm": z_hook, "direction": direction, "depth_mm": hook_h,
                    "profile": {"type": "rect", "w": round(engagement + 0.2, 3), "h": round(beam_w, 3), "center": [round(cx + beam_t * 0.5 + engagement * 0.5, 3), cy]}},
        )
    )
    return out


def _lower_hinge_joint(op: CompiledOp, warnings: list[str]) -> list[CompiledOp]:
    """Lower macro:hinge_joint (pin_knuckle | c_clip | ball_socket) with moving clearances & hard stop."""
    p = op.params
    lbl = op.label or f"hinge_{op.index + 1}"
    tol = PLASTIC_TOLERANCE_TABLE[FitCategory.MOVING_JOINT]
    joint_type = str(p.get("joint_type", "pin_knuckle")).lower()
    if joint_type not in ("pin_knuckle", "c_clip", "ball_socket"):
        raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"Unsupported hinge joint_type '{joint_type}'. Allowed: pin_knuckle, c_clip, ball_socket.", stage="macro_lowering", op_index=op.index, op_label=lbl, guide_topic="toy_macros")

    radial_gap = _f(p, "radial_gap_mm", tol.default_radial_mm)
    axial_gap = _f(p, "axial_gap_mm", tol.default_axial_mm)
    if radial_gap < MOVING_JOINT_MIN_CLEARANCE_MM - 1e-6:
        raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"活动关节径向间隙 {radial_gap:.3f}mm < {MOVING_JOINT_MIN_CLEARANCE_MM}mm (防卡死红线)。", stage="macro_lowering", op_index=op.index, op_label=lbl, guide_topic="tolerance_table")
    if axial_gap < tol.axial_clearance_mm[0] - 1e-6:
        raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"活动关节轴向单边间隙 {axial_gap:.3f}mm < {tol.axial_clearance_mm[0]}mm。", stage="macro_lowering", op_index=op.index, op_label=lbl, guide_topic="tolerance_table")
    if radial_gap > tol.radial_clearance_mm[1] + 1e-6:
        warnings.append(f"{lbl}: 活动间隙 {radial_gap:.2f}mm 超过推荐上限 {tol.radial_clearance_mm[1]}mm，关节可能偏松晃动。")

    shaft_dia = _f(p, "shaft_dia_mm", 2.5)
    knuckle_wall = _f(p, "knuckle_wall_mm", 1.2)
    knuckle_len = _f(p, "knuckle_len_mm", 5.0)
    side = str(p.get("side", "both")).lower()
    if side not in ("male", "female", "both"):
        raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"Invalid hinge side '{side}'.", stage="macro_lowering", op_index=op.index, op_label=lbl)

    cx, cy, z_base = _xy_z(p)
    plane = str(p.get("plane", "XY"))
    direction = str(p.get("direction", "positive"))
    opp_dir = "negative" if direction == "positive" else "positive"
    sign = -1.0 if direction == "negative" else 1.0
    out: list[CompiledOp] = []

    if joint_type == "c_clip":
        r_in = round(shaft_dia * 0.5 + radial_gap, 3)
        r_out = round(r_in + knuckle_wall, 3)
        pts = _c_clip_polygon(cx, cy, r_in, r_out)
        out.append(
            CompiledOp(
                index=op.index, op="extrude", label=f"{lbl}_c_clip",
                params={"plane": plane, "offset_mm": z_base, "direction": direction, "depth_mm": round(knuckle_len, 3),
                        "profile": {"type": "polygon", "points": pts}},
            )
        )
    else:
        if side in ("male", "both"):
            shaft_len = round(knuckle_len + 2.0 * axial_gap + 2.0, 3)
            out.append(
                CompiledOp(
                    index=op.index, op="extrude", label=f"{lbl}_shaft",
                    params={"plane": plane, "offset_mm": z_base, "direction": direction, "depth_mm": shaft_len,
                            "profile": {"type": "circle", "center": [cx, cy], "diameter_mm": round(shaft_dia, 3)}},
                )
            )
        if side in ("female", "both"):
            bore_dia = round(shaft_dia + 2.0 * radial_gap, 3)
            outer_dia = round(bore_dia + 2.0 * knuckle_wall, 3)
            z_k = round(z_base + sign * (1.0 + axial_gap), 3)
            out.append(
                CompiledOp(
                    index=op.index, op="extrude", label=f"{lbl}_knuckle",
                    params={"plane": plane, "offset_mm": z_k, "direction": direction, "depth_mm": round(knuckle_len, 3),
                            "profile": {"type": "circle", "center": [cx, cy], "diameter_mm": outer_dia}},
                )
            )
            out.append(
                CompiledOp(
                    index=op.index, op="extrude_cut", label=f"{lbl}_bore",
                    params={"plane": plane, "offset_mm": round(z_k + sign * knuckle_len, 3), "direction": opp_dir,
                            "depth_mm": round(knuckle_len + 0.2, 3),
                            "profile": {"type": "circle", "center": [cx, cy], "diameter_mm": bore_dia}},
                )
            )

    if p.get("hard_stop_deg") is not None or bool(p.get("add_hard_stop", True)):
        stop_r = round(shaft_dia * 0.5 + knuckle_wall + 0.8, 3)
        out.append(
            CompiledOp(
                index=op.index, op="extrude", label=f"{lbl}_hard_stop",
                params={"plane": plane, "offset_mm": z_base, "direction": direction, "depth_mm": round(min(2.0, knuckle_len * 0.4), 3),
                        "profile": {"type": "rect", "w": 1.2, "h": 1.2, "center": [round(cx + stop_r, 3), cy]}},
            )
        )
    return out


def lower_plastic_macros(
    ops: list[CompiledOp],
    *,
    skeleton: SkeletonDocument | None = None,
) -> tuple[list[CompiledOp], list[str]]:
    """Expand all 6 industrial plastic macros into validated native Creo ops."""
    lowered: list[CompiledOp] = []
    warnings: list[str] = []
    for op in ops:
        if op.op == "macro:boss":
            lowered.extend(_lower_boss(op, warnings))
        elif op.op == "macro:lip_groove":
            lowered.extend(_lower_lip_groove(op, warnings))
        elif op.op == "macro:rib_network":
            lowered.extend(_lower_rib_network(op, warnings))
        elif op.op in ("macro:pin_hole_pair", "macro:mating_half"):
            lowered.extend(_lower_pin_or_mating_half(op, warnings, skeleton))
        elif op.op == "macro:snap_fit":
            lowered.extend(_lower_snap_fit(op, warnings))
        elif op.op == "macro:hinge_joint":
            lowered.extend(_lower_hinge_joint(op, warnings))
        else:
            lowered.append(op)
    return [item.model_copy(update={"index": i}) for i, item in enumerate(lowered)], warnings
