"""Concurrency-hazard auditor and auto-repair engine for operational playbooks.

Validates engineer-proposed partial-order DAGs against a hierarchical database
migration playbook using ``deorder.order.closure`` and ``deorder.audit``.
Detects structural errors (cycles, reversed edges, unknown actions), dropped
mandatory hierarchy gates, read-after-delete races, and goal-clobbering races
with concrete counterexample witnesses, then synthesizes and re-audits repaired
orderings via ``deorder.solve``.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from deorder import Plan, audit, solve
from deorder.optimize import MAX_EXACT_ACTIONS
from deorder.order import Edge, closure, critical_path, reduction

VALID_REPAIR_METHODS = frozenset({"auto", "fast", "exact"})


def _require_positive_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be a positive integer")
    return value


def _parse_proposed_edges(proposed_edges: Iterable[Sequence[str]]) -> list[Edge]:
    if isinstance(proposed_edges, (str, bytes)) or not isinstance(proposed_edges, Iterable):
        raise ValueError("proposed_edges must be an iterable of (before, after) pairs")
    parsed: list[Edge] = []
    for item in proposed_edges:
        if isinstance(item, (str, bytes)) or not isinstance(item, Sequence) or len(item) != 2:
            raise ValueError("each proposed edge must be a 2-element sequence of action IDs")
        before, after = item[0], item[1]
        if not isinstance(before, str) or not before.strip():
            raise ValueError("edge source ID must be a non-empty string")
        if not isinstance(after, str) or not after.strip():
            raise ValueError("edge target ID must be a non-empty string")
        parsed.append((before, after))
    return parsed


def build_migration_playbook_spec() -> dict[str, Any]:
    """Build a 6-action hierarchical database migration and cutover playbook.

    - ``db_migration`` enforces ``backup_db -> migration_steps``.
    - Inside ``migration_steps``, ``drain_writers`` deletes ``write_lease`` (restored
      by ``reacquire_lease`` before ``cutover_and_verify``), while ``purge_stale_cache``
      deletes ``metrics_healthy`` (restored by ``cutover_and_verify`` for the final goal).
    - Leaving either deleter unconstrained allows either a mid-execution precondition
      failure (``write_lease``) or a post-execution goal clobber (``metrics_healthy``).
    """
    return {
        "initial": ["db_online", "write_lease", "metrics_healthy"],
        "goal": ["v2_live", "write_lease", "metrics_healthy"],
        "actions": [
            {
                "id": "backup_db",
                "name": "snapshot_db",
                "pre": ["db_online"],
                "add": ["backup_ready"],
            },
            {
                "id": "drain_writers",
                "name": "drain_lease",
                "pre": ["db_online"],
                "delete": ["write_lease"],
            },
            {
                "id": "run_ddl",
                "name": "apply_schema_ddl",
                "pre": ["backup_ready"],
                "add": ["schema_v2"],
            },
            {
                "id": "reacquire_lease",
                "name": "grant_lease",
                "pre": ["schema_v2"],
                "add": ["write_lease"],
            },
            {
                "id": "purge_stale_cache",
                "name": "purge_cache",
                "pre": ["schema_v2"],
                "delete": ["metrics_healthy"],
            },
            {
                "id": "cutover_and_verify",
                "name": "cutover_v2",
                "pre": ["schema_v2", "write_lease"],
                "add": ["v2_live", "metrics_healthy"],
            },
        ],
        "root": "db_migration",
        "methods": [
            {
                "id": "db_migration",
                "children": ["backup_db", "migration_steps"],
                "before": [["backup_db", "migration_steps"]],
            },
            {
                "id": "migration_steps",
                "children": [
                    "drain_writers",
                    "run_ddl",
                    "reacquire_lease",
                    "purge_stale_cache",
                    "cutover_and_verify",
                ],
            },
        ],
    }


def _select_repair_method(plan: Plan, repair_method: str) -> str:
    if repair_method not in VALID_REPAIR_METHODS:
        raise ValueError(f"repair_method must be one of {sorted(VALID_REPAIR_METHODS)}")
    if repair_method == "auto":
        return "exact" if len(plan.actions) <= MAX_EXACT_ACTIONS else "fast"
    return repair_method


def _synthesize_repair(
    plan: Plan,
    candidate_closure: frozenset[Edge],
    method: str,
    state_limit: int,
) -> dict[str, Any]:
    solved = solve(plan, method)
    if solved["status"] == "skipped":
        return {
            "method": method,
            "status": "skipped",
            "action_limit": solved.get("action_limit"),
            "pairs": None,
            "critical_path": None,
            "verified_schedules": None,
            "added_closure_pairs": [],
            "added_cover_edges": [],
        }
    repaired_closure = frozenset((a, b) for a, b in solved["closure"])
    if state_limit != 50000:
        repaired_audit = audit(plan, repaired_closure, state_limit=state_limit)
        repaired_status = repaired_audit.status
        repaired_schedules = repaired_audit.schedules
    else:
        repaired_status = solved["status"]
        repaired_schedules = solved["audit"]["schedules"]

    added_pairs = sorted(repaired_closure - candidate_closure)
    added_covers = [
        edge
        for edge in solved["edges"]
        if (edge["before"], edge["after"]) not in candidate_closure
    ]
    return {
        "method": method,
        "status": repaired_status,
        "pairs": solved["pairs"],
        "critical_path": solved["critical_path"],
        "verified_schedules": repaired_schedules,
        "added_closure_pairs": [[a, b] for a, b in added_pairs],
        "added_cover_edges": added_covers,
    }


def audit_and_repair_proposal(
    plan_spec: dict[str, Any],
    proposed_edges: Iterable[Sequence[str]],
    *,
    proposal_name: str = "custom_proposal",
    repair_method: str = "auto",
    state_limit: int = 50000,
) -> dict[str, Any]:
    """Audit a candidate partial-order DAG against a hierarchical plan and repair if needed."""
    if not isinstance(proposal_name, str) or not proposal_name.strip():
        raise ValueError("proposal_name must be a non-empty string")
    limit = _require_positive_int(state_limit, "state_limit")
    plan = Plan.parse(plan_spec)
    chosen_method = _select_repair_method(plan, repair_method)
    edges = _parse_proposed_edges(proposed_edges)

    known_ids = set(plan.ids)
    unknown = sorted(
        {node for before, after in edges for node in (before, after) if node not in known_ids}
    )
    if unknown:
        return {
            "proposal": proposal_name,
            "verdict": "structural_error",
            "error_kind": "unknown_action",
            "verified": False,
            "unknown_actions": unknown,
            "proposed_edge_count": len(edges),
            "repair": None,
        }

    try:
        candidate_closure = closure(edges)
    except ValueError as exc:
        return {
            "proposal": proposal_name,
            "verdict": "structural_error",
            "error_kind": "cycle",
            "error_detail": str(exc),
            "verified": False,
            "proposed_edge_count": len(edges),
            "repair": None,
        }

    reversed_edges = sorted(candidate_closure - plan.serial)
    if reversed_edges:
        return {
            "proposal": proposal_name,
            "verdict": "structural_error",
            "error_kind": "reversed_edge",
            "verified": False,
            "reversed_edges": [[a, b] for a, b in reversed_edges],
            "proposed_edge_count": len(edges),
            "repair": None,
        }

    missing_required = sorted(plan.required - candidate_closure)
    if missing_required:
        repair = _synthesize_repair(plan, candidate_closure, chosen_method, limit)
        return {
            "proposal": proposal_name,
            "verdict": "hierarchy_violation",
            "verified": False,
            "proposed_closure_pairs": len(candidate_closure),
            "missing_required_edges": [[a, b] for a, b in missing_required],
            "repair": repair,
        }

    audit_res = audit(plan, candidate_closure, state_limit=limit)
    proposed_cp = critical_path(plan.ids, candidate_closure)
    proposed_covers = sorted(reduction(candidate_closure))

    if audit_res.status == "invalid":
        hazard_type = (
            "goal_clobbered" if audit_res.failed_at is None else "precondition_violation"
        )
        repair = _synthesize_repair(plan, candidate_closure, chosen_method, limit)
        return {
            "proposal": proposal_name,
            "verdict": "unsafe_repaired"
            if repair["status"] == "verified"
            else "unsafe_unverified_repair",
            "verified": False,
            "hazard_type": hazard_type,
            "proposed_closure_pairs": len(candidate_closure),
            "proposed_critical_path": proposed_cp,
            "failed_at": audit_res.failed_at,
            "missing_facts": list(audit_res.missing),
            "witness": list(audit_res.witness),
            "explored_states": audit_res.states,
            "repair": repair,
        }

    if audit_res.status in {"action_limit", "state_limit"}:
        return {
            "proposal": proposal_name,
            "verdict": f"bounded_{audit_res.status}",
            "verified": False,
            "proposed_closure_pairs": len(candidate_closure),
            "proposed_critical_path": proposed_cp,
            "explored_states": audit_res.states,
            "repair": None,
        }

    reference = _synthesize_repair(plan, candidate_closure, chosen_method, limit)
    ref_pairs = reference["pairs"]
    ref_cp = reference["critical_path"]
    ref_schedules = reference["verified_schedules"]
    pair_delta = (len(candidate_closure) - ref_pairs) if ref_pairs is not None else 0
    is_overconstrained = ref_pairs is not None and len(candidate_closure) > ref_pairs
    additional_schedules = (
        (ref_schedules - audit_res.schedules)
        if (ref_schedules is not None and audit_res.schedules is not None)
        else None
    )
    cp_reduction = (proposed_cp - ref_cp) if ref_cp is not None else 0

    return {
        "proposal": proposal_name,
        "verdict": "safe_overconstrained" if is_overconstrained else "safe_lean",
        "verified": True,
        "is_overconstrained": is_overconstrained,
        "proposed_closure_pairs": len(candidate_closure),
        "proposed_cover_edges": [[a, b] for a, b in proposed_covers],
        "proposed_critical_path": proposed_cp,
        "verified_schedules": audit_res.schedules,
        "explored_states": audit_res.states,
        "reference_method": chosen_method,
        "reference_status": reference["status"],
        "reference_pairs": ref_pairs,
        "pair_delta_vs_reference": pair_delta,
        "reference_critical_path": ref_cp,
        "critical_path_reduction_available": cp_reduction,
        "reference_schedules": ref_schedules,
        "additional_schedules_available": additional_schedules,
    }


def run_migration_audit_suite(*, state_limit: int = 50000) -> dict[str, Any]:
    """Audit five realistic engineer-proposed DAGs on the DB migration playbook."""
    limit = _require_positive_int(state_limit, "state_limit")
    spec = build_migration_playbook_spec()
    plan = Plan.parse(spec)
    required = sorted(plan.required)

    proposals: list[tuple[str, list[Edge]]] = [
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
        ("overconstrained_serial", sorted(plan.serial)),
        (
            "hierarchy_violation",
            [
                ("backup_db", "run_ddl"),
                ("drain_writers", "reacquire_lease"),
                ("run_ddl", "reacquire_lease"),
                ("reacquire_lease", "cutover_and_verify"),
                ("run_ddl", "purge_stale_cache"),
                ("purge_stale_cache", "cutover_and_verify"),
            ],
        ),
        (
            "reversed_dependency",
            required + [("cutover_and_verify", "run_ddl")],
        ),
    ]

    reports = [
        audit_and_repair_proposal(
            spec,
            edges,
            proposal_name=name,
            repair_method="auto",
            state_limit=limit,
        )
        for name, edges in proposals
    ]

    verdict_counts: dict[str, int] = {}
    for report in reports:
        key = report["verdict"]
        verdict_counts[key] = verdict_counts.get(key, 0) + 1

    unsafe_hazards_caught = sum(
        1 for r in reports if r.get("hazard_type") in {"precondition_violation", "goal_clobbered"}
    )
    precondition_hazards = sum(
        1 for r in reports if r.get("hazard_type") == "precondition_violation"
    )
    goal_hazards = sum(1 for r in reports if r.get("hazard_type") == "goal_clobbered")
    verified_repairs = sum(
        1
        for r in reports
        if isinstance(r.get("repair"), dict) and r["repair"].get("status") == "verified"
    )

    return {
        "slug": "runbook_concurrency_auditor",
        "title": "Playbook Concurrency-Hazard Auditor & Auto-Repair",
        "summary": (
            "Audits manual DAG parallelization proposals on a database migration playbook, "
            "catching lease/goal deletion races and hierarchy violations with verified repairs."
        ),
        "metrics": {
            "action_count": len(plan.actions),
            "proposals_audited": len(reports),
            "unsafe_hazards_caught": unsafe_hazards_caught,
            "precondition_hazards_caught": precondition_hazards,
            "goal_clobber_hazards_caught": goal_hazards,
            "hierarchy_violations_caught": verdict_counts.get("hierarchy_violation", 0),
            "structural_errors_caught": verdict_counts.get("structural_error", 0),
            "overconstrained_proposals_flagged": verdict_counts.get("safe_overconstrained", 0),
            "verified_repairs_synthesized": verified_repairs,
        },
        "result": {
            "verdict_counts": dict(sorted(verdict_counts.items())),
            "reports": reports,
        },
    }
