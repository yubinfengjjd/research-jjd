"""Stratified blind QC sampling, single/dual-rater modes (D011), exact Wilson / 10,000-Bootstrap / Jeffreys CI, Cohen's kappa, and errata tombstones (ACC-05)."""
from __future__ import annotations

import csv
import math
from pathlib import Path
import random
from typing import Any

from .common import atomic_text, digest_json, require, safe_path, timestamp

VERDICT_CHOICES = (
    "exact_correct",
    "minor_boundary_issue",
    "curation_error",
    "source_ambiguous",
)
POSITIVE_VERDICTS = frozenset({"exact_correct"})
TOMBSTONE_VERDICTS = frozenset({"curation_error"})
Z_95 = 1.959963984540054


def wilson_ci(k: int, n: int, z: float = Z_95) -> tuple[float, float]:
    """Exact Wilson score confidence interval for binomial proportion k/n."""
    require(n > 0 and 0 <= k <= n, f"Invalid Wilson inputs: k={k}, n={n}")
    p = k / n
    z2 = z * z
    denom = 1.0 + z2 / n
    center = (p + z2 / (2.0 * n)) / denom
    half = (z / denom) * math.sqrt((p * (1.0 - p) + z2 / (4.0 * n)) / n)
    return (max(0.0, center - half), min(1.0, center + half))


def _betacf(a: float, b: float, x: float) -> float:
    max_iter = 200
    eps = 3.0e-12
    fpmin = 1.0e-30
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < fpmin:
        d = fpmin
    d = 1.0 / d
    h = d
    for m in range(1, max_iter + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def _regularized_incomplete_beta(a: float, b: float, x: float) -> float:
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    bt = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1.0 - x))
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def _beta_ppf_stdlib(q: float, a: float, b: float) -> float:
    if q <= 0.0:
        return 0.0
    if q >= 1.0:
        return 1.0
    lo, hi = 0.0, 1.0
    for _ in range(80):
        mid = 0.5 * (lo + hi)
        if _regularized_incomplete_beta(a, b, mid) < q:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def jeffreys_beta_ci(k: int, n: int, alpha: float = 0.05) -> tuple[float, float]:
    """Exact Jeffreys-Beta(k + 0.5, n - k + 0.5) credible interval (scipy if available, stdlib exact fallback)."""
    require(n > 0 and 0 <= k <= n, f"Invalid Jeffreys inputs: k={k}, n={n}")
    a = k + 0.5
    b = (n - k) + 0.5
    try:
        from scipy.stats import beta as sp_beta
        lo = 0.0 if k == 0 else float(sp_beta.ppf(alpha / 2.0, a, b))
        hi = 1.0 if k == n else float(sp_beta.ppf(1.0 - alpha / 2.0, a, b))
        return (max(0.0, lo), min(1.0, hi))
    except Exception:
        lo = 0.0 if k == 0 else _beta_ppf_stdlib(alpha / 2.0, a, b)
        hi = 1.0 if k == n else _beta_ppf_stdlib(1.0 - alpha / 2.0, a, b)
        return (max(0.0, lo), min(1.0, hi))


def cohens_kappa(labels_a: list[str], labels_b: list[str]) -> float | None:
    """Compute unweighted Cohen's kappa between two independent human raters."""
    require(len(labels_a) == len(labels_b), "Dual-rater label lists must have equal length")
    n = len(labels_a)
    if n == 0:
        return None
    cats = sorted(set(labels_a) | set(labels_b))
    p_o = sum(1 for a, b in zip(labels_a, labels_b) if a == b) / n
    p_e = sum((labels_a.count(c) / n) * (labels_b.count(c) / n) for c in cats)
    if abs(1.0 - p_e) < 1e-12:
        return 1.0 if abs(1.0 - p_o) < 1e-12 else 0.0
    return (p_o - p_e) / (1.0 - p_e)


def stratified_sample(
    records: list[dict[str, Any]],
    n_samples: int = 80,
    stratum_key: str = "evidence_tier",
    seed: int = 42,
) -> dict[str, Any]:
    """Deterministically draw a stratified random sample for human blind QC."""
    require(len(records) >= n_samples, f"Need at least {n_samples} verified records to sample (got {len(records)})")
    require(n_samples >= 1, "n_samples must be >= 1")
    rng = random.Random(seed)
    by_stratum: dict[str, list[dict[str, Any]]] = {}
    for row in records:
        st = str(row.get(stratum_key) or row.get("source_dataset") or "default").strip() or "default"
        by_stratum.setdefault(st, []).append(row)

    total_pop = len(records)
    strata_keys = sorted(by_stratum)
    alloc: dict[str, int] = {}
    remainders: list[tuple[float, str]] = []
    used = 0
    for st in strata_keys:
        exact = n_samples * (len(by_stratum[st]) / total_pop)
        base = min(len(by_stratum[st]), max(1, int(math.floor(exact))) if n_samples >= len(strata_keys) else int(math.floor(exact)))
        alloc[st] = base
        used += base
        remainders.append((exact - math.floor(exact), st))

    while used < n_samples:
        for _, st in sorted(remainders, key=lambda x: (-x[0], x[1])):
            if used >= n_samples:
                break
            if alloc[st] < len(by_stratum[st]):
                alloc[st] += 1
                used += 1
    while used > n_samples:
        for st in sorted(strata_keys, key=lambda k: (-alloc[k], k)):
            if used <= n_samples:
                break
            if alloc[st] > 1:
                alloc[st] -= 1
                used -= 1

    sampled_items: list[dict[str, Any]] = []
    population_strata_counts: dict[str, int] = {}
    sample_strata_counts: dict[str, int] = {}
    seq = 0
    for st in strata_keys:
        pool = list(by_stratum[st])
        population_strata_counts[st] = len(pool)
        rng.shuffle(pool)
        chosen = pool[: alloc[st]]
        sample_strata_counts[st] = len(chosen)
        for rec in chosen:
            seq += 1
            sys_init = str(rec.get("system_initial_verdict") or "exact_correct").strip()
            if sys_init not in VERDICT_CHOICES:
                sys_init = "exact_correct"
            sampled_items.append({
                "sample_id": f"QC-{seq:04d}",
                "stratum": st,
                "curated_record_id": str(rec.get("curated_record_id") or rec.get("record_id") or f"rec_{seq}"),
                "evidence_entry_id": str(rec.get("evidence_entry_id", "")),
                "canonical_entity_id": str(rec.get("canonical_entity_id", "")),
                "registry_id": str(rec.get("registry_id", "")),
                "source_dataset": str(rec.get("source_dataset", "")),
                "claim_summary": str(rec.get("claim_summary") or rec.get("claim") or rec.get("exact_span") or ""),
                "exact_span": str(rec.get("exact_span", "")),
                "source_file": str(rec.get("source_file", "")),
                "system_initial_verdict": sys_init,
                "record": rec,
            })

    return {
        "schema_version": 2,
        "created_at_utc": timestamp(),
        "seed": seed,
        "stratum_key": stratum_key,
        "target_n": n_samples,
        "population_n": total_pop,
        "population_strata_counts": population_strata_counts,
        "sample_strata_counts": sample_strata_counts,
        "items": sampled_items,
    }


def export_rater2_blind_pack(sample_doc: dict[str, Any]) -> dict[str, Any]:
    """Export an independent Rater-2 blind review pack stripped of ALL Rater-1 verdicts, notes, and reviewer IDs (D011)."""
    blind_items = []
    for item in sample_doc.get("items", []):
        blind_items.append({
            "sample_id": item["sample_id"],
            "stratum": item["stratum"],
            "curated_record_id": item["curated_record_id"],
            "evidence_entry_id": item.get("evidence_entry_id", ""),
            "canonical_entity_id": item.get("canonical_entity_id", ""),
            "registry_id": item.get("registry_id", ""),
            "source_dataset": item.get("source_dataset", ""),
            "claim_summary": item.get("claim_summary", ""),
            "exact_span": item.get("exact_span", ""),
            "source_file": item.get("source_file", ""),
        })
    return {
        "schema_version": 1,
        "pack_type": "independent_rater2_blind_pack",
        "exported_at_utc": timestamp(),
        "rater1_answers_stripped": True,
        "target_n": len(blind_items),
        "allowed_verdicts": list(VERDICT_CHOICES),
        "items": blind_items,
        "verdicts": {},
    }


def compute_blind_qc_report(
    sample_doc: dict[str, Any],
    verdicts_map: dict[str, dict[str, Any]],
    rater2_verdicts_map: dict[str, dict[str, Any]] | None = None,
    min_samples: int = 80,
    bootstrap_iters: int = 10000,
    bootstrap_seed: int = 20270102,
) -> dict[str, Any]:
    """Compute stratified accuracy, Wilson / 10,000-Bootstrap / Jeffreys CI, and D011 honest agreement metrics.

    - Single-rater mode (default): sets ``mode="single_rater"``, ``agreement_kind="human_vs_system"``,
      ``dual_human_cohens_kappa=None`` (NEVER fabricates dual-human kappa!).
    - Dual-human mode (when independent Rater-2 verdicts are imported or paired ``secondary_verdict`` provided):
      sets ``mode="dual_human"``, ``agreement_kind="human_vs_human"``, computes true raw agreement +
      unweighted ``dual_human_cohens_kappa`` + ``adjudication_queue`` of disagreements.
    """
    items = sample_doc.get("items", [])
    pop_strata = sample_doc.get("population_strata_counts", {})
    r2_ext = rater2_verdicts_map or {}

    signed_items: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for item in items:
        sid = item["sample_id"]
        v = verdicts_map.get(sid)
        if v and v.get("verdict") in VERDICT_CHOICES:
            signed_items.append((item, v))

    n_signed = len(signed_items)
    verdict_counts = {c: 0 for c in VERDICT_CHOICES}
    strata_outcomes: dict[str, list[int]] = {}
    human_vs_sys_matches = 0
    dual_a: list[str] = []
    dual_b: list[str] = []
    adjudication_queue: list[dict[str, Any]] = []
    curation_errors: list[dict[str, Any]] = []

    for item, v in signed_items:
        sid = item["sample_id"]
        verdict = v["verdict"]
        verdict_counts[verdict] += 1
        st = item["stratum"]
        ok = 1 if verdict in POSITIVE_VERDICTS else 0
        strata_outcomes.setdefault(st, []).append(ok)

        sys_init = str(item.get("system_initial_verdict") or "exact_correct")
        if verdict == sys_init:
            human_vs_sys_matches += 1

        # Independent Rater-2 verdict (from imported Rater-2 pack or explicit secondary_verdict)
        r2_entry = r2_ext.get(sid)
        r2_verdict = None
        r2_reviewer = None
        r2_note = ""
        if isinstance(r2_entry, dict) and r2_entry.get("verdict") in VERDICT_CHOICES:
            r2_verdict = r2_entry["verdict"]
            r2_reviewer = str(r2_entry.get("reviewer", "Rater2"))
            r2_note = str(r2_entry.get("note", ""))
        elif v.get("secondary_verdict") in VERDICT_CHOICES:
            r2_verdict = v["secondary_verdict"]
            r2_reviewer = str(v.get("secondary_reviewer", "Rater2"))

        if r2_verdict is not None:
            dual_a.append(verdict)
            dual_b.append(r2_verdict)
            if verdict != r2_verdict:
                adjudication_queue.append({
                    "sample_id": sid,
                    "curated_record_id": item["curated_record_id"],
                    "stratum": st,
                    "rater1_verdict": verdict,
                    "rater1_reviewer": str(v.get("reviewer", "Owner")),
                    "rater2_verdict": r2_verdict,
                    "rater2_reviewer": r2_reviewer or "Rater2",
                    "rater1_note": str(v.get("note", "")),
                    "rater2_note": r2_note,
                    "adjudication_status": "pending",
                })

        if verdict in TOMBSTONE_VERDICTS:
            curation_errors.append({
                "sample_id": sid,
                "curated_record_id": item["curated_record_id"],
                "source_dataset": item["source_dataset"],
                "reviewer": str(v.get("reviewer", "Owner")),
                "note": str(v.get("note", "")),
                "decided_at_utc": str(v.get("decided_at_utc", timestamp())),
            })

    k_correct = verdict_counts["exact_correct"]
    unweighted_acc = (k_correct / n_signed) if n_signed > 0 else 0.0
    human_vs_sys_raw = (human_vs_sys_matches / n_signed) if n_signed > 0 else 0.0

    present_pop_total = sum(int(pop_strata.get(st, len(vals))) for st, vals in strata_outcomes.items())
    strata_weights: dict[str, float] = {}
    strata_summary: dict[str, dict[str, Any]] = {}
    weighted_acc = 0.0
    for st in sorted(strata_outcomes):
        vals = strata_outcomes[st]
        st_n = len(vals)
        st_k = sum(vals)
        st_p = st_k / st_n
        w = (int(pop_strata.get(st, st_n)) / present_pop_total) if present_pop_total > 0 else (st_n / n_signed)
        strata_weights[st] = w
        weighted_acc += w * st_p
        w_lo, w_hi = wilson_ci(st_k, st_n)
        strata_summary[st] = {
            "signed_n": st_n,
            "correct_k": st_k,
            "accuracy": round(st_p, 6),
            "population_weight": round(w, 6),
            "wilson_95_ci": [round(w_lo, 6), round(w_hi, 6)],
        }

    if n_signed > 0:
        wil_lo, wil_hi = wilson_ci(k_correct, n_signed)
        jef_lo, jef_hi = jeffreys_beta_ci(k_correct, n_signed)
        rng = random.Random(bootstrap_seed)
        sorted_strata = [(st, strata_outcomes[st], strata_weights[st]) for st in sorted(strata_outcomes)]
        boot_vals: list[float] = []
        for _ in range(bootstrap_iters):
            acc_b = 0.0
            for _, vals, w in sorted_strata:
                m = len(vals)
                if m == 1:
                    acc_b += w * vals[0]
                else:
                    s = 0
                    for _j in range(m):
                        s += vals[rng.randrange(m)]
                    acc_b += w * (s / m)
            boot_vals.append(acc_b)
        boot_vals.sort()
        lo_idx = max(0, int(math.floor(0.025 * (bootstrap_iters - 1))))
        hi_idx = min(bootstrap_iters - 1, int(math.ceil(0.975 * (bootstrap_iters - 1))))
        boot_lo, boot_hi = boot_vals[lo_idx], boot_vals[hi_idx]
    else:
        wil_lo = wil_hi = jef_lo = jef_hi = boot_lo = boot_hi = 0.0

    is_dual_human = len(dual_a) > 0
    mode = "dual_human" if is_dual_human else "single_rater"
    agreement_kind = "human_vs_human" if is_dual_human else "human_vs_system"
    dual_raw = (sum(1 for a, b in zip(dual_a, dual_b) if a == b) / len(dual_a)) if is_dual_human else None
    kappa_val = cohens_kappa(dual_a, dual_b) if is_dual_human else None
    meets_min = n_signed >= min_samples

    report = {
        "schema_version": 2,
        "generated_at_utc": timestamp(),
        "mode": mode,
        "agreement_kind": agreement_kind,
        "min_samples_required": min_samples,
        "target_sample_n": sample_doc.get("target_n", len(items)),
        "signed_count": n_signed,
        "meets_min_samples": meets_min,
        "verdict_counts": verdict_counts,
        "unweighted_accuracy": round(unweighted_acc, 6),
        "stratified_weighted_accuracy": round(weighted_acc, 6),
        "wilson_95_ci": [round(wil_lo, 6), round(wil_hi, 6)],
        "stratified_bootstrap_95_ci": {
            "iterations": bootstrap_iters,
            "seed": bootstrap_seed,
            "ci": [round(boot_lo, 6), round(boot_hi, 6)],
        },
        "jeffreys_beta_95_cri": [round(jef_lo, 6), round(jef_hi, 6)],
        "human_vs_system": {
            "agreement_kind": "human_vs_system",
            "matched_count": human_vs_sys_matches,
            "total_count": n_signed,
            "raw_agreement": round(human_vs_sys_raw, 6),
            "note": "Human blind review vs deterministic/initial extraction status; NOT dual-human Cohen's kappa.",
        },
        "dual_rater": {
            "agreement_kind": "human_vs_human" if is_dual_human else None,
            "paired_count": len(dual_a),
            "raw_agreement": round(dual_raw, 6) if dual_raw is not None else None,
            "cohens_kappa": round(kappa_val, 6) if kappa_val is not None else None,
            "adjudication_count": len(adjudication_queue),
            "adjudication_queue": adjudication_queue,
        },
        "strata_breakdown": strata_summary,
        "curation_errors_tombstoned": len(curation_errors),
        "curation_errors": curation_errors,
    }
    report["report_digest"] = digest_json({k: v for k, v in report.items() if k != "generated_at_utc"})
    return report


def write_errata_tombstones(tsv_path: Path, curation_errors: list[dict[str, Any]]) -> Path:
    """Write/update errata_tombstones.tsv deterministically from human-confirmed curation errors."""
    target = safe_path(tsv_path)
    existing: dict[str, dict[str, str]] = {}
    if target.is_file():
        with target.open("r", encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh, delimiter="\t"):
                rid = str(row.get("record_id", "")).strip()
                if rid:
                    existing[rid] = dict(row)

    for err in curation_errors:
        rid = err["curated_record_id"]
        if rid not in existing:
            existing[rid] = {
                "tombstone_id": f"TOMB-{len(existing) + 1:05d}",
                "record_id": rid,
                "source_dataset": err["source_dataset"],
                "spdx_lane": "lane4_quarantine_and_errata",
                "reason_code": "HUMAN_BLIND_QC_CURATION_ERROR",
                "evidence_note": err.get("note", "") or f"Flagged via blind QC sample {err['sample_id']}",
                "detected_by": err.get("reviewer", "Owner"),
                "detected_at_utc": err.get("decided_at_utc", timestamp()),
                "status": "tombstone",
            }

    cols = [
        "tombstone_id",
        "record_id",
        "source_dataset",
        "spdx_lane",
        "reason_code",
        "evidence_note",
        "detected_by",
        "detected_at_utc",
        "status",
    ]
    lines = ["\t".join(cols)]
    for rid in sorted(existing):
        row = existing[rid]
        lines.append("\t".join(str(row.get(c, "")).replace("\t", " ").replace("\r", " ").replace("\n", " ") for c in cols))
    atomic_text(target, "\n".join(lines) + "\n")
    return target
