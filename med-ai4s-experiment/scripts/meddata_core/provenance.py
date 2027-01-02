"""Three-tier provenance, authoritative registry IDs, and Exact Span verification (ACC-04)."""
from __future__ import annotations

from pathlib import Path
import re
from typing import Any

from .common import require, safe_path, sha256_file

# Structured registry identifier syntax (strictly structured ID columns, NEVER free prose).
REGISTRY_ID_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("MONDO", re.compile(r"^MONDO:\d{7}$")),
    ("ICD11", re.compile(r"^ICD11:[A-Z0-9][A-Z0-9.]{1,12}$")),
    ("HPO", re.compile(r"^HP:\d{7}$")),
    ("RxNorm", re.compile(r"^RXCUI:\d{1,10}$")),
    ("LOINC", re.compile(r"^LOINC:\d{1,7}-\d$")),
    ("NCT", re.compile(r"^NCT\d{8}$")),
    ("PMID", re.compile(r"^PMID:\d{1,10}$")),
    ("PMC", re.compile(r"^PMC\d{4,10}$")),
    ("ChEMBL", re.compile(r"^CHEMBL\d{1,10}$")),
    ("InChIKey", re.compile(r"^(?:INCHIKEY:)?[A-Z]{14}-[A-Z]{10}-[A-Z]$")),
    ("HGNC", re.compile(r"^HGNC:\d{1,7}$")),
    ("UNII", re.compile(r"^UNII:[A-Z0-9]{10}$")),
    ("SNOMEDCT", re.compile(r"^SNOMEDCT:\d{5,18}$")),
    ("EFO", re.compile(r"^EFO:\d{7}$")),
    ("MESH", re.compile(r"^MESH:[CD]\d{6,9}$")),
)

REQUIRED_PROVENANCE_FIELDS = (
    "evidence_entry_id",
    "curated_record_id",
    "canonical_entity_id",
    "registry_id",
    "source_dataset",
    "spdx_lane",
    "spdx_license",
)


def match_registry_id(registry_id: str) -> str | None:
    val = str(registry_id or "").strip()
    for name, rx in REGISTRY_ID_PATTERNS:
        if rx.match(val):
            return name
    return None


def verify_records_provenance(
    records: list[dict[str, Any]],
    source_corpus_dir: Path | None = None,
) -> dict[str, Any]:
    """Verify 3-tier provenance, authoritative registry IDs, and Exact Span grounding (ACC-04).

    Records extracted from unstructured text (``extraction_method == 'llm'`` or ``requires_exact_span``
    or containing ``source_file`` / ``exact_span`` fields) MUST match the raw source document character-for-character.
    Any unverified record is separated into ``quarantined`` and MUST NEVER enter the canonical truth table.
    """
    require(len(records) > 0, "Candidate records cannot be empty")
    corpus_root = safe_path(source_corpus_dir) if source_corpus_dir else None
    source_cache: dict[str, tuple[str, str]] = {}

    def _load_source(rel: str) -> tuple[str, str] | None:
        if corpus_root is None or not rel:
            return None
        p = (corpus_root / rel).resolve()
        if not p.is_relative_to(corpus_root) or not p.is_file():
            return None
        key = str(p)
        if key not in source_cache:
            source_cache[key] = (p.read_text(encoding="utf-8-sig"), sha256_file(p))
        return source_cache[key]

    verified: list[dict[str, Any]] = []
    quarantined: list[dict[str, Any]] = []
    registry_counts: dict[str, int] = {}

    for idx, raw_row in enumerate(records, 1):
        row = dict(raw_row)
        reasons: list[str] = []
        for field in REQUIRED_PROVENANCE_FIELDS:
            if not str(row.get(field, "")).strip():
                reasons.append(f"missing_field:{field}")

        reg_id = str(row.get("registry_id", "")).strip()
        reg_type = match_registry_id(reg_id)
        if reg_type is None:
            reasons.append(f"invalid_registry_id:{reg_id!r}")
        else:
            registry_counts[reg_type] = registry_counts.get(reg_type, 0) + 1

        method = str(row.get("extraction_method", "structured_table")).strip().lower()
        needs_span = (
            method in {"llm", "nlp", "text_mining", "unstructured_literature"}
            or bool(row.get("requires_exact_span", False))
            or bool(str(row.get("exact_span", "")).strip())
            or bool(str(row.get("source_file", "")).strip())
        )

        span_meta = None
        if needs_span:
            span = str(row.get("exact_span", ""))
            src_rel = str(row.get("source_file", "")).strip()
            if not span.strip():
                reasons.append("missing_exact_span")
            if not src_rel:
                reasons.append("missing_source_file")
            if span.strip() and src_rel:
                loaded = _load_source(src_rel)
                if loaded is None:
                    reasons.append(f"source_file_not_found:{src_rel}")
                else:
                    src_text, src_sha = loaded
                    char_start = row.get("char_start")
                    char_end = row.get("char_end")
                    if char_start is not None and char_end is not None and str(char_start) != "" and str(char_end) != "":
                        try:
                            s_i, e_i = int(char_start), int(char_end)
                            if s_i < 0 or e_i <= s_i or e_i > len(src_text) or src_text[s_i:e_i] != span:
                                reasons.append("exact_span_offset_mismatch")
                            else:
                                span_meta = {"char_start": s_i, "char_end": e_i, "source_sha256": src_sha}
                        except (TypeError, ValueError):
                            reasons.append("invalid_span_offsets")
                    else:
                        pos = src_text.find(span)
                        if pos < 0:
                            reasons.append("exact_span_not_found_in_source")
                        else:
                            span_meta = {"char_start": pos, "char_end": pos + len(span), "source_sha256": src_sha}

        if reasons:
            row["quarantine_reasons"] = reasons
            row["status"] = "unverified"
            quarantined.append(row)
        else:
            row["registry_type"] = reg_type
            row["exact_span_verified"] = bool(span_meta is not None)
            if span_meta is not None:
                row["verified_char_start"] = span_meta["char_start"]
                row["verified_char_end"] = span_meta["char_end"]
                row["source_file_sha256"] = span_meta["source_sha256"]
            row["status"] = "verified"
            verified.append(row)

    return {
        "total_input": len(records),
        "verified_count": len(verified),
        "quarantined_count": len(quarantined),
        "registry_counts": registry_counts,
        "verified": verified,
        "quarantined": quarantined,
    }
