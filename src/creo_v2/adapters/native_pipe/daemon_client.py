"""CreoEnginePort adapter speaking the 0x02 Length-Prefixed Framing v2 daemon protocol."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, cast

from creo_v2.adapters.native_pipe.win32_ipc import (
    cross_process_mutex,
    mutex_name_for_session,
    send_v2_frame_over_pipe,
)
from creo_v2.domain.dfm_rules import (
    MAX_SLOT_ASPECT_RATIO,
    MAX_WALL_RATIO_HOTSPOT,
    MIN_STEEL_GAP_MM,
    MIN_WALL_MM,
    SHUTOFF_MIN_DRAFT_DEG,
    DfmFinding,
    DfmSeverity,
    MoldComplexityEstimate,
)
from creo_v2.domain.errors import CreoV2Error, ErrorCode
from creo_v2.domain.models import (
    GeometryFingerprint,
    ModelChanges,
    ModelIdentity,
    ModelRef,
    ModelSummary,
    ModelType,
)
from creo_v2.ports.creo_engine import (
    AssembledComponent,
    BomPartInfo,
    ClearanceItem,
    CreoEnginePort,
    EngineAssembleResult,
    EngineDfmResult,
    EngineExecResult,
    EngineExportResult,
    EngineInspectResult,
    EngineRenderResult,
    FactoryArchiveResult,
    InterferenceItem,
    InterferenceSummary,
    KinematicSweepResult,
    RoundtripRecord,
    SessionSnapshot,
)
from creo_v2.ports.dfm_heatmap import DFM_FLAG_SOLID_CORE, DfmMeshScalars

DEFAULT_IDLE_SECONDS = 300
STARTUP_WAIT_SECONDS = 20.0
WATCHDOG_TIMEOUT_SECONDS = 2.0
DEFAULT_LONG_OP_TIMEOUT_SECONDS = 300.0

TransportFn = Callable[[str, dict[str, object], int, float], dict[str, object]]
_CODE_MAP: dict[str, ErrorCode] = {e.value: e for e in ErrorCode}


def _str_list(v: Any) -> list[str]:
    return [str(x) for x in v] if isinstance(v, list) else []


def _default_transport(
    pipe_name: str, payload: dict[str, object], connect_timeout_ms: int, io_timeout_s: float
) -> dict[str, object]:
    return send_v2_frame_over_pipe(
        pipe_name, payload, connect_timeout_ms=connect_timeout_ms, io_timeout_s=io_timeout_s
    )


def default_pipe_name(repo_root: Path, session_id: str = "") -> str:
    """Match legacy worker_daemon pipe naming so v1 and v2 share a single daemon instance."""
    base = str(repo_root.resolve()).lower()
    user = os.environ.get("USERNAME", "user").lower()
    digest = hashlib.sha256(f"{base}|{user}|{session_id.strip()}".encode()).hexdigest()[:16]
    return rf"\\.\pipe\mechdog_creo_worker_{digest}"


def _build_creo_env(repo_root: Path) -> dict[str, str]:
    env = os.environ.copy()
    cfg_path = repo_root / "config.json"
    if not cfg_path.is_file():
        return env
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return env
    creo_root = cfg.get("creo_root")
    if isinstance(creo_root, str) and creo_root:
        common = Path(creo_root) / "Common Files"
        dirs = [
            common / "x86e_win64/lib",
            common / "x86e_win64/obj",
            common / "libs/dfor/lib",
            Path(creo_root) / "Parametric/bin",
        ]
        prefix = ";".join(str(d) for d in dirs if d.is_dir())
        if prefix:
            env["PATH"] = f"{prefix};{env.get('PATH', '')}"
        env.setdefault("PRO_COMM_MSG_EXE", str(common / "x86e_win64/obj/pro_comm_msg.exe"))
        psf = Path(creo_root) / "Parametric/bin/parametric.psf"
        if not env.get("PTC_D_LICENSE_FILE") and psf.is_file():
            for line in psf.read_text(encoding="utf-8", errors="replace").splitlines():
                m = re.search(r"PTC_D_LICENSE_FILE[^=]*=(.+)$", line, re.I)
                if m and not line.lstrip().startswith("#"):
                    env["PTC_D_LICENSE_FILE"] = m.group(1).strip()
                    break
    return env


def _to_float3(val: Any) -> tuple[float, float, float]:
    if isinstance(val, (list, tuple)) and len(val) == 3:
        return (float(val[0]), float(val[1]), float(val[2]))
    return (0.0, 0.0, 0.0)


def _as_dict(val: Any) -> dict[str, Any]:
    return val if isinstance(val, dict) else {}


def _map_native_error(resp: dict[str, Any], default_stage: str = "native_exec") -> CreoV2Error:
    err_obj = resp.get("error")
    if isinstance(err_obj, dict):
        raw_code = str(err_obj.get("code", "DAEMON_UNAVAILABLE")).upper()
        tk_code = err_obj.get("tk_code")
        code = ErrorCode.CAPABILITY_UNAVAILABLE if tk_code == -40 else _CODE_MAP.get(raw_code, ErrorCode.REGEN_FAILED)
        cands = err_obj.get("candidates")
        return CreoV2Error(
            code,
            str(err_obj.get("message") or resp.get("reason") or "Creo native command failed."),
            stage=str(err_obj.get("stage") or default_stage),
            op_index=err_obj.get("op_index") if isinstance(err_obj.get("op_index"), int) else None,
            op_label=str(err_obj["op_label"]) if err_obj.get("op_label") else None,
            candidates=cands if isinstance(cands, list) else [],
            fix_hint=str(err_obj["fix_hint"]) if err_obj.get("fix_hint") else None,
            details={"tk_code": tk_code} if tk_code is not None else {},
        )
    return CreoV2Error(ErrorCode.DAEMON_UNAVAILABLE, str(resp.get("reason") or "Unknown native daemon error"), stage=default_stage)


def _parse_summary(raw: dict[str, Any], top: dict[str, Any]) -> ModelSummary:
    return ModelSummary(
        solid=bool(raw.get("solid", True)),
        volume_mm3=float(raw.get("volume_mm3", 0.0)),
        area_mm2=float(raw.get("area_mm2", 0.0)),
        mass_g=float(raw["mass_g"]) if raw.get("mass_g") is not None else None,
        bbox_mm=_to_float3(raw.get("bbox_mm")),
        features=int(raw.get("features", raw.get("feature_count", 0))),
        other_features=int(raw.get("other_features", raw.get("other_count", 0))),
        failed_features=int(raw.get("failed_features", 0)),
        bodies=int(raw.get("bodies", raw.get("body_count", 1))),
        accuracy_mm=float(top.get("accuracy_mm", raw.get("accuracy_mm", 0.001))),
        external_refs_count=int(top.get("external_refs_count", raw.get("external_refs_count", 0))),
        units=str(top.get("units_length") or raw.get("units") or "mmNs"),
    )


class NativePipeCreoEngine(CreoEnginePort):
    """Persistent v2 daemon client using 0x02 framing, Watchdog ctrl pipe, and Local\\ mutex."""

    def __init__(
        self,
        repo_root: Path,
        *,
        pipe_name: str | None = None,
        worker_exe: Path | None = None,
        idle_seconds: int = DEFAULT_IDLE_SECONDS,
        transport: TransportFn | None = None,
        auto_spawn: bool = True,
    ) -> None:
        self._repo_root = repo_root.resolve()
        self._worker_exe = worker_exe or (self._repo_root / "build/creo_worker.exe")
        self._state_file = self._repo_root / "build/worker_daemon.json"
        self._pipe_name = pipe_name or self._discover_or_default_pipe()
        self._ctrl_pipe_name = f"{self._pipe_name}_ctrl"
        self._idle_seconds = idle_seconds
        self._transport: TransportFn = transport or _default_transport
        self._auto_spawn = auto_spawn
        self._session_fp = hashlib.sha256(self._pipe_name.lower().encode()).hexdigest()[:16]

    @property
    def pipe_name(self) -> str:
        return self._pipe_name

    @property
    def ctrl_pipe_name(self) -> str:
        return self._ctrl_pipe_name

    def _read_state_json(self) -> dict[str, Any]:
        if not self._state_file.is_file():
            return {}
        try:
            return _as_dict(json.loads(self._state_file.read_text(encoding="utf-8-sig")))
        except (OSError, ValueError):
            return {}

    def _discover_or_default_pipe(self) -> str:
        pn = self._read_state_json().get("pipe_name")
        if isinstance(pn, str) and pn.startswith("\\\\.\\pipe\\"):
            return pn
        return default_pipe_name(self._repo_root, os.environ.get("MECHDOG_CREO_SESSION_ID", ""))

    def _kill_daemon_process(self) -> None:
        pid = self._read_state_json().get("pid")
        if not isinstance(pid, int) or pid <= 0 or os.name != "nt":
            return
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=5)
        except OSError:
            pass

    def _spawn_daemon(self) -> None:
        if not self._worker_exe.is_file():
            raise CreoV2Error(
                ErrorCode.DAEMON_UNAVAILABLE,
                f"creo_worker.exe not found at {self._worker_exe}.",
                stage="daemon_spawn",
                fix_hint="Run creo_recover(action='rebuild_worker') to build native creo_worker.exe.",
            )
        cmd = [str(self._worker_exe), "daemon", self._pipe_name, str(self._idle_seconds), str(self._state_file)]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        try:
            subprocess.Popen(
                cmd, cwd=self._worker_exe.parent, env=_build_creo_env(self._repo_root),
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=flags, close_fds=True,
            )
        except OSError as exc:
            raise CreoV2Error(ErrorCode.DAEMON_UNAVAILABLE, f"Failed to launch creo_worker.exe: {exc}", stage="daemon_spawn") from exc

        deadline = time.monotonic() + STARTUP_WAIT_SECONDS
        while time.monotonic() < deadline:
            try:
                if self._transport(self._pipe_name, {"cmd": "v2_ping", "req_id": uuid.uuid4().hex[:12]}, 400, 2.0).get("ok") is True:
                    return
            except Exception:
                time.sleep(0.2)
        raise CreoV2Error(ErrorCode.DAEMON_UNAVAILABLE, "Creo v2 daemon did not become ready within 20s.", stage="daemon_spawn")

    def _call_v2(
        self,
        cmd: str,
        params: dict[str, Any] | None = None,
        *,
        timeout_s: float = 30.0,
        allow_spawn: bool = True,
        kill_on_timeout: bool = False,
    ) -> dict[str, Any]:
        payload: dict[str, object] = {"cmd": cmd, "req_id": uuid.uuid4().hex[:12], **(params or {})}
        with cross_process_mutex(mutex_name_for_session(self._session_fp), timeout_ms=5000):
            try:
                resp = self._transport(self._pipe_name, payload, 1500, timeout_s)
            except ConnectionError:
                if not (allow_spawn and self._auto_spawn):
                    raise CreoV2Error(ErrorCode.DAEMON_UNAVAILABLE, f"Creo daemon is offline on pipe {self._pipe_name}.", stage="native_ipc") from None
                self._spawn_daemon()
                try:
                    resp = self._transport(self._pipe_name, payload, 2000, timeout_s)
                except Exception as exc:
                    raise CreoV2Error(ErrorCode.DAEMON_UNAVAILABLE, f"Daemon IPC failed after launch: {exc}", stage="native_ipc") from exc
            except TimeoutError as exc:
                if kill_on_timeout:
                    self._kill_daemon_process()
                    raise CreoV2Error(ErrorCode.UNKNOWN_OUTCOME, f"Daemon timed out during '{cmd}' (possible modal dialog); terminated.", stage="watchdog_timeout") from exc
                raise CreoV2Error(ErrorCode.TOOLKIT_BUSY, f"Daemon timed out waiting for '{cmd}' after {timeout_s:.1f}s.", stage="native_ipc") from exc
            except OSError as exc:
                raise CreoV2Error(ErrorCode.DAEMON_UNAVAILABLE, f"Named pipe I/O failure during '{cmd}': {exc}", stage="native_ipc") from exc

        if resp.get("ok") is not True:
            raise _map_native_error(resp, default_stage=cmd)
        data = resp.get("data")
        if isinstance(data, dict):
            result = dict(data)
            if "elapsed_ms" not in result and isinstance(resp.get("elapsed_ms"), int):
                result["elapsed_ms"] = resp["elapsed_ms"]
            return result
        return dict(resp)

    def ping(self) -> dict[str, Any]:
        return self._call_v2("v2_ping", timeout_s=5.0)

    def health_probe(self) -> dict[str, Any]:
        try:
            resp = self._transport(self._ctrl_pipe_name, {"cmd": "health_probe", "req_id": uuid.uuid4().hex[:12]}, 400, WATCHDOG_TIMEOUT_SECONDS)
            data = resp.get("data")
            return dict(data) if isinstance(data, dict) else dict(resp)
        except Exception:
            return {"ok": False, "state": "offline", "creo_alive": False}

    def session_action(
        self, action: str, *, target: ModelRef | None = None, work_dir: str | None = None, force_erase: bool = False
    ) -> dict[str, Any]:
        if action == "restart_daemon":
            return self.restart_daemon()
        params: dict[str, Any] = {"action": action}
        if target is not None:
            params["target"] = target.ref
        if work_dir is not None:
            params["work_dir"] = work_dir
        if force_erase:
            params["force_erase"] = True
        return self._call_v2("v2_session", params, timeout_s=15.0)

    def session_snapshot(self) -> SessionSnapshot:
        probe = self.health_probe()
        if probe.get("ok") is True:
            state: Literal["idle", "busy", "offline"] = "busy" if str(probe.get("state")) == "busy" else "idle"
            try:
                sess = self._call_v2("v2_session", {"action": "status"}, timeout_s=4.0, allow_spawn=False)
            except CreoV2Error:
                sess = {}
            return SessionSnapshot(
                connected=bool(probe.get("creo_alive", True)),
                daemon_pid=probe.get("pid") if isinstance(probe.get("pid"), int) else None,
                daemon_state=state,
                creo_alive=bool(probe.get("creo_alive", True)),
                gui_available=bool(probe.get("gui_available", True)),
                active_model=sess.get("active_model") if isinstance(sess.get("active_model"), str) else None,
                open_models=list(sess.get("open_models", [])) if isinstance(sess.get("open_models"), list) else [],
                work_dir=sess.get("work_dir") if isinstance(sess.get("work_dir"), str) else None,
            )
        try:
            ping_data = self._call_v2("v2_ping", timeout_s=3.0, allow_spawn=False)
            return SessionSnapshot(
                connected=True,
                daemon_pid=ping_data.get("pid") if isinstance(ping_data.get("pid"), int) else None,
                daemon_state="idle",
                creo_alive=True,
                gui_available=bool(ping_data.get("gui_available", True)),
            )
        except CreoV2Error:
            return SessionSnapshot(connected=False, daemon_state="offline", creo_alive=False)

    def inspect(
        self, target: ModelRef, *, level: str = "summary", filter_spec: dict[str, Any] | None = None,
        near: dict[str, Any] | None = None, page: int = 1, limit: int = 50,
    ) -> EngineInspectResult:
        params: dict[str, Any] = {"target": target.ref, "level": level, "page": page, "limit": limit}
        if filter_spec:
            params["filter"] = filter_spec
        if near:
            params["near"] = near.get("point") if "point" in near else near
        data = self._call_v2("v2_fast_inspect", params, timeout_s=20.0)
        summary_raw = _as_dict(data.get("summary")) or data
        state_hash = str(data.get("state_hash") or summary_raw.get("state_hash") or "")
        summary = _parse_summary(summary_raw, data)
        fp = GeometryFingerprint(
            units=summary.units, active_bodies=summary.bodies, volume_mm3=summary.volume_mm3,
            area_mm2=summary.area_mm2, bbox_mm=summary.bbox_mm, feature_digest=state_hash,
        )
        items = data.get("items") or data.get("features") or data.get("faces") or []
        anchors = data.get("selector_anchors") or []
        return EngineInspectResult(
            model=ModelIdentity(ref=target.ref, revision=0, state_hash=state_hash),
            summary=summary, level=level,
            items=items if isinstance(items, list) else [],
            page=int(data.get("page", page)),
            total_items=int(data.get("total_items", len(items) if isinstance(items, list) else 0)),
            selector_anchors=anchors if isinstance(anchors, list) else [],
            fingerprint=fp, elapsed_ms=int(data.get("elapsed_ms", 0)),
        )

    def render(
        self, target: ModelRef, *, mode: str = "single", output_dir: str,
        section_planes: list[dict[str, Any]] | None = None, exclude_parts: list[str] | None = None,
    ) -> EngineRenderResult:
        params: dict[str, Any] = {"target": target.ref, "mode": mode, "output_dir": output_dir, "hide_datums": True}
        if section_planes:
            params["section_planes"] = section_planes
        if exclude_parts:
            params["exclude_parts"] = exclude_parts
        data = self._call_v2("v2_render", params, timeout_s=25.0)
        paths: list[str] = []
        views: list[str] = []
        for entry in data.get("images", []) if isinstance(data.get("images"), list) else []:
            if isinstance(entry, dict) and isinstance(entry.get("path"), str):
                paths.append(entry["path"])
                views.append(str(entry.get("name", f"view_{len(views)}")))
            elif isinstance(entry, str):
                paths.append(entry)
                views.append(f"view_{len(views)}")
        return EngineRenderResult(
            image_paths=paths, mode=str(data.get("mode", mode)), views=views,
            elapsed_ms=int(data.get("elapsed_ms", 0)), model_mutated=bool(data.get("model_contaminated", False)),
        )

    def execute_plan(
        self, target: ModelRef, *, create: bool, model_type: ModelType, ops: list[dict[str, Any]],
        verify: dict[str, Any] | None = None, work_dir: str | None = None,
        render_preview_path: str | None = None, timeout_s: float = DEFAULT_LONG_OP_TIMEOUT_SECONDS,
    ) -> EngineExecResult:
        params: dict[str, Any] = {
            "target": target.ref, "create": create, "model_type": model_type,
            "ops": ops, "save": True, "verify_reload": True,
        }
        if verify:
            params["assertions"] = verify
        if work_dir:
            params["work_dir"] = work_dir
        if render_preview_path:
            params["render_preview_path"] = render_preview_path
        data = self._call_v2("v2_exec_plan", params, timeout_s=timeout_s, kill_on_timeout=True)
        model_raw, summary_raw = _as_dict(data.get("model")), _as_dict(data.get("summary"))
        changes_raw, verified_raw = _as_dict(data.get("changes")), _as_dict(data.get("verified"))
        state_hash = str(model_raw.get("state_hash") or data.get("state_hash") or "")
        summary = _parse_summary(summary_raw, data)
        fp = GeometryFingerprint(
            units=summary.units, active_bodies=summary.bodies, volume_mm3=summary.volume_mm3,
            area_mm2=summary.area_mm2, bbox_mm=summary.bbox_mm, feature_digest=state_hash,
        )
        return EngineExecResult(
            ok=True, model=ModelIdentity(ref=target.ref, revision=0, state_hash=state_hash),
            summary=summary, fingerprint=fp,
            changes=ModelChanges(
                created=list(changes_raw.get("created", [])),
                modified=list(changes_raw.get("modified", [])),
                deleted=list(changes_raw.get("deleted", [])),
            ),
            produced_models=cast(list[dict[str, Any]], data.get("produced_models", [])),
            saved_reloaded=bool(verified_raw.get("saved_reloaded", True)),
            assertions_passed=bool(verified_raw.get("assertions_passed", True)),
            preview_path=str(data["preview_path"]) if isinstance(data.get("preview_path"), str) else None,
            elapsed_ms=int(data.get("elapsed_ms", 0)),
        )

    def mirror_part(
        self, target: ModelRef, *, output_path: str, mirror_plane: str | dict[str, Any] = "RIGHT",
        mode: str = "shell_pair_mirror", strategy: str = "auto", break_dependency: bool = False,
        overwrite: bool = False, timeout_s: float = DEFAULT_LONG_OP_TIMEOUT_SECONDS,
    ) -> EngineExecResult:
        params: dict[str, Any] = {
            "target": target.ref, "output_path": output_path, "mirror_plane": mirror_plane,
            "mode": mode, "strategy": strategy, "break_dependency": break_dependency,
            "overwrite": overwrite, "save": True, "verify_reload": True,
        }
        data = self._call_v2("v2_mirror_part", params, timeout_s=timeout_s, kill_on_timeout=True)
        src_raw, summary_raw = _as_dict(data.get("source_model")), _as_dict(data.get("summary"))
        verified_raw = _as_dict(data.get("verified"))
        src_state_hash = str(src_raw.get("state_hash") or "")
        summary = _parse_summary(summary_raw, data)
        fp = GeometryFingerprint(
            units=summary.units, active_bodies=summary.bodies, volume_mm3=summary.volume_mm3,
            area_mm2=summary.area_mm2, bbox_mm=summary.bbox_mm, feature_digest=src_state_hash,
        )
        extra: dict[str, Any] = {str(k): data[k] for k in ("mode", "strategy_used", "symmetry_check") if k in data}
        return EngineExecResult(
            ok=True, model=ModelIdentity(ref=target.ref, revision=0, state_hash=src_state_hash),
            summary=summary, fingerprint=fp, changes=ModelChanges(created=["mirror_part"]),
            produced_models=cast(list[dict[str, Any]], data.get("produced_models", [])),
            saved_reloaded=bool(verified_raw.get("saved_reloaded", True)),
            assertions_passed=bool(verified_raw.get("assertions_passed", True)),
            extra_meta=extra, elapsed_ms=int(data.get("elapsed_ms", 0)),
        )

    def split_bodies(
        self, target: ModelRef, *, output_dir: str, mode: str = "independent",
        break_dependency: bool = False, bodies: list[dict[str, Any]] | None = None,
        assemble_into: str | None = None, overwrite: bool = False,
        timeout_s: float = DEFAULT_LONG_OP_TIMEOUT_SECONDS,
    ) -> EngineExecResult:
        params: dict[str, Any] = {
            "target": target.ref, "output_dir": output_dir, "mode": mode,
            "break_dependency": break_dependency, "overwrite": overwrite,
            "save": True, "verify_reload": True,
        }
        if bodies:
            params["bodies"] = bodies
        if assemble_into:
            params["assemble_into"] = assemble_into
        data = self._call_v2("v2_split_bodies", params, timeout_s=timeout_s, kill_on_timeout=True)
        src_raw, verified_raw = _as_dict(data.get("source_model")), _as_dict(data.get("verified"))
        state_hash = str(src_raw.get("state_hash") or data.get("state_hash") or "")
        summary = _parse_summary(_as_dict(data.get("summary")), data)
        fp = GeometryFingerprint(
            units=summary.units, active_bodies=summary.bodies, volume_mm3=summary.volume_mm3,
            area_mm2=summary.area_mm2, bbox_mm=summary.bbox_mm, feature_digest=state_hash,
        )
        extra: dict[str, Any] = {str(k): data[k] for k in ("mode", "assembly") if k in data}
        return EngineExecResult(
            ok=True, model=ModelIdentity(ref=target.ref, revision=0, state_hash=state_hash),
            summary=summary, fingerprint=fp, changes=ModelChanges(created=["split_bodies"]),
            produced_models=cast(list[dict[str, Any]], data.get("produced_models", [])),
            saved_reloaded=bool(verified_raw.get("saved_reloaded", True)),
            assertions_passed=bool(verified_raw.get("assertions_passed", True)),
            extra_meta=extra, elapsed_ms=int(data.get("elapsed_ms", 0)),
        )

    def import_geometry(
        self, target: ModelRef, *, file_path: str, fmt: str | None = None,
        work_dir: str | None = None, timeout_s: float = 120.0,
    ) -> EngineExecResult:
        params: dict[str, Any] = {
            "file_path": file_path, "target": target.ref, "save": True, "verify_reload": True,
        }
        if fmt:
            params["format"] = fmt.lower()
        if work_dir:
            params["work_dir"] = work_dir
        data = self._call_v2("v2_import", params, timeout_s=timeout_s, kill_on_timeout=True)
        model_raw, summary_raw = _as_dict(data.get("model")), _as_dict(data.get("summary"))
        verified_raw = _as_dict(data.get("verified"))
        state_hash = str(model_raw.get("state_hash") or data.get("state_hash") or "")
        summary = _parse_summary(summary_raw, data)
        fp = GeometryFingerprint(
            units=summary.units, active_bodies=summary.bodies, volume_mm3=summary.volume_mm3,
            area_mm2=summary.area_mm2, bbox_mm=summary.bbox_mm, feature_digest=state_hash,
        )
        return EngineExecResult(
            ok=True, model=ModelIdentity(ref=target.ref, revision=0, state_hash=state_hash),
            summary=summary, fingerprint=fp, changes=ModelChanges(created=["import_geometry"]),
            saved_reloaded=bool(verified_raw.get("saved_reloaded", True)),
            assertions_passed=bool(verified_raw.get("assertions_passed", True)),
            elapsed_ms=int(data.get("elapsed_ms", 0)),
        )

    def assemble(
        self, target: ModelRef, *, create: bool, actions: list[dict[str, Any]],
        check_interference: bool = True, compute_clearance: bool = True,
        interference_allowlist: list[dict[str, Any]] | None = None,
        kinematic_sweep: dict[str, Any] | None = None,
        work_dir: str | None = None, timeout_s: float = DEFAULT_LONG_OP_TIMEOUT_SECONDS,
    ) -> EngineAssembleResult:
        params: dict[str, Any] = {
            "target": target.ref, "create": create, "actions": actions,
            "check_interference": check_interference, "compute_clearance": compute_clearance,
            "save": True, "verify_reload": True,
        }
        if interference_allowlist:
            params["interference_allowlist"] = interference_allowlist
        if kinematic_sweep:
            params["kinematic_sweep"] = kinematic_sweep
        if work_dir:
            params["work_dir"] = work_dir
        data = self._call_v2("v2_assemble", params, timeout_s=timeout_s, kill_on_timeout=True)
        model_raw, summary_raw = _as_dict(data.get("model")), _as_dict(data.get("summary"))
        changes_raw, verified_raw = _as_dict(data.get("changes")), _as_dict(data.get("verified"))
        intf_raw = _as_dict(data.get("interference"))
        state_hash = str(model_raw.get("state_hash") or data.get("state_hash") or "")
        comps = [AssembledComponent.model_validate(c) for c in data.get("components", []) if isinstance(c, dict)]
        intf_items = [InterferenceItem.model_validate(i) for i in intf_raw.get("items", []) if isinstance(i, dict)]
        verdict_raw = str(intf_raw.get("verdict", "PASS")).upper()
        verdict: Literal["PASS", "PASS_WITH_INTENT", "FAIL"] = (
            "FAIL" if verdict_raw == "FAIL" else ("PASS_WITH_INTENT" if verdict_raw == "PASS_WITH_INTENT" else "PASS")
        )
        intf = InterferenceSummary(
            verdict=verdict,
            total_pairs=int(intf_raw.get("total_pairs", len(intf_items))),
            failed_pairs=int(intf_raw.get("failed_pairs", 0)),
            allowed_pairs=int(intf_raw.get("allowed_pairs", 0)),
            items=intf_items,
        )
        clrs = [ClearanceItem.model_validate(c) for c in data.get("clearances", []) if isinstance(c, dict)]
        sweep_raw = data.get("kinematic_sweep")
        sweep = KinematicSweepResult.model_validate(sweep_raw) if isinstance(sweep_raw, dict) else None
        snaps = [str(s) for s in data.get("snapshots", [])] if isinstance(data.get("snapshots"), list) else []
        return EngineAssembleResult(
            ok=True, model=ModelIdentity(ref=target.ref, revision=0, state_hash=state_hash),
            summary=_parse_summary(summary_raw, data),
            placed=list(changes_raw.get("placed", [])), removed=list(changes_raw.get("removed", [])),
            components=comps, bom_summary=cast(list[dict[str, Any]], data.get("bom_summary", [])),
            interference=intf, clearances=clrs, kinematic_sweep=sweep, snapshots=snaps,
            saved_reloaded=bool(verified_raw.get("saved_reloaded", True)),
            elapsed_ms=int(data.get("elapsed_ms", 0)),
        )

    def dfm_audit(
        self, target: ModelRef, *, main_pull_dir: tuple[float, float, float],
        slider_dirs: list[tuple[float, float, float]] | None = None,
        material: str = "ABS", nominal_wall_mm: float | None = None,
        surface_finish: str = "spark_erode", shutoff_check: bool = True,
        shutoff_selectors: list[dict[str, Any]] | None = None,
        interference_allowlist: list[dict[str, Any]] | None = None,
        include_mesh_scalars: bool = False, work_dir: str | None = None,
        timeout_s: float = 60.0,
    ) -> EngineDfmResult:
        params: dict[str, Any] = {
            "target": target.ref, "main_pull_dir": list(main_pull_dir),
            "slider_dirs": [list(d) for d in (slider_dirs or [])],
            "material": material, "surface_finish": surface_finish,
            "min_wall_mm": MIN_WALL_MM, "max_wall_ratio": MAX_WALL_RATIO_HOTSPOT,
            "min_steel_mm": MIN_STEEL_GAP_MM, "max_slot_aspect_ratio": MAX_SLOT_ASPECT_RATIO,
            "shutoff_check": shutoff_check, "shutoff_min_deg": SHUTOFF_MIN_DRAFT_DEG,
            "shutoff_selectors": shutoff_selectors or [],
            "include_mesh_scalars": include_mesh_scalars, "max_defects": 32,
        }
        if interference_allowlist:
            params["interference_allowlist"] = interference_allowlist
        if nominal_wall_mm is not None:
            params["nominal_wall_mm"] = nominal_wall_mm
        if work_dir:
            params["work_dir"] = work_dir
        data = self._call_v2("v2_dfm_audit", params, timeout_s=timeout_s)
        m_raw = _as_dict(data.get("model"))
        c_raw = _as_dict(data.get("mold_complexity_estimate"))
        complexity = MoldComplexityEstimate(
            sliders=int(c_raw.get("sliders_needed", c_raw.get("sliders", 0))),
            lifters=int(c_raw.get("lifters_needed", c_raw.get("lifters", 0))),
            dead_undercut_faces=int(c_raw.get("dead_undercut_faces", 0)),
            thin_wall_zones=int(c_raw.get("thin_wall_zones", 0)),
            hotspot_zones=int(c_raw.get("thick_hotspot_zones", c_raw.get("hotspot_zones", 0))),
            thin_steel_zones=int(c_raw.get("thin_steel_zones", 0)),
            shutoff_violations=int(c_raw.get("shutoff_violations", 0)),
        )
        findings: list[DfmFinding] = []
        for d in data.get("defects", []) if isinstance(data.get("defects"), list) else []:
            if not isinstance(d, dict):
                continue
            sev_raw = str(d.get("severity", "error")).lower()
            sev = DfmSeverity.WARNING if sev_raw in ("warn", "warning") else DfmSeverity.FAIL
            pt = d.get("point_mm")
            anchor = _to_float3(pt) if isinstance(pt, (list, tuple)) and len(pt) == 3 else None
            findings.append(
                DfmFinding(
                    category=str(d.get("category", "unknown")), severity=sev,
                    message=str(d.get("message") or d.get("id") or "DFM violation"),
                    measured_value=float(d["measured"]) if isinstance(d.get("measured"), (int, float)) else None,
                    limit_value=float(d["threshold"]) if isinstance(d.get("threshold"), (int, float)) else None,
                    anchor_point=anchor, selector_hint=_as_dict(d.get("selector")),
                )
            )
        mesh_scalars: DfmMeshScalars | None = None
        ms_raw = data.get("mesh_scalars")
        if isinstance(ms_raw, dict):
            rf_val = ms_raw.get("tri_flags")
            rt_val = ms_raw.get("tri_thickness_mm")
            rs_val = ms_raw.get("tri_steel_gap_mm", ms_raw.get("tri_steel_mm"))
            raw_flags: list[Any] = rf_val if isinstance(rf_val, list) else []
            raw_thick: list[float] = [float(x) for x in rt_val] if isinstance(rt_val, list) else []
            raw_steel: list[float] = [float(x) for x in rs_val] if isinstance(rs_val, list) else []
            # Direct zero-overhead pass-through aligned with #63/#65 canonical DFM_FLAG_* bitmask.
            flags_out = [
                int(cf) | (DFM_FLAG_SOLID_CORE if idx < len(raw_thick) and raw_thick[idx] < 0.0 else 0)
                for idx, cf in enumerate(raw_flags)
            ]
            mesh_scalars = DfmMeshScalars(
                vertices=ms_raw.get("vertices", []), triangles=ms_raw.get("triangles", []),
                tri_normals=ms_raw.get("tri_normals", []), tri_draft_deg=ms_raw.get("tri_draft_deg", []),
                tri_thickness_mm=raw_thick, tri_steel_gap_mm=raw_steel, tri_flags=flags_out,
            )
        verdict_raw = str(data.get("verdict", "PASS")).upper()
        verdict_v: Literal["PASS", "WARN", "FAIL"] = (
            "FAIL" if verdict_raw == "FAIL" else ("WARN" if verdict_raw in ("WARN", "WARNING") else "PASS")
        )
        return EngineDfmResult(
            model=ModelIdentity(ref=target.ref, revision=0, state_hash=str(m_raw.get("state_hash") or "")),
            verdict=verdict_v, stats=_as_dict(data.get("stats")), complexity=complexity,
            findings=findings, mesh_scalars=mesh_scalars, elapsed_ms=int(data.get("elapsed_ms", 0)),
        )

    def restore_from_checkpoint(self, target: ModelRef, checkpoint_file: str) -> EngineInspectResult:
        try:
            self._call_v2("v2_session", {"action": "erase", "target": target.ref, "force_erase": True}, timeout_s=10.0)
        except CreoV2Error:
            pass
        self._call_v2("v2_session", {"action": "open", "target": checkpoint_file}, timeout_s=15.0)
        return self.inspect(target, level="summary")

    def export_model(
        self, target: ModelRef, *, fmt: str, output_path: str,
        roundtrip_verify: bool = True, sla_preset: dict[str, Any] | None = None,
        work_dir: str | None = None,
    ) -> EngineExportResult:
        params: dict[str, Any] = {"target": target.ref, "format": fmt.lower(), "output_path": output_path, "roundtrip_verify": roundtrip_verify}
        if work_dir:
            params["work_dir"] = work_dir
        if sla_preset:
            for key in ("chord_height", "angle_control"):
                if key in sla_preset:
                    params[key] = sla_preset[key]
        data = self._call_v2("v2_export", params, timeout_s=30.0)
        files = _str_list(data.get("exported_files")) or [str(data.get("output_path") or output_path)]
        rt = _as_dict(data.get("roundtrip"))
        return EngineExportResult(
            exported_files=files, roundtrip_verified=data.get("roundtrip_verified", rt.get("verified")),
            closed_solid=data.get("closed_solid", rt.get("closed_solid")),
            open_quilts=data.get("open_quilts", rt.get("open_quilts")),
            volume_error_pct=data.get("volume_error_pct", rt.get("volume_error_pct")),
            warnings=_str_list(data.get("warnings")), elapsed_ms=int(data.get("elapsed_ms", 0)),
        )

    def factory_archive(
        self, target: ModelRef, *, output_dir: str, bom_source_assembly: ModelRef | None = None,
        export_parts_universal: bool = True, export_parts_stl: bool = True, roundtrip_verify: bool = True,
        enforce_accuracy_mm: float = 0.001, auto_fix_accuracy: bool = False,
        chord_height: float = 0.015, angle_control: float = 0.5, work_dir: str | None = None, timeout_s: float = 120.0,
    ) -> FactoryArchiveResult:
        params: dict[str, Any] = {
            "target": target.ref, "output_dir": output_dir, "archive_native": True, "export_universal_cad": True,
            "export_parts_universal": export_parts_universal, "export_sla_stl": True, "export_parts_stl": export_parts_stl,
            "roundtrip_verify": roundtrip_verify, "enforce_accuracy_mm": enforce_accuracy_mm,
            "auto_fix_accuracy": auto_fix_accuracy, "chord_height": chord_height, "angle_control": angle_control,
        }
        if bom_source_assembly is not None:
            params["bom_source_assembly"] = bom_source_assembly.ref
        if work_dir:
            params["work_dir"] = work_dir
        data = self._call_v2("v2_factory_archive", params, timeout_s=timeout_s)
        nat, univ, sla, bom = _as_dict(data.get("native_archive")), _as_dict(data.get("universal_cad")), _as_dict(data.get("sla_stl")), _as_dict(data.get("bom"))
        rt_records = [RoundtripRecord.model_validate(x) for x in (univ.get("roundtrip_results") or []) if isinstance(x, dict)]
        bom_items: list[BomPartInfo] = []
        for row in bom.get("items") or []:
            if not isinstance(row, dict):
                continue
            pid = str(row.get("part_id") or row.get("model_name") or "").strip()
            if not pid:
                continue
            mtype = str(row.get("model_type") or "part")
            qty_raw = row.get("qty_per_set") if row.get("qty_per_set") is not None else row.get("qty", 1)
            bom_items.append(BomPartInfo(
                part_id=pid, model_name=str(row.get("model_name") or pid.upper()),
                ref=str(row.get("ref") or f"{pid}.{'asm' if mtype == 'assembly' else 'prt'}"),
                model_type=mtype, qty_per_set=int(qty_raw or 1), volume_mm3=float(row.get("volume_mm3", 0.0)),
                area_mm2=float(row.get("area_mm2", 0.0)), bbox_mm=_to_float3(row.get("bbox_mm")),
                accuracy_type=str(row.get("accuracy_type") or "absolute"),
                accuracy_mm=float(row.get("accuracy_mm", enforce_accuracy_mm)),
                accuracy_ok=bool(row.get("accuracy_ok", True)), external_refs_count=int(row.get("external_refs_count", 0)),
                naming_ok=bool(row.get("naming_ok", True)),
                disk_file=str(row["disk_file"]) if isinstance(row.get("disk_file"), str) else None,
            ))
        src_ref = bom_source_assembly or target
        return FactoryArchiveResult(
            target=str(data.get("target") or target.ref),
            target_model_name=str(data.get("target_model_name") or target.model_name.upper()),
            target_model_type=str(data.get("target_model_type") or target.model_type),
            output_dir=str(data.get("output_dir") or output_dir),
            native_dir=str(nat.get("dir") or ""), native_files=_str_list(nat.get("files")),
            purged_versions_removed=int(nat.get("purged_versions_removed", 0)),
            unique_models_count=int(nat.get("unique_models_count", len(bom_items))),
            missing_components=_str_list(nat.get("missing_components")),
            accuracy_target_mm=float(nat.get("accuracy_target_mm", enforce_accuracy_mm)),
            accuracy_auto_fixed=_str_list(nat.get("accuracy_auto_fixed")),
            accuracy_ok=bool(nat.get("accuracy_ok", True)),
            accuracy_issues=[dict(x) for x in (nat.get("accuracy_issues") or []) if isinstance(x, dict)],
            naming_ok=bool(nat.get("naming_ok", True)),
            naming_issues=[dict(x) for x in (nat.get("naming_issues") or []) if isinstance(x, dict)],
            native_passed=bool(nat.get("passed", True)),
            universal_dir=str(univ.get("dir") or ""), step_files=_str_list(univ.get("step_files")),
            parasolid_files=_str_list(univ.get("parasolid_files")),
            parasolid_available=bool(univ.get("parasolid_available", True)),
            roundtrip_results=rt_records,
            all_roundtrip_verified=bool(univ.get("all_roundtrip_verified", data.get("roundtrip_verified", True))),
            sla_dir=str(sla.get("dir") or ""), sla_files=_str_list(sla.get("files")),
            chord_height_mm=float(sla.get("chord_height_mm", chord_height)),
            angle_control_deg=float(sla.get("angle_control_deg", angle_control)),
            bom_source_assembly=str(bom.get("source_assembly") or src_ref.model_name.upper()),
            bom_source_ref=str(bom.get("source_ref") or src_ref.ref),
            total_unique_parts=int(bom.get("total_unique_parts", len(bom_items))),
            total_instances=int(bom.get("total_instances", sum(p.qty_per_set for p in bom_items))),
            total_volume_mm3=float(bom.get("total_volume_mm3", sum(p.volume_mm3 * p.qty_per_set for p in bom_items))),
            bom_items=bom_items, exported_files=_str_list(data.get("exported_files")),
            roundtrip_verified=bool(data.get("roundtrip_verified", univ.get("all_roundtrip_verified", True))),
            warnings=_str_list(data.get("warnings")), elapsed_ms=int(data.get("elapsed_ms", 0)),
        )

    def probe_licenses(self) -> dict[str, Any]:
        return self._call_v2("v2_probe_licenses", {}, timeout_s=20.0)

    def setup_callback(self, *, apply: bool = False) -> dict[str, Any]:
        return self._call_v2("v2_setup_callback", {"action": "write_config" if apply else "status"}, timeout_s=10.0)

    def restart_daemon(self) -> dict[str, Any]:
        try:
            self._call_v2("v2_session", {"action": "shutdown"}, timeout_s=3.0, allow_spawn=False)
            time.sleep(0.25)
        except CreoV2Error:
            self._kill_daemon_process()
            time.sleep(0.25)
        return self.ping() if self._auto_spawn else {"ok": True, "restarted": False}

    def model_exists_in_session(self, target: ModelRef) -> bool:
        try:
            resp = self._call_v2("v2_session", {"action": "list"}, timeout_s=5.0, allow_spawn=False)
        except CreoV2Error:
            return False
        models = resp.get("models") or resp.get("open_models") or []
        if not isinstance(models, list):
            return False
        w_name, w_file = target.model_name.lower(), target.filename.lower()
        for item in models:
            low = (item.get("name", "") if isinstance(item, dict) else str(item)).lower()
            if low in (w_name, w_file) or low.startswith(f"{w_file}."):
                return True
        return False

    def raw_command(
        self, cmd: str, params: dict[str, Any] | None = None, *, timeout_s: float = 30.0
    ) -> dict[str, Any]:
        """Developer-mode passthrough (only exposed when CREO_MCP_DEV=1)."""
        return self._call_v2(cmd, params or {}, timeout_s=timeout_s)
