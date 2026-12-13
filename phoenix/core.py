"""Phoenix Protocol core simulation.

Designed crash-and-rebirth for services. A fleet of replicas
accumulates *rot* (corruption: leaked state, poisoned caches, drifted
config, fragmented heaps). Three lifecycle policies are compared on an
identical seeded demand/rot trace:

- ``never``   -- never restart; rot accumulates. A replica whose rot
  crosses ``FAILURE_THRESHOLD`` stops serving and is *permanently lost*
  for the rest of the run (no repair crew is modelled; that is the
  honest cost of never restarting). Only a burn or a rolling restart
  can bring a failed replica back, and ``never`` does neither.
- ``rolling`` -- restart replicas one at a time on a stagger (each
  replica once per ``cycle`` ticks). Most state is carried over, so
  rot is only partially cleared (multiplied by
  ``ROLLING_ROT_RETAINED``) and warm caches survive: no warmup penalty,
  only the restarting replica is briefly down.
- ``phoenix`` -- burn the whole fleet down every ``cycle`` ticks.
  Only the *ash* survives: a minimal seed (config, schema version,
  identity keys, a checkpoint pointer; ``ASH_BYTES`` bytes). Everything
  else -- ``discarded_bytes`` of accumulated state -- is destroyed.
  Rebirth is clean (rot reset to zero, or to an ash-poison level when
  the ash itself carries corruption) but cold: the whole fleet is down
  for the burn and rebirth, then serves at reduced capacity while
  caches warm up.

Rot degrades serving: a replica's effective capacity falls linearly
with its rot, so higher rot means more unserved demand (errors).

Determinism: for a given seed, the demand trace, the per-replica rot
increments, the burst events and the ash-poison outcomes are all
pre-generated from seeded streams that do not depend on the policy, so
every policy faces exactly the same seeded world. Only the policy's
response to that world differs.

Standard library only. All returned values are JSON-serialisable.
"""

from __future__ import annotations

import random
from dataclasses import dataclass

__all__ = [
    "POLICIES",
    "Scenario",
    "SCENARIOS",
    "run_simulation",
    "run_trace",
    "FAILURE_THRESHOLD",
    "ASH_BYTES",
    "STATE_BYTES_PER_REPLICA",
]

POLICIES = ("never", "rolling", "phoenix")

# A replica at or above this rot stops serving (permanent loss under
# ``never``; revived by a rolling restart or a phoenix burn).
FAILURE_THRESHOLD = 0.85

# The ash seed that survives a burn: config, schema version, identity
# keys, a checkpoint pointer. Deliberately tiny.
ASH_BYTES = 4096

# Accumulated per-replica state (caches, heap, local files) destroyed
# by a burn. A rolling restart carries most of it over and discards
# only a small fraction.
STATE_BYTES_PER_REPLICA = 64 * 1024 * 1024
ROLLING_DISCARDED_BYTES_PER_RESTART = 1024 * 1024

# Rolling restart: fraction of rot that survives because state is
# carried over. 0.35 retained == 65% cleared, never fully clean.
ROLLING_ROT_RETAINED = 0.35
ROLLING_RESTART_DOWNTIME_TICKS = 2

# Phoenix burn timeline, in ticks: whole fleet down while burning,
# still down while being reborn from ash, then serving cold.
BURN_TICKS = 2
REBIRTH_TICKS = 2
WARMUP_TICKS = 16
WARMUP_START_FACTOR = 0.45  # capacity factor on the first warmup tick

# Fleet capacity headroom over nominal demand, and how hard rot bites:
# effective capacity factor = max(MIN_CAPACITY_FACTOR, 1 - ROT_BITE*rot).
CAPACITY_HEADROOM = 1.25
ROT_BITE = 0.9
MIN_CAPACITY_FACTOR = 0.05

# Poisoned ash reseeds the fleet at this rot level (plus jitter).
ASH_POISON_ROT = 0.30
ASH_POISON_ROT_JITTER = 0.15


@dataclass(frozen=True)
class Scenario:
    """One seeded world: demand shape and how rot arrives."""

    name: str
    ticks: int = 600
    replicas: int = 6
    demand_per_tick: float = 60.0
    rot_rate: float = 0.0
    burst_prob: float = 0.0
    burst_size: float = 0.0
    ash_poison_prob: float = 0.0

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name:
            raise ValueError("scenario name must be a non-empty string")
        if self.ticks <= 0:
            raise ValueError("ticks must be positive")
        if self.replicas <= 0:
            raise ValueError("replicas must be positive")
        if self.demand_per_tick < 0:
            raise ValueError("demand_per_tick must be non-negative")
        if self.rot_rate < 0:
            raise ValueError("rot_rate must be non-negative")
        if self.burst_size < 0:
            raise ValueError("burst_size must be non-negative")
        for field in ("burst_prob", "ash_poison_prob"):
            value = getattr(self, field)
            if not 0.0 <= value <= 1.0:
                raise ValueError(f"{field} must be in [0, 1], got {value!r}")


SCENARIOS: dict[str, Scenario] = {
    # Rot ~0: nothing to clean, so phoenix visibly wastes downtime and
    # warmup. The honest loss case.
    "clean": Scenario(
        name="clean", ticks=600, replicas=6, demand_per_tick=60.0,
        rot_rate=0.00002, burst_prob=0.0, burst_size=0.0,
        ash_poison_prob=0.0,
    ),
    # Slow creep: rolling restarts keep up; phoenix pays for purity it
    # does not need; never degrades late in the run.
    "slow_rot": Scenario(
        name="slow_rot", ticks=600, replicas=6, demand_per_tick=60.0,
        rot_rate=0.0012, burst_prob=0.0, burst_size=0.0,
        ash_poison_prob=0.0,
    ),
    # Fast creep: never-restart replicas cross the failure threshold
    # and are lost; rolling only partially clears, so it lags; a clean
    # rebirth earns its downtime.
    "fast_rot": Scenario(
        name="fast_rot", ticks=600, replicas=6, demand_per_tick=60.0,
        rot_rate=0.004, burst_prob=0.0, burst_size=0.0,
        ash_poison_prob=0.0,
    ),
    # Moderate creep plus sudden fleet-wide rot bursts (a bad deploy, a
    # poisoned cache fill). Timing luck matters.
    "bursty": Scenario(
        name="bursty", ticks=600, replicas=6, demand_per_tick=60.0,
        rot_rate=0.0006, burst_prob=0.04, burst_size=0.03,
        ash_poison_prob=0.0,
    ),
    # The ash itself sometimes carries corruption, so rebirth is not
    # fully clean and phoenix can lose to plain rolling restarts.
    "poisoned_ash": Scenario(
        name="poisoned_ash", ticks=600, replicas=6, demand_per_tick=60.0,
        rot_rate=0.0025, burst_prob=0.0, burst_size=0.0,
        ash_poison_prob=0.6,
    ),
}


def _resolve(policy, scenario, cycle) -> Scenario:
    if policy not in POLICIES:
        raise ValueError(
            f"unknown policy {policy!r}; expected one of {POLICIES}")
    if isinstance(scenario, str):
        try:
            resolved = SCENARIOS[scenario]
        except KeyError:
            raise ValueError(
                f"unknown scenario {scenario!r}; "
                f"expected one of {tuple(SCENARIOS)}") from None
    elif isinstance(scenario, Scenario):
        resolved = scenario
    else:
        raise ValueError(
            f"scenario must be a SCENARIOS key or a Scenario, "
            f"got {type(scenario).__name__}")
    if not isinstance(cycle, int) or isinstance(cycle, bool) or cycle <= 0:
        raise ValueError(f"cycle must be a positive int, got {cycle!r}")
    return resolved


class _World:
    """The seeded trace every policy faces identically.

    Demand, per-replica rot increments, burst events and ash-poison
    outcomes are drawn up front from policy-independent streams.
    """

    def __init__(self, scenario: Scenario, seed: int, cycle: int) -> None:
        ticks, replicas = scenario.ticks, scenario.replicas

        demand_rng = random.Random(f"phoenix:{seed}:demand")
        self.demand = [
            scenario.demand_per_tick * demand_rng.uniform(0.9, 1.1)
            for _ in range(ticks)
        ]

        rot_rng = random.Random(f"phoenix:{seed}:rot")
        self.rot_increment = [
            [scenario.rot_rate * rot_rng.uniform(0.5, 1.5)
             for _ in range(replicas)]
            for _ in range(ticks)
        ]

        burst_rng = random.Random(f"phoenix:{seed}:burst")
        self.burst = []
        for _ in range(ticks):
            # Draw unconditionally so the stream shape never depends on
            # scenario parameters.
            roll = burst_rng.random()
            size = scenario.burst_size * burst_rng.uniform(0.5, 1.5)
            self.burst.append(size if roll < scenario.burst_prob else 0.0)

        # One outcome per scheduled burn, indexed by burn number.
        ash_rng = random.Random(f"phoenix:{seed}:ash")
        max_burns = ticks // cycle + 2
        self.ash_rot = []
        for _ in range(max_burns):
            roll = ash_rng.random()
            jitter = ash_rng.random()
            if roll < scenario.ash_poison_prob:
                self.ash_rot.append(
                    ASH_POISON_ROT + ASH_POISON_ROT_JITTER * jitter)
            else:
                self.ash_rot.append(0.0)


def _simulate(policy: str, scenario: Scenario, seed: int, cycle: int):
    """Run one simulation; return (summary dict, per-tick trace)."""
    world = _World(scenario, seed, cycle)
    ticks, replicas = scenario.ticks, scenario.replicas
    base_capacity = (
        scenario.demand_per_tick * CAPACITY_HEADROOM / replicas
        if replicas else 0.0
    )

    # Phoenix schedule: burns start at cycle, 2*cycle, ... < ticks.
    burn_starts = (
        list(range(cycle, ticks, cycle)) if policy == "phoenix" else [])
    burn_index_at = {start: i for i, start in enumerate(burn_starts)}

    # Rolling schedule: replica i first restarts after (i+1) staggers,
    # then every cycle ticks, so each replica restarts once per cycle
    # and at most a few are down at once.
    stagger = max(1, cycle // replicas) if replicas else cycle
    restart_starts: dict[int, list[int]] = {}
    if policy == "rolling":
        for replica in range(replicas):
            start = stagger * (replica + 1)
            while start < ticks:
                restart_starts.setdefault(start, []).append(replica)
                start += cycle

    rot = [0.0] * replicas
    failed = [False] * replicas
    down_until = [0] * replicas  # rolling restart: down while tick < this

    served_total = 0.0
    demand_total = 0.0
    warmup_loss = 0.0
    downtime_replica_ticks = 0
    restarts = 0
    burns = 0
    peak_rot = 0.0
    mean_rot_sum = 0.0
    trace = []

    for tick in range(ticks):
        phase = "serving"
        warmup_factor = 1.0
        fleet_down = False

        if policy == "phoenix":
            # Where are we relative to the most recent burn start?
            since_burn = None
            burn_number = None
            if burn_starts and tick >= burn_starts[0]:
                burn_number = tick // cycle - 1
                since_burn = tick - burn_starts[burn_number]
            if tick in burn_index_at:
                burns += 1
            if since_burn is not None:
                if since_burn < BURN_TICKS:
                    phase = "burning"
                    fleet_down = True
                elif since_burn < BURN_TICKS + REBIRTH_TICKS:
                    phase = "rebirth"
                    fleet_down = True
                    if since_burn == BURN_TICKS:
                        # Rebirth from ash: clean, unless the ash was
                        # poisoned. Failed replicas return with the
                        # fleet -- the whole fleet was burned.
                        ash_rot = world.ash_rot[burn_number]
                        rot = [ash_rot] * replicas
                        failed = [False] * replicas
                elif since_burn < BURN_TICKS + REBIRTH_TICKS + WARMUP_TICKS:
                    phase = "warmup"
                    step = since_burn - BURN_TICKS - REBIRTH_TICKS
                    warmup_factor = WARMUP_START_FACTOR + (
                        1.0 - WARMUP_START_FACTOR
                    ) * (step + 1) / WARMUP_TICKS

        if policy == "rolling":
            for replica in restart_starts.get(tick, ()):
                restarts += 1
                down_until[replica] = tick + ROLLING_RESTART_DOWNTIME_TICKS
                # State is carried over: rot is only partially
                # cleared, warm caches survive (no warmup penalty).
                rot[replica] *= ROLLING_ROT_RETAINED
                failed[replica] = False

        # Rot arrives on replicas that are up and serving (including
        # warming-up ones). Down, burning, rebirthing and failed
        # replicas do not accumulate more rot.
        if not fleet_down:
            burst = world.burst[tick]
            for replica in range(replicas):
                if failed[replica] or tick < down_until[replica]:
                    continue
                rot[replica] = min(
                    1.0,
                    rot[replica] + world.rot_increment[tick][replica] + burst,
                )
                if rot[replica] >= FAILURE_THRESHOLD:
                    failed[replica] = True

        demand = world.demand[tick]
        capacity = 0.0
        capacity_no_warmup = 0.0
        alive = 0
        down_count = 0
        for replica in range(replicas):
            if fleet_down or failed[replica] or tick < down_until[replica]:
                down_count += 1
                continue
            alive += 1
            factor = max(MIN_CAPACITY_FACTOR, 1.0 - ROT_BITE * rot[replica])
            capacity_no_warmup += base_capacity * factor
            capacity += base_capacity * factor * warmup_factor

        served = min(demand, capacity)
        if warmup_factor < 1.0:
            # Requests lost specifically because the fleet is cold.
            warmup_loss += min(demand, capacity_no_warmup) - served

        served_total += served
        demand_total += demand
        downtime_replica_ticks += down_count
        mean_rot = sum(rot) / replicas if replicas else 0.0
        mean_rot_sum += mean_rot
        if rot:
            peak_rot = max(peak_rot, max(rot))

        trace.append({
            "tick": tick,
            "mean_rot": round(mean_rot, 6),
            "availability": round(served / demand, 6) if demand > 0 else 1.0,
            "alive_replicas": alive,
            "phase": phase,
            "served": round(served, 4),
            "demand": round(demand, 4),
            "restarts": restarts,
            "burns": burns,
        })

    availability = served_total / demand_total if demand_total > 0 else 1.0

    if policy == "phoenix":
        ash_bytes = ASH_BYTES
        discarded_bytes = burns * max(
            0, replicas * STATE_BYTES_PER_REPLICA - ASH_BYTES)
    elif policy == "rolling":
        ash_bytes = 0
        discarded_bytes = restarts * ROLLING_DISCARDED_BYTES_PER_RESTART
    else:
        ash_bytes = 0
        discarded_bytes = 0

    summary = {
        "policy": policy,
        "scenario": scenario.name,
        "seed": seed,
        "cycle": cycle,
        "ticks": ticks,
        "replicas": replicas,
        "availability": round(availability, 6),
        "served": round(served_total, 4),
        "demand": round(demand_total, 4),
        # Unserved demand is the error budget burn: errors are exactly
        # the requests the fleet could not serve.
        "error_rate": round(1.0 - availability, 6),
        "mean_rot": round(mean_rot_sum / ticks, 6) if ticks else 0.0,
        "peak_rot": round(peak_rot, 6),
        "final_mean_rot": round(sum(rot) / replicas, 6) if replicas else 0.0,
        "downtime_replica_ticks": downtime_replica_ticks,
        "restarts": restarts,
        "burns": burns,
        "warmup_loss": round(warmup_loss, 4),
        # ash_bytes is the size of the surviving seed per burn (not
        # cumulative); discarded_bytes is cumulative destroyed state.
        "ash_bytes": ash_bytes,
        "discarded_bytes": discarded_bytes,
    }
    return summary, trace


def run_simulation(policy, scenario, seed=42, cycle=120) -> dict:
    """Simulate one policy on one scenario; return summary metrics.

    ``scenario`` is a key of ``SCENARIOS`` or a ``Scenario``. The same
    seed gives every policy the identical demand/rot trace. Raises
    ``ValueError`` for an unknown policy or scenario.
    """
    resolved = _resolve(policy, scenario, cycle)
    summary, _ = _simulate(policy, resolved, seed, cycle)
    return summary


def run_trace(policy, scenario, seed=42, cycle=120) -> list[dict]:
    """Per-tick trace rows for one policy/scenario/seed.

    Each row has at least ``tick``, ``mean_rot``, ``availability``
    (that tick's served/demand), ``alive_replicas`` (replicas able to
    serve that tick) and ``phase`` (``serving`` / ``burning`` /
    ``rebirth`` / ``warmup``).
    """
    resolved = _resolve(policy, scenario, cycle)
    _, trace = _simulate(policy, resolved, seed, cycle)
    return trace
