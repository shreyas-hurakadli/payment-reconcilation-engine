#!/usr/bin/env python3
"""Grade the matcher against the answer key (Task 9, step 6).

This is the ONLY program that reads data/answer_key.json. The matcher
(matcher.py) never sees it.

Metrics:
  * precision and recall per seeded error type, comparing
    (txn_id, exception_type) pairs from output/exceptions.jsonl against
    the key;
  * false matches: a match is false when the settlement's TRUE origin
    transaction (reconstructed from the ledger plus the key's reference
    mutations) differs from the transaction the matcher paired it with;
  * duplicate coverage: the settlement ids flagged as duplicate must be
    exactly the ids the key lists for that payment;
  * an explanation section for every fuzzy-pass mistake (wrong pairing or
    missed reference break).

Outputs (deterministic):
  output/grading_report.json
  output/grading_report.md   (includes the precision/recall table)

Usage: python3 grade.py [--outdir output] [--datadir data]
"""

import argparse
import json
from pathlib import Path

PROJECT = Path(__file__).resolve().parent
SEEDED_TYPES = ["missing", "duplicate", "amount_mismatch", "late",
                "reference_mismatch"]


def load_jsonl(path: Path) -> list:
    with path.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def grade(datadir: Path, outdir: Path) -> dict:
    key = json.loads((datadir / "answer_key.json").read_text())
    ledger = load_jsonl(outdir / "staging_ledger.jsonl")
    matches = load_jsonl(outdir / "matches.jsonl")
    exceptions = load_jsonl(outdir / "exceptions.jsonl")

    seeded = {(e["txn_id"], e["error_type"]) for e in key["errors"]}
    found = {(e["txn_id"], e["exception_type"]) for e in exceptions
             if e["txn_id"] is not None}

    per_type = {}
    for et in SEEDED_TYPES:
        tp_set = {(t, k) for (t, k) in seeded & found if k == et}
        fp_set = {(t, k) for (t, k) in found - seeded if k == et}
        fn_set = {(t, k) for (t, k) in seeded - found if k == et}
        tp, fp, fn = len(tp_set), len(fp_set), len(fn_set)
        per_type[et] = {
            "seeded": sum(1 for (_, k) in seeded if k == et),
            "true_positives": tp,
            "false_positives": fp,
            "false_negatives": fn,
            "precision": tp / (tp + fp) if tp + fp else None,
            "recall": tp / (tp + fn) if tp + fn else None,
            "false_positive_txn_ids": sorted(t for (t, _) in fp_set),
            "false_negative_txn_ids": sorted(t for (t, _) in fn_set),
        }

    # --- ground-truth origin of every settlement -------------------------
    # Clean settlements carry the ledger reference verbatim (whitespace was
    # stripped by ingestion). Reference breaks renamed the reference; the key
    # records expected -> settled, which lets us map those back too.
    ref_to_txn = {t["bank_reference"]: t["txn_id"] for t in ledger}
    for e in key["errors"]:
        if e["error_type"] == "reference_mismatch":
            d = e["detail"]
            ref_to_txn[d["settled_reference"]] = e["txn_id"]

    false_matches = []
    fuzzy_matches = [m for m in matches if m["match_type"] == "fuzzy"]
    for m in matches:
        true_txn = ref_to_txn.get(m["settled_reference"])
        if true_txn != m["txn_id"]:
            false_matches.append({
                "match_id": m["match_id"],
                "match_type": m["match_type"],
                "matched_txn_id": m["txn_id"],
                "true_txn_id": true_txn,
                "settlement_id": m["settlement_id"],
                "settled_reference": m["settled_reference"],
            })

    # --- duplicate coverage ----------------------------------------------
    key_dups = {e["txn_id"]: set(e["detail"]["settlement_ids"])
                for e in key["errors"] if e["error_type"] == "duplicate"}
    found_dups = {e["txn_id"]: set(e["settlement_ids"])
                  for e in exceptions if e["exception_type"] == "duplicate"}
    dup_id_errors = [
        {"txn_id": t, "expected_ids": sorted(key_dups.get(t, [])),
         "found_ids": sorted(found_dups.get(t, []))}
        for t in sorted(set(key_dups) | set(found_dups))
        if key_dups.get(t) != found_dups.get(t)
    ]

    # --- fuzzy-pass mistakes, explained -----------------------------------
    key_ref_breaks = {e["txn_id"]: e["detail"] for e in key["errors"]
                      if e["error_type"] == "reference_mismatch"}
    fuzzy_by_txn = {m["txn_id"]: m for m in fuzzy_matches}
    fuzzy_mistakes = []
    for txn_id, detail in sorted(key_ref_breaks.items()):
        m = fuzzy_by_txn.get(txn_id)
        if m is None:
            fuzzy_mistakes.append({
                "kind": "missed_reference_break", "txn_id": txn_id,
                "expected_reference": detail["expected_reference"],
                "settled_reference": detail["settled_reference"],
                "mutation": detail["mutation"],
                "explanation": ("The fuzzy pass did not pair this settlement "
                                "with its ledger row (amount, date tolerance "
                                "or similarity threshold not met, or the "
                                "settlement was consumed by another pair)."),
            })
        elif m["settled_reference"] != detail["settled_reference"]:
            fuzzy_mistakes.append({
                "kind": "wrong_fuzzy_pairing", "txn_id": txn_id,
                "expected_settled_reference": detail["settled_reference"],
                "actual_settled_reference": m["settled_reference"],
                "explanation": ("Fuzzy pass paired the ledger row with a "
                                "different settlement than the seeded one."),
            })
    for fm in false_matches:
        if fm["match_type"] == "fuzzy":
            fuzzy_mistakes.append({
                "kind": "false_fuzzy_match",
                "txn_id": fm["matched_txn_id"], **fm,
                "explanation": ("A leftover ledger row (e.g. a seeded missing "
                                "payment) was paired with a settlement that "
                                "truly belongs to another transaction: same "
                                "currency and amount, date within tolerance, "
                                "reference similarity above threshold."),
            })

    totals_tp = sum(v["true_positives"] for v in per_type.values())
    totals_fp = sum(v["false_positives"] for v in per_type.values())
    totals_fn = sum(v["false_negatives"] for v in per_type.values())
    return {
        "seeded_breaks": len(key["errors"]),
        "exceptions_reported": len(exceptions),
        "matches_total": len(matches),
        "fuzzy_matches": len(fuzzy_matches),
        "false_matches": len(false_matches),
        "false_match_details": false_matches,
        "duplicate_id_errors": dup_id_errors,
        "per_type": per_type,
        "overall": {
            "precision": (totals_tp / (totals_tp + totals_fp)
                          if totals_tp + totals_fp else None),
            "recall": (totals_tp / (totals_tp + totals_fn)
                       if totals_tp + totals_fn else None),
        },
        "fuzzy_mistakes": fuzzy_mistakes,
    }


def render_md(g: dict) -> str:
    lines = ["# Matcher Grading Report", "",
             f"Seeded breaks: **{g['seeded_breaks']}** | "
             f"Exceptions reported: **{g['exceptions_reported']}** | "
             f"Matches: **{g['matches_total']:,}** "
             f"(fuzzy {g['fuzzy_matches']})", "",
             "## Precision / recall per error type", "",
             "| Error type | Seeded | TP | FP | FN | Precision | Recall |",
             "|---|---:|---:|---:|---:|---:|---:|"]
    for et, v in g["per_type"].items():
        p = f"{v['precision']:.3f}" if v["precision"] is not None else "n/a"
        r = f"{v['recall']:.3f}" if v["recall"] is not None else "n/a"
        lines.append(f"| {et} | {v['seeded']} | {v['true_positives']} "
                     f"| {v['false_positives']} | {v['false_negatives']} "
                     f"| {p} | {r} |")
    o = g["overall"]
    lines += [
        "",
        f"Overall precision: **{o['precision']:.3f}** | "
        f"Overall recall: **{o['recall']:.3f}**",
        "",
        f"## False matches: {g['false_matches']}",
        "",
    ]
    if g["false_match_details"]:
        for fm in g["false_match_details"]:
            lines.append(f"- {fm['match_id']} ({fm['match_type']}): paired "
                         f"{fm['matched_txn_id']} with {fm['settlement_id']} "
                         f"but the settlement truly belongs to "
                         f"{fm['true_txn_id']}.")
    else:
        lines.append("None. Every matched settlement was paired with its "
                     "true origin transaction.")
    lines += ["", f"## Fuzzy-pass mistakes: {len(g['fuzzy_mistakes'])}", ""]
    if g["fuzzy_mistakes"]:
        for fm in g["fuzzy_mistakes"]:
            lines.append(f"- **{fm['kind']}** ({fm['txn_id']}): "
                         f"{fm['explanation']}")
    else:
        lines.append("None. The fuzzy pass recovered every seeded reference "
                     "break and made no wrong pairings.")
    if g["duplicate_id_errors"]:
        lines += ["", "## Duplicate settlement-id mismatches", ""]
        for d in g["duplicate_id_errors"]:
            lines.append(f"- {d['txn_id']}: expected {d['expected_ids']}, "
                         f"found {d['found_ids']}")
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--datadir", type=Path, default=PROJECT / "data")
    parser.add_argument("--outdir", type=Path, default=PROJECT / "output")
    args = parser.parse_args()

    g = grade(args.datadir, args.outdir)
    (args.outdir / "grading_report.json").write_text(
        json.dumps(g, indent=2) + "\n")
    md = render_md(g)
    (args.outdir / "grading_report.md").write_text(md)
    print(md)


if __name__ == "__main__":
    main()