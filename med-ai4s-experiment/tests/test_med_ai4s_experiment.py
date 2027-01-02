"""Comprehensive pytest suite for med-ai4s-experiment (ACC-03/04/05/06/08, D009/D010/D011/D012, RO snapshot, install.py)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import urllib.error
import urllib.request
import zipfile

import pytest

SKILL_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = SKILL_ROOT.parent
SCRIPTS_DIR = SKILL_ROOT / "scripts"
CTRL = SCRIPTS_DIR / "meddata_controller.py"
PORTAL = SCRIPTS_DIR / "build_static_portal.py"
INSTALL = REPO_ROOT / "install.py"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import blind_qc_workbench  # noqa: E402
from meddata_core.blind_qc_stats import cohens_kappa, jeffreys_beta_ci, wilson_ci  # noqa: E402


def run_cli(script: Path, *args: str, env_extra: dict[str, str] | None = None) -> tuple[int, dict]:
    env = os.environ.copy()
    for k in ("ZENODO_TOKEN", "ZENODO_ACCESS_TOKEN", "ZENODO_API_KEY", "DEPLOY_PASSWORD", "SSH_PASSWORD", "SERVER_PASSWORD"):
        env.pop(k, None)
    if env_extra:
        env.update(env_extra)
    proc = subprocess.run(
        [sys.executable, str(script), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
    )
    out = proc.stdout.strip()
    payload = json.loads(out) if out.startswith("{") else {"raw_stdout": out, "raw_stderr": proc.stderr}
    return proc.returncode, payload


def _make_base_config(tmp_path: Path, **overrides) -> Path:
    cfg = {
        "study_id": "test_medai4s_01",
        "track": "DP",
        "primary_metric": "auroc",
        "higher_is_better": True,
        "allow_paid_external_api": False,
        "model_provider": "local_open_weights",
        "data_sources": [
            {
                "source_id": "PMC_OA_OPEN",
                "spdx_lane": "lane1_open_commercial",
                "spdx_license": "CC-BY-4.0",
                "dua_required": False,
            }
        ],
        "blind_qc": {
            "min_samples": 80,
            "target_samples": 80,
            "stratum_key": "evidence_tier",
            "bootstrap_iters": 1000,
        },
        "tracked_code_files": [],
    }
    cfg.update(overrides)
    p = tmp_path / "study-config.json"
    p.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    return p


def _make_corpus_and_candidates(tmp_path: Path, n_valid: int = 90, n_hallucinated: int = 5) -> tuple[Path, Path]:
    corpus = tmp_path / "corpus"
    corpus.mkdir(parents=True, exist_ok=True)
    tiers = ("tier1_rct", "tier2_cohort", "tier3_case")
    cands = []
    for i in range(n_valid):
        tier = tiers[i % len(tiers)]
        fname = f"doc_{i:03d}.txt"
        span = f"Drug compound_{i} reduced hazard ratio to 0.{50 + (i % 40):02d} (p < 0.01) in cohort {tier}."
        body = f"Background header for PMC{100000 + i}.\nResults: {span}\nConclusion end.\n"
        (corpus / fname).write_text(body, encoding="utf-8")
        cands.append({
            "evidence_entry_id": f"EV-{i:04d}",
            "curated_record_id": f"CUR-{i:04d}",
            "canonical_entity_id": f"ENT-{i:04d}",
            "registry_id": f"MONDO:{1000000 + i:07d}",
            "source_dataset": "PMC_OA_OPEN",
            "evidence_tier": tier,
            "spdx_lane": "lane1_open_commercial",
            "spdx_license": "CC-BY-4.0",
            "dua_required": False,
            "extraction_method": "llm",
            "source_file": fname,
            "exact_span": span,
            "claim_summary": f"Claim {i}: {span}",
            "system_initial_verdict": "exact_correct",
        })
    for j in range(n_hallucinated):
        cands.append({
            "evidence_entry_id": f"EV-BAD-{j:02d}",
            "curated_record_id": f"CUR-BAD-{j:02d}",
            "canonical_entity_id": f"ENT-BAD-{j:02d}",
            "registry_id": f"MONDO:{9000000 + j:07d}",
            "source_dataset": "PMC_OA_OPEN",
            "evidence_tier": "tier3_case",
            "spdx_lane": "lane1_open_commercial",
            "spdx_license": "CC-BY-4.0",
            "dua_required": False,
            "extraction_method": "llm",
            "source_file": "doc_000.txt",
            "exact_span": f"Fabricated hallucinated span #{j} never present in PMC source text.",
            "claim_summary": f"Hallucinated claim {j}",
        })
    cand_path = tmp_path / "candidates.jsonl"
    cand_path.write_text("\n".join(json.dumps(r) for r in cands) + "\n", encoding="utf-8")
    return corpus, cand_path


def _make_autopsy_files(tmp_path: Path, n_valid: int, n_bad: int) -> tuple[Path, Path]:
    md = tmp_path / "data_forensic_autopsy.md"
    md.write_text(
        "# Forensic Data Autopsy\n\n"
        "## 1. Evidence Stratification & Registry Coverage\nTiered across RCT, cohort, and case reports.\n\n"
        "## 2. Censoring, Missingness & Unit / Baseline Drift\nCensoring rate 12%, 2 unit conversions standardized.\n\n"
        "## 3. False-Positive Contamination & Exact Span Quarantine Audit\nHallucinated rows quarantined.\n\n"
        "## 4. Split Strategy, Shortcut Risk & Applicability Domain Implications\nCluster-disjoint split.\n",
        encoding="utf-8",
    )
    mj = tmp_path / "autopsy_metrics.json"
    mj.write_text(json.dumps({
        "total_raw_records": n_valid + n_bad,
        "verified_records": n_valid,
        "quarantined_records": n_bad,
        "censoring_rate": 0.12,
        "false_positive_contamination_rate": round(n_bad / (n_valid + n_bad), 4),
        "unit_or_baseline_drift_count": 2,
        "tombstone_count": 0,
        "evidence_tier_counts": {"tier1_rct": 30, "tier2_cohort": 30, "tier3_case": 30},
    }, indent=2), encoding="utf-8")
    return md, mj


def _make_split_manifest(tmp_path: Path, leaky: bool = False, temporal_bad: bool = False) -> Path:
    rows = ["record_id\tcluster_id\tsplit\tyear"]
    for i in range(60):
        rows.append(f"CUR-{i:04d}\tCL_{i // 5:02d}\ttrain\t2021")
    for i in range(60, 75):
        cid = "CL_00" if (leaky and i == 60) else f"CL_{i // 5:02d}"
        yr = 2020 if (temporal_bad and i == 60) else 2023
        rows.append(f"CUR-{i:04d}\t{cid}\tval\t{yr}")
    for i in range(75, 90):
        rows.append(f"CUR-{i:04d}\tCL_{i // 5:02d}\ttest\t2025")
    p = tmp_path / ("leaky_splits.tsv" if leaky else ("temporal_bad.tsv" if temporal_bad else "splits.tsv"))
    p.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return p


def test_d010_paid_api_rejected_and_owner_override_allowed(tmp_path: Path):
    study_dir = tmp_path / "study_paid_fail"
    cfg_bad = _make_base_config(tmp_path, allow_paid_external_api=True, model_provider="openai_api")
    rc, res = run_cli(CTRL, "init", "--root", str(study_dir), "--config", str(cfg_bad))
    assert rc == 2 and res["ok"] is False and "D010 BLOCKED" in res["error"]
    assert not (study_dir / "state.json").exists()

    # Even with allow_paid_external_api=False, declaring a paid provider fails closed
    cfg_sneaky = _make_base_config(tmp_path, allow_paid_external_api=False, model_provider="anthropic_claude_api")
    rc2, res2 = run_cli(CTRL, "init", "--root", str(tmp_path / "study_sneaky"), "--config", str(cfg_sneaky))
    assert rc2 == 2 and "D010 BLOCKED" in res2["error"]

    # Explicit structured Owner override passes
    cfg_override = _make_base_config(
        tmp_path,
        allow_paid_external_api=True,
        model_provider="openai_api",
        owner_paid_api_override_approval={
            "approved_by": "Owner",
            "approval_event_id": "e9999",
            "scope": "One-off benchmark comparison",
        },
    )
    rc3, res3 = run_cli(CTRL, "init", "--root", str(tmp_path / "study_override"), "--config", str(cfg_override))
    assert rc3 == 0 and res3["d010"]["owner_override_used"] is True


def test_d009_credentialed_lane3_requires_existing_local_package(tmp_path: Path):
    cfg_missing = _make_base_config(
        tmp_path,
        data_sources=[{
            "source_id": "MIMIC-IV",
            "spdx_lane": "lane3_restricted_or_dua",
            "spdx_license": "PhysioNet-Credentialed-Health-Data-1.5.0",
            "dua_required": True,
            "local_authorized_path": str(tmp_path / "missing_mimic_dir"),
        }],
    )
    rc, res = run_cli(CTRL, "init", "--root", str(tmp_path / "s_mimic_fail"), "--config", str(cfg_missing))
    assert rc == 2 and "D009 BLOCKED" in res["error"]

    local_pkg = tmp_path / "lane3_mimic_authorized"
    local_pkg.mkdir()
    cfg_ok = _make_base_config(
        tmp_path,
        data_sources=[{
            "source_id": "MIMIC-IV",
            "spdx_lane": "lane3_restricted_or_dua",
            "spdx_license": "PhysioNet-Credentialed-Health-Data-1.5.0",
            "dua_required": True,
            "local_authorized_path": str(local_pkg),
        }],
    )
    rc2, res2 = run_cli(CTRL, "init", "--root", str(tmp_path / "s_mimic_ok"), "--config", str(cfg_ok))
    assert rc2 == 0 and res2["d009"]["passed"] is True


def test_acc03_lane_cross_contamination_blocked_100pct(tmp_path: Path):
    study_dir = tmp_path / "study_lane"
    cfg = _make_base_config(tmp_path)
    assert run_cli(CTRL, "init", "--root", str(study_dir), "--config", str(cfg))[0] == 0

    mixed = tmp_path / "mixed_lane1.tsv"
    mixed.write_text(
        "record_id\tsource_dataset\tspdx_lane\tspdx_license\tdua_required\tstatus\n"
        "R1\tOpenDB\tlane1_open_commercial\tCC-BY-4.0\tfalse\tverified\n"
        "R2\tMIMIC-IV\tlane3_restricted_or_dua\tPhysioNet-DUA\ttrue\tverified\n"
        "R3\tCCBYNC_DB\tlane3_restricted_or_dua\tCC-BY-NC-4.0\tfalse\tverified\n"
        "R4\tQuarantinedDB\tlane4_quarantine_and_errata\tQuarantined\tfalse\tquarantined\n",
        encoding="utf-8",
    )
    rc, res = run_cli(CTRL, "check-lanes", "--root", str(study_dir), "--input", str(mixed), "--target-lane", "lane1_open_commercial")
    assert rc == 2 and res["ok"] is False and "ACC-03" in res["error"]
    audit = json.loads((study_dir / "audits" / "lanes_audit.json").read_text(encoding="utf-8"))
    assert audit["violations_count"] == 3


def test_acc04_exact_span_quarantine_and_strict_block(tmp_path: Path):
    study_dir = tmp_path / "study_prov"
    cfg = _make_base_config(tmp_path)
    assert run_cli(CTRL, "init", "--root", str(study_dir), "--config", str(cfg))[0] == 0
    corpus, cands = _make_corpus_and_candidates(tmp_path, n_valid=90, n_hallucinated=5)

    # Strict mode blocks non-zero when hallucinated rows exist
    rc_strict, res_strict = run_cli(
        CTRL, "verify-provenance", "--root", str(study_dir),
        "--candidates", str(cands), "--source-corpus-dir", str(corpus), "--strict",
    )
    assert rc_strict == 2 and "ACC-04 STRICT BLOCKED" in res_strict["error"]

    # Non-strict mode separates verified (90) from quarantined (5) cleanly
    rc, res = run_cli(
        CTRL, "verify-provenance", "--root", str(study_dir),
        "--candidates", str(cands), "--source-corpus-dir", str(corpus),
    )
    assert rc == 0 and res["verified_count"] == 90 and res["quarantined_count"] == 5
    verified_lines = (study_dir / "canonical" / "verified_records.jsonl").read_text(encoding="utf-8").splitlines()
    quar_lines = (study_dir / "quarantine" / "unverified_quarantine.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(verified_lines) == 90 and len(quar_lines) == 5
    assert all("CUR-BAD-" not in ln for ln in verified_lines)


def test_acc05_acc06_acc08_d011_d012_full_lifecycle_and_http_workbench(tmp_path: Path):
    study_dir = tmp_path / "study_full"
    cfg = _make_base_config(tmp_path)
    assert run_cli(CTRL, "init", "--root", str(study_dir), "--config", str(cfg))[0] == 0

    # Provenance + lanes + autopsy
    corpus, cands = _make_corpus_and_candidates(tmp_path, n_valid=90, n_hallucinated=4)
    assert run_cli(CTRL, "verify-provenance", "--root", str(study_dir), "--candidates", str(cands), "--source-corpus-dir", str(corpus))[0] == 0
    can_file = study_dir / "canonical" / "verified_records.jsonl"
    assert run_cli(CTRL, "check-lanes", "--root", str(study_dir), "--input", str(can_file))[0] == 0
    md, mj = _make_autopsy_files(tmp_path, 90, 4)
    assert run_cli(CTRL, "register-autopsy", "--root", str(study_dir), "--md", str(md), "--metrics-json", str(mj))[0] == 0

    # ACC-06: leaky split and temporal leakage are both blocked non-zero
    leaky_sp = _make_split_manifest(tmp_path, leaky=True)
    rc_leak, res_leak = run_cli(CTRL, "audit-splits", "--root", str(study_dir), "--manifest", str(leaky_sp), "--group-col", "cluster_id")
    assert rc_leak == 2 and "SPLIT LEAKAGE" in res_leak["error"]

    tbad_sp = _make_split_manifest(tmp_path, temporal_bad=True)
    rc_tbad, res_tbad = run_cli(
        CTRL, "audit-splits", "--root", str(study_dir), "--manifest", str(tbad_sp),
        "--group-col", "cluster_id", "--time-col", "year", "--enforce-temporal-order",
    )
    assert rc_tbad == 2 and "TEMPORAL LEAKAGE" in res_tbad["error"]

    good_sp = _make_split_manifest(tmp_path)
    rc_sp, res_sp = run_cli(
        CTRL, "audit-splits", "--root", str(study_dir), "--manifest", str(good_sp),
        "--group-col", "cluster_id", "--time-col", "year", "--enforce-temporal-order",
    )
    assert rc_sp == 0 and len(res_sp["split_hash"]) == 64

    # ACC-06: missing baselines fail register-baselines; adding all 3 + AD passes
    m1 = tmp_path / "m1.json"
    m2 = tmp_path / "m2.json"
    m3 = tmp_path / "m3.json"
    ad1 = tmp_path / "ad1.json"
    m1.write_text(json.dumps({"auroc": 0.84, "auprc": 0.72}), encoding="utf-8")
    m2.write_text(json.dumps({"auroc": 0.61, "auprc": 0.45}), encoding="utf-8")
    m3.write_text(json.dumps({"auroc": 0.78, "auprc": 0.66}), encoding="utf-8")
    ad1.write_text(json.dumps({"in_domain": 0.87, "boundary_or_ood": 0.74}), encoding="utf-8")

    assert run_cli(CTRL, "record-run", "--root", str(study_dir), "--entry", "lgbm_full", "--baseline-role", "fair_full_feature_tabular", "--metrics-json", str(m1), "--ad-metrics-json", str(ad1))[0] == 0
    assert run_cli(CTRL, "register-baselines", "--root", str(study_dir))[0] == 2
    assert run_cli(CTRL, "record-run", "--root", str(study_dir), "--entry", "prior_shortcut", "--baseline-role", "zero_feature_shortcut_prior", "--metrics-json", str(m2))[0] == 0
    assert run_cli(CTRL, "record-run", "--root", str(study_dir), "--entry", "ablation_no_kg", "--baseline-role", "submodule_ablation", "--metrics-json", str(m3))[0] == 0
    assert run_cli(CTRL, "register-baselines", "--root", str(study_dir))[0] == 0

    # ACC-05 + D011: init 80-item stratified sample and test live loopback HTTP workbench
    rc_bi, res_bi = run_cli(CTRL, "blind-qc-init", "--root", str(study_dir), "--n-samples", "80", "--seed", "42")
    assert rc_bi == 0 and res_bi["target_n"] == 80

    server = blind_qc_workbench.make_workbench_server(study_dir, host="127.0.0.1", port=0, bootstrap_iters=1000)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        # GET / serves HTML UI
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/") as resp:
            assert resp.status == 200 and "text/html" in resp.headers.get("Content-Type", "")

        # GET /api/state returns 80 items in single_rater mode
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state") as resp:
            st_data = json.loads(resp.read().decode("utf-8"))
        assert st_data["target_n"] == 80 and st_data["mode"] == "single_rater"

        # Submit 79 verdicts (1 short of 80): finalize and freeze MUST hard-block!
        verdicts_79 = [
            {
                "sample_id": item["sample_id"],
                "verdict": "curation_error" if idx in (5, 20) else ("minor_boundary_issue" if idx == 10 else "exact_correct"),
                "reviewer": "Owner",
                "note": "Checked against exact span" if idx in (5, 20) else "",
            }
            for idx, item in enumerate(st_data["items"][:79])
        ]
        req79 = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/verdict",
            data=json.dumps({"verdicts": verdicts_79}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req79) as resp:
            sub79 = json.loads(resp.read().decode("utf-8"))
        assert sub79["signed_count"] == 79

        # Partial finalize returns HTTP 400 without allow_partial
        req_fin_fail = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/finalize",
            data=json.dumps({"bootstrap_iters": 1000}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(req_fin_fail)
        assert exc_info.value.code == 400

        # Submit 80th verdict -> single-rater finalize succeeds with agreement_kind == human_vs_system and cohens_kappa == None!
        last_item = st_data["items"][79]
        req80 = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/verdict",
            data=json.dumps({"sample_id": last_item["sample_id"], "verdict": "exact_correct", "reviewer": "Owner"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req80) as resp:
            assert json.loads(resp.read().decode("utf-8"))["signed_count"] == 80

        req_fin_single = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/finalize",
            data=json.dumps({"bootstrap_iters": 10000}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_fin_single) as resp:
            rep_single = json.loads(resp.read().decode("utf-8"))["report"]
        assert rep_single["mode"] == "single_rater"
        assert rep_single["agreement_kind"] == "human_vs_system"
        assert rep_single["dual_rater"]["cohens_kappa"] is None
        assert rep_single["human_vs_system"]["agreement_kind"] == "human_vs_system"
        assert rep_single["signed_count"] == 80 and rep_single["meets_min_samples"] is True
        assert rep_single["stratified_bootstrap_95_ci"]["iterations"] == 10000
        assert rep_single["curation_errors_tombstoned"] == 2
        tomb_text = (study_dir / "blind_qc" / "errata_tombstones.tsv").read_text(encoding="utf-8")
        assert "HUMAN_BLIND_QC_CURATION_ERROR" in tomb_text

        # D011 dual-human extension: export Rater-2 pack (0 Rater-1 leakage!), import Rater-2, get human_vs_human kappa + adjudication queue!
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/export-rater2") as resp:
            r2_pack = json.loads(resp.read().decode("utf-8"))
        assert r2_pack["rater1_answers_stripped"] is True and r2_pack["verdicts"] == {}
        assert "Owner" not in json.dumps(r2_pack)

        r2_verdicts = {}
        for idx, item in enumerate(r2_pack["items"]):
            # Disagree on idx == 20 and idx == 30 to test adjudication queue & non-trivial kappa
            if idx == 5:
                v = "curation_error"
            elif idx == 10:
                v = "minor_boundary_issue"
            elif idx == 30:
                v = "source_ambiguous"
            else:
                v = "exact_correct"
            r2_verdicts[item["sample_id"]] = {"verdict": v, "reviewer": "StudentB", "note": "Independent review"}

        req_r2 = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/import-rater2",
            data=json.dumps({"reviewer": "StudentB", "verdicts": r2_verdicts}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_r2) as resp:
            assert json.loads(resp.read().decode("utf-8"))["mode_ready"] == "dual_human"

        req_fin_dual = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/finalize",
            data=json.dumps({"bootstrap_iters": 10000}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_fin_dual) as resp:
            rep_dual = json.loads(resp.read().decode("utf-8"))["report"]
        assert rep_dual["mode"] == "dual_human"
        assert rep_dual["agreement_kind"] == "human_vs_human"
        assert rep_dual["dual_rater"]["agreement_kind"] == "human_vs_human"
        assert rep_dual["dual_rater"]["paired_count"] == 80
        assert rep_dual["dual_rater"]["cohens_kappa"] is not None and 0.0 < rep_dual["dual_rater"]["cohens_kappa"] < 1.0
        assert rep_dual["dual_rater"]["adjudication_count"] == 2
    finally:
        server.shutdown()
        server.server_close()

    # ACC-06: calling blind-test BEFORE freeze MUST hard-block and keep test_looks == 0!
    test_m = tmp_path / "locked_test_metrics.json"
    test_m.write_text(json.dumps({"auroc": 0.82, "auprc": 0.70}), encoding="utf-8")
    rc_early, res_early = run_cli(CTRL, "blind-test", "--root", str(study_dir), "--eval-metrics-json", str(test_m))
    assert rc_early == 2 and "BLIND-TEST BLOCKED" in res_early["error"]
    assert json.loads((study_dir / "state.json").read_text(encoding="utf-8"))["test_looks"] == 0

    # Export isolated E1.5 brief (refuses targeting report.md inside study root)
    rc_bad_e15, _ = run_cli(CTRL, "export", "--root", str(study_dir), "--e15-brief", str(study_dir / "report.md"))
    assert rc_bad_e15 == 2
    e15_path = tmp_path / "e15_brief.md"
    rc_e15, res_e15 = run_cli(CTRL, "export", "--root", str(study_dir), "--e15-brief", str(e15_path))
    assert rc_e15 == 0 and res_e15["test_looks"] == 0

    # Strictly read-only snapshot creates ZERO files (no .meddata.lock!)
    before_files = sorted(str(p.relative_to(study_dir)) for p in study_dir.rglob("*"))
    rc_snap, snap = run_cli(CTRL, "snapshot", "--root", str(study_dir))
    after_files = sorted(str(p.relative_to(study_dir)) for p in study_dir.rglob("*"))
    assert rc_snap == 0 and snap["read_only"] is True and before_files == after_files

    # Two-step signed pretest-check + freeze + single-shot blind-test + second blind-test blocked!
    rc_ptc, _ = run_cli(
        CTRL, "pretest-check", "--root", str(study_dir),
        "--reviewer", "Reviewer-QA", "--verdict", "pass", "--summary", "T2 PASS verified",
        "--expect-snapshot-digest", snap["snapshot_digest"],
        "--expect-split-hash", snap["split_hash"],
        "--expect-blind-qc-sha256", snap["blind_qc_report_sha256"],
        "--qa-message-id", "msg_t2_001",
    )
    assert rc_ptc == 0

    rc_frz, res_frz = run_cli(
        CTRL, "freeze", "--root", str(study_dir),
        "--entries", "lgbm_full,prior_shortcut,ablation_no_kg",
        "--statement", "Owner Gate 3 freeze approved",
        "--e15-message-id", "msg_e15_001",
        "--e15-summary", "E1.5 PASS",
    )
    assert rc_frz == 0 and res_frz["status"] == "frozen" and res_frz["test_looks"] == 0

    rc_bt1, res_bt1 = run_cli(CTRL, "blind-test", "--root", str(study_dir), "--eval-metrics-json", str(test_m))
    assert rc_bt1 == 0 and res_bt1["test_looks"] == 1

    # Second blind-test MUST be blocked
    rc_bt2, res_bt2 = run_cli(CTRL, "blind-test", "--root", str(study_dir), "--eval-metrics-json", str(test_m))
    assert rc_bt2 == 2 and "already consumed" in res_bt2["error"]

    rc_fin, res_fin = run_cli(CTRL, "finalize", "--root", str(study_dir))
    assert rc_fin == 0 and res_fin["status"] == "finalized"

    # ACC-08: Track-P zero-drift static portal (build + verify + 1-row tamper fails non-zero!)
    portal_dir = tmp_path / "portal_dist"
    rc_pb, res_pb = run_cli(PORTAL, "build", "--input", str(can_file), "--out", str(portal_dir), "--study-id", "test_medai4s_01")
    assert rc_pb == 0 and res_pb["row_count"] == 90
    assert run_cli(PORTAL, "verify", "--portal-dir", str(portal_dir), "--frozen-table", str(can_file))[0] == 0

    # Tamper 1 row inside portal_data.json -> verify exits non-zero
    pd_path = portal_dir / "portal_data.json"
    pd_orig_bytes = pd_path.read_bytes()
    pd_doc = json.loads(pd_orig_bytes.decode("utf-8"))
    pd_doc["rows"][0]["claim_summary"] = "TAMPERED_VALUE"
    pd_path.write_text(json.dumps(pd_doc, indent=2), encoding="utf-8", newline="\n")
    rc_tamper, res_tamper = run_cli(PORTAL, "verify", "--portal-dir", str(portal_dir), "--frozen-table", str(can_file))
    assert rc_tamper == 2 and "ACC-08 ZERO-DRIFT VERIFICATION FAILED" in res_tamper["error"]
    # Restore clean portal bytes before release packaging
    pd_path.write_bytes(pd_orig_bytes)
    assert run_cli(PORTAL, "verify", "--portal-dir", str(portal_dir), "--frozen-table", str(can_file))[0] == 0

    # D012: package-release blocks ZENODO_TOKEN in env, succeeds cleanly without tokens with [ZENODO_DOI_PENDING]
    rel_dir = tmp_path / "release_bundle"
    rc_tok, res_tok = run_cli(
        CTRL, "package-release", "--root", str(study_dir),
        "--frozen-lane1", str(can_file), "--out-dir", str(rel_dir), "--portal-dir", str(portal_dir),
        env_extra={"ZENODO_TOKEN": "fake_token_1234567890abcdef"},
    )
    assert rc_tok == 2 and "D012 BLOCKED" in res_tok["error"]

    rc_rel, res_rel = run_cli(
        CTRL, "package-release", "--root", str(study_dir),
        "--frozen-lane1", str(can_file), "--out-dir", str(rel_dir), "--portal-dir", str(portal_dir),
    )
    assert rc_rel == 0 and res_rel["zenodo_doi"] == "[ZENODO_DOI_PENDING]" and res_rel["zenodo_doi_pending"] is True
    assert Path(res_rel["zip_path"]).is_file()
    with zipfile.ZipFile(res_rel["zip_path"]) as zf:
        names = set(zf.namelist())
        assert "RELEASE_MANIFEST.json" in names and "MANUAL_RELEASE_CHECKLIST.md" in names
        assert "portal_dist/portal_manifest.json" in names


def test_math_wilson_jeffreys_kappa_sanity():
    w_lo, w_hi = wilson_ci(72, 80)
    j_lo, j_hi = jeffreys_beta_ci(72, 80)
    assert 0.80 < w_lo < 0.85 and 0.94 < w_hi < 0.97
    assert 0.80 < j_lo < 0.85 and 0.94 < j_hi < 0.97
    assert abs(cohens_kappa(["a", "a", "b", "b"], ["a", "a", "b", "b"]) - 1.0) < 1e-9
    k_part = cohens_kappa(["a", "a", "b", "b", "a"], ["a", "b", "b", "b", "a"])
    assert k_part is not None and 0.5 < k_part < 0.7


def test_install_py_registers_med_ai4s_experiment_in_sandbox(tmp_path: Path):
    target = tmp_path / "sandbox_skills"
    backup = tmp_path / "sandbox_backups"
    r1 = subprocess.run(
        [sys.executable, str(INSTALL), "--skill", "med-ai4s-experiment", "--target", str(target), "--backup-root", str(backup)],
        capture_output=True, text=True, check=False,
    )
    assert r1.returncode == 0, r1.stdout + r1.stderr
    r2 = subprocess.run(
        [sys.executable, str(INSTALL), "--skill", "med-ai4s-experiment", "--verify", "--target", str(target)],
        capture_output=True, text=True, check=False,
    )
    assert r2.returncode == 0, r2.stdout + r2.stderr
    assert (target / "med-ai4s-experiment" / "SKILL.md").is_file()
    assert not (target / "med-ai4s-experiment" / "tests").exists()


def test_ui_assets_offline_xss_safe_and_contract_complete():
    import re
    assets = SKILL_ROOT / "assets"
    bqc_html = (assets / "blind_qc_ui.html").read_text(encoding="utf-8")
    portal_html = (assets / "portal_template.html").read_text(encoding="utf-8")

    for name, html in (("blind_qc_ui.html", bqc_html), ("portal_template.html", portal_html)):
        raw = (assets / name).read_bytes()
        assert b"\r\n" not in raw, f"{name} must use LF line endings"
        ext_urls = re.findall(r"https?://[^\s\"'<>]+", html)
        assert not ext_urls, f"{name} must be 100% offline with zero external CDN URLs: {ext_urls}"
        assert "innerHTML" not in html, f"{name} must use XSS-safe DOM APIs, not innerHTML"

    for token in (
        "/api/state",
        "/api/verdict",
        "/api/export-rater2",
        "/api/import-rater2",
        "/api/finalize",
        "human_vs_system",
        "human_vs_human",
        "exact_correct",
        "minor_boundary_issue",
        "curation_error",
        "source_ambiguous",
    ):
        assert token in bqc_html, f"blind_qc_ui.html missing contract token: {token}"

    for token in (
        "__STUDY_TITLE__",
        "__STUDY_ID__",
        "portal_data.json",
        "portal_manifest.json",
        "canonical_rows_sha256",
        "row_count",
    ):
        assert token in portal_html, f"portal_template.html missing contract token: {token}"
