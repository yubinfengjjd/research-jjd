"""Synthetic Word layout fixtures."""
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image
from docx.enum.text import WD_ALIGN_PARAGRAPH as Align
from docx.oxml.ns import qn

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_manuscript as build
import check_finalize as check


def block(count, length=6):
    header = ["Group description", "95% CI"] + ["N"] * (count-2)
    row = ["Synthetic comparison group", "0.82 (0.73–0.91)"] + ["42"] * (count-2)
    return "\n".join("|" + "|".join(line) + "|" for line in
                     [header, ["---"] * count] + [row] * length)


class Layout(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "table.md"
        self.model = dict(tables={"S1": self.path}, supp_figures={}, supp_captions={},
                          table_captions={"S1": "Supplementary Table S1. Example. Notes."})

    def test_sizes(self):
        self.model["table_captions"]["S1"] += " Formula $x_1$."
        for n, size in [(5, 9), (6, 8.5), (7, 8.5), (8, 8), (9, 8), (10, 7.5), (11, 7.5)]:
            self.path.write_text(block(n), encoding="utf-8")
            doc = build.new_document()
            self.assertEqual(build.add_table(doc, "S1", self.model)["font_size_pt"], size)
            self.assertEqual(doc.paragraphs[-1].runs[0].font.size, build.Pt(size))
            self.assertEqual(doc.paragraphs[-1]._p.xpath(".//m:r/w:rPr/w:sz/@w:val"), [str(int(2 * size))] * 2)

    def test_column_alignment(self):
        equation = r"$1.2 \times 10^{-3}$"
        numbers = ("1.2 × 10⁻³", "1.2 × 10^-3", equation, "1.2e-3", "<0.001", "≥0.05",
                   "−0.35", "12.5%", "120 (45.2%)", "0.82 (0.73–0.91)", "0.82 [0.73, 0.91]",
                   "4.32 ± 1.02", "1,234", "0.023*")
        for value in numbers:
            with self.subTest(value=value):
                self.path.write_text(
                    f"|Group|Value|\n|---|---|\n|Stage 2|{value}|\n|T1–T2|NA|\n|Model 1|–|\n|Control||",
                    encoding="utf-8")
                doc = build.new_document()
                build.add_heading(doc, build.SUPPLEMENT_TITLE, 16)
                build.add_blank(doc)
                build.add_table(doc, "S1", self.model)
                build.add_blank(doc)
                self.verify(doc)
                table = doc.tables[0]
                for row in table.rows[1:]:
                    self.assertEqual([c.paragraphs[0].alignment for c in row.cells], [Align.LEFT, Align.RIGHT])
                p = table.cell(1, 1).paragraphs[0]
                if value == equation:
                    self.assertEqual(p._p.xpath(".//m:oMath/m:sSup/m:sup//m:t/text()"), ["-", "3"])
                    jc = p._p.xpath("m:oMathPara/m:oMathParaPr/m:jc")
                    self.assertEqual([x.get(qn("m:val")) for x in jc], ["right"])
                    jc[0].set(qn("m:val"), "center")
                    path = self.root / "centered.docx"
                    doc.save(path)
                    errors = check.check_document(path, self.model, "supp")["errors"]
                    self.assertIn("incorrect alignment", " ".join(errors))
                    jc[0].set(qn("m:val"), "right")
                else:
                    self.assertEqual(p.text, value)
                p.alignment = Align.LEFT
                path = self.root / "wrong.docx"
                doc.save(path)
                errors = check.check_document(path, self.model, "supp")["errors"]
                self.assertIn("incorrect alignment", " ".join(errors))

    def test_sections(self):
        self.path.write_text("\n\n".join(map(block, [5, 11, 12, 9])), encoding="utf-8")
        doc = build.new_document()
        build.add_heading(doc, "Supplementary Material", 16)
        build.add_blank(doc)
        build.add_table(doc, "S1", self.model)
        build.add_blank(doc)
        self.assertEqual([round(sec.page_width.cm, 1) for sec in doc.sections], [21, 29.7, 29.7, 21])
        self.verify(doc)

    def verify(self, doc, **options):
        path = self.root / "sample.docx"
        doc.save(path)
        self.assertEqual(check.check_document(path, self.model, "supp", **options)["errors"], [])

    def sample(self, count, length=6, shading=True):
        self.path.write_text(block(count, length).replace("42", "$x_1$", 1), encoding="utf-8")
        doc = build.new_document()
        build.add_heading(doc, "Supplementary Material", 16)
        build.add_blank(doc)
        build.add_table(doc, "S1", self.model, shading=shading)
        build.add_blank(doc)
        return doc

    def test_rules(self):
        for shading, length in [(True, 6), (True, 5), (False, 6)]:
            with self.subTest(shading=shading, length=length):
                doc = self.sample(10, length, shading)
                self.verify(doc, shading=shading)
                self.assertEqual([p.text for p in doc.paragraphs if p.text][:2],
                                 ["Supplementary Material", "Supplementary Table S1. Example."])
                self.assertTrue(doc.paragraphs[2].paragraph_format.keep_with_next)
                table = doc.tables[0]
                self.assertFalse(table.autofit)
                self.assertAlmostEqual(sum(c.width.cm for c in table.columns), 16.6, places=2)
                self.assertGreater(table.columns[0].width, table.columns[-1].width)
                self.assertTrue(table._tbl.xpath(".//m:sSub"))
                self.assertEqual(table._tbl.xpath(".//m:r/w:rPr/w:sz/@w:val"), ["15", "15"])
                props = table._tbl.tblPr
                self.assertEqual(props.xpath("w:tblCellMar/*/@w:w"), ["80"] * 4)
                for edge in ("left", "right", "insideV"):
                    self.assertEqual(props.xpath(f"w:tblBorders/w:{edge}/@w:val"), ["none"])
                for edge in ("top", "bottom"):
                    line = props.xpath(f"w:tblBorders/w:{edge}")[0]
                    self.assertEqual((line.get(qn("w:sz")), line.get(qn("w:color"))), ("12", "1F2937"))
                light = props.xpath("w:tblBorders/w:insideH")[0]
                if shading:
                    self.assertEqual((light.get(qn("w:sz")), light.get(qn("w:color"))), ("2", "E5E7EB"))
                else:
                    self.assertEqual(light.get(qn("w:val")), "none")
                self.assertEqual(table._tbl.xpath(".//w:tcBorders/w:bottom/@w:sz"), ["6"] * 10)
                self.assertEqual(table._tbl.xpath(".//w:tcBorders/w:bottom/@w:color"), ["1F2937"] * 10)
                self.assertTrue(table.rows[0]._tr.xpath("w:trPr/w:tblHeader"))
                for i, row in enumerate(table.rows):
                    if i:
                        self.assertTrue(row._tr.xpath("w:trPr/w:cantSplit"))
                    fills = row._tr.xpath(".//w:shd/@w:fill")
                    color = "F1F5F9" if not i else "F8FAFC" if length >= 6 and i % 2 == 0 else None
                    self.assertEqual(fills, [color] * 10 if shading and color else [])
                    cells = row.cells
                    self.assertEqual(cells[0].paragraphs[0].alignment, Align.LEFT if i else Align.CENTER)
                    self.assertEqual(cells[1].paragraphs[0].alignment, Align.RIGHT if i else Align.CENTER)
                    for col, cell in zip(table.columns, cells):
                        self.assertEqual(cell.width, col.width)
                        self.assertEqual(cell._tc.xpath("w:tcPr/w:vAlign/@w:val"), ["center"])

    def test_tampered_doc(self):
        doc = self.sample(11)
        self.verify(doc)
        self.assertEqual(len(doc.sections), 1)
        doc.sections[0].left_margin = build.Cm(3)
        doc.paragraphs[2].paragraph_format.keep_with_next = False
        table = doc.tables[0]
        table.autofit = True
        table.rows[1]._tr.xpath(".//w:cantSplit")[0].set(qn("w:val"), "0")
        table.rows[1].cells[0].paragraphs[0].runs[0].font.size = build.Pt(7)
        doc.paragraphs[-2].runs[0].font.size = build.Pt(11)
        table._tbl.xpath(".//w:insideV")[0].set(qn("w:val"), "single")
        path = self.root / "tampered.docx"
        doc.save(path)
        errors = " ".join(check.check_document(path, self.model, "supp", shading=False)["errors"])
        for expected in ("margins", "caption", "fixed", "pagination", "font", "borders", "shading", "note font"):
            self.assertIn(expected, errors)

    def test_wide_figure_after_table(self):
        doc = self.sample(11)
        image = self.root / "wide.png"
        Image.new("RGB", (600, 120), "white").save(image)
        build.add_figure(doc, "1", image, "Figure 1. Synthetic.", self.root)
        self.assertEqual([round(sec.page_width.cm, 1) for sec in doc.sections], [29.7, 21])
        self.assertAlmostEqual(doc.inline_shapes[0].width.cm, 16.6, places=2)
        self.assertAlmostEqual(doc.inline_shapes[0].height.cm, 3.32, places=2)
