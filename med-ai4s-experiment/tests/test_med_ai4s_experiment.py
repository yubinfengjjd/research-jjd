"""Comprehensive pytest suite for med-ai4s-experiment (ACC-03/04/05/06/08, D009/D010/D011/D012, T4-R2 BLOCKER 1-5, install.py)."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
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
from meddata_core.release import check_structured_file_gate  # noqa: E402


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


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


def _make_base_config(tmp_path: Path, name: str = "study-config.json", **overrides) -> Path:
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
            "bootstrap_iters": 10000,
        },
        "tracked_code_files": [],
    }
    cfg.update(overrides)
    p = tmp_path / name
    p.write_text(json.dumps(cfg, indent=2), encoding="utf-8", newline="\n")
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
        (corpus / fname).write_text(body, encoding="utf-8", newline="\n")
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
    cand_path.write_text("\n".join(json.dumps(r) for r in cands) + "\n", encoding="utf-8", newline="\n")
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
        newline="\n",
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
    }, indent=2), encoding="utf-8", newline="\n")
    return md, mj


def _make_split_manifest(tmp_path: Path, leaky: bool = False, temporal_bad: bool = False, target_path: Path | None = None) -> Path:
    rows = ["record_id\tcluster_id\tsplit\tyear"]
    for i in range(60):
        rows.append(f"CUR-{i:04d}\tCL_{i // 5:02d}\ttrain\t2021")
    for i in range(60, 75):
        cid = "CL_00" if (leaky and i == 60) else f"CL_{i // 5:02d}"
        yr = 2020 if (temporal_bad and i == 60) else 2023
        rows.append(f"CUR-{i:04d}\t{cid}\tval\t{yr}")
    for i in range(75, 90):
        rows.append(f"CUR-{i:04d}\tCL_{i // 5:02d}\ttest\t2025")
    p = target_path or (tmp_path / ("leaky_splits.tsv" if leaky else ("temporal_bad.tsv" if temporal_bad else "splits.tsv")))
    p.write_text("\n".join(rows) + "\n", encoding="utf-8", newline="\n")
    return p


def test_d010_paid_api_rejected_and_owner_override_allowed(tmp_path: Path):
    study_dir = tmp_path / "study_paid_fail"
    cfg_bad = _make_base_config(tmp_path, "cfg_bad.json", allow_paid_external_api=True, model_provider="openai_api")
    rc, res = run_cli(CTRL, "init", "--root", str(study_dir), "--config", str(cfg_bad))
    assert rc == 2 and res["ok"] is False and "D010 BLOCKED" in res["error"]
    assert not (study_dir / "state.json").exists()

    cfg_sneaky = _make_base_config(tmp_path, "cfg_sneaky.json", allow_paid_external_api=False, model_provider="anthropic_claude_api")
    rc2, res2 = run_cli(CTRL, "init", "--root", str(tmp_path / "study_sneaky"), "--config", str(cfg_sneaky))
    assert rc2 == 2 and "D010 BLOCKED" in res2["error"]

    cfg_override = _make_base_config(
        tmp_path,
        "cfg_override.json",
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


def test_d009_blocker3_empty_dir_spoofed_card_zero_byte_rejected_and_valid_package_passes(tmp_path: Path):
    hub = tmp_path / "hub"
    hub.mkdir()
    (hub / "REGISTRY.json").write_text(json.dumps({
        "datasets": [
            {"dataset_id": "MIMIC-IV", "spdx_lane": "lane3_restricted_or_dua", "dua_required": True}
        ]
    }, indent=2), encoding="utf-8", newline="\n")

    # 1. Empty directory as local_authorized_path -> exit 2
    empty_dir = tmp_path / "empty_mimic"
    empty_dir.mkdir()
    cfg_empty = _make_base_config(
        tmp_path, "cfg_empty.json",
        data_sources=[{
            "source_id": "MIMIC-IV",
            "spdx_lane": "lane3_restricted_or_dua",
            "spdx_license": "PhysioNet-Credentialed-Health-Data-1.5.0",
            "dua_required": True,
            "local_authorized_path": str(empty_dir),
        }],
    )
    rc_e, res_e = run_cli(CTRL, "init", "--root", str(tmp_path / "s_empty"), "--config", str(cfg_empty), "--hub-root", str(hub))
    assert rc_e == 2 and "DATASET_CARD.yaml" in res_e["error"]

    # 2. Spoofed cohort (Cohort-A card pretending to be MIMIC-IV) -> exit 2
    spoof_dir = tmp_path / "spoof_cohort"
    spoof_dir.mkdir()
    data_bytes = b"subject_id,age\n1,65\n"
    (spoof_dir / "cohort.csv").write_bytes(data_bytes)
    (spoof_dir / "DATASET_CARD.yaml").write_text(
        f'dataset_id: "OTHER-COHORT"\n'
        f'spdx_lane: "lane3_restricted_or_dua"\n'
        f'files:\n'
        f'  - path: "cohort.csv"\n'
        f'    sha256: "{_sha256_bytes(data_bytes)}"\n',
        encoding="utf-8",
        newline="\n",
    )
    cfg_spoof = _make_base_config(
        tmp_path, "cfg_spoof.json",
        data_sources=[{
            "source_id": "MIMIC-IV",
            "spdx_lane": "lane3_restricted_or_dua",
            "spdx_license": "PhysioNet-Credentialed-Health-Data-1.5.0",
            "dua_required": True,
            "local_authorized_path": str(spoof_dir),
        }],
    )
    rc_sp, res_sp = run_cli(CTRL, "init", "--root", str(tmp_path / "s_spoof"), "--config", str(cfg_spoof), "--hub-root", str(hub))
    assert rc_sp == 2 and "does not match requested source_id" in res_sp["error"]

    # 3. Zero-byte data file -> exit 2
    zero_dir = tmp_path / "zero_mimic"
    zero_dir.mkdir()
    (zero_dir / "patients.csv").write_bytes(b"")
    (zero_dir / "DATASET_CARD.yaml").write_text(
        f'dataset_id: "MIMIC-IV"\n'
        f'spdx_lane: "lane3_restricted_or_dua"\n'
        f'files:\n'
        f'  - path: "patients.csv"\n'
        f'    sha256: "{_sha256_bytes(b"")}"\n',
        encoding="utf-8",
        newline="\n",
    )
    cfg_zero = _make_base_config(
        tmp_path, "cfg_zero.json",
        data_sources=[{
            "source_id": "MIMIC-IV",
            "spdx_lane": "lane3_restricted_or_dua",
            "spdx_license": "PhysioNet-Credentialed-Health-Data-1.5.0",
            "dua_required": True,
            "local_authorized_path": str(zero_dir),
        }],
    )
    rc_z, res_z = run_cli(CTRL, "init", "--root", str(tmp_path / "s_zero"), "--config", str(cfg_zero), "--hub-root", str(hub))
    assert rc_z == 2 and "0 bytes" in res_z["error"]

    # 4. Valid synthetic lane3 authorized package (matching REGISTRY.json + DATASET_CARD.yaml + non-empty SHA-256 verified file) -> exit 0
    ok_dir = tmp_path / "valid_mimic"
    ok_dir.mkdir()
    payload = b"subject_id,hadm_id,mortality\n1001,2001,0\n1002,2002,1\n"
    (ok_dir / "patients.csv").write_bytes(payload)
    (ok_dir / "DATASET_CARD.yaml").write_text(
        f'dataset_id: "MIMIC-IV"\n'
        f'spdx_lane: "lane3_restricted_or_dua"\n'
        f'files:\n'
        f'  - path: "patients.csv"\n'
        f'    sha256: "{_sha256_bytes(payload)}"\n',
        encoding="utf-8",
        newline="\n",
    )
    cfg_ok = _make_base_config(
        tmp_path, "cfg_ok.json",
        data_sources=[{
            "source_id": "MIMIC-IV",
            "spdx_lane": "lane3_restricted_or_dua",
            "spdx_license": "PhysioNet-Credentialed-Health-Data-1.5.0",
            "dua_required": True,
            "local_authorized_path": str(ok_dir),
        }],
    )
    rc_ok, res_ok = run_cli(CTRL, "init", "--root", str(tmp_path / "s_ok"), "--config", str(cfg_ok), "--hub-root", str(hub))
    assert rc_ok == 0 and res_ok["d009"]["passed"] is True
    assert res_ok["d009"]["checked_sources"][0]["lane3_verification"]["verified_files_count"] == 1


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
        newline="\n",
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

    rc_strict, res_strict = run_cli(
        CTRL, "verify-provenance", "--root", str(study_dir),
        "--candidates", str(cands), "--source-corpus-dir", str(corpus), "--strict",
    )
    assert rc_strict == 2 and "ACC-04 STRICT BLOCKED" in res_strict["error"]

    rc, res = run_cli(
        CTRL, "verify-provenance", "--root", str(study_dir),
        "--candidates", str(cands), "--source-corpus-dir", str(corpus),
    )
    assert rc == 0 and res["verified_count"] == 90 and res["quarantined_count"] == 5
    verified_lines = (study_dir / "canonical" / "verified_records.jsonl").read_text(encoding="utf-8").splitlines()
    quar_lines = (study_dir / "quarantine" / "unverified_quarantine.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(verified_lines) == 90 and len(quar_lines) == 5
    assert all("CUR-BAD-" not in ln for ln in verified_lines)


def test_blocker1_blocker2_blocker4_blocker5_full_lifecycle(tmp_path: Path):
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

    # ACC-06 splits + baselines
    leaky_sp = _make_split_manifest(tmp_path, leaky=True)
    assert run_cli(CTRL, "audit-splits", "--root", str(study_dir), "--manifest", str(leaky_sp), "--group-col", "cluster_id")[0] == 2
    tbad_sp = _make_split_manifest(tmp_path, temporal_bad=True)
    assert run_cli(CTRL, "audit-splits", "--root", str(study_dir), "--manifest", str(tbad_sp), "--group-col", "cluster_id", "--time-col", "year", "--enforce-temporal-order")[0] == 2

    good_sp = _make_split_manifest(tmp_path)
    rc_sp, res_sp = run_cli(
        CTRL, "audit-splits", "--root", str(study_dir), "--manifest", str(good_sp),
        "--group-col", "cluster_id", "--time-col", "year", "--enforce-temporal-order",
    )
    assert rc_sp == 0 and len(res_sp["split_hash"]) == 64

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

    # BLOCKER 4: Blind QC hardened rules
    rc_bi, res_bi = run_cli(CTRL, "blind-qc-init", "--root", str(study_dir), "--n-samples", "80", "--seed", "42")
    assert rc_bi == 0 and res_bi["target_n"] == 80

    # Smuggling secondary_verdict in Rater-1 submit MUST fail exit 2
    smuggle_f = tmp_path / "smuggle_r1.json"
    smuggle_f.write_text(json.dumps([{"sample_id": "QC-0001", "verdict": "exact_correct", "secondary_verdict": "exact_correct", "reviewer": "Owner"}]), encoding="utf-8")
    rc_smg, res_smg = run_cli(CTRL, "blind-qc-submit", "--root", str(study_dir), "--verdicts-json", str(smuggle_f))
    assert rc_smg == 2 and "D011 BLOCKED" in res_smg["error"]

    # --allow-partial flag removed (argparse exit 2)
    rc_ap, _ = run_cli(CTRL, "blind-qc-finalize", "--root", str(study_dir), "--allow-partial")
    assert rc_ap == 2

    server = blind_qc_workbench.make_workbench_server(study_dir, host="127.0.0.1", port=0, bootstrap_iters=10000)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state") as resp:
            st_data = json.loads(resp.read().decode("utf-8"))
        assert st_data["target_n"] == 80 and st_data["mode"] == "single_rater"

        # Submit 79 verdicts -> blind-qc-status OK, blind-qc-finalize ALWAYS exit 2 (NO report written)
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
            assert json.loads(resp.read().decode("utf-8"))["signed_count"] == 79

        rc_bst, res_bst = run_cli(CTRL, "blind-qc-status", "--root", str(study_dir))
        assert rc_bst == 0 and res_bst["signed_count"] == 79 and res_bst["remaining_to_min"] == 1 and res_bst["meets_min_samples"] is False

        rc_79_fin, res_79_fin = run_cli(CTRL, "blind-qc-finalize", "--root", str(study_dir))
        assert rc_79_fin == 2 and "79/80" in res_79_fin["error"]
        assert not (study_dir / "blind_qc" / "blind_qc_report.json").exists()

        # Submit 80th verdict
        last_item = st_data["items"][79]
        req80 = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/verdict",
            data=json.dumps({"sample_id": last_item["sample_id"], "verdict": "exact_correct", "reviewer": "Owner"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req80) as resp:
            assert json.loads(resp.read().decode("utf-8"))["signed_count"] == 80

        # bootstrap_iters < 10000 MUST fail exit 2
        rc_b1, res_b1 = run_cli(CTRL, "blind-qc-finalize", "--root", str(study_dir), "--bootstrap-iters", "1")
        assert rc_b1 == 2 and "bootstrap_iters >= 10000" in res_b1["error"]

        # Single-rater formal finalize (10,000 iters) -> exit 0, human_vs_system, cohens_kappa is None, clean_release strips 2 tombstones (90 -> 88)
        rc_fin_s, res_fin_s = run_cli(CTRL, "blind-qc-finalize", "--root", str(study_dir))
        assert rc_fin_s == 0
        rep_single = res_fin_s["report"]
        assert rep_single["mode"] == "single_rater"
        assert rep_single["agreement_kind"] == "human_vs_system"
        assert rep_single["dual_rater"]["cohens_kappa"] is None
        assert rep_single["stratified_bootstrap_95_ci"]["iterations"] == 10000
        assert res_fin_s["excluded_tombstone_count"] == 2
        assert res_fin_s["clean_release_row_count"] == 88

        # Dual-human extension: export Rater-2 pack -> reject same reviewer ID ("Owner") -> reject bad bundle SHA -> accept independent StudentB!
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/export-rater2") as resp:
            r2_pack = json.loads(resp.read().decode("utf-8"))
        assert r2_pack["rater1_answers_stripped"] is True and len(r2_pack["export_bundle_sha256"]) == 64
        assert "Owner" not in json.dumps(r2_pack)

        r2_verdicts = {}
        for idx, item in enumerate(r2_pack["items"]):
            v = "curation_error" if idx == 5 else ("minor_boundary_issue" if idx == 10 else ("source_ambiguous" if idx == 30 else "exact_correct"))
            r2_verdicts[item["sample_id"]] = {"verdict": v, "reviewer": "StudentB", "note": "Independent"}

        # Colliding reviewer ID "Owner" -> exit 2
        bad_r2_same = tmp_path / "r2_same.json"
        bad_r2_same.write_text(json.dumps({
            "export_bundle_sha256": r2_pack["export_bundle_sha256"],
            "reviewer": "Owner",
            "verdicts": {k: {"verdict": v["verdict"], "reviewer": "Owner"} for k, v in r2_verdicts.items()},
        }), encoding="utf-8")
        rc_same, res_same = run_cli(CTRL, "blind-qc-import-rater2", "--root", str(study_dir), "--rater2-json", str(bad_r2_same))
        assert rc_same == 2 and "collides with Rater-1" in res_same["error"]

        # Valid independent StudentB with matching export_bundle_sha256 -> HTTP 200 & real kappa
        req_r2 = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/import-rater2",
            data=json.dumps({
                "export_bundle_sha256": r2_pack["export_bundle_sha256"],
                "reviewer": "StudentB",
                "verdicts": r2_verdicts,
            }).encode("utf-8"),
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
        assert rep_dual["dual_rater"]["cohens_kappa"] is not None and 0.0 < rep_dual["dual_rater"]["cohens_kappa"] < 1.0
        assert rep_dual["dual_rater"]["adjudication_count"] == 2
    finally:
        server.shutdown()
        server.server_close()

    # Valid snapshot -> verify 100% RO zero writes
    before_mtimes = {str(p.relative_to(study_dir)): p.stat().st_mtime_ns for p in sorted(study_dir.rglob("*"))}
    rc_snap, snap = run_cli(CTRL, "snapshot", "--root", str(study_dir))
    after_mtimes = {str(p.relative_to(study_dir)): p.stat().st_mtime_ns for p in sorted(study_dir.rglob("*"))}
    assert rc_snap == 0 and snap["read_only"] is True and before_mtimes == after_mtimes

    # BLOCKER 5: Overwrite good_sp on disk with leaky split -> snapshot (RO!), pretest-check, freeze ALL exit 2!
    good_sp_orig_bytes = good_sp.read_bytes()
    _make_split_manifest(tmp_path, leaky=True, target_path=good_sp)
    mtimes_before_fail_snap = {str(p.relative_to(study_dir)): p.stat().st_mtime_ns for p in sorted(study_dir.rglob("*"))}
    rc_snap_drift, res_snap_drift = run_cli(CTRL, "snapshot", "--root", str(study_dir))
    mtimes_after_fail_snap = {str(p.relative_to(study_dir)): p.stat().st_mtime_ns for p in sorted(study_dir.rglob("*"))}
    assert rc_snap_drift == 2 and "SPLIT MANIFEST DRIFT" in res_snap_drift["error"]
    assert mtimes_before_fail_snap == mtimes_after_fail_snap  # strictly zero disk writes on RO snapshot!

    rc_ptc_drift, _ = run_cli(
        CTRL, "pretest-check", "--root", str(study_dir),
        "--reviewer", "Reviewer-QA", "--verdict", "pass", "--summary", "T2",
        "--expect-snapshot-digest", snap["snapshot_digest"],
        "--expect-split-hash", snap["split_hash"],
        "--qa-message-id", "msg_t2_drift",
    )
    assert rc_ptc_drift == 2

    # Restore clean split bytes -> pretest-check & freeze succeed
    good_sp.write_bytes(good_sp_orig_bytes)
    assert run_cli(
        CTRL, "pretest-check", "--root", str(study_dir),
        "--reviewer", "Reviewer-QA", "--verdict", "pass", "--summary", "T2 PASS",
        "--expect-snapshot-digest", snap["snapshot_digest"],
        "--expect-split-hash", snap["split_hash"],
        "--expect-blind-qc-sha256", snap["blind_qc_report_sha256"],
        "--qa-message-id", "msg_t2_001",
    )[0] == 0

    # Tamper split AFTER pretest-check, BEFORE freeze -> freeze MUST exit 2
    _make_split_manifest(tmp_path, leaky=True, target_path=good_sp)
    assert run_cli(
        CTRL, "freeze", "--root", str(study_dir),
        "--entries", "lgbm_full,prior_shortcut,ablation_no_kg",
        "--statement", "Owner Gate 3", "--e15-message-id", "msg_e15_001",
    )[0] == 2

    # Restore split -> freeze succeeds
    good_sp.write_bytes(good_sp_orig_bytes)
    rc_frz, res_frz = run_cli(
        CTRL, "freeze", "--root", str(study_dir),
        "--entries", "lgbm_full,prior_shortcut,ablation_no_kg",
        "--statement", "Owner Gate 3", "--e15-message-id", "msg_e15_001",
    )
    assert rc_frz == 0 and res_frz["status"] == "frozen" and res_frz["test_looks"] == 0

    # Tamper split AFTER freeze, BEFORE blind-test -> blind-test MUST exit 2 AND preserve test_looks == 0!
    test_m = tmp_path / "locked_test_metrics.json"
    test_m.write_text(json.dumps({"auroc": 0.82, "auprc": 0.70}), encoding="utf-8")
    _make_split_manifest(tmp_path, leaky=True, target_path=good_sp)
    rc_bt_drift, _ = run_cli(CTRL, "blind-test", "--root", str(study_dir), "--eval-metrics-json", str(test_m))
    assert rc_bt_drift == 2
    assert json.loads((study_dir / "state.json").read_text(encoding="utf-8"))["test_looks"] == 0

    # Restore clean split -> single-shot blind-test succeeds, duplicate blocked, finalize succeeds
    good_sp.write_bytes(good_sp_orig_bytes)
    assert run_cli(CTRL, "blind-test", "--root", str(study_dir), "--eval-metrics-json", str(test_m))[0] == 0
    assert run_cli(CTRL, "blind-test", "--root", str(study_dir), "--eval-metrics-json", str(test_m))[0] == 2
    assert run_cli(CTRL, "finalize", "--root", str(study_dir))[0] == 0

    # BLOCKER 1 & BLOCKER 2: Release packaging with tombstone check, portal verify, and zero prose-regex!
    clean_file = study_dir / "canonical" / "clean_release_records.jsonl"
    assert clean_file.is_file()
    portal_dir = tmp_path / "portal_dist"
    rc_pb, res_pb = run_cli(PORTAL, "build", "--input", str(clean_file), "--out", str(portal_dir), "--study-id", "test_medai4s_01")
    assert rc_pb == 0 and res_pb["row_count"] == 88

    # (a) BLOCKER 1: Unstripped verified_records.jsonl still containing 2 tombstoned curation_error rows -> exit 2 & ZERO ZIP!
    rel_tomb_dir = tmp_path / "rel_tomb_fail"
    rc_tomb, res_tomb = run_cli(
        CTRL, "package-release", "--root", str(study_dir),
        "--frozen-lane1", str(can_file), "--out-dir", str(rel_tomb_dir),
    )
    assert rc_tomb == 2 and "tombstoned/curation_error" in res_tomb["error"]
    assert not list(rel_tomb_dir.glob("*.zip"))

    # (b) BLOCKER 1: Tamper 1 cell in portal_data.json -> package-release exits 2 & ZERO ZIP!
    pd_path = portal_dir / "portal_data.json"
    pd_orig = pd_path.read_bytes()
    pd_doc = json.loads(pd_orig.decode("utf-8"))
    pd_doc["rows"][0]["claim_summary"] = "TAMPERED_CELL"
    pd_path.write_text(json.dumps(pd_doc, indent=2), encoding="utf-8", newline="\n")
    rel_tamper_dir = tmp_path / "rel_tamper_fail"
    rc_tp, res_tp = run_cli(
        CTRL, "package-release", "--root", str(study_dir),
        "--frozen-lane1", str(clean_file), "--out-dir", str(rel_tamper_dir), "--portal-dir", str(portal_dir),
    )
    assert rc_tp == 2 and "ACC-08 ZERO-DRIFT VERIFICATION FAILED" in res_tp["error"]
    assert not list(rel_tamper_dir.glob("*.zip"))
    pd_path.write_bytes(pd_orig)

    # (c) BLOCKER 2: Academic prose in README.md mentioning "clinical token sequence, bearer receptor, api_key_free design" MUST PASS exit 0!
    (study_dir / "README.md").write_text(
        "# Study Notes\nWe analyze clinical token sequence representations, bearer receptor binding, and an api_key_free design.\n",
        encoding="utf-8",
        newline="\n",
    )
    # Structured secret key in JSON or forbidden filename fails structured gate
    bad_json = tmp_path / "bad_cfg.json"
    bad_json.write_text(json.dumps({"zenodo_token": "super_secret_token_value"}), encoding="utf-8")
    assert len(check_structured_file_gate(bad_json)) == 1
    bad_env = tmp_path / ".env"
    bad_env.write_text("FOO=bar\n", encoding="utf-8")
    assert len(check_structured_file_gate(bad_env)) == 1
    # ZENODO_TOKEN env var still blocked
    rc_env, _ = run_cli(
        CTRL, "package-release", "--root", str(study_dir),
        "--frozen-lane1", str(clean_file), "--out-dir", str(tmp_path / "rel_env_fail"), "--portal-dir", str(portal_dir),
        env_extra={"ZENODO_TOKEN": "fake_token_1234567890"},
    )
    assert rc_env == 2

    # Clean tombstone-stripped table + verified portal + academic README prose -> exit 0!
    rel_ok_dir = tmp_path / "rel_ok"
    rc_rel, res_rel = run_cli(
        CTRL, "package-release", "--root", str(study_dir),
        "--frozen-lane1", str(clean_file), "--out-dir", str(rel_ok_dir), "--portal-dir", str(portal_dir),
    )
    assert rc_rel == 0 and res_rel["tombstone_leaks"] == 0 and res_rel["portal_verified"] is True
    assert res_rel["lane1_verified_rows"] == 88 and res_rel["zenodo_doi"] == "[ZENODO_DOI_PENDING]"
    with zipfile.ZipFile(res_rel["zip_path"]) as zf:
        names = set(zf.namelist())
        assert "RELEASE_MANIFEST.json" in names and "MANUAL_RELEASE_CHECKLIST.md" in names
        assert "artifacts/README.md" in names and "portal_dist/portal_manifest.json" in names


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
