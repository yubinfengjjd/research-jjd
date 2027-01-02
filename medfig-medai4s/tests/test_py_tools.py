from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pymupdf
import pytest
import yaml
from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILL_ROOT = REPO_ROOT / "medfig-medai4s"
SCRIPTS = SKILL_ROOT / "scripts"
FIXTURES = SKILL_ROOT / "tests" / "fixtures"
TOKENS = SKILL_ROOT / "tokens" / "editorial_palettes.json"


def _load_module(module_name: str, path: Path):
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


palettes = _load_module("palettes_medai4s_under_test", SKILL_ROOT / "lib" / "palettes_medai4s.py")


def run_script(script_name: str, *args: object) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPTS / script_name), *[str(arg) for arg in args]],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def _valid_spec_dict() -> dict:
    return yaml.safe_load((FIXTURES / "valid_composite_spec.yaml").read_text(encoding="utf-8"))


def _write_json_spec(tmp_path: Path, spec: dict, name: str = "spec.json") -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(spec, indent=2) + "\n", encoding="utf-8")
    return path


def test_all_six_builtin_palettes_load_and_pass_color_gates() -> None:
    tokens = palettes.load_tokens(TOKENS)
    expected = {
        "cell_morandi_plum",
        "lancet_diverging_ink",
        "natbiotech_botanical_mist",
        "natcancer_terracotta_cobalt",
        "natmed_amber_teal",
        "nature_clinical_slate",
    }
    assert set(tokens["palettes"]) == expected
    assert set(palettes.list_palettes(TOKENS)) == expected
    for name in sorted(expected):
        discrete = tokens["palettes"][name]["discrete"]
        assert len(discrete) == 6
        assert palettes.validate_palette_colors(discrete, tokens=tokens) == []


def test_wcag_contrast_and_neon_guard() -> None:
    tokens = palettes.load_tokens(TOKENS)
    assert palettes.wcag_auto_text_color("#234E73") == "#FFFFFF"
    assert palettes.wcag_auto_text_color("#F3F7FB") == "#1A1F24"
    for neon in ("#FF0000", "#00FF00"):
        banned, reason = palettes.is_banned_neon_hex(neon, tokens)
        assert banned
        assert reason
    for muted in ("#4F88B7", "#68A89A", "#D98A6C", "#234E73"):
        banned, reason = palettes.is_banned_neon_hex(muted, tokens)
        assert not banned
        assert reason == ""
    with pytest.raises(ValueError):
        palettes.normalize_hex("not-a-hex")


def test_ciede2000_math_identity_symmetry_and_regression_values() -> None:
    assert palettes.delta_e_2000("#4F88B7", "#4F88B7") == pytest.approx(0.0, abs=1e-12)
    forward = palettes.delta_e_2000("#3A6B94", "#C97A58")
    reverse = palettes.delta_e_2000("#C97A58", "#3A6B94")
    assert forward == pytest.approx(reverse, abs=1e-9)
    assert forward == pytest.approx(41.40949167971318, abs=1e-6)
    assert palettes.delta_e_2000("#000000", "#FFFFFF") == pytest.approx(100.0, abs=0.01)


def test_check_composite_spec_valid_hero_plus_focused_yaml_passes_and_writes_receipt(tmp_path: Path) -> None:
    receipt = tmp_path / "valid_spec_receipt.json"
    result = run_script(
        "check_composite_spec.py",
        "--spec",
        FIXTURES / "valid_composite_spec.yaml",
        "--out-receipt",
        receipt,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    verdict = json.loads(result.stdout)
    assert verdict["passed"] is True
    assert verdict["figure_id"] == "fig2_medai4s_calibration_dca"
    assert verdict["palette"] == "nature_clinical_slate"
    assert verdict["errors"] == []
    assert verdict["summary"]["panel_count"] == 3
    assert verdict["summary"]["composite_anchor_panel_count"] == 1
    assert verdict["summary"]["focused_single_panel_count"] == 1
    assert verdict["summary"]["coupled_track_panel_count"] == 1
    assert receipt.is_file()
    receipt_text = receipt.read_text(encoding="utf-8")
    assert receipt_text.endswith("\n")
    assert json.loads(receipt_text) == verdict


INVALID_SPEC_PAYLOAD = json.loads((FIXTURES / "invalid_specs.json").read_text(encoding="utf-8"))
INVALID_SPEC_CASES = INVALID_SPEC_PAYLOAD["cases"]


@pytest.mark.parametrize("case_name", sorted(INVALID_SPEC_CASES))
def test_check_composite_spec_negative_cases_fail_cleanly(case_name: str, tmp_path: Path) -> None:
    case = INVALID_SPEC_CASES[case_name]
    spec_path = tmp_path / f"{case_name}.json"
    spec_path.write_text(json.dumps(case["spec"], indent=2) + "\n", encoding="utf-8")
    receipt = tmp_path / f"{case_name}_receipt.json"
    result = run_script(
        "check_composite_spec.py",
        "--spec",
        spec_path,
        "--out-receipt",
        receipt,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    verdict = json.loads(result.stdout)
    assert verdict["passed"] is False
    assert verdict["errors"]
    assert case["expected_error"] in result.stdout
    assert receipt.is_file()
    assert json.loads(receipt.read_text(encoding="utf-8"))["passed"] is False


def test_all_focused_single_main_figure_passes_with_nonempty_exemption(tmp_path: Path) -> None:
    spec = _valid_spec_dict()
    spec.pop("shared_axis_groups", None)
    spec["single_panel_exempt_reason"] = "Single-message cross-cohort parity figure; no multi-track coupling is scientifically needed."
    for panel in spec["panels"]:
        panel["role"] = "focused_single"
        panel.pop("coupled_tracks", None)
        panel["layers"] = panel["layers"][:2]
    spec_path = _write_json_spec(tmp_path, spec)
    result = run_script("check_composite_spec.py", "--spec", spec_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)["passed"] is True


def test_intra_panel_composite_anchor_allows_empty_shared_axis_groups(tmp_path: Path) -> None:
    spec = _valid_spec_dict()
    spec["shared_axis_groups"] = []
    spec["panels"][0].pop("coupled_tracks", None)
    assert len(spec["panels"][0]["layers"]) >= 3
    spec_path = _write_json_spec(tmp_path, spec)
    result = run_script("check_composite_spec.py", "--spec", spec_path)
    assert result.returncode == 0, result.stdout + result.stderr
    verdict = json.loads(result.stdout)
    assert verdict["passed"] is True
    assert verdict["summary"]["shared_axis_group_count"] == 0


def test_non_main_kind_does_not_require_composite_anchor(tmp_path: Path) -> None:
    spec = _valid_spec_dict()
    spec["kind"] = "supplementary"
    spec.pop("shared_axis_groups", None)
    for panel in spec["panels"]:
        panel["role"] = "focused_single"
        panel.pop("coupled_tracks", None)
        panel["layers"] = panel["layers"][:2]
    spec_path = _write_json_spec(tmp_path, spec)
    result = run_script("check_composite_spec.py", "--spec", spec_path)
    assert result.returncode == 0, result.stdout + result.stderr


def _write_custom_palette(path: Path, discrete: list[str], name: str = "dynamic_test") -> None:
    payload = {
        "palette_name": name,
        "palette": {
            "discrete": discrete,
            "semantic": {"highlight": discrete[0], "ink": "#1A1F24"},
        },
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def test_custom_palette_cli_and_spec_relative_path_are_accepted(tmp_path: Path) -> None:
    custom_path = tmp_path / "custom_palette.json"
    _write_custom_palette(custom_path, ["#3A6B94", "#C97A58", "#4B9482", "#866FA6", "#C89B4D", "#6F7C87"])

    spec_cli = _valid_spec_dict()
    spec_cli["palette"] = "dynamic_test"
    spec_cli_path = _write_json_spec(tmp_path, spec_cli, "spec_cli.json")
    result_cli = run_script(
        "check_composite_spec.py",
        "--spec",
        spec_cli_path,
        "--custom-palette",
        custom_path,
    )
    assert result_cli.returncode == 0, result_cli.stdout + result_cli.stderr
    assert json.loads(result_cli.stdout)["summary"]["custom_palette_used"] is True

    spec_rel = _valid_spec_dict()
    spec_rel["palette"] = "dynamic_test"
    spec_rel["custom_palette_path"] = custom_path.name
    spec_rel_path = _write_json_spec(tmp_path, spec_rel, "spec_relative.json")
    result_rel = run_script("check_composite_spec.py", "--spec", spec_rel_path)
    assert result_rel.returncode == 0, result_rel.stdout + result_rel.stderr
    assert json.loads(result_rel.stdout)["summary"]["custom_palette_used"] is True


def test_custom_palette_discrete_colors_fail_closed_when_gates_fail(tmp_path: Path) -> None:
    custom_path = tmp_path / "bad_custom_palette.json"
    _write_custom_palette(custom_path, ["#FF0000", "#3A6B94", "#C97A58"], name="bad_dynamic")
    spec = _valid_spec_dict()
    spec["palette"] = "bad_dynamic"
    spec_path = _write_json_spec(tmp_path, spec)
    result = run_script(
        "check_composite_spec.py",
        "--spec",
        spec_path,
        "--custom-palette",
        custom_path,
    )
    assert result.returncode == 1
    assert "custom discrete palette failed color gates" in result.stdout


def _write_synthetic_journal_png(path: Path) -> list[str]:
    colors = ["#4F88B7", "#68A89A", "#D98A6C", "#8F8AC4", "#D8A45B", "#5D6F80"]
    img = Image.new("RGB", (660, 240), "white")
    draw = ImageDraw.Draw(img)
    for idx, color in enumerate(colors):
        x0 = 12 + idx * 106
        draw.rectangle((x0, 42, x0 + 88, 184), fill=color)
    draw.rectangle((0, 0, 659, 24), fill=(245, 245, 245))
    draw.rectangle((0, 205, 659, 239), fill=(25, 25, 25))
    draw.rectangle((604, 28, 640, 40), fill=(255, 0, 0))
    draw.rectangle((560, 28, 596, 40), fill=(0, 255, 0))
    img.save(path, format="PNG")
    return colors


def test_extract_journal_palette_synthetic_multi_hue_png_and_checker_integration(tmp_path: Path) -> None:
    image_path = tmp_path / "synthetic_journal.png"
    _write_synthetic_journal_png(image_path)
    out_path = tmp_path / "custom_palette.json"
    result = run_script(
        "extract_journal_palette.py",
        "--image",
        image_path,
        "--out",
        out_path,
        "--n-colors",
        6,
        "--name",
        "synthetic_dynamic",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert out_path.is_file()
    data = json.loads(out_path.read_text(encoding="utf-8"))
    assert data["schema_version"] == 1
    assert data["palette_name"] == "synthetic_dynamic"
    assert data["gate_passed"] is True
    assert data["min_delta_e00"] >= 12.0
    palette = data["palette"]
    discrete = palette["discrete"]
    assert len(discrete) == 6
    assert all(isinstance(color, str) and color.startswith("#") and len(color) == 7 for color in discrete)
    tokens = palettes.load_tokens(TOKENS)
    assert palettes.validate_palette_colors(discrete, tokens=tokens) == []
    assert len(palette["pastel"]) == len(discrete)
    assert len(palette["sequential"]) == 5
    assert len(palette["diverging"]) == 5
    for key in ("trough", "grid", "rule", "ink"):
        assert key in palette["semantic"]
    assert set(palette["wcag_text_on_discrete"]) == set(discrete)
    assert data["wcag_text_on_discrete"] == palette["wcag_text_on_discrete"]

    spec = _valid_spec_dict()
    spec["palette"] = "synthetic_dynamic"
    spec_path = _write_json_spec(tmp_path, spec, "dynamic_spec.json")
    check = run_script(
        "check_composite_spec.py",
        "--spec",
        spec_path,
        "--custom-palette",
        out_path,
    )
    assert check.returncode == 0, check.stdout + check.stderr
    assert json.loads(check.stdout)["summary"]["custom_palette_used"] is True


def test_extract_journal_palette_fail_closed_on_grey_or_neon_only_image(tmp_path: Path) -> None:
    image_path = tmp_path / "grey_neon_only.png"
    img = Image.new("RGB", (240, 160), (245, 245, 245))
    draw = ImageDraw.Draw(img)
    draw.rectangle((20, 20, 100, 140), fill=(40, 40, 40))
    draw.rectangle((120, 20, 150, 140), fill=(255, 0, 0))
    draw.rectangle((170, 20, 200, 140), fill=(0, 255, 0))
    img.save(image_path, format="PNG")
    out_path = tmp_path / "should_not_exist.json"
    result = run_script(
        "extract_journal_palette.py",
        "--image",
        image_path,
        "--out",
        out_path,
    )
    assert result.returncode == 1
    assert "fewer than 3 compliant muted" in result.stderr
    assert not out_path.exists()


def _has_git_ancestor(path: Path) -> bool:
    resolved = path.resolve(strict=False)
    return any((candidate / ".git").exists() for candidate in (resolved, *resolved.parents))


def _run_jit_offline(
    out_dir: Path,
    extra_args: list[object],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> tuple[int, str, str]:
    argv = [str(arg) for arg in extra_args]
    if not _has_git_ancestor(out_dir):
        result = run_script("jit_benchmark_hunt.py", *argv)
        return result.returncode, result.stdout, result.stderr
    jit_mod = _load_module("jit_benchmark_hunt_under_test", SCRIPTS / "jit_benchmark_hunt.py")
    monkeypatch.setattr(jit_mod, "forbidden_output_reason", lambda _path: None)
    rc = jit_mod.main(argv)
    captured = capsys.readouterr()
    return rc, captured.out, captured.err


def test_jit_offline_fixture_generates_moodboard_manifest_and_pngs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    out_dir = tmp_path / "jit_refs"
    rc, stdout, stderr = _run_jit_offline(
        out_dir,
        [
            "--query",
            "calibration decision curve external validation",
            "--perspective",
            "calibration-dca-gating",
            "--out",
            out_dir,
            "--offline-fixture",
            FIXTURES / "epmc_2026_mock.json",
            "--max-figures",
            3,
        ],
        monkeypatch,
        capsys,
    )
    assert rc == 0, stdout + stderr
    moodboard = out_dir / "jit_moodboard.md"
    manifest_path = out_dir / "jit_manifest.json"
    assert moodboard.is_file()
    assert manifest_path.is_file()

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["mode"] == "offline-fixture"
    assert manifest["figure_count"] == 3
    assert manifest["errors"] == []
    assert len(manifest["figures"]) == 3
    assert all("Extended Data" not in item["figure_label"] for item in manifest["figures"])
    pngs = sorted(out_dir.glob("*.png"))
    assert len(pngs) == 3
    for png in pngs:
        with Image.open(png) as img:
            assert img.size == (1000, 600)
            assert img.format == "PNG"
    for item in manifest["figures"]:
        assert item["local_png_path"]
        assert Path(item["local_png_path"]).is_file()
        assert (item["width_px"], item["height_px"]) == (1000, 600)
        assert item["perspective"] == "calibration-dca-gating"

    text = moodboard.read_text(encoding="utf-8")
    assert "| # | Figure | Journal | Year | PMCID | PMID | License | PNG | Dimensions |" in text
    for required in (
        "PMCID:",
        "PMID:",
        "DOI:",
        "Journal:",
        "Year:",
        "License:",
        "GitHub repos:",
        "Figure label:",
        "Local PNG path:",
        "Pixel dimensions:",
        "Perspective:",
        "PMC90026001",
    ):
        assert required in text


def test_jit_offline_skip_download_still_writes_metadata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    out_dir = tmp_path / "jit_refs_skip"
    rc, stdout, stderr = _run_jit_offline(
        out_dir,
        [
            "--query",
            "cohort coverage bias audit",
            "--perspective",
            "forensic-bias-autopsy",
            "--out",
            out_dir,
            "--offline-fixture",
            FIXTURES / "epmc_2026_mock.json",
            "--skip-download",
        ],
        monkeypatch,
        capsys,
    )
    assert rc == 0, stdout + stderr
    manifest = json.loads((out_dir / "jit_manifest.json").read_text(encoding="utf-8"))
    assert manifest["figure_count"] == 4
    assert manifest["download_enabled"] is False
    assert not list(out_dir.glob("*.png"))
    assert all(item["local_png_path"] is None for item in manifest["figures"])


def test_jit_fail_closed_when_output_is_inside_git_repo() -> None:
    forbidden_out = REPO_ROOT / "medfig-medai4s" / "tests" / "repo_forbidden_jit_output"
    result = run_script(
        "jit_benchmark_hunt.py",
        "--query",
        "calibration",
        "--perspective",
        "calibration-dca-gating",
        "--out",
        forbidden_out,
        "--offline-fixture",
        FIXTURES / "epmc_2026_mock.json",
        "--skip-download",
    )
    assert result.returncode == 2
    assert "inside a Git repository" in result.stderr
    assert not forbidden_out.exists()


@pytest.mark.skipif(os.name != "nt", reason="drive-letter guard is Windows-specific")
def test_jit_fail_closed_when_output_is_on_system_c_drive() -> None:
    system_drive = os.environ.get("SystemDrive")
    if not system_drive or not system_drive.upper().startswith("C"):
        pytest.skip("system drive is not C: on this machine")
    forbidden_out = Path(system_drive + "\\") / "orca_medai4s_jit_forbidden_output"
    result = run_script(
        "jit_benchmark_hunt.py",
        "--query",
        "calibration",
        "--perspective",
        "calibration-dca-gating",
        "--out",
        forbidden_out,
        "--offline-fixture",
        FIXTURES / "epmc_2026_mock.json",
        "--skip-download",
    )
    assert result.returncode == 2
    assert "drive C" in result.stderr
    assert not forbidden_out.exists()


def _write_vector_panel_pdf(path: Path, width_in: float, height_in: float, color: tuple[float, float, float], tag: str) -> None:
    doc = pymupdf.open()
    page = doc.new_page(width=width_in * 72.0, height=height_in * 72.0)
    page.draw_rect(
        pymupdf.Rect(8, 8, width_in * 72.0 - 8, height_in * 72.0 - 8),
        color=(0.1, 0.1, 0.1),
        fill=color,
        width=0.8,
    )
    page.draw_line((0, 0), (width_in * 72.0, height_in * 72.0), color=(1, 1, 1), width=1.2)
    page.insert_text((16, 28), tag, fontsize=12, fontname="hebo", color=(1, 1, 1))
    doc.save(path)
    doc.close()


def _write_compose_fixture(tmp_path: Path, second_x_in: float = 2.4) -> Path:
    _write_vector_panel_pdf(tmp_path / "panel_a.pdf", 2.0, 1.5, (0.31, 0.53, 0.72), "A")
    _write_vector_panel_pdf(tmp_path / "panel_b.pdf", 2.5, 1.5, (0.23, 0.56, 0.52), "B")
    (tmp_path / "frozen_results.csv").write_text("cohort,auc\ninternal,0.91\nexternal,0.87\n", encoding="utf-8")
    manifest = {
        "figure_id": "fig_test_exact_translation",
        "title": "Calibration coupling with a focused discrimination panel",
        "palette": "nature_clinical_slate",
        "kind": "main",
        "canvas_in": {"width": 5.0, "height": 2.2},
        "panel_letter_pt": 8.0,
        "panel_letter_bold": True,
        "panel_letter_color": "#1A1F24",
        "source_files": ["frozen_results.csv"],
        "anchors": {"hero_panel": "a", "reading_order": ["a", "b"]},
        "panels": [
            {
                "id": "a",
                "title": "Axis-locked calibration and decision-curve anchor",
                "role": "composite_anchor",
                "pdf": "panel_a.pdf",
                "x_in": 0.3,
                "y_in": 0.25,
                "label": "a",
            },
            {
                "id": "b",
                "title": "Focused ROC mean and variability",
                "role": "focused_single",
                "pdf": "panel_b.pdf",
                "x_in": second_x_in,
                "y_in": 0.25,
                "label": "b",
            },
        ],
    }
    manifest_path = tmp_path / "compose_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest_path


def _expected_contact_sheet_size(panel_crop_sizes: list[tuple[int, int]], cols: int) -> tuple[int, int]:
    strip_h = 28
    gutter = 16
    effective_cols = min(cols, len(panel_crop_sizes))
    rows = (len(panel_crop_sizes) + effective_cols - 1) // effective_cols
    col_widths = [0] * effective_cols
    row_heights = [0] * rows
    for idx, (crop_w, crop_h) in enumerate(panel_crop_sizes):
        tile_w = crop_w
        tile_h = crop_h + strip_h
        col_widths[idx % effective_cols] = max(col_widths[idx % effective_cols], tile_w)
        row_heights[idx // effective_cols] = max(row_heights[idx // effective_cols], tile_h)
    width = 2 * gutter + sum(col_widths) + gutter * (effective_cols - 1)
    height = 2 * gutter + sum(row_heights) + gutter * (rows - 1)
    return width, height


@pytest.mark.parametrize("dpi", [300, 600])
def test_compose_vector_figure_exact_translation_outputs_and_provenance(tmp_path: Path, dpi: int) -> None:
    manifest_path = _write_compose_fixture(tmp_path)
    out_dir = tmp_path / "composed"
    result = run_script(
        "compose_vector_figure.py",
        "--manifest",
        manifest_path,
        "--out-dir",
        out_dir,
        "--dpi",
        dpi,
        "--contact-cols",
        2,
    )
    assert result.returncode == 0, result.stdout + result.stderr

    figure_id = "fig_test_exact_translation"
    figure_pdf = out_dir / "figure.pdf"
    figure_png = out_dir / "figure.png"
    named_pdf = out_dir / f"{figure_id}.pdf"
    named_png = out_dir / f"{figure_id}.png"
    bboxes_json = out_dir / "panel_bboxes.json"
    contact_png = out_dir / "contact_sheet.png"
    source_json = out_dir / f"{figure_id}.source.json"
    caption_md = out_dir / f"{figure_id}.caption.md"
    panels_dir = out_dir / "panels" / figure_id
    expected_files = [
        figure_pdf,
        figure_png,
        named_pdf,
        named_png,
        bboxes_json,
        contact_png,
        source_json,
        caption_md,
        panels_dir / f"{figure_id}_a.pdf",
        panels_dir / f"{figure_id}_a.svg",
        panels_dir / f"{figure_id}_b.pdf",
        panels_dir / f"{figure_id}_b.svg",
    ]
    for path in expected_files:
        assert path.is_file(), path
    assert figure_pdf.read_bytes() == named_pdf.read_bytes()
    assert figure_png.read_bytes() == named_png.read_bytes()
    assert (panels_dir / f"{figure_id}_a.pdf").read_bytes() == (tmp_path / "panel_a.pdf").read_bytes()
    assert (panels_dir / f"{figure_id}_a.svg").read_text(encoding="utf-8").lstrip().startswith("<svg")

    with Image.open(figure_png) as img:
        assert img.size == (int(round(5.0 * dpi)), int(round(2.2 * dpi)))
        fig_dpi = img.info.get("dpi")
        assert fig_dpi is not None
        assert fig_dpi[0] == pytest.approx(dpi, abs=0.1)
        assert fig_dpi[1] == pytest.approx(dpi, abs=0.1)

    pdf_doc = pymupdf.open(figure_pdf)
    try:
        assert pdf_doc.page_count == 1
        assert pdf_doc[0].rect.width == pytest.approx(5.0 * 72.0)
        assert pdf_doc[0].rect.height == pytest.approx(2.2 * 72.0)
        assert pdf_doc[0].get_images(full=True) == []
    finally:
        pdf_doc.close()

    bbox_doc = json.loads(bboxes_json.read_text(encoding="utf-8"))
    assert bbox_doc["figure_id"] == figure_id
    assert bbox_doc["canvas_in"] == {"height": 2.2, "width": 5.0}
    assert bbox_doc["dpi"] == dpi
    assert [panel["id"] for panel in bbox_doc["panels"]] == ["a", "b"]
    assert bbox_doc["panels"][0]["bbox_norm"] == [0.06, 0.1136, 0.4, 0.6818]
    assert bbox_doc["panels"][1]["bbox_norm"] == [0.48, 0.1136, 0.5, 0.6818]
    assert bbox_doc["panels"][0]["rect_pt"] == [21.6, 18.0, 165.6, 126.0]
    assert bbox_doc["panels"][1]["rect_pt"] == [172.8, 18.0, 352.8, 126.0]
    for panel in bbox_doc["panels"]:
        assert panel["scale_x"] == 1.0
        assert panel["scale_y"] == 1.0

    crop_sizes = [(int(round(2.0 * dpi)), int(round(1.5 * dpi))), (int(round(2.5 * dpi)), int(round(1.5 * dpi)))]
    with Image.open(contact_png) as img:
        assert img.size == _expected_contact_sheet_size(crop_sizes, cols=2)
        cs_dpi = img.info.get("dpi")
        assert cs_dpi is not None
        assert cs_dpi[0] == pytest.approx(dpi, abs=0.1)
        assert cs_dpi[1] == pytest.approx(dpi, abs=0.1)

    provenance = json.loads(source_json.read_text(encoding="utf-8"))
    assert provenance["schema_version"] == 1
    assert provenance["figure_id"] == figure_id
    assert provenance["palette"] == "nature_clinical_slate"
    assert provenance["dpi"] == dpi
    assert provenance["canvas_in"] == {"height": 2.2, "width": 5.0}
    assert len(provenance["panels"]) == 2
    assert provenance["panels"][0]["bbox"] == [0.06, 0.1136, 0.4, 0.6818]
    assert provenance["panels"][0]["role"] == "composite_anchor"
    assert provenance["panels"][1]["role"] == "focused_single"
    assert provenance["values"]["panels"] == provenance["panels"]
    assert provenance["definitions"] == {}
    expected_sha = hashlib.sha256((tmp_path / "frozen_results.csv").read_bytes()).hexdigest()
    assert provenance["source_files"] == {"frozen_results.csv": expected_sha}
    assert provenance["inputs"][0]["sha256"] == expected_sha
    assert provenance["anchors"]["hero_panel"] == "a"
    assert provenance["vector_hygiene"]["status"] == "pass"
    assert provenance["vector_hygiene"]["indexed_raster_images"] == 0
    assert len(provenance["vector_hygiene"]["panels"]) == 2
    first_fonts = provenance["vector_hygiene"]["panels"][0]["fonts"]
    assert any(font["basefont"] == "Helvetica-Bold" for font in first_fonts)
    assert all("subset_prefix" in font and "truetype_embedding" in font for font in first_fonts)
    assert provenance["qa_status"] == "passed"

    caption = caption_md.read_text(encoding="utf-8")
    assert "Calibration coupling with a focused discrimination panel" in caption
    assert "Axis-locked calibration and decision-curve anchor" in caption
    assert "composite_anchor" in caption
    assert "Focused ROC mean and variability" in caption
    assert "focused_single" in caption


def test_compose_vector_figure_fail_closed_when_panel_clips_canvas(tmp_path: Path) -> None:
    manifest_path = _write_compose_fixture(tmp_path, second_x_in=2.6)
    out_dir = tmp_path / "composed_clipped"
    result = run_script(
        "compose_vector_figure.py",
        "--manifest",
        manifest_path,
        "--out-dir",
        out_dir,
        "--dpi",
        300,
    )
    assert result.returncode == 1
    assert "clips outside canvas" in result.stderr
    for relative in (
        "figure.pdf",
        "figure.png",
        "fig_test_exact_translation.pdf",
        "fig_test_exact_translation.png",
        "panel_bboxes.json",
        "contact_sheet.png",
        "fig_test_exact_translation.source.json",
        "fig_test_exact_translation.caption.md",
    ):
        assert not (out_dir / relative).exists()
    assert not (out_dir / "panels").exists()


def _write_indexed_raster_pdf(path: Path, width_in: float, height_in: float) -> None:
    width_pt = int(round(width_in * 72.0))
    height_pt = int(round(height_in * 72.0))
    objects: list[bytes] = []
    objects.append(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")
    objects.append(b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n")
    objects.append(
        f"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width_pt} {height_pt}] "
        "/Resources << /XObject << /Im1 5 0 R >> >> /Contents 4 0 R >>\nendobj\n".encode("ascii")
    )
    content = f"q\n{width_pt} 0 0 {height_pt} 0 0 cm\n/Im1 Do\nQ\n".encode("ascii")
    objects.append(b"4 0 obj\n<< /Length " + str(len(content)).encode("ascii") + b" >>\nstream\n" + content + b"endstream\nendobj\n")
    image_data = bytes([0, 1, 1, 0])
    objects.append(
        b"5 0 obj\n<< /Type /XObject /Subtype /Image /Width 2 /Height 2 "
        b"/ColorSpace [/Indexed /DeviceRGB 1 <000000FF0000>] /BitsPerComponent 8 /Length "
        + str(len(image_data)).encode("ascii")
        + b" >>\nstream\n"
        + image_data
        + b"\nendstream\nendobj\n"
    )
    pdf = b"%PDF-1.4\n"
    offsets = [0]
    for obj in objects:
        offsets.append(len(pdf))
        pdf += obj
    xref_pos = len(pdf)
    pdf += b"xref\n0 6\n0000000000 65535 f \n"
    for offset in offsets[1:]:
        pdf += f"{offset:010d} 00000 n \n".encode("ascii")
    pdf += b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n" + str(xref_pos).encode("ascii") + b"\n%%EOF\n"
    path.write_bytes(pdf)


def test_compose_vector_hygiene_warns_cleanly_for_indexed_raster(tmp_path: Path) -> None:
    _write_indexed_raster_pdf(tmp_path / "indexed_panel.pdf", 2.0, 1.5)
    _write_vector_panel_pdf(tmp_path / "panel_b.pdf", 2.5, 1.5, (0.23, 0.56, 0.52), "B")
    manifest = {
        "figure_id": "fig_indexed_hygiene",
        "canvas_in": {"width": 5.0, "height": 2.2},
        "panels": [
            {"id": "a", "pdf": "indexed_panel.pdf", "x_in": 0.3, "y_in": 0.25, "label": "a"},
            {"id": "b", "pdf": "panel_b.pdf", "x_in": 2.4, "y_in": 0.25, "label": "b"},
        ],
    }
    manifest_path = tmp_path / "indexed_manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    out_dir = tmp_path / "composed_indexed"
    result = run_script(
        "compose_vector_figure.py",
        "--manifest",
        manifest_path,
        "--out-dir",
        out_dir,
        "--dpi",
        300,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    provenance = json.loads((out_dir / "fig_indexed_hygiene.source.json").read_text(encoding="utf-8"))
    assert provenance["vector_hygiene"]["status"] == "warn"
    assert provenance["vector_hygiene"]["indexed_raster_images"] == 1
    assert provenance["qa_status"] == "passed_with_warnings"
    panel_a = provenance["vector_hygiene"]["panels"][0]
    assert panel_a["indexed_raster_images"] == 1
    assert "indexed-color raster" in panel_a["warnings"][0]


def test_compose_vector_figure_preserves_values_and_definitions(tmp_path: Path) -> None:
    manifest_path = _write_compose_fixture(tmp_path)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["values"] = {"a_ece": 0.019, "a_auroc": 0.89}
    manifest["definitions"] = {
        "a_ece": "Expected calibration error across 10 predicted-risk bins.",
        "a_auroc": "External cohort area under the receiver operating characteristic curve.",
    }
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    out_dir = tmp_path / "composed_contract"
    result = run_script(
        "compose_vector_figure.py",
        "--manifest",
        manifest_path,
        "--out-dir",
        out_dir,
        "--dpi",
        600,
    )
    assert result.returncode == 0, result.stdout + result.stderr

    provenance = json.loads((out_dir / "fig_test_exact_translation.source.json").read_text(encoding="utf-8"))
    assert provenance["values"]["a_ece"] == pytest.approx(0.019)
    assert provenance["values"]["a_auroc"] == pytest.approx(0.89)
    assert provenance["values"]["panels"] == provenance["panels"]
    assert provenance["definitions"] == manifest["definitions"]

    for field, bad_value in (("values", ["not", "a", "dict"]), ("definitions", "not-a-dict")):
        bad_manifest = dict(manifest)
        bad_manifest[field] = bad_value
        bad_path = tmp_path / f"bad_{field}.json"
        bad_path.write_text(json.dumps(bad_manifest), encoding="utf-8")
        bad_out = tmp_path / f"out_bad_{field}"
        bad_res = run_script(
            "compose_vector_figure.py",
            "--manifest",
            bad_path,
            "--out-dir",
            bad_out,
            "--dpi",
            300,
        )
        assert bad_res.returncode == 1
        assert f"{field} must be an object" in bad_res.stderr
        assert not bad_out.exists()
