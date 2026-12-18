"""Comprehensive unit and invariant tests for practical use cases and benchmarks."""

from __future__ import annotations

import copy
import io
import json
import math
import unittest
from contextlib import redirect_stderr, redirect_stdout

from benchmarks.bench_use_cases import (
    _static_supply_baseline,
    main as bench_main,
    percentile,
    run_benchmarks,
)
from deorder import Plan, solve
from deorder.optimize import certificate
from deorder.order import closure, critical_path
from tests import flat
from use_cases import (
    audit_and_repair_proposal,
    build_ci_release_plan_spec,
    build_failover_plan_spec,
    build_migration_playbook_spec,
    compute_execution_waves,
    run_all_use_cases,
    run_ci_release_pipeline,
    run_failover_orchestration,
    run_migration_audit_suite,
)
from use_cases.__main__ import main as use_cases_main


def _simulate_witness(plan: Plan, witness: list[str]) -> tuple[str | None, list[str]]:
    """Independently simulate a witness trace without calling deorder.audit."""
    by_id = {action.id: action for action in plan.actions}
    state = set(plan.initial)
    for action_id in witness:
        action = by_id[action_id]
        missing = sorted(action.pre - state)
        if missing:
            return action_id, missing
        state = (state - set(action.delete)) | set(action.add)
    missing_goal = sorted(plan.goal - state)
    return None, missing_goal


class TestExecutionWavesHelper(unittest.TestCase):
    def test_empty_and_diamond_and_unclosed_cover_edges(self):
        self.assertEqual(compute_execution_waves((), []), [])
        with self.assertRaises(ValueError):
            compute_execution_waves((), [("a", "b")])

        # Unclosed cover edges must still yield 3 waves matching transitive critical path.
        unclosed_chain = [("a", "b"), ("b", "c")]
        waves = compute_execution_waves(("a", "b", "c"), unclosed_chain)
        self.assertEqual(waves, [["a"], ["b"], ["c"]])
        self.assertEqual(len(waves), critical_path(("a", "b", "c"), closure(unclosed_chain)))

        diamond = [("a", "b"), ("a", "c"), ("b", "d"), ("c", "d")]
        self.assertEqual(
            compute_execution_waves(("a", "b", "c", "d"), diamond),
            [["a"], ["b", "c"], ["d"]],
        )

    def test_rejects_duplicates_unknowns_reversals_and_cycles(self):
        with self.assertRaises(ValueError):
            compute_execution_waves(("a", "a"), [])
        with self.assertRaises(ValueError):
            compute_execution_waves(("a", "b"), [("a", "missing")])
        with self.assertRaises(ValueError):
            compute_execution_waves(("a", "b", "c"), [("c", "a")])
        with self.assertRaises(ValueError):
            compute_execution_waves(("a", "b", "c"), [("a", "b"), ("b", "c"), ("c", "a")])


class TestCiReleasePipeline(unittest.TestCase):
    def test_canonical_pipeline_waves_and_cache_hazard_oracle(self):
        out = run_ci_release_pipeline(num_services=2)
        self.assertEqual(out["slug"], "ci_release_pipeline")
        m = out["metrics"]
        r = out["result"]

        self.assertEqual(m["action_count"], 11)
        self.assertEqual(m["serial_pairs"], 55)
        self.assertEqual(m["required_hierarchy_pairs"], 32)
        self.assertEqual(m["deordered_pairs"], 40)
        self.assertEqual(m["optional_pairs_kept"], 8)
        self.assertEqual(m["optional_pairs_removed"], 15)
        self.assertAlmostEqual(m["optional_reduction_pct"], 65.22, places=2)
        self.assertEqual(m["serial_critical_path"], 11)
        self.assertEqual(m["deordered_critical_path"], 6)
        self.assertEqual(m["max_wave_width"], 4)
        self.assertEqual(m["audit_status"], "verified")
        self.assertEqual(m["verified_schedules"], 348)
        self.assertTrue(m["security_gate_preserved"])
        self.assertEqual(r["security_gate_reasons"], ["method precedence"])
        self.assertTrue(m["cache_hazard_caught_when_relaxed"])

        # Independent wave-schedule invariant check
        plan = Plan.parse(build_ci_release_plan_spec(num_services=2))
        fast_closure = frozenset(tuple(e) for e in solve(plan, "fast")["closure"])
        waves = r["execution_waves"]
        self.assertEqual(len(waves), m["deordered_critical_path"])
        flat_actions = [aid for wave in waves for aid in wave]
        self.assertEqual(sorted(flat_actions), sorted(plan.ids))
        self.assertEqual(len(flat_actions), len(plan.ids))
        wave_of = {aid: idx for idx, wave in enumerate(waves) for aid in wave}
        for before, after in fast_closure:
            self.assertLess(wave_of[before], wave_of[after])
        # Tightness: every action after wave 0 has at least one predecessor in the previous wave.
        for idx in range(1, len(waves)):
            for aid in waves[idx]:
                preds = [u for u, v in fast_closure if v == aid]
                self.assertTrue(any(wave_of[u] == idx - 1 for u in preds))

        # Independently simulate the cache-hazard counterexample witness
        probe = r["cache_hazard_probe"]
        self.assertTrue(probe["checked"])
        self.assertEqual(probe["status"], "invalid")
        self.assertEqual(probe["failed_at"], "deploy_prod")
        self.assertEqual(probe["missing_facts"], ["edge_cache_warm"])
        self.assertEqual(sorted(probe["witness"]), sorted(plan.ids))
        sim_failed, sim_missing = _simulate_witness(plan, probe["witness"])
        self.assertEqual(sim_failed, "deploy_prod")
        self.assertEqual(sim_missing, ["edge_cache_warm"])

    def test_toggle_security_gate_and_cache_hazard_and_scaling_limits(self):
        no_gate = run_ci_release_pipeline(num_services=2, enforce_security_gate=False)
        self.assertFalse(no_gate["metrics"]["security_gate_preserved"])
        self.assertEqual(no_gate["result"]["security_gate_reasons"], [])
        self.assertGreater(no_gate["metrics"]["verified_schedules"], 348)

        no_cache = run_ci_release_pipeline(num_services=2, include_cache_hazard=False)
        self.assertEqual(no_cache["metrics"]["action_count"], 9)
        self.assertEqual(no_cache["metrics"]["deordered_critical_path"], 4)
        self.assertFalse(no_cache["result"]["cache_hazard_probe"]["checked"])
        self.assertFalse(no_cache["metrics"]["cache_hazard_caught_when_relaxed"])

        large = run_ci_release_pipeline(num_services=4)
        self.assertEqual(large["metrics"]["action_count"], 15)
        self.assertEqual(large["metrics"]["audit_status"], "action_limit")
        self.assertIsNone(large["metrics"]["verified_schedules"])
        self.assertEqual(large["metrics"]["deordered_critical_path"], 6)
        self.assertEqual(len(large["result"]["execution_waves"]), 6)
        self.assertFalse(large["result"]["cache_hazard_probe"]["checked"])

        bounded = run_ci_release_pipeline(num_services=2, state_limit=2)
        self.assertEqual(bounded["metrics"]["audit_status"], "state_limit")
        self.assertIsNone(bounded["metrics"]["verified_schedules"])

    def test_invalid_inputs_rejected(self):
        for bad_k in (0, -3, 61, True, False, "2", 2.5):
            with self.subTest(num_services=bad_k), self.assertRaises(ValueError):
                run_ci_release_pipeline(num_services=bad_k)
        with self.assertRaises(ValueError):
            run_ci_release_pipeline(include_cache_hazard="yes")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            run_ci_release_pipeline(enforce_security_gate=1)  # type: ignore[arg-type]
        for bad_limit in (0, -10, True):
            with self.subTest(state_limit=bad_limit), self.assertRaises(ValueError):
                run_ci_release_pipeline(state_limit=bad_limit)


class TestRedundantFailoverOrchestrator(unittest.TestCase):
    def test_exact_strictly_beats_fast_gated_and_ungated(self):
        gated = run_failover_orchestration(enforce_audit_gate=True)
        gm = gated["metrics"]
        gr = gated["result"]
        self.assertEqual(gated["slug"], "redundant_failover_orchestrator")
        self.assertEqual(gm["action_count"], 6)
        self.assertEqual(gm["serial_pairs"], 15)
        self.assertEqual(gm["required_hierarchy_pairs"], 5)
        self.assertEqual(gm["fast_pairs"], 10)
        self.assertEqual(gm["exact_pairs"], 9)
        self.assertEqual(gm["pair_savings_vs_fast"], 1)
        self.assertEqual(gm["fast_optional_pairs"], 5)
        self.assertEqual(gm["exact_optional_pairs"], 4)
        self.assertEqual(gm["optional_pair_savings_vs_fast"], 1)
        self.assertEqual(gm["fast_schedules"], 12)
        self.assertEqual(gm["exact_schedules"], 15)
        self.assertEqual(gm["extra_schedules_vs_fast"], 3)
        self.assertAlmostEqual(gm["schedule_gain_pct_vs_fast"], 25.0, places=2)
        self.assertEqual(gm["fast_status"], "verified")
        self.assertEqual(gm["exact_status"], "verified")
        self.assertTrue(gm["exact_certificate_valid"])
        self.assertEqual(gr["selected_health_producers"], ["sync_primary_wal"])
        self.assertEqual(gr["dropped_by_exact"], [["sync_standby_snap", "verify_dr_health"]])

        # Verify causal certificate independently against Plan
        plan = Plan.parse(build_failover_plan_spec(enforce_audit_gate=True))
        exact_closure = frozenset(tuple(e) for e in solve(plan, "exact")["closure"])
        self.assertIsNotNone(certificate(plan, exact_closure))
        self.assertIn(("sync_standby_snap", "switch_dns_cutover"), exact_closure)
        self.assertIn(("revoke_stale_token", "issue_dr_token"), exact_closure)

        # Ungated drops the compliance hierarchy gate and unlocks even more interleavings
        ungated = run_failover_orchestration(enforce_audit_gate=False)
        um = ungated["metrics"]
        ur = ungated["result"]
        self.assertEqual(um["required_hierarchy_pairs"], 3)
        self.assertEqual(um["fast_pairs"], 10)
        self.assertEqual(um["exact_pairs"], 8)
        self.assertEqual(um["pair_savings_vs_fast"], 2)
        self.assertEqual(um["exact_schedules"], 18)
        self.assertAlmostEqual(um["schedule_gain_pct_vs_fast"], 50.0, places=2)
        self.assertEqual(
            ur["dropped_by_exact"],
            [
                ["sync_standby_snap", "switch_dns_cutover"],
                ["sync_standby_snap", "verify_dr_health"],
            ],
        )

    def test_lexicographic_tie_breaking_no_rotation_and_state_limit(self):
        swapped = run_failover_orchestration(
            replica_order=("sync_standby_snap", "sync_primary_wal")
        )
        self.assertEqual(swapped["result"]["selected_health_producers"], ["sync_primary_wal"])
        self.assertEqual(swapped["metrics"]["exact_pairs"], 9)
        self.assertEqual(swapped["metrics"]["exact_schedules"], 15)

        no_rot = run_failover_orchestration(include_credential_rotation=False)
        self.assertEqual(no_rot["metrics"]["action_count"], 4)
        self.assertLess(no_rot["metrics"]["exact_pairs"], no_rot["metrics"]["fast_pairs"])
        self.assertGreater(
            no_rot["metrics"]["exact_schedules"], no_rot["metrics"]["fast_schedules"]
        )

        limited = run_failover_orchestration(state_limit=1)
        self.assertEqual(limited["metrics"]["fast_status"], "state_limit")
        self.assertEqual(limited["metrics"]["exact_status"], "state_limit")
        self.assertIsNone(limited["metrics"]["exact_schedules"])
        self.assertIsNone(limited["metrics"]["extra_schedules_vs_fast"])

    def test_invalid_failover_arguments_rejected(self):
        for bad_order in (
            "ab",
            ["only_one"],
            ["a", "b", "c"],
            ["dup", "dup"],
            ["", "valid"],
            ["verify_dr_health", "sync_b"],
        ):
            with self.subTest(replica_order=bad_order), self.assertRaises(ValueError):
                run_failover_orchestration(replica_order=bad_order)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            run_failover_orchestration(include_credential_rotation=1)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            run_failover_orchestration(enforce_audit_gate="true")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            run_failover_orchestration(state_limit=0)


class TestRunbookConcurrencyAuditor(unittest.TestCase):
    def test_default_migration_audit_suite_catches_all_hazard_classes(self):
        out = run_migration_audit_suite()
        self.assertEqual(out["slug"], "runbook_concurrency_auditor")
        m = out["metrics"]
        self.assertEqual(m["action_count"], 6)
        self.assertEqual(m["proposals_audited"], 5)
        self.assertEqual(m["unsafe_hazards_caught"], 2)
        self.assertEqual(m["precondition_hazards_caught"], 1)
        self.assertEqual(m["goal_clobber_hazards_caught"], 1)
        self.assertEqual(m["hierarchy_violations_caught"], 1)
        self.assertEqual(m["structural_errors_caught"], 1)
        self.assertEqual(m["overconstrained_proposals_flagged"], 1)
        self.assertEqual(m["verified_repairs_synthesized"], 3)

        plan = Plan.parse(build_migration_playbook_spec())
        by_name = {rep["proposal"]: rep for rep in out["result"]["reports"]}

        # 1. Precondition violation (lease deletion race) verified by independent simulator
        lease = by_name["unsafe_lease_race"]
        self.assertEqual(lease["verdict"], "unsafe_repaired")
        self.assertEqual(lease["hazard_type"], "precondition_violation")
        self.assertEqual(lease["failed_at"], "cutover_and_verify")
        self.assertEqual(lease["missing_facts"], ["write_lease"])
        self.assertEqual(lease["repair"]["status"], "verified")
        self.assertEqual(lease["repair"]["verified_schedules"], 5)
        self.assertIn(["drain_writers", "reacquire_lease"], lease["repair"]["added_closure_pairs"])
        sim_failed, sim_missing = _simulate_witness(plan, lease["witness"])
        self.assertEqual((sim_failed, sim_missing), ("cutover_and_verify", ["write_lease"]))

        # 2. Final-goal clobber verified by independent simulator
        goal_rep = by_name["unsafe_goal_clobber"]
        self.assertEqual(goal_rep["verdict"], "unsafe_repaired")
        self.assertEqual(goal_rep["hazard_type"], "goal_clobbered")
        self.assertIsNone(goal_rep["failed_at"])
        self.assertEqual(goal_rep["missing_facts"], ["metrics_healthy"])
        self.assertEqual(goal_rep["repair"]["status"], "verified")
        self.assertIn(
            ["purge_stale_cache", "cutover_and_verify"],
            goal_rep["repair"]["added_closure_pairs"],
        )
        sim_failed, sim_missing = _simulate_witness(plan, goal_rep["witness"])
        self.assertEqual((sim_failed, sim_missing), (None, ["metrics_healthy"]))

        # 3. Overconstrained serial trace
        serial = by_name["overconstrained_serial"]
        self.assertEqual(serial["verdict"], "safe_overconstrained")
        self.assertTrue(serial["verified"])
        self.assertEqual(serial["pair_delta_vs_reference"], 3)
        self.assertEqual(serial["additional_schedules_available"], 4)
        self.assertEqual(serial["critical_path_reduction_available"], 2)

        # 4. Hierarchy violation caught and repaired
        hier = by_name["hierarchy_violation"]
        self.assertEqual(hier["verdict"], "hierarchy_violation")
        self.assertIn(["backup_db", "drain_writers"], hier["missing_required_edges"])
        self.assertEqual(hier["repair"]["status"], "verified")

        # 5. Reversed edge caught structurally
        rev = by_name["reversed_dependency"]
        self.assertEqual(rev["verdict"], "structural_error")
        self.assertEqual(rev["error_kind"], "reversed_edge")
        self.assertEqual(rev["reversed_edges"], [["cutover_and_verify", "run_ddl"]])

    def test_transitive_closure_unclosed_cover_edges_and_cycles_and_limits(self):
        spec = build_migration_playbook_spec()
        plan = Plan.parse(spec)
        exact_res = solve(plan, "exact")
        # Extract ONLY cover edges (omitting transitive edge backup_db -> cutover_and_verify!)
        cover_edges = [(e["before"], e["after"]) for e in exact_res["edges"]]
        self.assertNotIn(("backup_db", "cutover_and_verify"), cover_edges)
        self.assertIn(("backup_db", "cutover_and_verify"), plan.required)

        # Unclosed cover edges must transitively satisfy plan.required and verify as safe_lean!
        lean = audit_and_repair_proposal(spec, cover_edges, proposal_name="cover_only")
        self.assertEqual(lean["verdict"], "safe_lean")
        self.assertTrue(lean["verified"])
        self.assertFalse(lean["is_overconstrained"])
        self.assertEqual(lean["pair_delta_vs_reference"], 0)
        self.assertEqual(lean["verified_schedules"], 5)

        # 3-node cycle must be caught cleanly
        three_cycle = audit_and_repair_proposal(
            spec,
            [
                ("drain_writers", "run_ddl"),
                ("run_ddl", "reacquire_lease"),
                ("reacquire_lease", "drain_writers"),
            ],
            proposal_name="three_cycle",
        )
        self.assertEqual(three_cycle["verdict"], "structural_error")
        self.assertEqual(three_cycle["error_kind"], "cycle")

        # Self-loop must be caught as cycle
        self_loop = audit_and_repair_proposal(spec, [("run_ddl", "run_ddl")])
        self.assertEqual(self_loop["verdict"], "structural_error")
        self.assertEqual(self_loop["error_kind"], "cycle")

        # Unknown action ID must be caught structurally
        unknown = audit_and_repair_proposal(spec, [("backup_db", "nonexistent_action")])
        self.assertEqual(unknown["verdict"], "structural_error")
        self.assertEqual(unknown["error_kind"], "unknown_action")
        self.assertEqual(unknown["unknown_actions"], ["nonexistent_action"])

        # State-limit and action-limit bounds must never report verified=True
        bounded_state = audit_and_repair_proposal(spec, cover_edges, state_limit=1)
        self.assertEqual(bounded_state["verdict"], "bounded_state_limit")
        self.assertFalse(bounded_state["verified"])

        many_spec = flat([{"id": f"a{i}"} for i in range(13)])
        bounded_actions = audit_and_repair_proposal(many_spec, [])
        self.assertEqual(bounded_actions["verdict"], "bounded_action_limit")
        self.assertFalse(bounded_actions["verified"])

        # Explicit exact repair on >6 actions cleanly reports skipped
        seven_spec = flat(
            [{"id": f"s{i}"} for i in range(7)],
            before=[["s0", "s1"]],
        )
        skipped_repair = audit_and_repair_proposal(
            seven_spec, [], repair_method="exact"
        )
        self.assertEqual(skipped_repair["verdict"], "hierarchy_violation")
        self.assertEqual(skipped_repair["repair"]["status"], "skipped")
        self.assertEqual(skipped_repair["repair"]["action_limit"], 6)

    def test_invalid_auditor_inputs_and_input_non_mutation(self):
        spec = build_migration_playbook_spec()
        spec_before = copy.deepcopy(spec)
        edges = [("backup_db", "run_ddl")]
        edges_before = list(edges)
        _ = audit_and_repair_proposal(spec, edges)
        self.assertEqual(spec, spec_before)
        self.assertEqual(edges, edges_before)

        for bad_edges in ("ab", [("only_one",)], [("", "run_ddl")], [("backup_db", "  ")]):
            with self.subTest(proposed_edges=bad_edges), self.assertRaises(ValueError):
                audit_and_repair_proposal(spec, bad_edges)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            audit_and_repair_proposal(spec, [], proposal_name="  ")
        with self.assertRaises(ValueError):
            audit_and_repair_proposal(spec, [], repair_method="invalid")
        with self.assertRaises(ValueError):
            audit_and_repair_proposal(spec, [], state_limit=True)


class TestDeterminismCliAndBenchmarks(unittest.TestCase):
    def test_repeatability_and_no_state_leakage(self):
        first = run_all_use_cases()
        mutated = copy.deepcopy(first)
        mutated["use_cases"][0]["metrics"]["verified_schedules"] = -999
        mutated["use_cases"][0]["result"]["execution_waves"].clear()
        second = run_all_use_cases()
        self.assertEqual(first, second)

    def test_use_cases_cli_json_and_text(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = use_cases_main(["--json"])
        self.assertEqual(code, 0)
        payload = json.loads(buf.getvalue())
        slugs = [entry["slug"] for entry in payload["use_cases"]]
        self.assertEqual(
            slugs,
            [
                "ci_release_pipeline",
                "redundant_failover_orchestrator",
                "runbook_concurrency_auditor",
            ],
        )

        buf_single = io.StringIO()
        with redirect_stdout(buf_single):
            code_single = use_cases_main(["--case", "redundant_failover_orchestrator", "--json"])
        self.assertEqual(code_single, 0)
        single = json.loads(buf_single.getvalue())
        self.assertEqual(len(single["use_cases"]), 1)
        self.assertEqual(single["use_cases"][0]["slug"], "redundant_failover_orchestrator")

        buf_text = io.StringIO()
        with redirect_stdout(buf_text):
            code_text = use_cases_main([])
        self.assertEqual(code_text, 0)
        for slug in slugs:
            self.assertIn(slug, buf_text.getvalue())

    def test_benchmarks_schema_timings_baseline_and_determinism(self):
        self.assertEqual(percentile([4.0], 95.0), 4.0)
        self.assertAlmostEqual(percentile([1.0, 2.0, 3.0, 4.0], 50.0), 2.5, places=6)
        with self.assertRaises(ValueError):
            percentile([], 50.0)
        with self.assertRaises(ValueError):
            percentile([1.0], 101.0)

        # Verify static-supply baseline genuinely misses both deletion hazards while catching static errors
        spec = build_migration_playbook_spec()
        plan = Plan.parse(spec)
        req = sorted(plan.required)
        lease_edges = req + [
            ("run_ddl", "reacquire_lease"),
            ("reacquire_lease", "cutover_and_verify"),
            ("run_ddl", "purge_stale_cache"),
            ("purge_stale_cache", "cutover_and_verify"),
        ]
        self.assertTrue(_static_supply_baseline(plan, lease_edges)["passed"])
        self.assertFalse(_static_supply_baseline(plan, [])["passed"])
        self.assertFalse(
            _static_supply_baseline(plan, [("run_ddl", "backup_db")])["passed"]
        )

        # CLI --json test + determinism of quality_metrics across repeated seeded runs
        buf1 = io.StringIO()
        with redirect_stdout(buf1):
            code1 = bench_main(["--json", "--runs", "3", "--seed", "19"])
        self.assertEqual(code1, 0)
        b1 = json.loads(buf1.getvalue())

        b2 = run_benchmarks(runs=3, seed=19)
        self.assertEqual(b1["runs"], 3)
        self.assertEqual(b1["seed"], 19)
        self.assertEqual(len(b1["benchmarks"]), 3)
        self.assertEqual(
            [e["slug"] for e in b1["benchmarks"]],
            [
                "ci_release_pipeline",
                "redundant_failover_orchestrator",
                "runbook_concurrency_auditor",
            ],
        )
        for e1, e2 in zip(b1["benchmarks"], b2["benchmarks"], strict=True):
            self.assertGreater(e1["mean_ms"], 0.0)
            self.assertGreater(e1["p50_ms"], 0.0)
            self.assertGreaterEqual(e1["p95_ms"], e1["p50_ms"])
            self.assertTrue(math.isfinite(e1["ops_per_sec"]) and e1["ops_per_sec"] > 0.0)
            self.assertTrue(math.isfinite(e1["peak_memory_kb"]) and e1["peak_memory_kb"] > 0.0)
            self.assertEqual(e1["quality_metrics"], e2["quality_metrics"])

        # Human-readable benchmark output and invalid --runs handling
        buf_txt = io.StringIO()
        with redirect_stdout(buf_txt):
            self.assertEqual(bench_main(["--runs", "1", "--seed", "5"]), 0)
        self.assertIn("ci_release_pipeline", buf_txt.getvalue())

        err_buf = io.StringIO()
        with redirect_stderr(err_buf), self.assertRaises(SystemExit) as ctx:
            bench_main(["--runs", "0"])
        self.assertNotEqual(ctx.exception.code, 0)


if __name__ == "__main__":
    unittest.main()
