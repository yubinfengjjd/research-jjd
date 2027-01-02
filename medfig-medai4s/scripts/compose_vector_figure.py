"""Compose atomic vector panel PDFs into a lossless medfig-medai4s publication figure."""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path
from typing import Any

import pymupdf
from PIL import Image, ImageDraw, ImageFont

HEX6_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
POINTS_PER_INCH = 72.0
CANVAS_TOLERANCE_PT = 1.0
CONTACT_TITLE_STRIP_PX = 28
CONTACT_GUTTER_PX = 16
CONTACT_TITLE_PAD_X = 10
CONTACT_DARK_SLATE = "#33404D"
CONTACT_GUTTER_FILL = "#E7ECEF"


def _finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _nonempty_string(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _hex_to_rgb01(hex_color: str) -> tuple[float, float, float]:
    if not isinstance(hex_color, str) or not HEX6_RE.match(hex_color.strip()):
        raise ValueError(f"panel_letter_color must be a 6-digit hex color, got {hex_color!r}")
    h = hex_color.strip()[1:]
    return tuple(int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4))  # type: ignore[return-value]


def _read_manifest(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("manifest root must be an object")
    return data


def _validate_manifest(manifest: dict[str, Any], manifest_path: Path) -> dict[str, Any]:
    figure_id = manifest.get("figure_id")
    if not _nonempty_string(figure_id):
        raise ValueError("figure_id must be a non-empty string")

    canvas = manifest.get("canvas_in")
    if not isinstance(canvas, dict):
        raise ValueError("canvas_in must be an object with width and height")
    width_in = canvas.get("width")
    height_in = canvas.get("height")
    if not _finite_number(width_in) or float(width_in) <= 0:
        raise ValueError("canvas_in.width must be a positive finite number")
    if not _finite_number(height_in) or float(height_in) <= 0:
        raise ValueError("canvas_in.height must be a positive finite number")

    panel_letter_pt = manifest.get("panel_letter_pt", 8.0)
    if not _finite_number(panel_letter_pt) or float(panel_letter_pt) <= 0:
        raise ValueError("panel_letter_pt must be a positive finite number")
    panel_letter_bold = manifest.get("panel_letter_bold", True)
    if not isinstance(panel_letter_bold, bool):
        raise ValueError("panel_letter_bold must be a boolean")
    panel_letter_color = manifest.get("panel_letter_color", "#1A1F24")
    letter_rgb = _hex_to_rgb01(panel_letter_color)

    panels_raw = manifest.get("panels")
    if not isinstance(panels_raw, list) or not panels_raw:
        raise ValueError("panels must be a non-empty list")

    panels: list[dict[str, Any]] = []
    for idx, raw in enumerate(panels_raw):
        where = f"panels[{idx}]"
        if not isinstance(raw, dict):
            raise ValueError(f"{where} must be an object")
        panel_id = raw.get("id")
        if not _nonempty_string(panel_id):
            raise ValueError(f"{where}.id must be a non-empty string")
        pdf_value = raw.get("pdf")
        if not _nonempty_string(pdf_value):
            raise ValueError(f"{where}.pdf must be a non-empty string")
        x_in = raw.get("x_in")
        y_in = raw.get("y_in")
        if not _finite_number(x_in):
            raise ValueError(f"{where}.x_in must be a finite number")
        if not _finite_number(y_in):
            raise ValueError(f"{where}.y_in must be a finite number")
        label = raw.get("label", "")
        if label is None:
            label = ""
        if not isinstance(label, str):
            raise ValueError(f"{where}.label must be a string when provided")
        label_dx_in = raw.get("label_dx_in", -0.14)
        label_dy_in = raw.get("label_dy_in", 0.02)
        if not _finite_number(label_dx_in):
            raise ValueError(f"{where}.label_dx_in must be a finite number")
        if not _finite_number(label_dy_in):
            raise ValueError(f"{where}.label_dy_in must be a finite number")

        pdf_path = Path(pdf_value)
        if not pdf_path.is_absolute():
            pdf_path = (manifest_path.parent / pdf_path).resolve()
        if not pdf_path.is_file():
            raise ValueError(f"{where}.pdf does not exist: {pdf_path}")

        panels.append(
            {
                "id": panel_id.strip(),
                "pdf": pdf_path,
                "x_in": float(x_in),
                "y_in": float(y_in),
                "label": label,
                "label_dx_in": float(label_dx_in),
                "label_dy_in": float(label_dy_in),
            }
        )

    return {
        "figure_id": figure_id.strip(),
        "canvas_in": {"width": float(width_in), "height": float(height_in)},
        "panel_letter_pt": float(panel_letter_pt),
        "panel_letter_bold": panel_letter_bold,
        "panel_letter_color": panel_letter_color,
        "panel_letter_rgb": letter_rgb,
        "panels": panels,
    }


def _load_and_validate_panels(config: dict[str, Any]) -> list[dict[str, Any]]:
    canvas_w_pt = config["canvas_in"]["width"] * POINTS_PER_INCH
    canvas_h_pt = config["canvas_in"]["height"] * POINTS_PER_INCH
    loaded: list[dict[str, Any]] = []
    sources: list[pymupdf.Document] = []
    try:
        for panel in config["panels"]:
            src = pymupdf.open(panel["pdf"])
            sources.append(src)
            if src.page_count < 1:
                raise ValueError(f"panel '{panel['id']}' PDF has no pages: {panel['pdf']}")
            src_page = src[0]
            pw = float(src_page.rect.width)
            ph = float(src_page.rect.height)
            if not math.isfinite(pw) or not math.isfinite(ph) or pw <= 0 or ph <= 0:
                raise ValueError(f"panel '{panel['id']}' PDF page has invalid physical dimensions")
            x0 = panel["x_in"] * POINTS_PER_INCH
            y0 = panel["y_in"] * POINTS_PER_INCH
            x1 = x0 + pw
            y1 = y0 + ph
            if (
                x0 < -CANVAS_TOLERANCE_PT
                or y0 < -CANVAS_TOLERANCE_PT
                or x1 > canvas_w_pt + CANVAS_TOLERANCE_PT
                or y1 > canvas_h_pt + CANVAS_TOLERANCE_PT
            ):
                raise ValueError(
                    f"panel '{panel['id']}' rect [{x0:.3f}, {y0:.3f}, {x1:.3f}, {y1:.3f}] pt "
                    f"clips outside canvas [{0:.3f}, {0:.3f}, {canvas_w_pt:.3f}, {canvas_h_pt:.3f}] pt"
                )
            loaded.append({**panel, "src": src, "pw": pw, "ph": ph, "rect_pt": [x0, y0, x1, y1]})
    except Exception:
        for src in sources:
            try:
                src.close()
            except Exception:
                pass
        raise
    return loaded


def _render_contact_sheet(
    figure_png: Path,
    out_path: Path,
    panels: list[dict[str, Any]],
    dpi: int,
    contact_cols: int,
) -> None:
    base = Image.open(figure_png).convert("RGB")
    scale = dpi / POINTS_PER_INCH
    try:
        font = ImageFont.load_default(size=15)
    except TypeError:
        font = ImageFont.load_default()
    probe = Image.new("RGB", (10, 10), "white")
    probe_draw = ImageDraw.Draw(probe)

    tiles: list[Image.Image] = []
    for panel in panels:
        x0, y0, x1, y1 = panel["rect_pt"]
        left = int(round(x0 * scale))
        top = int(round(y0 * scale))
        right = int(round(x1 * scale))
        bottom = int(round(y1 * scale))
        crop = base.crop((left, top, right, bottom))
        title = f"Panel {panel['id']} ({crop.width}x{crop.height} px)"
        bbox = probe_draw.textbbox((0, 0), title, font=font)
        text_w = bbox[2] - bbox[0]
        text_h = bbox[3] - bbox[1]
        tile_w = max(crop.width, text_w + 2 * CONTACT_TITLE_PAD_X)
        tile_h = CONTACT_TITLE_STRIP_PX + crop.height
        tile = Image.new("RGB", (tile_w, tile_h), "white")
        tile_draw = ImageDraw.Draw(tile)
        tile_draw.rectangle((0, 0, tile_w, CONTACT_TITLE_STRIP_PX), fill=CONTACT_DARK_SLATE)
        text_x = max(CONTACT_TITLE_PAD_X, (tile_w - text_w) // 2)
        text_y = max(1, (CONTACT_TITLE_STRIP_PX - text_h) // 2 - bbox[1])
        tile_draw.text((text_x, text_y), title, fill="#FFFFFF", font=font)
        tile.paste(crop, ((tile_w - crop.width) // 2, CONTACT_TITLE_STRIP_PX))
        tiles.append(tile)

    cols = max(1, min(contact_cols, len(tiles)))
    rows = int(math.ceil(len(tiles) / cols))
    col_widths = [0] * cols
    row_heights = [0] * rows
    for idx, tile in enumerate(tiles):
        col = idx % cols
        row = idx // cols
        col_widths[col] = max(col_widths[col], tile.width)
        row_heights[row] = max(row_heights[row], tile.height)

    margin = CONTACT_GUTTER_PX
    sheet_w = 2 * margin + sum(col_widths) + CONTACT_GUTTER_PX * max(0, cols - 1)
    sheet_h = 2 * margin + sum(row_heights) + CONTACT_GUTTER_PX * max(0, rows - 1)
    sheet = Image.new("RGB", (sheet_w, sheet_h), CONTACT_GUTTER_FILL)

    x_offsets = [margin]
    for col in range(1, cols):
        x_offsets.append(x_offsets[-1] + col_widths[col - 1] + CONTACT_GUTTER_PX)
    y_offsets = [margin]
    for row in range(1, rows):
        y_offsets.append(y_offsets[-1] + row_heights[row - 1] + CONTACT_GUTTER_PX)

    for idx, tile in enumerate(tiles):
        sheet.paste(tile, (x_offsets[idx % cols], y_offsets[idx // cols]))
    sheet.save(out_path, format="PNG")
    base.close()


def compose(manifest_path: Path, out_dir: Path, dpi: int, contact_cols: int) -> dict[str, Any]:
    manifest = _read_manifest(manifest_path)
    config = _validate_manifest(manifest, manifest_path)
    loaded = _load_and_validate_panels(config)

    canvas_w_in = config["canvas_in"]["width"]
    canvas_h_in = config["canvas_in"]["height"]
    canvas_w_pt = canvas_w_in * POINTS_PER_INCH
    canvas_h_pt = canvas_h_in * POINTS_PER_INCH

    out_doc = pymupdf.open()
    page = out_doc.new_page(width=canvas_w_pt, height=canvas_h_pt)
    page.draw_rect(pymupdf.Rect(0, 0, canvas_w_pt, canvas_h_pt), color=None, fill=(1.0, 1.0, 1.0))

    fontname = "hebo" if config["panel_letter_bold"] else "helv"
    letter_pt = config["panel_letter_pt"]
    for panel in loaded:
        x0, y0, x1, y1 = panel["rect_pt"]
        page.show_pdf_page(pymupdf.Rect(x0, y0, x1, y1), panel["src"], 0)
        if panel["label"]:
            label_x = x0 + panel["label_dx_in"] * POINTS_PER_INCH
            label_y = y0 + panel["label_dy_in"] * POINTS_PER_INCH + letter_pt
            page.insert_text(
                (label_x, label_y),
                panel["label"],
                fontsize=letter_pt,
                fontname=fontname,
                color=config["panel_letter_rgb"],
            )

    zoom = dpi / POINTS_PER_INCH
    pixmap = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)

    out_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = out_dir / "figure.pdf"
    png_path = out_dir / "figure.png"
    bboxes_path = out_dir / "panel_bboxes.json"
    contact_path = out_dir / "contact_sheet.png"

    out_doc.save(pdf_path, deflate=True)
    pixmap.save(png_path)

    bbox_panels = []
    for panel in loaded:
        x0, y0, x1, y1 = panel["rect_pt"]
        bbox_panels.append(
            {
                "id": panel["id"],
                "bbox_norm": [
                    round(x0 / canvas_w_pt, 4),
                    round(y0 / canvas_h_pt, 4),
                    round((x1 - x0) / canvas_w_pt, 4),
                    round((y1 - y0) / canvas_h_pt, 4),
                ],
                "rect_pt": [round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)],
                "scale_x": 1.0,
                "scale_y": 1.0,
            }
        )
    bbox_doc = {
        "figure_id": config["figure_id"],
        "canvas_in": config["canvas_in"],
        "dpi": dpi,
        "panels": bbox_panels,
    }
    bboxes_path.write_text(json.dumps(bbox_doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    _render_contact_sheet(png_path, contact_path, loaded, dpi, contact_cols)

    for panel in loaded:
        panel["src"].close()
    out_doc.close()

    return {
        "figure_pdf": str(pdf_path),
        "figure_png": str(png_path),
        "panel_bboxes": str(bboxes_path),
        "contact_sheet": str(contact_path),
        "png_width": pixmap.width,
        "png_height": pixmap.height,
        "panel_count": len(loaded),
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Compose atomic vector panel PDFs at exact 1.000000 translation into a publication figure."
    )
    parser.add_argument("--manifest", required=True, help="Path to composition manifest JSON")
    parser.add_argument("--out-dir", required=True, help="Output directory for figure assets")
    parser.add_argument("--dpi", type=int, default=600, help="PNG rasterization DPI (default: 600)")
    parser.add_argument("--contact-cols", type=int, default=2, help="Contact sheet column count (default: 2)")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.dpi <= 0:
        print("compose_vector_figure: error: --dpi must be positive", file=sys.stderr)
        return 1
    if args.contact_cols <= 0:
        print("compose_vector_figure: error: --contact-cols must be positive", file=sys.stderr)
        return 1
    try:
        result = compose(Path(args.manifest), Path(args.out_dir), args.dpi, args.contact_cols)
    except Exception as exc:
        print(f"compose_vector_figure: error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
