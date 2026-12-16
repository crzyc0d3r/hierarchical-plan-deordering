"""Fast interference filtering and exact minimization of optional precedence."""

from dataclasses import asdict
from itertools import combinations

from .audit import audit
from .model import Plan
from .order import Edge, Relation, closure, conflicts, critical_path, reduction

MAX_EXACT_ACTIONS = 6
type Reasons = dict[Edge, list[str]]


def fast(plan: Plan) -> tuple[Relation, Reasons]:
    reasons = {edge: ["method precedence"] for edge in plan.required}
    for a, b in combinations(plan.actions, 2):
        if labels := conflicts(a, b):
            reasons.setdefault((a.id, b.id), []).extend(labels)
    return closure(reasons), reasons


def certificate(plan: Plan, relation: Relation) -> Reasons | None:
    """Exhibit one protected producer per fact, including initial and goal facts.

    Synthetic start and finish nodes support initial facts and require goals.
    Neither is represented in the scored relation.
    """
    reasons = {edge: ["method precedence"] for edge in plan.required}

    start, finish = object(), object()

    def earlier(left, right):
        return left is start or right is finish or (left, right) in relation

    def explain(left, right, label):
        if left is not start and right is not finish:
            reasons.setdefault((left, right), []).append(label)

    sources = [(start, plan.initial)] + [(a.id, a.add) for a in plan.actions]
    demands = [(a.id, a.pre) for a in plan.actions] + [(finish, plan.goal)]
    for consumer, pre in demands:
        for fact in sorted(pre):
            threats = [a.id for a in plan.actions if a.id != consumer and fact in a.delete]
            for producer, added in sources:
                if fact not in added or not earlier(producer, consumer):
                    continue
                if not all(earlier(d, producer) or earlier(consumer, d) for d in threats):
                    continue
                explain(producer, consumer, f"supply: {fact}")
                for d in threats:
                    if earlier(d, producer):
                        explain(d, producer, f"restore after deletion: {fact}")
                    else:
                        explain(consumer, d, f"use before deletion: {fact}")
                break
            else:
                return None
    return reasons


def exact(plan: Plan) -> tuple[Relation, Reasons]:
    """Search unique transitively closed forward relations, retaining tied optima."""
    if len(plan.actions) > MAX_EXACT_ACTIONS:
        raise ValueError(f"exact search supports up to {MAX_EXACT_ACTIONS} actions")
    optional = sorted(plan.serial - plan.required)
    best = plan.serial
    labels = certificate(plan, best)
    if labels is None:
        raise ValueError("no support certificate for the serial trace")
    seen: set[Relation] = set()

    def visit(relation: Relation) -> None:
        nonlocal best, labels
        # Every extension adds a new pair. H is constant across all candidates.
        if relation in seen or len(relation) > len(best):
            return
        seen.add(relation)
        witness = certificate(plan, relation)
        if witness is not None:
            if (len(relation), sorted(relation)) <= (len(best), sorted(best)):
                best, labels = relation, witness
            return
        if len(relation) == len(best):
            return
        for edge in optional:
            if edge not in relation:
                visit(closure(relation | {edge}))

    visit(plan.required)
    return best, labels


def solve(plan: Plan, method: str) -> dict:
    """Return a JSON-ready result. Distinguish a skipped audit from a proof."""
    if method == "exact" and len(plan.actions) > MAX_EXACT_ACTIONS:
        return {"method": method, "status": "skipped", "action_limit": MAX_EXACT_ACTIONS}
    if method not in {"fast", "exact"}:
        raise ValueError("unknown method")
    relation, labels = (fast if method == "fast" else exact)(plan)
    result = audit(plan, relation)
    covers = sorted(reduction(relation))
    return {
        "method": method,
        "status": result.status,
        "pairs": len(relation),
        "optional_pairs": len(relation - plan.required),
        "critical_path": critical_path(plan.ids, relation),
        "closure": sorted(relation),
        "edges": [
            {"before": a, "after": b, "reasons": sorted(set(labels[(a, b)]))}
            for a, b in covers
        ],
        "audit": asdict(result),
    }
