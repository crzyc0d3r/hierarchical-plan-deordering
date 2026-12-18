"""Exact vs. fast deordering for multi-region disaster-recovery failover runbooks.

Demonstrates where bounded exact optimization (``deorder.optimize.exact``)
strictly outperforms conservative interference filtering (``deorder.optimize.fast``)
on redundant replica-restoration paths while honoring mandatory cutover hierarchy
gates and protecting session-token deletion/reissue threats.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from deorder import Plan, audit, solve
from deorder.optimize import MAX_EXACT_ACTIONS, certificate
from deorder.order import critical_path

RESERVED_FAILOVER_IDS = frozenset(
    {
        "dr_failover",
        "replica_recovery",
        "token_rotation",
        "revoke_stale_token",
        "issue_dr_token",
        "verify_dr_health",
        "switch_dns_cutover",
    }
)


def _validate_replica_order(replica_order: Sequence[str]) -> tuple[str, str]:
    if isinstance(replica_order, (str, bytes)) or not isinstance(replica_order, Sequence):
        raise ValueError("replica_order must be a 2-element sequence of distinct action IDs")
    if len(replica_order) != 2:
        raise ValueError("replica_order must contain exactly two replica action IDs")
    first, second = replica_order[0], replica_order[1]
    for item in (first, second):
        if not isinstance(item, str) or not item.strip():
            raise ValueError("replica action IDs must be non-empty strings")
        if item in RESERVED_FAILOVER_IDS:
            raise ValueError(f"replica action ID {item!r} collides with reserved failover ID")
    if first == second:
        raise ValueError("replica_order IDs must be distinct")
    return first, second


def _require_bool(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be a boolean")
    return value


def _require_positive_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be a positive integer")
    return value


def build_failover_plan_spec(
    *,
    include_credential_rotation: bool = True,
    enforce_audit_gate: bool = True,
    replica_order: Sequence[str] = ("sync_primary_wal", "sync_standby_snap"),
) -> dict[str, Any]:
    """Build a 4- to 6-action DR failover plan with redundant replica producers.

    Both replica sync steps carry the repeated action name ``restore_replica``
    and supply ``db_synced``. When ``include_credential_rotation`` is True,
    ``revoke_stale_token`` deletes ``session_token_valid`` and ``issue_dr_token``
    restores it before ``verify_dr_health`` and the final goal.
    """
    cred_rot = _require_bool(include_credential_rotation, "include_credential_rotation")
    audit_gate = _require_bool(enforce_audit_gate, "enforce_audit_gate")
    first_rep, second_rep = _validate_replica_order(replica_order)

    initial = ["dr_cluster_up"]
    goal = ["traffic_routed"]
    actions: list[dict[str, Any]] = [
        {
            "id": first_rep,
            "name": "restore_replica",
            "pre": ["dr_cluster_up"],
            "add": ["db_synced"],
        },
        {
            "id": second_rep,
            "name": "restore_replica",
            "pre": ["dr_cluster_up"],
            "add": ["db_synced"],
        },
    ]

    root_children = ["replica_recovery"]
    root_before: list[list[str]] = []
    if audit_gate:
        root_before.append(["replica_recovery", "switch_dns_cutover"])

    methods: list[dict[str, Any]] = [
        {"id": "replica_recovery", "children": [first_rep, second_rep]},
    ]

    verify_pre = ["db_synced"]
    if cred_rot:
        initial.append("session_token_valid")
        goal.append("session_token_valid")
        verify_pre.append("session_token_valid")
        actions.extend(
            [
                {
                    "id": "revoke_stale_token",
                    "name": "rotate_token",
                    "pre": ["dr_cluster_up"],
                    "delete": ["session_token_valid"],
                },
                {
                    "id": "issue_dr_token",
                    "name": "issue_token",
                    "pre": ["dr_cluster_up"],
                    "add": ["session_token_valid"],
                },
            ]
        )
        root_children.append("token_rotation")
        root_before.append(["token_rotation", "switch_dns_cutover"])
        methods.append(
            {
                "id": "token_rotation",
                "children": ["revoke_stale_token", "issue_dr_token"],
            }
        )

    actions.extend(
        [
            {
                "id": "verify_dr_health",
                "name": "verify_health",
                "pre": verify_pre,
                "add": ["dr_verified"],
            },
            {
                "id": "switch_dns_cutover",
                "name": "dns_cutover",
                "pre": ["dr_verified"],
                "add": ["traffic_routed"],
            },
        ]
    )
    root_children.extend(["verify_dr_health", "switch_dns_cutover"])
    root_before.append(["verify_dr_health", "switch_dns_cutover"])
    methods.insert(
        0,
        {
            "id": "dr_failover",
            "children": root_children,
            "before": root_before,
        },
    )

    return {
        "initial": initial,
        "goal": goal,
        "actions": actions,
        "root": "dr_failover",
        "methods": methods,
    }


def run_failover_orchestration(
    *,
    include_credential_rotation: bool = True,
    enforce_audit_gate: bool = True,
    replica_order: Sequence[str] = ("sync_primary_wal", "sync_standby_snap"),
    state_limit: int = 50000,
) -> dict[str, Any]:
    """Compare fast vs. exact HTN deordering on the DR failover runbook.

    Validates the causal support certificate on the exact relation and quantifies
    pair savings, optional-constraint reduction, and verified schedule expansion
    achieved by exact protected-support optimization over fast conflict filtering.
    """
    limit = _require_positive_int(state_limit, "state_limit")
    first_rep, second_rep = _validate_replica_order(replica_order)
    spec = build_failover_plan_spec(
        include_credential_rotation=include_credential_rotation,
        enforce_audit_gate=enforce_audit_gate,
        replica_order=(first_rep, second_rep),
    )
    plan = Plan.parse(spec)
    if len(plan.actions) > MAX_EXACT_ACTIONS:
        raise ValueError(f"failover plan exceeds exact action limit ({MAX_EXACT_ACTIONS})")

    fast_res = solve(plan, "fast")
    exact_res = solve(plan, "exact")

    fast_closure = frozenset((a, b) for a, b in fast_res["closure"])
    exact_closure = frozenset((a, b) for a, b in exact_res["closure"])

    if limit != 50000:
        fast_audit = audit(plan, fast_closure, state_limit=limit)
        exact_audit = audit(plan, exact_closure, state_limit=limit)
        fast_status = fast_audit.status
        exact_status = exact_audit.status
        fast_schedules = fast_audit.schedules
        exact_schedules = exact_audit.schedules
    else:
        fast_status = fast_res["status"]
        exact_status = exact_res["status"]
        fast_schedules = fast_res["audit"]["schedules"]
        exact_schedules = exact_res["audit"]["schedules"]

    cert = certificate(plan, exact_closure)
    certificate_valid = cert is not None

    dropped_by_exact = sorted(fast_closure - exact_closure)
    selected_health_producers = sorted(
        before
        for before, after in exact_closure
        if after == "verify_dr_health" and before in {first_rep, second_rep}
    )

    pair_savings_vs_fast = fast_res["pairs"] - exact_res["pairs"]
    optional_pair_savings_vs_fast = (
        fast_res["optional_pairs"] - exact_res["optional_pairs"]
    )
    extra_schedules_vs_fast = (
        (exact_schedules - fast_schedules)
        if (exact_schedules is not None and fast_schedules is not None)
        else None
    )
    schedule_gain_pct_vs_fast = (
        round(((exact_schedules - fast_schedules) / fast_schedules) * 100.0, 2)
        if (exact_schedules is not None and fast_schedules)
        else None
    )

    return {
        "slug": "redundant_failover_orchestrator",
        "title": "Redundant DR Failover Exact Deorderer",
        "summary": (
            "Compares fast interference filtering against bounded exact protected-support "
            "optimization on a multi-region failover runbook with redundant replica syncs."
        ),
        "metrics": {
            "action_count": len(plan.actions),
            "serial_pairs": len(plan.serial),
            "required_hierarchy_pairs": len(plan.required),
            "fast_pairs": fast_res["pairs"],
            "exact_pairs": exact_res["pairs"],
            "pair_savings_vs_fast": pair_savings_vs_fast,
            "fast_optional_pairs": fast_res["optional_pairs"],
            "exact_optional_pairs": exact_res["optional_pairs"],
            "optional_pair_savings_vs_fast": optional_pair_savings_vs_fast,
            "fast_critical_path": critical_path(plan.ids, fast_closure),
            "exact_critical_path": critical_path(plan.ids, exact_closure),
            "fast_schedules": fast_schedules,
            "exact_schedules": exact_schedules,
            "extra_schedules_vs_fast": extra_schedules_vs_fast,
            "schedule_gain_pct_vs_fast": schedule_gain_pct_vs_fast,
            "fast_status": fast_status,
            "exact_status": exact_status,
            "exact_certificate_valid": certificate_valid,
        },
        "result": {
            "include_credential_rotation": include_credential_rotation,
            "enforce_audit_gate": enforce_audit_gate,
            "replica_order": [first_rep, second_rep],
            "selected_health_producers": selected_health_producers,
            "dropped_by_exact": [[a, b] for a, b in dropped_by_exact],
            "fast_cover_edges": fast_res["edges"],
            "exact_cover_edges": exact_res["edges"],
        },
    }
