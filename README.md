# Payment Reconciliation Engine

Reconciles a ledger of expected collections against a bank/UPI settlement
file. It generates realistic synthetic data, ingests it without letting
one bad row stop the run, matches payments in two passes (exact, then
fuzzy), classifies every break, reports money at risk per currency, and
provides a local web workbench for reviewing and resolving exceptions.
A separate grader measures the matcher against a hidden answer key.

Python 3.9+ standard library only (tested on 3.15). No database, no
third-party packages, no network calls. All money is integer minor units
(paise / yen / fils) — no floating-point money math.

## Quick start

```bash
python3 generate_data.py --seed 42   # create data/ (safe to re-run: same seed, same bytes)
python3 run_all.py                   # ingest -> match -> report -> grade
python3 workbench.py                 # serve http://127.0.0.1:8765
```

Open http://127.0.0.1:8765 in a browser. `Ctrl+C` stops the workbench.
With `--seed 42` you should see 12,000 ledger rows, 11,980 staged
settlements (12 corrupt rows rejected), 11,890 matches and 300 exceptions.
`run_all.py --background` detaches the chain (follow `logs/`);
`pipeline.py` and `matcher.py` also accept `--background` individually.

## Using the workbench

- **Dashboard**: matched / exception / resolved totals, a per-day activity
  curve, the largest breaks, and money-at-risk cards per currency.
- **Exceptions**: filter by type/status, search, click a row for both sides
  of the break, then *Mark resolved* with a reason (or *Reopen*). Every
  action is kept in a per-exception history.
- **Rejected rows**: rows ingestion could not read, with full raw data and
  the exact reason.
- **Daily report**: matched/unmatched totals and money at risk per currency.

Views deep-link via `#dash`, `#exc`, `#rej`, `#rep`. Resolutions are user
actions only — nothing resolves automatically — and are stored in
`output/workbench_state.json`, which survives reruns.

## What you get

`output/` after a run:

- `staging_*.jsonl` — normalized records; `rejected_rows.jsonl` / `.log` —
  quarantined rows with reasons
- `matches.jsonl`, `exceptions.jsonl` — matched pairs and classified breaks
- `daily_report.md` / `.json` — totals and money at risk per currency
- `grading_report.md` / `.json` — precision/recall per error type and
  false-match count (from `grade.py`, the only reader of the answer key)
- `status.json`, `matcher_status.json` — run state; `logs/` — run logs

## Reruns are safe

Result files are deterministic: running the chain twice on the same inputs
changes nothing and creates no duplicates. Check it yourself (from the
project root):

```bash
python3 run_all.py
sha256sum output/staging_*.jsonl output/matches.jsonl output/exceptions.jsonl \
  output/daily_report.* output/grading_report.* output/rejected_rows.* \
  output/notifications.jsonl output/matcher_notifications.jsonl > /tmp/run1.sha
python3 run_all.py
sha256sum -c /tmp/run1.sha        # every file: OK
```

(`status.json`, `matcher_status.json` and `workbench_state.json` are
excluded: they carry timestamps or your actions.)

## Project layout

| Path | Purpose |
|---|---|
| `generate_data.py` | Synthetic ledger + settlement file + answer key (deterministic per seed) |
| `pipeline.py` | Ingestion: per-row validation, quarantine, normalization |
| `matcher.py` | Exact + fuzzy matching, exception classification, daily report |
| `grade.py` | Precision/recall and false-match audit vs the answer key |
| `workbench.py` | Local web workbench (dashboard, exceptions, rejected rows, report) |
| `run_all.py` | Runs pipeline → matcher → grader in order |
| `data/` | Generated inputs and answer key (git-ignored) |
| `output/`, `logs/` | Results and run logs (git-ignored) |
| `WRITEUP.md` | Design notes: matching rules, known limits, rerun safety |
