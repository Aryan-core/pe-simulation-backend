from fastapi import FastAPI, HTTPException, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from jose import jwt, JWTError
from passlib.context import CryptContext
from database import get_connection
from models import *
import os
from dotenv import load_dotenv

load_dotenv()

app = FastAPI(title="PE Simulation API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://localhost:3001"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

SECRET_KEY = os.getenv("SECRET_KEY")
ALGORITHM = os.getenv("ALGORITHM")
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
security = HTTPBearer()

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

    cur.execute("""
        INSERT INTO thesis_submissions (team_id, selected_thesis, report, submitted_at)
        VALUES (%s, %s, %s, NOW())
        ON CONFLICT (team_id) DO UPDATE
        SET selected_thesis = EXCLUDED.selected_thesis,
            report = EXCLUDED.report,
            submitted_at = NOW()
        RETURNING id
    """, (data.team_id, data.selected_thesis, data.report))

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
    cur.execute("""
        SELECT selected_thesis, report, submitted_at
        FROM thesis_submissions
        WHERE team_id = %s
    """, (team_id,))
    row = cur.fetchone()
    cur.close()
    conn.close()

    if not row:
        return {"submitted": False}

    return {
        "submitted": True,
        "selected_thesis": row[0],
        "report": row[1],
        "submitted_at": str(row[2]),
    }

# ── PORTFOLIO ──
@app.get("/api/portfolio/{team_id}")
def get_portfolio(team_id: int, payload: dict = Depends(verify_token)):
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT p.id, c.name, c.sector, c.revenue, c.ebitda, c.margin, p.status, p.invested_amount, p.requested_at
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
        }
        for row in rows
    ]

@app.post("/api/portfolio/request-cim")
def request_cim(data: dict, payload: dict = Depends(verify_token)):
    team_id = data.get("team_id")
    company_id = data.get("company_id")

    conn = get_connection()
    cur = conn.cursor()

    cur.execute("""
        INSERT INTO portfolio (team_id, company_id, status, requested_at)
        VALUES (%s, %s, 'CIM_REQUESTED', NOW())
        ON CONFLICT (team_id, company_id) DO NOTHING
        RETURNING id
    """, (team_id, company_id))

    cur.execute("""
        INSERT INTO team_activities (team_id, action, detail, created_at)
        VALUES (%s, %s, (SELECT name FROM companies WHERE id = %s), NOW())
    """, (team_id, "Requested CIM", company_id))

    conn.commit()
    cur.close()
    conn.close()

    return {"message": "CIM requested successfully"}

# ── QUALITY OF EARNINGS ──
@app.post("/api/quality-of-earnings")
def submit_qoe(data: QualityOfEarnings, payload: dict = Depends(verify_token)):
    conn = get_connection()
    cur = conn.cursor()

    cur.execute("""
        INSERT INTO quality_of_earnings 
        (team_id, company_id, reported_ebitda, adjusted_ebitda, revenue_growth, one_time_items, earnings_assessment, investment_rationale, submitted_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW())
        ON CONFLICT (team_id, company_id) DO UPDATE
        SET reported_ebitda = EXCLUDED.reported_ebitda,
            adjusted_ebitda = EXCLUDED.adjusted_ebitda,
            earnings_assessment = EXCLUDED.earnings_assessment,
            investment_rationale = EXCLUDED.investment_rationale,
            submitted_at = NOW()
    """, (data.team_id, data.company_id, data.reported_ebitda, data.adjusted_ebitda, data.revenue_growth, data.one_time_items, data.earnings_assessment, data.investment_rationale))

    cur.execute("""
        INSERT INTO team_activities (team_id, action, detail, created_at)
        VALUES (%s, 'Submitted Quality of Earnings', (SELECT name FROM companies WHERE id = %s), NOW())
    """, (data.team_id, data.company_id))

    conn.commit()
    cur.close()
    conn.close()

    return {"message": "Quality of Earnings submitted"}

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
    cur.execute("""
        INSERT INTO macro_conditions (interest_rate, inflation_rate, unemployment_rate, consumer_confidence, updated_at)
        VALUES (%s, %s, %s, %s, NOW())
    """, (data.interest_rate, data.inflation_rate, data.unemployment_rate, data.consumer_confidence))

    conn.commit()
    cur.close()
    conn.close()

    return {"message": "Macro conditions updated"}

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
    conn.commit()
    cur.close()
    conn.close()

    return {"id": new_id, "message": "Briefing added"}

@app.put("/api/briefings/{briefing_id}")
def update_briefing(briefing_id: int, data: EconomicBriefing, payload: dict = Depends(verify_token)):
    if payload.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin only")

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        UPDATE economic_briefings SET title=%s, tag=%s, body=%s, impact=%s, week=%s WHERE id=%s
    """, (data.title, data.tag, data.body, data.impact, data.week, briefing_id))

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
    cur.execute("DELETE FROM economic_briefings WHERE id=%s", (briefing_id,))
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
    cur.execute("""
        UPDATE industry_conditions SET sector=%s, status=%s, summary=%s, ebitda_range=%s, multiple=%s WHERE id=%s
    """, (data.sector, data.status, data.summary, data.ebitda_range, data.multiple, condition_id))

    conn.commit()
    cur.close()
    conn.close()

    return {"message": "Industry condition updated"}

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
    conn.commit()
    cur.close()
    conn.close()

    return {"id": new_id, "message": "Alert added"}

@app.put("/api/alerts/{alert_id}")
def update_alert(alert_id: int, data: MarketAlert, payload: dict = Depends(verify_token)):
    if payload.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin only")

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        UPDATE market_alerts SET type=%s, title=%s, sectors=%s, color=%s, detail=%s, week=%s WHERE id=%s
    """, (data.type, data.title, data.sectors, data.color, data.detail, data.week, alert_id))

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
    cur.execute("DELETE FROM market_alerts WHERE id=%s", (alert_id,))
    conn.commit()
    cur.close()
    conn.close()

    return {"message": "Alert deleted"}

# ── COMPANIES ──
@app.get("/api/companies")
def get_companies():
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT id, name, sector, revenue, ebitda, margin, score FROM companies ORDER BY id")
    rows = cur.fetchall()
    cur.close()
    conn.close()

    return [{"id": r[0], "name": r[1], "sector": r[2], "revenue": r[3], "ebitda": r[4], "margin": r[5], "score": r[6]} for r in rows]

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
    cur.execute("DELETE FROM company_documents WHERE id = %s", (doc_id,))
    conn.commit()
    cur.close()
    conn.close()
    return {"message": "Document deleted"}