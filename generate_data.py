#!/usr/bin/env python3
"""Generate synthetic reconciliation data for Task.

Outputs (into ./data by default):
  ledger.csv       - payments we expected to collect (clean, DD-MM-YYYY dates)
  settlement.csv   - what the bank/UPI provider actually settled (imperfect)
  answer_key.json  - every deliberately planted break, for grading ONLY.
                     The matcher must NEVER read this file.

Realism modeled on:
  - UPI/IMPS: 12-digit RRN references
  - NEFT:     16-character UTR (bank code + Julian date + sequence)
  - SWIFT:    end-to-end references, foreign currencies
  - ISO 4217 minor units: JPY has 0 decimals; KWD/BHD/JOD have 3.
    All money is handled as integer minor units (paise, yen, fils).
    No floating-point money arithmetic anywhere.

Seeded breaks (~2.5% of transactions, disjoint sets):
  missing            - ledger row with no settlement row
  duplicate          - same payment settled twice (two settlement ids)
  amount_mismatch    - settled amount shifted or digits transposed
  late               - settlement date one day after expected date
  reference_mismatch - typo, truncation, or adjacent swap in the reference

Realistic noise (NOT breaks, NOT in the answer key):
  - mixed settlement date formats (DD-MM-YYYY, DD/MM/YY, YYYY-MM-DD)
  - extra whitespace on ~3% of settlement references
  - fees deducted before settlement (UPI 1%, SWIFT 1%, JPY flat 300 yen)
  - some JPY settlement amounts exported with two decimals ("15000.00")
  - 12 structurally corrupt settlement rows (impossible dates, unknown
    currency, non-numeric amounts, wrong precision, fractional yen, empty
    reference, truncated rows, negative amount). These are UNREADABLE rows:
    the ingestion pipeline must reject and log them. They never reach the
    matcher and are never in the answer key.

Deterministic: same --seed produces byte-identical files.
"""

import argparse
import csv
import json
import math
import random
from datetime import date, timedelta
from pathlib import Path

# ---------------------------------------------------------------------------
# Currency table: ISO 4217 exponent (decimal places) and amount ranges
# expressed in integer minor units.
# ---------------------------------------------------------------------------
CURRENCIES = {
    # code: (decimals, min_minor, max_minor, share)
    "INR": (2, 5_000, 20_000_000, 0.65),      # Rs 50 - Rs 2,00,000
    "USD": (2, 1_000, 2_000_000, 0.10),       # $10 - $20,000
    "EUR": (2, 1_000, 2_000_000, 0.07),
    "GBP": (2, 1_000, 1_500_000, 0.04),
    "AED": (2, 5_000, 7_500_000, 0.04),
    "JPY": (0, 1_000, 2_000_000, 0.05),       # whole yen, no decimals
    "KWD": (3, 5_000, 5_000_000, 0.02),       # fils: 3 decimals
    "BHD": (3, 5_000, 5_000_000, 0.015),
    "JOD": (3, 5_000, 5_000_000, 0.015),
}

# Break counts per 12,000 transactions (scaled if --transactions differs).
BREAK_RATES = {
    "missing": 60 / 12_000,
    "duplicate": 40 / 12_000,
    "amount_mismatch": 50 / 12_000,
    "late": 80 / 12_000,
    "reference_mismatch": 70 / 12_000,
}

NEFT_BANK_CODES = ["HDFC", "SBIN", "ICIC", "AXIS", "KKBK", "PUNB"]

INDIAN_CUSTOMERS = [
    "Aarav Traders", "Mehta Textiles", "Kaveri Foods", "Sharma Electronics",
    "Blue Lotus Cafe", "Nandi Hardware", "Coastal Spices Pvt Ltd",
    "Deccan Logistics", "Iyer & Sons", "Greenfield Organics",
    "Patel Auto Parts", "Sundaram Steel", "Vindhya Papers",
    "Krishna Dairy Farm", "Malabar Timbers", "Orchid Pharma",
    "Rajputana Crafts", "Silverline Jewels", "Tapti Chemicals",
    "Zenith Computers",
]
INTL_CUSTOMERS = [
    "Alpen Handels GmbH", "Baltic Trading OY", "Cedar Imports Ltd",
    "Dune General Trading LLC", "Eastgate Supplies Pte Ltd",
    "Fjord Maritime AS", "Gulf Star Contracting", "Harborline Inc",
    "Iberia Componentes SA", "Jade Pacific Co Ltd",
    "Kuwait Falcon WLL", "Levant Supplies Co", "Osaka Bussan KK",
    "Rhine Logistik AG", "Sahara Distribution SARL",
]

DATE_FORMATS = ["%d-%m-%Y", "%d/%m/%y", "%Y-%m-%d"]
DATE_FORMAT_WEIGHTS = [0.45, 0.30, 0.25]


def fmt_amount(minor: int, decimals: int) -> str:
    """Format integer minor units as a decimal string with exact precision."""
    if decimals == 0:
        return str(minor)
    factor = 10 ** decimals
    return f"{minor // factor}.{minor % factor:0{decimals}d}"


def pick_currency(rng: random.Random) -> str:
    r = rng.random()
    acc = 0.0
    for code, (_, _, _, share) in CURRENCIES.items():
        acc += share
        if r < acc:
            return code
    return "INR"


def log_uniform_int(rng: random.Random, lo: int, hi: int) -> int:
    """Log-uniform sample so small payments are common, large ones rare."""
    return int(math.exp(rng.uniform(math.log(lo), math.log(hi))))


def make_reference(rng: random.Random, channel: str, txn_date: date,
                   seq: int, used: set) -> str:
    """Channel-appropriate unique reference: RRN, UTR, or SWIFT E2E id."""
    while True:
        if channel in ("UPI", "IMPS"):
            # RRN: exactly 12 digits, first digit non-zero.
            ref = str(rng.randint(1, 9)) + "".join(
                str(rng.randint(0, 9)) for _ in range(11))
        elif channel == "NEFT":
            # UTR: 16 chars = bank code (4) + Julian date (3) + sequence (9).
            bank = rng.choice(NEFT_BANK_CODES)
            ref = f"{bank}{txn_date.timetuple().tm_yday:03d}{seq:09d}"
        else:  # SWIFT
            ref = f"E2E-{txn_date:%Y%m%d}-{seq:06d}"
        if ref not in used:
            used.add(ref)
            return ref


def compute_fee(channel: str, currency: str, gross_minor: int) -> int:
    """Fees in integer minor units. JPY fee is whole yen; dinars keep fils."""
    if channel == "UPI":
        return gross_minor // 100            # 1%, floor to paise
    if channel == "SWIFT":
        if currency == "JPY":
            return 300                       # flat 300 yen
        return gross_minor // 100            # 1%, floor to minor unit
    return 0                                 # NEFT / IMPS: no fee


def mutate_reference(rng: random.Random, ref: str, used: set) -> tuple:
    """Return (broken_ref, mutation_kind). Keeps the break realistic."""
    for _ in range(20):
        kind = rng.choice(["typo", "truncate", "swap"])
        if kind == "typo" and len(ref) >= 4:
            i = rng.randrange(len(ref))
            ch = ref[i]
            if ch.isdigit():
                repl = str((int(ch) + rng.randint(1, 9)) % 10)
            elif ch.isalpha():
                repl = chr(ord("A") + (ord(ch.upper()) - ord("A")
                                       + rng.randint(1, 25)) % 26)
                if ch.islower():
                    repl = repl.lower()
            else:
                continue
            broken = ref[:i] + repl + ref[i + 1:]
        elif kind == "truncate" and len(ref) >= 6:
            broken = ref[:-(rng.randint(2, 3))]
        elif kind == "swap" and len(ref) >= 4:
            i = rng.randrange(len(ref) - 1)
            if ref[i] == ref[i + 1]:
                continue
            broken = ref[:i] + ref[i + 1] + ref[i] + ref[i + 2:]
        else:
            continue
        if broken != ref and broken not in used:
            used.add(broken)
            return broken, kind
    # Fallback: guaranteed-unique typo on the last character.
    broken = ref[:-1] + ("0" if ref[-1] != "0" else "1")
    used.add(broken)
    return broken, "typo"


def mutate_amount(rng: random.Random, minor: int, decimals: int) -> tuple:
    """Currency-aware amount break. Returns (new_minor, mutation_kind).

    Shift magnitudes: 10-500 in the currency's 'natural' small unit
    (Rs 10-500, yen 10-500, 0.010-0.500 dinar). 30% of breaks are digit
    transpositions instead, a realistic keying slip.
    """
    if rng.random() < 0.30:
        s = str(minor)
        for _ in range(20):
            i = rng.randrange(len(s) - 1)
            if s[i] != s[i + 1]:
                swapped = s[:i] + s[i + 1] + s[i] + s[i + 2:]
                new = int(swapped)
                if new > 0 and new != minor:
                    return new, "digit_transposition"
    scale = 1 if decimals == 0 else (1 if decimals == 3 else 100)
    # decimals 2 -> shift 1000..50000 minor (Rs 10-500)
    # decimals 3 -> shift 10..500 minor (0.010-0.500)
    # decimals 0 -> shift 10..500 minor (yen 10-500)
    delta = rng.randint(10, 500) * scale
    if rng.random() < 0.5:
        delta = -delta
    new = minor + delta
    if new <= 0:
        new = minor + abs(delta)
    return new, "amount_shift"


# ---------------------------------------------------------------------------
# Structurally corrupt settlement rows. Each fails a DIFFERENT ingestion
# validation rule, so the rejected-row log shows varied reasons. These are
# noise, not breaks: never in the answer key, never seen by the matcher.
# ---------------------------------------------------------------------------
CORRUPT_SPECS = [
    # (kind, field overrides)
    ("impossible_date",    {"settlement_date": "31-02-2026"}),   # Feb 31
    ("garbage_date",       {"settlement_date": "16-NOV-2026"}),
    ("unknown_currency",   {"currency": "XYZ"}),
    ("non_numeric_amount", {"gross_amount": "12O4.50"}),         # letter O
    ("wrong_precision",    {"gross_amount": "100.999", "fee": "1.009",
                            "net_amount": "99.990"}),            # INR, 3 dp
    ("fractional_yen",     {"currency": "JPY", "gross_amount": "1500.5",
                            "fee": "300", "net_amount": "1200.5"}),
    ("empty_reference",    {"bank_reference": ""}),
    ("truncated_row",      {"_truncate_to": 5}),                 # 5 of 8 cols
    ("negative_amount",    {"gross_amount": "-500.00", "fee": "0.00",
                            "net_amount": "-500.00"}),
    ("impossible_date",    {"settlement_date": "31-11-2026"}),   # Nov 31
    ("non_numeric_amount", {"gross_amount": "12OO.00"}),         # two letter Os
    ("truncated_row",      {"_truncate_to": 6}),                 # 6 of 8 cols
]


def make_corrupt_rows(rng: random.Random, used: set) -> list:
    """Build the corrupt settlement rows. References are unique RRNs that
    collide with no ledger reference, so they can never accidentally match.
    """
    rows = []
    for kind, overrides in CORRUPT_SPECS:
        row = {
            "_idx": None,
            "_break": "corrupt",
            "_corrupt_kind": kind,
            "bank_reference": make_reference(rng, "UPI", date(2026, 11, 15),
                                             900_000, used),
            "settlement_date": "15-11-2026",
            "gross_amount": "2500.00",
            "fee": "25.00",
            "net_amount": "2475.00",
            "currency": "INR",
            "status": "SETTLED",
        }
        row.update(overrides)
        rows.append(row)
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seed", type=int, default=42,
                        help="random seed (same seed = identical files)")
    parser.add_argument("--transactions", type=int, default=12_000,
                        help="number of ledger transactions (>= 10000)")
    parser.add_argument("--outdir", type=Path,
                        default=Path(__file__).resolve().parent / "data",
                        help="output directory (kept inside this project)")
    args = parser.parse_args()

    n = args.transactions
    rng = random.Random(args.seed)
    outdir = args.outdir
    outdir.mkdir(parents=True, exist_ok=True)

    start_date = date(2026, 11, 1)
    used_refs: set = set()

    # ------------------------------------------------------------------
    # 1. Ledger: clean expected collections.
    # ------------------------------------------------------------------
    ledger = []
    for i in range(n):
        txn_date = start_date + timedelta(days=rng.randrange(30))
        currency = pick_currency(rng)
        decimals, lo, hi, _ = CURRENCIES[currency]
        if currency == "INR":
            channel = rng.choices(["UPI", "NEFT", "IMPS"],
                                  weights=[0.60, 0.25, 0.15])[0]
            customer = rng.choice(INDIAN_CUSTOMERS)
        else:
            channel = "SWIFT"
            customer = rng.choice(INTL_CUSTOMERS)
        gross = log_uniform_int(rng, lo, hi)
        ledger.append({
            "txn_id": f"TXN{i + 1:06d}",
            "invoice_ref": f"INV-2026-{i + 1:06d}",
            "channel": channel,
            "bank_reference": make_reference(rng, channel, txn_date,
                                             i + 1, used_refs),
            "expected_minor": gross,
            "currency": currency,
            "decimals": decimals,
            "expected_date": txn_date,
            "customer_name": customer,
        })

    # ------------------------------------------------------------------
    # 2. Pick disjoint break sets.
    # ------------------------------------------------------------------
    counts = {kind: max(1, round(n * rate))
              for kind, rate in BREAK_RATES.items()}
    pool = list(range(n))
    rng.shuffle(pool)
    breaks = {}
    cursor = 0
    for kind, count in counts.items():
        breaks[kind] = set(pool[cursor:cursor + count])
        cursor += count
    break_of = {}
    for kind, indices in breaks.items():
        for idx in indices:
            break_of[idx] = kind

    # ------------------------------------------------------------------
    # 3. Settlement rows: apply breaks, then realistic noise.
    # ------------------------------------------------------------------
    settlements = []   # each carries hidden _idx / _break for key building
    errors = []        # answer key entries, filled as breaks are planted

    for idx, txn in enumerate(ledger):
        kind = break_of.get(idx)
        if kind == "missing":
            errors.append({
                "txn_id": txn["txn_id"],
                "error_type": "missing",
                "detail": {
                    "bank_reference": txn["bank_reference"],
                    "expected_amount": fmt_amount(txn["expected_minor"],
                                                  txn["decimals"]),
                    "expected_date": txn["expected_date"].isoformat(),
                },
            })
            continue

        decimals = txn["decimals"]
        gross = txn["expected_minor"]
        ref = txn["bank_reference"]
        settle_date = txn["expected_date"]
        detail = {}

        if kind == "amount_mismatch":
            new_gross, how = mutate_amount(rng, gross, decimals)
            detail = {
                "expected_amount": fmt_amount(gross, decimals),
                "settled_amount": fmt_amount(new_gross, decimals),
                "mutation": how,
            }
            gross = new_gross
        elif kind == "late":
            settle_date = txn["expected_date"] + timedelta(days=1)
            detail = {
                "expected_date": txn["expected_date"].isoformat(),
                "settled_date": settle_date.isoformat(),
            }
        elif kind == "reference_mismatch":
            broken_ref, how = mutate_reference(rng, ref, used_refs)
            detail = {
                "expected_reference": ref,
                "settled_reference": broken_ref,
                "mutation": how,
            }
            ref = broken_ref

        fee = compute_fee(txn["channel"], txn["currency"], gross)
        net = gross - fee

        # --- noise (not breaks): whitespace, date formats, JPY ".00" ---
        if kind != "reference_mismatch" and rng.random() < 0.03:
            ref = " " * rng.randint(1, 2) + ref + " " * rng.randint(1, 2)
        date_fmt = rng.choices(DATE_FORMATS, weights=DATE_FORMAT_WEIGHTS)[0]
        jpy_two_decimals = (txn["currency"] == "JPY" and rng.random() < 0.40)
        # JPY noise: same yen value written with two decimals ("15000.00"),
        # so scale minor units by 100 before formatting with exponent 2.
        out_minor_scale = 100 if jpy_two_decimals else 1
        out_decimals = 2 if jpy_two_decimals else decimals

        row = {
            "_idx": idx,
            "_break": kind,
            "bank_reference": ref,
            "settlement_date": settle_date.strftime(date_fmt),
            "gross_amount": fmt_amount(gross * out_minor_scale, out_decimals),
            "fee": fmt_amount(fee * out_minor_scale, out_decimals),
            "net_amount": fmt_amount(net * out_minor_scale, out_decimals),
            "currency": txn["currency"],
            "status": "SETTLED",
        }
        settlements.append(row)

        if kind == "duplicate":
            dup = dict(row)
            dup["_break"] = "duplicate_copy"
            settlements.append(dup)
            detail = {
                "bank_reference": txn["bank_reference"],
                "amount": fmt_amount(gross, decimals),
            }

        if kind is not None:
            errors.append({
                "txn_id": txn["txn_id"],
                "error_type": kind,
                "detail": detail,
            })

    # ------------------------------------------------------------------
    # 4. Add corrupt rows, shuffle like a real bank file, assign ids.
    # ------------------------------------------------------------------
    corrupt = make_corrupt_rows(rng, used_refs)
    settlements.extend(corrupt)
    rng.shuffle(settlements)
    for j, row in enumerate(settlements):
        row["settlement_id"] = f"STL{j + 1:06d}"

    # Record which settlement ids belong to each duplicated payment.
    dup_ids = {}
    for row in settlements:
        if row["_break"] in ("duplicate", "duplicate_copy"):
            dup_ids.setdefault(row["_idx"], []).append(row["settlement_id"])
    for err in errors:
        if err["error_type"] == "duplicate":
            idx = next(i for i, t in enumerate(ledger)
                       if t["txn_id"] == err["txn_id"])
            err["detail"]["settlement_ids"] = sorted(dup_ids[idx])

    # ------------------------------------------------------------------
    # 5. Write files.
    # ------------------------------------------------------------------
    ledger_path = outdir / "ledger.csv"
    with ledger_path.open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["txn_id", "invoice_ref", "channel", "bank_reference",
                         "expected_amount", "currency", "expected_date",
                         "customer_name"])
        for t in ledger:
            writer.writerow([
                t["txn_id"], t["invoice_ref"], t["channel"],
                t["bank_reference"],
                fmt_amount(t["expected_minor"], t["decimals"]),
                t["currency"], t["expected_date"].strftime("%d-%m-%Y"),
                t["customer_name"],
            ])

    settlement_path = outdir / "settlement.csv"
    with settlement_path.open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["settlement_id", "bank_reference", "settlement_date",
                         "gross_amount", "fee", "net_amount", "currency",
                         "status"])
        for row in settlements:
            fields = [row["settlement_id"], row["bank_reference"],
                      row["settlement_date"], row["gross_amount"],
                      row["fee"], row["net_amount"], row["currency"],
                      row["status"]]
            if row.get("_truncate_to"):
                fields = fields[:row["_truncate_to"]]
            writer.writerow(fields)

    # GRADING ONLY. The matcher must never open this file.
    key_path = outdir / "answer_key.json"
    errors.sort(key=lambda e: e["txn_id"])
    with key_path.open("w") as f:
        json.dump({"seed": args.seed, "transaction_count": n,
                   "errors": errors}, f, indent=2)
        f.write("\n")

    # ------------------------------------------------------------------
    # 6. Summary (no secrets beyond counts).
    # ------------------------------------------------------------------
    print(f"Ledger rows:      {len(ledger):>7,}  -> {ledger_path}")
    print(f"Settlement rows:  {len(settlements):>7,}  -> {settlement_path}")
    print(f"Answer key:       {len(errors):>7,} breaks -> {key_path}")
    print("\nSeeded breaks:")
    for kind, count in counts.items():
        print(f"  {kind:<20} {count:>5}")
    print("\nCurrency mix (ledger):")
    mix = {}
    for t in ledger:
        mix[t["currency"]] = mix.get(t["currency"], 0) + 1
    for code in CURRENCIES:
        print(f"  {code} ({CURRENCIES[code][0]} decimals): {mix.get(code, 0):>6,}")
    print("\nNoise (not in answer key): mixed date formats, ~3% whitespace")
    print("references, fees deducted, some JPY amounts written as 'X.00'.")
    print(f"\nCorrupt rows (must be rejected by ingestion): {len(corrupt)}")
    corrupt_kinds = {}
    for row in corrupt:
        k = row["_corrupt_kind"]
        corrupt_kinds[k] = corrupt_kinds.get(k, 0) + 1
    for kind, count in corrupt_kinds.items():
        print(f"  {kind:<20} {count:>5}")


if __name__ == "__main__":
    main()
