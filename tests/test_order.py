import unittest

from deorder import Plan, solve
from deorder.order import closure, critical_path, reduction
from tests import flat, fixture


class Orders(unittest.TestCase):
    def test_project_nested_groups(self):
        plan = Plan.parse(fixture())
        self.assertEqual(len(plan.required), 5)
        self.assertIn(("format", "send"), plan.required)
        self.assertNotIn(("review", "format"), plan.required)
        for method in ("fast", "exact"):
            r = solve(plan, method)
            self.assertEqual((r["pairs"], r["critical_path"], len(r["edges"])), (5, 3, 3))
            self.assertEqual(r["audit"]["schedules"], 2)

    def test_independent_hierarchy(self):
        data = flat([{"id": "a", "name": "work"}, {"id": "b", "name": "work"}],
                    before=[["a", "b"]])
        for method in ("fast", "exact"):
            self.assertEqual(solve(Plan.parse(data), method)["closure"], [("a", "b")])
        data["actions"].reverse()
        with self.assertRaisesRegex(ValueError, "contradicts"):
            Plan.parse(data)

    def test_chain(self):
        relation = closure([("a", "b"), ("b", "c")])
        self.assertEqual(len(relation), 3)
        self.assertEqual(len(reduction(relation)), 2)
        self.assertEqual(critical_path(("a", "b", "c"), relation), 3)

    def test_invalid_graphs(self):
        for children in [["review", "review"], ["prepare"], ["format"], ["alien"]]:
            obj = fixture()
            obj["methods"][1]["children"] = children
            with self.subTest(children=children), self.assertRaises(ValueError):
                Plan.parse(obj)

    def test_invalid_child_order(self):
        for edges in [[["review", "format"], ["format", "review"]],
                      [["format", "bind"]], [["format"]]]:
            obj = fixture()
            obj["methods"][1]["before"] = edges
            with self.subTest(edges=edges), self.assertRaises(ValueError):
                Plan.parse(obj)

    def test_duplicate_id(self):
        with self.assertRaisesRegex(ValueError, "duplicate"):
            Plan.parse(flat([{"id": "a"}, {"id": "a"}]))

    def test_malformed_effects(self):
        for action in [{"id": "a", "add": ["x"], "delete": ["x"]},
                       {"id": "a", "pre": ["missing"]},
                       {"id": "a", "add": "text"}, {"id": "a", "bad": []}]:
            with self.subTest(action=action), self.assertRaises(ValueError):
                Plan.parse(flat([action]))
