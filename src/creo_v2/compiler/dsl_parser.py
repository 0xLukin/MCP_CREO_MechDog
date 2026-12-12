"""Offline YAML/JSON DSL parser, op schema validation, forward-label check, and difflib typo correction."""

from __future__ import annotations

import difflib
import json
import textwrap
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from creo_v2.domain.errors import CreoV2Error, ErrorCode
from creo_v2.domain.selector import parse_selector, verify_selector_revision

KNOWN_OPS: frozenset[str] = frozenset(
    {
        "datum_plane", "datum_axis", "datum_csys", "datum_point", "sketch",
        "extrude", "extrude_cut", "revolve", "revolve_cut", "sweep", "blend",
        "hole", "draft", "round", "fillet", "chamfer", "shell", "rib", "pattern",
        "mirror_feature", "split_body", "split_bodies", "remove_body", "mirror_part",
        "replace_surface", "set_accuracy", "set_parameter", "suppress", "resume",
        "delete_feature", "modify_dim",
        "macro:boss", "macro:snap_fit", "macro:lip_groove", "macro:rib_network",
        "macro:pin_hole_pair", "macro:mating_half", "macro:hinge_joint",
    }
)
OP_ALIASES: dict[str, str] = {"fillet": "round", "cut": "extrude_cut"}
SELECTOR_PARAM_KEYS: frozenset[str] = frozenset(
    {
        "selector", "target_selector", "faces", "edges", "open_faces", "hinge_face",
        "pull_ref", "split_plane", "replace_face", "target_face", "replaced_face", "face",
        "with_quilt", "replacement", "replacement_surface", "replacement_quilt", "quilt",
        "references",
    }
)


class CompiledOp(BaseModel):
    """Validated, normalized single modeling operation."""

    model_config = ConfigDict(extra="forbid")

    index: int
    op: str
    label: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)


def parse_raw_ops(ops_input: list[dict[str, Any]] | str) -> list[dict[str, Any]]:
    """Parse ops supplied as either a Python list of dicts or a YAML/JSON DSL string."""
    if isinstance(ops_input, str):
        text = textwrap.dedent(ops_input).strip()
        if not text:
            raise CreoV2Error(ErrorCode.VALIDATION_ERROR, "DSL 'ops' string is empty.", stage="offline_compile", guide_topic="dsl_ops")
        try:
            parsed: Any = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise CreoV2Error(
                ErrorCode.VALIDATION_ERROR, f"Failed to parse YAML/JSON DSL: {exc}",
                stage="offline_compile", guide_topic="dsl_ops",
                fix_hint="Check indentation, colons, and brackets in your YAML/JSON ops block.",
            ) from exc
        if isinstance(parsed, dict) and "ops" in parsed:
            parsed = parsed["ops"]
        if not isinstance(parsed, list):
            raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"Parsed DSL must be a list of operations, got {type(parsed).__name__}.", stage="offline_compile", guide_topic="dsl_ops")
        raw_list = parsed
    elif isinstance(ops_input, list):
        raw_list = ops_input
    else:
        raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"Unsupported 'ops' type: {type(ops_input).__name__}.", stage="offline_compile", guide_topic="dsl_ops")

    if not raw_list:
        raise CreoV2Error(ErrorCode.VALIDATION_ERROR, "'ops' list cannot be empty.", stage="offline_compile", guide_topic="dsl_ops")
    if len(raw_list) > 250:
        raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"'ops' count ({len(raw_list)}) exceeds single-transaction limit (250).", stage="offline_compile")

    out: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_list):
        if not isinstance(item, dict):
            raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"Operation at index {idx} must be a mapping.", stage="offline_compile", op_index=idx, guide_topic="dsl_ops")
        out.append(item)
    return out


def _suggest_op(unknown_op: str) -> str:
    matches = difflib.get_close_matches(unknown_op, sorted(KNOWN_OPS), n=3, cutoff=0.5)
    return f"Did you mean: {', '.join(matches)}? See creo://guide/dsl_ops." if matches else "Check supported op names via creo_guide(topic='dsl_ops')."


def _validate_selectors_in_value(
    value: Any, *, op_index: int, op_label: str | None, current_revision: int | None,
    defined_labels: set[str], existing_features: set[str],
) -> None:
    if isinstance(value, list):
        for elem in value:
            _validate_selectors_in_value(
                elem, op_index=op_index, op_label=op_label, current_revision=current_revision,
                defined_labels=defined_labels, existing_features=existing_features,
            )
        return
    if not isinstance(value, dict) or ("select" not in value and "id" not in value):
        return
    try:
        selector = parse_selector(value)
        if current_revision is not None:
            verify_selector_revision(selector, current_revision)
    except CreoV2Error as exc:
        raise CreoV2Error(
            exc.error.code, exc.error.message, stage="offline_compile",
            op_index=op_index, op_label=op_label, fix_hint=exc.error.fix_hint, guide_topic="selector_v2",
        ) from exc

    where = getattr(selector, "where", None)
    feat_ref = getattr(where, "feature", None) if where is not None else None
    if isinstance(feat_ref, str) and feat_ref.startswith("@"):
        ref_name = feat_ref[1:]
        if ref_name not in defined_labels and ref_name not in existing_features:
            cands = difflib.get_close_matches(ref_name, sorted(defined_labels | existing_features), n=3, cutoff=0.5)
            hint = f"Did you mean '@{cands[0]}'?" if cands else "Define op 'label' before referencing '@label'."
            raise CreoV2Error(
                ErrorCode.VALIDATION_ERROR, f"Forward or undefined label reference '@{ref_name}' in selector.",
                stage="offline_compile", op_index=op_index, op_label=op_label, fix_hint=hint, guide_topic="selector_v2",
            )


def _check_string_label_refs(
    params: dict[str, Any], *, op_index: int, op_label: str | None,
    defined_labels: set[str], all_batch_labels: set[str], existing_features: set[str],
) -> None:
    for key, val in params.items():
        if isinstance(val, str) and val.startswith("@"):
            ref_name = val[1:]
            if ref_name not in defined_labels and ref_name not in existing_features:
                is_fwd = ref_name in all_batch_labels
                cands = difflib.get_close_matches(ref_name, sorted(defined_labels | existing_features), n=3, cutoff=0.5)
                hint = f"Reorder ops so '{ref_name}' precedes op[{op_index}]." if is_fwd else (f"Did you mean '@{cands[0]}'?" if cands else "Declare 'label' earlier first.")
                raise CreoV2Error(
                    ErrorCode.VALIDATION_ERROR,
                    f"{'Forward' if is_fwd else 'Undefined'} label reference '@{ref_name}' in '{key}'.",
                    stage="offline_compile", op_index=op_index, op_label=op_label, fix_hint=hint, guide_topic="dsl_ops",
                )
        elif key in ("ref_feature", "target_feature", "parent_label") and isinstance(val, str):
            if val in all_batch_labels and val not in defined_labels:
                raise CreoV2Error(
                    ErrorCode.VALIDATION_ERROR,
                    f"Forward label reference '{val}' in '{key}': define it before op[{op_index}].",
                    stage="offline_compile", op_index=op_index, op_label=op_label,
                    fix_hint=f"Move op with label='{val}' ahead of op[{op_index}].", guide_topic="dsl_ops",
                )


def validate_and_normalize_ops(
    ops_input: list[dict[str, Any]] | str, *, current_revision: int | None = None, existing_features: set[str] | None = None
) -> list[CompiledOp]:
    """Parse DSL, check op names with difflib suggestions, validate selectors & forward labels."""
    raw_ops = parse_raw_ops(ops_input)
    existing = existing_features or set()

    all_batch_labels: set[str] = set()
    for idx, raw in enumerate(raw_ops):
        lbl = raw.get("label")
        if lbl is not None:
            if not isinstance(lbl, str) or not lbl.strip():
                raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"Invalid empty 'label' at index {idx}.", stage="offline_compile", op_index=idx)
            if lbl in all_batch_labels:
                raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"Duplicate op label '{lbl}' at index {idx}.", stage="offline_compile", op_index=idx, op_label=lbl)
            all_batch_labels.add(lbl)

    compiled: list[CompiledOp] = []
    defined_labels: set[str] = set()
    for idx, raw in enumerate(raw_ops):
        op_name = raw.get("op")
        op_label = raw.get("label") if isinstance(raw.get("label"), str) else None
        if not isinstance(op_name, str) or not op_name.strip():
            raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"Operation at index {idx} missing 'op'.", stage="offline_compile", op_index=idx, op_label=op_label, guide_topic="dsl_ops")
        op_clean = op_name.strip()
        if op_clean not in KNOWN_OPS:
            raise CreoV2Error(
                ErrorCode.VALIDATION_ERROR, f"Unknown operation '{op_clean}' at index {idx}.",
                stage="offline_compile", op_index=idx, op_label=op_label, fix_hint=_suggest_op(op_clean), guide_topic="dsl_ops",
            )
        canonical_op = OP_ALIASES.get(op_clean, op_clean)
        nested = raw.get("params")
        if nested is not None and not isinstance(nested, dict):
            raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"Op '{op_clean}' field 'params' must be a dict.", stage="offline_compile", op_index=idx, op_label=op_label)
        params: dict[str, Any] = {**(nested or {}), **{k: v for k, v in raw.items() if k not in ("op", "label", "params")}}

        for k, v in params.items():
            if k in SELECTOR_PARAM_KEYS:
                _validate_selectors_in_value(
                    v, op_index=idx, op_label=op_label, current_revision=current_revision,
                    defined_labels=defined_labels, existing_features=existing,
                )
        _check_string_label_refs(
            params, op_index=idx, op_label=op_label, defined_labels=defined_labels,
            all_batch_labels=all_batch_labels, existing_features=existing,
        )
        if canonical_op == "macro:snap_fit" and params.get("molding_strategy") not in ("pass_through_hole", "lifter"):
            raise CreoV2Error(
                ErrorCode.VALIDATION_ERROR, "macro:snap_fit requires molding_strategy='pass_through_hole' or 'lifter'.",
                stage="offline_compile", op_index=idx, op_label=op_label, guide_topic="toy_macros",
            )
        if canonical_op == "shell":
            thickness = params.get("thickness_mm")
            if thickness is None or not isinstance(thickness, (int, float)) or thickness <= 0:
                raise CreoV2Error(ErrorCode.VALIDATION_ERROR, "Op 'shell' requires positive 'thickness_mm'.", stage="offline_compile", op_index=idx, op_label=op_label, guide_topic="plastic_process")
        if canonical_op == "set_accuracy":
            acc = params.get("accuracy_mm", 0.001)
            if isinstance(acc, bool) or not isinstance(acc, (int, float)) or not (1e-5 <= float(acc) <= 0.1):
                raise CreoV2Error(ErrorCode.VALIDATION_ERROR, "Op 'set_accuracy' requires accuracy_mm in [0.00001, 0.1].", stage="offline_compile", op_index=idx, op_label=op_label)
        if canonical_op == "mirror_part":
            if not isinstance(params.get("output_path"), str) or not str(params["output_path"]).strip():
                raise CreoV2Error(ErrorCode.VALIDATION_ERROR, "Op 'mirror_part' requires non-empty string 'output_path'.", stage="offline_compile", op_index=idx, op_label=op_label, guide_topic="dsl_ops")
            m_mode = params.get("mode", "shell_pair_mirror")
            if m_mode not in ("shell_pair_mirror", "pure_mirror"):
                raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"Invalid mirror_part mode '{m_mode}'. Allowed: shell_pair_mirror, pure_mirror.", stage="offline_compile", op_index=idx, op_label=op_label)
        if canonical_op == "split_bodies":
            if not isinstance(params.get("output_dir"), str) or not str(params["output_dir"]).strip():
                raise CreoV2Error(ErrorCode.VALIDATION_ERROR, "Op 'split_bodies' requires non-empty string 'output_dir'.", stage="offline_compile", op_index=idx, op_label=op_label, guide_topic="dsl_ops")
            s_mode = params.get("mode", "independent")
            if s_mode not in ("independent", "associative"):
                raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"Invalid split_bodies mode '{s_mode}'. Allowed: independent, associative.", stage="offline_compile", op_index=idx, op_label=op_label)
        if canonical_op == "replace_surface":
            has_tgt = any(params.get(k) is not None for k in ("replace_face", "target_face", "replaced_face", "face", "selector"))
            has_rep = any(params.get(k) is not None for k in ("with_quilt", "replacement", "replacement_surface", "replacement_quilt", "quilt"))
            if not (has_tgt and has_rep):
                raise CreoV2Error(
                    ErrorCode.VALIDATION_ERROR,
                    "Op 'replace_surface' requires both target face ('target_face'/'replace_face') and replacement surface ('replacement'/'with_quilt').",
                    stage="offline_compile", op_index=idx, op_label=op_label, guide_topic="dsl_ops",
                )
            # Normalize aliases to C++ v2_exec_plan canonical names while preserving original keys
            if "target_face" not in params:
                for alias in ("replace_face", "replaced_face", "face", "selector"):
                    if params.get(alias) is not None:
                        params["target_face"] = params[alias]
                        break
            if "replacement" not in params:
                for alias in ("with_quilt", "replacement_surface", "replacement_quilt", "quilt"):
                    if params.get(alias) is not None:
                        params["replacement"] = params[alias]
                        break

        compiled.append(CompiledOp(index=idx, op=canonical_op, label=op_label, params=params))
        if op_label:
            defined_labels.add(op_label)
    return compiled


def canonical_plan_json(payload: dict[str, Any]) -> str:
    """Deterministic canonical JSON serialization for request_sha256 hashing."""
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
