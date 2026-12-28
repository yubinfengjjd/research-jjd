"""Deterministic Checkpoint E2 academic citation audit.

The command intentionally uses the public Europe PMC, NCBI, Crossref, and
arXiv APIs without third-party dependencies.  It writes reports only to the
directory supplied by ``--output-dir`` and never edits an input manuscript.
"""

import argparse
import json
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ElementTree
import zipfile
import pathlib


DEFAULT_TIMEOUT = 30
DEFAULT_RETRIES = 2
ABSTRACT_LIMIT = 1000
EDITORIAL_QA_USER_AGENT = "EditorialQA/1.0 (mailto:editorial-qa@local)"
AUDIT_USER_AGENT = EDITORIAL_QA_USER_AGENT

EUROPE_PMC_SEARCH = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
NCBI_EFETCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
CROSSREF_WORKS = "https://api.crossref.org/works"
ARXIV_QUERY = "https://export.arxiv.org/api/query"

LABEL = r"(PMID|DOI|arXiv)\s*[:：]"
IDENTIFIER_PATTERN = re.compile(r"\b" + LABEL + r"\s*([^\s<>\]\[{}\"']+)", re.I)
LABEL_SEPARATOR = re.compile(r"[;；](?=" + LABEL + r")", re.I)
PMID_PATTERN = re.compile(r"\d+")
DOI_PATTERN = re.compile(r"10\.\d{4,9}/\S+", re.I)
ARXIV_PATTERN = re.compile(
    r"(?:\d{4}\.\d{4,5}(?:v\d+)?|[a-z][a-z0-9-]*(?:\.[a-z0-9-]+)?/\d{7}(?:v\d+)?)",
    re.I,
)


def _local_name(tag):
    return str(tag).rsplit("}", 1)[-1]


def _strip_identifier_punctuation(value):
    value = str(value).strip()
    value = value.rstrip(".,;:!?。；，、）")
    while value.endswith(")") and value.count(")") > value.count("("):
        value = value[:-1]
    while value.endswith("]") and value.count("]") > value.count("["):
        value = value[:-1]
    while value.endswith("}") and value.count("}") > value.count("{"):
        value = value[:-1]
    return value


def _canonical_identifier(kind, value):
    """Return a canonical ``PREFIX:value`` string or ``None``."""
    kind = str(kind).strip().lower()
    value = _strip_identifier_punctuation(value)
    if kind == "doi" and value.casefold().startswith(("https://doi.org/", "http://doi.org/")):
        value = re.sub(r"(?i)^https?://doi\.org/", "", value)
    if kind in ("arxiv", "ar-xiv"):
        value = re.sub(r"(?i)^https?://arxiv\.org/(?:abs|pdf)/", "", value)
    if kind == "pmid":
        if not PMID_PATTERN.fullmatch(value):
            return None
        return "PMID:" + value
    if kind == "doi":
        if not DOI_PATTERN.fullmatch(value) or not value.lower().startswith("10."):
            return None
        return "DOI:" + value.lower()
    if kind in ("arxiv", "ar-xiv"):
        if not ARXIV_PATTERN.fullmatch(value):
            return None
        return "arXiv:" + value.lower()
    return None


def extract_identifiers(text):
    """Extract deduplicated PMID, DOI, and arXiv labels in source order."""
    found = []
    seen = set()
    # A semicolon inside a DOI is legal. Split only before another label.
    for match in IDENTIFIER_PATTERN.finditer(LABEL_SEPARATOR.sub(" ", str(text))):
        identifier = _canonical_identifier(match.group(1), match.group(2))
        if identifier and identifier.casefold() not in seen:
            seen.add(identifier.casefold())
            found.append(identifier)
    return found


def _identifier_from_json_item(item):
    """Yield identifiers from flexible explicit-citation JSON forms."""
    values = []
    if isinstance(item, str):
        values.extend(extract_identifiers(item))
        return values
    if not isinstance(item, dict):
        return values

    for key in ("id", "identifier", "citation", "value", "text"):
        candidate = item.get(key)
        if isinstance(candidate, str):
            values.extend(extract_identifiers(candidate))

    for kind in ("pmid", "doi", "arxiv", "arXiv"):
        candidate = item.get(kind)
        if isinstance(candidate, (str, int)):
            identifier = _canonical_identifier(kind, candidate)
            if identifier:
                values.append(identifier)

    kind = item.get("type") or item.get("kind") or item.get("source")
    candidate = item.get("value") or item.get("id")
    if isinstance(kind, str) and isinstance(candidate, (str, int)):
        identifier = _canonical_identifier(kind, candidate)
        if identifier:
            values.append(identifier)
    return values


def _deduplicate(identifiers):
    result = []
    seen = set()
    for identifier in identifiers:
        key = identifier.casefold()
        if key not in seen:
            seen.add(key)
            result.append(identifier)
    return result


def _read_docx(path):
    with zipfile.ZipFile(path, "r") as archive:
        document_xml = archive.read("word/document.xml")
    root = ElementTree.fromstring(document_xml)
    pieces = []
    for element in root.iter():
        if _local_name(element.tag) == "t" and element.text:
            pieces.append(element.text)
        elif _local_name(element.tag) in ("tab", "br", "cr"):
            pieces.append(" ")
    return " ".join(pieces)


def read_input_text(path):
    path = pathlib.Path(path)
    suffix = path.suffix.lower()
    if suffix == ".docx":
        return _read_docx(path)
    if suffix not in (".md", ".txt"):
        raise ValueError("--input must have a .md, .docx, or .txt extension")
    return path.read_text(encoding="utf-8-sig")


def load_inputs(input_path=None, ids_json_path=None):
    pending_claims = []
    if input_path is not None:
        text = read_input_text(input_path)
        return _deduplicate(extract_identifiers(text)), pending_claims, "input"

    data = json.loads(pathlib.Path(ids_json_path).read_text(encoding="utf-8-sig"))
    if isinstance(data, list):
        citations = data
    elif isinstance(data, dict):
        citations = data.get("citations", data.get("identifiers", data.get("ids", [])))
        pending_claims = data.get("pending_claims", data.get("pendingClaims", []))
        if pending_claims is None:
            pending_claims = []
        if not isinstance(pending_claims, list):
            pending_claims = [pending_claims]
    else:
        raise ValueError("--ids-json must contain an object or array")
    if isinstance(citations, dict):
        citations = [citations]
    if not isinstance(citations, list):
        raise ValueError("citations in --ids-json must be a list")
    identifiers = []
    for item in citations:
        identifiers.extend(_identifier_from_json_item(item))
    return _deduplicate(identifiers), pending_claims, "ids-json"


def _error_label(error):
    code = getattr(error, "code", None)
    if code is not None:
        return "HTTP " + str(code)
    return error.__class__.__name__


def _fetch(url, timeout=DEFAULT_TIMEOUT, retries=DEFAULT_RETRIES, headers=None):
    """Fetch bytes with bounded retries and exponential backoff.

    ``retries`` means retries after the initial request.  HTTP 4xx responses
    are returned immediately because repeating a deterministic not-found
    response cannot change the citation result.
    """
    request_headers = {"Accept": "application/json,application/xml,text/xml"}
    if headers:
        request_headers.update(headers)
    request = urllib.request.Request(url, headers=request_headers)
    last_error = None
    attempts = max(0, int(retries)) + 1
    for attempt in range(attempts):
        response = None
        try:
            response = urllib.request.urlopen(request, timeout=float(timeout))
            status_code = getattr(response, "status", None)
            if status_code is None and hasattr(response, "getcode"):
                status_code = response.getcode()
            body = response.read()
            if response is not None and hasattr(response, "close"):
                response.close()
            status_code = int(status_code or 200)
            if status_code >= 400:
                return {"body": None, "status_code": status_code, "error": "HTTP " + str(status_code)}
            return {"body": body, "status_code": status_code, "error": None}
        except Exception as error:  # urllib.error classes vary across Python versions
            if response is not None and hasattr(response, "close"):
                response.close()
            last_error = error
            code = getattr(error, "code", None)
            if code is not None and 400 <= int(code) < 500:
                return {"body": None, "status_code": int(code), "error": _error_label(error)}
            if attempt + 1 < attempts:
                time.sleep(2 ** attempt)
    return {"body": None, "status_code": None, "error": _error_label(last_error) if last_error else "FETCH_ERROR"}


def _decode_json(body):
    if body is None:
        return None
    if isinstance(body, str):
        body = body.encode("utf-8")
    return json.loads(body.decode("utf-8-sig"))


def _text(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return " ".join(_text(item) for item in value if _text(item))
    return str(value).strip()


def _list_values(value, key=None):
    if value is None:
        return []
    if isinstance(value, dict):
        if key and key in value:
            value = value[key]
        elif len(value) == 1:
            value = next(iter(value.values()))
        else:
            value = [value]
    if not isinstance(value, list):
        value = [value]
    result = []
    for item in value:
        if isinstance(item, dict) and key and key in item:
            item = item[key]
        if isinstance(item, (str, int, float)):
            result.append(str(item))
        elif isinstance(item, dict):
            for field in ("type", "value", "name"):
                if field in item and item[field] is not None:
                    result.append(str(item[field]))
                    break
    return result


def _europe_records(response):
    """Return [] for a confirmed miss, None for an inconclusive response."""
    if response["status_code"] == 404:
        return []
    try:
        payload = _decode_json(response["body"])
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    result_list = payload.get("resultList")
    if not isinstance(result_list, dict):
        return None
    if "result" not in result_list:
        return None
    records = result_list["result"]
    if isinstance(records, dict):
        records = [records]
    if not isinstance(records, list) or (not records and payload.get("hitCount") not in (0, "0")):
        return None
    return records if all(isinstance(r, dict) and r for r in records) else None


def _record_metadata(record, identifier):
    metadata = {
        "identifier": identifier,
        "title": _text(record.get("title")),
        "authors": _text(record.get("authorString")),
        "journal": _text(record.get("journalTitle") or record.get("journal")),
        "year": record.get("pubYear") or record.get("firstPublicationDate"),
        "doi": _text(record.get("doi")),
        "pmid": _text(record.get("pmid") or record.get("id")),
        "source": _text(record.get("source") or record.get("sourceId")),
        "pub_types": _pub_types(record),
    }
    return metadata


def _pub_types(record):
    values = []
    values.extend(_list_values(record.get("pubTypeList"), "pubType"))
    if not values:
        values.extend(_list_values(record.get("pubType")))
    return values


def _comment_types(record):
    values = []
    values.extend(_list_values(record.get("commentCorrectionList"), "commentCorrection"))
    return values


def _risk(code, severity, message, source=None):
    item = {"code": code, "severity": severity, "message": message}
    if source:
        item["source"] = source
    return item


def _europe_risks(record):
    risks = []
    publication = {value.strip().casefold() for value in _pub_types(record)}
    sources = {_text(record.get(key)).casefold() for key in ("source", "sourceId", "src")}
    relations = {value.strip().casefold() for value in _comment_types(record)}
    # A notice links out (Retraction of). Only the target has a Retraction in link.
    if publication & {"retracted publication", "retracted"} or relations & {"retraction in", "retractionin"}:
        risks.append(_risk("RETRACTION", "BLOCKER", "The source identifies this work as retracted", "Europe PMC"))
    if any("expression of concern" in value for value in publication | relations):
        risks.append(_risk("EXPRESSION_OF_CONCERN", "BLOCKER", "The source records an expression of concern", "Europe PMC"))
    if (publication | sources) & {"preprint", "preprint-removal", "ppr", "src:ppr"}:
        risks.append(_risk("PREPRINT_UNREVIEWED", "MAJOR_RISK",
                           "Europe PMC identifies this work as an unreviewed preprint", "Europe PMC"))
    if any("erratum" in value or "correction" in value for value in publication | relations):
        risks.append(_risk("ERRATUM", "MAJOR_RISK", "The source records an erratum or correction", "Europe PMC"))
    return risks


def _status_from_risks(risks, default="VERIFIED"):
    if any(risk["severity"] == "BLOCKER" for risk in risks):
        return "BLOCKER"
    if any(risk["severity"] == "MAJOR_RISK" for risk in risks):
        return "MAJOR_RISK"
    return default


def _truncate_abstract(value):
    value = re.sub(r"\s+", " ", _text(value)).strip()
    if len(value) <= ABSTRACT_LIMIT:
        return value, False
    return value[: ABSTRACT_LIMIT - 1].rstrip() + "…", True


def _abstract_from_ncbi_xml(body):
    if not body:
        return ""
    try:
        root = ElementTree.fromstring(body)
    except (ElementTree.ParseError, ValueError):
        return ""
    pieces = []
    for element in root.iter():
        if _local_name(element.tag) != "AbstractText":
            continue
        value = "".join(element.itertext()).strip()
        label = element.attrib.get("Label") or element.attrib.get("NlmCategory")
        if label and value:
            value = str(label).strip() + ": " + value
        if value:
            pieces.append(value)
    return " ".join(pieces)


def _pmid_audit(identifier, timeout, retries):
    pmid = identifier.split(":", 1)[1]
    query = urllib.parse.quote("EXT_ID:" + pmid + " AND SRC:MED", safe=":")
    url = EUROPE_PMC_SEARCH + "?query=" + query + "&resultType=core&format=json"
    response = _fetch(url, timeout, retries)
    records = _europe_records(response)
    if records is None:
        return _empty_record(identifier, "FETCH_ERROR", response["error"] or "Invalid Europe PMC response", "Europe PMC")
    if not records:
        return _empty_record(identifier, "NOT_FOUND", "PMID was not found by Europe PMC", "Europe PMC")

    record = records[0]
    metadata = _record_metadata(record, identifier)
    risks = _europe_risks(record)
    abstract = _text(record.get("abstractText") or record.get("abstract"))
    if not abstract:
        efetch_url = NCBI_EFETCH + "?db=pubmed&id=" + urllib.parse.quote(pmid, safe="") + "&retmode=xml"
        fallback = _fetch(efetch_url, timeout, retries)
        abstract = _abstract_from_ncbi_xml(fallback["body"])
    if not abstract:
        risks.append(_risk("ABSTRACT_UNAVAILABLE", "MAJOR_RISK", "No abstract was available from Europe PMC or NCBI efetch"))
    abstract, truncated = _truncate_abstract(abstract)
    status = _status_from_risks(risks, "VERIFIED")
    if status != "BLOCKER" and any(risk["code"] == "ABSTRACT_UNAVAILABLE" for risk in risks):
        status = "ABSTRACT_UNAVAILABLE"
    return {
        "id": identifier,
        "kind": "PMID",
        "value": pmid,
        "status": status,
        "metadata": metadata,
        "abstract": abstract,
        "abstract_truncated": truncated,
        "risks": risks,
    }


def _empty_record(identifier, status, message, source=None):
    risk_code = "NOT_FOUND" if status == "NOT_FOUND" else "FETCH_ERROR"
    severity = "BLOCKER" if status == "NOT_FOUND" else "MAJOR_RISK"
    return {
        "id": identifier,
        "kind": identifier.split(":", 1)[0],
        "value": identifier.split(":", 1)[1],
        "status": status,
        "metadata": {"identifier": identifier},
        "abstract": "",
        "abstract_truncated": False,
        "risks": [_risk(risk_code, severity, message, source)],
    }


def _crossref_risks(message):
    risks = []
    seen = set()

    def add(code, severity, text):
        if code not in seen:
            seen.add(code)
            risks.append(_risk(code, severity, text, "Crossref"))

    updated_by = message.get("updated-by", [])
    if isinstance(updated_by, dict):
        updated_by = [updated_by]
    if isinstance(updated_by, list):
        for update in updated_by:
            if isinstance(update, dict):
                kind = _text(update.get("type") or update.get("label") or update.get("relationship"))
            else:
                kind = _text(update)
            normalized = kind.casefold()
            if "retract" in normalized:
                add("RETRACTION", "BLOCKER", "Crossref updated-by identifies a retraction")
            elif "erratum" in normalized or "correct" in normalized:
                add("ERRATUM", "MAJOR_RISK", "Crossref updated-by identifies a correction or erratum")
            elif kind:
                add("UPDATED_BY", "MAJOR_RISK", "Crossref reports an updated-by relation")

    update_to = message.get("update-to", [])
    if isinstance(update_to, dict):
        update_to = [update_to]
    if isinstance(update_to, list):
        for update in update_to:
            if isinstance(update, dict):
                kind = _text(update.get("type") or update.get("label") or update.get("relationship"))
            else:
                kind = _text(update)
            normalized = kind.casefold()
            if "retract" in normalized:
                add("RETRACTION", "BLOCKER", "Crossref links this work to a retraction")
            elif "erratum" in normalized or "correct" in normalized:
                add("ERRATUM", "MAJOR_RISK", "Crossref links this work to a correction or erratum")
            elif kind:
                add("UPDATE_TO", "MAJOR_RISK", "Crossref reports an update-to relation")

    relation = message.get("relation", {})
    if isinstance(relation, dict):
        for relation_key, relation_values in relation.items():
            values = relation_values if isinstance(relation_values, list) else [relation_values]
            for relation_value in values:
                blob = (str(relation_key) + " " + _text(relation_value)).casefold()
                if "retract" in blob:
                    add("RETRACTION", "BLOCKER", "Crossref relation identifies a retraction")
                elif "erratum" in blob or "correct" in blob:
                    add("ERRATUM", "MAJOR_RISK", "Crossref relation identifies a correction or erratum")
                elif "update" in str(relation_key).casefold():
                    add("UPDATED_BY", "MAJOR_RISK", "Crossref reports an updated-by relation")
    return risks


def _doi_europe_audit(identifier, timeout, retries):
    doi = identifier.split(":", 1)[1]
    encoded_doi = urllib.parse.quote(doi, safe="")
    url = EUROPE_PMC_SEARCH + "?query=DOI:%22" + encoded_doi + "%22&resultType=core&format=json"
    response = _fetch(url, timeout, retries)
    records = _europe_records(response)

    metadata = {"identifier": identifier, "doi": doi}
    abstract = ""
    risks = []
    if records:
        record = records[0]
        metadata.update(_record_metadata(record, identifier))
        risks.extend(_europe_risks(record))
        abstract = _text(record.get("abstractText") or record.get("abstract"))

    crossref_url = CROSSREF_WORKS + "/" + encoded_doi
    crossref = _fetch(
        crossref_url,
        timeout,
        retries,
        headers={"User-Agent": EDITORIAL_QA_USER_AGENT, "Accept": "application/json"},
    )
    crossref_message = None
    if crossref["body"] is not None:
        try:
            payload = _decode_json(crossref["body"])
            if isinstance(payload, dict) and payload.get("message"):
                crossref_message = payload.get("message")
        except (ValueError, UnicodeError):
            crossref_message = None
    if isinstance(crossref_message, dict):
        title = crossref_message.get("title")
        if title and not metadata.get("title"):
            metadata["title"] = _text(title[0] if isinstance(title, list) else title)
        if not metadata.get("authors"):
            authors = crossref_message.get("author", [])
            if isinstance(authors, list):
                metadata["authors"] = ", ".join(
                    _text(author.get("family") or author.get("name"))
                    for author in authors
                    if isinstance(author, dict) and _text(author.get("family") or author.get("name"))
                )
        metadata["crossref_type"] = _text(crossref_message.get("type"))
        if isinstance(crossref_message.get("relation"), dict):
            metadata["relation"] = crossref_message.get("relation")
        crossref_risks = _crossref_risks(crossref_message)
        known = {risk["code"] for risk in risks}
        risks.extend(risk for risk in crossref_risks if risk["code"] not in known)
        posted_content = _text(crossref_message.get("type")).casefold() == "posted-content"
        if posted_content:
            risks.append(_risk("POSTED_CONTENT", "MAJOR_RISK", "Crossref identifies this DOI as posted content", "Crossref"))
        if not abstract:
            abstract = _text(crossref_message.get("abstract"))

    # Europe PMC and Crossref can both legitimately omit a DOI record.  A
    # successful source with a posted-content relation remains auditable.
    if not records and not isinstance(crossref_message, dict):
        if records == [] and crossref["status_code"] == 404:
            return _empty_record(identifier, "NOT_FOUND", "DOI was not found by Europe PMC or Crossref", "Crossref")
        return _empty_record(identifier, "FETCH_ERROR", "DOI lookup was inconclusive", "Europe PMC / Crossref")

    abstract, truncated = _truncate_abstract(abstract)
    status = _status_from_risks(risks, "VERIFIED")
    if status != "BLOCKER" and any(
        risk["code"] in ("POSTED_CONTENT", "PREPRINT_UNREVIEWED") for risk in risks
    ):
        status = "PREPRINT_UNREVIEWED"
    return {
        "id": identifier,
        "kind": "DOI",
        "value": doi,
        "status": status,
        "metadata": metadata,
        "abstract": abstract,
        "abstract_truncated": truncated,
        "risks": risks,
    }


def _xml_text(element, name):
    for child in element.iter():
        if _local_name(child.tag) == name:
            return "".join(child.itertext()).strip()
    return ""


def _arxiv_audit(identifier, timeout, retries):
    arxiv_id = identifier.split(":", 1)[1]
    url = ARXIV_QUERY + "?id_list=" + urllib.parse.quote(arxiv_id, safe="")
    response = _fetch(url, timeout, retries)
    if response["body"] is None:
        if response["status_code"] == 404:
            return _empty_record(identifier, "NOT_FOUND", "arXiv identifier was not found", "arXiv")
        return _empty_record(identifier, "FETCH_ERROR", response["error"] or "arXiv request failed", "arXiv")
    try:
        root = ElementTree.fromstring(response["body"])
    except (ElementTree.ParseError, ValueError, LookupError):
        return _empty_record(identifier, "FETCH_ERROR", "Invalid arXiv XML", "arXiv")
    if _local_name(root.tag) != "feed":
        return _empty_record(identifier, "FETCH_ERROR", "Expected an arXiv feed", "arXiv")
    entry = next((child for child in root if _local_name(child.tag) == "entry"), None)
    if entry is None:
        return _empty_record(identifier, "NOT_FOUND", "arXiv identifier was not found", "arXiv")
    title = _xml_text(entry, "title")
    abstract = _xml_text(entry, "summary")
    authors = []
    for child in entry.iter():
        if _local_name(child.tag) == "author":
            name = _xml_text(child, "name")
            if name:
                authors.append(name)
    metadata = {
        "identifier": identifier,
        "title": re.sub(r"\s+", " ", title).strip(),
        "authors": ", ".join(authors),
        "published": _xml_text(entry, "published"),
        "updated": _xml_text(entry, "updated"),
    }
    abstract, truncated = _truncate_abstract(abstract)
    return {
        "id": identifier,
        "kind": "arXiv",
        "value": arxiv_id,
        "status": "PREPRINT_UNREVIEWED",
        "metadata": metadata,
        "abstract": abstract,
        "abstract_truncated": truncated,
        "risks": [_risk("PREPRINT_UNREVIEWED", "MAJOR_RISK", "arXiv content has not been peer reviewed", "arXiv")],
    }


def audit_citations(identifiers, pending_claims=None, output_dir=".", timeout=DEFAULT_TIMEOUT, retries=DEFAULT_RETRIES, source_mode=None):
    """Audit identifiers and write deterministic JSON and Markdown reports."""
    pending_claims = list(pending_claims or [])
    records = []
    for identifier in identifiers:
        prefix = identifier.split(":", 1)[0].casefold()
        if prefix == "pmid":
            records.append(_pmid_audit(identifier, timeout, retries))
        elif prefix == "doi":
            records.append(_doi_europe_audit(identifier, timeout, retries))
        elif prefix == "arxiv":
            records.append(_arxiv_audit(identifier, timeout, retries))
        else:
            records.append(_empty_record(identifier, "NOT_FOUND", "Unsupported citation identifier"))

    blocker_count = sum(1 for record in records if record["status"] == "BLOCKER")
    not_found_count = sum(1 for record in records if record["status"] == "NOT_FOUND")
    risk_count = sum(len(record["risks"]) for record in records)
    if blocker_count:
        overall_status = "BLOCKER"
    elif not_found_count:
        overall_status = "NOT_FOUND"
    elif not records or any(record["status"] not in ("VERIFIED", "MAJOR_RISK", "PREPRINT_UNREVIEWED")
                            for record in records):
        overall_status = "MANUAL_REVIEW"
    else:
        overall_status = "PASS"
    exit_code = {"PASS": 0, "MANUAL_REVIEW": 1, "BLOCKER": 2, "NOT_FOUND": 2}[overall_status]
    counts = {}
    for record in records:
        counts[record["status"]] = counts.get(record["status"], 0) + 1
    report = {
        "status": overall_status,
        "overall_status": overall_status,
        "exit_code": exit_code,
        "source_mode": source_mode,
        "citations": records,
        "pending_claims": pending_claims,
        "counts": counts,
        "summary": {
            "status": overall_status,
            "exit_code": exit_code,
            "risk_count": risk_count,
            "total": len(records),
            "blockers": blocker_count,
            "not_found": not_found_count,
            "pending_claims": len(pending_claims),
        },
    }
    output_path = pathlib.Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)
    json_path = output_path / "citation_audit_report.json"
    markdown_path = output_path / "citation_audit_report.md"
    with json_path.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    with markdown_path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(format_markdown(report))
    return report


def format_markdown(report):
    lines = [
        "# Citation audit report",
        "",
        "- Status: " + report["status"],
        "- Exit code: " + str(report["exit_code"]),
        "- Citations: " + str(len(report["citations"])),
        "- risk_count: " + str(report["summary"]["risk_count"]),
        "- Pending claims: " + str(len(report["pending_claims"])),
        "",
        "| Citation | Status | Risks | Title |",
        "| --- | --- | --- | --- |",
    ]
    for record in report["citations"]:
        risks = ", ".join(risk["code"] for risk in record.get("risks", [])) or "None"
        title = record.get("metadata", {}).get("title", "")
        title = str(title).replace("|", "\\|").replace("\n", " ")
        lines.append("| " + record["id"] + " | " + record["status"] + " | " + risks + " | " + title + " |")
    if report["pending_claims"]:
        lines.extend(["", "## Pending claims"])
        for claim in report["pending_claims"]:
            lines.append("- " + json.dumps(claim, ensure_ascii=False))
    for record in report["citations"]:
        lines.extend(["", "## " + record["id"]])
        abstract = record.get("abstract") or "(abstract unavailable)"
        lines.append("- Status: " + record["status"])
        lines.append("- Abstract: " + abstract)
        if record.get("abstract_truncated"):
            lines.append("- Abstract note: truncated to " + str(ABSTRACT_LIMIT) + " characters")
        if record.get("risks"):
            lines.append("- Risks:")
            for risk in record["risks"]:
                lines.append("  - " + risk["severity"] + " " + risk["code"] + " " + risk["message"])
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description="Audit PMID, DOI, and arXiv citations for Checkpoint E2")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--input", type=pathlib.Path, help="Markdown, DOCX, or text manuscript")
    source.add_argument("--ids-json", type=pathlib.Path, help="JSON file containing citations and pending_claims")
    parser.add_argument("--output-dir", type=pathlib.Path, default=pathlib.Path("."), help="Write-only report directory")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    parser.add_argument("--retries", type=int, default=DEFAULT_RETRIES)
    parser.add_argument("--json", action="store_true", help="Print the JSON summary to stdout")
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    if args.retries < 0:
        parser.error("--retries must be non-negative")
    try:
        identifiers, pending_claims, source_mode = load_inputs(args.input, args.ids_json)
        report = audit_citations(
            identifiers,
            pending_claims,
            args.output_dir,
            args.timeout,
            args.retries,
            source_mode,
        )
    except (OSError, ValueError, json.JSONDecodeError, zipfile.BadZipFile) as error:
        parser.error(str(error))
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("Citation audit status: " + report["status"])
        print("Citations: " + str(len(report["citations"])))
        print("risk_count: " + str(report["summary"]["risk_count"]))
        print("Reports: " + str(pathlib.Path(args.output_dir).resolve()))
    return report["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
