from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pymupdf
import pytest
from PIL import Image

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


def test_editorial_palettes_load_and_wcag_contrast_picks() -> None:
    tokens = palettes.load_tokens(TOKENS)
    assert sorted(tokens["palettes"]) == [
        "cell_morandi_plum",
        "lancet_diverging_ink",
        "natmed_amber_teal",
        "nature_clinical_slate",
    ]
    assert sorted(palettes.list_palettes(TOKENS)) == sorted(tokens["palettes"])
    assert palettes.wcag_auto_text_color("#234E73") == "#FFFFFF"
    assert palettes.wcag_auto_text_color("#F3F7FB") == "#1A1F24"


def test_editorial_neon_guard_rejects_neon_and_accepts_muted_hexes() -> None:
    tokens = palettes.load_tokens(TOKENS)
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


def test_check_composite_spec_valid_yaml_passes_and_writes_receipt(tmp_path: Path) -> None:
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


def test_jit_offline_fixture_generates_moodboard_manifest_and_pngs(tmp_path: Path) -> None:
    out_dir = tmp_path / "jit_refs"
    result = run_script(
        "jit_benchmark_hunt.py",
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
    )
    assert result.returncode == 0, result.stdout + result.stderr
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


def test_jit_offline_skip_download_still_writes_metadata(tmp_path: Path) -> None:
    out_dir = tmp_path / "jit_refs_skip"
    result = run_script(
        "jit_benchmark_hunt.py",
        "--query",
        "cohort coverage bias audit",
        "--perspective",
        "forensic-bias-autopsy",
        "--out",
        out_dir,
        "--offline-fixture",
        FIXTURES / "epmc_2026_mock.json",
        "--skip-download",
    )
    assert result.returncode == 0, result.stdout + result.stderr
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
    manifest = {
        "figure_id": "fig_test_exact_translation",
        "canvas_in": {"width": 5.0, "height": 2.2},
        "panel_letter_pt": 8.0,
        "panel_letter_bold": True,
        "panel_letter_color": "#1A1F24",
        "panels": [
            {"id": "a", "pdf": "panel_a.pdf", "x_in": 0.3, "y_in": 0.25, "label": "a"},
            {"id": "b", "pdf": "panel_b.pdf", "x_in": second_x_in, "y_in": 0.25, "label": "b"},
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
def test_compose_vector_figure_exact_translation_and_geometry(tmp_path: Path, dpi: int) -> None:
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

    figure_pdf = out_dir / "figure.pdf"
    figure_png = out_dir / "figure.png"
    bboxes_json = out_dir / "panel_bboxes.json"
    contact_png = out_dir / "contact_sheet.png"
    for path in (figure_pdf, figure_png, bboxes_json, contact_png):
        assert path.is_file(), path

    with Image.open(figure_png) as img:
        assert img.size == (int(round(5.0 * dpi)), int(round(2.2 * dpi)))

    pdf_doc = pymupdf.open(figure_pdf)
    try:
        assert pdf_doc.page_count == 1
        assert pdf_doc[0].rect.width == pytest.approx(5.0 * 72.0)
        assert pdf_doc[0].rect.height == pytest.approx(2.2 * 72.0)
        assert pdf_doc[0].get_images(full=True) == []
    finally:
        pdf_doc.close()

    bbox_doc = json.loads(bboxes_json.read_text(encoding="utf-8"))
    assert bbox_doc["figure_id"] == "fig_test_exact_translation"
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
    assert not (out_dir / "figure.pdf").exists()
    assert not (out_dir / "figure.png").exists()
    assert not (out_dir / "panel_bboxes.json").exists()
    assert not (out_dir / "contact_sheet.png").exists()
