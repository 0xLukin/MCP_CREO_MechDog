"""Injection-molding DFM rule constants and result models (zero I/O)."""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, ConfigDict, Field

from creo_v2.domain.models import SurfaceFinish

SURFACE_FINISH_MIN_DRAFT_DEG: dict[SurfaceFinish, float] = {
    "polish": 0.5,
    "spark_erode": 1.0,
    "texture_fine": 1.5,
    "texture_heavy": 2.5,
}

SHUTOFF_MIN_DRAFT_DEG: float = 3.0
SHUTOFF_RECOMMENDED_DRAFT_DEG: float = 5.0

MIN_WALL_MM: float = 0.8
MAX_WALL_RATIO_HOTSPOT: float = 1.5
MIN_STEEL_GAP_MM: float = 0.8
MAX_SLOT_ASPECT_RATIO: float = 5.0
OUTER_FILLET_CLEARANCE_MM: float = 0.3

RIB_THICKNESS_RATIO_MIN: float = 0.5
RIB_THICKNESS_RATIO_MAX: float = 0.6
RIB_TOP_MIN_MM: float = 0.4
MAX_RIB_HEIGHT_RATIO: float = 3.0

BOSS_WALL_RATIO_MAX: float = 0.7
SNAP_FIT_MAX_STRAIN_ABS: float = 0.035

INTENT_INTERFERENCE_MAX_MM3: float = 0.15
MOVING_JOINT_MIN_CLEARANCE_MM: float = 0.08
ABSOLUTE_ACCURACY_MM: float = 0.001

SLA_MAX_CHORD_HEIGHT_MM: float = 0.015
SLA_MAX_ANGLE_CONTROL_DEG: float = 0.5
ROUNDTRIP_MAX_VOLUME_ERROR_PCT: float = 0.1


class DfmSeverity(str, Enum):
    PASS = "PASS"
    WARNING = "WARNING"
    FAIL = "FAIL"


class InterferenceVerdict(str, Enum):
    PASS = "PASS"
    PASS_WITH_INTENT = "PASS_WITH_INTENT"
    FAIL = "FAIL"


class MoldComplexityEstimate(BaseModel):
    """Structured mold complexity counters emitted by DFM checks."""

    model_config = ConfigDict(extra="forbid")

    sliders: int = 0
    lifters: int = 0
    dead_undercut_faces: int = 0
    thin_wall_zones: int = 0
    hotspot_zones: int = 0
    thin_steel_zones: int = 0
    shutoff_violations: int = 0


class DfmFinding(BaseModel):
    """Single actionable DFM finding with an optional Selector v2 anchor."""

    model_config = ConfigDict(extra="forbid")

    category: str
    severity: DfmSeverity
    message: str
    measured_value: float | None = None
    limit_value: float | None = None
    anchor_point: tuple[float, float, float] | None = None
    selector_hint: dict[str, object] = Field(default_factory=dict)
