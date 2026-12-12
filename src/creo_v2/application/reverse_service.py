"""ReverseService: zero-Creo reverse engineering orchestration delegating through ReverseEnginePort."""

from __future__ import annotations

from typing import Any

from creo_v2.application.job_manager import DEFAULT_SYNC_BUDGET_SECONDS, JobManager
from creo_v2.domain.errors import CreoV2Error, ErrorCode
from creo_v2.ports.reverse_engine import ReverseEnginePort, ReverseMode

VALID_REVERSE_MODES: frozenset[ReverseMode] = frozenset(
    {
        "video_ingest",
        "image_trace",
        "caliper_blueprint",
        "mesh_align",
        "mesh_slice",
        "fit_feedback",
    }
)


class ReverseService:
    """Delegates reverse-engineering workflows strictly through ReverseEnginePort (DIP)."""

    def __init__(
        self,
        reverse_engine: ReverseEnginePort | None,
        jobs: JobManager,
        *,
        sync_budget_s: float = DEFAULT_SYNC_BUDGET_SECONDS,
    ) -> None:
        self._engine = reverse_engine
        self._jobs = jobs
        self._sync_budget_s = sync_budget_s

    def run(self, *, mode: str, inputs: dict[str, Any]) -> dict[str, Any]:
        if mode not in VALID_REVERSE_MODES:
            raise CreoV2Error(
                ErrorCode.VALIDATION_ERROR,
                f"Invalid reverse mode '{mode}'. Allowed: {', '.join(sorted(VALID_REVERSE_MODES))}.",
                stage="reverse",
                guide_topic="sop",
            )
        if self._engine is None:
            raise CreoV2Error(
                ErrorCode.CAPABILITY_UNAVAILABLE,
                "Reverse-engineering extension (adapters/reverse_ext) is not installed or enabled.",
                stage="reverse",
                fix_hint="Install optional extras via: pip install -e '.[re]'",
            )
        engine = self._engine

        def _invoke() -> dict[str, Any]:
            if mode == "video_ingest":
                res = engine.video_ingest(inputs)
            elif mode == "image_trace":
                res = engine.image_trace(inputs)
            elif mode == "caliper_blueprint":
                res = engine.caliper_blueprint(inputs)
            elif mode == "mesh_align":
                res = engine.mesh_align(inputs)
            elif mode == "mesh_slice":
                res = engine.mesh_slice(inputs)
            else:
                res = engine.fit_feedback(inputs)
            return res.to_compact_dict()

        if mode == "video_ingest":
            return self._jobs.run_sync_or_async(
                "creo_reverse:video_ingest", _invoke, sync_budget_s=self._sync_budget_s
            )
        return _invoke()
