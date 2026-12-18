# Hierarchical plan deordering

A document must pass review and formatting before binding. Either preparation step can come first. A serial trace hides that flexibility. This Python tool turns the trace and its fixed hierarchical task network (HTN) into a smaller set of ordering constraints and checks whether every permitted sequence still works.

## Quickstart

Run from the project root with Python 3.12 or later. The demo, optimizer and tests use only the standard library and work offline without API keys.

```sh
python -m deorder
python -m deorder --input fixtures/redundant.json --method exact --json
python -m unittest discover -s tests -v
```

The first command runs both solvers. The second showcases a case in which either of two actions can supply the same fact.

| Example | Method | Comparable pairs | Critical path | Valid schedules |
| --- | --- | ---: | ---: | ---: |
| Document | Original trace | 6 | 4 | 1 |
| Document | Fast and exact | 5 | 3 | 2 |
| Redundant producers | Original trace | 3 | 3 | 1 |
| Redundant producers | Fast | 2 | 2 | 2 |
| Redundant producers | Exact | 1 | 2 | 3 |

For the second example the exact result keeps only `A → C`. The allowed orders are `ABC`, `ACB` and `BAC`. All three produce the required fact before C reads it. The critical path counts actions of unit length. Actual elapsed time depends on resources and operation durations. The model analyzes sequential interleavings and makes no claim about simultaneous writes.

## Input contract

Pass a UTF-8 JSON file with `--input`. The following plan deliberately requires one action before another even though their facts are independent.

```json
{
  "initial": ["draft"],
  "goal": ["tagged", "indexed"],
  "actions": [
    {"id": "tag", "name": "annotate", "pre": ["draft"], "add": ["tagged"]},
    {"id": "index", "name": "annotate", "pre": ["draft"], "add": ["indexed"]}
  ],
  "root": "prepare",
  "methods": [
    {"id": "prepare", "children": ["tag", "index"], "before": [["tag", "index"]]}
  ]
}
```

- The order of `actions` gives the input trace. Every occurrence and method needs a unique nonempty string ID. Action names may repeat. Omitted names default to IDs.
- Facts are positive strings. Unlisted facts start false. Each action has optional arrays `pre`, `add` and `delete`, defaulting to empty. Every prerequisite must hold before execution. Delete effects are applied before additions, and overlapping add and delete lists are rejected.
- `root` names a method. Every other node must have one parent in the tree. The order of `children` carries no implicit constraint. Each `before` pair orders two direct children, including all descendant actions of either group. The parser rejects cycles, missing or repeated leaves, an inconsistent trace and unsatisfied final goals.
- Empty plans are supported with an empty root method when the initial state satisfies the goal. Parsing accepts up to 128 methods and 128 actions.

## How it works

![A fast conflict filter and an exact search both feed a full audit of the enabled next steps.](docs/architecture.svg)

**Fast mode** preserves method constraints and orders pairs that interact through supply, removal or competing effects. It extends HTN-PRF with symmetric interference checks. For example, a deletion followed by restoration must remain ordered when reversing them would destroy the goal. This conservative rule may keep redundant suppliers.

**Exact mode** minimizes the number of comparable pairs outside the mandatory hierarchy under the paper's protected-support criterion. It enumerates forward relations for at most six actions, closes them transitively, memoizes identical closures and prunes extensions that cannot improve the best score. Ties use lexicographic order of sorted ID pairs. This implements the ordering objective by bounded search, without a MaxSAT dependency.

A synthetic start supplies initial facts and a synthetic finish consumes the goals. Each required fact must have a preceding producer. Every distinct action that deletes the fact must precede that producer or follow the consumer. A consumer may delete its own input. Neither synthetic endpoint contributes to the score. The search never reverses an input pair.

**Audit** considers each next action whose predecessors are complete, including actions whose factual prerequisites are missing. It caches outcomes by completed IDs and current facts. A failure returns a complete witness order, the missing facts and the failing step. A missing final goal has a null failing step. Successful checks count every valid schedule. An audit stops above 12 actions or 50,000 explored states and reports `action_limit` or `state_limit` with no schedule count. Only `verified` certifies all interleavings. Exact mode returns `skipped` above six actions.

Use `--method fast`, `--method exact` or the default `--method both`. In JSON, `closure` contains every comparable pair, while `edges` lists only the transitive reduction with reasons. The CLI returns 2 for invalid input and 1 for a counterexample. Check the per-method status for skipped or bounded analyses.

## Practical Use Cases

Three standalone offline workflows under `use_cases/` demonstrate how `deorder` deorders, optimizes, and audits operational HTN runbooks using the Python standard library only.

```sh
python -m use_cases
python -m use_cases --json
python -m use_cases --case redundant_failover_orchestrator --json
```

1. **Multi-Stage CI/CD Release Parallelizer (`use_cases/ci_release_pipeline.py`)**
   - Models a nested 11-action multi-service release runbook (`checkout_repo -> engineering_phase -> rollout_stage`) with per-service build/test branches, a fact-independent compliance method gate (`security_scan -> sign_bundle`), and a destructive edge-cache flush/warm hazard.
   - Uses `Plan.parse`, `solve(..., "fast")`, `critical_path`, `closure`, and `audit` to derive earliest-start parallel execution waves matching `critical_path`, reducing 55 serial pairs to 40 (removing 65.22% of optional constraints), compressing unit-action critical path from 11 to 6 across 348 verified interleavings, and proving via `audit` that dropping cache-flush ordering exposes a `deploy_prod` race missing `edge_cache_warm`.
   - Scales across 1–20 services (9–47 actions), transitioning cleanly to `action_limit` above 12 actions while maintaining critical path depth 6.

2. **Redundant DR Failover Exact Deorderer (`use_cases/redundant_failover_orchestrator.py`)**
   - Models a 6-action multi-region disaster recovery runbook with two redundant replica restoration actions (`sync_primary_wal` and `sync_standby_snap`, sharing action name `restore_replica`), a session-token revoke/reissue deletion threat, and an optional compliance cutover gate.
   - Compares `solve(..., "fast")` against `solve(..., "exact")` and verifies `certificate`: exact protected-support optimization drops redundant synchronization edges retained by conservative conflict filtering, reducing constraints from 10 to 9 pairs (expanding verified schedules from 12 to 15, +25.0%) with the audit gate enabled and from 10 to 8 pairs (12 to 18 schedules, +50.0%) without it.

3. **Playbook Concurrency-Hazard Auditor & Auto-Repair (`use_cases/runbook_concurrency_auditor.py`)**
   - Audits engineer-proposed partial-order DAGs against a 6-action hierarchical database migration playbook (`backup_db -> migration_steps`) with both a write-lease deletion hazard and a final-goal metrics clobber hazard.
   - Uses `closure`, `audit`, `reduction`, `critical_path`, and `solve` to classify proposals across structural errors (cycles, reversed edges, unknown actions), hierarchy violations, mid-execution precondition failures, post-execution goal clobbers, and over-constrained safe schedules—returning concrete failing witnesses and synthesizing re-verified repairs.

## Benchmarks

Run the deterministic offline benchmark suite (real `time.perf_counter()` latency and separate `tracemalloc` peak memory measurements, no API keys):

```sh
python -m benchmarks.bench_use_cases --runs 20 --seed 42
python -m benchmarks.bench_use_cases --runs 20 --seed 42 --json
```

Representative local measurements on Python 3.12 (`--runs 20 --seed 42`; timings vary by hardware while `quality_metrics` are deterministic):

| Use case | Mean (ms) | P50 (ms) | P95 (ms) | Ops/sec | Peak memory (KB) | Key deterministic quality outcome |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `ci_release_pipeline` | 0.61 | 0.49 | 0.78 | 1,629.85 | 134.49 | 55 → 40 pairs (65.22% optional cut), CP 11 → 6, 348 verified schedules; scales to 47 actions (CP 6, ~3.2 ms) |
| `redundant_failover_orchestrator` | 8.15 | 7.97 | 8.72 | 122.76 | 411.64 | Exact vs. fast: 9 vs. 10 pairs, 15 vs. 12 schedules (+25% gated; +50% ungated); fast ~0.08 ms vs. exact ~8.29 ms |
| `runbook_concurrency_auditor` | 78.01 | 77.97 | 88.48 | 12.82 | 2,399.60 | Catches 2/2 deletion hazards (vs. 0/2 for static supply baseline at ~0.03 ms), 1/1 hierarchy violation, 1/1 reversal; 3/3 verified repairs |

## Code map

| File | Responsibility |
| --- | --- |
| `deorder/__init__.py` | Exposes the public `Plan`, `solve` and `audit` interface. |
| `deorder/__main__.py` | Loads a plan and formats human-readable or JSON results. |
| `deorder/model.py` | Parses actions and methods and verifies serial execution. |
| `deorder/order.py` | Expands the hierarchy and computes conflicts, closure, reduction and critical path. |
| `deorder/optimize.py` | Selects a relation using the fast filter or bounded optimizer, then requests an audit. |
| `deorder/audit.py` | Counts valid interleavings or returns the first failing order. |
| `fixtures/document.json` | Nested document preparation and delivery example. |
| `fixtures/redundant.json` | Alternative producers with repeated action labels. |
| `use_cases/__init__.py` | Exports practical use-case builders, runners, and `run_all_use_cases`. |
| `use_cases/__main__.py` | CLI runner for all practical use cases (`--case`, `--json`). |
| `use_cases/ci_release_pipeline.py` | Multi-stage CI/CD release parallelizer, wave scheduler, and cache-hazard check. |
| `use_cases/redundant_failover_orchestrator.py` | Multi-region DR failover fast-vs-exact optimizer comparison. |
| `use_cases/runbook_concurrency_auditor.py` | Proposal concurrency-hazard auditor and verified repair synthesizer. |
| `benchmarks/__init__.py` | Exposes the offline benchmark suite runner. |
| `benchmarks/bench_use_cases.py` | Measures latency, peak memory, scaling curves, and baseline comparisons. |
| `tests/__init__.py` | Builds small plans shared by the tests. |
| `tests/test_order.py` | Checks hierarchy semantics, validation and graph metrics. |
| `tests/test_audit.py` | Exercises deletion hazards, missing goals, empty plans and search limits. |
| `tests/test_optimize.py` | Compares the optimizer with an independent exhaustive oracle that intersects surviving producers across permutations. Covers tie-breaking and JSON output. |
| `tests/test_use_cases.py` | Unit, invariant, edge-case, determinism, CLI, and benchmark tests for all use cases. |

## Sources

- [Lose the Order, Keep the Hierarchy: Deordering HTN Plans](https://arxiv.org/abs/2609.03912), HPlan 2026. The [full workshop paper, pp. 46–50](https://hierarchical-task.net/publications/hplan/HPlanProceedings-2026.pdf#page=55) gives the conflict filter in Algorithm 1 and the optimization constraints in equations 1–8.
- [SibylSat](https://github.com/gaspard-quenard/sibylsat), the related implementation linked by the paper. This project is an independent, small-instance Python implementation.
