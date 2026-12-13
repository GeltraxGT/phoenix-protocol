"""Tests for Slice B: SPEC.md, bench/bench.py, bin/phoenix.

Refusal paths are tested deterministically by copying bin/ + bench/
into a temp directory with NO phoenix core: the harness and CLI must
exit 2 and must not create or modify results.json.

Table/averaging shape is tested against a minimal fake core fixture
(known arithmetic), and -- when the real core (Slice A) is present in
the repo -- against the real core as well. No fabricated results are
ever written into the repository: all bench output in tests goes to
temp directories.
"""

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLI = os.path.join(REPO_ROOT, "bin", "phoenix")
BENCH = os.path.join(REPO_ROOT, "bench", "bench.py")
SPEC = os.path.join(REPO_ROOT, "SPEC.md")


def run(argv, cwd=None):
    return subprocess.run(
        argv, cwd=cwd, capture_output=True, text=True, timeout=120)


def core_present():
    return os.path.isfile(os.path.join(REPO_ROOT, "phoenix", "core.py"))


FAKE_CORE = '''
POLICIES = ("never", "rolling", "phoenix")
SCENARIOS = {"clean": object(), "slow_rot": object(),
             "fast_rot": object(), "bursty": object(),
             "poisoned_ash": object()}

def run_simulation(policy, scenario, seed=42, cycle=120):
    if policy not in POLICIES:
        raise ValueError("unknown policy %r" % (policy,))
    if scenario not in SCENARIOS:
        raise ValueError("unknown scenario %r" % (scenario,))
    # availability encodes the seed so averaging is checkable:
    # seeds 42,43 -> mean availability 0.425
    return {
        "policy": policy, "scenario": scenario, "seed": seed,
        "availability": seed / 100.0, "served": seed, "demand": 100,
        "error_rate": 0.01, "mean_rot": 0.2, "peak_rot": 0.5,
        "final_mean_rot": 0.1, "downtime_replica_ticks": 10,
        "restarts": 1, "burns": 2, "warmup_loss": 3,
        "ash_bytes": 128, "discarded_bytes": 65536,
    }

def run_trace(policy, scenario, seed=42, cycle=120):
    if policy not in POLICIES:
        raise ValueError("unknown policy %r" % (policy,))
    return [{"tick": 0, "mean_rot": 0.0, "availability": 1.0,
             "alive_replicas": 4, "phase": "serving"}]
'''


class Sandbox:
    """Temp copy of bin/ + bench/, optionally with a fake core."""

    def __init__(self, with_fake_core=False):
        self.dir = tempfile.mkdtemp(prefix="phoenix-slice-b-")
        os.makedirs(os.path.join(self.dir, "bin"))
        os.makedirs(os.path.join(self.dir, "bench"))
        shutil.copy(CLI, os.path.join(self.dir, "bin", "phoenix"))
        shutil.copy(BENCH, os.path.join(self.dir, "bench", "bench.py"))
        self.cli = os.path.join(self.dir, "bin", "phoenix")
        self.bench = os.path.join(self.dir, "bench", "bench.py")
        self.results = os.path.join(self.dir, "bench", "results.json")
        if with_fake_core:
            pkg = os.path.join(self.dir, "phoenix")
            os.makedirs(pkg)
            with open(os.path.join(pkg, "__init__.py"), "w") as fh:
                fh.write("from .core import POLICIES, SCENARIOS, "
                         "run_simulation, run_trace\n")
            with open(os.path.join(pkg, "core.py"), "w") as fh:
                fh.write(FAKE_CORE)

    def cleanup(self):
        shutil.rmtree(self.dir, ignore_errors=True)


class TestSpec(unittest.TestCase):
    def test_spec_exists_and_disclaims_ietf(self):
        with open(SPEC, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("not an IETF document", text)

    def test_spec_required_sections(self):
        with open(SPEC, encoding="utf-8") as fh:
            text = fh.read().lower()
        for needle in ("ash", "must die", "burn schedule", "rebirth",
                       "warmup", "poisoned ash", "failure modes",
                       "denial of service", "ash tampering", "rot hiding",
                       "thundering herd", "measurement", "honest limits"):
            self.assertIn(needle, text, needle)


class TestCliUsage(unittest.TestCase):
    def test_no_subcommand_is_usage_error(self):
        proc = run([sys.executable, CLI])
        self.assertEqual(proc.returncode, 2, proc.stderr)

    def test_unknown_subcommand_is_usage_error(self):
        proc = run([sys.executable, CLI, "explode"])
        self.assertEqual(proc.returncode, 2, proc.stderr)

    def test_help_succeeds(self):
        proc = run([sys.executable, CLI, "--help"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for word in ("demo", "bench", "sim"):
            self.assertIn(word, proc.stdout)

    def test_bad_seed_type_is_usage_error(self):
        proc = run([sys.executable, CLI, "sim", "--seed", "banana"])
        self.assertEqual(proc.returncode, 2, proc.stderr)

    def test_nonpositive_cycle_is_usage_error(self):
        proc = run([sys.executable, CLI, "sim", "--cycle", "0"])
        self.assertEqual(proc.returncode, 2, proc.stderr)

    def test_cli_is_executable(self):
        mode = os.stat(CLI).st_mode
        self.assertTrue(mode & stat.S_IXUSR, "bin/phoenix lacks +x")


class TestMissingCoreRefusal(unittest.TestCase):
    """Without a core, bench/CLI refuse (exit 2) and fabricate nothing."""

    def setUp(self):
        self.box = Sandbox(with_fake_core=False)

    def tearDown(self):
        self.box.cleanup()

    def test_bench_refuses_and_writes_nothing(self):
        proc = run([sys.executable, self.box.bench], cwd=self.box.dir)
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertIn("refusing to fabricate", proc.stderr)
        self.assertFalse(os.path.exists(self.box.results))

    def test_bench_refusal_preserves_existing_results(self):
        with open(self.box.results, "w") as fh:
            fh.write('{"sentinel": true}\n')
        proc = run([sys.executable, self.box.bench], cwd=self.box.dir)
        self.assertEqual(proc.returncode, 2, proc.stderr)
        with open(self.box.results) as fh:
            self.assertEqual(json.load(fh), {"sentinel": True})

    def test_cli_bench_refuses(self):
        proc = run([sys.executable, self.box.cli, "bench"], cwd=self.box.dir)
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertFalse(os.path.exists(self.box.results))

    def test_cli_demo_refuses(self):
        proc = run([sys.executable, self.box.cli, "demo"], cwd=self.box.dir)
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertIn("missing", proc.stderr)

    def test_cli_sim_refuses(self):
        proc = run([sys.executable, self.box.cli, "sim",
                    "--policy", "phoenix", "--scenario", "fast_rot"],
                   cwd=self.box.dir)
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)


class TestWithCoreFixture(unittest.TestCase):
    """Shape/averaging/exit-code behaviour with a known-arithmetic core."""

    def setUp(self):
        self.box = Sandbox(with_fake_core=True)

    def tearDown(self):
        self.box.cleanup()

    def test_bench_table_and_results_shape(self):
        proc = run([sys.executable, self.box.bench,
                    "--seeds", "42,43"], cwd=self.box.dir)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        # Table: header + 5 scenarios x 3 policies.
        for scenario in ("clean", "slow_rot", "fast_rot", "bursty",
                         "poisoned_ash"):
            self.assertIn(scenario, proc.stdout)
        rows = [line for line in proc.stdout.splitlines()
                if line.split()[:1] in (["clean"], ["slow_rot"],
                                        ["fast_rot"], ["bursty"],
                                        ["poisoned_ash"])]
        self.assertEqual(len(rows), 15, proc.stdout)
        with open(self.box.results) as fh:
            report = json.load(fh)
        self.assertEqual(report["seeds"], [42, 43])
        self.assertEqual(report["cycle"], 120)
        self.assertEqual(sorted(report["scenarios"]),
                         ["bursty", "clean", "fast_rot", "poisoned_ash",
                          "slow_rot"])
        cell = report["results"]["fast_rot"]["phoenix"]
        self.assertEqual(cell["runs"], 2)
        self.assertAlmostEqual(cell["availability"], 0.425)
        self.assertAlmostEqual(cell["ash_bytes"], 128.0)

    def test_bench_default_seeds_at_least_five(self):
        proc = run([sys.executable, self.box.bench, "--no-write"],
                   cwd=self.box.dir)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("42,43,44,45,46", proc.stdout)

    def test_bench_bad_seeds_is_usage_error(self):
        proc = run([sys.executable, self.box.bench, "--seeds", "x,y"],
                   cwd=self.box.dir)
        self.assertEqual(proc.returncode, 2, proc.stderr)

    def test_cli_bench_delegates(self):
        proc = run([sys.executable, self.box.cli, "bench",
                    "--seeds", "42", "--no-write"], cwd=self.box.dir)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("fast_rot", proc.stdout)

    def test_cli_demo(self):
        proc = run([sys.executable, self.box.cli, "demo"], cwd=self.box.dir)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        for policy in ("never", "rolling", "phoenix"):
            self.assertIn(policy, proc.stdout)

    def test_cli_sim_json(self):
        proc = run([sys.executable, self.box.cli, "sim",
                    "--policy", "rolling", "--scenario", "bursty",
                    "--seed", "7", "--cycle", "60"], cwd=self.box.dir)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = json.loads(proc.stdout)
        self.assertEqual(result["policy"], "rolling")
        self.assertEqual(result["scenario"], "bursty")
        self.assertEqual(result["seed"], 7)

    def test_cli_sim_unknown_policy_is_usage_error(self):
        proc = run([sys.executable, self.box.cli, "sim",
                    "--policy", "explode"], cwd=self.box.dir)
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)

    def test_cli_sim_unknown_scenario_is_usage_error(self):
        proc = run([sys.executable, self.box.cli, "sim",
                    "--scenario", "explode"], cwd=self.box.dir)
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)

    def test_cli_sim_trace(self):
        proc = run([sys.executable, self.box.cli, "sim", "--trace"],
                   cwd=self.box.dir)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        trace = json.loads(proc.stdout)
        self.assertEqual(trace[0]["phase"], "serving")


@unittest.skipUnless(core_present(),
                     "real core (Slice A) not present in this checkout")
class TestWithRealCore(unittest.TestCase):
    def test_cli_sim_real_core(self):
        proc = run([sys.executable, CLI, "sim",
                    "--policy", "phoenix", "--scenario", "fast_rot",
                    "--seed", "42", "--cycle", "120"], cwd=REPO_ROOT)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        result = json.loads(proc.stdout)
        for key in ("policy", "scenario", "seed", "availability",
                    "error_rate", "mean_rot", "downtime_replica_ticks",
                    "restarts", "burns", "warmup_loss", "ash_bytes",
                    "discarded_bytes"):
            self.assertIn(key, result)
        self.assertGreaterEqual(result["availability"], 0.0)
        self.assertLessEqual(result["availability"], 1.0)

    def test_cli_demo_real_core(self):
        proc = run([sys.executable, CLI, "demo"], cwd=REPO_ROOT)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_bench_real_core_writes_to_temp_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "results.json")
            proc = run([sys.executable, BENCH, "--out", out], cwd=REPO_ROOT)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            with open(out) as fh:
                report = json.load(fh)
            self.assertGreaterEqual(len(report["seeds"]), 5)
            self.assertEqual(len(report["scenarios"]), 5)
            self.assertEqual(len(report["policies"]), 3)


if __name__ == "__main__":
    unittest.main()
