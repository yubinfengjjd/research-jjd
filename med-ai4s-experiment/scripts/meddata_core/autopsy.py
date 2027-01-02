"""Forensic data autopsy validator (structured metrics JSON + non-empty section headings only)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .common import finite_float, read_json, require, safe_path, sha256_file

REQUIRED_AUTOPSY_HEADING_PREFIXES = (
    "## 1.",
    "## 2.",
    "## 3.",
    "## 4.",
)

REQUIRED_METRIC_KEYS = (
    "total_raw_records",
    "verified_records",
    "quarantined_records",
    "censoring_rate",
    "false_positive_contamination_rate",
    "unit_or_baseline_drift_count",
    "tombstone_count",
    "evidence_tier_counts",
)


def validate_forensic_autopsy(md_path: Path, metrics_json_path: Path) -> dict[str, Any]:
    """Validate data_forensic_autopsy.md structure (non-empty sections only; zero prose regex)
    and companion structured autopsy_metrics.json closed fields."""
    md = safe_path(md_path)
    mj = safe_path(metrics_json_path)
    require(md.is_file(), f"Forensic autopsy markdown not found: {md}")
    require(mj.is_file(), f"Structured autopsy_metrics.json not found: {mj}")

    text = md.read_text(encoding="utf-8-sig")
    lines = text.splitlines()
    # Structural section-presence + non-empty body check ONLY (strictly no prose regex)
    heading_indices: dict[str, int] = {}
    for idx, line in enumerate(lines):
        stripped = line.strip()
        for prefix in REQUIRED_AUTOPSY_HEADING_PREFIXES:
            if stripped.startswith(prefix) and prefix not in heading_indices:
                heading_indices[prefix] = idx

    missing_sections = [p for p in REQUIRED_AUTOPSY_HEADING_PREFIXES if p not in heading_indices]
    require(not missing_sections, f"data_forensic_autopsy.md missing required section headings: {missing_sections}")

    ordered = sorted(heading_indices.items(), key=lambda kv: kv[1])
    for i, (prefix, start_idx) in enumerate(ordered):
        end_idx = ordered[i + 1][1] if i + 1 < len(ordered) else len(lines)
        body_lines = [ln.strip() for ln in lines[start_idx + 1 : end_idx] if ln.strip() and not ln.strip().startswith("<!--")]
        require(len(body_lines) > 0, f"data_forensic_autopsy.md section {prefix!r} is empty")

    metrics = read_json(mj)
    require(isinstance(metrics, dict), "autopsy_metrics.json must be a JSON object")
    for key in REQUIRED_METRIC_KEYS:
        require(key in metrics, f"autopsy_metrics.json missing required key: {key}")

    total_raw = int(finite_float(metrics["total_raw_records"], "total_raw_records", allow_zero=False))
    verified = int(finite_float(metrics["verified_records"], "verified_records", allow_zero=True))
    quarantined = int(finite_float(metrics["quarantined_records"], "quarantined_records", allow_zero=True))
    require(verified >= 0 and quarantined >= 0 and verified + quarantined <= total_raw,
            "autopsy_metrics.json inconsistent: verified + quarantined > total_raw_records")

    censor = finite_float(metrics["censoring_rate"], "censoring_rate")
    fp_rate = finite_float(metrics["false_positive_contamination_rate"], "false_positive_contamination_rate")
    require(0.0 <= censor <= 1.0, "censoring_rate must be in [0, 1]")
    require(0.0 <= fp_rate <= 1.0, "false_positive_contamination_rate must be in [0, 1]")

    drift_n = int(finite_float(metrics["unit_or_baseline_drift_count"], "unit_or_baseline_drift_count"))
    tomb_n = int(finite_float(metrics["tombstone_count"], "tombstone_count"))
    require(drift_n >= 0 and tomb_n >= 0, "drift/tombstone counts must be >= 0")

    tiers = metrics["evidence_tier_counts"]
    require(isinstance(tiers, dict) and len(tiers) > 0, "evidence_tier_counts must be a non-empty dict")
    for tk, tv in tiers.items():
        require(isinstance(tv, int) and not isinstance(tv, bool) and tv >= 0,
                f"evidence_tier_counts[{tk!r}] must be a non-negative integer")

    return {
        "ok": True,
        "autopsy_md": str(md),
        "autopsy_md_sha256": sha256_file(md),
        "autopsy_metrics_json": str(mj),
        "autopsy_metrics_sha256": sha256_file(mj),
        "summary": {
            "total_raw_records": total_raw,
            "verified_records": verified,
            "quarantined_records": quarantined,
            "censoring_rate": censor,
            "false_positive_contamination_rate": fp_rate,
            "unit_or_baseline_drift_count": drift_n,
            "tombstone_count": tomb_n,
            "evidence_tier_counts": tiers,
        },
    }
