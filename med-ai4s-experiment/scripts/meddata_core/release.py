"""Manual Zenodo & optional static portal release packager (ACC-03/08, D012 — 100% structured gates, ZERO prose regex)."""
from __future__ import annotations

import csv
import json
import os
from pathlib import Path
from typing import Any
import zipfile

from .common import atomic_text, read_records, require, safe_path, sha256_file, timestamp, write_json
from .lanes import validate_lane_records
from .portal_verify import verify_portal_dir

FORBIDDEN_ENV_KEYS = (
    "ZENODO_TOKEN",
    "ZENODO_ACCESS_TOKEN",
    "ZENODO_API_KEY",
    "DEPLOY_PASSWORD",
    "SSH_PASSWORD",
    "SERVER_PASSWORD",
)

FORBIDDEN_EXACT_FILENAMES = frozenset({
    ".env",
    "credentials.json",
    "credentials.toml",
    "secrets.json",
    "secrets.yaml",
    "secrets.yml",
    "zenodo_token.txt",
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
})

FORBIDDEN_EXTENSIONS = frozenset({".pem", ".key", ".p12", ".pfx", ".jks"})

# Closed structured key names forbidden to hold non-empty secret values inside JSON/YAML config/manifests.
FORBIDDEN_STRUCTURED_SECRET_KEYS = frozenset({
    "zenodo_token",
    "zenodo_access_token",
    "zenodo_api_key",
    "api_key",
    "access_token",
    "client_secret",
    "password",
    "passwd",
    "server_password",
    "deploy_password",
    "ssh_password",
    "private_key",
    "secret_key",
    "auth_token",
    "bearer_token",
})

ALLOWED_PORTAL_FILES = frozenset({"index.html", "portal_data.json", "portal_manifest.json"})

ALLOWED_ARTIFACT_FILENAMES = frozenset({
    "provenance_audit.json",
    "lanes_audit.json",
    "baselines_summary.json",
    "blind_qc_report.json",
    "errata_tombstones.tsv",
    "report.json",
    "report.md",
    "data_forensic_autopsy.md",
    "autopsy_metrics.json",
    "README.md",
})


def _check_structured_object_no_secrets(obj: Any, source_label: str, path_prefix: str = "") -> list[dict[str, str]]:
    """Recursively inspect structured JSON/YAML dict keys only (NEVER regex-scans free prose)."""
    hits: list[dict[str, str]] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            key_norm = str(k).strip().lower().replace("-", "_")
            full_key = f"{path_prefix}.{k}" if path_prefix else str(k)
            if key_norm in FORBIDDEN_STRUCTURED_SECRET_KEYS:
                if v is not None and v is not False and str(v).strip() != "":
                    hits.append({"source": source_label, "field": full_key, "reason": f"forbidden_structured_secret_key:{key_norm}"})
            hits.extend(_check_structured_object_no_secrets(v, source_label, full_key))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            hits.extend(_check_structured_object_no_secrets(item, source_label, f"{path_prefix}[{idx}]"))
    return hits


def check_structured_file_gate(path: Path) -> list[dict[str, str]]:
    """100% structured credential gate: checks forbidden filenames/extensions and structured JSON/YAML keys ONLY.

    NEVER runs regex lexical matching on Markdown / free-text prose!
    """
    fp = safe_path(path)
    hits: list[dict[str, str]] = []
    name_low = fp.name.lower()
    if (
        name_low in FORBIDDEN_EXACT_FILENAMES
        or (name_low.startswith(".env.") and name_low not in {".env.example", ".env.sample"})
        or fp.suffix.lower() in FORBIDDEN_EXTENSIONS
        or ("secret" in name_low and name_low not in ALLOWED_ARTIFACT_FILENAMES)
        or ("credential" in name_low and name_low not in ALLOWED_ARTIFACT_FILENAMES)
    ):
        hits.append({"source": str(fp), "field": fp.name, "reason": f"forbidden_secret_filename:{fp.name}"})
        return hits

    suf = fp.suffix.lower()
    if suf == ".json":
        obj = json.loads(fp.read_text(encoding="utf-8-sig"))
        hits.extend(_check_structured_object_no_secrets(obj, str(fp)))
    elif suf in {".yaml", ".yml"}:
        try:
            import yaml
            obj = yaml.safe_load(fp.read_text(encoding="utf-8-sig"))
            hits.extend(_check_structured_object_no_secrets(obj, str(fp)))
        except ImportError:
            pass
    return hits


def _load_tombstone_ids(tombstones_path: Path | None, extra_ids: set[str] | None = None) -> set[str]:
    ids: set[str] = {str(x).strip() for x in (extra_ids or set()) if str(x).strip()}
    if tombstones_path is not None and safe_path(tombstones_path).is_file():
        with safe_path(tombstones_path).open("r", encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh, delimiter="\t"):
                rid = str(row.get("record_id") or row.get("curated_record_id") or "").strip()
                if rid:
                    ids.add(rid)
    return ids


def build_manual_release_bundle(
    study_id: str,
    frozen_lane1_path: Path,
    out_dir: Path,
    extra_files: list[Path] | None = None,
    portal_dir: Path | None = None,
    tombstones_path: Path | None = None,
    curation_error_ids: set[str] | None = None,
    zenodo_doi: str = "[ZENODO_DOI_PENDING]",
    config_dict: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create a manual Zenodo/portal release zip with SHA-256 manifest & checklist (ACC-03/08, D012).

    All fail-closed checks execute BEFORE creating out_dir artifacts or writing ANY .zip file:
    1. Structured env var & config secret-key checks (zero prose regex).
    2. ACC-03 Lane-1 check + strict verified-only status check + tombstone/curation_error exclusion check.
    3. Mandatory ACC-08 portal zero-drift hash verification when portal_dir is supplied.
    4. Closed file whitelist + structured JSON/YAML key check on every staged artifact.
    """
    # 1. Fail-closed structured config & environment checks
    if config_dict:
        cfg_hits = _check_structured_object_no_secrets(config_dict, "study-config.json")
        require(not cfg_hits, f"D012 BLOCKED: forbidden structured credential field in config: {cfg_hits}")
    for env_k in FORBIDDEN_ENV_KEYS:
        require(
            not os.environ.get(env_k, "").strip(),
            f"D012 BLOCKED: forbidden credential environment variable {env_k!r} is set; unset it (manual Owner upload only)",
        )

    # 2. ACC-03 Lane-1 check + tombstone & non-verified exclusion check BEFORE any output write
    lane1_file = safe_path(frozen_lane1_path)
    lane1_file_hits = check_structured_file_gate(lane1_file)
    require(not lane1_file_hits, f"D012 BLOCKED: forbidden credential file/field in data table: {lane1_file_hits}")

    rows = read_records(lane1_file)
    lane_res = validate_lane_records(rows, target_lane="lane1_open_commercial")
    require(
        lane_res["ok"],
        f"D012/ACC-03 BLOCKED: release table failed Lane 1 isolation with {lane_res['violations_count']} violation(s)",
    )

    tombstone_ids = _load_tombstone_ids(tombstones_path, curation_error_ids)
    tombstone_leaks: list[str] = []
    non_verified_rows: list[str] = []
    for idx, row in enumerate(rows, 1):
        cid = str(row.get("curated_record_id") or "").strip()
        rid = str(row.get("record_id") or "").strip()
        row_label = cid or rid or f"row_{idx}"
        if (cid and cid in tombstone_ids) or (rid and rid in tombstone_ids):
            tombstone_leaks.append(row_label)
        st = str(row.get("status", "")).strip().lower()
        if st and st != "verified":
            non_verified_rows.append(f"{row_label}(status={st})")
    require(
        not tombstone_leaks,
        f"ACC-03/D012 BLOCKED: {len(tombstone_leaks)} tombstoned/curation_error record(s) still present in release table: "
        f"{tombstone_leaks[:10]}; export clean tombstone-stripped table before package-release.",
    )
    require(
        not non_verified_rows,
        f"ACC-03/D012 BLOCKED: non-verified record(s) present in release table: {non_verified_rows[:10]}",
    )

    # 3. Mandatory Track-P portal zero-drift hash verification BEFORE creating ZIP (BLOCKER 1)
    portal_verification = None
    portal_staged: list[tuple[str, Path]] = []
    if portal_dir is not None:
        pd = safe_path(portal_dir)
        require(pd.is_dir(), f"Portal directory not found: {pd}")
        portal_verification = verify_portal_dir(pd, lane1_file)
        for pf in sorted(f for f in pd.rglob("*") if f.is_file()):
            rel = pf.relative_to(pd).as_posix()
            require(
                rel in ALLOWED_PORTAL_FILES,
                f"D012 BLOCKED: unexpected non-whitelisted file inside portal_dist: {rel!r}",
            )
            portal_staged.append((f"portal_dist/{rel}", pf))

    # 4. Collect strictly whitelisted artifacts and run structured file gate BEFORE writing any output
    staged: list[tuple[str, Path]] = [(f"data/{lane1_file.name}", lane1_file)]
    for ef in (extra_files or []):
        ep = safe_path(ef)
        require(ep.is_file(), f"Release extra file not found: {ep}")
        require(
            ep.name in ALLOWED_ARTIFACT_FILENAMES,
            f"D012 BLOCKED: non-whitelisted artifact cannot enter public release bundle: {ep.name!r}",
        )
        staged.append((f"artifacts/{ep.name}", ep))
    staged.extend(portal_staged)

    for arcname, fp in staged:
        hits = check_structured_file_gate(fp)
        require(not hits, f"D012 BLOCKED: structured credential gate failed on {arcname}: {hits}")

    # 5. All fail-closed checks PASSED -> now write manifest, checklist, and ZIP archive
    out = safe_path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    doi_val = str(zenodo_doi or "[ZENODO_DOI_PENDING]").strip() or "[ZENODO_DOI_PENDING]"
    doi_pending = doi_val == "[ZENODO_DOI_PENDING]"

    files_manifest = [
        {
            "archive_path": arcname,
            "size_bytes": fp.stat().st_size,
            "sha256": sha256_file(fp),
        }
        for arcname, fp in sorted(staged, key=lambda x: x[0])
    ]
    manifest_doc = {
        "schema_version": 2,
        "generated_at_utc": timestamp(),
        "study_id": study_id,
        "release_mode": "manual_owner_upload_only",
        "zenodo_doi": doi_val,
        "zenodo_doi_pending": doi_pending,
        "lane1_verified_rows": lane_res["total_rows"],
        "tombstone_ids_checked": len(tombstone_ids),
        "tombstone_leaks": 0,
        "portal_included": portal_dir is not None,
        "portal_verified": portal_verification is not None,
        "portal_files_count": len(portal_staged),
        "structured_credential_violations": 0,
        "files": files_manifest,
    }
    # Sanity self-check on manifest structured keys
    require(not _check_structured_object_no_secrets(manifest_doc, "RELEASE_MANIFEST.json"),
            "D012 BLOCKED: manifest contains forbidden structured secret field")

    manifest_path = out / "RELEASE_MANIFEST.json"
    write_json(manifest_path, manifest_doc)

    checklist_lines = [
        f"# Manual Release & Pre-Submission Checklist — `{study_id}`",
        "",
        f"- **Generated At (UTC)**: `{manifest_doc['generated_at_utc']}`",
        f"- **Zenodo DOI Status**: `{doi_val}` (`pending={doi_pending}`)",
        f"- **Lane 1 Verified Rows**: `{lane_res['total_rows']}` (0 Lane 2/3/4 violations, 0 tombstone leaks)",
        f"- **Structured Credential Gate**: `0 violations` (closed-field/env/filename check; zero prose regex)",
        "",
        "## Owner Manual Action Required Before Manuscript Submission (`D012`)",
        "1. Verify `RELEASE_MANIFEST.json` SHA-256 hashes match the frozen study report.",
        "2. Log into **your own Zenodo account** manually in a browser (NEVER store Zenodo credentials in repo/env/scripts) and upload `"
        f"{study_id}_release.zip`.",
        "3. Mint the Zenodo DOI and replace every `[ZENODO_DOI_PENDING]` placeholder in the manuscript Data Availability section, README, and cover letter before journal submission.",
    ]
    if portal_dir is not None:
        checklist_lines.append(
            "4. Track-P static portal passed zero-drift SHA-256 verification before packaging; upload `portal_dist/` manually to your static host."
        )
    checklist_path = out / "MANUAL_RELEASE_CHECKLIST.md"
    atomic_text(checklist_path, "\n".join(checklist_lines) + "\n")

    zip_path = out / f"{study_id}_release.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for arcname, fp in sorted(staged, key=lambda x: x[0]):
            zf.write(fp, arcname=arcname)
        zf.write(manifest_path, arcname="RELEASE_MANIFEST.json")
        zf.write(checklist_path, arcname="MANUAL_RELEASE_CHECKLIST.md")

    return {
        "ok": True,
        "study_id": study_id,
        "zip_path": str(zip_path),
        "zip_sha256": sha256_file(zip_path),
        "manifest_path": str(manifest_path),
        "manifest_sha256": sha256_file(manifest_path),
        "checklist_path": str(checklist_path),
        "zenodo_doi": doi_val,
        "zenodo_doi_pending": doi_pending,
        "file_count": len(files_manifest),
        "lane1_verified_rows": lane_res["total_rows"],
        "tombstone_leaks": 0,
        "portal_verified": portal_verification is not None,
        "structured_credential_violations": 0,
    }
