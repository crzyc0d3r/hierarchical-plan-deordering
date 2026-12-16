import unittest
from math import factorial

from deorder import Plan, audit, solve
from tests import flat, fixture


class UniversalAudit(unittest.TestCase):
    def test_deleted_requirement(self):
        plan = Plan.parse(flat([
            {"id": "delete", "delete": ["ready"]},
            {"id": "restore", "add": ["ready"]},
            {"id": "consume", "pre": ["ready"], "add": ["done"]}
        ], initial=["ready"], goal=["done"]))
        result = audit(plan, [])
        self.assertEqual(result.status, "invalid")
        self.assertEqual(result.witness, ("delete", "consume", "restore"))
        self.assertEqual((result.failed_at, result.missing), ("consume", ("ready",)))
        for method in ("fast", "exact"):
            r = solve(plan, method)
            self.assertEqual(r["status"], "verified")
            self.assertIn(("delete", "restore"), r["closure"])

    def test_deleted_goal(self):
        plan = Plan.parse(flat([{"id": "clear", "delete": ["x"]},
                                {"id": "restore", "add": ["x"]}], goal=["x"]))
        result = audit(plan, [])
        self.assertEqual(result.witness, ("restore", "clear"))
        self.assertEqual(result.missing, ("x",))
        self.assertIsNone(result.failed_at)
        self.assertEqual(solve(plan, "exact")["closure"], [("clear", "restore")])

    def test_read_and_consume(self):
        plan = Plan.parse(flat([{"id": "use", "pre": ["t"], "delete": ["t"]}],
                               initial=["t"]))
        self.assertEqual(solve(plan, "exact")["audit"]["schedules"], 1)

    def test_every_schedule(self):
        plan = Plan.parse(flat([{"id": str(i)} for i in range(8)]))
        result = audit(plan, [])
        self.assertEqual((result.schedules, result.states), (factorial(8), 2 ** 8))

    def test_audit_limits(self):
        plan = Plan.parse(fixture())
        self.assertEqual(audit(plan, plan.required, state_limit=1).status, "state_limit")
        many = Plan.parse(flat([{"id": str(i)} for i in range(13)]))
        result = solve(many, "fast")
        self.assertEqual(result["status"], "action_limit")
        self.assertIsNone(result["audit"]["schedules"])

    def test_bad_order(self):
        plan = Plan.parse(fixture())
        for relation in [set(), plan.required | {("format", "review")}]:
            with self.assertRaises(ValueError):
                audit(plan, relation)

    def test_empty(self):
        plan = Plan.parse(flat([], initial=["ok"], goal=["ok"]))
        for method in ("fast", "exact"):
            r = solve(plan, method)
            self.assertEqual((r["pairs"], r["critical_path"], r["audit"]["schedules"]),
                             (0, 0, 1))
        with self.assertRaisesRegex(ValueError, "misses goal"):
            Plan.parse(flat([], goal=["x"]))
