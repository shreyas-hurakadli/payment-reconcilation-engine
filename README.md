# Task 9 — Payment Reconciliation Engine

Submission cover sheet. The engine reconciles a ledger of expected
collections against a bank/UPI settlement file: it generates realistic
synthetic data, ingests it without letting one bad row stop the run,
matches in two passes (exact, then fuzzy), classifies every break,
reports money at risk per currency, offers a resolution workbench, and
grades itself against a hidden answer key.

Environment: Python 3 standard library only (developed on 3.15), no
database, no third-party packages, no network calls. All money is integer
minor units (paise / yen / fils) — no floating-point money math anywhere.
Everything lives in this one directory.

## Deliverables checklist

| Assignment deliverable | Artifact |
|---|---|
| Code: generator | `generate_data.py` |
| Code: ingestion pipeline | `pipeline.py` |
| Code: matcher | `matcher.py` |
| Code: workbench | `workbench.py` |
| Answer key | `data/answer_key.json` (300 seeded breaks; grading-only) |
| Precision/recall table per error type | `output/grading_report.md` / `.json` (summary below) |
| Sample daily reconciliation report | `output/daily_report.md` / `.json` |
| ~1-page write-up | `WRITEUP.md` |
| Single zip submission | `task9_reconciliation.zip` — packaging command and manifest below |

Supporting code: `grade.py` (step 6 grader, the only program that reads
the answer key) and `run_all.py` (runs the whole chain in order).

## How to run

```bash
python3 generate_data.py --seed 42   # regenerate data/ (already shipped)
python3 run_all.py                   # ingest -> match -> report -> grade
python3 workbench.py                 # open http://127.0.0.1:8765
```

`run_all.py --background` detaches the chain (follow `logs/`);
`pipeline.py` and `matcher.py` also accept `--background` individually.
The workbench is a local dashboard-style web page: overview stats and a
per-day activity curve, largest breaks, per-currency money-at-risk cards,
a filterable exception list with detail view, resolve-with-reason /
reopen / full history, a rejected-rows view (full raw data + reason), and
the daily report. Views deep-link via `#dash`, `#exc`, `#rej`, `#rep`.

Resolutions are **user actions only**: nothing in the pipeline, matcher or
grader ever resolves an exception. The shipped state starts empty
(`output/workbench_state.json`, append-only events) and survives reruns.

## Where each task step is satisfied

| Step | Implementation |
|---|---|
| 1 Generator | `generate_data.py`: 12,000 ledger rows, 11,992 settlement rows, 5 seeded break types, mixed date formats, whitespace noise, fees, 0/2/3-decimal currencies, 12 structurally corrupt rows |
| 2 Ingestion | `pipeline.py`: per-row validation, quarantine with full raw row + reason, staging JSONL; one bad row never stops the run |
| 3 Two-pass matching | `matcher.py`: exact on (currency, reference, amount), then fuzzy on leftovers (exact amount, ±1 day, Levenshtein similarity ≥ 0.70) |
| 4 Classification + report | `matcher.py`: 6 exception types; `output/daily_report.md` with matched/unmatched totals and money at risk per currency |
| 5 Workbench | `workbench.py`: view, resolve with reason, reopen, history; rejected-row notifications |
| 6 Grading | `grade.py`: precision/recall per type, false-match count, fuzzy-mistake explanations; matcher never reads the key |
| 7 Rerun safety | Deterministic result files + SHA-256 proof (`output/rerun_proof.sha256`); see below |

## Results on the shipped dataset (seed 42)

12,000 ledger rows; 11,992 settlement rows of which 12 corrupt rows are
rejected by ingestion (11,980 staged). Matched: **11,890** (11,820 exact +
70 fuzzy). Unmatched ledger rows: 110 (60 missing + 50 amount mismatch).
Exceptions: **300**.

| Error type | Seeded | Detected | Precision | Recall |
|---|---:|---:|---:|---:|
| missing | 60 | 60 | 1.000 | 1.000 |
| duplicate | 40 | 40 | 1.000 | 1.000 |
| amount_mismatch | 50 | 50 | 1.000 | 1.000 |
| late | 80 | 80 | 1.000 | 1.000 |
| reference_mismatch | 70 | 70 | 1.000 | 1.000 |

False matches: **0**. Fuzzy-pass mistakes: **0**. Full audit trail in
`output/grading_report.json`; money at risk per currency in
`output/daily_report.md`.

## Rerun safety and proof (step 7)

The 12 result files below are pure functions of the inputs — no
timestamps, pids or run counters inside them. Files are rewritten
wholesale, never appended, so a second run cannot duplicate records;
match/exception ids are unique and every settlement is consumed once.
Exception ids derive from the data (`type:txn_id`), so user resolutions
keyed by them survive reruns; the matcher never touches the state file.

```bash
python3 run_all.py                          # run again on the same inputs
sha256sum -c output/rerun_proof.sha256      # all 12 files: OK
```

The proof covers exactly: `staging_ledger.jsonl`,
`staging_settlement.jsonl`, `rejected_rows.jsonl`, `rejected_rows.log`,
`notifications.jsonl`, `matches.jsonl`, `exceptions.jsonl`,
`daily_report.json`, `daily_report.md`, `matcher_notifications.jsonl`,
`grading_report.json`, `grading_report.md`. Excluded by design:
`status.json`, `matcher_status.json` (pid/timestamps) and
`workbench_state.json` (user actions). To regenerate the proof after a
run: `sha256sum` those 12 paths into `output/rerun_proof.sha256`.

## Repository layout

Code: the six `.py` files above plus this README and `WRITEUP.md`.
Inputs: `data/ledger.csv`, `data/settlement.csv`, `data/answer_key.json`.
Outputs (`output/`): staging JSONL, rejected rows (`.jsonl` + `.log`),
matches, exceptions, daily report, grading report, notifications, run
status, workbench state, rerun proof. Logs: append-only `logs/`.
`data/`, `output/`, `logs/` are git-ignored; the zip below carries them.

UI variants: `main` holds the centered-card dashboard; branch
`ui-fullwidth` holds the full-bleed, neutral-background layout. Both are
functionally identical.

## Packaging the submission zip

Run from the project root (stdlib only):

```bash
python3 - <<'PY'
import zipfile
files = ["generate_data.py","pipeline.py","matcher.py","grade.py","workbench.py",
         "run_all.py","README.md","WRITEUP.md","tasks.txt",
         "data/ledger.csv","data/settlement.csv","data/answer_key.json",
         "output/daily_report.md","output/daily_report.json",
         "output/grading_report.md","output/grading_report.json",
         "output/exceptions.jsonl","output/matches.jsonl",
         "output/rejected_rows.jsonl","output/rejected_rows.log",
         "output/notifications.jsonl","output/matcher_notifications.jsonl",
         "output/status.json","output/matcher_status.json",
         "output/rerun_proof.sha256"]
with zipfile.ZipFile("task9_reconciliation.zip","w",zipfile.ZIP_DEFLATED) as z:
    for f in files: z.write(f, "task9/"+f)
PY
```

Manifest: 6 code files, 3 docs + task text, 3 data files (incl. answer
key), 14 output artifacts (reports, exceptions, matches, rejected rows,
notifications, statuses, rerun proof). User resolution state is
deliberately **not** shipped. Verify after packing: extract elsewhere and
run `python3 run_all.py`, then `sha256sum -c output/rerun_proof.sha256`.