# Unit and robustness test suite for medfig-medai4s R theme and Lego primitives (1-4)
# Usage: rscript-r450.cmd medfig-medai4s/tests/test_r_primitives.R [out_dir]

Sys.setenv(
  OMP_NUM_THREADS = "1",
  OPENBLAS_NUM_THREADS = "1",
  MKL_NUM_THREADS = "1"
)
invisible(Sys.setlocale("LC_COLLATE", "C"))

args <- commandArgs(trailingOnly = TRUE)
out_dir <- if (length(args) >= 1L && nzchar(args[1L])) {
  args[1L]
} else {
  file.path(tempdir(), "medfig_medai4s_r_tests")
}
if (!dir.exists(out_dir)) dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)

# Resolve skill root cleanly without hardcoded absolute paths
cmd_args <- commandArgs(trailingOnly = FALSE)
file_arg <- grep("^--file=", cmd_args, value = TRUE)
script_dir <- if (length(file_arg) > 0L) {
  dirname(normalizePath(sub("^--file=", "", file_arg[1L]), winslash = "/", mustWork = TRUE))
} else {
  file.path(getwd(), "medfig-medai4s", "tests")
}
skill_root <- normalizePath(file.path(script_dir, ".."), winslash = "/", mustWork = TRUE)
Sys.setenv(MEDFIG_MEDAI4S_ROOT = skill_root)

source(file.path(skill_root, "lib", "theme_medai4s.R"))
source(file.path(skill_root, "lib", "primitives_medai4s.R"))

assert_true <- function(cond, msg) {
  if (!isTRUE(cond)) stop(paste("ASSERTION FAILED:", msg), call. = FALSE)
}

assert_pdf_ok <- function(path, label) {
  assert_true(file.exists(path), sprintf("%s PDF missing: %s", label, path))
  sz <- file.info(path)$size
  assert_true(!is.na(sz) && sz > 1500, sprintf("%s PDF unexpectedly tiny (%s bytes)", label, sz))
  cat(sprintf("[PASS] %s -> %s (%d bytes)\n", label, basename(path), as.integer(sz)))
}

# --- 1. Palette, WCAG contrast, custom_palette.json, and Unicode minus tests ---
tokens <- medai4s_load_tokens()
pal_names <- names(tokens$palettes)
assert_true(length(pal_names) == 6L, sprintf("Expected 6 built-in palettes, got %d", length(pal_names)))
for (nm in pal_names) {
  p <- medai4s_palette(nm)
  assert_true(length(p$discrete) >= 6L, paste("Palette discrete < 6:", nm))
  assert_true(!is.null(p$semantic$highlight), paste("Missing semantic$highlight:", nm))
}

custom_pal_path <- file.path(out_dir, "custom_palette_test.json")
jsonlite::write_json(
  list(
    palette_name = "custom_2026_test",
    palette = list(
      discrete = c("#3A6B94", "#C97A58", "#4B9482", "#866FA6", "#C89B4D", "#6F7C87"),
      semantic = list(highlight = "#3A6B94", alert = "#C05A4B")
    )
  ),
  custom_pal_path,
  auto_unbox = TRUE,
  pretty = TRUE
)
cpal <- medai4s_palette(custom_pal_path)
assert_true(cpal$discrete[1L] == "#3A6B94", "Custom palette JSON discrete[1] mismatch")
assert_true(!is.null(cpal$semantic$trough), "Custom palette fallback semantic$trough missing")

wcag_res <- medai4s_wcag_text(c("#163452", "#F3F7FB", "#234E73", "#FFFFFF"))
assert_true(identical(wcag_res, c("#FFFFFF", "#1A1F24", "#FFFFFF", "#1A1F24")), "WCAG text contrast choice mismatch")

minus_txt <- medai4s_format_minus(c(-0.42, 0.15, -1.20), digits = 2)
assert_true(grepl(medai4s_minus_char(), minus_txt[1L], fixed = TRUE), "Unicode minus not applied")
cat("[PASS] Palette loader (6 built-in + custom JSON), WCAG contrast, and U+2212 minus\n")

# --- 2. Primitive 1: plot_locked_forensic_matrix (default + long labels) ---
cols_x <- c(
  "Site A (Primary Care)",
  "Site B (Tertiary EHR)",
  "Site C (Registry Link)",
  "Site D (Claims Only)",
  "Site E (Biobank)",
  "Site F (External ICU)"
)
rows_y <- c("Renal failure", "Heart failure", "Sepsis", "Ischemic stroke", "COPD flare")
mat_df <- expand.grid(x = cols_x, y = rows_y, stringsAsFactors = FALSE)
set.seed(42)
mat_df$value <- round(seq(-0.48, 0.52, length.out = nrow(mat_df)) + sin(seq_len(nrow(mat_df))) * 0.12, 2)
top_df <- expand.grid(x = cols_x, group = c("Left truncation", "Coding drift", "Unmeasured"), stringsAsFactors = FALSE)
top_df$value <- rep(c(0.18, 0.25, 0.14, 0.31, 0.12, 0.22), times = 3) * rep(c(0.5, 0.3, 0.2), each = 6)
bot_df <- data.frame(x = cols_x, value = c(92, 86, 68, 54, 79, 63), stringsAsFactors = FALSE)

pdf_p1 <- file.path(out_dir, "test_p1_locked_matrix.pdf")
plot_locked_forensic_matrix(
  matrix_df = mat_df,
  top_df = top_df,
  bottom_df = bot_df,
  palette = "nature_clinical_slate",
  section_breaks = c(2, 4),
  section_labels = c("Health systems", "Linked registries", "External holdout"),
  panel_title = "Forensic cross-site bias decomposition",
  out_pdf = pdf_p1,
  width_in = 6.2,
  height_in = 4.3
)
assert_pdf_ok(pdf_p1, "Primitive 1 (locked_forensic_matrix)")

# --- 3. Primitive 2: build_inline_spark_dashboard (all 6 inline column types + long names) ---
dash_rows <- data.frame(
  row_id = c(
    "Foundation Multi-Modal AI (External)",
    "Gradient Boosted Clinical Tree",
    "Penalized Survival Cox-Net",
    "Hospital Claims Shortcut Baseline",
    "Demographic Background Rate Only",
    "Transfer Learning Biobank Fine-Tuned"
  ),
  family = c("Mechanism", "Tree", "Linear", "Shortcut", "Shortcut", "Mechanism"),
  n_cases = c(14250, 14250, 14250, 14250, 14250, 9840),
  female_share = c(0.52, 0.49, 0.51, 0.46, 0.50, 0.55),
  auroc = c(0.89, 0.84, 0.81, 0.72, 0.63, 0.87),
  ece = c(0.021, 0.038, 0.044, 0.091, 0.125, 0.028),
  stringsAsFactors = FALSE
)
box_df <- data.frame(
  row_id = dash_rows$row_id,
  q05 = c(0.82, 0.76, 0.72, 0.61, 0.54, 0.79),
  q25 = c(0.86, 0.81, 0.78, 0.68, 0.59, 0.84),
  median = c(0.89, 0.84, 0.81, 0.72, 0.63, 0.87),
  q75 = c(0.91, 0.87, 0.84, 0.76, 0.67, 0.90),
  q95 = c(0.94, 0.90, 0.87, 0.80, 0.71, 0.93),
  stringsAsFactors = FALSE
)
km_list <- lapply(seq_len(nrow(dash_rows)), function(i) {
  rate <- c(0.07, 0.10, 0.13, 0.19, 0.24, 0.08)[i]
  tt <- seq(0, 60, by = 6)
  data.frame(row_id = dash_rows$row_id[i], time = tt, surv = exp(-rate * tt / 12), stringsAsFactors = FALSE)
})
km_df <- bind_rows(km_list)

cols_spec <- list(
  list(type = "text", col = "row_id", title = "Model / Cohort", width = 2.5, show_group_bar = TRUE, bold = TRUE),
  list(type = "bar", col = "n_cases", title = "Evaluated N", width = 1.15),
  list(type = "split_bar", col = "female_share", title = "Sex split", width = 0.95),
  list(type = "badge", col = "auroc", title = "AUROC", width = 0.72, limits = c(0.55, 0.95), digits = 2),
  list(type = "mini_box", col = "auroc", title = "Cross-site spread", width = 1.15, limits = c(0.50, 0.98)),
  list(type = "mini_km", col = "km", title = "5-yr event-free", width = 1.05, max_time = 60)
)
pdf_p2 <- file.path(out_dir, "test_p2_spark_dashboard.pdf")
build_inline_spark_dashboard(
  row_df = dash_rows,
  columns_spec = cols_spec,
  group_col = "family",
  km_df = km_df,
  box_df = box_df,
  palette = "lancet_diverging_ink",
  panel_title = "Benchmark leaderboard with inline cross-site distributions and 5-year sparklines",
  out_pdf = pdf_p2,
  width_in = 7.4,
  height_in = 3.2
)
assert_pdf_ok(pdf_p2, "Primitive 2 (inline_spark_dashboard)")

# --- 4. Primitive 3: plot_semantic_gap_panel (both continuous & step modes) ---
gap_df <- data.frame(
  age = seq(40, 80, by = 4),
  y_obs = c(0.02, 0.03, 0.04, 0.06, 0.11, 0.18, 0.27, 0.36, 0.44, 0.51, 0.56),
  y_ref = c(0.05, 0.08, 0.12, 0.17, 0.23, 0.29, 0.35, 0.42, 0.48, 0.53, 0.58)
)
pdf_p3 <- file.path(out_dir, "test_p3_gap_ribbon.pdf")
plot_semantic_gap_panel(
  df = gap_df,
  x_col = "age",
  y_obs_col = "y_obs",
  y_ref_col = "y_ref",
  obs_label = "EHR observed",
  ref_label = "Registry expected",
  gap_label = "Left-truncation\ndeficit",
  step = TRUE,
  obs_window = c(56, 76),
  window_label = "Active EHR linkage window",
  vlines = list(list(x = 56, label = "Linkage start", hjust = -0.08)),
  x_title = "Patient age (years)",
  y_title = "Cumulative diagnosis rate",
  panel_title = "Truncation-induced diagnosis deficit",
  palette = "cell_morandi_plum",
  out_pdf = pdf_p3,
  width_in = 3.8,
  height_in = 2.9
)
assert_pdf_ok(pdf_p3, "Primitive 3 (semantic_gap_ribbon step)")

# --- 5. Primitive 4A & 4B: plot_dual_alluvial & plot_radial_callout_donut (variable groups) ---
lodes <- data.frame(
  alluvium = rep(1:6, times = 3),
  stage = factor(rep(c("Screened", "Evidence Tier", "Clinical Action"), each = 6),
                 levels = c("Screened", "Evidence Tier", "Clinical Action")),
  stratum = c(
    "Primary EHR", "Primary EHR", "External Biobank", "External Biobank", "Trial Linked", "Trial Linked",
    "Tier 1 RCT", "Tier 2 RWE", "Tier 1 RCT", "Tier 2 RWE", "Tier 2 RWE", "Tier 3 Flagged",
    "Actionable", "Monitor", "Actionable", "Monitor", "Actionable", "Excluded"
  ),
  freq = rep(c(420, 310, 290, 240, 180, 160), times = 3),
  stringsAsFactors = FALSE
)
pdf_p4a <- file.path(out_dir, "test_p4a_dual_alluvial.pdf")
plot_dual_alluvial(
  lodes_df = lodes,
  stage_brackets = list(list(x1 = 1, x2 = 2, label = "Curation"), list(x1 = 2, x2 = 3, label = "Triage")),
  panel_title = "Multi-source evidence triage flow",
  palette = "natmed_amber_teal",
  out_pdf = pdf_p4a,
  width_in = 4.6,
  height_in = 3.1
)
assert_pdf_ok(pdf_p4a, "Primitive 4A (dual_alluvial)")

donut_df <- data.frame(
  category = c(
    "Validated drug-target pair",
    "Dose-dependent biomarker",
    "Repurposing candidate (Tier 2)",
    "Cross-cohort replicated hit",
    "Safety signal (FAERS)",
    "Confounded / media spike",
    "Low-support exploratory",
    "Unmapped assay entity"
  ),
  count = c(480, 320, 260, 195, 145, 92, 68, 40),
  stringsAsFactors = FALSE
)
pdf_p4b <- file.path(out_dir, "test_p4b_radial_donut.pdf")
plot_radial_callout_donut(
  df = donut_df,
  center_title = "N = 1,600",
  center_subtitle = "Evidence classes\n(8 strata)",
  panel_title = "Evidence composition (8-group stress test)",
  palette = custom_pal_path,
  out_pdf = pdf_p4b,
  width_in = 4.2,
  height_in = 3.1
)
assert_pdf_ok(pdf_p4b, "Primitive 4B (radial_callout_donut 8 groups + custom palette)")

cat("ALL R PRIMITIVE TESTS PASSED.\n")
