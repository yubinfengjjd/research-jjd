"""Four-lane SPDX/DUA license isolation (ACC-03) and D009/D010 closed-field gates."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .common import GateError, require, safe_path, to_bool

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


def validate_data_sources_d009(data_sources: list[dict[str, Any]]) -> dict[str, Any]:
    """Enforce D009: open no-registration sources preferred; credentialed/DUA cohorts require local authorized package."""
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
        if dua or lane == "lane3_restricted_or_dua":
            auth_path_raw = str(src.get("local_authorized_path", "")).strip()
            require(
                bool(auth_path_raw),
                f"D009 BLOCKED: credentialed/DUA source {sid!r} (lane={lane}, dua_required={dua}) "
                "requires an existing local_authorized_path under lane3_restricted_or_dua; "
                "never start without a local authorized package or attempt login-wall bypass.",
            )
            auth_path = safe_path(auth_path_raw)
            require(
                auth_path.exists(),
                f"D009 BLOCKED: local_authorized_path for {sid!r} does not exist on disk: {auth_path}",
            )
            local_auth_verified = str(auth_path)
        checked.append({
            "source_id": sid,
            "spdx_lane": lane,
            "spdx_license": spdx,
            "dua_required": dua,
            "local_authorized_path": local_auth_verified,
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
