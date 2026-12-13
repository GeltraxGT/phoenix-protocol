# Phoenix Protocol

Designed crash-and-rebirth for services: a fleet accumulates *rot*
(leaked state, poisoned caches, drifted config, fragmented heaps).
Instead of nursing it forever, burn the whole fleet down on a
schedule, keep only the *ash* — a minimal seed of config, schema
version, identity keys and a checkpoint pointer — and be reborn
clean but cold.

**Live demo:** https://geltraxgt.github.io/phoenix-protocol/
**Spec:** [SPEC.md](SPEC.md) (RFC-style, explicitly not an IETF document)
**Contract:** [CONTRACT.md](CONTRACT.md)

![Demo — rot creeping in before the burn](docs/screenshots/demo.png)
![The burn](docs/screenshots/burning.png)
![Phoenix cycle](docs/screenshots/phoenix.gif)

## The three policies

All three face the *identical* seeded demand/rot trace per seed
(600 ticks, 6 replicas, demand 60/tick in the Python core):

- **never** — never restart. Rot degrades capacity linearly;
  replicas crossing rot 0.85 are permanently lost for the run.
- **rolling** — staggered single-replica restarts (each replica once
  per 120-tick cycle, 2 ticks down). State is carried over, so rot
  is only partially cleared (×0.35 retained); warm caches survive,
  zero warmup loss.
- **phoenix** — whole-fleet burn every 120 ticks: 2 burning + 2
  rebirth ticks fully down, only 4 KiB of ash survives against
  ~384 MiB discarded per burn, rot reset to 0 (or to an ash-poison
  level when the ash itself is corrupted), then 16 warmup ticks
  ramping capacity 45% → 100%.

## Benchmark (real run, `bench/results.json`)

Seeds 42–46 averaged, cycle 120. Availability = served/demand.

| scenario | never | rolling | phoenix |
|---|---:|---:|---:|
| clean | **1.000** | 0.999 | 0.959 |
| slow_rot | 0.802 | **0.992** | 0.959 |
| fast_rot | 0.260 | 0.773 | **0.882** |
| bursty | 0.499 | **0.954** | 0.949 |
| poisoned_ash | 0.416 | **0.925** | 0.779 |

Phoenix pays 96 downtime replica-ticks and ~505–712 warmup-loss
requests per run in every scenario; rolling pays 58 downtime
replica-ticks and no warmup loss. Full metrics (error rate, mean /
peak rot, restarts, burns) are in
[bench/results.json](bench/results.json).

## Honest reading

**Phoenix wins exactly one regime: fast rot** (0.882 vs rolling
0.773, never 0.260) — when corruption accumulates faster than
partial clears can shed it, only a full reset keeps up, and the
burn downtime is cheaper than the rot.

**Everywhere else it loses, and the losses are structural:**

- **Clean:** phoenix 0.959 vs never 1.000. Burning a healthy fleet
  is pure waste — downtime plus warmup bought nothing.
- **Slow rot / bursty:** rolling wins (0.992 / 0.954). Partial
  clears on a stagger shed rot as fast as it forms, without ever
  taking the whole fleet down or going cold.
- **Poisoned ash:** phoenix 0.779 vs rolling 0.925. If the seed
  itself carries corruption (rebirth at rot 0.30–0.45), the burn
  resets you to *already rotten* and you pay downtime for it.
  Ash integrity is the whole ballgame, and this model assumes it
  away except in this scenario.
- Never-restart is catastrophic whenever rot is real (0.260–0.802)
  because failed replicas never come back — but that permanent-loss
  rule is a modelling choice, stated in the code, and a kinder
  repair model would flatter `never`.

So the phoenix cycle is insurance against fast, fleet-wide,
state-borne corruption — not a default lifecycle. If rolling
restarts keep up, they are strictly better: no fleet-wide outage,
no cold start, no ash to protect.

## Run it

```sh
./bin/phoenix demo
./bin/phoenix sim --policy phoenix --scenario fast_rot --seed 42
./bin/phoenix bench          # rewrites bench/results.json from real runs
python3 -m unittest discover -s tests
```

Python standard library only. CLI exit codes: 0 success, 2 usage /
missing core (the bench refuses rather than fabricates numbers),
1 failure.

## Honest limits

Simulation only: invented rot rates, thresholds, warmup curve and
ash/discarded sizes; scalar rot; no real deployment, network, or
state-transfer cost measured. Demand is uniform and capacity
degradation is linear. The demo mirrors the model rules in the
browser (12 replicas, 360 ticks) and is not byte-identical to the
core — benchmark numbers above are authoritative. Forced burns as
DoS, ash tampering and rot hiding are discussed in SPEC.md, not
solved.

## Future work

Adaptive burn triggers (burn on measured rot, not the clock),
ash signing/attestation, partial-fleet burns, repair instead of
permanent loss for `never`, and a second implementation against
SPEC.md.

MIT licensed. A simulation and design study, not production
software. Part of crazy slate 8 (signals and slow systems).
