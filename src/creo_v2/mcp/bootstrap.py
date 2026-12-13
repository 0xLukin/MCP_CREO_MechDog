"""Composition root (DIP): the ONLY module wiring adapters into application services."""

from __future__ import annotations

import importlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from creo_v2.adapters.native_pipe import NativePipeCreoEngine
from creo_v2.adapters.workspace import LocalWorkspaceStore
from creo_v2.application import (
    DEFAULT_BACKGROUND_TIMEOUT_SECONDS,
    DEFAULT_SYNC_BUDGET_SECONDS,
    AssembleService,
    DfmService,
    ExportService,
    InspectService,
    JobManager,
    ModelTxService,
    RecoverService,
    RenderService,
    ReverseService,
)
from creo_v2.ports import CreoEnginePort, DfmHeatmapPort, ReverseEnginePort, WorkspaceStorePort


@dataclass
class AppContainer:
    """Wired dependency container for the MCP v2 server."""

    workspace_root: Path
    store: WorkspaceStorePort
    engine: CreoEnginePort
    reverse_engine: ReverseEnginePort | None
    heatmap_renderer: DfmHeatmapPort | None
    jobs: JobManager
    inspect_svc: InspectService
    render_svc: RenderService
    model_tx_svc: ModelTxService
    assemble_svc: AssembleService
    dfm_svc: DfmService
    export_svc: ExportService
    recover_svc: RecoverService
    reverse_svc: ReverseService


def _try_load_reverse_engine(store: WorkspaceStorePort) -> ReverseEnginePort | None:
    """Lazily load optional adapters.reverse_ext without breaking core startup if absent."""
    try:
        mod: Any = importlib.import_module("creo_v2.adapters.reverse_ext")
    except ImportError:
        return None
    factory = getattr(mod, "create_reverse_engine", None)
    if callable(factory):
        instance: Any = factory(store)
        return instance if isinstance(instance, ReverseEnginePort) else None
    cls = getattr(mod, "ReverseExtEngine", None)
    if callable(cls):
        instance = cls(store)
        return instance if isinstance(instance, ReverseEnginePort) else None
    return None


def _try_load_heatmap_renderer() -> DfmHeatmapPort | None:
    """Lazily load optional zero-CUDA DFM heatmap renderer from adapters.reverse_ext."""
    for mod_name in ("creo_v2.adapters.reverse_ext", "creo_v2.adapters.reverse_ext.dfm_heatmap"):
        try:
            mod: Any = importlib.import_module(mod_name)
        except ImportError:
            continue
        factory = getattr(mod, "create_dfm_heatmap_renderer", None)
        if callable(factory):
            inst: Any = factory()
            if isinstance(inst, DfmHeatmapPort):
                return inst
    return None


def _default_repo_root() -> Path:
    env_root = os.environ.get("CREO_V2_WORKSPACE")
    if env_root:
        return Path(env_root).resolve()
    # src/creo_v2/mcp/bootstrap.py -> repo root is 3 parents above src/
    candidate = Path(__file__).resolve().parents[3]
    if (candidate / "pyproject.toml").is_file():
        return candidate
    return Path.cwd().resolve()


def build_container(
    workspace_root: Path | None = None,
    *,
    engine: CreoEnginePort | None = None,
    store: WorkspaceStorePort | None = None,
    reverse_engine: ReverseEnginePort | None = None,
    heatmap_renderer: DfmHeatmapPort | None = None,
    sync_budget_s: float = DEFAULT_SYNC_BUDGET_SECONDS,
    native_timeout_s: float = DEFAULT_BACKGROUND_TIMEOUT_SECONDS,
    load_reverse_ext: bool = True,
) -> AppContainer:
    """Assemble all v2 layers using strict Dependency Inversion."""
    root = (workspace_root or _default_repo_root()).resolve()
    wired_store: WorkspaceStorePort = store or LocalWorkspaceStore(root)
    wired_engine: CreoEnginePort = engine or NativePipeCreoEngine(root)
    wired_reverse: ReverseEnginePort | None = (
        reverse_engine
        if reverse_engine is not None
        else (_try_load_reverse_engine(wired_store) if load_reverse_ext else None)
    )
    wired_heatmap: DfmHeatmapPort | None = (
        heatmap_renderer
        if heatmap_renderer is not None
        else (_try_load_heatmap_renderer() if load_reverse_ext else None)
    )
    jobs = JobManager(
        default_sync_budget_s=sync_budget_s,
        default_background_timeout_s=native_timeout_s,
    )
    render_svc = RenderService(wired_engine, wired_store)
    dfm_svc = DfmService(wired_engine, wired_store, wired_heatmap)
    return AppContainer(
        workspace_root=root,
        store=wired_store,
        engine=wired_engine,
        reverse_engine=wired_reverse,
        heatmap_renderer=wired_heatmap,
        jobs=jobs,
        inspect_svc=InspectService(wired_engine, wired_store),
        render_svc=render_svc,
        model_tx_svc=ModelTxService(
            wired_engine, wired_store, jobs, sync_budget_s=sync_budget_s, native_timeout_s=native_timeout_s
        ),
        assemble_svc=AssembleService(
            wired_engine, wired_store, jobs, sync_budget_s=sync_budget_s, native_timeout_s=native_timeout_s
        ),
        dfm_svc=dfm_svc,
        export_svc=ExportService(wired_engine, wired_store, dfm_svc=dfm_svc, render_svc=render_svc),
        recover_svc=RecoverService(wired_engine, wired_store),
        reverse_svc=ReverseService(wired_reverse, jobs, sync_budget_s=sync_budget_s),
    )
