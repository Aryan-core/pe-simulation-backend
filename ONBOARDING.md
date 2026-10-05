# Onboarding — PE Fund Simulation

Welcome. This gets you from zero to a running simulation, explains what the
thing actually does, and points at work worth picking up.

Budget about 30 minutes for setup.

---

## 1. What we're building

A private equity fund simulation for Dr. George Tsetsekos's course at Drexel
LeBow. It runs as a live, competitive game over a 12-week term.

Each student team manages a **$500M fund**. They:

1. Write an **investment thesis** (due at the close of onboarding week O2)
2. Browse the **Deal Room** and work a gated diligence funnel on targets
3. Submit a **Quality of Earnings** analysis and a **binding offer** for approval
4. **Acquire** up to 6 companies, max 2 per week, during weeks W1–W3
5. Pull **operating levers** to grow EBITDA, delever, and improve a health score
6. **Exit** inside their vintage's hold window and are scored on MOIC

Meanwhile the professor moves the market from an admin portal — interest rates,
inflation, unemployment, consumer confidence, sector outlooks, market alerts,
economic briefings. Every change propagates through a transmission model into
the financials of **every company**, and each change creates a new column on a
company's statements so students can see exactly what moved and why.

The pedagogical point is that last part. It isn't a black box that spits out a
score — a student can trace "the professor raised rates 2pp" → "interest expense
repriced 20%, consumer demand fell 3%" → "our EBITDA dropped $4.1M, MOIC went
from 1.4× to 1.1×". Preserving that traceability matters more than almost any
feature we'd add.

### Two repos

| | |
|---|---|
| [pe-simulation-backend](https://github.com/Aryan-core/pe-simulation-backend) | Python, FastAPI, Postgres. The engine. |
| [PE-Fund-Simulation](https://github.com/Aryan-core/PE-Fund-Simulation) | React. The client. |

---

## 2. Get it running

You need both halves. Start the backend first.

### Backend

```bash
git clone https://github.com/Aryan-core/pe-simulation-backend.git
cd pe-simulation-backend
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

**Now fill in `.env`** — ask Aryan for the shared development values. Then:

```bash
uvicorn main:app --reload --port 8000
```

You want to see `db pool warmed`. If anything is off:

```bash
python diagnose.py
```

That checks environment, password hashing, database and the login path, and
prints the real exception rather than a bare 500. It will save you an hour.

### Frontend

In a second terminal:

```bash
git clone https://github.com/Aryan-core/PE-Fund-Simulation.git
cd PE-Fund-Simulation
npm install
npm start
```

Open **http://localhost:3000** — not a LAN IP, CORS will reject it.

### Verify

Log in as a team account. You should land on a dashboard showing a $500M fund.
Then log in as admin in a private window and you should see the professor portal
with the week advance control.

---

## 3. Walk through one week

Do this before writing any code. It's the fastest way to understand the system,
and most design questions answer themselves once you've seen it.

**As a team:**

1. Submit an investment thesis — this unlocks everything else
2. Deal Room → open a company → read the **Teaser** → request the CIM
3. Read the **CIM** → request Data Room access

**As admin (second browser):**

4. Approvals → grant the data room request

**Back as the team:**

5. Data Room → open the **Company Profile** → look at the statements
6. Submit a **Quality of Earnings**
7. Submit a **binding offer**

**As admin:**

8. Approvals → accept the offer. The acquisition executes, capital is deducted,
   the company leaves the Deal Room.
9. **Now change something.** Set interest rate from 5.5% to 7.5% and save.

**Back as the team:**

10. Portfolio → the company → watch a **new column** appear on the statements
11. Scroll to **"What changed and why"** — cause, mechanism, and the measured
    effect on every line item
12. Scroll to **Downside risk** — the Monte Carlo distribution around the exit
13. Make an operating decision, then have admin advance the week and see it
    mature

**As admin:**

14. **Change History** — the read-only audit record of everything you just did

That's the whole loop.

---

## 4. Where things live

Read these two files and you'll understand 80% of the system:

- **`simulation.py`** (backend) — the entire model. Pure functions, no database,
  no web framework. Transmission rules, financial state, health score, the 21
  levers, exit math. You can run it from a Python REPL.
- **`components/CompanyProfile.js`** (frontend) — the richest screen, and where
  most of the teaching happens.

Each repo's `README.md` has a full file map, data model and API reference.

---

## 5. Rules that are load-bearing

Not style preferences — breaking these breaks the product.

**`market_events` is append-only.** Both the students' history columns and the
professor's audit record are built by replaying it. Nothing deletes or updates
it, and nothing should. Rewriting it would change what students already saw.

**Engine logic goes in `simulation.py`.** If an endpoint is doing arithmetic on
financials, that belongs in the engine. Keeping it database-free is what makes
the model testable and re-tunable.

**Every professor change must write a `market_events` row and bump `revision`.**
Miss either and the frontend won't refresh, or history gets a hole.

**Put `live.revision` in your effect dependencies** on any page showing live
data, or it will silently go stale.

**The diligence funnel is strictly ordered** and enforced server-side. The Data
Room is deliberately not in the sidebar.

**Students affect only their own holdings. The professor affects everyone.**

**The Backboard is private to each team** — no admin view, by design. Don't add
a bypass without asking.

**Never commit `.env`.** It is gitignored and `.env.example` documents the shape.

---

## 6. Working together

Branch off `main`, one branch per piece of work:

```bash
git checkout -b feature/short-description
git checkout -b fix/short-description
```

Open a PR rather than pushing to `main`. Keep PRs small enough to review in one
sitting.

Before you push:

- Backend: `python -m py_compile *.py`, and run `diagnose.py` if you touched
  database or auth
- Frontend: `npm run build` must pass clean — **CRA treats warnings as errors**,
  so unused variables and missing hook dependencies will fail it
- If you touched the engine, exercise it directly and sanity-check the numbers

Since we're four people plus Aryan on a shared codebase, say in chat which area
you're taking before you start. The overlap risk is highest in `main.py` and
`AdminDashboard.js`, which are both large.

---

## 7. Good first tasks

Roughly easiest first. Confirm with Aryan before starting so we don't collide.

**Tests.** There is no test framework in either repo. The engine is pure
functions, so it's unusually easy to test well — `pytest` over `simulation.py`
covering the transmission rules, vintage windows and exit math would be high
value. The invariants worth asserting are already known: every vintage must
become exit-eligible at t+5 and bind at max hold at t+10; applying and reversing
an alert must restore figures exactly.

**Environment config.** `BASE_URL` is hard-coded to `localhost:8000` in
`src/api.js`. Needs to be an environment variable before we can deploy anywhere.

**Split `AdminDashboard.js`.** ~1,500 lines, pre-dates the design system, still
raw inline styles. Breaking it into section components and migrating it to
`UI.js` primitives would make it much easier to work on.

**Error handling pass.** Several pages fail silently on a dead backend. The login
page now distinguishes "server unreachable" from "wrong credentials" — the rest
should do the same.

**Deployment.** Everything runs locally today. Getting it onto a host with the
frontend and backend properly wired is a well-contained project.

**Model calibration** (talk to Aryan and Dr. Tsetsekos first). The transmission
coefficients are aggressive at the extremes — a moderate recession drives a
consumer company to negative EBITDA, while tech is nearly immune to a severe
one. The coefficients came from the course spec, so this is a discussion, not a
unilateral fix.

**Monte Carlo extension.** The risk model samples macro paths but the underlying
engine is deterministic. Adding scenario comparison, or letting the professor
run a stress test across the whole cohort before applying a change, would be
genuinely useful.

---

## 8. Getting unstuck

- `python diagnose.py` for anything backend-shaped
- `http://localhost:8000/docs` for the live API reference
- Backend not reachable from the browser but `curl` works → you're on a LAN IP
  instead of `localhost`, and CORS is rejecting it
- `FATAL: (ENOTFOUND) tenant/user ... not found` → the Supabase project is
  paused. Unpause in the dashboard; the connection string doesn't change.
- `Address already in use` → `lsof -ti:8000 | xargs kill -9`

Otherwise just ask Aryan.
