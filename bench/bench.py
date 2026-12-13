#!/usr/bin/env python3
"""Benchmark harness for the Phoenix Protocol simulation.

Runs every scenario x policy over several seeds against the real
simulation core (``phoenix.core``, Slice A), averages the metrics,
prints a table, and writes ``bench/results.json``.

Honesty rule (SPEC.md section 10, rule 6): if the core is missing or
does not provide the contracted API, this harness REFUSES to produce
numbers -- it exits 2 and does not create or modify results.json.
Fabricated benchmark numbers are worse than no benchmark numbers.

Exit codes: 0 success, 2 usage error or missing core, 1 failure
(core present but a run failed or returned malformed metrics).

Python standard library only.
"""

import argparse
import json
import os
import sys

# Make the repository root importable whether we are run as
# ``python bench/bench.py``, ``python -m bench.bench``, or via the CLI.
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

DEFAULT_SEEDS = (42, 43, 44, 45, 46)
DEFAULT_CYCLE = 120
DEFAULT_OUT = os.path.join(_REPO_ROOT, "bench", "results.json")

# Metrics averaged across seeds. Names are the contracted
# run_simulation() result keys (see CONTRACT.md).
AVERAGED_METRICS = (
    "availability",
    "served",
    "demand",
    "error_rate",
    "mean_rot",
    "peak_rot",
    "final_mean_rot",
    "downtime_replica_ticks",
    "restarts",
    "burns",
    "warmup_loss",
    "ash_bytes",
    "discarded_bytes",
)

REQUIRED_RESULT_KEYS = ("policy", "scenario", "seed") + AVERAGED_METRICS


class CoreMissingError(RuntimeError):
    """The simulation core is absent or lacks the contracted API."""


class BenchFailureError(RuntimeError):
    """The core is present but a benchmark run failed or was malformed."""


def load_core():
    """Import the simulation core defensively.

    Returns a namespace-like object with POLICIES, SCENARIOS and
    run_simulation. Raises CoreMissingError if the core cannot be
    imported or does not expose the contracted names -- callers must
    refuse rather than fabricate.
    """
    errors = []
    for module_name in ("phoenix.core", "phoenix"):
        try:
            module = __import__(module_name, fromlist=["core"])
        except Exception as exc:  # ImportError and anything the core raises
            errors.append("%s: %s" % (module_name, exc))
            continue
        missing = [name for name in ("POLICIES", "SCENARIOS", "run_simulation")
                   if not hasattr(module, name)]
        if missing:
            errors.append("%s lacks %s" % (module_name, ", ".join(missing)))
            continue
        return module
    raise CoreMissingError(
        "simulation core (phoenix/core.py) is missing or incomplete; "
        "refusing to fabricate benchmark results. Import errors: "
        + "; ".join(errors)
    )


def _validate_result(result, policy, scenario, seed):
    if not isinstance(result, dict):
        raise BenchFailureError(
            "run_simulation(%r, %r, seed=%r) returned %s, expected dict"
            % (policy, scenario, seed, type(result).__name__))
    missing = [key for key in REQUIRED_RESULT_KEYS if key not in result]
    if missing:
        raise BenchFailureError(
            "run_simulation(%r, %r, seed=%r) result is missing keys: %s"
            % (policy, scenario, seed, ", ".join(missing)))
    for key in AVERAGED_METRICS:
        value = result[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise BenchFailureError(
                "run_simulation(%r, %r, seed=%r)[%r] is %r, expected a number"
                % (policy, scenario, seed, key, value))


def run_bench(core=None, seeds=DEFAULT_SEEDS, cycle=DEFAULT_CYCLE):
    """Run all scenarios x policies over seeds; return averaged results.

    Raises CoreMissingError if no core is available and none is given,
    BenchFailureError if a run fails or returns malformed metrics.
    Nothing is written to disk here.
    """
    if core is None:
        core = load_core()
    seeds = tuple(seeds)
    if not seeds:
        raise BenchFailureError("at least one seed is required")
    policies = list(core.POLICIES)
    scenarios = list(core.SCENARIOS)
    if not policies or not scenarios:
        raise BenchFailureError("core exposes no policies or no scenarios")

    results = {}
    for scenario in scenarios:
        results[scenario] = {}
        for policy in policies:
            totals = dict.fromkeys(AVERAGED_METRICS, 0.0)
            for seed in seeds:
                try:
                    result = core.run_simulation(
                        policy, scenario, seed=seed, cycle=cycle)
                except ValueError:
                    raise
                except Exception as exc:
                    raise BenchFailureError(
                        "run_simulation(%r, %r, seed=%r) failed: %s"
                        % (policy, scenario, seed, exc)) from exc
                _validate_result(result, policy, scenario, seed)
                for key in AVERAGED_METRICS:
                    totals[key] += float(result[key])
            averaged = {key: totals[key] / len(seeds)
                        for key in AVERAGED_METRICS}
            averaged["runs"] = len(seeds)
            results[scenario][policy] = averaged

    return {
        "generated_by": "bench/bench.py (real core runs; see SPEC.md s10)",
        "seeds": list(seeds),
        "cycle": cycle,
        "policies": policies,
        "scenarios": scenarios,
        "results": results,
    }


def format_table(report):
    """Render a report dict from run_bench() as a plain-text table."""
    header = ("%-14s %-9s %8s %8s %8s %8s %10s %9s %6s %9s" % (
        "scenario", "policy", "avail", "err", "mean_rot", "peak_rot",
        "downtime", "restarts", "burns", "warmup"))
    lines = [
        "Phoenix Protocol benchmark "
        "(seeds=%s, cycle=%s; averages over %d run(s) per cell)"
        % (",".join(str(s) for s in report["seeds"]), report["cycle"],
           len(report["seeds"])),
        header,
        "-" * len(header),
    ]
    for scenario in report["scenarios"]:
        for policy in report["policies"]:
            cell = report["results"][scenario][policy]
            lines.append("%-14s %-9s %8.4f %8.4f %8.4f %8.4f %10.1f %9.1f "
                         "%6.1f %9.1f" % (
                             scenario, policy,
                             cell["availability"], cell["error_rate"],
                             cell["mean_rot"], cell["peak_rot"],
                             cell["downtime_replica_ticks"],
                             cell["restarts"], cell["burns"],
                             cell["warmup_loss"]))
    return "\n".join(lines)


def write_results(report, out_path=DEFAULT_OUT):
    """Write results.json atomically (temp file + rename)."""
    directory = os.path.dirname(os.path.abspath(out_path))
    os.makedirs(directory, exist_ok=True)
    tmp_path = out_path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2, sort_keys=True)
        handle.write("\n")
    os.replace(tmp_path, out_path)
    return out_path


def parse_seeds(text):
    try:
        seeds = tuple(int(part) for part in text.split(",") if part.strip())
    except ValueError:
        raise argparse.ArgumentTypeError(
            "seeds must be comma-separated integers, got %r" % text)
    if not seeds:
        raise argparse.ArgumentTypeError("at least one seed is required")
    return seeds


def build_parser():
    parser = argparse.ArgumentParser(
        prog="bench",
        description="Run all scenarios x policies over seeds and write "
                    "bench/results.json. Refuses (exit 2) if the "
                    "simulation core is missing.")
    parser.add_argument("--seeds", type=parse_seeds, default=DEFAULT_SEEDS,
                        metavar="S,S,...",
                        help="comma-separated seeds (default: %s)"
                             % ",".join(str(s) for s in DEFAULT_SEEDS))
    parser.add_argument("--cycle", type=int, default=DEFAULT_CYCLE,
                        help="phoenix burn cycle in ticks (default: %d)"
                             % DEFAULT_CYCLE)
    parser.add_argument("--out", default=DEFAULT_OUT,
                        help="results JSON path (default: bench/results.json)")
    parser.add_argument("--no-write", action="store_true",
                        help="print the table only; do not write results")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.cycle <= 0:
        print("error: --cycle must be positive", file=sys.stderr)
        return 2
    try:
        report = run_bench(seeds=args.seeds, cycle=args.cycle)
    except CoreMissingError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 2
    except (BenchFailureError, ValueError) as exc:
        print("error: benchmark failed: %s" % exc, file=sys.stderr)
        return 1
    print(format_table(report))
    if not args.no_write:
        try:
            written = write_results(report, args.out)
        except OSError as exc:
            print("error: could not write results: %s" % exc, file=sys.stderr)
            return 1
        print("wrote %s" % written)
    return 0


if __name__ == "__main__":
    sys.exit(main())
