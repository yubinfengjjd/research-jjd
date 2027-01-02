"""Zero-overlap split leakage audit (split_hash) and 3 anti-shortcut baselines + AD gate (ACC-06)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .common import digest_json, finite_float, read_records, require, safe_path

REQUIRED_ANTI_SHORTCUT_ROLES = (
    "fair_full_feature_tabular",
    "zero_feature_shortcut_prior",
    "submodule_ablation",
)

ALLOWED_SPLITS = frozenset({"train", "val", "test"})


def audit_split_manifest(
    manifest_path: Path,
    group_col: str = "group_id",
    split_col: str = "split",
    record_col: str = "record_id",
    time_col: str | None = None,
    enforce_temporal_order: bool = False,
) -> dict[str, Any]:
    """Verify zero entity/cluster/center/scaffold overlap across train/val/test and lock split_hash."""
    rows = read_records(safe_path(manifest_path))
    require(len(rows) > 0, "Split manifest is empty")

    by_split_groups: dict[str, set[str]] = {s: set() for s in ALLOWED_SPLITS}
    by_split_records: dict[str, set[str]] = {s: set() for s in ALLOWED_SPLITS}
    by_split_times: dict[str, list[float]] = {s: [] for s in ALLOWED_SPLITS}
    canonical_pairs: list[tuple[str, str, str]] = []

    for idx, row in enumerate(rows, 1):
        sp = str(row.get(split_col, "")).strip().lower()
        gid = str(row.get(group_col, "")).strip()
        rid = str(row.get(record_col, f"row_{idx}")).strip()
        require(sp in ALLOWED_SPLITS, f"Row {idx} invalid split={sp!r} (expected train/val/test)")
        require(bool(gid), f"Row {idx} missing non-empty group column {group_col!r}")
        by_split_groups[sp].add(gid)
        by_split_records[sp].add(rid)
        canonical_pairs.append((sp, gid, rid))
        if time_col:
            t_raw = row.get(time_col)
            require(t_raw is not None and str(t_raw).strip() != "", f"Row {idx} missing time_col={time_col!r}")
            by_split_times[sp].append(float(t_raw))

    require(len(by_split_groups["train"]) > 0, "Split manifest has 0 train groups")
    require(len(by_split_groups["val"]) > 0, "Split manifest has 0 val groups")
    require(len(by_split_groups["test"]) > 0, "Split manifest has 0 locked test groups")

    overlaps = {
        "train_val": sorted(by_split_groups["train"] & by_split_groups["val"]),
        "train_test": sorted(by_split_groups["train"] & by_split_groups["test"]),
        "val_test": sorted(by_split_groups["val"] & by_split_groups["test"]),
        "record_train_val": sorted(by_split_records["train"] & by_split_records["val"]),
        "record_train_test": sorted(by_split_records["train"] & by_split_records["test"]),
        "record_val_test": sorted(by_split_records["val"] & by_split_records["test"]),
    }
    leak_keys = {k: v for k, v in overlaps.items() if v}
    require(not leak_keys, f"SPLIT LEAKAGE DETECTED (zero-overlap violated): {leak_keys}")

    temporal_check = None
    if enforce_temporal_order or time_col:
        max_tr = max(by_split_times["train"])
        min_va = min(by_split_times["val"])
        max_va = max(by_split_times["val"])
        min_te = min(by_split_times["test"])
        require(
            max_tr <= min_va and max_va <= min_te,
            f"TEMPORAL LEAKAGE DETECTED: max(train)={max_tr}, min(val)={min_va}, max(val)={max_va}, min(test)={min_te}",
        )
        temporal_check = {"max_train": max_tr, "min_val": min_va, "max_val": max_va, "min_test": min_te}

    canonical_pairs.sort()
    split_hash = digest_json({
        "group_col": group_col,
        "split_col": split_col,
        "time_col": time_col,
        "pairs": canonical_pairs,
    })

    return {
        "ok": True,
        "split_hash": split_hash,
        "group_col": group_col,
        "total_rows": len(rows),
        "split_group_counts": {k: len(v) for k, v in by_split_groups.items()},
        "split_record_counts": {k: len(v) for k, v in by_split_records.items()},
        "temporal_check": temporal_check,
    }


def validate_anti_shortcut_baselines(
    val_runs: list[dict[str, Any]],
    primary_metric: str,
) -> dict[str, Any]:
    """Ensure all 3 anti-shortcut baseline roles and Applicability Domain (AD) stratified metrics are registered."""
    by_role: dict[str, dict[str, Any]] = {}
    proposed_runs: list[dict[str, Any]] = []
    ad_verified = False

    for run in val_runs:
        if run.get("status") != "completed":
            continue
        role = str(run.get("baseline_role", "")).strip()
        metrics = run.get("val_metrics", {})
        if not isinstance(metrics, dict) or primary_metric not in metrics:
            continue
        finite_float(metrics[primary_metric], f"run {run.get('run_id')} {primary_metric}")
        if role in REQUIRED_ANTI_SHORTCUT_ROLES:
            by_role[role] = run
        if role == "proposed" or run.get("entry") == "proposed":
            proposed_runs.append(run)
        ad_bins = run.get("ad_metrics")
        if isinstance(ad_bins, dict) and "in_domain" in ad_bins and "boundary_or_ood" in ad_bins:
            finite_float(ad_bins["in_domain"], "ad_metrics.in_domain")
            finite_float(ad_bins["boundary_or_ood"], "ad_metrics.boundary_or_ood")
            ad_verified = True

    missing_roles = [r for r in REQUIRED_ANTI_SHORTCUT_ROLES if r not in by_role]
    require(
        not missing_roles,
        f"Missing required anti-shortcut baseline validation runs: {missing_roles} "
        f"(all 3 required: {list(REQUIRED_ANTI_SHORTCUT_ROLES)})",
    )
    require(
        ad_verified,
        "Missing Applicability Domain (AD) stratified validation metrics ('ad_metrics': {'in_domain': ..., 'boundary_or_ood': ...})",
    )

    shortcut_val = float(by_role["zero_feature_shortcut_prior"]["val_metrics"][primary_metric])
    tabular_val = float(by_role["fair_full_feature_tabular"]["val_metrics"][primary_metric])
    ablation_val = float(by_role["submodule_ablation"]["val_metrics"][primary_metric])

    return {
        "ok": True,
        "primary_metric": primary_metric,
        "registered_roles": {
            r: {
                "run_id": by_role[r]["run_id"],
                "entry": by_role[r]["entry"],
                "metric": float(by_role[r]["val_metrics"][primary_metric]),
            }
            for r in REQUIRED_ANTI_SHORTCUT_ROLES
        },
        "proposed_run_ids": [r["run_id"] for r in proposed_runs],
        "ad_stratification_verified": True,
        "shortcut_vs_tabular_gap": round(tabular_val - shortcut_val, 6),
        "ablation_val_metric": round(ablation_val, 6),
    }
