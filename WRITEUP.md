# Task 9 — Write-up

## How the matching rules were chosen

Money is stored as integer minor units (paise, yen, fils) from ingestion
onward, so amount comparisons are exact integer equality — fees never cause
false breaks because the bank's gross, fee and net are validated
(`net = gross − fee`) and matching uses gross.

**Pass 1 (exact)** groups settlements by `(currency, bank_reference)`.
Reference is the payment's identity, so an exact reference plus exact
amount is a match. Within a group: one row with a different amount is an
`amount_mismatch` (the reference proves identity, the amount proves the
break); several rows are a `duplicate` (first matches, extras are flagged);
a matching row settled after the expected date is flagged `late`. Dates are
*not* part of exact identity — a late payment is still the same payment.

**Pass 2 (fuzzy)** runs only on leftovers and requires same currency,
**exact** amount, settlement date within ±1 day, and reference similarity
≥ 0.70 (1 − Levenshtein distance / longer length). The thresholds were
picked from the break shapes, before looking at any grading result: a
one-character typo scores ≥ 0.92, an adjacent swap ≥ 0.83, and a 2–3 char
truncation ≥ 0.75 on the shortest (12-char) references — while unrelated
references of the same channel stay far below 0.70. Amount stays exact in
the fuzzy pass because a real amount difference is a break, not noise;
loosening it would let the fuzzy pass "repair" amount mismatches into false
matches. Candidates are chosen deterministically (best similarity, then
closest date, then settlement id) and consumed once, so matching is 1-to-1.

## The errors the matcher got wrong, and why

On the shipped dataset (seed 42, 12,000 transactions, 300 seeded breaks)
the grader reports **precision = recall = 1.000 for all five types and zero
false matches**: all 70 reference breaks were recovered by the fuzzy pass,
no missing payment was falsely "found", and no settlement was paired with
the wrong ledger row.

The design's known weak spot is worth stating: two *different* SWIFT
references on the same date share the `E2E-YYYYMMDD-` prefix and can score
as high as ~0.95 — well above the threshold, so similarity alone does not
prevent cross-pairing. What actually protects this dataset is the
**exact-amount gate**: of the 60 missing payments, none has even one
leftover settlement with the same currency and amount (amounts are
log-uniform over a ~2,000× range), and dates must also fall within a day.
A counterfactual test confirmed that forcing an amount collision does
produce a false fuzzy match while the headline totals stay unchanged —
so counts alone can mask such swaps. That is why the grader audits every
pairing against the key's ground truth rather than trusting totals, and
reports false pairings and missed breaks with explanations
(`grading_report.json` carries the full audit trail).

## How reruns are made safe

Every result file is a pure function of the inputs: no timestamps, pids or
run counters inside them (those live only in `status.json` files and the
append-only logs). Files are rewritten wholesale, never appended, so a
second run cannot create duplicate records — verified by SHA-256: all 12
deterministic result files are byte-identical across runs, match and
exception ids are unique, and no settlement or ledger row is matched twice.
Exception ids are derived from the data (`type:txn_id`), and workbench
resolutions are append-only events keyed by those ids in a file the matcher
never touches — so human decisions survive reruns. On a fatal failure the
result files are deleted and status says `failed`, so nothing can consume
stale data as current.

## One thing I would do differently with more time

Blocking/pairing review for the fuzzy pass: instead of a single global
similarity threshold, cluster candidate pairs by amount+date and require a
margin between the best and second-best candidate (or human confirmation
when the margin is small). That turns the rare SWIFT-prefix coincidence
from a silent false match into an explicit review item — the same
"don't guess, surface it" philosophy the exception workbench already uses.