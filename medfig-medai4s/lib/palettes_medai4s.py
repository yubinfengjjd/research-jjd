"""Editorial palette loader, exact CIEDE2000 perceptual separability, WCAG contrast, and neon-color guard.

Standard-library only. Consumes ``tokens/editorial_palettes.json`` as single source of truth.
"""
from __future__ import annotations

import colorsys
import json
import math
import re
from pathlib import Path
from typing import Any

HEX_RE = re.compile(r"^#(?:[0-9A-Fa-f]{6}|[0-9A-Fa-f]{3})$")


def default_tokens_path() -> Path:
    return Path(__file__).resolve().parent.parent / "tokens" / "editorial_palettes.json"


def load_tokens(tokens_path: str | Path | None = None) -> dict[str, Any]:
    path = Path(tokens_path) if tokens_path is not None else default_tokens_path()
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def list_palettes(tokens_path: str | Path | None = None) -> list[str]:
    return sorted(load_tokens(tokens_path)["palettes"].keys())


def get_palette(name: str, tokens_path: str | Path | None = None) -> dict[str, Any]:
    palettes = load_tokens(tokens_path)["palettes"]
    if name not in palettes:
        valid = ", ".join(sorted(palettes.keys()))
        raise KeyError(f"Unknown editorial palette '{name}'. Valid palettes: {valid}")
    return palettes[name]


def resolve_palette(
    palette: str | Path | dict[str, Any],
    tokens_path: str | Path | None = None,
) -> dict[str, Any]:
    """Resolve a built-in palette name, a custom_palette.json path, or an inline palette dict."""
    if isinstance(palette, dict):
        if "palette" in palette and isinstance(palette["palette"], dict):
            return palette["palette"]
        return palette
    p_str = str(palette)
    p_path = Path(p_str)
    if p_path.suffix.lower() == ".json" and p_path.exists():
        with p_path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        if "palette" in data and isinstance(data["palette"], dict):
            return data["palette"]
        if "palettes" in data and isinstance(data["palettes"], dict):
            first_key = next(iter(data["palettes"]))
            return data["palettes"][first_key]
        return data
    return get_palette(p_str, tokens_path=tokens_path)


def normalize_hex(hex_color: str) -> str:
    if not isinstance(hex_color, str):
        raise ValueError(f"Expected hex color string, got {type(hex_color).__name__}")
    s = hex_color.strip()
    if not HEX_RE.match(s):
        raise ValueError(f"Invalid hex color: {hex_color!r}")
    if len(s) == 4:
        s = "#" + "".join(ch * 2 for ch in s[1:])
    return s.upper()


def hex_to_rgb01(hex_color: str) -> tuple[float, float, float]:
    h = normalize_hex(hex_color)[1:]
    return tuple(int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4))  # type: ignore[return-value]


def relative_luminance(hex_color: str) -> float:
    r, g, b = hex_to_rgb01(hex_color)

    def _lin(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def contrast_ratio(hex_a: str, hex_b: str) -> float:
    la = relative_luminance(hex_a)
    lb = relative_luminance(hex_b)
    hi, lo = (la, lb) if la >= lb else (lb, la)
    return (hi + 0.05) / (lo + 0.05)


def wcag_auto_text_color(
    bg_hex: str,
    dark_ink: str = "#1A1F24",
    light_ink: str = "#FFFFFF",
) -> str:
    """Pick dark_ink or light_ink maximizing WCAG 2.1 contrast ratio against bg_hex."""
    c_dark = contrast_ratio(bg_hex, dark_ink)
    c_light = contrast_ratio(bg_hex, light_ink)
    return light_ink if c_light > c_dark else dark_ink


def hex_to_lab(hex_color: str) -> tuple[float, float, float]:
    """Convert sRGB hex color to CIE L*a*b* (D65/2-deg illuminant)."""
    r, g, b = hex_to_rgb01(hex_color)

    def _inv_gamma(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    rl, gl, bl = _inv_gamma(r), _inv_gamma(g), _inv_gamma(b)
    x = (rl * 0.4124564 + gl * 0.3575761 + bl * 0.1804375) / 0.95047
    y = (rl * 0.2126729 + gl * 0.7151522 + bl * 0.0721750) / 1.00000
    z = (rl * 0.0193339 + gl * 0.1191920 + bl * 0.9503041) / 1.08883

    eps = 216.0 / 24389.0
    kappa = 24389.0 / 27.0

    def _f(t: float) -> float:
        return t ** (1.0 / 3.0) if t > eps else (kappa * t + 16.0) / 116.0

    fx, fy, fz = _f(x), _f(y), _f(z)
    return (116.0 * fy - 16.0, 500.0 * (fx - fy), 200.0 * (fy - fz))


def delta_e_2000(hex_a: str, hex_b: str) -> float:
    """Exact CIEDE2000 perceptual color difference (Sharma et al., 2005)."""
    L1, a1, b1 = hex_to_lab(hex_a)
    L2, a2, b2 = hex_to_lab(hex_b)

    C1 = math.hypot(a1, b1)
    C2 = math.hypot(a2, b2)
    C_bar = 0.5 * (C1 + C2)
    C_bar7 = C_bar ** 7
    G = 0.5 * (1.0 - math.sqrt(C_bar7 / (C_bar7 + 25.0 ** 7)))

    a1p = (1.0 + G) * a1
    a2p = (1.0 + G) * a2
    C1p = math.hypot(a1p, b1)
    C2p = math.hypot(a2p, b2)

    def _hp(ap: float, bp: float) -> float:
        if abs(ap) < 1e-12 and abs(bp) < 1e-12:
            return 0.0
        ang = math.degrees(math.atan2(bp, ap))
        return ang + 360.0 if ang < 0.0 else ang

    h1p = _hp(a1p, b1)
    h2p = _hp(a2p, b2)

    dLp = L2 - L1
    dCp = C2p - C1p
    if C1p * C2p == 0.0:
        dhp = 0.0
    else:
        diff = h2p - h1p
        if abs(diff) <= 180.0:
            dhp = diff
        elif diff > 180.0:
            dhp = diff - 360.0
        else:
            dhp = diff + 360.0
    dHp = 2.0 * math.sqrt(C1p * C2p) * math.sin(math.radians(dhp / 2.0))

    L_barp = 0.5 * (L1 + L2)
    C_barp = 0.5 * (C1p + C2p)
    if C1p * C2p == 0.0:
        h_barp = h1p + h2p
    else:
        if abs(h1p - h2p) <= 180.0:
            h_barp = 0.5 * (h1p + h2p)
        elif (h1p + h2p) < 360.0:
            h_barp = 0.5 * (h1p + h2p + 360.0)
        else:
            h_barp = 0.5 * (h1p + h2p - 360.0)

    T = (
        1.0
        - 0.17 * math.cos(math.radians(h_barp - 30.0))
        + 0.24 * math.cos(math.radians(2.0 * h_barp))
        + 0.32 * math.cos(math.radians(3.0 * h_barp + 6.0))
        - 0.20 * math.cos(math.radians(4.0 * h_barp - 63.0))
    )
    d_theta = 30.0 * math.exp(-(((h_barp - 275.0) / 25.0) ** 2))
    C_barp7 = C_barp ** 7
    R_C = 2.0 * math.sqrt(C_barp7 / (C_barp7 + 25.0 ** 7))
    S_L = 1.0 + (0.015 * ((L_barp - 50.0) ** 2)) / math.sqrt(20.0 + ((L_barp - 50.0) ** 2))
    S_C = 1.0 + 0.045 * C_barp
    S_H = 1.0 + 0.015 * C_barp * T
    R_T = -math.sin(math.radians(2.0 * d_theta)) * R_C

    term_L = dLp / S_L
    term_C = dCp / S_C
    term_H = dHp / S_H
    return math.sqrt(term_L ** 2 + term_C ** 2 + term_H ** 2 + R_T * term_C * term_H)


def is_banned_neon_hex(hex_color: str, tokens: dict[str, Any] | None = None) -> tuple[bool, str]:
    """Return (is_banned, reason) under color_gates policy."""
    norm = normalize_hex(hex_color)
    tok = tokens or load_tokens()
    cfg = tok.get("color_gates") or tok.get("banned_colors") or {}
    exact_list = cfg.get("exact_banned_hex") or cfg.get("exact_hex") or []
    exact = {normalize_hex(x) for x in exact_list}
    if norm in exact:
        return True, f"Color {norm} is in exact banned neon list"
    r, g, b = hex_to_rgb01(norm)
    _, s, v = colorsys.rgb_to_hsv(r, g, b)
    max_s = float(cfg.get("max_neon_hsv_saturation", 0.90))
    max_v = float(cfg.get("max_neon_hsv_value", 0.92))
    if s > max_s and v > max_v:
        return (
            True,
            f"Color {norm} exceeds editorial saturation/value ceiling "
            f"(HSV S={s:.2f} > {max_s:.2f}, V={v:.2f} > {max_v:.2f})",
        )
    return False, ""


def _is_pure_red_or_green(hex_color: str) -> str:
    """Detect high-chroma pure traffic-light red or green for categorical red-green pair gating."""
    r, g, b = hex_to_rgb01(hex_color)
    h, s, v = colorsys.rgb_to_hsv(r, g, b)
    h_deg = h * 360.0
    if s >= 0.65 and v >= 0.55:
        if h_deg <= 14.0 or h_deg >= 346.0:
            return "red"
        if 95.0 <= h_deg <= 145.0:
            return "green"
    return ""


def validate_palette_colors(
    discrete_hexes: list[str],
    *,
    tokens: dict[str, Any] | None = None,
    allow_red_green_directional: bool = False,
) -> list[str]:
    """Validate a categorical discrete color list against anti-neon, ΔE00 >= 12, and red-green gates."""
    tok = tokens or load_tokens()
    cfg = tok.get("color_gates") or {}
    min_de = float(cfg.get("min_categorical_delta_e00", 12.0))
    forbid_rg = bool(cfg.get("forbid_categorical_pure_red_green_pair", True))
    errors: list[str] = []
    normed: list[str] = []
    for raw in discrete_hexes:
        try:
            hx = normalize_hex(raw)
        except ValueError as exc:
            errors.append(str(exc))
            continue
        banned, reason = is_banned_neon_hex(hx, tok)
        if banned:
            errors.append(reason)
        normed.append(hx)

    for i in range(len(normed)):
        for j in range(i + 1, len(normed)):
            de = delta_e_2000(normed[i], normed[j])
            if de < min_de:
                errors.append(
                    f"Perceptual separation too low between {normed[i]} and {normed[j]}: "
                    f"DeltaE00={de:.2f} < {min_de:.1f}"
                )

    if forbid_rg and not allow_red_green_directional:
        tags = {_is_pure_red_or_green(hx) for hx in normed}
        if "red" in tags and "green" in tags:
            errors.append(
                "Pure red-green pair detected in categorical discrete palette; "
                "reserve red/green opposition strictly for signed diverging semantics."
            )
    return errors
