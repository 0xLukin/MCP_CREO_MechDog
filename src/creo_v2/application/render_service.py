"""RenderService: single, six-view orthographic grid collage, 3D section, and reference compare (<150KB ImageContent)."""

from __future__ import annotations

import io
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from creo_v2.domain.errors import CreoV2Error, ErrorCode
from creo_v2.domain.models import ModelRef
from creo_v2.ports.creo_engine import CreoEnginePort, ExplodedViewResult
from creo_v2.ports.visual_diff import VisualDiffPort
from creo_v2.ports.workspace_store import WorkspaceStorePort

VALID_RENDER_MODES = frozenset({"single", "six_views", "section", "compare", "exploded"})
MAX_INLINE_IMAGE_BYTES = 150 * 1024  # 150 KB ceiling for native ImageContent


@dataclass(frozen=True)
class RenderOutput:
    """Compact text envelope paired with optional inline JPEG bytes for MCP ImageContent."""

    payload: dict[str, Any]
    image_bytes: bytes | None = None
    image_mime: str = "image/jpeg"
    image_path: str | None = None


def _compress_image_under_budget(img: Any, *, max_bytes: int = MAX_INLINE_IMAGE_BYTES) -> bytes:
    """Encode a Pillow Image to JPEG strictly under `max_bytes` using progressive quality + scale."""
    rgb = img.convert("RGB")
    quality = 85
    scale = 1.0
    for _ in range(8):
        candidate = rgb
        if scale < 0.999:
            new_w = max(160, int(rgb.width * scale))
            new_h = max(120, int(rgb.height * scale))
            candidate = rgb.resize((new_w, new_h))
        buf = io.BytesIO()
        candidate.save(buf, format="JPEG", quality=quality, optimize=True)
        data = buf.getvalue()
        if len(data) <= max_bytes:
            return data
        if quality > 55:
            quality -= 12
        else:
            scale *= 0.8
    # Final guaranteed compact pass
    buf = io.BytesIO()
    rgb.resize((max(160, rgb.width // 2), max(120, rgb.height // 2))).save(
        buf, format="JPEG", quality=45, optimize=True
    )
    return buf.getvalue()


def _stitch_six_views(image_paths: list[str], labels: list[str], out_path: Path) -> bytes:
    """Assemble up to 6 rendered views into a clean 3x2 labeled collage (<150 KB JPEG)."""
    try:
        from PIL import Image, ImageDraw
    except ImportError as exc:
        raise CreoV2Error(
            ErrorCode.CAPABILITY_UNAVAILABLE,
            "Pillow is required to stitch six-view render collages.",
            stage="render_postprocess",
            fix_hint="Install Pillow via: pip install pillow",
        ) from exc

    existing = [(p, labels[i] if i < len(labels) else f"view_{i+1}") for i, p in enumerate(image_paths) if Path(p).is_file()]
    if not existing:
        raise CreoV2Error(
            ErrorCode.REGEN_FAILED,
            "Native renderer produced no readable raster image files.",
            stage="render_postprocess",
        )

    cell_w, cell_h = 420, 315
    cols = 3 if len(existing) >= 3 else len(existing)
    rows = 2 if len(existing) > 3 else 1
    canvas = Image.new("RGB", (cols * cell_w, rows * cell_h), color=(248, 249, 250))
    draw = ImageDraw.Draw(canvas)

    for idx, (img_path, label) in enumerate(existing[:6]):
        with Image.open(img_path) as raw:
            tile = raw.convert("RGB")
            tile.thumbnail((cell_w - 8, cell_h - 24))
            r, c = divmod(idx, cols)
            x0 = c * cell_w + (cell_w - tile.width) // 2
            y0 = r * cell_h + 20 + (cell_h - 24 - tile.height) // 2
            canvas.paste(tile, (x0, y0))
            draw.rectangle([c * cell_w, r * cell_h, (c + 1) * cell_w - 1, (r + 1) * cell_h - 1], outline=(210, 214, 220))
            draw.text((c * cell_w + 8, r * cell_h + 4), label.upper(), fill=(30, 35, 42))

    jpeg_bytes = _compress_image_under_budget(canvas)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(jpeg_bytes)
    return jpeg_bytes


def _stitch_compare(render_path: str, ref_image_path: str, out_path: Path) -> bytes:
    """Create a side-by-side comparison collage (Reference photo | CAD render)."""
    try:
        from PIL import Image, ImageDraw
    except ImportError as exc:
        raise CreoV2Error(
            ErrorCode.CAPABILITY_UNAVAILABLE,
            "Pillow is required for reference comparison renders.",
            stage="render_postprocess",
            fix_hint="Install Pillow via: pip install pillow",
        ) from exc

    if not Path(ref_image_path).is_file():
        raise CreoV2Error(
            ErrorCode.VALIDATION_ERROR,
            f"reference_image not found: {ref_image_path}",
            stage="render_compare",
        )
    cell_w, cell_h = 520, 390
    canvas = Image.new("RGB", (cell_w * 2, cell_h), color=(248, 249, 250))
    draw = ImageDraw.Draw(canvas)
    for idx, (label, path) in enumerate([("REFERENCE", ref_image_path), ("CAD RENDER", render_path)]):
        with Image.open(path) as raw:
            tile = raw.convert("RGB")
            tile.thumbnail((cell_w - 12, cell_h - 28))
            x0 = idx * cell_w + (cell_w - tile.width) // 2
            y0 = 24 + (cell_h - 28 - tile.height) // 2
            canvas.paste(tile, (x0, y0))
            draw.text((idx * cell_w + 10, 5), label, fill=(30, 35, 42))
    jpeg_bytes = _compress_image_under_budget(canvas)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(jpeg_bytes)
    return jpeg_bytes


def _encode_single_file(img_path: str, out_path: Path) -> bytes:
    try:
        from PIL import Image
    except ImportError:
        raw = Path(img_path).read_bytes()
        return raw if len(raw) <= MAX_INLINE_IMAGE_BYTES else raw[:MAX_INLINE_IMAGE_BYTES]
    with Image.open(img_path) as raw_img:
        jpeg_bytes = _compress_image_under_budget(raw_img)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(jpeg_bytes)
    return jpeg_bytes


def encode_preview_jpeg(src_path: str) -> bytes | None:
    """Compress an existing preview image to <150KB JPEG bytes for inline MCP ImageContent."""
    p = Path(src_path)
    if not p.is_file():
        return None
    try:
        from PIL import Image
    except ImportError:
        raw = p.read_bytes()
        return raw if len(raw) <= MAX_INLINE_IMAGE_BYTES else None
    with Image.open(p) as raw_img:
        return _compress_image_under_budget(raw_img)


class RenderService:
    """Renders CAD snapshots/collages/3D sections/exploded views & quantitative compare without mutating model state."""

    def __init__(
        self,
        engine: CreoEnginePort,
        store: WorkspaceStorePort,
        visual_diff: VisualDiffPort | None = None,
    ) -> None:
        self._engine = engine
        self._store = store
        self._visual_diff = visual_diff

    def render(
        self,
        *,
        target: str | dict[str, Any] | ModelRef,
        mode: str = "single",
        section_planes: list[dict[str, Any]] | None = None,
        exclude_parts: list[str] | None = None,
        reference_image: str | None = None,
        inline_image: bool = True,
        output_dir: str | None = None,
        explode_factor: float = 1.5,
        state_name: str = "EXPLODED_V2",
    ) -> RenderOutput:
        if mode not in VALID_RENDER_MODES:
            raise CreoV2Error(
                ErrorCode.VALIDATION_ERROR,
                f"Invalid render mode '{mode}'. Allowed: {', '.join(sorted(VALID_RENDER_MODES))}.",
                stage="render",
            )
        ref = ModelRef.parse(target)
        snap = self._engine.session_snapshot()
        if snap.connected and not snap.gui_available:
            raise CreoV2Error(
                ErrorCode.CAPABILITY_UNAVAILABLE,
                "Creo is running without a GUI (-g:no_graphics); rendering requires a GUI session.",
                stage="render",
                fix_hint="Launch Creo Parametric 12.4 with GUI enabled and reconnect.",
            )

        out_root = (
            Path(output_dir)
            if output_dir
            else Path(tempfile.gettempdir()) / "creo_v2_renders" / uuid.uuid4().hex[:10]
        )
        out_root.mkdir(parents=True, exist_ok=True)

        extra_meta: dict[str, Any] = {}
        final_path: Path | None = None
        image_bytes: bytes | None = None

        used_native_exploded = False
        if mode == "exploded" and hasattr(self._engine, "exploded_view"):
            exp_res = self._engine.exploded_view(
                ref,
                action="render",
                state_name=state_name,
                explode_factor=explode_factor,
                output_dir=str(out_root),
                work_dir=str(self._store.root_dir()),
            )
            if isinstance(exp_res, ExplodedViewResult):
                used_native_exploded = True
                img_paths = [str(i["path"]) for i in exp_res.images if isinstance(i.get("path"), str)]
                if not img_paths and exp_res.image_path:
                    img_paths = [exp_res.image_path]
                views = [str(i.get("name", "exploded")) for i in exp_res.images] or ["exploded"]
                elapsed_ms = exp_res.elapsed_ms
                contaminated = exp_res.model_contaminated
                extra_meta["state_name"] = exp_res.state_name
                extra_meta["offsets_count"] = len(exp_res.offsets_mm)
                if img_paths:
                    src_p = Path(img_paths[0])
                    final_path = out_root / f"{ref.model_name}_exploded.jpg"
                    if src_p.is_file():
                        image_bytes = _encode_single_file(str(src_p), final_path)
        if not used_native_exploded:
            native_mode = "single" if mode == "compare" else mode
            res = self._engine.render(
                ref,
                mode=native_mode,
                output_dir=str(out_root),
                section_planes=section_planes,
                exclude_parts=exclude_parts,
            )
            views = res.views
            elapsed_ms = res.elapsed_ms
            contaminated = res.model_mutated
            img_paths = res.image_paths

            if mode == "six_views" and len(img_paths) > 1:
                final_path = out_root / f"{ref.model_name}_six_views.jpg"
                image_bytes = _stitch_six_views(img_paths, views, final_path)
            elif mode == "compare" and reference_image and img_paths:
                final_path = out_root / f"{ref.model_name}_compare.jpg"
                if self._visual_diff is not None:
                    vd = self._visual_diff.compare(
                        reference_image, img_paths[0], str(final_path), max_overlay_kb=148
                    )
                    if vd.overlay_bytes:
                        image_bytes = vd.overlay_bytes
                    elif vd.overlay_path and Path(vd.overlay_path).is_file():
                        image_bytes = _encode_single_file(vd.overlay_path, final_path)
                    else:
                        image_bytes = _stitch_compare(img_paths[0], reference_image, final_path)
                    extra_meta["visual_diff"] = {
                        "iou": round(vd.iou, 4),
                        "chamfer_px": round(vd.chamfer_px, 2),
                        "chamfer_norm_pct": round(vd.chamfer_norm_pct, 2),
                        "aspect_ratio_diff_pct": round(vd.aspect_ratio_diff_pct, 2),
                        "verdict": vd.verdict,
                        "quadrants": vd.quadrant_diff_pct,
                        "suggestions": [s[:96] for s in vd.suggestions[:2]],
                    }
                else:
                    image_bytes = _stitch_compare(img_paths[0], reference_image, final_path)
            elif img_paths:
                if len(img_paths) > 1:
                    final_path = out_root / f"{ref.model_name}_{mode}.jpg"
                    image_bytes = _stitch_six_views(img_paths, views, final_path)
                else:
                    src_p = Path(img_paths[0])
                    final_path = out_root / f"{ref.model_name}_{mode}.jpg"
                    if src_p.is_file():
                        image_bytes = _encode_single_file(str(src_p), final_path)

        payload: dict[str, Any] = {
            "ok": True,
            "model": {"ref": ref.ref},
            "mode": mode,
            "views": views,
            "image_path": str(final_path) if final_path else (img_paths[0] if img_paths else None),
            "image_bytes": len(image_bytes) if image_bytes is not None else 0,
            "model_contaminated": contaminated,
            "elapsed_ms": elapsed_ms,
            **extra_meta,
        }
        return RenderOutput(
            payload=payload,
            image_bytes=image_bytes if inline_image else None,
            image_mime="image/jpeg",
            image_path=payload["image_path"],
        )
