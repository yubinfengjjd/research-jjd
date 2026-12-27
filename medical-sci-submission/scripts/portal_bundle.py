"""Prepare a private, immutable-input portal bundle with the standard library."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil

from author_model import EMAIL, PENDING, ROLES, require, resolve, strings

SLOTS = {
    "Cover letter": "01_Cover_Letter",
    "Highlights": "02_Highlights",
    "Title page with author details": "03_Title_Page",
    "Manuscript": "04_Manuscript",
    "Declaration of competing interests": "05_Declaration_of_Interest",
    "Supplementary material": "06_Supplementary_Material",
    "Figure": "07_Figure",
    "Table": "08_Table",
    "Graphical abstract": "09_Graphical_Abstract",
}
REQUIRED = ["Manuscript", "Declaration of competing interests"]
OPTIONAL = [key for key in SLOTS if key not in REQUIRED]
DOCUMENTS = {".doc", ".docx", ".pdf", ".rtf", ".odt"}
OTHER = DOCUMENTS | {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".eps", ".xlsx", ".pptx"}
FIELDS = ("journal journal_id article_type abstract primary_id funding "
          "data_statement data_answer data_reason field").split()
LIMITS = ["classification_min", "classification_max", "classifications", "confirmed"]


def read(path):
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), "Duplicate JSON key")
        return obj
    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)


def check_text(value):
    require(isinstance(value, str) and value.strip() and "\0" not in value
            and value.strip().casefold() not in {"unknown", "pending", "tbd", "[pending]", "?",
                                                  "待确认", "未确认", "待定", PENDING.casefold()},
            "Missing or pending fact")
    return value


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def filename(slot, n, suffix):
    require(suffix.lower() in (DOCUMENTS if slot in REQUIRED else OTHER), "Unsupported file")
    return SLOTS[slot] + (f"_{n:02}" if n > 1 else "") + suffix


def authors(registry, paper):
    model = resolve(registry, paper)
    units = {x["unit"]["affiliation_id"]: x["unit"] for x in model["affiliations"]}
    for row in model["authors"]:
        seat, person = row["seat"], row["person"]
        require(seat.get("contribution_roles_override"), "Confirm explicit CRediT roles")
        affiliations = [{k: units[uid].get(k, "") for k in
                         ("name_en", "country", "city", "ringgold_match")} for uid in row["ids"]]
        yield dict(author_id=seat["author_id"], first_name=person.get("first_name"),
                   middle_name=person.get("middle_name", ""), last_name=person.get("last_name"),
                   email=person.get("email"), affiliations=affiliations, roles=row["roles"],
                   corresponding=seat["corresponding"], co_first=seat["co_first"])


def check_id(value):
    require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", check_text(value)), "Invalid identifier")
    return value


def check_draft_id(value):
    require(not re.fullmatch(r"(?:new|create|start)(?:[-_]?(?:submission|draft))?",
                             check_id(value), re.I), "An existing draft is required")
    return value


def validate(data, root=None):
    """Shared preflight for preparation, offline planning and assisted reads."""
    require(data["version"] == 1 and data["confirmed"] is True, "Confirm all facts first")
    for key in FIELDS + ["title", "keywords"]:
        check_text(data[key])
    check_id(data["journal_id"])
    if data["draft_id"] is not None:
        check_draft_id(data["draft_id"])
    require(len(data["data_statement"]) <= 200, "Data statement exceeds 200 characters")
    require((data["data_answer"], data["data_reason"]) == ("No", "Other"),
            "Only confirmed No / Other supported")
    strings([check_text(x.strip()) for x in data["keywords"].split(";")], "keywords")
    low, high = data["classification_min"], data["classification_max"]
    require(type(low) is type(high) is int and 1 <= low <= len(strings(
        data["classifications"], "classifications")) <= high, "Check classification count")
    for item in data["classifications"]:
        check_text(item)
    rows = data["authors"]
    require(isinstance(rows, list) and rows, "Missing authors")
    for row in rows:
        for k in ("first_name", "last_name", "email", "author_id"):
            check_text(row[k])
        require(isinstance(row["middle_name"], str) and EMAIL.fullmatch(row["email"])
                and type(row["corresponding"]) is type(row["co_first"]) is bool, "Invalid author")
        require(row["roles"] and set(strings(row["roles"], "roles")) <= set(ROLES), "Check roles")
        require(isinstance(row["affiliations"], list) and row["affiliations"], "Missing institution")
        for unit in row["affiliations"]:
            check_text(unit["name_en"])
            if unit["ringgold_match"]:
                check_text(unit["ringgold_match"])
            else:
                check_text(unit["country"])
                check_text(unit["city"])
    strings([row["author_id"] for row in rows], "author IDs")
    strings([row["email"].casefold() for row in rows], "email")
    require(data["primary_id"] in [a["author_id"] for a in rows if a["corresponding"]],
            "Choose one designated corresponding author")
    require(data["required"] == REQUIRED and data["optional"] == OPTIONAL, "Check slots")
    files = data["files"]
    require(isinstance(files, dict) and set(REQUIRED) <= files.keys() <= SLOTS.keys(), "Check files")
    seen = set()
    for slot, entries in files.items():
        require(isinstance(entries, list) and entries and
                (slot not in REQUIRED or len(entries) == 1), "Check attachment count")
        for n, item in enumerate(entries, 1):
            name = item["name"]
            require(name == filename(slot, n, Path(name).suffix), "Invalid upload name")
            require(item["sha256"] not in seen, "Duplicate attachment")
            seen.add(item["sha256"])
            if root is not None:
                path = root / "Upload_Ready" / name
                require(path.resolve() == root.resolve() / "Upload_Ready" / name
                        and path.stat().st_nlink == 1 and path.is_file()
                        and digest(path) == item["sha256"], "Changed upload")
    return data


def build(source, paper_path, config_path, out, registry_path=None):
    out = out.absolute()
    require(not out.exists() and not out.is_symlink(), "Choose a fresh version directory")
    for parent in (out.resolve(), *out.resolve().parents):
        require(parent.name != "medical-sci-submission" and
                not (parent / "medical-sci-submission/SKILL.md").is_file(), "Use private storage")
    cfg, paper = read(config_path), read(paper_path)
    require(not (registry_path and "registry" in cfg), "Choose one registry source")
    if "paper" in paper:
        require(not registry_path and "registry" not in cfg, "Do not mix resolved and live records")
        registry = dict(schema_version=1, grants=[],
                        authors=[dict(r["person"], default_affiliation_ids=r["ids"])
                                 for r in paper["authors"]],
                        affiliations=[a["unit"] for a in paper["affiliations"]])
        paper = paper["paper"]
    else:
        registry = read(registry_path) if registry_path else cfg["registry"]
    data = {k: cfg[k] for k in FIELDS + LIMITS}
    data["draft_id"] = cfg.get("draft_id")
    keys = strings(cfg["keywords"], "keywords")
    require(all(";" not in x for x in keys), "Separate keywords in the list")
    data.update(version=1, title=paper["manuscript_title"], keywords="; ".join(keys),
                authors=list(authors(registry, paper)), required=REQUIRED, optional=OPTIONAL, files={})
    source = source.resolve(strict=True)
    copies = []
    require(isinstance(cfg["files"], dict) and cfg["files"].keys() <= SLOTS.keys(), "Unknown slot")
    for slot, names in cfg["files"].items():
        entries = data["files"][slot] = []
        for n, raw in enumerate(strings(names, "files"), 1):
            require(not re.search(r'[\\/:,<>|"?*\x00-\x1f]', raw) and Path(raw).name == raw,
                    "Use direct filenames only")
            path = source / raw
            require(path.resolve() == path and path.is_file() and path.stat().st_nlink == 1
                    and path.stat().st_size and not any(path.samefile(p) for p in
                    (config_path, paper_path, registry_path) if p), "Unsafe attachment")
            name = filename(slot, n, path.suffix)
            entries.append(dict(name=name, sha256=digest(path)))
            copies.append((path, name))
    validate(data)
    label = re.sub(r"[^\w-]+", "_", data["journal"]).strip("_") or data["journal_id"]
    sheet = f"00_{label}_Portal_Paste_Sheet.md"
    require(len(sheet.encode("utf8")) <= 255, "Journal filename too long")
    lines = ["# Private portal paste sheet", "For author review only. No authorization."]
    for slot in SLOTS:
        kind = "required" if slot in REQUIRED else "optional"
        names = ", ".join(x["name"] for x in data["files"].get(slot, []))
        lines.append(f"- {slot} ({kind}) — {names or 'omitted'}")
    for key in ("journal", "article_type", "title", "abstract", "keywords", "funding",
                "classifications", "data_answer", "data_reason", "data_statement", "field"):
        value = data[key]
        lines.extend(["", "## " + key.replace("_", " ").title(),
                      value if isinstance(value, str) else "; ".join(value)])
    for i, row in enumerate(data["authors"], 1):
        name = " ".join(filter(None, (row["first_name"], row["middle_name"], row["last_name"])))
        lines.extend(["", f"## {i}. {name}", row["email"]])
        if row["corresponding"]:
            lines.append("- Corresponding on manuscript")
        if row["co_first"]:
            lines.append("- Equal contribution")
        if row["author_id"] == data["primary_id"]:
            lines.append("- Primary portal contact")
        for unit in row["affiliations"]:
            parts = (unit["name_en"], unit["city"], unit["country"])
            lines.append("- " + ", ".join(filter(None, parts)))
            if unit["ringgold_match"]:
                lines.append("  - Ringgold: " + unit["ringgold_match"])
        lines.append("- CRediT: " + "; ".join(row["roles"]))
    out.mkdir(parents=True)
    ready = out / "Upload_Ready"
    ready.mkdir()
    for path, name in copies:
        with path.open("rb") as src, (ready / name).open("xb") as dest:
            shutil.copyfileobj(src, dest)
    validate(data, out)
    for name, text in [(sheet, "\n".join(lines)), ("portal_payload.json",
                        json.dumps(data, ensure_ascii=False, indent=2))]:
        with (out / name).open("x", encoding="utf8") as stream:
            stream.write(text + "\n")
    return data


if __name__ == "__main__":
    parser = argparse.ArgumentParser(allow_abbrev=False)
    for arg in ("source", "paper", "config", "out", "registry"):
        parser.add_argument("--" + arg, type=Path, required=arg != "registry")
    args = parser.parse_args()
    try:
        build(args.source, args.paper, args.config, args.out, args.registry)
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        parser.exit(2, "Bundle stopped. Check facts, slots, paths and fresh output directory.\n")
