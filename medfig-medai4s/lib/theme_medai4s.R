# medfig-medai4s: Editorial Design System Theme & Palette Loader (R 4.5.0)
# Single source of truth: tokens/editorial_palettes.json (or study custom_palette.json)

suppressPackageStartupMessages({
  library(ggplot2)
  library(grid)
  library(jsonlite)
})

# Enforce deterministic single-threaded execution on HQ workstations
Sys.setenv(
  OMP_NUM_THREADS = "1",
  OPENBLAS_NUM_THREADS = "1",
  MKL_NUM_THREADS = "1"
)

medai4s_minus_char <- function() {
  rawToChar(as.raw(c(0xe2, 0x88, 0x92)))
}

medai4s_format_minus <- function(x, digits = NULL) {
  if (is.numeric(x)) {
    if (!is.null(digits)) {
      s <- formatC(x, format = "f", digits = digits)
    } else {
      s <- as.character(x)
    }
  } else {
    s <- as.character(x)
  }
  gsub("(?<=^|\\s|\\(|\\[)-", medai4s_minus_char(), s, perl = TRUE)
}

medai4s_find_tokens_path <- function(tokens_path = NULL) {
  if (!is.null(tokens_path) && nzchar(tokens_path) && file.exists(tokens_path)) {
    return(normalizePath(tokens_path, winslash = "/", mustWork = TRUE))
  }
  env_root <- Sys.getenv("MEDFIG_MEDAI4S_ROOT", unset = "")
  candidates <- c()
  if (nzchar(env_root)) {
    candidates <- c(candidates, file.path(env_root, "tokens", "editorial_palettes.json"))
  }
  # Detect current script frame when sourced
  for (i in rev(seq_len(sys.nframe()))) {
    ofile <- tryCatch(sys.frame(i)$ofile, error = function(e) NULL)
    if (!is.null(ofile) && nzchar(ofile)) {
      d <- dirname(normalizePath(ofile, winslash = "/", mustWork = FALSE))
      candidates <- c(
        candidates,
        file.path(d, "..", "tokens", "editorial_palettes.json"),
        file.path(d, "tokens", "editorial_palettes.json")
      )
    }
  }
  candidates <- c(
    candidates,
    file.path(getwd(), "medfig-medai4s", "tokens", "editorial_palettes.json"),
    file.path(getwd(), "tokens", "editorial_palettes.json")
  )
  for (cand in unique(candidates)) {
    if (file.exists(cand)) {
      return(normalizePath(cand, winslash = "/", mustWork = TRUE))
    }
  }
  stop("Could not locate tokens/editorial_palettes.json; pass tokens_path or set MEDFIG_MEDAI4S_ROOT.")
}

medai4s_load_tokens <- function(tokens_path = NULL) {
  path <- medai4s_find_tokens_path(tokens_path)
  jsonlite::fromJSON(path, simplifyVector = TRUE)
}

medai4s_palette <- function(palette = "nature_clinical_slate", tokens_path = NULL) {
  tokens <- medai4s_load_tokens(tokens_path)
  fallback <- tokens$palettes[["nature_clinical_slate"]]

  if (is.list(palette)) {
    pal <- if (!is.null(palette$palette) && is.list(palette$palette)) palette$palette else palette
  } else if (is.character(palette) && length(palette) == 1L) {
    if (grepl("\\.json$", palette, ignore.case = TRUE) && file.exists(palette)) {
      raw_json <- jsonlite::fromJSON(palette, simplifyVector = TRUE)
      if (!is.null(raw_json$palette) && is.list(raw_json$palette)) {
        pal <- raw_json$palette
      } else if (!is.null(raw_json$palettes) && is.list(raw_json$palettes)) {
        pal <- raw_json$palettes[[1L]]
      } else {
        pal <- raw_json
      }
    } else if (palette %in% names(tokens$palettes)) {
      pal <- tokens$palettes[[palette]]
    } else {
      stop(sprintf(
        "Unknown editorial palette '%s'. Valid palettes: %s",
        palette, paste(names(tokens$palettes), collapse = ", ")
      ))
    }
  } else {
    stop("palette must be a built-in palette name, a custom_palette.json path, or a list.")
  }

  # Fill missing semantic/scale subfields safely from calibrated fallback
  for (field in c("discrete", "pastel", "sequential", "diverging")) {
    if (is.null(pal[[field]]) || length(pal[[field]]) == 0L) {
      pal[[field]] <- fallback[[field]]
    }
  }
  if (is.null(pal$semantic) || !is.list(pal$semantic)) {
    pal$semantic <- fallback$semantic
  } else {
    for (k in names(fallback$semantic)) {
      if (is.null(pal$semantic[[k]])) {
        pal$semantic[[k]] <- fallback$semantic[[k]]
      }
    }
  }
  pal$typography <- tokens$typography
  pal$strokes <- tokens$strokes
  pal
}

medai4s_hex_to_rgb01 <- function(hex_vec) {
  rgb_mat <- grDevices::col2rgb(hex_vec) / 255.0
  t(rgb_mat)
}

medai4s_relative_luminance <- function(hex_vec) {
  rgb01 <- medai4s_hex_to_rgb01(hex_vec)
  lin <- ifelse(rgb01 <= 0.04045, rgb01 / 12.92, ((rgb01 + 0.055) / 1.055)^2.4)
  0.2126 * lin[, 1L] + 0.7152 * lin[, 2L] + 0.0722 * lin[, 3L]
}

medai4s_contrast_ratio <- function(hex_a, hex_b) {
  la <- medai4s_relative_luminance(hex_a)
  lb <- medai4s_relative_luminance(hex_b)
  hi <- pmax(la, lb)
  lo <- pmin(la, lb)
  (hi + 0.05) / (lo + 0.05)
}

medai4s_wcag_text <- function(bg_hex, dark_ink = "#1A1F24", light_ink = "#FFFFFF") {
  bg_hex <- as.character(bg_hex)
  out <- rep(dark_ink, length(bg_hex))
  valid <- !is.na(bg_hex) & nzchar(bg_hex)
  if (any(valid)) {
    c_dark <- medai4s_contrast_ratio(bg_hex[valid], rep(dark_ink, sum(valid)))
    c_light <- medai4s_contrast_ratio(bg_hex[valid], rep(light_ink, sum(valid)))
    out[valid] <- ifelse(c_light > c_dark, light_ink, dark_ink)
  }
  out
}

# Convert typographic points to ggplot2 linewidth units (mm)
medai4s_pt_to_mm <- function(pt) {
  pt * 25.4 / 72.27
}

medai4s_optical_scale <- function(canvas_width_in = 7.2, ref_width_in = 7.2) {
  s <- canvas_width_in / ref_width_in
  max(0.88, min(1.22, s))
}

medai4s_resolve_family <- function(family = "sans") {
  if (is.null(family) || !nzchar(family)) return("sans")
  # On Windows R cairo_pdf, "sans" maps cleanly to ArialMT (regular/bold/italic) without
  # triggering Windows font-database lookup warnings or italic invalid-font-type errors.
  if (.Platform$OS.type == "windows" && tolower(family) == "arial") {
    return("sans")
  }
  family
}

theme_medai4s <- function(
  palette = "nature_clinical_slate",
  canvas_width_in = 7.2,
  base_family = "sans",
  grid = c("none", "y", "x", "xy"),
  box = FALSE,
  tokens_path = NULL
) {
  grid_mode <- match.arg(grid)
  base_family <- medai4s_resolve_family(base_family)
  pal <- medai4s_palette(palette, tokens_path = tokens_path)
  ty <- pal$typography
  st <- pal$strokes
  sem <- pal$semantic
  sc <- medai4s_optical_scale(canvas_width_in, ty$scale_reference_width_in)

  lw_axis <- medai4s_pt_to_mm(st$axis_line_pt)
  lw_grid <- medai4s_pt_to_mm(st$grid_major_pt)
  lw_frame <- medai4s_pt_to_mm(st$frame_box_pt)

  grid_x <- if (grid_mode %in% c("x", "xy")) {
    element_line(color = sem$grid, linewidth = lw_grid)
  } else {
    element_blank()
  }
  grid_y <- if (grid_mode %in% c("y", "xy")) {
    element_line(color = sem$grid, linewidth = lw_grid)
  } else {
    element_blank()
  }

  panel_border <- if (isTRUE(box)) {
    element_rect(fill = NA, color = sem$ink, linewidth = lw_frame)
  } else {
    element_blank()
  }
  axis_line <- if (isTRUE(box)) {
    element_blank()
  } else {
    element_line(color = sem$ink, linewidth = lw_axis, lineend = "square")
  }

  theme_classic(base_size = ty$axis_title_pt * sc, base_family = base_family) %+replace%
    theme(
      plot.background = element_rect(fill = "#FFFFFF", color = NA),
      panel.background = element_rect(fill = "#FFFFFF", color = NA),
      panel.border = panel_border,
      panel.grid.major.x = grid_x,
      panel.grid.major.y = grid_y,
      panel.grid.minor = element_blank(),
      axis.line = axis_line,
      axis.ticks = element_line(color = sem$ink, linewidth = lw_axis),
      axis.ticks.length = unit(st$tick_length_pt, "pt"),
      axis.title = element_text(
        family = base_family,
        size = ty$axis_title_pt * sc,
        color = sem$ink,
        face = "plain",
        margin = margin(t = 3, r = 3, b = 3, l = 3)
      ),
      axis.text = element_text(
        family = base_family,
        size = ty$axis_text_pt * sc,
        color = sem$ink
      ),
      plot.title = element_text(
        family = base_family,
        size = ty$panel_title_pt * sc,
        color = sem$ink,
        face = "bold",
        hjust = 0,
        margin = margin(b = 4)
      ),
      plot.subtitle = element_text(
        family = base_family,
        size = ty$axis_text_pt * sc,
        color = sem$muted_ink,
        hjust = 0,
        margin = margin(b = 4)
      ),
      strip.background = element_rect(fill = sem$trough, color = NA),
      strip.text = element_text(
        family = base_family,
        size = ty$legend_title_pt * sc,
        color = sem$ink,
        face = "bold",
        margin = margin(t = 2.5, r = 3, b = 2.5, l = 3)
      ),
      legend.background = element_rect(fill = "transparent", color = NA),
      legend.key = element_rect(fill = "transparent", color = NA),
      legend.key.size = unit(8, "pt"),
      legend.title = element_text(
        family = base_family,
        size = ty$legend_title_pt * sc,
        color = sem$ink,
        face = "bold"
      ),
      legend.text = element_text(
        family = base_family,
        size = ty$legend_text_pt * sc,
        color = sem$ink
      ),
      legend.margin = margin(2, 2, 2, 2),
      legend.box.spacing = unit(4, "pt"),
      plot.margin = margin(t = 5, r = 6, b = 5, l = 5, unit = "pt")
    )
}

save_panel_pdf <- function(
  plot_obj,
  path,
  width_in,
  height_in,
  family = "sans",
  bg = "#FFFFFF"
) {
  family <- medai4s_resolve_family(family)
  out_dir <- dirname(path)
  if (!dir.exists(out_dir)) {
    dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)
  }
  use_cairo <- isTRUE(capabilities("cairo"))
  if (use_cairo) {
    grDevices::cairo_pdf(
      filename = path,
      width = width_in,
      height = height_in,
      family = family,
      bg = bg,
      onefile = FALSE
    )
  } else {
    grDevices::pdf(
      file = path,
      width = width_in,
      height = height_in,
      family = "Helvetica",
      bg = bg,
      useDingbats = FALSE,
      onefile = FALSE
    )
  }
  on.exit(grDevices::dev.off(), add = TRUE)
  if (inherits(plot_obj, "grob")) {
    grid::grid.newpage()
    grid::grid.draw(plot_obj)
  } else {
    print(plot_obj)
  }
  invisible(normalizePath(path, winslash = "/", mustWork = TRUE))
}
