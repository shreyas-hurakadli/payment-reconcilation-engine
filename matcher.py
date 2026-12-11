#!/usr/bin/env python3
"""Reconciliation matcher: two-pass matching and exception classification.

Reads the staged records produced by pipeline.py (output/staging_*.jsonl)
and matches ledger rows against settlement rows in two passes:

  Pass 1 - EXACT: same currency + same bank reference.
    * one settlement, same amount        -> matched
        - settled later than expected    -> also flagged "late"
        - settled earlier                -> also flagged "date_mismatch"
    * one settlement, different amount   -> "amount_mismatch" exception
    * several settlements, same ref      -> first matches, the rest are a
                                            "duplicate" exception
  Pass 2 - FUZZY (leftovers only): same currency + EXACT amount +
    settlement date within +/-1 day + reference similarity >= 0.70
    (1 - Levenshtein distance / longer length). A fuzzy match recovers a
    "reference_mismatch" (typo / truncation / adjacent swap).

  Anything still unmatched:
    * ledger row with no partner         -> "missing" exception
    * settlement with no partner         -> "unmatched_settlement" exception

The answer key (data/answer_key.json) is NEVER read here. Grading lives in
grade.py, which is a separate program.

Money is integer minor units throughout; no floating-point money math.

Outputs (plain files, no database; all deterministic, no timestamps):
  output/matches.jsonl              every matched pair (exact + fuzzy)
  output/exceptions.jsonl           classified exceptions, stable ids
  output/daily_report.json          machine-readable daily report
  output/daily_report.md            human-readable daily report
  output/matcher_notifications.jsonl  alerts for the workbench
  output/matcher_status.json        run state (has timestamps, like status.json)
  logs/matcher.log                  append-only run log

Rerun safety: exception ids are derived only from the data
(type + txn_id / settlement_id), so a rerun produces byte-identical result
files and workbench resolutions (keyed by exception id) survive reruns.

Usage:
  python3 matcher.py                 # run in the foreground
  python3 matcher.py --background    # detach; follow logs/matcher.log
"""

import argparse
import json
import logging
import os
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

PROJECT = Path(__file__).resolve().parent

# Fuzzy pass parameters (chosen before looking at any grading results):
#   - amount must be EXACT: fees are already separated by ingestion, so a
#     real amount difference is a break, not noise.
#   - +/-1 day covers the seeded "arrives next day" breaks and timezone noise.
#   - similarity 0.70 covers one typo (>=0.92), one adjacent swap (>=0.83 on
#     12-char refs) and 2-3 char truncation (>=0.75 on 12-char refs), while
#     random same-channel references stay far below it.
FUZZY_SIM_THRESHOLD = 0.70
FUZZY_DATE_TOLERANCE_DAYS = 1

RESULT_FILES = ["matches.jsonl", "exceptions.jsonl", "daily_report.json",
                "daily_report.md", "matcher_notifications.jsonl"]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def fmt_amount(minor: int, decimals: int) -> str:
    """Integer minor units -> exact decimal string (no float math)."""
    if decimals == 0:
        return str(minor)
    factor = 10 ** decimals
    sign = "-" if minor < 0 else ""
    minor = abs(minor)
    return f"{sign}{minor // factor}.{minor % factor:0{decimals}d}"


def levenshtein(a: str, b: str) -> int:
    """Edit distance between two short reference strings."""
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        cur = [i]
        for j, cb in enumerate(b, start=1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1,
                           prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def similarity(a: str, b: str) -> float:
    longest = max(len(a), len(b))
    if longest == 0:
        return 1.0
    return 1.0 - levenshtein(a, b) / longest


def load_jsonl(path: Path) -> list:
    with path.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def write_jsonl(path: Path, records: list) -> None:
    with path.open("w", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=True) + "\n")


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------
def match(ledger: list, settlements: list, log) -> tuple:
    """Return (matches, exceptions). Deterministic: stable iteration order."""
    ledger = sorted(ledger, key=lambda t: t["txn_id"])
    settlements = sorted(settlements, key=lambda s: s["settlement_id"])

    # Index settlements by (currency, reference). References are NOT assumed
    # unique: duplicates are exactly what this index reveals.
    by_ref = {}
    for s in settlements:
        by_ref.setdefault((s["currency"], s["bank_reference"]), []).append(s)

    consumed = set()          # settlement_ids already paired or flagged
    matches, exceptions = [], []

    def consume(s):
        consumed.add(s["settlement_id"])

    def add_match(txn, s, match_type, sim=None):
        rec = {
            "match_id": f"M-{txn['txn_id']}-{s['settlement_id']}",
            "txn_id": txn["txn_id"],
            "settlement_id": s["settlement_id"],
            "match_type": match_type,
            "currency": txn["currency"],
            "expected_minor": txn["expected_minor"],
            "settled_minor": s["gross_minor"],
            "expected_date": txn["expected_date"],
            "settlement_date": s["settlement_date"],
            "reference": txn["bank_reference"],
            "settled_reference": s["bank_reference"],
        }
        if sim is not None:
            rec["reference_similarity"] = round(sim, 4)
        matches.append(rec)
        consume(s)

    def add_exception(etype, txn=None, s=None, extras=None, detail="",
                      risk_minor=0, sim=None):
        if txn is not None:
            eid = f"{etype}:{txn['txn_id']}"
        else:
            eid = f"{etype}:{s['settlement_id']}"
        rec = {
            "exception_id": eid,
            "exception_type": etype,
            "txn_id": txn["txn_id"] if txn else None,
            "settlement_ids": ([s["settlement_id"]] if s else [])
                              + ([e["settlement_id"] for e in extras]
                                 if extras else []),
            "currency": (txn or s)["currency"],
            "decimals": (txn or s)["decimals"],
            "detail": detail,
            "money_at_risk_minor": risk_minor,
        }
        if txn is not None:
            rec.update({
                "customer_name": txn["customer_name"],
                "channel": txn["channel"],
                "invoice_ref": txn["invoice_ref"],
                "reference": txn["bank_reference"],
                "expected_minor": txn["expected_minor"],
                "expected_date": txn["expected_date"],
            })
        if s is not None:
            rec.update({
                "settled_reference": s["bank_reference"],
                "settled_minor": s["gross_minor"],
                "settlement_date": s["settlement_date"],
            })
        if extras:
            rec["extra_settlements"] = [
                {"settlement_id": e["settlement_id"],
                 "settled_minor": e["gross_minor"],
                 "settlement_date": e["settlement_date"]} for e in extras]
        if sim is not None:
            rec["reference_similarity"] = round(sim, 4)
        exceptions.append(rec)

    # ---------------- Pass 1: exact on (currency, reference) ---------------
    leftover_ledger = []
    for txn in ledger:
        # Exclude settlements already consumed by an earlier ledger row:
        # references are not assumed unique on the LEDGER side either (e.g.
        # two installments on one reference must not reuse one settlement).
        group = [s for s in by_ref.get((txn["currency"],
                                        txn["bank_reference"]), [])
                 if s["settlement_id"] not in consumed]
        if not group:
            leftover_ledger.append(txn)
            continue
        group = sorted(group, key=lambda s: s["settlement_id"])
        expected = txn["expected_minor"]
        # Prefer a settlement whose amount is exact; otherwise take the first.
        primary = next((s for s in group if s["gross_minor"] == expected),
                       group[0])
        extras = [s for s in group if s is not primary]

        if primary["gross_minor"] == expected:
            add_match(txn, primary, "exact")
            delta = (date.fromisoformat(primary["settlement_date"])
                     - date.fromisoformat(txn["expected_date"])).days
            if delta > 0:
                add_exception(
                    "late", txn, primary,
                    detail=(f"Settled {delta} day(s) after the expected date "
                            f"({txn['expected_date']} -> "
                            f"{primary['settlement_date']}). Amount and "
                            f"reference match; money arrived late."),
                    risk_minor=0)
            elif delta < 0:
                add_exception(
                    "date_mismatch", txn, primary,
                    detail=(f"Settled {-delta} day(s) BEFORE the expected "
                            f"date ({txn['expected_date']} -> "
                            f"{primary['settlement_date']})."),
                    risk_minor=0)
        else:
            diff = primary["gross_minor"] - expected
            consume(primary)
            add_exception(
                "amount_mismatch", txn, primary,
                detail=(f"Reference matches but the settled amount differs: "
                        f"expected "
                        f"{fmt_amount(expected, txn['decimals'])}, settled "
                        f"{fmt_amount(primary['gross_minor'], txn['decimals'])} "
                        f"({fmt_amount(diff, txn['decimals'])} difference)."),
                risk_minor=abs(diff))

        if extras:
            extra_value = sum(e["gross_minor"] for e in extras)
            for e in extras:
                consume(e)
            add_exception(
                "duplicate", txn, primary, extras=extras,
                detail=(f"{len(extras)} extra settlement(s) with the same "
                        f"reference and amount: "
                        f"{', '.join(e['settlement_id'] for e in extras)}. "
                        f"Possible double payment."),
                risk_minor=extra_value)

    # ---------------- Pass 2: fuzzy on the leftovers -----------------------
    leftover_settlements = [s for s in settlements
                            if s["settlement_id"] not in consumed]
    # Candidate index: (currency, amount) -> settlements, so fuzzy lookup is
    # cheap even with tens of thousands of rows.
    by_amount = {}
    for s in leftover_settlements:
        by_amount.setdefault((s["currency"], s["gross_minor"]), []).append(s)

    for txn in leftover_ledger:
        expected_date = date.fromisoformat(txn["expected_date"])
        best = None
        for s in by_amount.get((txn["currency"], txn["expected_minor"]), []):
            if s["settlement_id"] in consumed:
                continue
            day_diff = abs((date.fromisoformat(s["settlement_date"])
                            - expected_date).days)
            if day_diff > FUZZY_DATE_TOLERANCE_DAYS:
                continue
            sim = similarity(txn["bank_reference"], s["bank_reference"])
            if sim < FUZZY_SIM_THRESHOLD:
                continue
            key = (-sim, day_diff, s["settlement_id"])
            if best is None or key < best[0]:
                best = (key, s, sim)
        if best is not None:
            _, s, sim = best
            add_match(txn, s, "fuzzy", sim=sim)
            add_exception(
                "reference_mismatch", txn, s,
                detail=(f"Reference differs but amount, currency and date "
                        f"align: expected {txn['bank_reference']!r}, settled "
                        f"{s['bank_reference']!r} (similarity {sim:.2f}). "
                        f"Likely typo, truncation or transposition; matched "
                        f"by the fuzzy pass."),
                risk_minor=0, sim=sim)
            log.info("FUZZY %s <-> %s (similarity %.3f)",
                     txn["txn_id"], s["settlement_id"], sim)
        else:
            add_exception(
                "missing", txn,
                detail=("No settlement found for this expected collection, "
                        "even after fuzzy matching. Money not received."),
                risk_minor=txn["expected_minor"])

    # Anything left on the settlement side has no ledger partner at all.
    for s in settlements:
        if s["settlement_id"] not in consumed:
            add_exception(
                "unmatched_settlement", s=s,
                detail=("Settlement with no matching ledger row (unknown "
                        "reference and no fuzzy candidate). Possible "
                        "unexpected credit."),
                risk_minor=s["gross_minor"])

    exceptions.sort(key=lambda e: e["exception_id"])
    matches.sort(key=lambda m: m["match_id"])
    return matches, exceptions


# ---------------------------------------------------------------------------
# Daily report (step 4)
# ---------------------------------------------------------------------------
def build_report(ledger, settlements, matches, exceptions) -> dict:
    matched_txn_ids = {m["txn_id"] for m in matches}
    exact = sum(1 for m in matches if m["match_type"] == "exact")
    fuzzy = len(matches) - exact

    per_currency = {}
    for txn in ledger:
        c = per_currency.setdefault(txn["currency"], {
            "decimals": txn["decimals"],
            "ledger_count": 0, "ledger_expected_minor": 0,
            "settlement_count": 0, "settled_gross_minor": 0,
            "matched_count": 0, "matched_expected_minor": 0,
            "unmatched_ledger_count": 0, "unmatched_ledger_minor": 0,
            "money_at_risk_minor": 0, "late_delayed_minor": 0,
            "exceptions": {},
        })
        c["ledger_count"] += 1
        c["ledger_expected_minor"] += txn["expected_minor"]
        if txn["txn_id"] in matched_txn_ids:
            c["matched_count"] += 1
            c["matched_expected_minor"] += txn["expected_minor"]
        else:
            c["unmatched_ledger_count"] += 1
            c["unmatched_ledger_minor"] += txn["expected_minor"]
    for s in settlements:
        c = per_currency.get(s["currency"])
        if c is not None:
            c["settlement_count"] += 1
            c["settled_gross_minor"] += s["gross_minor"]
    for e in exceptions:
        c = per_currency.get(e["currency"])
        if c is None:
            continue
        et = e["exception_type"]
        c["exceptions"][et] = c["exceptions"].get(et, 0) + 1
        c["money_at_risk_minor"] += e["money_at_risk_minor"]
        if et == "late" and e.get("settled_minor") is not None:
            c["late_delayed_minor"] += e["settled_minor"]

    type_counts = {}
    for e in exceptions:
        type_counts[e["exception_type"]] = \
            type_counts.get(e["exception_type"], 0) + 1

    return {
        "inputs": {"ledger_rows": len(ledger),
                   "settlement_rows": len(settlements)},
        "matched": {"total": len(matches), "exact": exact, "fuzzy": fuzzy},
        "unmatched_ledger_rows": len(ledger) - len(matched_txn_ids),
        "exceptions_total": len(exceptions),
        "exception_counts": dict(sorted(type_counts.items())),
        "per_currency": dict(sorted(per_currency.items())),
    }


def render_report_md(report: dict) -> str:
    lines = ["# Daily Reconciliation Report", ""]
    inp = report["inputs"]
    m = report["matched"]
    lines += [
        f"- Ledger rows: **{inp['ledger_rows']:,}** | "
        f"Settlement rows: **{inp['settlement_rows']:,}**",
        f"- Matched: **{m['total']:,}** "
        f"(exact {m['exact']:,}, fuzzy {m['fuzzy']:,})",
        f"- Unmatched ledger rows: **{report['unmatched_ledger_rows']:,}**",
        f"- Exceptions: **{report['exceptions_total']:,}**",
        "",
        "## Exceptions by type",
        "",
        "| Type | Count |",
        "|---|---:|",
    ]
    for et, n in report["exception_counts"].items():
        lines.append(f"| {et} | {n} |")
    lines += [
        "",
        "## Per-currency totals (amounts in major units, exact minor-unit math)",
        "",
        "| Currency | Ledger rows | Expected | Settled (gross) | Matched rows "
        "| Matched value | Unmatched rows | Unmatched value | Money at risk "
        "| Delayed (late) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for code, c in report["per_currency"].items():
        d = c["decimals"]
        fa = lambda v: fmt_amount(v, d)  # noqa: E731
        lines.append(
            f"| {code} | {c['ledger_count']:,} "
            f"| {fa(c['ledger_expected_minor'])} "
            f"| {fa(c['settled_gross_minor'])} "
            f"| {c['matched_count']:,} "
            f"| {fa(c['matched_expected_minor'])} "
            f"| {c['unmatched_ledger_count']:,} "
            f"| {fa(c['unmatched_ledger_minor'])} "
            f"| {fa(c['money_at_risk_minor'])} "
            f"| {fa(c['late_delayed_minor'])} |")
    lines += [
        "",
        "Money at risk = missing collections (full expected value) + "
        "amount-mismatch differences + duplicate extra payments. "
        "Late and recovered reference mismatches carry no loss risk; "
        "late value is shown separately as delayed.",
        "",
        "Currencies are never summed across codes (no FX conversion).",
        "",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Main run
# ---------------------------------------------------------------------------
def run(outdir: Path, quiet: bool = False) -> int:
    logdir = PROJECT / "logs"
    logdir.mkdir(parents=True, exist_ok=True)
    outdir.mkdir(parents=True, exist_ok=True)

    log = logging.getLogger("matcher")
    log.setLevel(logging.INFO)
    if not log.handlers:
        fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
        fh = logging.FileHandler(logdir / "matcher.log", encoding="utf-8")
        fh.setFormatter(fmt)
        log.addHandler(fh)
        if not quiet:
            sh = logging.StreamHandler(sys.stdout)
            sh.setFormatter(fmt)
            log.addHandler(sh)

    status_path = outdir / "matcher_status.json"

    def write_status(**kw):
        status = {}
        if status_path.exists():
            try:
                status = json.loads(status_path.read_text())
            except (json.JSONDecodeError, OSError):
                status = {}
        for key, value in kw.items():
            if value is None:
                status.pop(key, None)
            else:
                status[key] = value
        status_path.write_text(json.dumps(status, indent=2) + "\n")

    write_status(state="running", pid=os.getpid(),
                 started_at=datetime.now().isoformat(timespec="seconds"),
                 finished_at=None, error=None, counts=None)
    log.info("=== matcher run started (pid %d) ===", os.getpid())

    try:
        # The matcher consumes ONLY staged data. It never opens the raw CSVs
        # and never opens data/answer_key.json (grading is grade.py's job).
        pipe_status = json.loads((outdir / "status.json").read_text())
        if pipe_status.get("state") != "completed":
            raise RuntimeError(
                f"ingestion status is {pipe_status.get('state')!r}; "
                f"run pipeline.py successfully first")
        ledger = load_jsonl(outdir / "staging_ledger.jsonl")
        settlements = load_jsonl(outdir / "staging_settlement.jsonl")
        log.info("loaded %d ledger and %d settlement staged records",
                 len(ledger), len(settlements))

        matches, exceptions = match(ledger, settlements, log)
        report = build_report(ledger, settlements, matches, exceptions)

        write_jsonl(outdir / "matches.jsonl", matches)
        write_jsonl(outdir / "exceptions.jsonl", exceptions)
        (outdir / "daily_report.json").write_text(
            json.dumps(report, indent=2, ensure_ascii=True) + "\n")
        (outdir / "daily_report.md").write_text(render_report_md(report))

        notifications = [
            {"type": "exception", "severity": "warning",
             "exception_id": e["exception_id"],
             "exception_type": e["exception_type"],
             "message": e["detail"]}
            for e in exceptions
        ]
        notifications.append({
            "type": "matching_complete", "severity": "info",
            "counts": report["matched"] | {
                "exceptions": len(exceptions),
                "unmatched_ledger": report["unmatched_ledger_rows"]},
            "message": (f"Matching finished: {report['matched']['total']} "
                        f"matched ({report['matched']['fuzzy']} fuzzy), "
                        f"{len(exceptions)} exceptions, "
                        f"{report['unmatched_ledger_rows']} unmatched "
                        f"ledger rows."),
        })
        write_jsonl(outdir / "matcher_notifications.jsonl", notifications)
    except Exception as exc:
        log.error("FATAL: %s", exc)
        for name in RESULT_FILES:
            stale = outdir / name
            if stale.exists():
                stale.unlink()
        write_status(state="failed", error=str(exc),
                     finished_at=datetime.now().isoformat(timespec="seconds"))
        return 1

    counts = {
        "matched": report["matched"]["total"],
        "exact": report["matched"]["exact"],
        "fuzzy": report["matched"]["fuzzy"],
        "exceptions": len(exceptions),
        "exception_counts": report["exception_counts"],
        "unmatched_ledger": report["unmatched_ledger_rows"],
    }
    write_status(state="completed", error=None,
                 finished_at=datetime.now().isoformat(timespec="seconds"),
                 counts=counts, outputs=RESULT_FILES)
    log.info("=== matcher run completed: %s ===", counts)
    log.info("daily report: %s", outdir / "daily_report.md")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--outdir", type=Path, default=PROJECT / "output",
                        help="directory holding the staged data")
    parser.add_argument("--background", action="store_true",
                        help="detach and run in the background")
    parser.add_argument("--quiet", action="store_true",
                        help="log to file only (used by --background)")
    args = parser.parse_args()

    if args.background:
        logdir = PROJECT / "logs"
        logdir.mkdir(parents=True, exist_ok=True)
        logfile = (logdir / "matcher.log").open("a", encoding="utf-8")
        proc = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()),
             "--outdir", str(args.outdir), "--quiet"],
            stdout=logfile, stderr=subprocess.STDOUT,
            start_new_session=True)
        print(f"matcher running in background (pid {proc.pid})")
        print(f"follow: {logdir / 'matcher.log'}")
        print(f"status: {args.outdir / 'matcher_status.json'}")
        return

    sys.exit(run(args.outdir, quiet=args.quiet))


if __name__ == "__main__":
    main()