"""Ordered byline and contribution drafts shared by preview and export."""
from collections import Counter
import re

from submission_guard import AI_REVIEW

ROLES = [
    "Conceptualization", "Data curation", "Formal analysis", "Funding acquisition",
    "Investigation", "Methodology", "Project administration", "Resources", "Software",
    "Supervision", "Validation", "Visualization", "Writing – original draft",
    "Writing – review & editing",
]
PENDING = "Draft pending author confirmation"
CHECKS = ["Substantial contribution", "Drafting or critical revision",
          "Final approval", "Accountability"]
DEFAULT_PAPER = dict(manuscript_title="", short_title="", blind_mode="single_blind",
                     show_draft_banner=False,
                     journal_preset=dict(affiliation_style="alpha", name_style="full",
                                         hide_single_affiliation=False),
                     contribution_style="both", authors=[])


def require(condition, message):
    if not condition:
        raise ValueError(message)


def strings(values, field):
    require(isinstance(values, list) and all(isinstance(x, str) and x.strip() for x in values),
            f"{field} requires an ordered list of non-empty strings")
    require(len(values) == len(set(values)), f"Duplicate entry in {field}")
    return values


def index(rows, key):
    require(isinstance(rows, list) and all(isinstance(x, dict) for x in rows), key)
    ids = strings([x.get(key) for x in rows], key)
    return dict(zip(ids, rows))


def text_fields(row, fields):
    for key in fields.split():
        require(isinstance(row.get(key, ""), str), f"{key} must be text")


def validate_registry(registry):
    require(isinstance(registry, dict) and type(registry.get("schema_version")) is int
            and registry["schema_version"] == 1 and isinstance(registry.get("grants"), list),
            "Expected registry schema_version 1 and grants array")
    units = index(registry.get("affiliations"), "affiliation_id")
    people = index(registry.get("authors"), "author_id")
    for unit in units.values():
        text_fields(unit, "name_en department hospital university city province postal_code country notes")
        require(unit.get("name_en", "").strip(), "Missing name_en")
        strings(unit.get("aliases_zh", []), "aliases_zh")
    for person in people.values():
        text_fields(person, "first_name middle_name last_name name_zh email orcid initials_override corresponding_address notes")
        require(any(person.get(k, "").strip() for k in ("first_name", "last_name", "name_zh")),
                "Missing author name")
        strings(person.get("degrees", []), "degrees")
        ids = strings(person.get("default_affiliation_ids", []), "default_affiliation_ids")
        require(set(ids) <= units.keys(), "Unknown default affiliation")
    return people, units


def suggested(position, seat):
    roles = []
    if position == 0 or seat["co_first"]:
        roles.extend(["Methodology", "Formal analysis", "Writing – original draft"])
    elif position <= 2:
        roles.extend(["Data curation", "Validation", "Visualization"])
    else:
        roles.extend(["Investigation", "Resources"])
    if seat["corresponding"]:
        roles.extend(["Supervision", "Project administration", "Funding acquisition"])
    return roles + ["Writing – review & editing"]


def marker(n, style):
    if style == "numeric":
        return str(n)
    result = ""
    while n:
        n, digit = divmod(n - 1, 26)
        result = chr(97 + digit) + result
    return result


def resolve(registry, paper):
    people, units = validate_registry(registry)
    require(isinstance(paper, dict), "Expected paper object")
    text_fields(paper, "manuscript_title short_title")
    require(paper.get("blind_mode") in ("double_blind", "single_blind"), "Check blind_mode")
    require(paper.get("contribution_style") in ("credit_list", "narrative", "both"),
            "Check contribution_style")
    require(isinstance(paper.get("show_draft_banner", False), bool), "Check show_draft_banner")
    preset = paper.get("journal_preset")
    require(isinstance(preset, dict) and preset.get("affiliation_style") in ("numeric", "alpha")
            and preset.get("name_style") in ("full", "initials")
            and isinstance(preset.get("hide_single_affiliation"), bool), "Check journal_preset")
    order = index(paper.get("authors"), "author_id")
    rows, labels, todo = [], {}, [AI_REVIEW]
    if not order:
        todo.append("Select authors")
    if not paper.get("manuscript_title", "").strip():
        todo.append("Check manuscript title")
    for i, (key, seat) in enumerate(order.items()):
        require(key in people, "Missing registry author")
        require(all(isinstance(seat.get(k), bool) for k in ("co_first", "corresponding")),
                "Check co_first and corresponding")
        person = people[key]
        parts = [person.get(k, "").strip() for k in ("first_name", "middle_name", "last_name")]
        full = " ".join(filter(None, parts)) or person["name_zh"]
        if not parts[0] or not parts[2]:
            todo.append(f"{key} · English name")
        short = person.get("initials_override", "").strip() or "".join(
            token[0].upper() for token in re.split(r"[-\s]+", full) if token)
        ids = strings(seat.get("affiliations_override", person.get("default_affiliation_ids", [])),
                      "affiliations_override")
        require(set(ids) <= units.keys(), "Unknown paper affiliation")
        if not ids:
            todo.append(f"{key} · affiliation")
        for uid in ids:
            labels.setdefault(uid, marker(len(labels) + 1, preset["affiliation_style"]))
        roles = strings(seat.get("contribution_roles_override", suggested(i, seat)), "roles")
        require(set(roles) <= set(ROLES), "Use CRediT roles only")
        if seat["corresponding"] and not person.get("email", "").strip():
            todo.append(f"{key} · correspondence email")
        rows.append(dict(person=person, full=full, initials=short, ids=ids, roles=roles,
                         icmje=dict.fromkeys(CHECKS, "pending"), seat=seat))
    if not any(x["corresponding"] for x in order.values()):
        todo.append("Corresponding author")
    collisions = Counter(x["initials"].casefold() for x in rows)
    names = Counter(x["full"].casefold() for x in rows)
    hide = len(labels) == 1 and preset["hide_single_affiliation"] and all(x["ids"] for x in rows)
    credit, prose, contacts = [], [], []
    for i, row in enumerate(rows, 1):
        seat = row["seat"]
        name = row["full"]
        if names[name.casefold()] > 1:
            name += f" ({i})"
            todo.append("Check duplicate full name")
        if collisions[row["initials"].casefold()] > 1:
            row["initials"] = name
        row["display"] = name if preset["name_style"] == "full" else row["initials"]
        marks = [] if hide else [labels[x] for x in row["ids"]]
        if seat["co_first"]:
            marks.append("#")
        if seat["corresponding"]:
            marks.append("*")
            person = row["person"]
            address = person.get("corresponding_address", "").strip()
            if not address and row["ids"]:
                address = units[row["ids"][0]]["name_en"].strip()
            if not address:
                todo.append(f"{seat['author_id']} · correspondence address")
            email = person.get("email", "").strip() or "[pending]"
            address = address.rstrip(".") or "[pending]"
            contacts.append(f"{name}, {address}. E-mail: {email}")
        row["marks"] = ",".join(marks)
        roles = ", ".join(row["roles"]) or "[roles pending]"
        credit.append(f"{row['initials']}: {roles}.")
        prose.append(f"The proposed roles for {name} include {roles}.")
    notes = []
    if any(x["co_first"] for x in order.values()):
        notes.append("# The authors made equal contributions to the work.")
    if contacts:
        notes.append("* Corresponding author")
    return dict(paper=paper, authors=rows, notes=notes, contacts=contacts, todo=todo,
                affiliations=[dict(unit=units[k], mark="" if hide else v) for k, v in labels.items()],
                credit_list="\n".join(credit), narrative=" ".join(prose),
                draft_pending_author_confirmation=True)


EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.\w+")
ORCID = re.compile(r"\d{4}-\d{4}-\d{4}-\d{3}[\dXx]")
AMBIGUOUS = "无法确定每人的姓名、邮箱或单位，请按每人一组用空行拆开，修正后重新解析。"


def parse_batch(text, registry):
    """Read name-led records. Never pool identifiers or affiliations across people."""
    _, units = validate_registry(registry)
    lookup = {}
    for uid, unit in units.items():
        for label in [unit["name_en"], *unit.get("aliases_zh", [])]:
            lookup.setdefault(label.strip().casefold(), set()).add(uid)
    labels = sorted(lookup, key=len, reverse=True)
    pattern = re.compile("|".join(map(re.escape, labels)), re.I) if labels else None
    result = []
    for block in re.split(r"\n\s*\n", text.strip()):
        start = len(result)
        person = None
        for raw in block.splitlines():
            line = raw.strip()
            contacts = {}
            for key, regex in (("email", EMAIL), ("orcid", ORCID)):
                hits = regex.findall(line)
                require(len(hits) <= 1, AMBIGUOUS)
                if hits:
                    contacts[key] = hits[0]
                    line = regex.sub(" ", line)
            line = re.sub(r"(?i)https?://orcid\.org/|(?:电子邮箱|邮箱|邮件|e-?mail|orcid)\s*[:：]?", " ", line)
            ids = []
            if pattern:
                for match in pattern.finditer(line):
                    choices = lookup[match.group().casefold()]
                    require(len(choices) == 1, AMBIGUOUS)
                    ids.extend(choices)
                line = pattern.sub(" ", line)
            line = line.strip(" \t,，;；、|<>")
            if re.match(r"^(?:单位|机构|医院|affiliation)\s*[:：]", line, re.I):
                line = re.sub(r"^(?:单位|机构|医院|affiliation)\s*[:：]\s*", "", line, flags=re.I)
                require(ids and not line, AMBIGUOUS)
            explicit = re.match(r"^(?:英文名|中文名|姓名|Name)\s*[:：]?\s*", line, re.I)
            if explicit:
                line = line[explicit.end():].strip()
            if line:
                require(not re.search(r"医院|大学|学院|机构|中心|单位|研究所|科室|实验室|卫生院|附院|分院|研究院|"
                                      r"\b(hospital|university|college|institute|unit|department|"
                                      r"school|clinic|lab|laboratory|cent(?:er|re)|foundation)\b", line, re.I),
                        AMBIGUOUS)
                if re.fullmatch(r"[\u4e00-\u9fff]{2,6}", line):
                    name = {"name_zh": line}
                else:
                    require(re.fullmatch(r"[A-Za-z.'-]+(?: +[A-Za-z.'-]+){1,4}", line), AMBIGUOUS)
                    first, *middle, last = line.split()
                    name = dict(first_name=first, middle_name=" ".join(middle), last_name=last)
                # Once a unit is bound, a new name always starts another record.
                bilingual = explicit and not contacts and name.keys().isdisjoint(person or {})
                if person and (person["default_affiliation_ids"] or ("email" in person and not bilingual)):
                    person = None
                if person is None:
                    person = {"default_affiliation_ids": []}
                    result.append(person)
                require(name.keys().isdisjoint(person), AMBIGUOUS)
                person.update(name)
            require(person is not None and contacts.keys().isdisjoint(person), AMBIGUOUS)
            person.update(contacts)
            for uid in ids:
                if uid not in person["default_affiliation_ids"]:
                    person["default_affiliation_ids"].append(uid)
        if len(result) - start > 1:
            require(all("email" in p for p in result[start:]), AMBIGUOUS)
    require(result, AMBIGUOUS)
    return result


def parse_paste(text, registry):
    """Keep the single-person interface, rejecting a multi-person paste."""
    people = parse_batch(text, registry)
    require(len(people) == 1, AMBIGUOUS)
    return people[0]
