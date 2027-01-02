"""Shared zero-drift static portal verification helper used by build_static_portal.py and release.py (ACC-08)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .common import digest_json, read_json, read_records, require, safe_path, sha256_file
from .lanes import validate_lane_records


def canonicalize_portal_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Produce deterministic, normalized list of row dicts for zero-drift hashing."""
    normalized: list[dict[str, Any]] = []
    for row in rows:
        clean = {str(k): ("" if v is None else v) for k, v in sorted(row.items())}
        normalized.append(clean)
    normalized.sort(key=lambda r: json.dumps(r, sort_keys=True, ensure_ascii=False))
    return normalized


def verify_portal_dir(portal_dir: Path, frozen_table: Path) -> dict[str, Any]:
    """Fail-closed zero-drift verification between Track-P portal_dist and frozen Lane-1 table (ACC-08)."""
    pdir = safe_path(portal_dir)
    src = safe_path(frozen_table)
    data_path = pdir / "portal_data.json"
    manifest_path = pdir / "portal_manifest.json"
    index_path = pdir / "index.html"

    require(data_path.is_file(), f"Missing portal_data.json in {pdir}")
    require(manifest_path.is_file(), f"Missing portal_manifest.json in {pdir}")
    require(index_path.is_file(), f"Missing index.html in {pdir}")

    manifest = read_json(manifest_path)
    portal_data = read_json(data_path)
    frozen_rows = canonicalize_portal_rows(read_records(src))
    portal_rows = canonicalize_portal_rows(portal_data.get("rows", []))

    lane_res = validate_lane_records(portal_rows, target_lane="lane1_open_commercial")
    require(lane_res["ok"], f"ACC-08 BLOCKED: portal_data.json contains non-Lane-1 rows ({lane_res['violations_count']})")

    frozen_sha = digest_json(frozen_rows)
    portal_sha = digest_json(portal_rows)
    actual_data_file_sha = sha256_file(data_path)
    actual_src_file_sha = sha256_file(src)
    actual_index_sha = sha256_file(index_path)

    mismatches: list[str] = []
    if len(frozen_rows) != len(portal_rows):
        mismatches.append(f"row_count_mismatch: frozen={len(frozen_rows)} vs portal={len(portal_rows)}")
    if len(portal_rows) != int(manifest.get("row_count", -1)):
        mismatches.append(f"manifest_row_count_mismatch: portal={len(portal_rows)} vs manifest={manifest.get('row_count')}")
    if frozen_sha != portal_sha:
        mismatches.append(f"canonical_rows_sha256_mismatch: frozen={frozen_sha} vs portal={portal_sha}")
    if manifest.get("canonical_rows_sha256") != frozen_sha:
        mismatches.append("manifest_canonical_rows_sha256_mismatch")
    if manifest.get("portal_data_sha256") != actual_data_file_sha:
        mismatches.append("portal_data_file_sha256_tampered")
    if manifest.get("frozen_source_sha256") != actual_src_file_sha:
        mismatches.append("frozen_source_file_sha256_drifted")
    if manifest.get("index_html_sha256") and manifest.get("index_html_sha256") != actual_index_sha:
        mismatches.append("index_html_file_sha256_tampered")

    require(not mismatches, f"ACC-08 ZERO-DRIFT VERIFICATION FAILED: {'; '.join(mismatches)}")
    return {
        "ok": True,
        "row_count": len(frozen_rows),
        "canonical_rows_sha256": frozen_sha,
        "portal_data_sha256": actual_data_file_sha,
        "frozen_source_sha256": actual_src_file_sha,
        "index_html_sha256": actual_index_sha,
    }
