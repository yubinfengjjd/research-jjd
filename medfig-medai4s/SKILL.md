---
name: medfig-medai4s
description: Design system, 6 composable R atomic visualization primitives, just-in-time 2026 top-journal visual benchmarking, and closed-field composite figure QA gate for high-density medical AI4S publication figures (multi-cohort coverage, forensic bias dissection, anti-shortcut benchmarking, calibration/DCA gating, longitudinal trajectories, and explainable attribution).
---

# medfig-medai4s: Medical AI4S Editorial Design System & Composable Primitives

Build publication-grade, high-density medical AI4S composite figures (*Nature / Nature Medicine / Cell / Nature Biotechnology / Nature Biomedical Engineering* craft) **without rigid whole-figure templates**. Let each study's scientific narrative freely dictate its panel count and macro layout, while locking visual craft through empirically calibrated editorial tokens, 6 composable R Lego primitives, on-demand top-journal benchmarking, and deterministic closed-field QA.

## 1. Seven Editorial Composite Visual Laws

1. **Axis-Locked Multi-Track Coupling**: Align related tracks across shared physical rows or columns (e.g., top error/marginal bars + central annotated matrix + dashed source partitions + bottom cohort strips) using `compose_locked_tracks()` so legends or colorbars never distort track alignment.
2. **Intra-Panel Multi-Element Layering (`>= 3` layers)**: Never ship a bare single-geom bar, line, or scatter panel as a main figure. Combine at least three heterogeneous statistical/visual elements inside each primary panel (e.g., mean bars + colored sample beeswarm + clinical threshold shading; calibration curves + CI ribbons + mirrored probability histograms; dual-scale alluvial flows + stacked nodes + callout brackets).
3. **Muted Editorial Palette & Neutral Framing**: Use one of the four empirically sampled palettes in `tokens/editorial_palettes.json` (`nature_clinical_slate`, `natmed_amber_teal`, `cell_morandi_plum`, `lancet_diverging_ink`) with light grey troughs (`#F4F6F8` / `#F7F5F2`), hairline rules (`0.50–0.55 pt`), and automatic WCAG black/white contrast inversion for numeric labels on filled tiles. Strictly forbid neon primaries (`#FF0000`, `#00FF00`, `#0000FF`, `#FFFF00`, `#00FFFF`, `#FF00FF`) and default rainbow/garish palettes.
4. **Inline Spark-Glyphs**: Embed micro-visualizations directly inside cohort or benchmark rows (sample-size bars, mini horizontal boxplots, mini KM survival sparklines, rounded heat-tiles with size-encoded badges) via `build_inline_spark_dashboard()`.
5. **In-Situ Structural Callouts**: Place mechanism windows, missing-event gaps, cutoff lines, center-hollow donut legends, and significance brackets directly inside the data geometry rather than detaching verbose legends outside.
6. **Anchor-Figure Density & Four-Tier Typographic Rhythm**: Follow the optical typography ladder (`8 pt bold` panel letters `a/b/c` -> `7.5 pt` panel title -> `7 pt` axis titles -> `6 pt` tick/legend text -> `5.5–5.8 pt` inline labels), true Unicode minus (`U+2212`), zero text overlap, zero clipping, and `>= 600 DPI` PNG paired with true vector PDF.
7. **Story-First Autonomous Composition**: Compose atomic single-panel vector PDFs (`panel_*.R`) using `scripts/compose_vector_figure.py` at exact `1.000000` pure translation (zero rescaling), keeping computation and hypothesis testing strictly upstream of plotting scripts.

## 2. Three-Step Playbook-MedAI4S Stage 5 Workflow

### Step 1 — Just-in-Time Top-Journal Visual Benchmarking (`scripts/jit_benchmark_hunt.py`)
After freezing Stage 4 analysis outputs, fetch 2–4 real open-access flagship figures matching the paper's exact narrative perspective to an external scratch folder (`<tmp_or_process>/viz_refs/`, never inside the Git repo):

```powershell
research-python.cmd medfig-medai4s/scripts/jit_benchmark_hunt.py `
  --query "calibration decision curve external validation" `
  --perspective "calibration-dca-gating" `
  --out "D:\Users\admin\GitHub\research-wiki-env\tmp\study_viz_refs" `
  --max-figures 4
```

Defaults target `PUB_YEAR:2026` open-access articles across *Nature*, *Nature Medicine*, *Cell*, *Nature Biotechnology*, *Nature Biomedical Engineering*, *Nature Genetics*, *Nature Aging*, *Nature Cancer*, *Cancer Cell*, *Cell Systems*, and *The Lancet Digital Health* via Europe PMC REST API and generate `jit_moodboard.md` alongside downloaded PNGs. Visually inspect the downloaded figures before drafting the layout spec.

### Step 2 — Closed-Field Composite Spec Gate (`scripts/check_composite_spec.py`)
Encode the planned macro figure layout in a structured YAML or JSON file (`composite_spec.yaml`) and run the deterministic closed-field validator before writing panel scripts:

```powershell
research-python.cmd medfig-medai4s/scripts/check_composite_spec.py `
  --spec "D:\Users\admin\GitHub\research-wiki-env\tmp\study_viz_refs\fig2_spec.yaml" `
  --out-receipt "D:\Users\admin\GitHub\research-wiki-env\tmp\study_viz_refs\fig2_spec_receipt.json"
```

Required closed schema fields verified fail-closed:
- `figure_id` (non-empty string), `canvas_in: {width, height}` (positive physical inches)
- `export: {dpi, vector_pdf}` with `dpi >= 600` and `vector_pdf: true`
- `palette`: registered token name from `tokens/editorial_palettes.json` (`nature_clinical_slate` | `natmed_amber_teal` | `cell_morandi_plum` | `lancet_diverging_ink`); optional `custom_hex` colors are checked against `banned_colors` and HSV neon limits
- `shared_axis_groups`: non-empty list declaring coupled multi-track alignments (`{id, axis: "x"|"y", tracks: [...]}`)
- `panels`: list of panel specs where every `role: "primary_data"` panel declares `layers` with `len(layers) >= 3` and explicit `primitive` / `size_in: {width, height}`

### Step 3 — Autonomous Composition with 6 Atomic R Primitives + Lossless Vector Imposition
1. Source `medfig-medai4s/lib/theme_medai4s.R` and `medfig-medai4s/lib/primitives_medai4s.R` inside standalone atomic panel scripts (`panel_a.R`, `panel_b.R`, ...; single-threaded `LC_COLLATE=C`, zero inline statistical hypothesis testing).
2. Choose freely among the 6 composable Lego primitives (or extend with matching `theme_medai4s()` layers):
   - **`compose_locked_tracks()`**: Sub-millimeter column/row-locked multi-track assembly aligning top marginal/error stacks, central WCAG-labeled heat/dot matrices, dashed partition dividers, and bottom cohort strips without legend drift.
   - **`build_inline_spark_dashboard()`**: Funky-row cohort & benchmark leaderboard engine embedding sample bars, category tiles, proportional split bars, **inline mini horizontal boxplots**, **inline mini KM step sparklines**, and **size×color score badges** per row.
   - **`layer_semantic_gap_ribbon()`**: Exact polygon gap shading between two curves/step tracks (e.g., missing-event ascertainment or censoring gap) with bottom observation-window bar, vertical truncation threshold dashed line, and in-situ callouts.
   - **`plot_dual_alluvial()` & `plot_radial_callout_donut()`**: Multi-stage curved alluvial flow with synchronized left count and right `0–100%` dual y-axes + center-legend hollow donut with collision-free radial leader callouts.
   - **`plot_coaxial_bar_beeswarm_window()`**: Coaxial mean-effect bars overlaid with value-colored sample beeswarm points and optional nonlinear physiological inflection shaded window.
   - **`plot_calib_mirror_dca()`**: Multi-cohort calibration curves with CI ribbons coupled to a bottom mirrored predicted-probability density/histogram track, paired with Decision Curve Analysis (DCA) shaded clinical net-benefit gain regions.
3. Export each atomic panel to its exact physical-inch vector PDF via `save_panel_pdf()`, then run lossless `1.000000` pure-translation imposition and generate the 1:1 cropped QA contact sheet:

```powershell
research-python.cmd medfig-medai4s/scripts/compose_vector_figure.py `
  --manifest "D:\Users\admin\GitHub\research-wiki-env\tmp\study_viz_refs\compose_manifest.json" `
  --out-dir "D:\Users\admin\GitHub\research-wiki-env\tmp\study_viz_refs\out" `
  --dpi 600
```

Outputs: `figure.pdf` (lossless `1.000000` vector), `figure.png` (`600 DPI`), `panel_bboxes.json` (4-decimal normalized bboxes), and `contact_sheet.png` (1:1 native-pixel cropped panel tiles for mandatory visual inspection).

## 3. Non-Negotiable Guardrails

- **Compute–Plot Separation**: Never run `wilcox.test`, `t.test`, `cor.test`, `fisher.test`, or bootstrap resampling inside plotting scripts; plot only precomputed frozen tables.
- **Canvas Purity**: Never stamp uninvited grey QA disclaimers or draft watermarks onto figure artwork; methodological notes live strictly in companion markdown/JSON files.
- **Path & Environment Hygiene**: Never write caches, scratch images, or verification outputs to `C:\` or inside versioned skill/wiki repositories; route all temporary files to external `D:` scratch directories (`TEMP`/`TMP` isolated).
