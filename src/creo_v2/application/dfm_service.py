"""DfmService: C++ BVH + Shrinking Sphere DFM audit (<150ms) and optional <150KB pseudocolor heatmap."""

from __future__ import annotations

import inspect
import json
import math
import tempfile
import uuid
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from creo_v2.domain.dfm_rules import (
    INTENT_INTERFERENCE_MAX_MM3,
    SURFACE_FINISH_MIN_DRAFT_DEG,
    DfmFinding,
    DfmSeverity,
    check_en71_safety,
    check_shaft_shear_strength,
    check_snap_beam_strength,
    estimate_mold_cost,
)
from creo_v2.domain.errors import CreoV2Error, ErrorCode
from creo_v2.domain.models import MaterialProfile, ModelRef, SurfaceFinish
from creo_v2.domain.selector import parse_selector
from creo_v2.domain.tolerances import ToleranceLink, analyze_tolerance_stackup
from creo_v2.ports.creo_engine import CreoEnginePort
from creo_v2.ports.dfm_heatmap import DfmHeatmapPort, DfmHeatmapRequest
from creo_v2.ports.media import ProgressCallback
from creo_v2.ports.workspace_store import WorkspaceStorePort

MAX_DFM_ENVELOPE_BYTES = 1_536


@dataclass(frozen=True)
class DfmOutput:
    """Compact DFM JSON payload (<= 1,536B) paired with optional inline <150KB heatmap JPEG."""

    payload: dict[str, Any]
    image_bytes: bytes | None = None
    image_mime: str = "image/jpeg"
    image_path: str | None = None


def _norm_vec3(raw: list[float] | tuple[float, float, float], name: str) -> tuple[float, float, float]:
    if not isinstance(raw, (list, tuple)) or len(raw) != 3:
        raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"'{name}' must be a 3-element numeric vector.", stage="dfm_validate")
    x, y, z = float(raw[0]), float(raw[1]), float(raw[2])
    mag = math.sqrt(x * x + y * y + z * z)
    if mag < 1e-6:
        raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"'{name}' cannot be the zero vector.", stage="dfm_validate")
    return (round(x / mag, 6), round(y / mag, 6), round(z / mag, 6))


def _norm_part_token(name: str) -> str:
    base = name.replace("\\", "/").rsplit("/", 1)[-1].lower()
    for ext in (".prt", ".asm"):
        if ext in base:
            base = base.split(ext, 1)[0]
    return base


def _normalize_allowlist(raw: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    if not raw:
        return []
    out: list[dict[str, Any]] = []
    for idx, entry in enumerate(raw):
        if not isinstance(entry, dict):
            raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"interference_allowlist[{idx}] must be an object.", stage="dfm_validate")
        pair = entry.get("pair")
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"interference_allowlist[{idx}].pair must contain 2 part names.", stage="dfm_validate")
        raw_cap = entry.get("max_volume_mm3", INTENT_INTERFERENCE_MAX_MM3)
        if isinstance(raw_cap, bool) or not isinstance(raw_cap, (int, float)) or float(raw_cap) < 0:
            raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"interference_allowlist[{idx}].max_volume_mm3 must be >= 0.", stage="dfm_validate")
        out.append({
            "pair": [str(pair[0]), str(pair[1])],
            "max_volume_mm3": min(float(raw_cap), INTENT_INTERFERENCE_MAX_MM3),
            "reason": str(entry.get("reason") or "allowed_intent")[:60],
        })
    return out


def _apply_allowlist_to_findings(
    findings: list[DfmFinding], allowlist: list[dict[str, Any]]
) -> tuple[list[DfmFinding], int]:
    """Downgrade allowlisted micro-interference (<=0.15 mm3) findings to PASS_WITH_INTENT (WARNING)."""
    if not allowlist:
        return findings, 0
    allow_map: dict[tuple[str, str], float] = {}
    for item in allowlist:
        a, b = _norm_part_token(item["pair"][0]), _norm_part_token(item["pair"][1])
        key = (a, b) if a <= b else (b, a)
        allow_map[key] = float(item["max_volume_mm3"])

    adjusted: list[DfmFinding] = []
    allowed_cnt = 0
    for f in findings:
        cat_low = f.category.lower()
        if "interference" in cat_low:
            hint_pair = f.selector_hint.get("pair") if isinstance(f.selector_hint, dict) else None
            matched_cap: float | None = None
            if isinstance(hint_pair, (list, tuple)) and len(hint_pair) == 2:
                a, b = _norm_part_token(str(hint_pair[0])), _norm_part_token(str(hint_pair[1]))
                matched_cap = allow_map.get((a, b) if a <= b else (b, a))
            else:
                msg_low = f.message.lower()
                for (a, b), cap in allow_map.items():
                    if a in msg_low and b in msg_low:
                        matched_cap = cap
                        break
            vol = f.measured_value if f.measured_value is not None else 0.0
            if matched_cap is not None and vol <= matched_cap + 1e-6:
                allowed_cnt += 1
                adjusted.append(
                    f.model_copy(
                        update={
                            "severity": DfmSeverity.WARNING,
                            "category": "interference_intent",
                        }
                    )
                )
                continue
        adjusted.append(f)
    return adjusted, allowed_cnt


def _supports_kwarg(fn: Any, kwarg: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for param in sig.parameters.values():
        if param.name == kwarg or param.kind == inspect.Parameter.VAR_KEYWORD:
            return True
    return False


def _diversify_findings(findings: list[DfmFinding]) -> list[DfmFinding]:
    """Round-robin reorder by category so Top-N always covers every distinct defect category first."""
    buckets: dict[str, list[DfmFinding]] = defaultdict(list)
    for item in findings:
        buckets[item.category].append(item)
    for items in buckets.values():
        items.sort(key=lambda f: 0 if f.severity == DfmSeverity.FAIL else 1)

    ordered_keys = sorted(
        buckets,
        key=lambda k: (0 if buckets[k][0].severity == DfmSeverity.FAIL else 1, k),
    )
    out: list[DfmFinding] = []
    idx = 0
    while True:
        added = False
        for k in ordered_keys:
            if idx < len(buckets[k]):
                out.append(buckets[k][idx])
                added = True
        if not added:
            break
        idx += 1
    return out


def _compact_selector(sel: dict[str, Any]) -> dict[str, Any]:
    """Keep Selector v2 concise (rounded vectors, drop verbose optional defaults)."""
    out: dict[str, Any] = {}
    if "select" in sel:
        out["select"] = sel["select"]
    if "id" in sel:
        out["id"] = sel["id"]
    if "at_revision" in sel:
        out["at_revision"] = sel["at_revision"]
    where = sel.get("where")
    if isinstance(where, dict):
        cw: dict[str, Any] = {}
        for k in ("feature", "role", "normal", "point", "radius_mm"):
            if k not in where or where[k] is None:
                continue
            val = where[k]
            if isinstance(val, (list, tuple)) and all(isinstance(v, (int, float)) for v in val):
                cw[k] = [round(float(v), 2) for v in val]
            elif isinstance(val, float):
                cw[k] = round(val, 2)
            else:
                cw[k] = val
        if cw:
            out["where"] = cw
    return out


def _compact_finding(f: DfmFinding, *, include_sel: bool = True) -> dict[str, Any]:
    item: dict[str, Any] = {"cat": f.category, "sev": f.severity.value}
    if f.measured_value is not None:
        item["val"] = round(f.measured_value, 3)
    if f.limit_value is not None:
        item["lim"] = round(f.limit_value, 3)
    if f.anchor_point is not None:
        item["pt"] = [round(v, 2) for v in f.anchor_point]
    if include_sel and f.selector_hint:
        cs = _compact_selector(f.selector_hint)
        if cs:
            item["sel"] = cs
    return item


def _json_byte_len(obj: dict[str, Any]) -> int:
    return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


class DfmService:
    """Orchestrates native C++ DFM scans and zero-CUDA pseudocolor heatmap generation."""

    def __init__(
        self, engine: CreoEnginePort, store: WorkspaceStorePort, heatmap_renderer: DfmHeatmapPort | None = None
    ) -> None:
        self._engine = engine
        self._store = store
        self._heatmap = heatmap_renderer

    def audit(
        self, *, target: str | dict[str, Any] | ModelRef,
        main_pull_dir: list[float] | tuple[float, float, float] | None = None,
        slider_dirs: list[list[float]] | None = None, material: MaterialProfile = "ABS",
        nominal_wall_mm: float | None = None, surface_finish: SurfaceFinish = "spark_erode",
        shutoff_check: bool = True, shutoff_selectors: list[dict[str, Any]] | None = None,
        interference_allowlist: list[dict[str, Any]] | None = None, render_heatmap: bool = False,
        optimize_pull_dir: bool = False, checks: dict[str, Any] | None = None,
        extra_checks: dict[str, Any] | None = None,
        progress_cb: ProgressCallback | None = None,
    ) -> DfmOutput:
        def _report(stage: str, prog: float) -> None:
            if progress_cb is not None:
                try:
                    progress_cb(stage, prog)
                except Exception:
                    pass

        _report("dfm_validate", 0.1)
        if surface_finish not in SURFACE_FINISH_MIN_DRAFT_DEG:
            raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"Invalid surface_finish '{surface_finish}'.", stage="dfm_validate")
        ref = ModelRef.parse(target)
        checks_cfg = dict(checks or extra_checks or {})
        pull_opt_summary: dict[str, Any] | None = None
        opt_sliders: list[tuple[float, float, float]] = []

        if optimize_pull_dir:
            _report("optimizing_pull_dir", 0.25)
            raw_cands = checks_cfg.get("candidate_dirs")
            cand_vecs = (
                [_norm_vec3(v, f"candidate_dirs[{i}]") for i, v in enumerate(raw_cands)]
                if isinstance(raw_cands, list) and raw_cands
                else None
            )
            opt_res = self._engine.dfm_optimize_pull(
                ref,
                candidate_dirs=cand_vecs,
                allow_sliders=bool(checks_cfg.get("allow_sliders", True)),
                material=material,
                surface_finish=surface_finish,
                work_dir=str(self._store.root_dir()),
            )
            pull_vec = _norm_vec3(main_pull_dir, "main_pull_dir") if main_pull_dir is not None else opt_res.recommended_pull_dir
            opt_sliders = list(opt_res.recommended_slider_dirs)
            pull_opt_summary = {
                "recommended_pull_dir": list(opt_res.recommended_pull_dir),
                "recommended_sliders": [list(s) for s in opt_res.recommended_slider_dirs[:3]],
                "top": [
                    {
                        "dir": list(c.direction),
                        "undercut_faces": c.undercut_faces,
                        "sliders": c.estimated_sliders,
                        "score": round(c.score, 2),
                    }
                    for c in opt_res.candidates[:3]
                ],
                "elapsed_ms": opt_res.elapsed_ms,
            }
        else:
            if main_pull_dir is None:
                raise CreoV2Error(ErrorCode.VALIDATION_ERROR, "'main_pull_dir' is required when optimize_pull_dir=False.", stage="dfm_validate")
            pull_vec = _norm_vec3(main_pull_dir, "main_pull_dir")

        sliders = (
            [_norm_vec3(d, f"slider_dirs[{i}]") for i, d in enumerate(slider_dirs)]
            if slider_dirs
            else opt_sliders
        )
        if shutoff_selectors:
            for sel in shutoff_selectors:
                parse_selector(sel)
        norm_allowlist = _normalize_allowlist(interference_allowlist)
        if render_heatmap and self._heatmap is None:
            raise CreoV2Error(
                ErrorCode.CAPABILITY_UNAVAILABLE,
                "DFM heatmap renderer is unavailable (missing reverse_ext/dfm_heatmap or numpy/pillow).",
                stage="dfm_heatmap", fix_hint="Install extras: pip install numpy pillow",
            )

        _report("native_dfm_scan", 0.4)
        if _supports_kwarg(self._engine.dfm_audit, "interference_allowlist"):
            res = self._engine.dfm_audit(
                ref, main_pull_dir=pull_vec, slider_dirs=sliders, material=material,
                nominal_wall_mm=nominal_wall_mm, surface_finish=surface_finish,
                shutoff_check=shutoff_check, shutoff_selectors=shutoff_selectors,
                interference_allowlist=norm_allowlist or None,
                include_mesh_scalars=render_heatmap, work_dir=str(self._store.root_dir()),
            )
        else:
            res = self._engine.dfm_audit(
                ref, main_pull_dir=pull_vec, slider_dirs=sliders, material=material,
                nominal_wall_mm=nominal_wall_mm, surface_finish=surface_finish,
                shutoff_check=shutoff_check, shutoff_selectors=shutoff_selectors,
                include_mesh_scalars=render_heatmap, work_dir=str(self._store.root_dir()),
            )

        adjusted_findings, allowed_intent_cnt = _apply_allowlist_to_findings(res.findings, norm_allowlist)
        total_allowed = allowed_intent_cnt + res.allowed_interference_count
        diverse_findings = _diversify_findings(adjusted_findings)

        effective_verdict = res.verdict
        if allowed_intent_cnt > 0:
            has_fail = any(f.severity == DfmSeverity.FAIL for f in diverse_findings)
            has_warn = any(f.severity == DfmSeverity.WARNING for f in diverse_findings)
            effective_verdict = "FAIL" if has_fail else ("WARN" if has_warn else "PASS")

        image_bytes: bytes | None = None
        image_path: str | None = None
        heatmap_ms: int | None = None
        if render_heatmap and self._heatmap is not None:
            _report("rendering_heatmap", 0.75)
            if res.mesh_scalars is None or not res.mesh_scalars.triangles:
                raise CreoV2Error(
                    ErrorCode.CAPABILITY_UNAVAILABLE,
                    "Native DFM engine returned no mesh_scalars for heatmap rendering.",
                    stage="dfm_heatmap",
                )
            out_dir = Path(tempfile.gettempdir()) / "creo_v2_dfm"
            out_dir.mkdir(parents=True, exist_ok=True)
            out_file = out_dir / f"{ref.model_name}_dfm_{uuid.uuid4().hex[:8]}.jpg"
            hm = self._heatmap.render_heatmap(
                DfmHeatmapRequest(
                    model_name=ref.model_name,
                    nominal_wall_mm=nominal_wall_mm or 1.4,
                    min_draft_deg=SURFACE_FINISH_MIN_DRAFT_DEG[surface_finish],
                    main_pull_dir=pull_vec,
                    mesh=res.mesh_scalars,
                    findings=diverse_findings,
                    complexity=res.complexity,
                    output_path=str(out_file),
                )
            )
            image_bytes = hm.image_bytes
            image_path = hm.image_path or str(out_file)
            heatmap_ms = hm.elapsed_ms

        payload: dict[str, Any] = {
            "ok": True,
            "model": {"ref": ref.ref, "state_hash": res.model.state_hash},
            "verdict": effective_verdict,
            "surface_finish": surface_finish,
            "min_draft_limit_deg": SURFACE_FINISH_MIN_DRAFT_DEG[surface_finish],
            "mold_complexity_estimate": res.complexity.model_dump(),
            "defects_total": len(diverse_findings),
            "defects": [],
            "native_ms": res.elapsed_ms,
        }
        if total_allowed > 0:
            payload["interference_intent_allowed"] = total_allowed
        if image_path:
            payload["heatmap_path"] = image_path
            payload["heatmap_bytes"] = len(image_bytes) if image_bytes else 0
            payload["heatmap_ms"] = heatmap_ms

        # Optional Phase 2/3 pull optimization + mold cost + 3D tolerance stackup + EN71 passthrough
        full_extra_report: dict[str, Any] = {}
        if pull_opt_summary is not None:
            full_extra_report["pull_optimization"] = pull_opt_summary
            vol_cm3 = max(0.5, float(res.stats.get("volume_mm3", 4500.0)) / 1000.0)
            cost_est = estimate_mold_cost(
                unique_parts=1,
                total_volume_cm3=vol_cm3,
                material=material,
                total_sliders=res.complexity.sliders,
                total_lifters=res.complexity.lifters,
                annual_volume=int(checks_cfg.get("annual_volume", 10_000)),
            )
            full_extra_report["mold_cost"] = cost_est.model_dump(mode="json")
            payload["pull_opt"] = {
                "dir": pull_opt_summary["recommended_pull_dir"],
                "sliders": len(pull_opt_summary["recommended_sliders"]),
                "tooling_cny": cost_est.est_tooling_cost_cny,
                "unit_cny": cost_est.est_unit_total_cny,
            }
        if isinstance(checks_cfg.get("tolerance_stackup"), dict):
            ts_cfg = checks_cfg["tolerance_stackup"]
            ts_links: list[ToleranceLink | dict[str, Any]] = [
                ToleranceLink.model_validate(lk) for lk in ts_cfg.get("links", [])
            ]
            if ts_links:
                ax_raw = ts_cfg.get("axis", [1.0, 0.0, 0.0])
                ts_res = analyze_tolerance_stackup(
                    ts_links,
                    target_min_mm=float(ts_cfg.get("target_min_mm", 0.0)),
                    target_max_mm=float(ts_cfg.get("target_max_mm", 0.3)),
                    chain_name=str(ts_cfg.get("chain_name", ref.model_name)),
                    axis=(float(ax_raw[0]), float(ax_raw[1]), float(ax_raw[2])),
                    mc_samples=int(ts_cfg.get("mc_samples", 10_000)),
                    seed=int(ts_cfg.get("seed", 42)),
                )
                full_extra_report["tolerance_stackup"] = ts_res.model_dump(mode="json")
                payload["stackup"] = {"yield_pct": ts_res.mc_yield_pct, "ppk": ts_res.mc_ppk, "pass": ts_res.mc_pass}
        if isinstance(checks_cfg.get("snap_checks"), list) or isinstance(checks_cfg.get("shaft_checks"), list):
            strength_rows: list[dict[str, Any]] = []
            for sc in (checks_cfg.get("snap_checks") or []):
                if isinstance(sc, dict):
                    smat: MaterialProfile = sc.get("material", material)
                    sr = check_snap_beam_strength(
                        float(sc.get("beam_t_mm", 1.0)),
                        float(sc.get("beam_len_mm", 8.5)),
                        float(sc.get("engagement_mm", 0.6)),
                        material=smat,
                        tapered=bool(sc.get("tapered", True)),
                    )
                    strength_rows.append(sr.model_dump(mode="json"))
            for sh in (checks_cfg.get("shaft_checks") or []):
                if isinstance(sh, dict):
                    hmat: MaterialProfile = sh.get("material", material)
                    sr = check_shaft_shear_strength(
                        float(sh.get("shaft_dia_mm", 2.0)),
                        float(sh.get("applied_force_n", 15.0)),
                        material=hmat,
                        double_shear=bool(sh.get("double_shear", False)),
                    )
                    strength_rows.append(sr.model_dump(mode="json"))
            if strength_rows:
                full_extra_report["strength_checks"] = strength_rows
                payload["strength"] = {
                    "passed": all(bool(r["passed"]) for r in strength_rows),
                    "checked": len(strength_rows),
                    "min_sf": round(min(float(r["safety_factor"]) for r in strength_rows), 2),
                }
        if isinstance(checks_cfg.get("en71"), dict):
            e_cfg = checks_cfg["en71"]
            en71_res = check_en71_safety(
                age_grade=str(e_cfg.get("age_grade", "6+")),
                part_bboxes_mm=e_cfg.get("part_bboxes_mm"),
                moving_gaps_mm=e_cfg.get("moving_gaps_mm"),
                min_external_fillet_mm=(
                    float(e_cfg["min_external_fillet_mm"])
                    if isinstance(e_cfg.get("min_external_fillet_mm"), (int, float))
                    else None
                ),
            )
            full_extra_report["en71"] = en71_res.model_dump(mode="json")
            payload["en71"] = {
                "passed": en71_res.passed,
                "violations": len(en71_res.small_part_violations) + len(en71_res.pinch_gap_violations),
            }
        if full_extra_report:
            rpath = self._store.save_report(f"dfm_ext_{ref.model_name}", {"target": ref.ref, **full_extra_report})
            try:
                payload["report_path"] = rpath.resolve().relative_to(self._store.root_dir().resolve()).as_posix()
            except ValueError:
                payload["report_path"] = str(rpath)

        # Strict <= 1,536 byte envelope guard while preserving category-diverse Selector v2 anchors.
        selected: list[dict[str, Any]] = []
        for f in diverse_findings[:6]:
            cand = _compact_finding(f, include_sel=True)
            payload["defects"] = [*selected, cand]
            if _json_byte_len(payload) <= MAX_DFM_ENVELOPE_BYTES:
                selected.append(cand)
            else:
                cand_slim = _compact_finding(f, include_sel=False)
                payload["defects"] = [*selected, cand_slim]
                if _json_byte_len(payload) <= MAX_DFM_ENVELOPE_BYTES:
                    selected.append(cand_slim)
                else:
                    break
        payload["defects"] = selected
        _report("done", 1.0)
        return DfmOutput(payload=payload, image_bytes=image_bytes, image_mime="image/jpeg", image_path=image_path)
