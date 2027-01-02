"""medfig-medai4s: Python Matplotlib Editorial Theme & Dual-Stack Palette Loader.

Synchronized with tokens/editorial_palettes.json and lib/theme_medai4s.R so
R-rendered and Python-rendered standalone vector PDFs share identical Arial
typography, true U+2212 minus signs, 3-tier stroke hierarchy, and editorial color tokens.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import matplotlib as mpl
if not os.environ.get("MPLBACKEND"):
    mpl.use("Agg")
import matplotlib.pyplot as plt

from palettes_medai4s import (
    load_tokens,
    resolve_palette,
    wcag_auto_text_color,
)

UNICODE_MINUS = "\u2212"


def format_minus(value: Any, digits: int | None = None) -> str:
    """Format numeric or string label with true Unicode minus (U+2212)."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        text = f"{value:.{digits}f}" if digits is not None else str(value)
    else:
        text = str(value)
    if text.startswith("-"):
        return UNICODE_MINUS + text[1:]
    return text.replace(" -", f" {UNICODE_MINUS}").replace("(-", f"({UNICODE_MINUS}")


def optical_scale(canvas_width_in: float = 7.2, ref_width_in: float = 7.2) -> float:
    return max(0.88, min(1.22, float(canvas_width_in) / float(ref_width_in)))


def load_editorial_palette(
    palette: str | Path | dict[str, Any] = "nature_clinical_slate",
    tokens_path: str | Path | None = None,
) -> dict[str, Any]:
    """Load built-in or custom_palette.json with guaranteed fallback semantic keys."""
    tokens = load_tokens(tokens_path)
    fallback = tokens["palettes"]["nature_clinical_slate"]
    pal = dict(resolve_palette(palette, tokens_path=tokens_path))
    for k in ("discrete", "pastel", "sequential", "diverging"):
        if not pal.get(k):
            pal[k] = list(fallback[k])
    sem = dict(fallback["semantic"])
    if isinstance(pal.get("semantic"), dict):
        sem.update(pal["semantic"])
    pal["semantic"] = sem
    pal["typography"] = tokens["typography"]
    pal["strokes"] = tokens["strokes"]
    return pal


def apply_medai4s_style(
    palette: str | Path | dict[str, Any] = "nature_clinical_slate",
    canvas_width_in: float = 7.2,
    tokens_path: str | Path | None = None,
) -> dict[str, Any]:
    """Configure Matplotlib rcParams for crisp Nature/NatMed vector PDF output."""
    pal = load_editorial_palette(palette, tokens_path=tokens_path)
    ty = pal["typography"]
    st = pal["strokes"]
    sem = pal["semantic"]
    sc = optical_scale(canvas_width_in, ty.get("scale_reference_width_in", 7.2))

    mpl.rcParams.update(
        {
            # TrueType vector text (Type 42) without subset outline corruption
            "pdf.fonttype": 42,
            "ps.fonttype": 42,
            "svg.fonttype": "none",
            "font.family": "sans-serif",
            "font.sans-serif": [ty.get("family_sans", "Arial"), "Helvetica", "DejaVu Sans"],
            "axes.unicode_minus": True,
            "figure.facecolor": "#FFFFFF",
            "axes.facecolor": "#FFFFFF",
            "savefig.facecolor": "#FFFFFF",
            "savefig.edgecolor": "none",
            "text.color": sem["ink"],
            "axes.labelcolor": sem["ink"],
            "xtick.color": sem["ink"],
            "ytick.color": sem["ink"],
            "axes.edgecolor": sem["ink"],
            "axes.linewidth": float(st["axis_line_pt"]),
            "xtick.major.width": float(st["tick_line_pt"]),
            "ytick.major.width": float(st["tick_line_pt"]),
            "xtick.major.size": float(st["tick_length_pt"]),
            "ytick.major.size": float(st["tick_length_pt"]),
            "axes.titlesize": float(ty["panel_title_pt"]) * sc,
            "axes.titleweight": "bold",
            "axes.labelsize": float(ty["axis_title_pt"]) * sc,
            "xtick.labelsize": float(ty["axis_text_pt"]) * sc,
            "ytick.labelsize": float(ty["axis_text_pt"]) * sc,
            "legend.fontsize": float(ty["legend_text_pt"]) * sc,
            "legend.title_fontsize": float(ty["legend_title_pt"]) * sc,
            "legend.frameon": False,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "grid.color": sem["grid"],
            "grid.linewidth": float(st["grid_major_pt"]),
            "lines.linewidth": float(st["curve_primary_pt"]),
        }
    )
    return pal


def style_axes_clean(
    ax: plt.Axes,
    pal: dict[str, Any],
    *,
    grid: str = "none",
    box: bool = False,
) -> plt.Axes:
    """Apply consistent spines, grid hairlines, and tick styling to an Axes."""
    sem = pal["semantic"]
    st = pal["strokes"]
    for side in ("top", "right", "bottom", "left"):
        sp = ax.spines[side]
        if box:
            sp.set_visible(True)
            sp.set_edgecolor(sem["rule"] if side in ("top", "right") else sem["ink"])
            sp.set_linewidth(float(st["frame_box_pt"]))
        else:
            sp.set_visible(side in ("bottom", "left"))
            sp.set_edgecolor(sem["ink"])
            sp.set_linewidth(float(st["axis_line_pt"]))
    ax.set_axisbelow(True)
    if grid == "y":
        ax.grid(axis="y", color=sem["grid"], linewidth=float(st["grid_major_pt"]))
        ax.grid(axis="x", visible=False)
    elif grid == "x":
        ax.grid(axis="x", color=sem["grid"], linewidth=float(st["grid_major_pt"]))
        ax.grid(axis="y", visible=False)
    elif grid == "xy":
        ax.grid(axis="both", color=sem["grid"], linewidth=float(st["grid_major_pt"]))
    else:
        ax.grid(False)
    ax.tick_params(
        which="major",
        direction="out",
        length=float(st["tick_length_pt"]),
        width=float(st["tick_line_pt"]),
        colors=sem["ink"],
    )
    return ax


def save_panel_pdf_py(
    fig: plt.Figure,
    path: str | Path,
    *,
    dpi: int = 600,
    close: bool = True,
) -> Path:
    """Save standalone exact-inch vector PDF (zero bbox distortion for 1.000000 imposition)."""
    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(
        out_path,
        format="pdf",
        dpi=dpi,
        facecolor="#FFFFFF",
        edgecolor="none",
        bbox_inches=None,
    )
    if close:
        plt.close(fig)
    return out_path.resolve()


__all__ = [
    "UNICODE_MINUS",
    "apply_medai4s_style",
    "format_minus",
    "load_editorial_palette",
    "optical_scale",
    "save_panel_pdf_py",
    "style_axes_clean",
    "wcag_auto_text_color",
]
