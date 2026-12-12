"""RecoverService: lock inspection, UNKNOWN_OUTCOME reconciliation, worker rebuild, and callback wizard."""

from __future__ import annotations

from typing import Any

from creo_v2.domain.errors import CreoV2Error, ErrorCode
from creo_v2.domain.models import LockState, ModelRef
from creo_v2.ports.creo_engine import CreoEnginePort
from creo_v2.ports.workspace_store import WorkspaceStorePort

VALID_RECOVER_ACTIONS = frozenset(
    {"inspect_lock", "reconcile_accept", "reconcile_rollback", "rebuild_worker", "setup_callback"}
)


class RecoverService:
    """Isolates infrequent recovery, lock reconciliation, and callback setup operations."""

    def __init__(self, engine: CreoEnginePort, store: WorkspaceStorePort) -> None:
        self._engine = engine
        self._store = store

    def recover(
        self, *, action: str, target: str | dict[str, Any] | ModelRef | None = None, apply: bool = False
    ) -> dict[str, Any]:
        if action not in VALID_RECOVER_ACTIONS:
            raise CreoV2Error(
                ErrorCode.VALIDATION_ERROR,
                f"Invalid recover action '{action}'. Allowed: {', '.join(sorted(VALID_RECOVER_ACTIONS))}.",
                stage="recover", guide_topic="error_recovery",
            )

        if action == "inspect_lock":
            if target is not None:
                ref = ModelRef.parse(target)
                entry = self._store.get_model_entry(ref)
                return {
                    "ok": True, "action": action,
                    "model": {"ref": ref.ref, "revision": entry.revision, "state_hash": entry.state_hash},
                    "lock": entry.lock.model_dump(exclude_none=True),
                    "last_checkpoint": entry.last_checkpoint,
                }
            locks = self._store.list_locks()
            return {
                "ok": True, "action": action, "locked_count": len(locks),
                "locks": [
                    {"ref": e.ref, "revision": e.revision, "status": e.lock.status, "reason": e.lock.reason, "checkpoint_id": e.lock.checkpoint_id}
                    for e in locks[:10]
                ],
            }

        if action == "reconcile_accept":
            if target is None:
                raise CreoV2Error(ErrorCode.VALIDATION_ERROR, "reconcile_accept requires 'target'.", stage="recover")
            ref = ModelRef.parse(target)
            entry = self._store.get_model_entry(ref)
            live = self._engine.inspect(ref, level="summary")
            updated = entry.model_copy(
                update={"revision": entry.revision + 1, "state_hash": live.model.state_hash or entry.state_hash, "lock": LockState(status="unlocked")}
            )
            self._store.save_model_entry(ref, updated)
            return {
                "ok": True, "action": action,
                "model": {"ref": ref.ref, "revision": updated.revision, "state_hash": updated.state_hash},
                "lock_status": "unlocked",
            }

        if action == "reconcile_rollback":
            if target is None:
                raise CreoV2Error(ErrorCode.VALIDATION_ERROR, "reconcile_rollback requires 'target'.", stage="recover")
            ref = ModelRef.parse(target)
            entry = self._store.get_model_entry(ref)
            cp_id = entry.lock.checkpoint_id or entry.last_checkpoint
            if not cp_id:
                raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"No checkpoint recorded for '{ref.ref}'; use reconcile_accept instead.", stage="recover")
            cp = self._store.get_checkpoint(cp_id)
            if cp is None:
                raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"Checkpoint '{cp_id}' was not found on disk.", stage="recover")
            restored = self._store.restore_checkpoint_file(cp, ref)
            reloaded = self._engine.restore_from_checkpoint(ref, str(restored))
            updated = entry.model_copy(
                update={"revision": cp.revision, "state_hash": reloaded.model.state_hash or cp.state_hash, "lock": LockState(status="unlocked")}
            )
            self._store.save_model_entry(ref, updated)
            return {
                "ok": True, "action": action, "restored_checkpoint": cp_id,
                "model": {"ref": ref.ref, "revision": updated.revision, "state_hash": updated.state_hash},
                "lock_status": "unlocked",
            }

        if action == "setup_callback":
            res = self._engine.setup_callback(apply=apply)
            readiness = str(res.get("readiness") or ("ready" if res.get("configured") else "unknown"))
            requires_restart = bool(
                res["requires_creo_restart"] if "requires_creo_restart" in res else (apply or readiness != "ready")
            )
            instruction = str(
                res.get("instruction")
                or "Add protkdat to config.pro and restart Creo once (not required for hard-surface plastic toys)."
            )[:180]
            out: dict[str, Any] = {
                "ok": True, "action": action, "readiness": readiness,
                "requires_creo_restart": requires_restart,
                "config_pro_updated": bool(res.get("config_pro_updated", res.get("configured", False))),
                "instruction": instruction,
            }
            for key in ("reason", "protkdat_line", "config_pro_path"):
                val = res.get(key)
                if isinstance(val, str) and val:
                    out[key] = val[:240]
            return out

        return {
            "ok": True, "action": "rebuild_worker",
            "guidance": "Run tools/build_worker.ps1 (or VS2022 vcvars64) to rebuild build/creo_worker.exe, then call creo_session(action='restart_daemon').",
        }
