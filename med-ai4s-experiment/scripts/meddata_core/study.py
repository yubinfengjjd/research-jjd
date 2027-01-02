"""State machine for med-ai4s-experiment controller (strictly structured gates, zero prose regex)."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from typing import Any

from .autopsy import validate_forensic_autopsy
from .blind_qc_stats import (
    VERDICT_CHOICES,
    compute_blind_qc_report,
    export_rater2_blind_pack,
    stratified_sample,
    write_errata_tombstones,
)
from .release import build_manual_release_bundle
from .common import (
    GateError,
    atomic_text,
    digest_json,
    finite_float,
    read_json,
    read_records,
    require,
    safe_path,
    sha256_file,
    study_lock,
    timestamp,
    write_json,
)
from .lanes import (
    validate_data_sources_d009,
    validate_lane_records,
    validate_paid_api_policy_d010,
)
from .provenance import verify_records_provenance
from .splits_and_baselines import audit_split_manifest, validate_anti_shortcut_baselines


def _state_path(root: Path) -> Path:
    return safe_path(root) / "state.json"


def _config_path(root: Path) -> Path:
    return safe_path(root) / "config.json"


def _load_state_ro(root: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    sp = _state_path(root)
    cp = _config_path(root)
    require(sp.is_file() and cp.is_file(), f"Managed study not initialized at {root} (missing state.json/config.json)")
    return read_json(cp), read_json(sp)


def _compute_code_digest(root: Path, config: dict[str, Any]) -> str:
    tracked = config.get("tracked_code_files", [])
    items: list[tuple[str, str]] = []
    for rel in sorted(tracked):
        p = (safe_path(root) / rel).resolve()
        if p.is_file():
            items.append((str(rel), sha256_file(p)))
        else:
            items.append((str(rel), "MISSING"))
    return digest_json(items)


def _file_sha_if_exists(path_str: str | None) -> str | None:
    if not path_str:
        return None
    p = Path(path_str)
    return sha256_file(p) if p.is_file() else "MISSING"


def snapshot(root: Path) -> dict[str, Any]:
    """100% strictly read-only execution identity snapshot (ZERO writes, ZERO lock files created)."""
    r = safe_path(root)
    config, state = _load_state_ro(r)
    cfg_sha = sha256_file(_config_path(r))
    code_sha = _compute_code_digest(r, config)
    val_run_ids = sorted(
        run["run_id"]
        for run in state.get("val_runs", [])
        if run.get("status") == "completed"
    )
    prov = state.get("provenance") or {}
    autopsy = state.get("autopsy") or {}
    lanes = state.get("lanes") or {}
    bqc = state.get("blind_qc") or {}
    base = state.get("baselines") or {}
    split = state.get("split_audit") or {}

    identity = {
        "study_id": config["study_id"],
        "track": config.get("track", "D"),
        "route_id": state.get("route_id", "route_v1"),
        "route_revision": int(state.get("route_revision", 1)),
        "config_sha256": cfg_sha,
        "code_sha256": code_sha,
        "split_hash": split.get("split_hash"),
        "provenance_sha256": _file_sha_if_exists(prov.get("canonical_path")),
        "autopsy_md_sha256": _file_sha_if_exists(autopsy.get("autopsy_md")),
        "autopsy_metrics_sha256": _file_sha_if_exists(autopsy.get("autopsy_metrics_json")),
        "lanes_report_sha256": _file_sha_if_exists(lanes.get("report_path")),
        "blind_qc_report_sha256": _file_sha_if_exists(bqc.get("report_path")),
        "blind_qc_signed_count": bqc.get("signed_count", 0),
        "blind_qc_meets_min": bool(bqc.get("meets_min_samples", False)),
        "baselines_sha256": _file_sha_if_exists(base.get("summary_path")),
        "val_run_ids": val_run_ids,
    }
    snap_digest = digest_json(identity)
    return {
        "ok": True,
        "read_only": True,
        "status": state["status"],
        "test_looks": int(state["test_looks"]),
        "snapshot_digest": snap_digest,
        **identity,
    }


def status(root: Path) -> dict[str, Any]:
    """Read-only concise study status summary."""
    r = safe_path(root)
    config, state = _load_state_ro(r)
    snap = snapshot(r)
    return {
        "ok": True,
        "study_id": config["study_id"],
        "track": config.get("track", "D"),
        "status": state["status"],
        "test_looks": int(state["test_looks"]),
        "allow_paid_external_api": config["allow_paid_external_api"],
        "model_provider": config["model_provider"],
        "gates": {
            "d009_sources_passed": bool((state.get("d009") or {}).get("passed")),
            "d010_api_policy_passed": bool((state.get("d010") or {}).get("passed")),
            "provenance_verified": bool((state.get("provenance") or {}).get("ok")),
            "autopsy_registered": bool((state.get("autopsy") or {}).get("ok")),
            "lanes_passed": bool((state.get("lanes") or {}).get("ok")),
            "split_locked": bool((state.get("split_audit") or {}).get("ok")),
            "baselines_passed": bool((state.get("baselines") or {}).get("ok")),
            "blind_qc_signed_count": (state.get("blind_qc") or {}).get("signed_count", 0),
            "blind_qc_passed": bool((state.get("blind_qc") or {}).get("meets_min_samples")),
            "pretest_check_passed": bool((state.get("pretest_check") or {}).get("verdict") == "pass"),
            "frozen": state["status"] in {"frozen", "finalized"},
            "blind_test_completed": bool((state.get("blind_test") or {}).get("status") == "completed"),
        },
        "snapshot_digest": snap["snapshot_digest"],
    }


def init_study(root: Path, config_path: Path, authorization: str = "") -> dict[str, Any]:
    """Initialize study directory, enforcing D010 (zero paid external API) & D009 (local lane3 auth)."""
    r = safe_path(root)
    cfg = read_json(safe_path(config_path))
    require(isinstance(cfg, dict), "study-config.json must be a JSON object")
    study_id = str(cfg.get("study_id", "")).strip()
    require(bool(study_id), "study-config.json missing non-empty 'study_id'")
    track = str(cfg.get("track", "D")).strip().upper()
    require(track in {"D", "B", "P", "DP", "BP"}, f"Invalid track={track!r} (expected D, B, P, DP, or BP)")
    primary_metric = str(cfg.get("primary_metric", "")).strip()
    require(bool(primary_metric), "study-config.json missing non-empty 'primary_metric'")

    # Enforce D010 and D009 fail-closed before creating state
    d010 = validate_paid_api_policy_d010(cfg)
    d009 = validate_data_sources_d009(cfg.get("data_sources", []))

    bqc_cfg = cfg.get("blind_qc") or {}
    min_samples = int(bqc_cfg.get("min_samples", 80))
    require(min_samples >= 80, f"blind_qc.min_samples must be >= 80 (got {min_samples})")

    with study_lock(r):
        require(not _state_path(r).exists(), f"Study already initialized at {r}")
        for sub in ("canonical", "quarantine", "blind_qc", "runs", "exports", "audits"):
            (r / sub).mkdir(parents=True, exist_ok=True)
        write_json(_config_path(r), cfg)
        state = {
            "schema_version": 1,
            "study_id": study_id,
            "track": track,
            "created_at_utc": timestamp(),
            "authorization": authorization,
            "status": "exploring",
            "route_id": "route_v1",
            "route_revision": 1,
            "test_looks": 0,
            "d009": d009,
            "d010": d010,
            "provenance": None,
            "autopsy": None,
            "lanes": None,
            "split_audit": None,
            "val_runs": [],
            "baselines": None,
            "blind_qc": None,
            "pretest_check": None,
            "freeze": None,
            "blind_test": None,
            "finalized": None,
        }
        write_json(_state_path(r), state)
    return {
        "ok": True,
        "study_id": study_id,
        "root": str(r),
        "status": "exploring",
        "test_looks": 0,
        "d009": d009,
        "d010": d010,
    }


def verify_provenance(
    root: Path,
    candidates_path: Path,
    source_corpus_dir: Path | None = None,
    strict: bool = False,
) -> dict[str, Any]:
    """Run ACC-04 3-tier provenance + Exact Span verification; quarantine unverified rows."""
    r = safe_path(root)
    with study_lock(r):
        _, state = _load_state_ro(r)
        require(state["status"] == "exploring", f"Cannot verify provenance when status={state['status']}")
        rows = read_records(safe_path(candidates_path))
        res = verify_records_provenance(rows, source_corpus_dir)

        can_path = r / "canonical" / "verified_records.jsonl"
        quar_path = r / "quarantine" / "unverified_quarantine.jsonl"
        audit_path = r / "audits" / "provenance_audit.json"

        atomic_text(
            can_path,
            "\n".join(json.dumps(x, ensure_ascii=False) for x in res["verified"]) + ("\n" if res["verified"] else ""),
        )
        atomic_text(
            quar_path,
            "\n".join(json.dumps(x, ensure_ascii=False) for x in res["quarantined"]) + ("\n" if res["quarantined"] else ""),
        )

        passed = res["verified_count"] > 0 and (not strict or res["quarantined_count"] == 0)
        summary = {
            "ok": passed,
            "checked_at_utc": timestamp(),
            "input_path": str(safe_path(candidates_path)),
            "input_sha256": sha256_file(safe_path(candidates_path)),
            "total_input": res["total_input"],
            "verified_count": res["verified_count"],
            "quarantined_count": res["quarantined_count"],
            "registry_counts": res["registry_counts"],
            "canonical_path": str(can_path),
            "canonical_sha256": sha256_file(can_path),
            "quarantine_path": str(quar_path),
            "quarantine_sha256": sha256_file(quar_path),
        }
        write_json(audit_path, summary)
        state["provenance"] = summary
        write_json(_state_path(r), state)
        if strict and res["quarantined_count"] > 0:
            raise GateError(
                f"ACC-04 STRICT BLOCKED: {res['quarantined_count']} record(s) failed Exact Span / 3-tier provenance "
                f"and were quarantined into {quar_path}"
            )
        require(res["verified_count"] > 0, "ACC-04 BLOCKED: 0 verified records survived provenance/Exact Span audit")
        return summary


def register_autopsy(root: Path, autopsy_md: Path, metrics_json: Path) -> dict[str, Any]:
    """Validate and bind data_forensic_autopsy.md + structured autopsy_metrics.json."""
    r = safe_path(root)
    with study_lock(r):
        _, state = _load_state_ro(r)
        require(state["status"] == "exploring", f"Cannot register autopsy when status={state['status']}")
        res = validate_forensic_autopsy(autopsy_md, metrics_json)
        res["registered_at_utc"] = timestamp()
        state["autopsy"] = res
        write_json(_state_path(r), state)
        return res


def check_lanes(root: Path, input_path: Path, target_lane: str = "lane1_open_commercial") -> dict[str, Any]:
    """Audit candidate export table against 4-lane SPDX/DUA rules (ACC-03)."""
    r = safe_path(root)
    with study_lock(r):
        _, state = _load_state_ro(r)
        rows = read_records(safe_path(input_path))
        res = validate_lane_records(rows, target_lane=target_lane)
        report_path = r / "audits" / "lanes_audit.json"
        payload = {
            **res,
            "checked_at_utc": timestamp(),
            "input_path": str(safe_path(input_path)),
            "input_sha256": sha256_file(safe_path(input_path)),
            "report_path": str(report_path),
        }
        write_json(report_path, payload)
        state["lanes"] = payload
        write_json(_state_path(r), state)
        if not res["ok"]:
            raise GateError(
                f"ACC-03 LANE CONTAMINATION BLOCKED: {res['violations_count']} violation(s) targeting {target_lane}; "
                f"details in {report_path}"
            )
        return payload


def audit_splits(
    root: Path,
    manifest_path: Path,
    group_col: str = "group_id",
    split_col: str = "split",
    record_col: str = "record_id",
    time_col: str | None = None,
    enforce_temporal_order: bool = False,
) -> dict[str, Any]:
    """Verify zero-overlap split manifest and lock split_hash (ACC-06)."""
    r = safe_path(root)
    with study_lock(r):
        _, state = _load_state_ro(r)
        require(state["status"] == "exploring", f"Cannot audit splits when status={state['status']}")
        res = audit_split_manifest(
            manifest_path=manifest_path,
            group_col=group_col,
            split_col=split_col,
            record_col=record_col,
            time_col=time_col,
            enforce_temporal_order=enforce_temporal_order,
        )
        res["audited_at_utc"] = timestamp()
        res["manifest_path"] = str(safe_path(manifest_path))
        res["manifest_sha256"] = sha256_file(safe_path(manifest_path))
        # If split_hash changed from an earlier locked split, invalidate prior pretest_check
        prev = (state.get("split_audit") or {}).get("split_hash")
        if prev and prev != res["split_hash"]:
            state["pretest_check"] = None
        state["split_audit"] = res
        write_json(_state_path(r), state)
        return res


def record_val_run(
    root: Path,
    entry: str,
    baseline_role: str,
    seed: int,
    metrics: dict[str, Any],
    ad_metrics: dict[str, Any] | None = None,
    notes: str = "",
) -> dict[str, Any]:
    """Record a validation-only run (never allowed to record test metrics)."""
    r = safe_path(root)
    with study_lock(r):
        config, state = _load_state_ro(r)
        require(state["status"] == "exploring", f"Cannot record validation runs when status={state['status']}")
        require((state.get("split_audit") or {}).get("ok"), "Must pass audit-splits before recording validation runs")
        require(isinstance(metrics, dict) and config["primary_metric"] in metrics,
                f"val_metrics must contain primary_metric={config['primary_metric']!r}")
        for k, v in metrics.items():
            require("test" not in k.lower(), f"Validation run metric key cannot reference test set: {k!r}")
            finite_float(v, f"val_metrics.{k}")
        if ad_metrics is not None:
            require(isinstance(ad_metrics, dict), "ad_metrics must be a dict")
            for k, v in ad_metrics.items():
                finite_float(v, f"ad_metrics.{k}")

        run_id = f"val_{len(state['val_runs']) + 1:03d}_{entry}_s{seed}"
        rec = {
            "run_id": run_id,
            "entry": entry,
            "baseline_role": baseline_role,
            "seed": int(seed),
            "split_hash": state["split_audit"]["split_hash"],
            "val_metrics": metrics,
            "ad_metrics": ad_metrics,
            "notes": notes,
            "status": "completed",
            "recorded_at_utc": timestamp(),
        }
        state["val_runs"].append(rec)
        write_json(r / "runs" / f"{run_id}.json", rec)
        write_json(_state_path(r), state)
        return {"ok": True, "run": rec}


def register_baselines(root: Path) -> dict[str, Any]:
    """Verify all 3 anti-shortcut baselines + AD metrics are present among completed validation runs."""
    r = safe_path(root)
    with study_lock(r):
        config, state = _load_state_ro(r)
        require(state["status"] == "exploring", f"Cannot register baselines when status={state['status']}")
        res = validate_anti_shortcut_baselines(state.get("val_runs", []), config["primary_metric"])
        summary_path = r / "audits" / "baselines_summary.json"
        res["verified_at_utc"] = timestamp()
        res["summary_path"] = str(summary_path)
        write_json(summary_path, res)
        state["baselines"] = res
        write_json(_state_path(r), state)
        return res


def blind_qc_init(
    root: Path,
    n_samples: int = 80,
    stratum_key: str = "evidence_tier",
    seed: int = 42,
    records_path: Path | None = None,
) -> dict[str, Any]:
    """Initialize stratified human blind QC sample (80-100 items) from verified canonical records."""
    r = safe_path(root)
    with study_lock(r):
        config, state = _load_state_ro(r)
        require(state["status"] == "exploring", f"Cannot init blind QC when status={state['status']}")
        min_req = int((config.get("blind_qc") or {}).get("min_samples", 80))
        require(n_samples >= min_req, f"blind-qc-init n_samples={n_samples} < min_samples={min_req}")

        src = safe_path(records_path) if records_path else Path((state.get("provenance") or {}).get("canonical_path", ""))
        require(src.is_file(), "Canonical verified records file missing; run verify-provenance first")
        recs = read_records(src)
        sample_doc = stratified_sample(recs, n_samples=n_samples, stratum_key=stratum_key, seed=seed)
        sample_path = r / "blind_qc" / "sample.json"
        verdicts_path = r / "blind_qc" / "verdicts.json"
        write_json(sample_path, sample_doc)
        if not verdicts_path.is_file():
            write_json(verdicts_path, {"verdicts": {}})
        state["blind_qc"] = {
            "sample_path": str(sample_path),
            "verdicts_path": str(verdicts_path),
            "report_path": None,
            "signed_count": 0,
            "min_samples_required": min_req,
            "meets_min_samples": False,
        }
        write_json(_state_path(r), state)
        return {
            "ok": True,
            "sample_path": str(sample_path),
            "target_n": sample_doc["target_n"],
            "sample_strata_counts": sample_doc["sample_strata_counts"],
        }


def blind_qc_submit(
    root: Path,
    verdicts: list[dict[str, Any]],
) -> dict[str, Any]:
    """Record human blind QC verdict(s) and auto-update errata_tombstones.tsv on curation_error."""
    r = safe_path(root)
    with study_lock(r):
        _, state = _load_state_ro(r)
        require(state["status"] == "exploring", f"Cannot submit blind QC verdicts when status={state['status']}")
        bqc = state.get("blind_qc") or {}
        sample_path = Path(bqc.get("sample_path", ""))
        verdicts_path = Path(bqc.get("verdicts_path", ""))
        require(sample_path.is_file(), "Blind QC sample not initialized; run blind-qc-init first")
        sample_doc = read_json(sample_path)
        valid_ids = {item["sample_id"]: item for item in sample_doc.get("items", [])}
        store = read_json(verdicts_path) if verdicts_path.is_file() else {"verdicts": {}}
        vmap: dict[str, dict[str, Any]] = store.setdefault("verdicts", {})

        curation_errors: list[dict[str, Any]] = []
        for entry in verdicts:
            sid = str(entry.get("sample_id", "")).strip()
            verdict = str(entry.get("verdict", "")).strip()
            require(sid in valid_ids, f"Unknown blind QC sample_id: {sid!r}")
            require(verdict in VERDICT_CHOICES, f"Invalid verdict {verdict!r}; allowed: {VERDICT_CHOICES}")
            sec = entry.get("secondary_verdict")
            if sec is not None and str(sec).strip() != "":
                require(str(sec).strip() in VERDICT_CHOICES, f"Invalid secondary_verdict: {sec!r}")
                sec = str(sec).strip()
            else:
                sec = None
            rec = {
                "sample_id": sid,
                "verdict": verdict,
                "secondary_verdict": sec,
                "reviewer": str(entry.get("reviewer", "Owner")).strip() or "Owner",
                "note": str(entry.get("note", "")).strip(),
                "decided_at_utc": timestamp(),
            }
            vmap[sid] = rec
            if verdict == "curation_error":
                item = valid_ids[sid]
                curation_errors.append({
                    "sample_id": sid,
                    "curated_record_id": item["curated_record_id"],
                    "source_dataset": item["source_dataset"],
                    "reviewer": rec["reviewer"],
                    "note": rec["note"],
                    "decided_at_utc": rec["decided_at_utc"],
                })

        write_json(verdicts_path, store)
        tomb_path = None
        if curation_errors:
            tomb_path = str(write_errata_tombstones(r / "blind_qc" / "errata_tombstones.tsv", curation_errors))
        bqc["signed_count"] = len(vmap)
        bqc["tombstones_path"] = tomb_path or bqc.get("tombstones_path")
        state["blind_qc"] = bqc
        write_json(_state_path(r), state)
        return {
            "ok": True,
            "signed_count": len(vmap),
            "target_n": sample_doc["target_n"],
            "tombstones_path": bqc.get("tombstones_path"),
        }


def blind_qc_finalize(
    root: Path,
    bootstrap_iters: int = 10000,
    bootstrap_seed: int = 20270102,
    allow_partial: bool = False,
) -> dict[str, Any]:
    """Finalize blind QC report with Wilson / 10,000-Bootstrap / Jeffreys CI & Cohen's kappa (ACC-05)."""
    r = safe_path(root)
    with study_lock(r):
        config, state = _load_state_ro(r)
        require(state["status"] == "exploring", f"Cannot finalize blind QC when status={state['status']}")
        bqc = state.get("blind_qc") or {}
        sample_path = Path(bqc.get("sample_path", ""))
        verdicts_path = Path(bqc.get("verdicts_path", ""))
        require(sample_path.is_file() and verdicts_path.is_file(), "Blind QC sample/verdicts missing")
        min_req = int((config.get("blind_qc") or {}).get("min_samples", 80))

        sample_doc = read_json(sample_path)
        verdicts_map = read_json(verdicts_path).get("verdicts", {})
        r2_path = r / "blind_qc" / "rater2_verdicts.json"
        r2_map = read_json(r2_path).get("verdicts", {}) if r2_path.is_file() else {}
        report = compute_blind_qc_report(
            sample_doc=sample_doc,
            verdicts_map=verdicts_map,
            rater2_verdicts_map=r2_map,
            min_samples=min_req,
            bootstrap_iters=bootstrap_iters,
            bootstrap_seed=bootstrap_seed,
        )
        tomb_path = write_errata_tombstones(r / "blind_qc" / "errata_tombstones.tsv", report["curation_errors"])
        report["errata_tombstones_path"] = str(tomb_path)
        report["errata_tombstones_sha256"] = sha256_file(tomb_path)

        report_path = r / "blind_qc" / "blind_qc_report.json"
        write_json(report_path, report)
        bqc.update({
            "report_path": str(report_path),
            "report_sha256": sha256_file(report_path),
            "tombstones_path": str(tomb_path),
            "signed_count": report["signed_count"],
            "min_samples_required": min_req,
            "meets_min_samples": report["meets_min_samples"],
        })
        state["blind_qc"] = bqc
        write_json(_state_path(r), state)
        if not report["meets_min_samples"] and not allow_partial:
            raise GateError(
                f"ACC-05 BLOCKED: blind QC has only {report['signed_count']}/{min_req} human-signed verdicts; "
                "complete human review before freeze."
            )
        return {"ok": report["meets_min_samples"], "report_path": str(report_path), "report": report}


def blind_qc_export_rater2(root: Path, out_path: Path) -> dict[str, Any]:
    """Export an independent Rater-2 blind pack with ZERO Rater-1 answers or reviewer names (D011)."""
    r = safe_path(root)
    _, state = _load_state_ro(r)
    bqc = state.get("blind_qc") or {}
    sample_path = Path(bqc.get("sample_path", ""))
    require(sample_path.is_file(), "Blind QC sample not initialized; run blind-qc-init first")
    sample_doc = read_json(sample_path)
    pack = export_rater2_blind_pack(sample_doc)
    target = safe_path(out_path)
    write_json(target, pack)
    return {
        "ok": True,
        "pack_path": str(target),
        "pack_sha256": sha256_file(target),
        "target_n": pack["target_n"],
        "rater1_answers_stripped": True,
    }


def blind_qc_import_rater2(root: Path, rater2_file: Path, reviewer_default: str = "Rater2") -> dict[str, Any]:
    """Import second independent human rater verdicts to activate dual_human mode (D011)."""
    r = safe_path(root)
    with study_lock(r):
        _, state = _load_state_ro(r)
        require(state["status"] == "exploring", f"Cannot import Rater-2 verdicts when status={state['status']}")
        bqc = state.get("blind_qc") or {}
        sample_path = Path(bqc.get("sample_path", ""))
        require(sample_path.is_file(), "Blind QC sample not initialized; run blind-qc-init first")
        sample_doc = read_json(sample_path)
        valid_ids = {item["sample_id"] for item in sample_doc.get("items", [])}

        raw = read_json(safe_path(rater2_file))
        raw_v = raw.get("verdicts") if isinstance(raw, dict) else raw
        parsed: dict[str, dict[str, Any]] = {}
        if isinstance(raw_v, dict):
            entries = [{"sample_id": k, **(v if isinstance(v, dict) else {"verdict": v})} for k, v in raw_v.items()]
        elif isinstance(raw_v, list):
            entries = raw_v
        else:
            raise GateError("Rater-2 file must contain a 'verdicts' dict or list")

        for entry in entries:
            sid = str(entry.get("sample_id", "")).strip()
            verdict = str(entry.get("verdict", "")).strip()
            require(sid in valid_ids, f"Unknown sample_id in Rater-2 file: {sid!r}")
            require(verdict in VERDICT_CHOICES, f"Invalid Rater-2 verdict {verdict!r} for {sid}")
            parsed[sid] = {
                "sample_id": sid,
                "verdict": verdict,
                "reviewer": str(entry.get("reviewer", reviewer_default)).strip() or reviewer_default,
                "note": str(entry.get("note", "")).strip(),
                "decided_at_utc": str(entry.get("decided_at_utc", timestamp())),
            }

        require(len(parsed) > 0, "Rater-2 file contained 0 valid verdicts")
        r2_path = r / "blind_qc" / "rater2_verdicts.json"
        write_json(r2_path, {"imported_at_utc": timestamp(), "verdicts": parsed})
        bqc["rater2_verdicts_path"] = str(r2_path)
        bqc["rater2_signed_count"] = len(parsed)
        state["blind_qc"] = bqc
        write_json(_state_path(r), state)
        return {
            "ok": True,
            "rater2_verdicts_path": str(r2_path),
            "rater2_signed_count": len(parsed),
            "mode_ready": "dual_human",
        }


def package_release(
    root: Path,
    frozen_lane1_path: Path,
    out_dir: Path,
    portal_dir: Path | None = None,
    zenodo_doi: str = "[ZENODO_DOI_PENDING]",
) -> dict[str, Any]:
    """Package a manual Zenodo/portal release zip with SHA-256 manifest & zero-credential guard (D012)."""
    r = safe_path(root)
    config, state = _load_state_ro(r)
    require(state["status"] in {"frozen", "finalized"},
            f"D012 BLOCKED: package-release requires status in ('frozen', 'finalized'), got {state['status']!r}")
    extras: list[Path] = []
    for rel in (
        "audits/provenance_audit.json",
        "audits/lanes_audit.json",
        "audits/baselines_summary.json",
        "blind_qc/blind_qc_report.json",
        "blind_qc/errata_tombstones.tsv",
        "report.json",
        "report.md",
    ):
        cand = r / rel
        if cand.is_file():
            extras.append(cand)
    return build_manual_release_bundle(
        study_id=config["study_id"],
        frozen_lane1_path=frozen_lane1_path,
        out_dir=out_dir,
        extra_files=extras,
        portal_dir=portal_dir,
        zenodo_doi=zenodo_doi,
        config_dict=config,
    )


def export_e15_brief(root: Path, out_path: Path) -> dict[str, Any]:
    """Export isolated validation-only E1.5 brief Markdown (ZERO blind-test contact)."""
    r = safe_path(root)
    out = safe_path(out_path)
    # Prevent overwriting full report paths inside study root
    for forbidden in (r / "report.md", r / "report.json"):
        require(out != forbidden.resolve(), f"--e15-brief must target an isolated path, not {forbidden}")

    config, state = _load_state_ro(r)
    snap = snapshot(r)
    bqc = state.get("blind_qc") or {}
    bqc_rep = read_json(Path(bqc["report_path"])) if bqc.get("report_path") and Path(bqc["report_path"]).is_file() else {}
    autopsy = state.get("autopsy") or {}
    prov = state.get("provenance") or {}
    lanes = state.get("lanes") or {}
    base = state.get("baselines") or {}

    lines = [
        f"# E1.5 Validation-Only Brief — `{config['study_id']}`",
        "",
        f"- **Track**: `{config.get('track', 'D')}`",
        f"- **Status**: `{state['status']}` (`test_looks == {state['test_looks']}` — ZERO locked blind-test access)",
        f"- **D010 Paid API Policy**: `allow_paid_external_api={config['allow_paid_external_api']}`, `model_provider={config['model_provider']}`",
        f"- **Snapshot Digest**: `{snap['snapshot_digest']}`",
        f"- **Locked Split Hash**: `{snap['split_hash']}`",
        "",
        "## 1. Provenance, Exact Span & 4-Lane Audit",
        f"- Verified Canonical Records: `{prov.get('verified_count', 0)}` / `{prov.get('total_input', 0)}` (Quarantined: `{prov.get('quarantined_count', 0)}`)",
        f"- Four-Lane Compliance: `ok={lanes.get('ok', False)}` (target=`{lanes.get('target_lane', 'N/A')}`, violations=`{lanes.get('violations_count', 'N/A')}`)",
        "",
        "## 2. Forensic Data Autopsy Metrics",
        f"```json\n{json.dumps(autopsy.get('summary', {}), ensure_ascii=False, indent=2)}\n```",
        "",
        "## 3. Human Blind QC Summary",
        f"- Signed: `{bqc_rep.get('signed_count', 0)}` / min `{bqc_rep.get('min_samples_required', 80)}` (meets_min=`{bqc_rep.get('meets_min_samples', False)}`)",
        f"- Stratified Weighted Accuracy: `{bqc_rep.get('stratified_weighted_accuracy', 'N/A')}`",
        f"- Wilson 95% CI: `{bqc_rep.get('wilson_95_ci', 'N/A')}`",
        f"- 10,000-Bootstrap 95% CI: `{(bqc_rep.get('stratified_bootstrap_95_ci') or {}).get('ci', 'N/A')}`",
        f"- Jeffreys-Beta 95% CrI: `{bqc_rep.get('jeffreys_beta_95_cri', 'N/A')}`",
        f"- Blind QC Mode & Agreement Kind: `mode={bqc_rep.get('mode', 'single_rater')}`, `agreement_kind={bqc_rep.get('agreement_kind', 'human_vs_system')}`",
        f"- Human-vs-System Raw Agreement: `{(bqc_rep.get('human_vs_system') or {}).get('raw_agreement', 'N/A')}`",
        f"- Dual-Human Cohen's kappa (only when dual_human): `{(bqc_rep.get('dual_rater') or {}).get('cohens_kappa', None)}`",
        "",
        "## 4. Validation-Only Runs & 3 Anti-Shortcut Baselines",
        f"```json\n{json.dumps(base.get('registered_roles', {}), ensure_ascii=False, indent=2)}\n```",
        "",
        "| Run ID | Entry | Baseline Role | Primary Metric (Val) | AD In-Domain | AD Boundary/OOD |",
        "|---|---|---|---|---|---|",
    ]
    pm = config["primary_metric"]
    for run in state.get("val_runs", []):
        ad = run.get("ad_metrics") or {}
        lines.append(
            f"| `{run['run_id']}` | `{run['entry']}` | `{run['baseline_role']}` | "
            f"`{run['val_metrics'].get(pm)}` | `{ad.get('in_domain', 'N/A')}` | `{ad.get('boundary_or_ood', 'N/A')}` |"
        )
    atomic_text(out, "\n".join(lines) + "\n")
    return {
        "ok": True,
        "e15_brief_path": str(out),
        "e15_brief_sha256": sha256_file(out),
        "snapshot_digest": snap["snapshot_digest"],
        "test_looks": int(state["test_looks"]),
    }


def pretest_check(
    root: Path,
    reviewer: str,
    verdict: str,
    summary: str,
    expect_snapshot_digest: str,
    expect_split_hash: str,
    qa_message_id: str,
    expect_blind_qc_sha256: str | None = None,
) -> dict[str, Any]:
    """Two-step signed delegation: record Reviewer-QA read-only T2 verdict bound to live snapshot."""
    r = safe_path(root)
    with study_lock(r):
        _, state = _load_state_ro(r)
        require(state["status"] == "exploring", f"Cannot record pretest-check when status={state['status']}")
        require(verdict in {"pass", "block"}, f"Invalid verdict: {verdict!r}")
        require(bool(reviewer.strip()) and bool(qa_message_id.strip()), "reviewer and qa_message_id are required")
        live = snapshot(r)
        require(
            live["snapshot_digest"] == expect_snapshot_digest,
            f"SNAPSHOT DRIFT: expected {expect_snapshot_digest}, live is {live['snapshot_digest']}",
        )
        require(
            live["split_hash"] == expect_split_hash,
            f"SPLIT HASH DRIFT: expected {expect_split_hash}, live is {live['split_hash']}",
        )
        if expect_blind_qc_sha256:
            require(
                live["blind_qc_report_sha256"] == expect_blind_qc_sha256,
                f"BLIND QC DRIFT: expected {expect_blind_qc_sha256}, live is {live['blind_qc_report_sha256']}",
            )
        rec = {
            "reviewer": reviewer.strip(),
            "verdict": verdict,
            "summary": summary.strip(),
            "qa_message_id": qa_message_id.strip(),
            "snapshot_digest": live["snapshot_digest"],
            "split_hash": live["split_hash"],
            "blind_qc_report_sha256": live["blind_qc_report_sha256"],
            "recorded_at_utc": timestamp(),
        }
        state["pretest_check"] = rec
        write_json(_state_path(r), state)
        return {"ok": verdict == "pass", "pretest_check": rec}


def freeze_study(
    root: Path,
    entries: list[str],
    statement: str,
    e15_message_id: str,
    e15_summary: str = "",
) -> dict[str, Any]:
    """Freeze study before single-shot blind test; hard-blocks if ANY ACC-03/04/05/06/T2/E1.5 gate is incomplete."""
    r = safe_path(root)
    with study_lock(r):
        config, state = _load_state_ro(r)
        require(state["status"] == "exploring", f"Study cannot freeze from status={state['status']}")
        require(len(entries) > 0, "freeze requires at least one entry")
        require(bool(statement.strip()), "freeze requires non-empty Owner approval statement")
        require(bool(e15_message_id.strip()), "freeze requires --e15-message-id from Editorial-QA E1.5 audit")

        require((state.get("provenance") or {}).get("ok"), "FREEZE BLOCKED: provenance/Exact Span audit not passed")
        require((state.get("autopsy") or {}).get("ok"), "FREEZE BLOCKED: forensic autopsy not registered")
        require((state.get("lanes") or {}).get("ok"), "FREEZE BLOCKED: 4-lane SPDX/DUA check not passed")
        require((state.get("split_audit") or {}).get("ok"), "FREEZE BLOCKED: split_hash audit not passed")
        require((state.get("baselines") or {}).get("ok"), "FREEZE BLOCKED: 3 anti-shortcut baselines + AD not passed")

        min_req = int((config.get("blind_qc") or {}).get("min_samples", 80))
        bqc = state.get("blind_qc") or {}
        require(
            bqc.get("meets_min_samples") is True and int(bqc.get("signed_count", 0)) >= min_req,
            f"FREEZE BLOCKED (ACC-05): blind QC signed_count={bqc.get('signed_count', 0)} < required {min_req}",
        )

        ptc = state.get("pretest_check") or {}
        require(ptc.get("verdict") == "pass", "FREEZE BLOCKED (ACC-06): Reviewer-QA T2 pretest-check PASS required")
        live = snapshot(r)
        require(
            live["snapshot_digest"] == ptc.get("snapshot_digest"),
            f"FREEZE BLOCKED: live snapshot_digest ({live['snapshot_digest']}) drifted from T2 pretest-check ({ptc.get('snapshot_digest')})",
        )

        state["status"] = "frozen"
        state["freeze"] = {
            "frozen_at_utc": timestamp(),
            "entries": entries,
            "statement": statement.strip(),
            "e15_message_id": e15_message_id.strip(),
            "e15_summary": e15_summary.strip(),
            "snapshot_digest": live["snapshot_digest"],
            "split_hash": live["split_hash"],
            "qa_message_id": ptc["qa_message_id"],
        }
        write_json(_state_path(r), state)
        return {"ok": True, "status": "frozen", "test_looks": int(state["test_looks"]), "freeze": state["freeze"]}


def run_blind_test(
    root: Path,
    eval_metrics_json: Path | None = None,
    command: list[str] | None = None,
    rationale: str = "Single-shot locked blind test after T2+E1.5+Owner freeze",
) -> dict[str, Any]:
    """Execute single-shot locked blind test (ACC-06). Hard blocks if not frozen or already consumed, leaving test_looks==0 on refusal."""
    r = safe_path(root)
    with study_lock(r):
        config, state = _load_state_ro(r)
        require(
            state["status"] == "frozen",
            f"BLIND-TEST BLOCKED (ACC-06): study status is {state['status']!r} (must be 'frozen' after T2+E1.5+Owner approval); test_looks remains {state['test_looks']}",
        )
        require(
            int(state["test_looks"]) == 0,
            f"BLIND-TEST BLOCKED: locked test quota already consumed (test_looks={state['test_looks']}); re-testing forbidden.",
        )
        live = snapshot(r)
        frozen_digest = (state.get("freeze") or {}).get("snapshot_digest")
        require(
            live["snapshot_digest"] == frozen_digest,
            f"BLIND-TEST BLOCKED: snapshot drifted after freeze ({live['snapshot_digest']} != {frozen_digest}); test_looks remains 0",
        )
        require(
            bool(eval_metrics_json) ^ bool(command),
            "Provide exactly one of --eval-metrics-json or --command-json to blind-test",
        )

        # Atomically consume single-shot quota BEFORE reading/executing locked test
        state["test_looks"] = 1
        state["blind_test"] = {
            "status": "in_flight",
            "started_at_utc": timestamp(),
            "rationale": rationale,
            "frozen_snapshot_digest": frozen_digest,
        }
        write_json(_state_path(r), state)

        try:
            if eval_metrics_json:
                metrics = read_json(safe_path(eval_metrics_json))
                require(isinstance(metrics, dict) and config["primary_metric"] in metrics,
                        f"eval_metrics_json must contain primary_metric={config['primary_metric']!r}")
                for k, v in metrics.items():
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        finite_float(v, f"blind_test.{k}")
                cmd_rc = 0
                stdout_tail = ""
            else:
                proc = subprocess.run(command, cwd=str(r), capture_output=True, text=True, check=False)
                cmd_rc = proc.returncode
                stdout_tail = (proc.stdout or "")[-2000:]
                require(cmd_rc == 0, f"Locked test command exited {cmd_rc}: {(proc.stderr or '')[-500:]}")
                metrics = json.loads(proc.stdout)
                require(isinstance(metrics, dict) and config["primary_metric"] in metrics,
                        f"Locked test stdout JSON must contain primary_metric={config['primary_metric']!r}")

            result_path = r / "audits" / "blind_test_result.json"
            result_doc = {
                "status": "completed",
                "completed_at_utc": timestamp(),
                "rationale": rationale,
                "frozen_snapshot_digest": frozen_digest,
                "split_hash": live["split_hash"],
                "test_looks": 1,
                "metrics": metrics,
                "command_rc": cmd_rc,
                "stdout_tail": stdout_tail,
            }
            write_json(result_path, result_doc)
            state["blind_test"] = {
                **result_doc,
                "result_path": str(result_path),
                "result_sha256": sha256_file(result_path),
            }
            write_json(_state_path(r), state)
            return {"ok": True, "test_looks": 1, "blind_test": state["blind_test"]}
        except Exception as exc:
            state["blind_test"]["status"] = "failed_consumed"
            state["blind_test"]["error"] = str(exc)
            write_json(_state_path(r), state)
            raise


def finalize_study(root: Path) -> dict[str, Any]:
    """Finalize study after single-shot blind test and emit frozen report.json + report.md."""
    r = safe_path(root)
    with study_lock(r):
        config, state = _load_state_ro(r)
        require(state["status"] == "frozen", f"Cannot finalize from status={state['status']!r}")
        bt = state.get("blind_test") or {}
        require(bt.get("status") == "completed", "Cannot finalize before locked blind-test completes")

        state["status"] = "finalized"
        state["finalized"] = {"finalized_at_utc": timestamp()}
        report_json = {
            "schema_version": 1,
            "study_id": config["study_id"],
            "track": config.get("track", "D"),
            "status": "finalized",
            "test_looks": int(state["test_looks"]),
            "d009": state["d009"],
            "d010": state["d010"],
            "provenance": state["provenance"],
            "autopsy": state["autopsy"],
            "lanes": state["lanes"],
            "split_audit": state["split_audit"],
            "baselines": state["baselines"],
            "blind_qc": state["blind_qc"],
            "pretest_check": state["pretest_check"],
            "freeze": state["freeze"],
            "blind_test": state["blind_test"],
            "finalized_at_utc": state["finalized"]["finalized_at_utc"],
        }
        rep_json_path = r / "report.json"
        rep_md_path = r / "report.md"
        write_json(rep_json_path, report_json)
        pm = config["primary_metric"]
        md = "\n".join([
            f"# Final Study Report — `{config['study_id']}`",
            "",
            f"- **Status**: `finalized` (`test_looks == {state['test_looks']}`)",
            f"- **Split Hash**: `{state['split_audit']['split_hash']}`",
            f"- **Frozen Snapshot Digest**: `{state['freeze']['snapshot_digest']}`",
            f"- **T2 QA Message ID**: `{state['pretest_check']['qa_message_id']}`",
            f"- **E1.5 Message ID**: `{state['freeze']['e15_message_id']}`",
            f"- **Locked Blind-Test `{pm}`**: `{bt['metrics'].get(pm)}`",
            "",
            "## Blind-Test Metrics",
            "```json",
            json.dumps(bt["metrics"], ensure_ascii=False, indent=2),
            "```",
        ]) + "\n"
        atomic_text(rep_md_path, md)
        write_json(_state_path(r), state)
        return {
            "ok": True,
            "status": "finalized",
            "report_json": str(rep_json_path),
            "report_md": str(rep_md_path),
        }
