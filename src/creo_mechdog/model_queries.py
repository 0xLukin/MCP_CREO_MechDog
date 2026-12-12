"""Bounded saved-model queries; partial pages never pretend to be full snapshots."""

from __future__ import annotations

import base64
import hashlib
import json
import math
from collections.abc import Callable
from typing import Any


def is_cut_scope_body_id(value: Any) -> bool:
    """Check positive 32-bit body ID or Creo initial body ID (-5778)."""
    return type(value) is int and (value == -5778 or 1 <= value <= ((1 << 31) - 1))

RESPONSE_BUDGET = 32 * 1024
NEAR_SKIPPED_EDGE_ID_LIMIT = 512
_EDGE_NEAR_POLYLINES = "edge_near_polylines"
COUNT_KEYS = ("features", "surfaces", "edges", "quilts", "bodies", "components")
# BUG-014 (0.49.0 feedback): an assembly's inspection carries empty part-level
# arrays because those counts describe a single solid body, not the assembly.
# Reporting len([]) as 0 presents "not measured / not applicable" as a
# measured zero, contradicting has_solid and total_surface_area_mm2.
ASSEMBLY_NOT_APPLICABLE_COUNT_KEYS = ("surfaces", "edges", "quilts", "bodies")
# BUG-040: counts.bodies is the number of body *objects* (records), which
# includes non-active records that hold no material. The native body_counts
# block carries the separated numbers; it is projected only when present, and
# unknown values stay null instead of being recomputed from the records here.
BODY_COUNT_KEYS = ("objects", "records", "active", "with_material", "without_material")
SECTIONS = (
    "features",
    "dimensions",
    "surfaces",
    "edges",
    "quilts",
    "bodies",
    "datum_planes",
    "datum_axes",
    "parameters",
    "aliases",
    "components",
    "component_bounds",
    "component_cylindrical_axes",
    "feature_geometry",
    "sketch_dimensions",
    "sheets",
    "views",
    "notes",
    "tables",
    "models",
    "shown_dimensions",
    "metadata",
)


def serialized_size(value: Any) -> int:
    # Include indentation and ASCII escaping used by MCP text renderers.
    return len(json.dumps(value, ensure_ascii=True, indent=2).encode("utf-8"))


def summary_of_model(model: dict[str, Any]) -> dict[str, Any]:
    # Deferred import: inspection_refs reads this module for the summary shape.
    from creo_mechdog.inspection_refs import summary_of

    summary = qualify_bounding_box(summary_of(model))
    if model.get("model_type") == "assembly" or summary.get("model_type") == "assembly":
        summary = {**summary, "model_type": "assembly"}
    return normalize_summary(summary)


def full_inspection_of_model(model: dict[str, Any]) -> dict[str, Any]:
    """Adopted models may carry a controlled reference instead of an inline
    payload (BUG-076); both resolve here, tampered references refuse."""
    from creo_mechdog.inspection_refs import full_inspection

    return qualify_bounding_box(full_inspection(model) or {})


def qualify_bounding_box(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Expose historical regeneration outlines under their own name in read views."""
    if snapshot.get("bounding_box_mm") is None or "bounding_box_source" in snapshot:
        return snapshot
    return {
        **snapshot,
        "bounding_box_mm": None,
        "bounding_box_source": "legacy_regeneration_outline",
        "bounding_box_status": {
            "state": "unavailable",
            "reason": "legacy_snapshot",
            "refresh_hint": (
                "Call creo_refresh_model(model_id=..., write_back_snapshot=true) or save a new "
                "revision to obtain tessellated bounding_box_mm (inward within "
                "method_error_bound_mm relative to legacy_regeneration_outline_mm)."
            ),
        },
        "legacy_regeneration_outline_mm": snapshot["bounding_box_mm"],
    }


def body_counts(value: Any) -> dict[str, Any] | None:
    # None means "not reported" (an assembly, or a pre-T08B result). A single
    # None means the native side could not query that number. Nothing is
    # derived from the records here: that would silently reintroduce the
    # two-meanings-in-one-field defect this block exists to remove.
    if not isinstance(value, dict):
        return None
    counts: dict[str, Any] = {}
    for key in BODY_COUNT_KEYS:
        item = value.get(key)
        counts[key] = item if type(item) is int and item >= 0 else None
    meaning = value.get("counts_meaning")
    if isinstance(meaning, dict):
        counts["counts_meaning"] = {
            key: text
            for key, text in meaning.items()
            if isinstance(key, str) and isinstance(text, str)
        }
    return counts


COUNTS_CONVENTION = (
    "Creo reports full cylindrical faces as 2 half-cylinders and full circular edges as 2 "
    "semicircular arcs (plus seam edges). merged_counts groups coaxial split cylindrical faces "
    "and co-circular split circular edges into logical counts."
)

#: BUG-240: the rules ``merged_counts`` actually applies, published next to the
#: counts. A cross-software comparison had to guess what was merged and what was
#: left alone; the tolerances below are the ones the grouping code uses.
TOPOLOGY_NORMALIZATION_RULES = (
    "cylindrical faces are grouped when axis direction (|dot| >= 0.99996), radius (1e-4 mm) and "
    "axis position (1e-4 mm) agree and their axial extents overlap",
    "circular edges are grouped when circle normal (|dot| >= 0.99996), radius (1e-4 mm) and centre "
    "(1e-4 mm per component) agree",
    "every other surface and edge is counted once and is never merged",
    "seam edges and seam vertices are not filtered: they stay in counts and in the edge/surface "
    "lists",
)

#: What the normalized counts still cannot prove. A face-by-face comparison has
#: to use surface type, area, axis and adjacency instead of totals.
TOPOLOGY_NORMALIZATION_LIMITATION = (
    "merged_counts is a logical grouping of Creo's split cylinders and arcs; it is not proven "
    "equal to another CAD system's topology counts. Compare surface type, area, axis and "
    "adjacency per face instead of comparing totals."
)


def _vec_norm(v: Any) -> float:
    if not isinstance(v, (list, tuple)) or len(v) != 3:
        return 0.0
    return (float(v[0]) ** 2 + float(v[1]) ** 2 + float(v[2]) ** 2) ** 0.5


def _vec_dot(a: list[float], b: list[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _vec_cross(a: list[float], b: list[float]) -> list[float]:
    return [
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    ]


def _axis_distance(point: list[float], origin: list[float], axis: list[float]) -> float:
    dx, dy, dz = point[0] - origin[0], point[1] - origin[1], point[2] - origin[2]
    along = dx * axis[0] + dy * axis[1] + dz * axis[2]
    px, py, pz = dx - axis[0] * along, dy - axis[1] * along, dz - axis[2] * along
    return (px * px + py * py + pz * pz) ** 0.5


def _merged_topology_counts(state: dict[str, Any]) -> dict[str, Any] | None:
    """Group coaxial split cylinders and co-circular split arcs into logical counts (FEAT-078)."""
    surfaces = state.get("surfaces")
    edges = state.get("edges")
    if not isinstance(surfaces, list) and not isinstance(edges, list):
        return state.get("merged_counts") if isinstance(state.get("merged_counts"), dict) else None

    merged_surfaces: int | None = None
    cyl_groups = 0
    if isinstance(surfaces, list):
        # Cylinder type in Creo is PRO_SRF_CYL (36), identified by having axis + radius + origin.
        non_cyl = 0
        groups: list[tuple[list[float], list[float], float, list[list[float]]]] = []
        for srf in surfaces:
            if not isinstance(srf, dict):
                continue
            axis_raw = srf.get("axis")
            origin_raw = srf.get("origin")
            radius_raw = srf.get("radius")
            if (
                isinstance(axis_raw, list)
                and len(axis_raw) == 3
                and isinstance(origin_raw, list)
                and len(origin_raw) == 3
                and isinstance(radius_raw, (int, float))
                and not isinstance(radius_raw, bool)
            ):
                norm = _vec_norm(axis_raw)
                if norm <= 1e-9:
                    non_cyl += 1
                    continue
                axis = [float(x) / norm for x in axis_raw]
                origin = [float(x) for x in origin_raw]
                radius = float(radius_raw)
                bbox = srf.get("bbox")
                matched = False
                for g_axis, g_origin, g_radius, g_bboxes in groups:
                    if abs(_vec_dot(axis, g_axis)) < 0.99996:  # ~0.5 deg
                        continue
                    if abs(radius - g_radius) > 1e-4:
                        continue
                    if _axis_distance(origin, g_origin, g_axis) > 1e-4:
                        continue
                    # Also check axial overlap if bboxes are available so two separate
                    # coaxial cylinders along the same shaft are not merged.
                    if (
                        isinstance(bbox, list)
                        and len(bbox) == 2
                        and g_bboxes
                        and all(isinstance(b, list) and len(b) == 2 for b in g_bboxes)
                    ):
                        p0 = _vec_dot([float(x) for x in bbox[0]], g_axis)
                        p1 = _vec_dot([float(x) for x in bbox[1]], g_axis)
                        lo, hi = min(p0, p1), max(p0, p1)
                        overlaps = False
                        for gb in g_bboxes:
                            q0 = _vec_dot([float(x) for x in gb[0]], g_axis)
                            q1 = _vec_dot([float(x) for x in gb[1]], g_axis)
                            glo, ghi = min(q0, q1), max(q0, q1)
                            if hi >= glo - 1e-3 and ghi >= lo - 1e-3:
                                overlaps = True
                                break
                        if not overlaps:
                            continue
                    if isinstance(bbox, list) and len(bbox) == 2:
                        g_bboxes.append(bbox)
                    matched = True
                    break
                if not matched:
                    groups.append(
                        (
                            axis,
                            origin,
                            radius,
                            [bbox] if isinstance(bbox, list) and len(bbox) == 2 else [],
                        )
                    )
            else:
                non_cyl += 1
        cyl_groups = len(groups)
        merged_surfaces = non_cyl + cyl_groups

    merged_edges: int | None = None
    circle_groups = 0
    if isinstance(edges, list):
        non_arc = 0
        c_groups: list[tuple[list[float], list[float], float]] = []
        for edge in edges:
            if not isinstance(edge, dict):
                continue
            arc = edge.get("arc")
            if (
                isinstance(arc, dict)
                and isinstance(arc.get("origin"), list)
                and len(arc["origin"]) == 3
                and isinstance(arc.get("v1"), list)
                and isinstance(arc.get("v2"), list)
                and isinstance(arc.get("radius"), (int, float))
            ):
                normal = _vec_cross([float(x) for x in arc["v1"]], [float(x) for x in arc["v2"]])
                norm = _vec_norm(normal)
                if norm <= 1e-9:
                    non_arc += 1
                    continue
                normal = [x / norm for x in normal]
                center = [float(x) for x in arc["origin"]]
                radius = float(arc["radius"])
                matched = False
                for g_normal, g_center, g_radius in c_groups:
                    if abs(_vec_dot(normal, g_normal)) < 0.99996:
                        continue
                    if abs(radius - g_radius) > 1e-4:
                        continue
                    if max(abs(center[i] - g_center[i]) for i in range(3)) > 1e-4:
                        continue
                    matched = True
                    break
                if not matched:
                    c_groups.append((normal, center, radius))
            else:
                non_arc += 1
        circle_groups = len(c_groups)
        merged_edges = non_arc + circle_groups

    return {
        "surfaces": merged_surfaces,
        "edges": merged_edges,
        "cylindrical_face_groups": cyl_groups,
        "circular_edge_groups": circle_groups,
    }


def _surface_area_state(
    state: dict[str, Any], counts: dict[str, Any], is_assembly: bool
) -> tuple[bool | None, str]:
    """Classify per-surface area readability as complete/partial/unknown.

    ``surface_areas_available`` stays the decisive boolean (None when the
    snapshot cannot answer, which is different from False = known partial).
    ``surface_areas_state`` spells the same conclusion out for compact readers.
    """
    if is_assembly:
        return None, "not_applicable"
    surfaces = state.get("surfaces")
    if isinstance(surfaces, list) and surfaces:
        available = all(
            isinstance(surface, dict) and surface.get("area_mm2") is not None
            for surface in surfaces
        )
        return available, "complete" if available else "partial"
    stored = state.get("surface_areas_available")
    if isinstance(stored, bool):
        return stored, "complete" if stored else "partial"
    if isinstance(surfaces, list) and not surfaces:
        # No surface record means no per-surface area can be missing.
        return True, "complete"
    if counts.get("surfaces") == 0:
        return True, "complete"
    return None, "unknown"


def assembly_counts_projection(summary: dict[str, Any]) -> dict[str, Any]:
    """Mark part-level counts of an assembly as not applicable instead of zero.

    The projection is idempotent and only rewrites an already-summarized view;
    it never recomputes real component/feature counts.
    """
    if summary.get("model_type") != "assembly":
        return summary
    projected = dict(summary)
    counts = dict(projected.get("counts") or {})
    for key in ASSEMBLY_NOT_APPLICABLE_COUNT_KEYS:
        if not (type(counts.get(key)) is int and counts[key] > 0):
            counts[key] = None
    projected["counts"] = counts
    projected["counts_applicability"] = "not_applicable_for_assembly"
    projected["merged_counts"] = None
    if projected.get("body_counts") is not None:
        projected["body_counts"] = None
    projected["body_counts_reason"] = "not_applicable_for_assembly"
    projected["surface_areas_available"] = None
    projected["surface_areas_state"] = "not_applicable"
    return projected


def normalize_summary(summary: Any) -> Any:
    """Fill the surface-area verdict for a stored summary and assembly counts."""
    if not isinstance(summary, dict):
        return summary
    projected = dict(summary)
    if projected.get("model_type") == "assembly":
        return assembly_counts_projection(projected)
    if "surface_areas_available" not in projected or "surface_areas_state" not in projected:
        available, state_label = _surface_area_state(
            projected, projected.get("counts") or {}, False
        )
        projected["surface_areas_available"] = available
        projected["surface_areas_state"] = state_label
    return projected


# FEAT-131: ProFeatStatus names (ProFeature.h). Unknown future codes keep
# their raw integer in the inventory instead of being guessed.
FEAT_STATUS_NAMES = {
    0: "active",
    1: "inactive",
    2: "family_table_suppressed",
    3: "simplified_rep_suppressed",
    4: "program_suppressed",
    5: "suppressed",
    6: "unregenerated",
}
# ProDimensiontype values a round/chamfer feature uses for its own sizes
# (ProDimension.h). Radius dims are what a round reports; a chamfer reports
# linear distances plus optional angles. Angle values are degrees and are
# never scaled by the length unit.
_DIM_TYPE_RADIUS = 3
_DIM_TYPE_DIAMETER = 4
_DIM_TYPE_LINEAR = 9
_DIM_TYPE_ANGLE = 21
# Summary budget: the per-feature list is capped like component_bounds; the
# counts and aggregates stay complete regardless.
_ROUND_CHAMFER_MAX_ITEMS = 400


def round_chamfer_inventory(state: dict[str, Any]) -> dict[str, Any] | None:
    """FEAT-131: per-feature round/chamfer sizes plus by-size aggregates.

    Evidence for a "R45.72x4" style cross-check against a build sheet; it never
    verdicts modeling correctness on its own. Dimension values arrive in model
    units, so mm sizes require ``length_unit.scale_to_mm``; without a known
    scale only raw model-unit sizes are listed and the aggregates are omitted.
    Aggregates count active, regenerated features only (status and incomplete
    stay visible per item). Assembly features describe component placement, so
    the inventory is not applicable there.
    """
    if not isinstance(state, dict) or state.get("model_type") == "assembly":
        return {
            "source": "inspection_features",
            "applicability": "not_applicable_for_assembly",
            "items_hint": (
                "assembly features describe component placement, not solid rounds; "
                "inspect each part model for its round/chamfer inventory"
            ),
        }
    features = state.get("features")
    if not isinstance(features, list):
        return None
    length_unit = state.get("length_unit")
    scale_raw = length_unit.get("scale_to_mm") if isinstance(length_unit, dict) else None
    scale = (
        float(scale_raw)
        if isinstance(scale_raw, (int, float)) and not isinstance(scale_raw, bool) and scale_raw > 0
        else None
    )
    items: list[dict[str, Any]] = []
    aggregates: dict[tuple[Any, ...], dict[str, Any]] = {}

    def scaled(values: list[float]) -> list[float]:
        return [round(value * scale, 6) for value in values] if scale is not None else []

    for feature in features:
        if not isinstance(feature, dict) or feature.get("type_name") not in ("round", "chamfer"):
            continue
        kind = feature["type_name"]
        radius_raw: list[float] = []
        diameter_raw: list[float] = []
        linear_raw: list[float] = []
        angle_raw: list[float] = []
        dims = feature.get("dimensions")
        for dim in dims if isinstance(dims, list) else ():
            if not isinstance(dim, dict):
                continue
            value = dim.get("value")
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                continue
            dim_type = dim.get("type")
            if dim_type == _DIM_TYPE_RADIUS:
                radius_raw.append(float(value))
            elif dim_type == _DIM_TYPE_DIAMETER:
                diameter_raw.append(float(value))
            elif dim_type == _DIM_TYPE_LINEAR:
                linear_raw.append(float(value))
            elif dim_type == _DIM_TYPE_ANGLE:
                angle_raw.append(float(value))
        status = feature.get("status")
        item: dict[str, Any] = {
            "kind": kind,
            "feature_id": feature.get("id"),
            "name": feature.get("name"),
            "status": (
                FEAT_STATUS_NAMES.get(status, status) if isinstance(status, int) else status
            ),
            "incomplete": feature.get("incomplete"),
            "owned_geometry_count": (
                len(feature["geometry_items"])
                if isinstance(feature.get("geometry_items"), list)
                else None
            ),
        }
        if kind == "round":
            item["radius_mm"] = scaled(radius_raw) or None
            item["diameter_mm"] = scaled(diameter_raw) or None
            item["radius_model_units"] = radius_raw or None
            item["diameter_model_units"] = diameter_raw or None
        else:
            item["distance_mm"] = scaled(linear_raw) or None
            item["angle_deg"] = [round(value, 6) for value in angle_raw] or None
            item["distance_model_units"] = linear_raw or None
        items.append(item)
        # Aggregates answer "R45.72 x N" over healthy geometry only: a
        # suppressed or failed feature must not be counted as present.
        if status != 0 or feature.get("incomplete") is True:
            continue
        for size in radius_raw if kind == "round" else linear_raw:
            # A chamfer set carries one angle dim per referenced edge; keep the
            # aggregate angle when every set agrees, else drop the dimension.
            angle_key = None
            if kind == "chamfer" and angle_raw:
                distinct_angles = {round(value, 6) for value in angle_raw}
                if len(distinct_angles) == 1:
                    angle_key = distinct_angles.pop()
            key = (kind, round(size * scale, 6) if scale is not None else size, angle_key)
            entry = aggregates.setdefault(
                key,
                {
                    "kind": kind,
                    "size_mm": key[1],
                    "angle_deg": angle_key,
                    "feature_count": 0,
                    "feature_ids": [],
                },
            )
            feature_id = feature.get("id")
            if feature_id not in entry["feature_ids"]:
                entry["feature_ids"].append(feature_id)
                entry["feature_count"] += 1
    ordered_aggregates = sorted(
        aggregates.values(),
        key=lambda entry: (
            entry["kind"],
            entry["size_mm"] if entry["size_mm"] is not None else -1.0,
            entry["angle_deg"] if entry["angle_deg"] is not None else -1.0,
        ),
    )
    inventory: dict[str, Any] = {
        "source": "inspection_features",
        "applicability": "part_only",
        "feature_count": len(items),
        "returned_count": min(len(items), _ROUND_CHAMFER_MAX_ITEMS),
        "truncated": len(items) > _ROUND_CHAMFER_MAX_ITEMS,
        "unit_scale_to_mm": scale,
        "sizes_state": "mm_converted" if scale is not None else "model_units_only",
        "aggregate_scope": "active_features_only",
        "aggregate_by_size_mm": ordered_aggregates if scale is not None else None,
        "items": items[:_ROUND_CHAMFER_MAX_ITEMS],
    }
    if scale is None:
        inventory["hint"] = (
            "length unit scale unknown; sizes listed in model units "
            "(*_model_units) and aggregate_by_size_mm omitted"
        )
    return inventory


def inspection_summary(inspection: Any) -> dict[str, Any]:
    """Summarize an inspection payload without changing its meaning.

    ``counts`` keeps its historical meaning: the number of records per
    section (``bodies`` counts body objects, not material bodies). The native
    ``body_counts`` block is the separated view and is passed through as-is.
    An assembly's part-level arrays are reported as ``null`` with
    ``counts_applicability="not_applicable_for_assembly"`` so a real measured
    zero is never confused with "not measured".
    """
    state = qualify_bounding_box(inspection) if isinstance(inspection, dict) else {}
    supplied = state.get("counts") or {}
    is_assembly = state.get("model_type") == "assembly"
    counts = {}
    for key in COUNT_KEYS:
        value = supplied.get(key)
        items = state.get(key)
        if is_assembly and key in ASSEMBLY_NOT_APPLICABLE_COUNT_KEYS:
            counts[key] = value if type(value) is int and value > 0 else None
        else:
            counts[key] = (
                len(items)
                if isinstance(items, list)
                else value
                if type(value) is int and value >= 0
                else None
            )
    # FEAT-149 (U4): separate expanded pattern member instances from logical
    # model-tree feature nodes so cross-CAD feature-count comparisons do not
    # conflate 28-instance patterns with 28 independent features.
    if not is_assembly:
        feature_list = state.get("features")
        if isinstance(feature_list, list):
            pattern_instances = sum(
                1
                for feat in feature_list
                if isinstance(feat, dict)
                and (feat.get("pattern_status") == 2 or feat.get("grppattern_status") == 2)
            )
            counts["pattern_instances"] = pattern_instances
            counts["native_feature_nodes"] = len(feature_list) - pattern_instances
        elif type(supplied.get("pattern_instances")) is int:
            counts["pattern_instances"] = supplied["pattern_instances"]
            if type(supplied.get("native_feature_nodes")) is int:
                counts["native_feature_nodes"] = supplied["native_feature_nodes"]
    summary = {
        **{
            key: state[key]
            for key in (
                "healthy",
                "has_solid",
                "units",
                "units_query_code",
                "length_unit",
                "center_of_gravity",
                "model_type",
                "volume_mm3",
                "volume_query_code",
                "total_surface_area_mm2",
                "bounding_box_mm",
                "bounding_box_source",
                "bounding_box_status",
                # FEAT-120: the component behind every envelope extreme and the
                # envelope/union self-check. The per-component boxes stay in the
                # full inspection; a summary only carries their counts.
                "bounding_box_extremes",
                "envelope_consistency",
                "native_outline_mm",
                "outline_vs_tessellation",
                "legacy_regeneration_outline_mm",
                "inspection_source",
                "inspection_available",
                "surface_areas_available",
                "verified_feature_counts",
            )
            if key in state
        },
        "counts": counts,
        "body_counts": body_counts(state.get("body_counts")),
        "inspection_available": bool(state) and state.get("inspection_available", True),
    }
    available, state_label = _surface_area_state(state, counts, is_assembly)
    summary["surface_areas_available"] = available
    summary["surface_areas_state"] = state_label
    if "native_outline_mm" in summary and summary["native_outline_mm"] is not None:
        summary["primary_envelope_key"] = "native_outline_mm"
        summary["envelope_basis_note"] = (
            "native_outline_mm is Creo's kernel regeneration outline (often tighter on revolved "
            "outer diameters), while bounding_box_mm is the tessellated solid-face union box "
            "(can sit slightly inward on curved faces). When the two differ, compare both "
            "with bounding_box_extremes and outline_vs_tessellation."
        )
    component_bounds = state.get("component_bounds")
    if isinstance(component_bounds, dict):
        # FEAT-120: the audit's shape without the per-component boxes, so a
        # summary stays inside the response budget for a 46-instance assembly.
        summary["component_bounds"] = {
            key: component_bounds[key]
            for key in (
                "source",
                "applicability",
                "component_count",
                "measured_component_count",
                "truncated",
            )
            if key in component_bounds
        }
        summary["component_bounds"]["items_hint"] = (
            "detail='full' (or section='component_bounds' there), or "
            "creo_get_job(detail='compact'|'poll', sections=['component_bounds']), returns one "
            "bounding_box_mm per component occurrence"
        )
    # FEAT-120 range 2: world-space cylinder axes in the full inspection; the
    # summary keeps only counts so a 46-instance assembly stays inside budget.
    component_axes = state.get("component_cylindrical_axes")
    if isinstance(component_axes, dict):
        summary["component_cylindrical_axes"] = {
            key: component_axes[key]
            for key in ("source", "applicability", "axis_count", "returned_count", "truncated")
            if key in component_axes
        }
        summary["component_cylindrical_axes"]["items_hint"] = (
            "detail='full' (or section='component_cylindrical_axes' there), or "
            "creo_get_job(detail='compact'|'poll', sections=['component_cylindrical_axes']), "
            "returns surface_id, radius_mm, axis_world, origin_mm and span_mm per cylinder face"
        )
    # FEAT-131: per-feature round/chamfer sizes plus by-size aggregates for the
    # "R45.72x4" style build-sheet comparison. Evidence only; never a verdict.
    inventory = round_chamfer_inventory(state)
    if inventory is not None:
        summary["round_chamfer_inventory"] = inventory
    merged = None if is_assembly else _merged_topology_counts(state)
    if merged is not None:
        summary["merged_counts"] = merged
        summary["counts_convention"] = COUNTS_CONVENTION
        # BUG-240: publish the normalization rules with the counts so a
        # cross-software report never has to infer what was merged.
        summary["topology_normalization"] = {
            "applies_to": "merged_counts",
            "native_counts_key": "counts",
            "rules": list(TOPOLOGY_NORMALIZATION_RULES),
            "seam_edges_filtered": False,
            "vertices_normalized": False,
            "limitation": TOPOLOGY_NORMALIZATION_LIMITATION,
        }
    return assembly_counts_projection(summary)


def model_summary(model: dict[str, Any]) -> dict[str, Any]:
    result = {
        key: model[key]
        for key in (
            "model_id",
            "model_name",
            "model_type",
            "status",
            "revision",
            "created_at",
            "updated_at",
            "pending_job",
            "recovery_pending",
            "reconciliation",
            "part_sha256",
            "last_job",
            "last_query_at",
            "part_file",
            # FEAT-122: archive visibility is metadata, separate from status and
            # revision; old records without the flag stay visible as unarchived.
            "archived",
            "archived_at",
            "archive_reason",
            "restored_at",
        )
        if key in model
    }
    result["inspection"] = summary_of_model(model)
    saved = bool(model.get("inspection") or model.get("inspection_ref")) and bool(
        model.get("part_file")
    )
    snapshot_source = (
        model.get("snapshot_source")
        if saved and model.get("snapshot_source") == "refresh_verified"
        else ("saved_verified" if saved else "unavailable")
    )
    saved_at = model.get("updated_at")
    refreshed_at = (
        model.get("snapshot_refreshed_at") if snapshot_source == "refresh_verified" else None
    )
    # BUG-196 (0.51.0 review P1-2): `updated_at` is a revision/save timestamp,
    # not a measurement. When no verified inspection+file exists there is no
    # answer to "when was this measured?", so both the value and its provenance
    # must say `unavailable` instead of silently reusing `updated_at`/`save`.
    if snapshot_source == "unavailable":
        measured_at = None
        measured_at_source = "unavailable"
    elif refreshed_at:
        measured_at = refreshed_at
        measured_at_source = "refresh"
    else:
        measured_at = saved_at
        measured_at_source = "save"
    snapshot_meta: dict[str, Any] = {
        "source": snapshot_source,
        "revision": model.get("revision"),
        # ``at`` keeps its historical meaning: the save/revision timestamp of
        # the file the snapshot describes. A read-only backfill never moves it.
        "at": saved_at,
        "saved_at": saved_at,
        # ``measured_at`` answers "when was this snapshot last measured?" after
        # either a verified save or a read-only backfill (0.49.0 feedback).
        "measured_at": measured_at,
        "measured_at_source": measured_at_source,
        "live_state_verified": False,
        "mutation_pending": bool(model.get("pending_job") or model.get("recovery_pending")),
    }
    if refreshed_at:
        snapshot_meta["refreshed_at"] = refreshed_at
    insp_summary = result["inspection"]
    if saved and insp_summary.get("inspection_available"):
        counts = insp_summary.get("counts") or {}
        is_assembly = (
            model.get("model_type") == "assembly" or insp_summary.get("model_type") == "assembly"
        )
        has_surface_or_solid = bool(insp_summary.get("has_solid")) or (
            isinstance(counts.get("surfaces"), int) and counts["surfaces"] > 0
        )
        if has_surface_or_solid:
            required_keys = (
                ("total_surface_area_mm2", "bounding_box_mm")
                if is_assembly
                else ("total_surface_area_mm2", "bounding_box_mm", "merged_counts")
            )
            stale_fields = [key for key in required_keys if insp_summary.get(key) is None]
            if (
                insp_summary.get("bounding_box_source") == "legacy_regeneration_outline"
                and "bounding_box_mm" not in stale_fields
            ):
                stale_fields.append("bounding_box_mm")
            raw_insp = model.get("inspection")
            raw_surfaces = raw_insp.get("surfaces") if isinstance(raw_insp, dict) else None
            if (
                isinstance(raw_surfaces, list)
                and raw_surfaces
                and any(isinstance(s, dict) and s.get("area_mm2") is None for s in raw_surfaces)
            ):
                stale_fields.append("surfaces[].area_mm2")
            elif not is_assembly and raw_surfaces is None:
                surface_areas_avail = insp_summary.get("surface_areas_available")
                if surface_areas_avail is False or (
                    surface_areas_avail is None
                    and isinstance(counts.get("surfaces"), int)
                    and counts["surfaces"] > 0
                    and insp_summary.get("total_surface_area_mm2") is None
                ):
                    stale_fields.append("surfaces[].area_mm2")
            if stale_fields:
                snapshot_meta["stale_fields"] = stale_fields
                snapshot_meta["refresh_hint"] = (
                    "This snapshot predates newer inspection fields; call "
                    "creo_refresh_model(model_id, write_back_snapshot=True) to backfill metadata "
                    "without changing revision or model file bytes, or read "
                    "result.inspection_summary via creo_get_job(detail='compact', "
                    "sections=['inspection_summary']) / detail='full'."
                )
    result["snapshot"] = snapshot_meta
    result["detail_available"] = True
    source = model.get("adopted_from")
    result["adopted"] = bool(source and source.get("state") == "completed")
    result["source_kind"] = (source or {}).get("source_kind", "file" if source else "created")
    from creo_mechdog import feature_state

    tombstones = feature_state.tombstones_of(model)
    suppressed = feature_state.suppressed_of(model)
    # Bounded preview: counts stay complete, entries are capped so one registry
    # can never push a compact model summary past the 32 KiB page budget.
    limit = 20
    result["feature_state"] = {
        "tombstone_count": len(tombstones),
        "suppressed_count": len(suppressed),
        "tombstones": dict(list(tombstones.items())[:limit]),
        "suppressed": dict(list(suppressed.items())[:limit]),
        "entries_truncated": len(tombstones) > limit or len(suppressed) > limit,
    }
    return result


def fingerprint(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


def encode_cursor(value: dict[str, Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(value, separators=(",", ":")).encode()).decode()


def decode_cursor(cursor: str | None) -> dict[str, Any] | None:
    if cursor is None:
        return None
    if len(cursor) > 4096:
        raise ValueError("Invalid query cursor")
    try:
        value = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
    except (ValueError, UnicodeError) as exc:
        raise ValueError("Invalid query cursor") from exc
    if not isinstance(value, dict) or type(value.get("offset")) is not int or value["offset"] < 0:
        raise ValueError("Invalid query cursor")
    return value


def _body_records(records: list[Any]) -> list[Any]:
    return [
        {**record, "cut_scope_id_eligible": is_cut_scope_body_id(record.get("id"))}
        if isinstance(record, dict)
        else record
        for record in records
    ]


def section_records(model: dict[str, Any], section: str) -> list[Any] | None:
    state = full_inspection_of_model(model)
    if section == "metadata":
        excluded = set(SECTIONS) | set(inspection_summary(state)) | {"counts", _EDGE_NEAR_POLYLINES}
        return [{"name": key, "value": val} for key, val in state.items() if key not in excluded]
    if section in ("aliases", "parameters"):
        if section == "aliases":
            # Split registry records keep aliases in a controlled sidecar
            # (BUG-077); resolve on demand, never inline into every page read.
            from creo_mechdog.model_registry import aliases_of

            values = aliases_of(model)
        else:
            values = full_inspection_of_model(model).get("parameters")
        return (
            [{"name": key, "value": val} for key, val in (values or {}).items()]
            if isinstance(values, dict)
            else None
        )
    if section in ("dimensions", "feature_geometry", "sketch_dimensions"):
        features = state.get("features")
        if not isinstance(features, list):
            return None
        field = {
            "dimensions": "dimensions",
            "feature_geometry": "geometry_items",
            "sketch_dimensions": "sketch_dimensions",
        }[section]
        return [{"feature_id": f["id"], **entry} for f in features for entry in f.get(field, [])]
    if section in ("component_bounds", "component_cylindrical_axes"):
        block = state.get(section)
        if isinstance(block, dict) and isinstance(block.get("items"), list):
            return block["items"]
        return None
    values = state.get(section)
    if not isinstance(values, list):
        return None
    if section == "bodies":
        return _body_records(values)
    if section == "quilts":
        features_by_id = {
            f.get("id"): f.get("name") or f.get("label")
            for f in (state.get("features") or [])
            if isinstance(f, dict) and isinstance(f.get("id"), int)
        }
        normalized_quilts = []
        for record in values:
            if not isinstance(record, dict):
                normalized_quilts.append(record)
                continue
            item = dict(record)
            if item.get("id") is None and item.get("quilt_id") is not None:
                item["id"] = item["quilt_id"]
            if not item.get("name"):
                fids = item.get("feature_ids") or []
                names = [
                    features_by_id[fid]
                    for fid in fids
                    if isinstance(fid, int) and features_by_id.get(fid)
                ]
                if names:
                    item["name"] = names[0]
                    item.setdefault("feature_names", names)
            normalized_quilts.append(item)
        return normalized_quilts
    if section == "components":
        # FEAT-023/T09A: project business labels and source identity onto the
        # physical-copy records at query time (join key: model identity plus
        # feature_id). Stored inspection payloads are never rewritten.
        from creo_mechdog import component_identity

        return component_identity.decorate_component_records(model, values)
    if section == "features":
        # Large nested collections have their own independently paginated sections.
        return [
            {
                key: val
                for key, val in f.items()
                if key not in ("dimensions", "geometry_items", "sketch_dimensions", "datum_axes")
            }
            for f in values
        ]
    return values


NEAR_SECTIONS = ("edges", "surfaces")


def _validate_near(near: Any, max_distance_mm: Any) -> tuple[list[float], float | None]:
    if not isinstance(near, (list, tuple)) or len(near) != 3:
        raise ValueError("near must be a 3-element [x, y, z] coordinate in mm")
    coords: list[float] = []
    for index, value in enumerate(near):
        if isinstance(value, bool) or type(value) not in (int, float):
            raise ValueError(f"near[{index}] must be a finite number")
        number = float(value)
        if not math.isfinite(number):
            raise ValueError(f"near[{index}] must be finite")
        coords.append(number)
    limit_dist: float | None = None
    if max_distance_mm is not None:
        if isinstance(max_distance_mm, bool) or type(max_distance_mm) not in (int, float):
            raise ValueError("max_distance_mm must be a non-negative finite number")
        limit_dist = float(max_distance_mm)
        if not math.isfinite(limit_dist) or limit_dist < 0:
            raise ValueError("max_distance_mm must be a non-negative finite number")
    return coords, limit_dist


def _point_vec(value: Any) -> tuple[float, float, float] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return None
    try:
        x, y, z = float(value[0]), float(value[1]), float(value[2])
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
        return None
    return (x, y, z)


def _segment_projection(
    p: tuple[float, float, float], a: tuple[float, float, float], b: tuple[float, float, float]
) -> tuple[float, tuple[float, float, float]]:
    """Distance from p to segment ab and the closest point on the segment."""
    dx, dy, dz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    len_sq = dx * dx + dy * dy + dz * dz
    if len_sq <= 1e-18:
        return math.dist(p, a), a
    t = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy + (p[2] - a[2]) * dz) / len_sq
    t = max(0.0, min(1.0, t))
    closest = (a[0] + dx * t, a[1] + dy * t, a[2] + dz * t)
    return math.dist(p, closest), closest


def _arc_projection(
    p: tuple[float, float, float], arc: dict[str, Any]
) -> tuple[float | None, tuple[float, float, float] | None]:
    """Distance from p to arc and the closest point on the arc (None if unusable)."""
    origin = _point_vec(arc.get("origin"))
    v1 = _point_vec(arc.get("v1"))
    v2 = _point_vec(arc.get("v2"))
    try:
        radius = float(arc["radius"])
        start_a = float(arc.get("start_angle", 0.0))
        end_a = float(arc.get("end_angle", 2.0 * math.pi))
    except (KeyError, TypeError, ValueError):
        return None, None
    if origin is None or v1 is None or v2 is None or not math.isfinite(radius) or radius < 0:
        return None, None
    n1 = math.sqrt(v1[0] ** 2 + v1[1] ** 2 + v1[2] ** 2)
    n2 = math.sqrt(v2[0] ** 2 + v2[1] ** 2 + v2[2] ** 2)
    if n1 <= 1e-12 or n2 <= 1e-12:
        return math.dist(p, origin), origin
    u1 = (v1[0] / n1, v1[1] / n1, v1[2] / n1)
    u2 = (v2[0] / n2, v2[1] / n2, v2[2] / n2)
    rel = (p[0] - origin[0], p[1] - origin[1], p[2] - origin[2])
    c1 = rel[0] * u1[0] + rel[1] * u1[1] + rel[2] * u1[2]
    c2 = rel[0] * u2[0] + rel[1] * u2[1] + rel[2] * u2[2]
    two_pi = 2.0 * math.pi
    span = end_a - start_a
    if span < 0:
        span += two_pi
    angle = math.atan2(c2, c1)
    if span < two_pi - 1e-6:
        offset = (angle - start_a) % two_pi
        if offset > span:
            # Clamp to closer of start_angle or end_angle
            cand_start = (
                origin[0] + radius * (math.cos(start_a) * u1[0] + math.sin(start_a) * u2[0]),
                origin[1] + radius * (math.cos(start_a) * u1[1] + math.sin(start_a) * u2[1]),
                origin[2] + radius * (math.cos(start_a) * u1[2] + math.sin(start_a) * u2[2]),
            )
            cand_end = (
                origin[0] + radius * (math.cos(end_a) * u1[0] + math.sin(end_a) * u2[0]),
                origin[1] + radius * (math.cos(end_a) * u1[1] + math.sin(end_a) * u2[1]),
                origin[2] + radius * (math.cos(end_a) * u1[2] + math.sin(end_a) * u2[2]),
            )
            dist_start = math.dist(p, cand_start)
            dist_end = math.dist(p, cand_end)
            if dist_start <= dist_end:
                return dist_start, cand_start
            return dist_end, cand_end
    closest = (
        origin[0] + radius * (math.cos(angle) * u1[0] + math.sin(angle) * u2[0]),
        origin[1] + radius * (math.cos(angle) * u1[1] + math.sin(angle) * u2[1]),
        origin[2] + radius * (math.cos(angle) * u1[2] + math.sin(angle) * u2[2]),
    )
    return math.dist(p, closest), closest


def _record_distance(
    section: str,
    record: dict[str, Any],
    target: list[float],
    edge_polyline: Any = None,
    edge_scale_mm: float = 1.0,
) -> dict[str, Any] | None:
    """Return a distance and nearest point, or None for unmeasured geometry."""
    p = (target[0], target[1], target[2])
    if section == "edges":
        native_p = (p[0] / edge_scale_mm, p[1] / edge_scale_mm, p[2] / edge_scale_mm)
        start = _point_vec(record.get("start"))
        end = _point_vec(record.get("end"))
        arc = record.get("arc")
        if start is not None and end is not None:
            dist, closest = _segment_projection(native_p, start, end)
            source = "segment"
        elif isinstance(arc, dict):
            dist, closest = _arc_projection(native_p, arc)
            source = "arc"
        elif isinstance(edge_polyline, list) and len(edge_polyline) >= 2:
            points = [_point_vec(point) for point in edge_polyline]
            if any(point is None for point in points):
                return None
            dist, closest = min(
                (_segment_projection(native_p, a, b) for a, b in zip(points, points[1:])),
                key=lambda projection: projection[0],
            )
            source = "curve_polyline"
        else:
            return None
        if dist is None or closest is None:
            return None
        return {
            "distance": dist * edge_scale_mm,
            "source": source,
            "nearest_point": tuple(coord * edge_scale_mm for coord in closest),
        }
    if section == "surfaces":
        bbox = record.get("bbox")
        if isinstance(bbox, (list, tuple)) and len(bbox) == 2:
            lo = _point_vec(bbox[0])
            hi = _point_vec(bbox[1])
            if lo is not None and hi is not None:
                cx = min(max(p[0], lo[0]), hi[0])
                cy = min(max(p[1], lo[1]), hi[1])
                cz = min(max(p[2], lo[2]), hi[2])
                closest = (cx, cy, cz)
                return {
                    "distance": math.dist(p, closest),
                    "source": "surface_bbox",
                    "nearest_point": closest,
                }
        origin = _point_vec(record.get("origin"))
        if origin is not None:
            return {
                "distance": math.dist(p, origin),
                "source": "surface_origin",
                "nearest_point": origin,
            }
    return None


def _status_view(model: dict[str, Any]) -> dict[str, Any]:
    """Minimal <1 KiB scalar status view of one model (Feedback 2026-12-03 Item 4)."""
    summary = summary_of_model(model)
    return {
        "model_id": model.get("model_id"),
        "model_name": model.get("model_name"),
        "model_type": model.get("model_type") or summary.get("model_type"),
        "status": model.get("status"),
        "revision": model.get("revision"),
        "volume_mm3": summary.get("volume_mm3"),
        "total_surface_area_mm2": summary.get("total_surface_area_mm2"),
        "bounding_box_mm": summary.get("bounding_box_mm"),
        "counts": summary.get("counts"),
        "body_counts": summary.get("body_counts"),
        # FEAT-122: archived models stay listed here only when the caller asks
        # for them; the scalar view names the state and restore time.
        "archived": model.get("archived") is True,
        "archived_at": model.get("archived_at"),
        "restored_at": model.get("restored_at"),
    }


def _validate_surface_filter(surface_filter: Any) -> dict[str, Any]:
    if not isinstance(surface_filter, dict) or not surface_filter:
        raise ValueError("surface_filter must be a non-empty object")
    allowed_keys = {
        "type",
        "radius_mm",
        "radius_tolerance_mm",
        "axis",
        "normal",
        "axis_tolerance_deg",
        "body_id",
    }
    unknown = sorted(set(surface_filter.keys()) - allowed_keys)
    if unknown:
        raise ValueError(f"surface_filter has unknown key(s): {', '.join(unknown)}")
    out: dict[str, Any] = {}
    if "type" in surface_filter and surface_filter["type"] is not None:
        stype = surface_filter["type"]
        if isinstance(stype, str):
            norm = stype.strip().lower()
            if norm not in ("cylinder", "plane"):
                raise ValueError("surface_filter.type string must be 'cylinder' or 'plane'")
            out["type"] = norm
        elif type(stype) is int:
            out["type"] = stype
        else:
            raise ValueError(
                "surface_filter.type must be 'cylinder', 'plane', or integer ProSrftype"
            )
    if "radius_mm" in surface_filter and surface_filter["radius_mm"] is not None:
        r = surface_filter["radius_mm"]
        if (
            isinstance(r, bool)
            or not isinstance(r, (int, float))
            or not math.isfinite(float(r))
            or float(r) <= 0
        ):
            raise ValueError("surface_filter.radius_mm must be a positive finite number")
        out["radius_mm"] = float(r)
    tol_r = surface_filter.get("radius_tolerance_mm", 0.05)
    if (
        isinstance(tol_r, bool)
        or not isinstance(tol_r, (int, float))
        or not math.isfinite(float(tol_r))
        or float(tol_r) < 0
    ):
        raise ValueError("surface_filter.radius_tolerance_mm must be a non-negative finite number")
    out["radius_tolerance_mm"] = float(tol_r)
    tol_deg = surface_filter.get("axis_tolerance_deg", 1.0)
    if (
        isinstance(tol_deg, bool)
        or not isinstance(tol_deg, (int, float))
        or not math.isfinite(float(tol_deg))
        or float(tol_deg) < 0
    ):
        raise ValueError("surface_filter.axis_tolerance_deg must be a non-negative finite number")
    out["axis_tolerance_deg"] = float(tol_deg)
    for vec_key in ("axis", "normal"):
        if vec_key in surface_filter and surface_filter[vec_key] is not None:
            v = surface_filter[vec_key]
            if (
                not isinstance(v, list)
                or len(v) != 3
                or any(
                    isinstance(c, bool)
                    or not isinstance(c, (int, float))
                    or not math.isfinite(float(c))
                    for c in v
                )
            ):
                raise ValueError(f"surface_filter.{vec_key} must be a finite [x, y, z] vector")
            norm_len = math.sqrt(sum(float(c) ** 2 for c in v))
            if norm_len < 1e-12:
                raise ValueError(f"surface_filter.{vec_key} must be non-zero")
            out[vec_key] = [float(c) / norm_len for c in v]
    if "body_id" in surface_filter and surface_filter["body_id"] is not None:
        bid = surface_filter["body_id"]
        if type(bid) is not int:
            raise ValueError("surface_filter.body_id must be an integer")
        out["body_id"] = bid
    return out


def _matches_surface_filter(record: dict[str, Any], flt: dict[str, Any]) -> bool:
    if not isinstance(record, dict):
        return False
    if "body_id" in flt and record.get("body_id") != flt["body_id"]:
        return False
    want_type = flt.get("type")
    if want_type == "cylinder":
        if not (
            isinstance(record.get("radius"), (int, float)) and isinstance(record.get("axis"), list)
        ):
            return False
    elif want_type == "plane":
        if not (isinstance(record.get("normal"), list) and "radius" not in record):
            return False
    elif isinstance(want_type, int):
        if record.get("type") != want_type:
            return False
    if "radius_mm" in flt:
        r = record.get("radius")
        if (
            not isinstance(r, (int, float))
            or abs(float(r) - flt["radius_mm"]) > flt["radius_tolerance_mm"]
        ):
            return False
    min_cos = math.cos(math.radians(flt["axis_tolerance_deg"]))
    for vec_key in ("axis", "normal"):
        if vec_key in flt:
            rv = record.get(vec_key)
            if not isinstance(rv, list) or len(rv) != 3:
                return False
            rlen = math.sqrt(sum(float(c) ** 2 for c in rv))
            if rlen < 1e-12:
                return False
            dot_val = sum((float(rv[i]) / rlen) * flt[vec_key][i] for i in range(3))
            if abs(dot_val) < min_cos:
                return False
    return True


def inspect_page(
    model: dict[str, Any],
    detail: str = "compact",
    section: str | None = None,
    limit: int = 50,
    cursor: str | None = None,
    near: list[float] | None = None,
    max_distance_mm: float | None = None,
    label: str | None = None,
    surface_filter: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if detail not in ("compact", "full"):
        raise ValueError("detail must be compact or full")
    if section == "status":
        if (
            cursor is not None
            or near is not None
            or max_distance_mm is not None
            or label is not None
            or surface_filter is not None
        ):
            raise ValueError(
                "section='status' does not accept cursor, near, max_distance_mm, label or surface_filter"
            )
        return {
            **_status_view(model),
            "detail": detail,
            "section": "status",
            "complete": True,
        }
    if not 1 <= limit <= 200:
        raise ValueError("limit must be 1–200")
    if section is not None and section not in SECTIONS:
        raise ValueError("Unknown section; use " + ", ".join(SECTIONS))
    if detail == "compact" and (
        section is not None
        or cursor is not None
        or near is not None
        or max_distance_mm is not None
        or surface_filter is not None
    ):
        raise ValueError("section/cursor/near/surface_filter require detail=full")
    if max_distance_mm is not None and near is None:
        raise ValueError("max_distance_mm requires near=[x, y, z]")
    if label is not None:
        # Feedback 2026-12-03 S10: an exact-label lookup is a feature query, not
        # a generic page filter. Refusing other sections keeps the paging
        # identity honest instead of silently returning an unfiltered page.
        if detail != "full":
            raise ValueError("label requires detail=full")
        if section != "features":
            raise ValueError("label filter requires section=features")
        if not isinstance(label, str) or not label:
            raise ValueError("label must be a non-empty feature label")
    parsed_surface_filter: dict[str, Any] | None = None
    if surface_filter is not None:
        if detail != "full":
            raise ValueError("surface_filter requires detail=full")
        if section != "surfaces":
            raise ValueError("surface_filter requires section=surfaces")
        parsed_surface_filter = _validate_surface_filter(surface_filter)
    near_point: list[float] | None = None
    near_limit: float | None = None
    if near is not None:
        if section not in NEAR_SECTIONS:
            raise ValueError("near spatial filter requires section=" + " or ".join(NEAR_SECTIONS))
        near_point, near_limit = _validate_near(near, max_distance_mm)
    response = model_summary(model)
    if near_point is not None:
        # BUG-241 (gap 5.5): an assembly snapshot carries no part-level edge or
        # surface records, so a proximity query used to answer scanned_total=0
        # and read as "nothing is near this point". Refuse it and name the
        # part-level route instead of publishing an empty measurement.
        inspection = response.get("inspection")
        model_type = model.get("model_type") or (
            inspection.get("model_type") if isinstance(inspection, dict) else None
        )
        if model_type == "assembly":
            raise ValueError(
                "near spatial filter is part-level only: an assembly snapshot has no edge or "
                "surface records, so it cannot answer a proximity query. Use "
                "creo_list_components to enumerate the instances, then call "
                "creo_inspect_model(detail='full', section='edges'|'surfaces', near=[x,y,z]) "
                "on each part model_id; for the assembly as a whole compare bounding_box_mm "
                "against the expected extremes."
            )
    response.update(detail=detail, sections_available=list(SECTIONS), complete=detail == "compact")
    if detail == "compact":
        if serialized_size(response) > RESPONSE_BUDGET:
            raise ValueError("Model summary exceeds response budget")
        return response
    token = decode_cursor(cursor)
    identity: dict[str, Any] = {
        "model_id": model["model_id"],
        "revision": model["revision"],
        "snapshot_hash": fingerprint(model),
        "section": section,
    }
    if label is not None:
        identity["label"] = label
    if parsed_surface_filter is not None:
        identity["surface_filter"] = parsed_surface_filter
    if near_point is not None:
        identity["near"] = near_point
        if near_limit is not None:
            identity["max_distance_mm"] = near_limit
    if token and any(token.get(key) != value for key, value in identity.items()):
        raise ValueError("Snapshot or query changed; restart inspection without cursor")
    # Small legacy full snapshots remain available without collection reshaping.
    if section is None and token is None and near_point is None:
        whole = {
            **model,
            **{
                "detail": "full",
                "complete": True,
                "next_cursor": None,
                "snapshot": response["snapshot"],
            },
        }
        # Split registry records keep inspection/aliases in sidecars (BUG-077);
        # resolve them here so this shape carries the same sections the paged
        # shape serves from section_records, instead of only their *_ref stubs.
        if "inspection" not in whole and model.get("inspection_ref") is not None:
            resolved = full_inspection_of_model(model)
            if resolved:
                whole["inspection"] = resolved
        if "aliases" not in whole and model.get("aliases_ref") is not None:
            from creo_mechdog.model_registry import aliases_of

            resolved = aliases_of(model)
            if isinstance(resolved, dict):
                whole["aliases"] = resolved
        # The paged components section serves identity-decorated records; the
        # whole fast path must serve the same shape (T08 feature_state
        # precedent), so the two full shapes cannot disagree on labels.
        payload = whole.get("inspection")
        if isinstance(payload, dict):
            payload = qualify_bounding_box(payload)
            if _EDGE_NEAR_POLYLINES in payload:
                payload = {
                    key: value for key, value in payload.items() if key != _EDGE_NEAR_POLYLINES
                }
            # BUG-014 (0.51.0 review P1-1): the whole `full` read-back used to
            # serve the raw stored inspection, so an assembly's empty part-level
            # arrays still read as a measured zero while the compact view of the
            # same model already answered `null`. Project the same applicability
            # verdict onto the full payload WITHOUT dropping the component,
            # surface, volume or area records a full read is supposed to carry.
            # A real part with a measured zero keeps its 0: the projection is a
            # no-op unless model_type == "assembly".
            if payload.get("model_type") == "assembly":
                payload = assembly_counts_projection(payload)
            whole["inspection"] = payload
        # BUG-014: always publish the normalized summary beside the full
        # payload. Before this, a stored legacy summary was rewritten but an
        # inline-only snapshot had no `inspection_summary` block at all, so the
        # two `full` shapes (whole fast path vs paged sections) disagreed.
        whole["inspection_summary"] = response["inspection"]
        if isinstance(payload, dict) and isinstance(payload.get("bodies"), list):
            payload = {**payload, "bodies": _body_records(payload["bodies"])}
            whole["inspection"] = payload
        if isinstance(payload, dict) and isinstance(payload.get("components"), list):
            from creo_mechdog import component_identity

            whole["inspection"] = {
                **payload,
                "components": component_identity.decorate_component_records(
                    model, payload["components"]
                ),
            }
        # The T08 registries ride in model_summary; the whole fast path serves
        # the same bounded feature_state section the paged shape serves, so the
        # two full shapes cannot disagree about tombstones/suppressions.
        whole["feature_state"] = response["feature_state"]
        if (
            serialized_size(whole) <= RESPONSE_BUDGET
            and max((len(section_records(model, name) or []) for name in SECTIONS), default=0)
            <= limit
        ):
            return whole
    names = [section] if section is not None else list(SECTIONS)
    if near_point is not None and section is not None:
        polylines: dict[str, Any] = {}
        edge_scale_mm = 1.0
        if section == "edges":
            snapshot = full_inspection_of_model(model)
            raw_items = snapshot.get("edges")
            if not isinstance(raw_items, list):
                raw_items = []
            length_unit = snapshot.get("length_unit")
            scale = length_unit.get("scale_to_mm") if isinstance(length_unit, dict) else None
            if type(scale) in (int, float) and math.isfinite(scale) and scale > 0:
                edge_scale_mm = scale
                index = snapshot.get(_EDGE_NEAR_POLYLINES)
                if isinstance(index, dict):
                    polylines = index
        else:
            raw_items = section_records(model, section) or []
        scored: list[tuple[float, int, dict[str, Any]]] = []
        skipped_total = 0
        skipped_edge_ids: list[int] = []
        skipped_edge_ids_truncated = False
        for index, record in enumerate(raw_items):
            if not isinstance(record, dict):
                skipped_total += 1
                continue
            rec_id = record.get("id")
            result = _record_distance(
                section, record, near_point, polylines.get(str(rec_id)), edge_scale_mm
            )
            if result is None:
                skipped_total += 1
                if section == "edges" and type(rec_id) is int:
                    if len(skipped_edge_ids) < NEAR_SKIPPED_EDGE_ID_LIMIT:
                        skipped_edge_ids.append(rec_id)
                    else:
                        skipped_edge_ids_truncated = True
                continue
            dist = result["distance"]
            if near_limit is not None and dist > near_limit:
                continue
            sort_id = rec_id if isinstance(rec_id, int) else index
            nearest = result["nearest_point"]
            enriched = {
                **record,
                "distance_mm": round(dist, 6),
                "distance_source": result["source"],
                "nearest_point": [
                    round(nearest[0], 6),
                    round(nearest[1], 6),
                    round(nearest[2], 6),
                ],
            }
            scored.append((dist, sort_id, enriched))
        scored.sort(key=lambda item: (item[0], item[1]))
        records = [(section, item[2]) for item in scored]
        response["near_filter"] = {
            "near_mm": near_point,
            "max_distance_mm": near_limit,
            "matched_total": len(records),
            "scanned_total": len(raw_items),
            "measured_total": len(raw_items) - skipped_total,
            "skipped_total": skipped_total,
        }
        if section == "edges":
            response["near_filter"].update(
                skipped_edge_ids=skipped_edge_ids,
                skipped_edge_ids_truncated=skipped_edge_ids_truncated,
            )
    else:
        records = [
            (name, record) for name in names for record in (section_records(model, name) or [])
        ]
        if label is not None:
            records = [
                (name, record)
                for name, record in records
                if record.get("label") == label or record.get("name") == label
            ]
            response["label_filter"] = {"label": label, "matched_total": len(records)}
        if parsed_surface_filter is not None:
            scanned = len(records)
            records = [
                (name, record)
                for name, record in records
                if _matches_surface_filter(record, parsed_surface_filter)
            ]
            response["surface_filter"] = {
                **parsed_surface_filter,
                "scanned_total": scanned,
                "matched_total": len(records),
            }
    start = token["offset"] if token else 0
    if start > len(records):
        raise ValueError("Invalid query cursor offset")
    response.update(
        data={name: [] for name in names},
        complete=False,
        next_cursor=None,
        offset=start,
        section=section,
        unavailable_sections=[name for name in names if section_records(model, name) is None],
        returned_count=0,
        page_count=0,
        total_count=len(records),
    )
    end = start
    while end < len(records) and end - start < limit:
        name, record = records[end]
        response["data"][name].append(record)
        response["next_cursor"] = (
            encode_cursor({**identity, "offset": end + 1}) if end + 1 < len(records) else None
        )
        response["complete"] = end + 1 == len(records)
        response["returned_count"] = end + 1 - start
        response["page_count"] = end + 1 - start
        if serialized_size(response) > RESPONSE_BUDGET:
            response["data"][name].pop()
            if end == start:
                raise ValueError(
                    f"Single {name} record exceeds 32 KiB; request dimensions/feature_geometry/sketch_dimensions separately or inspect a narrower section"
                )
            break
        end += 1
    while True:
        response["next_cursor"] = (
            encode_cursor({**identity, "offset": end}) if end < len(records) else None
        )
        response["complete"] = end == len(records)
        response["returned_count"] = end - start
        response["page_count"] = end - start
        if serialized_size(response) <= RESPONSE_BUDGET:
            return response
        # FEAT-023: the cursor belongs to the page; when it no longer fits beside
        # the last record, that record moves to the next page instead of the whole
        # query failing with a budget error.
        if end - start <= 0:
            raise ValueError(
                "Query metadata exceeds response budget even with an empty page; "
                "request a narrower section"
            )
        end -= 1
        response["data"][records[end][0]].pop()


def list_page(
    models: list[dict[str, Any]],
    loader: Callable[[str], dict[str, Any]],
    detail: str = "compact",
    limit: int = 10,
    cursor: str | None = None,
    *,
    status: str | None = None,
    include_archived: bool = False,
) -> dict[str, Any]:
    if detail not in ("compact", "full", "status") or not 1 <= limit <= 50:
        raise ValueError("detail must be compact/full/status and limit must be 1–50")
    if type(include_archived) is not bool:
        raise ValueError("include_archived must be true or false")
    identity = {
        "detail": detail,
        "snapshot_hash": fingerprint(models),
        "include_archived": include_archived,
    }
    if status is not None:
        identity["status"] = status
    token = decode_cursor(cursor)
    if token and token.get("status") != status:
        raise ValueError("Model list status filter changed; restart listing without cursor")
    if token and token.get("include_archived", False) != include_archived:
        raise ValueError("Model list archive filter changed; restart listing without cursor")
    if token and any(token.get(key) != value for key, value in identity.items()):
        raise ValueError("Model list changed; restart listing without cursor")
    start = token["offset"] if token else 0
    if start > len(models):
        raise ValueError("Invalid query cursor offset")
    response = {"models": [], "detail": detail, "complete": False, "next_cursor": None}
    if status is not None:
        response["status_filter"] = status
    if include_archived:
        response["include_archived"] = True
    end = start
    while end < len(models) and end - start < limit:
        model = models[end]
        if detail == "full" and model.get("status") != "registry_entry_unreadable":
            current = loader(model["model_id"])
            if model_summary(current) != model:
                raise ValueError("Model list changed; restart listing without cursor")
            item = inspect_page(current, "full")
        elif detail == "status":
            item = _status_view(model)
        else:
            item = model
        # full lists may include a first detail page; each model exposes its own cursor.
        response["models"].append(item)
        response["next_cursor"] = (
            encode_cursor({**identity, "offset": end + 1}) if end + 1 < len(models) else None
        )
        if serialized_size(response) > RESPONSE_BUDGET:
            response["models"].pop()
            if end == start:
                raise ValueError(
                    "Single model exceeds list budget; use detail=compact then creo_inspect_model"
                )
            break
        end += 1
    response["complete"] = end == len(models)
    response["next_cursor"] = (
        encode_cursor({**identity, "offset": end}) if end < len(models) else None
    )
    return response
