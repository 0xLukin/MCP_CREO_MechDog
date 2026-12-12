"""Read-only inspection and session services (strictly 0 KB disk write)."""

from __future__ import annotations

from typing import Any

from creo_v2.domain.errors import CreoV2Error, ErrorCode
from creo_v2.domain.models import ModelRef
from creo_v2.ports.creo_engine import CreoEnginePort, SessionSnapshot
from creo_v2.ports.workspace_store import WorkspaceStorePort

VALID_SESSION_ACTIONS = frozenset(
    {"status", "list", "open", "close", "erase", "purge", "restart_daemon"}
)
VALID_INSPECT_LEVELS = frozenset({"summary", "tree", "topology", "mass", "interference"})


class InspectService:
    """Zero-disk-write model inspection and session orchestration."""

    def __init__(self, engine: CreoEnginePort, store: WorkspaceStorePort) -> None:
        self._engine = engine
        self._store = store

    def session(
        self,
        action: str,
        *,
        target: str | dict[str, Any] | ModelRef | None = None,
        work_dir: str | None = None,
    ) -> dict[str, Any]:
        if action not in VALID_SESSION_ACTIONS:
            raise CreoV2Error(
                ErrorCode.VALIDATION_ERROR,
                f"Invalid session action '{action}'. Allowed: {', '.join(sorted(VALID_SESSION_ACTIONS))}.",
                stage="session",
            )
        ref = ModelRef.parse(target) if target is not None else None
        if action == "status":
            snap = self._engine.session_snapshot()
            locks = self._store.list_locks()
            return {
                "ok": True,
                "connected": snap.connected,
                "daemon_state": snap.daemon_state,
                "daemon_pid": snap.daemon_pid,
                "creo_alive": snap.creo_alive,
                "gui_available": snap.gui_available,
                "active_model": snap.active_model,
                "open_models": snap.open_models[:12],
                "work_dir": snap.work_dir,
                "locked_models": [e.ref for e in locks[:8]],
            }
        result = self._engine.session_action(action, target=ref, work_dir=work_dir)
        return {"ok": True, "action": action, **result}

    def session_snapshot(self) -> SessionSnapshot:
        return self._engine.session_snapshot()

    def inspect(
        self,
        *,
        target: str | dict[str, Any] | ModelRef,
        level: str = "summary",
        filter_spec: dict[str, Any] | None = None,
        near: dict[str, Any] | None = None,
        page: int = 1,
        limit: int = 50,
    ) -> dict[str, Any]:
        if level not in VALID_INSPECT_LEVELS:
            raise CreoV2Error(
                ErrorCode.VALIDATION_ERROR,
                f"Invalid inspect level '{level}'. Allowed: {', '.join(sorted(VALID_INSPECT_LEVELS))}.",
                stage="inspect",
            )
        ref = ModelRef.parse(target)
        # Strictly read-only: never persists index or creates .creo_v2/
        stored = self._store.get_model_entry(ref)
        res = self._engine.inspect(
            ref,
            level=level,
            filter_spec=filter_spec,
            near=near,
            page=max(1, page),
            limit=max(1, min(limit, 100)),
        )
        payload: dict[str, Any] = {
            "ok": True,
            "model": {
                "ref": ref.ref,
                "revision": stored.revision,
                "state_hash": res.model.state_hash or stored.state_hash,
            },
            "level": level,
            "summary": res.summary.to_compact_dict(),
            "elapsed_ms": res.elapsed_ms,
        }
        if stored.lock.status != "unlocked":
            payload["lock_status"] = stored.lock.status
        if level != "summary":
            payload["page"] = res.page
            payload["total_items"] = res.total_items
            payload["items"] = res.items[:limit]
        if res.selector_anchors:
            payload["selector_anchors"] = res.selector_anchors[:8]
        return payload
