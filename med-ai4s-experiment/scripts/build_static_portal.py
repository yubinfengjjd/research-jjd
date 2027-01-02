#!/usr/bin/env python3
"""Track-P zero-drift pure static portal compiler and SHA-256 verifier (ACC-08)."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from meddata_core.common import (
    GateError,
    atomic_text,
    digest_json,
    read_records,
    require,
    safe_path,
    sha256_file,
    timestamp,
    write_json,
)
from meddata_core.lanes import validate_lane_records
from meddata_core.portal_verify import canonicalize_portal_rows, verify_portal_dir

PORTAL_TEMPLATE = SKILL_ROOT / "assets" / "portal_template.html"


def build_portal(
    frozen_table: Path,
    out_dir: Path,
    study_id: str,
    title: str = "",
    zenodo_doi: str = "[ZENODO_DOI_PENDING]",
) -> dict[str, Any]:
    """Compile frozen Lane-1 table into a pure static portal and verify 100% SHA-256 & row parity."""
    src = safe_path(frozen_table)
    rows = read_records(src)
    lane_res = validate_lane_records(rows, target_lane="lane1_open_commercial")
    require(
        lane_res["ok"],
        f"ACC-03/ACC-08 BLOCKED: Track-P static portal forbids Lane 2/3/4 contamination ({lane_res['violations_count']} violation(s))",
    )

    canonical_rows = canonicalize_portal_rows(rows)
    canonical_sha = digest_json(canonical_rows)
    columns = sorted({k for r in canonical_rows for k in r.keys()})

    out = safe_path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    data_path = out / "portal_data.json"
    manifest_path = out / "portal_manifest.json"
    index_path = out / "index.html"

    data_payload = {
        "schema_version": 1,
        "study_id": study_id,
        "title": title or f"{study_id} — Verified Medical Evidence Portal (Lane 1)",
        "zenodo_doi": zenodo_doi,
        "row_count": len(canonical_rows),
        "canonical_rows_sha256": canonical_sha,
        "columns": columns,
        "rows": canonical_rows,
    }
    write_json(data_path, data_payload)

    require(PORTAL_TEMPLATE.is_file(), f"Missing portal template: {PORTAL_TEMPLATE}")
    html = PORTAL_TEMPLATE.read_text(encoding="utf-8")
    html = html.replace("__STUDY_TITLE__", data_payload["title"])
    html = html.replace("__STUDY_ID__", study_id)
    atomic_text(index_path, html)

    manifest_doc = {
        "schema_version": 1,
        "generated_at_utc": timestamp(),
        "study_id": study_id,
        "spdx_lane": "lane1_open_commercial",
        "zenodo_doi": zenodo_doi,
        "frozen_source_file": src.name,
        "frozen_source_sha256": sha256_file(src),
        "row_count": len(canonical_rows),
        "canonical_rows_sha256": canonical_sha,
        "portal_data_sha256": sha256_file(data_path),
        "index_html_sha256": sha256_file(index_path),
    }
    write_json(manifest_path, manifest_doc)

    check = verify_portal_dir(out, src)
    require(check["ok"], "Post-build self-verification failed")
    return {
        "ok": True,
        "portal_dir": str(out),
        "row_count": len(canonical_rows),
        "canonical_rows_sha256": canonical_sha,
        "manifest_path": str(manifest_path),
        "manifest_sha256": sha256_file(manifest_path),
    }


def verify_portal(portal_dir: Path, frozen_table: Path) -> dict[str, Any]:
    return verify_portal_dir(portal_dir, frozen_table)


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Track-P zero-drift static portal builder and verifier (ACC-08)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    pb = sub.add_parser("build", help="Build static portal from frozen Lane-1 table")
    pb.add_argument("--input", required=True)
    pb.add_argument("--out", required=True)
    pb.add_argument("--study-id", required=True)
    pb.add_argument("--title", default="")
    pb.add_argument("--zenodo-doi", default="[ZENODO_DOI_PENDING]")

    pv = sub.add_parser("verify", help="Verify portal_dist matches frozen Lane-1 table 100%")
    pv.add_argument("--portal-dir", required=True)
    pv.add_argument("--frozen-table", required=True)

    args = parser.parse_args(argv)
    try:
        if args.cmd == "build":
            res = build_portal(Path(args.input), Path(args.out), args.study_id, args.title, args.zenodo_doi)
        else:
            res = verify_portal(Path(args.portal_dir), Path(args.frozen_table))
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    except GateError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        return 2
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False, indent=2))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
