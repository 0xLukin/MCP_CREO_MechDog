"""Native build pipeline extracted from ``bridge.py`` (DEV-119).

``build_native`` and its fingerprint helpers stay reachable as
``bridge.build_native`` / ``bridge.NATIVE_TUS`` etc.; every collaborator a test
may patch on ``creo_mechdog.bridge`` is resolved through ``runtime.module``.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

from creo_mechdog.bridge_runtime import BridgeRuntime

#: DEV-004: the worker binary is linked from these independent translation units.
NATIVE_TUS = (
    "geometry.cpp",
    "generic.cpp",
    "generic_inspection.cpp",
    "generic_refs.cpp",
    "generic_sketch.cpp",
    "generic_solid.cpp",
    "generic_hole.cpp",
    "generic_round.cpp",
    "generic_pattern.cpp",
    "generic_dispatch.cpp",
    "generic_verify.cpp",
    "generic_session.cpp",
    "generic_run.cpp",
    "geometry_selectors.cpp",
    "semantic_geom_resolver.cpp",
    "sketch_coordinates.cpp",
    "sketch_solver.cpp",
    "mirror_draft_sweep.cpp",
    "smt_wall_bend.cpp",
    "smt_flange.cpp",
    "assembly_constraints.cpp",
    "sheetmetal_candidates.cpp",
    "surfaces.cpp",
    "surface_trim.cpp",
    "surface_group.cpp",
    "surface_curvature.cpp",
    "surface_quality.cpp",
    "spatial_curve.cpp",
    "edge_nearest.cpp",
    "point_probe.cpp",
    "surface_loft.cpp",
    "surface_round.cpp",
    "surface_boundary_fill.cpp",
    "quilt_merge.cpp",
    "project_curve.cpp",
    "import_geometry.cpp",
    "udf.cpp",
    "loft_mode.cpp",
    "loft_seed.cpp",
    "blend_create.cpp",
    "sketch_edit.cpp",
    "planar_wall.cpp",
    "base_flange.cpp",
    "placement.cpp",
    "linear_pattern.cpp",
    "feature_state.cpp",
    "operation_guard.cpp",
    "worker_daemon.cpp",
    "v2_inspect.cpp",
    "v2_export.cpp",
    "v2_render.cpp",
    "v2_exec.cpp",
    "v2_phase2_part.cpp",
    "v2_assemble.cpp",
    "v2_kinematics.cpp",
    "v2_dfm.cpp",
    "drawing.cpp",
    "worker.cpp",
)
#: Flags shared by every worker TU and by the precompiled header build.
NATIVE_BUILD_FLAGS = (
    "/nologo /MD /EHsc /std:c++17 /utf-8 /bigobj /W3 /we4552 "
    "/DPRO_MACHINE=36 /DPRO_OS=4 /DPRO_USE_VAR_ARGS"
)
_NATIVE_INCLUDE = re.compile(rb'^\s*#\s*include\s+"([^"]+)"', re.M)


def _published_callback_generation(runtime: BridgeRuntime, build: Path) -> str:
    """The generation this build tree already publishes, or the blend default.

    ``build_native`` republishes the callback metadata on every startup
    preparation. Publishing the blend generation over a panel deployment would
    trip the immutable-bootstrap check and strand the session, so the republish
    has to keep whichever generation the operator deployed.
    """
    setup = build / "blend_callback_setup.json"
    try:
        recorded = runtime.module.read_json(setup)
    except (OSError, ValueError, KeyError):
        return "blend"
    generation = recorded.get("generation") if isinstance(recorded, dict) else None
    return generation if generation in ("blend", "panel") else "blend"


def _native_include_closure(runtime: BridgeRuntime, source: Path) -> tuple[list[Path], bool]:
    """Project files reachable from ``source`` through quoted includes.

    Every ``#include "..."`` is followed regardless of its ``#if`` guard, so the
    result is a dependency superset. ``missing`` records an include that could not
    be resolved on disk; the caller then refuses to trust a cached object.
    """
    seen: set[Path] = set()
    missing = False
    stack = [source.resolve()]
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        try:
            text = current.read_bytes()
        except OSError:
            missing = True
            continue
        for match in runtime.module._NATIVE_INCLUDE.finditer(text):
            target = (current.parent / match.group(1).decode("utf-8", "replace")).resolve()
            if target.is_file():
                stack.append(target)
            else:
                missing = True
    return sorted(seen), missing


def _native_source_signature(runtime: BridgeRuntime, files: list[Path], extra: bytes) -> str:
    """Content signature of one translation unit's dependency closure."""
    digest = hashlib.sha256()
    for path in files:
        try:
            relative = path.relative_to(runtime.root).as_posix()
        except ValueError:
            relative = path.as_posix()
        digest.update(relative.encode())
        digest.update(b"\0")
        try:
            digest.update(runtime.module.normalize_lf(path.read_bytes()))
        except OSError:
            # A listed dependency vanished between discovery and hashing. The
            # caller already marks such a plan as needing a rebuild; the marker
            # keeps the signature stable instead of aborting the build.
            digest.update(b"\0MISSING\0")
        digest.update(b"\0")
    digest.update(extra)
    return digest.hexdigest()


def _cached_fingerprint(runtime: BridgeRuntime, path: Path) -> str | None:
    """The fingerprint recorded in a build stamp, or None when it is unusable."""
    try:
        value = runtime.module.read_json(path) if path.is_file() else {}
    except (OSError, ValueError):
        return None
    fingerprint_value = value.get("fingerprint") if isinstance(value, dict) else None
    return fingerprint_value if isinstance(fingerprint_value, str) else None


def build_native(
    runtime: BridgeRuntime,
) -> Path:
    """Caller holds toolkit_lock. Source hash invalidates the local build."""
    c = runtime.module.config()
    build = runtime.root / "build"
    build.mkdir(exist_ok=True)
    # BUG-120/D6: keep the generation the operator deployed (blend or panel).
    published_generation = runtime.module._published_callback_generation(build)
    exe = build / "creo_worker.exe"
    blend_dll = build / "creo_blend_sync.dll"
    loader_dll = build / "creo_blend_loader.dll"
    # Always refresh before checking the cached binary. The generator only writes
    # changed content, so upgrades and SDK changes cannot retain an obsolete map.
    with (build / "generate_constants.log").open("wb") as log:
        generated = subprocess.run(
            [sys.executable, str(runtime.root / "tools/generate_constants.py")],
            cwd=runtime.root,
            stdout=log,
            stderr=subprocess.STDOUT,
            timeout=30,
            creationflags=runtime.hidden_flags,
        )
    if generated.returncode:
        raise RuntimeError(
            f"SDK constant generation failed; see {build / 'generate_constants.log'}"
        )
    with (build / "gen_feat_types.log").open("wb") as log:
        feat_gen = subprocess.run(
            [sys.executable, str(runtime.root / "tools/gen_feat_types.py")],
            cwd=runtime.root,
            stdout=log,
            stderr=subprocess.STDOUT,
            timeout=30,
            creationflags=runtime.hidden_flags,
        )
    if feat_gen.returncode:
        raise RuntimeError(
            f"ProFeatType table generation failed; see {build / 'gen_feat_types.log'}"
        )
    # Repository-native text dependencies hash CRLF→LF-normalized content so a
    # line-ending-only change never invalidates the build or the registered
    # loader generation (DEV-027). SDK headers, effective settings and every
    # binary integrity digest below keep using raw bytes.
    digest = hashlib.sha256()
    for p in sorted(
        p
        for p in (runtime.root / "native").rglob("*")
        if p.suffix in (".cpp", ".h", ".hpp", ".inc")
    ):
        digest.update(runtime.module.normalize_lf(p.read_bytes()))
    # Enum values and ABI declarations come from SDK headers. A names-only map
    # can stay identical while these change during an SDK maintenance upgrade.
    includes = Path(c["creo_root"]) / "Common Files/protoolkit/includes"
    abi = hashlib.sha256()
    for p in sorted(includes.rglob("*.h")):
        data = b"\0SDK_HEADER\0" + p.relative_to(includes).as_posix().encode() + p.read_bytes()
        digest.update(data)
        abi.update(data)
    startup_keys = {
        "auto_start_creo",
        "creo_startup_timeout_seconds",
        "creo_startup_psf",
        "creo_startup_args",
        "creo_worker_launch",
        "utility_worker_timeout_seconds",
    }
    settings = json.dumps(
        {key: value for key, value in c.items() if key not in startup_keys}, sort_keys=True
    ).encode()
    # BUG-142: compiler flags are part of the produced binary. Sources compiled
    # without /utf-8 mangle non-ASCII string literals under the system code page,
    # which put invalid UTF-8 into JSON receipts; keep the flag set in the cache
    # key so an existing worker is rebuilt instead of silently reused.
    digest.update(b"\0NATIVE_BUILD_FLAGS\0/utf-8-v1\0")
    digest.update(settings)
    abi.update(settings)
    callback_relatives = (
        "native/blend_sync.cpp",
        "native/callback_identity.h",
        "native/callback_api.h",
        # BUG-120/D7: blend_sync.cpp includes the panel route headers. Without
        # them a header-only change (the direction split, the point role or the
        # position bound) kept the cached DLL and silently ran the previous rules.
        "native/panel_protocol.h",
        "native/panel_selection_state.h",
        # BUG-120 tasks 2-3: panel_run.h includes the fit diagnostics header.
        # Without this entry a pure panel_fit.h change would reuse the cached
        # callback DLL.
        "native/panel_fit.h",
        "native/panel_run.h",
        "native/panel_references.h",
        "native/panel_references_sdk.h",
        "native/third_party/json.hpp",
    )
    loader_relatives = (
        "native/blend_loader.cpp",
        "native/callback_identity.h",
        "native/callback_api.h",
        "native/third_party/json.hpp",
    )
    # One consistent snapshot backs the current fingerprints and the legacy
    # comparison, so a concurrent file edit cannot split one decision.
    snapshot = runtime.module.read_dependency_snapshot(
        runtime.root, callback_relatives + loader_relatives
    )
    callback_snapshot = {r: snapshot[r] for r in callback_relatives if r in snapshot}
    loader_snapshot = {r: snapshot[r] for r in loader_relatives if r in snapshot}
    callback_fingerprint = runtime.module.normalized_digest(
        b"MSVC17_MD_DLL_v2", abi.digest(), callback_snapshot
    )
    callback_stamp = build / "blend_sync_build.json"
    loader_fingerprint = runtime.module.normalized_digest(
        b"MSVC17_MD_LOADER_v2", abi.digest(), loader_snapshot
    )
    loader_stamp = build / "blend_loader_build.json"
    callback_cache = runtime.module.read_json(callback_stamp) if callback_stamp.is_file() else {}
    loader_cache = runtime.module.read_json(loader_stamp) if loader_stamp.is_file() else {}
    # A legacy cache proves line-ending-only equivalence when its raw-byte
    # fingerprint reappears among the original/LF/CRLF recombinations.
    callback_matched, _ = runtime.module.match_cached_fingerprint(
        callback_cache,
        callback_fingerprint,
        lambda: runtime.module.legacy_digest_candidates(
            b"MSVC17_MD_DLL_v1", abi.digest(), callback_snapshot
        ),
    )
    loader_matched, cached_loader_generation = runtime.module.match_cached_fingerprint(
        loader_cache,
        loader_fingerprint,
        lambda: runtime.module.legacy_digest_candidates(
            b"MSVC17_MD_LOADER_v1", abi.digest(), loader_snapshot
        ),
    )
    reuse_callback = (
        blend_dll.is_file()
        and callback_matched
        and callback_cache.get("sha256") == hashlib.sha256(blend_dll.read_bytes()).hexdigest()
    )
    # The physical generation key keeps the registered loader directory stable:
    # it only becomes the normalized fingerprint when a rebuild is unavoidable.
    loader_generation = loader_fingerprint
    reuse_loader = False
    if loader_matched:
        cached_sha = loader_cache.get("sha256")
        if (
            loader_dll.is_file()
            and hashlib.sha256(loader_dll.read_bytes()).hexdigest() == cached_sha
        ):
            loader_generation = cached_loader_generation
            reuse_loader = True
        else:
            pinned_loader = build / "blend_loader" / cached_loader_generation / "loader.dll"
            if (
                pinned_loader.is_file()
                and hashlib.sha256(pinned_loader.read_bytes()).hexdigest() == cached_sha
            ):
                # Recover the disposable build output from the verified immutable
                # image; never relink or modify the registered loader for an
                # unchanged generation.
                shutil.copyfile(pinned_loader, loader_dll)
                loader_generation = cached_loader_generation
                reuse_loader = True
            else:
                print(
                    "loader cache could not be verified against the DLL or its immutable "
                    "copy; rebuilding the loader DLL",
                    file=sys.stderr,
                )
    else:
        print(
            "loader fingerprint changed under the normalized algorithm; rebuilding the loader DLL",
            file=sys.stderr,
        )

    def record_callback():
        """Publish metadata first; cache markers only after full success."""
        callback_sha256 = hashlib.sha256(blend_dll.read_bytes()).hexdigest()
        loader_sha256 = hashlib.sha256(loader_dll.read_bytes()).hexdigest()
        generation = loader_generation
        historical = build / "blend_loader" / generation / "loader.dll"
        if historical.is_file() and (
            hashlib.sha256(historical.read_bytes()).hexdigest() != loader_sha256
        ):
            # A rebuilt DLL meets an immutable copy recorded under the same
            # fingerprint (the cache moved on and back). Keep the historical
            # directory untouched and publish under a distinct physical key.
            generation = f"{generation}-{loader_sha256[:12]}"
            print(
                "loader generation directory already holds a different image; "
                f"publishing under {generation}",
                file=sys.stderr,
            )
        autostart = c.get("allow_resident_callback_autostart", False)
        if not isinstance(autostart, bool):
            raise ValueError("allow_resident_callback_autostart must be a boolean")
        runtime.module.prepare_callback(
            build,
            callback_sha256,
            generation,
            generation=published_generation,
            autostart=autostart,
        )
        runtime.module.write_json(
            callback_stamp,
            {
                "algorithm": runtime.module.FINGERPRINT_ALGORITHM,
                "fingerprint": callback_fingerprint,
                "sha256": callback_sha256,
            },
        )
        runtime.module.write_json(
            loader_stamp,
            {
                "algorithm": runtime.module.FINGERPRINT_ALGORITHM,
                "fingerprint": loader_fingerprint,
                "generation_key": generation,
                "sha256": loader_sha256,
            },
        )

    fingerprint = digest.hexdigest()
    stamp = build / "source.sha256"
    if (
        exe.exists()
        and reuse_callback
        and reuse_loader
        and stamp.exists()
        and stamp.read_text() == fingerprint
    ):
        # Fully verified combined cache: republish metadata idempotently and
        # keep the identical DLL images in place. A reused legacy generation
        # upgrades its cache markers to the current format on the way out.
        cache_current = (
            callback_cache.get("algorithm") == runtime.module.FINGERPRINT_ALGORITHM
            and callback_cache.get("fingerprint") == callback_fingerprint
            and loader_cache.get("algorithm") == runtime.module.FINGERPRINT_ALGORITHM
            and loader_cache.get("fingerprint") == loader_fingerprint
            and loader_cache.get("generation_key") == loader_generation
        )
        if cache_current:
            autostart = c.get("allow_resident_callback_autostart", False)
            if not isinstance(autostart, bool):
                raise ValueError("allow_resident_callback_autostart must be a boolean")
            runtime.module.prepare_callback(
                build,
                callback_cache["sha256"],
                loader_generation,
                generation=published_generation,
                autostart=autostart,
            )
        else:
            record_callback()
        return exe
    if not runtime.module.check_environment()["ready_to_build"]:
        raise RuntimeError("Creo SDK, template or MSVC is missing; call creo_check_environment")
    sdk = Path(c["creo_root"]) / "Common Files/protoolkit"
    libs = " ".join(
        f'"{sdk / "x86e_win64/obj" / name}"'
        for name in ("protkmd_NU.lib", "ptasyncmd.lib", "ucore.lib", "udata.lib")
    )
    dll_libs = " ".join(
        f'"{sdk / "x86e_win64/obj" / name}"'
        for name in ("protk_dllmd_NU.lib", "ucore.lib", "udata.lib")
    )
    callback_script = (
        ""
        if reuse_callback
        else f'''
cl /nologo /MD /EHsc /std:c++17 /utf-8 /W3 /we4552 /DPRO_MACHINE=36 /DPRO_OS=4 /I"{sdk / "includes"}" /c "{runtime.root / "native/blend_sync.cpp"}" /Fo"{build / "blend_sync.obj"}"
if errorlevel 1 exit /b 2
link /nologo /DLL /MACHINE:X64 /OUT:"{blend_dll}" "{build / "blend_sync.obj"}" kernel32.lib user32.lib wsock32.lib advapi32.lib mpr.lib winspool.lib netapi32.lib psapi.lib gdi32.lib shell32.lib comdlg32.lib ole32.lib ws2_32.lib
if errorlevel 1 exit /b 3
'''
    )
    loader_script = (
        ""
        if reuse_loader
        else f'''
cl /nologo /MD /EHsc /std:c++17 /utf-8 /W3 /we4552 /DPRO_MACHINE=36 /DPRO_OS=4 /I"{sdk / "includes"}" /c "{runtime.root / "native/blend_loader.cpp"}" /Fo"{build / "blend_loader.obj"}"
if errorlevel 1 exit /b 2
link /nologo /DLL /MACHINE:X64 /OUT:"{loader_dll}" "{build / "blend_loader.obj"}" {dll_libs} kernel32.lib user32.lib wsock32.lib advapi32.lib mpr.lib winspool.lib netapi32.lib psapi.lib gdi32.lib shell32.lib comdlg32.lib ole32.lib ws2_32.lib
if errorlevel 1 exit /b 3
'''
    )
    native = runtime.root / "native"
    obj_dir = build / "obj"
    obj_dir.mkdir(exist_ok=True)
    pch_file = build / "worker.pch"
    pch_obj = obj_dir / "pch.obj"
    pch_stamp = build / "pch_build.json"
    sdk_flags = f'{runtime.module.NATIVE_BUILD_FLAGS} /I"{sdk / "includes"}"'
    compiler_id = hashlib.sha256(runtime.module.compiler_setup_script(c).encode()).hexdigest()
    common_context = (
        f"{runtime.module.FINGERPRINT_ALGORITHM}|{abi.hexdigest()}|{compiler_id}|{sdk_flags}"
    ).encode()
    pch_files, pch_missing = runtime.module._native_include_closure(native / "pch.h")
    pch_signature = runtime.module._native_source_signature(pch_files, b"PCH\0" + common_context)
    pch_ready = (
        pch_obj.is_file()
        and pch_file.is_file()
        and not pch_missing
        and runtime.module._cached_fingerprint(pch_stamp) == pch_signature
    )
    plans = []
    for name in runtime.module.NATIVE_TUS:
        source = native / name
        files, missing = runtime.module._native_include_closure(source)
        extra = b"TU\0" + common_context + b"\0PCH\0" + pch_signature.encode()
        if name == "worker.cpp":
            # The build-info probe must report the fingerprint of this binary.
            extra += b"\0DIGEST\0" + fingerprint.encode()
        signature = runtime.module._native_source_signature(files, extra)
        object_file = obj_dir / f"{Path(name).stem}.obj"
        tu_stamp = obj_dir / f"{name}.json"
        cached = runtime.module._cached_fingerprint(tu_stamp)
        needs = missing or not object_file.is_file() or cached != signature
        plans.append((name, source, object_file, tu_stamp, signature, needs))
    changed = [plan for plan in plans if plan[5]]
    commands = []
    if changed and not pch_ready:
        commands.append(
            f'cl {sdk_flags} /c "{native / "pch.cpp"}" /Yc"pch.h" /Fp"{pch_file}" /Fo"{pch_obj}"'
        )
    others = [plan[1] for plan in changed if plan[0] != "worker.cpp"]
    if others:
        response = build / "changed.rsp"
        response.write_text("\n".join(f'"{path}"' for path in others) + "\n", encoding="utf-8")
        commands.append(
            f'cl {sdk_flags} /MP /c @"{response}" /Yu"pch.h" /Fp"{pch_file}" /Fo"{obj_dir}\\\\"'
        )
    for name, source, object_file, tu_stamp, signature, needs in changed:
        if name != "worker.cpp":
            continue
        commands.append(
            f'cl {sdk_flags} /DMECHDOG_BUILD_SOURCE_DIGEST=\\"{fingerprint}\\" '
            f'/c "{source}" /Yu"pch.h" /Fp"{pch_file}" /Fo"{object_file}"'
        )
    objects = " ".join(
        [f'"{pch_obj}"']
        + [f'"{obj_dir / (Path(name).stem + ".obj")}"' for name in runtime.module.NATIVE_TUS]
    )
    batch_lines = [
        "@echo off",
        "setlocal DisableDelayedExpansion",
        runtime.module.compiler_setup_script(c),
        f'"{sys.executable}" "{runtime.root / "tools/compiler_preflight.py"}"',
        "if errorlevel 1 exit /b 4",
    ]
    for command in commands:
        batch_lines.append(command)
        batch_lines.append("if errorlevel 1 exit /b 2")
    batch_lines.append(
        f'link /nologo /MACHINE:X64 /SUBSYSTEM:CONSOLE /OUT:"{exe}" {objects} {libs} '
        "bcrypt.lib kernel32.lib user32.lib wsock32.lib advapi32.lib mpr.lib winspool.lib "
        "netapi32.lib psapi.lib gdi32.lib shell32.lib comdlg32.lib ole32.lib ws2_32.lib"
    )
    batch_lines.append("if errorlevel 1 exit /b 3")
    batch_lines.extend(line for line in callback_script.splitlines() if line.strip())
    batch_lines.extend(line for line in loader_script.splitlines() if line.strip())
    batch_lines.append("exit /b 0")
    script = build / "build.cmd"
    script.write_text("\n".join(batch_lines) + "\n", encoding="utf-8")
    with (build / "build.log").open("wb") as log:
        result = subprocess.run(
            ["cmd.exe", "/d", "/c", str(script)],
            cwd=build,
            stdout=log,
            stderr=subprocess.STDOUT,
            timeout=600,
            creationflags=runtime.hidden_flags,
        )
    if result.returncode:
        diagnostic = runtime.module.diagnose_build_failure(
            result.returncode, runtime.module.read_build_log_tail(build / "build.log")
        )
        if result.returncode == 4:
            raise RuntimeError(
                f"MSVC/Windows SDK environment preflight failed; inspect {build / 'build.log'} (SDK discovery or registry access may be blocked)\n{diagnostic}"
            )
        raise RuntimeError(
            f"Native build failed ({result.returncode}); see {build / 'build.log'}\n{diagnostic}"
        )
    if changed and not pch_ready:
        runtime.module.write_json(
            pch_stamp,
            {"algorithm": runtime.module.FINGERPRINT_ALGORITHM, "fingerprint": pch_signature},
        )
    for name, source, object_file, tu_stamp, signature, needs in changed:
        runtime.module.write_json(
            tu_stamp,
            {"algorithm": runtime.module.FINGERPRINT_ALGORITHM, "fingerprint": signature},
        )
    # Publish callback metadata and DLL cache markers first; the worker cache
    # marker lands only after every earlier step succeeded, so an interrupted
    # publish is re-verified by the next locked build instead of trusted.
    record_callback()
    runtime.module._write_stamp_text(stamp, fingerprint)
    constants = subprocess.run(
        [str(exe), "constants"],
        env=runtime.module.native_environment(),
        capture_output=True,
        timeout=20,
        creationflags=runtime.hidden_flags,
    )
    if constants.returncode == 0:
        (build / "constants.json").write_bytes(constants.stdout)
    return exe
