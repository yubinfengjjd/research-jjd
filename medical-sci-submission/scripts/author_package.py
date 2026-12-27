"""Build a new private workspace, publish materials only after mechanical checks."""
from collections import Counter
import csv
from datetime import datetime
import json
from pathlib import Path
import re
from uuid import uuid4
from zipfile import ZipFile

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.style import WD_STYLE_TYPE
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml.ns import qn
from docx.shared import Pt
from lxml import etree

from author_model import PENDING, require, resolve
import submission_guard as guard

HEADER = "Author Desk Byline"
DECL = "Author Desk Declaration"
SECTIONS = ("Author Contributions", "Funding", "Competing Interests")
REVIEW = ("Manual review required for identity, images, source statements, title, "
          "authorship, funding, competing interests, Word layout and Zotero Refresh.")


def private_path(path):
    path = Path(path).resolve()
    for parent in (path, *path.parents):
        require(parent.name != "medical-sci-submission" and
                not (parent / "medical-sci-submission/SKILL.md").is_file(),
                "Choose private storage outside the skill and public repository")
    return path


def dump(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def portal(data):
    yield ["Status", "Order", "First", "Middle", "Last", "Degrees", "Email", "ORCID",
           "Affiliations", "Co-first", "Corresponding", "Proposed roles"]
    units = {x["unit"]["affiliation_id"]: x["unit"]["name_en"] for x in data["affiliations"]}
    for n, row in enumerate(data["authors"], 1):
        person, seat = row["person"], row["seat"]
        yield [PENDING, str(n), person.get("first_name", ""), person.get("middle_name", ""),
               person.get("last_name", ""), ", ".join(person.get("degrees", [])),
               person.get("email", ""), person.get("orcid", ""),
               " | ".join(units[x] for x in row["ids"]), str(seat["co_first"]),
               str(seat["corresponding"]), ", ".join(row["roles"])]


def preview(data):
    head = ", ".join(x["display"] + x["marks"] for x in data["authors"])
    units = [f"{x['mark']} {x['unit']['name_en']}".strip() for x in data["affiliations"]]
    lines = [dict(mark=note[0], text=note[2:]) for note in data["notes"]]
    lines.append(dict(mark="", text=""))
    lines.extend(dict(mark=x["mark"], text=x["unit"]["name_en"]) for x in data["affiliations"])
    if data["contacts"]:
        lines.append(dict(mark="", text="Corresponding author:", bold=True))
        lines.extend(dict(mark="", text=contact) for contact in data["contacts"])
    data["byline_lines"] = lines
    data["header_lines"] = [head] + [(x["mark"] + " " if x["mark"] else "") + x["text"]
                                     for x in lines]
    data["header"] = "\n".join(data["header_lines"])
    paper = data["paper"]
    data["portal"] = "\n".join("\t".join(row) for row in portal(data))
    data["wechat"] = "\n".join([
        "草稿待逐人确认，请核对题名、署名顺序、共一、通讯、单位和贡献，联系方式请私下核实。",
        paper["manuscript_title"], head, *units, data["credit_list"],
        "请每人分别回复是否满足实质贡献、撰写或重要修订、最终批准、承担问责四项，并核实基金和利益冲突。"])
    return data


def theme_fonts(doc):
    """Resolve Latin theme references, leaving stock Office faces as defaults."""
    try:
        theme = etree.fromstring(doc.part.part_related_by(RT.THEME).blob)
    except KeyError:
        return {}
    result = {}
    for slot in ("major", "minor"):
        latin = theme.find(f".//{{*}}fontScheme/{{*}}{slot}Font/{{*}}latin")
        face = latin.get("typeface", "").strip() if latin is not None else ""
        if face and face.casefold() not in {"calibri", "calibri light", "cambria", "aptos", "aptos display"}:
            result[slot + "Ascii"] = result[slot + "HAnsi"] = face
    return result


def font_values(props, themes):
    """Read Latin family and half-point size independently."""
    if props is None:
        return None, None
    fonts = props.find(qn("w:rFonts"))
    name = None
    if fonts is not None:
        ref = fonts.get(qn("w:asciiTheme")) or fonts.get(qn("w:hAnsiTheme"))
        name = themes.get(ref) or fonts.get(qn("w:ascii")) or fonts.get(qn("w:hAnsi"))
    size = props.find(qn("w:sz"))
    return name, Pt(int(size.get(qn("w:val"))) / 2) if size is not None else None


def body_typography(doc, paragraphs, headings):
    defaults = doc.styles.element.find("w:docDefaults/w:rPrDefault/w:rPr", doc.element.nsmap)
    themes = theme_fonts(doc)
    default_name, default_size = font_values(defaults, themes)
    normal = doc.styles["Normal"]
    name, size = font_values(normal.element.rPr, themes)
    base = name or default_name, size or default_size
    # The stock Word theme contributes 11 pt even for an otherwise blank document.
    fonts = defaults.find(qn("w:rFonts")) if defaults is not None else None
    stock_size = default_size == Pt(11) and fonts is not None and fonts.get(qn("w:asciiTheme"))
    theme_only = not base[0] and not size and (not default_size or bool(stock_size))
    names, sizes = Counter(), Counter()
    excluded = {p._p for p in headings}

    def inherited(style):
        family = points = None
        while style and style.style_id != normal.style_id:
            local_name, local_size = font_values(style.element.rPr, themes)
            family, points = family or local_name, points or local_size
            style = style.base_style
        return family, points

    for p in paragraphs:
        style = p.style
        if p._p in excluded or style.name in (HEADER, DECL, "Title") or style.name.startswith("Heading "):
            continue
        family, points = inherited(style)
        for run in p.runs:
            weight = len(re.sub(r"\s+", "", run.text))
            if not weight:
                continue
            direct_name, direct_size = font_values(run._r.rPr, themes)
            if run._r.style:
                char_name, char_size = inherited(run.style)
                direct_name = direct_name or char_name
                direct_size = direct_size or char_size
            names[direct_name or family or base[0]] += weight
            sizes[direct_size or points or base[1]] += weight
            if direct_name or direct_size or family or points:
                theme_only = False
    if theme_only:
        return ("Arial", Pt(12)), True
    # No font specified is not another font family competing in the vote.
    names.pop(None, None)
    sizes.pop(None, None)
    family = names.most_common(1)[0][0] if names else base[0]
    points = sizes.most_common(1)[0][0] if sizes else base[1]
    return (family or "Arial", points or Pt(12)), False


def typography(doc, title, headings, paragraphs=None):
    """Prefer explicit local formatting. A template theme alone is not a font choice."""
    if paragraphs is None:
        paragraphs = [p for p in doc.paragraphs if p._p != title._p]
    body, fill_normal = body_typography(doc, paragraphs, headings)

    def heading(p, default):
        if p is None:
            return body[0], Pt(default)
        run = next((r for r in p.runs if r.text.strip()), None)
        local = run.font if run else None
        style = p.style.font if p.style.name != "Normal" else None
        name = (local and local.name) or (style and style.name) or body[0]
        size = style and style.size
        # Unmodified Word template styles supply theme-only 26/14 pt defaults.
        if style and not style.name and size and (p.style.name, size.pt) in {
                ("Title", 26), ("Heading 1", 14)}:
            size = None
        return name, (local and local.size) or size or Pt(default)

    sections = [heading(p, 15) for p in headings]
    return dict(body=body, fill_normal=fill_normal, title=heading(title, 16), sections=sections,
                heading=sections[0] if sections else heading(None, 15),
                byline=(body[0], min(Pt(11), max(Pt(10.5), body[1]))))


def set_font(font, spec, bold=None):
    font.name, font.size = spec
    # Word prioritizes the theme over w:ascii and w:hAnsi on the same element.
    fonts = font._element.rPr.rFonts
    for key in ("asciiTheme", "hAnsiTheme"):
        fonts.attrib.pop(qn("w:" + key), None)
    if bold is not None:
        font.bold = bold


def format_source(doc, title, headings, paragraphs=None):
    spec = typography(doc, title, headings, paragraphs)
    if spec["fill_normal"]:
        set_font(doc.styles["Normal"].font, spec["body"])
    set_font(doc.styles[HEADER].font, spec["byline"], False)
    set_font(doc.styles[DECL].font, spec["body"], False)
    for p, (name, size) in [(title, spec["title"]), *zip(headings, spec["sections"])]:
        for run in p.runs:
            if run.text.strip():
                # Preserve explicit per-run fonts and sizes in the source.
                set_font(run.font, (run.font.name or name, run.font.size or size), True)
    return spec


def write_byline(doc, data, spec, anchor=None):
    def paragraph():
        if anchor is None:
            return doc.add_paragraph()
        return anchor.insert_paragraph_before(style=HEADER)

    def segment(p, text, superscript=False, bold=False):
        run = p.add_run(text)
        set_font(run.font, spec["byline"], bold)
        run.font.superscript = superscript

    line = paragraph()
    for i, row in enumerate(data["authors"]):
        segment(line, (", " if i else "") + row["display"])
        if row["marks"]:
            segment(line, row["marks"], superscript=True)
    for item in data["byline_lines"]:
        line = paragraph()
        if item["mark"]:
            segment(line, item["mark"], superscript=True)
        if item["text"]:
            segment(line, (" " if item["mark"] else "") + item["text"], bold=item.get("bold", False))


def protected_paragraphs(doc):
    """Include paragraphs enclosed by a complex field spanning several blocks."""
    depth, protected = 0, set()
    for _, node in etree.iterwalk(doc.element.body, events=("start",)):
        if node.tag == qn("w:p") and depth:
            protected.add(node)
        if node.tag == qn("w:fldChar"):
            op = node.get(qn("w:fldCharType"))
            depth += (op == "begin") - (op == "end")
    return protected


def declarations(data):
    mode = data["paper"]["contribution_style"]
    # Legacy snapshots emitted a banner after every declaration heading.
    legacy = "byline_lines" not in data
    if not legacy and data["paper"].get("show_draft_banner", False):
        yield PENDING
    for heading in SECTIONS:
        yield heading
        if legacy:
            yield PENDING
        elif heading != SECTIONS[0]:
            yield "[Pending author confirmation]"
        elif data["paper"]["blind_mode"] == "double_blind":
            yield "[Withheld for blind review]"
        if heading == SECTIONS[0] and data["paper"]["blind_mode"] == "single_blind":
            for key in ("credit_list", "narrative"):
                if mode in (key, "both"):
                    yield data[key]


def generated_format(paragraphs):
    """Track generated formatting only, not body edits or Word revision identifiers."""
    return [[[r.font.name, r.font.size, r.bold, r.italic, r.font.superscript, r.underline]
             for r in p.runs] for p in paragraphs if p.style.name in (HEADER, DECL)]


def verify_generated(paragraphs, source, title):
    """A paragraph style is a hint, never authorization to discard edits."""
    marked = [(i, p.style.name, p.text) for i, p in enumerate(paragraphs)
              if p.style.name in (HEADER, DECL)]
    if not marked:
        return
    frozen = source.parent.parent / "private/paper_authors_resolved.json"
    message = ("Manual review required: generated byline or declarations changed, or "
               "previous private snapshot missing. Keep edits and reconcile on a separate copy.")
    require(source.parent.name == "materials" and frozen.is_file(), message)
    try:
        old = json.loads(frozen.read_bytes())
        header = old.get("header_lines", old["header"].splitlines())
        if old["paper"]["blind_mode"] == "double_blind":
            header = []
        tail = list(declarations(old))
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError(message) from exc
    expected = [(title + 1 + i, HEADER, text) for i, text in enumerate(header)]
    expected.extend((len(paragraphs) - len(tail) + i, DECL, text) for i, text in enumerate(tail))
    require(marked == expected, message)
    if "generated_format" in old:
        require(generated_format(paragraphs) == old["generated_format"], message)


def edit_blocks(doc, data, blind, source):
    for name in (HEADER, DECL):
        if name not in doc.styles:
            doc.styles.add_style(name, WD_STYLE_TYPE.PARAGRAPH)
    paragraphs = doc.paragraphs
    title = next((i for i, p in enumerate(paragraphs) if p.text.strip()), None)
    require(title is not None and paragraphs[title].text.strip() == data["paper"]["manuscript_title"].strip(),
            "Check first visible title against the paper. No automatic title replacement")
    verify_generated(paragraphs, source, title)
    known = {x["full"] for x in data["authors"]}
    known.update(x["unit"]["name_en"] for x in data["affiliations"])
    known.update(filter(None, data["header"].splitlines()))
    # Only accept complete author lists, never substrings of scientific prose.
    identities = [x["full"] for x in data["authors"]]
    known.add(", ".join(identities))
    known.add("; ".join(identities))
    protected = protected_paragraphs(doc)
    remove = []
    i = title + 1
    while i < len(paragraphs):
        p = paragraphs[i]
        text = p.text.strip()
        plain = re.sub(r"^[0-9]+[.)]?\s*", "", text)
        if p.style.name == HEADER or text in known or plain in known:
            remove.append(p)
        elif (p._p in protected or p._p.xpath(".//w:fldChar|.//w:instrText|.//w:fldSimple")) and any(
                text and text in p.text for text in known):
            raise ValueError("Possible byline overlapping a field")
        elif text:
            require(not any(name in text for name in identities) or
                    not re.match(r"^(?:authors?\s*[:：]|" + "|".join(map(re.escape, identities)) + ")",
                                 text, re.I), "Ambiguous author block. Manual review required")
            break
        i += 1
    require(i < len(paragraphs), "No clear manuscript body")
    # A table or content control can hide an entire byline from doc.paragraphs.
    for node in paragraphs[title]._p.itersiblings():
        if node == paragraphs[i]._p:
            break
        require(node.tag == qn("w:p"), "Unrecognized author block before manuscript body")
    require(re.match(r"^(?:abstract|摘要|summary|introduction|引言|background|背景)(?:\s*[:：]|\s*$)",
                     paragraphs[i].text.strip(), re.I),
            "Unclear author block. Check byline and start of abstract or introduction")
    anchor = paragraphs[title + 1]
    for p in paragraphs[i:]:
        if p.style.name == DECL:
            remove.append(p)
        elif re.match(r"^(?:author contributions?|funding|competing interests|conflicts? of interest)"
                      r"(?:\s*[:：]|\s*$)", p.text.strip(), re.I):
            # Never guess the end of a free-form declaration or replace author evidence.
            require(p.text.strip().lower() in {s.lower() + ": [pending]" for s in SECTIONS},
                    "Manual review required for existing declaration or field")
            remove.append(p)
    for p in remove:
        require(p._p not in protected and not p._p.xpath(
            ".//w:fldChar|.//w:instrText|.//w:fldSimple|.//w:sectPr|.//w:drawing|.//w:hyperlink|"
            ".//m:oMath|.//w:commentRangeStart|.//w:commentRangeEnd|.//w:moveFrom|.//w:moveTo|"
            ".//w:ins|.//w:del|.//w:bookmarkStart|.//w:footnoteReference|.//w:commentReference"),
            "Cannot replace paragraph containing a field or protected content")
    headings = [p for p in paragraphs[i:] if p.text.strip().casefold() in
                {"abstract", "introduction", "摘要", "引言"}]
    spec = format_source(doc, paragraphs[title], headings, paragraphs[i:])
    if not blind:
        write_byline(doc, data, spec, anchor)
    for p in remove:
        p._p.getparent().remove(p._p)
    # Keep new declarations off a final landscape table without restyling the source.
    if doc.sections[-1].orientation == WD_ORIENT.LANDSCAPE:
        section = doc.add_section()
        section.orientation = WD_ORIENT.PORTRAIT
        section.page_width, section.page_height = section.page_height, section.page_width
    for text in declarations(data):
        line = doc.add_paragraph(text, DECL)
        heading = text in SECTIONS
        set_font(line.runs[0].font, spec["heading" if heading else "body"], heading)
    return spec


def blind_check(path, registry):
    def address_key(value):
        return "".join(c for c in value.casefold() if c.isalnum())

    tokens, addresses = [], set()
    for unit in registry["affiliations"]:
        tokens.extend([unit["name_en"], *unit.get("aliases_zh", []),
                       unit.get("hospital", ""), unit.get("university", "")])
    for person in registry["authors"]:
        names = [person.get(k, "").strip() for k in ("first_name", "middle_name", "last_name")]
        tokens.extend([" ".join(filter(None, names)), *(person.get(k, "")
                      for k in ("email", "orcid", "name_zh"))])
        address = address_key(person.get("corresponding_address", ""))
        # Keep short street addresses, but skip empty keys and bare numbers.
        if address and not address.isdigit():
            addresses.add(address)

    def compact(value):
        return re.sub(r"\s+", "", value).casefold()

    with ZipFile(path) as archive:
        for name in archive.namelist():
            require(not name.startswith(("word/comments", "word/people", "docProps/custom",
                                         "word/embeddings", "word/activeX")),
                    "Manual identity review required for comments, properties or embedded content")
            if not name.endswith((".xml", ".rels")):
                continue
            root = etree.fromstring(archive.read(name))
            if name == "docProps/app.xml":
                require(not root.xpath("//*[local-name()='Company' or local-name()='Manager'][normalize-space()]"),
                        "Manual identity review required for organization metadata")
            text = compact("".join(root.itertext()) + " ".join(
                v for node in root.iter() for v in node.attrib.values()))
            if name.startswith("word/"):
                visible = " ".join("".join(p.itertext()) for p in root.iter(qn("w:p")))
                require(not re.search(r"[\w.+-]+@[\w.-]+\.\w+|\d{4}-\d{4}-\d{4}-\d{3}[Xx\d]", visible),
                        "Possible contact identity in document")
            if addresses:
                normalized = address_key(text)
                require(not any(a in normalized for a in addresses),
                        "Possible address identity in DOCX. Manual review required")
            require(not any(compact(t) in text for t in tokens if t.strip())
                    and not root.xpath("//*[@*[local-name()='author']]")
                    and "mailto:" not in text, "Possible identity in DOCX. Manual review required")


def generate(registry, paper, source, out):
    data = preview(resolve(registry, paper))
    require(data["authors"] and paper.get("manuscript_title", "").strip(), "Select authors and title")
    require(source and out, "Specify --source and private --out")
    source = Path(source)
    require(source.suffix.lower() == ".docx" and source.is_file(), "Expected source DOCX")
    version = private_path(out) / (datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid4().hex[:8])
    version.mkdir(parents=True, exist_ok=False)
    private = version / "private"
    private.mkdir()
    staging = private / "draft"
    staging.mkdir()
    original = private / "source.docx"
    original.write_bytes(source.read_bytes())
    baseline = guard.snapshot(original)
    dump(private / "baseline.json", baseline)
    blind = paper["blind_mode"] == "double_blind"
    doc = Document(original)
    spec = edit_blocks(doc, data, blind, source)
    if blind:
        for field in ("author", "last_modified_by", "keywords", "comments", "subject",
                      "title", "identifier", "category", "content_status"):
            setattr(doc.core_properties, field, "")
    candidate = staging / "Manuscript.docx"
    doc.save(candidate)
    check = guard.compare(baseline, source, candidate)
    dump(private / "compare.json", check)
    require(check["ok"], "Source or Zotero fields changed")
    if blind:
        blind_check(candidate, registry)
    title = Document()
    set_font(title.styles["Normal"].font, spec["body"])
    heading = title.add_paragraph(paper["manuscript_title"])
    set_font(heading.runs[0].font, spec["title"], True)
    write_byline(title, data, spec)
    if paper.get("short_title"):
        title.add_paragraph(paper["short_title"])
    title.save(staging / "Title_Page.docx")
    for folder, name, content in [
        (staging, "Cover_Letter_Snippet.md", paper["manuscript_title"] + "\n\n" + data["header"] + "\n\n" + PENDING),
        (private, "Portal_QuickCopy.md", data["portal"]),
        (private, "WeChat.txt", data["wechat"])]:
        (folder / name).write_text(content + "\n", encoding="utf-8")
    with (private / "Portal_QuickCopy.csv").open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.writer(stream)
        for row in portal(data):
            writer.writerow(["'" + v if v.lstrip().startswith(("=", "+", "-", "@")) else v for v in row])
    data.update(generated_format=generated_format(doc.paragraphs),
                source_sha256=baseline["sha256"], review=REVIEW,
                materials_sha256={f.name: guard.digest(f) for f in staging.iterdir()})
    dump(private / "paper_authors_resolved.json", data)
    require(guard.digest(source) == baseline["sha256"], "Source changed during generation")
    staging.rename(version / "materials")
    return version
