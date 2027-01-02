"""Extract a muted editorial categorical palette from a benchmark journal figure PNG.

The extractor deliberately uses only deterministic Pillow + NumPy image analysis. It filters
white/black/grey background pixels and neon pixels, clusters the remaining chromatic pixels,
then greedily selects dominant hues whose pairwise CIEDE2000 separability passes the
medfig-medai4s color gates.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import sys
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
PALETTE_LIB = SKILL_ROOT / "lib" / "palettes_medai4s.py"

MAX_ANALYSIS_SIDE = 420
MAX_PIXELS = 50000
MAX_BINS = 600
QUANTIZATION_STEP = 8


def _load_palette_library():
    spec = importlib.util.spec_from_file_location("palettes_medai4s", PALETTE_LIB)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load palette library at {PALETTE_LIB}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _rgb01_to_hsv(rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    arr = np.asarray(rgb, dtype=float)
    r = arr[..., 0]
    g = arr[..., 1]
    b = arr[..., 2]
    maxc = np.max(arr, axis=-1)
    minc = np.min(arr, axis=-1)
    delta = maxc - minc
    v = maxc
    s = np.where(maxc <= 0.0, 0.0, delta / np.maximum(maxc, 1e-12))
    h = np.zeros_like(maxc)
    nonzero = delta > 1e-12
    red = nonzero & (maxc == r)
    green = nonzero & (maxc == g) & ~red
    blue = nonzero & ~(red | green)
    h[red] = ((g[red] - b[red]) / delta[red]) % 6.0
    h[green] = ((b[green] - r[green]) / delta[green]) + 2.0
    h[blue] = ((r[blue] - g[blue]) / delta[blue]) + 4.0
    return h / 6.0, s, v


def _rgb255_to_hex(rgb: np.ndarray | list[float] | tuple[float, ...]) -> str:
    vals = [int(round(float(x))) for x in rgb[:3]]
    vals = [max(0, min(255, x)) for x in vals]
    return "#" + "".join(f"{x:02X}" for x in vals)


def _hex_to_rgb255(hex_color: str) -> np.ndarray:
    h = hex_color.strip().lstrip("#")
    return np.array([int(h[i : i + 2], 16) for i in (0, 2, 4)], dtype=float)


def _mix_hex(hex_a: str, hex_b: str, fraction_b: float) -> str:
    t = max(0.0, min(1.0, float(fraction_b)))
    rgb = (1.0 - t) * _hex_to_rgb255(hex_a) + t * _hex_to_rgb255(hex_b)
    return _rgb255_to_hex(rgb)


def _lighten(hex_color: str, fraction_white: float) -> str:
    return _mix_hex(hex_color, "#FFFFFF", fraction_white)


def _darken(hex_color: str, fraction_black: float) -> str:
    return _mix_hex(hex_color, "#000000", fraction_black)


def _load_image_pixels(image_path: Path) -> np.ndarray:
    with Image.open(image_path) as img:
        img = img.convert("RGBA")
        if max(img.size) > MAX_ANALYSIS_SIDE:
            scale = MAX_ANALYSIS_SIDE / float(max(img.size))
            new_size = (
                max(1, int(round(img.width * scale))),
                max(1, int(round(img.height * scale))),
            )
            img = img.resize(new_size, Image.Resampling.LANCZOS)
        arr = np.asarray(img, dtype=np.uint8)
    opaque = arr[..., 3] >= 128
    rgb = arr[..., :3].reshape(-1, 3)
    mask = opaque.reshape(-1)
    return rgb[mask]


def _chromatic_pixel_mask(rgb255: np.ndarray) -> np.ndarray:
    rgb01 = rgb255.astype(float) / 255.0
    h, s, v = _rgb01_to_hsv(rgb01)
    maxc = np.max(rgb01, axis=1)
    minc = np.min(rgb01, axis=1)
    near_white = (minc >= 0.90) | ((v >= 0.94) & (s <= 0.16))
    near_black = maxc <= 0.12
    near_grey = s <= 0.10
    neon = (s > 0.90) & (v > 0.92)
    return ~(near_white | near_black | near_grey | neon)


def _quantize_pixels(rgb255: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    mask = _chromatic_pixel_mask(rgb255)
    chroma = rgb255[mask]
    if chroma.size == 0:
        return np.empty((0, 3), dtype=float), np.empty((0,), dtype=float)
    if len(chroma) > MAX_PIXELS:
        step = int(math.ceil(len(chroma) / float(MAX_PIXELS)))
        chroma = chroma[::step]
    step = float(QUANTIZATION_STEP)
    quantized_keys = np.floor(chroma.astype(float) / step).astype(np.int16)
    unique_keys, inverse, counts = np.unique(quantized_keys, axis=0, return_inverse=True, return_counts=True)
    del unique_keys
    sums = np.zeros((len(counts), 3), dtype=float)
    np.add.at(sums, inverse, chroma.astype(float))
    bin_means = sums / counts[:, None].astype(float)
    order = np.argsort(-counts, kind="stable")
    if len(order) > MAX_BINS:
        order = order[:MAX_BINS]
    return bin_means[order].astype(float), counts[order].astype(float)


def _weighted_kmeans(points: np.ndarray, weights: np.ndarray, n_clusters: int, iterations: int = 35) -> tuple[np.ndarray, np.ndarray]:
    if len(points) == 0:
        return np.empty((0, 3)), np.empty((0,))
    k = max(1, min(int(n_clusters), len(points)))
    centers = np.empty((k, 3), dtype=float)
    chosen: list[int] = [int(np.argmax(weights))]
    centers[0] = points[chosen[0]]
    min_dist = np.sum((points - centers[0]) ** 2, axis=1)
    weight_scale = (weights / max(float(np.max(weights)), 1.0)) ** 0.20
    while len(chosen) < k:
        scores = min_dist * weight_scale
        scores[chosen] = -1.0
        idx = int(np.argmax(scores))
        chosen.append(idx)
        centers[len(chosen) - 1] = points[idx]
        min_dist = np.minimum(min_dist, np.sum((points - centers[len(chosen) - 1]) ** 2, axis=1))

    for _ in range(iterations):
        distances = np.sum((points[:, None, :] - centers[None, :, :]) ** 2, axis=2)
        assign = np.argmin(distances, axis=1)
        new_centers = centers.copy()
        for cluster_idx in range(k):
            members = assign == cluster_idx
            if np.any(members):
                w = weights[members]
                new_centers[cluster_idx] = np.sum(points[members] * w[:, None], axis=0) / np.sum(w)
        shift = float(np.max(np.sqrt(np.sum((new_centers - centers) ** 2, axis=1))))
        centers = new_centers
        if shift < 0.05:
            break

    distances = np.sum((points[:, None, :] - centers[None, :, :]) ** 2, axis=2)
    assign = np.argmin(distances, axis=1)
    cluster_weights = np.zeros(k, dtype=float)
    for cluster_idx in range(k):
        cluster_weights[cluster_idx] = float(np.sum(weights[assign == cluster_idx]))
    order = np.argsort(-cluster_weights, kind="stable")
    return centers[order], cluster_weights[order]


def _candidate_colors(centers: np.ndarray, weights: np.ndarray, palettes_lib) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    seen: set[str] = set()
    max_weight = max(float(np.max(weights)), 1.0) if len(weights) else 1.0
    for center, weight in zip(centers, weights):
        rgb01 = np.asarray(center, dtype=float).reshape(1, 3) / 255.0
        _, s_arr, v_arr = _rgb01_to_hsv(rgb01)
        saturation = float(s_arr[0])
        value = float(v_arr[0])
        if saturation <= 0.10 or value <= 0.12 or value >= 0.97:
            continue
        if saturation > 0.90 and value > 0.92:
            continue
        hex_color = _rgb255_to_hex(center)
        if hex_color in seen:
            continue
        banned, _ = palettes_lib.is_banned_neon_hex(hex_color)
        if banned:
            continue
        seen.add(hex_color)
        candidates.append(
            {
                "hex": hex_color,
                "weight": float(weight),
                "weight_fraction": float(weight) / max_weight,
            }
        )
    return candidates


def _greedy_select_colors(
    candidates: list[dict[str, Any]],
    n_colors: int,
    palettes_lib,
    tokens: dict[str, Any],
) -> list[str]:
    if not candidates:
        return []
    selected: list[str] = []
    selected_weights: list[float] = []
    for candidate in candidates:
        if not palettes_lib.validate_palette_colors([candidate["hex"]], tokens=tokens):
            selected.append(candidate["hex"])
            selected_weights.append(float(candidate["weight"]))
            break
    if not selected:
        return []

    target = max(3, int(n_colors))
    while len(selected) < min(target, len(candidates)):
        best_hex: str | None = None
        best_key: tuple[float, float] | None = None
        for candidate in candidates:
            hex_color = candidate["hex"]
            if hex_color in selected:
                continue
            trial = selected + [hex_color]
            if palettes_lib.validate_palette_colors(trial, tokens=tokens):
                continue
            min_delta = min(palettes_lib.delta_e_2000(prev, hex_color) for prev in selected)
            weight_score = math.log1p(float(candidate["weight"])) / math.log1p(max(selected_weights[0], 1.0))
            key = (float(min_delta), float(weight_score))
            if best_key is None or key > best_key:
                best_key = key
                best_hex = hex_color
        if best_hex is None:
            break
        selected.append(best_hex)
        selected_weights.append(float(next(c["weight"] for c in candidates if c["hex"] == best_hex)))
    return selected


def _min_pairwise_delta(colors: list[str], palettes_lib) -> float:
    values: list[float] = []
    for i in range(len(colors)):
        for j in range(i + 1, len(colors)):
            values.append(float(palettes_lib.delta_e_2000(colors[i], colors[j])))
    return min(values) if values else 0.0


def _hue_degrees(hex_color: str) -> float:
    rgb = _hex_to_rgb255(hex_color).reshape(1, 3) / 255.0
    h, _, _ = _rgb01_to_hsv(rgb)
    return float(h[0]) * 360.0


def _pick_semantic_hue(colors: list[str], hue_ranges: list[tuple[float, float]], fallback_index: int) -> str:
    for lo, hi in hue_ranges:
        for color in colors:
            hue = _hue_degrees(color)
            if lo <= hi:
                match = lo <= hue <= hi
            else:
                match = hue >= lo or hue <= hi
            if match:
                return color
    return colors[min(fallback_index, len(colors) - 1)]


def _ensure_white_contrast(hex_color: str, palettes_lib, min_contrast: float = 2.4) -> str:
    """Darken an overly pale tint fill gently until readable as foreground ink/curve on white."""
    cur = hex_color
    for step in range(1, 14):
        if palettes_lib.contrast_ratio(cur, "#FFFFFF") >= min_contrast:
            return cur
        cur = _darken(hex_color, min(0.55, 0.05 * step))
    return cur


def _synthesize_palette(discrete: list[str], name: str, palettes_lib) -> dict[str, Any]:
    # Choose the strongest foreground-readable hue as primary highlight rather than a pale box fill
    ranked = sorted(
        discrete,
        key=lambda c: palettes_lib.contrast_ratio(c, "#FFFFFF"),
        reverse=True,
    )
    primary = _ensure_white_contrast(ranked[0], palettes_lib, min_contrast=3.0)
    secondary = _ensure_white_contrast(ranked[1] if len(ranked) > 1 else ranked[0], palettes_lib, min_contrast=2.6)
    alert_raw = _pick_semantic_hue(discrete, [(330.0, 360.0), (0.0, 55.0)], 1)
    positive_raw = _pick_semantic_hue(discrete, [(85.0, 200.0)], 0)
    alert = _ensure_white_contrast(_darken(alert_raw, 0.08), palettes_lib, min_contrast=3.0)
    positive = _ensure_white_contrast(_darken(positive_raw, 0.04), palettes_lib, min_contrast=2.8)
    semantic = {
        "highlight": primary,
        "alert": alert,
        "positive": positive,
        "baseline": "#7F8A94",
        "gap_fill": _lighten(primary, 0.82),
        "window_fill": _lighten(primary, 0.88),
        "trough": "#F4F6F8",
        "warm_trough": "#F7F5F2",
        "grid": "#E6EAEE",
        "rule": "#CBD3DC",
        "muted_ink": "#5C6773",
        "ink": "#1A1F24",
    }
    return {
        "label": f"Dynamic journal-extracted editorial palette ({name})",
        "discrete": discrete,
        "pastel": [_lighten(color, 0.52) for color in discrete],
        "sequential": [
            _lighten(primary, 0.88),
            _lighten(primary, 0.68),
            _lighten(primary, 0.34),
            primary,
            _darken(primary, 0.32),
        ],
        "diverging": [
            _darken(primary, 0.16),
            _lighten(primary, 0.42),
            "#F8F9FA",
            _lighten(secondary, 0.42),
            _darken(secondary, 0.16),
        ],
        "semantic": semantic,
        "wcag_text_on_discrete": {color: palettes_lib.wcag_auto_text_color(color) for color in discrete},
    }


def extract_palette(image_path: Path, out_path: Path, n_colors: int, name: str) -> dict[str, Any]:
    palettes_lib = _load_palette_library()
    tokens = palettes_lib.load_tokens()
    pixels = _load_image_pixels(image_path)
    points, weights = _quantize_pixels(pixels)
    if len(points) < 3:
        raise ValueError("fewer than 3 compliant muted chromatic pixel families found after background/neon filtering")

    n_clusters = min(len(points), max(12, int(n_colors) * 3))
    centers, cluster_weights = _weighted_kmeans(points, weights, n_clusters)
    candidates = _candidate_colors(centers, cluster_weights, palettes_lib)
    # Prefer foreground-legible editorial hues (contrast >= 1.85 against white) over pale schematic box backgrounds
    legible = [c for c in candidates if palettes_lib.contrast_ratio(c["hex"], "#FFFFFF") >= 1.85]
    pool_base = legible if len(legible) >= 3 else candidates
    significant_pool = [candidate for candidate in pool_base if float(candidate["weight_fraction"]) >= 0.08]
    dominant_pool = significant_pool if len(significant_pool) >= 3 else pool_base[: max(8, int(n_colors) + 2)]
    selected = _greedy_select_colors(dominant_pool, int(n_colors), palettes_lib, tokens)
    if len(selected) < 3:
        raise ValueError(
            f"fewer than 3 compliant muted editorial hues could be selected (selected {len(selected)}); "
            "source image is too monochromatic, grey, dark, or neon"
        )
    gate_errors = palettes_lib.validate_palette_colors(selected, tokens=tokens)
    if gate_errors:
        raise ValueError("selected palette failed medfig-medai4s color gates: " + "; ".join(gate_errors))

    palette = _synthesize_palette(selected, name, palettes_lib)
    min_delta = _min_pairwise_delta(selected, palettes_lib)
    image_hash = hashlib.sha256(image_path.read_bytes()).hexdigest()
    result = {
        "schema_version": 1,
        "palette_name": name,
        "source_image": str(image_path),
        "source_image_sha256": image_hash,
        "gate_passed": True,
        "min_delta_e00": round(min_delta, 6),
        "extraction": {
            "method": "deterministic quantized weighted k-means + greedy maximum-minimum CIEDE2000 selection",
            "requested_n_colors": int(n_colors),
            "selected_n_colors": len(selected),
            "chromatic_pixel_families": int(len(points)),
            "cluster_count": int(len(centers)),
        },
        "palette": palette,
        "wcag_text_on_discrete": palette["wcag_text_on_discrete"],
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return result


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Extract a gated muted editorial palette from a journal benchmark PNG.")
    parser.add_argument("--image", required=True, help="Path to benchmark figure PNG")
    parser.add_argument("--out", required=True, help="Output custom_palette.json path")
    parser.add_argument("--n-colors", type=int, default=6, help="Number of categorical hues to request (default: 6)")
    parser.add_argument("--name", default="custom_editorial", help="Custom palette name (default: custom_editorial)")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.n_colors < 3:
        print("extract_journal_palette: error: --n-colors must be at least 3", file=sys.stderr)
        return 1
    image_path = Path(args.image)
    out_path = Path(args.out)
    try:
        result = extract_palette(image_path, out_path, args.n_colors, args.name)
    except Exception as exc:
        print(f"extract_journal_palette: error: {exc}", file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                "out": str(out_path),
                "palette_name": result["palette_name"],
                "n_colors": len(result["palette"]["discrete"]),
                "min_delta_e00": result["min_delta_e00"],
                "gate_passed": result["gate_passed"],
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
