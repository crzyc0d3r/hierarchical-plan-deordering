"""CLI entrypoint to run all practical use cases offline."""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence

from . import (
    run_all_use_cases,
    run_ci_release_pipeline,
    run_failover_orchestration,
    run_migration_audit_suite,
)

USE_CASE_RUNNERS = {
    "ci_release_pipeline": run_ci_release_pipeline,
    "redundant_failover_orchestrator": run_failover_orchestration,
    "runbook_concurrency_auditor": run_migration_audit_suite,
}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--case",
        choices=("all", *USE_CASE_RUNNERS.keys()),
        default="all",
        help="run all use cases or a single named use case",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="emit machine-readable JSON output",
    )
    args = parser.parse_args(argv)

    if args.case == "all":
        payload = run_all_use_cases()
    else:
        payload = {"use_cases": [USE_CASE_RUNNERS[args.case]()]}

    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        for entry in payload["use_cases"]:
            print(f"[{entry['slug']}] {entry['title']}")
            print(f"  {entry['summary']}")
            for key, value in sorted(entry["metrics"].items()):
                print(f"  {key}: {value}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
