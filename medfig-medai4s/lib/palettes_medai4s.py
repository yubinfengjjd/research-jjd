"""Lightweight editorial palette loader, WCAG contrast calculator, and neon-color guard.

Standard-library only. Consumes ``tokens/editorial_palettes.json`` as the single source of truth.
"""
from __future__ import annotations

import colorsys
import json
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


def is_banned_neon_hex(hex_color: str, tokens: dict[str, Any] | None = None) -> tuple[bool, str]:
    """Return (is_banned, reason) according to editorial_palettes.json banned_colors policy."""
    norm = normalize_hex(hex_color)
    cfg = (tokens or load_tokens()).get("banned_colors", {})
    exact = {normalize_hex(x) for x in cfg.get("exact_hex", [])}
    if norm in exact:
        return True, f"Color {norm} is in banned_colors.exact_hex"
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
