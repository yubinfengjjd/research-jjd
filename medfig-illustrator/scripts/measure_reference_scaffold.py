#!/usr/bin/env python3
"""Measure rectangular scaffold geometry, connectors, text lines, and palette drift in a reference figure.

The extractor is deliberately parametric: it reports coordinates, colours, snapped guides, and
fidelity metrics as structured JSON. It never traces bitmap contours into SVG paths and never
embeds the reference raster.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy import ndimage

try:
    import yaml
except ImportError:  # pragma: no cover - exercised only on minimal installations
    yaml = None


SCHEMA_VERSION = "1.0"
MAX_NATIVE_SIDE = 1600
CONNECTOR_PROXIMITY_PX = 16.0


# ---------------------------------------------------------------------------
# Colour helpers
# ---------------------------------------------------------------------------


def rgb_to_hex(rgb) -> str:
    vals = [int(max(0, min(255, round(float(v))))) for v in rgb[:3]]
    return "#%02X%02X%02X" % tuple(vals)


def hex_to_rgb(value) -> np.ndarray | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() == "none":
        return None
    named = {
        "black": "#000000",
        "white": "#FFFFFF",
        "red": "#FF0000",
        "green": "#008000",
        "blue": "#0000FF",
        "orange": "#FFA500",
        "gray": "#808080",
        "grey": "#808080",
    }
    text = named.get(text.lower(), text)
    if re.fullmatch(r"#[0-9A-Fa-f]{3}", text):
        text = "#" + "".join(ch * 2 for ch in text[1:])
    if re.fullmatch(r"#[0-9A-Fa-f]{6}", text):
        return np.array([int(text[i : i + 2], 16) for i in (1, 3, 5)], dtype=float)
    m = re.fullmatch(
        r"rgba?\(\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)(?:\s*,\s*[^)]*)?\)",
        text,
        flags=re.I,
    )
    if m:
        return np.array([float(m.group(i)) for i in (1, 2, 3)], dtype=float)
    return None


def rgb_to_lab(rgb):
    """(..., 3) sRGB values in 0-255 -> CIE L*a*b* (D65)."""
    c = np.asarray(rgb, dtype=float) / 255.0
    c = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    matrix = np.array(
        [
            [0.4124564, 0.3575761, 0.1804375],
            [0.2126729, 0.7151522, 0.0721750],
            [0.0193339, 0.1191920, 0.9503041],
        ]
    )
    xyz = c @ matrix.T / np.array([0.95047, 1.0, 1.08883])
    f = np.where(xyz > (6 / 29) ** 3, np.cbrt(xyz), xyz / (3 * (6 / 29) ** 2) + 4 / 29)
    return np.stack(
        [116 * f[..., 1] - 16, 500 * (f[..., 0] - f[..., 1]), 200 * (f[..., 1] - f[..., 2])],
        axis=-1,
    )


def delta_e76(rgb_a, rgb_b):
    """CIE76 Delta E between two RGB colours; accepts scalars or (..., 3) arrays."""
    lab_a = rgb_to_lab(rgb_a)
    lab_b = rgb_to_lab(rgb_b)
    out = np.linalg.norm(lab_a - lab_b, axis=-1)
    return float(out) if np.ndim(out) == 0 else out


def luminance(arr):
    return arr[..., 0] * 0.2126 + arr[..., 1] * 0.7152 + arr[..., 2] * 0.0722


def rgb_distance(arr, rgb):
    diff = np.asarray(arr, dtype=float) - np.asarray(rgb, dtype=float)
    return np.sqrt(np.sum(diff * diff, axis=-1))


def dominant_rgb(pixels, fallback=(255, 255, 255), qstep=8):
    """Dominant flat-colour cluster median, robust against text and anti-aliasing outliers."""
    px = np.asarray(pixels, dtype=float).reshape(-1, 3)
    if px.size == 0:
        return np.asarray(fallback, dtype=float)
    if len(px) == 1:
        return px[0].copy()
    if len(px) > 20000:
        step = int(math.ceil(len(px) / 20000.0))
        px = px[::step]

    q = np.floor(px / qstep).astype(np.int32)
    keys = (q[:, 0] << 10) | (q[:, 1] << 5) | q[:, 2]
    order = np.bincount(keys, minlength=1 << 15)
    key = int(np.argmax(order))
    cluster = px[keys == key]
    first = np.median(cluster, axis=0)

    # Pull in the tight noise cloud around the modal bin, but leave dark glyph ink and
    # anti-aliased halos outside the colour estimate.
    diff_first = px - first
    near = np.sqrt(np.sum(diff_first * diff_first, axis=1)) <= max(18.0, qstep * 1.8)
    if near.sum() >= max(8, int(0.18 * len(px))):
        second = np.median(px[near], axis=0)
    else:
        second = first

    # In light fills with heavy black annotation, the modal cluster is already the fill. The
    # final median below is additionally guarded by discarding extreme dark outliers only when
    # they are a minority and the dominant colour itself is not dark.
    if float(np.mean(second)) > 95.0:
        lum = luminance(px)
        cutoff = max(35.0, float(np.mean(second)) - 70.0)
        non_dark = lum >= cutoff
        if non_dark.sum() >= max(8, int(0.45 * len(px))):
            diff_second = px[non_dark] - second
            near2 = np.sqrt(np.sum(diff_second * diff_second, axis=1)) <= max(24.0, qstep * 2.4)
            if near2.sum() >= 8:
                second = np.median(px[non_dark][near2], axis=0)
    return second


def estimate_background(arr):
    h, w = arr.shape[:2]
    strip = int(max(1, min(4, h // 4, w // 4)))
    parts = [
        arr[:strip, :, :].reshape(-1, 3),
        arr[-strip:, :, :].reshape(-1, 3),
        arr[:, :strip, :].reshape(-1, 3),
        arr[:, -strip:, :].reshape(-1, 3),
    ]
    border = np.concatenate(parts, axis=0)
    return np.median(border, axis=0)


# ---------------------------------------------------------------------------
# Geometry primitives
# ---------------------------------------------------------------------------


def bbox_from_slices(sli):
    ysl, xsl = sli
    return {
        "x0": float(xsl.start),
        "y0": float(ysl.start),
        "x1": float(xsl.stop),
        "y1": float(ysl.stop),
    }


def bbox_wh(box):
    return box["x1"] - box["x0"], box["y1"] - box["y0"]


def bbox_area(box):
    w, h = bbox_wh(box)
    return max(0.0, w) * max(0.0, h)


def bbox_iou(a, b):
    x0 = max(a["x0"], b["x0"])
    y0 = max(a["y0"], b["y0"])
    x1 = min(a["x1"], b["x1"])
    y1 = min(a["y1"], b["y1"])
    inter = max(0.0, x1 - x0) * max(0.0, y1 - y0)
    if inter <= 0:
        return 0.0
    return inter / max(1e-9, bbox_area(a) + bbox_area(b) - inter)


def bbox_intersection_over_min(a, b):
    x0 = max(a["x0"], b["x0"])
    y0 = max(a["y0"], b["y0"])
    x1 = min(a["x1"], b["x1"])
    y1 = min(a["y1"], b["y1"])
    inter = max(0.0, x1 - x0) * max(0.0, y1 - y0)
    return inter / max(1e-9, min(bbox_area(a), bbox_area(b)))


def bbox_contains(outer, inner, margin=0.75):
    return (
        inner["x0"] >= outer["x0"] + margin
        and inner["y0"] >= outer["y0"] + margin
        and inner["x1"] <= outer["x1"] - margin
        and inner["y1"] <= outer["y1"] - margin
        and bbox_area(outer) > bbox_area(inner) * 1.02
    )


def expand_bbox(box, left, top, right, bottom, width, height):
    return {
        "x0": max(0.0, box["x0"] - left),
        "y0": max(0.0, box["y0"] - top),
        "x1": min(float(width), box["x1"] + right),
        "y1": min(float(height), box["y1"] + bottom),
    }


def point_rect_distance(x, y, box):
    dx = max(box["x0"] - x, 0.0, x - box["x1"])
    dy = max(box["y0"] - y, 0.0, y - box["y1"])
    outside = math.hypot(dx, dy)
    if outside > 0.0:
        return outside
    # A connector endpoint inside a large parent container is not evidence that it connects
    # to that container. Measure adjacency to the visible rectangle boundary instead.
    return min(
        abs(x - box["x0"]),
        abs(x - box["x1"]),
        abs(y - box["y0"]),
        abs(y - box["y1"]),
    )


# ---------------------------------------------------------------------------
# Box measurement helpers
# ---------------------------------------------------------------------------


def stroke_edge_candidate_near(arr, fill_rgb, dist_bg, lum, box, margin=12):
    """Edge-stroke mask evaluated only in the thin halo where side scanning reads it."""
    h, w = arr.shape[:2]
    x0 = max(0, int(math.floor(box["x0"])) - margin)
    y0 = max(0, int(math.floor(box["y0"])) - margin)
    x1 = min(w, int(math.ceil(box["x1"])) + margin)
    y1 = min(h, int(math.ceil(box["y1"])) + margin)
    out = np.zeros((h, w), dtype=bool)
    if x1 <= x0 or y1 <= y0:
        return out
    crop = arr[y0:y1, x0:x1, :]
    dist_fill = rgb_distance(crop, fill_rgb)
    fill_lum = float(np.dot(np.asarray(fill_rgb, dtype=float), np.array([0.2126, 0.7152, 0.0722])))
    stroke_lum_max = max(18.0, fill_lum - 12.0)
    out[y0:y1, x0:x1] = (
        (dist_bg[y0:y1, x0:x1] > 15.0)
        & (dist_fill > 15.0)
        & (lum[y0:y1, x0:x1] <= stroke_lum_max)
    )
    return out


def measure_side_strokes(mask, inner, max_width=10):
    """Estimate contiguous stroke widths immediately outside an inner rectangle."""
    h, w = mask.shape
    x0, y0, x1, y1 = [int(round(inner[k])) for k in ("x0", "y0", "x1", "y1")]
    bw = max(1, x1 - x0)
    bh = max(1, y1 - y0)

    widths = {"left": 0, "right": 0, "top": 0, "bottom": 0}
    ys = slice(max(0, y0 + int(round(bh * 0.22))), min(h, y1 - int(round(bh * 0.22))))
    xs = slice(max(0, x0 + int(round(bw * 0.22))), min(w, x1 - int(round(bw * 0.22))))
    if ys.stop <= ys.start:
        ys = slice(max(0, y0), min(h, y1))
    if xs.stop <= xs.start:
        xs = slice(max(0, x0), min(w, x1))

    for side in ("left", "right"):
        for off in range(1, max_width + 1):
            xx = x0 - off if side == "left" else x1 - 1 + off
            if xx < 0 or xx >= w:
                break
            frac = float(np.mean(mask[ys, xx])) if ys.stop > ys.start else 0.0
            if frac >= 0.32:
                widths[side] = off
            else:
                break
    for side in ("top", "bottom"):
        for off in range(1, max_width + 1):
            yy = y0 - off if side == "top" else y1 - 1 + off
            if yy < 0 or yy >= h:
                break
            frac = float(np.mean(mask[yy, xs])) if xs.stop > xs.start else 0.0
            if frac >= 0.32:
                widths[side] = off
            else:
                break
    return widths


def collect_border_pixels(arr, inner, widths):
    h, w = arr.shape[:2]
    x0, y0, x1, y1 = [int(round(inner[k])) for k in ("x0", "y0", "x1", "y1")]
    pieces = []
    if widths.get("left", 0) > 0:
        xx0 = max(0, x0 - widths["left"])
        pieces.append(arr[y0:y1, xx0:x0, :].reshape(-1, 3))
    if widths.get("right", 0) > 0:
        xx1 = min(w, x1 + widths["right"])
        pieces.append(arr[y0:y1, x1:xx1, :].reshape(-1, 3))
    if widths.get("top", 0) > 0:
        yy0 = max(0, y0 - widths["top"])
        pieces.append(arr[yy0:y0, x0:x1, :].reshape(-1, 3))
    if widths.get("bottom", 0) > 0:
        yy1 = min(h, y1 + widths["bottom"])
        pieces.append(arr[y1:yy1, x0:x1, :].reshape(-1, 3))
    pieces = [p for p in pieces if len(p)]
    if not pieces:
        return None
    return np.concatenate(pieces, axis=0)


def estimate_corner_radius(shape_mask, box):
    """Estimate rounded-corner radius from the deficit versus a sharp bounding rectangle."""
    x0, y0, x1, y1 = [int(round(box[k])) for k in ("x0", "y0", "x1", "y1")]
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(shape_mask.shape[1], x1), min(shape_mask.shape[0], y1)
    if x1 - x0 < 8 or y1 - y0 < 8:
        return 0.0
    crop = shape_mask[y0:y1, x0:x1]
    missing = float(crop.size - np.count_nonzero(crop))
    if missing <= max(3.0, 0.0005 * crop.size):
        return 0.0
    radius = math.sqrt(missing / max(1e-9, 4.0 - math.pi))
    radius = min(radius, 0.5 * min(crop.shape))
    return round(max(0.0, radius - 0.4), 1)


def measure_fill_rgb(arr, box, border_width, fallback, exclusions=None):
    h, w = arr.shape[:2]
    inset = max(3, int(round(border_width)) + 2)
    x0 = int(math.floor(box["x0"] + inset))
    y0 = int(math.floor(box["y0"] + inset))
    x1 = int(math.ceil(box["x1"] - inset))
    y1 = int(math.ceil(box["y1"] - inset))
    if x1 - x0 < 4 or y1 - y0 < 4:
        inset = max(1, int(round(border_width)))
        x0 = int(math.floor(box["x0"] + inset))
        y0 = int(math.floor(box["y0"] + inset))
        x1 = int(math.ceil(box["x1"] - inset))
        y1 = int(math.ceil(box["y1"] - inset))
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(w, x1), min(h, y1)
    if x1 <= x0 or y1 <= y0:
        return np.asarray(fallback, dtype=float)
    crop = arr[y0:y1, x0:x1, :]
    if exclusions:
        keep = np.ones(crop.shape[:2], dtype=bool)
        for excluded in exclusions:
            ex0 = int(math.floor(excluded["x0"])) - x0
            ey0 = int(math.floor(excluded["y0"])) - y0
            ex1 = int(math.ceil(excluded["x1"])) - x0
            ey1 = int(math.ceil(excluded["y1"])) - y0
            ex0, ey0 = max(0, ex0), max(0, ey0)
            ex1, ey1 = min(crop.shape[1], ex1), min(crop.shape[0], ey1)
            if ex1 > ex0 and ey1 > ey0:
                keep[ey0:ey1, ex0:ex1] = False
        pixels = crop[keep]
        if len(pixels) < 12:
            pixels = crop.reshape(-1, 3)
    else:
        pixels = crop.reshape(-1, 3)
    return dominant_rgb(pixels, fallback=fallback, qstep=8)


def is_near_neutral_light(rgb, bg_rgb):
    spread = float(np.max(rgb) - np.min(rgb))
    lum = float(np.mean(rgb))
    near_bg = float(np.linalg.norm(rgb - bg_rgb)) <= 34.0
    return spread <= 10.0 and lum >= 218.0 and near_bg


# ---------------------------------------------------------------------------
# Filled-panel and enclosed-frame detection
# ---------------------------------------------------------------------------


def coarse_rectangular_component_exists(mask, factor=4, min_dim=18, min_area=400):
    """Cheap coarse-grid veto before expensive full-resolution component labelling."""
    h, w = mask.shape
    hh = (h // factor) * factor
    ww = (w // factor) * factor
    if hh <= 0 or ww <= 0:
        return False
    small = mask[:hh, :ww].reshape(hh // factor, factor, ww // factor, factor).any(axis=(1, 3))
    labels, _ = ndimage.label(small, structure=np.ones((3, 3), dtype=bool))
    min_side = max(3, int(math.ceil(min_dim / float(factor))))
    min_cells = max(3, int(math.ceil((min_area / float(factor * factor)) * 0.20)))
    # This explicit pass remains inexpensive because the grid is 16 times smaller than the raster.
    for lab_id, sli in enumerate(ndimage.find_objects(labels), start=1):
        if sli is None:
            continue
        bw = sli[1].stop - sli[1].start
        bh = sli[0].stop - sli[0].start
        if bw < min_side or bh < min_side:
            continue
        comp = labels[sli] == lab_id
        # Containers can be mostly occluded by nested child cards. Filling enclosed holes in
        # this small crop preserves them while sparse text/anti-alias noise still fails the
        # rectangularity veto.
        comp = fill_holes_fast(comp)
        count = int(np.count_nonzero(comp))
        rectangularity = count / max(1.0, bw * bh)
        if count >= min_cells and rectangularity >= 0.65:
            return True
    return False


def fill_holes_fast(mask):
    """Fill enclosed holes in a crop using connectivity labelling rather than propagation.

    scipy.ndimage.binary_fill_holes is correct but expensive on large rectangular panel crops.
    A single inverse-label pass is deterministic and much faster for the flat shapes measured
    here.
    """
    mask = np.asarray(mask, dtype=bool)
    if mask.size == 0 or not np.any(mask) or np.all(mask):
        return mask.copy()
    inverse = ~mask
    labels, _ = ndimage.label(inverse, structure=np.ones((3, 3), dtype=bool))
    border_ids = np.unique(
        np.concatenate(
            [
                labels[0, :].reshape(-1),
                labels[-1, :].reshape(-1),
                labels[:, 0].reshape(-1),
                labels[:, -1].reshape(-1),
            ]
        )
    )
    outside = np.zeros(int(labels.max()) + 1, dtype=bool)
    outside[border_ids.astype(np.int64)] = True
    holes = inverse & ~outside[labels]
    return mask | holes


def quant_key_center(key, qstep):
    qx = (int(key) >> 10) & 31
    qy = (int(key) >> 5) & 31
    qz = int(key) & 31
    half = (qstep - 1) / 2.0
    return np.array([qx * qstep + half, qy * qstep + half, qz * qstep + half], dtype=float)


def colour_bin_clusters(significant, counts, qstep, bg_rgb, max_clusters=72):
    """Greedily merge adjacent occupied quantisation bins belonging to one noisy flat fill.

    Merge distance is deliberately below the separation of ordinary schematic palette tints;
    bins close to the canvas background are never absorbed, which keeps light-grey slots
    distinct from a white canvas.
    """
    entries = []
    for key in significant:
        center = quant_key_center(key, qstep)
        entries.append(
            {
                "key": int(key),
                "center": center,
                "count": int(counts[int(key)]),
                "bg_like": bool(np.linalg.norm(center - bg_rgb) <= 8.0),
            }
        )
    clusters = []
    assigned = set()
    merge_dist = qstep * 1.12
    for seed in entries:
        if seed["key"] in assigned or seed["bg_like"]:
            continue
        group = [seed]
        assigned.add(seed["key"])
        for other in entries:
            if other["key"] in assigned or other["bg_like"]:
                continue
            if np.linalg.norm(other["center"] - seed["center"]) <= merge_dist:
                group.append(other)
                assigned.add(other["key"])
        clusters.append(
            {
                "keys": [item["key"] for item in group],
                "count": sum(item["count"] for item in group),
                "approx": seed["center"],
            }
        )
        if len(clusters) >= max_clusters:
            break
    return clusters


def detect_filled_panels(arr, bg_rgb, min_area):
    h, w = arr.shape[:2]
    lum = luminance(arr)
    dist_bg = rgb_distance(arr, bg_rgb)
    qstep = 12
    q = (arr.astype(np.int32) // qstep).astype(np.int32)
    keys = (q[..., 0] << 10) | (q[..., 1] << 5) | q[..., 2]
    counts = np.bincount(keys.reshape(-1), minlength=1 << 15)
    significant = np.flatnonzero(counts >= max(48, int(min_area * 0.28)))
    significant = sorted(significant.tolist(), key=lambda k: (-int(counts[k]), int(k)))
    clusters = colour_bin_clusters(significant, counts, qstep, bg_rgb)

    candidates = []
    structure = np.ones((3, 3), dtype=bool)
    min_dim = max(14, int(round(18)))
    for cluster in clusters:
        approx = cluster["approx"]
        lookup = np.zeros(1 << 15, dtype=bool)
        lookup[np.asarray(cluster["keys"], dtype=np.int32)] = True
        mask = lookup[keys]
        if not coarse_rectangular_component_exists(mask, factor=4, min_dim=min_dim, min_area=min_area):
            continue
        labels, nlab = ndimage.label(mask, structure=structure)
        if nlab == 0:
            continue
        objects = ndimage.find_objects(labels)
        for lab_id, sli in enumerate(objects, start=1):
            if sli is None:
                continue
            comp = labels[sli] == lab_id
            raw_area = int(np.count_nonzero(comp))
            if raw_area < max(40, int(min_area * 0.32)):
                continue
            ibox = bbox_from_slices(sli)
            bw, bh = bbox_wh(ibox)
            if bw < min_dim or bh < min_dim:
                continue
            filled = fill_holes_fast(comp)
            fill_area = int(np.count_nonzero(filled))
            rectangularity = fill_area / max(1.0, bw * bh)
            if rectangularity < 0.72:
                continue
            # Reject thin hollow border rings (possibly bridged to same-colour outgoing arrows):
            # those belong to detect_frames(), never detect_filled_panels(). A genuine filled
            # panel (even a parent mostly covered by child cards) retains substantial thick core
            # pixels under a 5x5 erosion, whereas a 1-4 px outline + arrow vanishes.
            if raw_area / max(1.0, fill_area) < 0.22:
                eroded_core = ndimage.binary_erosion(comp, structure=np.ones((5, 5), dtype=bool))
                if int(np.count_nonzero(eroded_core)) < max(16, int(0.05 * fill_area)):
                    continue

            # Estimate the actual flat colour from the original quantised membership, not from
            # filled holes (which may contain children, text, or borders).
            pix = arr[sli][comp]
            initial_fill = dominant_rgb(pix, fallback=approx, qstep=8)
            if np.linalg.norm(initial_fill - bg_rgb) <= 12.0 and delta_e76(initial_fill, bg_rgb) <= 5.0:
                continue

            edge_mask = stroke_edge_candidate_near(arr, initial_fill, dist_bg, lum, ibox, margin=12)
            widths = measure_side_strokes(edge_mask, ibox, max_width=10)
            positive = [v for v in widths.values() if v > 0]
            border_width = float(np.median(positive)) if len(positive) >= 2 else 0.0
            if border_width > 0:
                outer = expand_bbox(ibox, border_width, border_width, border_width, border_width, w, h)
            else:
                outer = dict(ibox)

            global_shape = np.zeros(arr.shape[:2], dtype=bool)
            global_shape[sli] = filled
            radius = estimate_corner_radius(global_shape, ibox)
            # The colour component is the interior of a bordered rounded rectangle. Adding the
            # measured stroke width recovers the visible outer corner radius; borderless panels
            # are unaffected.
            if radius > 0.0 and border_width > 0.0:
                radius = round(radius + border_width, 1)
            border_pixels = collect_border_pixels(arr, ibox, widths) if border_width > 0 else None
            border_rgb = dominant_rgb(border_pixels, fallback=(0, 0, 0), qstep=8) if border_pixels is not None else None

            candidates.append(
                {
                    "kind": "filled_panel",
                    "x0": outer["x0"],
                    "y0": outer["y0"],
                    "x1": outer["x1"],
                    "y1": outer["y1"],
                    "inner_x0": ibox["x0"],
                    "inner_y0": ibox["y0"],
                    "inner_x1": ibox["x1"],
                    "inner_y1": ibox["y1"],
                    "fill_seed": initial_fill,
                    "border_width_px": border_width,
                    "border_rgb": border_rgb,
                    "corner_radius_px": radius,
                    "rectangularity": float(rectangularity),
                    "area_px": int(round(fill_area + border_width * 2 * (bw + bh))),
                    "source": "filled",
                }
            )
    return dedupe_candidates(candidates)


def dark_stroke_mask(arr, bg_rgb):
    lum = luminance(arr)
    bg_lum = float(np.mean(bg_rgb))
    threshold = max(70.0, min(218.0, bg_lum - 38.0))
    return lum <= threshold


def perimeter_profiles(stroke_mask, outer, thickness):
    h, w = stroke_mask.shape
    x0, y0, x1, y1 = [int(round(outer[k])) for k in ("x0", "y0", "x1", "y1")]
    bw = max(1, x1 - x0)
    bh = max(1, y1 - y0)
    t = max(1, int(math.ceil(thickness)) + 1)
    profiles = {}

    def xcentral():
        lo = x0 + int(round(bw * 0.12))
        hi = x1 - int(round(bw * 0.12))
        return slice(max(0, lo), min(w, max(lo + 1, hi)))

    def ycentral():
        lo = y0 + int(round(bh * 0.12))
        hi = y1 - int(round(bh * 0.12))
        return slice(max(0, lo), min(h, max(lo + 1, hi)))

    xs = xcentral()
    ys = ycentral()
    top = stroke_mask[max(0, y0) : min(h, y0 + t), xs]
    bottom = stroke_mask[max(0, y1 - t) : min(h, y1), xs]
    left = stroke_mask[ys, max(0, x0) : min(w, x0 + t)]
    right = stroke_mask[ys, max(0, x1 - t) : min(w, x1)]
    profiles["top"] = np.any(top, axis=0) if top.size else np.zeros(0, dtype=bool)
    profiles["bottom"] = np.any(bottom, axis=0) if bottom.size else np.zeros(0, dtype=bool)
    profiles["left"] = np.any(left, axis=1) if left.size else np.zeros(0, dtype=bool)
    profiles["right"] = np.any(right, axis=1) if right.size else np.zeros(0, dtype=bool)
    return profiles


def run_lengths(binary):
    if len(binary) == 0:
        return [], []
    vals = []
    runs = []
    start = 0
    cur = bool(binary[0])
    for i in range(1, len(binary)):
        if bool(binary[i]) != cur:
            vals.append(cur)
            runs.append(i - start)
            start = i
            cur = bool(binary[i])
    vals.append(cur)
    runs.append(len(binary) - start)
    true_runs = [n for v, n in zip(vals, runs) if v]
    false_runs = [n for v, n in zip(vals, runs) if not v]
    return true_runs, false_runs


def detect_frames(arr, bg_rgb, min_area):
    h, w = arr.shape[:2]
    stroke = dark_stroke_mask(arr, bg_rgb)
    if not np.any(stroke):
        return []

    # Directional closing bridges dashed-border gaps along horizontal and vertical rectangle
    # sides without requiring a contour tracer or a large isotropic dilation.
    bridge = int(max(5, min(11, round(min(w, h) / 180.0) + 5)))
    closed_h = ndimage.binary_closing(stroke, structure=np.ones((1, bridge), dtype=bool), iterations=1)
    closed_v = ndimage.binary_closing(stroke, structure=np.ones((bridge, 1), dtype=bool), iterations=1)
    closed = stroke | closed_h | closed_v
    filled = fill_holes_fast(closed)
    holes = filled & ~closed
    labels, nlab = ndimage.label(holes, structure=np.ones((3, 3), dtype=bool))
    if nlab == 0:
        return []

    out = []
    for lab_id, sli in enumerate(ndimage.find_objects(labels), start=1):
        if sli is None:
            continue
        comp = labels[sli] == lab_id
        area = int(np.count_nonzero(comp))
        inner = bbox_from_slices(sli)
        iw, ih = bbox_wh(inner)
        if area < max(32, int(min_area * 0.28)) or iw < 12 or ih < 12:
            continue
        rectangularity = area / max(1.0, iw * ih)
        if rectangularity < 0.68:
            continue

        widths = measure_side_strokes(stroke, inner, max_width=10)
        positive = [v for v in widths.values() if v > 0]
        if len(positive) < 2:
            continue
        border_width = float(np.median(positive))
        outer = expand_bbox(inner, border_width, border_width, border_width, border_width, w, h)
        ow, oh = bbox_wh(outer)
        if ow < 20 or oh < 20 or ow * oh < min_area * 0.55:
            continue

        profiles = perimeter_profiles(stroke, outer, border_width)
        coverages = {k: float(np.mean(v)) if len(v) else 0.0 for k, v in profiles.items()}
        if not coverages or sum(1 for v in coverages.values() if v >= 0.22) < 3:
            continue
        mean_cov = float(np.mean(list(coverages.values())))
        dash_votes = 0
        periodic_votes = 0
        for prof in profiles.values():
            cov = float(np.mean(prof)) if len(prof) else 0.0
            tr, fr = run_lengths(prof)
            if 0.18 <= cov <= 0.82:
                dash_votes += 1
            if len(tr) >= 2 and len(fr) >= 1 and cov < 0.90:
                periodic_votes += 1
        dashed = dash_votes >= 2 or periodic_votes >= 2 or mean_cov < 0.62

        fill_seed = dominant_rgb(arr[int(inner["y0"]) : int(inner["y1"]), int(inner["x0"]) : int(inner["x1"]), :].reshape(-1, 3), fallback=bg_rgb, qstep=8)
        border_pixels = collect_border_pixels(arr, inner, widths)
        border_rgb = dominant_rgb(border_pixels, fallback=(0, 0, 0), qstep=8) if border_pixels is not None else None

        # The hole interior is itself a filled rounded rectangle. Its radius plus the stroke is a
        # useful outer-radius approximation for hollow frames.
        global_shape = np.zeros(arr.shape[:2], dtype=bool)
        global_shape[sli] = comp
        inner_radius = estimate_corner_radius(global_shape, inner)
        radius = round(max(0.0, inner_radius + (border_width if inner_radius > 0 else 0.0)), 1)
        if dashed:
            # Dash gaps and closing bridges clip sharp corners in the reconstructed hole even
            # when the actual slot is square. Avoid reporting that reconstruction artefact as
            # a large rounded radius; solid continuous frames keep their direct estimate.
            radius = 0.0

        out.append(
            {
                "kind": "dashed_slot" if dashed else "outlined_frame",
                "x0": outer["x0"],
                "y0": outer["y0"],
                "x1": outer["x1"],
                "y1": outer["y1"],
                "inner_x0": inner["x0"],
                "inner_y0": inner["y0"],
                "inner_x1": inner["x1"],
                "inner_y1": inner["y1"],
                "fill_seed": fill_seed,
                "border_width_px": border_width,
                "border_rgb": border_rgb,
                "corner_radius_px": radius,
                "rectangularity": float(min(1.0, rectangularity)),
                "area_px": int(round(ow * oh * min(1.0, rectangularity))),
                "coverage": coverages,
                "source": "frame",
            }
        )
    return dedupe_candidates(out)


def dedupe_candidates(candidates):
    ordered = sorted(candidates, key=lambda c: (-bbox_area(c), c["y0"], c["x0"]))
    kept = []
    for cand in ordered:
        duplicate = False
        for old in kept:
            area_ratio = min(bbox_area(cand), bbox_area(old)) / max(1e-9, max(bbox_area(cand), bbox_area(old)))
            edge_delta = max(abs(cand[key] - old[key]) for key in ("x0", "y0", "x1", "y1"))
            if edge_delta <= 10.0 and (
                bbox_iou(cand, old) >= 0.68
                or (bbox_intersection_over_min(cand, old) >= 0.88 and area_ratio >= 0.72)
            ):
                duplicate = True
                break
        if not duplicate:
            kept.append(cand)
    return kept


def longest_true_run(binary):
    true_runs, _ = run_lengths(np.asarray(binary, dtype=bool))
    return max(true_runs or [0])


def perimeter_width_samples(stroke_mask, box, max_width=8):
    """Estimate stroke thickness perpendicular to each rectangle side at visible dash segments."""
    h, w = stroke_mask.shape
    x0, y0, x1, y1 = [int(round(box[k])) for k in ("x0", "y0", "x1", "y1")]
    bw = max(1, x1 - x0)
    bh = max(1, y1 - y0)
    xs = range(max(0, x0 + int(bw * 0.22)), min(w, x1 - int(bw * 0.22)))
    ys = range(max(0, y0 + int(bh * 0.22)), min(h, y1 - int(bh * 0.22)))
    samples = []

    def sample_positions(positions, present):
        present = [pos for pos in positions if pos < len(present) and present[pos]]
        if not present:
            return []
        if len(present) <= 24:
            return present
        idx = np.linspace(0, len(present) - 1, 24).round().astype(int)
        return [present[int(i)] for i in idx]

    # Horizontal sides: sample vertical runs. The small one-pixel lookback tolerates a half-open
    # outer envelope without letting interior text dominate the median.
    for side in ("top", "bottom"):
        edge_y = y0 if side == "top" else y1 - 1
        yy0 = max(0, edge_y - 1)
        yy1 = min(h, edge_y + max_width + 1)
        if yy1 <= yy0:
            continue
        band = stroke_mask[yy0:yy1, :]
        presence = np.any(band, axis=0)
        local_positions = list(xs)
        for x in sample_positions(local_positions, presence):
            samples.append(longest_true_run(band[:, x]))

    # Vertical sides: sample horizontal runs.
    for side in ("left", "right"):
        edge_x = x0 if side == "left" else x1 - 1
        xx0 = max(0, edge_x - 1)
        xx1 = min(w, edge_x + max_width + 1)
        if xx1 <= xx0:
            continue
        band = stroke_mask[:, xx0:xx1]
        presence = np.any(band, axis=1)
        local_positions = list(ys)
        for y in sample_positions(local_positions, presence):
            samples.append(longest_true_run(band[y, :]))
    samples = [int(v) for v in samples if 1 <= int(v) <= max_width + 1]
    if len(samples) < 4:
        return 0.0
    return float(np.median(samples))


def reclassify_light_panel_frames(arr, bg_rgb, boxes):
    """Recover dashed/light framed slots whose corners do not fully close during hole filling.

    Dash phase often leaves the last one or two pixels open at a rectangle corner even though
    the perimeter pattern is unambiguous. Filled colour components span those gaps, so the
    hole-based frame path never emits a candidate. This pass inspects the perimeter directly
    and only reclassifies near-white/light-neutral filled components with stroke evidence on
    at least three sides.
    """
    if not boxes:
        return boxes
    stroke = dark_stroke_mask(arr, bg_rgb)
    if not np.any(stroke):
        return boxes
    for box in boxes:
        if box.get("kind") != "filled_panel":
            continue
        fill_seed = np.asarray(box.get("fill_seed", bg_rgb), dtype=float)
        if not is_near_neutral_light(fill_seed, bg_rgb):
            continue
        profiles = perimeter_profiles(stroke, box, thickness=5)
        coverages = {k: float(np.mean(v)) if len(v) else 0.0 for k, v in profiles.items()}
        if sum(1 for v in coverages.values() if v >= 0.22) < 3:
            continue
        dash_votes = 0
        periodic_votes = 0
        for prof in profiles.values():
            cov = float(np.mean(prof)) if len(prof) else 0.0
            true_runs, false_runs = run_lengths(prof)
            if 0.18 <= cov <= 0.82:
                dash_votes += 1
            if len(true_runs) >= 2 and len(false_runs) >= 1 and cov < 0.90:
                periodic_votes += 1
        mean_cov = float(np.mean(list(coverages.values())))
        dashed = dash_votes >= 2 or periodic_votes >= 2 or mean_cov < 0.62

        measured_width = perimeter_width_samples(stroke, box, max_width=8)
        if measured_width <= 0.0:
            measured_width = float(box.get("border_width_px", 0.0))
        ring = box_ring_mask(arr.shape[:2], box, max(2.0, measured_width + 1.0))
        border_pixels = arr[ring & stroke]
        border_rgb = dominant_rgb(border_pixels, fallback=(102, 102, 102), qstep=8) if len(border_pixels) else box.get("border_rgb")
        box["kind"] = "dashed_slot" if dashed else "outlined_frame"
        box["border_width_px"] = float(measured_width)
        box["border_rgb"] = border_rgb
        if dashed:
            box["corner_radius_px"] = 0.0
    return boxes


def merge_box_candidates(filled, frames, bg_rgb):
    boxes = list(filled)
    for frame in frames:
        best_i = None
        best_score = 0.0
        for i, box in enumerate(boxes):
            iou = bbox_iou(frame, box)
            area_ratio = min(bbox_area(frame), bbox_area(box)) / max(1e-9, max(bbox_area(frame), bbox_area(box)))
            edge_delta = max(abs(frame[key] - box[key]) for key in ("x0", "y0", "x1", "y1"))
            # Intersection-over-min is useful only for two measurements of approximately the
            # same object. IoU alone is insufficient for a large nested frame: because it lies
            # wholly inside its parent, even a 30 px margin can produce a deceptively high IoU.
            containment_score = (
                bbox_intersection_over_min(frame, box) * 0.82
                if area_ratio >= 0.86 and edge_delta <= 10.0
                else 0.0
            )
            score = max(iou if edge_delta <= 10.0 else 0.0, containment_score)
            if score > best_score:
                best_i = i
                best_score = score
        if best_i is None or best_score < 0.42:
            boxes.append(frame)
            continue

        box = boxes[best_i]
        frame_fill = np.asarray(frame["fill_seed"], dtype=float)
        treat_as_frame = frame["kind"] == "dashed_slot" or is_near_neutral_light(frame_fill, bg_rgb)
        if treat_as_frame:
            # Light/white bordered placeholders are frames even when their nearly white fill was
            # also visible as a weak filled colour component.
            merged = dict(frame)
            merged["rectangularity"] = max(frame["rectangularity"], box.get("rectangularity", 0.0))
            boxes[best_i] = merged
        else:
            merged = dict(box)
            # Frame reconstruction usually sees the outermost stroke more accurately; adopt the
            # larger envelope when the two measurements disagree by a few pixels.
            if bbox_area(frame) >= bbox_area(box) * 0.96:
                for key in ("x0", "y0", "x1", "y1"):
                    merged[key] = frame[key]
            if merged.get("border_width_px", 0.0) <= 0.0:
                merged["border_width_px"] = frame.get("border_width_px", 0.0)
                merged["border_rgb"] = frame.get("border_rgb")
            if merged.get("corner_radius_px", 0.0) <= 0.0:
                merged["corner_radius_px"] = frame.get("corner_radius_px", 0.0)
            boxes[best_i] = merged
    return dedupe_candidates(boxes)


# ---------------------------------------------------------------------------
# Connector detection
# ---------------------------------------------------------------------------


def box_ring_mask(shape, box, width):
    mask = np.zeros(shape, dtype=bool)
    if width <= 0:
        return mask
    h, w = shape
    t = int(math.ceil(width)) + 1
    x0 = max(0, int(math.floor(box["x0"])) - 1)
    y0 = max(0, int(math.floor(box["y0"])) - 1)
    x1 = min(w, int(math.ceil(box["x1"])) + 1)
    y1 = min(h, int(math.ceil(box["y1"])) + 1)
    if x1 <= x0 or y1 <= y0:
        return mask
    ix0 = min(w, x0 + t)
    iy0 = min(h, y0 + t)
    ix1 = max(ix0, x1 - t)
    iy1 = max(iy0, y1 - t)
    mask[y0:iy0, x0:x1] = True
    mask[iy1:y1, x0:x1] = True
    mask[y0:y1, x0:ix0] = True
    mask[y0:y1, ix1:x1] = True
    return mask


def connector_features(mask, min_length=16.0, max_width=8.0):
    ys, xs = np.nonzero(mask)
    if len(xs) < 8:
        return None
    coords = np.column_stack([xs.astype(float), ys.astype(float)])
    center = coords.mean(axis=0)
    shifted = coords - center
    if len(coords) >= 3:
        cov = shifted.T @ shifted / len(coords)
        vals, vecs = np.linalg.eigh(cov)
        major = vecs[:, int(np.argmax(vals))]
    else:
        major = np.array([1.0, 0.0])
    if major[0] < 0:
        major = -major
    minor = np.array([-major[1], major[0]])
    p = shifted @ major
    q = shifted @ minor
    pmin, pmax = float(np.min(p)), float(np.max(p))
    length = pmax - pmin + 1.0
    if length < min_length:
        return None

    bins = np.linspace(pmin, pmax + 1e-6, 9)
    spans = []
    for i in range(8):
        sel = (p >= bins[i]) & (p < bins[i + 1] if i < 7 else p <= bins[i + 1])
        if np.count_nonzero(sel) >= 2:
            qs = q[sel]
            spans.append(float(np.percentile(qs, 92) - np.percentile(qs, 8) + 1.0))
    if not spans:
        return None
    sorted_spans = sorted(spans)
    shaft_width = float(np.median(sorted_spans[: max(1, int(math.ceil(len(sorted_spans) * 0.65)))]))
    shaft_width = max(1.0, shaft_width)
    if shaft_width > max_width:
        return None
    if length / shaft_width < 2.15:
        return None

    # Text lines can look like one long thin PCA object after letter bridging. Their ink is
    # fragmented along the major axis, whereas a solid connector is continuous apart from at
    # most one-pixel staircase gaps on diagonals.
    span_bins = max(1, int(math.ceil(pmax - pmin)) + 1)
    occupied = np.zeros(span_bins, dtype=bool)
    proj_idx = np.floor(p - pmin).astype(int)
    proj_idx = np.clip(proj_idx, 0, span_bins - 1)
    occupied[proj_idx] = True
    _, projection_gaps = run_lengths(occupied)
    projection_occupancy = float(np.mean(occupied))
    max_projection_gap = int(max(projection_gaps or [0]))

    end_len = max(5.0, length * 0.18)
    first = q[p <= pmin + end_len]
    last = q[p >= pmax - end_len]
    first_span = float(np.percentile(first, 95) - np.percentile(first, 5) + 1.0) if len(first) else shaft_width
    last_span = float(np.percentile(last, 95) - np.percentile(last, 5) + 1.0) if len(last) else shaft_width
    arrow_threshold = max(shaft_width * 1.55, shaft_width + 2.0)
    has_arrow = max(first_span, last_span) >= arrow_threshold
    if has_arrow and first_span > last_span * 1.18:
        head_at_min = True
    elif has_arrow and last_span > first_span * 1.18:
        head_at_min = False
    else:
        head_at_min = False

    def endpoint(at_min):
        pp = pmin if at_min else pmax
        sel = np.abs(p - pp) <= 1.25
        if not np.any(sel):
            sel = p <= (pmin + 2.0) if at_min else p >= (pmax - 2.0)
        xy = coords[sel].mean(axis=0)
        return [float(xy[0]), float(xy[1])]

    ep_min = endpoint(True)
    ep_max = endpoint(False)
    if has_arrow and head_at_min:
        start, end = ep_max, ep_min
    else:
        start, end = ep_min, ep_max

    angle = abs(math.degrees(math.atan2(major[1], major[0]))) % 180.0
    if angle > 90:
        angle = 180 - angle
    if angle <= 22.0:
        orientation = "horizontal"
    elif angle >= 68.0:
        orientation = "vertical"
    else:
        orientation = "diagonal"
    return {
        "start": start,
        "end": end,
        "orientation": orientation,
        "length_px": float(length),
        "stroke_width_px": float(shaft_width),
        "has_arrowhead_hint": bool(has_arrow),
        "pixels": len(coords),
        "ink_density": float(len(coords) / max(1e-9, length * shaft_width)),
        "projection_occupancy": projection_occupancy,
        "max_projection_gap": max_projection_gap,
        "bbox": {
            "x0": float(np.min(xs)),
            "y0": float(np.min(ys)),
            "x1": float(np.max(xs) + 1),
            "y1": float(np.max(ys) + 1),
        },
    }


def detect_connectors(arr, bg_rgb, boxes, coordinate_scale=1.0):
    h, w = arr.shape[:2]
    lum = luminance(arr)
    bg_lum = float(np.mean(bg_rgb))
    dark = lum <= max(72.0, min(218.0, bg_lum - 34.0))

    # Suppress broad filled areas by removing pixels close to each measured panel fill. Dark
    # connector ink drawn over a light panel remains visible.
    fill_like = np.zeros((h, w), dtype=bool)
    border_zones = np.zeros((h, w), dtype=bool)
    for box in boxes:
        x0 = max(0, int(math.floor(box["x0"])))
        y0 = max(0, int(math.floor(box["y0"])))
        x1 = min(w, int(math.ceil(box["x1"])))
        y1 = min(h, int(math.ceil(box["y1"])))
        if x1 > x0 and y1 > y0:
            dist = rgb_distance(arr[y0:y1, x0:x1, :], box["fill_rgb"])
            fill_like[y0:y1, x0:x1] |= dist <= 24.0
        border_zones |= box_ring_mask((h, w), box, box.get("border_width_px", 0.0) + 0.6)

    stroke = dark & ~fill_like & ~border_zones
    if not np.any(stroke):
        return [], np.zeros((h, w), dtype=bool)

    # Anti-aliasing and JPEG-like ringing can split one thin stroke into neighbouring pieces.
    # A probe dilation is used only for connectivity and core detection; measurements below are
    # still taken from the original stroke pixels, so width and endpoints are not inflated.
    probe = ndimage.binary_dilation(stroke, structure=np.ones((3, 3), dtype=bool), iterations=2)
    labels, nlab = ndimage.label(probe, structure=np.ones((3, 3), dtype=bool))
    if nlab == 0:
        return [], np.zeros((h, w), dtype=bool)

    min_run = max(7, int(round(11 * coordinate_scale)))
    cores = []
    cores.append(ndimage.binary_opening(probe, structure=np.ones((1, min_run), dtype=bool)))
    cores.append(ndimage.binary_opening(probe, structure=np.ones((min_run, 1), dtype=bool)))
    diag = np.eye(min_run, dtype=bool)
    cores.append(ndimage.binary_opening(probe, structure=diag))
    cores.append(ndimage.binary_opening(probe, structure=np.fliplr(diag)))
    core_mask = np.zeros((h, w), dtype=bool)
    for core in cores:
        core_mask |= core
    if not np.any(core_mask):
        return [], np.zeros((h, w), dtype=bool)

    candidate_label_ids = np.unique(labels)
    candidate_label_ids = candidate_label_ids[candidate_label_ids > 0]
    out = []
    used_mask = np.zeros((h, w), dtype=bool)
    seen_signatures = set()
    for lab_id in candidate_label_ids:
        probe_comp = labels == int(lab_id)
        core_support = int(np.count_nonzero(probe_comp & core_mask))
        comp = probe_comp & stroke
        if not np.any(comp):
            continue
        feat = connector_features(comp, min_length=16.0 * coordinate_scale, max_width=8.0 * coordinate_scale)
        if feat is None:
            continue
        # Axis-aligned and exactly diagonal openings are the primary evidence. A shallow
        # staircase line can nevertheless be missed by those fixed-orientation openings, so
        # accept it when its PCA geometry is unambiguously long and thin.
        thin_ratio = feat["length_px"] / max(1e-9, feat["stroke_width_px"])
        if core_support < max(6, min_run // 2) and not (feat["length_px"] >= 32.0 * coordinate_scale and thin_ratio >= 4.0):
            continue
        # Even a one-pixel staircased solid line is continuous along its own major axis apart
        # from single-pixel quantization gaps. Glyph sequences, by contrast, normally contain
        # multi-pixel inter-letter holes; "AI" and other short acronyms are the important case.
        if feat["max_projection_gap"] > 1:
            continue
        # A solid stroke fills nearly all of its PCA length x width idealised rectangle.
        # Short text can have continuous horizontal extent, but its glyphs occupy only about
        # half of that rectangle because counters, inter-letter gaps and x-height variation
        # remove ink. This orientation-independent density veto keeps genuine solid lines
        # (including lines with arrowheads, which exceed unity) while preserving small type
        # for the text-line detector.
        if feat["orientation"] in {"horizontal", "vertical"} and feat["ink_density"] < 0.58:
            continue
        if feat["pixels"] < max(20, int(feat["length_px"] * 0.65)):
            continue

        # Short isolated glyph stems can mimic thin lines after resizing. Connectors are
        # spatially isolated strokes, whereas those glyphs sit in a dense neighbourhood of
        # other ink from the same text line. Apply this context veto only to short candidates
        # so ordinary long arrows are never suppressed by nearby annotation.
        if feat["length_px"] < 32.0 * coordinate_scale:
            bb = feat["bbox"]
            x_margin = int(round(8 * coordinate_scale))
            y_margin = int(round(5 * coordinate_scale))
            xx0 = max(0, int(bb["x0"]) - x_margin)
            yy0 = max(0, int(bb["y0"]) - y_margin)
            xx1 = min(w, int(bb["x1"]) + x_margin)
            yy1 = min(h, int(bb["y1"]) + y_margin)
            neighbourhood = stroke[yy0:yy1, xx0:xx1]
            nearby = int(np.count_nonzero(neighbourhood)) - int(np.count_nonzero(comp[yy0:yy1, xx0:xx1]))
            if nearby > max(24, int(0.65 * feat["pixels"])):
                continue
        pix = arr[comp]
        stroke_rgb = dominant_rgb(pix, fallback=(64, 64, 64), qstep=8)
        signature = (
            round(feat["start"][0], 1),
            round(feat["start"][1], 1),
            round(feat["end"][0], 1),
            round(feat["end"][1], 1),
        )
        if signature in seen_signatures:
            continue
        seen_signatures.add(signature)

        proximity_px = CONNECTOR_PROXIMITY_PX * coordinate_scale

        def nearest_box(point):
            best = None
            best_d = proximity_px + 1e-9
            for box in boxes:
                d = point_rect_distance(point[0], point[1], box)
                if d < best_d:
                    best_d = d
                    best = box
            return best["id"] if best is not None and best_d <= proximity_px else None

        out.append(
            {
                "start": feat["start"],
                "end": feat["end"],
                "orientation": feat["orientation"],
                "length_px": feat["length_px"],
                "stroke_width_px": feat["stroke_width_px"],
                "stroke_rgb": stroke_rgb,
                "has_arrowhead_hint": feat["has_arrowhead_hint"],
                "from_box_id": nearest_box(feat["start"]),
                "to_box_id": nearest_box(feat["end"]),
                "_bbox": feat["bbox"],
            }
        )
        used_mask |= comp

    out.sort(key=lambda c: (min(c["start"][1], c["end"][1]), min(c["start"][0], c["end"][0])))
    for i, conn in enumerate(out, start=1):
        conn["id"] = f"conn_{i:02d}"
    return out, used_mask


# ---------------------------------------------------------------------------
# Text-line detection
# ---------------------------------------------------------------------------


def detect_text_regions(arr, bg_rgb, boxes, connector_mask):
    h, w = arr.shape[:2]
    lum = luminance(arr)
    bg_lum = float(np.mean(bg_rgb))
    dark = lum <= max(70.0, min(214.0, bg_lum - 42.0))

    fill_like = np.zeros((h, w), dtype=bool)
    exclusion = np.zeros((h, w), dtype=bool)
    for box in boxes:
        x0 = max(0, int(math.floor(box["x0"])))
        y0 = max(0, int(math.floor(box["y0"])))
        x1 = min(w, int(math.ceil(box["x1"])))
        y1 = min(h, int(math.ceil(box["y1"])))
        if x1 > x0 and y1 > y0:
            dist = rgb_distance(arr[y0:y1, x0:x1, :], box["fill_rgb"])
            fill_like[y0:y1, x0:x1] |= dist <= 24.0
        exclusion |= box_ring_mask((h, w), box, box.get("border_width_px", 0.0) + 1.4)

    conn_exclusion = ndimage.binary_dilation(connector_mask, structure=np.ones((3, 3), dtype=bool), iterations=1)
    ink = dark & ~fill_like & ~exclusion & ~conn_exclusion
    if not np.any(ink):
        return []

    # Horizontal closing bridges letter/word spacing; grouping geometry is only a probe. Final
    # boxes are measured from original ink pixels, so dilation does not inflate the answer.
    bridge = int(max(9, min(22, round(w / 75.0))))
    grouped = ndimage.binary_closing(ink, structure=np.ones((1, bridge), dtype=bool), iterations=1)
    grouped = ndimage.binary_closing(grouped, structure=np.ones((3, 1), dtype=bool), iterations=1)
    labels, nlab = ndimage.label(grouped, structure=np.ones((3, 3), dtype=bool))
    if nlab == 0:
        return []

    regions = []
    for lab_id, sli in enumerate(ndimage.find_objects(labels), start=1):
        if sli is None:
            continue
        group = labels[sli] == lab_id
        if int(np.count_nonzero(group)) < 8:
            continue
        dil = ndimage.binary_dilation(group, structure=np.ones((3, 3), dtype=bool), iterations=1)
        local_ink = (labels[sli] == lab_id) & ink[sli]
        if not np.any(local_ink):
            # The closing bridge itself is not ink; gather original ink overlapped by the group.
            local_ink = dil & ink[sli]
        ys, xs = np.nonzero(local_ink)
        if len(xs) < 5:
            continue
        x0 = int(np.min(xs)) + sli[1].start
        x1 = int(np.max(xs)) + 1 + sli[1].start
        y0 = int(np.min(ys)) + sli[0].start
        y1 = int(np.max(ys)) + 1 + sli[0].start
        width = x1 - x0
        height = y1 - y0
        if width < 6 or height < 6 or height > 90 or width > w * 0.92:
            continue
        if width / max(1.0, height) < 0.72:
            continue
        # Thin dash/border remnants are much shorter vertically than ordinary anti-aliased text.
        if height <= 6 and width / max(1.0, height) > 3.0:
            continue

        gx = xs + sli[1].start
        gy = ys + sli[0].start
        ink_pixels = arr[gy, gx, :]
        ink_rgb = dominant_rgb(ink_pixels, fallback=(40, 40, 40), qstep=8)

        row_ink = ink[y0:y1, x0:x1]
        row_counts = row_ink.sum(axis=1)
        if len(row_counts) and row_counts.max() > 0:
            strong = np.flatnonzero(row_counts >= max(1.0, row_counts.max() * 0.16))
            baseline = y0 + float(strong[-1]) + 1.0 if len(strong) else float(y1)
        else:
            baseline = float(y1)

        cx = x0 + width / 2.0
        cy = y0 + height / 2.0
        container = None
        for box in boxes:
            if (
                box["x0"] + 1.0 <= cx <= box["x1"] - 1.0
                and box["y0"] + 1.0 <= cy <= box["y1"] - 1.0
            ):
                if container is None or bbox_area(box) < bbox_area(container):
                    container = box
        if container is not None:
            box_cx = (container["x0"] + container["x1"]) / 2.0
            if abs(cx - box_cx) <= max(2.0, (container["x1"] - container["x0"]) * 0.05):
                alignment = "center"
            elif cx < box_cx:
                alignment = "left"
            else:
                alignment = "right"
            container_id = container["id"]
        else:
            alignment = "left"
            container_id = None

        regions.append(
            {
                "bbox": {"x": float(x0), "y": float(y0), "width": float(width), "height": float(height)},
                "baseline_y": float(baseline),
                # Baseline-to-top ascent is stabler than total ink height: descenders in words
                # such as "training" otherwise inflate the apparent font size by several points.
                "estimated_font_size_px": round(max(4.0, baseline - float(y0)) / 0.72, 1),
                "container_box_id": container_id,
                "alignment_hint": alignment,
                "ink_rgb": ink_rgb,
                "sort_key": (float(y0), float(x0)),
            }
        )

    # Merge duplicate labels that can occur when a line has disjoint closed components.
    regions.sort(key=lambda r: r["sort_key"])
    merged = []
    for reg in regions:
        b = reg["bbox"]
        duplicate = False
        for old in merged:
            ob = old["bbox"]
            same_line = abs(b["y"] - ob["y"]) <= 2.0 and abs((b["x"] + b["width"]) - (ob["x"] + ob["width"])) <= 3.0
            overlap_x = min(b["x"] + b["width"], ob["x"] + ob["width"]) - max(b["x"], ob["x"])
            overlap_y = min(b["y"] + b["height"], ob["y"] + ob["height"]) - max(b["y"], ob["y"])
            if same_line or (
                overlap_x > 0.75 * min(b["width"], ob["width"])
                and overlap_y > 0.60 * min(b["height"], ob["height"])
            ):
                duplicate = True
                break
        if not duplicate:
            merged.append(reg)

    for i, reg in enumerate(merged, start=1):
        reg["id"] = f"txt_{i:02d}"
        reg.pop("sort_key", None)
    return merged


# ---------------------------------------------------------------------------
# Grid snapping, palette mapping, overlays
# ---------------------------------------------------------------------------


def cluster_guides(values, tol):
    vals = sorted(float(v) for v in values)
    if not vals:
        return []
    clusters = []
    cur = [vals[0]]
    center = vals[0]
    for value in vals[1:]:
        if abs(value - center) <= tol:
            cur.append(value)
            center = float(np.mean(cur))
        else:
            clusters.append(cur)
            cur = [value]
            center = value
    clusters.append(cur)
    return [float(np.mean(c)) for c in clusters]


def nearest_guide(value, guides, tol):
    if not guides:
        return float(value)
    idx = int(np.argmin([abs(float(value) - g) for g in guides]))
    if abs(float(value) - guides[idx]) <= tol + 1e-9:
        return float(guides[idx])
    return float(value)


def apply_grid_snapping(boxes, width, height, grid_tol):
    x_values = []
    y_values = []
    for box in boxes:
        x_values.extend([box["x0"], box["x1"]])
        y_values.extend([box["y0"], box["y1"]])
    x_guides = cluster_guides(x_values, grid_tol)
    y_guides = cluster_guides(y_values, grid_tol)

    for box in boxes:
        sx0 = nearest_guide(box["x0"], x_guides, grid_tol)
        sx1 = nearest_guide(box["x1"], x_guides, grid_tol)
        sy0 = nearest_guide(box["y0"], y_guides, grid_tol)
        sy1 = nearest_guide(box["y1"], y_guides, grid_tol)
        box["snapped_bbox"] = {
            "x": round(sx0, 2),
            "y": round(sy0, 2),
            "width": round(max(0.0, sx1 - sx0), 2),
            "height": round(max(0.0, sy1 - sy0), 2),
        }
        box["norm_bbox"] = {
            "x": round(sx0 / max(1.0, width), 5),
            "y": round(sy0 / max(1.0, height), 5),
            "width": round(max(0.0, sx1 - sx0) / max(1.0, width), 5),
            "height": round(max(0.0, sy1 - sy0) / max(1.0, height), 5),
        }

    ordered = sorted(boxes, key=lambda b: (b["snapped_bbox"]["y"], b["snapped_bbox"]["x"]))
    bands = []
    for box in ordered:
        top = box["snapped_bbox"]["y"]
        bottom = top + box["snapped_bbox"]["height"]
        placed = False
        for band in bands:
            if top < band["bottom"] - 0.5 and bottom > band["top"] + 0.5:
                band["top"] = min(band["top"], top)
                band["bottom"] = max(band["bottom"], bottom)
                band["members"].append(box)
                placed = True
                break
        if not placed:
            bands.append({"top": top, "bottom": bottom, "members": [box]})
    bands.sort(key=lambda b: b["top"])
    band_rows = []
    for idx, band in enumerate(bands):
        for box in band["members"]:
            box["row_band"] = idx
        band_rows.append(
            {
                "index": idx,
                "y_top": round(band["top"], 2),
                "y_bottom": round(band["bottom"], 2),
                "box_ids": sorted([b["id"] for b in band["members"]]),
            }
        )
    return {
        "grid_tol_px": float(grid_tol),
        "x_guides": [round(v, 2) for v in x_guides],
        "y_guides": [round(v, 2) for v in y_guides],
        "row_bands": band_rows,
    }


def load_spec_palette(spec_path):
    if spec_path is None:
        return []
    if yaml is None:
        raise RuntimeError("PyYAML is required when --spec is used")
    raw = yaml.safe_load(Path(spec_path).read_text(encoding="utf-8")) or {}
    palette = raw.get("palette") or {}
    entries = []
    if isinstance(palette, dict):
        for group, items in palette.items():
            if not isinstance(items, dict):
                continue
            for name, hx in items.items():
                rgb = hex_to_rgb(hx)
                if rgb is not None:
                    entries.append(
                        {
                            "group": str(group),
                            "name": str(name),
                            "spec_name": f"{group}.{name}",
                            "hex": rgb_to_hex(rgb),
                            "rgb": [int(round(v)) for v in rgb],
                        }
                    )
    return entries


def map_palette(boxes, palette_entries):
    for box in boxes:
        if not palette_entries:
            continue
        best = None
        best_de = float("inf")
        for entry in palette_entries:
            de = delta_e76(box["fill_rgb"], entry["rgb"])
            if de < best_de:
                best_de = float(de)
                best = entry
        if best is not None:
            box["nearest_spec_name"] = best["spec_name"]
            box["snapped_palette_hex"] = best["hex"]
            box["palette_delta_e"] = round(best_de, 3)


def draw_dashed_rectangle(draw, box, color, width=2, dash=7, gap=5):
    x0, y0 = float(box["x"]), float(box["y"])
    x1 = x0 + float(box["width"]) - 1
    y1 = y0 + float(box["height"]) - 1

    def dashed_line(a0, a1, fixed, horizontal):
        length = a1 - a0
        pos = 0.0
        while pos <= length:
            end = min(length, pos + dash)
            if horizontal:
                draw.line([(a0 + pos, fixed), (a0 + end, fixed)], fill=color, width=width)
            else:
                draw.line([(fixed, a0 + pos), (fixed, a0 + end)], fill=color, width=width)
            pos += dash + gap

    dashed_line(x0, x1, y0, True)
    dashed_line(x0, x1, y1, True)
    dashed_line(y0, y1, x0, False)
    dashed_line(y0, y1, x1, False)


def write_overlay(image_path, overlay_out, measurements):
    im = Image.open(image_path).convert("RGB")
    draw = ImageDraw.Draw(im, "RGBA")
    w, h = im.size
    try:
        font = ImageFont.load_default()
    except Exception:  # pragma: no cover
        font = None

    # Subtle coordinate rulers along top and left.
    for x in range(0, w + 1, 50):
        tick = 8 if x % 100 == 0 else 4
        draw.line([(x, 0), (x, tick)], fill=(80, 80, 80, 150), width=1)
        if x % 100 == 0 and x > 0:
            draw.text((x + 2, 2), str(x), fill=(80, 80, 80, 170), font=font)
    for y in range(0, h + 1, 50):
        tick = 8 if y % 100 == 0 else 4
        draw.line([(0, y), (tick, y)], fill=(80, 80, 80, 150), width=1)
        if y % 100 == 0 and y > 0:
            draw.text((2, y + 2), str(y), fill=(80, 80, 80, 170), font=font)

    for box in measurements.get("boxes", []):
        b = box["raw_bbox"]
        draw_dashed_rectangle(draw, b, (0, 170, 0, 220), width=2)
        draw.rectangle([b["x"], b["y"], b["x"] + 48, b["y"] + 13], fill=(255, 255, 255, 180))
        draw.text((b["x"] + 2, b["y"] + 1), box["id"], fill=(0, 130, 0, 255), font=font)
    for conn in measurements.get("connectors", []):
        draw.line([tuple(conn["start"]), tuple(conn["end"])], fill=(0, 60, 255, 230), width=2)
        draw.ellipse(
            [conn["end"][0] - 2, conn["end"][1] - 2, conn["end"][0] + 2, conn["end"][1] + 2],
            fill=(0, 60, 255, 230),
        )
    for txt in measurements.get("text_regions", []):
        b = txt["bbox"]
        draw.rectangle([b["x"], b["y"], b["x"] + b["width"], b["y"] + b["height"]], outline=(255, 0, 255, 230), width=1)
    overlay_path = Path(overlay_out)
    overlay_path.parent.mkdir(parents=True, exist_ok=True)
    im.save(overlay_path, format="PNG")


# ---------------------------------------------------------------------------
# Public measurement entry point
# ---------------------------------------------------------------------------


def finalize_box_measurements(arr, bg_rgb, boxes):
    for box in boxes:
        nested = [other for other in boxes if other is not box and bbox_contains(box, other)]
        fill = measure_fill_rgb(arr, box, box.get("border_width_px", 0.0), box.get("fill_seed", bg_rgb), exclusions=nested)
        box["fill_rgb"] = [int(round(float(v))) for v in fill]
        box["fill_hex"] = rgb_to_hex(fill)
        if box.get("border_rgb") is not None:
            box["border_hex"] = rgb_to_hex(box["border_rgb"])
        else:
            box["border_hex"] = None
        box.pop("border_rgb", None)
        box.pop("fill_seed", None)
        box["raw_bbox"] = {
            "x": round(float(box["x0"]), 2),
            "y": round(float(box["y0"]), 2),
            "width": round(float(box["x1"] - box["x0"]), 2),
            "height": round(float(box["y1"] - box["y0"]), 2),
        }
        box["bbox"] = dict(box["raw_bbox"])
        box["rectangularity"] = round(float(box.get("rectangularity", 0.0)), 4)
        box["area_px"] = int(round(float(box.get("area_px", bbox_area(box)))))
        box["border_width_px"] = round(float(box.get("border_width_px", 0.0)), 2)
        box["corner_radius_px"] = round(float(box.get("corner_radius_px", 0.0)), 2)
        for key in ("inner_x0", "inner_y0", "inner_x1", "inner_y1", "coverage", "source"):
            box.pop(key, None)


def assign_box_ids_and_parents(boxes):
    boxes.sort(key=lambda b: (b["y0"], b["x0"], -bbox_area(b)))
    for i, box in enumerate(boxes, start=1):
        box["id"] = f"box_{i:02d}"
    for box in boxes:
        parents = [other for other in boxes if other is not box and bbox_contains(other, box)]
        if parents:
            parent = min(parents, key=bbox_area)
            box["parent_box_id"] = parent["id"]
        else:
            box["parent_box_id"] = None


def measure_image(
    image_path,
    spec_path=None,
    grid_tol=4.0,
    min_box_area=400,
    overlay_out=None,
):
    """Measure one reference raster and return the scaffold dictionary."""
    start = time.perf_counter()
    path = Path(image_path)
    if not path.exists():
        raise FileNotFoundError(f"reference image not found: {path}")
    data = path.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    im = Image.open(path).convert("RGB")
    width, height = im.size
    arr_full = np.asarray(im, dtype=np.uint8)

    scale = min(1.0, MAX_NATIVE_SIDE / float(max(width, height)))
    if scale < 1.0:
        aw = max(1, int(round(width * scale)))
        ah = max(1, int(round(height * scale)))
        arr = np.asarray(im.resize((aw, ah), Image.Resampling.BILINEAR), dtype=np.uint8)
    else:
        arr = arr_full

    bg_full = estimate_background(arr_full)
    bg = estimate_background(arr)
    analysis_min_area = max(24.0, float(min_box_area) * scale * scale)
    filled = detect_filled_panels(arr, bg, analysis_min_area)
    frames = detect_frames(arr, bg, analysis_min_area)
    boxes = merge_box_candidates(filled, frames, bg)
    boxes = reclassify_light_panel_frames(arr, bg, boxes)

    # Enforce final full-resolution-equivalent geometry filters before measuring dependent objects.
    filtered = []
    for box in boxes:
        bw, bh = bbox_wh(box)
        if bw < 20 * scale or bh < 20 * scale:
            continue
        if bw * bh < analysis_min_area * 0.55:
            continue
        filtered.append(box)
    boxes = filtered

    assign_box_ids_and_parents(boxes)
    finalize_box_measurements(arr, bg, boxes)
    connectors, connector_mask = detect_connectors(arr, bg, boxes, coordinate_scale=scale)
    text_regions = detect_text_regions(arr, bg, boxes, connector_mask)

    inv_scale = 1.0 / scale

    def sc_len(v):
        return float(v) * inv_scale

    for box in boxes:
        for key in ("x0", "y0", "x1", "y1"):
            box[key] = float(box[key]) * inv_scale
        box["raw_bbox"] = {k: round(float(v) * inv_scale, 2) for k, v in box["raw_bbox"].items()}
        box["bbox"] = dict(box["raw_bbox"])
        box["area_px"] = int(round(box["area_px"] * inv_scale * inv_scale))
        box["border_width_px"] = round(box["border_width_px"] * inv_scale, 2)
        box["corner_radius_px"] = round(box["corner_radius_px"] * inv_scale, 2)

    for conn in connectors:
        conn["start"] = [round(sc_len(conn["start"][0]), 2), round(sc_len(conn["start"][1]), 2)]
        conn["end"] = [round(sc_len(conn["end"][0]), 2), round(sc_len(conn["end"][1]), 2)]
        conn["length_px"] = round(sc_len(conn["length_px"]), 2)
        conn["stroke_width_px"] = round(sc_len(conn["stroke_width_px"]), 2)
        conn["stroke_hex"] = rgb_to_hex(conn.pop("stroke_rgb"))
        conn.pop("_bbox", None)

    for txt in text_regions:
        txt["bbox"] = {k: round(float(v) * inv_scale, 2) for k, v in txt["bbox"].items()}
        txt["baseline_y"] = round(float(txt["baseline_y"]) * inv_scale, 2)
        txt["estimated_font_size_px"] = round(float(txt["estimated_font_size_px"]) * inv_scale, 1)
        txt["ink_hex"] = rgb_to_hex(txt.pop("ink_rgb"))

    grid = apply_grid_snapping(boxes, float(width), float(height), float(grid_tol))
    palette_entries = load_spec_palette(spec_path)
    map_palette(boxes, palette_entries)

    serial_boxes = []
    for box in boxes:
        item = {
            "id": box["id"],
            "kind": box["kind"],
            "raw_bbox": box["raw_bbox"],
            "bbox": box["bbox"],
            "snapped_bbox": box["snapped_bbox"],
            "norm_bbox": box["norm_bbox"],
            "parent_box_id": box.get("parent_box_id"),
            "row_band": box.get("row_band", 0),
            "fill_rgb": box["fill_rgb"],
            "fill_hex": box["fill_hex"],
            "border_width_px": box["border_width_px"],
            "border_hex": box["border_hex"],
            "corner_radius_px": box["corner_radius_px"],
            "rectangularity": box["rectangularity"],
            "area_px": box["area_px"],
        }
        for key in ("nearest_spec_name", "snapped_palette_hex", "palette_delta_e"):
            if key in box:
                item[key] = box[key]
        serial_boxes.append(item)

    serial_connectors = []
    for conn in connectors:
        serial_connectors.append(
            {
                "id": conn["id"],
                "start": conn["start"],
                "end": conn["end"],
                "orientation": conn["orientation"],
                "length_px": conn["length_px"],
                "stroke_width_px": conn["stroke_width_px"],
                "stroke_hex": conn["stroke_hex"],
                "has_arrowhead_hint": conn["has_arrowhead_hint"],
                "from_box_id": conn["from_box_id"],
                "to_box_id": conn["to_box_id"],
            }
        )

    serial_text = []
    for txt in text_regions:
        serial_text.append(
            {
                "id": txt["id"],
                "bbox": txt["bbox"],
                "baseline_y": txt["baseline_y"],
                "estimated_font_size_px": txt["estimated_font_size_px"],
                "container_box_id": txt["container_box_id"],
                "alignment_hint": txt["alignment_hint"],
                "ink_hex": txt["ink_hex"],
            }
        )

    detected_fills_map = {}
    canvas_area = max(1.0, float(width) * float(height))
    for box in serial_boxes:
        hx = box["fill_hex"]
        entry = detected_fills_map.get(hx)
        if entry is None:
            entry = {
                "hex": hx,
                "rgb": box["fill_rgb"],
                "box_count": 0,
                "area_share": 0.0,
                "nearest_spec_name": box.get("nearest_spec_name"),
                "snapped_palette_hex": box.get("snapped_palette_hex"),
                "palette_delta_e": box.get("palette_delta_e"),
            }
            detected_fills_map[hx] = entry
        entry["box_count"] += 1
        entry["area_share"] += box["area_px"] / canvas_area
    detected_fills = sorted(
        (
            {**val, "area_share": round(val["area_share"], 4)}
            for val in detected_fills_map.values()
        ),
        key=lambda item: (-item["area_share"], item["hex"]),
    )

    elapsed_ms = (time.perf_counter() - start) * 1000.0
    result = {
        "schema_version": SCHEMA_VERSION,
        "source_image": str(path),
        "source_sha256": sha,
        "canvas": {
            "width_px": int(width),
            "height_px": int(height),
            "aspect_ratio": round(width / height, 4),
            "background_rgb": [int(round(float(v))) for v in bg_full],
            "background_hex": rgb_to_hex(bg_full),
        },
        "palette": {
            "spec_path": str(spec_path) if spec_path else None,
            "entries": palette_entries,
            "detected_fills": detected_fills,
        },
        "boxes": serial_boxes,
        "grid": grid,
        "connectors": serial_connectors,
        "text_regions": serial_text,
        "timing_ms": round(elapsed_ms, 1),
        "method_guard": {
            "contour_tracing_used": False,
            "raster_embedded": False,
            "external_api_used": False,
        },
    }

    if overlay_out:
        if Path(overlay_out).resolve() == path.resolve():
            raise ValueError("--overlay-out must not overwrite the reference image")
        write_overlay(path, overlay_out, result)
    return result


# ---------------------------------------------------------------------------
# SVG parsing and fidelity comparison
# ---------------------------------------------------------------------------


def parse_float(value, default=0.0):
    if value is None:
        return default
    m = re.search(r"[-+]?(?:\d*\.\d+|\d+)(?:[eE][-+]?\d+)?", str(value))
    return float(m.group(0)) if m else default


def mat_identity():
    return (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def mat_mul(m1, m2):
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


def mat_apply(m, x, y):
    a, b, c, d, e, f = m
    return a * x + c * y + e, b * x + d * y + f


def parse_transform(text):
    matrix = mat_identity()
    if not text:
        return matrix
    for name, args_text in re.findall(r"(matrix|translate|scale|rotate|skewX|skewY)\s*\(([^)]*)\)", text):
        args = [float(v) for v in re.findall(r"[-+]?(?:\d*\.\d+|\d+)(?:[eE][-+]?\d+)?", args_text)]
        local = mat_identity()
        if name == "matrix" and len(args) >= 6:
            local = tuple(args[:6])
        elif name == "translate":
            local = (1.0, 0.0, 0.0, 1.0, args[0] if args else 0.0, args[1] if len(args) > 1 else 0.0)
        elif name == "scale":
            sx = args[0] if args else 1.0
            sy = args[1] if len(args) > 1 else sx
            local = (sx, 0.0, 0.0, sy, 0.0, 0.0)
        elif name == "rotate" and args:
            ang = math.radians(args[0])
            ca, sa = math.cos(ang), math.sin(ang)
            rot = (ca, sa, -sa, ca, 0.0, 0.0)
            if len(args) >= 3:
                cx, cy = args[1], args[2]
                local = mat_mul(mat_mul((1, 0, 0, 1, cx, cy), rot), (1, 0, 0, 1, -cx, -cy))
            else:
                local = rot
        elif name == "skewX" and args:
            local = (1.0, 0.0, math.tan(math.radians(args[0])), 1.0, 0.0, 0.0)
        elif name == "skewY" and args:
            local = (1.0, math.tan(math.radians(args[0])), 0.0, 1.0, 0.0, 0.0)
        matrix = mat_mul(matrix, local)
    return matrix


def svg_style(element, inherited):
    style = dict(inherited)
    for key in ("fill", "stroke", "stroke-width"):
        if element.get(key) is not None:
            style[key] = element.get(key)
    inline = element.get("style") or ""
    for part in inline.split(";"):
        if ":" in part:
            key, value = part.split(":", 1)
            key = key.strip()
            if key in ("fill", "stroke", "stroke-width"):
                style[key] = value.strip()
    return style


def parse_rect_path(d):
    tokens = re.findall(r"[MmLlHhVvZz]|[-+]?(?:\d*\.\d+|\d+)(?:[eE][-+]?\d+)?", d or "")
    if not tokens:
        return None
    points = []
    i = 0
    cmd = None
    x = y = 0.0
    start = None
    closed = False
    unsupported = False

    def number():
        nonlocal i
        if i >= len(tokens) or re.fullmatch(r"[A-Za-z]", tokens[i]):
            raise ValueError("number expected")
        v = float(tokens[i])
        i += 1
        return v

    try:
        while i < len(tokens):
            if re.fullmatch(r"[A-Za-z]", tokens[i]):
                cmd = tokens[i]
                i += 1
                if cmd in "Zz":
                    closed = True
                    break
            if cmd is None:
                unsupported = True
                break
            if cmd in "Mm":
                x0 = number()
                y0 = number()
                if cmd == "m" and points:
                    x += x0
                    y += y0
                elif cmd == "m":
                    x += x0
                    y += y0
                else:
                    x, y = x0, y0
                start = (x, y)
                points.append((x, y))
                cmd = "l" if cmd == "m" else "L"
                continue
            if cmd in "Ll":
                xx = number()
                yy = number()
                if cmd == "l":
                    x += xx
                    y += yy
                else:
                    x, y = xx, yy
                points.append((x, y))
                continue
            if cmd in "Hh":
                xx = number()
                x = x + xx if cmd == "h" else xx
                points.append((x, y))
                continue
            if cmd in "Vv":
                yy = number()
                y = y + yy if cmd == "v" else yy
                points.append((x, y))
                continue
            unsupported = True
            break
    except (ValueError, IndexError):
        return None

    if unsupported or not closed or start is None or len(points) < 4:
        return None
    if len(points) > 5:
        return None
    pts = [(round(px, 4), round(py, 4)) for px, py in points]
    if pts[0] == pts[-1]:
        pts = pts[:-1]
    xs = sorted(set(p[0] for p in pts))
    ys = sorted(set(p[1] for p in pts))
    if len(xs) != 2 or len(ys) != 2 or len(pts) != 4:
        return None
    corners = {(xs[0], ys[0]), (xs[1], ys[0]), (xs[1], ys[1]), (xs[0], ys[1])}
    if set(pts) != corners:
        return None
    return min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)


def parse_path_segments(d):
    """Extract approximate linear segments from non-rectangular SVG path data."""
    tokens = re.findall(r"[AaCcHhLlMmQqSsTtVvZz]|[-+]?(?:\d*\.\d+|\d+)(?:[eE][-+]?\d+)?", d or "")
    if not tokens:
        return [], False
    arity = {"M": 2, "L": 2, "H": 1, "V": 1, "C": 6, "S": 4, "Q": 4, "T": 2, "A": 7, "Z": 0}
    segments = []
    i = 0
    cmd = None
    x = y = 0.0
    start = None
    closed = False
    while i < len(tokens):
        if re.fullmatch(r"[A-Za-z]", tokens[i]):
            cmd = tokens[i]
            i += 1
            if cmd in "Zz":
                if start is not None and (abs(x - start[0]) > 1e-6 or abs(y - start[1]) > 1e-6):
                    segments.append((x, y, start[0], start[1]))
                    x, y = start
                closed = True
                continue
        if cmd is None:
            break
        upper = cmd.upper()
        count = arity[upper]
        if i + count > len(tokens):
            break
        try:
            vals = [float(tokens[i + k]) for k in range(count)]
        except ValueError:
            break
        i += count
        rel = cmd.islower()
        nx, ny = x, y
        if upper == "M":
            nx, ny = (x + vals[0], y + vals[1]) if rel else (vals[0], vals[1])
            start = (nx, ny)
            x, y = nx, ny
            cmd = "l" if rel else "L"
            continue
        if upper == "L" or upper == "T":
            nx, ny = (x + vals[0], y + vals[1]) if rel else (vals[0], vals[1])
        elif upper == "H":
            nx = x + vals[0] if rel else vals[0]
        elif upper == "V":
            ny = y + vals[0] if rel else vals[0]
        elif upper == "C":
            nx, ny = (x + vals[4], y + vals[5]) if rel else (vals[4], vals[5])
        elif upper in ("S", "Q"):
            nx, ny = (x + vals[2], y + vals[3]) if rel else (vals[2], vals[3])
        elif upper == "A":
            nx, ny = (x + vals[5], y + vals[6]) if rel else (vals[5], vals[6])
        if abs(nx - x) > 1e-6 or abs(ny - y) > 1e-6:
            segments.append((x, y, nx, ny))
        x, y = nx, ny
    return segments, closed


def point_to_segment_distance(px, py, x1, y1, x2, y2):
    dx, dy = x2 - x1, y2 - y1
    len_sq = dx * dx + dy * dy
    if len_sq <= 1e-12:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / len_sq))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


ARROW_DIR_COS_MIN = math.cos(math.radians(45.0))
ARROW_DIR_REVERSED_COS_MAX = -0.5


def _dedupe_polygon_points(pts, tol=1e-6):
    cleaned = []
    for px, py in pts:
        if not cleaned or math.hypot(px - cleaned[-1][0], py - cleaned[-1][1]) > tol:
            cleaned.append((float(px), float(py)))
    if len(cleaned) >= 2 and math.hypot(cleaned[0][0] - cleaned[-1][0], cleaned[0][1] - cleaned[-1][1]) <= tol:
        cleaned.pop()
    return cleaned


def _unit_vec(vx, vy):
    norm = math.hypot(vx, vy)
    if norm <= 1e-6:
        return None
    return (vx / norm, vy / norm)


def _arrowhead_directions(pts):
    """Return intrinsic unit pointing vector(s) (tip away from base) for an SVG arrowhead polygon."""
    verts = _dedupe_polygon_points(pts)
    n = len(verts)
    if n < 3:
        return []

    if n == 3:
        diffs = []
        max_side = 0.0
        for i in range(3):
            p = verts[i]
            q = verts[(i + 1) % 3]
            r = verts[(i + 2) % 3]
            dq = math.hypot(p[0] - q[0], p[1] - q[1])
            dr = math.hypot(p[0] - r[0], p[1] - r[1])
            dqr = math.hypot(q[0] - r[0], q[1] - r[1])
            max_side = max(max_side, dq, dr, dqr)
            diffs.append((abs(dq - dr), i))
        if max_side <= 1e-6:
            return []
        min_diff = min(d for d, _ in diffs)
        # Keep a unique apex for isosceles/general arrowheads; allow all tied apexes for equilateral shapes.
        apex_indices = [i for d, i in diffs if d <= min_diff + 1e-3 * max_side]
        dirs = []
        for idx in apex_indices:
            tip = verts[idx]
            q = verts[(idx + 1) % 3]
            r = verts[(idx + 2) % 3]
            mid_x = (q[0] + r[0]) / 2.0
            mid_y = (q[1] + r[1]) / 2.0
            u = _unit_vec(tip[0] - mid_x, tip[1] - mid_y)
            if u is not None:
                dirs.append(u)
        return dirs

    if n == 4:
        best = None
        for a, b, w1, w2 in ((0, 2, 1, 3), (1, 3, 0, 2)):
            pa, pb, p1, p2 = verts[a], verts[b], verts[w1], verts[w2]
            da = abs(math.hypot(pa[0] - p1[0], pa[1] - p1[1]) - math.hypot(pa[0] - p2[0], pa[1] - p2[1]))
            db = abs(math.hypot(pb[0] - p1[0], pb[1] - p1[1]) - math.hypot(pb[0] - p2[0], pb[1] - p2[1]))
            wing_span = math.hypot(p1[0] - p2[0], p1[1] - p2[1])
            if wing_span <= 1e-6:
                continue
            mid_x = (p1[0] + p2[0]) / 2.0
            mid_y = (p1[1] + p2[1]) / 2.0
            dist_a = math.hypot(pa[0] - mid_x, pa[1] - mid_y)
            dist_b = math.hypot(pb[0] - mid_x, pb[1] - mid_y)
            if abs(dist_a - dist_b) <= 1e-3 * max(1.0, dist_a, dist_b):
                continue
            tip = pa if dist_a > dist_b else pb
            sym_err = da + db
            if best is None or sym_err < best[0]:
                u = _unit_vec(tip[0] - mid_x, tip[1] - mid_y)
                if u is not None:
                    best = (sym_err, u)
        return [best[1]] if best is not None else []

    cx = sum(p[0] for p in verts) / n
    cy = sum(p[1] for p in verts) / n
    dists = sorted(((math.hypot(p[0] - cx, p[1] - cy), p) for p in verts), key=lambda item: -item[0])
    if len(dists) >= 2 and dists[0][0] > dists[1][0] * 1.10:
        u = _unit_vec(dists[0][1][0] - cx, dists[0][1][1] - cy)
        return [u] if u is not None else []
    return []


def extract_svg_geometry(svg_path):
    tree = ET.parse(svg_path)
    root = tree.getroot()
    view_box = None
    if root.get("viewBox"):
        nums = [float(v) for v in re.findall(r"[-+]?(?:\d*\.\d+|\d+)(?:[eE][-+]?\d+)?", root.get("viewBox"))]
        if len(nums) >= 4:
            view_box = nums[:4]
    width_attr = parse_float(root.get("width"), 0.0)
    height_attr = parse_float(root.get("height"), 0.0)
    if view_box:
        vb_x, vb_y, svg_w, svg_h = view_box
    else:
        vb_x = vb_y = 0.0
        svg_w, svg_h = width_attr, height_attr
    if svg_w <= 0 or svg_h <= 0:
        raise ValueError("SVG has no usable viewBox or width/height")

    boxes = []
    connectors = []
    arrowheads = []
    texts = []

    def transformed_bbox(x, y, w, h, matrix):
        pts = [mat_apply(matrix, x, y), mat_apply(matrix, x + w, y), mat_apply(matrix, x + w, y + h), mat_apply(matrix, x, y + h)]
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return min(xs), min(ys), max(xs), max(ys)

    def add_segment(x1, y1, x2, y2, matrix, eid, role):
        p1 = mat_apply(matrix, x1, y1)
        p2 = mat_apply(matrix, x2, y2)
        seg_len = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
        if seg_len >= 2.0:
            connectors.append(
                {
                    "id": eid,
                    "x1": p1[0],
                    "y1": p1[1],
                    "x2": p2[0],
                    "y2": p2[1],
                    "length": seg_len,
                    "role": role,
                }
            )

    def add_arrowhead(pts, matrix, eid, role):
        tpts = [mat_apply(matrix, px, py) for px, py in pts]
        xs = [p[0] for p in tpts]
        ys = [p[1] for p in tpts]
        bw, bh = max(xs) - min(xs), max(ys) - min(ys)
        if role == "arrow" or (max(bw, bh) <= 45.0 and len(tpts) <= 6):
            arrowheads.append(
                {
                    "id": eid,
                    "cx": float(np.mean(xs)),
                    "cy": float(np.mean(ys)),
                    "bbox": (min(xs), min(ys), max(xs), max(ys)),
                    "points": [(float(px), float(py)) for px, py in tpts],
                    "role": role,
                }
            )

    def visit(element, matrix, inherited_style, inherited_role):
        style = svg_style(element, inherited_style)
        for key in ("font-size", "text-anchor"):
            if element.get(key) is not None:
                style[key] = element.get(key)
        role = (element.get("data-collision-role") or inherited_role or "").strip().lower()
        local = parse_transform(element.get("transform"))
        current = mat_mul(matrix, local)
        tag = element.tag.rsplit("}", 1)[-1]
        eid = element.get("id") or f"svg_{tag}_{len(boxes) + len(connectors) + len(texts) + 1:03d}"
        geom = None
        if tag == "rect":
            rw = parse_float(element.get("width"), 0.0)
            rh = parse_float(element.get("height"), 0.0)
            if rw > 0 and rh > 0:
                geom = (parse_float(element.get("x"), 0.0), parse_float(element.get("y"), 0.0), rw, rh)
        elif tag == "path":
            geom = parse_rect_path(element.get("d"))
            if geom is None and role != "frame":
                segs, closed = parse_path_segments(element.get("d"))
                if closed and 3 <= len(segs) <= 6:
                    pts = [(s[0], s[1]) for s in segs]
                    add_arrowhead(pts, current, eid, role)
                if not (closed and role == "arrow"):
                    for s in segs:
                        add_segment(s[0], s[1], s[2], s[3], current, eid, role)
        elif tag == "line" and role != "frame":
            add_segment(
                parse_float(element.get("x1"), 0.0),
                parse_float(element.get("y1"), 0.0),
                parse_float(element.get("x2"), 0.0),
                parse_float(element.get("y2"), 0.0),
                current,
                eid,
                role,
            )
        elif tag == "polyline" and role != "frame":
            vals = [float(v) for v in re.findall(r"[-+]?(?:\d*\.\d+|\d+)(?:[eE][-+]?\d+)?", element.get("points") or "")]
            pts = list(zip(vals[::2], vals[1::2]))
            for p1, p2 in zip(pts, pts[1:]):
                add_segment(p1[0], p1[1], p2[0], p2[1], current, eid, role)
        elif tag == "polygon" and role != "frame":
            vals = [float(v) for v in re.findall(r"[-+]?(?:\d*\.\d+|\d+)(?:[eE][-+]?\d+)?", element.get("points") or "")]
            pts = list(zip(vals[::2], vals[1::2]))
            if len(pts) >= 3:
                add_arrowhead(pts, current, eid, role)
        elif tag == "text":
            content = re.sub(r"\s+", " ", "".join(element.itertext())).strip()
            if content:
                tx = parse_float(element.get("x"), 0.0)
                ty = parse_float(element.get("y"), 0.0)
                fsize = max(1.0, parse_float(style.get("font-size"), 14.0))
                anchor = (style.get("text-anchor") or "start").strip().lower()
                est_w = max(fsize * 0.6, len(content) * fsize * 0.56)
                if anchor == "middle":
                    x0 = tx - est_w / 2.0
                elif anchor == "end":
                    x0 = tx - est_w
                else:
                    x0 = tx
                y0 = ty - fsize
                xa, ya, xb, yb = transformed_bbox(x0, y0, est_w, fsize * 1.15, current)
                texts.append(
                    {
                        "id": eid,
                        "content": content,
                        "x0": xa,
                        "y0": ya,
                        "x1": xb,
                        "y1": yb,
                    }
                )
            # Do not descend into tspan children as separate shapes
            return

        if geom is not None:
            x, y, rw, rh = geom
            xa, ya, xb, yb = transformed_bbox(x, y, rw, rh, current)
            boxes.append(
                {
                    "id": eid,
                    "x0": xa,
                    "y0": ya,
                    "x1": xb,
                    "y1": yb,
                    "fill": style.get("fill"),
                    "stroke": style.get("stroke"),
                    "stroke_width": parse_float(style.get("stroke-width"), 0.0),
                    "tag": tag,
                }
            )
        for child in list(element):
            visit(child, current, style, role)

    # SVG's initial fill value is black; omitting fill is not the same as fill="none".
    root_style = svg_style(root, {"fill": "#000000", "stroke": None, "stroke-width": "1"})
    visit(root, mat_identity(), root_style, "")

    # Full-canvas backgrounds participate in aspect/canvas semantics, not panel matching.
    canvas_area = svg_w * svg_h
    filtered = []
    for box in boxes:
        area = max(0.0, box["x1"] - box["x0"]) * max(0.0, box["y1"] - box["y0"])
        if area >= 0.95 * canvas_area:
            continue
        filtered.append(box)
    return {
        "viewBox": [vb_x, vb_y, svg_w, svg_h],
        "width": svg_w,
        "height": svg_h,
        "boxes": filtered,
        "connectors": connectors,
        "arrowheads": arrowheads,
        "texts": texts,
    }


def _match_connectors_and_arrows(ref_conns, svg_conns, svg_arrows, sx, sy, vb_x, vb_y, max_side):
    tol = max(22.0, 0.03 * max_side)
    scaled_segs = []
    for seg in svg_conns:
        x1 = (seg["x1"] - vb_x) * sx
        y1 = (seg["y1"] - vb_y) * sy
        x2 = (seg["x2"] - vb_x) * sx
        y2 = (seg["y2"] - vb_y) * sy
        length = math.hypot(x2 - x1, y2 - y1)
        if length >= 2.0:
            scaled_segs.append((x1, y1, x2, y2, length, seg["id"]))

    def angle_diff_deg(ax, ay, bx, by):
        a = math.degrees(math.atan2(ay, ax)) % 180.0
        b = math.degrees(math.atan2(by, bx)) % 180.0
        d = abs(a - b)
        return min(d, 180.0 - d)

    conn_pairs = []
    for ri, rc in enumerate(ref_conns):
        rx1, ry1 = rc["start"]
        rx2, ry2 = rc["end"]
        rmx, rmy = (rx1 + rx2) / 2.0, (ry1 + ry2) / 2.0
        rlen = max(1.0, math.hypot(rx2 - rx1, ry2 - ry1))
        for si, (sx1, sy1, sx2, sy2, slen, _) in enumerate(scaled_segs):
            if slen < 0.35 * rlen:
                continue
            if angle_diff_deg(rx2 - rx1, ry2 - ry1, sx2 - sx1, sy2 - sy1) > 25.0:
                continue
            smx, smy = (sx1 + sx2) / 2.0, (sy1 + sy2) / 2.0
            d_mid = math.hypot(smx - rmx, smy - rmy)
            d_seg = min(
                point_to_segment_distance(rmx, rmy, sx1, sy1, sx2, sy2),
                point_to_segment_distance(smx, smy, rx1, ry1, rx2, ry2),
            )
            if d_seg <= tol and d_mid <= max(tol, 0.45 * rlen):
                conn_pairs.append((d_seg + 0.25 * d_mid, ri, si))
    conn_pairs.sort(key=lambda item: (item[0], item[1], item[2]))
    used_rc, used_sc = set(), set()
    for _, ri, si in conn_pairs:
        if ri in used_rc or si in used_sc:
            continue
        used_rc.add(ri)
        used_sc.add(si)

    # Match arrowheads for reference connectors that exhibited an arrowhead hint in two passes.
    # Pass 1: claim all valid tip-aligned, direction-aligned matches first so bidirectional
    # arrows and neighbouring outgoing heads are never misclassified as reversed.
    ref_arrows = [rc for rc in ref_conns if rc.get("has_arrowhead_hint")]
    arrow_tol = max(24.0, 0.03 * max_side)
    scaled_heads = []
    for ah in svg_arrows:
        hx = (ah["cx"] - vb_x) * sx
        hy = (ah["cy"] - vb_y) * sy
        scaled_pts = [((px - vb_x) * sx, (py - vb_y) * sy) for px, py in ah.get("points", ())]
        dirs = _arrowhead_directions(scaled_pts)
        scaled_heads.append((hx, hy, ah["id"], dirs, scaled_pts))
    arrow_pairs = []
    ref_dirs = []
    for ri, rc in enumerate(ref_arrows):
        rx1, ry1 = rc["start"]
        rx2, ry2 = rc["end"]
        ref_dir = _unit_vec(rx2 - rx1, ry2 - ry1)
        ref_dirs.append(ref_dir)
        for ai, (hx, hy, _, dirs, _) in enumerate(scaled_heads):
            d_tip = math.hypot(hx - rx2, hy - ry2)
            d_tail = math.hypot(hx - rx1, hy - ry1)
            if d_tip > arrow_tol or d_tip > d_tail:
                continue
            if ref_dir is None or not dirs:
                continue
            best_dot = max(sd[0] * ref_dir[0] + sd[1] * ref_dir[1] for sd in dirs)
            if best_dot >= ARROW_DIR_COS_MIN:
                arrow_pairs.append((d_tip, -best_dot, ri, ai))
    arrow_pairs.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
    used_ra, used_sa = set(), set()
    for _, _, ri, ai in arrow_pairs:
        if ri in used_ra or ai in used_sa:
            continue
        used_ra.add(ri)
        used_sa.add(ai)

    # Pass 2: inspect ONLY unmatched reference arrows against remaining unmatched SVG heads.
    # Flag explicit target-end misorientation (e.g. 90 deg or 180 deg) and start-end reversals
    # (A -> B redrawn as B -> A), while leaving purely missing arrowheads to match-rate/WARN.
    direction_rejected = set()
    reversed_candidates = set()
    for ri, rc in enumerate(ref_arrows):
        if ri in used_ra:
            continue
        rx1, ry1 = rc["start"]
        rx2, ry2 = rc["end"]
        ref_dir = ref_dirs[ri]
        for ai, (hx, hy, _, dirs, scaled_pts) in enumerate(scaled_heads):
            if ai in used_sa:
                continue
            d_tip = math.hypot(hx - rx2, hy - ry2)
            d_tail = math.hypot(hx - rx1, hy - ry1)
            if d_tip <= arrow_tol and d_tip <= d_tail:
                # Skip shapes without an intrinsic pointing vector (e.g. symmetric diamond icons)
                # so nearby decorative markers never trigger false direction mismatches.
                if ref_dir is None or not dirs:
                    continue
                best_dot = max(sd[0] * ref_dir[0] + sd[1] * ref_dir[1] for sd in dirs)
                if best_dot < ARROW_DIR_COS_MIN:
                    direction_rejected.add((ri, ai))
                    if best_dot < ARROW_DIR_REVERSED_COS_MAX:
                        reversed_candidates.add((ri, ai))
                continue
            d_start_min = min(
                [d_tail, *(math.hypot(px - rx1, py - ry1) for px, py in scaled_pts)]
            )
            if d_start_min <= arrow_tol and ref_dir is not None and dirs:
                best_dot = max(sd[0] * ref_dir[0] + sd[1] * ref_dir[1] for sd in dirs)
                if best_dot < ARROW_DIR_REVERSED_COS_MAX:
                    direction_rejected.add((ri, ai))
                    reversed_candidates.add((ri, ai))
    arrow_direction_rejected_count = len(direction_rejected)
    arrow_reversed_count = len(reversed_candidates)

    return {
        "reference_connector_count": len(ref_conns),
        "svg_connector_count": len(scaled_segs),
        "matched_connector_count": len(used_rc),
        "connector_match_rate": round(len(used_rc) / len(ref_conns), 4) if ref_conns else 1.0,
        "reference_arrow_count": len(ref_arrows),
        "svg_arrow_count": len(scaled_heads),
        "matched_arrow_count": len(used_ra),
        "arrow_match_rate": round(len(used_ra) / len(ref_arrows), 4) if ref_arrows else 1.0,
        "arrow_direction_rejected_count": arrow_direction_rejected_count,
        "arrow_reversed_count": arrow_reversed_count,
    }


def _match_text_regions(ref_texts, svg_texts, sx, sy, vb_x, vb_y, max_side):
    center_tol = max(28.0, 0.04 * max_side)
    scaled_texts = [
        {
            "id": st["id"],
            "x0": (st["x0"] - vb_x) * sx,
            "y0": (st["y0"] - vb_y) * sy,
            "x1": (st["x1"] - vb_x) * sx,
            "y1": (st["y1"] - vb_y) * sy,
        }
        for st in svg_texts
    ]
    pairs = []
    for ri, rt in enumerate(ref_texts):
        b = rt["bbox"]
        rb = {"x0": b["x"], "y0": b["y"], "x1": b["x"] + b["width"], "y1": b["y"] + b["height"]}
        rcx, rcy = (rb["x0"] + rb["x1"]) / 2.0, (rb["y0"] + rb["y1"]) / 2.0
        for si, st in enumerate(scaled_texts):
            scx, scy = (st["x0"] + st["x1"]) / 2.0, (st["y0"] + st["y1"]) / 2.0
            iou = bbox_iou(rb, st)
            dist = math.hypot(scx - rcx, scy - rcy)
            if iou > 0.05 or dist <= center_tol:
                pairs.append((-iou, dist, ri, si))
    pairs.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
    used_rt, used_st = set(), set()
    for _, _, ri, si in pairs:
        if ri in used_rt or si in used_st:
            continue
        used_rt.add(ri)
        used_st.add(si)
    return {
        "reference_text_count": len(ref_texts),
        "svg_text_count": len(scaled_texts),
        "matched_text_count": len(used_rt),
        "text_match_rate": round(len(used_rt) / len(ref_texts), 4) if ref_texts else 1.0,
    }


def compare_svg_to_reference(
    reference_path,
    svg_path,
    measurements=None,
    spec_path=None,
    max_bbox_err_frac=0.03,
    max_delta_e=12.0,
):
    if measurements is None:
        measurements = measure_image(reference_path, spec_path=spec_path)
    ref_w = float(measurements["canvas"]["width_px"])
    ref_h = float(measurements["canvas"]["height_px"])
    max_side = max(ref_w, ref_h)
    ref_aspect = ref_w / max(1.0, ref_h)
    svg = extract_svg_geometry(svg_path)
    svg_aspect = float(svg["width"]) / max(1e-9, float(svg["height"]))
    aspect_rel_err = abs(svg_aspect - ref_aspect) / max(1e-9, ref_aspect)

    vb_x, vb_y, svg_w, svg_h = svg["viewBox"]
    sx = ref_w / max(1e-9, svg_w)
    sy = ref_h / max(1e-9, svg_h)
    svg_boxes = []
    for item in svg["boxes"]:
        x0 = (item["x0"] - vb_x) * sx
        x1 = (item["x1"] - vb_x) * sx
        y0 = (item["y0"] - vb_y) * sy
        y1 = (item["y1"] - vb_y) * sy
        fill_rgb = hex_to_rgb(item.get("fill"))
        if fill_rgb is None and str(item.get("fill") or "").strip().lower() == "none":
            fill_rgb = np.asarray(measurements["canvas"]["background_rgb"], dtype=float)
        svg_boxes.append(
            {
                "id": item["id"],
                "x0": x0,
                "y0": y0,
                "x1": x1,
                "y1": y1,
                "fill_rgb": fill_rgb,
                "fill_hex": rgb_to_hex(fill_rgb) if fill_rgb is not None else None,
                "stroke": item.get("stroke"),
            }
        )

    ref_boxes = []
    for box in measurements.get("boxes", []):
        b = box["raw_bbox"]
        ref_boxes.append(
            {
                "id": box["id"],
                "kind": box["kind"],
                "x0": b["x"],
                "y0": b["y"],
                "x1": b["x"] + b["width"],
                "y1": b["y"] + b["height"],
                "fill_rgb": np.asarray(box["fill_rgb"], dtype=float),
                "fill_hex": box["fill_hex"],
            }
        )

    pairs = []
    for ri, rb in enumerate(ref_boxes):
        for si, sb in enumerate(svg_boxes):
            iou = bbox_iou(rb, sb)
            if iou >= 0.35:
                pairs.append((iou, ri, si))
    pairs.sort(key=lambda p: (-p[0], p[1], p[2]))
    used_r = set()
    used_s = set()
    matches = []
    for iou, ri, si in pairs:
        if ri in used_r or si in used_s:
            continue
        used_r.add(ri)
        used_s.add(si)
        matches.append((iou, ref_boxes[ri], svg_boxes[si]))

    palette_entries = load_spec_palette(spec_path) if spec_path else []
    per_box = []
    edge_mean_errors = []
    edge_max_errors = []
    fill_des = []
    spec_des = []
    expected_spec_des = []
    colour_mismatch_boxes = []
    ious = []
    for iou, rb, sb in sorted(matches, key=lambda m: m[1]["id"]):
        errors = [
            abs(sb["x0"] - rb["x0"]),
            abs(sb["y0"] - rb["y0"]),
            abs(sb["x1"] - rb["x1"]),
            abs(sb["y1"] - rb["y1"]),
        ]
        mean_err = float(np.mean(errors))
        max_err = float(np.max(errors))
        edge_mean_errors.append(mean_err)
        edge_max_errors.append(max_err)
        fill_de = None
        if sb["fill_rgb"] is not None:
            fill_de = float(delta_e76(rb["fill_rgb"], sb["fill_rgb"]))
            fill_des.append(fill_de)
        spec_de = None
        spec_name = None
        spec_hex = None
        expected_de = None
        expected_name = None
        expected_hex = None
        if palette_entries:
            # Map the REFERENCE box colour (not the candidate SVG colour) to determine
            # this box's expected canonical palette slot. That allows legitimate R8 drift
            # recovery (#5190FB -> #0072B2) while blocking cross-slot swaps (#5190FB -> #D55E00).
            ref_best = min(palette_entries, key=lambda entry: float(delta_e76(rb["fill_rgb"], entry["rgb"])))
            expected_name = ref_best["spec_name"]
            expected_hex = ref_best["hex"]
            if sb["fill_rgb"] is not None:
                expected_de = float(delta_e76(sb["fill_rgb"], ref_best["rgb"]))
                expected_spec_des.append(expected_de)
                svg_best = min(palette_entries, key=lambda entry: float(delta_e76(sb["fill_rgb"], entry["rgb"])))
                spec_de = float(delta_e76(sb["fill_rgb"], svg_best["rgb"]))
                spec_des.append(spec_de)
                spec_name = svg_best["spec_name"]
                spec_hex = svg_best["hex"]
                if fill_de is not None and fill_de > float(max_delta_e) and expected_de > 4.0:
                    colour_mismatch_boxes.append(rb["id"])
        ious.append(float(iou))
        per_box.append(
            {
                "reference_box_id": rb["id"],
                "reference_kind": rb["kind"],
                "svg_element_id": sb["id"],
                "iou": round(float(iou), 4),
                "bbox_edge_errors_px": [round(v, 3) for v in errors],
                "mean_bbox_err_px": round(mean_err, 3),
                "max_bbox_err_px": round(max_err, 3),
                "reference_fill_hex": rb["fill_hex"],
                "svg_fill_hex": sb["fill_hex"],
                "fill_delta_e": round(fill_de, 3) if fill_de is not None else None,
                "spec_palette_delta_e": round(spec_de, 3) if spec_de is not None else None,
                "nearest_spec_name": spec_name,
                "snapped_palette_hex": spec_hex,
                "expected_spec_name": expected_name,
                "expected_spec_hex": expected_hex,
                "expected_spec_delta_e": round(expected_de, 3) if expected_de is not None else None,
            }
        )

    conn_stats = _match_connectors_and_arrows(
        measurements.get("connectors", []),
        svg["connectors"],
        svg["arrowheads"],
        sx,
        sy,
        vb_x,
        vb_y,
        max_side,
    )
    text_stats = _match_text_regions(
        measurements.get("text_regions", []),
        svg["texts"],
        sx,
        sy,
        vb_x,
        vb_y,
        max_side,
    )

    reference_count = len(ref_boxes)
    svg_count = len(svg_boxes)
    matched_count = len(matches)
    match_rate = matched_count / reference_count if reference_count else 1.0
    mean_iou = float(np.mean(ious)) if ious else 0.0
    min_iou = float(np.min(ious)) if ious else 0.0
    # A uniform shift must remain a hard geometric failure even when it affects only one
    # axis. The aggregate therefore averages each box's worst edge error (the per-box mean
    # edge error is still retained in per_box_matches).
    mean_bbox_err = float(np.mean(edge_max_errors)) if edge_max_errors else 0.0
    max_bbox_err = float(np.max(edge_max_errors)) if edge_max_errors else 0.0
    mean_edge_err = float(np.mean(edge_mean_errors)) if edge_mean_errors else 0.0
    mean_bbox_err_norm = mean_bbox_err / max_side
    mean_fill_de = float(np.mean(fill_des)) if fill_des else 0.0
    max_fill_de = float(np.max(fill_des)) if fill_des else 0.0
    spec_palette_max_de = float(np.max(spec_des)) if spec_des else None
    expected_spec_max_de = float(np.max(expected_spec_des)) if expected_spec_des else None

    fail_reasons = []
    if aspect_rel_err > 0.05:
        fail_reasons.append("aspect_rel_err")
    if reference_count > 0 and match_rate < 0.70:
        fail_reasons.append("match_rate")
    if mean_bbox_err_norm > float(max_bbox_err_frac):
        fail_reasons.append("bbox_error")
    if palette_entries:
        if colour_mismatch_boxes:
            fail_reasons.append("fill_delta_e")
            fail_reasons.append("spec_colour_slot_mismatch")
    elif mean_fill_de > float(max_delta_e):
        fail_reasons.append("fill_delta_e")
    if conn_stats["reference_connector_count"] > 0 and conn_stats["connector_match_rate"] < 0.70:
        fail_reasons.append("connector_match_rate")
    if conn_stats["reference_arrow_count"] > 0 and conn_stats["arrow_match_rate"] < 0.70:
        fail_reasons.append("arrow_match_rate")
    if (
        conn_stats.get("arrow_direction_rejected_count", 0) > 0
        or conn_stats.get("arrow_reversed_count", 0) > 0
    ):
        fail_reasons.append("arrow_direction_mismatch")
    if text_stats["reference_text_count"] > 0 and text_stats["text_match_rate"] < 0.70:
        fail_reasons.append("text_match_rate")

    if fail_reasons:
        status = "FAIL"
    elif (
        match_rate < 0.90
        or max_bbox_err > 10.0
        or conn_stats["connector_match_rate"] < 0.90
        or conn_stats["arrow_match_rate"] < 0.90
        or text_stats["text_match_rate"] < 0.90
    ):
        status = "WARN"
    else:
        status = "PASS"

    return {
        "schema_version": SCHEMA_VERSION,
        "reference_image": str(reference_path),
        "svg": str(svg_path),
        "status": status,
        "fail_reasons": fail_reasons,
        "aspect_rel_err": round(float(aspect_rel_err), 5),
        "reference_box_count": reference_count,
        "svg_box_count": svg_count,
        "matched_box_count": matched_count,
        "match_rate": round(match_rate, 4),
        **conn_stats,
        **text_stats,
        "mean_iou": round(mean_iou, 4),
        "min_iou": round(min_iou, 4),
        "mean_bbox_err_px": round(mean_bbox_err, 3),
        "max_bbox_err_px": round(max_bbox_err, 3),
        "mean_edge_err_px": round(mean_edge_err, 3),
        "mean_bbox_err_norm": round(mean_bbox_err_norm, 6),
        "mean_fill_delta_e": round(mean_fill_de, 3),
        "max_fill_delta_e": round(max_fill_de, 3),
        "spec_palette_max_delta_e": round(spec_palette_max_de, 3) if spec_palette_max_de is not None else None,
        "expected_spec_max_delta_e": round(expected_spec_max_de, 3) if expected_spec_max_de is not None else None,
        "colour_mismatch_boxes": colour_mismatch_boxes,
        "thresholds": {
            "max_bbox_err_frac": float(max_bbox_err_frac),
            "max_delta_e": float(max_delta_e),
            "min_match_rate": 0.70,
            "expected_spec_delta_e_tol": 4.0,
        },
        "per_box_matches": per_box,
        "method_guard": {
            "contour_tracing_used": False,
            "raster_embedded": False,
            "external_api_used": False,
        },
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def write_json(path, payload):
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    measure = sub.add_parser("measure", help="measure a reference PNG/JPEG scaffold")
    measure.add_argument("--image", required=True)
    measure.add_argument("--out", required=True)
    measure.add_argument("--spec")
    measure.add_argument("--overlay-out")
    measure.add_argument("--grid-tol", type=float, default=4.0)
    measure.add_argument("--min-box-area", type=float, default=400.0)

    compare = sub.add_parser("compare", help="compare an editable SVG against a reference raster")
    compare.add_argument("--reference", required=True)
    compare.add_argument("--svg", required=True)
    compare.add_argument("--measurements")
    compare.add_argument("--spec")
    compare.add_argument("--report")
    compare.add_argument("--max-bbox-err-frac", type=float, default=0.03)
    compare.add_argument("--max-delta-e", type=float, default=12.0)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        if args.command == "measure":
            if Path(args.out).resolve() == Path(args.image).resolve():
                raise ValueError("--out must not overwrite the reference image")
            result = measure_image(
                args.image,
                spec_path=args.spec,
                grid_tol=args.grid_tol,
                min_box_area=args.min_box_area,
                overlay_out=args.overlay_out,
            )
            write_json(args.out, result)
            print(
                "SCAFFOLD|boxes={}|connectors={}|text_regions={}|timing_ms={}".format(
                    len(result["boxes"]),
                    len(result["connectors"]),
                    len(result["text_regions"]),
                    result["timing_ms"],
                )
            )
            return 0

        measurements = None
        if args.measurements:
            measurements = json.loads(Path(args.measurements).read_text(encoding="utf-8"))
        report = compare_svg_to_reference(
            args.reference,
            args.svg,
            measurements=measurements,
            spec_path=args.spec,
            max_bbox_err_frac=args.max_bbox_err_frac,
            max_delta_e=args.max_delta_e,
        )
        if args.report:
            write_json(args.report, report)
        print(
            "FIDELITY|status={}|matched={}/{}|conns={}/{}|arrows={}/{}|texts={}/{}|mean_iou={}|mean_err_px={}|mean_de={}".format(
                report["status"],
                report["matched_box_count"],
                report["reference_box_count"],
                report["matched_connector_count"],
                report["reference_connector_count"],
                report["matched_arrow_count"],
                report["reference_arrow_count"],
                report["matched_text_count"],
                report["reference_text_count"],
                report["mean_iou"],
                report["mean_bbox_err_px"],
                report["mean_fill_delta_e"],
            )
        )
        return 2 if report["status"] == "FAIL" else 0
    except Exception as exc:  # CLI boundary: invalid inputs must be concise non-zero failures.
        print(f"ERROR|{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
