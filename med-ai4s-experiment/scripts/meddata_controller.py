#!/usr/bin/env python3
"""Deterministic JSON CLI controller for Playbook-MedAI4S (med-ai4s-experiment)."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from meddata_core.common import GateError, read_json, require, safe_path
from meddata_core import study


def _csv_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [x.strip() for x in raw.split(",") if x.strip()]


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="Medical AI4S evidence & experiment controller (med-ai4s-experiment)")
    sub = parser.add_subparsers(dest="action", required=True)

    p_init = sub.add_parser("init", help="Initialize study and enforce D009/D010 closed-field policies")
    p_init.add_argument("--root", required=True)
    p_init.add_argument("--config", required=True)
    p_init.add_argument("--authorization", default="")
    p_init.add_argument("--hub-root", default=None, help="Optional MedData_Database hub root containing REGISTRY.json")

    p_prov = sub.add_parser("verify-provenance", help="Verify 3-tier provenance, registry IDs, and Exact Span grounding (ACC-04)")
    p_prov.add_argument("--root", required=True)
    p_prov.add_argument("--candidates", required=True)
    p_prov.add_argument("--source-corpus-dir", default=None)
    p_prov.add_argument("--strict", action="store_true", help="Exit non-zero if any record is quarantined")

    p_aut = sub.add_parser("register-autopsy", help="Validate data_forensic_autopsy.md and autopsy_metrics.json")
    p_aut.add_argument("--root", required=True)
    p_aut.add_argument("--md", required=True)
    p_aut.add_argument("--metrics-json", required=True)

    p_lane = sub.add_parser("check-lanes", help="Enforce 4-lane SPDX/DUA separation (ACC-03)")
    p_lane.add_argument("--root", required=True)
    p_lane.add_argument("--input", required=True)
    p_lane.add_argument("--target-lane", default="lane1_open_commercial")

    p_split = sub.add_parser("audit-splits", help="Verify zero-overlap cluster/center/scaffold/temporal splits and lock split_hash (ACC-06)")
    p_split.add_argument("--root", required=True)
    p_split.add_argument("--manifest", required=True)
    p_split.add_argument("--group-col", default="group_id")
    p_split.add_argument("--split-col", default="split")
    p_split.add_argument("--record-col", default="record_id")
    p_split.add_argument("--time-col", default=None)
    p_split.add_argument("--enforce-temporal-order", action="store_true")

    p_run = sub.add_parser("record-run", help="Record a validation-only run with optional AD metrics")
    p_run.add_argument("--root", required=True)
    p_run.add_argument("--entry", required=True)
    p_run.add_argument("--baseline-role", required=True,
                       choices=("fair_full_feature_tabular", "zero_feature_shortcut_prior", "submodule_ablation", "proposed", "comparison"))
    p_run.add_argument("--seed", type=int, default=42)
    p_run.add_argument("--metrics-json", required=True)
    p_run.add_argument("--ad-metrics-json", default=None)
    p_run.add_argument("--notes", default="")

    p_base = sub.add_parser("register-baselines", help="Verify all 3 anti-shortcut baselines and AD stratification")
    p_base.add_argument("--root", required=True)

    p_binit = sub.add_parser("blind-qc-init", help="Draw stratified 80-100 item blind QC sample")
    p_binit.add_argument("--root", required=True)
    p_binit.add_argument("--n-samples", type=int, default=80)
    p_binit.add_argument("--stratum-key", default="evidence_tier")
    p_binit.add_argument("--seed", type=int, default=42)
    p_binit.add_argument("--records", default=None)

    p_bsub = sub.add_parser("blind-qc-submit", help="Submit human blind QC verdict(s) from JSON file")
    p_bsub.add_argument("--root", required=True)
    p_bsub.add_argument("--verdicts-json", required=True)

    p_bexp2 = sub.add_parser("blind-qc-export-rater2", help="Export Rater-2 blind pack stripped of all Rater-1 answers (D011)")
    p_bexp2.add_argument("--root", required=True)
    p_bexp2.add_argument("--out", required=True)

    p_bimp2 = sub.add_parser("blind-qc-import-rater2", help="Import second human rater verdicts to activate dual_human mode (D011)")
    p_bimp2.add_argument("--root", required=True)
    p_bimp2.add_argument("--rater2-json", required=True)
    p_bimp2.add_argument("--reviewer", default="Rater2")

    p_bstat = sub.add_parser("blind-qc-status", help="Read-only blind QC progress preview (zero writes)")
    p_bstat.add_argument("--root", required=True)

    p_bfin = sub.add_parser("blind-qc-finalize", help="Compute Wilson/>=10,000-Bootstrap/Jeffreys CI, D011 agreement, and clean release table (ACC-05)")
    p_bfin.add_argument("--root", required=True)
    p_bfin.add_argument("--bootstrap-iters", type=int, default=10000)
    p_bfin.add_argument("--bootstrap-seed", type=int, default=20270102)

    p_exp = sub.add_parser("export", help="Export isolated validation-only E1.5 brief (zero test access)")
    p_exp.add_argument("--root", required=True)
    p_exp.add_argument("--e15-brief", required=True)

    p_snap = sub.add_parser("snapshot", help="100% strictly read-only execution identity snapshot (zero writes)")
    p_snap.add_argument("--root", required=True)

    p_stat = sub.add_parser("status", help="Read-only study status summary")
    p_stat.add_argument("--root", required=True)

    p_ptc = sub.add_parser("pretest-check", help="Record signed Reviewer-QA T2 verdict bound to live snapshot")
    p_ptc.add_argument("--root", required=True)
    p_ptc.add_argument("--reviewer", required=True)
    p_ptc.add_argument("--verdict", choices=("pass", "block"), required=True)
    p_ptc.add_argument("--summary", required=True)
    p_ptc.add_argument("--expect-snapshot-digest", required=True)
    p_ptc.add_argument("--expect-split-hash", required=True)
    p_ptc.add_argument("--qa-message-id", required=True)
    p_ptc.add_argument("--expect-blind-qc-sha256", default=None)

    p_frz = sub.add_parser("freeze", help="Freeze study after T2 + E1.5 + Owner approval (hard-blocks if <80 blind QC)")
    p_frz.add_argument("--root", required=True)
    p_frz.add_argument("--entries", required=True)
    p_frz.add_argument("--statement", required=True)
    p_frz.add_argument("--e15-message-id", required=True)
    p_frz.add_argument("--e15-summary", default="")

    p_bt = sub.add_parser("blind-test", help="Single-shot locked blind test (requires status==frozen & test_looks==0)")
    p_bt.add_argument("--root", required=True)
    p_bt.add_argument("--eval-metrics-json", default=None)
    p_bt.add_argument("--command-json", default=None)
    p_bt.add_argument("--rationale", default="Single-shot locked blind test after T2+E1.5+Owner freeze")

    p_fin = sub.add_parser("finalize", help="Finalize study after blind-test completes and write report.json/report.md")
    p_fin.add_argument("--root", required=True)

    p_pkg = sub.add_parser("package-release", help="Package manual Zenodo/portal zip after tombstone exclusion, portal verify & structured credential gate (ACC-03/08, D012)")
    p_pkg.add_argument("--root", required=True)
    p_pkg.add_argument("--frozen-lane1", default=None, help="Path to clean tombstone-stripped Lane-1 table (defaults to canonical/clean_release_records.jsonl)")
    p_pkg.add_argument("--out-dir", required=True)
    p_pkg.add_argument("--portal-dir", default=None)
    p_pkg.add_argument("--zenodo-doi", default="[ZENODO_DOI_PENDING]")

    args = parser.parse_args(argv)
    try:
        root = safe_path(args.root)
        if args.action == "init":
            res = study.init_study(
                root,
                Path(args.config),
                args.authorization,
                hub_root=Path(args.hub_root) if args.hub_root else None,
            )
        elif args.action == "verify-provenance":
            res = study.verify_provenance(
                root,
                Path(args.candidates),
                Path(args.source_corpus_dir) if args.source_corpus_dir else None,
                strict=bool(args.strict),
            )
        elif args.action == "register-autopsy":
            res = study.register_autopsy(root, Path(args.md), Path(args.metrics_json))
        elif args.action == "check-lanes":
            res = study.check_lanes(root, Path(args.input), target_lane=args.target_lane)
        elif args.action == "audit-splits":
            res = study.audit_splits(
                root,
                Path(args.manifest),
                group_col=args.group_col,
                split_col=args.split_col,
                record_col=args.record_col,
                time_col=args.time_col,
                enforce_temporal_order=bool(args.enforce_temporal_order),
            )
        elif args.action == "record-run":
            metrics = read_json(Path(args.metrics_json))
            ad = read_json(Path(args.ad_metrics_json)) if args.ad_metrics_json else None
            res = study.record_val_run(root, args.entry, args.baseline_role, args.seed, metrics, ad, args.notes)
        elif args.action == "register-baselines":
            res = study.register_baselines(root)
        elif args.action == "blind-qc-init":
            res = study.blind_qc_init(
                root,
                n_samples=args.n_samples,
                stratum_key=args.stratum_key,
                seed=args.seed,
                records_path=Path(args.records) if args.records else None,
            )
        elif args.action == "blind-qc-submit":
            raw = read_json(Path(args.verdicts_json))
            verdicts = raw["verdicts"] if isinstance(raw, dict) and "verdicts" in raw else raw
            if isinstance(verdicts, dict):
                verdicts = [{"sample_id": k, **(v if isinstance(v, dict) else {"verdict": v})} for k, v in verdicts.items()]
            require(isinstance(verdicts, list), "--verdicts-json must be a list or {verdicts: ...}")
            res = study.blind_qc_submit(root, verdicts)
        elif args.action == "blind-qc-export-rater2":
            res = study.blind_qc_export_rater2(root, Path(args.out))
        elif args.action == "blind-qc-import-rater2":
            res = study.blind_qc_import_rater2(root, Path(args.rater2_json), reviewer_default=args.reviewer)
        elif args.action == "blind-qc-status":
            res = study.blind_qc_status(root)
        elif args.action == "blind-qc-finalize":
            res = study.blind_qc_finalize(
                root,
                bootstrap_iters=args.bootstrap_iters,
                bootstrap_seed=args.bootstrap_seed,
            )
        elif args.action == "export":
            res = study.export_e15_brief(root, Path(args.e15_brief))
        elif args.action == "snapshot":
            res = study.snapshot(root)
        elif args.action == "status":
            res = study.status(root)
        elif args.action == "pretest-check":
            res = study.pretest_check(
                root,
                reviewer=args.reviewer,
                verdict=args.verdict,
                summary=args.summary,
                expect_snapshot_digest=args.expect_snapshot_digest,
                expect_split_hash=args.expect_split_hash,
                qa_message_id=args.qa_message_id,
                expect_blind_qc_sha256=args.expect_blind_qc_sha256,
            )
        elif args.action == "freeze":
            res = study.freeze_study(
                root,
                entries=_csv_list(args.entries),
                statement=args.statement,
                e15_message_id=args.e15_message_id,
                e15_summary=args.e15_summary,
            )
        elif args.action == "blind-test":
            cmd = read_json(Path(args.command_json)) if args.command_json else None
            if cmd is not None:
                require(isinstance(cmd, list) and all(isinstance(x, str) for x in cmd), "--command-json must be a JSON list of strings")
            res = study.run_blind_test(
                root,
                eval_metrics_json=Path(args.eval_metrics_json) if args.eval_metrics_json else None,
                command=cmd,
                rationale=args.rationale,
            )
        elif args.action == "finalize":
            res = study.finalize_study(root)
        elif args.action == "package-release":
            res = study.package_release(
                root,
                frozen_lane1_path=Path(args.frozen_lane1) if args.frozen_lane1 else None,
                out_dir=Path(args.out_dir),
                portal_dir=Path(args.portal_dir) if args.portal_dir else None,
                zenodo_doi=args.zenodo_doi,
            )
        else:
            raise GateError(f"Unsupported action: {args.action}")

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
