"""Deterministic closed-field validator for medfig-medai4s composite figure specs."""
from __future__ import annotations

import argparse
import importlib.util
import json
import math
import re
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
DEFAULT_TOKENS = SKILL_ROOT / "tokens" / "editorial_palettes.json"
PALETTE_LIB = SKILL_ROOT / "lib" / "palettes_medai4s.py"
PANEL_ROLES = {"composite_anchor", "focused_single", "auxiliary", "inset"}
DISTRIBUTION_LAYER_RE = re.compile(r"kde|violin|beeswarm", re.IGNORECASE)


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


def _resolve_spec_relative_path(raw_path: Any, spec_path: str | Path | None) -> Path:
    path = Path(str(raw_path)).expanduser()
    if not path.is_absolute() and spec_path is not None:
        path = Path(spec_path).resolve().parent / path
    return path.resolve()


def _read_custom_palette(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("custom palette JSON root must be an object")
    return data


def _custom_palette_names(data: dict[str, Any], path: Path) -> set[str]:
    names: set[str] = {path.stem, str(path), path.name}
    for key in ("palette_name", "name"):
        value = data.get(key)
        if _is_nonempty_string(value):
            names.add(value.strip())
    palettes_obj = data.get("palettes")
    if isinstance(palettes_obj, dict):
        names.update(str(key) for key in palettes_obj.keys() if _is_nonempty_string(str(key)))
    return names


def _extract_custom_palette(data: dict[str, Any], requested_name: str | None) -> dict[str, Any] | None:
    palette_obj = data.get("palette")
    if isinstance(palette_obj, dict):
        return palette_obj
    palettes_obj = data.get("palettes")
    if isinstance(palettes_obj, dict) and palettes_obj:
        if requested_name in palettes_obj and isinstance(palettes_obj[requested_name], dict):
            return palettes_obj[requested_name]
        first_value = next(iter(palettes_obj.values()))
        if isinstance(first_value, dict):
            return first_value
    if isinstance(data.get("discrete"), list):
        return data
    return None


def validate_spec(
    spec: Any,
    tokens_path: str | Path | None = None,
    *,
    custom_palette_path: str | Path | None = None,
    spec_path: str | Path | None = None,
) -> dict[str, Any]:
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
    composite_count = 0
    focused_count = 0
    coupled_count = 0
    axis_group_count = 0
    custom_palette_used = False

    if not isinstance(spec, dict):
        add_error("$", "Composite spec root must be an object")
    else:
        raw_figure_id = spec.get("figure_id")
        if _is_nonempty_string(raw_figure_id):
            figure_id = raw_figure_id.strip()
        else:
            add_error("figure_id", "figure_id must be a non-empty string")

        raw_kind = spec.get("kind", "main")
        if not _is_nonempty_string(raw_kind):
            add_error("kind", "kind must be a non-empty string when provided")
            kind = "main"
        else:
            kind = raw_kind.strip()

        if "single_panel_exempt_reason" in spec and not isinstance(spec.get("single_panel_exempt_reason"), str):
            add_error(
                "single_panel_exempt_reason",
                "single_panel_exempt_reason must be a string when provided",
            )
        single_panel_exempt = _is_nonempty_string(spec.get("single_panel_exempt_reason"))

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
        requested_palette: str | None = None
        if not isinstance(raw_palette, str) or not raw_palette.strip():
            add_error("palette", "palette must be a non-empty string")
        else:
            requested_palette = raw_palette.strip()

        raw_custom_path = custom_palette_path if custom_palette_path is not None else spec.get("custom_palette_path")
        custom_data: dict[str, Any] | None = None
        custom_names: set[str] = set()
        custom_palette_obj: dict[str, Any] | None = None
        if raw_custom_path is not None:
            if not _is_nonempty_string(raw_custom_path):
                add_error("custom_palette_path", "custom_palette_path must be a non-empty string when provided")
            else:
                custom_resolved_path = _resolve_spec_relative_path(raw_custom_path, spec_path)
                try:
                    custom_data = _read_custom_palette(custom_resolved_path)
                    custom_names = _custom_palette_names(custom_data, custom_resolved_path)
                    custom_palette_obj = _extract_custom_palette(custom_data, requested_palette)
                    if custom_palette_obj is None:
                        add_error(
                            "custom_palette_path",
                            f"custom palette JSON has no palette object with a discrete color list: {custom_resolved_path}",
                        )
                except Exception as exc:
                    add_error("custom_palette_path", f"Unable to load custom palette JSON: {exc}")

        valid_palette_names = set(palette_keys) | custom_names
        selected_palette_obj: dict[str, Any] | None = None
        selected_palette_is_custom = False
        if requested_palette is not None:
            if requested_palette in palette_keys:
                palette_name = requested_palette
                try:
                    selected_palette_obj = palettes_lib.get_palette(requested_palette, tokens_file)
                except Exception as exc:
                    add_error("palette", f"Unable to load built-in palette '{requested_palette}': {exc}")
            elif custom_palette_obj is not None and requested_palette in custom_names:
                palette_name = requested_palette
                selected_palette_obj = custom_palette_obj
                selected_palette_is_custom = True
                custom_palette_used = True
            else:
                valid = ", ".join(sorted(valid_palette_names))
                add_error("palette", f"Unknown editorial palette '{requested_palette}'. Valid palettes: {valid}")

        if selected_palette_obj is not None:
            discrete = selected_palette_obj.get("discrete")
            if not isinstance(discrete, list) or not discrete:
                add_error("palette", "selected palette must contain a non-empty discrete color list")
            else:
                palette_label = "custom" if selected_palette_is_custom else "built-in"
                for message in palettes_lib.validate_palette_colors(discrete, tokens=tokens):
                    add_error("palette", f"{palette_label} discrete palette failed color gates: {message}")

        validate_hex_list(spec.get("custom_hex", missing), "custom_hex")

        groups = spec.get("shared_axis_groups", missing)
        groups_valid_shape = False
        groups_list: list[Any] = []
        if groups is not missing:
            if not isinstance(groups, list):
                add_error("shared_axis_groups", "shared_axis_groups must be a list when provided")
            else:
                groups_list = groups
                groups_valid_shape = True
                axis_group_count = len(groups)
                seen_group_ids: set[str] = set()
                for gidx, group in enumerate(groups):
                    gpath = f"shared_axis_groups[{gidx}]"
                    if not isinstance(group, dict):
                        add_error(gpath, "shared axis group must be an object")
                        continue
                    raw_group_id = group.get("id")
                    if not _is_nonempty_string(raw_group_id):
                        add_error(f"{gpath}.id", "shared axis group id must be a non-empty string")
                    else:
                        group_id = raw_group_id.strip()
                        if group_id in seen_group_ids:
                            add_error(f"{gpath}.id", f"Duplicate shared axis group id '{group_id}'")
                        seen_group_ids.add(group_id)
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
        any_coupled_tracks = False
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
                if _is_nonempty_string(raw_panel_id):
                    panel_id = raw_panel_id.strip()
                    if panel_id in seen_ids:
                        duplicate_ids.add(panel_id)
                    seen_ids.add(panel_id)
                else:
                    add_error(f"{ppath}.id", "panel id must be a non-empty string")

                role = panel.get("role")
                if role not in PANEL_ROLES:
                    add_error(
                        f"{ppath}.role",
                        "role must be one of composite_anchor, focused_single, auxiliary, inset",
                    )
                elif role == "composite_anchor":
                    composite_count += 1
                elif role == "focused_single":
                    focused_count += 1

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

                coupled_tracks = panel.get("coupled_tracks", 0)
                if coupled_tracks is None:
                    coupled_tracks = 0
                if not _is_finite_number(coupled_tracks) or int(coupled_tracks) != coupled_tracks or coupled_tracks < 0:
                    add_error(
                        f"{ppath}.coupled_tracks",
                        "coupled_tracks must be a non-negative integer when provided",
                    )
                    coupled_tracks_int = 0
                else:
                    coupled_tracks_int = int(coupled_tracks)
                if coupled_tracks_int >= 2:
                    any_coupled_tracks = True
                    coupled_count += 1

                layers = panel.get("layers")
                layers_list: list[str] = []
                if not isinstance(layers, list):
                    add_error(f"{ppath}.layers", "layers must be a list of unique non-empty strings")
                else:
                    bad_layer = any(not _is_nonempty_string(layer) for layer in layers)
                    if bad_layer:
                        add_error(f"{ppath}.layers", "every layer must be a non-empty string")
                    elif len(set(layers)) != len(layers):
                        add_error(f"{ppath}.layers", "layers must be unique")
                    else:
                        layers_list = [str(layer) for layer in layers]

                    if role == "composite_anchor" and len(layers) < 3 and coupled_tracks_int < 2:
                        add_error(
                            f"{ppath}.layers",
                            "composite_anchor panel must declare either at least 3 layers or coupled_tracks >= 2",
                        )
                    if role == "focused_single":
                        if len(layers) < 1:
                            add_error(f"{ppath}.layers", "focused_single panel must declare at least 1 layer")
                        elif len(layers) > 2:
                            add_error(
                                f"{ppath}.layers",
                                "focused_single panel is over-stuffed: declare at most 2 layers",
                            )

                data_granularity = panel.get("data_granularity")
                if data_granularity is not None and not isinstance(data_granularity, str):
                    add_error(f"{ppath}.data_granularity", "data_granularity must be a string when provided")
                n_per_group = panel.get("n_per_group")
                small_n = False
                if n_per_group is not None:
                    if not _is_finite_number(n_per_group) or float(n_per_group) <= 0:
                        add_error(f"{ppath}.n_per_group", "n_per_group must be a positive finite number when provided")
                    elif float(n_per_group) < 10.0:
                        small_n = True
                summary_only = isinstance(data_granularity, str) and data_granularity.strip().lower() == "summary_only"
                fake_distribution_layers = [layer for layer in layers_list if DISTRIBUTION_LAYER_RE.search(layer)]
                if fake_distribution_layers and (summary_only or small_n):
                    reasons: list[str] = []
                    if summary_only:
                        reasons.append("data_granularity is 'summary_only'")
                    if small_n:
                        reasons.append("n_per_group < 10")
                    add_error(
                        f"{ppath}.layers",
                        "data-granularity honesty violation: layers "
                        f"{fake_distribution_layers} cannot fabricate kde/violin/beeswarm distributions when "
                        + " and ".join(reasons),
                    )

                validate_hex_list(panel.get("custom_hex", missing), f"{ppath}.custom_hex")

            for duplicate in sorted(duplicate_ids):
                add_error("panels", f"Duplicate panel id '{duplicate}'")

        if kind == "main" and composite_count == 0 and not single_panel_exempt:
            add_error(
                "panels",
                "main figure must include at least one composite_anchor panel unless "
                "single_panel_exempt_reason is declared",
            )

        if any_coupled_tracks and not (groups_valid_shape and len(groups_list) >= 1):
            add_error(
                "shared_axis_groups",
                "shared_axis_groups must be a non-empty list whenever any panel declares coupled_tracks >= 2",
            )

    verdict = {
        "passed": not errors,
        "figure_id": figure_id,
        "palette": palette_name,
        "errors": errors,
        "summary": {
            "error_count": len(errors),
            "panel_count": panel_count,
            "composite_anchor_panel_count": composite_count,
            "focused_single_panel_count": focused_count,
            "coupled_track_panel_count": coupled_count,
            "shared_axis_group_count": axis_group_count,
            "custom_palette_used": custom_palette_used,
            "primary_data_panel_count": 0,
        },
    }
    return verdict


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Validate a medfig-medai4s closed-field composite figure specification."
    )
    parser.add_argument("--spec", required=True, help="Path to composite spec YAML or JSON")
    parser.add_argument("--tokens", default=str(DEFAULT_TOKENS), help="Path to editorial palette tokens JSON")
    parser.add_argument("--custom-palette", default=None, help="Optional custom_palette.json extracted from a journal reference")
    parser.add_argument("--out-receipt", default=None, help="Optional path for JSON validation receipt")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    spec_path = Path(args.spec)
    try:
        spec = _load_spec(spec_path)
        verdict = validate_spec(
            spec,
            args.tokens,
            custom_palette_path=args.custom_palette,
            spec_path=spec_path,
        )
    except Exception as exc:
        verdict = {
            "passed": False,
            "figure_id": None,
            "palette": None,
            "errors": [{"path": "spec", "message": f"Unable to read or parse spec: {exc}"}],
            "summary": {
                "error_count": 1,
                "panel_count": 0,
                "composite_anchor_panel_count": 0,
                "focused_single_panel_count": 0,
                "coupled_track_panel_count": 0,
                "shared_axis_group_count": 0,
                "custom_palette_used": False,
                "primary_data_panel_count": 0,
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
