# Phoenix Protocol — Specification

```
Title:        Phoenix Protocol: designed crash-and-rebirth for services
Status:       Design study / simulation specification
Date:         2026-12-13
Author:       GeltraxGT
```

> **This is not an IETF document.** It is not an RFC, has not been
> reviewed by the IETF, and claims no standards status. The RFC-style
> layout is used only because it is a convenient way to separate
> requirements, rationale, failure modes, and measurement rules. Nothing
> here is production software or a recommendation to burn a real fleet
> without independent validation.

## Abstract

Long-lived service replicas accumulate *rot*: leaked or fragmented
state, poisoned caches, drifted configuration, stale connections,
accumulated feature-flag debris, and other corruption that is hard to
enumerate precisely because it was never designed. The Phoenix Protocol
is a lifecycle policy that stops treating restart as an accident. On a
schedule, the whole fleet is deliberately burned down; only a minimal,
explicitly enumerated seed — the *ash* — survives; the fleet is then
reborn from that seed, clean but cold.

This specification defines what may be in the ash, what must die in the
burn, how burns are scheduled and triggered, how rebirth and warmup
proceed, how poisoned ash is handled, how the mechanism can be abused,
and how claims about it must be measured. It is written against a
simulation that compares three policies on identical seeded rot:

- **never** — never restart; rot accumulates until replicas fail.
- **rolling** — restart replicas one at a time on a stagger; most state
  (and some rot) is carried over, and warm caches survive.
- **phoenix** — burn the whole fleet on a schedule; only the ash
  survives; rebirth is clean but cold.

The expected result is not that phoenix always wins. On a clean system
it visibly wastes downtime and warmup. Its case rests on regimes where
rot is fast, state carry-over is itself the corruption vector, and a
known, bounded, scheduled outage is cheaper than unbounded, unscheduled
degradation. Where the benchmark shows phoenix losing, that loss is part
of the result and must be published as such.

## 1. Terminology

The key words **MUST**, **MUST NOT**, **SHOULD**, **SHOULD NOT**, and
**MAY** in this document are to be interpreted as in RFC 2119, for
readability only; see the status note above.

- **Replica** — one serving instance of the service.
- **Fleet** — all replicas serving one logical service.
- **Rot** — accumulated corruption or degradation in a running replica,
  modelled in the simulation as a scalar that grows over time, degrades
  serving capacity, and raises the error rate. Real rot is not a scalar;
  the scalar is a modelling device (see §11).
- **Burn** — the deliberate, whole-fleet shutdown phase of a phoenix
  cycle. During a burn the fleet serves nothing.
- **Ash** — the minimal seed that survives a burn (§3). Everything not
  in the ash is discarded.
- **Rebirth** — starting a fresh fleet from the ash.
- **Warmup** — the period after rebirth during which caches are cold,
  connections are unestablished, and effective capacity is below steady
  state (§6).
- **Cycle** — the interval, in simulation ticks, between scheduled
  burns. The default in the simulation is 120 ticks.
- **Poisoned ash** — ash that itself carries corruption into the reborn
  fleet, so rebirth is not fully clean (§7).
- **Downtime (replica-ticks)** — unavailability accounted per replica
  per tick, so a whole-fleet burn costs more than a single-replica
  restart of the same duration.

## 2. Design principles

1. **Restart is a designed state transition, not a failure.** If a
   system cannot be restarted cleanly on purpose, it will eventually be
   restarted by accident, at a worse time, with less information.
2. **The survivor set is enumerated, not emergent.** What carries over
   is a short explicit list (the ash). Everything else dies by default.
   This inverts the rolling-restart default, where everything carries
   over unless someone remembered to clear it.
3. **Bounded, scheduled pain beats unbounded, unscheduled pain — when
   it does.** A burn has a known cost (downtime plus warmup). Rot has
   an unknown, growing cost. The protocol is justified only where the
   second demonstrably exceeds the first (§10).
4. **Cold is honest.** Rebirth does not pretend to be warm. Warmup loss
   is measured and charged to the phoenix policy, never hidden.
5. **The ash is small enough to audit.** If the ash grows until it is
   effectively a snapshot of the old fleet, the protocol has degenerated
   into a rolling restart with extra downtime and MUST be called that.

## 3. The ash: what carries over

The ash is the *only* state that survives a burn. It MUST be small,
explicit, versioned, and auditable. In the simulation this is reflected
in the metrics: `ash_bytes` is small and `discarded_bytes` is large
relative to it.

### 3.1 What MAY carry over

- **Configuration** — declarative desired-state config, at a known
  version, from a source of truth outside the fleet. Config that was
  mutated at runtime inside a replica MUST NOT be read back into the
  ash; that is drift re-entering through the seed.
- **Schema version** — the data schema the reborn fleet must speak, so
  rebirth does not silently downgrade or skip a migration.
- **Identity keys** — the fleet's identity material (e.g. signing or
  mTLS identity), held in a secret store outside the fleet and injected
  at rebirth, never scraped from a dying replica's memory.
- **A checkpoint pointer** — a reference (offset, sequence number, or
  snapshot id) into durable external storage from which authoritative
  data can be re-read. A pointer, not a copy: the data itself lives
  outside the fleet or it does not survive.

Any addition to this list SHOULD be treated as a protocol change: it
widens the channel through which rot can survive the burn.

### 3.2 What MUST die

Everything not listed in §3.1, including in particular:

- in-memory caches and memoisation tables (the classic poisoned-cache
  vector);
- heap state, leaked allocations, fragmented arenas;
- connection pools and half-open or stale connections;
- runtime-mutated configuration and feature-flag overrides applied
  in-process;
- accumulated retry queues, timers, and scheduled jobs held only in
  replica memory;
- session state not externalised to durable storage;
- any "just in case" snapshot of replica-local state.

If a piece of state is too important to lose, the correct response is
to externalise it to durable storage with its own integrity story —
not to smuggle it into the ash.

### 3.3 Ash integrity

The ash SHOULD be integrity-protected (signed or hash-pinned) and its
provenance recorded: which config version, which schema version, which
checkpoint. A rebirth from ash of unknown provenance MUST be treated as
a poisoned-ash event (§7), not as a clean rebirth.

## 4. Burn schedule and triggers

### 4.1 Scheduled burns (the baseline)

The baseline protocol is a fixed schedule: burn the whole fleet every
`cycle` ticks. A fixed schedule is deliberately dumb. It needs no rot
detector, cannot be gamed by rot that hides from detectors (§9.3), and
its cost is predictable. The simulation's phoenix policy implements
exactly this.

The cycle length is the central tuning knob and it cuts both ways:

- **Too short:** downtime and warmup dominate; on a clean or slow-rot
  system the fleet spends its life being reborn. The `clean` scenario
  exists to make this loss visible.
- **Too long:** rot accumulates toward the never-restart regime between
  burns, and the burn becomes an expensive ritual that arrives after
  the damage.

Any claim for a chosen cycle MUST be reported with the cycle value and
SHOULD be checked at neighbouring values; a result that only holds at
one finely tuned cycle is a measurement artefact until shown otherwise
(§10).

### 4.2 Triggered burns (extension, not baseline)

A deployment MAY additionally trigger an early burn on signals such as
error-rate thresholds, rot proxies (heap growth, cache hit-rate decay,
config-drift alarms), or a known-bad deploy. Triggered burns are an
extension beyond the simulated baseline and carry extra risks:

- the trigger itself becomes an attack and failure surface (§9.1);
- a trigger that fires fleet-wide on a transient signal converts a
  blip into a full outage;
- trigger thresholds tuned on past rot may not match future rot.

If triggered burns are used, they MUST be rate-limited (a minimum
interval between burns), MUST require corroboration beyond a single
replica's self-report, and MUST NOT be able to fire more often than the
fleet can complete rebirth plus warmup.

### 4.3 What a burn is not

A burn is not a deploy, not a scaling event, and not a substitute for
fixing the source of rot. If a bug leaks state every tick, phoenix
bounds the blast radius; it does not fix the bug, and the burn cadence
required to stay healthy is itself a bug report.

## 5. Rebirth procedure

1. **Announce.** The burn is scheduled and observable in advance;
   clients and operators can see it coming. Surprise burns are
   indistinguishable from outages.
2. **Drain or cut.** The baseline simulation cuts: during burning and
   rebirth phases the fleet serves nothing, and that downtime is
   charged in full. A real deployment MAY drain in-flight work first,
   but any draining mechanism that keeps old replicas serving is
   borrowing against the burn and MUST be time-boxed, or the fleet
   never actually dies.
3. **Burn.** All replicas stop. No replica is kept alive "just to serve
   during the burn" — a survivor replica is a rot reservoir and a
   re-infection source for the reborn fleet.
4. **Verify the ash.** Check ash integrity and provenance (§3.3)
   before rebirth, not after. If verification fails, the operator
   faces an explicit choice — rebirth from older known-good ash,
   rebirth with elevated rot (poisoned ash, §7), or stay down — and
   the choice MUST be logged, not defaulted silently.
5. **Rebirth.** Start the full fleet from the ash: config applied from
   source of truth, identity injected, checkpoint pointer resolved
   against durable storage. Rot starts at zero, or at the
   ash-poison level if the ash is poisoned.
6. **Warmup.** The fleet serves at reduced effective capacity while
   caches and connections warm (§6). Warmup loss is measured.
7. **Steady state.** Normal serving resumes; rot begins accumulating
   again immediately. Phoenix does not stop rot; it resets the clock.

Phases in the simulation trace (`serving` / `burning` / `rebirth`)
correspond to steps 7, 3, and 5–6 respectively.

## 6. Warmup

Rebirth is clean but cold. Cold caches miss, connection pools are
empty, JITs and allocators are unexercised, and downstream systems see
a step change in load shape. The simulation charges this as
`warmup_loss` and reduced serving capacity after each rebirth.

Warmup is where phoenix most often loses honestly:

- In the `clean` scenario there is no rot to clear, so warmup (plus
  burn downtime) is pure loss. Phoenix SHOULD lose there; if it does
  not, the model is wrong.
- Rolling restarts keep most of the fleet warm, which is their core
  advantage and the reason they are the right default in many regimes.

Mitigations a real deployment MAY use — cache pre-warming from durable
storage, gradual traffic ramp, request coalescing during warmup — all
reintroduce carried-over state or complexity and MUST be accounted:
pre-warming from a snapshot of the old cache is ash by another name and
inherits §3 and §7.

### 6.1 Warmup thundering herd

A whole fleet warming up simultaneously is a synchronised load spike:
every replica misses the same cache keys, opens connections to the same
downstreams, and retries in lockstep. This can knock over the very
dependencies the fleet needs to recover (see also §9.4). Mitigations
include jittered warmup, staggered admission of traffic (not staggered
survival of old replicas — the burn is still whole-fleet), downstream
rate limits, and load shedding that prefers failing fast over queueing
into collapse. The simulation models warmup as a capacity penalty, not
as downstream collapse; that gap is listed in §11.

## 7. Poisoned ash

The ash can itself carry corruption: a bad config version, a checkpoint
pointing at corrupted data, a schema version that reintroduces a bug,
compromised identity material. Then rebirth is not clean — the reborn
fleet starts with elevated rot, and repeated burns faithfully re-seed
the same corruption. The `poisoned_ash` scenario models this: ash
sometimes carries corruption, so phoenix's rot reset is partial.

Requirements:

- Poisoned ash MUST be detectable in principle: ash provenance (§3.3)
  exists so a bad seed can be identified and rolled back to an older
  known-good ash.
- A fleet that rebirths into immediate ill-health SHOULD suspect the
  ash before suspecting new rot; rot that is present at tick zero was
  carried in, not accumulated.
- Rotating or re-deriving ash contents (fresh config render, new
  checkpoint, rotated identity) is the remediation; burning again from
  the same ash is not.
- The existence of poisoned ash caps phoenix's advantage: the cleaner
  the burn, the more the system's health depends on the small seed.
  That concentration is the design's strength (auditable) and its risk
  (single point of corruption).

## 8. Failure modes

- **Burn during peak demand.** A fixed schedule will eventually align
  with a demand burst (the `bursty` scenario stresses this). Scheduling
  burns in known troughs helps until the trough moves.
- **Rebirth failure.** The fleet burns successfully and fails to come
  back: bad ash, unavailable durable storage, downstream collapse under
  warmup load (§6.1). Phoenix converts degraded service into no service
  if rebirth is not more reliable than the rot it clears. Rebirth MUST
  be rehearsed; an untested rebirth path is a hope, not a protocol.
- **Ash unavailability.** If the ash or the checkpoint target is lost,
  there is nothing to be reborn from. Ash storage needs durability at
  least equal to the service's own data.
- **Clock and schedule skew.** Replicas disagreeing about the burn
  schedule produce a partial burn — some replicas die, survivors keep
  serving and re-infect the reborn. The burn decision MUST have a
  single authority or a consensus equivalent.
- **Rot faster than the cycle.** If rot reaches failure levels well
  inside one cycle (`fast_rot` with a long cycle), phoenix degenerates
  toward never-restart with periodic extra downtime.
- **Permanent loss under never.** For comparison: under the `never`
  policy, replicas whose rot crosses a failure threshold stop serving;
  whether that is long repair or permanent loss is stated in the core
  implementation. Phoenix's counter-claim is that scheduled total loss
  with known recovery beats unscheduled partial loss without it — in
  the regimes where the numbers say so.
- **Partial-clear illusion under rolling.** Rolling restarts clear rot
  only partially because state is carried over. A fleet can look
  freshly restarted while retaining most of its corruption. Phoenix's
  counter-claim is a reset that is total by construction; its price is
  downtime and warmup, charged in full.

## 9. Abuse and security considerations

### 9.1 Forced burns as denial of service

Any mechanism that can trigger a burn can be used to cause a
whole-fleet outage. A burn trigger is therefore a privileged,
rate-limited, audited operation — comparable to a deploy or a
database failover, not to a health check. In particular:

- unauthenticated or single-replica signals MUST NOT be able to force
  a burn;
- burn frequency MUST be capped (§4.2) so even a legitimate trigger
  cannot be replayed into continuous downtime;
- every burn, scheduled or triggered, MUST be attributable in logs to
  a schedule or an authorised actor.

The fixed-schedule baseline minimises this surface: there is no trigger
to pull, only a timetable to predict — which is itself information an
attacker can use to time load against a burn or warmup window.
Schedule predictability versus trigger abuse is a genuine trade-off,
not a problem with a free solution.

### 9.2 Ash tampering

Whoever controls the ash controls every future rebirth. Tampered config,
a redirected checkpoint pointer, or substituted identity keys persist
across burns that would clear any replica-local compromise. Phoenix
therefore *concentrates* trust in the ash store: it needs signing,
access control, audit, and rollback (§3.3, §7) at least as strong as
the deployment pipeline's. A system that cannot protect its ash SHOULD
NOT adopt phoenix, because it would be trading diffuse, decaying
corruption for a permanent, self-re-seeding one.

### 9.3 Rot hiding

If burns are triggered by rot detectors, rot that evades detection
evades the burn — and selection pressure favours exactly the corruption
that hides: slow leaks below thresholds, poisoned cache entries that
look like hits, drift that matches expected values. Detectors also
create a gaming surface for anyone who benefits from delaying or
forcing a burn. The fixed schedule is the defence: it burns whether or
not rot was detected, so hiding buys nothing. The price is burning
when nothing is wrong (§6, `clean` scenario). Hybrid designs
(schedule as backstop, triggers for early burns) MUST keep the
scheduled backstop; a trigger-only design reintroduces rot hiding in
full.

### 9.4 Warmup thundering herd as abuse amplifier

The synchronised warmup spike (§6.1) can be amplified by an attacker
who times load to the rebirth window, or who forces repeated burns
(§9.1) so downstreams never leave the herd regime. Downstream rate
limiting and load shedding during warmup are therefore security
controls, not just performance tuning.

### 9.5 What phoenix does not protect against

Phoenix does not fix vulnerable code (the reborn fleet runs the same
build unless the ash pins a different one), does not protect durable
data (corruption in external storage survives via the checkpoint
pointer), and does not help if rot lives in clients, downstreams, or
the ash itself. It bounds the lifetime of replica-local corruption.
Claims beyond that are out of scope.

## 10. Measurement rules

Claims about this protocol MUST be measured, not asserted. The
benchmark harness (`bench/bench.py`) implements these rules; the CLI
(`bin/phoenix`) exposes the same runs.

1. **Identical seeded traces.** All policies face the same demand and
   rot trace for a given seed. A policy comparison on different traces
   measures the traces, not the policies.
2. **Multiple seeds.** Results are averaged over at least five seeds by
   default. Single-seed results MAY be shown for illustration and MUST
   be labelled as such.
3. **All scenarios, including losing ones.** The scenario set is
   `clean`, `slow_rot`, `fast_rot`, `bursty`, and `poisoned_ash`.
   Reporting only scenarios where phoenix wins is cherry-picking.
   The `clean` scenario, where phoenix pays downtime and warmup for
   nothing, MUST be reported alongside the rest.
4. **Full cost accounting.** Availability is reported together with
   error rate, mean/peak/final rot, downtime in replica-ticks,
   restarts, burns, warmup loss, and ash vs discarded bytes. A policy
   MUST NOT be declared better on availability alone while hiding its
   downtime or warmup.
5. **Parameters stated.** Seed set, cycle length, and scenario
   definitions accompany every published number. Cycle sensitivity
   SHOULD be checked (§4.1).
6. **No fabricated numbers.** If the simulation core is absent or
   broken, the benchmark MUST refuse to produce results rather than
   invent them. A missing `bench/results.json` is honest; a fabricated
   one is not.
7. **Simulation numbers are simulation numbers.** They support claims
   about the model and, cautiously, about the design trade-off. They do
   not establish production availability, latency, or cost (§11).

## 11. Honest limits

- **Rot is modelled as a scalar.** Real corruption is structured,
  correlated, and often binary (a poisoned entry is wrong, not 0.3
  wrong). The scalar model captures accumulation, degradation, and
  reset; it does not capture which state is corrupt or whether partial
  clearing (rolling) would remove exactly the bad part.
- **Downstream effects are a penalty, not a system.** Warmup is a
  capacity loss, not a modelled thundering herd against real
  dependencies with their own failure modes (§6.1).
- **Demand is synthetic.** Bursts are seeded random events, not diurnal
  patterns, retries, or client behaviour that reacts to the burn
  schedule.
- **No data-plane realism.** Checkpointing, schema migration, and
  identity injection are represented by the ash concept and byte
  counts, not by actual storage systems.
- **The comparison set is three policies.** Real systems mix them
  (rolling by default, scheduled full recycle weekly, triggered burns
  for known-bad state). The simulation isolates the extremes to make
  the trade-off legible; it does not prove the extremes are the
  options.
- **Phoenix can simply lose.** Where rot is slow and warm caches are
  valuable, rolling restarts dominate. Where rot is negligible, never
  restarting wins and every burn is waste. Where ash is poisoned,
  phoenix re-seeds its own corruption. The protocol's claim is
  conditional, and the benchmark exists to find the conditions.

## 12. Alternatives considered

- **Never restart, fix rot at the source.** Correct where feasible;
  the `never` policy is the control group. Its failure mode is that
  rot sources are discovered by their symptoms, late.
- **Rolling restarts.** The industry default, and often right: small
  downtime, warm caches, partial rot clearing. Its weakness is the
  partial clear — carried-over state is the corruption channel.
- **Blue/green or canary replacement.** Rebirth without downtime, at
  the cost of double capacity and a cutover that still has to decide
  what state crosses over — i.e. it still needs an ash, plus a traffic
  switch. A legitimate evolution of this design, out of scope for the
  simulation.
- **Immutable infrastructure / cattle-not-pets.** The closest real-world
  relative: replace instances rather than repair them. Phoenix differs
  in making the replacement whole-fleet, scheduled, and total, and in
  naming the survivor set explicitly.

## 13. Operational checklist (for any real adoption)

1. Enumerate the ash; get it reviewed like a schema change.
2. Prove rebirth from ash alone in a staging environment, repeatedly.
3. Measure warmup cost against real downstreams; add herd defences.
4. Protect and sign the ash; rehearse ash rollback.
5. Cap burn frequency; audit every burn; authenticate any trigger.
6. Start with a long cycle; shorten only on measured rot evidence.
7. Publish the losing scenarios internally too. If phoenix is not
   winning anywhere, stop burning.

## References

- `CONTRACT.md` — the binding build contract for this repository
  (policies, scenarios, core API, slice responsibilities).
- `bench/bench.py` — benchmark harness implementing §10.
- `bin/phoenix` — CLI: `demo`, `bench`, `sim`.
- RFC 2119 — requirement keywords, borrowed for readability.
