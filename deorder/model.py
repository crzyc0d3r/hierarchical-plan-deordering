"""Parse grounded actions and a fixed hierarchical decomposition from JSON data."""

from dataclasses import dataclass
from itertools import combinations
from typing import Any

from .order import Relation, hierarchy

type Facts = frozenset[str]


def _label(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("expected a nonempty string")
    return value


def _list(value: Any) -> list:
    if not isinstance(value, list):
        raise ValueError("expected a JSON array")
    return value


def _object(value: Any, keys: set[str]) -> dict:
    if not isinstance(value, dict) or set(value) - keys:
        raise ValueError(f"expected object with fields {sorted(keys)}")
    return value


def _facts(value: Any) -> Facts:
    return frozenset(_label(x) for x in _list(value))


@dataclass(frozen=True)
class Action:
    id: str
    name: str
    pre: Facts
    add: Facts
    delete: Facts

    def apply(self, facts: Facts) -> Facts:
        missing = self.pre - facts
        if missing:
            raise ValueError(f"{self.id} requires {sorted(missing)}")
        return (facts - self.delete) | self.add


@dataclass(frozen=True)
class Method:
    children: tuple[str, ...]
    before: Relation


@dataclass(frozen=True)
class Plan:
    initial: Facts
    goal: Facts
    actions: tuple[Action, ...]
    required: Relation

    @property
    def ids(self) -> tuple[str, ...]:
        return tuple(a.id for a in self.actions)

    @property
    def serial(self) -> Relation:
        return frozenset(combinations(self.ids, 2))

    @classmethod
    def parse(cls, obj: Any) -> "Plan":
        data = _object(obj, {"initial", "goal", "actions", "methods", "root"})
        initial, goal = _facts(data.get("initial")), _facts(data.get("goal"))
        actions = []
        methods = {}
        used = set()

        def unique_id(row: dict) -> str:
            key = _label(row.get("id"))
            if key in used:
                raise ValueError(f"duplicate ID {key}")
            used.add(key)
            return key

        raw_actions = _list(data.get("actions"))
        raw_methods = _list(data.get("methods"))
        if len(raw_actions) > 128 or len(raw_methods) > 128:
            raise ValueError("at most 128 actions and 128 methods are supported")
        for row in raw_actions:
            _object(row, {"id", "name", "pre", "add", "delete"})
            key = unique_id(row)
            action = Action(key, _label(row.get("name", key)),
                            *(_facts(row.get(k, [])) for k in ("pre", "add", "delete")))
            if action.add & action.delete:
                raise ValueError(f"overlapping add and delete effects on {key}")
            actions.append(action)
        for row in raw_methods:
            _object(row, {"id", "children", "before"})
            key = unique_id(row)
            children = tuple(_label(c) for c in _list(row.get("children")))
            edges = set()
            for pair in _list(row.get("before", [])):
                if len(_list(pair)) != 2:
                    raise ValueError("each ordering pair needs two child IDs")
                edges.add((_label(pair[0]), _label(pair[1])))
            methods[key] = Method(children, frozenset(edges))
        ids = tuple(a.id for a in actions)
        required = hierarchy(_label(data.get("root")), methods, ids)
        state = initial
        for action in actions:
            state = action.apply(state)
        if not goal <= state:
            raise ValueError(f"serial trace misses goal facts {sorted(goal - state)}")
        return cls(initial, goal, tuple(actions), required)
