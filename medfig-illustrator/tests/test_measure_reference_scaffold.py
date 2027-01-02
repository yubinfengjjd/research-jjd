"""Unit tests for pure-local reference scaffold measurement and SVG fidelity comparison."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


TEST_FILE = Path(__file__).resolve()
SCRIPT = TEST_FILE.parents[1] / "scripts" / "measure_reference_scaffold.py"


def load_module():
    spec = importlib.util.spec_from_file_location("measure_reference_scaffold", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


MRS = load_module()


def temporary_directory():
    """Portable temp directory; callers may redirect it with MEDFIG_TEST_TMP."""
    base = os.environ.get("MEDFIG_TEST_TMP")
    if base:
        Path(base).mkdir(parents=True, exist_ok=True)
        return tempfile.TemporaryDirectory(dir=base)
    return tempfile.TemporaryDirectory()


def xywh_rect(x, y, w, h):
    return [x, y, x + w - 1, y + h - 1]


def centered_text(draw, box, text, font, fill="#333333"):
    x, y, w, h = box
    bb = draw.textbbox((0, 0), text, font=font)
    tw, th = bb[2] - bb[0], bb[3] - bb[1]
    draw.text((x + (w - tw) / 2, y + (h - th) / 2 - bb[1]), text, font=font, fill=fill)


def draw_arrow(draw, x0, y, x1, color="#4D4D4D", width=3):
    head = 11
    half = 7
    draw.line([(x0, y), (x1 - head, y)], fill=color, width=width)
    draw.polygon([(x1, y), (x1 - head, y - half), (x1 - head, y + half)], fill=color)


def dashed_line(draw, p0, p1, color, width, dash=8, gap=5):
    x0, y0 = p0
    x1, y1 = p1
    if y0 == y1:
        x = x0
        while x <= x1:
            draw.line([(x, y0), (min(x + dash, x1), y0)], fill=color, width=width)
            x += dash + gap
    else:
        y = y0
        while y <= y1:
            draw.line([(x0, y), (x0, min(y + dash, y1))], fill=color, width=width)
            y += dash + gap


ROW_BOXES = [
    {"x": 80, "y": 98, "w": 250, "h": 110, "fill": "#D9D2E9", "radius": 14, "label": "Cohort selection"},
    {"x": 430, "y": 101, "w": 250, "h": 110, "fill": "#D6E4EE", "radius": 0, "label": "Model training"},
    {"x": 780, "y": 102, "w": 250, "h": 110, "fill": "#F0D5E2", "radius": 14, "label": "Risk prediction"},
]
CONTAINER = {"x": 90, "y": 330, "w": 640, "h": 330, "fill": "#FDECD4", "radius": 18}
CHILDREN = [
    {"x": 130, "y": 390, "w": 220, "h": 110, "fill": "#D6E4EE", "radius": 10, "label": "Feature encoder"},
    {"x": 430, "y": 390, "w": 220, "h": 110, "fill": "#E6D9F2", "radius": 10, "label": "Outcome head"},
]
# Pillow strokes expand one pixel outside the nominal dashed rectangle on every side.
SLOT_VISUAL = {"x": 799, "y": 369, "w": 303, "h": 223, "fill": "#F2F2F2"}


def write_reference(path):
    im = Image.new("RGB", (1200, 800), "white")
    draw = ImageDraw.Draw(im)
    font = ImageFont.load_default(size=18)
    small = ImageFont.load_default(size=16)

    for spec in ROW_BOXES:
        rect = xywh_rect(spec["x"], spec["y"], spec["w"], spec["h"])
        if spec["radius"]:
            draw.rounded_rectangle(rect, radius=spec["radius"], fill=spec["fill"])
        else:
            draw.rectangle(rect, fill=spec["fill"])
        centered_text(draw, (spec["x"], spec["y"], spec["w"], spec["h"]), spec["label"], font)

    draw_arrow(draw, 340, 155, 420)
    draw_arrow(draw, 690, 155, 770)

    crect = xywh_rect(CONTAINER["x"], CONTAINER["y"], CONTAINER["w"], CONTAINER["h"])
    draw.rounded_rectangle(crect, radius=CONTAINER["radius"], fill=CONTAINER["fill"])
    draw.text((120, 345), "Training pipeline", font=font, fill="#333333")

    for spec in CHILDREN:
        rect = xywh_rect(spec["x"], spec["y"], spec["w"], spec["h"])
        draw.rounded_rectangle(rect, radius=spec["radius"], fill=spec["fill"])
        centered_text(draw, (spec["x"], spec["y"], spec["w"], spec["h"]), spec["label"], small)
    draw_arrow(draw, 360, 445, 420)

    # Nominal image slot is x=800,y=370,w=300,h=220; the 3 px dashed stroke occupies the
    # visual outer envelope recorded in SLOT_VISUAL.
    draw.rectangle(xywh_rect(800, 370, 300, 220), fill="#F2F2F2")
    for p0, p1 in [
        ((800, 370), (1099, 370)),
        ((800, 589), (1099, 589)),
        ((800, 370), (800, 589)),
        ((1099, 370), (1099, 589)),
    ]:
        dashed_line(draw, p0, p1, "#666666", 3)

    im.save(path)


def accurate_svg(boxes_shift=0, aspect=False, include_arrows=True, include_text=True):
    canvas = 'width="600" height="600" viewBox="0 0 600 600"' if aspect else 'width="1200" height="800" viewBox="0 0 1200 800"'
    pieces = [
        f'<svg xmlns="http://www.w3.org/2000/svg" {canvas}>',
        '<rect x="0" y="0" width="1200" height="800" fill="#FFFFFF"/>',
    ]
    entries = [
        ("panel-a", 80, 98, 250, 110, "#D9D2E9", ' rx="14"'),
        ("panel-b", 430, 101, 250, 110, "#D6E4EE", ""),
        ("panel-c", 780, 102, 250, 110, "#F0D5E2", ' rx="14"'),
        ("container", 90, 330, 640, 330, "#FDECD4", ' rx="18"'),
        ("slot", 799, 369, 303, 223, "#F2F2F2", ' stroke="#666666" stroke-width="3" stroke-dasharray="8 5"'),
        ("child-a", 130, 390, 220, 110, "#D6E4EE", ' rx="10"'),
        ("child-b", 430, 390, 220, 110, "#E6D9F2", ' rx="10"'),
    ]
    for eid, x, y, w, h, fill, extra in entries:
        pieces.append(
            f'<rect id="{eid}" x="{x + boxes_shift}" y="{y}" width="{w}" height="{h}" fill="{fill}"{extra}/>'
        )
    if include_arrows:
        arrows = [
            ("arrow-1", 340, 155, 420, 155),
            ("arrow-2", 690, 155, 770, 155),
            ("arrow-3", 360, 445, 420, 445),
        ]
        for aid, x0, y0, x1, y1 in arrows:
            sx0, sx1 = x0 + boxes_shift, x1 + boxes_shift
            pieces.append(
                f'<line id="{aid}-shaft" x1="{sx0}" y1="{y0}" x2="{sx1 - 11}" y2="{y1}" '
                'stroke="#4D4D4D" stroke-width="3" data-collision-role="connector"/>'
            )
            pieces.append(
                f'<polygon id="{aid}-head" points="{sx1},{y1} {sx1 - 11},{y1 - 7} {sx1 - 11},{y1 + 7}" '
                'fill="#4D4D4D" data-collision-role="arrow"/>'
            )
    if include_text:
        labels = [
            ("txt-a", 205, 159, "middle", 18, "Cohort selection"),
            ("txt-b", 555, 162, "middle", 18, "Model training"),
            ("txt-c", 905, 163, "middle", 18, "Risk prediction"),
            ("txt-pipe", 120, 362, "start", 18, "Training pipeline"),
            ("txt-ca", 240, 451, "middle", 16, "Feature encoder"),
            ("txt-cb", 540, 451, "middle", 16, "Outcome head"),
        ]
        for tid, tx, ty, anchor, fsize, text in labels:
            pieces.append(
                f'<text id="{tid}" x="{tx + boxes_shift}" y="{ty}" text-anchor="{anchor}" '
                f'font-family="Arial" font-size="{fsize}" fill="#333333">{text}</text>'
            )
    pieces.append("</svg>")
    return "\n".join(pieces) + "\n"


def write_spec(path):
    Path(path).write_text(
        "palette:\n"
        "  methods:\n"
        "    blue: \"#0072B2\"\n"
        "  accents:\n"
        "    orange: \"#D55E00\"\n",
        encoding="utf-8",
    )


def write_blue_reference(path, fill="#5190FB"):
    im = Image.new("RGB", (500, 300), "white")
    draw = ImageDraw.Draw(im)
    draw.rectangle(xywh_rect(80, 60, 200, 120), fill=fill)
    im.save(path)


def blue_svg(fill="#0072B2"):
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="500" height="300" viewBox="0 0 500 300">\n'
        '<rect x="0" y="0" width="500" height="300" fill="#FFFFFF"/>\n'
        f'<rect id="blue-box" x="80" y="60" width="200" height="120" fill="{fill}"/>\n'
        "</svg>\n"
    )


def run_cli(args, cwd=None):
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, "-X", "utf8", str(SCRIPT), *args],
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def bbox_edge_error(measured, expected):
    b = measured["raw_bbox"]
    return max(
        abs(b["x"] - expected["x"]),
        abs(b["y"] - expected["y"]),
        abs((b["x"] + b["width"]) - (expected["x"] + expected["w"])),
        abs((b["y"] + b["height"]) - (expected["y"] + expected["h"])),
    )



class SyntheticScaffoldTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmpctx = temporary_directory()
        cls.tmp = Path(cls.tmpctx.name)
        cls.reference = cls.tmp / "synthetic-reference.png"
        cls.measurements_path = cls.tmp / "reference-measurements.json"
        cls.overlay_path = cls.tmp / "ruler-overlay.png"
        write_reference(cls.reference)
        cls.proc = run_cli(
            [
                "measure",
                "--image",
                str(cls.reference),
                "--out",
                str(cls.measurements_path),
                "--overlay-out",
                str(cls.overlay_path),
            ]
        )
        if cls.proc.returncode != 0:
            raise AssertionError(f"measure CLI failed\nSTDOUT:{cls.proc.stdout}\nSTDERR:{cls.proc.stderr}")
        cls.measurements = json.loads(cls.measurements_path.read_text(encoding="utf-8"))

    @classmethod
    def tearDownClass(cls):
        cls.tmpctx.cleanup()

    def test_canvas_background_method_guard_overlay_and_runtime(self):
        data = self.measurements
        self.assertEqual(data["canvas"]["width_px"], 1200)
        self.assertEqual(data["canvas"]["height_px"], 800)
        self.assertEqual(data["canvas"]["aspect_ratio"], 1.5)
        self.assertEqual(data["canvas"]["background_hex"], "#FFFFFF")
        self.assertEqual(data["canvas"]["background_rgb"], [255, 255, 255])
        self.assertTrue(data["palette"]["detected_fills"])
        self.assertEqual(data["method_guard"], {
            "contour_tracing_used": False,
            "raster_embedded": False,
            "external_api_used": False,
        })
        self.assertLess(float(data["timing_ms"]), 3000.0)
        self.assertTrue(self.overlay_path.exists())
        with Image.open(self.overlay_path) as overlay:
            overlay.verify()
        with Image.open(self.overlay_path) as overlay:
            self.assertEqual(overlay.size, (1200, 800))
        self.assertIn("SCAFFOLD|boxes=", self.proc.stdout)

    def test_all_panels_and_dashed_slot_measured_accurately(self):
        expected = [*ROW_BOXES, CONTAINER, *CHILDREN, SLOT_VISUAL]
        self.assertEqual(len(self.measurements["boxes"]), len(expected))
        for spec in expected:
            cx = spec["x"] + spec["w"] / 2
            cy = spec["y"] + spec["h"] / 2
            candidates = sorted(
                self.measurements["boxes"],
                key=lambda box: abs((box["raw_bbox"]["x"] + box["raw_bbox"]["width"] / 2) - cx)
                + abs((box["raw_bbox"]["y"] + box["raw_bbox"]["height"] / 2) - cy),
            )
            box = candidates[0]
            self.assertLessEqual(bbox_edge_error(box, spec), 3.5, f"{spec} vs {box}")
            expected_rgb = MRS.hex_to_rgb(spec["fill"])
            self.assertLessEqual(MRS.delta_e76(box["fill_rgb"], expected_rgb), 2.5, f"{spec} fill {box['fill_hex']}")
        slot = next(
            box for box in self.measurements["boxes"]
            if abs(box["raw_bbox"]["x"] - SLOT_VISUAL["x"]) <= 3.5 and abs(box["raw_bbox"]["y"] - SLOT_VISUAL["y"]) <= 3.5
        )
        self.assertEqual(slot["kind"], "dashed_slot")
        self.assertGreaterEqual(slot["border_width_px"], 2.0)
        self.assertLessEqual(slot["border_width_px"], 4.0)
        self.assertEqual(slot["border_hex"], "#666666")

    def test_collinear_grid_snapping_and_row_bands(self):
        row = []
        for spec in ROW_BOXES:
            cx = spec["x"] + spec["w"] / 2
            cy = spec["y"] + spec["h"] / 2
            row.append(min(
                self.measurements["boxes"],
                key=lambda box: abs((box["raw_bbox"]["x"] + box["raw_bbox"]["width"] / 2) - cx)
                + abs((box["raw_bbox"]["y"] + box["raw_bbox"]["height"] / 2) - cy),
            ))
        snapped_y = {box["snapped_bbox"]["y"] for box in row}
        self.assertEqual(len(snapped_y), 1, f"jittered row did not snap: {snapped_y}")
        mean_top = sum(spec["y"] for spec in ROW_BOXES) / len(ROW_BOXES)
        self.assertLessEqual(abs(next(iter(snapped_y)) - mean_top), 1.0)
        self.assertTrue(any(abs(g - mean_top) <= 1.0 for g in self.measurements["grid"]["y_guides"]))
        self.assertEqual({box["row_band"] for box in row}, {0})
        lower = [box for box in self.measurements["boxes"] if box not in row]
        self.assertEqual({box["row_band"] for box in lower}, {1})

    def test_parent_child_nesting_connectors_and_text_assignment(self):
        boxes = self.measurements["boxes"]
        container = min(boxes, key=lambda box: abs(box["raw_bbox"]["x"] - CONTAINER["x"]) + abs(box["raw_bbox"]["y"] - CONTAINER["y"]))
        children = [
            min(boxes, key=lambda box, spec=spec: abs(box["raw_bbox"]["x"] - spec["x"]) + abs(box["raw_bbox"]["y"] - spec["y"]))
            for spec in CHILDREN
        ]
        for child in children:
            self.assertEqual(child["parent_box_id"], container["id"])
        self.assertIsNone(container["parent_box_id"])

        conns = self.measurements["connectors"]
        self.assertGreaterEqual(len(conns), 3)
        row_conns = [c for c in conns if c["orientation"] == "horizontal" and min(c["start"][1], c["end"][1]) < 250]
        self.assertEqual(len(row_conns), 2)
        for conn in row_conns:
            self.assertIsNotNone(conn["from_box_id"])
            self.assertIsNotNone(conn["to_box_id"])
            self.assertNotEqual(conn["from_box_id"], conn["to_box_id"])
            self.assertTrue(conn["has_arrowhead_hint"])
        child_conn = min(conns, key=lambda c: abs(c["start"][1] - 445) + abs(c["end"][1] - 445))
        self.assertEqual(child_conn["from_box_id"], children[0]["id"])
        self.assertEqual(child_conn["to_box_id"], children[1]["id"])

        text_regions = self.measurements["text_regions"]
        self.assertGreaterEqual(len(text_regions), 6)
        assigned = [txt for txt in text_regions if txt["container_box_id"]]
        self.assertGreaterEqual(len(assigned), 6)
        for txt in assigned:
            self.assertEqual(txt["ink_hex"], "#333333")
            self.assertIn(txt["alignment_hint"], {"left", "center", "right"})
        child_texts = [txt for txt in text_regions if txt["container_box_id"] in {c["id"] for c in children}]
        self.assertEqual(len(child_texts), 2)


class PaletteAndCompareTest(unittest.TestCase):
    def setUp(self):
        self.tmpctx = temporary_directory()
        self.tmp = Path(self.tmpctx.name)

    def tearDown(self):
        self.tmpctx.cleanup()

    def write_spec_file(self):
        spec = self.tmp / "schematic.yaml"
        write_spec(spec)
        return spec

    def test_spec_palette_drift_snapping(self):
        image = self.tmp / "drifted.png"
        write_blue_reference(image, fill="#5190FB")
        spec = self.write_spec_file()
        result = MRS.measure_image(image, spec_path=spec)
        self.assertEqual(len(result["boxes"]), 1)
        box = result["boxes"][0]
        self.assertEqual(box["fill_hex"], "#5190FB")
        self.assertEqual(box["nearest_spec_name"], "methods.blue")
        self.assertEqual(box["snapped_palette_hex"], "#0072B2")
        self.assertGreater(box["palette_delta_e"], 12.0)

    def test_compare_pass_for_accurate_svg(self):
        reference = self.tmp / "reference.png"
        measurements_path = self.tmp / "measurements.json"
        write_reference(reference)
        measured = MRS.measure_image(reference)
        measurements_path.write_text(json.dumps(measured, ensure_ascii=False), encoding="utf-8")
        svg = self.tmp / "accurate.svg"
        svg.write_text(accurate_svg(), encoding="utf-8")
        report_path = self.tmp / "fidelity.json"
        proc = run_cli([
            "compare",
            "--reference", str(reference),
            "--svg", str(svg),
            "--measurements", str(measurements_path),
            "--report", str(report_path),
        ])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(report["matched_box_count"], 7)
        self.assertEqual(report["matched_connector_count"], 3)
        self.assertEqual(report["matched_arrow_count"], 3)
        self.assertEqual(report["matched_text_count"], 6)
        self.assertGreaterEqual(report["mean_iou"], 0.90)
        self.assertLessEqual(report["mean_bbox_err_px"], 3.5)
        self.assertLessEqual(report["mean_fill_delta_e"], 2.5)
        self.assertIn("FIDELITY|status=PASS", proc.stdout)

    def test_compare_missing_arrows_and_text_fails_red_light(self):
        reference = self.tmp / "reference.png"
        write_reference(reference)
        svg = self.tmp / "missing-all.svg"
        svg.write_text(accurate_svg(include_arrows=False, include_text=False), encoding="utf-8")
        report_path = self.tmp / "missing-all-report.json"
        proc = run_cli([
            "compare",
            "--reference", str(reference),
            "--svg", str(svg),
            "--report", str(report_path),
        ])
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "FAIL")
        self.assertIn("connector_match_rate", report["fail_reasons"])
        self.assertIn("arrow_match_rate", report["fail_reasons"])
        self.assertIn("text_match_rate", report["fail_reasons"])

    def test_compare_missing_text_only_fails_red_light(self):
        reference = self.tmp / "reference.png"
        write_reference(reference)
        svg = self.tmp / "missing-text.svg"
        svg.write_text(accurate_svg(include_arrows=True, include_text=False), encoding="utf-8")
        report_path = self.tmp / "missing-text-report.json"
        proc = run_cli([
            "compare",
            "--reference", str(reference),
            "--svg", str(svg),
            "--report", str(report_path),
        ])
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "FAIL")
        self.assertIn("text_match_rate", report["fail_reasons"])
        self.assertNotIn("connector_match_rate", report["fail_reasons"])

    def test_compare_missing_arrows_only_fails_red_light(self):
        reference = self.tmp / "reference.png"
        write_reference(reference)
        svg = self.tmp / "missing-arrows.svg"
        svg.write_text(accurate_svg(include_arrows=False, include_text=True), encoding="utf-8")
        report_path = self.tmp / "missing-arrows-report.json"
        proc = run_cli([
            "compare",
            "--reference", str(reference),
            "--svg", str(svg),
            "--report", str(report_path),
        ])
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "FAIL")
        self.assertIn("connector_match_rate", report["fail_reasons"])
        self.assertIn("arrow_match_rate", report["fail_reasons"])
        self.assertNotIn("text_match_rate", report["fail_reasons"])

    def _transform_arrowheads_svg(self, mode):
        import xml.etree.ElementTree as ET

        ET.register_namespace("", "http://www.w3.org/2000/svg")
        root = ET.fromstring(accurate_svg())
        for idx, elem in enumerate(root.iter()):
            tag = elem.tag.rsplit("}", 1)[-1]
            if tag != "polygon":
                continue
            pts = [tuple(float(v) for v in p.split(",")) for p in elem.attrib["points"].split()]
            cx = sum(p[0] for p in pts) / len(pts)
            cy = sum(p[1] for p in pts) / len(pts)
            if mode == "flip_vertices":
                elem.attrib["points"] = " ".join(f"{2 * cx - x:.7f},{2 * cy - y:.7f}" for x, y in pts)
            elif mode == "rotate_180":
                elem.attrib["transform"] = f"rotate(180 {cx:.7f} {cy:.7f})"
            elif mode == "rotate_90":
                elem.attrib["transform"] = f"rotate(90 {cx:.7f} {cy:.7f})"
            elif mode == "matrix_180":
                elem.attrib["transform"] = f"matrix(-1 0 0 -1 {2 * cx:.7f} {2 * cy:.7f})"
            elif mode == "flip_first_only" and idx == next(
                i for i, e in enumerate(root.iter()) if e.tag.rsplit("}", 1)[-1] == "polygon"
            ):
                elem.attrib["points"] = " ".join(f"{2 * cx - x:.7f},{2 * cy - y:.7f}" for x, y in pts)
            elif mode == "move_to_tail":
                # Shift arrowhead back to the shaft tail while keeping rightward orientation.
                elem.attrib["transform"] = "translate(-72 0)"
        return ET.tostring(root, encoding="unicode")

    def test_compare_reversed_and_rotated_arrowheads_fail_red_light(self):
        reference = self.tmp / "reference.png"
        write_reference(reference)
        for mode, expect_reversed in (
            ("flip_vertices", True),
            ("rotate_180", True),
            ("matrix_180", True),
            ("rotate_90", False),
            ("move_to_tail", False),
        ):
            with self.subTest(mode=mode):
                svg = self.tmp / f"arrows-{mode}.svg"
                svg.write_text(self._transform_arrowheads_svg(mode), encoding="utf-8")
                report_path = self.tmp / f"arrows-{mode}-report.json"
                proc = run_cli([
                    "compare",
                    "--reference", str(reference),
                    "--svg", str(svg),
                    "--report", str(report_path),
                ])
                self.assertEqual(proc.returncode, 2, f"{mode}: {proc.stdout}\n{proc.stderr}")
                report = json.loads(report_path.read_text(encoding="utf-8"))
                self.assertEqual(report["status"], "FAIL")
                self.assertEqual(report["matched_arrow_count"], 0, report)
                self.assertIn("arrow_match_rate", report["fail_reasons"])
                if expect_reversed:
                    self.assertIn("arrow_direction_mismatch", report["fail_reasons"])

    def test_compare_single_reversed_arrowhead_fails_red_light(self):
        reference = self.tmp / "reference.png"
        write_reference(reference)
        svg = self.tmp / "arrows-one-reversed.svg"
        svg.write_text(self._transform_arrowheads_svg("flip_first_only"), encoding="utf-8")
        report_path = self.tmp / "arrows-one-reversed-report.json"
        proc = run_cli([
            "compare",
            "--reference", str(reference),
            "--svg", str(svg),
            "--report", str(report_path),
        ])
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "FAIL")
        self.assertEqual(report["matched_arrow_count"], 2)
        self.assertIn("arrow_direction_mismatch", report["fail_reasons"])

    def test_compare_closed_path_dart_and_transformed_forward_arrowheads_pass(self):
        reference = self.tmp / "reference.png"
        write_reference(reference)
        svg_text = accurate_svg()
        # Arrow 1: closed triangular <path>; Arrow 2: 4-point chevron dart <path>;
        # Arrow 3: polygon defined at origin positioned with translate + rotate(0).
        svg_text = svg_text.replace(
            '<polygon id="arrow-1-head" points="420,155 409,148 409,162" fill="#4D4D4D" data-collision-role="arrow"/>',
            '<path id="arrow-1-head" d="M 420 155 L 409 148 L 409 162 Z" fill="#4D4D4D" data-collision-role="arrow"/>',
        )
        svg_text = svg_text.replace(
            '<polygon id="arrow-2-head" points="770,155 759,148 759,162" fill="#4D4D4D" data-collision-role="arrow"/>',
            '<path id="arrow-2-head" d="M 770 155 L 759 148 L 762 155 L 759 162 Z" fill="#4D4D4D" data-collision-role="arrow"/>',
        )
        svg_text = svg_text.replace(
            '<polygon id="arrow-3-head" points="420,445 409,438 409,452" fill="#4D4D4D" data-collision-role="arrow"/>',
            '<polygon id="arrow-3-head" points="11,0 0,-7 0,7" transform="translate(409 445) rotate(0)" fill="#4D4D4D" data-collision-role="arrow"/>',
        )
        svg = self.tmp / "arrows-forward-variants.svg"
        svg.write_text(svg_text, encoding="utf-8")
        report_path = self.tmp / "arrows-forward-variants-report.json"
        proc = run_cli([
            "compare",
            "--reference", str(reference),
            "--svg", str(svg),
            "--report", str(report_path),
        ])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(report["matched_arrow_count"], 3)

    def _five_arrow_fixture(self):
        reference = self.tmp / "five-arrows-reference.png"
        write_reference(reference)
        with Image.open(reference) as im:
            draw = ImageDraw.Draw(im)
            for x0, x1 in ((200, 280), (700, 780)):
                draw_arrow(draw, x0, 650, x1)
            im.save(reference)
        svg_text = accurate_svg()
        extra = []
        for idx, (x0, x1) in enumerate(((200, 280), (700, 780)), start=4):
            extra.append(
                f'<line id="arrow-{idx}-shaft" x1="{x0}" y1="650" x2="{x1 - 11}" y2="650" '
                'stroke="#4D4D4D" stroke-width="3" data-collision-role="connector"/>'
            )
            extra.append(
                f'<polygon id="arrow-{idx}-head" points="{x1},650 {x1 - 11},643 {x1 - 11},657" '
                'fill="#4D4D4D" data-collision-role="arrow"/>'
            )
        svg_text = svg_text.replace("</svg>", "\n".join(extra) + "\n</svg>")
        return reference, svg_text

    def test_compare_multi_arrow_single_90_180_and_start_reversal_fail(self):
        import xml.etree.ElementTree as ET

        reference, base_svg = self._five_arrow_fixture()
        ns = "{http://www.w3.org/2000/svg}"
        ET.register_namespace("", "http://www.w3.org/2000/svg")

        # Baseline control succeeds with all detected arrows aligned (reference_text_count
        # can include an extra detected glyph-like fragment on the added arrow inside container).
        ok_svg = self.tmp / "five-correct.svg"
        ok_svg.write_text(base_svg, encoding="utf-8")
        ok_rep = self.tmp / "five-correct.json"
        proc = run_cli(["compare", "--reference", str(reference), "--svg", str(ok_svg), "--report", str(ok_rep)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        ok_data = json.loads(ok_rep.read_text(encoding="utf-8"))
        self.assertIn(ok_data["status"], ("PASS", "WARN"))
        self.assertEqual(ok_data["fail_reasons"], [])
        self.assertEqual(ok_data["matched_arrow_count"], ok_data["reference_arrow_count"])
        self.assertEqual(ok_data["arrow_match_rate"], 1.0)
        self.assertEqual(ok_data["arrow_direction_rejected_count"], 0)

        for mode, expect_reversed in (("one_90", False), ("one_180", True), ("reverse_link", True)):
            with self.subTest(mode=mode):
                root = ET.fromstring(base_svg)
                first = next(root.iter(ns + "polygon"))
                if mode == "one_90":
                    first.set("transform", "rotate(90 412.666666667 155)")
                elif mode == "one_180":
                    first.set("transform", "rotate(180 412.666666667 155)")
                elif mode == "reverse_link":
                    first.set("transform", "translate(-1 0)")
                    first.set("points", "340,155 351,148 351,162")
                    shaft = next(n for n in root.iter(ns + "line") if n.get("id") == "arrow-1-shaft")
                    shaft.set("x1", "351")
                    shaft.set("x2", "420")
                cand = self.tmp / f"five-{mode}.svg"
                cand.write_text(ET.tostring(root, encoding="unicode"), encoding="utf-8")
                rep = self.tmp / f"five-{mode}.json"
                proc = run_cli(["compare", "--reference", str(reference), "--svg", str(cand), "--report", str(rep)])
                self.assertEqual(proc.returncode, 2, f"{mode}: {proc.stdout}\n{proc.stderr}")
                data = json.loads(rep.read_text(encoding="utf-8"))
                self.assertEqual(data["status"], "FAIL")
                self.assertIn("arrow_direction_mismatch", data["fail_reasons"])
                self.assertGreaterEqual(data["arrow_direction_rejected_count"], 1)
                if expect_reversed:
                    self.assertGreaterEqual(data["arrow_reversed_count"], 1)

    def test_compare_multi_arrow_single_missing_stays_warn_without_direction_error(self):
        import xml.etree.ElementTree as ET

        reference, base_svg = self._five_arrow_fixture()
        ns = "{http://www.w3.org/2000/svg}"
        ET.register_namespace("", "http://www.w3.org/2000/svg")
        root = ET.fromstring(base_svg)
        first = next(root.iter(ns + "polygon"))
        root.remove(first)
        cand = self.tmp / "five-missing-one-head.svg"
        cand.write_text(ET.tostring(root, encoding="unicode"), encoding="utf-8")
        rep = self.tmp / "five-missing-one-head.json"
        proc = run_cli(["compare", "--reference", str(reference), "--svg", str(cand), "--report", str(rep)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = json.loads(rep.read_text(encoding="utf-8"))
        self.assertEqual(data["status"], "WARN")
        self.assertNotIn("arrow_direction_mismatch", data["fail_reasons"])
        self.assertEqual(data["arrow_direction_rejected_count"], 0)
        self.assertEqual(data["arrow_reversed_count"], 0)

    def test_compare_symmetric_diamond_near_missing_arrow_stays_warn(self):
        import xml.etree.ElementTree as ET

        reference, base_svg = self._five_arrow_fixture()
        diamond_pts = [(420, 175), (425, 180), (420, 185), (415, 180)]
        diamond_ref = self.tmp / "diamond-reference.png"
        with Image.open(reference) as im:
            ImageDraw.Draw(im).polygon(diamond_pts, fill="#4D4D4D")
            im.save(diamond_ref)

        ns = "{http://www.w3.org/2000/svg}"
        ET.register_namespace("", "http://www.w3.org/2000/svg")
        marker_pts = " ".join(f"{x},{y}" for x, y in diamond_pts)

        # Positive control with diamond marker and all arrows present.
        ok_root = ET.fromstring(base_svg)
        ET.SubElement(ok_root, ns + "polygon", {
            "id": "endpoint-marker", "points": marker_pts, "fill": "#4D4D4D", "data-collision-role": "icon",
        })
        ok_svg = self.tmp / "diamond-correct.svg"
        ok_svg.write_text(ET.tostring(ok_root, encoding="unicode"), encoding="utf-8")
        ok_rep = self.tmp / "diamond-correct.json"
        proc = run_cli(["compare", "--reference", str(diamond_ref), "--svg", str(ok_svg), "--report", str(ok_rep)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        ok_data = json.loads(ok_rep.read_text(encoding="utf-8"))
        self.assertEqual(ok_data["fail_reasons"], [])
        self.assertEqual(ok_data["matched_arrow_count"], ok_data["reference_arrow_count"])
        self.assertEqual(ok_data["arrow_direction_rejected_count"], 0)
        self.assertEqual(ok_data["arrow_reversed_count"], 0)

        # One missing arrow next to symmetric diamond icon must remain WARN / exit 0.
        miss_root = ET.fromstring(base_svg)
        miss_root.remove(next(miss_root.iter(ns + "polygon")))
        ET.SubElement(miss_root, ns + "polygon", {
            "id": "endpoint-marker", "points": marker_pts, "fill": "#4D4D4D", "data-collision-role": "icon",
        })
        miss_svg = self.tmp / "diamond-one-missing.svg"
        miss_svg.write_text(ET.tostring(miss_root, encoding="unicode"), encoding="utf-8")
        miss_rep = self.tmp / "diamond-one-missing.json"
        proc = run_cli(["compare", "--reference", str(diamond_ref), "--svg", str(miss_svg), "--report", str(miss_rep)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        miss_data = json.loads(miss_rep.read_text(encoding="utf-8"))
        self.assertEqual(miss_data["status"], "WARN")
        self.assertEqual(miss_data["matched_arrow_count"], 3)
        self.assertEqual(miss_data["reference_arrow_count"], 4)
        self.assertEqual(miss_data["arrow_direction_rejected_count"], 0)
        self.assertEqual(miss_data["arrow_reversed_count"], 0)
        self.assertEqual(miss_data["fail_reasons"], [])

    def test_compare_bidirectional_arrow_passes_without_false_direction_mismatch(self):
        # Single-line double-headed arrow (A <-> B) plus parallel opposite-direction pair.
        ref_conns = [
            {
                "id": "conn_01",
                "start": [100.0, 100.0],
                "end": [220.0, 100.0],
                "has_arrowhead_hint": True,
            },
            {
                "id": "conn_02",
                "start": [100.0, 160.0],
                "end": [220.0, 160.0],
                "has_arrowhead_hint": True,
            },
            {
                "id": "conn_03",
                "start": [220.0, 190.0],
                "end": [100.0, 190.0],
                "has_arrowhead_hint": True,
            },
        ]
        svg_conns = [
            {"id": "s1", "x1": 100.0, "y1": 100.0, "x2": 220.0, "y2": 100.0},
            {"id": "s2", "x1": 100.0, "y1": 160.0, "x2": 220.0, "y2": 160.0},
            {"id": "s3", "x1": 220.0, "y1": 190.0, "x2": 100.0, "y2": 190.0},
        ]
        svg_arrows = [
            # Double-headed on conn_01: right head at end + left head at start.
            {"id": "h1r", "cx": 212.67, "cy": 100.0, "points": [(220.0, 100.0), (209.0, 93.0), (209.0, 107.0)]},
            {"id": "h1l", "cx": 107.33, "cy": 100.0, "points": [(100.0, 100.0), (111.0, 93.0), (111.0, 107.0)]},
            # Parallel opposite-direction pair conn_02 / conn_03.
            {"id": "h2", "cx": 212.67, "cy": 160.0, "points": [(220.0, 160.0), (209.0, 153.0), (209.0, 167.0)]},
            {"id": "h3", "cx": 107.33, "cy": 190.0, "points": [(100.0, 190.0), (111.0, 183.0), (111.0, 197.0)]},
        ]
        stats = MRS._match_connectors_and_arrows(ref_conns, svg_conns, svg_arrows, 1.0, 1.0, 0.0, 0.0, 500.0)
        self.assertEqual(stats["matched_arrow_count"], 3)
        self.assertEqual(stats["arrow_match_rate"], 1.0)
        self.assertEqual(stats["arrow_direction_rejected_count"], 0)
        self.assertEqual(stats["arrow_reversed_count"], 0)

    def test_compare_r8_intentional_recolor_passes_with_spec(self):
        reference = self.tmp / "drifted-blue.png"
        write_blue_reference(reference, fill="#5190FB")
        spec = self.write_spec_file()
        svg = self.tmp / "canonical-blue.svg"
        svg.write_text(blue_svg("#0072B2"), encoding="utf-8")
        report_path = self.tmp / "r8-report.json"
        proc = run_cli([
            "compare",
            "--reference", str(reference),
            "--svg", str(svg),
            "--spec", str(spec),
            "--report", str(report_path),
        ])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "PASS")
        self.assertGreater(report["mean_fill_delta_e"], 12.0)
        self.assertLessEqual(report["spec_palette_max_delta_e"], 3.0)
        self.assertLessEqual(report["expected_spec_max_delta_e"], 3.0)
        self.assertEqual(report["colour_mismatch_boxes"], [])

    def test_compare_swapped_canonical_colour_fails_red_light_with_spec(self):
        reference = self.tmp / "drifted-blue.png"
        write_blue_reference(reference, fill="#5190FB")
        spec = self.write_spec_file()
        svg = self.tmp / "swapped-orange.svg"
        # #D55E00 IS in palette_spec.yaml (accents.orange), but box_01 in the reference
        # is drifted blue (#5190FB -> expected methods.blue #0072B2). Cross-slot swap must FAIL.
        svg.write_text(blue_svg("#D55E00"), encoding="utf-8")
        report_path = self.tmp / "swapped-report.json"
        proc = run_cli([
            "compare",
            "--reference", str(reference),
            "--svg", str(svg),
            "--spec", str(spec),
            "--report", str(report_path),
        ])
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "FAIL")
        self.assertIn("fill_delta_e", report["fail_reasons"])
        self.assertIn("spec_colour_slot_mismatch", report["fail_reasons"])
        self.assertEqual(report["colour_mismatch_boxes"], ["box_01"])
        self.assertGreater(report["expected_spec_max_delta_e"], 100.0)

    def test_compare_shifted_svg_fails_red_light(self):
        reference = self.tmp / "reference.png"
        write_reference(reference)
        svg = self.tmp / "shifted.svg"
        svg.write_text(accurate_svg(boxes_shift=60), encoding="utf-8")
        report_path = self.tmp / "shifted-report.json"
        proc = run_cli([
            "compare",
            "--reference", str(reference),
            "--svg", str(svg),
            "--report", str(report_path),
        ])
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "FAIL")

    def test_compare_wrong_colour_fails_red_light_without_spec(self):
        reference = self.tmp / "canonical-reference.png"
        write_blue_reference(reference, fill="#0072B2")
        svg = self.tmp / "wrong-colour.svg"
        svg.write_text(blue_svg("#D55E00"), encoding="utf-8")
        report_path = self.tmp / "wrong-colour-report.json"
        proc = run_cli([
            "compare",
            "--reference", str(reference),
            "--svg", str(svg),
            "--report", str(report_path),
        ])
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "FAIL")
        self.assertIn("fill_delta_e", report["fail_reasons"])

    def test_compare_wrong_aspect_fails_red_light(self):
        reference = self.tmp / "reference.png"
        write_reference(reference)
        svg = self.tmp / "wrong-aspect.svg"
        svg.write_text(accurate_svg(aspect=True), encoding="utf-8")
        report_path = self.tmp / "aspect-report.json"
        proc = run_cli([
            "compare",
            "--reference", str(reference),
            "--svg", str(svg),
            "--report", str(report_path),
        ])
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "FAIL")
        self.assertIn("aspect_rel_err", report["fail_reasons"])
        self.assertGreater(report["aspect_rel_err"], 0.05)


class EdgeAndParserTest(unittest.TestCase):
    def setUp(self):
        self.tmpctx = temporary_directory()
        self.tmp = Path(self.tmpctx.name)

    def tearDown(self):
        self.tmpctx.cleanup()

    def test_blank_white_canvas_is_clean_empty_scaffold(self):
        image = self.tmp / "blank.png"
        Image.new("RGB", (400, 300), "white").save(image)
        out = self.tmp / "blank.json"
        proc = run_cli(["measure", "--image", str(image), "--out", str(out)])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(result["boxes"], [])
        self.assertEqual(result["connectors"], [])
        self.assertEqual(result["text_regions"], [])

    def test_rounded_bordered_panel_fill_excludes_border_and_text(self):
        image = self.tmp / "rounded-bordered.png"
        im = Image.new("RGB", (500, 300), "white")
        draw = ImageDraw.Draw(im)
        font = ImageFont.load_default(size=18)
        draw.rounded_rectangle(xywh_rect(80, 60, 250, 130), radius=14, fill="#D6E4EE", outline="#333333", width=3)
        label = "Border label"
        bb = draw.textbbox((0, 0), label, font=font)
        draw.text((205 - (bb[2] - bb[0]) / 2, 125 - (bb[3] - bb[1]) / 2), label, font=font, fill="#333333")
        im.save(image)
        result = MRS.measure_image(image)
        self.assertEqual(len(result["boxes"]), 1)
        box = result["boxes"][0]
        self.assertLessEqual(MRS.delta_e76(box["fill_rgb"], MRS.hex_to_rgb("#D6E4EE")), 2.0)
        self.assertGreaterEqual(box["border_width_px"], 2.0)
        self.assertLessEqual(box["border_width_px"], 4.0)
        self.assertEqual(box["border_hex"], "#333333")
        self.assertGreater(box["corner_radius_px"], 5.0)

    def test_hollow_outlined_frame_is_detected(self):
        image = self.tmp / "outlined.png"
        im = Image.new("RGB", (500, 300), "white")
        draw = ImageDraw.Draw(im)
        draw.rectangle(xywh_rect(90, 70, 260, 140), outline="#666666", width=3)
        im.save(image)
        result = MRS.measure_image(image)
        self.assertEqual(len(result["boxes"]), 1)
        box = result["boxes"][0]
        self.assertEqual(box["kind"], "outlined_frame")
        self.assertLessEqual(bbox_edge_error(box, {"x": 90, "y": 70, "w": 260, "h": 140}), 3.5)
        self.assertEqual(box["fill_hex"], "#FFFFFF")

    def test_nested_outlined_frame_does_not_replace_parent_container(self):
        image = self.tmp / "nested-frame.png"
        im = Image.new("RGB", (700, 500), "white")
        draw = ImageDraw.Draw(im)
        draw.rounded_rectangle(xywh_rect(50, 50, 600, 400), radius=18, fill="#FDECD4")
        draw.rectangle(xywh_rect(100, 100, 200, 150), fill="#D6E4EE")
        draw.rectangle(xywh_rect(400, 100, 180, 150), fill="white", outline="#666666", width=3)
        im.save(image)
        result = MRS.measure_image(image)
        self.assertEqual(len(result["boxes"]), 3)
        parent = next(box for box in result["boxes"] if box["fill_hex"] == "#FDECD4")
        child = next(box for box in result["boxes"] if box["fill_hex"] == "#D6E4EE")
        frame = next(box for box in result["boxes"] if box["kind"] == "outlined_frame")
        self.assertIsNone(parent["parent_box_id"])
        self.assertEqual(child["parent_box_id"], parent["id"])
        self.assertEqual(frame["parent_box_id"], parent["id"])

    def test_large_nested_frame_is_not_deduplicated_into_parent(self):
        image = self.tmp / "large-nested-frame.png"
        im = Image.new("RGB", (500, 400), "white")
        draw = ImageDraw.Draw(im)
        draw.rectangle(xywh_rect(50, 50, 400, 300), fill="#FDECD4")
        draw.rectangle(xywh_rect(80, 80, 340, 240), fill="white", outline="#666666", width=3)
        im.save(image)
        result = MRS.measure_image(image)
        self.assertEqual(len(result["boxes"]), 2)
        parent = next(box for box in result["boxes"] if box["fill_hex"] == "#FDECD4")
        frame = next(box for box in result["boxes"] if box["kind"] == "outlined_frame")
        self.assertEqual(frame["parent_box_id"], parent["id"])

    def test_dashed_slot_with_unclosed_dash_phase_is_still_classified(self):
        image = self.tmp / "dash-phase.png"
        im = Image.new("RGB", (400, 300), "white")
        draw = ImageDraw.Draw(im)
        draw.rectangle(xywh_rect(100, 80, 180, 130), fill="#F2F2F2")
        for p0, p1 in [
            ((100, 80), (279, 80)),
            ((100, 209), (279, 209)),
            ((100, 80), (100, 209)),
            ((279, 80), (279, 209)),
        ]:
            dashed_line(draw, p0, p1, "#666666", 3, dash=8, gap=5)
        im.save(image)
        result = MRS.measure_image(image)
        self.assertEqual(len(result["boxes"]), 1)
        box = result["boxes"][0]
        self.assertEqual(box["kind"], "dashed_slot")
        self.assertEqual(box["fill_hex"], "#F2F2F2")
        self.assertEqual(box["border_hex"], "#666666")
        self.assertGreaterEqual(box["border_width_px"], 2.0)
        self.assertLessEqual(box["border_width_px"], 4.0)
        self.assertEqual(box["corner_radius_px"], 0.0)

    def test_mostly_covered_parent_fill_still_uses_parent_interior(self):
        image = self.tmp / "covered-parent.png"
        im = Image.new("RGB", (500, 400), "white")
        draw = ImageDraw.Draw(im)
        draw.rectangle(xywh_rect(50, 50, 400, 300), fill="#FDECD4")
        draw.rectangle(xywh_rect(70, 70, 190, 260), fill="#D6E4EE")
        draw.rectangle(xywh_rect(270, 70, 160, 260), fill="#D6E4EE")
        im.save(image)
        result = MRS.measure_image(image)
        parent = next((box for box in result["boxes"] if box["parent_box_id"] is None), None)
        self.assertIsNotNone(parent)
        self.assertLessEqual(MRS.delta_e76(parent["fill_rgb"], MRS.hex_to_rgb("#FDECD4")), 2.0)
        children = [box for box in result["boxes"] if box["parent_box_id"] == parent["id"]]
        self.assertEqual(len(children), 2)

    def test_small_text_is_text_not_a_false_connector(self):
        image = self.tmp / "small-text.png"
        im = Image.new("RGB", (700, 300), "white")
        draw = ImageDraw.Draw(im)
        font = ImageFont.load_default(size=12)
        draw.text((100, 100), "Small text", font=font, fill="#333333")
        im.save(image)
        result = MRS.measure_image(image)
        self.assertEqual(result["connectors"], [])
        self.assertEqual(len(result["text_regions"]), 1)
        # Small rasterised type can be slightly lightened by font anti-aliasing; it must still
        # be measured as dark ink rather than absorbed into a spurious connector.
        self.assertLessEqual(
            MRS.delta_e76(MRS.hex_to_rgb(result["text_regions"][0]["ink_hex"]), MRS.hex_to_rgb("#333333")),
            8.0,
        )

    def test_short_acronym_inside_panel_is_text_not_connector(self):
        image = self.tmp / "acronym-text.png"
        im = Image.new("RGB", (300, 200), "white")
        draw = ImageDraw.Draw(im)
        draw.rectangle(xywh_rect(50, 50, 200, 100), fill="#D6E4EE")
        font = ImageFont.load_default(size=18)
        centered_text(draw, (50, 50, 200, 100), "AI", font)
        im.save(image)
        result = MRS.measure_image(image)
        self.assertEqual(result["connectors"], [])
        self.assertEqual(len(result["text_regions"]), 1)
        self.assertEqual(result["text_regions"][0]["container_box_id"], result["boxes"][0]["id"])

    def test_vertical_and_diagonal_connectors_are_detected(self):
        image = self.tmp / "oriented-connectors.png"
        im = Image.new("RGB", (600, 450), "white")
        draw = ImageDraw.Draw(im)
        draw.rectangle(xywh_rect(50, 50, 100, 70), fill="#D6E4EE")
        draw.rectangle(xywh_rect(50, 250, 100, 70), fill="#D9D2E9")
        draw.line([(100, 130), (100, 240)], fill="#4D4D4D", width=3)
        draw.line([(250, 80), (420, 210)], fill="#4D4D4D", width=3)
        im.save(image)
        result = MRS.measure_image(image)
        orientations = {conn["orientation"] for conn in result["connectors"]}
        self.assertIn("vertical", orientations)
        self.assertIn("diagonal", orientations)
        vertical = next(conn for conn in result["connectors"] if conn["orientation"] == "vertical")
        self.assertIsNotNone(vertical["from_box_id"])
        self.assertIsNotNone(vertical["to_box_id"])

    def test_svg_parser_handles_group_transform_and_rectangular_path(self):
        svg = self.tmp / "parser.svg"
        svg.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="500" height="300" viewBox="0 0 500 300">\n'
            '<g transform="translate(20 30) scale(1.5)">\n'
            '<rect id="moved" x="10" y="10" width="40" height="20" fill="#0072B2"/>\n'
            '</g>\n'
            '<path id="path-rect" d="M 100 100 H 200 V 160 H 100 Z" fill="#D55E00"/>\n'
            '</svg>\n',
            encoding="utf-8",
        )
        parsed = MRS.extract_svg_geometry(svg)
        by_id = {box["id"]: box for box in parsed["boxes"]}
        self.assertIn("moved", by_id)
        self.assertIn("path-rect", by_id)
        self.assertAlmostEqual(by_id["moved"]["x0"], 35.0)
        self.assertAlmostEqual(by_id["moved"]["y0"], 45.0)
        self.assertAlmostEqual(by_id["moved"]["x1"] - by_id["moved"]["x0"], 60.0)
        self.assertAlmostEqual(by_id["path-rect"]["x0"], 100.0)
        self.assertAlmostEqual(by_id["path-rect"]["y1"] - by_id["path-rect"]["y0"], 60.0)

    def test_bordered_panel_with_touching_same_colour_arrow_not_duplicated(self):
        image = self.tmp / "border-arrow.png"
        im = Image.new("RGB", (600, 260), "white")
        draw = ImageDraw.Draw(im)
        draw.rounded_rectangle(xywh_rect(40, 60, 210, 110), radius=10, fill="#D9D2E9", outline="#4D4D4D", width=2)
        draw.rounded_rectangle(xywh_rect(290, 60, 210, 110), radius=10, fill="#D6E4EE", outline="#4D4D4D", width=2)
        # Same-colour arrow starting flush against the right edge of panel 1
        draw.line([(250, 115), (280, 115)], fill="#4D4D4D", width=2)
        draw.polygon([(288, 115), (279, 110), (279, 120)], fill="#4D4D4D")
        im.save(image)
        result = MRS.measure_image(image)
        self.assertEqual(len(result["boxes"]), 2, result["boxes"])
        for box, exp_x in zip(result["boxes"], (40, 290)):
            self.assertLessEqual(bbox_edge_error(box, {"x": exp_x, "y": 60, "w": 210, "h": 110}), 2.0)

    def test_lab_delta_e_importable_functions(self):
        blue = MRS.hex_to_rgb("#0072B2")
        self.assertAlmostEqual(MRS.delta_e76(blue, blue), 0.0)
        lab = MRS.rgb_to_lab(blue)
        self.assertEqual(len(lab), 3)
        self.assertGreater(MRS.delta_e76(MRS.hex_to_rgb("#5190FB"), blue), 12.0)


if __name__ == "__main__":
    unittest.main()
