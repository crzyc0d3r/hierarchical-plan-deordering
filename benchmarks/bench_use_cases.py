"""Offline benchmarks for hierarchical plan deordering practical use cases.

Measures real wall-clock latency (``time.perf_counter``) and peak Python memory
allocation (``tracemalloc`` measured outside timed loops) across all three
practical use cases, comparing ``deorder`` against fair baselines and scaling
workloads.
"""

from __future__ import annotations

import argparse
import gc
import json
import math
import random
import statistics
import time
import tracemalloc
from collections.abc import Callable, Sequence
from typing import Any

from deorder import Plan, solve
from deorder.order import Edge, closure
from use_cases.ci_release_pipeline import run_ci_release_pipeline
from use_cases.redundant_failover_orchestrator import (
    build_failover_plan_spec,
    run_failover_orchestration,
)
from use_cases.runbook_concurrency_auditor import (
    audit_and_repair_proposal,
    build_migration_playbook_spec,
    run_migration_audit_suite,
)


def _require_positive_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be a positive integer")
    return value


def _require_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    return value


def percentile(sorted_values: Sequence[float], pct: float) -> float:
    """Compute linear-interpolated percentile over a non-empty ascending list."""
    if not sorted_values:
        raise ValueError("sorted_values must be non-empty")
    if not (0.0 <= pct <= 100.0):
        raise ValueError("pct must be between 0 and 100")
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    rank = (pct / 100.0) * (len(sorted_values) - 1)
    lo = int(math.floor(rank))
    hi = int(math.ceil(rank))
    if lo == hi:
        return float(sorted_values[lo])
    weight = rank - lo
    return float(sorted_values[lo] * (1.0 - weight) + sorted_values[hi] * weight)


def _measure_callable(
    fn: Callable[[], Any],
    *,
    runs: int,
    warmup: int | None = None,
) -> tuple[dict[str, float | int], Any]:
    """Time ``fn`` over ``runs`` iterations and measure peak memory separately."""
    n_runs = _require_positive_int(runs, "runs")
    n_warmup = min(3, n_runs) if warmup is None else max(0, warmup)
    last_result: Any = None
    for _ in range(n_warmup):
        last_result = fn()

    samples_ms: list[float] = []
    for _ in range(n_runs):
        t0 = time.perf_counter()
        last_result = fn()
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        samples_ms.append(max(elapsed_ms, 1e-6))

    samples_ms.sort()
    mean_ms = statistics.fmean(samples_ms)
    p50_ms = percentile(samples_ms, 50.0)
    p95_ms = percentile(samples_ms, 95.0)
    ops_per_sec = 1000.0 / mean_ms

    gc.collect()
    was_tracing = tracemalloc.is_tracing()
    if was_tracing:
        tracemalloc.reset_peak()
    else:
        tracemalloc.start()
    try:
        last_result = fn()
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        if not was_tracing:
            tracemalloc.stop()

    stats: dict[str, float | int] = {
        "runs": n_runs,
        "mean_ms": round(mean_ms, 4),
        "p50_ms": round(p50_ms, 4),
        "p95_ms": round(p95_ms, 4),
        "ops_per_sec": round(ops_per_sec, 2),
        "peak_memory_kb": round(peak_bytes / 1024.0, 2),
    }
    return stats, last_result


def _static_supply_baseline(plan: Plan, edges: Sequence[Edge]) -> dict[str, Any]:
    """Fair static-supply baseline checker that ignores deletion/clobber threats.

    Verifies structural validity (acyclic forward order preserving ``plan.required``)
    and checks that every required precondition and goal fact has either an initial
    truth value or an earlier producer in ``closure(edges)`` — without universal
    interleaving simulation of delete effects.
    """
    known = set(plan.ids)
    if any(a not in known or b not in known for a, b in edges):
        return {"passed": False, "reason": "unknown_action"}
    try:
        closed = closure(edges)
    except ValueError:
        return {"passed": False, "reason": "cycle"}
    if closed - plan.serial:
        return {"passed": False, "reason": "reversed_edge"}
    if not plan.required <= closed:
        return {"passed": False, "reason": "hierarchy_violation"}

    adders: dict[str, set[str]] = {}
    for action in plan.actions:
        for fact in action.add:
            adders.setdefault(fact, set()).add(action.id)

    for action in plan.actions:
        for fact in action.pre:
            if fact in plan.initial:
                continue
            if not any((src, action.id) in closed for src in adders.get(fact, ())):
                return {"passed": False, "reason": f"missing_supply:{action.id}:{fact}"}

    for fact in plan.goal:
        if fact not in plan.initial and not adders.get(fact):
            return {"passed": False, "reason": f"missing_goal:{fact}"}

    return {"passed": True, "reason": "static_supply_ok"}


def _benchmark_ci_release_pipeline(runs: int) -> dict[str, Any]:
    stats, canonical = _measure_callable(
        lambda: run_ci_release_pipeline(num_services=2),
        runs=runs,
    )
    scale_runs = min(runs, 10)
    scaling_profile: list[dict[str, Any]] = []
    scaling_timings_ms: list[dict[str, Any]] = []
    for k in (1, 2, 5, 10, 20):
        s_stats, s_out = _measure_callable(
            lambda svc=k: run_ci_release_pipeline(num_services=svc),
            runs=scale_runs,
            warmup=1,
        )
        m = s_out["metrics"]
        scaling_profile.append(
            {
                "num_services": k,
                "action_count": m["action_count"],
                "serial_pairs": m["serial_pairs"],
                "deordered_pairs": m["deordered_pairs"],
                "optional_reduction_pct": m["optional_reduction_pct"],
                "serial_critical_path": m["serial_critical_path"],
                "deordered_critical_path": m["deordered_critical_path"],
                "depth_compression_ratio": m["depth_compression_ratio"],
                "audit_status": m["audit_status"],
                "verified_schedules": m["verified_schedules"],
            }
        )
        scaling_timings_ms.append(
            {
                "num_services": k,
                "action_count": m["action_count"],
                "mean_ms": s_stats["mean_ms"],
                "p95_ms": s_stats["p95_ms"],
            }
        )

    cm = canonical["metrics"]
    return {
        "slug": "ci_release_pipeline",
        **stats,
        "timing_breakdown": {
            "scaling_mean_ms": scaling_timings_ms,
        },
        "quality_metrics": {
            "baseline_serial_pairs": cm["serial_pairs"],
            "deordered_pairs": cm["deordered_pairs"],
            "optional_reduction_pct": cm["optional_reduction_pct"],
            "baseline_serial_critical_path": cm["serial_critical_path"],
            "deordered_critical_path": cm["deordered_critical_path"],
            "depth_compression_ratio": cm["depth_compression_ratio"],
            "verified_schedules": cm["verified_schedules"],
            "security_gate_preserved": cm["security_gate_preserved"],
            "cache_hazard_caught_when_relaxed": cm["cache_hazard_caught_when_relaxed"],
            "scaling_profile": scaling_profile,
        },
    }


def _benchmark_redundant_failover(runs: int) -> dict[str, Any]:
    stats, gated = _measure_callable(
        lambda: run_failover_orchestration(enforce_audit_gate=True),
        runs=runs,
    )
    plan = Plan.parse(build_failover_plan_spec(enforce_audit_gate=True))
    sub_runs = min(runs, 15)
    fast_stats, _ = _measure_callable(lambda: solve(plan, "fast"), runs=sub_runs, warmup=1)
    exact_stats, _ = _measure_callable(lambda: solve(plan, "exact"), runs=sub_runs, warmup=1)
    ungated = run_failover_orchestration(enforce_audit_gate=False)

    gm = gated["metrics"]
    um = ungated["metrics"]
    return {
        "slug": "redundant_failover_orchestrator",
        **stats,
        "timing_breakdown": {
            "fast_solver_mean_ms": fast_stats["mean_ms"],
            "exact_solver_mean_ms": exact_stats["mean_ms"],
        },
        "quality_metrics": {
            "serial_pairs": gm["serial_pairs"],
            "fast_pairs_gated": gm["fast_pairs"],
            "exact_pairs_gated": gm["exact_pairs"],
            "pair_savings_vs_fast_gated": gm["pair_savings_vs_fast"],
            "fast_schedules_gated": gm["fast_schedules"],
            "exact_schedules_gated": gm["exact_schedules"],
            "schedule_gain_pct_vs_fast_gated": gm["schedule_gain_pct_vs_fast"],
            "exact_pairs_ungated": um["exact_pairs"],
            "exact_schedules_ungated": um["exact_schedules"],
            "schedule_gain_pct_vs_fast_ungated": um["schedule_gain_pct_vs_fast"],
            "exact_certificate_valid": gm["exact_certificate_valid"],
        },
    }


def _benchmark_runbook_auditor(runs: int, seed: int) -> dict[str, Any]:
    stats, suite = _measure_callable(
        lambda: run_migration_audit_suite(),
        runs=runs,
    )
    spec = build_migration_playbook_spec()
    plan = Plan.parse(spec)
    required = sorted(plan.required)

    hazard_proposals: list[tuple[str, list[Edge]]] = [
        (
            "unsafe_lease_race",
            required
            + [
                ("run_ddl", "reacquire_lease"),
                ("reacquire_lease", "cutover_and_verify"),
                ("run_ddl", "purge_stale_cache"),
                ("purge_stale_cache", "cutover_and_verify"),
            ],
        ),
        (
            "unsafe_goal_clobber",
            required
            + [
                ("drain_writers", "reacquire_lease"),
                ("run_ddl", "reacquire_lease"),
                ("reacquire_lease", "cutover_and_verify"),
                ("run_ddl", "purge_stale_cache"),
            ],
        ),
    ]

    baseline_stats, _ = _measure_callable(
        lambda: [_static_supply_baseline(plan, edges) for _, edges in hazard_proposals],
        runs=min(runs, 15),
        warmup=1,
    )
    baseline_caught = sum(
        1 for _, edges in hazard_proposals if not _static_supply_baseline(plan, edges)["passed"]
    )

    # Seeded cohort of deterministic candidate partial-order proposals
    rng = random.Random(seed)
    optional_pool = sorted(plan.serial - plan.required)
    seeded_verdicts: dict[str, int] = {}
    seeded_static_false_passes = 0
    cohort_size = 8
    for idx in range(cohort_size):
        k = rng.randint(0, len(optional_pool))
        chosen = sorted(rng.sample(optional_pool, k))
        candidate = required + chosen
        report = audit_and_repair_proposal(
            spec,
            candidate,
            proposal_name=f"seeded_{idx}",
            repair_method="fast",
        )
        verdict = report["verdict"]
        seeded_verdicts[verdict] = seeded_verdicts.get(verdict, 0) + 1
        static_res = _static_supply_baseline(plan, candidate)
        if static_res["passed"] and not report["verified"]:
            seeded_static_false_passes += 1

    sm = suite["metrics"]
    return {
        "slug": "runbook_concurrency_auditor",
        **stats,
        "timing_breakdown": {
            "static_baseline_mean_ms": baseline_stats["mean_ms"],
        },
        "quality_metrics": {
            "proposals_audited": sm["proposals_audited"],
            "unsafe_hazards_caught": sm["unsafe_hazards_caught"],
            "static_baseline_hazards_caught": baseline_caught,
            "precondition_hazards_caught": sm["precondition_hazards_caught"],
            "goal_clobber_hazards_caught": sm["goal_clobber_hazards_caught"],
            "hierarchy_violations_caught": sm["hierarchy_violations_caught"],
            "structural_errors_caught": sm["structural_errors_caught"],
            "verified_repairs_synthesized": sm["verified_repairs_synthesized"],
            "seeded_cohort_size": cohort_size,
            "seeded_cohort_verdicts": dict(sorted(seeded_verdicts.items())),
            "seeded_static_baseline_false_passes": seeded_static_false_passes,
        },
    }


def run_benchmarks(*, runs: int = 20, seed: int = 42) -> dict[str, Any]:
    """Execute all practical use-case benchmarks and return structured metrics."""
    n_runs = _require_positive_int(runs, "runs")
    n_seed = _require_int(seed, "seed")
    return {
        "runs": n_runs,
        "seed": n_seed,
        "benchmarks": [
            _benchmark_ci_release_pipeline(n_runs),
            _benchmark_redundant_failover(n_runs),
            _benchmark_runbook_auditor(n_runs, n_seed),
        ],
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--runs",
        type=int,
        default=20,
        help="number of timed iterations per use-case benchmark (default: 20)",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=42,
        help="deterministic RNG seed for seeded proposal cohort (default: 42)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="emit machine-readable JSON benchmark report",
    )
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs must be >= 1")

    report = run_benchmarks(runs=args.runs, seed=args.seed)
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(f"Benchmarks (runs={report['runs']}, seed={report['seed']}):")
        for entry in report["benchmarks"]:
            print(
                f"  {entry['slug']}: mean={entry['mean_ms']:.3f}ms "
                f"p50={entry['p50_ms']:.3f}ms p95={entry['p95_ms']:.3f}ms "
                f"ops/s={entry['ops_per_sec']:.2f} peak_mem={entry['peak_memory_kb']:.2f}KB"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
