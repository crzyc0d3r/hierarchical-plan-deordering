"""Multi-stage CI/CD release pipeline parallelizer and governance gate.

Transforms a serialized multi-service release runbook with nested hierarchical
task network (HTN) stages and compliance method gates into a safe partial-order
DAG, computes earliest-start execution waves aligned with ``critical_path``,
and proves safety across all admissible interleavings using ``deorder.audit``.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from deorder import Plan, audit, solve
from deorder.audit import MAX_AUDIT_ACTIONS
from deorder.order import Edge, closure, critical_path

MAX_CI_SERVICES = 60


def _require_positive_int(value: Any, name: str, *, maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    if value < 1:
        raise ValueError(f"{name} must be >= 1")
    if maximum is not None and value > maximum:
        raise ValueError(f"{name} must be <= {maximum}")
    return value


def _require_bool(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be a boolean")
    return value


def compute_execution_waves(ids: tuple[str, ...], edges: Iterable[Edge]) -> list[list[str]]:
    """Group actions into earliest-start parallel execution waves.

    Validates that ``edges`` form an acyclic forward relation over ``ids``
    (in topological order), closes them transitively, and assigns each action
    to the earliest wave after all of its predecessors. The wave count equals
    ``critical_path(ids, closure(edges))``.
    """
    if not ids:
        if list(edges):
            raise ValueError("edges must be empty when ids is empty")
        return []
    index = {action_id: idx for idx, action_id in enumerate(ids)}
    if len(index) != len(ids):
        raise ValueError("ids must not contain duplicates")
    edge_list = list(edges)
    for before, after in edge_list:
        if before not in index or after not in index:
            raise ValueError(f"edge ({before!r}, {after!r}) references unknown action ID")
        if index[before] >= index[after]:
            raise ValueError(
                f"edge ({before!r}, {after!r}) violates topological trace order"
            )
    closed = closure(edge_list)
    levels: dict[str, int] = {}
    for action_id in ids:
        levels[action_id] = 1 + max(
            (levels[u] for u, v in closed if v == action_id),
            default=0,
        )
    max_level = max(levels.values())
    waves: list[list[str]] = [[] for _ in range(max_level)]
    for action_id in ids:
        waves[levels[action_id] - 1].append(action_id)
    return waves


def build_ci_release_plan_spec(
    *,
    num_services: int = 2,
    include_cache_hazard: bool = True,
    enforce_security_gate: bool = True,
) -> dict[str, Any]:
    """Build a grounded HTN JSON specification for a multi-service CI/CD release.

    Structure:
    - ``release_pipeline`` enforces ``checkout_repo -> engineering_phase -> rollout_stage``.
    - ``engineering_phase`` contains independent per-service ``build -> test`` pipelines
      alongside ``compliance_phase`` (``security_scan``, ``sbom_generate``, ``sign_bundle``).
    - When ``enforce_security_gate`` is True, ``compliance_phase`` imposes a fact-independent
      method precedence edge ``security_scan -> sign_bundle`` that must survive deordering.
    - When ``include_cache_hazard`` is True, ``rollout_stage`` includes an edge-cache
      flush/warm sequence where ``flush_edge_cache`` deletes ``edge_cache_warm`` and
      ``warm_edge_cache`` restores it before ``deploy_prod``.
    """
    k = _require_positive_int(num_services, "num_services", maximum=MAX_CI_SERVICES)
    cache_hazard = _require_bool(include_cache_hazard, "include_cache_hazard")
    sec_gate = _require_bool(enforce_security_gate, "enforce_security_gate")

    actions: list[dict[str, Any]] = [
        {
            "id": "checkout_repo",
            "name": "checkout_source",
            "pre": ["git_tag_ready"],
            "add": ["source_checked_out"],
        }
    ]
    engineering_children: list[str] = []
    service_methods: list[dict[str, Any]] = []
    artifact_facts: list[str] = []
    tested_facts: list[str] = []

    for idx in range(1, k + 1):
        build_id = f"build_svc_{idx}"
        test_id = f"test_svc_{idx}"
        artifact = f"artifact_svc_{idx}"
        tested = f"tested_svc_{idx}"
        artifact_facts.append(artifact)
        tested_facts.append(tested)
        actions.append(
            {
                "id": build_id,
                "name": "build_service",
                "pre": ["source_checked_out"],
                "add": [artifact],
            }
        )
        actions.append(
            {
                "id": test_id,
                "name": "test_service",
                "pre": [artifact],
                "add": [tested],
            }
        )
        group_id = f"svc_{idx}_pipeline"
        engineering_children.append(group_id)
        service_methods.append({"id": group_id, "children": [build_id, test_id]})

    actions.extend(
        [
            {
                "id": "security_scan",
                "name": "security_scan",
                "pre": ["source_checked_out"],
                "add": ["sec_approved"],
            },
            {
                "id": "sbom_generate",
                "name": "sbom_generate",
                "pre": ["source_checked_out"],
                "add": ["sbom_ready"],
            },
            {
                "id": "sign_bundle",
                "name": "sign_bundle",
                "pre": ["sbom_ready", *artifact_facts],
                "add": ["bundle_signed"],
            },
        ]
    )
    engineering_children.append("compliance_phase")

    rollout_children: list[str] = []
    deploy_pre = ["bundle_signed", "sec_approved", *tested_facts]
    initial = ["git_tag_ready"]
    goal = ["release_live"]

    if cache_hazard:
        initial.append("edge_cache_warm")
        goal.append("edge_cache_warm")
        deploy_pre.append("edge_cache_warm")
        actions.extend(
            [
                {
                    "id": "flush_edge_cache",
                    "name": "flush_cache",
                    "pre": ["bundle_signed"],
                    "delete": ["edge_cache_warm"],
                },
                {
                    "id": "warm_edge_cache",
                    "name": "warm_cache",
                    "add": ["edge_cache_warm"],
                },
            ]
        )
        rollout_children.extend(["flush_edge_cache", "warm_edge_cache"])

    actions.append(
        {
            "id": "deploy_prod",
            "name": "deploy_prod",
            "pre": deploy_pre,
            "add": ["release_live"],
        }
    )
    rollout_children.append("deploy_prod")

    methods: list[dict[str, Any]] = [
        {
            "id": "release_pipeline",
            "children": ["checkout_repo", "engineering_phase", "rollout_stage"],
            "before": [
                ["checkout_repo", "engineering_phase"],
                ["engineering_phase", "rollout_stage"],
            ],
        },
        {"id": "engineering_phase", "children": engineering_children},
        {
            "id": "compliance_phase",
            "children": ["security_scan", "sbom_generate", "sign_bundle"],
            "before": [["security_scan", "sign_bundle"]] if sec_gate else [],
        },
        {"id": "rollout_stage", "children": rollout_children},
        *service_methods,
    ]

    return {
        "initial": initial,
        "goal": goal,
        "actions": actions,
        "root": "release_pipeline",
        "methods": methods,
    }


def run_ci_release_pipeline(
    *,
    num_services: int = 2,
    include_cache_hazard: bool = True,
    enforce_security_gate: bool = True,
    state_limit: int = 50000,
) -> dict[str, Any]:
    """Deorder a multi-stage CI/CD release plan and derive verified execution waves.

    When ``include_cache_hazard`` is True and the plan is within the exhaustive
    audit envelope (``<= 12`` actions), also verifies that dropping the cache-flush
    ordering protections exposes a concrete cache-clobbering counterexample.
    """
    limit = _require_positive_int(state_limit, "state_limit")
    spec = build_ci_release_plan_spec(
        num_services=num_services,
        include_cache_hazard=include_cache_hazard,
        enforce_security_gate=enforce_security_gate,
    )
    plan = Plan.parse(spec)
    fast_res = solve(plan, "fast")
    closure_edges = frozenset((a, b) for a, b in fast_res["closure"])

    if limit != 50000:
        audit_obj = audit(plan, closure_edges, state_limit=limit)
        audit_status = audit_obj.status
        verified_schedules = audit_obj.schedules
        explored_states = audit_obj.states
    else:
        audit_status = fast_res["audit"]["status"]
        verified_schedules = fast_res["audit"]["schedules"]
        explored_states = fast_res["audit"]["states"]

    waves = compute_execution_waves(plan.ids, closure_edges)
    cp = critical_path(plan.ids, closure_edges)
    serial_pairs = len(plan.serial)
    required_pairs = len(plan.required)
    deordered_pairs = fast_res["pairs"]
    serial_optional = serial_pairs - required_pairs
    kept_optional = fast_res["optional_pairs"]
    removed_optional = serial_optional - kept_optional
    optional_reduction_pct = (
        round((removed_optional / serial_optional) * 100.0, 2)
        if serial_optional > 0
        else 0.0
    )
    depth_compression = round(len(plan.actions) / cp, 3) if cp > 0 else 1.0

    security_gate_edge = ["security_scan", "sign_bundle"]
    security_gate_preserved = ("security_scan", "sign_bundle") in closure_edges
    security_gate_reasons = next(
        (
            edge["reasons"]
            for edge in fast_res["edges"]
            if [edge["before"], edge["after"]] == security_gate_edge
        ),
        [],
    )

    cache_hazard_probe: dict[str, Any] = {
        "checked": False,
        "status": "not_applicable",
        "failed_at": None,
        "missing_facts": [],
        "witness": [],
    }
    if include_cache_hazard and len(plan.actions) <= MAX_AUDIT_ACTIONS:
        unsafe_relaxed = [
            edge
            for edge in closure_edges
            if edge
            not in {
                ("flush_edge_cache", "warm_edge_cache"),
                ("flush_edge_cache", "deploy_prod"),
            }
        ]
        probe_audit = audit(plan, unsafe_relaxed, state_limit=limit)
        cache_hazard_probe = {
            "checked": True,
            "status": probe_audit.status,
            "failed_at": probe_audit.failed_at,
            "missing_facts": list(probe_audit.missing),
            "witness": list(probe_audit.witness),
        }

    return {
        "slug": "ci_release_pipeline",
        "title": "Multi-Stage CI/CD Release Parallelizer",
        "summary": (
            "Deorders a serialized multi-service release runbook into parallel execution "
            "waves while preserving hierarchical stage/compliance gates and cache-flush safety."
        ),
        "metrics": {
            "action_count": len(plan.actions),
            "serial_pairs": serial_pairs,
            "required_hierarchy_pairs": required_pairs,
            "deordered_pairs": deordered_pairs,
            "optional_pairs_kept": kept_optional,
            "optional_pairs_removed": removed_optional,
            "optional_reduction_pct": optional_reduction_pct,
            "serial_critical_path": len(plan.actions),
            "deordered_critical_path": cp,
            "depth_compression_ratio": depth_compression,
            "max_wave_width": max((len(wave) for wave in waves), default=0),
            "audit_status": audit_status,
            "verified_schedules": verified_schedules,
            "explored_states": explored_states,
            "security_gate_preserved": security_gate_preserved,
            "cache_hazard_caught_when_relaxed": cache_hazard_probe["status"] == "invalid",
        },
        "result": {
            "num_services": num_services,
            "include_cache_hazard": include_cache_hazard,
            "enforce_security_gate": enforce_security_gate,
            "execution_waves": waves,
            "security_gate_reasons": security_gate_reasons,
            "cover_edges": fast_res["edges"],
            "cache_hazard_probe": cache_hazard_probe,
        },
    }
