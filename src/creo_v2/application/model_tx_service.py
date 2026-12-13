"""ModelTxService: atomic part write transaction state machine (locks, idempotency, checkpoint, rollback, mirror/split)."""

from __future__ import annotations

import inspect
import tempfile
import threading
import time
import uuid
from pathlib import Path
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
from creo_v2.compiler import compile_model_plan
from creo_v2.compiler.healing_compiler import plan_surgical_heal
from creo_v2.domain.errors import CreoV2Error, ErrorCode, RollbackStatus
from creo_v2.domain.models import (
    LockState,
    MaterialProfile,
    ModelIdentity,
    ModelReceipt,
    ModelRef,
    ModelSummary,
    ModelType,
    PartProfile,
    SurfaceFinish,
    VerificationSummary,
    strip_creo_version_suffix,
)
from creo_v2.ports.creo_engine import CreoEnginePort, EngineExecResult
from creo_v2.ports.media import ProgressCallback
from creo_v2.ports.workspace_store import ModelIndexEntry, WorkspaceStorePort


def _to_float3(val: Any) -> tuple[float, float, float]:
    if isinstance(val, (list, tuple)) and len(val) == 3:
        return (float(val[0]), float(val[1]), float(val[2]))
    return (0.0, 0.0, 0.0)


def _supports_kwarg(fn: Any, kwarg: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for param in sig.parameters.values():
        if param.name == kwarg or param.kind == inspect.Parameter.VAR_KEYWORD:
            return True
    return False


def _canonical_child_ref(raw_ref: str, store: WorkspaceStorePort) -> ModelRef:
    """Normalize workspace-local absolute/versioned child path into clean workspace-relative ref."""
    parsed = ModelRef.parse(raw_ref)
    stripped = Path(strip_creo_version_suffix(str(store.resolve_model_path(parsed))))
    try:
        rel = stripped.relative_to(store.root_dir()).as_posix()
        return ModelRef.parse(rel, default_type=parsed.model_type)
    except ValueError:
        return ModelRef.parse(strip_creo_version_suffix(parsed.ref), default_type=parsed.model_type)


def _normalize_produced_receipt(raw: dict[str, Any], store: WorkspaceStorePort) -> ModelReceipt | None:
    """Normalize either a nested ModelReceipt dict or C++ v2 flat {ref,name,state_hash,summary} and index it."""
    if isinstance(raw.get("model"), dict):
        try:
            rec = ModelReceipt.model_validate(raw)
        except Exception:
            return None
        child_ref = _canonical_child_ref(rec.model.ref, store)
        next_rev = max(1, rec.model.revision or (store.get_model_entry(child_ref).revision + 1))
        store.save_model_entry(child_ref, ModelIndexEntry(ref=child_ref.ref, revision=next_rev, state_hash=rec.model.state_hash, lock=LockState(status="unlocked")))
        return rec.model_copy(update={"model": rec.model.model_copy(update={"ref": child_ref.ref, "revision": next_rev})})

    ref_str = raw.get("ref") or raw.get("path") or raw.get("name")
    if not isinstance(ref_str, str) or not ref_str.strip():
        return None
    child_ref = _canonical_child_ref(ref_str, store)
    next_rev = max(1, store.get_model_entry(child_ref).revision + 1)
    sh = str(raw.get("state_hash") or "")
    raw_sum = raw.get("summary")
    sum_raw: dict[str, Any] = raw_sum if isinstance(raw_sum, dict) else {}
    summary = ModelSummary(
        solid=bool(sum_raw.get("solid", True)), volume_mm3=float(sum_raw.get("volume_mm3", 0.0)),
        area_mm2=float(sum_raw.get("area_mm2", 0.0)), bbox_mm=_to_float3(sum_raw.get("bbox_mm")),
        features=int(sum_raw.get("features", 0)), bodies=int(sum_raw.get("bodies", 1)),
        accuracy_mm=float(sum_raw.get("accuracy_mm", 0.001)),
    )
    store.save_model_entry(child_ref, ModelIndexEntry(ref=child_ref.ref, revision=next_rev, state_hash=sh, lock=LockState(status="unlocked")))
    return ModelReceipt(
        ok=True, model=ModelIdentity(ref=child_ref.ref, revision=next_rev, state_hash=sh),
        summary=summary, verified=VerificationSummary(saved_reloaded=True, assertions_passed=True),
    )


class ModelTxService:
    """Orchestrates atomic Creo part creation, macro execution, mirror/split/import, and edits."""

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

    def _fetch_existing_feature_history(
        self, ref: ModelRef, *, create: bool, part_profile: PartProfile
    ) -> tuple[set[str], list[dict[str, Any]]]:
        """Lightweight tree query on edits so cross-tx thin_shell pre-checks see prior draft/round/split."""
        if create or part_profile == "raw":
            return set(), []
        try:
            tree = self._engine.inspect(ref, level="tree", page=1, limit=200)
        except Exception:
            return set(), []
        items = [item for item in tree.items if isinstance(item, dict)]
        names = {
            str(n).strip()
            for item in items
            if isinstance((n := item.get("name") or item.get("label")), str) and n.strip()
        }
        return names, items

    def execute_model_tx(
        self, *, target: str | dict[str, Any] | ModelRef, ops: list[dict[str, Any]] | str,
        create: bool = False, model_type: ModelType | None = None, part_profile: PartProfile = "thin_shell",
        material_profile: MaterialProfile = "ABS", surface_finish: SurfaceFinish = "spark_erode",
        expected_revision: int | None = None, idempotency_key: str | None = None,
        dry_run: bool = False, verify: dict[str, Any] | None = None,
        auto_heal: bool = True,
        progress_cb: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        started = time.monotonic()

        def _notify(stage: str, prog: float) -> None:
            if progress_cb is not None:
                try:
                    progress_cb(stage, prog)
                except Exception:
                    pass

        _notify("compiling", 0.1)
        ref = ModelRef.parse(target, default_type=model_type or "part")
        effective_type: ModelType = model_type or ref.model_type
        verify_opts = dict(verify) if verify else {}
        skeleton = self._store.load_skeleton()
        entry = self._store.get_model_entry(ref)

        existing_names, existing_history = self._fetch_existing_feature_history(
            ref, create=create, part_profile=part_profile
        )
        compile_kwargs: dict[str, Any] = {
            "part_profile": part_profile,
            "material_profile": material_profile,
            "surface_finish": surface_finish,
            "create": create,
            "current_revision": 0 if create else expected_revision,
            "existing_features": existing_names or None,
            "skeleton": skeleton,
        }
        if existing_history and _supports_kwarg(compile_model_plan, "existing_feature_history"):
            compile_kwargs["existing_feature_history"] = existing_history
        compiled = compile_model_plan(ops, **compile_kwargs)
        native_ops = compiled.to_native_ops()

        req_sha = request_digest({
            "ref": ref.normalized_key, "create": create, "model_type": effective_type,
            "part_profile": part_profile, "material_profile": material_profile,
            "expected_revision": expected_revision, "ops": native_ops, "verify": verify_opts,
        })
        if not dry_run and (cached := check_idempotency_only(entry=entry, idempotency_key=idempotency_key, req_sha=req_sha)) is not None:
            _notify("done", 1.0)
            return cached

        _notify("guard_check", 0.25)
        check_create_or_revision(ref=ref, create=create, expected_revision=expected_revision, engine=self._engine, store=self._store)
        unverified_count = self._check_draft_dim_gate(ref=ref, skeleton_dims=skeleton.dimensions, allow_draft_dims=bool(verify_opts.get("allow_draft_dims", False)))

        if dry_run:
            _notify("done", 1.0)
            return {
                "ok": True, "dry_run": True,
                "model": {"ref": ref.ref, "revision": entry.revision, "state_hash": entry.state_hash},
                "ops_count": len(native_ops), "macros_lowered": compiled.macros_lowered,
                "detected_route": compiled.process_report.detected_route,
                "warnings": compiled.warnings[:5], "unverified_critical_dims_count": unverified_count,
                "elapsed_ms": int((time.monotonic() - started) * 1000),
            }

        check_idempotency_lock_and_baseline(
            ref=ref, entry=entry, create=create, expected_revision=expected_revision,
            idempotency_key=idempotency_key, req_sha=req_sha, engine=self._engine,
        )

        return self._jobs.run_with_progress(
            "creo_model",
            lambda report, cancel_ev: self._execute_locked_tx(
                ref=ref, entry=entry, create=create, model_type=effective_type, native_ops=native_ops,
                verify_opts=verify_opts, idempotency_key=idempotency_key, request_sha256=req_sha,
                warnings=compiled.warnings, unverified_critical_count=unverified_count, started=started,
                auto_heal=auto_heal, existing_history=existing_history,
                report=report, cancel_event=cancel_ev,
            ),
            sync_budget_s=self._sync_budget_s,
            progress_cb=progress_cb,
        )

    @staticmethod
    def _check_draft_dim_gate(*, ref: ModelRef, skeleton_dims: dict[str, Any], allow_draft_dims: bool) -> int:
        if not skeleton_dims:
            return 0
        unverified = [
            k for k, d in skeleton_dims.items()
            if not d.is_factory_ready and (d.part_id is None or d.part_id.lower() == ref.model_name.lower())
        ]
        if unverified and not allow_draft_dims:
            raise CreoV2Error(
                ErrorCode.VALIDATION_ERROR,
                f"Blocked by dimension confidence gate: {len(unverified)} critical dims unverified ({', '.join(unverified[:4])}).",
                stage="guard_confidence", guide_topic="sop",
                fix_hint="Verify via caliper_blueprint, or pass verify={'allow_draft_dims': True} for draft preview.",
            )
        return len(unverified)

    def _dispatch_native_ops(
        self, *, ref: ModelRef, create: bool, model_type: ModelType, native_ops: list[dict[str, Any]],
        verify_opts: dict[str, Any], preview_req_path: str | None, timeout_s: float,
    ) -> EngineExecResult:
        if len(native_ops) == 1 and native_ops[0].get("op") == "mirror_part":
            p = native_ops[0]
            return self._engine.mirror_part(
                ref, output_path=str(p["output_path"]), mirror_plane=p.get("mirror_plane", "RIGHT"),
                mode=str(p.get("mode", "shell_pair_mirror")), strategy=str(p.get("strategy", "auto")),
                break_dependency=bool(p.get("break_dependency", False)), overwrite=bool(p.get("overwrite", False)),
                timeout_s=timeout_s,
            )
        if len(native_ops) == 1 and native_ops[0].get("op") == "split_bodies":
            p = native_ops[0]
            return self._engine.split_bodies(
                ref, output_dir=str(p["output_dir"]), mode=str(p.get("mode", "independent")),
                break_dependency=bool(p.get("break_dependency", False)), bodies=p.get("bodies"),
                assemble_into=p.get("assemble_into"), overwrite=bool(p.get("overwrite", False)),
                timeout_s=timeout_s,
            )
        if len(native_ops) == 1 and native_ops[0].get("op") == "import_geometry":
            p = native_ops[0]
            file_path = str(p.get("file_path") or p.get("path") or "")
            if hasattr(self._engine, "import_geometry") and file_path:
                return self._engine.import_geometry(
                    ref, file_path=file_path,
                    fmt=str(p["format"]) if isinstance(p.get("format"), str) else None,
                    work_dir=str(self._store.root_dir()), timeout_s=timeout_s,
                )
        return self._engine.execute_plan(
            ref, create=create, model_type=model_type, ops=native_ops,
            verify=verify_opts or None, work_dir=str(self._store.root_dir()),
            render_preview_path=preview_req_path, timeout_s=timeout_s,
        )

    def _reset_before_heal_retry(self, *, ref: ModelRef, create: bool, cp: Any) -> None:
        """Restore clean baseline in Creo memory/disk before executing a surgical heal retry."""
        try:
            if create:
                self._engine.session_action("erase", target=ref, force_erase=True)
                dest = self._store.resolve_model_path(ref)
                if dest.is_file():
                    dest.unlink(missing_ok=True)
            else:
                restored = self._store.restore_checkpoint_file(cp, ref)
                self._engine.restore_from_checkpoint(ref, str(restored))
        except Exception:
            pass

    def _execute_locked_tx(
        self, *, ref: ModelRef, entry: ModelIndexEntry, create: bool, model_type: ModelType,
        native_ops: list[dict[str, Any]], verify_opts: dict[str, Any], idempotency_key: str | None,
        request_sha256: str, warnings: list[str], unverified_critical_count: int, started: float,
        auto_heal: bool = True, existing_history: list[dict[str, Any]] | None = None,
        report: ProgressCallback, cancel_event: threading.Event,
    ) -> dict[str, Any]:
        if cancel_event.is_set():
            raise CreoV2Error(ErrorCode.VALIDATION_ERROR, "Model transaction cancelled before start.", stage="cancelled")
        report("checkpoint", 0.35)
        cp, locked = acquire_write_lock_and_checkpoint(ref=ref, entry=entry, owner="creo_model", store=self._store)
        preview_req_path: str | None = None
        if verify_opts.get("render_preview") is True:
            prev_dir = Path(tempfile.gettempdir()) / "creo_v2_previews"
            prev_dir.mkdir(parents=True, exist_ok=True)
            preview_req_path = str(prev_dir / f"{ref.model_name}_{uuid.uuid4().hex[:8]}.jpg")

        raw_max_rounds = verify_opts.get("max_heal_rounds", 3)
        max_heal_rounds = max(0, min(5, int(raw_max_rounds))) if auto_heal else 0
        current_ops = list(native_ops)
        healing_log: list[dict[str, Any]] = []
        heal_warnings: list[str] = []
        exec_res: EngineExecResult | None = None

        try:
            for round_idx in range(max_heal_rounds + 1):
                if cancel_event.is_set():
                    raise CreoV2Error(ErrorCode.VALIDATION_ERROR, "Model transaction cancelled during heal loop.", stage="cancelled")
                stage_lbl = "native_exec" if round_idx == 0 else f"surgical_heal_retry_{round_idx}"
                report(stage_lbl, min(0.85, 0.45 + 0.12 * round_idx))
                try:
                    exec_res = self._dispatch_native_ops(
                        ref=ref, create=create, model_type=model_type, native_ops=current_ops,
                        verify_opts=verify_opts, preview_req_path=preview_req_path,
                        timeout_s=self._native_timeout_s,
                    )
                    if not (exec_res.ok and exec_res.saved_reloaded and exec_res.assertions_passed):
                        raise CreoV2Error(ErrorCode.ASSERTION_FAILED, "Post-write reload or assertion verification failed.", stage="save_and_verify")
                    break
                except CreoV2Error as exc:
                    if exc.error.code in (ErrorCode.UNKNOWN_OUTCOME, ErrorCode.DAEMON_UNAVAILABLE, ErrorCode.TOOLKIT_BUSY):
                        raise
                    if not auto_heal or round_idx >= max_heal_rounds:
                        raise
                    err_details: dict[str, Any] = dict(exc.error.details)
                    err_details.setdefault("code", exc.error.code.value)
                    err_details.setdefault("message", exc.error.message)
                    err_details.setdefault("stage", exc.error.stage)
                    if exc.error.op_index is not None:
                        err_details.setdefault("op_index", exc.error.op_index)
                    if exc.error.op_label:
                        err_details.setdefault("op_label", exc.error.op_label)
                    plan = plan_surgical_heal(
                        current_ops,
                        err_details,
                        attempt=round_idx + 1,
                        max_attempts=max_heal_rounds,
                        existing_history=existing_history,
                    )
                    if not plan.can_retry or not plan.patched_ops:
                        raise
                    report(f"surgical_heal_r{round_idx + 1}:{plan.strategy_name}", min(0.82, 0.50 + 0.10 * (round_idx + 1)))
                    healing_log.append({
                        "round": round_idx + 1,
                        "strategy": plan.strategy_name,
                        "op_index": plan.failed_op_index,
                        "action": plan.action_taken[:120],
                    })
                    heal_warnings.extend(plan.warnings)
                    current_ops = plan.patched_ops
                    self._reset_before_heal_retry(ref=ref, create=create, cp=cp)
        except CreoV2Error as exc:
            if exc.error.code in (ErrorCode.UNKNOWN_OUTCOME, ErrorCode.DAEMON_UNAVAILABLE):
                escalate_unknown_outcome(ref=ref, entry=locked, cp=cp, owner="creo_model", reason=exc.error.message, store=self._store)
                raise CreoV2Error(
                    ErrorCode.UNKNOWN_OUTCOME, exc.error.message, stage=exc.error.stage,
                    op_index=exc.error.op_index, op_label=exc.error.op_label,
                    rollback=RollbackStatus(attempted=False, succeeded=False, model_unchanged=False, current_revision=entry.revision),
                    fix_hint="Reconcile via creo_recover(action='inspect_lock|reconcile_accept|reconcile_rollback').",
                    guide_topic="error_recovery",
                ) from exc
            rb = rollback_or_escalate(ref=ref, original=entry, locked=locked, cp=cp, create=create, owner="creo_model", cause=exc, engine=self._engine, store=self._store)
            fail_details = dict(exc.error.details)
            if healing_log:
                fail_details["healing_attempted"] = len(healing_log)
            raise CreoV2Error(
                exc.error.code, exc.error.message, stage=exc.error.stage, op_index=exc.error.op_index,
                op_label=exc.error.op_label, rollback=rb, candidates=exc.error.candidates,
                fix_hint=exc.error.fix_hint, guide_topic=exc.error.guide_topic,
                details=fail_details if len(fail_details) <= 8 else {"error_category": fail_details.get("error_category"), "healing_attempted": len(healing_log)},
            ) from exc
        except Exception as exc:
            escalate_unknown_outcome(ref=ref, entry=locked, cp=cp, owner="creo_model", reason=f"Unhandled failure: {exc}", store=self._store)
            raise CreoV2Error(
                ErrorCode.UNKNOWN_OUTCOME, f"Unhandled failure during write transaction: {exc}", stage="native_exec",
                rollback=RollbackStatus(attempted=False, succeeded=False, model_unchanged=False, current_revision=entry.revision),
                guide_topic="error_recovery",
            ) from exc

        assert exec_res is not None
        report("committing", 0.90)
        new_rev = entry.revision + 1
        produced = [r for pm in exec_res.produced_models if isinstance(pm, dict) and (r := _normalize_produced_receipt(pm, self._store)) is not None]
        final_hash = exec_res.model.state_hash or exec_res.fingerprint.feature_digest or entry.state_hash
        merged_warnings = [*warnings, *heal_warnings]
        receipt = ModelReceipt(
            ok=True,
            model=ModelIdentity(ref=ref.ref, revision=new_rev, state_hash=final_hash),
            summary=exec_res.summary, changes=exec_res.changes,
            verified=VerificationSummary(saved_reloaded=exec_res.saved_reloaded, assertions_passed=exec_res.assertions_passed, unverified_critical_dims_count=unverified_critical_count),
            produced_models=produced, warnings=merged_warnings,
            elapsed_ms=exec_res.elapsed_ms or int((time.monotonic() - started) * 1000),
        )
        compact = receipt.to_compact_dict()
        if exec_res.preview_path:
            compact["preview_path"] = exec_res.preview_path
        if healing_log:
            compact["healed"] = True
            compact["healing_rounds"] = len(healing_log)
            compact["healing_log"] = [
                {"r": h["round"], "strategy": h["strategy"], "action": h["action"][:64]}
                for h in healing_log[:3]
            ]
            hpath = self._store.save_report(
                f"heal_{ref.model_name}_r{new_rev}",
                {"target": ref.ref, "revision": new_rev, "healing_log": healing_log, "final_ops": current_ops},
            )
            try:
                compact["healing_report"] = hpath.resolve().relative_to(self._store.root_dir().resolve()).as_posix()
            except ValueError:
                compact["healing_report"] = str(hpath)
        for k in ("strategy_used", "symmetry_check", "assembly"):
            if k in exec_res.extra_meta:
                compact[k] = exec_res.extra_meta[k]
        commit_entry(ref=ref, prev=entry, new_rev=new_rev, state_hash=receipt.model.state_hash, cp=cp, idempotency_key=idempotency_key, req_sha=request_sha256, receipt=compact, store=self._store)
        return compact
