"use strict";
/* Phoenix Protocol demo: in-browser simulation mirroring CONTRACT.md rules.
   Not byte-identical to the Python core; bench numbers are authoritative.
   Same seeded rot trace for every policy. Zero external resources. */

var REPLICAS = 12, TICKS = 360, CYCLE = 120, SEED = 42;
var BURN_TICKS = 6, ASH_TICKS = 4, WARMUP_TICKS = 12;
var FAIL_ROT = 1.0, ROLLING_KEEP = 0.35, ROLLING_DOWN = 3;
var ASH_BYTES = 4096, STATE_BYTES_PER_REPLICA = 48 * 1024 * 1024;

var SCENARIOS = {
  clean:        { rotRate: 0.0001, burstProb: 0,    burstSize: 0,    ashPoison: 0,
    desc: "Clean: rot is near zero. Phoenix still pays burn downtime and warmup — watch it lose." },
  slow_rot:     { rotRate: 0.0035, burstProb: 0,    burstSize: 0,    ashPoison: 0,
    desc: "Slow rot: corruption creeps in steadily. Rolling restarts may be enough; phoenix resets fully but pays downtime." },
  fast_rot:     { rotRate: 0.009,  burstProb: 0,    burstSize: 0,    ashPoison: 0,
    desc: "Fast rot: replicas cross the failure threshold quickly if never restarted; partial rolling clears may not keep up." },
  bursty:       { rotRate: 0.002,  burstProb: 0.02, burstSize: 0.18, ashPoison: 0,
    desc: "Bursty rot: mostly slow, with sudden corruption bursts hitting individual replicas." },
  poisoned_ash: { rotRate: 0.006,  burstProb: 0,    burstSize: 0,    ashPoison: 0.55,
    desc: "Poisoned ash: the ash seed itself sometimes carries corruption, so phoenix rebirth starts at rot 0.40 instead of clean." }
};
var POLICY_LABEL = { never: "Never restart", rolling: "Rolling restart", phoenix: "Phoenix burn" };

function mulberry32(seed) {
  var a = seed >>> 0;
  return function () {
    a = (a + 0x6D2B79F5) >>> 0;
    var t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/* One seeded trace, shared by all policies: uniform rolls per tick/replica,
   plus ash-poison rolls per burn/replica. Scenario params interpret the rolls. */
function makeTrace(seed) {
  var rnd = mulberry32(seed), u = [], t, i;
  for (t = 0; t < TICKS; t++) { u.push([]); for (i = 0; i < REPLICAS; i++) u[t].push([rnd(), rnd()]); }
  var prnd = mulberry32(seed + 7), poison = [], b;
  for (b = 0; b < Math.ceil(TICKS / CYCLE) + 1; b++) {
    poison.push([]); for (i = 0; i < REPLICAS; i++) poison[b].push(prnd());
  }
  return { u: u, poison: poison };
}
var TRACE = makeTrace(SEED);

function newSim(policy, scenarioName) {
  var replicas = [], i;
  for (i = 0; i < REPLICAS; i++) replicas.push({ rot: 0, failed: false, downUntil: -1, state: "clean" });
  return {
    policy: policy, scenario: scenarioName, tick: 0, replicas: replicas,
    phase: "serving", served: 0, demand: 0, burns: 0, restarts: 0,
    downtime: 0, warmupLoss: 0, ashBytes: 0, discardedBytes: 0,
    rotSum: 0, history: [], done: false
  };
}

function meanRot(sim) {
  var s = 0, i;
  for (i = 0; i < REPLICAS; i++) s += sim.replicas[i].rot;
  return s / REPLICAS;
}

function step(sim) {
  if (sim.done) return sim;
  var sc = SCENARIOS[sim.scenario], t = sim.tick, i, r;
  var pos = t % CYCLE;
  var burning = false, ash = false, warmup = 0; /* warmup: 0 none, else ramp 0..1 */

  if (sim.policy === "phoenix" && t >= CYCLE) { /* first burn at tick CYCLE */
    if (pos === 0) { /* burn starts */
      sim.burns++;
      sim.ashBytes += ASH_BYTES;
      sim.discardedBytes += REPLICAS * STATE_BYTES_PER_REPLICA;
    }
    if (pos < BURN_TICKS) burning = true;
    else if (pos < BURN_TICKS + ASH_TICKS) ash = true;
    else if (pos < BURN_TICKS + ASH_TICKS + WARMUP_TICKS)
      warmup = (pos - BURN_TICKS - ASH_TICKS + 1) / WARMUP_TICKS;
    if (pos === BURN_TICKS + ASH_TICKS) { /* rebirth: rot reset, maybe poisoned */
      var burnIdx = Math.floor(t / CYCLE) - 1;
      for (i = 0; i < REPLICAS; i++) {
        r = sim.replicas[i];
        r.failed = false;
        r.rot = (TRACE.poison[burnIdx] && TRACE.poison[burnIdx][i] < sc.ashPoison) ? 0.40 : 0;
      }
    }
  }

  if (sim.policy === "rolling") {
    for (i = 0; i < REPLICAS; i++) {
      var offset = Math.floor(i * CYCLE / REPLICAS);
      if (t > 0 && pos === offset && !sim.replicas[i].failed) {
        sim.replicas[i].downUntil = t + ROLLING_DOWN;
        sim.restarts++;
      }
      if (sim.replicas[i].downUntil === t) sim.replicas[i].rot *= ROLLING_KEEP; /* partial clear */
    }
  }

  var capacity = 0, anyDown = false;
  for (i = 0; i < REPLICAS; i++) {
    r = sim.replicas[i];
    var down = burning || ash || t < r.downUntil;
    if (r.rot >= FAIL_ROT && !burning && !ash) r.failed = true;
    if (down) {
      r.state = burning ? "burning" : ash ? "ash" : "restarting";
      sim.downtime++; anyDown = true;
    } else if (r.failed) {
      r.state = "failed"; sim.downtime++;
    } else {
      var cap = Math.max(0, 1 - 0.65 * r.rot);
      if (warmup > 0) {
        var ramp = 0.25 + 0.75 * warmup;
        sim.warmupLoss += (1 - ramp);
        cap *= ramp; r.state = "warming up";
      } else {
        r.state = r.rot < 0.15 ? "clean" : r.rot < 0.6 ? "rotting" : "badly rotten";
      }
      capacity += cap;
      /* rot accumulates from the shared seeded trace */
      var rolls = TRACE.u[t][i];
      r.rot += sc.rotRate * (0.4 + 1.2 * rolls[0]) +
               (rolls[1] < sc.burstProb ? sc.burstSize : 0);
    }
  }

  var avail = capacity / REPLICAS;
  sim.served += avail; sim.demand += 1;
  sim.rotSum += meanRot(sim);
  sim.phase = burning ? "burning" : ash ? "ash" :
    warmup > 0 ? "rebirth (warmup)" :
    anyDown ? "rolling restart in progress" :
    sim.replicas.some(function (x) { return x.failed; }) ? "serving, some replicas failed" :
    meanRot(sim) > 0.35 ? "serving, rot degrading capacity" : "serving";
  sim.history.push({ tick: t, rot: meanRot(sim), avail: avail, phase: sim.phase });
  sim.tick++;
  if (sim.tick >= TICKS) sim.done = true;
  return sim;
}

function summary(policy, scenarioName) {
  var sim = newSim(policy, scenarioName);
  while (!sim.done) step(sim);
  return {
    policy: policy, availability: sim.served / sim.demand,
    meanRot: sim.rotSum / TICKS, burns: sim.burns, restarts: sim.restarts,
    downtime: sim.downtime
  };
}

/* ---------- UI ---------- */
var $ = function (id) { return document.getElementById(id); };
var reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
var sim = null, timer = null, playing = false;

function currentPolicy() {
  return document.querySelector('input[name="policy"]:checked').value;
}
function fmtBytes(n) {
  if (!n) return "—";
  return (n / 1024).toFixed(0) + " KiB ash kept / " +
         (sim.discardedBytes / (1024 * 1024)).toFixed(0) + " MiB discarded";
}

function renderCompare() {
  var scenario = $("scenario").value, tbody = $("compare").querySelector("tbody");
  tbody.innerHTML = "";
  ["never", "rolling", "phoenix"].forEach(function (p) {
    var s = summary(p, scenario), tr = document.createElement("tr");
    if (p === currentPolicy()) tr.setAttribute("aria-current", "true");
    [POLICY_LABEL[p], (s.availability * 100).toFixed(1) + "%", s.meanRot.toFixed(3),
     String(s.burns), String(s.restarts), String(s.downtime) + " replica-ticks"]
      .forEach(function (v, j) {
        var td = document.createElement(j === 0 ? "th" : "td");
        if (j === 0) td.setAttribute("scope", "row");
        td.textContent = v; tr.appendChild(td);
      });
    tbody.appendChild(tr);
  });
}

function draw() {
  var cv = $("stage"), ctx = cv.getContext("2d"), W = cv.width, H = cv.height;
  ctx.fillStyle = "#1d1712"; ctx.fillRect(0, 0, W, H);
  ctx.fillStyle = "#f3ead9"; ctx.font = "bold 20px system-ui, sans-serif";
  var banner = POLICY_LABEL[sim.policy] + " — " + sim.phase.toUpperCase() +
               "  ·  tick " + sim.tick + " / " + TICKS;
  ctx.fillText(banner, 20, 32);
  if (sim.phase === "ash") {
    ctx.font = "15px system-ui, sans-serif"; ctx.fillStyle = "#c9b99b";
    ctx.fillText("Ash seed only: config · schema version · identity keys · checkpoint pointer. Everything else died.", 20, 56);
  }
  var cols = 6, tw = (W - 40 - (cols - 1) * 12) / cols, th = 104, x0 = 20, y0 = 70;
  sim.replicas.forEach(function (r, i) {
    var x = x0 + (i % cols) * (tw + 12), y = y0 + Math.floor(i / cols) * (th + 12);
    var col = r.state === "failed" ? "#d94f3d" :
      (r.state === "burning" || r.state === "ash" || r.state === "restarting") ? "#6b5d4f" :
      r.state === "warming up" ? "#e8c547" :
      r.rot < 0.15 ? "#8fbf6f" : r.rot < 0.6 ? "#f2a541" : "#e86a2c";
    ctx.fillStyle = "#2a211a"; ctx.fillRect(x, y, tw, th);
    ctx.strokeStyle = col; ctx.lineWidth = 3; ctx.strokeRect(x, y, tw, th);
    ctx.fillStyle = "#f3ead9"; ctx.font = "bold 15px system-ui, sans-serif";
    ctx.fillText("R" + (i + 1), x + 10, y + 24);
    ctx.font = "13px system-ui, sans-serif"; ctx.fillStyle = "#c9b99b";
    ctx.fillText(r.state, x + 10, y + 44);
    /* rot bar */
    ctx.fillStyle = "#171310"; ctx.fillRect(x + 10, y + 58, tw - 20, 12);
    ctx.fillStyle = col;
    ctx.fillRect(x + 10, y + 58, (tw - 20) * Math.min(1, r.rot), 12);
    ctx.fillStyle = "#c9b99b"; ctx.font = "12px system-ui, sans-serif";
    ctx.fillText("rot " + r.rot.toFixed(2), x + 10, y + 90);
    if (r.state === "failed") {
      ctx.strokeStyle = "#d94f3d"; ctx.lineWidth = 4;
      ctx.beginPath(); ctx.moveTo(x + tw - 34, y + 10); ctx.lineTo(x + tw - 12, y + 32);
      ctx.moveTo(x + tw - 12, y + 10); ctx.lineTo(x + tw - 34, y + 32); ctx.stroke();
    }
    if (r.state === "burning") { /* static flame triangles; no flicker */
      ctx.fillStyle = "#e86a2c";
      for (var f = 0; f < 3; f++) {
        var fx = x + 18 + f * (tw - 36) / 2;
        ctx.beginPath(); ctx.moveTo(fx - 9, y + th - 8); ctx.lineTo(fx, y + th - 42);
        ctx.lineTo(fx + 9, y + th - 8); ctx.closePath(); ctx.fill();
      }
    }
    if (r.state === "ash") {
      ctx.fillStyle = "#9a8b78";
      ctx.beginPath(); ctx.ellipse(x + tw / 2, y + th - 16, tw / 3, 10, 0, 0, Math.PI * 2); ctx.fill();
    }
  });
  /* history chart */
  var cy = y0 + 2 * (th + 12) + 18, ch = H - cy - 34, cw = W - 70;
  ctx.strokeStyle = "#4a3a2c"; ctx.lineWidth = 1; ctx.strokeRect(50, cy, cw, ch);
  ctx.fillStyle = "#c9b99b"; ctx.font = "12px system-ui, sans-serif";
  ctx.fillText("mean rot", 50, cy - 6);
  ctx.fillStyle = "#8fbf6f"; ctx.fillText("availability", 130, cy - 6);
  function line(key, color, max) {
    if (sim.history.length < 2) return;
    ctx.strokeStyle = color; ctx.lineWidth = 2; ctx.beginPath();
    sim.history.forEach(function (h, idx) {
      var px = 50 + cw * h.tick / TICKS, py = cy + ch - ch * Math.min(1, h[key] / max);
      if (idx === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
    });
    ctx.stroke();
  }
  line("rot", "#f2a541", 1); line("avail", "#8fbf6f", 1);
  ctx.fillStyle = "#c9b99b";
  ctx.fillText("tick 0", 50, cy + ch + 18);
  ctx.fillText("tick " + TICKS, 50 + cw - 52, cy + ch + 18);
}

function render() {
  draw();
  var alive = sim.replicas.filter(function (r) { return !r.failed; }).length;
  $("c-tick").textContent = sim.tick + " / " + TICKS;
  $("c-phase").textContent = sim.phase;
  $("c-avail").textContent = sim.demand ?
    (100 * sim.served / sim.demand).toFixed(1) + "% of demand served" : "—";
  $("c-rot").textContent = meanRot(sim).toFixed(3);
  $("c-alive").textContent = alive + " of " + REPLICAS;
  $("c-burns").textContent = sim.burns;
  $("c-restarts").textContent = sim.restarts;
  $("c-down").textContent = sim.downtime;
  $("c-warm").textContent = sim.warmupLoss.toFixed(1);
  $("c-ash").textContent = fmtBytes(sim.ashBytes);
  $("status").textContent = "Status: " + POLICY_LABEL[sim.policy] + ", " +
    $("scenario").value.replace(/_/g, " ") + " scenario, tick " + sim.tick +
    " — phase: " + sim.phase + "; mean rot " + meanRot(sim).toFixed(2) +
    "; " + alive + " of " + REPLICAS + " replicas alive" +
    (sim.done ? ". Run complete — press Reset or Play to replay." : ".");
  $("play").textContent = sim.done ? "Replay" : playing ? "Pause" : "Play";
}

function reset() {
  sim = newSim(currentPolicy(), $("scenario").value);
  $("scenario-desc").textContent = SCENARIOS[$("scenario").value].desc;
  renderCompare(); render();
}
function setPlaying(on) {
  playing = on;
  if (timer) { clearInterval(timer); timer = null; }
  if (on) timer = setInterval(function () {
    step(sim); render();
    if (sim.done) setPlaying(false);
  }, 90);
  render();
}

document.querySelectorAll('input[name="policy"]').forEach(function (el) {
  el.addEventListener("change", function () { reset(); });
});
$("scenario").addEventListener("change", function () { reset(); });
$("play").addEventListener("click", function () {
  if (sim.done) { reset(); setPlaying(true); }
  else setPlaying(!playing);
});
$("step").addEventListener("click", function () { setPlaying(false); step(sim); render(); });
$("reset").addEventListener("click", function () { reset(); });

/* init after first paint so the loading state is real */
requestAnimationFrame(function () {
  reset();
  var loading = $("loading");
  if (loading) loading.remove();
  if (!reducedMotion) setPlaying(true); else render();
});

/* test hook */
window.__phoenix = {
  getSim: function () { return sim; },
  summary: summary, scenarios: Object.keys(SCENARIOS)
};
