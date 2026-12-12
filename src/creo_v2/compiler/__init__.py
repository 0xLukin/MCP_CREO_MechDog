"""Offline compiler facade (L2): DSL parse, selector/label checks, dual-route pre-check, and plastic macro lowering."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from creo_v2.compiler.dsl_parser import (
    KNOWN_OPS,
    CompiledOp,
    canonical_plan_json,
    parse_raw_ops,
    validate_and_normalize_ops,
)
from creo_v2.compiler.plastic_macros import LOWERABLE_MACROS, lower_plastic_macros
from creo_v2.compiler.plastic_process import (
    PlasticRoute,
    ProcessCheckFinding,
    ProcessCheckReport,
    check_plastic_process,
)
from creo_v2.domain.models import MaterialProfile, PartProfile, SurfaceFinish
from creo_v2.domain.reverse import SkeletonDocument


class CompiledPlan(BaseModel):
    """Fully validated & lowered offline modeling plan ready for native execution."""

    model_config = ConfigDict(extra="forbid")

    ops: list[CompiledOp]
    process_report: ProcessCheckReport
    warnings: list[str] = Field(default_factory=list)
    macros_lowered: int = 0

    def to_native_ops(self) -> list[dict[str, Any]]:
        """Convert compiled/lowered ops to wire-format dicts for v2_exec_plan."""
        out: list[dict[str, Any]] = []
        for item in self.ops:
            payload: dict[str, Any] = {"op": item.op, **item.params}
            if item.label is not None:
                payload["label"] = item.label
            out.append(payload)
        return out


def compile_model_plan(
    ops_input: list[dict[str, Any]] | str,
    *,
    part_profile: PartProfile = "thin_shell",
    material_profile: MaterialProfile = "ABS",
    surface_finish: SurfaceFinish = "spark_erode",
    create: bool = False,
    current_revision: int | None = None,
    existing_features: set[str] | None = None,
    skeleton: SkeletonDocument | None = None,
    lower_macros: bool = True,
) -> CompiledPlan:
    """Compile, run dual-route plastic pre-check, and lower Phase 2 macros offline."""
    compiled_ops = validate_and_normalize_ops(
        ops_input,
        current_revision=current_revision,
        existing_features=existing_features,
    )
    report = check_plastic_process(
        compiled_ops,
        part_profile=part_profile,
        material_profile=material_profile,
        surface_finish=surface_finish,
        create=create,
    )
    macro_warnings: list[str] = []
    macros_count = sum(1 for item in compiled_ops if item.op in LOWERABLE_MACROS)
    final_ops = compiled_ops
    if lower_macros and macros_count > 0:
        final_ops, macro_warnings = lower_plastic_macros(compiled_ops, skeleton=skeleton)
    return CompiledPlan(
        ops=final_ops,
        process_report=report,
        warnings=[w.message for w in report.warnings] + macro_warnings,
        macros_lowered=macros_count if lower_macros else 0,
    )


__all__ = [
    "KNOWN_OPS",
    "LOWERABLE_MACROS",
    "CompiledOp",
    "CompiledPlan",
    "PlasticRoute",
    "ProcessCheckFinding",
    "ProcessCheckReport",
    "canonical_plan_json",
    "check_plastic_process",
    "compile_model_plan",
    "lower_plastic_macros",
    "parse_raw_ops",
    "validate_and_normalize_ops",
]
