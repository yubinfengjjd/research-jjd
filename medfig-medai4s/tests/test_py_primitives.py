"""Pytest suite for medfig-medai4s Python theme, palettes, and Lego primitives (5-6 + focused_single)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pymupdf
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest

SKILL_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SKILL_ROOT / "lib"))

import palettes_medai4s as pm  # noqa: E402
import primitives_medai4s as prim  # noqa: E402
import theme_medai4s as th  # noqa: E402


def _assert_clean_vector_pdf(pdf_path: Path, expected_w_in: float, expected_h_in: float) -> None:
    assert pdf_path.exists(), f"Missing PDF: {pdf_path}"
    assert pdf_path.stat().st_size > 1500, f"PDF too small: {pdf_path.stat().st_size}"
    doc = pymupdf.open(str(pdf_path))
    try:
        assert len(doc) == 1
        rect = doc[0].rect
        assert abs(rect.width - expected_w_in * 72.0) < 1.0
        assert abs(rect.height - expected_h_in * 72.0) < 1.0
        # Pure vector hygiene: no raster bitmaps embedded inside vector panels
        assert len(doc[0].get_images(full=True)) == 0
    finally:
        doc.close()


def test_all_six_builtin_palettes_pass_color_gates() -> None:
    tokens = pm.load_tokens()
    names = pm.list_palettes()
    assert len(names) == 6
    for name in names:
        pal = pm.get_palette(name)
        errs = pm.validate_palette_colors(pal["discrete"], tokens=tokens)
        assert errs == [], f"Palette {name} failed color gates: {errs}"


def test_wcag_contrast_and_custom_palette_loader(tmp_path: Path) -> None:
    assert pm.wcag_auto_text_color("#163452") == "#FFFFFF"
    assert pm.wcag_auto_text_color("#F3F7FB") == "#1A1F24"
    assert th.format_minus(-0.35, digits=2) == "\u22120.35"

    custom_json = tmp_path / "custom_palette.json"
    custom_json.write_text(
        json.dumps(
            {
                "palette_name": "dynamic_2026_test",
                "palette": {
                    "discrete": ["#3A6B94", "#C97A58", "#4B9482", "#866FA6", "#C89B4D", "#6F7C87"],
                    "semantic": {"highlight": "#3A6B94", "alert": "#C05A4B"},
                },
            }
        ),
        encoding="utf-8",
    )
    loaded = th.load_editorial_palette(custom_json)
    assert loaded["discrete"][0] == "#3A6B94"
    assert "trough" in loaded["semantic"]


def test_primitive5_coaxial_bar_beeswarm_and_small_n_honesty(tmp_path: Path) -> None:
    rng = np.random.default_rng(2026)
    features = [
        "Baseline eGFR (CKD-EPI 2021)",
        "High-sensitivity Troponin T (log)",
        "Concomitant nephrotoxic exposure",
        "Prior 12-month emergency visits",
        "Sparse rare genetic flag (n=6)",
    ]
    summary_df = pd.DataFrame(
        {
            "feature": features,
            "mean_abs_effect": [0.62, 0.49, 0.37, 0.28, 0.16],
        }
    )
    rows = []
    for idx, feat in enumerate(features):
        n_pts = 6 if idx == 4 else 45
        eff = rng.normal(loc=0.18 - 0.04 * idx, scale=0.22 - 0.02 * idx, size=n_pts)
        z = np.clip(eff * 2.2 + rng.normal(0, 0.5, size=n_pts), -2.5, 2.5)
        for e, zv in zip(eff, z):
            rows.append({"feature": feat, "effect": float(e), "feature_z": float(zv)})
    samples_df = pd.DataFrame(rows)

    ix = np.linspace(20, 120, 40)
    iy = 1.4 / (1.0 + np.exp((ix - 55.0) / 8.0)) - 0.5
    inflection_df = pd.DataFrame({"x": ix, "y": iy, "y_lo": iy - 0.14, "y_hi": iy + 0.14})

    out_pdf = tmp_path / "p5_beeswarm_window.pdf"
    fig, axes = prim.plot_coaxial_bar_beeswarm_window(
        summary_df,
        samples_df,
        inflection_df=inflection_df,
        threshold_window=(45.0, 62.0),
        threshold_label="Action threshold\n(45-62 mL/min)",
        panel_title_left="Coaxial attribution (bar + beeswarm)",
        panel_title_right="Nonlinear eGFR inflection",
        palette="natbiotech_botanical_mist",
        figsize=(6.8, 3.1),
        out_pdf=out_pdf,
    )
    plt.close(fig)
    assert "beeswarm" in axes and "inflection" in axes
    _assert_clean_vector_pdf(out_pdf, 6.8, 3.1)


def test_primitive6_calib_mirror_dca(tmp_path: Path) -> None:
    p = np.linspace(0.05, 0.95, 10)
    calib_df = pd.DataFrame(
        {
            "cohort": ["External multi-center"] * 10 + ["Internal CV"] * 10,
            "pred_prob": np.concatenate([p, p]),
            "obs_prob": np.concatenate([np.clip(p * 0.96 + 0.02, 0, 1), np.clip(p * 0.99 + 0.005, 0, 1)]),
            "obs_lo": np.concatenate([np.clip(p * 0.96 - 0.03, 0, 1), np.clip(p * 0.99 - 0.02, 0, 1)]),
            "obs_hi": np.concatenate([np.clip(p * 0.96 + 0.07, 0, 1), np.clip(p * 0.99 + 0.03, 0, 1)]),
        }
    )
    bins = np.linspace(0.04, 0.96, 20)
    dist_df = pd.DataFrame(
        {
            "bin_center": bins,
            "pos_density": np.exp(-((bins - 0.68) ** 2) / 0.05),
            "neg_density": np.exp(-((bins - 0.22) ** 2) / 0.04),
        }
    )
    t = np.linspace(0.05, 0.70, 30)
    prev = 0.28
    dca_df = pd.DataFrame(
        {
            "threshold": t,
            "nb_treat_all": prev - (1.0 - prev) * (t / (1.0 - t)),
            "nb_comparator": np.maximum(0.0, 0.22 - 0.42 * t),
            "nb_model": np.maximum(0.0, 0.25 - 0.30 * t),
        }
    )

    out_pdf = tmp_path / "p6_calib_dca.pdf"
    fig, axes = prim.plot_calib_mirror_dca(
        calib_df,
        dist_df,
        dca_df=dca_df,
        calib_metrics_text="External ECE = 0.021\nSlope = 0.97",
        clinical_zone=(0.15, 0.45),
        panel_title_left="External calibration & mirrored density",
        panel_title_right="Clinical decision curve analysis",
        palette="natcancer_terracotta_cobalt",
        figsize=(6.8, 3.3),
        out_pdf=out_pdf,
    )
    plt.close(fig)
    assert set(axes.keys()) == {"calibration", "mirror_dist", "dca"}
    _assert_clean_vector_pdf(out_pdf, 6.8, 3.3)


def test_focused_single_parity_and_roc(tmp_path: Path) -> None:
    parity_df = pd.DataFrame(
        {
            "x": [0.71, 0.76, 0.80, 0.84, 0.88, 0.91],
            "y": [0.69, 0.78, 0.79, 0.82, 0.87, 0.89],
            "group": ["Site 1", "Site 1", "Site 2", "Site 2", "Site 3", "Site 3"],
            "label": ["", "Renal", "", "", "", "Sepsis"],
        }
    )
    out_parity = tmp_path / "focused_parity.pdf"
    fig1, _ = prim.plot_focused_parity_or_roc(
        parity_df,
        mode="parity",
        group_col="group",
        label_col="label",
        summary_text="r = 0.96",
        panel_title="Cross-cohort AUROC parity",
        figsize=(3.1, 2.9),
        out_pdf=out_parity,
    )
    plt.close(fig1)
    _assert_clean_vector_pdf(out_parity, 3.1, 2.9)

    fpr = np.linspace(0, 1, 25)
    roc_df = pd.DataFrame(
        {
            "model": ["AI4S (0.89)"] * 25 + ["Shortcut (0.72)"] * 25,
            "fpr": np.concatenate([fpr, fpr]),
            "tpr": np.concatenate([fpr ** 0.25, fpr ** 0.55]),
            "tpr_lo": np.concatenate([np.clip(fpr ** 0.25 - 0.04, 0, 1), np.clip(fpr ** 0.55 - 0.05, 0, 1)]),
            "tpr_hi": np.concatenate([np.clip(fpr ** 0.25 + 0.04, 0, 1), np.clip(fpr ** 0.55 + 0.05, 0, 1)]),
        }
    )
    out_roc = tmp_path / "focused_roc.pdf"
    fig2, _ = prim.plot_focused_parity_or_roc(
        roc_df,
        mode="roc",
        panel_title="External ROC (mean +/- SD)",
        figsize=(3.1, 2.9),
        out_pdf=out_roc,
    )
    plt.close(fig2)
    _assert_clean_vector_pdf(out_roc, 3.1, 2.9)
