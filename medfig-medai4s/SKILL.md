---
name: medfig-medai4s
description: First-principles medical AI4S editorial design system, dual-stack R+Python composable Lego primitives, just-in-time 2026 top-journal visual benchmarking, dynamic journal palette extractor with CIEDE2000/WCAG gates, closed-field composite QA gate, and PyMuPDF 1.000000 lossless vector imposition with full medpaper-pipeline source.json compatibility.
---

# medfig-medai4s: Medical AI4S Editorial Design System & Dual-Stack Composable Primitives

Build publication-grade medical AI4S figures (*Nature / Nature Medicine / Cell / Nature Biotechnology / Nature Biomedical Engineering / Lancet Digital Health* craft) **without rigid whole-figure templates**. Let every study's unique scientific story dictate its panel structure, pairing **Hero Composite Anchors** with **Focused Clean Single Panels** for breathing rhythm, backed by empirically calibrated palettes, dual-stack R+Python Lego primitives, on-demand 2026 journal benchmarking, and deterministic machine gates.

## 1. First-Principles Visual Rhythm & Design Laws

1. **Hero Composite Anchor + Focused Clean Single Panel Rhythm**: Never force mechanical "3 layers in every panel" chartjunk onto simple, self-evident relationships (such as a cross-cohort diagonal parity scatter or a clean ROC mean ± SD curve). Instead, balance each main figure with:
   - **`role: "composite_anchor"`** (at least 1 per main figure, unless `single_panel_exempt_reason` is declared): multi-track axis-locked coupling (`coupled_tracks >= 2`) OR intra-panel multi-layer synthesis (`layers >= 3`).
   - **`role: "focused_single"`** (1–N complementary panels): clean, airy 1–2 layer geometric encoding with zero gratuitous clutter.
   - **Data-Granularity Honesty**: Never fabricate KDE density ribbons, violins, or beeswarms from small-sample (`n < 10`) or summary-only tables.
2. **Axis-Locked Multi-Track Coupling**: Align related tracks across shared physical rows or columns (`compose_locked_tracks()`) so legends or colorbars never shift track geometry.
3. **Muted Editorial Palettes + Dynamic 2026 Journal Eyedropper**: Choose one of 6 built-in empirically sampled palettes in `tokens/editorial_palettes.json` (`nature_clinical_slate`, `natmed_amber_teal`, `cell_morandi_plum`, `lancet_diverging_ink`, `natbiotech_botanical_mist`, `natcancer_terracotta_cobalt`) **or** extract a fresh study-specific `custom_palette.json` from a 2026 benchmark figure using `scripts/extract_journal_palette.py`. Every palette passes deterministic gates: anti-neon HSV ceiling, pairwise perceptual separability `ΔE00 >= 12.0`, WCAG 2.1 automatic dark/light label inversion, and directional-only red/green semantics.
4. **Dual-Stack R 4.5.0 + Python 3.12 Native Strengths**: Use each language where its plotting ecosystem shines, unified by identical typography (`Arial` / `Helvetica`, `8 pt bold` panel letters -> `7.5 pt` title -> `7 pt` axis -> `6 pt` ticks -> `5.5 pt` inline labels), true Unicode minus (`U+2212`), and 3-tier stroke ladder (`1.1 pt / 0.5 pt / 0.35 pt`):
   - **R (`lib/theme_medai4s.R`, `lib/primitives_medai4s.R`)**:
     1. `compose_locked_tracks()` — sub-millimeter column/row-locked multi-track assembly (error/marginal bars + WCAG-labeled heatmap/dotmatrix + dashed partitions + cohort strips).
     2. `build_inline_spark_dashboard()` — Funky-row cohort & benchmark leaderboard embedding sample bars, category tiles, proportional split bars, **inline mini horizontal boxplots**, **inline mini KM survival sparklines**, and **size × color score badges**.
     3. `layer_semantic_gap_ribbon()` — exact polygon semantic gap fill between two curves/step tracks + bottom observation-window bar + vertical truncation alert dashed line + in-situ callouts.
     4. `plot_dual_alluvial()` & `plot_radial_callout_donut()` — dual-scale (`Patients` left + `0–100%` right) multi-stage alluvial flow + center-legend hollow donut with collision-free radial leader callouts.
   - **Python (`lib/theme_medai4s.py`, `lib/primitives_medai4s.py`)**:
     5. `plot_coaxial_bar_beeswarm_window()` — coaxial mean-effect bar + continuous value-colored sample beeswarm + nonlinear physiological inflection shaded clinical threshold window.
     6. `plot_calib_mirror_dca()` — multi-cohort calibration curves with CI ribbons coupled to a bottom mirrored predicted-probability distribution track + Decision Curve Analysis (DCA) shaded net-benefit gain regions.
     - Plus clean `focused_single` helper `plot_focused_parity_or_roc()` for airy cross-cohort parity scatters and ROC mean ± SD curves.
5. **Lossless `1.000000` Dual-Stack Imposition + `medpaper-pipeline` Continuity**: `scripts/compose_vector_figure.py` mixes R and Python standalone vector panel PDFs at exact `1.000000` pure translation (zero rescaling), verifies vector hygiene (no indexed-color raster bitmaps), and automatically writes `figure.pdf`, `figure.png` (`600 DPI`), standalone `panels/<fig>/<fig>_<id>.{pdf,svg}`, `<fig>.source.json`, `<fig>.caption.md`, and 1:1 cropped `contact_sheet.png` so downstream `medfig-outline` and manuscript writing stay 100% unbroken.

## 2. Streamlined Stage 5 Interactive Workflow (Zero Boring Text Walls)

1. **Just-in-Time 2026 Visual Benchmark (`scripts/jit_benchmark_hunt.py`) & Optional Dynamic Palette (`scripts/extract_journal_palette.py`)**:
   After Stage 4 data freeze, pull 2–3 real 2026 flagship open-access figures matching the study's perspective into an external scratch folder (`<tmp_or_process>/viz_refs/`):
   ```powershell
   research-python.cmd medfig-medai4s/scripts/jit_benchmark_hunt.py `
     --query "calibration decision curve external validation" `
     --perspective "calibration-dca-gating" `
     --out "D:\Users\admin\GitHub\research-wiki-env\tmp\study_viz_refs" `
     --max-figures 3
   research-python.cmd medfig-medai4s/scripts/extract_journal_palette.py `
     --image "D:\Users\admin\GitHub\research-wiki-env\tmp\study_viz_refs\ref_01.png" `
     --out "D:\Users\admin\GitHub\research-wiki-env\tmp\study_viz_refs\custom_palette.json"
   ```
2. **Closed-Field Spec Gate (`scripts/check_composite_spec.py`)**:
   Validate the structured `composite_spec.yaml` before coding (enforcing Hero Composite Anchor + Focused Single balance, data-granularity honesty, `ΔE00 >= 12` / anti-neon color gates, `dpi >= 600`, `vector_pdf: true`):
   ```powershell
   research-python.cmd medfig-medai4s/scripts/check_composite_spec.py `
     --spec "D:\Users\admin\GitHub\research-wiki-env\tmp\study_viz_refs\fig2_spec.yaml" `
     --out-receipt "D:\Users\admin\GitHub\research-wiki-env\tmp\study_viz_refs\fig2_spec_receipt.json"
   ```
3. **First-Draft Visual Proof Gallery & Direct Approval**:
   Render standalone R/Python vector panels from frozen study tables, compose via `compose_vector_figure.py` at `600 DPI`, inspect `contact_sheet.png` at 1:1 resolution, and present a **Side-by-Side Gallery (`2026 Benchmark Original` vs `Our First-Draft Figure`)** directly to the owner for rapid visual sign-off instead of long prose spec tables:
   ```powershell
   research-python.cmd medfig-medai4s/scripts/compose_vector_figure.py `
     --manifest "D:\Users\admin\GitHub\research-wiki-env\tmp\study_viz_refs\fig2_manifest.json" `
     --out-dir "D:\Users\admin\GitHub\research-wiki-env\tmp\study_viz_refs\out_fig2" `
     --dpi 600 --contact-cols 2
   ```

## 3. Non-Negotiable Guardrails

- **Compute–Plot Separation**: Never run statistical hypothesis tests or bootstrap resampling inside plotting scripts; plot only frozen precomputed tables.
- **Canvas Purity**: Never stamp uninvited grey QA disclaimers or draft footnotes onto figure artwork; keep provenance and methodological notes inside `<fig>.source.json` and companion notes.
- **Environment & Path Hygiene**: Route all temporary files, downloaded benchmarks, and test renders to external `D:` scratch directories (never `C:\`, never inside Git repos).
