"""medfig-medai4s: Python Native-Strength Composable Lego Primitives (Primitives 5-6 + Focused Single).

Strict compute-plot separation: every primitive plots only precomputed tidy DataFrames
and exports exact-inch standalone vector PDFs ready for PyMuPDF 1.000000 imposition.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import matplotlib.colors as mcolors
import matplotlib.gridspec as gridspec
import matplotlib.patches as mpatches
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from theme_medai4s import (
    apply_medai4s_style,
    format_minus,
    optical_scale,
    save_panel_pdf_py,
    style_axes_clean,
)


def _editorial_cmap(hex_list: list[str], name: str = "medai4s_cmap") -> mcolors.LinearSegmentedColormap:
    return mcolors.LinearSegmentedColormap.from_list(name, hex_list, N=256)


def _pack_beeswarm_offsets(
    x_vals: np.ndarray,
    x_span: float,
    max_half_height: float = 0.28,
    dx_tol_frac: float = 0.022,
    step_y: float = 0.048,
) -> np.ndarray:
    """Deterministic symmetric circle-packing y-offsets (zero random jitter overlap)."""
    n = len(x_vals)
    if n == 0:
        return np.array([], dtype=float)
    order = np.argsort(x_vals, kind="mergesort")
    dx_tol = max(x_span * dx_tol_frac, 1e-9)
    placed_x: list[float] = []
    placed_y: list[float] = []
    offsets = np.zeros(n, dtype=float)

    # Candidate y offsets radiating outward symmetrically from 0
    max_steps = max(1, int(max_half_height / step_y))
    candidates = [0.0]
    for k in range(1, max_steps + 1):
        candidates.extend([k * step_y, -k * step_y])

    for idx in order:
        xv = float(x_vals[idx])
        best_y = 0.0
        found = False
        for cy in candidates:
            collide = False
            for px, py in zip(placed_x, placed_y):
                if abs(xv - px) < dx_tol and abs(cy - py) < (step_y * 0.92):
                    collide = True
                    break
            if not collide:
                best_y = cy
                found = True
                break
        if not found:
            # Deterministic soft clamp if density saturates
            best_y = float(((len(placed_x) % 2) * 2 - 1) * max_half_height * 0.92)
        placed_x.append(xv)
        placed_y.append(best_y)
        offsets[idx] = best_y
    return offsets


# =============================================================================
# PRIMITIVE 5: plot_coaxial_bar_beeswarm_window()
# Coaxial mean-effect bars + continuous value-colored sample beeswarm scatter
# + optional companion nonlinear physiological curve with shaded threshold window.
# =============================================================================

def plot_coaxial_bar_beeswarm_window(
    summary_df: pd.DataFrame,
    samples_df: pd.DataFrame,
    *,
    feature_col: str = "feature",
    bar_col: str = "mean_abs_effect",
    sample_effect_col: str = "effect",
    sample_value_col: str = "feature_z",
    inflection_df: pd.DataFrame | None = None,
    inflection_x_col: str = "x",
    inflection_y_col: str = "y",
    inflection_lo_col: str = "y_lo",
    inflection_hi_col: str = "y_hi",
    threshold_window: tuple[float, float] | None = None,
    threshold_label: str = "Clinical inflection window",
    x_title_left: str = "Feature attribution (SHAP / effect)",
    x_title_right: str = "Physiological predictor",
    y_title_right: str = "Partial effect (log-odds)",
    colorbar_label: str = "Feature z-score",
    panel_title_left: str | None = None,
    panel_title_right: str | None = None,
    palette: str | Path | dict[str, Any] = "nature_clinical_slate",
    figsize: tuple[float, float] | None = None,
    out_pdf: str | Path | None = None,
) -> tuple[plt.Figure, dict[str, plt.Axes]]:
    """Render coaxial bar + colored beeswarm (+ optional nonlinear threshold window)."""
    has_right = inflection_df is not None and len(inflection_df) > 0
    if figsize is None:
        figsize = (6.8, 3.1) if has_right else (4.2, 3.1)

    pal = apply_medai4s_style(palette, canvas_width_in=figsize[0])
    sem = pal["semantic"]
    st = pal["strokes"]
    ty = pal["typography"]
    sc = optical_scale(figsize[0], ty.get("scale_reference_width_in", 7.2))

    # Order features top-to-bottom by bar magnitude (preserving caller order if categorical)
    sdf = summary_df.copy().reset_index(drop=True)
    if not isinstance(sdf[feature_col].dtype, pd.CategoricalDtype):
        sdf = sdf.sort_values(bar_col, ascending=False).reset_index(drop=True)
    features = list(sdf[feature_col].astype(str))
    n_feat = len(features)
    y_pos = {f: (n_feat - 1 - i) for i, f in enumerate(features)}

    max_feat_len = max((len(f) for f in features), default=12)
    left_margin = min(0.36, max(0.22, 0.10 + max_feat_len * 0.0056))
    fig = plt.figure(figsize=figsize, facecolor="#FFFFFF")
    if has_right:
        gs = gridspec.GridSpec(
            1,
            4,
            figure=fig,
            width_ratios=[1.42, 0.055, 0.48, 1.15],
            wspace=0.06,
            left=left_margin,
            right=0.97,
            top=0.86,
            bottom=0.17,
        )
        ax_left = fig.add_subplot(gs[0, 0])
        cax = fig.add_subplot(gs[0, 1])
        ax_right = fig.add_subplot(gs[0, 3])
    else:
        gs = gridspec.GridSpec(
            1,
            2,
            figure=fig,
            width_ratios=[1.0, 0.055],
            wspace=0.06,
            left=min(0.42, left_margin + 0.08),
            right=0.87,
            top=0.87,
            bottom=0.17,
        )
        ax_left = fig.add_subplot(gs[0, 0])
        cax = fig.add_subplot(gs[0, 1])
        ax_right = None

    # Alternating subtle row troughs
    eff_all = samples_df[sample_effect_col].to_numpy(dtype=float)
    bar_all = sdf[bar_col].to_numpy(dtype=float)
    x_min = min(float(np.nanmin(eff_all)), float(np.nanmin(bar_all)), 0.0)
    x_max = max(float(np.nanmax(eff_all)), float(np.nanmax(bar_all)), 0.0)
    x_span = max(x_max - x_min, 1e-6)
    xlim_l = (x_min - 0.08 * x_span, x_max + 0.14 * x_span)

    for i, feat in enumerate(features):
        yi = y_pos[feat]
        if i % 2 == 1:
            ax_left.axhspan(yi - 0.46, yi + 0.46, facecolor=sem["trough"], edgecolor="none", zorder=0)

    # Layer 1: Coaxial horizontal mean-effect bars (soft pastel fill + crisp edge)
    bar_fill = pal["pastel"][0]
    bar_edge = pal["discrete"][0]
    ax_left.barh(
        [y_pos[f] for f in features],
        sdf[bar_col].to_numpy(dtype=float),
        height=0.52,
        color=bar_fill,
        edgecolor=bar_edge,
        linewidth=float(st["tile_border_pt"]),
        alpha=0.55,
        zorder=2,
    )
    ax_left.axvline(0.0, color=sem["rule"], linewidth=float(st["reference_dashed_pt"]), linestyle="--", zorder=1)

    # Layer 2: Value-colored deterministic sample beeswarm (honest sparse dot strip if n < 10)
    cmap = _editorial_cmap(pal["diverging"], "medai4s_div")
    v_abs = float(np.nanpercentile(np.abs(samples_df[sample_value_col].to_numpy(dtype=float)), 98))
    v_abs = max(v_abs, 1e-6)
    norm = mcolors.Normalize(vmin=-v_abs, vmax=v_abs)

    sc_handle = None
    for feat in features:
        sub = samples_df[samples_df[feature_col].astype(str) == feat]
        if len(sub) == 0:
            continue
        xv = sub[sample_effect_col].to_numpy(dtype=float)
        cv = sub[sample_value_col].to_numpy(dtype=float)
        yi = y_pos[feat]
        if len(sub) < 10:
            # Data-granularity honesty: sparse deterministic offsets, no fake dense swarm
            offs = np.linspace(-0.14, 0.14, len(sub)) if len(sub) > 1 else np.array([0.0])
        else:
            offs = _pack_beeswarm_offsets(xv, x_span=x_span, max_half_height=0.25)
        sc_handle = ax_left.scatter(
            xv,
            yi + offs,
            c=cv,
            cmap=cmap,
            norm=norm,
            s=11.5,
            edgecolors="#FFFFFF",
            linewidths=0.22,
            alpha=0.92,
            zorder=4,
        )

    # Layer 3: Direct numeric mean callouts on right edge
    for _, row in sdf.iterrows():
        feat = str(row[feature_col])
        val = float(row[bar_col])
        yi = y_pos[feat]
        ax_left.text(
            xlim_l[1] - 0.015 * x_span,
            yi,
            format_minus(val, digits=2),
            ha="right",
            va="center",
            fontsize=float(ty["cell_label_pt"]) * sc,
            color=sem["muted_ink"],
            fontweight="bold",
            zorder=5,
        )

    ax_left.set_yticks([y_pos[f] for f in features])
    ax_left.set_yticklabels(features)
    ax_left.set_xlim(xlim_l)
    ax_left.set_ylim(-0.62, n_feat - 0.38)
    ax_left.set_xlabel(x_title_left)
    if panel_title_left:
        ax_left.set_title(panel_title_left, loc="left", pad=5)
    style_axes_clean(ax_left, pal, grid="x")

    if sc_handle is not None:
        # Pure vector vertical gradient colorbar (zero Indexed raster bitmaps in PDF)
        n_slices = 96
        edges = np.linspace(-v_abs, v_abs, n_slices + 1)
        for k in range(n_slices):
            y0, y1 = float(edges[k]), float(edges[k + 1])
            col_k = cmap(norm(0.5 * (y0 + y1)))
            cax.add_patch(
                mpatches.Rectangle(
                    (0.0, y0),
                    1.0,
                    (y1 - y0) * 1.03,
                    facecolor=col_k,
                    edgecolor="none",
                    linewidth=0.0,
                )
            )
        cax.set_xlim(0.0, 1.0)
        cax.set_ylim(-v_abs, v_abs)
        cax.set_xticks([])
        cax.yaxis.tick_right()
        cax.yaxis.set_label_position("right")
        tick_val = round(v_abs, 1)
        cax.set_yticks([-tick_val, 0.0, tick_val])
        cax.set_yticklabels([format_minus(-tick_val, 1), "0", format_minus(tick_val, 1)])
        cax.set_title(colorbar_label, fontsize=float(ty["cell_label_pt"]) * sc, fontweight="bold", color=sem["ink"], pad=5)
        cax.tick_params(axis="y", labelsize=float(ty["cell_label_pt"]) * sc, length=2.0, width=0.45, colors=sem["ink"])
        for sp in cax.spines.values():
            sp.set_visible(True)
            sp.set_edgecolor(sem["rule"])
            sp.set_linewidth(0.45)

    axes_out: dict[str, plt.Axes] = {"beeswarm": ax_left, "colorbar": cax}

    # Optional companion nonlinear physiological inflection curve + clinical threshold window
    if has_right and ax_right is not None:
        idf = inflection_df.sort_values(inflection_x_col).reset_index(drop=True)
        ix = idf[inflection_x_col].to_numpy(dtype=float)
        iy = idf[inflection_y_col].to_numpy(dtype=float)

        if threshold_window is not None:
            w0, w1 = threshold_window
            ax_right.axvspan(w0, w1, facecolor=sem["window_fill"], edgecolor="none", zorder=0)
            ax_right.axvline(w0, color=sem["alert"], linestyle="--", linewidth=float(st["reference_dashed_pt"]), zorder=2)
            ax_right.axvline(w1, color=sem["alert"], linestyle="--", linewidth=float(st["reference_dashed_pt"]), zorder=2)

        ax_right.axhline(0.0, color=sem["rule"], linestyle=":", linewidth=float(st["reference_dashed_pt"]), zorder=1)

        if inflection_lo_col in idf.columns and inflection_hi_col in idf.columns:
            ax_right.fill_between(
                ix,
                idf[inflection_lo_col].to_numpy(dtype=float),
                idf[inflection_hi_col].to_numpy(dtype=float),
                facecolor=pal["pastel"][0],
                alpha=0.42,
                edgecolor="none",
                zorder=2,
            )

        ax_right.plot(
            ix,
            iy,
            color=sem["highlight"],
            linewidth=float(st["curve_primary_pt"]),
            zorder=3,
        )

        # In-situ threshold callout at upper area of window
        y_hi_bound = float(np.nanmax(idf[inflection_hi_col] if inflection_hi_col in idf.columns else iy))
        y_lo_bound = float(np.nanmin(idf[inflection_lo_col] if inflection_lo_col in idf.columns else iy))
        y_rng = max(y_hi_bound - y_lo_bound, 1e-6)
        ax_right.set_ylim(y_lo_bound - 0.10 * y_rng, y_hi_bound + 0.25 * y_rng)

        if threshold_window is not None and threshold_label:
            w_mid = 0.5 * (threshold_window[0] + threshold_window[1])
            ax_right.text(
                w_mid,
                y_hi_bound + 0.13 * y_rng,
                threshold_label,
                ha="center",
                va="center",
                fontsize=float(ty["cell_label_pt"]) * sc,
                fontweight="bold",
                color=sem["alert"],
                bbox={"boxstyle": "round,pad=0.22", "facecolor": "#FFFFFF", "edgecolor": "none", "alpha": 0.92},
                zorder=5,
            )

        ax_right.set_xlabel(x_title_right)
        ax_right.set_ylabel(y_title_right)
        if panel_title_right:
            ax_right.set_title(panel_title_right, loc="left", pad=5)
        style_axes_clean(ax_right, pal, grid="y")
        axes_out["inflection"] = ax_right

    if out_pdf is not None:
        save_panel_pdf_py(fig, out_pdf, close=False)
    return fig, axes_out


# =============================================================================
# PRIMITIVE 6: plot_calib_mirror_dca()
# Multi-cohort calibration curves + CI ribbons coaxially locked above a bottom
# mirrored predicted-probability distribution track + companion DCA net-benefit.
# =============================================================================

def plot_calib_mirror_dca(
    calib_df: pd.DataFrame,
    dist_df: pd.DataFrame,
    dca_df: pd.DataFrame | None = None,
    *,
    cohort_col: str = "cohort",
    pred_col: str = "pred_prob",
    obs_col: str = "obs_prob",
    obs_lo_col: str = "obs_lo",
    obs_hi_col: str = "obs_hi",
    bin_center_col: str = "bin_center",
    pos_density_col: str = "pos_density",
    neg_density_col: str = "neg_density",
    dca_thresh_col: str = "threshold",
    dca_model_col: str = "nb_model",
    dca_comp_col: str | None = "nb_comparator",
    dca_all_col: str = "nb_treat_all",
    dca_model_label: str = "AI4S model",
    dca_comp_label: str = "Clinical baseline",
    calib_metrics_text: str | None = None,
    clinical_zone: tuple[float, float] | None = None,
    panel_title_left: str | None = None,
    panel_title_right: str | None = None,
    palette: str | Path | dict[str, Any] = "nature_clinical_slate",
    figsize: tuple[float, float] | None = None,
    out_pdf: str | Path | None = None,
) -> tuple[plt.Figure, dict[str, plt.Axes]]:
    """Render coaxially locked calibration + mirror distribution (+ optional DCA)."""
    has_dca = dca_df is not None and len(dca_df) > 0
    if figsize is None:
        figsize = (6.8, 3.3) if has_dca else (3.6, 3.3)

    pal = apply_medai4s_style(palette, canvas_width_in=figsize[0])
    sem = pal["semantic"]
    st = pal["strokes"]
    ty = pal["typography"]
    sc = optical_scale(figsize[0], ty.get("scale_reference_width_in", 7.2))

    fig = plt.figure(figsize=figsize, facecolor="#FFFFFF")
    if has_dca:
        outer = gridspec.GridSpec(
            1, 2, figure=fig, width_ratios=[1.05, 1.0], wspace=0.28,
            left=0.10, right=0.97, top=0.88, bottom=0.16,
        )
        left_gs = gridspec.GridSpecFromSubplotSpec(
            2, 1, subplot_spec=outer[0, 0], height_ratios=[3.1, 1.05], hspace=0.07
        )
        ax_cal = fig.add_subplot(left_gs[0, 0])
        ax_mir = fig.add_subplot(left_gs[1, 0], sharex=ax_cal)
        ax_dca = fig.add_subplot(outer[0, 1])
    else:
        left_gs = gridspec.GridSpec(
            2, 1, figure=fig, height_ratios=[3.1, 1.05], hspace=0.07,
            left=0.17, right=0.95, top=0.88, bottom=0.16,
        )
        ax_cal = fig.add_subplot(left_gs[0, 0])
        ax_mir = fig.add_subplot(left_gs[1, 0], sharex=ax_cal)
        ax_dca = None

    # --- Top left: Multi-cohort calibration curves with CI ribbons ---
    ax_cal.plot(
        [0, 1], [0, 1],
        linestyle="--", color=sem["baseline"],
        linewidth=float(st["reference_dashed_pt"]),
        label="Ideal calibration", zorder=1,
    )
    cohorts = list(dict.fromkeys(calib_df[cohort_col].astype(str)))
    disc = pal["discrete"]
    past = pal["pastel"]

    for i, coh in enumerate(cohorts):
        sub = calib_df[calib_df[cohort_col].astype(str) == coh].sort_values(pred_col)
        col = disc[i % len(disc)]
        pcol = past[i % len(past)]
        lw = float(st["curve_primary_pt"]) if i == 0 else float(st["curve_secondary_pt"])
        if obs_lo_col in sub.columns and obs_hi_col in sub.columns:
            ax_cal.fill_between(
                sub[pred_col], sub[obs_lo_col], sub[obs_hi_col],
                facecolor=pcol, alpha=0.35, edgecolor="none", zorder=2,
            )
        ax_cal.plot(
            sub[pred_col], sub[obs_col],
            color=col, linewidth=lw, label=coh, zorder=3 + i,
        )
        ax_cal.scatter(
            sub[pred_col], sub[obs_col],
            color=col, s=11.0, edgecolors="#FFFFFF", linewidths=0.35, zorder=4 + i,
        )

    ax_cal.set_xlim(0.0, 1.0)
    ax_cal.set_ylim(0.0, 1.0)
    ax_cal.set_ylabel("Observed event rate")
    if panel_title_left:
        ax_cal.set_title(panel_title_left, loc="left", pad=5)
    style_axes_clean(ax_cal, pal, grid="xy")
    plt.setp(ax_cal.get_xticklabels(), visible=False)
    ax_cal.legend(loc="lower right", frameon=True, facecolor="#FFFFFF", framealpha=0.88, edgecolor="none", handlelength=1.4)

    if calib_metrics_text:
        ax_cal.text(
            0.04, 0.94, calib_metrics_text,
            ha="left", va="top",
            fontsize=float(ty["cell_label_pt"]) * sc,
            color=sem["ink"],
            bbox={"boxstyle": "round,pad=0.25", "facecolor": sem["trough"], "edgecolor": sem["rule"], "linewidth": 0.45},
            zorder=6,
        )

    # --- Bottom left: Coaxially locked mirrored predicted-probability distribution ---
    ddf = dist_df.sort_values(bin_center_col).reset_index(drop=True)
    bx = ddf[bin_center_col].to_numpy(dtype=float)
    bw = float(np.median(np.diff(bx))) * 0.86 if len(bx) > 1 else 0.04
    pos_h = np.abs(ddf[pos_density_col].to_numpy(dtype=float))
    neg_h = np.abs(ddf[neg_density_col].to_numpy(dtype=float))
    max_h = max(float(np.nanmax(pos_h)), float(np.nanmax(neg_h)), 1e-6)

    ax_mir.bar(bx, pos_h, width=bw, color=sem["highlight"], edgecolor="#FFFFFF", linewidth=0.25, alpha=0.88, zorder=3)
    ax_mir.bar(bx, -neg_h, width=bw, color=sem["baseline"], edgecolor="#FFFFFF", linewidth=0.25, alpha=0.72, zorder=3)
    ax_mir.axhline(0.0, color=sem["ink"], linewidth=float(st["axis_line_pt"]), zorder=4)
    ax_mir.set_ylim(-max_h * 1.24, max_h * 1.24)
    ax_mir.set_yticks([])
    ax_mir.set_xlabel("Predicted probability")
    ax_mir.set_ylabel("Density", labelpad=6)
    # Place Event (+) and Non-event (-) labels dynamically on whichever margin has lower density
    k_edge = max(1, len(pos_h) // 4)
    pos_left = float(np.nanmean(pos_h[:k_edge])) <= float(np.nanmean(pos_h[-k_edge:]))
    neg_left = float(np.nanmean(neg_h[:k_edge])) <= float(np.nanmean(neg_h[-k_edge:]))
    ax_mir.text(
        0.025 if pos_left else 0.975,
        max_h * 0.72,
        "Event (+)",
        ha="left" if pos_left else "right",
        va="center",
        fontsize=float(ty["cell_label_pt"]) * sc,
        color=sem["highlight"],
        fontweight="bold",
    )
    ax_mir.text(
        0.025 if neg_left else 0.975,
        -max_h * 0.72,
        f"Non-event ({format_minus('-')})",
        ha="left" if neg_left else "right",
        va="center",
        fontsize=float(ty["cell_label_pt"]) * sc,
        color=sem["muted_ink"],
    )
    style_axes_clean(ax_mir, pal, grid="x")

    axes_out: dict[str, plt.Axes] = {"calibration": ax_cal, "mirror_dist": ax_mir}

    # --- Right panel: Decision Curve Analysis (DCA) with shaded net-benefit gain ---
    if has_dca and ax_dca is not None:
        df_d = dca_df.sort_values(dca_thresh_col).reset_index(drop=True)
        tx = df_d[dca_thresh_col].to_numpy(dtype=float)
        nb_m = df_d[dca_model_col].to_numpy(dtype=float)
        nb_all = df_d[dca_all_col].to_numpy(dtype=float)
        nb_none = np.zeros_like(tx)

        if clinical_zone is not None:
            ax_dca.axvspan(clinical_zone[0], clinical_zone[1], facecolor=sem["window_fill"], edgecolor="none", zorder=0)

        # Comparator baseline (optional)
        has_comp = dca_comp_col is not None and dca_comp_col in df_d.columns
        if has_comp:
            nb_c = df_d[dca_comp_col].to_numpy(dtype=float)
            ref_envelope = np.maximum.reduce([nb_c, nb_all, nb_none])
        else:
            nb_c = None
            ref_envelope = np.maximum(nb_all, nb_none)

        # Shaded clinical net-benefit gain polygon where AI4S model strictly dominates
        ax_dca.fill_between(
            tx, ref_envelope, nb_m,
            where=(nb_m > ref_envelope),
            interpolate=True,
            facecolor=pal["pastel"][0],
            alpha=0.45,
            edgecolor="none",
            label="Net benefit gain",
            zorder=2,
        )

        ax_dca.plot(tx, nb_none, color=sem["rule"], linestyle=":", linewidth=float(st["reference_dashed_pt"]), label="Treat none", zorder=2)
        ax_dca.plot(tx, nb_all, color=sem["baseline"], linestyle="--", linewidth=float(st["reference_dashed_pt"]), label="Treat all", zorder=2)
        if has_comp and nb_c is not None:
            ax_dca.plot(tx, nb_c, color=pal["discrete"][2], linewidth=float(st["curve_secondary_pt"]), label=dca_comp_label, zorder=3)
        ax_dca.plot(tx, nb_m, color=sem["highlight"], linewidth=float(st["curve_primary_pt"]), label=dca_model_label, zorder=4)

        y_top = max(float(np.nanmax(nb_m)), float(np.nanmax(nb_all)))
        ax_dca.set_xlim(float(tx.min()), float(tx.max()))
        ax_dca.set_ylim(-0.04, max(y_top * 1.15, 0.10))
        ax_dca.set_xlabel("Decision threshold probability")
        ax_dca.set_ylabel("Clinical net benefit")
        if panel_title_right:
            ax_dca.set_title(panel_title_right, loc="left", pad=5)
        style_axes_clean(ax_dca, pal, grid="y")
        ax_dca.legend(loc="upper right", frameon=True, facecolor="#FFFFFF", framealpha=0.88, edgecolor="none", handlelength=1.4)
        axes_out["dca"] = ax_dca

    if out_pdf is not None:
        save_panel_pdf_py(fig, out_pdf, close=False)
    return fig, axes_out


# =============================================================================
# FOCUSED SINGLE HELPER: plot_focused_parity_or_roc()
# Embodies Hero Composite Anchor + Focused Clean Single Panel rhythm (1-2 clean
# layers, generous breathing space, zero chartjunk).
# =============================================================================

def plot_focused_parity_or_roc(
    df: pd.DataFrame,
    *,
    mode: str = "parity",
    # Parity args
    x_col: str = "x",
    y_col: str = "y",
    group_col: str | None = None,
    label_col: str | None = None,
    # ROC args
    fpr_col: str = "fpr",
    tpr_col: str = "tpr",
    tpr_lo_col: str | None = "tpr_lo",
    tpr_hi_col: str | None = "tpr_hi",
    model_col: str = "model",
    x_title: str | None = None,
    y_title: str | None = None,
    panel_title: str | None = None,
    summary_text: str | None = None,
    palette: str | Path | dict[str, Any] = "nature_clinical_slate",
    figsize: tuple[float, float] = (3.1, 2.9),
    out_pdf: str | Path | None = None,
) -> tuple[plt.Figure, plt.Axes]:
    """Render an airy, clean focused_single panel (cross-cohort parity OR ROC mean +/- SD)."""
    pal = apply_medai4s_style(palette, canvas_width_in=figsize[0])
    sem = pal["semantic"]
    st = pal["strokes"]
    ty = pal["typography"]
    sc = optical_scale(figsize[0], ty.get("scale_reference_width_in", 7.2))

    fig, ax = plt.subplots(figsize=figsize, facecolor="#FFFFFF")
    fig.subplots_adjust(left=0.20, right=0.95, top=0.88, bottom=0.18)

    if mode == "parity":
        xv = df[x_col].to_numpy(dtype=float)
        yv = df[y_col].to_numpy(dtype=float)
        lo = min(float(np.nanmin(xv)), float(np.nanmin(yv)))
        hi = max(float(np.nanmax(xv)), float(np.nanmax(yv)))
        pad = max((hi - lo) * 0.08, 0.02)
        lim = (lo - pad, hi + pad)

        ax.plot(lim, lim, linestyle="--", color=sem["baseline"], linewidth=float(st["reference_dashed_pt"]), zorder=1)
        if group_col is not None and group_col in df.columns:
            groups = list(dict.fromkeys(df[group_col].astype(str)))
            for i, grp in enumerate(groups):
                sub = df[df[group_col].astype(str) == grp]
                ax.scatter(
                    sub[x_col], sub[y_col],
                    color=pal["discrete"][i % len(pal["discrete"])],
                    s=24.0, edgecolors="#FFFFFF", linewidths=0.45, alpha=0.90, label=grp, zorder=3,
                )
            ax.legend(loc="lower right", frameon=True, facecolor="#FFFFFF", framealpha=0.85, edgecolor="none", markerscale=0.9)
        else:
            ax.scatter(
                xv, yv,
                color=sem["highlight"], s=24.0,
                edgecolors="#FFFFFF", linewidths=0.45, alpha=0.90, zorder=3,
            )

        if label_col is not None and label_col in df.columns:
            sub_lbl = df[df[label_col].notna() & (df[label_col].astype(str).str.len() > 0)]
            for _, r in sub_lbl.iterrows():
                ax.annotate(
                    str(r[label_col]),
                    xy=(float(r[x_col]), float(r[y_col])),
                    xytext=(4, 3),
                    textcoords="offset points",
                    fontsize=float(ty["cell_label_pt"]) * sc,
                    color=sem["ink"],
                )

        ax.set_xlim(lim)
        ax.set_ylim(lim)
        ax.set_aspect("equal", adjustable="box")
        ax.set_xlabel(x_title or "Internal cohort performance")
        ax.set_ylabel(y_title or "External cohort performance")
    elif mode == "roc":
        ax.plot([0, 1], [0, 1], linestyle="--", color=sem["baseline"], linewidth=float(st["reference_dashed_pt"]), zorder=1)
        models = list(dict.fromkeys(df[model_col].astype(str))) if model_col in df.columns else ["Model"]
        for i, mname in enumerate(models):
            sub = df[df[model_col].astype(str) == mname] if model_col in df.columns else df
            sub = sub.sort_values(fpr_col)
            col = pal["discrete"][i % len(pal["discrete"])]
            pcol = pal["pastel"][i % len(pal["pastel"])]
            lw = float(st["curve_primary_pt"]) if i == 0 else float(st["curve_secondary_pt"])
            if tpr_lo_col and tpr_hi_col and tpr_lo_col in sub.columns and tpr_hi_col in sub.columns:
                ax.fill_between(sub[fpr_col], sub[tpr_lo_col], sub[tpr_hi_col], facecolor=pcol, alpha=0.32, edgecolor="none", zorder=2)
            ax.plot(sub[fpr_col], sub[tpr_col], color=col, linewidth=lw, label=mname, zorder=3 + i)
        ax.set_xlim(0.0, 1.0)
        ax.set_ylim(0.0, 1.02)
        ax.set_xlabel(x_title or "False positive rate (1 \u2212 Specificity)")
        ax.set_ylabel(y_title or "True positive rate (Sensitivity)")
        ax.legend(loc="lower right", frameon=True, facecolor="#FFFFFF", framealpha=0.88, edgecolor="none", handlelength=1.4)
    else:
        raise ValueError(f"Unsupported mode {mode!r}; expected 'parity' or 'roc'.")

    if summary_text:
        ax.text(
            0.05, 0.94, summary_text,
            transform=ax.transAxes, ha="left", va="top",
            fontsize=float(ty["cell_label_pt"]) * sc,
            color=sem["ink"],
            bbox={"boxstyle": "round,pad=0.25", "facecolor": sem["trough"], "edgecolor": sem["rule"], "linewidth": 0.45},
            zorder=5,
        )
    if panel_title:
        ax.set_title(panel_title, loc="left", pad=5)
    style_axes_clean(ax, pal, grid="xy")

    if out_pdf is not None:
        save_panel_pdf_py(fig, out_pdf, close=False)
    return fig, ax


__all__ = [
    "plot_calib_mirror_dca",
    "plot_coaxial_bar_beeswarm_window",
    "plot_focused_parity_or_roc",
]
