"""Build a new private workspace, publish materials only after mechanical checks."""
import csv
from datetime import datetime
import json
from pathlib import Path
import re
from uuid import uuid4
from zipfile import ZipFile

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml.ns import qn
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
    data["header"] = "\n".join([head, *units, *data["notes"]])
    paper = data["paper"]
    data["portal"] = "\n".join("\t".join(row) for row in portal(data))
    data["wechat"] = "\n".join([
        "草稿待逐人确认，请核对题名、署名顺序、共一、通讯、单位和贡献，联系方式请私下核实。",
        paper["manuscript_title"], head, *units, data["credit_list"],
        "请每人分别回复是否满足实质贡献、撰写或重要修订、最终批准、承担问责四项，并核实基金和利益冲突。"])
    return data


def write_byline(doc, data, anchor=None):
    def paragraph():
        if anchor is None:
            return doc.add_paragraph()
        return anchor.insert_paragraph_before(style=HEADER)

    line = paragraph()
    for i, row in enumerate(data["authors"]):
        line.add_run((", " if i else "") + row["display"])
        line.add_run(row["marks"]).font.superscript = True
    for item in data["affiliations"]:
        line = paragraph()
        if item["mark"]:
            line.add_run(item["mark"] + " ").font.superscript = True
        line.add_run(item["unit"]["name_en"])
    for note in data["notes"]:
        paragraph().add_run(note)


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


def edit_blocks(doc, data, blind):
    for name in (HEADER, DECL):
        if name not in doc.styles:
            doc.styles.add_style(name, WD_STYLE_TYPE.PARAGRAPH)
    paragraphs = doc.paragraphs
    title = next((i for i, p in enumerate(paragraphs) if p.text.strip()), None)
    require(title is not None and paragraphs[title].text.strip() == data["paper"]["manuscript_title"].strip(),
            "Check first visible title against the paper. No automatic title replacement")
    known = {x["full"] for x in data["authors"]}
    known.update(x["unit"]["name_en"] for x in data["affiliations"])
    known.update(data["header"].splitlines())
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
    front = next((n for n in range(i, len(paragraphs))
                  if paragraphs[n].text.strip().casefold() in {"abstract", "摘要"}), None)
    require(front is None or front == i, "Unrecognized content before abstract. Check author block")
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
            ".//w:ins|.//w:del|.//w:bookmarkStart|.//w:footnoteReference|.//w:commentReference"),
            "Cannot replace paragraph containing a field or protected content")
    if not blind:
        write_byline(doc, data, anchor)
    for p in remove:
        p._p.getparent().remove(p._p)
    mode = data["paper"]["contribution_style"]
    selected = [data[k] for k in ("credit_list", "narrative") if mode in (k, "both")]
    for heading in SECTIONS:
        doc.add_paragraph(heading, DECL).runs[0].bold = True
        doc.add_paragraph(PENDING, DECL)
        if heading == SECTIONS[0] and not blind:
            for text in selected:
                doc.add_paragraph(text, DECL)


def blind_check(path, data):
    tokens = [x["unit"]["name_en"] for x in data["affiliations"]]
    for row in data["authors"]:
        tokens.extend([row["full"], *(row["person"].get(k, "") for k in ("email", "orcid", "name_zh"))])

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
    edit_blocks(doc, data, blind)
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
        blind_check(candidate, data)
    title = Document()
    title.add_heading(paper["manuscript_title"], 0)
    if paper.get("short_title"):
        title.add_paragraph(paper["short_title"])
    write_byline(title, data)
    title.save(staging / "Title_Page.docx")
    for folder, name, content in [
        (staging, "Cover_Letter_Snippet.md", paper["manuscript_title"] + "\n\n" + data["header"]),
        (private, "Portal_QuickCopy.md", data["portal"]),
        (private, "WeChat.txt", data["wechat"])]:
        (folder / name).write_text(content + "\n", encoding="utf-8")
    with (private / "Portal_QuickCopy.csv").open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.writer(stream)
        for row in portal(data):
            writer.writerow(["'" + v if v.lstrip().startswith(("=", "+", "-", "@")) else v for v in row])
    data.update(source_sha256=baseline["sha256"], review=REVIEW,
                materials_sha256={f.name: guard.digest(f) for f in staging.iterdir()})
    dump(private / "paper_authors_resolved.json", data)
    require(guard.digest(source) == baseline["sha256"], "Source changed during generation")
    staging.rename(version / "materials")
    return version
