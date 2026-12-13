# Phoenix Protocol — contract

Designed crash-and-rebirth for services. A fleet accumulates *rot*
(corruption: leaked state, poisoned caches, drifted config, fragmented
heaps). Three lifecycle policies are compared on identical seeded rot:

- **never** — never restart; rot accumulates until replicas fail.
- **rolling** — restart replicas one at a time on a stagger; most state
  (and some rot) is carried over, warm caches survive.
- **phoenix** — burn the whole fleet down on a schedule; only the *ash*
  (a minimal seed: config, schema version, identity keys, a checkpoint
  pointer) survives; rebirth is clean but cold.

GeltraxGT only. Python standard library only. No backdating, no
credentials, honest losses published.

## Slice A — core (`phoenix/`, `tests/test_core.py`)

`phoenix/core.py` must provide:

- `POLICIES = ("never", "rolling", "phoenix")`
- `Scenario` dataclass with fields at least: `name`, `ticks`,
  `replicas`, `demand_per_tick`, `rot_rate`, `burst_prob`,
  `burst_size`, `ash_poison_prob`.
- `SCENARIOS: dict[str, Scenario]` with keys exactly:
  `clean`, `slow_rot`, `fast_rot`, `bursty`, `poisoned_ash`.
  - `clean`: rot ~0 (phoenix should visibly waste downtime/warmup).
  - `poisoned_ash`: ash itself sometimes carries corruption, so
    rebirth is not fully clean.
- `run_simulation(policy, scenario, seed=42, cycle=120) -> dict`
  where `scenario` is a key of `SCENARIOS` or a `Scenario`.
  Identical seeded demand/rot trace across policies for a given seed.
  Returned dict (JSON-serialisable) keys at least:
  `policy`, `scenario`, `seed`, `availability` (served/demand, 0..1),
  `served`, `demand`, `error_rate`, `mean_rot`, `peak_rot`,
  `final_mean_rot`, `downtime_replica_ticks`, `restarts`, `burns`,
  `warmup_loss`, `ash_bytes`, `discarded_bytes`.
  - Phoenix: periodic whole-fleet burn every `cycle` ticks, downtime
    during burn/rebirth, rot reset to 0 (or ash-poison level), warmup
    penalty after rebirth, `burns` counted, `ash_bytes` small and
    `discarded_bytes` large relative to it.
  - Rolling: staggered single-replica restarts, rot only partially
    cleared (state carried over), small downtime, `restarts` counted.
  - Never: no restarts/burns; replicas whose rot crosses a failure
    threshold stop serving (long repair or permanent loss — state
    which in code/README).
  - Rot degrades serving: higher rot => more errors / less capacity.
  - Deterministic for a given seed; unknown policy/scenario raises
    `ValueError`.
- `run_trace(policy, scenario, seed=42, cycle=120) -> list[dict]`
  per-tick rows with at least `tick`, `mean_rot`, `availability`,
  `alive_replicas`, `phase` (e.g. `serving`/`burning`/`rebirth`).
- `phoenix/__init__.py` re-exporting the public names.
- Tests covering: determinism, policy/scenario validation, clean
  scenario phoenix pays downtime, fast rot never-restart degrades,
  phoenix resets rot, rolling partial clear, metrics in range,
  trace shape.

## Slice B — SPEC, bench, CLI (`SPEC.md`, `bench/bench.py`, `bin/phoenix`, `tests/test_bench_cli.py`)

- `SPEC.md`: RFC-style, explicitly **not** an IETF document. Sections:
  ash contents (what carries over vs what must die), burn schedule and
  triggers, rebirth procedure, warmup, poisoned ash, failure modes,
  abuse (forced burns as DoS, ash tampering, rot hiding), measurement
  rules, honest limits.
- `bench/bench.py`: runs all scenarios x policies over seeds
  (default at least 5), averages metrics, writes `bench/results.json`,
  prints a table. If the core is missing it must refuse (exit 2)
  rather than fabricate numbers.
- `bin/phoenix` executable CLI: `demo`, `bench`, `sim` subcommands;
  exit codes 0 success / 2 usage-or-missing-core / 1 failure.
  `sim` accepts `--policy`, `--scenario`, `--seed`, `--cycle`.
- Tests for CLI exit codes and bench refusal/table shape using the
  real core if present.

## Slice C — demo (`web/`, root `index.html` already redirects)

- `web/index.html`, `web/style.css`, `web/phoenix.js`: zero external
  resources, labelled in-browser simulation (mirrors the model, bench
  numbers authoritative). Canvas or SVG phoenix cycle: fleet serving,
  rot creeping in, burn, ash, rebirth, warmup. Policy toggle
  (never/rolling/phoenix) and scenario selector on the same seeded
  trace; counters in words (availability, mean rot, burns/restarts,
  downtime), status in words not colour alone, loading state,
  keyboard accessible, `prefers-reduced-motion` respected.

## Integration (coordinator)

Real benchmark into README with honest reading (including where
phoenix loses), screenshots/GIF from the real demo in headless
Chromium, fresh-clone test run, CI green on Python 3.10 + 3.12,
Pages live 200, exec bits verified in the remote tree.
