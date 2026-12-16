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

```mermaid
flowchart TD
    A["Trace and decomposition"] --> B["Validate and expand method constraints"]
    B --> C["Fast conflict filter"]
    B --> D["Exact search over forward pairs"]
    C --> E["Audit every enabled next step"]
    D --> E
    E --> F["Explain retained edges or show a counterexample"]
```

**Fast mode** preserves method constraints and orders pairs that interact through supply, removal or competing effects. It extends HTN-PRF with symmetric interference checks. For example, a deletion followed by restoration must remain ordered when reversing them would destroy the goal. This conservative rule may keep redundant suppliers.

**Exact mode** minimizes the number of comparable pairs outside the mandatory hierarchy under the paper's protected-support criterion. It enumerates forward relations for at most six actions, closes them transitively, memoizes identical closures and prunes extensions that cannot improve the best score. Ties use lexicographic order of sorted ID pairs. This implements the ordering objective by bounded search, without a MaxSAT dependency.

A synthetic start supplies initial facts and a synthetic finish consumes the goals. Each required fact must have a preceding producer. Every distinct action that deletes the fact must precede that producer or follow the consumer. A consumer may delete its own input. Neither synthetic endpoint contributes to the score. The search never reverses an input pair.

**Audit** considers each next action whose predecessors are complete, including actions whose factual prerequisites are missing. It caches outcomes by completed IDs and current facts. A failure returns a complete witness order, the missing facts and the failing step. A missing final goal has a null failing step. Successful checks count every valid schedule. An audit stops above 12 actions or 50,000 explored states and reports `action_limit` or `state_limit` with no schedule count. Only `verified` certifies all interleavings. Exact mode returns `skipped` above six actions.

Use `--method fast`, `--method exact` or the default `--method both`. In JSON, `closure` contains every comparable pair, while `edges` lists only the transitive reduction with reasons. The CLI returns 2 for invalid input and 1 for a counterexample. Check the per-method status for skipped or bounded analyses.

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
| `tests/__init__.py` | Builds small plans shared by the tests. |
| `tests/test_order.py` | Checks hierarchy semantics, validation and graph metrics. |
| `tests/test_audit.py` | Exercises deletion hazards, missing goals, empty plans and search limits. |
| `tests/test_optimize.py` | Compares the optimizer with an independent exhaustive oracle that intersects surviving producers across permutations. Covers tie-breaking and JSON output. |

## Sources

- [Lose the Order, Keep the Hierarchy: Deordering HTN Plans](https://arxiv.org/abs/2609.03912), HPlan 2026. The [full workshop paper, pp. 46–50](https://hierarchical-task.net/publications/hplan/HPlanProceedings-2026.pdf#page=55) gives the conflict filter in Algorithm 1 and the optimization constraints in equations 1–8.
- [SibylSat](https://github.com/gaspard-quenard/sibylsat), the related implementation linked by the paper. This project is an independent, small-instance Python implementation.
