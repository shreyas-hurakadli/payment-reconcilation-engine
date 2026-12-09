#!/usr/bin/env python3
"""Ingestion pipeline for Task 9 (step 2): load the files safely.

Loads ledger.csv and settlement.csv fully into memory, then validates and
normalizes EVERY row individually. One bad row never stops the run: it is
rejected, logged with its full raw data and the exact reason, and the run
continues. Good rows are staged for the matcher (a later step).

Robustness: files are read with surrogateescape so an invalid UTF-8 byte
rejects only its own row; control characters, oversized fields, and reader
errors are likewise quarantined per-row (a reader-level error skips the
remainder of that file with a logged reason, never the whole run).
Line numbers in the rejected log are physical file lines.

Output invariant: result files always reflect the last SUCCESSFUL run.
On a fatal failure they are removed and status.json says "failed", so no
consumer can mistake stale data for current results.

This is the "equivalent staging step" the task asks for: raw CSV rows go in,
clean typed records come out, and unreadable rows are quarantined.

Outputs (plain files, no database):
  output/staging_ledger.jsonl      normalized ledger rows
  output/staging_settlement.jsonl  normalized settlement rows
  output/rejected_rows.jsonl       every rejected row + reason
  output/rejected_rows.log         human-readable rejection log
  output/notifications.jsonl       alerts the workbench shows to the user
  output/status.json               run state (running/completed/failed)
  logs/pipeline.log                append-only run log

Determinism (task step 7): the RESULT files (staging, rejected rows,
notifications) contain no timestamps or run-specific data, so the same
inputs produce byte-identical outputs on every run. Timestamps live only
in status.json and the append-only run log.

Normalization rules:
  - references: leading/trailing whitespace stripped
  - dates: day-first; settlement accepts DD-MM-YYYY, DD/MM/YY, YYYY-MM-DD;
    ledger is strictly DD-MM-YYYY. All stored as ISO YYYY-MM-DD.
  - amounts: integer minor units per ISO 4217 (INR paise, JPY yen,
    KWD/BHD/JOD fils). JPY written as "15000.00" is legal noise (zero
    fraction); "1500.5" is not. No floating-point money math.

Usage:
  python3 pipeline.py                 # run in the foreground
  python3 pipeline.py --background    # detach; follow logs/pipeline.log
"""

import argparse
import csv
import io
import json
import logging
import os
import subprocess
import sys
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

PROJECT = Path(__file__).resolve().parent

# Allow large fields to be READ so they can be rejected per-row with a reason
# instead of aborting the whole file with csv.Error.
csv.field_size_limit(1024 * 1024)
MAX_FIELD_LEN = 1024

# Result files always reflect the last SUCCESSFUL run. On a fatal failure they
# are removed so nothing can consume stale data; status.json says "failed".
RESULT_FILES = ["staging_ledger.jsonl", "staging_settlement.jsonl",
                "rejected_rows.jsonl", "rejected_rows.log",
                "notifications.jsonl"]

# ISO 4217 exponents. Kept independent of the generator on purpose.
DECIMALS = {
    "INR": 2, "USD": 2, "EUR": 2, "GBP": 2, "AED": 2,
    "JPY": 0, "KWD": 3, "BHD": 3, "JOD": 3,
}

LEDGER_FIELDS = ["txn_id", "invoice_ref", "channel", "bank_reference",
                 "expected_amount", "currency", "expected_date",
                 "customer_name"]
SETTLEMENT_FIELDS = ["settlement_id", "bank_reference", "settlement_date",
                     "gross_amount", "fee", "net_amount", "currency",
                     "status"]

SETTLEMENT_DATE_FORMATS = ["%d-%m-%Y", "%d/%m/%y", "%Y-%m-%d"]
LEDGER_DATE_FORMAT = "%d-%m-%Y"


class RowRejected(Exception):
    """A row failed validation. Carries the rule name and a human reason."""

    def __init__(self, rule: str, reason: str):
        super().__init__(reason)
        self.rule = rule
        self.reason = reason


# ---------------------------------------------------------------------------
# Validation / normalization helpers. Each raises RowRejected with a specific
# rule so the rejected log shows WHY a row broke, not just that it broke.
# ---------------------------------------------------------------------------
def check_field_count(raw: list, fields: list) -> dict:
    if len(raw) != len(fields):
        raise RowRejected(
            "malformed_row",
            f"expected {len(fields)} fields, got {len(raw)}")
    rec = dict(zip(fields, raw))
    for name, value in rec.items():
        # Files are opened with errors="surrogateescape": an undecodable byte
        # survives as a surrogate character instead of killing the whole run.
        if any("\udc80" <= ch <= "\udcff" for ch in value):
            raise RowRejected("encoding_error",
                              f"invalid UTF-8 byte in field {name}: {value!r}")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise RowRejected("control_character",
                              f"control character in field {name}: {value!r}")
        if len(value) > MAX_FIELD_LEN:
            raise RowRejected("field_too_long",
                              f"field {name} exceeds {MAX_FIELD_LEN} "
                              f"characters (got {len(value)})")
    return rec


def require(rec: dict, names: list) -> None:
    for name in names:
        if not rec.get(name, "").strip():
            raise RowRejected("missing_field",
                              f"missing required field: {name}")


def check_currency(rec: dict) -> int:
    code = rec["currency"].strip()
    if code not in DECIMALS:
        raise RowRejected("unknown_currency",
                          f"unknown currency code: {code!r} "
                          f"(not in ISO 4217 table)")
    return DECIMALS[code]


def parse_amount(text: str, decimals: int, field: str) -> int:
    """Exact decimal -> integer minor units. Rejects bad precision."""
    try:
        value = Decimal(text.strip())
    except InvalidOperation:
        raise RowRejected("amount_not_numeric",
                          f"{field} is not a valid decimal: {text!r}")
    if not value.is_finite():
        raise RowRejected("amount_not_numeric",
                          f"{field} is not a finite number: {text!r}")
    quantum = Decimal(1).scaleb(-decimals)
    try:
        exact = value == value.quantize(quantum)
    except InvalidOperation:
        exact = False
    if not exact:
        raise RowRejected(
            "amount_precision",
            f"{field} {text!r} exceeds the currency's {decimals} "
            f"decimal place(s)")
    return int(value.scaleb(decimals))


def parse_date(text: str, formats: list) -> date:
    for fmt in formats:
        try:
            return datetime.strptime(text.strip(), fmt).date()
        except ValueError:
            continue
    raise RowRejected("bad_date",
                      f"unparseable date: {text!r} "
                      f"(no known format matched or invalid calendar date)")


# ---------------------------------------------------------------------------
# Per-file normalizers. Input: raw CSV fields. Output: clean staged record.
# ---------------------------------------------------------------------------
def normalize_ledger_row(raw: list) -> dict:
    rec = check_field_count(raw, LEDGER_FIELDS)
    require(rec, ["txn_id", "bank_reference", "expected_amount",
                  "currency", "expected_date"])
    decimals = check_currency(rec)
    minor = parse_amount(rec["expected_amount"], decimals, "expected_amount")
    if minor <= 0:
        raise RowRejected("amount_not_positive",
                          f"expected_amount must be positive: "
                          f"{rec['expected_amount']!r}")
    expected = parse_date(rec["expected_date"], [LEDGER_DATE_FORMAT])
    return {
        "txn_id": rec["txn_id"].strip(),
        "invoice_ref": rec["invoice_ref"].strip(),
        "channel": rec["channel"].strip(),
        "bank_reference": rec["bank_reference"].strip(),
        "expected_minor": minor,
        "currency": rec["currency"].strip(),
        "decimals": decimals,
        "expected_date": expected.isoformat(),
        "customer_name": rec["customer_name"].strip(),
    }


def normalize_settlement_row(raw: list) -> dict:
    rec = check_field_count(raw, SETTLEMENT_FIELDS)
    require(rec, ["settlement_id", "bank_reference", "settlement_date",
                  "gross_amount", "fee", "net_amount", "currency", "status"])
    decimals = check_currency(rec)
    gross = parse_amount(rec["gross_amount"], decimals, "gross_amount")
    fee = parse_amount(rec["fee"], decimals, "fee")
    net = parse_amount(rec["net_amount"], decimals, "net_amount")
    if gross <= 0:
        raise RowRejected("amount_not_positive",
                          f"gross_amount must be positive: "
                          f"{rec['gross_amount']!r}")
    if fee < 0 or net < 0:
        raise RowRejected("amount_not_positive",
                          f"fee and net_amount must be non-negative: "
                          f"fee={rec['fee']!r} net={rec['net_amount']!r}")
    if net != gross - fee:
        raise RowRejected("amount_inconsistent",
                          f"net_amount != gross_amount - fee "
                          f"({net} != {gross} - {fee} minor units)")
    settled = parse_date(rec["settlement_date"], SETTLEMENT_DATE_FORMATS)
    return {
        "settlement_id": rec["settlement_id"].strip(),
        "bank_reference": rec["bank_reference"].strip(),
        "settlement_date": settled.isoformat(),
        "gross_minor": gross,
        "fee_minor": fee,
        "net_minor": net,
        "currency": rec["currency"].strip(),
        "decimals": decimals,
        "status": rec["status"].strip(),
    }


# ---------------------------------------------------------------------------
# Ingestion: read every row, judge it individually, quarantine the bad ones.
# ---------------------------------------------------------------------------
def ingest_file(path: Path, fields: list, normalize, log) -> tuple:
    staged, rejected = [], []
    # surrogateescape: bad bytes become per-row rejects, not a fatal decode error
    with path.open(newline="", encoding="utf-8",
                   errors="surrogateescape") as f:
        reader = csv.reader(f)
        header = next(reader, None)
        if header != fields:
            raise RuntimeError(f"{path.name}: unexpected header {header!r}, "
                               f"expected {fields!r}")
        prev_line = reader.line_num
        while True:
            start_line = prev_line + 1  # physical line where this record starts
            try:
                raw = next(reader)
            except StopIteration:
                break
            except csv.Error as exc:
                # Reader-level corruption: quarantine the rest of this file
                # with a reason, but let the run continue with the other file.
                record = {
                    "file": path.name,
                    "line_number": start_line,
                    "record_id": "",
                    "raw_row": [],
                    "rule_failed": "csv_parse_error",
                    "reason": f"{exc}; remainder of file skipped",
                }
                rejected.append(record)
                log.warning("REJECTED %s line %d [csv_parse_error] %s",
                            path.name, start_line, record["reason"])
                break
            prev_line = reader.line_num
            try:
                staged.append(normalize(raw))
            except RowRejected as r:
                record = {
                    "file": path.name,
                    "line_number": start_line,
                    "record_id": raw[0] if raw else "",
                    "raw_row": raw,
                    "rule_failed": r.rule,
                    "reason": r.reason,
                }
                rejected.append(record)
                log.warning("REJECTED %s line %d [%s] %s | raw=%r",
                            path.name, start_line, r.rule, r.reason, raw)
    log.info("%s: %d read, %d staged, %d rejected",
             path.name, len(staged) + len(rejected), len(staged),
             len(rejected))
    return staged, rejected


def write_jsonl(path: Path, records: list) -> None:
    with path.open("w", encoding="utf-8") as f:
        for rec in records:
            # ensure_ascii: rejected raw rows may contain surrogate escapes
            # from undecodable bytes; ASCII-safe JSON keeps them writable.
            f.write(json.dumps(rec, ensure_ascii=True) + "\n")


def write_rejected_log(path: Path, rejected: list) -> None:
    # backslashreplace: raw rows may contain surrogate escapes
    with path.open("w", encoding="utf-8", errors="backslashreplace") as f:
        f.write(f"Rejected rows: {len(rejected)}\n")
        f.write("Each entry: file, line, raw row, rule failed, reason.\n\n")
        for rec in rejected:
            buf = io.StringIO()
            csv.writer(buf, lineterminator="\n").writerow(rec["raw_row"])
            raw_csv = buf.getvalue().rstrip("\n")
            f.write(f"{rec['file']} line {rec['line_number']} "
                    f"(id: {rec['record_id'] or '<none>'})\n")
            f.write(f"  raw:    {raw_csv}\n")
            f.write(f"  rule:   {rec['rule_failed']}\n")
            f.write(f"  reason: {rec['reason']}\n\n")


def write_status(path: Path, **kw) -> None:
    status = {}
    if path.exists():
        status = json.loads(path.read_text())
    for key, value in kw.items():
        if value is None:
            status.pop(key, None)   # clear stale keys (e.g. error from a past run)
        else:
            status[key] = value
    path.write_text(json.dumps(status, indent=2) + "\n")


# ---------------------------------------------------------------------------
# Main run
# ---------------------------------------------------------------------------
def run(datadir: Path, outdir: Path, quiet: bool = False) -> int:
    logdir = PROJECT / "logs"
    logdir.mkdir(parents=True, exist_ok=True)
    outdir.mkdir(parents=True, exist_ok=True)

    log = logging.getLogger("pipeline")
    log.setLevel(logging.INFO)
    if not log.handlers:  # repeated run() calls must not duplicate log lines
        fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
        fh = logging.FileHandler(logdir / "pipeline.log", encoding="utf-8")
        fh.setFormatter(fmt)
        log.addHandler(fh)
        if not quiet:
            sh = logging.StreamHandler(sys.stdout)
            sh.setFormatter(fmt)
            log.addHandler(sh)

    status_path = outdir / "status.json"
    started = datetime.now().isoformat(timespec="seconds")
    write_status(status_path, state="running", pid=os.getpid(),
                 started_at=started, finished_at=None, error=None,
                 counts=None, outputs=None, rejected_count=None,
                 datadir=str(datadir))
    log.info("=== ingestion run started (pid %d) ===", os.getpid())

    try:
        ledger, ledger_rej = ingest_file(
            datadir / "ledger.csv", LEDGER_FIELDS, normalize_ledger_row, log)
        settlement, settlement_rej = ingest_file(
            datadir / "settlement.csv", SETTLEMENT_FIELDS,
            normalize_settlement_row, log)
    except Exception as exc:
        log.error("FATAL: %s", exc)
        # Remove prior-run results so nothing consumes stale data as current.
        for name in RESULT_FILES:
            stale = outdir / name
            if stale.exists():
                stale.unlink()
        write_status(status_path, state="failed", error=str(exc),
                     finished_at=datetime.now().isoformat(timespec="seconds"))
        return 1

    rejected = ledger_rej + settlement_rej

    # --- result files (deterministic: no timestamps, no run-specific data) ---
    write_jsonl(outdir / "staging_ledger.jsonl", ledger)
    write_jsonl(outdir / "staging_settlement.jsonl", settlement)
    write_jsonl(outdir / "rejected_rows.jsonl", rejected)
    write_rejected_log(outdir / "rejected_rows.log", rejected)

    notifications = [
        {"type": "rejected_row", "severity": "warning", **rec}
        for rec in rejected
    ]
    counts = {
        "ledger_read": len(ledger) + len(ledger_rej),
        "ledger_staged": len(ledger),
        "ledger_rejected": len(ledger_rej),
        "settlement_read": len(settlement) + len(settlement_rej),
        "settlement_staged": len(settlement),
        "settlement_rejected": len(settlement_rej),
    }
    notifications.append({
        "type": "ingestion_complete", "severity": "info", "counts": counts,
        "message": (f"Ingestion finished: {counts['ledger_staged']} ledger "
                    f"and {counts['settlement_staged']} settlement rows "
                    f"staged; {len(rejected)} row(s) rejected."),
    })
    write_jsonl(outdir / "notifications.jsonl", notifications)

    write_status(status_path, state="completed", error=None,
                 finished_at=datetime.now().isoformat(timespec="seconds"),
                 counts=counts, rejected_count=len(rejected),
                 outputs=RESULT_FILES)
    log.info("=== ingestion run completed: %s ===", counts)
    if rejected:
        log.info("see %s for the %d rejected row(s)",
                 outdir / "rejected_rows.log", len(rejected))
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--datadir", type=Path, default=PROJECT / "data",
                        help="directory holding ledger.csv / settlement.csv")
    parser.add_argument("--outdir", type=Path, default=PROJECT / "output",
                        help="directory for staged data and logs")
    parser.add_argument("--background", action="store_true",
                        help="detach and run in the background")
    parser.add_argument("--quiet", action="store_true",
                        help="log to file only (used by --background)")
    args = parser.parse_args()

    if args.background:
        logdir = PROJECT / "logs"
        logdir.mkdir(parents=True, exist_ok=True)
        logfile = (logdir / "pipeline.log").open("a", encoding="utf-8")
        proc = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()),
             "--datadir", str(args.datadir), "--outdir", str(args.outdir),
             "--quiet"],
            stdout=logfile, stderr=subprocess.STDOUT,
            start_new_session=True)
        print(f"pipeline running in background (pid {proc.pid})")
        print(f"follow: {logdir / 'pipeline.log'}")
        print(f"status: {args.outdir / 'status.json'}")
        return

    sys.exit(run(args.datadir, args.outdir, quiet=args.quiet))


if __name__ == "__main__":
    main()
