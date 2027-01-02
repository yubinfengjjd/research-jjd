# Forensic Data Autopsy (`data_forensic_autopsy.md`)

> Companion structured quantitative summary MUST live in `autopsy_metrics.json`. Do not leave any section below empty.

## 1. Evidence Stratification & Registry Coverage
- Describe source datasets, authoritative registry mapping coverage (MONDO/ICD-11/HPO/RxNorm/LOINC/NCT/InChIKey), and evidence tiers (`tier1_rct`, `tier2_cohort`, `tier3_case_report`, etc.).

## 2. Censoring, Missingness & Unit / Baseline Drift
- Quantify follow-up censoring rate, key laboratory/clinical unit discrepancies, temporal baseline shifts, and overlap checks against `D:\Users\admin\MedData_Database\REGISTRY.json`.

## 3. False-Positive Contamination & Exact Span Quarantine Audit
- Summarize ungrounded/hallucinated records isolated in `quarantine/unverified_quarantine.jsonl` and permanent errata recorded in `errata_tombstones.tsv`.

## 4. Split Strategy, Shortcut Risk & Applicability Domain Implications
- Document the leakage-free split unit (center/hospital, Murcko scaffold cluster, sequence homology cluster, or prospective temporal cutoff), expected shortcut priors, and applicability domain boundaries.
