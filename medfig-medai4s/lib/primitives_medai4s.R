# medfig-medai4s: R Native-Strength Composable Lego Primitives (Primitives 1-4)
#
# Strict compute-plot separation: every primitive accepts precomputed tidy data frames
# and returns composable ggplot / patchwork / grob objects (optionally saving exact-inch
# standalone vector PDFs when out_pdf is supplied).

suppressPackageStartupMessages({
  library(ggplot2)
  library(dplyr)
  library(tidyr)
  library(scales)
  library(grid)
  library(patchwork)
  library(cowplot)
  library(ggalluvial)
})

# =============================================================================
# PRIMITIVE 1: compose_locked_tracks() & plot_locked_forensic_matrix()
# Sub-millimeter column/row-locked multi-track assembly so legends or colorbars
# never shift shared physical axis alignment.
# =============================================================================

compose_locked_tracks <- function(
  tracks,
  ratios = NULL,
  orientation = c("vertical", "horizontal"),
  collect_guides = TRUE,
  out_pdf = NULL,
  width_in = 6.0,
  height_in = 4.2,
  family = "sans"
) {
  family <- medai4s_resolve_family(family)
  orientation <- match.arg(orientation)
  if (!is.list(tracks) || length(tracks) < 2L) {
    stop("compose_locked_tracks() requires a list of at least 2 ggplot track objects.")
  }
  n_tr <- length(tracks)
  if (is.null(ratios)) {
    ratios <- rep(1, n_tr)
  }
  if (length(ratios) != n_tr) {
    stop("ratios length must equal length(tracks).")
  }

  if (orientation == "vertical") {
    # Strip duplicate x-axis titles/text on upper tracks unless explicitly kept
    aligned <- patchwork::wrap_plots(tracks, ncol = 1L, heights = ratios)
  } else {
    aligned <- patchwork::wrap_plots(tracks, nrow = 1L, widths = ratios)
  }
  if (isTRUE(collect_guides)) {
    aligned <- aligned + patchwork::plot_layout(guides = "collect")
  }
  aligned <- aligned & theme(
    plot.background = element_rect(fill = "#FFFFFF", color = NA),
    legend.position = "right"
  )

  if (!is.null(out_pdf)) {
    save_panel_pdf(aligned, out_pdf, width_in = width_in, height_in = height_in, family = family)
  }
  aligned
}

plot_locked_forensic_matrix <- function(
  matrix_df,
  top_df = NULL,
  bottom_df = NULL,
  palette = "nature_clinical_slate",
  fill_mode = c("diverging", "sequential"),
  fill_limits = NULL,
  fill_midpoint = 0,
  fill_title = "Effect / Bias",
  top_title = "Source share",
  bottom_title = "Coverage (%)",
  panel_title = NULL,
  section_breaks = NULL,
  section_labels = NULL,
  value_digits = 2,
  show_cell_labels = TRUE,
  track_ratios = NULL,
  canvas_width_in = 7.2,
  base_family = "sans",
  out_pdf = NULL,
  width_in = 6.2,
  height_in = 4.4
) {
  fill_mode <- match.arg(fill_mode)
  base_family <- medai4s_resolve_family(base_family)
  pal <- medai4s_palette(palette)
  sem <- pal$semantic
  st <- pal$strokes
  ty <- pal$typography
  sc <- medai4s_optical_scale(canvas_width_in, ty$scale_reference_width_in)

  req_cols <- c("x", "y", "value")
  if (!all(req_cols %in% names(matrix_df))) {
    stop("matrix_df must contain columns: x, y, value")
  }

  # Preserve factor ordering deterministically
  x_levels <- if (is.factor(matrix_df$x)) levels(matrix_df$x) else unique(as.character(matrix_df$x))
  y_levels <- if (is.factor(matrix_df$y)) levels(matrix_df$y) else unique(as.character(matrix_df$y))

  mdf <- matrix_df %>%
    mutate(
      x = factor(as.character(x), levels = x_levels),
      y = factor(as.character(y), levels = rev(y_levels)),
      x_idx = as.numeric(x)
    )

  if (is.null(fill_limits)) {
    if (fill_mode == "diverging") {
      lim_abs <- max(abs(mdf$value - fill_midpoint), na.rm = TRUE)
      if (!is.finite(lim_abs) || lim_abs == 0) lim_abs <- 1
      fill_limits <- c(fill_midpoint - lim_abs, fill_midpoint + lim_abs)
    } else {
      fill_limits <- range(mdf$value, na.rm = TRUE)
      if (diff(fill_limits) == 0) fill_limits <- fill_limits + c(0, 1)
    }
  }

  scale_colors <- if (fill_mode == "diverging") pal$diverging else pal$sequential
  ramp_fn <- scales::col_numeric(
    palette = scale_colors,
    domain = fill_limits,
    na.color = sem$trough
  )
  clamped_vals <- pmin(pmax(mdf$value, fill_limits[1L]), fill_limits[2L])
  mdf$cell_hex <- ramp_fn(clamped_vals)
  mdf$txt_color <- medai4s_wcag_text(mdf$cell_hex, dark_ink = sem$ink, light_ink = "#FFFFFF")
  if ("label" %in% names(mdf)) {
    mdf$cell_label <- medai4s_format_minus(mdf$label)
  } else {
    mdf$cell_label <- medai4s_format_minus(mdf$value, digits = value_digits)
  }

  x_expand <- expansion(add = c(0.55, 0.55))
  n_x <- length(x_levels)
  lw_tile <- medai4s_pt_to_mm(st$tile_border_pt)
  lw_dash <- medai4s_pt_to_mm(st$reference_dashed_pt)

  # Central heatmap track
  p_mat <- ggplot(mdf, aes(x = x_idx, y = y, fill = value)) +
    geom_tile(color = "#FFFFFF", linewidth = lw_tile, width = 0.94, height = 0.90) +
    scale_x_continuous(
      breaks = seq_len(n_x),
      labels = x_levels,
      limits = c(0.5, n_x + 0.5),
      expand = c(0, 0)
    ) +
    scale_fill_gradientn(
      colours = scale_colors,
      limits = fill_limits,
      oob = scales::squish,
      name = fill_title,
      labels = medai4s_format_minus,
      guide = guide_colorbar(
        barwidth = unit(7, "pt"),
        barheight = unit(46, "pt"),
        display = "rectangles",
        nbin = 96,
        ticks.colour = "#FFFFFF",
        ticks.linewidth = medai4s_pt_to_mm(0.5),
        frame.colour = sem$rule,
        frame.linewidth = medai4s_pt_to_mm(0.4)
      )
    ) +
    labs(x = NULL, y = NULL) +
    theme_medai4s(palette = pal, canvas_width_in = canvas_width_in, base_family = base_family, box = TRUE) +
    theme(
      panel.border = element_rect(fill = NA, color = sem$rule, linewidth = medai4s_pt_to_mm(st$frame_box_pt)),
      axis.ticks.x = if (is.null(bottom_df)) element_line(color = sem$ink, linewidth = medai4s_pt_to_mm(st$tick_line_pt)) else element_blank(),
      axis.text.x = if (is.null(bottom_df)) element_text(angle = 32, hjust = 1, vjust = 1) else element_blank(),
      plot.margin = margin(t = 2, r = 4, b = if (is.null(bottom_df)) 4 else 1.5, l = 4, unit = "pt")
    )

  if (isTRUE(show_cell_labels)) {
    p_mat <- p_mat +
      geom_text(
        aes(label = cell_label, color = I(txt_color)),
        family = base_family,
        size = (ty$cell_label_pt * sc) / ggplot2::.pt,
        fontface = "plain"
      )
  }

  # Optional vertical dashed partitions across shared columns
  add_partitions <- function(p, include_labels = FALSE, y_top = NULL) {
    if (!is.null(section_breaks) && length(section_breaks) > 0L) {
      p <- p + geom_vline(
        xintercept = section_breaks + 0.5,
        linetype = "dashed",
        color = sem$muted_ink,
        linewidth = lw_dash
      )
    }
    if (isTRUE(include_labels) && !is.null(section_labels) && !is.null(y_top)) {
      bounds <- c(0, section_breaks, n_x)
      mids <- (bounds[-length(bounds)] + bounds[-1L]) / 2 + 0.5
      n_lab <- min(length(mids), length(section_labels))
      lab_df <- data.frame(xm = mids[seq_len(n_lab)], lab = section_labels[seq_len(n_lab)])
      p <- p + annotate(
        "text",
        x = lab_df$xm,
        y = y_top,
        label = lab_df$lab,
        family = base_family,
        fontface = "bold",
        size = (ty$annotation_pt * sc) / ggplot2::.pt,
        color = sem$muted_ink,
        vjust = 0
      )
    }
    p
  }

  p_mat <- add_partitions(p_mat, include_labels = is.null(top_df))

  tracks <- list()
  ratios <- c()

  # Optional top stacked bar / marginal decomposition track
  if (!is.null(top_df)) {
    tdf <- top_df %>%
      mutate(
        x = factor(as.character(x), levels = x_levels),
        x_idx = as.numeric(x)
      )
    has_grp <- "group" %in% names(tdf)
    if (has_grp) {
      grp_lvls <- if (is.factor(tdf$group)) levels(tdf$group) else unique(as.character(tdf$group))
      tdf$group <- factor(as.character(tdf$group), levels = grp_lvls)
      fill_vals <- setNames(rep_len(pal$discrete, length(grp_lvls)), grp_lvls)
      y_max <- tdf %>% group_by(x_idx) %>% summarise(s = sum(value, na.rm = TRUE), .groups = "drop") %>% pull(s) %>% max(na.rm = TRUE)
      p_top <- ggplot(tdf, aes(x = x_idx, y = value, fill = group)) +
        geom_col(width = 0.72, color = "#FFFFFF", linewidth = lw_tile) +
        scale_fill_manual(values = fill_vals, name = NULL)
    } else {
      y_max <- max(tdf$value, na.rm = TRUE)
      p_top <- ggplot(tdf, aes(x = x_idx, y = value)) +
        geom_col(width = 0.72, fill = pal$semantic$highlight, color = "#FFFFFF", linewidth = lw_tile)
    }
    if (!is.finite(y_max) || y_max <= 0) y_max <- 1
    p_top <- p_top +
      scale_x_continuous(
        breaks = seq_len(n_x),
        limits = c(0.5, n_x + 0.5),
        expand = c(0, 0)
      ) +
      scale_y_continuous(
        expand = expansion(mult = c(0, 0.22)),
        labels = medai4s_format_minus,
        breaks = scales::pretty_breaks(n = 3)
      ) +
      labs(x = NULL, y = top_title, title = panel_title) +
      theme_medai4s(palette = pal, canvas_width_in = canvas_width_in, base_family = base_family, grid = "y") +
      theme(
        axis.text.x = element_blank(),
        axis.ticks.x = element_blank(),
        axis.line.x = element_line(color = sem$rule, linewidth = medai4s_pt_to_mm(st$tile_border_pt)),
        plot.margin = margin(t = 4, r = 4, b = 1.5, l = 4, unit = "pt")
      )
    p_top <- add_partitions(p_top, include_labels = !is.null(section_labels), y_top = y_max * 1.07)
    tracks <- c(tracks, list(p_top))
    ratios <- c(ratios, 1.15)
  } else if (!is.null(panel_title)) {
    p_mat <- p_mat + labs(title = panel_title)
  }

  tracks <- c(tracks, list(p_mat))
  ratios <- c(ratios, max(1.8, length(y_levels) * 0.42))

  # Optional bottom locked distribution / coverage strip
  if (!is.null(bottom_df)) {
    bdf <- bottom_df %>%
      mutate(
        x = factor(as.character(x), levels = x_levels),
        x_idx = as.numeric(x)
      )
    has_bgrp <- "group" %in% names(bdf)
    if (has_bgrp) {
      b_lvls <- if (is.factor(bdf$group)) levels(bdf$group) else unique(as.character(bdf$group))
      bdf$group <- factor(as.character(bdf$group), levels = b_lvls)
      bfills <- setNames(rep_len(pal$pastel, length(b_lvls)), b_lvls)
      p_bot <- ggplot(bdf, aes(x = x_idx, y = value, fill = group)) +
        geom_col(width = 0.72, color = "#FFFFFF", linewidth = lw_tile) +
        scale_fill_manual(values = bfills, name = NULL, guide = "none")
    } else {
      p_bot <- ggplot(bdf, aes(x = x_idx, y = value)) +
        geom_col(width = 0.72, fill = pal$discrete[2L], color = "#FFFFFF", linewidth = lw_tile)
    }
    p_bot <- p_bot +
      scale_x_continuous(
        breaks = seq_len(n_x),
        labels = x_levels,
        limits = c(0.5, n_x + 0.5),
        expand = c(0, 0)
      ) +
      scale_y_continuous(
        expand = expansion(mult = c(0, 0.14)),
        labels = medai4s_format_minus,
        breaks = scales::pretty_breaks(n = 3)
      ) +
      labs(x = NULL, y = bottom_title) +
      theme_medai4s(palette = pal, canvas_width_in = canvas_width_in, base_family = base_family, grid = "y") +
      theme(
        axis.text.x = element_text(angle = 32, hjust = 1, vjust = 1),
        plot.margin = margin(t = 1.5, r = 4, b = 4, l = 4, unit = "pt")
      )
    p_bot <- add_partitions(p_bot, include_labels = FALSE)
    tracks <- c(tracks, list(p_bot))
    ratios <- c(ratios, 0.95)
  }

  if (!is.null(track_ratios)) {
    ratios <- track_ratios
  }

  compose_locked_tracks(
    tracks = tracks,
    ratios = ratios,
    orientation = "vertical",
    collect_guides = TRUE,
    out_pdf = out_pdf,
    width_in = width_in,
    height_in = height_in,
    family = base_family
  )
}


# =============================================================================
# PRIMITIVE 2: build_inline_spark_dashboard()
# Funky-row multi-cohort & benchmark leaderboard embedding modular column tracks:
# "text", "bar", "split_bar", "badge" (size x color), "mini_box", "mini_km".
# =============================================================================

build_inline_spark_dashboard <- function(
  row_df,
  columns_spec,
  row_id_col = "row_id",
  group_col = NULL,
  km_df = NULL,
  box_df = NULL,
  palette = "nature_clinical_slate",
  panel_title = NULL,
  canvas_width_in = 7.2,
  base_family = "sans",
  out_pdf = NULL,
  width_in = 7.2,
  height_in = 3.8
) {
  base_family <- medai4s_resolve_family(base_family)
  pal <- medai4s_palette(palette)
  sem <- pal$semantic
  st <- pal$strokes
  ty <- pal$typography
  sc <- medai4s_optical_scale(canvas_width_in, ty$scale_reference_width_in)

  if (!row_id_col %in% names(row_df)) {
    stop(sprintf("row_id_col '%s' not found in row_df.", row_id_col))
  }

  rows <- row_df
  rows$.row_id <- as.character(rows[[row_id_col]])
  n_rows <- nrow(rows)
  rows$.y <- rev(seq_len(n_rows))
  rows$.stripe <- ifelse(seq_len(n_rows) %% 2L == 0L, sem$trough, "#FFFFFF")

  # Optional group color strip
  if (!is.null(group_col) && group_col %in% names(rows)) {
    g_lvls <- unique(as.character(rows[[group_col]]))
    g_map <- setNames(rep_len(pal$discrete, length(g_lvls)), g_lvls)
    rows$.grp_hex <- unname(g_map[as.character(rows[[group_col]])])
  } else {
    rows$.grp_hex <- pal$discrete[1L]
  }

  y_lims <- c(0.42, n_rows + 0.58)
  txt_sz <- (ty$axis_text_pt * sc) / ggplot2::.pt
  val_sz <- (ty$cell_label_pt * sc) / ggplot2::.pt
  hdr_sz <- ty$legend_title_pt * sc

  base_track_theme <- function(title_txt, show_x_axis = FALSE) {
    theme_void(base_family = base_family) +
      theme(
        plot.background = element_rect(fill = "#FFFFFF", color = NA),
        panel.background = element_rect(fill = "#FFFFFF", color = NA),
        plot.title = element_text(
          family = base_family,
          size = hdr_sz,
          face = "bold",
          color = sem$ink,
          hjust = 0.5,
          margin = margin(b = 4)
        ),
        axis.text.x = if (show_x_axis) {
          element_text(family = base_family, size = ty$cell_label_pt * sc, color = sem$muted_ink, margin = margin(t = 2))
        } else {
          element_blank()
        },
        axis.ticks.x = if (show_x_axis) {
          element_line(color = sem$rule, linewidth = medai4s_pt_to_mm(0.4))
        } else {
          element_blank()
        },
        axis.ticks.length.x = unit(if (show_x_axis) 2 else 0, "pt"),
        plot.margin = margin(t = 4, r = 4.5, b = 5, l = 4.5, unit = "pt")
      )
  }

  add_row_stripes <- function(p, xmin, xmax) {
    p +
      geom_rect(
        data = rows,
        aes(ymin = .y - 0.46, ymax = .y + 0.46, fill = I(.stripe)),
        xmin = xmin, xmax = xmax,
        inherit.aes = FALSE
      ) +
      geom_hline(yintercept = n_rows + 0.54, color = sem$ink, linewidth = medai4s_pt_to_mm(0.50)) +
      geom_hline(yintercept = 0.44, color = sem$rule, linewidth = medai4s_pt_to_mm(0.40))
  }

  track_plots <- list()
  track_widths <- c()

  for (idx in seq_along(columns_spec)) {
    spec <- columns_spec[[idx]]
    ctype <- spec$type
    ctitle <- if (!is.null(spec$title)) spec$title else ""
    cwidth <- if (!is.null(spec$width)) spec$width else 1.0
    col_name <- spec$col

    if (ctype == "text") {
      df_col <- rows
      p <- ggplot(df_col, aes(y = .y))
      p <- add_row_stripes(p, xmin = 0, xmax = 1)
      if (!is.null(group_col) && isTRUE(spec$show_group_bar)) {
        p <- p + geom_rect(
          aes(ymin = .y - 0.34, ymax = .y + 0.34, fill = I(.grp_hex)),
          xmin = 0.01, xmax = 0.055
        )
        x_txt <- 0.09
      } else {
        x_txt <- 0.03
      }
      face_txt <- if (isTRUE(spec$bold)) "bold" else "plain"
      p <- p +
        geom_text(
          aes(x = x_txt, label = .data[[col_name]]),
          hjust = 0,
          family = base_family,
          fontface = face_txt,
          size = txt_sz,
          color = sem$ink
        ) +
        scale_x_continuous(limits = c(0, 1), expand = c(0, 0)) +
        scale_y_continuous(limits = y_lims, expand = c(0, 0)) +
        labs(title = ctitle) +
        base_track_theme(ctitle, show_x_axis = FALSE) +
        theme(plot.title = element_text(hjust = 0.05))
    } else if (ctype == "bar") {
      df_col <- rows
      vals <- as.numeric(df_col[[col_name]])
      vmax <- if (!is.null(spec$max_val)) spec$max_val else max(vals, na.rm = TRUE)
      if (!is.finite(vmax) || vmax <= 0) vmax <- 1
      fill_hex <- if (!is.null(spec$color)) spec$color else pal$discrete[1L]
      df_col$.bar_val <- vals
      df_col$.bar_lbl <- if (!is.null(spec$label_fn)) spec$label_fn(vals) else {
        if (vmax >= 100) scales::comma(round(vals)) else medai4s_format_minus(vals, digits = 2)
      }
      x_lim_hi <- vmax * 1.34
      p <- ggplot(df_col, aes(y = .y))
      p <- add_row_stripes(p, xmin = 0, xmax = x_lim_hi)
      p <- p +
        geom_rect(
          aes(xmin = 0, xmax = .bar_val, ymin = .y - 0.30, ymax = .y + 0.30),
          fill = fill_hex,
          color = "#FFFFFF",
          linewidth = medai4s_pt_to_mm(0.30)
        ) +
        geom_text(
          aes(x = .bar_val + vmax * 0.04, label = .bar_lbl),
          hjust = 0,
          family = base_family,
          size = val_sz,
          color = sem$ink
        ) +
        scale_x_continuous(
          limits = c(0, x_lim_hi),
          breaks = c(0, vmax),
          labels = c("0", if (vmax >= 100) scales::comma(round(vmax)) else medai4s_format_minus(vmax, 1)),
          expand = c(0, 0)
        ) +
        scale_y_continuous(limits = y_lims, expand = c(0, 0)) +
        labs(title = ctitle) +
        base_track_theme(ctitle, show_x_axis = TRUE)
    } else if (ctype == "split_bar") {
      # Proportional 2-segment horizontal bar (col = proportion in [0, 1])
      df_col <- rows
      prop1 <- pmin(pmax(as.numeric(df_col[[col_name]]), 0), 1)
      c1 <- if (!is.null(spec$colors) && length(spec$colors) >= 2L) spec$colors[1L] else pal$discrete[1L]
      c2 <- if (!is.null(spec$colors) && length(spec$colors) >= 2L) spec$colors[2L] else pal$pastel[3L]
      df_col$.p1 <- prop1
      df_col$.t1 <- paste0(round(prop1 * 100), "%")
      df_col$.tc1 <- medai4s_wcag_text(rep(c1, n_rows), dark_ink = sem$ink)
      p <- ggplot(df_col, aes(y = .y))
      p <- add_row_stripes(p, xmin = 0, xmax = 1)
      p <- p +
        geom_rect(aes(xmin = 0, xmax = .p1, ymin = .y - 0.30, ymax = .y + 0.30), fill = c1, color = "#FFFFFF", linewidth = medai4s_pt_to_mm(0.35)) +
        geom_rect(aes(xmin = .p1, xmax = 1, ymin = .y - 0.30, ymax = .y + 0.30), fill = c2, color = "#FFFFFF", linewidth = medai4s_pt_to_mm(0.35)) +
        geom_text(
          data = df_col %>% filter(.p1 >= 0.24),
          aes(x = .p1 / 2, y = .y, label = .t1, color = I(.tc1)),
          family = base_family,
          size = val_sz * 0.94
        ) +
        scale_x_continuous(limits = c(0, 1), breaks = c(0, 0.5, 1), labels = c("0", "50%", "100%"), expand = c(0, 0)) +
        scale_y_continuous(limits = y_lims, expand = c(0, 0)) +
        labs(title = ctitle) +
        base_track_theme(ctitle, show_x_axis = TRUE)
    } else if (ctype %in% c("badge", "tile")) {
      # Size x color dual-encoded benchmark badge or rounded score tile
      df_col <- rows
      vals <- as.numeric(df_col[[col_name]])
      dom <- if (!is.null(spec$limits)) spec$limits else range(vals, na.rm = TRUE)
      if (diff(dom) == 0) dom <- dom + c(-0.05, 0.05)
      sc_cols <- if (!is.null(spec$palette_type) && spec$palette_type == "diverging") pal$diverging else pal$sequential
      ramp <- scales::col_numeric(palette = sc_cols, domain = dom, na.color = sem$trough)
      clamped <- pmin(pmax(vals, dom[1L]), dom[2L])
      norm01 <- (clamped - dom[1L]) / diff(dom)
      df_col$.bhex <- ramp(clamped)
      df_col$.btxt <- medai4s_wcag_text(df_col$.bhex, dark_ink = sem$ink)
      digits_b <- if (!is.null(spec$digits)) spec$digits else 2
      df_col$.blbl <- medai4s_format_minus(vals, digits = digits_b)
      df_col$.rad_x <- 0.20 + 0.22 * norm01
      df_col$.rad_y <- 0.22 + 0.16 * norm01

      p <- ggplot(df_col, aes(y = .y))
      p <- add_row_stripes(p, xmin = 0, xmax = 1)
      if (ctype == "badge") {
        p <- p +
          geom_rect(
            aes(xmin = 0.5 - .rad_x, xmax = 0.5 + .rad_x, ymin = .y - .rad_y, ymax = .y + .rad_y, fill = I(.bhex)),
            color = "#FFFFFF",
            linewidth = medai4s_pt_to_mm(0.40)
          )
      } else {
        p <- p +
          geom_rect(
            aes(xmin = 0.08, xmax = 0.92, ymin = .y - 0.34, ymax = .y + 0.34, fill = I(.bhex)),
            color = "#FFFFFF",
            linewidth = medai4s_pt_to_mm(0.40)
          )
      }
      p <- p +
        geom_text(
          aes(x = 0.5, label = .blbl, color = I(.btxt)),
          family = base_family,
          size = val_sz,
          fontface = "bold"
        ) +
        scale_x_continuous(limits = c(0, 1), expand = c(0, 0)) +
        scale_y_continuous(limits = y_lims, expand = c(0, 0)) +
        labs(title = ctitle) +
        base_track_theme(ctitle, show_x_axis = FALSE)
    } else if (ctype == "mini_box") {
      if (is.null(box_df)) {
        stop("columns_spec includes type='mini_box' but box_df was not provided.")
      }
      bdf <- box_df %>%
        mutate(.row_id = as.character(.data[[row_id_col]])) %>%
        inner_join(rows %>% select(.row_id, .y, .grp_hex), by = ".row_id")
      xlims <- if (!is.null(spec$limits)) spec$limits else range(c(bdf$q05, bdf$q95), na.rm = TRUE)
      pad <- diff(xlims) * 0.08
      if (!is.finite(pad) || pad == 0) pad <- 1
      x_rng <- c(xlims[1L] - pad, xlims[2L] + pad)
      box_col <- if (!is.null(spec$color)) spec$color else pal$discrete[2L]

      p <- ggplot(bdf, aes(y = .y))
      p <- add_row_stripes(p, xmin = x_rng[1L], xmax = x_rng[2L])
      p <- p +
        geom_segment(aes(x = q05, xend = q95, y = .y, yend = .y), color = sem$muted_ink, linewidth = medai4s_pt_to_mm(0.55)) +
        geom_rect(
          aes(xmin = q25, xmax = q75, ymin = .y - 0.24, ymax = .y + 0.24),
          fill = box_col,
          color = sem$ink,
          linewidth = medai4s_pt_to_mm(0.45),
          alpha = 0.85
        ) +
        geom_segment(aes(x = median, xend = median, y = .y - 0.24, yend = .y + 0.24), color = sem$ink, linewidth = medai4s_pt_to_mm(0.95)) +
        scale_x_continuous(limits = x_rng, breaks = scales::pretty_breaks(n = 3), labels = medai4s_format_minus, expand = c(0, 0)) +
        scale_y_continuous(limits = y_lims, expand = c(0, 0)) +
        labs(title = ctitle) +
        base_track_theme(ctitle, show_x_axis = TRUE)
    } else if (ctype == "mini_km") {
      if (is.null(km_df)) {
        stop("columns_spec includes type='mini_km' but km_df was not provided.")
      }
      kdf <- km_df %>%
        mutate(.row_id = as.character(.data[[row_id_col]])) %>%
        inner_join(rows %>% select(.row_id, .y, .grp_hex), by = ".row_id") %>%
        arrange(.row_id, time)
      t_max <- if (!is.null(spec$max_time)) spec$max_time else max(kdf$time, na.rm = TRUE)
      if (!is.finite(t_max) || t_max <= 0) t_max <- 1
      kdf <- kdf %>%
        mutate(
          .y_base = .y - 0.34,
          .y_val = .y - 0.34 + 0.68 * pmin(pmax(surv, 0), 1)
        )
      km_col <- if (!is.null(spec$color)) spec$color else pal$semantic$highlight

      p <- ggplot(kdf)
      p <- add_row_stripes(p, xmin = 0, xmax = t_max)
      p <- p +
        geom_segment(
          data = rows,
          aes(x = 0, xend = t_max, y = .y - 0.34, yend = .y - 0.34),
          color = sem$rule,
          linewidth = medai4s_pt_to_mm(0.35),
          inherit.aes = FALSE
        ) +
        geom_ribbon(
          aes(x = time, ymin = .y_base, ymax = .y_val, group = .row_id),
          fill = km_col,
          alpha = 0.20
        ) +
        geom_step(
          aes(x = time, y = .y_val, group = .row_id),
          color = km_col,
          linewidth = medai4s_pt_to_mm(0.85)
        ) +
        scale_x_continuous(
          limits = c(0, t_max),
          breaks = c(0, round(t_max / 2), t_max),
          labels = medai4s_format_minus,
          expand = c(0.02, 0.02)
        ) +
        scale_y_continuous(limits = y_lims, expand = c(0, 0)) +
        labs(title = ctitle) +
        base_track_theme(ctitle, show_x_axis = TRUE)
    } else {
      stop(sprintf("Unsupported column type in build_inline_spark_dashboard(): '%s'", ctype))
    }

    track_plots[[idx]] <- p
    track_widths <- c(track_widths, cwidth)
  }

  combined <- patchwork::wrap_plots(track_plots, nrow = 1L, widths = track_widths)
  if (!is.null(panel_title)) {
    combined <- combined + patchwork::plot_annotation(
      title = panel_title,
      theme = theme(
        plot.background = element_rect(fill = "#FFFFFF", color = NA),
        plot.title = element_text(
          family = base_family,
          size = ty$panel_title_pt * sc,
          face = "bold",
          color = sem$ink,
          hjust = 0,
          margin = margin(t = 2, b = 3, l = 4)
        )
      )
    )
  }
  combined <- combined & theme(plot.background = element_rect(fill = "#FFFFFF", color = NA))

  if (!is.null(out_pdf)) {
    save_panel_pdf(combined, out_pdf, width_in = width_in, height_in = height_in, family = base_family)
  }
  combined
}


# =============================================================================
# PRIMITIVE 3: layer_semantic_gap_ribbon() & plot_semantic_gap_panel()
# Exact polygon semantic discrepancy shading between observed & reference tracks
# + bottom observation-window hard bar + truncation vertical alert dashed rules.
# =============================================================================

.expand_step_df <- function(df, x_col, y1_col, y2_col) {
  df <- df[order(df[[x_col]]), , drop = FALSE]
  n <- nrow(df)
  if (n < 2L) return(df)
  out_x <- numeric(2L * n - 1L)
  out_y1 <- numeric(2L * n - 1L)
  out_y2 <- numeric(2L * n - 1L)
  for (i in seq_len(n - 1L)) {
    out_x[2L * i - 1L] <- df[[x_col]][i]
    out_y1[2L * i - 1L] <- df[[y1_col]][i]
    out_y2[2L * i - 1L] <- df[[y2_col]][i]
    out_x[2L * i] <- df[[x_col]][i + 1L]
    out_y1[2L * i] <- df[[y1_col]][i]
    out_y2[2L * i] <- df[[y2_col]][i]
  }
  out_x[2L * n - 1L] <- df[[x_col]][n]
  out_y1[2L * n - 1L] <- df[[y1_col]][n]
  out_y2[2L * n - 1L] <- df[[y2_col]][n]
  data.frame(x = out_x, y_obs = out_y1, y_ref = out_y2)
}

layer_semantic_gap_ribbon <- function(
  df,
  x_col = "x",
  y_obs_col = "y_obs",
  y_ref_col = "y_ref",
  step = FALSE,
  palette = "nature_clinical_slate",
  obs_color = NULL,
  ref_color = NULL,
  gap_fill = NULL,
  gap_alpha = 0.42,
  obs_window = NULL,
  window_y = NULL,
  window_label = NULL,
  vlines = NULL,
  base_family = "sans",
  canvas_width_in = 7.2
) {
  base_family <- medai4s_resolve_family(base_family)
  pal <- medai4s_palette(palette)
  sem <- pal$semantic
  st <- pal$strokes
  ty <- pal$typography
  sc <- medai4s_optical_scale(canvas_width_in, ty$scale_reference_width_in)

  if (is.null(obs_color)) obs_color <- pal$semantic$alert
  if (is.null(ref_color)) ref_color <- pal$semantic$highlight
  if (is.null(gap_fill)) gap_fill <- pal$pastel[3L]

  base_df <- data.frame(
    x = df[[x_col]],
    y_obs = df[[y_obs_col]],
    y_ref = df[[y_ref_col]]
  )
  plot_df <- if (isTRUE(step)) .expand_step_df(base_df, "x", "y_obs", "y_ref") else base_df[order(base_df$x), , drop = FALSE]
  plot_df$ymin_gap <- pmin(plot_df$y_obs, plot_df$y_ref)
  plot_df$ymax_gap <- pmax(plot_df$y_obs, plot_df$y_ref)

  layers <- list(
    geom_ribbon(
      data = plot_df,
      aes(x = x, ymin = ymin_gap, ymax = ymax_gap),
      fill = gap_fill,
      alpha = gap_alpha,
      inherit.aes = FALSE
    ),
    geom_line(
      data = plot_df,
      aes(x = x, y = y_ref),
      color = ref_color,
      linewidth = medai4s_pt_to_mm(st$curve_secondary_pt),
      linetype = "solid",
      inherit.aes = FALSE
    ),
    geom_line(
      data = plot_df,
      aes(x = x, y = y_obs),
      color = obs_color,
      linewidth = medai4s_pt_to_mm(st$curve_primary_pt),
      linetype = "solid",
      inherit.aes = FALSE
    )
  )

  # Optional vertical truncation / regime alert dashed rules
  if (!is.null(vlines) && length(vlines) > 0L) {
    y_top <- max(plot_df$ymax_gap, na.rm = TRUE)
    for (vl in vlines) {
      vx <- if (is.list(vl)) vl$x else as.numeric(vl)
      vcol <- if (is.list(vl) && !is.null(vl$color)) vl$color else sem$muted_ink
      layers <- c(layers, list(
        geom_vline(
          xintercept = vx,
          linetype = "dashed",
          color = vcol,
          linewidth = medai4s_pt_to_mm(st$reference_dashed_pt)
        )
      ))
      if (is.list(vl) && !is.null(vl$label) && nzchar(vl$label)) {
        vy <- if (!is.null(vl$y)) vl$y else y_top * 0.96
        vhj <- if (!is.null(vl$hjust)) vl$hjust else -0.08
        layers <- c(layers, list(
          annotate(
            "text",
            x = vx,
            y = vy,
            label = vl$label,
            hjust = vhj,
            vjust = 1,
            family = base_family,
            size = (ty$annotation_pt * sc) / ggplot2::.pt,
            color = vcol,
            fontface = "bold"
          )
        ))
      }
    }
  }

  # Optional bottom observation-window hard bar
  if (!is.null(obs_window) && length(obs_window) == 2L) {
    y_min <- min(plot_df$ymin_gap, na.rm = TRUE)
    y_span <- max(plot_df$ymax_gap, na.rm = TRUE) - y_min
    if (!is.finite(y_span) || y_span == 0) y_span <- 1
    wy <- if (!is.null(window_y)) window_y else (y_min - 0.08 * y_span)
    layers <- c(layers, list(
      annotate(
        "segment",
        x = obs_window[1L],
        xend = obs_window[2L],
        y = wy,
        yend = wy,
        color = sem$ink,
        linewidth = medai4s_pt_to_mm(2.2),
        lineend = "butt"
      )
    ))
    if (!is.null(window_label) && nzchar(window_label)) {
      layers <- c(layers, list(
        annotate(
          "text",
          x = mean(obs_window),
          y = wy + 0.035 * y_span,
          label = window_label,
          hjust = 0.5,
          vjust = 0,
          family = base_family,
          size = (ty$cell_label_pt * sc) / ggplot2::.pt,
          color = sem$ink,
          fontface = "bold"
        )
      ))
    }
  }

  layers
}

plot_semantic_gap_panel <- function(
  df,
  x_col = "x",
  y_obs_col = "y_obs",
  y_ref_col = "y_ref",
  obs_label = "Observed",
  ref_label = "Expected / Reference",
  gap_label = NULL,
  step = FALSE,
  obs_window = NULL,
  window_label = "Observation window",
  vlines = NULL,
  x_title = "Time / Age",
  y_title = "Rate / Cumulative risk",
  panel_title = NULL,
  palette = "nature_clinical_slate",
  canvas_width_in = 7.2,
  base_family = "sans",
  out_pdf = NULL,
  width_in = 3.6,
  height_in = 2.8
) {
  base_family <- medai4s_resolve_family(base_family)
  pal <- medai4s_palette(palette)
  sem <- pal$semantic
  ty <- pal$typography
  sc <- medai4s_optical_scale(canvas_width_in, ty$scale_reference_width_in)

  obs_col <- sem$alert
  ref_col <- sem$highlight

  df_ord <- df[order(df[[x_col]]), , drop = FALSE]
  y_all <- c(df_ord[[y_obs_col]], df_ord[[y_ref_col]])
  y_min <- min(y_all, na.rm = TRUE)
  y_max <- max(y_all, na.rm = TRUE)
  y_span <- max(y_max - y_min, 1e-6)
  wy <- if (!is.null(obs_window)) (y_min - 0.12 * y_span) else NULL

  p <- ggplot() +
    layer_semantic_gap_ribbon(
      df = df_ord,
      x_col = x_col,
      y_obs_col = y_obs_col,
      y_ref_col = y_ref_col,
      step = step,
      palette = pal,
      obs_color = obs_col,
      ref_color = ref_col,
      obs_window = obs_window,
      window_y = wy,
      window_label = window_label,
      vlines = vlines,
      base_family = base_family,
      canvas_width_in = canvas_width_in
    )

  # Clean direct end-of-line labels (no clunky legend box)
  x_last <- tail(df_ord[[x_col]], 1L)
  y_obs_last <- tail(df_ord[[y_obs_col]], 1L)
  y_ref_last <- tail(df_ord[[y_ref_col]], 1L)
  # Separate slightly if end labels are too close vertically
  if (abs(y_obs_last - y_ref_last) < 0.08 * y_span) {
    mid_y <- 0.5 * (y_obs_last + y_ref_last)
    if (y_obs_last >= y_ref_last) {
      y_obs_last <- mid_y + 0.05 * y_span
      y_ref_last <- mid_y - 0.05 * y_span
    } else {
      y_obs_last <- mid_y - 0.05 * y_span
      y_ref_last <- mid_y + 0.05 * y_span
    }
  }
  x_span <- diff(range(df_ord[[x_col]], na.rm = TRUE))
  if (!is.finite(x_span) || x_span == 0) x_span <- 1

  p <- p +
    annotate(
      "text",
      x = x_last + 0.025 * x_span,
      y = y_obs_last,
      label = obs_label,
      hjust = 0,
      vjust = 0.5,
      family = base_family,
      size = (ty$annotation_pt * sc) / ggplot2::.pt,
      color = obs_col,
      fontface = "bold"
    ) +
    annotate(
      "text",
      x = x_last + 0.025 * x_span,
      y = y_ref_last,
      label = ref_label,
      hjust = 0,
      vjust = 0.5,
      family = base_family,
      size = (ty$annotation_pt * sc) / ggplot2::.pt,
      color = ref_col,
      fontface = "bold"
    )

  if (!is.null(gap_label) && nzchar(gap_label)) {
    diffs <- abs(df_ord[[y_obs_col]] - df_ord[[y_ref_col]])
    # Avoid placing the gap callout directly on top of a vertical dashed rule if alternatives exist
    cand_idx <- order(diffs, decreasing = TRUE)
    idx_pick <- cand_idx[1L]
    if (!is.null(vlines) && length(vlines) > 0L) {
      vx_all <- vapply(vlines, function(v) if (is.list(v)) as.numeric(v$x) else as.numeric(v), numeric(1))
      for (ci in cand_idx) {
        if (all(abs(df_ord[[x_col]][ci] - vx_all) > 0.06 * x_span) && diffs[ci] >= 0.75 * max(diffs)) {
          idx_pick <- ci
          break
        }
      }
    }
    p <- p + annotate(
      "label",
      x = df_ord[[x_col]][idx_pick],
      y = 0.5 * (df_ord[[y_obs_col]][idx_pick] + df_ord[[y_ref_col]][idx_pick]),
      label = gap_label,
      hjust = 0.5,
      vjust = 0.5,
      family = base_family,
      size = (ty$cell_label_pt * sc) / ggplot2::.pt,
      color = sem$ink,
      fontface = "italic",
      fill = scales::alpha("#FFFFFF", 0.78),
      linewidth = 0,
      label.padding = unit(0.14, "lines")
    )
  }

  x_rng <- range(df_ord[[x_col]], na.rm = TRUE)
  p <- p +
    scale_x_continuous(
      limits = c(x_rng[1L], x_rng[2L] + 0.28 * x_span),
      breaks = scales::pretty_breaks(n = 5),
      labels = medai4s_format_minus,
      expand = c(0.02, 0)
    ) +
    scale_y_continuous(
      limits = c(if (!is.null(wy)) wy - 0.04 * y_span else y_min, y_max + 0.10 * y_span),
      breaks = scales::pretty_breaks(n = 5),
      labels = medai4s_format_minus
    ) +
    labs(x = x_title, y = y_title, title = panel_title) +
    theme_medai4s(palette = pal, canvas_width_in = canvas_width_in, base_family = base_family, grid = "y")

  if (!is.null(out_pdf)) {
    save_panel_pdf(p, out_pdf, width_in = width_in, height_in = height_in, family = base_family)
  }
  p
}


# =============================================================================
# PRIMITIVE 4A: plot_dual_alluvial()
# Native ggalluvial multi-stage evidence/patient flow with synchronized dual
# left absolute-count axis and right 0-100% percentage axis + WCAG stratum labels.
# =============================================================================

plot_dual_alluvial <- function(
  lodes_df,
  axis_col = "stage",
  stratum_col = "stratum",
  alluvium_col = "alluvium",
  freq_col = "freq",
  fill_col = NULL,
  stage_brackets = NULL,
  left_y_title = "Patients (n)",
  right_y_title = "Cohort share (%)",
  panel_title = NULL,
  palette = "natmed_amber_teal",
  min_label_frac = 0.075,
  canvas_width_in = 7.2,
  base_family = "sans",
  out_pdf = NULL,
  width_in = 4.6,
  height_in = 3.2
) {
  base_family <- medai4s_resolve_family(base_family)
  pal <- medai4s_palette(palette)
  sem <- pal$semantic
  st <- pal$strokes
  ty <- pal$typography
  sc <- medai4s_optical_scale(canvas_width_in, ty$scale_reference_width_in)

  if (is.null(fill_col)) fill_col <- stratum_col
  df <- lodes_df
  df$.stage <- if (is.factor(df[[axis_col]])) df[[axis_col]] else factor(as.character(df[[axis_col]]), levels = unique(as.character(df[[axis_col]])))
  df$.stratum <- if (is.factor(df[[stratum_col]])) df[[stratum_col]] else factor(as.character(df[[stratum_col]]), levels = unique(as.character(df[[stratum_col]])))
  df$.alluv <- as.character(df[[alluvium_col]])
  df$.freq <- as.numeric(df[[freq_col]])
  df$.fill_stratum <- factor(as.character(df[[fill_col]]), levels = unique(as.character(df[[fill_col]])))
  # Assign a constant per-alluvium flow fill from its first stage to avoid ggalluvial diffusion warnings
  first_stage <- levels(df$.stage)[1L]
  flow_map <- df %>%
    filter(.stage == first_stage) %>%
    group_by(.alluv) %>%
    summarise(.flow_fill = first(as.character(.fill_stratum)), .groups = "drop")
  df <- df %>%
    left_join(flow_map, by = ".alluv") %>%
    mutate(.flow_fill = factor(.flow_fill, levels = levels(df$.fill_stratum)))

  stage_totals <- df %>% group_by(.stage) %>% summarise(tot = sum(.freq, na.rm = TRUE), .groups = "drop")
  total_n <- max(stage_totals$tot, na.rm = TRUE)
  if (!is.finite(total_n) || total_n <= 0) total_n <- 1

  fill_lvls <- levels(df$.fill_stratum)
  fill_map <- setNames(rep_len(c(pal$discrete, pal$pastel), length(fill_lvls)), fill_lvls)

  # Precompute exact stratum centroids matching ggplot2/ggalluvial bottom-to-top factor stack
  wrap_strat <- function(s) paste(strwrap(as.character(s), width = 16), collapse = "\n")
  strat_pos <- df %>%
    group_by(.stage, .stratum) %>%
    summarise(
      n_val = sum(.freq, na.rm = TRUE),
      fill_key = first(as.character(.fill_stratum)),
      .groups = "drop"
    ) %>%
    group_by(.stage) %>%
    arrange(.stage, desc(.stratum)) %>%
    mutate(
      ymax = cumsum(n_val),
      ymin = ymax - n_val,
      ymid = 0.5 * (ymin + ymax),
      frac = n_val / total_n,
      hex = unname(fill_map[fill_key]),
      tcol = medai4s_wcag_text(hex, dark_ink = sem$ink),
      wrapped = ifelse(frac < 0.13, as.character(.stratum), vapply(as.character(.stratum), wrap_strat, character(1))),
      lbl = ifelse(frac >= min_label_frac, paste0(wrapped, "\n", scales::comma(round(n_val))), "")
    ) %>%
    ungroup()

  y_top_expand <- if (!is.null(stage_brackets) && length(stage_brackets) > 0L) 0.16 else 0.06

  p <- ggplot(df, aes(x = .stage, stratum = .stratum, alluvium = .alluv, y = .freq)) +
    ggalluvial::geom_alluvium(
      aes(fill = .flow_fill),
      width = 0.36,
      alpha = 0.46,
      knot.pos = 0.38,
      color = NA
    ) +
    ggalluvial::geom_stratum(
      aes(fill = .fill_stratum),
      width = 0.36,
      color = "#FFFFFF",
      linewidth = medai4s_pt_to_mm(st$tile_border_pt)
    ) +
    geom_text(
      data = strat_pos %>% filter(nzchar(lbl)),
      aes(x = .stage, y = ymid, label = lbl, color = I(tcol)),
      inherit.aes = FALSE,
      family = base_family,
      size = (ty$cell_label_pt * sc) / ggplot2::.pt,
      fontface = "bold",
      lineheight = 0.92
    ) +
    scale_fill_manual(values = fill_map, guide = "none") +
    scale_x_discrete(expand = expansion(add = c(0.28, 0.28))) +
    scale_y_continuous(
      name = left_y_title,
      limits = c(0, total_n * (1 + y_top_expand)),
      breaks = scales::pretty_breaks(n = 5),
      labels = scales::comma,
      expand = c(0, 0),
      sec.axis = sec_axis(
        transform = ~ (. / total_n) * 100,
        name = right_y_title,
        breaks = c(0, 25, 50, 75, 100),
        labels = function(z) paste0(round(z), "%")
      )
    ) +
    labs(x = NULL, title = panel_title) +
    theme_medai4s(palette = pal, canvas_width_in = canvas_width_in, base_family = base_family, grid = "y") +
    theme(
      axis.line.y.right = element_line(color = sem$ink, linewidth = medai4s_pt_to_mm(st$axis_line_pt)),
      axis.ticks.y.right = element_line(color = sem$ink, linewidth = medai4s_pt_to_mm(st$tick_line_pt)),
      axis.title.y.right = element_text(angle = 90, vjust = 0.5, margin = margin(l = 5))
    )

  # Optional top stage span brackets (list of list(x1=1, x2=2, label="..."))
  if (!is.null(stage_brackets) && length(stage_brackets) > 0L) {
    yb <- total_n * 1.055
    tick_h <- total_n * 0.025
    for (br in stage_brackets) {
      p <- p +
        annotate("segment", x = br$x1, xend = br$x2, y = yb, yend = yb, color = sem$muted_ink, linewidth = medai4s_pt_to_mm(0.5)) +
        annotate("segment", x = br$x1, xend = br$x1, y = yb, yend = yb - tick_h, color = sem$muted_ink, linewidth = medai4s_pt_to_mm(0.5)) +
        annotate("segment", x = br$x2, xend = br$x2, y = yb, yend = yb - tick_h, color = sem$muted_ink, linewidth = medai4s_pt_to_mm(0.5)) +
        annotate(
          "text",
          x = 0.5 * (br$x1 + br$x2),
          y = yb + total_n * 0.032,
          label = br$label,
          family = base_family,
          size = (ty$annotation_pt * sc) / ggplot2::.pt,
          fontface = "bold",
          color = sem$muted_ink,
          vjust = 0
        )
    }
  }

  if (!is.null(out_pdf)) {
    save_panel_pdf(p, out_pdf, width_in = width_in, height_in = height_in, family = base_family)
  }
  p
}


# =============================================================================
# PRIMITIVE 4B: plot_radial_callout_donut()
# Center-hollow embedded summary/legend + collision-free bent radial callouts.
# =============================================================================

.solve_nonoverlap_y <- function(y_raw, min_gap = 0.24, y_lo = -1.25, y_hi = 1.25) {
  n <- length(y_raw)
  if (n <= 1L) return(y_raw)
  ord <- order(y_raw)
  ys <- y_raw[ord]
  for (iter in seq_len(25L)) {
    for (i in seq_len(n - 1L)) {
      gap <- ys[i + 1L] - ys[i]
      if (gap < min_gap) {
        shift <- 0.5 * (min_gap - gap)
        ys[i] <- ys[i] - shift
        ys[i + 1L] <- ys[i + 1L] + shift
      }
    }
    if (ys[1L] < y_lo) {
      d <- y_lo - ys[1L]
      ys <- ys + d
    }
    if (ys[n] > y_hi) {
      d <- ys[n] - y_hi
      ys <- ys - d
    }
  }
  out <- numeric(n)
  out[ord] <- ys
  out
}

plot_radial_callout_donut <- function(
  df,
  category_col = "category",
  count_col = "count",
  center_title = NULL,
  center_subtitle = NULL,
  panel_title = NULL,
  palette = "natmed_amber_teal",
  inner_r = 0.56,
  outer_r = 0.94,
  canvas_width_in = 7.2,
  base_family = "sans",
  out_pdf = NULL,
  width_in = 3.8,
  height_in = 3.0
) {
  base_family <- medai4s_resolve_family(base_family)
  pal <- medai4s_palette(palette)
  sem <- pal$semantic
  st <- pal$strokes
  ty <- pal$typography
  sc <- medai4s_optical_scale(canvas_width_in, ty$scale_reference_width_in)

  dat <- data.frame(
    category = as.character(df[[category_col]]),
    count = as.numeric(df[[count_col]]),
    stringsAsFactors = FALSE
  )
  dat <- dat[dat$count > 0, , drop = FALSE]
  total_n <- sum(dat$count)
  dat$frac <- dat$count / total_n
  dat$pct_str <- sprintf("%.1f%%", dat$frac * 100)
  dat$hex <- rep_len(c(pal$discrete, pal$pastel), nrow(dat))

  # Angles start at 12 o'clock (pi/2) going clockwise
  cum_end <- cumsum(dat$frac)
  cum_start <- c(0, head(cum_end, -1L))
  dat$theta_start <- pi / 2 - 2 * pi * cum_start
  dat$theta_end <- pi / 2 - 2 * pi * cum_end
  dat$theta_mid <- 0.5 * (dat$theta_start + dat$theta_end)

  # Build smooth vector polygon per wedge in Cartesian coordinates (zero coord_polar quirks!)
  poly_list <- vector("list", nrow(dat))
  for (i in seq_len(nrow(dat))) {
    n_arc <- max(16L, ceiling(abs(dat$theta_start[i] - dat$theta_end[i]) * 45))
    th <- seq(dat$theta_start[i], dat$theta_end[i], length.out = n_arc)
    px <- c(outer_r * cos(th), rev(inner_r * cos(th)))
    py <- c(outer_r * sin(th), rev(inner_r * sin(th)))
    poly_list[[i]] <- data.frame(
      id = i,
      x = px,
      y = py,
      hex = dat$hex[i],
      stringsAsFactors = FALSE
    )
  }
  poly_df <- bind_rows(poly_list)

  # Radial anchor, elbow, and non-overlapping label positions (left vs right hemisphere)
  dat$x_anchor <- (outer_r + 0.02) * cos(dat$theta_mid)
  dat$y_anchor <- (outer_r + 0.02) * sin(dat$theta_mid)
  dat$x_elbow <- (outer_r + 0.16) * cos(dat$theta_mid)
  dat$y_elbow <- (outer_r + 0.16) * sin(dat$theta_mid)
  dat$side <- ifelse(cos(dat$theta_mid) >= 0, 1, -1)

  dat$y_label <- dat$y_elbow
  right_idx <- which(dat$side > 0)
  left_idx <- which(dat$side < 0)
  # Keep 2-line callouts (category / count (%)) with generous vertical spacing so 6-8 slices never collide
  max_side_n <- max(length(right_idx), length(left_idx), 1L)
  y_span_lim <- max(1.22, min(1.52, 0.24 * max_side_n + 0.10))
  min_y_gap <- min(0.36, (2 * y_span_lim) / max(max_side_n + 0.2, 1))
  if (length(right_idx) > 0L) {
    dat$y_label[right_idx] <- .solve_nonoverlap_y(dat$y_elbow[right_idx], min_gap = min_y_gap, y_lo = -y_span_lim, y_hi = y_span_lim)
  }
  if (length(left_idx) > 0L) {
    dat$y_label[left_idx] <- .solve_nonoverlap_y(dat$y_elbow[left_idx], min_gap = min_y_gap, y_lo = -y_span_lim, y_hi = y_span_lim)
  }
  dat$x_end <- dat$side * (outer_r + 0.28)
  dat$x_txt <- dat$side * (outer_r + 0.33)
  dat$hjust_val <- ifelse(dat$side > 0, 0, 1)
  dat$callout <- paste0(dat$category, "\n", scales::comma(round(dat$count)), " (", dat$pct_str, ")")
  max_line_ch <- max(unlist(lapply(strsplit(dat$callout, "\n", fixed = TRUE), nchar)), na.rm = TRUE)
  x_half_lim <- max(2.65, outer_r + 0.42 + max_line_ch * 0.078)

  if (is.null(center_title)) center_title <- paste0("N = ", scales::comma(round(total_n)))

  p <- ggplot() +
    geom_polygon(
      data = poly_df,
      aes(x = x, y = y, group = id, fill = I(hex)),
      color = "#FFFFFF",
      linewidth = medai4s_pt_to_mm(0.80)
    ) +
    # Radial bent leader segments (anchor -> elbow -> horizontal shelf)
    geom_segment(
      data = dat,
      aes(x = x_anchor, y = y_anchor, xend = x_elbow, yend = y_label),
      color = sem$muted_ink,
      linewidth = medai4s_pt_to_mm(0.45)
    ) +
    geom_segment(
      data = dat,
      aes(x = x_elbow, y = y_label, xend = x_end, yend = y_label),
      color = sem$muted_ink,
      linewidth = medai4s_pt_to_mm(0.45)
    ) +
    geom_point(
      data = dat,
      aes(x = x_anchor, y = y_anchor, fill = I(hex)),
      shape = 21,
      size = 1.5,
      color = "#FFFFFF",
      stroke = 0.35
    ) +
    geom_text(
      data = dat,
      aes(x = x_txt, y = y_label, label = callout, hjust = hjust_val),
      family = base_family,
      size = (ty$cell_label_pt * sc) / ggplot2::.pt,
      color = sem$ink,
      lineheight = 0.96
    ) +
    # Center hollow embedded callout capsule
    annotate(
      "text",
      x = 0,
      y = if (!is.null(center_subtitle)) 0.15 else 0,
      label = center_title,
      family = base_family,
      size = (ty$axis_title_pt * sc * 1.02) / ggplot2::.pt,
      fontface = "bold",
      color = sem$ink
    )

  if (!is.null(center_subtitle) && nzchar(center_subtitle)) {
    p <- p + annotate(
      "text",
      x = 0,
      y = -0.19,
      label = center_subtitle,
      family = base_family,
      size = (ty$cell_label_pt * sc * 0.90) / ggplot2::.pt,
      color = sem$muted_ink,
      lineheight = 0.95
    )
  }

  p <- p +
    coord_fixed(xlim = c(-x_half_lim, x_half_lim), ylim = c(-(y_span_lim + 0.16), y_span_lim + 0.16), clip = "off") +
    labs(title = panel_title) +
    theme_void(base_family = base_family) +
    theme(
      plot.background = element_rect(fill = "#FFFFFF", color = NA),
      panel.background = element_rect(fill = "#FFFFFF", color = NA),
      plot.title = element_text(
        family = base_family,
        size = ty$panel_title_pt * sc,
        face = "bold",
        color = sem$ink,
        hjust = 0,
        margin = margin(b = 3, l = 4)
      ),
      plot.margin = margin(t = 4, r = 6, b = 4, l = 6, unit = "pt")
    )

  if (!is.null(out_pdf)) {
    save_panel_pdf(p, out_pdf, width_in = width_in, height_in = height_in, family = base_family)
  }
  p
}
