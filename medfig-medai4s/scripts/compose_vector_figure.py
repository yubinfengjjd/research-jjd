"""Compose atomic vector panel PDFs into a lossless medfig-medai4s publication figure."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import shutil
import sys
from pathlib import Path
from typing import Any

import pymupdf
from PIL import Image, ImageDraw, ImageFont

HEX6_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
SUBSET_FONT_RE = re.compile(r"^[A-Z]{6}\+")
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


def _validate_figure_id(figure_id: str) -> str:
    clean = figure_id.strip()
    if not clean or clean in {".", ".."} or "/" in clean or "\\" in clean:
        raise ValueError("figure_id must be a non-empty file-safe string without path separators")
    return clean


def _validate_manifest(manifest: dict[str, Any], manifest_path: Path) -> dict[str, Any]:
    figure_id_raw = manifest.get("figure_id")
    if not _nonempty_string(figure_id_raw):
        raise ValueError("figure_id must be a non-empty string")
    figure_id = _validate_figure_id(figure_id_raw)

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
        role = raw.get("role", "panel")
        if role is None:
            role = "panel"
        if not isinstance(role, str):
            raise ValueError(f"{where}.role must be a string when provided")
        title = raw.get("title", f"Panel {str(panel_id).strip()}")
        if title is None:
            title = f"Panel {str(panel_id).strip()}"
        if not isinstance(title, str):
            raise ValueError(f"{where}.title must be a string when provided")

        pdf_path = Path(pdf_value)
        if not pdf_path.is_absolute():
            pdf_path = (manifest_path.parent / pdf_path).resolve()
        if not pdf_path.is_file():
            raise ValueError(f"{where}.pdf does not exist: {pdf_path}")

        panels.append(
            {
                "id": panel_id.strip(),
                "pdf": pdf_path,
                "pdf_manifest_value": str(pdf_value),
                "x_in": float(x_in),
                "y_in": float(y_in),
                "label": label,
                "label_dx_in": float(label_dx_in),
                "label_dy_in": float(label_dy_in),
                "role": role.strip() or "panel",
                "title": title.strip() or f"Panel {panel_id.strip()}",
            }
        )

    values_raw = manifest.get("values")
    if values_raw is not None and not isinstance(values_raw, dict):
        raise ValueError("values must be an object when provided")
    definitions_raw = manifest.get("definitions")
    if definitions_raw is not None and not isinstance(definitions_raw, dict):
        raise ValueError("definitions must be an object when provided")

    return {
        "figure_id": figure_id,
        "canvas_in": {"width": float(width_in), "height": float(height_in)},
        "panel_letter_pt": float(panel_letter_pt),
        "panel_letter_bold": panel_letter_bold,
        "panel_letter_color": panel_letter_color,
        "panel_letter_rgb": letter_rgb,
        "values": dict(values_raw) if values_raw is not None else {},
        "definitions": dict(definitions_raw) if definitions_raw is not None else {},
        "panels": panels,
    }


def _inspect_vector_hygiene(src: pymupdf.Document, panel_id: str) -> dict[str, Any]:
    page = src[0]
    images: list[dict[str, Any]] = []
    indexed_count = 0
    for image in page.get_images(full=True):
        xref = int(image[0])
        colorspace = str(image[5]) if len(image) > 5 else ""
        indexed = "indexed" in colorspace.lower()
        colorspace_pdf = ""
        try:
            key_type, key_value = src.xref_get_key(xref, "ColorSpace")
            colorspace_pdf = str(key_value)
            if "indexed" in colorspace_pdf.lower():
                indexed = True
            if key_type == "xref":
                match = re.match(r"\s*(\d+)\s+0\s+R", key_value)
                if match:
                    try:
                        referenced = src.xref_object(int(match.group(1)))
                        if "indexed" in referenced.lower():
                            indexed = True
                    except Exception:
                        pass
        except Exception:
            pass
        if indexed:
            indexed_count += 1
        images.append(
            {
                "xref": xref,
                "width": int(image[2]) if len(image) > 2 else None,
                "height": int(image[3]) if len(image) > 3 else None,
                "bits_per_component": int(image[4]) if len(image) > 4 else None,
                "colorspace": colorspace or colorspace_pdf or None,
                "indexed_color": indexed,
            }
        )

    fonts: list[dict[str, Any]] = []
    subset_fonts: list[str] = []
    for font in page.get_fonts(full=True):
        xref = int(font[0]) if len(font) > 0 else 0
        ext = str(font[1]) if len(font) > 1 else "n/a"
        font_type = str(font[2]) if len(font) > 2 else ""
        basefont = str(font[3]) if len(font) > 3 else ""
        resource_name = str(font[4]) if len(font) > 4 else ""
        encoding = str(font[5]) if len(font) > 5 else ""
        subset_prefix = bool(SUBSET_FONT_RE.match(basefont))
        embedded = ext.lower() not in {"", "n/a", "none"}
        truetype = "truetype" in font_type.lower() or ext.lower() in {"ttf", "otf", "ttc"}
        if subset_prefix:
            subset_fonts.append(basefont)
        if truetype:
            truetype_embedding = "embedded" if embedded else "not embedded"
        else:
            truetype_embedding = "not a TrueType font"
        fonts.append(
            {
                "xref": xref,
                "basefont": basefont,
                "resource_name": resource_name,
                "type": font_type,
                "encoding": encoding,
                "file_extension": ext,
                "subset_prefix": subset_prefix,
                "embedded": embedded,
                "truetype": truetype,
                "truetype_embedding": truetype_embedding,
            }
        )

    warnings: list[str] = []
    if indexed_count:
        warnings.append(f"{indexed_count} indexed-color raster image(s) embedded")

    return {
        "panel_id": panel_id,
        "status": "warn" if warnings else "pass",
        "warnings": warnings,
        "raster_images": len(images),
        "indexed_raster_images": indexed_count,
        "images": images,
        "fonts": fonts,
        "subset_font_count": len(subset_fonts),
        "subset_fonts": sorted(set(subset_fonts)),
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
            hygiene = _inspect_vector_hygiene(src, panel["id"])
            loaded.append(
                {**panel, "src": src, "pw": pw, "ph": ph, "rect_pt": [x0, y0, x1, y1], "vector_hygiene": hygiene}
            )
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
    sheet.save(out_path, format="PNG", dpi=(int(dpi), int(dpi)))
    base.close()


def _copy_exact(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.resolve() != dst.resolve():
        shutil.copyfile(src, dst)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _source_file_entries(manifest: dict[str, Any], manifest_path: Path) -> list[tuple[str, Path, str]]:
    raw = manifest.get("source_files")
    if raw is None:
        return []
    entries: list[tuple[str, str]] = []
    if isinstance(raw, dict):
        for key, value in raw.items():
            if not _nonempty_string(value):
                raise ValueError(f"source_files.{key} must be a non-empty path string")
            entries.append((str(key), str(value)))
    elif isinstance(raw, list):
        for idx, item in enumerate(raw):
            if isinstance(item, str) and item.strip():
                entries.append((item, item))
            elif isinstance(item, dict) and _nonempty_string(item.get("path")):
                label = item.get("label", item["path"])
                if not _nonempty_string(label):
                    raise ValueError(f"source_files[{idx}].label must be a non-empty string when provided")
                entries.append((str(label), str(item["path"])))
            else:
                raise ValueError(f"source_files[{idx}] must be a path string or an object with path")
    else:
        raise ValueError("source_files must be a list or object when provided")

    resolved: list[tuple[str, Path, str]] = []
    for label, value in entries:
        path = Path(value)
        if not path.is_absolute():
            path = (manifest_path.parent / path).resolve()
        if not path.is_file():
            raise ValueError(f"source file listed in manifest does not exist for '{label}': {path}")
        resolved.append((label, path, _sha256_file(path)))
    return resolved


def _write_caption_scaffold(
    out_path: Path,
    manifest: dict[str, Any],
    config: dict[str, Any],
    panels: list[dict[str, Any]],
) -> None:
    figure_title = manifest.get("title", manifest.get("figure_title", config["figure_id"]))
    if not isinstance(figure_title, str) or not figure_title.strip():
        figure_title = config["figure_id"]
    figure_title = figure_title.strip()
    lines = [
        f"# Caption scaffold: {figure_title}",
        "",
        f"**{config['figure_id']}.** {figure_title}. TODO: state the figure-level scientific finding in one sentence.",
        "",
        "## Panels",
    ]
    for panel in panels:
        label = panel["label"] or panel["id"]
        lines.append(
            f"- **{label} — {panel['title']}** (`{panel['role']}`): TODO: describe what the panel shows, "
            "the comparison or evidence span, and the key quantitative takeaway."
        )
    lines.extend(
        [
            "",
            "## Composition metadata",
            f"- Palette: `{manifest.get('palette', 'not specified')}`",
            f"- Canvas: {config['canvas_in']['width']:g} × {config['canvas_in']['height']:g} in",
            "- Vector assembly: exact 1.000000 translation; no panel rescaling.",
            "",
        ]
    )
    out_path.write_text("\n".join(lines), encoding="utf-8")


def compose(manifest_path: Path, out_dir: Path, dpi: int, contact_cols: int) -> dict[str, Any]:
    manifest_path = manifest_path.resolve()
    manifest = _read_manifest(manifest_path)
    config = _validate_manifest(manifest, manifest_path)
    loaded = _load_and_validate_panels(config)
    source_entries = _source_file_entries(manifest, manifest_path)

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

    figure_id = config["figure_id"]
    out_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = out_dir / "figure.pdf"
    png_path = out_dir / "figure.png"
    named_pdf_path = out_dir / f"{figure_id}.pdf"
    named_png_path = out_dir / f"{figure_id}.png"
    bboxes_path = out_dir / "panel_bboxes.json"
    contact_path = out_dir / "contact_sheet.png"
    source_json_path = out_dir / f"{figure_id}.source.json"
    caption_path = out_dir / f"{figure_id}.caption.md"
    panels_dir = out_dir / "panels" / figure_id
    panels_dir.mkdir(parents=True, exist_ok=True)

    out_doc.save(pdf_path, deflate=True)
    if hasattr(pixmap, "set_dpi"):
        pixmap.set_dpi(int(dpi), int(dpi))
    pixmap.save(png_path)
    _copy_exact(pdf_path, named_pdf_path)
    _copy_exact(png_path, named_png_path)

    panel_assets: dict[str, dict[str, str]] = {}
    for panel in loaded:
        panel_pdf_out = panels_dir / f"{figure_id}_{panel['id']}.pdf"
        panel_svg_out = panels_dir / f"{figure_id}_{panel['id']}.svg"
        _copy_exact(panel["pdf"], panel_pdf_out)
        svg_text = panel["src"][0].get_svg_image(text_as_path=False)
        panel_svg_out.write_text(svg_text, encoding="utf-8")
        panel_assets[panel["id"]] = {
            "pdf": panel_pdf_out.relative_to(out_dir).as_posix(),
            "svg": panel_svg_out.relative_to(out_dir).as_posix(),
        }

    bbox_panels = []
    values_panels = []
    hygiene_panels = []
    indexed_total = 0
    hygiene_warning_count = 0
    for panel in loaded:
        x0, y0, x1, y1 = panel["rect_pt"]
        norm_bbox = [
            round(x0 / canvas_w_pt, 4),
            round(y0 / canvas_h_pt, 4),
            round((x1 - x0) / canvas_w_pt, 4),
            round((y1 - y0) / canvas_h_pt, 4),
        ]
        rect_rounded = [round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)]
        bbox_panels.append(
            {
                "id": panel["id"],
                "bbox_norm": norm_bbox,
                "rect_pt": rect_rounded,
                "scale_x": 1.0,
                "scale_y": 1.0,
            }
        )
        values_panels.append(
            {
                "id": panel["id"],
                "label": panel["label"],
                "title": panel["title"],
                "role": panel["role"],
                "bbox": norm_bbox,
                "bbox_norm": norm_bbox,
                "rect_pt": rect_rounded,
                "scale_x": 1.0,
                "scale_y": 1.0,
                "pdf": panel_assets[panel["id"]]["pdf"],
                "svg": panel_assets[panel["id"]]["svg"],
                "source_pdf": panel["pdf_manifest_value"],
            }
        )
        hygiene = dict(panel["vector_hygiene"])
        indexed_total += int(hygiene["indexed_raster_images"])
        hygiene_warning_count += len(hygiene["warnings"])
        hygiene_panels.append(hygiene)

    bbox_doc = {
        "figure_id": figure_id,
        "canvas_in": config["canvas_in"],
        "dpi": dpi,
        "panels": bbox_panels,
    }
    bboxes_path.write_text(json.dumps(bbox_doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    _render_contact_sheet(png_path, contact_path, loaded, dpi, contact_cols)

    merged_values = dict(config["values"])
    merged_values["panels"] = values_panels
    hygiene_status = "warn" if hygiene_warning_count else "pass"
    qa_status = "passed" if hygiene_status == "pass" else "passed_with_warnings"
    source_doc: dict[str, Any] = {
        "schema_version": 1,
        "figure": figure_id,
        "figure_id": figure_id,
        "kind": manifest.get("kind", "main"),
        "palette": manifest.get("palette"),
        "dpi": dpi,
        "canvas_in": config["canvas_in"],
        "panels": values_panels,
        "values": merged_values,
        "definitions": dict(config["definitions"]),
        "inputs": [],
        "transforms": [
            "atomic vector panel PDFs imposed at exact 1.000000 translation with PyMuPDF show_pdf_page; zero rescaling"
        ],
        "vector_hygiene": {
            "status": hygiene_status,
            "indexed_raster_images": indexed_total,
            "warning_count": hygiene_warning_count,
            "panels": hygiene_panels,
        },
        "qa_status": qa_status,
    }
    if source_entries:
        source_doc["source_files"] = {label: sha for label, _path, sha in source_entries}
        source_doc["inputs"] = [
            {"path": label, "sha256": sha} for label, _path, sha in source_entries
        ]
    if "anchors" in manifest:
        source_doc["anchors"] = manifest["anchors"]
    source_json_path.write_text(json.dumps(source_doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    _write_caption_scaffold(caption_path, manifest, config, loaded)

    for panel in loaded:
        panel["src"].close()
    out_doc.close()

    return {
        "figure_pdf": str(pdf_path),
        "figure_png": str(png_path),
        "named_figure_pdf": str(named_pdf_path),
        "named_figure_png": str(named_png_path),
        "panel_bboxes": str(bboxes_path),
        "contact_sheet": str(contact_path),
        "source_json": str(source_json_path),
        "caption_md": str(caption_path),
        "panels_dir": str(panels_dir),
        "png_width": pixmap.width,
        "png_height": pixmap.height,
        "panel_count": len(loaded),
        "qa_status": qa_status,
        "indexed_raster_images": indexed_total,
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
