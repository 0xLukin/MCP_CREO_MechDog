"""AssembleService: multi-level nested assembly, three-tier interference matrix, and mating_pairs verification."""

from __future__ import annotations

import math
import time
from typing import Any

from creo_v2.application.job_manager import DEFAULT_SYNC_BUDGET_SECONDS, JobManager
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
from creo_v2.ports.workspace_store import ModelIndexEntry, WorkspaceStorePort

VALID_ACTIONS = frozenset({"place", "remove", "snapshot"})
VALID_CONSTRAINT_TYPES = frozenset({"default", "csys", "mate", "align", "pin", "slider"})
VALID_SNAPSHOT_OPS = frozenset({"create", "apply", "update", "delete", "list"})
COAXIAL_TOL_MM = 0.01
AXIS_COS_TOL = math.cos(math.radians(0.5))


def _norm_part(name: str) -> str:
    base = name.replace("\\", "/").rsplit("/", 1)[-1].lower()
    for ext in (".prt", ".asm"):
        if ext in base:
            base = base.split(ext, 1)[0]
    return base


def _pair_key(a: str, b: str) -> tuple[str, str]:
    na, nb = _norm_part(a), _norm_part(b)
    return (na, nb) if na <= nb else (nb, na)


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
    if not isinstance(sweep.get("instance_name"), str) or not str(sweep["instance_name"]).strip():
        raise CreoV2Error(ErrorCode.VALIDATION_ERROR, "kinematic_sweep requires non-empty 'instance_name'.", stage="offline_compile")
    step = sweep.get("step", 15.0)
    if isinstance(step, bool) or not isinstance(step, (int, float)) or float(step) <= 0:
        raise CreoV2Error(ErrorCode.VALIDATION_ERROR, "kinematic_sweep 'step' must be > 0.", stage="offline_compile")
    start, end = sweep.get("start", 0.0), sweep.get("end", 180.0)
    if not isinstance(start, (int, float)) or not isinstance(end, (int, float)):
        raise CreoV2Error(ErrorCode.VALIDATION_ERROR, "kinematic_sweep 'start' and 'end' must be numeric.", stage="offline_compile")


def _evaluate_interference_matrix(
    raw: InterferenceSummary, allowlist: list[dict[str, Any]] | None
) -> tuple[str, int, int, list[dict[str, Any]]]:
    """Enforce blueprint 5.4 three-tier interference rules (FAIL / PASS_WITH_INTENT / PASS)."""
    allow_map: dict[tuple[str, str], tuple[float, str]] = {}
    for entry in allowlist or []:
        pair = entry.get("pair")
        if isinstance(pair, (list, tuple)) and len(pair) == 2:
            cap = min(float(entry.get("max_volume_mm3", INTENT_INTERFERENCE_MAX_MM3)), INTENT_INTERFERENCE_MAX_MM3)
            allow_map[_pair_key(str(pair[0]), str(pair[1]))] = (cap, str(entry.get("reason") or "allowed_intent"))

    failed_cnt, intent_cnt = 0, 0
    compact_items: list[dict[str, Any]] = []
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
        if len(compact_items) < 6:
            row: dict[str, Any] = {"pair": [item.part_1, item.part_2], "vol_mm3": round(item.volume_mm3, 4), "status": verdict}
            if verdict == "PASS_WITH_INTENT" and allowed is not None:
                row["reason"] = allowed[1][:40]
            compact_items.append(row)

    overall = "FAIL" if failed_cnt > 0 else ("PASS_WITH_INTENT" if intent_cnt > 0 else "PASS")
    return overall, failed_cnt, intent_cnt, compact_items


def _verify_mating_pairs(
    requested_ids: list[str],
    mating_pairs: dict[str, MatingPairSpec],
    components: list[AssembledComponent],
    intf_items: list[InterferenceItem],
    clearances: list[ClearanceItem],
    allowlist: list[dict[str, Any]] | None,
) -> tuple[str, list[dict[str, Any]]]:
    """Verify coaxiality (<0.01mm), male/female presence & orientation, and tolerance compliance."""
    target_ids = sorted(mating_pairs) if requested_ids == ["*"] else requested_ids
    comp_map: dict[str, AssembledComponent] = {_norm_part(c.model_name): c for c in components}
    intf_by_pair: dict[tuple[str, str], float] = {_pair_key(i.part_1, i.part_2): i.volume_mm3 for i in intf_items}
    clr_by_pair: dict[tuple[str, str], float] = {_pair_key(c.part_1, c.part_2): c.clearance_mm for c in clearances}
    allow_pairs = {_pair_key(str(e["pair"][0]), str(e["pair"][1])) for e in (allowlist or []) if isinstance(e.get("pair"), (list, tuple)) and len(e["pair"]) == 2}

    checks: list[dict[str, Any]] = []
    any_fail = False
    for pid in target_ids:
        spec = mating_pairs.get(pid)
        if spec is None:
            any_fail = True
            checks.append({"pair_id": pid, "status": "FAIL", "issue": "pair_not_in_skeleton"})
            continue
        male_c, fem_c = comp_map.get(_norm_part(spec.male_part)), comp_map.get(_norm_part(spec.female_part))
        if male_c is None or fem_c is None:
            any_fail = True
            checks.append({"pair_id": pid, "status": "FAIL", "issue": "missing_component"})
            continue

        coax_err = 0.0
        if male_c.transform_4x4 and fem_c.transform_4x4 and len(male_c.transform_4x4) == 4 and len(fem_c.transform_4x4) == 4:
            mp, fp = _transform_point(male_c.transform_4x4, spec.center_xyz_mm), _transform_point(fem_c.transform_4x4, spec.center_xyz_mm)
            ma, fa = _transform_vec(male_c.transform_4x4, spec.axis), _transform_vec(fem_c.transform_4x4, spec.axis)
            dot = abs(ma[0] * fa[0] + ma[1] * fa[1] + ma[2] * fa[2])
            coax_err = _coaxial_distance_mm(mp, ma, fp)
            if dot < AXIS_COS_TOL or coax_err >= COAXIAL_TOL_MM:
                any_fail = True
                checks.append({"pair_id": pid, "status": "FAIL", "coax_mm": round(coax_err, 4), "issue": "coaxial_drift"})
                continue

        pk = _pair_key(spec.male_part, spec.female_part)
        vol = intf_by_pair.get(pk, 0.0)
        if vol > 0.0 and not (pk in allow_pairs and vol <= INTENT_INTERFERENCE_MAX_MM3 + 1e-6):
            any_fail = True
            checks.append({"pair_id": pid, "status": "FAIL", "vol_mm3": round(vol, 4), "issue": "illegal_interference"})
            continue
        if spec.fit_category == FitCategory.MOVING_JOINT and pk in clr_by_pair and clr_by_pair[pk] < MOVING_JOINT_MIN_CLEARANCE_MM - 1e-6:
            any_fail = True
            checks.append({"pair_id": pid, "status": "FAIL", "clr_mm": round(clr_by_pair[pk], 4), "issue": "tight_moving_joint"})
            continue
        checks.append({"pair_id": pid, "status": "PASS", "coax_mm": round(coax_err, 4)})

    return ("FAIL" if any_fail else "PASS"), checks[:8]


class AssembleService:
    """Atomic multi-level assembly orchestrator with three-tier interference and mating_pairs verification."""

    def __init__(
        self, engine: CreoEnginePort, store: WorkspaceStorePort, jobs: JobManager,
        *, sync_budget_s: float = DEFAULT_SYNC_BUDGET_SECONDS,
    ) -> None:
        self._engine = engine
        self._store = store
        self._jobs = jobs
        self._sync_budget_s = sync_budget_s

    def execute_assemble(
        self, *, target: str | dict[str, Any] | ModelRef, actions: list[dict[str, Any]] | None = None,
        create: bool = False, expected_revision: int | None = None, idempotency_key: str | None = None,
        check_interference: bool = True, interference_allowlist: list[dict[str, Any]] | None = None,
        verify_mating_pairs: list[str] | None = None, kinematic_sweep: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        started = time.monotonic()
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

        return self._jobs.run_sync_or_async(
            "creo_assemble",
            lambda: self._run_locked(
                ref=ref, entry=entry, create=create, actions=act_list, check_interference=check_interference,
                allowlist=interference_allowlist, verify_mating_pairs=verify_mating_pairs,
                kinematic_sweep=kinematic_sweep, idempotency_key=idempotency_key,
                request_sha256=req_sha, started=started,
            ),
            sync_budget_s=self._sync_budget_s,
        )

    def _run_locked(
        self, *, ref: ModelRef, entry: ModelIndexEntry, create: bool, actions: list[dict[str, Any]],
        check_interference: bool, allowlist: list[dict[str, Any]] | None,
        verify_mating_pairs: list[str] | None, kinematic_sweep: dict[str, Any] | None,
        idempotency_key: str | None, request_sha256: str, started: float,
    ) -> dict[str, Any]:
        cp, locked = acquire_write_lock_and_checkpoint(ref=ref, entry=entry, owner="creo_assemble", store=self._store)
        try:
            res = self._engine.assemble(
                ref, create=create, actions=actions, check_interference=check_interference,
                compute_clearance=check_interference or bool(verify_mating_pairs),
                interference_allowlist=allowlist, kinematic_sweep=kinematic_sweep,
                work_dir=str(self._store.root_dir()), timeout_s=max(self._sync_budget_s + 5.0, 30.0),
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

        verdict, failed_cnt, intent_cnt, intf_compact = _evaluate_interference_matrix(res.interference, allowlist)
        min_clr = min((c.clearance_mm for c in res.clearances), default=None)

        new_rev = entry.revision + 1
        compact: dict[str, Any] = {
            "ok": True,
            "model": {"ref": ref.ref, "revision": new_rev, "state_hash": res.model.state_hash},
            "summary": res.summary.to_compact_dict(),
            "changes": {"placed": res.placed[:8], "removed": res.removed[:8]},
            "components_count": len(res.components),
            "bom_items": len(res.bom_summary),
            "interference": {"verdict": verdict, "failed": failed_cnt, "intent": intent_cnt, "items": intf_compact},
            "verified": {"saved_reloaded": res.saved_reloaded},
            "elapsed_ms": res.elapsed_ms or int((time.monotonic() - started) * 1000),
        }
        if min_clr is not None:
            compact["min_clearance_mm"] = round(min_clr, 4)
        if verify_mating_pairs:
            skel = self._store.load_skeleton()
            mp_verdict, mp_checks = _verify_mating_pairs(
                verify_mating_pairs, skel.mating_pairs, res.components, res.interference.items, res.clearances, allowlist
            )
            compact["mating_pairs"] = {"verdict": mp_verdict, "checks": mp_checks}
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
        if res.snapshots:
            compact["snapshots"] = res.snapshots[:8]

        commit_entry(ref=ref, prev=entry, new_rev=new_rev, state_hash=res.model.state_hash, cp=cp, idempotency_key=idempotency_key, req_sha=request_sha256, receipt=compact, store=self._store)
        return compact
