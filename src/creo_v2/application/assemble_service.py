"""AssembleService: multi-level nested assembly, three-tier interference matrix, and mating_pairs verification."""

from __future__ import annotations

import json
import math
import threading
import time
from collections import defaultdict
from typing import Any

from creo_v2.application.job_manager import (
    DEFAULT_BACKGROUND_TIMEOUT_SECONDS,
    DEFAULT_SYNC_BUDGET_SECONDS,
    JobManager,
)
from creo_v2.application.tx_common import (
    acquire_write_lock_and_checkpoint,
    check_create_or_revision,
    check_idempotency_lock_and_baseline,
    check_idempotency_only,
    commit_entry,
    escalate_unknown_outcome,
    request_digest,
    rollback_or_escalate,
)
from creo_v2.domain.dfm_rules import INTENT_INTERFERENCE_MAX_MM3, MOVING_JOINT_MIN_CLEARANCE_MM
from creo_v2.domain.errors import CreoV2Error, ErrorCode, RollbackStatus
from creo_v2.domain.models import ModelRef
from creo_v2.domain.reverse import MatingPairSpec
from creo_v2.domain.tolerances import FitCategory
from creo_v2.ports.creo_engine import (
    AssembledComponent,
    ClearanceItem,
    CreoEnginePort,
    InterferenceItem,
    InterferenceSummary,
)
from creo_v2.ports.media import ProgressCallback
from creo_v2.ports.workspace_store import ModelIndexEntry, WorkspaceStorePort

VALID_ACTIONS = frozenset({"place", "remove", "snapshot"})
VALID_CONSTRAINT_TYPES = frozenset({"default", "csys", "mate", "align", "pin", "slider"})
VALID_SNAPSHOT_OPS = frozenset({"create", "apply", "update", "delete", "list"})
COAXIAL_TOL_MM = 0.01
AXIS_COS_TOL = math.cos(math.radians(0.5))
MAX_ASM_ENVELOPE_BYTES = 1_536


def _norm_part(name: str) -> str:
    base = name.replace("\\", "/").rsplit("/", 1)[-1].lower()
    for ext in (".prt", ".asm"):
        if ext in base:
            base = base.split(ext, 1)[0]
    return base


def _pair_key(a: str, b: str) -> tuple[str, str]:
    na, nb = _norm_part(a), _norm_part(b)
    return (na, nb) if na <= nb else (nb, na)


def _inst_key(name: str, path: list[int]) -> str:
    base = _norm_part(name)
    return f"{base}@{'/'.join(str(x) for x in path)}" if path else base


def _inst_pair_key(a: str, pa: list[int], b: str, pb: list[int]) -> tuple[str, str]:
    ka, kb = _inst_key(a, pa), _inst_key(b, pb)
    return (ka, kb) if ka <= kb else (kb, ka)


def _json_bytes(obj: dict[str, Any]) -> int:
    return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _transform_point(m: list[list[float]], pt: tuple[float, float, float]) -> tuple[float, float, float]:
    """Apply Creo ProMatrix row-major transform: [x, y, z, 1] * M (translation in row 3)."""
    x, y, z = pt
    return (
        x * m[0][0] + y * m[1][0] + z * m[2][0] + m[3][0],
        x * m[0][1] + y * m[1][1] + z * m[2][1] + m[3][1],
        x * m[0][2] + y * m[1][2] + z * m[2][2] + m[3][2],
    )


def _transform_vec(m: list[list[float]], vec: tuple[float, float, float]) -> tuple[float, float, float]:
    """Rotate direction vector by Creo ProMatrix row-major 3x3 upper-left block."""
    x, y, z = vec
    vx = x * m[0][0] + y * m[1][0] + z * m[2][0]
    vy = x * m[0][1] + y * m[1][1] + z * m[2][1]
    vz = x * m[0][2] + y * m[1][2] + z * m[2][2]
    mag = math.sqrt(vx * vx + vy * vy + vz * vz) or 1.0
    return (vx / mag, vy / mag, vz / mag)


def _coaxial_distance_mm(
    p1: tuple[float, float, float], a1: tuple[float, float, float], p2: tuple[float, float, float]
) -> float:
    dx, dy, dz = p2[0] - p1[0], p2[1] - p1[1], p2[2] - p1[2]
    proj = dx * a1[0] + dy * a1[1] + dz * a1[2]
    rx, ry, rz = dx - proj * a1[0], dy - proj * a1[1], dz - proj * a1[2]
    return math.sqrt(rx * rx + ry * ry + rz * rz)


def _validate_actions(actions: list[dict[str, Any]], *, has_sweep: bool = False) -> None:
    if not isinstance(actions, list) or (not actions and not has_sweep):
        raise CreoV2Error(ErrorCode.VALIDATION_ERROR, "'actions' must be a non-empty list (unless kinematic_sweep is set).", stage="offline_compile")
    for idx, act in enumerate(actions):
        if not isinstance(act, dict):
            raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"Action[{idx}] must be an object.", stage="offline_compile", op_index=idx)
        kind = act.get("action")
        if kind not in VALID_ACTIONS:
            raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"Action[{idx}] invalid action '{kind}'. Allowed: place, remove, snapshot.", stage="offline_compile", op_index=idx)
        if kind == "place":
            if not isinstance(act.get("component"), str) or not str(act["component"]).strip():
                raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"Action[{idx}] 'place' requires 'component'.", stage="offline_compile", op_index=idx)
            for c_idx, c in enumerate(act.get("constraints", [])):
                if not isinstance(c, dict) or c.get("type") not in VALID_CONSTRAINT_TYPES:
                    raise CreoV2Error(
                        ErrorCode.VALIDATION_ERROR,
                        f"Action[{idx}].constraints[{c_idx}] invalid type; allowed: {', '.join(sorted(VALID_CONSTRAINT_TYPES))}.",
                        stage="offline_compile", op_index=idx,
                    )
            joint = act.get("joint")
            if joint is not None:
                if not isinstance(joint, dict) or joint.get("type") not in ("pin", "slider"):
                    raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"Action[{idx}].joint requires type='pin' or 'slider'.", stage="offline_compile", op_index=idx)
                lo, hi = joint.get("min_limit"), joint.get("max_limit")
                if isinstance(lo, (int, float)) and isinstance(hi, (int, float)) and float(lo) > float(hi):
                    raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"Action[{idx}].joint min_limit ({lo}) > max_limit ({hi}).", stage="offline_compile", op_index=idx)
        elif kind == "snapshot":
            sop = act.get("op", "list")
            if sop not in VALID_SNAPSHOT_OPS:
                raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"Action[{idx}] invalid snapshot op '{sop}'. Allowed: {', '.join(sorted(VALID_SNAPSHOT_OPS))}.", stage="offline_compile", op_index=idx)
            if sop != "list" and (not isinstance(act.get("name"), str) or not str(act["name"]).strip()):
                raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"Action[{idx}] snapshot op '{sop}' requires 'name'.", stage="offline_compile", op_index=idx)


def _validate_kinematic_sweep(sweep: dict[str, Any]) -> None:
    if not isinstance(sweep, dict):
        raise CreoV2Error(ErrorCode.VALIDATION_ERROR, "'kinematic_sweep' must be an object.", stage="offline_compile")
    has_target = (
        (isinstance(sweep.get("instance_name"), str) and bool(str(sweep["instance_name"]).strip()))
        or (isinstance(sweep.get("comp_path"), list) and len(sweep["comp_path"]) > 0)
    )
    if not has_target:
        raise CreoV2Error(ErrorCode.VALIDATION_ERROR, "kinematic_sweep requires non-empty 'instance_name' or 'comp_path'.", stage="offline_compile")
    step = sweep.get("step", 15.0)
    if isinstance(step, bool) or not isinstance(step, (int, float)) or float(step) <= 0:
        raise CreoV2Error(ErrorCode.VALIDATION_ERROR, "kinematic_sweep 'step' must be > 0.", stage="offline_compile")
    start, end = sweep.get("start", 0.0), sweep.get("end", 180.0)
    if not isinstance(start, (int, float)) or not isinstance(end, (int, float)):
        raise CreoV2Error(ErrorCode.VALIDATION_ERROR, "kinematic_sweep 'start' and 'end' must be numeric.", stage="offline_compile")


def _evaluate_interference_matrix(
    raw: InterferenceSummary, allowlist: list[dict[str, Any]] | None
) -> tuple[str, int, int, list[dict[str, Any]]]:
    """Enforce blueprint 5.4 three-tier interference rules (FAIL / PASS_WITH_INTENT / PASS) without dropping rows."""
    allow_map: dict[tuple[str, str], tuple[float, str]] = {}
    for entry in allowlist or []:
        pair = entry.get("pair")
        if isinstance(pair, (list, tuple)) and len(pair) == 2:
            cap = min(float(entry.get("max_volume_mm3", INTENT_INTERFERENCE_MAX_MM3)), INTENT_INTERFERENCE_MAX_MM3)
            allow_map[_pair_key(str(pair[0]), str(pair[1]))] = (cap, str(entry.get("reason") or "allowed_intent"))

    failed_cnt, intent_cnt = 0, 0
    all_rows: list[dict[str, Any]] = []
    for item in raw.items:
        pk = _pair_key(item.part_1, item.part_2)
        allowed = allow_map.get(pk)
        if item.status.upper() == "ERROR":
            verdict = "FAIL"
            failed_cnt += 1
        elif allowed is not None and item.volume_mm3 <= allowed[0] + 1e-6:
            verdict = "PASS_WITH_INTENT"
            intent_cnt += 1
        else:
            verdict = "FAIL"
            failed_cnt += 1
        row: dict[str, Any] = {
            "pair": [item.part_1, item.part_2],
            "vol_mm3": round(item.volume_mm3, 4),
            "status": verdict,
        }
        if item.comp_path_1 or item.comp_path_2:
            row["paths"] = [item.comp_path_1, item.comp_path_2]
        if verdict == "PASS_WITH_INTENT" and allowed is not None:
            row["reason"] = allowed[1][:40]
        all_rows.append(row)

    # Sort FAIL items first so compact previews always surface critical collisions first.
    all_rows.sort(key=lambda r: (0 if r["status"] == "FAIL" else 1, -float(r["vol_mm3"])))
    overall = "FAIL" if failed_cnt > 0 else ("PASS_WITH_INTENT" if intent_cnt > 0 else "PASS")
    return overall, failed_cnt, intent_cnt, all_rows


def _resolve_candidates(
    token: str,
    by_instance: dict[str, list[AssembledComponent]],
    by_model: dict[str, list[AssembledComponent]],
) -> list[AssembledComponent]:
    key = token.strip().lower()
    if key in by_instance:
        return by_instance[key]
    norm = _norm_part(token)
    if norm in by_instance:
        return by_instance[norm]
    return by_model.get(norm, [])


def _coax_metrics(
    male_c: AssembledComponent, fem_c: AssembledComponent, spec: MatingPairSpec
) -> tuple[bool, float]:
    if not (
        male_c.transform_4x4 and fem_c.transform_4x4
        and len(male_c.transform_4x4) == 4 and len(fem_c.transform_4x4) == 4
    ):
        return True, 0.0
    mp = _transform_point(male_c.transform_4x4, spec.center_xyz_mm)
    fp = _transform_point(fem_c.transform_4x4, spec.center_xyz_mm)
    ma = _transform_vec(male_c.transform_4x4, spec.axis)
    fa = _transform_vec(fem_c.transform_4x4, spec.axis)
    dot = abs(ma[0] * fa[0] + ma[1] * fa[1] + ma[2] * fa[2])
    coax_err = _coaxial_distance_mm(mp, ma, fp)
    return (dot >= AXIS_COS_TOL and coax_err < COAXIAL_TOL_MM), coax_err


def _verify_mating_pairs(
    requested_ids: list[str],
    mating_pairs: dict[str, MatingPairSpec],
    components: list[AssembledComponent],
    intf_items: list[InterferenceItem],
    clearances: list[ClearanceItem],
    allowlist: list[dict[str, Any]] | None,
) -> tuple[str, list[dict[str, Any]]]:
    """Verify coaxiality (<0.01mm), multi-instance resolution, and tolerance compliance without overwriting duplicates."""
    target_ids = sorted(mating_pairs) if requested_ids == ["*"] else requested_ids

    by_instance: dict[str, list[AssembledComponent]] = defaultdict(list)
    by_model: dict[str, list[AssembledComponent]] = defaultdict(list)
    for c in components:
        if c.instance_name:
            by_instance[c.instance_name.strip().lower()].append(c)
        by_model[_norm_part(c.model_name)].append(c)

    intf_by_inst: dict[tuple[str, str], float] = {}
    intf_by_pair: dict[tuple[str, str], float] = {}
    for i in intf_items:
        if i.comp_path_1 or i.comp_path_2:
            ik = _inst_pair_key(i.part_1, i.comp_path_1, i.part_2, i.comp_path_2)
            intf_by_inst[ik] = max(intf_by_inst.get(ik, 0.0), i.volume_mm3)
        pk = _pair_key(i.part_1, i.part_2)
        intf_by_pair[pk] = max(intf_by_pair.get(pk, 0.0), i.volume_mm3)

    clr_by_inst: dict[tuple[str, str], float] = {}
    clr_by_pair: dict[tuple[str, str], float] = {}
    for clr in clearances:
        if clr.comp_path_1 or clr.comp_path_2:
            ik = _inst_pair_key(clr.part_1, clr.comp_path_1, clr.part_2, clr.comp_path_2)
            clr_by_inst[ik] = min(clr_by_inst.get(ik, clr.clearance_mm), clr.clearance_mm)
        pk = _pair_key(clr.part_1, clr.part_2)
        clr_by_pair[pk] = min(clr_by_pair.get(pk, clr.clearance_mm), clr.clearance_mm)

    allow_pairs = {
        _pair_key(str(e["pair"][0]), str(e["pair"][1]))
        for e in (allowlist or [])
        if isinstance(e.get("pair"), (list, tuple)) and len(e["pair"]) == 2
    }

    checks: list[dict[str, Any]] = []
    any_fail = False
    for pid in target_ids:
        spec = mating_pairs.get(pid)
        if spec is None:
            any_fail = True
            checks.append({"pair_id": pid, "status": "FAIL", "issue": "pair_not_in_skeleton"})
            continue
        male_cands = _resolve_candidates(spec.male_part, by_instance, by_model)
        fem_cands = _resolve_candidates(spec.female_part, by_instance, by_model)
        if not male_cands or not fem_cands:
            any_fail = True
            checks.append({"pair_id": pid, "status": "FAIL", "issue": "missing_component"})
            continue

        # Multi-instance aware pairing: evaluate all (male, female) candidate instances and pick best coaxial match.
        best_pair: tuple[AssembledComponent, AssembledComponent, bool, float] | None = None
        for mc in male_cands:
            for fc in fem_cands:
                if mc.comp_id_path and fc.comp_id_path and mc.comp_id_path == fc.comp_id_path:
                    continue
                ok_coax, err_mm = _coax_metrics(mc, fc, spec)
                if best_pair is None or (ok_coax and not best_pair[2]) or (ok_coax == best_pair[2] and err_mm < best_pair[3]):
                    best_pair = (mc, fc, ok_coax, err_mm)
        if best_pair is None:
            best_pair = (male_cands[0], fem_cands[0], *_coax_metrics(male_cands[0], fem_cands[0], spec))

        male_c, fem_c, ok_coax, coax_err = best_pair
        if not ok_coax:
            any_fail = True
            checks.append({
                "pair_id": pid, "status": "FAIL", "coax_mm": round(coax_err, 4),
                "instances": [male_c.instance_name or male_c.model_name, fem_c.instance_name or fem_c.model_name],
                "issue": "coaxial_drift",
            })
            continue

        ik = _inst_pair_key(male_c.model_name, male_c.comp_id_path, fem_c.model_name, fem_c.comp_id_path)
        pk = _pair_key(male_c.model_name, fem_c.model_name)
        vol = intf_by_inst[ik] if ik in intf_by_inst else intf_by_pair.get(pk, 0.0)
        if vol > 0.0 and not (pk in allow_pairs and vol <= INTENT_INTERFERENCE_MAX_MM3 + 1e-6):
            any_fail = True
            checks.append({"pair_id": pid, "status": "FAIL", "vol_mm3": round(vol, 4), "issue": "illegal_interference"})
            continue
        clr_val = clr_by_inst[ik] if ik in clr_by_inst else clr_by_pair.get(pk)
        if spec.fit_category == FitCategory.MOVING_JOINT and clr_val is not None and clr_val < MOVING_JOINT_MIN_CLEARANCE_MM - 1e-6:
            any_fail = True
            checks.append({"pair_id": pid, "status": "FAIL", "clr_mm": round(clr_val, 4), "issue": "tight_moving_joint"})
            continue
        checks.append({"pair_id": pid, "status": "PASS", "coax_mm": round(coax_err, 4)})

    checks.sort(key=lambda c: 0 if c["status"] == "FAIL" else 1)
    return ("FAIL" if any_fail else "PASS"), checks


def _fit_assemble_envelope(
    compact: dict[str, Any],
    all_intf: list[dict[str, Any]],
    all_mp: list[dict[str, Any]] | None,
    all_placed: list[str],
    all_removed: list[str],
    all_snaps: list[str],
) -> tuple[dict[str, Any], bool]:
    """Pack as many items (FAIL first) as fit within 1,536 bytes; return (payload, was_truncated)."""
    truncated = False
    out = dict(compact)
    out["changes"] = {"placed": all_placed[:8], "removed": all_removed[:8]}
    if len(all_placed) > 8 or len(all_removed) > 8:
        truncated = True
    if all_snaps:
        out["snapshots"] = all_snaps[:8]
        if len(all_snaps) > 8:
            truncated = True

    # Fit interference items dynamically under budget (FAIL items already sorted first).
    intf_selected: list[dict[str, Any]] = []
    for row in all_intf:
        slim = {k: v for k, v in row.items() if k != "paths"}
        out["interference"]["items"] = [*intf_selected, slim]
        if _json_bytes(out) <= MAX_ASM_ENVELOPE_BYTES - 96:
            intf_selected.append(slim)
        else:
            truncated = True
            break
    out["interference"]["items"] = intf_selected
    if len(intf_selected) < len(all_intf):
        out["interference"]["total_items"] = len(all_intf)
        truncated = True

    if all_mp is not None and "mating_pairs" in out:
        mp_selected: list[dict[str, Any]] = []
        for chk in all_mp:
            out["mating_pairs"]["checks"] = [*mp_selected, chk]
            if _json_bytes(out) <= MAX_ASM_ENVELOPE_BYTES - 64:
                mp_selected.append(chk)
            else:
                truncated = True
                break
        out["mating_pairs"]["checks"] = mp_selected
        if len(mp_selected) < len(all_mp):
            out["mating_pairs"]["total_checks"] = len(all_mp)
            truncated = True

    return out, truncated


class AssembleService:
    """Atomic multi-level assembly orchestrator with three-tier interference and mating_pairs verification."""

    def __init__(
        self,
        engine: CreoEnginePort,
        store: WorkspaceStorePort,
        jobs: JobManager,
        *,
        sync_budget_s: float = DEFAULT_SYNC_BUDGET_SECONDS,
        native_timeout_s: float = DEFAULT_BACKGROUND_TIMEOUT_SECONDS,
    ) -> None:
        self._engine = engine
        self._store = store
        self._jobs = jobs
        self._sync_budget_s = sync_budget_s
        self._native_timeout_s = max(native_timeout_s, sync_budget_s + 30.0)

    def execute_assemble(
        self, *, target: str | dict[str, Any] | ModelRef, actions: list[dict[str, Any]] | None = None,
        create: bool = False, expected_revision: int | None = None, idempotency_key: str | None = None,
        check_interference: bool = True, interference_allowlist: list[dict[str, Any]] | None = None,
        verify_mating_pairs: list[str] | None = None, kinematic_sweep: dict[str, Any] | None = None,
        progress_cb: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        started = time.monotonic()
        if progress_cb is not None:
            try:
                progress_cb("validating", 0.1)
            except Exception:
                pass
        ref = ModelRef.parse(target, default_type="assembly")
        act_list = actions or []
        if kinematic_sweep is not None:
            _validate_kinematic_sweep(kinematic_sweep)
        _validate_actions(act_list, has_sweep=kinematic_sweep is not None)
        entry = self._store.get_model_entry(ref)
        req_sha = request_digest({
            "ref": ref.normalized_key, "create": create, "expected_revision": expected_revision,
            "actions": act_list, "check_interference": check_interference,
            "allowlist": interference_allowlist or [], "verify_mating_pairs": verify_mating_pairs or [],
            "kinematic_sweep": kinematic_sweep or {},
        })
        if (cached := check_idempotency_only(entry=entry, idempotency_key=idempotency_key, req_sha=req_sha)) is not None:
            return cached
        check_create_or_revision(ref=ref, create=create, expected_revision=expected_revision, engine=self._engine, store=self._store)
        check_idempotency_lock_and_baseline(
            ref=ref, entry=entry, create=create, expected_revision=expected_revision,
            idempotency_key=idempotency_key, req_sha=req_sha, engine=self._engine,
        )

        return self._jobs.run_with_progress(
            "creo_assemble",
            lambda report, cancel_ev: self._run_locked(
                ref=ref, entry=entry, create=create, actions=act_list, check_interference=check_interference,
                allowlist=interference_allowlist, verify_mating_pairs=verify_mating_pairs,
                kinematic_sweep=kinematic_sweep, idempotency_key=idempotency_key,
                request_sha256=req_sha, started=started, report=report, cancel_event=cancel_ev,
            ),
            sync_budget_s=self._sync_budget_s,
            progress_cb=progress_cb,
        )

    def _run_locked(
        self, *, ref: ModelRef, entry: ModelIndexEntry, create: bool, actions: list[dict[str, Any]],
        check_interference: bool, allowlist: list[dict[str, Any]] | None,
        verify_mating_pairs: list[str] | None, kinematic_sweep: dict[str, Any] | None,
        idempotency_key: str | None, request_sha256: str, started: float,
        report: ProgressCallback, cancel_event: threading.Event,
    ) -> dict[str, Any]:
        if cancel_event.is_set():
            raise CreoV2Error(ErrorCode.VALIDATION_ERROR, "Assembly transaction cancelled before start.", stage="cancelled")
        report("checkpoint", 0.30)
        cp, locked = acquire_write_lock_and_checkpoint(ref=ref, entry=entry, owner="creo_assemble", store=self._store)
        try:
            report("native_assemble", 0.50)
            res = self._engine.assemble(
                ref, create=create, actions=actions, check_interference=check_interference,
                compute_clearance=check_interference or bool(verify_mating_pairs),
                interference_allowlist=allowlist, kinematic_sweep=kinematic_sweep,
                work_dir=str(self._store.root_dir()), timeout_s=self._native_timeout_s,
            )
        except CreoV2Error as exc:
            if exc.error.code in (ErrorCode.UNKNOWN_OUTCOME, ErrorCode.DAEMON_UNAVAILABLE):
                escalate_unknown_outcome(ref=ref, entry=locked, cp=cp, owner="creo_assemble", reason=exc.error.message, store=self._store)
                raise CreoV2Error(
                    ErrorCode.UNKNOWN_OUTCOME, exc.error.message, stage=exc.error.stage,
                    rollback=RollbackStatus(attempted=False, succeeded=False, model_unchanged=False, current_revision=entry.revision),
                    guide_topic="error_recovery",
                ) from exc
            rb = rollback_or_escalate(ref=ref, original=entry, locked=locked, cp=cp, create=create, owner="creo_assemble", cause=exc, engine=self._engine, store=self._store)
            raise CreoV2Error(exc.error.code, exc.error.message, stage=exc.error.stage, rollback=rb, fix_hint=exc.error.fix_hint) from exc

        report("verifying_interference", 0.82)
        verdict, failed_cnt, intent_cnt, all_intf_rows = _evaluate_interference_matrix(res.interference, allowlist)
        min_clr = min((c.clearance_mm for c in res.clearances), default=None)

        new_rev = entry.revision + 1
        compact: dict[str, Any] = {
            "ok": True,
            "model": {"ref": ref.ref, "revision": new_rev, "state_hash": res.model.state_hash},
            "summary": res.summary.to_compact_dict(),
            "changes": {"placed": [], "removed": []},
            "components_count": len(res.components),
            "bom_items": len(res.bom_summary),
            "interference": {"verdict": verdict, "failed": failed_cnt, "intent": intent_cnt, "items": []},
            "verified": {"saved_reloaded": res.saved_reloaded},
            "elapsed_ms": res.elapsed_ms or int((time.monotonic() - started) * 1000),
        }
        if min_clr is not None:
            compact["min_clearance_mm"] = round(min_clr, 4)

        all_mp_checks: list[dict[str, Any]] | None = None
        if verify_mating_pairs:
            skel = self._store.load_skeleton()
            mp_verdict, all_mp_checks = _verify_mating_pairs(
                verify_mating_pairs, skel.mating_pairs, res.components, res.interference.items, res.clearances, allowlist
            )
            compact["mating_pairs"] = {"verdict": mp_verdict, "checks": []}
        if res.kinematic_sweep is not None:
            ks = res.kinematic_sweep
            ks_summary: dict[str, Any] = {
                "instance": ks.instance_name, "type": ks.joint_type, "unit": ks.unit,
                "steps": ks.steps_evaluated, "verdict": ks.verdict,
                "min_clearance_mm": ks.min_clearance_mm,
            }
            if ks.first_collision_value is not None:
                ks_summary["first_collision_at"] = ks.first_collision_value
                ks_summary["first_collision_pair"] = ks.first_collision_pair
                ks_summary["first_collision_vol_mm3"] = ks.first_collision_volume_mm3
            if ks.restored_value is not None:
                ks_summary["restored_to"] = ks.restored_value
            compact["kinematic_sweep"] = ks_summary

        compact, was_truncated = _fit_assemble_envelope(
            compact, all_intf_rows, all_mp_checks, res.placed, res.removed, res.snapshots
        )
        if was_truncated or failed_cnt > 0:
            full_report: dict[str, Any] = {
                "target": ref.ref,
                "revision": new_rev,
                "components_count": len(res.components),
                "interference": {"verdict": verdict, "failed": failed_cnt, "intent": intent_cnt, "items": all_intf_rows},
                "clearances": [c.model_dump() for c in res.clearances],
                "mating_pairs": all_mp_checks or [],
                "placed": res.placed,
                "removed": res.removed,
                "snapshots": res.snapshots,
            }
            rpath = self._store.save_report(f"asm_{ref.model_name}_r{new_rev}", full_report)
            try:
                rel_rp = rpath.resolve().relative_to(self._store.root_dir().resolve()).as_posix()
            except ValueError:
                rel_rp = str(rpath)
            compact["report_path"] = rel_rp
            if was_truncated:
                compact["truncated"] = True

        commit_entry(ref=ref, prev=entry, new_rev=new_rev, state_hash=res.model.state_hash, cp=cp, idempotency_key=idempotency_key, req_sha=request_sha256, receipt=compact, store=self._store)
        return compact
