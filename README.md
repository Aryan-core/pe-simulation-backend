# PE Fund Simulation — Backend

FastAPI service and simulation engine behind the Private Equity Fund Simulation
used in Dr. George Tsetsekos's course at Drexel LeBow.

Student teams each run a $500M fund across a 12-week calendar. They write an
investment thesis, work a gated diligence funnel, bid on companies, pull
operating levers on what they own, and are scored on exit returns. The professor
drives market conditions from an admin portal, and those changes propagate
through a transmission model into every company's financials.

Frontend lives in a separate repo: **[PE-Fund-Simulation](https://github.com/Aryan-core/PE-Fund-Simulation)**

---

## Quick start

```bash
git clone https://github.com/Aryan-core/pe-simulation-backend.git
cd pe-simulation-backend

python3 -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env              # then fill in — ask Aryan for dev values

uvicorn main:app --reload --port 8000
```

Healthy startup prints `db pool warmed`. Check it:

```bash
curl http://localhost:8000/        # {"status":"PE Simulation API running",...}
```

Interactive API docs: **http://localhost:8000/docs**

If something is wrong, run the diagnostic before anything else — it checks the
environment, password hashing, the database and the login path, and prints the
real exception instead of a bare 500:

```bash
python diagnose.py
```

### Prerequisites

- Python 3.9+
- A Supabase project (Postgres). Use the **Session pooler** connection string —
  Supabase deprecated direct IPv4, so `db.<ref>.supabase.co` will fail DNS.
- Free-tier Supabase projects auto-pause after ~7 days idle. A paused project
  returns `FATAL: (ENOTFOUND) tenant/user ... not found`. Unpause in the
  dashboard; the connection string stays the same.

---

## Layout

| File | Lines | What it is |
|---|---|---|
| `simulation.py` | ~1,080 | **The engine.** Pure functions, no database, no FastAPI. Transmission matrix, financial state, health score, decision levers, exit math. Start here. |
| `main.py` | ~2,680 | Every HTTP endpoint, the schema migration, and the glue that persists engine output. |
| `montecarlo.py` | ~390 | Stochastic risk model over the remaining hold. Reuses the engine's own operators. |
| `database.py` | ~112 | Pooled Postgres connections. |
| `models.py` | ~69 | Pydantic request bodies. |
| `company_generator.py` | ~135 | Generates target companies. |
| `excel_generator.py` | ~97 | Builds the downloadable financial model. |
| `diagnose.py` | — | Startup troubleshooting. |

**`simulation.py` is deliberately database-agnostic.** It takes dicts and returns
dicts. That means the whole model can be exercised, tested and re-tuned without a
database, a server, or a browser:

```python
import simulation as sim

company = {"name": "Acme", "sector": "CONSUMER & RETAIL",
           "revenue": "$180M", "ebitda": "$27M", "score": 68}

state = sim.init_state(company, sim.MACRO_BASELINE)
sim.apply_macro(state, company["sector"], {"interest_rate": +2.0})
print(state["ebitda"], sim.exit_projection(state))
```

---

## How the model works

### Financial state

A holding is a flat dict of line items. Drivers are stored (`revenue`, `cogs`,
`sga`, `da`, `interest`, `debt`, `capex`, `nwc`, `cash`); everything derived
(`ebitda`, `margin`, `leverage`, `coverage`, `fcf`, `net`, `health`) is
recomputed by `recompute()` after every mutation, so the accounting identities
hold by construction and nothing can drift.

### Macro transmission (14 rules)

`apply_macro(state, sector, delta)` takes the **change** in the four macro
factors and routes it through fourteen sector-conditional rules. Examples:

- Interest rate +1pp → interest expense +10% (all sectors)
- Interest rate +1pp → revenue −1.5% (consumer only)
- Inflation +1pp → COGS +3% (manufacturing, consumer)
- Inflation +1pp → revenue +0.75% (healthcare, tech — pricing power)
- Unemployment +1pp → bad debt +0.5% of revenue (consumer, business services)

It is delta-driven, not level-driven: applying the same conditions twice does
nothing the second time. That is what makes the history columns replayable.

### Events

Industry outlook changes, market alerts and economic briefings all land through
the same applier. Alerts are reversible — clearing one divides by the factor it
multiplied by, so it restores the prior figures exactly rather than leaving a
rounding residue. Alert text is classified against `ALERT_RULES` (6 keyword
families) and scaled by the alert's type.

### Health score

Five weighted pillars summing to 100: Momentum (30), Operational Quality (25),
Balance Sheet (20), Strategic (15), ESG/Governance (10). Measured **relative to
the state at acquisition**, so it scores the team's stewardship rather than the
company's absolute quality.

### Decision levers

21 levers in `CATALOG`, each with a capital cost, an execution lag of 0–4 weeks,
and prerequisites (covenant-style gates on leverage, coverage, FCF). Submitted
decisions mature on `advance-week`.

### Clock

```
O1  O2  │  W1  W2  W3  W4  W5  W6  W7  W8  W9  W10
└onboard┘  └──────────── 10 live weeks ───────────┘
```

Thesis due at close of O2. Investment window W1–W3, max 2 acquisitions per week,
6 holdings total. W4 is hold-only. Exits open W5–W10. Anything still held at the
close of W10 is force-liquidated.

Three vintages by close week, each with its own hold window: Vintage I 4–9 weeks,
II 3–8, III 2–7.

### Monte Carlo

`montecarlo.simulate()` runs antithetic-paired paths of correlated macro
diffusion (Cholesky-factored 4×4 correlation, Ornstein–Uhlenbeck mean reversion
to a persistent anchor) plus Poisson-arriving event jumps and a stochastic exit
multiple. Returns P5–P95 MOIC bands, P(loss), 5% CVaR and an EBITDA cone. 2,000
paths run in ~130ms. Seeded, so identical inputs reproduce identical
distributions.

---

## Data model

| Table | Holds |
|---|---|
| `sim_state` | The clock, plus a `revision` counter bumped on every professor change so open client pages know to refresh. |
| `holding_financials` | Current engine state per (team, company), as JSONB. |
| `financial_history` | One row per change — the source of the per-event columns on a company profile. |
| `market_events` | Append-only log of every professor change. The engine replays this to build history for companies a team doesn't own. |
| `team_decisions` | Submitted levers, with maturity week. |
| `team_notes` | Private team Backboard notes. |
| `macro_history`, `macro_events` | Macro conditions by week. |

Plus `users`, `teams`, `companies`, `portfolio`, `company_documents`,
`team_activities` created outside the migration.

**`market_events` is append-only and must stay that way.** Both the students'
history columns and the professor's Change History are derived by replaying it.
Nothing in the codebase deletes or updates it, and nothing should.

Schema is created idempotently by `init_sim_schema()` on startup — `CREATE TABLE
IF NOT EXISTS` plus `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`. Add migrations
there; don't hand-edit the database.

---

## API

~54 endpoints. Full interactive reference at `/docs`. The important groups:

**Auth** — `POST /api/login` issues a JWT carrying `role` and `team_id`.

**Simulation clock** — `GET /api/sim/state`, `POST /api/sim/advance-week`.

**Deal funnel** (each gate is enforced server-side, in order)
`/api/companies` → `/api/portfolio/request-cim` → `/api/dataroom/request` →
`/api/admin/dataroom-decide` → `/api/quality-of-earnings` → `/api/offer/submit`
→ `/api/admin/offer-decide` → `/api/portfolio/invest`

**Holdings** — `/api/holding/{team}/{company}/profile` is the big one: statements,
per-event columns, health pillars, exit projection, and the teaching change-log.
Also `/history`, `/montecarlo`, `/api/holdings/{team}`, `/api/portfolio/exit`.

**Professor levers** — `PUT /api/conditions`, `/api/industry/{id}`, `/api/alerts`,
`/api/briefings`. Each writes a `market_events` row and applies to every holding.

**Professor read-only** — `GET /api/admin/history` (audit record of every change),
`/api/admin/submissions`, `/api/leaderboard`.

**Backboard** — `/api/notes` CRUD, team-private (see below).

### Two access rules that are load-bearing

**Team isolation on notes.** `/api/notes` takes the team from the caller's JWT and
ignores any client-supplied id. Every statement is constrained on `team_id` as
well as note id, so guessing another team's note id returns 404. There is no
admin route, and admin is explicitly rejected — the Backboard is private by
design. Don't add a bypass without talking to Aryan first; it was a product
decision, not an oversight.

**Students affect only their own holdings; the professor affects everyone.**
Decisions apply to one (team, company). Professor levers loop over every holding
and also change what un-owned companies display.

---

## Conventions

- Engine logic goes in `simulation.py`, never in an endpoint. If an endpoint is
  doing arithmetic on financials, that belongs in the engine.
- After mutating state, call `sim.recompute(state)` — or just use the engine
  functions, which already do.
- Any professor change must write a `market_events` row and bump `revision`,
  or the frontend won't refresh and history will have a hole.
- Keep `simulation.py` free of database and FastAPI imports.
- Never commit `.env`. It is gitignored; `.env.example` documents the shape.

## Testing the engine

No test framework is wired up yet — a good first contribution. For now the engine
is exercised directly:

```bash
python -c "
import simulation as sim, montecarlo as mc
s = sim.init_state({'sector':'TECH / IT','revenue':'\$200M','ebitda':'\$40M','score':70}, sim.MACRO_BASELINE)
print(sim.exit_projection(s))
print(mc.simulate(s,'TECH / IT',8,paths=2000,seed=42)['risk'])
"
```

---

## Known issues

Worth knowing before you touch the model.

**Calibration is aggressive at the extremes.** A moderate recession (rates
+1.75pp, inflation +1.75pp, unemployment +1.5pp, confidence −12.5) drives a
consumer company to *negative* EBITDA from +$27M. Meanwhile tech is nearly immune
to a severe one. Consumer and manufacturing have zero pricing pass-through while
healthcare and tech have a lot, and the combined inflation+rates rule stacks on
top of the individual ones. The coefficients came from the course spec; changing
them is a conversation with Dr. Tsetsekos, not a unilateral fix.

**IRR is annualised over a 10-week horizon**, which produces extreme values in
both directions (+481% / −100%). MOIC is the reliable score; treat IRR as
directional.

**The O2 thesis deadline is hard** with no admin override. A team that misses it
is locked out of the Deal Room entirely.

**First valuation multiple per sector has no stored "before" value**, so the
Change History shows "sector default" rather than a number for that one event.
