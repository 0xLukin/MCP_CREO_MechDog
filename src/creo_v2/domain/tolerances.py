"""Plastic toy mating tolerance table, shrinkage constants, screw boss standards, and nominal snapping."""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, ConfigDict

from creo_v2.domain.models import MaterialProfile


class FitCategory(str, Enum):
    """Four standard plastic toy mechanical fit categories."""

    LOCATING_PIN = "locating_pin"
    PRESS_FIT_PIN = "press_fit_pin"
    MOVING_JOINT = "moving_joint"
    SHELL_LIP_GROOVE = "shell_lip_groove"


class ToleranceSpec(BaseModel):
    """Single-sided clearance/interference and anti-error design rules."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    category: FitCategory
    label: str
    radial_clearance_mm: tuple[float, float]
    default_radial_mm: float
    axial_clearance_mm: tuple[float, float]
    default_axial_mm: float
    chamfer_mm: tuple[float, float]
    design_notes: str


PLASTIC_TOLERANCE_TABLE: dict[FitCategory, ToleranceSpec] = {
    FitCategory.LOCATING_PIN: ToleranceSpec(
        category=FitCategory.LOCATING_PIN,
        label="普通定位插销 / 孔",
        radial_clearance_mm=(0.05, 0.08),
        default_radial_mm=0.06,
        axial_clearance_mm=(0.30, 0.50),
        default_axial_mm=0.40,
        chamfer_mm=(0.30, 0.50),
        design_notes="盲孔底轴向避空 0.3~0.5mm，销顶与孔口倒角 C0.3~C0.5。",
    ),
    FitCategory.PRESS_FIT_PIN: ToleranceSpec(
        category=FitCategory.PRESS_FIT_PIN,
        label="紧配 / 免螺丝插销",
        radial_clearance_mm=(-0.05, -0.02),
        default_radial_mm=-0.03,
        axial_clearance_mm=(0.30, 0.50),
        default_axial_mm=0.40,
        chamfer_mm=(0.30, 0.50),
        design_notes="优先采用 3~4 条 0.10~0.15mm 压筋 (Crush Ribs)，严禁全周死过盈撑裂薄壁。",
    ),
    FitCategory.MOVING_JOINT: ToleranceSpec(
        category=FitCategory.MOVING_JOINT,
        label="活动旋转关节 / 铰链",
        radial_clearance_mm=(0.08, 0.12),
        default_radial_mm=0.10,
        axial_clearance_mm=(0.10, 0.15),
        default_axial_mm=0.12,
        chamfer_mm=(0.20, 0.40),
        design_notes="轴向单边间隙 +0.10~+0.15mm，止位处需设物理限位挡块 (Hard Stop)。",
    ),
    FitCategory.SHELL_LIP_GROOVE: ToleranceSpec(
        category=FitCategory.SHELL_LIP_GROOVE,
        label="上下 / 左右壳止口",
        radial_clearance_mm=(0.05, 0.10),
        default_radial_mm=0.08,
        axial_clearance_mm=(0.15, 0.25),
        default_axial_mm=0.20,
        chamfer_mm=(0.20, 0.30),
        design_notes="止口轴向避空 0.15~0.25mm（外缘贴合不顶死），外观分型线加 0.2x0.2~0.3x0.3mm 美工线。",
    ),
}

MATERIAL_SHRINKAGE_PCT: dict[MaterialProfile, float] = {
    "ABS": 0.5,
    "POM": 2.0,
    "PP": 1.5,
    "PVC": 1.2,
    "PC": 0.6,
}

MATERIAL_DENSITY_G_CM3: dict[MaterialProfile, float] = {
    "ABS": 1.05,
    "POM": 1.41,
    "PP": 0.91,
    "PVC": 1.38,
    "PC": 1.20,
}


class ScrewBossStandard(BaseModel):
    """Self-tapping plastic screw boss nominal dimensions."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    screw_size: str
    pilot_hole_dia_mm: float
    outer_dia_mm: float
    min_engagement_mm: float


M_SCREW_BOSS_TABLE: dict[str, ScrewBossStandard] = {
    "M1.6": ScrewBossStandard(
        screw_size="M1.6", pilot_hole_dia_mm=1.25, outer_dia_mm=3.2, min_engagement_mm=3.5
    ),
    "M2.0": ScrewBossStandard(
        screw_size="M2.0", pilot_hole_dia_mm=1.60, outer_dia_mm=4.0, min_engagement_mm=4.5
    ),
    "M2.3": ScrewBossStandard(
        screw_size="M2.3", pilot_hole_dia_mm=1.85, outer_dia_mm=4.6, min_engagement_mm=5.0
    ),
    "M2.6": ScrewBossStandard(
        screw_size="M2.6", pilot_hole_dia_mm=2.10, outer_dia_mm=5.2, min_engagement_mm=5.5
    ),
    "M3.0": ScrewBossStandard(
        screw_size="M3.0", pilot_hole_dia_mm=2.45, outer_dia_mm=6.0, min_engagement_mm=6.5
    ),
}


def snap_to_nominal_mm(
    measured_mm: float,
    *,
    step_mm: float = 0.1,
    is_molded_sample: bool = True,
    snap_window_mm: float = 0.06,
) -> float:
    """Normalize a physical caliper reading from a molded sample to a 1:1 finished nominal dimension.

    Never applies mold shrinkage scaling (shrinkage belongs solely in the mold BOM).
    """
    if step_mm <= 0:
        raise ValueError("step_mm must be positive")
    if not is_molded_sample:
        return round(measured_mm, 3)
    nearest_half = round(measured_mm * 2.0) / 2.0
    if abs(measured_mm - nearest_half) <= snap_window_mm:
        return round(nearest_half, 3)
    snapped = round(measured_mm / step_mm) * step_mm
    return round(snapped, 3)
