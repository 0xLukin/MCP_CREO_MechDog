"""Schemas for general feature operations. Each operation is validated before queuing."""

from __future__ import annotations

import hashlib  # noqa: F401
import math
import re  # noqa: F401
from pathlib import Path  # noqa: F401
from typing import Annotated, Any, Literal, Union  # noqa: F401

from pydantic import (
    BeforeValidator,  # noqa: F401
    Field,
    StrictBool,  # noqa: F401
    TypeAdapter,
    ValidationError,
    field_validator,  # noqa: F401
    model_validator,  # noqa: F401
)

from creo_mechdog import arc_reseat, assembly_constraints, geometry_selectors  # noqa: F401

# DEV-118 / T3.2: imports marked noqa are kept only as re-exports so
# `creo_mechdog.schema` keeps publishing every name it published before the
# sketch/pattern/solid domains moved out.
from creo_mechdog import region_selection as _region_selection  # noqa: F401
from creo_mechdog import sheetmetal as _sheetmetal  # noqa: F401
from creo_mechdog.flange_profile import FlangeProfile  # noqa: F401
from creo_mechdog.geometry_deviation import validate_tolerance_mm  # noqa: F401
from creo_mechdog.hole_standards import resolve_standard_hole, tip_cone_height_mm  # noqa: F401
from creo_mechdog.profile_diagnostics import (
    CLOSURE_TOLERANCE_MM,
    analyze_profile,
    arc_input_audit,
    validate_solid_profile,
)
from creo_mechdog.references import (
    PatternAxis,  # noqa: F401
    RevolveAxis,  # noqa: F401
    validate_datum_plane_axis,  # noqa: F401
    validate_datum_plane_reference_kind,  # noqa: F401
    validate_planar_reference,
    validate_sketch_plane_frame,
)
from creo_mechdog.rotation_admission import (
    ADMISSION_TOLERANCE,  # noqa: F401
    admission_status,  # noqa: F401
    tolerance_text,  # noqa: F401
    validate_tolerance,  # noqa: F401
)
from creo_mechdog.schema_base import Label, Point2, Point3, Positive, StrictModel  # noqa: F401
from creo_mechdog.schemas.assembly import (  # noqa: F401
    AssembleOp,
    AssemblyConstraint,
    AssemblyPatternOp,
    CheckInterferenceOp,
    ComponentConstraintsOp,
    ComponentPlacementOp,
    RemoveComponentOp,
    ReplaceComponentOp,
    SetMaterialOp,
)
from creo_mechdog.schemas.assertions import (  # noqa: F401
    AssertionBbox,
    Assertions,
)
from creo_mechdog.schemas.attributes import (  # noqa: F401
    DimensionsOp,
    DimensionValue,
    ParametersOp,
    RelationsOp,
    SketchDimensionsOp,
)
from creo_mechdog.schemas.datum_shell import (  # noqa: F401
    AxisOp,
    CsysOp,
    DatumPoint,
    PlaneOp,
    PointsOp,
    ShellOp,
)
from creo_mechdog.schemas.drawing import (  # noqa: F401
    DrawingDeleteOp,
    DrawingDimensionOp,
    DrawingModelOp,
    DrawingNoteOp,
    DrawingNoteUpdateOp,
    DrawingProjectionOp,
    DrawingSheetOp,
    DrawingTableCellOp,
    DrawingTableOp,
    DrawingViewOp,
    DrawingViewUpdateOp,
    NoteLines,
    ViewStyle,
)

# DEV-118 / T3.2: entity primitives now live in their own module; this module
# keeps re-exporting them so every existing import path keeps working.
from creo_mechdog.schemas.entities import (  # noqa: F401
    _ENTITY_ADAPTER,
    _LABEL_PATTERN,
    ARC_DEGENERATE_RADIUS_CHORD_RATIO,
    ARC_DEGENERATE_SAGITTA_MM,
    Arc,
    BSpline,
    Circle,
    Ellipse,
    Entity,
    EntityRef,
    Line,
    Offset,
    Polygon,
    Polyline,
    Rectangle,
    RoundedRectangle,
    SketchConstraint,
    SketchDimension,
    SketchRef,
    Slot,
    _circumcircle,
    _normalize_sketch_ref,
    _strict_arc_dir,
    arc_degenerate_audit,
    arc_direction_receipt,
    arc_endpoint_normalization,
    clamped_knots,
    normalized_entities,
)
from creo_mechdog.schemas.export_import import (  # noqa: F401
    IMPORT_GEOMETRY_SUFFIXES,
    JPEG_VIEW_ALIASES,
    ExportOp,
    ImportGeometryOp,
    JpegOptions,
    StlOptions,
    _stl_angle_control,
    _stl_chord_height,
    _validate_view_matrix,
)
from creo_mechdog.schemas.feature_ops import (  # noqa: F401
    FeatureStateOp,
    FeatureTarget,
    GenericFeatureOp,
    SimpleOp,
    _normalize_feature_target,
)
from creo_mechdog.schemas.pattern import (  # noqa: F401
    NON_SOLID_PATTERN_LEADER_OPS,
    AxisPatternOp,
    BodyPatternOp,
    CompositeCurveOp,
    CurveArrayExtrudeOp,
    CurvePatternOp,
    FeatureGroupOp,
    LinearPatternOp,
    MirrorOp,
    PatternOp,
    ReorderOp,
    validate_linear_pattern_leaders,
)
from creo_mechdog.schemas.query import (  # noqa: F401
    DumpTreeOp,
    MassPropertiesOp,
    UdfCreateOp,
    UdfInspectOp,
)
from creo_mechdog.schemas.recolor import (  # noqa: F401
    FAMILY_NAME_PATTERN,
    MAX_FAMILIES,
    MAX_MEMBERS_PER_FAMILY,
    MAX_MEMBERS_TOTAL,
    MEMBER_ID_MAX,
    SOURCE_MODEL_PATTERN,
    RecolorAssemblyOp,
    RecolorPartAssignment,
    RecolorPartOp,
    RecolorPartTarget,
    normalize_member_ref,
    validate_families,
    validate_family_name,
    validate_palette,
    validate_recolor_shape,
    validate_rgb,
)
from creo_mechdog.schemas.sheetmetal_ops import (  # noqa: F401
    FlangeMiterCuts,
    FlangeRelief,
    SheetmetalAttachedWallOp,
    SheetmetalBaseFlangeOp,
    SheetmetalBendOp,
    SheetmetalFlangeOp,
    SheetmetalFlangeProfileOp,
    SheetmetalPlanarWallOp,
    SheetmetalPlanarWallResizeOp,
    SheetmetalRipOp,
    SheetmetalSplitAreaOp,
    SheetmetalUnbendOp,
    SheetmetalWallOp,
)
from creo_mechdog.schemas.sketch import (  # noqa: F401
    ARC_RESEAT_DESCRIPTION,
    ENDPOINT_POLICY_DESCRIPTION,
    INTERNAL_SKETCH_RECEIPT_KEYS,
    MAX_ARC_RESEAT_DESCRIPTION,
    MAX_ENDPOINT_MOVE_DESCRIPTION,
    SKETCH_DIMENSIONING_DESCRIPTION,
    AirfoilProfile,
    AirfoilSketchOp,
    AirfoilStation,
    AirfoilUpdateOp,
    AirfoilValues,
    SketchGeometryOp,
    SketchOp,
    _closure_tolerance,
    _SketchWeldInput,
)
from creo_mechdog.schemas.solid import (  # noqa: F401
    REVOLVE_FULL_CIRCLE_CLAMP_DEG,
    BooleanOp,
    ChamferOp,
    CosmeticThreadOp,
    Counterbore,
    Countersink,
    DraftOp,
    ExtrudeOp,
    ExtrudeScope,
    HelicalSweepOp,
    HoleOp,
    LoftOp,
    RevolveOp,
    RibOp,
    RoundOp,
    SketchRegionSelector,
    StandardHoleSpec,
    SweepOp,
)
from creo_mechdog.schemas.surface import (  # noqa: F401
    FillOp,
    RedefineSolidifyBodyOp,
    SolidifyOp,
    SurfaceOffsetOp,
    ThickenOp,
)
from creo_mechdog.schemas.transform import (  # noqa: F401
    ROTATION_CONVENTION,
    ROTATION_FORMULA,
    AssemblyPose,
    GeometryTransformOp,
    RotationMatrix,
    TransformUpdateOp,
    _check_rotation,
    _rotation_matrix,
    _rotation_matrix_shape,
    equivalent_rotation_deg,
)
from creo_mechdog.sheetmetal import first_wall_section_problem
from creo_mechdog.sheetmetal_candidates import SheetmetalCornerReliefOp, SheetmetalQuiltFormOp
from creo_mechdog.surface_ops import (
    CurveFromPointsOp,
    CurveFromSurfaceUvOp,
    CurveTwoProjectionsOp,
    EdgeNearestOp,
    ProbePointsOp,
    ProjectCurveOp,
    QuiltMergeOp,
    SurfaceBoundaryFillOp,
    SurfaceCurvatureOp,
    SurfaceGroupMeasureOp,
    SurfaceLoftOp,
    SurfaceQualityInspectOp,
    SurfaceRoundOp,
    SurfaceTrimOp,
    quilt_reference_problem,  # noqa: F401
)
from creo_mechdog.validation_errors import operation_validation_error

Operation = Annotated[
    Union[
        FeatureGroupOp,
        ReorderOp,
        AxisPatternOp,
        LinearPatternOp,
        CurvePatternOp,
        CurveArrayExtrudeOp,
        BodyPatternOp,
        CompositeCurveOp,
        GeometryTransformOp,
        TransformUpdateOp,
        AirfoilSketchOp,
        AirfoilUpdateOp,
        SketchGeometryOp,
        UdfInspectOp,
        UdfCreateOp,
        SketchOp,
        ExtrudeOp,
        RevolveOp,
        HoleOp,
        RoundOp,
        ChamferOp,
        PlaneOp,
        AxisOp,
        ShellOp,
        DimensionsOp,
        SketchDimensionsOp,
        ParametersOp,
        RelationsOp,
        PatternOp,
        MirrorOp,
        SweepOp,
        HelicalSweepOp,
        CosmeticThreadOp,
        LoftOp,
        DraftOp,
        SheetmetalWallOp,
        SheetmetalPlanarWallOp,
        SheetmetalAttachedWallOp,
        SheetmetalBaseFlangeOp,
        SheetmetalPlanarWallResizeOp,
        SheetmetalFlangeOp,
        SheetmetalFlangeProfileOp,
        SheetmetalCornerReliefOp,
        SheetmetalQuiltFormOp,
        SheetmetalUnbendOp,
        SheetmetalBendOp,
        SheetmetalRipOp,
        SheetmetalSplitAreaOp,
        AssembleOp,
        AssemblyPatternOp,
        ReplaceComponentOp,
        CheckInterferenceOp,
        SetMaterialOp,
        ComponentPlacementOp,
        ComponentConstraintsOp,
        RemoveComponentOp,
        RecolorAssemblyOp,
        RecolorPartOp,
        FeatureStateOp,
        GenericFeatureOp,
        SimpleOp,
        ExportOp,
        ImportGeometryOp,
        DumpTreeOp,
        MassPropertiesOp,
        DrawingModelOp,
        DrawingSheetOp,
        DrawingViewOp,
        DrawingProjectionOp,
        DrawingViewUpdateOp,
        DrawingNoteOp,
        DrawingNoteUpdateOp,
        DrawingTableOp,
        DrawingTableCellOp,
        DrawingDimensionOp,
        DrawingDeleteOp,
        CsysOp,
        PointsOp,
        FillOp,
        ThickenOp,
        SurfaceOffsetOp,
        SolidifyOp,
        RedefineSolidifyBodyOp,
        SurfaceTrimOp,
        SurfaceLoftOp,
        SurfaceBoundaryFillOp,
        SurfaceRoundOp,
        SurfaceCurvatureOp,
        SurfaceQualityInspectOp,
        SurfaceGroupMeasureOp,
        EdgeNearestOp,
        ProbePointsOp,
        QuiltMergeOp,
        CurveFromPointsOp,
        CurveFromSurfaceUvOp,
        CurveTwoProjectionsOp,
        ProjectCurveOp,
        BooleanOp,
        RibOp,
    ],
    Field(discriminator="op"),
]
OPERATIONS = TypeAdapter(list[Operation])


def dump_plan_operations(operations) -> list[dict]:
    """Dump validated plan models so extrude omissions stay visible (W05).

    ExtrudeOp applies the 1 mm / blind defaults for execution, but the receipt
    must distinguish an omitted field from an explicit one, so a depth or
    depth_type the caller never set is dropped here. validate_operations
    re-applies the defaults and marks them in defaulted_fields.
    """
    dumped = []
    for op in operations:
        data = op.model_dump(exclude_none=True)
        provided = getattr(op, "model_fields_set", ())
        if data.get("op") == "extrude":
            for field in ("depth", "depth_type"):
                if field not in provided:
                    data.pop(field, None)
        elif data.get("op") == "chamfer":
            # BUG-174: ChamferOp excludes chamfer_type from the final native
            # payload, but dump_plan_operations feeds general.submit ->
            # validate_operations, which needs chamfer_type preserved so inline
            # d1_d2 and distance_angle plans are not rejected on re-validation.
            chamfer_type = getattr(op, "chamfer_type", None)
            if chamfer_type is not None and (
                "chamfer_type" in provided or chamfer_type != "equal_distance"
            ):
                data["chamfer_type"] = chamfer_type
        dumped.append(data)
    return dumped


def validate_operations(operations: list[dict]) -> list[dict]:
    if not 0 <= len(operations) <= 200:
        raise ValueError("A plan supports at most 200 operations")
    # W05: the model below applies the depth/depth_type defaults, which would
    # erase the difference between "omitted" and "explicitly 1 / blind". The
    # omission is therefore captured from the caller's dicts (dump_plan_operations
    # already removed the keys the plan entry never set) and marked on the
    # normalized operation for the native receipt.
    defaulted_extrude_fields: dict[int, list[str]] = {}
    for index, raw in enumerate(operations):
        if not isinstance(raw, dict) or raw.get("op") != "extrude":
            continue
        missing = [field for field in ("depth", "depth_type") if field not in raw]
        if missing:
            defaulted_extrude_fields[index] = missing
    try:
        result = OPERATIONS.validate_python(operations)
    except ValidationError as exc:
        raise operation_validation_error(
            exc, single_operation=len(operations) == 1, operations=operations
        ) from None
    labels = [x.label for x in result if hasattr(x, "label")]
    if len(labels) != len(set(labels)):
        raise ValueError("Feature labels must be unique within a plan")
    # BUG-242/#4: an explicit endpoint-fixed arc re-seat is applied to the
    # validated entities before serialization. The requested endpoints stay,
    # so the audit below still describes what the caller wrote; the receipt
    # records the centre/radius correction itself. A change above the caller's
    # bound refuses the plan before a job exists.
    arc_audits: dict[int, dict[str, Any]] = {}
    arc_reseat_receipts: dict[int, dict[str, Any]] = {}
    reseated_names: dict[int, set[str]] = {}
    for index, operation_model in enumerate(result):
        entities = getattr(operation_model, "entities", None)
        if not isinstance(entities, list):
            continue
        audit = arc_input_audit(
            entities,
            getattr(operation_model, "closure_tolerance_mm", None) or CLOSURE_TOLERANCE_MM,
        )
        if audit is not None:
            arc_audits[index] = audit
        if getattr(operation_model, "arc_reseat", "off") != "fit_endpoints":
            continue
        bound = getattr(operation_model, "max_arc_reseat_mm", None)
        receipt = arc_reseat.plan(entities, bound)
        if receipt["refused_count"]:
            first = receipt["refused"][0]
            shift = first.get("center_shift_mm")
            radius_change = first.get("radius_change_mm")
            direction = first.get("center_shift_direction_deg")
            measured = []
            if shift is not None:
                measured.append(f"centre shift {shift:.6f} mm")
            if direction is not None:
                measured.append(f"towards {direction:.1f} deg")
            if radius_change is not None:
                measured.append(f"radius change {radius_change:.6f} mm")
            detail = ", ".join(measured) if measured else "no measurable correction"
            raise ValueError(
                f"operations[{index}].arc_reseat: {first['entity']} cannot be re-seated within "
                f"the request ({first['reason']}: {detail}); max_arc_reseat_mm="
                f"{float(bound):g} refuses the plan before submission. Raise the bound "
                "explicitly to accept that movement, or correct the arc coordinates / supply "
                "three_points=[start, on_arc, end]."
            )
        arc_reseat_receipts[index] = receipt
        if receipt["applied"]:
            arc_reseat.write(entities, receipt)
            reseated_names[index] = {
                entry["entity"] for entry in receipt.get("arcs") or [] if entry.get("applicable")
            }
    dumped = [x.model_dump(exclude_none=True) for x in result]
    for index, receipt in arc_reseat_receipts.items():
        dumped[index]["arc_reseat_receipt"] = receipt
    for index, audit in arc_audits.items():
        dumped[index]["arc_input_audit"] = audit
    from creo_mechdog.sketch_primitives import expand_plan_sketch_primitives

    dumped = expand_plan_sketch_primitives(dumped)
    for index, missing in defaulted_extrude_fields.items():
        dumped[index]["defaulted_fields"] = missing
    # BUG-241: the arc normaliser can move a requested endpoint onto the
    # declared circle. Publish that move on the operation instead of leaving it
    # silent, so the endpoint policy can follow the point that is really built.
    # BUG-242/#4: an arc already re-seated onto both requested endpoints is
    # skipped; its correction is the arc_reseat receipt, not an endpoint move.
    for index, operation in enumerate(dumped):
        entities = getattr(result[index], "entities", None)
        if not isinstance(entities, list):
            continue
        degenerate_warnings, degenerate_fallbacks = arc_degenerate_audit(entities)
        if degenerate_fallbacks:
            fallback_by_name = {item["entity"]: item for item in degenerate_fallbacks}
            new_entities = []
            for raw_ent in operation.get("entities") or []:
                fb = fallback_by_name.get(raw_ent.get("name"))
                if fb is not None and raw_ent.get("type") == "arc":
                    line_ent: dict[str, Any] = {
                        "type": "line",
                        "name": raw_ent["name"],
                        "start": fb["start"],
                        "end": fb["end"],
                    }
                    if raw_ent.get("construction"):
                        line_ent["construction"] = True
                    new_entities.append(line_ent)
                else:
                    new_entities.append(raw_ent)
            operation["entities"] = new_entities
            operation["arc_degenerate_fallback"] = degenerate_fallbacks
        if degenerate_warnings:
            operation["arc_degenerate"] = degenerate_warnings
        dir_receipt = arc_direction_receipt(entities)
        if dir_receipt:
            operation["arc_direction_resolved"] = dir_receipt
        # FEAT-148: surface >180 deg major-arc sweeps and self-intersecting sketch
        # profiles as explicit top-level warnings instead of burying them in
        # arc_direction_resolved or deferring failure to revolve/extrude.
        sketch_warnings: list[dict[str, Any]] = []
        for entry in dir_receipt:
            sweep_deg = float(entry.get("sweep_deg") or 0.0)
            if sweep_deg > 180.0 + 1e-6:
                arc_dir = int(entry.get("dir", 1))
                sketch_warnings.append(
                    {
                        "code": "ARC_MAJOR_SWEEP",
                        "op_index": index,
                        "label": operation.get("label"),
                        "entity": entry["entity"],
                        "sweep_deg": entry["sweep_deg"],
                        "dir": arc_dir,
                        "message": (
                            f"Arc '{entry['entity']}' sweeps {sweep_deg:.2f} deg (> 180 deg, "
                            f"dir={arc_dir}). Major arcs are valid, but if a minor arc was "
                            f"intended flip dir to {-arc_dir}."
                        ),
                    }
                )
        try:
            analysis = analyze_profile(operation.get("entities") or [])
            si_bucket = (analysis.get("categories") or {}).get("self_intersecting") or {}
            si_items = si_bucket.get("items") if isinstance(si_bucket, dict) else si_bucket
            si_count = (
                int(si_bucket.get("count") or 0)
                if isinstance(si_bucket, dict)
                else len(si_items or [])
            )
            if si_count > 0 and isinstance(si_items, list):
                sample_names = [
                    "+".join(str(n) for n in (item.get("entities") or []))
                    for item in si_items[:5]
                    if isinstance(item, dict)
                ]
                sketch_warnings.append(
                    {
                        "code": "SKETCH_SELF_INTERSECTION",
                        "op_index": index,
                        "label": operation.get("label"),
                        "count": si_count,
                        "entities": sample_names,
                        "message": (
                            f"Sketch '{operation.get('label')}' has {si_count} "
                            f"self-intersection(s) ({', '.join(sample_names)}); check arc "
                            "directions or overlapping segments before solid extrude/revolve."
                        ),
                    }
                )
        except Exception:  # noqa: BLE001 - diagnostic warning must never block valid sketches
            pass
        if sketch_warnings:
            operation["sketch_warnings"] = sketch_warnings
        skip = set(reseated_names.get(index) or ()) | {
            item["entity"] for item in degenerate_fallbacks
        }
        record = arc_endpoint_normalization(entities, skip_names=skip or None)
        if record is not None and record["max_move_mm"] > 0.0:
            operation["arc_endpoint_normalization"] = record
    for index, operation in enumerate(dumped):
        if operation.get("op") != "extrude":
            continue
        scope = operation.get("scope")
        if scope is None:
            continue
        if operation.get("mode") != "cut":
            raise ValueError(f"operations[{index}].scope: scope applies only to extrude cuts")
        if not isinstance(scope, dict) or set(scope) != {"kind", "body_ids"} or scope.get("kind") != "bodies":
            raise ValueError(f"operations[{index}].scope: scope requires kind='bodies' and body_ids list")
        bids = scope.get("body_ids")
        if not isinstance(bids, list) or not bids or len(bids) > 100 or len(set(bids)) != len(bids):
            raise ValueError(f"operations[{index}].scope: invalid or duplicate body_ids")
        if any(type(v) is not int or (v != -5778 and not (1 <= v <= (1 << 31) - 1)) for v in bids):
            raise ValueError(f"operations[{index}].scope: invalid body ID")
        if operation.get("new_body") is True:
            raise ValueError(f"operations[{index}].scope: scope cannot be combined with new_body")
    validate_linear_pattern_leaders(dumped)

    def finite(x):
        if isinstance(x, float) and not math.isfinite(x):
            raise ValueError("All numeric values must be finite")
        if isinstance(x, list):
            for v in x:
                finite(v)
        if isinstance(x, dict):
            for v in x.values():
                finite(v)

    finite(dumped)
    for index, operation in enumerate(dumped):
        if operation["op"] in ("sketch", "airfoil_sketch") and isinstance(operation["plane"], dict):
            validate_sketch_plane_frame(operation["plane"], f"operations[{index}].plane")
    # FEAT-052: recolor_assembly paints only components that already exist
    # before the plan runs; a label this same plan creates with
    # assemble_component is refused instead of silently matching the
    # component once the plan has built it.
    plan_components = {op["label"] for op in dumped if op["op"] == "assemble_component"}
    for index, operation in enumerate(dumped):
        if operation["op"] != "recolor_assembly":
            continue
        members = [ref for refs in (operation.get("families") or {}).values() for ref in refs]
        offenders = sorted({ref for ref in members if ref in plan_components})
        if offenders:
            raise ValueError(
                f"operations[{index}]: recolor_assembly only selects components that already "
                "exist before the plan runs; these labels are created by assemble_component "
                f"operations inside the same plan: {offenders}"
            )

    # FEAT-053: a through_points reference names datum_points feature labels
    # created earlier in this same plan. Each producer must be a single-point
    # datum_points operation; a plan cannot forward-reference features that do
    # not exist yet when the plane runs, and it never guesses a point out of a
    # multi-point feature.
    producers: dict[str, tuple[int, str, int]] = {}
    for index, operation in enumerate(dumped):
        label = operation.get("label")
        if isinstance(label, str):
            point_count = len(operation["points"]) if operation["op"] == "datum_points" else -1
            producers[label] = (index, operation["op"], point_count)
    for index, operation in enumerate(dumped):
        if operation["op"] != "datum_plane":
            continue
        reference = operation.get("reference") or {}
        if not isinstance(reference, dict) or reference.get("kind") != "through_points":
            continue
        for slot, label in enumerate(reference.get("points") or []):
            where = f"operations[{index}].reference.points[{slot}]"
            entry = producers.get(label)
            if entry is None:
                raise ValueError(
                    f"{where}: through_points label '{label}': this plan does not create it "
                    "(must be created by a single-point datum_points operation earlier in the same "
                    "plan; multi-point datum_points operations do not expose per-point labels)"
                )
            producer_index, producer_op, point_count = entry
            if producer_index == index:
                raise ValueError(
                    f"{where}: through_points label '{label}' is the plane's own label; "
                    "the three points must be created earlier in the same plan"
                )
            if producer_index > index:
                raise ValueError(
                    f"{where}: through_points label '{label}' is created later in this "
                    f"plan (operations[{producer_index}]); the three points must exist "
                    "before the datum_plane runs"
                )
            if producer_op != "datum_points":
                raise ValueError(
                    f"{where}: through_points label '{label}' is created by "
                    f"operations[{producer_index}] (op '{producer_op}'); through_points "
                    "requires a datum_points feature"
                )
            if point_count != 1:
                raise ValueError(
                    f"{where}: datum_points label '{label}' defines {point_count} points; "
                    "through_points requires a single-point datum_points feature"
                )

    # FEAT-065/M3: a surface_loft convergence point named by label must, when
    # this same plan creates it, be an earlier single-point datum_points
    # feature. A label from an earlier plan is checked by the native resolver.
    for index, operation in enumerate(dumped):
        if operation["op"] != "surface_loft":
            continue
        for slot, value in enumerate(operation.get("sections") or []):
            if not isinstance(value, dict) or value.get("kind") != "datum_point_feature":
                continue
            entry = producers.get(value.get("label"))
            if entry is None:
                continue
            where = f"operations[{index}].sections[{slot}]"
            producer_index, producer_op, point_count = entry
            if producer_index >= index:
                raise ValueError(
                    f"{where}: convergence point label '{value['label']}' is created by "
                    f"operations[{producer_index}], not before the surface_loft; create the "
                    "point earlier in the plan"
                )
            if producer_op != "datum_points" or point_count != 1:
                raise ValueError(
                    f"{where}: convergence point label '{value['label']}' is created by "
                    f"operations[{producer_index}] (op '{producer_op}'"
                    + (f", {point_count} points" if producer_op == "datum_points" else "")
                    + "); a convergence end needs a single-point datum_points feature"
                )

    # BUG-115: a thicken that names the quilt_feature of a surface_trim fails on
    # hardware 3/3 with ProFeatureGeomitemVisit(PRO_QUILT) = -4 when the trim's
    # own target quilt is also created in that same plan: the fresh chain
    # fill -> trim -> thicken has not regenerated yet when thicken visits it.
    # The proven working projected_dependency route trims an older quilt, so the
    # guard only refuses the all-new same-plan chain. Refuse before a job exists
    # and give an executable alternative instead of relaying the raw -4.
    quilt_producers = {
        operation["label"]: index
        for index, operation in enumerate(dumped)
        if operation["op"] in ("surface_fill", "surface_trim")
        and isinstance(operation.get("label"), str)
    }
    for index, operation in enumerate(dumped):
        if operation["op"] != "thicken":
            continue
        reference = operation.get("reference") or {}
        if not isinstance(reference, dict) or reference.get("kind") != "quilt_feature":
            continue
        label = reference.get("label")
        trim_index = quilt_producers.get(label)
        if trim_index is None or trim_index >= index:
            continue
        trim = dumped[trim_index]
        if trim["op"] != "surface_trim":
            continue
        target = trim.get("target") or {}
        target_label = target.get("label") if isinstance(target, dict) else None
        target_index = quilt_producers.get(target_label)
        if (
            target.get("kind") != "quilt_feature"
            or target_index is None
            or target_index >= trim_index
        ):
            continue
        raise ValueError(
            f"operations[{index}].reference: thicken names quilt_feature '{label}' from "
            f"operations[{trim_index}], whose own target quilt '{target_label}' is created in "
            f"operations[{target_index}] of the same plan; Creo returns "
            "ProFeatureGeomitemVisit(PRO_QUILT) -4 before the fresh trim chain regenerates "
            "(BUG-115). Submit fill/trim first, then submit thicken in a second plan referencing "
            "the existing quilt feature, or pass an explicit {kind:'quilt',id:N} read back from "
            "creo_inspect_model."
        )

    def references(x, path: str):
        if isinstance(x, list):
            for index, v in enumerate(x):
                references(v, f"{path}[{index}]")
        if isinstance(x, dict):
            if "kind" in x:
                k = x["kind"]
                if k in ("surface", "edge", "axis", "curve", "dimension", "csys", "point", "quilt"):
                    if type(x.get("id")) is not int or x["id"] < 0:
                        raise ValueError("Model item reference requires a nonnegative integer id")
                elif k == "feature":
                    if ("label" in x) == ("id" in x):
                        raise ValueError("Feature reference requires one label or id")
                elif k in (
                    "datum_feature",
                    "datum_axis_feature",
                    "sketch_curves",
                    "quilt_feature",
                    "datum_csys_feature",
                    "datum_point_feature",
                ):
                    if not isinstance(x.get("label"), str):
                        raise ValueError("Datum reference requires a label")
                elif k in ("plane", "datum_plane"):
                    validate_planar_reference(x, path)
                elif k == "through_points":
                    # FEAT-053: the three-point datum_plane reference. Its shape
                    # is validated by PlaneOp and its producers by the plan-level
                    # check below; nothing else accepts this kind.
                    pass
                elif k == "sketch_points":
                    # DEV-100 (§8): two 2D points in the revolve sketch frame.
                    # Validated by RevolveAxis / normalize_revolve_axis.
                    pass
                elif k == "edge_geometry":
                    # R10: a flange attachment edge named by its two current
                    # endpoints. Shape and bounds are enforced by
                    # SheetmetalFlangeOp.edge_is_a_current_reference; every other
                    # operation rejects the kind in its own field validator.
                    pass
                elif k == geometry_selectors.GEOMETRY_SELECTOR_KIND:
                    geometry_selectors.validate_geometry_selector(x, path)
                elif k == geometry_selectors.SEMANTIC_REF_KIND:
                    geometry_selectors.validate_semantic_ref(x, path)
                elif k == geometry_selectors.EDGE_FILTER_KIND:
                    geometry_selectors.validate_edge_filter(x, path)
                elif k in ("cylinder", "surface_filter"):
                    # FEAT-145: geometric multi-face selectors for shell.remove_surfaces
                    # (automatically captures split half-cylinders in Creo).
                    if ".remove_surfaces[" not in path:
                        raise ValueError(
                            f"{path}: reference kind '{k}' is only supported in "
                            "shell.remove_surfaces"
                        )
                    if "radius_mm" in x and x["radius_mm"] is not None:
                        r = x["radius_mm"]
                        if isinstance(r, bool) or not isinstance(r, (int, float)) or float(r) <= 0:
                            raise ValueError(f"{path}.radius_mm must be a positive number")
                    for vec_key in ("axis", "normal", "origin_mm"):
                        if vec_key in x and x[vec_key] is not None:
                            v = x[vec_key]
                            if (
                                not isinstance(v, list)
                                or len(v) != 3
                                or any(
                                    isinstance(c, bool) or not isinstance(c, (int, float))
                                    for c in v
                                )
                            ):
                                raise ValueError(f"{path}.{vec_key} must be a [x, y, z] vector")
                elif k == "bodies":
                    # B4/F08: scope.kind names a body set, not a model reference.
                    # f08_contract owns its shape (kind + body_ids) and the
                    # plan-level check above already rejected invalid scopes.
                    pass
                elif k not in ("body", "part", "default_csys", "feature_face", "point_on_face"):
                    if k in ("circular_edge", "arc_edge", "straight_edge"):
                        raise ValueError(
                            f"Unsupported model reference kind: {k}; use "
                            '{"kind": "geometry_selector", "target": "edge", "center_mm": [x,y,z], '
                            '"radius_mm": R, "tolerance_mm": 0.05} for one circular edge, or '
                            '{"kind": "edge_filter", "curve_type": "circle", '
                            '"circle_radius_mm": R, "merge_same_circle": true} for batch edge '
                            "selection in round/chamfer"
                        )
                    if k in ("planar_surface", "cylindrical_surface"):
                        raise ValueError(
                            f"Unsupported model reference kind: {k}; use "
                            '{"kind": "geometry_selector", "target": "surface", ...} or '
                            '{"kind": "semantic_ref", "target": "surface", ...}'
                        )
                    raise ValueError(f"Unsupported model reference kind: {k}")
            for key, v in x.items():
                references(v, f"{path}.{key}")

    def coaxial_outside_constraints(value: Any, path: str) -> None:
        # BUG-132: coaxial='any' relaxes a constraint's cylinder choice. Any
        # other operation must name one face; only component_constraints and an
        # assemble_component constraint list may carry it.
        if isinstance(value, dict):
            if (
                value.get("kind") == geometry_selectors.GEOMETRY_SELECTOR_KIND
                and value.get("coaxial") is not None
            ):
                raise ValueError(
                    f"{path}: coaxial is only valid on a component_constraints "
                    "insert/concentric reference"
                )
            for key, item in value.items():
                coaxial_outside_constraints(item, f"{path}.{key}")
        elif isinstance(value, list):
            for position, item in enumerate(value):
                coaxial_outside_constraints(item, f"{path}[{position}]")

    for index, operation in enumerate(dumped):
        if operation["op"] not in ("component_constraints", "assemble_component"):
            coaxial_outside_constraints(operation, f"operations[{index}]")
    # BUG-275 / FEAT-152: validate hole reference slot shapes offline with exact slot name.
    accepted_hole_placement = (
        "{kind:'surface', id:N}, {kind:'feature_face', feature:'<prior_label>', "
        "face:'top'|'bottom'|'front'|'back'|'left'|'right'}, "
        "{kind:'point_on_face', point_mm:[x,y,z], normal?:[nx,ny,nz]}, "
        "{kind:'plane', normal:[nx,ny,nz], offset:D}, {kind:'datum_plane', axis:'x'|'y'|'z'}, "
        "or {kind:'semantic_ref', target:'surface', ...}"
    )
    for idx, op_dict in enumerate(dumped):
        if op_dict.get("op") != "hole":
            continue
        pl = op_dict.get("placement")
        if (
            not isinstance(pl, dict)
            or not isinstance(pl.get("kind"), str)
            or not pl["kind"].strip()
        ):
            got = sorted(pl.keys()) if isinstance(pl, dict) else type(pl).__name__
            raise ValueError(
                f"operations[{idx}].placement: hole.placement requires a {{kind:...}} selection "
                f"object (got {got}); accepted forms: {accepted_hole_placement}"
            )
        pkind = pl["kind"]
        if pkind == "point_on_face":
            pt = pl.get("point_mm")
            if (
                not isinstance(pt, list)
                or len(pt) != 3
                or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in pt)
            ):
                raise ValueError(
                    f"operations[{idx}].placement: hole.placement with kind='point_on_face' "
                    "requires point_mm:[x,y,z]"
                )
        elif pkind == "feature_face":
            if "feature" not in pl:
                raise ValueError(
                    f"operations[{idx}].placement: hole.placement with kind='feature_face' "
                    "requires 'feature' (prior label or id)"
                )
            if "face" in pl and pl["face"] not in (
                "top",
                "bottom",
                "front",
                "back",
                "left",
                "right",
            ):
                raise ValueError(
                    f"operations[{idx}].placement: hole.placement.face must be one of "
                    "top|bottom|front|back|left|right"
                )
        r1 = op_dict.get("reference1")
        r2 = op_dict.get("reference2")
        for slot_name, ref_obj in (("reference1", r1), ("reference2", r2)):
            if ref_obj is None:
                if pkind == "point_on_face" and r1 is None and r2 is None:
                    continue
                raise ValueError(
                    f"operations[{idx}].{slot_name}: hole.{slot_name} is required unless "
                    "placement uses kind='point_on_face' (omitting both reference1 and reference2)"
                )
            if (
                not isinstance(ref_obj, dict)
                or not isinstance(ref_obj.get("kind"), str)
                or not ref_obj["kind"].strip()
            ):
                got = (
                    sorted(ref_obj.keys()) if isinstance(ref_obj, dict) else type(ref_obj).__name__
                )
                raise ValueError(
                    f"operations[{idx}].{slot_name}: hole.{slot_name} requires a {{kind:...}} "
                    f"selection object (got {got}); accepted forms: {{kind:'datum_plane', axis:'x'|'y'|'z'}}, "
                    "{kind:'datum_feature', label:'...'}, {kind:'surface', id:N}, or {kind:'edge', id:N}"
                )
    references([op for op in dumped if not op["op"].startswith("drawing_")], "operations")
    sketches = {
        op["label"]: op
        for op in dumped
        if op["op"] == "sketch" and isinstance(op.get("entities"), list)
    }
    for index, operation in enumerate(dumped):
        # A solid extrude/revolve consumes the sketch section as one profile;
        # thin features may legitimately use open chains. Only same-plan sketch
        # definitions are visible here, so references to earlier jobs stay with
        # the native solver.
        if (
            operation["op"] in ("extrude", "revolve")
            and isinstance(operation.get("sketch"), str)
            and operation.get("mode") != "surface"
            and operation.get("thin") is None
        ):
            source = sketches.get(operation["sketch"])
            if source:
                entities_to_check = source["entities"]
                want_snap = bool(source.get("snap_endpoints"))
                policy = source.get("endpoint_policy", "report")
                want_weld = policy == "weld"
                max_move = source.get("max_endpoint_move_mm")
                # BUG-272: match endpoint_welding.prepare_operations() micro_default
                # so an inline sketch + extrude/revolve inside creo_execute_plan
                # applies the same sub-micrometre auto-snap preview as standalone
                # creo_create_sketch.
                want_micro_default = (not want_snap) and policy == "report" and max_move is None
                if want_snap or want_weld or want_micro_default:
                    from creo_mechdog import endpoint_welding

                    preview_tol = source.get("closure_tolerance_mm")
                    if want_micro_default:
                        # Sub-micrometre rounding gaps (e.g. 1.75e-7 mm) are
                        # auto-closed by python_default_microgap while keeping
                        # wider near_tolerance seams (>=1e-6 mm) rejected under
                        # endpoint_policy='report'.
                        preview_max_move: float | None = 5e-7
                        preview_tol_eff = 5e-7
                    else:
                        preview_max_move = max_move
                        if preview_tol is None and isinstance(max_move, (int, float)):
                            preview_tol = max(CLOSURE_TOLERANCE_MM, 2.0 * float(max_move))
                        preview_tol_eff = preview_tol
                    preview = endpoint_welding.prepare_endpoint_weld(
                        source["entities"],
                        policy=policy,
                        max_move_mm=preview_max_move,
                        snap=True,
                        cluster_tolerance_mm=preview_tol_eff,
                    )
                    snapped = preview.get("_snapped_entities")
                    snap_failed = bool((preview.get("snap") or {}).get("failure_reason"))
                    if isinstance(snapped, list) and not snap_failed:
                        if want_snap or want_micro_default:
                            entities_to_check = snapped
                        else:
                            # BUG-251: endpoint_policy='weld' without snap_endpoints
                            # handles line-line (native) and line-arc (Python), while
                            # arc-arc seams still require explicit snap_endpoints=true.
                            entity_types = {
                                str(e.get("name") or f"{e.get('type')}_{i}"): e.get("type")
                                for i, e in enumerate(source["entities"])
                                if isinstance(e, dict)
                            }
                            has_arc_arc = any(
                                entity_types.get(p.get("entity_a")) == "arc"
                                and entity_types.get(p.get("entity_b")) == "arc"
                                for p in (preview.get("pairs") or [])
                            )
                            if not has_arc_arc:
                                entities_to_check = snapped
                try:
                    validate_solid_profile(
                        entities_to_check,
                        source.get("dimensioning", "auto"),
                        operation["op"],
                        source.get("closure_tolerance_mm") or CLOSURE_TOLERANCE_MM,
                        arc_audit=source.get("arc_input_audit"),
                    )
                except ValueError as error:
                    lbl = operation.get("label")
                    suffix = f" [label={lbl!r}]" if isinstance(lbl, str) and lbl else ""
                    raise ValueError(f"operations[{index}]: {error}{suffix}") from error
        # BUG-250: thin extrude with open contours supports a single continuous
        # open chain per sketch. Reject multi-chain open sketches before dispatch
        # instead of letting Creo fail with a misleading "not a closed profile".
        if (
            operation["op"] == "extrude"
            and isinstance(operation.get("sketch"), str)
            and operation.get("mode") != "surface"
            and operation.get("thin") is not None
        ):
            source = sketches.get(operation["sketch"])
            if source and not source.get("dimensions") and not source.get("constraints"):
                thin_report = analyze_profile(
                    source["entities"],
                    source.get("closure_tolerance_mm") or CLOSURE_TOLERANCE_MM,
                )
                if (
                    thin_report.get("analysis") == "complete"
                    and thin_report.get("open_contour_count", 0) > 1
                ):
                    raise ValueError(
                        f"operations[{index}]: THIN_MULTIPLE_OPEN_CONTOURS: Thin extrude with "
                        "open contours requires a single continuous open chain per sketch "
                        f"(detected {thin_report['open_contour_count']} open contours in sketch "
                        f"'{operation['sketch']}'). Split each disconnected chain into its own "
                        "sketch and thin extrude operation."
                    )
        # DEV-051 T03 / BUG-032: the sheetmetal first wall is defined by one open
        # straight line only. A section from an earlier job is enforced by the
        # native operation; a same-plan section is rejected before modelling.
        if operation["op"] == "sheetmetal_wall" and isinstance(operation.get("sketch"), str):
            source = sketches.get(operation["sketch"])
            if source:
                problem = first_wall_section_problem(source["entities"])
                if problem:
                    raise ValueError(f"operations[{index}]: {problem}")
    from creo_mechdog.sketch_primitives import expand_plan_helical_sweeps

    return expand_plan_helical_sweeps(dumped)
