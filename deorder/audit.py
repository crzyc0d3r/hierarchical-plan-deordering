"""Independent universal check by state exploration, without causal-link assumptions."""

from dataclasses import dataclass
from functools import cache
from typing import Iterable

from .model import Facts, Plan
from .order import Edge, closure

MAX_AUDIT_ACTIONS = 12


@dataclass(frozen=True)
class Audit:
    status: str
    schedules: int | None
    states: int
    witness: tuple[str, ...] = ()
    failed_at: str | None = None
    missing: tuple[str, ...] = ()


def audit(plan: Plan, edges: Iterable[Edge], *, state_limit: int = 50000) -> Audit:
    """Count all traces if safe. On the first failure, report an entire witness order."""
    order = closure(edges)
    if not plan.required <= order <= plan.serial:
        raise ValueError("proposal must retain the hierarchy and only remove forward pairs")
    ids = plan.ids
    if len(ids) > MAX_AUDIT_ACTIONS:
        return Audit("action_limit", None, 0)
    parents = {v: {u for u, t in order if t == v} for v in ids}
    visited = 0

    class BudgetExceeded(Exception):
        pass

    @cache
    def explore(done: frozenset[str], facts: Facts) -> tuple[int, tuple | None]:
        nonlocal visited
        if visited >= state_limit:
            raise BudgetExceeded
        visited += 1
        if len(done) == len(ids):
            missing = plan.goal - facts
            return (0, ((), None, missing)) if missing else (1, None)
        count = 0
        for action in plan.actions:
            key = action.id
            if key in done or not parents[key] <= done:
                continue
            after = done | {key}
            # Every order-enabled action has to work, even if another could fix it.
            if missing := action.pre - facts:
                suffix = tuple(t for t in ids if t not in after)
                return 0, ((key,) + suffix, key, missing)
            total, failure = explore(after, (facts - action.delete) | action.add)
            if failure is not None:
                suffix, failed, missing = failure
                return 0, ((key,) + suffix, failed, missing)
            count += total
        return count, None

    try:
        total, failure = explore(frozenset(), plan.initial)
    except BudgetExceeded:
        return Audit("state_limit", None, visited)
    if failure is not None:
        trace, failed, missing = failure
        return Audit("invalid", None, visited, trace, failed, tuple(sorted(missing)))
    return Audit("verified", total, visited)
