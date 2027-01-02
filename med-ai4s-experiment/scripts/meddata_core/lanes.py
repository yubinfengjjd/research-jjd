"""Four-lane SPDX/DUA license isolation (ACC-03) and D009/D010 closed-field gates."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .common import GateError, read_json, require, safe_path, sha256_file, to_bool

ALLOWED_LANES = frozenset({
    "lane1_open_commercial",
    "lane2_sharealike",
    "lane3_restricted_or_dua",
    "lane4_quarantine_and_errata",
})

LANE1_ALLOWED_SPDX = frozenset({
    "CC0-1.0",
    "CC-BY-4.0",
    "CC-BY-3.0",
    "MIT",
    "Apache-2.0",
    "BSD-3-Clause",
    "BSD-2-Clause",
    "Public-Domain",
    "US-Public-Domain",
})

FORBIDDEN_LANE1_LICENSE_TOKENS = (
    "CC-BY-NC",
    "CC-BY-SA",
    "GPL",
    "AGPL",
    "LGPL",
    "DUA",
    "PHYSIONET",
    "RESTRICTED",
    "NON-COMMERCIAL",
    "PROPRIETARY",
    "QUARANTINE",
    "MIMIC",
    "EICU",
    "SEER-DUA",
)

FORBIDDEN_LANE1_STATUSES = frozenset({
    "quarantined",
    "tombstone",
    "unverified",
    "retracted",
    "rejected",
    "errata",
})

ALLOWED_LOCAL_MODEL_PROVIDERS = frozenset({
    "local_open_weights",
    "colab_open_weights",
    "local_tabular_graph",
    "deterministic_rules_only",
})

PAID_EXTERNAL_PROVIDER_TOKENS = (
    "openai",
    "anthropic",
    "claude_api",
    "gemini_api",
    "gemini_paid",
    "vertex_paid",
    "deepseek_api",
    "azure_openai",
    "bedrock",
    "paid_api",
    "commercial_api",
)

PRESET_CREDENTIALED_SOURCE_IDS = frozenset({
    "MIMIC-III",
    "MIMIC-IV",
    "MIMIC-IV-ED",
    "eICU",
    "SEER",
})

DEFAULT_MEDDATA_HUB = Path(os.environ.get("MEDDATA_HUB_ROOT") or (Path.home() / "MedData_Database"))


def _parse_dataset_card(card_path: Path) -> dict[str, Any]:
    """Parse structured DATASET_CARD.yaml (uses PyYAML when installed, strict JSON/YAML subset fallback)."""
    raw = card_path.read_text(encoding="utf-8-sig")
    try:
        import yaml
        doc = yaml.safe_load(raw)
        require(isinstance(doc, dict), f"DATASET_CARD.yaml must parse to a mapping: {card_path}")
        return doc
    except ImportError:
        pass
    # Pure-stdlib fallback: supports JSON-subset YAML and simple key/list YAML
    stripped = raw.strip()
    if stripped.startswith("{"):
        doc = json.loads(stripped)
        require(isinstance(doc, dict), f"DATASET_CARD.yaml must be a mapping: {card_path}")
        return doc
    result: dict[str, Any] = {}
    current_list_key: str | None = None
    current_item: dict[str, Any] | None = None
    for raw_line in raw.splitlines():
        line = raw_line.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        s = line.strip()
        if indent == 0 and ":" in s:
            current_list_key = None
            current_item = None
            k, v = s.split(":", 1)
            k = k.strip()
            v = v.strip()
            if not v:
                result[k] = []
                current_list_key = k
            elif v.startswith("[") or v.startswith("{"):
                result[k] = json.loads(v)
            else:
                result[k] = v.strip("\"'")
        elif current_list_key is not None and s.startswith("- "):
            rest = s[2:].strip()
            if ":" in rest:
                k, v = rest.split(":", 1)
                current_item = {k.strip(): v.strip().strip("\"'")}
                result[current_list_key].append(current_item)
            else:
                current_item = None
                result[current_list_key].append(rest.strip("\"'"))
        elif current_item is not None and ":" in s:
            k, v = s.split(":", 1)
            current_item[k.strip()] = v.strip().strip("\"'")
    return result


def _is_hex64(value: str) -> bool:
    return len(value) == 64 and all(c in "0123456789abcdefABCDEF" for c in value)


def _check_registry_lane3_membership(source_id: str, hub_root: Path | None) -> dict[str, Any]:
    """Verify source_id is registered in REGISTRY.json lane3 (or matches preset credentialed IDs when hub_root omitted)."""
    explicit_hub = hub_root is not None
    reg_path = (safe_path(hub_root) / "REGISTRY.json") if explicit_hub else (DEFAULT_MEDDATA_HUB / "REGISTRY.json")
    if explicit_hub:
        require(reg_path.is_file(), f"D009 BLOCKED: hub REGISTRY.json not found at {reg_path}")
    if reg_path.is_file():
        reg = read_json(reg_path)
        datasets = reg.get("datasets") or []
        matched = [
            d for d in datasets
            if isinstance(d, dict)
            and str(d.get("dataset_id") or d.get("source_id") or "").strip() == source_id
            and str(d.get("spdx_lane") or d.get("lane") or "").strip() == "lane3_restricted_or_dua"
        ]
        if matched:
            return {"registry_path": str(reg_path), "matched_in_registry": True, "preset_match": False}
        if explicit_hub:
            raise GateError(
                f"D009 BLOCKED: credentialed source {source_id!r} is NOT registered as lane3_restricted_or_dua in {reg_path}"
            )
    if source_id in PRESET_CREDENTIALED_SOURCE_IDS:
        return {"registry_path": str(reg_path) if reg_path.is_file() else None, "matched_in_registry": False, "preset_match": True}
    raise GateError(
        f"D009 BLOCKED: credentialed source {source_id!r} is neither registered in REGISTRY.json lane3 "
        f"nor a known preset credentialed cohort ({sorted(PRESET_CREDENTIALED_SOURCE_IDS)})"
    )


def _verify_lane3_local_package(source_id: str, auth_path: Path) -> dict[str, Any]:
    """Enforce non-empty local authorized package with matching DATASET_CARD.yaml and verified physical file SHA-256."""
    require(auth_path.is_dir(), f"D009 BLOCKED: local_authorized_path for {source_id!r} must be an existing directory: {auth_path}")
    card_path = auth_path / "DATASET_CARD.yaml"
    require(
        card_path.is_file(),
        f"D009 BLOCKED: local_authorized_path for {source_id!r} missing required structured DATASET_CARD.yaml: {card_path}",
    )
    card = _parse_dataset_card(card_path)
    card_id = str(card.get("dataset_id") or card.get("source_id") or "").strip()
    card_lane = str(card.get("spdx_lane") or card.get("lane") or "").strip()
    require(
        card_id == source_id,
        f"D009 BLOCKED: DATASET_CARD.yaml dataset_id={card_id!r} does not match requested source_id={source_id!r}",
    )
    require(
        card_lane == "lane3_restricted_or_dua",
        f"D009 BLOCKED: DATASET_CARD.yaml spdx_lane={card_lane!r} must be 'lane3_restricted_or_dua' for {source_id!r}",
    )

    files_spec = card.get("files") if card.get("files") is not None else card.get("data_files")
    require(
        isinstance(files_spec, list) and len(files_spec) > 0,
        f"D009 BLOCKED: DATASET_CARD.yaml for {source_id!r} must declare a non-empty 'files' list with relative path and sha256",
    )
    verified_files: list[dict[str, Any]] = []
    for idx, item in enumerate(files_spec):
        require(isinstance(item, dict), f"D009 BLOCKED: DATASET_CARD.yaml files[{idx}] must be an object {{path, sha256}}")
        rel = str(item.get("path", "")).strip()
        exp_sha = str(item.get("sha256", "")).strip()
        require(bool(rel) and not Path(rel).is_absolute(),
                f"D009 BLOCKED: DATASET_CARD.yaml files[{idx}].path must be a non-empty relative path")
        require(_is_hex64(exp_sha),
                f"D009 BLOCKED: DATASET_CARD.yaml files[{idx}].sha256 must be a valid 64-hex SHA-256 digest")
        fp = (auth_path / rel).resolve()
        require(fp.is_relative_to(auth_path.resolve()),
                f"D009 BLOCKED: DATASET_CARD.yaml files[{idx}].path escapes authorized dir: {rel!r}")
        require(fp.is_file(), f"D009 BLOCKED: declared lane3 data file missing on disk: {fp}")
        size = fp.stat().st_size
        require(size > 0, f"D009 BLOCKED: declared lane3 data file is 0 bytes: {fp}")
        actual_sha = sha256_file(fp)
        require(
            actual_sha.lower() == exp_sha.lower(),
            f"D009 BLOCKED: SHA-256 mismatch for {rel!r} (expected {exp_sha}, got {actual_sha})",
        )
        verified_files.append({"path": rel, "size_bytes": size, "sha256": actual_sha})

    return {
        "card_path": str(card_path),
        "card_sha256": sha256_file(card_path),
        "verified_files_count": len(verified_files),
        "verified_files": verified_files,
    }


def validate_paid_api_policy_d010(config: dict[str, Any]) -> dict[str, Any]:
    """Enforce D010: zero extra pay-per-use commercial LLM APIs without structured owner override."""
    require("allow_paid_external_api" in config and isinstance(config["allow_paid_external_api"], bool),
            "D010: study-config.json must declare boolean 'allow_paid_external_api' (default false)")
    allow_paid = config["allow_paid_external_api"]
    provider = str(config.get("model_provider", "")).strip()
    require(bool(provider), "D010: study-config.json must declare non-empty 'model_provider'")
    provider_low = provider.lower()
    is_paid_provider = (
        provider not in ALLOWED_LOCAL_MODEL_PROVIDERS
        or any(tok in provider_low for tok in PAID_EXTERNAL_PROVIDER_TOKENS)
    )

    override = config.get("owner_paid_api_override_approval")
    has_valid_override = (
        isinstance(override, dict)
        and str(override.get("approved_by", "")).strip() == "Owner"
        and bool(str(override.get("approval_event_id", "")).strip())
        and bool(str(override.get("scope", "")).strip())
    )

    if allow_paid or is_paid_provider:
        require(
            has_valid_override,
            f"D010 BLOCKED: allow_paid_external_api={allow_paid!r}, model_provider={provider!r} "
            "violates zero-paid-external-API policy without structured owner_paid_api_override_approval "
            "(approved_by='Owner', approval_event_id, scope).",
        )
    return {
        "allow_paid_external_api": allow_paid,
        "model_provider": provider,
        "owner_override_used": bool(has_valid_override and (allow_paid or is_paid_provider)),
        "passed": True,
    }


def validate_data_sources_d009(
    data_sources: list[dict[str, Any]],
    hub_root: Path | None = None,
) -> dict[str, Any]:
    """Enforce D009: open no-registration sources preferred; credentialed/DUA cohorts require
    REGISTRY.json membership + matching DATASET_CARD.yaml + non-empty SHA-256-verified data files."""
    require(isinstance(data_sources, list) and len(data_sources) > 0,
            "D009: study-config.json must declare non-empty 'data_sources' list")
    checked = []
    for idx, src in enumerate(data_sources):
        require(isinstance(src, dict), f"data_sources[{idx}] must be an object")
        sid = str(src.get("source_id", "")).strip()
        lane = str(src.get("spdx_lane", "")).strip()
        spdx = str(src.get("spdx_license", "")).strip()
        dua = to_bool(src.get("dua_required", False))
        require(bool(sid), f"data_sources[{idx}] missing source_id")
        require(lane in ALLOWED_LANES, f"data_sources[{idx}] ({sid}) invalid spdx_lane={lane!r}")
        require(lane != "lane4_quarantine_and_errata",
                f"data_sources[{idx}] ({sid}) cannot declare lane4_quarantine_and_errata as an active input source")
        require(bool(spdx), f"data_sources[{idx}] ({sid}) missing spdx_license")

        local_auth_verified = None
        lane3_receipt = None
        if dua or lane == "lane3_restricted_or_dua":
            auth_path_raw = str(src.get("local_authorized_path", "")).strip()
            require(
                bool(auth_path_raw),
                f"D009 BLOCKED: credentialed/DUA source {sid!r} (lane={lane}, dua_required={dua}) "
                "requires an existing local_authorized_path under lane3_restricted_or_dua; "
                "never start without a local authorized package or attempt login-wall bypass.",
            )
            auth_path = safe_path(auth_path_raw)
            reg_info = _check_registry_lane3_membership(sid, hub_root)
            pkg_info = _verify_lane3_local_package(sid, auth_path)
            local_auth_verified = str(auth_path)
            lane3_receipt = {**reg_info, **pkg_info}
        checked.append({
            "source_id": sid,
            "spdx_lane": lane,
            "spdx_license": spdx,
            "dua_required": dua,
            "local_authorized_path": local_auth_verified,
            "lane3_verification": lane3_receipt,
        })
    return {"checked_sources": checked, "count": len(checked), "passed": True}


def validate_lane_records(
    records: list[dict[str, Any]],
    target_lane: str = "lane1_open_commercial",
) -> dict[str, Any]:
    """Audit records for four-lane SPDX/DUA contamination (ACC-03)."""
    require(target_lane in ALLOWED_LANES, f"Invalid target_lane: {target_lane}")
    require(len(records) > 0, "Cannot validate empty record set")
    violations: list[dict[str, Any]] = []
    lane_counts: dict[str, int] = {}

    for idx, row in enumerate(records, 1):
        rec_id = str(row.get("record_id") or row.get("curated_record_id") or f"row_{idx}").strip()
        lane = str(row.get("spdx_lane", "")).strip()
        spdx = str(row.get("spdx_license", "")).strip()
        dua = to_bool(row.get("dua_required", False))
        status = str(row.get("status", "verified")).strip().lower()
        lane_counts[lane or "<missing>"] = lane_counts.get(lane or "<missing>", 0) + 1

        reasons: list[str] = []
        if lane not in ALLOWED_LANES:
            reasons.append(f"invalid_lane:{lane!r}")
        if status in FORBIDDEN_LANE1_STATUSES:
            reasons.append(f"forbidden_status:{status}")

        if target_lane == "lane1_open_commercial":
            if lane != "lane1_open_commercial":
                reasons.append(f"cross_lane_contamination:{lane}")
            if dua:
                reasons.append("dua_required_true_in_lane1")
            spdx_up = spdx.upper()
            if not spdx:
                reasons.append("missing_spdx_license")
            elif any(tok in spdx_up for tok in FORBIDDEN_LANE1_LICENSE_TOKENS):
                reasons.append(f"forbidden_license_token:{spdx}")
            elif spdx not in LANE1_ALLOWED_SPDX:
                reasons.append(f"unapproved_lane1_spdx:{spdx}")
        elif target_lane == "lane2_sharealike":
            if lane not in {"lane1_open_commercial", "lane2_sharealike"}:
                reasons.append(f"cross_lane_contamination:{lane}")
            if dua:
                reasons.append("dua_required_true_in_lane2")

        if reasons:
            violations.append({
                "row_index": idx,
                "record_id": rec_id,
                "source_dataset": str(row.get("source_dataset", "")),
                "spdx_lane": lane,
                "spdx_license": spdx,
                "dua_required": dua,
                "status": status,
                "reasons": reasons,
            })

    return {
        "ok": len(violations) == 0,
        "target_lane": target_lane,
        "total_rows": len(records),
        "lane_counts": lane_counts,
        "violations_count": len(violations),
        "violations": violations,
    }
