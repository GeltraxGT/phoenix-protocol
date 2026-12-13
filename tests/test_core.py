"""Unit tests for the Phoenix Protocol core simulation (slice A)."""

import json
import unittest

from phoenix import POLICIES, SCENARIOS, Scenario, run_simulation, run_trace
from phoenix.core import FAILURE_THRESHOLD

REQUIRED_KEYS = {
    "policy", "scenario", "seed", "availability", "served", "demand",
    "error_rate", "mean_rot", "peak_rot", "final_mean_rot",
    "downtime_replica_ticks", "restarts", "burns", "warmup_loss",
    "ash_bytes", "discarded_bytes",
}


class TestContractShape(unittest.TestCase):
    def test_policies_exact(self):
        self.assertEqual(POLICIES, ("never", "rolling", "phoenix"))

    def test_scenario_keys_exact(self):
        self.assertEqual(
            set(SCENARIOS),
            {"clean", "slow_rot", "fast_rot", "bursty", "poisoned_ash"})

    def test_scenario_fields(self):
        for key, scenario in SCENARIOS.items():
            self.assertEqual(scenario.name, key)
            self.assertGreater(scenario.ticks, 0)
            self.assertGreater(scenario.replicas, 0)
            self.assertGreater(scenario.demand_per_tick, 0)
            self.assertGreaterEqual(scenario.rot_rate, 0)
            self.assertTrue(0.0 <= scenario.burst_prob <= 1.0)
            self.assertTrue(0.0 <= scenario.ash_poison_prob <= 1.0)

    def test_clean_rot_near_zero_and_poisoned_ash_poisoned(self):
        self.assertLess(SCENARIOS["clean"].rot_rate, 0.0001)
        self.assertGreater(SCENARIOS["poisoned_ash"].ash_poison_prob, 0.0)
        self.assertGreater(SCENARIOS["bursty"].burst_prob, 0.0)

    def test_result_keys_and_json_serialisable(self):
        for policy in POLICIES:
            result = run_simulation(policy, "slow_rot")
            self.assertTrue(REQUIRED_KEYS <= set(result), policy)
            self.assertEqual(result["policy"], policy)
            self.assertEqual(result["scenario"], "slow_rot")
            self.assertEqual(result["seed"], 42)
            json.dumps(result)  # must not raise

    def test_scenario_object_accepted(self):
        custom = Scenario(name="custom", ticks=50, replicas=3,
                          demand_per_tick=30.0, rot_rate=0.01)
        result = run_simulation("never", custom, seed=7, cycle=10)
        self.assertEqual(result["scenario"], "custom")
        self.assertEqual(result["seed"], 7)


class TestValidation(unittest.TestCase):
    def test_unknown_policy_raises(self):
        with self.assertRaises(ValueError):
            run_simulation("sometimes", "clean")
        with self.assertRaises(ValueError):
            run_trace("sometimes", "clean")

    def test_unknown_scenario_raises(self):
        with self.assertRaises(ValueError):
            run_simulation("never", "apocalypse")
        with self.assertRaises(ValueError):
            run_trace("never", "apocalypse")

    def test_wrong_scenario_type_raises(self):
        with self.assertRaises(ValueError):
            run_simulation("never", 42)

    def test_bad_cycle_raises(self):
        for cycle in (0, -5):
            with self.assertRaises(ValueError):
                run_simulation("phoenix", "clean", cycle=cycle)

    def test_bad_scenario_fields_raise(self):
        with self.assertRaises(ValueError):
            Scenario(name="x", ticks=0)
        with self.assertRaises(ValueError):
            Scenario(name="x", ash_poison_prob=1.5)


class TestDeterminism(unittest.TestCase):
    def test_same_seed_same_result(self):
        for policy in POLICIES:
            first = run_simulation(policy, "bursty", seed=123)
            second = run_simulation(policy, "bursty", seed=123)
            self.assertEqual(first, second, policy)

    def test_same_seed_same_trace(self):
        self.assertEqual(run_trace("phoenix", "poisoned_ash", seed=9),
                         run_trace("phoenix", "poisoned_ash", seed=9))

    def test_different_seed_differs(self):
        self.assertNotEqual(run_simulation("never", "bursty", seed=1),
                            run_simulation("never", "bursty", seed=2))

    def test_identical_demand_trace_across_policies(self):
        demands = [run_simulation(policy, "fast_rot", seed=5)["demand"]
                   for policy in POLICIES]
        self.assertEqual(demands[0], demands[1])
        self.assertEqual(demands[1], demands[2])
        trace_demands = {
            policy: [row["demand"]
                     for row in run_trace(policy, "fast_rot", seed=5)]
            for policy in POLICIES
        }
        self.assertEqual(trace_demands["never"], trace_demands["rolling"])
        self.assertEqual(trace_demands["rolling"], trace_demands["phoenix"])


class TestPolicyBehaviour(unittest.TestCase):
    def test_never_has_no_restarts_or_burns(self):
        for scenario in SCENARIOS:
            result = run_simulation("never", scenario)
            self.assertEqual(result["restarts"], 0, scenario)
            self.assertEqual(result["burns"], 0, scenario)
            self.assertEqual(result["warmup_loss"], 0, scenario)
            self.assertEqual(result["discarded_bytes"], 0, scenario)

    def test_clean_phoenix_pays_downtime_and_warmup(self):
        never = run_simulation("never", "clean")
        phoenix = run_simulation("phoenix", "clean")
        self.assertGreater(phoenix["burns"], 0)
        self.assertGreater(phoenix["downtime_replica_ticks"],
                           never["downtime_replica_ticks"])
        self.assertGreater(phoenix["warmup_loss"], 0)
        # Nothing to clean, so the burn is pure waste.
        self.assertLess(phoenix["availability"], never["availability"])

    def test_fast_rot_never_degrades(self):
        clean = run_simulation("never", "clean")
        fast = run_simulation("never", "fast_rot")
        self.assertLess(fast["availability"], clean["availability"] - 0.2)
        self.assertGreater(fast["final_mean_rot"], 0.5)
        # Replicas cross the failure threshold and are lost.
        self.assertGreaterEqual(fast["peak_rot"], FAILURE_THRESHOLD)
        self.assertGreater(fast["downtime_replica_ticks"], 0)
        trace = run_trace("never", "fast_rot")
        self.assertLess(trace[-1]["alive_replicas"],
                        SCENARIOS["fast_rot"].replicas)

    def test_phoenix_wins_fast_rot(self):
        never = run_simulation("never", "fast_rot")
        rolling = run_simulation("rolling", "fast_rot")
        phoenix = run_simulation("phoenix", "fast_rot")
        self.assertGreater(phoenix["availability"], rolling["availability"])
        self.assertGreater(rolling["availability"], never["availability"])

    def test_phoenix_resets_rot(self):
        trace = run_trace("phoenix", "fast_rot")
        rebirth = [row for row in trace if row["phase"] == "rebirth"]
        self.assertTrue(rebirth)
        for row in rebirth:
            self.assertEqual(row["mean_rot"], 0.0)
            self.assertEqual(row["alive_replicas"], 0)
            self.assertEqual(row["availability"], 0.0)
        phoenix = run_simulation("phoenix", "fast_rot")
        never = run_simulation("never", "fast_rot")
        self.assertLess(phoenix["mean_rot"], never["mean_rot"])
        self.assertLess(phoenix["peak_rot"], never["peak_rot"])

    def test_phoenix_ash_small_discarded_large(self):
        phoenix = run_simulation("phoenix", "slow_rot")
        self.assertGreater(phoenix["ash_bytes"], 0)
        self.assertGreater(phoenix["discarded_bytes"],
                           1000 * phoenix["ash_bytes"])

    def test_poisoned_ash_rebirth_not_fully_clean(self):
        # Over several seeds, some rebirths must start with rot > 0,
        # and phoenix must do worse than in an identical unpoisoned
        # world.
        poisoned = SCENARIOS["poisoned_ash"]
        clean_ash = Scenario(
            name="poisoned_ash", ticks=poisoned.ticks,
            replicas=poisoned.replicas,
            demand_per_tick=poisoned.demand_per_tick,
            rot_rate=poisoned.rot_rate, ash_poison_prob=0.0)
        saw_poisoned_rebirth = False
        for seed in range(10):
            trace = run_trace("phoenix", "poisoned_ash", seed=seed)
            if any(row["mean_rot"] > 0 for row in trace
                   if row["phase"] == "rebirth"):
                saw_poisoned_rebirth = True
        self.assertTrue(saw_poisoned_rebirth)
        poisoned_avail = sum(
            run_simulation("phoenix", "poisoned_ash", seed=s)["availability"]
            for s in range(10)) / 10
        clean_avail = sum(
            run_simulation("phoenix", clean_ash, seed=s)["availability"]
            for s in range(10)) / 10
        self.assertLess(poisoned_avail, clean_avail)

    def test_rolling_partial_clear(self):
        rolling = run_simulation("rolling", "fast_rot")
        never = run_simulation("never", "fast_rot")
        phoenix = run_simulation("phoenix", "fast_rot")
        self.assertGreater(rolling["restarts"], 0)
        self.assertEqual(rolling["burns"], 0)
        # Partial clear: cleaner than never, dirtier than phoenix.
        self.assertLess(rolling["mean_rot"], never["mean_rot"])
        self.assertGreater(rolling["mean_rot"], phoenix["mean_rot"])
        # Warm caches survive: no warmup penalty, small downtime.
        self.assertEqual(rolling["warmup_loss"], 0)
        self.assertLess(rolling["downtime_replica_ticks"],
                        run_simulation("phoenix", "fast_rot")
                        ["downtime_replica_ticks"] + rolling["restarts"] * 2)
        # A restart visibly drops mean rot but not to zero.
        trace = run_trace("rolling", "fast_rot")
        drops = [
            (trace[i - 1]["mean_rot"], trace[i]["mean_rot"])
            for i in range(1, len(trace))
            if trace[i]["restarts"] > trace[i - 1]["restarts"]
        ]
        self.assertTrue(drops)
        for before, after in drops:
            self.assertLess(after, before)
            self.assertGreater(after, 0)

    def test_shorter_cycle_burns_more(self):
        frequent = run_simulation("phoenix", "clean", cycle=60)
        rare = run_simulation("phoenix", "clean", cycle=240)
        self.assertGreater(frequent["burns"], rare["burns"])
        self.assertLess(frequent["availability"], rare["availability"])


class TestMetricsInRange(unittest.TestCase):
    def test_all_scenarios_all_policies(self):
        for scenario in SCENARIOS:
            for policy in POLICIES:
                result = run_simulation(policy, scenario, seed=3)
                label = f"{policy}/{scenario}"
                self.assertTrue(0.0 <= result["availability"] <= 1.0, label)
                self.assertTrue(0.0 <= result["error_rate"] <= 1.0, label)
                self.assertAlmostEqual(
                    result["availability"] + result["error_rate"], 1.0,
                    places=5, msg=label)
                self.assertTrue(0.0 <= result["mean_rot"] <= 1.0, label)
                self.assertTrue(0.0 <= result["peak_rot"] <= 1.0, label)
                self.assertTrue(
                    0.0 <= result["final_mean_rot"] <= 1.0, label)
                self.assertGreaterEqual(result["served"], 0, label)
                self.assertLessEqual(result["served"], result["demand"],
                                     label)
                self.assertGreaterEqual(
                    result["downtime_replica_ticks"], 0, label)
                self.assertGreaterEqual(result["warmup_loss"], 0, label)
                self.assertGreaterEqual(result["ash_bytes"], 0, label)
                self.assertGreaterEqual(result["discarded_bytes"], 0, label)


class TestTraceShape(unittest.TestCase):
    def test_trace_rows(self):
        for policy in POLICIES:
            trace = run_trace(policy, "slow_rot")
            self.assertEqual(len(trace), SCENARIOS["slow_rot"].ticks, policy)
            for i, row in enumerate(trace):
                self.assertEqual(row["tick"], i, policy)
                for key in ("mean_rot", "availability", "alive_replicas",
                            "phase"):
                    self.assertIn(key, row, policy)
                self.assertTrue(0.0 <= row["mean_rot"] <= 1.0, policy)
                self.assertTrue(0.0 <= row["availability"] <= 1.0, policy)
                self.assertTrue(
                    0 <= row["alive_replicas"]
                    <= SCENARIOS["slow_rot"].replicas, policy)
                self.assertIn(
                    row["phase"],
                    {"serving", "burning", "rebirth", "warmup"}, policy)
            json.dumps(trace)

    def test_phoenix_trace_has_burn_cycle_phases(self):
        phases = [row["phase"] for row in run_trace("phoenix", "clean")]
        for phase in ("serving", "burning", "rebirth", "warmup"):
            self.assertIn(phase, phases)
        # First burn starts exactly at the default cycle.
        self.assertEqual(phases.index("burning"), 120)

    def test_never_trace_always_serving(self):
        phases = {row["phase"] for row in run_trace("never", "fast_rot")}
        self.assertEqual(phases, {"serving"})

    def test_trace_final_rot_matches_summary(self):
        trace = run_trace("rolling", "bursty", seed=11)
        summary = run_simulation("rolling", "bursty", seed=11)
        self.assertAlmostEqual(trace[-1]["mean_rot"],
                               summary["final_mean_rot"], places=6)


if __name__ == "__main__":
    unittest.main()
