from pydantic import BaseModel
from typing import Optional

class LoginRequest(BaseModel):
    username: str
    password: str

class ThesisSubmission(BaseModel):
    team_id: int
    selected_thesis: str
    report: str
    # Phase 1 deliverable fields (hard deadline at close of O2)
    target_sector: Optional[str] = None
    target_subsector: Optional[str] = None
    deal_size_min: Optional[float] = None
    deal_size_max: Optional[float] = None
    value_creation: Optional[str] = None
    hold_profile: Optional[str] = None
    return_objective: Optional[str] = None

class MacroConditions(BaseModel):
    interest_rate: float
    inflation_rate: float
    unemployment_rate: float
    consumer_confidence: float

class EconomicBriefing(BaseModel):
    title: str
    tag: str
    body: str
    impact: str
    week: str

class MarketAlert(BaseModel):
    type: str
    title: str
    sectors: str
    color: str
    detail: str
    week: str

class IndustryCondition(BaseModel):
    sector: str
    status: str
    summary: str
    ebitda_range: str
    multiple: str

class QualityOfEarnings(BaseModel):
    team_id: int
    company_id: int
    reported_ebitda: str
    adjusted_ebitda: str
    revenue_growth: str
    one_time_items: str
    earnings_assessment: str
    investment_rationale: str

class GenerateCompaniesRequest(BaseModel):
    sector: str
    profile: str
    count: int

# Backboard note. team_id is deliberately absent — the server takes the team
# from the caller's token so a client cannot write into another team's board.
class NoteIn(BaseModel):
    title: Optional[str] = ""
    body: Optional[str] = ""
    tags: Optional[list] = None
    pinned: Optional[bool] = False