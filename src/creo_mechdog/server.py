"""MCP_CREO_MechDog: Creo 10 native-feature server. stdout is reserved for MCP messages."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent

from creo_mechdog import bridge, creo_startup, seeds, update_check  # noqa: F401
from creo_mechdog import generic_bridge as general
from creo_mechdog.appearance import submit_recolor
from creo_mechdog.blend_callback import callback_setup_status  # noqa: F401
from creo_mechdog.capabilities import (
    # DEV-119: re-exported for server_parts.capabilities, which resolves these
    # through this module so patch.object(server, name) keeps reaching the code.
    KNOWN_LIMITATIONS,  # noqa: F401
    PLAN_EXAMPLES,  # noqa: F401
    REGISTERED_OPERATIONS,  # noqa: F401
    UNAVAILABLE_OPERATIONS,
    project_worker_availability,  # noqa: F401
)
from creo_mechdog.capabilities import (
    families as _capability_families,
)
from creo_mechdog.capability_summary import release_status, support_status  # noqa: F401
from creo_mechdog.open_file import open_file as submit_open_file
from creo_mechdog.paths import SOURCE_PATHS
from creo_mechdog.references import reference_capabilities  # noqa: F401
from creo_mechdog.schema import AirfoilProfile, SketchOp  # noqa: F401
from creo_mechdog.server_parts.base import CREATE, NETWORK_READ, READ, Hole  # noqa: F401
from creo_mechdog.server_parts.capabilities import (  # noqa: F401
    _capabilities_payload,
    _support_status,
)
from creo_mechdog.server_parts.registry import TOOLS as _TOOL_REGISTRY
from creo_mechdog.session_health import snapshot as session_health  # noqa: F401
from creo_mechdog.validation_errors import ValidationMCPServer
from version import VERSION


def _configure_utf8_stderr() -> None:
    if hasattr(sys.stderr, "reconfigure"):
        try:
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass


_configure_utf8_stderr()
logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
startup = creo_startup.CreoStartup()
updates = update_check.UpdateChecker()
# DEV-119: server_parts.capabilities resolves the capability family list through
# this module, so keep it as a module attribute; the component-listing tool's
# own `families` parameter is function-local and unrelated.
families = _capability_families
_CODE_ROOT = SOURCE_PATHS.resource_root
_SERVER_ENTRY = _CODE_ROOT / "server.py"
_SOURCE_NAMES = (
    "server.py",
    "capabilities.py",
    "bridge.py",
    "src/creo_mechdog/server.py",
    "src/creo_mechdog/bridge.py",
    "src/creo_mechdog/bridge_runtime.py",
    "src/creo_mechdog/bridge_parts/__init__.py",
    "src/creo_mechdog/bridge_parts/channel.py",
    "src/creo_mechdog/bridge_parts/json_io.py",
    "src/creo_mechdog/bridge_parts/jobs_view.py",
    "src/creo_mechdog/bridge_parts/environment.py",
    "src/creo_mechdog/bridge_parts/job_submit.py",
    "src/creo_mechdog/bridge_parts/native_build.py",
    "src/creo_mechdog/bridge_parts/process_launch.py",
    "src/creo_mechdog/bridge_parts/session_probe.py",
    "src/creo_mechdog/bridge_parts/observations.py",
    "src/creo_mechdog/bridge_parts/model_spec.py",
    "src/creo_mechdog/bridge_parts/win32_file_api.py",
    "src/creo_mechdog/bridge_parts/cli.py",
    "src/creo_mechdog/bridge_parts/job_compact.py",
    "src/creo_mechdog/bridge_parts/callback_status.py",
    "src/creo_mechdog/capabilities_parts/__init__.py",
    "src/creo_mechdog/capabilities_parts/data.py",
    "src/creo_mechdog/capabilities_parts/families_service.py",
    "src/creo_mechdog/capabilities_parts/families_modeling.py",
    "src/creo_mechdog/capabilities_parts/families_surface.py",
    "src/creo_mechdog/capabilities_parts/families_assembly.py",
    "src/creo_mechdog/creo_startup.py",
    "src/creo_mechdog/desktop_worker.py",
    "src/creo_mechdog/__init__.py",
    "src/creo_mechdog/__main__.py",
    "src/creo_mechdog/paths.py",
    "src/creo_mechdog/validation_errors.py",
    "src/creo_mechdog/product_rules.py",
    "examples/product_rules/box_frame.json",
    "src/creo_mechdog/references.py",
    "src/creo_mechdog/update_check.py",
    "src/creo_mechdog/blend_callback.py",
    "src/creo_mechdog/generation_reclaim.py",
    "src/creo_mechdog/build_support.py",
    "src/creo_mechdog/seed_distribution.py",
    "src/creo_mechdog/seed_compatibility.py",
    "seeds.py",
    "src/creo_mechdog/seeds.py",
    "src/creo_mechdog/capabilities.py",
    "src/creo_mechdog/recovery.py",
    "src/creo_mechdog/reconciliation.py",
    "src/creo_mechdog/legacy_recovery.py",
    "src/creo_mechdog/adoption.py",
    "src/creo_mechdog/file_adoption.py",
    "src/creo_mechdog/component_changes.py",
    "src/creo_mechdog/compact_sections.py",
    "src/creo_mechdog/job_projection.py",
    "src/creo_mechdog/inline_wait.py",
    "src/creo_mechdog/worker_daemon.py",
    "src/creo_mechdog/operation_results.py",
    "src/creo_mechdog/seam_g1.py",
    "src/creo_mechdog/seam_g2.py",
    "src/creo_mechdog/seam_bezier.py",
    "src/creo_mechdog/seam_pairing.py",
    "src/creo_mechdog/terminal_effect.py",
    "src/creo_mechdog/failure_context.py",
    "src/creo_mechdog/inspection_refs.py",
    "src/creo_mechdog/lock_files.py",
    "src/creo_mechdog/stdio_lifecycle.py",
    "src/creo_mechdog/session_models.py",
    "src/creo_mechdog/session_assembly.py",
    "src/creo_mechdog/assembly_replay.py",
    "src/creo_mechdog/session_erase.py",
    "src/creo_mechdog/session_health.py",
    "src/creo_mechdog/model_registry.py",
    "src/creo_mechdog/registry_ops.py",
    "src/creo_mechdog/open_file.py",
    "src/creo_mechdog/capability_pages.py",
    "src/creo_mechdog/capability_summary.py",
    "src/creo_mechdog/model_queries.py",
    "src/creo_mechdog/appearance.py",
    "src/creo_mechdog/startup_state.py",
    "src/creo_mechdog/windows_boot.py",
    "src/creo_mechdog/window_observations.py",
    "src/creo_mechdog/schema.py",
    "src/creo_mechdog/schemas/__init__.py",
    "src/creo_mechdog/schemas/entities.py",
    "src/creo_mechdog/schemas/sketch.py",
    "src/creo_mechdog/schemas/pattern.py",
    "src/creo_mechdog/schemas/solid.py",
    "src/creo_mechdog/schemas/datum_shell.py",
    "src/creo_mechdog/schemas/attributes.py",
    "src/creo_mechdog/schemas/transform.py",
    "src/creo_mechdog/schemas/sheetmetal_ops.py",
    "src/creo_mechdog/schemas/assembly.py",
    "src/creo_mechdog/schemas/surface.py",
    "src/creo_mechdog/schemas/recolor.py",
    "src/creo_mechdog/schemas/feature_ops.py",
    "src/creo_mechdog/schemas/assertions.py",
    "src/creo_mechdog/schemas/export_import.py",
    "src/creo_mechdog/schemas/drawing.py",
    "src/creo_mechdog/schemas/query.py",
    "src/creo_mechdog/results/__init__.py",
    "src/creo_mechdog/results/limits.py",
    "src/creo_mechdog/results/status.py",
    "src/creo_mechdog/results/errors.py",
    "src/creo_mechdog/results/annotations.py",
    "src/creo_mechdog/reconciliation_parts/__init__.py",
    "src/creo_mechdog/reconciliation_parts/model.py",
    "src/creo_mechdog/reconciliation_parts/state.py",
    "src/creo_mechdog/reconciliation_parts/actions.py",
    "src/creo_mechdog/reconciliation_parts/recovery.py",
    "src/creo_mechdog/reconciliation_parts/apply.py",
    "src/creo_mechdog/generic_parts/__init__.py",
    "src/creo_mechdog/generic_parts/batch.py",
    "src/creo_mechdog/generic_parts/panel.py",
    "src/creo_mechdog/generic_parts/preflight.py",
    "src/creo_mechdog/server_parts/__init__.py",
    "src/creo_mechdog/server_parts/base.py",
    "src/creo_mechdog/server_parts/capabilities.py",
    "src/creo_mechdog/server_parts/registry.py",
    "src/creo_mechdog/server_parts/tools_assembly.py",
    "src/creo_mechdog/server_parts/tools_attributes.py",
    "src/creo_mechdog/server_parts/tools_drawing.py",
    "src/creo_mechdog/server_parts/tools_drawing_edit.py",
    "src/creo_mechdog/server_parts/tools_feature.py",
    "src/creo_mechdog/server_parts/tools_inspection.py",
    "src/creo_mechdog/server_parts/tools_jobs.py",
    "src/creo_mechdog/server_parts/tools_model.py",
    "src/creo_mechdog/server_parts/tools_model_io.py",
    "src/creo_mechdog/server_parts/tools_server.py",
    "src/creo_mechdog/server_parts/tools_service.py",
    "src/creo_mechdog/server_parts/tools_sheetmetal.py",
    "src/creo_mechdog/server_parts/tools_sketch_solid.py",
    "src/creo_mechdog/server_parts/tools_surface.py",
    "src/creo_mechdog/server_parts/tools_udf.py",
    "src/creo_mechdog/sketch_regions.py",
    "src/creo_mechdog/surface_ops.py",
    "src/creo_mechdog/loft_chain_preflight.py",
    "src/creo_mechdog/loft_mesh_preflight.py",
    "src/creo_mechdog/sheetmetal_candidates.py",
    "src/creo_mechdog/flange_profile.py",
    "src/creo_mechdog/geometry_selectors.py",
    "src/creo_mechdog/ir_compiler.py",
    "src/creo_mechdog/contracts/creo-feature-ir.schema.json",
    "src/creo_mechdog/modeling_recipes.py",
    "src/creo_mechdog/recipe_loader.py",
    "src/creo_mechdog/recipes/index.json",
    "src/creo_mechdog/recipes/boundary_blend.md",
    "src/creo_mechdog/recipes/variable_section_sweep.md",
    "src/creo_mechdog/recipes/surface_trim_merge.md",
    "src/creo_mechdog/recipes/solid_blend_and_seeds.md",
    "src/creo_mechdog/recipes/ir_and_semantic_refs.md",
    "src/creo_mechdog/profile_checks.py",
    "src/creo_mechdog/profile_diagnostics.py",
    "src/creo_mechdog/airfoil.py",
    "version.py",
    "src/creo_mechdog/generic_bridge.py",
    "schema.py",
    "profile_checks.py",
    "airfoil.py",
    "native/worker.cpp",
    "native/geometry.cpp",
    # DEV-004: the worker build is split into independent translation units with a
    # shared precompiled header; these files are part of the runtime identity.
    "native/pch.h",
    "native/pch.cpp",
    "native/worker_core.h",
    "tools/generate_constants.py",
    "native/generic.cpp",
    "native/generic_api.h",
    # DEV-004 P3: generic.cpp is split into domain translation units.
    "native/generic_internal.h",
    "native/generic_inspection.cpp",
    "native/generic_refs.cpp",
    "native/generic_sketch.cpp",
    "native/generic_solid.cpp",
    "native/generic_hole.cpp",
    "native/generic_round.cpp",
    "native/generic_pattern.cpp",
    "native/generic_dispatch.cpp",
    "native/generic_verify.cpp",
    "native/generic_session.cpp",
    "native/generic_run.cpp",
    "native/geometry_selectors.cpp",
    "native/semantic_geom_resolver.h",
    "native/semantic_geom_resolver.cpp",
    "native/sketch_coordinates.cpp",
    "native/sketch_solver.cpp",
    "native/surfaces.cpp",
    "native/surface_curvature.cpp",
    "native/surface_quality.cpp",
    "native/spatial_curve.cpp",
    "native/edge_nearest.cpp",
    "native/point_probe.cpp",
    "native/surface_round.cpp",
    "native/udf.cpp",
    "native/loft_mode.cpp",
    "native/sketch_edit.cpp",
    "native/base_flange.cpp",
    "native/placement.cpp",
    "native/linear_pattern.cpp",
    "native/feature_state.cpp",
    "native/operation_guard.h",
    "native/operation_guard.cpp",
    "native/worker_daemon.h",
    "native/worker_daemon.cpp",
    "native/v2_context.h",
    "native/v2_license_probe.h",
    "native/v2_inspect.cpp",
    "native/v2_export.cpp",
    "native/v2_render.cpp",
    "native/v2_exec.cpp",
    "native/v2_phase2_part.cpp",
    "native/v2_asm_internal.h",
    "native/v2_assemble.cpp",
    "native/v2_kinematics.cpp",
    "native/v2_dfm.cpp",
    # DEV-004 P3: surface_loft is its own translation unit.
    "native/surface_loft.cpp",
    # FEAT-058: the first-wall implementation and its judgement module are part
    # of the runtime identity, otherwise a service can run them unreported.
    "native/planar_wall.cpp",
    "native/planar_wall.h",
    "src/creo_mechdog/native_planar_wall.py",
    "native/loft_seed.cpp",
    "native/mirror_draft_sweep.cpp",
    "native/smt_wall_bend.cpp",
    "native/smt_flange.cpp",
    "native/assembly_constraints.cpp",
    "native/sheetmetal_candidates.cpp",
    "native/sheetmetal_target_guard.h",
    "native/flange_profile.h",
    "native/surface_boundary_topology.h",
    "native/surface_boundary_fill.cpp",
    "native/geometry_diagnostics.h",
    "native/preview.h",
    "native/surface_measure.h",
    "native/quilt_gauge_guard.h",
    "native/quilt_query.h",
    "native/surface_trim.cpp",
    "native/surface_group.cpp",
    "native/quilt_merge.cpp",
    "native/project_curve.cpp",
    "native/import_geometry.cpp",
    "native/component_transform.h",
    "native/assembly_pose.h",
    "native/constraint_placement.h",
    "native/constraint_names.h",
    "native/constraint_compare.h",
    "native/adoption_source.h",
    "native/inspection_sidecar.h",
    "native/inspection_units.h",
    "native/stl_file_check.h",
    "native/stl_mesh_check.h",
    "native/stl_export.h",
    "native/axis_geometry.h",
    "native/assembly_units.h",
    "native/drawing.cpp",
    "native/result_delivery.h",
    "native/worker_result_delivery.h",
    "native/recovery_deadline.h",
    "native/blend_sync.cpp",
    "native/blend_loader.cpp",
    "native/blend_create.cpp",
    "native/callback_identity.h",
    "native/callback_api.h",
    "native/callback_runtime.h",
)


def _source_fingerprints() -> dict[str, str]:
    return {
        name: hashlib.sha256((_CODE_ROOT / name).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
        for name in _SOURCE_NAMES
    }


_LOADED_FINGERPRINTS = _source_fingerprints()


@asynccontextmanager
async def server_lifespan(app):
    startup.start()
    updates.start()
    try:
        yield {}
    finally:
        await updates.stop()
        startup.stop()


mcp = ValidationMCPServer(
    "MCP_CREO_MechDog",
    version=VERSION,
    lifespan=server_lifespan,
    instructions="Native parametric modeling in PTC Creo (units: mm, degrees). "
    "Wait for creo_startup_status ready. Batch multi-feature builds into ONE creo_execute_plan "
    "or creo_execute_ir using edge_filter(merge_same_circle=true) / semantic_ref instead of "
    "splitting single-feature calls; pass expected_revision on edits. Mutations wait inline up "
    "to 12s: if inline_completed=true, the terminal compact receipt is already returned (no "
    "creo_get_job needed); only poll creo_get_job while queued/running. Success requires "
    "status='succeeded' and saved_file_reloaded_and_verified=true. Single Toolkit channel: "
    "busy/guard rejections leave models unchanged; never retry unknown_outcome without inspection. "
    "Call creo_get_recipe before complex surfaces/IR, creo_capabilities before loft, and "
    "creo_check_update (remind once per latest_version without interrupting modeling).",
)


@mcp.resource("creo://recipes/{topic}")
def _recipe_resource(topic: str) -> str:
    """Lazy-load a Creo modeling recipe as an MCP resource."""
    from creo_mechdog import recipe_loader

    return recipe_loader.get_recipe(topic)["content_markdown"]


async def invoke(fn, *args, **kwargs):
    wait_seconds = kwargs.pop("_wait_seconds", None)
    try:
        is_async_mutation = fn in (
            bridge.create_job,
            general.submit,
            general.new_loft_part,
            submit_open_file,
            submit_recolor,
        )
        if is_async_mutation or fn is general.get_mass_properties_batch:
            startup.require_ready()
        result = await asyncio.to_thread(fn, *args, **kwargs)
        if is_async_mutation:
            from creo_mechdog import inline_wait

            result = await inline_wait.await_terminal_if_requested(
                result, wait_seconds=wait_seconds
            )
        return result
    except bridge.ToolkitBusy as exc:
        return CallToolResult(
            is_error=True,
            content=[TextContent(type="text", text=json.dumps(exc.payload, ensure_ascii=False))],
            structured_content=exc.payload,
        )
    except (ValueError, RuntimeError, OSError) as exc:
        # A structured payload (e.g. AdoptionMetadataBudgetExceeded) keeps the
        # same JSON text and structuredContent contract as busy errors.
        payload = getattr(exc, "payload", None)
        if isinstance(payload, dict) and str(exc) == json.dumps(payload, ensure_ascii=False):
            return CallToolResult(
                is_error=True,
                content=[TextContent(type="text", text=str(exc))],
                structured_content=payload,
            )
        raise ToolError(str(exc)) from None


# DEV-119: tool handlers live in server_parts/tools_*.py; registry.py fixes
# the declaration order so mcp.list_tools() stays byte-for-byte identical.
for _tool, _tool_annotations in _TOOL_REGISTRY:
    mcp.add_tool(_tool, annotations=_tool_annotations)
    globals()[_tool.__name__] = _tool
del _tool, _tool_annotations


for _unavailable in UNAVAILABLE_OPERATIONS:
    # Some offline candidates have only a plan operation, never a standalone
    # tool. Remove an existing wrapper without inventing a public placeholder.
    if "creo_" + _unavailable in globals():
        mcp.remove_tool("creo_" + _unavailable)


def main(*, entry_file: str | Path = _CODE_ROOT / "server.py") -> None:
    from creo_mechdog.stdio_lifecycle import StdioExitGuard

    _configure_utf8_stderr()
    global _SERVER_ENTRY
    _SERVER_ENTRY = Path(entry_file).resolve()
    # BUG-092: watch the wire stdin and bound self-exit after client EOF, so a
    # stuck stdio write can never leave this process holding the pipes. Install
    # before mcp.run() claims fd 0.
    StdioExitGuard().install()
    mcp.run(transport="stdio")
