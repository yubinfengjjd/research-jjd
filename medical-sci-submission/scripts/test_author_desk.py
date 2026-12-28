"""Anonymous fixtures only. No discovery against the real project tree."""
import copy
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

sys.path.insert(0, str(Path(__file__).resolve().parent))


def citation(paragraph):
    for op in ("begin", "separate", "end"):
        node = OxmlElement("w:fldChar")
        node.set(qn("w:fldCharType"), op)
        paragraph.add_run()._r.append(node)
        if op == "begin":
            instruction = OxmlElement("w:instrText")
            instruction.text = (' ADDIN ZOTERO_ITEM CSL_CITATION '
                                '{"citationItems":[{"id":1,"uris":["https://example.test/item"]}]}')
            paragraph.add_run()._r.append(instruction)
        if op == "separate":
            paragraph.add_run("[1]")


class Desk(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source.docx"
        self.out = self.root / "versions"
        self.registry = dict(schema_version=1, grants=[], affiliations=[
            dict(affiliation_id="z", name_en="Synthetic Unit", postal_code="001")],
            authors=[dict(author_id="x", first_name="Fixture", last_name="Xzero",
                          email="x@example.test", default_affiliation_ids=["z"])])
        self.paper = dict(manuscript_title="Synthetic study", short_title="Study",
                          blind_mode="single_blind", contribution_style="both",
                          journal_preset=dict(affiliation_style="numeric", name_style="full",
                                              hide_single_affiliation=False),
                          authors=[dict(author_id="x", corresponding=True, co_first=False)])
        self.doc = Document()
        self.doc.add_paragraph("Synthetic study")
        self.byline = self.doc.add_paragraph("Fixture Xzero")
        self.doc.add_paragraph("Synthetic Unit")
        self.doc.add_paragraph("Abstract")
        citation(self.doc.add_paragraph("Body 42 "))

    def generate(self):
        import author_desk
        return author_desk.generate(self.registry, self.paper, self.source, self.out)

    def test_ai_checklist_only(self):
        self.doc.save(self.source)
        result = self.generate()
        data = json.loads((result / "private/paper_authors_resolved.json").read_text(encoding="utf-8"))
        import submission_guard
        self.assertIn(submission_guard.assess({})["todo"][0], data["todo"])
        self.assertRegex(" ".join(data["todo"]), "journal.*generative AI.*actual use")
        for path in (result / "materials").iterdir():
            text = (" ".join(p.text for p in Document(path).paragraphs)
                    if path.suffix == ".docx" else path.read_text(encoding="utf-8"))
            self.assertNotRegex(text, r"(?i)\bAI\b|artificial intelligence")

    def test_new_order_and_fonts(self):
        from author_model import DEFAULT_PAPER
        self.paper["journal_preset"] = DEFAULT_PAPER["journal_preset"].copy()
        self.registry["affiliations"].append(dict(affiliation_id="y", name_en="Synthetic Lab"))
        self.registry["authors"][0].update(corresponding_address="Fixture Avenue")
        self.paper["authors"][0].update(co_first=True, affiliations_override=["z", "y"])
        self.doc.save(self.source)
        result = self.generate()
        for file in ("Manuscript.docx", "Title_Page.docx"):
            doc = Document(result / "materials" / file)
            lines = doc.paragraphs
            self.assertEqual([p.text for p in lines[1:9]], [
                "Fixture Xzeroa,b,#,*", "# The authors made equal contributions to the work.",
                "* Corresponding author", "", "a Synthetic Unit", "b Synthetic Lab",
                "Corresponding author:", "Fixture Xzero, Fixture Avenue. E-mail: x@example.test"])
            self.assertTrue(lines[7].runs[0].bold)
            for i in (1, 2, 3, 5, 6):
                run = lines[i].runs[1 if i == 1 else 0]
                self.assertTrue(run.font.superscript)
                self.assertEqual(run.font.name, "Arial")
                self.assertEqual(run.font.size.pt, 11)
            self.assertFalse(lines[1].runs[0].font.superscript)
            self.assertEqual(lines[0].runs[0].font.size.pt, 16)
            if file == "Manuscript.docx":
                for style in ("Author Desk Byline", "Author Desk Declaration"):
                    self.assertEqual(doc.styles[style].font.name, "Arial")

    def test_banner_opt_in(self):
        from author_model import PENDING
        self.doc.save(self.source)
        version = self.generate()
        self.source = version / "materials/Manuscript.docx"
        self.assertNotIn(PENDING, [p.text for p in Document(self.source).paragraphs])
        self.paper["show_draft_banner"] = True
        updated = Document(self.generate() / "materials/Manuscript.docx")
        self.assertIn(PENDING, [p.text for p in updated.paragraphs])

    def test_blind_address(self):
        self.registry["authors"][0]["corresponding_address"] = "Fixture Avenue"
        self.paper["blind_mode"] = "double_blind"
        self.doc.sections[0].footer.paragraphs[0].text = "Fixture Avenue"
        self.doc.save(self.source)
        with self.assertRaisesRegex(ValueError, "identity"):
            self.generate()

    def test_blind_address_punctuation(self):
        self.paper["blind_mode"] = "double_blind"
        section = self.doc.sections[0]
        targets = {"header": section.header.paragraphs[0], "footer": section.footer.paragraphs[0],
                   "body": self.doc.add_paragraph()}
        address = "Fixture Lane, Synthetic District"
        for stored, printed in ((address + ".", address), (address, address.replace(",", " ")),
                                ("12 A St", "12 A St"), ("杏林路8号", "杏林路8号")):
            self.registry["authors"][0]["corresponding_address"] = stored
            for location, p in targets.items():
                p.add_run(printed[:8])
                p.add_run(printed[8:])
                self.doc.save(self.source)
                with self.subTest(location=location, printed=printed):
                    with self.assertRaisesRegex(ValueError, "identity"):
                        self.generate()
                    self.assertFalse(list(self.out.glob("*/materials")))
                p.clear()

    def test_clean_blind_short_address(self):
        self.paper["blind_mode"] = "double_blind"
        self.doc.save(self.source)
        for address in ("", " . , ", "42", "Fixture Lane, Synthetic District."):
            self.registry["authors"][0]["corresponding_address"] = address
            with self.subTest(address=address):
                self.assertTrue((self.generate() / "materials/Manuscript.docx").is_file())

    def check_generated_fonts(self, doc, size):
        for p in doc.paragraphs:
            if p.style.name in ("Author Desk Byline", "Author Desk Declaration"):
                for r in p.runs:
                    self.assertEqual(r.font.name, "Times New Roman")
                    if p.text not in ("Author Contributions", "Funding", "Competing Interests"):
                        self.assertEqual(r.font.size.pt, size)

    def test_custom_theme_body(self):
        from docx.opc.constants import RELATIONSHIP_TYPE as RT
        from lxml import etree
        part = self.doc.part.part_related_by(RT.THEME)
        theme = etree.fromstring(part.blob)
        theme.find(".//{*}minorFont/{*}latin").set("typeface", "Times New Roman")
        part._blob = etree.tostring(theme)
        self.doc.save(self.source)
        target = Document(self.generate() / "materials/Manuscript.docx")
        for doc in (Document(self.source), target):
            body = next(p for p in doc.paragraphs if p.text.startswith("Body 42"))
            self.assertEqual(body.style.name, "Normal")
            for font in (body.runs[0].font, body.style.font):
                self.assertIsNone(font.name)
                self.assertIsNone(font.size)
            props = doc.styles.element.find("w:docDefaults/w:rPrDefault/w:rPr", body._p.nsmap)
            self.assertEqual(props.find(qn("w:rFonts")).get(qn("w:asciiTheme")), "minorHAnsi")
            self.assertEqual(props.find(qn("w:sz")).get(qn("w:val")), "22")
            xml = etree.fromstring(doc.part.part_related_by(RT.THEME).blob)
            self.assertEqual(xml.find(".//{*}minorFont/{*}latin").get("typeface"), "Times New Roman")
        self.check_generated_fonts(target, 11)

    def test_inherited_character_style(self):
        from docx.enum.style import WD_STYLE_TYPE
        from docx.shared import Pt
        normal = self.doc.styles["Normal"].font
        normal.name, normal.size = "Georgia", Pt(12)
        parent = self.doc.styles.add_style("Fixture Parent", WD_STYLE_TYPE.CHARACTER)
        child = self.doc.styles.add_style("Fixture Child", WD_STYLE_TYPE.CHARACTER)
        child.base_style = parent
        parent.font.name, child.font.size = "Times New Roman", Pt(10.5)
        for run in self.doc.paragraphs[-1].runs:
            run.style = child
        self.doc.save(self.source)
        target = Document(self.generate() / "materials/Manuscript.docx")
        for doc in (Document(self.source), target):
            body = next(p for p in doc.paragraphs if p.text.startswith("Body 42"))
            for run in body.runs:
                self.assertIsNone(run.font.name)
                self.assertIsNone(run.font.size)
                self.assertEqual(run.style.base_style.font.name, "Times New Roman")
                self.assertEqual(run.style.font.size.pt, 10.5)
            self.assertEqual(body.style.font.name, "Georgia")
            self.assertEqual(body.style.font.size.pt, 12)
        self.check_generated_fonts(target, 10.5)

    def check_body_font(self, location):
        from docx.enum.style import WD_STYLE_TYPE
        from docx.shared import Pt
        family = "Times New Roman"
        body = self.doc.paragraphs[-1]
        defaults = self.doc.styles.element.find("w:docDefaults/w:rPrDefault/w:rPr", body._p.nsmap)
        if location == "defaults":
            fonts = defaults.find(qn("w:rFonts"))
            fonts.attrib.clear()
            for attr in ("ascii", "hAnsi"):
                fonts.set(qn("w:" + attr), family)
            defaults.find(qn("w:sz")).set(qn("w:val"), "21")
        elif location == "none":
            defaults.clear()
        else:
            if location == "normal":
                target = self.doc.styles["Normal"]
            elif location == "style":
                parent = self.doc.styles.add_style("Body Parent", WD_STYLE_TYPE.PARAGRAPH)
                child = self.doc.styles.add_style("Body Child", WD_STYLE_TYPE.PARAGRAPH)
                child.base_style = parent
                body.style = child
                target = parent
            else:
                target = body.runs[0]
            target.font.name, target.font.size = family, Pt(10.5)
        self.doc.save(self.source)

        def effective(doc):
            p = next(p for p in doc.paragraphs if p.text.startswith("Body 42"))
            style = p.style
            fonts = [p.runs[0].font]
            while style is not None:
                fonts.append(style.font)
                style = style.base_style
            base = doc.styles.element.find("w:docDefaults/w:rPrDefault/w:rPr", p._p.nsmap)
            name = next((f.name for f in fonts if f.name), None)
            size = next((f.size.pt for f in fonts if f.size), None)
            if not name:
                name = base.find(qn("w:rFonts")).get(qn("w:ascii"))
            if not size:
                size = int(base.find(qn("w:sz")).get(qn("w:val"))) / 2
            return name, size

        expected = ("Arial", 12) if location == "none" else (family, 10.5)
        if location != "none":
            self.assertEqual(effective(Document(self.source)), expected)
        folder = self.generate() / "materials"
        manuscript = Document(folder / "Manuscript.docx")
        title = Document(folder / "Title_Page.docx")
        self.assertEqual(effective(manuscript), expected)
        for doc in (manuscript, title):
            byline = doc.paragraphs[1].runs[0].font
            self.assertEqual(byline.name, expected[0])
            self.assertEqual(byline.size.pt, 11 if location == "none" else 10.5)
        self.assertEqual((title.styles["Normal"].font.name, title.styles["Normal"].font.size.pt), expected)
        for p in manuscript.paragraphs:
            if p.style.name == "Author Desk Declaration":
                for run in p.runs:
                    self.assertEqual(run.font.name, expected[0])
                    if not run.bold:
                        self.assertEqual(run.font.size.pt, expected[1])

    def test_body_font_normal(self):
        self.check_body_font("normal")

    def test_body_font_doc_defaults(self):
        self.check_body_font("defaults")

    def test_body_font_run(self):
        self.check_body_font("run")

    def test_body_font_parent_style(self):
        self.check_body_font("style")

    def test_body_font_unspecified(self):
        self.check_body_font("none")

    def test_body_font_weighted_by_text_not_runs(self):
        from docx.shared import Pt
        normal = self.doc.styles["Normal"].font
        normal.name, normal.size = "Georgia", Pt(13)
        body = self.doc.paragraphs[-1]
        for _ in range(6):
            body.add_run("x")
        long_run = body.add_run("Synthetic majority text. " * 4)
        long_run.font.name, long_run.font.size = "Times New Roman", Pt(10.5)
        self.doc.save(self.source)
        target = Document(self.generate() / "materials/Manuscript.docx")
        self.assertEqual(target.paragraphs[1].runs[0].font.name, "Times New Roman")
        self.assertEqual(target.styles["Author Desk Declaration"].font.size.pt, 10.5)
        self.assertEqual(target.styles["Normal"].font.name, "Georgia")
        self.assertEqual(target.styles["Normal"].font.size.pt, 13)

    def test_theme_fallback_and_inheritance(self):
        from docx.shared import Pt
        self.doc.paragraphs[0].style = "Title"
        self.doc.paragraphs[3].style = "Heading 1"
        for explicit in (False, True):
            if explicit:
                self.doc.styles["Normal"].font.name = "Times New Roman"
                self.doc.styles["Normal"].font.size = Pt(13)
                self.doc.paragraphs[0].runs[0].font.name = "Georgia"
                self.doc.paragraphs[0].runs[0].font.size = Pt(18)
                self.doc.styles["Heading 1"].font.name = "Verdana"
                self.doc.styles["Heading 1"].font.size = Pt(17)
            self.doc.save(self.source)
            version = self.generate()
            for file in ("Manuscript.docx", "Title_Page.docx"):
                doc = Document(version / "materials" / file)
                normal = doc.styles["Normal"].font
                self.assertEqual(normal.size.pt, 13 if explicit else 12)
                self.assertEqual(normal.name, "Times New Roman" if explicit else "Arial")
                title = doc.paragraphs[0].runs[0]
                self.assertEqual(title.font.size.pt, 18 if explicit else 16)
                self.assertEqual(title.font.name, "Georgia" if explicit else "Arial")
                self.assertTrue(title.bold)
                self.assertEqual(doc.paragraphs[1].runs[0].font.name, normal.name)
                for p in doc.paragraphs:
                    if p.text in ("Abstract", "Author Contributions", "Funding", "Competing Interests"):
                        run = p.runs[0]
                        self.assertEqual(run.font.size.pt, 17 if explicit else 15)
                        self.assertTrue(run.bold)
                        fonts = run._r.rPr.rFonts
                        for attr in ("ascii", "hAnsi"):
                            self.assertEqual(fonts.get(qn("w:" + attr)), "Verdana" if explicit else "Arial")
                            self.assertIsNone(fonts.get(qn("w:" + attr + "Theme")))

    def test_numeric_multiple_contacts_and_missing(self):
        from author_model import resolve
        self.registry["affiliations"].append(dict(affiliation_id="y", name_en="Synthetic Lab"))
        self.registry["authors"].append(dict(author_id="other", first_name="Other", last_name="Fixture",
                                             corresponding_address="Example Square.", email="o@example.test"))
        self.paper["authors"][0]["affiliations_override"] = ["y", "z"]
        self.paper["authors"].append(dict(author_id="other", corresponding=True, co_first=False))
        self.doc.save(self.source)
        version = self.generate()
        doc = Document(version / "materials/Manuscript.docx")
        texts = [p.text for p in doc.paragraphs]
        self.assertEqual(texts[1], "Fixture Xzero1,2,*, Other Fixture*")
        self.assertEqual(texts[2:9], ["* Corresponding author", "", "1 Synthetic Lab", "2 Synthetic Unit",
                                      "Corresponding author:", "Fixture Xzero, Synthetic Lab. E-mail: x@example.test",
                                      "Other Fixture, Example Square. E-mail: o@example.test"])
        self.assertEqual(texts[9], "Abstract")
        self.registry["authors"][1].update(email="", corresponding_address="")
        data = resolve(self.registry, self.paper)
        self.assertIn("other · correspondence address", data["todo"])
        self.assertIn("other · correspondence email", data["todo"])
        self.assertIn("[pending]. E-mail: [pending]", data["contacts"][1])
        self.paper["authors"][0]["corresponding"] = False
        self.paper["authors"][1]["corresponding"] = False
        self.assertFalse(resolve(self.registry, self.paper)["contacts"])
        self.paper["show_draft_banner"] = "false"
        with self.assertRaises(ValueError):
            resolve(self.registry, self.paper)

    def test_format_only_edit_blocked(self):
        self.doc.save(self.source)
        self.source = self.generate() / "materials/Manuscript.docx"
        doc = Document(self.source)
        doc.paragraphs[1].runs[0].bold = True
        doc.save(self.source)
        with self.assertRaisesRegex(ValueError, "Manual review"):
            self.generate()

    def test_legacy_frozen_export(self):
        from author_model import PENDING, resolve
        from author_package import HEADER, DECL, SECTIONS
        from docx.enum.style import WD_STYLE_TYPE
        legacy = self.root / "legacy"
        (legacy / "private").mkdir(parents=True)
        (legacy / "materials").mkdir()
        old = resolve(self.registry, self.paper)
        old["header"] = "\n".join(["Fixture Xzero1,*", "1 Synthetic Unit",
                                   "* Correspondence · Fixture Xzero · x@example.test", PENDING])
        snapshot = legacy / "private/paper_authors_resolved.json"
        snapshot.write_text(json.dumps(old), encoding="utf-8")
        before = snapshot.read_bytes()
        for style in (HEADER, DECL):
            self.doc.styles.add_style(style, WD_STYLE_TYPE.PARAGRAPH)
        self.doc.paragraphs[1].text = "Fixture Xzero1,*"
        self.doc.paragraphs[1].style = HEADER
        self.doc.paragraphs[2].text = "1 Synthetic Unit"
        self.doc.paragraphs[2].style = HEADER
        anchor = self.doc.paragraphs[3]
        for text in old["header"].splitlines()[2:]:
            anchor.insert_paragraph_before(text, HEADER)
        for section in SECTIONS:
            self.doc.add_paragraph(section, DECL)
            self.doc.add_paragraph(PENDING, DECL)
            if section == SECTIONS[0]:
                for key in ("credit_list", "narrative"):
                    self.doc.add_paragraph(old[key], DECL)
        self.source = legacy / "materials/Manuscript.docx"
        self.doc.save(self.source)
        for mode in ("single_blind", "double_blind"):
            self.paper["blind_mode"] = mode
            doc = Document(self.generate() / "materials/Manuscript.docx")
            texts = [p.text for p in doc.paragraphs]
            self.assertNotIn(PENDING, texts)
            self.assertEqual(texts.count("Corresponding author:"), int(mode == "single_blind"))
            self.assertEqual(texts.count("Author Contributions"), 1)
            self.assertEqual(snapshot.read_bytes(), before)
        self.doc.paragraphs[1].text = "Manual correction"
        self.doc.save(self.source)
        with self.assertRaisesRegex(ValueError, "Manual review"):
            self.generate()

    def test_protected_byline_content(self):
        for tag in ("m:oMath", "w:ins", "w:del", "w:commentReference", "w:commentRangeStart"):
            with self.subTest(tag=tag):
                node = OxmlElement(tag)
                self.byline._p.append(node)
                self.doc.save(self.source)
                original = self.source.read_bytes()
                with self.assertRaisesRegex(ValueError, "protected content"):
                    self.generate()
                self.assertEqual(original, self.source.read_bytes())
                self.byline._p.remove(node)

    def test_legacy_table_preserved_and_declarations_portrait(self):
        from docx.enum.section import WD_ORIENT
        from docx.shared import Cm, Pt
        section = self.doc.add_section()
        section.orientation = WD_ORIENT.LANDSCAPE
        section.page_width, section.page_height = Cm(29.7), Cm(21)
        table = self.doc.add_table(rows=1, cols=2, style="Table Grid")
        table.cell(0, 0).paragraphs[0].add_run("Legacy").font.size = Pt(7)
        self.doc.save(self.source)
        original = self.source.read_bytes()
        doc = Document(self.generate() / "materials/Manuscript.docx")
        self.assertEqual(original, self.source.read_bytes())
        self.assertEqual(doc.tables[0]._tbl.xml, table._tbl.xml)
        self.assertEqual(doc.sections[-1].orientation, WD_ORIENT.PORTRAIT)
        self.assertEqual(doc.sections[-2].orientation, WD_ORIENT.LANDSCAPE)

    def test_field_overlap_blocks(self):
        citation(self.byline)
        self.doc.save(self.source)
        original = self.source.read_bytes()
        with self.assertRaisesRegex(ValueError, "field"):
            self.generate()
        self.assertEqual(original, self.source.read_bytes())
        self.assertFalse(list(self.out.glob("*/materials")))

    def test_blind_residual(self):
        self.paper["blind_mode"] = "double_blind"
        self.doc.sections[0].header.paragraphs[0].text = "x@example.test"
        self.doc.save(self.source)
        with self.assertRaisesRegex(ValueError, "identity"):
            self.generate()

    def test_old_byline_inline_abstract(self):
        self.registry["authors"].append(dict(author_id="old", first_name="Fixture", last_name="Old"))
        self.registry["affiliations"].append(dict(affiliation_id="old", name_en="Legacy Test Centre"))
        self.byline.text = "Fixture Old"
        self.doc.paragraphs[2].text = "Legacy Test Centre"
        self.doc.paragraphs[3].text = "Abstract: Body"
        self.doc.save(self.source)
        for mode in ("single_blind", "double_blind"):
            self.paper["blind_mode"] = mode
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, "author block"):
                self.generate()
        self.assertFalse(list(self.out.glob("*/materials")))

    def test_registry_wide_identity_check(self):
        self.paper["blind_mode"] = "double_blind"
        self.registry["affiliations"][0].update(aliases_zh=["合成甲院"], hospital="Synthetic Hospital")
        self.registry["authors"].append(dict(author_id="old", first_name="Fixture", last_name="Old"))
        section = self.doc.sections[0]
        for p, text in [(section.header.paragraphs[0], "合成甲院"),
                        (section.footer.paragraphs[0], "Synthetic Hospital"),
                        (self.doc.add_paragraph(), "Fixture Old")]:
            p.add_run(text[:2])
            p.add_run(text[2:])
            self.doc.save(self.source)
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "identity"):
                self.generate()
            p.clear()
        self.assertFalse(list(self.out.glob("*/materials")))

    def test_manual_changes_to_generated_blocks(self):
        self.doc.save(self.source)
        first = self.generate()
        self.source = first / "materials/Manuscript.docx"
        original = self.source.read_bytes()
        for change in ("funding", "extra", "byline"):
            self.source.write_bytes(original)
            doc = Document(self.source)
            if change == "funding":
                pos = [p.text for p in doc.paragraphs].index("Funding")
                doc.paragraphs[pos + 1].text = "Manually confirmed funding"
            elif change == "extra":
                doc.add_paragraph("Keep this paragraph", "Author Desk Declaration")
            else:
                doc.paragraphs[1].text = "Edited byline"
            doc.save(self.source)
            edited = self.source.read_bytes()
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "Manual review"):
                self.generate()
            self.assertEqual(self.source.read_bytes(), edited)
        self.assertEqual(list(self.out.glob("*/materials")), [first / "materials"])

    def test_detached_marked_copy_needs_review(self):
        self.doc.save(self.source)
        first = self.generate()
        self.source = self.root / "detached.docx"
        self.source.write_bytes((first / "materials/Manuscript.docx").read_bytes())
        with self.assertRaisesRegex(ValueError, "snapshot"):
            self.generate()
        self.assertEqual(list(self.out.glob("*/materials")), [first / "materials"])

    def test_clean_inline_abstract(self):
        self.doc.paragraphs[3].text = "摘要：正文"
        self.doc.save(self.source)
        for mode in ("single_blind", "double_blind"):
            self.paper["blind_mode"] = mode
            draft = Document(self.generate() / "materials/Manuscript.docx")
            self.assertIn("摘要：正文", [p.text for p in draft.paragraphs])
            self.assertIn("Body 42 [1]", [p.text for p in draft.paragraphs])

    def test_alias_is_not_name(self):
        from author_model import parse_paste
        self.registry["affiliations"][0]["aliases_zh"] = ["合成机构"]
        for name in ("", "合成甲"):
            text = "Fixture Xzero\n" + (f"姓名：{name}\n" if name else "")
            result = parse_paste(text + "x@example.test\n0000-0000-0000-0000\n合成机构", self.registry)
            self.assertEqual(result.get("name_zh", ""), name)
            self.assertEqual(result["default_affiliation_ids"], ["z"])

    def test_batch_paste(self):
        from author_model import parse_batch
        self.registry["affiliations"][0]["aliases_zh"] = ["合成甲院"]
        self.registry["affiliations"].append(dict(affiliation_id="b", name_en="Other Unit"))
        for sep in ("\n", "\n\n"):
            for gap in (" ", "\n"):
                text = f"Fixture Alpha{gap}a@example.test\n合成甲院{sep}Fixture Beta{gap}b@example.test\nOther Unit"
                people = parse_batch(text, self.registry)
                self.assertEqual([(x["last_name"], x["email"], x["default_affiliation_ids"])
                                  for x in people], [("Alpha", "a@example.test", ["z"]),
                                                     ("Beta", "b@example.test", ["b"])])
        for text in ("Fixture Alpha\na@example.test\n合成乙",
                     "Fixture Alpha\na@example.test\nb@example.test",
                     "Unknown Hospital\nx@example.test", "合成甲院\nx@example.test",
                     "Fixture Alpha\nFixture Beta\na@example.test", "未登记医院\na@example.test"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_batch(text, self.registry)

    def test_history_pending(self):
        self.doc.save(self.source)
        first = self.generate() / "private/paper_authors_resolved.json"
        original = first.read_bytes()
        self.registry["authors"][0]["email"] = "second@example.test"
        second = self.generate() / "private/paper_authors_resolved.json"
        self.assertNotEqual(first, second)
        self.assertEqual(first.read_bytes(), original)
        self.assertIn(b"x@example.test", original)
        self.assertIn(b"second@example.test", second.read_bytes())
        self.assertIs(json.loads(original)["draft_pending_author_confirmation"], True)

    def test_single_double_and_update(self):
        import submission_guard as guard
        from zipfile import ZipFile
        self.doc.core_properties.author = "Fixture Xzero"
        self.doc.core_properties.last_modified_by = "Fixture Xzero"
        self.doc.add_paragraph("Funding: [pending]")
        self.doc.save(self.source)
        baseline = guard.snapshot(self.source)
        single = self.generate()
        for file in ("Cover_Letter_Snippet.md", "Title_Page.docx", "Manuscript.docx"):
            self.assertTrue((single / "materials" / file).is_file())
        for file in ("Portal_QuickCopy.md", "Portal_QuickCopy.csv", "WeChat.txt", "compare.json"):
            self.assertTrue((single / "private" / file).is_file())
        self.source = single / "materials/Manuscript.docx"
        self.assertTrue(guard.compare(baseline, single / "private/source.docx", self.source)["ok"])
        self.assertIn("superscript", Document(self.source).element.xml)
        second = self.generate() / "materials/Manuscript.docx"
        paragraphs = [x.text for x in Document(second).paragraphs]
        self.assertEqual(1, paragraphs.count("Author Contributions"))
        self.assertEqual(1, paragraphs.count("Funding"))
        self.assertIn("Body 42 [1]", paragraphs)
        self.paper["blind_mode"] = "double_blind"
        blind = self.generate() / "materials/Manuscript.docx"
        with ZipFile(blind) as z:
            for name in z.namelist():
                if name.endswith(".xml"):
                    for token in (b"Xzero", b"Synthetic Unit", b"x@example.test"):
                        self.assertNotIn(token, z.read(name))
        self.assertEqual(guard.snapshot(blind)["parts"], baseline["parts"])

    def test_unrecognized_front_matter(self):
        self.byline.text = "Unlisted contributor"
        self.doc.save(self.source)
        with self.assertRaisesRegex(ValueError, "author block"):
            self.generate()

    def test_manual_declaration_preserved(self):
        self.doc.add_paragraph("Funding: original statement")
        self.doc.save(self.source)
        with self.assertRaisesRegex(ValueError, "declaration"):
            self.generate()

    def test_cross_paragraph_field(self):
        begin = self.byline.insert_paragraph_before()
        citation(begin)
        begin.runs[-2].text = ""
        end = begin._p[-1]
        self.doc.paragraphs[3]._p.append(end)
        self.doc.save(self.source)
        with self.assertRaisesRegex(ValueError, "field"):
            self.generate()

    def test_changed_source(self):
        from unittest.mock import patch
        import submission_guard
        self.doc.save(self.source)
        compare = submission_guard.compare

        def changed(snapshot, source, candidate):
            self.doc.add_paragraph("Concurrent synthetic edit")
            self.doc.save(source)
            return compare(snapshot, source, candidate)

        with patch.object(submission_guard, "compare", changed):
            with self.assertRaisesRegex(ValueError, "Source"):
                self.generate()
        self.assertFalse(list(self.out.glob("*/materials")))

    def test_order_roles_and_overrides(self):
        from author_model import resolve, ROLES, marker
        self.assertEqual(len(set(ROLES)), 14)
        self.assertEqual(marker(27, "alpha"), "aa")
        self.registry["affiliations"].append(dict(affiliation_id="y", name_en="Synthetic Other"))
        for key in ("Xone", "Xtwo", "Xthree"):
            self.registry["authors"].append(dict(author_id=key, first_name="Fixture",
                                                last_name=key, default_affiliation_ids=["y", "z"]))
            self.paper["authors"].append(dict(author_id=key, co_first=False, corresponding=False))
        self.paper["journal_preset"].update(name_style="initials", affiliation_style="alpha")
        data = resolve(self.registry, self.paper)
        self.assertEqual([a["marks"] for a in data["authors"]], ["a,*", "b,a", "b,a", "b,a"])
        self.assertEqual(data["authors"][0]["display"], "Fixture Xzero")
        for row, role in zip(data["authors"], ["Methodology", "Validation", "Visualization", "Resources"]):
            self.assertIn(role, row["roles"])
            self.assertEqual(set(row["icmje"].values()), {"pending"})
            self.assertEqual(len(row["icmje"]), 4)
        self.paper["authors"].reverse()
        self.paper["authors"][1].update(co_first=True, corresponding=True)
        self.paper["authors"][2].update(affiliations_override=["z"], contribution_roles_override=["Software"])
        data = resolve(self.registry, self.paper)
        self.assertEqual(data["authors"][0]["marks"], "a,b")
        self.assertIn("Supervision", data["authors"][1]["roles"])
        self.assertIn("Formal analysis", data["authors"][1]["roles"])
        self.assertEqual(data["authors"][2]["marks"], "b")
        self.assertEqual(data["authors"][2]["roles"], ["Software"])
        with self.assertRaises(ValueError):
            self.paper["authors"][2]["contribution_roles_override"] = ["Approved"]
            resolve(self.registry, self.paper)

    def test_unbound_and_shared(self):
        from author_model import resolve
        self.paper["journal_preset"]["hide_single_affiliation"] = True
        person = self.registry["authors"][0]
        person["initials_override"] = "XZ"
        data = resolve(self.registry, self.paper)
        self.assertEqual(data["authors"][0]["marks"], "*")
        self.assertIn("XZ", data["credit_list"])
        person["default_affiliation_ids"] = []
        self.assertIn("x · affiliation", resolve(self.registry, self.paper)["todo"])
        self.registry["affiliations"][0]["postal_code"] = 1
        with self.assertRaises(ValueError):
            resolve(self.registry, self.paper)

    def test_discovery_isolated(self):
        from argparse import Namespace
        from unittest.mock import patch
        from author_desk import SHARED, discover
        shared = self.root / SHARED
        shared.parent.mkdir(parents=True)
        shared.write_text("{}")
        project = self.root / "project"
        project.mkdir()
        args = Namespace(paper=None, source=None, registry=None, out=None)
        with patch.dict("os.environ", {"MEDPAPER_AUTHOR_REGISTRY": ""}):
            registry, paper, out = discover(args, project)
            self.assertEqual(registry, shared)
            self.assertEqual(paper, project / "paper_authors.json")
            self.assertEqual(out.parent, project)
        env_file = self.root / "env.json"
        with patch.dict("os.environ", {"MEDPAPER_AUTHOR_REGISTRY": str(env_file)}):
            self.assertEqual(discover(args, project)[0], env_file)
            args.registry = self.root / "explicit.json"
            self.assertEqual(discover(args, project)[0], args.registry)
            args.paper = self.root / "medical-sci-submission/paper.json"
            with self.assertRaises(ValueError):
                discover(args, project)

    def test_http_round_trip(self):
        from argparse import Namespace
        from http.client import HTTPConnection
        import threading
        from author_desk import server
        args = Namespace(registry=self.root / "registry.json", paper=self.root / "paper.json",
                         source=self.source, out=self.out)
        self.doc.save(self.source)
        with server(args) as http:
            thread = threading.Thread(target=http.serve_forever, daemon=True)
            thread.start()
            try:
                self.assertEqual(http.server_address[0], "127.0.0.1")
                conn = HTTPConnection(*http.server_address, timeout=10)
                origin = f"http://127.0.0.1:{http.server_port}"

                def post(action, expected=200, site=origin, **body):
                    conn.request("POST", "/" + action, json.dumps(body),
                                 {"Origin": site, "Content-Type": "application/json"})
                    response = conn.getresponse()
                    result = json.loads(response.read())
                    self.assertEqual(response.status, expected, result)
                    return result

                post("state", 403, "https://example.test")
                state = post("state")
                self.registry["extension"] = {"keep": True}
                self.registry["affiliations"][0]["aliases_zh"] = ["合成机构"]
                self.registry["affiliations"].append(dict(affiliation_id="b", name_en="Other Unit"))
                saved = post("registry", registry=self.registry, revisions=state["revisions"])
                self.assertEqual(saved["registry"], self.registry)
                post("registry", 400, registry=self.registry, revisions=state["revisions"])
                original = args.registry.read_bytes()
                en, zh = "英文名：Fixture Alpha", "中文名：合成乙"
                for first, second in ((en, zh), (zh, en)):
                    unit = "\n单位：合成机构"
                    two = second + "\n邮箱：b@example.test\n单位：Other Unit"
                    for has_email in (False, True):
                        with self.subTest(first=first, has_email=has_email):
                            head = first + ("\n邮箱：a@example.test" if has_email else "") + unit
                            people = post("parse-batch", 200 if has_email else 400,
                                          revisions=saved["revisions"], text=head + "\n" + two)
                            self.assertEqual(args.registry.read_bytes(), original)
                            if has_email:
                                self.assertEqual([p["email"] for p in people], ["a@example.test", "b@example.test"])
                                self.assertEqual([p["default_affiliation_ids"] for p in people], [["z"], ["b"]])
                                english, chinese = people if first == en else reversed(people)
                                self.assertEqual(english["last_name"], "Alpha")
                                self.assertNotIn("name_zh", english)
                                self.assertEqual(chinese["name_zh"], "合成乙")
                                self.assertNotIn("first_name", chinese)
                    grouped = post("parse-batch", revisions=saved["revisions"], text=first + unit + "\n\n" + two)
                    self.assertEqual([p["default_affiliation_ids"] for p in grouped], [["z"], ["b"]])
                    single = post("parse", revisions=saved["revisions"], text=first + "\n" + second + unit)
                    self.assertEqual((single["last_name"], single["name_zh"]), ("Alpha", "合成乙"))
                draft = post("parse", revisions=saved["revisions"],
                             text="Fixture Xzero\nx@example.test\n0000-0000-0000-0000\n合成机构")
                self.assertEqual(draft["default_affiliation_ids"], ["z"])
                self.assertEqual(draft["email"], "x@example.test")
                self.assertEqual(draft["orcid"], "0000-0000-0000-0000")
                self.assertEqual(draft["last_name"], "Xzero")
                self.assertFalse(draft.get("name_zh"))
                text = "合成乙\nb@example.test\n合成机构\n合成丙\nc@example.test"
                post("parse", 400, revisions=saved["revisions"], text=text)
                batch = post("parse-batch", revisions=saved["revisions"], text=text)
                self.assertEqual([p["default_affiliation_ids"] for p in batch], [["z"], []])
                self.assertEqual(json.loads(args.registry.read_bytes()), self.registry)
                for i, person in enumerate(batch):
                    person["author_id"] = f"fixture-{i}"
                self.registry["authors"].extend(batch)
                post("registry", 400, registry=dict(self.registry, authors=batch + batch),
                     revisions=saved["revisions"])
                self.assertEqual(len(json.loads(args.registry.read_bytes())["authors"]), 1)
                saved = post("registry", registry=self.registry, revisions=saved["revisions"])
                self.paper["journal_preset"]["extra"] = 3
                current = post("paper", revisions=saved["revisions"], paper=self.paper)
                self.assertEqual(post("state")["paper"], self.paper)
                for action in ("preview", "generate"):
                    response = post(action, revisions=current["revisions"], paper=self.paper)
                    self.assertIn("header" if action == "preview" else "version", response)
                self.assertEqual(json.loads(args.registry.read_bytes()), self.registry)
                conn.close()
            finally:
                http.shutdown()
                thread.join()

    def test_double_blind_unknown_contact(self):
        self.paper["blind_mode"] = "double_blind"
        self.doc.sections[0].footer.paragraphs[0].text = "third@example.test"
        self.doc.save(self.source)
        with self.assertRaisesRegex(ValueError, "identity"):
            self.generate()

    def test_reject_invalid_seats(self):
        from author_model import resolve
        seat = self.paper["authors"][0]
        for extra in ({"co_first": 1}, {"author_id": ""}, {"affiliations_override": ["missing"]},
                      {"contribution_roles_override": "Software"}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                resolve(self.registry, dict(self.paper, authors=[{**seat, **extra}]))
        with self.assertRaises(ValueError):
            resolve(self.registry, dict(self.paper, authors=[seat, seat]))


class SubmissionExamples(unittest.TestCase):
    FIELDS = ("journal_requirement_source", "actual_use_confirmed", "declaration_location")

    def examples(self):
        root = Path(__file__).resolve().parents[1]
        docs = (root / "references/helpers.md").read_text(encoding="utf-8")
        self.assertNotIn("`check`", docs.split("输出 UTF-8", 1)[0])
        self.assertIn("editorial-qa-protocol", docs)
        self.assertIn("E3", docs)
        blocks = re.findall(r"```json\n(.*?)\n```", docs, re.S)
        examples = [json.loads(block) for block in blocks if '"generative_ai"' in block]
        self.assertEqual(2, len(examples))
        return examples

    def test_examples_parse_true_and_false_ai_use(self):
        record, no_use = self.examples()
        self.assertIs(record["generative_ai"]["actual_use_confirmed"], True)
        self.assertIs(no_use["generative_ai"]["actual_use_confirmed"], False)
        self.assertTrue(record["generative_ai"]["journal_requirement_source"].strip())
        self.assertTrue(no_use["generative_ai"]["journal_requirement_source"].strip())

    def test_complete_false_no_use_example_passes_three_ai_fields(self):
        import submission_guard
        _, no_use = self.examples()
        gaps = submission_guard.assess(no_use)["gaps"]
        for field in self.FIELDS:
            self.assertNotIn("generative_ai_unresolved:" + field, gaps)

    def test_missing_ai_fields_are_gaps_for_true_and_false_examples(self):
        import submission_guard
        for label, example in zip(("true", "false"), self.examples()):
            for field in self.FIELDS:
                with self.subTest(label=label, field=field):
                    incomplete = copy.deepcopy(example)
                    incomplete["generative_ai"].pop(field, None)
                    self.assertIn("generative_ai_unresolved:" + field,
                                  submission_guard.assess(incomplete)["gaps"])

    def test_true_example_with_source_but_no_declaration_is_gap(self):
        import submission_guard
        record, _ = self.examples()
        undeclared = copy.deepcopy(record)
        undeclared["generative_ai"].pop("declaration_location", None)
        gaps = submission_guard.assess(undeclared)["gaps"]
        self.assertIn("generative_ai_unresolved:declaration_location", gaps)
        self.assertNotIn("generative_ai_unresolved:journal_requirement_source", gaps)
        self.assertNotIn("generative_ai_unresolved:actual_use_confirmed", gaps)
