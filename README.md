# Task 9 — Payment Reconciliation Engine

Reconciles a ledger of expected collections against a bank/UPI settlement
file: generates realistic synthetic data, ingests it safely, matches in two
passes, classifies exceptions, reports money at risk, provides a resolution
workbench, and grades itself against a hidden answer key.

No database. Plain files (CSV / JSONL / JSON / Markdown) and Python's
standard library only. All money is integer minor units — no floating-point
money math anywhere.

## Quick start

```bash
python3 generate_data.py --seed 42   # create data/ (already generated)
python3 run_all.py                   # ingest -> match -> report -> grade
python3 workbench.py                 # open http://127.0.0.1:8765
```

`run_all.py --background` detaches the whole chain; follow `logs/`.
Each stage also runs alone: `pipeline.py`, `matcher.py`, `grade.py`
(all support `--background` except the grader, which is instant).

## Files

| File | Role |
|---|---|
| `generate_data.py` | Synthetic ledger (12,000 rows) + settlement file (11,992 rows incl. 12 corrupt) + `data/answer_key.json` (300 seeded breaks). Deterministic per seed. |
| `pipeline.py` | Ingestion/staging: validates every row individually, quarantines bad rows with full raw data + reason, normalizes dates/currencies/amounts into `output/staging_*.jsonl`. |
| `matcher.py` | Two-pass matching (exact, then fuzzy), exception classification, daily reconciliation report. **Never reads the answer key.** |
| `grade.py` | The only program that reads the answer key: precision/recall per error type, false-match count, fuzzy-mistake explanations. |
| `workbench.py` | Local web workbench: view/filter exceptions, resolve with a reason, reopen, full history, rejected-row notifications. |
| `run_all.py` | Runs pipeline → matcher → grader in order. |
| `WRITEUP.md` | One-page write-up (matching rules, errors, rerun safety). |

## Outputs (`output/`)

- `staging_ledger.jsonl`, `staging_settlement.jsonl` — normalized records
- `rejected_rows.jsonl` / `.log` — every unreadable row, raw data + reason
- `matches.jsonl` — 11,890 matched pairs (11,820 exact + 70 fuzzy)
- `exceptions.jsonl` — 300 classified exceptions with stable ids
- `daily_report.md` / `.json` — totals and money at risk per currency
- `grading_report.md` / `.json` — precision/recall table, false matches
- `notifications.jsonl`, `matcher_notifications.jsonl` — workbench alerts
- `status.json`, `matcher_status.json` — run state (timestamps live here)
- `workbench_state.json` — append-only resolution history (survives reruns)

Logs are append-only in `logs/` (`pipeline.log`, `matcher.log`).

## Rerun safety (task step 7)

All result files are deterministic (no timestamps, no run-specific data).
Running `run_all.py` twice on the same inputs produces byte-identical
outputs — verified with SHA-256:

```bash
sha256sum output/*.jsonl output/*.md output/*.json > run1.sha   # after run 1
python3 run_all.py                                              # run 2
sha256sum -c run1.sha                                           # all OK
```

(`status.json` / `matcher_status.json` legitimately differ: pid/timestamps.)
Exception ids are derived from the data (`type:txn_id`), so workbench
resolutions keyed by those ids survive reruns; the matcher never touches
`workbench_state.json`.

## Results on the shipped dataset (seed 42)

| Error type | Seeded | Detected | Precision | Recall |
|---|---:|---:|---:|---:|
| missing | 60 | 60 | 1.000 | 1.000 |
| duplicate | 40 | 40 | 1.000 | 1.000 |
| amount_mismatch | 50 | 50 | 1.000 | 1.000 |
| late | 80 | 80 | 1.000 | 1.000 |
| reference_mismatch | 70 | 70 | 1.000 | 1.000 |

False matches: **0**. Ingestion rejected exactly the 12 corrupt rows.
See `output/grading_report.md` and `output/daily_report.md`.