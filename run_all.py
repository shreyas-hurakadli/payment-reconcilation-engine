#!/usr/bin/env python3
"""Run the whole reconciliation chain (Task 9).

  1. pipeline.py  - ingest raw CSVs into staging (bad rows quarantined)
  2. matcher.py   - two-pass matching, exceptions, daily report
  3. grade.py     - precision/recall vs the answer key (grading only)

The generator is NOT run here: data/ is an input. To regenerate it:
  python3 generate_data.py --seed 42

Rerun-safe: every result file is deterministic, so running this twice on
the same inputs changes nothing (see README.md for the SHA-256 proof).

Usage:
  python3 run_all.py            # foreground
  python3 run_all.py --background
"""

import argparse
import subprocess
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parent


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--background", action="store_true",
                        help="run the pipeline and matcher detached")
    args = parser.parse_args()

    if args.background:
        # Each stage detaches itself; chain them via a small shell sequence
        # so the matcher waits for ingestion to finish.
        cmd = (f"{sys.executable} {PROJECT / 'pipeline.py'} --quiet && "
               f"{sys.executable} {PROJECT / 'matcher.py'} --quiet && "
               f"{sys.executable} {PROJECT / 'grade.py'}")
        logdir = PROJECT / "logs"
        logdir.mkdir(parents=True, exist_ok=True)
        with (logdir / "run_all.log").open("a", encoding="utf-8") as log:
            proc = subprocess.Popen(["bash", "-c", cmd], stdout=log,
                                    stderr=subprocess.STDOUT,
                                    start_new_session=True)
        print(f"full chain running in background (pid {proc.pid})")
        print(f"follow: {logdir / 'pipeline.log'} and {logdir / 'matcher.log'}")
        return

    for script in ("pipeline.py", "matcher.py", "grade.py"):
        print(f"\n=== {script} ===", flush=True)
        rc = subprocess.call([sys.executable, str(PROJECT / script)])
        if rc != 0:
            print(f"{script} failed (exit {rc}); stopping.", file=sys.stderr)
            sys.exit(rc)
    print("\nDone. Open the workbench with: python3 workbench.py")


if __name__ == "__main__":
    main()