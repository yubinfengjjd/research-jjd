---
name: med-ai4s-experiment
description: Use when running a controlled medical data curation, multi-source clinical/literature evidence mining, and anti-shortcut AI4S modeling experiment (Playbook-MedAI4S), including 3-tier provenance & Exact Span anti-hallucination verification, forensic data autopsy, 4-lane SPDX/DUA license isolation, 80-100-item single/dual-human web blind QC with Wilson/Bootstrap/Jeffreys CI & Cohen's kappa, zero-overlap split_hash locking, 3 mandatory anti-shortcut baselines + Applicability Domain stratification, two-step signed T2/E1.5 pretest-check & freeze, single-shot locked blind-test, manual Zenodo release packaging, and optional Track-P zero-drift static portal compilation.
---

# Medical Data & Evidence AI4S Experiment Controller (`med-ai4s-experiment`)

This skill governs **`Playbook-MedAI4S`** (`MedData-Lead`) end-to-end with deterministic, closed-field JSON/YAML & SHA-256 guardrails (zero prose-regex security gates).

## Hard Scientific, Legal & Operational Invariants

1. **Open No-Registration Sources First (`D009`)**: Default to direct open medical datasets (`NHANES`, `FDA FAERS`, `DailyMed`, `ClinicalTrials.gov`, `PubMed/PMC OA`, `GWAS/Open Targets`, `ChEMBL/GDSC/PRISM/DepMap`, `HMDB/Exposome-Explorer`). Before proposing any credentialed/DUA cohort (`MIMIC-IV`, `eICU`, `SEER`), check `D:\Users\admin\MedData_Database\REGISTRY.json` (pass `--hub-root` when testing with a custom hub) and confirm `local_authorized_path` holds a structured `DATASET_CARD.yaml` whose `dataset_id`/`spdx_lane: lane3_restricted_or_dua` matches the requested source AND whose `files[]` list is non-empty with every physical file existing, `>0` bytes, and SHA-256 verified. Empty directories or spoofed cards fail `init` with exit 2.
2. **Zero Extra Paid External Commercial LLM API (`D010`)**: `study-config.json` MUST set `"allow_paid_external_api": false` and use only local/Colab open-weight models (`local_open_weights`, `colab_open_weights`, `local_tabular_graph`, `deterministic_rules_only`). Any paid external API declaration without structured Owner override (`owner_paid_api_override_approval`) is rejected non-zero at `init`.
3. **Four-Lane SPDX/DUA License Isolation (`ACC-03`)**: `Lane 1` (`lane1_open_commercial`: CC0/CC-BY/MIT/Apache/BSD/Public-Domain) exports and Track-P static portals MUST contain **0 records** from `Lane 2` (ShareAlike), `Lane 3` (DUA / CC-BY-NC / MIMIC / eICU / SEER), or `Lane 4` (quarantined / tombstoned).
4. **3-Tier Provenance & Exact Span Anti-Hallucination (`ACC-04`)**: Every canonical record must bind `evidence_entry_id -> curated_record_id -> canonical_entity_id` plus a valid authoritative `registry_id` (`MONDO:`, `ICD11:`, `HP:`, `RXCUI:`, `LOINC:`, `NCT`, `PMID:`, `PMC`, `CHEMBL`, `InChIKey`, `HGNC:`, `UNII:`, `SNOMEDCT:`, `EFO:`, `MESH:`). All LLM/NLP extractions must pass exact character-level **Exact Span** matching against raw source files; failures are routed to `quarantine/unverified_quarantine.jsonl` and blocked from canonical tables.
5. **Forensic Data Autopsy (`data_forensic_autopsy.md` + `autopsy_metrics.json`)**: Before modeling, register both the structured Markdown autopsy (4 non-empty sections; template in [assets/data-forensic-autopsy-template.md](assets/data-forensic-autopsy-template.md)) and its companion closed-field `autopsy_metrics.json`.
6. **80–100-Item Human Blind QC Workbench (`ACC-05` / `D011`)**: `blind-qc-finalize` and `freeze` are hard-blocked (exit 2, no partial pass) until `>= min_samples` (`>= 80`) stratified samples are human-reviewed and `bootstrap_iters >= 10000` (use read-only `blind-qc-status` to preview progress):
   - **Single-rater mode (default)**: Rater-1 submission forbids `secondary_verdict`; outputs stratified weighted accuracy, exact Wilson 95% CI, 10,000-iteration stratified Bootstrap 95% CI, Jeffreys-Beta 95% CrI, and explicit `agreement_kind: "human_vs_system"` (`dual_rater.cohens_kappa` stays `null`; never fabricate dual-human κ!).
   - **Dual-human mode**: export a Rater-1-stripped blind pack with `export_bundle_sha256` via `blind-qc-export-rater2`, import an independent human reviewer (`rater2_id != rater1_id`, matching `export_bundle_sha256`) via `blind-qc-import-rater2`, and finalize to compute true `agreement_kind: "human_vs_human"` raw agreement, unweighted **Cohen's κ**, and `adjudication_queue`. Any `curation_error` is auto-recorded in `errata_tombstones.tsv` AND physically stripped into `canonical/clean_release_records.jsonl`.
7. **Zero-Overlap `split_hash`, Live On-Disk Split Re-Check, 3 Anti-Shortcut Baselines & Applicability Domain (`ACC-06`)**: `audit-splits` enforces zero entity/cluster/center/scaffold overlap across `train/val/test` (plus prospective temporal ordering when `--time-col` is given). Read-only `snapshot` (zero disk writes), `pretest-check`, `freeze`, and `blind-test` live-verify on-disk split manifest bytes & zero-overlap invariant before proceeding. Before freeze, validation runs MUST include all 3 mandatory anti-shortcut roles (`fair_full_feature_tabular`, `zero_feature_shortcut_prior`, `submodule_ablation`) plus AD stratified metrics (`ad_metrics: {"in_domain": ..., "boundary_or_ood": ...}`).
8. **Two-Step Signed Pre-Test Audit, Owner `freeze` & Single-Shot `blind-test` (`ACC-06`)**:
   - Export validation-only brief: `meddata_controller.py export --root $STUDY --e15-brief <isolated_path.md>` (zero blind-test contact).
   - In parallel (read-only): `Reviewer-QA` runs `meddata_controller.py snapshot --root $STUDY` (strictly zero writes, zero lock files) and issues signed T2 token; `Editorial-QA` audits `--e15-brief`.
   - Write-owner records `pretest-check --expect-snapshot-digest ... --expect-split-hash ... --qa-message-id ...`, then Owner approves `freeze --entries ... --statement ... --e15-message-id ...`.
   - Run `blind-test` **once** (`test_looks: 0 -> 1`). Any call before `freeze` is rejected non-zero while preserving `test_looks == 0`.
9. **Manual Zenodo Release Bundle (`D012`) & Optional Track-P Static Portal (`ACC-08`)**:
   - Build optional Track-P static portal strictly from the tombstone-stripped `canonical/clean_release_records.jsonl` via `scripts/build_static_portal.py build` + `verify` (tampering 1 row/cell fails exit 2).
   - `package-release` defaults to `canonical/clean_release_records.jsonl`, verifies 0 tombstone/`curation_error` leaks, verifies `portal_dist/` against the frozen clean table before writing any ZIP, enforces 100% structured credential gates (env vars + forbidden secret filenames + closed JSON/YAML keys, zero prose regex), and emits `<study_id>_release.zip`, `RELEASE_MANIFEST.json`, and `MANUAL_RELEASE_CHECKLIST.md` (`[ZENODO_DOI_PENDING]` allowed until Owner manually uploads).
10. **Stage 5 Visualization Handoff (`e2338`)**: After `finalize`, hand off frozen canonical tables, `blind_qc_report.json`, and `report.json` to `Viz-Director` using the **`medfig-medai4s`** design system skill (live top-journal benchmarks + 4 publication palette tokens + 6 composable atomic blocks, plus optional HQ local Adobe Illustrator 2020 / edge CC 2019 refinement for Fig 1); `jjd-wiki` domain `med-data-ai4s` stores verified analytical methods and post-project `rwiki.cmd dream` assets.

## Standard CLI Sequence

```powershell
$PY   = "D:\Users\admin\Orca\standard-1e818ee0\meddata-python.cmd"
$CTRL = "<skill_dir>\scripts\meddata_controller.py"

# 1. Init (enforces D009 & D010)
& $PY $CTRL init --root $STUDY --config $CFG --authorization "Owner Gate 1 approval"

# 2. 3-tier provenance + Exact Span verification (ACC-04) & 4-lane check (ACC-03)
& $PY $CTRL verify-provenance --root $STUDY --candidates $RAW_CANDS --source-corpus-dir $CORPUS
& $PY $CTRL check-lanes --root $STUDY --input $STUDY\canonical\verified_records.jsonl --target-lane lane1_open_commercial

# 3. Forensic data autopsy
& $PY $CTRL register-autopsy --root $STUDY --md $STUDY\data_forensic_autopsy.md --metrics-json $STUDY\autopsy_metrics.json

# 4. Human blind QC (80-100 stratified items; ACC-05 & D011)
& $PY $CTRL blind-qc-init --root $STUDY --n-samples 80 --stratum-key evidence_tier --seed 42
& $PY "<skill_dir>\scripts\blind_qc_workbench.py" --root $STUDY --port 8765
# Optional dual-human mode:
& $PY $CTRL blind-qc-export-rater2 --root $STUDY --out $STUDY\blind_qc\rater2_blind_pack.json
& $PY $CTRL blind-qc-import-rater2 --root $STUDY --rater2-json $RATER2_COMPLETED
& $PY $CTRL blind-qc-finalize --root $STUDY

# 5. Zero-overlap split lock + validation runs (3 anti-shortcut baselines + AD)
& $PY $CTRL audit-splits --root $STUDY --manifest $SPLITS --group-col cluster_id
& $PY $CTRL record-run --root $STUDY --entry lgbm_full --baseline-role fair_full_feature_tabular --metrics-json $M1 --ad-metrics-json $AD1
& $PY $CTRL record-run --root $STUDY --entry prior_only --baseline-role zero_feature_shortcut_prior --metrics-json $M2
& $PY $CTRL record-run --root $STUDY --entry ablated --baseline-role submodule_ablation --metrics-json $M3
& $PY $CTRL register-baselines --root $STUDY

# 6. Parallel RO E1.5 + T2 snapshot -> pretest-check -> Owner freeze -> single-shot blind-test -> finalize
& $PY $CTRL export --root $STUDY --e15-brief $OUT_E15_BRIEF
& $PY $CTRL snapshot --root $STUDY
& $PY $CTRL pretest-check --root $STUDY --reviewer Reviewer-QA --verdict pass --summary "T2 PASS" --expect-snapshot-digest $SNAP --expect-split-hash $SPLIT_HASH --qa-message-id $T2_MSG
& $PY $CTRL freeze --root $STUDY --entries "lgbm_full,prior_only,ablated" --statement "Owner Gate 3" --e15-message-id $E15_MSG
& $PY $CTRL blind-test --root $STUDY --eval-metrics-json $LOCKED_TEST_METRICS
& $PY $CTRL finalize --root $STUDY

# 7. Optional Track-P static portal & manual Zenodo release bundle from tombstone-stripped clean_release_records.jsonl (ACC-08 & D012)
& $PY "<skill_dir>\scripts\build_static_portal.py" build --input $STUDY\canonical\clean_release_records.jsonl --out $STUDY\portal_dist --study-id $STUDY_ID
& $PY "<skill_dir>\scripts\build_static_portal.py" verify --portal-dir $STUDY\portal_dist --frozen-table $STUDY\canonical\clean_release_records.jsonl
& $PY $CTRL package-release --root $STUDY --frozen-lane1 $STUDY\canonical\clean_release_records.jsonl --out-dir $STUDY\release_bundle --portal-dir $STUDY\portal_dist
```
