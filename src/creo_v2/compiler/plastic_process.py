"""Dual-route plastic shell process static pre-checker (Routes A & B, cross-transaction history aware)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from creo_v2.compiler.dsl_parser import CompiledOp
from creo_v2.domain.dfm_rules import (
    MIN_WALL_MM,
    OUTER_FILLET_CLEARANCE_MM,
    SURFACE_FINISH_MIN_DRAFT_DEG,
)
from creo_v2.domain.errors import CreoV2Error, ErrorCode
from creo_v2.domain.models import MaterialProfile, PartProfile, SurfaceFinish

PlasticRoute = Literal["route_a_split_then_open_shell", "route_b_closed_shell_then_split", "n/a"]
INTERNAL_FEATURE_OPS: frozenset[str] = frozenset(
    {
        "macro:boss", "macro:snap_fit", "macro:lip_groove", "macro:rib_network",
        "macro:pin_hole_pair", "macro:mating_half", "macro:hinge_joint", "rib", "hole",
    }
)


class ProcessCheckFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    severity: Literal["error", "warning"]
    rule: str
    message: str
    op_index: int | None = None
    op_label: str | None = None
    fix_hint: str | None = None


class ProcessCheckReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    part_profile: PartProfile
    detected_route: PlasticRoute = "n/a"
    warnings: list[ProcessCheckFinding] = Field(default_factory=list)


def _num(params: dict[str, Any], *keys: str) -> float | None:
    for key in keys:
        val = params.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return float(val)
    return None


def _is_internal_feature(op: CompiledOp) -> bool:
    if op.op in INTERNAL_FEATURE_OPS or op.params.get("internal") is True:
        return True
    sel = op.params.get("selector")
    return isinstance(sel, dict) and isinstance(sel.get("where"), dict) and sel["where"].get("role") == "inner"


def _analyze_history(
    existing_features: list[dict[str, Any]] | set[str] | None,
    existing_feature_history: list[dict[str, Any]] | None,
) -> tuple[bool, bool, bool, bool, list[float]]:
    """Inspect historical feature tree items for prior draft, round, split, and shell."""
    entries: list[dict[str, Any]] = []
    if isinstance(existing_features, list):
        entries.extend(item for item in existing_features if isinstance(item, dict))
    elif isinstance(existing_features, set):
        entries.extend({"name": s} for s in existing_features if isinstance(s, str))
    if isinstance(existing_feature_history, list):
        entries.extend(item for item in existing_feature_history if isinstance(item, dict))

    has_draft = has_round = has_split = has_shell = False
    round_radii: list[float] = []
    for item in entries:
        status = str(item.get("status", "")).lower()
        if status in ("suppressed", "deleted", "inactive"):
            continue
        ftype = str(item.get("type") or item.get("feat_type") or item.get("op") or "").lower()
        fname = str(item.get("name") or item.get("label") or "").lower()
        sig = f"{ftype} {fname}"
        if "draft" in sig:
            has_draft = True
        if "round" in sig or "fillet" in sig:
            has_round = True
            rad = _num(item, "radius_mm", "radius", "size", "r_mm")
            if rad is not None:
                round_radii.append(rad)
        if "split" in sig:
            has_split = True
        if "shell" in sig:
            has_shell = True
    return has_draft, has_round, has_split, has_shell, round_radii


def check_plastic_process(
    ops: list[CompiledOp],
    *,
    part_profile: PartProfile,
    material_profile: MaterialProfile = "ABS",
    surface_finish: SurfaceFinish = "spark_erode",
    create: bool = False,
    existing_features: list[dict[str, Any]] | set[str] | None = None,
    existing_feature_history: list[dict[str, Any]] | None = None,
) -> ProcessCheckReport:
    """Tiered dual-route plastic shell pre-check supporting cross-transaction feature history."""
    if part_profile == "raw":
        return ProcessCheckReport(part_profile=part_profile)

    min_draft = SURFACE_FINISH_MIN_DRAFT_DEG[surface_finish]
    warnings: list[ProcessCheckFinding] = []
    for op in ops:
        if op.op == "draft":
            angle = _num(op.params, "angle_deg", "draft_deg", "angle")
            if angle is not None and angle < min_draft:
                warnings.append(
                    ProcessCheckFinding(
                        severity="warning", rule="min_draft_for_finish", op_index=op.index, op_label=op.label,
                        message=f"拔模角 {angle:.2f}° 小于 '{surface_finish}' 建议下限 {min_draft:.1f}° ({material_profile})。",
                        fix_hint=f"建议提高拔模角至 >= {min_draft:.1f}°。",
                    )
                )

    if part_profile in ("solid_mechanism", "wheel_revolve"):
        for op in ops:
            if op.op == "shell":
                t = _num(op.params, "thickness_mm")
                if t is not None and t < MIN_WALL_MM:
                    warnings.append(ProcessCheckFinding(severity="warning", rule="min_wall_thickness", op_index=op.index, op_label=op.label, message=f"壁厚 {t:.2f}mm 低于最小建议 {MIN_WALL_MM}mm。"))
        return ProcessCheckReport(part_profile=part_profile, warnings=warnings)

    hist_draft, hist_round, hist_split, hist_shell, hist_radii = _analyze_history(
        existing_features, existing_feature_history
    )

    shell_indices = [op.index for op in ops if op.op == "shell"]
    if not shell_indices:
        if create and not hist_shell and any(op.op in ("extrude", "revolve", "sweep", "blend") for op in ops):
            warnings.append(ProcessCheckFinding(severity="warning", rule="thin_shell_no_shell_yet", message="thin_shell 新建计划尚无 shell 步骤，确认当前仅为外形实心坯阶段。"))
        return ProcessCheckReport(part_profile=part_profile, warnings=warnings)

    first_idx = shell_indices[0]
    first_shell = ops[first_idx]
    shell_t = _num(first_shell.params, "thickness_mm") or 1.4
    if shell_t < MIN_WALL_MM:
        raise CreoV2Error(
            ErrorCode.VALIDATION_ERROR, f"抽壳壁厚 {shell_t:.2f}mm 低于注塑红线 {MIN_WALL_MM}mm。",
            stage="offline_compile", op_index=first_shell.index, op_label=first_shell.label, guide_topic="plastic_process",
        )

    before, after = ops[:first_idx], ops[first_idx + 1 :]
    split_before = hist_split or any(op.op in ("split_body", "split_bodies") for op in before)
    split_after = any(op.op in ("split_body", "split_bodies") for op in after)
    has_open = bool(first_shell.params.get("open_faces") or first_shell.params.get("open_face") or first_shell.params.get("remove_faces"))
    route: PlasticRoute = "route_b_closed_shell_then_split" if (split_after and not split_before and not has_open) else "route_a_split_then_open_shell"

    for op in before:
        if _is_internal_feature(op):
            raise CreoV2Error(
                ErrorCode.VALIDATION_ERROR, f"塑料壳体工艺违禁：抽壳 (op[{first_idx}]) 之前禁止内部特征 '{op.op}' (op[{op.index}])。",
                stage="offline_compile", op_index=op.index, op_label=op.label, guide_topic="plastic_process",
                fix_hint="必须先完成外拔模+外大圆角并抽壳，再建 BOSS/筋/卡扣/止口/内部孔。",
            )

    drafts_before = [op for op in before if op.op == "draft"]
    if not drafts_before and not hist_draft:
        raise CreoV2Error(
            ErrorCode.VALIDATION_ERROR, f"塑料壳体工艺违禁：抽壳 (op[{first_idx}]) 前缺少定向外拔模 (draft)。",
            stage="offline_compile", op_index=first_shell.index, op_label=first_shell.label, guide_topic="plastic_process",
            fix_hint="路线 A：分型拆体->定向外拔模->外大圆角->开口抽壳；路线 B：双向外拔模->外大圆角->封闭抽壳->拆件。",
        )

    if route == "route_b_closed_shell_then_split" and drafts_before:
        if not any(op.params.get("bidirectional") or op.params.get("split_draft") for op in drafts_before) and len(drafts_before) < 2 and not hist_draft:
            warnings.append(ProcessCheckFinding(severity="warning", rule="route_b_bidirectional_draft", op_index=drafts_before[0].index, op_label=drafts_before[0].label, message="路线 B（封闭抽壳再拆件）建议采用双向拔模 (bidirectional=true)。"))

    rounds_before = [op for op in before if op.op == "round"]
    min_r = round(shell_t + OUTER_FILLET_CLEARANCE_MM, 3)
    if not rounds_before and not hist_round:
        raise CreoV2Error(
            ErrorCode.VALIDATION_ERROR, f"抽壳 (op[{first_idx}], T={shell_t}mm) 前缺少外大圆角 (要求 R_out >= {min_r}mm)。",
            stage="offline_compile", op_index=first_shell.index, op_label=first_shell.label, guide_topic="plastic_process",
            fix_hint=f"在抽壳前添加 round 操作且 radius_mm >= {min_r}。",
        )
    for r_op in rounds_before:
        r = _num(r_op.params, "radius_mm", "radius", "r_mm")
        if r is not None and r < min_r - 1e-6:
            raise CreoV2Error(
                ErrorCode.VALIDATION_ERROR, f"外圆角 R={r:.2f}mm 过小：T={shell_t:.2f}mm 要求 R_out >= {min_r:.2f}mm。",
                stage="offline_compile", op_index=r_op.index, op_label=r_op.label, guide_topic="plastic_process",
                fix_hint=f"将 op[{r_op.index}] 的 radius_mm 提高至 >= {min_r:.2f}。",
            )
    if not rounds_before and hist_radii and all(r < min_r - 1e-6 for r in hist_radii):
        raise CreoV2Error(
            ErrorCode.VALIDATION_ERROR, f"既有历史外圆角均小于 {min_r:.2f}mm (T={shell_t:.2f}mm)。",
            stage="offline_compile", op_index=first_shell.index, op_label=first_shell.label, guide_topic="plastic_process",
            fix_hint=f"请加大既有外圆角至 >= {min_r:.2f}mm 后再抽壳。",
        )

    return ProcessCheckReport(part_profile=part_profile, detected_route=route, warnings=warnings)
