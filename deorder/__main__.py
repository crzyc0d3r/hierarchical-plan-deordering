"""Command-line interface for offline hierarchical plan analysis."""

import argparse
import json
from pathlib import Path

from .model import Plan
from .optimize import solve

DEMO = Path(__file__).resolve().parents[1] / "fixtures" / "document.json"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=DEMO, help="UTF-8 plan file")
    parser.add_argument("--method", choices=("fast", "exact", "both"), default="both")
    parser.add_argument("--json", action="store_true", help="emit a machine-readable report")
    args = parser.parse_args(argv)
    try:
        plan = Plan.parse(json.loads(args.input.read_text(encoding="utf-8")))
    except (OSError, ValueError, RecursionError) as error:
        parser.error(str(error))

    methods = ["fast", "exact"] if args.method == "both" else [args.method]
    results = [solve(plan, m) for m in methods]
    if args.json:
        print(json.dumps({"actions": plan.ids, "serial_pairs": len(plan.serial),
                          "required": sorted(plan.required), "results": results},
                         indent=2, sort_keys=True))
    else:
        print(f"Input: {len(plan.actions)} actions, {len(plan.serial)} ordered pairs")
        for item in results:
            if item["status"] == "skipped":
                print(f"exact: skipped above {item['action_limit']} actions")
                continue
            check = item["audit"]
            print(f"{item['method']}: {item['pairs']} ordered pairs, "
                  f"critical path {item['critical_path']}, audit {check['status']}")
            if check["schedules"] is not None:
                print(f"  Valid schedules: {check['schedules']}")
            if check["witness"]:
                print(f"  Counterexample: {check['witness']}, missing {check['missing']}")
            for edge in item["edges"]:
                print(f"  {edge['before']} -> {edge['after']}  "
                      f"({', '.join(edge['reasons'])})")
    return int(any(result["status"] == "invalid" for result in results))


if __name__ == "__main__":
    raise SystemExit(main())
