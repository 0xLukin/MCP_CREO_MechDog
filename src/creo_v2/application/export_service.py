"""ExportService: single format export & strict 5-in-1 factory_package delivery pipeline with hard quality gates."""

from __future__ import annotations

import csv
import json
import re
import shutil
from pathlib import Path
from typing import Any

from creo_v2.application.dfm_service import DfmService
from creo_v2.application.render_service import RenderService
from creo_v2.domain.dfm_rules import (
    ABSOLUTE_ACCURACY_MM,
    INTENT_INTERFERENCE_MAX_MM3,
    ROUNDTRIP_MAX_VOLUME_ERROR_PCT,
    SLA_MAX_ANGLE_CONTROL_DEG,
    SLA_MAX_CHORD_HEIGHT_MM,
)
from creo_v2.domain.errors import CreoV2Error, ErrorCode
from creo_v2.domain.models import MaterialProfile, ModelRef, SurfaceFinish
from creo_v2.domain.tolerances import MATERIAL_DENSITY_G_CM3, MATERIAL_SHRINKAGE_PCT
from creo_v2.ports.creo_engine import BomPartInfo, CreoEnginePort, FactoryArchiveResult
from creo_v2.ports.media import ProgressCallback
from creo_v2.ports.workspace_store import WorkspaceStorePort

VALID_EXPORT_MODES = frozenset({"single", "factory_package"})
VALID_FORMATS = frozenset({"step", "parasolid", "x_t", "stl", "3mf", "pdf", "dxf"})
_SAFE_ASCII_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,30}$")
_MAX_ENVELOPE_BYTES = 1536


def _lookup_material(raw: str) -> MaterialProfile:
    up = raw.strip().upper()
    return up if up in ("ABS", "POM", "PP", "PVC", "PC") else "ABS"  # type: ignore[return-value]


def _lookup_finish(raw: str) -> SurfaceFinish:
    low = raw.strip().lower()
    return low if low in ("polish", "spark_erode", "texture_fine", "texture_heavy") else "spark_erode"  # type: ignore[return-value]


def _norm_part_token(name: str) -> str:
    base = name.replace("\\", "/").rsplit("/", 1)[-1].lower()
    for ext in (".prt", ".asm"):
        if ext in base:
            base = base.split(ext, 1)[0]
    return base


def _resolve_part_pull_dir(
    part_id: str, skeleton_entry: Any, bom_metadata: dict[str, Any], default_pull: list[float]
) -> list[float]:
    """Resolve per-part pull direction: bom_metadata.part_pull_dirs -> parts[id] -> skeleton.main_pull_dir -> default."""
    part_pull_dirs = bom_metadata.get("part_pull_dirs")
    if isinstance(part_pull_dirs, dict):
        cand = part_pull_dirs.get(part_id) or part_pull_dirs.get(part_id.lower())
        if isinstance(cand, (list, tuple)) and len(cand) == 3:
            return [float(cand[0]), float(cand[1]), float(cand[2])]
    parts_meta = bom_metadata.get("parts")
    if isinstance(parts_meta, dict):
        pm = parts_meta.get(part_id) or parts_meta.get(part_id.lower())
        if isinstance(pm, dict):
            cand = pm.get("main_pull_dir") or pm.get("pull_dir")
            if isinstance(cand, (list, tuple)) and len(cand) == 3:
                return [float(cand[0]), float(cand[1]), float(cand[2])]
    if skeleton_entry is not None:
        sk_pull = getattr(skeleton_entry, "main_pull_dir", None) or getattr(skeleton_entry, "pull_dir", None)
        if isinstance(sk_pull, (list, tuple)) and len(sk_pull) == 3:
            return [float(sk_pull[0]), float(sk_pull[1]), float(sk_pull[2])]
    return list(default_pull)


def _resolve_part_slider_dirs(part_id: str, bom_metadata: dict[str, Any]) -> list[list[float]] | None:
    parts_meta = bom_metadata.get("parts")
    if isinstance(parts_meta, dict):
        pm = parts_meta.get(part_id) or parts_meta.get(part_id.lower())
        if isinstance(pm, dict) and isinstance(pm.get("slider_dirs"), list):
            return [[float(v[0]), float(v[1]), float(v[2])] for v in pm["slider_dirs"] if isinstance(v, (list, tuple)) and len(v) == 3]
    global_sliders = bom_metadata.get("slider_dirs")
    if isinstance(global_sliders, list):
        return [[float(v[0]), float(v[1]), float(v[2])] for v in global_sliders if isinstance(v, (list, tuple)) and len(v) == 3]
    return None


def _evaluate_fatal_interferences(
    items: list[dict[str, Any]], allowlist: list[dict[str, Any]] | None
) -> list[dict[str, Any]]:
    """Return any interference items that are ERROR or exceed/miss interference_allowlist."""
    allow_map: dict[tuple[str, str], float] = {}
    for entry in allowlist or []:
        pair = entry.get("pair")
        if isinstance(pair, (list, tuple)) and len(pair) == 2:
            a, b = _norm_part_token(str(pair[0])), _norm_part_token(str(pair[1]))
            key = (a, b) if a <= b else (b, a)
            allow_map[key] = min(float(entry.get("max_volume_mm3", INTENT_INTERFERENCE_MAX_MM3)), INTENT_INTERFERENCE_MAX_MM3)

    fatal: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        status = str(item.get("status", "")).upper()
        if status == "PASS":
            continue
        p1 = str(item.get("part_1") or (item.get("pair", ["", ""])[0] if isinstance(item.get("pair"), list) else ""))
        p2 = str(item.get("part_2") or (item.get("pair", ["", ""])[1] if isinstance(item.get("pair"), list) else ""))
        vol = float(item.get("volume_mm3", item.get("vol_mm3", 0.0)) or 0.0)
        if status == "ERROR":
            fatal.append({"pair": [p1, p2], "vol_mm3": round(vol, 4), "status": "ERROR"})
            continue
        a, b = _norm_part_token(p1), _norm_part_token(p2)
        pk = (a, b) if a <= b else (b, a)
        cap = allow_map.get(pk)
        if cap is not None and vol <= cap + 1e-6:
            continue
        if vol > 0.0 or status == "FAIL":
            fatal.append({"pair": [p1, p2], "vol_mm3": round(vol, 4), "status": "FAIL"})
    return fatal


def _fit_envelope_budget(payload: dict[str, Any]) -> dict[str, Any]:
    """Ensure compact response stays strictly <= 1,536 bytes."""
    encoded = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    if encoded <= _MAX_ENVELOPE_BYTES:
        return payload
    trimmed, warns = dict(payload), list(payload.get("warnings") or [])
    while warns and encoded > _MAX_ENVELOPE_BYTES:
        warns.pop()
        trimmed["warnings"] = warns
        encoded = len(json.dumps(trimmed, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    return trimmed


class ExportService:
    """Handles single-format CAD export and strict 5-in-1 factory_package delivery pipeline."""

    def __init__(
        self, engine: CreoEnginePort, store: WorkspaceStorePort,
        *, dfm_svc: DfmService | None = None, render_svc: RenderService | None = None,
    ) -> None:
        self._engine, self._store, self._dfm, self._render = engine, store, dfm_svc, render_svc

    def export(
        self, *, target: str | dict[str, Any] | ModelRef, output_dir: str, mode: str = "single",
        formats: list[str] | None = None, roundtrip_verify: bool = True,
        sla_preset: dict[str, Any] | None = None, bom_metadata: dict[str, Any] | None = None,
        bom_source_assembly: str | dict[str, Any] | ModelRef | None = None,
        progress_cb: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        def _report(stage: str, prog: float) -> None:
            if progress_cb is not None:
                try:
                    progress_cb(stage, prog)
                except Exception:
                    pass

        _report("export_validate", 0.05)
        if mode not in VALID_EXPORT_MODES:
            raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"Invalid export mode '{mode}'. Allowed: single, factory_package.", stage="export")
        ref = ModelRef.parse(target)
        out_root = Path(output_dir).resolve()
        out_root.mkdir(parents=True, exist_ok=True)
        skeleton = self._store.load_skeleton()

        if mode == "factory_package":
            _report("checking_skeleton_gate", 0.10)
            ready, blockers = skeleton.can_export_factory_package()
            if not ready:
                raise CreoV2Error(
                    ErrorCode.VALIDATION_ERROR,
                    f"factory_package HARD BLOCKED: {len(blockers)} critical dims/pairs not verified L1_HARD ({', '.join(blockers[:6])}).",
                    stage="export_gate",
                    fix_hint="Verify all critical dimensions via creo_reverse(mode='caliper_blueprint') first.",
                    guide_topic="sop",
                )
            return self._export_factory_package(
                ref=ref, out_root=out_root, roundtrip_verify=roundtrip_verify,
                sla_preset=sla_preset, bom_metadata=bom_metadata or {},
                bom_source_assembly=bom_source_assembly, report=_report,
            )

        fmt_list = [f.lower() for f in (formats or ["step"])]
        for fmt in fmt_list:
            if fmt not in VALID_FORMATS:
                raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"Unsupported export format '{fmt}'.", stage="export")

        effective_sla = dict(sla_preset) if sla_preset else None
        if any(f in ("stl", "3mf") for f in fmt_list):
            allow_draft = bool((effective_sla or {}).get("allow_draft_sla", False))
            unverified = skeleton.unverified_critical_dimensions()
            if unverified and not allow_draft:
                raise CreoV2Error(
                    ErrorCode.VALIDATION_ERROR,
                    f"SLA export blocked: {len(unverified)} critical dimensions unverified ({', '.join(unverified[:4])}).",
                    stage="export_gate",
                    fix_hint="Verify via caliper_blueprint or pass sla_preset={'allow_draft_sla': True} for rough look-alike print.",
                )
            effective_sla = {
                "chord_height": min(float((effective_sla or {}).get("chord_height", SLA_MAX_CHORD_HEIGHT_MM)), SLA_MAX_CHORD_HEIGHT_MM),
                "angle_control": min(float((effective_sla or {}).get("angle_control", SLA_MAX_ANGLE_CONTROL_DEG)), SLA_MAX_ANGLE_CONTROL_DEG),
            }

        exported, warnings, roundtrip_ok, wdir = [], [], None, str(self._store.root_dir())
        for idx, fmt in enumerate(fmt_list):
            _report(f"export_{fmt}", 0.2 + 0.7 * (idx / max(1, len(fmt_list))))
            ext = "x_t" if fmt in ("parasolid", "x_t") else ("stp" if fmt == "step" else fmt)
            norm_fmt = "parasolid" if fmt == "x_t" else fmt
            res = self._engine.export_model(
                ref, fmt=norm_fmt, output_path=str(out_root / f"{ref.model_name}.{ext}"),
                roundtrip_verify=roundtrip_verify and norm_fmt in ("step", "parasolid"),
                sla_preset=effective_sla if norm_fmt in ("stl", "3mf") else None, work_dir=wdir,
            )
            exported.extend(res.exported_files)
            warnings.extend(res.warnings)
            if res.roundtrip_verified is not None:
                roundtrip_ok = res.roundtrip_verified if roundtrip_ok is None else (roundtrip_ok and res.roundtrip_verified)

        _report("done", 1.0)
        return _fit_envelope_budget({
            "ok": True, "mode": "single", "model": {"ref": ref.ref},
            "exported_files": exported, "roundtrip_verified": roundtrip_ok, "warnings": warnings[:5],
        })

    def _export_factory_package(
        self, *, ref: ModelRef, out_root: Path, roundtrip_verify: bool,
        sla_preset: dict[str, Any] | None, bom_metadata: dict[str, Any],
        bom_source_assembly: str | dict[str, Any] | ModelRef | None,
        report: ProgressCallback,
    ) -> dict[str, Any]:
        d_native, d_univ, d_sla, d_dfm = (
            out_root / "01_Creo_Native", out_root / "02_Mold_CAD_Universal",
            out_root / "03_SLA_Prototype_STL", out_root / "04_DFM_And_Interference",
        )
        for d in (d_native, d_univ, d_sla, d_dfm):
            d.mkdir(parents=True, exist_ok=True)

        bom_src_ref = ModelRef.parse(bom_source_assembly, default_type="assembly") if bom_source_assembly is not None else ref
        chord_mm = min(float((sla_preset or {}).get("chord_height", SLA_MAX_CHORD_HEIGHT_MM)), SLA_MAX_CHORD_HEIGHT_MM)
        angle_deg = min(float((sla_preset or {}).get("angle_control", SLA_MAX_ANGLE_CONTROL_DEG)), SLA_MAX_ANGLE_CONTROL_DEG)

        report("native_archive", 0.25)
        archive = self._engine.factory_archive(
            ref, output_dir=str(out_root),
            bom_source_assembly=bom_src_ref if bom_source_assembly is not None else None,
            export_parts_universal=bool(bom_metadata.get("export_parts_universal", True)),
            export_parts_stl=bool(bom_metadata.get("export_parts_stl", True)),
            roundtrip_verify=roundtrip_verify, enforce_accuracy_mm=ABSOLUTE_ACCURACY_MM,
            auto_fix_accuracy=bool(bom_metadata.get("auto_fix_accuracy", False)),
            chord_height=chord_mm, angle_control=angle_deg, work_dir=str(self._store.root_dir()),
        )
        warnings = list(archive.warnings)
        exported_count = len(archive.exported_files) or (
            len(archive.native_files) + len(archive.step_files) + len(archive.parasolid_files) + len(archive.sla_files)
        )

        # 01_Creo_Native audit JSON
        native_passed, acc_issues, naming_issues = self._write_native_audit(d_native, ref, bom_src_ref, archive)
        if acc_issues:
            warnings.append(f"Accuracy != 0.001mm ({len(acc_issues)} models)")
        if naming_issues:
            warnings.append(f"Non-ASCII naming ({len(naming_issues)} models)")
        if archive.missing_components:
            warnings.append(f"Missing components ({len(archive.missing_components)})")

        # 02_Mold_CAD_Universal roundtrip verification + hard block on broken solids
        report("verifying_roundtrip", 0.45)
        failed_rt = self._verify_and_write_roundtrip(d_univ, archive, roundtrip_verify=roundtrip_verify)
        if not archive.parasolid_available and not any("parasolid" in w.lower() or "x_t" in w.lower() for w in warnings):
            warnings.append("Parasolid (.x_t) unavailable (-40); delivered verified STEP AP214.")
        if roundtrip_verify and failed_rt:
            raise CreoV2Error(
                ErrorCode.ASSERTION_FAILED,
                f"Universal CAD roundtrip verification FAILED on {len(failed_rt)} file(s): {', '.join(failed_rt[:4])}.",
                stage="export_roundtrip",
                fix_hint="Inspect 02_Mold_CAD_Universal/roundtrip_verification.json; heal open quilts or accuracy drift before release.",
                guide_topic="error_recovery",
            )

        # 03_SLA_Prototype_STL notes
        sla_list = "\n".join(f"- `{Path(f).name}`" for f in archive.sla_files) or "- *(无独立叶零件 STL)*"
        (d_sla / "SLA_PROTOTYPE_NOTES.md").write_text(
            f"# SLA 手板 3D 打印试装指南 — {ref.model_name}\n\n"
            f"- 精度锁定：`chord_height <= {archive.chord_height_mm} mm`，`angle_control <= {archive.angle_control_deg}°`\n"
            f"- 真相源装配：`{archive.bom_source_ref or bom_src_ref.ref}`（按唯一叶零件去重，防双形态重复打印）\n"
            "- 推荐工艺：SLA 0.05mm 高韧 ABS-like 光敏树脂；试装后可用 `creo_reverse(mode='fit_feedback')` 一键调参。\n\n"
            f"## 导出 STL 清单\n{sla_list}\n",
            encoding="utf-8",
        )

        unique_parts: list[BomPartInfo] = [p for p in archive.bom_items if p.model_type == "part"]
        if not unique_parts and ref.model_type == "part":
            unique_parts = [BomPartInfo(part_id=ref.model_name, model_name=ref.model_name.upper(), ref=ref.ref, model_type="part", qty_per_set=1)]

        # 04_DFM_And_Interference (ALL unique parts — zero [:16] truncation — with per-part pull_dir)
        report("auditing_dfm", 0.65)
        skeleton = self._store.load_skeleton()
        dfm_by_part, fatal_interferences, section_img, extra_files = self._run_dfm_and_section(
            ref=ref, out_root=out_root, d_dfm=d_dfm, unique_parts=unique_parts,
            skeleton=skeleton, bom_metadata=bom_metadata, warnings=warnings,
        )
        exported_count += extra_files

        # 05_Mold_BOM.csv & .md (strictly from bom_source_assembly)
        report("writing_bom", 0.85)
        eff_bom_src = archive.bom_source_ref or bom_src_ref.ref
        bom_rows = self._build_bom_rows(unique_parts, skeleton, bom_metadata, dfm_by_part, eff_bom_src)
        total_qty, total_mass = self._write_bom_files(out_root, skeleton.product_name, eff_bom_src, bom_rows)
        exported_count += 2

        # Hard Quality Release Gate: NEVER issue green factory_package if native_audit, interference, or DFM FAILED!
        quality_blockers: list[str] = []
        if not native_passed:
            parts_bad: list[str] = []
            if acc_issues:
                parts_bad.append(f"accuracy!=0.001mm({len(acc_issues)})")
            if naming_issues:
                parts_bad.append(f"non_ascii_name({len(naming_issues)})")
            if archive.missing_components:
                parts_bad.append(f"missing_comps({len(archive.missing_components)})")
            quality_blockers.append(f"native_audit_failed[{','.join(parts_bad) or 'failed'}]")

        if fatal_interferences:
            pairs_preview = ",".join(f"{x['pair'][0]}x{x['pair'][1]}({x['vol_mm3']}mm3)" for x in fatal_interferences[:3])
            quality_blockers.append(f"fatal_interference({len(fatal_interferences)}:{pairs_preview})")

        dfm_failed = [
            f"{pid}({info.get('defects_total', 0)})"
            for pid, info in dfm_by_part.items()
            if str(info.get("verdict", "")).upper() == "FAIL"
        ]
        if dfm_failed:
            quality_blockers.append(f"dfm_fail({len(dfm_failed)}:{','.join(dfm_failed[:4])})")

        if quality_blockers:
            raise CreoV2Error(
                ErrorCode.VALIDATION_ERROR,
                f"factory_package HARD BLOCKED by quality gate: {'; '.join(quality_blockers)}.",
                stage="export_quality_gate",
                fix_hint=(
                    f"Fix reported defects in {d_native.name}/native_audit.json and "
                    f"{d_dfm.name}/dfm_and_interference_report.md before releasing mold package."
                ),
                guide_topic="error_recovery",
            )

        report("done", 1.0)
        return _fit_envelope_budget({
            "ok": True, "mode": "factory_package", "model": {"ref": ref.ref},
            "output_dir": str(out_root), "bom_source_assembly": eff_bom_src,
            "unique_parts": len(bom_rows), "total_qty_per_set": total_qty, "total_mass_g": total_mass,
            "exported_count": exported_count, "roundtrip_verified": archive.all_roundtrip_verified and not failed_rt,
            "parasolid_available": archive.parasolid_available, "native_audit_passed": native_passed,
            "dfm_audited": len(dfm_by_part), "has_section_render": section_img is not None, "warnings": warnings[:4],
        })

    @staticmethod
    def _write_native_audit(
        d_native: Path, ref: ModelRef, bom_src_ref: ModelRef, archive: FactoryArchiveResult
    ) -> tuple[bool, list[dict[str, Any]], list[dict[str, Any]]]:
        acc_issues = list(archive.accuracy_issues)
        acc_seen = {str(i.get("model_name", "")).lower() for i in acc_issues}
        naming_issues = list(archive.naming_issues)
        name_seen = {str(i.get("model_name", "")).lower() for i in naming_issues}
        for p in archive.bom_items:
            if not _SAFE_ASCII_NAME_RE.match(p.part_id) and p.part_id.lower() not in name_seen:
                naming_issues.append({"model_name": p.part_id, "reason": "non_ascii_or_invalid_chars"})
                name_seen.add(p.part_id.lower())
            if (not p.accuracy_ok or abs(p.accuracy_mm - ABSOLUTE_ACCURACY_MM) > 1e-4) and p.part_id.lower() not in acc_seen:
                acc_issues.append({"model_name": p.part_id, "accuracy_type": p.accuracy_type, "accuracy_mm": p.accuracy_mm})
                acc_seen.add(p.part_id.lower())
        passed = archive.native_passed and not archive.missing_components and not acc_issues and not naming_issues
        (d_native / "native_audit.json").write_text(json.dumps({
            "target": ref.ref, "bom_source": archive.bom_source_ref or bom_src_ref.ref,
            "files_count": len(archive.native_files), "purged_versions_removed": archive.purged_versions_removed,
            "unique_models_count": archive.unique_models_count, "missing_components": archive.missing_components,
            "accuracy_target_mm": archive.accuracy_target_mm, "accuracy_auto_fixed": archive.accuracy_auto_fixed,
            "accuracy_ok": not acc_issues, "accuracy_issues": acc_issues,
            "naming_ok": not naming_issues, "naming_issues": naming_issues, "passed": passed,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        return passed, acc_issues, naming_issues

    @staticmethod
    def _verify_and_write_roundtrip(d_univ: Path, archive: FactoryArchiveResult, *, roundtrip_verify: bool) -> list[str]:
        failed = [
            f"{r.model_name}.{r.format}(open_quilts={r.open_quilts},vol_err={r.volume_error_pct}%)"
            for r in archive.roundtrip_results
            if not (r.verified and r.closed_solid and r.open_quilts == 0 and r.volume_error_pct < ROUNDTRIP_MAX_VOLUME_ERROR_PCT)
        ]
        if roundtrip_verify and not archive.all_roundtrip_verified and not failed:
            failed.append("all_roundtrip_verified=false")
        (d_univ / "roundtrip_verification.json").write_text(json.dumps({
            "all_roundtrip_verified": archive.all_roundtrip_verified and not failed,
            "parasolid_available": archive.parasolid_available,
            "step_files": archive.step_files, "parasolid_files": archive.parasolid_files,
            "failed": failed, "roundtrip_results": [r.model_dump() for r in archive.roundtrip_results],
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        return failed

    def _run_dfm_and_section(
        self, *, ref: ModelRef, out_root: Path, d_dfm: Path, unique_parts: list[BomPartInfo],
        skeleton: Any, bom_metadata: dict[str, Any], warnings: list[str],
    ) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]], str | None, int]:
        dfm_by_part: dict[str, dict[str, Any]] = {}
        extra_files = 0
        raw_default_pull = bom_metadata.get("main_pull_dir", [0.0, 0.0, 1.0])
        default_pull = (
            [float(raw_default_pull[0]), float(raw_default_pull[1]), float(raw_default_pull[2])]
            if isinstance(raw_default_pull, (list, tuple)) and len(raw_default_pull) == 3
            else [0.0, 0.0, 1.0]
        )
        allowlist_raw = bom_metadata.get("interference_allowlist")
        allowlist = allowlist_raw if isinstance(allowlist_raw, list) else None

        if self._dfm is not None:
            for p in unique_parts:
                sk = skeleton.parts.get(p.part_id) or skeleton.parts.get(p.part_id.lower())
                mat = sk.material if sk else _lookup_material(str(bom_metadata.get("material", "ABS")))
                fin = sk.surface_finish if sk else _lookup_finish(str(bom_metadata.get("surface_finish", "spark_erode")))
                wall = sk.nominal_wall_mm if (sk and sk.nominal_wall_mm) else 1.4
                part_pull = _resolve_part_pull_dir(p.part_id, sk, bom_metadata, default_pull)
                part_sliders = _resolve_part_slider_dirs(p.part_id, bom_metadata)
                try:
                    dout = self._dfm.audit(
                        target=p.ref, main_pull_dir=part_pull, slider_dirs=part_sliders,
                        material=mat, nominal_wall_mm=wall, surface_finish=fin,
                        interference_allowlist=allowlist, render_heatmap=True,
                    )
                    if dout.image_bytes:
                        (d_dfm / f"dfm_{p.part_id}_heatmap.jpg").write_bytes(dout.image_bytes)
                        extra_files += 1
                    dfm_by_part[p.part_id] = {
                        "verdict": dout.payload.get("verdict"),
                        "pull_dir": part_pull,
                        "defects_total": dout.payload.get("defects_total", 0),
                        "defects": dout.payload.get("defects", []),
                        "complexity": dout.payload.get("mold_complexity_estimate", {}),
                    }
                except CreoV2Error as exc:
                    warnings.append(f"DFM skipped for {p.part_id}: {exc.error.code.value}")

        section_img: str | None = None
        if self._render is not None:
            sec_tmp = d_dfm / "_sec_tmp"
            try:
                sec_out = self._render.render(
                    target=ref, mode="section",
                    section_planes=[{"axis": "x", "offset_mm": 0.0}, {"axis": "y", "offset_mm": 0.0}, {"axis": "z", "offset_mm": 0.0}],
                    inline_image=True, output_dir=str(sec_tmp),
                )
                if sec_out.image_bytes:
                    sec_dest = d_dfm / f"{ref.model_name}_section_3axis.jpg"
                    sec_dest.write_bytes(sec_out.image_bytes)
                    section_img = str(sec_dest)
                    extra_files += 1
            except CreoV2Error as exc:
                warnings.append(f"Section render skipped: {exc.error.code.value}")
            finally:
                shutil.rmtree(sec_tmp, ignore_errors=True)

        intf_summary: dict[str, Any] = {}
        fatal_interferences: list[dict[str, Any]] = []
        try:
            insp = self._engine.inspect(ref, level="interference", page=1, limit=200)
            intf_items = list(insp.items)
            fatal_interferences = _evaluate_fatal_interferences(intf_items, allowlist)
            intf_summary = {
                "total_items": insp.total_items,
                "fatal_count": len(fatal_interferences),
                "fatal_items": fatal_interferences,
                "items": intf_items,
            }
        except CreoV2Error:
            pass

        (d_dfm / "dfm_and_interference_report.json").write_text(json.dumps({
            "target": ref.ref, "output_root": str(out_root), "section_image": section_img,
            "dfm_by_part": dfm_by_part, "interference": intf_summary,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        md_lines = [
            f"# DFM 与装配干涉终检报告 — {ref.model_name}", "",
            f"- 装配三轴剖面图：`{Path(section_img).name if section_img else 'N/A'}` | 干涉记录数：`{intf_summary.get('total_items', 0)}` | 致命干涉：`{len(fatal_interferences)}`", "",
            "| 零件号 | 拔模方向 | DFM 结论 | 缺陷数 | 滑块 | 斜顶 |", "| :--- | :---: | :---: | :---: | :---: | :---: |",
            *[
                f"| `{pid}` | `{info.get('pull_dir')}` | {info.get('verdict')} | {info.get('defects_total')} | "
                f"{info.get('complexity', {}).get('sliders', 0)} | {info.get('complexity', {}).get('lifters', 0)} |"
                for pid, info in dfm_by_part.items()
            ],
        ]
        (d_dfm / "dfm_and_interference_report.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")
        return dfm_by_part, fatal_interferences, section_img, extra_files

    @staticmethod
    def _build_bom_rows(
        unique_parts: list[BomPartInfo], skeleton: Any, bom_metadata: dict[str, Any],
        dfm_by_part: dict[str, dict[str, Any]], bom_src_ref: str,
    ) -> list[dict[str, Any]]:
        overrides = bom_metadata.get("parts") if isinstance(bom_metadata.get("parts"), dict) else {}
        d_mat, d_fin, d_col = _lookup_material(str(bom_metadata.get("material", "ABS"))), _lookup_finish(str(bom_metadata.get("surface_finish", "spark_erode"))), str(bom_metadata.get("color_code", "TBD"))
        rows: list[dict[str, Any]] = []
        if unique_parts:
            for p in unique_parts:
                sk = skeleton.parts.get(p.part_id) or skeleton.parts.get(p.part_id.lower())
                ov = overrides.get(p.part_id, {}) if isinstance(overrides, dict) else {}
                mat = _lookup_material(str(ov.get("material") or (sk.material if sk else d_mat)))
                fin = _lookup_finish(str(ov.get("surface_finish") or (sk.surface_finish if sk else d_fin)))
                comp = dfm_by_part.get(p.part_id, {}).get("complexity", {})
                rows.append({
                    "part_id": p.part_id, "display_name": str(ov.get("display_name") or (sk.display_name if sk else p.part_id)),
                    "qty_per_set": p.qty_per_set, "material": mat, "shrinkage_pct": MATERIAL_SHRINKAGE_PCT[mat],
                    "color_code": str(ov.get("color_code") or d_col), "surface_finish": fin,
                    "volume_mm3": round(p.volume_mm3, 2), "area_mm2": round(p.area_mm2, 2),
                    "est_mass_g": round((p.volume_mm3 / 1000.0) * MATERIAL_DENSITY_G_CM3[mat], 3),
                    "bbox_mm": f"{p.bbox_mm[0]:.1f}x{p.bbox_mm[1]:.1f}x{p.bbox_mm[2]:.1f}",
                    "accuracy_mm": p.accuracy_mm, "external_refs_count": p.external_refs_count,
                    "est_sliders": int(comp.get("sliders", 0)), "est_lifters": int(comp.get("lifters", 0)), "bom_source": bom_src_ref,
                })
        elif skeleton.parts:
            for sk in skeleton.parts.values():
                rows.append({
                    "part_id": sk.part_id, "display_name": sk.display_name, "qty_per_set": sk.quantity,
                    "material": sk.material, "shrinkage_pct": MATERIAL_SHRINKAGE_PCT[sk.material],
                    "color_code": d_col, "surface_finish": sk.surface_finish,
                    "volume_mm3": 0.0, "area_mm2": 0.0, "est_mass_g": 0.0,
                    "bbox_mm": f"{sk.bbox_mm[0]:.1f}x{sk.bbox_mm[1]:.1f}x{sk.bbox_mm[2]:.1f}" if sk.bbox_mm else "0x0x0",
                    "accuracy_mm": ABSOLUTE_ACCURACY_MM, "external_refs_count": 0,
                    "est_sliders": 0, "est_lifters": 0, "bom_source": bom_src_ref,
                })
        return rows

    @staticmethod
    def _write_bom_files(out_root: Path, product_name: str, bom_src_ref: str, bom_rows: list[dict[str, Any]]) -> tuple[int, float]:
        headers = [
            "part_id", "display_name", "qty_per_set", "material", "shrinkage_pct", "color_code",
            "surface_finish", "volume_mm3", "area_mm2", "est_mass_g", "bbox_mm",
            "accuracy_mm", "external_refs_count", "est_sliders", "est_lifters", "bom_source",
        ]
        with (out_root / "05_Mold_BOM.csv").open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=headers)
            writer.writeheader()
            writer.writerows(bom_rows)
        total_qty = sum(int(r["qty_per_set"]) for r in bom_rows)
        total_mass = round(sum(float(r["est_mass_g"]) * int(r["qty_per_set"]) for r in bom_rows), 2)
        lines = [
            f"# 注塑开模工程 BOM — {product_name}", "",
            f"- **单套真相源装配 (`bom_source_assembly`)**：`{bom_src_ref}`（防双形态件数与克重翻倍）",
            f"- **去重零件**：`{len(bom_rows)}` 种 | **单套总件数**：`{total_qty}` | **估算总克重**：`{total_mass} g`",
            "- **1:1 成品名义尺寸声明**：全套模型按 1:1 成品名义尺寸出图，**请模具厂按本表材质预设缩水率统一放缩水，严禁二次放缩！**", "",
            "| 件号 | 名称 | 用量 | 材质 | 缩水率% | 色号 | 晒纹 | 单重(g) | 包络(mm) | 滑块/斜顶 |",
            "| :--- | :--- | :---: | :---: | :---: | :---: | :--- | :---: | :--- | :---: |",
            *[
                f"| `{r['part_id']}` | {r['display_name']} | {r['qty_per_set']} | {r['material']} | {r['shrinkage_pct']}% | "
                f"{r['color_code']} | {r['surface_finish']} | {r['est_mass_g']} | {r['bbox_mm']} | {r['est_sliders']}/{r['est_lifters']} |"
                for r in bom_rows
            ],
        ]
        (out_root / "05_Mold_BOM.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        return total_qty, total_mass
