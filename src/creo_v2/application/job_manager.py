"""In-process async job manager for operations exceeding the 25s synchronous budget."""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from typing import Any

from creo_v2.domain.errors import ActionableError, CreoV2Error, ErrorCode
from creo_v2.domain.models import JobStatus

DEFAULT_SYNC_BUDGET_SECONDS = 25.0


class _ManagedJob:
    def __init__(self, job_id: str, kind: str) -> None:
        self.job_id = job_id
        self.kind = kind
        self.started_at = time.monotonic()
        self.stage = "running"
        self.progress = 0.0
        self.cancelled = False
        self.status_str: str = "running"
        self.result: dict[str, Any] | None = None
        self.error: ActionableError | None = None
        self.finished_at: float | None = None
        self.future: Future[dict[str, Any]] | None = None

    def elapsed_ms(self) -> int:
        end = self.finished_at if self.finished_at is not None else time.monotonic()
        return int((end - self.started_at) * 1000)

    def to_status(self) -> JobStatus:
        return JobStatus(
            job_id=self.job_id,
            kind=self.kind,
            status=self.status_str,  # type: ignore[arg-type]
            stage=self.stage,
            progress=self.progress,
            result=self.result,
            error=self.error,
            elapsed_ms=self.elapsed_ms(),
        )


class JobManager:
    """Sync-first executor that transparently promotes slow calls (>25s) into tracked job_ids."""

    def __init__(self, *, max_workers: int = 4, default_sync_budget_s: float = DEFAULT_SYNC_BUDGET_SECONDS) -> None:
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="creo_v2_job")
        self._default_sync_budget_s = default_sync_budget_s
        self._lock = threading.Lock()
        self._jobs: dict[str, _ManagedJob] = {}

    def run_sync_or_async(
        self,
        kind: str,
        fn: Callable[[], dict[str, Any]],
        *,
        sync_budget_s: float | None = None,
    ) -> dict[str, Any]:
        """Run `fn` synchronously up to `sync_budget_s`; degrade cleanly to `job_id` if slower."""
        budget = self._default_sync_budget_s if sync_budget_s is None else sync_budget_s
        job_id = f"job_{uuid.uuid4().hex[:10]}"
        managed = _ManagedJob(job_id=job_id, kind=kind)

        def _wrapped() -> dict[str, Any]:
            try:
                res = fn()
                with self._lock:
                    managed.result = res
                    managed.progress = 1.0
                    managed.finished_at = time.monotonic()
                    if managed.cancelled:
                        managed.status_str = "cancelled"
                    elif res.get("status") == "fallback_required":
                        managed.status_str = "fallback_required"
                        managed.stage = "fallback_required"
                    else:
                        managed.status_str = "succeeded"
                        managed.stage = "done"
                return res
            except CreoV2Error as exc:
                with self._lock:
                    managed.error = exc.error
                    managed.status_str = "failed"
                    managed.stage = exc.error.stage
                    managed.finished_at = time.monotonic()
                raise
            except Exception as exc:
                err = ActionableError(
                    code=ErrorCode.UNKNOWN_OUTCOME,
                    stage=kind,
                    message=f"Unexpected error in async job '{kind}': {exc}",
                )
                with self._lock:
                    managed.error = err
                    managed.status_str = "failed"
                    managed.stage = kind
                    managed.finished_at = time.monotonic()
                raise CreoV2Error(err.code, err.message, stage=kind) from exc

        future = self._executor.submit(_wrapped)
        managed.future = future
        with self._lock:
            self._jobs[job_id] = managed

        try:
            return future.result(timeout=max(0.01, budget))
        except FuturesTimeoutError:
            return {
                "ok": True,
                "async": True,
                "job_id": job_id,
                "kind": kind,
                "status": "running",
                "elapsed_ms": managed.elapsed_ms(),
                "next_step": f"Call creo_job(action='wait', job_id='{job_id}') to track completion.",
            }

    def get_status(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            managed = self._jobs.get(job_id)
            if managed is None:
                raise CreoV2Error(
                    ErrorCode.VALIDATION_ERROR,
                    f"Unknown job_id '{job_id}'.",
                    stage="job_query",
                )
            st = managed.to_status()
        return self._compact_job_response(st)

    def wait_job(self, job_id: str, *, timeout_s: float = 20.0) -> dict[str, Any]:
        with self._lock:
            managed = self._jobs.get(job_id)
            if managed is None:
                raise CreoV2Error(
                    ErrorCode.VALIDATION_ERROR,
                    f"Unknown job_id '{job_id}'.",
                    stage="job_query",
                )
            future = managed.future
        if future is not None:
            try:
                future.result(timeout=max(0.1, timeout_s))
            except (FuturesTimeoutError, Exception):
                pass
        return self.get_status(job_id)

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            managed = self._jobs.get(job_id)
            if managed is None:
                raise CreoV2Error(
                    ErrorCode.VALIDATION_ERROR,
                    f"Unknown job_id '{job_id}'.",
                    stage="job_cancel",
                )
            managed.cancelled = True
            if managed.future is not None and managed.future.cancel():
                managed.status_str = "cancelled"
                managed.stage = "cancelled"
                managed.finished_at = time.monotonic()
            st = managed.to_status()
        return self._compact_job_response(st)

    @staticmethod
    def _compact_job_response(st: JobStatus) -> dict[str, Any]:
        out: dict[str, Any] = {
            "ok": st.status != "failed",
            "job_id": st.job_id,
            "kind": st.kind,
            "status": st.status,
            "stage": st.stage,
            "progress": round(st.progress, 2),
            "elapsed_ms": st.elapsed_ms,
        }
        if st.result is not None:
            # Propagate fallback_required fields transparently at terminal state
            if st.status == "fallback_required":
                for key in ("fallback_backend", "fallback_reason", "upgrade_cmd", "prompt_resource", "next_step"):
                    if key in st.result:
                        out[key] = st.result[key]
            else:
                out["result"] = st.result
        if st.error is not None:
            out["error"] = st.error.to_envelope()["error"]
        return out
