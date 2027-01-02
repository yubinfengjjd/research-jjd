"""Deterministic closed-field validator for medfig-medai4s composite figure specs."""
from __future__ import annotations

import argparse
import importlib.util
import json
import math
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
DEFAULT_TOKENS = SKILL_ROOT / "tokens" / "editorial_palettes.json"
PALETTE_LIB = SKILL_ROOT / "lib" / "palettes_medai4s.py"


def _load_palette_library():
    spec = importlib.util.spec_from_file_location("palettes_medai4s", PALETTE_LIB)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load palette library at {PALETTE_LIB}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_nonempty_string(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _load_spec(path: Path) -> Any:
    text = path.read_text(encoding="utf-8")
    suffix = path.suffix.lower()
    if suffix in {".yaml", ".yml"}:
        try:
            import yaml
        except ImportError as exc:
            raise ValueError("PyYAML is required to parse YAML composite specs") from exc
        return yaml.safe_load(text)
    return json.loads(text)


def validate_spec(spec: Any, tokens_path: str | Path | None = None) -> dict[str, Any]:
    palettes_lib = _load_palette_library()
    tokens_file = Path(tokens_path) if tokens_path is not None else DEFAULT_TOKENS
    errors: list[dict[str, str]] = []
    missing = object()

    def add_error(path: str, message: str) -> None:
        errors.append({"path": path, "message": message})

    try:
        tokens = palettes_lib.load_tokens(tokens_file)
        palette_keys = set(tokens.get("palettes", {}).keys())
    except Exception as exc:
        tokens = {}
        palette_keys = set()
        add_error("tokens", f"Unable to load editorial palette tokens: {exc}")

    def validate_hex_list(value: Any, path: str) -> None:
        if value is missing:
            return
        if not isinstance(value, list):
            add_error(path, "custom_hex must be a list when provided")
            return
        for idx, item in enumerate(value):
            item_path = f"{path}[{idx}]"
            try:
                norm = palettes_lib.normalize_hex(item)
            except Exception as exc:
                add_error(item_path, f"Invalid hex color: {exc}")
                continue
            banned, reason = palettes_lib.is_banned_neon_hex(norm, tokens)
            if banned:
                add_error(item_path, reason)

    figure_id: str | None = None
    palette_name: str | None = None
    panel_count = 0
    primary_count = 0
    axis_group_count = 0

    if not isinstance(spec, dict):
        add_error("$", "Composite spec root must be an object")
    else:
        raw_figure_id = spec.get("figure_id")
        if _is_nonempty_string(raw_figure_id):
            figure_id = raw_figure_id.strip()
        else:
            add_error("figure_id", "figure_id must be a non-empty string")

        canvas = spec.get("canvas_in")
        if not isinstance(canvas, dict):
            add_error("canvas_in", "canvas_in must be an object with width and height")
        else:
            for key in ("width", "height"):
                value = canvas.get(key)
                if not _is_finite_number(value):
                    add_error(f"canvas_in.{key}", f"canvas_in.{key} must be a finite number")
                elif not 0.5 <= float(value) <= 30.0:
                    add_error(
                        f"canvas_in.{key}",
                        f"canvas_in.{key} must satisfy 0.5 <= value <= 30.0 inches",
                    )

        export = spec.get("export")
        if not isinstance(export, dict):
            add_error("export", "export must be an object with dpi and vector_pdf")
        else:
            dpi = export.get("dpi")
            if not _is_finite_number(dpi):
                add_error("export.dpi", "export.dpi must be a finite int or float")
            elif float(dpi) < 600.0:
                add_error("export.dpi", "export.dpi must be >= 600")
            if export.get("vector_pdf") is not True:
                add_error("export.vector_pdf", "export.vector_pdf must be exactly true")

        raw_palette = spec.get("palette")
        if not isinstance(raw_palette, str) or not raw_palette.strip():
            add_error("palette", "palette must be a non-empty string")
        elif raw_palette not in palette_keys:
            valid = ", ".join(sorted(palette_keys))
            add_error("palette", f"Unknown editorial palette '{raw_palette}'. Valid palettes: {valid}")
        else:
            palette_name = raw_palette

        validate_hex_list(spec.get("custom_hex", missing), "custom_hex")

        groups = spec.get("shared_axis_groups")
        if not isinstance(groups, list) or not groups:
            add_error("shared_axis_groups", "shared_axis_groups must be a non-empty list")
        else:
            axis_group_count = len(groups)
            for gidx, group in enumerate(groups):
                gpath = f"shared_axis_groups[{gidx}]"
                if not isinstance(group, dict):
                    add_error(gpath, "shared axis group must be an object")
                    continue
                if not _is_nonempty_string(group.get("id")):
                    add_error(f"{gpath}.id", "shared axis group id must be a non-empty string")
                if group.get("axis") not in {"x", "y"}:
                    add_error(f"{gpath}.axis", "axis must be exactly 'x' or 'y'")
                tracks = group.get("tracks")
                if not isinstance(tracks, list) or len(tracks) < 2:
                    add_error(f"{gpath}.tracks", "tracks must be a list of at least two unique non-empty strings")
                else:
                    bad_track = any(not _is_nonempty_string(track) for track in tracks)
                    if bad_track:
                        add_error(f"{gpath}.tracks", "every track must be a non-empty string")
                    elif len(set(tracks)) != len(tracks):
                        add_error(f"{gpath}.tracks", "tracks must be unique")

        panels = spec.get("panels")
        if not isinstance(panels, list) or not panels:
            add_error("panels", "panels must be a non-empty list")
        else:
            panel_count = len(panels)
            seen_ids: set[str] = set()
            duplicate_ids: set[str] = set()
            for pidx, panel in enumerate(panels):
                ppath = f"panels[{pidx}]"
                if not isinstance(panel, dict):
                    add_error(ppath, "panel must be an object")
                    continue

                raw_panel_id = panel.get("id")
                panel_id_valid = _is_nonempty_string(raw_panel_id)
                if not panel_id_valid:
                    add_error(f"{ppath}.id", "panel id must be a non-empty string")
                else:
                    panel_id = raw_panel_id.strip()
                    if panel_id in seen_ids:
                        duplicate_ids.add(panel_id)
                    seen_ids.add(panel_id)

                if panel.get("role") not in {"primary_data", "auxiliary", "inset"}:
                    add_error(f"{ppath}.role", "role must be one of primary_data, auxiliary, inset")
                elif panel.get("role") == "primary_data":
                    primary_count += 1

                if not _is_nonempty_string(panel.get("primitive")):
                    add_error(f"{ppath}.primitive", "primitive must be a non-empty string")

                size = panel.get("size_in")
                if not isinstance(size, dict):
                    add_error(f"{ppath}.size_in", "size_in must be an object with width and height")
                else:
                    for key in ("width", "height"):
                        value = size.get(key)
                        if not _is_finite_number(value):
                            add_error(f"{ppath}.size_in.{key}", f"size_in.{key} must be a finite number")
                        elif float(value) <= 0.0:
                            add_error(f"{ppath}.size_in.{key}", f"size_in.{key} must be > 0")

                layers = panel.get("layers")
                if not isinstance(layers, list):
                    add_error(f"{ppath}.layers", "layers must be a list of unique non-empty strings")
                else:
                    bad_layer = any(not _is_nonempty_string(layer) for layer in layers)
                    if bad_layer:
                        add_error(f"{ppath}.layers", "every layer must be a non-empty string")
                    elif len(set(layers)) != len(layers):
                        add_error(f"{ppath}.layers", "layers must be unique")
                    if panel.get("role") == "primary_data" and len(layers) < 3:
                        add_error(
                            f"{ppath}.layers",
                            "every primary_data panel must declare at least 3 layers",
                        )

                validate_hex_list(panel.get("custom_hex", missing), f"{ppath}.custom_hex")

            for duplicate in sorted(duplicate_ids):
                add_error("panels", f"Duplicate panel id '{duplicate}'")

            if primary_count == 0:
                add_error("panels", "at least one panel must have role 'primary_data'")

    verdict = {
        "passed": not errors,
        "figure_id": figure_id,
        "palette": palette_name,
        "errors": errors,
        "summary": {
            "error_count": len(errors),
            "panel_count": panel_count,
            "primary_data_panel_count": primary_count,
            "shared_axis_group_count": axis_group_count,
        },
    }
    return verdict


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Validate a medfig-medai4s closed-field composite figure specification."
    )
    parser.add_argument("--spec", required=True, help="Path to composite spec YAML or JSON")
    parser.add_argument("--tokens", default=str(DEFAULT_TOKENS), help="Path to editorial palette tokens JSON")
    parser.add_argument("--out-receipt", default=None, help="Optional path for JSON validation receipt")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    spec_path = Path(args.spec)
    try:
        spec = _load_spec(spec_path)
        verdict = validate_spec(spec, args.tokens)
    except Exception as exc:
        verdict = {
            "passed": False,
            "figure_id": None,
            "palette": None,
            "errors": [{"path": "spec", "message": f"Unable to read or parse spec: {exc}"}],
            "summary": {
                "error_count": 1,
                "panel_count": 0,
                "primary_data_panel_count": 0,
                "shared_axis_group_count": 0,
            },
        }

    if args.out_receipt:
        try:
            Path(args.out_receipt).write_text(json.dumps(verdict, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        except Exception as exc:
            verdict["passed"] = False
            verdict["errors"].append({"path": "out_receipt", "message": f"Unable to write receipt: {exc}"})
            verdict["summary"]["error_count"] = len(verdict["errors"])

    print(json.dumps(verdict, indent=2, sort_keys=True))
    return 0 if verdict["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
