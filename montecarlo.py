"""
Monte Carlo risk engine — stochastic shock paths over the remaining hold period.

The deterministic engine in simulation.py answers "what happened". This module
answers "what could happen": it samples forward macro paths and discrete event
shocks, pushes each path through the *same* transmission operators the live
engine uses (sim.apply_macro / sim.apply_alert), and returns the resulting
distribution of exit MOIC and IRR.

Design notes
────────────
Diffusion    Each of the 4 macro factors follows a discretised Ornstein–Uhlenbeck
             process, mean-reverting to its long-run level (sim.MACRO_BASELINE).
             Innovations are correlated via Cholesky factorisation of a 4×4
             correlation matrix, so rates and inflation co-move and confidence
             falls as unemployment rises — shocking them independently would
             understate tail risk badly.

Jumps        Discrete events (the professor's "market alerts") arrive as a
             Poisson process. Severity is drawn from the same shock families the
             live engine classifies, scaled by a lognormal magnitude factor.
             Diffusion alone produces far too thin a left tail for a levered
             asset; the jump component is what generates realistic impairments.

Valuation    Exit multiple is itself stochastic (normal around the entry
             multiple + spread). In real PE, multiple expansion/compression is
             typically the single largest driver of return dispersion, so
             holding it fixed would make the model look far less risky than it is.

Variance     Antithetic variates: every path is run twice, once with the drawn
reduction    normals and once with their negation (and the jump uniform u → 1−u).
             Each pair mean is treated as one independent observation, so the
             reported standard error is honest rather than flattered.

Reproducible A seeded PRNG means an identical (state, seed) pair reproduces the
             identical distribution — the same guarantee the deterministic
             engine gives.
"""

import math
import random

import simulation as sim

# ─────────────────────────────────────────────────────────────────────────────
#  Calibration
# ─────────────────────────────────────────────────────────────────────────────

FACTORS = ["interest_rate", "inflation_rate", "unemployment_rate", "consumer_confidence"]

# Weekly volatility of each factor (pp/week; points/week for confidence).
SIGMA = {
    "interest_rate": 0.10,
    "inflation_rate": 0.14,
    "unemployment_rate": 0.08,
    "consumer_confidence": 1.60,
}

# Weekly mean-reversion speed toward the anchor.
KAPPA = {
    "interest_rate": 0.05,
    "inflation_rate": 0.07,
    "unemployment_rate": 0.04,
    "consumer_confidence": 0.06,
}

# Reverting fully to MACRO_BASELINE would mean the model always forecasts a
# complete recovery from any stressed economy — it would price a 9% policy rate
# as a guaranteed tailwind. Real macro conditions are persistent, so the process
# reverts to a blend that is mostly today's level:
#     anchor = w·(today) + (1−w)·(long-run baseline)
# With w = 0.70 a shock decays only partially over a 10-week hold, which keeps
# the downside honest.
ANCHOR_WEIGHT = 0.70

# Correlation of the innovations. Order matches FACTORS.
#   rate ↔ inflation   +  (policy responds to prices)
#   rate ↔ confidence  −  (tighter money, weaker sentiment)
#   unemp ↔ confidence −  (jobs drive sentiment)
CORR = [
    [1.00,  0.55,  0.15, -0.25],
    [0.55,  1.00,  0.10, -0.40],
    [0.15,  0.10,  1.00, -0.55],
    [-0.25, -0.40, -0.55, 1.00],
]

# Discrete event process.
JUMP_LAMBDA = 0.25        # expected alerts per week (≈2.5 over a 10-week hold)
JUMP_SECTOR_HIT = 0.55    # P(an alert is scoped to this company's sector)

# Shock families an alert can draw from, with the base magnitudes the live
# engine's ALERT_RULES use. Weight = relative frequency.
JUMP_FAMILIES = [
    (0.22, "Supply chain / input costs", {"cogs_pct": 4.0}),
    (0.16, "Labour and wage pressure", {"sga_pct": 6.0}),
    (0.18, "Demand weakness", {"revenue_pct": -3.0}),
    (0.14, "Credit spread widening", {"interest_pct": 10.0}),
    (0.10, "Regulatory / litigation", {"sga_pct": 3.0}),
    (0.20, "Favourable tailwind", {"revenue_pct": 2.0, "margin_pts": 0.5}),
]

# Lognormal severity multiplier: median 1.0, meaningful right tail.
JUMP_SEVERITY_SIGMA = 0.45

# Exit multiple uncertainty (turns of EBITDA).
EXIT_MULT_SPREAD = 1.0    # mean premium to entry multiple
EXIT_MULT_SIGMA = 0.90    # sd of the realised exit multiple
EXIT_MULT_FLOOR = 3.0

DEFAULT_PATHS = 2000
MAX_PATHS = 20000


# ─────────────────────────────────────────────────────────────────────────────
#  Linear algebra / statistics helpers (stdlib only — no numpy dependency)
# ─────────────────────────────────────────────────────────────────────────────

def _cholesky(A):
    """Lower-triangular L with L·Lᵀ = A. Nudges the diagonal if A is only
    borderline positive-definite, which a hand-specified correlation matrix
    can be."""
    n = len(A)
    L = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i + 1):
            s = sum(L[i][k] * L[j][k] for k in range(j))
            if i == j:
                v = A[i][i] - s
                L[i][j] = math.sqrt(v if v > 1e-12 else 1e-12)
            else:
                L[i][j] = (A[i][j] - s) / L[j][j]
    return L


_CHOL = _cholesky(CORR)


def _correlate(z):
    """Turn 4 iid standard normals into correlated ones."""
    return [sum(_CHOL[i][k] * z[k] for k in range(i + 1)) for i in range(len(z))]


def percentile(sorted_vals, p):
    """Linear-interpolated percentile of an already-sorted list."""
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    idx = (len(sorted_vals) - 1) * (p / 100.0)
    lo = int(math.floor(idx))
    hi = int(math.ceil(idx))
    if lo == hi:
        return sorted_vals[lo]
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (idx - lo)


def _mean(xs):
    return sum(xs) / len(xs) if xs else 0.0


def _stdev(xs):
    if len(xs) < 2:
        return 0.0
    m = _mean(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))


# ─────────────────────────────────────────────────────────────────────────────
#  Single path
# ─────────────────────────────────────────────────────────────────────────────

def _draw_jump(rng, sector, flip=False):
    """Sample a discrete event shock, or None if the company is out of scope."""
    u = rng.random()
    if flip:
        u = 1.0 - u
    cum = 0.0
    total = sum(w for w, _, _ in JUMP_FAMILIES)
    pick = u * total
    for w, name, fx in JUMP_FAMILIES:
        cum += w
        if pick <= cum:
            family = (name, fx)
            break
    else:
        family = (JUMP_FAMILIES[-1][1], JUMP_FAMILIES[-1][2])

    # sector scoping — an alert that misses this company's sector does nothing
    if rng.random() > JUMP_SECTOR_HIT:
        return None, family[0]

    sev = math.exp(rng.gauss(0.0, JUMP_SEVERITY_SIGMA))
    return {k: v * sev for k, v in family[1].items()}, family[0]


def _run_path(state0, sector, weeks, macro0, rng, normals, jump_flip=False):
    """Push one sampled shock path through the deterministic engine.

    `normals` is a pre-drawn list of 4-vectors so the antithetic twin can be run
    with exactly the negated innovations.
    """
    s = dict(state0)
    macro = dict(macro0)
    ebitda_path = []
    n_jumps = 0

    # Persistent anchor: mostly where conditions are today, partly the long-run
    # level. Computed once from the starting macro, not re-based each week.
    anchor = {
        f: ANCHOR_WEIGHT * macro0.get(f, sim.MACRO_BASELINE[f])
           + (1.0 - ANCHOR_WEIGHT) * sim.MACRO_BASELINE[f]
        for f in FACTORS
    }

    for w in range(weeks):
        # ── diffusion: correlated OU step on each macro factor ──
        z = _correlate(normals[w])
        new_macro = {}
        for i, f in enumerate(FACTORS):
            x = macro.get(f, sim.MACRO_BASELINE[f])
            x_next = x + KAPPA[f] * (anchor[f] - x) + SIGMA[f] * z[i]
            new_macro[f] = x_next

        # floors so a sampled path stays economically sensible
        new_macro["interest_rate"] = max(0.0, new_macro["interest_rate"])
        new_macro["unemployment_rate"] = max(1.0, new_macro["unemployment_rate"])
        new_macro["consumer_confidence"] = max(20.0, new_macro["consumer_confidence"])

        delta = {f: new_macro[f] - macro.get(f, sim.MACRO_BASELINE[f]) for f in FACTORS}
        sim.apply_macro(s, sector, delta)
        macro = new_macro

        # ── jumps: Poisson-arriving discrete events ──
        if rng.random() < (1.0 - math.exp(-JUMP_LAMBDA)):
            fx, _name = _draw_jump(rng, sector, flip=jump_flip)
            if fx:
                sim.apply_alert(s, fx, sign=1)
                n_jumps += 1

        ebitda_path.append(s["ebitda"])

    # ── stochastic exit multiple ──
    base_mult = s.get("exit_multiple_override") or s.get("entry_multiple", 8)
    prem = s.get("exit_prem", 0.0)
    mult = rng.gauss(base_mult + EXIT_MULT_SPREAD + prem, EXIT_MULT_SIGMA)
    mult = max(EXIT_MULT_FLOOR, mult)

    tev = s["ebitda"] * mult
    exit_equity = max(0.0, tev - s["debt"])
    entry_equity = s.get("entry_equity", 1.0) or 1.0
    moic = exit_equity / entry_equity
    irr = (moic ** (1.0 / sim.SIM_HORIZON_YEARS) - 1.0) if moic > 0 else -1.0

    return {
        "moic": moic, "irr": irr, "mult": mult,
        "ebitda": s["ebitda"], "health": s["health"], "leverage": s["leverage"],
        "ebitda_path": ebitda_path, "jumps": n_jumps,
    }


# ─────────────────────────────────────────────────────────────────────────────
#  Simulation
# ─────────────────────────────────────────────────────────────────────────────

def simulate(state, sector, weeks, paths=DEFAULT_PATHS, seed=None, macro=None):
    """Run `paths` antithetic-paired shock paths over `weeks` remaining weeks.

    Returns the terminal MOIC/IRR distribution, downside risk metrics, an EBITDA
    percentile fan by week, and a convergence diagnostic.
    """
    weeks = max(1, int(weeks))
    paths = max(50, min(int(paths), MAX_PATHS))
    pairs = max(25, paths // 2)          # antithetic: 2 runs per pair
    rng = random.Random(seed if seed is not None else 0xC0FFEE)
    macro0 = dict(macro or sim.MACRO_BASELINE)

    moics, irrs, mults, healths, jumps = [], [], [], [], []
    pair_means = []                      # one independent observation per pair
    fan = [[] for _ in range(weeks)]

    for _ in range(pairs):
        normals = [[rng.gauss(0, 1) for _ in range(4)] for _ in range(weeks)]
        anti = [[-x for x in row] for row in normals]

        a = _run_path(state, sector, weeks, macro0, rng, normals, jump_flip=False)
        b = _run_path(state, sector, weeks, macro0, rng, anti, jump_flip=True)

        for r in (a, b):
            moics.append(r["moic"])
            irrs.append(r["irr"])
            mults.append(r["mult"])
            healths.append(r["health"])
            jumps.append(r["jumps"])
            for w, e in enumerate(r["ebitda_path"]):
                fan[w].append(e)
        pair_means.append((a["moic"] + b["moic"]) / 2.0)

    n = len(moics)
    sm = sorted(moics)
    si = sorted(irrs)

    mean_moic = _mean(moics)
    sd_moic = _stdev(moics)

    # Standard error from pair means — antithetic pairs are negatively
    # correlated, so treating all 2N runs as independent would understate it.
    se = _stdev(pair_means) / math.sqrt(len(pair_means)) if len(pair_means) > 1 else 0.0

    # Downside: expected shortfall (CVaR) is the mean of the worst 5% of paths.
    tail_n = max(1, int(0.05 * n))
    cvar5 = _mean(sm[:tail_n])

    # Deterministic reference: the no-shock projection the profile already shows.
    base = sim.exit_projection(dict(state))

    hist_lo, hist_hi = percentile(sm, 1), percentile(sm, 99)
    if hist_hi <= hist_lo:
        hist_hi = hist_lo + 1e-6
    bins = 24
    counts = [0] * bins
    width = (hist_hi - hist_lo) / bins
    for m in moics:
        if m < hist_lo or m > hist_hi:
            continue
        k = min(bins - 1, int((m - hist_lo) / width))
        counts[k] += 1

    return {
        "paths": n,
        "weeks": weeks,
        "seed": seed if seed is not None else 0xC0FFEE,

        "moic": {
            "mean": round(mean_moic, 3),
            "median": round(percentile(sm, 50), 3),
            "sd": round(sd_moic, 3),
            "p5": round(percentile(sm, 5), 3),
            "p10": round(percentile(sm, 10), 3),
            "p25": round(percentile(sm, 25), 3),
            "p75": round(percentile(sm, 75), 3),
            "p90": round(percentile(sm, 90), 3),
            "p95": round(percentile(sm, 95), 3),
            "deterministic": base["moic"],
        },
        "irr": {
            "mean": round(_mean(irrs), 3),
            "median": round(percentile(si, 50), 3),
            "p5": round(percentile(si, 5), 3),
            "p25": round(percentile(si, 25), 3),
            "p75": round(percentile(si, 75), 3),
            "p95": round(percentile(si, 95), 3),
            "deterministic": base["irr"],
        },
        "risk": {
            # P(returning less than invested equity)
            "prob_loss": round(sum(1 for m in moics if m < 1.0) / n, 4),
            # P(losing at least half the equity)
            "prob_impair": round(sum(1 for m in moics if m < 0.5) / n, 4),
            # P(equity wiped out at exit)
            "prob_wipeout": round(sum(1 for m in moics if m <= 0.0) / n, 4),
            # P(doubling)
            "prob_2x": round(sum(1 for m in moics if m >= 2.0) / n, 4),
            "cvar_5": round(cvar5, 3),
            "volatility": round(sd_moic, 3),
            # excess return per unit of dispersion
            "return_risk": round((mean_moic - 1.0) / sd_moic, 3) if sd_moic > 1e-9 else 0.0,
            "avg_events": round(_mean(jumps), 2),
            "median_health": round(percentile(sorted(healths), 50), 1),
        },
        "convergence": {
            "std_error": round(se, 4),
            # 95% CI half-width on the mean MOIC
            "ci95": round(1.96 * se, 4),
            "pairs": len(pair_means),
        },
        "fan": [
            {
                "week": w + 1,
                "p10": round(percentile(sorted(col), 10), 2),
                "p50": round(percentile(sorted(col), 50), 2),
                "p90": round(percentile(sorted(col), 90), 2),
            }
            for w, col in enumerate(fan)
        ],
        "histogram": {
            "lo": round(hist_lo, 3),
            "hi": round(hist_hi, 3),
            "counts": counts,
        },
    }
