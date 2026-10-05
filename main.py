from fastapi import FastAPI, HTTPException, Depends, UploadFile, File, Form
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from jose import jwt, JWTError
from passlib.context import CryptContext
from database import get_connection
from models import *
import os
import time
from dotenv import load_dotenv
from supabase import create_client
from company_generator import generate_batch
from excel_generator import build_financial_model
import simulation as sim
import montecarlo as mcarlo
import json
import copy

load_dotenv()

app = FastAPI(title="PE Simulation API")

app.add_middleware(
    CORSMiddleware,
    # Any local dev origin (localhost / 127.0.0.1 on any port, http or https).
    # A fixed port list breaks the moment CRA picks a different port, which
    # surfaces as a confusing "preflight 400 / invalid credentials" in the UI.
    allow_origin_regex=r"https?://(localhost|127\.0\.0\.1)(:\d+)?",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

SECRET_KEY = os.getenv("SECRET_KEY")
ALGORITHM = os.getenv("ALGORITHM")
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
security = HTTPBearer()

supabase_client = create_client(os.getenv("SUPABASE_URL"), os.getenv("SUPABASE_SERVICE_KEY"))

def create_token(data: dict):
    return jwt.encode(data, SECRET_KEY, algorithm=ALGORITHM)

def verify_token(credentials: HTTPAuthorizationCredentials = Depends(security)):
    try:
        payload = jwt.decode(credentials.credentials, SECRET_KEY, algorithms=[ALGORITHM])
        return payload
    except JWTError:
        raise HTTPException(status_code=401, detail="Invalid token")

# ── HEALTH CHECK ──
@app.get("/")
def root():
    return {"status": "PE Simulation API running", "version": "1.0"}

# ── AUTH ──
@app.post("/api/login")
def login(request: LoginRequest):
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT id, username, password_hash, role, team_id FROM users WHERE username = %s", (request.username,))
    user = cur.fetchone()
    cur.close()
    conn.close()

    if not user:
        raise HTTPException(status_code=401, detail="Invalid credentials")

    user_id, username, password_hash, role, team_id = user

    if not pwd_context.verify(request.password, password_hash):
        raise HTTPException(status_code=401, detail="Invalid credentials")

    token = create_token({"user_id": user_id, "username": username, "role": role, "team_id": team_id})

    return {
        "token": token,
        "role": role,
        "team_id": team_id,
        "username": username,
    }

# ── TEAMS ──
@app.get("/api/teams")
def get_teams(payload: dict = Depends(verify_token)):
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT t.id, t.name, t.capital, t.deployed, t.available, t.status, t.current_stage
        FROM teams t
        ORDER BY t.id
    """)
    teams = cur.fetchall()
    cur.close()
    conn.close()

    return [
        {
            "id": row[0],
            "name": row[1],
            "capital": row[2],
            "deployed": row[3],
            "available": row[4],
            "status": row[5],
            "current_stage": row[6],
        }
        for row in teams
    ]

@app.get("/api/teams/{team_id}/activities")
def get_team_activities(team_id: int, payload: dict = Depends(verify_token)):
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT action, detail, created_at
        FROM team_activities
        WHERE team_id = %s
        ORDER BY created_at ASC
    """, (team_id,))
    activities = cur.fetchall()
    cur.close()
    conn.close()

    return [{"action": row[0], "detail": row[1], "time": str(row[2])} for row in activities]

# ── THESIS ──
@app.post("/api/thesis/submit")
def submit_thesis(data: ThesisSubmission, payload: dict = Depends(verify_token)):
    conn = get_connection()
    cur = conn.cursor()

    # One-time submission: reject if this team already submitted
    cur.execute("SELECT submitted_at FROM thesis_submissions WHERE team_id = %s", (data.team_id,))
    existing = cur.fetchone()
    if existing:
        cur.close(); conn.close()
        raise HTTPException(status_code=400,
                            detail="Your thesis has already been submitted and cannot be changed")

    # Phase 1 deliverable with a hard deadline at the close of O2
    clock = _clock(cur)
    if clock > 1:
        cur.close(); conn.close()
        raise HTTPException(status_code=400, detail=(
            "The investment thesis deadline was the close of O2. "
            f"The simulation is now at {sim.week_label(clock)} — contact the professor."))

    cur.execute("""
        INSERT INTO thesis_submissions
            (team_id, selected_thesis, report, submitted_at, submitted_week,
             target_sector, target_subsector, deal_size_min, deal_size_max,
             value_creation, hold_profile, return_objective)
        VALUES (%s,%s,%s,NOW(),%s,%s,%s,%s,%s,%s,%s,%s)
        RETURNING id
    """, (data.team_id, data.selected_thesis, data.report, sim.week_label(clock),
          data.target_sector, data.target_subsector, data.deal_size_min, data.deal_size_max,
          data.value_creation, data.hold_profile, data.return_objective))

    cur.execute("""
        INSERT INTO team_activities (team_id, action, detail, created_at)
        VALUES (%s, %s, %s, NOW())
    """, (data.team_id, "Submitted Thesis", data.selected_thesis))

    cur.execute("UPDATE teams SET current_stage = %s WHERE id = %s", ("Deal Room", data.team_id))

    conn.commit()
    cur.close()
    conn.close()

    return {"message": "Thesis submitted successfully"}

@app.get("/api/thesis/{team_id}")
def get_thesis(team_id: int, payload: dict = Depends(verify_token)):
    conn = get_connection()
    cur = conn.cursor()
    clock = _clock(cur)
    cur.execute("""
        SELECT selected_thesis, report, submitted_at, target_sector, target_subsector,
               deal_size_min, deal_size_max, value_creation, hold_profile,
               return_objective, submitted_week
        FROM thesis_submissions
        WHERE team_id = %s
    """, (team_id,))
    row = cur.fetchone()
    cur.close()
    conn.close()

    if not row:
        return {"submitted": False, "deadline_passed": clock > 1,
                "week_label": sim.week_label(clock)}

    return {
        "submitted": True,
        "selected_thesis": row[0],
        "report": row[1],
        "submitted_at": str(row[2]),
        "target_sector": row[3], "target_subsector": row[4],
        "deal_size_min": row[5], "deal_size_max": row[6],
        "value_creation": row[7], "hold_profile": row[8],
        "return_objective": row[9], "submitted_week": row[10],
        "week_label": sim.week_label(clock),
    }

# ── PORTFOLIO ──
@app.get("/api/portfolio/{team_id}")
def get_portfolio(team_id: int, payload: dict = Depends(verify_token)):
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT p.id, c.name, c.sector, c.revenue, c.ebitda, c.margin, p.status, p.invested_amount, p.requested_at, c.id
        FROM portfolio p
        JOIN companies c ON p.company_id = c.id
        WHERE p.team_id = %s
        ORDER BY p.requested_at DESC
    """, (team_id,))
    rows = cur.fetchall()
    cur.close()
    conn.close()

    return [
        {
            "id": row[0],
            "company_name": row[1],
            "sector": row[2],
            "revenue": row[3],
            "ebitda": row[4],
            "margin": row[5],
            "status": row[6],
            "invested_amount": row[7],
            "requested_at": str(row[8]),
            "company_id": row[9],
        }
        for row in rows
    ]

@app.post("/api/portfolio/request-cim")
def request_cim(data: dict, payload: dict = Depends(verify_token)):
    """Gate 2 — SIM/CIM released on request. Every request is logged and timestamped."""
    team_id = data.get("team_id")
    company_id = data.get("company_id")

    conn = get_connection()
    cur = conn.cursor()

    cur.execute("""
        INSERT INTO portfolio (team_id, company_id, status, requested_at, cim_requested_at)
        VALUES (%s, %s, 'CIM_REQUESTED', NOW(), NOW())
        ON CONFLICT (team_id, company_id)
        DO UPDATE SET cim_requested_at = COALESCE(portfolio.cim_requested_at, NOW())
    """, (team_id, company_id))

    cur.execute("""
        INSERT INTO team_activities (team_id, action, detail, created_at)
        VALUES (%s, %s, (SELECT name FROM companies WHERE id = %s), NOW())
    """, (team_id, "Requested CIM", company_id))

    conn.commit()
    cur.close()
    conn.close()

    return {"message": "CIM requested successfully"}


# ── Gate 3: data room access, admin-granted ──
@app.post("/api/dataroom/request")
def request_dataroom(data: dict, payload: dict = Depends(verify_token)):
    team_id = data.get("team_id")
    company_id = data.get("company_id")

    conn = get_connection(); cur = conn.cursor()
    cur.execute("""SELECT cim_requested_at, dataroom_status FROM portfolio
                   WHERE team_id=%s AND company_id=%s""", (team_id, company_id))
    row = cur.fetchone()
    if not row or not row[0]:
        cur.close(); conn.close()
        raise HTTPException(status_code=400, detail="Request the CIM before requesting data room access")
    if row[1] == "GRANTED":
        cur.close(); conn.close()
        return {"status": "GRANTED"}

    cur.execute("""UPDATE portfolio SET dataroom_status='PENDING', dataroom_requested_at=NOW()
                   WHERE team_id=%s AND company_id=%s""", (team_id, company_id))
    cur.execute("""INSERT INTO team_activities (team_id, action, detail, created_at)
                   VALUES (%s,%s,(SELECT name FROM companies WHERE id=%s),NOW())""",
                (team_id, "Requested data room access", company_id))
    _bump_revision(cur)
    conn.commit(); cur.close(); conn.close()
    return {"status": "PENDING"}


@app.get("/api/admin/dataroom-requests")
def admin_dataroom_requests(payload: dict = Depends(verify_token)):
    if payload.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin only")
    conn = get_connection(); cur = conn.cursor()
    cur.execute("""SELECT p.team_id, t.name, p.company_id, c.name, c.sector,
                          p.dataroom_status, p.dataroom_requested_at, p.dataroom_note,
                          p.cim_requested_at
                   FROM portfolio p
                   JOIN teams t ON t.id=p.team_id
                   JOIN companies c ON c.id=p.company_id
                   WHERE p.dataroom_status IS NOT NULL
                   ORDER BY (p.dataroom_status='PENDING') DESC, p.dataroom_requested_at DESC""")
    rows = cur.fetchall()
    cur.close(); conn.close()
    return {"requests": [{
        "team_id": r[0], "team": r[1], "company_id": r[2], "company": r[3], "sector": r[4],
        "status": r[5], "requested_at": str(r[6]) if r[6] else None, "note": r[7],
        "cim_requested_at": str(r[8]) if r[8] else None,
    } for r in rows]}


@app.post("/api/admin/dataroom-decide")
def admin_dataroom_decide(data: dict, payload: dict = Depends(verify_token)):
    if payload.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin only")
    decision = str(data.get("decision", "")).upper()
    if decision not in ("GRANTED", "DENIED"):
        raise HTTPException(status_code=400, detail="decision must be GRANTED or DENIED")

    conn = get_connection(); cur = conn.cursor()
    cur.execute("""UPDATE portfolio SET dataroom_status=%s, dataroom_note=%s
                   WHERE team_id=%s AND company_id=%s""",
                (decision, data.get("note"), data.get("team_id"), data.get("company_id")))
    cur.execute("""INSERT INTO team_activities (team_id, action, detail, created_at)
                   VALUES (%s,%s,(SELECT name FROM companies WHERE id=%s),NOW())""",
                (data.get("team_id"), f"Data room {decision.lower()}", data.get("company_id")))
    _bump_revision(cur)
    conn.commit(); cur.close(); conn.close()
    return {"status": decision}


# ── Gate 4: binding offer (one per team per asset), professor accepts/rejects ──
@app.post("/api/offer/submit")
def submit_offer(data: dict, payload: dict = Depends(verify_token)):
    team_id = data.get("team_id")
    company_id = data.get("company_id")
    amount = data.get("amount")

    try:
        amount = float(amount)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Enter a valid offer amount in $M")
    if amount <= 0:
        raise HTTPException(status_code=400, detail="Offer must be greater than zero")

    conn = get_connection(); cur = conn.cursor()
    clock = _clock(cur)
    if not sim.can_invest(clock):
        cur.close(); conn.close()
        raise HTTPException(status_code=400, detail=(
            f"Offers can only be submitted during the investment period "
            f"(W{sim.INVEST_OPEN_WEEK}–W{sim.INVEST_CLOSE_WEEK})"))

    company = _company_row(cur, company_id)
    if not company:
        cur.close(); conn.close()
        raise HTTPException(status_code=404, detail="Company not found")

    cur.execute("""SELECT dataroom_status, offer_status FROM portfolio
                   WHERE team_id=%s AND company_id=%s""", (team_id, company_id))
    row = cur.fetchone()
    if not row or row[0] != "GRANTED":
        cur.close(); conn.close()
        raise HTTPException(status_code=400, detail="Data room access must be granted before offering")
    if row[1] in ("PENDING", "ACCEPTED"):
        cur.close(); conn.close()
        raise HTTPException(status_code=400, detail="An offer has already been submitted for this asset")

    # QoE remains a required diligence deliverable before committing capital
    cur.execute("SELECT 1 FROM quality_of_earnings WHERE team_id=%s AND company_id=%s",
                (team_id, company_id))
    if not cur.fetchone():
        cur.close(); conn.close()
        raise HTTPException(status_code=400, detail="Submit your Quality of Earnings analysis before offering")

    cur.execute("SELECT available FROM teams WHERE id=%s", (team_id,))
    trow = cur.fetchone()
    available = sim.parse_money(trow[0]) if trow else 0.0
    if amount > available:
        cur.close(); conn.close()
        raise HTTPException(status_code=400,
                            detail=f"Offer ${amount:.1f}M exceeds available capital ${available:.1f}M")

    cur.execute("""UPDATE portfolio SET offer_amount=%s, offer_rationale=%s,
                                        offer_status='PENDING', offer_submitted_at=NOW()
                   WHERE team_id=%s AND company_id=%s""",
                (round(amount, 2), data.get("rationale"), team_id, company_id))
    cur.execute("""INSERT INTO team_activities (team_id, action, detail, created_at)
                   VALUES (%s,%s,%s,NOW())""",
                (team_id, "Submitted binding offer", f"{company['name']} — ${amount:.1f}M"))
    _bump_revision(cur)
    conn.commit(); cur.close(); conn.close()
    return {"status": "PENDING", "amount": round(amount, 1)}


@app.get("/api/admin/offers")
def admin_offers(payload: dict = Depends(verify_token)):
    if payload.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin only")
    conn = get_connection(); cur = conn.cursor()
    cur.execute("""SELECT p.team_id, t.name, p.company_id, c.name, c.sector, c.ebitda,
                          p.offer_amount, p.offer_rationale, p.offer_status,
                          p.offer_submitted_at, p.offer_note
                   FROM portfolio p
                   JOIN teams t ON t.id=p.team_id
                   JOIN companies c ON c.id=p.company_id
                   WHERE p.offer_status IS NOT NULL
                   ORDER BY (p.offer_status='PENDING') DESC, p.offer_submitted_at DESC""")
    rows = cur.fetchall()
    macro = sim.MACRO_BASELINE
    out = []
    for r in rows:
        comp = {"revenue": None, "ebitda": r[5], "sector": r[4], "score": None}
        fair = None
        try:
            crow = _company_row(cur, r[2])
            if crow:
                fair = round(sim.init_state(crow, macro)["entry_equity"], 1)
        except Exception:
            pass
        out.append({
            "team_id": r[0], "team": r[1], "company_id": r[2], "company": r[3],
            "sector": r[4], "amount": r[6], "rationale": r[7], "status": r[8],
            "submitted_at": str(r[9]) if r[9] else None, "note": r[10],
            "fair_value": fair,
        })
    cur.close(); conn.close()
    return {"offers": out}


@app.post("/api/admin/offer-decide")
def admin_offer_decide(data: dict, payload: dict = Depends(verify_token)):
    """Accepting an offer executes the acquisition at the offered price."""
    if payload.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin only")
    decision = str(data.get("decision", "")).upper()
    if decision not in ("ACCEPTED", "REJECTED"):
        raise HTTPException(status_code=400, detail="decision must be ACCEPTED or REJECTED")

    team_id = data.get("team_id")
    company_id = data.get("company_id")

    conn = get_connection(); cur = conn.cursor()
    clock = _clock(cur)
    week = sim.live_week(clock)

    cur.execute("""SELECT offer_amount, offer_status FROM portfolio
                   WHERE team_id=%s AND company_id=%s""", (team_id, company_id))
    row = cur.fetchone()
    if not row or row[1] != "PENDING":
        cur.close(); conn.close()
        raise HTTPException(status_code=400, detail="No pending offer for this asset")
    amount = float(row[0] or 0)

    cur.execute("""UPDATE portfolio SET offer_status=%s, offer_note=%s, offer_decided_at=NOW()
                   WHERE team_id=%s AND company_id=%s""",
                (decision, data.get("note"), team_id, company_id))

    executed = None
    if decision == "ACCEPTED":
        if not sim.can_invest(clock):
            cur.close(); conn.close()
            raise HTTPException(status_code=400, detail=(
                f"Cannot execute in {sim.week_label(clock)} — investment period is "
                f"W{sim.INVEST_OPEN_WEEK}–W{sim.INVEST_CLOSE_WEEK}"))

        cur.execute("""SELECT COUNT(*) FROM portfolio
                       WHERE team_id=%s AND status IN ('INVESTED','EXITED')""", (team_id,))
        if cur.fetchone()[0] >= sim.MAX_INVESTMENTS:
            cur.close(); conn.close()
            raise HTTPException(status_code=400,
                                detail=f"Team is at the {sim.MAX_INVESTMENTS}-investment ceiling")

        cur.execute("SELECT COUNT(*) FROM portfolio WHERE team_id=%s AND close_week=%s",
                    (team_id, week))
        if cur.fetchone()[0] >= sim.ACQUISITIONS_PER_WEEK:
            cur.close(); conn.close()
            raise HTTPException(status_code=400,
                                detail=f"Team already closed {sim.ACQUISITIONS_PER_WEEK} deals this week")

        cur.execute("SELECT available, deployed FROM teams WHERE id=%s", (team_id,))
        trow = cur.fetchone()
        available = sim.parse_money(trow[0]) if trow else 0.0
        deployed = sim.parse_money(trow[1]) if trow and trow[1] else 0.0
        if amount > available:
            cur.close(); conn.close()
            raise HTTPException(status_code=400,
                                detail=f"Offer ${amount:.1f}M exceeds team capital ${available:.1f}M")

        company = _company_row(cur, company_id)
        v = sim.vintage_for(week)
        cur.execute("""UPDATE portfolio SET status='INVESTED', invested_amount=%s,
                                            close_week=%s, vintage=%s
                       WHERE team_id=%s AND company_id=%s""",
                    (f"${amount:.1f}M", week, v["name"] if v else None, team_id, company_id))
        _create_holding(cur, team_id, company_id, company, _latest_macro(cur), week)
        cur.execute("UPDATE teams SET available=%s, deployed=%s, status='ACTIVE' WHERE id=%s",
                    (f"${available - amount:.1f}M", f"${deployed + amount:.1f}M", team_id))
        cur.execute("""INSERT INTO team_activities (team_id, action, detail, created_at)
                       VALUES (%s,%s,%s,NOW())""",
                    (team_id, "Acquisition closed",
                     f"{company['name']} — ${amount:.1f}M ({v['name'] if v else 'n/a'}, closed W{week})"))
        executed = {"price": round(amount, 1), "vintage": v["name"] if v else None, "close_week": week}
    else:
        cur.execute("""INSERT INTO team_activities (team_id, action, detail, created_at)
                       VALUES (%s,%s,(SELECT name FROM companies WHERE id=%s),NOW())""",
                    (team_id, "Offer rejected", company_id))

    _bump_revision(cur)
    conn.commit(); cur.close(); conn.close()
    return {"status": decision, "executed": executed}

# ── INVEST QUOTE + PROCEED TO INVEST ──
@app.get("/api/portfolio/quote/{team_id}/{company_id}")
def invest_quote(team_id: int, company_id: int, payload: dict = Depends(verify_token)):
    conn = get_connection(); cur = conn.cursor()
    company = _company_row(cur, company_id)
    if not company:
        cur.close(); conn.close()
        raise HTTPException(status_code=404, detail="Company not found")
    macro = _latest_macro(cur)
    price = round(sim.init_state(company, sim.MACRO_BASELINE)["entry_equity"], 1)
    clock = _clock(cur)
    cur.execute("""SELECT status, cim_requested_at, dataroom_status, offer_status,
                          offer_amount, offer_note, close_week, vintage
                   FROM portfolio WHERE team_id=%s AND company_id=%s""", (team_id, company_id))
    prow = cur.fetchone()
    cur.execute("SELECT 1 FROM quality_of_earnings WHERE team_id=%s AND company_id=%s", (team_id, company_id))
    qoe = cur.fetchone() is not None
    cur.execute("SELECT available FROM teams WHERE id=%s", (team_id,))
    trow = cur.fetchone()
    cur.execute("""SELECT COUNT(*) FROM portfolio
                   WHERE team_id=%s AND status IN ('INVESTED','EXITED')""", (team_id,))
    executed = cur.fetchone()[0]
    week = sim.live_week(clock)
    cur.execute("SELECT COUNT(*) FROM portfolio WHERE team_id=%s AND close_week=%s", (team_id, week))
    this_week = cur.fetchone()[0]
    cur.close(); conn.close()

    status = prow[0] if prow else None
    cim_at = prow[1] if prow else None
    dr = prow[2] if prow else None
    offer_status = prow[3] if prow else None

    # Sequential gates — each unlocks only when the previous one clears
    gates = [
        {"n": 1, "name": "Teaser", "state": "CLEARED"},
        {"n": 2, "name": "CIM / SIM requested",
         "state": "CLEARED" if cim_at else "OPEN"},
        {"n": 3, "name": "Data room access",
         "state": ("CLEARED" if dr == "GRANTED" else
                   "PENDING" if dr == "PENDING" else
                   "DENIED" if dr == "DENIED" else
                   "OPEN" if cim_at else "LOCKED")},
        {"n": 4, "name": "Quality of Earnings",
         "state": "CLEARED" if qoe else ("OPEN" if dr == "GRANTED" else "LOCKED")},
        {"n": 5, "name": "Binding offer",
         "state": ("CLEARED" if offer_status == "ACCEPTED" else
                   "PENDING" if offer_status == "PENDING" else
                   "REJECTED" if offer_status == "REJECTED" else
                   "OPEN" if (qoe and dr == "GRANTED") else "LOCKED")},
    ]

    return {
        "company_id": company_id, "name": company["name"], "price": price,
        "qoe_submitted": qoe,
        "invested": status == "INVESTED",
        "exited": status == "EXITED",
        "has_access": dr == "GRANTED",           # data room readable
        "in_pipeline": prow is not None,
        "cim_requested": bool(cim_at),
        "dataroom_status": dr,
        "dataroom_note": prow[5] if prow else None,
        "offer_status": offer_status,
        "offer_amount": prow[4] if prow else None,
        "offer_note": prow[5] if prow else None,
        "close_week": prow[6] if prow else None,
        "vintage": prow[7] if prow else None,
        "gates": gates,
        "fund_available": sim.parse_money(trow[0]) if trow else 0.0,
        "week_label": sim.week_label(clock),
        "can_invest": sim.can_invest(clock),
        "investments_used": executed, "max_investments": sim.MAX_INVESTMENTS,
        "acquisitions_this_week": this_week, "acquisitions_per_week": sim.ACQUISITIONS_PER_WEEK,
    }


@app.post("/api/portfolio/invest")
def invest(data: dict, payload: dict = Depends(verify_token)):
    team_id = data.get("team_id")
    company_id = data.get("company_id")
    conn = get_connection(); cur = conn.cursor()
    company = _company_row(cur, company_id)
    if not company:
        cur.close(); conn.close()
        raise HTTPException(status_code=404, detail="Company not found")

    # Gate: Quality of Earnings must be submitted first
    cur.execute("SELECT 1 FROM quality_of_earnings WHERE team_id=%s AND company_id=%s", (team_id, company_id))
    if not cur.fetchone():
        cur.close(); conn.close()
        raise HTTPException(status_code=400, detail="Submit your Quality of Earnings analysis before investing")

    cur.execute("SELECT status FROM portfolio WHERE team_id=%s AND company_id=%s", (team_id, company_id))
    prow = cur.fetchone()
    if prow and prow[0] == "INVESTED":
        cur.close(); conn.close()
        raise HTTPException(status_code=400, detail="Already invested in this company")

    # Exclusive ownership: a company can only be acquired by one team
    cur.execute("""SELECT t.name FROM portfolio p JOIN teams t ON t.id = p.team_id
                   WHERE p.company_id=%s AND p.status='INVESTED' AND p.team_id <> %s LIMIT 1""",
                (company_id, team_id))
    owner = cur.fetchone()
    if owner:
        cur.close(); conn.close()
        raise HTTPException(status_code=409,
                            detail=f"{company['name']} has already been acquired by {owner[0]}")

    macro = _latest_macro(cur)
    clock = _clock(cur)
    week = sim.live_week(clock)

    # ── Phase 2 only: acquisitions execute in W1–W3 ──
    if not sim.can_invest(clock):
        cur.close(); conn.close()
        lbl = sim.week_label(clock)
        raise HTTPException(status_code=400, detail=(
            f"Acquisitions are closed in {lbl}. The investment period is "
            f"W{sim.INVEST_OPEN_WEEK}–W{sim.INVEST_CLOSE_WEEK}."))

    # ── Fund ceiling: 6 investments, counted at execution ──
    cur.execute("SELECT COUNT(*) FROM portfolio WHERE team_id=%s AND status IN ('INVESTED','EXITED')",
                (team_id,))
    executed = cur.fetchone()[0]
    if executed >= sim.MAX_INVESTMENTS:
        cur.close(); conn.close()
        raise HTTPException(status_code=400,
                            detail=f"Fund ceiling reached — maximum {sim.MAX_INVESTMENTS} investments")

    # ── Cap: 2 acquisitions per team per week, non-cumulative ──
    cur.execute("SELECT COUNT(*) FROM portfolio WHERE team_id=%s AND close_week=%s", (team_id, week))
    this_week = cur.fetchone()[0]
    if this_week >= sim.ACQUISITIONS_PER_WEEK:
        cur.close(); conn.close()
        raise HTTPException(status_code=400, detail=(
            f"Weekly limit reached — {sim.ACQUISITIONS_PER_WEEK} acquisitions per week "
            f"(unused capacity does not carry forward)"))

    price = round(sim.init_state(company, sim.MACRO_BASELINE)["entry_equity"], 1)
    # An accepted binding offer sets the price actually paid
    cur.execute("""SELECT offer_amount, offer_status FROM portfolio
                   WHERE team_id=%s AND company_id=%s""", (team_id, company_id))
    orow = cur.fetchone()
    if orow and orow[1] == "ACCEPTED" and orow[0]:
        price = round(float(orow[0]), 1)

    cur.execute("SELECT available, deployed FROM teams WHERE id=%s", (team_id,))
    trow = cur.fetchone()
    available = sim.parse_money(trow[0]) if trow else 0.0
    deployed = sim.parse_money(trow[1]) if trow and trow[1] else 0.0
    if price > available:
        cur.close(); conn.close()
        raise HTTPException(status_code=400,
                            detail=f"Price ${price:.1f}M exceeds available capital ${available:.1f}M")

    v = sim.vintage_for(week)
    vintage_name = v["name"] if v else None

    # Portfolio row -> INVESTED, stamped with the deployment week (closes at week-end)
    cur.execute("""INSERT INTO portfolio (team_id, company_id, status, invested_amount,
                                          requested_at, close_week, vintage)
                   VALUES (%s,%s,'INVESTED',%s,NOW(),%s,%s)
                   ON CONFLICT (team_id, company_id)
                   DO UPDATE SET status='INVESTED', invested_amount=EXCLUDED.invested_amount,
                                 close_week=EXCLUDED.close_week, vintage=EXCLUDED.vintage""",
                (team_id, company_id, f"${price:.1f}M", week, vintage_name))

    # Initialize the holding's financial model at acquisition
    _create_holding(cur, team_id, company_id, company, macro, week)

    new_available = available - price
    cur.execute("UPDATE teams SET available=%s, deployed=%s, status='ACTIVE' WHERE id=%s",
                (f"${new_available:.1f}M", f"${deployed + price:.1f}M", team_id))
    cur.execute("""INSERT INTO team_activities (team_id, action, detail, created_at)
                   VALUES (%s,%s,%s,NOW())""",
                (team_id, "Invested", f"{company['name']} — ${price:.1f}M equity"))

    conn.commit(); cur.close(); conn.close()
    return {"invested": True, "price": price, "available_after": round(new_available, 1)}

# ── QUALITY OF EARNINGS ──
@app.post("/api/quality-of-earnings")
def submit_qoe(data: QualityOfEarnings, payload: dict = Depends(verify_token)):
    conn = get_connection()
    cur = conn.cursor()

    # One-time submission per company
    cur.execute("SELECT submitted_at FROM quality_of_earnings WHERE team_id=%s AND company_id=%s",
                (data.team_id, data.company_id))
    if cur.fetchone():
        cur.close(); conn.close()
        raise HTTPException(status_code=400,
                            detail="Your Quality of Earnings for this company has already been submitted")

    cur.execute("""
        INSERT INTO quality_of_earnings
        (team_id, company_id, reported_ebitda, adjusted_ebitda, revenue_growth, one_time_items, earnings_assessment, investment_rationale, submitted_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW())
    """, (data.team_id, data.company_id, data.reported_ebitda, data.adjusted_ebitda, data.revenue_growth, data.one_time_items, data.earnings_assessment, data.investment_rationale))

    cur.execute("""
        INSERT INTO team_activities (team_id, action, detail, created_at)
        VALUES (%s, 'Submitted Quality of Earnings', (SELECT name FROM companies WHERE id = %s), NOW())
    """, (data.team_id, data.company_id))

    conn.commit()
    cur.close()
    conn.close()

    return {"message": "Quality of Earnings submitted"}

@app.get("/api/quality-of-earnings/{team_id}/{company_id}")
def get_qoe(team_id: int, company_id: int, payload: dict = Depends(verify_token)):
    conn = get_connection(); cur = conn.cursor()
    cur.execute("""SELECT reported_ebitda, adjusted_ebitda, revenue_growth, one_time_items,
                          earnings_assessment, investment_rationale, submitted_at
                   FROM quality_of_earnings WHERE team_id=%s AND company_id=%s""",
                (team_id, company_id))
    r = cur.fetchone()
    cur.close(); conn.close()
    if not r:
        return {"submitted": False}
    return {"submitted": True, "reported_ebitda": r[0], "adjusted_ebitda": r[1],
            "revenue_growth": r[2], "one_time_items": r[3], "earnings_assessment": r[4],
            "investment_rationale": r[5], "submitted_at": str(r[6])}


# ── ADMIN: all team submissions (thesis + quality of earnings) ──
@app.get("/api/admin/submissions")
def admin_submissions(payload: dict = Depends(verify_token)):
    if payload.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin only")

    conn = get_connection(); cur = conn.cursor()
    cur.execute("SELECT id, name FROM teams ORDER BY id")
    teams = cur.fetchall()

    cur.execute("""SELECT team_id, selected_thesis, report, submitted_at, target_sector,
                          target_subsector, deal_size_min, deal_size_max, value_creation,
                          hold_profile, return_objective, submitted_week
                   FROM thesis_submissions""")
    thesis_by_team = {r[0]: {
        "selected_thesis": r[1], "report": r[2], "submitted_at": str(r[3]),
        "target_sector": r[4], "target_subsector": r[5],
        "deal_size_min": r[6], "deal_size_max": r[7], "value_creation": r[8],
        "hold_profile": r[9], "return_objective": r[10], "submitted_week": r[11],
    } for r in cur.fetchall()}

    cur.execute("""SELECT q.team_id, c.name, q.reported_ebitda, q.adjusted_ebitda, q.revenue_growth,
                          q.one_time_items, q.earnings_assessment, q.investment_rationale, q.submitted_at
                   FROM quality_of_earnings q JOIN companies c ON c.id = q.company_id
                   ORDER BY q.submitted_at DESC""")
    qoe_by_team = {}
    for r in cur.fetchall():
        qoe_by_team.setdefault(r[0], []).append({
            "company_name": r[1], "reported_ebitda": r[2], "adjusted_ebitda": r[3],
            "revenue_growth": r[4], "one_time_items": r[5], "earnings_assessment": r[6],
            "investment_rationale": r[7], "submitted_at": str(r[8]),
        })

    cur.close(); conn.close()
    out = []
    for tid, name in teams:
        out.append({"team_id": tid, "name": name,
                    "thesis": thesis_by_team.get(tid),
                    "qoe": qoe_by_team.get(tid, [])})
    return {"teams": out}


# ── MACRO CONDITIONS ──
@app.get("/api/conditions")
def get_conditions():
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT interest_rate, inflation_rate, unemployment_rate, consumer_confidence, week FROM macro_conditions ORDER BY id DESC LIMIT 1")
    row = cur.fetchone()
    cur.close()
    conn.close()

    if not row:
        return {"interest_rate": 5.5, "inflation_rate": 3.5, "unemployment_rate": 4.5, "consumer_confidence": 85, "week": 1}

    return {"interest_rate": row[0], "inflation_rate": row[1], "unemployment_rate": row[2], "consumer_confidence": row[3], "week": row[4]}

@app.put("/api/conditions")
def update_conditions(data: MacroConditions, payload: dict = Depends(verify_token)):
    if payload.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin only")

    conn = get_connection()
    cur = conn.cursor()
    week = _current_week(cur)

    # Previous macro applied for this week (baseline for the delta)
    cur.execute("""SELECT interest_rate, inflation_rate, unemployment_rate, consumer_confidence
                   FROM macro_history WHERE week=%s""", (week,))
    pm = cur.fetchone()
    prev = ({"interest_rate": pm[0], "inflation_rate": pm[1], "unemployment_rate": pm[2],
             "consumer_confidence": pm[3]} if pm else
            {"interest_rate": data.interest_rate, "inflation_rate": data.inflation_rate,
             "unemployment_rate": data.unemployment_rate, "consumer_confidence": data.consumer_confidence})
    new = {"interest_rate": data.interest_rate, "inflation_rate": data.inflation_rate,
           "unemployment_rate": data.unemployment_rate, "consumer_confidence": data.consumer_confidence}
    delta = {k: new[k] - prev.get(k, new[k]) for k in new}

    # Record the new macro reading
    cur.execute("""
        INSERT INTO macro_conditions (interest_rate, inflation_rate, unemployment_rate, consumer_confidence, week, updated_at)
        VALUES (%s, %s, %s, %s, %s, NOW())
    """, (data.interest_rate, data.inflation_rate, data.unemployment_rate, data.consumer_confidence, week))

    # Human-readable label describing what the professor changed
    _names = {"interest_rate": "Rate", "inflation_rate": "Infl",
              "unemployment_rate": "Unemp", "consumer_confidence": "Conf"}
    _fmt = lambda v: (f"{v:g}")
    changed = [f"{_names[k]} {_fmt(prev.get(k, new[k]))}→{_fmt(new[k])}"
               for k in new if abs(delta.get(k, 0)) > 1e-9]
    event_label = ", ".join(changed) if changed else "Conditions update"

    # Log the change so every company profile (owned or not) can show a column for it
    if not sim.is_macro_neutral(delta):
        cur.execute("""INSERT INTO market_events (kind, week, payload, label)
                       VALUES ('macro', %s, %s::jsonb, %s)""",
                    (week, json.dumps(new), event_label[:160]))

    # Apply the delta to every INVESTED holding immediately (changes appear mid-week)
    applied = 0
    if not sim.is_macro_neutral(delta):
        cur.execute("""SELECT h.team_id, h.company_id, h.state FROM holding_financials h
                       JOIN portfolio p ON p.team_id=h.team_id AND p.company_id=h.company_id
                       WHERE p.status='INVESTED'""")
        for team_id, company_id, raw in cur.fetchall():
            state = raw if isinstance(raw, dict) else json.loads(raw)
            company = _company_row(cur, company_id)
            if not company:
                continue
            sim.apply_macro(state, company["sector"], delta)
            _save_state(cur, team_id, company_id, state, week)
            _snapshot(cur, team_id, company_id, week, state, event_label)
            applied += 1
        # keep macro_history[week] = latest applied, and flag the week as non-quiet
        cur.execute("""INSERT INTO macro_history (week, interest_rate, inflation_rate, unemployment_rate, consumer_confidence)
                       VALUES (%s,%s,%s,%s,%s)
                       ON CONFLICT (week) DO UPDATE SET interest_rate=EXCLUDED.interest_rate,
                         inflation_rate=EXCLUDED.inflation_rate, unemployment_rate=EXCLUDED.unemployment_rate,
                         consumer_confidence=EXCLUDED.consumer_confidence""",
                    (week, new["interest_rate"], new["inflation_rate"], new["unemployment_rate"], new["consumer_confidence"]))
        cur.execute("UPDATE sim_state SET macro_changed=TRUE WHERE id=1")

    # Always signal clients — conditions changed even if no holdings exist yet,
    # because un-owned company profiles are computed from current conditions.
    _bump_revision(cur)

    conn.commit()
    cur.close()
    conn.close()

    return {"message": "Macro conditions updated", "holdings_updated": applied,
            "delta": {k: round(v, 3) for k, v in delta.items()}}

# ── ECONOMIC BRIEFINGS ──
@app.get("/api/briefings")
def get_briefings():
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT id, title, tag, body, impact, week FROM economic_briefings ORDER BY id DESC")
    rows = cur.fetchall()
    cur.close()
    conn.close()

    return [{"id": r[0], "title": r[1], "tag": r[2], "body": r[3], "impact": r[4], "week": r[5]} for r in rows]

@app.post("/api/briefings")
def add_briefing(data: EconomicBriefing, payload: dict = Depends(verify_token)):
    if payload.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin only")

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO economic_briefings (title, tag, body, impact, week)
        VALUES (%s, %s, %s, %s, %s) RETURNING id
    """, (data.title, data.tag, data.body, data.impact, data.week))

    new_id = cur.fetchone()[0]

    applied = _apply_briefing_to_holdings(
        cur, _current_week(cur),
        new={"title": data.title, "body": data.body, "impact": data.impact, "tag": data.tag},
        label=f"Briefing: {data.title}",
    )

    _bump_revision(cur)
    conn.commit()
    cur.close()
    conn.close()

    return {"id": new_id, "message": "Briefing added", "holdings_updated": applied}

@app.put("/api/briefings/{briefing_id}")
def update_briefing(briefing_id: int, data: EconomicBriefing, payload: dict = Depends(verify_token)):
    if payload.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin only")

    conn = get_connection()
    cur = conn.cursor()

    cur.execute("SELECT title, tag, body, impact FROM economic_briefings WHERE id=%s", (briefing_id,))
    o = cur.fetchone()
    old = {"title": o[0], "tag": o[1], "body": o[2], "impact": o[3]} if o else None

    cur.execute("""
        UPDATE economic_briefings SET title=%s, tag=%s, body=%s, impact=%s, week=%s WHERE id=%s
    """, (data.title, data.tag, data.body, data.impact, data.week, briefing_id))

    _apply_briefing_to_holdings(
        cur, _current_week(cur), old=old,
        new={"title": data.title, "body": data.body, "impact": data.impact, "tag": data.tag},
        label=f"Briefing updated: {data.title}",
    )

    _bump_revision(cur)
    conn.commit()
    cur.close()
    conn.close()

    return {"message": "Briefing updated"}

@app.delete("/api/briefings/{briefing_id}")
def delete_briefing(briefing_id: int, payload: dict = Depends(verify_token)):
    if payload.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin only")

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT title, tag, body, impact FROM economic_briefings WHERE id=%s", (briefing_id,))
    o = cur.fetchone()
    old = {"title": o[0], "tag": o[1], "body": o[2], "impact": o[3]} if o else None

    cur.execute("DELETE FROM economic_briefings WHERE id=%s", (briefing_id,))

    if old:
        _apply_briefing_to_holdings(cur, _current_week(cur), old=old,
                                    label=f"Briefing withdrawn: {old['title']}")

    _bump_revision(cur)
    conn.commit()
    cur.close()
    conn.close()

    return {"message": "Briefing deleted"}

# ── INDUSTRY CONDITIONS ──
@app.get("/api/industry")
def get_industry():
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT id, sector, status, summary, ebitda_range, multiple FROM industry_conditions ORDER BY id")
    rows = cur.fetchall()
    cur.close()
    conn.close()

    return [{"id": r[0], "sector": r[1], "status": r[2], "summary": r[3], "ebitdaRange": r[4], "multiple": r[5]} for r in rows]

@app.put("/api/industry/{condition_id}")
def update_industry(condition_id: int, data: IndustryCondition, payload: dict = Depends(verify_token)):
    if payload.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin only")

    conn = get_connection()
    cur = conn.cursor()
    week = _current_week(cur)

    # what it was before, so only the *change* moves company financials
    cur.execute("SELECT sector, status, multiple FROM industry_conditions WHERE id=%s", (condition_id,))
    old = cur.fetchone()
    old_status = old[1] if old else "NEUTRAL"

    cur.execute("""
        UPDATE industry_conditions SET sector=%s, status=%s, summary=%s, ebitda_range=%s, multiple=%s WHERE id=%s
    """, (data.sector, data.status, data.summary, data.ebitda_range, data.multiple, condition_id))

    status_changed = str(old_status or "").upper() != str(data.status or "").upper()
    mult_changed = (old[2] if old else None) != data.multiple

    applied = 0
    if status_changed or mult_changed:
        bits = [data.sector]
        if status_changed:
            bits.append(f"{old_status}→{data.status}")
        if mult_changed:
            bits.append(f"{data.multiple}")
        event_label = " ".join(bits)

        cur.execute("""INSERT INTO market_events (kind, week, payload, label)
                       VALUES ('industry', %s, %s::jsonb, %s)""",
                    (week, json.dumps({
                        "sector": data.sector, "old_status": old_status,
                        "status": data.status, "multiple": data.multiple,
                    }), event_label[:160]))

        # apply to every INVESTED holding in this sector, right away
        cur.execute("""SELECT h.team_id, h.company_id, h.state FROM holding_financials h
                       JOIN portfolio p ON p.team_id=h.team_id AND p.company_id=h.company_id
                       WHERE p.status='INVESTED'""")
        for team_id, company_id, raw in cur.fetchall():
            company = _company_row(cur, company_id)
            if not company or not sim.sectors_match(company["sector"], data.sector):
                continue
            state = raw if isinstance(raw, dict) else json.loads(raw)
            sim.apply_industry(state, old_status, data.status, data.multiple)
            _save_state(cur, team_id, company_id, state, week)
            _snapshot(cur, team_id, company_id, week, state, event_label)
            applied += 1

    _bump_revision(cur)
    conn.commit()
    cur.close()
    conn.close()

    return {"message": "Industry condition updated", "holdings_updated": applied}

# ── MARKET ALERTS ──
@app.get("/api/alerts")
def get_alerts():
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT id, type, title, sectors, color, detail, week FROM market_alerts ORDER BY id DESC")
    rows = cur.fetchall()
    cur.close()
    conn.close()

    return [{"id": r[0], "type": r[1], "title": r[2], "sectors": r[3], "color": r[4], "detail": r[5], "week": r[6]} for r in rows]

@app.post("/api/alerts")
def add_alert(data: MarketAlert, payload: dict = Depends(verify_token)):
    if payload.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin only")

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO market_alerts (type, title, sectors, color, detail, week)
        VALUES (%s, %s, %s, %s, %s, %s) RETURNING id
    """, (data.type, data.title, data.sectors, data.color, data.detail, data.week))

    new_id = cur.fetchone()[0]

    applied = _apply_alert_to_holdings(
        cur, _current_week(cur),
        new={"title": data.title, "detail": data.detail, "sectors": data.sectors, "type": data.type},
        label=f"{data.type}: {data.title}",
    )

    _bump_revision(cur)
    conn.commit()
    cur.close()
    conn.close()

    return {"id": new_id, "message": "Alert added", "holdings_updated": applied}

@app.put("/api/alerts/{alert_id}")
def update_alert(alert_id: int, data: MarketAlert, payload: dict = Depends(verify_token)):
    if payload.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin only")

    conn = get_connection()
    cur = conn.cursor()

    # capture the previous text so its shock can be lifted before the new one lands
    cur.execute("SELECT title, detail, sectors, type FROM market_alerts WHERE id=%s", (alert_id,))
    o = cur.fetchone()
    old = {"title": o[0], "detail": o[1], "sectors": o[2], "type": o[3]} if o else None

    cur.execute("""
        UPDATE market_alerts SET type=%s, title=%s, sectors=%s, color=%s, detail=%s, week=%s WHERE id=%s
    """, (data.type, data.title, data.sectors, data.color, data.detail, data.week, alert_id))

    _apply_alert_to_holdings(
        cur, _current_week(cur),
        old=old,
        new={"title": data.title, "detail": data.detail, "sectors": data.sectors, "type": data.type},
        label=f"{data.type} updated: {data.title}",
    )

    _bump_revision(cur)
    conn.commit()
    cur.close()
    conn.close()

    return {"message": "Alert updated"}

@app.delete("/api/alerts/{alert_id}")
def delete_alert(alert_id: int, payload: dict = Depends(verify_token)):
    if payload.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin only")

    conn = get_connection()
    cur = conn.cursor()
    # lift the shock when the wildcard is cleared
    cur.execute("SELECT title, detail, sectors, type FROM market_alerts WHERE id=%s", (alert_id,))
    o = cur.fetchone()
    old = {"title": o[0], "detail": o[1], "sectors": o[2], "type": o[3]} if o else None

    cur.execute("DELETE FROM market_alerts WHERE id=%s", (alert_id,))

    if old:
        _apply_alert_to_holdings(cur, _current_week(cur), old=old,
                                 label=f"Alert lifted: {old['title']}")

    _bump_revision(cur)
    conn.commit()
    cur.close()
    conn.close()

    return {"message": "Alert deleted"}

# ── COMPANIES ──
@app.get("/api/companies")
def get_companies(available_only: bool = False):
    """available_only=true hides companies already acquired by any team (Deal Room).
    Otherwise returns every company annotated with its acquirer (admin view)."""
    conn = get_connection()
    cur = conn.cursor()
    if available_only:
        cur.execute("""
            SELECT c.id, c.name, c.sector, c.revenue, c.ebitda, c.margin, c.score, NULL
            FROM companies c
            WHERE NOT EXISTS (
                SELECT 1 FROM portfolio p WHERE p.company_id = c.id AND p.status = 'INVESTED'
            )
            ORDER BY c.id
        """)
    else:
        cur.execute("""
            SELECT c.id, c.name, c.sector, c.revenue, c.ebitda, c.margin, c.score,
                   (SELECT t.name FROM portfolio p JOIN teams t ON t.id = p.team_id
                    WHERE p.company_id = c.id AND p.status = 'INVESTED' LIMIT 1)
            FROM companies c ORDER BY c.id
        """)
    rows = cur.fetchall()

    # Screening figures reflect the professor's current market conditions, so the
    # Deal Room shows what a company looks like *today* — not its baseline sheet.
    macro = _latest_macro(cur)
    delta = {k: macro.get(k, v) - v for k, v in sim.MACRO_BASELINE.items()}
    neutral = sim.is_macro_neutral(delta)

    cur.close()
    conn.close()

    out = []
    for r in rows:
        base = {"id": r[0], "name": r[1], "sector": r[2], "revenue": r[3],
                "ebitda": r[4], "margin": r[5], "score": r[6]}
        item = {**base, "acquired_by": r[7],
                "reported_revenue": r[3], "reported_ebitda": r[4], "reported_margin": r[5],
                "adjusted": False}
        if not neutral:
            try:
                st = sim.init_state(base, sim.MACRO_BASELINE)
                sim.apply_macro(st, base["sector"], delta)
                item["revenue"] = f"${st['revenue']:.1f}M"
                item["ebitda"] = f"${st['ebitda']:.1f}M"
                item["margin"] = f"{st['margin'] * 100:.0f}%"
                item["adjusted"] = True
            except Exception:
                pass
        out.append(item)
    return out

@app.get("/api/companies/{company_id}")
def get_company(company_id: int):
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT id, name, sector, revenue, ebitda, margin, score, description, opportunity, highlights, risks FROM companies WHERE id=%s", (company_id,))
    row = cur.fetchone()
    cur.close()
    conn.close()

    if not row:
        raise HTTPException(status_code=404, detail="Company not found")

    return {"id": row[0], "name": row[1], "sector": row[2], "revenue": row[3], "ebitda": row[4], "margin": row[5], "score": row[6], "description": row[7], "opportunity": row[8], "highlights": row[9], "risks": row[10]}

# ── COMPANY DOCUMENTS ──
@app.get("/api/documents/{company_id}")
def get_documents(company_id: int):
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT id, company_id, company_name, doc_type, file_name, file_url, uploaded_at
        FROM company_documents
        WHERE company_id = %s
        ORDER BY uploaded_at DESC
    """, (company_id,))
    rows = cur.fetchall()
    cur.close()
    conn.close()
    return [{"id": r[0], "company_id": r[1], "company_name": r[2], "doc_type": r[3], "file_name": r[4], "file_url": r[5], "uploaded_at": str(r[6])} for r in rows]

# Upload goes through the server so the Supabase key never reaches a browser.
# The frontend previously held a service-role key in source, which shipped it to
# every client. The key lives only in the backend's .env now.
@app.post("/api/documents/upload")
async def upload_document(
    company_id: int = Form(...),
    company_name: str = Form(...),
    doc_type: str = Form(...),
    file: UploadFile = File(...),
    payload: dict = Depends(verify_token),
):
    if payload.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin only")

    safe_name = os.path.basename(file.filename or "upload")
    path = f"company-{company_id}/{doc_type}-{int(time.time())}-{safe_name}"
    content = await file.read()

    try:
        storage = supabase_client.storage.from_("documents")
        storage.upload(
            path, content,
            {"content-type": file.content_type or "application/octet-stream",
             "upsert": "true"},
        )
        url = storage.get_public_url(path)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Storage upload failed: {e}")

    conn = get_connection(); cur = conn.cursor()
    cur.execute("""
        INSERT INTO company_documents (company_id, company_name, doc_type, file_name, file_url, storage_path)
        VALUES (%s, %s, %s, %s, %s, %s)
        RETURNING id
    """, (company_id, company_name, doc_type, safe_name, url, path))
    row = cur.fetchone()
    conn.commit(); cur.close(); conn.close()

    return {"id": row[0] if row else None, "file_name": safe_name,
            "file_url": url, "storage_path": path}


@app.post("/api/documents")
def save_document(data: dict, payload: dict = Depends(verify_token)):
    if payload.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin only")
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO company_documents (company_id, company_name, doc_type, file_name, file_url)
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT DO NOTHING
        RETURNING id
    """, (data["company_id"], data["company_name"], data["doc_type"], data["file_name"], data["file_url"]))
    conn.commit()
    cur.close()
    conn.close()
    return {"message": "Document saved"}

@app.delete("/api/documents/{doc_id}")
def delete_document(doc_id: int, payload: dict = Depends(verify_token)):
    if payload.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin only")
    conn = get_connection()
    cur = conn.cursor()
    # Remove the stored object too, so deleting a document doesn't leave an
    # orphaned file sitting in a public bucket.
    cur.execute("SELECT storage_path, company_id, file_name FROM company_documents WHERE id = %s", (doc_id,))
    row = cur.fetchone()
    if row:
        path = row[0] or f"company-{row[1]}/{row[2]}"
        try:
            supabase_client.storage.from_("documents").remove([path])
        except Exception as e:
            print("storage remove failed (continuing):", e)
    cur.execute("DELETE FROM company_documents WHERE id = %s", (doc_id,))
    conn.commit()
    cur.close()
    conn.close()
    return {"message": "Document deleted"}

# ── COMPANY GENERATION ──
@app.post("/api/companies/generate")
def generate_companies(data: GenerateCompaniesRequest, payload: dict = Depends(verify_token)):
    if payload.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin only")
    if data.count < 1 or data.count > 25:
        raise HTTPException(status_code=400, detail="Count must be between 1 and 25")

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT name FROM companies")
    existing_names = [r[0] for r in cur.fetchall()]

    batch = generate_batch(data.sector, data.profile, data.count, existing_names)
    created = []

    for c in batch:
        cur.execute("""
            INSERT INTO companies (name, sector, revenue, ebitda, margin, score, description, opportunity, highlights, risks)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
        """, (c["name"], c["sector"], c["revenue"], c["ebitda"], c["margin"],
              c["score"], c["description"], c["opportunity"], c["highlights"], c["risks"]))
        new_id = cur.fetchone()[0]

        xlsx_bytes = build_financial_model(c)
        file_name = f"{c['name'].replace(' ', '_').replace('.', '').replace(',', '')}_Financial_Model.xlsx"
        file_path = f"company-{new_id}/excel-{int(time.time())}-{file_name}"
        supabase_client.storage.from_("documents").upload(
            file_path, xlsx_bytes,
            {"content-type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
        )
        file_url = supabase_client.storage.from_("documents").get_public_url(file_path)

        cur.execute("""
            INSERT INTO company_documents (company_id, company_name, doc_type, file_name, file_url)
            VALUES (%s, %s, %s, %s, %s)
        """, (new_id, c["name"], "excel", file_name, file_url))

        created.append({"id": new_id, "name": c["name"], "sector": c["sector"],
                        "revenue": c["revenue"], "ebitda": c["ebitda"],
                        "margin": c["margin"], "score": c["score"]})

    conn.commit()
    cur.close()
    conn.close()

    return {"generated": len(created), "companies": created}


# ═══════════════════════════════════════════════════════════════════════════
#  SIMULATION ENGINE — Phase 1
#  Per-team/per-company financial state, weekly clock, decision levers.
# ═══════════════════════════════════════════════════════════════════════════

MAX_WEEK = 10


def init_sim_schema():
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS sim_state (
            id INTEGER PRIMARY KEY DEFAULT 1,
            current_week INTEGER DEFAULT 1
        );
        INSERT INTO sim_state (id, current_week) VALUES (1, 1)
        ON CONFLICT (id) DO NOTHING;

        -- unified append-only log of every professor change (macro + industry),
        -- so any company profile can show one column per change in order
        CREATE TABLE IF NOT EXISTS market_events (
            id SERIAL PRIMARY KEY,
            kind VARCHAR(20),
            week INTEGER,
            payload JSONB,
            label VARCHAR(160),
            created_at TIMESTAMP DEFAULT NOW()
        );

        CREATE TABLE IF NOT EXISTS macro_events (
            id SERIAL PRIMARY KEY,
            week INTEGER,
            interest_rate FLOAT, inflation_rate FLOAT,
            unemployment_rate FLOAT, consumer_confidence FLOAT,
            label VARCHAR(160),
            created_at TIMESTAMP DEFAULT NOW()
        );

        CREATE TABLE IF NOT EXISTS macro_history (
            week INTEGER PRIMARY KEY,
            interest_rate FLOAT, inflation_rate FLOAT,
            unemployment_rate FLOAT, consumer_confidence FLOAT
        );
        INSERT INTO macro_history (week, interest_rate, inflation_rate, unemployment_rate, consumer_confidence)
        VALUES (1, 5.5, 3.5, 4.5, 85) ON CONFLICT (week) DO NOTHING;

        CREATE TABLE IF NOT EXISTS holding_financials (
            team_id INTEGER,
            company_id INTEGER,
            as_of_week INTEGER,
            state JSONB,
            PRIMARY KEY (team_id, company_id)
        );

        CREATE TABLE IF NOT EXISTS financial_history (
            id SERIAL PRIMARY KEY,
            team_id INTEGER,
            company_id INTEGER,
            week INTEGER,
            state JSONB,
            snapshot_at TIMESTAMP DEFAULT NOW(),
            UNIQUE (team_id, company_id, week)
        );

        CREATE TABLE IF NOT EXISTS team_decisions (
            id SERIAL PRIMARY KEY,
            team_id INTEGER,
            company_id INTEGER,
            decision_id VARCHAR(50),
            decision_name VARCHAR(120),
            submitted_week INTEGER,
            apply_week INTEGER,
            cost FLOAT,
            mags JSONB,
            status VARCHAR(20) DEFAULT 'pending',
            created_at TIMESTAMP DEFAULT NOW()
        );

        ALTER TABLE holding_financials ADD COLUMN IF NOT EXISTS base_state JSONB;
        ALTER TABLE sim_state ADD COLUMN IF NOT EXISTS macro_changed BOOLEAN DEFAULT FALSE;

        -- 12-week clock: 0,1 = onboarding O1,O2 ; 2..11 = live weeks W1..W10
        ALTER TABLE sim_state ADD COLUMN IF NOT EXISTS clock INTEGER;
        UPDATE sim_state SET clock = GREATEST(COALESCE(current_week, 1), 1) + 1
            WHERE clock IS NULL;

        -- Phase 1 thesis deliverable fields
        ALTER TABLE thesis_submissions ADD COLUMN IF NOT EXISTS target_sector VARCHAR(80);
        ALTER TABLE thesis_submissions ADD COLUMN IF NOT EXISTS target_subsector VARCHAR(120);
        ALTER TABLE thesis_submissions ADD COLUMN IF NOT EXISTS deal_size_min FLOAT;
        ALTER TABLE thesis_submissions ADD COLUMN IF NOT EXISTS deal_size_max FLOAT;
        ALTER TABLE thesis_submissions ADD COLUMN IF NOT EXISTS value_creation TEXT;
        ALTER TABLE thesis_submissions ADD COLUMN IF NOT EXISTS hold_profile VARCHAR(80);
        ALTER TABLE thesis_submissions ADD COLUMN IF NOT EXISTS return_objective VARCHAR(80);
        ALTER TABLE thesis_submissions ADD COLUMN IF NOT EXISTS submitted_week VARCHAR(10);

        -- deal lifecycle: gates, vintage, exit
        ALTER TABLE portfolio ADD COLUMN IF NOT EXISTS cim_requested_at TIMESTAMP;
        ALTER TABLE portfolio ADD COLUMN IF NOT EXISTS dataroom_status VARCHAR(20);
        ALTER TABLE portfolio ADD COLUMN IF NOT EXISTS dataroom_requested_at TIMESTAMP;
        ALTER TABLE portfolio ADD COLUMN IF NOT EXISTS dataroom_note TEXT;
        ALTER TABLE portfolio ADD COLUMN IF NOT EXISTS offer_amount FLOAT;
        ALTER TABLE portfolio ADD COLUMN IF NOT EXISTS offer_rationale TEXT;
        ALTER TABLE portfolio ADD COLUMN IF NOT EXISTS offer_status VARCHAR(20);
        ALTER TABLE portfolio ADD COLUMN IF NOT EXISTS offer_submitted_at TIMESTAMP;
        ALTER TABLE portfolio ADD COLUMN IF NOT EXISTS offer_decided_at TIMESTAMP;
        ALTER TABLE portfolio ADD COLUMN IF NOT EXISTS offer_note TEXT;
        ALTER TABLE portfolio ADD COLUMN IF NOT EXISTS close_week INTEGER;
        ALTER TABLE portfolio ADD COLUMN IF NOT EXISTS vintage VARCHAR(20);
        ALTER TABLE portfolio ADD COLUMN IF NOT EXISTS exit_week INTEGER;
        ALTER TABLE portfolio ADD COLUMN IF NOT EXISTS exit_proceeds FLOAT;
        ALTER TABLE portfolio ADD COLUMN IF NOT EXISTS realized_moic FLOAT;
        ALTER TABLE portfolio ADD COLUMN IF NOT EXISTS exited_at TIMESTAMP;
        ALTER TABLE portfolio ADD COLUMN IF NOT EXISTS forced BOOLEAN DEFAULT FALSE;
        -- bumped whenever the professor changes anything, so open client pages refresh
        ALTER TABLE sim_state ADD COLUMN IF NOT EXISTS revision INTEGER DEFAULT 0;

        -- history is event-based: one row per change, several per week allowed
        ALTER TABLE financial_history ADD COLUMN IF NOT EXISTS event VARCHAR(120);
        ALTER TABLE financial_history
            DROP CONSTRAINT IF EXISTS financial_history_team_id_company_id_week_key;

        -- ── Backboard: each team's private planning notes ──
        -- Deliberately has no admin-facing route. Access is checked against the
        -- team_id inside the caller's JWT, not the team_id in the URL.
        CREATE TABLE IF NOT EXISTS team_notes (
            id SERIAL PRIMARY KEY,
            team_id INTEGER NOT NULL,
            title VARCHAR(200) DEFAULT '',
            body TEXT DEFAULT '',
            tags VARCHAR(300) DEFAULT '',
            pinned BOOLEAN DEFAULT FALSE,
            week INTEGER,
            created_at TIMESTAMP DEFAULT NOW(),
            updated_at TIMESTAMP DEFAULT NOW()
        );

        -- indexes for the hot lookup paths
        -- object path in Supabase storage, so deleting a document can remove the file too
        ALTER TABLE company_documents ADD COLUMN IF NOT EXISTS storage_path VARCHAR(400);

        CREATE INDEX IF NOT EXISTS idx_notes_team         ON team_notes (team_id, pinned DESC, updated_at DESC);
        CREATE INDEX IF NOT EXISTS idx_fin_hist_team_co   ON financial_history (team_id, company_id, id);
        CREATE INDEX IF NOT EXISTS idx_decisions_team_co  ON team_decisions (team_id, company_id);
        CREATE INDEX IF NOT EXISTS idx_decisions_pending  ON team_decisions (status, apply_week);
        CREATE INDEX IF NOT EXISTS idx_portfolio_team     ON portfolio (team_id, status);
        CREATE INDEX IF NOT EXISTS idx_portfolio_company  ON portfolio (company_id, status);
        CREATE INDEX IF NOT EXISTS idx_activities_team    ON team_activities (team_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_docs_company       ON company_documents (company_id);
    """)
    conn.commit()
    cur.close()
    conn.close()


@app.on_event("startup")
def _startup():
    try:
        init_sim_schema()
    except Exception as e:
        print("sim schema init failed:", e)
    # Warm the connection pool so the first user request doesn't pay the
    # TLS/auth handshake to the remote database.
    try:
        warm = [get_connection() for _ in range(3)]
        for c in warm:
            c.close()
        print("db pool warmed")
    except Exception as e:
        print("pool warm-up skipped:", e)


@app.on_event("shutdown")
def _shutdown():
    try:
        from database import close_pool
        close_pool()
    except Exception:
        pass


def _clock(cur):
    """Position on the 12-week calendar (0,1 = O1,O2 ; 2..11 = W1..W10)."""
    cur.execute("SELECT clock, current_week FROM sim_state WHERE id = 1")
    r = cur.fetchone()
    if not r:
        return 0
    if r[0] is not None:
        return int(r[0])
    return max(int(r[1] or 1), 1) + 1


def _current_week(cur):
    """Live week (1..10), or 0 during onboarding."""
    return sim.live_week(_clock(cur))


def _execute_exit(cur, team_id, company_id, clock, *, forced=False):
    """Realize a position at its projected exit equity, return cash to the fund,
    and record the realized multiple. Returns the result dict or None."""
    state, company, _as_of, _base = _load_holding(cur, team_id, company_id)
    if state is None or company is None:
        return None

    ep = sim.exit_projection(state)
    proceeds = float(ep["exit_equity"])
    entry = float(ep["entry_equity"]) or 1.0
    week = sim.live_week(clock)

    cur.execute("""SELECT invested_amount, close_week FROM portfolio
                   WHERE team_id=%s AND company_id=%s""", (team_id, company_id))
    prow = cur.fetchone()
    cost = sim.parse_money(prow[0]) if prow and prow[0] else entry
    moic = proceeds / cost if cost else 0.0

    cur.execute("""UPDATE portfolio
                   SET status='EXITED', exit_week=%s, exit_proceeds=%s, realized_moic=%s,
                       exited_at=NOW(), forced=%s
                   WHERE team_id=%s AND company_id=%s""",
                (week, round(proceeds, 2), round(moic, 3), forced, team_id, company_id))

    # proceeds return to the fund
    cur.execute("SELECT available FROM teams WHERE id=%s", (team_id,))
    trow = cur.fetchone()
    avail = sim.parse_money(trow[0]) if trow else 0.0
    cur.execute("UPDATE teams SET available=%s WHERE id=%s",
                (f"${avail + proceeds:.1f}M", team_id))

    cur.execute("""INSERT INTO team_activities (team_id, action, detail, created_at)
                   VALUES (%s,%s,%s,NOW())""",
                (team_id, "Forced liquidation" if forced else "Exited investment",
                 f"{company['name']} — proceeds ${proceeds:.1f}M on ${cost:.1f}M cost "
                 f"({moic:.2f}x) at {sim.week_label(clock)}"))

    _snapshot(cur, team_id, company_id, week, state,
              f"{'Forced liquidation' if forced else 'Exit'} — {moic:.2f}x")

    return {"company": company["name"], "proceeds": round(proceeds, 1),
            "cost": round(cost, 1), "moic": round(moic, 2), "forced": forced}


def _latest_macro(cur):
    cur.execute("""SELECT interest_rate, inflation_rate, unemployment_rate, consumer_confidence
                   FROM macro_conditions ORDER BY id DESC LIMIT 1""")
    r = cur.fetchone()
    if not r:
        return {"interest_rate": 5.5, "inflation_rate": 3.5, "unemployment_rate": 4.5, "consumer_confidence": 85}
    return {"interest_rate": r[0], "inflation_rate": r[1], "unemployment_rate": r[2], "consumer_confidence": r[3]}


def _company_row(cur, company_id):
    cur.execute("SELECT id, name, sector, revenue, ebitda, margin, score FROM companies WHERE id = %s", (company_id,))
    r = cur.fetchone()
    if not r:
        return None
    return {"id": r[0], "name": r[1], "sector": r[2], "revenue": r[3],
            "ebitda": r[4], "margin": r[5], "score": r[6]}


def _load_holding(cur, team_id, company_id):
    """Return (state, company, as_of_week, base_state) or (None, company, None, None)
    if this team has no *invested* holding for the company. Never auto-creates."""
    company = _company_row(cur, company_id)
    if not company:
        return None, None, None, None
    cur.execute("SELECT state, as_of_week, base_state FROM holding_financials WHERE team_id=%s AND company_id=%s",
                (team_id, company_id))
    row = cur.fetchone()
    if not (row and row[0]):
        return None, company, None, None
    state = row[0] if isinstance(row[0], dict) else json.loads(row[0])
    base = row[2] if row[2] else state
    if not isinstance(base, dict):
        base = json.loads(base)
    return state, company, row[1], base


def _create_holding(cur, team_id, company_id, company, macro, week):
    """Initialize a holding's financial state at the moment of investment."""
    state = sim.init_state(company, macro)
    cur.execute("""INSERT INTO holding_financials (team_id, company_id, as_of_week, state, base_state)
                   VALUES (%s,%s,%s,%s::jsonb,%s::jsonb)
                   ON CONFLICT (team_id, company_id)
                   DO UPDATE SET state=EXCLUDED.state, base_state=EXCLUDED.base_state, as_of_week=EXCLUDED.as_of_week""",
                (team_id, company_id, week, json.dumps(state), json.dumps(state)))
    return state


def _save_state(cur, team_id, company_id, state, week):
    cur.execute("UPDATE holding_financials SET state=%s::jsonb, as_of_week=%s WHERE team_id=%s AND company_id=%s",
                (json.dumps(state), week, team_id, company_id))


def _snapshot(cur, team_id, company_id, week, state, event="Update"):
    """Append a history row. Every change gets its own column in the profile."""
    cur.execute("""INSERT INTO financial_history (team_id, company_id, week, state, event)
                   VALUES (%s,%s,%s,%s::jsonb,%s)""",
                (team_id, company_id, week, json.dumps(state), event[:120]))


def _revenue_trend(cur, team_id, company_id, current_rev):
    cur.execute("""SELECT state FROM financial_history
                   WHERE team_id=%s AND company_id=%s ORDER BY week DESC LIMIT 1""",
                (team_id, company_id))
    r = cur.fetchone()
    if not r or not r[0]:
        return 0.0
    prev = r[0] if isinstance(r[0], dict) else json.loads(r[0])
    prev_rev = prev.get("revenue", current_rev)
    return (current_rev / prev_rev - 1.0) if prev_rev else 0.0


def _board_done(cur, team_id, company_id):
    cur.execute("""SELECT 1 FROM team_decisions
                   WHERE team_id=%s AND company_id=%s AND decision_id='board_expansion'
                   LIMIT 1""", (team_id, company_id))
    return cur.fetchone() is not None


# ── Current week ──
@app.get("/api/sim/state")
def sim_get_state():
    conn = get_connection(); cur = conn.cursor()
    clock = _clock(cur)
    cur.execute("SELECT COALESCE(revision, 0) FROM sim_state WHERE id = 1")
    r = cur.fetchone()
    cur.close(); conn.close()

    n, name, desc = sim.phase_of(clock)
    lw = sim.live_week(clock)
    return {
        "clock": clock, "max_clock": sim.MAX_CLOCK,
        "week_label": sim.week_label(clock),
        "current_week": lw, "max_week": sim.LIVE_WEEKS,
        "onboarding": lw == 0,
        "phase": n, "phase_name": name, "phase_detail": desc,
        "can_invest": sim.can_invest(clock),
        "can_exit": sim.can_exit(clock),
        "invest_window": [sim.INVEST_OPEN_WEEK, sim.INVEST_CLOSE_WEEK],
        "exit_window": [sim.EXIT_OPEN_WEEK, sim.LIVE_WEEKS],
        "acquisitions_per_week": sim.ACQUISITIONS_PER_WEEK,
        "max_investments": sim.MAX_INVESTMENTS,
        "next_label": sim.week_label(clock + 1) if clock < sim.MAX_CLOCK else None,
        "revision": (r[0] if r else 0),
    }


def _bump_revision(cur):
    """Signals every open client page that simulation data changed."""
    cur.execute("UPDATE sim_state SET revision = COALESCE(revision, 0) + 1 WHERE id = 1")


def _apply_briefing_to_holdings(cur, week, *, old=None, new=None, label=""):
    """Reverse `old` and apply `new` economic-briefing sentiment to every invested
    holding (briefings are economy-wide), snapshotting each change."""
    old_fx, _ = sim.classify_briefing(old.get("title"), old.get("body"), old.get("impact"), old.get("tag")) if old else ({}, [])
    new_fx, _ = sim.classify_briefing(new.get("title"), new.get("body"), new.get("impact"), new.get("tag")) if new else ({}, [])

    if not old_fx and not new_fx:
        return 0  # nothing in the prose maps to a financial channel

    keep = ("title", "body", "impact", "tag")
    cur.execute("""INSERT INTO market_events (kind, week, payload, label)
                   VALUES ('briefing', %s, %s::jsonb, %s)""",
                (week, json.dumps({
                    "old": {k: old.get(k) for k in keep} if old else None,
                    "new": {k: new.get(k) for k in keep} if new else None,
                }), (label or "Economic briefing")[:160]))

    cur.execute("""SELECT h.team_id, h.company_id, h.state FROM holding_financials h
                   JOIN portfolio p ON p.team_id=h.team_id AND p.company_id=h.company_id
                   WHERE p.status='INVESTED'""")
    applied = 0
    for team_id, company_id, raw in cur.fetchall():
        state = raw if isinstance(raw, dict) else json.loads(raw)
        if old_fx:
            sim.apply_shock(state, old_fx, sign=-1)
        if new_fx:
            sim.apply_shock(state, new_fx, sign=+1)
        _save_state(cur, team_id, company_id, state, week)
        _snapshot(cur, team_id, company_id, week, state, label or "Economic briefing")
        applied += 1
    return applied


def _apply_alert_to_holdings(cur, week, *, old=None, new=None, label=""):
    """Reverse `old` and apply `new` (either may be None) to invested holdings in
    scope, snapshot each change, and log the event so un-owned company profiles
    can replay it. Returns how many holdings changed."""
    old_fx, _ = sim.classify_alert(old.get("title"), old.get("detail"), old.get("type")) if old else ({}, [])
    new_fx, _ = sim.classify_alert(new.get("title"), new.get("detail"), new.get("type")) if new else ({}, [])

    if not old_fx and not new_fx:
        return 0  # e.g. a MONITOR alert — shown to students, no financial effect

    keep = ("title", "detail", "sectors", "type")
    payload = {
        "old": {k: old.get(k) for k in keep} if old else None,
        "new": {k: new.get(k) for k in keep} if new else None,
    }
    cur.execute("""INSERT INTO market_events (kind, week, payload, label)
                   VALUES ('alert', %s, %s::jsonb, %s)""",
                (week, json.dumps(payload), (label or "Market alert")[:160]))

    cur.execute("""SELECT h.team_id, h.company_id, h.state FROM holding_financials h
                   JOIN portfolio p ON p.team_id=h.team_id AND p.company_id=h.company_id
                   WHERE p.status='INVESTED'""")
    holdings = cur.fetchall()

    applied = 0
    for team_id, company_id, raw in holdings:
        company = _company_row(cur, company_id)
        if not company:
            continue
        state = raw if isinstance(raw, dict) else json.loads(raw)
        touched = False
        if old_fx and sim.alert_hits(old.get("sectors"), company["sector"]):
            sim.apply_alert(state, old_fx, sign=-1)     # lift the previous shock
            touched = True
        if new_fx and sim.alert_hits(new.get("sectors"), company["sector"]):
            sim.apply_alert(state, new_fx, sign=+1)     # apply the new shock
            touched = True
        if touched:
            _save_state(cur, team_id, company_id, state, week)
            _snapshot(cur, team_id, company_id, week, state, label or "Market alert")
            applied += 1
    return applied


# ── Decision catalog ──
@app.get("/api/decisions/catalog")
def decisions_catalog():
    return {"levers": sim.catalog_public(), "max_per_week": sim.MAX_LEVERS_PER_WEEK}


# ── Holding state + per-lever eligibility ──
@app.get("/api/holding/{team_id}/{company_id}")
def get_holding(team_id: int, company_id: int, payload: dict = Depends(verify_token)):
    conn = get_connection(); cur = conn.cursor()
    state, company, as_of, _base = _load_holding(cur, team_id, company_id)
    if not company:
        cur.close(); conn.close()
        raise HTTPException(status_code=404, detail="Company not found")
    if state is None:
        cur.close(); conn.close()
        raise HTTPException(status_code=400, detail="Company is not in your portfolio yet — invest first")
    week = _current_week(cur)
    cur.execute("SELECT available FROM teams WHERE id=%s", (team_id,))
    trow = cur.fetchone()
    fund_available = sim.parse_money(trow[0]) if trow else 0.0
    trend = _revenue_trend(cur, team_id, company_id, state["revenue"])
    board = _board_done(cur, team_id, company_id)

    eligibility = {}
    for d in sim.CATALOG:
        cost = sim.compute_cost(d, state)
        ok, reasons = sim.check_prereqs(d, state, {
            "fund_available": fund_available, "cost": cost,
            "revenue_trend": trend, "board_expansion_done": board,
        })
        eligibility[d["id"]] = {"eligible": ok, "reasons": reasons}

    # pending decisions for this holding
    cur.execute("""SELECT decision_name, apply_week, status, cost FROM team_decisions
                   WHERE team_id=%s AND company_id=%s ORDER BY id DESC""", (team_id, company_id))
    pending = [{"name": r[0], "apply_week": r[1], "status": r[2], "cost": r[3]} for r in cur.fetchall()]
    cur.execute("""SELECT COUNT(*) FROM team_decisions
                   WHERE team_id=%s AND company_id=%s AND submitted_week=%s""",
                (team_id, company_id, week))
    used = cur.fetchone()[0]

    conn.commit(); cur.close(); conn.close()
    return {
        "company": company, "state": _round_state(state), "as_of_week": as_of,
        "current_week": week, "fund_available": fund_available,
        "revenue_trend": round(trend, 4), "board_expansion_done": board,
        "eligibility": eligibility, "decisions": pending,
        "levers_used_this_week": used, "max_per_week": sim.MAX_LEVERS_PER_WEEK,
    }


def _round_state(s):
    out = {}
    for k, v in s.items():
        out[k] = round(v, 3) if isinstance(v, float) else v
    return out


# ── Submit decisions ──
@app.post("/api/decisions/submit")
def submit_decisions(data: dict, payload: dict = Depends(verify_token)):
    team_id = data.get("team_id")
    company_id = data.get("company_id")
    decision_ids = data.get("decision_ids", [])
    if not decision_ids:
        raise HTTPException(status_code=400, detail="No levers selected")

    conn = get_connection(); cur = conn.cursor()
    state, company, as_of, _base = _load_holding(cur, team_id, company_id)
    if not company:
        cur.close(); conn.close()
        raise HTTPException(status_code=404, detail="Company not found")
    if state is None:
        cur.close(); conn.close()
        raise HTTPException(status_code=400, detail="Invest in this company before making decisions")
    week = _current_week(cur)

    cur.execute("""SELECT COUNT(*) FROM team_decisions
                   WHERE team_id=%s AND company_id=%s AND submitted_week=%s""",
                (team_id, company_id, week))
    already = cur.fetchone()[0]
    if already + len(decision_ids) > sim.MAX_LEVERS_PER_WEEK:
        cur.close(); conn.close()
        raise HTTPException(status_code=400,
                            detail=f"Max {sim.MAX_LEVERS_PER_WEEK} levers per week (already used {already})")

    cur.execute("SELECT available, deployed FROM teams WHERE id=%s", (team_id,))
    trow = cur.fetchone()
    fund_available = sim.parse_money(trow[0]) if trow else 0.0
    deployed = sim.parse_money(trow[1]) if trow and trow[1] else 0.0
    trend = _revenue_trend(cur, team_id, company_id, state["revenue"])
    board = _board_done(cur, team_id, company_id)

    total_cost = 0.0
    to_insert = []
    for did in decision_ids:
        d = sim.CATALOG_BY_ID.get(did)
        if not d:
            continue
        cost = sim.compute_cost(d, state)
        ok, reasons = sim.check_prereqs(d, state, {
            "fund_available": fund_available - total_cost, "cost": cost,
            "revenue_trend": trend, "board_expansion_done": board,
        })
        if not ok:
            cur.close(); conn.close()
            raise HTTPException(status_code=400, detail=f"{d['name']}: {'; '.join(reasons)}")
        total_cost += cost
        mags = sim.roll_magnitudes(d)
        to_insert.append((d, cost, mags, week + d["lag"]))
        if did == "board_expansion":
            board = True

    if total_cost > fund_available:
        cur.close(); conn.close()
        raise HTTPException(status_code=400,
                            detail=f"Total cost ${total_cost:.1f}M exceeds available ${fund_available:.1f}M")

    applied_now = []
    for d, cost, mags, apply_week in to_insert:
        # Immediate (lag 0) levers take effect right away so their change appears mid-week.
        immediate = d["lag"] == 0
        status = "applied" if immediate else "pending"
        if immediate:
            sim.apply_decision(state, d, mags, {"cost": cost, "revenue_trend": trend})
            applied_now.append(d["name"])
        cur.execute("""INSERT INTO team_decisions
                       (team_id, company_id, decision_id, decision_name, submitted_week, apply_week, cost, mags, status)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s)""",
                    (team_id, company_id, d["id"], d["name"], week, apply_week, cost, json.dumps(mags), status))
        eff = "immediately" if immediate else f"effective Week {apply_week}"
        cur.execute("""INSERT INTO team_activities (team_id, action, detail, created_at)
                       VALUES (%s, %s, %s, NOW())""",
                    (team_id, "Submitted Decision", f"{d['name']} — {company['name']} ({eff})"))

    if applied_now:
        _save_state(cur, team_id, company_id, state, week)
        _snapshot(cur, team_id, company_id, week, state, "Decision: " + ", ".join(applied_now))

    new_available = fund_available - total_cost
    cur.execute("UPDATE teams SET available=%s, deployed=%s WHERE id=%s",
                (f"${new_available:.1f}M", f"${deployed + total_cost:.1f}M", team_id))

    conn.commit(); cur.close(); conn.close()
    return {"submitted": len(to_insert), "total_cost": round(total_cost, 2),
            "available_after": round(new_available, 1)}


# ── Advance week (admin) — the simulation tick ──
@app.post("/api/sim/advance-week")
def advance_week(payload: dict = Depends(verify_token)):
    if payload.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin only")

    conn = get_connection(); cur = conn.cursor()
    clock = _clock(cur)
    if clock >= sim.MAX_CLOCK:
        cur.close(); conn.close()
        raise HTTPException(status_code=400,
                            detail=f"Simulation already at the final week ({sim.week_label(clock)})")
    new_clock = clock + 1
    week = sim.live_week(clock)
    new_week = sim.live_week(new_clock)

    # Macro is applied when the professor SAVES conditions (mid-week), not here.
    # Advance = start the next week: mature due decisions + Health drift + roll the clock.
    cur.execute("SELECT macro_changed FROM sim_state WHERE id=1")
    mc = cur.fetchone()
    macro_changed = bool(mc[0]) if mc else False
    neutral_week = not macro_changed

    cur.execute("SELECT team_id, company_id, state FROM holding_financials")
    holdings = cur.fetchall()

    processed = 0
    for team_id, company_id, raw in holdings:
        state = raw if isinstance(raw, dict) else json.loads(raw)
        company = _company_row(cur, company_id)
        if not company:
            continue

        trend = _revenue_trend(cur, team_id, company_id, state["revenue"])

        # mature decisions whose lag elapses this week
        cur.execute("""SELECT id, decision_id, cost, mags FROM team_decisions
                       WHERE team_id=%s AND company_id=%s AND status='pending' AND apply_week<=%s""",
                    (team_id, company_id, new_week))
        due = cur.fetchall()
        matured = []
        for did_row in due:
            d = sim.CATALOG_BY_ID.get(did_row[1])
            if not d:
                continue
            mags = did_row[3] if isinstance(did_row[3], dict) else json.loads(did_row[3])
            sim.apply_decision(state, d, mags, {"cost": did_row[2], "revenue_trend": trend})
            cur.execute("UPDATE team_decisions SET status='applied' WHERE id=%s", (did_row[0],))
            matured.append(d["name"])

        # Health drift: quiet week (no macro shock) + active decisions -> +2/week
        if neutral_week and matured:
            state["gov_bonus"] = state.get("gov_bonus", 0.0) + 2

        sim.recompute(state)
        _save_state(cur, team_id, company_id, state, new_week)
        label = f"Week {new_week} start"
        if matured:
            label += " — " + ", ".join(matured)
        _snapshot(cur, team_id, company_id, new_week, state, label)
        processed += 1

    # carry current macro forward to the new week and reset the change flag
    new_macro = _latest_macro(cur)
    cur.execute("""INSERT INTO macro_history (week, interest_rate, inflation_rate, unemployment_rate, consumer_confidence)
                   VALUES (%s,%s,%s,%s,%s)
                   ON CONFLICT (week) DO UPDATE SET interest_rate=EXCLUDED.interest_rate,
                     inflation_rate=EXCLUDED.inflation_rate, unemployment_rate=EXCLUDED.unemployment_rate,
                     consumer_confidence=EXCLUDED.consumer_confidence""",
                (new_week, new_macro["interest_rate"], new_macro["inflation_rate"],
                 new_macro["unemployment_rate"], new_macro["consumer_confidence"]))
    cur.execute("UPDATE sim_state SET clock=%s, current_week=%s, macro_changed=FALSE WHERE id=1",
                (new_clock, new_week))
    _bump_revision(cur)
    cur.execute("UPDATE macro_conditions SET week=%s WHERE id=(SELECT id FROM macro_conditions ORDER BY id DESC LIMIT 1)",
                (new_week,))

    # ── Close of W10: force-liquidate every remaining position ──
    liquidated = []
    if new_week >= sim.LIVE_WEEKS:
        cur.execute("SELECT team_id, company_id FROM portfolio WHERE status='INVESTED'")
        for t_id, c_id in cur.fetchall():
            res = _execute_exit(cur, t_id, c_id, new_clock, forced=True)
            if res:
                liquidated.append({**res, "team_id": t_id})

    conn.commit(); cur.close(); conn.close()
    n, name, _ = sim.phase_of(new_clock)
    return {
        "advanced_to": new_week, "clock": new_clock,
        "week_label": sim.week_label(new_clock),
        "phase": n, "phase_name": name,
        "holdings_processed": processed, "quiet_week": neutral_week,
        "force_liquidated": liquidated,
    }


# ── Exit a position (team discretion, W5–W10) ──
@app.post("/api/portfolio/exit")
def exit_position(data: dict, payload: dict = Depends(verify_token)):
    team_id = data.get("team_id")
    company_id = data.get("company_id")

    conn = get_connection(); cur = conn.cursor()
    clock = _clock(cur)

    cur.execute("""SELECT status, close_week FROM portfolio
                   WHERE team_id=%s AND company_id=%s""", (team_id, company_id))
    row = cur.fetchone()
    if not row or row[0] != "INVESTED":
        cur.close(); conn.close()
        raise HTTPException(status_code=400, detail="Not an active holding")

    st = sim.exit_status(row[1], clock)
    if not st["eligible"]:
        cur.close(); conn.close()
        raise HTTPException(status_code=400, detail=st["reason"] or "Not exit-eligible yet")

    res = _execute_exit(cur, team_id, company_id, clock, forced=False)
    _bump_revision(cur)
    conn.commit(); cur.close(); conn.close()
    if not res:
        raise HTTPException(status_code=400, detail="Exit failed")
    return res


# ── Holdings with financial state (for Portfolio) ──
@app.get("/api/holdings/{team_id}")
def get_holdings(team_id: int, payload: dict = Depends(verify_token)):
    conn = get_connection(); cur = conn.cursor()
    week = _current_week(cur)
    clock = _clock(cur)
    cur.execute("""SELECT p.company_id, c.name, c.sector, p.status, p.close_week, p.vintage,
                          p.invested_amount, p.exit_week, p.exit_proceeds, p.realized_moic, p.forced
                   FROM portfolio p JOIN companies c ON p.company_id=c.id
                   WHERE p.team_id=%s AND p.status IN ('INVESTED','EXITED')
                   ORDER BY p.requested_at DESC""", (team_id,))
    rows = cur.fetchall()
    out = []
    for (company_id, name, sector, status, close_week, vintage,
         invested, exit_week, proceeds, r_moic, forced) in rows:
        state, company, as_of, _base = _load_holding(cur, team_id, company_id)
        if not state:
            continue
        cur.execute("""SELECT COUNT(*) FROM team_decisions
                       WHERE team_id=%s AND company_id=%s AND status='pending'""", (team_id, company_id))
        pending = cur.fetchone()[0]
        st = sim.exit_status(close_week, clock)
        out.append({
            "company_id": company_id, "name": name, "sector": sector, "status": status,
            "as_of_week": as_of, "pending_decisions": pending, "state": _round_state(state),
            "close_week": close_week, "vintage": vintage,
            "cost": sim.parse_money(invested) if invested else None,
            "exit": st,
            "exited": status == "EXITED",
            "exit_week": exit_week, "exit_proceeds": proceeds,
            "realized_moic": r_moic, "forced": bool(forced),
        })
    conn.commit(); cur.close(); conn.close()
    return {"current_week": week, "clock": clock,
            "week_label": sim.week_label(clock), "can_exit": sim.can_exit(clock),
            "holdings": out}


# ── Weekly history for one holding (for charts later) ──
@app.get("/api/holding/{team_id}/{company_id}/history")
def holding_history(team_id: int, company_id: int, payload: dict = Depends(verify_token)):
    conn = get_connection(); cur = conn.cursor()
    cur.execute("""SELECT week, state FROM financial_history
                   WHERE team_id=%s AND company_id=%s ORDER BY week ASC""", (team_id, company_id))
    hist = []
    for week, raw in cur.fetchall():
        s = raw if isinstance(raw, dict) else json.loads(raw)
        hist.append({"week": week, "state": _round_state(s)})
    cur.close(); conn.close()
    return {"history": hist}


# ── Full Company Profile (statements w/ per-week columns, health pillars, exit) ──
@app.get("/api/holding/{team_id}/{company_id}/profile")
def holding_profile(team_id: int, company_id: int, payload: dict = Depends(verify_token)):
    conn = get_connection(); cur = conn.cursor()
    live, company, as_of, base = _load_holding(cur, team_id, company_id)
    if not company:
        cur.close(); conn.close()
        raise HTTPException(status_code=404, detail="Company not found")
    week = _current_week(cur)

    # Pre-investment: due-diligence preview. Start from the company's reported
    # figures at baseline conditions, then apply the professor's cumulative macro
    # shift so un-owned companies also reflect market conditions.
    invested = live is not None
    if not invested:
        # Replay the professor's condition changes so an un-owned company shows
        # one column per change, exactly like an owned holding does.
        base = sim.init_state(company, sim.MACRO_BASELINE)
        live = copy.deepcopy(base)
        rows = []

        cur.execute("""SELECT kind, week, payload, label
                       FROM market_events ORDER BY id ASC""")
        prev = dict(sim.MACRO_BASELINE)
        for kind, w, raw, label in cur.fetchall():
            pl = raw if isinstance(raw, dict) else json.loads(raw or "{}")
            changed = False

            if kind == "macro":
                newm = {k: pl.get(k, prev.get(k)) for k in sim.MACRO_BASELINE}
                d = {k: (newm[k] or 0) - prev.get(k, 0) for k in newm}
                if not sim.is_macro_neutral(d):
                    sim.apply_macro(live, company["sector"], d)
                    changed = True
                prev = newm

            elif kind == "industry":
                # only affects companies in that sector
                if sim.sectors_match(company["sector"], pl.get("sector")):
                    sim.apply_industry(live, pl.get("old_status"), pl.get("status"), pl.get("multiple"))
                    changed = True

            elif kind == "alert":
                o, nw = pl.get("old"), pl.get("new")
                if o:
                    fx, _ = sim.classify_alert(o.get("title"), o.get("detail"), o.get("type"))
                    if fx and sim.alert_hits(o.get("sectors"), company["sector"]):
                        sim.apply_alert(live, fx, sign=-1)
                        changed = True
                if nw:
                    fx, _ = sim.classify_alert(nw.get("title"), nw.get("detail"), nw.get("type"))
                    if fx and sim.alert_hits(nw.get("sectors"), company["sector"]):
                        sim.apply_alert(live, fx, sign=+1)
                        changed = True

            elif kind == "briefing":
                # economy-wide: applies to every company
                o, nw = pl.get("old"), pl.get("new")
                if o:
                    fx, _ = sim.classify_briefing(o.get("title"), o.get("body"), o.get("impact"), o.get("tag"))
                    if fx:
                        sim.apply_shock(live, fx, sign=-1)
                        changed = True
                if nw:
                    fx, _ = sim.classify_briefing(nw.get("title"), nw.get("body"), nw.get("impact"), nw.get("tag"))
                    if fx:
                        sim.apply_shock(live, fx, sign=+1)
                        changed = True

            if changed:
                rows.append((w or week, copy.deepcopy(live), label or "Conditions update"))

        # Fallback: conditions changed before the event log existed — show the
        # cumulative shift as a single column so nothing is silently missing.
        if not rows:
            macro = _latest_macro(cur)
            d = {k: macro.get(k, v) - v for k, v in sim.MACRO_BASELINE.items()}
            if not sim.is_macro_neutral(d):
                sim.apply_macro(live, company["sector"], d)
                rows.append((week, copy.deepcopy(live), "Current market conditions"))
    else:
        cur.execute("""SELECT week, state, event FROM financial_history
                       WHERE team_id=%s AND company_id=%s ORDER BY id ASC""", (team_id, company_id))
        rows = [(w, (r if isinstance(r, dict) else json.loads(r)), (e or "Update"))
                for w, r, e in cur.fetchall()]

    # Columns: pristine BASE + one per recorded change event + CURRENT.
    # Keep the table readable over a 10-week game by showing the most recent
    # changes; BASE is always kept so every comparison has its anchor.
    MAX_EVENT_COLS = 10
    trimmed = len(rows) > MAX_EVENT_COLS
    shown = rows[-MAX_EVENT_COLS:] if trimmed else rows

    cols = [{
        "label": "BASE",
        "event": "At acquisition" if invested else "Baseline conditions",
        "week": as_of or week, "state": base,
    }]
    if trimmed:
        cols.append({"label": "…", "event": f"{len(rows) - MAX_EVENT_COLS} earlier changes",
                     "week": rows[0][0], "state": rows[len(rows) - MAX_EVENT_COLS - 1][1]})
    for w, st, ev in shown:
        cols.append({"label": f"W{w}", "event": ev, "week": w, "state": st})
    if len(cols) > 1:
        # newest snapshot is the live position
        cols[-1]["state"] = live
        cols[-1]["label"] = "CURRENT"
    else:
        cols.append({"label": "CURRENT", "event": "No changes yet", "week": week, "state": live})

    col_labels = [c["label"] for c in cols]
    col_states = [c["state"] for c in cols]
    col_stmts = [sim.statements(s) for s in col_states]

    def build(section):
        template = col_stmts[-1][section]
        out = []
        for idx, base_row in enumerate(template):
            row = {k: base_row[k] for k in ("label", "bold", "indent", "pct", "group") if k in base_row}
            row["values"] = [round(cs[section][idx]["value"], 3) for cs in col_stmts]
            out.append(row)
        return out

    statements = {"income": build("income"), "balance": build("balance"), "cashflow": build("cashflow")}

    health = {
        "score": round(live["health"]),
        "pillars": [
            {"label": "EBITDA Momentum", "value": round(live["p_momentum"]), "max": 30},
            {"label": "Op. Quality", "value": round(live["p_op_quality"]), "max": 25},
            {"label": "Balance Sheet", "value": round(live["p_balance_sheet"]), "max": 20},
            {"label": "Strategic", "value": round(live["p_strategic"]), "max": 15},
            {"label": "ESG / Gov.", "value": round(live["p_esg_gov"]), "max": 10},
        ],
    }

    # Per-column trend series (revenue / EBITDA / health) for charts.
    trend = [{
        "label": c["label"], "event": c["event"], "revenue": round(c["state"]["revenue"], 1),
        "ebitda": round(c["state"]["ebitda"], 1), "health": round(c["state"]["health"]),
    } for c in cols]

    # ── Change log: cause → mechanism → measured effect, for teaching ──
    cur.execute("SELECT kind, week, payload, label FROM market_events ORDER BY id ASC")
    ev_lookup = {}
    for kind, w, raw, lab in cur.fetchall():
        pl = raw if isinstance(raw, dict) else json.loads(raw or "{}")
        ev_lookup[(w, (lab or "").strip())] = (kind, pl)

    prev_macro_for_explain = dict(sim.MACRO_BASELINE)
    changelog = []
    for i in range(1, len(cols)):
        before, after = cols[i - 1]["state"], cols[i]["state"]
        label = cols[i]["event"]
        wk = cols[i]["week"]

        kind, pl = ev_lookup.get((wk, str(label).strip()), (None, None))
        if kind == "macro":
            newm = {k: pl.get(k, prev_macro_for_explain.get(k)) for k in sim.MACRO_BASELINE}
            d = {k: (newm[k] or 0) - prev_macro_for_explain.get(k, 0) for k in newm}
            reasons = sim.explain_macro(d, company["sector"])
            prev_macro_for_explain = newm
        elif kind == "industry":
            reasons = sim.explain_industry(pl, company["sector"])
        elif kind == "alert":
            reasons = sim.explain_alert(pl, company["sector"])
        elif kind == "briefing":
            reasons = sim.explain_briefing(pl)
        else:
            reasons = sim.explain_from_label(label)

        def mv(key, pct=False):
            b, a = before.get(key, 0) or 0, after.get(key, 0) or 0
            if pct:
                b, a = b * 100, a * 100
            return {"before": round(b, 2), "after": round(a, 2), "delta": round(a - b, 2)}

        effects = {
            "revenue": mv("revenue"), "cogs": mv("cogs"), "sga": mv("sga"),
            "ebitda": mv("ebitda"), "margin": mv("margin", pct=True),
            "interest": mv("interest"), "net": mv("net"),
            "leverage": mv("leverage"), "health": mv("health"),
        }
        moved = {k: v for k, v in effects.items() if abs(v["delta"]) >= 0.05}

        changelog.append({
            "column": cols[i]["label"], "week": wk, "label": label,
            "kind": kind or ("decision" if str(label).startswith("Decision")
                             else "week" if str(label).startswith("Week") else "other"),
            "reasons": reasons, "effects": effects, "moved": moved,
        })
    changelog.reverse()   # newest first

    conn.commit(); cur.close(); conn.close()
    return {
        "company": company,
        "current_week": week,
        "as_of_week": as_of,
        "invested": invested,
        "columns": [{"label": c["label"], "event": c["event"], "week": c["week"]} for c in cols],
        "trend": trend,
        "changelog": changelog,
        "statements": statements,
        "headline": {
            "revenue": round(live["revenue"], 1), "ebitda": round(live["ebitda"], 1),
            "margin": round(live["margin"] * 100, 1), "net": round(live["net"], 1),
            "fcf": round(live["fcf"], 1), "health": round(live["health"]),
        },
        "health": health,
        "exit": sim.exit_projection(live),
        "overview": company.get("description") or "",
    }


# ═══════════════════════════════════════════════════════════════════════════
#  CHANGE HISTORY — read-only audit record of every professor lever change
# ═══════════════════════════════════════════════════════════════════════════
#
# market_events is already the append-only log the engine replays to build each
# company's history columns. This exposes it to the professor as a readable
# record: what was changed, from what to what, and which transmission channels
# the change fired in which sectors.
#
# Deliberately read-only. There is no delete or revert route: the students'
# history columns and change-logs are derived from this log, so mutating it
# after the fact would rewrite what teams already saw and acted on.

ALL_SECTORS = ["TECH / IT", "HEALTHCARE", "CONSUMER & RETAIL",
               "MANUFACTURING", "PROF / BUSINESS SERVICES"]

MACRO_FIELDS = [
    ("interest_rate", "Interest rate", "pp"),
    ("inflation_rate", "Inflation (CPI)", "pp"),
    ("unemployment_rate", "Unemployment", "pp"),
    ("consumer_confidence", "Consumer confidence", "pts"),
]


def _channels(kind, payload, delta=None):
    """Which transmission channels a change fired, and for which sectors.

    Runs the same explain_* functions the student-facing change-log uses, once
    per sector, then groups identical mechanisms so the professor sees
    'COGS +3%  —  Manufacturing, Consumer & Retail' rather than five near-
    duplicate lines.
    """
    grouped = {}
    for sector in ALL_SECTORS:
        try:
            if kind == "macro":
                reasons = sim.explain_macro(delta or {}, sector)
            elif kind == "industry":
                reasons = sim.explain_industry(payload, sector)
            elif kind == "alert":
                reasons = sim.explain_alert(payload, sector)
            elif kind == "briefing":
                reasons = sim.explain_briefing(payload)
            else:
                reasons = []
        except Exception:
            reasons = []

        for r in reasons or []:
            key = (r.get("cause", ""), r.get("mechanism", ""))
            grouped.setdefault(key, set()).add(sector)

    out = []
    for (cause, mechanism), sectors in grouped.items():
        every = len(sectors) == len(ALL_SECTORS)
        out.append({
            "cause": cause,
            "mechanism": mechanism,
            "sectors": "All sectors" if every else ", ".join(
                s.title() for s in sorted(sectors)
            ),
            "all_sectors": every,
        })
    return out


def _fmt(v):
    if v is None:
        return "—"
    if isinstance(v, (int, float)):
        return f"{float(v):g}"
    return str(v)


@app.get("/api/admin/history")
def admin_history(payload: dict = Depends(verify_token)):
    """Every change the professor has made, newest first, with before → after
    values and the channels each one fired."""
    if payload.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin only")

    conn = get_connection(); cur = conn.cursor()
    cur.execute("""SELECT id, kind, week, payload, label, created_at
                   FROM market_events ORDER BY id ASC""")
    rows = cur.fetchall()
    cur.close(); conn.close()

    # Replay forward so we know the state each change moved *from*.
    prev_macro = dict(sim.MACRO_BASELINE)
    prev_status = {}        # sector -> last outlook
    prev_multiple = {}      # sector -> last valuation multiple
    events = []

    for eid, kind, week, raw, label, created in rows:
        pl = raw if isinstance(raw, dict) else json.loads(raw or "{}")
        fields, delta, scope = [], None, "Every company"

        if kind == "macro":
            new_macro = {k: pl.get(k, prev_macro.get(k)) for k in sim.MACRO_BASELINE}
            delta = {k: (new_macro[k] or 0) - (prev_macro.get(k) or 0) for k in new_macro}
            for key, nice, unit in MACRO_FIELDS:
                b, a = prev_macro.get(key), new_macro.get(key)
                if b is None or a is None or abs(a - b) < 1e-9:
                    continue
                fields.append({
                    "name": nice, "before": _fmt(b), "after": _fmt(a),
                    "change": f"{a - b:+g} {unit}", "dir": 1 if a > b else -1,
                })
            prev_macro = new_macro

        elif kind == "industry":
            sector = pl.get("sector") or "—"
            scope = f"{sector.title()} companies only"
            old_status = pl.get("old_status") or prev_status.get(sector)
            new_status = pl.get("status")
            if old_status != new_status:
                fields.append({
                    "name": "Sector outlook", "before": _fmt(old_status),
                    "after": _fmt(new_status), "change": "outlook revised",
                    "dir": 1 if sim.STATUS_RANK.get(new_status, 0) > sim.STATUS_RANK.get(old_status, 0) else -1,
                })
            new_mult = pl.get("multiple")
            old_mult = prev_multiple.get(sector)
            if new_mult is not None and (old_mult is None or abs(float(new_mult) - float(old_mult)) > 1e-9):
                fields.append({
                    "name": "Valuation multiple",
                    "before": f"{_fmt(old_mult)}×" if old_mult is not None else "sector default",
                    "after": f"{_fmt(new_mult)}×",
                    "change": "exit multiple reset",
                    "dir": 1 if old_mult is None or float(new_mult) > float(old_mult) else -1,
                })
                prev_multiple[sector] = new_mult
            if new_status:
                prev_status[sector] = new_status

        elif kind in ("alert", "briefing"):
            old, new = pl.get("old") or {}, pl.get("new") or {}
            keys = ([("type", "Alert type"), ("title", "Headline"),
                     ("sectors", "Sectors"), ("detail", "Detail")]
                    if kind == "alert" else
                    [("tag", "Tag"), ("impact", "Impact"),
                     ("title", "Headline"), ("body", "Body")])
            for key, nice in keys:
                b, a = old.get(key), new.get(key)
                if (b or "") == (a or ""):
                    continue
                fields.append({
                    "name": nice, "before": _fmt(b) or "—", "after": _fmt(a) or "—",
                    "change": "cleared" if not a else "set" if not b else "revised",
                    "dir": 0,
                })
            if kind == "alert":
                sect = (new or old).get("sectors")
                scope = "Every company" if not sect or "ALL" in str(sect).upper() \
                        else f"{str(sect).title()} only"
            else:
                scope = "Economy-wide — every company"

        events.append({
            "id": eid,
            "kind": kind,
            "week": week,
            "week_label": sim.week_label(week + 1) if week else "Onboarding",
            "label": label or "",
            "at": created.isoformat() if created else None,
            "scope": scope,
            "fields": fields,
            "channels": _channels(kind, pl, delta),
        })

    events.reverse()   # newest first

    counts = {}
    for e in events:
        counts[e["kind"]] = counts.get(e["kind"], 0) + 1

    return {
        "events": events,
        "total": len(events),
        "counts": counts,
        "current_macro": prev_macro,
        "baseline_macro": dict(sim.MACRO_BASELINE),
    }


# ═══════════════════════════════════════════════════════════════════════════
#  BACKBOARD — each team's private planning notes
# ═══════════════════════════════════════════════════════════════════════════
#
# Privacy model: a team's notes are visible to that team alone. There is no
# admin route, and the admin role gets no override — every handler below
# derives the team from the caller's own token via _own_team() and ignores any
# team_id supplied by the client. A team cannot read, edit or delete another
# team's notes even by guessing a note id, because every statement is
# constrained on team_id as well as note id.

def _own_team(payload):
    """The caller's own team, from their token. Raises if they have none."""
    tid = payload.get("team_id")
    if tid in (None, "", 0, "0"):
        # Admins have no team, so they have no Backboard — by design.
        raise HTTPException(status_code=403,
                            detail="The Backboard is private to student teams.")
    try:
        return int(tid)
    except (TypeError, ValueError):
        raise HTTPException(status_code=403, detail="Invalid team on token")


def _note_row(r):
    return {
        "id": r[0], "title": r[1] or "", "body": r[2] or "",
        "tags": [x.strip() for x in (r[3] or "").split(",") if x.strip()],
        "pinned": bool(r[4]), "week": r[5],
        "created_at": r[6].isoformat() if r[6] else None,
        "updated_at": r[7].isoformat() if r[7] else None,
    }


NOTE_COLS = "id, title, body, tags, pinned, week, created_at, updated_at"


@app.get("/api/notes")
def list_notes(payload: dict = Depends(verify_token)):
    """Every note belonging to the calling team. Pinned first, then most
    recently edited."""
    team_id = _own_team(payload)
    conn = get_connection(); cur = conn.cursor()
    cur.execute(f"""SELECT {NOTE_COLS} FROM team_notes
                    WHERE team_id = %s
                    ORDER BY pinned DESC, updated_at DESC, id DESC""", (team_id,))
    notes = [_note_row(r) for r in cur.fetchall()]
    cur.close(); conn.close()
    return {"notes": notes, "team_id": team_id}


@app.post("/api/notes")
def create_note(data: NoteIn, payload: dict = Depends(verify_token)):
    team_id = _own_team(payload)
    conn = get_connection(); cur = conn.cursor()
    week = _current_week(cur)
    tags = ",".join((data.tags or [])[:8])
    cur.execute(f"""INSERT INTO team_notes (team_id, title, body, tags, pinned, week)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    RETURNING {NOTE_COLS}""",
                (team_id, (data.title or "")[:200], data.body or "", tags,
                 bool(data.pinned), week))
    row = cur.fetchone()
    conn.commit(); cur.close(); conn.close()
    return _note_row(row)


@app.put("/api/notes/{note_id}")
def update_note(note_id: int, data: NoteIn, payload: dict = Depends(verify_token)):
    """Edit a note. The WHERE clause carries team_id, so a request for another
    team's note id simply matches nothing and 404s."""
    team_id = _own_team(payload)
    conn = get_connection(); cur = conn.cursor()
    tags = ",".join((data.tags or [])[:8])
    cur.execute(f"""UPDATE team_notes
                    SET title = %s, body = %s, tags = %s, pinned = %s, updated_at = NOW()
                    WHERE id = %s AND team_id = %s
                    RETURNING {NOTE_COLS}""",
                ((data.title or "")[:200], data.body or "", tags,
                 bool(data.pinned), note_id, team_id))
    row = cur.fetchone()
    conn.commit(); cur.close(); conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="Note not found")
    return _note_row(row)


@app.delete("/api/notes/{note_id}")
def delete_note(note_id: int, payload: dict = Depends(verify_token)):
    team_id = _own_team(payload)
    conn = get_connection(); cur = conn.cursor()
    cur.execute("DELETE FROM team_notes WHERE id = %s AND team_id = %s RETURNING id",
                (note_id, team_id))
    row = cur.fetchone()
    conn.commit(); cur.close(); conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="Note not found")
    return {"deleted": note_id}


# ── Monte Carlo risk distribution over the remaining hold ──
@app.get("/api/holding/{team_id}/{company_id}/montecarlo")
def holding_montecarlo(team_id: int, company_id: int, paths: int = 2000,
                       seed: int = 1337, payload: dict = Depends(verify_token)):
    """Distribution of exit MOIC/IRR from sampled forward shock paths.

    Un-owned companies get the same treatment from their diligence-preview
    state, so a team can compare the risk of two deals before committing.
    """
    conn = get_connection(); cur = conn.cursor()
    state, company, _as_of, _base = _load_holding(cur, team_id, company_id)
    if not company:
        cur.close(); conn.close()
        raise HTTPException(status_code=404, detail="Company not found")

    invested = state is not None
    if not invested:
        state = sim.init_state(company, sim.MACRO_BASELINE)

    clock = _clock(cur)
    week = sim.live_week(clock)

    # Remaining weeks = time to the vintage's forced-exit week, else to horizon.
    cur.execute("""SELECT close_week FROM portfolio
                   WHERE team_id=%s AND company_id=%s AND status='ACTIVE'""",
                (team_id, company_id))
    prow = cur.fetchone()
    if prow and prow[0]:
        es = sim.exit_status(int(prow[0]), clock)
        remaining = max(1, int(es.get("must_exit_by") or sim.LIVE_WEEKS) - max(week, 1))
    else:
        remaining = max(1, sim.LIVE_WEEKS - max(week, 1) + 1)

    # Sample from today's conditions, not from baseline.
    cur.execute("""SELECT interest_rate, inflation_rate, unemployment_rate, consumer_confidence
                   FROM macro_conditions ORDER BY id DESC LIMIT 1""")
    mrow = cur.fetchone()
    macro = ({"interest_rate": float(mrow[0]), "inflation_rate": float(mrow[1]),
              "unemployment_rate": float(mrow[2]), "consumer_confidence": float(mrow[3])}
             if mrow else dict(sim.MACRO_BASELINE))

    cur.close(); conn.close()

    result = mcarlo.simulate(state, company.get("sector"), remaining,
                             paths=paths, seed=seed, macro=macro)
    result["company"] = company.get("name")
    result["sector"] = company.get("sector")
    result["invested"] = invested
    result["current_week"] = week
    return result


# ── Single team fund summary (capital / deployed / available / returns) ──
@app.get("/api/team/{team_id}/summary")
def team_summary(team_id: int, payload: dict = Depends(verify_token)):
    conn = get_connection(); cur = conn.cursor()
    week = _current_week(cur)
    cur.execute("SELECT name, capital, deployed, available, status, current_stage FROM teams WHERE id=%s", (team_id,))
    t = cur.fetchone()
    if not t:
        cur.close(); conn.close()
        raise HTTPException(status_code=404, detail="Team not found")

    cur.execute("""SELECT h.state FROM holding_financials h
                   JOIN portfolio p ON p.team_id=h.team_id AND p.company_id=h.company_id
                   WHERE h.team_id=%s AND p.status='INVESTED'""", (team_id,))
    entry_tot = exit_tot = health_sum = 0.0
    n = 0
    for (raw,) in cur.fetchall():
        st = raw if isinstance(raw, dict) else json.loads(raw)
        ep = sim.exit_projection(st)
        entry_tot += ep["entry_equity"]
        exit_tot += ep["exit_equity"]
        health_sum += st.get("health", 0)
        n += 1

    moic = (exit_tot / entry_tot) if entry_tot > 0 else 0.0
    irr = (moic ** (1.0 / sim.SIM_HORIZON_YEARS) - 1.0) if moic > 0 else 0.0

    cur.close(); conn.close()
    return {
        "team_id": team_id, "name": t[0],
        "capital": sim.parse_money(t[1]), "deployed": sim.parse_money(t[2]),
        "available": sim.parse_money(t[3]), "status": t[4], "current_stage": t[5],
        "current_week": week, "holdings": n,
        "entry_equity": round(entry_tot, 1), "exit_equity": round(exit_tot, 1),
        "value_created": round(exit_tot - entry_tot, 1),
        "moic": round(moic, 2), "irr": round(irr, 3),
        "avg_health": round(health_sum / n) if n else 0,
    }


# ── Leaderboard: rank teams by fund-level value creation ──
@app.get("/api/leaderboard")
def leaderboard(payload: dict = Depends(verify_token)):
    conn = get_connection(); cur = conn.cursor()
    week = _current_week(cur)
    cur.execute("SELECT id, name, available, deployed FROM teams ORDER BY id")
    teams = cur.fetchall()

    board = []
    for tid, name, available, deployed in teams:
        cur.execute("SELECT company_id, state FROM holding_financials WHERE team_id=%s", (tid,))
        holdings = cur.fetchall()
        entry_tot = exit_tot = health_sum = 0.0
        n = 0
        for _cid, raw in holdings:
            st = raw if isinstance(raw, dict) else json.loads(raw)
            ep = sim.exit_projection(st)
            entry_tot += ep["entry_equity"]
            exit_tot += ep["exit_equity"]
            health_sum += st.get("health", 0)
            n += 1
        moic = (exit_tot / entry_tot) if entry_tot > 0 else 0.0
        irr = (moic ** (1.0 / sim.SIM_HORIZON_YEARS) - 1.0) if moic > 0 else 0.0
        value_created = exit_tot - entry_tot
        board.append({
            "team_id": tid, "name": name, "holdings": n,
            "deployed": sim.parse_money(deployed) if deployed else 0.0,
            "available": sim.parse_money(available) if available else 0.0,
            "entry_equity": round(entry_tot, 1), "exit_equity": round(exit_tot, 1),
            "value_created": round(value_created, 1),
            "moic": round(moic, 2), "irr": round(irr, 3),
            "avg_health": round(health_sum / n) if n else 0,
        })

    # Rank: teams with holdings first, by value created; then empty teams.
    board.sort(key=lambda t: (t["holdings"] > 0, t["value_created"], t["moic"]), reverse=True)
    for i, t in enumerate(board):
        t["rank"] = i + 1

    cur.close(); conn.close()
    return {"current_week": week, "teams": board}