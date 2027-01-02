"""Manual Zenodo & optional static portal release packager (D012 — zero token storage)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
from typing import Any
import zipfile

from .common import atomic_text, read_records, require, safe_path, sha256_file, timestamp, write_json
from .lanes import validate_lane_records

FORBIDDEN_ENV_KEYS = (
    "ZENODO_TOKEN",
    "ZENODO_ACCESS_TOKEN",
    "ZENODO_API_KEY",
    "DEPLOY_PASSWORD",
    "SSH_PASSWORD",
    "SERVER_PASSWORD",
)

FORBIDDEN_FILE_NAMES = frozenset({
    ".env",
    "credentials.json",
    "secrets.json",
    "zenodo_token.txt",
    "id_rsa",
    "id_ed25519",
})

# Structured credential/secret leak guard (split literals so this module never self-triggers)
_SECRET_RES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private_key", re.compile(r"-----BEGIN " + r"(?:[A-Z0-9]+ )*PRIVATE KEY-----")),
    ("zenodo_token_kv", re.compile(r'(?i)(?:zenodo[_-]?(?:access[_-]?)?token|zenodo[_-]?api[_-]?key)\s*[:=]\s*["\']?[A-Za-z0-9_-]{12,}["\']?')),
    ("generic_api_secret_kv", re.compile(r'(?i)["\']?(?:api[_-]?key|access[_-]?token|client[_-]?secret|server[_-]?password|passwd)["\']?\s*[:=]\s*["\']([^"\'\r\n]{10,})["\']')),
    ("sk_token", re.compile(r"\bsk-" + r"(?:proj-|live-|ant-)?[A-Za-z0-9_-]{24,}\b")),
)
_SAFE_TOKEN_VALS = {"placeholder", "example", "redacted", "none", "false", "disabled", "zenodo_doi_pending"}


def scan_for_credentials(path: Path) -> list[dict[str, str]]:
    """Fail-closed credential/token leak scan over a file or directory (D012)."""
    p = safe_path(path)
    hits: list[dict[str, str]] = []
    targets = [p] if p.is_file() else sorted(f for f in p.rglob("*") if f.is_file())
    for fp in targets:
        name_low = fp.name.lower()
        if name_low in FORBIDDEN_FILE_NAMES or fp.suffix.lower() in {".pem", ".key", ".p12", ".pfx"}:
            hits.append({"file": str(fp), "reason": f"forbidden_secret_filename:{fp.name}"})
            continue
        raw = fp.read_bytes()
        if b"\x00" in raw[:4096]:
            continue
        text = raw.decode("utf-8", errors="replace")
        for label, rx in _SECRET_RES:
            for m in rx.finditer(text):
                grp = (m.group(1) if m.lastindex else m.group(0)).strip().lower()
                if grp in _SAFE_TOKEN_VALS or "[zenodo_doi_pending]" in grp:
                    continue
                hits.append({"file": str(fp), "reason": f"credential_pattern:{label}"})
                break
    return hits


def build_manual_release_bundle(
    study_id: str,
    frozen_lane1_path: Path,
    out_dir: Path,
    extra_files: list[Path] | None = None,
    portal_dir: Path | None = None,
    zenodo_doi: str = "[ZENODO_DOI_PENDING]",
    config_dict: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create a manual Zenodo/portal release zip with SHA-256 manifest and checklist (D012).

    Strictly refuses any Zenodo token, server password, or Lane 2/3/4 contamination.
    Never performs automatic network uploads; Owner manually uploads with their own account.
    """
    # 1. Fail-closed check: never accept credentials in config or explicit env keys
    if config_dict:
        for k in config_dict:
            k_up = str(k).upper()
            require(
                "ZENODO_TOKEN" not in k_up and "PASSWORD" not in k_up and "SECRET" not in k_up and "API_KEY" not in k_up,
                f"D012 BLOCKED: forbidden credential field {k!r} in study config (zero token/password storage policy)",
            )
    for env_k in FORBIDDEN_ENV_KEYS:
        require(
            not os.environ.get(env_k, "").strip(),
            f"D012 BLOCKED: forbidden credential environment variable {env_k!r} is set; unset it (manual Owner upload only)",
        )

    # 2. Enforce ACC-03 4-lane SPDX/DUA check on the frozen Lane 1 release table
    lane1_file = safe_path(frozen_lane1_path)
    rows = read_records(lane1_file)
    lane_res = validate_lane_records(rows, target_lane="lane1_open_commercial")
    require(
        lane_res["ok"],
        f"D012/ACC-03 BLOCKED: release table failed Lane 1 isolation with {lane_res['violations_count']} violation(s)",
    )

    out = safe_path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    # 3. Collect candidate files and scan every single file for accidental credentials
    staged: list[tuple[str, Path]] = [(f"data/{lane1_file.name}", lane1_file)]
    for ef in (extra_files or []):
        ep = safe_path(ef)
        require(ep.is_file(), f"Release extra file not found: {ep}")
        staged.append((f"artifacts/{ep.name}", ep))

    portal_files_count = 0
    if portal_dir is not None:
        pd = safe_path(portal_dir)
        require(pd.is_dir(), f"Portal directory not found: {pd}")
        for pf in sorted(f for f in pd.rglob("*") if f.is_file()):
            rel = pf.relative_to(pd).as_posix()
            staged.append((f"portal_dist/{rel}", pf))
            portal_files_count += 1

    for arcname, fp in staged:
        hits = scan_for_credentials(fp)
        require(not hits, f"D012 BLOCKED: credential/token pattern detected in {arcname}: {hits}")

    # 4. Compute SHA-256 manifest and build deterministic zip archive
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
        "schema_version": 1,
        "generated_at_utc": timestamp(),
        "study_id": study_id,
        "release_mode": "manual_owner_upload_only",
        "zenodo_doi": doi_val,
        "zenodo_doi_pending": doi_pending,
        "lane1_verified_rows": lane_res["total_rows"],
        "portal_included": portal_dir is not None,
        "portal_files_count": portal_files_count,
        "credential_scan_violations": 0,
        "files": files_manifest,
    }
    manifest_path = out / "RELEASE_MANIFEST.json"
    write_json(manifest_path, manifest_doc)

    checklist_lines = [
        f"# Manual Release & Pre-Submission Checklist — `{study_id}`",
        "",
        f"- **Generated At (UTC)**: `{manifest_doc['generated_at_utc']}`",
        f"- **Zenodo DOI Status**: `{doi_val}` (`pending={doi_pending}`)",
        f"- **Lane 1 Verified Rows**: `{lane_res['total_rows']}` (0 Lane 2/3/4 violations)",
        f"- **Credential/Token Leak Scan**: `0 violations` (zero token/password storage enforced)",
        "",
        "## Owner Manual Action Required Before Manuscript Submission (`D012`)",
        "1. Verify `RELEASE_MANIFEST.json` SHA-256 hashes match the frozen study report.",
        "2. Log into **your own Zenodo account** manually in a browser (NEVER store Zenodo tokens in repo/env/scripts) and upload `"
        f"{study_id}_release.zip`.",
        "3. Mint the Zenodo DOI and replace every `[ZENODO_DOI_PENDING]` placeholder in the manuscript Data Availability section, README, and cover letter before journal submission.",
    ]
    if portal_dir is not None:
        checklist_lines.append(
            "4. If hosting the optional Track-P static portal, upload `portal_dist/` manually to your static host and verify `portal_manifest.json` SHA-256 matches the frozen Lane 1 table."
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
        "credential_scan_violations": 0,
    }
