import io
import json
import random
import unittest
from contextlib import redirect_stdout
from itertools import permutations

from deorder import Plan, solve
from deorder.__main__ import main
from deorder.optimize import certificate, exact
from tests import flat, fixture


def oracle(plan):
    """Exhaustive reference using traces and producer intersections, no graph helpers."""
    pairs = sorted(plan.serial)
    valid = []
    for mask in range(1 << len(pairs)):
        relation = {edge for i, edge in enumerate(pairs) if mask & (1 << i)}
        if not plan.required <= relation:
            continue
        if any((a, d) not in relation for a, b in relation for c, d in relation if b == c):
            continue
        common = {}
        for trace in permutations(plan.actions):
            positions = {a.id: i for i, a in enumerate(trace)}
            if any(positions[a] >= positions[b] for a, b in relation):
                continue
            active = {f: {None} for f in plan.initial}
            for action in (*trace, None):
                consumer = action.id if action else None
                for fact in action.pre if action else plan.goal:
                    support = active.get(fact, set())
                    common.setdefault((consumer, fact), support.copy()).intersection_update(support)
                if action:
                    for fact in action.delete:
                        active.pop(fact, None)
                    for fact in action.add:
                        active.setdefault(fact, set()).add(action.id)
        if all(common.values()):
            valid.append((len(relation), sorted(relation)))
    return min(valid)[1]


class Search(unittest.TestCase):
    def test_alternative_producers(self):
        plan = Plan.parse(fixture("redundant"))
        fast, exact_result = (solve(plan, m) for m in ("fast", "exact"))
        self.assertEqual(fast["pairs"], 2)
        self.assertEqual(exact_result["closure"], [("A", "C")])
        self.assertEqual(exact_result["audit"]["schedules"], 3)
        self.assertEqual(exact_result["edges"][0]["reasons"], ["supply: ready"])

    def test_tie_by_id(self):
        obj = fixture("redundant")
        obj["actions"][:2] = reversed(obj["actions"][:2])
        self.assertEqual(solve(Plan.parse(obj), "exact")["closure"], [("A", "C")])

    def test_no_self_support(self):
        plan = Plan.parse(flat([{"id": "provide", "add": ["x"]},
                                {"id": "reassert", "pre": ["x"], "add": ["x"]}]))
        self.assertIsNone(certificate(plan, frozenset()))
        self.assertEqual(exact(plan)[0], plan.serial)

    def test_capacity(self):
        plan = Plan.parse(flat([{"id": str(i)} for i in range(7)]))
        self.assertEqual(solve(plan, "exact")["status"], "skipped")
        with self.assertRaises(ValueError):
            exact(plan)
        six = Plan.parse(flat([{"id": str(i)} for i in range(6)]))
        self.assertEqual(solve(six, "exact")["audit"]["schedules"], 720)

    def test_seeded_reference(self):
        rng = random.Random(2026)
        facts = ["draft", "notes", "valid"]
        for seed in range(16):
            state = {"draft"}
            actions = []
            for key in ("a", "b", "c", "d"):
                pre = [x for x in sorted(state) if rng.randrange(2)]
                add = [x for x in facts if rng.randrange(3) == 0]
                delete = [x for x in facts if x not in add and rng.randrange(3) == 0]
                state = (state - set(delete)) | set(add)
                actions.append(dict(id=key, pre=pre, add=add, delete=delete))
            plan = Plan.parse(flat(actions, initial=["draft"], goal=sorted(state),
                                   before=[["b", "d"]] if seed % 2 else []))
            with self.subTest(seed=seed):
                expected = oracle(plan)
                self.assertEqual(solve(plan, "exact")["closure"], expected)
                for method in ("fast", "exact"):
                    self.assertEqual(solve(plan, method)["status"], "verified")

    def test_cli_json(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["--json", "--method", "fast"]), 0)
        report = json.loads(buf.getvalue())
        self.assertEqual(report["serial_pairs"], 6)
        self.assertEqual(report["results"][0]["audit"]["schedules"], 2)
