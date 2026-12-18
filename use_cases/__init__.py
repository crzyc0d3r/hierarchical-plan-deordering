"""Practical operational use cases built on ``deorder``."""

from .ci_release_pipeline import (
    build_ci_release_plan_spec,
    compute_execution_waves,
    run_ci_release_pipeline,
)
from .redundant_failover_orchestrator import (
    build_failover_plan_spec,
    run_failover_orchestration,
)
from .runbook_concurrency_auditor import (
    audit_and_repair_proposal,
    build_migration_playbook_spec,
    run_migration_audit_suite,
)


def run_all_use_cases() -> dict[str, list[dict]]:
    """Execute all three practical use cases deterministically offline."""
    return {
        "use_cases": [
            run_ci_release_pipeline(),
            run_failover_orchestration(),
            run_migration_audit_suite(),
        ]
    }


__all__ = [
    "audit_and_repair_proposal",
    "build_ci_release_plan_spec",
    "build_failover_plan_spec",
    "build_migration_playbook_spec",
    "compute_execution_waves",
    "run_all_use_cases",
    "run_ci_release_pipeline",
    "run_failover_orchestration",
    "run_migration_audit_suite",
]
