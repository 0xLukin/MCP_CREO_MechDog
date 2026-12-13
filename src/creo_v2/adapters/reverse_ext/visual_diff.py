"""Pure-CPU quantitative visual diff & self-inspection engine (OpenCV + NumPy, zero CUDA).

Lazy-loads cv2 and numpy inside compute_visual_diff so importing reverse_ext stays lightweight.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from creo_v2.domain.errors import CreoV2Error, ErrorCode

VisualVerdict = Literal["MATCH", "MINOR_DRIFT", "MAJOR_DRIFT"]


class VisualDiffResult(BaseModel):
    """Quantitative silhouette/edge comparison metrics between a reference photo and CAD render."""

    model_config = ConfigDict(extra="forbid")

    iou: float
    chamfer_px: float
    chamfer_norm_pct: float
    aspect_ratio_ref: float
    aspect_ratio_rendered: float
    aspect_ratio_diff_pct: float
    registration_shift_px: tuple[float, float]
    registration_scale: float
    quadrant_diff_pct: dict[str, float] = Field(default_factory=dict)
    overlay_path: str | None = None
    overlay_size_bytes: int = 0
    verdict: VisualVerdict
    suggestions: list[str] = Field(default_factory=list)


def _segment_foreground(img_bgr: Any, cv2: Any, np: Any) -> Any:
    """Segment foreground object silhouette robustly against uniform or softly shaded backgrounds."""
    h, w = img_bgr.shape[:2]
    border = max(2, min(h, w) // 25)
    corners = np.concatenate(
        [
            img_bgr[:border, :border].reshape(-1, 3),
            img_bgr[:border, w - border :].reshape(-1, 3),
            img_bgr[h - border :, :border].reshape(-1, 3),
            img_bgr[h - border :, w - border :].reshape(-1, 3),
        ],
        axis=0,
    )
    bg_color = np.median(corners, axis=0).astype(np.float32)
    diff = np.linalg.norm(img_bgr.astype(np.float32) - bg_color[None, None, :], axis=2)
    diff_u8 = np.clip(diff, 0.0, 255.0).astype(np.uint8)

    otsu_thr, _ = cv2.threshold(diff_u8, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    eff_thr = max(14.0, min(float(otsu_thr), 55.0))
    mask = (diff_u8 >= eff_thr).astype(np.uint8) * 255

    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)

    # Fallback: if mask is empty or fills whole image, use adaptive gray threshold
    ratio = float(np.count_nonzero(mask)) / float(max(1, h * w))
    if ratio < 0.005 or ratio > 0.98:
        gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
        bg_luma = float(np.median(gray[:border, :border]))
        mode = cv2.THRESH_BINARY_INV if bg_luma > 127.0 else cv2.THRESH_BINARY
        _, mask = cv2.threshold(gray, 0, 255, mode + cv2.THRESH_OTSU)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
    return mask


def _mask_bbox(mask: Any, np: Any) -> tuple[int, int, int, int]:
    ys, xs = np.nonzero(mask)
    if len(xs) == 0:
        h, w = mask.shape[:2]
        return (0, 0, w, h)
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    return (x0, y0, max(1, x1 - x0), max(1, y1 - y0))


def _align_rendered_mask(ref_mask: Any, ren_mask: Any, cv2: Any, np: Any) -> tuple[Any, tuple[float, float], float]:
    """Align rendered silhouette onto reference silhouette via bbox centering + multi-scale IoU search."""
    h, w = ref_mask.shape[:2]
    rx, ry, rw, rh = _mask_bbox(ref_mask, np)
    mx, my, mw, mh = _mask_bbox(ren_mask, np)
    ref_cx, ref_cy = rx + 0.5 * rw, ry + 0.5 * rh
    ren_cx, ren_cy = mx + 0.5 * mw, my + 0.5 * mh

    base_scale = min(rw / max(1.0, float(mw)), rh / max(1.0, float(mh)))
    base_scale = max(0.25, min(4.0, base_scale))

    best_iou = -1.0
    best_mask = ren_mask
    best_shift = (0.0, 0.0)
    best_scale = 1.0

    ref_bool = ref_mask > 0
    # Include unscaled (1.0) plus multi-scale neighborhood around bbox scale
    scale_candidates = sorted({1.0, round(base_scale * 0.94, 3), round(base_scale, 3), round(base_scale * 1.06, 3)})
    for sc in scale_candidates:
        for dx_off in (-4, 0, 4):
            for dy_off in (-4, 0, 4):
                tx = ref_cx - sc * ren_cx + dx_off
                ty = ref_cy - sc * ren_cy + dy_off
                mat = np.array([[sc, 0.0, tx], [0.0, sc, ty]], dtype=np.float32)
                warped = cv2.warpAffine(ren_mask, mat, (w, h), flags=cv2.INTER_NEAREST, borderValue=0)
                w_bool = warped > 0
                union = int(np.count_nonzero(ref_bool | w_bool))
                iou = float(np.count_nonzero(ref_bool & w_bool)) / float(union) if union > 0 else 0.0
                if iou > best_iou:
                    best_iou = iou
                    best_mask = warped
                    best_shift = (round(tx, 2), round(ty, 2))
                    best_scale = round(sc, 4)

    return best_mask, best_shift, best_scale


def compute_visual_diff(
    ref_img_path: str | Path,
    rendered_img_path: str | Path,
    out_overlay_path: str | Path | None = None,
    *,
    max_overlay_kb: int = 150,
) -> VisualDiffResult:
    """Compute foreground IoU, symmetric Chamfer edge error, quadrant drift, and red/green diff overlay."""
    import cv2
    import numpy as np

    p_ref = Path(ref_img_path)
    p_ren = Path(rendered_img_path)
    if not p_ref.is_file():
        raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"Reference image not found: {p_ref}", stage="visual_diff")
    if not p_ren.is_file():
        raise CreoV2Error(ErrorCode.VALIDATION_ERROR, f"Rendered image not found: {p_ren}", stage="visual_diff")

    ref_bgr = cv2.imdecode(np.fromfile(str(p_ref), dtype=np.uint8), cv2.IMREAD_COLOR)
    ren_bgr = cv2.imdecode(np.fromfile(str(p_ren), dtype=np.uint8), cv2.IMREAD_COLOR)
    if ref_bgr is None or ren_bgr is None:
        raise CreoV2Error(ErrorCode.VALIDATION_ERROR, "Failed to decode reference or rendered image.", stage="visual_diff")

    # Normalize working resolution (max side 640px for fast <50ms CPU diff)
    h0, w0 = ref_bgr.shape[:2]
    scale_work = min(1.0, 640.0 / float(max(h0, w0)))
    tw, th = max(32, int(round(w0 * scale_work))), max(32, int(round(h0 * scale_work)))
    ref_work = cv2.resize(ref_bgr, (tw, th), interpolation=cv2.INTER_AREA)
    ren_work = cv2.resize(ren_bgr, (tw, th), interpolation=cv2.INTER_AREA)

    ref_mask = _segment_foreground(ref_work, cv2, np)
    ren_mask_raw = _segment_foreground(ren_work, cv2, np)

    _, _, rw, rh = _mask_bbox(ref_mask, np)
    _, _, mw, mh = _mask_bbox(ren_mask_raw, np)
    ar_ref = rw / max(1.0, float(rh))
    ar_ren = mw / max(1.0, float(mh))
    ar_diff_pct = abs(ar_ren - ar_ref) / max(1e-6, ar_ref) * 100.0

    ren_mask, shift_px, reg_scale = _align_rendered_mask(ref_mask, ren_mask_raw, cv2, np)

    ref_b = ref_mask > 0
    ren_b = ren_mask > 0
    inter = int(np.count_nonzero(ref_b & ren_b))
    union = int(np.count_nonzero(ref_b | ren_b))
    iou = float(inter) / float(union) if union > 0 else 0.0

    # Symmetric Chamfer distance on silhouette Canny contours
    edge_ref = cv2.Canny(ref_mask, 50, 150)
    edge_ren = cv2.Canny(ren_mask, 50, 150)
    if np.count_nonzero(edge_ref) > 0 and np.count_nonzero(edge_ren) > 0:
        dt_ref = cv2.distanceTransform((edge_ref == 0).astype(np.uint8), cv2.DIST_L2, 3)
        dt_ren = cv2.distanceTransform((edge_ren == 0).astype(np.uint8), cv2.DIST_L2, 3)
        d_ref_to_ren = float(dt_ren[edge_ref > 0].mean())
        d_ren_to_ref = float(dt_ref[edge_ren > 0].mean())
        chamfer_px = 0.5 * (d_ref_to_ren + d_ren_to_ref)
    else:
        chamfer_px = float((tw * tw + th * th) ** 0.5)
    diag = max(1.0, float((tw * tw + th * th) ** 0.5))
    chamfer_norm_pct = (chamfer_px / diag) * 100.0

    # Four-quadrant local mismatch heat breakdown relative to union bounding box
    ux, uy, uw, uh = _mask_bbox((ref_b | ren_b).astype(np.uint8) * 255, np)
    mx_q = ux + uw // 2
    my_q = uy + uh // 2
    xor_mask = ref_b ^ ren_b
    union_mask = ref_b | ren_b
    quad_slices = {
        "top_left": (slice(uy, my_q), slice(ux, mx_q)),
        "top_right": (slice(uy, my_q), slice(mx_q, ux + uw)),
        "bottom_left": (slice(my_q, uy + uh), slice(ux, mx_q)),
        "bottom_right": (slice(my_q, uy + uh), slice(mx_q, ux + uw)),
    }
    quad_diff: dict[str, float] = {}
    for qname, (ys_q, xs_q) in quad_slices.items():
        q_u = int(np.count_nonzero(union_mask[ys_q, xs_q]))
        q_x = int(np.count_nonzero(xor_mask[ys_q, xs_q]))
        quad_diff[qname] = round(100.0 * q_x / max(1, q_u), 2)

    if iou >= 0.88 and chamfer_norm_pct <= 1.5 and ar_diff_pct <= 5.0:
        verdict: VisualVerdict = "MATCH"
    elif iou >= 0.72 and chamfer_norm_pct <= 4.0:
        verdict = "MINOR_DRIFT"
    else:
        verdict = "MAJOR_DRIFT"

    suggestions: list[str] = []
    if ar_diff_pct > 5.0:
        direction_hint = "偏宽/偏扁" if ar_ren > ar_ref else "偏瘦/偏高"
        suggestions.append(f"渲染轮廓宽高比 ({ar_ren:.2f}) 较参考图 ({ar_ref:.2f}) {direction_hint} {ar_diff_pct:.1f}%，建议校准主外包络宽/高驱动尺寸。")
    worst_q = max(quad_diff.items(), key=lambda kv: kv[1])
    if worst_q[1] > 12.0:
        q_slice = quad_slices[worst_q[0]]
        missing_px = int(np.count_nonzero((ref_b & ~ren_b)[q_slice]))
        excess_px = int(np.count_nonzero((ren_b & ~ref_b)[q_slice]))
        bias = "轮廓偏小/缺失（需外扩或检查切角）" if missing_px >= excess_px else "轮廓偏大/多肉（需收窄或补斜切/倒角）"
        suggestions.append(f"差异最集中区域在 {worst_q[0]}（局部偏差 {worst_q[1]:.1f}%）：渲染件{bias}。")
    if verdict == "MATCH" and not suggestions:
        suggestions.append(f"外轮廓高度吻合 (IoU={iou:.3f}, Chamfer={chamfer_norm_pct:.2f}%)，可进入下一步结构细化。")

    overlay_str: str | None = None
    overlay_bytes = 0
    if out_overlay_path is not None:
        out_p = Path(out_overlay_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        canvas = np.full((th, tw, 3), 245, dtype=np.uint8)
        # Green = matched overlap, Red = reference missing in render, Blue/Amber = extra in render
        canvas[ref_b & ren_b] = (90, 195, 95)
        canvas[ref_b & ~ren_b] = (60, 60, 235)
        canvas[~ref_b & ren_b] = (230, 145, 50)
        canvas[edge_ref > 0] = (0, 0, 190)
        canvas[edge_ren > 0] = (0, 140, 0)
        header = f"IoU={iou:.3f}  Chamfer={chamfer_norm_pct:.2f}%  AR_diff={ar_diff_pct:.1f}%  [{verdict}]"
        cv2.putText(canvas, header, (10, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (25, 25, 25), 2, cv2.LINE_AA)
        cv2.putText(canvas, "Green=Match  Red=Missing  Blue=Excess", (10, th - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (45, 45, 45), 1, cv2.LINE_AA)

        # Compress cleanly under max_overlay_kb budget
        encoded = None
        for quality in (85, 72, 60, 45):
            ok_enc, buf = cv2.imencode(".jpg", canvas, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
            if ok_enc:
                encoded = buf
                if len(buf) <= max_overlay_kb * 1024:
                    break
        if encoded is not None:
            encoded.tofile(str(out_p))
            overlay_str = str(out_p)
            overlay_bytes = int(len(encoded))

    return VisualDiffResult(
        iou=round(iou, 4),
        chamfer_px=round(chamfer_px, 3),
        chamfer_norm_pct=round(chamfer_norm_pct, 3),
        aspect_ratio_ref=round(ar_ref, 4),
        aspect_ratio_rendered=round(ar_ren, 4),
        aspect_ratio_diff_pct=round(ar_diff_pct, 2),
        registration_shift_px=shift_px,
        registration_scale=reg_scale,
        quadrant_diff_pct=quad_diff,
        overlay_path=overlay_str,
        overlay_size_bytes=overlay_bytes,
        verdict=verdict,
        suggestions=suggestions,
    )
