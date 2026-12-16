"""Strict partial orders over occurrence IDs, with no inferred sibling order."""

from collections.abc import Iterable, Mapping
from itertools import product
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .model import Action, Method

type Edge = tuple[str, str]
type Relation = frozenset[Edge]


def closure(edges: Iterable[Edge]) -> Relation:
    """Compute reachability by processing sinks before their predecessors."""
    successors: dict[str, set[str]] = {}
    for left, right in edges:
        successors.setdefault(left, set()).add(right)
        successors.setdefault(right, set())
    descendants: dict[str, set[str]] = {}
    while successors:
        sinks = [u for u, vs in successors.items() if all(v in descendants for v in vs)]
        if not sinks:
            raise ValueError("cyclic precedence constraints")
        for u in sinks:
            direct = successors.pop(u)
            descendants[u] = direct.union(*(descendants[v] for v in direct))
    return frozenset((u, v) for u, vs in descendants.items() for v in vs)


def reduction(relation: Relation) -> Relation:
    """Extract the cover edges of a transitively closed relation."""
    children: dict[str, set[str]] = {}
    parents: dict[str, set[str]] = {}
    for u, v in relation:
        children.setdefault(u, set()).add(v)
        parents.setdefault(v, set()).add(u)
    return frozenset((u, v) for u, v in relation if children[u].isdisjoint(parents[v]))


def critical_path(ids: tuple[str, ...], relation: Relation) -> int:
    """Count unit-length actions along the longest path, given a topological order."""
    lengths = {}
    for v in ids:
        lengths[v] = 1 + max((lengths[u] for u, t in relation if t == v), default=0)
    return max(lengths.values(), default=0)


def hierarchy(root: str, methods: Mapping[str, "Method"], ids: tuple[str, ...]) -> Relation:
    """Project the method DAGs onto primitive occurrences in a single rooted tree."""
    visited: set[str] = set()
    edges: set[Edge] = set()

    def visit(node: str) -> tuple[str, ...]:
        if node in visited:
            raise ValueError(f"cycle or multiple parents for {node}")
        visited.add(node)
        if node in ids:
            return (node,)
        if node not in methods:
            raise ValueError(f"unknown child {node}")
        method = methods[node]
        leaves = {child: visit(child) for child in method.children}
        # Check the local DAG even for empty methods with no leaf descendants.
        for a, b in closure(method.before):
            if a not in leaves or b not in leaves:
                raise ValueError(f"precedence in {node} must refer to direct children")
            edges.update(product(leaves[a], leaves[b]))
        return tuple(leaf for group in leaves.values() for leaf in group)

    if root not in methods:
        raise ValueError("root must name a method")
    visit(root)
    if visited != set(ids) | set(methods):
        raise ValueError("all methods and actions must be reachable exactly once")
    index = {key: i for i, key in enumerate(ids)}
    if any(index[a] >= index[b] for a, b in edges):
        raise ValueError("hierarchy contradicts the sequential trace")
    return closure(edges)


def conflicts(a: "Action", b: "Action") -> list[str]:
    """Conservative simple nonconcurrency test in both directions."""
    checks = (
        ("supply", a.add & b.pre),
        ("add then delete", a.add & b.delete),
        ("read then delete", a.pre & b.delete),
        ("delete then restore", a.delete & b.add),
        ("delete then read", a.delete & b.pre),
        ("read then add", a.pre & b.add),
    )
    return [f"{kind}: {fact}" for kind, facts in checks for fact in sorted(facts)]
