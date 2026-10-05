"""
PE Simulation engine — Phase 1.

Pure, DB-agnostic logic:
  • Per-holding financial state (a plain dict) initialized from a company.
  • 14-rule Macro Transmission Matrix (admin macro deltas -> company line items).
  • 23-lever student Decision Catalog with structured effects, cost, lag, prereqs.
  • Functions to validate prereqs, roll costs/magnitudes, and apply effects.

The engine never touches the database. main.py loads state dicts from Postgres,
calls these functions, and saves the results back. That keeps the mechanics
unit-testable in isolation.
"""

import re
import random

# ─────────────────────────────────────────────────────────────────────────────
#  Simulation clock — 12 calendar weeks
#     clock 0,1        → onboarding O1, O2   (no investment capability)
#     clock 2..11      → live weeks W1..W10
#  All hold/exit math runs off the live clock only.
# ─────────────────────────────────────────────────────────────────────────────

ONBOARDING_WEEKS = 2
LIVE_WEEKS = 10
MAX_CLOCK = ONBOARDING_WEEKS + LIVE_WEEKS - 1          # 11

INVEST_OPEN_WEEK, INVEST_CLOSE_WEEK = 1, 3             # Phase 2
HOLD_ONLY_WEEK = 4                                     # Phase 3 opens, no exits
EXIT_OPEN_WEEK = 5                                     # exit window W5..W10
ACQUISITIONS_PER_WEEK = 2                              # per team, non-cumulative
MAX_INVESTMENTS = 6                                    # fund investment ceiling
COMMITTED_CAPITAL = 500.0                              # $M, not expandable

# Vintage is set by the week the deal closed. Units are WEEKS.
VINTAGE_RULES = {
    1: {"name": "Vintage I", "min_hold": 4, "max_hold": 9},
    2: {"name": "Vintage II", "min_hold": 3, "max_hold": 8},
    3: {"name": "Vintage III", "min_hold": 2, "max_hold": 7},
}


def live_week(clock):
    """Live week number (1..10); 0 during onboarding."""
    return 0 if clock < ONBOARDING_WEEKS else clock - ONBOARDING_WEEKS + 1


def week_label(clock):
    return f"O{clock + 1}" if clock < ONBOARDING_WEEKS else f"W{live_week(clock)}"


def phase_of(clock):
    """(number, name, description) for the current clock position."""
    lw = live_week(clock)
    if lw == 0:
        return (1, "Onboarding", "Orientation and investment thesis — no transactions")
    if lw <= INVEST_CLOSE_WEEK:
        return (2, "Investment period", "Acquisitions execute this window only")
    return (3, "Hold, value creation and exit",
            "Hold only" if lw == HOLD_ONLY_WEEK else "Exit window open")


def can_invest(clock):
    return INVEST_OPEN_WEEK <= live_week(clock) <= INVEST_CLOSE_WEEK


def can_exit(clock):
    return live_week(clock) >= EXIT_OPEN_WEEK


def vintage_for(close_week):
    """Vintage rules for a deal that closed in the given live week."""
    return VINTAGE_RULES.get(int(close_week or 0))


def hold_weeks(close_week, clock):
    """Weeks held. A deal closes at week-END, so hold accrues from the next week."""
    lw = live_week(clock)
    if not close_week or lw <= close_week:
        return 0
    return lw - int(close_week)


def exit_status(close_week, clock):
    """Exit eligibility for a position. Returns a dict the UI can render directly."""
    v = vintage_for(close_week)
    lw = live_week(clock)
    held = hold_weeks(close_week, clock)
    if not v:
        return {"vintage": None, "held": held, "eligible": False,
                "reason": "No vintage recorded", "min_hold": None, "max_hold": None,
                "exit_from": None, "must_exit_by": None, "at_max": False}

    exit_from = max(EXIT_OPEN_WEEK, int(close_week) + v["min_hold"])
    must_by = min(LIVE_WEEKS, int(close_week) + v["max_hold"])
    at_max = held >= v["max_hold"]

    if lw < HOLD_ONLY_WEEK:
        reason = "Investment period — exits closed"
    elif lw == HOLD_ONLY_WEEK:
        reason = "W4 is hold-only"
    elif held < v["min_hold"]:
        reason = f"Minimum hold {v['min_hold']} weeks (held {held})"
    else:
        reason = ""

    return {
        "vintage": v["name"], "held": held,
        "min_hold": v["min_hold"], "max_hold": v["max_hold"],
        "exit_from": exit_from, "must_exit_by": must_by,
        "at_max": at_max,
        "eligible": (reason == "" and can_exit(clock)),
        "reason": reason,
    }


# Reference macro conditions. Company figures in the database are taken to be
# "as reported" under these conditions; deltas from here drive all transmission.
MACRO_BASELINE = {
    "interest_rate": 5.5,
    "inflation_rate": 3.5,
    "unemployment_rate": 4.5,
    "consumer_confidence": 85,
}

# ─────────────────────────────────────────────────────────────────────────────
#  Helpers
# ─────────────────────────────────────────────────────────────────────────────

def parse_money(v):
    if isinstance(v, (int, float)):
        return float(v)
    m = re.findall(r"-?\d+\.?\d*", str(v or ""))
    return float(m[0]) if m else 0.0


def clamp(n, lo, hi):
    return max(lo, min(hi, n))


# Company sector -> capability flags used by the transmission matrix.
def sector_flags(sector):
    s = (sector or "").upper()
    is_mfg = "MANUFACTUR" in s
    is_tech = "TECH" in s
    is_consumer = "CONSUMER" in s or "RETAIL" in s
    is_hc = "HEALTH" in s
    is_pbs = "PROF" in s or "BUSINESS SERVICES" in s
    return {
        "mfg": is_mfg, "tech": is_tech, "consumer": is_consumer,
        "hc": is_hc, "pbs": is_pbs,
        "b2c": is_consumer,
        "b2b": not is_consumer,
    }


# ─────────────────────────────────────────────────────────────────────────────
#  Financial state
# ─────────────────────────────────────────────────────────────────────────────
#
# A holding's state is a flat dict of $M line items + ratios + health.
# Drivers (revenue, cogs, sga, da, interest, debt, capex, nwc, cash, health)
# are stored; everything else (ebitda, margin, leverage, coverage, fcf, net) is
# recomputed by `recompute()` so the model stays internally consistent.

# Sector → entry EBITDA multiple (for acquisition equity + exit projection).
SECTOR_MULTIPLE = {
    "TECH / IT": 10, "HEALTHCARE": 9, "CONSUMER & RETAIL": 7,
    "MANUFACTURING": 6, "PROF / BUSINESS SERVICES": 8,
}

TAX_RATE = 0.21


def sector_multiple(sector):
    return SECTOR_MULTIPLE.get((sector or "").upper(), 8)


def init_state(company, macro):
    rev = parse_money(company.get("revenue"))
    ebitda = parse_money(company.get("ebitda"))
    if rev <= 0:
        rev = max(ebitda / 0.15, 1.0)

    cogs = rev * 0.635             # ~36.5% gross margin (consumer-style cost base)
    gross = rev - cogs
    sga = max(0.1, gross - ebitda)  # so EBITDA = rev - cogs - sga
    da = rev * 0.05
    debt = ebitda * 2.0             # start at ~2.0x leverage
    rate = (macro.get("interest_rate", 5.5) / 100.0) + 0.08  # levered-deal spread
    interest = max(0.1, debt * rate)  # coverage ≈ 3.5–4.0x
    capex = rev * 0.045
    nwc = rev * 0.01
    cash = rev * 0.08

    score = float(company.get("score") or 60)
    entry_mult = sector_multiple(company.get("sector"))
    entry_tev = ebitda * entry_mult
    entry_equity = max(1.0, entry_tev - debt)

    state = {
        "revenue": rev, "cogs": cogs, "sga": sga, "da": da,
        "interest": interest, "debt": debt, "capex": capex, "nwc": nwc,
        "cash": cash, "bad_debt": 0.0,
        # health pillar base allocation (sums to the company score)
        "bp_mom": score * 0.30, "bp_op": score * 0.25, "bp_bs": score * 0.20,
        "bp_strat": score * 0.15, "bp_esg": score * 0.10,
        "gov_bonus": 0.0,
        # anchors used to measure change since acquisition
        "base_ebitda": ebitda, "base_margin": (ebitda / rev if rev else 0.15),
        "base_leverage": (debt / ebitda if ebitda else 2.0),
        "base_coverage": (ebitda / interest if interest else 6.0),
        # exit economics
        "entry_equity": entry_equity, "entry_multiple": entry_mult, "exit_prem": 0.0,
    }
    recompute(state)
    return state


def recompute(s):
    s["ebitda"] = s["revenue"] - s["cogs"] - s["sga"]
    s["margin"] = (s["ebitda"] / s["revenue"]) if s["revenue"] else 0.0
    s["ebit"] = s["ebitda"] - s["da"]
    s["ebt"] = s["ebit"] - s["interest"]
    s["tax"] = max(0.0, s["ebt"]) * TAX_RATE
    s["net"] = s["ebt"] - s["tax"] - s["bad_debt"]
    s["fcf"] = s["net"] + s["da"] - s["capex"] - s["nwc"]
    s["leverage"] = (s["debt"] / s["ebitda"]) if s["ebitda"] > 0 else 99.0
    s["coverage"] = (s["ebitda"] / s["interest"]) if s["interest"] > 0 else 99.0

    # ── Composite Health Score (5 pillars, sum ≤ 100) ──
    base_ebitda = s.get("base_ebitda", s["ebitda"]) or s["ebitda"]
    growth = (s["ebitda"] / base_ebitda - 1.0) if base_ebitda else 0.0
    d_margin = s["margin"] - s.get("base_margin", s["margin"])
    d_lev = s.get("base_leverage", s["leverage"]) - s["leverage"]     # positive = deleveraged
    d_cov = s["coverage"] - s.get("base_coverage", s["coverage"])
    gov = s.get("gov_bonus", 0.0)

    p_mom = clamp(s.get("bp_mom", 18) + growth * 40, 0, 30)
    p_op = clamp(s.get("bp_op", 15) + d_margin * 120, 0, 25)
    p_bs = clamp(s.get("bp_bs", 12) + d_lev * 2.5 + d_cov * 0.25, 0, 20)
    p_strat = clamp(s.get("bp_strat", 9) + gov * 0.6, 0, 15)
    p_esg = clamp(s.get("bp_esg", 6) + gov * 0.4, 0, 10)

    s["p_momentum"] = p_mom
    s["p_op_quality"] = p_op
    s["p_balance_sheet"] = p_bs
    s["p_strategic"] = p_strat
    s["p_esg_gov"] = p_esg
    s["health"] = clamp(p_mom + p_op + p_bs + p_strat + p_esg, 0.0, 100.0)
    return s


# ── Financial statements derived from state (for the Company Profile) ──
def statements(s):
    rev = s["revenue"]
    income = [
        {"label": "Total Revenue", "value": rev, "bold": True, "group": "REVENUE"},
        {"label": "Cost of Goods Sold", "value": s["cogs"], "group": "OPERATING COSTS"},
        {"label": "Gross Profit", "value": rev - s["cogs"], "bold": True},
        {"label": "Gross Margin", "value": ((rev - s["cogs"]) / rev if rev else 0), "pct": True, "indent": True},
        {"label": "SG&A", "value": s["sga"]},
        {"label": "EBITDA", "value": s["ebitda"], "bold": True, "group": "EARNINGS"},
        {"label": "EBITDA Margin", "value": s["margin"], "pct": True, "indent": True},
        {"label": "D&A", "value": s["da"]},
        {"label": "EBIT", "value": s["ebit"]},
        {"label": "Interest Expense", "value": s["interest"]},
        {"label": "EBT", "value": s["ebt"]},
        {"label": "Tax (21%)", "value": s["tax"]},
        {"label": "Net Income", "value": s["net"], "bold": True},
    ]
    ar = rev * 0.13
    inv = rev * 0.10
    ppe = rev * 0.30
    total_assets = s["cash"] + ar + inv + ppe
    ap = rev * 0.08
    equity = total_assets - ap - s["debt"]
    balance = [
        {"label": "Cash", "value": s["cash"], "group": "ASSETS"},
        {"label": "Accounts Receivable", "value": ar},
        {"label": "Inventory", "value": inv},
        {"label": "PP&E, net", "value": ppe},
        {"label": "Total Assets", "value": total_assets, "bold": True},
        {"label": "Accounts Payable", "value": ap, "group": "LIABILITIES & EQUITY"},
        {"label": "Total Debt", "value": s["debt"]},
        {"label": "Shareholders' Equity", "value": equity},
        {"label": "Total Liab. & Equity", "value": ap + s["debt"] + equity, "bold": True},
    ]
    cashflow = [
        {"label": "Net Income", "value": s["net"], "group": "OPERATING"},
        {"label": "(+) D&A", "value": s["da"]},
        {"label": "(-) CapEx", "value": -s["capex"], "group": "INVESTING"},
        {"label": "(-) Change in NWC", "value": -s["nwc"]},
        {"label": "Free Cash Flow", "value": s["fcf"], "bold": True},
    ]
    return {"income": income, "balance": balance, "cashflow": cashflow}


# ── Exit projection (MOIC / IRR from acquisition equity) ──
SIM_HORIZON_YEARS = 10 / 52.0


def exit_projection(s):
    # the professor's sector multiple, when set, governs the exit range
    entry_mult = s.get("exit_multiple_override") or s.get("entry_multiple", 8)
    prem = s.get("exit_prem", 0.0)
    low = entry_mult + 0.5 + prem
    high = entry_mult + 1.5 + prem
    mid = (low + high) / 2.0
    tev = s["ebitda"] * mid
    exit_equity = max(0.0, tev - s["debt"])
    entry_equity = s.get("entry_equity", 1.0) or 1.0
    moic = exit_equity / entry_equity
    irr = (moic ** (1.0 / SIM_HORIZON_YEARS) - 1.0) if moic > 0 else -1.0
    return {
        "multiple_low": round(low, 1), "multiple_high": round(high, 1),
        "projected_tev": round(tev, 1), "moic": round(moic, 2), "irr": round(irr, 3),
        "entry_equity": round(entry_equity, 1), "exit_equity": round(exit_equity, 1),
    }


# ─────────────────────────────────────────────────────────────────────────────
#  Macro Transmission Matrix (14 rules)
# ─────────────────────────────────────────────────────────────────────────────
#
# delta = current macro − macro at previous week:
#   d_int / d_infl in percentage points, d_unemp in pp, d_conf in points.
# Ranges from the spec are applied at their midpoint for determinism.

def apply_macro(state, sector, delta):
    f = sector_flags(sector)
    d_int = delta.get("interest_rate", 0.0)
    d_infl = delta.get("inflation_rate", 0.0)
    d_unemp = delta.get("unemployment_rate", 0.0)
    d_conf = delta.get("consumer_confidence", 0.0)
    conf_u = d_conf / 5.0  # rules are per +5 pts

    notes = []

    # 1. Interest ↑ → interest expense +8–12% (mid 10%) — ALL
    if d_int:
        state["interest"] *= (1 + 0.10 * d_int)
        notes.append(f"Rates {d_int:+.1f}% → interest expense {0.10*d_int*100:+.0f}%")
    # 2. Interest ↑ → CapEx −5% — MFG, TECH
    if d_int and (f["mfg"] or f["tech"]):
        state["capex"] *= (1 - 0.05 * d_int)
    # 3. Interest ↑ → Revenue −1–2% (mid 1.5%) — CONSUMER
    if d_int and f["consumer"]:
        state["revenue"] *= (1 - 0.015 * d_int)

    # 4. Inflation ↑ → COGS +2–4% (mid 3%) — MFG, CONSUMER
    if d_infl and (f["mfg"] or f["consumer"]):
        state["cogs"] *= (1 + 0.03 * d_infl)
    # 5. Inflation ↑ → SG&A +1–2% (mid 1.5%) — ALL
    if d_infl:
        state["sga"] *= (1 + 0.015 * d_infl)
    # 6. Inflation ↑ → Revenue +0.5–1% offset (mid 0.75%) — HC, TECH (pricing power)
    if d_infl and (f["hc"] or f["tech"]):
        state["revenue"] *= (1 + 0.0075 * d_infl)

    # 7. Unemployment ↑ → Revenue −2–4% B2C / −0.5–1% B2B — CONSUMER, HC
    if d_unemp and f["consumer"]:
        state["revenue"] *= (1 - 0.03 * d_unemp)
    elif d_unemp and f["hc"]:
        state["revenue"] *= (1 - 0.0075 * d_unemp)
    # 8. Unemployment ↑ → Labor cost −1–2% (mid 1.5%) eases wage pressure — ALL
    if d_unemp:
        state["sga"] *= (1 - 0.015 * d_unemp)
    # 9. Unemployment ↑ → Bad debt +0.5% of revenue — CONSUMER, PBS
    if d_unemp and (f["consumer"] or f["pbs"]):
        state["bad_debt"] += 0.005 * state["revenue"] * d_unemp

    # 10. Consumer confidence → Revenue +1.5–3% (mid 2.25%) — CONSUMER, HC  (signed → covers rule 12)
    if conf_u and (f["consumer"] or f["hc"]):
        state["revenue"] *= (1 + 0.0225 * conf_u)
    # 11. Consumer confidence → Revenue +0.5% B2B — PBS, TECH  (signed → covers rule 12 B2B)
    if conf_u and (f["pbs"] or f["tech"]):
        state["revenue"] *= (1 + 0.005 * conf_u)

    # 13. Inflation ↑ AND Rate ↑ combined → EBITDA margin −1.5–3% (mid 2.25%) — MFG, CONSUMER
    if d_infl > 0 and d_int > 0 and (f["mfg"] or f["consumer"]):
        state["sga"] += 0.0225 * state["revenue"] * min(d_infl, d_int)
        notes.append("Inflation + rates → margin compression")

    recompute(state)
    return notes


# ─────────────────────────────────────────────────────────────────────────────
#  Teaching explanations — why a change moved this company
# ─────────────────────────────────────────────────────────────────────────────

def explain_macro(delta, sector):
    """Plain-English cause → mechanism for a macro change, scoped to the sector."""
    f = sector_flags(sector)
    out = []
    d_int = delta.get("interest_rate", 0.0)
    d_infl = delta.get("inflation_rate", 0.0)
    d_un = delta.get("unemployment_rate", 0.0)
    d_cf = delta.get("consumer_confidence", 0.0)

    if d_int:
        s = "up" if d_int > 0 else "down"
        out.append({
            "cause": f"Interest rate {d_int:+.1f} pp",
            "mechanism": f"Debt is repriced — interest expense moves ~{abs(d_int)*10:.0f}% {s} "
                         f"(≈10% per 1 pp). Coverage moves the other way.",
        })
        if f["mfg"] or f["tech"]:
            out.append({"cause": "Rates → capital budgeting",
                        "mechanism": f"Financing is tighter, so CapEx is trimmed ~{abs(d_int)*5:.0f}%."})
        if f["consumer"]:
            out.append({"cause": "Rates → consumer demand",
                        "mechanism": f"Borrowing costs bite household spending; revenue {-d_int*1.5:+.1f}%."})

    if d_infl:
        if f["mfg"] or f["consumer"]:
            out.append({"cause": f"Inflation {d_infl:+.1f} pp",
                        "mechanism": f"Input costs rise — COGS {d_infl*3:+.1f}%, compressing gross margin."})
        out.append({"cause": "Inflation → overheads",
                    "mechanism": f"Wages and overheads follow prices; SG&A {d_infl*1.5:+.1f}%."})
        if f["hc"] or f["tech"]:
            out.append({"cause": "Pricing power offset",
                        "mechanism": f"This sector can pass some cost through; revenue {d_infl*0.75:+.1f}%."})

    if d_un:
        if f["consumer"]:
            out.append({"cause": f"Unemployment {d_un:+.1f} pp",
                        "mechanism": f"B2C demand is cyclical; revenue {-d_un*3:+.1f}%."})
        elif f["hc"]:
            out.append({"cause": f"Unemployment {d_un:+.1f} pp",
                        "mechanism": f"Modest B2B/insured-demand effect; revenue {-d_un*0.75:+.1f}%."})
        out.append({"cause": "Unemployment → labour market",
                    "mechanism": f"Slack eases wage pressure; SG&A {-d_un*1.5:+.1f}%."})
        if f["consumer"] or f["pbs"]:
            out.append({"cause": "Unemployment → credit quality",
                        "mechanism": f"Bad debt rises ~{d_un*0.5:.1f}% of revenue."})

    if d_cf:
        u = d_cf / 5.0
        if f["consumer"] or f["hc"]:
            out.append({"cause": f"Consumer confidence {d_cf:+.0f} pts",
                        "mechanism": f"Discretionary demand responds; revenue {u*2.25:+.1f}%."})
        if f["pbs"] or f["tech"]:
            out.append({"cause": f"Consumer confidence {d_cf:+.0f} pts",
                        "mechanism": f"B2B pipelines follow sentiment; revenue {u*0.5:+.1f}%."})

    if d_infl > 0 and d_int > 0 and (f["mfg"] or f["consumer"]):
        out.append({"cause": "Inflation and rates together",
                    "mechanism": "Combined squeeze — an extra margin compression on top of the individual effects."})
    return out


def explain_industry(payload, sector):
    old, new = payload.get("old_status"), payload.get("status")
    mult = payload.get("multiple")
    out = []
    o = STATUS_RANK.get(str(old or "NEUTRAL").upper(), 0)
    n = STATUS_RANK.get(str(new or "NEUTRAL").upper(), 0)
    step = n - o
    if step:
        d = "improves" if step > 0 else "deteriorates"
        out.append({
            "cause": f"{payload.get('sector')} outlook {old} → {new}",
            "mechanism": f"Sector demand and pricing {d}: revenue {step*1.5:+.1f}% "
                         f"and EBITDA margin {step*0.5:+.1f} pp.",
        })
    if mult:
        out.append({"cause": f"Sector multiple set to {mult}",
                    "mechanism": "This is the exit multiple applied to EBITDA, so projected TEV, "
                                 "MOIC and IRR all reprice."})
    if not out:
        out.append({"cause": "Industry note updated",
                    "mechanism": "Commentary only — no change to the financial drivers."})
    return out


def explain_alert(payload, sector):
    out = []
    for side, sign in (("old", "lifted"), ("new", "applied")):
        a = payload.get(side)
        if not a:
            continue
        fx, labels = classify_alert(a.get("title"), a.get("detail"), a.get("type"))
        if not fx:
            out.append({"cause": f"{a.get('type') or 'Alert'}: {a.get('title')}",
                        "mechanism": "Monitor item — shown for awareness, no financial effect."})
            continue
        if not alert_hits(a.get("sectors"), sector):
            continue
        bits = []
        for k, v in fx.items():
            m = -v if sign == "lifted" else v
            name = {"cogs_pct": "COGS", "sga_pct": "SG&A", "revenue_pct": "revenue",
                    "interest_pct": "interest expense", "margin_pts": "margin (pp)"}.get(k, k)
            bits.append(f"{name} {m:+.1f}%")
        out.append({
            "cause": f"{a.get('type') or 'Alert'} {sign}: {a.get('title')}",
            "mechanism": f"Scoped to {a.get('sectors') or 'all sectors'} — " + ", ".join(bits)
                         + (". " + "; ".join(labels) if labels else ""),
        })
    return out or [{"cause": "Market alert", "mechanism": "No effect on this company's sector."}]


def explain_briefing(payload):
    out = []
    for side, sign in (("old", "withdrawn"), ("new", "published")):
        b = payload.get(side)
        if not b:
            continue
        fx, labels = classify_briefing(b.get("title"), b.get("body"), b.get("impact"), b.get("tag"))
        if not fx:
            out.append({"cause": f"Briefing {sign}: {b.get('title')}",
                        "mechanism": "Informational — no financial channel identified."})
            continue
        bits = []
        for k, v in fx.items():
            m = -v if sign == "withdrawn" else v
            name = {"cogs_pct": "COGS", "sga_pct": "SG&A", "revenue_pct": "revenue",
                    "interest_pct": "interest expense", "exit_mult_delta": "exit multiple (x)"}.get(k, k)
            bits.append(f"{name} {m:+.1f}" + ("" if k == "exit_mult_delta" else "%"))
        out.append({
            "cause": f"Briefing {sign}: {b.get('title')}",
            "mechanism": "Economy-wide sentiment — " + ", ".join(bits)
                         + (". " + "; ".join(labels) if labels else ""),
        })
    return out


def explain_from_label(label):
    """Fallback for team decisions and week starts, where the label carries the story."""
    l = str(label or "")
    if l.startswith("Decision:"):
        return [{"cause": l, "mechanism": "Team operating lever applied — cost was deducted at "
                                          "submission and the effect lands after its lag."}]
    if l.startswith("Week") and "—" in l:
        return [{"cause": l, "mechanism": "New week began: lagged decisions matured and the "
                                          "Health Score drifted."}]
    if l.startswith("Week"):
        return [{"cause": l, "mechanism": "New week began — no decisions matured this week."}]
    if l.startswith("Exit") or l.startswith("Forced"):
        return [{"cause": l, "mechanism": "Position realized; proceeds returned to the fund."}]
    return [{"cause": l or "Update", "mechanism": ""}]


def is_macro_neutral(delta, eps=1e-6):
    return all(abs(delta.get(k, 0.0)) < eps
               for k in ("interest_rate", "inflation_rate", "unemployment_rate", "consumer_confidence"))


# ─────────────────────────────────────────────────────────────────────────────
#  Industry conditions transmission (per-sector)
# ─────────────────────────────────────────────────────────────────────────────

STATUS_RANK = {"FAVORABLE": 1, "NEUTRAL": 0, "CAUTIOUS": -1}

# per one step of status change (e.g. NEUTRAL -> FAVORABLE)
STATUS_REVENUE_STEP = 0.015   # ±1.5% revenue (sector demand / pricing power)
STATUS_MARGIN_STEP = 0.005    # ±0.5pp EBITDA margin


def norm_sector(s):
    """Match a company sector against an industry-conditions label."""
    return (str(s or "").upper()
            .replace("TECHNOLOGY", "TECH")
            .replace("  ", " ")
            .replace(" / ", "/")
            .replace("/", " / ")
            .strip())


def sectors_match(a, b):
    na, nb = norm_sector(a), norm_sector(b)
    if na == nb:
        return True
    # tolerate partial labels ("TECH / IT" vs "TECH")
    ta = set(w for w in na.replace("/", " ").split() if len(w) > 2)
    tb = set(w for w in nb.replace("/", " ").split() if len(w) > 2)
    return bool(ta & tb)


# ─────────────────────────────────────────────────────────────────────────────
#  Market alerts / wildcards transmission
# ─────────────────────────────────────────────────────────────────────────────
#
# An alert's text is classified into concrete line-item shocks. Adding an alert
# applies the shock; removing it reverses it (the disruption lifting), so the
# professor can run a wildcard for a couple of weeks and then clear it.

ALERT_RULES = [
    (r"(cogs|supply chain|input cost|tariff|material|commodity|freight)",
     {"cogs_pct": 4.0}, "COGS pressure"),
    (r"(labor|wage|headcount|staffing|personnel|union|talent)",
     {"sga_pct": 6.0}, "Labor cost pressure"),
    (r"(recession|downturn|contraction|slowdown|weak demand|demand shock|spending cut)",
     {"revenue_pct": -3.0}, "Demand weakness"),
    (r"(credit|spread|financing|refinanc|liquidity|covenant)",
     {"interest_pct": 10.0}, "Financing cost pressure"),
    (r"(regulat|compliance|litigation|lawsuit|investigation)",
     {"sga_pct": 3.0}, "Regulatory / compliance cost"),
    (r"(opportunity|favorable|tailwind|window|boom|surge in demand)",
     {"revenue_pct": 2.0, "margin_pts": 0.5}, "Favorable tailwind"),
]


# The alert TYPE sets severity and direction:
#   scale   — multiplier on the classified magnitudes
#   benefit — True forces the shock to be favourable (cost relief / uplift)
#   default — applied when the text matches no keyword, so every alert still bites
ALERT_TYPE_FX = {
    "WILDCARD ACTIVE": {"scale": 1.0, "benefit": False,
                        "default": {"cogs_pct": 3.0, "sga_pct": 2.0}},
    "MACRO ALERT":     {"scale": 0.6, "benefit": False,
                        "default": {"interest_pct": 6.0}},
    "OPPORTUNITY":     {"scale": 1.0, "benefit": True,
                        "default": {"revenue_pct": 2.0, "margin_pts": 0.5}},
    # A watch item: shown to students, deliberately no financial effect.
    "MONITOR":         {"scale": 0.0, "benefit": False, "default": {}},
}

COST_KEYS = ("cogs_pct", "sga_pct", "interest_pct")


def alert_type_profile(alert_type):
    return ALERT_TYPE_FX.get(str(alert_type or "WILDCARD ACTIVE").upper().strip(),
                             ALERT_TYPE_FX["WILDCARD ACTIVE"])


def classify_alert(title, detail="", alert_type=None):
    """Return (effects dict, human labels) for an alert, honouring its type."""
    prof = alert_type_profile(alert_type)
    typ = str(alert_type or "WILDCARD ACTIVE").upper().strip()

    if prof["scale"] == 0:
        return {}, [f"{typ.title()} — informational only"]

    text = f"{title or ''} {detail or ''}".lower()
    effects, labels = {}, []
    for pattern, fx, label in ALERT_RULES:
        if re.search(pattern, text):
            for k, v in fx.items():
                effects[k] = effects.get(k, 0.0) + v
            labels.append(label)

    if not effects:
        effects = dict(prof["default"])
        labels.append(f"General {typ.lower()}")

    out = {}
    for k, v in effects.items():
        m = v * prof["scale"]
        if prof["benefit"]:
            # an opportunity relieves costs and lifts revenue/margin
            m = -abs(m) if k in COST_KEYS else abs(m)
        out[k] = m
    return out, labels


# ─────────────────────────────────────────────────────────────────────────────
#  Economic briefings transmission
# ─────────────────────────────────────────────────────────────────────────────
#
# Briefings are economy-wide news rather than acute shocks, so magnitudes are
# deliberately gentler than alerts. They hit financing cost, demand, input costs
# and the valuation multiple — the channels macro news actually travels through.

BRIEFING_RULES = [
    (r"(rate cut|cuts anticipated|easing|dovish|lower rates|accommodat|stimulus)",
     {"interest_pct": -4.0, "exit_mult_delta": 0.3}, "Easing / lower financing cost"),
    (r"(rate hike|tightening|hawkish|higher rates|raise rates|restrictive)",
     {"interest_pct": 4.0, "exit_mult_delta": -0.3}, "Tightening / higher financing cost"),
    (r"(recession|downturn|contraction|slowdown|weakening|softening|deteriorat)",
     {"revenue_pct": -1.5, "exit_mult_delta": -0.3}, "Demand slowdown"),
    (r"(expansion|resilient|robust|strong growth|accelerat|beat expectations|above consensus|upbeat)",
     {"revenue_pct": 1.5, "exit_mult_delta": 0.2}, "Expansion / resilient demand"),
    (r"(inflation|price pressure|cpi ris|input cost)",
     {"cogs_pct": 1.5}, "Input cost pressure"),
    (r"(disinflation|cooling inflation|prices eas|cpi fell|cpi moderat)",
     {"cogs_pct": -1.0}, "Cost pressure easing"),
    (r"(labor market|wage growth|unemployment fell|tight labor|hiring)",
     {"sga_pct": 2.0}, "Wage pressure"),
    (r"(layoff|job cuts|unemployment ros|slack in labor)",
     {"sga_pct": -1.5}, "Wage pressure easing"),
    (r"(credit|spread|liquidity|lending standard|debt market)",
     {"interest_pct": 3.0}, "Credit conditions"),
]

# The tag nudges the emphasis when the prose alone is ambiguous.
BRIEFING_TAG_DEFAULTS = {
    "MONETARY POLICY": {"interest_pct": 2.0},
    "INFLATION": {"cogs_pct": 1.5},
    "GROWTH": {"revenue_pct": 1.0},
    "LABOR": {"sga_pct": 1.5},
    "EMPLOYMENT": {"sga_pct": 1.5},
    "CREDIT": {"interest_pct": 3.0},
}


def classify_briefing(title, body="", impact="", tag=None):
    """Return (effects dict, human labels) for an economic briefing."""
    text = f"{title or ''} {body or ''} {impact or ''}".lower()
    effects, labels = {}, []
    for pattern, fx, label in BRIEFING_RULES:
        if re.search(pattern, text):
            for k, v in fx.items():
                effects[k] = effects.get(k, 0.0) + v
            labels.append(label)

    if not effects:
        key = str(tag or "").upper().strip()
        if key in BRIEFING_TAG_DEFAULTS:
            effects = dict(BRIEFING_TAG_DEFAULTS[key])
            labels.append(f"{key.title()} briefing")

    return effects, labels


def alert_hits(alert_sectors, company_sector):
    """Does this alert's sector scope cover the company?"""
    s = str(alert_sectors or "").upper()
    if not s or "ALL" in s:
        return True
    for part in s.split(","):
        if part.strip() and sectors_match(part, company_sector):
            return True
    return False


def apply_alert(state, effects, sign=1):
    """Apply (sign=+1) or reverse (sign=-1) a classified alert's shocks.

    Reversal divides by the same factor it multiplied by, so clearing a wildcard
    restores the prior figures exactly rather than leaving a rounding residue.
    """
    notes = []
    FIELDS = {"cogs_pct": "cogs", "sga_pct": "sga",
              "revenue_pct": "revenue", "interest_pct": "interest"}

    for key, mag in (effects or {}).items():
        if key in FIELDS:
            field = FIELDS[key]
            factor = 1 + mag / 100.0
            if factor <= 0:
                continue
            state[field] = state[field] * factor if sign > 0 else state[field] / factor
            notes.append(f"{field} {mag * sign:+.1f}%")
        elif key == "margin_pts":
            delta = (mag / 100.0) * state["revenue"] * sign
            state["sga"] = max(0.0, state["sga"] - delta)
            notes.append(f"Margin {mag * sign:+.1f}pp")
        elif key == "exit_mult_delta":
            state["exit_prem"] = state.get("exit_prem", 0.0) + mag * sign
            notes.append(f"Exit multiple {mag * sign:+.1f}x")

    recompute(state)
    return notes


# Briefings and alerts travel through the same channels, so they share one
# applier. The alias keeps call sites readable.
apply_shock = apply_alert


def apply_industry(state, old_status, new_status, new_multiple=None):
    """Apply a sector outlook change (and the professor's valuation multiple).
    Only the *change* in status moves the financials, so repeated saves of the
    same status don't compound."""
    notes = []
    o = STATUS_RANK.get(str(old_status or "NEUTRAL").upper(), 0)
    n = STATUS_RANK.get(str(new_status or "NEUTRAL").upper(), 0)
    step = n - o

    if step:
        state["revenue"] *= (1 + STATUS_REVENUE_STEP * step)
        state["sga"] = max(0.0, state["sga"] - STATUS_MARGIN_STEP * step * state["revenue"])
        notes.append(f"Sector outlook {old_status}→{new_status}")

    if new_multiple:
        try:
            m = float(str(new_multiple).replace("x", "").strip())
            if m > 0:
                state["exit_multiple_override"] = m
                notes.append(f"Sector multiple {m}x")
        except (TypeError, ValueError):
            pass

    recompute(state)
    return notes


# ─────────────────────────────────────────────────────────────────────────────
#  Decision Catalog (23 levers)
# ─────────────────────────────────────────────────────────────────────────────
#
# cost: {"kind": "fixed", "value": M}
#       {"kind": "range_cash"/"range_equity", "min": M, "max": M}
#       {"kind": "pct_debt", "pct": x}          (x% of current debt)
#       {"kind": "pct_new_debt", "pct": x, "new_debt_x_ebitda": k}
# effects: list of {"target": ..., "min": ..., "max": ...} (percent or absolute per target)
# prereq: subset of {min_health, max_leverage, min_coverage, fcf_positive,
#                    revenue_flat_or_declining, board_expansion_done, within_fund_capacity}

CATALOG = [
    # ── Revenue levers ──
    {"id": "pricing_power", "category": "Revenue", "name": "Pricing Power Initiative",
     "description": "Implement strategic price increases across core product/service lines.",
     "cost": {"kind": "fixed", "value": 0.8}, "lag": 2, "prereq": {"min_health": 55},
     "effects": [{"target": "revenue_pct", "min": 3, "max": 5}]},
    {"id": "market_expansion", "category": "Revenue", "name": "New Market Expansion",
     "description": "Enter adjacent geographic market or customer segment.",
     "cost": {"kind": "fixed", "value": 2.5}, "lag": 3, "prereq": {"min_health": 65},
     "effects": [{"target": "revenue_pct", "min": 4, "max": 8}]},
    {"id": "bolt_on", "category": "Revenue", "name": "Add-On Acquisition (Bolt-on)",
     "description": "Acquire a tuck-in company to expand revenue base.",
     "cost": {"kind": "range_cash", "min": 15, "max": 50}, "lag": 4,
     "prereq": {"min_health": 65, "max_leverage": 4.0},
     "effects": [{"target": "revenue_pct", "min": 10, "max": 20}]},
    {"id": "product_launch", "category": "Revenue", "name": "Product Launch",
     "description": "Launch new product line or service offering.",
     "cost": {"kind": "fixed", "value": 1.2}, "lag": 3, "prereq": {"min_health": 50},
     "effects": [{"target": "revenue_pct", "min": 2, "max": 4}]},
    {"id": "sales_force", "category": "Revenue", "name": "Sales Force Expansion",
     "description": "Hire additional sales headcount to accelerate pipeline.",
     "cost": {"kind": "fixed", "value": 1.5}, "lag": 2, "prereq": {},
     "effects": [{"target": "revenue_pct", "min": 2, "max": 3}]},
    {"id": "partnership_jv", "category": "Revenue", "name": "Strategic Partnership / JV",
     "description": "Form a joint venture or distribution partnership.",
     "cost": {"kind": "fixed", "value": 0.5}, "lag": 3, "prereq": {"min_health": 60},
     "effects": [{"target": "revenue_pct", "min": 3, "max": 6}]},

    # ── Margin / cost levers ──
    {"id": "op_efficiency", "category": "Margin / Cost", "name": "Operational Efficiency Program",
     "description": "Systematic review and elimination of waste across operations.",
     "cost": {"kind": "fixed", "value": 0.6}, "lag": 2, "prereq": {},
     "effects": [{"target": "margin_pts", "min": 1.5, "max": 2.5}]},
    {"id": "sga_reduction", "category": "Margin / Cost", "name": "SG&A Reduction",
     "description": "Reduce selling, general & administrative expenses through restructuring.",
     "cost": {"kind": "fixed", "value": 0.4}, "lag": 1, "prereq": {},
     "effects": [{"target": "margin_pts", "min": 1, "max": 2}]},
    {"id": "supply_chain", "category": "Margin / Cost", "name": "Supply Chain Optimization",
     "description": "Renegotiate vendor contracts and consolidate procurement.",
     "cost": {"kind": "fixed", "value": 0.8}, "lag": 2, "prereq": {},
     "effects": [{"target": "cogs_pct_reduction", "min": 1, "max": 3}]},
    {"id": "headcount_restructure", "category": "Margin / Cost", "name": "Headcount Restructuring",
     "description": "Reduce non-essential headcount. High risk in growth phase.",
     "cost": {"kind": "fixed", "value": 1.2}, "lag": 1,
     "prereq": {"revenue_flat_or_declining": True},
     "effects": [{"target": "margin_pts", "min": 2, "max": 4},
                 {"target": "health_if_growing", "min": -5, "max": -5}]},
    {"id": "outsourcing", "category": "Margin / Cost", "name": "Outsourcing Non-Core Functions",
     "description": "Outsource back-office or non-differentiated activities.",
     "cost": {"kind": "fixed", "value": 0.5}, "lag": 2, "prereq": {},
     "effects": [{"target": "margin_pts", "min": 0.5, "max": 1.5}]},
    {"id": "tech_modernization", "category": "Margin / Cost", "name": "Technology Modernization",
     "description": "Automate processes via ERP, RPA, or cloud migration.",
     "cost": {"kind": "fixed", "value": 2.0}, "lag": 3, "prereq": {"min_health": 55},
     "effects": [{"target": "margin_pts", "min": 2, "max": 4}]},

    # ── Capital structure levers ──
    {"id": "debt_paydown", "category": "Capital Structure", "name": "Accelerated Debt Paydown",
     "description": "Use excess FCF to reduce outstanding debt ahead of schedule.",
     "cost": {"kind": "range_cash", "min": 5, "max": 20}, "lag": 0,
     "prereq": {"fcf_positive": True},
     "effects": [{"target": "leverage_delta", "min": -1.0, "max": -0.5},
                 {"target": "health_delta", "min": 8, "max": 12}]},
    {"id": "debt_refi", "category": "Capital Structure", "name": "Debt Refinancing",
     "description": "Refinance existing facility at improved terms.",
     "cost": {"kind": "pct_debt", "pct": 0.5}, "lag": 2,
     "prereq": {"max_leverage": 5.0},
     "effects": [{"target": "interest_pct_reduction", "min": 0.3, "max": 0.8}]},
    {"id": "dividend_recap", "category": "Capital Structure", "name": "Dividend Recapitalization",
     "description": "Issue new debt to return equity to fund. Partial exit mechanic.",
     "cost": {"kind": "pct_new_debt", "pct": 0.8, "new_debt_x_ebitda": 1.0}, "lag": 1,
     "prereq": {"max_leverage": 4.5, "min_coverage": 2.5},
     "effects": [{"target": "leverage_add", "min": 1.0, "max": 1.0},
                 {"target": "health_delta", "min": -5, "max": -5},
                 {"target": "cash_return_x_ebitda", "min": 1.0, "max": 1.0}]},
    {"id": "equity_injection", "category": "Capital Structure", "name": "Equity Injection",
     "description": "Inject additional equity from fund to strengthen balance sheet.",
     "cost": {"kind": "range_equity", "min": 5, "max": 25}, "lag": 0,
     "prereq": {"within_fund_capacity": True},
     "effects": [{"target": "health_delta", "min": 10, "max": 15},
                 {"target": "equity_deleverage", "min": 1, "max": 1}]},

    # ── Management & governance levers ──
    {"id": "ceo_replacement", "category": "Management & Governance", "name": "CEO Replacement",
     "description": "Replace underperforming CEO with stronger operator.",
     "cost": {"kind": "fixed", "value": 1.5}, "lag": 3,
     "prereq": {"board_expansion_done": True},
     "effects": [{"target": "health_delta", "min": 8, "max": 12}]},
    {"id": "board_expansion", "category": "Management & Governance", "name": "Board Expansion",
     "description": "Add independent directors with industry expertise.",
     "cost": {"kind": "fixed", "value": 0.3}, "lag": 1, "prereq": {},
     "effects": [{"target": "health_delta", "min": 5, "max": 5}]},
    {"id": "mgmt_incentive", "category": "Management & Governance", "name": "Management Incentive Realignment",
     "description": "Restructure management equity and bonus tied to EBITDA targets.",
     "cost": {"kind": "fixed", "value": 0.5}, "lag": 2, "prereq": {},
     "effects": [{"target": "ebitda_pct", "min": 3, "max": 5}]},
    {"id": "esg_initiative", "category": "Management & Governance", "name": "ESG Initiative",
     "description": "Implement formal ESG reporting and sustainability program.",
     "cost": {"kind": "fixed", "value": 0.4}, "lag": 2, "prereq": {},
     "effects": [{"target": "health_delta", "min": 5, "max": 5},
                 {"target": "exit_multiple_premium", "min": 0.2, "max": 0.2}]},
    {"id": "digital_transformation", "category": "Management & Governance", "name": "Digital Transformation",
     "description": "Full digital strategy: cloud, data analytics, customer portal.",
     "cost": {"kind": "fixed", "value": 3.0}, "lag": 4, "prereq": {"min_health": 55},
     "effects": [{"target": "health_delta", "min": 10, "max": 15},
                 {"target": "revenue_pct", "min": 2, "max": 4}]},
]

CATALOG_BY_ID = {d["id"]: d for d in CATALOG}
MAX_LEVERS_PER_WEEK = 2


# ─────────────────────────────────────────────────────────────────────────────
#  Cost, prereqs, magnitude rolling
# ─────────────────────────────────────────────────────────────────────────────

def compute_cost(decision, state, rng=random):
    c = decision["cost"]
    kind = c["kind"]
    if kind == "fixed":
        return round(c["value"], 2)
    if kind in ("range_cash", "range_equity"):
        return round(rng.uniform(c["min"], c["max"]), 1)
    if kind == "pct_debt":
        return round(state["debt"] * c["pct"] / 100.0, 2)
    if kind == "pct_new_debt":
        new_debt = state["ebitda"] * c["new_debt_x_ebitda"]
        return round(new_debt * c["pct"] / 100.0, 3)
    return 0.0


def check_prereqs(decision, state, ctx):
    """Return (ok: bool, reasons: [str]). ctx supplies fund_available, cost,
    revenue_trend (<=0 means flat/declining), and board_expansion_done."""
    p = decision.get("prereq", {})
    reasons = []
    if "min_health" in p and state["health"] < p["min_health"]:
        reasons.append(f"Requires Health ≥ {p['min_health']} (now {state['health']:.0f})")
    if "max_leverage" in p and state["leverage"] > p["max_leverage"]:
        reasons.append(f"Requires Leverage ≤ {p['max_leverage']}x (now {state['leverage']:.1f}x)")
    if "min_coverage" in p and state["coverage"] < p["min_coverage"]:
        reasons.append(f"Requires Coverage ≥ {p['min_coverage']}x (now {state['coverage']:.1f}x)")
    if p.get("fcf_positive") and state["fcf"] <= 0:
        reasons.append("Requires positive free cash flow")
    if p.get("revenue_flat_or_declining") and ctx.get("revenue_trend", 0) > 0.005:
        reasons.append("Only when revenue is flat or declining")
    if p.get("board_expansion_done") and not ctx.get("board_expansion_done"):
        reasons.append("Board Expansion must be completed first")
    if p.get("within_fund_capacity") and ctx.get("cost", 0) > ctx.get("fund_available", 0):
        reasons.append("Exceeds available fund capacity")
    return (len(reasons) == 0, reasons)


def roll_magnitudes(decision, rng=random):
    """Roll each effect's magnitude once (at submission) for reproducibility."""
    out = {}
    for e in decision["effects"]:
        out[e["target"]] = round(rng.uniform(e["min"], e["max"]), 3)
    return out


# ─────────────────────────────────────────────────────────────────────────────
#  Applying a matured decision to a holding's state
# ─────────────────────────────────────────────────────────────────────────────

def apply_decision(state, decision, mags, ctx=None):
    """Apply a decision's rolled magnitudes to `state`. Returns list of note strings.
    ctx may carry revenue_trend for conditional effects. Mutates & recomputes state."""
    ctx = ctx or {}
    notes = []
    for target, mag in mags.items():
        if target == "revenue_pct":
            state["revenue"] *= (1 + mag / 100.0)
            notes.append(f"Revenue {mag:+.1f}%")
        elif target == "margin_pts":
            state["sga"] = max(0.0, state["sga"] - (mag / 100.0) * state["revenue"])
            notes.append(f"EBITDA margin {mag:+.1f} pts")
        elif target == "cogs_pct_reduction":
            state["cogs"] *= (1 - mag / 100.0)
            notes.append(f"COGS -{mag:.1f}%")
        elif target == "ebitda_pct":
            # improve EBITDA by mag% via SG&A reduction
            state["sga"] = max(0.0, state["sga"] - (mag / 100.0) * max(state["ebitda"], 0))
            notes.append(f"EBITDA {mag:+.1f}%")
        elif target == "interest_pct_reduction":
            state["interest"] *= (1 - mag / 100.0)
            notes.append(f"Interest cost -{mag:.1f}%")
        elif target == "leverage_delta":
            old = max(state["debt"], 0.01)
            state["debt"] = max(0.0, state["debt"] + mag * max(state["ebitda"], 0))
            state["interest"] *= state["debt"] / old  # interest tracks debt
            notes.append(f"Leverage {mag:+.1f}x")
        elif target == "leverage_add":
            old = max(state["debt"], 0.01)
            state["debt"] += mag * max(state["ebitda"], 0)
            state["interest"] *= state["debt"] / old
            notes.append(f"Leverage +{mag:.1f}x (recap)")
        elif target == "cash_return_x_ebitda":
            state["cash"] += mag * max(state["ebitda"], 0)  # returned to fund in ctx handling
            notes.append("Cash returned to fund")
        elif target == "equity_deleverage":
            inj = ctx.get("cost", 0)
            old = max(state["debt"], 0.01)
            state["debt"] = max(0.0, state["debt"] - inj)
            state["interest"] *= state["debt"] / old
            state["cash"] += inj
            notes.append("Equity injected → deleverage")
        elif target == "health_delta":
            state["gov_bonus"] = state.get("gov_bonus", 0.0) + mag
            notes.append(f"Health {mag:+.0f}")
        elif target == "health_if_growing":
            if ctx.get("revenue_trend", 0) > 0.005:
                state["gov_bonus"] = state.get("gov_bonus", 0.0) + mag
                notes.append(f"Health {mag:+.0f} (cut during growth)")
        elif target == "exit_multiple_premium":
            state["exit_prem"] = state.get("exit_prem", 0.0) + mag
            notes.append(f"Exit multiple +{mag:.1f}x premium")
    recompute(state)
    return notes


def catalog_public():
    """Catalog serialized for the frontend, with human-readable cost/impact/lag/prereq."""
    def cost_str(c):
        k = c["kind"]
        if k == "fixed":
            return f"${c['value']}M"
        if k == "range_cash":
            return f"${c['min']}–{c['max']}M cash"
        if k == "range_equity":
            return f"${c['min']}–{c['max']}M equity"
        if k == "pct_debt":
            return f"{c['pct']}% of debt"
        if k == "pct_new_debt":
            return f"{c['pct']}% of new debt"
        return ""

    def prereq_str(p):
        if not p:
            return "None"
        parts = []
        if "min_health" in p: parts.append(f"Health ≥ {p['min_health']}")
        if "max_leverage" in p: parts.append(f"Leverage ≤ {p['max_leverage']}x")
        if "min_coverage" in p: parts.append(f"Coverage ≥ {p['min_coverage']}x")
        if p.get("fcf_positive"): parts.append("FCF positive")
        if p.get("revenue_flat_or_declining"): parts.append("Revenue flat/declining")
        if p.get("board_expansion_done"): parts.append("Board expansion first")
        if p.get("within_fund_capacity"): parts.append("Within fund capacity")
        return ", ".join(parts)

    def impact_str(d):
        labels = {
            "revenue_pct": "revenue", "margin_pts": "EBITDA margin pts",
            "cogs_pct_reduction": "COGS reduction", "ebitda_pct": "EBITDA",
            "interest_pct_reduction": "interest cost", "leverage_delta": "leverage",
            "leverage_add": "leverage", "health_delta": "Health",
            "health_if_growing": "Health (if growing)", "exit_multiple_premium": "exit multiple",
            "cash_return_x_ebitda": "cash return", "equity_deleverage": "deleverage",
        }
        out = []
        for e in d["effects"]:
            lab = labels.get(e["target"], e["target"])
            if e["min"] == e["max"]:
                out.append(f"{e['min']:+g} {lab}")
            else:
                out.append(f"{e['min']}–{e['max']} {lab}")
        return "; ".join(out)

    result = []
    for d in CATALOG:
        result.append({
            "id": d["id"], "category": d["category"], "name": d["name"],
            "description": d["description"], "cost": cost_str(d["cost"]),
            "lag": d["lag"], "impact": impact_str(d),
            "prereq": prereq_str(d.get("prereq", {})),
        })
    return result
