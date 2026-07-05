from pydantic import BaseModel
from typing import Optional

class LoginRequest(BaseModel):
    username: str
    password: str

class ThesisSubmission(BaseModel):
    team_id: int
    selected_thesis: str
    report: str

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